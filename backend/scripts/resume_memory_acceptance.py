"""Recover interrupted/transport-failed ABC triplets without choosing by score."""
from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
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
from scripts import evaluate_memory_acceptance as acceptance
from scripts import memory_baseline_eval as m0
from scripts.resume_memory_baseline import apply_grade, grade


def transport_received(row):
    return bool((row.get("ok") or row.get("transport_ok")) and
                row.get("end_to_end_ttft_ms") is not None)


def complete_triplet(rows):
    return (len(rows) == 3 and {row["arm"] for row in rows} == {"A","B","C"}
            and len({(r["model"],r["repetition"],r["case_id"]) for r in rows}) == 1
            and all(transport_received(row) for row in rows))


def install_triplet(selected, rows):
    """Only a complete same-time triplet can replace a partial/failed one."""
    if not complete_triplet(rows):
        return False
    selected.update({acceptance.key(row): row for row in rows})
    return True


async def run(args):
    config = m0.EvalConfig.from_env()
    for name in ("openai","httpx","httpcore"):
        logging.getLogger(name).setLevel(logging.CRITICAL)
    report = json.loads(args.output.read_text())
    if report["base_commit"] != subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip():
        raise ValueError("code_version_changed")
    if config.judge_model != report["judge_model"] or set(config.answer_models) != {acceptance.DS,acceptance.GPT}:
        raise ValueError("authorized_models_changed")
    for prompt, field in ((m0.ANSWER_PROMPT,"answer_prompt_sha256"),(m0.JUDGE_PROMPT,"judge_prompt_sha256")):
        if hashlib.sha256(prompt.encode()).hexdigest() != report["generation"][field]:
            raise ValueError("rubric_or_prompt_changed")
    for name,digest in report.get("working_tree_source_sha256",{}).items():
        if hashlib.sha256(Path(name).read_bytes()).hexdigest() != digest:
            raise ValueError("frozen_source_changed")
    report.setdefault("primary_answer_attempts",deepcopy(report["answers"]))
    extras = report.setdefault("extra_answer_attempts",[])
    batches = report.setdefault("answer_recovery_batches",[])
    report.setdefault("transport_recovery",{
        "started_at":datetime.now().astimezone().isoformat(),
        "harness_sha256":hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "reason":"Transient 502/503 and empty content; operator paused after 367 recorded attempts.",
        "policy":"Keep complete transport triplets regardless of score. Replace an incomplete triplet only with the first complete ABC retry. Archive every attempt. Invalid answer schema is a scored error, not a transport retry trigger.",
        "possible_unrecorded_cancelled_inflight_call":True,
        "max_group_attempts_per_run":2,"retry_cooldown_seconds":30,
    })
    if args.health_check:
        report["transport_recovery"]["health_checks"]=json.loads(args.health_check.read_text())
    report["phase"]="answer_recovery"
    selected={acceptance.key(row):row for row in report["answers"]}
    assert len(selected)==len(report["answers"])
    cases={case["id"]:case for case in report["offline"]["cases"]}
    schedule=acceptance.answer_schedule(list(cases.values()))
    acceptance.legacy.NOW=m0.AS_OF

    def checkpoint():
        report["answers"]=[selected[item] for item in schedule if item in selected]
        m0.write_report(args.output,report)

    checkpoint()
    with tempfile.TemporaryDirectory(prefix="maieutor-m-recovery-") as tmp:
        engine=create_async_engine("sqlite+aiosqlite:///"+str(Path(tmp)/"eval.db"))
        factory=async_sessionmaker(engine,expire_on_commit=False)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            with patch.multiple(settings,MEMORY_SEMANTIC_ENABLED=False,MEMORY_DECISION_MODE="off"):
                fixtures=await m0.seed_fixtures(factory,acceptance.legacy)
            async with AsyncOpenAI(base_url=config.base_url,api_key=config.api_key,max_retries=0,timeout=90) as client:
                for offset in range(0,len(schedule),3):
                    identities=schedule[offset:offset+3]
                    current=[selected[item] for item in identities if item in selected]
                    if complete_triplet(current):
                        continue
                    succeeded=False
                    for attempt in range(2):
                        if attempt:
                            await asyncio.sleep(30)
                        model,repetition,case_id,_=identities[0]
                        case=cases[case_id]
                        batch={"model":model,"case_id":case_id,"repetition":repetition,
                               "attempt_indices":[],"status":"running"}
                        batches.append(batch)
                        rows=[]
                        for _,_,_,arm in identities:
                            start=perf_counter()
                            context=await m0.assemble(factory,fixtures[case["family"]],case["family"],
                                                       case["question"],arm,m0.AS_OF)
                            row=await acceptance.generate_answer(client,model,case,arm,repetition,context,start)
                            row["sequence"]=len(report["primary_answer_attempts"])+len(extras)
                            row["recovery_batch"]=len(batches)-1
                            extras.append(row)
                            batch["attempt_indices"].append(len(extras)-1)
                            rows.append(row)
                            checkpoint()
                        if install_triplet(selected,rows):
                            batch["status"]="selected_complete"
                            checkpoint()
                            succeeded=True
                            print(json.dumps({"phase":"answer_recovery",
                                "complete_samples":sum(complete_triplet([selected[x] for x in schedule[i:i+3] if x in selected])*3
                                    for i in range(0,len(schedule),3)),
                                "planned":len(schedule),"attempts":len(report["primary_answer_attempts"])+len(extras)}),flush=True)
                            break
                        batch["status"]="transport_failed"
                        checkpoint()
                        print(json.dumps({"phase":"group_transport_failure","case_id":case_id,"attempt":attempt+1}),flush=True)
                    if not succeeded:
                        report["phase"]="blocked_channel"
                        checkpoint()
                        raise ValueError("channel_still_unavailable")
        finally:
            await engine.dispose()
    report["phase"]="judging"
    checkpoint()
    judge_concurrency=getattr(args,"judge_concurrency",4)
    if judge_concurrency not in (1,2,4):
        raise ValueError("invalid_judge_concurrency")
    report.setdefault("grading_recovery_runs",[]).append({
        "started_at":datetime.now().astimezone().isoformat(),
        "model":config.judge_model,"concurrency":judge_concurrency,
        "harness_sha256":hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "policy":"Retain successful grades including negative grades; retry only missing or transport-failed grades.",
    })
    checkpoint()
    semaphore=asyncio.Semaphore(judge_concurrency)
    async with AsyncOpenAI(base_url=config.base_url,api_key=config.api_key,max_retries=0,timeout=90) as client:
        async def judge_row(row):
            async with semaphore:
                result=await grade(client,config.judge_model,row,cases[row["case_id"]],row["evaluated_context"])
                row.setdefault("judge_attempts",[]).append(result)
                apply_grade(row,result)
                checkpoint()
                print(json.dumps({"phase":"judging","completed":sum(r.get("correct") is not None for r in report["answers"]),
                                  "planned":len(schedule),"ok":result["ok"]}),flush=True)
                return result

        async def serial_pass(rows):
            consecutive_failures=0
            for row in rows:
                result=await judge_row(row)
                consecutive_failures=0 if result["ok"] else consecutive_failures+1
                if consecutive_failures>=2:
                    report["phase"]="blocked_judging"
                    checkpoint()
                    raise ValueError("judge_channel_still_unavailable")
                if not result["ok"]:
                    await asyncio.sleep(30)

        pending=[row for row in report["answers"] if row.get("output") and not row.get("judge",{}).get("ok")]
        if judge_concurrency==1:
            await serial_pass(pending)
        else:
            await asyncio.gather(*(judge_row(row) for row in pending))
        failed=[r for r in report["answers"] if r.get("output") and not r.get("judge",{}).get("ok")]
        if failed:
            await asyncio.sleep(30)
        if judge_concurrency==1:
            await serial_pass(failed)
        else:
            for row in failed:
                await judge_row(row)
    report["phase"]="completed"
    report["summary"]=m0.live_summary(report["answers"])
    report["acceptance"]=acceptance.acceptance_metrics(report)
    checkpoint()
    print(json.dumps({"phase":"completed","thresholds_met":report["acceptance"]["engineering_thresholds_met"]}),flush=True)


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--health-check",type=Path)
    parser.add_argument("--judge-concurrency",type=int,choices=(1,2,4),default=4)
    try:
        asyncio.run(run(parser.parse_args()))
    except Exception as error:
        print(json.dumps({"error_type":type(error).__name__}),flush=True)
        raise SystemExit(2)
