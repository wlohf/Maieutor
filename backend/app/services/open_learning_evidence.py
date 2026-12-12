"""G2/G5 Open-Ended L1/L1.5 Evidence, Async Watermark Merge, Wrong-Question Progress, and Review Triage.

Pure domain module: 0 DB calls, 0 LLM calls, 0 network calls, 0 implicit clocks.
All timestamps are normalized through ``app.utils.utc.to_utc``; callers always
pass explicit ``now`` and timezone strings where time boundaries matter.

Key architectural invariants:
- L1/L1.5 open evidence is strictly orthogonal to L2/L3 formal verification and FSRS
  scheduling (``does_not_alter_l2_or_fsrs = True``).
- Mode routing uses task intent, NEVER file extension.
- Async chronological ordering uses ``(turn_seq, observed_at)``, NEVER ``evaluated_at``.
- Manual wrong-question status never alters verified coverage or verified pass rates;
  zero denominators always return ``None`` (unknown), never ``100.0``.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import re
from typing import Literal, Sequence
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.utils.utc import UTC, to_utc

# ---------------------------------------------------------------------------
# 1. Mode routing (task intent, never file extension)
# ---------------------------------------------------------------------------

OpenLearningMode = Literal["verifiable_textbook", "exploratory_open"]

_EXPLICIT_VERIFIABLE_INTENTS: frozenset[str] = frozenset(
    {
        "verifiable_textbook",
        "verify_proof",
        "verify_code_behavior",
        "verify_concept",
        "textbook_check",
        "check_derivation",
        "check_calculation",
    }
)

_EXPLICIT_EXPLORATORY_INTENTS: frozenset[str] = frozenset(
    {
        "exploratory_open",
        "paper_reading",
        "codebase_exploration",
        "architecture_discussion",
        "open_tradeoff",
        "design_discussion",
    }
)

_EXPLICIT_VERIFY_RE = re.compile(
    r"(?:核对|验证|检查).{0,18}(?:证明|推导|公式|源码行为|代码行为|输出|返回值|边界|步骤|是否正确|对不对|有没有\s*bug)"
    r"|(?:证明|推导|公式|这一步|这段代码).{0,12}(?:对不对|是否正确|有没有错|会输出什么|返回什么)"
    r"|(?:解释|讲讲|推导|计算|求出|什么是).{0,16}(?:点积|内积|向量|矩阵|特征值|梯度|微积分|定理|定义|公式|复杂度|概率|条件概率|贝叶斯)"
    r"|\b(?:verify|check)\b.{0,28}\b(?:proof|derivation|behavior|output|return\s+value|formula|step|correct(?:ness)?|bug)\b"
    r"|\b(?:explain|define|compute|calculate|derive)\b.{0,24}\b(?:dot\s+product|inner\s+product|matrix|eigenvalue|gradient|theorem|definition|formula|complexity)\b"
    r"|\bdoes\s+this\s+(?:code|function|proof|derivation)\b",
    re.IGNORECASE,
)

_EXPLORATORY_OPEN_RE = re.compile(
    r"(?:怎么选|如何选|选型|取舍|权衡|利弊|优缺点|架构|方案对比|开放.{0,4}问题|争议|看法|观点)"
    r"|(?:缓存一致性|分布式事务|微服务拆分|技术栈)"
    r"|(?:读(?:这篇)?论文|这篇论文|源码.{0,12}(?:设计|思路|架构|为什么这么写))"
    r"|\b(?:trade-?offs?|architecture|design\s+choice|how\s+should\s+(?:we|i)\s+choose|which\s+approach|pros\s+and\s+cons|open\s+question|codebase|paper\s+reading|research\s+paper|why\s+did\s+they\s+design)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class OpenLearningModeDecision:
    """Task-intent routing outcome separating verifiable checks from open exploration."""

    mode: OpenLearningMode
    reason: str
    enforce_rubric_points: bool
    allow_open_disagreement: bool
    explicit_verification_requested: bool


def classify_open_learning_mode(
    query: str,
    *,
    task_intent: str | None = None,
    has_verifiable_reference: bool = False,
    source_kind: str | None = None,
    file_extension: str | None = None,
) -> OpenLearningModeDecision:
    """Route open-ended learning strictly by task intent, NEVER by file extension.

    ``file_extension`` is accepted only for signature clarity and is intentionally
    ignored so PDFs, Python files, or Markdown files are never misclassified by
    format alone.
    """
    _ = file_extension  # Explicitly ignored: task intent governs routing, never extension.

    intent_norm = (task_intent or "").strip().casefold()
    if intent_norm in _EXPLICIT_VERIFIABLE_INTENTS:
        return OpenLearningModeDecision(
            mode="verifiable_textbook",
            reason=f"explicit_task_intent:{intent_norm}",
            enforce_rubric_points=True,
            allow_open_disagreement=False,
            explicit_verification_requested=True,
        )
    if intent_norm in _EXPLICIT_EXPLORATORY_INTENTS:
        return OpenLearningModeDecision(
            mode="exploratory_open",
            reason=f"explicit_task_intent:{intent_norm}",
            enforce_rubric_points=False,
            allow_open_disagreement=True,
            explicit_verification_requested=False,
        )

    text = (query or "").strip()

    # Explicit verification of a proof, code behavior, or textbook concept takes precedence
    # even when the underlying artifact is a paper or codebase.
    if text and _EXPLICIT_VERIFY_RE.search(text):
        return OpenLearningModeDecision(
            mode="verifiable_textbook",
            reason="explicit_verification_query",
            enforce_rubric_points=True,
            allow_open_disagreement=False,
            explicit_verification_requested=True,
        )

    if text and _EXPLORATORY_OPEN_RE.search(text):
        return OpenLearningModeDecision(
            mode="exploratory_open",
            reason="exploratory_intent_query",
            enforce_rubric_points=False,
            allow_open_disagreement=True,
            explicit_verification_requested=False,
        )

    kind_norm = (source_kind or "").strip().casefold()
    if kind_norm in {"paper", "research_paper", "codebase", "architecture", "open_discussion"}:
        return OpenLearningModeDecision(
            mode="exploratory_open",
            reason=f"source_kind_default:{kind_norm}",
            enforce_rubric_points=False,
            allow_open_disagreement=True,
            explicit_verification_requested=False,
        )

    if has_verifiable_reference and kind_norm in {"", "textbook", "course_material", "chapter", "lecture_notes"}:
        return OpenLearningModeDecision(
            mode="verifiable_textbook",
            reason="verifiable_reference_textbook",
            enforce_rubric_points=True,
            allow_open_disagreement=False,
            explicit_verification_requested=False,
        )

    return OpenLearningModeDecision(
        mode="exploratory_open",
        reason="conservative_default_exploratory",
        enforce_rubric_points=False,
        allow_open_disagreement=True,
        explicit_verification_requested=False,
    )


# ---------------------------------------------------------------------------
# 2. L1 Textbook Point Evaluation (D06)
# ---------------------------------------------------------------------------

RubricPointStatus = Literal["covered", "partial", "contradicted", "omitted", "unknown"]
OpenOutcome = Literal["contradicted", "partial", "covered", "unknown"]


@dataclass(frozen=True)
class RubricPointInput:
    """Raw observation for one traceable textbook rubric point."""

    point_id: str
    label: str
    raw_status: RubricPointStatus
    has_source_grounding: bool = True
    source_ref: str | None = None
    quote_only: bool = False
    keyword_only: bool = False


@dataclass(frozen=True)
class EvaluatedRubricPoint:
    """Invariant-enforced L1 evaluation for a single textbook point."""

    point_id: str
    label: str
    status: RubricPointStatus
    source_ref: str | None
    downgraded_reason: str | None = None
    counts_as_error: bool = False
    counts_as_understood: bool = False


@dataclass(frozen=True)
class L1EvaluationResult:
    """Structured L1 textbook evaluation result (never alters L2/FSRS)."""

    mode: OpenLearningMode
    points: tuple[EvaluatedRubricPoint, ...]
    overall_outcome: OpenOutcome
    durable_diagnostic_allowed: bool
    covered_point_ids: tuple[str, ...]
    omitted_point_ids: tuple[str, ...]
    contradicted_point_ids: tuple[str, ...]
    unknown_point_ids: tuple[str, ...]
    next_focus_point_ids: tuple[str, ...]
    notes: tuple[str, ...] = ()
    does_not_alter_l2_or_fsrs: bool = True


def evaluate_l1_rubric_points(
    points: Sequence[RubricPointInput],
    *,
    mode: OpenLearningMode = "verifiable_textbook",
    has_verifiable_reference: bool = True,
    reasonable_disagreement: bool = False,
    substantive_answer: bool = True,
) -> L1EvaluationResult:
    """Evaluate L1 rubric points while strictly enforcing D06 invariants.

    Invariants:
    - Exploratory open mode does not impose rubric grading or mark reasonable
      engineering disagreements wrong.
    - ``"omitted"`` is NEVER treated as ``"contradicted"`` (``counts_as_error=False``).
    - Verbatim quote alone (``quote_only=True``) or keyword-only matching
      (``keyword_only=True``) cannot certify ``"covered"`` understanding.
    - Missing or ungrounded reference stays ``"unknown"`` and sets
      ``durable_diagnostic_allowed=False``.
    """
    notes: list[str] = []

    if mode == "exploratory_open":
        evaluated = tuple(
            EvaluatedRubricPoint(
                point_id=p.point_id,
                label=p.label,
                status="unknown",
                source_ref=p.source_ref,
                downgraded_reason=(
                    "reasonable_disagreement_not_error"
                    if reasonable_disagreement
                    else "exploratory_mode_no_forced_rubric"
                ),
                counts_as_error=False,
                counts_as_understood=False,
            )
            for p in points
        )
        notes.append("exploratory_mode_no_forced_rubric")
        if reasonable_disagreement:
            notes.append("reasonable_disagreement_preserved")
        return L1EvaluationResult(
            mode=mode,
            points=evaluated,
            overall_outcome="unknown",
            durable_diagnostic_allowed=False,
            covered_point_ids=(),
            omitted_point_ids=(),
            contradicted_point_ids=(),
            unknown_point_ids=tuple(p.point_id for p in evaluated),
            next_focus_point_ids=(),
            notes=tuple(notes),
            does_not_alter_l2_or_fsrs=True,
        )

    evaluated_list: list[EvaluatedRubricPoint] = []
    grounded_count = 0
    has_learner_evidence = False

    for point in points:
        if not has_verifiable_reference or not point.has_source_grounding:
            evaluated_list.append(
                EvaluatedRubricPoint(
                    point_id=point.point_id,
                    label=point.label,
                    status="unknown",
                    source_ref=point.source_ref,
                    downgraded_reason="missing_source_grounding",
                    counts_as_error=False,
                    counts_as_understood=False,
                )
            )
            continue

        grounded_count += 1
        status: RubricPointStatus = point.raw_status
        downgraded_reason: str | None = None

        if status == "covered" and point.quote_only:
            status = "partial"
            downgraded_reason = "quote_only_cannot_prove_understanding"
        elif status == "covered" and point.keyword_only:
            status = "partial"
            downgraded_reason = "keyword_only_cannot_prove_understanding"
        elif status in ("covered", "partial", "contradicted"):
            if not substantive_answer or point.quote_only or point.keyword_only:
                status = "unknown"
                downgraded_reason = "insufficient_learner_evidence"
            else:
                has_learner_evidence = True

        # Strict invariant: omitted != contradicted.
        counts_as_error = status == "contradicted"
        counts_as_understood = status == "covered"

        evaluated_list.append(
            EvaluatedRubricPoint(
                point_id=point.point_id,
                label=point.label,
                status=status,
                source_ref=point.source_ref,
                downgraded_reason=downgraded_reason,
                counts_as_error=counts_as_error,
                counts_as_understood=counts_as_understood,
            )
        )

    covered = tuple(p.point_id for p in evaluated_list if p.status == "covered")
    partial = tuple(p.point_id for p in evaluated_list if p.status == "partial")
    contradicted = tuple(p.point_id for p in evaluated_list if p.status == "contradicted")
    omitted = tuple(p.point_id for p in evaluated_list if p.status == "omitted")
    unknown = tuple(p.point_id for p in evaluated_list if p.status == "unknown")

    if not has_verifiable_reference or grounded_count == 0:
        notes.append("ungrounded_reference_no_durable_diagnosis")
        return L1EvaluationResult(
            mode=mode,
            points=tuple(evaluated_list),
            overall_outcome="unknown",
            durable_diagnostic_allowed=False,
            covered_point_ids=covered,
            omitted_point_ids=omitted,
            contradicted_point_ids=contradicted,
            unknown_point_ids=unknown,
            next_focus_point_ids=(),
            notes=tuple(notes),
            does_not_alter_l2_or_fsrs=True,
        )

    if contradicted:
        overall: OpenOutcome = "contradicted"
        durable_allowed = True
        next_focus = contradicted
    elif len(covered) == grounded_count:
        overall = "covered"
        durable_allowed = True
        next_focus = ()
    elif covered or partial:
        overall = "partial"
        durable_allowed = True
        next_focus = partial + omitted
    elif omitted:
        # All grounded points omitted: no contradiction, no durable error diagnosis.
        overall = "unknown"
        durable_allowed = False
        next_focus = omitted
        notes.append("omitted_only_not_contradicted")
    else:
        overall = "unknown"
        durable_allowed = False
        next_focus = ()
        notes.append("all_points_unknown_no_durable_diagnosis")

    return L1EvaluationResult(
        mode=mode,
        points=tuple(evaluated_list),
        overall_outcome=overall,
        durable_diagnostic_allowed=durable_allowed and has_learner_evidence,
        covered_point_ids=covered,
        omitted_point_ids=omitted,
        contradicted_point_ids=contradicted,
        unknown_point_ids=unknown,
        next_focus_point_ids=next_focus,
        notes=tuple(notes),
        does_not_alter_l2_or_fsrs=True,
    )


# ---------------------------------------------------------------------------
# 3. L1.5 Deep Understanding Evidence & L1.5 <-> L2 Orthogonality
# ---------------------------------------------------------------------------

UnderstandingFacet = Literal["mechanism", "conditions", "counterexample", "tradeoff"]
ALL_UNDERSTANDING_FACETS: tuple[UnderstandingFacet, ...] = (
    "mechanism",
    "conditions",
    "counterexample",
    "tradeoff",
)
AttributionSource = Literal["learner", "model", "unknown"]
HintExposure = Literal["none", "light", "heavy", "solution_revealed", "unknown"]
FacetVerdict = Literal["covered", "partial", "contradicted", "unknown"]


@dataclass(frozen=True)
class FacetObservation:
    """One timestamped, attributed observation of an L1.5 understanding facet."""

    facet: UnderstandingFacet
    verdict: FacetVerdict
    attributed_to: AttributionSource
    event_id: str
    turn_seq: int
    observed_at: datetime
    hint_exposure: HintExposure = "unknown"
    criterion_version: str = "v1"
    quote_only: bool = False
    revoked: bool = False
    attempt_id: str | None = None


@dataclass(frozen=True)
class FacetProvenance:
    """Per-facet lineage retained across turns and days."""

    facet: UnderstandingFacet
    verdict: FacetVerdict
    event_id: str
    turn_seq: int
    observed_at: datetime
    hint_exposure: HintExposure
    criterion_version: str
    unassisted: bool
    delayed_explanation_24h: bool = False


@dataclass(frozen=True)
class L15FacetSummary:
    """Cross-turn/cross-day L1.5 summary strictly crediting learner reasoning only."""

    covered_facets: dict[UnderstandingFacet, FacetProvenance]
    partial_facets: dict[UnderstandingFacet, FacetProvenance]
    contradicted_facets: dict[UnderstandingFacet, FacetProvenance]
    uncovered_facets: tuple[UnderstandingFacet, ...]
    ignored_model_attributed_count: int
    delayed_explanation_24h: bool
    delayed_facets: tuple[UnderstandingFacet, ...]
    has_unassisted_explanation: bool
    all_assisted_only: bool
    does_not_alter_l2_or_fsrs: bool = True


def aggregate_l15_facets(
    observations: Sequence[FacetObservation],
    *,
    required_facets: Sequence[UnderstandingFacet] = ALL_UNDERSTANDING_FACETS,
) -> L15FacetSummary:
    """Aggregate learner-attributed L1.5 facets across turns and days.

    Strict rules:
    - ONLY ``attributed_to == "learner"`` counts; ``attributed_to == "model"``
      is NEVER credited to the learner.
    - Revoked observations are excluded.
    - Chronological order uses ``(turn_seq, observed_at, event_id)``.
    - ``delayed_explanation_24h`` triggers only when the learner re-explains a
      facet unassisted (``hint_exposure == "none"``, ``quote_only=False``,
      ``verdict == "covered"``) at least 24 hours after an earlier learner
      explanation of that facet.
    """
    # Track revoked keys first so a later revocation update cancels an earlier copy.
    revoked_keys: set[tuple[str, UnderstandingFacet]] = set()
    for obs in observations:
        if obs.revoked:
            revoked_keys.add((obs.attempt_id or obs.event_id, obs.facet))

    deduped: dict[tuple[str, UnderstandingFacet], FacetObservation] = {}
    ignored_model_count = 0

    for obs in observations:
        key = (obs.attempt_id or obs.event_id, obs.facet)
        if obs.revoked or key in revoked_keys:
            continue
        if obs.attributed_to == "model":
            ignored_model_count += 1
            continue
        if obs.attributed_to != "learner":
            continue
        existing = deduped.get(key)
        if existing is None or (obs.turn_seq, to_utc(obs.observed_at)) >= (
            existing.turn_seq,
            to_utc(existing.observed_at),
        ):
            deduped[key] = obs

    per_facet: dict[UnderstandingFacet, list[FacetObservation]] = {}
    for obs in deduped.values():
        per_facet.setdefault(obs.facet, []).append(obs)

    covered_facets: dict[UnderstandingFacet, FacetProvenance] = {}
    partial_facets: dict[UnderstandingFacet, FacetProvenance] = {}
    contradicted_facets: dict[UnderstandingFacet, FacetProvenance] = {}
    delayed_facets: list[UnderstandingFacet] = []

    for facet, items in per_facet.items():
        items.sort(key=lambda o: (o.turn_seq, to_utc(o.observed_at), o.event_id))
        earliest_explanation_at: datetime | None = None
        facet_delayed_24h = False

        latest_eff_verdict: FacetVerdict = "unknown"
        latest_obs = items[-1]

        for obs in items:
            eff_verdict: FacetVerdict = obs.verdict
            if eff_verdict == "covered" and obs.quote_only:
                eff_verdict = "partial"
            obs_utc = to_utc(obs.observed_at)
            if eff_verdict in ("covered", "partial"):
                if earliest_explanation_at is None:
                    earliest_explanation_at = obs_utc
                elif (
                    eff_verdict == "covered"
                    and obs.hint_exposure == "none"
                    and not obs.quote_only
                    and (obs_utc - earliest_explanation_at) >= timedelta(hours=24)
                ):
                    facet_delayed_24h = True
            latest_eff_verdict = eff_verdict
            latest_obs = obs

        # Delayed explanation only stands if the latest chronological state is covered.
        is_delayed_now = facet_delayed_24h and latest_eff_verdict == "covered"
        provenance = FacetProvenance(
            facet=facet,
            verdict=latest_eff_verdict,
            event_id=latest_obs.event_id,
            turn_seq=latest_obs.turn_seq,
            observed_at=to_utc(latest_obs.observed_at),
            hint_exposure=latest_obs.hint_exposure,
            criterion_version=latest_obs.criterion_version,
            unassisted=(latest_obs.hint_exposure == "none" and not latest_obs.quote_only),
            delayed_explanation_24h=is_delayed_now,
        )

        if latest_eff_verdict == "covered":
            covered_facets[facet] = provenance
            if is_delayed_now:
                delayed_facets.append(facet)
        elif latest_eff_verdict == "partial":
            partial_facets[facet] = provenance
        elif latest_eff_verdict == "contradicted":
            contradicted_facets[facet] = provenance

    uncovered = tuple(f for f in required_facets if f not in covered_facets)
    explained_provenances = list(covered_facets.values()) + list(partial_facets.values())
    has_unassisted = any(p.unassisted and p.verdict == "covered" for p in covered_facets.values())
    all_assisted = bool(explained_provenances) and all(
        p.hint_exposure in ("light", "heavy", "solution_revealed")
        for p in explained_provenances
    )

    return L15FacetSummary(
        covered_facets=covered_facets,
        partial_facets=partial_facets,
        contradicted_facets=contradicted_facets,
        uncovered_facets=uncovered,
        ignored_model_attributed_count=ignored_model_count,
        delayed_explanation_24h=bool(delayed_facets),
        delayed_facets=tuple(delayed_facets),
        has_unassisted_explanation=has_unassisted,
        all_assisted_only=all_assisted,
        does_not_alter_l2_or_fsrs=True,
    )


OrthogonalProfile = Literal[
    "answer_correct_reasoning_wrong",
    "explained_without_independent_practice",
    "assisted_restatement",
    "independent_practice_without_explanation",
    "aligned_verified_and_explained",
    "insufficient_evidence",
]


@dataclass(frozen=True)
class OrthogonalAssessment:
    """Explicit model of the 4+ orthogonal L1.5 <-> L2 combinations."""

    profile: OrthogonalProfile
    l2_independent_passed: bool | None
    l15_explained_unassisted: bool
    l15_has_reasoning_contradiction: bool
    can_grant_l2_pass: bool
    can_alter_fsrs: bool
    recommended_next_focus: str
    does_not_alter_l2_or_fsrs: bool = True


def assess_l15_l2_orthogonality(
    summary: L15FacetSummary,
    *,
    l2_verified_passed: bool | None = None,
    answer_matched: bool = False,
) -> OrthogonalAssessment:
    """Classify the orthogonal relationship between L1.5 reasoning and L2 performance.

    Explicitly handles all 4 spec combinations without letting L1.5 grant or revoke
    L2 passes or mutate FSRS schedules:
    1. Right answer but wrong reason -> ``answer_correct_reasoning_wrong``
    2. Clear explanation without independent practice -> ``explained_without_independent_practice``
    3. Assisted/hinted restatement -> ``assisted_restatement``
    4. Independent practice without oral explanation -> ``independent_practice_without_explanation``
    """
    has_contradiction = bool(summary.contradicted_facets)
    explained_unassisted = summary.has_unassisted_explanation and not has_contradiction

    # (1) Right answer (verified L2 or matched answer) but reasoning is contradicted.
    if (l2_verified_passed is True or answer_matched) and has_contradiction:
        return OrthogonalAssessment(
            profile="answer_correct_reasoning_wrong",
            l2_independent_passed=l2_verified_passed,
            l15_explained_unassisted=False,
            l15_has_reasoning_contradiction=True,
            can_grant_l2_pass=False,
            can_alter_fsrs=False,
            recommended_next_focus="contrast_reasoning_gap_without_revoking_l2",
            does_not_alter_l2_or_fsrs=True,
        )

    # (4) Independent L2 pass without any oral explanation yet.
    if l2_verified_passed is True and not summary.covered_facets and not summary.partial_facets:
        return OrthogonalAssessment(
            profile="independent_practice_without_explanation",
            l2_independent_passed=True,
            l15_explained_unassisted=False,
            l15_has_reasoning_contradiction=False,
            can_grant_l2_pass=False,
            can_alter_fsrs=False,
            recommended_next_focus="optional_explain_conditions_or_transfer",
            does_not_alter_l2_or_fsrs=True,
        )

    # Both verified independent pass and unassisted L1.5 coverage.
    if l2_verified_passed is True and explained_unassisted:
        return OrthogonalAssessment(
            profile="aligned_verified_and_explained",
            l2_independent_passed=True,
            l15_explained_unassisted=True,
            l15_has_reasoning_contradiction=False,
            can_grant_l2_pass=False,
            can_alter_fsrs=False,
            recommended_next_focus="spaced_transfer",
            does_not_alter_l2_or_fsrs=True,
        )

    # (3) Assisted / hinted restatement only (cannot certify independent understanding).
    if summary.all_assisted_only and l2_verified_passed is not True:
        return OrthogonalAssessment(
            profile="assisted_restatement",
            l2_independent_passed=l2_verified_passed,
            l15_explained_unassisted=False,
            l15_has_reasoning_contradiction=has_contradiction,
            can_grant_l2_pass=False,
            can_alter_fsrs=False,
            recommended_next_focus="fade_hints_for_unassisted_recheck",
            does_not_alter_l2_or_fsrs=True,
        )

    # (2) Clear unassisted explanation without independent practice yet.
    if explained_unassisted and l2_verified_passed is not True:
        return OrthogonalAssessment(
            profile="explained_without_independent_practice",
            l2_independent_passed=l2_verified_passed,
            l15_explained_unassisted=True,
            l15_has_reasoning_contradiction=False,
            can_grant_l2_pass=False,
            can_alter_fsrs=False,
            recommended_next_focus="schedule_independent_application",
            does_not_alter_l2_or_fsrs=True,
        )

    return OrthogonalAssessment(
        profile="insufficient_evidence",
        l2_independent_passed=l2_verified_passed,
        l15_explained_unassisted=explained_unassisted,
        l15_has_reasoning_contradiction=has_contradiction,
        can_grant_l2_pass=False,
        can_alter_fsrs=False,
        recommended_next_focus="collect_grounded_output",
        does_not_alter_l2_or_fsrs=True,
    )


# ---------------------------------------------------------------------------
# 4. Async Chronological Watermark Merge & Open Teaching Signal (D07)
# ---------------------------------------------------------------------------

EvidenceSourceType = Literal["l1_open", "l2_verified"]


@dataclass(frozen=True)
class OpenEvidenceRecord:
    """Canonical open or verified evidence event for chronological watermark merging."""

    attempt_id: str
    turn_seq: int
    observed_at: datetime
    evaluated_at: datetime
    criterion_version: str
    concept_id: int | str
    scope_key: str
    revoked: bool = False
    outcome: OpenOutcome = "unknown"
    facets: tuple[FacetObservation, ...] = ()
    hint_exposure: HintExposure = "unknown"
    source_type: EvidenceSourceType = "l1_open"
    misconception_key: str | None = None
    covered_points: tuple[str, ...] = ()
    omitted_points: tuple[str, ...] = ()
    l2_passed: bool | None = None


@dataclass(frozen=True)
class MergedEvidenceState:
    """Chronologically merged evidence state ordered by ``(turn_seq, observed_at)``."""

    active_records: tuple[OpenEvidenceRecord, ...]
    history_only_late_attempt_ids: tuple[str, ...]
    revoked_attempt_ids: tuple[str, ...]
    deduped_count: int
    watermark_turn_seq: int | None
    watermark_observed_at: datetime | None
    latest_l1_record: OpenEvidenceRecord | None
    latest_l2_record: OpenEvidenceRecord | None
    authoritative_l2_outcome: OpenOutcome | None
    needs_clarification: bool
    l15_summary: L15FacetSummary
    does_not_alter_l2_or_fsrs: bool = True


def _effective_l2_outcome(record: OpenEvidenceRecord) -> OpenOutcome:
    if record.l2_passed is True:
        return "covered"
    if record.l2_passed is False:
        return "contradicted"
    return record.outcome


def merge_evidence_events(
    records: Sequence[OpenEvidenceRecord],
    *,
    concept_id: int | str | None = None,
    scope_key: str | None = None,
) -> MergedEvidenceState:
    """Deduplicate, exclude revoked, and merge async evidence strictly by ``(turn_seq, observed_at)``.

    Guarantees (D07):
    - Idempotent deduplication by ``attempt_id`` (revocation always wins on replay).
    - ``evaluated_at`` NEVER overrides ``(turn_seq, observed_at)``; late-arriving
      older Turn-1 evaluations are kept in history only (``history_only_late_attempt_ids``)
      and never overwrite newer Turn-2 learner self-corrections.
    - L2 verified results are preserved untouched on conflict with L1, flagging
      ``needs_clarification = True``.
    """
    scoped = [
        r
        for r in records
        if (concept_id is None or r.concept_id == concept_id)
        and (scope_key is None or r.scope_key == scope_key)
    ]

    revoked_ids: set[str] = {r.attempt_id for r in scoped if r.revoked}
    by_attempt: dict[str, OpenEvidenceRecord] = {}
    deduped_count = 0

    for rec in scoped:
        if rec.attempt_id in revoked_ids:
            continue
        existing = by_attempt.get(rec.attempt_id)
        if existing is None:
            by_attempt[rec.attempt_id] = rec
        else:
            deduped_count += 1
            # Prefer newer evaluation metadata for the exact same attempt while keeping chronological truth.
            if (to_utc(rec.evaluated_at), rec.criterion_version) >= (
                to_utc(existing.evaluated_at),
                existing.criterion_version,
            ):
                by_attempt[rec.attempt_id] = rec

    # Sort strictly by (turn_seq, observed_at, attempt_id) — NEVER evaluated_at!
    ordered = sorted(
        by_attempt.values(),
        key=lambda r: (r.turn_seq, to_utc(r.observed_at), r.attempt_id),
    )

    # Identify late-arriving async records whose evaluation finished AFTER a newer turn
    # had already been evaluated: these stay history-only and cannot overwrite newer state.
    late_ids: list[str] = []
    for idx, rec in enumerate(ordered):
        rec_eval = to_utc(rec.evaluated_at)
        for newer in ordered[idx + 1 :]:
            if rec_eval > to_utc(newer.evaluated_at):
                late_ids.append(rec.attempt_id)
                break

    l1_records = [r for r in ordered if r.source_type == "l1_open"]
    l2_records = [r for r in ordered if r.source_type == "l2_verified"]
    latest_l1 = l1_records[-1] if l1_records else None
    latest_l2 = l2_records[-1] if l2_records else None
    auth_l2_outcome = _effective_l2_outcome(latest_l2) if latest_l2 is not None else None

    # Conflict detection between authoritative L2 and L1 open evidence.
    needs_clarification = False
    if latest_l2 is not None and latest_l1 is not None:
        if auth_l2_outcome == "covered" and latest_l1.outcome == "contradicted":
            needs_clarification = True
        elif auth_l2_outcome == "contradicted" and latest_l1.outcome == "covered":
            needs_clarification = True

    all_facets: list[FacetObservation] = []
    for rec in ordered:
        all_facets.extend(rec.facets)
    l15_summary = aggregate_l15_facets(all_facets)

    watermark_turn = ordered[-1].turn_seq if ordered else None
    watermark_obs = to_utc(ordered[-1].observed_at) if ordered else None

    return MergedEvidenceState(
        active_records=tuple(ordered),
        history_only_late_attempt_ids=tuple(late_ids),
        revoked_attempt_ids=tuple(sorted(revoked_ids)),
        deduped_count=deduped_count,
        watermark_turn_seq=watermark_turn,
        watermark_observed_at=watermark_obs,
        latest_l1_record=latest_l1,
        latest_l2_record=latest_l2,
        authoritative_l2_outcome=auth_l2_outcome,
        needs_clarification=needs_clarification,
        l15_summary=l15_summary,
        does_not_alter_l2_or_fsrs=True,
    )


@dataclass(frozen=True)
class OpenTeachingSignal:
    """Next teaching-move recommendation derived from recent scoped L1/L1.5/L2 facts."""

    recommended_move: str
    reason: str
    allow_questions: int
    consecutive_contradictions: int
    last_hint_exposure: HintExposure
    basis_attempt_ids: tuple[str, ...]
    needs_clarification: bool
    preserves_l2_result: bool
    shift_to_uncovered_boundary: bool
    target_uncovered_points: tuple[str, ...]
    target_uncovered_facets: tuple[UnderstandingFacet, ...]
    reduce_hint_trial: bool
    can_claim_independent: bool
    merged_state: MergedEvidenceState
    does_not_alter_l2_or_fsrs: bool = True


def derive_open_teaching_signal(
    records: Sequence[OpenEvidenceRecord],
    *,
    now: datetime,
    concept_id: int | str | None = None,
    scope_key: str | None = None,
    window_days: int = 14,
) -> OpenTeachingSignal:
    """Derive next teaching move from scoped evidence within ``window_days``.

    Progression (D06, D07):
    - No usable evidence -> ``worked_example``
    - 1 consecutive contradiction -> ``contrastive_examples``
    - >= 2 consecutive same-concept contradictions -> ``prerequisite_probe``
    - Clear coverage -> resets streak and shifts to uncovered boundary/condition
      (``fade_support`` or ``spaced_transfer`` when all core facets are covered)
    - L2 verified pass -> resets streak; L2 conflict preserves L2 and flags
      ``needs_clarification = True``
    """
    now_utc = to_utc(now)
    window_start = now_utc - timedelta(days=max(1, int(window_days)))
    windowed = [
        r
        for r in records
        if window_start <= to_utc(r.observed_at) <= now_utc
    ]
    merged = merge_evidence_events(windowed, concept_id=concept_id, scope_key=scope_key)
    active = merged.active_records

    # Calculate consecutive contradiction streak from the newest chronological end.
    consecutive_contradictions = 0
    for rec in reversed(active):
        eff = _effective_l2_outcome(rec) if rec.source_type == "l2_verified" else rec.outcome
        if eff == "unknown":
            continue
        if eff == "covered":
            break
        if eff == "partial":
            break
        if eff == "contradicted":
            consecutive_contradictions += 1

    basis_ids = tuple(r.attempt_id for r in active[-3:])
    latest_any = active[-1] if active else None
    last_hint: HintExposure = latest_any.hint_exposure if latest_any is not None else "unknown"
    reduce_hint_trial = last_hint == "unknown" and latest_any is not None

    # L1 vs L2 conflict: preserve L2 formal result, seek one clarification without overwriting L2.
    if merged.needs_clarification and merged.latest_l2_record is not None:
        l2_outcome = merged.authoritative_l2_outcome
        if l2_outcome == "covered":
            return OpenTeachingSignal(
                recommended_move="contrastive_examples",
                reason="l1_l2_conflict_preserve_l2_pass_and_clarify",
                allow_questions=1,
                consecutive_contradictions=consecutive_contradictions,
                last_hint_exposure=last_hint,
                basis_attempt_ids=basis_ids,
                needs_clarification=True,
                preserves_l2_result=True,
                shift_to_uncovered_boundary=False,
                target_uncovered_points=(),
                target_uncovered_facets=merged.l15_summary.uncovered_facets,
                reduce_hint_trial=False,
                can_claim_independent=True,  # From authoritative L2 pass, never from L1.
                merged_state=merged,
                does_not_alter_l2_or_fsrs=True,
            )
        return OpenTeachingSignal(
            recommended_move="contrastive_examples",
            reason="l1_l2_conflict_preserve_l2_failure_and_clarify",
            allow_questions=1,
            consecutive_contradictions=max(1, consecutive_contradictions),
            last_hint_exposure=last_hint,
            basis_attempt_ids=basis_ids,
            needs_clarification=True,
            preserves_l2_result=True,
            shift_to_uncovered_boundary=False,
            target_uncovered_points=(),
            target_uncovered_facets=merged.l15_summary.uncovered_facets,
            reduce_hint_trial=False,
            can_claim_independent=False,
            merged_state=merged,
            does_not_alter_l2_or_fsrs=True,
        )

    # Filter to substantive records (ignoring purely unknown/ungrounded records).
    substantive = [
        r
        for r in active
        if (_effective_l2_outcome(r) if r.source_type == "l2_verified" else r.outcome) != "unknown"
    ]
    if not substantive:
        return OpenTeachingSignal(
            recommended_move="worked_example",
            reason="no_usable_open_evidence",
            allow_questions=1,
            consecutive_contradictions=0,
            last_hint_exposure=last_hint,
            basis_attempt_ids=(),
            needs_clarification=False,
            preserves_l2_result=merged.latest_l2_record is not None,
            shift_to_uncovered_boundary=False,
            target_uncovered_points=(),
            target_uncovered_facets=merged.l15_summary.uncovered_facets,
            reduce_hint_trial=False,
            can_claim_independent=False,
            merged_state=merged,
            does_not_alter_l2_or_fsrs=True,
        )

    latest_sub = substantive[-1]
    latest_eff = (
        _effective_l2_outcome(latest_sub)
        if latest_sub.source_type == "l2_verified"
        else latest_sub.outcome
    )

    if consecutive_contradictions >= 2:
        return OpenTeachingSignal(
            recommended_move="prerequisite_probe",
            reason="repeated_same_concept_contradictions",
            allow_questions=1,
            consecutive_contradictions=consecutive_contradictions,
            last_hint_exposure=last_hint,
            basis_attempt_ids=basis_ids,
            needs_clarification=False,
            preserves_l2_result=merged.latest_l2_record is not None,
            shift_to_uncovered_boundary=False,
            target_uncovered_points=(),
            target_uncovered_facets=merged.l15_summary.uncovered_facets,
            reduce_hint_trial=False,
            can_claim_independent=False,
            merged_state=merged,
            does_not_alter_l2_or_fsrs=True,
        )

    if consecutive_contradictions == 1:
        return OpenTeachingSignal(
            recommended_move="contrastive_examples",
            reason="single_contradiction_contrast",
            allow_questions=1,
            consecutive_contradictions=1,
            last_hint_exposure=last_hint,
            basis_attempt_ids=basis_ids,
            needs_clarification=False,
            preserves_l2_result=merged.latest_l2_record is not None,
            shift_to_uncovered_boundary=False,
            target_uncovered_points=(),
            target_uncovered_facets=merged.l15_summary.uncovered_facets,
            reduce_hint_trial=False,
            can_claim_independent=False,
            merged_state=merged,
            does_not_alter_l2_or_fsrs=True,
        )

    if latest_eff == "covered":
        uncovered_points = latest_sub.omitted_points
        uncovered_facets = merged.l15_summary.uncovered_facets
        has_uncovered_boundary = bool(uncovered_points) or bool(uncovered_facets)
        next_move = "fade_support" if has_uncovered_boundary else "spaced_transfer"
        can_claim_indep = (
            latest_sub.source_type == "l2_verified" and latest_sub.hint_exposure == "none"
        )
        return OpenTeachingSignal(
            recommended_move=next_move,
            reason=(
                "core_covered_shift_to_uncovered_boundary"
                if has_uncovered_boundary
                else "core_and_boundaries_covered_transfer"
            ),
            allow_questions=1,
            consecutive_contradictions=0,
            last_hint_exposure=last_hint,
            basis_attempt_ids=basis_ids,
            needs_clarification=False,
            preserves_l2_result=merged.latest_l2_record is not None,
            shift_to_uncovered_boundary=has_uncovered_boundary,
            target_uncovered_points=uncovered_points,
            target_uncovered_facets=uncovered_facets,
            reduce_hint_trial=reduce_hint_trial,
            can_claim_independent=can_claim_indep,
            merged_state=merged,
            does_not_alter_l2_or_fsrs=True,
        )

    # Partial coverage -> provide minimal skeleton (fade_support) focusing on omitted points/facets.
    return OpenTeachingSignal(
        recommended_move="fade_support",
        reason="partial_coverage_provide_skeleton",
        allow_questions=1,
        consecutive_contradictions=0,
        last_hint_exposure=last_hint,
        basis_attempt_ids=basis_ids,
        needs_clarification=False,
        preserves_l2_result=merged.latest_l2_record is not None,
        shift_to_uncovered_boundary=bool(latest_sub.omitted_points or merged.l15_summary.uncovered_facets),
        target_uncovered_points=latest_sub.omitted_points,
        target_uncovered_facets=merged.l15_summary.uncovered_facets,
        reduce_hint_trial=reduce_hint_trial,
        can_claim_independent=False,
        merged_state=merged,
        does_not_alter_l2_or_fsrs=True,
    )


# ---------------------------------------------------------------------------
# 5. Wrong-Question Progress Derivation & Metrics (D08)
# ---------------------------------------------------------------------------

ConsolidationStage = Literal[
    "unpracticed",
    "practiced",
    "consolidating",
    "awaiting_verification",
    "verified_passed",
    "needs_recheck",
]


@dataclass(frozen=True)
class WrongQuestionProgressInput:
    """Inputs for deriving non-conflated wrong-question progress (D08)."""

    wrong_question_id: int | str
    practice_count: int = 0
    l1_improved: bool = False
    l1_latest_outcome: OpenOutcome | None = None
    l1_recent_explained_steps: bool = False
    manual_status: str | None = None
    manual_source: str | None = None
    verified_attempts: int = 0
    verified_pass_count: int = 0
    latest_verified_outcome: Literal["passed", "failed", "none"] = "none"
    revoked: bool = False


@dataclass(frozen=True)
class WrongQuestionProgress:
    """Derived wrong-question progress separating practice, L1, manual mark, and L2 verification."""

    wrong_question_id: int | str
    practice_count: int
    consolidation_stage: ConsolidationStage
    manual_status: str | None
    manual_source: str | None
    verified_attempts: int
    verified_pass_count: int
    latest_verified_outcome: Literal["passed", "failed", "none"]
    summary_sentence: str
    revoked: bool = False
    manual_status_is_not_verification: bool = True


def derive_wrong_question_progress(inp: WrongQuestionProgressInput) -> WrongQuestionProgress:
    """Derive wrong-question consolidation stage & honest summary sentence.

    Guarantees (D08):
    - Practice count, L1 consolidation, manual mark, and L2 verified counts stay distinct.
    - Manual marking (``manual_status == "mastered"``) NEVER fabricates verification.
    - Recent verified failure sets ``"needs_recheck"`` WITHOUT erasing historical
      ``verified_pass_count``.
    """
    practice_count = max(0, int(inp.practice_count))
    verified_pass_count = max(0, int(inp.verified_pass_count))
    verified_attempts = max(int(inp.verified_attempts), verified_pass_count)
    latest_verified = inp.latest_verified_outcome

    # If no active verified attempts exist (e.g., after revocation), verified status resets cleanly.
    if verified_attempts == 0:
        verified_pass_count = 0
        latest_verified = "none"

    if latest_verified == "failed":
        stage: ConsolidationStage = "needs_recheck"
    elif latest_verified == "passed" and verified_pass_count > 0:
        stage = "verified_passed"
    elif inp.l1_recent_explained_steps or inp.l1_latest_outcome == "covered":
        stage = "awaiting_verification"
    elif inp.l1_improved or inp.l1_latest_outcome == "partial":
        stage = "consolidating"
    elif practice_count > 0:
        stage = "practiced"
    else:
        stage = "unpracticed"

    if stage == "unpracticed":
        summary = "尚未练习"
    elif stage == "practiced":
        summary = f"已练习 {practice_count} 次"
    elif stage == "consolidating":
        if practice_count > 0:
            summary = f"复习过 {practice_count} 次，正在巩固中，待独立验证"
        else:
            summary = "正在巩固中，待独立验证"
    elif stage == "awaiting_verification":
        if practice_count > 0:
            summary = f"复习过 {practice_count} 次，最近能解释关键步骤，待独立验证"
        else:
            summary = "最近能解释关键步骤，待独立验证"
    elif stage == "verified_passed":
        if practice_count > 0:
            summary = f"复习过 {practice_count} 次，本次独立通过（累计独立通过 {verified_pass_count} 次）"
        else:
            summary = f"本次独立通过（累计独立通过 {verified_pass_count} 次）"
    else:  # needs_recheck
        prefix = f"复习过 {practice_count} 次，" if practice_count > 0 else ""
        if verified_pass_count > 0:
            summary = f"{prefix}历史独立通过 {verified_pass_count} 次，最近核验未通过，后续需复核"
        else:
            summary = f"{prefix}最近核验未通过，后续需复核"

    return WrongQuestionProgress(
        wrong_question_id=inp.wrong_question_id,
        practice_count=practice_count,
        consolidation_stage=stage,
        manual_status=inp.manual_status,
        manual_source=inp.manual_source,
        verified_attempts=verified_attempts,
        verified_pass_count=verified_pass_count,
        latest_verified_outcome=latest_verified,
        summary_sentence=summary,
        revoked=inp.revoked,
        manual_status_is_not_verification=True,
    )


@dataclass(frozen=True)
class WrongQuestionMetrics:
    """Scope/account wrong-question rates with explicit unknown (``None``) on zero denominator."""

    active_count: int
    revoked_count: int
    legacy_marked_count: int
    practiced_count: int
    verified_count: int
    latest_verified_pass_count: int
    legacy_marked_rate: float | None
    practiced_rate: float | None
    verified_coverage_rate: float | None
    latest_verified_pass_rate: float | None
    metric_version: str = "wrong-question-metrics-v1.2"


def _pct_or_none(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator * 100, 1)


def compute_wrong_question_metrics(
    items: Sequence[WrongQuestionProgressInput | WrongQuestionProgress],
) -> WrongQuestionMetrics:
    """Compute non-conflated wrong-question metrics for a scope or account (D08).

    - ``legacy_marked_rate``: fraction of active items with ``manual_status == "mastered"``
    - ``practiced_rate``: fraction of active items with ``practice_count > 0``
    - ``verified_coverage_rate``: fraction of active items with ``verified_attempts > 0``
    - ``latest_verified_pass_rate``: fraction of *verified* active items whose latest
      verified outcome is ``"passed"``
    - Zero denominators ALWAYS return ``None`` (unknown) — NEVER ``100.0``!
    """
    derived = [
        item if isinstance(item, WrongQuestionProgress) else derive_wrong_question_progress(item)
        for item in items
    ]
    revoked_count = sum(1 for item in derived if item.revoked)
    active = [item for item in derived if not item.revoked]

    active_count = len(active)
    legacy_marked_count = sum(1 for item in active if item.manual_status == "mastered")
    practiced_count = sum(1 for item in active if item.practice_count > 0)
    verified_items = [item for item in active if item.verified_attempts > 0]
    verified_count = len(verified_items)
    latest_verified_pass_count = sum(
        1 for item in verified_items if item.latest_verified_outcome == "passed"
    )

    return WrongQuestionMetrics(
        active_count=active_count,
        revoked_count=revoked_count,
        legacy_marked_count=legacy_marked_count,
        practiced_count=practiced_count,
        verified_count=verified_count,
        latest_verified_pass_count=latest_verified_pass_count,
        legacy_marked_rate=_pct_or_none(legacy_marked_count, active_count),
        practiced_rate=_pct_or_none(practiced_count, active_count),
        verified_coverage_rate=_pct_or_none(verified_count, active_count),
        latest_verified_pass_rate=_pct_or_none(latest_verified_pass_count, verified_count),
    )


# ---------------------------------------------------------------------------
# 6. Review Triage (G5 / B)
# ---------------------------------------------------------------------------

ReviewTriageOutcome = Literal["normal", "keep_review_assisted", "repair"]


@dataclass(frozen=True)
class ReviewTriageEvent:
    """One scoped review or explanation attempt evaluated for review triage."""

    attempt_id: str
    observed_at: datetime
    concept_id: int | str
    scope_key: str
    hint_exposure: HintExposure = "unknown"
    recalled_after_light_hint: bool = False
    explained_conditions: bool = False
    mechanism_misconception_key: str | None = None
    explicit_non_understanding: bool = False
    has_corroborating_explanation_evidence: bool = False
    is_silence: bool = False
    is_phrasing_difficulty: bool = False
    is_missing_explanation: bool = False
    repaired_explained_difference: bool = False
    user_corrected_override: bool = False
    revoked: bool = False
    turn_seq: int = 0


@dataclass(frozen=True)
class ReviewTriageDecision:
    """Pure review triage outcome preserving original card, due date, and manual entry."""

    triage: ReviewTriageOutcome
    reason: str
    concept_id: int | str
    scope_key: str
    misconception_key: str | None = None
    basis_attempt_ids: tuple[str, ...] = ()
    preserve_original_card: bool = True
    preserve_due_date: bool = True
    preserve_manual_entry: bool = True
    preserve_formal_retest: bool = True
    no_early_credit: bool = True
    schedule_as_assisted: bool = False
    temporarily_pause_repetitive_flashcards: bool = False
    recommended_repair_move: str | None = None
    expired_to_normal: bool = False


def _resolve_tz(tz_name: str) -> ZoneInfo | type(UTC):
    try:
        return ZoneInfo(tz_name) if tz_name else UTC
    except ZoneInfoNotFoundError:
        return UTC


def classify_review_triage(
    events: Sequence[ReviewTriageEvent],
    *,
    concept_id: int | str,
    scope_key: str,
    now: datetime,
    tz_name: str = "UTC",
) -> ReviewTriageDecision:
    """Classify whether a scoped concept stays in normal review, assisted review, or repair.

    Rules (G5 / B):
    - ``"keep_review_assisted"``: learner recalled and explained conditions after a
      light hint (probable retrieval difficulty; card stays queued and scheduled as assisted).
    - ``"repair"``: >= 2 distinct non-revoked answers expose the SAME stable mechanism
      misconception (with known hint exposure and actual explanation), OR learner
      explicitly states non-understanding with corroborating explanation evidence.
    - NEVER triggers ``"repair"`` on silence, phrasing difficulty, a single slip,
      missing explanation, duplicate event replay, or unknown hint exposure alone.
    - Always preserves original card, due date, manual entry, formal retest, and grants
      no early credit.
    - Returns ``"normal"`` once repaired (learner explains key difference), user overrides,
      triggering evidence is revoked, or the next local calendar day arrives without repair.
    """
    now_utc = to_utc(now)
    tz = _resolve_tz(tz_name)
    now_local_date = now_utc.astimezone(tz).date()

    # 1. Strict concept + scope isolation & ignore future timestamps.
    scoped = [
        e
        for e in events
        if e.concept_id == concept_id
        and e.scope_key == scope_key
        and to_utc(e.observed_at) <= now_utc
    ]

    # 2. Deduplicate by attempt_id; revocation wins on replay.
    revoked_ids = {e.attempt_id for e in scoped if e.revoked}
    by_attempt: dict[str, ReviewTriageEvent] = {}
    for ev in scoped:
        if ev.attempt_id in revoked_ids:
            continue
        if ev.attempt_id not in by_attempt:
            by_attempt[ev.attempt_id] = ev

    ordered = sorted(
        by_attempt.values(),
        key=lambda e: (e.turn_seq, to_utc(e.observed_at), e.attempt_id),
    )

    if not ordered:
        return ReviewTriageDecision(
            triage="normal",
            reason="no_active_triage_evidence",
            concept_id=concept_id,
            scope_key=scope_key,
        )

    # 3. Walk chronologically, resetting accumulated misconception evidence whenever
    #    repair completes or user explicitly overrides.
    misconception_attempts: dict[str, list[ReviewTriageEvent]] = {}
    repair_triggered_at: datetime | None = None
    repair_reason: str | None = None
    repair_misconception_key: str | None = None
    repair_basis: list[str] = []
    last_reset_reason: str | None = None
    latest_assisted_event: ReviewTriageEvent | None = None
    saw_guard_only_reason: str | None = None

    for ev in ordered:
        # Expire any prior-day uncompleted repair before evaluating events on a newer local day.
        if repair_triggered_at is not None:
            ev_local_date = to_utc(ev.observed_at).astimezone(tz).date()
            if repair_triggered_at.astimezone(tz).date() < ev_local_date:
                misconception_attempts.clear()
                repair_triggered_at = None
                repair_reason = None
                repair_misconception_key = None
                repair_basis = []
                latest_assisted_event = None
                last_reset_reason = "repair_expired_next_local_day"

        # Repair completion or explicit user correction returns immediately to normal
        # and clears prior accumulated triggers.
        if ev.repaired_explained_difference:
            misconception_attempts.clear()
            repair_triggered_at = None
            repair_reason = None
            repair_misconception_key = None
            repair_basis = []
            latest_assisted_event = None
            last_reset_reason = "repaired_explained_key_difference"
            continue

        if ev.user_corrected_override:
            misconception_attempts.clear()
            repair_triggered_at = None
            repair_reason = None
            repair_misconception_key = None
            repair_basis = []
            latest_assisted_event = None
            last_reset_reason = "user_corrected_override"
            continue

        # Explicit non-repair guards: silence, phrasing difficulty, missing explanation.
        if ev.is_silence:
            saw_guard_only_reason = "silence_not_repair"
            continue
        if ev.is_phrasing_difficulty:
            saw_guard_only_reason = "phrasing_difficulty_not_repair"
            continue
        if ev.is_missing_explanation:
            saw_guard_only_reason = "missing_explanation_not_repair"
            continue

        # Light-hint retrieval + explained conditions -> probable retrieval difficulty.
        if (
            ev.hint_exposure == "light"
            and ev.recalled_after_light_hint
            and ev.explained_conditions
            and not ev.mechanism_misconception_key
            and not ev.explicit_non_understanding
        ):
            latest_assisted_event = ev
            continue

        # Explicit learner non-understanding WITH corroborating explanation evidence.
        if ev.explicit_non_understanding:
            if ev.has_corroborating_explanation_evidence:
                repair_triggered_at = to_utc(ev.observed_at)
                repair_reason = "explicit_non_understanding_with_evidence"
                repair_misconception_key = ev.mechanism_misconception_key
                repair_basis = [ev.attempt_id]
                latest_assisted_event = None
            else:
                saw_guard_only_reason = "explicit_non_understanding_lacks_explanation_evidence"
            continue

        # Stable mechanism misconception across >= 2 distinct answers (known hint exposure).
        if ev.mechanism_misconception_key:
            if ev.hint_exposure == "unknown":
                saw_guard_only_reason = "unknown_hint_exposure_no_auto_triage"
                continue
            key = ev.mechanism_misconception_key.strip()
            if not key:
                continue
            bucket = misconception_attempts.setdefault(key, [])
            bucket.append(ev)
            if len(bucket) >= 2:
                repair_triggered_at = to_utc(ev.observed_at)
                repair_reason = "repeated_stable_mechanism_misconception"
                repair_misconception_key = key
                repair_basis = [item.attempt_id for item in bucket[-2:]]
                latest_assisted_event = None
            else:
                saw_guard_only_reason = "single_slip_not_repair"

    # 4. Evaluate active repair (with next-local-day expiration safeguard).
    if repair_triggered_at is not None:
        trigger_local_date = repair_triggered_at.astimezone(tz).date()
        if trigger_local_date < now_local_date:
            return ReviewTriageDecision(
                triage="normal",
                reason="repair_expired_next_local_day",
                concept_id=concept_id,
                scope_key=scope_key,
                misconception_key=repair_misconception_key,
                basis_attempt_ids=tuple(repair_basis),
                expired_to_normal=True,
            )
        return ReviewTriageDecision(
            triage="repair",
            reason=repair_reason or "mechanism_repair_needed",
            concept_id=concept_id,
            scope_key=scope_key,
            misconception_key=repair_misconception_key,
            basis_attempt_ids=tuple(repair_basis),
            preserve_original_card=True,
            preserve_due_date=True,
            preserve_manual_entry=True,
            preserve_formal_retest=True,
            no_early_credit=True,
            schedule_as_assisted=False,
            temporarily_pause_repetitive_flashcards=True,
            recommended_repair_move="contrastive_examples",
            expired_to_normal=False,
        )

    # 5. Probable retrieval difficulty: keep queued, schedule as assisted.
    if latest_assisted_event is not None:
        return ReviewTriageDecision(
            triage="keep_review_assisted",
            reason="retrieval_difficulty_recalled_with_light_hint",
            concept_id=concept_id,
            scope_key=scope_key,
            basis_attempt_ids=(latest_assisted_event.attempt_id,),
            preserve_original_card=True,
            preserve_due_date=True,
            preserve_manual_entry=True,
            preserve_formal_retest=True,
            no_early_credit=True,
            schedule_as_assisted=True,
            temporarily_pause_repetitive_flashcards=False,
        )

    return ReviewTriageDecision(
        triage="normal",
        reason=last_reset_reason or saw_guard_only_reason or "normal_review_queue",
        concept_id=concept_id,
        scope_key=scope_key,
    )


__all__ = [
    # Mode routing
    "OpenLearningMode",
    "OpenLearningModeDecision",
    "classify_open_learning_mode",
    # L1 rubric evaluation
    "RubricPointStatus",
    "OpenOutcome",
    "RubricPointInput",
    "EvaluatedRubricPoint",
    "L1EvaluationResult",
    "evaluate_l1_rubric_points",
    # L1.5 deep understanding & orthogonality
    "UnderstandingFacet",
    "ALL_UNDERSTANDING_FACETS",
    "AttributionSource",
    "HintExposure",
    "FacetVerdict",
    "FacetObservation",
    "FacetProvenance",
    "L15FacetSummary",
    "aggregate_l15_facets",
    "OrthogonalProfile",
    "OrthogonalAssessment",
    "assess_l15_l2_orthogonality",
    # Async watermark merge & teaching signal
    "EvidenceSourceType",
    "OpenEvidenceRecord",
    "MergedEvidenceState",
    "merge_evidence_events",
    "OpenTeachingSignal",
    "derive_open_teaching_signal",
    # Wrong-question progress & metrics
    "ConsolidationStage",
    "WrongQuestionProgressInput",
    "WrongQuestionProgress",
    "derive_wrong_question_progress",
    "WrongQuestionMetrics",
    "compute_wrong_question_metrics",
    # Review triage
    "ReviewTriageOutcome",
    "ReviewTriageEvent",
    "ReviewTriageDecision",
    "classify_review_triage",
]
