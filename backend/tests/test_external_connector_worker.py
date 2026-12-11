"""TASK-01D runtime recovery, isolation, and reversible indexes."""
from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from alembic import command
from sqlalchemy import inspect, select, text, update
from test_external_connector_api import (  # noqa: F401
    BASE, code, connector_api, create_connection, event_payload, login, receipt_rows,
)
from test_external_connector_migration import (  # noqa: F401
    INBOX, REVISION, _add_user, _config, _connection, _engine, _receipt,
    isolated_database_url, migrated_database, migrated_database_url,
)
from test_external_focus_projection import _claim, _ledger_counts, _project, _reserve

from app import database, main
from app.config import Settings, settings
from app.models.external_connector import ConnectorConnection, ExternalEventInbox
from app.models.learning_event import LearningEvent
from app.services import external_focus_projection as projection
from app.services import external_inbox_queue as queue
from app.services import learning_event_service as events
from app.services.external_connector_worker import ExternalConnectorWorker
from app.utils.utc import utc_now_db

pytestmark = pytest.mark.asyncio
OPS_URL = "/internal/outbox/external-connector/metrics"


async def test_index_roundtrip_retains_v75_inbox_rows(isolated_database_url):
    config = _config(isolated_database_url)
    await asyncio.to_thread(command.upgrade, config, REVISION)
    connection_id, receipt_id = str(uuid4()), str(uuid4())
    due = utc_now_db() + timedelta(seconds=30)
    indexes = {
        "ix_external_event_inbox_due": ["status", "next_retry_at", "lease_expires_at", "received_at", "id"],
        "ix_external_event_inbox_owner_received": ["user_id", "received_at"],
    }

    async with _engine(isolated_database_url) as engine:
        async with engine.begin() as db:
            await _add_user(db, 1)
            await db.execute(_connection(id=connection_id))
            await db.execute(_receipt(
                1, connection_id, id=receipt_id, status="processing",
                lease_token="persistent-synthetic-lease", lease_expires_at=due, retry_count=2,
            ))
            row_before = (await db.execute(select(INBOX))).one()

        for migrate, target in (
            (command.upgrade, "20261118_76"),
            (command.downgrade, REVISION),
            (command.upgrade, "20261118_76"),
        ):
            await asyncio.to_thread(migrate, config, target)
            async with engine.connect() as db:
                assert await db.scalar(text("SELECT version_num FROM alembic_version")) == target
                assert (await db.execute(select(INBOX))).one() == row_before
                actual = await db.run_sync(lambda conn: {
                    index["name"]: index["column_names"] for index in inspect(conn).get_indexes(INBOX.name)
                })
                present = {key: actual[key] for key in indexes if key in actual}
                assert present == ({} if target == REVISION else indexes)


async def test_switches_and_startup_recover_without_client_replay(connector_api, monkeypatch):
    api = connector_api
    for name in ("EXTERNAL_CONNECTOR_INGEST_ENABLED", "EXTERNAL_CONNECTOR_WORKER_ENABLED"):
        assert Settings.model_fields[name].default is False
        monkeypatch.setattr(settings, name, False)
    for name in ("RAG_ENABLED", "MCP_ENABLED", "OUTBOX_WORKER_ENABLED", "KNOWLEDGE_V2_ENABLED",
                 "COACH_IDLE_DIGEST_ENABLED", "AGENT_RUNTIME_SCHEDULER_ENABLED"):
        monkeypatch.setattr(settings, name, False)
    monkeypatch.setattr(database, "async_session_maker", api.sessions)
    monkeypatch.setattr(main, "init_db", AsyncMock())
    monkeypatch.setattr(settings, "EXTERNAL_CONNECTOR_WORKER_POLL_INTERVAL_SECONDS", 0.01)

    async def close_db():
        worker = main.app.state.external_connector_worker
        assert worker is None or not worker.snapshot()["running"]

    monkeypatch.setattr(main, "close_db", close_db)
    connection_id = (await create_connection(api))["id"]
    url = f"{BASE}/{connection_id}/events"

    async with main.app.router.lifespan_context(main.app):
        blocked = await api.client.post(url, json=event_payload(), headers=login())
        assert blocked.status_code == 503 and code(blocked) == "CONNECTOR_INGEST_DISABLED"
        assert await receipt_rows(api) == []

        monkeypatch.setattr(settings, "EXTERNAL_CONNECTOR_INGEST_ENABLED", True)
        first = await api.client.post(url, json=event_payload("recover-lease"), headers=login())
        second = await api.client.post(url, json=event_payload("recover-accepted"), headers=login())
        assert first.status_code == second.status_code == 202
        assert await _ledger_counts(api) == (0, 0)
        assert main.app.state.external_connector_worker is None

    abandoned_id = first.json()["receipt_id"]
    await _claim(api, abandoned_id)
    async with api.sessions.begin() as db:
        await db.execute(update(ExternalEventInbox).where(ExternalEventInbox.id == abandoned_id)
                         .values(lease_expires_at=utc_now_db() - timedelta(seconds=1)))
    monkeypatch.setattr(settings, "EXTERNAL_CONNECTOR_INGEST_ENABLED", False)
    monkeypatch.setattr(settings, "EXTERNAL_CONNECTOR_WORKER_ENABLED", True)

    async def wait_for_projection():
        while await _ledger_counts(api) != (2, 2):
            await asyncio.sleep(0.01)

    async with main.app.router.lifespan_context(main.app):
        await asyncio.wait_for(wait_for_projection(), timeout=5)
        worker = main.app.state.external_connector_worker
        assert (await api.client.get("/health")).json() == {"status": "ok"}
        response = await api.client.get(f"{url}/{abandoned_id}", headers=login())
        assert response.status_code == 200 and response.json()["status"] == "processed"
        blocked = await api.client.post(url, json=event_payload("blocked"), headers=login())
        assert blocked.status_code == 503
    assert not worker.snapshot()["running"]
    assert {row.id: (row.status, row.retry_count, row.lease_token) for row in await receipt_rows(api)} == {
        abandoned_id: ("processed", 2, None), second.json()["receipt_id"]: ("processed", 1, None),
    }


async def test_parallel_workers_drain_bounded_batches_once_per_owner(connector_api):
    api = connector_api
    owners = {}
    for user_id in (1, 2):
        connection_id = (await create_connection(api, user_id=user_id))["id"]
        for index in range(20):
            receipt = await _reserve(api, connection_id, f"focus-{index}", user_id=user_id)
            owners[receipt.receipt_id] = user_id

    workers = [ExternalConnectorWorker(api.sessions, batch_size=7) for _ in range(2)]
    processed = 0
    for _ in range(4):
        batches = await asyncio.gather(*(worker.run_once() for worker in workers))
        assert all(batch["claimed"] == batch["processed"] <= 7 for batch in batches)
        processed += sum(batch["processed"] for batch in batches)
    assert processed == 40
    assert await _ledger_counts(api) == (40, 40)
    async with api.sessions() as db:
        ledger = (await db.scalars(select(LearningEvent))).all()
    assert {row.extra_metadata[projection.INBOX_METADATA_KEY]: row.user_id for row in ledger} == owners
    assert all(row.status == "processed" and row.retry_count == 1 for row in await receipt_rows(api))


@pytest.mark.parametrize("isolated_database_url", ["postgresql"], indirect=True)
async def test_claim_skips_a_locked_oldest_receipt(connector_api):
    api = connector_api
    connection_id = (await create_connection(api))["id"]
    oldest = await _reserve(api, connection_id, "oldest")
    later = await _reserve(api, connection_id, "later")
    async with api.sessions.begin() as db:
        await db.execute(select(ExternalEventInbox.id).where(ExternalEventInbox.id == oldest.receipt_id)
                         .with_for_update())
        claim = await asyncio.wait_for(_claim(api, later.receipt_id), timeout=2)
    assert await _project(api, claim) == "processed"
    assert (await ExternalConnectorWorker(api.sessions).run_once())["processed"] == 1
    assert await _ledger_counts(api) == (2, 2)


@pytest.fixture
def projection_clock(monkeypatch):
    now = utc_now_db()

    def clock():
        return now

    def advance(seconds):
        nonlocal now
        now += timedelta(seconds=seconds)
        return now

    monkeypatch.setattr(queue, "utc_now_db", clock)
    monkeypatch.setattr(projection, "utc_now_db", clock)
    return clock, advance


async def test_expiry_mid_projection_rolls_back_and_old_fence_cannot_write(
    connector_api, monkeypatch, projection_clock,
):
    api = connector_api
    clock, advance = projection_clock
    receipt = await _reserve(api, (await create_connection(api))["id"])
    expired = await _claim(api, receipt.receipt_id)
    enqueue = events._ensure_projection_outbox

    async def overrun(db, event):
        await enqueue(db, event)
        advance(31)

    with monkeypatch.context() as fault:
        fault.setattr(events, "_ensure_projection_outbox", overrun)
        with pytest.raises(projection.ExternalLeaseLost):
            await _project(api, expired)
    assert await _ledger_counts(api) == (0, 0)
    assert (await receipt_rows(api))[0].lease_expires_at < clock()

    current = await _claim(api, receipt.receipt_id)
    assert current.lease_token != expired.lease_token and current.attempt == 2
    assert await _project(api, expired) == "fenced"
    async with api.sessions.begin() as db:
        assert await queue.record_external_projection_failure(
            db, expired, max_attempts=5, retry_base_seconds=5,
        ) == "fenced"
    assert (await receipt_rows(api))[0].lease_token == current.lease_token
    assert await _project(api, current) == "processed"
    assert await _ledger_counts(api) == (1, 1)


async def test_backoff_and_dead_letter_survive_worker_replacement(connector_api, monkeypatch, projection_clock, caplog):
    api = connector_api
    clock, advance = projection_clock
    await _reserve(api, (await create_connection(api))["id"])
    enqueue = events._ensure_projection_outbox

    async def fail(db, event):
        await enqueue(db, event)
        raise RuntimeError("private inbox data: synthetic-only")

    monkeypatch.setattr(events, "_ensure_projection_outbox", fail)
    for attempt, delay in ((1, 5), (2, 10)):
        worker = ExternalConnectorWorker(api.sessions, max_attempts=3)
        assert (await worker.run_once())["retry_scheduled"] == 1
        (row,) = await receipt_rows(api)
        assert (row.status, row.retry_count, row.last_error_code) == ("failed", attempt, "PROJECTION_ERROR")
        assert row.next_retry_at == clock() + timedelta(seconds=delay)
        assert row.lease_token is row.lease_expires_at is None
        advance(delay - 1)
        assert (await worker.run_once())["claimed"] == 0
        advance(1)
    worker = ExternalConnectorWorker(api.sessions, max_attempts=3)
    assert (await worker.run_once())["dead_lettered"] == 1
    (row,) = await receipt_rows(api)
    assert (row.status, row.retry_count, row.last_error_code) == ("failed", 3, "PROJECTION_RETRY_EXHAUSTED")
    assert row.next_retry_at is row.lease_token is row.lease_expires_at is None
    advance(60 * 60)
    assert (await worker.run_once())["claimed"] == 0
    assert await _ledger_counts(api) == (0, 0)
    assert "private inbox data" not in caplog.text


async def test_expired_final_claim_is_marked_terminal(connector_api, projection_clock):
    api = connector_api
    _, advance = projection_clock
    receipt = await _reserve(api, (await create_connection(api))["id"])
    await _claim(api, receipt.receipt_id)
    advance(31)
    result = await ExternalConnectorWorker(api.sessions, max_attempts=1).run_once()
    assert result["dead_lettered"] == 1 and result["claimed"] == 0
    (row,) = await receipt_rows(api)
    assert (row.status, row.retry_count, row.last_error_code) == ("failed", 1, "PROJECTION_RETRY_EXHAUSTED")
    assert row.lease_token is row.lease_expires_at is row.next_retry_at is None
    assert await _ledger_counts(api) == (0, 0)


async def test_pause_parks_an_inflight_receipt_and_allows_other_owners(connector_api):
    api = connector_api
    alice = (await create_connection(api))["id"]
    bob = (await create_connection(api, user_id=2))["id"]
    receipt = await _reserve(api, alice)
    claim = await _claim(api, receipt.receipt_id)

    async def change_alice(status, revision):
        response = await api.client.patch(f"{BASE}/{alice}", headers=login(), json={
            "expected_consent_revision": revision, "status": status,
        })
        assert response.status_code == 200

    await change_alice("paused", 1)
    assert await _project(api, claim) == "paused"
    await _reserve(api, bob, user_id=2)
    worker = ExternalConnectorWorker(api.sessions)
    assert (await worker.run_once())["processed"] == 1
    rows = {row.user_id: row for row in await receipt_rows(api)}
    assert (rows[1].status, rows[1].retry_count, rows[1].lease_token) == ("accepted", 0, None)
    assert rows[2].status == "processed"
    await change_alice("active", 2)
    assert (await worker.run_once())["processed"] == 1
    assert await _ledger_counts(api) == (2, 2)


async def test_revocation_cancels_pending_work_without_resurrection(connector_api, projection_clock):
    api = connector_api
    connection_id = (await create_connection(api))["id"]
    url = f"{BASE}/{connection_id}"
    worker = ExternalConnectorWorker(api.sessions)
    complete = await _reserve(api, connection_id, "history")
    assert (await worker.run_once())["processed"] == 1
    failed = await _reserve(api, connection_id, "scheduled")
    failed_claim = await _claim(api, failed.receipt_id)
    async with api.sessions.begin() as db:
        await queue.record_external_projection_failure(db, failed_claim, max_attempts=5, retry_base_seconds=5)
    abandoned = await _reserve(api, connection_id, "in-flight")
    abandoned_claim = await _claim(api, abandoned.receipt_id)
    body = event_payload("pending")
    response = await api.client.post(f"{url}/events", headers=login(), json=body)
    assert response.status_code == 202
    pending_id = response.json()["receipt_id"]

    assert (await api.client.delete(url, headers=login())).status_code == 204
    assert await _project(api, abandoned_claim) == "fenced"
    replay = await api.client.patch(url, headers=login(), json={
        "expected_consent_revision": 2, "status": "active", "confirm_focus_ingest": True,
    })
    assert replay.status_code == 200
    _, advance = projection_clock
    advance(60)
    assert (await worker.run_once())["claimed"] == 0
    rows = {row.id: row for row in await receipt_rows(api)}
    assert rows[complete.receipt_id].status == "processed"
    for receipt_id in (failed.receipt_id, abandoned.receipt_id, pending_id):
        row = rows[receipt_id]
        assert row.status == "revoked"
        assert row.lease_token is row.lease_expires_at is row.next_retry_at is None
    duplicate = await api.client.post(f"{url}/events", headers=login(), json=body)
    assert duplicate.status_code == 200 and duplicate.json()["status"] == "revoked"
    assert await _ledger_counts(api) == (1, 1)


async def test_reconsent_discards_pending_receipts_from_pre_worker_revocation(connector_api):
    api = connector_api
    connection_id = (await create_connection(api))["id"]
    receipt = await _reserve(api, connection_id, "legacy-pending")
    async with api.sessions.begin() as db:
        # Reproduce the persisted v75 state after a soft revocation.
        await db.execute(update(ConnectorConnection).where(ConnectorConnection.id == connection_id).values(
            status="revoked", allowed_capabilities=[], consent_revision=2, revoked_at=utc_now_db(),
        ))
    response = await api.client.patch(f"{BASE}/{connection_id}", headers=login(), json={
        "expected_consent_revision": 2, "status": "active", "confirm_focus_ingest": True,
    })
    assert response.status_code == 200 and response.json()["status"] == "active"
    assert (await ExternalConnectorWorker(api.sessions).run_once())["claimed"] == 0
    (row,) = await receipt_rows(api)
    assert (row.id, row.status, row.last_error_code) == (receipt.receipt_id, "revoked", "CONNECTION_REVOKED")
    assert await _ledger_counts(api) == (0, 0)


async def test_account_quota_is_atomic_across_connections(connector_api, monkeypatch):
    api = connector_api
    monkeypatch.setattr(settings, "EXTERNAL_CONNECTOR_USER_RATE_PER_MINUTE", 2)
    alice_ids = [(await create_connection(api))["id"] for _ in range(4)]
    bob_id = (await create_connection(api, user_id=2))["id"]
    body = event_payload("shared-external-id")

    async def submit(connection_id, user_id=1):
        return await api.client.post(f"{BASE}/{connection_id}/events", headers=login(user_id), json=body)

    responses = await asyncio.gather(*(submit(connection_id) for connection_id in alice_ids))
    assert sorted(r.status_code for r in responses) == [202, 202, 429, 429]
    for connection_id, response in zip(alice_ids, responses, strict=True):
        if response.status_code == 202:
            duplicate = await submit(connection_id)
            assert duplicate.status_code == 200 and duplicate.json()["receipt_id"] == response.json()["receipt_id"]
        else:
            assert code(response) == "RATE_LIMITED" and response.headers["Retry-After"] == "60"
    assert (await submit(bob_id, user_id=2)).status_code == 202
    assert sorted(row.user_id for row in await receipt_rows(api)) == [1, 1, 2]


async def test_ops_metrics_expose_only_authorized_aggregate_counts(connector_api, monkeypatch, projection_clock):
    api = connector_api
    clock, advance = projection_clock
    monkeypatch.setattr(settings, "EXTERNAL_CONNECTOR_WORKER_ENABLED", False)
    monkeypatch.setattr(settings, "OUTBOX_OPS_TOKEN", "")
    monkeypatch.setattr(settings, "OUTBOX_ALERT_BACKLOG_COUNT_THRESHOLD", 2)
    monkeypatch.setattr(settings, "OUTBOX_ALERT_BACKLOG_AGE_SECONDS", 40)
    connection_id = (await create_connection(api))["id"]
    first = await _reserve(api, connection_id, "private-focus-id")
    claim = await _claim(api, first.receipt_id)
    await _reserve(api, connection_id, "second-private-focus-id")
    async with api.sessions.begin() as db:
        await db.execute(update(ExternalEventInbox).values(received_at=clock()))
    advance(40)

    headers = {"X-Mnemox-Ops-Token": "ops-test-token"}
    assert (await api.client.get(OPS_URL, headers=headers)).status_code == 404
    monkeypatch.setattr(settings, "OUTBOX_OPS_TOKEN", "ops-test-token")
    for invalid in ({}, {"X-Mnemox-Ops-Token": "invalid"}, [(b"x-mnemox-ops-token", b"\xe9")]):
        assert (await api.client.get(OPS_URL, headers=invalid)).status_code == 404

    response = await api.client.get(OPS_URL, headers=headers)
    assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
    lines = response.text.splitlines()
    assert 'mnemox_external_inbox_receipts{state="accepted"} 1' in lines
    assert 'mnemox_external_inbox_receipts{state="processing"} 1' in lines
    assert "mnemox_external_inbox_due 2" in lines
    assert "mnemox_external_inbox_expired_leases 1" in lines
    assert "mnemox_external_inbox_oldest_due_age_seconds 40" in lines
    assert "mnemox_external_inbox_worker_enabled 0" in lines
    assert 'mnemox_external_inbox_alert{code="expired_lease"} 1' in lines
    assert 'mnemox_external_inbox_alert{code="backlog_age"} 1' in lines
    assert 'mnemox_external_inbox_alert{code="dead_letter"} 0' in lines
    assert 'mnemox_external_inbox_alert{code="worker_unhealthy"} 0' in lines
    monkeypatch.setattr(settings, "CHAPTER_PREP_WORKER_ENABLED", False)
    assert (await api.client.get("/health")).json() == {"status": "ok"}
    monkeypatch.setattr(settings, "EXTERNAL_CONNECTOR_WORKER_ENABLED", True)
    assert (await api.client.get("/health")).json() == {"status": "degraded"}
    worker_down = await api.client.get(OPS_URL, headers=headers)
    assert 'mnemox_external_inbox_alert{code="worker_unhealthy"} 1' in worker_down.text
    assert (await ExternalConnectorWorker(api.sessions, max_attempts=1).run_once())["dead_lettered"] == 1
    drained = await api.client.get(OPS_URL, headers=headers)
    assert 'mnemox_external_inbox_alert{code="dead_letter"} 1' in drained.text
    assert 'mnemox_external_inbox_alert{code="expired_lease"} 0' in drained.text
    assert 'mnemox_external_inbox_alert{code="backlog_age"} 0' in drained.text
    for private in (first.receipt_id, connection_id, claim.lease_token, "private-focus-id", "pomodoro:23"):
        assert private is not None and private not in response.text
