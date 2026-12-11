"""RAG & 资料检索配置服务（已收敛为 PostgreSQL 原生全文/关键词检索，移除 ChromaDB 依赖）。"""

from __future__ import annotations

import json
import logging
from typing import Any, Callable, Dict, List, Optional, Sequence

import httpx

from app.config import settings
from app.utils.error_safety import safe_exception_summary
from app.utils.outbound_url import validate_ai_provider_url
from app.utils.paths import get_data_dir
from app.utils.secret_crypto import decrypt_secret, encrypt_secret

logger = logging.getLogger(__name__)

VECTOR_INCOMPATIBLE_MESSAGE = (
    "系统已收敛为 PostgreSQL 原生检索，不再使用本地 ChromaDB 向量索引。"
)


def _is_public_deployment() -> bool:
    import os
    return settings.ENVIRONMENT.lower() in {"prod", "production"} or bool(os.environ.get("DB_PASSWORD"))


def _get_rag_settings_path(user_id: Optional[int] = None):
    if user_id is not None:
        return get_data_dir() / "rag_settings" / f"user_{int(user_id)}.json"
    return get_data_dir() / "rag_settings.json"


def _read_rag_settings_file(path) -> Dict[str, Any]:
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                if "api_key" in data:
                    data["api_key"] = decrypt_secret(data.get("api_key"))
                return data
        except Exception as e:
            logger.warning("读取 RAG 配置文件失败: %s", safe_exception_summary(e))
    return {}


def load_rag_settings(user_id: Optional[int] = None) -> Dict[str, Any]:
    """读取 RAG 配置（保留向后兼容的配置文件读写）。"""
    if user_id is not None:
        user_data = _read_rag_settings_file(_get_rag_settings_path(user_id))
        if user_data:
            return user_data
        if _is_public_deployment():
            return {}
        return _read_rag_settings_file(_get_rag_settings_path(None))
    return _read_rag_settings_file(_get_rag_settings_path(None))


def has_user_rag_api_key(user_id: Optional[int]) -> bool:
    """Return True only when this specific user saved their own personal Embedding API key."""
    if user_id is None:
        return False
    user_data = _read_rag_settings_file(_get_rag_settings_path(user_id))
    return bool(str(user_data.get("api_key") or "").strip())


def save_rag_settings(data: Dict[str, Any], user_id: Optional[int] = None) -> None:
    """将 RAG 配置写入对应文件（支持按 user_id 独立存储）。"""
    path = _get_rag_settings_path(user_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(data)
    if payload.get("api_key"):
        payload["api_key"] = encrypt_secret(str(payload["api_key"]))
    tmp_path = path.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    tmp_path.replace(path)


class OpenAICompatibleEmbedding:
    """Small OpenAI-compatible embedding client (kept for optional connectivity tests)."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str,
        model: str,
        timeout: float = 30.0,
    ) -> None:
        self.api_key = api_key
        self.base_url = (base_url or "https://api.openai.com/v1").rstrip("/")
        self.model = model
        self.timeout = timeout

    def _endpoint(self) -> str:
        if self.base_url.endswith("/embeddings"):
            return self.base_url
        return f"{self.base_url}/embeddings"

    def _extract_embeddings(self, payload: Any, expected_count: int) -> List[List[float]]:
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except json.JSONDecodeError as exc:
                raise RuntimeError("Embedding 接口返回了非 JSON 响应") from exc
        if not isinstance(payload, dict):
            raise RuntimeError(f"Embedding 接口返回了异常格式: {type(payload).__name__}")
        if "error" in payload and payload["error"]:
            err = payload["error"]
            msg = err.get("message") if isinstance(err, dict) else str(err)
            raise RuntimeError(f"Embedding 接口报错: {msg}")
        data = payload.get("data")
        if not isinstance(data, list) or len(data) < expected_count:
            raise RuntimeError("Embedding 接口返回缺少向量数据")
        ordered = sorted(
            data,
            key=lambda item: item.get("index", 0) if isinstance(item, dict) else 0,
        )
        vectors: List[List[float]] = []
        for item in ordered[:expected_count]:
            emb = item.get("embedding") if isinstance(item, dict) else None
            if not isinstance(emb, list) or not emb:
                raise RuntimeError("Embedding 向量条目为空")
            vectors.append([float(v) for v in emb])
        return vectors

    def get_text_embedding_batch(self, texts: Sequence[str]) -> List[List[float]]:
        if not texts:
            return []
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }
        with httpx.Client(timeout=self.timeout, follow_redirects=False) as client:
            resp = client.post(
                self._endpoint(),
                headers=headers,
                json={"model": self.model, "input": list(texts)},
            )
            if resp.status_code >= 400:
                raise RuntimeError(f"Embedding HTTP {resp.status_code}: {resp.text[:300]}")
            return self._extract_embeddings(resp.json(), len(texts))

    def get_query_embedding(self, query: str) -> List[float]:
        return self.get_text_embedding_batch([query])[0]

    def get_text_embedding(self, text: str) -> List[float]:
        return self.get_text_embedding_batch([text])[0]


def create_embedding_model(
    *,
    api_key: str,
    base_url: str,
    model: str,
    timeout: float = 30.0,
) -> OpenAICompatibleEmbedding:
    return OpenAICompatibleEmbedding(
        api_key=api_key,
        base_url=base_url,
        model=model,
        timeout=timeout,
    )


class RAGService:
    """PostgreSQL-native retrieval coordinator (zero ChromaDB dependency).

    All material chunks and full-text / keyword indexes live in PostgreSQL
    (`RetrievalProjection` + `RetrievalProjectionChunk` with `pg_trgm`).
    This lightweight coordinator preserves API compatibility for routers and
    lifecycle hooks without loading ChromaDB, ONNXRuntime, or Kubernetes SDKs.
    """

    def __init__(self) -> None:
        self._initialized = False
        self._vector_incompatible = False
        self._last_error = ""
        self._collection = None
        self._incompatibility_handler: Optional[Callable[[], Any]] = None

    @property
    def vector_incompatible(self) -> bool:
        return False

    def set_incompatibility_handler(self, handler: Optional[Callable[[], Any]]) -> None:
        self._incompatibility_handler = handler

    def clear_vector_incompatible(self) -> None:
        self._vector_incompatible = False

    def is_auto_vectorize_enabled(self, user_id: Optional[int] = None) -> bool:
        del user_id
        return False

    def get_user_runtime_snapshot(self, user_id: Optional[int] = None) -> Dict[str, Any]:
        saved = load_rag_settings(user_id=user_id)
        return {
            "backend": "postgresql_sql",
            "embedding_model": str(saved.get("model") or ""),
            "base_url": str(saved.get("base_url") or ""),
            "chunk_size": int(saved.get("chunk_size") or settings.RAG_CHUNK_SIZE),
            "chunk_overlap": int(saved.get("chunk_overlap") or settings.RAG_CHUNK_OVERLAP),
            "top_k": int(saved.get("top_k") or settings.RAG_TOP_K),
            "similarity_threshold": float(
                saved.get("similarity_threshold") or settings.RAG_SIMILARITY_THRESHOLD
            ),
            "embedding_enabled": False,
        }

    async def initialize(self) -> bool:
        if not self._initialized:
            self._initialized = True
            logger.info("资料检索已初始化（PostgreSQL 原生全文/关键词模式，已移除 ChromaDB）")
        return True

    async def reinitialize(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        model: Optional[str] = None,
        chunk_size: Optional[int] = None,
        chunk_overlap: Optional[int] = None,
        top_k: Optional[int] = None,
        similarity_threshold: Optional[float] = None,
        user_id: Optional[int] = None,
    ) -> bool:
        del api_key, model, chunk_size, chunk_overlap, top_k, similarity_threshold, user_id
        if base_url:
            await validate_ai_provider_url(base_url)
        self._initialized = True
        return True

    async def get_status(self, user_id: Optional[int] = None) -> Dict[str, Any]:
        snap = self.get_user_runtime_snapshot(user_id=user_id)
        return {
            "enabled": True,
            "initialized": True,
            "backend": "postgresql_sql",
            "embedding_enabled": False,
            "vector_incompatible": False,
            "auto_vectorize": False,
            "collection_name": settings.RAG_COLLECTION_NAME,
            "embedding_model": snap["embedding_model"],
            "base_url": snap["base_url"],
            "chunk_size": snap["chunk_size"],
            "chunk_overlap": snap["chunk_overlap"],
            "top_k": snap["top_k"],
            "similarity_threshold": snap["similarity_threshold"],
            "total_chunks": 0,
            "chunk_count": 0,
            "last_error": self._last_error,
            "message": "已收敛为 PostgreSQL 原生全文/关键词检索（免外部向量库）",
        }

    async def reset_index(self, reason: str = "") -> None:
        del reason
        self._vector_incompatible = False

    async def index_material(
        self,
        material_id: int,
        title: str,
        content: str,
        file_type: Optional[str] = None,
        user_id: Optional[int] = None,
        on_progress: Optional[Callable[[int, int], None]] = None,
    ) -> int:
        del material_id, title, content, file_type, user_id, on_progress
        return 0

    async def remove_material(self, material_id: int, user_id: Optional[int] = None) -> None:
        del material_id, user_id

    async def retrieve(
        self,
        query: str,
        top_k: Optional[int] = None,
        material_ids: Optional[List[int]] = None,
        user_id: Optional[int] = None,
        project_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        del query, top_k, material_ids, user_id, project_id
        return []

    async def retrieve_for_material(
        self,
        query: str,
        material_id: int,
        top_k: Optional[int] = None,
        user_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        del query, material_id, top_k, user_id
        return []

    async def count_user_chunks(self, user_id: Optional[int] = None) -> int:
        del user_id
        return 0


_rag_instance: Optional[RAGService] = None


def get_rag_service() -> RAGService:
    global _rag_instance
    if _rag_instance is None:
        _rag_instance = RAGService()
    return _rag_instance
