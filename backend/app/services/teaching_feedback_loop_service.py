"""G7 Teaching Feedback Loop, Execution Receipt Pairing, Cognitive Mirror, and Autonomy Progression.

Pure domain module: 0 DB calls, 0 LLM calls, 0 network calls, 0 implicit clocks.
All timestamps are normalized through ``app.utils.utc.to_utc``; callers always
pass explicit timestamps where ordering matters.

Key v1.2 invariants (C31-C35):
- Five execution stages are strictly separated:
  ``planned_only``, ``interrupted``, ``displayed_no_attempt``,
  ``attempted_no_posttest``, and ``complete_chain``.
  ONLY ``complete_chain`` enters strategy outcomes; missing stages are NEVER
  scored 0.
- Single-attribution pairing binds ONLY the FIRST verifiable opportunity for
  the SAME ``(user_id, scope_key, capability_id)`` with a comparable
  ``difficulty_band`` strictly after execution. Competing strategies attribute
  AT MOST ONCE to the most recent matching execution (or remain unattributed
  on an exact timestamp tie). Replay is deterministic and idempotent.
- Layer 1 adjusts immediately on current-turn feedback or explicit user
  override/opt-out without writing permanent personality labels or re-sending
  through another channel.
- Layer 2 pairs per-concept FIRST (never crediting concept A from concept B's
  post-test), then aggregates comparable strata within the same user and task
  type. Emits AT MOST ONE reversible single-trial suggestion and stops
  immediately on counter-evidence (2 consecutive contrary outcomes, user
  denial, or evidence revocation). Never changes formal scheduling or mastery
  thresholds.
- Post-1.2 Layer 3 (``Post12LongTermContract``) is strictly dormant/disabled.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
import re
from typing import Any, Literal, Mapping, Sequence

from app.utils.utc import to_utc, to_utc_iso

FEEDBACK_LOOP_CONTRACT_VERSION = "g7-feedback-loop-v1.2"

ExecutionStage = Literal[
    "planned_only",
    "interrupted",
    "displayed_no_attempt",
    "attempted_no_posttest",
    "complete_chain",
]

ALL_EXECUTION_STAGES: tuple[ExecutionStage, ...] = (
    "planned_only",
    "interrupted",
    "displayed_no_attempt",
    "attempted_no_posttest",
    "complete_chain",
)

TaskType = Literal["initial_learning", "discrimination", "derivation", "transfer"]

VALID_TASK_TYPES: frozenset[str] = frozenset(
    {"initial_learning", "discrimination", "derivation", "transfer"}
)

AutonomyStage = Literal[
    "not_started",
    "followed_demo",
    "picked_counterexample",
    "designed_own_check_and_revised",
]

AutonomyActionKind = Literal[
    "followed_demo",
    "picked_counterexample",
    "designed_own_check",
    "revised_after_check",
    "clicked_only",
    "parroted_ai_proposal",
    "declined_reflection",
]

PredictionSource = Literal[
    "self_reported_understood",
    "explicit_prediction",
    "chat_length_proxy",
    "reading_duration_proxy",
    "tone_proxy",
]

_VERIFIABLE_PREDICTION_SOURCES: frozenset[str] = frozenset(
    {"self_reported_understood", "explicit_prediction"}
)

_UNKNOWN_VALUES: frozenset[str] = frozenset({"", "unknown", "none_recorded", "unverified"})

_WORKED_EXAMPLE_OVERRIDE_RE = re.compile(
    r"(?:先给示范|先示范|直接给例子|先看示范|先给例子|先讲例子|show\s+example\s+first|give\s+me\s+an?\s+example\s+first|worked\s+example\s+first)",
    re.IGNORECASE,
)
_OPT_OUT_REMINDER_RE = re.compile(
    r"(?:别再这样提醒|不要再这样提醒|别这样提醒|不用这样提醒|别再提醒|不要再提醒|关掉这类提醒|stop\s+reminding\s+me|don'?t\s+remind\s+me|mute\s+this\s+reminder)",
    re.IGNORECASE,
)
_DENY_STRATEGY_RE = re.compile(
    r"(?:不用换|别换教法|保持原来的|不适合我|不用试这个|撤销这个建议|don'?t\s+change\s+strategy|not\s+my\s+style|revert\s+strategy)",
    re.IGNORECASE,
)


def _norm_token(value: Any, *, default: str = "unknown") -> str:
    text = str(value).strip().lower() if value is not None else ""
    return text or default


def _norm_id(value: Any) -> str:
    if value is None:
        return ""
    return str(value).strip()


def _parse_dt(value: datetime | str | None) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return to_utc(value)
    if isinstance(value, str) and value.strip():
        try:
            return to_utc(datetime.fromisoformat(value.strip().replace("Z", "+00:00")))
        except ValueError:
            return None
    return None


def _rate_pct(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator * 100.0, 1)


def _rate_ratio(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator, 4)


# ---------------------------------------------------------------------------
# Post-1.2 Layer 3 Dormant Contract (Strictly OFF in v1.2)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Post12LongTermContract:
    """Explicitly dormant Post-1.2 Layer 3 contract.

    All observation fields are nullable and default to ``None``. In v1.2,
    ``auto_weighting_enabled`` and ``proactive_rhythm_prompt_enabled`` are
    strictly disabled and MUST NOT activate collection, background queues,
    rhythm prompts, or automatic re-scheduling.
    """

    task_group: str | None = None
    observation_window_days: int | None = None
    sample_count: int | None = None
    counter_evidence_count: int | None = None
    policy_version: str | None = None
    candidate_window: str | None = None
    timezone: str | None = None
    consent_status: Literal["disabled", "unknown", "revoked"] = "disabled"
    expires_at: str | None = None
    auto_weighting_enabled: bool = False
    proactive_rhythm_prompt_enabled: bool = False

    def __post_init__(self) -> None:
        if self.auto_weighting_enabled or self.proactive_rhythm_prompt_enabled:
            raise ValueError(
                "Post-1.2 Layer 3 auto_weighting_enabled and proactive_rhythm_prompt_enabled "
                "must remain False in v1.2"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_group": self.task_group,
            "observation_window_days": self.observation_window_days,
            "sample_count": self.sample_count,
            "counter_evidence_count": self.counter_evidence_count,
            "policy_version": self.policy_version,
            "candidate_window": self.candidate_window,
            "timezone": self.timezone,
            "consent_status": self.consent_status,
            "expires_at": self.expires_at,
            "auto_weighting_enabled": False,
            "proactive_rhythm_prompt_enabled": False,
        }


def describe_post_12_dormancy(
    contract: Post12LongTermContract | None = None,
) -> dict[str, Any]:
    """Return explicit v1.2 dormancy status; works cleanly when contract is None."""

    resolved = contract if contract is not None else Post12LongTermContract()
    return {
        "dormant": True,
        "collection_started": False,
        "queues_created": False,
        "auto_weighting_enabled": False,
        "proactive_rhythm_prompt_enabled": False,
        "auto_rescheduling_enabled": False,
        "nullable_fields_supported": True,
        "contract": resolved.to_dict(),
    }


# ---------------------------------------------------------------------------
# C31 & C32: 5-Stage Execution Receipts & Strict Single-Attribution Pairing
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TeachingExecutionReceipt:
    """One recorded teaching strategy plan / execution / learner attempt."""

    receipt_id: str
    user_id: int
    scope_key: str
    decision_version: str
    action_id: str
    strategy: str
    basis_event_id: str | int | None
    capability_id: str | int
    difficulty_band: str
    hint_exposure: str
    occurred_at: datetime
    task_type: TaskType | None = None
    goal_id: int | None = None
    planned_in_prompt: bool = True
    reply_completed: bool = False
    stream_interrupted: bool = False
    question_displayed: bool = False
    execution_evidence_verified: bool | None = None
    answer_revealed_before_attempt: bool = False
    learner_attempted: bool = False
    attempt_id: str | int | None = None
    revoked: bool = False
    attempted_at: datetime | None = None

    def normalized_occurred_at(self) -> datetime:
        return to_utc(self.occurred_at)

    def normalized_capability_id(self) -> str:
        return _norm_id(self.capability_id)

    def normalized_scope_key(self) -> str:
        raw = str(self.scope_key or "").strip()
        if raw:
            return raw
        if self.goal_id is not None:
            return f"goal:{int(self.goal_id)}"
        return "account"

    def execution_evidence_status(self) -> Literal["interrupted", "verified", "unknown", "planned_only"]:
        if self.stream_interrupted:
            return "interrupted"
        if self.execution_evidence_verified is False:
            return "unknown"
        if self.reply_completed and (self.question_displayed or self.execution_evidence_verified is True):
            return "verified"
        if self.reply_completed:
            return "unknown"
        return "planned_only"

    def pre_pairing_stage(self) -> ExecutionStage:
        """Classify a receipt before post-test pairing (C31)."""

        if self.stream_interrupted:
            return "interrupted"
        evidence_status = self.execution_evidence_status()
        if evidence_status != "verified":
            return "planned_only"
        if not self.learner_attempted:
            return "displayed_no_attempt"
        return "attempted_no_posttest"


@dataclass(frozen=True)
class VerifiablePosttestOpportunity:
    """One verifiable subsequent check for a user, scope, and capability."""

    subsequent_event_id: str | int
    user_id: int
    scope_key: str
    capability_id: str | int
    difficulty_band: str
    hint_exposure: str
    outcome_type: str
    passed: bool | None
    observed_at: datetime
    goal_id: int | None = None
    is_independent: bool = True
    verifiable: bool = True
    revoked: bool = False
    dedupe_key: str | None = None

    def normalized_observed_at(self) -> datetime:
        return to_utc(self.observed_at)

    def normalized_capability_id(self) -> str:
        return _norm_id(self.capability_id)

    def normalized_scope_key(self) -> str:
        raw = str(self.scope_key or "").strip()
        if raw:
            return raw
        if self.goal_id is not None:
            return f"goal:{int(self.goal_id)}"
        return "account"


@dataclass(frozen=True)
class StrategyAttributionRecord:
    """Exact single-attribution pairing record (C32)."""

    user_id: int
    scope_key: str
    decision_version: str
    action_id: str
    strategy: str
    basis_event_id: str | None
    capability_id: str
    difficulty_band: str
    hint_exposure: str
    subsequent_event_id: str
    receipt_id: str
    task_type: TaskType | None
    outcome_type: str
    passed: bool
    receipt_occurred_at: str
    posttest_observed_at: str
    posttest_hint_exposure: str
    independent_attempt_condition_met: bool

    def pairing_tuple(self) -> tuple[Any, ...]:
        return (
            self.user_id,
            self.scope_key,
            self.decision_version,
            self.action_id,
            self.strategy,
            self.basis_event_id,
            self.capability_id,
            self.difficulty_band,
            self.hint_exposure,
            self.subsequent_event_id,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "scope_key": self.scope_key,
            "decision_version": self.decision_version,
            "action_id": self.action_id,
            "strategy": self.strategy,
            "basis_event_id": self.basis_event_id,
            "capability_id": self.capability_id,
            "difficulty_band": self.difficulty_band,
            "hint_exposure": self.hint_exposure,
            "subsequent_event_id": self.subsequent_event_id,
            "receipt_id": self.receipt_id,
            "task_type": self.task_type,
            "outcome_type": self.outcome_type,
            "passed": self.passed,
            "receipt_occurred_at": self.receipt_occurred_at,
            "posttest_observed_at": self.posttest_observed_at,
            "posttest_hint_exposure": self.posttest_hint_exposure,
            "independent_attempt_condition_met": self.independent_attempt_condition_met,
        }


@dataclass(frozen=True)
class UnattributedPosttest:
    subsequent_event_id: str
    user_id: int
    scope_key: str
    capability_id: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "subsequent_event_id": self.subsequent_event_id,
            "user_id": self.user_id,
            "scope_key": self.scope_key,
            "capability_id": self.capability_id,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ExecutionReceiptPairingReport:
    """Deterministic 5-stage report + single-attribution strategy outcomes."""

    contract_version: str
    stages: dict[ExecutionStage, dict[str, Any]]
    attributions: tuple[StrategyAttributionRecord, ...]
    strategy_outcomes: dict[str, dict[str, Any]]
    unattributed_posttests: tuple[UnattributedPosttest, ...]
    needs_manual_spot_check_receipt_ids: tuple[str, ...]
    deduplicated_receipt_duplicates: int
    deduplicated_posttest_duplicates: int
    revoked_receipt_count: int
    revoked_posttest_count: int
    incomparable_rejection_count: int
    ambiguous_tie_count: int
    missing_values_scored_zero: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract_version": self.contract_version,
            "stages": {
                stage: {
                    "count": int(info["count"]),
                    "receipt_ids": list(info["receipt_ids"]),
                    "enters_strategy_outcomes": bool(info["enters_strategy_outcomes"]),
                    "scored_zero_on_missing": False,
                }
                for stage, info in self.stages.items()
            },
            "attributions": [item.to_dict() for item in self.attributions],
            "strategy_outcomes": {
                strategy: dict(stats) for strategy, stats in self.strategy_outcomes.items()
            },
            "unattributed_posttests": [item.to_dict() for item in self.unattributed_posttests],
            "needs_manual_spot_check_receipt_ids": list(self.needs_manual_spot_check_receipt_ids),
            "deduplicated_receipt_duplicates": self.deduplicated_receipt_duplicates,
            "deduplicated_posttest_duplicates": self.deduplicated_posttest_duplicates,
            "revoked_receipt_count": self.revoked_receipt_count,
            "revoked_posttest_count": self.revoked_posttest_count,
            "incomparable_rejection_count": self.incomparable_rejection_count,
            "ambiguous_tie_count": self.ambiguous_tie_count,
            "missing_values_scored_zero": False,
        }


def _dedupe_receipts(
    receipts: Sequence[TeachingExecutionReceipt],
) -> tuple[list[TeachingExecutionReceipt], int, int]:
    """A revocation wins over a replay. Interrupted execution cannot be promoted."""

    by_key: dict[tuple[int, str], TeachingExecutionReceipt] = {}
    duplicates = 0
    for item in sorted(receipts, key=lambda r: (not r.revoked, not r.stream_interrupted,
                                               r.normalized_occurred_at(), str(r))):
        rid = _norm_id(item.receipt_id) or (
            f"{item.normalized_scope_key()}:{item.decision_version}:{item.action_id}:"
            f"{item.strategy}:{item.normalized_capability_id()}:{to_utc_iso(item.normalized_occurred_at())}"
        )
        key = (int(item.user_id), rid)
        if key in by_key:
            duplicates += 1
            continue
        by_key[key] = item

    active: list[TeachingExecutionReceipt] = []
    revoked_count = 0
    for item in by_key.values():
        if item.revoked:
            revoked_count += 1
            continue
        active.append(item)

    active.sort(key=lambda r: (r.normalized_occurred_at(), int(r.user_id), _norm_id(r.receipt_id)))
    return active, duplicates, revoked_count


def _dedupe_posttests(
    posttests: Sequence[VerifiablePosttestOpportunity],
) -> tuple[list[VerifiablePosttestOpportunity], int, int]:
    """Deduplicate post-test opportunities deterministically on replay."""

    by_key: dict[tuple[int, str], VerifiablePosttestOpportunity] = {}
    duplicates = 0
    seen_events: set[tuple[int, str]] = set()
    seen_dedupes = set()
    for item in sorted(posttests, key=lambda p: (not p.revoked, p.normalized_observed_at(), str(p))):
        event_key = (int(item.user_id), _norm_id(item.subsequent_event_id))
        pid = _norm_id(item.dedupe_key) or event_key[1]
        key = (int(item.user_id), pid)
        duplicate = key in seen_dedupes or event_key in seen_events
        seen_dedupes.add(key)
        seen_events.add(event_key)
        if duplicate:
            duplicates += 1
            continue
        by_key[key] = item

    active: list[VerifiablePosttestOpportunity] = []
    revoked_count = 0
    for item in by_key.values():
        if item.revoked:
            revoked_count += 1
            continue
        active.append(item)

    active.sort(
        key=lambda p: (p.normalized_observed_at(), int(p.user_id), _norm_id(p.subsequent_event_id))
    )
    return active, duplicates, revoked_count


def _difficulty_comparable(receipt_band: str, posttest_band: str) -> bool:
    left = _norm_token(receipt_band)
    right = _norm_token(posttest_band)
    if left in _UNKNOWN_VALUES or right in _UNKNOWN_VALUES:
        return False
    return left == right


def pair_execution_receipts(
    receipts: Sequence[TeachingExecutionReceipt],
    posttests: Sequence[VerifiablePosttestOpportunity],
) -> ExecutionReceiptPairingReport:
    """Classify receipts into 5 strict stages and perform single-attribution pairing.

    Guarantees (C31 & C32):
    - ``planned_only``, ``interrupted``, ``displayed_no_attempt``, and
      ``attempted_no_posttest`` are preserved separately and NEVER scored 0.
    - ONLY ``complete_chain`` enters ``strategy_outcomes``.
    - Each verifiable post-test is attributed AT MOST ONCE, strictly within the
      same ``(user_id, scope_key, capability_id)`` (and ``goal_id`` when set)
      and comparable ``difficulty_band``.
    - Each execution claims ONLY the FIRST verifiable opportunity after it; if
      multiple matching executions compete for the same post-test, only the
      most recent execution receives credit (or unattributed if tied on exact
      timestamp).
    """

    active_receipts, receipt_dupes, revoked_receipts = _dedupe_receipts(receipts)
    active_posttests, posttest_dupes, revoked_posttests = _dedupe_posttests(posttests)

    stage_buckets: dict[ExecutionStage, list[str]] = {stage: [] for stage in ALL_EXECUTION_STAGES}
    spot_check_ids: list[str] = []

    eligible_by_key: dict[tuple[int, str, str], list[TeachingExecutionReceipt]] = defaultdict(list)
    final_stage: dict[tuple[int, str], ExecutionStage] = {}

    for receipt in active_receipts:
        rid = _norm_id(receipt.receipt_id)
        if receipt.execution_evidence_status() == "unknown":
            spot_check_ids.append(rid)
        pre_stage = receipt.pre_pairing_stage()
        final_stage[(int(receipt.user_id), rid)] = pre_stage
        if (pre_stage == "attempted_no_posttest" and receipt.normalized_capability_id()
                and not receipt.answer_revealed_before_attempt
                and _norm_token(receipt.hint_exposure) not in _UNKNOWN_VALUES | {"solution_revealed"}
                and _norm_token(receipt.strategy) not in _UNKNOWN_VALUES):
            group_key = (
                int(receipt.user_id),
                receipt.normalized_scope_key(),
                receipt.normalized_capability_id(),
            )
            eligible_by_key[group_key].append(receipt)

    posttests_by_key: dict[tuple[int, str, str], list[VerifiablePosttestOpportunity]] = defaultdict(list)
    unattributed: list[UnattributedPosttest] = []

    for posttest in active_posttests:
        pid = _norm_id(posttest.subsequent_event_id)
        scope_key = posttest.normalized_scope_key()
        cap_id = posttest.normalized_capability_id()
        if (not pid or not cap_id or not posttest.verifiable or not isinstance(posttest.passed, bool)
                or not posttest.is_independent or _norm_token(posttest.hint_exposure) != "none"):
            unattributed.append(
                UnattributedPosttest(
                    subsequent_event_id=pid,
                    user_id=int(posttest.user_id),
                    scope_key=scope_key,
                    capability_id=cap_id,
                    reason=("non_independent_posttest" if posttest.verifiable and isinstance(posttest.passed, bool)
                            and (not posttest.is_independent or _norm_token(posttest.hint_exposure) != 'none')
                            else "not_verifiable_outcome"),
                )
            )
            continue
        posttests_by_key[(int(posttest.user_id), scope_key, cap_id)].append(posttest)

    attributions: list[StrategyAttributionRecord] = []
    consumed_receipt_keys: set[tuple[int, str]] = set()
    incomparable_rejections = 0
    ambiguous_ties = 0

    for group_key in sorted(posttests_by_key.keys()):
        group_posttests = posttests_by_key[group_key]
        group_receipts = eligible_by_key.get(group_key, [])

        for posttest in group_posttests:
            pid = _norm_id(posttest.subsequent_event_id)
            p_time = posttest.normalized_observed_at()
            prior_open = [
                r
                for r in group_receipts
                if (int(r.user_id), _norm_id(r.receipt_id)) not in consumed_receipt_keys
                and r.normalized_occurred_at() < p_time
                and (r.attempted_at is None or to_utc(r.attempted_at) < p_time)
                and pid not in {_norm_id(r.attempt_id), _norm_id(r.basis_event_id)}
            ]
            if not prior_open:
                unattributed.append(
                    UnattributedPosttest(
                        subsequent_event_id=pid,
                        user_id=int(posttest.user_id),
                        scope_key=posttest.normalized_scope_key(),
                        capability_id=posttest.normalized_capability_id(),
                        reason="no_prior_execution",
                    )
                )
                continue

            # Filter out cross-goal mismatches (defense-in-depth beyond scope_key)
            same_goal_open = [
                r
                for r in prior_open
                if r.goal_id == posttest.goal_id
            ]
            if not same_goal_open:
                unattributed.append(
                    UnattributedPosttest(
                        subsequent_event_id=pid,
                        user_id=int(posttest.user_id),
                        scope_key=posttest.normalized_scope_key(),
                        capability_id=posttest.normalized_capability_id(),
                        reason="cross_goal_mismatch",
                    )
                )
                continue

            # The first independent opportunity closes the slot even when its
            # difficulty is incomparable; never cherry-pick a later result.
            for r in same_goal_open:
                consumed_receipt_keys.add((int(r.user_id), _norm_id(r.receipt_id)))
            comparable = [
                r
                for r in same_goal_open
                if _difficulty_comparable(r.difficulty_band, posttest.difficulty_band)
            ]
            if not comparable:
                incomparable_rejections += 1
                unattributed.append(
                    UnattributedPosttest(
                        subsequent_event_id=pid,
                        user_id=int(posttest.user_id),
                        scope_key=posttest.normalized_scope_key(),
                        capability_id=posttest.normalized_capability_id(),
                        reason="incomparable_difficulty_band",
                    )
                )
                continue

            latest_ts = max(r.normalized_occurred_at() for r in comparable)
            most_recent = [r for r in comparable if r.normalized_occurred_at() == latest_ts]

            if len(most_recent) > 1:
                ambiguous_ties += 1
                unattributed.append(
                    UnattributedPosttest(
                        subsequent_event_id=pid,
                        user_id=int(posttest.user_id),
                        scope_key=posttest.normalized_scope_key(),
                        capability_id=posttest.normalized_capability_id(),
                        reason="ambiguous_tie",
                    )
                )
                continue

            winner = most_recent[0]
            winner_key = (int(winner.user_id), _norm_id(winner.receipt_id))
            final_stage[winner_key] = "complete_chain"

            attributions.append(
                StrategyAttributionRecord(
                    user_id=int(winner.user_id),
                    scope_key=winner.normalized_scope_key(),
                    decision_version=str(winner.decision_version),
                    action_id=str(winner.action_id),
                    strategy=str(winner.strategy),
                    basis_event_id=(
                        _norm_id(winner.basis_event_id)
                        if winner.basis_event_id is not None
                        else None
                    ),
                    capability_id=winner.normalized_capability_id(),
                    difficulty_band=_norm_token(winner.difficulty_band),
                    hint_exposure=_norm_token(winner.hint_exposure),
                    subsequent_event_id=pid,
                    receipt_id=_norm_id(winner.receipt_id),
                    task_type=winner.task_type,
                    outcome_type=_norm_token(posttest.outcome_type),
                    passed=bool(posttest.passed),
                    receipt_occurred_at=to_utc_iso(winner.normalized_occurred_at()),
                    posttest_observed_at=to_utc_iso(p_time),
                    posttest_hint_exposure=_norm_token(posttest.hint_exposure),
                    independent_attempt_condition_met=(_norm_token(winner.hint_exposure) == 'none'
                                                       and not winner.answer_revealed_before_attempt),
                )
            )

    # Populate final 5-stage buckets cleanly
    for receipt in active_receipts:
        rid = _norm_id(receipt.receipt_id)
        stage = final_stage[(int(receipt.user_id), rid)]
        stage_buckets[stage].append(rid)

    # Strategy outcomes are strictly computed ONLY from complete_chain attributions
    by_strategy: dict[str, list[StrategyAttributionRecord]] = defaultdict(list)
    for attr in attributions:
        by_strategy[attr.strategy].append(attr)

    strategy_outcomes: dict[str, dict[str, Any]] = {}
    for strategy in sorted(by_strategy.keys()):
        rows = by_strategy[strategy]
        passed_count = sum(1 for r in rows if r.passed)
        total = len(rows)
        strategy_outcomes[strategy] = {
            "complete_chain_count": total,
            "passed_count": passed_count,
            "failed_count": total - passed_count,
            "pass_rate_pct": _rate_pct(passed_count, total),
            "distinct_capabilities": len({r.capability_id for r in rows}),
        }

    stages_view: dict[ExecutionStage, dict[str, Any]] = {
        stage: {
            "count": len(stage_buckets[stage]),
            "receipt_ids": tuple(stage_buckets[stage]),
            "enters_strategy_outcomes": stage == "complete_chain",
        }
        for stage in ALL_EXECUTION_STAGES
    }

    return ExecutionReceiptPairingReport(
        contract_version=FEEDBACK_LOOP_CONTRACT_VERSION,
        stages=stages_view,
        attributions=tuple(attributions),
        strategy_outcomes=strategy_outcomes,
        unattributed_posttests=tuple(unattributed),
        needs_manual_spot_check_receipt_ids=tuple(spot_check_ids),
        deduplicated_receipt_duplicates=receipt_dupes,
        deduplicated_posttest_duplicates=posttest_dupes,
        revoked_receipt_count=revoked_receipts,
        revoked_posttest_count=revoked_posttests,
        incomparable_rejection_count=incomparable_rejections,
        ambiguous_tie_count=ambiguous_ties,
        missing_values_scored_zero=False,
    )


# ---------------------------------------------------------------------------
# Layer 1: Immediate Turn Adjustment & User Override / Opt-Out (C34)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Layer1ImmediateDecision:
    """Immediate current-turn adjustment without waiting for multi-day data."""

    applied: bool
    action: Literal[
        "keep_current",
        "switch_strategy",
        "worked_example_first",
        "opt_out_stopped",
        "trial_revoked",
    ]
    selected_strategy: str | None
    reversible: bool = True
    stop_immediately: bool = False
    suppress_cross_channel_resend: bool = False
    writes_permanent_personality_label: bool = False
    waited_for_multiday_data: bool = False
    reason: str = ""
    evidence_refs: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "applied": self.applied,
            "action": self.action,
            "selected_strategy": self.selected_strategy,
            "reversible": self.reversible,
            "stop_immediately": self.stop_immediately,
            "suppress_cross_channel_resend": self.suppress_cross_channel_resend,
            "writes_permanent_personality_label": False,
            "waited_for_multiday_data": False,
            "reason": self.reason,
            "evidence_refs": list(self.evidence_refs),
        }


def evaluate_layer1_immediate_adjustment(
    *,
    current_strategy: str | None = None,
    user_override_text: str | None = None,
    explicit_opt_out: bool = False,
    explicit_worked_example_first: bool = False,
    explicit_deny_trial: bool = False,
    current_turn_failed: bool = False,
    repeated_misconception_count: int = 0,
    evidence_refs: Sequence[str] = (),
) -> Layer1ImmediateDecision:
    """Apply Layer 1 immediate current-turn adjustment or user override/opt-out.

    User opt-out or override ALWAYS takes immediate precedence, NEVER writes
    permanent personality labels, and NEVER re-sends via another channel.
    """

    text = str(user_override_text or "").strip()
    refs = tuple(str(r) for r in evidence_refs if r is not None)

    is_opt_out = bool(explicit_opt_out or (text and _OPT_OUT_REMINDER_RE.search(text)))
    is_worked_example = bool(
        explicit_worked_example_first or (text and _WORKED_EXAMPLE_OVERRIDE_RE.search(text))
    )
    is_deny = bool(explicit_deny_trial or (text and _DENY_STRATEGY_RE.search(text)))

    if is_opt_out:
        return Layer1ImmediateDecision(
            applied=True,
            action="opt_out_stopped",
            selected_strategy="worked_example_first" if is_worked_example else current_strategy,
            reversible=True,
            stop_immediately=True,
            suppress_cross_channel_resend=True,
            writes_permanent_personality_label=False,
            waited_for_multiday_data=False,
            reason="用户明确要求停用此类提醒，已立即停止且不换渠道重发、不写入永久性格标签。",
            evidence_refs=refs,
        )

    if is_worked_example:
        return Layer1ImmediateDecision(
            applied=True,
            action="worked_example_first",
            selected_strategy="worked_example_first",
            reversible=True,
            stop_immediately=True,
            suppress_cross_channel_resend=True,
            writes_permanent_personality_label=False,
            waited_for_multiday_data=False,
            reason="已按用户当轮纠偏立即切回先给示范，可随时调整。",
            evidence_refs=refs,
        )

    if is_deny:
        return Layer1ImmediateDecision(
            applied=True,
            action="trial_revoked",
            selected_strategy=current_strategy,
            reversible=True,
            stop_immediately=True,
            suppress_cross_channel_resend=True,
            writes_permanent_personality_label=False,
            waited_for_multiday_data=False,
            reason="用户否认当前教法调整，已立即撤销当次尝试。",
            evidence_refs=refs,
        )

    if repeated_misconception_count >= 2 or current_turn_failed:
        next_strategy = (
            "contrastive_examples"
            if current_strategy != "contrastive_examples"
            else "try_first_then_example"
        )
        return Layer1ImmediateDecision(
            applied=True,
            action="switch_strategy",
            selected_strategy=next_strategy,
            reversible=True,
            stop_immediately=False,
            suppress_cross_channel_resend=False,
            writes_permanent_personality_label=False,
            waited_for_multiday_data=False,
            reason="根据本轮作答偏差立即切换一个具体讲法，无需等待多日样本。",
            evidence_refs=refs,
        )

    return Layer1ImmediateDecision(
        applied=False,
        action="keep_current",
        selected_strategy=current_strategy,
        reversible=True,
        stop_immediately=False,
        suppress_cross_channel_resend=False,
        writes_permanent_personality_label=False,
        waited_for_multiday_data=False,
        reason="当前轮次无需额外教法变更。",
        evidence_refs=refs,
    )


# ---------------------------------------------------------------------------
# Layer 2: Cross-Concept Task-Type Observation (C33)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ReversibleTrialSuggestion:
    """At most ONE reversible single-trial suggestion supported by comparable evidence."""

    suggested_strategy: str
    baseline_strategy: str | None
    task_type: TaskType
    difficulty_band: str
    hint_exposure: str
    outcome_type: str
    comparable_sample_count: int
    comparable_concepts_count: int
    suggested_pass_rate_pct: float
    baseline_pass_rate_pct: float | None
    factual_reason: str
    evidence_event_ids: tuple[str, ...]
    trial_only: bool = True
    reversible: bool = True
    changes_formal_scheduling: bool = False
    changes_mastery_thresholds: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "suggested_strategy": self.suggested_strategy,
            "baseline_strategy": self.baseline_strategy,
            "task_type": self.task_type,
            "difficulty_band": self.difficulty_band,
            "hint_exposure": self.hint_exposure,
            "outcome_type": self.outcome_type,
            "comparable_sample_count": self.comparable_sample_count,
            "comparable_concepts_count": self.comparable_concepts_count,
            "suggested_pass_rate_pct": self.suggested_pass_rate_pct,
            "baseline_pass_rate_pct": self.baseline_pass_rate_pct,
            "factual_reason": self.factual_reason,
            "evidence_event_ids": list(self.evidence_event_ids),
            "trial_only": True,
            "reversible": True,
            "changes_formal_scheduling": False,
            "changes_mastery_thresholds": False,
        }


@dataclass(frozen=True)
class Layer2TaskTypeObservation:
    """Cross-concept observation strictly within one user & comparable stratum."""

    user_id: int
    task_type: TaskType
    stratification: dict[str, str]
    status: Literal[
        "single_trial_suggested",
        "insufficient_comparable_samples",
        "stopped_by_counter_evidence",
        "revoked_by_user",
        "no_better_alternative",
    ]
    single_trial_suggestion: ReversibleTrialSuggestion | None
    comparable_by_strategy: dict[str, dict[str, Any]]
    incomparable_excluded_count: int
    cross_user_excluded_count: int
    revoked_excluded_count: int
    stopped_strategies: tuple[str, ...]
    changes_formal_scheduling: bool = False
    changes_mastery_thresholds: bool = False
    permanent_auto_weighting: bool = False
    proactive_rhythm_prompt: bool = False
    post_12_dormancy: dict[str, Any] = field(default_factory=describe_post_12_dormancy)

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "task_type": self.task_type,
            "stratification": dict(self.stratification),
            "status": self.status,
            "single_trial_suggestion": (
                self.single_trial_suggestion.to_dict()
                if self.single_trial_suggestion is not None
                else None
            ),
            "comparable_by_strategy": {
                k: dict(v) for k, v in self.comparable_by_strategy.items()
            },
            "incomparable_excluded_count": self.incomparable_excluded_count,
            "cross_user_excluded_count": self.cross_user_excluded_count,
            "revoked_excluded_count": self.revoked_excluded_count,
            "stopped_strategies": list(self.stopped_strategies),
            "changes_formal_scheduling": False,
            "changes_mastery_thresholds": False,
            "permanent_auto_weighting": False,
            "proactive_rhythm_prompt": False,
            "post_12_dormancy": dict(self.post_12_dormancy),
        }


def _has_two_consecutive_failures(outcomes: Sequence[bool]) -> bool:
    if len(outcomes) < 2:
        return False
    return (not outcomes[-1]) and (not outcomes[-2])


def evaluate_layer2_task_type_observation(
    pairing_report: ExecutionReceiptPairingReport,
    *,
    user_id: int,
    task_type: TaskType,
    difficulty_band: str,
    hint_exposure: str,
    outcome_type: str,
    current_strategy: str | None = None,
    min_comparable_samples: int = 2,
    min_pass_rate_margin: float = 0.25,
    user_denied: bool = False,
    revoked_event_ids: Sequence[str | int] = (),
    recent_trial_outcomes_by_strategy: Mapping[str, Sequence[bool]] | None = None,
    post_12_contract: Post12LongTermContract | None = None,
    observed_stable_time_windows: Sequence[str] = (),
) -> Layer2TaskTypeObservation:
    """Observe cross-concept experience within one user & comparable stratum (C33).

    - Input attributions are ALREADY strictly paired per-concept by
      ``pair_execution_receipts`` (concept A's strategy is never credited with
      concept B's post-test).
    - Aggregates ONLY comparable samples matching ``(user_id, task_type,
      difficulty_band, hint_exposure, outcome_type)``.
    - Emits AT MOST ONE reversible single-trial suggestion when comparable
      evidence favors a candidate strategy.
    - Immediately stops weighting on counter-evidence (2 consecutive contrary
      outcomes, user denial, or evidence revocation).
    - Multi-week stable time windows (``observed_stable_time_windows``) NEVER
      trigger proactive rhythm prompts, auto-weighting, or schedule changes.
    """

    del observed_stable_time_windows  # Explicitly ignored in v1.2 (Post-1.2 dormant).
    if task_type not in VALID_TASK_TYPES:
        raise ValueError(f"Unsupported task_type: {task_type}")

    target_diff = _norm_token(difficulty_band)
    target_hint = _norm_token(hint_exposure)
    target_outcome = _norm_token(outcome_type)
    stratification = {
        "task_type": task_type,
        "difficulty_band": target_diff,
        "hint_exposure": target_hint,
        "outcome_type": target_outcome,
    }
    dormancy = describe_post_12_dormancy(post_12_contract)
    revoked_set = {_norm_id(item) for item in revoked_event_ids if item is not None}

    cross_user_excluded = 0
    incomparable_excluded = sum(
        item.user_id == user_id and item.reason == 'non_independent_posttest'
        for item in pairing_report.unattributed_posttests
    )
    revoked_excluded = 0
    comparable_records: list[StrategyAttributionRecord] = []

    for attr in pairing_report.attributions:
        if int(attr.user_id) != int(user_id):
            cross_user_excluded += 1
            continue
        if attr.subsequent_event_id in revoked_set or attr.receipt_id in revoked_set:
            revoked_excluded += 1
            continue
        if attr.task_type != task_type:
            continue
        if (
            target_diff in _UNKNOWN_VALUES
            or target_hint in _UNKNOWN_VALUES
            or target_outcome in _UNKNOWN_VALUES
            or attr.difficulty_band != target_diff
            or attr.hint_exposure != target_hint
            or attr.outcome_type != target_outcome
        ):
            incomparable_excluded += 1
            continue
        comparable_records.append(attr)

    by_strategy: dict[str, list[StrategyAttributionRecord]] = defaultdict(list)
    for attr in comparable_records:
        by_strategy[attr.strategy].append(attr)

    comparable_summary: dict[str, dict[str, Any]] = {}
    stopped_strategies: list[str] = []
    trial_map = recent_trial_outcomes_by_strategy or {}

    for strategy in sorted(by_strategy.keys()):
        rows = sorted(by_strategy[strategy], key=lambda r: (r.posttest_observed_at, r.subsequent_event_id))
        passed_count = sum(1 for r in rows if r.passed)
        total = len(rows)
        chronological_outcomes = [r.passed for r in rows]
        extra_trial_outcomes = [bool(v) for v in trial_map.get(strategy, ())]
        combined_recent = chronological_outcomes + extra_trial_outcomes
        counter_stopped = _has_two_consecutive_failures(combined_recent)
        if counter_stopped:
            stopped_strategies.append(strategy)
        comparable_summary[strategy] = {
            "samples": total,
            "passed": passed_count,
            "failed": total - passed_count,
            "pass_rate": _rate_ratio(passed_count, total),
            "pass_rate_pct": _rate_pct(passed_count, total),
            "distinct_concepts": len({r.capability_id for r in rows}),
            "stopped_by_counter_evidence": counter_stopped,
        }

    # Also honor counter-evidence passed purely via recent_trial_outcomes_by_strategy
    for strategy, outcomes in trial_map.items():
        if _has_two_consecutive_failures([bool(v) for v in outcomes]) and strategy not in stopped_strategies:
            stopped_strategies.append(strategy)

    if user_denied:
        return Layer2TaskTypeObservation(
            user_id=int(user_id),
            task_type=task_type,
            stratification=stratification,
            status="revoked_by_user",
            single_trial_suggestion=None,
            comparable_by_strategy=comparable_summary,
            incomparable_excluded_count=incomparable_excluded,
            cross_user_excluded_count=cross_user_excluded,
            revoked_excluded_count=revoked_excluded,
            stopped_strategies=tuple(sorted(stopped_strategies)),
            post_12_dormancy=dormancy,
        )

    safe_min_samples = max(2, int(min_comparable_samples))
    baseline_stats = comparable_summary.get(current_strategy) if current_strategy else None
    baseline_rate = (
        float(baseline_stats["pass_rate"])
        if baseline_stats and baseline_stats["samples"] >= 1 and baseline_stats["pass_rate"] is not None
        else None
    )

    best_candidate: tuple[float, int, str] | None = None
    had_qualified_but_stopped = False

    for strategy, stats in comparable_summary.items():
        if strategy == current_strategy:
            continue
        if int(stats["samples"]) < safe_min_samples or stats["distinct_concepts"] < 2:
            continue
        pass_rate = stats["pass_rate"]
        if pass_rate is None:
            continue
        if stats["stopped_by_counter_evidence"]:
            had_qualified_but_stopped = True
            continue
        if pass_rate < 0.5:
            continue
        if baseline_rate is not None and pass_rate < baseline_rate + min_pass_rate_margin:
            continue
        rank = (float(pass_rate), int(stats["samples"]), strategy)
        if best_candidate is None or rank > best_candidate:
            best_candidate = rank

    if best_candidate is None:
        if had_qualified_but_stopped or (
            stopped_strategies and not any(
                s != current_strategy and not comparable_summary[s]["stopped_by_counter_evidence"]
                for s in comparable_summary
            )
        ):
            status: Literal[
                "single_trial_suggested",
                "insufficient_comparable_samples",
                "stopped_by_counter_evidence",
                "revoked_by_user",
                "no_better_alternative",
            ] = "stopped_by_counter_evidence"
        elif any(int(s["samples"]) >= safe_min_samples for s in comparable_summary.values()):
            status = "no_better_alternative"
        else:
            status = "insufficient_comparable_samples"
        return Layer2TaskTypeObservation(
            user_id=int(user_id),
            task_type=task_type,
            stratification=stratification,
            status=status,
            single_trial_suggestion=None,
            comparable_by_strategy=comparable_summary,
            incomparable_excluded_count=incomparable_excluded,
            cross_user_excluded_count=cross_user_excluded,
            revoked_excluded_count=revoked_excluded,
            stopped_strategies=tuple(sorted(stopped_strategies)),
            post_12_dormancy=dormancy,
        )

    _, _, winning_strategy = best_candidate
    winner_rows = by_strategy[winning_strategy]
    winner_stats = comparable_summary[winning_strategy]
    concepts_count = int(winner_stats["distinct_concepts"])
    pass_pct = float(winner_stats["pass_rate_pct"])
    base_pct = (
        float(baseline_stats["pass_rate_pct"])
        if baseline_stats and baseline_stats["pass_rate_pct"] is not None
        else None
    )
    reason = (
        f"在同难度同帮助条件的 {winner_stats['samples']} 次可比「{task_type}」核验"
        f"（覆盖 {concepts_count} 个概念）中，该做法后测通过率为 {pass_pct}%"
        + (f"（当前做法为 {base_pct}%）" if base_pct is not None else "")
        + "；本次仅做一次可撤销尝试，若不适用或出现反证即停。"
    )
    suggestion = ReversibleTrialSuggestion(
        suggested_strategy=winning_strategy,
        baseline_strategy=current_strategy,
        task_type=task_type,
        difficulty_band=target_diff,
        hint_exposure=target_hint,
        outcome_type=target_outcome,
        comparable_sample_count=int(winner_stats["samples"]),
        comparable_concepts_count=concepts_count,
        suggested_pass_rate_pct=pass_pct,
        baseline_pass_rate_pct=base_pct,
        factual_reason=reason,
        evidence_event_ids=tuple(r.subsequent_event_id for r in winner_rows),
    )
    return Layer2TaskTypeObservation(
        user_id=int(user_id),
        task_type=task_type,
        stratification=stratification,
        status="single_trial_suggested",
        single_trial_suggestion=suggestion,
        comparable_by_strategy=comparable_summary,
        incomparable_excluded_count=incomparable_excluded,
        cross_user_excluded_count=cross_user_excluded,
        revoked_excluded_count=revoked_excluded,
        stopped_strategies=tuple(sorted(stopped_strategies)),
        post_12_dormancy=dormancy,
    )


# ---------------------------------------------------------------------------
# Fact-Grounded Before/After Cognitive Contrast Mirror
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ComparableLearnerOutput:
    """One factual snapshot of a learner's own output on a capability."""

    capability_id: str | int
    covered_points: tuple[str, ...] = ()
    unresolved_gaps: tuple[str, ...] = ()
    output_ref: str = ""
    user_id: int | None = None
    scope_key: str | None = None
    observed_at: datetime | None = None
    hint_exposure: str = "unknown"
    assisted: bool | None = None
    is_independent: bool | None = None
    is_learner_output: bool = True

    @classmethod
    def from_input(
        cls, raw: ComparableLearnerOutput | Mapping[str, Any] | None
    ) -> ComparableLearnerOutput | None:
        if raw is None:
            return None
        if isinstance(raw, cls):
            return raw
        if not isinstance(raw, Mapping):
            return None
        points_raw = raw.get("covered_points")
        if points_raw is None and raw.get("points") is not None:
            points_raw = raw.get("points")
        if isinstance(points_raw, str):
            points = tuple(p.strip() for p in (points_raw,) if p.strip())
        elif isinstance(points_raw, Sequence):
            points = tuple(str(p).strip() for p in points_raw if str(p).strip())
        else:
            points = ()
        gaps_raw = raw.get("unresolved_gaps") or raw.get("gaps") or ()
        if isinstance(gaps_raw, str):
            gaps = tuple(g.strip() for g in (gaps_raw,) if g.strip())
        elif isinstance(gaps_raw, Sequence):
            gaps = tuple(str(g).strip() for g in gaps_raw if str(g).strip())
        else:
            gaps = ()
        return cls(
            capability_id=raw.get("capability_id", ""),
            covered_points=points,
            unresolved_gaps=gaps,
            output_ref=str(raw.get("output_ref") or raw.get("event_id") or raw.get("id") or ""),
            user_id=int(raw["user_id"]) if raw.get("user_id") is not None else None,
            scope_key=str(raw["scope_key"]).strip() if raw.get("scope_key") is not None else None,
            observed_at=_parse_dt(raw.get("observed_at")),
            hint_exposure=_norm_token(raw.get("hint_exposure"), default="unknown"),
            assisted=bool(raw["assisted"]) if raw.get("assisted") is not None else None,
            is_independent=(
                bool(raw["is_independent"]) if raw.get("is_independent") is not None else None
            ),
            is_learner_output=bool(raw.get("is_learner_output", True)),
        )


def _is_verified_independent_output(output: ComparableLearnerOutput) -> bool:
    if output.assisted is True:
        return False
    if output.is_independent is False:
        return False
    hint = _norm_token(output.hint_exposure, default="unknown")
    if hint == "none":
        return True
    if hint in {"assisted", "guided", "full", "minimal", "hinted"}:
        return False
    # Unknown hint exposure: only allow if explicitly marked independent & not assisted
    return output.is_independent is True and output.assisted is not True


def build_before_after_contrast(
    earlier_output: ComparableLearnerOutput | Mapping[str, Any] | None,
    later_output: ComparableLearnerOutput | Mapping[str, Any] | None,
    *,
    current_task_relevant: bool = True,
) -> dict[str, Any] | None:
    """Emit ONE factual contrast sentence ONLY when comparable, meaningful, independent, and relevant.

    Returns ``None`` if:
    - ``current_task_relevant`` is False (never weekly blasts),
    - either output is missing or not a genuine learner output,
    - users, scopes, or capabilities do not match,
    - timestamps are out of order,
    - ``later_output`` is assisted or has unverified independence (never
      disguise assisted answers as independent mastery!), or
    - there is no concrete newly covered point or resolved gap.
    """

    if not current_task_relevant:
        return None
    earlier = ComparableLearnerOutput.from_input(earlier_output)
    later = ComparableLearnerOutput.from_input(later_output)
    if earlier is None or later is None:
        return None
    if not earlier.is_learner_output or not later.is_learner_output:
        return None

    earlier_cap = _norm_id(earlier.capability_id)
    later_cap = _norm_id(later.capability_id)
    if not earlier_cap or earlier_cap != later_cap:
        return None
    if earlier.user_id is not None and later.user_id is not None and earlier.user_id != later.user_id:
        return None
    if earlier.scope_key and later.scope_key and earlier.scope_key != later.scope_key:
        return None
    if earlier.observed_at is not None and later.observed_at is not None:
        if to_utc(later.observed_at) <= to_utc(earlier.observed_at):
            return None

    # Never disguise an assisted or unverified-independence answer as independent mastery.
    if not _is_verified_independent_output(later):
        return None

    if not earlier.covered_points and not earlier.unresolved_gaps:
        return None
    if not later.covered_points:
        return None

    earlier_point_set = {p.lower(): p for p in earlier.covered_points}
    added_points: list[str] = []
    seen_added: set[str] = set()
    for point in later.covered_points:
        norm = point.lower()
        if norm not in earlier_point_set and norm not in seen_added:
            seen_added.add(norm)
            added_points.append(point)

    later_gap_set = {g.lower() for g in later.unresolved_gaps}
    covered_now = {p.lower() for p in later.covered_points}
    resolved_gaps = [g for g in earlier.unresolved_gaps
                     if g.lower() not in later_gap_set and g.lower() in covered_now]

    if not added_points and not resolved_gaps:
        return None

    earlier_summary = "、".join(earlier.covered_points[:2]) if earlier.covered_points else "基础步骤"
    if added_points:
        added_summary = "、".join(added_points[:2])
        sentence = f"上次你主要提到{earlier_summary}，后来独立作答时你还考虑了{added_summary}。"
    else:
        resolved_summary = "、".join(resolved_gaps[:2])
        sentence = f"上次在{resolved_summary}上还有偏差，后来独立作答时已经修正了这一点。"

    return {
        "sentence": sentence,
        "capability_id": earlier_cap,
        "earlier_ref": earlier.output_ref,
        "later_ref": later.output_ref,
        "earlier_points": list(earlier.covered_points),
        "added_points": added_points,
        "resolved_gaps": resolved_gaps,
        "later_is_independent": True,
        "assisted_disguised": False,
        "current_task_relevant": True,
        "delivery_trigger": "in_task_contextual",
        "weekly_blast": False,
    }


# ---------------------------------------------------------------------------
# C35: Self-Directed Verification Progression
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class AutonomyActionEvent:
    """One learner action relevant to self-directed verification progression."""

    event_id: str
    user_id: int
    capability_id: str | int
    action_kind: AutonomyActionKind
    occurred_at: datetime
    actor_authored: bool = False
    copied_ai_proposal: bool = False
    verified_outcome_recorded: bool = False
    revised_judgment: bool = False
    revoked: bool = False

    def normalized_occurred_at(self) -> datetime:
        return to_utc(self.occurred_at)


@dataclass(frozen=True)
class AutonomyProgressionReport:
    """Genuine self-directed verification progression state (C35)."""

    stage: AutonomyStage
    coach_scaffolding_level: Literal["full_demo", "guided_selection", "minimal_review"]
    coach_help_faded: bool
    skip_redundant_check_prompt: bool
    reflection_declined: bool
    continue_learning_smoothly: bool
    force_reflection_prompt: bool
    genuine_autonomy_count: int
    ignored_non_autonomy_count: int
    genuine_action_ids: tuple[str, ...]
    ignored_action_ids: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "stage": self.stage,
            "coach_scaffolding_level": self.coach_scaffolding_level,
            "coach_help_faded": self.coach_help_faded,
            "skip_redundant_check_prompt": self.skip_redundant_check_prompt,
            "reflection_declined": self.reflection_declined,
            "continue_learning_smoothly": self.continue_learning_smoothly,
            "force_reflection_prompt": False,
            "genuine_autonomy_count": self.genuine_autonomy_count,
            "ignored_non_autonomy_count": self.ignored_non_autonomy_count,
            "genuine_action_ids": list(self.genuine_action_ids),
            "ignored_action_ids": list(self.ignored_action_ids),
        }


def evaluate_autonomy_progression(
    actions: Sequence[AutonomyActionEvent],
    *,
    user_id: int | None = None,
    capability_id: str | int | None = None,
) -> AutonomyProgressionReport:
    """Track genuine learner autonomy progression (C35).

    Progression: ``not_started`` -> ``followed_demo`` -> ``picked_counterexample``
    -> ``designed_own_check_and_revised``.

    Mere clicking (``clicked_only``) or parroting AI's proposal
    (``parroted_ai_proposal`` / ``copied_ai_proposal=True``) NEVER counts as
    autonomy. When the learner declines reflection, learning continues smoothly
    without forcing reflection prompts.
    """

    target_cap = _norm_id(capability_id) if capability_id is not None else None
    deduped: dict[tuple[int, str], AutonomyActionEvent] = {}
    for action in actions:
        if user_id is not None and int(action.user_id) != int(user_id):
            continue
        if target_cap is not None and _norm_id(action.capability_id) != target_cap:
            continue
        key = (int(action.user_id), _norm_id(action.event_id))
        existing = deduped.get(key)
        if existing is not None:
            if action.revoked and not existing.revoked:
                deduped[key] = action
            continue
        deduped[key] = action

    ordered = sorted(
        (a for a in deduped.values() if not a.revoked),
        key=lambda a: (a.normalized_occurred_at(), _norm_id(a.event_id)),
    )

    has_followed_demo = False
    has_picked_counterexample = False
    has_designed_own_check = False
    has_revised_after_check = False
    reflection_declined = False

    genuine_ids: list[str] = []
    ignored_ids: list[str] = []

    for action in ordered:
        eid = _norm_id(action.event_id)
        if action.action_kind == "declined_reflection":
            reflection_declined = True
            continue
        if action.action_kind in ("clicked_only", "parroted_ai_proposal") or action.copied_ai_proposal:
            ignored_ids.append(eid)
            continue

        if action.action_kind == "followed_demo":
            has_followed_demo = True
            genuine_ids.append(eid)
        elif action.action_kind == "picked_counterexample":
            if action.actor_authored:
                has_picked_counterexample = True
                genuine_ids.append(eid)
            else:
                ignored_ids.append(eid)
        elif action.action_kind == "designed_own_check":
            if action.actor_authored and action.verified_outcome_recorded:
                has_designed_own_check = True
                if action.revised_judgment:
                    has_revised_after_check = True
                genuine_ids.append(eid)
            else:
                ignored_ids.append(eid)
        elif action.action_kind == "revised_after_check":
            if action.actor_authored and action.revised_judgment:
                has_revised_after_check = True
                genuine_ids.append(eid)
            else:
                ignored_ids.append(eid)

    if has_designed_own_check and has_revised_after_check:
        stage: AutonomyStage = "designed_own_check_and_revised"
        scaffolding: Literal["full_demo", "guided_selection", "minimal_review"] = "minimal_review"
    elif has_picked_counterexample:
        stage = "picked_counterexample"
        scaffolding = "guided_selection"
    elif has_followed_demo:
        stage = "followed_demo"
        scaffolding = "full_demo"
    else:
        stage = "not_started"
        scaffolding = "full_demo"

    help_faded = stage in ("picked_counterexample", "designed_own_check_and_revised")
    return AutonomyProgressionReport(
        stage=stage,
        coach_scaffolding_level=scaffolding,
        coach_help_faded=help_faded,
        skip_redundant_check_prompt=(stage == "designed_own_check_and_revised"),
        reflection_declined=reflection_declined,
        continue_learning_smoothly=True,
        force_reflection_prompt=False,
        genuine_autonomy_count=len(genuine_ids),
        ignored_non_autonomy_count=len(ignored_ids),
        genuine_action_ids=tuple(genuine_ids),
        ignored_action_ids=tuple(ignored_ids),
    )


# ---------------------------------------------------------------------------
# C34: Calibration Gap Detection
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CalibrationEvidencePair:
    """One verifiable learner prediction paired with a subsequent outcome."""

    pair_id: str
    user_id: int
    scope_key: str
    capability_id: str | int
    prediction_event_id: str | int
    prediction_source: PredictionSource
    predicted_understood: bool
    subsequent_outcome_event_id: str | int | None
    subsequent_independent_passed: bool | None
    subsequent_hint_exposure: str
    predicted_at: datetime
    outcome_at: datetime | None
    revoked: bool = False


@dataclass(frozen=True)
class CalibrationGapResult:
    """Result of calibration gap detection with immediate override support (C34)."""

    status: Literal[
        "suggestion_ready",
        "insufficient_evidence",
        "overridden_by_user",
        "opted_out_by_user",
    ]
    genuine_gap_count: int
    ignored_proxy_count: int
    ignored_unverified_count: int
    suggestion_count: int
    suggestion: dict[str, Any] | None
    evidence_refs: tuple[dict[str, str], ...]
    layer1_override: Layer1ImmediateDecision | None
    reversible: bool = True
    writes_permanent_personality_label: bool = False
    suppress_cross_channel_resend: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "genuine_gap_count": self.genuine_gap_count,
            "ignored_proxy_count": self.ignored_proxy_count,
            "ignored_unverified_count": self.ignored_unverified_count,
            "suggestion_count": self.suggestion_count,
            "suggestion": dict(self.suggestion) if self.suggestion is not None else None,
            "evidence_refs": [dict(ref) for ref in self.evidence_refs],
            "layer1_override": (
                self.layer1_override.to_dict() if self.layer1_override is not None else None
            ),
            "reversible": self.reversible,
            "writes_permanent_personality_label": False,
            "suppress_cross_channel_resend": self.suppress_cross_channel_resend,
        }


def detect_calibration_gap(
    pairs: Sequence[CalibrationEvidencePair],
    *,
    user_id: int | None = None,
    scope_key: str | None = None,
    min_gaps: int = 2,
    user_override_text: str | None = None,
    explicit_opt_out: bool = False,
    explicit_worked_example_first: bool = False,
) -> CalibrationGapResult:
    """Detect >= 2 genuine 'self-reported understood -> subsequent independent failure' gaps.

    Rules (C34):
    - Strictly uses verifiable prediction + subsequent independent outcome;
      NEVER uses chat length, reading duration, or tone proxies.
    - Surfaces AT MOST 1 gentle actionable suggestion with concrete evidence.
    - Immediately reversible / stopped on user correction or opt-out, without
      writing permanent personality labels or re-sending on another channel.
    """

    deduped: dict[tuple[int, str], CalibrationEvidencePair] = {}
    for pair in pairs:
        if user_id is not None and int(pair.user_id) != int(user_id):
            continue
        if scope_key is not None and str(pair.scope_key or "").strip() != scope_key:
            continue
        key = (int(pair.user_id), _norm_id(pair.pair_id))
        existing = deduped.get(key)
        if existing is not None:
            if pair.revoked and not existing.revoked:
                deduped[key] = pair
            continue
        deduped[key] = pair

    genuine_gaps: list[CalibrationEvidencePair] = []
    seen_predictions, seen_outcomes = set(), set()
    ignored_proxy = 0
    ignored_unverified = 0

    for pair in sorted(
        deduped.values(),
        key=lambda p: (to_utc(p.predicted_at), _norm_id(p.pair_id)),
    ):
        if pair.revoked:
            continue
        if pair.prediction_source not in _VERIFIABLE_PREDICTION_SOURCES:
            ignored_proxy += 1
            continue
        if (
            pair.subsequent_outcome_event_id is None
            or pair.subsequent_independent_passed is None
            or pair.outcome_at is None
            or _norm_token(pair.subsequent_hint_exposure) != "none"
            or to_utc(pair.outcome_at) <= to_utc(pair.predicted_at)
        ):
            ignored_unverified += 1
            continue
        prediction = (pair.user_id, _norm_id(pair.prediction_event_id))
        outcome = (pair.user_id, _norm_id(pair.subsequent_outcome_event_id))
        if not prediction[1] or not outcome[1] or prediction in seen_predictions or outcome in seen_outcomes:
            ignored_unverified += 1
            continue
        seen_predictions.add(prediction)
        seen_outcomes.add(outcome)
        if pair.predicted_understood and (pair.subsequent_independent_passed is False):
            genuine_gaps.append(pair)

    evidence_refs = tuple(
        {
            "pair_id": _norm_id(g.pair_id),
            "capability_id": _norm_id(g.capability_id),
            "prediction_event_id": _norm_id(g.prediction_event_id),
            "subsequent_outcome_event_id": _norm_id(g.subsequent_outcome_event_id),
        }
        for g in genuine_gaps
    )

    override = evaluate_layer1_immediate_adjustment(
        current_strategy="try_first_then_example",
        user_override_text=user_override_text,
        explicit_opt_out=explicit_opt_out,
        explicit_worked_example_first=explicit_worked_example_first,
        evidence_refs=[ref["subsequent_outcome_event_id"] for ref in evidence_refs],
    )

    if override.action == "opt_out_stopped":
        return CalibrationGapResult(
            status="opted_out_by_user",
            genuine_gap_count=len(genuine_gaps),
            ignored_proxy_count=ignored_proxy,
            ignored_unverified_count=ignored_unverified,
            suggestion_count=0,
            suggestion=None,
            evidence_refs=evidence_refs,
            layer1_override=override,
            reversible=True,
            writes_permanent_personality_label=False,
            suppress_cross_channel_resend=True,
        )

    if override.action in ("worked_example_first", "trial_revoked"):
        return CalibrationGapResult(
            status="overridden_by_user",
            genuine_gap_count=len(genuine_gaps),
            ignored_proxy_count=ignored_proxy,
            ignored_unverified_count=ignored_unverified,
            suggestion_count=0,
            suggestion=None,
            evidence_refs=evidence_refs,
            layer1_override=override,
            reversible=True,
            writes_permanent_personality_label=False,
            suppress_cross_channel_resend=True,
        )

    threshold = max(2, int(min_gaps))
    if len(genuine_gaps) < threshold:
        return CalibrationGapResult(
            status="insufficient_evidence",
            genuine_gap_count=len(genuine_gaps),
            ignored_proxy_count=ignored_proxy,
            ignored_unverified_count=ignored_unverified,
            suggestion_count=0,
            suggestion=None,
            evidence_refs=evidence_refs,
            layer1_override=None,
            reversible=True,
            writes_permanent_personality_label=False,
            suppress_cross_channel_resend=False,
        )

    suggestion = {
        "suggested_strategy": "try_first_then_example",
        "message": (
            f"前 {len(genuine_gaps)} 次自报听懂后，后续无提示独立验证未通过；"
            "这次可以先自己试一步再对照例子，如果你更想先看示范可随时切回。"
        ),
        "concrete_gap_count": len(genuine_gaps),
        "evidence_refs": [dict(ref) for ref in evidence_refs],
        "reversible": True,
        "quick_overrides": ["先给示范", "别再这样提醒"],
        "writes_permanent_personality_label": False,
    }
    return CalibrationGapResult(
        status="suggestion_ready",
        genuine_gap_count=len(genuine_gaps),
        ignored_proxy_count=ignored_proxy,
        ignored_unverified_count=ignored_unverified,
        suggestion_count=1,
        suggestion=suggestion,
        evidence_refs=evidence_refs,
        layer1_override=None,
        reversible=True,
        writes_permanent_personality_label=False,
        suppress_cross_channel_resend=False,
    )


__all__ = [
    "ALL_EXECUTION_STAGES",
    "AutonomyActionEvent",
    "AutonomyActionKind",
    "AutonomyProgressionReport",
    "AutonomyStage",
    "CalibrationEvidencePair",
    "CalibrationGapResult",
    "ComparableLearnerOutput",
    "ExecutionReceiptPairingReport",
    "ExecutionStage",
    "FEEDBACK_LOOP_CONTRACT_VERSION",
    "Layer1ImmediateDecision",
    "Layer2TaskTypeObservation",
    "Post12LongTermContract",
    "PredictionSource",
    "ReversibleTrialSuggestion",
    "StrategyAttributionRecord",
    "TaskType",
    "TeachingExecutionReceipt",
    "UnattributedPosttest",
    "VALID_TASK_TYPES",
    "VerifiablePosttestOpportunity",
    "build_before_after_contrast",
    "describe_post_12_dormancy",
    "detect_calibration_gap",
    "evaluate_autonomy_progression",
    "evaluate_layer1_immediate_adjustment",
    "evaluate_layer2_task_type_observation",
    "pair_execution_receipts",
]
