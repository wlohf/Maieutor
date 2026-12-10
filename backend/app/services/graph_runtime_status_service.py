"""Runtime readiness diagnostics for the canonical SQL graph store."""
from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.services.graph_store.factory import create_graph_store


async def graph_runtime_status(db: AsyncSession, *, user_id: int) -> dict[str, Any]:
    del user_id
    try:
        store = create_graph_store(db)
        health = await store.health()
    except Exception as exc:
        return {
            "selected_backend": "sql",
            "effective_backend": "unavailable",
            "projection_required": False,
            "primary_ready": False,
            "serving_ready": False,
            "health": {
                "ok": False,
                "backend": "sql",
                "error_type": exc.__class__.__name__,
            },
            "projection": None,
        }

    primary_healthy = bool(health.get("ok"))
    return {
        "selected_backend": "sql",
        "effective_backend": "sql" if primary_healthy else "unavailable",
        "projection_required": False,
        "primary_ready": primary_healthy,
        "serving_ready": primary_healthy,
        "health": health,
        "projection": None,
    }
