"""sql_effect(): the read/write classification every SQL-aware analyzer shares."""

from __future__ import annotations

import json
import textwrap

import pytest

from legacy2mcp.analysis.analyzers.common import sql_effect
from legacy2mcp.cli import main


@pytest.mark.parametrize("sql, expected", [
    ("SELECT * FROM orders", ("read", "orders", "SELECT")),
    ("DELETE FROM orders", ("write", "orders", "DELETE")),
    ("WITH o AS (SELECT id FROM orders) SELECT * FROM o", ("read", "orders", "WITH")),
    ("SELECT * FROM t WITH (NOLOCK)", ("read", "t", "SELECT")),
])
def test_plain_statements_and_read_only_ctes(sql, expected):
    assert sql_effect(sql) == expected


@pytest.mark.parametrize("sql, expected", [
    ("WITH old AS (SELECT id FROM orders) DELETE FROM invoices USING old", ("write", "invoices", "DELETE")),
    ("with s as (select 1) insert into audit select * from s", ("write", "audit", "INSERT")),
    ("WITH s AS (SELECT id FROM src) UPDATE orders SET paid = 1", ("write", "orders", "UPDATE")),
    ("WITH s AS (SELECT id FROM src) MERGE INTO orders USING s ON 1 = 1", ("write", "orders", "MERGE")),
    ("WITH a AS (SELECT 1), b(x) AS (SELECT 2) DELETE FROM orders", ("write", "orders", "DELETE")),
    ("WITH RECURSIVE t AS (SELECT 1 UNION ALL SELECT 2) DELETE FROM orders", ("write", "orders", "DELETE")),
    ("WITH t AS NOT MATERIALIZED (SELECT 1) DELETE FROM orders", ("write", "orders", "DELETE")),
    ("WITH [old rows] AS (SELECT id FROM src) DELETE FROM orders", ("write", "orders", "DELETE")),
    ("WITH `old` AS (SELECT id FROM src) DELETE FROM orders", ("write", "orders", "DELETE")),
    ("WITH s AS (SELECT ')' FROM src) DELETE FROM orders", ("write", "orders", "DELETE")),
    # PostgreSQL: the CTE itself writes, whatever the main statement does
    ("WITH gone AS (DELETE FROM orders RETURNING id) SELECT * FROM gone", ("write", "orders", "DELETE")),
])
def test_a_with_statement_that_writes_is_a_write(sql, expected):
    assert sql_effect(sql) == expected


@pytest.mark.parametrize("sql", [
    "WITH s AS (SELECT id FROM orders WHERE note = 'DELETE FROM x') SELECT * FROM s",
    "WITH s AS (SELECT id FROM orders /* DELETE FROM x */) SELECT * FROM s",
    "WITH s AS (SELECT id FROM orders) SELECT * FROM s FOR UPDATE",
    "WITH s AS (SELECT deleted, updated_at FROM orders) SELECT * FROM s",
    "WITH s AS (SELECT id FROM orders) (SELECT * FROM s)",
])
def test_write_words_that_are_not_statements_keep_a_cte_read_only(sql):
    assert sql_effect(sql) == ("read", "orders", "WITH")


def test_a_with_statement_that_cannot_be_followed_is_not_read_only():
    assert sql_effect("WITH s AS (SELECT id FROM orders") == ("unknown", "orders", "WITH")
    assert sql_effect("WITH {} AS (SELECT id FROM orders) DELETE FROM x") == ("unknown", "orders", "WITH")


@pytest.mark.parametrize("text", ["With order {} as requested", "with", "With love from us"])
def test_prose_starting_with_with_is_not_sql(text):
    assert sql_effect(text) is None


def test_a_route_that_deletes_through_a_cte_is_not_exposed_by_default(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(textwrap.dedent("""
        from flask import Flask

        app = Flask(__name__)

        @app.get("/purge")
        def purge():
            conn.execute("WITH old AS (SELECT id FROM orders) DELETE FROM orders WHERE id IN (SELECT id FROM old)")
    """), encoding="utf-8")
    (repo / "server.js").write_text(textwrap.dedent("""
        const app = require('express')();
        app.get('/purge-js', async (req, res) => {
          await db.query('WITH old AS (SELECT id FROM orders) DELETE FROM orders USING old');
          res.send('ok');
        });
    """), encoding="utf-8")
    out = tmp_path / "out"
    assert main(["analyze", str(repo), "--no-ai", "--out", str(out)]) in (None, 0)

    analysis = json.loads((out / "analysis.json").read_text(encoding="utf-8"))
    assert {f["name"]: f["risk"] for f in analysis["flows"]} == {
        "GET /purge": "high_risk", "GET /purge-js": "high_risk",
    }
    assert not any(t["include"] for t in analysis["tools"])
