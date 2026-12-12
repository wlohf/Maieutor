"""Deterministic bounded-autonomy policy for coach interventions.

Coach 可以主动响应事件，但必须先经过用户偏好、免打扰、冷却、每日上限和反馈学习约束。
生成内容只进入 nudge/workflow 草稿，真正写入学习数据仍交给确认式执行链路。
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from app.services.coach_intervention_service import intent_keys
from app.services.coach_time_service import is_quiet_time
from app.utils.utc import to_db_utc, to_utc_iso, utc_now_db


DEFAULT_ALLOWED_CHANNELS = ["chat_inline", "in_app_nudge", "agent_panel"]
SUPPORTED_CHANNELS = [*DEFAULT_ALLOWED_CHANNELS, "desktop_notification", "silent_prep"]
NEGATIVE_OUTCOMES = {"dismissed", "too_disruptive", "too_hard", "too_easy", "irrelevant", "not_my_style", "abandoned", "later", "snoozed"}
FOCUS_EXEMPT_EVENT_TYPES = frozenset({
    "pomodoro.alarm",
    "timer.alarm",
    "system.save_failed",
    "storage.save_failed",
    "sync.save_failed",
})
FOCUS_EXEMPT_CATEGORIES = frozenset({"user_initiated", "user_alarm", "save_error"})


def is_focus_protected_snapshot(
    event: dict[str, Any],
    snapshot: dict[str, Any],
) -> tuple[bool, str | None]:
    """Read focus-protection status from snapshot/event without any DB or clock I/O."""
    payload = event.get("payload") or {}
    coach_state = snapshot.get("coach") or {}
    for candidate in (
        snapshot.get("focus_protection"),
        coach_state.get("focus_protection"),
        payload.get("focus_protection"),
    ):
        if isinstance(candidate, dict) and candidate.get("protected") is True:
            return True, str(candidate.get("reason") or "focus_protected")
    blocked = coach_state.get("intervention_blocks") or {}
    if isinstance(blocked, dict) and blocked.get("focus_protection"):
        return True, str(blocked["focus_protection"])
    return False, None


def is_focus_exempt_event(
    event: dict[str, Any],
    *,
    is_reactive_chat: bool = False,
) -> bool:
    """User-initiated questions, user-set Pomodoro alarms, and save-failure alerts are never suppressed."""
    if is_reactive_chat:
        return True
    payload = event.get("payload") or {}
    if event.get("user_initiated") is True or payload.get("user_initiated") is True:
        return True
    event_type = str(event.get("event_type") or "")
    if event_type in FOCUS_EXEMPT_EVENT_TYPES:
        return True
    category = str(payload.get("category") or event.get("category") or "")
    if category in FOCUS_EXEMPT_CATEGORIES:
        return True
    return False


def should_suppress_during_focus(
    event_kind: str,
    focus_protection: dict[str, Any] | None,
    *,
    category: str | None = None,
    user_initiated: bool = False,
    allow_silent_prep: bool = True,
) -> dict[str, Any]:
    """Pure checkpoint decision for unrelated reminders during focus protection."""
    if user_initiated or category == "user_initiated":
        return {"action": "allow", "reason": "user_initiated_exempt"}
    if category == "user_alarm" or event_kind in {"pomodoro.alarm", "timer.alarm"}:
        return {"action": "allow", "reason": "user_alarm_exempt"}
    if category == "save_error" or event_kind in {"system.save_failed", "storage.save_failed", "sync.save_failed"}:
        return {"action": "allow", "reason": "save_error_exempt"}
    if not isinstance(focus_protection, dict) or focus_protection.get("protected") is not True:
        return {"action": "allow", "reason": "not_focus_protected"}

    reason = str(focus_protection.get("reason") or "focus_protected")
    if event_kind in {"review_reminder", "note_probe", "note_diag", "desktop_notification", "bubble_nudge"}:
        action = "silent_prep" if (allow_silent_prep and event_kind == "bubble_nudge") else "drop"
        return {"action": action, "reason": f"focus_protected:{reason}"}
    return {
        "action": "silent_prep" if allow_silent_prep else "drop",
        "reason": f"focus_protected:{reason}",
    }


def default_coach_preferences() -> dict[str, Any]:
    return {
        "enabled": True,
        "proactive_enabled": False,
        "silent_reflection_enabled": True,
        "memory_compaction_mode": "semi_auto",
        "cross_domain_transfer_enabled": True,
        "last_awakened_at": None,
        "proactivity_level": "quiet",
        "ai_judgement_enabled": True,
        "sleep_consolidation_enabled": True,
        "review_reminder_enabled": True,
        "review_reminder_time": "20:00",
        "desktop_notifications_enabled": False,
        "time_zone": "UTC",
        "time_zone_auto": True,
        "quiet_hours_start": None,
        "quiet_hours_end": None,
        "max_nudges_per_day": 0,
        "min_minutes_between_nudges": 60,
        "allowed_channels": DEFAULT_ALLOWED_CHANNELS.copy(),
        "disabled_skill_ids": [],
    }


def _parse_iso_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return to_db_utc(value)
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return to_db_utc(parsed)
    except Exception:
        return None


def _event_skill(event: dict[str, Any], snapshot: dict[str, Any]) -> tuple[str | None, str]:
    event_type = str(event.get("event_type") or "")
    payload = event.get("payload") or {}
    text = str(payload.get("text") or payload.get("message") or "").lower()
    risk_flags = snapshot.get("risk_flags") or {}
    due_review_count = int((snapshot.get("review") or {}).get("due_review_count") or 0)
    today_completed_pomodoros = int((snapshot.get("learning") or {}).get("today_completed_pomodoros") or 0)

    if event_type == "chat.frustration_detected":
        return "frustration_support", "explicit_chat_frustration"
    if event_type == "chat.overload_detected":
        return "minimum_next_step", "explicit_chat_overload"
    if event_type == "chat.low_motivation_detected":
        return "low_motivation", "explicit_chat_emotion"
    if event_type == "learning.priority_detected":
        return "learning_priority", "high_value_learning_candidate"
    if event_type in {"plan.day_started_without_plan", "plan.collapsed"} or (
        event_type in {"app.evaluate", "app.inactive_returned"} and risk_flags.get("no_daily_plan")
    ):
        return "planning_rescue", "planning_missing"
    if event_type in {"pomodoro.completed", "session.meaningful_completed"}:
        return "reflection_prompt", "completed_focus_session"
    if any(word in text for word in ["学不进去", "不想学", "没动力", "坚持不下去", "太累了", "不想继续", "cannot study", "can't study"]):
        return "low_motivation", "text_low_motivation"
    if any(word in text for word in ["我很差", "很失败", "做不到", "崩溃", "烦死", "气死", "废物", "frustrated", "hopeless"]):
        return "frustration_support", "text_frustration"
    if any(word in text for word in ["太多了", "不知道先做什么", "无从下手", "来不及", "任务太多", "overwhelmed", "too much"]):
        return "minimum_next_step", "text_overload"
    if event_type in {"pomodoro.interrupted", "pomodoro.distracted"}:
        return "restart_after_interruption", "pomodoro_stopped"
    if event_type in {"task.overdue", "app.inactive_returned"} and (
        int((snapshot.get("tasks") or {}).get("overdue_task_count") or 0) > 0
        or due_review_count > 0
    ):
        return "minimum_next_step", "resume_or_overdue"
    if event_type == "review.debt_high" or risk_flags.get("review_debt_high") or due_review_count >= 6:
        return "review_debt_rescue", "review_due_threshold"
    return None, "no_matching_skill"


def _select_channel(event: dict[str, Any], preferences: dict[str, Any], skill_id: str | None) -> str:
    event_type = str(event.get("event_type") or "")
    source = str(event.get("source") or "")
    requested = str(event.get("channel") or "")
    if requested and not event.get("_automated", False):
        channel = requested
    elif source == "chat" and event_type.startswith("chat.") and not event.get("_automated", False):
        channel = "chat_inline"
    elif source in {"agent", "agent_panel"}:
        channel = "agent_panel"
    elif skill_id in {"review_debt_rescue", "learning_priority"}:
        channel = "agent_panel"
    else:
        channel = "in_app_nudge"

    allowed = preferences.get("allowed_channels") or DEFAULT_ALLOWED_CHANNELS
    if not isinstance(allowed, list) or not allowed:
        allowed = DEFAULT_ALLOWED_CHANNELS
    if channel == "desktop_notification" and preferences.get("desktop_notifications_enabled") is not True:
        return "silent_prep"
    if channel not in allowed:
        channel = next((item for item in allowed if item in SUPPORTED_CHANNELS and item != "desktop_notification"), "silent_prep")
    return channel


def _recent_negative_count(skill_id: str, recent_feedback: list[dict[str, Any]]) -> int:
    count = 0
    for item in recent_feedback:
        if item.get("skill_id") != skill_id:
            continue
        if item.get("outcome") in NEGATIVE_OUTCOMES:
            count += 1
    return count


def _snoozed_until(skill_id: str, recent_feedback: list[dict[str, Any]], now: datetime) -> datetime | None:
    latest: datetime | None = None
    for item in recent_feedback:
        if item.get("skill_id") != skill_id:
            continue
        if item.get("outcome") not in {"later", "snoozed"}:
            continue
        snooze_until = _parse_iso_datetime(item.get("snooze_until"))
        if snooze_until and now < snooze_until and (latest is None or snooze_until > latest):
            latest = snooze_until
    return latest


def _skill_stat_score(stat: dict[str, Any], channel: str, event_type: str) -> tuple[int, int]:
    exactness = 0
    if str(stat.get("channel") or "") == channel:
        exactness += 2
    elif not stat.get("channel"):
        exactness += 1
    if str(stat.get("event_type") or "") == event_type:
        exactness += 2
    elif not stat.get("event_type"):
        exactness += 1
    total = sum(int(stat.get(key) or 0) for key in (
        "shown_count", "accepted_count", "started_count", "completed_count", "helpful_count",
        "abandoned_count", "dismissed_count", "too_disruptive_count",
    ))
    return exactness, total


def _stat_for_skill(
    skill_id: str,
    channel: str,
    event_type: str,
    skill_stats: list[dict[str, Any]] | None,
) -> dict[str, Any] | None:
    matches: list[dict[str, Any]] = []
    for item in skill_stats or []:
        if item.get("skill_id") != skill_id:
            continue
        stat_channel = str(item.get("channel") or "")
        stat_event_type = str(item.get("event_type") or "")
        if stat_channel and stat_channel != channel:
            continue
        if stat_event_type and stat_event_type != event_type:
            continue
        matches.append(item)
    if not matches:
        return None
    return max(matches, key=lambda item: _skill_stat_score(item, channel, event_type))


def _positive_signal(stat: dict[str, Any] | None) -> str | None:
    if not stat:
        return None
    shown = max(1, int(stat.get("shown_count") or 0))
    positive = sum(int(stat.get(key) or 0) for key in ("accepted_count", "started_count", "completed_count", "helpful_count"))
    if positive >= 2 and positive / shown >= 0.5:
        return f"历史反馈偏正向 positive={positive}, shown={shown}"
    return None


def evaluate_coach_policy(
    event: dict[str, Any],
    snapshot: dict[str, Any],
    preferences: dict[str, Any] | None,
    recent_feedback: list[dict[str, Any]],
    skill_stats: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return a deterministic intervention decision before any skill generation."""

    now = _parse_iso_datetime(snapshot.get("generated_at")) or utc_now_db()
    prefs = {**default_coach_preferences(), **(preferences or {})}
    if not prefs.get("enabled", True):
        return {
            "should_intervene": False,
            "intervention_type": None,
            "priority": "low",
            "skill_id": None,
            "channel": None,
            "cooldown_until": None,
            "reason": "coach_disabled",
            "evidence": ["Coach 已关闭"],
            "requires_confirmation": False,
        }

    # Quiet applies to every unsolicited Coach nudge, not only worker-origin
    # nudges. The legacy focus-completed event path must obey it too.
    is_chat_event = (str(event.get("source") or "") == "chat" and
                     str(event.get("event_type") or "").startswith("chat.") and
                     not event.get("_automated", False))
    if not is_chat_event and not prefs.get("proactive_enabled", False):
        return {
            "should_intervene": False,
            "intervention_type": "nudge",
            "priority": "low",
            "skill_id": None,
            "channel": None,
            "cooldown_until": None,
            "reason": "proactive_disabled",
            "evidence": ["用户未开启主动检查"],
            "requires_confirmation": False,
        }

    skill_id, match_reason = _event_skill(event, snapshot)
    if not skill_id:
        return {
            "should_intervene": False,
            "intervention_type": None,
            "priority": "low",
            "skill_id": None,
            "channel": None,
            "cooldown_until": None,
            "reason": match_reason,
            "evidence": [],
            "requires_confirmation": False,
        }

    disabled = prefs.get("disabled_skill_ids") or []
    if isinstance(disabled, list) and skill_id in disabled:
        return {
            "should_intervene": False,
            "intervention_type": "nudge",
            "priority": "low",
            "skill_id": skill_id,
            "channel": None,
            "cooldown_until": None,
            "reason": "skill_disabled",
            "evidence": [f"{skill_id} 已被关闭"],
            "requires_confirmation": False,
        }

    coach_state = snapshot.get("coach") or {}
    is_proactive = not is_chat_event
    payload = event.get("payload") or {}
    cid = payload.get("commitment_id")
    commitment_exhausted = bool(is_proactive and cid and (
        int((coach_state.get("commitment_push_counts") or {}).get(cid, 0)) >= 2
        or cid in (coach_state.get("commitment_push_stopped") or [])))
    snoozed_until = _snoozed_until(skill_id, recent_feedback, now)
    if snoozed_until and not commitment_exhausted and not is_chat_event:
        return {
            "should_intervene": False,
            "intervention_type": "nudge",
            "priority": "low",
            "skill_id": skill_id,
            "channel": None,
            "cooldown_until": to_utc_iso(snoozed_until),
            "reason": "snoozed",
            "evidence": [f"{skill_id} 已稍后提醒，直到 {snoozed_until.strftime('%H:%M')}"],
            "requires_confirmation": False,
        }

    channel = _select_channel(event, prefs, skill_id)
    if commitment_exhausted:
        channel = "silent_prep"
    if (event.get("payload") or {}).get("delivery_mode") == "silent_prep" and event.get("_automated"):
        channel = "silent_prep"
    is_reactive_chat = is_chat_event and channel == "chat_inline"
    focus_protected, focus_reason = is_focus_protected_snapshot(event, snapshot)
    focus_exempt = is_focus_exempt_event(event, is_reactive_chat=is_reactive_chat)
    focus_downgraded = False
    if focus_protected and not focus_exempt:
        is_note_probe = bool(
            payload.get("diagnosis_probe_id")
            or payload.get("candidate_kind") in ("note_diag", "note_probe", "note_diagnosis")
        )
        if is_note_probe or payload.get("drop_during_focus") or not prefs.get("silent_reflection_enabled", True):
            return {
                "should_intervene": False,
                "intervention_type": "nudge",
                "priority": "low",
                "skill_id": skill_id,
                "channel": None,
                "cooldown_until": None,
                "reason": "focus_protected",
                "evidence": [f"focus_protected:{focus_reason or 'focusing'}"],
                "requires_confirmation": False,
            }
        channel = "silent_prep"
        focus_downgraded = True
    if not is_reactive_chat and channel != "silent_prep" and is_quiet_time(
        now, time_zone=prefs.get("time_zone"), start=prefs.get("quiet_hours_start"), end=prefs.get("quiet_hours_end"),
    ):
        return {"should_intervene": False, "intervention_type": "nudge", "priority": "low",
                "skill_id": skill_id, "channel": channel, "cooldown_until": None, "reason": "quiet_hours",
                "evidence": ["当前处于免打扰时段"], "requires_confirmation": False}

    severity = str(event.get("severity") or "info")
    priority = "high" if severity in {"warning", "high", "critical"} else "medium"
    if skill_id == "review_debt_rescue" and int((snapshot.get("review") or {}).get("due_review_count") or 0) >= 10:
        priority = "high"
    elif skill_id == "learning_priority":
        candidate_score = float((event.get("payload") or {}).get("score") or 0.0)
        priority = "high" if candidate_score >= 0.55 else "medium"
    if channel == "agent_panel":
        priority = "low" if priority == "medium" else priority

    downgraded = commitment_exhausted or focus_downgraded
    if is_proactive and channel != "silent_prep" and skill_id != "planning_rescue" and severity != "critical":
        kind = (event.get("payload") or {}).get("candidate_kind")
        counts = coach_state.get("ignored_after_shown_by_kind" if kind else "ignored_after_shown_by_skill") or {}
        if int(counts.get(kind or skill_id) or 0) >= 2:
            channel, downgraded = "silent_prep", True
    last_nudge_at = _parse_iso_datetime(coach_state.get("last_nudge_at"))
    min_minutes = max(0, int(prefs.get("min_minutes_between_nudges") if prefs.get("min_minutes_between_nudges") is not None else 60))
    if last_nudge_at and min_minutes > 0 and not is_reactive_chat and channel != "silent_prep":
        cooldown_until = last_nudge_at + timedelta(minutes=min_minutes)
        if now < cooldown_until:
            return {
                "should_intervene": False,
                "intervention_type": "nudge",
                "priority": priority,
                "skill_id": skill_id,
                "channel": channel,
                "cooldown_until": to_utc_iso(cooldown_until),
                "reason": "cooldown_active",
                "evidence": [f"距离上次 Coach nudge 未满 {min_minutes} 分钟"],
                "requires_confirmation": False,
            }

    if is_proactive:
        from app.services.coach_proactivity_service import nudge_cap
        concept = payload.get("concept_id")
        identities = intent_keys(payload, skill_id)
        reason, until = None, None
        for feedback in coach_state.get("irrelevant_feedback") or []:
            stamp = _parse_iso_datetime(feedback.get("recorded_at"))
            if concept is not None and str(feedback.get("concept_id")) == str(concept) and stamp and now < stamp + timedelta(days=14):
                reason, until = "concept_irrelevant_cooldown", stamp + timedelta(days=14)
                break
        for item in coach_state.get("recent_nudges") or []:
            stamp = _parse_iso_datetime(item.get("created_at"))
            if stamp and stamp <= now < stamp + timedelta(days=3) and item.get("skill_id") == skill_id and str(item.get("concept_id")) == str(concept):
                reason, until = reason or "skill_concept_cooldown", until or stamp + timedelta(days=3)
            if (stamp and stamp <= now < stamp + timedelta(days=3) and item.get("channel") != "silent_prep"
                    and identities.intersection(intent_keys(item, item.get("skill_id")))):
                reason, until = reason or "intent_cooldown", until or stamp + timedelta(days=3)
            if channel != "silent_prep" and item.get("channel") != "silent_prep" and payload.get("window_key") and item.get("window_key") == payload["window_key"]:
                reason = reason or "window_cap_reached"
        if coach_state.get("recent_f11") and (event.get("_automated") or payload.get("evening_window")) and "review" in identities:
            reason = reason or "recent_review_reminder"
        blocked = coach_state.get("intervention_blocks") or {}
        if "review" in identities and prefs.get("review_reminder_enabled") is False:
            reason = reason or "review_reminder_disabled"
        if payload.get("diagnosis_probe_id") or payload.get("candidate_kind") in ("note_diag", "note_probe", "note_diagnosis"):
            reason = reason or "note_candidate_only"
        if identities.intersection(intent_keys(snapshot.get("primary_focus") or {})):
            reason = reason or "primary_action_selected"
        reason = reason or next(
            (
                blocked[key]
                for key in sorted(identities)
                if key in blocked
                and not (
                    focus_downgraded
                    and channel == "silent_prep"
                    and str(blocked[key]).startswith("focus_protected")
                )
            ),
            None,
        )
        if channel != "silent_prep" and int(coach_state.get("today_proactive_count", coach_state.get("today_nudge_count")) or 0) >= nudge_cap(prefs):
            reason = "daily_cap_reached"
        if reason:
            return {"should_intervene": False, "intervention_type": "nudge", "priority": priority,
                    "skill_id": skill_id, "channel": channel, "cooldown_until": to_utc_iso(until) if until else None,
                    "reason": reason, "evidence": [reason], "requires_confirmation": False}

    today_count = int(coach_state.get("today_nudge_count") or 0)
    max_per_day = max(1, int(prefs.get("max_nudges_per_day") or 3))
    # Safety/priority classification must not bypass the user's hard daily
    # budget for unsolicited notifications (including legacy focus nudges).
    if not is_proactive and today_count >= max_per_day and not is_reactive_chat and channel != "silent_prep":
        return {
            "should_intervene": False,
            "intervention_type": "nudge",
            "priority": priority,
            "skill_id": skill_id,
            "channel": channel,
            "cooldown_until": None,
            "reason": "daily_cap_reached",
            "evidence": [f"今日已达到 {max_per_day} 次 Coach nudge 上限"],
            "requires_confirmation": False,
        }

    event_type = str(event.get("event_type") or "")
    learned_stat = _stat_for_skill(skill_id, channel, event_type, skill_stats)
    too_disruptive_count = int((learned_stat or {}).get("too_disruptive_count") or 0)
    disruptive_score = float((learned_stat or {}).get("recent_score") or 0.0)
    if (
        learned_stat
        and too_disruptive_count >= 2
        and disruptive_score <= -2.0
        and not is_reactive_chat
        and severity != "critical"
    ):
        return {
            "should_intervene": False,
            "intervention_type": "nudge",
            "priority": "low",
            "skill_id": skill_id,
            "channel": channel,
            "cooldown_until": None,
            "reason": "learned_disruption_feedback",
            "evidence": [f"{skill_id} 在 {channel} 已有 {too_disruptive_count} 次被标记太打扰"],
            "requires_confirmation": False,
        }

    negative_count = _recent_negative_count(skill_id, recent_feedback)
    if negative_count >= 2 and not str(event.get("event_type") or "").startswith("chat."):
        return {
            "should_intervene": False,
            "intervention_type": "nudge",
            "priority": "low",
            "skill_id": skill_id,
            "channel": channel,
            "cooldown_until": None,
            "reason": "recent_negative_feedback",
            "evidence": [f"近期已有 {negative_count} 次类似建议被延后或拒绝"],
            "requires_confirmation": False,
        }

    evidence = [match_reason]
    if focus_downgraded:
        evidence.append("focus_protected")
        if focus_reason:
            evidence.append(f"focus_reason={focus_reason}")
    if downgraded:
        evidence.append("auto_downgraded_to_silent_prep")
    if commitment_exhausted:
        evidence.append("commitment_push_exhausted")
    if skill_id == "review_debt_rescue":
        evidence.append(f"due_review_count={int((snapshot.get('review') or {}).get('due_review_count') or 0)}")
    if skill_id == "learning_priority":
        payload = event.get("payload") or {}
        evidence.append(f"task_type={str(payload.get('task_type') or 'unknown')}")
        evidence.append(f"priority_score={float(payload.get('score') or 0.0):.3f}")
    if skill_id == "restart_after_interruption":
        evidence.append(f"recent_interrupted_count={int((snapshot.get('learning') or {}).get('recent_interrupted_count') or 0)}")
    if skill_id == "planning_rescue":
        evidence.append(f"daily_plan_exists={bool((snapshot.get('daily_plan') or {}).get('has_content'))}")
    if skill_id == "reflection_prompt":
        evidence.append(f"today_completed_pomodoros={int((snapshot.get('learning') or {}).get('today_completed_pomodoros') or 0)}")
    positive_signal = _positive_signal(learned_stat)
    if positive_signal:
        evidence.append(positive_signal)

    return {
        "should_intervene": True,
        "intervention_type": "nudge",
        "priority": priority,
        "skill_id": skill_id,
        "channel": channel,
        "cooldown_until": None,
        "reason": "focus_protected_silent_prep" if focus_downgraded else "policy_allowed",
        "evidence": evidence,
        "requires_confirmation": False,
    }
