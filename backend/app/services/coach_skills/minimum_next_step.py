"""Minimum next step skill (G3: real study content first, timer optional)."""
from __future__ import annotations

from app.services.coach_skills.base import (
    CoachSkill,
    CoachSkillContext,
    CoachSkillResult,
    explain_with_context,
    trim_text,
)
from app.services.learning_friction_service import build_micro_start_from_snapshot


class MinimumNextStepSkill(CoachSkill):
    id = "minimum_next_step"
    display_name = "最小下一步"
    description = "把任务过载、卡住、无从开始转成一个可直接开始的真实学习小步。"
    trigger_event_types = {"chat.overload_detected", "task.overdue", "app.inactive_returned"}
    required_context = {"tasks", "review", "learning"}
    tone_rules = ["只给一个动作", "先给真实学习内容，计时可选", "避免完整计划"]
    safety_rules = ["不直接创建任务", "不修改计划", "不暴露保留复测或解法"]

    async def generate(self, ctx: CoachSkillContext) -> CoachSkillResult:
        tasks = ctx.snapshot.get("tasks") or {}
        review = ctx.snapshot.get("review") or {}
        due_count = int(review.get("due_review_count") or 0)
        overdue = tasks.get("overdue_tasks") or []

        candidate = build_micro_start_from_snapshot(ctx.snapshot, ctx.event, available_minutes=1)
        if candidate is None:
            return CoachSkillResult(
                title="已关闭起步提醒",
                body="已按你的设置关闭这类起步建议，想学时随时直接提问或打开内容即可。",
                suggested_action={
                    "type": "none",
                    "label": "按需自行开始",
                    "opted_out": True,
                    "timer_optional": True,
                    "counts_as_verified_progress": False,
                },
                route=None,
                explainability=explain_with_context(ctx, "已尊重你关闭起步建议的设置，不重复推送。", ["已关闭破冰"]),
            )

        source = candidate["source"]
        title_snippet = trim_text(candidate["title"], 34)
        signals: list[str] = [f"micro_source={source}"]
        if due_count > 0:
            signals.append(f"到期复习 {due_count} 条")
        if overdue:
            signals.append(f"积压任务 {len(overdue)} 个（不批量搬到今天）")

        if candidate["read_only"]:
            body = f"{candidate['prompt']}（只读回顾不计作答，计时器可选。）"
            label = "先看 1 个例子"
        elif source == "due_short_card":
            body = f"不用先清空积压，下一步只做这一条：{candidate['prompt']}（计时器可选，做完即可停。）"
            label = "做 1 条短卡"
        elif source == "checkpoint":
            body = f"从原断点直接接上「{title_snippet}」：{candidate['prompt']}（无需先开计时器。）"
            label = "1 分钟接上断点"
        elif source == "learned_case":
            body = f"先从熟悉案例「{title_snippet}」开始：{candidate['prompt']}（计时器可选。）"
            label = "1 分钟看例辨析"
        elif source == "prepared_check":
            body = f"不用补全部积压，先用 1 分钟试这一小步：{candidate['prompt']}（计时器可选。）"
            label = "1 分钟开始这一步"
        else:
            body = f"{candidate['prompt']}（无需先建计划或开计时器。）"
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

        return CoachSkillResult(
            title="只做下一步",
            body=body,
            suggested_action=action,
            route=candidate["route"],
            explainability=explain_with_context(
                ctx,
                "将范围压缩为一个可直接开始的真实学习小步，不强迫先开计时器或清空积压。",
                signals,
            ),
        )
