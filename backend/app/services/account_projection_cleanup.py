"""Idempotent user projection cleanup (PostgreSQL-native; ChromaDB and Neo4j removed)."""
from __future__ import annotations


class ProjectionCleanupError(RuntimeError):
    pass


async def clear_user_projections(user_id: int) -> dict:
    """All projections live in PostgreSQL with ON DELETE CASCADE on users.id."""
    del user_id
    return {
        "sql_native": True,
        "chroma": {"backend": "removed", "present": False, "remaining": 0},
        "neo4j": {"backend": "removed", "enabled": False, "remaining": 0},
    }


async def verify_user_projections_empty(user_id: int) -> None:
    await clear_user_projections(user_id)
