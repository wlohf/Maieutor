"""Short independent transactions for resumable reading of streamed replies."""
import hashlib
import json
import logging

from fastapi import HTTPException
from sqlalchemy import select

from app.services.chat_titles import build_provisional_title, is_placeholder_title
from app.models.chat import ChatConversation, ChatMessage, ChatTurn
from app.models.session import StudySession, Conversation
from app.utils.mutation_lock import lock_user_mutation
from app.utils.utc import utc_now_db


def chat_request_hash(body) -> str:
    """Identity of one turn request; stable across retries of the same turn."""
    return hashlib.sha256(json.dumps(body.model_dump(mode="json"), sort_keys=True,
                                     ensure_ascii=False).encode()).hexdigest()


def _merge_consulted_diagnostics(raw_json: str | None, consulted: dict | None) -> str | None:
    if not isinstance(consulted, dict):
        return None
    normalized = {
        "materials": list(consulted.get("materials") or []),
        "notes": list(consulted.get("notes") or []),
        "memories": list(consulted.get("memories") or []),
        "web": list(consulted.get("web") or []),
    }
    if not any(normalized.values()):
        return None
    try:
        base = json.loads(raw_json or "{}")
        if not isinstance(base, dict):
            base = {}
    except (ValueError, TypeError):
        base = {}
    base["consulted"] = normalized
    return json.dumps(base, ensure_ascii=False)


async def save_chat_progress(*, body, user_id: int, content=None, status="streaming", sessionmaker=None,
                             request_hash: str | None = None, context_diagnostics=None, timeline=None,
                             consulted=None):
    if not (body.conversation_id or body.study_session_id):
        return None
    if sessionmaker is None:
        from app.database import async_session_maker
        sessionmaker = async_session_maker
    turn_id = str(body.turn_id)
    # The body may carry base64 images; streaming callers hash it once per turn.
    digest = request_hash or chat_request_hash(body)
    async with sessionmaker() as db:
        await lock_user_mutation(db, user_id)
        turn = await db.get(ChatTurn, turn_id)
        parents = []
        if body.conversation_id:
            conv = await db.scalar(select(ChatConversation).where(
                ChatConversation.id == body.conversation_id, ChatConversation.user_id == user_id))
            if conv is None:
                raise HTTPException(404, "对话不存在")
            parents.append((ChatMessage, "conversation_id", conv.id))
        valid_session_id = None
        if body.study_session_id:
            from app.services.study_session_service import is_session_live
            sess = await db.scalar(select(StudySession).where(
                StudySession.id == body.study_session_id, StudySession.user_id == user_id))
            # Stream chunks from a turn that legitimately started before the
            # session ended may finish normally. New turns do not attach.
            if sess and (is_session_live(sess) or (
                    turn is not None and turn.study_session_id == sess.id)):
                valid_session_id = int(sess.id)
                parents.append((Conversation, "session_id", sess.id))
                if turn is None and is_session_live(sess):
                    sess.last_active_at = utc_now_db()
        existed = turn is not None
        if turn and (turn.user_id != user_id or turn.request_hash != digest):
            raise HTTPException(409, "本次消息标识已用于其他请求")
        now = utc_now_db()
        if not turn:
            if body.conversation_id:
                from app.services.memory_recall_service import reinforce_previous_recall
                await reinforce_previous_recall(db, user_id, body.conversation_id,
                    turn_id, body.message, now=now)
            turn = ChatTurn(id=turn_id, user_id=user_id, conversation_id=body.conversation_id,
                            study_session_id=valid_session_id, request_hash=digest,
                            status="streaming", updated_at=now)
            db.add(turn)
            for model, parent, parent_id in parents:
                extra = ({"image_data": json.dumps(body.image_data, ensure_ascii=False) if body.image_data else None}
                         if model is ChatMessage else {"message_type": "chat"})
                db.add(model(**{parent: parent_id}, turn_id=turn_id, role="user", content=body.message,
                             status="completed", **extra))
                db.add(model(**{parent: parent_id}, turn_id=turn_id, role="assistant", content="",
                             status="streaming"))
            await db.flush()
        if context_diagnostics is not None and turn.status == "streaming" and not existed:
            turn.context_diagnostics = json.dumps(context_diagnostics, ensure_ascii=False)
        if consulted is not None and turn.status == "streaming":
            merged_diag = _merge_consulted_diagnostics(turn.context_diagnostics, consulted)
            if merged_diag is not None:
                turn.context_diagnostics = merged_diag
        reply = ""
        for model, parent, parent_id in parents:
            message = await db.scalar(select(model).where(
                getattr(model, parent) == parent_id, model.turn_id == turn_id, model.role == "assistant"))
            # An explicit history edit may remove this turn while generation is active.
            if message is None:
                raise HTTPException(409, "对话历史已改变，生成已停止")
            if content is not None and turn.status == "streaming":
                message.content = content
                message.status = status
                review = getattr(body, "_classroom_review", None)
                if model is ChatMessage and status == "completed" and review:
                    from app.services.classroom_interleaving_service import attach_natural_interleave_question_set
                    try:
                        async with db.begin_nested():
                            await attach_natural_interleave_question_set(
                                db, user_id, parent_id, source_message_id=message.id, now=now, **review,
                            )
                    except Exception as exc:
                        logging.getLogger(__name__).warning("课堂复习已跳过 error_type=%s", type(exc).__name__)
            reply = message.content
        if timeline is not None and turn.status == "streaming":
            turn.timeline = json.dumps(timeline, ensure_ascii=False)
        if content is not None and turn.status == "streaming":
            turn.status, turn.updated_at = status, now
        # Intermediate checkpoints only touch the reply; the conversation row is
        # updated when the turn starts and when it reaches a terminal status.
        should_auto_title = False
        if body.conversation_id and (not existed or (content is not None and status != "streaming")):
            if is_placeholder_title(conv.title):
                should_auto_title = not existed
                conv.title = build_provisional_title(body.message)
            conv.updated_at = now
        await db.commit()
        return {
            "existed": existed,
            "content": reply,
            "status": turn.status,
            "should_auto_title": should_auto_title,
            "provisional_title": conv.title if body.conversation_id else None,
            "chapter_id": getattr(conv, "chapter_id", None) if body.conversation_id else None,
            "material_id": getattr(conv, "material_id", None) if body.conversation_id else None,
        }
