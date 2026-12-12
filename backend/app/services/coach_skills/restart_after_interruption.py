"""Restart after interruption skill (G3: resume real study content first, timer optional)."""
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


class RestartAfterInterruptionSkill(CoachSkill):
    id = "restart_after_interruption"
    display_name = "中断后重启"
    description = "中断或走神后，先用真实学习断点或 1 分钟微行动接回主线，计时器保持可选。"
    trigger_event_types = {"pomodoro.interrupted", "pomodoro.distracted"}
    required_context = {"learning", "tasks"}
    tone_rules = ["不责备", "先接回真实内容，计时可选", "不制造补债压力", "引用用户笔记时只用原文并注明出处"]
    safety_rules = ["不自动重排任务", "不制造压力", "尊重跨渠道关闭设置"]

    async def generate(self, ctx: CoachSkillContext) -> CoachSkillResult:
        payload = ctx.event.get("payload") or {}
        task_name = trim_text(payload.get("task_name") or payload.get("task") or "", 36)
        candidate = build_micro_start_from_snapshot(
            ctx.snapshot,
            ctx.event,
            available_minutes=2,
            default_topic=task_name or None,
        )
        if candidate is None:
            return CoachSkillResult(
                title="已暂停重启提醒",
                body="中断了也没关系，已按你的设置不推送破冰提醒，想继续时直接打开原内容即可。",
                suggested_action={
                    "type": "none",
                    "label": "按需继续",
                    "opted_out": True,
                    "timer_optional": True,
                    "counts_as_verified_progress": False,
                },
                route=None,
                explainability=explain_with_context(ctx, "已尊重你关闭起步建议的设置。", ["已关闭破冰"]),
            )

        topic = task_name or trim_text(candidate.get("title") or "", 36)
        if candidate["read_only"]:
            body = f"刚才中断了也没关系。先只看一个关于「{topic or '当前主题'}」的短例子：{candidate['prompt']}"
            label = "先看 1 个短例子"
        elif topic and candidate["source"] != "direct_question":
            body = f"刚才中断了也没关系，不用重头来。先用 1 分钟接回「{topic}」：{candidate['prompt']}（是否再开计时器由你决定。）"
            label = "1 分钟接回刚才内容"
        elif topic:
            body = f"刚才中断了也没关系。直接围绕「{topic}」说一句你刚才停在哪里，或者先看一个最小例子（计时器可选）。"
            label = "接回刚才的问题"
        else:
            body = f"刚才中断了也没关系。{candidate['prompt']}（不用先开计时器。）"
            label = "直接开始一小步"

        signals = [
            f"stop_reason={payload.get('stop_reason') or ctx.event.get('event_type')}",
            f"micro_source={candidate['source']}",
        ]
        body, used_quote = render_note_quote(ctx, body, signals)
        explainability = explain_with_context(
            ctx,
            "中断后先接回最小真实内容比先开计时器更容易恢复节奏，计时保持可选。",
            signals,
        )
        if used_quote:
            explainability["note_quote"] = used_quote

        return CoachSkillResult(
            title="接回最小一步",
            body=body,
            suggested_action={
                "type": "read_example" if candidate["read_only"] else "open_route",
                "label": label,
                "route": candidate["route"],
                "timer_optional": True,
                "optional_timer": {"route": "/pomodoro", "minutes": 10},
                "read_only": candidate["read_only"],
                "counts_as_verified_progress": False,
                "micro_start": candidate,
            },
            route=candidate["route"],
            explainability=explainability,
        )
