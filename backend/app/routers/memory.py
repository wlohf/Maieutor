"""AI 记忆管理路由"""
from app.utils.utc import to_utc_iso, utc_now_db
import json
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.services.memory_declaration_service import (
    delete_memory_declarations,
    expire_memory_facts,
    invalidate_derived_memory_profiles,
    list_memory_conflicts,
    list_memory_declarations,
    record_manual_memory_declaration,
    sync_memory_declaration_review_status,
)
from app.services.memory_service import list_memories, list_summaries, get_relevant_memories
from app.models.memory import MemoryDeclaration, UserMemory
from app.auth import get_current_user
from app.models.user import User

router = APIRouter()


class CompactionScanRequest(BaseModel):
    apply_safe_auto: bool | None = None


class CompactionApplyRequest(BaseModel):
    proposal_ids: list[str] = Field(default_factory=list, max_length=30)
    proposal_id: str | None = Field(None, min_length=1, max_length=40)


@router.get("/compaction/proposals")
async def get_compaction_proposals(
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    from app.services.memory_compaction_service import list_compaction_proposals
    return await list_compaction_proposals(db, int(current_user.id))


@router.post("/compaction/scan")
async def scan_compaction(
    body: CompactionScanRequest | None = None,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    from app.services.memory_compaction_service import scan_memory_compaction
    result = await scan_memory_compaction(
        db,
        int(current_user.id),
        apply_safe_auto=body.apply_safe_auto if body else None,
        release_db_during_llm=True,
    )
    await db.commit()
    return result


@router.post("/compaction/apply")
async def apply_compaction(
    body: CompactionApplyRequest,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    from app.models.memory import MemoryCompactionProposal
    from app.services.memory_compaction_service import apply_compaction_proposal
    ids = list(dict.fromkeys(body.proposal_ids + ([body.proposal_id] if body.proposal_id else [])))
    if not ids:
        raise HTTPException(400, "参数无效")
    owner = int(current_user.id)
    from app.utils.mutation_lock import lock_user_mutation
    await lock_user_mutation(db, owner)
    rows = list((await db.scalars(select(MemoryCompactionProposal).where(
        MemoryCompactionProposal.user_id == owner, MemoryCompactionProposal.id.in_(ids),
    ))).all())
    if len(rows) != len(ids):
        raise HTTPException(404, "记忆不存在")
    count, groups = 0, []
    for proposal_id in ids:
        was_pending = next(r for r in rows if r.id == proposal_id).status == "pending"
        row = await apply_compaction_proposal(db, owner, proposal_id)
        count += int(was_pending)
        groups.append(row.merge_group_id)
    await db.commit()
    return {"ok": True, "applied_count": count, "merge_group_ids": groups}


@router.post("/compaction/{proposal_id}/dismiss")
async def dismiss_compaction_proposal(
    proposal_id: str,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    from app.services.memory_compaction_service import dismiss_compaction
    row = await dismiss_compaction(db, int(current_user.id), proposal_id)
    result = {"ok": True, "proposal_id": row.id, "status": row.status}
    await db.commit()
    return result


@router.post("/compaction/{merge_group_id}/undo")
async def undo_compaction_group(
    merge_group_id: str,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    from app.services.memory_compaction_service import undo_compaction
    ids = await undo_compaction(db, int(current_user.id), merge_group_id)
    await db.commit()
    return {"ok": True, "merge_group_id": merge_group_id, "restored_ids": ids}


@router.post("/compaction/{merge_group_id}/narrow")
async def narrow_compaction_group(
    merge_group_id: str,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    from app.services.memory_compaction_service import narrow_compaction_scope
    result = await narrow_compaction_scope(db, int(current_user.id), merge_group_id)
    await db.commit()
    return result


def _safe_json_loads(text: str | None, fallback):
    if not text:
        return fallback
    try:
        return json.loads(text)
    except Exception:
        return fallback


class MemoryUpdateRequest(BaseModel):
    memory_value: str
    category: str | None = None
    confidence: float | None = None
    status: str | None = None
    is_locked: int | None = None
    expires_at: datetime | None = None
    correction_reason: str | None = Field(default=None, max_length=255)


class MemoryCorrectionRequest(BaseModel):
    memory_value: str = Field(min_length=1, max_length=2000)
    reason: str = Field(min_length=1, max_length=255)
    category: str | None = Field(default=None, max_length=50)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    expires_at: datetime | None = None


class TemporalGraphQueryRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    fact_key: str | None = Field(default=None, max_length=200)
    as_of: datetime | None = None
    limit: int = Field(default=10, ge=1, le=25)


def _memory_response(memory: UserMemory) -> dict:
    return {
        "id": memory.id,
        "memory_key": memory.memory_key,
        "memory_value": memory.memory_value,
        "category": memory.category,
        "confidence": memory.confidence,
        "status": memory.status,
        "review_status": memory.review_status,
        "is_locked": memory.is_locked,
        "expires_at": to_utc_iso(memory.expires_at) if memory.expires_at else None,
    }


@router.get("/temporal-graph/status")
async def get_temporal_graph_status(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    rows = await list_memory_declarations(db, user_id=int(current_user.id), limit=200)
    return {
        "ok": True,
        "backend": "postgresql_temporal_sql",
        "declarations_total": len(rows),
        "confirmed_count": sum(1 for r in rows if r.review_status == "confirmed"),
        "superseded_count": sum(1 for r in rows if r.review_status == "superseded"),
        "expired_count": sum(1 for r in rows if r.review_status == "expired"),
    }


@router.post("/temporal-graph/query")
async def query_temporal_graph(
    body: TemporalGraphQueryRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    rows = await list_memory_declarations(db, user_id=int(current_user.id), limit=200)
    q = body.query.strip().lower()
    matched = []
    for row in rows:
        if body.fact_key and str(row.fact_key or "") != body.fact_key:
            continue
        if body.as_of is not None:
            point = body.as_of.replace(tzinfo=None)
            if row.valid_from and row.valid_from.replace(tzinfo=None) > point:
                continue
            if row.valid_to and row.valid_to.replace(tzinfo=None) <= point:
                continue
        haystack = f"{row.fact_key or ''} {row.value or ''} {row.predicate or ''}".lower()
        if q in haystack or not q:
            matched.append(
                {
                    "declaration_id": int(row.id),
                    "fact_key": row.fact_key,
                    "memory_value": row.value,
                    "category": row.predicate,
                    "review_status": row.review_status,
                    "valid_from": to_utc_iso(row.valid_from) if row.valid_from else None,
                    "valid_to": to_utc_iso(row.valid_to) if row.valid_to else None,
                    "observed_at": to_utc_iso(row.observed_at) if row.observed_at else None,
                    "supersedes_id": row.supersedes_id,
                }
            )
    return {
        "backend": "postgresql_temporal_sql",
        "query": body.query,
        "results": matched[: body.limit],
    }


@router.get("/evolution-timeline")
async def get_evolution_timeline(
    query: str = Query(default="", max_length=200),
    limit: int = Query(default=10, ge=1, le=20),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services.cognitive_evolution_service import build_cognitive_evolution_timeline

    return await build_cognitive_evolution_timeline(
        db,
        user_id=int(current_user.id),
        query=query,
        limit=limit,
    )


@router.get("/memories")
async def get_memories(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    rows = await list_memories(db, user_id=current_user.id)
    if not rows:
        return rows
    result = await db.execute(
        select(UserMemory).where(
            UserMemory.user_id == current_user.id,
            UserMemory.id.in_([row["id"] for row in rows]),
        )
    )
    by_id = {row.id: row for row in result.scalars().all()}
    declarations_result = await db.execute(
        select(MemoryDeclaration)
        .where(
            MemoryDeclaration.user_id == current_user.id,
            MemoryDeclaration.memory_id.in_(list(by_id)),
        )
        .order_by(MemoryDeclaration.id.desc())
    )
    latest_by_memory: dict[int, MemoryDeclaration] = {}
    for declaration in declarations_result.scalars().all():
        latest_by_memory.setdefault(int(declaration.memory_id), declaration)
    for item in rows:
        memory = by_id.get(item["id"])
        if not memory:
            continue
        declaration = latest_by_memory.get(int(memory.id))
        item.update(
            {
                "source_type": getattr(memory, "source_type", None),
                "source_id": getattr(memory, "source_id", None),
                "evidence": _safe_json_loads(getattr(memory, "evidence", None), []),
                "expires_at": to_utc_iso(memory.expires_at) if getattr(memory, "expires_at", None) else None,
                "review_status": getattr(memory, "review_status", "confirmed") or "confirmed",
                "confirmed_by": getattr(memory, "confirmed_by", None),
                "memory_kind": getattr(memory, "memory_kind", None),
                "importance": getattr(memory, "importance", None),
                "fact_key": declaration.fact_key if declaration else memory.memory_key,
                "conflicts_with_id": declaration.conflicts_with_id if declaration else None,
                "resolution_reason": declaration.resolution_reason if declaration else None,
                "valid_from": declaration.valid_from.isoformat() if declaration and declaration.valid_from else None,
                "valid_to": declaration.valid_to.isoformat() if declaration and declaration.valid_to else None,
            }
        )
    return rows


@router.get("/conflicts")
async def get_memory_conflicts(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    await expire_memory_facts(db, user_id=current_user.id)
    return await list_memory_conflicts(db, user_id=current_user.id)


@router.post("/expire")
async def expire_overdue_memories(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    expired_ids = await expire_memory_facts(db, user_id=current_user.id)
    return {"expired_count": len(expired_ids), "memory_ids": expired_ids}


@router.get("/memories/{memory_id}/declarations")
async def get_memory_declarations(
    memory_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return the user's auditable declaration history for one memory."""
    result = await db.execute(
        select(UserMemory.id).where(
            UserMemory.id == memory_id,
            UserMemory.user_id == current_user.id,
        )
    )
    if result.scalar_one_or_none() is None:
        raise HTTPException(status_code=404, detail="记忆不存在")
    return await list_memory_declarations(
        db,
        user_id=current_user.id,
        memory_id=memory_id,
    )


@router.get("/relevant")
async def get_relevant(
    topic: str = Query("", description="Topic hint for relevance scoring"),
    limit: int = Query(10, ge=1, le=50),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return topic-scored memories for frontend display."""
    return await get_relevant_memories(db, topic=topic, limit=limit, user_id=current_user.id)


@router.get("/summaries")
async def get_summaries(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    return await list_summaries(db, user_id=current_user.id)


class MemoryCreateRequest(BaseModel):
    memory_key: str = Field(min_length=1, max_length=100)
    memory_value: str = Field(min_length=1, max_length=2000)
    category: str = Field(default="style", max_length=50)
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    expires_at: datetime | None = None


@router.post("/memories")
async def create_memory(
    body: MemoryCreateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    now = utc_now_db()
    # Upsert by key
    result = await db.execute(
        select(UserMemory)
        .where(UserMemory.memory_key == body.memory_key, UserMemory.user_id == current_user.id)
        .order_by((UserMemory.review_status == "confirmed").desc(), UserMemory.is_locked.desc(), UserMemory.id.desc())
        .limit(1)
    )
    row = result.scalar_one_or_none()
    if row:
        row.memory_value = body.memory_value
        row.category = body.category
        row.confidence = max(0.0, min(1.0, body.confidence))
        row.status = "active"
        row.review_status = "confirmed"
        row.source_type = "manual"
        row.source_id = None
        row.evidence = None
        row.is_locked = 1
        row.expires_at = body.expires_at
        row.last_seen_at = now
    else:
        row = UserMemory(
            user_id=current_user.id,
            memory_key=body.memory_key,
            memory_value=body.memory_value,
            category=body.category,
            confidence=body.confidence,
            status="active",
            review_status="confirmed",
            source_type="manual",
            is_locked=1,
            expires_at=body.expires_at,
            created_at=now,
            updated_at=now,
            last_seen_at=now,
        )
        db.add(row)
    await db.flush()
    await record_manual_memory_declaration(db, memory=row, user_id=current_user.id, observed_at=now)
    await expire_memory_facts(db, user_id=current_user.id, observed_at=now)
    await _maybe_queue_dna_refresh(db, int(current_user.id), row.category, reason="memory_created")
    await db.refresh(row)
    return _memory_response(row)



@router.post('/memories/{memory_id}/undo-auto')
async def undo_auto_memory(memory_id: int, db: AsyncSession = Depends(get_db),
                           current_user: User = Depends(get_current_user)):
    """User rejection permanently takes precedence over future model digests."""
    row = await db.scalar(select(UserMemory).where(
        UserMemory.id == memory_id, UserMemory.user_id == current_user.id))
    if row is None:
        raise HTTPException(404, '记忆不存在')
    if row.confirmed_by != 'auto':
        raise HTTPException(409, '此记忆不是自动记住的内容')
    row.status = 'ignored'
    row.review_status = 'ignored'
    row.last_seen_at = utc_now_db()
    await db.flush()
    await sync_memory_declaration_review_status(
        db, user_id=current_user.id, memory_id=memory_id, review_status='ignored',
        resolution_reason='user_undo_auto_memory')
    from app.services.study_brief_prep_service import mark_study_brief_dirty
    await mark_study_brief_dirty(db, current_user.id, reason="memory_revoked",
                                invalidated_memory_ids={memory_id})
    await invalidate_derived_memory_profiles(db, user_id=current_user.id,
                                              memory_ids={memory_id})
    await db.commit()
    return {'id': memory_id, 'status': 'ignored'}


@router.put("/memories/{memory_id}")
async def update_memory(
    memory_id: int,
    body: MemoryUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(UserMemory).where(UserMemory.id == memory_id, UserMemory.user_id == current_user.id)
    )
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="记忆不存在")

    previous_status = row.status
    next_confidence = (
        max(0.0, min(1.0, body.confidence))
        if body.confidence is not None
        else row.confidence
    )
    next_category = body.category if body.category is not None else row.category
    expiration_requested = "expires_at" in body.model_fields_set
    next_expiration = body.expires_at if expiration_requested else row.expires_at
    is_semantic_correction = any(
        (
            body.memory_value != row.memory_value,
            next_category != row.category,
            next_confidence != row.confidence,
            expiration_requested and next_expiration != row.expires_at,
        )
    )
    row.memory_value = body.memory_value
    row.category = next_category
    row.confidence = next_confidence
    row.expires_at = next_expiration
    if body.status is not None and body.status in ("active", "ignored"):
        row.status = body.status
    if body.is_locked is not None:
        row.is_locked = 1 if int(body.is_locked) == 1 else 0
    if is_semantic_correction:
        # A direct user correction always wins over later background extraction.
        row.is_locked = 1
        row.review_status = "confirmed"
        row.source_type = "manual"
        row.source_id = None
        row.evidence = None
        row.status = "active"
    now = utc_now_db()
    row.last_seen_at = now

    await db.flush()
    if is_semantic_correction:
        await record_manual_memory_declaration(
            db,
            memory=row,
            user_id=current_user.id,
            observed_at=now,
            correction_reason=body.correction_reason,
        )
    elif row.status == "ignored" and previous_status != "ignored":
        row.review_status = "ignored"
        await sync_memory_declaration_review_status(
            db,
            user_id=current_user.id,
            memory_id=memory_id,
            review_status="ignored",
            reviewed_at=now,
            resolution_reason="user_ignored_memory",
        )
        await invalidate_derived_memory_profiles(
            db,
            user_id=current_user.id,
            memory_ids={int(memory_id)},
        )
    elif row.status == "active" and previous_status != "active":
        row.review_status = "confirmed"
        row.source_type = "manual"
        row.is_locked = 1
        await record_manual_memory_declaration(
            db,
            memory=row,
            user_id=current_user.id,
            observed_at=now,
            correction_reason="user_restored_memory",
        )
    if is_semantic_correction or row.status == "ignored":
        from app.services.study_brief_prep_service import mark_study_brief_dirty
        await mark_study_brief_dirty(db, current_user.id, reason="memory_revoked",
                                    invalidated_memory_ids={memory_id})
    await expire_memory_facts(db, user_id=current_user.id, observed_at=now)
    await _maybe_queue_dna_refresh(db, int(current_user.id), row.category, reason="memory_updated")
    await db.refresh(row)
    return _memory_response(row)


@router.post("/memories/{memory_id}/correct")
async def correct_memory(
    memory_id: int,
    body: MemoryCorrectionRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    payload: dict = {
        "memory_value": body.memory_value,
        "category": body.category,
        "confidence": body.confidence,
        "status": "active",
        "is_locked": 1,
        "correction_reason": body.reason,
    }
    if "expires_at" in body.model_fields_set:
        payload["expires_at"] = body.expires_at
    return await update_memory(
        memory_id,
        MemoryUpdateRequest(**payload),
        db=db,
        current_user=current_user,
    )


class BatchDeleteMemoriesRequest(BaseModel):
    ids: list[int] = Field(min_length=1, max_length=200)


@router.post("/memories/batch-delete")
async def batch_delete_memories(
    body: BatchDeleteMemoriesRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    unique_ids = list(dict.fromkeys(int(i) for i in body.ids if int(i) > 0))
    if not unique_ids:
        return {"ok": True, "deleted_ids": [], "deleted_count": 0}
    rows = list((await db.scalars(select(UserMemory).where(
        UserMemory.user_id == current_user.id,
        UserMemory.id.in_(unique_ids),
    ))).all())
    deleted_ids = [int(row.id) for row in rows]
    for row in rows:
        await delete_memory_declarations(db, user_id=current_user.id, memory_id=int(row.id))
        await db.delete(row)
    if deleted_ids:
        await invalidate_derived_memory_profiles(
            db, user_id=current_user.id, memory_ids=set(deleted_ids),
        )
    await db.flush()
    return {"ok": True, "deleted_ids": deleted_ids, "deleted_count": len(deleted_ids)}


@router.delete("/memories/{memory_id}")
async def delete_memory(
    memory_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    result = await db.execute(
        select(UserMemory).where(UserMemory.id == memory_id, UserMemory.user_id == current_user.id)
    )
    row = result.scalar_one_or_none()
    if not row:
        raise HTTPException(status_code=404, detail="记忆不存在")
    deleted_category = row.category
    await delete_memory_declarations(db, user_id=current_user.id, memory_id=memory_id)
    await db.delete(row)
    await _maybe_queue_dna_refresh(db, int(current_user.id), deleted_category, reason="memory_deleted")
    return {"ok": True}


@router.post('/memories/{memory_id}/restore-auto')
async def restore_sleep_memory(memory_id: int, db: AsyncSession = Depends(get_db),
                               current_user: User = Depends(get_current_user)):
    """Restore an explicitly undone sleep memory; never restore unrelated rows."""
    row = await db.scalar(select(UserMemory).where(
        UserMemory.id == memory_id, UserMemory.user_id == current_user.id))
    if not row:
        raise HTTPException(404, '记忆不存在')
    if row.source_type != 'sleep_consolidation' or row.confirmed_by != 'auto' or row.review_status != 'ignored':
        raise HTTPException(409, '只能恢复撤销的睡眠整理记忆')
    from datetime import timedelta
    from app.utils.utc import utc_now_db
    now = utc_now_db()
    if not row.last_seen_at or now - row.last_seen_at > timedelta(minutes=5):
        raise HTTPException(409, '恢复窗口已过期')
    row.status, row.review_status = 'active', 'confirmed'
    row.last_seen_at = now
    await db.flush()
    await sync_memory_declaration_review_status(
        db, user_id=current_user.id, memory_id=memory_id,
        review_status='confirmed', resolution_reason='user_restore_sleep_memory')
    await db.commit()
    return {'id': memory_id, 'status': 'active'}


class LearnerDnaUpdateRequest(BaseModel):
    absorption_style: str | None = Field(default=None, max_length=320)
    voice_and_boundaries: dict | None = None
    recurring_blind_spots: list[dict] | None = None
    mental_model_shifts: list[dict] | None = None
    study_rhythm: str | None = Field(default=None, max_length=200)
    calibration_shots: list[dict] | None = None
    honest_limits: list[str] | None = None


async def _maybe_queue_dna_refresh(
    db: AsyncSession,
    user_id: int,
    category: str | None,
    *,
    reason: str,
) -> None:
    if str(category or "").lower() not in ("style", "preference", "habit", "weakness", "pattern"):
        return
    try:
        from app.services.learner_dna_distillation_service import maybe_queue_learner_dna_distillation

        await maybe_queue_learner_dna_distillation(db, int(user_id), reason=reason)
    except Exception:
        pass


@router.get("/learner-dna")
async def get_my_learner_dna(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Return the learner's silently distilled cognitive & communication DNA (if ready) plus live job status."""
    from app.models.agent import AgentJob
    from app.services.learner_dna_distillation_service import (
        LEARNER_DNA_AGENT,
        assess_learner_dna_eligibility,
        get_learner_dna,
    )

    uid = int(current_user.id)
    item = await get_learner_dna(db, uid)
    elig = await assess_learner_dna_eligibility(db, uid)
    active_job = await db.scalar(
        select(AgentJob)
        .where(
            AgentJob.user_id == uid,
            AgentJob.agent == LEARNER_DNA_AGENT,
            AgentJob.task == "distill",
            AgentJob.status.in_(("pending", "running")),
        )
        .order_by(AgentJob.created_at.desc())
        .limit(1)
    )
    job_status = str(active_job.status) if active_job is not None else ("ready" if item is not None else "idle")
    return {
        "ready": item is not None,
        "eligible": elig["eligible"],
        "turn_count": elig["turn_count"],
        "min_turns": elig["min_turns"],
        "job_status": job_status,
        "item": item,
    }


@router.post("/learner-dna/refresh")
async def refresh_my_learner_dna(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Trigger an immediate background Learner DNA distillation / refresh."""
    from app.utils.demo_guard import ensure_not_locked_demo_account
    ensure_not_locked_demo_account(current_user, "刷新学习 DNA")
    from app.services.coach_idle_digest_worker import trigger_idle_digest_wakeup
    from app.services.learner_dna_distillation_service import (
        assess_learner_dna_eligibility,
        get_learner_dna,
        queue_learner_dna_distillation,
    )

    uid = int(current_user.id)
    elig = await assess_learner_dna_eligibility(db, uid)
    if not elig["eligible"] and not elig["has_existing_dna"]:
        raise HTTPException(
            status_code=400,
            detail=f"有效学习对话尚未达到 {elig['min_turns']} 轮（当前 {elig['turn_count']}/{elig['min_turns']}），暂不触发 AI 提纯",
        )
    queued = await queue_learner_dna_distillation(db, uid, reason="manual_refresh", force=True)
    await db.commit()
    if queued:
        trigger_idle_digest_wakeup("learner_dna_manual_refresh")
    item = await get_learner_dna(db, uid)
    return {
        "ready": item is not None,
        "eligible": elig["eligible"],
        "turn_count": elig["turn_count"],
        "min_turns": elig["min_turns"],
        "queued": bool(queued),
        "job_status": "pending" if queued else ("ready" if item is not None else "pending"),
        "item": item,
    }


@router.put("/learner-dna")
async def put_my_learner_dna(
    body: LearnerDnaUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Allow the learner to edit their distilled DNA with lossless snapshot preservation."""
    from app.utils.demo_guard import ensure_not_locked_demo_account
    ensure_not_locked_demo_account(current_user, "修改学习 DNA")
    from app.services.learner_dna_distillation_service import update_learner_dna
    patch = {k: v for k, v in body.model_dump(exclude_none=True).items()}
    item = await update_learner_dna(db, int(current_user.id), patch)
    await db.commit()
    return {"ready": True, "item": item}


@router.post("/learner-dna/revert")
async def revert_my_learner_dna(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Restore previous Learner DNA snapshot."""
    from app.utils.demo_guard import ensure_not_locked_demo_account
    ensure_not_locked_demo_account(current_user, "回滚学习 DNA")
    from app.services.learner_dna_distillation_service import revert_learner_dna
    item = await revert_learner_dna(db, int(current_user.id))
    if item is None:
        raise HTTPException(status_code=404, detail="没有可回滚的历史版本")
    await db.commit()
    return {"ready": True, "item": item}


@router.get("/learner-dna/export-skill")
async def export_my_learner_dna_skill(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    """Export the learner's distilled DNA as a portable Agent Skills SKILL.md document."""
    from fastapi.responses import PlainTextResponse
    from app.services.learner_dna_distillation_service import (
        export_learner_dna_skill_md,
        get_learner_dna,
    )
    item = await get_learner_dna(db, int(current_user.id))
    if item is None:
        try:
            from app.services.learner_dna_distillation_service import maybe_queue_learner_dna_distillation
            await maybe_queue_learner_dna_distillation(db, int(current_user.id), reason="export_click")
            await db.commit()
        except Exception:
            await db.rollback()
        raise HTTPException(
            status_code=404,
            detail="尚未生成学习 DNA（需至少 8 轮有效学习对话）；已加入后台检查队列，满足条件后将自动静默生成",
        )
    md = export_learner_dna_skill_md(item["dna"], label=f"{current_user.username}-learning-dna")
    return PlainTextResponse(
        content=md,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="learning-dna-SKILL.md"'},
    )

