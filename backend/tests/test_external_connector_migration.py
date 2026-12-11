"""Exercise revision 75 and its SQL constraints on isolated SQLite and PostgreSQL."""
import asyncio
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import pytest_asyncio
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import delete, event, func, inspect, select, text, update
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from app import database
from app.models.external_connector import ConnectorConnection, ExternalEventInbox
from app.models.goal import Goal
from app.models.learner_model import ProjectionOutbox
from app.models.learning_event import LearningEvent
from app.models.note import Note
from app.models.oauth import OAuthGrant
from app.models.sync import SyncReceipt
from app.models.user import User
from app.utils.utc import to_db_utc, utc_now_db

PREVIOUS = "20261117_74"
REVISION = "20261117_75"
PG_URL_ENV = "MNEMOX_TASK01A_POSTGRES_URL"
PG_TEST_ACCOUNT = "mnemox_task01a"
CONNECTIONS = ConnectorConnection.__table__
INBOX = ExternalEventInbox.__table__
NEW_TABLES = {CONNECTIONS.name, INBOX.name}
SOURCE_TIMESTAMP = datetime(2026, 11, 17, 9, tzinfo=timezone(timedelta(hours=8)))
SOURCE_UTC = to_db_utc(SOURCE_TIMESTAMP)


@pytest.fixture(params=("sqlite", "postgresql"))
def isolated_database_url(request, tmp_path):
    if request.param == "sqlite":
        yield URL.create("sqlite+aiosqlite", database=str(tmp_path / "task01a.db"))
        return

    test_url = os.environ.get(PG_URL_ENV)
    if not test_url:
        pytest.skip(f"Set {PG_URL_ENV} to run against a disposable PostgreSQL instance")
    server = make_url(test_url)
    socket = server.query.get("host")
    if not (
        server.drivername == "postgresql+asyncpg"
        and server.host is None
        and server.port is None
        and server.username == server.database == PG_TEST_ACCOUNT
        and set(server.query) == {"host"}
        and isinstance(socket, str)
        and Path(socket).is_absolute()
    ):
        pytest.fail(f"{PG_URL_ENV} must use the dedicated {PG_TEST_ACCOUNT} database and a local socket")

    database_name = f"task01a_{uuid4().hex}"

    async def database_ddl(sql):
        engine = create_async_engine(server, isolation_level="AUTOCOMMIT", poolclass=NullPool)
        try:
            async with engine.connect() as conn:
                assert await conn.scalar(text("SHOW listen_addresses")) == ""
                await conn.exec_driver_sql(sql)
        finally:
            await engine.dispose()

    asyncio.run(database_ddl(f"CREATE DATABASE {database_name}"))
    try:
        yield server.set(database=database_name)
    finally:
        asyncio.run(database_ddl(f"DROP DATABASE {database_name}"))


def _config(url):
    return database._alembic_config(url.render_as_string(hide_password=False))


@asynccontextmanager
async def _engine(url):
    is_sqlite = url.get_backend_name() == "sqlite"
    connect_args = {} if is_sqlite else {"server_settings": {"timezone": "UTC"}}
    engine = create_async_engine(url, connect_args=connect_args, poolclass=NullPool)
    if is_sqlite:
        event.listen(engine.sync_engine, "connect", database._configure_sqlite_connection)
    try:
        yield engine
    finally:
        await engine.dispose()


@pytest.fixture
def migrated_database_url(isolated_database_url):
    command.upgrade(_config(isolated_database_url), "head")
    return isolated_database_url


@pytest_asyncio.fixture
async def migrated_database(migrated_database_url):
    async with _engine(migrated_database_url) as engine:
        yield engine


async def _add_user(conn, user_id):
    await conn.execute(
        User.__table__.insert().values(
            id=user_id, username=f"task01a-user-{user_id}",
            email=f"task01a-{user_id}@example.test", hashed_password="test-hash", is_active=True,
        )
    )


def _connection(user_id=1, *, source_hash="a" * 64, **changes):
    values = dict(
        user_id=user_id, provider_type="generic",
        source_identity_hash=source_hash, display_name="Synthetic external source",
    )
    values.update(changes)
    return CONNECTIONS.insert().values(values)


def _receipt(user_id, connection_id, **changes):
    values = dict(
        user_id=user_id, connection_id=connection_id, external_event_id="focus-1",
        event_kind="behavior.focus_completed", payload_hash="b" * 64, occurred_at=SOURCE_UTC,
    )
    values.update(changes)
    return INBOX.insert().values(values)


async def _reject(engine, statement):
    with pytest.raises(IntegrityError):
        async with engine.begin() as conn:
            await conn.execute(statement)


def test_revision_extends_the_existing_chain():
    revisions = ScriptDirectory.from_config(database._alembic_config())
    assert len(revisions.get_heads()) == 1
    assert revisions.get_revision(REVISION).down_revision == PREVIOUS


def _schema_diffs(conn):
    def include_object(obj, name, type_, _reflected, _compare_to):
        table_name = name if type_ == "table" else obj.table.name
        return table_name in NEW_TABLES

    # Raw inserts below verify defaults. PostgreSQL's JSON type has no equality
    # operator for Alembic's generic server-default comparison.
    context = MigrationContext.configure(conn, opts={"include_object": include_object})
    return compare_metadata(context, database.Base.metadata)


@pytest.mark.asyncio
async def test_empty_database_upgrade_matches_metadata_and_applies_defaults(migrated_database):
    async with migrated_database.begin() as conn:
        assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == database._alembic_head_revision()
        assert NEW_TABLES <= set(await conn.run_sync(lambda c: inspect(c).get_table_names()))
        assert await conn.run_sync(_schema_diffs) == []
        if conn.dialect.name == "sqlite":
            assert await conn.scalar(text("PRAGMA foreign_keys")) == 1
            assert (await conn.execute(text("PRAGMA foreign_key_check"))).all() == []

        await _add_user(conn, 1)
        # Bypass ORM defaults so these assertions cover the actual migrated DDL.
        connection_id = str(uuid4())
        await conn.execute(
            text(
                "INSERT INTO connector_connections (id, user_id, provider_type, source_identity_hash, display_name) "
                "VALUES (:id, 1, 'generic', :digest, 'Raw source fixture')"
            ),
            {"id": connection_id, "digest": "a" * 64},
        )
        await conn.execute(
            text(
                "INSERT INTO external_event_inbox "
                "(id, user_id, connection_id, external_event_id, event_kind, payload_hash, occurred_at) "
                "VALUES (:id, 1, :connection, 'raw-focus-1', 'behavior.focus_completed', :digest, :occurred_at)"
            ).bindparams(occurred_at=SOURCE_UTC),
            {"id": str(uuid4()), "connection": connection_id, "digest": "b" * 64},
        )
        connector = (await conn.execute(select(CONNECTIONS))).one()
        receipt = (await conn.execute(select(INBOX))).one()

        assert (connector.status, connector.allowed_capabilities, connector.consent_revision) == ("active", [], 1)
        assert (receipt.status, receipt.schema_version, receipt.retry_count) == ("accepted", 1, 0)
        assert receipt.occurred_at == datetime(2026, 11, 17, 1)
        for value in (connector.created_at, connector.updated_at, receipt.received_at):
            assert value.tzinfo is None
            assert abs(value - utc_now_db()) < timedelta(seconds=30)
        assert receipt.processed_at is receipt.lease_expires_at is receipt.next_retry_at is None
        assert receipt.safe_payload is receipt.payload_ref is None


async def _history_snapshot(engine):
    from sqlalchemy import MetaData, Table
    table_names = [model.__table__.name for model in (User, Goal, Note, OAuthGrant, SyncReceipt, LearningEvent, ProjectionOutbox)]
    async with engine.connect() as conn:
        def _reflect(sync_conn):
            meta = MetaData()
            return [Table(name, meta, autoload_with=sync_conn) for name in table_names]
        tables = await conn.run_sync(_reflect)
        return {
            table.name: (await conn.execute(select(table).order_by(table.c.id))).mappings().all()
            for table in tables
        }


@pytest.mark.asyncio
async def test_upgrade_downgrade_and_reupgrade_preserve_revision_74_data(isolated_database_url):
    config = _config(isolated_database_url)
    await asyncio.to_thread(command.upgrade, config, PREVIOUS)
    async with _engine(isolated_database_url) as engine:
        async with engine.begin() as conn:
            before_tables = set(await conn.run_sync(lambda c: inspect(c).get_table_names()))
            assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == PREVIOUS
            assert not (before_tables & NEW_TABLES)
            await _add_user(conn, 1)
            await conn.execute(Goal.__table__.insert().values(user_id=1, title="Historical goal"))
            await conn.execute(Note.__table__.insert().values(user_id=1, title="Historical note", content="retain me"))
            await conn.execute(OAuthGrant.__table__.insert().values(
                user_id=1, client_id="test-client", client_name="Test client",
                scopes="mnemox.read mnemox.sync", resource="https://example.test/mcp",
                lifetime_days=30, created_at=SOURCE_UTC, last_used_at=SOURCE_UTC,
            ))
            await conn.execute(SyncReceipt.__table__.insert().values(
                user_id=1, idempotency_key=str(uuid4()), method="POST", path="/api/notes",
                fingerprint="a" * 64, status_code=201, response_body='{"id": 1}',
            ))
            await conn.execute(LearningEvent.__table__.insert().values(
                user_id=1, event_type="study.duration", dedupe_key="historical-focus",
                event_data={"duration_seconds": 1200}, timestamp=SOURCE_UTC,
            ))
        before_rows = await _history_snapshot(engine)

        await asyncio.to_thread(command.upgrade, config, REVISION)
        assert await _history_snapshot(engine) == before_rows
        async with engine.begin() as conn:
            assert set(await conn.run_sync(lambda c: inspect(c).get_table_names())) == before_tables | NEW_TABLES
            connection_id = await conn.scalar(_connection().returning(CONNECTIONS.c.id))
            receipt_id = await conn.scalar(_receipt(1, connection_id).returning(INBOX.c.id))
            assert str(UUID(connection_id)) == connection_id
            assert str(UUID(receipt_id)) == receipt_id

        await asyncio.to_thread(command.downgrade, config, PREVIOUS)
        async with engine.connect() as conn:
            assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == PREVIOUS
            assert set(await conn.run_sync(lambda c: inspect(c).get_table_names())) == before_tables
        assert await _history_snapshot(engine) == before_rows

        await asyncio.to_thread(command.upgrade, config, REVISION)
        assert await _history_snapshot(engine) == before_rows
        async with engine.connect() as conn:
            assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == REVISION
            assert await conn.scalar(select(func.count()).select_from(CONNECTIONS)) == 0
            assert await conn.scalar(select(func.count()).select_from(INBOX)) == 0


@pytest.mark.asyncio
async def test_failed_upgrade_rolls_back_new_ddl_and_can_be_retried(isolated_database_url):
    config = _config(isolated_database_url)
    await asyncio.to_thread(command.upgrade, config, PREVIOUS)
    async with _engine(isolated_database_url) as engine:
        async with engine.begin() as conn:
            await _add_user(conn, 1)
            # Force failure at the final DDL statement, after both tables were created.
            await conn.execute(text("CREATE INDEX ix_external_event_inbox_owner_connection_received ON users (id)"))
        with pytest.raises(DBAPIError, match="ix_external_event_inbox_owner_connection_received"):
            await asyncio.to_thread(command.upgrade, config, REVISION)

        async with engine.begin() as conn:
            assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == PREVIOUS
            assert not (NEW_TABLES & set(await conn.run_sync(lambda c: inspect(c).get_table_names())))
            assert await conn.scalar(select(User.username)) == "task01a-user-1"
            await conn.execute(text("DROP INDEX ix_external_event_inbox_owner_connection_received"))

        await asyncio.to_thread(command.upgrade, config, REVISION)
        async with engine.connect() as conn:
            assert await conn.scalar(text("SELECT version_num FROM alembic_version")) == REVISION
            assert NEW_TABLES <= set(await conn.run_sync(lambda c: inspect(c).get_table_names()))
            assert await conn.scalar(select(User.username)) == "task01a-user-1"


@pytest.mark.asyncio
async def test_database_enforces_owner_links_and_account_cascade(migrated_database):
    async with migrated_database.begin() as conn:
        await _add_user(conn, 1)
        await _add_user(conn, 2)
        first = await conn.scalar(_connection(1).returning(CONNECTIONS.c.id))
        second = await conn.scalar(_connection(2).returning(CONNECTIONS.c.id))
        first_receipt = await conn.scalar(_receipt(1, first).returning(INBOX.c.id))
        await conn.execute(_receipt(2, second))

    await _reject(migrated_database, _connection(None, source_hash="c" * 64))
    await _reject(migrated_database, _connection(999, source_hash="c" * 64))
    await _reject(migrated_database, _receipt(None, first, external_event_id="missing-owner"))
    await _reject(migrated_database, _receipt(1, str(uuid4())))
    await _reject(migrated_database, _receipt(1, second))
    await _reject(migrated_database, update(INBOX).where(INBOX.c.id == first_receipt).values(user_id=2))
    await _reject(migrated_database, update(INBOX).where(INBOX.c.id == first_receipt).values(connection_id=second))
    await _reject(migrated_database, delete(CONNECTIONS).where(CONNECTIONS.c.id == first))

    async with migrated_database.begin() as conn:
        await conn.execute(update(CONNECTIONS).where(CONNECTIONS.c.id == first).values(
            status="revoked", revoked_at=utc_now_db(),
        ))
        assert await conn.scalar(select(INBOX.c.id).where(INBOX.c.user_id == 1)) == first_receipt
        await conn.execute(delete(User.__table__).where(User.id == 1))
        assert (await conn.scalars(select(CONNECTIONS.c.user_id))).all() == [2]
        assert (await conn.scalars(select(INBOX.c.user_id))).all() == [2]


@pytest.mark.asyncio
async def test_source_and_event_identity_uniqueness_is_scoped(migrated_database):
    async with migrated_database.begin() as conn:
        await _add_user(conn, 1)
        await _add_user(conn, 2)
        first = await conn.scalar(_connection(1).returning(CONNECTIONS.c.id))
        other_provider = await conn.scalar(_connection(1, provider_type="anki").returning(CONNECTIONS.c.id))
        other_account = await conn.scalar(_connection(2).returning(CONNECTIONS.c.id))
        await conn.execute(_receipt(1, first))
        await conn.execute(_receipt(1, other_provider))
        await conn.execute(_receipt(2, other_account))

    await _reject(migrated_database, _connection(1, display_name="Same source renamed"))
    await _reject(migrated_database, _receipt(1, first))
    await _reject(migrated_database, _receipt(1, first, event_kind="behavior.note_updated", payload_hash="c" * 64))
    async with migrated_database.connect() as conn:
        assert await conn.scalar(select(func.count()).select_from(INBOX)) == 3
        stored = (await conn.execute(select(INBOX.c.event_kind, INBOX.c.payload_hash).where(
            INBOX.c.connection_id == first,
        ))).one()
        assert stored == ("behavior.focus_completed", "b" * 64)


@pytest.mark.asyncio
async def test_database_rejects_invalid_lifecycle_fields_and_event_ids(migrated_database):
    limit_id = "学" * 255 + " "
    async with migrated_database.begin() as conn:
        await _add_user(conn, 1)
        connection_id = await conn.scalar(_connection().returning(CONNECTIONS.c.id))
        await conn.execute(_receipt(1, connection_id, external_event_id=limit_id))

    await _reject(migrated_database, _connection(source_hash="c" * 64, status="invalid"))
    await _reject(migrated_database, _connection(source_hash="c" * 64, consent_revision=0))
    for changes in (
        {"status": "invalid"}, {"retry_count": -1}, {"schema_version": 0},
        {"occurred_at": None}, {"external_event_id": ""}, {"external_event_id": "学" * 257},
        {"external_event_id": "学" * 256 + " "},
    ):
        await _reject(migrated_database, _receipt(1, connection_id, **changes))
    if migrated_database.dialect.name == "sqlite":
        await _reject(migrated_database, _receipt(1, connection_id, external_event_id=b"focus-bytes"))
        await _reject(migrated_database, _receipt(1, connection_id, external_event_id="a\0" + "b" * 256))
    async with migrated_database.connect() as conn:
        assert (await conn.scalars(select(INBOX.c.external_event_id))).all() == [limit_id]


@pytest.mark.parametrize("first_commits", (True, False), ids=("commit", "rollback"))
@pytest.mark.asyncio
async def test_two_transactions_contending_for_the_same_event(migrated_database, first_commits):
    async with migrated_database.begin() as conn:
        await _add_user(conn, 1)
        connection_id = await conn.scalar(_connection().returning(CONNECTIONS.c.id))

    started = asyncio.Event()

    async def competing_insert(conn):
        try:
            async with conn.begin():
                started.set()
                await conn.execute(_receipt(1, connection_id, payload_hash="c" * 64))
        except IntegrityError:
            return False
        return True

    async with migrated_database.connect() as first, migrated_database.connect() as second:
        async with first.begin() as transaction:
            await first.execute(_receipt(1, connection_id))
            contender = asyncio.create_task(competing_insert(second))
            try:
                await asyncio.wait_for(started.wait(), timeout=10)
                done, _ = await asyncio.wait({contender}, timeout=0.05)
                assert not done  # The second writer cannot succeed while the first holds the key.
                if first_commits:
                    await transaction.commit()
                else:
                    await transaction.rollback()
                assert await asyncio.wait_for(contender, timeout=10) is not first_commits
            finally:
                if not contender.done():
                    contender.cancel()
                    await asyncio.gather(contender, return_exceptions=True)

    async with migrated_database.connect() as conn:
        winner = "b" if first_commits else "c"
        assert (await conn.scalars(select(INBOX.c.payload_hash))).all() == [winner * 64]
        for table in (LearningEvent.__table__, ProjectionOutbox.__table__):
            assert await conn.scalar(select(func.count()).select_from(table)) == 0
