"""Gentle micro-start coaching skill (G3: real content first, opt-out respected, no labels)."""
from __future__ import annotations

from app.services.coach_skills.base import (
    CoachSkill,
    CoachSkillContext,
    CoachSkillResult,
    explain_with_context,
    render_note_quote,
    trim_text,
)
from app.services.learning_friction_service import build_micro_start_from_snapshot


class LowMotivationSkill(CoachSkill):
    id = "low_motivation"
    display_name = "轻松起步"
    description = "用户觉得难以下手或想轻松开始时，先提供一个 1 分钟就能进入的真实学习内容，计时可选。"
    trigger_event_types = {"chat.low_motivation_detected", "chat.frustration_detected"}
    required_context = {"tasks", "review", "daily_plan", "memory"}
    tone_rules = ["不贴标签", "先给真实内容，计时可选", "只给一个最小动作", "引用用户笔记时只用原文并注明出处"]
    safety_rules = ["不提供临床心理建议", "不编造用户历史", "尊重跨渠道关闭设置"]

    async def generate(self, ctx: CoachSkillContext) -> CoachSkillResult:
        candidate = build_micro_start_from_snapshot(ctx.snapshot, ctx.event, available_minutes=1)
        if candidate is None:
            return CoachSkillResult(
                title="已关闭起步建议",
                body="已按你的选择停用起步提醒，需要时直接发问题或打开想看的内容即可。",
                suggested_action={
                    "type": "none",
                    "label": "随时直接提问",
                    "opted_out": True,
                    "timer_optional": True,
                    "counts_as_verified_progress": False,
                },
                route=None,
                explainability=explain_with_context(ctx, "已尊重你关闭这类建议的设置。", ["已关闭破冰"]),
            )

        review = ctx.snapshot.get("review") or {}
        due_count = int(review.get("due_review_count") or 0)
        source = candidate["source"]
        signals: list[str] = [f"micro_source={source}"]
        if due_count > 0:
            signals.append(f"到期复习 {due_count} 条")

        if candidate["read_only"]:
            body = f"今天可以先轻松看一眼：{candidate['prompt']}（只读接触不计作答，不追问。）"
            label = "先只看这个例子"
        elif source == "due_short_card":
            body = f"先别硬扛，只看最旧的 1 条短卡：{candidate['prompt']}（做完就停也可以，计时可选。）"
            label = "先做 1 条复习"
        elif source == "checkpoint":
            body = f"直接从上次断点试一小步：{candidate['prompt']}（不强迫开计时器，做完即可停。）"
            label = "1 分钟接上断点"
        elif source == "learned_case":
            body = f"先用 1 分钟看一个熟悉案例：{candidate['prompt']}（计时可选，答完即可停。）"
            label = "1 分钟辨析案例"
        elif source == "prepared_check":
            body = f"先不规划全局，围绕「{trim_text(candidate['title'], 28)}」做 1 分钟极简起步：{candidate['prompt']}"
            label = "1 分钟开始这一步"
        else:
            body = f"不用先建计划或开计时器：{candidate['prompt']}"
            label = "直接提一个问题"

        action = {
            "type": "read_example" if candidate["read_only"] else "open_route",
            "label": label,
            "route": candidate["route"],
            "timer_optional": True,
            "read_only": candidate["read_only"],
            "counts_as_verified_progress": False,
            "micro_start": candidate,
        }

        persona_quote = ctx.snapshot.get("persona_quote") if isinstance(ctx.snapshot, dict) else None
        if isinstance(persona_quote, dict) and str(persona_quote.get("content") or "").strip():
            q_text = trim_text(persona_quote.get("content"), 90)
            body = f"「{q_text}」\n{body}"
            signals.append("角色语录支持")

        body, used_quote = render_note_quote(ctx, body, signals)
        explainability = explain_with_context(
            ctx,
            "为你准备了一个 1 分钟就能进入的真实学习小步，计时可选，做完随时可停。",
            signals,
        )
        if used_quote:
            explainability["note_quote"] = used_quote

        return CoachSkillResult(
            title="先做最小一步",
            body=body,
            suggested_action=action,
            route=candidate["route"],
            explainability=explainability,
        )
