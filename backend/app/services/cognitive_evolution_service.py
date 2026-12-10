"""PostgreSQL-native temporal cognitive evolution timeline for Coach & memory recall.

Replaces external Graphiti temporal projections by querying canonical SQL tables:
- `memory_declarations`: temporal fact transitions (`superseded` -> `confirmed`)
- `conversation_summaries`: digested Coach breakthroughs, confusions & misconceptions
- `user_concept_state` + `concepts`: recent mastery updates and weak/mastered shifts
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.concept import Concept
from app.models.learner_model import UserConceptState
from app.models.memory import ConversationSummary, MemoryDeclaration
from app.utils.utc import to_utc_iso


def _parse_json_list(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(x).strip() for x in parsed if str(x).strip()]
    except (TypeError, ValueError, json.JSONDecodeError):
        pass
    return []


async def build_cognitive_evolution_timeline(
    db: AsyncSession,
    *,
    user_id: int,
    query: str = "",
    limit: int = 8,
) -> dict[str, Any]:
    """Assemble a concise, auditable timeline of how the learner's knowledge evolved."""
    uid = int(user_id)
    cap = max(1, min(int(limit), 20))
    q = str(query or "").strip().lower()

    # 1) Temporal fact transitions in `memory_declarations` (superseded -> newer confirmed)
    decl_rows = list(
        (
            await db.scalars(
                select(MemoryDeclaration)
                .where(
                    MemoryDeclaration.user_id == uid,
                    MemoryDeclaration.review_status.in_(("confirmed", "superseded", "expired")),
                )
                .order_by(MemoryDeclaration.observed_at.desc(), MemoryDeclaration.id.desc())
                .limit(120)
            )
        ).all()
    )
    by_id = {int(r.id): r for r in decl_rows}
    transitions: list[dict[str, Any]] = []
    for newer in decl_rows:
        if newer.supersedes_id:
            older = by_id.get(int(newer.supersedes_id))
            if older is None:
                continue
            item = {
                "fact_key": str(newer.fact_key or older.fact_key or ""),
                "category": str(newer.predicate or older.predicate or ""),
                "from_value": str(older.value or "")[:180],
                "to_value": str(newer.value or "")[:180],
                "changed_at": to_utc_iso(newer.valid_from or older.valid_to or newer.observed_at),
            }
            if q and q not in (
                f"{item['fact_key']} {item['from_value']} {item['to_value']}".lower()
            ):
                continue
            transitions.append(item)
            if len(transitions) >= cap:
                break

    # 2) Recent digested Coach cognitive milestones (confusions / misconceptions / breakthroughs)
    summaries = list(
        (
            await db.scalars(
                select(ConversationSummary)
                .where(ConversationSummary.user_id == uid)
                .order_by(ConversationSummary.updated_at.desc(), ConversationSummary.id.desc())
                .limit(30)
            )
        ).all()
    )
    coach_milestones: list[dict[str, Any]] = []
    for row in summaries:
        topics = _parse_json_list(row.topics)[:4]
        confusions = _parse_json_list(row.confusions)[:3]
        misconceptions = _parse_json_list(row.misconceptions)[:3]
        decisions = _parse_json_list(row.decisions)[:2]
        summary_text = str(row.summary or "").strip()[:220]
        if not (confusions or misconceptions or decisions or topics or summary_text):
            continue
        blob = " ".join([summary_text, *topics, *confusions, *misconceptions, *decisions]).lower()
        if q and q not in blob:
            continue
        coach_milestones.append(
            {
                "conversation_id": int(row.conversation_id),
                "at": to_utc_iso(row.last_message_at or row.updated_at),
                "topics": topics,
                "summary": summary_text,
                "confusions": confusions,
                "misconceptions": misconceptions,
                "decisions": decisions,
            }
        )
        if len(coach_milestones) >= cap:
            break

    # 3) Recent concept mastery states (mastered breakthroughs & weak spots)
    state_rows = list(
        (
            await db.execute(
                select(UserConceptState, Concept.name)
                .join(Concept, Concept.id == UserConceptState.concept_id)
                .where(
                    UserConceptState.user_id == uid,
                    Concept.user_id == uid,
                    Concept.review_status == "confirmed",
                )
                .order_by(UserConceptState.updated_at.desc(), UserConceptState.concept_id.desc())
                .limit(24)
            )
        ).all()
    )
    concept_shifts: list[dict[str, Any]] = []
    for state, cname in state_rows:
        if q and q not in str(cname or "").lower():
            continue
        mastery = round(float(state.mastery_estimate or 0.0), 1)
        conf = round(float(state.confidence or 0.0), 2)
        status = "mastered" if (mastery >= 70.0 and conf >= 0.45) else "weak"
        concept_shifts.append(
            {
                "concept_id": int(state.concept_id),
                "name": str(cname),
                "mastery_estimate": mastery,
                "confidence": conf,
                "status": status,
                "updated_at": to_utc_iso(state.updated_at),
            }
        )
        if len(concept_shifts) >= cap:
            break

    return {
        "backend": "postgresql_temporal_sql",
        "query": query,
        "memory_transitions": transitions,
        "coach_milestones": coach_milestones,
        "recent_concept_states": concept_shifts,
    }


async def compact_cognitive_evolution_brief(
    db: AsyncSession,
    *,
    user_id: int,
    query: str = "",
) -> dict[str, Any] | None:
    """Return a compact context item for Coach prompt injection, or None if empty."""
    timeline = await build_cognitive_evolution_timeline(
        db,
        user_id=user_id,
        query="",
        limit=4,
    )
    transitions = timeline["memory_transitions"][:3]
    milestones = [
        {
            "at": m["at"],
            "topics": m["topics"][:3],
            "confusions": m["confusions"][:2],
            "misconceptions": m["misconceptions"][:2],
        }
        for m in timeline["coach_milestones"][:3]
        if m["confusions"] or m["misconceptions"] or m["topics"]
    ]
    if not transitions and not milestones:
        return None
    return {
        "note": "近期认知演变轨迹（PostgreSQL 时序记录，供衔接上下文与排查旧误区参考）",
        "memory_transitions": transitions,
        "recent_coach_milestones": milestones,
    }
