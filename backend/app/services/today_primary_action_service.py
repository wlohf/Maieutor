"""Phase 4 T4.2: Unified single-primary-action arbitration for the Today cockpit.

Strict priority order (always returns exactly ONE primary action + 1 auto-generated handoff line):
  1. ``due_retest``      — Due lineage + variant retest (OutcomeRetest / ReviewSchedule / AnkiCard)
  2. ``continue_chapter`` — Resume last unfinished chapter (using ChapterLearningState stop point)
  3. ``next_roadmap_step`` — Start next chapter from AI dynamic roadmap or active Goal task
  4. ``first_material``  — Clean onboarding fallback when the learner has no materials yet
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from sqlalchemy import desc, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.anki import AnkiCard
from app.models.chat import ChatConversation, ChatMessage
from app.models.goal import Goal, Task
from app.models.material import Chapter, ChapterLearningState, Material
from app.models.outcome import OutcomeRetest
from app.models.question import Question, ReviewSchedule, WrongQuestion
from app.services.outcome_service import retest_readiness
from app.services.user_today import user_today
from app.utils.utc import to_utc_iso, utc_now_db


async def _find_due_retest_action(
    db: AsyncSession,
    user_id: int,
    *,
    now: datetime,
) -> tuple[dict[str, Any] | None, dict[str, int]]:
    today_date = await user_today(db, user_id, now=now)

    # 1a. OutcomeRetest due & ready
    ready_retests: list[OutcomeRetest] = []
    retest_rows = list(
        (
            await db.scalars(
                select(OutcomeRetest)
                .join(Goal, Goal.id == OutcomeRetest.goal_id)
                .where(
                    OutcomeRetest.user_id == user_id,
                    Goal.user_id == user_id,
                    Goal.status == "active",
                    OutcomeRetest.status.in_(("scheduled", "needs_question")),
                    OutcomeRetest.due_date <= today_date,
                )
                .order_by(OutcomeRetest.due_date.asc(), OutcomeRetest.id.asc())
                .limit(10)
            )
        ).all()
    )
    for row in retest_rows:
        readiness = await retest_readiness(db, row, today=today_date)
        if readiness.get("ready"):
            ready_retests.append(row)

    # 1b. Due ReviewSchedule items (excluding skipped/archived and retracted wrong questions)
    sched_rows = list(
        (
            await db.scalars(
                select(ReviewSchedule)
                .where(
                    ReviewSchedule.user_id == user_id,
                    ReviewSchedule.is_archived.is_(False),
                    ReviewSchedule.status == "pending",
                    ReviewSchedule.scheduled_date <= now,
                )
                .order_by(ReviewSchedule.scheduled_date.asc(), ReviewSchedule.id.asc())
                .limit(20)
            )
        ).all()
    )
    valid_reviews: list[tuple[ReviewSchedule, str, int | None]] = []
    for sched in sched_rows:
        if sched.item_type == "question":
            wq = await db.scalar(
                select(WrongQuestion).where(
                    WrongQuestion.id == sched.item_id,
                    WrongQuestion.user_id == user_id,
                    WrongQuestion.retracted_at.is_(None),
                )
            )
            if wq is None:
                continue
            q = await db.scalar(select(Question).where(Question.id == wq.question_id))
            topic = (
                (wq.knowledge_point or "").strip()
                or ((q.content or "").strip()[:36] if q else "")
                or "错题知识点"
            )
            valid_reviews.append((sched, topic, q.chapter_id if q else None))
        elif sched.item_type == "chapter":
            ch = await db.scalar(
                select(Chapter)
                .join(Material, Chapter.material_id == Material.id)
                .where(Chapter.id == sched.item_id, Material.user_id == user_id)
            )
            if ch is None:
                continue
            valid_reviews.append((sched, ch.title[:48], int(ch.id)))

    # 1c. Active due Anki cards (not retracted)
    due_anki_count = int(
        await db.scalar(
            select(func.count(AnkiCard.id)).where(
                AnkiCard.user_id == user_id,
                AnkiCard.retracted_at.is_(None),
                AnkiCard.due_at <= now,
            )
        )
        or 0
    )

    counts = {
        "due_retests": len(ready_retests),
        "due_reviews": len(valid_reviews),
        "due_anki": due_anki_count,
        "total_due": len(ready_retests) + len(valid_reviews) + due_anki_count,
    }

    if valid_reviews:
        top_sched, top_topic, top_chapter_id = valid_reviews[0]
        handoff_line = f"「{top_topic}」已到复测窗口，先梳理上下游脉络，再做一道换情境变式题验证是否已独立掌握。"
        if top_chapter_id is not None:
            state = await db.scalar(
                select(ChapterLearningState).where(
                    ChapterLearningState.user_id == user_id,
                    ChapterLearningState.chapter_id == top_chapter_id,
                )
            )
            if state and state.current_stop_point:
                handoff_line = f"上次停在「{state.current_stop_point[:80]}」；今天已到期，做一道换情境变式题确认是否已独立掌握。"
        extra_count = len(valid_reviews) + len(ready_retests)
        title = (
            f"完成「{top_topic[:28]}」等 {extra_count} 项到期变式复测"
            if extra_count > 1
            else f"完成「{top_topic[:32]}」脉络+变式复测"
        )
        return (
            {
                "kind": "due_retest",
                "badge": "到期脉络复测",
                "title": title,
                "handoff": handoff_line,
                "cta": "用 3 分钟完成复测",
                "route": "/review?start=1",
                "estimated_minutes": 3,
                "meta": {
                    "task_id": int(top_sched.id),
                    "item_type": top_sched.item_type,
                    "chapter_id": top_chapter_id,
                    "due_count": extra_count,
                },
            },
            counts,
        )

    if ready_retests:
        top_retest = ready_retests[0]
        task = await db.get(Task, top_retest.task_id)
        topic = (task.title if task else "") or "核心知识点"
        return (
            {
                "kind": "due_retest",
                "badge": "到期独立复测",
                "title": f"完成「{topic[:32]}」延迟独立复测",
                "handoff": f"上次练习「{topic[:40]}」留待 48 小时后独立验证，今天直接做一道没见过的新题。",
                "cta": "用 3 分钟完成复测",
                "route": f"/roadmap?goal_id={top_retest.goal_id}",
                "estimated_minutes": 3,
                "meta": {"retest_id": int(top_retest.id), "goal_id": int(top_retest.goal_id)},
            },
            counts,
        )

    if due_anki_count > 0:
        first_card = await db.scalar(
            select(AnkiCard)
            .where(
                AnkiCard.user_id == user_id,
                AnkiCard.retracted_at.is_(None),
                AnkiCard.due_at <= now,
            )
            .order_by(AnkiCard.due_at.asc(), AnkiCard.id.asc())
            .limit(1)
        )
        topic = (first_card.front[:32] if first_card else "记忆卡")
        return (
            {
                "kind": "due_retest",
                "badge": "到期记忆复测",
                "title": f"复习「{topic}」等 {due_anki_count} 张到期卡片",
                "handoff": "这些是你之前亲口确认或对话沉淀的易错对比点，花 3 分钟趁热巩固一遍。",
                "cta": "用 3 分钟完成复测",
                "route": "/anki",
                "estimated_minutes": 3,
                "meta": {"due_anki": due_anki_count},
            },
            counts,
        )

    return None, counts


async def _find_continue_chapter_action(
    db: AsyncSession,
    user_id: int,
) -> dict[str, Any] | None:
    # 2a. Most recently updated ChapterLearningState (auto-maintained by Phase 3 settlement & handoff)
    state_row = (
        await db.execute(
            select(ChapterLearningState, Chapter, Material)
            .join(Chapter, Chapter.id == ChapterLearningState.chapter_id)
            .join(Material, Material.id == Chapter.material_id)
            .where(
                ChapterLearningState.user_id == user_id,
                Material.user_id == user_id,
            )
            .order_by(desc(ChapterLearningState.updated_at), desc(ChapterLearningState.id))
            .limit(1)
        )
    ).first()

    if state_row is not None:
        state, chapter, material = state_row
        stop_point = (state.current_stop_point or "").strip()
        confusions = state.unresolved_confusions if isinstance(state.unresolved_confusions, list) else []
        first_confusion = (
            str(confusions[0].get("topic") or "").strip()
            if confusions and isinstance(confusions[0], dict)
            else ""
        )
        pending_checks = state.pending_checks if isinstance(state.pending_checks, list) else []
        if stop_point:
            handoff = f"上次学到：{stop_point[:120]}"
        elif first_confusion:
            handoff = f"上次留下一个未解疑惑「{first_confusion[:60]}」，点进去直接接着厘清。"
        elif pending_checks:
            handoff = f"上次刚学完核心概念，今天从验证「{str(pending_checks[0])[:60]}」开始。"
        else:
            handoff = f"自动衔接你在《{material.title[:24]}》的最近进度，无需重新交代背景。"

        conv_id = state.last_conversation_id
        if conv_id is not None:
            conv_ok = await db.scalar(
                select(ChatConversation.id).where(
                    ChatConversation.id == conv_id,
                    ChatConversation.user_id == user_id,
                    ChatConversation.is_archived.is_(False),
                )
            )
            if conv_ok is None:
                conv_id = None

        route = (
            f"/conversations/{int(conv_id)}"
            if conv_id is not None
            else f"/?material_id={int(material.id)}&chapter_id={int(chapter.id)}"
        )
        return {
            "kind": "continue_chapter",
            "badge": "继续上次章节",
            "title": f"接着学《{material.title[:18]}》· {chapter.title[:28]}",
            "handoff": handoff,
            "cta": f"接着学「{chapter.title[:16]}」",
            "route": route,
            "estimated_minutes": 10,
            "meta": {
                "material_id": int(material.id),
                "chapter_id": int(chapter.id),
                "conversation_id": int(conv_id) if conv_id else None,
                "updated_at": to_utc_iso(state.updated_at) if state.updated_at else None,
            },
        }

    # 2b. Fallback to most recent active chapter-bound conversation
    conv_row = (
        await db.execute(
            select(ChatConversation, Chapter, Material)
            .join(Chapter, Chapter.id == ChatConversation.chapter_id)
            .join(Material, Material.id == Chapter.material_id)
            .where(
                ChatConversation.user_id == user_id,
                ChatConversation.is_archived.is_(False),
                ChatConversation.chapter_id.is_not(None),
                Material.user_id == user_id,
            )
            .order_by(desc(ChatConversation.updated_at), desc(ChatConversation.id))
            .limit(1)
        )
    ).first()
    if conv_row is not None:
        conv, chapter, material = conv_row
        last_user = await db.scalar(
            select(ChatMessage.content)
            .where(
                ChatMessage.conversation_id == conv.id,
                ChatMessage.role == "user",
                ChatMessage.status.in_(("completed", "interrupted")),
            )
            .order_by(desc(ChatMessage.id))
            .limit(1)
        )
        snippet = re.sub(r"\s+", " ", (last_user or "").strip())[:80]
        handoff = (
            f"上次讨论到：「{snippet}」，点进去无缝接着往下学。"
            if snippet
            else f"回到《{material.title[:24]}》的「{chapter.title[:24]}」，自动衔接上下文。"
        )
        return {
            "kind": "continue_chapter",
            "badge": "继续上次章节",
            "title": f"接着学《{material.title[:18]}》· {chapter.title[:28]}",
            "handoff": handoff,
            "cta": f"接着学「{chapter.title[:16]}」",
            "route": f"/conversations/{int(conv.id)}",
            "estimated_minutes": 10,
            "meta": {
                "material_id": int(material.id),
                "chapter_id": int(chapter.id),
                "conversation_id": int(conv.id),
            },
        }
    return None


async def _find_next_roadmap_action(
    db: AsyncSession,
    user_id: int,
) -> dict[str, Any] | None:
    # 3a. AI dynamic roadmap steps from materials (Phase 2 T2.2)
    materials = list(
        (
            await db.scalars(
                select(Material)
                .where(Material.user_id == user_id, Material.dynamic_roadmap_json.is_not(None))
                .order_by(desc(Material.updated_at), desc(Material.id))
                .limit(5)
            )
        ).all()
    )
    for mat in materials:
        try:
            route_data = json.loads(mat.dynamic_roadmap_json or "{}")
            steps = route_data.get("steps") if isinstance(route_data, dict) else None
            if not isinstance(steps, list) or not steps:
                continue
        except (TypeError, ValueError):
            continue
        chapters = list(
            (
                await db.scalars(
                    select(Chapter).where(Chapter.material_id == mat.id)
                )
            ).all()
        )
        ch_by_id = {int(c.id): c for c in chapters}
        started_ids = set(
            (
                await db.scalars(
                    select(ChapterLearningState.chapter_id).where(
                        ChapterLearningState.user_id == user_id,
                        ChapterLearningState.chapter_id.in_(list(ch_by_id.keys()) or [-1]),
                    )
                )
            ).all()
        )
        chosen_step = None
        for step in steps:
            if not isinstance(step, dict):
                continue
            cid = step.get("chapter_id")
            if isinstance(cid, int) and cid in ch_by_id and cid not in started_ids:
                chosen_step = (step, ch_by_id[cid])
                break
        if chosen_step is None:
            first_step = next(
                (
                    (s, ch_by_id[s["chapter_id"]])
                    for s in steps
                    if isinstance(s, dict) and isinstance(s.get("chapter_id"), int) and s["chapter_id"] in ch_by_id
                ),
                None,
            )
            chosen_step = first_step
        if chosen_step is not None:
            step, chapter = chosen_step
            reason = str(step.get("reason") or "").strip()
            handoff = (
                f"AI 路线建议先攻克这一节：{reason[:110]}"
                if reason
                else f"按《{mat.title[:22]}》的 AI 推荐顺序，今天直接从「{chapter.title[:26]}」的第一题开始。"
            )
            return {
                "kind": "next_roadmap_step",
                "badge": "AI 路线下一节",
                "title": f"开始《{mat.title[:18]}》· {chapter.title[:28]}",
                "handoff": handoff,
                "cta": "开始学这一节",
                "route": f"/?material_id={int(mat.id)}&chapter_id={int(chapter.id)}",
                "estimated_minutes": 10,
                "meta": {
                    "material_id": int(mat.id),
                    "chapter_id": int(chapter.id),
                },
            }

    # 3b. Active goal's next pending task
    next_task_row = (
        await db.execute(
            select(Task, Goal)
            .join(Goal, Goal.id == Task.goal_id)
            .where(
                Goal.user_id == user_id,
                Goal.status == "active",
                Task.status.in_(("pending", "in_progress")),
            )
            .order_by(Task.planned_date.asc().nullslast(), Task.id.asc())
            .limit(1)
        )
    ).first()
    if next_task_row is not None:
        task, goal = next_task_row
        if task.chapter_id and goal.material_id:
            route = f"/?material_id={int(goal.material_id)}&chapter_id={int(task.chapter_id)}"
        else:
            route = f"/roadmap?goal_id={int(goal.id)}"
        return {
            "kind": "next_roadmap_step",
            "badge": "路线下一节",
            "title": task.title[:48],
            "handoff": (task.description or "").strip()[:110] or f"属于学习目标「{goal.title[:24]}」，点一下直接开始。",
            "cta": "开始这一节",
            "route": route,
            "estimated_minutes": int(task.estimated_minutes or 15),
            "meta": {"goal_id": int(goal.id), "task_id": int(task.id), "chapter_id": task.chapter_id},
        }

    # 3c. Any uploaded material with at least one chapter
    any_ch_row = (
        await db.execute(
            select(Chapter, Material)
            .join(Material, Material.id == Chapter.material_id)
            .where(Material.user_id == user_id)
            .order_by(desc(Material.updated_at), Chapter.order_index.asc(), Chapter.id.asc())
            .limit(1)
        )
    ).first()
    if any_ch_row is not None:
        chapter, mat = any_ch_row
        return {
            "kind": "next_roadmap_step",
            "badge": "开始新章节",
            "title": f"开始《{mat.title[:18]}》· {chapter.title[:28]}",
            "handoff": "系统已按章拆好内容，点进去可直接从头学或做 3 分钟摸底测漏。",
            "cta": "开始学这一节",
            "route": f"/?material_id={int(mat.id)}&chapter_id={int(chapter.id)}",
            "estimated_minutes": 10,
            "meta": {"material_id": int(mat.id), "chapter_id": int(chapter.id)},
        }

    return None


async def resolve_today_primary_action(
    db: AsyncSession,
    user_id: int,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Arbitrate strictly ONE primary action for today: due_retest > continue_chapter > next_roadmap_step > first_material."""
    current_now = now or utc_now_db()

    due_action, counts = await _find_due_retest_action(db, user_id, now=current_now)
    if due_action is not None:
        return {"primary_action": due_action, "counts": counts}

    continue_action = await _find_continue_chapter_action(db, user_id)
    if continue_action is not None:
        return {"primary_action": continue_action, "counts": counts}

    roadmap_action = await _find_next_roadmap_action(db, user_id)
    if roadmap_action is not None:
        return {"primary_action": roadmap_action, "counts": counts}

    # Fallback to AI-generated daily study handoff so Today Hero and Daily Handoff stay aligned
    try:
        from app.services.learning_handoff_service import read_cached_daily_handoff_summary

        cached_handoff = await read_cached_daily_handoff_summary(db, user_id)
        if cached_handoff and isinstance(cached_handoff.get("handoff"), dict):
            h = cached_handoff["handoff"]
            lesson = str(h.get("next_lesson") or "").strip()
            step = str(h.get("next_step") or "").strip()
            if lesson and step:
                return {
                    "primary_action": {
                        "kind": "continue_chapter",
                        "badge": "AI 续学交接",
                        "title": f"继续推进「{lesson[:28]}」",
                        "handoff": step[:160],
                        "cta": "直接接着学",
                        "route": str(cached_handoff.get("continue_route") or "/"),
                        "estimated_minutes": 10,
                        "meta": {"handoff_date": cached_handoff.get("study_date")},
                    },
                    "counts": counts,
                }
    except Exception:
        pass

    return {
        "primary_action": {
            "kind": "first_material",
            "badge": "快速开始",
            "title": "导入第一份想学的资料",
            "handoff": "上传 PDF、Markdown 或贴一段笔记，系统自动拆章并直接带你进入第一题。",
            "cta": "导入资料开始学",
            "route": "/materials",
            "estimated_minutes": 3,
            "meta": {},
        },
        "counts": counts,
    }
