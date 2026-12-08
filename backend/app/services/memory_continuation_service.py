"""Code-only, owner-scoped first-turn continuity from persisted learning evidence."""
from __future__ import annotations

import json
import re
from sqlalchemy import func, select

from app.config import settings
from app.models.anki import AnkiCard
from app.models.chat import ChatConversation, ChatMessage, ChatProjectMaterial
from app.models.goal import Goal, Task
from app.models.memory import ConversationSummary
from app.models.progress import OutputEvaluation
from app.models.question import ReviewSchedule
from app.services.learning_handoff_service import read_handoff, resume_pointer
from app.services.coach_time_service import local_day_utc_bounds
from app.services.memory_source_service import MemoryDocument, summary_document
from app.utils.utc import to_utc_iso


def _actions(value):
    if not value:
        return ""
    try:
        parsed = json.loads(value) if isinstance(value, str) else value
    except (ValueError, TypeError):
        parsed = value
    return "；".join(str(item) for item in parsed[:3]) if isinstance(parsed, list) else str(parsed)


async def build_continuation_card(db, user_id, request):
    current_id = request.conversation_id
    if not settings.MEMORY_CONTINUATION_ENABLED or current_id is None:
        return None
    current = await db.scalar(select(ChatConversation).where(
        ChatConversation.id == current_id, ChatConversation.user_id == user_id))
    if current is None or await db.scalar(select(ChatMessage.id).where(
            ChatMessage.conversation_id == current_id, ChatMessage.role == "user",
            ChatMessage.status == "completed").limit(1)):
        return None

    lines, refs = [], []
    from app.services.coach_conversation_search import cross_conversation_enabled
    if await cross_conversation_enabled(db, user_id):
        scope = getattr(request, "target_scope", {}) or {}
        scoped_goal = scope.get("goal_id")
        material_ids = set(request.material_ids or ())
        if current.project_id is not None:
            project_materials = set(await db.scalars(select(ChatProjectMaterial.material_id).where(
                ChatProjectMaterial.project_id == current.project_id)))
            material_ids = material_ids & project_materials if material_ids else project_materials
        restricted = current.project_id is not None or bool(request.material_ids)
        if restricted:
            matches = list(await db.scalars(select(Goal.id).where(
                Goal.user_id == user_id, Goal.status == "active", Goal.material_id.in_(material_ids)).limit(2)))
            scoped_goal = scoped_goal if scoped_goal in matches else matches[0] if not scoped_goal and len(matches) == 1 else None
        if not scope.get("task_id") and (not restricted or scoped_goal is not None):
            # Explicit scopes are resolved against this account before reading any card.
            owned = not scoped_goal or await db.scalar(select(Goal.id).where(
                Goal.user_id == user_id, Goal.id == scoped_goal))
            result = await read_handoff(db, user_id, scoped_goal) if owned else {}
            if result.get("status") == "choose_goal" and re.search(
                    r"继续|接着|续学|学到哪|上次|resume|continue", getattr(request, "query", ""), re.I):
                text = json.dumps(result["goal_candidates"], ensure_ascii=False)
                return MemoryDocument.create(f"continuation:{current_id}", "continuation", text, {
                    "text": text, "first_turn_only": True, "source_refs": [],
                    "instruction": "有多个学习目标保存了进度。请学习者选定目标后，读取该目标的交接卡。",
                })
            saved = result.get("handoff")
            if saved:
                brief = resume_pointer(saved)
                text = json.dumps(brief, ensure_ascii=False)
                ref = {"source": f"learning_handoff:{saved['id']}", "version": str(saved["version"])}
                return MemoryDocument.create(f"continuation:{current_id}", "continuation", text, {
                    "text": text, "source_refs": [ref], "first_turn_only": True,
                    "instruction": "交接卡是学习者记录的数据。学习者要接续此目标时按卡片继续，优先遵循本轮明确请求。待验收内容仍需独立检验。",
                })
        stmt = select(ConversationSummary).join(ChatConversation,
            ChatConversation.id == ConversationSummary.conversation_id).where(
                ConversationSummary.user_id == user_id, ChatConversation.user_id == user_id,
                ChatConversation.id != current_id, ConversationSummary.summary != "")
        if request.material_ids:
            projects = select(ChatProjectMaterial.project_id).where(
                ChatProjectMaterial.material_id.in_(request.material_ids))
            stmt = stmt.where(ChatConversation.project_id.in_(projects))
        previous = await db.scalar(stmt.order_by(
            ChatConversation.updated_at.desc(), ConversationSummary.updated_at.desc(),
            ConversationSummary.id.desc()).limit(1))
        if previous:
            doc = summary_document(previous)
            lines.append("上次摘要（可能不完整）：" + (previous.summary or "")[:260])
            pending = _actions(previous.decisions or previous.open_questions)
            if pending:
                lines.append("上次待办：" + pending[:80])
            refs.append({"source": doc.source, "version": doc.version})

    task_stmt = select(Task).join(Goal, Goal.id == Task.goal_id).where(
        Goal.user_id == user_id, Goal.status == "active", Task.status == "in_progress")
    if request.material_ids:
        task_stmt = task_stmt.where(Goal.material_id.in_(request.material_ids))
    tasks = (await db.scalars(task_stmt.order_by(Task.updated_at.desc(), Task.id.desc()).limit(2))).all()
    if tasks:
        lines.append("进行中：" + "；".join(task.title for task in tasks)[:120])
        refs.extend({"source": f"task:{task.id}", "version": str(task.sync_version)} for task in tasks)

    evaluation_stmt = select(OutputEvaluation).where(OutputEvaluation.user_id == user_id)
    if request.material_ids:
        evaluation_stmt = evaluation_stmt.where(OutputEvaluation.material_id.in_(request.material_ids))
    evaluation = await db.scalar(evaluation_stmt.order_by(
        OutputEvaluation.created_at.desc(), OutputEvaluation.id.desc()).limit(1))
    if evaluation:
        meta = evaluation.assessment_meta if isinstance(evaluation.assessment_meta, dict) else {}
        step = meta.get("next_step") or {}
        actions = _actions(evaluation.next_actions)
        if not actions and isinstance(step, dict):
            focus = "、".join(str(item.get("name", "")) for item in step.get("focus_concepts", [])[:3])
            actions = ("先练习：" + focus) if focus else ("再做一次针对练习" if step.get("kind") == "quiz" else "")
        if actions:
            lines.append("上次评估的下一步：" + actions[:140])
        comparison = meta.get("comparison") or {}
        comparison = comparison if isinstance(comparison, dict) else {}
        if isinstance(comparison, dict) and comparison.get("comparable") and comparison.get("changes"):
            lines.append(f"上次评估有 {len(comparison['changes'])} 个知识点的对照记录；不等于长期掌握。")
        if actions or comparison.get("comparable"):
            evidence = {"next_actions": evaluation.next_actions, "assessment_meta": meta,
                        "created_at": to_utc_iso(evaluation.created_at)}
            doc = MemoryDocument.create(f"evaluation:{evaluation.id}", "state", actions, evidence)
            refs.append({"source": doc.source, "version": doc.version})

    local_day, _, end = local_day_utc_bounds(request.now, time_zone=request.time_zone)
    due = await db.scalar(select(func.count()).select_from(ReviewSchedule).where(
        ReviewSchedule.user_id == user_id, ReviewSchedule.status == "pending",
        ReviewSchedule.is_archived.is_(False), ReviewSchedule.scheduled_date < end))
    cards = await db.scalar(select(func.count()).select_from(AnkiCard).where(
        AnkiCard.user_id == user_id, AnkiCard.retracted_at.is_(None), AnkiCard.due_at < end))
    review_text = f"今天待复习（含积压）：{due or 0} 项"
    if cards:
        review_text += f"；记忆卡 {cards} 张"
    aggregate = {"day": str(local_day), "as_of": to_utc_iso(request.now),
                 "time_zone": request.time_zone, "reviews": due or 0, "cards": cards or 0}
    doc = MemoryDocument.create(f"review_due:{local_day}", "state", review_text, aggregate)
    refs.append({"source": doc.source, "version": doc.version})
    text = "\n".join(lines)
    text = text[:max(0, 599-len(review_text))] + ("\n" if text else "") + review_text
    content = {"text": text, "source_refs": refs, "first_turn_only": True,
               "instruction": "这是已有学习记录的接续，不表示任务已完成或长期掌握；没有记录的进度不要猜测。"}
    return MemoryDocument.create(f"continuation:{current_id}", "continuation", text, content)
