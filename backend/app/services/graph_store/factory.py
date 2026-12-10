"""GraphStore factory.

PostgreSQL / SQLite (`SqlGraphStore`) is the unified canonical graph store.
The storage-neutral `GraphStore` protocol remains intact so another backend can
be plugged in later if scale ever requires it.
"""
from sqlalchemy.ext.asyncio import AsyncSession

from app.services.graph_store.base import GraphStore
from app.services.graph_store.sql_store import SqlGraphStore


def create_graph_store(db: AsyncSession) -> GraphStore:
    return SqlGraphStore(db)
