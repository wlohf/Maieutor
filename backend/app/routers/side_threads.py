"""Owner-scoped API for temporary side-thread term clarifications and Anki conversion."""
from __future__ import annotations

import json
from types import SimpleNamespace

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import get_current_user
from app.database import get_db
from app.models.chat import ChatConversation, ChatMessage
from app.models.material import Chapter, Material
from app.models.side_thread import ChatSideThread
from app.models.user import User
from app.services.side_thread_service import (
    MAX_SIDE_MESSAGES,
    SIDE_KIND_PARKED_TANGENT,
    attach_return_checkpoint,
    classify_side_question,
    close_and_return_to_main,
    convert_side_thread_to_anki,
    distill_side_thread,
    generate_side_reply,
    list_relevant_parked_tangents,
    park_side_question,
    serialize_side_thread,
    stream_side_reply,
)
from app.utils.ai_errors import classify_ai_failure
from app.utils.ownership import get_owned_row
from app.utils.utc import to_utc_iso, utc_now_db

router = APIRouter()


class SideThreadCreate(BaseModel):
    term: str = Field(min_length=1, max_length=200)
    source_excerpt: str | None = Field(default=None, max_length=2000)
    conversation_id: int | None = Field(default=None, ge=1)
    material_id: int | None = Field(default=None, ge=1)
    main_question_id: int | None = Field(default=None, ge=1)
    chapter_id: int | None = Field(default=None, ge=1)
    return_checkpoint: str | None = Field(default=None, max_length=1200)
    inject_main_context: bool = True


class SideThreadAskBody(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    prefer_fast: bool = False
    deepen: bool = False


class SideThreadReturnBody(BaseModel):
    park: bool = False
    question: str | None = Field(default=None, max_length=2000)


class SideThreadSettleBody(BaseModel):
    status: str = Field(default="resolved", pattern="^(resolved|needs_review)$")
    inject_main_context: bool | None = None


class SideThreadPatchBody(BaseModel):
    inject_main_context: bool | None = None
    status: str | None = Field(default=None, pattern="^(open|resolved|needs_review|dismissed)$")
    anki_dismissed: bool | None = None


class SideThreadAnkiBody(BaseModel):
    front: str | None = Field(default=None, max_length=4000)
    back: str | None = Field(default=None, max_length=8000)
    tags: str | None = Field(default=None, max_length=250)


@router.get("/relevant")
async def relevant_parked(
    conversation_id: int = Query(ge=1),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    await get_owned_row(db, ChatConversation, conversation_id, uid, not_found_detail="对话不存在")
    topic = await db.scalar(select(ChatMessage.content).where(
        ChatMessage.conversation_id == conversation_id, ChatMessage.role == "user",
    ).order_by(ChatMessage.id.desc()).limit(1))
    items = await list_relevant_parked_tangents(
        db, uid, conversation_id=conversation_id, current_topic=topic[:1200], limit=1,
    ) if topic else []
    return {"items": items}


@router.get("")
async def list_side_threads(
    conversation_id: int | None = Query(default=None, ge=1),
    pending_anki: bool = Query(default=False),
    status: str | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    query = select(ChatSideThread).where(ChatSideThread.user_id == uid)
    if conversation_id is not None:
        query = query.where(ChatSideThread.conversation_id == conversation_id)
    if status:
        query = query.where(ChatSideThread.status == status)
    if pending_anki:
        query = query.where(
            ChatSideThread.status.in_(("resolved", "needs_review")),
            ChatSideThread.anki_card_id.is_(None),
            ChatSideThread.anki_dismissed.is_(False),
            ChatSideThread.resolution_summary.is_not(None),
        )
    rows = (await db.scalars(query.order_by(ChatSideThread.updated_at.desc()).limit(limit))).all()
    return {"items": [serialize_side_thread(row) for row in rows]}


@router.post("", status_code=201)
async def create_side_thread(
    body: SideThreadCreate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    term = body.term.strip()
    if not term:
        raise HTTPException(status_code=422, detail="概念或术语不能为空")

    anchor = None
    checkpoint = (body.return_checkpoint or body.source_excerpt or "").strip()[:1200]
    if body.conversation_id is not None:
        await get_owned_row(db, ChatConversation, body.conversation_id, uid, not_found_detail="对话不存在")
        messages = select(ChatMessage.id, ChatMessage.content).where(
            ChatMessage.conversation_id == body.conversation_id, ChatMessage.role == "user")
        if body.main_question_id is not None:
            messages = messages.where(ChatMessage.id == body.main_question_id)
        message = (await db.execute(messages.order_by(ChatMessage.id.desc()).limit(1))).first()
        if message:
            anchor, checkpoint = message.id, checkpoint or message.content[:1200]
        elif body.main_question_id:
            raise HTTPException(status_code=404, detail="原问题不存在")
    elif body.main_question_id is not None:
        raise HTTPException(status_code=422, detail="请指定原对话")
    if body.material_id is not None:
        await get_owned_row(db, Material, body.material_id, uid, not_found_detail="资料不存在")
    if body.chapter_id is not None:
        if not body.material_id or not await db.scalar(select(Chapter.id).where(
                Chapter.id == body.chapter_id, Chapter.material_id == body.material_id)):
            raise HTTPException(status_code=404, detail="章节不存在")
        anchor = anchor or f"chapter:{body.chapter_id}"

    now = utc_now_db()
    row = ChatSideThread(
        user_id=uid,
        conversation_id=body.conversation_id,
        material_id=body.material_id,
        term=term,
        source_excerpt=(body.source_excerpt or "").strip()[:1500] or None,
        messages_json=[],
        status="open",
        inject_main_context=body.inject_main_context,
        created_at=now,
        updated_at=now,
    )
    kind = classify_side_question(term, main_context=checkpoint)
    attach_return_checkpoint(row, main_question_id=anchor, return_checkpoint=checkpoint, side_kind=kind, now=now)
    if kind == SIDE_KIND_PARKED_TANGENT:
        await park_side_question(db, uid, question=term, thread=row, force_park=True, now=now)
    else:
        db.add(row)
    await db.commit()
    await db.refresh(row)
    return serialize_side_thread(row)


@router.post("/{thread_id}/return")
async def return_side_thread(
    thread_id: int,
    body: SideThreadReturnBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    row = await get_owned_row(db, ChatSideThread, thread_id, uid, not_found_detail="临时追问记录不存在")
    if body.park and (row.status != "parked" or (body.question or "").strip()):
        last = next((m["content"] for m in reversed(serialize_side_thread(row)["messages"]) if m["role"] == "user"), row.term)
        await park_side_question(db, uid, question=(body.question or "").strip() or last, thread=row, force_park=True)
    result = await close_and_return_to_main(db, uid, row, requested_status=row.status)
    await db.commit()
    return result


async def _prepare_question(db, uid, row, body):
    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="提问内容不能为空")
    kind = classify_side_question(question, main_context=row.source_excerpt or row.term)
    if kind == SIDE_KIND_PARKED_TANGENT and not body.deepen:
        parked = await park_side_question(db, uid, question=question, thread=row, force_park=True)
        await db.commit()
        return parked["thread"]
    if len(serialize_side_thread(row)["messages"]) >= MAX_SIDE_MESSAGES:
        raise HTTPException(status_code=400, detail="当前临时小窗轮数已达上限，请沉淀总结或新开一个小窗")
    return None


def _append_exchange(row, question, reply_text, model_label):
    now = utc_now_db()
    stamp = to_utc_iso(now)
    kind = classify_side_question(question, main_context=row.source_excerpt or row.term)
    attach_return_checkpoint(row, side_kind=kind, now=now)
    row.messages_json = [*row.messages_json,
        {"role": "user", "content": question, "created_at": stamp},
        {"role": "assistant", "content": reply_text, "created_at": stamp, "model": model_label}]
    row.status = "open"
    row.updated_at = now


@router.post("/{thread_id}/messages")
async def ask_side_thread(
    thread_id: int,
    body: SideThreadAskBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    row = await get_owned_row(db, ChatSideThread, thread_id, uid, not_found_detail="临时追问记录不存在")
    question = body.question.strip()
    parked = await _prepare_question(db, uid, row, body)
    if parked:
        return parked

    try:
        reply_text, model_label = await generate_side_reply(
            db, uid, row, question, prefer_fast=body.prefer_fast,
        )
    except Exception as exc:
        failure = classify_ai_failure(exc)
        status_code = 400 if failure.configuration else 502
        raise HTTPException(
            status_code=status_code,
            detail={
                "code": failure.code,
                "message": failure.message,
                "action": failure.action,
                "upstream_status": failure.upstream_status,
            },
        ) from exc

    _append_exchange(row, question, reply_text, model_label)
    await db.commit()
    await db.refresh(row)
    return serialize_side_thread(row)


@router.post("/{thread_id}/messages/stream")
async def ask_side_thread_stream(
    thread_id: int,
    body: SideThreadAskBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    row = await get_owned_row(db, ChatSideThread, thread_id, uid, not_found_detail="临时追问记录不存在")
    question = body.question.strip()
    parked = await _prepare_question(db, uid, row, body)
    if parked:
        payload = json.dumps({"type": "thread", "thread": parked}, ensure_ascii=False)
        return StreamingResponse(iter([f"data: {payload}\n\ndata: [DONE]\n\n"]), media_type="text/event-stream")

    thread_snapshot = SimpleNamespace(
        id=int(row.id),
        term=row.term,
        source_excerpt=row.source_excerpt,
        status=row.status,
        messages_json=row.messages_json,
    )

    async def event_stream():
        chunks: list[str] = []
        model_label = "primary"
        try:
            async for event in stream_side_reply(
                db, uid, thread_snapshot, question, prefer_fast=body.prefer_fast,
            ):
                if event.get("type") == "started":
                    model_label = str(event.get("model") or model_label)
                    # Release read transaction after provider resolution before waiting on LLM stream.
                    await db.rollback()
                    yield f"data: {json.dumps({'type': 'started', 'model': model_label}, ensure_ascii=False)}\n\n"
                elif event.get("type") == "delta":
                    piece = str(event.get("content") or "")
                    if piece:
                        chunks.append(piece)
                        yield f"data: {json.dumps({'content': piece}, ensure_ascii=False)}\n\n"

            reply_text = "".join(chunks).strip()
            if not reply_text:
                raise ValueError("模型返回空响应，请稍后重试")

            fresh_row = await get_owned_row(db, ChatSideThread, thread_id, uid, not_found_detail="临时追问记录不存在")
            _append_exchange(fresh_row, question, reply_text, model_label)
            await db.commit()
            await db.refresh(fresh_row)

            yield f"data: {json.dumps({'type': 'thread', 'thread': serialize_side_thread(fresh_row)}, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"
        except Exception as exc:
            await db.rollback()
            failure = classify_ai_failure(exc)
            payload = {
                "error": failure.message,
                "code": failure.code,
                "action": failure.action,
                "upstream_status": failure.upstream_status,
            }
            yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/{thread_id}/settle")
async def settle_side_thread(
    thread_id: int,
    body: SideThreadSettleBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    row = await get_owned_row(db, ChatSideThread, thread_id, uid, not_found_detail="临时追问记录不存在")
    if body.inject_main_context is not None:
        row.inject_main_context = body.inject_main_context
    await distill_side_thread(db, uid, row, requested_status=body.status)
    await db.commit()
    await db.refresh(row)
    return serialize_side_thread(row)


@router.patch("/{thread_id}")
async def patch_side_thread(
    thread_id: int,
    body: SideThreadPatchBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    row = await get_owned_row(db, ChatSideThread, thread_id, uid, not_found_detail="临时追问记录不存在")
    if body.inject_main_context is not None:
        row.inject_main_context = body.inject_main_context
    if body.status is not None:
        row.status = body.status
    if body.anki_dismissed is not None:
        row.anki_dismissed = body.anki_dismissed
    row.updated_at = utc_now_db()
    await db.commit()
    await db.refresh(row)
    return serialize_side_thread(row)


@router.post("/{thread_id}/to-anki")
async def side_thread_to_anki(
    thread_id: int,
    body: SideThreadAnkiBody,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    row = await get_owned_row(db, ChatSideThread, thread_id, uid, not_found_detail="临时追问记录不存在")
    try:
        card, created = await convert_side_thread_to_anki(
            db, uid, row, front=body.front, back=body.back, tags=body.tags,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    await db.commit()
    await db.refresh(row)
    return {
        "created": created,
        "card": {
            "id": card.id,
            "front": card.front,
            "back": card.back,
            "tags": card.tags,
            "note": card.note,
        },
        "thread": serialize_side_thread(row),
    }


@router.delete("/{thread_id}", status_code=204)
async def delete_side_thread(
    thread_id: int,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    uid = int(current_user.id)
    row = await get_owned_row(db, ChatSideThread, thread_id, uid, not_found_detail="临时追问记录不存在")
    await db.delete(row)
    await db.commit()
