"""Read-only preparation for a pause in an interactive coach lesson."""
from __future__ import annotations

import re
from zoneinfo import ZoneInfo

from sqlalchemy import select

from app.config import settings
from app.models.chat import ChatConversation, ChatMessage
from app.models.learning_event import LearningEvent
from app.services.classroom_interleaving_service import (
    compute_unit_teaching_budget, select_natural_interleave_candidate,
)
from app.services.study_session_service import evaluate_focus_protection
from app.utils.utc import to_db_utc, to_utc


_NON_PROSE = re.compile(
    r"```[\s\S]*?(?:```|\Z)|~~~[\s\S]*?(?:~~~|\Z)|`[^`\n]+`|\$\$[\s\S]*?\$\$|\$[^$\n]+\$"
    r"|https?://[^\s<>）)。，！？]+|^\s*>[^\n]*", re.MULTILINE,
)
_ANSWER_REQUEST = re.compile(
    r"(?:^|[，,：:])\s*(?:现在|接下来|最后|不妨)?(?:请你?|你来|你先|试着|试试看|自己|轮到你)\s*"
    r"(?:再|先|用[^，。！？\n]{1,16})?(?:说说|想想|回答|解释|给出|判断|选择|选出|算一算|算出|试试|写出|描述|举例|填入|比较|预测|推导|完成)"
    r"|(?:你觉得|你认为|你会怎么|换作你|轮到你了|说说你的|想一想|猜一猜)"
    r"|\b(?:your turn|what do you think|(?:please |can you |could you |try to )"
    r"(?:tell|give|explain|choose|predict|answer|solve|describe|compare|write))\b", re.I,
)


def reply_requests_answer(reply: str) -> bool:
    """Reserve one learner response, ignoring punctuation in markup and answered setup questions."""
    prose = _NON_PROSE.sub(" ", reply).strip(" \t\n*_~")
    if not prose:
        return True  # Code alone is not a natural pause.
    sentences = [s.strip() for s in re.split(r"(?<=[。！？!?])|(?<=\.)\s+|\n+", prose) if s.strip()]
    for sentence in sentences[-2:]:
        if _ANSWER_REQUEST.search(sentence):
            return True
    if re.search(r"[?？][\s*_'\"”’）)】]*$", prose):
        return True
    if len(sentences) > 1 and sentences[-2].endswith(("?", "？")):
        return bool(re.search(r"你|\byou\b|选哪|哪一个|是多少|怎么做|如何判断", sentences[-2], re.I)
                    and not re.match(r"(?:因为|答案|所以|这是|也就是说|例如|because\b|the answer\b)", sentences[-1], re.I))
    return False


async def prepare_lesson_pause(db, uid, conversation_id, snapshot, intent, *, now, zone, protection_checked):
    move = snapshot["teaching_move"]
    concept = move["concept_id"]
    step = snapshot["recommended_next_step"]["kind"]
    if (not isinstance(concept, int) or intent.intent not in ("resume", "explicit_topic", "seek_advice")
            or intent.no_quiz or intent.skip_review_today or intent.direct_style or intent.tired
            or not intent.allow_questions or intent.is_translation_or_quote
            or step in ("pause", "micro_action", "take_retest", "complete_remediation", "repair_concept",
                        "review_failed_retest", "select_retest_question", "choose_goal")
            or move["move"] in ("independent_check", "answer_directly", "short_example")
            or re.search(r"推导|证明|查词|翻译|直接回答|不要打断|出题|做题|[?？]", intent.raw_text)):
        return None
    if not protection_checked:
        focus = await evaluate_focus_protection(db, uid, now=now, conversation_id=conversation_id)
        if focus["protected"]:
            return None
    chapter = (await db.execute(select(ChatConversation.chapter_id).where(
        ChatConversation.user_id == uid, ChatConversation.id == conversation_id,
        ChatConversation.is_archived.is_(False), ChatConversation.project_id.is_(None),
    ))).first()
    if chapter is None:
        return None
    local = to_utc(now).astimezone(ZoneInfo(zone))
    start = to_db_utc(local.replace(hour=0, minute=0, second=0, microsecond=0))
    unit = f"{local.date()}:{conversation_id}:{chapter.chapter_id or 0}:{concept}"
    events = (await db.execute(select(LearningEvent.event_type, LearningEvent.event_data).where(
        LearningEvent.user_id == uid, LearningEvent.timestamp.between(start, now),
        LearningEvent.event_type.in_(("classroom.interleave.attached", "practice.answered", "teaching.execution.receipt")),
        LearningEvent.event_data["conversation_id"].as_integer() == conversation_id,
    ).order_by(LearningEvent.id.desc()).limit(100))).all()
    answered, attached, points = set(), False, set()
    for kind, data in events:
        if kind == "classroom.interleave.attached" and data.get("unit_id") == unit:
            attached = True
        elif kind == "practice.answered" and not data.get("revoked") and data.get("concept_id"):
            answered.add(data["concept_id"])
        elif data.get("question_displayed") and data.get("capability_id") == concept:
            points.add(data.get("turn_id"))
    budget = compute_unit_teaching_budget(
        unit_deep_points=len(points), consecutive_stalls=move.get("consecutive_contradictions", 0),
        has_current_unit_output=concept in answered, has_prior_foundation=move.get("evidence_tier") == "L2",
        pretest_used=bool(points),
    )
    if not budget["allow_followup_question"] or attached:
        move["questions"] = 0
        if budget["stall_recovery_required"]:
            move["recovery_sequence"] = list(budget["recovery_sequence"])
        return None
    if not settings.CHAT_QUESTION_SETS_ENABLED or not budget["allow_interleave"]:
        return None
    previous = await db.scalar(select(ChatMessage.id).where(
        ChatMessage.conversation_id == conversation_id, ChatMessage.role == "assistant",
        ChatMessage.status == "completed", ChatMessage.created_at >= start).limit(1))
    if previous and intent.intent != "resume":
        return None
    timing = "natural_pause" if previous else "opening"
    minutes = (snapshot.get("lesson_plan") or {}).get("estimated_minutes", intent.available_minutes)
    candidate = await select_natural_interleave_candidate(
        db, uid, scope_goal_id=(snapshot.get("goal_summary") or {}).get("id"),
        current_concept_ids=[concept], related_chapter_ids=[chapter.chapter_id] if chapter.chapter_id else [],
        current_unit_answered_concept_ids=answered, remaining_minutes=minutes, now=now, timing=timing, tz_name=zone,
    )
    if not candidate or not candidate["fits_remaining_window"]:
        return None
    move["questions"] = 0
    move["followup"] = "本轮由题卡承接回忆，讲解到自然停顿即可，不另出题。"
    return {"candidate": candidate, "unit_id": unit, "timing": timing}
