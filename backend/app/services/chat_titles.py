"""Conversation title helpers: placeholder detection, provisional cleanup, and AI topic summarization."""
from __future__ import annotations

import asyncio
import logging
import re
from typing import Any, Callable, Optional

from sqlalchemy import select

from app.ai.base import close_provider_safely
from app.ai.factory import AIProviderFactory
from app.database import async_session_maker
from app.i18n import language_instruction, user_locale
from app.models.chat import ChatConversation
from app.models.material import Chapter, Material
from app.utils.mutation_lock import lock_user_mutation
from app.utils.prompt_safety import wrap_untrusted_context

logger = logging.getLogger(__name__)

PLACEHOLDER_TITLES = frozenset({"", "新对话", "New chat"})

_TITLE_PREFIX_RE = re.compile(
    r"^(?:(?:对话)?标题|主题|Title|Topic)\s*[:：\-—]\s*",
    flags=re.IGNORECASE,
)
_LEADING_MD_RE = re.compile(r"^[#>*\-•\d.\s]+")
_TRAILING_PUNCT_RE = re.compile(r"[。．.!！?？:：;；,，、…\s]+$")
_WRAP_PAIRS: tuple[tuple[str, str], ...] = (
    ('"', '"'),
    ("'", "'"),
    ("“", "”"),
    ("「", "」"),
    ("『", "』"),
    ("《", "》"),
    ("【", "】"),
    ("`", "`"),
)
_BACKGROUND_TITLE_TASKS: set[asyncio.Task[Any]] = set()


def is_placeholder_title(title: str | None) -> bool:
    return str(title or "").strip() in PLACEHOLDER_TITLES


def build_provisional_title(message: str | None, *, max_len: int = 50) -> str:
    """Clean, immediate fallback title derived from the user's first message."""
    raw = str(message or "")
    collapsed = re.sub(r"\s+", " ", raw).strip()
    if not collapsed:
        return ""
    return collapsed[:max_len]


def sanitize_generated_title(raw: str | None, *, max_len: int = 40) -> Optional[str]:
    """Normalize LLM-generated session title into a crisp single-line label."""
    if not raw:
        return None
    line = next((ln.strip() for ln in str(raw).splitlines() if ln.strip()), "")
    if not line:
        return None
    line = _LEADING_MD_RE.sub("", line).strip()
    line = _TITLE_PREFIX_RE.sub("", line).strip()
    line = _TRAILING_PUNCT_RE.sub("", line).strip()
    for left, right in _WRAP_PAIRS:
        if len(line) >= 2 and line.startswith(left) and line.endswith(right):
            line = line[len(left) : len(line) - len(right)].strip()
    line = re.sub(r"\s+", " ", line).strip()
    line = _TRAILING_PUNCT_RE.sub("", line).strip()
    if len(line) < 2 or is_placeholder_title(line):
        return None
    return line[:max_len].strip()


def track_title_task(task: asyncio.Task[Any]) -> asyncio.Task[Any]:
    """Keep a strong reference to an async title task and swallow background exceptions."""
    _BACKGROUND_TITLE_TASKS.add(task)

    def _done(done_task: asyncio.Task[Any]) -> None:
        _BACKGROUND_TITLE_TASKS.discard(done_task)
        if done_task.cancelled():
            return
        exc = done_task.exception()
        if exc is not None:
            logger.debug("后台生成对话标题失败: %s", exc)

    task.add_done_callback(_done)
    return task


async def _create_title_provider(db, user_id: int, create_provider_fn: Optional[Callable[..., Any]] = None):
    factory = create_provider_fn or AIProviderFactory.create_provider
    for scenario in ("note_metadata", "conversation_digest", "chat_main"):
        try:
            provider = await factory(db=db, user_id=user_id, scenario=scenario)
            if provider is not None:
                return provider
        except TypeError:
            try:
                provider = await factory(db=db, user_id=user_id)
                if provider is not None:
                    return provider
            except Exception:
                continue
        except Exception:
            continue
    return None


async def generate_and_persist_conversation_title(
    *,
    user_id: int,
    conversation_id: int,
    first_message: str,
    provisional_title: str,
    chapter_id: int | None = None,
    material_id: int | None = None,
    timeout_seconds: float = 12.0,
    sessionmaker=None,
    create_provider_fn: Optional[Callable[..., Any]] = None,
) -> Optional[str]:
    """Summarize the core topic of the first user message and persist it safely.

    Never overwrites manual user renames or explicit non-placeholder titles: updates
    only if `conv.title` is still placeholder or matches `provisional_title`.
    """
    cleaned_msg = re.sub(r"\s+", " ", str(first_message or "")).strip()
    if len(cleaned_msg) < 2:
        return None

    maker = sessionmaker or async_session_maker
    provider = None
    try:
        async with maker() as db:
            locale = await user_locale(db, user_id)
            chapter_title: Optional[str] = None
            material_title: Optional[str] = None
            if chapter_id is not None:
                ch_row = (
                    await db.execute(
                        select(Chapter.title, Material.title)
                        .join(Material, Chapter.material_id == Material.id)
                        .where(Chapter.id == chapter_id, Material.user_id == user_id)
                    )
                ).first()
                if ch_row:
                    chapter_title = str(ch_row[0] or "").strip() or None
                    material_title = str(ch_row[1] or "").strip() or None
            elif material_id is not None:
                mat_title = await db.scalar(
                    select(Material.title).where(Material.id == material_id, Material.user_id == user_id)
                )
                material_title = str(mat_title or "").strip() or None

            provider = await _create_title_provider(db, user_id, create_provider_fn=create_provider_fn)
            if provider is None:
                return None

            # Release DB snapshot before upstream LLM network I/O.
            await db.rollback()

            context_lines = [f"用户首个问题：{cleaned_msg[:600]}"]
            if material_title:
                context_lines.append(f"关联资料：{material_title[:80]}")
            if chapter_title:
                context_lines.append(f"关联章节：{chapter_title[:80]}")

            user_prompt = wrap_untrusted_context(
                "conversation_first_turn",
                "\n".join(context_lines),
                source=f"chat_title:{user_id}",
            )
            system_prompt = (
                "你是学习对话标题提炼助手。请根据用户的第一个问题（及可选章节背景），提炼一个极简核心主旨标题。\n"
                "要求：\n"
                "1. 精准概括提问针对的知识模块/章节或核心问题，例如“第二章 · 注意力机制原理”、“上下文压缩与交接策略”、“梯度消失成因与缓解”。\n"
                "2. 中文控制在 6-18 个字，英文控制在 3-7 个词；与用户提问语言保持一致。\n"
                "3. 只输出标题文本本身，不要引号、不要“关于…”前缀、不要句末标点、不要解释。\n"
                + language_instruction(locale)
            )
            raw = await asyncio.wait_for(
                provider.chat(
                    messages=[{"role": "user", "content": user_prompt}],
                    system_prompt=system_prompt,
                    temperature=0.2,
                ),
                timeout=timeout_seconds,
            )
            generated = sanitize_generated_title(raw)
            if not generated or generated == provisional_title.strip():
                return None

            await lock_user_mutation(db, user_id)
            conv = await db.scalar(
                select(ChatConversation).where(
                    ChatConversation.id == conversation_id,
                    ChatConversation.user_id == user_id,
                )
            )
            if conv is None:
                return None
            current_title = (conv.title or "").strip()
            if not (is_placeholder_title(current_title) or current_title == provisional_title.strip()):
                return None
            conv.title = generated[:200]
            await db.commit()
            return generated
    except Exception as exc:
        logger.debug("AI 生成对话标题降级保留默认标题 conversation_id=%s err=%s", conversation_id, exc)
        return None
    finally:
        if provider is not None:
            await close_provider_safely(provider)
