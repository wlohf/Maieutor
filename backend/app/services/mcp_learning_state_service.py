"""Small deterministic SQL read model for external clients."""
from sqlalchemy import select

from app.models.concept import Concept
from app.models.learner_model import UserConceptState
from app.models.learning_event import LearningEvent
from app.services.learning_handoff_service import read_handoff, resume_pointer
from app.services.learning_snapshot_service import build_learning_snapshot
from app.utils.utc import to_utc_iso


async def get_mcp_learning_state(db, user_id: int) -> dict:
    snapshot = await build_learning_snapshot(db, user_id,
        include_profile=False, include_recent_notes=False, include_memories=False,
        include_understanding=False)
    tasks = snapshot["tasks"]
    focus = next(iter(tasks["today_tasks"] or tasks["upcoming_tasks"] or tasks["unscheduled_tasks"]), None)
    rows = (await db.execute(select(Concept, UserConceptState).join(
        UserConceptState, UserConceptState.concept_id == Concept.id,
    ).where(Concept.user_id == user_id, UserConceptState.user_id == user_id,
        Concept.review_status == "confirmed",
        UserConceptState.last_evidence_at.is_not(None),
    ).order_by(UserConceptState.mastery_estimate, Concept.id).limit(8))).all()
    events = (await db.scalars(select(LearningEvent).where(
        LearningEvent.user_id == user_id,
    ).order_by(LearningEvent.timestamp.desc(), LearningEvent.id.desc()).limit(8))).all()
    resume = await read_handoff(db, user_id)
    if resume["handoff"]:
        resume["handoff"] = resume_pointer(resume["handoff"])
    from app.services.anchor_case_service import build_anchor_case_hot_card

    anchor_card = await build_anchor_case_hot_card(db, user_id=user_id)
    return {
        "teaching_resume": resume, "generated_at": snapshot["generated_at"], "time_zone": snapshot["time_zone"],
        "current_focus": focus,
        "active_anchor_case": anchor_card,
        "recent_topics": [],  # No canonical topic list; do not invent a summary.
        "weak_concepts": [{"concept_id": concept.id, "name": concept.name,
            "mastery_estimate": state.mastery_estimate, "confidence": state.confidence,
            "source": f"learner_state:{concept.id}"} for concept, state in rows],
        "due_reviews": snapshot["review"]["due_review_items"],
        "due_review_count": snapshot["review"]["due_review_count"],
        "active_goals": tasks["active_goals"],
        "recent_learning_signals": [{"id": event.id, "event_type": event.event_type,
            "timestamp": to_utc_iso(event.timestamp), "source": f"learning_event:{event.id}"}
            for event in events],
    }
