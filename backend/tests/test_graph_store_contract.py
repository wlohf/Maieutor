"""Storage-neutral GraphStore contract tests (SQL-native canonical graph)."""
from __future__ import annotations

import unittest

from app.services.graph_store.base import (
    GraphEdgeRef,
    GraphHit,
    GraphNodeRef,
    GraphPath,
)
from app.services.graph_store.factory import create_graph_store
from app.services.graph_store.fallback_store import FallbackGraphStore
from app.services.graph_store.sql_store import SqlGraphStore


class GraphPathDtoTests(unittest.TestCase):
    def test_path_preserves_canonical_direction_and_traversal_orientation(self):
        prerequisite = GraphNodeRef("concept", 10, {"name": "Tool Calling"})
        dependent = GraphNodeRef("concept", 20, {"name": "Agent Runtime"})
        edge = GraphEdgeRef(
            edge_type="concept_edge",
            edge_id=7,
            relation_type="prerequisite_of",
            from_node=prerequisite,
            to_node=dependent,
            directed=True,
            traversed_forward=False,
            confidence=0.9,
            evidence_ids=(101,),
        )
        path = GraphPath(nodes=(dependent, prerequisite), edges=(edge,), score=0.9)

        self.assertEqual(path.depth, 1)
        self.assertEqual(edge.from_node.object_id, 10)
        self.assertEqual(edge.to_node.object_id, 20)
        self.assertFalse(edge.traversed_forward)
        self.assertEqual(edge.evidence_ids, (101,))


class GraphBackendSelectionTests(unittest.TestCase):
    def test_factory_always_returns_canonical_sql_graph_store(self):
        store = create_graph_store(None)  # type: ignore[arg-type]
        self.assertIsInstance(store, SqlGraphStore)


class FallbackGraphStoreTests(unittest.IsolatedAsyncioTestCase):
    async def test_read_failure_falls_back_without_exposing_exception_message(self):
        class BrokenPrimary:
            backend = "external"

            async def expand_claims(self, **_kwargs):
                raise RuntimeError("MATCH secret-user-query-body")

        class SqlFallback:
            async def expand_claims(self, **_kwargs):
                return [GraphHit("claim", 42, "direct_claim_relations", 1, 0.8)]

        store = FallbackGraphStore(BrokenPrimary(), SqlFallback())  # type: ignore[arg-type]
        result = await store.expand_claims(
            user_id=1,
            claim_ids=(1,),
            patterns=("direct_claim_relations",),
        )

        self.assertEqual([hit.object_id for hit in result], [42])
        self.assertTrue(store.last_diagnostics["fallback_used"])
        self.assertTrue(store.last_diagnostics["fallback_succeeded"])
        self.assertEqual(store.last_diagnostics["primary_error_type"], "RuntimeError")
        self.assertNotIn("secret-user-query-body", repr(store.last_diagnostics))
