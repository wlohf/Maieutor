"""Tests for Module A:
- Strict Learner DNA eligibility guard (MIN_SUBSTANTIVE_USER_TURNS = 8, even with force=True)
- Automatic wakeup helper (maybe_queue_learner_dna_distillation) & chat_progress hook
- Rich positive/negative feedback ingestion (WrongQuestion, ConversationSummary,
  ChapterQuizAttempt, OutputEvaluation) & feedback-accelerated refresh cadence
- Mental-model evolution schema (mental_model_shifts), forbidden-trait filtering,
  cross-chapter transfer rendering, strict anti-spoiler independent mode, and SKILL.md export
- Memory router contracts: GET /learner-dna, POST /learner-dna/refresh, PUT /learner-dna
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
import json
from types import SimpleNamespace

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.auth import get_current_user
from app.database import Base, _configure_sqlite_connection, get_db
from app.models.agent import AgentJob
from app.models.chapter_quiz import ChapterQuizAttempt
from app.models.chat import ChatConversation, ChatMessage
from app.models.material import Chapter, Material
from app.models.memory import ConversationSummary, UserMemory
from app.models.progress import OutputEvaluation
from app.models.question import Question, WrongQuestion
from app.models.user import User
from app.routers.memory import router as memory_router
from app.services.chat_progress import save_chat_progress
from app.services.learner_dna_distillation_service import (
    LEARNER_DNA_AGENT,
    LEARNER_DNA_MEMORY_KEY,
    MIN_SUBSTANTIVE_USER_TURNS,
    _collect_learner_snapshot,
    assess_learner_dna_eligibility,
    export_learner_dna_skill_md,
    get_learner_dna,
    maybe_queue_learner_dna_distillation,
    render_learner_dna_prompt,
    run_learner_dna_distillation,
    sanitize_learner_dna,
)

NOW = datetime(2026, 12, 20, 10, 0, 0)


class _StubChatProvider:
    def __init__(self, reply_obj: dict) -> None:
        self.model = "stub-dna-model"
        self._reply_obj = reply_obj
        self.calls: list[dict] = []

    async def chat(self, messages, system_prompt=None, temperature=None, max_tokens=None):
        self.calls.append({
            "messages": messages,
            "system_prompt": system_prompt,
            "max_tokens": max_tokens,
        })
        return json.dumps(self._reply_obj, ensure_ascii=False)


def _sample_dna_reply(*, version_tag: str = "v1") -> dict:
    return {
        "absorption_style": f"先用生活反例建立直觉再进入推导（{version_tag}）。",
        "voice_and_boundaries": {
            "preferred_tone": "精炼直接，先抛结论再拆步骤",
            "avoid": ["堆砌术语", "空洞夸奖"],
            "visual_preference": "遇到函数性质先画一张小示意图",
        },
        "recurring_blind_spots": [
            {"pattern": "应用介值定理时容易漏查闭区间连续性前提", "evidence_count": 3, "scope": "微积分"},
        ],
        "mental_model_shifts": [
            {
                "current_habit": "习惯只靠背公式套题，忽略定理成立边界",
                "gentle_shift": "先肯定其快速抓公式的直觉，再给一个仅破环边界条件的反例引发自发检查",
                "scope": "高等数学",
            }
        ],
        "study_rhythm": "晚间 20:00-22:00 适合 30 分钟连续推进",
        "calibration_shots": [
            {
                "good_example": "用温度从零下升到零上必经过 0 度举例后立刻理解",
                "bad_example": "一上来贴三段形式化证明",
            }
        ],
        "honest_limits": ["仅覆盖近期已记录学科互动，不代表未学领域水平"],
    }


async def _make_db(tmp_path, name: str):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / name}")
    event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    return engine, sessions


def _build_memory_app(sessions, current_user: User) -> FastAPI:
    app = FastAPI()
    app.include_router(memory_router, prefix="/api/memory")

    async def _override_db():
        async with sessions() as db:
            yield db

    async def _override_user():
        return current_user

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = _override_user
    return app


@pytest.mark.asyncio
async def test_sparse_user_strict_eligibility_guard_and_router_endpoints(tmp_path, monkeypatch):
    engine, sessions = await _make_db(tmp_path, "sparse_guard.db")
    wakeups: list[str] = []
    monkeypatch.setattr(
        "app.services.coach_idle_digest_worker.trigger_idle_digest_wakeup",
        lambda reason="wakeup": wakeups.append(reason) or True,
    )
    try:
        async with sessions.begin() as db:
            user = User(id=1, username="alice", email="alice@test.invalid", hashed_password="x")
            db.add(user)
            await db.flush()
            conv = ChatConversation(id=1, user_id=1, title="微积分入门")
            db.add(conv)
            await db.flush()
            # 3 substantive turns (>= 6 chars) + 2 tiny filler turns (< 6 chars, must NOT count)
            for i in range(3):
                db.add(ChatMessage(
                    conversation_id=1,
                    role="user",
                    status="completed",
                    content=f"这是第 {i + 1} 轮有效的学习提问内容",
                    created_at=NOW - timedelta(minutes=30 - i),
                ))
            db.add(ChatMessage(
                conversation_id=1, role="user", status="completed", content="好的", created_at=NOW,
            ))
            db.add(ChatMessage(
                conversation_id=1, role="user", status="completed", content="ok!", created_at=NOW,
            ))

        # 1) Direct service eligibility & force=True must STILL block when no DNA exists
        async with sessions() as db:
            elig = await assess_learner_dna_eligibility(db, 1, now=NOW)
            assert elig == {
                "eligible": False,
                "turn_count": 3,
                "min_turns": MIN_SUBSTANTIVE_USER_TURNS,
                "has_existing_dna": False,
                "reason": "insufficient_turns",
            }
            snap_force = await _collect_learner_snapshot(db, 1, now=NOW, force=True)
            assert snap_force == {
                "eligible": False,
                "reason": "insufficient_turns",
                "turn_count": 3,
            }

        provider = _StubChatProvider(_sample_dna_reply())
        res_force = await run_learner_dna_distillation(
            sessions, 1, now=NOW, provider_override=provider, force=True,
        )
        assert res_force == {"status": "skipped", "reason": "insufficient_turns"}
        assert len(provider.calls) == 0

        # 2) Router endpoints: GET reports eligible=False, turn_count=3, min_turns=8; POST refresh returns 400
        app = _build_memory_app(sessions, user)
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r_get = await client.get("/api/memory/learner-dna")
            assert r_get.status_code == 200
            data_get = r_get.json()
            assert data_get["ready"] is False
            assert data_get["eligible"] is False
            assert data_get["turn_count"] == 3
            assert data_get["min_turns"] == 8
            assert data_get["job_status"] == "idle"
            assert data_get["item"] is None

            r_ref = await client.post("/api/memory/learner-dna/refresh")
            assert r_ref.status_code == 400
            assert "8" in r_ref.json()["detail"]
            assert "3/8" in r_ref.json()["detail"]

            r_exp = await client.get("/api/memory/learner-dna/export-skill")
            assert r_exp.status_code == 404

        # Zero AgentJobs created and zero wakeups triggered for sparse user
        async with sessions() as db:
            jobs = list((await db.scalars(select(AgentJob))).all())
            assert jobs == []
        assert wakeups == []

        # 3) Cross the 8-turn threshold -> GET reports eligible=True, POST refresh queues & wakes
        async with sessions.begin() as db:
            for i in range(5):
                db.add(ChatMessage(
                    conversation_id=1,
                    role="user",
                    status="completed",
                    content=f"继续深入追问第 {i + 4} 个概念的直觉与边界",
                    created_at=NOW - timedelta(minutes=15 - i),
                ))

        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            r_get2 = await client.get("/api/memory/learner-dna")
            assert r_get2.status_code == 200
            d2 = r_get2.json()
            assert d2["eligible"] is True
            assert d2["turn_count"] == 8
            assert d2["min_turns"] == 8

            r_ref2 = await client.post("/api/memory/learner-dna/refresh")
            assert r_ref2.status_code == 200
            d_ref2 = r_ref2.json()
            assert d_ref2["queued"] is True
            assert d_ref2["job_status"] == "pending"
            assert wakeups == ["learner_dna_manual_refresh"]

            # PUT /learner-dna accepts mental_model_shifts
            r_put = await client.put(
                "/api/memory/learner-dna",
                json={
                    "absorption_style": "喜欢先看反例再推导",
                    "mental_model_shifts": [
                        {
                            "current_habit": "容易把必要条件当成充分条件",
                            "gentle_shift": "先肯定其推演速度，再给一个反例对照边界",
                            "scope": "逻辑推理",
                        }
                    ],
                },
            )
            assert r_put.status_code == 200
            item = r_put.json()["item"]
            assert len(item["dna"]["mental_model_shifts"]) == 1
            assert item["dna"]["mental_model_shifts"][0]["scope"] == "逻辑推理"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_maybe_queue_auto_wakeup_and_chat_progress_hook(tmp_path, monkeypatch):
    engine, sessions = await _make_db(tmp_path, "auto_wakeup.db")
    wakeups: list[str] = []

    def _fake_wakeup(reason: str = "wakeup") -> bool:
        wakeups.append(reason)
        return True

    monkeypatch.setattr(
        "app.services.coach_idle_digest_worker.trigger_idle_digest_wakeup",
        _fake_wakeup,
    )
    # Run scheduled call_later callbacks immediately for deterministic assertions
    loop = asyncio.get_running_loop()
    scheduled_delays: list[float] = []
    orig_call_later = loop.call_later

    def _immediate_call_later(delay, callback, *args, context=None):
        scheduled_delays.append(delay)
        callback(*args)
        return orig_call_later(0, lambda: None)

    monkeypatch.setattr(loop, "call_later", _immediate_call_later)

    try:
        async with sessions.begin() as db:
            db.add(User(id=1, username="bob", email="bob@test.invalid", hashed_password="x"))
            await db.flush()
            db.add(ChatConversation(id=1, user_id=1, title="线性代数"))
            await db.flush()
            for i in range(6):
                db.add(ChatMessage(
                    conversation_id=1,
                    role="user",
                    status="completed",
                    content=f"请问矩阵特征值的几何意义第 {i + 1} 轮讨论",
                    created_at=NOW - timedelta(minutes=20 - i),
                ))

        # Below threshold (6 < 8) -> skips without creating AgentJob or wakeup
        async with sessions.begin() as db:
            queued_sparse = await maybe_queue_learner_dna_distillation(
                db, 1, reason="chat_turn", now=NOW, wakeup=True,
            )
            assert queued_sparse is False
        async with sessions() as db:
            assert list((await db.scalars(select(AgentJob))).all()) == []
        assert wakeups == []

        # Add 1 more user turn (now 7 turns), then complete the 8th turn via save_chat_progress!
        async with sessions.begin() as db:
            db.add(ChatMessage(
                conversation_id=1,
                role="user",
                status="completed",
                content="这是第 7 轮完整的线性代数概念追问",
                created_at=NOW - timedelta(minutes=5),
            ))

        body = SimpleNamespace(
            conversation_id=1,
            study_session_id=None,
            turn_id="turn-auto-dna-8",
            message="请用二维旋转缩放的直观反例帮我理解第 8 轮特征向量问题",
            image_data=None,
            chat_mode="normal",
            replace_reply_id=None,
            action=None,
            model_dump=lambda mode="json": {
                "conversation_id": 1,
                "turn_id": "turn-auto-dna-8",
                "message": "请用二维旋转缩放的直观反例帮我理解第 8 轮特征向量问题",
                "chat_mode": "normal",
            },
        )
        await save_chat_progress(body=body, user_id=1, sessionmaker=sessions)
        await save_chat_progress(
            body=body,
            user_id=1,
            content="我们先从拉伸方向不变的向量说起……",
            status="completed",
            sessionmaker=sessions,
        )

        # save_chat_progress should have auto-queued 1 pending learner_dna job and woken idle worker!
        async with sessions() as db:
            dna_jobs = list((await db.scalars(
                select(AgentJob).where(
                    AgentJob.user_id == 1,
                    AgentJob.agent == LEARNER_DNA_AGENT,
                )
            )).all())
            assert len(dna_jobs) == 1
            assert dna_jobs[0].status == "pending"
            assert dna_jobs[0].payload == {"reason": "chat_turn", "force": False}
        assert "learner_dna_chat_turn" in wakeups
        assert any(d == 1.0 for d in scheduled_delays)

        # Second call while job is already pending must return False without duplicate wakeup
        prev_wakeup_count = len(wakeups)
        async with sessions.begin() as db:
            dup = await maybe_queue_learner_dna_distillation(
                db, 1, reason="chat_turn", now=NOW, wakeup=True,
            )
            assert dup is False
        assert len(wakeups) == prev_wakeup_count
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_rich_feedback_ingestion_isolation_and_cadence_refresh(tmp_path):
    engine, sessions = await _make_db(tmp_path, "feedback_dna.db")
    try:
        async with sessions.begin() as db:
            db.add(User(id=1, username="carol", email="carol@test.invalid", hashed_password="x"))
            db.add(User(id=2, username="dave", email="dave@test.invalid", hashed_password="x"))
            await db.flush()

            mat1 = Material(id=1, user_id=1, title="高等数学.pdf", file_type="pdf")
            mat2 = Material(id=2, user_id=2, title="他人教材.pdf", file_type="pdf")
            db.add_all([mat1, mat2])
            await db.flush()
            ch1 = Chapter(id=1, material_id=1, title="第一章 极限与连续", order_index=1)
            ch2 = Chapter(id=2, material_id=2, title="他人章节", order_index=1)
            db.add_all([ch1, ch2])
            await db.flush()

            conv1 = ChatConversation(id=1, user_id=1, title="连续性讨论")
            conv2 = ChatConversation(id=2, user_id=2, title="他人对话")
            db.add_all([conv1, conv2])
            await db.flush()

            for i in range(9):
                db.add(ChatMessage(
                    conversation_id=1,
                    role="user",
                    status="completed",
                    content=f"请结合反例讲解第 {i + 1} 个闭区间连续性问题",
                    created_at=NOW - timedelta(minutes=40 - i),
                ))

            # 1) WrongQuestion (active recent, retracted, stale >60d, other user)
            q_active = Question(id=1, user_id=1, chapter_id=1, question_type="short_answer", content="判断函数在开区间是否必有零点")
            q_retracted = Question(id=2, user_id=1, chapter_id=1, question_type="short_answer", content="已撤回错题内容不应出现")
            q_stale = Question(id=3, user_id=1, chapter_id=1, question_type="short_answer", content="超过六十天的旧错题不应出现")
            q_other = Question(id=4, user_id=2, chapter_id=2, question_type="short_answer", content="其他用户私密错题绝不可泄露")
            db.add_all([q_active, q_retracted, q_stale, q_other])
            await db.flush()

            db.add_all([
                WrongQuestion(
                    id=10, user_id=1, question_id=1, wrong_count=3,
                    knowledge_point="介值定理", error_type="边界遗漏", tags="微积分,闭区间",
                    mastery_status="not_mastered", recall_difficulty="hard",
                    first_wrong_at=NOW - timedelta(days=5), last_wrong_at=NOW - timedelta(days=1),
                    created_at=NOW - timedelta(days=5),
                ),
                WrongQuestion(
                    id=11, user_id=1, question_id=2, wrong_count=5,
                    knowledge_point="误判撤回知识点", error_type="概念混淆",
                    retracted_at=NOW - timedelta(days=1),
                    last_wrong_at=NOW - timedelta(days=2), created_at=NOW - timedelta(days=2),
                ),
                WrongQuestion(
                    id=12, user_id=1, question_id=3, wrong_count=4,
                    knowledge_point="超期旧错题", error_type="推导疏忽",
                    last_wrong_at=NOW - timedelta(days=90), created_at=NOW - timedelta(days=90),
                ),
                WrongQuestion(
                    id=13, user_id=2, question_id=4, wrong_count=9,
                    knowledge_point="他人隐私盲点", error_type="概念混淆",
                    last_wrong_at=NOW - timedelta(days=1), created_at=NOW - timedelta(days=1),
                ),
            ])

            # 2) ConversationSummary misconceptions & confusions (+ broken JSON safety + other user)
            db.add_all([
                ConversationSummary(
                    id=20, user_id=1, conversation_id=1,
                    misconceptions=json.dumps(["误以为端点异号就能推导出唯一零点"], ensure_ascii=False),
                    confusions=json.dumps(["分不清闭区间连续与开区间可导的差别"], ensure_ascii=False),
                    updated_at=NOW - timedelta(hours=2), created_at=NOW - timedelta(hours=2),
                ),
                ConversationSummary(
                    id=21, user_id=1, conversation_id=1,
                    misconceptions="{invalid json",
                    confusions="not-a-list",
                    updated_at=NOW - timedelta(hours=3), created_at=NOW - timedelta(hours=3),
                ),
                ConversationSummary(
                    id=22, user_id=2, conversation_id=2,
                    misconceptions=json.dumps(["他人误解绝不可泄露"], ensure_ascii=False),
                    updated_at=NOW - timedelta(hours=1), created_at=NOW - timedelta(hours=1),
                ),
            ])

            # 3) ChapterQuizAttempt completed with wrong/partial items (ignore correct!)
            db.add(ChapterQuizAttempt(
                id=30, user_id=1, chapter_id=1, attempt_id="att-1", status="completed",
                score=66.7,
                grade_json={
                    "score": 66.7,
                    "items": [
                        {"index": 0, "verdict": "correct", "explanation": "全对项说明不应进入错因列表"},
                        {"index": 1, "verdict": "partial", "explanation": "写出了异号条件但漏掉了闭区间连续性前提"},
                        {"index": 2, "verdict": "wrong", "explanation": "把必要条件反向当成了充分条件导致结论过度推断"},
                    ],
                },
                submitted_at=NOW - timedelta(hours=1),
                created_at=NOW - timedelta(hours=2),
                updated_at=NOW - timedelta(hours=1),
            ))

            # 4) OutputEvaluation positive strengths & negative gaps
            db.add(OutputEvaluation(
                id=40, user_id=1, attempt_id="eval-1", score=78, verdict="接近通过",
                strengths=json.dumps(["善于用生活类比把抽象定理讲清"], ensure_ascii=False),
                gaps=json.dumps(["推导步骤经常跳过前提验证"], ensure_ascii=False),
                created_at=NOW - timedelta(hours=1),
            ))

        # Initial distillation captures ALL 4 rich feedback streams and isolates owner/retracted/stale
        provider = _StubChatProvider(_sample_dna_reply(version_tag="v1"))
        res1 = await run_learner_dna_distillation(sessions, 1, now=NOW, provider_override=provider)
        assert res1["status"] == "completed"
        assert res1["version"] == 1
        assert len(provider.calls) == 1

        sent_payload = json.loads(provider.calls[0]["messages"][0]["content"])
        assert len(sent_payload["wrong_questions"]) == 1
        assert sent_payload["wrong_questions"][0]["id"] == 10
        assert sent_payload["wrong_questions"][0]["error_type"] == "边界遗漏"
        assert "判断函数在开区间是否必有零点" in sent_payload["wrong_questions"][0]["question"]
        assert len(sent_payload["conversation_misconceptions"]) == 1
        assert "误以为端点异号就能推导出唯一零点" in sent_payload["conversation_misconceptions"][0]["misconceptions"]
        assert "分不清闭区间连续与开区间可导的差别" in sent_payload["conversation_misconceptions"][0]["confusions"]
        assert len(sent_payload["quiz_feedback"]) == 1
        wrong_expls = [x["explanation"] for x in sent_payload["quiz_feedback"][0]["wrong_items"]]
        assert len(wrong_expls) == 2
        assert any("漏掉了闭区间连续性前提" in e for e in wrong_expls)
        assert not any("全对项说明" in e for e in wrong_expls)
        assert len(sent_payload["output_evaluations"]) == 1
        assert "善于用生活类比把抽象定理讲清" in sent_payload["output_evaluations"][0]["strengths"]
        assert "推导步骤经常跳过前提验证" in sent_payload["output_evaluations"][0]["gaps"]

        raw_prompt_str = provider.calls[0]["messages"][0]["content"]
        assert "已撤回错题内容不应出现" not in raw_prompt_str
        assert "超过六十天的旧错题不应出现" not in raw_prompt_str
        assert "其他用户私密错题绝不可泄露" not in raw_prompt_str
        assert "他人误解绝不可泄露" not in raw_prompt_str

        # Persisted metadata tracks wrong_question_ids and feedback_signal_count
        async with sessions() as db:
            dna_row = await db.scalar(
                select(UserMemory).where(
                    UserMemory.user_id == 1,
                    UserMemory.memory_key == LEARNER_DNA_MEMORY_KEY,
                )
            )
            assert dna_row is not None
            meta = json.loads(dna_row.evidence or "{}")
            assert meta["wrong_question_ids"] == [10]
            assert meta["feedback_signal_count"] == 7  # 1 wq + 2 summary + 2 quiz misses + 2 eval (strength+gap)

        # Cadence Test A: unchanged immediately -> skipped unchanged
        res_same = await run_learner_dna_distillation(sessions, 1, now=NOW + timedelta(minutes=5), provider_override=provider)
        assert res_same == {"status": "skipped", "reason": "unchanged"}

        # Cadence Test B: 1 new normal turn at +1h -> cooldown (6h normal wait)
        async with sessions.begin() as db:
            db.add(ChatMessage(
                conversation_id=1, role="user", status="completed",
                content="再问一个普通的新问题看看冷却时间",
                created_at=NOW + timedelta(minutes=50),
            ))
        res_cd = await run_learner_dna_distillation(sessions, 1, now=NOW + timedelta(hours=1), provider_override=provider)
        assert res_cd == {"status": "skipped", "reason": "cooldown"}

        # Cadence Test C: at +7h with only 1 new turn (< DELTA_TURNS_FOR_REFRESH=6) -> insufficient_delta
        res_delta = await run_learner_dna_distillation(sessions, 1, now=NOW + timedelta(hours=7), provider_override=provider)
        assert res_delta == {"status": "skipped", "reason": "insufficient_delta"}

        # Cadence Test D: NEW negative feedback arrives -> blocked at +10m (30m debounce),
        # allowed at +35m (bypasses 6h wait and 6-turn delta)!
        async with sessions.begin() as db:
            q_new = Question(id=5, user_id=1, chapter_id=1, question_type="short_answer", content="中值定理开区间可导前提判断")
            db.add(q_new)
            await db.flush()
            db.add(WrongQuestion(
                id=15, user_id=1, question_id=5, wrong_count=2,
                knowledge_point="拉格朗日中值定理", error_type="边界遗漏",
                last_wrong_at=NOW + timedelta(minutes=8), created_at=NOW + timedelta(minutes=8),
            ))

        res_debounce = await run_learner_dna_distillation(
            sessions, 1, now=NOW + timedelta(minutes=10), provider_override=provider,
        )
        assert res_debounce == {"status": "skipped", "reason": "cooldown"}

        # At +35 min: maybe_queue_learner_dna_distillation enqueues AND distillation runs v2!
        async with sessions.begin() as db:
            should_q = await maybe_queue_learner_dna_distillation(
                db, 1, reason="feedback_test", now=NOW + timedelta(minutes=35), wakeup=False,
            )
            assert should_q is True

        provider._reply_obj = _sample_dna_reply(version_tag="v2")
        res2 = await run_learner_dna_distillation(
            sessions, 1, now=NOW + timedelta(minutes=35), provider_override=provider,
        )
        assert res2["status"] == "completed"
        assert res2["version"] == 2
        assert len(provider.calls) == 2

        # Cadence Test E: +6 new normal turns after +6h30m triggers standard refresh (v3)
        base_t2 = NOW + timedelta(minutes=35)
        async with sessions.begin() as db:
            for i in range(6):
                db.add(ChatMessage(
                    conversation_id=1, role="user", status="completed",
                    content=f"跨章节学习第 {i + 1} 轮普通对话内容",
                    created_at=base_t2 + timedelta(hours=1, minutes=i),
                ))
        provider._reply_obj = _sample_dna_reply(version_tag="v3")
        res3 = await run_learner_dna_distillation(
            sessions, 1, now=base_t2 + timedelta(hours=6, minutes=5), provider_override=provider,
        )
        assert res3["status"] == "completed"
        assert res3["version"] == 3
    finally:
        await engine.dispose()


def test_mental_model_shifts_sanitization_rendering_antispoyer_and_skill_export():
    # 1) Sanitization filters forbidden traits and caps at 3 items; backward compatible when omitted
    legacy = sanitize_learner_dna({
        "absorption_style": "先看案例再推公式",
        "voice_and_boundaries": {"preferred_tone": "直接", "avoid": ["套话"], "visual_preference": "画图"},
    }, version=1)
    assert legacy["mental_model_shifts"] == []

    sanitized = sanitize_learner_dna({
        "absorption_style": "先用生活类比建立直觉再进入严谨定义",
        "voice_and_boundaries": {
            "preferred_tone": "克制直接",
            "avoid": ["堆砌术语", "说教语气"],
            "visual_preference": "先画因果箭头图帮助定位",
        },
        "recurring_blind_spots": [
            {"pattern": "容易忽略定理的闭区间前提", "evidence_count": 3, "scope": "微积分"},
        ],
        "mental_model_shifts": [
            {
                "current_habit": "习惯只盯公式记忆而不检查边界条件",
                "gentle_shift": "先肯定其抓核心公式的速度，再用反例轻推其检查前提边界",
                "scope": "高等数学",
            },
            {
                "current_habit": "智商不够导致总记不住推导",  # forbidden trait -> MUST drop
                "gentle_shift": "慢慢引导",
                "scope": "数学",
            },
            {
                "current_habit": "面对新题容易僵化套旧模板",
                "gentle_shift": "天生不适合灵活迁移",  # forbidden trait -> MUST drop
                "scope": "物理",
            },
            {
                "current_habit": "习惯线性逐字通读，缺少先搭骨架的意识",
                "gentle_shift": "顺应其细致习惯，在每段结尾自然追问一句主线联系",
                "scope": "通用阅读",
            },
        ],
        "study_rhythm": "晚间专注度最高，适合 30 分钟块",
        "calibration_shots": [
            {"good_example": "用温度穿过零点类比介值定理立刻秒懂", "bad_example": "先列三段形式化定义"},
        ],
        "honest_limits": ["仅基于近期已学章节"],
    }, version=2)

    assert len(sanitized["mental_model_shifts"]) == 2
    habits = [s["current_habit"] for s in sanitized["mental_model_shifts"]]
    assert "习惯只盯公式记忆而不检查边界条件" in habits
    assert "习惯线性逐字通读，缺少先搭骨架的意识" in habits
    assert not any("智商" in h for h in habits)
    assert not any("天生不适合" in s["gentle_shift"] for s in sanitized["mental_model_shifts"])

    # 2) Normal mode prompt includes mental_model_shifts + cross-chapter transfer guidance + visual/shots
    normal_prompt = render_learner_dna_prompt(sanitized, independent=False)
    assert "思维模型潜移默化升级（先顺应再轻推，绝不说教）" in normal_prompt
    assert "习惯只盯公式记忆而不检查边界条件" in normal_prompt
    assert "用反例轻推其检查前提边界" in normal_prompt
    assert "跨章节自然承接" in normal_prompt
    assert "先画因果箭头图帮助定位" in normal_prompt
    assert "用温度穿过零点类比介值定理" in normal_prompt
    assert "晚间专注度最高" in normal_prompt
    assert len(normal_prompt) <= 2100

    # 3) Independent mode strictly strips spoiler-prone fields AND mental_model_shifts!
    indep_prompt = render_learner_dna_prompt(sanitized, independent=True)
    assert "容易忽略定理的闭区间前提" in indep_prompt
    assert "堆砌术语" in indep_prompt
    assert "克制直接" in indep_prompt
    assert "独立复测边界" in indep_prompt
    assert "先画因果箭头图帮助定位" not in indep_prompt
    assert "晚间专注度最高" not in indep_prompt
    assert "用温度穿过零点类比介值定理" not in indep_prompt
    assert "思维模型潜移默化升级" not in indep_prompt
    assert "习惯只盯公式记忆而不检查边界条件" not in indep_prompt
    assert "用反例轻推其检查前提边界" not in indep_prompt
    assert "跨章节自然承接" not in indep_prompt

    # 4) Portable SKILL.md export includes mental_model_shifts when present and omits when empty
    md_with_shifts = export_learner_dna_skill_md(sanitized, label="carol-dna")
    assert "思维模型潜移默化演进" in md_with_shifts
    assert "习惯只盯公式记忆而不检查边界条件" in md_with_shifts
    assert "用反例轻推其检查前提边界" in md_with_shifts
    assert "诚实边界" in md_with_shifts

    md_without_shifts = export_learner_dna_skill_md(legacy, label="legacy-dna")
    assert "思维模型潜移默化演进" not in md_without_shifts
    assert "诚实边界" in md_without_shifts
