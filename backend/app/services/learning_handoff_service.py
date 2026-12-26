"""Owned handoffs. Writes are isolated from grades, learner state and review scheduling."""
from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime, timedelta
import hashlib
import json
import logging
import re
from typing import Any, Callable, Optional

from sqlalchemy import desc, func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.base import close_provider_safely
from app.ai.factory import AIProviderFactory
from app.ai.structured import parse_structured_json
from app.config import settings
from app.i18n import language_instruction, user_locale
from app.models.anki import AnkiCard
from app.models.concept import Concept
from app.models.goal import Goal, Task
from app.models.learning_handoff import LearningHandoff
from app.models.learning_roadmap import LearningRoadmapVersion
from app.models.note import Note
from app.models.progress import OutputEvaluation
from app.models.question import WrongQuestion
from app.models.session import StudySession
from app.schemas.learning_handoff import HandoffSave
from app.services.behavior_evidence_service import resolve_analysis_time_zone
from app.services.coach_time_service import local_day_utc_bounds, normalize_coach_time_zone
from app.services.silent_ai_policy import call_silent_structured_text, resolve_silent_timeout
from app.utils.error_safety import redact_sensitive_text
from app.utils.mutation_lock import lock_user_mutation
from app.utils.prompt_safety import wrap_untrusted_context
from app.utils.utc import to_db_utc, to_utc_iso, utc_now_db

logger = logging.getLogger(__name__)


class HandoffError(ValueError):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


async def _goal(db, uid, goal_id):
    goal = await db.scalar(select(Goal.id).where(Goal.id == goal_id, Goal.user_id == uid))
    if goal is None:
        raise HandoffError(404, "Goal not found")
    return goal


async def resolve_handoff_day(db, uid, timezone, now):
    if timezone:
        try:
            zone = normalize_coach_time_zone(timezone)
        except ValueError as exc:
            raise HandoffError(422, "Unknown time zone") from exc
    else:
        zone, _ = await resolve_analysis_time_zone(db, uid)
    today, start, end = local_day_utc_bounds(now, time_zone=zone)
    return zone, today, start, end


async def day_bounds(db, uid, timezone, now):
    _, today, start, end = await resolve_handoff_day(db, uid, timezone, now)
    return today, start, end


def _view(row):
    return {"id": row.id, "goal_id": row.goal_id, "study_date": row.study_date.isoformat(),
            "version": row.version, "updated_at": to_utc_iso(row.updated_at), **row.content}


async def _missing_card_source(db, uid, card):
    refs = {r['id'] for r in card.get('evidence_refs') or []
            if isinstance(r, dict) and r.get('kind') == 'anki_card' and isinstance(r.get('id'), int)}
    return bool(refs and refs != set(await db.scalars(select(AnkiCard.id).where(
        AnkiCard.user_id == uid, AnkiCard.id.in_(refs), AnkiCard.retracted_at.is_(None)))))


async def refresh_withdrawn_handoff(db, uid, view, evidence):
    """Read-only reprojection for automatic snapshots; user edits retain priority."""
    card = view.get('handoff')
    if not card or view.get('generated_by') == 'saved':
        return
    withdrawn = evidence.get('last_review_withdrawal')
    stamp = view.get('updated_at')
    stale = withdrawn and (not stamp or to_db_utc(datetime.fromisoformat(withdrawn)) >= to_db_utc(datetime.fromisoformat(stamp)))
    if not stale and not await _missing_card_source(db, uid, card):
        return
    live = _build_heuristic_handoff(evidence, card)
    view['auto_next_step'] = live['next_step']
    if not view.get('is_today', True):
        live['completed'] = card.get('completed', [])
    if view.get('next_step_overridden'):
        live['next_step'] = card['next_step']
    view['handoff'] = live


async def _project_saved_handoff(
    db: AsyncSession,
    uid: int,
    row: LearningHandoff,
    *,
    timezone: str | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Read-only projection: expire or apply directives without mutating DB in GET."""
    from app.models.agent import AgentJob
    from app.services.handoff_refinement import valid_scope_directives
    from app.services.learning_directives import select_display_directive

    card = _view(row)
    scope = f"goal:{row.goal_id}"
    job = await db.scalar(
        select(AgentJob).where(
            AgentJob.user_id == uid,
            AgentJob.agent == "daily_handoff",
            AgentJob.run_key == f"handoff:{scope}",
        )
    )
    data = (job.result or {}) if job else {}
    raw_directives = data.get("user_directives")
    if (
        isinstance(raw_directives, list)
        and data.get("saved_version") == row.version
        and data.get("study_date") == row.study_date.isoformat()
    ):
        moment = now or utc_now_db()
        effective_tz = timezone or (job.payload or {}).get("timezone")
        _, local_day, start, end = await resolve_handoff_day(db, uid, effective_tz, moment)
        checked = await valid_scope_directives(db, uid, scope, raw_directives)
        display = select_display_directive(checked, local_day, now=moment, scope=scope)
        auto_step = data.get("auto_next_step") or data.get("automatic_step") or card["next_step"]
        # Legacy handoffs have no wrong-question references. A recent withdrawal
        # is a reason to re-check scope, not permission to discard unrelated work.
        if data.get('generated_by') != 'saved' and (await _missing_card_source(db, uid, card)
                or await db.scalar(select(WrongQuestion.id).where(
                    WrongQuestion.user_id == uid, WrongQuestion.retracted_at >= row.updated_at).limit(1))):
            goal = await db.scalar(_active_handoff_goals(uid).where(Goal.id == row.goal_id))
            if goal:
                evidence = await _collect_daily_study_evidence(db, uid, goal=goal, conversation_id=None,
                                                               start=start, end=end, include_answers=True)
                view = {'handoff': card, 'updated_at': card['updated_at'], 'is_today': False}
                await refresh_withdrawn_handoff(db, uid, view, evidence)
                if 'auto_next_step' in view:
                    card.update(view['handoff'])
                    auto_step = view['auto_next_step']
        card["next_step"] = (
            (display.get("clause_text") or display.get("raw_text"))
            if display is not None
            else auto_step
        )
        if data.get("answer_event_id") and data.get("generated_by") != "saved":
            from app.models.learning_event import LearningEvent

            event = await db.scalar(select(LearningEvent).where(
                LearningEvent.user_id == uid, LearningEvent.id == data["answer_event_id"]))
            if not event or not await verified_answer_time(db, event):
                card["completed"] = []
    return card


async def read_handoff(
    db: AsyncSession,
    uid: int,
    goal_id: int | None = None,
    study_date: date | None = None,
    *,
    timezone: str | None = None,
    now: datetime | None = None,
):
    stmt = select(LearningHandoff).join(Goal).where(Goal.user_id == uid)
    if study_date is not None:
        stmt = stmt.where(LearningHandoff.study_date == study_date)
    if goal_id is None:
        # Several active goals with cards mean the caller must choose a goal.
        choices = (await db.execute(stmt.with_only_columns(Goal.id, Goal.title, func.max(LearningHandoff.study_date))
            .where(Goal.status == "active").group_by(Goal.id, Goal.title)
            .order_by(func.max(LearningHandoff.study_date).desc(), Goal.id).limit(11))).all()
        if len(choices) > 1:
            return {"status": "choose_goal", "handoff": None, "goal_candidates": [
                {"goal_id": gid, "title": title, "study_date": day.isoformat()} for gid, title, day in choices[:10]],
                "more_goals": len(choices) > 10}
        if not choices:
            return {"status": "empty", "handoff": None}
        goal_id = choices[0][0]
    else:
        await _goal(db, uid, goal_id)
    row = await db.scalar(stmt.where(LearningHandoff.goal_id == goal_id)
                          .order_by(LearningHandoff.study_date.desc()).limit(1))
    projected = await _project_saved_handoff(db, uid, row, timezone=timezone, now=now) if row else None
    return {"status": "found" if row else "empty", "handoff": projected}


async def _check_refs(db, uid, goal_id, refs):
    grouped = defaultdict(set)
    for ref in refs:
        grouped[ref.kind].add(ref.id)
    owned = {"note": Note, "anki_card": AnkiCard, "concept": Concept}
    for kind, ids in grouped.items():
        if kind in owned:
            model = owned[kind]
            query = select(model.id).where(model.user_id == uid)
        elif kind == "task":
            query = select(Task.id).where(Task.goal_id == goal_id)
        elif kind == "roadmap":
            query = select(LearningRoadmapVersion.id).where(
                LearningRoadmapVersion.user_id == uid, LearningRoadmapVersion.goal_id == goal_id)
        else:
            model = OutputEvaluation if kind == "evaluation" else StudySession
            query = select(model.id).join(Task, Task.id == model.task_id).where(
                model.user_id == uid, Task.goal_id == goal_id)
        if set(await db.scalars(query.where(query.selected_columns[0].in_(ids)))) != ids:
            raise HandoffError(422, "An evidence reference is missing or outside the selected learning scope")


async def save_handoff(db: AsyncSession, uid: int, data: HandoffSave, *, now=None):
    await lock_user_mutation(db, uid)
    await _goal(db, uid, data.goal_id)
    moment = now or utc_now_db()
    today, _, _ = await day_bounds(db, uid, data.time_zone, moment)
    day = data.study_date or today
    if day > today:
        raise HandoffError(422, "A handoff cannot be dated in the future")
    row = await db.scalar(select(LearningHandoff).where(
        LearningHandoff.goal_id == data.goal_id, LearningHandoff.study_date == day)
        .execution_options(populate_existing=True))
    payload = data.card.model_dump(mode="json")
    if row is not None and row.content == payload:
        return {"status": "unchanged", "handoff": _view(row)}
    if (row and data.expected_version != row.version) or (row is None and data.expected_version not in (None, 0)):
        raise HandoffError(409, "Handoff changed. Read the card for this goal and day before saving again")
    await _check_refs(db, uid, data.goal_id, data.card.evidence_refs)
    if row is None:
        row = LearningHandoff(goal_id=data.goal_id, study_date=day, version=1)
        db.add(row)
    else:
        row.version += 1
    row.content, row.updated_at = payload, moment
    await db.flush()
    return {"status": "saved", "handoff": _view(row)}


async def draft_handoff(db: AsyncSession, uid: int, goal_id: int, timezone: str | None, *, now=None):
    moment = now or utc_now_db()
    today, start, end = await day_bounds(db, uid, timezone, moment)
    recent = (await read_handoff(db, uid, goal_id, timezone=timezone, now=moment))["handoff"]
    today_card = (await read_handoff(db, uid, goal_id, today, timezone=timezone, now=moment))["handoff"]
    if today_card:
        return {"study_date": str(today), "expected_version": today_card["version"], "draft": today_card}
    # Carry the teaching position; each day's completed list comes from that day alone.
    previous = recent or {}
    completed, refs, pending = [], [], list(previous.get("pending_verification", []))
    sessions = (await db.execute(select(StudySession.id, Task.title, StudySession.summary).join(Task).where(
        StudySession.user_id == uid, Task.goal_id == goal_id, StudySession.ended_at >= start,
        StudySession.ended_at < end).order_by(StudySession.ended_at.desc()).limit(4))).all()
    for sid, title, summary in sessions:
        completed.append(((summary or "").strip() or title)[:400])
        refs.append({"kind": "session", "id": sid})
    evaluations = (await db.execute(select(OutputEvaluation, Task.title).join(Task, Task.id == OutputEvaluation.task_id)
        .where(OutputEvaluation.user_id == uid, Task.goal_id == goal_id, OutputEvaluation.created_at >= start,
               OutputEvaluation.created_at < end).order_by(OutputEvaluation.id.desc()).limit(4))).all()
    for evaluation, title in evaluations:
        refs.append({"kind": "evaluation", "id": evaluation.id})
        if evaluation.passed is not True and title not in pending:
            pending.append(title[:400])
    return {"study_date": str(today), "expected_version": 0, "draft": {
        "stage": previous.get("stage", ""), "teaching_round": previous.get("teaching_round"),
        "next_lesson": previous.get("next_lesson", ""), "completed": completed,
        "pending_verification": pending[:12], "next_step": previous.get("next_step", ""), "evidence_refs": refs}}


def resume_pointer(card: dict) -> dict:
    return {"goal_id": card["goal_id"], "study_date": card["study_date"], "version": card["version"],
            "stage": redact_sensitive_text(card["stage"], max_chars=80), "teaching_round": card["teaching_round"],
            "next_lesson": redact_sensitive_text(card["next_lesson"], max_chars=100),
            "next_step": redact_sensitive_text(card["next_step"], max_chars=180),
            "pending_verification": [redact_sensitive_text(item, max_chars=80) for item in card["pending_verification"][:3]]}


def _dedupe_lines(items: list[str], *, limit: int = 8, max_len: int = 380) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in items:
        text = " ".join(str(raw or "").split()).strip()
        if not text:
            continue
        clipped = text[:max_len]
        key = clipped.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(clipped)
        if len(out) >= limit:
            break
    return out


async def _create_handoff_provider(
    db: AsyncSession,
    uid: int,
    create_provider_fn: Optional[Callable[..., Any]] = None,
):
    factory = create_provider_fn or AIProviderFactory.create_provider
    for scenario in ("conversation_digest", "note_metadata", "chat_main"):
        try:
            provider = await factory(db=db, user_id=uid, scenario=scenario)
            if provider is not None:
                return provider
        except TypeError:
            try:
                provider = await factory(db=db, user_id=uid)
                if provider is not None:
                    return provider
            except Exception:
                continue
        except Exception:
            continue
    return None


def _handoff_conversations(uid: int):
    """Only expose conversations whose optional material and chapter agree and are owned."""
    from sqlalchemy import or_
    from app.models.chat import ChatConversation as Conv
    from app.models.material import Chapter, Material

    return (
        select(Conv.id, Conv.title, Conv.chapter_id, Material.id.label("material_id"),
               Chapter.title.label("chapter_title"), Material.title.label("material_title"))
        .select_from(Conv)
        .outerjoin(Chapter, Chapter.id == Conv.chapter_id)
        .outerjoin(Material, Material.id == func.coalesce(Conv.material_id, Chapter.material_id))
        .where(
            Conv.user_id == uid, Conv.is_archived.is_(False),
            or_(Conv.chapter_id.is_(None), Chapter.material_id == Material.id),
            or_(Conv.material_id.is_(None) & Conv.chapter_id.is_(None), Material.user_id == uid),
        )
    )


def _handoff_activity_at():
    """A rename/pin or an assistant-only turn is not a new day of study."""
    from sqlalchemy import case, or_
    from app.models.chat import ChatConversation as Conv, ChatMessage
    from app.models.memory import ConversationSummary
    from app.services.chat_titles import PLACEHOLDER_TITLES

    messages = select(ChatMessage.id).where(ChatMessage.conversation_id == Conv.id).correlate(Conv)
    last_turn = messages.with_only_columns(func.max(ChatMessage.created_at)).where(
        ChatMessage.role == "user", ChatMessage.status.in_(("completed", "interrupted")),
        or_(func.trim(ChatMessage.content) != "", ChatMessage.image_data.is_not(None)),
    ).scalar_subquery()
    # Older imports may have a topic or digest but no retained messages.
    digest_at = select(func.coalesce(ConversationSummary.last_message_at, Conv.updated_at)).where(
        ConversationSummary.user_id == Conv.user_id, ConversationSummary.conversation_id == Conv.id,
        func.trim(ConversationSummary.summary) != "",
    ).order_by(ConversationSummary.id.desc()).limit(1).scalar_subquery()
    return case(
        (messages.exists(), last_turn),
        else_=func.coalesce(digest_at, case((func.trim(Conv.title).not_in(PLACEHOLDER_TITLES), Conv.updated_at))),
    )


def _handoff_material_goal(goals, material_id, title) -> Goal | None:
    from app.services.project_folder_service import material_matches_folder

    if material_id is None:
        return None
    matches = [g for g in goals if g.material_id == material_id or (
        g.material_id is None and g.folder_path and material_matches_folder(title, g.folder_path)
    )]
    return matches[0] if len(matches) == 1 else None


async def conversation_position(db: AsyncSession, uid: int, cid: int, now: datetime):
    """Recover location from an owned live conversation, not its dated instructions."""
    from app.models.chat import ChatConversation

    row = (await db.execute(_handoff_conversations(uid).where(ChatConversation.id == cid)
                            .add_columns(_handoff_activity_at().label("activity_at")))).first()
    if row is None or row.activity_at is None or row.activity_at > now:
        return None
    return row


def _active_handoff_goals(uid: int):
    from app.models.material import Material

    return select(Goal).where(
        Goal.user_id == uid, Goal.status == "active",
        Goal.material_id.is_(None) | Goal.material_id.in_(select(Material.id).where(Material.user_id == uid)),
    ).order_by(Goal.updated_at.desc().nullslast(), Goal.id.desc()).execution_options(populate_existing=True)


async def resolve_handoff_scope(
    db: AsyncSession, uid: int, *, goal_id: int | None = None, conversation_id: int | None = None,
) -> tuple[Goal | None, int | None]:
    """Resolve an owned scope, keeping unbound or ambiguous conversations independent."""
    from app.models.chat import ChatConversation

    goals = (await db.scalars(_active_handoff_goals(uid))).all()
    if goal_id is not None:
        goal = next((g for g in goals if g.id == goal_id), None)
        if goal is None:
            raise HandoffError(404, "Goal not found")
        if conversation_id is None:
            return goal, None

    stmt = _handoff_conversations(uid)
    if conversation_id is not None:
        conv = (await db.execute(stmt.where(ChatConversation.id == conversation_id))).first()
        if conv is None:
            raise HandoffError(404, "Conversation not found")
    else:
        activity_at = _handoff_activity_at().label("activity_at")
        conv = (await db.execute(stmt.add_columns(activity_at)
            .order_by(activity_at.desc().nullslast(), ChatConversation.id.desc()).limit(1))).first()
        if conv is None or conv.activity_at is None:
            return (goals[0] if goals else None), None

    linked = _handoff_material_goal(goals, conv.material_id, conv.material_title)
    if goal_id is not None and (linked is None or linked.id != goal_id):
        raise HandoffError(422, "Conversation is outside the selected learning scope")
    return linked, conv.id


async def handoff_material_ids(db, uid, goal):
    """Teaching scope only. A shared exam bank must not import unrelated chats or notes."""
    goals = (await db.scalars(_active_handoff_goals(uid))).all()
    if not any(g.id == goal.id for g in goals):
        raise HandoffError(404, "Goal not found")
    if goal.material_id is None and not goal.folder_path:
        return []
    from app.models.material import Material

    materials = select(Material.id, Material.title).where(Material.user_id == uid)
    if goal.material_id is not None:
        materials = materials.where(Material.id == goal.material_id)
    return [mid for mid, title in await db.execute(materials)
            if (owner := _handoff_material_goal(goals, mid, title)) and owner.id == goal.id]


def assessment_bank_chapters(uid: int, goal_id: int):
    """Owned (material, chapter) pairs for objective answers explicitly linked to this goal."""
    from app.models.material import Chapter, Material
    from app.models.outcome import GoalOutcomePolicy

    return (select(Material.id, Chapter.id).select_from(GoalOutcomePolicy)
            .join(Material, Material.id == GoalOutcomePolicy.source_material_id)
            .join(Chapter, Chapter.material_id == Material.id)
            .where(GoalOutcomePolicy.user_id == uid, GoalOutcomePolicy.goal_id == goal_id,
                   Material.user_id == uid))


def _bank_source_matches(row, event):
    ref = row.source_ref or {}
    return (ref.get("type") == "goal_question_bank" and ref.get("material_id") == event.material_id
            and ref.get("chapter_id") == event.chapter_id and bool(ref.get("revision")))


def _answer_text(value):
    """Reject passive turns even when a tool mistakenly classified one as an answer."""
    from app.services.learning_intent import parse_turn_constraints

    text = " ".join(str(value or "").split())
    if not text or re.search(r"查(?:一下|个)?(?:词|单词)|什么意思|怎么翻译|^翻译|\blook up\b|\btranslate\b", text, re.I):
        return False
    if re.fullmatch(r"(?:好[的吧]?|知道了|收到|谢谢|懂了|明白了|跳过|不做了|不用了|ok|thanks|skip)[。！! .]*", text, re.I):
        return False
    intent = parse_turn_constraints(text)
    return intent.intent not in ("stop", "direct_answer") and not intent.no_quiz


async def verified_answer_time(db, event):
    """Check the original submission, not a provider's conclusions or its delivery time."""
    from app.models.chapter_quiz import ChapterQuizAttempt
    from app.models.chat import ChatMessage
    from app.models.outcome import OutcomeRetest

    data = event.event_data or {}
    if data.get("revoked") or data.get("retracted") or data.get("skipped"):
        return None
    if event.event_type in ("outcome.objective_assessed", "task.evaluated"):
        source = "first_party_outcome" if event.event_type == "outcome.objective_assessed" else "evaluation"
        if event.source != source or not event.task_id or not data.get("evaluation_id"):
            return None
        if data.get("retest_id"):
            row = await db.scalar(select(OutcomeRetest).where(
                OutcomeRetest.id == data["retest_id"], OutcomeRetest.user_id == event.user_id,
                OutcomeRetest.task_id == event.task_id, OutcomeRetest.goal_id == event.goal_id,
                OutcomeRetest.evaluation_id == data["evaluation_id"], OutcomeRetest.status.in_(("passed", "failed"))))
            if (not row or not _bank_source_matches(row, event) or not _answer_text(row.response_text)
                    or event.dedupe_key != f"retest:{row.id}"
                    or (row.source_ref or {}).get("source_event_id") not in (None, event.id)):
                return None
            return row.completed_at
        row = await db.scalar(select(OutputEvaluation).where(
            OutputEvaluation.id == data["evaluation_id"], OutputEvaluation.user_id == event.user_id,
            OutputEvaluation.task_id == event.task_id, OutputEvaluation.chapter_id == event.chapter_id,
            OutputEvaluation.material_id == event.material_id))
        if not row or not _answer_text(row.output_text):
            return None
        meta = row.assessment_meta or {}
        if source == "first_party_outcome" and (
            not _bank_source_matches(row, event) or event.dedupe_key != f"evaluation:{row.id}"
            or meta.get("source_event_id") not in (None, event.id)
            or meta.get("assessment_status") != "objective_verified"
        ):
            return None
        submitted = meta.get("submitted_at")
        if submitted:
            try:
                return to_db_utc(datetime.fromisoformat(str(submitted).replace("Z", "+00:00")))
            except ValueError:
                return None
        return row.created_at
    if event.event_type != "practice.answered" or not data.get("attempt_id"):
        return None
    if event.source == 'task_practice':
        row = await db.scalar(select(OutputEvaluation).where(
            OutputEvaluation.user_id == event.user_id, OutputEvaluation.task_id == event.task_id,
            OutputEvaluation.id == data.get('evaluation_id'), OutputEvaluation.attempt_id == data['attempt_id']))
        if (row and event.dedupe_key == f'open-practice:{row.id}' and _answer_text(row.output_text)
                and row.score is None and (row.assessment_meta or {}).get('local_feedback')):
            return event.timestamp
        return None
    if event.source == "chapter_quiz":
        quiz = await db.scalar(select(ChapterQuizAttempt).where(
            ChapterQuizAttempt.user_id == event.user_id, ChapterQuizAttempt.id == data.get("quiz_attempt_id"),
            ChapterQuizAttempt.chapter_id == event.chapter_id, ChapterQuizAttempt.attempt_id == data["attempt_id"]))
        if quiz and quiz.status in ("grading", "completed") and any(_answer_text(x) for x in quiz.answers_json.values()):
            return min(quiz.updated_at, event.timestamp)
        return None
    if event.source not in ("coach_chat", "coach_practice_feedback") or not _answer_text(data.get("user_answer")):
        return None
    if not data.get("conversation_id") or not data.get("question_message_id"):
        return None
    question = await db.scalar(select(ChatMessage.id).where(
        ChatMessage.conversation_id == data["conversation_id"], ChatMessage.role == "assistant",
        ChatMessage.id == data["question_message_id"], ChatMessage.status == "completed"))
    if not question:
        return None
    if event.source == "coach_practice_feedback":
        return event.timestamp if data.get("block_id") and event.dedupe_key == f"qset_l1:{data['attempt_id']}" else None
    msg = await db.scalar(select(ChatMessage).where(
        ChatMessage.conversation_id == data["conversation_id"], ChatMessage.role == "user",
        ChatMessage.id == data.get("user_message_id"), ChatMessage.id > question,
        ChatMessage.turn_id == event.session_id, ChatMessage.status == "completed"))
    if msg and _answer_text(msg.content) and data["user_answer"] in " ".join(msg.content.split()):
        return min(msg.created_at, event.timestamp)
    return None


async def _answer_checkpoint(db, uid, goal, source_ids, chapter_ids, material_ids, start, end, target,
                             *, event_id=None):
    """Recheck a bounded, scope-filtered slice. Never copy answers or reserved questions into a card."""
    from sqlalchemy import or_
    from app.models.chat import ChatMessage
    from app.models.learning_event import LearningEvent as Event

    conversation = Event.event_data["conversation_id"].as_integer()
    chat = Event.source.in_(("coach_chat", "coach_practice_feedback"))
    linked = chat & conversation.in_(source_ids)
    goal_scope = Event.goal_id == goal.id if goal else Event.goal_id.is_(None)
    allowed_source = (or_(Event.chapter_id.is_(None), Event.chapter_id.in_(chapter_ids))
                      & or_(Event.material_id.is_(None), Event.material_id.in_(material_ids)))
    if goal:
        allowed_source |= (goal_scope & (Task.goal_id == goal.id)
                           & (Event.event_type == "outcome.objective_assessed")
                           & (Event.source == "first_party_outcome")
                           & tuple_(Event.material_id, Event.chapter_id).in_(assessment_bank_chapters(uid, goal.id)))
        scoped = (goal_scope & ~chat) | (linked & or_(goal_scope, Event.goal_id.is_(None))) | (
            (Event.source == "chapter_quiz") & Event.goal_id.is_(None) & Event.chapter_id.in_(chapter_ids))
    else:
        scoped = linked & goal_scope & Event.task_id.is_(None)
    stmt = select(Event, Task.title).outerjoin(Task, Task.id == Event.task_id).where(
        Event.user_id == uid, Event.timestamp >= start, Event.timestamp < end,
        Event.event_type.in_(("practice.answered", "task.evaluated", "outcome.objective_assessed")), scoped,
        allowed_source,
        or_(Event.task_id.is_(None), Task.goal_id == (goal.id if goal else None)),
    ).order_by(Event.timestamp.desc(), Event.id.desc()).limit(6)
    if event_id is not None:
        stmt = stmt.where(Event.id == event_id)
    for event, title in await db.execute(stmt):
        when = await verified_answer_time(db, event)
        if when is None or not start <= when < end:
            continue
        if target:
            last = await db.scalar(select(ChatMessage).where(
                ChatMessage.conversation_id == target.id, ChatMessage.role == "user",
                ChatMessage.created_at >= when, ChatMessage.created_at < end,
            ).order_by(ChatMessage.id.desc()).limit(1))
            if last and (last.status != "completed" or not _answer_text(last.content)):
                return None
        if title:
            fact = f"本轮你为「{title[:60]}」提交了一次作答。"
        elif event.source == "chapter_quiz":
            fact = "本轮你提交了章节练习的答案。"
        else:
            fact = "本轮你在课堂练习中给出了自己的回答。"
        result = {"event_id": event.id, "fact": fact}
        if (event.source in ('first_party_outcome', 'task_practice') and event.task_id
                and not event.event_data.get('retest_id') and event.event_data.get('evaluation_id')):
            result['practice'] = {'task_id': event.task_id, 'evaluation_id': event.event_data['evaluation_id'],
                                  'at': to_utc_iso(when), 'objective': event.source == 'first_party_outcome'}
        return result
    return None


async def _collect_daily_study_evidence(
    db: AsyncSession,
    uid: int,
    *,
    goal: Optional[Goal],
    conversation_id: int | None,
    start,
    end,
    include_answers: bool = False,
    previous_answer_id: int | None = None,
) -> dict[str, Any]:
    from sqlalchemy import or_
    from app.models.chat import ChatConversation
    from app.models.material import Chapter, ChapterLearningState, Material
    from app.models.memory import ConversationSummary
    from app.models.question import Question

    # Scope before limiting: newer activity elsewhere must neither leak nor crowd out this goal.
    conversations = _handoff_conversations(uid)
    material_ids = []
    if goal is not None:
        material_ids = await handoff_material_ids(db, uid, goal)
        conversations = conversations.where(Material.id.in_(material_ids))
    else:
        conversations = conversations.where(ChatConversation.id == conversation_id)

    focused = None
    if conversation_id is not None:
        focused = (await db.execute(conversations.where(ChatConversation.id == conversation_id))).first()
        if focused is None:
            raise HandoffError(404, "Conversation not found in this learning scope")
        if goal is None and focused.material_id is not None:
            material_ids.append(focused.material_id)

    scope = conversations.subquery()
    source_ids = select(scope.c.id)
    chapter_ids = select(Chapter.id).where(Chapter.material_id.in_(material_ids))
    if goal is None and focused is not None and focused.chapter_id is not None:
        chapter_ids = chapter_ids.where(Chapter.id == focused.chapter_id)

    activity = conversations.add_columns(_handoff_activity_at().label("activity_at")).subquery()
    # Older conversations are resume targets only. Never feed their digests into today's work.
    recent = (await db.execute(select(activity).where(activity.c.activity_at < end)
        .order_by(((activity.c.activity_at >= start) & (activity.c.id == conversation_id)).desc(),
                  activity.c.activity_at.desc(), activity.c.id.desc()).limit(3))).all()
    conv_rows = [row for row in recent if row.activity_at >= start]

    conv_digests: list[dict[str, Any]] = []
    if conv_rows:
        from app.services.chapter_continuation_service import withdrawn_review_sources

        withdrawn = await withdrawn_review_sources(db, uid, {c.id for c in conv_rows})
        summary_rows = await db.scalars(select(ConversationSummary).where(
            ConversationSummary.user_id == uid,
            ConversationSummary.conversation_id.in_([c.id for c in conv_rows]),
        ).order_by(ConversationSummary.id).execution_options(populate_existing=True))
        summary_by_cid = {s.conversation_id: s for s in summary_rows}
        for c in conv_rows:
            srow = summary_by_cid.get(int(c.id))
            if c.id in withdrawn or (srow and srow.last_message_at and not start <= srow.last_message_at < end):
                srow = None
            summary_snippet = ""
            if srow and (srow.summary or "").strip():
                summary_snippet = re.sub(r"\s+", " ", srow.summary.strip())[:280]
            conv_digests.append({
                "id": int(c.id),
                "title": (c.title or "").strip()[:80],
                "summary": summary_snippet,
                "open_questions": str(srow.open_questions or "").strip()[:160] if srow and srow.open_questions else "",
                "confusions": str(srow.confusions or "").strip()[:160] if srow and srow.confusions else "",
                "updated_at": to_utc_iso(c.activity_at),
                "chapter_id": c.chapter_id,
                "material_id": c.material_id,
                "settled_until": srow.settled_until_message_id if srow else None,
            })

    # A previous stop can guide resumption, but never enters today's completed list.
    chapter_state: Optional[ChapterLearningState] = None
    target = focused or (conv_rows[0] if conv_rows else None)
    chapter_title = target.chapter_title if target else None
    material_title = target.material_title if target else None
    if material_ids:
        last_source = ChapterLearningState.last_conversation_id
        valid_source = last_source.in_(source_ids.where(scope.c.chapter_id == ChapterLearningState.chapter_id))
        if goal is not None:
            valid_source = or_(last_source.is_(None), valid_source)
        states = (
            select(ChapterLearningState, Chapter.title, Material.title)
            .join(Chapter, Chapter.id == ChapterLearningState.chapter_id)
            .join(Material, Material.id == Chapter.material_id)
            .where(ChapterLearningState.user_id == uid, Material.user_id == uid, valid_source,
                   Material.id.in_(material_ids), ChapterLearningState.updated_at < end)
            .order_by(ChapterLearningState.updated_at.desc(), ChapterLearningState.id.desc())
            .execution_options(populate_existing=True)
        )
        if target and target.chapter_id is not None:
            states = states.where(Chapter.id == target.chapter_id)
        elif target:
            states = states.where(Material.id == target.material_id)
        ch_row = (await db.execute(states.limit(1))).first()
        if ch_row:
            chapter_state, chapter_title, material_title = ch_row

    # StudySession belongs to a task, not to ChatConversation (even if IDs coincide).
    session_rows, eval_rows = [], []
    next_task = None
    if goal is not None:
        task_scope = (Task.goal_id == goal.id) & or_(Task.chapter_id.is_(None), Task.chapter_id.in_(chapter_ids))
        session_rows = (await db.execute(
            select(StudySession.id, Task.title, StudySession.summary)
            .join(Task, Task.id == StudySession.task_id)
            .where(task_scope, StudySession.user_id == uid,
                   or_(StudySession.chapter_id.is_(None), StudySession.chapter_id.in_(chapter_ids)),
                   StudySession.ended_at >= start, StudySession.ended_at < end)
            .order_by(StudySession.ended_at.desc(), StudySession.id.desc()).limit(4)
        )).all()
        from app.services.outcome_question_service import FIRST_PARTY_OUTCOME
        bank_evaluation = (
            (OutputEvaluation.assessment_meta["flow"].as_string() == FIRST_PARTY_OUTCOME)
            & (OutputEvaluation.assessment_meta["assessment_status"].as_string() == "objective_verified")
            & tuple_(OutputEvaluation.material_id, OutputEvaluation.chapter_id).in_(
                assessment_bank_chapters(uid, goal.id))
        )
        eval_rows = (await db.execute(
            select(OutputEvaluation.id, OutputEvaluation.passed, Task.title, Task.status,
                   OutputEvaluation.assessment_meta['assessment_status'].as_string().label('assessment_status'),
                   OutputEvaluation.assessment_meta['hint_exposure'].as_string().label('help_state'),
                   OutputEvaluation.assessment_meta['source_event_id'].as_integer().label('source_event_id'))
            .join(Task, Task.id == OutputEvaluation.task_id)
            .where(task_scope, OutputEvaluation.user_id == uid,
                   bank_evaluation | (or_(OutputEvaluation.material_id.is_(None), OutputEvaluation.material_id.in_(material_ids))
                                      & or_(OutputEvaluation.chapter_id.is_(None), OutputEvaluation.chapter_id.in_(chapter_ids))),
                   OutputEvaluation.created_at >= start, OutputEvaluation.created_at < end)
            .order_by(OutputEvaluation.created_at.desc(), OutputEvaluation.id.desc()).limit(4)
        )).all()
        next_task = (await db.execute(
            select(Task.id, Task.title).where(task_scope, Task.status.in_(("pending", "in_progress")))
            .order_by(Task.planned_date.asc().nullslast(), Task.id.asc()).limit(1)
        )).first()

    def captured_in_scope(source, chapter):
        # A conflicting or archived source cannot be rescued by a chapter match.
        from_conversation = source.in_(source_ids)
        from_chapter = chapter.in_(chapter_ids)
        linked = from_conversation & or_(chapter.is_(None), from_chapter)
        if goal is None:
            return linked
        return or_(linked, source.is_(None) & from_chapter)

    # Today's newly captured Anki cards & wrong questions (concise fronts/topics only)
    withdrawals = select(AnkiCard.retracted_at.label('at')).where(
        AnkiCard.user_id == uid, AnkiCard.retracted_at.is_not(None),
        captured_in_scope(AnkiCard.source_conversation_id, AnkiCard.chapter_id),
    ).union_all(select(WrongQuestion.retracted_at).join(Question, Question.id == WrongQuestion.question_id).where(
        WrongQuestion.user_id == uid, Question.user_id == uid, WrongQuestion.retracted_at.is_not(None),
        captured_in_scope(WrongQuestion.source_conversation_id, Question.chapter_id),
    )).subquery()
    last_withdrawal = await db.scalar(select(func.max(withdrawals.c.at)))
    card_rows = (
        await db.execute(
            select(AnkiCard.id, AnkiCard.front, AnkiCard.category)
            .where(
                AnkiCard.user_id == uid,
                captured_in_scope(AnkiCard.source_conversation_id, AnkiCard.chapter_id),
                AnkiCard.retracted_at.is_(None),
                AnkiCard.created_at >= start,
                AnkiCard.created_at < end,
            )
            .order_by(desc(AnkiCard.id))
            .limit(4)
        )
    ).all()

    wq_rows = (
        await db.execute(
            select(WrongQuestion.id, WrongQuestion.knowledge_point, WrongQuestion.error_type)
            .join(Question, Question.id == WrongQuestion.question_id)
            .where(
                WrongQuestion.user_id == uid,
                Question.user_id == uid,
                captured_in_scope(WrongQuestion.source_conversation_id, Question.chapter_id),
                WrongQuestion.retracted_at.is_(None),
                WrongQuestion.last_wrong_at >= start,
                WrongQuestion.last_wrong_at < end,
            )
            .order_by(desc(WrongQuestion.id))
            .limit(3)
        )
    ).all()

    # Best resume route for one-click "直接续学"
    continue_route = "/"
    if target:
        continue_route = f"/conversations/{target.id}"
    elif chapter_state is not None and chapter_state.last_conversation_id:
        continue_route = f"/conversations/{int(chapter_state.last_conversation_id)}"
    elif recent and chapter_state is None:
        continue_route = f"/conversations/{recent[0].id}"
    elif goal is not None and goal.material_id is not None:
        continue_route = f"/materials?id={int(goal.material_id)}"

    chapter_payload: Optional[dict[str, Any]] = None
    if chapter_state is not None:
        from app.services.chapter_continuation_service import active_chapter_checks

        unresolved, checks = await active_chapter_checks(db, chapter_state)
        linked_ids = {c["conversation_id"] for c in unresolved
                      if isinstance(c, dict) and isinstance(c.get("conversation_id"), int)}
        valid_ids = set(await db.scalars(source_ids.where(
            scope.c.id.in_(linked_ids), scope.c.chapter_id == chapter_state.chapter_id,
        ))) if linked_ids else set()
        confusions = []
        for conf in unresolved:
            cid = conf.get("conversation_id") if isinstance(conf, dict) else None
            if cid is not None and (not isinstance(cid, int) or cid not in valid_ids):
                continue
            if isinstance(conf, dict) and str(conf.get("topic") or "").strip():
                confusions.append(str(conf["topic"]).strip()[:80])
            elif isinstance(conf, str) and conf.strip():
                confusions.append(conf.strip()[:80])
            if len(confusions) == 4:
                break
        # A mirrored check must not bypass the confusion's conversation scope.
        linked_topics = {c.get('topic') for c in unresolved if isinstance(c, dict) and c.get('conversation_id')}
        checks = [s for s in checks if s not in linked_topics or s[:80] in confusions]
        chapter_payload = {
            "chapter_id": chapter_state.chapter_id,
            "chapter_title": (chapter_title or "")[:80],
            "material_title": (material_title or "")[:80],
            "stop_point": str(chapter_state.current_stop_point or "").strip()[:140],
            # Settlement summaries and self-reports are not independently verified answers.
            "mastered": [],
            "pending_checks": [str(x).strip()[:80] for x in checks[:4] if str(x).strip()],
            "confusions": confusions,
            "updated_at": to_utc_iso(chapter_state.updated_at) if chapter_state.updated_at else "",
        }

    evidence_refs: list[dict[str, Any]] = []
    for sid, _, _ in session_rows:
        evidence_refs.append({"kind": "session", "id": int(sid)})
    for assessment in eval_rows:
        evidence_refs.append({"kind": "evaluation", "id": int(assessment.id)})
    for cid, _, _ in card_rows:
        evidence_refs.append({"kind": "anki_card", "id": int(cid)})

    sessions_payload = [
        {"id": int(sid), "title": str(title or "")[:100], "summary": str(summary or "").strip()[:160]}
        for sid, title, summary in session_rows
    ]
    evals_payload = [
        {"id": int(row.id), "passed": False if row.passed is False else None,
         "verification": "unverified", "title": str(row.title or "")[:100]}
        for row in eval_rows
    ]
    cards_payload = [
        {"id": int(cid), "front": str(front or "")[:100], "category": str(cat or "")[:40]}
        for cid, front, cat in card_rows
    ]
    wqs_payload = [
        {"id": int(wid), "kp": str(kp or "")[:60], "error_type": str(et or "")[:30]}
        for wid, kp, et in wq_rows
    ]

    fresh_checkpoint = bool(
        chapter_payload and start <= chapter_state.updated_at < end
        and (chapter_payload["stop_point"] or chapter_payload["pending_checks"] or chapter_payload["confusions"])
    )
    evidence = {
        'last_review_withdrawal': to_utc_iso(last_withdrawal) if last_withdrawal else None,
        "goal_title": (goal.title or "").strip()[:120] if goal is not None else None,
        "next_task_title": next_task.title.strip() if next_task else None,
        "chapter_title": chapter_title,
        "material_title": material_title,
        "conversations": conv_digests,
        "chapter_state": chapter_payload,
        "sessions": sessions_payload,
        "evaluations": evals_payload,
        "cards": cards_payload,
        "wrong_questions": wqs_payload,
        "evidence_refs": evidence_refs[:16],
        "continue_route": continue_route,
        "has_today_activity": bool(conv_digests or sessions_payload or evals_payload or cards_payload
                                   or wqs_payload or fresh_checkpoint),
    }
    if include_answers:
        answer = await _answer_checkpoint(db, uid, goal, source_ids, chapter_ids, material_ids, start, end, target)
        if answer:
            evidence.update(answer_fact=answer["fact"], answer_event_id=answer["event_id"], has_today_activity=True)
            practice = answer.get('practice')
            previous_activity = max((c['updated_at'] for c in conv_digests), default='')
            if practice and goal and practice['at'] >= previous_activity:
                for row, payload in zip(eval_rows, evals_payload):
                    if row.id != practice['evaluation_id'] or row.status not in ('pending', 'in_progress'):
                        continue
                    if (practice['objective'] and row.passed is True and row.help_state == 'none'
                            and row.assessment_status == 'objective_verified'
                            and row.source_event_id in (None, answer['event_id'])):
                        payload.update(passed=True, verification='verified_correct')
                        evidence['practice_step'] = '换一个条件或场景，看看刚才的判断是否仍成立。'
                    elif not practice['objective']:
                        evidence['practice_step'] = '接着上次的解释，试着给出一个新例子，说明它为什么成立。'
                    if evidence.get('practice_step') and not continue_route.startswith('/conversations/'):
                        evidence['practice_route'] = f"/practice/{practice['task_id']}?after_attempt={row.id}"
                        evidence['next_task_title'] = payload['title']
                    break
    fingerprint_material = {
        "user_id": uid, "goal_id": goal.id if goal else None,
        "conversation_id": conversation_id, "next_task_id": next_task.id if next_task else None,
        "start": to_utc_iso(start), "end": to_utc_iso(end), "evidence": evidence,
    }
    evidence["evidence_hash"] = hashlib.sha256(
        json.dumps(fingerprint_material, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]
    if previous_answer_id and not evidence["has_today_activity"]:
        # Scope and source can change overnight. This evidence is only used
        # for revalidation and never contributes to today's fingerprint.
        evidence["previous_answer"] = await _answer_checkpoint(
            db, uid, goal, source_ids, chapter_ids, material_ids, start - timedelta(days=4), start,
            target=None, event_id=previous_answer_id,
        )
    return evidence


def _build_heuristic_handoff(
    evidence: dict[str, Any],
    previous_card: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    prev = previous_card or {}
    ch = evidence.get("chapter_state") or {}
    convs = evidence.get("conversations") or []
    completed: list[str] = []
    # Previous automatic prose has no independent provenance. Rebuild from live sources.
    pending: list[str] = []

    # Conversation titles, generated summaries and timers are resume context,
    # never accomplishments. Only the separately validated answer may be shown.
    if evidence.get("answer_fact"):
        completed.append(evidence["answer_fact"])

    for ev in evidence.get("evaluations") or []:
        if ev.get("passed") is not True and ev.get("title"):
            pending.append(ev["title"])
    for chk in ch.get("pending_checks") or []:
        pending.append(chk)
    for conf in ch.get("confusions") or []:
        pending.append(conf)
    for wq in evidence.get("wrong_questions") or []:
        if wq.get("kp"):
            pending.append(f"复盘易错点：{wq['kp']}")
    for card in evidence.get("cards") or []:
        if card.get("front") and len(pending) < 4:
            pending.append(card["front"][:100])

    stop_point = (ch.get("stop_point") or "").strip()
    stage = (
        (evidence.get("material_title") or "").strip()
        or (evidence.get("chapter_title") or "").strip()
        or (evidence.get("goal_title") or "").strip()
        or (convs[0]["title"] if convs and convs[0].get("title") else "")
        or "当前学习阶段"
    )[:180]
    next_lesson = (
        stop_point
        or (evidence.get("next_task_title") or "").strip()
        or (evidence.get("chapter_title") or "").strip()
        or (convs[0]["title"] if convs and convs[0].get("title") else "")
        or (evidence.get("goal_title") or "").strip()
        or "继续当前学习主题"
    )[:180]

    dedup_completed = _dedupe_lines(completed, limit=4)
    dedup_pending = _dedupe_lines(pending, limit=4)
    if evidence.get('practice_step'):
        next_step = evidence['practice_step']
    elif dedup_pending:
        next_step = f"先独立复述或检验「{dedup_pending[0][:90]}」，确认吃透后继续推进「{next_lesson[:70]}」"
    elif stop_point:
        next_step = f"直接从断点「{stop_point[:120]}」继续往下学"
    else:
        next_step = f"回到「{next_lesson[:120]}」继续下一小步"

    return {
        "stage": stage,
        "teaching_round": prev.get("teaching_round"),
        "next_lesson": next_lesson,
        "completed": dedup_completed,
        "pending_verification": dedup_pending,
        "next_step": next_step[:400],
        "evidence_refs": evidence.get("evidence_refs") or [],
    }


async def _synthesize_handoff_with_ai(
    db: AsyncSession,
    uid: int,
    evidence: dict[str, Any],
    previous_card: Optional[dict[str, Any]],
    *,
    create_provider_fn: Optional[Callable[..., Any]] = None,
    timeout_seconds: Optional[float] = None,
) -> Optional[dict[str, Any]]:
    provider = None
    try:
        locale = await user_locale(db, uid)
        provider = await _create_handoff_provider(db, uid, create_provider_fn=create_provider_fn)
        if provider is None:
            return None

        effective_timeout = (
            float(timeout_seconds)
            if timeout_seconds is not None
            else resolve_silent_timeout(
                provider,
                default_timeout=settings.SILENT_HANDOFF_TIMEOUT_SECONDS,
                local_timeout=settings.SILENT_LOCAL_HANDOFF_TIMEOUT_SECONDS,
            )
        )

        # Release DB snapshot before upstream LLM network I/O.
        await db.rollback()

        compact_input = {
            "goal_title": evidence.get("goal_title"),
            "material_title": evidence.get("material_title"),
            "chapter_title": evidence.get("chapter_title"),
            "next_task_title": evidence.get("next_task_title"),
            "conversations": [
                {
                    "title": c["title"],
                    "summary": c["summary"],
                    **({"open_questions": c["open_questions"]} if c.get("open_questions") else {}),
                    **({"confusions": c["confusions"]} if c.get("confusions") else {}),
                }
                for c in (evidence.get("conversations") or [])
            ],
            "chapter_state": evidence.get("chapter_state"),
            "study_sessions": evidence.get("sessions"),
            "evaluations": evidence.get("evaluations"),
            "new_flashcards": evidence.get("cards"),
            "wrong_questions": evidence.get("wrong_questions"),
        }
        user_payload = wrap_untrusted_context(
            "daily_study_evidence",
            json.dumps(compact_input, ensure_ascii=False),
            source=f"daily_handoff:{uid}",
        )
        system_prompt = (
            "你是学习者的专属学习交接助手。请根据今天的结构化学习线索，静默整理一份简洁、像真人导师写的「每日学习交接卡」，输出严格 JSON 对象，不要附加解释或 Markdown。\n"
            "要求：\n"
            "1. stage: 当前所处学习阶段或主题脉络（1句，<=50字）。\n"
            "2. next_lesson: 明天最值得直接续学的具体节点/课节（<=60字）。\n"
            "3. completed 由系统根据真实回答填写，返回空数组。自评、摘要和 AI 反馈不证明独立掌握，不能把看过写成通过。\n"
            "4. pending_verification: 0到4条今天暴露出、明天需要优先独立验收或防遗忘的薄弱点（每条<=90字）。\n"
            "5. next_step: 明天打开软件第一件事该如何无缝接上（具体可执行的一句话，<=160字）。\n"
            '输出格式：{"stage":"...","next_lesson":"...","completed":["..."],"pending_verification":["..."],"next_step":"..."}\n'
            + language_instruction(locale)
        )
        raw = await call_silent_structured_text(
            provider,
            messages=[{"role": "user", "content": user_payload}],
            system_prompt=system_prompt,
            temperature=0.2,
            base_max_tokens=1000,
            reasoning_max_tokens=8192,
            timeout=effective_timeout,
        )
        parsed = parse_structured_json(raw)
        if not isinstance(parsed, dict) or not all(
            isinstance(parsed.get(k), str) and parsed[k].strip() for k in ("stage", "next_lesson", "next_step")
        ):
            return None
        fallback = _build_heuristic_handoff(evidence, previous_card)
        stage = str(parsed.get("stage") or "").strip()[:180] or fallback["stage"]
        next_lesson = str(parsed.get("next_lesson") or "").strip()[:180] or fallback["next_lesson"]
        next_step = str(parsed.get("next_step") or "").strip()[:400] or fallback["next_step"]
        pending_raw = parsed.get("pending_verification")
        pending = (
            _dedupe_lines([str(x) for x in pending_raw if isinstance(x, str)], limit=6)
            if isinstance(pending_raw, list)
            else fallback["pending_verification"]
        )
        return {
            "stage": stage,
            "teaching_round": (previous_card or {}).get("teaching_round"),
            "next_lesson": next_lesson,
            "completed": fallback["completed"],
            "pending_verification": pending,
            "next_step": next_step,
            "evidence_refs": evidence.get("evidence_refs") or [],
        }
    except Exception as exc:
        logger.debug("AI 每日学习交接卡生成降级为规则汇总 uid=%s err=%s", uid, type(exc).__name__)
        return None
    finally:
        if provider is not None:
            await close_provider_safely(provider)


async def get_or_generate_auto_daily_handoff(
    db: AsyncSession,
    uid: int,
    *,
    conversation_id: int | None = None,
    goal_id: int | None = None,
    timezone: str | None = None,
    allow_llm: bool = True,
    force: bool = False,
    now=None,
    create_provider_fn: Optional[Callable[..., Any]] = None,
) -> dict[str, Any]:
    """Standalone generation; domain transactions use auto_sync_daily_handoff instead."""
    from app.services.handoff_refinement import prepare_handoff, refine_handoff

    result = await prepare_handoff(db, uid, goal_id=goal_id, conversation_id=conversation_id,
                                   timezone=timezone, now=now, force=force, immediate=allow_llm)
    if allow_llm and result.get("refining"):
        return await refine_handoff(db, uid, result["scope_key"], now=now, create_provider_fn=create_provider_fn)
    return result


async def read_cached_daily_handoff_summary(db: AsyncSession, uid: int) -> Optional[dict[str, Any]]:
    from app.services.handoff_refinement import current_handoff
    return await current_handoff(db, uid)


async def auto_sync_daily_handoff(
    db: AsyncSession,
    uid: int,
    *,
    conversation_id: int | None = None,
    goal_id: int | None = None,
    allow_llm: bool = True,
    now=None,
) -> dict | None:
    """Silently build/update today's daily handoff card from study evidence (no manual form needed)."""
    from app.services.handoff_refinement import prepare_handoff
    # Settlement owns its transaction. Enqueue only: never roll back its writes
    # or wait for a provider while holding the learner's mutation lock.
    async with db.begin_nested():
        result = await prepare_handoff(db, uid, goal_id=goal_id, conversation_id=conversation_id,
                                       immediate=allow_llm, now=now)
    return result if result.get("status") == "ready" else None


