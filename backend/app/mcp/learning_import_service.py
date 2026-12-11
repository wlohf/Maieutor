"""Reuse the app's real Anki, wrong-question and roadmap persistence from MCP.

All operations are scoped to an authenticated user, bounded, and committed by the
calling MCP handler. The roadmap importer only creates a reviewable draft.
"""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.mcp.learning_import_schemas import AnkiImportItem, WrongQuestionImportItem
from app.models.anki import AnkiCard
from app.models.goal import Goal
from app.models.learning_roadmap import LearningRoadmapVersion
from app.models.question import Question, QuizRecord, WrongQuestion
from app.routers.wrong_questions import WrongQuestionCreate, create_wrong_question
from app.services.learning_event_service import record_review_scheduled_event
from app.services.roadmap_canvas_service import import_canvas, parse_outline
from app.services.roadmap_diagnostic_service import owned_goal
from app.services.roadmap_version_service import (
    RoadmapVersionConflict, owned_version, sha256, version_dict,
)
from app.utils.mutation_lock import lock_user_mutation
from app.utils.utc import to_utc_iso, utc_now_db


def _norm(text: str) -> str:
    return " ".join((text or "").casefold().split())


def _anki_item(row: AnkiCard) -> dict:
    return {
        "id": int(row.id), "front": row.front, "back": row.back,
        "tags": row.tags, "note": row.note,
        "due_at": to_utc_iso(row.due_at) if row.due_at else None,
    }


async def get_anki_cards(db: AsyncSession, user_id: int, *, query: str | None, limit: int) -> dict:
    stmt = select(AnkiCard).where(AnkiCard.user_id == user_id)
    if query and query.strip():
        escaped = query.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        stmt = stmt.where(
            AnkiCard.front.ilike(f"%{escaped}%", escape="\\") |
            AnkiCard.back.ilike(f"%{escaped}%", escape="\\")
        )
    items = (await db.scalars(stmt.order_by(AnkiCard.id.desc()).limit(limit))).all()
    return {"cards": [_anki_item(item) for item in items], "returned": len(items)}


async def create_anki_cards(db: AsyncSession, user_id: int, cards: list[AnkiImportItem]) -> dict:
    await lock_user_mutation(db, user_id)
    stored = (await db.scalars(select(AnkiCard).where(AnkiCard.user_id == user_id))).all()
    by_front: dict[str, tuple[str, int]] = {
        _norm(row.front): (_norm(row.back), int(row.id)) for row in stored
    }
    created: list[dict] = []
    duplicates: list[dict] = []
    conflicts: list[dict] = []
    for index, item in enumerate(cards):
        front, back = item.front.strip(), item.back.strip()
        key, answer = _norm(front), _norm(back)
        existing = by_front.get(key)
        if existing is not None:
            record = {"index": index, "front": front, "existing_id": existing[1]}
            if existing[0] == answer:
                duplicates.append(record)
            else:
                conflicts.append({**record, "reason": "same_front_different_back"})
            continue
        from app.services.review_auto_tag_service import join_tags, normalize_tag_list, schedule_anki_auto_tag

        clean_tags = join_tags(normalize_tag_list(item.tags, max_tags=5, drop_noise=False), drop_noise=False)
        row = AnkiCard(
            user_id=user_id, front=front, back=back, source="mcp",
            tags=clean_tags,
            tags_source="auto",
            note=(item.note or "").strip() or None,
            due_at=utc_now_db(), interval_days=1, ease_factor=250, repetitions=0,
        )
        db.add(row)
        await db.flush()
        schedule_anki_auto_tag(int(row.id), int(user_id))
        await record_review_scheduled_event(
            db, user_id, entity_type="anki_card", entity_id=int(row.id),
            due_at=row.due_at or utc_now_db(), source="mcp_import",
            item_type="anki_card", item_id=int(row.id), reason="card_imported",
        )
        created.append({"index": index, "id": int(row.id), "front": front})
        by_front[key] = (answer, int(row.id))
    return {
        "created": len(created), "skipped_duplicates": len(duplicates),
        "conflicts": len(conflicts), "created_cards": created,
        "duplicates": duplicates, "conflict_items": conflicts,
    }


async def create_wrong_questions(
    db: AsyncSession, user_id: int, questions: list[WrongQuestionImportItem],
) -> dict:
    await lock_user_mutation(db, user_id)
    rows = (await db.execute(
        select(WrongQuestion.id, Question.content, Question.answer)
        .join(Question, WrongQuestion.question_id == Question.id)
        .where(WrongQuestion.user_id == user_id, Question.user_id == user_id)
    )).all()
    by_content: dict[str, tuple[str, int]] = {
        _norm(content): (_norm(answer or ""), int(wrong_id))
        for wrong_id, content, answer in rows
    }
    created: list[dict] = []
    duplicates: list[dict] = []
    conflicts: list[dict] = []
    for index, item in enumerate(questions):
        key, answer = _norm(item.content), _norm(item.answer)
        existing = by_content.get(key)
        if existing is not None:
            record = {"index": index, "existing_id": existing[1], "content": item.content}
            if existing[0] == answer:
                duplicates.append(record)
            else:
                conflicts.append({**record, "reason": "same_question_different_answer"})
            continue

        # This is the same creation flow used by the native wrong-question UI:
        # concepts, mastery evidence, review schedule, and learning events.
        explanation = (item.explanation or "").strip()
        if item.misconception and item.misconception.strip():
            explanation = (explanation + "\n\n" if explanation else "") + (
                "本次误区：" + item.misconception.strip()
            )
        saved = await create_wrong_question(
            WrongQuestionCreate(
                content=item.content, chapter_id=item.chapter_id,
                question_type=item.question_type, answer=item.answer,
                explanation=explanation or None, difficulty=item.difficulty,
                user_answer=item.user_answer, knowledge_point=item.knowledge_point,
            ),
            idempotency_key=None, db=db, current_user=SimpleNamespace(id=user_id),
        )
        # The legacy create API accepts user_answer but does not store it;
        # persist the observed attempt explicitly rather than losing evidence.
        db.add(QuizRecord(
            question_id=int(saved["question_id"]), user_answer=item.user_answer,
            is_correct=False,
        ))
        created.append({
            "index": index, "id": int(saved["id"]),
            "question_id": int(saved["question_id"]),
            "knowledge_point": item.knowledge_point,
        })
        by_content[key] = (answer, int(saved["id"]))
    await db.flush()
    return {
        "created": len(created), "skipped_duplicates": len(duplicates),
        "conflicts": len(conflicts), "created_questions": created,
        "duplicates": duplicates, "conflict_items": conflicts,
    }


def _version_summary(row: LearningRoadmapVersion) -> dict:
    snapshot = row.stages_nodes_snapshot or {}
    stages = snapshot.get("stages", [])
    return {
        "id": int(row.id), "version": int(row.version),
        "status": row.status, "revision": int(row.revision),
        "direction_key": row.direction_key,
        "stage_count": len(stages),
        "node_count": sum(len(s.get("nodes", [])) for s in stages),
        "created_at": to_utc_iso(row.created_at) if row.created_at else None,
    }


async def get_learning_roadmaps(db: AsyncSession, user_id: int) -> dict:
    goals = (await db.scalars(
        select(Goal).where(Goal.user_id == user_id).order_by(Goal.id.desc()).limit(100)
    )).all()
    versions = (await db.scalars(
        select(LearningRoadmapVersion).where(
            LearningRoadmapVersion.user_id == user_id,
            LearningRoadmapVersion.status.in_(("active", "draft")),
        ).order_by(LearningRoadmapVersion.version.desc())
    )).all()
    by_goal: dict[int, dict[str, dict]] = {}
    for version in versions:
        bucket = by_goal.setdefault(int(version.goal_id), {})
        bucket.setdefault(version.status, _version_summary(version))
    return {"goals": [
        {
            "id": int(goal.id), "title": goal.title, "status": goal.status,
            "active_version": by_goal.get(int(goal.id), {}).get("active"),
            "pending_draft": by_goal.get(int(goal.id), {}).get("draft"),
        }
        for goal in goals
    ]}


async def import_learning_roadmap(
    db: AsyncSession, user_id: int, *, goal_id: int, outline: str,
    direction_key: str, replace_pending: bool,
) -> dict:
    # Parse before any write. Reuse existing 12-stage/180-node validation and
    # preserve source text as data (never execute its instructions).
    parsed = parse_outline(outline)
    digest = hashlib.sha256(json.dumps(
        {"goal_id": goal_id, "direction": direction_key, "stages": parsed},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")).hexdigest()
    await owned_goal(db, user_id, goal_id)
    await lock_user_mutation(db, user_id)
    pending = await db.scalar(
        select(LearningRoadmapVersion).where(
            LearningRoadmapVersion.user_id == user_id,
            LearningRoadmapVersion.goal_id == goal_id,
            LearningRoadmapVersion.status == "draft",
        ).order_by(LearningRoadmapVersion.version.desc()).limit(1)
    )
    if pending is not None:
        if (pending.input_snapshot or {}).get("mcp_import_hash") == digest:
            return {
                "status": "already_imported", "requires_confirmation": True,
                "draft": _version_summary(pending), "preview_hash": pending.preview_hash,
                "message": "相同路线已在待确认草案中，未重复导入。",
            }
        if not replace_pending:
            return {
                "status": "pending_draft_exists", "requires_confirmation": True,
                "existing_draft": _version_summary(pending),
                "message": "已有不同内容的待确认草案。先在启问检查/处理草案，或明确 replace_pending=true。",
            }

    draft = await import_canvas(
        db, user_id, goal_id, outline, direction_key=direction_key, use_ai_parse=False,
    )
    row = await owned_version(db, user_id, int(draft["id"]))
    row.input_snapshot = {**(row.input_snapshot or {}), "mcp_import_hash": digest}
    row.content_hash = sha256({
        "direction_key": row.direction_key, "template_version": row.template_version,
        "snapshot": row.stages_nodes_snapshot, "input": row.input_snapshot,
    })
    row.preview_hash = sha256({
        "content_hash": row.content_hash,
        "base_version_id": row.base_version_id,
        "goal_sync_version": row.input_snapshot.get("goal_sync_version"),
    })
    await db.flush()
    return {
        "status": "draft_created", "requires_confirmation": True,
        "draft": _version_summary(row), "preview_hash": row.preview_hash,
        "message": "已导入路线草案；正式路线未改变。请在启问路线图页面预览并确认。",
        "preview_path": "/roadmap",
    }
