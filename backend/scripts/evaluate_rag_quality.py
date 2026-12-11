"""Isolated RAG/answer evaluation. Real calls require --mode real explicitly.

Run from backend: python scripts/evaluate_rag_quality.py --help
Only the supplied dataset is indexed; business data and indexes are not changed.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sys
import tempfile
from time import perf_counter
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    import chromadb
except ImportError:
    chromadb = None
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models
from app.ai.factory import AIProviderFactory
from app.ai.rag_service import RAGService, create_embedding_model, load_rag_settings
from app.config import settings
from app.database import Base
from app.models.material import Material
from app.models.retrieval import RetrievalProjectionChunk
from app.models.user import User
from app.services.context_builder import ContextBuilder, estimate_tokens
from app.services.material_retrieval_backend import ChromaMaterialRetrievalBackend, KeywordMaterialRetrievalBackend, HybridMaterialRetrievalBackend
from app.services.rag_quality_eval import QualityDataset, evidence_metrics, review_template, summarize
from app.services.retrieval_projection_service import RetrievalProjectionService
from app.services.retrieval_router import RetrievalRouter
from app.services.text_chunker import TextChunkSplitter
from app.utils.outbound_url import validate_ai_provider_url
from evaluate_retrieval import DeterministicEmbedding

ANSWER_PROMPT = "基于给定资料回答问题，引用使用 [资料片段ID]。资料不足或冲突时说明，不编造事实。"


class MeteredEmbedding:
    def __init__(self, inner, *, max_calls, max_tokens):
        self.inner, self.max_calls, self.max_tokens = inner, max_calls, max_tokens
        self.calls, self.estimated_tokens, self.failures = 0, 0, 0

    def get_text_embedding_batch(self, texts, **kwargs):
        values = []
        for offset in range(0, len(texts), 32):
            batch = texts[offset:offset + 32]
            tokens = sum(estimate_tokens(text) for text in batch)
            if self.calls >= self.max_calls or self.estimated_tokens + tokens > self.max_tokens:
                self.failures += 1
                raise ValueError("embedding_budget_exhausted")
            self.calls += 1
            self.estimated_tokens += tokens
            try:
                values.extend(self.inner.get_text_embedding_batch(batch))
            except Exception:
                self.failures += 1
                raise
        return values

    def get_text_embedding(self, text):
        return self.get_text_embedding_batch([text])[0]


def write_report(path, report):
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")


def _resolve_rag_config() -> dict:
    saved = load_rag_settings()
    return {
        "api_key": str(saved.get("api_key") or settings.OPENAI_API_KEY or "").strip(),
        "base_url": str(saved.get("base_url") or settings.OPENAI_BASE_URL or "").rstrip("/"),
        "model": str(saved.get("model") or settings.RAG_EMBEDDING_MODEL or "").strip(),
        "chunk_size": int(saved.get("chunk_size") or settings.RAG_CHUNK_SIZE),
        "chunk_overlap": int(saved.get("chunk_overlap") or settings.RAG_CHUNK_OVERLAP),
        "similarity_threshold": float(
            saved.get("similarity_threshold")
            if saved.get("similarity_threshold") is not None
            else settings.RAG_SIMILARITY_THRESHOLD
        ),
    }


async def run(args):
    dataset = QualityDataset.model_validate_json(Path(args.dataset).read_text())
    selected_cases = [c for c in dataset.cases if args.split == "all" or c.split == args.split]
    if not selected_cases:
        raise ValueError("empty_selected_split")
    report = {"schema_version": 1, "dataset": dataset.name, "dataset_sha256": dataset.fingerprint(),
        "provenance": dataset.provenance, "annotation_author": dataset.annotation_author,
        "query_provenance": dataset.query_provenance,
        "annotation_status": dataset.annotation_status, "annotation_reviewer": dataset.annotation_reviewer,
        "mode": args.mode, "split": args.split, "status": "not_run", "quality_verdict": "not_run",
        "cases": [], "calls": [], "preflight": {},
        "documents": [{"id": d.id, "version": d.version, "source": d.source,
            "content_sha256": hashlib.sha256(d.content.encode()).hexdigest()} for d in dataset.documents],
        "limitations": ["Smoke uses deterministic embeddings and proves engineering only.",
            "Retrieval metrics require the returned evidence text, not just the right document.",
            "AI draft labels are provisional references, not human-verified ground truth.",
            "AI first-pass review and human spot checks are available via review_rag_quality.py; no automatic quality pass.",
            "No-answer cases are excluded from recall denominators and need uncertainty review.",
            "Embedding token counts are estimates; embedding cost is unknown, not zero."]}
    provider, source_engine, meter = None, None, None
    index_directory = None
    rag = RAGService()
    rag._chroma_client = None
    cfg = _resolve_rag_config() if args.mode == "real" else {
        "api_key": "", "base_url": "local://deterministic", "model": "deterministic-local-hash-v1",
        "chunk_size": 512, "chunk_overlap": 64, "similarity_threshold": 0.0}
    report["configuration"] = {key: cfg[key] for key in ("model", "chunk_size", "chunk_overlap", "similarity_threshold")}
    report["configuration"]["context_policy"] = "context-selection-v1"
    report["configuration"]["answer_prompt_sha256"] = hashlib.sha256(ANSWER_PROMPT.encode()).hexdigest()
    report["budgets"] = {key: getattr(args, key) for key in ("max_model_calls", "max_embedding_calls", "max_input_tokens", "max_output_tokens")}
    try:
        if args.mode == "real":
            report["preflight"]["embedding_configuration_ready"] = bool(cfg["api_key"])
            if cfg["api_key"]:
                cfg["base_url"] = await validate_ai_provider_url(cfg["base_url"])
            if args.answers:
                if not args.user_id:
                    raise ValueError("answers_require_owned_user_id")
                source_engine = create_async_engine(settings.DATABASE_URL)
                async with async_sessionmaker(source_engine)() as db:
                    provider = await AIProviderFactory.create_provider(db=db, user_id=args.user_id, scenario="chat_main")
                provider.max_output_tokens = min(provider.max_output_tokens, args.max_output_tokens)
                report["configuration"]["answer_model"] = provider.model
                report["configuration"]["answer_protocol"] = provider.api_protocol
                report["preflight"]["answer_configuration_ready"] = True
            if not cfg["api_key"]:
                report["status"] = "blocked_configuration"
                return report
        elif args.answers:
            raise ValueError("smoke_does_not_call_answer_models; use --mode real")
        if args.preflight:
            report["status"] = "preflight_ready"
            return report
        inner = create_embedding_model(api_key=cfg["api_key"], base_url=cfg["base_url"], model=cfg["model"]) if args.mode == "real" else DeterministicEmbedding()
        meter = MeteredEmbedding(inner, max_calls=args.max_embedding_calls, max_tokens=args.max_input_tokens)
        # EphemeralClient shares a process-wide system. A different evaluator or
        # test closing it can invalidate this run. A unique temporary path gives
        # every evaluation its own Chroma system without touching user indexes.
        if chromadb is not None:
            index_directory = tempfile.TemporaryDirectory(prefix="mnemox-quality-index-")
            rag._chroma_client = chromadb.PersistentClient(path=index_directory.name)
            collection_name = "mnemox_quality_" + uuid4().hex
            rag._collection = rag._chroma_client.create_collection(collection_name, metadata={"hnsw:space": "cosine"})
        else:
            rag._chroma_client = None
            rag._collection = None
        rag._embed_model, rag._initialized = meter, True
        rag._current_model, rag._current_base_url = cfg["model"], cfg["base_url"]
        rag._chunk_size, rag._chunk_overlap = cfg["chunk_size"], cfg["chunk_overlap"]
        rag._similarity_threshold = cfg["similarity_threshold"]
        rag._splitter = TextChunkSplitter(chunk_size=cfg["chunk_size"], chunk_overlap=cfg["chunk_overlap"])
        with tempfile.TemporaryDirectory(prefix="mnemox-rag-quality-") as directory:
            engine = create_async_engine("sqlite+aiosqlite:///" + str(Path(directory) / "eval.db"))
            try:
                async with engine.begin() as connection:
                    await connection.run_sync(Base.metadata.create_all)
                async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                    db.add(User(id=1, username="quality-eval", email="eval@example.invalid", hashed_password="not-a-login"))
                    await db.flush()
                    doc_ids = {i: doc.id for i, doc in enumerate(dataset.documents, 1)}
                    for i, doc in enumerate(dataset.documents, 1):
                        material = Material(id=i, user_id=1, title=doc.title, content=doc.content, file_type="md",
                            content_status="extracted", content_hash=hashlib.sha256(doc.content.strip().encode()).hexdigest())
                        db.add(material)
                        await db.flush()
                        indexed = await RetrievalProjectionService(db, rag=rag).ingest(material, user_id=1)
                        if indexed["status"] != "ready":
                            raise ValueError("isolated_indexing_failed")
                    all_chunks = [{"id": f"material:{c.source_id}:chunk:{c.chunk_index}",
                        "document_id": doc_ids[c.source_id], "text": c.text}
                        for c in (await db.scalars(select(RetrievalProjectionChunk))).all()]
                    backend = HybridMaterialRetrievalBackend(ChromaMaterialRetrievalBackend(db, rag=rag), KeywordMaterialRetrievalBackend(db))
                    router = RetrievalRouter(db, material_backend=backend)
                    answer_input_tokens = 0
                    for case in selected_cases:
                        started, before_failures = perf_counter(), meter.failures
                        hits = await router.search(case.query, user_id=1, source_types=("material",), top_k=10)
                        elapsed = (perf_counter() - started) * 1000
                        retrieved = [{"id": h.key, "document_id": doc_ids[int(h.source_id)], "text": h.excerpt,
                            "score": h.score, "backend": h.metadata.get("backend")} for h in hits]
                        row = {**case.model_dump(), "retrieved": retrieved, "retrieval_ms": round(elapsed, 3),
                            "retrieval_metrics": evidence_metrics(case, retrieved, reference_chunks=all_chunks),
                            "embedding_degraded": meter.failures > before_failures,
                            "answer": None, "answer_status": "not_requested", "human_review": review_template()}
                        report["cases"].append(row)
                        if provider:
                            builder = ContextBuilder(token_budget=6000)
                            for hit in retrieved[:5]:
                                builder.add(hit["id"], "material", hit)
                            bundle = builder.build()
                            prompt = ANSWER_PROMPT + "\n" + bundle.render()
                            input_tokens = estimate_tokens(prompt + case.query) + 32
                            row["context_manifest"] = bundle.diagnostics
                            # Preserve precisely what the answer model saw, including budget selection.
                            # The judge must not treat all retrieved chunks as delivered evidence.
                            row["answer_context"] = [item.content for item in bundle.items]
                            if len(report["calls"]) >= args.max_model_calls or answer_input_tokens + input_tokens > args.max_input_tokens:
                                row["answer_status"] = "budget_exhausted"
                                continue
                            if provider.max_context_tokens and input_tokens + provider.max_output_tokens > provider.max_context_tokens:
                                row["answer_status"] = "context_budget_exhausted"
                                continue
                            answer_input_tokens += input_tokens
                            call = {"case_id": case.id, "estimated_input_tokens": input_tokens, "usage": None}
                            report["calls"].append(call)  # Count attempted calls, including timeouts.
                            provider.clear_last_usage()
                            started = perf_counter()
                            try:
                                row["answer"] = await asyncio.wait_for(provider.chat(messages=[{"role": "user", "content": case.query}],
                                    system_prompt=prompt, temperature=0), timeout=60)
                                row["answer_status"] = "generated"
                                call["usage"] = provider.get_last_usage() or None
                            except Exception as exc:
                                row["answer_status"] = "failed"
                                call["error_type"] = type(exc).__name__
                            row["answer_ms"] = round((perf_counter() - started) * 1000, 3)
                        write_report(args.output, report)  # Preserve completed cases if a later call fails.
                report["status"] = "evaluation_recorded"
                report["quality_verdict"] = "engineering_only" if args.mode == "smoke" else "requires_human_review"
            finally:
                await engine.dispose()
    except Exception as exc:
        report.update(status="evaluation_failed", error_type=type(exc).__name__)
    finally:
        if rag._chroma_client is not None:
            try:
                if rag._collection is not None:
                    rag._chroma_client.delete_collection(rag._collection.name)
            except Exception as exc:
                report["index_cleanup_error_type"] = type(exc).__name__
            finally:
                close = getattr(rag._chroma_client, "close", None)
                if close is not None:
                    try:
                        close()
                    except Exception as exc:
                        report["index_close_error_type"] = type(exc).__name__
        if index_directory is not None:
            try:
                index_directory.cleanup()
            except OSError as exc:
                report["index_directory_cleanup_error_type"] = type(exc).__name__
        report["summary"] = summarize(report["cases"])
        if meter:
            report["embedding_usage"] = {"attempted_calls": meter.calls, "estimated_input_tokens": meter.estimated_tokens,
                "failures": meter.failures, "actual_tokens": None, "cost_usd": None}
        if provider:
            try:
                await provider.close_extraction()
            except Exception:
                report["provider_close_failed"] = True
        if source_engine:
            await source_engine.dispose()
        write_report(args.output, report)
    return report


def parser():
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("--dataset", type=Path)
    result.add_argument("--output", required=True, type=Path)
    result.add_argument("--mode", choices=("smoke", "real"), default="smoke")
    result.add_argument("--split", choices=("dev", "test", "all"), default="test")
    result.add_argument("--preflight", action="store_true")
    result.add_argument("--answers", action="store_true")
    result.add_argument("--user-id", type=int)
    result.add_argument("--review-report", type=Path)
    result.add_argument("--max-model-calls", type=int, default=16)
    result.add_argument("--max-embedding-calls", type=int, default=64)
    result.add_argument("--max-input-tokens", type=int, default=120000)
    result.add_argument("--max-output-tokens", type=int, default=1500)
    return result


def main():
    arg_parser = parser()
    args = arg_parser.parse_args()
    if args.review_report:
        report = json.loads(args.review_report.read_text())
        report["summary"] = summarize(report["cases"])
        write_report(args.output, report)
    else:
        if not args.dataset:
            arg_parser.error("--dataset is required")
        if min(args.max_model_calls, args.max_embedding_calls, args.max_input_tokens, args.max_output_tokens) <= 0:
            arg_parser.error("budgets must be positive")
        report = asyncio.run(run(args))
    print(json.dumps({"output": str(args.output), "status": report.get("status"), "quality_verdict": report.get("quality_verdict")}, ensure_ascii=False))
    return 1 if report.get("status") in {"evaluation_failed", "blocked_configuration"} else 0


if __name__ == "__main__":
    raise SystemExit(main())
