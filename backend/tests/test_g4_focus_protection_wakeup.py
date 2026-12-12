"""G4 verification suite: Focus Protection, Dual-Track Timing, Cognitive Parking Lot,
Desktop SQLite Wakeup Recovery, and F9 Fix (C16-C20, D15-D16, F9).
"""
from __future__ import annotations

import asyncio
import json
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.database import Base
from app.main import trigger_recovery_wakeup
from app.models.agent import AgentJob
from app.models.chat import ChatConversation, ChatMessage
from app.models.coach import CoachPreference
from app.models.goal import Goal, Task
from app.models.note_diagnosis import NoteDiagnosisRecord
from app.models.notification import UserNotification
from app.models.pomodoro import Pomodoro
from app.models.question import ReviewSchedule
from app.models.session import StudySession
from app.models.side_thread import ChatSideThread
from app.models.user import User
from app.schemas.learning_handoff import HandoffNextStep
from app.services import coach_idle_digest_worker as worker_mod
from app.services.coach_idle_digest_worker import (
    CoachIdleDigestWorker,
    register_idle_digest_worker,
    trigger_idle_digest_wakeup,
)
from app.services.coach_intervention_service import intervention_blocks, visible_nudges
from app.services.coach_policy_engine import (
    default_coach_preferences,
    evaluate_coach_policy,
    should_suppress_during_focus,
)
from app.services.handoff_refinement import (
    REFINEMENT_OUTCOME_PENDING,
    REFINEMENT_OUTCOME_REFINED,
    REFINEMENT_OUTCOME_RULE_FALLBACK,
    REFINEMENT_OUTCOME_SKIPPED_BUDGET,
    REFINEMENT_OUTCOME_SKIPPED_EXPIRED,
    REFINEMENT_OUTCOME_SKIPPED_OFFLINE,
    apply_chat_instruction,
    change_next_step,
    current_handoff,
    prepare_handoff,
    refine_handoff,
    run_due_handoffs,
)
from app.services.review_due_count import count_due_reviews
from app.services.review_reminders import maybe_send_review_reminder
from app.services.side_thread_service import (
    SIDE_KIND_BLOCKING_PREREQ,
    SIDE_KIND_PARKED_TANGENT,
    SIDE_KIND_QUICK_LOOKUP,
    classify_side_question,
    close_and_return_to_main,
    distill_side_thread,
    extract_return_checkpoint,
    list_relevant_parked_tangents,
    park_side_question,
    serialize_side_thread,
)
from app.services.study_session_service import (
    FOCUS_STATE_ACTIVE_SESSION,
    FOCUS_STATE_FOCUSING,
    FOCUS_STATE_IDLE,
    FOCUS_STATE_ON_BREAK,
    FOCUS_STATE_PAUSED,
    FOCUS_STATE_TIMED_OUT,
    evaluate_focus_protection,
    suggest_focus_duration,
)

BASE_NOW = datetime(2026, 12, 12, 12, 0, 0)


class _CountingStubProvider:
    def __init__(self, payload: dict | Exception):
        self.payload = payload
        self.calls = 0
        self.closed = False

    async def chat(self, messages, system_prompt=None, temperature=0.2):
        self.calls += 1
        if isinstance(self.payload, Exception):
            raise self.payload
        return json.dumps(self.payload, ensure_ascii=False)

    async def aclose(self):
        self.closed = True


@pytest_asyncio.fixture
async def sessions():
    tmp = tempfile.TemporaryDirectory()
    db_path = Path(tmp.name) / "g4_test.sqlite"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory.begin() as db:
        db.add(User(id=1, username="learner1", email="l1@example.org", hashed_password="x", is_active=True))
        db.add(User(id=2, username="learner2", email="l2@example.org", hashed_password="x", is_active=True))
        db.add(CoachPreference(
            user_id=1,
            enabled=True,
            proactive_enabled=True,
            ai_judgement_enabled=True,
            silent_reflection_enabled=True,
            review_reminder_enabled=True,
            review_reminder_time="20:00",
            time_zone="UTC",
            max_nudges_per_day=5,
            min_minutes_between_nudges=0,
            allowed_channels=["chat_inline", "in_app_nudge", "agent_panel", "desktop_notification"],
            desktop_notifications_enabled=True,
        ))
        db.add(CoachPreference(
            user_id=2,
            enabled=True,
            proactive_enabled=True,
            review_reminder_enabled=True,
            review_reminder_time="20:00",
            time_zone="UTC",
        ))
    try:
        yield factory
    finally:
        register_idle_digest_worker(None)
        await engine.dispose()
        tmp.cleanup()


# ---------------------------------------------------------------------------
# C16 & C20: Focus Protection State Distinction & Account/Expiry Boundaries
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c16_c20_focus_states_and_open_session_never_proves_focus(sessions):
    async with sessions.begin() as db:
        # 1. Idle user -> not protected
        idle = await evaluate_focus_protection(db, 1, now=BASE_NOW)
        assert not idle["protected"]
        assert idle["state"] == FOCUS_STATE_IDLE
        assert idle["fatigue_inferred"] is False

        # 2. Open/idle StudySession alone NEVER proves active focus
        sess = StudySession(
            user_id=1,
            session_type="new_learning",
            started_at=BASE_NOW - timedelta(minutes=20),
            last_active_at=BASE_NOW - timedelta(minutes=5),
        )
        db.add(sess)
        await db.flush()
        active_only = await evaluate_focus_protection(db, 1, now=BASE_NOW)
        assert not active_only["protected"]
        assert active_only["has_active_session"] is True
        assert active_only["state"] == FOCUS_STATE_ACTIVE_SESSION
        assert active_only["reason"] == "active_session_not_focusing"

        # 3. Timed-out StudySession (>3h idle) -> timed_out, not protected
        timed_out_sess = await evaluate_focus_protection(db, 1, now=BASE_NOW + timedelta(hours=4))
        assert not timed_out_sess["protected"]
        assert timed_out_sess["state"] == FOCUS_STATE_TIMED_OUT

        # 4. Manual running Pomodoro -> protected ("focusing")
        pomo = Pomodoro(
            user_id=1,
            session_id=sess.id,
            started_at=BASE_NOW - timedelta(minutes=10),
            duration=25.0,
            planned_duration=25.0,
            completed=False,
        )
        db.add(pomo)
        await db.flush()
        running = await evaluate_focus_protection(db, 1, now=BASE_NOW)
        assert running["protected"] is True
        assert running["state"] == FOCUS_STATE_FOCUSING
        assert running["reason"] == "manual_pomodoro_running"

        # Account isolation (C20): user 2 is unaffected by user 1's running Pomodoro
        user2 = await evaluate_focus_protection(db, 2, now=BASE_NOW)
        assert not user2["protected"]
        assert user2["state"] == FOCUS_STATE_IDLE

        # 5. Paused & on_break states -> NOT protected
        paused = await evaluate_focus_protection(db, 1, now=BASE_NOW, timer_state="paused")
        assert not paused["protected"]
        assert paused["state"] == FOCUS_STATE_PAUSED

        on_break = await evaluate_focus_protection(db, 1, now=BASE_NOW, timer_state="on_break")
        assert not on_break["protected"]
        assert on_break["state"] == FOCUS_STATE_ON_BREAK

        # 6. Overtime / timed-out Pomodoro (past planned duration) -> NOT permanently blocking
        after_end = await evaluate_focus_protection(db, 1, now=BASE_NOW + timedelta(minutes=20))
        assert not after_end["protected"]
        assert after_end["state"] == FOCUS_STATE_TIMED_OUT

        # 7. Unsubmitted input protects even if timer is timed out (C17)
        still_typing = await evaluate_focus_protection(
            db, 1, now=BASE_NOW + timedelta(minutes=20), has_unsubmitted_input=True,
        )
        assert still_typing["protected"] is True
        assert still_typing["reason"] == "unsubmitted_input"


@pytest.mark.asyncio
async def test_c16_c20_continuous_derivation_window_and_immediate_release(sessions):
    async with sessions.begin() as db:
        conv1 = ChatConversation(id=101, user_id=1, title="缩放点积推导", updated_at=BASE_NOW)
        conv2 = ChatConversation(id=102, user_id=1, title="法语发音", updated_at=BASE_NOW)
        db.add_all([conv1, conv2])
        await db.flush()

        # Only 1 substantive turn -> NOT protected yet
        db.add(ChatMessage(
            conversation_id=101, role="user",
            content="为什么缩放点积注意力要除以 sqrt(d_k)？",
            created_at=BASE_NOW - timedelta(minutes=4),
        ))
        await db.flush()
        one_turn = await evaluate_focus_protection(db, 1, now=BASE_NOW, conversation_id=101)
        assert not one_turn["protected"]
        assert one_turn["substantive_turn_count"] == 1

        # 2nd substantive turn in same conversation within 10 min -> protected!
        db.add(ChatMessage(
            conversation_id=101, role="user",
            content="如果点积方差随 d_k 线性增长，softmax 就会进入饱和区导致梯度消失。",
            created_at=BASE_NOW - timedelta(minutes=2),
        ))
        await db.flush()
        two_turns = await evaluate_focus_protection(db, 1, now=BASE_NOW, conversation_id=101)
        assert two_turns["protected"] is True
        assert two_turns["reason"] == "continuous_derivation"
        assert two_turns["substantive_turn_count"] == 2
        assert two_turns["fatigue_inferred"] is False

        # Expires exactly 10 minutes after last substantive turn (BASE_NOW - 2m + 10m = BASE_NOW + 8m)
        still_inside = await evaluate_focus_protection(
            db, 1, now=BASE_NOW + timedelta(minutes=7, seconds=59), conversation_id=101,
        )
        assert still_inside["protected"] is True
        expired = await evaluate_focus_protection(
            db, 1, now=BASE_NOW + timedelta(minutes=8), conversation_id=101,
        )
        assert not expired["protected"]

        # Immediate release on explicit exit, topic switch, or submit
        assert not (await evaluate_focus_protection(
            db, 1, now=BASE_NOW, conversation_id=101, explicit_exit=True,
        ))["protected"]
        assert not (await evaluate_focus_protection(
            db, 1, now=BASE_NOW, conversation_id=101, topic_switched=True,
        ))["protected"]
        assert not (await evaluate_focus_protection(
            db, 1, now=BASE_NOW, conversation_id=101, submitted=True,
        ))["protected"]

        # Switching to another conversation invalidates previous conversation's protection
        db.add(ChatMessage(
            conversation_id=102, role="user",
            content="换个主题，看看法语元音发音规则。",
            created_at=BASE_NOW - timedelta(minutes=1),
        ))
        await db.flush()
        switched = await evaluate_focus_protection(db, 1, now=BASE_NOW, conversation_id=101)
        assert not switched["protected"]
        assert switched["reason"] == "topic_switched"


def test_c20_manual_duration_overrides_system_suggestion_and_never_alters_mastery():
    # Manual 40 min beats system 10 min starter suggestion
    manual = suggest_focus_duration("starter", manual_minutes=40, available_minutes=10)
    assert manual["minutes"] == 40
    assert manual["suggested_minutes"] == 8
    assert manual["manual_override"] is True
    assert manual["auto_start"] is False
    assert manual["affects_mastery_evidence"] is False

    # Insufficient history (<3) uses default range, capped by available window
    capped = suggest_focus_duration("new_concept", available_minutes=10, history_minutes=[28, 30])
    assert capped["minutes"] == 10
    assert capped["source"] == "default_range"
    assert capped["auto_start"] is False
    assert capped["affects_mastery_evidence"] is False


# ---------------------------------------------------------------------------
# C16 & C19: Zero Unrelated Interruptions Across All 3 Checkpoints
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c16_three_checkpoints_suppress_unrelated_but_preserve_obligations_and_exempts(sessions):
    evening = datetime(2026, 12, 12, 20, 15, 0)
    async with sessions.begin() as db:
        # Due review obligation that must NEVER be cancelled during focus protection
        db.add(ReviewSchedule(
            id=501,
            user_id=1,
            item_type="chapter",
            item_id=10,
            scheduled_date=evening - timedelta(hours=2),
            interval_days=1,
            ease_factor=250,
            repetitions=1,
            status="pending",
        ))
        # Active running Pomodoro
        db.add(Pomodoro(
            user_id=1,
            started_at=evening - timedelta(minutes=5),
            duration=25.0,
            planned_duration=25.0,
            completed=False,
        ))
        await db.flush()

        focus = await evaluate_focus_protection(db, 1, now=evening)
        assert focus["protected"] is True

        # Checkpoint 1 (Generation): coach_policy_engine
        prefs = {
            **default_coach_preferences(),
            "enabled": True,
            "proactive_enabled": True,
            "desktop_notifications_enabled": True,
            "allowed_channels": ["chat_inline", "in_app_nudge", "agent_panel", "desktop_notification"],
            "max_nudges_per_day": 5,
            "min_minutes_between_nudges": 0,
        }
        snapshot = {
            "generated_at": evening.isoformat() + "Z",
            "review": {"due_review_count": 8},
            "focus_protection": focus,
            "coach": {"intervention_blocks": await intervention_blocks(db, 1, evening, time_zone="UTC", primary={})},
        }
        # Proactive review / bubble nudge -> converted to silent_prep (0 popup/sound/desktop push)
        review_decision = evaluate_coach_policy(
            {"event_type": "review.debt_high", "source": "scheduler", "_automated": True, "payload": {"due_review_count": 8}},
            snapshot,
            prefs,
            [],
        )
        assert review_decision["channel"] == "silent_prep"
        assert review_decision["reason"] == "focus_protected_silent_prep"

        # Note probe during focus -> dropped completely
        note_decision = evaluate_coach_policy(
            {
                "event_type": "learning.priority_detected",
                "source": "scheduler",
                "_automated": True,
                "payload": {"candidate_kind": "note_diag", "diagnosis_probe_id": 7, "score": 0.9},
            },
            snapshot,
            prefs,
            [],
        )
        assert not note_decision["should_intervene"]
        assert note_decision["reason"] == "focus_protected"

        # User-initiated chat question -> NOT suppressed
        user_chat_decision = evaluate_coach_policy(
            {
                "event_type": "chat.frustration_detected",
                "source": "chat",
                "channel": "chat_inline",
                "payload": {"text": "我卡住了，讲一下这一步"},
            },
            snapshot,
            prefs,
            [],
        )
        assert user_chat_decision["should_intervene"] is True
        assert user_chat_decision["channel"] == "chat_inline"

        # Exempt check: user alarm & save error are NEVER suppressed
        assert should_suppress_during_focus("pomodoro.alarm", focus, category="user_alarm")["action"] == "allow"
        assert should_suppress_during_focus("system.save_failed", focus, category="save_error")["action"] == "allow"
        assert should_suppress_during_focus("chat.question", focus, user_initiated=True)["action"] == "allow"

        # Checkpoint 2 (Delivery): review_reminders returns False without cancelling due reviews
        user = await db.get(User, 1)
        pref = await db.get(CoachPreference, 1)
        sent_during_focus = await maybe_send_review_reminder(db, user, pref, now=evening)
        assert sent_during_focus is False
        assert await count_due_reviews(db, 1, evening) == 1
        notif_count = await db.scalar(select(func.count(UserNotification.id)).where(UserNotification.user_id == 1))
        assert notif_count == 0

        # Checkpoint 3 (Recovery Display): visible_nudges hides all active proactive nudges during focus
        def _nudge(nid: str, *, minutes_ago: int, concept_id: int, priority: str = "medium",
                   status: str = "pending", task_id: int | None = None, conv_id: int | None = None):
            proactive = {"concept_id": concept_id}
            if task_id is not None:
                proactive["task_id"] = task_id
            if conv_id is not None:
                proactive["conversation_id"] = conv_id
            return {
                "id": nid,
                "channel": "in_app_nudge",
                "status": status,
                "priority": priority,
                "skill_id": "learning_priority",
                "suggested_action": {},
                "created_at": (evening - timedelta(minutes=minutes_ago)).isoformat() + "Z",
                "explainability": {"proactive": proactive},
            }

        goal = Goal(id=80, user_id=1, title="ML", status="active")
        db.add(goal)
        await db.flush()
        db.add(Task(id=81, goal_id=80, title="Done Task", status="completed"))
        db.add(ChatConversation(id=82, user_id=1, title="Archived Conv", is_archived=True))
        await db.flush()

        backlog = [
            _nudge("n_stale_task", minutes_ago=3, concept_id=11, priority="high", task_id=81),
            _nudge("n_archived_conv", minutes_ago=4, concept_id=12, priority="high", conv_id=82),
            _nudge("n_rel_old", minutes_ago=15, concept_id=13, priority="medium"),
            _nudge("n_rel_best", minutes_ago=2, concept_id=14, priority="high"),
            _nudge("n_history", minutes_ago=60, concept_id=15, status="completed"),
        ]
        during_focus_visible = await visible_nudges(db, 1, backlog, evening)
        assert [n["id"] for n in during_focus_visible] == ["n_history"]

        # End Pomodoro -> recovery check emits AT MOST ONE still-relevant suggestion (no burst-dump)
        pomo_row = await db.scalar(select(Pomodoro).where(Pomodoro.user_id == 1))
        pomo_row.ended_at = evening + timedelta(minutes=1)
        pomo_row.completed = True
        await db.flush()

        after_focus = evening + timedelta(minutes=2)
        recovered_visible = await visible_nudges(db, 1, backlog, after_focus)
        assert [n["id"] for n in recovered_visible] == ["n_rel_best", "n_history"]

        # Review reminder can now deliver because due obligation was preserved!
        sent_after_focus = await maybe_send_review_reminder(db, user, pref, now=after_focus)
        assert sent_after_focus is True


# ---------------------------------------------------------------------------
# C19: Cognitive Parking Lot (side_thread_service.py)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_c19_cognitive_parking_lot_classification_and_return_checkpoint(sessions):
    main_ctx = "推导 Transformer 缩放点积注意力 softmax(Q K^T / sqrt(d_k)) V 的梯度行为"
    assert classify_side_question("这一步为什么必须先除以 sqrt(d_k)？我前置方差推导卡住了", main_context=main_ctx) == SIDE_KIND_BLOCKING_PREREQ
    assert classify_side_question("softmax 是什么意思？", main_context=main_ctx) == SIDE_KIND_QUICK_LOOKUP
    assert classify_side_question("What does KL divergence stand for?", main_context=main_ctx) == SIDE_KIND_QUICK_LOOKUP
    assert classify_side_question("顺便问一下，Transformer 最早论文发表时的硬件配置是啥？", main_context=main_ctx) == SIDE_KIND_PARKED_TANGENT
    assert classify_side_question("By the way, save for later: how do B+ trees compare with LSM trees?", main_context=main_ctx) == SIDE_KIND_PARKED_TANGENT
    assert classify_side_question("数据库 B+ 树和 LSM 树在磁盘写放大上各有什么优缺点？", main_context=main_ctx) == SIDE_KIND_PARKED_TANGENT

    async with sessions.begin() as db:
        conv = ChatConversation(id=301, user_id=1, title="Attention 推导", updated_at=BASE_NOW)
        db.add(conv)
        await db.flush()

        # Blocking prereq & quick lookup do NOT park or create tasks
        prereq_res = await park_side_question(
            db, 1, question="为什么这里需要独立同分布假设才能推导方差？",
            conversation_id=301, main_question_id="msg-42",
            main_context=main_ctx, return_checkpoint="停在方差展开第 2 步", now=BASE_NOW,
        )
        assert prereq_res["side_kind"] == SIDE_KIND_BLOCKING_PREREQ
        assert prereq_res["action"] == "explain_immediately"
        assert prereq_res["parked"] is False
        assert prereq_res["creates_todo"] is False

        lookup_res = await park_side_question(
            db, 1, question="softmax 是什么意思？",
            conversation_id=301, main_question_id="msg-42",
            main_context=main_ctx, return_checkpoint="停在方差展开第 2 步", now=BASE_NOW,
        )
        assert lookup_res["side_kind"] == SIDE_KIND_QUICK_LOOKUP
        assert lookup_res["action"] == "brief_answer_and_return"
        assert lookup_res["parked"] is False

        # Parked tangent stores linked to conversation_id & main_question_id & checkpoint, 0 Tasks created!
        parked_res = await park_side_question(
            db, 1, question="顺便记一下，以后想对比 FlashAttention 的 SRAM 分块策略",
            conversation_id=301, main_question_id="msg-42",
            main_context=main_ctx, return_checkpoint="停在方差展开第 2 步", now=BASE_NOW,
        )
        assert parked_res["side_kind"] == SIDE_KIND_PARKED_TANGENT
        assert parked_res["parked"] is True
        assert parked_res["creates_todo"] is False
        assert parked_res["return_checkpoint"]["conversation_id"] == 301
        assert parked_res["return_checkpoint"]["main_question_id"] == "msg-42"
        assert parked_res["return_checkpoint"]["return_checkpoint"] == "停在方差展开第 2 步"
        assert parked_res["thread"]["status"] == "parked"
        assert parked_res["thread"]["messages"] == []  # internal checkpoint metadata hidden from UI messages

        task_count = await db.scalar(select(func.count(Task.id)))
        assert task_count == 0

        # Only surfaces when relevant (same conversation or matching topic), not for unrelated topics
        unrelated = await list_relevant_parked_tangents(db, 1, conversation_id=999, current_topic="法语动词变位")
        assert unrelated == []
        relevant_same_conv = await list_relevant_parked_tangents(db, 1, conversation_id=301)
        assert len(relevant_same_conv) == 1
        relevant_by_topic = await list_relevant_parked_tangents(db, 1, current_topic="FlashAttention SRAM")
        assert len(relevant_by_topic) == 1

        # Closing/returning from a side thread preserves main problem & return checkpoint even after distill
        side_row = await db.get(ChatSideThread, parked_res["thread"]["id"])
        side_row.messages_json = [
            *side_row.messages_json,
            {"role": "user", "content": "FlashAttention 是怎么减少 HBM 读写的？"},
            {"role": "assistant", "content": "通过分块计算把 Q/K/V 留在片上 SRAM，避免写回完整注意力矩阵。"},
        ]
        await distill_side_thread(db, 1, side_row, requested_status="resolved")
        returned = await close_and_return_to_main(db, 1, side_row, requested_status="resolved", now=BASE_NOW)
        assert returned["return_to_main"]["conversation_id"] == 301
        assert returned["return_to_main"]["main_question_id"] == "msg-42"
        assert returned["return_to_main"]["return_checkpoint"] == "停在方差展开第 2 步"
        assert returned["return_to_main"]["return_route"] == "/conversations/301"
        assert returned["return_to_main"]["draft_preserved"] is True
        assert len(serialize_side_thread(side_row)["messages"]) == 2
        assert extract_return_checkpoint(side_row)["main_question_id"] == "msg-42"


# ---------------------------------------------------------------------------
# D15 & D16: Desktop SQLite Wakeup Contract (60s interval bypassed immediately!)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_d15_sqlite_wakeup_bypasses_60s_poll_sleep_and_scans_zero_raw_chat(sessions):
    """Exact 1.2 Runbook test: interval=60s on CoachIdleDigestWorker(retry_only=True),
    first wakeup check MUST execute immediately without waiting 60s, with 0 raw chat scan.
    """
    first_check_event = asyncio.Event()
    settlement_called = False

    async def fake_digest_iter(sf, *, limit=8, retry_only=False):
        assert retry_only is True
        return {"attempted": 0, "digested": 0, "failed": 0}

    async def fake_settlement_iter(*args, **kwargs):
        nonlocal settlement_called
        settlement_called = True
        return {"attempted": 0, "settled": 0, "failed": 0}

    async def fake_run_due_handoffs(sf, *, limit=4, **kwargs):
        first_check_event.set()
        return {"checked": 0, "ai_calls": 0, "outcomes": {}, "items": []}

    worker = CoachIdleDigestWorker(sessions, interval=60.0, batch_size=4, retry_only=True)
    register_idle_digest_worker(worker)

    with (
        patch.object(worker_mod, "run_idle_digest_iteration", side_effect=fake_digest_iter),
        patch.object(worker_mod, "run_idle_settlement_iteration", side_effect=fake_settlement_iter),
        patch("app.services.handoff_refinement.run_due_handoffs", side_effect=fake_run_due_handoffs),
    ):
        started = time.monotonic()
        worker.start()
        assert trigger_recovery_wakeup(reason="startup") is True
        await asyncio.wait_for(first_check_event.wait(), timeout=2.0)
        elapsed = time.monotonic() - started
        await worker.stop()

    assert elapsed < 2.0  # Definitely did NOT wait 60 seconds!
    assert settlement_called is False  # Zero raw chat scan in retry_only=True mode!
    metrics = worker.wakeup_metrics()
    assert metrics["retry_only"] is True
    assert metrics["interval"] == 60.0
    assert metrics["check_count"] == 1
    assert metrics["first_check_latency_ms"] is not None
    assert metrics["first_check_latency_ms"] < 2000.0

    # Disabled worker -> returns False without spawning any timer or worker
    register_idle_digest_worker(None)
    assert trigger_idle_digest_wakeup("resume") is False
    assert trigger_recovery_wakeup(reason="resume") is False


@pytest.mark.asyncio
async def test_d16_wakeup_coalescing_max_one_followup_single_writer_and_stop_precedence(sessions):
    in_flight = 0
    max_concurrent = 0
    batch_runs = 0
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    second_done = asyncio.Event()

    async def fake_digest_iter(sf, *, limit=8, retry_only=False):
        nonlocal in_flight, max_concurrent, batch_runs
        in_flight += 1
        max_concurrent = max(max_concurrent, in_flight)
        batch_runs += 1
        current_run = batch_runs
        if current_run == 1:
            first_started.set()
            await release_first.wait()
        in_flight -= 1
        if current_run == 2:
            second_done.set()
        return {"attempted": 0, "digested": 0, "failed": 0}

    async def fake_handoffs(sf, *, limit=4, **kwargs):
        return {"checked": 0, "ai_calls": 0, "outcomes": {}, "items": []}

    worker = CoachIdleDigestWorker(sessions, interval=60.0, retry_only=True)
    with (
        patch.object(worker_mod, "run_idle_digest_iteration", side_effect=fake_digest_iter),
        patch("app.services.handoff_refinement.run_due_handoffs", side_effect=fake_handoffs),
    ):
        worker.start()
        worker.trigger_wakeup("startup")
        await asyncio.wait_for(first_started.wait(), timeout=2.0)

        # Burst 5 wakeup signals while batch #1 is draining -> must coalesce into AT MOST 1 follow-up batch!
        for i in range(5):
            assert worker.trigger_wakeup(f"burst-{i}") is True
        release_first.set()

        await asyncio.wait_for(second_done.wait(), timeout=2.0)
        await asyncio.sleep(0.05)
        await worker.stop()

    assert max_concurrent == 1  # Strict single writer
    assert batch_runs == 2  # Initial batch + at most 1 follow-up batch

    # Stop precedence: once stopping is signaled, wakeup MUST NOT trigger another batch
    ran_after_stop = False

    async def should_not_run(*args, **kwargs):
        nonlocal ran_after_stop
        ran_after_stop = True
        return {"attempted": 0, "digested": 0, "failed": 0}

    worker2 = CoachIdleDigestWorker(sessions, interval=60.0, retry_only=True)
    with (
        patch.object(worker_mod, "run_idle_digest_iteration", side_effect=should_not_run),
        patch("app.services.handoff_refinement.run_due_handoffs", side_effect=fake_handoffs),
    ):
        worker2._stopping.set()
        assert worker2.trigger_wakeup("after_stop") is False
        await worker2._run()
    assert ran_after_stop is False


# ---------------------------------------------------------------------------
# F9 & D15-D16: Next-Day Handoff Expiry, Outcomes, Fencing, Idempotency
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_f9_next_day_recovery_does_not_mark_expired_job_completed_or_backdate(sessions):
    day1 = datetime(2026, 12, 11, 21, 0, 0)
    day2 = datetime(2026, 12, 12, 9, 0, 0)

    async with sessions.begin() as db:
        db.add(ChatConversation(id=701, user_id=1, title="反向传播链式法则", updated_at=day1))
        await db.flush()
        checkpoint = await prepare_handoff(
            db, 1, conversation_id=701, timezone="UTC", now=day1, immediate=True,
        )
        assert checkpoint["status"] == "ready"
        assert checkpoint["generated_by"] == "heuristic"
        assert checkpoint["study_date"] == "2026-12-11"
        assert checkpoint["refinement_outcome"] == REFINEMENT_OUTCOME_PENDING
        # Add a valid user directive before closing desktop on Day 1
        edited = await apply_chat_instruction(
            db, 1, checkpoint, "明天先手推一次两层网络反向传播", timezone="UTC", now=day1,
        )
        assert edited["applied"] is True

    # Day 2 offline open BEFORE any worker run: recovers Day 1 checkpoint & directive with 0 network/AI
    async with sessions() as db:
        offline_view = await current_handoff(db, 1, conversation_id=701, timezone="UTC", now=day2)
        assert offline_view is not None
        assert offline_view["study_date"] == "2026-12-11"
        assert offline_view["is_today"] is False
        assert offline_view["generated_by"] == "heuristic"
        assert offline_view["handoff"]["next_step"] == "明天先手推一次两层网络反向传播"

    # Day 2 wakeup runs run_due_handoffs -> F9 MUST NOT mark job completed or call AI or alter study_date!
    stub = _CountingStubProvider({"stage": "should_not_run", "next_lesson": "x", "next_step": "y"})

    async def _factory(db, user_id, scenario=None):
        return stub

    summary1 = await run_due_handoffs(sessions, now=day2, create_provider_fn=_factory)
    assert stub.calls == 0
    assert summary1["checked"] == 1
    assert summary1["ai_calls"] == 0
    assert summary1["outcomes"][REFINEMENT_OUTCOME_SKIPPED_EXPIRED] == 1
    assert summary1["items"][0]["job_status"] == "expired"
    assert summary1["items"][0]["job_status"] != "completed"
    assert summary1["items"][0]["refinement_outcome"] == REFINEMENT_OUTCOME_SKIPPED_EXPIRED
    assert summary1["items"][0]["generated_by"] == "heuristic"
    assert summary1["items"][0]["study_date"] == "2026-12-11"

    async with sessions() as db:
        job = await db.scalar(select(AgentJob).where(AgentJob.user_id == 1, AgentJob.agent == "daily_handoff"))
        assert job.status == "expired"
        assert job.result["study_date"] == "2026-12-11"
        assert job.result["generated_by"] == "heuristic"
        assert job.result["refinement_outcome"] == REFINEMENT_OUTCOME_SKIPPED_EXPIRED

        recovered = await current_handoff(db, 1, conversation_id=701, timezone="UTC", now=day2)
        assert recovered is not None
        assert recovered["study_date"] == "2026-12-11"
        assert recovered["is_today"] is False
        assert recovered["refinement_outcome"] == REFINEMENT_OUTCOME_SKIPPED_EXPIRED
        assert recovered["handoff"]["next_step"] == "明天先手推一次两层网络反向传播"

    # Repeated wakeups on Day 2 are strictly idempotent (0 checks, 0 AI calls)
    summary2 = await run_due_handoffs(sessions, now=day2 + timedelta(minutes=5), create_provider_fn=_factory)
    assert summary2["checked"] == 0
    assert summary2["ai_calls"] == 0
    assert stub.calls == 0


@pytest.mark.asyncio
async def test_d16_offline_recovery_idempotency_budget_and_late_ai_fencing(sessions):
    now = datetime(2026, 12, 12, 10, 0, 0)

    # 1. Same-day offline -> skipped_offline -> online -> refined once -> repeated wakeup = 0 extra calls
    async with sessions.begin() as db:
        db.add(ChatConversation(id=801, user_id=1, title="贝叶斯更新", updated_at=now))
        await db.flush()
        await prepare_handoff(db, 1, conversation_id=801, timezone="UTC", now=now, immediate=True)

    offline_summary = await run_due_handoffs(sessions, now=now, offline=True)
    assert offline_summary["outcomes"][REFINEMENT_OUTCOME_SKIPPED_OFFLINE] == 1
    assert offline_summary["ai_calls"] == 0

    provider = _CountingStubProvider({
        "stage": "概率推断 · 贝叶斯更新",
        "next_lesson": "共轭先验与后验推导",
        "completed": ["理清似然与先验相乘的直觉"],
        "pending_verification": ["手算一次 Beta-Binomial 后验更新"],
        "next_step": "明天先用硬币例子手算一次 Beta 后验更新。",
    })

    async def _factory(db, user_id, scenario=None):
        return provider

    online_time = now + timedelta(minutes=3)
    refined_summary = await run_due_handoffs(sessions, now=online_time, create_provider_fn=_factory)
    assert refined_summary["outcomes"][REFINEMENT_OUTCOME_REFINED] == 1
    assert provider.calls == 1

    # Repeated wakeups for the same valid input -> 0 duplicate model charges!
    repeat_summary = await run_due_handoffs(sessions, now=online_time + timedelta(minutes=1), create_provider_fn=_factory)
    assert repeat_summary["checked"] == 0
    assert provider.calls == 1

    async with sessions() as db:
        view = await current_handoff(db, 1, conversation_id=801, timezone="UTC", now=online_time)
        assert view["generated_by"] == "ai"
        assert view["refinement_outcome"] == REFINEMENT_OUTCOME_REFINED
        assert view["job_status"] == "completed"

    # 2. Budget exhausted -> skipped_budget, 0 AI calls, safe heuristic preserved
    async with sessions.begin() as db:
        db.add(ChatConversation(id=802, user_id=2, title="图论最短路", updated_at=now))
        db.add(AgentJob(
            id="budget-exhausted-u2",
            user_id=2,
            agent="study_brief_gen",
            status="completed",
            started_at=now,
            result={"usage": {"run_model_calls": settings.AGENT_KERNEL_DAILY_MODEL_CALLS_PER_USER}},
        ))
        await db.flush()
        await prepare_handoff(db, 2, conversation_id=802, timezone="UTC", now=now, immediate=True)

    budget_provider = _CountingStubProvider({"stage": "x", "next_lesson": "y", "next_step": "z"})

    async def _budget_factory(db, user_id, scenario=None):
        return budget_provider

    budget_summary = await run_due_handoffs(sessions, now=now, create_provider_fn=_budget_factory)
    assert budget_provider.calls == 0
    assert budget_summary["outcomes"][REFINEMENT_OUTCOME_SKIPPED_BUDGET] == 1
    async with sessions() as db:
        u2_view = await current_handoff(db, 2, conversation_id=802, timezone="UTC", now=now)
        assert u2_view["generated_by"] == "heuristic"
        assert u2_view["refinement_outcome"] == REFINEMENT_OUTCOME_SKIPPED_BUDGET

    # 3. Late AI refinement concurrent with user edit/revocation NEVER overwrites newer user directive
    async with sessions.begin() as db:
        db.add(ChatConversation(id=803, user_id=1, title="动态规划状态转移", updated_at=now))
        await db.flush()
        dp_view = await prepare_handoff(
            db, 1, conversation_id=803, timezone="UTC", now=now, immediate=True,
        )

    late_provider = _CountingStubProvider({
        "stage": "late_ai",
        "next_lesson": "late_ai_lesson",
        "next_step": "LATE AI SHOULD NOT OVERWRITE",
    })
    orig_chat = late_provider.chat

    async def _edit_during_ai(**kwargs):
        async with sessions.begin() as edit_db:
            await change_next_step(
                edit_db,
                1,
                HandoffNextStep(
                    scope_key=dp_view["scope_key"],
                    study_date=dp_view["study_date"],
                    expected_version=dp_view["version"],
                    next_step="用户刚改的最新计划：先做背包问题",
                ),
                timezone="UTC",
                now=now,
            )
        return await orig_chat(**kwargs)

    late_provider.chat = _edit_during_ai

    async def _late_factory(db, user_id, scenario=None):
        return late_provider

    race_summary = await run_due_handoffs(sessions, now=now, create_provider_fn=_late_factory)
    assert late_provider.calls == 1
    assert race_summary["outcomes"][REFINEMENT_OUTCOME_RULE_FALLBACK] == 1
    async with sessions() as db:
        after_race = await current_handoff(db, 1, conversation_id=803, timezone="UTC", now=now)
        assert after_race["handoff"]["next_step"] == "用户刚改的最新计划：先做背包问题"
        assert after_race["next_step_overridden"] is True
        assert after_race["refinement_outcome"] == REFINEMENT_OUTCOME_RULE_FALLBACK
        assert after_race["refinement_reason"] == "superseded_by_newer_user_edit"
        assert after_race["job_status"] == "skipped"
