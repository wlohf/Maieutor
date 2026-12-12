"""G5 Acceptance Suite (C21-C25, D17-D19):
- Natural review interleaving (Attention-mechanism lesson + controls)
- Unit follow-up, pre-test, stall recovery & immediate-stop budget
- Review triage wiring (retrieval difficulty vs mechanism repair + all clearing paths)
- Versioned one-click inline QuestionSet submission (partial submit, double-click
  idempotency, 409 attempt conflict, client spoofing rejection, cross-conversation /
  cross-user authorization, v1 backward compatibility, feedback fault isolation)
- Three-way dispatch (L1 free/summary-cited, ordinary AnkiCard/WrongQuestion with
  explicit self-rating, formal first-party outcome with revision/hint/unlock checks)
- Anti-double-schedule serialized guard (at-most-once schedule update across ordinary
  and equivalence credit paths; rejection of unsigned/hand-edited/cross-goal/multi-concept)
"""
from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from fastapi import FastAPI, HTTPException
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401 - register all ORM tables on Base.metadata
from app.auth import get_current_user
from app.database import Base, _configure_sqlite_connection, get_db
from app.models.anki import AnkiCard
from app.models.chat import ChatConversation, ChatMessage
from app.models.chat_ui_block import ChatUIBlock
from app.models.concept import Concept, ConceptEdge, ConceptLink
from app.models.goal import Goal, Task
from app.models.learner_model import LearnerEvidence
from app.models.learning_event import LearningEvent
from app.models.material import Chapter, Material
from app.models.outcome import GoalOutcomePolicy, OutcomeRetest
from app.models.progress import OutputEvaluation
from app.models.question import Question, ReviewSchedule, WrongQuestion
from app.models.user import User
from app.routers import coach as coach_router
from app.routers import anki, review
from app.services.chat_question_sets import (
    QuestionItemBinding,
    QuestionPrompt,
    QuestionPromptV2,
    QuestionSet,
    QuestionSetItemSubmission,
    SubmitQuestionSetRequest,
    blocks_for_messages,
    create_submittable_question_set,
    submit_question_set_answers,
)
from app.services.classroom_interleaving_service import (
    attach_natural_interleave_question_set,
    compute_unit_teaching_budget,
    evaluate_concept_review_triage,
    record_review_triage_signal,
    select_natural_interleave_candidate,
)
from app.services.coach_learning_service import build_teaching_feedback_loop_report
from app.services.outcome_question_service import encode_question_transfer_metadata, outcome_questions
from app.services.review_equivalence import (
    claim_review_opportunity_once,
    credit_due_reviews,
    pin_question_card,
)
from app.utils.utc import to_db_utc, to_utc_iso, utc_now_db


@pytest_asyncio.fixture
async def db_sessions(tmp_path: Path):
    db_file = tmp_path / "g5_test.sqlite3"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    event.listen(engine.sync_engine, "connect", _configure_sqlite_connection)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with sessions.begin() as db:
            db.add_all([
                User(id=1, username="alice", email="alice@example.com", hashed_password="x"),
                User(id=2, username="bob", email="bob@example.com", hashed_password="x"),
            ])
        yield sessions
    finally:
        await engine.dispose()


def _make_coach_app(sessions, user_box: dict[str, int]) -> FastAPI:
    app = FastAPI()
    app.include_router(coach_router.router, prefix="/api/coach")

    async def _override_db():
        async with sessions() as db:
            yield db
            await db.commit()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=user_box["uid"])
    return app


@pytest.mark.asyncio
async def test_formal_source_rewrite_and_unknown_help_cannot_be_laundered(db_sessions):
    async with db_sessions.begin() as db:
        mat = Material(user_id=1, title="题库", file_type="md")
        conv = ChatConversation(user_id=1, title="练习")
        db.add_all([mat, conv])
        await db.flush()
        ch = Chapter(material_id=mat.id, title="例题", order_index=0)
        goal = Goal(user_id=1, title="目标", material_id=mat.id)
        db.add_all([ch, goal])
        await db.flush()
        task = Task(goal_id=goal.id, title="测试", chapter_id=ch.id)
        q = Question(user_id=1, chapter_id=ch.id, question_type="choice", content="题库原题", options=["甲", "乙"], answer="B")
        db.add_all([task, q, GoalOutcomePolicy(user_id=1, goal_id=goal.id, mode="source_based",
                                               source_material_id=mat.id, auto_schedule=False)])
        await db.flush()
        binding = dict(kind="formal_outcome", goal_id=goal.id, task_id=task.id, question_id=q.id)
        for text, options in [("改写题干", q.options), (q.content, ["乙", "甲"])]:
            with pytest.raises(HTTPException) as bad:
                await create_submittable_question_set(db, 1, conv.id, title="题卡", questions=[
                    dict(id=1, text=text, format="single_choice", options=options, binding=binding)])
            assert bad.value.status_code == 409
        created = await create_submittable_question_set(db, 1, conv.id, title="题卡", questions=[
            dict(id=1, text=q.content, binding=binding), dict(id=2, text=q.content, binding=binding),
            dict(id=3, text="非正式随堂题")])
        assert created["block"]["questions"][0]["options"] == q.options
        row = await db.get(ChatUIBlock, (conv.id, created["block_id"]))
        prompts = row.payload["questions"]
        row.payload = {**row.payload, "questions": [prompts[0], {**prompts[1], "text": "旧卡被改写"}, prompts[2]]}
    transport = httpx.ASGITransport(app=_make_coach_app(db_sessions, {"uid": 1}))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        body = {k: created[k] for k in ("conversation_id", "message_id", "version", "block_id")}
        body["items"] = [dict(question_id=i, attempt_id=str(uuid4()), answer_text="B", used_hint=False,
                              hint_exposure="none") for i in (1, 2, 3)]
        result = await client.post("/api/coach/question-sets/submit", json=body)
        assert result.status_code == 200, result.text
        first, stale, last = result.json()["results"]
        assert first["hint_exposure"] == "unknown" and not first["l2_credited"] and first["passed"] is None
        assert not stale["committed"] and stale["status"] == "failed"
        assert last["committed"] and result.json()["committed_count"] == 2
        body["items"][0]["used_hint"] = True
        assert (await client.post("/api/coach/question-sets/submit", json=body)).status_code == 409


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["anki_card", "wrong_question"])
@pytest.mark.parametrize("order", ["page_first", "inline_first", "concurrent"])
async def test_real_page_and_inline_share_due_opportunity(db_sessions, kind, order):
    due = utc_now_db() - timedelta(hours=2)
    async with db_sessions.begin() as db:
        conv = ChatConversation(user_id=1, title="回忆")
        mat = Material(user_id=1, title="题库", file_type="md")
        db.add_all([mat, conv])
        await db.flush()
        ch = Chapter(material_id=mat.id, title="第 1 章", order_index=0)
        db.add(ch)
        await db.flush()
        if kind == "anki_card":
            target = AnkiCard(user_id=1, chapter_id=ch.id, front="问题", back="参考", due_at=due, repetitions=0)
            db.add(target)
            await db.flush()
            binding = dict(kind=kind, card_id=target.id)
            path = f"/api/anki/cards/{target.id}/review"
        else:
            q = Question(user_id=1, chapter_id=ch.id, question_type="short_answer", content="问题", answer="参考")
            db.add(q)
            await db.flush()
            wrong = WrongQuestion(user_id=1, question_id=q.id, next_review_at=due)
            db.add(wrong)
            await db.flush()
            target = ReviewSchedule(user_id=1, item_type="question", item_id=wrong.id, scheduled_date=due,
                                    status="pending", repetitions=0)
            db.add(target)
            await db.flush()
            binding = dict(kind=kind, wrong_question_id=wrong.id)
            path = f"/api/review/tasks/{target.id}/complete"
        created = await create_submittable_question_set(db, 1, conv.id, title="复习",
                                                        questions=[dict(id=1, text="问题", binding=binding)])
    app = _make_coach_app(db_sessions, {"uid": 1})
    app.include_router(anki.router, prefix="/api/anki")
    app.include_router(review.router, prefix="/api/review")
    page_body = dict(quality=4, attempt_id=str(uuid4()), expected_due_at=to_utc_iso(due))
    inline = {k: created[k] for k in ("block_id", "version", "conversation_id", "message_id")}
    inline["items"] = [dict(question_id=1, attempt_id=str(uuid4()), self_rating=5, answer_text="原答")]
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        page = client.post(path, json=page_body)
        classroom = client.post("/api/coach/question-sets/submit", json=inline)
        if order == "concurrent":
            page_res, class_res = await asyncio.gather(page, classroom)
        elif order == "inline_first":
            class_res, page_res = await classroom, await page
            legacy = await client.post(path, json=dict(quality=4, attempt_id=str(uuid4())))
            assert legacy.json()["already_scheduled"]
        else:
            page_res, class_res = await page, await classroom
        assert page_res.status_code == class_res.status_code == 200, (page_res.text, class_res.text)
        assert page_res.json() == (await client.post(path, json=page_body)).json()
        receipt = class_res.json()["results"][0]
        assert receipt["schedule_updated"] == bool(page_res.json().get("already_scheduled"))
    async with db_sessions() as db:
        assert (await db.get(type(target), target.id)).repetitions == 1
        if kind == "wrong_question":
            assert (await db.get(WrongQuestion, wrong.id)).review_count == 1
        for event_type in ("review.completed", "review.opportunity_claimed", "review.scheduled"):
            row = (await db.scalars(select(LearningEvent).where(LearningEvent.event_type == event_type))).one()
            if event_type == "review.completed":
                assert row.id == receipt["review_event_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["anki_card", "wrong_question"])
async def test_interleave_real_display_submission_and_due_guards(db_sessions, kind):
    now = utc_now_db()
    due = now - timedelta(hours=1)
    async with db_sessions.begin() as db:
        material = Material(user_id=1, title="向量", file_type="md")
        concept = Concept(user_id=1, name="点积", name_normalized="点积", review_status="confirmed")
        db.add_all([material, concept])
        await db.flush()
        chapter = Chapter(material_id=material.id, title="向量", order_index=1)
        goal = Goal(user_id=1, title="向量", material_id=material.id, status="active")
        db.add_all([chapter, goal])
        await db.flush()
        conv = ChatConversation(user_id=1, material_id=material.id, chapter_id=chapter.id)
        text = "请计算点积。" + "已知条件 " * 80
        q = Question(user_id=1, chapter_id=chapter.id, content=text, question_type="choice",
                     options=["A. 1", "B. 2"], answer="B")
        db.add_all([conv, q])
        await db.flush()
        reply = ChatMessage(conversation_id=conv.id, role="assistant", turn_id=str(uuid4()), content="把向量作投影。")
        db.add(reply)
        if kind == "anki_card":
            target = AnkiCard(user_id=1, front=text, back="未提交前不可见", chapter_id=chapter.id,
                              concept_id=concept.id, due_at=due)
            due_attr = "due_at"
        else:
            wrong = WrongQuestion(user_id=1, question_id=q.id, concept_id=concept.id)
            db.add(wrong)
            await db.flush()
            target = ReviewSchedule(user_id=1, item_type="question", item_id=wrong.id,
                                    scheduled_date=due, repetitions=0, status="pending")
            due_attr = "scheduled_date"
        db.add(target)
        await db.flush()
        args = dict(scope_goal_id=goal.id, current_concept_ids=[concept.id], now=now)
        assert await select_natural_interleave_candidate(db, 1, **args, timing="deriving") is None
        if kind == "wrong_question":
            assert await select_natural_interleave_candidate(db, 1, **args, remaining_minutes=3) is None
        assert await select_natural_interleave_candidate(db, 1, **args, reserved_retest_question_ids=[q.id]) is None
        reserved = Question(user_id=1, chapter_id=chapter.id, content="另一个场景", question_type="fill_blank",
                            answer="42", explanation=encode_question_transfer_metadata({"question_family": "dot"}))
        db.add(reserved)
        if kind == "anki_card":
            target.back = "42"
        else:
            q.explanation = encode_question_transfer_metadata({"question_family": "dot"})
        await db.flush()
        assert await select_natural_interleave_candidate(db, 1, **args, reserved_retest_question_ids=[reserved.id]) is None
        selected = await select_natural_interleave_candidate(db, 1, **args, remaining_minutes=5)
        assert selected["candidate_kind"] == kind
        selected["prompt_preview"] = "不能信任预览或截断题干"
        kwargs = dict(source_message_id=reply.id, unit_id="attention-1", now=now, timing="natural_pause")
        setattr(target, due_attr, now + timedelta(days=1))
        await db.flush()
        assert await attach_natural_interleave_question_set(db, 1, conv.id, selected, **kwargs) is None
        setattr(target, due_attr, due)
        await db.flush()
        block = await attach_natural_interleave_question_set(db, 1, conv.id, selected, **kwargs)
        assert block["block"]["natural_interleave"] is True
        assert block["block"]["questions"][0]["text"] == text.strip()
        assert "未提交前不可见" not in str(block) and "binding" not in block["block"]["questions"][0]
        assert await attach_natural_interleave_question_set(db, 1, conv.id, selected, **kwargs) is None
        assert await db.scalar(select(func.count()).select_from(LearningEvent).where(
            LearningEvent.event_type == "teaching.execution.receipt")) == 0

    user = {"uid": 1}
    transport = httpx.ASGITransport(app=_make_coach_app(db_sessions, user))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        ident = {k: block[k] for k in ("block_id", "version", "message_id", "conversation_id")}
        display = {**ident, "question_id": 1}
        user["uid"] = 2
        assert (await client.post("/api/coach/question-sets/display", json=display)).status_code == 404
        user["uid"] = 1
        for _ in range(2):
            assert (await client.post("/api/coach/question-sets/display", json=display)).status_code == 200
        async with db_sessions.begin() as db:
            stages = (await build_teaching_feedback_loop_report(db, 1))["pairing"]["stages"]
            assert stages["displayed_no_attempt"]["count"] == 1
            live = await db.get(type(target), target.id)
            assert getattr(live, due_attr) == due
            setattr(live, due_attr, now + timedelta(days=1))
        req = {**ident, "items": [dict(question_id=1, attempt_id="actual-answer", answer_text="2", self_rating=4)]}
        assert (await client.post("/api/coach/question-sets/submit", json=req)).status_code == 409
        async with db_sessions.begin() as db:
            assert not await db.scalar(select(LearningEvent.id).where(LearningEvent.event_type == "review.opportunity_claimed"))
            setattr(await db.get(type(target), target.id), due_attr, due)
        for replay in (False, True):
            response = await client.post("/api/coach/question-sets/submit", json=req)
            assert response.status_code == 200, response.text
            receipt = response.json()["results"][0]
            assert receipt["idempotent_replay"] is replay and receipt["schedule_updated"]
            assert receipt["l2_credited"] is False and receipt["hint_exposure"] == "unknown"
        async with db_sessions() as db:
            stages = (await build_teaching_feedback_loop_report(db, 1))["pairing"]["stages"]
            assert stages["attempted_no_posttest"]["count"] == 1
            assert stages["displayed_no_attempt"]["count"] == 0
            assert (await db.get(type(target), target.id)).repetitions == 1
            completion = (await db.scalars(select(LearningEvent).where(LearningEvent.event_type == "review.completed"))).one()
            assert completion.event_data["used_hint"] is None


# ---------------------------------------------------------------------------
# 1. C21-C24 Pure Unit Teaching Budget, Pre-Test, Stall Recovery & Stop Rules
# ---------------------------------------------------------------------------


def test_c21_pretest_and_current_unit_output_reuse():
    # Prior foundation + unused pretest -> single short pretest; guess errors never count as failure.
    b_pre = compute_unit_teaching_budget(
        has_prior_foundation=True,
        pretest_used=False,
        has_current_unit_output=False,
    )
    assert b_pre["allow_pretest"] is True
    assert b_pre["allow_followup_question"] is True
    assert b_pre["pretest_guess_error_counts_as_failure"] is False
    assert b_pre["remaining_turn_followups"] == 1

    # Already used pretest -> cannot stack a second pretest.
    b_used = compute_unit_teaching_budget(
        has_prior_foundation=True,
        pretest_used=True,
    )
    assert b_used["allow_pretest"] is False
    assert b_used["allow_followup_question"] is True

    # Unknown / no prior foundation -> demonstrate first, no pretest.
    b_novice = compute_unit_teaching_budget(has_prior_foundation=False)
    assert b_novice["allow_pretest"] is False

    # Already produced equivalent output in current unit -> reuse without redundant probe.
    b_reuse = compute_unit_teaching_budget(
        has_prior_foundation=True,
        has_current_unit_output=True,
    )
    assert b_reuse["reuse_current_unit_output"] is True
    assert b_reuse["allow_followup_question"] is False
    assert b_reuse["allow_pretest"] is False


def test_c22_c23_two_consecutive_stalls_modality_switch_and_recovery_sequence():
    # Single stall stays within budget with contrastive example / scaffold.
    b1 = compute_unit_teaching_budget(consecutive_stalls=1)
    assert b1["stall_recovery_required"] is False
    assert b1["allow_followup_question"] is True
    assert b1["action"] == "contrastive_example_or_scaffold"

    # Two consecutive stalls -> explain key step, switch modality -> prereq -> real sub-step -> return.
    b2 = compute_unit_teaching_budget(consecutive_stalls=2)
    assert b2["stall_recovery_required"] is True
    assert b2["allow_followup_question"] is False
    assert b2["allow_pretest"] is False
    assert b2["allow_interleave"] is False
    assert b2["modality_switch_options"] == ("diagram", "table", "anchor_case", "stepwise_derivation")
    assert b2["recovery_sequence"] == (
        "switch_modality",
        "check_prerequisite",
        "real_substep",
        "return_to_original_problem",
    )
    assert b2["no_freebie_or_forced_break"] is True


def test_c24_shared_budget_and_immediate_stop_on_direct_answer_or_fatigue():
    # Turn budget exhausted (1 follow-up max per turn, shared across prediction/warmup/contrast/interleave).
    b_turn_used = compute_unit_teaching_budget(turn_questions_used=1, has_prior_foundation=True)
    assert b_turn_used["remaining_turn_followups"] == 0
    assert b_turn_used["allow_followup_question"] is False
    assert b_turn_used["allow_pretest"] is False
    assert b_turn_used["allow_interleave"] is False
    assert b_turn_used["allow_note_probe"] is False
    assert set(b_turn_used["shared_budget_categories"]) == {"prediction", "warmup", "contrast", "interleave"}

    # Ordinary unit max 2 deep points.
    b_deep = compute_unit_teaching_budget(unit_deep_points=2)
    assert b_deep["remaining_unit_deep_points"] == 0
    assert b_deep["allow_followup_question"] is False

    # User asks for direct answer -> immediate zero-followup stop.
    b_direct = compute_unit_teaching_budget(user_wants_direct_answer=True, has_prior_foundation=True)
    assert b_direct["stop_probing"] is True
    assert b_direct["allow_followup_question"] is False
    assert b_direct["remaining_turn_followups"] == 0
    assert b_direct["action"] == "give_direct_answer"

    # User tired / declined -> immediate stop + optional short break suggestion.
    b_tired = compute_unit_teaching_budget(user_tired_or_declined=True)
    assert b_tired["stop_probing"] is True
    assert b_tired["allow_followup_question"] is False
    assert b_tired["suggest_optional_short_break"] is True


# ---------------------------------------------------------------------------
# 2. D18 Natural Interleaving (Attention Mechanism Lesson + All Controls)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_d18_attention_lesson_interleave_priority_and_strict_controls(db_sessions):
    now = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
    now_db = to_db_utc(now)

    async with db_sessions.begin() as db:
        mat1 = Material(user_id=1, title="Transformer Architecture", file_type="md")
        mat2 = Material(user_id=1, title="Other Goal Material", file_type="md")
        db.add_all([mat1, mat2])
        await db.flush()

        ch_attn = Chapter(material_id=mat1.id, title="Self-Attention", order_index=1)
        ch_other = Chapter(material_id=mat2.id, title="Unrelated Goal Chapter", order_index=1)
        db.add_all([ch_attn, ch_other])
        await db.flush()

        goal1 = Goal(user_id=1, title="Master Transformers", material_id=mat1.id, status="active")
        goal2 = Goal(user_id=1, title="Master Databases", material_id=mat2.id, status="active")
        db.add_all([goal1, goal2])
        await db.flush()

        c_attn = Concept(user_id=1, name="注意力机制", name_normalized="注意力机制", review_status="confirmed")
        c_dot = Concept(user_id=1, name="点积", name_normalized="点积", review_status="confirmed")
        c_cos = Concept(user_id=1, name="余弦相似度", name_normalized="余弦相似度", review_status="confirmed")
        c_unrelated = Concept(user_id=1, name="无关词法分析", name_normalized="无关词法分析", review_status="confirmed")
        db.add_all([c_attn, c_dot, c_cos, c_unrelated])
        await db.flush()

        # Dot product is prerequisite_of Attention; Cosine similarity is related_to Attention; Unrelated has NO edge.
        db.add_all([
            ConceptEdge(user_id=1, from_concept_id=c_dot.id, to_concept_id=c_attn.id,
                        edge_type="prerequisite_of", review_status="confirmed"),
            ConceptEdge(user_id=1, from_concept_id=c_cos.id, to_concept_id=c_attn.id,
                        edge_type="related_to", review_status="confirmed"),
        ])

        # Due cards:
        # 1) Unrelated concept in SAME chapter, due VERY early (must NEVER be selected!)
        card_unrelated = AnkiCard(
            user_id=1, front="词法分析的作用是什么？", back="切分 token",
            chapter_id=ch_attn.id, concept_id=c_unrelated.id,
            due_at=now_db - timedelta(days=10), repetitions=1,
        )
        # 2) Due Dot Product prerequisite card (in scope!)
        card_dot_due = AnkiCard(
            user_id=1, front="为什么注意力打分使用点积后要除以 sqrt(d_k)？", back="防止 softmax 梯度消失",
            chapter_id=ch_attn.id, concept_id=c_dot.id,
            due_at=now_db - timedelta(hours=3), repetitions=1,
        )
        # 3) Not-yet-due Dot Product card (future due_at)
        card_dot_future = AnkiCard(
            user_id=1, front="未到期点积卡", back="答案",
            chapter_id=ch_attn.id, concept_id=c_dot.id,
            due_at=now_db + timedelta(days=2), repetitions=1,
        )
        # 4) Cross-goal due Dot Product card in goal2 (even earlier due, must NEVER leak into goal1!)
        card_cross_goal = AnkiCard(
            user_id=1, front="跨目标点积卡", back="答案",
            chapter_id=ch_other.id, concept_id=c_dot.id,
            due_at=now_db - timedelta(days=20), repetitions=1,
        )
        # 5) Related-chapter concept-relevant card (Cosine Similarity, Tier 3)
        card_cos_due = AnkiCard(
            user_id=1, front="余弦相似度与点积在模长归一化上的区别？", back="除以两向量模长乘积",
            chapter_id=ch_attn.id, concept_id=c_cos.id,
            due_at=now_db - timedelta(days=5), repetitions=1,
        )
        db.add_all([card_unrelated, card_dot_due, card_dot_future, card_cross_goal, card_cos_due])
        await db.flush()

        # Reserved retest question on dot product (for spoiler check).
        q_reserved = Question(
            user_id=1, chapter_id=ch_attn.id, question_type="short_answer",
            content="保留复测题：点积缩放方差推导", answer="Var = d_k",
        )
        db.add(q_reserved)
        await db.flush()
        wq_reserved = WrongQuestion(
            user_id=1, question_id=q_reserved.id, concept_id=c_dot.id,
            next_review_at=now_db - timedelta(days=8),
        )
        db.add(wq_reserved)
        await db.flush()
        rs_reserved = ReviewSchedule(
            user_id=1, item_type="question", item_id=wq_reserved.id,
            scheduled_date=now_db - timedelta(days=8), status="pending",
        )
        db.add(rs_reserved)

    async with db_sessions() as db:
        # A. Normal attention lesson: picks due dot-product prereq card (Tier 2), ignores unrelated same-chapter card,
        # ignores future card, ignores cross-goal card, skips reserved retest question, replaces note probe!
        picked = await select_natural_interleave_candidate(
            db, 1,
            scope_goal_id=goal1.id,
            current_concept_ids=(c_attn.id,),
            related_chapter_ids=(ch_attn.id,),
            remaining_minutes=10,
            now=now,
            reserved_retest_question_ids=(q_reserved.id,),
        )
        assert picked is not None
        assert picked["candidate_kind"] == "anki_card"
        assert picked["item_id"] == card_dot_due.id
        assert picked["match_tier"] == "prerequisite_concept"
        assert picked["replaces_note_probe"] is True
        assert picked["occupies_followup_slot"] is True
        assert picked["updates_interval_on_show"] is False

        # Verify showing/selecting NEVER alters card due_at or repetitions!
        fresh_card = await db.get(AnkiCard, card_dot_due.id)
        assert fresh_card.due_at == now_db - timedelta(hours=3)
        assert fresh_card.repetitions == 1

        # B. Control group: all skip guards return None!
        assert await select_natural_interleave_candidate(
            db, 1, scope_goal_id=goal1.id, current_concept_ids=(c_attn.id,),
            related_chapter_ids=(ch_attn.id,), now=now, already_interleaved_in_unit=True,
        ) is None
        assert await select_natural_interleave_candidate(
            db, 1, scope_goal_id=goal1.id, current_concept_ids=(c_attn.id,),
            related_chapter_ids=(ch_attn.id,), now=now, is_protected_or_deriving=True,
        ) is None
        assert await select_natural_interleave_candidate(
            db, 1, scope_goal_id=goal1.id, current_concept_ids=(c_attn.id,),
            related_chapter_ids=(ch_attn.id,), now=now, is_lookup_or_declined=True,
        ) is None
        assert await select_natural_interleave_candidate(
            db, 1, scope_goal_id=goal1.id, current_concept_ids=(c_attn.id,),
            related_chapter_ids=(ch_attn.id,), now=now, remaining_minutes=1,
        ) is None

        # C. Already answered dot product + cosine in current unit -> ONLY unrelated same-chapter card remains -> MUST return None!
        assert await select_natural_interleave_candidate(
            db, 1,
            scope_goal_id=goal1.id,
            current_concept_ids=(c_attn.id,),
            related_chapter_ids=(ch_attn.id,),
            now=now,
            reserved_retest_question_ids=(q_reserved.id,),
            current_unit_answered_concept_ids=(c_dot.id, c_cos.id),
        ) is None

        # D. When dot product is in repair triage -> falls back to Tier 3 concept-relevant cosine card, never unrelated!
        tier3 = await select_natural_interleave_candidate(
            db, 1,
            scope_goal_id=goal1.id,
            current_concept_ids=(c_attn.id,),
            related_chapter_ids=(ch_attn.id,),
            now=now,
            reserved_retest_question_ids=(q_reserved.id,),
            repair_concept_ids=(c_dot.id,),
        )
        assert tier3 is not None
        assert tier3["item_id"] == card_cos_due.id
        assert tier3["match_tier"] == "related_chapter_concept_relevant"

        # E. Tie-break within same tier (Tier 2): wrong_question (4m, earlier due) vs anki_card (2m, later due)
        # Without reserved_retest_question_ids:
        # - remaining_minutes=3 -> anki_card (2m) fits window, wins over earlier wrong_question (4m)!
        fit_pick = await select_natural_interleave_candidate(
            db, 1,
            scope_goal_id=goal1.id,
            current_concept_ids=(c_attn.id,),
            related_chapter_ids=(ch_attn.id,),
            remaining_minutes=3,
            now=now,
        )
        assert fit_pick is not None
        assert fit_pick["item_id"] == card_dot_due.id
        assert fit_pick["fits_remaining_window"] is True

        # - remaining_minutes=10 -> both fit, earliest due (wq_reserved, due 8 days ago) wins!
        earliest_pick = await select_natural_interleave_candidate(
            db, 1,
            scope_goal_id=goal1.id,
            current_concept_ids=(c_attn.id,),
            related_chapter_ids=(ch_attn.id,),
            remaining_minutes=10,
            now=now,
        )
        assert earliest_pick is not None
        assert earliest_pick["candidate_kind"] == "wrong_question"
        assert earliest_pick["item_id"] == wq_reserved.id

    # F. Tier 1 (current concept) beats Tier 2 (prerequisite)!
    async with db_sessions.begin() as db:
        card_attn_due = AnkiCard(
            user_id=1, front="Self-Attention 为什么要分别投影 Q, K, V？", back="解耦匹配空间与值空间",
            chapter_id=ch_attn.id, concept_id=c_attn.id,
            due_at=now_db - timedelta(minutes=10), repetitions=0,
        )
        db.add(card_attn_due)

    async with db_sessions() as db:
        tier1 = await select_natural_interleave_candidate(
            db, 1,
            scope_goal_id=goal1.id,
            current_concept_ids=(c_attn.id,),
            related_chapter_ids=(ch_attn.id,),
            remaining_minutes=10,
            now=now,
        )
        assert tier1 is not None
        assert tier1["item_id"] == card_attn_due.id
        assert tier1["match_tier"] == "current_concept"


# ---------------------------------------------------------------------------
# 3. Review Triage Wiring (C22, C23, D19 — Retrieval Difficulty vs Repair)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_review_triage_retrieval_difficulty_vs_repair_and_clearing_paths(db_sessions):
    base_time = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
    base_db = to_db_utc(base_time)

    async with db_sessions.begin() as db:
        mat = Material(user_id=1, title="Linear Algebra", file_type="md")
        db.add(mat)
        await db.flush()
        ch = Chapter(material_id=mat.id, title="Eigenvalues", order_index=1)
        db.add(ch)
        await db.flush()
        goal = Goal(user_id=1, title="Linear Algebra Goal", material_id=mat.id, status="active")
        db.add(goal)
        await db.flush()
        concept = Concept(user_id=1, name="特征值", name_normalized="特征值", review_status="confirmed")
        db.add(concept)
        await db.flush()
        card = AnkiCard(
            user_id=1, front="特征值的定义", back="Av = lambda v",
            chapter_id=ch.id, concept_id=concept.id,
            due_at=base_db - timedelta(hours=2), repetitions=2,
        )
        db.add(card)
        await db.flush()
        scope_key = f"goal:{goal.id}"

        # 1) Retrieval difficulty: recalled after light hint + explained conditions -> keep_review_assisted
        await record_review_triage_signal(
            db, 1,
            concept_id=concept.id, scope_key=scope_key,
            attempt_id="triage-assisted-1",
            observed_at=base_time,
            hint_exposure="light",
            recalled_after_light_hint=True,
            explained_conditions=True,
            turn_seq=1,
            goal_id=goal.id,
        )

    async with db_sessions() as db:
        res_assisted = await evaluate_concept_review_triage(
            db, 1, concept_id=concept.id, scope_key=scope_key, now=base_time + timedelta(minutes=5),
        )
        assert res_assisted["triage"] == "keep_review_assisted"
        assert res_assisted["schedule_as_assisted"] is True
        assert res_assisted["temporarily_pause_repetitive_flashcards"] is False
        assert res_assisted["preserve_original_card"] is True
        assert res_assisted["preserve_due_date"] is True

        # Non-repair guards: single slip + unknown hint exposure + cross-scope misconception -> NEVER repair!
        await record_review_triage_signal(
            db, 1, concept_id=concept.id, scope_key=scope_key,
            attempt_id="triage-slip-1", observed_at=base_time + timedelta(minutes=10),
            hint_exposure="none", mechanism_misconception_key="confuses_det_trace",
            turn_seq=2, goal_id=goal.id,
        )
        await record_review_triage_signal(
            db, 1, concept_id=concept.id, scope_key=scope_key,
            attempt_id="triage-unknown-hint", observed_at=base_time + timedelta(minutes=12),
            hint_exposure="unknown", mechanism_misconception_key="confuses_det_trace",
            turn_seq=3, goal_id=goal.id,
        )
        await record_review_triage_signal(
            db, 1, concept_id=concept.id, scope_key="goal:999",
            attempt_id="triage-other-scope", observed_at=base_time + timedelta(minutes=13),
            hint_exposure="none", mechanism_misconception_key="confuses_det_trace",
            turn_seq=4,
        )
        await db.commit()

        still_not_repair = await evaluate_concept_review_triage(
            db, 1, concept_id=concept.id, scope_key=scope_key, now=base_time + timedelta(minutes=15),
        )
        assert still_not_repair["triage"] != "repair"

        # 2) Second distinct attempt with SAME stable mechanism misconception & known hint -> repair!
        await record_review_triage_signal(
            db, 1, concept_id=concept.id, scope_key=scope_key,
            attempt_id="triage-slip-2", observed_at=base_time + timedelta(minutes=20),
            hint_exposure="none", mechanism_misconception_key="confuses_det_trace",
            turn_seq=5, goal_id=goal.id,
        )
        await db.commit()

        res_repair = await evaluate_concept_review_triage(
            db, 1, concept_id=concept.id, scope_key=scope_key, now=base_time + timedelta(minutes=25),
        )
        assert res_repair["triage"] == "repair"
        assert res_repair["temporarily_pause_repetitive_flashcards"] is True
        assert res_repair["preserve_original_card"] is True
        assert res_repair["preserve_due_date"] is True
        assert res_repair["preserve_manual_entry"] is True
        assert res_repair["preserve_formal_retest"] is True
        assert res_repair["no_early_credit"] is True
        assert res_repair["misconception_key"] == "confuses_det_trace"

        # Original card & due date completely preserved!
        fresh_card = await db.get(AnkiCard, card.id)
        assert fresh_card.due_at == base_db - timedelta(hours=2)
        assert fresh_card.repetitions == 2

        # Natural interleaving automatically skips concept in DB repair triage!
        assert await select_natural_interleave_candidate(
            db, 1, scope_goal_id=goal.id, current_concept_ids=(concept.id,),
            now=base_time + timedelta(minutes=25),
        ) is None

        # 3a) Next local calendar day clears repair automatically (never hides card forever)!
        # base_time is 2026-12-12 10:00 UTC = 18:00 Asia/Shanghai; +7 hours = 2026-12-13 01:00 Asia/Shanghai.
        res_next_day = await evaluate_concept_review_triage(
            db, 1, concept_id=concept.id, scope_key=scope_key,
            now=base_time + timedelta(hours=7), tz_name="Asia/Shanghai",
        )
        assert res_next_day["triage"] == "normal"
        assert res_next_day["expired_to_normal"] is True

        # 3b) Revoking second misconception event clears repair on the same day!
        await record_review_triage_signal(
            db, 1, concept_id=concept.id, scope_key=scope_key,
            attempt_id="triage-slip-2", observed_at=base_time + timedelta(minutes=26),
            revoked=True, turn_seq=6, goal_id=goal.id,
        )
        await db.commit()
        res_revoked = await evaluate_concept_review_triage(
            db, 1, concept_id=concept.id, scope_key=scope_key, now=base_time + timedelta(minutes=27),
        )
        assert res_revoked["triage"] != "repair"

        # 3c) Re-trigger repair then clear via repaired_explained_difference!
        await record_review_triage_signal(
            db, 1, concept_id=concept.id, scope_key=scope_key,
            attempt_id="triage-slip-3", observed_at=base_time + timedelta(minutes=30),
            hint_exposure="none", mechanism_misconception_key="confuses_det_trace",
            turn_seq=7, goal_id=goal.id,
        )
        await db.commit()
        assert (await evaluate_concept_review_triage(
            db, 1, concept_id=concept.id, scope_key=scope_key, now=base_time + timedelta(minutes=31),
        ))["triage"] == "repair"

        await record_review_triage_signal(
            db, 1, concept_id=concept.id, scope_key=scope_key,
            attempt_id="triage-repaired-1", observed_at=base_time + timedelta(minutes=35),
            repaired_explained_difference=True, turn_seq=8, goal_id=goal.id,
        )
        await db.commit()
        res_repaired = await evaluate_concept_review_triage(
            db, 1, concept_id=concept.id, scope_key=scope_key, now=base_time + timedelta(minutes=36),
        )
        assert res_repaired["triage"] == "normal"


# ---------------------------------------------------------------------------
# 4. D17 One-Click Inline Submit, Partial Answers, Idempotency, Auth & Fault Isolation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_d17_inline_submit_http_partial_idempotency_conflict_auth_and_v1_compat(db_sessions):
    user_box = {"uid": 1}
    app = _make_coach_app(db_sessions, user_box)

    async with db_sessions.begin() as db:
        conv1 = ChatConversation(user_id=1, title="Attention Lesson")
        conv2 = ChatConversation(user_id=1, title="Other Lesson")
        db.add_all([conv1, conv2])
        await db.flush()

        # Also create a v1 draft-only card on conv1 to verify 100% backward compatibility.
        v1_msg = ChatMessage(conversation_id=conv1.id, role="assistant", content="v1 fallback")
        db.add(v1_msg)
        await db.flush()
        v1_bid = uuid4()
        v1_block = QuestionSet(
            block_id=v1_bid,
            title="旧版草稿卡",
            questions=[QuestionPrompt(id=1, text="旧版题目", format="free_text")],
        )
        db.add(ChatUIBlock(
            conversation_id=conv1.id, block_id=str(v1_bid), user_id=1,
            source_message_id=v1_msg.id, version=1, payload=v1_block.model_dump(mode="json"),
        ))

        created_v2 = await create_submittable_question_set(
            db, 1, conv1.id,
            title="随堂三题",
            questions=[
                QuestionPromptV2(
                    id=1, text="解释缩放点积为何除以 sqrt(d_k)", format="free_text",
                    binding=QuestionItemBinding(kind="free_ai"),
                ),
                QuestionPromptV2(
                    id=2, text="Softmax 输出各分量之和等于 1。", format="boolean",
                    binding=QuestionItemBinding(kind="summary_cited"),
                ),
                QuestionPromptV2(
                    id=3, text="多头注意力的主要收益是什么？", format="free_text",
                    binding=QuestionItemBinding(kind="free_ai"),
                ),
            ],
        )

    # Verify blocks_for_messages serves BOTH v1 draft card and v2 inline card (with internal binding stripped!).
    async with db_sessions() as db:
        loaded = await blocks_for_messages(db, 1, conv1.id, [v1_msg.id, created_v2["message_id"]])
        assert loaded[v1_msg.id][0]["version"] == 1
        assert loaded[v1_msg.id][0]["action"] == "append_to_draft"
        v2_public = loaded[created_v2["message_id"]][0]
        assert v2_public["version"] == 2
        assert v2_public["action"] == "submit_inline"
        assert all("binding" not in q for q in v2_public["questions"])

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        # 1) Partial submission (only Q1 answered; Q2 & Q3 unanswered).
        payload_q1 = {
            "conversation_id": conv1.id,
            "message_id": created_v2["message_id"],
            "block_id": created_v2["block_id"],
            "version": 2,
            "items": [
                {"question_id": 1, "attempt_id": "att-d17-q1", "answer_text": "控制方差避免进入饱和区"},
            ],
        }
        r1 = await client.post("/api/coach/question-sets/submit", json=payload_q1)
        assert r1.status_code == 200, r1.text
        body1 = r1.json()
        assert body1["committed_count"] == 1
        assert body1["unanswered_question_ids"] == [2, 3]
        assert body1["results"][0]["question_id"] == 1
        assert body1["results"][0]["route"] == "l1_coach_feedback"
        assert body1["results"][0]["l2_credited"] is False
        assert body1["results"][0]["idempotent_replay"] is False
        assert body1["results"][0]["feedback_status"] == "ready"

        # 2) Double-click idempotency: exact same (attempt_id, answer_text) returns cached receipt without double write!
        r_dup = await client.post("/api/coach/question-sets/submit", json=payload_q1)
        assert r_dup.status_code == 200
        assert r_dup.json()["results"][0]["idempotent_replay"] is True
        assert r_dup.json()["results"][0]["learning_event_id"] == body1["results"][0]["learning_event_id"]

        async with db_sessions() as db:
            l1_count = await db.scalar(
                select(func.count()).select_from(LearningEvent).where(
                    LearningEvent.user_id == 1,
                    LearningEvent.event_type == "practice.answered",
                )
            )
            assert l1_count == 1

        # 3) Conflicting attempt_id with a DIFFERENT answer -> 409 Conflict!
        payload_conflict = {
            **payload_q1,
            "items": [
                {"question_id": 1, "attempt_id": "att-d17-q1", "answer_text": "另一个完全不同的答案"},
            ],
        }
        r_conflict = await client.post("/api/coach/question-sets/submit", json=payload_conflict)
        assert r_conflict.status_code == 409

        # 4) Client spoofing (attempting to pass answer_key or binding) -> 422 rejected!
        payload_spoof = {
            **payload_q1,
            "items": [
                {
                    "question_id": 2,
                    "attempt_id": "att-d17-spoof",
                    "answer_text": "正确",
                    "answer_key": "正确",
                },
            ],
        }
        r_spoof = await client.post("/api/coach/question-sets/submit", json=payload_spoof)
        assert r_spoof.status_code == 422

        # 5) Wrong block version -> 409 Conflict!
        r_bad_ver = await client.post("/api/coach/question-sets/submit", json={
            **payload_q1,
            "version": 1,
            "items": [{"question_id": 2, "attempt_id": "att-d17-ver", "answer_text": "正确"}],
        })
        assert r_bad_ver.status_code == 409

        # 6) Cross-conversation replay -> 404 Not Found!
        r_cross_conv = await client.post("/api/coach/question-sets/submit", json={
            **payload_q1,
            "conversation_id": conv2.id,
            "items": [{"question_id": 2, "attempt_id": "att-d17-xconv", "answer_text": "正确"}],
        })
        assert r_cross_conv.status_code == 404

        # 7) Cross-user unauthorized replay (User 2 tries User 1's card) -> 404 Not Found!
        user_box["uid"] = 2
        r_cross_user = await client.post("/api/coach/question-sets/submit", json={
            **payload_q1,
            "items": [{"question_id": 2, "attempt_id": "att-d17-xuser", "answer_text": "正确"}],
        })
        assert r_cross_user.status_code == 404


@pytest.mark.asyncio
async def test_d17_feedback_generation_failure_never_rolls_back_or_double_submits(db_sessions):
    async with db_sessions.begin() as db:
        conv = ChatConversation(user_id=1, title="Feedback Fault Isolation")
        db.add(conv)
        await db.flush()
        created = await create_submittable_question_set(
            db, 1, conv.id,
            title="故障隔离测试",
            questions=[QuestionPromptV2(id=1, text="解释梯度裁剪", binding=QuestionItemBinding(kind="free_ai"))],
        )

    def broken_feedback(_receipt: dict) -> str:
        raise RuntimeError("synthetic LLM feedback timeout")

    req = SubmitQuestionSetRequest(
        conversation_id=conv.id,
        message_id=created["message_id"],
        block_id=created["block_id"],
        version=2,
        items=[QuestionSetItemSubmission(question_id=1, attempt_id="att-fault-1", answer_text="限制梯度范数上限")],
    )

    async with db_sessions() as db:
        res = await submit_question_set_answers(db, 1, req, feedback_generator=broken_feedback)
        assert res["committed_count"] == 1
        item_res = res["results"][0]
        assert item_res["committed"] is True
        assert item_res["feedback_status"] == "degraded"
        assert "已安全保存" in item_res["feedback_error"]

    # Fresh session confirms Phase 1 commit survived Phase 2 failure!
    async with db_sessions() as db:
        l1_count = await db.scalar(
            select(func.count()).select_from(LearningEvent).where(
                LearningEvent.user_id == 1,
                LearningEvent.event_type == "practice.answered",
            )
        )
        assert l1_count == 1

        # Re-submitting same attempt_id returns cached receipt without double submit!
        replay = await submit_question_set_answers(db, 1, req)
        assert replay["results"][0]["idempotent_replay"] is True

        l1_count_after = await db.scalar(
            select(func.count()).select_from(LearningEvent).where(
                LearningEvent.user_id == 1,
                LearningEvent.event_type == "practice.answered",
            )
        )
        assert l1_count_after == 1


# ---------------------------------------------------------------------------
# 5. C25 & D19 Three-Way Dispatch + Anti-Double-Schedule Guard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_d19_c25_three_way_dispatch_and_anti_double_schedule_at_most_once(db_sessions):
    now = utc_now_db()
    due_t0 = now - timedelta(hours=6)

    async with db_sessions.begin() as db:
        mat = Material(user_id=1, title="Python Exceptions", file_type="md")
        mat_other = Material(user_id=1, title="Second Goal Material", file_type="md")
        db.add_all([mat, mat_other])
        await db.flush()

        ch = Chapter(material_id=mat.id, title="TypeError", order_index=1)
        ch_other = Chapter(material_id=mat_other.id, title="Other", order_index=1)
        db.add_all([ch, ch_other])
        await db.flush()

        goal = Goal(user_id=1, title="Python Mastery", material_id=mat.id, status="active")
        goal_other = Goal(user_id=1, title="Other Goal", material_id=mat_other.id, status="active")
        db.add_all([goal, goal_other])
        await db.flush()

        task = Task(goal_id=goal.id, title="Exception Handling", chapter_id=ch.id, status="pending")
        db.add(task)
        await db.flush()

        db.add(GoalOutcomePolicy(
            user_id=1, goal_id=goal.id, mode="source_based",
            source_material_id=mat.id, auto_schedule=False,
        ))

        c_type_err = Concept(user_id=1, name="TypeError", name_normalized="typeerror", review_status="confirmed")
        c_extra = Concept(user_id=1, name="ValueError", name_normalized="valueerror", review_status="confirmed")
        db.add_all([c_type_err, c_extra])
        await db.flush()

        # Objective formal question #1 (single concept, has answer key)
        q_formal = Question(
            user_id=1, chapter_id=ch.id, question_type="fill_blank",
            content="'a' + 1 raises which built-in exception?",
            answer="TypeError",
        )
        # Objective formal question #2 (for reverse-order ordinary-first vs equivalence test)
        q_formal2 = Question(
            user_id=1, chapter_id=ch.id, question_type="fill_blank",
            content="len(42) raises which built-in exception?",
            answer="TypeError",
        )
        # Objective formal question #3 (for hinted/revealed non-laundering test)
        q_hinted = Question(
            user_id=1, chapter_id=ch.id, question_type="fill_blank",
            content="None() raises which built-in exception?",
            answer="TypeError",
        )
        # Multi-concept objective question (must NEVER grant equivalence credit!)
        q_multi = Question(
            user_id=1, chapter_id=ch.id, question_type="fill_blank",
            content="Multi-concept exception question?",
            answer="TypeError",
        )
        db.add_all([q_formal, q_formal2, q_hinted, q_multi])
        await db.flush()

        db.add_all([
            ConceptLink(user_id=1, concept_id=c_type_err.id, target_type="question", target_id=q_formal.id),
            ConceptLink(user_id=1, concept_id=c_type_err.id, target_type="question", target_id=q_formal2.id),
            ConceptLink(user_id=1, concept_id=c_type_err.id, target_type="question", target_id=q_hinted.id),
            ConceptLink(user_id=1, concept_id=c_type_err.id, target_type="question", target_id=q_multi.id),
            ConceptLink(user_id=1, concept_id=c_extra.id, target_type="question", target_id=q_multi.id),
        ])

        # Due ordinary AnkiCard for Route 2 test
        card_ordinary = AnkiCard(
            user_id=1, front="Ordinary card prompt", back="Ordinary answer",
            chapter_id=ch.id, concept_id=c_type_err.id, due_at=due_t0, repetitions=0,
        )
        # Due WrongQuestion + ReviewSchedule for Route 2 test (separate question)
        wq_ordinary = WrongQuestion(
            user_id=1, question_id=q_multi.id, concept_id=c_type_err.id, next_review_at=due_t0,
        )
        # Due WrongQuestion + ReviewSchedule tied to q_formal (for Route 3 equivalence credit)
        wq_formal = WrongQuestion(
            user_id=1, question_id=q_formal.id, concept_id=c_type_err.id, next_review_at=due_t0,
        )
        # Signed pinned card for q_formal
        card_signed = AnkiCard(
            user_id=1, front=q_formal.content, back=q_formal.answer,
            chapter_id=ch.id, concept_id=c_type_err.id, due_at=due_t0, repetitions=0,
        )
        # Unsigned legacy card with IDENTICAL text (must be REJECTED from equivalence credit!)
        card_unsigned = AnkiCard(
            user_id=1, front=q_formal.content, back=q_formal.answer,
            chapter_id=ch.id, concept_id=c_type_err.id, due_at=due_t0, repetitions=0,
        )
        # Signed card that gets hand-edited afterwards (must be REJECTED from equivalence credit!)
        card_edited = AnkiCard(
            user_id=1, front=q_formal.content, back=q_formal.answer,
            chapter_id=ch.id, concept_id=c_type_err.id, due_at=due_t0, repetitions=0,
        )
        # Signed card for q_formal2 (ordinary-first -> equivalence-second race test!)
        card_race = AnkiCard(
            user_id=1, front=q_formal2.content, back=q_formal2.answer,
            chapter_id=ch.id, concept_id=c_type_err.id, due_at=due_t0, repetitions=0,
        )
        db.add_all([
            card_ordinary, wq_ordinary, wq_formal,
            card_signed, card_unsigned, card_edited, card_race,
        ])
        await db.flush()

        rs_ordinary = ReviewSchedule(
            user_id=1, item_type="question", item_id=wq_ordinary.id,
            scheduled_date=due_t0, status="pending", repetitions=0,
        )
        rs_formal = ReviewSchedule(
            user_id=1, item_type="question", item_id=wq_formal.id,
            scheduled_date=due_t0, status="pending", repetitions=0,
        )
        db.add_all([rs_ordinary, rs_formal])
        await db.flush()

        sources1 = await outcome_questions(db, 1, task, goal, None, question_id=q_formal.id)
        sources2 = await outcome_questions(db, 1, task, goal, None, question_id=q_formal2.id)
        sources_hint = await outcome_questions(db, 1, task, goal, None, question_id=q_hinted.id)
        rev1 = sources1[0].revision
        rev2 = sources2[0].revision
        rev_hint = sources_hint[0].revision

        assert await pin_question_card(db, 1, task_id=task.id, card_id=card_signed.id,
                                       question_id=q_formal.id, revision=rev1) is True
        assert await pin_question_card(db, 1, task_id=task.id, card_id=card_edited.id,
                                       question_id=q_formal.id, revision=rev1) is True
        assert await pin_question_card(db, 1, task_id=task.id, card_id=card_race.id,
                                       question_id=q_formal2.id, revision=rev2) is True

        # Hand-edit card_edited prompt AFTER pinning -> signature invalidated!
        card_edited.front = q_formal.content + " (hand edited)"

        # Also create an early (not-yet-unlocked) scheduled OutcomeRetest for unlock check.
        origin_eval = OutputEvaluation(
            user_id=1, task_id=task.id, attempt_id="origin-eval-1",
            output_text="wrong", grounding="answer_key", score=0, passed=False,
            completed_task=False, verdict="objective_verified",
            assessment_meta={"flow": "first_party_outcome_v1"},
        )
        db.add(origin_eval)
        await db.flush()
        early_retest = OutcomeRetest(
            user_id=1, goal_id=goal.id, task_id=task.id, evaluation_id=origin_eval.id,
            question_id=q_formal.id, due_date=date.today() + timedelta(days=3),
            mode="source_based", status="scheduled",
            source_ref={**sources1[0].reference(), "flow": "first_party_outcome_v1", "concept_ids": [c_type_err.id]},
        )
        db.add(early_retest)

        conv = ChatConversation(user_id=1, title="Three-Way Dispatch Session")
        db.add(conv)
        await db.flush()

        # Card A: Route 1 (free_ai) + Route 2 (ordinary AnkiCard + ordinary WrongQuestion)
        qset_a = await create_submittable_question_set(
            db, 1, conv.id,
            title="课堂三路分派 A",
            questions=[
                QuestionPromptV2(id=1, text="自由问答：为什么要有异常层级？",
                                 binding=QuestionItemBinding(kind="free_ai", concept_id=c_type_err.id)),
                QuestionPromptV2(id=2, text="Ordinary card prompt",
                                 binding=QuestionItemBinding(kind="anki_card", card_id=card_ordinary.id)),
                QuestionPromptV2(id=3, text=q_multi.content,
                                 binding=QuestionItemBinding(kind="wrong_question", wrong_question_id=wq_ordinary.id)),
            ],
        )

        # Card B: Route 3 formal outcome (q_formal) + same signed card bound as ordinary card (double-schedule test!)
        qset_b = await create_submittable_question_set(
            db, 1, conv.id,
            title="正式题与等价抵扣 B",
            questions=[
                QuestionPromptV2(
                    id=1, text=q_formal.content,
                    binding=QuestionItemBinding(
                        kind="formal_outcome", goal_id=goal.id, task_id=task.id,
                        question_id=q_formal.id, question_revision=rev1, hint_exposure="none",
                    ),
                ),
                QuestionPromptV2(
                    id=2, text=card_signed.front,
                    binding=QuestionItemBinding(
                        kind="anki_card", card_id=card_signed.id, due_marker=to_utc_iso(due_t0),
                    ),
                ),
            ],
        )

        # Card C: Early locked retest + hinted formal question
        with pytest.raises(HTTPException) as early:
            await create_submittable_question_set(
                db, 1, conv.id, title="尚未开放的复测",
                questions=[QuestionPromptV2(id=1, text=q_formal.content, binding=QuestionItemBinding(
                    kind="formal_outcome", goal_id=goal.id, task_id=task.id,
                    retest_id=early_retest.id, question_id=q_formal.id, question_revision=rev1,
                ))],
            )
        assert early.value.status_code == 409
        qset_c = await create_submittable_question_set(
            db, 1, conv.id,
            title="限制条件测试 C",
            questions=[
                QuestionPromptV2(
                    id=2, text=q_hinted.content,
                    binding=QuestionItemBinding(
                        kind="formal_outcome", goal_id=goal.id, task_id=task.id,
                        question_id=q_hinted.id, question_revision=rev_hint,
                        hint_exposure="light",
                    ),
                ),
            ],
        )

        # Card D: Reverse-order race test (ordinary classroom submit FIRST, formal equivalence SECOND!)
        qset_d = await create_submittable_question_set(
            db, 1, conv.id,
            title="普通优先再等价 D",
            questions=[
                QuestionPromptV2(
                    id=1, text=card_race.front,
                    binding=QuestionItemBinding(
                        kind="anki_card", card_id=card_race.id, due_marker=to_utc_iso(due_t0),
                    ),
                ),
                QuestionPromptV2(
                    id=2, text=q_formal2.content,
                    binding=QuestionItemBinding(
                        kind="formal_outcome", goal_id=goal.id, task_id=task.id,
                        question_id=q_formal2.id, question_revision=rev2, hint_exposure="none",
                    ),
                ),
            ],
        )

    # --- Test Route 1 + Route 2 (missing self_rating NEVER fabricates rating!) ---
    async with db_sessions() as db:
        res_a1 = await submit_question_set_answers(
            db, 1,
            SubmitQuestionSetRequest(
                conversation_id=conv.id, message_id=qset_a["message_id"],
                block_id=qset_a["block_id"], version=2,
                items=[
                    QuestionSetItemSubmission(question_id=1, attempt_id="att-r1", answer_text="便于按父类统一捕获"),
                    QuestionSetItemSubmission(question_id=2, attempt_id="att-r2-norate", answer_text="回忆答案"),
                ],
            ),
            now=now,
        )
        assert res_a1["committed_count"] == 1
        assert res_a1["pending_rating_count"] == 1
        assert res_a1["results"][0]["route"] == "l1_coach_feedback"
        assert res_a1["results"][0]["l2_credited"] is False
        assert res_a1["results"][1]["status"] == "needs_self_rating"
        assert res_a1["results"][1]["schedule_updated"] is False

        # Ordinary card was NOT modified when self_rating was omitted!
        c_ord = await db.get(AnkiCard, card_ordinary.id)
        assert c_ord.repetitions == 0
        assert c_ord.due_at == due_t0

        # Now submit Route 2 ordinary card & wrong question WITH explicit self-rating=4!
        res_a2 = await submit_question_set_answers(
            db, 1,
            SubmitQuestionSetRequest(
                conversation_id=conv.id, message_id=qset_a["message_id"],
                block_id=qset_a["block_id"], version=2,
                items=[
                    QuestionSetItemSubmission(
                        question_id=2, attempt_id="att-r2-rated", answer_text="回忆答案", self_rating=4,
                    ),
                    QuestionSetItemSubmission(
                        question_id=3, attempt_id="att-r2-wq", answer_text="错题思路", self_rating=4,
                    ),
                ],
            ),
            now=now,
        )
        assert res_a2["committed_count"] == 2
        assert res_a2["results"][0]["schedule_updated"] is True
        assert res_a2["results"][0]["l2_credited"] is False
        assert res_a2["results"][1]["schedule_updated"] is True
        assert res_a2["results"][1]["l2_credited"] is False

        c_ord_after = await db.get(AnkiCard, card_ordinary.id)
        assert c_ord_after.repetitions == 1
        assert c_ord_after.due_at > now
        wq_ord_after = await db.get(WrongQuestion, wq_ordinary.id)
        assert wq_ord_after.review_count == 1

    # --- Test Route 3 guards: early retest unlock -> 409; hinted formal -> awaiting_review, NO equivalence credit! ---
    async with db_sessions() as db:
        # Hinted formal submission (server binding has hint_exposure="light") -> CANNOT be downgraded by client!
        res_hinted = await submit_question_set_answers(
            db, 1,
            SubmitQuestionSetRequest(
                conversation_id=conv.id, message_id=qset_c["message_id"],
                block_id=qset_c["block_id"], version=2,
                items=[QuestionSetItemSubmission(
                    question_id=2, attempt_id="att-hinted", answer_text="TypeError",
                    hint_exposure="none", used_hint=False,
                )],
            ),
            now=now,
        )
        assert res_hinted["results"][0]["passed"] is None
        assert res_hinted["results"][0]["l2_credited"] is False
        assert res_hinted["results"][0]["credited_review_event_ids"] == []
        assert (await db.get(AnkiCard, card_signed.id)).repetitions == 0

    # --- Test Route 3 clean formal submission + equivalence credit + Anti-Double-Schedule Guard ---
    async with db_sessions() as db:
        res_b_formal = await submit_question_set_answers(
            db, 1,
            SubmitQuestionSetRequest(
                conversation_id=conv.id, message_id=qset_b["message_id"],
                block_id=qset_b["block_id"], version=2,
                items=[QuestionSetItemSubmission(
                    question_id=1, attempt_id="att-formal-clean", answer_text="TypeError",
                )],
            ),
            now=now,
        )
        r_formal = res_b_formal["results"][0]
        assert r_formal["passed"] is True
        assert r_formal["score"] == 100
        assert r_formal["l2_credited"] is True
        # Exactly 2 due items credited: wq_formal's ReviewSchedule + card_signed!
        assert len(r_formal["credited_review_event_ids"]) == 2

        c_signed_after = await db.get(AnkiCard, card_signed.id)
        due_after_first = c_signed_after.due_at
        assert c_signed_after.repetitions == 1
        assert (await db.get(ReviewSchedule, rs_formal.id)).repetitions == 1
        # Unsigned legacy card & hand-edited card strictly REJECTED!
        assert (await db.get(AnkiCard, card_unsigned.id)).repetitions == 0
        assert (await db.get(AnkiCard, card_edited.id)).repetitions == 0

        # Now try to ALSO schedule card_signed via classroom ordinary card path using old due_marker ->
        # Anti-double-schedule guard reads receipt and MUST NOT advance due_at or repetitions a second time!
        res_b_second = await submit_question_set_answers(
            db, 1,
            SubmitQuestionSetRequest(
                conversation_id=conv.id, message_id=qset_b["message_id"],
                block_id=qset_b["block_id"], version=2,
                items=[QuestionSetItemSubmission(
                    question_id=2, attempt_id="att-signed-second", answer_text="TypeError", self_rating=5,
                )],
            ),
            now=now,
        )
        assert res_b_second["results"][0]["schedule_updated"] is False
        assert res_b_second["results"][0]["already_scheduled"] is True
        c_signed_still = await db.get(AnkiCard, card_signed.id)
        assert c_signed_still.repetitions == 1
        assert c_signed_still.due_at == due_after_first

    # --- Test Reverse Order (D19): ordinary card claims opportunity FIRST, then formal outcome runs SECOND ---
    async with db_sessions() as db:
        res_d_ord = await submit_question_set_answers(
            db, 1,
            SubmitQuestionSetRequest(
                conversation_id=conv.id, message_id=qset_d["message_id"],
                block_id=qset_d["block_id"], version=2,
                items=[QuestionSetItemSubmission(
                    question_id=1, attempt_id="att-race-ord", answer_text="TypeError", self_rating=4,
                )],
            ),
            now=now,
        )
        assert res_d_ord["results"][0]["schedule_updated"] is True
        c_race_after_ord = await db.get(AnkiCard, card_race.id)
        due_race_first = c_race_after_ord.due_at
        assert c_race_after_ord.repetitions == 1

        # Second writer: formal outcome on q_formal2 -> succeeds as formal fact, does NOT double-schedule card_race!
        res_d_formal = await submit_question_set_answers(
            db, 1,
            SubmitQuestionSetRequest(
                conversation_id=conv.id, message_id=qset_d["message_id"],
                block_id=qset_d["block_id"], version=2,
                items=[QuestionSetItemSubmission(
                    question_id=2, attempt_id="att-race-formal", answer_text="TypeError",
                )],
            ),
            now=now,
        )
        assert res_d_formal["results"][0]["passed"] is True
        assert res_d_formal["results"][0]["credited_review_event_ids"] == []
        c_race_after_formal = await db.get(AnkiCard, card_race.id)
        assert c_race_after_formal.repetitions == 1
        assert c_race_after_formal.due_at == due_race_first

        # Direct claim_review_opportunity_once on the exact same (card_race, due_t0) returns already_claimed!
        second_claim = await claim_review_opportunity_once(
            db, 1,
            opportunity_kind="anki_card",
            opportunity_id=card_race.id,
            due_marker=due_t0,
            source="review_page_retry",
            attempt_id="att-direct-retry",
        )
        assert second_claim["claimed"] is False
        assert second_claim["already_claimed"] is True
        assert second_claim["claimed_by_attempt_id"] == "att-race-ord"

    # --- Test stale question revision change -> 409 Conflict! ---
    async with db_sessions.begin() as db:
        q_row = await db.get(Question, q_formal2.id)
        stale_qset = await create_submittable_question_set(
            db, 1, conv.id,
            title="版本过期测试",
            questions=[
                QuestionPromptV2(
                    id=1, text=q_row.content,
                    binding=QuestionItemBinding(
                        kind="formal_outcome", goal_id=goal.id, task_id=task.id,
                        question_id=q_formal2.id, question_revision=rev2,
                    ),
                ),
            ],
        )

        q_row.content = q_row.content + " (revised v2)"

    async with db_sessions() as db:
        with pytest.raises(HTTPException) as exc_rev:
            await submit_question_set_answers(
                db, 1,
                SubmitQuestionSetRequest(
                    conversation_id=conv.id, message_id=stale_qset["message_id"],
                    block_id=stale_qset["block_id"], version=2,
                    items=[QuestionSetItemSubmission(question_id=1, attempt_id="att-stale-rev", answer_text="TypeError")],
                ),
                now=now,
            )
        assert exc_rev.value.status_code == 409

    # --- Test multi-concept & cross-goal rejection from credit_due_reviews ---
    async with db_sessions() as db:
        multi_sources = await outcome_questions(db, 1, task, goal, None, question_id=q_multi.id)
        multi_eval = OutputEvaluation(
            user_id=1, task_id=task.id, attempt_id="att-multi-eval",
            output_text="TypeError", grounding="answer_key", score=100, passed=True,
            completed_task=False, verdict="objective_verified",
            source_ref=multi_sources[0].view(),
            assessment_meta={
                "flow": "first_party_outcome_v1",
                "assessment_status": "objective_verified",
                "hint_exposure": "none",
                "source_event_id": 99999,
                "concept_ids": [c_type_err.id, c_extra.id],
            },
        )
        db.add(multi_eval)
        await db.flush()
        # Multi-concept MUST return [] (strictly rejected)!
        assert await credit_due_reviews(db, 1, goal.id, multi_sources[0], multi_eval, now) == []
        # Cross-goal MUST return [] (strictly rejected)!
        assert await credit_due_reviews(db, 1, goal_other.id, multi_sources[0], multi_eval, now) == []


@pytest.mark.asyncio
async def test_c25_unlocked_formal_retest_and_assisted_ordinary_review_cap(db_sessions):
    now = utc_now_db()
    due_t0 = now - timedelta(hours=4)

    async with db_sessions.begin() as db:
        mat = Material(user_id=1, title="Retest Material", file_type="md")
        db.add(mat)
        await db.flush()
        ch = Chapter(material_id=mat.id, title="Ch1", order_index=1)
        db.add(ch)
        await db.flush()
        goal = Goal(user_id=1, title="Retest Goal", material_id=mat.id, status="active")
        db.add(goal)
        await db.flush()
        task = Task(goal_id=goal.id, title="T1", chapter_id=ch.id, status="pending")
        db.add(task)
        await db.flush()
        db.add(GoalOutcomePolicy(
            user_id=1, goal_id=goal.id, mode="source_based",
            source_material_id=mat.id, auto_schedule=False,
        ))
        concept = Concept(user_id=1, name="KeyError", name_normalized="keyerror", review_status="confirmed")
        db.add(concept)
        await db.flush()
        q_orig = Question(
            user_id=1, chapter_id=ch.id, question_type="fill_blank",
            content="dict()['a'] raises which exception?", answer="KeyError",
        )
        q = Question(
            user_id=1, chapter_id=ch.id, question_type="fill_blank",
            content="{}['missing'] raises which exception?", answer="KeyError",
        )
        db.add_all([q_orig, q])
        await db.flush()
        db.add_all([
            ConceptLink(user_id=1, concept_id=concept.id, target_type="question", target_id=q_orig.id),
            ConceptLink(user_id=1, concept_id=concept.id, target_type="question", target_id=q.id),
        ])

        orig_sources = await outcome_questions(db, 1, task, goal, None, question_id=q_orig.id)
        sources = await outcome_questions(db, 1, task, goal, None, question_id=q.id)
        rev = sources[0].revision

        # Due signed card for q + ordinary card with server-side answer_revealed=True
        card_signed = AnkiCard(
            user_id=1, front=q.content, back=q.answer,
            chapter_id=ch.id, concept_id=concept.id, due_at=due_t0, repetitions=0,
        )
        card_revealed = AnkiCard(
            user_id=1, front="Revealed card", back="Answer",
            chapter_id=ch.id, concept_id=concept.id, due_at=due_t0, repetitions=0,
        )
        db.add_all([card_signed, card_revealed])
        await db.flush()
        assert await pin_question_card(db, 1, task_id=task.id, card_id=card_signed.id,
                                       question_id=q.id, revision=rev) is True

        origin_eval = OutputEvaluation(
            user_id=1, task_id=task.id, attempt_id="origin-eval-retest",
            material_id=mat.id, chapter_id=ch.id,
            output_text="IndexError", grounding="answer_key", score=0, passed=False,
            completed_task=False, verdict="objective_verified",
            source_ref=orig_sources[0].view(),
            assessment_meta={"flow": "first_party_outcome_v1", "concept_ids": [concept.id]},
        )
        db.add(origin_eval)
        await db.flush()

        # Completed remediation task finished 3 days ago (satisfies retest_delay_days=2!)
        remedial_task = Task(
            goal_id=goal.id, parent_task_id=task.id, title="Remediation step",
            chapter_id=ch.id, status="completed", planner_origin="remediation",
            planning_idempotency_key=f"remediation:{origin_eval.id}:1",
            completed_at=now - timedelta(days=3),
        )
        db.add(remedial_task)
        await db.flush()

        # Unlocked scheduled retest (remediation completed 3 days ago & due_date <= today!)
        ready_retest = OutcomeRetest(
            user_id=1, goal_id=goal.id, task_id=task.id, evaluation_id=origin_eval.id,
            question_id=q.id, due_date=date.today() - timedelta(days=1),
            mode="source_based", status="scheduled",
            source_ref={**sources[0].reference(), "flow": "first_party_outcome_v1", "concept_ids": [concept.id]},
        )
        db.add(ready_retest)
        await db.flush()

        conv = ChatConversation(user_id=1, title="Unlocked Retest Classroom")
        db.add(conv)
        await db.flush()

        qset = await create_submittable_question_set(
            db, 1, conv.id,
            title="到期复测与辅助卡测试",
            questions=[
                QuestionPromptV2(
                    id=1, text=q.content,
                    binding=QuestionItemBinding(
                        kind="formal_outcome", goal_id=goal.id, task_id=task.id,
                        retest_id=ready_retest.id, question_id=q.id, question_revision=rev, hint_exposure="none",
                    ),
                ),
                QuestionPromptV2(
                    id=2, text="Revealed card",
                    binding=QuestionItemBinding(
                        kind="anki_card", card_id=card_revealed.id, answer_revealed=True,
                    ),
                ),
            ],
        )

    async with db_sessions() as db:
        res = await submit_question_set_answers(
            db, 1,
            SubmitQuestionSetRequest(
                conversation_id=conv.id, message_id=qset["message_id"],
                block_id=qset["block_id"], version=2,
                items=[
                    QuestionSetItemSubmission(question_id=1, attempt_id="att-ready-retest", answer_text="KeyError"),
                    QuestionSetItemSubmission(
                        question_id=2, attempt_id="att-revealed-card", answer_text="Answer",
                        self_rating=5, used_hint=False, answer_revealed_before_attempt=False,
                    ),
                ],
            ),
            now=now,
        )
        r_retest, r_rev = res["results"]
        assert r_retest["passed"] is True
        assert r_retest["l2_credited"] is True
        assert len(r_retest["credited_review_event_ids"]) == 1
        assert (await db.get(OutcomeRetest, ready_retest.id)).status == "passed"
        assert (await db.get(AnkiCard, card_signed.id)).repetitions == 1

        # Server-recorded answer_revealed=True cannot be downgraded by client; quality capped at <= 3 & assisted!
        assert r_rev["verification"] == "assisted"
        assert r_rev["effective_quality"] == 3
        assert r_rev["hint_exposure"] == "solution_revealed"


@pytest.mark.asyncio
async def test_review_triage_explicit_non_understanding_override_and_practice_answered_events(db_sessions):
    base_time = datetime(2026, 12, 12, 8, 0, tzinfo=timezone.utc)
    scope_key = "material:42"

    async with db_sessions.begin() as db:
        concept = Concept(user_id=1, name="反向传播", name_normalized="反向传播", review_status="confirmed")
        db.add(concept)
        await db.flush()

        # Explicit non-understanding WITHOUT explanation evidence -> must NOT trigger repair!
        await record_review_triage_signal(
            db, 1, concept_id=concept.id, scope_key=scope_key,
            attempt_id="exp-no-ev", observed_at=base_time,
            explicit_non_understanding=True, has_corroborating_explanation_evidence=False,
            turn_seq=1,
        )

    async with db_sessions() as db:
        r0 = await evaluate_concept_review_triage(
            db, 1, concept_id=concept.id, scope_key=scope_key, now=base_time + timedelta(minutes=2),
        )
        assert r0["triage"] == "normal"

        # Practice.answered event (coach_answer_feedback shape) with light hint + learner-covered conditions
        db.add(LearningEvent(
            user_id=1,
            event_type="practice.answered",
            source="coach_chat",
            timestamp=to_db_utc(base_time + timedelta(minutes=5)),
            event_data={
                "attempt_id": "pa-assisted-1",
                "concept_id": concept.id,
                "scope_key": scope_key,
                "observed_at": to_utc_iso(base_time + timedelta(minutes=5)),
                "hint_exposure": "light",
                "verdict": "correct",
                "durable_diagnostic_allowed": True,
                "outcome": "covered",
                "user_answer": "只有各层可微才能依次用链式法则计算梯度。",
                "facets": [{"facet": "conditions", "verdict": "covered", "attributed_to": "learner",
                            "evidence_quote": "只有各层可微才能依次用链式法则计算梯度"}],
                "turn_seq": 2,
            },
        ))
        await db.commit()

        r1 = await evaluate_concept_review_triage(
            db, 1, concept_id=concept.id, scope_key=scope_key, now=base_time + timedelta(minutes=6),
        )
        assert r1["triage"] == "keep_review_assisted"

        # Explicit non-understanding WITH corroborating explanation evidence -> repair!
        await record_review_triage_signal(
            db, 1, concept_id=concept.id, scope_key=scope_key,
            attempt_id="exp-with-ev", observed_at=base_time + timedelta(minutes=10),
            explicit_non_understanding=True, has_corroborating_explanation_evidence=True,
            mechanism_misconception_key="chain_rule_direction", turn_seq=3,
        )
        await db.commit()

        r2 = await evaluate_concept_review_triage(
            db, 1, concept_id=concept.id, scope_key=scope_key, now=base_time + timedelta(minutes=11),
        )
        assert r2["triage"] == "repair"

        # User explicit correction override clears repair immediately!
        await record_review_triage_signal(
            db, 1, concept_id=concept.id, scope_key=scope_key,
            attempt_id="override-1", observed_at=base_time + timedelta(minutes=15),
            user_corrected_override=True, turn_seq=4,
        )
        await db.commit()

        r3 = await evaluate_concept_review_triage(
            db, 1, concept_id=concept.id, scope_key=scope_key, now=base_time + timedelta(minutes=16),
        )
        assert r3["triage"] == "normal"

