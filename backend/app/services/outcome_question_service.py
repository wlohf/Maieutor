"""Owner-scoped, versioned question snapshots for first-party assessment."""
from __future__ import annotations

import hmac
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.concept import Concept, ConceptAlias, ConceptLink
from app.models.goal import Goal, Task
from app.models.material import Chapter, Material
from app.models.outcome import GoalOutcomePolicy, OutcomeRetest
from app.models.progress import OutputEvaluation
from app.models.question import Question
from app.services.cross_domain_transfer_service import prepare_interleaving_discrimination
from app.utils.sync import _canonical_json

FIRST_PARTY_OUTCOME = "first_party_outcome_v1"
OBJECTIVE_SCORING_VERSION = "objective_answer_key_v1"
_OBJECTIVE_MODES = {"past_exam", "source_based"}
OBJECTIVE_QUESTION_TYPES = frozenset({"choice", "fill_blank"})
TRANSFER_META_MARKER_PREFIX = "<!-- mnemox_transfer_meta:"
TRANSFER_META_MARKER_SUFFIX = " -->"
_TRANSFER_META_MARKER_RE = re.compile(r"<!--\s*mnemox_transfer_meta:(\{.*?\})\s*-->", re.DOTALL)
_UNVERIFIED_TAG_SOURCES = frozenset({
    "model", "ai", "llm", "model_suggested", "auto", "unverified", "heuristic", "predicted",
})
_TRANSFER_META_KEYS = (
    "question_family",
    "scenario_key",
    "constraints",
    "criterion_version",
    "method_hint_hidden",
    "tags_verified",
    "metadata_source",
    "tag_source",
)


def _clean_optional_str(value: Any, *, max_length: int = 120) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.strip().split())
    if not cleaned:
        return None
    return cleaned[:max_length]


def _clean_constraints(value: Any) -> tuple[str, ...]:
    if value is None:
        return ()
    raw_items = [value] if isinstance(value, str) else list(value) if isinstance(value, (list, tuple, set)) else []
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in raw_items:
        text = _clean_optional_str(item, max_length=160)
        if text and text not in seen:
            seen.add(text)
            cleaned.append(text)
    return tuple(cleaned)


def _parse_explanation_metadata(explanation: str | None) -> dict[str, Any]:
    if not isinstance(explanation, str) or not explanation.strip():
        return {}
    match = _TRANSFER_META_MARKER_RE.search(explanation)
    if match:
        try:
            parsed = json.loads(match.group(1))
            if isinstance(parsed, dict):
                return parsed
        except (TypeError, ValueError):
            return {}
    stripped = explanation.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                nested = parsed.get("transfer_meta") or parsed.get("assessment_meta")
                if isinstance(nested, dict):
                    return nested
        except (TypeError, ValueError):
            return {}
    return {}


def _extract_dict_metadata(container: Any) -> dict[str, Any]:
    if not isinstance(container, Mapping):
        return {}
    for nested_key in ("transfer_meta", "assessment_meta"):
        nested = container.get(nested_key)
        if isinstance(nested, Mapping):
            return dict(nested)
    if any(key in container for key in _TRANSFER_META_KEYS):
        return {key: container[key] for key in _TRANSFER_META_KEYS if key in container}
    return {}


def encode_question_transfer_metadata(
    metadata: Mapping[str, Any],
    *,
    explanation: str | None = None,
) -> str:
    """Encode a bank-side review. Imported explanation text alone cannot attest a review."""
    normalized = extract_question_transfer_metadata(None, source_metadata=metadata)
    payload = {
        "question_family": normalized["question_family"],
        "scenario_key": normalized["scenario_key"],
        "constraints": list(normalized["constraints"]),
        "criterion_version": normalized["criterion_version"],
        "method_hint_hidden": normalized["method_hint_hidden"],
        "tags_verified": normalized["tags_verified"],
        "metadata_source": normalized["metadata_source"],
    }
    if payload["tags_verified"]:
        payload["review_signature"] = _review_signature(payload)
    base = _TRANSFER_META_MARKER_RE.sub("", explanation or "").strip()
    marker = f"{TRANSFER_META_MARKER_PREFIX}{json.dumps(payload, ensure_ascii=False, sort_keys=True)}{TRANSFER_META_MARKER_SUFFIX}"
    return f"{base}\n{marker}" if base else marker


def _review_signature(metadata: Mapping[str, Any]) -> str:
    return hmac.digest(settings.SECRET_KEY.encode(), _canonical_json(
        ["bank_review_v1", {**metadata, "constraints": sorted(metadata["constraints"])}],
    ).encode(), "sha256").hex()


def public_explanation(question: Question) -> str | None:
    text = question.explanation
    if not text:
        return text
    if _TRANSFER_META_MARKER_RE.search(text):
        return _TRANSFER_META_MARKER_RE.sub("", text).strip() or None
    return None if _parse_explanation_metadata(text) else text


def extract_question_transfer_metadata(
    question: Question | None,
    *,
    source_metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Extract normalized optional transfer metadata. Unverified tags NEVER elevate novelty."""
    merged: dict[str, Any] = {}
    if question is not None:
        merged.update(_parse_explanation_metadata(getattr(question, "explanation", None)))
        merged.update(_extract_dict_metadata(getattr(question, "options", None)))
    if source_metadata is not None:
        merged.update(_extract_dict_metadata(source_metadata))

    question_family = _clean_optional_str(merged.get("question_family"), max_length=120)
    scenario_key = _clean_optional_str(merged.get("scenario_key"), max_length=120)
    constraints = _clean_constraints(merged.get("constraints"))
    criterion_version = _clean_optional_str(merged.get("criterion_version"), max_length=64)
    raw_hidden = merged.get("method_hint_hidden")
    method_hint_hidden = raw_hidden if isinstance(raw_hidden, bool) else None

    raw_source = _clean_optional_str(
        merged.get("metadata_source") or merged.get("tag_source"), max_length=48,
    )
    metadata_source = (raw_source or ("verified_bank" if merged.get("tags_verified") is True else "none")).casefold()
    # Unverified or model-suggested tags can NEVER claim verified novelty.
    tags_verified = bool(merged.get("tags_verified") is True and metadata_source not in _UNVERIFIED_TAG_SOURCES)

    normalized = {
        "question_family": question_family,
        "scenario_key": scenario_key,
        "constraints": constraints,
        "criterion_version": criterion_version,
        "method_hint_hidden": method_hint_hidden,
        "tags_verified": tags_verified,
        "metadata_source": metadata_source,
    }
    if question is not None and tags_verified:
        proof = merged.get("review_signature")
        if not isinstance(proof, str) or not hmac.compare_digest(proof.encode(), _review_signature(normalized).encode()):
            normalized.update(tags_verified=False, metadata_source="unverified")
    return normalized


def outcome_question_revision(
    user_id: int, material_id: int, content_hash: str | None, file_hash: str | None,
    question: Question, metadata: Mapping[str, Any] | None = None,
) -> str:
    """One signed snapshot for listing, pinned retests and submission; preserve legacy bytes."""
    parts = [user_id, material_id, content_hash, file_hash, question.chapter_id, question.id,
             question.question_type, question.content, question.options, question.answer]
    meta = metadata if metadata is not None else extract_question_transfer_metadata(question)
    if (meta["criterion_version"] or meta["tags_verified"] or meta["question_family"] or meta["scenario_key"]
            or meta["constraints"] or meta["method_hint_hidden"] is not None or meta["metadata_source"] != "none"):
        parts.append({"transfer_v1": {**meta, "constraints": sorted(meta["constraints"])}})
    return hmac.digest(settings.SECRET_KEY.encode(), _canonical_json(parts).encode(), "sha256").hex()


@dataclass(frozen=True)
class OutcomeQuestion:
    question: Question
    material_id: int
    revision: str
    has_answer_key: bool
    question_family: str | None = None
    scenario_key: str | None = None
    constraints: tuple[str, ...] = ()
    criterion_version: str | None = None
    method_hint_hidden: bool | None = None
    tags_verified: bool = False
    metadata_source: str = "none"

    def reference(self) -> dict:
        return {
            "type": "goal_question_bank",
            "question_id": self.question.id,
            "chapter_id": self.question.chapter_id,
            "material_id": self.material_id,
            "revision": self.revision,
        }

    def transfer_metadata(self) -> dict[str, Any]:
        return {
            "question_family": self.question_family,
            "scenario_key": self.scenario_key,
            "constraints": list(self.constraints),
            "criterion_version": self.criterion_version,
            "method_hint_hidden": self.method_hint_hidden,
            "tags_verified": bool(self.tags_verified),
            "metadata_source": self.metadata_source,
        }

    def has_transfer_metadata(self) -> bool:
        return any((
            self.question_family is not None,
            self.scenario_key is not None,
            bool(self.constraints),
            self.criterion_version is not None,
            self.method_hint_hidden is not None,
            self.tags_verified,
            self.metadata_source not in ("", "none"),
        ))

    @property
    def public_options(self) -> list[str] | None:
        # A stored structured option may contain answer annotations.
        options = self.question.options
        return options if isinstance(options, list) and all(isinstance(option, str) for option in options) else None

    def view(self) -> dict:
        data = {
            **self.reference(),
            "question_type": self.question.question_type,
            "question_text": self.question.content,
            "options": self.public_options,
            "has_answer_key": self.has_answer_key,
        }
        if self.has_transfer_metadata():
            data.update(self.transfer_metadata())
        return data


def assessment_chapter_id(task_chapter_id, task_material_id, goal_material_id, bank_id):
    """A chapter narrows its own book, never a separately selected exam bank."""
    if (bank_id and task_material_id and bank_id != task_material_id
            and goal_material_id in (None, task_material_id)):
        return None
    return task_chapter_id


async def scoped_question_chapter(db, uid, task, goal, policy):
    bank_id = policy.source_material_id if policy else None
    if not task or not task.chapter_id or not bank_id or goal.material_id == bank_id:
        return task.chapter_id if task else None
    task_mid = await db.scalar(select(Material.id).join(Chapter, Chapter.material_id == Material.id).where(
        Material.user_id == uid, Chapter.id == task.chapter_id))
    return assessment_chapter_id(task.chapter_id, task_mid, goal.material_id, bank_id)


async def outcome_questions(
    db: AsyncSession,
    user_id: int,
    task: Task,
    goal: Goal,
    policy: GoalOutcomePolicy | None,
    *,
    question_id: int | None = None,
    question_ids: set[int] | None = None,
    limit: int | None = None,
    after_id: int = 0,
    lock_source: bool = False,
) -> list[OutcomeQuestion]:
    configured_id = policy.source_material_id if policy is not None else None
    material_id = configured_id or goal.material_id
    if material_id is None and task.chapter_id is None:
        return []
    query = (
        select(Question, Material.id, Material.content_hash, Material.file_hash)
        .join(Chapter, Chapter.id == Question.chapter_id)
        .join(Material, Material.id == Chapter.material_id)
        .where(Question.user_id == user_id, Material.user_id == user_id)
        .order_by(Question.id)
    )
    if material_id is not None:
        query = query.where(Material.id == material_id)
    chapter_id = await scoped_question_chapter(db, user_id, task, goal, policy)
    if chapter_id is not None:
        query = query.where(Chapter.id == chapter_id)
    if question_id is not None:
        query = query.where(Question.id == question_id)
    if question_ids is not None:
        query = query.where(Question.id.in_(question_ids))
    if after_id:
        query = query.where(Question.id > after_id)
    if limit is not None:
        query = query.limit(limit)
    if lock_source:
        query = query.with_for_update(read=True, of=(Question, Material))
    rows = (await db.execute(query)).all()
    # Short objective keys must not be discoverable by guessing the digest
    # inputs from the public question. Sign a server-side version snapshot.
    results: list[OutcomeQuestion] = []
    for question, row_material_id, content_hash, file_hash in rows:
        meta = extract_question_transfer_metadata(question)
        results.append(
            OutcomeQuestion(
                question=question,
                material_id=row_material_id,
                revision=outcome_question_revision(user_id, row_material_id, content_hash, file_hash, question, meta),
                has_answer_key=bool(
                    policy and policy.mode in _OBJECTIVE_MODES and configured_id == row_material_id
                    and question.question_type in OBJECTIVE_QUESTION_TYPES and question.answer and question.answer.strip()
                ),
                question_family=meta["question_family"],
                scenario_key=meta["scenario_key"],
                constraints=meta["constraints"],
                criterion_version=meta["criterion_version"],
                method_hint_hidden=meta["method_hint_hidden"],
                tags_verified=meta["tags_verified"],
                metadata_source=meta["metadata_source"],
            )
        )
    return results


async def task_discrimination(
    db: AsyncSession, uid: int, task: Task, goal: Goal, policy: GoalOutcomePolicy | None,
) -> dict:
    """C28: reuse already graded examples from a real within-task method confusion."""
    unavailable = {"mode": "unavailable", "grants_mastery": False, "prompts": [], "worked_examples": []}
    if not policy or policy.mode not in _OBJECTIVE_MODES:
        return unavailable
    reserved = select(OutcomeRetest.question_id).where(
        OutcomeRetest.user_id == uid, OutcomeRetest.question_id.is_not(None),
        OutcomeRetest.status.in_(("scheduled", "needs_question")),
    )
    # Limit the query to the current task, then recheck live bank revisions in one batch.
    attempts = list(await db.scalars(select(OutputEvaluation).where(
        OutputEvaluation.user_id == uid, OutputEvaluation.task_id == task.id,
        OutputEvaluation.assessment_meta["flow"].as_string() == FIRST_PARTY_OUTCOME,
        OutputEvaluation.grounding == "answer_key", OutputEvaluation.score.in_((0, 100)),
        OutputEvaluation.source_ref["question_id"].as_integer().not_in(reserved),
    ).order_by(OutputEvaluation.id.desc()).limit(60)))
    qids = {a.source_ref["question_id"] for a in attempts}
    if len(qids) < 2:
        return unavailable
    sources = await outcome_questions(db, uid, task, goal, policy, question_ids=qids)
    by_id = {s.question.id: s for s in sources if s.has_answer_key and s.question.question_type == "fill_blank"}
    links = (await db.execute(select(ConceptLink.target_id, Concept.id, Concept.name, Concept.domain_tag)
        .join(Concept, Concept.id == ConceptLink.concept_id).where(
            Concept.user_id == uid, Concept.review_status == "confirmed", ConceptLink.user_id == uid,
            ConceptLink.target_type == "question", ConceptLink.target_id.in_(qids),
        ))).all()
    concepts = {}
    for row in links:
        # A new second link makes the old one-to-one mapping ambiguous.
        concepts[row.target_id] = None if row.target_id in concepts else row
    aliases: dict[int, set[str]] = {}
    for cid, alias in await db.execute(select(ConceptAlias.concept_id, ConceptAlias.alias).where(
        ConceptAlias.user_id == uid, ConceptAlias.concept_id.in_({row.id for row in links}),
    )):
        aliases.setdefault(cid, set()).add(alias)
    methods = {}
    mistakes = []
    for attempt in attempts:
        qid = attempt.source_ref["question_id"]
        src, concept = by_id.get(qid), concepts.get(qid)
        if (not src or src.revision != attempt.source_ref.get("revision") or not concept
                or attempt.assessment_meta.get("concept_ids") != [concept.id]):
            continue
        question = src.question
        names = {concept.name, *aliases.get(concept.id, ())}
        answer = question.answer.strip()
        explanation = public_explanation(question)
        if len(answer) < 2 or answer.casefold() not in {n.casefold() for n in names} or not explanation:
            continue
        methods.setdefault(qid, {
            "concept_id": concept.id, "method_id": f"concept-{concept.id}", "name": concept.name,
            "discrimination_dimension": f"{question.chapter_id}:{concept.domain_tag or ''}",
            "aliases": sorted(names), "worked_example": f"{question.content}\n{explanation}", "prompt": question.content,
            "evaluation_id": attempt.id, "revision": src.revision,
        })
        if attempt.score == 0:
            mistakes.append((qid, (attempt.output_text or "").strip().casefold()))
    # Prefer a witnessed mistake. A reviewed family can also supply an
    # explicit common dimension before the first method-selection error.
    for qid, wrong in mistakes + [(key, None) for key in methods]:
        a = methods[qid]
        for other, b in methods.items():
            if a["concept_id"] == b["concept_id"] or a["discrimination_dimension"] != b["discrimination_dimension"]:
                continue
            if wrong is None:
                left, right = by_id[qid], by_id[other]
                if not (left.tags_verified and right.tags_verified and left.question_family
                        and left.question_family == right.question_family):
                    continue
            elif wrong not in {name.casefold() for name in b["aliases"]}:
                continue
            plan = await prepare_interleaving_discrimination(db, uid, [a, b])
            refs = {spec["method_id"]: {"question_id": ident, "revision": spec["revision"],
                                         "evaluation_id": spec["evaluation_id"]} for ident, spec in ((qid, a), (other, b))}
            return {
                "mode": plan["mode"], "grants_mastery": False,
                "worked_examples": [{"method_name": row["method_name"], "worked_example": row["worked_example"],
                                     **refs[row["method_id"]]} for row in plan["worked_examples"]],
                "prompts": [{"prompt_text": row["visible_prompt"]["prompt_text"], "method_name_hidden": True,
                             "task_instruction": row["visible_prompt"]["task_instruction"],
                             **refs[row["expected_method_key"]]} for row in plan["prompts"]],
            }
    return unavailable


async def question_concepts(db: AsyncSession, user_id: int, source: OutcomeQuestion) -> list[int]:
    owned_links = (
        select(Concept.id).join(ConceptLink, ConceptLink.concept_id == Concept.id)
        .where(
            Concept.user_id == user_id, ConceptLink.user_id == user_id,
            Concept.review_status == "confirmed",
        )
        .order_by(Concept.id)
    )
    direct = list(await db.scalars(owned_links.where(
        ConceptLink.target_type == "question", ConceptLink.target_id == source.question.id,
    )))
    if direct:
        return direct
    chapter = list(await db.scalars(owned_links.where(
        ConceptLink.target_type == "chapter", ConceptLink.target_id == source.question.chapter_id,
    ).limit(2)))
    # No broad mastery inference from a question in a multi-concept chapter.
    return chapter if len(chapter) == 1 else []


async def retest_question(
    db: AsyncSession,
    user_id: int,
    task: Task,
    goal: Goal,
    policy: GoalOutcomePolicy,
    original_source: dict,
    original_concepts: list[int],
    *,
    question_id: int | None = None,
    evaluation_id: int,
    lock_source: bool = True,
) -> tuple[OutcomeQuestion, list[int]] | None:
    def normalized_prompt(text: str) -> str:
        return " ".join(text.casefold().split())

    candidates = await outcome_questions(
        db, user_id, task, goal, policy, question_id=question_id, lock_source=lock_source and question_id is not None,
    )
    if not candidates:
        return None
    reserved = set(await db.scalars(select(OutcomeRetest.question_id).where(
        OutcomeRetest.user_id == user_id, OutcomeRetest.task_id == task.id,
        OutcomeRetest.question_id.is_not(None), OutcomeRetest.evaluation_id != evaluation_id,
    )))
    # A regular practice answer (including an assisted answer) also exposes a
    # variant. Check the signed snapshots from this learner's same material.
    seen = await db.execute(select(
        OutputEvaluation.source_ref["question_id"].as_integer(),
        OutputEvaluation.source_ref["question_text"].as_string(),
    ).where(
        OutputEvaluation.user_id == user_id,
        OutputEvaluation.material_id.in_({c.material_id for c in candidates}),
        OutputEvaluation.assessment_meta["flow"].as_string() == FIRST_PARTY_OUTCOME,
    ).distinct())
    orig_source = original_source if isinstance(original_source, dict) else {}
    excluded = reserved | ({orig_source.get("question_id")} if orig_source.get("question_id") is not None else set())
    seen_prompts = {normalized_prompt(orig_source.get("question_text") or "")} if orig_source.get("question_text") else set()
    for seen_id, seen_text in seen:
        excluded.add(seen_id)
        if seen_text:
            seen_prompts.add(normalized_prompt(seen_text))
    for source in candidates:
        if (
            not source.has_answer_key or source.question.id in excluded
            or normalized_prompt(source.question.content) in seen_prompts
        ):
            continue
        matched = sorted(set(original_concepts).intersection(await question_concepts(db, user_id, source)))
        if matched or not original_concepts:
            return source, matched
    return None
