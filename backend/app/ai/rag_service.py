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
        batch_size: int = 32,
    ) -> None:
        self.api_key = api_key
        self.base_url = (base_url or "https://api.openai.com/v1").rstrip("/")
        self.model = model
        self.timeout = timeout
        self.batch_size = max(1, min(int(batch_size), 128))

    @property
    def embeddings_url(self) -> str:
        if self.base_url.endswith("/embeddings"):
            return self.base_url
        return f"{self.base_url}/embeddings"

    def _endpoint(self) -> str:
        return self.embeddings_url

    @staticmethod
    def _decode_json_string(value: Any) -> Any:
        if not isinstance(value, str):
            return value
        text = value.strip()
        if not text:
            return value
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return value

    @classmethod
    def _extract_error_message(cls, payload: Any) -> str:
        payload = cls._decode_json_string(payload)
        if isinstance(payload, dict):
            detail = payload.get("error") or payload.get("detail") or payload.get("message")
            detail = cls._decode_json_string(detail)
            if isinstance(detail, dict):
                message = detail.get("message")
                if isinstance(message, str) and message.strip():
                    return message.strip()
            if isinstance(detail, str) and detail.strip():
                return detail.strip()
        if isinstance(payload, str) and payload.strip():
            return payload.strip()
        return ""

    @classmethod
    def _extract_embeddings(cls, payload: Any, expected_count: int) -> List[List[float]]:
        payload = cls._decode_json_string(payload)
        if not isinstance(payload, dict):
            raise ValueError("Embedding 服务返回的数据格式不对：响应不是 JSON 对象。")

        data = cls._decode_json_string(payload.get("data"))
        if data is None and "embeddings" in payload:
            data = cls._decode_json_string(payload.get("embeddings"))

        if not isinstance(data, list):
            message = cls._extract_error_message(payload)
            suffix = f"：{message}" if message else "，缺少 data 数组。"
            raise ValueError(f"Embedding 服务返回的数据格式不对{suffix}")

        ordered = sorted(
            data,
            key=lambda item: (
                item.get("index", 0)
                if isinstance(item, dict)
                else 0
            ),
        )
        embeddings: List[List[float]] = []
        for item in ordered:
            item = cls._decode_json_string(item)
            embedding = item.get("embedding") if isinstance(item, dict) else item
            embedding = cls._decode_json_string(embedding)
            if not isinstance(embedding, list) or not embedding:
                raise ValueError("Embedding 服务返回的数据格式不对：embedding 不是数组。")
            try:
                embeddings.append([float(value) for value in embedding])
            except (TypeError, ValueError) as exc:
                raise ValueError("Embedding 服务返回的数据格式不对：embedding 包含非数字值。") from exc

        if len(embeddings) != expected_count:
            raise ValueError(
                f"Embedding 服务返回数量不匹配：请求 {expected_count} 条，返回 {len(embeddings)} 条。"
            )
        return embeddings

    def _request_embeddings(self, texts: Sequence[str]) -> List[List[float]]:
        inputs = [str(text) for text in texts]
        payload = {"model": self.model, "input": inputs}
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        # A validated provider URL must not be allowed to redirect to a
        # different host after the initial DNS/IP safety check.
        import asyncio
        from concurrent.futures import ThreadPoolExecutor
        from app.utils.outbound_transport import create_ai_http_client

        timeout = self.timeout

        class PinnedEmbeddingTransport(httpx.BaseTransport):
            def handle_request(self, request):
                content = request.read()

                async def send():
                    async with create_ai_http_client(timeout=timeout) as client:
                        result = await client.request(
                            request.method,
                            str(request.url),
                            headers=request.headers,
                            content=content,
                        )
                        # aread() is decoded; do not ask the sync response to
                        # decompress the buffered body a second time.
                        response_headers = [
                            (key, value)
                            for key, value in result.headers.multi_items()
                            if key.lower() not in {"content-encoding", "content-length", "transfer-encoding"}
                        ]
                        return httpx.Response(
                            result.status_code,
                            headers=response_headers,
                            content=await result.aread(),
                            request=request,
                        )

                # The embedding SDK exposes a synchronous interface. Bridge
                # to the shared pinning transport without nesting event loops.
                try:
                    asyncio.get_running_loop()
                except RuntimeError:
                    return asyncio.run(send())
                with ThreadPoolExecutor(max_workers=1) as executor:
                    return executor.submit(lambda: asyncio.run(send())).result()

        with httpx.Client(
            timeout=self.timeout,
            transport=PinnedEmbeddingTransport(),
            trust_env=False,
            follow_redirects=False,
        ) as client:
            response = client.post(self.embeddings_url, headers=headers, json=payload)

        try:
            body: Any = response.json()
        except ValueError:
            body = response.text

        if response.status_code >= 400:
            message = self._extract_error_message(body) or response.text.strip()
            raise ValueError(f"Embedding 服务请求失败 ({response.status_code}): {message}")

        return self._extract_embeddings(body, expected_count=len(inputs))

    def get_text_embedding_batch(
        self,
        texts: Sequence[str],
        *,
        on_progress: Optional[Callable[[int, int], None]] = None,
    ) -> List[List[float]]:
        if not texts:
            return []
        total = len(texts)
        embeddings: List[List[float]] = []
        for start in range(0, total, self.batch_size):
            embeddings.extend(self._request_embeddings(texts[start:start + self.batch_size]))
            if on_progress is not None:
                try:
                    on_progress(min(start + self.batch_size, total), total)
                except Exception:
                    pass
        return embeddings

    def get_query_embedding(self, query: str) -> List[float]:
        return self._request_embeddings([query])[0]

    def get_text_embedding(self, text: str) -> List[float]:
        return self._request_embeddings([text])[0]


def create_embedding_model(
    api_key: str,
    base_url: str,
    model: str,
    *,
    timeout: float = 30.0,
    batch_size: int = 32,
) -> OpenAICompatibleEmbedding:
    return OpenAICompatibleEmbedding(
        api_key=api_key,
        base_url=base_url,
        model=model,
        timeout=timeout,
        batch_size=batch_size,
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
        self._embed_model: Optional[OpenAICompatibleEmbedding] = None
        self._collection = None
        self._similarity_threshold = settings.RAG_SIMILARITY_THRESHOLD
        self._incompatibility_handler: Optional[Callable[[], Any]] = None
        self._last_retrieval_status: Dict[str, Any] = {
            "ok": False,
            "mode": "not_run",
            "message": "",
        }
        self._user_retrieval_status: Dict[int, Dict[str, Any]] = {}

    @staticmethod
    def _looks_like_dimension_mismatch(exc: Exception) -> bool:
        text = str(exc).lower()
        return (
            "dimension" in text
            and (
                "dimensionality" in text
                or "collection" in text
                or "embedding" in text
                or "expect" in text
            )
        )

    @property
    def vector_incompatible(self) -> bool:
        return self._vector_incompatible

    def set_incompatibility_handler(self, handler: Optional[Callable[[], Any]]) -> None:
        self._incompatibility_handler = handler

    def clear_vector_incompatible(self) -> None:
        self._vector_incompatible = False

    def _set_retrieval_status(
        self,
        status: Dict[str, Any],
        user_id: Optional[int] = None,
    ) -> None:
        record = dict(status)
        self._last_retrieval_status = record
        if user_id is not None:
            self._user_retrieval_status[int(user_id)] = record

    def _get_retrieval_status(self, user_id: Optional[int] = None) -> Dict[str, Any]:
        if user_id is not None:
            user_status = self._user_retrieval_status.get(int(user_id))
            if user_status is not None:
                return dict(user_status)
            return {"ok": False, "mode": "not_run", "message": ""}
        return dict(self._last_retrieval_status)

    def mark_vector_incompatible(self, exc: Exception, user_id: Optional[int] = None) -> None:
        first_detection = not self._vector_incompatible
        self._vector_incompatible = True
        self._last_error = VECTOR_INCOMPATIBLE_MESSAGE
        self._set_retrieval_status(
            {"ok": False, "mode": "fallback", "message": VECTOR_INCOMPATIBLE_MESSAGE},
            user_id,
        )
        if not first_detection:
            return
        logger.warning("RAG 向量维度与现有索引不一致，暂停语义检索: %s", safe_exception_summary(exc))
        if self._incompatibility_handler is not None:
            try:
                self._incompatibility_handler()
            except Exception as handler_exc:
                logger.warning("调度向量索引重置失败: %s", safe_exception_summary(handler_exc))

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
        auto_vectorize: Optional[bool] = None,
        chunk_size: Optional[int] = None,
        chunk_overlap: Optional[int] = None,
        top_k: Optional[int] = None,
        similarity_threshold: Optional[float] = None,
        user_id: Optional[int] = None,
    ) -> bool:
        del api_key, model, auto_vectorize, chunk_size, chunk_overlap, top_k, similarity_threshold, user_id
        if base_url:
            await validate_ai_provider_url(base_url)
        self._initialized = True
        return True

    async def get_status(self, user_id: Optional[int] = None) -> Dict[str, Any]:
        snap = self.get_user_runtime_snapshot(user_id=user_id)
        retrieval_status = self._get_retrieval_status(user_id=user_id)
        return {
            "enabled": True,
            "initialized": True,
            "backend": "postgresql_sql",
            "embedding_enabled": False,
            "vector_incompatible": self.vector_incompatible,
            "auto_vectorize": False,
            "fallback_active": retrieval_status.get("mode") == "fallback",
            "last_retrieval_status": retrieval_status,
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
        del query, top_k, material_ids, project_id
        self._set_retrieval_status(
            {
                "ok": False,
                "mode": "fallback",
                "message": "已收敛为 PostgreSQL 原生全文/关键词检索（免外部向量库）",
            },
            user_id,
        )
        return []

    async def retrieve_for_material(
        self,
        query: str,
        material_id: int,
        top_k: Optional[int] = None,
        user_id: Optional[int] = None,
    ) -> List[Dict[str, Any]]:
        del query, material_id, top_k
        self._set_retrieval_status(
            {
                "ok": False,
                "mode": "fallback",
                "message": "已收敛为 PostgreSQL 原生全文/关键词检索（免外部向量库）",
            },
            user_id,
        )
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
