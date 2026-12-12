"""G2 D08 integration & contract tests: Wrong-Question Progress Separation & Verification Metrics.

Covers:
1. Same wrong question practiced 5 times -> "已练习 5 次" without manual status toggling.
2. L1 improvement (partial -> consolidating; explained steps -> "复习过 5 次，最近能解释关键步骤，待独立验证")
   without changing verified stats.
3. Manual status mark -> preserved with manual_source="user_manual", NEVER alters
   verified_coverage_rate or latest_verified_pass_rate.
4. Traceable independent L2 pass -> updates verified_pass_count and consolidation_stage="verified_passed";
   shared tags NEVER batch-green unrelated wrong questions; assisted/hinted attempts NEVER verify.
5. Subsequent independent L2 failure -> sets consolidation_stage="needs_recheck" WITHOUT erasing
   historical verified_pass_count.
6. Revocation (L2 fail, L2 pass, L1, review, wrong-question retract) cleanly recomputes progress & metrics.
7. Zero wrong questions -> practiced_rate, verified_coverage_rate, latest_verified_pass_rate,
   legacy_marked_rate are all None (NEVER 100.0).
8. 100% consistency across list, consolidation_stage filter, detail, export (JSON + CSV), summary,
   /api/learning/progress-engine, /api/learning/dashboard, and material learning plan.
"""
from __future__ import annotations

import csv
from datetime import datetime, timedelta
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from test_first_party_outcome_loop import (  # noqa: F401
    bank, isolated_database_url, migrated_database, migrated_database_url, site, submission,
)

from app.auth import get_current_user
from app.database import Base, _configure_sqlite_connection, get_db
from app.main import app
from app.models.learner_model import LearnerEvidence
from app.models.learning_event import LearningEvent
from app.models.material import Chapter, Material
from app.models.progress import MaterialProfile
from app.models.question import QuizRecord, WrongQuestion
from app.models.user import User


@pytest.mark.asyncio
async def test_first_party_evidence_only_verifies_the_bound_question(site, bank):
    async with site.sessions.begin() as db:
        db.add_all([
            WrongQuestion(user_id=1, question_id=bank.initial_id),
            WrongQuestion(user_id=1, question_id=bank.alternate_id, concept_id=bank.concept_id),
        ])
    question = (await site.questions(bank))[bank.initial_id]
    response = await site.submit(bank, submission(question, answer="B"))
    assert response.status_code == 200, response.text
    listing = await site.request("GET", "/api/wrong-questions")
    outcomes = {row["question_id"]: row["latest_verified_outcome"] for row in listing.json()}
    assert outcomes == {bank.initial_id: "passed", bank.alternate_id: "none"}
    engine = await site.request("GET", "/api/learning/progress-engine?include_non_textbook=true&w_wrong=1&w_quiz=0&w_output=0&w_chapter=0")
    assert engine.json()["total_progress"] == 100
    assert engine.json()["wrong_question_metrics"]["verified_coverage_rate"] == 50


class G2WrongQuestionProgressD08Tests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        db_path = Path(self.tmpdir.name) / "g2_d08.sqlite3"
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
        event.listen(self.engine.sync_engine, "connect", _configure_sqlite_connection)
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.sessions = async_sessionmaker(self.engine, expire_on_commit=False)

        async with self.sessions() as db:
            u1 = User(username="d08-owner", email="d08-owner@example.com", hashed_password="h", is_active=True)
            u2 = User(username="d08-other", email="d08-other@example.com", hashed_password="h", is_active=True)
            db.add_all([u1, u2])
            await db.flush()
            self.user_id = int(u1.id)
            self.other_user_id = int(u2.id)
            self.active_user_id = self.user_id

            mat = Material(
                user_id=self.user_id,
                title="线性代数教材",
                file_type="text",
                content="教材 章节 例题 习题 线性代数点积与矩阵乘法",
            )
            db.add(mat)
            await db.flush()
            db.add(
                MaterialProfile(
                    material_id=int(mat.id),
                    is_textbook=True,
                    confidence=0.95,
                    source="manual",
                )
            )
            ch = Chapter(
                material_id=int(mat.id),
                title="第一章 向量点积",
                content="点积定义与几何意义",
                order_index=1,
            )
            db.add(ch)
            await db.commit()
            self.material_id = int(mat.id)
            self.chapter_id = int(ch.id)

        async def _override_db():
            async with self.sessions() as session:
                yield session
                await session.commit()

        async def _override_user():
            async with self.sessions() as session:
                user = await session.get(User, self.active_user_id)
                assert user is not None
                return user

        self._prev_overrides = dict(app.dependency_overrides)
        app.dependency_overrides[get_db] = _override_db
        app.dependency_overrides[get_current_user] = _override_user

        transport = httpx.ASGITransport(app=app)
        self.client = httpx.AsyncClient(transport=transport, base_url="http://test")

    async def asyncTearDown(self) -> None:
        await self.client.aclose()
        app.dependency_overrides.clear()
        app.dependency_overrides.update(self._prev_overrides)
        await self.engine.dispose()
        self.tmpdir.cleanup()

    async def _create_wq(
        self,
        *,
        content: str,
        knowledge_point: str | None = None,
        tags: str | None = None,
        error_type: str | None = None,
    ) -> dict:
        payload = {
            "content": content,
            "chapter_id": self.chapter_id,
            "answer": "参考答案",
            "explanation": "参考解析",
        }
        if knowledge_point is not None:
            payload["knowledge_point"] = knowledge_point
        if tags is not None:
            payload["tags"] = tags
        if error_type is not None:
            payload["error_type"] = error_type
        resp = await self.client.post("/api/wrong-questions", json=payload)
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()

    async def test_zero_wrong_questions_returns_unknown_rates_never_100(self) -> None:
        summary = (await self.client.get("/api/wrong-questions/summary")).json()
        export_json = (await self.client.get("/api/wrong-questions/export?format=json")).json()
        progress = (await self.client.get("/api/learning/progress-engine?include_non_textbook=true")).json()
        dashboard = (await self.client.get("/api/learning/dashboard")).json()
        plan = (await self.client.get(f"/api/learning/progress-engine/materials/{self.material_id}/plan")).json()

        for label, metrics in (
            ("summary", summary["wrong_question_metrics"]),
            ("export", export_json["wrong_question_metrics"]),
            ("progress_top", progress["wrong_question_metrics"]),
            ("progress_material", progress["materials"][0]["wrong_question_metrics"]),
            ("dashboard", dashboard["wrong_question_metrics"]),
            ("plan", plan["wrong_question_metrics"]),
        ):
            with self.subTest(source=label):
                self.assertEqual(metrics["total_wrong_questions"], 0)
                self.assertEqual(metrics["practiced_count"], 0)
                self.assertEqual(metrics["verified_count"], 0)
                self.assertEqual(metrics["latest_verified_pass_count"], 0)
                self.assertIsNone(metrics["legacy_marked_rate"])
                self.assertIsNone(metrics["practiced_rate"])
                self.assertIsNone(metrics["verified_coverage_rate"])
                self.assertIsNone(metrics["latest_verified_pass_rate"])

        # Legacy wrong_fix_rate remains backward-compatible & explicitly labeled as manual marked ratio.
        self.assertIn("wrong_fix_rate", progress["materials"][0])
        self.assertEqual(progress["materials"][0]["wrong_fix_rate_label"], "标记比例")

    async def test_only_verified_results_affect_progress_and_type_coverage(self) -> None:
        wq = await self._create_wq(content="求两个向量的点积", knowledge_point="点积")

        async def progress():
            resp = await self.client.get("/api/learning/progress-engine?w_wrong=1&w_quiz=0&w_output=0&w_chapter=0")
            self.assertEqual(resp.status_code, 200, resp.text)
            return resp.json()["materials"][0]

        before = await progress()
        marked = await self.client.put(f"/api/wrong-questions/{wq['id']}", json={"mastery_status": "mastered"})
        self.assertEqual(marked.status_code, 200)
        after = await progress()
        self.assertEqual((before["wrong_fix_rate"], after["wrong_fix_rate"]), (0, 100))
        self.assertNotEqual(before["legacy_progress"]["overall_progress"], after["legacy_progress"]["overall_progress"])
        for key in ("question_type_coverage", "overall_progress"):
            self.assertEqual(before[key], after[key])
        self.assertIsNone(after["overall_progress"])
        self.assertEqual(after["question_type_coverage"], 0)

        async def assess(verification, **extra):
            async with self.sessions.begin() as db:
                event = LearningEvent(user_id=self.user_id, event_type="outcome.objective_assessed",
                    event_category="practice", source="outcome_retest", event_data={
                        "question_id": wq["question_id"], "independent": True, "hint_exposure": "none",
                        "verification": verification, **extra,
                    })
                db.add(event)
            return event.id

        await assess("verified_correct", hint_exposure="unknown")
        await assess("verified_correct", independent=False)
        async with self.sessions.begin() as db:
            db.add(LearningEvent(user_id=self.user_id, event_type="practice.answered", event_category="practice",
                                 source="coach_chat", event_data={"concept_id": wq["concept_id"], "verdict": "correct",
                                 "durable_diagnostic_allowed": False, "user_answer": "B"}))
        detail = (await self.client.get(f"/api/wrong-questions/{wq['id']}")).json()
        self.assertEqual(detail["consolidation_stage"], "unpracticed")
        self.assertIsNone((await progress())["overall_progress"])
        await assess("verified_correct")
        passed = await progress()
        self.assertEqual(passed["overall_progress"], 100)
        self.assertGreater(passed["question_type_coverage"], after["question_type_coverage"])
        failed_id = await assess("verified_incorrect")
        failed = await progress()
        self.assertEqual(failed["overall_progress"], 0)
        self.assertEqual(failed["question_type_coverage"], 0)
        async with self.sessions.begin() as db:
            db.add(LearningEvent(user_id=self.user_id, event_type="evidence.revoked", event_category="practice",
                                 source="user_manual", event_data={"event_id": failed_id}))
        restored = await progress()
        self.assertEqual(restored["overall_progress"], passed["overall_progress"])
        self.assertEqual(restored["question_type_coverage"], passed["question_type_coverage"])

    async def test_real_quiz_keeps_coverage_when_mark_changes(self) -> None:
        wq = await self._create_wq(content="计算 (1,2) 和 (3,4) 的点积")
        async with self.sessions.begin() as db:
            db.add(QuizRecord(question_id=wq["question_id"], user_answer="11", is_correct=True))
        url = "/api/learning/progress-engine?w_wrong=0&w_quiz=1&w_output=0&w_chapter=0"
        before = (await self.client.get(url)).json()
        self.assertGreater(before["materials"][0]["question_type_coverage"], 0)
        self.assertGreater(before["total_progress"], 0)
        await self.client.put(f"/api/wrong-questions/{wq['id']}", json={"mastery_status": "mastered"})
        after = (await self.client.get(url)).json()
        self.assertEqual(after["wrong_question_metrics"]["legacy_marked_rate"], 100)
        self.assertEqual(before["total_progress"], after["total_progress"])
        self.assertEqual(before["materials"][0]["question_type_coverage"], after["materials"][0]["question_type_coverage"])

    async def test_full_d08_lifecycle_practice_l1_manual_l2_fail_recheck_and_revocation(self) -> None:
        wq = await self._create_wq(
            content="为什么点积为零表示两向量正交？",
            knowledge_point="向量点积",
            tags="线性代数,点积",
            error_type="概念混淆",
        )
        wq_id = int(wq["id"])
        concept_id = int(wq["concept_id"])
        self.assertEqual(wq["practice_count"], 0)
        self.assertEqual(wq["consolidation_stage"], "unpracticed")
        self.assertEqual(wq["progress_summary"], "尚未练习")
        self.assertIsNone(wq["manual_status"])
        self.assertIsNone(wq["manual_source"])
        self.assertEqual(wq["verified_attempts"], 0)
        self.assertEqual(wq["verified_pass_count"], 0)
        self.assertIsNone(wq["latest_verified_passed"])

        # 1. Practice the same wrong question 5 times without manual status toggle.
        t0 = datetime(2026, 12, 1, 10, 0, 0)
        last_review_resp = None
        for idx in range(5):
            now_step = t0 + timedelta(days=idx)
            with patch("app.routers.wrong_questions.utc_now_db", return_value=now_step):
                resp = await self.client.post(
                    f"/api/wrong-questions/{wq_id}/review",
                    json={
                        "attempt_id": str(uuid4()),
                        "quality": 4,
                        "recall_difficulty": "hard",
                        "user_answer": f"第 {idx + 1} 次练习回忆",
                        "used_hint": False,
                    },
                )
            self.assertEqual(resp.status_code, 200, resp.text)
            last_review_resp = resp.json()

        assert last_review_resp is not None
        self.assertEqual(last_review_resp["practice_count"], 5)
        self.assertEqual(last_review_resp["consolidation_stage"], "practiced")
        self.assertEqual(last_review_resp["progress_summary"], "已练习 5 次")
        self.assertEqual(last_review_resp["verified_attempts"], 0)
        self.assertEqual(last_review_resp["verified_pass_count"], 0)
        self.assertIsNone(last_review_resp["latest_verified_passed"])
        self.assertIsNone(last_review_resp["manual_status"])
        self.assertIsNone(last_review_resp["manual_source"])

        # 2a. L1 partial improvement -> consolidating (does NOT touch verified stats).
        async with self.sessions() as db:
            l1_partial = LearningEvent(
                user_id=self.user_id,
                event_type="practice.answered",
                event_category="practice",
                source="coach_chat",
                timestamp=t0 + timedelta(days=5, hours=1),
                event_data={
                    "concept_id": concept_id,
                    "verdict": "partial",
                    "outcome": "partial",
                    "durable_diagnostic_allowed": True,
                    "verification": "unverified",
                    "assessment_source": "coach_ai",
                    "turn_seq": 1,
                    "attempt_id": "l1-partial-1",
                    "revoked": False,
                },
            )
            db.add(l1_partial)
            await db.commit()
            l1_partial_id = int(l1_partial.id)

        detail_partial = (await self.client.get(f"/api/wrong-questions/{wq_id}")).json()
        self.assertEqual(detail_partial["practice_count"], 5)
        self.assertEqual(detail_partial["consolidation_stage"], "consolidating")
        self.assertEqual(detail_partial["progress_summary"], "复习过 5 次，正在巩固中，待独立验证")
        self.assertEqual(detail_partial["verified_attempts"], 0)

        # 2b. L1 explained key steps -> "复习过 5 次，最近能解释关键步骤，待独立验证", verified stays 0.
        async with self.sessions() as db:
            l1_explained = LearningEvent(
                user_id=self.user_id,
                event_type="practice.answered",
                event_category="practice",
                source="coach_chat",
                timestamp=t0 + timedelta(days=5, hours=2),
                event_data={
                    "concept_id": concept_id,
                    "verdict": "correct",
                    "outcome": "covered",
                    "durable_diagnostic_allowed": True,
                    "l1_recent_explained_steps": True,
                    "verification": "unverified",
                    "assessment_source": "coach_ai",
                    "turn_seq": 2,
                    "attempt_id": "l1-explained-2",
                    "revoked": False,
                },
            )
            db.add(l1_explained)
            await db.commit()
            l1_explained_id = int(l1_explained.id)

        detail_l1 = (await self.client.get(f"/api/wrong-questions/{wq_id}")).json()
        self.assertEqual(detail_l1["practice_count"], 5)
        self.assertEqual(detail_l1["consolidation_stage"], "awaiting_verification")
        self.assertEqual(detail_l1["progress_summary"], "复习过 5 次，最近能解释关键步骤，待独立验证")
        self.assertEqual(detail_l1["verified_attempts"], 0)
        self.assertEqual(detail_l1["verified_pass_count"], 0)
        self.assertIsNone(detail_l1["latest_verified_passed"])

        # 3. Manual status mark -> preserved with manual_source="user_manual"; NEVER changes verified rates!
        upd = await self.client.put(
            f"/api/wrong-questions/{wq_id}",
            json={"mastery_status": "mastered"},
        )
        self.assertEqual(upd.status_code, 200, upd.text)
        upd_data = upd.json()
        self.assertEqual(upd_data["mastery_status"], "mastered")
        self.assertEqual(upd_data["manual_status"], "mastered")
        self.assertEqual(upd_data["manual_source"], "user_manual")
        self.assertEqual(upd_data["consolidation_stage"], "awaiting_verification")
        self.assertEqual(upd_data["verified_attempts"], 0)
        self.assertIsNone(upd_data["latest_verified_passed"])

        metrics_after_manual = (await self.client.get("/api/learning/progress-engine?include_non_textbook=true")).json()[
            "wrong_question_metrics"
        ]
        self.assertEqual(metrics_after_manual["legacy_marked_rate"], 100.0)
        self.assertEqual(metrics_after_manual["practiced_rate"], 100.0)
        self.assertEqual(metrics_after_manual["verified_coverage_rate"], 0.0)
        self.assertIsNone(metrics_after_manual["latest_verified_pass_rate"])

        # 4. Independent L2 pass -> updates verified_pass_count=1 & consolidation_stage="verified_passed".
        async with self.sessions() as db:
            pass_ev = LearningEvent(
                user_id=self.user_id,
                event_type="outcome.objective_assessed",
                event_category="practice",
                source="outcome_retest",
                timestamp=t0 + timedelta(days=6),
                event_data={
                    "concept_id": concept_id,
                    "verification": "verified_correct",
                    "independent": True,
                    "hint_used": False,
                    "attempt_id": "l2-pass-1",
                },
            )
            db.add(pass_ev)
            await db.flush()
            pass_le = LearnerEvidence(
                user_id=self.user_id,
                concept_id=concept_id,
                evidence_type="answer",
                evidence_category="direct",
                dimension="objective_answer",
                score=1.0,
                reliability=0.8,
                source_event_id=int(pass_ev.id),
                source_type="outcome_retest",
                source_id="retest:101",
                observed_at=t0 + timedelta(days=6),
                model_version="explainable-rules-v1",
                payload_version=1,
                payload={
                    "verification": "verified_correct",
                    "independent": True,
                    "hint_used": False,
                    "hint_exposure": "none",
                },
            )
            db.add(pass_le)
            await db.commit()
            pass_ev_id = int(pass_ev.id)

        detail_passed = (await self.client.get(f"/api/wrong-questions/{wq_id}")).json()
        self.assertEqual(detail_passed["verified_attempts"], 1)
        self.assertEqual(detail_passed["verified_pass_count"], 1)
        self.assertTrue(detail_passed["latest_verified_passed"])
        self.assertEqual(detail_passed["consolidation_stage"], "verified_passed")
        self.assertEqual(detail_passed["progress_summary"], "复习过 5 次，本次独立通过（累计独立通过 1 次）")
        # Manual status stays preserved alongside verified status.
        self.assertEqual(detail_passed["manual_status"], "mastered")
        self.assertEqual(detail_passed["manual_source"], "user_manual")

        metrics_passed = (await self.client.get("/api/learning/progress-engine?include_non_textbook=true")).json()[
            "wrong_question_metrics"
        ]
        self.assertEqual(metrics_passed["verified_count"], 1)
        self.assertEqual(metrics_passed["latest_verified_pass_count"], 1)
        self.assertEqual(metrics_passed["verified_coverage_rate"], 100.0)
        self.assertEqual(metrics_passed["latest_verified_pass_rate"], 100.0)

        # 5. Subsequent independent L2 failure -> needs_recheck WITHOUT erasing historical verified_pass_count!
        async with self.sessions() as db:
            fail_ev = LearningEvent(
                user_id=self.user_id,
                event_type="outcome.objective_assessed",
                event_category="practice",
                source="outcome_retest",
                timestamp=t0 + timedelta(days=8),
                event_data={
                    "concept_id": concept_id,
                    "verification": "verified_incorrect",
                    "independent": True,
                    "hint_used": False,
                    "attempt_id": "l2-fail-2",
                },
            )
            db.add(fail_ev)
            await db.flush()
            fail_le = LearnerEvidence(
                user_id=self.user_id,
                concept_id=concept_id,
                evidence_type="answer",
                evidence_category="direct",
                dimension="objective_answer",
                score=0.0,
                reliability=0.8,
                source_event_id=int(fail_ev.id),
                source_type="outcome_retest",
                source_id="retest:102",
                observed_at=t0 + timedelta(days=8),
                model_version="explainable-rules-v1",
                payload_version=1,
                payload={
                    "verification": "verified_incorrect",
                    "independent": True,
                    "hint_used": False,
                    "hint_exposure": "none",
                },
            )
            db.add(fail_le)
            await db.commit()
            fail_ev_id = int(fail_ev.id)

        detail_recheck = (await self.client.get(f"/api/wrong-questions/{wq_id}")).json()
        self.assertEqual(detail_recheck["verified_attempts"], 2)
        self.assertEqual(detail_recheck["verified_pass_count"], 1)
        self.assertFalse(detail_recheck["latest_verified_passed"])
        self.assertEqual(detail_recheck["consolidation_stage"], "needs_recheck")
        self.assertEqual(
            detail_recheck["progress_summary"],
            "复习过 5 次，历史独立通过 1 次，最近核验未通过，后续需复核",
        )

        metrics_recheck = (await self.client.get("/api/learning/progress-engine?include_non_textbook=true")).json()[
            "wrong_question_metrics"
        ]
        self.assertEqual(metrics_recheck["verified_count"], 1)
        self.assertEqual(metrics_recheck["latest_verified_pass_count"], 0)
        self.assertEqual(metrics_recheck["verified_coverage_rate"], 100.0)
        self.assertEqual(metrics_recheck["latest_verified_pass_rate"], 0.0)

        # 6a. Revoke the subsequent failure -> cleanly restores verified_passed & 100.0% pass rate!
        async with self.sessions() as db:
            db.add(
                LearningEvent(
                    user_id=self.user_id,
                    event_type="evidence.revoked",
                    event_category="practice",
                    source="user_manual",
                    timestamp=t0 + timedelta(days=9),
                    event_data={"event_id": fail_ev_id},
                )
            )
            await db.commit()

        detail_restored = (await self.client.get(f"/api/wrong-questions/{wq_id}")).json()
        self.assertEqual(detail_restored["verified_attempts"], 1)
        self.assertEqual(detail_restored["verified_pass_count"], 1)
        self.assertTrue(detail_restored["latest_verified_passed"])
        self.assertEqual(detail_restored["consolidation_stage"], "verified_passed")

        # 6b. Revoke the L2 pass, revoke L1 explained-steps, and revoke 1 review -> cleanly recomputes!
        async with self.sessions() as db:
            first_review = await db.scalar(
                select(LearningEvent)
                .where(
                    LearningEvent.user_id == self.user_id,
                    LearningEvent.event_type == "review.completed",
                )
                .order_by(LearningEvent.id.asc())
                .limit(1)
            )
            assert first_review is not None
            db.add_all(
                [
                    LearningEvent(
                        user_id=self.user_id,
                        event_type="evidence.revoked",
                        event_category="practice",
                        source="user_manual",
                        timestamp=t0 + timedelta(days=10),
                        event_data={"event_id": pass_ev_id},
                    ),
                    LearningEvent(
                        user_id=self.user_id,
                        event_type="practice.revoked",
                        event_category="practice",
                        source="coach_chat",
                        timestamp=t0 + timedelta(days=10, minutes=1),
                        event_data={"event_id": l1_explained_id},
                    ),
                    LearningEvent(
                        user_id=self.user_id,
                        event_type="review.revoked",
                        event_category="review",
                        source="user_manual",
                        timestamp=t0 + timedelta(days=10, minutes=2),
                        event_data={"event_id": int(first_review.id)},
                    ),
                ]
            )
            await db.commit()

        detail_revoked_evs = (await self.client.get(f"/api/wrong-questions/{wq_id}")).json()
        self.assertEqual(detail_revoked_evs["verified_attempts"], 0)
        self.assertEqual(detail_revoked_evs["verified_pass_count"], 0)
        self.assertIsNone(detail_revoked_evs["latest_verified_passed"])
        self.assertEqual(detail_revoked_evs["practice_count"], 4)
        # Earlier non-revoked L1 partial (l1_partial_id) remains active -> consolidating!
        self.assertEqual(detail_revoked_evs["consolidation_stage"], "consolidating")
        self.assertEqual(detail_revoked_evs["progress_summary"], "复习过 4 次，正在巩固中，待独立验证")
        self.assertGreater(l1_partial_id, 0)

        # 6c. Retract the wrong question itself -> excluded from active denominator; all rates become None!
        retract_resp = await self.client.post(f"/api/wrong-questions/{wq_id}/retract", json={"reason": "误判"})
        self.assertEqual(retract_resp.status_code, 200, retract_resp.text)
        self.assertEqual((await self.client.get("/api/wrong-questions")).json(), [])

        summary_after_retract = (await self.client.get("/api/wrong-questions/summary")).json()
        progress_after_retract = (
            await self.client.get("/api/learning/progress-engine?include_non_textbook=true")
        ).json()
        for m in (summary_after_retract["wrong_question_metrics"], progress_after_retract["wrong_question_metrics"]):
            self.assertEqual(m["total_wrong_questions"], 0)
            self.assertEqual(m["revoked_count"], 1)
            self.assertIsNone(m["legacy_marked_rate"])
            self.assertIsNone(m["practiced_rate"])
            self.assertIsNone(m["verified_coverage_rate"])
            self.assertIsNone(m["latest_verified_pass_rate"])

    async def test_no_batch_greening_by_shared_tag_and_rejects_assisted_verification(self) -> None:
        # Three wrong questions all sharing the exact same tags="动态规划,DP".
        wq1 = await self._create_wq(content="DP 状态转移方程推导", knowledge_point="状态转移", tags="动态规划,DP")
        wq2 = await self._create_wq(content="DP 空间压缩边界条件", tags="动态规划,DP")
        wq3 = await self._create_wq(content="DP 背包初始化", tags="动态规划,DP")

        now = datetime(2026, 12, 5, 12, 0, 0)
        async with self.sessions() as db:
            # 1. Concept-bound L2 pass for wq1's concept ONLY.
            ev_c1 = LearningEvent(
                user_id=self.user_id,
                event_type="outcome.objective_assessed",
                event_category="practice",
                source="outcome_retest",
                timestamp=now,
                event_data={
                    "concept_id": int(wq1["concept_id"]),
                    "verification": "verified_correct",
                    "independent": True,
                    "hint_used": False,
                },
            )
            # 2. Direct wrong_question-bound L2 pass for wq3 ONLY.
            ev_q3 = LearningEvent(
                user_id=self.user_id,
                event_type="wrong_question.verified",
                event_category="practice",
                source="retest_grader",
                wrong_question_id=int(wq3["id"]),
                timestamp=now + timedelta(minutes=5),
                event_data={
                    "wrong_question_id": int(wq3["id"]),
                    "verification": "verified_correct",
                    "independent": True,
                    "hint_used": False,
                },
            )
            # 3. Hinted / assisted event on wq2 MUST NOT verify even with verified_correct string!
            ev_q2_assisted = LearningEvent(
                user_id=self.user_id,
                event_type="review.completed",
                event_category="review",
                source="wrong_questions_router",
                wrong_question_id=int(wq2["id"]),
                timestamp=now + timedelta(minutes=10),
                event_data={
                    "item_type": "question",
                    "item_id": int(wq2["id"]),
                    "verification": "verified_correct",
                    "used_hint": True,
                    "user_answer": "看了提示后写出",
                },
            )
            db.add_all([ev_c1, ev_q3, ev_q2_assisted])
            await db.commit()

        items = {row["id"]: row for row in (await self.client.get("/api/wrong-questions")).json()}
        self.assertEqual(items[wq1["id"]]["consolidation_stage"], "verified_passed")
        self.assertEqual(items[wq1["id"]]["verified_pass_count"], 1)

        self.assertEqual(items[wq3["id"]]["consolidation_stage"], "verified_passed")
        self.assertEqual(items[wq3["id"]]["verified_pass_count"], 1)

        # wq2 shares identical tags="动态规划,DP" and only had an assisted review -> NEVER greened!
        self.assertEqual(items[wq2["id"]]["verified_attempts"], 0)
        self.assertEqual(items[wq2["id"]]["verified_pass_count"], 0)
        self.assertIsNone(items[wq2["id"]]["latest_verified_passed"])
        self.assertEqual(items[wq2["id"]]["consolidation_stage"], "practiced")
        self.assertEqual(items[wq2["id"]]["progress_summary"], "已练习 1 次")

    async def test_consistency_across_list_filter_detail_export_summary_and_learning_endpoints(self) -> None:
        t0 = datetime(2026, 12, 2, 9, 0, 0)
        wq_unpracticed = await self._create_wq(content="Q1 未练习", knowledge_point="概念A")
        wq_practiced_manual = await self._create_wq(content="Q2 已练习且手动标记", knowledge_point="概念B")
        wq_l1 = await self._create_wq(content="Q3 L1 能解释步骤", knowledge_point="概念C")
        wq_passed = await self._create_wq(content="Q4 独立通过", knowledge_point="概念D")
        wq_recheck = await self._create_wq(content="Q5 历史通过后失败", knowledge_point="概念E")
        wq_retracted = await self._create_wq(content="Q6 误判撤回", knowledge_point="概念F")

        # Practice wq_practiced_manual twice + manual mark mastered.
        for i in range(2):
            with patch("app.routers.wrong_questions.utc_now_db", return_value=t0 + timedelta(days=i)):
                await self.client.post(
                    f"/api/wrong-questions/{wq_practiced_manual['id']}/review",
                    json={"attempt_id": str(uuid4()), "quality": 4},
                )
        await self.client.put(
            f"/api/wrong-questions/{wq_practiced_manual['id']}",
            json={"mastery_status": "mastered"},
        )

        # Practice wq_l1 once + L1 explained steps.
        with patch("app.routers.wrong_questions.utc_now_db", return_value=t0):
            await self.client.post(
                f"/api/wrong-questions/{wq_l1['id']}/review",
                json={"attempt_id": str(uuid4()), "quality": 3},
            )
        async with self.sessions() as db:
            db.add(
                LearningEvent(
                    user_id=self.user_id,
                    event_type="practice.answered",
                    event_category="practice",
                    source="coach_chat",
                    timestamp=t0 + timedelta(hours=2),
                    event_data={
                        "concept_id": int(wq_l1["concept_id"]),
                        "verdict": "correct",
                        "outcome": "covered",
                        "durable_diagnostic_allowed": True,
                        "verification": "unverified",
                        "assessment_source": "coach_ai",
                    },
                )
            )
            # Independent pass for wq_passed.
            db.add(
                LearningEvent(
                    user_id=self.user_id,
                    event_type="wrong_question.verified",
                    event_category="practice",
                    source="outcome_retest",
                    wrong_question_id=int(wq_passed["id"]),
                    timestamp=t0 + timedelta(days=1),
                    event_data={
                        "wrong_question_id": int(wq_passed["id"]),
                        "verification": "verified_correct",
                        "independent": True,
                        "hint_used": False,
                    },
                )
            )
            # Pass then fail for wq_recheck.
            db.add_all(
                [
                    LearningEvent(
                        user_id=self.user_id,
                        event_type="wrong_question.verified",
                        event_category="practice",
                        source="outcome_retest",
                        wrong_question_id=int(wq_recheck["id"]),
                        timestamp=t0 + timedelta(days=1),
                        event_data={
                            "wrong_question_id": int(wq_recheck["id"]),
                            "verification": "verified_correct",
                            "independent": True,
                            "hint_used": False,
                        },
                    ),
                    LearningEvent(
                        user_id=self.user_id,
                        event_type="wrong_question.verified",
                        event_category="practice",
                        source="outcome_retest",
                        wrong_question_id=int(wq_recheck["id"]),
                        timestamp=t0 + timedelta(days=2),
                        event_data={
                            "wrong_question_id": int(wq_recheck["id"]),
                            "verification": "verified_incorrect",
                            "independent": True,
                            "hint_used": False,
                        },
                    ),
                ]
            )
            await db.commit()

        # Retract wq_retracted.
        await self.client.post(f"/api/wrong-questions/{wq_retracted['id']}/retract", json={"reason": "误判"})

        # Fetch EVERY endpoint and assert 100% consistent progress & metrics!
        list_items = (await self.client.get("/api/wrong-questions")).json()
        summary = (await self.client.get("/api/wrong-questions/summary")).json()
        export_json = (await self.client.get("/api/wrong-questions/export?format=json")).json()
        export_csv_resp = await self.client.get("/api/wrong-questions/export?format=csv")
        progress = (await self.client.get("/api/learning/progress-engine?include_non_textbook=true")).json()
        dashboard = (await self.client.get("/api/learning/dashboard")).json()
        plan = (await self.client.get(f"/api/learning/progress-engine/materials/{self.material_id}/plan")).json()

        self.assertEqual(len(list_items), 5)
        self.assertEqual(export_json["total"], 5)
        self.assertEqual([i["id"] for i in export_json["items"]], [i["id"] for i in list_items])

        # Detail endpoint & list endpoint & JSON export match field-for-field on progress keys.
        progress_keys = (
            "practice_count",
            "consolidation_stage",
            "progress_summary",
            "verified_attempts",
            "verified_pass_count",
            "latest_verified_passed",
            "manual_status",
            "manual_source",
        )
        list_by_id = {row["id"]: row for row in list_items}
        export_by_id = {row["id"]: row for row in export_json["items"]}
        for wid, list_row in list_by_id.items():
            detail_row = (await self.client.get(f"/api/wrong-questions/{wid}")).json()
            for key in progress_keys:
                self.assertEqual(detail_row[key], list_row[key], f"detail mismatch on {wid}.{key}")
                self.assertEqual(export_by_id[wid][key], list_row[key], f"export mismatch on {wid}.{key}")

        # CSV export matches JSON rows!
        self.assertEqual(export_csv_resp.status_code, 200)
        csv_rows = list(csv.DictReader(io.StringIO(export_csv_resp.text)))
        self.assertEqual(len(csv_rows), 5)
        csv_by_id = {int(r["id"]): r for r in csv_rows}
        for wid, list_row in list_by_id.items():
            self.assertEqual(csv_by_id[wid]["consolidation_stage"], list_row["consolidation_stage"])
            self.assertEqual(csv_by_id[wid]["progress_summary"], list_row["progress_summary"])
            self.assertEqual(int(csv_by_id[wid]["practice_count"]), list_row["practice_count"])
            self.assertEqual(int(csv_by_id[wid]["verified_pass_count"]), list_row["verified_pass_count"])

        # Consolidation stage filter matches expected IDs.
        expected_by_stage = {
            "unpracticed": [wq_unpracticed["id"]],
            "practiced": [wq_practiced_manual["id"]],
            "awaiting_verification": [wq_l1["id"]],
            "verified_passed": [wq_passed["id"]],
            "needs_recheck": [wq_recheck["id"]],
            "consolidating": [],
        }
        for stage, expected_ids in expected_by_stage.items():
            filtered = (await self.client.get(f"/api/wrong-questions?consolidation_stage={stage}")).json()
            self.assertEqual([r["id"] for r in filtered], expected_ids, f"stage filter mismatch: {stage}")
            self.assertEqual(summary["by_consolidation_stage"][stage], len(expected_ids))

        # Verify expected rates across ALL metric endpoints:
        # 5 active wrong questions:
        # - legacy_marked_count = 1 -> 20.0%
        # - practiced_count = 2 (wq_practiced_manual, wq_l1) -> 40.0%
        # - verified_count = 2 (wq_passed, wq_recheck) -> 40.0%
        # - latest_verified_pass_count = 1 (wq_passed) -> 1/2 = 50.0%
        expected_core_metrics = {
            "total_wrong_questions": 5,
            "practiced_count": 2,
            "verified_count": 2,
            "latest_verified_pass_count": 1,
            "legacy_marked_rate": 20.0,
            "practiced_rate": 40.0,
            "verified_coverage_rate": 40.0,
            "latest_verified_pass_rate": 50.0,
        }
        for label, metrics in (
            ("summary", summary["wrong_question_metrics"]),
            ("export", export_json["wrong_question_metrics"]),
            ("progress_top", progress["wrong_question_metrics"]),
            ("progress_material", progress["materials"][0]["wrong_question_metrics"]),
            ("dashboard", dashboard["wrong_question_metrics"]),
            ("plan", plan["wrong_question_metrics"]),
        ):
            for k, v in expected_core_metrics.items():
                self.assertEqual(metrics[k], v, f"{label}.{k} expected {v} got {metrics[k]}")

        # Manual-only status toggle on Q1 MUST change ONLY legacy_marked_rate (20% -> 40%),
        # NEVER practiced_rate, verified_coverage_rate, or latest_verified_pass_rate!
        await self.client.put(
            f"/api/wrong-questions/{wq_unpracticed['id']}",
            json={"mastery_status": "mastered"},
        )
        progress_after = (await self.client.get("/api/learning/progress-engine?include_non_textbook=true")).json()
        m_after = progress_after["wrong_question_metrics"]
        self.assertEqual(m_after["legacy_marked_rate"], 40.0)
        self.assertEqual(m_after["practiced_rate"], 40.0)
        self.assertEqual(m_after["verified_coverage_rate"], 40.0)
        self.assertEqual(m_after["latest_verified_pass_rate"], 50.0)
        self.assertEqual(progress_after["materials"][0]["wrong_fix_rate"], 40.0)

    async def test_user_isolation_and_event_evidence_deduplication(self) -> None:
        wq = await self._create_wq(content="用户隔离与去重测试", knowledge_point="链式法则")
        wq_id = int(wq["id"])
        cid = int(wq["concept_id"])
        now = datetime(2026, 12, 6, 8, 0, 0)

        async with self.sessions() as db:
            # Foreign user's verified event MUST NOT affect owner's wrong question.
            db.add(
                LearningEvent(
                    user_id=self.other_user_id,
                    event_type="wrong_question.verified",
                    event_category="practice",
                    source="outcome_retest",
                    wrong_question_id=wq_id,
                    timestamp=now,
                    event_data={
                        "wrong_question_id": wq_id,
                        "concept_id": cid,
                        "verification": "verified_correct",
                        "independent": True,
                        "hint_used": False,
                    },
                )
            )
            await db.commit()

        before = (await self.client.get(f"/api/wrong-questions/{wq_id}")).json()
        self.assertEqual(before["verified_attempts"], 0)
        self.assertEqual(before["consolidation_stage"], "unpracticed")

        # Same verified attempt recorded in BOTH LearningEvent and LearnerEvidence (shared source_event_id)
        # MUST be counted exactly once!
        async with self.sessions() as db:
            ev = LearningEvent(
                user_id=self.user_id,
                event_type="outcome.objective_assessed",
                event_category="practice",
                source="outcome_retest",
                timestamp=now + timedelta(hours=1),
                event_data={
                    "concept_id": cid,
                    "verification": "verified_correct",
                    "independent": True,
                    "hint_used": False,
                    "attempt_id": "dedupe-att-1",
                },
            )
            db.add(ev)
            await db.flush()
            db.add(
                LearnerEvidence(
                    user_id=self.user_id,
                    concept_id=cid,
                    evidence_type="answer",
                    evidence_category="direct",
                    dimension="objective_answer",
                    score=1.0,
                    reliability=0.8,
                    source_event_id=int(ev.id),
                    source_type="outcome_retest",
                    source_id="retest:501",
                    observed_at=now + timedelta(hours=1),
                    model_version="explainable-rules-v1",
                    payload_version=1,
                    payload={
                        "verification": "verified_correct",
                        "independent": True,
                        "hint_used": False,
                    },
                )
            )
            await db.commit()

        after = (await self.client.get(f"/api/wrong-questions/{wq_id}")).json()
        self.assertEqual(after["verified_attempts"], 1)
        self.assertEqual(after["verified_pass_count"], 1)
        self.assertTrue(after["latest_verified_passed"])
        self.assertEqual(after["consolidation_stage"], "verified_passed")

        # Cross-user GET detail returns 404.
        self.active_user_id = self.other_user_id
        try:
            other_resp = await self.client.get(f"/api/wrong-questions/{wq_id}")
            self.assertEqual(other_resp.status_code, 404)
        finally:
            self.active_user_id = self.user_id

    async def test_manual_toggle_reset_tags_only_edit_and_filtered_export_guards(self) -> None:
        wq = await self._create_wq(content="边界测试题", knowledge_point="边界点")
        wq_id = int(wq["id"])

        # Editing tags/error_type alone MUST NOT set manual_source on mastery_status.
        tag_upd = (
            await self.client.put(
                f"/api/wrong-questions/{wq_id}",
                json={"tags": "边界,校验", "error_type": "边界遗漏"},
            )
        ).json()
        self.assertIsNone(tag_upd["manual_status"])
        self.assertIsNone(tag_upd["manual_source"])

        # Manually mark mastered, then reset back to not_mastered -> legacy_marked_rate returns to 0.0.
        m1 = (await self.client.put(f"/api/wrong-questions/{wq_id}", json={"mastery_status": "mastered"})).json()
        self.assertEqual(m1["manual_status"], "mastered")
        self.assertEqual(m1["manual_source"], "user_manual")
        self.assertEqual(
            (await self.client.get("/api/wrong-questions/summary")).json()["legacy_marked_rate"],
            100.0,
        )

        m2 = (await self.client.put(f"/api/wrong-questions/{wq_id}", json={"mastery_status": "not_mastered"})).json()
        self.assertEqual(m2["mastery_status"], "not_mastered")
        self.assertEqual(m2["manual_status"], "not_mastered")
        self.assertEqual(m2["manual_source"], "user_manual")
        summary = (await self.client.get("/api/wrong-questions/summary")).json()
        self.assertEqual(summary["legacy_marked_rate"], 0.0)
        self.assertEqual(summary["verified_coverage_rate"], 0.0)
        self.assertIsNone(summary["latest_verified_pass_rate"])

        # Filtered export matches filtered list, and invalid consolidation_stage returns 400.
        exp_unpracticed = (
            await self.client.get("/api/wrong-questions/export?consolidation_stage=unpracticed")
        ).json()
        self.assertEqual(exp_unpracticed["total"], 1)
        self.assertEqual(exp_unpracticed["items"][0]["id"], wq_id)

        exp_passed = (
            await self.client.get("/api/wrong-questions/export?consolidation_stage=verified_passed")
        ).json()
        self.assertEqual(exp_passed["total"], 0)
        self.assertIsNone(exp_passed["wrong_question_metrics"]["latest_verified_pass_rate"])

        bad_list = await self.client.get("/api/wrong-questions?consolidation_stage=bogus")
        bad_export = await self.client.get("/api/wrong-questions/export?consolidation_stage=bogus")
        self.assertEqual(bad_list.status_code, 400)
        self.assertEqual(bad_export.status_code, 400)


if __name__ == "__main__":
    unittest.main()
