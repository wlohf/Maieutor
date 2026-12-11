import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, patch
from types import SimpleNamespace

from pydantic import ValidationError

from app.services.rag_quality_eval import QualityDataset, evidence_metrics, review_template, summarize, validate_reviews
from scripts.evaluate_rag_quality import MeteredEmbedding, parser, run
from evaluate_retrieval import DeterministicEmbedding
from app.config import settings

FIXTURE = Path(__file__).parent / "fixtures" / "rag_quality_template.json"


class QualityContractTests(unittest.TestCase):
    def test_labels_must_exist_and_development_sources_cannot_leak_into_test(self):
        raw = json.loads(FIXTURE.read_text())
        raw["cases"][0]["evidence"][0]["quote"] = "这是不存在的证据"
        with self.assertRaises(ValidationError):
            QualityDataset.model_validate(raw)
        raw = json.loads(FIXTURE.read_text())
        raw["cases"].append({**raw["cases"][0], "id": "leaked", "split": "test", "split_group": "another-group"})
        with self.assertRaises(ValidationError):
            QualityDataset.model_validate(raw)

    def test_document_hit_without_supporting_text_does_not_count(self):
        data = QualityDataset.model_validate_json(FIXTURE.read_text())
        case = data.cases[1]
        wrong = {"id": "d:0", "document_id": case.evidence[0].document_id, "text": "无关的同一文档片段"}
        right = {"id": "d:1", "document_id": case.evidence[0].document_id, "text": case.evidence[0].quote}
        missing = evidence_metrics(case, [wrong], reference_chunks=[wrong, right])
        self.assertEqual(missing["recall_at_5"], 0)
        self.assertEqual(missing["ndcg_at_10"], 0)
        found = evidence_metrics(case, [wrong, right, right], reference_chunks=[wrong, right])
        self.assertEqual(found["recall_at_5"], 1)
        self.assertEqual(found["mrr"], .5)
        self.assertLess(found["ndcg_at_10"], 1)

    def test_unanswerable_and_unreviewed_results_do_not_get_free_perfect_scores(self):
        data = QualityDataset.model_validate_json(FIXTURE.read_text())
        case = data.cases[-1]
        row = {**case.model_dump(), "retrieval_metrics": evidence_metrics(case, []), "human_review": review_template()}
        summary = summarize([row])["all"]
        self.assertIsNone(summary["recall_at_5"])
        self.assertEqual(summary["no_answer_cases"], 1)
        self.assertIsNone(summary["answer_scores"]["faithfulness"]["mean"])
        self.assertEqual(summary["answer_scores"]["faithfulness"]["reviewed"], 0)

    def test_embedding_failures_consume_budget_and_cannot_be_retried_for_free(self):
        class Failing:
            def get_text_embedding_batch(self, texts):
                raise RuntimeError("failure")
        meter = MeteredEmbedding(Failing(), max_calls=1, max_tokens=1000)
        with self.assertRaises(RuntimeError):
            meter.get_text_embedding("text")
        with self.assertRaisesRegex(ValueError, "budget_exhausted"):
            meter.get_text_embedding("text")
        self.assertEqual(meter.calls, 1)

    def test_human_scores_require_real_review_and_cannot_score_an_absent_answer(self):
        for row in (
            {"answer_status": "generated", "human_review": {"reviewer": "", "scores": {"faithfulness": 1}}},
            {"answer_status": "not_requested", "human_review": {"reviewer": "reviewer", "scores": {"faithfulness": 1}}},
            {"answer_status": "generated", "human_review": {"reviewer": "reviewer", "scores": {"faithfulness": 2}}},
        ):
            with self.assertRaises(ValueError):
                validate_reviews([row])


class QualityRunnerTests(unittest.IsolatedAsyncioTestCase):
    async def test_runs_are_independent_of_a_closed_ephemeral_client(self):
        import chromadb
        other = chromadb.EphemeralClient()
        close = getattr(other, "close", None)
        if close is not None:
            close()
        with tempfile.TemporaryDirectory() as directory:
            for sequence in range(2):
                args = parser().parse_args(["--dataset", str(FIXTURE),
                    "--output", str(Path(directory) / f"run-{sequence}.json")])
                result = await run(args)
                self.assertEqual(result["status"], "evaluation_recorded", result)
                self.assertFalse(any("cleanup_error" in key or "close_error" in key for key in result))

    async def test_smoke_uses_isolated_index_and_leaves_answer_quality_unassessed(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "report.json"
            args = parser().parse_args(["--dataset", str(FIXTURE), "--output", str(output), "--split", "all"])
            with patch("app.ai.factory.AIProviderFactory.create_provider", side_effect=AssertionError("no real calls")):
                result = await run(args)
            self.assertEqual(result["status"], "evaluation_recorded", result)
            self.assertEqual(result["quality_verdict"], "engineering_only")
            self.assertEqual(len(result["cases"]), 5)
            self.assertFalse(result["calls"])
            self.assertTrue(all(case["answer"] is None for case in result["cases"]))
            self.assertEqual(json.loads(output.read_text())["dataset_sha256"], result["dataset_sha256"])

    async def test_real_mode_path_keeps_ground_truth_out_of_prompt_and_enforces_call_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            args = parser().parse_args(["--dataset", str(FIXTURE), "--output", str(Path(directory) / "real-path.json"),
                "--mode", "real", "--answers", "--user-id", "7", "--max-model-calls", "1"])
            provider = SimpleNamespace(model="controlled-test", api_protocol="test", max_context_tokens=16000,
                max_output_tokens=1000, chat=AsyncMock(return_value="依据 [material:2:chunk:0] 可以回退关键词检索。"),
                clear_last_usage=lambda: None, get_last_usage=lambda: {"input_tokens": 120, "output_tokens": 30},
                close_extraction=AsyncMock())
            cfg = {"api_key": "test-key", "base_url": "https://example.invalid/v1", "model": "controlled-test",
                "chunk_size": 512, "chunk_overlap": 64, "similarity_threshold": 0}
            with patch("scripts.evaluate_rag_quality._resolve_rag_config", return_value=cfg), \
                 patch("scripts.evaluate_rag_quality.validate_ai_provider_url", AsyncMock(return_value=cfg["base_url"])), \
                 patch("scripts.evaluate_rag_quality.create_embedding_model", return_value=DeterministicEmbedding()), \
                 patch("scripts.evaluate_rag_quality.AIProviderFactory.create_provider", AsyncMock(return_value=provider)) as factory, \
                 patch.object(settings, "DATABASE_URL", "sqlite+aiosqlite:///" + str(Path(directory) / "settings.db")):
                result = await run(args)
            self.assertEqual(result["status"], "evaluation_recorded", result)
            self.assertEqual(result["quality_verdict"], "requires_human_review")
            self.assertEqual(len(result["calls"]), 1)
            self.assertEqual(factory.await_args.kwargs["user_id"], 7)
            self.assertEqual(factory.await_args.kwargs["scenario"], "chat_main")
            prompt = provider.chat.await_args.kwargs["system_prompt"]
            self.assertNotIn("forbidden_claims", prompt)
            self.assertNotIn("required_points", prompt)
            generated = next(row for row in result["cases"] if row["answer_status"] == "generated")
            selected_ids = {d["source"] for d in generated["context_manifest"]["decisions"] if d["reason"] in {"selected", "truncated"}}
            self.assertEqual({c["id"] for c in generated["answer_context"]}, selected_ids)
            self.assertEqual(result["annotation_status"], "unverified")
            self.assertTrue(any(case["answer_status"] == "budget_exhausted" for case in result["cases"]))
            self.assertNotIn("test-key", json.dumps(result))
