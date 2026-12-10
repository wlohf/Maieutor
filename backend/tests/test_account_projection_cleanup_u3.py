"""Unit tests for SQL-native account projection cleanup (ChromaDB/Neo4j removed)."""
from __future__ import annotations

import unittest

from app.services.account_projection_cleanup import (
    clear_user_projections,
    verify_user_projections_empty,
)


class AccountProjectionCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_clear_user_projections_reports_sql_native(self) -> None:
        result = await clear_user_projections(42)
        self.assertTrue(result["sql_native"])
        self.assertEqual(result["chroma"]["remaining"], 0)
        self.assertEqual(result["neo4j"]["remaining"], 0)

    async def test_verify_user_projections_empty_is_idempotent(self) -> None:
        await verify_user_projections_empty(42)
