"""M acceptance: real SQL assembly, serial ABC answers, then uniform judging.

Only DeepSeek latency is compared, with three repetitions of every question/arm.
Credentials are read through EvalConfig (EVAL_*); never print configuration/errors.
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime
import hashlib
import json
import logging
from pathlib import Path
import subprocess
import tempfile
from time import perf_counter
from unittest.mock import patch

from openai import AsyncOpenAI
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.database import Base
from scripts import evaluate_memory_architecture as legacy
from scripts import memory_baseline_eval as m0
from scripts.resume_memory_baseline import apply_grade, grade

DS = "deepseek-v4.1-flash"
GPT = "gpt-6-luna"
ARMS = ("A", "B", "C")


def answer_schedule(cases):
    # Each triplet is one question at one repetition, always A then B then C.
    return [(model, repetition, case["id"], arm)
            for model, repetitions in ((DS, 3), (GPT, 1))
            for repetition in range(repetitions) for case in cases for arm in ARMS]


def key(row):
    return (row["model"], row["repetition"], row["case_id"], row["arm"])


async def wait_for_validation(paths):
    while any(not path.exists() for path in paths):
        await asyncio.sleep(5)
    if any(path.read_text().strip() != "0" for path in paths):
        raise ValueError("validation_failed_no_paid_calls_started")


async def generate_answer(client, model, case, arm, repetition, context, started_at):
    result = await m0.stream_call(client, model, [
        {"role": "system", "content": m0.ANSWER_PROMPT},
        {"role": "user", "content": json.dumps({
            "question": case["question"], "memory_context": context["rendered"],
            "available_source_ids": context["available_source_ids"]}, ensure_ascii=False)}
    ], started_at=started_at)
    row = {"case_id": case["id"], "family": case["family"], "model": model,
           "arm": arm, "repetition": repetition, "evaluated_context": context,
           "context_assembly_ms": context["assembly_ms"], **result}
    if result["ok"]:
        try:
            row["output"] = m0.decode_json(row.pop("raw"))
            row["citation_ids_valid"] = m0.validate_answer(row["output"], context)
            row["transport_ok"] = True
        except (ValueError, TypeError, KeyError):
            row.update(ok=False, transport_ok=True, correct=False, error_type="InvalidAnswerSchema")
            row.pop("raw", None)
    return row


def acceptance_metrics(report):
    offline = report["offline"]
    summaries = offline["context_summary"]
    by_family = {}
    for family in ("cross_conversation", "buried_fact"):
        a, c = (summaries[arm]["by_family"][family] for arm in ("A", "C"))
        by_family[family] = {"A": a["hits"]/a["expected"], "C": c["hits"]/c["expected"],
                            "improvement_pp": 100*(c["hits"]/c["expected"]-a["hits"]/a["expected"])}
    latency = {}
    for arm in ARMS:
        rows = [r for r in report["answers"] if r["model"] == DS and r["arm"] == arm]
        values = [r.get("end_to_end_ttft_ms") for r in rows if r.get("ok") or r.get("transport_ok")]
        latency[arm] = {"attempted": len(rows), "valid": len([v for v in values if v is not None]),
                       "p50_ms": m0.percentile(values, .5), "p95_ms": m0.percentile(values, .95)}
    delta = (latency["C"]["p50_ms"]-latency["A"]["p50_ms"]
             if latency["C"]["p50_ms"] is not None and latency["A"]["p50_ms"] is not None else None)
    chatter = {arm: summaries[arm]["by_family"]["chitchat"]["mean_context_estimated_tokens"] for arm in ARMS}
    expected = set(answer_schedule(offline["cases"]))
    complete = (len(report["answers"]) == report["planned_answers"] == len(expected)
                and {key(row) for row in report["answers"]} == expected
                and all(row.get("correct") is not None for row in report["answers"]))
    checks = {
        "all_measurements_scored": complete,
        "each_target_family_recall_improves_at_least_20pp": all(v["improvement_pp"] >= 20 for v in by_family.values()),
        "chitchat_context_reduced_and_at_most_500": chatter["C"] < chatter["A"] and chatter["C"] <= 500,
        "other_thirteen_family_recall_not_below_B": all(
            summaries["C"]["by_family"][family]["hits"] >= summaries["B"]["by_family"][family]["hits"]
            for family in summaries["B"]["by_family"] if family != "chitchat"),
        "all_offline_isolation_and_source_checks": all(s["checks_passed"] == s["checks_total"] for s in summaries.values()),
        "deepseek_three_repeats_complete": all(v["valid"] == 56*3 for v in latency.values()),
        "deepseek_p50_increase_at_most_300ms": delta is not None and delta <= 300,
    }
    return {"checks": checks, "engineering_thresholds_met": all(checks.values()),
            "target_recall": by_family, "chitchat_tokens": chatter,
            "deepseek_latency": latency, "C_minus_A_p50_ms": round(delta, 3) if delta is not None else None,
            "user_acceptance_required": True}


async def run(args):
    await wait_for_validation(args.validation_marker)
    config = m0.EvalConfig.from_env()
    baseline = json.loads(args.baseline.read_text())
    if config.judge_model != baseline["live"]["judge_model"] or set(config.answer_models) != {DS, GPT}:
        raise ValueError("models_must_match_authorized_M0")
    for name in ("openai", "httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    legacy.NOW = m0.AS_OF
    if args.output.exists():
        report = json.loads(args.output.read_text())
        if report["base_commit"] != subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip():
            raise ValueError("resume_code_version_changed")
    else:
        offline = await m0.run_m0(argparse.Namespace(live=False, repeats=3, output=args.offline), legacy)
        if offline["dataset_sha256"] != baseline["dataset_sha256"]:
            raise ValueError("dataset_changed")
        report = {"schema_version": "m-acceptance-v1", "base_commit": offline["base_commit"],
            "created_at": datetime.now().astimezone().isoformat(),
            "working_tree_source_sha256": {name: hashlib.sha256(Path(name).read_bytes()).hexdigest()
                for name in subprocess.check_output(["git", "ls-files", "-m", "app", "scripts"], text=True).splitlines()},
            "judge_model": config.judge_model, "offline": offline,
            "generation": {"harness_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                "answer_prompt_sha256": hashlib.sha256(m0.ANSWER_PROMPT.encode()).hexdigest(),
                "judge_prompt_sha256": hashlib.sha256(m0.JUDGE_PROMPT.encode()).hexdigest(),
                "answer_max_tokens": 4096, "judge_max_tokens": 1024, "temperature": 0,
                "answer_concurrency": 1, "judge_concurrency": 4, "DeepSeek_repeats": 3, "GPT_repeats": 1,
                "order": "question A, B, C, next question; no judge requests during answer latency collection"},
            "review": {"original_twenty": "2026-11-02_memory-eval-review-20.md",
                       "reviewer": "Claude AI, not human; original batch only"},
            "phase": "answers", "planned_answers": len(answer_schedule(offline["cases"])), "answers": []}
        m0.write_report(args.output, report)
    cases = {case["id"]: case for case in report["offline"]["cases"]}
    completed = {key(row) for row in report["answers"]}
    with tempfile.TemporaryDirectory(prefix="maieutor-m-acceptance-") as tmp:
        engine = create_async_engine("sqlite+aiosqlite:///"+str(Path(tmp)/"eval.db"))
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            with patch.multiple(settings, MEMORY_SEMANTIC_ENABLED=False, MEMORY_DECISION_MODE="off"):
                fixtures = await m0.seed_fixtures(factory, legacy)
            async with AsyncOpenAI(base_url=config.base_url, api_key=config.api_key, max_retries=0, timeout=90) as client:
                for model, repetition, case_id, arm in answer_schedule(list(cases.values())):
                    identity = (model, repetition, case_id, arm)
                    if identity in completed:
                        continue
                    case = cases[case_id]
                    started = perf_counter()
                    context = await m0.assemble(factory, fixtures[case["family"]], case["family"],
                                                case["question"], arm, m0.AS_OF)
                    row = await generate_answer(client, model, case, arm, repetition, context, started)
                    row["sequence"] = len(report["answers"])
                    report["answers"].append(row)
                    m0.write_report(args.output, report)
                    print(json.dumps({"phase": "answers", "completed": len(report["answers"]),
                                      "planned": report["planned_answers"], "model": model,
                                      "arm": arm, "ok": row["ok"]}), flush=True)
        finally:
            await engine.dispose()
    report["phase"] = "judging"
    m0.write_report(args.output, report)
    semaphore = asyncio.Semaphore(4)
    async with AsyncOpenAI(base_url=config.base_url, api_key=config.api_key, max_retries=0, timeout=90) as client:
        async def judge_row(row):
            async with semaphore:
                judge = await grade(client, config.judge_model, row, cases[row["case_id"]], row["evaluated_context"])
                row.setdefault("judge_attempts", []).append(judge)
                apply_grade(row, judge)
                m0.write_report(args.output, report)
                print(json.dumps({"phase": "judging", "completed": sum(r.get("correct") is not None
                    for r in report["answers"]), "planned": report["planned_answers"], "ok": judge["ok"]}), flush=True)
        await asyncio.gather(*(judge_row(row) for row in report["answers"]
            if row.get("output") and not row.get("judge", {}).get("ok")))
        # Missing grades get one same-model serial retry; latency answers are never replaced.
        for row in report["answers"]:
            if row.get("output") and not row.get("judge", {}).get("ok"):
                await judge_row(row)
    report["phase"] = "completed"
    report["summary"] = m0.live_summary(report["answers"])
    report["acceptance"] = acceptance_metrics(report)
    m0.write_report(args.output, report)
    print(json.dumps({"phase": "completed", "thresholds_met": report["acceptance"]["engineering_thresholds_met"]}), flush=True)
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--offline", type=Path, required=True)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--validation-marker", type=Path, action="append", default=[])
    try:
        asyncio.run(run(parser.parse_args()))
    except Exception as error:
        # Do not expose exception messages/URLs/headers or provider error bodies.
        print(json.dumps({"error_type": type(error).__name__}), flush=True)
        raise SystemExit(2)
