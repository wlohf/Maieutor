"""Pure, deterministic DecisionKernel and immutable world-snapshot types (v1.2).

Strict purity guarantees:
- Zero database calls or ORM imports.
- Zero LLM or network calls.
- Zero implicit clock reads (no ``datetime.now()`` / ``date.today()``).
- Deterministic ``action_id`` and ``decision_version`` independent of channel or wording.

All multi-surface consumers (Today, Coach, Handoff, Plans, MCP) project from the
same ``LearningDecision`` produced by ``decide_learning_action``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
import hashlib
import json
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.services.learning_intent import TurnIntent

DEFAULT_POLICY_VERSION = "decision-v1.2"

ScopeKind = Literal["account", "goal", "task", "conversation"]
ChannelKind = Literal["today", "coach", "handoff", "mcp", "plans"]
HelpLevel = Literal["none", "minimal", "guided", "full"]
VerificationMode = Literal["none", "practice_only", "pending_verification", "verifiable"]
EvidenceTier = Literal["none", "L0", "L1", "L2"]

P1_KINDS = frozenset({
    "review_failed_retest",
    "complete_remediation",
    "take_retest",
    "select_retest_question",
})
REVIEW_OR_RETEST_KINDS = frozenset({
    "review_due",
    "take_retest",
    "review_failed_retest",
    "select_retest_question",
})
MICRO_KINDS = frozenset({
    "micro_recall",
    "micro_example",
    "micro_card",
})
RESUMABLE_POSITION_KINDS = frozenset({
    "continue_chapter",
    "resume_position",
})


def _canonical_json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)


def _short_hash(prefix: str, payload: Any) -> str:
    digest = hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()[:20]
    return f"{prefix}{digest}"


def compute_local_day_expiry(local_date: str, tz_name: str = "UTC") -> str:
    """Compute RFC 3339 UTC expiry timestamp for the end of ``local_date`` in ``tz_name``."""
    day = date.fromisoformat(local_date)
    try:
        zone = ZoneInfo(tz_name or "UTC")
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        zone = ZoneInfo("UTC")
    next_midnight = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone)
    return next_midnight.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


@dataclass(frozen=True)
class ScopeRef:
    """Validated ownership and visibility boundary for a learning decision.

    ``material_ids=()`` means an explicitly scoped empty material collection
    (e.g., a goal whose folder matched zero materials). ``material_ids=None``
    means unscoped account-wide visibility.
    """

    user_id: int
    scope_kind: ScopeKind = "account"
    goal_id: int | None = None
    task_id: int | None = None
    conversation_id: int | None = None
    material_ids: tuple[int, ...] | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "user_id": self.user_id,
            "scope_kind": self.scope_kind,
            "goal_id": self.goal_id,
            "task_id": self.task_id,
            "conversation_id": self.conversation_id,
            "material_ids": list(self.material_ids) if self.material_ids is not None else None,
        }


@dataclass(frozen=True)
class ActionCandidate:
    """Immutable candidate action assembled by snapshot loaders."""

    action_id: str
    kind: str
    priority_tier: str = "P3"
    title: str = ""
    reason: str = ""
    label: str = ""
    route: str = ""
    min_minutes: int = 1
    estimated_minutes: int = 10
    goal_id: int | None = None
    task_id: int | None = None
    retest_id: int | None = None
    chapter_id: int | None = None
    conversation_id: int | None = None
    concept_id: int | None = None
    concept_name: str | None = None
    material_id: int | None = None
    is_formal_retest: bool = False
    is_blocking: bool = False
    is_due_review: bool = False
    is_micro_safe: bool = False
    spoiler_risk: bool = False
    question_ready: bool = True
    due_at: str | None = None
    source_version: str | None = None
    evidence_label: str = ""
    handoff_summary: dict[str, Any] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DirectiveConstraint:
    """User instruction / override with explicit local-date lifecycle."""

    directive_id: str
    kind: str  # "prefer_next" | "start_at" | "avoid" | "pause_review" | "long_term_preference"
    target_kind: str | None = None  # "goal" | "task" | "chapter" | "concept" | "review" | "material" | "conversation"
    target_id: int | str | None = None
    target_label: str | None = None
    raw_text: str = ""
    effective_date: str | None = None  # YYYY-MM-DD (inclusive)
    expires_date: str | None = None  # YYYY-MM-DD (inclusive)
    version: int = 1
    active: bool = True


@dataclass(frozen=True)
class ProtectionState:
    """Active cognitive protection window (Pomodoro, active draft, or sustained focus)."""

    is_protected: bool = False
    reason: str | None = None
    active_topic: str | None = None
    active_conversation_id: int | None = None
    active_concept_id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "is_protected": self.is_protected,
            "reason": self.reason,
            "active_topic": self.active_topic,
            "active_conversation_id": self.active_conversation_id,
            "active_concept_id": self.active_concept_id,
        }


@dataclass(frozen=True)
class EvidenceSummary:
    """Scoped L2 verified + L1/L1.5 textbook evidence summary for teaching moves.

    L1 fields may adapt pedagogy immediately, but NEVER certify verified passes
    or unlock verifiable formal conclusions.
    """

    verified_failures: int = 0
    verified_passes: int = 0
    verified_failure_streak: int = 0
    latest_verified_source: str | None = None
    l1_recent_contradictions: int = 0
    l1_recent_covered: int = 0
    l1_missing_facets: tuple[str, ...] = ()
    has_current_unit_output: bool = False
    concept_id: int | None = None
    concept_name: str | None = None
    basis_event_id: int | str | None = None
    l1_recent_partial: int = 0
    latest_verified_status: str | None = None
    latest_verified_is_newer_than_l1: bool = False
    prereq_verified_passed: bool = False
    # Already reconciled by the scoped L1/L2 adapter (including delayed corrections).
    scoped_move: str | None = None
    scoped_tier: EvidenceTier = "none"
    scoped_questions: int = 1


@dataclass(frozen=True)
class LearningWorldSnapshot:
    """Immutable point-in-time facts consumed by ``decide_learning_action``."""

    scope: ScopeRef
    local_date: str
    now_iso: str
    timezone: str = "UTC"
    policy_version: str = DEFAULT_POLICY_VERSION
    budget_minutes: int | None = None
    candidates: tuple[ActionCandidate, ...] = ()
    micro_candidates: tuple[ActionCandidate, ...] = ()
    directives: tuple[DirectiveConstraint, ...] = ()
    protection: ProtectionState = field(default_factory=ProtectionState)
    evidence_by_concept: tuple[EvidenceSummary, ...] = ()
    default_evidence: EvidenceSummary | None = None
    explicit_conversation_id: int | None = None
    active_goal_has_blocking: bool = False
    opt_out_micro: bool = False
    expires_at: str | None = None
    review_reserve_minutes: int = 0
    snapshot_version: str | None = None


@dataclass(frozen=True)
class TurnInput:
    """Current turn request entering the pure DecisionKernel."""

    intent: TurnIntent
    channel: ChannelKind = "coach"
    explicit_conversation_id: int | None = None
    requested_topic: str | None = None
    policy_version: str = DEFAULT_POLICY_VERSION


@dataclass(frozen=True)
class DecisionConstraints:
    available_minutes: int | None
    effective_budget_minutes: int | None
    allow_questions: int
    no_quiz: bool
    tired: bool
    wants_deep_dive: bool
    skip_review_today: bool
    excluded_action_ids: tuple[str, ...] = ()
    active_directive_ids: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "available_minutes": self.available_minutes,
            "effective_budget_minutes": self.effective_budget_minutes,
            "allow_questions": self.allow_questions,
            "no_quiz": self.no_quiz,
            "tired": self.tired,
            "wants_deep_dive": self.wants_deep_dive,
            "skip_review_today": self.skip_review_today,
            "excluded_action_ids": list(self.excluded_action_ids),
            "active_directive_ids": list(self.active_directive_ids),
        }


@dataclass(frozen=True)
class PrimaryAction:
    action_id: str
    kind: str
    priority_tier: str
    title: str
    reason: str
    label: str
    route: str
    estimated_minutes: int
    goal_id: int | None = None
    task_id: int | None = None
    retest_id: int | None = None
    chapter_id: int | None = None
    conversation_id: int | None = None
    concept_id: int | None = None
    concept_name: str | None = None
    material_id: int | None = None
    source_version: str | None = None
    evidence_label: str = ""
    handoff_summary: dict[str, Any] | None = None
    is_micro: bool = False
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "kind": self.kind,
            "priority_tier": self.priority_tier,
            "title": self.title,
            "reason": self.reason,
            "label": self.label,
            "route": self.route,
            "estimated_minutes": self.estimated_minutes,
            "goal_id": self.goal_id,
            "task_id": self.task_id,
            "retest_id": self.retest_id,
            "chapter_id": self.chapter_id,
            "conversation_id": self.conversation_id,
            "concept_id": self.concept_id,
            "concept_name": self.concept_name,
            "material_id": self.material_id,
            "source_version": self.source_version,
            "evidence_label": self.evidence_label,
            "handoff_summary": dict(self.handoff_summary) if self.handoff_summary is not None else None,
            "is_micro": self.is_micro,
            "metadata": dict(self.metadata),
        }


@dataclass(frozen=True)
class LessonSpec:
    move: str
    concept_id: int | None = None
    concept_name: str | None = None
    help_level: HelpLevel = "guided"
    estimated_minutes: int = 0
    questions: int = 0
    stop_condition: str = ""
    protected: bool = False
    basis_event_id: int | str | None = None
    evidence_tier: EvidenceTier = "none"
    missing_facets: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "move": self.move,
            "concept_id": self.concept_id,
            "concept_name": self.concept_name,
            "help_level": self.help_level,
            "estimated_minutes": self.estimated_minutes,
            "questions": self.questions,
            "stop_condition": self.stop_condition,
            "protected": self.protected,
            "basis_event_id": self.basis_event_id,
            "evidence_tier": self.evidence_tier,
            "missing_facets": list(self.missing_facets),
        }


@dataclass(frozen=True)
class VerificationBoundary:
    mode: VerificationMode = "none"
    rubric_version: str | None = None
    reserved_question_ids: tuple[str, ...] = ()
    allow_followup_check: bool = False
    hide_answer_key: bool = True
    no_spoiler: bool = True
    evidence_refs: tuple[str, ...] = ()
    grants_verified_pass: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "rubric_version": self.rubric_version,
            "reserved_question_ids": list(self.reserved_question_ids),
            "allow_followup_check": self.allow_followup_check,
            "hide_answer_key": self.hide_answer_key,
            "no_spoiler": self.no_spoiler,
            "evidence_refs": list(self.evidence_refs),
            "grants_verified_pass": self.grants_verified_pass,
        }


@dataclass(frozen=True)
class ExcludedCandidate:
    action_id: str
    kind: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "kind": self.kind,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class ExecutionReceiptMeta:
    decision_version: str
    action_id: str
    policy_version: str
    move: str
    basis_event_id: int | str | None
    concept_id: int | None
    verification_mode: VerificationMode
    decided_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision_version": self.decision_version,
            "action_id": self.action_id,
            "policy_version": self.policy_version,
            "move": self.move,
            "basis_event_id": self.basis_event_id,
            "concept_id": self.concept_id,
            "verification_mode": self.verification_mode,
            "decided_at": self.decided_at,
        }


@dataclass(frozen=True)
class LearningDecision:
    scope: ScopeRef
    intent: TurnIntent
    constraints: DecisionConstraints
    primary: PrimaryAction
    action_id: str
    lesson: LessonSpec
    verification: VerificationBoundary
    reason: str
    reason_code: str
    excluded_reasons: tuple[ExcludedCandidate, ...]
    decision_version: str
    expires_at: str
    deferred: bool
    allow_interruption: bool
    execution_receipt_meta: ExecutionReceiptMeta

    def to_dict(self) -> dict[str, Any]:
        return {
            "scope": self.scope.to_dict(),
            "intent": self.intent.to_dict(),
            "constraints": self.constraints.to_dict(),
            "primary": self.primary.to_dict(),
            "action_id": self.action_id,
            "lesson": self.lesson.to_dict(),
            "verification": self.verification.to_dict(),
            "reason": self.reason,
            "reason_code": self.reason_code,
            "excluded_reasons": [item.to_dict() for item in self.excluded_reasons],
            "decision_version": self.decision_version,
            "expires_at": self.expires_at,
            "deferred": self.deferred,
            "allow_interruption": self.allow_interruption,
            "execution_receipt_meta": self.execution_receipt_meta.to_dict(),
        }


def compute_action_id(
    *,
    kind: str,
    goal_id: int | None = None,
    task_id: int | None = None,
    retest_id: int | None = None,
    chapter_id: int | None = None,
    conversation_id: int | None = None,
    concept_id: int | None = None,
    material_id: int | None = None,
    route: str = "",
    source_version: str | None = None,
    is_micro: bool = False,
    discriminator: str | None = None,
) -> str:
    """Compute a stable, channel- and copy-independent action identity (C06/C03)."""
    prefix = "micro-" if is_micro else "action-"
    payload = [
        "micro" if is_micro else "primary",
        kind,
        goal_id,
        task_id,
        retest_id,
        chapter_id,
        conversation_id,
        concept_id,
        material_id,
        route,
        source_version,
        discriminator,
    ]
    return _short_hash(prefix, payload)


def _candidate_canonical_id(candidate: ActionCandidate, *, is_micro: bool = False) -> str:
    handoff_ver = (candidate.handoff_summary or {}).get("version") if candidate.handoff_summary else None
    source_ver = candidate.source_version or (str(handoff_ver) if handoff_ver is not None else None)
    discriminator = candidate.action_id if (is_micro and candidate.action_id) else None
    return compute_action_id(
        kind=candidate.kind,
        goal_id=candidate.goal_id,
        task_id=candidate.task_id,
        retest_id=None if is_micro else candidate.retest_id,
        chapter_id=candidate.chapter_id,
        conversation_id=candidate.conversation_id,
        concept_id=candidate.concept_id,
        material_id=candidate.material_id,
        route=candidate.route,
        source_version=source_ver,
        is_micro=is_micro,
        discriminator=discriminator,
    )


def compute_decision_version(
    *,
    policy_version: str,
    scope: ScopeRef,
    local_date: str,
    tz_name: str,
    intent: TurnIntent,
    constraints: DecisionConstraints,
    action_id: str,
    lesson: LessonSpec,
    verification: VerificationBoundary,
    reason_code: str,
    deferred: bool,
    allow_interruption: bool,
    snapshot_version: str | None = None,
) -> str:
    """Compute deterministic decision version from facts, scope, constraints & policy (C06)."""
    payload = {
        "policy_version": policy_version,
        "scope": scope.to_dict(),
        "local_date": local_date,
        "timezone": tz_name,
        "intent": intent.semantic_key(),
        "constraints": constraints.to_dict(),
        "action_id": action_id,
        "lesson": {
            "move": lesson.move,
            "concept_id": lesson.concept_id,
            "help_level": lesson.help_level,
            "estimated_minutes": lesson.estimated_minutes,
            "questions": lesson.questions,
            "protected": lesson.protected,
            "basis_event_id": lesson.basis_event_id,
            "evidence_tier": lesson.evidence_tier,
            "missing_facets": list(lesson.missing_facets),
        },
        "verification": {
            "mode": verification.mode,
            "rubric_version": verification.rubric_version,
            "reserved_question_ids": list(verification.reserved_question_ids),
            "allow_followup_check": verification.allow_followup_check,
        },
        "reason_code": reason_code,
        "deferred": deferred,
        "allow_interruption": allow_interruption,
        "snapshot_version": snapshot_version,
    }
    return _short_hash("dec-", payload)


def _is_directive_effective(directive: DirectiveConstraint, local_date: str) -> bool:
    if not directive.active:
        return False
    if directive.effective_date and local_date < directive.effective_date:
        return False
    if directive.expires_date and local_date > directive.expires_date:
        return False
    return True


def _directive_matches_candidate(directive: DirectiveConstraint, candidate: ActionCandidate) -> bool:
    tk = (directive.target_kind or "").strip().lower()
    tid = directive.target_id

    if tk == "review":
        return bool(candidate.is_due_review or candidate.kind in REVIEW_OR_RETEST_KINDS)
    if tk == "goal" and tid is not None:
        return candidate.goal_id is not None and str(candidate.goal_id) == str(tid)
    if tk == "task" and tid is not None:
        return candidate.task_id is not None and str(candidate.task_id) == str(tid)
    if tk == "chapter" and tid is not None:
        return candidate.chapter_id is not None and str(candidate.chapter_id) == str(tid)
    if tk == "concept" and tid is not None:
        return candidate.concept_id is not None and str(candidate.concept_id) == str(tid)
    if tk == "material" and tid is not None:
        return candidate.material_id is not None and str(candidate.material_id) == str(tid)
    if tk == "conversation" and tid is not None:
        return candidate.conversation_id is not None and str(candidate.conversation_id) == str(tid)
    if tk == "retest" and tid is not None:
        return candidate.retest_id is not None and str(candidate.retest_id) == str(tid)
    if tk == "action" and tid is not None:
        return candidate.action_id == str(tid)

    label = (directive.target_label or "").strip().casefold()
    if label:
        haystacks = (
            candidate.title or "",
            candidate.concept_name or "",
            candidate.evidence_label or "",
        )
        return any(label in text.casefold() for text in haystacks if text)
    return False


def _effective_window_for_candidate(
    snapshot: LearningWorldSnapshot,
    available_minutes: int | None,
    *,
    is_review_or_retest: bool,
) -> int | None:
    """Compute available minutes for a candidate without double-deducting review reserve."""
    hard = snapshot.budget_minutes
    reserve = max(0, int(snapshot.review_reserve_minutes or 0))

    if hard is None:
        return available_minutes

    if is_review_or_retest or reserve == 0:
        window = max(0, hard)
    else:
        after_reserve = max(0, hard - reserve)
        # Runbook 1.3: soft review reserve must never swallow explicit positive available time.
        if available_minutes is not None and available_minutes > 0 and hard > 0 and after_reserve == 0:
            window = min(hard, available_minutes)
        else:
            window = after_reserve

    if available_minutes is not None:
        return min(window, available_minutes)
    return window


def _is_handoff_advice_expired(candidate: ActionCandidate, local_date: str) -> bool:
    if candidate.metadata.get("is_expired") is True:
        return True
    if candidate.kind != "resume_handoff":
        return False
    study_date_raw = (
        (candidate.handoff_summary or {}).get("study_date")
        or candidate.metadata.get("study_date")
    )
    if not study_date_raw:
        return False
    try:
        today = date.fromisoformat(local_date)
        saved_day = date.fromisoformat(str(study_date_raw))
    except ValueError:
        return True
    window_days = int(candidate.metadata.get("advice_window_days", 3))
    delta = (today - saved_day).days
    return delta < 0 or delta > window_days


def _matches_protection(candidate: ActionCandidate, protection: ProtectionState) -> bool:
    if not protection.is_protected:
        return False
    if protection.active_conversation_id is not None and candidate.conversation_id == protection.active_conversation_id:
        return True
    if protection.active_concept_id is not None and candidate.concept_id == protection.active_concept_id:
        return True
    if protection.active_topic:
        needle = protection.active_topic.strip().casefold()
        if len(needle) >= 2:
            for text in (candidate.title, candidate.concept_name or ""):
                if needle in text.casefold():
                    return True
    return False


def _match_topic_evidence(
    topic_text: str,
    evidence_list: tuple[EvidenceSummary, ...],
) -> EvidenceSummary | None:
    needle = topic_text.strip().casefold()
    if len(needle) < 2:
        return None
    for item in evidence_list:
        name = (item.concept_name or "").strip().casefold()
        if len(name) >= 2 and (name in needle or needle in name):
            return item
    return None


def _time_only_evidence(snapshot: LearningWorldSnapshot) -> EvidenceSummary | None:
    """Keep a short opening, without borrowing concept identity or performance."""
    if snapshot.default_evidence and snapshot.default_evidence.scoped_move == "short_example":
        return EvidenceSummary(scoped_move="short_example", scoped_questions=0)
    return None


def _evidence_for_candidate(
    candidate: ActionCandidate,
    snapshot: LearningWorldSnapshot,
) -> EvidenceSummary | None:
    if candidate.concept_id is not None:
        for item in snapshot.evidence_by_concept:
            if item.concept_id == candidate.concept_id:
                return item
    if candidate.concept_name:
        needle = candidate.concept_name.strip().casefold()
        for item in snapshot.evidence_by_concept:
            if item.concept_name and item.concept_name.strip().casefold() == needle:
                return item
    if candidate.goal_id is None and snapshot.scope.scope_kind == "conversation":
        return _time_only_evidence(snapshot)
    return snapshot.default_evidence


def resolve_teaching_move(
    *,
    primary_kind: str,
    intent: TurnIntent,
    evidence: EvidenceSummary | None,
    estimated_minutes: int,
    protected: bool = False,
    is_micro: bool = False,
    concept_id: int | None = None,
    concept_name: str | None = None,
) -> LessonSpec:
    """Resolve one coherent pedagogical move from intent, primary action, and L2/L1 evidence.

    Invariants:
    - ``pause`` / ``0 min`` -> ``move="pause"``, ``questions=0``, ``estimated_minutes=0``.
    - ``answer_directly`` / ``no_quiz`` -> ``questions=0``.
    - L1 textbook signals (1 contradiction -> ``contrastive_examples``, 2 contradictions ->
      ``prerequisite_probe``, covered with missing facets -> ``fade_support``) actively adapt
      pedagogy without ever claiming L2 verified status.
    - Newer L2 verified results take precedence over older L1 contradictions (D07).
    """
    resolved_cid = concept_id if concept_id is not None else (evidence.concept_id if evidence else None)
    resolved_cname = concept_name or (evidence.concept_name if evidence else None)
    basis_event_id = evidence.basis_event_id if evidence else None

    if primary_kind == "pause" or intent.intent == "stop" or estimated_minutes <= 0:
        return LessonSpec(
            move="pause",
            concept_id=resolved_cid,
            concept_name=resolved_cname,
            help_level="none",
            estimated_minutes=0,
            questions=0,
            stop_condition="保留当前断点，随时可以继续。",
            protected=protected,
            basis_event_id=None,
            evidence_tier="none",
        )

    if (
        primary_kind == "answer_directly"
        or intent.intent == "direct_answer"
        or (primary_kind == "explicit_topic" and (intent.no_quiz or intent.direct_style))
    ):
        return LessonSpec(
            move="answer_directly",
            concept_id=resolved_cid,
            concept_name=resolved_cname,
            help_level="full",
            estimated_minutes=estimated_minutes,
            questions=0,
            stop_condition="直接回答当前问题后即可结束，不追问。",
            protected=protected,
            basis_event_id=None,
            evidence_tier="none",
        )

    if intent.tired:
        return LessonSpec(
            move="short_example",
            concept_id=resolved_cid,
            concept_name=resolved_cname,
            help_level="full",
            estimated_minutes=min(estimated_minutes, 5),
            questions=0,
            stop_condition="看清这个简短例子即可停下休息。",
            protected=protected,
            basis_event_id=basis_event_id,
            evidence_tier="L0",
        )

    if primary_kind == "take_retest":
        return LessonSpec(
            move="independent_check",
            concept_id=resolved_cid,
            concept_name=resolved_cname,
            help_level="none",
            estimated_minutes=estimated_minutes,
            questions=1,
            stop_condition="独立完成这道复测题即可停止，不提供提前提示。",
            protected=protected,
            basis_event_id=basis_event_id,
            evidence_tier="L2",
        )

    if primary_kind == "complete_remediation":
        return LessonSpec(
            move="complete_bounded_remediation",
            concept_id=resolved_cid,
            concept_name=resolved_cname,
            help_level="guided",
            estimated_minutes=estimated_minutes,
            questions=0 if (intent.no_quiz or intent.allow_questions == 0) else 1,
            stop_condition="补完当前这一小步即可停下，准备独立复测。",
            protected=protected,
            basis_event_id=basis_event_id,
            evidence_tier="L2",
        )

    if primary_kind == "review_failed_retest":
        streak = evidence.verified_failure_streak if evidence else 1
        prereq_ok = evidence.prereq_verified_passed if evidence else False
        move = "prerequisite_probe" if (streak >= 2 and not prereq_ok) else "contrastive_examples"
        return LessonSpec(
            move=move,
            concept_id=resolved_cid,
            concept_name=resolved_cname,
            help_level="guided",
            estimated_minutes=estimated_minutes,
            questions=0 if (intent.no_quiz or intent.allow_questions == 0) else 1,
            stop_condition="定位这次错因后即可停，不直接标记已掌握。",
            protected=protected,
            basis_event_id=basis_event_id,
            evidence_tier="L2",
        )

    if is_micro or primary_kind in MICRO_KINDS:
        if primary_kind == "micro_example" or intent.no_quiz or intent.allow_questions == 0:
            return LessonSpec(
                move="short_example",
                concept_id=resolved_cid,
                concept_name=resolved_cname,
                help_level="full",
                estimated_minutes=estimated_minutes,
                questions=0,
                stop_condition="看完这个微例子即可结束，不触碰正式复测。",
                protected=protected,
                basis_event_id=basis_event_id,
                evidence_tier="L0",
            )
        return LessonSpec(
            move="active_recall",
            concept_id=resolved_cid,
            concept_name=resolved_cname,
            help_level="minimal",
            estimated_minutes=estimated_minutes,
            questions=1,
            stop_condition="完成这一次简短回忆并收到反馈即可停止。",
            protected=protected,
            basis_event_id=basis_event_id,
            evidence_tier="L0",
        )

    # Evidence-driven pedagogical selection (L2 verified + L1/L1.5 textbook signals).
    move: str | None = None
    help_level: HelpLevel = "guided"
    evidence_tier: EvidenceTier = "none"
    missing_facets: tuple[str, ...] = ()
    questions = 0 if (intent.no_quiz or intent.allow_questions == 0) else 1

    if evidence is not None:
        missing_facets = evidence.l1_missing_facets
        if evidence.scoped_move:
            move = evidence.scoped_move
            evidence_tier = evidence.scoped_tier
            questions = min(questions, evidence.scoped_questions)
            if move in ("fade_support", "spaced_transfer", "active_recall"):
                help_level = "minimal"
        elif evidence.verified_failure_streak >= 2:
            move = "contrastive_examples" if evidence.prereq_verified_passed else "prerequisite_probe"
            help_level = "guided"
            evidence_tier = "L2"
        elif evidence.verified_failure_streak == 1 or (
            evidence.latest_verified_status == "failed" and evidence.verified_failures > 0
        ):
            move = "contrastive_examples"
            help_level = "guided"
            evidence_tier = "L2"
        elif (
            evidence.latest_verified_is_newer_than_l1
            and evidence.verified_passes > 0
            and evidence.latest_verified_status == "passed"
        ):
            move = "spaced_transfer" if evidence.latest_verified_source == "outcome_retest" else "fade_support"
            help_level = "minimal"
            evidence_tier = "L2"
        elif evidence.l1_recent_contradictions >= 2:
            move = "contrastive_examples" if evidence.prereq_verified_passed else "prerequisite_probe"
            help_level = "guided"
            evidence_tier = "L1"
        elif evidence.l1_recent_contradictions == 1:
            move = "contrastive_examples"
            help_level = "guided"
            evidence_tier = "L1"
        elif evidence.l1_recent_covered > 0:
            move = "fade_support"
            help_level = "minimal"
            evidence_tier = "L1"
            if evidence.has_current_unit_output and not missing_facets:
                questions = 0
        elif evidence.l1_recent_partial > 0:
            move = "fade_support"
            help_level = "guided"
            evidence_tier = "L1"
        elif evidence.verified_passes > 0:
            move = "spaced_transfer" if evidence.latest_verified_source == "outcome_retest" else "fade_support"
            help_level = "minimal"
            evidence_tier = "L2"

        if evidence.has_current_unit_output and evidence.l1_recent_contradictions == 0 and evidence.verified_failure_streak == 0 and not missing_facets:
            questions = 0

    if move is None:
        if intent.no_quiz or intent.allow_questions == 0:
            move = "answer_directly"
            help_level = "full"
            questions = 0
        elif primary_kind in ("review_due", "resume_handoff", "continue_chapter", "resume_position", "continue_task"):
            move = "active_recall"
            help_level = "minimal"
        else:
            move = "worked_example"
            help_level = "guided"

    stop_condition = (
        "针对未覆盖边界补清这一步即可停。"
        if missing_facets
        else "完成这一轮互动后即可停下。"
        if questions > 0
        else "看完本段讲解后即可继续或停下。"
    )
    return LessonSpec(
        move=move,
        concept_id=resolved_cid,
        concept_name=resolved_cname,
        help_level=help_level,
        estimated_minutes=estimated_minutes,
        questions=questions,
        stop_condition=stop_condition,
        protected=protected,
        basis_event_id=basis_event_id,
        evidence_tier=evidence_tier,
        missing_facets=missing_facets,
    )


def _reserved_retest_ids(snapshot: LearningWorldSnapshot) -> tuple[str, ...]:
    ids: list[str] = []
    for cand in snapshot.candidates:
        if cand.retest_id is not None and (cand.is_formal_retest or cand.kind in P1_KINDS):
            ref = f"retest:{cand.retest_id}"
            if ref not in ids:
                ids.append(ref)
    return tuple(ids)


def _check_candidate_eligibility(
    candidate: ActionCandidate,
    *,
    snapshot: LearningWorldSnapshot,
    intent: TurnIntent,
    active_cid: int | None,
    avoid_directives: tuple[DirectiveConstraint, ...],
    pause_review_directive: bool,
    excluded_set: frozenset[str],
    is_micro: bool = False,
) -> tuple[str | None, bool]:
    """Return ``(exclusion_reason, is_soft_exclusion)`` or ``(None, False)`` if eligible."""
    scope = snapshot.scope
    canonical_id = _candidate_canonical_id(candidate, is_micro=is_micro)

    # 1. Target validity & retraction / completion (C02, C08).
    if candidate.metadata.get("is_archived") or candidate.metadata.get("is_deleted"):
        return "invalid_target", False
    if candidate.metadata.get("is_retracted"):
        return "retracted", False
    if candidate.metadata.get("is_completed"):
        return "already_completed", False
    if candidate.metadata.get("superseded"):
        return "superseded", False

    # 2. Scope isolation (C01, D01).
    if scope.scope_kind in ("goal", "task"):
        if candidate.goal_id is not None and candidate.goal_id != scope.goal_id:
            return "out_of_scope_goal", False
        if (scope.task_id is not None and candidate.task_id is not None and candidate.task_id != scope.task_id
                and candidate.metadata.get("remediation_for") != scope.task_id):
            return "out_of_scope_task", False
        if scope.material_ids is not None:
            if candidate.material_id is not None and candidate.material_id not in scope.material_ids:
                return "out_of_scope_material", False
            if (
                len(scope.material_ids) == 0
                and candidate.goal_id is None
                and (candidate.is_due_review or candidate.chapter_id is not None or candidate.material_id is not None)
            ):
                return "out_of_scope_material", False
    elif scope.scope_kind == "conversation" or (active_cid is not None and scope.goal_id is None):
        if candidate.goal_id is not None and scope.goal_id is None:
            return "out_of_scope_conversation", False
        if candidate.conversation_id is not None and active_cid is not None and candidate.conversation_id != active_cid:
            return "out_of_scope_conversation", False
        if scope.material_ids is not None and candidate.material_id is not None and candidate.material_id not in scope.material_ids:
            return "out_of_scope_material", False

    # 3. Incidental chat cannot hijack global focus from learning/blocking items (D01 / F6).
    if candidate.metadata.get("is_incidental_chat") and not candidate.metadata.get("is_sustained"):
        if active_cid is None or candidate.conversation_id != active_cid:
            return "incidental_chat", False

    # 4. Expired dated advice (C02 / F2).
    if _is_handoff_advice_expired(candidate, snapshot.local_date):
        return "expired_advice", False

    # 5. Spoiler protection (C03 / C14 / Runbook 1.3).
    if candidate.spoiler_risk:
        return "spoiler_risk", False

    # 6. Micro safety checks when evaluating micro candidates.
    if is_micro:
        if candidate.is_formal_retest or candidate.kind == "take_retest":
            return "formal_retest_not_micro_safe", False
        if not candidate.is_micro_safe:
            return "not_micro_safe", False

    # 7. Formal retest readiness, unlock, no_quiz & tired guardrails (C03, C07, D01).
    if candidate.is_formal_retest or candidate.kind == "take_retest":
        if candidate.metadata.get("is_unlocked") is False:
            return "not_unlocked", False
        if not candidate.question_ready:
            return "question_not_ready", False
        if intent.no_quiz:
            return "no_quiz_requested", False
        if intent.tired:
            return "user_tired", False

    # 8. Review avoidance ("今天先不复习" / avoid directive).
    if candidate.is_due_review or candidate.kind in REVIEW_OR_RETEST_KINDS:
        if intent.skip_review_today:
            return "skip_review_today", False
        if pause_review_directive:
            return "avoided_by_directive", False
        if intent.no_quiz:
            return "no_quiz_requested", False

    for directive in avoid_directives:
        if _directive_matches_candidate(directive, candidate):
            return "avoided_by_directive", False

    # 9. Time feasibility check (C03 / F3).
    is_review_or_retest = bool(
        candidate.is_due_review or candidate.is_formal_retest or candidate.kind in REVIEW_OR_RETEST_KINDS
    )
    window = _effective_window_for_candidate(
        snapshot,
        intent.available_minutes,
        is_review_or_retest=is_review_or_retest or is_micro,
    )
    min_needed = max(1, int(candidate.min_minutes))
    if window is not None and window < min_needed:
        return "insufficient_time", False

    # 10. Current-turn "换一个" exclusion (soft — allows graceful fallback if zero alternatives).
    if candidate.action_id in excluded_set or canonical_id in excluded_set:
        return "excluded_for_turn", True

    return None, False


def _candidate_rank_key(
    candidate: ActionCandidate,
    *,
    snapshot: LearningWorldSnapshot,
    active_cid: int | None,
    prefer_directives: tuple[DirectiveConstraint, ...],
    respect_protection: bool,
) -> tuple[int, int, int, int, str, str]:
    """Deterministic ordering per Design G2 & Runbook 1.3."""
    directive_matched = any(_directive_matches_candidate(d, candidate) for d in prefer_directives)
    protected_match = respect_protection and _matches_protection(candidate, snapshot.protection)

    if protected_match:
        tier = 0
    elif candidate.kind == "review_failed_retest":
        tier = 10
    elif candidate.kind == "complete_remediation" or (candidate.is_blocking and not candidate.is_formal_retest):
        tier = 11
    elif candidate.kind == "take_retest" or candidate.is_formal_retest:
        tier = 12
    elif directive_matched:
        tier = 20
    elif candidate.kind == "resume_handoff":
        tier = 30
    elif candidate.metadata.get("chapter_fallback"):
        tier = 70
    elif candidate.kind in RESUMABLE_POSITION_KINDS or candidate.metadata.get("is_resumable_position"):
        tier = 35
    elif candidate.kind == "answer_question" and active_cid is not None and candidate.conversation_id == active_cid:
        tier = 40
    elif candidate.kind == "continue_task":
        tier = 45
    elif candidate.kind == "review_due" or candidate.is_due_review:
        tier = 50
    elif candidate.kind == "select_retest_question":
        tier = 60
    elif candidate.kind == "prepare_task":
        tier = 65
    elif candidate.kind in ("start_chapter", "new_chapter", "chapter_lesson"):
        tier = 70
    elif candidate.kind in ("choose_practice", "clarify_goal"):
        tier = 80
    else:
        tier = 90

    # Within the same tier: directive match, current scope affinity, earliest due_at, stable ID.
    scope_affinity = 0 if (
        (active_cid is not None and candidate.conversation_id == active_cid)
        or (snapshot.scope.task_id is not None and candidate.task_id == snapshot.scope.task_id)
        or (snapshot.protection.active_concept_id is not None and candidate.concept_id == snapshot.protection.active_concept_id)
    ) else 1
    due_missing = 0 if candidate.due_at else 1
    due_sort = candidate.due_at or ""
    stable_id = _candidate_canonical_id(candidate)
    return (
        tier,
        0 if directive_matched else 1,
        scope_affinity,
        due_missing,
        due_sort,
        stable_id,
    )


def _build_decision(
    *,
    scope: ScopeRef,
    snapshot: LearningWorldSnapshot,
    turn: TurnInput,
    constraints: DecisionConstraints,
    primary: PrimaryAction,
    lesson: LessonSpec,
    verification: VerificationBoundary,
    reason: str,
    reason_code: str,
    excluded: list[ExcludedCandidate],
    deferred: bool,
    allow_interruption: bool,
) -> LearningDecision:
    policy_version = turn.policy_version or snapshot.policy_version or DEFAULT_POLICY_VERSION
    expires_at = snapshot.expires_at or compute_local_day_expiry(snapshot.local_date, snapshot.timezone)
    decision_version = compute_decision_version(
        policy_version=policy_version,
        scope=scope,
        local_date=snapshot.local_date,
        tz_name=snapshot.timezone,
        intent=turn.intent,
        constraints=constraints,
        action_id=primary.action_id,
        lesson=lesson,
        verification=verification,
        reason_code=reason_code,
        deferred=deferred,
        allow_interruption=allow_interruption,
        snapshot_version=snapshot.snapshot_version,
    )
    receipt = ExecutionReceiptMeta(
        decision_version=decision_version,
        action_id=primary.action_id,
        policy_version=policy_version,
        move=lesson.move,
        basis_event_id=lesson.basis_event_id,
        concept_id=lesson.concept_id,
        verification_mode=verification.mode,
        decided_at=snapshot.now_iso,
    )
    return LearningDecision(
        scope=scope,
        intent=turn.intent,
        constraints=constraints,
        primary=primary,
        action_id=primary.action_id,
        lesson=lesson,
        verification=verification,
        reason=reason,
        reason_code=reason_code,
        excluded_reasons=tuple(excluded),
        decision_version=decision_version,
        expires_at=expires_at,
        deferred=deferred,
        allow_interruption=allow_interruption,
        execution_receipt_meta=receipt,
    )


def decide_learning_action(snapshot: LearningWorldSnapshot, turn: TurnInput) -> LearningDecision:
    """Pure v1.2 learning decision kernel.

    Applies strict precedence:
    1. Stop / zero available time -> pause (zero questions, zero retest/quiz).
    2. Direct answer / translation / quoted span -> answer_directly (zero questions, none verification).
    3. Explicit topic -> independent scoped topic if unrelated to current scope, or concept-aware
       evidence-driven teaching move if matching an in-scope concept (never forces unrelated retest).
    4. Candidate filtering (validity, scope isolation, incidental chat, expiry, spoiler, readiness,
       avoid directives, time feasibility, current-turn exclusions) and deterministic ranking
       (protection -> blocking/ready P1 -> active prefer_next/start_at -> fresh handoff ->
       valid resumable position -> task -> due review -> new chapter).
    5. Safe micro-action fallback (distinct action_id, no spoiler, practice_only) when time-limited,
       or quiet pause/ask fallback when no safe material exists (never fabricates a verified test).
    """
    intent = turn.intent
    active_cid = (
        turn.explicit_conversation_id
        if turn.explicit_conversation_id is not None
        else snapshot.explicit_conversation_id
        if snapshot.explicit_conversation_id is not None
        else snapshot.scope.conversation_id
    )
    active_directives = tuple(
        d for d in snapshot.directives if _is_directive_effective(d, snapshot.local_date)
    )
    prefer_directives = tuple(d for d in active_directives if d.kind in ("prefer_next", "start_at"))
    avoid_directives = tuple(d for d in active_directives if d.kind == "avoid")
    pause_review_directive = any(
        d.kind == "pause_review" or (d.kind == "avoid" and (d.target_kind or "").lower() == "review")
        for d in active_directives
    )

    # Effective overall budget for diagnostics/constraints.
    if snapshot.budget_minutes is not None and intent.available_minutes is not None:
        effective_budget: int | None = min(max(0, snapshot.budget_minutes), intent.available_minutes)
    elif intent.available_minutes is not None:
        effective_budget = intent.available_minutes
    elif snapshot.budget_minutes is not None:
        effective_budget = max(0, snapshot.budget_minutes)
    else:
        effective_budget = None

    constraints = DecisionConstraints(
        available_minutes=intent.available_minutes,
        effective_budget_minutes=effective_budget,
        allow_questions=intent.allow_questions,
        no_quiz=intent.no_quiz,
        tired=intent.tired,
        wants_deep_dive=intent.wants_deep_dive,
        skip_review_today=intent.skip_review_today or pause_review_directive,
        excluded_action_ids=intent.excluded_action_ids,
        active_directive_ids=tuple(d.directive_id for d in active_directives),
    )

    reserved_retests = _reserved_retest_ids(snapshot)
    excluded: list[ExcludedCandidate] = []

    # ------------------------------------------------------------------
    # Step 1: Stop or zero time budget -> clean pause (never schedules quiz/retest).
    # ------------------------------------------------------------------
    if intent.intent == "stop" or intent.available_minutes == 0 or effective_budget == 0:
        stop_reason_code = "user_stop" if intent.intent == "stop" and intent.available_minutes != 0 else "zero_time_budget"
        stop_text = (
            "先停在这里，保留当前断点，有空再继续。"
            if stop_reason_code == "user_stop"
            else "这次没有可用时间，保留断点，等下个空档再继续。"
        )
        for cand in snapshot.candidates:
            excluded.append(ExcludedCandidate(action_id=cand.action_id, kind=cand.kind, reason=stop_reason_code))
        action_id = compute_action_id(
            kind="pause",
            goal_id=snapshot.scope.goal_id,
            conversation_id=active_cid,
            discriminator=stop_reason_code,
        )
        primary = PrimaryAction(
            action_id=action_id,
            kind="pause",
            priority_tier="P3",
            title="保留断点，稍后继续",
            reason=stop_text,
            label="有空再继续",
            route="",
            estimated_minutes=0,
            goal_id=snapshot.scope.goal_id,
            conversation_id=active_cid,
            evidence_label="暂停保留断点",
        )
        lesson = resolve_teaching_move(
            primary_kind="pause",
            intent=intent,
            evidence=None,
            estimated_minutes=0,
            protected=snapshot.protection.is_protected,
        )
        verification = VerificationBoundary(
            mode="none",
            reserved_question_ids=reserved_retests,
            allow_followup_check=False,
            hide_answer_key=True,
            no_spoiler=True,
            grants_verified_pass=False,
        )
        return _build_decision(
            scope=snapshot.scope,
            snapshot=snapshot,
            turn=turn,
            constraints=constraints,
            primary=primary,
            lesson=lesson,
            verification=verification,
            reason=stop_text,
            reason_code=stop_reason_code,
            excluded=excluded,
            deferred=True,
            allow_interruption=False,
        )

    # ------------------------------------------------------------------
    # Step 2: Direct answer (including stripped quoted/translated spans).
    # ------------------------------------------------------------------
    if intent.intent == "direct_answer":
        reason_code = (
            "translation_or_quote_direct_answer"
            if intent.is_translation_or_quote
            else "direct_answer_requested"
        )
        for cand in snapshot.candidates:
            excluded.append(ExcludedCandidate(action_id=cand.action_id, kind=cand.kind, reason=reason_code))
        est = min(effective_budget, 3) if effective_budget is not None else 2
        est = max(1, est)
        route = f"/conversations/{active_cid}" if active_cid is not None else ""
        independent_scope = ScopeRef(
            user_id=snapshot.scope.user_id,
            scope_kind="conversation" if active_cid is not None else "account",
            goal_id=None,
            task_id=None,
            conversation_id=active_cid,
            material_ids=(),
        )
        action_id = compute_action_id(
            kind="answer_directly",
            conversation_id=active_cid,
            route=route,
            discriminator=reason_code,
        )
        primary = PrimaryAction(
            action_id=action_id,
            kind="answer_directly",
            priority_tier="P3",
            title="直接解答当前问题",
            reason="按你的要求直接给出回答，不追加提问或无关复测。",
            label="直接回答",
            route=route,
            estimated_minutes=est,
            goal_id=None,
            task_id=None,
            retest_id=None,
            conversation_id=active_cid,
            evidence_label="直接回答",
            metadata={"mutates_long_term_goal": False},
        )
        lesson = resolve_teaching_move(
            primary_kind="answer_directly",
            intent=intent,
            evidence=None,
            estimated_minutes=est,
            protected=snapshot.protection.is_protected,
        )
        verification = VerificationBoundary(
            mode="none",
            reserved_question_ids=reserved_retests,
            allow_followup_check=False,
            hide_answer_key=True,
            no_spoiler=True,
            grants_verified_pass=False,
        )
        return _build_decision(
            scope=independent_scope,
            snapshot=snapshot,
            turn=turn,
            constraints=constraints,
            primary=primary,
            lesson=lesson,
            verification=verification,
            reason=primary.reason,
            reason_code=reason_code,
            excluded=excluded,
            deferred=False,
            allow_interruption=False,
        )

    # ------------------------------------------------------------------
    # Step 3: Explicit topic (C04 / F4 independent switch & F8 in-scope concept).
    # ------------------------------------------------------------------
    requested_topic = (intent.explicit_topic or turn.requested_topic or "").strip()
    if intent.intent == "explicit_topic" or (requested_topic and intent.intent not in ("resume", "seek_advice")):
        matched_evidence = _match_topic_evidence(requested_topic, snapshot.evidence_by_concept)
        in_scope = matched_evidence is not None
        for cand in snapshot.candidates:
            excluded.append(ExcludedCandidate(action_id=cand.action_id, kind=cand.kind, reason="topic_override"))

        est = min(effective_budget, 25) if effective_budget is not None else 10
        if intent.tired:
            est = min(est, 5)
        est = max(1, est)

        if in_scope and matched_evidence is not None:
            effective_scope = snapshot.scope
            topic_goal_id = snapshot.scope.goal_id
            topic_cid = active_cid
            route = f"/conversations/{topic_cid}" if topic_cid is not None else ""
            reason_code = "explicit_topic_in_scope"
            meta = {"mutates_long_term_goal": False, "in_scope_concept": True}
        else:
            effective_scope = ScopeRef(
                user_id=snapshot.scope.user_id,
                scope_kind="conversation" if active_cid is not None else "account",
                goal_id=None,
                task_id=None,
                conversation_id=active_cid,
                material_ids=(),
            )
            topic_goal_id = None
            topic_cid = active_cid
            route = f"/conversations/{topic_cid}" if topic_cid is not None else ""
            reason_code = "explicit_topic_independent"
            meta = {
                "mutates_long_term_goal": False,
                "detached_from_goal_id": snapshot.scope.goal_id,
            }

        topic_title = requested_topic or "当前主题"
        action_id = compute_action_id(
            kind="explicit_topic",
            goal_id=topic_goal_id,
            conversation_id=topic_cid,
            concept_id=matched_evidence.concept_id if matched_evidence else None,
            route=route,
            discriminator=topic_title.casefold(),
        )
        primary = PrimaryAction(
            action_id=action_id,
            kind="explicit_topic",
            priority_tier="P2",
            title=topic_title,
            reason=f"本轮按你的指定先讲「{topic_title}」，不改动长期目标或既有复测。",
            label="开始讲解",
            route=route,
            estimated_minutes=est,
            goal_id=topic_goal_id,
            task_id=None,
            retest_id=None,
            conversation_id=topic_cid,
            concept_id=matched_evidence.concept_id if matched_evidence else None,
            concept_name=matched_evidence.concept_name if matched_evidence else topic_title,
            evidence_label="指定主题",
            metadata=meta,
        )
        lesson = resolve_teaching_move(
            primary_kind="explicit_topic",
            intent=intent,
            evidence=matched_evidence,
            estimated_minutes=est,
            protected=False,  # User explicitly switched topic.
            concept_id=primary.concept_id,
            concept_name=primary.concept_name,
        )
        verification = VerificationBoundary(
            mode="practice_only",
            reserved_question_ids=reserved_retests,
            allow_followup_check=lesson.questions > 0,
            hide_answer_key=True,
            no_spoiler=True,
            evidence_refs=(f"event:{lesson.basis_event_id}",) if lesson.basis_event_id is not None else (),
            grants_verified_pass=False,
        )
        return _build_decision(
            scope=effective_scope,
            snapshot=snapshot,
            turn=turn,
            constraints=constraints,
            primary=primary,
            lesson=lesson,
            verification=verification,
            reason=primary.reason,
            reason_code=reason_code,
            excluded=excluded,
            deferred=False,
            allow_interruption=False,
        )

    # ------------------------------------------------------------------
    # Step 4: Filter & deterministically rank primary candidates.
    # ------------------------------------------------------------------
    excluded_set = frozenset(intent.excluded_action_ids)
    eligible: list[ActionCandidate] = []
    soft_excluded: list[ActionCandidate] = []
    time_excluded_any = False

    for cand in snapshot.candidates:
        excl_reason, is_soft = _check_candidate_eligibility(
            cand,
            snapshot=snapshot,
            intent=intent,
            active_cid=active_cid,
            avoid_directives=avoid_directives,
            pause_review_directive=pause_review_directive,
            excluded_set=excluded_set,
            is_micro=False,
        )
        if excl_reason is None:
            eligible.append(cand)
        else:
            excluded.append(ExcludedCandidate(action_id=cand.action_id, kind=cand.kind, reason=excl_reason))
            if excl_reason == "insufficient_time":
                time_excluded_any = True
            if is_soft:
                soft_excluded.append(cand)

    # User requesting an alternative breaks current protection lock.
    respect_protection = snapshot.protection.is_protected and not intent.wants_alternative and not excluded_set

    chosen: ActionCandidate | None = None
    chosen_is_micro = False
    reason_code = "selected_primary_candidate"

    if eligible:
        chosen = min(
            eligible,
            key=lambda c: _candidate_rank_key(
                c,
                snapshot=snapshot,
                active_cid=active_cid,
                prefer_directives=prefer_directives,
                respect_protection=respect_protection,
            ),
        )
        if respect_protection and _matches_protection(chosen, snapshot.protection):
            reason_code = "protected_main_thread"
        elif chosen.kind == "take_retest" or chosen.is_formal_retest:
            reason_code = "ready_formal_retest"
        elif chosen.kind == "complete_remediation" or chosen.kind == "review_failed_retest" or chosen.is_blocking:
            reason_code = "blocking_commitment"
        elif any(_directive_matches_candidate(d, chosen) for d in prefer_directives):
            reason_code = "user_directive_preferred"
        elif chosen.kind == "resume_handoff":
            reason_code = "fresh_handoff_resume"
        elif chosen.kind in RESUMABLE_POSITION_KINDS or chosen.metadata.get("is_resumable_position"):
            reason_code = "resumable_position"
        elif chosen.kind == "review_due" or chosen.is_due_review:
            reason_code = "due_review"
        else:
            reason_code = f"selected_{chosen.kind}"

    # ------------------------------------------------------------------
    # Step 5: Safe micro-action fallback when no full unit fits (C03 / C14).
    # ------------------------------------------------------------------
    if chosen is None and not snapshot.opt_out_micro:
        eligible_micro: list[ActionCandidate] = []
        for micro in snapshot.micro_candidates:
            excl_reason, _ = _check_candidate_eligibility(
                micro,
                snapshot=snapshot,
                intent=intent,
                active_cid=active_cid,
                avoid_directives=avoid_directives,
                pause_review_directive=pause_review_directive,
                excluded_set=excluded_set,
                is_micro=True,
            )
            if excl_reason is None:
                eligible_micro.append(micro)
            else:
                excluded.append(ExcludedCandidate(action_id=micro.action_id, kind=micro.kind, reason=excl_reason))

        if eligible_micro:
            chosen = min(
                eligible_micro,
                key=lambda c: (
                    c.min_minutes,
                    0 if c.due_at else 1,
                    c.due_at or "",
                    _candidate_canonical_id(c, is_micro=True),
                ),
            )
            chosen_is_micro = True
            reason_code = "micro_fallback_time_limited" if time_excluded_any else "micro_fallback"

    # Graceful fallback for "换一个" when no other valid candidate exists (C08 / G3).
    if chosen is None and soft_excluded:
        chosen = min(
            soft_excluded,
            key=lambda c: _candidate_rank_key(
                c,
                snapshot=snapshot,
                active_cid=active_cid,
                prefer_directives=prefer_directives,
                respect_protection=False,
            ),
        )
        reason_code = "no_alternative_fallback"

    # ------------------------------------------------------------------
    # Step 6: Build final decision from selected candidate or safe fallback.
    # ------------------------------------------------------------------
    if chosen is None:
        if time_excluded_any:
            # C03: Time-limited with no safe micro material -> quiet pause, NEVER fabricate a verified test!
            fallback_reason_code = "no_safe_micro_material"
            fallback_reason = "当前时间不足且没有不泄题的安全微练习素材，先保留断点，有空再继续。"
            action_id = compute_action_id(
                kind="pause",
                goal_id=snapshot.scope.goal_id,
                conversation_id=active_cid,
                discriminator=fallback_reason_code,
            )
            primary = PrimaryAction(
                action_id=action_id,
                kind="pause",
                priority_tier="P3",
                title="保留断点，有空再继续",
                reason=fallback_reason,
                label="有空再继续",
                route="",
                estimated_minutes=0,
                goal_id=snapshot.scope.goal_id,
                conversation_id=active_cid,
                evidence_label="安全保留断点",
            )
            lesson = resolve_teaching_move(
                primary_kind="pause",
                intent=intent,
                evidence=None,
                estimated_minutes=0,
                protected=snapshot.protection.is_protected,
            )
            verification = VerificationBoundary(
                mode="none",
                reserved_question_ids=reserved_retests,
                allow_followup_check=False,
                hide_answer_key=True,
                no_spoiler=True,
                grants_verified_pass=False,
            )
            return _build_decision(
                scope=snapshot.scope,
                snapshot=snapshot,
                turn=turn,
                constraints=constraints,
                primary=primary,
                lesson=lesson,
                verification=verification,
                reason=fallback_reason,
                reason_code=fallback_reason_code,
                excluded=excluded,
                deferred=True,
                allow_interruption=False,
            )

        # Empty scope fallback (e.g. Goal B with 0 materials & 0 tasks, or brand-new account).
        if snapshot.scope.scope_kind == "conversation" and active_cid is not None:
            fb_kind = "answer_question"
            fb_title = "继续当前对话"
            fb_reason = "从当前问题接着聊。"
            fb_label = "继续对话"
            fb_route = f"/conversations/{active_cid}"
            fb_goal_id = snapshot.scope.goal_id
            fb_code = "empty_conversation_fallback"
        elif snapshot.scope.goal_id is not None:
            fb_kind = "choose_practice"
            fb_title = "就当前目标直接提问或导入资料"
            fb_reason = "当前目标下暂无可匹配的资料或待办，可直接就目标提问。"
            fb_label = "开始学习"
            fb_route = f"/roadmap?view=goal:{snapshot.scope.goal_id}"
            fb_goal_id = snapshot.scope.goal_id
            fb_code = "empty_goal_scope_fallback"
        else:
            fb_kind = "clarify_goal"
            fb_title = "导入第一份想学的资料"
            fb_reason = "上传教材，或直接向教练提问。"
            fb_label = "导入资料开始学"
            fb_route = "/materials"
            fb_goal_id = None
            fb_code = "empty_account_fallback"

        est = min(effective_budget, 5) if effective_budget is not None else 3
        est = max(1, est)
        action_id = compute_action_id(
            kind=fb_kind,
            goal_id=fb_goal_id,
            conversation_id=active_cid if fb_kind == "answer_question" else None,
            route=fb_route,
            discriminator=fb_code,
        )
        primary = PrimaryAction(
            action_id=action_id,
            kind=fb_kind,
            priority_tier="P3",
            title=fb_title,
            reason=fb_reason,
            label=fb_label,
            route=fb_route,
            estimated_minutes=est,
            goal_id=fb_goal_id,
            conversation_id=active_cid if fb_kind == "answer_question" else None,
            evidence_label="快速开始",
        )
        lesson = resolve_teaching_move(
            primary_kind=fb_kind,
            intent=intent,
            evidence=_time_only_evidence(snapshot),
            estimated_minutes=est,
            protected=snapshot.protection.is_protected,
        )
        verification = VerificationBoundary(
            mode="practice_only",
            reserved_question_ids=reserved_retests,
            allow_followup_check=lesson.questions > 0,
            hide_answer_key=True,
            no_spoiler=True,
            grants_verified_pass=False,
        )
        return _build_decision(
            scope=snapshot.scope,
            snapshot=snapshot,
            turn=turn,
            constraints=constraints,
            primary=primary,
            lesson=lesson,
            verification=verification,
            reason=fb_reason,
            reason_code=fb_code,
            excluded=excluded,
            deferred=False,
            allow_interruption=not snapshot.protection.is_protected,
        )

    # Selected a concrete candidate (primary or safe micro fallback).
    is_review_or_retest = bool(
        not chosen_is_micro
        and (chosen.is_due_review or chosen.is_formal_retest or chosen.kind in REVIEW_OR_RETEST_KINDS)
    )
    cand_window = _effective_window_for_candidate(
        snapshot,
        intent.available_minutes,
        is_review_or_retest=is_review_or_retest or chosen_is_micro,
    )
    unit_minutes = max(chosen.min_minutes, chosen.estimated_minutes)
    est = min(cand_window, unit_minutes) if cand_window is not None else unit_minutes
    if intent.tired:
        est = min(est, 5)
    est = max(1, est)

    canonical_action_id = _candidate_canonical_id(chosen, is_micro=chosen_is_micro)
    primary = PrimaryAction(
        action_id=canonical_action_id,
        kind=chosen.kind,
        priority_tier="P2" if chosen_is_micro else chosen.priority_tier,
        title=chosen.title or "继续学习",
        reason=chosen.reason or "从最合适的下一步开始。",
        label=chosen.label or "开始学习",
        route=chosen.route,
        estimated_minutes=est,
        goal_id=chosen.goal_id,
        task_id=chosen.task_id,
        retest_id=None if chosen_is_micro else chosen.retest_id,
        chapter_id=chosen.chapter_id,
        conversation_id=chosen.conversation_id,
        concept_id=chosen.concept_id,
        concept_name=chosen.concept_name,
        material_id=chosen.material_id,
        source_version=chosen.source_version,
        evidence_label=chosen.evidence_label,
        handoff_summary=dict(chosen.handoff_summary) if chosen.handoff_summary is not None else None,
        is_micro=chosen_is_micro,
        metadata=dict(chosen.metadata),
    )

    evidence = _evidence_for_candidate(chosen, snapshot)
    lesson = resolve_teaching_move(
        primary_kind=primary.kind,
        intent=intent,
        evidence=evidence,
        estimated_minutes=est,
        protected=respect_protection and _matches_protection(chosen, snapshot.protection),
        is_micro=chosen_is_micro,
        concept_id=primary.concept_id,
        concept_name=primary.concept_name,
    )
    if primary.kind == 'resume_handoff' and chosen.metadata.get('explain_first') and not chosen_is_micro:
        lesson = LessonSpec(move='short_example' if intent.tired or est <= 10 else 'worked_example',
                            questions=0, help_level='guided', estimated_minutes=est, protected=lesson.protected,
                            stop_condition='先讲清上次指定的内容，不重复摸底。')

    if not chosen_is_micro and (primary.kind == "take_retest" or chosen.is_formal_retest):
        v_mode: VerificationMode = "verifiable"
        v_refs = (f"retest:{primary.retest_id}",) if primary.retest_id is not None else ()
        v_allow = True
    elif not chosen_is_micro and primary.kind in ("review_failed_retest", "complete_remediation", "select_retest_question"):
        v_mode = "pending_verification"
        v_refs = (f"retest:{primary.retest_id}",) if primary.retest_id is not None else ()
        v_allow = primary.kind != "select_retest_question" and lesson.questions > 0
    else:
        v_mode = "practice_only"
        v_refs = (f"event:{lesson.basis_event_id}",) if lesson.basis_event_id is not None else ()
        v_allow = lesson.questions > 0

    verification = VerificationBoundary(
        mode=v_mode,
        rubric_version=primary.source_version if v_mode == "verifiable" else None,
        reserved_question_ids=reserved_retests,
        allow_followup_check=v_allow,
        hide_answer_key=True,
        no_spoiler=True,
        evidence_refs=v_refs,
        grants_verified_pass=False,
    )

    allow_interruption = not snapshot.protection.is_protected and v_mode != "verifiable"
    return _build_decision(
        scope=snapshot.scope,
        snapshot=snapshot,
        turn=turn,
        constraints=constraints,
        primary=primary,
        lesson=lesson,
        verification=verification,
        reason=primary.reason,
        reason_code=reason_code,
        excluded=excluded,
        deferred=False,
        allow_interruption=allow_interruption,
    )


# ---------------------------------------------------------------------------
# Projection helpers for multi-surface consumers (Today, Coach, Focus, MCP).
# ---------------------------------------------------------------------------


def project_primary_focus(decision: LearningDecision) -> dict[str, Any]:
    """Project a LearningDecision into the ``learning_focus_service`` primary_focus shape."""
    p = decision.primary
    commitment_id = p.metadata.get("commitment_id")
    if commitment_id is None:
        if p.retest_id is not None:
            commitment_id = f"retest:{p.retest_id}"
        elif p.task_id is not None:
            commitment_id = f"task:{p.task_id}"
    projected: dict[str, Any] = {
        "action_id": decision.action_id,
        "kind": p.kind,
        "priority_tier": p.priority_tier,
        "title": p.title,
        "reason": decision.reason,
        "reason_code": decision.reason_code,
        "label": p.label,
        "route": p.route,
        "estimated_minutes": p.estimated_minutes,
        "goal_id": p.goal_id,
        "task_id": p.task_id,
        "retest_id": p.retest_id,
        "chapter_id": p.chapter_id,
        "conversation_id": p.conversation_id,
        "concept_id": p.concept_id,
        "concept_name": p.concept_name,
        "material_id": p.material_id,
        "commitment_id": commitment_id,
        "evidence_label": p.evidence_label,
        "handoff_summary": dict(p.handoff_summary) if p.handoff_summary is not None else None,
        "is_micro": p.is_micro,
        "deferred": decision.deferred,
        "decision_version": decision.decision_version,
        "verification_mode": decision.verification.mode,
    }
    for key in ("review_id", "card_id", "overdue", "review_group", "deferred_retest_id", "micro_prompt"):
        if key in p.metadata:
            projected[key] = p.metadata[key]
    return projected


def project_session_context(decision: LearningDecision) -> dict[str, Any]:
    """Project a LearningDecision into the ``learning_session_context`` bounded snapshot view."""
    p = decision.primary
    step: dict[str, Any] = {"kind": p.kind}
    if p.retest_id is not None:
        step["retest_id"] = p.retest_id
    if p.kind in ("continue_task", "prepare_task", "complete_remediation") and p.task_id is not None:
        step["task_id"] = p.task_id
        step["overdue"] = bool(p.metadata.get("overdue", False))
    if p.kind == "resume_handoff":
        step["goal_id"] = p.goal_id
        if p.handoff_summary and p.handoff_summary.get("study_date"):
            step["study_date"] = p.handoff_summary["study_date"]
    if p.kind == "explicit_topic":
        step["topic"] = p.title
    if p.is_micro:
        step.update(goal_id=p.goal_id, verification_mode="practice_only")
        for key in ("card_id", "deferred_retest_id"):
            if p.metadata.get(key) is not None:
                step[key] = p.metadata[key]

    move_view: dict[str, Any] = {
        "move": decision.lesson.move,
        "questions": decision.lesson.questions,
        "help_level": decision.lesson.help_level,
        "estimated_minutes": decision.lesson.estimated_minutes,
        "stop_condition": decision.lesson.stop_condition,
        "evidence_tier": decision.lesson.evidence_tier,
    }
    if decision.lesson.concept_id is not None:
        move_view["concept_id"] = decision.lesson.concept_id
    if decision.lesson.concept_name:
        move_view["concept_name"] = decision.lesson.concept_name
    if decision.lesson.basis_event_id is not None:
        move_view["basis_event_id"] = decision.lesson.basis_event_id
    if decision.lesson.missing_facets:
        move_view["missing_facets"] = list(decision.lesson.missing_facets)
    if decision.deferred:
        move_view["reason"] = decision.reason_code

    return {
        "decision_version": decision.decision_version,
        "action_id": decision.action_id,
        "action_route": p.route or None,
        "recommended_next_step": step,
        "teaching_move": move_view,
        "verification": decision.verification.to_dict(),
        "allow_interruption": decision.allow_interruption,
        "deferred": decision.deferred,
        "expires_at": decision.expires_at,
        "execution_receipt_meta": decision.execution_receipt_meta.to_dict(),
    }


def project_today_primary_action(
    decision: LearningDecision,
    *,
    counts: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Project a LearningDecision into the ``today_primary_action_service`` shape."""
    p = decision.primary
    if p.kind in ("review_due", "take_retest"):
        display = "due_retest"
    elif p.kind in ("resume_handoff", "continue_chapter", "resume_position"):
        display = "continue_chapter"
    elif p.kind == "clarify_goal":
        display = "first_material"
    elif p.kind == "pause":
        display = "pause"
    elif p.is_micro or p.kind in MICRO_KINDS:
        display = "micro_action"
    else:
        display = "next_roadmap_step"

    meta: dict[str, Any] = {
        "action_id": decision.action_id,
        "reason_code": decision.reason_code,
        "action_kind": p.kind,
        "decision_version": decision.decision_version,
        "deferred": decision.deferred,
        "verification_mode": decision.verification.mode,
    }
    for attr in ("task_id", "retest_id", "goal_id", "chapter_id", "material_id", "conversation_id", "concept_id"):
        val = getattr(p, attr)
        if val is not None:
            meta[attr] = val
    for key in ("review_id", "card_id", "review_group"):
        if key in p.metadata and p.metadata[key] is not None:
            meta[key] = p.metadata[key]

    return {
        "primary_action": {
            "kind": display,
            "badge": p.evidence_label or "快速开始",
            "title": p.title,
            "handoff": decision.reason,
            "cta": p.label,
            "route": p.route,
            "estimated_minutes": p.estimated_minutes,
            "meta": meta,
        },
        "counts": dict(counts) if counts is not None else {},
    }


def project_mcp_brief(
    decision: LearningDecision,
    *,
    due_count: int = 0,
    time_zone: str = "UTC",
    allow_routes: bool = True,
    max_chars: int = 600,
) -> dict[str, Any]:
    """Project a LearningDecision into the read-only ``mcp_today_brief_service`` shape.

    Per C06: restricted MCP permissions trim optional presentation fields (such as routes)
    without ever altering the underlying target object or ``action_id``.
    """
    p = decision.primary
    lines: list[str] = []
    refs: list[str] = []
    if p.kind != "clarify_goal":
        parts = [f"当前学习焦点：{p.title}", decision.reason]
        if allow_routes and p.route:
            parts.append(p.route)
        lines.append("\n".join(parts))
        commitment_id = p.metadata.get("commitment_id")
        refs.append(str(commitment_id or decision.action_id))
    if due_count > 0:
        lines.append(f"今天待复习：{due_count} 项")
        refs.append("review_schedule:due")
    card = "\n".join(lines)[:max_chars]
    primary_focus = project_primary_focus(decision)
    if not allow_routes:
        primary_focus["route"] = ""
    return {
        "card": card,
        "has_evidence": bool(card),
        "source_refs": refs,
        "due_count": int(due_count),
        "generated_at": decision.execution_receipt_meta.decided_at,
        "time_zone": time_zone,
        "action_id": decision.action_id,
        "decision_version": decision.decision_version,
        "primary_focus": primary_focus,
    }
