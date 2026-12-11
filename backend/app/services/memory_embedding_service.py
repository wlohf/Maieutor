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

    async def upsert(
        self,
        user_id: int | None = None,
        document: Any = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        del document, kwargs
        if user_id is not None and not memory_semantic_user_allowed(int(user_id)):
            raise MemoryEmbeddingUnavailable("memory_semantic_consent_required")
        raise MemoryEmbeddingUnavailable("sql_native_memory_retrieval")

    async def delete(self, **kwargs: Any) -> None:
        del kwargs

    async def delete_version(
        self,
        user_id: int,
        document: Any = None,
        collection: Any = None,
    ) -> None:
        del user_id, document, collection

    async def delete_ids(self, ids: Any = None) -> None:
        del ids

    async def query(
        self,
        *,
        user_id: int,
        text: str = "",
        kinds: Any = None,
        limit: int = 30,
        **kwargs: Any,
    ) -> list[dict[str, Any]]:
        del text, kinds, limit, kwargs
        if not memory_semantic_user_allowed(int(user_id)):
            raise MemoryEmbeddingUnavailable("memory_semantic_consent_required")
        return []

    async def search(self, *args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        user_id = kwargs.get("user_id")
        if user_id is None and args and isinstance(args[0], int):
            user_id = args[0]
        if user_id is not None and not memory_semantic_user_allowed(int(user_id)):
            raise MemoryEmbeddingUnavailable("memory_semantic_consent_required")
        return []

    async def metadata(self, user_id: int) -> dict[str, Any]:
        if not memory_semantic_user_allowed(int(user_id)):
            raise MemoryEmbeddingUnavailable("memory_semantic_consent_required")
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
