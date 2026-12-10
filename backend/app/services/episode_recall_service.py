"""SQL-native chronological and lexical recall for learner experiences.

Canonical SQL experience records remain the sole source of truth and evidence.
"""
from __future__ import annotations

import json
import re
from typing import Any

from app.config import settings
from app.services.experience_service import live_experiences, public_experience


def terms(text: str) -> list[str]:
    normalized = str(text or "").lower()
    words = re.findall(r"[a-z0-9_]+|[\u4e00-\u9fff]", normalized)
    return words + [words[i] + words[i + 1] for i in range(len(words) - 1)]


def meaningful(row: Any) -> bool:
    p = getattr(row, "payload", None) or {}
    if not p.get("eligible"):
        return False
    kind = getattr(row, "kind", "")
    if kind == "reflection":
        return True
    if kind == "pomodoro" and bool(p.get("note")):
        return True
    if kind == "coach":
        return bool(p.get("outcome") == "completed" or p.get("summary") or p.get("evolution"))
    return False


def chronology(row: Any) -> tuple[str, str]:
    # A reported local date is not replaced by its later import/update timestamp.
    p = getattr(row, "payload", None) or {}
    return (
        str(p.get("local_date") or row.occurred_at or row.recorded_at or row.first_seen_at),
        str(row.id),
    )


async def recall_episodes(db, user_id, query, *, limit=8, use_graph=False, now=None):
    del use_graph  # SQL-native recall is always authoritative.
    query, limit = str(query or "")[:500], max(1, min(int(limit), 20))
    live, incomplete = await live_experiences(db, user_id, now=now)
    live = [r for r in live if meaningful(r)]
    wanted = set(terms(query))

    def rank(row):
        matches = len(wanted & set(terms(json.dumps(row.payload, ensure_ascii=False))))
        if settings.MEMORY_RECALL_DECAY_ENABLED:
            from app.services.memory_recall_service import experience_freshness_weight

            return (matches * experience_freshness_weight(row, now), chronology(row))
        return (matches, chronology(row))

    ranked = sorted(live, key=rank, reverse=True)
    selected = ranked[:limit]

    def dto(row):
        matched = bool(wanted & set(terms(json.dumps(row.payload, ensure_ascii=False))))
        return {
            **public_experience(row),
            "selected_by_relevance": matched,
            "retrieved_by": "sql_record",
            "match_kind": "sql_lexical_match" if matched else "sql_recent",
        }

    return {
        "backend": "sql",
        "reason": "sql_native_recall",
        "graph_attempted": False,
        "graph_hits": 0,
        "truncated_kinds": sorted(incomplete),
        "experiences": [dto(r) for r in selected],
        "connections": [],
        "timeline": [
            {
                "id": r.id,
                "version": r.source_version,
                "local_date": r.payload.get("local_date"),
                "occurred_at": r.payload.get("occurred_at"),
                "recorded_at": r.payload.get("recorded_at"),
                "kind": r.kind,
            }
            for r in sorted(selected, key=chronology)
        ],
        "limitations": [
            "reported_experiences_not_permanent_traits",
            "lexical_retrieval_not_semantic",
        ],
    }


async def search_episode_memory(db, user_id, query, *, limit=8, use_graph=False, now=None):
    return await recall_episodes(db, user_id, query, limit=limit, use_graph=use_graph, now=now)
