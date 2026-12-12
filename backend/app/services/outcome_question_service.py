"""Owner-scoped, versioned question snapshots for first-party assessment."""
from __future__ import annotations

import hmac
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.concept import Concept, ConceptLink
from app.models.goal import Goal, Task
from app.models.material import Chapter, Material
from app.models.outcome import GoalOutcomePolicy, OutcomeRetest
from app.models.progress import OutputEvaluation
from app.models.question import Question
from app.utils.sync import _canonical_json

FIRST_PARTY_OUTCOME = "first_party_outcome_v1"
OBJECTIVE_SCORING_VERSION = "objective_answer_key_v1"
_OBJECTIVE_MODES = {"past_exam", "source_based"}
OBJECTIVE_QUESTION_TYPES = frozenset({"choice", "fill_blank"})


@dataclass(frozen=True)
class OutcomeQuestion:
    question: Question
    material_id: int
    revision: str
    has_answer_key: bool

    def reference(self) -> dict:
        return {
            "type": "goal_question_bank",
            "question_id": self.question.id,
            "chapter_id": self.question.chapter_id,
            "material_id": self.material_id,
            "revision": self.revision,
        }

    @property
    def public_options(self) -> list[str] | None:
        # A stored structured option may contain answer annotations.
        options = self.question.options
        return options if isinstance(options, list) and all(isinstance(option, str) for option in options) else None

    def view(self) -> dict:
        return {
            **self.reference(),
            "question_type": self.question.question_type,
            "question_text": self.question.content,
            "options": self.public_options,
            "has_answer_key": self.has_answer_key,
        }


async def outcome_questions(
    db: AsyncSession,
    user_id: int,
    task: Task,
    goal: Goal,
    policy: GoalOutcomePolicy | None,
    *,
    question_id: int | None = None,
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
    if task.chapter_id is not None:
        query = query.where(Chapter.id == task.chapter_id)
    if question_id is not None:
        query = query.where(Question.id == question_id)
    if after_id:
        query = query.where(Question.id > after_id)
    if limit is not None:
        query = query.limit(limit)
    if lock_source:
        query = query.with_for_update(read=True, of=(Question, Material))
    rows = (await db.execute(query)).all()
    # Short objective keys must not be discoverable by guessing the digest
    # inputs from the public question. Sign a server-side version snapshot.
    return [
        OutcomeQuestion(
            question=question, material_id=row_material_id,
            revision=hmac.digest(
                settings.SECRET_KEY.encode("utf-8"),
                _canonical_json([
                    user_id, row_material_id, content_hash, file_hash, question.chapter_id, question.id,
                    question.question_type, question.content, question.options, question.answer,
                ]).encode("utf-8"),
                "sha256",
            ).hex(),
            has_answer_key=bool(
                policy and policy.mode in _OBJECTIVE_MODES and configured_id == row_material_id
                and question.question_type in OBJECTIVE_QUESTION_TYPES and question.answer and question.answer.strip()
            ),
        )
        for question, row_material_id, content_hash, file_hash in rows
    ]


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
