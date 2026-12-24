"""
A Postgres connection is opened once and reused, so one failed call must not
break the calls after it. The first tests use a fake connection that behaves
like psycopg's: after a failed statement it refuses everything until it's
rolled back. The last ones run against a real Postgres, and are skipped unless
psycopg is installed and LEGACY2MCP_TEST_POSTGRES_DSN is set (see
test_db_procedures_live.py).
"""

from __future__ import annotations

import os
import uuid

import pytest

from legacy2mcp.adapters.base import AdapterError
from legacy2mcp.adapters.db_adapter import DbAdapter
from legacy2mcp.adapters.db_dialects import ColumnInfo, PostgresDialect
from legacy2mcp.config import DbAdapterSettings

DSN_ENV = "LEGACY2MCP_TEST_POSTGRES_DSN"


class FakeCursor:
    def __init__(self, conn):
        self._conn = conn
        self.description = [("id",)]

    def execute(self, sql, params):
        self._conn.execute(params)

    def fetchall(self):
        if "unreadable" in self._conn.pending:
            raise RuntimeError("can't read the result")
        return [(1,)]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakePsycopgConnection:
    """`bad` values are rejected like an invalid date, `drop` loses the connection."""

    def __init__(self):
        self.closed = False
        self.aborted = False
        self.executed = 0
        self.pending: list[object] = []
        self.saved: list[object] = []
        self.rollback_fails = False

    def cursor(self):
        if self.closed:
            raise RuntimeError("the connection is closed")
        return FakeCursor(self)

    def execute(self, params):
        self.executed += 1
        if self.aborted:
            raise RuntimeError("current transaction is aborted")
        if "drop" in params.values():
            self.closed = True
            raise RuntimeError("server closed the connection unexpectedly")
        if "bad" in params.values():
            self.aborted = True
            raise RuntimeError("invalid input syntax")
        self.pending += params.values()

    def commit(self):
        self.saved += self.pending
        self.pending = []

    def rollback(self):
        if self.closed:
            raise RuntimeError("the connection is closed")
        if self.rollback_fails:
            raise RuntimeError("rollback failed")
        self.aborted = False
        self.pending = []

    def close(self):
        self.closed = True


class FakePostgres(PostgresDialect):
    def __init__(self):
        super().__init__(allow_writes=True)
        self.connections: list[FakePsycopgConnection] = []
        self.down = False

    def connect(self, dsn, timeout_seconds):
        if self.down:
            raise RuntimeError("connection to db.internal as admin refused")
        self.connections.append(FakePsycopgConnection())
        return self.connections[-1]

    def introspect_columns(self, conn, table, db_schema):
        return [ColumnInfo(name="id", sql_type="text", nullable=False, has_default=False)]


@pytest.fixture()
def dialect():
    return FakePostgres()


@pytest.fixture()
def adapter(dialect, monkeypatch):
    monkeypatch.setenv("FAKE_DSN", "unused")
    settings = DbAdapterSettings.model_validate(
        {
            "dialect": "postgres",
            "dsn_env": "FAKE_DSN",
            "allow_write_operations": True,
            "tables": [{"name": "orders", "filterable_columns": ["id"], "operations": ["select", "insert"]}],
            "queries": [
                {"name": "by_id", "description": "d", "sql": "SELECT id FROM orders WHERE id = :id", "params": [
                    {"name": "id", "type": "string"}
                ]}
            ],
        }
    )
    adapter = DbAdapter("db", settings, dialect=dialect)
    adapter.discover_tools()
    return adapter


TOOLS = ["db_select_orders", "db_insert_orders", "db_query_by_id"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failing", TOOLS)
@pytest.mark.parametrize("next_tool", TOOLS)
async def test_a_rejected_statement_does_not_break_the_next_call(adapter, dialect, failing, next_tool):
    with pytest.raises(AdapterError, match="invalid input syntax"):
        await adapter.invoke(failing, {"id": "bad"})
    assert await adapter.invoke(next_tool, {"id": "1"})
    assert len(dialect.connections) == 1  # same connection, only rolled back


@pytest.mark.asyncio
async def test_a_write_reported_as_failed_is_not_saved_by_the_next_call(adapter, dialect):
    with pytest.raises(AdapterError, match="can't read the result"):
        await adapter.invoke("db_insert_orders", {"id": "unreadable"})
    await adapter.invoke("db_insert_orders", {"id": "2"})
    assert dialect.connections[0].saved == ["2"]


@pytest.mark.asyncio
async def test_a_connection_that_cannot_be_rolled_back_is_replaced(adapter, dialect):
    dialect.connections[0].rollback_fails = True
    with pytest.raises(AdapterError, match="invalid input syntax"):
        await adapter.invoke("db_select_orders", {"id": "bad"})
    assert dialect.connections[0].closed
    assert await adapter.invoke("db_select_orders", {}) == [{"id": 1}]
    assert len(dialect.connections) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_lost_connection_is_replaced_without_repeating_the_call(adapter, dialect, tool):
    # The first error is reported, not the one from rolling back a dead connection.
    with pytest.raises(AdapterError, match="server closed the connection"):
        await adapter.invoke(tool, {"id": "drop"})
    # It may have been a write that went through, so nothing is sent again.
    assert [c.executed for c in dialect.connections] == [1]

    assert await adapter.invoke(tool, {"id": "1"})
    assert [c.executed for c in dialect.connections] == [1, 1]


@pytest.mark.asyncio
async def test_calls_work_again_once_postgres_is_back(adapter, dialect):
    with pytest.raises(AdapterError):
        await adapter.invoke("db_select_orders", {"id": "drop"})
    dialect.down = True
    for _ in range(2):
        with pytest.raises(AdapterError, match="could not connect") as caught:
            await adapter.invoke("db_select_orders", {})
        assert "db.internal" not in str(caught.value) and "admin" not in str(caught.value)
    dialect.down = False
    assert await adapter.invoke("db_select_orders", {}) == [{"id": 1}]


# --- against a real Postgres --------------------------------------------------


@pytest.fixture()
def live(monkeypatch):
    psycopg = pytest.importorskip("psycopg")
    if not os.environ.get(DSN_ENV):
        pytest.skip(f"{DSN_ENV} is not set")
    schema = f"l2m_recovery_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(os.environ[DSN_ENV], autocommit=True) as admin:
        admin.execute(f'CREATE SCHEMA "{schema}"')
        admin.execute(f'CREATE TABLE "{schema}".orders (id integer PRIMARY KEY, created date)')
        admin.execute(f"INSERT INTO \"{schema}\".orders VALUES (1, '2026-01-31')")
        settings = DbAdapterSettings.model_validate(
            {
                "dialect": "postgres",
                "dsn_env": DSN_ENV,
                "allow_write_operations": True,
                "tables": [
                    {
                        "name": "orders",
                        "schema": schema,
                        "filterable_columns": ["id", "created"],
                        "operations": ["select", "insert"],
                    }
                ],
                "queries": [
                    {
                        "name": "set_date",
                        "description": "d",
                        "sql": f"UPDATE \"{schema}\".orders SET created = 'infinity' WHERE id = 1 RETURNING created",
                        "write": True,
                    }
                ],
            }
        )
        adapter = DbAdapter("db", settings)
        try:
            adapter.discover_tools()
            yield adapter, admin
        finally:
            adapter.close()
            admin.execute(f'DROP SCHEMA "{schema}" CASCADE')


@pytest.mark.asyncio
async def test_live_calls_work_after_an_invalid_date_and_a_duplicate_key(live):
    adapter, _ = live
    with pytest.raises(AdapterError, match="date"):
        await adapter.invoke("db_select_orders", {"created": "not a date"})
    with pytest.raises(AdapterError, match="duplicate key"):
        await adapter.invoke("db_insert_orders", {"id": 1})

    assert await adapter.invoke("db_insert_orders", {"id": 2}) == {"inserted": True}
    assert len(await adapter.invoke("db_select_orders", {})) == 2


@pytest.mark.asyncio
async def test_live_calls_work_after_the_server_ends_the_connection(live):
    adapter, admin = live
    admin.execute("SELECT pg_terminate_backend(%s)", (adapter._conn.info.backend_pid,))
    with pytest.raises(AdapterError):
        await adapter.invoke("db_select_orders", {})
    assert len(await adapter.invoke("db_select_orders", {})) == 1


@pytest.mark.asyncio
async def test_live_a_write_reported_as_failed_is_not_saved_by_the_next_call(live):
    adapter, _ = live
    # Python has no date for 'infinity', so the UPDATE runs but reading its result fails.
    with pytest.raises(AdapterError, match="infinity"):
        await adapter.invoke("db_query_set_date", {})
    assert await adapter.invoke("db_select_orders", {"created": "2026-01-31"})
