"""Knowledge vector embedding shim (ChromaDB removed; SQL sparse retrieval is authoritative)."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, Sequence

from app.ai.rag_service import load_rag_settings
from app.config import settings


class KnowledgeEmbeddingUnavailable(RuntimeError):
    """The optional knowledge vector projection is disabled in SQL-native mode."""


@dataclass(frozen=True)
class KnowledgeEmbeddingConfiguration:
    embedding_model: str
    base_url: str
    fingerprint: str
    collection: str
    enabled: bool


def knowledge_embedding_configuration(
    user_id: int | None = None,
) -> KnowledgeEmbeddingConfiguration:
    saved = load_rag_settings(user_id=user_id) if user_id is not None else load_rag_settings()
    base_url = str(saved.get("base_url") or settings.OPENAI_BASE_URL or "").rstrip("/")
    model = str(saved.get("model") or settings.RAG_EMBEDDING_MODEL or "").strip()
    identity = json.dumps(
        {"base_url": base_url, "embedding_model": model},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    fingerprint = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    return KnowledgeEmbeddingConfiguration(
        embedding_model=model[:160],
        base_url=base_url,
        fingerprint=fingerprint,
        collection="postgresql_sql_only",
        enabled=False,
    )


class ChromaKnowledgeEmbeddingIndex:
    """No-op stub preserving interface compatibility after removing ChromaDB."""

    def configuration(self, user_id: int | None = None) -> KnowledgeEmbeddingConfiguration:
        return knowledge_embedding_configuration(user_id=user_id)

    async def upsert(self, **kwargs: Any) -> dict[str, Any]:
        del kwargs
        raise KnowledgeEmbeddingUnavailable("sql_native_knowledge_retrieval")

    async def delete(self, *, vector_key: str) -> None:
        del vector_key

    async def query_claims(
        self,
        *,
        user_id: int,
        text: str,
        top_k: int = 30,
        object_types: Sequence[str] | None = None,
    ) -> list[dict[str, Any]]:
        del user_id, text, top_k, object_types
        return []


_index_instance: ChromaKnowledgeEmbeddingIndex | None = None


def get_knowledge_embedding_index() -> ChromaKnowledgeEmbeddingIndex:
    global _index_instance
    if _index_instance is None:
        _index_instance = ChromaKnowledgeEmbeddingIndex()
    return _index_instance
