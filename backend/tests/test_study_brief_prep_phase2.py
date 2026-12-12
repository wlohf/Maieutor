"""Phase 2: bounded evidence, disposable per-hook validity and actual-answer attribution."""
from datetime import timedelta
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select
from test_external_connector_migration import isolated_database_url, migrated_database, migrated_database_url  # noqa: F401
from test_first_party_outcome_loop import site, bank, clock, verified_failure  # noqa: F401

from app.ai.factory import AIProviderFactory
from app.models.agent import AgentJob
from app.models.chat import ChatConversation
from app.models.coach import CoachPreference, CoachNudge
from app.models.concept import ConceptLink
from app.models.goal import Task
from app.models.memory import UserMemory
from app.models.note import Note
from app.models.learning_event import LearningEvent
from app.models.outcome import OutcomeRetest
from app.services import study_brief_prep_service as prep
from app.services.learning_focus_service import resolve_learning_focus
from app.services.mcp_today_brief_service import get_today_brief
from app.services.projection_outbox_service import enqueue_for_learning_event, process_outbox
from app.utils.utc import utc_now_db, to_utc_iso

pytestmark = pytest.mark.asyncio


def evidence(kind="note", ident=1, version="v1"):
    return {"ref": f"{kind}:{ident}", "entity_type": kind, "entity_id": ident,
            "entity_version": version, "concept_id": None, "concept_name": "",
            "label": "学习笔记", "quote": "边界条件需要检查，原文有 3 个步骤。"}


def raw_hook(ev, role="check"):
    return {"role": role, "title": "回想边界", "prompt_question": "你能解释边界条件吗？",
            "evidence_label": "学习笔记", "quote_ref": ev["ref"], "verbatim_quote": "边界条件"}


async def enable(site):
    async with site.sessions.begin() as db:
        pref = await db.get(CoachPreference, 1)
        if pref is None:
            db.add(CoachPreference(user_id=1, enabled=True, ai_judgement_enabled=True))
        else:
            pref.enabled = pref.ai_judgement_enabled = True


async def seed_evidence(site, bank, now):
    await enable(site)
    async with site.sessions.begin() as db:
        note = Note(user_id=1, material_id=bank.material_id, title="学习笔记", content="边界条件需要检查，原文有 3 个步骤。",
                    created_at=now, updated_at=now)
        memory = UserMemory(user_id=1, material_id=bank.material_id, memory_key="weakness", memory_value="边界条件仍需练习",
                            status="active", review_status="confirmed", confirmed_by="auto",
                            created_at=now, updated_at=now)
        db.add_all([note, memory])
        await db.flush()
        db.add(ConceptLink(user_id=1, concept_id=bank.concept_id, target_type="note",
                           target_id=note.id, link_type="covers"))
        return note.id, memory.id


async def cache_hooks(site, hooks, now, uid=1):
    async with site.sessions.begin() as db:
        db.add(AgentJob(id=uuid4().hex, user_id=uid, agent="study_brief_cache", task="projection",
            run_key=f"study-brief-cache:{uid}:default", status="completed",
            result={"verified_hooks": hooks, "rule_version": prep.STUDY_BRIEF_RULE_VERSION,
                    "expires_at": to_utc_iso(now + timedelta(hours=48))}))


async def test_validation_strict_shapes_local_rejection_and_two_slots():
    ev = evidence()
    good = raw_hook(ev)
    result = prep.validate_study_brief_hooks({"hooks": [good, good, raw_hook(ev, "explore")]},
        [ev], locale="zh", commitment_id="task:4")
    assert [h["role"] for h in result] == ["check", "explore"]
    assert result[0]["dependencies"]["commitment_id"] == "task:4"
    assert result[1]["dependencies"]["commitment_id"] is None
    assert result[0]["source"] == "prepared_brief"
    for change in ({"verbatim_quote": "伪造引文"}, {"title": "第 99 次练习"},
                   {"prompt_question": "只有我懂你"}, {"evidence_label": "只有我懂你"},
                   {"unknown": True}, {"quote_ref": "note:999"}):
        assert prep.validate_study_brief_hooks({"hooks": [{**good, **change}]},
            [ev], locale="zh", commitment_id=None) == []
    for shape in ([], {"hooks": [], "extra": True}, {"hooks": {}}, "not json"):
        with pytest.raises(ValueError, match="invalid_brief_shape"):
            prep.validate_study_brief_hooks(shape, [ev], locale="zh", commitment_id=None)
    assert prep.validate_study_brief_hooks({"hooks": []}, [ev], locale="zh", commitment_id=None) == []
    # Trailing digit in quote must not fuse with "1 分钟" to allow an invented "21".
    trailing_ev = {**ev, "quote": "边界条件在第 2"}
    fused = {**raw_hook(trailing_ev), "title": "第 21 步", "prompt_question": "解释边界条件"}
    assert prep.validate_study_brief_hooks({"hooks": [fused]}, [trailing_ev], locale="zh", commitment_id=None) == []


async def test_dirty_debounce_has_hard_deadline(site):
    now = utc_now_db()
    async with site.sessions.begin() as db:
        for seconds in (0, 30, 70, 120, 200, 260, 290):
            result = await prep.mark_study_brief_dirty(db, 1, now=now + timedelta(seconds=seconds))
        assert result["dirty_generation"] == 7
        assert prep._time(result["scheduled_for"]) == now + timedelta(seconds=300)
    async with site.sessions() as db:
        assert await db.scalar(select(func.count()).select_from(AgentJob).where(
            AgentJob.user_id == 1, AgentJob.agent == "study_brief_dirty")) == 1


async def test_outbox_real_projection_dirties_but_external_and_noop_do_not(site, bank):
    now = utc_now_db()
    for event_type, expected in (("external.focus.completed", 0), ("unknown.noop", 0),
                                  ("practice.answer", 1), ("practice.answer", 2)):
        async with site.sessions.begin() as db:
            ev = LearningEvent(user_id=1, event_type=event_type, source="test", timestamp=now,
                event_data={"concept_id": bank.concept_id, "score": 0.5})
            db.add(ev)
            await db.flush()
            await enqueue_for_learning_event(db, ev)
            result = await process_outbox(db, user_id=1, now=now + timedelta(seconds=1))
            assert result["failed"] == 0
        async with site.sessions() as db:
            dirty = await db.scalar(select(AgentJob).where(AgentJob.user_id == 1,
                AgentJob.agent == "study_brief_dirty"))
            assert ((dirty.payload or {})["dirty_generation"] if dirty else 0) == expected


async def test_local_dependency_revalidation_and_revocation(site, bank):
    now = utc_now_db()
    note_id, memory_id = await seed_evidence(site, bank, now)
    async with site.sessions() as db:
        evs = await prep.collect_bounded_prep_evidence(db, 1, {}, now)
        note_ev = next(e for e in evs if e["ref"] == f"note:{note_id}")
        mem_ev = next(e for e in evs if e["ref"] == f"memory:{memory_id}")
        assert await prep.collect_bounded_prep_evidence(db, 2, {}, now) == []
    hooks = prep.validate_study_brief_hooks({"hooks": [raw_hook(note_ev), raw_hook(mem_ev, "explore")]},
                                          evs, locale="zh", commitment_id=None)
    await cache_hooks(site, hooks, now)
    async with site.sessions.begin() as db:
        db.add(Note(user_id=1, content="无关笔记", updated_at=now + timedelta(seconds=1)))
    async with site.sessions() as db:
        assert len(await prep.load_valid_prepared_hooks(db, 1, {}, now)) == 2
        assert await prep.load_valid_prepared_hooks(db, 2, {}, now) == []
        assert await prep.load_valid_prepared_hooks(db, 1, {}, now + timedelta(hours=49)) == []
    async with site.sessions.begin() as db:
        (await db.get(CoachPreference, 1)).ai_judgement_enabled = False
    async with site.sessions() as db:
        assert await prep.load_valid_prepared_hooks(db, 1, {}, now) == []
    async with site.sessions.begin() as db:
        (await db.get(CoachPreference, 1)).ai_judgement_enabled = True
    async with site.sessions.begin() as db:
        (await db.get(Note, note_id)).updated_at = now + timedelta(seconds=2)
    async with site.sessions() as db:
        assert [h["role"] for h in await prep.load_valid_prepared_hooks(db, 1, {}, now)] == ["explore"]
    async with site.sessions.begin() as db:
        # Restore the note fingerprint to demonstrate the memory revocation
        # independently leaves its unrelated check hook alive.
        (await db.get(Note, note_id)).updated_at = prep._time(note_ev["entity_version"])
    response = await site.request("POST", f"/api/memory/memories/{memory_id}/undo-auto")
    assert response.status_code == 200, response.text
    async with site.sessions() as db:
        cache = await db.scalar(select(AgentJob).where(AgentJob.user_id == 1,
            AgentJob.agent == "study_brief_cache"))
        assert [h["role"] for h in cache.result["verified_hooks"]] == ["check"]
        assert memory_id in cache.payload["revoked_memory_ids"]
        assert [h["role"] for h in await prep.load_valid_prepared_hooks(db, 1, {}, now)] == ["check"]
        # Multi-entity dependency: an expired/inactive first memory entity must
        # still invalidate the hook even when a later note entity is valid.
        mixed = {**hooks[0], "dependencies": {
            **hooks[0]["dependencies"],
            "entities": [hooks[1]["dependencies"]["entities"][0], hooks[0]["dependencies"]["entities"][0]],
        }}
        assert await prep.verify_hook_dependencies(db, 1, [mixed], {}, now) == []


async def test_old_opening_with_no_scope_requires_evidence_in_selected_goal(site, bank):
    from app.models.goal import Goal

    now = utc_now_db()
    note_id, _ = await seed_evidence(site, bank, now)
    async with site.sessions.begin() as db:
        other = Goal(user_id=1, title="French", folder_path="French")
        db.add(other)
        evs = await prep.collect_bounded_prep_evidence(db, 1, {}, now)
    ev = next(e for e in evs if e["ref"] == f"note:{note_id}")
    hooks = prep.validate_study_brief_hooks({"hooks": [raw_hook(ev)]}, evs, locale="zh", commitment_id=None)
    await cache_hooks(site, hooks, now)
    async with site.sessions() as db:
        assert (await resolve_learning_focus(db, 1, goal_id=other.id, now=now))["starter_hooks"] == []
        own = await resolve_learning_focus(db, 1, goal_id=bank.goal_id, now=now)
        assert own["starter_hooks"][0]["hook_id"] == hooks[0]["hook_id"]


async def test_completed_commitment_hides_only_bound_check(site, bank):
    now = utc_now_db()
    note_id, _ = await seed_evidence(site, bank, now)
    async with site.sessions() as db:
        evs = await prep.collect_bounded_prep_evidence(db, 1, {}, now)
    ev = next(e for e in evs if e["entity_type"] == "note")
    cid = f"task:{bank.task_id}"
    hooks = prep.validate_study_brief_hooks({"hooks": [raw_hook(ev), raw_hook(ev, "explore")]},
                                           evs, locale="zh", commitment_id=cid)
    await cache_hooks(site, hooks, now)
    async with site.sessions.begin() as db:
        (await db.get(Task, bank.task_id)).status = "completed"
    async with site.sessions() as db:
        assert [h["role"] for h in await prep.load_valid_prepared_hooks(
            db, 1, {"primary_focus": {"commitment_id": cid}}, now)] == ["explore"]


async def test_single_call_daily_cap_and_no_evidence_zero_call(site, bank, monkeypatch):
    now = utc_now_db().replace(hour=10, minute=0)
    note_id, _ = await seed_evidence(site, bank, now)
    provider = type("Provider", (), {"chat": AsyncMock(return_value='{"hooks": []}'),
                                    "get_last_usage": lambda self: {}})()
    monkeypatch.setattr(AIProviderFactory, "create_provider", AsyncMock(return_value=provider))
    for i in range(3):
        async with site.sessions.begin() as db:
            # Distinct evidence, not repeated signals for the same paid input.
            note = await db.get(Note, note_id)
            note.content += f"补充说明 {i}"
            note.updated_at = now + timedelta(minutes=i)
            await prep.mark_study_brief_dirty(db, 1, now=now + timedelta(minutes=i))
        result = await prep.run_study_brief_prep_for_user(site.sessions, 1, now=now + timedelta(minutes=i))
        assert result["status"] == ("completed" if i < 2 else "skipped")
    assert provider.chat.await_count == 2
    assert result["reason"] == "daily_budget"
    async with site.sessions.begin() as db:
        db.add(CoachPreference(user_id=2, enabled=True, ai_judgement_enabled=True))
        await prep.mark_study_brief_dirty(db, 2, now=now)
    assert (await prep.run_study_brief_prep_for_user(site.sessions, 2, now=now))["reason"] == "no_evidence"
    assert provider.chat.await_count == 2


@pytest.mark.parametrize("invalidate", ["generation", "disabled", "new_event", "failure"])
async def test_publish_rechecks_lease_optout_and_preserves_new_dirty(site, bank, monkeypatch, invalidate):
    now = utc_now_db()
    await seed_evidence(site, bank, now)
    async with site.sessions.begin() as db:
        await prep.mark_study_brief_dirty(db, 1, now=now)

    async def call(*args, **kwargs):
        async with site.sessions.begin() as db:
            row = await db.scalar(select(AgentJob).where(
                AgentJob.user_id == 1, AgentJob.agent == "study_brief_dirty"))
            # Calling a second scope while the first is outside its transaction
            # must still observe the user-wide lease.
            await prep.mark_study_brief_dirty(db, 1, scope_key="other", now=now)
        assert (await prep.run_study_brief_prep_for_user(site.sessions, 1,
            scope_key="other", now=now))["reason"] == "leased"
        async with site.sessions.begin() as db:
            row = await db.scalar(select(AgentJob).where(AgentJob.user_id == 1,
                AgentJob.run_key == "study-brief-dirty:1:default"))
            if invalidate == "generation":
                row.payload = {**row.payload, "lease_generation": row.payload["lease_generation"] + 1}
                db.add(AgentJob(id=uuid4().hex, user_id=1, agent="study_brief_cache", task="projection",
                    run_key="study-brief-cache:1:default", status="completed",
                    result={"verified_hooks": [], "newer_worker_sentinel": True}))
            elif invalidate == "disabled":
                (await db.get(CoachPreference, 1)).ai_judgement_enabled = False
            elif invalidate == "new_event":
                await prep.mark_study_brief_dirty(db, 1, now=now + timedelta(seconds=1))
        if invalidate == "failure":
            raise TimeoutError()
        return '{"hooks": []}'

    provider = type("Provider", (), {"chat": AsyncMock(side_effect=call)})()
    monkeypatch.setattr(AIProviderFactory, "create_provider", AsyncMock(return_value=provider))
    result = await prep.run_study_brief_prep_for_user(site.sessions, 1, now=now)
    assert provider.chat.await_count == 1
    assert result["status"] == {"generation": "discarded", "disabled": "discarded",
                                "new_event": "completed", "failure": "failed"}[invalidate]
    async with site.sessions() as db:
        row = await db.scalar(select(AgentJob).where(AgentJob.user_id == 1,
            AgentJob.run_key == "study-brief-dirty:1:default"))
        if invalidate == "new_event":
            assert row.status == "pending" and row.payload["dirty_generation"] == 2
        if invalidate == "disabled":
            assert await prep.load_valid_prepared_hooks(db, 1, {}, now) == []
        if invalidate == "generation":
            cache = await db.scalar(select(AgentJob).where(AgentJob.user_id == 1,
                AgentJob.agent == "study_brief_cache"))
            assert cache.result["newer_worker_sentinel"] is True


async def test_answer_api_idempotence_tenant_and_cross_endpoint_consumption(site, bank):
    now = utc_now_db()
    await seed_evidence(site, bank, now)
    first = await verified_failure(site, bank)
    async with site.sessions() as db:
        evs = await prep.collect_bounded_prep_evidence(db, 1, {}, utc_now_db())
    ev = next(e for e in evs if e["entity_type"] == "note")
    hooks = prep.validate_study_brief_hooks({"hooks": [raw_hook(ev)]}, evs, locale="zh", commitment_id=None)
    await cache_hooks(site, hooks, now)
    async with site.sessions.begin() as db:
        conversation = ChatConversation(user_id=1, title="首答")
        db.add(conversation)
        db.add(CoachNudge(id="probe-own", user_id=1, skill_id="learning_priority",
            channel="agent_panel", priority="low", title="回想", body="回想",
            suggested_action={"type": "opening_probe"}, route="/?probe=one"))
        await db.flush()
        conversation_id = conversation.id
    body = {"hook_id": hooks[0]["hook_id"], "conversation_id": conversation_id, "turn_id": "turn-a",
            "user_answer": "边界需要独立检查", "nudge_id": "probe-own"}
    async with site.sessions.begin() as db:
        other_conversation = ChatConversation(user_id=2)
        db.add(other_conversation)
        await db.flush()
        other_conversation_id = other_conversation.id
    async with site.sessions() as db:
        before_task = (await db.get(Task, bank.task_id)).status
        retests = {r.id: r.status for r in await db.scalars(select(OutcomeRetest).where(OutcomeRetest.user_id == 1))}
        assert hooks[0]["hook_id"] in {h["hook_id"] for h in (await resolve_learning_focus(db, 1))["starter_hooks"]}
        assert hooks[0]["prompt_question"] in (await get_today_brief(db, 1))["card"]
    assert (await site.request("POST", "/api/coach/probes/answer", user_id=2, json=body)).status_code == 400
    # An owned conversation does not authorize attribution to another user's nudge.
    assert (await site.request("POST", "/api/coach/probes/answer", user_id=2,
        json={**body, "conversation_id": other_conversation_id})).status_code == 400
    assert (await site.request("POST", "/api/coach/probes/answer",
        json={**body, "user_answer": " "})).status_code == 400
    for i in range(2):
        response = await site.request("POST", "/api/coach/probes/answer", json=body)
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["idempotent"] == bool(i) and data["commitment_closed"] is False
    async with site.sessions() as db:
        events = list(await db.scalars(select(LearningEvent).where(LearningEvent.user_id == 1,
            LearningEvent.event_type == "coach.probe.answered")))
        assert len(events) == 1
        assert events[0].event_data["hint_exposure"] == "no_system_hint_shown"
        assert events[0].event_data["external_aid"] == "unknown"
        assert (await db.get(Task, bank.task_id)).status == before_task
        assert {r.id: r.status for r in await db.scalars(select(OutcomeRetest).where(
            OutcomeRetest.user_id == 1))} == retests
        assert hooks[0]["hook_id"] not in {h["hook_id"] for h in (await resolve_learning_focus(db, 1))["starter_hooks"]}
        brief = await get_today_brief(db, 1)
        assert hooks[0]["hook_id"] not in str(brief)
        assert hooks[0]["prompt_question"] not in brief["card"]


async def test_global_budget_and_disabled_preferences_fail_closed(site, bank, monkeypatch):
    from app.config import settings
    now = utc_now_db()
    await seed_evidence(site, bank, now)
    provider = AsyncMock()
    monkeypatch.setattr(AIProviderFactory, "create_provider", provider)
    async with site.sessions.begin() as db:
        await prep.mark_study_brief_dirty(db, 1, now=now)
        db.add(AgentJob(id=uuid4().hex, user_id=1, agent="kernel", task="run",
            status="completed", scenario="agent_kernel_v1", started_at=now,
            result={"usage": {"run_model_calls": settings.AGENT_KERNEL_DAILY_MODEL_CALLS_PER_USER,
                              "run_estimated_total_tokens": 0}}))
    assert (await prep.run_study_brief_prep_for_user(site.sessions, 1, now=now))["reason"] == "daily_budget"
    provider.assert_not_called()
    async with site.sessions.begin() as db:
        (await db.get(CoachPreference, 1)).ai_judgement_enabled = False
    assert (await prep.run_study_brief_prep_for_user(site.sessions, 1, now=now))["reason"] == "ai_disabled"
    provider.assert_not_called()


async def test_due_cycle_bounded_evidence_and_deterministic_consumption(site, bank, monkeypatch):
    from app.models.progress import OutputEvaluation
    now = utc_now_db()
    await seed_evidence(site, bank, now)
    async with site.sessions.begin() as db:
        for i in range(10):
            db.add(Note(user_id=1, title=f"无绑定笔记{i}", content="不应入包", updated_at=now))
        db.add(UserMemory(user_id=1, memory_key="unconfirmed", memory_value="禁止入包",
                          status="active", review_status="staged", updated_at=now))
        db.add(OutputEvaluation(user_id=1, task_id=bank.task_id, score=20, passed=False,
            gaps='["边界条件"]', concept_results=[{"concept_id": bank.concept_id}], created_at=now))
        await prep.mark_study_brief_dirty(db, 1, now=now)
    async with site.sessions() as db:
        evs = await prep.collect_bounded_prep_evidence(db, 1, {}, now)
        assert 1 <= len(evs) <= 6
        assert all(e["entity_version"] and "禁止入包" not in e["quote"] and "不应入包" not in e["quote"] for e in evs)
        hooks = (await resolve_learning_focus(db, 1, now=now))["starter_hooks"]
        hook = next(h for h in hooks if h["role"] == "check")
    async with site.sessions.begin() as db:
        db.add(LearningEvent(user_id=1, event_type="coach.probe.answered", timestamp=now,
                            event_data={"hook_id": hook["hook_id"]}))
    async with site.sessions() as db:
        assert hook["hook_id"] not in {h["hook_id"] for h in (
            await resolve_learning_focus(db, 1, now=now))["starter_hooks"]}
    provider = type("Provider", (), {"chat": AsyncMock(return_value='{"hooks": []}')})()
    monkeypatch.setattr(AIProviderFactory, "create_provider", AsyncMock(return_value=provider))
    assert (await prep.run_due_study_brief_prep_cycle(site.sessions, now=now))["processed"] == 0
    assert (await prep.run_due_study_brief_prep_cycle(
        site.sessions, now=now + timedelta(seconds=61)))["processed"] == 1
    assert provider.chat.await_count == 1


async def test_dirty_failure_isolated_from_canonical_projection(site, bank, monkeypatch):
    from app.models.learner_model import ProjectionOutbox
    now = utc_now_db()

    async def fail(*args, **kwargs):
        raise RuntimeError("disposable projection unavailable")

    monkeypatch.setattr(prep, "mark_study_brief_dirty", fail)
    async with site.sessions.begin() as db:
        event = LearningEvent(user_id=1, event_type="practice.answer", source="test",
            timestamp=now, event_data={"concept_id": bank.concept_id, "score": 0.5})
        db.add(event)
        await db.flush()
        await enqueue_for_learning_event(db, event)
        event_id = event.id
        result = await process_outbox(db, user_id=1, now=now + timedelta(seconds=1))
        assert result["processed"] == 1 and result["failed"] == 0
    async with site.sessions() as db:
        row = await db.scalar(select(ProjectionOutbox).where(
            ProjectionOutbox.user_id == 1, ProjectionOutbox.source_event_id == event_id))
        assert row.status == "processed"
