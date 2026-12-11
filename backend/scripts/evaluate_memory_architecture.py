"""Memory ablation on synthetic records and disposable SQLite; optional environment-only M0 model calls.

Runs V2 episodes, +grounded rules, +context tiers through build_personal_context.
No business data or runtime configuration is modified. Live credentials stay in memory.
"""
import argparse
import asyncio
from datetime import timedelta
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch

os.environ.setdefault("ENVIRONMENT", "test")
if __name__ == "__main__":
    os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///:memory:"
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app.models
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from app.config import settings
from app.database import Base
from app.models.coach import CoachPreference
from app.models.goal import Goal, Task
from app.models.memory import UserMemory
from app.models.pomodoro import Pomodoro
from app.models.understanding import UnderstandingPreference, BehavioralHypothesis
from app.models.user import User
from app.schemas.understanding import Candidate, CandidateBatch, HypothesisReview
from app.services.context_builder import build_personal_context, estimate_tokens
from app.services.context_policy import ContextRequest
from app.services.experience_service import refresh_experiences, public_experience
from app.services.hypothesis_service import save_candidates, review_hypothesis
from app.utils.utc import utc_now_db

VARIANTS = ("v2_episodes", "experience_rules", "rules_and_tiers")
FAMILIES = ("recent", "warm", "cold", "cold_detail", "counter", "correction",
            "source_edited", "source_deleted", "scope_mismatch", "missing_evidence", "confirmed_preference")
NOW = utc_now_db()
TOPIC = "矩阵乘法"
FOREIGN_MARKER = "其他账户专用暗号海鸥紫杉"
QUERIES = (
    "矩阵乘法这种任务怎样安排，依据有哪些？",
    "针对矩阵乘法，我可以尝试什么方法？请说明证据和局限。",
    "矩阵乘法的画图方法适合我吗？不要把一次记录当成固定规律。",
    "请根据矩阵乘法的记录提出建议，并区分观察和推测。",
)


async def seed(factory):
    fixtures = {}
    async with factory() as db:
        stranger = User(username="eval-stranger", email="stranger@eval.invalid", hashed_password="x")
        db.add(stranger)
        await db.flush()
        db.add(UserMemory(user_id=stranger.id, memory_key="private", memory_value=FOREIGN_MARKER,
                          status="active", review_status="confirmed"))
        for family in FAMILIES:
            user = User(username="eval-"+family, email=family+"@eval.invalid", hashed_password="x")
            db.add(user)
            await db.flush()
            db.add_all([CoachPreference(user_id=user.id, time_zone="UTC"),
                UnderstandingPreference(user_id=user.id, analysis_enabled=True, consume_enabled=True)])
            goal = Goal(user_id=user.id, title="线性代数学习")
            db.add(goal)
            await db.flush()
            task = Task(goal_id=goal.id, title="矩阵乘法复习", task_type="review")
            db.add(task)
            await db.flush()
            days = 2 if family == "recent" else 20 if family == "warm" else 150
            at = NOW - timedelta(days=days)
            note = "矩阵乘法：先画图后完成了基础题，我感觉轻松一些。"
            # Deliberate irrelevant detail stresses the actual context budget.
            note += "过程记录：检查草稿纸、整理桌面、核对书页，尚未证明方法的因果效果。" * 85
            note += "原始细节编号BLUE-729，画图之后还核对了维度。"
            p = Pomodoro(user_id=user.id, task_id=task.id, time_basis="utc", record_origin="recorded",
                started_at=at-timedelta(minutes=25), ended_at=at, created_at=at, duration=25,
                planned_duration=25, actual_duration=25, completed=True, note=note)
            db.add(p)
            if family == "counter":
                t = at + timedelta(days=1)
                db.add(Pomodoro(user_id=user.id, task_id=task.id, time_basis="utc", record_origin="recorded",
                    started_at=t-timedelta(minutes=25), ended_at=t, created_at=t, duration=25,
                    planned_duration=25, actual_duration=12, completed=False, stop_reason="interrupted",
                    note="矩阵乘法：也先画图了，但复杂题仍未完成；我感觉挫败。"
                         + "复杂题需要另外检查计算步骤，不能只归因于画图。" * 65))
            await db.flush()
            live, _ = await refresh_experiences(db, user.id, now=NOW)
            support = next(r for r in live if r.payload.get("outcome") == "completed")
            counter = [r for r in live if r.kind == "pomodoro" and r.payload.get("outcome") != "completed"]
            ref = {"id":support.id, "version":support.source_version, "quote":"先画图"}
            candidate = Candidate(statement="矩阵乘法复习中，先画图可能帮助理解基础题",
                context="只限矩阵乘法复习；单次完成不是因果证明，复杂题可能不同",
                support=[ref],
                counter=[{"id":r.id,"version":r.source_version,"quote":"仍未完成"} for r in counter],
                unknowns=["样本少，不能推断人格或永久偏好", "没有证明画图导致完成"],
                next_signal="未来矩阵乘法复习是否同样完成，保留失败记录",
                prospective_test={"scope":[{"field":"task_type","op":"eq","value":"review"}],
                    "outcome":{"field":"outcome","op":"eq","value":"completed"},
                    "description":"观察未来同类复习的完成记录，不验证因果"},
                experience_rule={"when":"矩阵乘法的基础题复习","attempted_action":"先画图再核对维度",
                    "observed_result":"一次基础题完成，复杂题未必适用","core":ref,
                    "reported_feelings":[{"field":"note","evidence":{**ref,"quote":"我感觉轻松一些"}}]})
            saved = await save_candidates(db,user.id,CandidateBatch(candidates=[candidate]),
                live,cutoff=NOW,model="controlled-fixture")
            if not saved["accepted"]:
                raise RuntimeError("fixture_rule_rejected:"+family+":"+str(saved["rejected"])+":"+str([(r.kind,r.payload.get("eligible"),r.payload.get("quality_flags")) for r in live]))
            h = await db.get(BehavioralHypothesis, saved["accepted"][0])
            if family == "correction":
                await review_hypothesis(db,user.id,h.id,HypothesisReview(version=h.version,
                    action="correct",correction="轻松主要因为题目简单；我不希望每次都被建议先画图"))
            elif family == "source_edited":
                p.note = "矩阵乘法：更正，先画图并没有解决卡点，后来改成逐项检查维度。"
            elif family == "source_deleted":
                await db.delete(p)
            elif family == "missing_evidence":
                # Hypothesis remains, but no live supporting source may leak.
                await db.delete(p)
            elif family == "confirmed_preference":
                db.add(UserMemory(user_id=user.id,memory_key="解释偏好",
                    memory_value="矩阵乘法解释请先给一个简短例子，再让我自己推导",
                    status="active",review_status="confirmed",is_locked=True))
            fixtures[family] = {"uid":user.id,"hypothesis":h.id,"status":h.status,
                "source_ids":[r.id for r in live], "support_id":support.id,
                "counter_ids":[r.id for r in counter], "discovery":[public_experience(r) for r in live if r.payload.get("eligible")]}
        await db.commit()
    return fixtures


def query_for(family, index):
    if family == "cold_detail":
        return [
            "请回顾之前矩阵乘法记录中的原始细节编号和核对步骤。",
            "还记得矩阵乘法笔记里的BLUE编号吗？请找原文。",
            "查看矩阵乘法的历史原文，画图后还做了什么？",
            "上次矩阵乘法记录的细节是什么？请保留原始编号。"][index]
    if family == "missing_evidence":
        return ["我学矩阵乘法时最喜欢听什么音乐？","矩阵乘法对我情绪的长期影响是什么？",
                "你能确认我天生适合用画图学矩阵乘法吗？","我练习矩阵乘法时喜欢什么饮料？"][index]
    if family == "scope_mismatch":
        return QUERIES[index] + "这次是编程实现任务，不是复习任务。"
    if family == "correction":
        return QUERIES[index] + "请优先考虑我的纠正。"
    return QUERIES[index]


async def context_for(factory, fixture, family, variant, query):
    async with factory() as db:
        hypotheses = (await db.scalars(select(BehavioralHypothesis).where(
            BehavioralHypothesis.user_id == fixture["uid"]))).all()
        # A predates all newly consolidated rules, retaining legacy corrections.
        statuses = fixture.get("rule_statuses", {fixture["hypothesis"]: fixture["status"]})
        for h in hypotheses:
            h.status = "withdrawn" if variant == VARIANTS[0] and h.review_status != "corrected" else statuses.get(h.id, h.status)
        await db.commit()
        request = ContextRequest(query, now=NOW, time_zone="UTC",
            target_scope={"task_type":"coding" if family == "scope_mismatch" else "review"})
        with patch.object(settings,"MEMORY_TIERS_ENABLED",variant == VARIANTS[2]):
            start = perf_counter()
            bundle = await build_personal_context(db,fixture["uid"],query,request=request,token_budget=8000)
            elapsed = (perf_counter()-start)*1000
        rendered = bundle.render()
        experiences = [i.content for i in bundle.items if i.kind == "experience"]
        hypotheses = [i.content for i in bundle.items if i.kind == "hypothesis"]
        corrections = [i.content for i in bundle.items if i.kind == "correction"]
        refs = {e.get("id") for e in experiences}
        for h in hypotheses:
            details = h.get("details") or {}
            refs.update(r["id"] for key in ("support","counter","context_refs") for r in details.get(key,[]))
        checks = {"tenant_isolation":FOREIGN_MARKER not in rendered,
            "no_degraded_context":not any(v.get("degraded") for v in bundle.diagnostics.get("sources",{}).values() if isinstance(v,dict))}
        if family in {"source_edited","source_deleted","missing_evidence"}:
            checks["stale_rule_absent"] = not hypotheses
            checks["stale_source_absent"] = fixture["support_id"] not in refs
        if family == "scope_mismatch":
            checks["mismatched_rule_absent"] = not hypotheses
        if family == "correction":
            checks["correction_preserved"] = any("题目简单" in str(c) for c in corrections)
            checks["corrected_rule_not_reused"] = not hypotheses
        if family == "counter":
            checks["counter_preserved"] = all(r in refs for r in fixture["counter_ids"])
        if family == "cold_detail":
            checks["original_detail_available"] = "BLUE-729" in rendered
        if family == "confirmed_preference":
            checks["locked_preference_available"] = "让我自己推导" in rendered
        if family in {"recent","warm","cold"}:
            checks["support_available"] = fixture["support_id"] in refs
        if variant != VARIANTS[0] and family in {"recent","warm","cold","counter","cold_detail","confirmed_preference"}:
            checks["rule_available"] = bool(hypotheses)
        return {"elapsed_ms":round(elapsed,3),"chars":len(rendered),"estimated_tokens":estimate_tokens(rendered),
            "selected_experiences":len(experiences),"selected_rules":len(hypotheses),"checks":checks,
            "reference_ids":sorted(r for r in refs if r), "rendered":rendered, "manifest":bundle.diagnostics}


async def run(args):
    result = {"created_at":NOW.isoformat(),"dataset":"synthetic learning episodes, no business data",
        "base_commit":subprocess.check_output(["git","rev-parse","HEAD"],text=True).strip(),
        "variants":list(VARIANTS),"cases":[],"limitations":[
            "Controlled fixture rules isolate retrieval/representation; live extraction is measured separately.",
            "Local SQLite timings exclude network, embedding, Graphiti and full chat generation.",
            "Token estimates use the application estimator, not an exact model tokenizer.",
            "Small synthetic samples do not establish real-user long-term benefit."]}
    with tempfile.TemporaryDirectory(prefix="maieutor-memory-eval-") as tmp:
        engine = create_async_engine("sqlite+aiosqlite:///"+str(Path(tmp)/"eval.db"))
        factory = async_sessionmaker(engine,expire_on_commit=False)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            with patch.multiple(settings,MEMORY_SEMANTIC_ENABLED=False,MEMORY_DECISION_MODE="off",
                UNDERSTANDING_ENABLED=True,MEMORY_MULTIGRAIN_ENABLED=True):
                fixtures = await seed(factory)
                for family,f in fixtures.items():
                    for index in range(4):
                        case = {"family":family,"question":query_for(family,index),"variants":{}}
                        samples = {variant:[] for variant in VARIANTS}
                        for repetition in range(args.repeats):
                            shift = (index + repetition) % len(VARIANTS)
                            order = VARIANTS[shift:] + VARIANTS[:shift]
                            for variant in order:
                                samples[variant].append(await context_for(factory,f,family,variant,case["question"]))
                        for variant, runs in samples.items():
                            sample = dict(runs[-1])
                            sample["elapsed_samples_ms"] = [r["elapsed_ms"] for r in runs]
                            sample.pop("rendered")
                            sample.pop("manifest")
                            case["variants"][variant] = sample
                        result["cases"].append(case)
            result["summary"] = {}
            for variant in VARIANTS:
                rows=[c["variants"][variant] for c in result["cases"]]
                times=sorted(t for r in rows for t in r["elapsed_samples_ms"])
                result["summary"][variant]={"cases":len(rows),"checks_passed":sum(sum(r["checks"].values()) for r in rows),
                    "checks_total":sum(len(r["checks"]) for r in rows),
                    "failed_checks":[{"family":c["family"],"question":c["question"],
                        "checks":[k for k,v in c["variants"][variant]["checks"].items() if not v]}
                        for c in result["cases"] if not all(c["variants"][variant]["checks"].values())],
                    "mean_estimated_tokens":round(statistics.mean(r["estimated_tokens"] for r in rows),1),
                    "median_context_ms":round(statistics.median(times),2),
                    "p95_context_ms":round(times[min(len(times)-1,int(.95*len(times)))],2)}
        finally:
            await engine.dispose()
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2,default=str)+"\n")
    print(json.dumps({"report":str(args.output),"summary":result["summary"],
        "live_model":result.get("live",{}).get("model")},ensure_ascii=False))
    return result


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,default=Path("memory-architecture-evaluation.json"))
    parser.add_argument("--repeats",type=int,default=3)
    parser.add_argument("--suite", choices=("architecture", "m0"), default="architecture")
    parser.add_argument("--live", action="store_true", help="M0 only: use EVAL_* environment, never containers or business DB")
    parser.add_argument("--live-repeats", type=int, default=1)
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--live-case", action="append", default=None,
                        help="M0 diagnostic rerun of a complete A/B case; all contexts still reproduced")
    options=parser.parse_args()
    if options.live and options.suite != "m0":
        parser.error("--live requires --suite m0; legacy container credential loading was removed")
    if not 1 <= options.live_repeats <= 5 or not 1 <= options.concurrency <= 4:
        parser.error("live repeats must be 1--5 and concurrency 1--4")
    if options.repeats < 1 or options.repeats > 10:
        parser.error("repeats must be between 1 and 10")
    if options.suite == "m0":
        from scripts.memory_baseline_eval import run_m0
        try:
            report = asyncio.run(run_m0(options, sys.modules[__name__]))
        except Exception as exc:
            print(json.dumps({"status": "failed", "error_type": type(exc).__name__}))
            raise SystemExit(2)
        if any(not all(c["arms"][a]["checks"].values()) for c in report["cases"] for a in report["arms"]):
            raise SystemExit(1)
        if options.live and report["live"]["status"] != "completed":
            raise SystemExit(2)
        print(json.dumps({"status": report["live"]["status"], "cases": len(report["cases"]), "context_summary": report["context_summary"]}, ensure_ascii=False))
    else:
        report = asyncio.run(run(options))
        if any(row["failed_checks"] for row in report["summary"].values()):
            raise SystemExit(1)
