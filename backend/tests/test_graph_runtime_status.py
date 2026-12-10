from __future__ import annotations

import unittest
from unittest.mock import Mock, patch


class _Store:
    def __init__(self, health: dict):
        self._health = health

    async def health(self) -> dict:
        return dict(self._health)


class GraphRuntimeStatusTests(unittest.IsolatedAsyncioTestCase):
    async def test_sql_backend_is_ready_without_projection_gate(self) -> None:
        from app.services.graph_runtime_status_service import graph_runtime_status

        db = Mock()
        with patch(
            "app.services.graph_runtime_status_service.create_graph_store",
            return_value=_Store({"ok": True, "backend": "sql", "authoritative": True}),
        ):
            status = await graph_runtime_status(db, user_id=7)

        self.assertEqual(status["selected_backend"], "sql")
        self.assertEqual(status["effective_backend"], "sql")
        self.assertFalse(status["projection_required"])
        self.assertTrue(status["primary_ready"])
        self.assertTrue(status["serving_ready"])
        self.assertIsNone(status["projection"])

    async def test_store_failure_reports_unavailable_without_leaking_error_body(self) -> None:
        from app.services.graph_runtime_status_service import graph_runtime_status

        db = Mock()
        with patch(
            "app.services.graph_runtime_status_service.create_graph_store",
            side_effect=RuntimeError("secret-db-details"),
        ):
            status = await graph_runtime_status(db, user_id=7)

        self.assertFalse(status["primary_ready"])
        self.assertFalse(status["serving_ready"])
        self.assertEqual(status["health"]["error_type"], "RuntimeError")
        self.assertNotIn("secret-db-details", repr(status))
