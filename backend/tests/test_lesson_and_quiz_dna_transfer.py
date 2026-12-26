"""Tests for Module C: cross-chapter Learner DNA transfer in chapter_lesson & anti-spoiler chapter quizzes."""
from __future__ import annotations

import json
import tempfile
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401
from app.database import Base
from app.models.agent import AgentJob
from app.models.chat import ChatConversation, ChatMessage
from app.models.chapter_quiz import ChapterQuizAttempt
from app.models.material import Chapter, Material
from app.models.memory import UserMemory
from app.models.question import WrongQuestion
from app.models.user import User
from app.services import chapter_lesson as prep
from app.services import chapter_quiz_service as quiz_service
from app.services import learner_dna_distillation_service as dna_service
from app.services.chapter_quiz_ai import generate_quiz, grade_quiz
from app.utils.utc import utc_now_db

pytestmark = pytest.mark.asyncio


class _CapturingProvider:
    model = "test-dna-model"
    max_output_tokens = 2400
    last_response_truncated = False

    def __init__(self, handler):
        self._handler = handler
        self.calls: list[dict] = []

    async def chat(self, messages, system_prompt="", **kwargs):
        self.calls.append({"messages": messages, "system_prompt": system_prompt, "kwargs": kwargs})
        payload = self._handler(messages, system_prompt, len(self.calls))
        return payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)

    async def aclose(self):
        return None


async def _make_db():
    temp = tempfile.TemporaryDirectory()
    engine = create_async_engine(f"sqlite+aiosqlite:///{Path(temp.name) / 'dna_transfer.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    return temp, engine, sessions


def _sample_dna_payload(*, absorption: str = "先通过具体反例建立直觉，再抽象成形式定义") -> dict:
    return {
        "version": 2,
        "absorption_style": absorption,
        "voice_and_boundaries": {
            "preferred_tone": "直接敏锐、少客套、先给边界对照",
            "avoid": ["空泛夸奖", "长篇说教"],
            "visual_preference": "SECRET_VISUAL_ARROW_SPOILER",
        },
        "recurring_blind_spots": [
            {"pattern": "容易混淆充分条件与必要条件", "scope": "逻辑推理", "evidence_count": 3},
        ],
        "study_rhythm": "SECRET_STUDY_RHYTHM_NIGHT",
        "calibration_shots": [
            {"good_example": "SECRET_ANALOGY_SPOILER", "bad_example": "SECRET_BAD_EXAMPLE"},
        ],
        "mental_model_shifts": [
            {
                "current_habit": "习惯只看平均值忽略方差边界",
                "gentle_shift": "SECRET_GENTLE_SHIFT_HINT",
                "scope": "统计学",
            },
        ],
        "honest_limits": ["仅基于近期学习交互样本。"],
    }


def _make_dna_memory(uid: int, payload: dict, *, now=None) -> UserMemory:
    ts = now or utc_now_db()
    return UserMemory(
        user_id=uid,
        memory_key=dna_service.LEARNER_DNA_MEMORY_KEY,
        memory_value=dna_service.render_learner_dna_prompt(payload, independent=False)[:2000],
        memory_type="profile",
        category="system",
        memory_kind="inferred",
        confidence=0.9,
        status="active",
        review_status="confirmed",
        confirmed_by="auto",
        evidence=json.dumps({"dna_payload": payload, "source_turn_count": 12}, ensure_ascii=False),
        created_at=ts,
        last_seen_at=ts,
        updated_at=ts,
    )


async def test_chapter_lesson_inputs_include_dna_habits_and_invalidate_fingerprint(monkeypatch):
    temp, engine, sessions = await _make_db()
    try:
        now = utc_now_db()
        async with sessions.begin() as db:
            user = User(username="dna_lesson_user", email="dna_lesson@example.com", hashed_password="x", locale="zh-CN")
            db.add(user)
            await db.flush()
            uid = user.id

            mat = Material(
                user_id=uid,
                title="概率统计讲义",
                file_type="txt",
                content_hash="hash-v1",
                content="样本均值反映中心趋势，而样本方差刻画离散程度。仅凭均值无法判断分布波动边界。",
            )
            db.add(mat)
            await db.flush()
            mid = mat.id

            ch1 = Chapter(
                material_id=mid,
                title="均值与方差",
                content="样本均值反映中心趋势，而样本方差刻画离散程度。仅凭均值无法判断分布波动边界。",
                order_index=1,
            )
            ch2 = Chapter(
                material_id=mid,
                title="切比雪夫不等式",
                content="切比雪夫不等式利用均值和方差给出偏离中心概率的上界。",
                order_index=2,
            )
            db.add_all([ch1, ch2])
            await db.flush()
            cid = ch1.id

            conv = ChatConversation(user_id=uid, material_id=mid, chapter_id=cid, study_mode="guided")
            db.add(conv)
            await db.flush()
            msg = ChatMessage(
                conversation_id=conv.id,
                role="user",
                content="均值相同的时候方差不同会改变什么判断？",
                status="completed",
                created_at=now - timedelta(minutes=2),
            )
            db.add(msg)
            await db.flush()
            payload = {
                "material_id": mid,
                "chapter_id": cid,
                "conversation_id": conv.id,
                "message_id": msg.id,
                "after_turn": True,
                "basis": [msg.id],
                "topics": ["方差边界"],
            }

        # 1) Baseline without DNA or style/habit memories.
        async with sessions() as db:
            base_data = await prep._inputs(db, uid, payload, now)
        assert base_data is not None
        assert "learner_dna" not in base_data
        assert "preferred_habits" not in base_data
        assert "profile_hash" in base_data
        fp_empty = prep._fingerprint(base_data, True)

        # 2) Seed Learner DNA + mixed UserMemory rows (verify filtering, ordering, limit=3).
        async with sessions.begin() as db:
            dna_row = _make_dna_memory(uid, _sample_dna_payload(), now=now)
            db.add(dna_row)
            db.add_all([
                UserMemory(
                    user_id=uid,
                    memory_key="锁定偏好",
                    memory_value="先给反例再推导，避免直接抛抽象定理",
                    category="style",
                    confidence=0.6,
                    is_locked=1,
                    status="active",
                    review_status="confirmed",
                    material_id=None,
                    memory_type="semantic",
                    last_seen_at=now - timedelta(days=5),
                ),
                UserMemory(
                    user_id=uid,
                    memory_key="高置信习惯",
                    memory_value="每个新概念都需要对比易混概念的边界",
                    category="habit",
                    confidence=0.95,
                    is_locked=0,
                    status="active",
                    review_status="confirmed",
                    material_id=None,
                    memory_type="semantic",
                    last_seen_at=now - timedelta(hours=2),
                ),
                UserMemory(
                    user_id=uid,
                    memory_key="第三条风格",
                    memory_value="偏好用流程图拆解推导步骤",
                    category="style",
                    confidence=0.82,
                    is_locked=0,
                    status="active",
                    review_status="confirmed",
                    material_id=None,
                    memory_type="semantic",
                    last_seen_at=now - timedelta(hours=1),
                ),
                UserMemory(
                    user_id=uid,
                    memory_key="第四条应被截断",
                    memory_value="不应该进入前三",
                    category="habit",
                    confidence=0.40,
                    is_locked=0,
                    status="active",
                    review_status="confirmed",
                    material_id=None,
                    memory_type="semantic",
                    last_seen_at=now - timedelta(days=10),
                ),
                UserMemory(
                    user_id=uid,
                    memory_key="单科记忆应排除",
                    memory_value="仅限某本资料的风格",
                    category="style",
                    confidence=0.99,
                    is_locked=1,
                    status="active",
                    review_status="confirmed",
                    material_id=mid,
                    memory_type="semantic",
                    last_seen_at=now,
                ),
                UserMemory(
                    user_id=uid,
                    memory_key="情景记忆应排除",
                    memory_value="今天有点累想慢一点",
                    category="habit",
                    confidence=0.99,
                    is_locked=1,
                    status="active",
                    review_status="confirmed",
                    material_id=None,
                    memory_type="episodic",
                    last_seen_at=now,
                ),
                UserMemory(
                    user_id=uid,
                    memory_key="未确认记忆应排除",
                    memory_value="尚未审核的偏好",
                    category="style",
                    confidence=0.99,
                    is_locked=1,
                    status="active",
                    review_status="staged",
                    material_id=None,
                    memory_type="semantic",
                    last_seen_at=now,
                ),
            ])

        async with sessions() as db:
            dna_data = await prep._inputs(db, uid, payload, now)
        assert dna_data is not None
        assert "learner_dna" in dna_data
        assert len(dna_data["learner_dna"]) <= 900
        assert "容易混淆充分条件与必要条件" in dna_data["learner_dna"]
        assert "preferred_habits" in dna_data
        habits = dna_data["preferred_habits"]
        assert len(habits) == 3
        assert all(len(h) <= 120 for h in habits)
        assert "先给反例再推导" in habits[0]  # locked row first
        assert "边界" in habits[1]  # highest confidence unlocked row second
        assert "流程图" in habits[2]  # third
        joined_habits = "\n".join(habits)
        assert "不应该进入前三" not in joined_habits
        assert "单科记忆" not in joined_habits
        assert "情景记忆" not in joined_habits
        assert "未确认记忆" not in joined_habits
        fp_with_dna = prep._fingerprint(dna_data, True)
        assert fp_with_dna != fp_empty

        # 3) Mutating Learner DNA invalidates fingerprint.
        async with sessions.begin() as db:
            row = await db.scalar(select(UserMemory).where(
                UserMemory.user_id == uid, UserMemory.memory_key == dna_service.LEARNER_DNA_MEMORY_KEY
            ))
            updated_payload = _sample_dna_payload(absorption="偏好先看极简代码案例再总结公式结构")
            row.evidence = json.dumps({"dna_payload": updated_payload}, ensure_ascii=False)
            row.memory_value = dna_service.render_learner_dna_prompt(updated_payload, independent=False)[:2000]
        async with sessions() as db:
            dna_v2 = await prep._inputs(db, uid, payload, now)
        fp_dna_v2 = prep._fingerprint(dna_v2, True)
        assert fp_dna_v2 != fp_with_dna

        # 4) Mutating a style habit invalidates fingerprint.
        async with sessions.begin() as db:
            habit_row = await db.scalar(select(UserMemory).where(
                UserMemory.user_id == uid, UserMemory.memory_key == "锁定偏好"
            ))
            habit_row.memory_value = "先给边界反例并用两步流程图总结"
        async with sessions() as db:
            habit_v2 = await prep._inputs(db, uid, payload, now)
        fp_habit_v2 = prep._fingerprint(habit_v2, True)
        assert fp_habit_v2 != fp_dna_v2

        # 5) End-to-end _prepare sends learner_dna + preferred_habits in model_input,
        #    keeps profile_hash/need_hash/basis_hash out of model_input, and regenerates when DNA evolves.
        def _lesson_reply(messages, _sys, _n):
            raw = json.loads(messages[0]["content"])
            assert "learner_dna" in raw
            assert "preferred_habits" in raw
            assert "profile_hash" not in raw
            assert "need_hash" not in raw
            assert "basis_hash" not in raw
            return {
                "lessons": [{
                    "chapter_id": cid,
                    "quote": "样本均值反映中心趋势，而样本方差刻画离散程度",
                    "goal": "说明均值相同但方差不同时的边界差异",
                    "bridge": "沿用你偏好的反例对照方式切入均值与方差边界",
                    "steps": ["对比两组同均值异方差样本", "结合样本方差定义检验离散边界"],
                    "example": "两组分数均值相同但方差不同，离散边界完全不同",
                    "check": "只看均值能推断波动范围吗？",
                    "stop_when": "能指出方差对分布边界的作用",
                    "visual": "flow",
                    "links": [{"source": "样本方差", "relation": "刻画", "target": "离散程度"}],
                }]
            }

        provider = _CapturingProvider(_lesson_reply)
        monkeypatch.setattr(prep.AIProviderFactory, "create_provider", AsyncMock(return_value=provider))
        async with sessions.begin() as db:
            job = AgentJob(
                id=uuid4().hex,
                user_id=uid,
                agent="chapter_lesson",
                task="prepare",
                status="pending",
                run_key=f"chapter-lesson:{mid}",
                payload=payload,
                scheduled_for=now - timedelta(seconds=1),
                created_at=now - timedelta(seconds=5),
            )
            db.add(job)
        await prep.run_due_chapter_lessons(sessions)
        assert len(provider.calls) == 1
        assert "learner_dna" in provider.calls[0]["system_prompt"]

        # Re-queue with unchanged DNA -> cache hit, no extra model call.
        async with sessions.begin() as db:
            j = await db.scalar(select(AgentJob).where(AgentJob.agent == "chapter_lesson"))
            j.status = "pending"
            j.scheduled_for = utc_now_db() - timedelta(seconds=1)
        await prep.run_due_chapter_lessons(sessions)
        assert len(provider.calls) == 1

        # Evolve DNA + re-queue -> fingerprint changes -> cache invalidates -> regenerates!
        async with sessions.begin() as db:
            row = await db.scalar(select(UserMemory).where(
                UserMemory.user_id == uid, UserMemory.memory_key == dna_service.LEARNER_DNA_MEMORY_KEY
            ))
            evolved = _sample_dna_payload(absorption="偏好用生活反例先建立直觉再给符号表达")
            row.evidence = json.dumps({"dna_payload": evolved}, ensure_ascii=False)
            j = await db.scalar(select(AgentJob).where(AgentJob.agent == "chapter_lesson"))
            j.status = "pending"
            j.scheduled_for = utc_now_db() - timedelta(seconds=1)
        await prep.run_due_chapter_lessons(sessions)
        assert len(provider.calls) == 2

        # 6) Degraded DNA lookup never blocks lesson prep.
        monkeypatch.setattr(
            dna_service,
            "build_learner_dna_prompt_block",
            AsyncMock(side_effect=RuntimeError("dna service unavailable")),
        )
        async with sessions() as db:
            degraded = await prep._inputs(db, uid, payload, utc_now_db())
        assert degraded is not None
        assert "learner_dna" not in degraded
        assert len(degraded["preferred_habits"]) == 3
    finally:
        await engine.dispose()
        temp.cleanup()


async def test_quiz_start_and_ai_enforce_anti_spoiler_and_grading_tone(monkeypatch):
    temp, engine, sessions = await _make_db()
    try:
        now = utc_now_db()
        async with sessions.begin() as db:
            user = User(username="dna_quiz_user", email="dna_quiz@example.com", hashed_password="x", locale="zh-CN")
            db.add(user)
            await db.flush()
            uid = user.id

            mat = Material(
                user_id=uid,
                title="数理统计",
                file_type="txt",
                content="正态分布由均值与方差共同决定。方差增大时尾部概率升高，仅比较均值可能误判风险。",
            )
            db.add(mat)
            await db.flush()
            ch = Chapter(
                material_id=mat.id,
                title="正态分布与尾部风险",
                content="正态分布由均值与方差共同决定。方差增大时尾部概率升高，仅比较均值可能误判风险。",
                order_index=1,
            )
            db.add(ch)
            await db.flush()
            cid = ch.id
            db.add(_make_dna_memory(uid, _sample_dna_payload(), now=now))

        questions = [
            {"index": 0, "question": "若两个正态分布均值相同但方差不同，尾部风险有何差异？", "reference_answer": "方差大者尾部概率更高", "concept_id": None},
            {"index": 1, "question": "为什么仅凭均值不足以决定正态分布形态？", "reference_answer": "还需方差刻画离散程度", "concept_id": None},
            {"index": 2, "question": "构造一个反例说明同均值下可能出现更高极端值概率。", "reference_answer": "均值同为0时，方差为10比方差为1的尾部更厚", "concept_id": None},
        ]
        grade_payload = {
            "feedback": "直接指出核心边界：你抓住了均值，但忽略了方差对尾部的影响。",
            "items": [
                {"index": 0, "verdict": "correct", "score": 100, "explanation": "准确指出了方差与尾部概率的关系。"},
                {"index": 1, "verdict": "partial", "score": 50, "explanation": "未说明方差的离散作用。"},
                {"index": 2, "verdict": "wrong", "score": 0, "explanation": "仍停留在仅比较均值的假设上。"},
            ],
        }

        provider = _CapturingProvider(
            lambda _msgs, _sys, n: {"questions": questions} if n == 1 else grade_payload
        )
        monkeypatch.setattr(quiz_service.AIProviderFactory, "create_provider", AsyncMock(return_value=provider))
        monkeypatch.setattr(
            dna_service,
            "maybe_queue_learner_dna_distillation",
            AsyncMock(return_value=False),
            raising=False,
        )

        # Start quiz via service and inspect both persisted diagnostic profile and generation prompt.
        async with sessions() as db:
            started = await quiz_service.start_quiz(db, uid, cid, str(uuid4()))
            attempt = await db.get(ChapterQuizAttempt, started["id"])

        assert started["status"] == "ready"
        diag = attempt.source_json.get("learner_diagnostic_profile")
        assert isinstance(diag, dict)
        assert "independent_dna_block" in diag
        assert diag["mental_model_risks"] == ["习惯只看平均值忽略方差边界（统计学）"]
        assert diag["preferred_tone"] == "直接敏锐、少客套、先给边界对照"
        assert diag["avoid"] == ["空泛夸奖", "长篇说教"]
        # Strict anti-spoiler check on persisted snapshot!
        diag_json = json.dumps(diag, ensure_ascii=False)
        for forbidden in (
            "SECRET_VISUAL_ARROW_SPOILER",
            "SECRET_ANALOGY_SPOILER",
            "SECRET_BAD_EXAMPLE",
            "SECRET_STUDY_RHYTHM_NIGHT",
            "SECRET_GENTLE_SHIFT_HINT",
        ):
            assert forbidden not in diag_json

        # Inspect prompt sent to generate_quiz.
        gen_prompt = provider.calls[0]["messages"][0]["content"]
        assert "Learner recurring blind spots and mental-model risk probes (anti-spoiler)" in gen_prompt
        assert "容易混淆充分条件与必要条件" in gen_prompt
        assert "习惯只看平均值忽略方差边界（统计学）" in gen_prompt
        assert '"learner_diagnostic_profile"' not in gen_prompt
        for forbidden in (
            "SECRET_VISUAL_ARROW_SPOILER",
            "SECRET_ANALOGY_SPOILER",
            "SECRET_BAD_EXAMPLE",
            "SECRET_STUDY_RHYTHM_NIGHT",
            "SECRET_GENTLE_SHIFT_HINT",
        ):
            assert forbidden not in gen_prompt

        # Submit quiz and inspect prompt sent to grade_quiz.
        answers = {"0": "方差大尾部高", "1": "均值决定中心", "2": "只要均值一样就一样"}
        async with sessions() as db:
            graded = await quiz_service.submit_quiz(db, uid, started["id"], answers)
        assert graded["status"] == "completed"

        grade_prompt = provider.calls[1]["messages"][0]["content"]
        assert "Learner constructive feedback style and mental-model cues" in grade_prompt
        assert "直接敏锐、少客套、先给边界对照" in grade_prompt
        assert "空泛夸奖" in grade_prompt
        assert "长篇说教" in grade_prompt
        assert "习惯只看平均值忽略方差边界（统计学）" in grade_prompt
        assert '"learner_diagnostic_profile"' not in grade_prompt
        assert "avoid_questions" not in grade_prompt
        assert "SECRET_GENTLE_SHIFT_HINT" not in grade_prompt

        # Defense-in-depth direct check on generate_quiz even if caller passes unclean spoiler fields.
        direct_provider = _CapturingProvider(lambda *_: {"questions": questions})
        dirty_source = {
            "chapter_id": cid,
            "chapter_title": "正态分布与尾部风险",
            "content": "正态分布由均值与方差共同决定。",
            "concepts": [],
            "followup": {"avoid_questions": [], "focus_concepts": []},
            "learner_diagnostic_profile": {
                "independent_dna_block": (
                    "- 近期易卡点：忽略方差边界\n"
                    "- 呈现偏好（仅讲解时生效，独立复测禁用）：DIRTY_VISUAL_SPOILER\n"
                    "- 真实校准微样本：有效=DIRTY_SHOT_SPOILER"
                ),
                "mental_model_risks": [
                    {
                        "current_habit": "习惯只看平均值",
                        "gentle_shift": "DIRTY_GENTLE_SHIFT_SPOILER",
                        "scope": "统计",
                    }
                ],
                "preferred_tone": "直接",
                "avoid": ["啰嗦"],
            },
        }
        await generate_quiz(direct_provider, dirty_source, "Use Chinese.")
        direct_prompt = direct_provider.calls[0]["messages"][0]["content"]
        assert "忽略方差边界" in direct_prompt
        assert "习惯只看平均值（统计）" in direct_prompt
        assert "DIRTY_VISUAL_SPOILER" not in direct_prompt
        assert "DIRTY_SHOT_SPOILER" not in direct_prompt
        assert "DIRTY_GENTLE_SHIFT_SPOILER" not in direct_prompt

        # Direct grade_quiz check with tone/avoid/risks.
        direct_grade_provider = _CapturingProvider(lambda *_: grade_payload)
        await grade_quiz(direct_grade_provider, dirty_source, questions, answers, "Use Chinese.")
        direct_grade_prompt = direct_grade_provider.calls[0]["messages"][0]["content"]
        assert "直接" in direct_grade_prompt
        assert "啰嗦" in direct_grade_prompt
        assert "习惯只看平均值（统计）" in direct_grade_prompt
        assert "DIRTY_GENTLE_SHIFT_SPOILER" not in direct_grade_prompt
    finally:
        await engine.dispose()
        temp.cleanup()


async def test_submit_quiz_and_wrong_answers_queue_dna_safely_and_survive_errors(monkeypatch):
    temp, engine, sessions = await _make_db()
    try:
        async with sessions.begin() as db:
            user = User(username="dna_loop_user", email="dna_loop@example.com", hashed_password="x", locale="zh-CN")
            db.add(user)
            await db.flush()
            uid = user.id

            mat = Material(user_id=uid, title="微积分", file_type="txt", content="导数衡量瞬时变化率。")
            db.add(mat)
            await db.flush()
            ch = Chapter(material_id=mat.id, title="导数定义", content="导数衡量瞬时变化率。", order_index=1)
            db.add(ch)
            await db.flush()
            cid = ch.id

        questions = [
            {"index": 0, "question": "导数的几何意义是什么？", "reference_answer": "切线斜率", "concept_id": None},
            {"index": 1, "question": "瞬时变化率与平均变化率区别？", "reference_answer": "取极限与否", "concept_id": None},
            {"index": 2, "question": "可导与连续的关系？", "reference_answer": "可导必连续，反之不然", "concept_id": None},
        ]
        grade_payload = {
            "feedback": "继续巩固可导与连续的边界。",
            "items": [
                {"index": 0, "verdict": "correct", "score": 100, "explanation": "正确"},
                {"index": 1, "verdict": "partial", "score": 50, "explanation": "缺少极限说明"},
                {"index": 2, "verdict": "wrong", "score": 0, "explanation": "连续不一定可导"},
            ],
        }
        answers = {"0": "切线斜率", "1": "时间很短", "2": "连续一定可导"}

        # Case 1: Happy path — submit_quiz queues DNA with reason="chapter_quiz" and commits;
        # add_wrong_answers queues DNA with reason="wrong_question" inside nested savepoint.
        queue_mock = AsyncMock(return_value=True)
        monkeypatch.setattr(dna_service, "maybe_queue_learner_dna_distillation", queue_mock, raising=False)
        monkeypatch.setattr(
            quiz_service.AIProviderFactory,
            "create_provider",
            AsyncMock(side_effect=[
                _CapturingProvider(lambda *_: {"questions": questions}),
                _CapturingProvider(lambda *_: grade_payload),
            ]),
        )

        async with sessions() as db:
            attempt = await quiz_service.start_quiz(db, uid, cid, str(uuid4()))
            submitted = await quiz_service.submit_quiz(db, uid, attempt["id"], answers)
            assert submitted["status"] == "completed"
        assert queue_mock.await_count == 1
        assert queue_mock.await_args_list[0].kwargs["reason"] == "chapter_quiz"

        async with sessions() as db:
            added = await quiz_service.add_wrong_answers(db, uid, attempt["id"], [1, 2])
            await db.commit()
        assert set(added["wrong_question_ids"].keys()) == {"1", "2"}
        assert queue_mock.await_count == 2
        assert queue_mock.await_args_list[1].kwargs["reason"] == "wrong_question"

        # Case 2: DNA queue raises RuntimeError — neither submit_quiz nor add_wrong_answers fails,
        # and wrong questions remain intact after nested savepoint rollback!
        failing_queue = AsyncMock(side_effect=RuntimeError("dna queue boom"))
        monkeypatch.setattr(dna_service, "maybe_queue_learner_dna_distillation", failing_queue, raising=False)
        monkeypatch.setattr(
            quiz_service.AIProviderFactory,
            "create_provider",
            AsyncMock(side_effect=[
                _CapturingProvider(lambda *_: {
                    "questions": [
                        {"index": 0, "question": "给一个连续但不可导的反例？", "reference_answer": "|x|在0处", "concept_id": None},
                        {"index": 1, "question": "左右导数不等说明什么？", "reference_answer": "该点不可导", "concept_id": None},
                        {"index": 2, "question": "导数为0一定取极值吗？", "reference_answer": "不一定，如x^3在0处", "concept_id": None},
                    ]
                }),
                _CapturingProvider(lambda *_: grade_payload),
            ]),
        )

        async with sessions() as db:
            attempt2 = await quiz_service.start_quiz(db, uid, cid, str(uuid4()))
            submitted2 = await quiz_service.submit_quiz(db, uid, attempt2["id"], answers)
            assert submitted2["status"] == "completed"
            assert submitted2["score"] == 50.0
        assert failing_queue.await_count == 1

        async with sessions() as db:
            added2 = await quiz_service.add_wrong_answers(db, uid, attempt2["id"], [2])
            await db.commit()
        assert "2" in added2["wrong_question_ids"]
        assert failing_queue.await_count == 2

        async with sessions() as db:
            total_wrong = await db.scalar(select(func.count(WrongQuestion.id)).where(WrongQuestion.user_id == uid))
            assert total_wrong == 3
    finally:
        await engine.dispose()
        temp.cleanup()


async def test_chapter_lesson_grounding_guards_stay_enforced_with_dna(monkeypatch):
    temp, engine, sessions = await _make_db()
    try:
        now = utc_now_db()
        async with sessions.begin() as db:
            user = User(username="dna_guard_user", email="dna_guard@example.com", hashed_password="x", locale="zh-CN")
            db.add(user)
            await db.flush()
            uid = user.id

            mat = Material(
                user_id=uid,
                title="线代讲义",
                file_type="txt",
                content_hash="hash-guard",
                content="矩阵乘法不满足交换律，乘积顺序改变会导致结果变化。",
            )
            db.add(mat)
            await db.flush()
            mid = mat.id
            ch = Chapter(
                material_id=mid,
                title="矩阵乘法",
                content="矩阵乘法不满足交换律，乘积顺序改变会导致结果变化。",
                order_index=1,
            )
            db.add(ch)
            await db.flush()
            cid = ch.id
            db.add(_make_dna_memory(uid, _sample_dna_payload(), now=now))
            conv = ChatConversation(user_id=uid, material_id=mid, chapter_id=cid, study_mode="guided")
            db.add(conv)
            await db.flush()
            msg = ChatMessage(
                conversation_id=conv.id,
                role="user",
                content="为什么矩阵乘法不能像普通数字一样交换顺序？",
                status="completed",
                created_at=now - timedelta(minutes=2),
            )
            db.add(msg)
            await db.flush()
            payload = {
                "material_id": mid,
                "chapter_id": cid,
                "conversation_id": conv.id,
                "message_id": msg.id,
                "after_turn": True,
                "basis": [msg.id],
                "topics": ["矩阵乘法"],
            }
            db.add(AgentJob(
                id=uuid4().hex,
                user_id=uid,
                agent="chapter_lesson",
                task="prepare",
                status="pending",
                run_key=f"chapter-lesson:{mid}",
                payload=payload,
                scheduled_for=now - timedelta(seconds=1),
                created_at=now - timedelta(seconds=5),
            ))

        bad_provider = _CapturingProvider(lambda *_: {
            "lessons": [{
                "chapter_id": cid,
                "quote": "这是一句完全伪造不在原文里的引文",
                "goal": "解释矩阵乘法不可交换",
                "bridge": "沿用你的反例偏好",
                "steps": ["举一个反例", "验证乘积不同"],
                "example": "两个二阶矩阵相乘",
                "check": None,
                "stop_when": "能举出反例",
                "visual": "flow",
                "links": [{"source": "矩阵乘法", "relation": "不满足", "target": "交换律"}],
            }]
        })
        monkeypatch.setattr(prep.AIProviderFactory, "create_provider", AsyncMock(return_value=bad_provider))
        await prep.run_due_chapter_lessons(sessions)

        async with sessions() as db:
            cache = await db.scalar(select(AgentJob).where(AgentJob.agent == "chapter_lesson"))
            assert cache.result["excluded_lessons"][str(cid)] == "quote_mismatch"
            assert cache.result["lessons"][str(cid)]["generated_by"] == "rules"
    finally:
        await engine.dispose()
        temp.cleanup()
