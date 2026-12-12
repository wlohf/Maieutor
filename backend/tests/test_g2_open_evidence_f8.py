"""G2 D05-D07 & F8: Concept Alias/Anaphora Resolution and Open-Ended L1/L1.5 Teaching Loop.

Isolated SQLite databases, real persistence & services, 0 LLM calls, 0 network calls,
explicit UTC clocks via ``app.utils.utc``.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
import tempfile
import unittest
import uuid

from fastapi import HTTPException
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base, _configure_sqlite_connection
from app.models.chat import ChatConversation, ChatMessage, ChatTurn
from app.models.concept import Concept, ConceptAlias, ConceptLink
from app.models.goal import Goal
from app.models.learner_model import LearnerEvidence, UserConceptState
from app.models.learning_event import LearningEvent
from app.models.material import Chapter, Material
from app.models.outcome import OutcomeRetest
from app.models.progress import OutputEvaluation
from app.models.question import Question, ReviewSchedule
from app.models.user import User
from app.services.adaptive_teaching_service import teaching_move
from app.services.classroom_interleaving_service import evaluate_concept_review_triage
from app.services.coach_answer_feedback import (
    record_coach_practice_result,
    resolve_concept_for_open_turn,
    revoke_coach_practice_evidence,
)
from app.services.learning_event_service import CanonicalEventType, record_learning_event
from app.services.learning_session_context import build_learning_session_context
from app.services.projection_outbox_service import replay_projections
from app.utils.utc import UTC, to_db_utc, utc_now_db


class G2OpenEvidenceF8Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{Path(self.tmp.name) / 'g2_f8.db'}")
        event.listen(self.engine.sync_engine, "connect", _configure_sqlite_connection)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.base_now = datetime(2026, 12, 12, 10, 0, 0, tzinfo=UTC)

        async with self.sessions() as db:
            owner = User(username="g2-owner", email="g2-owner@test.invalid", hashed_password="hash")
            other = User(username="g2-other", email="g2-other@test.invalid", hashed_password="hash")
            db.add_all([owner, other])
            await db.flush()
            self.uid = owner.id
            self.other_uid = other.id

            # Textbook material + chapter + concept ("点积") with EN alias ("dot product")
            mat = Material(user_id=self.uid, title="Linear Algebra Textbook")
            db.add(mat)
            await db.flush()
            self.mat_id = mat.id

            chapter = Chapter(
                material_id=mat.id,
                title="Vectors & Dot Product",
                content="点积是对应分量相乘再求和，结果是一个标量；两个正交向量的点积为零。",
            )
            db.add(chapter)
            await db.flush()
            self.chapter_id = chapter.id

            concept = Concept(
                user_id=self.uid,
                name="点积",
                name_normalized="点积",
                review_status="confirmed",
            )
            db.add(concept)
            await db.flush()
            self.concept_id = concept.id

            db.add(
                ConceptAlias(
                    user_id=self.uid,
                    concept_id=concept.id,
                    alias="dot product",
                    alias_normalized="dot product",
                    source="manual",
                )
            )
            db.add(
                ConceptLink(
                    user_id=self.uid,
                    concept_id=concept.id,
                    target_type="chapter",
                    target_id=chapter.id,
                )
            )

            goal = Goal(
                user_id=self.uid,
                material_id=mat.id,
                title="Linear Algebra Mastery",
                status="active",
            )
            db.add(goal)
            await db.flush()
            self.goal_id = goal.id

            conv = ChatConversation(
                user_id=self.uid,
                material_id=mat.id,
                chapter_id=chapter.id,
                title="Dot Product Study",
            )
            db.add(conv)
            await db.flush()
            self.conv_id = conv.id
            await db.commit()

    async def asyncTearDown(self) -> None:
        await self.engine.dispose()
        self.tmp.cleanup()

    async def _add_practice_turn(
        self,
        db,
        *,
        conv_id: int,
        user_id: int | None = None,
        prompt: str = "练习：请解释点积的计算方法和几何边界。",
        answer: str = "点积返回的是一个向量。",
    ) -> str:
        uid = self.uid if user_id is None else user_id
        turn_id = str(uuid.uuid4())
        prior = ChatMessage(
            conversation_id=conv_id,
            role="assistant",
            content=prompt,
            status="completed",
        )
        db.add(prior)
        await db.flush()
        current = ChatMessage(
            conversation_id=conv_id,
            role="user",
            turn_id=turn_id,
            content=answer,
            status="completed",
        )
        db.add(current)
        db.add(
            ChatTurn(
                id=turn_id,
                user_id=uid,
                conversation_id=conv_id,
                request_hash=f"hash-{turn_id}",
                status="completed",
                updated_at=utc_now_db(),
            )
        )
        await db.flush()
        return turn_id

    async def _assert_no_l2_or_fsrs_writes(self, db) -> None:
        self.assertEqual(await db.scalar(select(func.count()).select_from(LearnerEvidence)), 0)
        self.assertEqual(await db.scalar(select(func.count()).select_from(OutputEvaluation)), 0)
        self.assertEqual(await db.scalar(select(func.count()).select_from(OutcomeRetest)), 0)
        self.assertEqual(await db.scalar(select(func.count()).select_from(ReviewSchedule)), 0)
        self.assertEqual(await db.scalar(select(func.count()).select_from(Question)), 0)
        self.assertIsNone(await db.get(UserConceptState, (self.uid, self.concept_id)))

    # ------------------------------------------------------------------
    # F8 + D06 + D07: With Goal, 0 Question Bank, 0 Verified Attempts
    # ------------------------------------------------------------------
    async def test_f8_textbook_learner_with_goal_no_question_bank_and_zero_verified_attempts(self) -> None:
        t0 = self.base_now
        async with self.sessions() as db:
            # Round 0: no evidence -> worked_example & verified_attempts == 0
            ctx0 = await build_learning_session_context(
                db, self.uid, goal_id=self.goal_id, topic="解释点积", now=t0,
            )
            self.assertEqual(ctx0["teaching_move"]["move"], "worked_example")
            self.assertEqual(ctx0["evidence_summary"]["verified_attempts"], 0)

            # Round 1: 1 contradiction -> contrastive_examples
            turn1 = await self._add_practice_turn(
                db, conv_id=self.conv_id, answer="点积就是把两个向量拼成一个新向量。",
            )
            res1 = await record_coach_practice_result(
                db,
                self.uid,
                self.conv_id,
                turn1,
                {
                    "question": "请解释点积的计算方法和几何边界。",
                    "user_answer": "点积就是把两个向量拼成一个新向量。",
                    "verdict": "wrong",
                    "concept": "点积",
                    "chapter_id": self.chapter_id,
                    "reference_answer": "对应分量相乘再求和得到标量；正交向量点积为零。",
                    "reference_quote": "点积是对应分量相乘再求和，结果是一个标量；两个正交向量的点积为零。",
                    "confidence": "high",
                    "hint_exposure": "none",
                    "misconception_key": "dot_product_returns_vector",
                    "attempt_id": "f8-att-1",
                    "turn_seq": 1,
                    "observed_at": t0 + timedelta(minutes=1),
                    "evaluated_at": t0 + timedelta(minutes=1, seconds=5),
                    "rubric_points": [
                        {"point_id": "scalar_sum", "label": "分量相乘再求和，结果是一个标量", "status": "contradicted"},
                        {"point_id": "orthogonal_zero", "label": "正交向量的点积为零", "status": "omitted"},
                    ],
                },
            )
            self.assertTrue(res1["recorded"])
            self.assertEqual(res1["outcome"], "contradicted")
            self.assertEqual(res1["concept_id"], self.concept_id)
            self.assertEqual(res1["evidence_tier"], "teaching_l1")

            ctx1 = await build_learning_session_context(
                db, self.uid, goal_id=self.goal_id, topic="解释点积", now=t0 + timedelta(minutes=2),
            )
            self.assertEqual(ctx1["teaching_move"]["move"], "contrastive_examples")
            self.assertEqual(ctx1["teaching_move"]["evidence_tier"], "L1")
            self.assertEqual(ctx1["teaching_move"]["consecutive_contradictions"], 1)
            self.assertEqual(ctx1["evidence_summary"]["verified_attempts"], 0)
            await self._assert_no_l2_or_fsrs_writes(db)

            # Round 2: 2nd same-concept contradiction using EN alias "dot product" -> prerequisite_probe
            turn2 = await self._add_practice_turn(
                db, conv_id=self.conv_id, answer="dot product 还是得到一个向量。",
            )
            res2 = await record_coach_practice_result(
                db,
                self.uid,
                self.conv_id,
                turn2,
                {
                    "question": "请解释点积的计算方法和几何边界。",
                    "user_answer": "dot product 还是得到一个向量。",
                    "verdict": "wrong",
                    "concept": "dot product",
                    "chapter_id": self.chapter_id,
                    "reference_answer": "对应分量相乘再求和得到标量；正交向量点积为零。",
                    "reference_quote": "点积是对应分量相乘再求和，结果是一个标量；两个正交向量的点积为零。",
                    "confidence": "high",
                    "hint_exposure": "light",
                    "misconception_key": "dot_product_returns_vector",
                    "attempt_id": "f8-att-2",
                    "turn_seq": 2,
                    "observed_at": t0 + timedelta(minutes=4),
                    "evaluated_at": t0 + timedelta(minutes=4, seconds=5),
                    "rubric_points": [
                        {"point_id": "scalar_sum", "label": "分量相乘再求和，结果是一个标量", "status": "contradicted"},
                        {"point_id": "orthogonal_zero", "label": "正交向量的点积为零", "status": "omitted"},
                    ],
                },
            )
            self.assertEqual(res2["concept_id"], self.concept_id)

            move2_en = await teaching_move(
                db,
                self.uid,
                goal_id=self.goal_id,
                task_id=None,
                topic="explain dot product",
                adjustment=None,
                now=t0 + timedelta(minutes=5),
            )
            self.assertEqual(move2_en["move"], "prerequisite_probe")
            self.assertEqual(move2_en["consecutive_contradictions"], 2)
            self.assertEqual(move2_en["concept_id"], self.concept_id)

            move2_anaphora = await teaching_move(
                db,
                self.uid,
                goal_id=self.goal_id,
                task_id=None,
                topic="接着讲这个",
                adjustment=None,
                now=t0 + timedelta(minutes=5),
                prior_turn_concept_id=self.concept_id,
            )
            self.assertEqual(move2_anaphora["move"], "prerequisite_probe")
            self.assertEqual(move2_anaphora["concept_id"], self.concept_id)

            # Round 3: core covered with omitted boundary + model-attributed facet ignored -> fade_support
            turn3 = await self._add_practice_turn(
                db, conv_id=self.conv_id, answer="先把两个向量相同位置的数相乘，再把乘积加起来就得到一个标量。",
            )
            res3 = await record_coach_practice_result(
                db,
                self.uid,
                self.conv_id,
                turn3,
                {
                    "question": "请解释点积的计算方法和几何边界。",
                    "user_answer": "先把两个向量相同位置的数相乘，再把乘积加起来就得到一个标量。",
                    "verdict": "partial",
                    "concept": "点积",
                    "chapter_id": self.chapter_id,
                    "reference_answer": "对应分量相乘再求和得到标量；正交向量点积为零。",
                    "reference_quote": "点积是对应分量相乘再求和，结果是一个标量；两个正交向量的点积为零。",
                    "confidence": "high",
                    "hint_exposure": "none",
                    "attempt_id": "f8-att-3",
                    "turn_seq": 3,
                    "observed_at": t0 + timedelta(minutes=7),
                    "evaluated_at": t0 + timedelta(minutes=7, seconds=5),
                    "rubric_points": [
                        {"point_id": "scalar_sum", "label": "分量相乘再求和，结果是一个标量", "status": "covered"},
                        {"point_id": "orthogonal_zero", "label": "正交向量的点积为零", "status": "omitted"},
                    ],
                    "facets": [
                        {"facet": "mechanism", "verdict": "covered", "attributed_to": "learner",
                         "evidence_quote": "再把乘积加起来就得到一个标量"},
                        {"facet": "conditions", "verdict": "covered", "attributed_to": "model"},
                    ],
                },
            )
            self.assertEqual(res3["covered_points"], ["scalar_sum"])
            self.assertEqual(res3["omitted_points"], ["orthogonal_zero"])
            self.assertEqual(res3["ignored_model_facets"], 1)
            self.assertEqual(len(res3["facets"]), 1)
            self.assertEqual(res3["facets"][0]["facet"], "mechanism")

            ctx3 = await build_learning_session_context(
                db, self.uid, goal_id=self.goal_id, topic="解释点积", now=t0 + timedelta(minutes=8),
            )
            self.assertEqual(ctx3["teaching_move"]["move"], "fade_support")
            self.assertEqual(ctx3["teaching_move"]["consecutive_contradictions"], 0)
            self.assertTrue(ctx3["teaching_move"]["shift_to_uncovered_boundary"])
            self.assertIn("orthogonal_zero", ctx3["teaching_move"]["target_uncovered_points"])
            self.assertIn("conditions", ctx3["teaching_move"]["target_uncovered_facets"])
            self.assertNotIn("mechanism", ctx3["teaching_move"]["target_uncovered_facets"])
            self.assertFalse(ctx3["teaching_move"]["can_claim_independent"])
            self.assertEqual(ctx3["evidence_summary"]["verified_attempts"], 0)

            # Cross-day (next day): still remembers uncovered boundary within 14 days
            move_next_day = await teaching_move(
                db,
                self.uid,
                goal_id=self.goal_id,
                task_id=None,
                topic="解释点积",
                adjustment=None,
                now=t0 + timedelta(days=1),
            )
            self.assertEqual(move_next_day["move"], "fade_support")
            self.assertIn("orthogonal_zero", move_next_day["target_uncovered_points"])

            # After 14-day window expires -> falls back cleanly to worked_example
            move_expired = await teaching_move(
                db,
                self.uid,
                goal_id=self.goal_id,
                task_id=None,
                topic="解释点积",
                adjustment=None,
                now=t0 + timedelta(days=15),
            )
            self.assertEqual(move_expired["move"], "worked_example")

            # Replaying projections must NEVER promote L1 feedback to L2 LearnerEvidence
            await replay_projections(db, self.uid, concept_id=self.concept_id)
            await self._assert_no_l2_or_fsrs_writes(db)

    # ------------------------------------------------------------------
    # F8 + D05: Goal-less Textbook Learner & Cross-Goal Isolation
    # ------------------------------------------------------------------
    async def test_f8_goalless_textbook_learner_isolated_from_goals(self) -> None:
        t0 = self.base_now
        async with self.sessions() as db:
            # Separate textbook NOT bound to any Goal
            free_mat = Material(user_id=self.uid, title="Free Reading Book")
            db.add(free_mat)
            await db.flush()
            free_ch = Chapter(
                material_id=free_mat.id,
                title="Attention Chapter",
                content="注意力分数通过查询与键的点积缩放后经 softmax 归一化得到权重。",
            )
            db.add(free_ch)
            await db.flush()
            attn = Concept(
                user_id=self.uid,
                name="注意力机制",
                name_normalized="注意力机制",
                review_status="confirmed",
            )
            db.add(attn)
            await db.flush()
            db.add(ConceptLink(user_id=self.uid, concept_id=attn.id, target_type="chapter", target_id=free_ch.id))
            free_conv = ChatConversation(
                user_id=self.uid, material_id=free_mat.id, chapter_id=free_ch.id, title="Free Book Chat",
            )
            db.add(free_conv)
            await db.flush()

            # Also record a goal-scoped failure under self.goal_id to verify zero bleed into goal-less learner.
            g_turn = await self._add_practice_turn(db, conv_id=self.conv_id, answer="点积结果是向量。")
            await record_coach_practice_result(
                db,
                self.uid,
                self.conv_id,
                g_turn,
                {
                    "question": "请解释点积的计算方法和几何边界。",
                    "user_answer": "点积结果是向量。",
                    "verdict": "wrong",
                    "concept": "点积",
                    "chapter_id": self.chapter_id,
                    "goal_id": self.goal_id,
                    "reference_answer": "标量",
                    "reference_quote": "结果是一个标量",
                    "confidence": "high",
                    "attempt_id": "goal-only-fail",
                    "turn_seq": 1,
                    "observed_at": t0,
                },
            )

            # Goal-less query for "点积" MUST NOT borrow goal-scoped failure from self.goal_id!
            goalless_dot = await teaching_move(
                db,
                self.uid,
                goal_id=None,
                task_id=None,
                topic="解释点积",
                adjustment=None,
                now=t0 + timedelta(minutes=1),
                material_id=free_mat.id,
                chapter_id=free_ch.id,
                conversation_id=free_conv.id,
            )
            self.assertEqual(goalless_dot["move"], "worked_example")

            # Goal-less learner progresses 0 -> 1 -> 2 -> covered on their own textbook!
            move_init = await teaching_move(
                db,
                self.uid,
                goal_id=None,
                task_id=None,
                topic="解释注意力机制",
                adjustment=None,
                now=t0 + timedelta(minutes=1),
                material_id=free_mat.id,
                chapter_id=free_ch.id,
                conversation_id=free_conv.id,
            )
            self.assertEqual(move_init["move"], "worked_example")

            for idx in (1, 2):
                fturn = await self._add_practice_turn(
                    db,
                    conv_id=free_conv.id,
                    prompt="练习：请解释注意力机制如何计算权重。",
                    answer=f"直接把词向量相加不需要点积（尝试{idx}）。",
                )
                await record_coach_practice_result(
                    db,
                    self.uid,
                    free_conv.id,
                    fturn,
                    {
                        "question": "请解释注意力机制如何计算权重。",
                        "user_answer": f"直接把词向量相加不需要点积（尝试{idx}）。",
                        "verdict": "wrong",
                        "concept": "注意力机制",
                        "chapter_id": free_ch.id,
                        "reference_answer": "查询与键的点积缩放后经 softmax 归一化",
                        "reference_quote": "查询与键的点积缩放后经 softmax 归一化",
                        "confidence": "high",
                        "attempt_id": f"free-att-{idx}",
                        "turn_seq": idx,
                        "observed_at": t0 + timedelta(minutes=idx + 1),
                    },
                )

            # Next day in a NEW conversation on the same goal-less material -> prerequisite_probe
            free_conv_day2 = ChatConversation(
                user_id=self.uid, material_id=free_mat.id, chapter_id=free_ch.id, title="Day 2 Free Book",
            )
            db.add(free_conv_day2)
            await db.flush()
            move_day2 = await teaching_move(
                db,
                self.uid,
                goal_id=None,
                task_id=None,
                topic="解释注意力机制",
                adjustment=None,
                now=t0 + timedelta(days=1),
                conversation_id=free_conv_day2.id,
            )
            self.assertEqual(move_day2["move"], "prerequisite_probe")
            self.assertEqual(move_day2["concept_id"], attn.id)

            # Meanwhile an unrelated Goal B (empty folder) MUST NOT see either Goal A or free book evidence!
            goal_b = Goal(user_id=self.uid, folder_path="French/", title="Learn French", status="active")
            db.add(goal_b)
            await db.flush()
            move_goal_b = await teaching_move(
                db,
                self.uid,
                goal_id=goal_b.id,
                task_id=None,
                topic="解释点积",
                adjustment=None,
                now=t0 + timedelta(days=1),
            )
            self.assertEqual(move_goal_b["move"], "worked_example")
            self.assertNotIn("evidence_tier", move_goal_b)

    # ------------------------------------------------------------------
    # D05: Aliases, Anaphora, Non-Merging Similar Concepts, Alias Correction
    # ------------------------------------------------------------------
    async def test_d05_alias_anaphora_non_merging_and_alias_correction(self) -> None:
        async with self.sessions() as db:
            # Add two similar-but-distinct concepts: "向量检索" and a pending concept + foreign alias
            vec = Concept(
                user_id=self.uid,
                name="向量检索",
                name_normalized="向量检索",
                review_status="confirmed",
            )
            pending_c = Concept(
                user_id=self.uid,
                name="草稿概念",
                name_normalized="草稿概念",
                review_status="pending",
            )
            other_c = Concept(
                user_id=self.other_uid,
                name="语义检索",
                name_normalized="语义检索",
                review_status="confirmed",
            )
            db.add_all([vec, pending_c, other_c])
            await db.flush()
            db.add(ConceptLink(user_id=self.uid, concept_id=vec.id, target_type="chapter", target_id=self.chapter_id))

            # (1) Explicit bound canonical ID takes highest precedence
            r_explicit = await resolve_concept_for_open_turn(
                db,
                self.uid,
                text="讲讲别的内容",
                goal_id=self.goal_id,
                explicit_concept_id=self.concept_id,
            )
            self.assertEqual(r_explicit.concept_id, self.concept_id)
            self.assertEqual(r_explicit.resolution_source, "explicit_id")

            # (2) Confirmed CN canonical and EN alias both resolve to same concept
            r_cn = await resolve_concept_for_open_turn(db, self.uid, text="解释点积", goal_id=self.goal_id)
            r_en = await resolve_concept_for_open_turn(db, self.uid, text="Explain Dot Product", goal_id=self.goal_id)
            self.assertEqual(r_cn.concept_id, self.concept_id)
            self.assertEqual(r_en.concept_id, self.concept_id)
            self.assertEqual(r_en.resolution_source, "alias_exact")

            # (3) Anaphora ("接着讲这个" / "刚才那个运算" / "that one" / "it") uses unique prior_turn_concept_id
            for phrase in ("接着讲这个", "刚才那个运算再举个例子", "explain that one again", "tell me more about it"):
                r_ana = await resolve_concept_for_open_turn(
                    db,
                    self.uid,
                    text=phrase,
                    goal_id=self.goal_id,
                    prior_turn_concept_id=self.concept_id,
                )
                self.assertEqual(r_ana.concept_id, self.concept_id, msg=f"Failed for phrase: {phrase}")
                self.assertEqual(r_ana.resolution_source, "anaphora_prior_turn")

            # Word-boundary guard: "iteration" must NOT falsely match English "it"
            r_word = await resolve_concept_for_open_turn(
                db,
                self.uid,
                text="explain iteration",
                goal_id=self.goal_id,
                prior_turn_concept_id=self.concept_id,
            )
            self.assertIsNone(r_word.concept_id)
            self.assertEqual(r_word.resolution_source, "unresolved")

            # (4) Similar distinct concept "语义检索" MUST NOT auto-merge into "向量检索" (or leak other user's concept!)
            r_similar = await resolve_concept_for_open_turn(
                db,
                self.uid,
                text="解释语义检索",
                goal_id=self.goal_id,
                prior_turn_concept_id=vec.id,
            )
            self.assertIsNone(r_similar.concept_id)
            self.assertEqual(r_similar.resolution_source, "unresolved")

            # Demonstrative + conflicting specific noun ("这个语义检索") or comparison ("这个和语义检索有什么区别")
            for conflict_phrase in ("讲讲这个语义检索", "这个和语义检索有什么区别"):
                r_conflict = await resolve_concept_for_open_turn(
                    db,
                    self.uid,
                    text=conflict_phrase,
                    goal_id=self.goal_id,
                    prior_turn_concept_id=vec.id,
                )
                self.assertIsNone(r_conflict.concept_id)
                self.assertTrue(r_conflict.ambiguous)
                self.assertEqual(r_conflict.resolution_source, "ambiguous_local_only")

            # Pending concept never resolves
            r_pending = await resolve_concept_for_open_turn(db, self.uid, text="草稿概念")
            self.assertIsNone(r_pending.concept_id)

            # Ambiguous utterance mentioning BOTH distinct confirmed concepts stays local!
            sem = Concept(user_id=self.uid, name="语义检索", name_normalized="语义检索", review_status="confirmed")
            db.add(sem)
            await db.flush()
            db.add(ConceptLink(user_id=self.uid, concept_id=sem.id, target_type="chapter", target_id=self.chapter_id))

            r_ambig = await resolve_concept_for_open_turn(
                db, self.uid, text="比较语义检索和向量检索", goal_id=self.goal_id,
            )
            self.assertIsNone(r_ambig.concept_id)
            self.assertTrue(r_ambig.ambiguous)
            self.assertEqual(r_ambig.resolution_source, "ambiguous_local_only")
            self.assertEqual(set(r_ambig.candidate_concept_ids), {vec.id, sem.id})

            ambig_move = await teaching_move(
                db,
                self.uid,
                goal_id=self.goal_id,
                task_id=None,
                topic="比较语义检索和向量检索",
                adjustment=None,
                now=self.base_now,
            )
            self.assertEqual(ambig_move["move"], "worked_example")
            self.assertTrue(ambig_move.get("concept_ambiguous"))

            # Alias correction (D05): reassigning alias "内积" immediately recomputes resolution cleanly!
            hilbert = Concept(
                user_id=self.uid, name="希尔伯特内积", name_normalized="希尔伯特内积", review_status="confirmed",
            )
            db.add(hilbert)
            await db.flush()
            db.add(ConceptLink(user_id=self.uid, concept_id=hilbert.id, target_type="chapter", target_id=self.chapter_id))
            alias_row = ConceptAlias(
                user_id=self.uid, concept_id=self.concept_id, alias="内积", alias_normalized="内积", source="manual",
            )
            db.add(alias_row)
            await db.flush()

            # Before correction: "内积" resolves to 点积
            before_fix = await resolve_concept_for_open_turn(db, self.uid, text="解释内积", goal_id=self.goal_id)
            self.assertEqual(before_fix.concept_id, self.concept_id)
            # Reassign alias to 希尔伯特内积
            alias_row.concept_id = hilbert.id
            await db.flush()
            after_fix = await resolve_concept_for_open_turn(db, self.uid, text="解释内积", goal_id=self.goal_id)
            self.assertEqual(after_fix.concept_id, hilbert.id)

    # ------------------------------------------------------------------
    # D06: Exploratory Open Mode, Quote/Keyword Downgrade, Omitted != Wrong, Ungrounded
    # ------------------------------------------------------------------
    async def test_d19_real_explanations_trigger_repair_then_clarification_and_revocations_recompute(self):
        scope = f"goal:{self.goal_id}"
        async with self.sessions() as db:
            async def assess(index, answer, *, correct=False, attribution="learner", quote=None,
                             facet="mechanism", hint="none", key="concat_instead_of_sum"):
                turn = await self._add_practice_turn(db, conv_id=self.conv_id, answer=answer)
                observation = {"facet": facet, "verdict": "covered" if correct else "contradicted",
                               "evidence_quote": answer if quote is None else quote}
                if attribution:
                    observation["attributed_to"] = attribution
                return await record_coach_practice_result(db, self.uid, self.conv_id, turn, {
                    "question": "请解释点积的计算方法和几何边界。", "user_answer": answer,
                    "concept_id": self.concept_id, "chapter_id": self.chapter_id, "goal_id": self.goal_id,
                    "reference_quote": "点积是对应分量相乘再求和，结果是一个标量",
                    "reference_answer": "对应分量相乘再求和", "confidence": "high",
                    "attempt_id": f"d19-{index}", "observed_at": self.base_now + timedelta(minutes=index),
                    "hint_exposure": hint, "verdict": "correct" if correct else "wrong",
                    "misconception_key": None if correct else key, "facets": [observation],
                })

            async def triage(*, at=None, target=scope, owner=self.uid):
                return await evaluate_concept_review_triage(
                    db, owner, concept_id=self.concept_id, scope_key=target,
                    now=at or self.base_now + timedelta(minutes=30), tz_name="Asia/Shanghai",
                )

            await assess(1, "把两个向量拼在一起，结果应该是更长的向量。")
            self.assertEqual((await triage())["triage"], "normal")
            for i, options in enumerate([{"attribution": None}, {"attribution": "model"}, {"quote": ""},
                                         {"quote": "它们应该首尾拼接"}, {"facet": "conditions"},
                                         {"hint": "unknown"}, {"key": "different_error"}], 2):
                await assess(i, f"我把两个向量接起来得到一个向量，第{i}次尝试。", **options)
                self.assertEqual((await triage())["triage"], "normal", options)

            second = await assess(10, "分量应该按原顺序首尾相接，所以结果还是向量。")
            repair = await triage()
            self.assertEqual(repair["triage"], "repair")
            self.assertEqual(repair["basis_attempt_ids"], ["d19-1", "d19-10"])
            self.assertTrue(repair["temporarily_pause_repetitive_flashcards"])
            self.assertEqual((await triage(target=f"material:{self.mat_id}"))["triage"], "normal")
            self.assertEqual((await triage(owner=self.other_uid))["triage"], "normal")
            self.assertTrue((await triage(at=self.base_now + timedelta(hours=7)))["expired_to_normal"])
            for i, options in enumerate([{"quote": ""}, {"attribution": None}, {"facet": "conditions"}], 11):
                await assess(i, "两个向量正交时才得到零。", correct=True, **options)
                self.assertEqual((await triage())["triage"], "repair")

            fixed = await assess(15, "不是把分量拼起来，而是把各对分量的乘积相加，所以得到一个数。", correct=True)
            self.assertEqual((await triage())["reason"], "repaired_explained_key_difference")
            await revoke_coach_practice_evidence(db, self.uid, event_id=fixed["event_id"])
            self.assertEqual((await triage())["triage"], "repair")
            await revoke_coach_practice_evidence(db, self.uid, event_id=second["event_id"])
            self.assertEqual((await triage())["triage"], "normal")
            await self._assert_no_l2_or_fsrs_writes(db)

    async def test_chapter_correction_must_refer_to_a_recent_grounded_exercise(self):
        from app.services.coach_answer_feedback import chapter_practice_scope

        async with self.sessions() as db:
            original = '请解释点积的计算方法和几何边界。'
            first = '点积是把两个向量拼起来，所以结果是更长的向量。'
            params = dict(question=original, concept_id=self.concept_id, chapter_id=self.chapter_id,
                          reference_quote='点积是对应分量相乘再求和，结果是一个标量',
                          reference_answer='对应分量相乘再求和', confidence='high')
            first_id = await self._add_practice_turn(db, conv_id=self.conv_id, answer=first)
            initial = await record_coach_practice_result(db, self.uid, self.conv_id, first_id,
                dict(**params, user_answer=first, verdict='wrong'))
            self.assertTrue(initial['durable_diagnostic_allowed'])
            correction = '我改一下：不是拼接，是把对应坐标的乘积加起来，结果是一个数。'
            scope = await chapter_practice_scope(db, self.uid, self.chapter_id,
                                                conversation_id=self.conv_id, message=correction)
            self.assertIn(original, scope)
            followup = await teaching_move(db, self.uid, goal_id=None, task_id=None, adjustment=None,
                topic='我还是觉得结果是一个向量。', conversation_id=self.conv_id, now=utc_now_db())
            self.assertEqual(followup['move'], 'contrastive_examples')
            self.assertEqual(followup['basis_event_id'], initial['event_id'])
            switch = await teaching_move(db, self.uid, goal_id=None, task_id=None, adjustment=None,
                topic='我改一下，换个话题，先讲法语。', conversation_id=self.conv_id, now=utc_now_db())
            self.assertNotIn('basis_event_id', switch)
            turn = await self._add_practice_turn(db, conv_id=self.conv_id, prompt='刚才讲完了。', answer=correction)
            updated = dict(**params, user_answer=correction, verdict='correct', hint_exposure='none')
            for mismatch in ({'concept_id': None}, {'question': '这是不存在的原题。'}, {'goal_id': self.goal_id}):
                ignored = await record_coach_practice_result(db, self.uid, self.conv_id, turn, {**updated, **mismatch})
                self.assertFalse(ignored['recorded'])
            result = await record_coach_practice_result(db, self.uid, self.conv_id, turn, updated)
            self.assertTrue(result['durable_diagnostic_allowed'])
            self.assertEqual(result['hint_exposure'], 'unknown')
            self.assertNotEqual(initial['event_id'], result['event_id'])
            await revoke_coach_practice_evidence(db, self.uid, event_id=result['event_id'])
            scope = await chapter_practice_scope(db, self.uid, self.chapter_id,
                                                conversation_id=self.conv_id, message=correction)
            self.assertNotIn(original, scope)
            await self._assert_no_l2_or_fsrs_writes(db)

    async def test_d19_triage_filters_before_loading_history_and_requires_answer_quotes(self):
        scope = f"material:{self.mat_id}"
        async with self.sessions() as db:
            for i in range(180):
                db.add(LearningEvent(
                    user_id=self.uid, event_type="practice.answered", source="coach_chat",
                    timestamp=to_db_utc(self.base_now - timedelta(days=60 if i < 120 else 0)),
                    event_data={"scope_key": scope if i < 150 else "goal:111",
                                "concept_id": self.concept_id if i < 120 or i >= 150 else 999,
                                "hint_exposure": "none", "misconception_key": "fake"},
                ))
            for i, facet in enumerate([{}, {"attributed_to": "model"}, {"attributed_to": "learner", "evidence_quote": ""}]):
                db.add(LearningEvent(
                    user_id=self.uid, event_type="practice.answered", source="coach_chat",
                    timestamp=to_db_utc(self.base_now), event_data={
                        "attempt_id": f"empty-{i}", "scope_key": scope, "concept_id": self.concept_id,
                        "user_answer": "", "hint_exposure": "none", "durable_diagnostic_allowed": True,
                        "outcome": "contradicted", "misconception_key": "concat", "explicit_non_understanding": True,
                        "has_corroborating_explanation_evidence": True, "rubric_points": [{}],
                        "facets": [{"facet": "mechanism", "verdict": "contradicted", **facet}],
                    },
                ))
            await db.flush()
            loaded = []
            event.listen(db.sync_session, "loaded_as_persistent", lambda _, row: loaded.append(row))
            result = await evaluate_concept_review_triage(db, self.uid, concept_id=self.concept_id,
                                                          scope_key=scope, now=self.base_now)
            self.assertLessEqual(len(loaded), 3)
            self.assertEqual(result["triage"], "normal")

    async def test_d06_only_learner_reason_in_this_answer_can_support_a_facet(self) -> None:
        answer = "对应位置的数先相乘，把这些积加起来就只剩一个数。"
        reason = "把这些积加起来就只剩一个数"
        async with self.sessions() as db:
            turn = await self._add_practice_turn(db, conv_id=self.conv_id, answer=answer + "第二题：两向量垂直时结果为零。")
            result = await record_coach_practice_result(db, self.uid, self.conv_id, turn, {
                "question": "请解释点积的计算方法和几何边界。", "user_answer": answer,
                "verdict": "correct", "concept_id": self.concept_id, "chapter_id": self.chapter_id,
                "reference_quote": "点积是对应分量相乘再求和，结果是一个标量",
                "rubric_points": [
                    {"point_id": "sum", "label": "对应分量相乘再求和", "status": "covered"},
                    {"point_id": "invented", "label": "正交向量的点积为零", "status": "contradicted"},
                ],
                "facets": [
                    {"facet": "mechanism", "verdict": "covered", "attributed_to": "learner", "evidence_quote": reason},
                    {"facet": "counterexample", "verdict": "covered", "evidence_quote": reason},
                    {"facet": "conditions", "verdict": "covered", "attributed_to": "learner",
                     "evidence_quote": "两向量垂直时结果为零"},
                    {"facet": "tradeoff", "verdict": "covered", "attributed_to": "learner",
                     "evidence_quote": "权衡速度和精度"},
                    {"facet": "tradeoff", "verdict": "covered", "attributed_to": "learner"},
                ],
            })
            self.assertTrue(result["durable_diagnostic_allowed"])
            self.assertEqual(result["covered_points"], ["sum"])
            self.assertEqual(result["contradicted_points"], [])
            self.assertEqual(result["rubric_points"][0]["source_ref"], f"chapter:{self.chapter_id}")
            self.assertEqual(result["rubric_points"][1]["status"], "unknown")
            event = await db.get(LearningEvent, result["event_id"])
            self.assertEqual([(f["facet"], f["evidence_quote"]) for f in event.event_data["facets"]],
                             [("mechanism", reason)])
            await self._assert_no_l2_or_fsrs_writes(db)

    async def test_d06_choice_and_unverified_points_stay_local_even_with_confident_flags(self) -> None:
        explanation = "我先将同一位置的两个数相乘，再累加所有乘积。"
        quote = "点积是对应分量相乘再求和，结果是一个标量"
        point = {"point_id": "sum", "label": "对应分量相乘再求和", "status": "covered",
                 "source_ref": f"chapter:{self.chapter_id}", "has_source_grounding": True}
        async with self.sessions() as db:
            for answer, reference, rubric in [
                ("B", quote, [point]), ("我选择 B 选项。", quote, [point]),
                ("我猜应该选Ｂ吧。", quote, [point]), ("原文写着‘对应分量相乘再求和’。", quote, [point]),
                ("The correct answer is B.", quote, [point]), ("B、D", quote, None),
                ("标量", quote, [point]), ("点积是对应分量相乘再求和", quote, [point]),
                (explanation, None, [point]), (explanation, "未出现的原文", [point]),
                (explanation, quote, [{**point, "source_ref": "missing:123"}]),
                (explanation, quote, [{**point, "source_ref": f"chapter:{self.chapter_id + 1}"}]),
                (explanation, quote, [{**point, "label": "点积就是向量的长度"}]),
                (explanation, quote, [{**point, "has_source_grounding": False}]),
            ]:
                with self.subTest(answer=answer, reference=reference, rubric=rubric):
                    turn = await self._add_practice_turn(db, conv_id=self.conv_id, answer=answer)
                    result = await record_coach_practice_result(db, self.uid, self.conv_id, turn, {
                        "question": "请解释点积的计算方法和几何边界。", "user_answer": answer,
                        "verdict": "correct", "concept_id": self.concept_id, "chapter_id": self.chapter_id,
                        "mode": "verifiable_textbook", "reference_quote": reference, "confidence": "high",
                        "reference_answer": "对应分量相乘再求和", "rubric_points": rubric,
                        "facets": [{"facet": "mechanism", "verdict": "covered", "attributed_to": "learner",
                                    "evidence_quote": answer}],
                    })
                    self.assertTrue(result["recorded"])
                    self.assertFalse(result["durable_diagnostic_allowed"])
                    self.assertIsNone(result["concept_id"])
                    self.assertNotIn(result["outcome"], ("covered", "contradicted"))
                    self.assertEqual(result["covered_points"], [])
                    self.assertEqual(result["facets"], [])
            await self._assert_no_l2_or_fsrs_writes(db)

    async def test_d06_cannot_borrow_another_owned_chapters_quote(self) -> None:
        async with self.sessions() as db:
            other = Chapter(material_id=self.mat_id, title="另章", content="投影的长度等于点积除以方向向量长度。")
            db.add(other)
            await db.flush()
            db.add(ConceptLink(user_id=self.uid, concept_id=self.concept_id,
                               target_type="chapter", target_id=other.id))
            turn = await self._add_practice_turn(db, conv_id=self.conv_id)
            result = await record_coach_practice_result(db, self.uid, self.conv_id, turn, {
                "question": "请解释点积的计算方法和几何边界。", "user_answer": "点积返回的是一个向量。",
                "verdict": "wrong", "concept_id": self.concept_id, "chapter_id": other.id,
                "mode": "verifiable_textbook", "reference_quote": other.content,
                "rubric_points": [{"point_id": "projection", "label": "点积除以方向向量长度",
                                   "source_ref": f"chapter:{other.id}", "status": "contradicted"}],
            })
            self.assertEqual(result["outcome"], "unknown")
            self.assertFalse(result["durable_diagnostic_allowed"])
            self.assertIsNone(result["rubric_points"][0]["source_ref"])

    async def test_d06_exploratory_quote_keyword_omitted_and_ungrounded_guards(self) -> None:
        t0 = self.base_now
        async with self.sessions() as db:
            # 1. Exploratory architecture discussion with reasonable disagreement (even with .pdf extension!)
            t_exp = await self._add_practice_turn(
                db,
                conv_id=self.conv_id,
                prompt="练习：请说说你对缓存一致性方案的取舍观点。",
                answer="我更倾向于先更新数据库再删缓存并加延迟双删。",
            )
            r_exp = await record_coach_practice_result(
                db,
                self.uid,
                self.conv_id,
                t_exp,
                {
                    "question": "请说说你对缓存一致性方案的取舍观点。",
                    "user_answer": "我更倾向于先更新数据库再删缓存并加延迟双删。",
                    "verdict": "wrong",  # Even if caller passes wrong, exploratory mode must NOT grade disagreement wrong!
                    "concept": "点积",
                    "chapter_id": self.chapter_id,
                    "reference_answer": "另一种方案是订阅 binlog 异步失效。",
                    "reference_quote": "点积是对应分量相乘再求和",
                    "confidence": "high",
                    "task_intent": "architecture_discussion",
                    "file_extension": ".pdf",
                    "reasonable_disagreement": True,
                    "attempt_id": "d06-exploratory-1",
                    "turn_seq": 1,
                    "observed_at": t0,
                },
            )
            self.assertEqual(r_exp["mode"], "exploratory_open")
            self.assertEqual(r_exp["outcome"], "unknown")
            self.assertFalse(r_exp["durable_diagnostic_allowed"])

            # 2. Ungrounded / fabricated quote -> unknown & no durable diagnosis
            t_ungr = await self._add_practice_turn(
                db, conv_id=self.conv_id, answer="点积是向量叉乘。",
            )
            r_ungr = await record_coach_practice_result(
                db,
                self.uid,
                self.conv_id,
                t_ungr,
                {
                    "question": "请解释点积的计算方法和几何边界。",
                    "user_answer": "点积是向量叉乘。",
                    "verdict": "wrong",
                    "concept": "点积",
                    "chapter_id": self.chapter_id,
                    "reference_answer": "标量",
                    "reference_quote": "这段原文在章节里根本不存在",
                    "confidence": "high",
                    "attempt_id": "d06-ungrounded-1",
                    "turn_seq": 2,
                    "observed_at": t0 + timedelta(minutes=1),
                },
            )
            self.assertEqual(r_ungr["outcome"], "unknown")
            self.assertFalse(r_ungr["durable_diagnostic_allowed"])

            # 3. All omitted points -> NOT contradicted, NOT durable error
            t_omit = await self._add_practice_turn(
                db, conv_id=self.conv_id, answer="我想先看看它在几何里的用途。",
            )
            r_omit = await record_coach_practice_result(
                db,
                self.uid,
                self.conv_id,
                t_omit,
                {
                    "question": "请解释点积的计算方法和几何边界。",
                    "user_answer": "我想先看看它在几何里的用途。",
                    "verdict": "partial",
                    "concept": "点积",
                    "chapter_id": self.chapter_id,
                    "reference_answer": "标量与正交",
                    "reference_quote": "点积是对应分量相乘再求和，结果是一个标量；两个正交向量的点积为零。",
                    "confidence": "high",
                    "attempt_id": "d06-omitted-1",
                    "turn_seq": 3,
                    "observed_at": t0 + timedelta(minutes=2),
                    "rubric_points": [
                        {"point_id": "scalar_sum", "label": "分量相乘再求和", "status": "omitted"},
                        {"point_id": "orthogonal_zero", "label": "正交向量的点积为零", "status": "omitted"},
                    ],
                },
            )
            self.assertEqual(r_omit["outcome"], "unknown")
            self.assertEqual(r_omit["contradicted_points"], [])
            self.assertFalse(r_omit["durable_diagnostic_allowed"])

            # None of exploratory / ungrounded / omitted should push teaching_move into remediation!
            m_clean = await teaching_move(
                db,
                self.uid,
                goal_id=self.goal_id,
                task_id=None,
                topic="解释点积",
                adjustment=None,
                now=t0 + timedelta(minutes=3),
            )
            self.assertEqual(m_clean["move"], "worked_example")

            # 4. Quote-only & keyword-only cannot certify "covered" understanding (downgraded to partial!)
            t_quote = await self._add_practice_turn(
                db, conv_id=self.conv_id, answer="原文写着点积是对应分量相乘再求和。",
            )
            r_quote = await record_coach_practice_result(
                db,
                self.uid,
                self.conv_id,
                t_quote,
                {
                    "question": "请解释点积的计算方法和几何边界。",
                    "user_answer": "原文写着点积是对应分量相乘再求和。",
                    "verdict": "correct",
                    "concept": "点积",
                    "chapter_id": self.chapter_id,
                    "reference_answer": "对应分量相乘再求和",
                    "reference_quote": "点积是对应分量相乘再求和",
                    "confidence": "high",
                    "attempt_id": "d06-quote-only",
                    "turn_seq": 4,
                    "observed_at": t0 + timedelta(minutes=4),
                    "rubric_points": [
                        {
                            "point_id": "scalar_sum",
                            "label": "分量相乘再求和",
                            "status": "covered",
                            "quote_only": True,
                        },
                    ],
                },
            )
            self.assertEqual(r_quote["outcome"], "partial")
            self.assertFalse(r_quote["durable_diagnostic_allowed"])
            self.assertEqual(r_quote["covered_points"], [])
            self.assertEqual(r_quote["rubric_points"][0]["downgraded_reason"], "quote_only_cannot_prove_understanding")

            t_kw = await self._add_practice_turn(
                db, conv_id=self.conv_id, answer="标量 正交",
            )
            r_kw = await record_coach_practice_result(
                db,
                self.uid,
                self.conv_id,
                t_kw,
                {
                    "question": "请解释点积的计算方法和几何边界。",
                    "user_answer": "标量 正交",
                    "verdict": "correct",
                    "concept": "点积",
                    "chapter_id": self.chapter_id,
                    "reference_answer": "对应分量相乘再求和",
                    "reference_quote": "点积是对应分量相乘再求和",
                    "confidence": "high",
                    "attempt_id": "d06-keyword-only",
                    "turn_seq": 5,
                    "observed_at": t0 + timedelta(minutes=5),
                    "rubric_points": [
                        {
                            "point_id": "scalar_sum",
                            "label": "分量相乘再求和",
                            "status": "covered",
                            "keyword_only": True,
                        },
                    ],
                },
            )
            self.assertEqual(r_kw["outcome"], "partial")
            self.assertFalse(r_kw["durable_diagnostic_allowed"])
            self.assertEqual(r_kw["covered_points"], [])
            self.assertEqual(r_kw["rubric_points"][0]["downgraded_reason"], "keyword_only_cannot_prove_understanding")

    # ------------------------------------------------------------------
    # D07: Turn-2 Self-Correction Beats Late Turn-1 Async Evaluation
    # ------------------------------------------------------------------
    async def test_d07_turn2_self_correction_beats_late_turn1_async_evaluation(self) -> None:
        t0 = self.base_now
        async with self.sessions() as db:
            # Create Turn 1 (wrong) and Turn 2 (self-corrected) messages in chronological order
            turn1 = await self._add_practice_turn(
                db, conv_id=self.conv_id, answer="点积结果是一个向量。",
            )
            turn2 = await self._add_practice_turn(
                db, conv_id=self.conv_id, answer="我改一下：点积是对应分量相乘再求和，结果是标量。",
            )

            # Turn 2 async evaluation completes & persists FIRST at t0 + 6m!
            await record_coach_practice_result(
                db,
                self.uid,
                self.conv_id,
                turn2,
                {
                    "question": "请解释点积的计算方法和几何边界。",
                    "user_answer": "我改一下：点积是对应分量相乘再求和，结果是标量。",
                    "verdict": "correct",
                    "concept": "点积",
                    "chapter_id": self.chapter_id,
                    "reference_answer": "标量",
                    "reference_quote": "点积是对应分量相乘再求和，结果是一个标量",
                    "confidence": "high",
                    "attempt_id": "async-turn-2",
                    "turn_seq": 2,
                    "observed_at": t0 + timedelta(minutes=5),
                    "evaluated_at": t0 + timedelta(minutes=6),
                },
            )

            # Turn 1 async evaluation arrives LATE at t0 + 12m (higher DB id AND later evaluated_at!)
            await record_coach_practice_result(
                db,
                self.uid,
                self.conv_id,
                turn1,
                {
                    "question": "请解释点积的计算方法和几何边界。",
                    "user_answer": "点积结果是一个向量。",
                    "verdict": "wrong",
                    "concept": "点积",
                    "chapter_id": self.chapter_id,
                    "reference_answer": "标量",
                    "reference_quote": "点积是对应分量相乘再求和，结果是一个标量",
                    "confidence": "high",
                    "attempt_id": "async-turn-1",
                    "turn_seq": 1,
                    "observed_at": t0 + timedelta(minutes=1),
                    "evaluated_at": t0 + timedelta(minutes=12),
                },
            )

            # Turn 2 self-correction MUST win over late Turn 1 failure!
            move = await teaching_move(
                db,
                self.uid,
                goal_id=self.goal_id,
                task_id=None,
                topic="解释点积",
                adjustment=None,
                now=t0 + timedelta(minutes=15),
            )
            self.assertEqual(move["move"], "fade_support")
            self.assertEqual(move["consecutive_contradictions"], 0)

    # ------------------------------------------------------------------
    # D07: Duplicate Replay Idempotency & Revocation
    # ------------------------------------------------------------------
    async def test_d07_duplicate_replay_and_revocation_preserve_history(self) -> None:
        t0 = self.base_now
        async with self.sessions() as db:
            turn1 = await self._add_practice_turn(
                db, conv_id=self.conv_id, answer="点积得到一个向量。",
            )
            payload1 = {
                "question": "请解释点积的计算方法和几何边界。",
                "user_answer": "点积得到一个向量。",
                "verdict": "wrong",
                "concept": "点积",
                "chapter_id": self.chapter_id,
                "reference_answer": "标量",
                "reference_quote": "结果是一个标量",
                "confidence": "high",
                "attempt_id": "replay-att-1",
                "turn_seq": 1,
                "observed_at": t0 + timedelta(minutes=1),
            }
            first = await record_coach_practice_result(db, self.uid, self.conv_id, turn1, payload1)
            # Duplicate replay on same turn AND on a retried turn with same attempt_id
            dup_same = await record_coach_practice_result(db, self.uid, self.conv_id, turn1, payload1)
            turn1_retry = await self._add_practice_turn(
                db, conv_id=self.conv_id, answer="点积得到一个向量。",
            )
            dup_retry = await record_coach_practice_result(db, self.uid, self.conv_id, turn1_retry, payload1)
            self.assertEqual(first["event_id"], dup_same["event_id"])
            self.assertEqual(first["event_id"], dup_retry["event_id"])

            # Still only 1 failure -> contrastive_examples (NEVER escalates to prerequisite_probe!)
            m1 = await teaching_move(
                db,
                self.uid,
                goal_id=self.goal_id,
                task_id=None,
                topic="解释点积",
                adjustment=None,
                now=t0 + timedelta(minutes=2),
            )
            self.assertEqual(m1["move"], "contrastive_examples")
            self.assertEqual(m1["consecutive_contradictions"], 1)

            # Add a genuine 2nd attempt -> escalates to prerequisite_probe
            turn2 = await self._add_practice_turn(
                db, conv_id=self.conv_id, answer="点积仍然是向量。",
            )
            second = await record_coach_practice_result(
                db,
                self.uid,
                self.conv_id,
                turn2,
                {
                    **payload1,
                    "user_answer": "点积仍然是向量。",
                    "attempt_id": "replay-att-2",
                    "turn_seq": 2,
                    "observed_at": t0 + timedelta(minutes=3),
                },
            )
            m2 = await teaching_move(
                db,
                self.uid,
                goal_id=self.goal_id,
                task_id=None,
                topic="解释点积",
                adjustment=None,
                now=t0 + timedelta(minutes=4),
            )
            self.assertEqual(m2["move"], "prerequisite_probe")
            self.assertEqual(m2["consecutive_contradictions"], 2)

            # Foreign user cannot revoke owner's evidence
            with self.assertRaises(HTTPException) as ctx_err:
                await revoke_coach_practice_evidence(db, self.other_uid, attempt_id="replay-att-2")
            self.assertEqual(ctx_err.exception.status_code, 404)

            # Revoke attempt 2 by attempt_id -> preserves original answer history & immediately drops to 1 contradiction
            rev2 = await revoke_coach_practice_evidence(db, self.uid, attempt_id="replay-att-2")
            self.assertTrue(rev2["revoked"])
            ev2 = await db.get(LearningEvent, second["event_id"])
            self.assertEqual(ev2.event_data["user_answer"], "点积仍然是向量。")
            self.assertEqual(ev2.event_data["question"], "请解释点积的计算方法和几何边界。")
            self.assertTrue(ev2.event_data["revoked"])

            # Replaying revoked attempt_id cannot resurrect it!
            resurrect = await record_coach_practice_result(
                db,
                self.uid,
                self.conv_id,
                turn2,
                {**payload1, "user_answer": "点积仍然是向量。", "attempt_id": "replay-att-2", "turn_seq": 2},
            )
            self.assertTrue(resurrect["revoked"])

            m_after_rev2 = await teaching_move(
                db,
                self.uid,
                goal_id=self.goal_id,
                task_id=None,
                topic="解释点积",
                adjustment=None,
                now=t0 + timedelta(minutes=5),
            )
            self.assertEqual(m_after_rev2["move"], "contrastive_examples")
            self.assertEqual(m_after_rev2["consecutive_contradictions"], 1)

            # Revoke attempt 1 by event_id -> drops back cleanly to worked_example
            rev1 = await revoke_coach_practice_evidence(db, self.uid, event_id=first["event_id"])
            self.assertTrue(rev1["revoked"])
            m_after_rev1 = await teaching_move(
                db,
                self.uid,
                goal_id=self.goal_id,
                task_id=None,
                topic="解释点积",
                adjustment=None,
                now=t0 + timedelta(minutes=6),
            )
            self.assertEqual(m_after_rev1["move"], "worked_example")

    # ------------------------------------------------------------------
    # D07: Newer L2 Verified Result Beats Older L1 & Conflict Preserves L2
    # ------------------------------------------------------------------
    async def test_d07_newer_l2_beats_older_l1_and_conflict_preserves_l2(self) -> None:
        t0 = self.base_now
        async with self.sessions() as db:
            # Two older L1 contradictions at t0 + 1m and t0 + 2m
            for idx in (1, 2):
                turn = await self._add_practice_turn(
                    db, conv_id=self.conv_id, answer=f"点积返回向量（第{idx}次）。",
                )
                await record_coach_practice_result(
                    db,
                    self.uid,
                    self.conv_id,
                    turn,
                    {
                        "question": "请解释点积的计算方法和几何边界。",
                        "user_answer": f"点积返回向量（第{idx}次）。",
                        "verdict": "wrong",
                        "concept": "点积",
                        "chapter_id": self.chapter_id,
                        "reference_answer": "标量",
                        "reference_quote": "结果是一个标量",
                        "confidence": "high",
                        "attempt_id": f"older-l1-{idx}",
                        "turn_seq": idx,
                        "observed_at": t0 + timedelta(minutes=idx),
                    },
                )
            before_l2 = await teaching_move(
                db,
                self.uid,
                goal_id=self.goal_id,
                task_id=None,
                topic="解释点积",
                adjustment=None,
                now=t0 + timedelta(minutes=5),
            )
            self.assertEqual(before_l2["move"], "prerequisite_probe")

            # Newer verified L2 outcome_retest PASS at t0 + 60m -> L2 wins (spaced_transfer)!
            l2_time = t0 + timedelta(minutes=60)
            l2_event = await record_learning_event(
                db,
                self.uid,
                CanonicalEventType.OUTCOME_OBJECTIVE_ASSESSED,
                source="first_party_outcome",
                goal_id=self.goal_id,
                payload={"concept_id": self.concept_id, "passed": True, "hint_exposure": "none"},
                occurred_at=l2_time,
            )
            db.add(
                LearnerEvidence(
                    user_id=self.uid,
                    concept_id=self.concept_id,
                    evidence_type="review_result",
                    evidence_category="direct",
                    dimension="objective_answer",
                    score=1.0,
                    reliability=1.0,
                    source_event_id=l2_event["id"],
                    source_type="outcome_retest",
                    observed_at=to_db_utc(l2_time),
                    model_version="explainable-rules-v1",
                    payload_version=1,
                    payload={"hint_exposure": "none", "verification": "verified_correct"},
                )
            )
            await db.flush()

            after_l2 = await teaching_move(
                db,
                self.uid,
                goal_id=self.goal_id,
                task_id=None,
                topic="解释点积",
                adjustment=None,
                now=l2_time + timedelta(minutes=5),
            )
            self.assertEqual(after_l2["move"], "spaced_transfer")
            self.assertEqual(after_l2["evidence_tier"], "L2")
            self.assertTrue(after_l2["preserves_l2_result"])

            # Newer L1 contradiction arriving AFTER L2 pass -> seeks clarification while preserving L2!
            t_conflict = l2_time + timedelta(minutes=30)
            turn_conflict = await self._add_practice_turn(
                db, conv_id=self.conv_id, answer="其实我还是觉得点积输出一个向量。",
            )
            await record_coach_practice_result(
                db,
                self.uid,
                self.conv_id,
                turn_conflict,
                {
                    "question": "请解释点积的计算方法和几何边界。",
                    "user_answer": "其实我还是觉得点积输出一个向量。",
                    "verdict": "wrong",
                    "concept": "点积",
                    "chapter_id": self.chapter_id,
                    "reference_answer": "标量",
                    "reference_quote": "结果是一个标量",
                    "confidence": "high",
                    "attempt_id": "newer-l1-conflict",
                    "turn_seq": 3,
                    "observed_at": t_conflict,
                },
            )
            conflict_move = await teaching_move(
                db,
                self.uid,
                goal_id=self.goal_id,
                task_id=None,
                topic="解释点积",
                adjustment=None,
                now=t_conflict + timedelta(minutes=5),
            )
            self.assertEqual(conflict_move["move"], "contrastive_examples")
            self.assertTrue(conflict_move["needs_clarification"])
            self.assertTrue(conflict_move["preserves_l2_result"])

    # ------------------------------------------------------------------
    # D07: Changing Capability Dimension Does Not Carry Over Failure Streak
    # ------------------------------------------------------------------
    async def test_d07_dimension_switch_does_not_carry_over_failure_streak(self) -> None:
        t0 = self.base_now
        async with self.sessions() as db:
            # 2 contradictions on dimension="computation"
            for idx in (1, 2):
                turn = await self._add_practice_turn(
                    db, conv_id=self.conv_id, answer=f"分量直接相加不乘（第{idx}次）。",
                )
                await record_coach_practice_result(
                    db,
                    self.uid,
                    self.conv_id,
                    turn,
                    {
                        "question": "请解释点积的计算方法和几何边界。",
                        "user_answer": f"分量直接相加不乘（第{idx}次）。",
                        "verdict": "wrong",
                        "concept": "点积",
                        "chapter_id": self.chapter_id,
                        "reference_answer": "对应分量相乘再求和",
                        "reference_quote": "点积是对应分量相乘再求和",
                        "confidence": "high",
                        "dimension": "computation",
                        "attempt_id": f"dim-comp-{idx}",
                        "turn_seq": idx,
                        "observed_at": t0 + timedelta(minutes=idx),
                    },
                )

            comp_move = await teaching_move(
                db,
                self.uid,
                goal_id=self.goal_id,
                task_id=None,
                topic="解释点积",
                adjustment=None,
                now=t0 + timedelta(minutes=3),
                dimension="computation",
            )
            self.assertEqual(comp_move["move"], "prerequisite_probe")
            self.assertEqual(comp_move["consecutive_contradictions"], 2)

            # Querying a DIFFERENT capability dimension must NOT inherit "computation"'s streak!
            geom_initial = await teaching_move(
                db,
                self.uid,
                goal_id=self.goal_id,
                task_id=None,
                topic="解释点积",
                adjustment=None,
                now=t0 + timedelta(minutes=3),
                dimension="geometric_meaning",
            )
            self.assertEqual(geom_initial["move"], "worked_example")

            # 1 contradiction on "geometric_meaning" stays streak=1 (contrastive_examples), NOT 3!
            turn3 = await self._add_practice_turn(
                db, conv_id=self.conv_id, answer="正交向量点积等于 1。",
            )
            await record_coach_practice_result(
                db,
                self.uid,
                self.conv_id,
                turn3,
                {
                    "question": "请解释点积的计算方法和几何边界。",
                    "user_answer": "正交向量点积等于 1。",
                    "verdict": "wrong",
                    "concept": "点积",
                    "chapter_id": self.chapter_id,
                    "reference_answer": "正交向量的点积为零",
                    "reference_quote": "两个正交向量的点积为零",
                    "confidence": "high",
                    "dimension": "geometric_meaning",
                    "attempt_id": "dim-geom-1",
                    "turn_seq": 3,
                    "observed_at": t0 + timedelta(minutes=4),
                },
            )
            geom_after = await teaching_move(
                db,
                self.uid,
                goal_id=self.goal_id,
                task_id=None,
                topic="解释点积",
                adjustment=None,
                now=t0 + timedelta(minutes=5),
            )
            self.assertEqual(geom_after["move"], "contrastive_examples")
            self.assertEqual(geom_after["consecutive_contradictions"], 1)

    async def test_d05_d06_code_intent_routing_cross_goal_anaphora_and_rfc3339_timestamps(self) -> None:
        async with self.sessions() as db:
            # Explicit verification query on a .py codebase file routes to verifiable_textbook (intent > extension).
            t_code = await self._add_practice_turn(
                db,
                conv_id=self.conv_id,
                prompt="练习：请核对这段源码行为的返回值对不对。",
                answer="返回值是 None 不是标量。",
            )
            r_code = await record_coach_practice_result(
                db,
                self.uid,
                self.conv_id,
                t_code,
                {
                    "question": "请核对这段源码行为的返回值对不对。",
                    "user_answer": "返回值是 None 不是标量。",
                    "verdict": "wrong",
                    "concept_id": self.concept_id,
                    "source_chapter_id": self.chapter_id,
                    "source_material_id": self.mat_id,
                    "reference_answer": "标量",
                    "reference_quote": "结果是一个标量",
                    "confidence": "high",
                    "source_kind": "codebase",
                    "file_extension": ".py",
                    "attempt_id": "code-verify-1",
                    "turn_seq": 1,
                    "observed_at": "2026-12-12T10:01:00Z",
                    "evaluated_at": "2026-12-12T10:01:05Z",
                },
            )
            self.assertEqual(r_code["mode"], "verifiable_textbook")
            self.assertEqual(r_code["outcome"], "contradicted")
            self.assertTrue(r_code["durable_diagnostic_allowed"])
            self.assertEqual(r_code["observed_at"], "2026-12-12T10:01:00Z")

            # Cross-goal anaphora ("接着讲这个") MUST NOT borrow Goal A's concept into Goal B!
            goal_b = Goal(user_id=self.uid, folder_path="EmptyGoalB/", title="Goal B", status="active")
            db.add(goal_b)
            await db.flush()
            r_cross = await resolve_concept_for_open_turn(
                db,
                self.uid,
                text="接着讲这个",
                goal_id=goal_b.id,
                prior_turn_concept_id=self.concept_id,
            )
            self.assertIsNone(r_cross.concept_id)
            self.assertEqual(r_cross.resolution_source, "unresolved")

            # Recording with revoked=True immediately marks inactive and never affects teaching_move.
            t_rev = await self._add_practice_turn(
                db, conv_id=self.conv_id, answer="点积是向量叉积。",
            )
            r_rev = await record_coach_practice_result(
                db,
                self.uid,
                self.conv_id,
                t_rev,
                {
                    "question": "请解释点积的计算方法和几何边界。",
                    "user_answer": "点积是向量叉积。",
                    "verdict": "wrong",
                    "concept": "点积",
                    "chapter_id": self.chapter_id,
                    "reference_answer": "标量",
                    "reference_quote": "结果是一个标量",
                    "confidence": "high",
                    "attempt_id": "pre-revoked-2",
                    "turn_seq": 2,
                    "observed_at": "2026-12-12T10:02:00Z",
                    "revoked": True,
                },
            )
            self.assertTrue(r_rev["revoked"])
            self.assertFalse(r_rev["recorded"])

            move = await teaching_move(
                db,
                self.uid,
                goal_id=self.goal_id,
                task_id=None,
                topic="解释点积",
                adjustment=None,
                now=datetime(2026, 12, 12, 10, 5, 0, tzinfo=UTC),
            )
            # Only code-verify-1 counts (streak = 1 -> contrastive_examples, NOT prerequisite_probe!)
            self.assertEqual(move["move"], "contrastive_examples")
            self.assertEqual(move["consecutive_contradictions"], 1)


if __name__ == "__main__":
    unittest.main()
