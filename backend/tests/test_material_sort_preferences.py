"""Tests for MaterialSortPreference migration, service, REST API, and multi-user isolation."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from fastapi import FastAPI, Header
from sqlalchemy import create_engine, inspect
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import app.models  # noqa: F401 - register all ORM tables
from app import database
from app.auth import get_current_user
from app.database import Base, get_db
from app.models import MaterialSortPreference
from app.models.user import User
from app.routers import folder_mindmaps, materials as materials_router
from app.services.material_sort_service import (
    DEFAULT_SORT_MODE,
    VALID_SORT_MODES,
    update_material_sort_preference,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]
PREV_REV = "20261220_110"
CURR_REV = "20261226_111"


def _alembic_config(db_path: Path) -> Config:
    return database._alembic_config(f"sqlite+aiosqlite:///{db_path.as_posix()}")


def _sqlite_exec(db_path: Path, sql: str, params: tuple = ()):
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("PRAGMA foreign_keys=ON")
        with conn:
            return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def _build_test_app(session_factory) -> FastAPI:
    app = FastAPI()
    # Mirror main.py mount order: folder_mindmaps MUST precede materials /{material_id}
    app.include_router(folder_mindmaps.router, prefix="/api/materials")
    app.include_router(materials_router.router, prefix="/api/materials")

    async def db_dep():
        async with session_factory() as db:
            try:
                yield db
            except Exception:
                await db.rollback()
                raise

    async def user_dep(x_user: int = Header()):
        return SimpleNamespace(id=x_user)

    app.dependency_overrides[get_db] = db_dep
    app.dependency_overrides[get_current_user] = user_dep
    return app


async def _make_env(tmp_path: Path, name: str):
    engine = create_async_engine(f"sqlite+aiosqlite:///{(tmp_path / name).as_posix()}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as db:
        u1 = User(username="alice", email="alice@example.invalid", hashed_password="h", is_active=True)
        u2 = User(username="bob", email="bob@example.invalid", hashed_password="h", is_active=True)
        db.add_all([u1, u2])
        await db.commit()
        u1_id, u2_id = int(u1.id), int(u2.id)
    return engine, sessions, u1_id, u2_id


# ---------------------------------------------------------------------------
# 1. Alembic migration 20261226_111 upgrade / downgrade / re-upgrade
# ---------------------------------------------------------------------------


def test_alembic_migration_20261226_111_upgrade_downgrade_and_reupgrade(tmp_path: Path):
    cfg_check = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg_check.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    heads = ScriptDirectory.from_config(cfg_check).get_heads()
    assert CURR_REV in heads

    db_path = tmp_path / "sort_prefs_migration.sqlite"
    config = _alembic_config(db_path)

    # Upgrade fresh DB all the way through 20261226_111
    command.upgrade(config, CURR_REV)

    sync_engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        insp = inspect(sync_engine)
        tables = set(insp.get_table_names())
        assert "material_sort_preferences" in tables

        cols = {col["name"] for col in insp.get_columns("material_sort_preferences")}
        assert cols == {"id", "user_id", "folder_path", "sort_mode", "created_at", "updated_at"}

        uniques = {uc["name"]: uc["column_names"] for uc in insp.get_unique_constraints("material_sort_preferences")}
        assert uniques.get("uq_material_sort_prefs_user_folder") == ["user_id", "folder_path"]

        indexes = {idx["name"] for idx in insp.get_indexes("material_sort_preferences")}
        assert "ix_material_sort_prefs_user" in indexes
    finally:
        sync_engine.dispose()

    # Verify defaults, uniqueness, and ON DELETE CASCADE in SQLite
    _sqlite_exec(
        db_path,
        "INSERT INTO users (id, username, email, hashed_password) VALUES (1, 'u1', 'u1@example.test', 'h')",
    )
    _sqlite_exec(
        db_path,
        "INSERT INTO material_sort_preferences (user_id) VALUES (1)",
    )
    assert _sqlite_exec(
        db_path,
        "SELECT folder_path, sort_mode FROM material_sort_preferences WHERE user_id = 1",
    ) == [("", "name_asc")]

    with pytest.raises(sqlite3.IntegrityError):
        _sqlite_exec(
            db_path,
            "INSERT INTO material_sort_preferences (user_id, folder_path, sort_mode) VALUES (1, '', 'name_desc')",
        )

    _sqlite_exec(db_path, "DELETE FROM users WHERE id = 1")
    assert _sqlite_exec(db_path, "SELECT COUNT(*) FROM material_sort_preferences") == [(0,)]

    # Downgrade to 20261220_110 drops only material_sort_preferences
    command.downgrade(config, PREV_REV)
    sync_engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        tables = set(inspect(sync_engine).get_table_names())
        assert "material_sort_preferences" not in tables
        assert {"users", "materials", "material_distillations"} <= tables
    finally:
        sync_engine.dispose()

    # Re-upgrade cleanly restores the table
    command.upgrade(config, CURR_REV)
    sync_engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        assert "material_sort_preferences" in set(inspect(sync_engine).get_table_names())
    finally:
        sync_engine.dispose()


# ---------------------------------------------------------------------------
# 2. GET & PUT /api/materials/sort-preferences
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sort_preferences_get_default_and_put_crud(tmp_path: Path):
    engine, sessions, u1_id, _ = await _make_env(tmp_path, "sort_crud.sqlite")
    try:
        app = _build_test_app(sessions)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            headers = {"x-user": str(u1_id)}

            # Default when no rows exist
            res = await client.get("/api/materials/sort-preferences", headers=headers)
            assert res.status_code == 200, res.text
            assert res.json() == {"default_sort": "name_asc", "folder_sorts": {}}

            # Update global default
            res = await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"folder_path": "", "sort_mode": "created_desc"},
            )
            assert res.status_code == 200, res.text
            assert res.json() == {"default_sort": "created_desc", "folder_sorts": {}}

            # Reset global default via null -> name_asc
            res = await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"folder_path": None, "sort_mode": None},
            )
            assert res.status_code == 200, res.text
            assert res.json() == {"default_sort": "name_asc", "folder_sorts": {}}

            # Update global default again, then reset via "inherit"
            res = await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"sort_mode": "created_asc"},
            )
            assert res.status_code == 200
            assert res.json()["default_sort"] == "created_asc"

            res = await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"folder_path": "", "sort_mode": "inherit"},
            )
            assert res.status_code == 200
            assert res.json()["default_sort"] == "name_asc"

            # Set per-folder overrides (including slash normalization)
            res = await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"folder_path": "旋风讲义", "sort_mode": "created_desc"},
            )
            assert res.status_code == 200
            assert res.json() == {
                "default_sort": "name_asc",
                "folder_sorts": {"旋风讲义": "created_desc"},
            }

            res = await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"folder_path": "数学/微积分", "sort_mode": "name_desc"},
            )
            assert res.status_code == 200
            assert res.json() == {
                "default_sort": "name_asc",
                "folder_sorts": {
                    "数学 / 微积分": "name_desc",
                    "旋风讲义": "created_desc",
                },
            }

            # Upsert existing folder override
            res = await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"folder_path": "数学 / 微积分", "sort_mode": "created_asc"},
            )
            assert res.status_code == 200
            assert res.json()["folder_sorts"]["数学 / 微积分"] == "created_asc"

            # Clear folder override via sort_mode: null
            res = await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"folder_path": "数学 / 微积分", "sort_mode": None},
            )
            assert res.status_code == 200
            assert res.json() == {
                "default_sort": "name_asc",
                "folder_sorts": {"旋风讲义": "created_desc"},
            }

            # Clear folder override via sort_mode: "inherit"
            res = await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"folder_path": "旋风讲义", "sort_mode": "inherit"},
            )
            assert res.status_code == 200
            assert res.json() == {"default_sort": "name_asc", "folder_sorts": {}}

            # Reject invalid sort_mode with 422
            bad = await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"folder_path": "旋风讲义", "sort_mode": "popularity_desc"},
            )
            assert bad.status_code == 422

        # Service-level invalid sort_mode raises ValueError
        async with sessions() as db:
            assert DEFAULT_SORT_MODE == "name_asc"
            assert VALID_SORT_MODES == (
                "name_asc",
                "name_desc",
                "updated_desc",
                "updated_asc",
                "created_desc",
                "created_asc",
            )
            with pytest.raises(ValueError):
                await update_material_sort_preference(
                    db, u1_id, folder_path="数学", sort_mode="bogus_mode"
                )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_sort_preferences_updated_time_modes_round_trip(tmp_path: Path):
    engine, sessions, u1_id, _ = await _make_env(tmp_path, "sort_updated_modes.sqlite")
    try:
        app = _build_test_app(sessions)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            headers = {"x-user": str(u1_id)}

            # Global default: updated_desc round-trip
            res = await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"folder_path": "", "sort_mode": "updated_desc"},
            )
            assert res.status_code == 200, res.text
            assert res.json() == {"default_sort": "updated_desc", "folder_sorts": {}}

            res = await client.get("/api/materials/sort-preferences", headers=headers)
            assert res.status_code == 200, res.text
            assert res.json() == {"default_sort": "updated_desc", "folder_sorts": {}}

            # Global default: updated_asc round-trip
            res = await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"folder_path": "", "sort_mode": "updated_asc"},
            )
            assert res.status_code == 200, res.text
            assert res.json() == {"default_sort": "updated_asc", "folder_sorts": {}}

            # Per-folder overrides: updated_desc and updated_asc (with path normalization)
            res = await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"folder_path": "课程", "sort_mode": "updated_desc"},
            )
            assert res.status_code == 200, res.text
            assert res.json() == {
                "default_sort": "updated_asc",
                "folder_sorts": {"课程": "updated_desc"},
            }

            res = await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"folder_path": "数学/微积分", "sort_mode": "updated_asc"},
            )
            assert res.status_code == 200, res.text
            assert res.json() == {
                "default_sort": "updated_asc",
                "folder_sorts": {
                    "数学 / 微积分": "updated_asc",
                    "课程": "updated_desc",
                },
            }

            # GET persists both global and per-folder updated_* modes cleanly
            res = await client.get("/api/materials/sort-preferences", headers=headers)
            assert res.status_code == 200, res.text
            assert res.json() == {
                "default_sort": "updated_asc",
                "folder_sorts": {
                    "数学 / 微积分": "updated_asc",
                    "课程": "updated_desc",
                },
            }

            # Upsert updated_desc -> updated_asc and clear via inherit
            res = await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"folder_path": "课程", "sort_mode": "updated_asc"},
            )
            assert res.status_code == 200, res.text
            assert res.json()["folder_sorts"]["课程"] == "updated_asc"

            res = await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"folder_path": "课程", "sort_mode": "inherit"},
            )
            assert res.status_code == 200, res.text
            assert res.json() == {
                "default_sort": "updated_asc",
                "folder_sorts": {"数学 / 微积分": "updated_asc"},
            }
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 3. POST /api/materials/sort-preferences/remap
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sort_preferences_remap_rename_overwrite_nested_and_delete(tmp_path: Path):
    engine, sessions, u1_id, _ = await _make_env(tmp_path, "sort_remap.sqlite")
    try:
        app = _build_test_app(sessions)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            headers = {"x-user": str(u1_id)}

            # Seed global default + nested folders + sibling prefix-trap folder + underscore-wildcard trap
            await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"folder_path": "", "sort_mode": "created_desc"},
            )
            for path, mode in [
                ("数学", "name_desc"),
                ("数学 / 微积分", "created_asc"),
                ("数学 / 微积分 / 极限", "name_asc"),
                ("数学建模", "created_desc"),
                ("01_高数", "name_desc"),
                ("01X高数", "created_asc"),
            ]:
                r = await client.put(
                    "/api/materials/sort-preferences",
                    headers=headers,
                    json={"folder_path": path, "sort_mode": mode},
                )
                assert r.status_code == 200

            # 1) Rename "数学" -> "高等数学" remaps folder & all nested subfolders, leaves "数学建模" untouched
            res = await client.post(
                "/api/materials/sort-preferences/remap",
                headers=headers,
                json={"old_path": "数学", "new_path": "高等数学"},
            )
            assert res.status_code == 200, res.text
            assert res.json() == {
                "default_sort": "created_desc",
                "folder_sorts": {
                    "01X高数": "created_asc",
                    "01_高数": "name_desc",
                    "数学建模": "created_desc",
                    "高等数学": "name_desc",
                    "高等数学 / 微积分": "created_asc",
                    "高等数学 / 微积分 / 极限": "name_asc",
                },
            }

            # 2) Wildcard safety: renaming "01_高数" must NOT match "01X高数"
            res = await client.post(
                "/api/materials/sort-preferences/remap",
                headers=headers,
                json={"old_path": "01_高数", "new_path": "01_高等数学"},
            )
            assert res.status_code == 200
            assert res.json()["folder_sorts"]["01X高数"] == "created_asc"
            assert res.json()["folder_sorts"]["01_高等数学"] == "name_desc"
            assert "01_高数" not in res.json()["folder_sorts"]

            # 3) Overwriting a pre-existing target path succeeds without unique constraint failure
            await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"folder_path": "归档", "sort_mode": "name_asc"},
            )
            await client.put(
                "/api/materials/sort-preferences",
                headers=headers,
                json={"folder_path": "归档 / 微积分", "sort_mode": "name_asc"},
            )
            res = await client.post(
                "/api/materials/sort-preferences/remap",
                headers=headers,
                json={"old_path": "高等数学", "new_path": "归档"},
            )
            assert res.status_code == 200, res.text
            sorts = res.json()["folder_sorts"]
            assert sorts["归档"] == "name_desc"
            assert sorts["归档 / 微积分"] == "created_asc"
            assert sorts["归档 / 微积分 / 极限"] == "name_asc"
            assert "高等数学" not in sorts

            # 4) Self-nested move ("归档" -> "归档 / 微积分") does not hit intermediate unique collision
            res = await client.post(
                "/api/materials/sort-preferences/remap",
                headers=headers,
                json={"old_path": "归档", "new_path": "归档 / 微积分"},
            )
            assert res.status_code == 200, res.text
            sorts = res.json()["folder_sorts"]
            assert sorts["归档 / 微积分"] == "name_desc"
            assert sorts["归档 / 微积分 / 微积分"] == "created_asc"
            assert sorts["归档 / 微积分 / 微积分 / 极限"] == "name_asc"
            assert "归档" not in sorts

            # 5) Delete folder & descendants via new_path=None
            res = await client.post(
                "/api/materials/sort-preferences/remap",
                headers=headers,
                json={"old_path": "归档/微积分", "new_path": None},
            )
            assert res.status_code == 200, res.text
            assert res.json() == {
                "default_sort": "created_desc",
                "folder_sorts": {
                    "01X高数": "created_asc",
                    "01_高等数学": "name_desc",
                    "数学建模": "created_desc",
                },
            }

            # 6) Delete folder via new_path=""
            res = await client.post(
                "/api/materials/sort-preferences/remap",
                headers=headers,
                json={"old_path": "数学建模", "new_path": ""},
            )
            assert res.status_code == 200
            assert "数学建模" not in res.json()["folder_sorts"]
            # Global default preserved
            assert res.json()["default_sort"] == "created_desc"

            # 7) Whitespace-only old_path is a safe no-op (never wipes global default)
            res = await client.post(
                "/api/materials/sort-preferences/remap",
                headers=headers,
                json={"old_path": "   ", "new_path": None},
            )
            assert res.status_code == 200
            assert res.json()["default_sort"] == "created_desc"
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 4. Strict multi-user isolation & ownership guard
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_sort_preferences_strict_multi_user_isolation(tmp_path: Path):
    engine, sessions, u1_id, u2_id = await _make_env(tmp_path, "sort_isolation.sqlite")
    try:
        app = _build_test_app(sessions)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            h1 = {"x-user": str(u1_id)}
            h2 = {"x-user": str(u2_id)}

            # User A configures global & folder sorts
            await client.put(
                "/api/materials/sort-preferences",
                headers=h1,
                json={"folder_path": "", "sort_mode": "created_desc"},
            )
            await client.put(
                "/api/materials/sort-preferences",
                headers=h1,
                json={"folder_path": "数学", "sort_mode": "name_desc"},
            )
            await client.put(
                "/api/materials/sort-preferences",
                headers=h1,
                json={"folder_path": "数学 / 微积分", "sort_mode": "created_asc"},
            )

            # User B sees clean defaults — zero leakage from User A
            res_b = await client.get("/api/materials/sort-preferences", headers=h2)
            assert res_b.status_code == 200
            assert res_b.json() == {"default_sort": "name_asc", "folder_sorts": {}}

            # User B configures different preferences for the exact same folder paths
            await client.put(
                "/api/materials/sort-preferences",
                headers=h2,
                json={"folder_path": "", "sort_mode": "name_desc"},
            )
            await client.put(
                "/api/materials/sort-preferences",
                headers=h2,
                json={"folder_path": "数学", "sort_mode": "created_asc"},
            )

            # User A remaps/deletes "数学" — must NOT affect User B
            await client.post(
                "/api/materials/sort-preferences/remap",
                headers=h1,
                json={"old_path": "数学", "new_path": None},
            )
            res_a = await client.get("/api/materials/sort-preferences", headers=h1)
            assert res_a.json() == {"default_sort": "created_desc", "folder_sorts": {}}

            res_b = await client.get("/api/materials/sort-preferences", headers=h2)
            assert res_b.json() == {
                "default_sort": "name_desc",
                "folder_sorts": {"数学": "created_asc"},
            }

        # Owner-required flush guard rejects missing user_id
        async with sessions() as db:
            db.add(MaterialSortPreference(folder_path="数学", sort_mode="name_asc"))
            with pytest.raises(ValueError, match="MaterialSortPreference.user_id is required"):
                await db.flush()
            await db.rollback()
    finally:
        await engine.dispose()
