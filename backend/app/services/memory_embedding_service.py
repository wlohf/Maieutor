"""Memory semantic index shim (ChromaDB removed; PostgreSQL SQL retrieval is authoritative)."""
from __future__ import annotations

from dataclasses import replace
from typing import Any

from app.config import settings
from app.services.knowledge_embedding_service import knowledge_embedding_configuration


class MemoryEmbeddingUnavailable(RuntimeError):
    pass


def memory_semantic_user_allowed(user_id: int) -> bool:
    if str(settings.ENVIRONMENT).lower() not in {"prod", "production"}:
        return True
    allowed = {
        value.strip()
        for value in str(settings.MEMORY_SEMANTIC_ALLOWED_USER_IDS).split(",")
        if value.strip().isdigit()
    }
    return str(int(user_id)) in allowed


class ChromaMemoryIndex:
    """No-op stub preserving interface compatibility after removing ChromaDB."""

    def configuration(self):
        config = knowledge_embedding_configuration()
        return replace(config, collection="postgresql_sql_memory", enabled=False)

    async def upsert(self, **kwargs: Any) -> dict[str, Any]:
        del kwargs
        raise MemoryEmbeddingUnavailable("sql_native_memory_retrieval")

    async def delete(self, **kwargs: Any) -> None:
        del kwargs

    async def search(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        del args, kwargs
        return []

    async def metadata(self, user_id: int) -> dict[str, Any]:
        del user_id
        return {}

    async def purge_user(self, user_id: int) -> None:
        del user_id


_memory_index: ChromaMemoryIndex | None = None


def get_memory_embedding_index() -> ChromaMemoryIndex:
    global _memory_index
    if _memory_index is None:
        _memory_index = ChromaMemoryIndex()
    return _memory_index


get_memory_index = get_memory_embedding_index
