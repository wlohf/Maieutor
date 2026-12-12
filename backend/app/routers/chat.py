"""AI 对话路由"""
import asyncio
import base64
import binascii
import json
import logging
from uuid import UUID, uuid4
import anyio
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, desc, or_
from pydantic import BaseModel, Field, PrivateAttr
from typing import Any, List, Optional, Literal

from app.services.chat_skill_service import resolve_chat_skill_for_user, selected_skill_system_appendix
from app.services.chat_progress import chat_request_hash, save_chat_progress
from app.services.chat_stream_pump import TurnTimelineRecorder, pump_durable_chunks
from app.services.chat_tool_dispatch import (
    build_coach_tool_dispatcher,
    build_durable_tool_receipt,
    resolve_turn_tool_capabilities,
)
from app.services.chat_turn_persistence import (
    CORRECTION_MARKERS,
    SQLITE_LOCK_RETRY_DELAYS,
    detect_and_create_wrong_questions,
    enrich_streamed_chat_turn,
    is_sqlite_database_locked,
    persist_streamed_chat_turn,
    persist_streamed_chat_turn_once,
)
from app.database import get_db
from app.i18n import language_instruction, request_locale, user_locale
from app.ai.factory import AIProviderFactory
from app.services.retrieval_router import RetrievalRouter
from app.services.material_image_service import list_material_images, rewrite_material_image_links
from app.models.material import Material
from app.models.chat import (
    ChatConversation,
    ChatMessage as ChatMessageModel,
    ChatProject,
    ChatProjectMaterial,
)
from app.models.session import Conversation as StudyConversation, StudySession
from app.services.memory_service import (
    detect_progress_feedback,
    get_conversation_summary_text,
)
from app.services.context_builder import ContextBuilder, add_personal_context, estimate_tokens
from app.services.learning_session_context import build_learning_session_context
from app.services.teaching_policy_service import COACH_SYSTEM_PROMPT
from app.services.context_policy import request_for_user
from app.services.note_context_service import (
    search_note_context,
    to_note_context_indicators,
)
from app.services.search_settings_service import get_search_settings_dict
from app.services.web_search import search_web

from app.config import settings
from app.auth import get_current_user
from app.models.user import User
from app.utils.ai_errors import classify_ai_failure
from app.services.model_availability_service import (
    clear_unavailable_model_isolated,
    record_model_unavailable_isolated,
    should_mark_model_unavailable,
)
from app.utils.error_safety import safe_exception_summary
from app.utils.prompt_safety import wrap_untrusted_context
from app.utils.utc import utc_now_db

logger = logging.getLogger(__name__)

_SQLITE_LOCK_RETRY_DELAYS = SQLITE_LOCK_RETRY_DELAYS
# Commit before delivery, with a short latency window. Keep the checkpoint
# size for burst coalescing; SSE frame size is independent of DB write size.
_PROGRESS_FLUSH_INTERVAL_SECONDS = 0.035
_PROGRESS_FLUSH_MAX_CHARS = 128
_SSE_TEXT_MAX_CHARS = 32
WEB_SEARCH_MODE_AUTO = "auto"
WEB_SEARCH_MODE_PROVIDER_HOSTED = "provider_hosted"
WEB_SEARCH_MODE_APP_SEARCH = "app_search"
WEB_SEARCH_MODE_GROK_SUMMARY = "grok_summary"
WEB_SEARCH_MODE_TAVILY = "tavily"
WEB_SEARCH_MODE_LOCAL_FALLBACK = "local_fallback"
_WEB_SEARCH_MODES = {
    WEB_SEARCH_MODE_AUTO,
    WEB_SEARCH_MODE_PROVIDER_HOSTED,
    WEB_SEARCH_MODE_APP_SEARCH,
    WEB_SEARCH_MODE_GROK_SUMMARY,
    WEB_SEARCH_MODE_TAVILY,
    WEB_SEARCH_MODE_LOCAL_FALLBACK,
}
_CORRECTION_MARKERS = CORRECTION_MARKERS
_is_sqlite_database_locked = is_sqlite_database_locked


async def _detect_and_create_wrong_questions(
    user_msg: str,
    ai_reply: str,
    conversation_id: int,
    db: AsyncSession,
    user_id: int,
    *,
    turn_id: str,
) -> None:
    """After a completed reply, propose evidence-backed mistakes for confirmation."""
    await detect_and_create_wrong_questions(
        user_msg,
        ai_reply,
        conversation_id,
        db,
        user_id,
        turn_id=turn_id,
        create_provider_fn=AIProviderFactory.create_provider,
    )


router = APIRouter()
from app.ai.base import close_provider_safely


@router.get('/tool-support')
async def coach_tool_support(
    provider_name: Optional[str] = None, model: Optional[str] = None,
    db: AsyncSession = Depends(get_db), current_user: User = Depends(get_current_user),
):
    """Only provider metadata, not credentials, is returned."""
    provider = None
    try:
        from app.ai.tool_compat import tool_available
        provider = await AIProviderFactory.create_provider(
            db=db, user_id=current_user.id, provider_name=provider_name,
            model=model, scenario='chat_main')
        supported = bool(provider.codec and provider.supports_tool_calling() and
                         tool_available(provider.api_protocol,
                                        getattr(provider, 'base_url', ''), provider.model))
        return {'supports_tools': supported}
    except Exception:
        return {'supports_tools': False}
    finally:
        await close_provider_safely(provider)


class SteerTurnRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    conversation_id: Optional[int] = None


@router.post('/turns/{turn_id}/steer')
async def steer_chat_turn(
    turn_id: UUID,
    body: SteerTurnRequest,
    current_user: User = Depends(get_current_user),
):
    """Inject a mid-loop steering correction into an active owner-scoped turn."""
    clean = body.message.strip()
    if not clean:
        raise HTTPException(status_code=400, detail="纠偏消息不能为空")
    from app.services.turn_steering import try_steer_active_turn
    return try_steer_active_turn(
        str(turn_id),
        user_id=int(current_user.id),
        message=clean,
        conversation_id=body.conversation_id,
    )


class ActionDraftDecision(BaseModel):
    payload: Optional[dict] = None


@router.post('/action-drafts/{draft_id}/confirm')
async def confirm_chat_action_draft(
    draft_id: int, body: ActionDraftDecision,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services.coach_drafts import decide_action_draft
    return await decide_action_draft(
        db, int(current_user.id), draft_id, 'confirm', edited_payload=body.payload)


@router.post('/action-drafts/{draft_id}/dismiss')
async def dismiss_chat_action_draft(
    draft_id: int, db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
):
    from app.services.coach_drafts import decide_action_draft
    return await decide_action_draft(db, int(current_user.id), draft_id, 'dismiss')


BASE_SYSTEM_PROMPT = (
    "你是一个专业的学习助手，帮助用户理解和掌握各种学科知识。"
    "请清晰、简洁地回答问题。如果涉及公式或代码，请使用 Markdown 格式。"
)

MAX_TOTAL_CHARS = 30000
AUTO_MATERIAL_LIMIT = 8


def _looks_like_read_materials_intent(message: str) -> bool:
    """判断用户是否在请求"读取资料库内容"类意图。"""
    text = (message or "").lower()
    if not text:
        return False

    material_words = [
        "资料",
        "资料库",
        "文档",
        "文件",
        "笔记",
        "教材",
        "material",
        "notes", "document", "file", "textbook",
    ]
    action_words = [
        "读",
        "读取",
        "结合",
        "根据",
        "参考",
        "总结",
        "梳理",
        "讲解",
        "解释",
        "复习",
        "read", "summarize", "explain", "review", "based on", "according to",
    ]

    has_material = any(w in text for w in material_words)
    has_action = any(w in text for w in action_words)
    return has_material and has_action


async def _detect_materials_from_message(message: str, db: AsyncSession, *, user_id: int) -> List[dict]:
    """从用户消息中自动检测提到的资料名称。

    返回 [{"id": int, "title": str}, ...] 按标题长度降序排列。
    """
    query = select(Material.id, Material.title).where(Material.user_id == user_id)
    result = await db.execute(query)
    rows = result.all()

    msg_lower = message.lower()
    matched = []
    for row in rows:
        title = row.title or ""
        if len(title) < 2:
            continue
        if title.lower() in msg_lower:
            matched.append({"id": row.id, "title": title})

    # 按标题长度降序（优先更具体的匹配）
    matched.sort(key=lambda x: len(x["title"]), reverse=True)
    return matched


async def _load_materials(ids: List[int], db: AsyncSession, user_id: int) -> List[dict]:
    """根据 ID 列表加载当前用户的资料内容，返回 [{"title": str, "content": str}, ...]"""
    if not ids:
        return []
    result = await db.execute(
        select(Material).where(Material.id.in_(ids), Material.user_id == user_id)
    )
    materials = result.scalars().all()
    # 保持传入 ids 的顺序
    mat_map = {m.id: m for m in materials}
    out = []
    for mid in ids:
        m = mat_map.get(mid)
        if m and (m.content or m.content_status in ("image", "partial") or
                  (m.file_type or "").lower() in {"png", "jpg", "jpeg", "gif", "webp", "svg"}):
            out.append({"id": m.id, "title": m.title, "content": m.content or "",
                        "file_type": m.file_type, "content_status": m.content_status})
    return out


async def _build_system_prompt_with_rag(
    message: str,
    material_ids: List[int],
    db: AsyncSession,
    user_id: int,
    *,
    context_builder: ContextBuilder | None = None,
    material_pages: dict[int, list[int]] | None = None,
) -> str:
    """构建 RAG 感知的系统提示词。

    小资料（< SMALL_MATERIAL_THRESHOLD 字符）全文注入；
    大资料使用 RAG 语义检索 top-k chunk。
    如果 RAG 不可用，回退到全文截断注入。
    """
    from app.utils.file_extract import extract_page_numbers

    if not material_ids:
        return BASE_SYSTEM_PROMPT

    materials_data = await _load_materials(material_ids, db, user_id=user_id)
    if not materials_data:
        return BASE_SYSTEM_PROMPT

    def record_pages(mat_id: Any, text: str | None) -> None:
        if material_pages is None or mat_id is None:
            return
        pages = extract_page_numbers(text, limit=5)
        if not pages:
            return
        try:
            key = int(mat_id)
        except (TypeError, ValueError):
            return
        bucket = material_pages.setdefault(key, [])
        for p in pages:
            if p not in bucket and len(bucket) < 5:
                bucket.append(p)

    threshold = settings.SMALL_MATERIAL_THRESHOLD

    small_materials = [m for m in materials_data if m.get("content_status") != "partial" and len(m["content"]) <= threshold]
    large_materials = [m for m in materials_data if m.get("content_status") == "partial" or len(m["content"]) > threshold]

    builder = context_builder if context_builder is not None else ContextBuilder()

    def add_fallback():
        remaining = MAX_TOTAL_CHARS
        for mat in large_materials:
            if remaining <= 0:
                break
            excerpt = mat["content"][:min(remaining, 5000)]
            remaining -= len(excerpt)
            record_pages(mat["id"], excerpt)
            builder.add(f"material:{mat['id']}", "material", {"title": mat["title"],
                "text": rewrite_material_image_links(int(mat["id"]), excerpt),
                "truncated": mat.get("content_status") == "partial" or len(excerpt) < len(mat["content"]),
                "content_status": mat.get("content_status"),
                "retrieval_mode": "fallback_excerpt"}, priority=85, truncatable=True)

    # 小资料：全文注入，但明确标记为不可信资料上下文，防止资料内 prompt injection 越权。
    for i, mat in enumerate(small_materials):
        record_pages(mat["id"], mat["content"])
        text = rewrite_material_image_links(int(mat["id"]), mat["content"])
        if not text and (mat.get("content_status") == "image" or
                         (mat.get("file_type") or "").lower() in {"png", "jpg", "jpeg", "gif", "webp", "svg"}):
            text = (f"资料标题：{mat['title']}\n类型：图片资料\n"
                    f"原图链接：/api/materials/{mat['id']}/file\n"
                    f"提示：可调用 inspect_material_image(material_id={mat['id']}) 查看图片内容，"
                    "或直接用 Markdown 引用该链接讲解。")
        builder.add(f"material:{mat['id']}", "material", {"title": mat["title"], "text": text},
            priority=85, truncatable=True)

    # 大资料：RAG 检索
    if large_materials and settings.RAG_ENABLED:
        try:
            retrieval_router = RetrievalRouter(db)
            large_ids = [m["id"] for m in large_materials]
            material_hits = await retrieval_router.search(
                message,
                user_id=user_id,
                source_types=("material",),
                material_ids=large_ids,
                top_k=max(1, int(getattr(settings, "RAG_TOP_K", 5))),
                load_level=1,
            )
            chunks = [hit.to_material_chunk() for hit in material_hits]
            if chunks:
                for index, chunk in enumerate(chunks):
                    chunk = dict(chunk)
                    record_pages(chunk.get("material_id"), chunk.get("text"))
                    if chunk.get("material_id") is not None:
                        chunk["text"] = rewrite_material_image_links(
                            int(chunk["material_id"]), chunk.get("text") or "")
                    source = chunk.get("chunk_id") or f"material:{chunk.get('material_id')}#chunk:{chunk.get('chunk_index', index)}"
                    builder.add(source, "material", chunk, version=chunk.get("source_version"), priority=85)
            else:
                # RAG 未命中，回退到截断注入
                add_fallback()
        except Exception as e:
            # RAG 失败，回退
            logger.warning("RAG 检索失败，回退到截断注入: %s", safe_exception_summary(e))
            add_fallback()
    elif large_materials:
        # RAG 未启用，回退
        add_fallback()

    # A small bounded inventory also exposes PDF figures and companion images
    # outside the retrieved excerpt. Discovery verifies files and ownership.
    image_budget = 12
    visible_material_text = "\n".join(
        str(item.content.get("text", "")) for item in builder.items
        if item.kind == "material" and isinstance(item.content, dict))
    for mat in materials_data:
        if image_budget <= 0:
            break
        if not mat["content"]:
            continue
        try:
            images = (await list_material_images(
                db, user_id=user_id, material_id=int(mat["id"]), include_dimensions=False))[:6]
        except Exception as exc:
            logger.debug("Optional material image inventory unavailable: %s", safe_exception_summary(exc))
            continue
        images = [item for item in images if item["url"] not in visible_material_text][:image_budget]
        if images:
            inventory = "可用原图清单：\n" + "\n".join(
                f"- {item.get('alt') or item.get('filename') or '配图'} -> {item['url']} "
                f"(material_id={mat['id']}, asset_path={item['asset_path']})"
                for item in images)
            builder.add(f"material:{mat['id']}:images", "material",
                        {"title": mat["title"], "text": inventory}, priority=85, truncatable=True)
            image_budget -= len(images)

    page_hint = ""
    if material_pages and any(material_pages.values()):
        page_hint = "\n资料片段中若包含 [第 N 页] 页码标记，引用具体内容时可用 [P.N] 标注出处页码，方便用户核对原文。"

    from app.services.material_image_prompt import MATERIAL_IMAGE_REFERENCE_RULE

    return (BASE_SYSTEM_PROMPT + page_hint + "\n" + MATERIAL_IMAGE_REFERENCE_RULE
            + ("\n" + builder.build().render() if context_builder is None else ""))


async def _get_material_briefs(ids: List[int], db: AsyncSession, user_id: int) -> List[dict]:
    """返回当前用户资料简要信息，供前端展示自动命中的资料标签。"""
    if not ids or not hasattr(db, "execute"):
        return []

    result = await db.execute(
        select(Material.id, Material.title).where(Material.id.in_(ids), Material.user_id == user_id)
    )
    rows = result.all()
    title_map = {r.id: r.title for r in rows}

    out = []
    for mid in ids:
        title = title_map.get(mid)
        if title:
            out.append({"id": mid, "title": title})
    return out


async def _resolve_materials_and_build_prompt(
    message: str,
    manual_ids: List[int],
    conversation_id: Optional[int],
    db: AsyncSession,
    user_id: int,
    chat_mode: str = "normal",
    context_builder: ContextBuilder | None = None,
    browser_time_zone: str | None = None,
    learning_task_id: int | None = None,
    selected_skill: dict | None = None,
    include_practice_tools: bool = True,
) -> tuple[str, List[dict], List[dict]]:
    """解析资料 ID 并构建系统提示词

    Returns:
        (system_prompt, detected_materials, auto_selected_materials)
    """
    project_id: Optional[int] = None
    project_material_ids: List[int] = []
    thread_id = None
    if conversation_id:
        conv_result = await db.execute(
            select(ChatConversation).where(
                ChatConversation.id == conversation_id,
                ChatConversation.user_id == user_id,
            )
        )
        conv = conv_result.scalar_one_or_none()
        # Empty windows may ask to resume the account's current lesson. An
        # existing conversation has its own scope, even without a formal goal.
        if conv and not conv.project_id and not learning_task_id:
            if conv.material_id or conv.chapter_id or await db.scalar(select(ChatMessageModel.id).where(
                    ChatMessageModel.conversation_id == conversation_id,
                    ChatMessageModel.role == "assistant", ChatMessageModel.status == "completed").limit(1)):
                thread_id = conversation_id
        if conv and conv.project_id:
            project_id = conv.project_id
            assoc_result = await db.execute(
                select(ChatProjectMaterial.material_id)
                .join(Material, ChatProjectMaterial.material_id == Material.id)
                .where(
                    ChatProjectMaterial.project_id == conv.project_id,
                    Material.user_id == user_id,
                )
            )
            project_material_ids = [row[0] for row in assoc_result.all()]

    # 自动检测消息中提到的资料
    detected = await _detect_materials_from_message(message, db, user_id=user_id)
    detected_ids = [d["id"] for d in detected]

    if project_id is not None:
        allowed_ids = set(project_material_ids)
        manual_ids = [mid for mid in manual_ids if mid in allowed_ids]
        detected_ids = [did for did in detected_ids if did in allowed_ids]

    # 合并去重
    all_ids = list(manual_ids)
    for did in detected_ids:
        if did not in all_ids:
            all_ids.append(did)

    # 自动注入：项目绑定资料
    auto_selected: List[dict] = []
    if not all_ids and project_id is not None:
        for pid in project_material_ids:
            if pid not in all_ids:
                all_ids.append(pid)
        if project_material_ids:
            auto_selected.extend(await _get_material_briefs(project_material_ids, db, user_id=user_id))

    # 自动注入：读取资料库意图
    if not all_ids and _looks_like_read_materials_intent(message):
        recent_ids = await _get_recent_material_ids(db, user_id=user_id, project_id=project_id)
        for rid in recent_ids:
            if rid not in all_ids:
                all_ids.append(rid)
        if recent_ids:
            auto_selected.extend(await _get_material_briefs(recent_ids, db, user_id=user_id))

    # 构建 RAG 感知的系统提示
    shared_context = context_builder is not None
    context_builder = context_builder if context_builder is not None else ContextBuilder()
    material_pages: dict[int, list[int]] = {}
    system_prompt = await _build_system_prompt_with_rag(
        message, all_ids, db, user_id=user_id,
        context_builder=context_builder, material_pages=material_pages,
    )
    if manual_ids:
        existing_brief_ids = {item["id"] for item in detected} | {item["id"] for item in auto_selected}
        missing_manual = [mid for mid in manual_ids if mid not in existing_brief_ids]
        if missing_manual:
            auto_selected.extend(await _get_material_briefs(missing_manual, db, user_id=user_id))
    for item in detected + auto_selected:
        pages = material_pages.get(int(item["id"]))
        if pages:
            item["pages"] = pages

    # 根据 chat_mode 注入对应的用户自定义或默认 prompt
    try:
        from app.routers.prompt_templates import get_user_prompt, DEFAULT_PROMPTS
        mode_prompt = ""
        if chat_mode == "coach":
            mode_prompt = await get_user_prompt(db, user_id, "coach")
            system_prompt = mode_prompt + "\n" + system_prompt
        elif chat_mode in DEFAULT_PROMPTS:
            mode_prompt = await get_user_prompt(db, user_id, chat_mode)
            system_prompt = mode_prompt + "\n" + system_prompt
        elif chat_mode == "normal":
            # normal 模式用 coach prompt 作为基础人格
            mode_prompt = await get_user_prompt(db, user_id, "coach")
            system_prompt = mode_prompt + "\n" + system_prompt
    except Exception as _mpe:
        logger.warning("模式 prompt 注入失败: %s", safe_exception_summary(_mpe))

    # 无感自动激活设置里的教学法模板（如用户在主对话自然说出费曼/苏格拉底/出题/复盘/计划等）
    if chat_mode in ("normal", "coach"):
        try:
            from app.services.prompt_intent_service import build_auto_activated_prompt_appendix
            explicit_skill_id = str(selected_skill.get("id") or "") if isinstance(selected_skill, dict) else None
            async with db.begin_nested():
                auto_appendix, activated_modes = await build_auto_activated_prompt_appendix(
                    db,
                    user_id=user_id,
                    message=message,
                    chat_mode=chat_mode,
                    conversation_id=conversation_id,
                    explicit_skill_id=explicit_skill_id or None,
                )
            if auto_appendix:
                system_prompt = system_prompt + auto_appendix
                logger.info(
                    "主对话已自动激活设置提示词模板 user=%s conv=%s modes=%s",
                    user_id,
                    conversation_id,
                    activated_modes,
                )
        except Exception as _ape:
            logger.warning("无感方法模板自动激活失败: %s", safe_exception_summary(_ape))

    # Structural retrieval and GROW continuation share the real main-chat path.
    if chat_mode in ("normal", "coach"):
        try:
            from app.services.coach_preference_service import get_or_create_coach_preferences
            from app.services.cross_domain_transfer_service import (
                find_cross_domain_transfer_bridges, build_transfer_prompt,
            )
            from app.services.metacognitive_synthesis_service import grow_conversation_context
            async with db.begin_nested():
                transfer_prefs = await get_or_create_coach_preferences(db, user_id)
                if transfer_prefs["cross_domain_transfer_enabled"]:
                    bridges = await find_cross_domain_transfer_bridges(
                        db, user_id, message=message, material_ids=all_ids,
                    )
                    system_prompt += build_transfer_prompt(bridges)
                system_prompt += await grow_conversation_context(db, user_id, conversation_id)
        except Exception as exc:
            logger.warning("结构迁移或觉察上下文暂不可用 error_type=%s", type(exc).__name__)

    # 记忆和摘要
    if chat_mode in ("normal", "coach"):
        try:
            from app.services.coach_action_service import silent_prep_context
            async with db.begin_nested():
                silent_context = await silent_prep_context(db, user_id)
            if silent_context:
                context_builder.add("coach:silent_prep", "state", silent_context, priority=62)
        except Exception as exc:
            logger.warning("静默备课上下文不可用 error_type=%s", type(exc).__name__)
    try:
        if conversation_id:
            summary = await get_conversation_summary_text(
                conversation_id, db, user_id=user_id, include_current_summary=False
            )
            context_builder.add(f"conversation:{conversation_id}:summary", "history", summary, priority=75)
    except Exception as e:
        logger.warning("构建记忆/摘要提示失败: %s", safe_exception_summary(e))

    from app.services.coach_persona_service import COACH_SAFETY_RULES
    teaching = COACH_SYSTEM_PROMPT if chat_mode in ("normal", "coach") else ""
    system_prompt = COACH_SAFETY_RULES + "\n" + teaching + "\n" + system_prompt
    if teaching and project_id is None:
        try:
            async with db.begin_nested():
                session_context = await build_learning_session_context(
                    db, user_id, task_id=learning_task_id, topic=message, skill=selected_skill,
                    conversation_id=thread_id,
                )
            context_builder.add("learning_session:shared", "state", session_context,
                                version=session_context["context_version"], priority=86)
        except Exception as exc:
            logger.warning("学习会话上下文暂不可用 error_type=%s", type(exc).__name__)

    # 项目默认指令
    if conversation_id:
        conv_result = await db.execute(
            select(ChatConversation).where(
                ChatConversation.id == conversation_id,
                ChatConversation.user_id == user_id,
            )
        )
        conv = conv_result.scalar_one_or_none()
        if conv and conv.project_id:
            proj_result = await db.execute(
                select(ChatProject).where(
                    ChatProject.id == conv.project_id,
                    ChatProject.user_id == user_id,
                )
            )
            proj = proj_result.scalar_one_or_none()
            if proj and proj.default_instructions:
                system_prompt += "\n\n" + wrap_untrusted_context(
                    "项目自定义指令",
                    str(proj.default_instructions),
                    source=f"project:{proj.id}",
                    max_chars=2000,
                )

    # 注入用户学习画像（个性化建议上下文）
    try:
        from app.services.profile_service import get_or_compute_profile, build_profile_prompt_snippet
        _profile = await get_or_compute_profile(db, user_id)
        _snippet = build_profile_prompt_snippet(_profile)
        if _snippet:
            context_builder.add("profile:current", "state", _snippet, priority=80)
    except Exception as _pe:
        logger.warning("用户画像注入失败: %s", safe_exception_summary(_pe))

    # 注入自主 Agent 简报：让对话具备主动规划、风险提醒和下一步建议意识
    try:
        from app.services.agent_service import build_agent_brief, build_agent_prompt_snippet
        _agent_brief = await build_agent_brief(db, user_id)
        _agent_snippet = build_agent_prompt_snippet(_agent_brief)
        if _agent_snippet:
            context_builder.add("agent:brief", "state", _agent_snippet, priority=80)
    except Exception as _ae:
        logger.warning("自主 Agent 简报注入失败: %s", safe_exception_summary(_ae))

    try:
        request = await request_for_user(db, user_id, message, material_ids=all_ids,
                                         target_scope={"task_id": learning_task_id} if learning_task_id else None,
                                         browser_time_zone=browser_time_zone)
        from dataclasses import replace
        request = replace(request, conversation_id=conversation_id)
        await add_personal_context(context_builder, db, user_id, request)
    except Exception as exc:
        logger.warning("阶段性理解上下文暂不可用: %s", safe_exception_summary(exc))

    if not shared_context:
        bundle = context_builder.build()
        system_prompt += "\n\n" + bundle.render()
        logger.info("context assembled policy=%s tokens=%s selected=%s", bundle.diagnostics["policy_version"],
            bundle.diagnostics["estimated_tokens"], len(bundle.items))
    # One F8 entry point covers defaults, custom prompts, streaming and sync.
    from app.services.coach_answer_feedback import (
        COACH_PRACTICE_INSTRUCTIONS,
        COACH_PRACTICE_INSTRUCTIONS_NO_TOOLS,
    )
    system_prompt += "\n" + (
        COACH_PRACTICE_INSTRUCTIONS if include_practice_tools
        else COACH_PRACTICE_INSTRUCTIONS_NO_TOOLS
    )
    if not shared_context:
        from app.services.coach_persona_service import build_coach_persona_prompt
        system_prompt += await build_coach_persona_prompt(db, user_id,
            locale=await user_locale(db, user_id), chat_mode=chat_mode)
    return system_prompt, detected, auto_selected


async def _get_recent_material_ids(
    db: AsyncSession,
    *,
    user_id: int,
    project_id: Optional[int] = None,
    limit: int = AUTO_MATERIAL_LIMIT,
) -> List[int]:
    """获取最近上传的资料 ID（仅含有内容的资料）。"""
    query = (
        select(Material.id)
        .where(or_(Material.content.is_not(None), Material.content_status == "image"),
               Material.user_id == user_id)
    )
    if project_id is not None:
        query = query.join(
            ChatProjectMaterial,
            ChatProjectMaterial.material_id == Material.id,
        ).where(ChatProjectMaterial.project_id == project_id)
    query = query.order_by(desc(Material.created_at), desc(Material.id)).limit(limit)
    result = await db.execute(query)
    return [row[0] for row in result.all()]


# ---- Schemas ----

class ChatMessage(BaseModel):
    role: str
    content: str


class ChatRequest(BaseModel):
    # Only the owner-scoped recovery endpoint can set this private field.
    # It cannot be supplied in a normal /api/chat/send JSON payload.
    _resume_source_turn_id: str | None = PrivateAttr(default=None)
    _resume_context_prompt: str | None = PrivateAttr(default=None)
    turn_id: UUID = Field(default_factory=uuid4)
    message: str
    history: Optional[List[ChatMessage]] = None
    material_id: Optional[int] = None
    material_ids: Optional[List[int]] = None
    conversation_id: Optional[int] = None
    study_session_id: Optional[int] = None
    image_data: Optional[List[str]] = None
    chat_mode: Optional[str] = "normal"  # "normal" | "coach"
    skill_id: Optional[str] = Field(default=None, max_length=64)
    provider_name: Optional[str] = None
    model: Optional[str] = None
    web_search_enabled: Optional[bool] = None
    reasoning_effort: Optional[Literal["low", "medium", "high", "xhigh", "max"]] = None
    web_search_mode: str = WEB_SEARCH_MODE_AUTO
    web_search_provider_name: Optional[str] = None
    steer_redirect: bool = False


_IMAGE_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


def _image_data_url(image: str) -> str:
    """Build a data URL whose media type matches the actual image bytes.

    Providers such as Anthropic reject a JPEG labelled image/png, so the type
    is sniffed from the payload instead of trusted from the client.
    """
    payload = image.split(",", 1)[1] if image.startswith("data:") and "," in image else image
    payload = payload.strip()
    try:
        head = base64.b64decode(payload[:24] + "=" * (-len(payload[:24]) % 4), validate=False)
    except (binascii.Error, ValueError):
        head = b""
    media_type = next((kind for magic, kind in _IMAGE_SIGNATURES if head.startswith(magic)), None)
    if media_type is None and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        media_type = "image/webp"
    if media_type is None:
        raise HTTPException(status_code=400, detail="不支持的图片格式，请使用 PNG、JPEG、GIF 或 WebP")
    return f"data:{media_type};base64,{payload}"


async def _persist_streamed_chat_turn_once(
    *,
    body: ChatRequest,
    full_reply: str,
    user_id: int,
    sessionmaker,
    timeline: list[dict] | None = None,
    consulted: dict | None = None,
) -> None:
    await persist_streamed_chat_turn_once(
        body=body,
        full_reply=full_reply,
        user_id=user_id,
        sessionmaker=sessionmaker,
        timeline=timeline,
        consulted=consulted,
        save_progress_fn=save_chat_progress,
    )


async def _persist_streamed_chat_turn(
    *,
    body: ChatRequest,
    full_reply: str,
    user_id: int,
    sessionmaker=None,
    timeline: list[dict] | None = None,
    consulted: dict | None = None,
    teaching_move: dict | None = None,
) -> Optional[asyncio.Task]:
    """Persist the recoverable part of a streamed chat turn before SSE success."""
    return await persist_streamed_chat_turn(
        body=body,
        full_reply=full_reply,
        user_id=user_id,
        sessionmaker=sessionmaker,
        timeline=timeline,
        consulted=consulted,
        teaching_move=teaching_move,
        persist_once_fn=_persist_streamed_chat_turn_once,
        sleep_fn=asyncio.sleep,
        enrich_fn=_enrich_streamed_chat_turn,
    )


async def _enrich_streamed_chat_turn(
    *,
    conversation_id: int,
    message: str,
    full_reply: str,
    chat_mode: str,
    turn_id: str,
    user_id: int,
    sessionmaker,
    teaching_move: dict | None = None,
) -> None:
    """Best-effort summary, memory, reflection, mistake and event enrichment."""
    await enrich_streamed_chat_turn(
        conversation_id=conversation_id,
        message=message,
        full_reply=full_reply,
        chat_mode=chat_mode,
        turn_id=turn_id,
        user_id=user_id,
        sessionmaker=sessionmaker,
        teaching_move=teaching_move,
        detect_wrong_questions_fn=_detect_and_create_wrong_questions,
    )


def _chat_provider_error(
    exc: Exception,
    *,
    creating: bool = False,
    provider_name: Optional[str] = None,
    model: Optional[str] = None,
) -> HTTPException:
    failure = classify_ai_failure(exc)
    detail = failure.metadata()
    if creating and failure.configuration:
        detail["code"] = "AI_PROVIDER_NOT_CONFIGURED"
        status_code = 400
    else:
        status_code = 500
    if provider_name:
        detail["provider_name"] = provider_name
    if model:
        detail["model"] = model
    prefix = "无法创建 AI 提供商" if creating else "AI 回复失败"
    detail["message"] = f"{prefix}：{failure.message}"
    return HTTPException(status_code=status_code, detail=detail)


def _message_text_for_token_budget(message: dict) -> str:
    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "text":
                parts.append(str(item.get("text") or ""))
            elif item.get("type") == "image_url":
                parts.append("[image]")
        return "\n".join(parts)
    return str(content or "")


def _estimate_message_tokens(message: dict) -> int:
    text = _message_text_for_token_budget(message)
    role = str(message.get("role") or "")
    return max(1, estimate_tokens(text + role) + 4)


def _starting_with_user(messages: list[dict]) -> list[dict]:
    """Providers such as Anthropic require the conversation to open with a user turn."""
    start = next((index for index, message in enumerate(messages) if message.get("role") == "user"), len(messages))
    return messages[start:]


async def _coach_current_time_line(db: AsyncSession, user_id: int, request: Request) -> str:
    from app.models.coach import CoachPreference
    from app.services.coach_time_service import resolve_coach_time_zone, current_time_line
    # Lightweight unit-route adapters may not implement scalar(); the real
    # authenticated request always has an AsyncSession.
    saved = (await db.scalar(select(CoachPreference.time_zone).where(
        CoachPreference.user_id == user_id))) if hasattr(db, 'scalar') else None
    browser = request.headers.get('X-Mnemox-Time-Zone') if request else None
    locale = request.headers.get('X-Mnemox-Locale', 'zh-CN') if request else 'zh-CN'
    zone, unknown = resolve_coach_time_zone(browser, saved)
    return current_time_line(zone, locale, unknown_time_zone=unknown)


def _finalize_chat_context(system_prompt, messages, provider, bundle, *,
                           tool_tokens: int = 0, persona_prompt: str = ""):
    """Assemble the already budgeted request; never independently trim history."""
    from app.ai.model_profile import compute_budget, resolve_profile
    from app.services.coach_chat_store import estimate_wire_messages

    profile = getattr(provider, "model_profile", None) or resolve_profile(
        getattr(provider, "base_url", ""), getattr(provider, "model", "unknown"),
        user={"context_window": getattr(provider, "max_context_tokens", None)})
    if isinstance(bundle, ContextBuilder):
        bundle = bundle.build()
    text = bundle.render()
    from app.services.coach_persona_service import append_context_then_persona
    combined = append_context_then_persona(system_prompt, text, persona_prompt)
    estimated_input = estimate_tokens(combined) + estimate_wire_messages(messages)
    budget = compute_budget(profile, input_tokens=estimated_input, tool_tokens=tool_tokens)
    if budget.output_limit <= 0:
        raise HTTPException(422, '当前问题与必要指令超过上下文上限，请缩短问题或提高模型的上下文上限。')
    provider.max_context_tokens = budget.effective_context
    provider.max_output_tokens = budget.output_limit
    return combined, messages, bundle


def _lower_chat_context_from_error(provider, messages: list[dict], system_prompt: str,
                                   exc: Exception) -> list[dict] | None:
    """One-shot 400 context retry, without replaying previously emitted tokens.

    S3 will replace this loss-prone tail trimming with a durable AI digest.
    """
    from dataclasses import replace
    from app.ai.model_capability_store import classify_capability_error
    from app.ai.model_profile import compute_budget, resolve_profile

    learned = classify_capability_error(exc)
    window = learned.get('context_window')
    if not window:
        return None
    old = getattr(provider, 'model_profile', None)
    if old is None:
        old = resolve_profile(getattr(provider, 'base_url', ''), getattr(provider, 'model', 'unknown'))
    new_window = min(old.model_window or old.context_window, window)
    if new_window >= getattr(provider, 'max_context_tokens', old.context_window):
        return None
    profile = replace(old, model_window=new_window)
    required = estimate_tokens(system_prompt) + _estimate_message_tokens(messages[-1]) + 16
    if required >= new_window:
        return None
    trimmed = _trim_messages_for_context_budget(messages, new_window - estimate_tokens(system_prompt) - 16)
    estimated_input = estimate_tokens(system_prompt) + sum(_estimate_message_tokens(m) for m in trimmed) + 16
    budget = compute_budget(profile, input_tokens=estimated_input,
                            tool_tokens=min(1024, max(0, new_window // 20)))
    if budget.output_limit <= 0:
        return None
    provider.model_profile = profile
    provider.max_context_tokens = budget.effective_context
    provider.max_output_tokens = budget.output_limit
    return trimmed


async def _stream_chat_with_context_retry(stream_method, provider, messages,
                                          system_prompt, temperature, reasoning_effort=None):
    current = messages
    for attempt in range(2):
        emitted = False
        try:
            async for part in stream_method(messages=current, system_prompt=system_prompt,
                                            temperature=temperature,
                                            **({"reasoning_effort": reasoning_effort} if reasoning_effort is not None else {})):
                emitted = True
                yield part
            return
        except Exception as exc:
            if attempt or emitted:
                raise
            trimmed = _lower_chat_context_from_error(provider, current, system_prompt, exc)
            if trimmed is None:
                raise
            current = trimmed


def _trim_messages_for_context_budget(messages: list[dict], max_context_tokens: Optional[int]) -> list[dict]:
    if not max_context_tokens or max_context_tokens <= 0:
        return messages
    if not messages:
        return messages

    # Keep the most recent contiguous turns. Skipping an oversized message and
    # continuing would hand the model answers without their questions.
    remaining = max_context_tokens
    selected_reversed: list[dict] = []
    for message in reversed(messages):
        cost = _estimate_message_tokens(message)
        if selected_reversed and cost > remaining:
            break
        selected_reversed.append(message)
        remaining -= cost

    selected_reversed.reverse()
    return _starting_with_user(selected_reversed) or [messages[-1]]


def _normalize_web_search_mode(raw: Optional[str]) -> str:
    mode = (raw or WEB_SEARCH_MODE_AUTO).strip().lower()
    if mode not in _WEB_SEARCH_MODES:
        return WEB_SEARCH_MODE_AUTO
    return mode


# ---- SSE streaming endpoint ----

@router.post("/send")
async def chat_send(
    body: ChatRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    request: Request = None,
):
    """发送消息并以 SSE 流式返回 AI 回复"""
    user_id = int(current_user.id)  # Freeze before context compaction can roll back.
    if not body.message.strip():
        raise HTTPException(status_code=400, detail="消息不能为空")
    # Validate owner-scoped Skill before writing chat messages.
    selected_skill = await resolve_chat_skill_for_user(db, user_id, body.skill_id, body.message)

    # Verify conversation ownership if conversation_id is provided
    conv_obj: Optional[ChatConversation] = None
    if body.conversation_id:
        conv_check = await db.execute(
            select(ChatConversation).where(
                ChatConversation.id == body.conversation_id,
                ChatConversation.user_id == user_id,
            )
        )
        conv_obj = conv_check.scalar_one_or_none()
        if not conv_obj:
            raise HTTPException(status_code=404, detail="对话不存在")

    # A06: never trust a client-supplied StudySession id. A stopped, timed
    # out, or foreign session is treated exactly as no session (without 404).
    # Explicit user-attached material IDs take priority over the active chapter.
    from app.services.study_session_service import active_session, session_task_context
    requested_session = body.study_session_id
    live_session = await active_session(db, int(user_id)) if requested_session else None
    session_task = None
    if live_session is None or live_session.id != requested_session:
        body.study_session_id = None
        live_session = None
    else:
        session_task = await session_task_context(db, int(user_id), live_session)

    # 合并手动选择的资料 ID（兼容旧的 material_id 字段）
    manual_ids: List[int] = list(body.material_ids or [])
    if body.material_id and body.material_id not in manual_ids:
        manual_ids.append(body.material_id)
    if not manual_ids and session_task and session_task.get("material_id"):
        manual_ids.append(int(session_task["material_id"]))
    if conv_obj and conv_obj.chapter_id and conv_obj.material_id:
        manual_ids = [mid for mid in manual_ids if int(mid) != int(conv_obj.material_id)]

    # One opt-in JEV route decides optional note RAG and main-model tools.
    # Explicit attachments, owner scope and actual tool execution stay app-owned.
    from app.ai.turn_runtime import plan_runtime_route
    from app.services.tool_registry import coach_tools_for_skill
    runtime_route = await plan_runtime_route(
        db, user_id=user_id, user_message=body.message,
        tool_names=list(coach_tools_for_skill(selected_skill)),
        has_explicit_materials=bool(manual_ids), has_image=bool(body.image_data),
        has_selected_skill=bool(selected_skill),
        resume=bool(body._resume_source_turn_id),
    )
    logger.info('runtime route source=%s tools=%s auto_rag=%s attempts=%s',
                runtime_route.source, runtime_route.use_tools,
                runtime_route.auto_retrieve, runtime_route.attempts)

    context_builder = ContextBuilder()
    system_prompt, detected, auto_selected = await _resolve_materials_and_build_prompt(
        message=body.message,
        manual_ids=manual_ids,
        conversation_id=body.conversation_id,
        db=db,
        user_id=user_id,
        chat_mode=body.chat_mode or "normal",
        context_builder=context_builder,
        browser_time_zone=(request.headers.get("X-Mnemox-Time-Zone") if request else None),
        learning_task_id=live_session.task_id if live_session and session_task else None,
        selected_skill=selected_skill,
    )

    note_context_hits = []
    try:
        if runtime_route.auto_retrieve:
            note_context_hits = await search_note_context(
            db,
            user_id=user_id,
            query=body.message,
            limit=3,
        )
        for hit in note_context_hits:
            context_builder.add(f"note:{hit.id}", "note", {"title": hit.title,
                "text": hit.excerpt[:1800], "retrieval_mode": hit.retrieval_mode,
                "truncated": len(hit.excerpt) > 1800}, version=str(hit.updated_at) if hit.updated_at else None, priority=80)
    except Exception:
        logger.warning("构建笔记上下文失败")
        note_context_hits = []

    from app.services.coach_chat_store import load_coach_history, prepare_context_window
    history_rows = await load_coach_history(db, user_id, body.conversation_id,
                                            exclude_turn_id=str(body.turn_id))
    messages = [entry.wire() for entry in history_rows]
    if conv_obj and conv_obj.chapter_id:
        from app.services.chapter_focus_service import build_chapter_focus_context
        chapter_focus = await build_chapter_focus_context(
            db,
            user_id=user_id,
            chapter_id=int(conv_obj.chapter_id),
            study_mode=conv_obj.study_mode,
            is_opening_turn=(len(history_rows) == 0),
        )
        if chapter_focus:
            system_prompt += "\n" + chapter_focus["prompt_block"]
            det_mat = chapter_focus.get("detected_material")
            if det_mat and not any(d.get("id") == det_mat["id"] for d in detected):
                detected.append(det_mat)
        try:
            from app.services.chapter_continuation_service import build_chapter_continuation_context
            chapter_cont = await build_chapter_continuation_context(
                db,
                user_id=user_id,
                chapter_id=int(conv_obj.chapter_id),
                current_conversation_id=int(conv_obj.id),
                current_history_count=len(history_rows),
            )
            if chapter_cont and chapter_cont.get("prompt_block"):
                system_prompt += "\n" + chapter_cont["prompt_block"]
        except Exception:
            logger.debug("跳过章节跨窗口续接上下文组装")
    try:
        from app.services.anchor_case_service import build_anchor_case_hot_card

        async with db.begin_nested():
            anchor_card = await build_anchor_case_hot_card(
                db,
                user_id=user_id,
                material_id=(int(conv_obj.material_id) if (conv_obj and conv_obj.material_id) else (body.material_id or (manual_ids[0] if manual_ids else None))),
                chapter_id=(int(conv_obj.chapter_id) if (conv_obj and conv_obj.chapter_id) else None),
                query=body.message or "",
                allow_auto_create=True,
            )
        if anchor_card and anchor_card.get("auto_created"):
            try:
                await db.commit()
            except Exception:
                await db.rollback()
                raise
        if anchor_card and anchor_card.get("prompt_block"):
            system_prompt += "\n" + anchor_card["prompt_block"]
    except Exception as exc:
        logger.debug("跳过主线演进案例热卡组装: %s", safe_exception_summary(exc))
    from app.services.coach_conversation_search import recent_conversations_block
    recent = ("" if context_builder.source_diagnostics.get("zero_hit") else
              await recent_conversations_block(db, user_id, body.conversation_id))
    if recent:
        system_prompt += '\n[最近其他学习对话]\n' + wrap_untrusted_context(
            '近期对话线索', recent, source='recent_conversations') + '\n[/最近其他学习对话]'
    try:
        from app.services.side_thread_service import build_side_thread_context_block
        side_context = await build_side_thread_context_block(db, int(user_id), body.conversation_id)
        if side_context:
            system_prompt += '\n' + side_context
    except Exception:
        logger.debug("跳过临时概念澄清上下文组装")
    if live_session and session_task:
        minutes = max(0, int((utc_now_db() - live_session.started_at).total_seconds() // 60))
        task_name = session_task.get("title") or ""
        chapter_name = session_task.get("chapter_title") or ""
        material_name = session_task.get("material_title") or ""
        if await user_locale(db, int(user_id)) == "en-US":
            system_prompt += (
                f'\nThe user is studying "{task_name}" (chapter "{chapter_name}", '
                f'material "{material_name}") and has spent {minutes} min on it. '
                'Prefer this chapter when relevant; answer other questions normally.'
            )
        else:
            system_prompt += (
                f'\n用户正在学习任务「{task_name}」（章节「{chapter_name}」，资料「{material_name}」），'
                f'已经学了 {minutes} 分钟。相关时优先结合这一章回答；用户问别的，也照常回答。'
            )
    system_prompt += ('\n需要个人学习数据时优先用只读工具查询，不得编造。'
                      '使用未确认记忆时必须表明未经用户确认；没有查询结果时说不知道。'
                      '新增笔记、目标、计划、错题等只能生成待确认草案。'
                      '用户想定学习计划或讨论学习方向时，信息不足最多问两个关键问题（学习目标、每周可用天数、截止日期）；'
                      '然后优先调用 propose_study_plan 给出 2–3 个各有取舍的方案。用户要求改方案就再调用一次，'
                      '旧方案须作废。create_goal_tasks 仅用于用户明确说好的少量单独任务，不用于长期计划。'
                      '方案只有用户打开完整预览并最终确认才建立，不可说已经建立任务。'
                      'When planning studies, ask no more than two essential questions if details are missing;'
                      ' then call propose_study_plan with 2–3 trade-off options. Revised requests need new proposals.'
                      ' Never use create_goal_tasks for long-term plans; nothing is created until user confirms.'
                      '用户明确以“记住…”提出要求时，可调用 remember 即时记录原话；'
                      '敏感或冲突信息仍需用户确认，绝不替用户编造记忆。'
                      '当用户反馈对话摘要/提炼太简略或太啰嗦、旁观者洞察不够深入或方向偏了、或长期记忆「需决策」每天太多/太少时，'
                      '可先用 get_distillation_policy 查看现状，再自主调用 update_distillation_policy 在后台调整策略并自然告知用户已调整好，无需让用户去翻设置页。')
    if body.steer_redirect:
        system_prompt += (
            '\n[插队纠偏提示] 用户刚才在中途打断了你的上一条未完成回复，并给出了新的方向或补充要求。'
            '请直接顺着用户这条最新指令调整方向继续回答，承接前文已经给出的有效信息，不要重复前文已说过的内容。'
        )

    # 构建用户消息（支持图片）
    if body.image_data and len(body.image_data) > 0:
        content_parts = [{"type": "text", "text": body.message}]
        for img_b64 in body.image_data:
            content_parts.append({
                "type": "image_url",
                "image_url": {"url": _image_data_url(img_b64)}
            })
        messages.append({"role": "user", "content": content_parts})
    else:
        messages.append({"role": "user", "content": body.message})

    # 获取当前激活的 AI 提供商
    selected_provider_names: list[str] = []
    try:
        provider = await AIProviderFactory.create_provider(
            provider_name=body.provider_name,
            model=body.model,
            db=db,
            scenario="chat_main",
            user_id=user_id,
            on_provider_selected=selected_provider_names.append,
        )
    except Exception as e:
        raise _chat_provider_error(
            e,
            creating=True,
            provider_name=(selected_provider_names[0] if selected_provider_names else body.provider_name),
            model=body.model,
        ) from None

    # Vision fallback for user-attached images when the active primary model is text-only:
    # Priority: primary model first -> custom vision_fallback route -> default gpt-6.2-sol -> honest non-fabrication notice.
    from app.ai.model_profile import images_enabled, model_supports_images
    _primary_profile = getattr(provider, "model_profile", None)
    primary_supports_images = (
        images_enabled(_primary_profile)
        if _primary_profile is not None
        else model_supports_images(getattr(provider, "model", ""))
    )
    primary_provider_name = (
        selected_provider_names[0]
        if selected_provider_names
        else (getattr(provider, "provider_name", None) or body.provider_name)
    )
    vision_fallback_notice: Optional[str] = None
    if body.image_data and len(body.image_data) > 0 and not primary_supports_images:
        from app.services.vision_fallback_service import describe_images_with_fallback
        fallback_images = [
            {"data_url": _image_data_url(img_b64), "label": f"用户上传图片 #{idx}"}
            for idx, img_b64 in enumerate(body.image_data, 1)
        ]
        vf = await describe_images_with_fallback(
            db,
            user_id,
            fallback_images,
            user_prompt=body.message,
            primary_model=getattr(provider, "model", "") or "",
            primary_provider_name=primary_provider_name,
            context_label="用户在主教练对话中上传的图片",
        )
        base_text = (body.message or "").strip()
        if vf.ok:
            transcribed_block = (
                f"[识图兜底转写（主模型 {getattr(provider, 'model', '')} 为纯文本模型，"
                f"已由兜底视觉模型 {vf.model} 客观识别以下图片内容）]\n"
                f"{vf.text}\n"
                "[/识图兜底转写]"
            )
            messages[-1] = {
                "role": "user",
                "content": f"{base_text}\n\n{transcribed_block}" if base_text else transcribed_block,
            }
            vision_fallback_notice = f"已使用识图兜底模型 {vf.model} 识别图片"
        else:
            messages[-1] = {
                "role": "user",
                "content": f"{base_text}\n\n{vf.notice}" if base_text else vf.notice,
            }
            vision_fallback_notice = f"图片未能识别（{vf.error_reason or '未配置可用识图兜底模型'}），已仅基于文字回复"

    # Compute *actual* tool declarations before history compaction; the stream
    # must use this exact capability snapshot, not re-decide the policy later.
    try:
        search_settings = await get_search_settings_dict(db, user_id)
    except Exception as exc:
        logger.warning("读取联网设置失败，改为普通对话: %s", safe_exception_summary(exc))
        search_settings = {"coach_web_search_enabled": False}
    except BaseException:
        await close_provider_safely(provider)
        raise
    try:
        from app.services.coach_chat_store import plan_context_budget
        tool_caps = resolve_turn_tool_capabilities(
            provider=provider,
            selected_skill=selected_skill,
            search_settings=search_settings,
            request_web_search_enabled=body.web_search_enabled,
            resume_source_turn_id=body._resume_source_turn_id,
            resume_context_prompt=body._resume_context_prompt,
            system_prompt=system_prompt,
        )
        search_allowed = tool_caps.search_allowed
        enabled_tools = tool_caps.enabled_tools
        supports_tools = tool_caps.supports_tools
        declarations = tool_caps.declarations
        system_prompt = tool_caps.system_prompt
        system_prompt += '\n' + await _coach_current_time_line(db, user_id, request)
        system_prompt += '\n' + language_instruction(request_locale(request))
        from app.services.coach_persona_service import build_coach_persona_prompt
        persona_prompt = await build_coach_persona_prompt(db, user_id,
            locale=request_locale(request), chat_mode=body.chat_mode or 'normal',
            user_message=body.message)
        # Reserve the suffix before budgeting history and extras; finalize places it last.
        system_prompt += persona_prompt
        system_prompt += selected_skill_system_appendix(selected_skill)
        budget_plan = plan_context_budget(provider, system_prompt, messages[-1], tool_declarations=declarations)
        context_builder.token_budget = budget_plan.extras_cap
        context_bundle = context_builder.build()
        extras_tokens = estimate_tokens(context_bundle.render())
        compaction_status: dict = {}
        messages, system_prompt, compacted_messages = await prepare_context_window(
            db, user_id, body.conversation_id, history_rows,
            messages[-1], system_prompt, provider, plan=budget_plan,
            extras_tokens=extras_tokens, compact_status=compaction_status)
        if compacted_messages or db.dirty:
            # Persist digest coverage and quote cooldown before releasing reads.
            await db.commit()
        system_prompt, messages, context_bundle = _finalize_chat_context(
            system_prompt, messages, provider, context_bundle, tool_tokens=budget_plan.tool_tokens,
            persona_prompt=persona_prompt)
        selected_sources = {item.source for item in context_bundle.items}
        note_context_hits = [hit for hit in note_context_hits if f"note:{hit.id}" in selected_sources]
        note_indicators = to_note_context_indicators(note_context_hits) if note_context_hits else []
        memory_indicators = [dict(item.content) for item in context_bundle.items
                             if item.kind == "memory" and item.source.startswith("memory:")
                             and isinstance(item.content, dict) and "id" in item.content]
        merged_detected = []
        seen_ids = set()
        for item in detected + auto_selected:
            if item["id"] in seen_ids:
                continue
            seen_ids.add(item["id"])
            merged_detected.append(item)
        consulted_sources: dict[str, Any] = {
            "materials": list(merged_detected),
            "notes": list(note_indicators),
            "memories": list(memory_indicators),
            "web": [],
            **({"notice": vision_fallback_notice} if vision_fallback_notice else {}),
        }

        collected_reply: list[str] = []
        timeline_recorder = TurnTimelineRecorder()
        try:
            await db.rollback()
        except Exception as exc:
            logger.warning("释放流式对话请求数据库会话失败: %s", safe_exception_summary(exc))

        request_hash = chat_request_hash(body)
        runtime_records: list[dict] = []
        progress = await save_chat_progress(body=body, user_id=user_id, request_hash=request_hash,
                                            context_diagnostics=context_bundle.diagnostics,
                                            consulted=consulted_sources)
        title_task: Optional[asyncio.Task[Optional[str]]] = None
        if progress and progress.get("should_auto_title") and body.conversation_id:
            from app.services.chat_titles import generate_and_persist_conversation_title, track_title_task

            title_task = track_title_task(
                asyncio.create_task(
                    generate_and_persist_conversation_title(
                        user_id=user_id,
                        conversation_id=int(body.conversation_id),
                        first_message=body.message,
                        provisional_title=str(progress.get("provisional_title") or ""),
                        chapter_id=progress.get("chapter_id"),
                        material_id=progress.get("material_id"),
                    )
                )
            )
    except BaseException:
        await close_provider_safely(provider)
        raise

    async def _event_stream():
        # Emit a binding update only if this turn explicitly supplied a
        # study-session ID; ordinary chats retain their existing SSE order.
        # Invalid/ended/foreign IDs must not interrupt the user's response.
        if requested_session is not None:
            study_session_event = {
                'type': 'study_session',
                'session': ({'id': int(body.study_session_id), 'task': session_task}
                            if body.study_session_id else None),
            }
            yield "data: " + json.dumps(study_session_event, ensure_ascii=False) + "\n\n"
        if progress and progress["existed"]:
            if progress["content"]:
                yield f"data: {json.dumps({'content': progress['content']}, ensure_ascii=False)}\n\n"
            if progress["status"] == "completed":
                yield "data: [DONE]\n\n"
            else:
                yield f"data: {json.dumps({'error': '该请求已提交但回复未完成，请查看历史记录后发起新的提问。'}, ensure_ascii=False)}\n\n"
            return
        finished = False
        runtime_stop_reason = None
        if compacted_messages or compaction_status:
            yield f"data: {json.dumps({'type': 'context_compacted', 'phase': compaction_status.get('phase', 'digest'), 'summarized_messages': compacted_messages}, ensure_ascii=False)}\n\n"
        # 先发送自动命中的资料信息（标题匹配 + 项目资料 + 读取资料库意图）
        if merged_detected:
            det_data = json.dumps(
                {"type": "materials_detected", "materials": merged_detected},
                ensure_ascii=False,
            )
            yield f"data: {det_data}\n\n"

        # Emit memory indicators
        if memory_indicators:
            mem_data = json.dumps(
                {"type": "memory_indicators", "memories": memory_indicators},
                ensure_ascii=False,
            )
            yield f"data: {mem_data}\n\n"

        if note_indicators:
            note_data = json.dumps(
                {
                    "type": "note_context_indicators",
                    "notes": note_indicators,
                },
                ensure_ascii=False,
            )
            yield f"data: {note_data}\n\n"

        try:
            # E: the user-level switch is authoritative. Never eagerly search based
            # on message keywords; the model chooses whether to invoke web_search.
            from app.ai.turn_runtime import run_turn
            from app.services.turn_steering import (
                drain_turn_steers,
                mark_turn_phase,
                register_active_turn,
            )
            # Do not share a live AsyncSession with concurrently running reads.
            # A separate per-call executor enforces the authenticated owner.
            # Same Runtime decision controls optional RAG and tool access;
            # no second JEV call and all tool validation still uses run_turn.
            use_tools_for_turn = supports_tools and runtime_route.use_tools
            turn_id_str = str(body.turn_id)
            register_active_turn(
                turn_id_str,
                user_id=user_id,
                conversation_id=body.conversation_id,
                supports_mid_loop=use_tools_for_turn,
            )
            if use_tools_for_turn:
                from app.models.coach import CoachPreference
                tool_round_limit = await db.scalar(select(CoachPreference.max_tool_rounds).where(
                    CoachPreference.user_id == user_id)) or 30
                dispatch_coach_tool = build_coach_tool_dispatcher(
                    user_id=user_id,
                    conversation_id=body.conversation_id,
                    turn_id=body.turn_id,
                    selected_skill=selected_skill,
                    search_settings=search_settings,
                    search_allowed=search_allowed,
                    primary_supports_images=primary_supports_images,
                    primary_provider_name=primary_provider_name,
                    primary_model=getattr(provider, "model", None),
                )
                durable_tool_receipt = build_durable_tool_receipt(
                    user_id=user_id,
                    conversation_id=body.conversation_id,
                    turn_id=body.turn_id,
                    collected_reply=collected_reply,
                    turn_timeline=timeline_recorder,
                    request_hash=request_hash,
                    body=body,
                    save_progress_fn=save_chat_progress,
                )

                stream = run_turn(
                    provider=provider, messages=messages, system_prompt=system_prompt,
                    user_id=user_id, enabled_tools=enabled_tools,
                    max_rounds=tool_round_limit,
                    execute=dispatch_coach_tool,
                    records=runtime_records, on_tool_receipt=durable_tool_receipt,
                    on_phase_change=lambda phase: mark_turn_phase(turn_id_str, phase),
                    drain_steers=lambda: drain_turn_steers(turn_id_str),
                    **({"reasoning_effort": body.reasoning_effort} if body.reasoning_effort is not None else {}),
                )
            else:
                auto_stream = getattr(provider, "chat_stream_auto_web_search", None)
                if search_allowed and not supports_tools and callable(auto_stream):
                    configure_search = getattr(provider, "configure_web_search", None)
                    if callable(configure_search):
                        configure_search(search_settings, hosted=(
                            _normalize_web_search_mode(search_settings.get("default_mode"))
                            == WEB_SEARCH_MODE_PROVIDER_HOSTED))
                    stream_method = auto_stream
                else:
                    stream_method = provider.chat_stream
                stream = _stream_chat_with_context_retry(
                    stream_method, provider, messages, system_prompt, 0.7,
                    **({"reasoning_effort": body.reasoning_effort} if body.reasoning_effort is not None else {}))
            await db.rollback()
            async for chunk in pump_durable_chunks(
                stream,
                body=body,
                user_id=user_id,
                request_hash=request_hash,
                collected_reply=collected_reply,
                timeline_recorder=timeline_recorder,
                save_progress_fn=save_chat_progress,
                flush_interval=_PROGRESS_FLUSH_INTERVAL_SECONDS,
                flush_max_chars=_PROGRESS_FLUSH_MAX_CHARS,
            ):
                if isinstance(chunk, dict):
                    if chunk.get('type') == 'heartbeat':
                        yield ': ping\n\n'
                        continue
                    # Typed process events are never appended to assistant text.
                    if chunk.get('type') == 'loop_stopped':
                        runtime_stop_reason = chunk.get('reason')
                    elif chunk.get('type') == 'web_search_results' and isinstance(chunk.get('results'), list):
                        seen_urls = {str(w.get('url') or '') for w in consulted_sources['web']}
                        for item in chunk['results']:
                            if isinstance(item, dict) and item.get('url') and str(item['url']) not in seen_urls:
                                seen_urls.add(str(item['url']))
                                consulted_sources['web'].append(item)
                    yield f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"
                else:
                    # The whole chunk is already durable. Smaller frames do not
                    # require extra transactions or expose uncommitted text.
                    for offset in range(0, len(chunk), _SSE_TEXT_MAX_CHARS):
                        data = json.dumps(
                            {"content": chunk[offset:offset + _SSE_TEXT_MAX_CHARS]},
                            ensure_ascii=False,
                        )
                        yield f"data: {data}\n\n"

            # F3: persist a visible completion notice, including reasoning-only truncation.
            if getattr(provider, "last_response_truncated", False):
                notice = "\n\n⚠️ 回答被截断，可以说「继续」。"
                collected_reply.append(notice)
                timeline_recorder.record_text(notice)
                await save_chat_progress(
                    body=body, user_id=user_id, content="".join(collected_reply), request_hash=request_hash,
                    timeline=timeline_recorder.snapshot(),
                )
                yield f"data: {json.dumps({'type': 'response_truncated_notice', 'message': notice.strip(), 'content': notice}, ensure_ascii=False)}\n\n"

            # Detect progress feedback before persistence and final success.
            full_reply = "".join(collected_reply)
            if not full_reply.strip():
                raise ValueError("供应商没有返回回复内容，请重试")
            try:
                feedback = await detect_progress_feedback(body.message, full_reply, db)
                if feedback:
                    fb_data = json.dumps(
                        {"type": "progress_feedback", "feedback": feedback},
                        ensure_ascii=False,
                    )
                    yield f"data: {fb_data}\n\n"
            except Exception:
                pass

            try:
                seen_urls = {str(w.get('url') or '') for w in consulted_sources['web']}
                for rec in runtime_records:
                    if rec.get('tool') == 'web_search' and isinstance(rec.get('sources'), list):
                        for src in rec['sources']:
                            if isinstance(src, dict) and src.get('url') and str(src['url']) not in seen_urls:
                                seen_urls.add(str(src['url']))
                                consulted_sources['web'].append(src)
                await _persist_streamed_chat_turn(
                    body=body,
                    full_reply=full_reply,
                    user_id=user_id,
                    timeline=timeline_recorder.snapshot(),
                    consulted=consulted_sources,
                    teaching_move=next((item.content.get("teaching_move") for item in context_bundle.items
                                        if item.source == "learning_session:shared" and isinstance(item.content, dict)), None),
                )
                from app.services.coach_chat_store import persist_tool_receipts
                await persist_tool_receipts(user_id, body.conversation_id,
                                            str(body.turn_id), runtime_records,
                                            stop_reason=runtime_stop_reason)
            except Exception:
                error_data = json.dumps(
                    {"error": "AI 回复已生成，但消息保存失败。请重试，本次回复未确认持久化。"},
                    ensure_ascii=False,
                )
                yield f"data: {error_data}\n\n"
                return

            finished = True
            resolved_provider = getattr(provider, "provider_name", None) or (
                selected_provider_names[0] if selected_provider_names else body.provider_name
            )
            resolved_model = getattr(provider, "model", None) or body.model
            await clear_unavailable_model_isolated(user_id, resolved_provider, resolved_model)
            if title_task is not None and body.conversation_id:
                try:
                    generated_title = await asyncio.wait_for(asyncio.shield(title_task), timeout=1.5)
                    if generated_title:
                        title_event = json.dumps(
                            {
                                "type": "conversation_title",
                                "conversation_id": int(body.conversation_id),
                                "title": generated_title,
                            },
                            ensure_ascii=False,
                        )
                        yield f"data: {title_event}\n\n"
                except (asyncio.TimeoutError, Exception):
                    pass
            # 保存成功后再发送结束标记，避免前端误判为可恢复成功。
            yield "data: [DONE]\n\n"
        except Exception as e:
            failure = classify_ai_failure(e)
            resolved_provider = getattr(provider, "provider_name", None) or (
                selected_provider_names[0] if selected_provider_names else body.provider_name
            )
            resolved_model = getattr(provider, "model", None) or body.model
            if should_mark_model_unavailable(failure.code, explicit_test=False):
                await record_model_unavailable_isolated(
                    user_id, resolved_provider, resolved_model, reason=failure.code,
                )
            logger.warning(
                "流式 AI 回复失败 conversation_id=%s user_id=%s code=%s status=%s",
                body.conversation_id, user_id, failure.code, failure.upstream_status,
            )
            error_payload = {
                "error": f"AI 回复失败：{failure.message}",
                **failure.metadata(),
            }
            if resolved_provider:
                error_payload["provider_name"] = resolved_provider
            if resolved_model:
                error_payload["model"] = resolved_model
            error_data = json.dumps(error_payload, ensure_ascii=False)
            yield f"data: {error_data}\n\n"
            return
        finally:
            from app.services.turn_steering import unregister_active_turn
            unregister_active_turn(str(body.turn_id))
            if not finished:
                # Cancellation cannot erase already emitted content. A hard process
                # exit leaves status=streaming, which history also shows as unfinished.
                with anyio.move_on_after(5, shield=True):
                    try:
                        await save_chat_progress(body=body, user_id=user_id,
                            content="".join(collected_reply), status="interrupted",
                            request_hash=request_hash,
                            timeline=timeline_recorder.snapshot(),
                            consulted=consulted_sources)
                    except Exception as exc:
                        logger.warning("保存聊天中断状态失败: %s", safe_exception_summary(exc))
                if runtime_records or runtime_stop_reason:
                    from app.services.coach_chat_store import persist_tool_receipts
                    with anyio.move_on_after(5, shield=True):
                        try:
                            await persist_tool_receipts(user_id, body.conversation_id,
                                                        str(body.turn_id), runtime_records,
                                                        stop_reason=runtime_stop_reason)
                        except Exception as exc:
                            logger.warning('保存已执行的工具记录失败: %s', safe_exception_summary(exc))

    from app.services.agent_execution_stream import execution_event_stream
    from app.services.execution_journal import append_execution_event

    async def record_execution_metadata(event: dict) -> None:
        # Only conversation-based, user-owned turns have a replayable journal.
        # This is metadata only; text, tools' raw inputs and results are never
        # passed to the persistent log.
        if body.conversation_id:
            await append_execution_event(user_id, int(body.conversation_id), event)

    async def event_stream():
        from contextlib import aclosing
        try:
            # Explicitly close both generators: async-for alone does not close
            # its source when the SSE consumer disconnects between frames.
            async with aclosing(_event_stream()) as source:
                async with aclosing(execution_event_stream(
                    source, str(body.turn_id), on_metadata_event=record_execution_metadata,
                )) as events:
                    async for event in events:
                        yield event
        finally:
            await close_provider_safely(provider)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ---- Non-streaming fallback ----

class ChatResponse(BaseModel):
    reply: str
    detected_materials: Optional[List[dict]] = None


@router.post("/send-sync", response_model=ChatResponse)
async def chat_send_sync(
    body: ChatRequest,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_user),
    request: Request = None,
):
    """发送消息并一次性返回 AI 回复（非流式）"""
    user_id = int(current_user.id)
    if not body.message.strip():
        raise HTTPException(status_code=400, detail="消息不能为空")
    # Validate owner-scoped Skill before writing chat messages.
    selected_skill = await resolve_chat_skill_for_user(db, user_id, body.skill_id, body.message)

    # Verify conversation ownership if conversation_id is provided
    conv_obj_sync: Optional[ChatConversation] = None
    if body.conversation_id:
        conv_check = await db.execute(
            select(ChatConversation).where(
                ChatConversation.id == body.conversation_id,
                ChatConversation.user_id == user_id,
            )
        )
        conv_obj_sync = conv_check.scalar_one_or_none()
        if not conv_obj_sync:
            raise HTTPException(status_code=404, detail="对话不存在")

    # 合并手动选择的资料 ID
    manual_ids: List[int] = list(body.material_ids or [])
    if body.material_id and body.material_id not in manual_ids:
        manual_ids.append(body.material_id)
    if conv_obj_sync and conv_obj_sync.chapter_id and conv_obj_sync.material_id:
        manual_ids = [mid for mid in manual_ids if int(mid) != int(conv_obj_sync.material_id)]

    context_builder = ContextBuilder()
    system_prompt, detected, auto_selected = await _resolve_materials_and_build_prompt(
        message=body.message,
        manual_ids=manual_ids,
        conversation_id=body.conversation_id,
        db=db,
        user_id=user_id,
        chat_mode=body.chat_mode or "normal",
        context_builder=context_builder,
        browser_time_zone=(request.headers.get("X-Mnemox-Time-Zone") if request else None),
        selected_skill=selected_skill,
        include_practice_tools=False,
    )

    note_context_hits = []
    try:
        note_context_hits = await search_note_context(
            db,
            user_id=user_id,
            query=body.message,
            limit=3,
        )
        for hit in note_context_hits:
            context_builder.add(f"note:{hit.id}", "note", {"title": hit.title,
                "text": hit.excerpt[:1800], "retrieval_mode": hit.retrieval_mode,
                "truncated": len(hit.excerpt) > 1800}, version=str(hit.updated_at) if hit.updated_at else None, priority=80)
    except Exception:
        logger.warning("构建同步对话笔记上下文失败")

    from app.services.coach_chat_store import load_coach_history, prepare_context_window
    history_rows = await load_coach_history(db, user_id, body.conversation_id,
                                            exclude_turn_id=str(body.turn_id))
    messages = [entry.wire() for entry in history_rows]
    if conv_obj_sync and conv_obj_sync.chapter_id:
        from app.services.chapter_focus_service import build_chapter_focus_context
        chapter_focus = await build_chapter_focus_context(
            db,
            user_id=user_id,
            chapter_id=int(conv_obj_sync.chapter_id),
            study_mode=conv_obj_sync.study_mode,
            is_opening_turn=(len(history_rows) == 0),
        )
        if chapter_focus:
            system_prompt += "\n" + chapter_focus["prompt_block"]
            det_mat = chapter_focus.get("detected_material")
            if det_mat and not any(d.get("id") == det_mat["id"] for d in detected):
                detected.append(det_mat)
        try:
            from app.services.chapter_continuation_service import build_chapter_continuation_context
            chapter_cont = await build_chapter_continuation_context(
                db,
                user_id=user_id,
                chapter_id=int(conv_obj_sync.chapter_id),
                current_conversation_id=int(conv_obj_sync.id),
                current_history_count=len(history_rows),
            )
            if chapter_cont and chapter_cont.get("prompt_block"):
                system_prompt += "\n" + chapter_cont["prompt_block"]
        except Exception:
            logger.debug("跳过同步章节跨窗口续接上下文组装")
    try:
        from app.services.anchor_case_service import build_anchor_case_hot_card

        async with db.begin_nested():
            anchor_card_sync = await build_anchor_case_hot_card(
                db,
                user_id=user_id,
                material_id=(int(conv_obj_sync.material_id) if (conv_obj_sync and conv_obj_sync.material_id) else body.material_id),
                chapter_id=(int(conv_obj_sync.chapter_id) if (conv_obj_sync and conv_obj_sync.chapter_id) else None),
                query=body.message or "",
                allow_auto_create=True,
            )
        if anchor_card_sync and anchor_card_sync.get("auto_created"):
            try:
                await db.commit()
            except Exception:
                await db.rollback()
                raise
        if anchor_card_sync and anchor_card_sync.get("prompt_block"):
            system_prompt += "\n" + anchor_card_sync["prompt_block"]
    except Exception as exc:
        logger.debug("跳过同步主线演进案例热卡组装: %s", safe_exception_summary(exc))
    from app.services.coach_conversation_search import recent_conversations_block
    recent = ("" if context_builder.source_diagnostics.get("zero_hit") else
              await recent_conversations_block(db, user_id, body.conversation_id))
    if recent:
        system_prompt += '\n[最近其他学习对话]\n' + wrap_untrusted_context(
            '近期对话线索', recent, source='recent_conversations')
    messages.append({"role": "user", "content": body.message})

    selected_provider_names: list[str] = []
    try:
        provider = await AIProviderFactory.create_provider(
            provider_name=body.provider_name,
            model=body.model,
            db=db,
            scenario="chat_main",
            user_id=user_id,
            on_provider_selected=selected_provider_names.append,
        )
    except Exception as e:
        raise _chat_provider_error(
            e,
            creating=True,
            provider_name=(selected_provider_names[0] if selected_provider_names else body.provider_name),
            model=body.model,
        ) from None

    try:
        from app.services.coach_chat_store import plan_context_budget
        system_prompt += '\n' + await _coach_current_time_line(db, user_id, request)
        system_prompt += '\n' + language_instruction(request_locale(request))
        from app.services.coach_persona_service import build_coach_persona_prompt
        persona_prompt = await build_coach_persona_prompt(db, user_id,
            locale=request_locale(request), chat_mode=body.chat_mode or 'normal',
            user_message=body.message)
        system_prompt += persona_prompt
        system_prompt += selected_skill_system_appendix(selected_skill)
        budget_plan = plan_context_budget(provider, system_prompt, messages[-1])
        context_builder.token_budget = budget_plan.extras_cap
        context_bundle = context_builder.build()
        messages, system_prompt, compacted_messages = await prepare_context_window(
            db, user_id, body.conversation_id, history_rows,
            messages[-1], system_prompt, provider, plan=budget_plan,
            extras_tokens=estimate_tokens(context_bundle.render()))
        # Persist only a successful digest; release reads before the reply model.
        if compacted_messages:
            await db.commit()
        else:
            await db.rollback()
        system_prompt, messages, context_bundle = _finalize_chat_context(
            system_prompt, messages, provider, context_bundle, persona_prompt=persona_prompt)
        selected_sources = {item.source for item in context_bundle.items}
        note_context_hits = [hit for hit in note_context_hits if f"note:{hit.id}" in selected_sources]

        if body.web_search_enabled:
            raise HTTPException(
                status_code=400,
                detail="联网搜索目前仅支持流式对话接口。",
            )
    except BaseException:
        await close_provider_safely(provider)
        raise

    try:
        try:
            reply = await provider.chat(
                messages=messages,
                system_prompt=system_prompt,
                temperature=0.7,
            )
        except Exception as exc:
            retry_messages = _lower_chat_context_from_error(provider, messages, system_prompt, exc)
            if retry_messages is None:
                raise
            reply = await provider.chat(
                messages=retry_messages, system_prompt=system_prompt, temperature=0.7,
            )
        if getattr(provider, "last_response_truncated", False):
            reply += "\n\n⚠️ 回答被截断，可以说「继续」。"
        merged_detected = []
        seen_ids = set()
        for item in detected + auto_selected:
            if item["id"] in seen_ids:
                continue
            seen_ids.add(item["id"])
            merged_detected.append(item)

        resolved_provider = getattr(provider, "provider_name", None) or (
            selected_provider_names[0] if selected_provider_names else body.provider_name
        )
        resolved_model = getattr(provider, "model", None) or body.model
        if (reply or "").strip():
            await clear_unavailable_model_isolated(user_id, resolved_provider, resolved_model)
        return ChatResponse(
            reply=reply,
            detected_materials=merged_detected if merged_detected else None,
        )
    except Exception as e:
        failure = classify_ai_failure(e)
        resolved_provider = getattr(provider, "provider_name", None) or (
            selected_provider_names[0] if selected_provider_names else body.provider_name
        )
        resolved_model = getattr(provider, "model", None) or body.model
        if should_mark_model_unavailable(failure.code, explicit_test=False):
            await record_model_unavailable_isolated(
                user_id, resolved_provider, resolved_model, reason=failure.code,
            )
        raise _chat_provider_error(
            e, provider_name=resolved_provider, model=resolved_model,
        ) from None
    finally:
        await close_provider_safely(provider)
