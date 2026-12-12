"""Learner evidence counters and explainable, user-isolated learning decisions."""
from __future__ import annotations
import uuid

import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.database import Base, _configure_sqlite_connection
from app.models.concept import Concept, ConceptSourceEvidence
from app.models.coach import CoachActionAttempt, CoachNudge
from app.models.goal import Goal
from app.models.learner_model import LearnerEvidence
from app.models.material import Chapter, Material
from app.models.learning_event import LearningEvent
from app.models.question import ReviewSchedule, WrongQuestion
from app.models.user import User
from app.routers.learner_model import LearnerEvidenceRequest, add_concept_evidence, learning_recommendations
from app.routers.wrong_questions import (
    WrongQuestionCreate,
    WrongQuestionReview,
    create_wrong_question,
    delete_wrong_question,
    review_wrong_question,
)
from app.services.coach_action_attempt_service import start_coach_action_attempt
from app.services.coach_action_service import create_coach_nudge
from app.services.coach_skills.base import CoachSkillContext
from app.services.coach_skills.learning_priority import LearningPrioritySkill
from app.services.concept_graph_service import create_concept_relation
from app.services.concept_service import link_concept, upsert_concept
from app.services.learner_model_service import record_evidence
from app.services.learning_event_service import record_learning_event
from app.services.learning_recommendation_service import list_learning_recommendations
from app.services.projection_outbox_service import process_outbox
from app.services.review_due_count import count_due_reviews
from app.utils.utc import to_utc_iso, utc_now_db


class LearningRecommendationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        database = Path(self.tmpdir.name) / "recommendations.sqlite3"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{database}")
        event.listen(self.engine.sync_engine, "connect", _configure_sqlite_connection)
        async with self.engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)
        self.now = datetime.now().replace(microsecond=0)
        self.owner = await self._user("recommendation-owner")
        self.other = await self._user("recommendation-other")

    async def asyncTearDown(self):
        await self.engine.dispose()
        self.tmpdir.cleanup()

    async def _user(self, name: str) -> User:
        async with self.sessions() as session:
            user = User(username=name, email=f"{name}@example.com", hashed_password="hash", is_active=True)
            session.add(user)
            await session.flush()
            detached = User(id=int(user.id), username=name, email=user.email, hashed_password="hash", is_active=True)
            await session.commit()
            return detached

    async def _record(self, session, concept_id: int, evidence_type: str, score: float, *, payload=None):
        event_type = "study.duration" if evidence_type == "study_duration" else f"practice.{evidence_type}"
        item = await record_learning_event(
            session, int(self.owner.id), event_type, source="test",
            payload={"concept_id": concept_id, "score": score, **(payload or {})},
            occurred_at=self.now - timedelta(days=1),
        )
        return await record_evidence(
            session, int(self.owner.id), concept_id, evidence_type,
            score=score, reliability=0.9, source_event_id=int(item["id"]),
            source_type="test", observed_at=self.now - timedelta(days=1), payload=payload,
        )

    async def test_direct_counts_and_indirect_signals_do_not_manufacture_mastery(self):
        async with self.sessions() as session:
            concept = await upsert_concept(session, int(self.owner.id), "RRF")
            weak_only = await self._record(session, int(concept.id), "study_duration", 1.0)
            self.assertEqual(weak_only["state"]["mastery_estimate"], 0)
            self.assertEqual(weak_only["state"]["attempt_count"], 0)

            await self._record(session, int(concept.id), "answer", 0.2, payload={"error_type": "混淆重排顺序"})
            await self._record(session, int(concept.id), "recall", 0.9)
            result = await self._record(session, int(concept.id), "hint_count", 0.7, payload={"hint_count": 2})
            self.assertEqual(result["state"]["attempt_count"], 2)
            self.assertEqual(result["state"]["correct_count"], 1)
            self.assertEqual(result["state"]["hint_count"], 2)
            self.assertEqual(result["state"]["common_error_type"], "混淆重排顺序")

    async def test_recommendations_use_prerequisites_goals_fsrs_and_explain_scores(self):
        async with self.sessions() as session:
            material = Material(user_id=int(self.owner.id), title="混合检索教材", content="普通正文")
            session.add(material)
            await session.flush()
            chapter = Chapter(material_id=int(material.id), title="混合检索", content="普通正文", order_index=1)
            session.add(chapter)
            await session.flush()
            session.add(Goal(
                user_id=int(self.owner.id), material_id=int(material.id), title="掌握混合检索",
                status="active", deadline=(self.now + timedelta(days=3)).date(),
            ))
            session.add(ReviewSchedule(
                user_id=int(self.owner.id), item_type="chapter", item_id=int(chapter.id),
                scheduled_date=self.now - timedelta(hours=2), status="pending",
                is_archived=False, stability=2.5,
            ))
            prerequisite = await upsert_concept(session, int(self.owner.id), "混合检索")
            target = await upsert_concept(session, int(self.owner.id), "RRF")
            pending = await upsert_concept(
                session, int(self.owner.id), "未确认候选", source="material_extract", review_status="pending",
            )
            foreign = await upsert_concept(session, int(self.other.id), "外部用户概念")
            await link_concept(session, int(self.owner.id), int(prerequisite.id), "chapter", int(chapter.id))
            await link_concept(session, int(self.owner.id), int(target.id), "material", int(material.id))
            await create_concept_relation(
                session, int(self.owner.id), int(prerequisite.id), int(target.id), "prerequisite_of",
            )
            await self._record(session, int(target.id), "answer", 0.2, payload={"error_type": "混淆 reranker"})
            await session.flush()

            result = await list_learning_recommendations(session, int(self.owner.id), limit=20, as_of=self.now)
            gaps = [item for item in result["items"] if item["task_type"] == "prerequisite_gap"]
            self.assertTrue(gaps)
            self.assertEqual(gaps[0]["concept_id"], int(prerequisite.id))
            self.assertEqual(gaps[0]["blocked_concept_id"], int(target.id))
            self.assertIn("混合检索", gaps[0]["reason"])
            self.assertGreater(gaps[0]["score_components"]["prerequisite_blockage"], 0)
            self.assertGreater(gaps[0]["score_components"]["goal_relevance"], 0)

            due = next(
                item for item in result["items"]
                if item["task_type"] == "review_due" and item["concept_id"] == int(prerequisite.id)
            )
            self.assertEqual(due["fsrs_stability"], 2.5)
            self.assertGreater(due["score_components"]["urgency"], 0)
            candidate_ids = {item["concept_id"] for item in result["items"]}
            self.assertNotIn(int(pending.id), candidate_ids)
            self.assertNotIn(int(foreign.id), candidate_ids)
            self.assertIn("prerequisite_blockage", result["decision_rule"])

    async def test_structured_coach_practice_closes_attempt_from_real_learning_evidence(self):
        async with self.sessions() as session:
            concept = await upsert_concept(session, int(self.owner.id), "Tool Calling")
            skill_result = await LearningPrioritySkill().generate(
                CoachSkillContext(
                    user_id=int(self.owner.id),
                    event={
                        "event_type": "learning.priority_detected",
                        "payload": {
                            "task_type": "retrieval_practice",
                            "concept_id": int(concept.id),
                            "concept_name": concept.name,
                            "score": 0.42,
                            "reason": "直接证据还不够。",
                            "suggested_action": "不看资料，完整解释一次 Tool Calling。",
                        },
                    },
                    snapshot={},
                    policy={},
                )
            )
            nudge = await create_coach_nudge(
                session,
                int(self.owner.id),
                event_id=None,
                skill_id="learning_priority",
                policy={"channel": "agent_panel", "priority": "medium", "reason": "policy_allowed"},
                result=skill_result,
            )
            started = await start_coach_action_attempt(session, int(self.owner.id), nudge["id"])
            attempt_id = str(started["attempt"]["id"])
            result = await add_concept_evidence(
                int(concept.id),
                LearnerEvidenceRequest(
                    evidence_type="recall",
                    score=0.9,
                    reliability=0.6,
                    source_type="coach_practice",
                    source_id=attempt_id,
                    dedupe_key=f"coach-practice:{attempt_id}",
                    coach_action_attempt_id=attempt_id,
                    payload={
                        "response_text": "Tool Calling 是模型按结构化协议选择工具、传参，并把结果带回下一轮判断。",
                        "self_assessment": "能独立讲清",
                        "assessment_source": "self_rated_structured_practice",
                    },
                ),
                db=session,
                current_user=self.owner,
            )
            await session.commit()

        async with self.sessions() as session:
            attempt = await session.get(CoachActionAttempt, attempt_id)
            stored_nudge = await session.get(CoachNudge, nudge["id"])
            event_row = await session.get(LearningEvent, int(result["evidence"]["source_event_id"]))

        self.assertTrue(result["coach_attribution"]["ok"])
        self.assertEqual(result["coach_attribution"]["attempt"]["status"], "completed")
        self.assertEqual(attempt.status, "completed")
        self.assertEqual(attempt.outcome_source, "domain_event")
        self.assertEqual(attempt.linked_event_type, "practice.recall")
        self.assertEqual(stored_nudge.status, "completed")
        self.assertEqual(event_row.event_category, "practice")
        self.assertEqual(event_row.event_data["coach_action_attempt_id"], attempt_id)
        self.assertEqual(event_row.event_data["concept_id"], int(concept.id))

    async def test_structured_coach_practice_does_not_cross_attribute_another_concept(self):
        async with self.sessions() as session:
            intended = await upsert_concept(session, int(self.owner.id), "RRF")
            other = await upsert_concept(session, int(self.owner.id), "BM25")
            skill_result = await LearningPrioritySkill().generate(
                CoachSkillContext(
                    user_id=int(self.owner.id),
                    event={
                        "event_type": "learning.priority_detected",
                        "payload": {
                            "task_type": "retrieval_practice",
                            "concept_id": int(intended.id),
                            "concept_name": intended.name,
                            "score": 0.38,
                            "reason": "需要验证是否真正掌握。",
                            "suggested_action": "不看资料解释一次 RRF。",
                        },
                    },
                    snapshot={},
                    policy={},
                )
            )
            nudge = await create_coach_nudge(
                session,
                int(self.owner.id),
                event_id=None,
                skill_id="learning_priority",
                policy={"channel": "agent_panel", "priority": "medium", "reason": "policy_allowed"},
                result=skill_result,
            )
            started = await start_coach_action_attempt(session, int(self.owner.id), nudge["id"])
            attempt_id = str(started["attempt"]["id"])
            result = await add_concept_evidence(
                int(other.id),
                LearnerEvidenceRequest(
                    evidence_type="recall",
                    score=0.8,
                    reliability=0.6,
                    source_type="coach_practice",
                    source_id=attempt_id,
                    dedupe_key=f"coach-practice:wrong-concept:{attempt_id}",
                    coach_action_attempt_id=attempt_id,
                    payload={"response_text": "BM25 是一个基于词频和逆文档频率的稀疏检索打分方法。"},
                ),
                db=session,
                current_user=self.owner,
            )
            await session.commit()

        async with self.sessions() as session:
            attempt = await session.get(CoachActionAttempt, attempt_id)
            evidence = await session.get(LearnerEvidence, int(result["evidence"]["id"]))

        self.assertFalse(result["coach_attribution"]["ok"])
        self.assertEqual(result["coach_attribution"]["reason"], "not_attributed")
        self.assertEqual(attempt.status, "started")
        self.assertEqual(evidence.concept_id, int(other.id))

    async def test_event_projection_supports_explanation_application_and_hints(self):
        async with self.sessions() as session:
            concept = await upsert_concept(session, int(self.owner.id), "迁移应用")
            for event_type, score in (
                ("practice.explanation", 0.8),
                ("practice.application", 0.7),
                ("practice.hint", 0.4),
                ("study.interruption", 0.2),
            ):
                await record_learning_event(
                    session, int(self.owner.id), event_type, source="test",
                    payload={"concept_id": int(concept.id), "score": score},
                )
            await process_outbox(session, user_id=int(self.owner.id))
            evidence_types = set((
                await session.execute(
                    select(LearnerEvidence.evidence_type).where(LearnerEvidence.concept_id == int(concept.id))
                )
            ).scalars().all())
            self.assertEqual(evidence_types, {"explanation", "application", "hint_count", "interruption"})

    async def test_evidence_api_is_idempotent_and_hides_cross_user_concepts(self):
        async with self.sessions() as session:
            concept = await upsert_concept(session, int(self.owner.id), "可回放证据")
            request = LearnerEvidenceRequest(
                evidence_type="answer", score=0.9, dedupe_key="answer-attempt-001",
            )
            first = await add_concept_evidence(
                int(concept.id), request, db=session, current_user=self.owner,
            )
            second = await add_concept_evidence(
                int(concept.id), request, db=session, current_user=self.owner,
            )
            self.assertTrue(first["created"])
            self.assertFalse(second["created"])
            self.assertEqual(second["state"]["attempt_count"], 0)
            self.assertEqual(first["evidence"]["id"], second["evidence"]["id"])
            self.assertEqual(first["evidence"]["payload"]["verification"], "self_rated")
            with self.assertRaises(HTTPException) as denied:
                await add_concept_evidence(int(concept.id), request, db=session, current_user=self.other)
            self.assertEqual(denied.exception.status_code, 404)

            result = await learning_recommendations(
                limit=10, as_of=self.now, db=session, current_user=self.other,
            )
            self.assertEqual(result["items"], [])

    async def test_new_wrong_question_first_review_is_one_day_later(self):
        async with self.sessions() as session:
            before = utc_now_db()
            created = await create_wrong_question(
                WrongQuestionCreate(content="A newly added mistake"),
                db=session, current_user=self.owner,
            )
            after = utc_now_db()
            wrong = await session.get(WrongQuestion, int(created["id"]))
            schedule = await session.scalar(select(ReviewSchedule).where(
                ReviewSchedule.user_id == self.owner.id,
                ReviewSchedule.item_type == "question",
                ReviewSchedule.item_id == wrong.id,
            ))
            self.assertGreaterEqual(wrong.next_review_at, before + timedelta(days=1))
            self.assertLessEqual(wrong.next_review_at, after + timedelta(days=1))
            self.assertEqual(schedule.scheduled_date, wrong.next_review_at)
            self.assertEqual(created["next_review_at"], to_utc_iso(wrong.next_review_at))
            self.assertEqual(wrong.review_count, 0)
            self.assertEqual(schedule.interval_days, 1)
            self.assertEqual(await count_due_reviews(session, self.owner.id, after), 0)
            self.assertEqual(await count_due_reviews(
                session, self.owner.id, wrong.next_review_at - timedelta(microseconds=1),
            ), 0)
            self.assertEqual(await count_due_reviews(
                session, self.owner.id, wrong.next_review_at,
            ), 1)

    async def test_wrong_question_and_review_backfill_concept_and_learning_evidence(self):
        async with self.sessions() as session:
            created = await create_wrong_question(
                WrongQuestionCreate(
                    content="RRF 应该在 reranker 之前还是之后执行？",
                    knowledge_point="RRF",
                ),
                db=session, current_user=self.owner,
            )
            self.assertIsNotNone(created["concept_id"])
            concept_id = int(created["concept_id"])
            initial = (
                await session.execute(
                    select(LearnerEvidence).where(LearnerEvidence.concept_id == concept_id)
                )
            ).scalars().all()
            self.assertEqual([row.evidence_type for row in initial], ["answer"])

            reviewed = await review_wrong_question(
                int(created["id"]), WrongQuestionReview(attempt_id=uuid.uuid4(), quality=5, recall_difficulty="easy"),
                db=session, current_user=self.owner,
            )
            self.assertEqual(reviewed["concept_id"], concept_id)
            evidence_types = set((
                await session.execute(
                    select(LearnerEvidence.evidence_type).where(LearnerEvidence.concept_id == concept_id)
                )
            ).scalars().all())
            self.assertEqual(evidence_types, {"answer", "review_result"})
            rows = (await session.scalars(select(LearnerEvidence).where(
                LearnerEvidence.concept_id == concept_id))).all()
            self.assertTrue(all(row.evidence_category == "indirect" and row.reliability == 0 for row in rows))

            await delete_wrong_question(int(created["id"]), db=session, current_user=self.owner)
            residue = await session.scalar(
                select(ConceptSourceEvidence.id).where(
                    ConceptSourceEvidence.source_type == "wrong_question",
                    ConceptSourceEvidence.source_id == int(created["id"]),
                )
            )
            self.assertIsNone(residue)


if __name__ == "__main__":
    unittest.main()
