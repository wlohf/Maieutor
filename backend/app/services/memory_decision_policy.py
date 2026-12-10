"""Unified admission policy for staged memory decisions and near-synonym resolution."""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.coach import CoachPreference
from app.models.memory import MemoryDeclaration, UserMemory
from app.services.coach_time_service import local_day_utc_bounds, normalize_coach_time_zone
from app.services.distillation_policy_service import get_distillation_policy
from app.utils.utc import to_db_utc, utc_now_db

NON_PERSONAL_ACTIVITY_KEYS = frozenset({
    "agent_recent_learning_activity",
    "agent_dominant_learning_category",
    "agent_time_investment_pattern",
})

HIDDEN_MEMORY_KEYS = frozenset({
    *NON_PERSONAL_ACTIVITY_KEYS,
    "agent_core_profile",
    "agent_learning_profile",
    "agent_memory_learning_checkpoint",
})

EVENT_TYPE_ZH: dict[str, str] = {
    "pomodoro.started": "开始专注",
    "pomodoro.completed": "完成专注",
    "pomodoro.interrupted": "中断专注",
    "pomodoro_complete": "完成专注",
    "coach.nudge.created": "教练提醒",
    "coach.nudge.shown": "展示教练提醒",
    "coach.nudge.expired": "教练提醒过期",
    "coach.nudge.snoozed": "延后教练提醒",
    "ai.question.asked": "向教练提问",
    "review.scheduled": "安排复习",
    "review.completed": "完成复习",
    "agent.action_feedback": "教练建议反馈",
    "agent.feedback": "教练建议反馈",
    "goal.created": "创建目标",
    "goal.updated": "更新目标",
    "note.created": "创建笔记",
    "note.updated": "更新笔记",
    "note_created": "创建笔记",
    "practice.answered": "练习作答",
    "question.wrong": "记录错题",
    "material_uploaded": "上传资料",
}

EVENT_CATEGORY_ZH: dict[str, str] = {
    "interaction": "互动问答",
    "study": "学习笔记",
    "practice": "专注与练习",
    "review": "复习巩固",
    "planning": "目标规划",
    "feedback": "学习反馈",
}

_NOISY_NOTE_TITLES = frozenset({
    "",
    "新笔记",
    "新建笔记",
    "未命名",
    "未命名笔记",
    "无标题",
    "无标题笔记",
    "测试笔记",
    "测试",
    "test",
    "test note",
    "untitled",
    "new note",
    "note",
})

_NOISY_NOTE_PREFIXES = (
    "测试笔记",
    "未命名",
    "无标题",
    "untitled",
    "new note",
)

_NEGATION_RE = re.compile(r"不|没|未|无|非|别|\b(?:not|never|no|without|cannot|can't)\b", re.I)
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?|[零〇一二三四五六七八九十百千万两]+")
_PUNCT_AND_SPACE_RE = re.compile(r"[\s\W_]+", re.UNICODE)
_ZH_FILLER_RE = re.compile(r"[的了呢啊吧呀着嘛地得]")


def humanize_event_type(event_type: str | None) -> str:
    raw = str(event_type or "").strip()
    return EVENT_TYPE_ZH.get(raw, "学习活动")


def humanize_event_category(category: str | None) -> str:
    raw = str(category or "").strip()
    return EVENT_CATEGORY_ZH.get(raw, "学习活动")


def is_hidden_memory_key(
    memory_key: str | None,
    *,
    category: str | None = None,
    memory_type: str | None = None,
) -> bool:
    key = str(memory_key or "").strip()
    if category in {"system", "coach_feedback"} or memory_type == "profile":
        return True
    if key in HIDDEN_MEMORY_KEYS or key.startswith("agent_learning_profile"):
        return True
    return False


def is_noisy_note_signal(title: str | None, content: str | None = None) -> bool:
    cleaned_title = " ".join(str(title or "").split()).strip()
    lowered = cleaned_title.casefold()
    if lowered in _NOISY_NOTE_TITLES:
        return True
    if any(lowered.startswith(prefix) for prefix in _NOISY_NOTE_PREFIXES):
        return True
    if content is not None:
        compact_body = "".join(str(content).split())
        if len(compact_body) < 12:
            return True
    return False


def _canonical_wording(text: str | None) -> str:
    norm = unicodedata.normalize("NFKC", str(text or "")).casefold()
    stripped = _PUNCT_AND_SPACE_RE.sub("", norm)
    return _ZH_FILLER_RE.sub("", stripped)


def is_trivial_wording_diff(left: str | None, right: str | None) -> bool:
    """Return True when two statements differ only by spacing, punctuation, or Chinese filler particles.

    Negation polarity and numeric/chapter tokens must match strictly so substantive
    changes (e.g., chapter 2 -> chapter 3, like -> dislike) are never collapsed.
    """
    a = str(left or "").strip()
    b = str(right or "").strip()
    if not a or not b:
        return False
    if " ".join(a.split()).casefold() == " ".join(b.split()).casefold():
        return True
    if _NEGATION_RE.findall(a) != _NEGATION_RE.findall(b):
        return False
    if _NUMBER_RE.findall(a) != _NUMBER_RE.findall(b):
        return False
    ca = _canonical_wording(a)
    cb = _canonical_wording(b)
    return bool(ca) and ca == cb


async def get_daily_decision_budget(
    db: AsyncSession,
    user_id: int,
    *,
    now: datetime | None = None,
) -> tuple[int, int, int]:
    """Return (daily_cap, used_today, remaining) in the user's local day."""
    observed = to_db_utc(now) if now is not None else utc_now_db()
    pref = await db.get(CoachPreference, int(user_id))
    tz = normalize_coach_time_zone(pref.time_zone if pref else "UTC")
    policy = await get_distillation_policy(db, int(user_id))
    cap = int(policy["daily_decision_cap"])
    _, day_start, day_end = local_day_utc_bounds(observed, time_zone=tz)

    staged_ids = set(
        (
            await db.scalars(
                select(UserMemory.id).where(
                    UserMemory.user_id == int(user_id),
                    UserMemory.created_at >= day_start,
                    UserMemory.created_at < day_end,
                    UserMemory.review_status == "staged",
                    UserMemory.status.in_(("active", "staged")),
                    or_(UserMemory.category.is_(None), UserMemory.category.notin_(("system", "coach_feedback"))),
                    or_(UserMemory.memory_type.is_(None), UserMemory.memory_type != "profile"),
                    or_(UserMemory.memory_key.is_(None), UserMemory.memory_key.notin_(HIDDEN_MEMORY_KEYS)),
                )
            )
        ).all()
    )
    reviewed_staged_ids = set(
        (
            await db.scalars(
                select(MemoryDeclaration.memory_id).where(
                    MemoryDeclaration.user_id == int(user_id),
                    MemoryDeclaration.created_at >= day_start,
                    MemoryDeclaration.created_at < day_end,
                    MemoryDeclaration.created_by != "user",
                    MemoryDeclaration.fact_key.notin_(HIDDEN_MEMORY_KEYS),
                    or_(
                        MemoryDeclaration.review_status == "staged",
                        MemoryDeclaration.resolution_reason.in_(
                            ("user_confirmed", "user_confirmed_replacement", "user_marked_ignored", "user_marked_inaccurate")
                        ),
                    ),
                )
            )
        ).all()
    )
    used = len(staged_ids | reviewed_staged_ids)
    remaining = max(0, cap - used)
    return cap, used, remaining
