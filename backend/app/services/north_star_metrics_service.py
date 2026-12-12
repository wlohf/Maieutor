"""North-star metric aggregation over the immutable learning event ledger."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from statistics import median
from math import ceil
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.learning_event import LearningEvent
from app.services.learning_event_service import CanonicalEventType, normalize_learning_event_type


METRIC_DEFINITIONS_VERSION = 2
SEVEN_DAY_TRANSFER_LABEL = "七日异题表现"
STRICT_SCENARIO_TRANSFER_VERSION = 1
COLD_START_DIAGNOSTICS_VERSION = 1
DEFAULT_ATTRIBUTION_WINDOW_DAYS = 7
DEFAULT_RECOVERY_WINDOW_HOURS = 72
DEFAULT_REVIEW_GRACE_HOURS = 24
MIN_EFFECTIVE_STUDY_SECONDS = 15 * 60
DEFAULT_SUGGESTION_OBSERVATION_MINUTES = 30
FIRST_LESSON_INTERACTION_WINDOW_SECONDS = 180

_NOVEL_SCENARIO_LEVELS: frozenset[str] = frozenset(
    {
        "novel_scenario",
        "unfamiliar_scenario",
        "strict_novel_scenario",
        "far_transfer",
        "synthesis",
        "real_artifact_novel",
    }
)
_NON_NOVEL_VARIANT_LEVELS: frozenset[str] = frozenset(
    {
        "same_question",
        "recall",
        "numeric_variant",
        "paraphrase",
        "same_family",
        "near_variant",
    }
)
_REVOCATION_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "practice.revoked",
        "teaching.evidence.revoked",
        "evidence.revoked",
        "outcome.evidence.revoked",
    }
)


NORTH_STAR_METRIC_DEFINITIONS = {
    "suggestion_execution_rate": {
        "label": "建议已确认执行率",
        "numerator": "展示后 7 天内完成的可执行 Coach nudge 数；区分真实领域行为与用户确认",
        "denominator": "已完整经过 7 天归因窗口的可执行 Coach nudge 展示数",
        "unit": "percent",
    },
    "interruption_recovery_time": {
        "label": "中断恢复时长",
        "numerator": "每次成熟中断到下一次学习开始的分钟数",
        "denominator": "已完整经过 72 小时观察窗口的番茄钟中断数",
        "unit": "minutes",
    },
    "review_on_time_rate": {
        "label": "复习按时率",
        "numerator": "到期后 24 小时内完成的已成熟复习机会数",
        "denominator": "已完整经过 24 小时宽限期的排期复习机会数",
        "unit": "percent",
    },
    "weekly_effective_study_sessions": {
        "label": "每周有效学习时段数",
        "numerator": "完成且时长至少 15 分钟的番茄钟数",
        "denominator": "当前自然周；同时返回所选窗口内每周计数",
        "unit": "sessions",
    },
}


def validate_metric_time_zone(time_zone: str) -> str:
    """Validate an IANA zone even though legacy timestamps are naive values."""

    candidate = str(time_zone or "").strip() or "UTC"
    try:
        ZoneInfo(candidate)
    except ZoneInfoNotFoundError as exc:
        raise ValueError("time_zone 必须是有效的 IANA 时区，例如 Asia/Tokyo") from exc
    return candidate


def _as_datetime(value: Any, *, zone: ZoneInfo | None = None) -> datetime | None:
    if isinstance(value, datetime):
        return value.astimezone(zone).replace(tzinfo=None) if value.tzinfo and zone else value.replace(tzinfo=None) if value.tzinfo else value
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed.astimezone(zone).replace(tzinfo=None) if parsed.tzinfo and zone else parsed.replace(tzinfo=None) if parsed.tzinfo else parsed


def _event_type(event: LearningEvent) -> str:
    return normalize_learning_event_type(str(event.event_type or ""))


def _event_payload(event: LearningEvent) -> dict[str, Any]:
    payload = event.event_data or {}
    return payload if isinstance(payload, dict) else {}


def _event_timestamp(event: LearningEvent, *, zone: ZoneInfo | None = None) -> datetime | None:
    return _as_datetime(event.timestamp, zone=zone)


def _event_id(event: LearningEvent) -> str:
    return str(event.id)


def _percent(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator * 100, 1)


async def learning_quality(db, uid, start, end, events):
    """Aggregate outcomes, not UI scores. Empty cohorts remain unknown."""
    from app.models.agent import AgentJob
    from app.models.outcome import OutcomeRetest
    from app.models.learner_model import LearnerEvidence
    from app.services.agent_budget_service import _job_run_usage, _job_reconciled_usage

    retests = (await db.execute(select(OutcomeRetest.id, OutcomeRetest.status, OutcomeRetest.completed_at,
        OutcomeRetest.response_score, OutcomeRetest.answer_without_hints, OutcomeRetest.evidence_quality,
        OutcomeRetest.question_id).where(OutcomeRetest.user_id == uid,
        OutcomeRetest.due_date.between(start.date(), end.date()), OutcomeRetest.status != "skipped"))).all()
    verified = [r for r in retests if r.completed_at and r.completed_at <= end and r.answer_without_hints is True
                and r.evidence_quality == "answer_key" and r.question_id and r.status in ("passed", "failed")
                and r.response_score in (0, 100)]
    passed = sum(r.status == "passed" and r.response_score == 100 for r in verified)

    # Pair an earlier verified success with the next independent check on a
    # different source question, never a duplicate projection of the same event.
    revoked_event_ids: set[str] = set()
    for event in events:
        if _event_type(event) in _REVOCATION_EVENT_TYPES:
            ev_payload = _event_payload(event)
            for key in ("event_id", "source_event_id", "target_event_id", "attempt_id", "evidence_id"):
                val = ev_payload.get(key)
                if val is not None and str(val).strip():
                    revoked_event_ids.add(str(val).strip())

    facts = await db.execute(select(LearnerEvidence.concept_id, LearnerEvidence.source_event_id,
        LearnerEvidence.score, LearnerEvidence.observed_at, LearnerEvidence.payload,
        LearningEvent.goal_id, LearningEvent.event_data)
        .join(LearningEvent, LearningEvent.id == LearnerEvidence.source_event_id)
        .where(LearnerEvidence.user_id == uid, LearningEvent.user_id == uid,
               LearningEvent.event_type == CanonicalEventType.OUTCOME_OBJECTIVE_ASSESSED,
               LearningEvent.source == "first_party_outcome", LearnerEvidence.evidence_category == "direct",
               LearnerEvidence.observed_at.between(start, end))
        .order_by(LearnerEvidence.observed_at, LearnerEvidence.id))
    previous, comparisons, transfers, seen_questions = {}, {}, {}, set()
    strict_samples = strict_passed = 0
    strict_unknown_novelty = strict_non_novel_variant = strict_unverified_or_assisted = 0
    seen_strict_keys: set[str] = set()
    seen_scenarios: set[tuple] = set()
    moves = defaultdict(list)
    for event in events:
        if event.event_type != "ai.question.asked" or event.source != "event_tracker":
            continue
        move = _event_payload(event).get("teaching_move") or {}
        if (isinstance(move, dict) and isinstance(move.get("concept_id"), int)
                and isinstance(move.get("basis_event_id"), int) and move.get("move") in (
                    "spaced_transfer", "fade_support", "prerequisite_probe", "contrastive_examples")):
            moves[move["concept_id"]].append((event.timestamp, move))
    by_strategy = defaultdict(lambda: {"checks": 0, "passed": 0})
    last_fact = {}

    def _classify_strict_transfer(source_id: Any, merged_payload: dict[str, Any], passed_flag: bool | None,
                                  goal_id: int | None) -> None:
        nonlocal strict_samples, strict_passed, strict_unknown_novelty
        nonlocal strict_non_novel_variant, strict_unverified_or_assisted
        attempt_key = str(merged_payload.get("attempt_id") or source_id or "").strip()
        if not attempt_key or attempt_key in seen_strict_keys:
            return
        if str(source_id or "").strip() in revoked_event_ids or attempt_key in revoked_event_ids:
            return
        if merged_payload.get("revoked") is True:
            return
        seen_strict_keys.add(attempt_key)

        # K09 persists the actual classification at answer time. Never reconstruct
        # novelty from today's bank, a successful score, or a different question ID.
        if "novelty_status" in merged_payload:
            novelty = merged_payload.get("novelty_status")
            if novelty in ("original", "same_family_variant", "exposed_prior"):
                strict_non_novel_variant += 1
                return
            if novelty != "unfamiliar_verified" or merged_payload.get("exposure_checked") is not True:
                strict_unknown_novelty += 1
                return
            caps = merged_payload.get("concept_ids") or merged_payload.get("capability_ids")
            scenario = merged_payload.get("scenario_key")
            if (not isinstance(caps, list) or not caps or not all(type(cid) is int for cid in caps)
                    or not isinstance(scenario, str) or not scenario.strip()
                    or not merged_payload.get("criterion_version")
                    or merged_payload.get("strict_unfamiliar_eligible") is not True
                    or merged_payload.get("normal_independent_verified") is not True
                    or merged_payload.get("hint_exposure") != "none" or passed_flag is None
                    or merged_payload.get("strict_unfamiliar_transfer") is not passed_flag):
                strict_unverified_or_assisted += 1
                return
            key = (goal_id, tuple(sorted(caps)), scenario.strip().casefold())
            if key not in seen_scenarios:
                seen_scenarios.add(key)
                strict_samples += 1
                strict_passed += int(passed_flag)
            return

        raw_level = str(
            merged_payload.get("transfer_level")
            or merged_payload.get("scenario_novelty")
            or ""
        ).strip().lower()
        exposure_verified = merged_payload.get("exposure_verified")
        prior_seen = bool(
            merged_payload.get("prior_exposure_seen") or merged_payload.get("already_seen")
        )
        hint_exp = str(merged_payload.get("hint_exposure") or "unknown").strip().lower()
        answer_without_hints = merged_payload.get("answer_without_hints")
        rubric_verified = merged_payload.get("rubric_verified")
        ev_quality = str(merged_payload.get("evidence_quality") or "").strip().lower()

        if raw_level in _NON_NOVEL_VARIANT_LEVELS or prior_seen:
            strict_non_novel_variant += 1
            return
        if not raw_level or raw_level == "unknown" or exposure_verified is not True:
            # Never backfill historical novelty; unknown never counts as failure.
            strict_unknown_novelty += 1
            return
        if raw_level not in _NOVEL_SCENARIO_LEVELS:
            strict_unknown_novelty += 1
            return
        if (
            hint_exp != "none"
            or answer_without_hints is False
            or rubric_verified is False
            or ev_quality in {"unverified", "self_report", "unknown"}
            or passed_flag is None
        ):
            strict_unverified_or_assisted += 1
            return
        strict_samples += 1
        strict_passed += int(bool(passed_flag))

    for fact in facts:
        payload = fact.payload or {}
        event_data = fact.event_data if isinstance(fact.event_data, dict) else {}
        if "novelty_status" not in event_data:
            _classify_strict_transfer(fact.source_event_id, {**event_data, **payload}, fact.score == 1, fact.goal_id)

        qid = (payload.get("question_ref") or {}).get("question_id")
        if payload.get("hint_exposure") != "none" or not qid:
            continue
        key = (fact.goal_id, fact.concept_id)
        for stamp, strategy in reversed(moves.get(fact.concept_id, [])):
            if stamp >= fact.observed_at or strategy["basis_event_id"] != last_fact.get(key):
                continue
            stats = by_strategy[strategy["move"]]
            stats["checks"] += 1
            stats["passed"] += int(fact.score == 1)
            break
        last_fact[key] = fact.source_event_id
        earlier = previous.get(key)
        first_exposure = (key, qid) not in seen_questions
        seen_questions.add((key, qid))
        if earlier and first_exposure and earlier[0] != qid and earlier[1].date() != fact.observed_at.date():
            comparisons[fact.source_event_id] = fact.score == 0
            if fact.observed_at >= earlier[1] + timedelta(days=7):
                transfers[fact.source_event_id] = fact.score == 1
        if fact.score == 1:
            previous[key] = (qid, fact.observed_at)
        else:
            previous.pop(key, None)

    for event in events:
        if _event_type(event) != CanonicalEventType.OUTCOME_OBJECTIVE_ASSESSED or event.source != "first_party_outcome":
            continue
        ev_payload = _event_payload(event)
        if not (ev_payload.get("novelty_status") or ev_payload.get("transfer_level") or ev_payload.get("scenario_novelty")):
            continue
        passed_raw = ev_payload.get("passed")
        if passed_raw is None and ev_payload.get("score") is not None:
            try:
                passed_raw = float(ev_payload["score"]) >= 1.0
            except (TypeError, ValueError):
                passed_raw = None
        _classify_strict_transfer(
            event.id,
            ev_payload,
            passed_raw if isinstance(passed_raw, bool) else None,
            event.goal_id,
        )

    reservations = tokens = reconciled = 0
    cost = 0.0
    jobs = await db.scalars(select(AgentJob.result).where(AgentJob.user_id == uid,
        AgentJob.agent.in_(("daily_handoff_gen", "study_brief_gen", "proactive_ai")),
        AgentJob.started_at.between(start, end)))
    for result in jobs:
        calls, estimated = _job_run_usage(result)
        actual, _, amount = _job_reconciled_usage(result)
        reservations += calls
        tokens += estimated
        reconciled += actual
        cost += amount

    starts, latencies, seen, duplicate = 0, [], set(), 0
    pending = {}
    for event in events:
        data = _event_payload(event)
        if event.event_type == "learning.action_started" and event.source == "today":
            if event.timestamp > end - timedelta(minutes=30):
                continue  # Only include starts with a complete observation window.
            if not isinstance(data.get("target_id"), int) or not isinstance(data.get("target_type"), str):
                continue
            target = (data.get("target_type"), data.get("target_id"))
            starts += 1
            pending[target] = event.timestamp
            continue
        if event.event_type == CanonicalEventType.REVIEW_COMPLETED:
            key = _review_opportunity_key(data)
            if key:
                duplicate += int(key in seen)
                seen.add(key)
        targets = []
        if event.event_type == "ai.question.asked" and isinstance(data.get("message_len"), int) and data["message_len"] > 0:
            targets.append(("conversation", data.get("conversation_id")))
        if event.event_type == CanonicalEventType.REVIEW_COMPLETED:
            targets.append((data.get("entity_type"), data.get("entity_id")))
        if event.event_type == CanonicalEventType.OUTCOME_OBJECTIVE_ASSESSED:
            targets.append(("retest", data.get("retest_id")))
        if event.event_type in (CanonicalEventType.OUTCOME_OBJECTIVE_ASSESSED, "study.start", "practice.answered", "task.evaluated", "ai.question.asked"):
            targets.extend([("task", event.task_id), ("chapter", event.chapter_id)])
        stamps = [pending.pop(key) for key in targets if isinstance(key[0], str) and isinstance(key[1], int)
                  and key in pending]
        if stamps and event.timestamp - max(stamps) <= timedelta(minutes=30):
            latencies.append((event.timestamp - max(stamps)).total_seconds())
    latencies.sort()
    return {
        "delayed_independent": {"scheduled": len(retests), "verified": len(verified), "passed": passed,
            "pass_pct": _percent(passed, len(verified)), "coverage_pct": _percent(len(verified), len(retests))},
        "next_distinct_check": {"samples": len(comparisons), "failure_pct": _percent(sum(comparisons.values()), len(comparisons))},
        "seven_day_transfer": {"samples": len(transfers), "pass_pct": _percent(sum(transfers.values()), len(transfers))},
        "seven_day_transfer_label": SEVEN_DAY_TRANSFER_LABEL,
        "strict_scenario_transfer": {
            "version": STRICT_SCENARIO_TRANSFER_VERSION,
            "label": "严格陌生情境独立迁移",
            "samples": strict_samples,
            "passed": strict_passed,
            "pass_pct": _percent(strict_passed, strict_samples),
            "unknown_novelty_count": strict_unknown_novelty,
            "non_novel_variant_count": strict_non_novel_variant,
            "unverified_or_assisted_count": strict_unverified_or_assisted,
            "historical_novelty_backfilled": False,
            "unknown_counted_as_failure": False,
        },
        "today_start": {"starts": starts, "matched": len(latencies),
            "median_seconds": median(latencies) if latencies else None,
            "p90_seconds": latencies[ceil(len(latencies) * .9) - 1] if latencies else None,
            "match_pct": _percent(len(latencies), starts), "window_minutes": 30},
        "duplicate_review_events": duplicate,
        "next_check_by_teaching_move": dict(by_strategy),
        "nudges_shown": sum(e.event_type == CanonicalEventType.COACH_NUDGE_SHOWN for e in events),
        "background": {"reserved_calls": reservations, "estimated_tokens": tokens, "reconciled_calls": reconciled,
                       "known_cost_usd": round(cost, 8) if reconciled else None},
    }


def _review_opportunity_key(payload: dict[str, Any]) -> str | None:
    review_key = str(payload.get("review_key") or "").strip()
    scheduled_for = str(payload.get("scheduled_for") or "").strip()
    if not review_key or not scheduled_for:
        return None
    return f"{review_key}:{scheduled_for}"


def _is_effective_pomodoro(event: LearningEvent) -> bool:
    if _event_type(event) != CanonicalEventType.POMODORO_COMPLETED:
        return False
    seconds = event.duration
    if seconds is None:
        duration_minutes = _event_payload(event).get("duration")
        try:
            seconds = int(float(duration_minutes) * 60)
        except (TypeError, ValueError):
            seconds = 0
    return int(seconds or 0) >= MIN_EFFECTIVE_STUDY_SECONDS


def _local_week_start(value: datetime) -> datetime:
    return (value - timedelta(days=value.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)


async def build_north_star_metrics(
    db: AsyncSession,
    user_id: int,
    *,
    days: int = 28,
    time_zone: str = "UTC",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Compute the four metric definitions from raw, user-scoped event data.

    The event column predates timezone-aware storage and contains naive values.
    ``time_zone`` therefore defines the wall-clock interpretation and period
    grouping; it does not retroactively convert historical timestamps.
    """

    if days < 7 or days > 90:
        raise ValueError("days 必须在 7 到 90 之间")
    clean_time_zone = validate_metric_time_zone(time_zone)
    metric_zone = ZoneInfo(clean_time_zone)
    end_at = _as_datetime(now, zone=metric_zone) or datetime.now(metric_zone).replace(tzinfo=None)
    start_at = end_at - timedelta(days=days)
    # A review can be scheduled well before its due date. Keeping one year of
    # ledger history gives the first v1 report enough context without scanning
    # the entire event table for every request.
    lookup_start = start_at - timedelta(days=366)
    result = await db.execute(
        select(LearningEvent)
        .where(
            LearningEvent.user_id == user_id,
            LearningEvent.timestamp >= lookup_start,
            LearningEvent.timestamp <= end_at,
        )
        .order_by(LearningEvent.timestamp.asc(), LearningEvent.id.asc())
    )
    events = [event for event in result.scalars().all() if _event_timestamp(event, zone=metric_zone) is not None]

    window_events = [
        event for event in events if (event_time := _event_timestamp(event, zone=metric_zone)) is not None and start_at <= event_time <= end_at
    ]
    lifecycle_events: dict[str, list[LearningEvent]] = defaultdict(list)
    for event in events:
        lifecycle_events[_event_type(event)].append(event)

    attribution_window = timedelta(days=DEFAULT_ATTRIBUTION_WINDOW_DAYS)
    shown_events = [
        event
        for event in window_events
        if _event_type(event) == CanonicalEventType.COACH_NUDGE_SHOWN
        and bool(_event_payload(event).get("actionable"))
    ]
    outcomes_by_nudge: dict[str, list[LearningEvent]] = defaultdict(list)
    outcome_types = {
        CanonicalEventType.COACH_NUDGE_ACCEPTED,
        CanonicalEventType.COACH_NUDGE_STARTED,
        CanonicalEventType.COACH_NUDGE_COMPLETED,
        CanonicalEventType.COACH_NUDGE_ABANDONED,
        CanonicalEventType.COACH_NUDGE_FEEDBACK,
    }
    for event_type in outcome_types:
        for event in lifecycle_events[event_type]:
            nudge_id = str(_event_payload(event).get("nudge_id") or "").strip()
            if nudge_id:
                outcomes_by_nudge[nudge_id].append(event)

    mature_shown: list[LearningEvent] = []
    pending_shown = 0
    execution_confirmed = 0
    execution_domain_confirmed = 0
    execution_user_confirmed = 0
    accepted = 0
    started = 0
    abandoned = 0
    for shown in shown_events:
        shown_at = _event_timestamp(shown, zone=metric_zone)
        if not shown_at:
            continue
        if shown_at + attribution_window > end_at:
            pending_shown += 1
            continue
        mature_shown.append(shown)
        nudge_id = str(_event_payload(shown).get("nudge_id") or "").strip()
        for outcome in outcomes_by_nudge.get(nudge_id, []):
            outcome_at = _event_timestamp(outcome, zone=metric_zone)
            if not outcome_at or outcome_at < shown_at or outcome_at > shown_at + attribution_window:
                continue
            outcome_type = _event_type(outcome)
            outcome_payload = _event_payload(outcome)
            outcome_value = str(outcome_payload.get("outcome") or "")
            if outcome_type == CanonicalEventType.COACH_NUDGE_COMPLETED or outcome_value == "completed":
                execution_confirmed += 1
                attribution = outcome_payload.get("attribution") or {}
                if isinstance(attribution, dict) and attribution.get("method") == "domain_event":
                    execution_domain_confirmed += 1
                else:
                    execution_user_confirmed += 1
                break
        for outcome in outcomes_by_nudge.get(nudge_id, []):
            outcome_at = _event_timestamp(outcome, zone=metric_zone)
            if not outcome_at or outcome_at < shown_at or outcome_at > shown_at + attribution_window:
                continue
            outcome_type = _event_type(outcome)
            outcome_value = str(_event_payload(outcome).get("outcome") or "")
            if outcome_type in {CanonicalEventType.COACH_NUDGE_ACCEPTED, CanonicalEventType.COACH_NUDGE_COMPLETED} or outcome_value in {"accepted", "completed", "helpful"}:
                accepted += 1
                break
        for outcome in outcomes_by_nudge.get(nudge_id, []):
            outcome_at = _event_timestamp(outcome, zone=metric_zone)
            if not outcome_at or outcome_at < shown_at or outcome_at > shown_at + attribution_window:
                continue
            outcome_type = _event_type(outcome)
            outcome_value = str(_event_payload(outcome).get("outcome") or "")
            if outcome_type == CanonicalEventType.COACH_NUDGE_STARTED or outcome_value == "started":
                started += 1
                break
        for outcome in outcomes_by_nudge.get(nudge_id, []):
            outcome_at = _event_timestamp(outcome, zone=metric_zone)
            if not outcome_at or outcome_at < shown_at or outcome_at > shown_at + attribution_window:
                continue
            outcome_type = _event_type(outcome)
            outcome_value = str(_event_payload(outcome).get("outcome") or "")
            if outcome_type == CanonicalEventType.COACH_NUDGE_ABANDONED or outcome_value == "abandoned":
                abandoned += 1
                break

    recovery_window = timedelta(hours=DEFAULT_RECOVERY_WINDOW_HOURS)
    learning_starts = [
        event
        for event in lifecycle_events[CanonicalEventType.POMODORO_STARTED]
        if _event_timestamp(event, zone=metric_zone) is not None
    ]
    interruptions = [
        event
        for event in window_events
        if _event_type(event) == CanonicalEventType.POMODORO_INTERRUPTED
    ]
    recovery_minutes: list[float] = []
    mature_interruptions = 0
    pending_interruptions = 0
    for interruption in interruptions:
        interrupted_at = _event_timestamp(interruption, zone=metric_zone)
        if not interrupted_at:
            continue
        if interrupted_at + recovery_window > end_at:
            pending_interruptions += 1
            continue
        mature_interruptions += 1
        next_start = next(
            (
                _event_timestamp(start, zone=metric_zone)
                for start in learning_starts
                if (_event_timestamp(start, zone=metric_zone) or end_at) >= interrupted_at
                and (_event_timestamp(start, zone=metric_zone) or end_at) <= interrupted_at + recovery_window
            ),
            None,
        )
        if next_start:
            recovery_minutes.append(round((next_start - interrupted_at).total_seconds() / 60, 1))

    scheduled_events = [
        event
        for event in lifecycle_events[CanonicalEventType.REVIEW_SCHEDULED]
        if _review_opportunity_key(_event_payload(event)) is not None
    ]
    completed_by_opportunity: dict[str, list[LearningEvent]] = defaultdict(list)
    for event in lifecycle_events[CanonicalEventType.REVIEW_COMPLETED]:
        opportunity_key = _review_opportunity_key(_event_payload(event))
        if opportunity_key:
            completed_by_opportunity[opportunity_key].append(event)

    review_grace = timedelta(hours=DEFAULT_REVIEW_GRACE_HOURS)
    opportunities: dict[str, tuple[datetime, LearningEvent]] = {}
    for event in scheduled_events:
        payload = _event_payload(event)
        opportunity_key = _review_opportunity_key(payload)
        due_at = _as_datetime(payload.get("scheduled_for"), zone=metric_zone)
        if not opportunity_key or not due_at or not (start_at <= due_at <= end_at):
            continue
        existing = opportunities.get(opportunity_key)
        if not existing or (_event_timestamp(event, zone=metric_zone) or start_at) > (_event_timestamp(existing[1], zone=metric_zone) or start_at):
            opportunities[opportunity_key] = (due_at, event)

    mature_opportunities = 0
    pending_opportunities = 0
    on_time_reviews = 0
    for opportunity_key, (due_at, _scheduled_event) in opportunities.items():
        if due_at + review_grace > end_at:
            pending_opportunities += 1
            continue
        mature_opportunities += 1
        completions = completed_by_opportunity.get(opportunity_key, [])
        if any(
            (completed_at := _event_timestamp(event, zone=metric_zone)) is not None
            and completed_at <= due_at + review_grace
            for event in completions
        ):
            on_time_reviews += 1

    effective_by_week: dict[datetime, set[str]] = defaultdict(set)
    for event in window_events:
        if not _is_effective_pomodoro(event):
            continue
        event_at = _event_timestamp(event, zone=metric_zone)
        if not event_at:
            continue
        payload = _event_payload(event)
        pomodoro_key = str(payload.get("pomodoro_id") or _event_id(event))
        effective_by_week[_local_week_start(event_at)].add(pomodoro_key)
    current_week_start = _local_week_start(end_at)
    weekly_counts = [
        {
            "week_start": week_start.date().isoformat(),
            "count": len(session_ids),
        }
        for week_start, session_ids in sorted(effective_by_week.items())
    ]
    weekly_average = (
        round(sum(item["count"] for item in weekly_counts) / len(weekly_counts), 1)
        if weekly_counts
        else 0.0
    )

    return {
        "definitions_version": METRIC_DEFINITIONS_VERSION,
        "learning_quality": await learning_quality(db, user_id, start_at, end_at, window_events),
        "cold_start_diagnostics": await _cold_start_from_events(
            db, user_id, start_at, end_at, days, metric_zone,
            [event for event in events if _event_timestamp(event, zone=metric_zone) >= start_at - timedelta(days=7)],
        ),
        "generated_at": end_at.replace(tzinfo=metric_zone).isoformat(),
        "period": {
            "start_at": start_at.replace(tzinfo=metric_zone).isoformat(),
            "end_at": end_at.replace(tzinfo=metric_zone).isoformat(),
            "days": days,
            "time_zone": clean_time_zone,
            "timestamp_interpretation": "naive application clock in requested time zone",
        },
        "metrics": {
            "suggestion_execution_rate": {
                "value": _percent(execution_confirmed, len(mature_shown)),
                "numerator": execution_confirmed,
                "denominator": len(mature_shown),
                "accepted_count": accepted,
                "started_count": started,
                "completed_by_domain_event_count": execution_domain_confirmed,
                "completed_by_user_confirmation_count": execution_user_confirmed,
                "abandoned_count": abandoned,
                "pending_attribution_count": pending_shown,
                "attribution_window_days": DEFAULT_ATTRIBUTION_WINDOW_DAYS,
                "evidence": "domain_event_or_user_confirmation",
            },
            "interruption_recovery_time": {
                "value": round(float(median(recovery_minutes)), 1) if recovery_minutes else None,
                "average_minutes": round(sum(recovery_minutes) / len(recovery_minutes), 1) if recovery_minutes else None,
                "recovered_count": len(recovery_minutes),
                "denominator": mature_interruptions,
                "unrecovered_count": max(0, mature_interruptions - len(recovery_minutes)),
                "pending_observation_count": pending_interruptions,
                "observation_window_hours": DEFAULT_RECOVERY_WINDOW_HOURS,
            },
            "review_on_time_rate": {
                "value": _percent(on_time_reviews, mature_opportunities),
                "numerator": on_time_reviews,
                "denominator": mature_opportunities,
                "pending_observation_count": pending_opportunities,
                "grace_hours": DEFAULT_REVIEW_GRACE_HOURS,
            },
            "weekly_effective_study_sessions": {
                "value": len(effective_by_week.get(current_week_start, set())),
                "current_week_start": current_week_start.date().isoformat(),
                "weekly_average": weekly_average,
                "weekly_counts": weekly_counts,
                "minimum_duration_minutes": MIN_EFFECTIVE_STUDY_SECONDS // 60,
            },
        },
        "coverage": {
            "ledger_event_count": len(events),
            "window_event_count": len(window_events),
            "raw_event_required": True,
            "legacy_data_note": "v1 指标只使用有明确契约的原始事件；历史聚合数据不会补写为事件。",
        },
    }


# ---------------------------------------------------------------------------
# Section 9.2 Cold-Start Diagnostics (D21, K11)
# ---------------------------------------------------------------------------


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(float(v) for v in values)
    if pct == 0.5:
        return round(float(median(ordered)), 1)
    idx = max(0, min(len(ordered) - 1, ceil(len(ordered) * pct) - 1))
    return round(ordered[idx], 1)


def _safe_token(value: Any, *, default: str = "unknown", max_len: int = 64) -> str:
    if value is None:
        return default
    text = str(value).strip()
    if not text:
        return default
    return text[:max_len]


def _resolve_event_cohort(payload: dict[str, Any], default_cohort: str) -> str:
    explicit = str(payload.get("cohort") or "").strip().lower()
    if explicit in {"question_bank", "non_question_bank"}:
        return explicit
    if payload.get("has_question_bank") is True:
        return "question_bank"
    if payload.get("has_question_bank") is False:
        return "non_question_bank"
    return default_cohort


def _event_entry(event: LearningEvent, payload: dict[str, Any]) -> str:
    return _safe_token(payload.get("entry") or event.source, default="unknown", max_len=40)


def _compute_cold_start_cohort_diagnostics(
    *,
    user_id: int,
    events: list[LearningEvent],
    materials: list[Any],
    handoff_jobs: list[Any],
    retests: list[Any],
    revoked_ids: set[str],
    start_at: datetime,
    end_at: datetime,
    metric_zone: ZoneInfo,
) -> dict[str, Any]:
    """Compute all 6 Section 9.2 signals + separated teaching/verified coverage.

    Strictly content-free: ONLY IDs, timestamps, categories, versions, ratios,
    and integer counts are emitted. Empty denominators always return ``None``.
    """

    # ---- G1: Default suggestion redirect vs start vs no-action within 30m ----
    obs_window = timedelta(minutes=DEFAULT_SUGGESTION_OBSERVATION_MINUTES)
    exposures_by_key: dict[tuple[int, str, str], tuple[datetime, dict[str, Any]]] = {}
    api_only_keys: set[tuple[int, str, str]] = set()
    redirects: list[tuple[datetime, str, dict[str, Any]]] = []
    action_starts: list[tuple[datetime, str, dict[str, Any]]] = []

    for ev in events:
        et = _event_type(ev)
        ev_time = _event_timestamp(ev, zone=metric_zone)
        if ev_time is None or not (start_at <= ev_time <= end_at):
            continue
        payload = _event_payload(ev)
        entry = _event_entry(ev, payload)
        decision_id = _safe_token(
            payload.get("decision_id")
            or payload.get("suggestion_id")
            or payload.get("nudge_id")
            or (
                f"{payload.get('target_type')}:{payload.get('target_id')}"
                if payload.get("target_id") is not None
                else ev.dedupe_key or ev.id
            ),
            default=str(ev.id),
            max_len=80,
        )

        if et in {"learning.suggestion.api_returned", "learning.focus.api_returned", "api.response"} or (
            et in {"learning.suggestion.shown", "learning.default_suggestion.shown"}
            and payload.get("actual_exposure") is False
        ):
            api_only_keys.add((int(user_id), entry, decision_id))
            continue

        is_default_exposure = et in {"learning.suggestion.shown", "learning.default_suggestion.shown"} or (
            et == CanonicalEventType.COACH_NUDGE_SHOWN
            and str(payload.get("suggestion_kind") or "").strip().lower()
            in {"default_action", "today_default", "default_suggestion"}
        )
        if is_default_exposure and payload.get("actual_exposure", True) is not False:
            exp_key = (int(user_id), entry, decision_id)
            if exp_key not in exposures_by_key:
                exposures_by_key[exp_key] = (
                    ev_time,
                    {
                        "entry": entry,
                        "decision_id": decision_id,
                        "target_type": _safe_token(payload.get("target_type"), default=""),
                        "target_id": str(payload.get("target_id")) if payload.get("target_id") is not None else "",
                    },
                )
        elif et in {
            "learning.suggestion.redirected",
            "learning.action_redirected",
            "learning.default_suggestion.redirected",
        }:
            redirects.append((ev_time, entry, payload))
        elif et == "learning.action_started":
            action_starts.append((ev_time, entry, payload))

    mature_exposures = 0
    pending_exposures = 0
    redirected_count = 0
    started_original_count = 0
    no_followup_count = 0
    post_redirect_started_count = 0

    for (_uid, entry, decision_id), (shown_at, meta) in exposures_by_key.items():
        if shown_at + obs_window > end_at:
            pending_exposures += 1
            continue
        mature_exposures += 1
        window_end = shown_at + obs_window

        matching_redirect = None
        for r_time, r_entry, r_payload in redirects:
            if not (shown_at <= r_time <= window_end):
                continue
            r_dec = str(r_payload.get("decision_id") or r_payload.get("suggestion_id") or "").strip()
            if (r_dec and r_dec == decision_id) or (not r_dec and r_entry == entry):
                matching_redirect = (r_time, r_payload)
                break

        if matching_redirect is not None:
            redirected_count += 1
            r_time, r_payload = matching_redirect
            new_target_type = str(r_payload.get("new_target_type") or r_payload.get("redirected_target_type") or "").strip()
            new_target_id = str(r_payload.get("new_target_id") or r_payload.get("redirected_target_id") or "").strip()
            redirect_end = min(end_at, r_time + obs_window)
            started_new = False
            for s_time, s_entry, s_payload in action_starts:
                if not (r_time <= s_time <= redirect_end):
                    continue
                s_dec = str(s_payload.get("decision_id") or s_payload.get("suggestion_id") or "").strip()
                s_tt = str(s_payload.get("target_type") or "").strip()
                s_tid = str(s_payload.get("target_id")) if s_payload.get("target_id") is not None else ""
                if s_payload.get("after_redirect") is True and (not s_dec or s_dec == decision_id):
                    started_new = True
                    break
                if new_target_id and s_tid == new_target_id and (not new_target_type or s_tt == new_target_type):
                    started_new = True
                    break
                if s_dec == decision_id and s_tid and s_tid != meta["target_id"]:
                    started_new = True
                    break
            if started_new:
                post_redirect_started_count += 1
            continue

        started_orig = False
        for s_time, s_entry, s_payload in action_starts:
            if not (shown_at <= s_time <= window_end):
                continue
            if s_payload.get("after_redirect") is True:
                continue
            s_dec = str(s_payload.get("decision_id") or s_payload.get("suggestion_id") or "").strip()
            s_tt = str(s_payload.get("target_type") or "").strip()
            s_tid = str(s_payload.get("target_id")) if s_payload.get("target_id") is not None else ""
            if s_dec and s_dec == decision_id:
                started_orig = True
                break
            if meta["target_id"] and s_tid == meta["target_id"] and (not meta["target_type"] or s_tt == meta["target_type"]):
                started_orig = True
                break
        if started_orig:
            started_original_count += 1
        else:
            no_followup_count += 1

    g1_signal = {
        "exposed_count": mature_exposures,
        "pending_observation_count": pending_exposures,
        "api_only_unexposed_count": len(api_only_keys),
        "exposure_missing": mature_exposures == 0,
        "redirected_count": redirected_count,
        "started_original_count": started_original_count,
        "no_followup_action_count": no_followup_count,
        "redirect_rate_pct": _percent(redirected_count, mature_exposures),
        "started_original_rate_pct": _percent(started_original_count, mature_exposures),
        "no_followup_rate_pct": _percent(no_followup_count, mature_exposures),
        "post_redirect_started_count": post_redirect_started_count,
        "post_redirect_start_rate_pct": _percent(post_redirect_started_count, redirected_count),
        "observation_window_minutes": DEFAULT_SUGGESTION_OBSERVATION_MINUTES,
        "api_response_proxy_used": False,
        "redirect_counted_as_failure": False,
        "no_action_counted_as_rejection": False,
    }

    # ---- G2 (Part 1): Open-answer L1 yield & next-turn teaching-move follow-through ----
    open_answers_by_key: dict[tuple[int, str, str], dict[str, Any]] = {}
    followthrough_by_key: dict[tuple[int, str, str], str] = {}
    active_teaching_units: set[str] = set()
    units_with_teaching_feedback: set[str] = set()
    revoked_open_keys: set[tuple[int, str, str]] = set()

    for ev in events:
        et = _event_type(ev)
        ev_time = _event_timestamp(ev, zone=metric_zone)
        if ev_time is None or not (start_at <= ev_time <= end_at):
            continue
        payload = _event_payload(ev)
        entry = _event_entry(ev, payload)
        eid = str(ev.id)

        if et in {"practice.answered", "open_answer.submitted", "learning.open_answer.recorded"}:
            attempt_id = _safe_token(
                payload.get("attempt_id")
                or payload.get("submission_id")
                or payload.get("turn_id")
                or ev.dedupe_key
                or eid,
                default=eid,
                max_len=80,
            )
            dedupe_key = (int(user_id), entry, attempt_id)
            is_revoked = (
                bool(payload.get("revoked", False))
                or eid in revoked_ids
                or attempt_id in revoked_ids
                or str(payload.get("evidence_id") or "") in revoked_ids
            )
            if is_revoked:
                revoked_open_keys.add(dedupe_key)
                open_answers_by_key.pop(dedupe_key, None)
                continue
            if dedupe_key in revoked_open_keys or dedupe_key in open_answers_by_key:
                continue

            concept_id = payload.get("concept_id")
            if concept_id is None and isinstance(payload.get("concept_ids"), list) and payload["concept_ids"]:
                concept_id = payload["concept_ids"][0]
            attributable = (
                concept_id is not None
                and str(concept_id).strip() != ""
                and str(payload.get("attribution_status") or "").strip().lower() != "unattributed"
            )
            points = payload.get("points") if isinstance(payload.get("points"), list) else []
            no_source = (
                payload.get("no_source") is True
                or str(payload.get("downgraded_reason") or "").strip().lower() == "no_source"
                or (
                    len(points) > 0
                    and all(
                        isinstance(pt, dict)
                        and str(pt.get("downgraded_reason") or "").strip().lower() == "no_source"
                        for pt in points
                    )
                )
            )
            has_grounded_point = any(
                isinstance(pt, dict) and bool(pt.get("source_ref"))
                for pt in points
            )
            usable_l1 = (not no_source) and (
                payload.get("l1_usable") is True
                or payload.get("did_produce_l1") is True
                or str(payload.get("evidence_tier") or "").strip().upper() in {"L1", "L1.5"}
                or has_grounded_point
            )
            unit_key = _safe_token(
                payload.get("unit_id") or (f"concept:{concept_id}" if attributable else f"attempt:{attempt_id}"),
                default=f"attempt:{attempt_id}",
                max_len=80,
            )
            open_answers_by_key[dedupe_key] = {
                "attributable": attributable,
                "usable_l1": usable_l1,
                "no_source": no_source,
                "unit_key": unit_key,
            }
            if attributable:
                active_teaching_units.add(unit_key)
                if usable_l1:
                    units_with_teaching_feedback.add(unit_key)

        elif et in {
            "teaching.move.followthrough",
            "learning.teaching_move.followthrough",
            "teaching.move.evaluated",
        }:
            opp_id = _safe_token(
                payload.get("decision_id")
                or payload.get("opportunity_id")
                or ev.dedupe_key
                or eid,
                default=eid,
                max_len=80,
            )
            if eid in revoked_ids or opp_id in revoked_ids or payload.get("revoked") is True:
                continue
            ft_key = (int(user_id), entry, opp_id)
            if ft_key in followthrough_by_key:
                continue
            status = str(payload.get("followthrough_status") or payload.get("status") or "").strip().lower()
            if status in {"changed_as_expected", "kept_unchanged_rationally", "signal_unconsumed"}:
                followthrough_by_key[ft_key] = status

    attributable_open = sum(1 for row in open_answers_by_key.values() if row["attributable"])
    unattributed_open = sum(1 for row in open_answers_by_key.values() if not row["attributable"])
    usable_l1_count = sum(1 for row in open_answers_by_key.values() if row["attributable"] and row["usable_l1"])
    no_source_count = sum(1 for row in open_answers_by_key.values() if row["attributable"] and row["no_source"])

    changed_expected = sum(1 for st in followthrough_by_key.values() if st == "changed_as_expected")
    kept_rational = sum(1 for st in followthrough_by_key.values() if st == "kept_unchanged_rationally")
    signal_unconsumed = sum(1 for st in followthrough_by_key.values() if st == "signal_unconsumed")
    next_opp_total = len(followthrough_by_key)

    g2_open_l1_signal = {
        "attributable_open_answers": attributable_open,
        "usable_l1_count": usable_l1_count,
        "l1_yield_rate_pct": _percent(usable_l1_count, attributable_open),
        "no_source_count": no_source_count,
        "unattributed_count": unattributed_open,
        "revoked_count": len(revoked_open_keys),
        "next_opportunity_count": next_opp_total,
        "changed_as_expected_count": changed_expected,
        "kept_unchanged_rationally_count": kept_rational,
        "signal_unconsumed_count": signal_unconsumed,
        "next_turn_followthrough_rate_pct": _percent(changed_expected + kept_rational, next_opp_total),
    }

    # ---- G2 (Part 2): Context-budget field trim / whole-block drop / safe-fallback ----
    budget_reqs: dict[tuple[int, str, str], dict[str, Any]] = {}
    for ev in events:
        et = _event_type(ev)
        ev_time = _event_timestamp(ev, zone=metric_zone)
        if ev_time is None or not (start_at <= ev_time <= end_at):
            continue
        if et not in {
            "prompt.context_budget.evaluated",
            "learning.context_budget.recorded",
            "context.budget.diagnostics",
        }:
            continue
        payload = _event_payload(ev)
        entry = _event_entry(ev, payload)
        req_id = _safe_token(
            payload.get("decision_id") or payload.get("request_id") or ev.dedupe_key or ev.id,
            default=str(ev.id),
            max_len=80,
        )
        req_key = (int(user_id), entry, req_id)
        if req_key in budget_reqs:
            continue

        model = _safe_token(payload.get("model"), default="unknown", max_len=64)
        trimmed_fields: list[tuple[str, str]] = []
        dropped_fields: list[tuple[str, str]] = []
        default_layer = _safe_token(payload.get("budget_layer"), default="model_total", max_len=32)

        raw_diags = payload.get("diagnostics")
        if isinstance(raw_diags, list):
            for item in raw_diags:
                if not isinstance(item, dict):
                    continue
                fname = _safe_token(item.get("field") or item.get("fragment") or item.get("name"), default="", max_len=64)
                status = str(item.get("status") or "").strip().lower()
                layer = _safe_token(item.get("layer"), default=default_layer, max_len=32)
                if not fname:
                    continue
                if status == "trimmed":
                    trimmed_fields.append((fname, layer))
                elif status == "dropped":
                    dropped_fields.append((fname, layer))
        for fname in (payload.get("trimmed_fields") or ()):
            clean_name = _safe_token(fname, default="", max_len=64)
            if clean_name and all(existing != clean_name for existing, _ in trimmed_fields):
                trimmed_fields.append((clean_name, default_layer))
        for fname in (payload.get("dropped_blocks") or payload.get("dropped_fields") or ()):
            clean_name = _safe_token(fname, default="", max_len=64)
            if clean_name and all(existing != clean_name for existing, _ in dropped_fields):
                dropped_fields.append((clean_name, default_layer))

        safe_fallback = bool(
            payload.get("degraded_to_safe_fallback") or payload.get("safe_fallback")
        )
        budget_reqs[req_key] = {
            "model": model,
            "entry": entry,
            "trimmed_fields": trimmed_fields,
            "dropped_fields": dropped_fields,
            "safe_fallback": safe_fallback,
        }

    total_budget_reqs = len(budget_reqs)
    trimmed_req_count = 0
    dropped_req_count = 0
    fallback_req_count = 0
    by_field_counts: dict[str, dict[str, int]] = defaultdict(
        lambda: {"trimmed_count": 0, "dropped_count": 0, "local_session_count": 0, "model_total_count": 0}
    )
    by_layer_counts = {"local_session": 0, "model_total": 0}
    by_model_entry_acc: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"requests": 0, "trimmed": 0, "dropped": 0, "fallback": 0, "model": "", "entry": ""}
    )

    for info in budget_reqs.values():
        has_trim = len(info["trimmed_fields"]) > 0
        has_drop = len(info["dropped_fields"]) > 0
        has_fb = bool(info["safe_fallback"])
        trimmed_req_count += int(has_trim)
        dropped_req_count += int(has_drop)
        fallback_req_count += int(has_fb)

        me_key = f"{info['model']}|{info['entry']}"
        me = by_model_entry_acc[me_key]
        me["model"] = info["model"]
        me["entry"] = info["entry"]
        me["requests"] += 1
        me["trimmed"] += int(has_trim)
        me["dropped"] += int(has_drop)
        me["fallback"] += int(has_fb)

        seen_layers_in_req: set[str] = set()
        for fname, layer in info["trimmed_fields"]:
            by_field_counts[fname]["trimmed_count"] += 1
            if layer == "local_session":
                by_field_counts[fname]["local_session_count"] += 1
                seen_layers_in_req.add("local_session")
            elif layer == "model_total":
                by_field_counts[fname]["model_total_count"] += 1
                seen_layers_in_req.add("model_total")
        for fname, layer in info["dropped_fields"]:
            by_field_counts[fname]["dropped_count"] += 1
            if layer == "local_session":
                by_field_counts[fname]["local_session_count"] += 1
                seen_layers_in_req.add("local_session")
            elif layer == "model_total":
                by_field_counts[fname]["model_total_count"] += 1
                seen_layers_in_req.add("model_total")
        for layer in seen_layers_in_req:
            by_layer_counts[layer] += 1

    g2_context_budget_signal = {
        "total_requests": total_budget_reqs,
        "field_trimmed_requests": trimmed_req_count,
        "field_trim_rate_pct": _percent(trimmed_req_count, total_budget_reqs),
        "whole_block_dropped_requests": dropped_req_count,
        "whole_block_drop_rate_pct": _percent(dropped_req_count, total_budget_reqs),
        "safe_fallback_requests": fallback_req_count,
        "safe_fallback_rate_pct": _percent(fallback_req_count, total_budget_reqs),
        "by_field": {
            fname: {
                **counts,
                "trimmed_rate_pct": _percent(counts["trimmed_count"], total_budget_reqs),
                "dropped_rate_pct": _percent(counts["dropped_count"], total_budget_reqs),
            }
            for fname, counts in sorted(by_field_counts.items())
        },
        "by_budget_layer": by_layer_counts,
        "by_model_and_entry": {
            key: {
                "model": val["model"],
                "entry": val["entry"],
                "requests": val["requests"],
                "field_trim_rate_pct": _percent(val["trimmed"], val["requests"]),
                "whole_block_drop_rate_pct": _percent(val["dropped"], val["requests"]),
                "safe_fallback_rate_pct": _percent(val["fallback"], val["requests"]),
            }
            for key, val in sorted(by_model_entry_acc.items())
        },
    }

    # ---- G3: First-material-to-first-lesson <= 3m interactive start + parse failures ----
    readable_materials: dict[str, datetime] = {}
    parse_durations_ms: dict[str, float] = {}
    parse_failed_materials: set[str] = set()
    entered_materials: set[str] = set()
    interactive_materials: dict[str, datetime] = {}

    for ev in events:
        et = _event_type(ev)
        ev_time = _event_timestamp(ev, zone=metric_zone)
        if ev_time is None or not (start_at <= ev_time <= end_at):
            continue
        payload = _event_payload(ev)
        mid_raw = payload.get("material_id") if payload.get("material_id") is not None else ev.material_id
        if mid_raw is None:
            continue
        mid = str(mid_raw).strip()
        if not mid:
            continue

        if et in {"material.readable", "material.parse.completed"}:
            if mid not in readable_materials or ev_time < readable_materials[mid]:
                readable_materials[mid] = ev_time
            dur = payload.get("parse_duration_ms")
            if dur is not None:
                try:
                    parse_durations_ms[mid] = max(0.0, float(dur))
                except (TypeError, ValueError):
                    pass
        elif et == "material.parse.failed":
            parse_failed_materials.add(mid)
        elif et in {"first_lesson.entered", "first_lesson.clicked"}:
            entered_materials.add(mid)
        elif et == "first_lesson.interactive_started":
            if payload.get("click_only") is True or payload.get("interactive") is False:
                entered_materials.add(mid)
            else:
                if mid not in interactive_materials or ev_time < interactive_materials[mid]:
                    interactive_materials[mid] = ev_time
                active_teaching_units.add(f"first_lesson:{mid}")

    for mat in materials:
        mid = str(mat.id)
        if str(mat.content_status or "").lower() == "failed" or str(mat.outline_status or "").lower() == "failed":
            parse_failed_materials.add(mid)

    interactive_within_3m = 0
    interactive_after_3m = 0
    entered_no_interaction = 0
    not_started = 0
    for mid, readable_at in readable_materials.items():
        inter_at = interactive_materials.get(mid)
        if inter_at is not None:
            delta_s = (inter_at - readable_at).total_seconds()
            if 0 <= delta_s <= FIRST_LESSON_INTERACTION_WINDOW_SECONDS:
                interactive_within_3m += 1
            else:
                interactive_after_3m += 1
        elif mid in entered_materials:
            entered_no_interaction += 1
        else:
            not_started += 1

    parse_dur_list = list(parse_durations_ms.values())
    g3_first_lesson_signal = {
        "readable_materials_count": len(readable_materials),
        "interactive_within_3m_count": interactive_within_3m,
        "interactive_within_3m_rate_pct": _percent(interactive_within_3m, len(readable_materials)),
        "interactive_after_3m_count": interactive_after_3m,
        "entered_no_interaction_count": entered_no_interaction,
        "not_started_count": not_started,
        "parse_failure_count": len(parse_failed_materials),
        "parse_duration_ms_p50": _percentile(parse_dur_list, 0.5),
        "parse_duration_ms_p95": _percentile(parse_dur_list, 0.95),
        "interaction_window_seconds": FIRST_LESSON_INTERACTION_WINDOW_SECONDS,
        "click_only_counted_as_learning": False,
    }

    # ---- G4: Desktop ready-to-checkpoint & wakeup P50/P95 + outcome breakdown ----
    recovery_records: dict[str, dict[str, Any]] = {}

    def _classify_recovery_outcome(raw_outcome: str, job_status: str, ai_refined: Any) -> str:
        norm_out = str(raw_outcome or "").strip().lower()
        norm_st = str(job_status or "").strip().lower()
        if norm_out == "refined" or ai_refined is True:
            return "refined"
        if norm_out == "failed" or norm_st == "failed":
            return "failed"
        if norm_out in {"skipped", "skipped_expired", "skipped_budget", "skipped_offline", "expired", "cancelled"} or norm_st in {
            "skipped",
            "expired",
            "cancelled",
        }:
            return "skipped"
        # NEVER equate job status == "completed" with AI-refined unless explicitly refined!
        return "rule_only"

    for ev in events:
        et = _event_type(ev)
        ev_time = _event_timestamp(ev, zone=metric_zone)
        if ev_time is None or not (start_at <= ev_time <= end_at):
            continue
        if et not in {"desktop.recovery.telemetry", "desktop.wakeup.completed", "handoff.recovery.telemetry"}:
            continue
        payload = _event_payload(ev)
        rec_key = _safe_token(
            payload.get("job_id")
            or payload.get("run_key")
            or payload.get("unit_id")
            or ev.dedupe_key
            or ev.id,
            default=str(ev.id),
            max_len=80,
        )
        if rec_key in recovery_records:
            continue
        cp_ms = payload.get("ready_to_checkpoint_ms")
        wk_ms = payload.get("ready_to_wakeup_ms")
        recovery_records[rec_key] = {
            "checkpoint_ms": float(cp_ms) if isinstance(cp_ms, (int, float)) and cp_ms >= 0 else None,
            "wakeup_ms": float(wk_ms) if isinstance(wk_ms, (int, float)) and wk_ms >= 0 else None,
            "outcome": _classify_recovery_outcome(
                str(payload.get("refinement_outcome") or payload.get("outcome") or ""),
                str(payload.get("job_status") or payload.get("status") or ""),
                payload.get("ai_refined"),
            ),
        }

    for job in handoff_jobs:
        rec_key = _safe_token(job.run_key or job.id, default=str(job.id), max_len=80)
        if rec_key in recovery_records or str(job.id) in recovery_records:
            continue
        res = job.result if isinstance(job.result, dict) else {}
        cp_ms = res.get("ready_to_checkpoint_ms")
        wk_ms = res.get("ready_to_wakeup_ms")
        recovery_records[rec_key] = {
            "checkpoint_ms": float(cp_ms) if isinstance(cp_ms, (int, float)) and cp_ms >= 0 else None,
            "wakeup_ms": float(wk_ms) if isinstance(wk_ms, (int, float)) and wk_ms >= 0 else None,
            "outcome": _classify_recovery_outcome(
                str(res.get("refinement_outcome") or ""),
                str(job.status or ""),
                res.get("ai_refined"),
            ),
        }

    cp_latencies = [r["checkpoint_ms"] for r in recovery_records.values() if r["checkpoint_ms"] is not None]
    wk_latencies = [r["wakeup_ms"] for r in recovery_records.values() if r["wakeup_ms"] is not None]
    outcome_breakdown = {"skipped": 0, "rule_only": 0, "refined": 0, "failed": 0}
    for rec in recovery_records.values():
        outcome_breakdown[rec["outcome"]] += 1

    g4_desktop_recovery_signal = {
        "total_recovery_events": len(recovery_records),
        "ready_to_checkpoint_ms_p50": _percentile(cp_latencies, 0.5),
        "ready_to_checkpoint_ms_p95": _percentile(cp_latencies, 0.95),
        "ready_to_wakeup_ms_p50": _percentile(wk_latencies, 0.5),
        "ready_to_wakeup_ms_p95": _percentile(wk_latencies, 0.95),
        "outcome_breakdown": outcome_breakdown,
        "completed_job_equated_to_refined": False,
    }

    # ---- G5: Unit question -> answer -> feedback roundtrips + duplicate submit/schedule ----
    units_roundtrips: dict[tuple[int, str, str], set[str]] = {}
    seen_submit_identities: set[tuple[int, str, str]] = set()
    seen_duplicate_submit_events: set[str] = set()
    duplicate_submit_count = 0
    seen_schedule_keys: set[str] = set()
    seen_duplicate_schedule_events: set[str] = set()
    duplicate_schedule_count = 0

    for ev in events:
        et = _event_type(ev)
        ev_time = _event_timestamp(ev, zone=metric_zone)
        if ev_time is None or not (start_at <= ev_time <= end_at):
            continue
        payload = _event_payload(ev)
        entry = _event_entry(ev, payload)
        eid = str(ev.id)

        if et in {"classroom.unit.started", "classroom.roundtrip.unit"}:
            unit_id = _safe_token(payload.get("unit_id") or ev.session_id or eid, default=eid, max_len=80)
            ukey = (int(user_id), entry, unit_id)
            units_roundtrips.setdefault(ukey, set())
            active_teaching_units.add(f"unit:{unit_id}")

        elif et in {"classroom.roundtrip.completed", "classroom.unit.roundtrip"}:
            unit_id = _safe_token(payload.get("unit_id") or ev.session_id or eid, default=eid, max_len=80)
            ukey = (int(user_id), entry, unit_id)
            units_roundtrips.setdefault(ukey, set())
            active_teaching_units.add(f"unit:{unit_id}")
            rt_id = _safe_token(
                payload.get("roundtrip_id") or payload.get("turn_id") or payload.get("attempt_id") or ev.dedupe_key or eid,
                default=eid,
                max_len=80,
            )
            if eid in revoked_ids or rt_id in revoked_ids or payload.get("revoked") is True:
                continue
            is_complete = (
                bool(payload.get("question_asked", True))
                and bool(payload.get("learner_answered", True))
                and bool(payload.get("feedback_delivered", True))
                and not bool(payload.get("idle_chat", False))
            )
            if is_complete:
                units_roundtrips[ukey].add(rt_id)
                units_with_teaching_feedback.add(f"unit:{unit_id}")

        elif et in {"classroom.question_set.submitted", "classroom.answer.submitted"}:
            unit_id = _safe_token(
                payload.get("unit_id") or payload.get("block_id") or ev.session_id or eid,
                default=eid,
                max_len=80,
            )
            attempt_id = _safe_token(
                payload.get("attempt_id") or payload.get("submission_id") or payload.get("idempotency_key") or eid,
                default=eid,
                max_len=80,
            )
            sub_key = (int(user_id), unit_id, attempt_id)
            if payload.get("duplicate_submit") is True:
                if eid not in seen_duplicate_submit_events:
                    seen_duplicate_submit_events.add(eid)
                    duplicate_submit_count += 1
            elif sub_key in seen_submit_identities:
                duplicate_submit_count += 1
            else:
                seen_submit_identities.add(sub_key)
                ukey = (int(user_id), entry, unit_id)
                units_roundtrips.setdefault(ukey, set())
                active_teaching_units.add(f"unit:{unit_id}")
                if bool(payload.get("feedback_delivered", True)) and not bool(payload.get("revoked", False)):
                    units_roundtrips[ukey].add(attempt_id)
                    units_with_teaching_feedback.add(f"unit:{unit_id}")
            if payload.get("duplicate_schedule") is True and eid not in seen_duplicate_schedule_events:
                seen_duplicate_schedule_events.add(eid)
                duplicate_schedule_count += 1

        elif et == "classroom.submit.duplicate":
            dup_key = _safe_token(ev.dedupe_key or eid, default=eid, max_len=80)
            if dup_key not in seen_duplicate_submit_events:
                seen_duplicate_submit_events.add(dup_key)
                duplicate_submit_count += 1

        elif et in {"review.schedule.duplicate", "classroom.schedule.duplicate"}:
            dup_key = _safe_token(ev.dedupe_key or eid, default=eid, max_len=80)
            if dup_key not in seen_duplicate_schedule_events:
                seen_duplicate_schedule_events.add(dup_key)
                duplicate_schedule_count += 1

        elif et in {CanonicalEventType.REVIEW_SCHEDULED, CanonicalEventType.REVIEW_COMPLETED}:
            opp_key = _review_opportunity_key(payload)
            if opp_key:
                review_key = str(payload.get("review_key") or "").strip()
                sched_dt = _as_datetime(payload.get("scheduled_for"))
                norm_opp = f"{review_key}:{sched_dt.isoformat()}" if sched_dt is not None else opp_key
                sched_tag = f"{et}:{norm_opp}"
                if sched_tag in seen_schedule_keys:
                    duplicate_schedule_count += 1
                else:
                    seen_schedule_keys.add(sched_tag)

    total_units = len(units_roundtrips)
    total_roundtrips = sum(len(rts) for rts in units_roundtrips.values())
    zero_rt_units = sum(1 for rts in units_roundtrips.values() if len(rts) == 0)

    g5_classroom_signal = {
        "total_units": total_units,
        "total_complete_roundtrips": total_roundtrips,
        "avg_roundtrips_per_unit": round(total_roundtrips / total_units, 2) if total_units > 0 else None,
        "zero_roundtrip_units_count": zero_rt_units,
        "zero_roundtrip_rate_pct": _percent(zero_rt_units, total_units),
        "duplicate_submit_count": duplicate_submit_count,
        "duplicate_schedule_count": duplicate_schedule_count,
        "roundtrip_count_is_optimization_target": False,
    }

    # ---- Separated Teaching Coverage vs Verified Coverage ----
    skipped_retests = [r for r in retests if str(r.status or "") == "skipped"]
    eligible_retests = [r for r in retests if str(r.status or "") != "skipped"]
    missing_question_retests = [r for r in eligible_retests if not r.question_id]
    verified_retests = [
        r
        for r in eligible_retests
        if r.completed_at
        and r.completed_at <= end_at
        and r.answer_without_hints is True
        and r.evidence_quality == "answer_key"
        and r.question_id
        and r.status in ("passed", "failed")
        and r.response_score in (0, 100)
    ]
    verified_passed = sum(1 for r in verified_retests if r.status == "passed" and r.response_score == 100)

    coverage = {
        "teaching_coverage": {
            "active_learning_units": len(active_teaching_units),
            "units_with_teaching_feedback": len(units_with_teaching_feedback),
            "rate_pct": _percent(len(units_with_teaching_feedback), len(active_teaching_units)),
        },
        "verified_coverage": {
            "eligible_opportunities": len(eligible_retests),
            "verified_count": len(verified_retests),
            "passed_count": verified_passed,
            "skipped_count": len(skipped_retests),
            "missing_question_count": len(missing_question_retests),
            "coverage_rate_pct": _percent(len(verified_retests), len(eligible_retests)),
            "verified_pass_rate_pct": _percent(verified_passed, len(verified_retests)),
        },
        "teaching_and_verified_separated": True,
        "teaching_coverage_does_not_imply_verified_pass": True,
        "missing_posttest_counted_as_failure": False,
        "redirect_counted_as_failure": False,
    }

    return {
        "signals": {
            "g1_default_suggestion": g1_signal,
            "g2_open_answer_l1": g2_open_l1_signal,
            "g2_context_budget": g2_context_budget_signal,
            "g3_first_lesson": g3_first_lesson_signal,
            "g4_desktop_recovery": g4_desktop_recovery_signal,
            "g5_classroom_roundtrips": g5_classroom_signal,
        },
        "coverage": coverage,
    }


async def build_cold_start_diagnostics(
    db: AsyncSession,
    user_id: int,
    *,
    now: datetime | None = None,
    days: int = 28,
    time_zone: str = "UTC",
) -> dict[str, Any]:
    """Compute Section 9.2 cold-start diagnostic signals (D21, K11).

    Invariants:
    - Strictly user-scoped and read-only (dual-DB SQLite + PostgreSQL compatible).
    - Strictly deduplicated by ``(user_id, entry, unit_id/decision_id/attempt_id)``.
    - Stores/returns ONLY IDs, timestamps, categories, versions, ratios, and counts
      — ZERO raw chat, material, question, or learner answer prose.
    - Separates ``question_bank`` vs ``non_question_bank`` cohorts AND separates
      ``teaching_coverage`` vs ``verified_coverage``.
    - Missing exposure is NEVER proxied by API response counts; empty denominators
      always return ``None``; user redirect or missing post-test is NEVER labeled
      as failure.
    """
    if days < 1 or days > 90:
        raise ValueError("days 必须在 1 到 90 之间")
    clean_tz = validate_metric_time_zone(time_zone)
    metric_zone = ZoneInfo(clean_tz)
    end_at = _as_datetime(now, zone=metric_zone) or datetime.now(metric_zone).replace(tzinfo=None)
    start_at = end_at - timedelta(days=days)
    lookup_start = start_at - timedelta(days=7)

    events = [
        ev
        for ev in (
            await db.scalars(
                select(LearningEvent)
                .where(
                    LearningEvent.user_id == user_id,
                    LearningEvent.timestamp >= lookup_start,
                    LearningEvent.timestamp <= end_at,
                )
                .order_by(LearningEvent.timestamp.asc(), LearningEvent.id.asc())
            )
        ).all()
        if _event_timestamp(ev, zone=metric_zone) is not None
    ]

    return await _cold_start_from_events(db, user_id, start_at, end_at, days, metric_zone, events)


async def _cold_start_from_events(
    db: AsyncSession, user_id: int, start_at: datetime, end_at: datetime, days: int,
    metric_zone: ZoneInfo, events: list[LearningEvent],
) -> dict[str, Any]:
    from app.models.agent import AgentJob
    from app.models.material import Material
    from app.models.outcome import GoalOutcomePolicy, OutcomeRetest
    from app.models.question import Question

    clean_tz = metric_zone.key
    materials = list(
        (
            await db.execute(
                select(
                    Material.id,
                    Material.content_status,
                    Material.outline_status,
                    Material.created_at,
                ).where(
                    Material.user_id == user_id,
                    Material.created_at >= start_at,
                    Material.created_at <= end_at,
                )
            )
        ).all()
    )

    handoff_jobs = list(
        (
            await db.execute(
                select(
                    AgentJob.id,
                    AgentJob.run_key,
                    AgentJob.status,
                    AgentJob.created_at,
                    AgentJob.result,
                ).where(
                    AgentJob.user_id == user_id,
                    AgentJob.agent == "daily_handoff_gen",
                    AgentJob.created_at >= start_at,
                    AgentJob.created_at <= end_at,
                )
            )
        ).all()
    )

    retests = list(
        (
            await db.execute(
                select(
                    OutcomeRetest.id,
                    OutcomeRetest.status,
                    OutcomeRetest.completed_at,
                    OutcomeRetest.response_score,
                    OutcomeRetest.answer_without_hints,
                    OutcomeRetest.evidence_quality,
                    OutcomeRetest.question_id,
                    OutcomeRetest.due_date,
                ).where(
                    OutcomeRetest.user_id == user_id,
                    OutcomeRetest.due_date.between(start_at.date(), end_at.date()),
                )
            )
        ).all()
    )

    has_question = (
        await db.scalar(select(Question.id).where(Question.user_id == user_id).limit(1))
    ) is not None
    has_exam_policy = (
        await db.scalar(
            select(GoalOutcomePolicy.id)
            .where(GoalOutcomePolicy.user_id == user_id, GoalOutcomePolicy.mode.in_(("exam", "past_exam", "source_based")),
                   GoalOutcomePolicy.source_material_id.is_not(None))
            .limit(1)
        )
    ) is not None
    has_retest_question = any(r.question_id is not None for r in retests)
    default_cohort = (
        "question_bank" if (has_question or has_exam_policy or has_retest_question) else "non_question_bank"
    )

    revoked_ids: set[str] = set()
    for ev in events:
        if _event_type(ev) in _REVOCATION_EVENT_TYPES:
            payload = _event_payload(ev)
            for key in ("event_id", "target_event_id", "attempt_id", "evidence_id", "roundtrip_id", "unit_id", "decision_id"):
                val = payload.get(key)
                if val is not None and str(val).strip():
                    revoked_ids.add(str(val).strip())

    overall = _compute_cold_start_cohort_diagnostics(
        user_id=user_id,
        events=events,
        materials=materials,
        handoff_jobs=handoff_jobs,
        retests=retests,
        revoked_ids=revoked_ids,
        start_at=start_at,
        end_at=end_at,
        metric_zone=metric_zone,
    )

    cohort_events: dict[str, list[LearningEvent]] = {"question_bank": [], "non_question_bank": []}
    for ev in events:
        cohort = _resolve_event_cohort(_event_payload(ev), default_cohort)
        cohort_events[cohort].append(ev)

    by_cohort: dict[str, dict[str, Any]] = {}
    for cohort_name in ("question_bank", "non_question_bank"):
        is_default = cohort_name == default_cohort
        cohort_retests = [
            r
            for r in retests
            if ("question_bank" if r.question_id is not None else default_cohort) == cohort_name
        ]
        by_cohort[cohort_name] = _compute_cold_start_cohort_diagnostics(
            user_id=user_id,
            events=cohort_events[cohort_name],
            materials=materials if is_default else [],
            handoff_jobs=handoff_jobs if is_default else [],
            retests=cohort_retests,
            revoked_ids=revoked_ids,
            start_at=start_at,
            end_at=end_at,
            metric_zone=metric_zone,
        )

    return {
        "diagnostics_version": COLD_START_DIAGNOSTICS_VERSION,
        "user_id": int(user_id),
        "user_cohort": default_cohort,
        "generated_at": end_at.replace(tzinfo=metric_zone).isoformat(),
        "period": {
            "start_at": start_at.replace(tzinfo=metric_zone).isoformat(),
            "end_at": end_at.replace(tzinfo=metric_zone).isoformat(),
            "days": days,
            "time_zone": clean_tz,
        },
        "signals": overall["signals"],
        "coverage": overall["coverage"],
        "by_cohort": by_cohort,
        "invariants": {
            "content_free": True,
            "raw_prose_copied": False,
            "api_response_proxy_used": False,
            "empty_denominator_returns_none": True,
            "redirect_counted_as_failure": False,
            "missing_posttest_counted_as_failure": False,
            "counts_as_ability_evidence": False,
        },
    }
