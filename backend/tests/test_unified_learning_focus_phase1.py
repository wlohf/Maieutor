"""Phase 1: one read-only decision, lifecycle stop loss and tenant boundaries."""
import json
from uuid import uuid4
from datetime import timedelta

import pytest
from sqlalchemy import event, select
from test_external_connector_migration import isolated_database_url, migrated_database, migrated_database_url  # noqa: F401
from test_first_party_outcome_loop import site, bank, clock, verified_failure, finish_remediation  # noqa: F401
from test_learning_handoffs import CARD
from test_proactive_coach_v2 import policy

from app.models.coach import CoachNudge
from app.models.chat import ChatConversation, ChatMessage
from app.models.anki import AnkiCard
from app.models.material import Chapter, ChapterLearningState, Material
from app.models.concept import Concept, ConceptEdge
from app.models.goal import Goal, Task
from app.models.learning_event import LearningEvent
from app.models.outcome import OutcomeRetest
from app.models.progress import OutputEvaluation
from app.models.question import ReviewSchedule
from app.models.session import StudySession
from app.schemas.learning_handoff import HandoffSave
from app.services.learning_focus_service import resolve_learning_focus, LearningScopeNotFound
from app.services.learning_handoff_service import save_handoff
from app.services.handoff_refinement import apply_chat_instruction, prepare_handoff
from app.services.learning_session_context import build_learning_session_context
from app.services.mcp_today_brief_service import get_today_brief, MAX_CARD_CHARS
from app.services.today_primary_action_service import resolve_today_primary_action
from app.services.coach_proactive_judgement import additional_rule_candidates
from app.services.coach_proactivity_service import proactive_policy_context
from app.services.outcome_service import retest_readiness
from app.services.rolling_study_service import rolling_study_brief
from app.utils.utc import utc_now_db

pytestmark = pytest.mark.asyncio


async def test_empty_goal_never_borrows_another_goals_due_items_or_opening(site, bank):
    """C01: an empty material scope and an unrestricted account are different."""
    now = utc_now_db()
    async with site.sessions.begin() as db:
        folder = Goal(user_id=1, title="French", folder_path="French")
        empty = Goal(user_id=1, title="No materials")
        db.add_all([folder, empty, Material(user_id=2, title="French/Book")])
        card = AnkiCard(user_id=1, chapter_id=bank.chapter_id, front="Python only", back="B",
                        due_at=now - timedelta(hours=1))
        db.add_all([card, ReviewSchedule(user_id=1, item_type="chapter", item_id=bank.chapter_id,
                                         scheduled_date=now),
                    OutputEvaluation(user_id=1, task_id=bank.task_id, score=20, passed=False,
                                     gaps=json.dumps(["Python only"]), created_at=now,
                                     concept_results=[{"concept_id": bank.concept_id}])])
    async with site.sessions() as db:
        for goal in (folder, empty):
            focus = await resolve_learning_focus(db, 1, goal_id=goal.id, now=now)
            action = focus["primary_focus"]
            assert action["kind"] == "choose_practice"
            assert action["route"] == f"/roadmap?view=goal:{goal.id}"
            assert focus["counts"]["total_due"] == 0
            assert focus["starter_hooks"] == []
            assert focus["rolling_brief"]["budget"]["review_minutes"] == 0
            fresh = await rolling_study_brief(db, 1, primary=action, now=now)
            assert fresh["budget"]["review_minutes"] == 0
            for topic in ("接着学", "法语发音"):
                context = await build_learning_session_context(db, 1, goal_id=goal.id, topic=topic, now=now)
                assert context["due_reviews"] == {"count": 0, "scope": "goal"}
                assert context["recommended_next_step"]["kind"] == "choose_practice"
        with pytest.raises(LearningScopeNotFound):
            await resolve_learning_focus(db, 2, goal_id=folder.id, now=now)
        own = await resolve_learning_focus(db, 1, goal_id=bank.goal_id, now=now)
        assert own["counts"]["total_due"] == 2
        assert own["rolling_brief"]["budget"]["review_minutes"] == 4
        assert own["starter_hooks"][0]["concept_id"] == bank.concept_id

    async with site.sessions.begin() as db:
        for gid in (folder.id, empty.id, bank.goal_id):
            (await db.get(Goal, gid)).status = "paused"
    async with site.sessions() as db:
        account = await resolve_today_primary_action(db, 1, now=now)
        assert account["counts"]["total_due"] == 2
        assert account["primary_action"]["route"] == f"/anki?start=1&card_id={card.id}"


async def test_folder_scope_counts_only_its_own_matching_materials(site, bank):
    now = utc_now_db()
    async with site.sessions.begin() as db:
        goal = Goal(user_id=1, title="French", folder_path="French")
        material = Material(user_id=1, title="French/sub/Book")
        db.add_all([goal, material, Material(user_id=2, title=material.title)])
        await db.flush()
        chapter = Chapter(material_id=material.id, title="Python conversion")
        db.add(chapter)
        await db.flush()
        card = AnkiCard(user_id=1, chapter_id=chapter.id, front="French only", back="answer", due_at=now)
        db.add_all([card, AnkiCard(user_id=1, chapter_id=bank.chapter_id, front="Python only",
                                  back="answer", due_at=now - timedelta(days=1)),
                    AnkiCard(user_id=1, front="Unbound", back="answer", due_at=now - timedelta(days=2))])
    async with site.sessions() as db:
        focus = await resolve_learning_focus(db, 1, goal_id=goal.id, now=now)
        assert focus["counts"]["total_due"] == 1
        assert focus["primary_focus"]["card_id"] == card.id


async def test_unbound_handoff_beats_unrelated_first_chapter_everywhere(site):
    now = utc_now_db()
    async with site.sessions.begin() as db:
        book = Material(user_id=1, title="Other material")
        db.add(book)
        await db.flush()
        db.add(Chapter(material_id=book.id, title="Unrelated first chapter"))
        db.add(ChatConversation(id=77, user_id=1, title="My actual question", updated_at=now))
    card = (await site.request("GET", "/api/learning/handoffs/auto")).json()
    async with site.sessions() as db:
        today = (await resolve_today_primary_action(db, 1))["primary_action"]
        coach = (await resolve_learning_focus(db, 1))["primary_focus"]
        mcp = (await get_today_brief(db, 1))["primary_focus"]
        context = await build_learning_session_context(db, 1)
        assert today["route"] == card["continue_route"] == coach["route"] == mcp["route"] == "/conversations/77"
        assert context["action_id"] == coach["action_id"] == today["meta"]["action_id"] == card["action_id"]
        assert context["recommended_next_step"]["kind"] == "resume_handoff"
        assert context["teaching_resume"]["next_step"] == card["handoff"]["next_step"]
    body = {"action_id": card["action_id"], "request_id": str(uuid4())}
    for _ in range(2):
        started = await site.request("POST", "/api/today/primary-action/start", json=body)
        assert started.json() == {"recorded": True}
    assert (await site.request("POST", "/api/today/primary-action/start", json=body, user_id=2)).json() == {"recorded": False}
    async with site.sessions() as db:
        launches = (await db.scalars(select(LearningEvent).where(LearningEvent.event_type == "learning.action_started"))).all()
        assert len(launches) == 1
    assert launches[0].event_data == {"action_id": card["action_id"], "target_type": "conversation", "target_id": 77}


async def test_long_return_keeps_position_without_replaying_expired_instructions(site, clock):
    now = clock.now()
    async with site.sessions.begin() as db:
        book = Material(user_id=1, title="Other material")
        db.add(book)
        await db.flush()
        chapter = Chapter(material_id=book.id, title="Unrelated first chapter")
        db.add_all([chapter, ChatConversation(id=77, user_id=1, title="Dot product", updated_at=now)])
        await db.flush()
        db.add(ChatMessage(conversation_id=77, role="user", content="Explain dot product", created_at=now))
        await db.flush()
        handoff = await prepare_handoff(db, 1, conversation_id=77, now=now)
        await apply_chat_instruction(db, 1, handoff, "明天先做旧项目", now=now)
    async with site.sessions() as db:
        for days in (1, 3, 4, 7, 30):
            later = now + timedelta(days=days)
            ctx = await build_learning_session_context(db, 1, topic="接着学", now=later)
            assert ctx["action_route"] == "/conversations/77"
            if days > 3:
                assert "旧项目" not in json.dumps(ctx, ensure_ascii=False)
                assert "teaching_resume" not in ctx
                assert "Dot product" in ctx["lesson_plan"]["focus"]
    async with site.sessions.begin() as db:
        db.add(ChapterLearningState(user_id=1, chapter_id=chapter.id, current_stop_point="New stop",
                                    updated_at=now + timedelta(days=5)))
    async with site.sessions.begin() as db:
        later = now + timedelta(days=7)
        action = (await resolve_today_primary_action(db, 1, now=later))["primary_action"]
        assert action["meta"]["chapter_id"] == chapter.id
        explicit = await build_learning_session_context(db, 1, conversation_id=77, topic="接着学", now=later)
        assert explicit["action_route"] == "/conversations/77"
        (await db.get(ChatConversation, 77)).is_archived = True
    async with site.sessions() as db:
        with pytest.raises(LearningScopeNotFound):
            await build_learning_session_context(db, 1, conversation_id=77, topic="接着学", now=later)
        assert (await resolve_today_primary_action(db, 1, now=later))["primary_action"]["meta"]["chapter_id"] == chapter.id


async def test_incidental_chat_cannot_displace_blocking_work_but_can_resume_in_place(site, bank, clock):
    first = await verified_failure(site, bank)
    plan = await site.remediate(first["evaluation_id"])
    rid = plan["retest"]["id"]
    now = clock.now()
    async with site.sessions.begin() as db:
        db.add(ChatConversation(id=99, user_id=1, title="Weekend", updated_at=now))
        await db.flush()
        db.add_all([ChatMessage(conversation_id=99, role="user", content="周末去哪玩？", created_at=now),
                    ChatMessage(conversation_id=99, role="assistant", content="去公园吧。", created_at=now)])
        await db.flush()
        await prepare_handoff(db, 1, conversation_id=99, now=now)
    async with site.sessions() as db:
        today = await resolve_today_primary_action(db, 1, now=now)
        assert today["primary_action"]["meta"]["reason_code"] == "complete_remediation"
    await finish_remediation(site, plan)
    clock.advance(3)
    async with site.sessions.begin() as db:
        db.add(ChatMessage(conversation_id=99, role="user", content="周末还可以去哪玩？", created_at=clock.now()))
        await db.flush()
        await prepare_handoff(db, 1, conversation_id=99, now=clock.now())
    async with site.sessions() as db:
        now = clock.now()
        today = await resolve_today_primary_action(db, 1, now=now)
        scoped = await resolve_learning_focus(db, 1, goal_id=bank.goal_id, now=now)
        assert today["primary_action"]["meta"]["retest_id"] == rid
        assert scoped["primary_focus"]["action_id"] == today["primary_action"]["meta"]["action_id"]
        for message in ("接着学", "周末还可以去哪玩？"):
            local = await build_learning_session_context(db, 1, conversation_id=99, topic=message, now=now)
            assert local["goal_summary"] is None and local["retest"] is None
            if message == "接着学":
                assert local["action_route"] == "/conversations/99"
            else:
                assert local["recommended_next_step"] == {"kind": "answer_question"}
            assert "Python conversion" not in json.dumps(local)
        with pytest.raises(LearningScopeNotFound):
            await build_learning_session_context(db, 2, conversation_id=99, topic="接着学", now=now)
    async with site.sessions.begin() as db:
        (await db.get(OutcomeRetest, rid)).status = "failed"
    async with site.sessions() as db:
        assert (await resolve_learning_focus(db, 1, now=now))["primary_focus"]["kind"] == "review_failed_retest"


async def test_unbound_study_is_a_candidate_but_single_lookup_is_not_a_goal_switch(site, bank):
    now = utc_now_db()
    async with site.sessions.begin() as db:
        db.add(ChatConversation(id=99, user_id=1, title="Language", updated_at=now))
        await db.flush()
        db.add(ChatMessage(conversation_id=99, role="user", content="查一个词", created_at=now))
        await db.flush()
        await prepare_handoff(db, 1, conversation_id=99, now=now)
    async with site.sessions() as db:
        assert (await resolve_learning_focus(db, 1, now=now))["primary_focus"]["task_id"] == bank.task_id
    later = now + timedelta(minutes=1)
    async with site.sessions.begin() as db:
        db.add_all([ChatMessage(conversation_id=99, role="assistant", content="试着造句。", created_at=now),
                    ChatMessage(conversation_id=99, role="user", content="我再试一个句子。", created_at=later)])
        await db.flush()
        await prepare_handoff(db, 1, conversation_id=99, now=later)
    async with site.sessions() as db:
        focus = await resolve_learning_focus(db, 1, now=later)
        assert focus["primary_focus"]["route"] == "/conversations/99"
        assert focus["primary_focus"]["goal_id"] is None
        assert (await resolve_learning_focus(db, 1, goal_id=bank.goal_id, now=later))["primary_focus"]["task_id"] == bank.task_id


async def test_invalid_prefix_does_not_mask_live_review_and_card(site):
    now = utc_now_db()
    async with site.sessions.begin() as db:
        book = Material(user_id=1, title="Book")
        db.add(book)
        await db.flush()
        chapter = Chapter(material_id=book.id, title="Target")
        db.add(chapter)
        await db.flush()
        db.add_all([ReviewSchedule(user_id=1, item_type="question", item_id=i,
                                   scheduled_date=now - timedelta(days=1)) for i in range(1, 55)])
        valid = ReviewSchedule(user_id=1, item_type="chapter", item_id=chapter.id, scheduled_date=now)
        db.add_all([valid, AnkiCard(id=89, user_id=1, front="new card", back="answer", due_at=now),
                    AnkiCard(id=90, user_id=1, front="removed", back="answer", due_at=now, retracted_at=now)])
    async with site.sessions.begin() as db:
        today = await resolve_today_primary_action(db, 1, now=now)
        assert today["counts"] == {"due_reviews": 1, "due_anki": 1, "total_due": 2, "due_retests": 0}
        assert today["primary_action"]["route"] == f"/review?start=1&task_id={valid.id}"
        (await db.get(ReviewSchedule, valid.id)).status = "skipped"
    async with site.sessions() as db:
        today = await resolve_today_primary_action(db, 1, now=now)
        assert today["primary_action"]["route"] == "/anki?start=1&card_id=89"
        assert today["counts"]["total_due"] == 1


async def test_cross_day_handoff_and_retest_use_the_same_next_action(site, bank, clock):
    original = await verified_failure(site, bank)
    plan = await site.remediate(original["evaluation_id"])
    await finish_remediation(site, plan)
    clock.advance(3)
    async with site.sessions.begin() as db:
        await save_handoff(db, 1, HandoffSave(goal_id=bank.goal_id, card=CARD), now=clock.now() - timedelta(days=1))
    async with site.sessions() as db:
        focus = (await resolve_learning_focus(db, 1, now=clock.now()))["primary_focus"]
        action = (await resolve_today_primary_action(db, 1, now=clock.now()))["primary_action"]
        context = await build_learning_session_context(db, 1, now=clock.now())
        assert focus["kind"] == "take_retest"
        assert focus["retest_id"] == plan["retest"]["id"]
        assert context["action_id"] == action["meta"]["action_id"] == focus["action_id"]
        assert context["action_route"] == action["route"] == focus["route"]
        assert "question_text" not in context["retest"]
    rid = plan["retest"]["id"]
    answer = await site.request("POST", f"/api/learning/outcomes/retests/{rid}/answer",
                                json={"answer_text": "TypeError", "without_hints": True})
    assert answer.json()["status"] == "passed"
    async with site.sessions() as db:
        resumed = (await resolve_learning_focus(db, 1, now=clock.now()))["primary_focus"]
        assert resumed["kind"] == "resume_handoff" and resumed["reason"] == CARD["next_step"]
        assert resumed["action_id"] != focus["action_id"]


async def test_priority_realtime_and_handoff_cannot_override(site, bank):
    now = utc_now_db()
    async with site.sessions.begin() as db:
        await save_handoff(db, 1, HandoffSave(goal_id=bank.goal_id, card=CARD), now=now)
    async with site.sessions() as db:
        assert (await resolve_learning_focus(db, 1))["primary_focus"]["kind"] == "resume_handoff"
    first = await verified_failure(site, bank)
    remediate = await site.remediate(first["evaluation_id"])
    rid = remediate["retest"]["id"]
    async with site.sessions() as db:
        assert (await resolve_learning_focus(db, 1))["primary_focus"]["kind"] == "complete_remediation"
        assert (await build_learning_session_context(db, 1, goal_id=bank.goal_id))["recommended_next_step"]["kind"] == "complete_remediation"
    await finish_remediation(site, remediate)
    async with site.sessions.begin() as db:
        row = await db.get(OutcomeRetest, rid)
        row.due_date = now.date() - timedelta(days=1)
    async with site.sessions() as db:
        ready = await resolve_learning_focus(db, 1, now=now + timedelta(days=3))
        assert ready["primary_focus"]["kind"] in {"take_retest", "select_retest_question"}
        assert ready["primary_focus"]["route"] == f"/practice/{bank.task_id}?evaluation={first['evaluation_id']}&retest_id={rid}"
        candidates = await additional_rule_candidates(db, 1, now + timedelta(days=3), "UTC")
        candidate = next(c for c in candidates if c["kind"] == "retest_ready")
        assert candidate["payload"]["commitment_id"] == f"retest:{rid}"
    async with site.sessions.begin() as db:
        (await db.get(OutcomeRetest, rid)).status = "failed"
    async with site.sessions() as db:
        assert (await resolve_learning_focus(db, 1))["primary_focus"]["kind"] == "review_failed_retest"
        assert (await build_learning_session_context(db, 1, goal_id=bank.goal_id))["recommended_next_step"]["kind"] == "review_failed_retest"


async def test_api_mcp_same_focus_zero_writes_and_tenant_isolation(site, bank, migrated_database):
    first = await verified_failure(site, bank)
    await site.remediate(first["evaluation_id"])
    writes = []
    def capture(conn, cursor, statement, params, context, many):
        if statement.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")):
            writes.append(statement)
    event.listen(migrated_database.sync_engine, "before_cursor_execute", capture)
    try:
        async with site.sessions() as db:
            focus = await resolve_learning_focus(db, 1)
            brief = await get_today_brief(db, 1)
            assert brief["primary_focus"] == focus["primary_focus"]
            assert brief["friction_state"] == focus["friction"]["state"]
            assert len(brief["card"]) <= MAX_CARD_CHARS
            foreign = await resolve_learning_focus(db, 2)
            assert foreign["goal_summary"] is None and foreign["starter_hooks"] == []
            for kwargs in ({"goal_id": bank.goal_id}, {"task_id": bank.task_id}):
                with pytest.raises(LearningScopeNotFound):
                    await resolve_learning_focus(db, 2, **kwargs)
        response = await site.request("GET", "/api/coach/focus")
        assert response.status_code == 200
        assert response.json()["primary_focus"] == focus["primary_focus"]
        assert (await site.request("GET", f"/api/coach/focus?goal_id={bank.goal_id}", user_id=2)).status_code == 404
        assert writes == []
    finally:
        event.remove(migrated_database.sync_engine, "before_cursor_execute", capture)


async def test_hooks_two_distinct_slots_confirmed_evidence(site, bank):
    now = utc_now_db()
    async with site.sessions.begin() as db:
        c = Concept(user_id=1, name="直觉联结", name_normalized="link", review_status="confirmed")
        db.add(c)
        await db.flush()
        db.add(ConceptEdge(user_id=1, from_concept_id=bank.concept_id, to_concept_id=c.id,
                           edge_type="related_to", review_status="confirmed"))
        db.add(OutputEvaluation(user_id=1, task_id=bank.task_id, score=20, passed=False,
            gaps=json.dumps([f"{bank.concept_id} Python conversion 边界错误"]), created_at=now,
            concept_results=[{"concept_id": bank.concept_id}]))
    async with site.sessions() as db:
        hooks = (await resolve_learning_focus(db, 1, now=now))["starter_hooks"]
        assert [h["role"] for h in hooks] == ["check", "explore"]
        assert all(h["evidence_label"] and len(h["prompt_question"]) <= 140 for h in hooks)
        assert len({h["hook_id"] for h in hooks}) == 2
        assert (await resolve_learning_focus(db, 2))["starter_hooks"] == []


async def test_explicit_friction_stays_scoped_and_preserves_readiness(site, bank):
    first = await verified_failure(site, bank)
    outcome = await site.remediate(first["evaluation_id"])
    rid = outcome["retest"]["id"]
    now = utc_now_db()
    async with site.sessions.begin() as db:
        db.add(CoachNudge(id="focus-friction", user_id=1, skill_id="learning_priority",
            channel="agent_panel", priority="low", title="probe", body="probe", created_at=now,
            explainability={"proactive": {"goal_id": bank.goal_id, "commitment_id": f"retest:{rid}"}}))
        for i in range(2):
            db.add(LearningEvent(user_id=1, event_type="coach.nudge.feedback", source="coach",
                timestamp=now - timedelta(minutes=i), event_data={"nudge_id": "focus-friction", "outcome": "too_hard"}))
    async with site.sessions() as db:
        row = await db.get(OutcomeRetest, rid)
        before = await retest_readiness(db, row, today=now.date())
        focus = await resolve_learning_focus(db, 1, now=now)
        assert focus["friction"]["allow_one_minute_escape"]
        assert await retest_readiness(db, row, today=now.date()) == before
        assert not (await resolve_learning_focus(db, 2, now=now))["friction"]["allow_one_minute_escape"]


async def test_permanent_commitment_push_stop_and_silent_exclusion(site):
    now = utc_now_db()
    async with site.sessions.begin() as db:
        for i, channel in enumerate(["agent_panel", "desktop_notification", "silent_prep"]):
            db.add(CoachNudge(id=f"lifetime-{i}", user_id=1, skill_id="learning_priority", channel=channel,
                priority="low", title="probe", body="probe", created_at=now - timedelta(days=30),
                explainability={"proactive": {"source": "automatic", "commitment_id": "retest:1"}}))
        db.add(CoachNudge(id="stop-one", user_id=1, skill_id="learning_priority", channel="agent_panel",
            priority="low", title="probe", body="probe", created_at=now - timedelta(days=30),
            explainability={"proactive": {"source": "automatic", "commitment_id": "retest:2"}}))
        db.add(LearningEvent(user_id=1, event_type="coach.nudge.feedback", source="coach",
            timestamp=now - timedelta(days=29), event_data={"nudge_id": "stop-one", "outcome": "later"}))
    async with site.sessions() as db:
        context = await proactive_policy_context(db, 1, now)
        assert context["commitment_push_counts"]["retest:1"] == 2
        assert "retest:2" in context["commitment_push_stopped"]
        for cid in ("retest:1", "retest:2"):
            result = policy(coach=context, payload={"commitment_id": cid, "candidate_kind": "retest_ready"})
            assert result["channel"] == "silent_prep"
            assert "commitment_push_exhausted" in result["evidence"]
        assert (await proactive_policy_context(db, 2, now))["commitment_push_counts"] == {}


async def test_p3_and_multi_goal_recent_focus_then_deadline(site, bank):
    now = utc_now_db()
    async with site.sessions.begin() as db:
        db.add(Goal(user_id=1, title="Earlier deadline", deadline=now.date()))
        db.add(StudySession(user_id=1, task_id=bank.task_id, started_at=now, ended_at=now))
    async with site.sessions() as db:
        focus = await resolve_learning_focus(db, 1, now=now)
        assert focus["goal_summary"]["id"] == bank.goal_id
        assert len(focus["goal_candidates"]) == 2
        assert focus["primary_focus"]["kind"] == "continue_task"
    async with site.sessions.begin() as db:
        task = await db.get(Task, bank.task_id)
        task.status, task.planned_date = "pending", now.date() + timedelta(days=1)
    async with site.sessions() as db:
        assert (await resolve_learning_focus(db, 1, goal_id=bank.goal_id, now=now))["primary_focus"]["kind"] == "prepare_task"
    async with site.sessions.begin() as db:
        db.add(ReviewSchedule(user_id=1, item_type="chapter", item_id=bank.chapter_id,
                             scheduled_date=now - timedelta(hours=1), status="pending"))
        await save_handoff(db, 1, HandoffSave(goal_id=bank.goal_id, card=CARD), now=now - timedelta(days=4))
    async with site.sessions() as db:
        focus = await resolve_learning_focus(db, 1, goal_id=bank.goal_id, now=now)
        assert focus["primary_focus"]["kind"] == "review_due"
        assert focus["primary_focus"]["route"] == f"/review?start=1&task_id={focus['primary_focus']['review_id']}"


async def test_silent_friction_two_distinct_days_and_progress_resets(site, bank):
    now = utc_now_db()
    async with site.sessions.begin() as db:
        task = await db.get(Task, bank.task_id)
        task.planned_date = now.date() - timedelta(days=3)
        other = Task(goal_id=bank.goal_id, title="其他学习", status="completed")
        db.add(other)
        await db.flush()
        for days in (1, 2):
            stamp = now - timedelta(days=days)
            db.add(StudySession(user_id=1, task_id=other.id, started_at=stamp, ended_at=stamp))
    async with site.sessions() as db:
        focus = await resolve_learning_focus(db, 1, now=now)
        assert focus["friction"]["allow_one_minute_escape"]
        assert focus["friction"]["commitment_id"] == f"task:{bank.task_id}"
    async with site.sessions.begin() as db:
        stamp = now - timedelta(minutes=1)
        db.add(StudySession(user_id=1, task_id=bank.task_id, started_at=stamp, ended_at=stamp))
    async with site.sessions() as db:
        assert not (await resolve_learning_focus(db, 1, now=now))["friction"]["allow_one_minute_escape"]


async def test_parallel_other_goal_activity_never_triggers_false_friction(site, bank):
    now = utc_now_db()
    async with site.sessions.begin() as db:
        task = await db.get(Task, bank.task_id)
        task.planned_date = now.date() - timedelta(days=3)
        other_goal = Goal(user_id=1, title="并行英语目标", status="active")
        db.add(other_goal)
        await db.flush()
        other_task = Task(goal_id=other_goal.id, title="背单词", status="completed")
        db.add(other_task)
        await db.flush()
        for days in (1, 2):
            stamp = now - timedelta(days=days)
            db.add(StudySession(user_id=1, task_id=other_task.id, started_at=stamp, ended_at=stamp))
    async with site.sessions() as db:
        focus = await resolve_learning_focus(db, 1, goal_id=bank.goal_id, now=now)
        assert not focus["friction"]["allow_one_minute_escape"]
