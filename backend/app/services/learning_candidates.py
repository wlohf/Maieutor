"""Read-only, owner-scoped alternatives for the shared focus decision."""
from __future__ import annotations

from sqlalchemy import and_, func, or_, select

from app.models.anki import AnkiCard
from app.models.chat import ChatConversation
from app.models.material import Chapter, ChapterLearningState, Material
from app.models.question import Question, ReviewSchedule, WrongQuestion
from app.services.project_folder_service import material_matches_folder
from app.services.review_due_count import due_reviews_where
from app.services.review_equivalence import due_group
from app.utils.error_safety import redact_sensitive_text


async def goal_material_ids(db, uid, goal) -> list[int]:
    """An empty goal has no candidates. Only account-wide callers pass None."""
    if goal.material_id is not None:
        return [goal.material_id]
    if not goal.folder_path:
        return []
    rows = await db.execute(select(Material.id, Material.title).where(Material.user_id == uid))
    return [mid for mid, title in rows if material_matches_folder(title, goal.folder_path)]


def _due_reviews(uid, now, material_ids):
    review = ReviewSchedule
    wq = WrongQuestion
    chapter_id = func.coalesce(Question.chapter_id, Chapter.id)
    valid = (select(review.id, review.item_type, review.scheduled_date, chapter_id.label("chapter_id"),
                    Chapter.title, wq.knowledge_point, Question.content, Material.id.label("material_id"), wq.concept_id)
             .select_from(review)
             .outerjoin(wq, and_(review.item_type == "question", wq.id == review.item_id,
                                 wq.user_id == uid, wq.retracted_at.is_(None)))
             .outerjoin(Question, and_(Question.id == wq.question_id, Question.user_id == uid))
             .join(Chapter, or_(and_(review.item_type == "chapter", Chapter.id == review.item_id),
                                Chapter.id == Question.chapter_id))
             .join(Material, Material.id == Chapter.material_id)
             .where(*due_reviews_where(uid, now), Material.user_id == uid))
    return valid if material_ids is None else valid.where(Material.id.in_(material_ids))


async def count_goal_reviews(db, uid, now, goal) -> int:
    """Explicit-topic context needs just the count, not question or card text."""
    materials = await goal_material_ids(db, uid, goal)
    if not materials:
        return 0
    return await db.scalar(_due_reviews(uid, now, materials).with_only_columns(func.count()))


async def due_candidate(db, uid, now, material_ids=None):
    """Filter before ranking or counting. Old retractions cannot hide a live row."""
    if material_ids is not None and not material_ids:
        return None, {"due_reviews": 0, "due_anki": 0, "due_retests": 0}
    valid = _due_reviews(uid, now, material_ids)
    cards = (select(AnkiCard.id, AnkiCard.front, AnkiCard.due_at, AnkiCard.concept_id,
                    Material.id.label("material_id"))
             .outerjoin(Chapter, Chapter.id == AnkiCard.chapter_id)
             .outerjoin(Material, Material.id == Chapter.material_id)
             .where(AnkiCard.user_id == uid, AnkiCard.retracted_at.is_(None), AnkiCard.due_at <= now,
                    or_(AnkiCard.chapter_id.is_(None), Material.user_id == uid)))
    if material_ids is not None:
        cards = cards.where(Material.id.in_(material_ids))
    first = (await db.execute(valid.add_columns(func.count().over().label("total"))
                             .order_by(ReviewSchedule.scheduled_date, ReviewSchedule.id).limit(1))).first()
    card = (await db.execute(cards.add_columns(func.count().over().label("total"))
                            .order_by(AnkiCard.due_at, AnkiCard.id).limit(1))).first()
    counts = {"due_reviews": first.total if first else 0, "due_anki": card.total if card else 0, "due_retests": 0}
    if card and (not first or card.due_at < first.scheduled_date):
        topic = redact_sensitive_text(card.front, max_chars=32, fallback="记忆卡")
        return {"kind": "review_due", "card_id": card.id, "title": f"复习「{topic}」",
                "concept_id": card.concept_id, "material_id": card.material_id,
                "label": "复习这张卡", "reason": "先试着回忆，再对照答案。", "evidence_label": "到期记忆卡",
                "route": f"/anki?start=1&card_id={card.id}",
                **await due_group(db, uid, now, card.material_id, card.concept_id, card_id=card.id)}, counts
    if first:
        topic = redact_sensitive_text(first.knowledge_point or first.content or first.title, max_chars=32, fallback="本节内容")
        stop = await db.scalar(select(ChapterLearningState.current_stop_point).where(
            ChapterLearningState.user_id == uid, ChapterLearningState.chapter_id == first.chapter_id))
        why = f"上次停在「{redact_sensitive_text(stop, max_chars=80)}」。" if stop else ""
        return {"kind": "review_due", "review_id": first.id, "chapter_id": first.chapter_id,
                "concept_id": first.concept_id, "material_id": first.material_id,
                "title": f"复习「{topic}」", "label": "用 3 分钟完成复测", "evidence_label": "到期复习",
                "reason": why + "先回想知识脉络，再试一道换情境练习。",
                "route": f"/review?start=1&task_id={first.id}",
                **await due_group(db, uid, now, first.material_id, first.concept_id, review_id=first.id)}, counts
    return None, counts


async def chapter_candidate(db, uid, material_ids=None, *, newer_than=None):
    """Prefer the last valid stop, then an active discussion or an unstarted roadmap chapter."""
    if material_ids is not None and not material_ids:
        return None
    state = ChapterLearningState
    conv = ChatConversation
    owned = [Material.user_id == uid]
    if material_ids is not None:
        owned.append(Material.id.in_(material_ids))
    current = (await db.execute(select(state, Chapter.title, Material.id, Material.title)
        .join(Chapter, Chapter.id == state.chapter_id).join(Material, Material.id == Chapter.material_id)
        .where(*owned, state.user_id == uid,
               *([state.updated_at > newer_than] if newer_than is not None else []),
               or_(state.last_conversation_id.is_(None),
            select(conv.id).where(conv.user_id == uid, conv.is_archived.is_(False),
                conv.id == state.last_conversation_id, conv.chapter_id == state.chapter_id).exists()))
        .order_by(state.updated_at.desc(), state.id.desc()).limit(1))).first()
    if current:
        checkpoint, title, mid, material = current
        cid, conversation = checkpoint.chapter_id, checkpoint.last_conversation_id
        stop = checkpoint.current_stop_point
        if not stop and checkpoint.unresolved_confusions:
            item = checkpoint.unresolved_confusions[0]
            stop = item.get("topic") if isinstance(item, dict) else str(item)
        if not stop and checkpoint.pending_checks:
            stop = str(checkpoint.pending_checks[0])
        reason = f"上次学到：{stop}" if stop else f"接着《{material}》的进度往下学。"
    elif newer_than is not None:
        # The caller already has a verified conversation. A pin, a rename or
        # merely importing another book does not constitute a newer stop.
        return None
    else:
        chat = (await db.execute(select(conv.id, Chapter.id, Chapter.title, Material.id)
            .join(Chapter, Chapter.id == conv.chapter_id).join(Material, Material.id == Chapter.material_id)
            .where(*owned, conv.user_id == uid, conv.is_archived.is_(False))
            .order_by(conv.updated_at.desc(), conv.id.desc()).limit(1))).first()
        if not chat:
            return await _new_chapter(db, uid, owned)
        conversation, cid, title, mid = chat
        reason = f"继续上次关于「{title}」的讨论。"
    return {"kind": "continue_chapter", "chapter_id": cid, "material_id": mid, "conversation_id": conversation,
            "title": f"接着学「{title[:32]}」", "reason": redact_sensitive_text(reason, max_chars=130),
            "route": f"/conversations/{conversation}" if conversation else f"/?material_id={mid}&chapter_id={cid}",
            "label": "继续学习", "evidence_label": "继续上次章节"}


async def _new_chapter(db, uid, owned):
    from app.services.chapter_prep_service import resolve_first_lesson_entry

    materials = await db.scalars(select(Material.id).where(
        *owned, or_(Material.content.is_not(None), Material.outline_status == "scanned", Material.content_status == "failed",
                    select(Chapter.id).where(Chapter.material_id == Material.id).exists()),
    # When looking for a new lesson, a personal draft must not displace its
    # reference textbook. Explicit chapters and existing stops took priority above.
    ).order_by(Material.dynamic_roadmap_json.is_(None), Material.doc_role == "notes",
               Material.updated_at.desc(), Material.id.desc()))
    recovery = None
    for mid in materials:
        entry = await resolve_first_lesson_entry(db, mid, user_id=uid, progress_checked=True)
        if entry["action"] is None:
            recovery = recovery or mid
            continue
        cid, title = entry["chapter_id"], entry["chapter_title"]
        reason = entry.get("roadmap_reason") or entry["action"]["prompt_preview"]
        return {"kind": "next_roadmap_step", "chapter_id": cid, "material_id": mid,
                "title": f"开始学习「{title[:32]}」", "reason": redact_sensitive_text(reason, max_chars=130),
                "route": f"/?material_id={mid}&chapter_id={cid}" if cid else entry["action"]["route"],
                "label": "开始学这一节", "evidence_label": "路线下一节" if entry.get("roadmap_reason") else "资料首课"}
    if recovery:
        return {"kind": "clarify_goal", "material_id": recovery, "title": "选一段可读原文开始",
                "reason": "暂未找到可读正文，可以识别扫描页、选择原文或直接提问。",
                "route": f"/materials?id={recovery}", "label": "打开资料", "evidence_label": "资料待识别"}
    return None
