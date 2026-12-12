"""G6 Real Transfer Verification, Exposure Tracking & Open-Task Artifact Verification.

Implements C26-C30, D20, and K09-K10:
- Five orthogonal, independently recordable evidence dimensions (NEVER sequential unlock tiers):
  ``original_recall``, ``same_family_variant``, ``unfamiliar_scenario``,
  ``integrated_application``, ``real_artifact``.
- Strict novelty and exposure verification: changing numbers, rephrasing, assigning a new
  ``question_id`` in the same ``question_family``, or attaching unverified model-suggested tags
  NEVER proves unfamiliar-scenario transfer. Missing exposure history marks
  ``novelty_status="unknown"`` while retaining valid ordinary independent performance.
- Real artifact / open-task verification: rejects AI demos, unverified oral descriptions, and
  unattributed submissions; never auto-upgrades L1; records
  ``artifact_verified_independence_unknown`` when checks pass with unknown/collaborative
  assistance; scopes partial criterion coverage strictly to ``covered_criteria``; enforces strict
  idempotency on ``submission_id`` and append-only revocation + deterministic projection rebuilds.

Pure domain helpers in the top section perform 0 DB, 0 LLM, 0 network, and 0 implicit
``datetime.now()`` calls.
"""
from __future__ import annotations

import hashlib
import hmac
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.concept import Concept, ConceptLink
from app.models.goal import Goal, Task
from app.models.material import Chapter, Material
from app.models.learner_model import LearnerEvidence
from app.models.learning_event import EventCategory, LearningEvent
from app.models.outcome import OutcomeRetest
from app.models.progress import OutputEvaluation
from app.services.learner_model_service import recompute_concept_state, record_evidence
from app.services.evaluation_service import owned_task
from app.services.projection_outbox_service import _lock_projection_users
from app.services.learning_event_service import CanonicalEventType, record_learning_event
from app.services.outcome_question_service import (
    FIRST_PARTY_OUTCOME,
    extract_question_transfer_metadata,
)
from app.utils.mutation_lock import lock_user_mutation
from app.utils.sync import _canonical_json
from app.utils.utc import to_db_utc, to_utc, to_utc_iso, utc_now_db

EVIDENCE_DIMENSIONS: tuple[str, ...] = (
    "original_recall",
    "same_family_variant",
    "unfamiliar_scenario",
    "integrated_application",
    "real_artifact",
)
EVIDENCE_DIMENSION_SET = frozenset(EVIDENCE_DIMENSIONS)

STRICT_TRANSFER_METRIC_VERSION = "strict_transfer_v1"
ARTIFACT_VERIFIED_EVENT = "artifact.verified"
ARTIFACT_SUBMITTED_EVENT = "artifact.submitted"
ARTIFACT_CRITERIA = ("task_result", "reproduction", "boundary_case")
ARTIFACT_REVOKED_EVENT = "artifact.revoked"
TRANSFER_EXPOSURE_EVENT = "transfer.exposure_recorded"
ARTIFACT_SOURCE = "artifact_verification"
EXPOSURE_SOURCE = "transfer_exposure"

_UNVERIFIED_TAG_SOURCES = frozenset({
    "model", "ai", "llm", "model_suggested", "auto", "unverified", "heuristic", "predicted",
})
_AI_DEMO_ATTRIBUTIONS = frozenset({
    "ai_demo", "ai_generated", "ai", "assistant_demo", "mainline_case_demo", "mainline_demo",
})
_COLLABORATIVE_ATTRIBUTIONS = frozenset({
    "collaborative", "pair", "team", "shared", "group", "co_authored",
})
_LEARNER_OWNED_ATTRIBUTIONS = frozenset({
    "learner_owned", "learner", "self", "own", "student_owned",
})
_REPRODUCIBLE_VERIFIERS = frozenset({
    "reproducible_check", "unit_test", "automated_test", "ci_check",
    "runtime_check", "compiler_check", "objective_check", "test_suite",
})
_HUMAN_RUBRIC_VERIFIERS = frozenset({
    "human_rubric_review", "human_rubric", "instructor_review",
    "peer_rubric_review", "traceable_human_review", "rubric_review",
})
_CREDIBLE_VERIFIERS = _REPRODUCIBLE_VERIFIERS | _HUMAN_RUBRIC_VERIFIERS
_ORAL_VERIFIERS = frozenset({
    "oral_description", "self_report", "user_oral", "verbal_summary", "chat_self_report",
})
_INDEPENDENT_ASSISTANCE = frozenset({"none", "independent"})
_UNKNOWN_OR_COLLAB_ASSISTANCE = frozenset({"unknown", "collaborative", "pair", "team", "shared", ""})
_VALID_NOVELTY_STATUSES = frozenset({
    "unfamiliar_verified", "same_family_variant", "original", "exposed_prior", "unknown",
})

_ID_TOKEN_RE = re.compile(r"\b(?:[A-Za-z]+[-_]?\d+[A-Za-z0-9_-]*|\d+[-_]?[A-Za-z]+[A-Za-z0-9_-]*)\b")
_NUMBER_TOKEN_RE = re.compile(r"\b\d+(?:\.\d+)?\b")
_WS_RE = re.compile(r"\s+")


# =====================================================================
# Pure Domain Layer (0 DB, 0 LLM, 0 network, 0 implicit datetime.now())
# =====================================================================


def normalize_prompt_text(text: str | None) -> str:
    if not isinstance(text, str):
        return ""
    return _WS_RE.sub(" ", text.strip().casefold())


def prompt_template_fingerprint(text: str | None) -> str | None:
    """Fingerprint prompt structure after neutralizing numbers and alphanumeric IDs."""
    norm = normalize_prompt_text(text)
    if not norm:
        return None
    templated = _ID_TOKEN_RE.sub("<id>", norm)
    templated = _NUMBER_TOKEN_RE.sub("<num>", templated)
    if templated == norm:
        # No numeric/ID tokens were substituted; template matching is only meaningful
        # when numbers/IDs actually existed in the prompt.
        return None
    return hashlib.sha256(templated.encode("utf-8")).hexdigest()[:32]


def _clean_str(value: Any, *, max_length: int = 120) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = _WS_RE.sub(" ", value.strip())
    return cleaned[:max_length] if cleaned else None


def _clean_str_tuple(values: Any, *, max_length: int = 160) -> tuple[str, ...]:
    if values is None:
        return ()
    seq = [values] if isinstance(values, str) else list(values) if isinstance(values, (list, tuple, set)) else []
    out: list[str] = []
    seen: set[str] = set()
    for item in seq:
        cleaned = _clean_str(item, max_length=max_length)
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            out.append(cleaned)
    return tuple(out)


def _clean_int_tuple(values: Sequence[int] | None) -> tuple[int, ...]:
    if not values:
        return ()
    out: list[int] = []
    seen: set[int] = set()
    for raw in values:
        try:
            val = int(raw)
        except (TypeError, ValueError):
            continue
        if val > 0 and val not in seen:
            seen.add(val)
            out.append(val)
    return tuple(out)


def _normalize_hint_exposure(value: Any) -> str:
    raw = str(value or "unknown").strip().casefold()
    if raw in ("none", "independent"):
        return "none"
    if raw in ("assisted", "light", "heavy", "guided", "ai_assisted"):
        return raw
    return "unknown"


def _percent(numerator: int, denominator: int) -> float | None:
    if denominator <= 0:
        return None
    return round(numerator / denominator * 100.0, 1)


@dataclass(frozen=True)
class QuestionTransferMetadata:
    question_family: str | None = None
    scenario_key: str | None = None
    constraints: tuple[str, ...] = ()
    criterion_version: str | None = None
    method_hint_hidden: bool | None = None
    tags_verified: bool = False
    metadata_source: str = "none"
    requires_multi_capability: bool = False
    capability_ids: tuple[int, ...] = ()

    @classmethod
    def from_any(cls, raw: QuestionTransferMetadata | Mapping[str, Any] | None) -> QuestionTransferMetadata:
        if isinstance(raw, cls):
            source = (raw.metadata_source or "none").casefold()
            verified = bool(raw.tags_verified is True and source not in _UNVERIFIED_TAG_SOURCES)
            return cls(
                question_family=_clean_str(raw.question_family),
                scenario_key=_clean_str(raw.scenario_key),
                constraints=_clean_str_tuple(raw.constraints),
                criterion_version=_clean_str(raw.criterion_version, max_length=64),
                method_hint_hidden=raw.method_hint_hidden if isinstance(raw.method_hint_hidden, bool) else None,
                tags_verified=verified,
                metadata_source=source,
                requires_multi_capability=bool(raw.requires_multi_capability),
                capability_ids=_clean_int_tuple(raw.capability_ids),
            )
        if not isinstance(raw, Mapping):
            return cls()
        meta_source = _clean_str(
            raw.get("metadata_source") or raw.get("tag_source"), max_length=48,
        )
        normalized_source = (
            meta_source.casefold()
            if meta_source
            else ("verified_bank" if raw.get("tags_verified") is True else "none")
        )
        verified = bool(raw.get("tags_verified") is True and normalized_source not in _UNVERIFIED_TAG_SOURCES)
        raw_hidden = raw.get("method_hint_hidden")
        return cls(
            question_family=_clean_str(raw.get("question_family")),
            scenario_key=_clean_str(raw.get("scenario_key")),
            constraints=_clean_str_tuple(raw.get("constraints")),
            criterion_version=_clean_str(raw.get("criterion_version"), max_length=64),
            method_hint_hidden=raw_hidden if isinstance(raw_hidden, bool) else None,
            tags_verified=verified,
            metadata_source=normalized_source,
            requires_multi_capability=bool(raw.get("requires_multi_capability")),
            capability_ids=_clean_int_tuple(raw.get("capability_ids") or raw.get("concept_ids") or ()),
        )


@dataclass(frozen=True)
class ExposureHistoryRecord:
    question_id: int | None = None
    question_family: str | None = None
    scenario_key: str | None = None
    prompt_text: str | None = None
    prompt_exposed: bool = True
    solution_exposed: bool = False
    hint_exposure: str = "unknown"
    source: str = "unknown"
    observed_at: datetime | None = None
    passed: bool | None = None
    prompt_hash: str | None = None
    template_hash: str | None = None

    @classmethod
    def from_any(cls, raw: ExposureHistoryRecord | Mapping[str, Any]) -> ExposureHistoryRecord:
        if isinstance(raw, cls):
            return raw
        if not isinstance(raw, Mapping):
            raise TypeError("ExposureHistoryRecord expects a mapping or ExposureHistoryRecord")
        qid = raw.get("question_id")
        try:
            norm_qid = int(qid) if qid is not None else None
        except (TypeError, ValueError):
            norm_qid = None
        obs = raw.get("observed_at")
        if isinstance(obs, str):
            try:
                obs = datetime.fromisoformat(obs.replace("Z", "+00:00"))
            except ValueError:
                obs = None
        elif not isinstance(obs, datetime):
            obs = None
        return cls(
            question_id=norm_qid,
            question_family=_clean_str(raw.get("question_family")),
            scenario_key=_clean_str(raw.get("scenario_key")),
            prompt_text=raw.get("prompt_text") if isinstance(raw.get("prompt_text"), str) else (
                raw.get("question_text") if isinstance(raw.get("question_text"), str) else None
            ),
            prompt_exposed=bool(raw.get("prompt_exposed", True)),
            solution_exposed=bool(raw.get("solution_exposed", False)),
            hint_exposure=_normalize_hint_exposure(raw.get("hint_exposure")),
            source=_clean_str(raw.get("source"), max_length=64) or "unknown",
            observed_at=obs,
            passed=raw.get("passed") if isinstance(raw.get("passed"), bool) else None,
        )


@dataclass(frozen=True)
class TransferClassification:
    evidence_dimension: str | None
    recorded_dimensions: tuple[str, ...]
    novelty_status: str
    exposure_checked: bool
    strict_unfamiliar_eligible: bool
    strict_unfamiliar_transfer: bool
    normal_independent_verified: bool
    independence_status: str
    hint_exposure: str
    passed: bool | None
    question_family: str | None
    scenario_key: str | None
    constraints: tuple[str, ...]
    criterion_version: str | None
    method_hint_hidden: bool | None
    tags_verified: bool
    delay_days: float | None
    different_question_id: bool | None
    capability_ids: tuple[int, ...]
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "evidence_dimension": self.evidence_dimension,
            "recorded_dimensions": list(self.recorded_dimensions),
            "novelty_status": self.novelty_status,
            "exposure_checked": self.exposure_checked,
            "strict_unfamiliar_eligible": self.strict_unfamiliar_eligible,
            "strict_unfamiliar_transfer": self.strict_unfamiliar_transfer,
            "normal_independent_verified": self.normal_independent_verified,
            "independence_status": self.independence_status,
            "hint_exposure": self.hint_exposure,
            "passed": self.passed,
            "question_family": self.question_family,
            "scenario_key": self.scenario_key,
            "constraints": list(self.constraints),
            "criterion_version": self.criterion_version,
            "method_hint_hidden": self.method_hint_hidden,
            "tags_verified": self.tags_verified,
            "delay_days": self.delay_days,
            "different_question_id": self.different_question_id,
            "capability_ids": list(self.capability_ids),
            "reasons": list(self.reasons),
        }


def classify_transfer_attempt(
    *,
    question_id: int | None = None,
    prompt_text: str | None = None,
    metadata: QuestionTransferMetadata | Mapping[str, Any] | None = None,
    exposure_history: Sequence[ExposureHistoryRecord | Mapping[str, Any]] | None = None,
    exposure_history_complete: bool | None = None,
    hint_exposure: str = "unknown",
    passed: bool | None = None,
    has_credible_criterion: bool = False,
    observed_at: datetime | None = None,
    capability_ids: Sequence[int] = (),
) -> TransferClassification:
    """Classify one attempt across the orthogonal transfer & exposure dimensions.

    Pure function: 0 DB, 0 LLM, 0 network, 0 implicit ``datetime.now()``.
    """
    meta = QuestionTransferMetadata.from_any(metadata)
    norm_caps = _clean_int_tuple(capability_ids) or meta.capability_ids
    norm_hint = _normalize_hint_exposure(hint_exposure)
    independent = norm_hint == "none"
    independence_status = "independent" if independent else ("unknown" if norm_hint == "unknown" else "assisted")
    criterion_valid = bool(has_credible_criterion and meta.criterion_version)
    normal_independent_verified = bool(independent and criterion_valid and passed is not None)

    exposure_checked = bool(
        (exposure_history is not None)
        if exposure_history_complete is None
        else (exposure_history_complete and exposure_history is not None)
    )
    history = [ExposureHistoryRecord.from_any(item) for item in (exposure_history or ())]

    prompt_norm = normalize_prompt_text(prompt_text)
    prompt_hash = hashlib.sha256(prompt_norm.encode()).hexdigest() if prompt_norm else None
    template_fp = prompt_template_fingerprint(prompt_text)

    same_question_seen = False
    same_family_seen = False
    same_scenario_seen = False
    same_template_seen = False
    prior_solution_exposed = False
    different_qid_from_prior: bool | None = None
    prior_times: list[datetime] = []
    prior_passed_times: list[datetime] = []

    for rec in history:
        if rec.observed_at is not None:
            if observed_at is None or to_utc(rec.observed_at) <= to_utc(observed_at):
                prior_times.append(rec.observed_at)
                if rec.passed is True:
                    prior_passed_times.append(rec.observed_at)
        rec_prompt_norm = normalize_prompt_text(rec.prompt_text)
        rec_template_fp = rec.template_hash or prompt_template_fingerprint(rec.prompt_text)

        if question_id is not None and rec.question_id is not None:
            if rec.question_id == question_id:
                same_question_seen = True
                if rec.solution_exposed:
                    prior_solution_exposed = True
            else:
                if different_qid_from_prior is None:
                    different_qid_from_prior = True
        if prompt_norm and (prompt_norm == rec_prompt_norm or prompt_hash == rec.prompt_hash):
            same_question_seen = True
            if rec.solution_exposed:
                prior_solution_exposed = True
        if meta.question_family and rec.question_family and meta.question_family.casefold() == rec.question_family.casefold():
            same_family_seen = True
        if meta.scenario_key and rec.scenario_key and meta.scenario_key.casefold() == rec.scenario_key.casefold():
            if rec.prompt_exposed or rec.solution_exposed:
                same_scenario_seen = True
            if rec.solution_exposed:
                prior_solution_exposed = True
        if template_fp and rec_template_fp and template_fp == rec_template_fp and not same_question_seen:
            same_template_seen = True

    if same_question_seen:
        different_qid_from_prior = False

    delay_days: float | None = None
    if observed_at is not None:
        obs_date = to_utc(observed_at).date()
        prior_day_passed = [t for t in prior_passed_times if to_utc(t).date() < obs_date]
        prior_day_any = [t for t in prior_times if to_utc(t).date() < obs_date]
        anchor_pool = prior_day_passed or prior_day_any or prior_passed_times or prior_times
        if anchor_pool:
            latest_anchor = max(anchor_pool, key=to_utc)
            delta_seconds = max(0.0, (to_utc(observed_at) - to_utc(latest_anchor)).total_seconds())
            delay_days = round(delta_seconds / 86400.0, 4)

    reasons: list[str] = []
    if same_question_seen:
        novelty_status = "original"
        reasons.append("same_question_or_prompt_seen")
    elif same_family_seen:
        novelty_status = "same_family_variant"
        reasons.append("same_question_family")
    elif same_template_seen:
        novelty_status = "same_family_variant"
        reasons.append("numeric_or_id_swap_variant")
    elif same_scenario_seen or prior_solution_exposed:
        novelty_status = "exposed_prior"
        reasons.append("prior_scenario_or_solution_exposed")
    elif not exposure_checked:
        novelty_status = "unknown"
        reasons.append("exposure_history_missing")
    elif not meta.tags_verified:
        novelty_status = "unknown"
        reasons.append("unverified_tags_cannot_prove_novelty")
    elif not meta.scenario_key:
        novelty_status = "unknown"
        reasons.append("missing_verified_scenario_key")
    elif meta.method_hint_hidden is not True:
        novelty_status = "unknown"
        reasons.append("method_hint_not_hidden")
    else:
        novelty_status = "unfamiliar_verified"

    if not independent:
        reasons.append("hint_used_or_unknown")
    if not criterion_valid:
        reasons.append("missing_credible_criterion")

    strict_unfamiliar_eligible = bool(
        novelty_status == "unfamiliar_verified"
        and exposure_checked
        and independent
        and criterion_valid
        and passed is not None
    )
    strict_unfamiliar_transfer = bool(strict_unfamiliar_eligible and passed is True)

    is_integrated = bool(
        (meta.requires_multi_capability or len(norm_caps) >= 2)
        and independent
        and criterion_valid
        and passed is not None
    )

    dims: list[str] = []
    if novelty_status == "original" and normal_independent_verified:
        dims.append("original_recall")
    elif novelty_status in ("same_family_variant", "exposed_prior") and normal_independent_verified:
        dims.append("same_family_variant")
    elif strict_unfamiliar_eligible:
        dims.append("unfamiliar_scenario")
    if is_integrated:
        dims.append("integrated_application")

    # Preserve non-independent recall/variant label ONLY as weaker evidence without claiming transfer.
    if not dims and novelty_status == "original" and criterion_valid and passed is not None:
        dims.append("original_recall")
    elif not dims and novelty_status == "same_family_variant" and criterion_valid and passed is not None:
        dims.append("same_family_variant")

    primary_dimension: str | None = None
    for candidate in ("unfamiliar_scenario", "integrated_application", "same_family_variant", "original_recall"):
        if candidate in dims:
            primary_dimension = candidate
            break

    return TransferClassification(
        evidence_dimension=primary_dimension,
        recorded_dimensions=tuple(dims),
        novelty_status=novelty_status,
        exposure_checked=exposure_checked,
        strict_unfamiliar_eligible=strict_unfamiliar_eligible,
        strict_unfamiliar_transfer=strict_unfamiliar_transfer,
        normal_independent_verified=normal_independent_verified,
        independence_status=independence_status,
        hint_exposure=norm_hint,
        passed=passed,
        question_family=meta.question_family,
        scenario_key=meta.scenario_key,
        constraints=meta.constraints,
        criterion_version=meta.criterion_version,
        method_hint_hidden=meta.method_hint_hidden,
        tags_verified=meta.tags_verified,
        delay_days=delay_days,
        different_question_id=different_qid_from_prior,
        capability_ids=norm_caps,
        reasons=tuple(reasons),
    )


@dataclass(frozen=True)
class ArtifactVerificationDecision:
    artifact_status: str
    formal_pass: bool
    formal_verified: bool
    result_verified: bool
    independent_completion: bool
    independence_status: str
    whole_project_mastery: bool
    partial_coverage: bool
    projects_ability_evidence: bool
    evidence_score: float | None
    evidence_reliability: float
    evidence_verification: str
    evidence_dimension: str | None
    recorded_dimensions: tuple[str, ...]
    proven_criteria: tuple[str, ...]
    unproven_criteria: tuple[str, ...]
    verified_result_criteria: tuple[str, ...]
    total_criteria_count: int
    coverage_ratio: float
    scenario_novelty: str
    delay_days: float | None
    l1_auto_upgraded: bool
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "artifact_status": self.artifact_status,
            "formal_pass": self.formal_pass,
            "formal_verified": self.formal_verified,
            "result_verified": self.result_verified,
            "independent_completion": self.independent_completion,
            "independence_status": self.independence_status,
            "whole_project_mastery": self.whole_project_mastery,
            "partial_coverage": self.partial_coverage,
            "projects_ability_evidence": self.projects_ability_evidence,
            "evidence_score": self.evidence_score,
            "evidence_reliability": self.evidence_reliability,
            "evidence_verification": self.evidence_verification,
            "evidence_dimension": self.evidence_dimension,
            "recorded_dimensions": list(self.recorded_dimensions),
            "proven_criteria": list(self.proven_criteria),
            "unproven_criteria": list(self.unproven_criteria),
            "verified_result_criteria": list(self.verified_result_criteria),
            "total_criteria_count": self.total_criteria_count,
            "coverage_ratio": self.coverage_ratio,
            "scenario_novelty": self.scenario_novelty,
            "delay_days": self.delay_days,
            "l1_auto_upgraded": self.l1_auto_upgraded,
            "reasons": list(self.reasons),
        }


def _normalize_criteria_coverage(
    covered_criteria: Sequence[str] | None,
    total_criteria: Sequence[str] | int | None,
) -> tuple[tuple[str, ...], tuple[str, ...], int]:
    covered = _clean_str_tuple(covered_criteria)
    if isinstance(total_criteria, int) and not isinstance(total_criteria, bool):
        total_count = max(0, total_criteria)
        if total_count == 0:
            return (), (), 0
        bounded_covered = covered[:total_count]
        return bounded_covered, (), total_count
    total_tuple = _clean_str_tuple(total_criteria)
    if not total_tuple:
        return (), (), 0
    total_set = set(total_tuple)
    valid_covered = tuple(item for item in covered if item in total_set)
    unproven = tuple(item for item in total_tuple if item not in set(valid_covered))
    return valid_covered, unproven, len(total_tuple)


def evaluate_artifact_verification(
    *,
    artifact_ref: str | Mapping[str, Any] | None,
    criterion_version: str | None,
    verifier_source: str | None,
    covered_criteria: Sequence[str] | None,
    total_criteria: Sequence[str] | int | None,
    verification_passed: bool,
    author_attribution: str | None,
    assistance_level: str | None,
    capability_ids: Sequence[int] = (),
    delay_days: float | int | None = None,
    scenario_novelty: str = "unknown",
) -> ArtifactVerificationDecision:
    """Pure decision engine for real-artifact / open-task verification (C29, D20)."""
    norm_author = str(author_attribution or "").strip().casefold()
    norm_verifier = str(verifier_source or "").strip().casefold()
    norm_assistance = str(assistance_level or "unknown").strip().casefold()
    norm_criterion = _clean_str(criterion_version, max_length=64)
    norm_caps = _clean_int_tuple(capability_ids)
    norm_delay = round(float(delay_days), 4) if delay_days is not None else None
    raw_novelty = str(scenario_novelty or "unknown").strip().casefold()
    norm_novelty = raw_novelty if raw_novelty in _VALID_NOVELTY_STATUSES else "unknown"

    valid_covered, unproven, total_count = _normalize_criteria_coverage(covered_criteria, total_criteria)
    coverage_ratio = round(len(valid_covered) / total_count, 4) if total_count > 0 else 0.0

    def _reject(
        status: str,
        reason: str,
        *,
        result_verified: bool = False,
        independence_status: str = "unknown",
        verified_result_criteria: tuple[str, ...] = (),
    ) -> ArtifactVerificationDecision:
        return ArtifactVerificationDecision(
            artifact_status=status,
            formal_pass=False,
            formal_verified=False,
            result_verified=result_verified,
            independent_completion=False,
            independence_status=independence_status,
            whole_project_mastery=False,
            partial_coverage=bool(0 < len(valid_covered) < total_count),
            projects_ability_evidence=False,
            evidence_score=None,
            evidence_reliability=0.0,
            evidence_verification="unverified",
            evidence_dimension=None,
            recorded_dimensions=(),
            proven_criteria=(),
            unproven_criteria=unproven,
            verified_result_criteria=verified_result_criteria,
            total_criteria_count=total_count,
            coverage_ratio=coverage_ratio,
            scenario_novelty=norm_novelty,
            delay_days=norm_delay,
            l1_auto_upgraded=False,
            reasons=(reason,),
        )

    # 1. Reject AI-demo or mainline-case demo artifacts unconditionally.
    ref_is_ai_demo = False
    if isinstance(artifact_ref, Mapping):
        ref_origin = str(artifact_ref.get("origin") or "").strip().casefold()
        ref_is_ai_demo = bool(
            artifact_ref.get("is_ai_demo")
            or artifact_ref.get("is_mainline_case")
            or ref_origin in _AI_DEMO_ATTRIBUTIONS
        )
    if norm_author in _AI_DEMO_ATTRIBUTIONS or ref_is_ai_demo:
        return _reject("rejected_ai_demo", "ai_demo_or_mainline_case_not_eligible")

    # 2. Require a concrete artifact reference.
    has_ref = (
        bool(artifact_ref.strip()) if isinstance(artifact_ref, str)
        else bool(artifact_ref) if isinstance(artifact_ref, Mapping)
        else False
    )
    if not has_ref:
        return _reject("unverified_missing_artifact", "missing_artifact_reference")

    # 3. Require a credible verifier (reproducible check or traceable human rubric review).
    if norm_verifier in _ORAL_VERIFIERS:
        return _reject("unverified_oral", "oral_description_not_formal_verification")
    if norm_verifier not in _CREDIBLE_VERIFIERS:
        return _reject("unverified_source", "verifier_source_not_credible_or_l1_only")

    # 4. Require explicit criterion version and non-empty covered criteria.
    if not norm_criterion or total_count <= 0 or not valid_covered:
        return _reject("awaiting_criterion", "missing_criterion_version_or_coverage")

    # 5. Collaborative attribution or unknown/collaborative assistance:
    #    Check result may be verified, but independence MUST remain unknown (NEVER full independent completion).
    is_collaborative = norm_author in _COLLABORATIVE_ATTRIBUTIONS or norm_assistance in _COLLABORATIVE_ATTRIBUTIONS
    if not is_collaborative and norm_author not in _LEARNER_OWNED_ATTRIBUTIONS:
        return _reject("unverified_attribution", "author_attribution_unknown_or_unowned")

    if is_collaborative or norm_assistance in _UNKNOWN_OR_COLLAB_ASSISTANCE:
        ind_status = "collaborative" if is_collaborative else "unknown"
        if verification_passed:
            return _reject(
                "artifact_verified_independence_unknown",
                "collaborative_or_unknown_assistance",
                result_verified=True,
                independence_status=ind_status,
                verified_result_criteria=valid_covered,
            )
        return _reject(
            "artifact_verified_failed_independence_unknown",
            "failed_with_unknown_independence",
            result_verified=True,
            independence_status=ind_status,
            verified_result_criteria=valid_covered,
        )

    if norm_assistance not in _INDEPENDENT_ASSISTANCE:
        if verification_passed:
            return _reject(
                "artifact_verified_assisted",
                "assisted_artifact_not_independent",
                result_verified=True,
                independence_status="assisted",
                verified_result_criteria=valid_covered,
            )
        return _reject(
            "artifact_verified_failed_assisted",
            "assisted_artifact_failed",
            result_verified=True,
            independence_status="assisted",
            verified_result_criteria=valid_covered,
        )

    # 6. Learner-owned + credible verifier + valid criterion + independent!
    is_partial = len(valid_covered) < total_count
    if not verification_passed:
        return ArtifactVerificationDecision(
            artifact_status="artifact_verified_failed",
            formal_pass=False,
            formal_verified=True,
            result_verified=True,
            independent_completion=False,
            independence_status="independent",
            whole_project_mastery=False,
            partial_coverage=is_partial,
            projects_ability_evidence=True,
            evidence_score=0.0,
            evidence_reliability=round(0.85 * coverage_ratio, 4),
            evidence_verification="verified_incorrect",
            evidence_dimension="real_artifact",
            recorded_dimensions=("real_artifact",),
            proven_criteria=(),
            unproven_criteria=unproven,
            verified_result_criteria=valid_covered,
            total_criteria_count=total_count,
            coverage_ratio=coverage_ratio,
            scenario_novelty=norm_novelty,
            delay_days=norm_delay,
            l1_auto_upgraded=False,
            reasons=("verification_failed",),
        )

    dims: list[str] = ["real_artifact"]
    if norm_novelty == "unfamiliar_verified":
        dims.append("unfamiliar_scenario")
    if len(norm_caps) >= 2 and not is_partial:
        dims.append("integrated_application")

    return ArtifactVerificationDecision(
        artifact_status="artifact_verified_partial" if is_partial else "artifact_verified_independent",
        formal_pass=True,
        formal_verified=True,
        result_verified=True,
        independent_completion=True,
        independence_status="independent",
        whole_project_mastery=not is_partial,
        partial_coverage=is_partial,
        projects_ability_evidence=True,
        # Partial coverage NEVER extrapolates to 100% whole-project mastery.
        evidence_score=coverage_ratio if is_partial else 1.0,
        evidence_reliability=round(0.85 * coverage_ratio, 4),
        evidence_verification="verified_correct",
        evidence_dimension="real_artifact",
        recorded_dimensions=tuple(dims),
        proven_criteria=valid_covered,
        unproven_criteria=unproven,
        verified_result_criteria=valid_covered,
        total_criteria_count=total_count,
        coverage_ratio=coverage_ratio,
        scenario_novelty=norm_novelty,
        delay_days=norm_delay,
        l1_auto_upgraded=False,
        reasons=("partial_criterion_coverage_only",) if is_partial else ("verified_independent_artifact",),
    )


def build_orthogonal_evidence_profile(
    records: Sequence[Mapping[str, Any] | TransferClassification],
) -> dict[str, dict[str, Any] | None]:
    """Build the 5-dimension orthogonal evidence view; absent dimensions stay ``None``."""
    buckets: dict[str, dict[str, Any]] = {}
    for raw in records:
        rec = raw.to_dict() if isinstance(raw, TransferClassification) else dict(raw)
        if rec.get("revoked"):
            continue
        dims = rec.get("recorded_dimensions")
        if isinstance(dims, (list, tuple)):
            dim_list = [d for d in dims if d in EVIDENCE_DIMENSION_SET]
        else:
            single = rec.get("evidence_dimension")
            dim_list = [single] if single in EVIDENCE_DIMENSION_SET else []
        passed = _record_passed(rec)
        for dim in dim_list:
            entry = buckets.setdefault(
                dim,
                {"attempts": 0, "passed": 0, "proven_criteria": [], "latest_observed_at": None},
            )
            entry["attempts"] += 1
            if passed is True:
                entry["passed"] += 1
            for crit in rec.get("proven_criteria") or ():
                if crit not in entry["proven_criteria"]:
                    entry["proven_criteria"].append(crit)
            obs = rec.get("observed_at")
            if isinstance(obs, datetime):
                obs_iso = to_utc_iso(obs)
            elif isinstance(obs, str) and obs.strip():
                obs_iso = obs.strip()
            else:
                obs_iso = None
            if obs_iso and (entry["latest_observed_at"] is None or obs_iso > entry["latest_observed_at"]):
                entry["latest_observed_at"] = obs_iso

    profile: dict[str, dict[str, Any] | None] = {}
    for dim in EVIDENCE_DIMENSIONS:
        entry = buckets.get(dim)
        if entry is None:
            profile[dim] = None
        else:
            profile[dim] = {
                "attempts": entry["attempts"],
                "passed": entry["passed"],
                "rate": _percent(entry["passed"], entry["attempts"]),
                "proven_criteria": entry["proven_criteria"],
                "latest_observed_at": entry["latest_observed_at"],
            }
    return profile


def _record_passed(rec: Mapping[str, Any]) -> bool | None:
    if isinstance(rec.get("formal_pass"), bool):
        # For artifacts, only formal_pass counts as pass (assisted/unknown/rejected never pass).
        if "artifact_status" in rec:
            return rec["formal_pass"]
    if isinstance(rec.get("passed"), bool):
        return rec["passed"]
    score = rec.get("score")
    if score in (1, 1.0, 100, 100.0):
        return True
    if score in (0, 0.0):
        return False
    return None


def compute_strict_transfer_metrics(
    records: Sequence[Mapping[str, Any] | TransferClassification],
) -> dict[str, Any]:
    """Compute versioned strict transfer metrics separated from legacy 7-day different-question performance.

    Pure function (0 DB, 0 LLM, 0 network, 0 implicit ``datetime.now()``):
    - Keeps legacy 7-day different-question metric explicitly labeled ``七日异题表现``.
    - Computes strict ``unfamiliar_scenario`` transfer ONLY from verified unseen, independent,
      credibly-verified first attempts.
    - Explicitly reports ``unknown_novelty_count`` and ``unverified_count``.
    - Returns ``None`` on zero denominator and NEVER treats unknown novelty as failure.
    """
    legacy_denom = 0
    legacy_passed = 0
    strict_denom = 0
    strict_passed = 0
    normal_independent_verified = 0
    normal_independent_passed = 0
    unknown_novelty_count = 0
    unverified_count = 0
    independence_unknown_count = 0
    revoked_count = 0

    dim_stats: dict[str, dict[str, int]] = {
        dim: {"attempts": 0, "passed": 0}
        for dim in EVIDENCE_DIMENSIONS
    }
    artifact_partial_passed = 0
    artifact_independence_unknown = 0

    seen_record_ids: set[str] = set()
    seen_strict_keys: set[tuple[Any, ...]] = set()

    for raw in records:
        rec = raw.to_dict() if isinstance(raw, TransferClassification) else dict(raw)
        rec_id = rec.get("record_id") or rec.get("submission_id") or rec.get("event_id")
        if rec_id is not None:
            key_str = str(rec_id)
            if key_str in seen_record_ids:
                continue
            seen_record_ids.add(key_str)

        if rec.get("revoked"):
            revoked_count += 1
            continue

        artifact_status = rec.get("artifact_status")
        is_artifact = artifact_status is not None
        novelty = str(rec.get("novelty_status") or rec.get("scenario_novelty") or "unknown").strip().casefold()
        if novelty not in _VALID_NOVELTY_STATUSES:
            novelty = "unknown"
        hint = _normalize_hint_exposure(rec.get("hint_exposure") if "hint_exposure" in rec else rec.get("assistance_level"))
        passed = _record_passed(rec)

        if is_artifact:
            if artifact_status in ("artifact_verified_independence_unknown", "artifact_verified_failed_independence_unknown"):
                independence_unknown_count += 1
                artifact_independence_unknown += 1
                unverified_count += 1
                continue
            if artifact_status in ("artifact_verified_independent", "artifact_verified_partial", "artifact_verified_failed"):
                dim_stats["real_artifact"]["attempts"] += 1
                normal_independent_verified += 1
                if artifact_status == "artifact_verified_independent":
                    dim_stats["real_artifact"]["passed"] += 1
                    normal_independent_passed += 1
                elif artifact_status == "artifact_verified_partial":
                    dim_stats["real_artifact"]["passed"] += 1
                    artifact_partial_passed += 1
                    normal_independent_passed += 1
                if novelty == "unknown":
                    unknown_novelty_count += 1
                elif novelty == "unfamiliar_verified":
                    dim_stats["unfamiliar_scenario"]["attempts"] += 1
                    strict_denom += 1
                    if passed is True:
                        dim_stats["unfamiliar_scenario"]["passed"] += 1
                        strict_passed += 1
                if "integrated_application" in (rec.get("recorded_dimensions") or ()):
                    dim_stats["integrated_application"]["attempts"] += 1
                    if passed is True:
                        dim_stats["integrated_application"]["passed"] += 1
                continue
            # AI demo, oral description, unattributed, awaiting_criterion, or assisted
            unverified_count += 1
            continue

        # Question / attempt record
        exposure_checked = bool(rec.get("exposure_checked", False))
        normal_verified = bool(rec.get("normal_independent_verified")) if "normal_independent_verified" in rec else bool(
            hint == "none"
            and passed is not None
            and (rec.get("has_credible_criterion") is True or bool(rec.get("criterion_version")))
            and rec.get("verification") not in ("assisted", "unverified", "self_rated")
        )
        if hint == "unknown":
            independence_unknown_count += 1
        if not normal_verified:
            unverified_count += 1

        if normal_verified:
            normal_independent_verified += 1
            if passed is True:
                normal_independent_passed += 1

        if novelty == "unknown":
            unknown_novelty_count += 1

        # Legacy 7-day different-question performance (explicitly separated from strict unfamiliar transfer!)
        delay_days = rec.get("delay_days")
        different_qid = rec.get("different_question_id")
        legacy_eligible = rec.get("legacy_seven_day_different_question_eligible")
        if legacy_eligible is None:
            legacy_eligible = bool(
                normal_verified
                and delay_days is not None
                and float(delay_days) >= 7.0
                and different_qid is True
            )
        if legacy_eligible:
            legacy_denom += 1
            legacy_ok = rec.get("legacy_seven_day_different_question_passed")
            if (legacy_ok is True) or (legacy_ok is None and passed is True):
                legacy_passed += 1

        # Strict unfamiliar scenario transfer (first valid eligible attempt per capability+scenario)
        strict_eligible = rec.get("strict_unfamiliar_eligible")
        if strict_eligible is None:
            strict_eligible = bool(
                novelty == "unfamiliar_verified"
                and exposure_checked
                and normal_verified
                and passed is not None
            )
        strict_counted = False
        if strict_eligible:
            cap_key = tuple(rec.get("capability_ids") or ()) or (rec.get("capability_id"),)
            scen_key = rec.get("scenario_key")
            dedupe_tuple = (cap_key, scen_key) if scen_key else None
            if dedupe_tuple is None or dedupe_tuple not in seen_strict_keys:
                if dedupe_tuple is not None:
                    seen_strict_keys.add(dedupe_tuple)
                strict_denom += 1
                strict_counted = True
                if rec.get("strict_unfamiliar_transfer") is True or (
                    rec.get("strict_unfamiliar_transfer") is None and passed is True
                ):
                    strict_passed += 1

        dims_present = rec.get("recorded_dimensions")
        if isinstance(dims_present, (list, tuple)):
            active_dims = [d for d in dims_present if d in EVIDENCE_DIMENSION_SET]
        else:
            single_dim = rec.get("evidence_dimension")
            active_dims = [single_dim] if single_dim in EVIDENCE_DIMENSION_SET else []

        for dim in active_dims:
            if dim == "unfamiliar_scenario" and not strict_counted:
                continue
            dim_stats[dim]["attempts"] += 1
            if passed is True:
                dim_stats[dim]["passed"] += 1

    dimensions_out: dict[str, dict[str, Any]] = {}
    for dim in EVIDENCE_DIMENSIONS:
        attempts = dim_stats[dim]["attempts"]
        passed_cnt = dim_stats[dim]["passed"]
        entry: dict[str, Any] = {
            "attempts": attempts,
            "passed": passed_cnt,
            "rate": _percent(passed_cnt, attempts),
        }
        if dim == "real_artifact":
            entry["partial_passed"] = artifact_partial_passed
            entry["independence_unknown"] = artifact_independence_unknown
        dimensions_out[dim] = entry

    return {
        "metric_version": STRICT_TRANSFER_METRIC_VERSION,
        "legacy_seven_day_different_question": {
            "label": "七日异题表现",
            "metric_key": "seven_day_transfer",
            "passed": legacy_passed,
            "denominator": legacy_denom,
            "rate": _percent(legacy_passed, legacy_denom),
            "note": "Legacy 7-day different-question performance; does not prove unfamiliar-scenario transfer.",
        },
        "strict_unfamiliar_transfer": {
            "label": "陌生情境独立迁移",
            "passed": strict_passed,
            "denominator": strict_denom,
            "rate": _percent(strict_passed, strict_denom),
        },
        "dimensions": dimensions_out,
        "normal_independent_verified_count": normal_independent_verified,
        "normal_independent_passed_count": normal_independent_passed,
        "unknown_novelty_count": unknown_novelty_count,
        "unverified_count": unverified_count,
        "independence_unknown_count": independence_unknown_count,
        "revoked_count": revoked_count,
        "unknown_treated_as_failure": False,
    }


# =====================================================================
# DB Persistence Layer (SQLite + PostgreSQL 16 Compatible)
# =====================================================================


async def record_transfer_exposure(
    db: AsyncSession,
    user_id: int,
    *,
    goal_id: int | None = None,
    task_id: int | None = None,
    capability_ids: Sequence[int] = (),
    question_id: int | None = None,
    question_family: str | None = None,
    scenario_key: str | None = None,
    prompt_text: str | None = None,
    solution_exposed: bool = False,
    prompt_exposed: bool = True,
    hint_exposure: str = "unknown",
    source: str = "lesson_exposure",
    observed_at: datetime | None = None,
    dedupe_key: str | None = None,
    revision: str | None = None,
    retest_id: int | None = None,
    feedback_evaluation_id: int | None = None,
) -> dict[str, Any]:
    """Record an explicit prior exposure (prompt or key solution) for exposure-history checks."""
    uid = int(user_id)
    owned_caps = await _owned_concept_ids(db, uid, capability_ids)
    occurred = to_db_utc(observed_at) if observed_at is not None else utc_now_db()
    payload = {
        "goal_id": goal_id,
        "task_id": task_id,
        "capability_ids": owned_caps,
        "question_id": question_id,
        "question_family": _clean_str(question_family),
        "scenario_key": _clean_str(scenario_key),
        "revision": revision,
        "retest_id": retest_id,
        "feedback_evaluation_id": feedback_evaluation_id,
        "prompt_hash": hashlib.sha256(normalize_prompt_text(prompt_text).encode()).hexdigest() if prompt_text else None,
        "template_hash": prompt_template_fingerprint(prompt_text),
        "prompt_exposed": bool(prompt_exposed),
        "solution_exposed": bool(solution_exposed),
        "hint_exposure": _normalize_hint_exposure(hint_exposure),
        "exposure_source": _clean_str(source, max_length=64) or "lesson_exposure",
        "observed_at": to_utc_iso(occurred),
    }
    return await record_learning_event(
        db,
        uid,
        TRANSFER_EXPOSURE_EVENT,
        source=EXPOSURE_SOURCE,
        payload=payload,
        goal_id=goal_id,
        task_id=task_id,
        dedupe_key=dedupe_key,
        occurred_at=occurred,
        event_category=EventCategory.PRACTICE,
    )


def display_key(task_id: int, display_id: str, *, feedback: bool = False) -> str:
    return f"{'feedback' if feedback else 'prompt'}:{task_id}:{display_id}"


async def current_prompt_display(
    db: AsyncSession, uid: int, task_id: int, source: dict, display_id: str,
    retest_id: int | None, now: datetime,
) -> int | None:
    """Exclude only this attempt's fresh, prompt-only display, never an earlier solution."""
    event = await db.scalar(select(LearningEvent).where(
        LearningEvent.user_id == uid, LearningEvent.task_id == task_id,
        LearningEvent.event_type == TRANSFER_EXPOSURE_EVENT, LearningEvent.source == EXPOSURE_SOURCE,
        LearningEvent.dedupe_key == display_key(task_id, display_id),
        LearningEvent.timestamp.between(now - timedelta(hours=2), now),
    ))
    data = event.event_data if event else {}
    if (data.get("revision") == source.get("revision") and data.get("question_id") == source.get("question_id")
            and data.get("retest_id") == retest_id and data.get("solution_exposed") is False):
        return event.id
    return None


async def _owned_concept_ids(db: AsyncSession, user_id: int, capability_ids: Sequence[int]) -> list[int]:
    norm = _clean_int_tuple(capability_ids)
    if not norm:
        return []
    rows = list(await db.scalars(
        select(Concept.id).where(Concept.user_id == int(user_id), Concept.id.in_(norm)).order_by(Concept.id)
    ))
    return [int(cid) for cid in rows]


def _matches_scope(
    *,
    record_goal_id: int | None,
    record_caps: Sequence[int],
    record_family: str | None,
    record_scenario: str | None,
    target_goal_id: int | None,
    target_caps: set[int],
    target_family: str | None,
    target_scenario: str | None,
) -> bool:
    if target_goal_id is not None and record_goal_id is not None and int(record_goal_id) != int(target_goal_id):
        return False
    if target_caps:
        if set(record_caps).intersection(target_caps):
            return True
        if target_family and record_family and target_family.casefold() == record_family.casefold():
            return True
        if target_scenario and record_scenario and target_scenario.casefold() == record_scenario.casefold():
            return True
        return False
    return True


async def query_exposure_history(
    db: AsyncSession,
    user_id: int,
    *,
    goal_id: int | None = None,
    capability_ids: Sequence[int] = (),
    question_family: str | None = None,
    scenario_key: str | None = None,
    material_ids: Sequence[int] = (),
    exclude_evaluation_ids: Sequence[int] = (),
    exclude_retest_ids: Sequence[int] = (),
    exclude_event_ids: Sequence[int] = (),
    before_at: datetime | None = None,
) -> list[ExposureHistoryRecord]:
    """Query owner-scoped exposure history across evaluations, retests, and explicit exposure events."""
    uid = int(user_id)
    target_caps = set(_clean_int_tuple(capability_ids))
    target_family = _clean_str(question_family)
    target_scenario = _clean_str(scenario_key)
    excl_evals = {int(x) for x in exclude_evaluation_ids if x is not None}
    excl_retests = {int(x) for x in exclude_retest_ids if x is not None}
    excl_events = {int(x) for x in exclude_event_ids if x is not None}
    mat_filter = {int(x) for x in material_ids if x is not None}
    cutoff = to_db_utc(before_at) if before_at is not None else None

    records: list[ExposureHistoryRecord] = []
    seen_eval_ids: set[int] = set()
    seen_retest_ids: set[int] = set()

    # 1. Prior OutputEvaluation rows (including assisted / awaiting_review exposures!)
    eval_stmt = (
        select(OutputEvaluation, Task.goal_id)
        .outerjoin(Task, Task.id == OutputEvaluation.task_id)
        .where(OutputEvaluation.user_id == uid)
        .order_by(OutputEvaluation.created_at.asc(), OutputEvaluation.id.asc())
    )
    if mat_filter:
        eval_stmt = eval_stmt.where(OutputEvaluation.material_id.in_(mat_filter))
    for ev, ev_goal_id in (await db.execute(eval_stmt)).all():
        if ev.id in excl_evals:
            continue
        meta = ev.assessment_meta if isinstance(ev.assessment_meta, dict) else {}
        if meta.get("flow") != FIRST_PARTY_OUTCOME:
            continue
        src = ev.source_ref if isinstance(ev.source_ref, dict) else {}
        q_meta = extract_question_transfer_metadata(None, source_metadata=src)
        rec_caps = _clean_int_tuple(meta.get("concept_ids") or ())
        if not _matches_scope(
            record_goal_id=ev_goal_id,
            record_caps=rec_caps,
            record_family=q_meta["question_family"],
            record_scenario=q_meta["scenario_key"],
            target_goal_id=goal_id,
            target_caps=target_caps,
            target_family=target_family,
            target_scenario=target_scenario,
        ):
            continue
        hint = _normalize_hint_exposure(meta.get("hint_exposure"))
        ev_observed = ev.created_at
        raw_submitted_at = meta.get("submitted_at")
        if isinstance(raw_submitted_at, str) and raw_submitted_at.strip():
            try:
                ev_observed = to_db_utc(datetime.fromisoformat(raw_submitted_at.replace("Z", "+00:00")))
            except ValueError:
                pass
        if cutoff is not None and ev_observed is not None and to_db_utc(ev_observed) > cutoff:
            continue
        seen_eval_ids.add(int(ev.id))
        records.append(ExposureHistoryRecord(
            question_id=src.get("question_id"),
            question_family=q_meta["question_family"],
            scenario_key=q_meta["scenario_key"],
            prompt_text=src.get("question_text"),
            prompt_exposed=True,
            solution_exposed=(hint != "none"),
            hint_exposure=hint,
            source="first_party_outcome",
            observed_at=ev_observed,
            passed=ev.passed if isinstance(ev.passed, bool) else None,
        ))

    # 2. Prior completed OutcomeRetest rows
    retest_stmt = (
        select(OutcomeRetest)
        .where(OutcomeRetest.user_id == uid, OutcomeRetest.completed_at.is_not(None))
        .order_by(OutcomeRetest.completed_at.asc(), OutcomeRetest.id.asc())
    )
    if goal_id is not None:
        retest_stmt = retest_stmt.where(OutcomeRetest.goal_id == int(goal_id))
    for rt in (await db.scalars(retest_stmt)).all():
        if rt.id in excl_retests:
            continue
        if rt.linked_evaluation_id is not None and rt.linked_evaluation_id in excl_evals:
            continue
        if cutoff is not None and rt.completed_at is not None and to_db_utc(rt.completed_at) > cutoff:
            continue
        ref = rt.source_ref if isinstance(rt.source_ref, dict) else {}
        q_meta = extract_question_transfer_metadata(None, source_metadata=ref)
        rec_caps = _clean_int_tuple(ref.get("concept_ids") or ())
        if not _matches_scope(
            record_goal_id=rt.goal_id,
            record_caps=rec_caps,
            record_family=q_meta["question_family"],
            record_scenario=q_meta["scenario_key"],
            target_goal_id=goal_id,
            target_caps=target_caps,
            target_family=target_family,
            target_scenario=target_scenario,
        ):
            continue
        hint = "none" if rt.answer_without_hints is True else ("assisted" if rt.answer_without_hints is False else "unknown")
        seen_retest_ids.add(int(rt.id))
        records.append(ExposureHistoryRecord(
            question_id=rt.question_id,
            question_family=q_meta["question_family"],
            scenario_key=q_meta["scenario_key"],
            prompt_text=rt.question_text,
            prompt_exposed=True,
            solution_exposed=(hint != "none"),
            hint_exposure=hint,
            source="outcome_retest",
            observed_at=rt.completed_at,
            passed=(rt.status == "passed") if rt.status in ("passed", "failed") else None,
        ))

    # 3. Explicit exposure events (worked examples, AI demos, prior hints, or standalone outcome events)
    ev_stmt = (
        select(LearningEvent)
        .where(
            LearningEvent.user_id == uid,
            LearningEvent.event_type.in_((TRANSFER_EXPOSURE_EVENT, CanonicalEventType.OUTCOME_OBJECTIVE_ASSESSED)),
        )
        .order_by(LearningEvent.timestamp.asc(), LearningEvent.id.asc())
    )
    if goal_id is not None:
        ev_stmt = ev_stmt.where((LearningEvent.goal_id == int(goal_id)) | (LearningEvent.goal_id.is_(None)))
    for event in (await db.scalars(ev_stmt)).all():
        if event.id in excl_events:
            continue
        data = event.event_data if isinstance(event.event_data, dict) else {}
        extra = event.extra_metadata if isinstance(event.extra_metadata, dict) else {}
        merged = data if "novelty_status" in data or event.event_type == TRANSFER_EXPOSURE_EVENT else {**extra, **data}
        if event.event_type == CanonicalEventType.OUTCOME_OBJECTIVE_ASSESSED:
            ev_id = data.get("evaluation_id")
            rt_id = data.get("retest_id")
            if ev_id in excl_evals or (rt_id is not None and rt_id in excl_retests):
                continue
            if (rt_id is None and ev_id in seen_eval_ids) or (rt_id is not None and rt_id in seen_retest_ids):
                continue
        if cutoff is not None and event.timestamp is not None and to_db_utc(event.timestamp) > cutoff:
            continue
        rec_caps = _clean_int_tuple(merged.get("capability_ids") or merged.get("concept_ids") or ())
        rec_family = _clean_str(merged.get("question_family"))
        rec_scenario = _clean_str(merged.get("scenario_key"))
        if not _matches_scope(
            record_goal_id=event.goal_id,
            record_caps=rec_caps,
            record_family=rec_family,
            record_scenario=rec_scenario,
            target_goal_id=goal_id,
            target_caps=target_caps,
            target_family=target_family,
            target_scenario=target_scenario,
        ):
            continue
        ev_obs = event.timestamp
        raw_obs = merged.get("observed_at")
        if isinstance(raw_obs, str) and raw_obs.strip():
            try:
                ev_obs = to_db_utc(datetime.fromisoformat(raw_obs.replace("Z", "+00:00")))
            except ValueError:
                pass
        records.append(ExposureHistoryRecord(
            question_id=merged.get("question_id"),
            question_family=rec_family,
            scenario_key=rec_scenario,
            prompt_text=merged.get("prompt_text"),
            prompt_hash=merged.get("prompt_hash"), template_hash=merged.get("template_hash"),
            prompt_exposed=bool(merged.get("prompt_exposed", True)),
            solution_exposed=bool(merged.get("solution_exposed", False)),
            hint_exposure=_normalize_hint_exposure(merged.get("hint_exposure")),
            source=str(merged.get("exposure_source") or event.source or "unknown"),
            observed_at=ev_obs,
            passed=merged.get("passed") if isinstance(merged.get("passed"), bool) else None,
        ))

    return records


async def classify_db_transfer_attempt(
    db: AsyncSession,
    user_id: int,
    *,
    goal_id: int | None = None,
    capability_ids: Sequence[int] = (),
    question_id: int | None = None,
    prompt_text: str | None = None,
    metadata: QuestionTransferMetadata | Mapping[str, Any] | None = None,
    material_ids: Sequence[int] = (),
    hint_exposure: str = "unknown",
    passed: bool | None = None,
    has_credible_criterion: bool = False,
    observed_at: datetime | None = None,
    before_at: datetime | None = None,
    exclude_evaluation_ids: Sequence[int] = (),
    exclude_retest_ids: Sequence[int] = (),
    exclude_event_ids: Sequence[int] = (),
    exposure_history_complete: bool = True,
) -> TransferClassification:
    """Query owner-scoped exposure history from DB and classify the transfer attempt."""
    meta = QuestionTransferMetadata.from_any(metadata)
    if exposure_history_complete:
        history: list[ExposureHistoryRecord] | None = await query_exposure_history(
            db,
            user_id,
            goal_id=goal_id,
            capability_ids=capability_ids,
            question_family=meta.question_family,
            scenario_key=meta.scenario_key,
            material_ids=material_ids,
            exclude_evaluation_ids=exclude_evaluation_ids,
            exclude_retest_ids=exclude_retest_ids,
            exclude_event_ids=exclude_event_ids,
            before_at=before_at,
        )
    else:
        history = None
    return classify_transfer_attempt(
        question_id=question_id,
        prompt_text=prompt_text,
        metadata=meta,
        exposure_history=history,
        exposure_history_complete=exposure_history_complete,
        hint_exposure=hint_exposure,
        passed=passed,
        has_credible_criterion=has_credible_criterion,
        observed_at=observed_at,
        capability_ids=capability_ids,
    )


def _artifact_submission_fingerprint(
    *,
    scope_key: str,
    goal_id: int | None,
    task_id: int | None,
    capability_ids: Sequence[int],
    artifact_ref: Any,
    criterion_version: str | None,
    verifier_source: str | None,
    covered_criteria: Sequence[str],
    total_criteria: Sequence[str] | int | None,
    verification_passed: bool,
    author_attribution: str | None,
    assistance_level: str | None,
) -> str:
    canonical = _canonical_json({
        "scope_key": scope_key,
        "goal_id": goal_id,
        "task_id": task_id,
        "capability_ids": list(capability_ids),
        "artifact_ref": artifact_ref,
        "criterion_version": criterion_version,
        "verifier_source": str(verifier_source or "").strip().casefold(),
        "covered_criteria": list(_clean_str_tuple(covered_criteria)),
        "total_criteria": (
            total_criteria if isinstance(total_criteria, int) and not isinstance(total_criteria, bool)
            else list(_clean_str_tuple(total_criteria))
        ),
        "verification_passed": bool(verification_passed),
        "author_attribution": str(author_attribution or "").strip().casefold(),
        "assistance_level": str(assistance_level or "unknown").strip().casefold(),
    })
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


async def _validate_optional_goal_task(
    db: AsyncSession,
    user_id: int,
    goal_id: int | None,
    task_id: int | None,
) -> None:
    if goal_id is not None:
        owned_goal = await db.scalar(select(Goal.id).where(Goal.id == int(goal_id), Goal.user_id == int(user_id)))
        if owned_goal is None:
            raise HTTPException(404, "目标不存在")
    if task_id is not None:
        owned_task_goal = await db.scalar(
            select(Task.goal_id)
            .join(Goal, Goal.id == Task.goal_id)
            .where(Task.id == int(task_id), Goal.user_id == int(user_id))
        )
        if owned_task_goal is None or (goal_id is not None and int(owned_task_goal) != int(goal_id)):
            raise HTTPException(404, "任务不存在")


async def _project_artifact_evidence_for_event(
    db: AsyncSession,
    user_id: int,
    event: LearningEvent,
    *,
    as_of: datetime | None = None,
) -> tuple[int, list[int]]:
    data = event.event_data if isinstance(event.event_data, dict) else {}
    if not data.get("projects_ability_evidence"):
        return 0, []
    owned_caps = await _owned_concept_ids(db, user_id, data.get("capability_ids") or ())
    if not owned_caps:
        return 0, []
    score = data.get("evidence_score")
    reliability = float(data.get("evidence_reliability") or 0.0)
    verification = str(data.get("evidence_verification") or "unverified")
    if score is None or verification not in ("verified_correct", "verified_incorrect"):
        return 0, []
    observed_db = to_db_utc(event.timestamp) if event.timestamp is not None else utc_now_db()
    submission_id = str(data.get("submission_id") or "")
    projected = 0
    for cid in owned_caps:
        res = await record_evidence(
            db,
            int(user_id),
            cid,
            "application",
            score=float(score),
            reliability=reliability,
            source_event_id=int(event.id),
            source_type=ARTIFACT_SOURCE,
            source_id=submission_id,
            dimension="real_artifact",
            observed_at=observed_db,
            payload={
                "submission_id": submission_id,
                "scope_key": data.get("scope_key"),
                "artifact_ref": data.get("artifact_ref"),
                "artifact_status": data.get("artifact_status"),
                "criterion_version": data.get("criterion_version"),
                "verifier_source": data.get("verifier_source"),
                "covered_criteria": data.get("proven_criteria") or data.get("covered_criteria") or [],
                "total_criteria_count": data.get("total_criteria_count"),
                "coverage_ratio": data.get("coverage_ratio"),
                "partial_coverage": bool(data.get("partial_coverage")),
                "whole_project_mastery": bool(data.get("whole_project_mastery")),
                "author_attribution": data.get("author_attribution"),
                "assistance_level": data.get("assistance_level"),
                "verification": verification,
                "independent": bool(data.get("independent_completion")),
                "hint_used": False,
                "evidence_dimension": "real_artifact",
                "scenario_novelty": data.get("scenario_novelty", "unknown"),
                "delay_days": data.get("delay_days"),
            },
        )
        if res.get("created"):
            projected += 1
        effective_as_of = max(observed_db, to_db_utc(as_of) if as_of is not None else utc_now_db())
        if effective_as_of > utc_now_db():
            await recompute_concept_state(db, int(user_id), cid, as_of=effective_as_of, persist=True)
    return projected, owned_caps


async def record_artifact_verification(
    db: AsyncSession,
    user_id: int,
    *,
    scope_key: str,
    goal_id: int | None = None,
    task_id: int | None = None,
    capability_ids: Sequence[int],
    artifact_ref: str | Mapping[str, Any] | None,
    submission_id: str,
    criterion_version: str | None,
    verifier_source: str | None,
    covered_criteria: Sequence[str] | None,
    total_criteria: Sequence[str] | int | None,
    verification_passed: bool,
    author_attribution: str | None,
    assistance_level: str | None,
    observed_at: datetime,
    delay_days: float | int | None = None,
    scenario_novelty: str = "unknown",
) -> dict[str, Any]:
    """Verify and record a real-artifact / open-task submission with strict idempotency on ``submission_id``."""
    uid = int(user_id)
    clean_submission_id = str(submission_id or "").strip()
    if not clean_submission_id or len(clean_submission_id) > 120:
        raise ValueError("submission_id 不能为空且长度不超过 120")
    clean_scope = str(scope_key or "").strip()[:120]
    if not clean_scope:
        raise ValueError("scope_key 不能为空")

    await lock_user_mutation(db, uid)
    await _validate_optional_goal_task(db, uid, goal_id, task_id)
    owned_caps = await _owned_concept_ids(db, uid, capability_ids)
    observed_db = to_db_utc(observed_at)

    dedupe_key = f"artifact_submission:{clean_submission_id}"
    revoke_key = f"artifact_revoked:{clean_submission_id}"
    fingerprint = _artifact_submission_fingerprint(
        scope_key=clean_scope,
        goal_id=goal_id,
        task_id=task_id,
        capability_ids=owned_caps,
        artifact_ref=artifact_ref,
        criterion_version=_clean_str(criterion_version, max_length=64),
        verifier_source=verifier_source,
        covered_criteria=covered_criteria or (),
        total_criteria=total_criteria,
        verification_passed=verification_passed,
        author_attribution=author_attribution,
        assistance_level=assistance_level,
    )

    existing = await db.scalar(
        select(LearningEvent).where(
            LearningEvent.user_id == uid,
            LearningEvent.event_type == ARTIFACT_VERIFIED_EVENT,
            LearningEvent.dedupe_key == dedupe_key,
        )
    )
    if existing is not None:
        existing_data = existing.event_data if isinstance(existing.event_data, dict) else {}
        if existing_data.get("submission_fingerprint") != fingerprint:
            raise HTTPException(409, "作品提交编号已用于另一份核验记录")
        revoked_event = await db.scalar(
            select(LearningEvent).where(
                LearningEvent.user_id == uid,
                LearningEvent.event_type == ARTIFACT_REVOKED_EVENT,
                LearningEvent.dedupe_key == revoke_key,
            )
        )
        return {
            **existing_data,
            "event_id": existing.id,
            "created": False,
            "idempotent_replay": True,
            "revoked": revoked_event is not None,
            "revocation_event_id": revoked_event.id if revoked_event is not None else None,
        }

    decision = evaluate_artifact_verification(
        artifact_ref=artifact_ref,
        criterion_version=criterion_version,
        verifier_source=verifier_source,
        covered_criteria=covered_criteria,
        total_criteria=total_criteria,
        verification_passed=verification_passed,
        author_attribution=author_attribution,
        assistance_level=assistance_level,
        capability_ids=owned_caps,
        delay_days=delay_days,
        scenario_novelty=scenario_novelty,
    )

    total_list = (
        None if (isinstance(total_criteria, int) and not isinstance(total_criteria, bool))
        else list(_clean_str_tuple(total_criteria))
    )
    payload = {
        "submission_id": clean_submission_id,
        "submission_fingerprint": fingerprint,
        "scope_key": clean_scope,
        "goal_id": goal_id,
        "task_id": task_id,
        "capability_ids": owned_caps,
        "artifact_ref": artifact_ref,
        "criterion_version": _clean_str(criterion_version, max_length=64),
        "verifier_source": str(verifier_source or "").strip().casefold(),
        "covered_criteria": list(_clean_str_tuple(covered_criteria)),
        "total_criteria": total_list if total_list is not None else decision.total_criteria_count,
        "verification_passed": bool(verification_passed),
        "author_attribution": str(author_attribution or "").strip().casefold(),
        "assistance_level": str(assistance_level or "unknown").strip().casefold(),
        "observed_at": to_utc_iso(observed_db),
        **decision.to_dict(),
    }

    recorded = await record_learning_event(
        db,
        uid,
        ARTIFACT_VERIFIED_EVENT,
        source=ARTIFACT_SOURCE,
        payload=payload,
        goal_id=goal_id,
        task_id=task_id,
        dedupe_key=dedupe_key,
        occurred_at=observed_db,
        event_category=EventCategory.PRACTICE,
    )
    event = await db.get(LearningEvent, recorded["id"])
    projected_rows, projected_caps = await _project_artifact_evidence_for_event(
        db, uid, event, as_of=observed_db,
    )
    await db.flush()
    return {
        **payload,
        "event_id": int(recorded["id"]),
        "created": True,
        "idempotent_replay": False,
        "revoked": False,
        "projected_evidence_rows": projected_rows,
        "projected_capability_ids": projected_caps,
    }


async def revoke_artifact_verification(
    db: AsyncSession,
    user_id: int,
    submission_id: str,
    *,
    reason: str | None = None,
    revoked_at: datetime | None = None,
    task_id: int | None = None,
) -> dict[str, Any]:
    """Revoke a previously recorded artifact verification via append-only event & projection recompute.

    NEVER mutates the historical ``artifact.verified`` event row and NEVER alters unrelated valid evidence.
    """
    uid = int(user_id)
    clean_submission_id = str(submission_id or "").strip()
    if not clean_submission_id:
        raise HTTPException(404, "作品核验记录不存在")

    await lock_user_mutation(db, uid)
    dedupe_key = f"artifact_submission:{clean_submission_id}"
    revoke_key = f"artifact_revoked:{clean_submission_id}"

    original = await db.scalar(
        select(LearningEvent).where(
            LearningEvent.user_id == uid,
            LearningEvent.event_type == ARTIFACT_VERIFIED_EVENT,
            LearningEvent.source == ARTIFACT_SOURCE,
            LearningEvent.dedupe_key == dedupe_key,
        )
    )
    if original is None and task_id is not None:
        original = await db.scalar(select(LearningEvent).where(
            LearningEvent.user_id == uid, LearningEvent.event_type == ARTIFACT_SUBMITTED_EVENT,
            LearningEvent.source == ARTIFACT_SOURCE, LearningEvent.dedupe_key == dedupe_key,
        ))
    if original is None or (task_id is not None and original.task_id != task_id):
        raise HTTPException(404, "作品核验记录不存在")

    existing_revoke = await db.scalar(
        select(LearningEvent).where(
            LearningEvent.user_id == uid,
            LearningEvent.event_type == ARTIFACT_REVOKED_EVENT,
            LearningEvent.dedupe_key == revoke_key,
        )
    )
    already_revoked = existing_revoke is not None
    orig_data = original.event_data if isinstance(original.event_data, dict) else {}
    revoked_db = to_db_utc(revoked_at) if revoked_at is not None else utc_now_db()

    if existing_revoke is None:
        rev_recorded = await record_learning_event(
            db,
            uid,
            ARTIFACT_REVOKED_EVENT,
            source=ARTIFACT_SOURCE,
            payload={
                "submission_id": clean_submission_id,
                "revoked_event_id": int(original.id),
                "scope_key": orig_data.get("scope_key"),
                "capability_ids": orig_data.get("capability_ids") or [],
                "reason": _clean_str(reason, max_length=200) or "revoked",
                "revoked_at": to_utc_iso(revoked_db),
            },
            goal_id=original.goal_id,
            task_id=original.task_id,
            dedupe_key=revoke_key,
            occurred_at=revoked_db,
            event_category=EventCategory.PRACTICE,
        )
        revocation_event_id = int(rev_recorded["id"])
    else:
        revocation_event_id = int(existing_revoke.id)

    # Remove ONLY derived LearnerEvidence rows projected by this exact revoked submission.
    derived_rows = list(await db.scalars(
        select(LearnerEvidence).where(
            LearnerEvidence.user_id == uid,
            LearnerEvidence.source_type == ARTIFACT_SOURCE,
            LearnerEvidence.source_event_id == int(original.id),
        )
    ))
    affected_concepts: set[int] = {int(row.concept_id) for row in derived_rows}
    for cid in await _owned_concept_ids(db, uid, orig_data.get("capability_ids") or ()):
        affected_concepts.add(cid)

    deleted_evidence_rows = 0
    for row in derived_rows:
        await db.delete(row)
        deleted_evidence_rows += 1
    await db.flush()

    # Recompute derived UserConceptState for affected concepts, preserving all unrelated valid evidence.
    recomputed_states: dict[int, dict[str, Any]] = {}
    for cid in sorted(affected_concepts):
        latest_remaining = await db.scalar(
            select(LearnerEvidence.observed_at)
            .where(LearnerEvidence.user_id == uid, LearnerEvidence.concept_id == cid)
            .order_by(LearnerEvidence.observed_at.desc())
            .limit(1)
        )
        as_of_candidates = [utc_now_db(), revoked_db]
        if original.timestamp is not None:
            as_of_candidates.append(to_db_utc(original.timestamp))
        if latest_remaining is not None:
            as_of_candidates.append(to_db_utc(latest_remaining))
        recomputed_states[cid] = await recompute_concept_state(
            db, uid, cid, as_of=max(as_of_candidates), persist=True,
        )

    await db.flush()
    return {
        "revoked": True,
        "already_revoked": already_revoked,
        "submission_id": clean_submission_id,
        "original_event_id": int(original.id),
        "revocation_event_id": revocation_event_id,
        "deleted_evidence_rows": deleted_evidence_rows,
        "recomputed_capability_ids": sorted(affected_concepts),
        "derived_states": recomputed_states,
    }


async def rebuild_artifact_projections(
    db: AsyncSession,
    user_id: int,
    *,
    capability_ids: Sequence[int] | None = None,
    task_id: int | None = None,
    as_of: datetime | None = None,
) -> dict[str, Any]:
    """Deterministically rebuild derived artifact LearnerEvidence & UserConceptState from ledger events."""
    uid = int(user_id)
    await lock_user_mutation(db, uid)
    scoped_caps = set(await _owned_concept_ids(db, uid, capability_ids)) if capability_ids is not None else None

    ledger = select(LearningEvent).where(LearningEvent.user_id == uid, LearningEvent.source == ARTIFACT_SOURCE)
    if task_id is not None:
        ledger = ledger.where(LearningEvent.task_id == task_id)
    verified_events = list(await db.scalars(
        ledger.where(LearningEvent.event_type == ARTIFACT_VERIFIED_EVENT)
        .order_by(LearningEvent.timestamp.asc(), LearningEvent.id.asc())
    ))
    revoked_events = list(await db.scalars(
        ledger.where(LearningEvent.event_type == ARTIFACT_REVOKED_EVENT)
        .order_by(LearningEvent.timestamp.asc(), LearningEvent.id.asc())
    ))
    revoked_submissions = {
        str((ev.event_data or {}).get("submission_id") or "")
        for ev in revoked_events
        if (ev.event_data or {}).get("submission_id")
    }

    del_stmt = select(LearnerEvidence.concept_id).where(
        LearnerEvidence.user_id == uid,
        LearnerEvidence.source_type == ARTIFACT_SOURCE,
    )
    if scoped_caps is not None:
        del_stmt = del_stmt.where(LearnerEvidence.concept_id.in_(scoped_caps))
    if task_id is not None:
        del_stmt = del_stmt.where(LearnerEvidence.source_event_id.in_([ev.id for ev in verified_events]))
    affected_concepts: set[int] = {int(cid) for cid in (await db.scalars(del_stmt)).all()}

    delete_clause = delete(LearnerEvidence).where(
        LearnerEvidence.user_id == uid,
        LearnerEvidence.source_type == ARTIFACT_SOURCE,
    )
    if scoped_caps is not None:
        delete_clause = delete_clause.where(LearnerEvidence.concept_id.in_(scoped_caps))
    if task_id is not None:
        delete_clause = delete_clause.where(LearnerEvidence.source_event_id.in_([ev.id for ev in verified_events]))
    await db.execute(delete_clause)
    await db.flush()

    replayed = 0
    skipped_revoked = 0
    projected_rows = 0
    active_submissions: list[str] = []
    max_ts = to_db_utc(as_of) if as_of is not None else utc_now_db()

    for ev in verified_events:
        data = ev.event_data if isinstance(ev.event_data, dict) else {}
        sub_id = str(data.get("submission_id") or "")
        ev_caps = await _owned_concept_ids(db, uid, data.get("capability_ids") or ())
        if scoped_caps is not None and not set(ev_caps).intersection(scoped_caps):
            continue
        affected_concepts.update(ev_caps if scoped_caps is None else set(ev_caps).intersection(scoped_caps))
        if ev.timestamp is not None and to_db_utc(ev.timestamp) > max_ts:
            max_ts = to_db_utc(ev.timestamp)
        if sub_id in revoked_submissions:
            skipped_revoked += 1
            continue
        active_submissions.append(sub_id)
        replayed += 1
        if scoped_caps is None:
            added, _ = await _project_artifact_evidence_for_event(db, uid, ev, as_of=max_ts)
            projected_rows += added
        else:
            # Scoped rebuild: project only scoped concepts
            if data.get("projects_ability_evidence") and data.get("evidence_score") is not None:
                verification = str(data.get("evidence_verification") or "unverified")
                if verification in ("verified_correct", "verified_incorrect"):
                    observed_db = to_db_utc(ev.timestamp) if ev.timestamp is not None else utc_now_db()
                    for cid in sorted(set(ev_caps).intersection(scoped_caps)):
                        res = await record_evidence(
                            db,
                            uid,
                            cid,
                            "application",
                            score=float(data["evidence_score"]),
                            reliability=float(data.get("evidence_reliability") or 0.0),
                            source_event_id=int(ev.id),
                            source_type=ARTIFACT_SOURCE,
                            source_id=sub_id,
                            dimension="real_artifact",
                            observed_at=observed_db,
                            payload={
                                "submission_id": sub_id,
                                "scope_key": data.get("scope_key"),
                                "artifact_ref": data.get("artifact_ref"),
                                "artifact_status": data.get("artifact_status"),
                                "criterion_version": data.get("criterion_version"),
                                "verifier_source": data.get("verifier_source"),
                                "covered_criteria": data.get("proven_criteria") or data.get("covered_criteria") or [],
                                "total_criteria_count": data.get("total_criteria_count"),
                                "coverage_ratio": data.get("coverage_ratio"),
                                "partial_coverage": bool(data.get("partial_coverage")),
                                "whole_project_mastery": bool(data.get("whole_project_mastery")),
                                "author_attribution": data.get("author_attribution"),
                                "assistance_level": data.get("assistance_level"),
                                "verification": verification,
                                "independent": bool(data.get("independent_completion")),
                                "hint_used": False,
                                "evidence_dimension": "real_artifact",
                                "scenario_novelty": data.get("scenario_novelty", "unknown"),
                                "delay_days": data.get("delay_days"),
                            },
                        )
                        if res.get("created"):
                            projected_rows += 1

    recomputed_states: dict[int, dict[str, Any]] = {}
    for cid in sorted(affected_concepts):
        latest_row = await db.scalar(
            select(LearnerEvidence.observed_at)
            .where(LearnerEvidence.user_id == uid, LearnerEvidence.concept_id == cid)
            .order_by(LearnerEvidence.observed_at.desc())
            .limit(1)
        )
        effective_as_of = max(max_ts, to_db_utc(latest_row)) if latest_row is not None else max_ts
        recomputed_states[cid] = await recompute_concept_state(
            db, uid, cid, as_of=effective_as_of, persist=True,
        )

    await db.flush()
    return {
        "replayed_events": replayed,
        "skipped_revoked": skipped_revoked,
        "projected_evidence_rows": projected_rows,
        "recomputed_capability_ids": sorted(affected_concepts),
        "active_submissions": active_submissions,
        "revoked_submissions": sorted(revoked_submissions),
        "derived_states": recomputed_states,
    }


async def list_artifact_verifications(
    db: AsyncSession,
    user_id: int,
    *,
    scope_key: str | None = None,
    goal_id: int | None = None,
    task_id: int | None = None,
    capability_id: int | None = None,
    include_revoked: bool = False,
) -> list[dict[str, Any]]:
    """List artifact verification records with append-only revocation status joined at read time."""
    uid = int(user_id)
    ledger = select(LearningEvent).where(LearningEvent.user_id == uid, LearningEvent.source == ARTIFACT_SOURCE)
    if task_id is not None:
        ledger = ledger.where(LearningEvent.task_id == task_id)
    if goal_id is not None:
        ledger = ledger.where(LearningEvent.goal_id == goal_id)
    kinds = [ARTIFACT_VERIFIED_EVENT] if task_id is None else [ARTIFACT_SUBMITTED_EVENT, ARTIFACT_VERIFIED_EVENT]
    versions = await db.scalars(ledger.where(LearningEvent.event_type.in_(kinds)).order_by(LearningEvent.id))
    verified_events = {ev.dedupe_key: ev for ev in versions}.values()
    revoked_map: dict[str, int] = {}
    for rev in (await db.scalars(
        ledger.where(LearningEvent.event_type == ARTIFACT_REVOKED_EVENT)
    )).all():
        sub_id = str((rev.event_data or {}).get("submission_id") or "")
        if sub_id:
            revoked_map[sub_id] = int(rev.id)

    items: list[dict[str, Any]] = []
    for ev in verified_events:
        data = dict(ev.event_data or {})
        sub_id = str(data.get("submission_id") or "")
        is_revoked = sub_id in revoked_map
        if is_revoked and not include_revoked:
            continue
        if scope_key is not None and data.get("scope_key") != scope_key:
            continue
        if goal_id is not None and data.get("goal_id") != goal_id:
            continue
        if capability_id is not None and int(capability_id) not in (data.get("capability_ids") or ()):
            continue
        items.append({
            **data,
            "event_id": int(ev.id),
            "revoked": is_revoked,
            "revocation_event_id": revoked_map.get(sub_id),
        })
    return items


async def _task_review_basis(db: AsyncSession, uid: int, task: Task) -> tuple[str, list[int]]:
    # Do not infer ability from the learner's rubric, evaluation score or link text.
    caps = list(await db.scalars(select(Concept.id).join(ConceptLink, ConceptLink.concept_id == Concept.id)
        .join(Chapter, Chapter.id == ConceptLink.target_id).join(Material, Material.id == Chapter.material_id)
        .where(Concept.user_id == uid, Concept.review_status == "confirmed", ConceptLink.user_id == uid,
               ConceptLink.target_type == "chapter", Chapter.id == task.chapter_id, Material.user_id == uid)
        .order_by(Concept.id).limit(2))) if task.chapter_id else []
    if len(caps) != 1:
        caps = []
    basis = [task.goal_id, task.id, task.chapter_id, task.title, task.description, ARTIFACT_CRITERIA, caps]
    return "task-v1-" + hashlib.sha256(_canonical_json(basis).encode()).hexdigest()[:20], caps


async def submit_task_artifact(
    db: AsyncSession, uid: int, task_id: int, *, artifact_ref: str, evaluation_id: int | None,
) -> dict:
    """Keep the versioned work reference separate from both AI feedback and the later verdict."""
    await lock_user_mutation(db, uid)
    task, goal = await owned_task(db, uid, task_id)
    if evaluation_id is not None and not await db.scalar(select(OutputEvaluation.id).where(
        OutputEvaluation.id == evaluation_id, OutputEvaluation.task_id == task.id, OutputEvaluation.user_id == uid,
        OutputEvaluation.output_text.is_not(None),
    )):
        raise HTTPException(404, "本任务的产出记录不存在")
    version, caps = await _task_review_basis(db, uid, task)
    sid = hmac.digest(settings.SECRET_KEY.encode(), _canonical_json(
        ["artifact_submission_v1", uid, task_id, artifact_ref],
    ).encode(), "sha256").hex()
    payload = {
        "submission_id": sid, "scope_key": f"task:{task_id}", "task_id": task_id, "goal_id": goal.id,
        "capability_ids": caps, "artifact_ref": {"uri": artifact_ref, "evaluation_id": evaluation_id},
        "artifact_status": "awaiting_review", "formal_pass": False, "criterion_version": version,
        "total_criteria": list(ARTIFACT_CRITERIA), "result_verified": False, "independence_status": "unknown",
    }
    record = await record_learning_event(db, uid, ARTIFACT_SUBMITTED_EVENT, source=ARTIFACT_SOURCE,
        goal_id=goal.id, task_id=task.id, payload=payload, dedupe_key=f"artifact_submission:{sid}",
        event_category=EventCategory.PRACTICE)
    if record["payload"] != payload:
        raise HTTPException(409, "该作品已提交，请使用新版本的作品引用")
    items = await list_artifact_verifications(db, uid, task_id=task.id, include_revoked=True)
    return next(item for item in items if item["submission_id"] == sid)


async def review_task_artifact(
    db: AsyncSession, reviewer_id: int, sid: str, *, criterion_version: str, review_ref: str, artifact_ref: str,
    covered_criteria: Sequence[str], verification_passed: bool, author_attribution: str, assistance_level: str,
) -> dict:
    """Called only by the authenticated reviewer endpoint with the owner's opaque submission code."""
    original = await db.scalar(select(LearningEvent).where(
        LearningEvent.source == ARTIFACT_SOURCE, LearningEvent.event_type == ARTIFACT_SUBMITTED_EVENT,
        LearningEvent.dedupe_key == f"artifact_submission:{sid}",
    ))
    if original is None:
        raise HTTPException(404, "作品提交不存在")
    uid = original.user_id
    if reviewer_id == uid:
        raise HTTPException(403, "不能核验自己的作品")
    await _lock_projection_users(db, [uid])
    await lock_user_mutation(db, uid)
    task, goal = await owned_task(db, uid, original.task_id)
    data = original.event_data
    if artifact_ref != data["artifact_ref"]["uri"]:
        raise HTTPException(409, "作品版本与原始提交不一致")
    version, caps = await _task_review_basis(db, uid, task)
    if version != criterion_version or version != data["criterion_version"] or original.goal_id != goal.id:
        raise HTTPException(409, "作品验收条件已变更")
    if await db.scalar(select(LearningEvent.id).where(
        LearningEvent.user_id == uid, LearningEvent.event_type == ARTIFACT_REVOKED_EVENT,
        LearningEvent.dedupe_key == f"artifact_revoked:{sid}",
    )):
        raise HTTPException(409, "该作品已撤回")
    if not set(covered_criteria).issubset(ARTIFACT_CRITERIA):
        raise HTTPException(422, "只能核验本任务的既定判据")
    ref = {**data["artifact_ref"], "reviewer_id": reviewer_id, "review_ref": review_ref,
           "submission_event_id": original.id}
    if review_ref == ref["uri"]:
        raise HTTPException(422, "请提供独立的核验记录引用")
    return await record_artifact_verification(
        db, uid, scope_key=data["scope_key"], goal_id=goal.id, task_id=task.id, capability_ids=caps,
        artifact_ref=ref, submission_id=sid, criterion_version=version, verifier_source="human_rubric_review",
        covered_criteria=[key for key in ARTIFACT_CRITERIA if key in covered_criteria], total_criteria=ARTIFACT_CRITERIA,
        verification_passed=verification_passed, author_attribution=author_attribution,
        assistance_level=assistance_level, observed_at=utc_now_db(),
    )
