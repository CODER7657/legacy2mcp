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


@pytest.mark.parametrize("text", ["", ";", " ; ;", "; charset=utf-8", "text/html; charset=utf-8"])
def test_text_with_semicolons_that_is_not_sql(text):
    assert sql_effect(text) is None


def test_explain_analyze_with_nothing_after_it():
    assert sql_effect("EXPLAIN ANALYZE") == ("read", "EXPLAIN", "EXPLAIN")


@pytest.mark.parametrize("sql, expected", [
    ("EXPLAIN ANALYZE DELETE FROM orders", ("write", "orders", "DELETE")),
    ("explain analyze verbose update orders set paid = 1", ("write", "orders", "UPDATE")),
    ("EXPLAIN (ANALYZE, BUFFERS) DELETE FROM orders", ("write", "orders", "DELETE")),
    ("EXPLAIN ANALYZE WITH s AS (SELECT 1) DELETE FROM orders", ("write", "orders", "DELETE")),
    # without ANALYZE the statement is planned, not run
    ("EXPLAIN DELETE FROM orders", ("read", "orders", "EXPLAIN")),
    ("EXPLAIN (ANALYZE FALSE, COSTS) DELETE FROM orders", ("read", "orders", "EXPLAIN")),
    ("EXPLAIN QUERY PLAN DELETE FROM orders", ("read", "orders", "EXPLAIN")),
    ("EXPLAIN ANALYZE SELECT * FROM orders", ("read", "orders", "EXPLAIN")),
])
def test_explain_is_a_write_only_when_it_runs_one(sql, expected):
    assert sql_effect(sql) == expected


@pytest.mark.parametrize("sql, expected", [
    ("SELECT * INTO backup FROM orders", ("write", "backup", "SELECT INTO")),
    ("SELECT * INTO [dbo.backup] FROM orders", ("write", "dbo.backup", "SELECT INTO")),
    ('SELECT * INTO "backup" FROM orders', ("write", "backup", "SELECT INTO")),
    ("SELECT max(id) INTO UNLOGGED TABLE backup FROM orders", ("write", "backup", "SELECT INTO")),
    ("SELECT * INTO {name} FROM orders", ("write", "SELECT INTO", "SELECT INTO")),
    ("WITH s AS (SELECT id FROM orders) SELECT * INTO backup FROM s", ("write", "backup", "SELECT INTO")),
    ("SELECT * INTO OUTFILE '/tmp/x' FROM orders", ("write", "OUTFILE", "SELECT INTO")),
    ("SELECT * FROM orders INTO OUTFILE '/tmp/x'", ("write", "OUTFILE", "SELECT INTO")),
])
def test_select_into_a_table_or_file_is_a_write(sql, expected):
    assert sql_effect(sql) == expected


@pytest.mark.parametrize("sql", [
    "SELECT * INTO #recent FROM orders",
    "SELECT * INTO TEMP recent FROM orders",
    "SELECT id INTO @last FROM orders",
    "SELECT id, total INTO a, b FROM orders",
    "SELECT 'moved INTO backup FROM x' FROM orders",
    "SELECT id FROM orders -- INTO backup FROM x",
    "Select items into cart",
])
def test_other_uses_of_into_stay_read_only(sql):
    assert sql_effect(sql)[0] == "read"


@pytest.mark.parametrize("sql, expected", [
    ("SELECT 1; DELETE FROM orders", ("write", "orders", "DELETE")),
    ("SELECT id FROM src; /* purge */ DELETE FROM orders;", ("write", "orders", "DELETE")),
    ("WITH s AS (SELECT 1) SELECT * FROM s; DROP TABLE orders", ("write", "orders", "DROP")),
    ("INSERT INTO audit VALUES (1); DELETE FROM orders", ("write", "orders", "DELETE")),
    ("DELETE FROM orders; INSERT INTO audit VALUES (1)", ("write", "orders", "DELETE")),
    ("SELECT id FROM orders;", ("read", "orders", "SELECT")),
    ("SELECT id FROM orders; SELECT id FROM users", ("read", "orders", "SELECT")),
    ("SELECT id FROM orders WHERE note = '; DELETE FROM x'", ("read", "orders", "SELECT")),
    ("SELECT id FROM orders -- ; DELETE FROM x", ("read", "orders", "SELECT")),
    ("SELECT begin FROM orders; DELETE FROM orders", ("write", "orders", "DELETE")),
    # the DELETE is the trigger's body, not something this string runs
    ("CREATE TRIGGER t AFTER INSERT ON a BEGIN SELECT 1; DELETE FROM b; END", ("write", "b", "CREATE")),
])
def test_the_most_dangerous_of_several_statements_is_reported(sql, expected):
    assert sql_effect(sql) == expected


@pytest.mark.parametrize("sql", [
    "EXPLAIN ANALYZE DELETE FROM orders",
    "SELECT * INTO backup FROM orders",
    "SELECT 1; DELETE FROM orders",
])
def test_a_route_with_a_hidden_write_is_not_exposed_by_default(tmp_path, sql):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(textwrap.dedent(f"""
        from flask import Flask

        app = Flask(__name__)

        @app.get("/run")
        def run():
            conn.execute("{sql}")
    """), encoding="utf-8")
    out = tmp_path / "out"
    assert main(["analyze", str(repo), "--no-ai", "--out", str(out)]) in (None, 0)

    analysis = json.loads((out / "analysis.json").read_text(encoding="utf-8"))
    assert [f["risk"] for f in analysis["flows"]] != ["read_only"]
    assert not any(t["include"] for t in analysis["tools"])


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
