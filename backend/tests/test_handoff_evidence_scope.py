"""M02/A07: evidence belongs to an owned scope and to one local study day."""
from datetime import datetime, timedelta
import unittest

from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.database import Base
from app.models.anki import AnkiCard
from app.models.chat import ChatConversation, ChatMessage
from app.models.goal import Goal, Task
from app.models.material import Chapter, ChapterLearningState, Material
from app.models.memory import ConversationSummary
from app.models.outcome import GoalOutcomePolicy
from app.models.progress import OutputEvaluation
from app.models.question import Question, WrongQuestion
from app.models.session import StudySession
from app.models.user import User
from app.services.learning_handoff_service import (
    HandoffError, _build_heuristic_handoff, _collect_daily_study_evidence, day_bounds, resolve_handoff_scope,
)


NOW = datetime(2026, 12, 12, 8)


class HandoffEvidenceScopeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        self.addAsyncCleanup(engine.dispose)
        models = (User, Material, Chapter, ChapterLearningState, ChatConversation, ChatMessage, GoalOutcomePolicy,
                  ConversationSummary, Goal, Task, StudySession, OutputEvaluation, AnkiCard, Question, WrongQuestion)
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all, tables=[m.__table__ for m in models])
        self.db = AsyncSession(engine, expire_on_commit=False)
        self.addAsyncCleanup(self.db.close)
        for uid in (1, 2):
            self.db.add(User(id=uid, username=f"u{uid}", email=f"u{uid}@example.org", hashed_password="h"))
        for mid, uid, name in ((1, 1, "A/sub/book"), (2, 1, "AB/book"), (3, 2, "A/sub/book"), (4, 1, "free")):
            self.db.add(Material(id=mid, user_id=uid, title=name))
            self.db.add(Chapter(id=mid, material_id=mid, title=f"chapter {mid}"))
        self.db.add_all([
            Goal(id=1, user_id=1, title="folder", folder_path="A", updated_at=NOW),
            Goal(id=2, user_id=1, title="direct", material_id=2, updated_at=NOW + timedelta(minutes=1)),
            Goal(id=3, user_id=2, title="foreign", material_id=3),
            ChatConversation(id=1, user_id=1, title="first", chapter_id=1, updated_at=NOW),
            ChatConversation(id=2, user_id=1, title="second", material_id=2, updated_at=NOW),
            ChatConversation(id=3, user_id=2, title="foreign", chapter_id=3, updated_at=NOW),
        ])
        await self.db.flush()

    async def collect(self, now=NOW, **scope):
        await self.db.flush()
        goal, cid = await resolve_handoff_scope(self.db, 1, **scope)
        _, start, end = await day_bounds(self.db, 1, "Asia/Shanghai", now)
        return await _collect_daily_study_evidence(
            self.db, 1, goal=goal, conversation_id=cid, start=start, end=end,
        )

    async def test_explicit_scope_rejects_foreign_archived_paused_and_contradictory_links(self):
        self.db.add_all([
            ChatConversation(id=4, user_id=1, chapter_id=3),
            ChatConversation(id=5, user_id=1, material_id=1, chapter_id=2),
            ChatConversation(id=6, user_id=1, is_archived=True),
            Goal(id=4, user_id=1, status="paused", material_id=1, title="paused"),
        ])
        await self.db.flush()
        for scope in ([{"conversation_id": i} for i in (3, 4, 5, 6, 99)] + [{"goal_id": 3}, {"goal_id": 4}]):
            with self.subTest(scope=scope), self.assertRaises(HandoffError) as error:
                await resolve_handoff_scope(self.db, 1, **scope)
            self.assertEqual(error.exception.status, 404)
        with self.assertRaises(HandoffError) as error:
            await resolve_handoff_scope(self.db, 1, goal_id=2, conversation_id=1)
        self.assertEqual(error.exception.status, 422)
        self.assertEqual((await self.collect(goal_id=1, conversation_id=1))["material_title"], "A/sub/book")

    async def test_default_uses_latest_study_turn_and_ambiguous_material_is_independent(self):
        later = NOW + timedelta(minutes=5)
        self.db.add_all([
            ChatMessage(conversation_id=1, role="user", content="why?", created_at=later),
            ChatConversation(id=4, user_id=1, title="新对话", updated_at=later),
            ChatConversation(id=5, user_id=1, title="archived", is_archived=True, updated_at=later),
            ChatConversation(id=6, user_id=1, title="generated", updated_at=later),
            ChatMessage(conversation_id=6, role="assistant", content="hello", created_at=later),
        ])
        evidence = await self.collect()
        self.assertEqual((evidence["goal_title"], evidence["continue_route"]), ("folder", "/conversations/1"))
        self.assertEqual((await self.collect(conversation_id=2))["goal_title"], "direct")
        self.db.add(Goal(id=4, user_id=1, title="overlap", material_id=1))
        self.assertIsNone((await self.collect())["goal_title"])
        for gid in (1, 4):
            self.assertFalse((await self.collect(goal_id=gid))["has_today_activity"])

    async def test_unbound_conversation_does_not_inherit_the_only_active_goal(self):
        self.db.add(Goal(id=4, user_id=2, title="no materials"))
        (await self.db.get(Goal, 3)).status = "paused"
        (await self.db.get(ChatConversation, 3)).is_archived = True
        await self.db.flush()
        goal, cid = await resolve_handoff_scope(self.db, 2)
        self.assertEqual((goal.id, cid), (4, None))
        self.db.add(ChatConversation(id=4, user_id=2, title="unbound", updated_at=NOW))
        await self.db.flush()
        self.assertEqual(await resolve_handoff_scope(self.db, 2), (None, 4))
        self.assertEqual(await resolve_handoff_scope(self.db, 2, conversation_id=4), (None, 4))
        with self.assertRaises(HandoffError):
            await resolve_handoff_scope(self.db, 2, goal_id=4, conversation_id=4)

    def add_captures(self, key, chapter, source, uid=1):
        self.db.add_all([
            AnkiCard(id=key, user_id=uid, front=f"front {key}", back="back", chapter_id=chapter,
                     source_conversation_id=source, created_at=NOW, last_quality=5),
            Question(id=key, user_id=uid, chapter_id=chapter, content="?"),
            WrongQuestion(id=key, user_id=uid, question_id=key, source_conversation_id=source,
                          knowledge_point=f"gap {key}", last_wrong_at=NOW),
        ])

    async def test_goal_filters_before_limits_and_unverified_scores_remain_pending(self):
        for key, uid in ((1, 1), (2, 1), (3, 2)):
            self.add_captures(key, key, key, uid)
            self.db.add_all([
                Task(id=key, goal_id=key, title=f"task {key}"),
                StudySession(id=key, user_id=uid, task_id=key, summary=f"session {key}", ended_at=NOW),
                OutputEvaluation(id=key, user_id=uid, task_id=key, score=100, passed=True, created_at=NOW),
                ChapterLearningState(user_id=uid, chapter_id=key, current_stop_point=f"stop {key}",
                                     mastered_points=["self-rated"], updated_at=NOW,
                                     unresolved_confusions=[{"topic": "foreign", "conversation_id": 3}]),
            ])
        self.add_captures(4, 1, None)
        self.add_captures(5, 2, 1)
        self.add_captures(6, 1, 2)
        self.db.add_all([
            Task(id=4, goal_id=1, chapter_id=2, title="conflict", planned_date=NOW.date()),
            StudySession(id=4, user_id=1, task_id=1, chapter_id=2, ended_at=NOW),
            OutputEvaluation(id=4, user_id=1, task_id=1, material_id=2, created_at=NOW),
        ])
        for key in range(7, 12):
            self.db.add(ChatConversation(id=key, user_id=1, title="other", chapter_id=2, updated_at=NOW))
            self.add_captures(key, 2, key)
        evidence = await self.collect(goal_id=1)
        for field, expected in (("conversations", [1]), ("sessions", [1]), ("evaluations", [1]),
                                ("cards", [4, 1]), ("wrong_questions", [4, 1])):
            self.assertEqual([item["id"] for item in evidence[field]], expected, field)
        self.assertEqual(evidence["next_task_title"], "task 1")
        self.assertEqual(evidence["chapter_state"]["stop_point"], "stop 1")
        self.assertEqual(evidence["chapter_state"]["confusions"], [])
        self.assertEqual({(ref["kind"], ref["id"]) for ref in evidence["evidence_refs"]},
                         {("session", 1), ("evaluation", 1), ("anki_card", 4), ("anki_card", 1)})
        draft = _build_heuristic_handoff(evidence)
        self.assertNotIn("self-rated", draft["completed"])
        self.assertIn("task 1", draft["pending_verification"])

    async def test_goal_free_scope_excludes_sibling_conversation_and_retracts_evidence(self):
        self.db.add_all([
            ChatConversation(id=4, user_id=1, title="free", chapter_id=4, updated_at=NOW),
            ChatConversation(id=5, user_id=1, title="sibling", chapter_id=4, updated_at=NOW),
            ChapterLearningState(user_id=1, chapter_id=4, current_stop_point="sibling", last_conversation_id=5,
                                 updated_at=NOW),
            Task(id=4, goal_id=1, title="unrelated"),
            StudySession(id=4, user_id=1, task_id=4, ended_at=NOW),
            OutputEvaluation(id=4, user_id=1, task_id=4, created_at=NOW),
        ])
        for key, source in ((4, 4), (5, 5), (6, None)):
            self.add_captures(key, 4, source)
        evidence = await self.collect(conversation_id=4)
        for field in ("conversations", "cards", "wrong_questions"):
            self.assertEqual([item["id"] for item in evidence[field]], [4])
        for field in ("chapter_state", "goal_title", "next_task_title", "sessions", "evaluations"):
            self.assertFalse(evidence[field])
        for model in (AnkiCard, WrongQuestion):
            (await self.db.get(model, 4)).retracted_at = NOW
        after = await self.collect(conversation_id=4)
        self.assertNotEqual(after["evidence_hash"], evidence["evidence_hash"])
        self.assertFalse(after["cards"] or after["wrong_questions"] or after["evidence_refs"])

    async def test_local_midnight_old_stop_is_only_a_resume_pointer_and_archive_invalidates_it(self):
        midnight = datetime(2026, 12, 12, 16)
        self.db.add_all([
            ChatMessage(conversation_id=1, role="user", content="study", created_at=NOW),
            ChapterLearningState(user_id=1, chapter_id=1, last_conversation_id=1, updated_at=NOW,
                                 current_stop_point="resume"),
        ])
        (await self.db.get(ChatConversation, 1)).updated_at = midnight
        self.assertTrue((await self.collect(conversation_id=1))["has_today_activity"])
        after = await self.collect(midnight, conversation_id=1)
        self.assertFalse(after["has_today_activity"])
        self.assertEqual(after["continue_route"], "/conversations/1")
        self.assertEqual(after["chapter_state"]["stop_point"], "resume")
        self.assertEqual(_build_heuristic_handoff(after)["completed"], [])
        self.add_captures(1, 1, 1)
        (await self.db.get(ChatConversation, 1)).is_archived = True
        archived = await self.collect(goal_id=1)
        self.assertFalse(archived["has_today_activity"])
        self.assertNotEqual(archived["continue_route"], "/conversations/1")

    async def test_goal_only_snapshot_resumes_yesterdays_conversation_without_claiming_progress(self):
        midnight = datetime(2026, 12, 12, 16)
        self.db.add(ConversationSummary(user_id=1, conversation_id=2, summary="yesterday", last_message_at=NOW))
        (await self.db.get(ChatConversation, 2)).updated_at = midnight
        after = await self.collect(midnight, goal_id=2)
        self.assertEqual(after["continue_route"], "/conversations/2")
        self.assertFalse(after["has_today_activity"])
        self.assertEqual(after["conversations"], [])
        self.db.add(ChatMessage(conversation_id=2, role="user", content="new turn", created_at=midnight))
        fresh = await self.collect(midnight, goal_id=2)
        self.assertTrue(fresh["has_today_activity"])
        self.assertEqual(fresh["conversations"][0]["summary"], "")

    async def test_fingerprint_tracks_in_place_changes_but_ignores_other_goals(self):
        summary = ConversationSummary(user_id=1, conversation_id=1, summary="topic")
        task = Task(id=1, goal_id=1, title="first task")
        self.db.add_all([summary, task])
        self.add_captures(1, 1, 1)
        previous = await self.collect(goal_id=1)
        self.add_captures(2, 2, 2)
        self.assertEqual(previous["evidence_hash"], (await self.collect(goal_id=1))["evidence_hash"])
        for row, field in ((summary, "open_questions"), (summary, "confusions"), (task, "title"),
                           (await self.db.get(AnkiCard, 1), "front"),
                           (await self.db.get(WrongQuestion, 1), "knowledge_point")):
            setattr(row, field, "changed")
            current = await self.collect(goal_id=1)
            self.assertNotEqual(previous["evidence_hash"], current["evidence_hash"], field)
            previous = current
