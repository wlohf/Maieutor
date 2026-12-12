"""Goal-driven learning outcomes: no global interview default, daily cap and evidence safety."""
import json
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker

from app.auth import get_current_user
from app.database import Base, get_db
from app.models.goal import Goal, Task
from app.models.material import Material, Chapter
from app.models.outcome import OutcomeRetest
from app.models.progress import OutputEvaluation
from app.models.question import Question
from app.models.user import User
from app.routers.learning_outcomes import router
from app.routers.goals import router as goals_router
from app.services.outcome_service import schedule_bounded_remediation, mastery_projection
import app.main  # noqa: F401


class GoalOutcomeAPITests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.engine = create_async_engine(f"sqlite+aiosqlite:///{Path(self.temp.name) / 'outcome.db'}")
        async with self.engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        self.factory = async_sessionmaker(self.engine, expire_on_commit=False)
        self.app = FastAPI()
        self.app.include_router(router, prefix="/api/learning")
        self.app.include_router(goals_router, prefix="/api/goals")
        async def db_dep():
            async with self.factory() as session:
                yield session
        self.uid = 0
        self.app.dependency_overrides[get_db] = db_dep
        self.app.dependency_overrides[get_current_user] = lambda: SimpleNamespace(id=self.uid)

        async with self.factory.begin() as db:
            users = [
                User(username="goaluser1", email="goaluser1@example.com", hashed_password="x"),
                User(username="goaluser2", email="goaluser2@example.com", hashed_password="x"),
            ]
            db.add_all(users)
            await db.flush()
            self.user_ids = [row.id for row in users]
            material = Material(user_id=users[0].id, title="2026 考研数学真题", content="2026真题")
            db.add(material)
            await db.flush()
            self.material_id = material.id
            chapter = Chapter(material_id=material.id, title="概率论")
            db.add(chapter)
            await db.flush()
            self.chapter_id = chapter.id
            bank = Question(user_id=users[0].id, chapter_id=chapter.id,
                            question_type="choice", content="2026 真题：从 A B C 中选一个正确选项", answer="B")
            db.add(bank)
            await db.flush()
            self.bank_id = bank.id
            goals = [
                Goal(user_id=users[0].id, title="考研数学", material_id=material.id, status="active"),
                Goal(user_id=users[1].id, title="考研数学", status="active"),
            ]
            db.add_all(goals)
            await db.flush()
            self.goals = [row.id for row in goals]
            tasks = [
                Task(goal_id=goals[0].id, title="概率理解", chapter_id=chapter.id, status="in_progress"),
                Task(goal_id=goals[1].id, title="概念理解", status="in_progress"),
            ]
            db.add_all(tasks)
            await db.flush()
            self.tasks = [row.id for row in tasks]
            evaluations = [
                OutputEvaluation(user_id=u.id, task_id=t.id, output_text="不理解概率",
                    rubric="核对正确性", score=45, verdict="需改进",
                    passed=False, completed_task=False, source_ref={"question_id": 8888},
                    strengths="[]", gaps=json.dumps(["概念不熟"]),
                    next_actions=json.dumps(["概率概念补学", "用错题练一次", "复述一遍理解"]))
                for u, t in zip(users, tasks)
            ]
            db.add_all(evaluations)
            await db.flush()
            self.evaluations = [row.id for row in evaluations]
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test")

    async def asyncTearDown(self):
        await self.client.aclose()
        await self.engine.dispose()
        self.temp.cleanup()

    async def set_policy(self, goal_id=None, **options):
        payload = dict(mode="past_exam", source_material_id=self.material_id,
                       daily_remediation_limit=2, auto_schedule=True, retest_delay_days=2)
        payload.update(options)
        return await self.client.put(f"/api/learning/outcomes/goals/{goal_id or self.goals[0]}/policy",
                                     json=payload)

    async def test_generic_default_and_tenant_isolation(self):
        self.uid = self.user_ids[0]
        default = await self.client.get(f"/api/learning/outcomes/goals/{self.goals[0]}/policy")
        self.assertEqual(default.status_code, 200)
        self.assertEqual(default.json()["mode"], "goal_based")
        self.assertTrue(default.json()["auto_schedule"])
        self.assertFalse(default.json()["configured"])
        no_access = await self.client.get(f"/api/learning/outcomes/goals/{self.goals[1]}/policy")
        self.assertEqual(no_access.status_code, 404)
        forbidden_policy = await self.set_policy(goal_id=self.goals[1])
        self.assertEqual(forbidden_policy.status_code, 404)
        self.uid = self.user_ids[1]
        foreign_material = await self.set_policy(goal_id=self.goals[1], source_material_id=self.material_id)
        self.assertEqual(foreign_material.status_code, 404)

    async def test_schedule_two_with_per_user_daily_cap_no_duplicates(self):
        self.uid = self.user_ids[0]
        configured = await self.set_policy()
        self.assertEqual(configured.status_code, 200, configured.text)
        self.assertEqual(configured.json()["mode"], "past_exam")
        url = f"/api/learning/outcomes/evaluations/{self.evaluations[0]}/remediate"
        made = await self.client.post(url, json={})
        self.assertEqual(made.status_code, 200, made.text)
        result = made.json()
        self.assertEqual(len(result["created"]), 2)
        self.assertEqual(result["retest"]["question_id"], self.bank_id)
        self.assertGreaterEqual(
            date.fromisoformat(result["retest"]["due_date"]),
            date.fromisoformat(result["created"][-1]["planned_date"]) + timedelta(days=2),
        )
        repeat = await self.client.post(url, json={})
        self.assertEqual(repeat.status_code, 200, repeat.text)
        self.assertEqual(repeat.json()["created"], [])
        self.assertEqual(len(repeat.json()["existing"]), 2)
        self.assertEqual(repeat.json()["retest"]["id"], result["retest"]["id"])
        async with self.factory() as db:
            tasks = (await db.scalars(select(Task).where(Task.planner_origin == "remediation"))).all()
            self.assertEqual(len(tasks), 2)
            self.assertTrue(all(t.status == "pending" for t in tasks))
            self.assertTrue(all(t.parent_task_id == self.tasks[0] for t in tasks))
            old = await db.get(Task, self.tasks[0])
            self.assertEqual(old.status, "in_progress")

    async def test_overloaded_day_is_skipped_and_daily_limit_one(self):
        self.uid = self.user_ids[0]
        policy = await self.set_policy(daily_remediation_limit=1)
        self.assertEqual(policy.status_code, 200)
        tomorrow = date.today() + timedelta(days=1)
        async with self.factory.begin() as db:
            for j in range(4):
                db.add(Task(goal_id=self.goals[0], title=f"原计划{j}",
                            status="pending", planned_date=tomorrow, planner_origin="roadmap"))
        response = await self.client.post(f"/api/learning/outcomes/evaluations/{self.evaluations[0]}/remediate",
                                          json={"actions": ["概率概念补学", "用错题练一次"]})
        self.assertEqual(response.status_code, 200, response.text)
        planned = [date.fromisoformat(row["planned_date"]) for row in response.json()["created"]]
        self.assertEqual(len(planned), 2)
        self.assertTrue(all(d > tomorrow for d in planned))
        self.assertNotEqual(planned[0], planned[1])
        self.assertEqual(response.json()["retest"]["due_date"],
                         (planned[-1] + timedelta(days=2)).isoformat())

    async def test_daily_queue_shows_at_most_two_overdue_remediation_items(self):
        self.uid = self.user_ids[0]
        today = date.today()
        async with self.factory.begin() as db:
            for idx in range(5):
                db.add(Task(goal_id=self.goals[0], title=f"补学遗留{idx}",
                    planner_origin="remediation", planned_date=today - timedelta(days=5-idx),
                    status="pending"))
            db.add(Task(goal_id=self.goals[0], title="今天原定新课",
                planned_date=today, status="pending", planner_origin="roadmap"))
        response = await self.client.get("/api/goals/tasks/daily", params={"day": today.isoformat()})
        self.assertEqual(response.status_code, 200, response.text)
        tasks = response.json()
        self.assertEqual(sum(item["planner_origin"] == "remediation" for item in tasks), 2)
        self.assertIn("今天原定新课", [item["title"] for item in tasks])
        self.assertEqual([item["title"] for item in tasks[:2]], ["补学遗留0", "补学遗留1"])
        async with self.factory() as db:
            self.assertEqual(len((await db.scalars(select(Task).where(
                Task.goal_id == self.goals[0], Task.planner_origin == "remediation"))).all()), 5)

    async def test_objective_retest_is_delayed_and_evidence_scoped(self):
        self.uid = self.user_ids[0]
        await self.set_policy()
        planned = (await self.client.post(
            f"/api/learning/outcomes/evaluations/{self.evaluations[0]}/remediate", json={})).json()
        rid = planned["retest"]["id"]
        early = await self.client.post(f"/api/learning/outcomes/retests/{rid}/answer",
                                       json={"answer_text": "B", "without_hints": True})
        self.assertEqual(early.status_code, 409)
        async with self.factory.begin() as db:
            row = await db.get(OutcomeRetest, rid)
            row.due_date = date.today() - timedelta(days=1)
        still_pending = await self.client.post(f"/api/learning/outcomes/retests/{rid}/answer",
            json={"answer_text": "B", "without_hints": True})
        self.assertEqual(still_pending.status_code, 409)
        async with self.factory.begin() as db:
            remedials = (await db.scalars(select(Task).where(Task.planner_origin == "remediation"))).all()
            for remedial in remedials:
                remedial.status = "completed"
                remedial.completed_at = datetime.utcnow() - timedelta(days=5)
        earned = await self.client.post(f"/api/learning/outcomes/retests/{rid}/answer",
                                        json={"answer_text": "B", "without_hints": True})
        self.assertEqual(earned.status_code, 200, earned.text)
        self.assertEqual(earned.json()["status"], "passed")
        self.assertEqual(earned.json()["mastery_status"], "goal_assessment_verified")
        repeat = await self.client.post(f"/api/learning/outcomes/retests/{rid}/answer",
                                        json={"answer_text": "B", "without_hints": True})
        self.assertEqual(repeat.status_code, 200)
        overwrite = await self.client.post(f"/api/learning/outcomes/retests/{rid}/answer",
                                          json={"answer_text": "A", "without_hints": True})
        self.assertEqual(overwrite.status_code, 409)
        self.uid = self.user_ids[1]
        denied = await self.client.post(f"/api/learning/outcomes/retests/{rid}/answer",
                                        json={"answer_text": "B", "without_hints": True})
        self.assertEqual(denied.status_code, 404)

    async def test_no_interview_assumption_without_source_and_no_fake_mastery(self):
        self.uid = self.user_ids[1]
        assert (await self.set_policy(goal_id=self.goals[1], source_material_id=None, mode="practice")).status_code == 200
        scheduled = await self.client.post(
            f"/api/learning/outcomes/evaluations/{self.evaluations[1]}/remediate", json={})
        self.assertEqual(scheduled.status_code, 200, scheduled.text)
        retest = scheduled.json()["retest"]
        self.assertEqual(retest["mode"], "practice")
        self.assertEqual(retest["status"], "needs_question")
        self.assertEqual(retest["mastery_status"], "source_required")
        rid = retest["id"]
        async with self.factory.begin() as db:
            row = await db.get(OutcomeRetest, rid)
            row.due_date = date.today() - timedelta(days=1)
            remedials = (await db.scalars(select(Task).where(Task.goal_id == self.goals[1],
                Task.planner_origin == "remediation"))).all()
            for remedial in remedials:
                remedial.status = "completed"
                remedial.completed_at = datetime.utcnow() - timedelta(days=5)
        subjective = await self.client.post(f"/api/learning/outcomes/retests/{rid}/answer",
            json={"question_text": "请用另一段独立编写的程序验证你自己的假设是否成立",
                  "answer_text": "我独立实现了测试代码", "without_hints": True})
        self.assertEqual(subjective.status_code, 200, subjective.text)
        self.assertEqual(subjective.json()["status"], "awaiting_review")
        self.assertEqual(subjective.json()["mastery_status"], "retest_pending")
        self.assertEqual(subjective.json()["evidence_quality"], "unverified")


    async def test_wrong_past_paper_retest_does_not_create_false_mastery(self):
        """A 0-point real exam retest must remain weak even after all remediation."""
        self.uid = self.user_ids[0]
        self.assertEqual((await self.set_policy()).status_code, 200)
        started = await self.client.post(
            f"/api/learning/outcomes/evaluations/{self.evaluations[0]}/remediate", json={})
        self.assertEqual(started.status_code, 200, started.text)
        rid = started.json()["retest"]["id"]
        async with self.factory.begin() as db:
            record = await db.get(OutcomeRetest, rid)
            record.due_date = date.today() - timedelta(days=1)
            for task in (await db.scalars(select(Task).where(
                Task.goal_id == self.goals[0], Task.planner_origin == "remediation"))).all():
                task.status = "completed"
                task.completed_at = datetime.utcnow() - timedelta(days=5)
        wrong = await self.client.post(
            f"/api/learning/outcomes/retests/{rid}/answer",
            json={"answer_text": "C", "without_hints": True})
        self.assertEqual(wrong.status_code, 200, wrong.text)
        self.assertEqual(wrong.json()["response_score"], 0)
        self.assertEqual(wrong.json()["status"], "failed")
        self.assertEqual(wrong.json()["mastery_status"], "needs_more_practice")
        overwritten = await self.client.post(
            f"/api/learning/outcomes/retests/{rid}/answer",
            json={"answer_text": "B", "without_hints": True})
        self.assertEqual(overwritten.status_code, 409)

    async def test_correct_answer_with_hints_still_requires_independent_review(self):
        """A copied correct exam answer is not an objective independent pass."""
        self.uid = self.user_ids[0]
        self.assertEqual((await self.set_policy()).status_code, 200)
        started = await self.client.post(
            f"/api/learning/outcomes/evaluations/{self.evaluations[0]}/remediate", json={})
        rid = started.json()["retest"]["id"]
        async with self.factory.begin() as db:
            record = await db.get(OutcomeRetest, rid)
            record.due_date = date.today() - timedelta(days=1)
            for task in (await db.scalars(select(Task).where(
                Task.goal_id == self.goals[0], Task.planner_origin == "remediation"))).all():
                task.status = "completed"
                task.completed_at = datetime.utcnow() - timedelta(days=5)
        result = await self.client.post(f"/api/learning/outcomes/retests/{rid}/answer",
                                        json={"answer_text": "B", "without_hints": False})
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["status"], "awaiting_review")
        self.assertEqual(result.json()["mastery_status"], "retest_pending")
        self.assertIsNone(result.json()["response_score"])

    async def test_old_ai_grade_cannot_be_recycled_for_new_practice_retest(self):
        """Even matching answer text/score is not evidence if it predates the retest."""
        self.uid = self.user_ids[1]
        policy = await self.set_policy(
            goal_id=self.goals[1], source_material_id=None, mode="practice")
        self.assertEqual(policy.status_code, 200)
        prepared = await self.client.post(
            f"/api/learning/outcomes/evaluations/{self.evaluations[1]}/remediate", json={})
        self.assertEqual(prepared.status_code, 200, prepared.text)
        rid = prepared.json()["retest"]["id"]
        reply = "我提交了一个有可复现实验的代码文件"
        async with self.factory.begin() as db:
            record = await db.get(OutcomeRetest, rid)
            record.due_date = date.today() - timedelta(days=1)
            for task in (await db.scalars(select(Task).where(
                Task.goal_id == self.goals[1], Task.planner_origin == "remediation"))).all():
                task.status = "completed"
                task.completed_at = datetime.utcnow() - timedelta(days=5)
            stale = OutputEvaluation(
                user_id=self.user_ids[1], task_id=self.tasks[1],
                output_text=reply, score=100, verdict="通过", passed=True,
                completed_task=False, rubric="stale practice evaluation",
                strengths="[]", gaps="[]", next_actions="[]",
                created_at=datetime.utcnow() - timedelta(hours=1),
            )
            db.add(stale)
            await db.flush()
            stale_id = stale.id
        answered = await self.client.post(
            f"/api/learning/outcomes/retests/{rid}/answer",
            json={
                "question_text": "请重新搭建一个最小可运行的 Agent 并独立处理工具报错",
                "answer_text": reply, "without_hints": True,
            })
        self.assertEqual(answered.status_code, 200, answered.text)
        self.assertEqual(answered.json()["status"], "awaiting_review")
        recycled = await self.client.post(
            f"/api/learning/outcomes/retests/{rid}/review",
            json={"evaluation_id": stale_id})
        self.assertEqual(recycled.status_code, 409, recycled.text)
        async with self.factory.begin() as db:
            fresh = OutputEvaluation(
                user_id=self.user_ids[1], task_id=self.tasks[1],
                output_text=reply, score=92, verdict="通过", passed=True,
                completed_task=False, rubric="post-retest practice review",
                strengths="[]", gaps="[]", next_actions="[]",
                created_at=datetime.utcnow() + timedelta(seconds=3),
            )
            db.add(fresh)
            await db.flush()
            fresh_id = fresh.id
        reviewed = await self.client.post(
            f"/api/learning/outcomes/retests/{rid}/review",
            json={"evaluation_id": fresh_id})
        self.assertEqual(reviewed.status_code, 200, reviewed.text)
        self.assertEqual(reviewed.json()["status"], "passed")
        self.assertEqual(reviewed.json()["evidence_quality"], "ai_assessed")
        self.assertEqual(
            reviewed.json()["mastery_status"], "provisional_needs_independent_evidence",
            "A good AI score is not engineering proof",
        )

    async def test_ready_only_retests_not_truncated_by_100_old_passed_rows(self):
        self.uid = self.user_ids[1]
        today = date.today()
        async with self.factory.begin() as db:
            evals = [
                OutputEvaluation(
                    user_id=self.user_ids[1], task_id=self.tasks[1],
                    output_text=f"baseline #{i}", score=40, verdict="待加强", passed=False,
                    completed_task=False, rubric="baseline", strengths="[]", gaps="[]", next_actions="[]",
                )
                for i in range(107)
            ]
            db.add_all(evals)
            await db.flush()
            for i in range(105):
                db.add(OutcomeRetest(
                    user_id=self.user_ids[1], goal_id=self.goals[1],
                    task_id=self.tasks[1], evaluation_id=evals[i].id,
                    mode="practice", due_date=today - timedelta(days=120 - i),
                    status="passed", question_text=f"old passed #{i}",
                ))
            # 106th: scheduled but remediation still pending -> must NOT be returned
            blocked_eval = evals[105]
            db.add(Task(
                goal_id=self.goals[1], title="uncompleted remediation",
                status="pending", planner_origin="remediation",
                planning_idempotency_key=f"remediation:{blocked_eval.id}:0",
                parent_task_id=self.tasks[1],
            ))
            db.add(OutcomeRetest(
                user_id=self.user_ids[1], goal_id=self.goals[1],
                task_id=self.tasks[1], evaluation_id=blocked_eval.id,
                mode="practice", due_date=today - timedelta(days=2),
                status="scheduled", question_text="blocked retest",
            ))
            # 107th: remediation completed & due -> MUST be returned even after 105 old rows
            ready_eval = evals[106]
            db.add(Task(
                goal_id=self.goals[1], title="completed remediation",
                status="completed", planner_origin="remediation",
                planning_idempotency_key=f"remediation:{ready_eval.id}:0",
                parent_task_id=self.tasks[1],
                completed_at=datetime.utcnow() - timedelta(days=3),
            ))
            ready_retest = OutcomeRetest(
                user_id=self.user_ids[1], goal_id=self.goals[1],
                task_id=self.tasks[1], evaluation_id=ready_eval.id,
                mode="practice", due_date=today - timedelta(days=1),
                status="scheduled", question_text="107th due ready retest",
            )
            db.add(ready_retest)
            await db.flush()
            ready_id = ready_retest.id

        resp = await self.client.get("/api/learning/outcomes/retests?ready_only=true&limit=2")
        self.assertEqual(resp.status_code, 200, resp.text)
        ids = [r["id"] for r in resp.json()["retests"]]
        self.assertEqual(ids, [ready_id])
        exact = await self.client.get(f"/api/learning/outcomes/retests?retest_id={ready_id}&limit=1")
        self.assertEqual([item["id"] for item in exact.json()["retests"]], [ready_id])
        missing = await self.client.get("/api/learning/outcomes/retests?retest_id=2147483647")
        self.assertEqual(missing.json()["retests"], [])

if __name__ == "__main__":
    unittest.main()
