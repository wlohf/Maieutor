"""Owned handoffs. Writes are isolated from grades, learner state and review scheduling."""
from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import date
import hashlib
import json
import logging
import re
from typing import Any, Callable, Optional

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.base import close_provider_safely
from app.ai.factory import AIProviderFactory
from app.i18n import language_instruction, user_locale
from app.models.anki import AnkiCard
from app.models.concept import Concept
from app.models.goal import Goal, Task
from app.models.learning_handoff import LearningHandoff
from app.models.learning_roadmap import LearningRoadmapVersion
from app.models.memory import UserMemory
from app.models.note import Note
from app.models.progress import OutputEvaluation
from app.models.question import WrongQuestion
from app.models.session import StudySession
from app.schemas.learning_handoff import HandoffSave
from app.services.behavior_evidence_service import resolve_analysis_time_zone
from app.services.coach_time_service import local_day_utc_bounds, normalize_coach_time_zone
from app.utils.error_safety import redact_sensitive_text
from app.utils.mutation_lock import lock_user_mutation
from app.utils.prompt_safety import wrap_untrusted_context
from app.utils.utc import to_utc_iso, utc_now_db

logger = logging.getLogger(__name__)
_AUTO_HANDOFF_CACHE_KEY = "daily_ai_handoff_cache"


class HandoffError(ValueError):
    def __init__(self, status, message):
        self.status = status
        super().__init__(message)


async def _goal(db, uid, goal_id):
    goal = await db.scalar(select(Goal.id).where(Goal.id == goal_id, Goal.user_id == uid))
    if goal is None:
        raise HandoffError(404, "Goal not found")
    return goal


async def day_bounds(db, uid, timezone, now):
    if timezone:
        try:
            zone = normalize_coach_time_zone(timezone)
        except ValueError as exc:
            raise HandoffError(422, "Unknown time zone") from exc
    else:
        zone, _ = await resolve_analysis_time_zone(db, uid)
    return local_day_utc_bounds(now, time_zone=zone)


def _view(row):
    return {"id": row.id, "goal_id": row.goal_id, "study_date": row.study_date.isoformat(),
            "version": row.version, "updated_at": to_utc_iso(row.updated_at), **row.content}


async def read_handoff(db: AsyncSession, uid: int, goal_id: int | None = None, study_date: date | None = None):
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
    return {"status": "found" if row else "empty", "handoff": _view(row) if row else None}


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
        LearningHandoff.goal_id == data.goal_id, LearningHandoff.study_date == day))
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
    today, start, end = await day_bounds(db, uid, timezone, now or utc_now_db())
    recent = (await read_handoff(db, uid, goal_id))["handoff"]
    today_card = (await read_handoff(db, uid, goal_id, today))["handoff"]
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


def _extract_json_object(raw: str) -> dict[str, Any]:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("AI handoff output is not a JSON object")
    return parsed


async def _read_auto_handoff_cache(db: AsyncSession, uid: int) -> Optional[dict[str, Any]]:
    row = await db.scalar(
        select(UserMemory).where(
            UserMemory.user_id == uid,
            UserMemory.memory_key == _AUTO_HANDOFF_CACHE_KEY,
        )
    )
    if row is None or not row.memory_value:
        return None
    try:
        parsed = json.loads(row.memory_value)
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


async def _write_auto_handoff_cache(
    db: AsyncSession,
    uid: int,
    payload: dict[str, Any],
    moment,
) -> None:
    serialized = json.dumps(payload, ensure_ascii=False)
    row = await db.scalar(
        select(UserMemory).where(
            UserMemory.user_id == uid,
            UserMemory.memory_key == _AUTO_HANDOFF_CACHE_KEY,
        )
    )
    if row is None:
        row = UserMemory(
            user_id=uid,
            memory_key=_AUTO_HANDOFF_CACHE_KEY,
            memory_value=serialized,
            category="system",
            confidence=1.0,
            status="ignored",
            memory_type="semantic",
            last_seen_at=moment,
            is_locked=1,
        )
        db.add(row)
    else:
        row.memory_value = serialized
        row.status = "ignored"
        row.category = "system"
        row.last_seen_at = moment
        row.is_locked = 1
    await db.flush()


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


async def _collect_daily_study_evidence(
    db: AsyncSession,
    uid: int,
    *,
    goal: Optional[Goal],
    conversation_id: int | None,
    start,
    end,
) -> dict[str, Any]:
    from app.models.chat import ChatConversation
    from app.models.material import Chapter, ChapterLearningState, Material
    from app.models.memory import ConversationSummary

    conv_rows: list[ChatConversation] = []
    seen_conv_ids: set[int] = set()
    if conversation_id is not None:
        focused_conv = await db.scalar(
            select(ChatConversation).where(
                ChatConversation.id == conversation_id,
                ChatConversation.user_id == uid,
            )
        )
        if focused_conv is not None:
            conv_rows.append(focused_conv)
            seen_conv_ids.add(int(focused_conv.id))

    today_convs = list(
        (
            await db.scalars(
                select(ChatConversation)
                .where(
                    ChatConversation.user_id == uid,
                    ChatConversation.is_archived.is_(False),
                    ChatConversation.updated_at >= start,
                    ChatConversation.updated_at < end,
                )
                .order_by(desc(ChatConversation.updated_at), desc(ChatConversation.id))
                .limit(3)
            )
        ).all()
    )
    for c in today_convs:
        if int(c.id) not in seen_conv_ids:
            conv_rows.append(c)
            seen_conv_ids.add(int(c.id))

    conv_digests: list[dict[str, Any]] = []
    if conv_rows:
        summary_rows = list(
            (
                await db.scalars(
                    select(ConversationSummary).where(
                        ConversationSummary.user_id == uid,
                        ConversationSummary.conversation_id.in_([int(c.id) for c in conv_rows]),
                    )
                )
            ).all()
        )
        summary_by_cid = {int(s.conversation_id): s for s in summary_rows}
        for c in conv_rows[:3]:
            srow = summary_by_cid.get(int(c.id))
            summary_snippet = ""
            if srow and (srow.summary or "").strip():
                summary_snippet = re.sub(r"\s+", " ", srow.summary.strip())[:280]
            conv_digests.append({
                "id": int(c.id),
                "title": (c.title or "").strip()[:80],
                "summary": summary_snippet,
                "open_questions": str(srow.open_questions or "").strip()[:160] if srow and srow.open_questions else "",
                "confusions": str(srow.confusions or "").strip()[:160] if srow and srow.confusions else "",
                "updated_at": to_utc_iso(c.updated_at) if c.updated_at else "",
                "chapter_id": getattr(c, "chapter_id", None),
                "material_id": getattr(c, "material_id", None),
            })

    # Chapter learning state (linked to focused conversation, active goal, or latest updated today)
    chapter_state: Optional[ChapterLearningState] = None
    chapter_title: Optional[str] = None
    material_title: Optional[str] = None
    target_chapter_id = next((c["chapter_id"] for c in conv_digests if c.get("chapter_id")), None)
    if target_chapter_id is not None:
        ch_row = (
            await db.execute(
                select(ChapterLearningState, Chapter.title, Material.title)
                .join(Chapter, Chapter.id == ChapterLearningState.chapter_id)
                .join(Material, Material.id == Chapter.material_id)
                .where(
                    ChapterLearningState.user_id == uid,
                    ChapterLearningState.chapter_id == target_chapter_id,
                )
                .limit(1)
            )
        ).first()
        if ch_row:
            chapter_state, chapter_title, material_title = ch_row[0], ch_row[1], ch_row[2]
        else:
            title_row = (
                await db.execute(
                    select(Chapter.title, Material.title)
                    .join(Material, Material.id == Chapter.material_id)
                    .where(Chapter.id == target_chapter_id, Material.user_id == uid)
                )
            ).first()
            if title_row:
                chapter_title, material_title = title_row[0], title_row[1]
    if chapter_state is None and goal is not None and goal.material_id is not None:
        ch_row = (
            await db.execute(
                select(ChapterLearningState, Chapter.title, Material.title)
                .join(Chapter, Chapter.id == ChapterLearningState.chapter_id)
                .join(Material, Material.id == Chapter.material_id)
                .where(ChapterLearningState.user_id == uid, Chapter.material_id == goal.material_id)
                .order_by(desc(ChapterLearningState.updated_at))
                .limit(1)
            )
        ).first()
        if ch_row:
            chapter_state, chapter_title, material_title = ch_row[0], ch_row[1], ch_row[2]
    if chapter_state is None:
        ch_row = (
            await db.execute(
                select(ChapterLearningState, Chapter.title, Material.title)
                .join(Chapter, Chapter.id == ChapterLearningState.chapter_id)
                .join(Material, Material.id == Chapter.material_id)
                .where(
                    ChapterLearningState.user_id == uid,
                    ChapterLearningState.updated_at >= start,
                    ChapterLearningState.updated_at < end,
                )
                .order_by(desc(ChapterLearningState.updated_at))
                .limit(1)
            )
        ).first()
        if ch_row:
            chapter_state, chapter_title, material_title = ch_row[0], ch_row[1], ch_row[2]

    # Today's study sessions & evaluations
    session_stmt = select(StudySession.id, Task.title, StudySession.summary, Task.goal_id).join(Task).where(
        StudySession.user_id == uid,
        StudySession.ended_at >= start,
        StudySession.ended_at < end,
    )
    if goal is not None:
        session_stmt = session_stmt.where(Task.goal_id == goal.id)
    session_rows = (await db.execute(session_stmt.order_by(desc(StudySession.ended_at)).limit(4))).all()

    eval_stmt = select(OutputEvaluation.id, OutputEvaluation.passed, Task.title).join(
        Task, Task.id == OutputEvaluation.task_id
    ).where(
        OutputEvaluation.user_id == uid,
        OutputEvaluation.created_at >= start,
        OutputEvaluation.created_at < end,
    )
    if goal is not None:
        eval_stmt = eval_stmt.where(Task.goal_id == goal.id)
    eval_rows = (await db.execute(eval_stmt.order_by(desc(OutputEvaluation.id)).limit(4))).all()

    # Today's newly captured Anki cards & wrong questions (concise fronts/topics only)
    card_rows = (
        await db.execute(
            select(AnkiCard.id, AnkiCard.front, AnkiCard.category)
            .where(
                AnkiCard.user_id == uid,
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
            .where(
                WrongQuestion.user_id == uid,
                WrongQuestion.retracted_at.is_(None),
                WrongQuestion.last_wrong_at >= start,
                WrongQuestion.last_wrong_at < end,
            )
            .order_by(desc(WrongQuestion.id))
            .limit(3)
        )
    ).all()

    next_task_title: Optional[str] = None
    if goal is not None:
        raw_next_task = await db.scalar(
            select(Task.title)
            .where(Task.goal_id == goal.id, Task.status != "completed")
            .order_by(Task.planned_date.asc().nullslast(), Task.id.asc())
            .limit(1)
        )
        next_task_title = str(raw_next_task).strip() if raw_next_task else None

    # Best resume route for one-click "直接续学"
    continue_route = "/"
    if conv_digests:
        continue_route = f"/conversations/{conv_digests[0]['id']}"
    elif chapter_state is not None and chapter_state.last_conversation_id:
        continue_route = f"/conversations/{int(chapter_state.last_conversation_id)}"
    elif goal is not None and goal.material_id is not None:
        continue_route = f"/materials?id={int(goal.material_id)}"

    chapter_payload: Optional[dict[str, Any]] = None
    if chapter_state is not None:
        confusions = []
        for conf in (chapter_state.unresolved_confusions or [])[:4]:
            if isinstance(conf, dict) and str(conf.get("topic") or "").strip():
                confusions.append(str(conf["topic"]).strip()[:80])
            elif isinstance(conf, str) and conf.strip():
                confusions.append(conf.strip()[:80])
        chapter_payload = {
            "chapter_title": (chapter_title or "")[:80],
            "material_title": (material_title or "")[:80],
            "stop_point": str(chapter_state.current_stop_point or "").strip()[:140],
            "mastered": [str(x).strip()[:80] for x in (chapter_state.mastered_points or [])[:4] if str(x).strip()],
            "pending_checks": [str(x).strip()[:80] for x in (chapter_state.pending_checks or [])[:4] if str(x).strip()],
            "confusions": confusions,
            "updated_at": to_utc_iso(chapter_state.updated_at) if chapter_state.updated_at else "",
        }

    evidence_refs: list[dict[str, Any]] = []
    for sid, _, _, _ in session_rows:
        evidence_refs.append({"kind": "session", "id": int(sid)})
    for eid, _, _ in eval_rows:
        evidence_refs.append({"kind": "evaluation", "id": int(eid)})
    for cid, _, _ in card_rows:
        evidence_refs.append({"kind": "anki_card", "id": int(cid)})

    sessions_payload = [
        {"id": int(sid), "title": str(title or "")[:100], "summary": str(summary or "").strip()[:160]}
        for sid, title, summary, _ in session_rows
    ]
    evals_payload = [
        {"id": int(eid), "passed": passed, "title": str(title or "")[:100]}
        for eid, passed, title in eval_rows
    ]
    cards_payload = [
        {"id": int(cid), "front": str(front or "")[:100], "category": str(cat or "")[:40]}
        for cid, front, cat in card_rows
    ]
    wqs_payload = [
        {"id": int(wid), "kp": str(kp or "")[:60], "error_type": str(et or "")[:30]}
        for wid, kp, et in wq_rows
    ]

    has_today_activity = bool(
        conv_digests or sessions_payload or evals_payload or cards_payload or wqs_payload or chapter_payload
    )

    fingerprint_material = {
        "goal_id": int(goal.id) if goal is not None else None,
        "convs": [(c["id"], c["title"], c["summary"], c["updated_at"]) for c in conv_digests],
        "chapter": chapter_payload,
        "sessions": [s["id"] for s in sessions_payload],
        "evals": [(e["id"], e["passed"]) for e in evals_payload],
        "cards": [c["id"] for c in cards_payload],
        "wqs": [w["id"] for w in wqs_payload],
    }
    evidence_hash = hashlib.sha256(
        json.dumps(fingerprint_material, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]

    return {
        "goal_title": (goal.title or "").strip()[:120] if goal is not None else None,
        "next_task_title": next_task_title,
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
        "has_today_activity": has_today_activity,
        "evidence_hash": evidence_hash,
    }


def _build_heuristic_handoff(
    evidence: dict[str, Any],
    previous_card: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    prev = previous_card or {}
    ch = evidence.get("chapter_state") or {}
    convs = evidence.get("conversations") or []
    completed: list[str] = []
    pending: list[str] = list(prev.get("pending_verification") or [])

    for sess in evidence.get("sessions") or []:
        completed.append((sess.get("summary") or sess.get("title") or "").strip())
    for pt in ch.get("mastered") or []:
        completed.append(pt)
    for c in convs:
        if c.get("summary"):
            completed.append(c["summary"][:200])
        elif c.get("title"):
            completed.append(f"推进学习对话：{c['title']}")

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
        or (prev.get("stage") or "").strip()
        or (convs[0]["title"] if convs and convs[0].get("title") else "")
        or "当前学习阶段"
    )[:180]
    next_lesson = (
        stop_point
        or (evidence.get("next_task_title") or "").strip()
        or (evidence.get("chapter_title") or "").strip()
        or (convs[0]["title"] if convs and convs[0].get("title") else "")
        or (prev.get("next_lesson") or "").strip()
        or (evidence.get("goal_title") or "").strip()
        or "继续当前学习主题"
    )[:180]

    dedup_completed = _dedupe_lines(completed, limit=4)
    dedup_pending = _dedupe_lines(pending, limit=4)
    if dedup_pending:
        next_step = f"先独立复述或检验「{dedup_pending[0][:90]}」，确认吃透后继续推进「{next_lesson[:70]}」"
    elif stop_point:
        next_step = f"直接从断点「{stop_point[:120]}」继续往下学"
    else:
        next_step = (prev.get("next_step") or "").strip() or f"回到「{next_lesson[:120]}」继续下一小步"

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
    timeout_seconds: float = 15.0,
) -> Optional[dict[str, Any]]:
    provider = None
    try:
        locale = await user_locale(db, uid)
        provider = await _create_handoff_provider(db, uid, create_provider_fn=create_provider_fn)
        if provider is None:
            return None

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
            "previous_handoff": (
                {
                    "stage": previous_card.get("stage"),
                    "next_lesson": previous_card.get("next_lesson"),
                    "pending_verification": (previous_card.get("pending_verification") or [])[:3],
                }
                if previous_card
                else None
            ),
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
            "3. completed: 1到4条今天真正拿下的核心进展（用人话提炼收获，不要机械照抄原始标题，每条<=90字）。\n"
            "4. pending_verification: 0到4条今天暴露出、明天需要优先独立验收或防遗忘的薄弱点（每条<=90字）。\n"
            "5. next_step: 明天打开软件第一件事该如何无缝接上（具体可执行的一句话，<=160字）。\n"
            '输出格式：{"stage":"...","next_lesson":"...","completed":["..."],"pending_verification":["..."],"next_step":"..."}\n'
            + language_instruction(locale)
        )
        raw = await asyncio.wait_for(
            provider.chat(
                messages=[{"role": "user", "content": user_payload}],
                system_prompt=system_prompt,
                temperature=0.2,
            ),
            timeout=timeout_seconds,
        )
        parsed = _extract_json_object(raw)
        fallback = _build_heuristic_handoff(evidence, previous_card)
        stage = str(parsed.get("stage") or "").strip()[:180] or fallback["stage"]
        next_lesson = str(parsed.get("next_lesson") or "").strip()[:180] or fallback["next_lesson"]
        next_step = str(parsed.get("next_step") or "").strip()[:400] or fallback["next_step"]
        completed_raw = parsed.get("completed")
        pending_raw = parsed.get("pending_verification")
        completed = (
            _dedupe_lines([str(x) for x in completed_raw if isinstance(x, str)], limit=6)
            if isinstance(completed_raw, list)
            else fallback["completed"]
        )
        pending = (
            _dedupe_lines([str(x) for x in pending_raw if isinstance(x, str)], limit=6)
            if isinstance(pending_raw, list)
            else fallback["pending_verification"]
        )
        return {
            "stage": stage,
            "teaching_round": (previous_card or {}).get("teaching_round"),
            "next_lesson": next_lesson,
            "completed": completed,
            "pending_verification": pending,
            "next_step": next_step,
            "evidence_refs": evidence.get("evidence_refs") or [],
        }
    except Exception as exc:
        logger.debug("AI 每日学习交接卡生成降级为规则汇总 uid=%s err=%s", uid, exc)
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
    """Read or silently AI-synthesize today's daily study handoff (works with or without Goals).

    Uses an evidence fingerprint cache so repeated TodayPage visits cost 0 LLM tokens when
    no new study progress has happened since the last synthesis.
    """
    from app.models.chat import ChatConversation
    from app.models.material import Chapter

    moment = now or utc_now_db()
    today, start, end = await day_bounds(db, uid, timezone, moment)
    today_iso = today.isoformat()

    # Resolve linked active Goal if any (optional — never blocks goal-less learners!)
    goal: Optional[Goal] = None
    if goal_id is not None:
        goal = await db.scalar(select(Goal).where(Goal.id == goal_id, Goal.user_id == uid))
    if goal is None and conversation_id is not None:
        conv = await db.scalar(
            select(ChatConversation).where(
                ChatConversation.id == conversation_id,
                ChatConversation.user_id == uid,
            )
        )
        if conv is not None:
            mat_id = getattr(conv, "material_id", None)
            if mat_id is None and getattr(conv, "chapter_id", None) is not None:
                mat_id = await db.scalar(select(Chapter.material_id).where(Chapter.id == conv.chapter_id))
            if mat_id is not None:
                goal = await db.scalar(
                    select(Goal)
                    .where(Goal.user_id == uid, Goal.status == "active", Goal.material_id == mat_id)
                    .order_by(Goal.updated_at.desc(), Goal.id.desc())
                    .limit(1)
                )
    if goal is None:
        goal = await db.scalar(
            select(Goal)
            .where(Goal.user_id == uid, Goal.status == "active")
            .order_by(Goal.updated_at.desc(), Goal.id.desc())
            .limit(1)
        )

    goal_id_val = int(goal.id) if goal is not None else None
    goal_title = (goal.title or "").strip() if goal is not None else None

    evidence = await _collect_daily_study_evidence(
        db,
        uid,
        goal=goal,
        conversation_id=conversation_id,
        start=start,
        end=end,
    )
    cached = await _read_auto_handoff_cache(db, uid)

    # 1. Fingerprint cache hit: 0 LLM calls!
    if (
        not force
        and cached
        and cached.get("study_date") == today_iso
        and cached.get("evidence_hash") == evidence["evidence_hash"]
        and cached.get("goal_id") == goal_id_val
        and isinstance(cached.get("handoff"), dict)
    ):
        return {
            "status": "ready",
            "is_today": True,
            "generated_by": cached.get("generated_by") or "ai",
            "study_date": today_iso,
            "updated_at": cached.get("updated_at") or to_utc_iso(moment),
            "goal_id": goal_id_val,
            "goal_title": goal_title,
            "continue_route": cached.get("continue_route") or evidence["continue_route"],
            "handoff": cached["handoff"],
        }

    # 2. If there is no study activity today yet, return latest saved/cached handoff without burning tokens.
    if not evidence["has_today_activity"]:
        if goal is not None:
            latest_saved = (await read_handoff(db, uid, goal_id_val))["handoff"]
            if latest_saved:
                return {
                    "status": "ready",
                    "is_today": latest_saved["study_date"] == today_iso,
                    "generated_by": "saved",
                    "study_date": latest_saved["study_date"],
                    "updated_at": latest_saved.get("updated_at"),
                    "goal_id": goal_id_val,
                    "goal_title": goal_title,
                    "continue_route": evidence["continue_route"],
                    "handoff": {
                        "stage": latest_saved["stage"],
                        "teaching_round": latest_saved.get("teaching_round"),
                        "next_lesson": latest_saved["next_lesson"],
                        "completed": latest_saved.get("completed") or [],
                        "pending_verification": latest_saved.get("pending_verification") or [],
                        "next_step": latest_saved["next_step"],
                        "evidence_refs": latest_saved.get("evidence_refs") or [],
                    },
                }
        if cached and isinstance(cached.get("handoff"), dict):
            return {
                "status": "ready",
                "is_today": cached.get("study_date") == today_iso,
                "generated_by": cached.get("generated_by") or "ai",
                "study_date": cached.get("study_date") or today_iso,
                "updated_at": cached.get("updated_at"),
                "goal_id": cached.get("goal_id"),
                "goal_title": cached.get("goal_title"),
                "continue_route": cached.get("continue_route") or "/",
                "handoff": cached["handoff"],
            }
        return {
            "status": "empty",
            "is_today": False,
            "generated_by": None,
            "study_date": today_iso,
            "updated_at": None,
            "goal_id": goal_id_val,
            "goal_title": goal_title,
            "continue_route": "/",
            "handoff": None,
        }

    # 3. Synthesize fresh handoff via AI (with clean heuristic fallback when AI is unavailable).
    previous_card: Optional[dict[str, Any]] = None
    expected_version = 0
    if goal is not None:
        today_saved = (await read_handoff(db, uid, goal_id_val, today))["handoff"]
        if today_saved:
            previous_card = today_saved
            expected_version = int(today_saved["version"])
        else:
            previous_card = (await read_handoff(db, uid, goal_id_val))["handoff"]
    elif cached and isinstance(cached.get("handoff"), dict):
        previous_card = cached["handoff"]

    ai_card: Optional[dict[str, Any]] = None
    if allow_llm:
        ai_card = await _synthesize_handoff_with_ai(
            db,
            uid,
            evidence,
            previous_card,
            create_provider_fn=create_provider_fn,
        )

    if ai_card is not None:
        card_payload = ai_card
        generated_by = "ai"
    else:
        card_payload = _build_heuristic_handoff(evidence, previous_card)
        generated_by = "heuristic"

    # Persist into durable learning_handoffs table when user has an active Goal (keeps MCP/resume in sync).
    if goal is not None:
        # Filter evidence_refs to goal-valid refs (sessions/evaluations already scoped to goal; anki_card is user-owned).
        save_payload = HandoffSave(
            goal_id=goal_id_val,
            study_date=today,
            time_zone=timezone,
            expected_version=expected_version,
            card=card_payload,
        )
        try:
            saved_res = await save_handoff(db, uid, save_payload, now=moment)
            saved_h = saved_res["handoff"]
            card_payload = {
                "stage": saved_h["stage"],
                "teaching_round": saved_h.get("teaching_round"),
                "next_lesson": saved_h["next_lesson"],
                "completed": saved_h.get("completed") or [],
                "pending_verification": saved_h.get("pending_verification") or [],
                "next_step": saved_h["next_step"],
                "evidence_refs": saved_h.get("evidence_refs") or [],
            }
        except HandoffError as exc:
            logger.debug("learning_handoffs 持久化跳过（保留自动缓存）: %s", exc)

    updated_iso = to_utc_iso(moment)
    cache_record = {
        "study_date": today_iso,
        "evidence_hash": evidence["evidence_hash"],
        "generated_by": generated_by,
        "updated_at": updated_iso,
        "goal_id": goal_id_val,
        "goal_title": goal_title,
        "continue_route": evidence["continue_route"],
        "handoff": card_payload,
    }
    await _write_auto_handoff_cache(db, uid, cache_record, moment)

    return {
        "status": "ready",
        "is_today": True,
        "generated_by": generated_by,
        "study_date": today_iso,
        "updated_at": updated_iso,
        "goal_id": goal_id_val,
        "goal_title": goal_title,
        "continue_route": evidence["continue_route"],
        "handoff": card_payload,
    }


async def read_cached_daily_handoff_summary(db: AsyncSession, uid: int) -> Optional[dict[str, Any]]:
    """Zero-LLM read helper for TodayPrimaryActionCard to stay aligned with the AI handoff card."""
    cached = await _read_auto_handoff_cache(db, uid)
    if cached and isinstance(cached.get("handoff"), dict):
        return cached
    latest = await read_handoff(db, uid)
    if latest.get("handoff"):
        h = latest["handoff"]
        return {
            "study_date": h["study_date"],
            "goal_id": h["goal_id"],
            "continue_route": "/",
            "handoff": h,
        }
    return None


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
    result = await get_or_generate_auto_daily_handoff(
        db,
        uid,
        conversation_id=conversation_id,
        goal_id=goal_id,
        allow_llm=allow_llm,
        now=now,
    )
    return result if result.get("status") == "ready" else None


