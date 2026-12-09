"""Auto-activate user-configured Settings PromptTemplates inside main Coach chat.

Users can configure specialized teaching prompts in Settings (feynman, socratic,
quiz, review, error, summary, explain, distracted_care, okr), yet main Coach
conversations always run in unified `normal`/`coach` mode without isolated mode
pages or manual mode buttons.

This service bridges that gap seamlessly:
1. Detects natural learner intent from the current message (both Chinese & English).
2. Preserves multi-turn continuity for interactive flows (e.g., Turn 1 "我想用费曼
   学习法" -> Coach asks which topic -> Turn 2 user teaches back without repeating
   the word "费曼").
3. Fetches the user's custom `PromptTemplate` rows from the database (falling back
   to `DEFAULT_PROMPTS`) in a single query, strips offline batch placeholders such
   as `{user_explanation}`, and appends crisp live-dialogue instructions to the
   Coach system prompt.
"""
from __future__ import annotations

import re
from typing import Sequence

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.chat import ChatMessage
from app.models.prompt_template import MODE_KEYS, PromptTemplate
from app.routers.prompt_templates import DEFAULT_PROMPTS

# Modes that naturally continue across adjacent user turns unless exited or switched.
INTERACTIVE_CONTINUITY_MODES = frozenset({"feynman", "socratic", "quiz", "summary"})

# Map explicit `/skill` IDs to corresponding Settings PromptTemplate keys so a
# user's customized Settings template is still respected when invoking a skill.
SKILL_TO_PROMPT_MODE: dict[str, str] = {
    "feynman": "feynman",
    "review": "review",
    "plan": "okr",
    "roadmap": "okr",
}

# Explicit learner cues asking to exit an ongoing interactive method.
_EXIT_INTERACTIVE_CUES: tuple[str, ...] = (
    "结束费曼",
    "不用费曼",
    "停止费曼",
    "退出费曼",
    "结束苏格拉底",
    "不用苏格拉底",
    "别追问了",
    "不要追问",
    "别反问了",
    "不要反问",
    "不测了",
    "不出题了",
    "结束测验",
    "结束出题",
    "换个话题",
    "stop feynman",
    "exit feynman",
    "stop socratic",
    "stop quizzing",
)

# Phrases that mean "give me the answer directly" ONLY when NOT preceded by a
# negation such as "别直接告诉我答案" / "不要直接给答案" / "don't tell me the answer".
_EXIT_DIRECT_ANSWER_RE = re.compile(
    r"(?:(?<![别不要莫勿])(?:直接告诉我答案|直接给答案)|(?<!don't )(?<!do not )just tell me the answer)"
)

# Ordered by pedagogical specificity. `explain` is checked last and only added
# when fewer than 2 higher-specificity modes matched.
_MODE_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "feynman",
        (
            "费曼",
            "feynman",
            "我讲给你听",
            "我来讲给你听",
            "讲给你听",
            "我来复述",
            "复述给你",
            "用我的话讲",
            "用自己的话讲",
            "以教代学",
            "你来听我讲",
            "听我讲",
            "听我解释",
            "考考我讲得对不对",
            "看看我讲得对不对",
            "teach back",
            "explain it back",
            "let me explain",
        ),
    ),
    (
        "socratic",
        (
            "苏格拉底",
            "socratic",
            "反问我",
            "用提问引导",
            "通过提问引导",
            "启发式提问",
            "别直接告诉我答案",
            "不要直接告诉我答案",
            "别直接给答案",
            "不要直接给答案",
            "一步步引导我思考",
            "引导我推导",
            "追问我",
            "don't give me the answer",
            "guide me with questions",
        ),
    ),
    (
        "quiz",
        (
            "出题",
            "考考我",
            "考我",
            "测测我",
            "测一测",
            "自测",
            "抽查我",
            "来几道题",
            "来道题",
            "主动回忆题",
            "随堂测",
            "出几道题",
            "给我出几道",
            "quiz me",
            "test me",
            "recall questions",
            "practice questions",
        ),
    ),
    (
        "error",
        (
            "错题分析",
            "分析错题",
            "错因分析",
            "分析错因",
            "为什么总错",
            "为什么老错",
            "这道题我错在哪",
            "我错在哪",
            "帮我复盘错题",
            "error analysis",
            "mistake analysis",
            "why did i get this wrong",
        ),
    ),
    (
        "summary",
        (
            "每日复盘",
            "今日复盘",
            "复盘一下今天",
            "总结一下今天",
            "总结今天",
            "今天学了什么",
            "学习总结",
            "帮我复盘",
            "复盘今天",
            "daily review",
            "daily recap",
            "summarize today",
            "recap what i learned",
        ),
    ),
    (
        "review",
        (
            "带我复习",
            "复习一下",
            "帮我复习",
            "复习之前",
            "回忆一下之前",
            "间隔复习",
            "抽背",
            "帮我巩固",
            "help me review",
            "review what we learned",
        ),
    ),
    (
        "okr",
        (
            "排学习计划",
            "排个学习计划",
            "排个计划",
            "学习计划",
            "学习方案",
            "定一个学习方案",
            "制定计划",
            "制定学习目标",
            "okr",
            "拆解目标",
            "目标拆解",
            "study plan",
            "learning plan",
            "break down my goal",
        ),
    ),
    (
        "distracted_care",
        (
            "学不进去",
            "好累啊",
            "太累了",
            "一直走神",
            "总是走神",
            "注意力不集中",
            "心态崩了",
            "不想学了",
            "完全没动力",
            "很焦虑",
            "太难了想放弃",
            "burnt out",
            "burned out",
            "can't focus",
            "feeling overwhelmed",
        ),
    ),
    (
        "explain",
        (
            "大白话",
            "通俗讲",
            "通俗解释",
            "通俗一点",
            "用例子讲",
            "举个例子讲",
            "没听懂",
            "看不懂",
            "帮我解释",
            "帮我精讲",
            "看图精讲",
            "是什么原理",
            "怎么理解",
            "explain simply",
            "explain like",
            "eli5",
            "help me understand",
        ),
    ),
)

_PLACEHOLDER_ONLY_RE = re.compile(r"^\s*\{[a-zA-Z0-9_]+\}\s*$")
_INLINE_PLACEHOLDER_LINE_RE = re.compile(r"\{[a-zA-Z0-9_]+\}")
_LABEL_HEADER_RE = re.compile(r"^[^。\n]{1,24}[：:]\s*$")


def _normalize(text: str | None) -> str:
    return (text or "").strip().lower()


def _has_exit_cue(text_lower: str) -> bool:
    if any(cue in text_lower for cue in _EXIT_INTERACTIVE_CUES):
        return True
    return bool(_EXIT_DIRECT_ANSWER_RE.search(text_lower))


def _match_single_message(text_lower: str, *, max_modes: int = 2) -> list[str]:
    if not text_lower:
        return []
    matched: list[str] = []
    for mode_key, cues in _MODE_PATTERNS:
        if mode_key == "explain" and matched:
            # Keep `explain` as a focused fallback rather than crowding out
            # explicit methods such as `feynman`, `socratic`, `quiz`, or `okr`.
            continue
        if any(cue in text_lower for cue in cues):
            matched.append(mode_key)
            if len(matched) >= max_modes:
                break
    return matched


def detect_implicit_prompt_modes(
    message: str,
    *,
    recent_user_messages: Sequence[str] | None = None,
    explicit_skill_id: str | None = None,
    max_modes: int = 2,
) -> list[str]:
    """Detect which Settings prompt templates should auto-activate for this turn."""
    text_lower = _normalize(message)
    if not text_lower:
        return []

    exiting = _has_exit_cue(text_lower)
    matched = _match_single_message(text_lower, max_modes=max_modes)
    if exiting:
        matched = [m for m in matched if m not in INTERACTIVE_CONTINUITY_MODES]

    # Multi-turn continuity: if this turn doesn't switch modes or exit, carry
    # forward an interactive mode initiated in the immediately preceding 1-2 turns.
    if not matched and not exiting and recent_user_messages:
        for prev in recent_user_messages:
            prev_lower = _normalize(prev)
            if not prev_lower or _has_exit_cue(prev_lower):
                break
            prev_modes = _match_single_message(prev_lower, max_modes=max_modes)
            carry = [m for m in prev_modes if m in INTERACTIVE_CONTINUITY_MODES]
            if carry:
                matched = carry[:1]
                break

    # If an explicit /skill is running and corresponds to a Settings template,
    # include that mode key here; caller decides whether to inject (custom only
    # when explicit_skill_id already supplies the built-in instructions).
    if explicit_skill_id and explicit_skill_id in SKILL_TO_PROMPT_MODE:
        mapped = SKILL_TO_PROMPT_MODE[explicit_skill_id]
        if mapped not in matched and len(matched) < max_modes:
            matched.append(mapped)

    return matched


def sanitize_template_for_live_chat(raw_prompt: str) -> str:
    """Strip offline `{placeholder}` input blocks so templates work cleanly in live chat."""
    lines = (raw_prompt or "").splitlines()
    kept: list[str] = []
    for raw_line in lines:
        stripped = raw_line.strip()
        if _PLACEHOLDER_ONLY_RE.match(stripped):
            # Drop the preceding single-line label such as "知识点原文：" / "用户的解释："
            if kept and _LABEL_HEADER_RE.match(kept[-1].strip()):
                kept.pop()
            continue
        if _INLINE_PLACEHOLDER_LINE_RE.search(stripped):
            # Remove offline instruction lines like "请生成 {num_questions} 道题目。"
            continue
        kept.append(raw_line)

    cleaned = "\n".join(kept)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


async def _recent_user_turns(
    db: AsyncSession,
    *,
    conversation_id: int | None,
    current_message: str,
    limit: int = 2,
) -> list[str]:
    if not conversation_id:
        return []
    result = await db.execute(
        select(ChatMessage.content)
        .where(
            ChatMessage.conversation_id == conversation_id,
            ChatMessage.role == "user",
        )
        .order_by(ChatMessage.id.desc())
        .limit(limit + 1)
    )
    rows = [str(row[0] or "") for row in result.all()]
    # If the current message was already persisted before prompt assembly, skip it once.
    cur_norm = _normalize(current_message)
    if rows and _normalize(rows[0]) == cur_norm:
        rows = rows[1:]
    return rows[:limit]


async def build_auto_activated_prompt_appendix(
    db: AsyncSession,
    *,
    user_id: int,
    message: str,
    chat_mode: str = "normal",
    conversation_id: int | None = None,
    explicit_skill_id: str | None = None,
) -> tuple[str, list[str]]:
    """Resolve and format Settings prompt templates to inject into main Coach chat.

    Returns `(appendix_text, activated_mode_keys)`.
    """
    if chat_mode not in ("normal", "coach"):
        return "", []

    recent_turns = await _recent_user_turns(
        db,
        conversation_id=conversation_id,
        current_message=message,
        limit=2,
    )
    candidate_modes = detect_implicit_prompt_modes(
        message,
        recent_user_messages=recent_turns,
        explicit_skill_id=explicit_skill_id,
    )
    if not candidate_modes:
        return "", []

    # Single batched lookup for any user-customized templates in Settings.
    result = await db.execute(
        select(PromptTemplate).where(
            PromptTemplate.user_id == user_id,
            PromptTemplate.mode_key.in_(candidate_modes),
        )
    )
    custom_map = {
        str(row.mode_key): str(row.content)
        for row in result.scalars().all()
        if str(row.content or "").strip()
    }

    skill_mapped_mode = SKILL_TO_PROMPT_MODE.get(explicit_skill_id or "")
    sections: list[str] = []
    activated: list[str] = []

    for mode_key in candidate_modes:
        is_custom = mode_key in custom_map
        # Avoid duplicating built-in instructions when the matching explicit /skill
        # is already active unless the user explicitly customized this template in Settings.
        if skill_mapped_mode == mode_key and not is_custom:
            continue

        raw_template = custom_map.get(mode_key) or DEFAULT_PROMPTS.get(mode_key, "")
        cleaned = sanitize_template_for_live_chat(raw_template)
        if not cleaned:
            continue

        label = MODE_KEYS.get(mode_key, mode_key)
        source_tag = "用户自定义模板" if is_custom else "系统内置模板"
        sections.append(
            f"【已自动激活「{label}」方法指导（{source_tag} · 可在设置中调整）】\n"
            "请将其自然融入当前主对话，无需提醒用户切换页面或按钮；"
            "若用户刚提出想用该方法但尚未指定知识点或尚未开始作答，先用 1-2 句温和引导其选定主题或开始作答。\n"
            f"{cleaned}"
        )
        activated.append(mode_key)

    if not sections:
        return "", []

    return "\n\n" + "\n\n".join(sections), activated
