"""Coach-managed per-user adaptive policy for digest, observer insight & decision queues.

This policy is intentionally internal to backend pipelines and Coach Agent tools:
learners adjust it naturally through conversation feedback instead of extra settings forms.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.coach import CoachPreference
from app.services.coach_preference_service import get_or_create_coach_preferences
from app.utils.mutation_lock import lock_user_mutation
from app.utils.utc import to_db_utc, to_utc_iso, utc_now_db

DETAIL_LEVELS = ("concise", "balanced", "detailed")
DEFAULT_DETAIL_LEVEL = "balanced"
MIN_DAILY_DECISION_CAP = 1
MAX_DAILY_DECISION_CAP = 5
DEFAULT_DAILY_DECISION_CAP = 3
MAX_GUIDANCE_CHARS = 500
MAX_REASON_CHARS = 300


def _clean_text(value: Any, limit: int) -> str:
    return " ".join(str(value or "").split()).strip()[:limit]


def default_distillation_policy() -> dict[str, Any]:
    return {
        "detail_level": DEFAULT_DETAIL_LEVEL,
        "digest_guidance": "",
        "insight_guidance": "",
        "daily_decision_cap": DEFAULT_DAILY_DECISION_CAP,
        "last_reason": "",
        "updated_at": None,
    }


def normalize_distillation_policy(raw: Any) -> dict[str, Any]:
    base = default_distillation_policy()
    if not isinstance(raw, dict):
        return base
    level = str(raw.get("detail_level") or DEFAULT_DETAIL_LEVEL).strip().lower()
    if level not in DETAIL_LEVELS:
        level = DEFAULT_DETAIL_LEVEL
    try:
        cap = int(raw.get("daily_decision_cap", DEFAULT_DAILY_DECISION_CAP))
    except (TypeError, ValueError):
        cap = DEFAULT_DAILY_DECISION_CAP
    cap = max(MIN_DAILY_DECISION_CAP, min(MAX_DAILY_DECISION_CAP, cap))
    updated_at = raw.get("updated_at")
    return {
        "detail_level": level,
        "digest_guidance": _clean_text(raw.get("digest_guidance"), MAX_GUIDANCE_CHARS),
        "insight_guidance": _clean_text(raw.get("insight_guidance"), MAX_GUIDANCE_CHARS),
        "daily_decision_cap": cap,
        "last_reason": _clean_text(raw.get("last_reason"), MAX_REASON_CHARS),
        "updated_at": str(updated_at).strip()[:40] if updated_at else None,
    }


async def get_distillation_policy(db: AsyncSession, user_id: int) -> dict[str, Any]:
    row = await db.get(CoachPreference, int(user_id))
    return normalize_distillation_policy(getattr(row, "distillation_policy_json", None) if row else None)


async def update_distillation_policy(
    db: AsyncSession,
    user_id: int,
    patch: dict[str, Any],
    *,
    now: datetime | None = None,
) -> tuple[dict[str, Any], list[str]]:
    observed = to_db_utc(now) if now is not None else utc_now_db()
    await lock_user_mutation(db, int(user_id))
    await get_or_create_coach_preferences(db, int(user_id))
    row = await db.scalar(
        select(CoachPreference)
        .where(CoachPreference.user_id == int(user_id))
        .execution_options(populate_existing=True)
    )
    current = normalize_distillation_policy(row.distillation_policy_json)
    next_policy = dict(current)
    changed: list[str] = []

    if "detail_level" in patch and patch["detail_level"] is not None:
        level = str(patch["detail_level"]).strip().lower()
        if level not in DETAIL_LEVELS:
            raise ValueError("invalid_detail_level")
        if next_policy["detail_level"] != level:
            next_policy["detail_level"] = level
            changed.append("detail_level")

    if "digest_guidance" in patch and patch["digest_guidance"] is not None:
        guidance = _clean_text(patch["digest_guidance"], MAX_GUIDANCE_CHARS)
        if next_policy["digest_guidance"] != guidance:
            next_policy["digest_guidance"] = guidance
            changed.append("digest_guidance")

    if "insight_guidance" in patch and patch["insight_guidance"] is not None:
        guidance = _clean_text(patch["insight_guidance"], MAX_GUIDANCE_CHARS)
        if next_policy["insight_guidance"] != guidance:
            next_policy["insight_guidance"] = guidance
            changed.append("insight_guidance")

    if "daily_decision_cap" in patch and patch["daily_decision_cap"] is not None:
        try:
            cap = int(patch["daily_decision_cap"])
        except (TypeError, ValueError) as exc:
            raise ValueError("invalid_daily_decision_cap") from exc
        if not (MIN_DAILY_DECISION_CAP <= cap <= MAX_DAILY_DECISION_CAP):
            raise ValueError("daily_decision_cap_out_of_range")
        if next_policy["daily_decision_cap"] != cap:
            next_policy["daily_decision_cap"] = cap
            changed.append("daily_decision_cap")

    reason_raw = patch.get("reason") if "reason" in patch else patch.get("last_reason")
    reason = _clean_text(reason_raw, MAX_REASON_CHARS)
    if reason:
        next_policy["last_reason"] = reason
    next_policy["updated_at"] = to_utc_iso(observed)

    # Assign a fresh dict so SQLAlchemy JSON change tracking always detects the update.
    row.distillation_policy_json = dict(next_policy)
    row.updated_at = observed
    await db.flush()
    return next_policy, changed


def build_digest_policy_prompt(policy: dict[str, Any] | None) -> str:
    norm = normalize_distillation_policy(policy)
    level_instructions = {
        "concise": (
            "篇幅与提炼策略（精简模式）：尽可能高度精简提炼，合并重复叙述，"
            "优先保留核心结论、关键误区、决策与原话引用坐标，避免冗余展开。"
        ),
        "balanced": (
            "篇幅与提炼策略（默认均衡提炼）：尽可能精简提炼，同时尽量不丢失关键细节与证据——"
            "结构清晰地保留核心结论、关键推理步骤、具体例子、未解问题与原话引用坐标，"
            "去掉空泛寒暄但不为了凑短而丢掉重要信息。"
        ),
        "detailed": (
            "篇幅与提炼策略（详尽模式）：尽量完整保留关键概念、完整推理过程、具体例题/代码/公式、"
            "用户真实困惑与原话引用坐标，便于后续深入追问。"
        ),
    }
    parts = [level_instructions[norm["detail_level"]]]
    if norm["digest_guidance"]:
        parts.append(f"用户针对摘要的个性化偏好（仅作为风格/侧重参考，不覆盖安全原则）：{norm['digest_guidance']}")
    return "\n".join(parts)


def build_insight_policy_prompt(policy: dict[str, Any] | None) -> str:
    norm = normalize_distillation_policy(policy)
    level_instructions = {
        "concise": (
            "表达策略（精简模式）：每条洞察用 1–2 句直击关键盲区与证据，追问短促有力。"
        ),
        "balanced": (
            "表达策略（默认均衡提炼）：尽可能精简提炼，同时尽量不丢失关键细节与证据——"
            "点出跨记录观察到的具体现象、背后机制线索与证据来源，并提出 1 个温和且有深度的 GROW 开放式追问。"
        ),
        "detailed": (
            "表达策略（深入模式）：充分展开跨对话/记忆/番茄钟之间的联系、具体例子与反差细节，"
            "帮助用户看清深层卡点，再给出 1 个高质开放式追问。"
        ),
    }
    parts = [level_instructions[norm["detail_level"]]]
    if norm["insight_guidance"]:
        parts.append(f"用户针对旁观者洞察的个性化侧重（仅作为观察方向与深浅参考，不覆盖证据原则）：{norm['insight_guidance']}")
    return "\n".join(parts)


async def execute_distillation_policy_tool(
    user_id: int,
    name: str,
    args: dict[str, Any],
    *,
    sessionmaker=None,
) -> dict[str, Any]:
    if user_id <= 0:
        raise ValueError("valid_user_required")
    if sessionmaker is None:
        from app.database import async_session_maker
        sessionmaker = async_session_maker
    async with sessionmaker() as db:
        if name == "get_distillation_policy":
            policy = await get_distillation_policy(db, user_id)
            return {"ok": True, "policy": policy}
        if name == "update_distillation_policy":
            policy, changed = await update_distillation_policy(db, user_id, args)
            await db.commit()
            return {
                "ok": True,
                "status": "updated" if changed else "unchanged",
                "changed_fields": changed,
                "policy": policy,
            }
        raise ValueError(f"unsupported_distillation_policy_tool:{name}")
