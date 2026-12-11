"""Isolated P1 regressions: companion assets, login locks, readiness and leases."""
import io
import zipfile
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from fastapi import HTTPException, Response, UploadFile
from PIL import Image
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.database import Base
from app.models.agent import AgentJob
from app.models.material import Material
from app.models.user import User
from app.routers import auth, materials
from app.services import account_deletion, account_export, material_service
from app.services.account_data_graph import OwnershipError
from app.services.agent_job_recovery_service import recover_expired_agent_kernel_jobs
from app.utils.utc import utc_now_db


@pytest_asyncio.fixture
async def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("MNEMOX_DATA_DIR", str(tmp_path / "data"))
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/test.db")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory.begin() as db:
        db.add_all([User(id=i, username=f"owner{i}", username_key=f"owner{i}",
                         email=f"owner{i}@example.com", hashed_password="old-hash") for i in (1, 2)])
        await db.flush()
        db.add_all([Material(id=i * 10, user_id=i, title=f"m{i}", content="text") for i in (1, 2)])
    auth._failed_logins.clear()
    yield factory, tmp_path / "data" / "uploads"
    auth._failed_logins.clear()
    await engine.dispose()


def png():
    output = io.BytesIO()
    Image.new("RGB", (2, 2)).save(output, format="PNG")
    return output.getvalue()


@pytest.mark.asyncio
async def test_missing_get_does_not_create_and_glob_is_literal(isolated, monkeypatch):
    factory, uploads = isolated
    # Missing assets now query separately uploaded owned image materials.
    async def missing_asset(path):
        async with factory() as db:
            return await materials.get_material_asset(10, path, db, SimpleNamespace(id=1))
    with pytest.raises(HTTPException) as error:
        await missing_asset("missing.png")
    assert error.value.status_code == 404
    assert not (uploads / "material_assets").exists()
    folder = materials._material_assets_dir(10, create=True) / "nested"
    folder.mkdir()
    (folder / "a.png").write_bytes(png())
    with pytest.raises(HTTPException):
        await missing_asset("[a-z].png")
    literal = folder / "[a-z].png"
    literal.write_bytes(png())
    response = await missing_asset("[a-z].png")
    assert response.path == literal
    (folder / "safe.svg").write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg"/>')
    response = await missing_asset("safe.svg")
    assert response.headers["Content-Security-Policy"] == "default-src 'none'; sandbox"


@pytest.mark.asyncio
async def test_upload_validates_magic_pixels_and_svg(isolated, monkeypatch):
    _, uploads = isolated
    monkeypatch.setattr(materials, "get_owned_row", AsyncMock())
    async def upload(data, path):
        return await materials.upload_material_asset(
            10, path, UploadFile(io.BytesIO(data), filename=path), None, SimpleNamespace(id=1))
    for data, path in [(b"not an image", "x.png"), (b"\x89PNG\r\n\x1a\ncorrupt", "x.jpg"),
                       (b"<html/>", "x.svg"), (b"<!DOCTYPE svg><svg/>", "x.svg"),
                       (b"<svg>", "x.svg")]:
        with pytest.raises(HTTPException):
            await upload(data, path)
    monkeypatch.setattr(settings, "MAX_IMAGE_PIXELS", 1)
    with pytest.raises(HTTPException):
        await upload(png(), "bomb.png")
    assert not (uploads / "material_assets").exists()
    monkeypatch.setattr(settings, "MAX_IMAGE_PIXELS", 100)
    assert (await upload(png(), "ok.png"))["ok"]
    # Real raster images with mismatched extensions (e.g. web-saved PNG/WebP named .jpg) are accepted safely.
    assert (await upload(png(), "mismatched.jpg"))["ok"]
    assert (await upload(b'<svg xmlns="http://www.w3.org/2000/svg"/>', "ok.svg"))["ok"]


@pytest.mark.asyncio
async def test_export_includes_only_owned_assets_and_enforces_budget(isolated, tmp_path, monkeypatch):
    factory, uploads = isolated
    for mid in (10, 20):
        folder = uploads / "material_assets" / str(mid) / "images"
        folder.mkdir(parents=True)
        (folder / "x.png").write_bytes(png())
    destination = tmp_path / "export.zip"
    async with factory() as db:
        _, manifest = await account_export.write_zip(db, 1, destination)
    with zipfile.ZipFile(destination) as archive:
        assert "files/material_assets/10/images/x.png" in archive.namelist()
        assert not any("material_assets/20/" in name for name in archive.namelist())
    assert manifest["files"]["material_assets"] == 1
    # Trigger a budget failure specifically while visiting companion assets.
    original = account_export.zip_disk_file
    def over_budget(archive, source, member, budget):
        monkeypatch.setattr(settings, "ACCOUNT_EXPORT_MAX_BYTES", 1)
        return original(archive, source, member, budget)
    monkeypatch.setattr(account_export, "zip_disk_file", over_budget)
    async with factory() as db:
        with pytest.raises(OwnershipError):
            await account_export.write_zip(db, 1, destination)


@pytest.mark.asyncio
async def test_export_rejects_linked_assets(isolated, tmp_path):
    factory, uploads = isolated
    folder = uploads / "material_assets" / "10"
    folder.mkdir(parents=True)
    (folder / "linked.png").symlink_to(tmp_path / "outside")
    async with factory() as db:
        with pytest.raises(OwnershipError):
            await account_export.write_zip(db, 1, tmp_path / "export.zip")


@pytest.mark.asyncio
async def test_deletion_journal_collects_and_clears_assets(isolated, monkeypatch):
    factory, uploads = isolated
    for mid in (10, 20):
        folder = uploads / "material_assets" / str(mid)
        folder.mkdir(parents=True)
        (folder / "x.png").write_bytes(png())
    monkeypatch.setattr(account_deletion, "clear_user_projections", AsyncMock())
    monkeypatch.setattr(account_deletion, "verify_user_projections_empty", AsyncMock())
    intent = await account_deletion.start_deletion(1, factory=factory)
    result = await account_deletion.resume_deletion(intent["deletion_id"], factory=factory)
    assert result["status"] == "completed"
    entry = account_deletion.read_latest()[intent["deletion_id"]]
    assert "material_assets/10" in entry["file_paths"]
    assert not (uploads / "material_assets" / "10").exists()
    assert (uploads / "material_assets" / "20" / "x.png").exists()


@pytest.mark.asyncio
async def test_material_delete_assets_and_symlink_safety(isolated, tmp_path, monkeypatch):
    factory, uploads = isolated
    folder = uploads / "material_assets" / "10"
    folder.mkdir(parents=True)
    (folder / "x.png").write_bytes(png())
    monkeypatch.setattr(material_service, "forget_material_concepts", AsyncMock())
    monkeypatch.setattr(material_service, "delete_source", AsyncMock())
    async with factory() as db:
        service = material_service.MaterialService(db)
        service.projections.prepare_forget = AsyncMock()
        service.projections.forget = AsyncMock(return_value={"status": "deleted"})
        assert await service.delete_material(10, 1)
    assert not folder.exists()
    outside = tmp_path / "outside"
    outside.mkdir()
    marker = outside / "keep"
    marker.write_text("safe")
    folder.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError):
        material_service.delete_material_assets(10)
    with pytest.raises(OwnershipError):
        account_deletion._verified_material_path("material_assets/10")
    with pytest.raises(HTTPException):
        materials._material_assets_dir(10, create=True)
    assert marker.read_text() == "safe"


@pytest.mark.asyncio
@pytest.mark.parametrize("mutation,expected", [(None, 200), ("password", 401), ("inactive", 401), ("locked", 429)])
async def test_login_verifies_without_transaction_and_rechecks_row(isolated, monkeypatch, mutation, expected):
    factory, _ = isolated
    async with factory() as db:
        async def verify(fn, password, hashed):
            assert not db.in_transaction()
            assert hashed == "old-hash"
            if mutation:
                async with factory.begin() as other:
                    user = await other.get(User, 1)
                    if mutation == "password":
                        user.hashed_password = "changed"
                    elif mutation == "inactive":
                        user.is_active = False
                    else:
                        user.login_locked_until = utc_now_db() + timedelta(minutes=5)
            return True
        monkeypatch.setattr(auth, "run_in_threadpool", verify)
        if expected == 200:
            assert (await auth.login(Response(), SimpleNamespace(username="owner1", password="pw"), db)).access_token
        else:
            with pytest.raises(HTTPException) as error:
                await auth.login(Response(), SimpleNamespace(username="owner1", password="pw"), db)
            assert error.value.status_code == expected


def test_failed_login_buckets_bounded_expired_and_oldest_evicted(monkeypatch):
    monkeypatch.setattr(auth, "MAX_FAILED_LOGIN_BUCKETS", 3)
    auth._failed_logins.clear()
    clock = [1000.0]
    monkeypatch.setattr(auth.time, "monotonic", lambda: clock[0])
    for i in range(10):
        clock[0] += 1
        auth._record_failed_login(f"random-{i}")
        assert len(auth._failed_logins) <= 3
    assert set(auth._failed_logins) == {"random-7", "random-8", "random-9"}
    clock[0] += settings.AUTH_ACCOUNT_WINDOW_SECONDS + 1
    auth._record_failed_login("fresh")
    assert set(auth._failed_logins) == {"fresh"}
    auth._failed_logins.clear()


@pytest.mark.asyncio
async def test_readiness_status_preserves_legacy_health(monkeypatch):
    from app import main
    monkeypatch.setattr(main, "_outbox_worker_allowed", lambda: True)
    monkeypatch.setattr(main.app.state, "projection_outbox_worker", None, raising=False)
    assert await main.health_live() == {"status": "ok"}
    assert await main.health() == {"status": "degraded"}
    assert (await main.health_ready()).status_code == 503
    for name in ("projection_outbox_worker", "external_connector_worker", "agent_runtime_worker",
                 "knowledge_extraction_worker", "knowledge_projection_worker", "chapter_prep_worker"):
        monkeypatch.setattr(main.app.state, name, SimpleNamespace(snapshot=lambda: {"running": True}), raising=False)
    assert (await main.health_ready()).status_code == 200


@pytest.mark.asyncio
async def test_proactive_expired_leases_recovered_only_once(isolated):
    factory, _ = isolated
    now = utc_now_db().replace(microsecond=0)
    async with factory.begin() as db:
        for name, agent, status, expiry in [
            ("expired", "proactive_ai", "running", now - timedelta(seconds=1)),
            ("fresh", "proactive_ai", "running", now + timedelta(seconds=300)),
            ("legacy", "proactive_ai", "running", None),
            ("done", "proactive_ai", "completed", now - timedelta(seconds=1)),
            ("other", "other", "running", now - timedelta(seconds=1)),
        ]:
            db.add(AgentJob(id=name, user_id=1, agent=agent, task="judge", status=status,
                            lease_expires_at=expiry, started_at=now))
    async with factory.begin() as db:
        assert await recover_expired_agent_kernel_jobs(db, now=now) == 1
        assert await recover_expired_agent_kernel_jobs(db, now=now) == 0
    async with factory() as db:
        job = await db.get(AgentJob, "expired")
        assert job.status == "failed" and job.lease_expires_at is None
        assert (await db.get(AgentJob, "fresh")).status == "running"


@pytest.mark.asyncio
async def test_proactive_reservation_has_lease_and_late_settlement_cannot_revive(isolated):
    from app.services.coach_proactive_judgement import _reserve_model_call, _settle
    factory, _ = isolated
    now = utc_now_db().replace(microsecond=0)
    async with factory.begin() as db:
        job = await _reserve_model_call(db, 1, now, "UTC", "test-window", "medium", 1200)
        assert job is not None
        job_id = job.id
        assert (job.lease_expires_at - now).total_seconds() == max(
            120, settings.AGENT_RUNTIME_USER_TIMEOUT_SECONDS * 2)
        job.lease_expires_at = now - timedelta(seconds=1)
    async with factory.begin() as db:
        assert await recover_expired_agent_kernel_jobs(db, now=now) == 1
    await _settle(factory, 1, job_id, True, {"decision": "suggest"})
    async with factory() as db:
        assert (await db.get(AgentJob, job_id)).status == "failed"
