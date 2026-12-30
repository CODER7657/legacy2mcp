"""The read-only Google Sheets adapter (#519).

A small in-process server stands in for Google: it checks the service account's
sign-in and answers the two Sheets API calls the adapter makes. The real
`google-auth` session talks to it, with a key made for the test.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from flask import Flask, jsonify, request
from pydantic import ValidationError

from legacy2mcp import detect
from legacy2mcp.adapters.base import AdapterError
from legacy2mcp.adapters.google_sheets import adapter as module
from legacy2mcp.adapters.google_sheets.adapter import GoogleSheetsAdapter
from legacy2mcp.cli import main
from legacy2mcp.config import GoogleSheetsAdapterSettings, Legacy2McpConfig, load_config
from legacy2mcp.server import Legacy2McpApp
from tests.live_server import serve_app

pytest.importorskip("google.auth")

KEY_ENV = "TEST_SHEETS_KEY"
READONLY = "https://www.googleapis.com/auth/spreadsheets.readonly"

Q1 = [
    [],  # a blank first row: the header is the first non-empty row
    ["Order ID", "Customer", "Amount", "Paid", "Ordered"],
    [1001, "Acme Corp", 250.5, True, "2026-11-02"],
    [1002, "Globex", 99, False, "2026-11-15"],
    ["", ""],
    [1003, "acme corp", 1200, True, "2026-12-01"],
    [1004, "Initech", "", False, "2026-12-20"],
]


class FakeGoogle:
    """Spreadsheets as {id: {sheet title: rows}}, plus what was asked of it."""

    def __init__(self):
        self.books = {}
        self.grid_rows = 1000
        self.status = 200
        self.token_error = False
        self.scopes = []
        self.requests = []
        self.app = Flask("fake-google")
        self.app.post("/token")(self._token)
        self.app.get("/v4/spreadsheets/<book>")(self._spreadsheet)
        self.app.get("/v4/spreadsheets/<book>/values/<path:cells>")(self._values)

    def _token(self):
        if self.token_error:
            return jsonify(error="invalid_grant", error_description="Invalid JWT Signature."), 400
        claims = request.form["assertion"].split(".")[1]
        self.scopes.append(json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["scope"])
        return jsonify(access_token="fake-token", expires_in=3600, token_type="Bearer")

    def _refusal(self, book):
        assert request.headers["Authorization"] == "Bearer fake-token"
        status = self.status if self.status != 200 else (200 if book in self.books else 404)
        return None if status == 200 else (jsonify(error={"message": "detail from Google"}), status)

    def _spreadsheet(self, book):
        self.requests.append(("spreadsheet", book))
        return self._refusal(book) or jsonify(
            properties={"title": f"Title of {book}"},
            sheets=[
                {"properties": {"title": t, "sheetType": "GRID",
                                "gridProperties": {"rowCount": max(self.grid_rows, len(rows))}}}
                for t, rows in self.books[book].items()
            ] + [{"properties": {"title": "A chart", "sheetType": "OBJECT"}}],
        )

    def _values(self, book, cells):
        self.requests.append(("values", cells))
        refusal = self._refusal(book)
        if refusal:
            return refusal
        assert request.args["valueRenderOption"] == "UNFORMATTED_VALUE"
        assert request.args["dateTimeRenderOption"] == "FORMATTED_STRING"
        title, first, last = re.fullmatch(r"'((?:[^']|'')+)'!(\d+):(\d+)", cells).groups()
        rows = self.books[book][title.replace("''", "'")][int(first) - 1:int(last)]
        while rows and not any(v != "" for v in rows[-1]):  # like Google, drop blank rows at the end
            rows = rows[:-1]
        return jsonify(range=cells, majorDimension="ROWS", **({"values": rows} if rows else {}))


@pytest.fixture(scope="module")
def private_key() -> str:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()


@pytest.fixture
def google(monkeypatch, tmp_path, private_key):
    fake = FakeGoogle()
    fake.books = {"book-1": {"Q1": Q1, "Q2": [["n"], [1]], "Empty": []}}
    with serve_app(fake.app, 0) as port:
        key = tmp_path / "secret-path" / "key.json"
        key.parent.mkdir()
        key.write_text(json.dumps({
            "type": "service_account", "client_email": "reader@example.invalid", "private_key": private_key,
            "token_uri": f"http://127.0.0.1:{port}/token",
        }))
        monkeypatch.setenv(KEY_ENV, str(key))
        monkeypatch.setattr(module, "API_URL", f"http://127.0.0.1:{port}/v4/spreadsheets")
        yield fake


@pytest.fixture
def adapter(google):
    """Makes adapters and closes them afterwards."""
    made = []

    def make(spreadsheets=None, **cfg) -> GoogleSheetsAdapter:
        settings = GoogleSheetsAdapterSettings.model_validate({
            "credentials_env": KEY_ENV,
            "spreadsheets": spreadsheets or [{"name": "budget", "spreadsheet_id": "book-1"}],
            **cfg,
        })
        made.append(GoogleSheetsAdapter("fin", settings))
        return made[-1]

    yield make
    for a in made:
        a.close()


def _names(a: GoogleSheetsAdapter) -> list[str]:
    return [t.name for t in a.discover_tools()]


def _call(a: GoogleSheetsAdapter, tool: str, args: dict | None = None):
    return asyncio.run(a.invoke(tool, args or {}))


# --- tools and values --------------------------------------------------------


def test_tools_columns_and_types(google, adapter):
    a = adapter()
    # An empty sheet and a chart get no rows tool.
    assert _names(a) == ["fin_describe", "fin_budget_q1_rows", "fin_budget_q2_rows"]
    book = _call(a, "fin_describe")["spreadsheets"][0]
    assert (book["name"], book["title"]) == ("budget", "Title of book-1")
    q1, _, empty = book["sheets"]
    assert q1["tool"] == "fin_budget_q1_rows" and q1["row_count"] == 4
    assert {c["name"]: c["type"] for c in q1["columns"]} == {
        "Order ID": "integer", "Customer": "string", "Amount": "number", "Paid": "boolean", "Ordered": "date",
    }
    assert empty["tool"] is None and empty["notes"] == ["The sheet is empty."]


def test_only_the_readonly_scope_is_requested(google, adapter):
    _names(adapter())
    assert google.scopes == [READONLY]


def test_rows_filters_and_paging_match_the_spreadsheet_adapter(google, adapter):
    a = adapter(max_rows_per_call=2)
    _names(a)
    out = _call(a, "fin_budget_q1_rows", {
        "filters": [{"column": "Customer", "op": "eq", "value": "ACME CORP"}, {"column": "Amount", "op": "gt", "value": 300}],
    })
    assert out["spreadsheet"] == "budget" and out["sheet"] == "Q1"
    assert out["rows"] == [{"Order ID": 1003, "Customer": "acme corp", "Amount": 1200, "Paid": True, "Ordered": "2026-12-01"}]
    page = _call(a, "fin_budget_q1_rows", {"columns": ["Order ID", "Amount"], "offset": 1})
    assert page["rows"] == [{"Order ID": 1002, "Amount": 99}, {"Order ID": 1003, "Amount": 1200}]
    assert page["total_matching"] == 4 and page["next_offset"] == 3


def test_sheet_names_are_quoted_in_the_request(google, adapter):
    google.books["book-1"] = {"Q1": [["a"], [1]], "Bob's 50/50?": [["b"], [2]]}
    a = adapter()
    assert _names(a) == ["fin_describe", "fin_budget_q1_rows", "fin_budget_bob_s_50_50_rows"]
    assert _call(a, "fin_budget_bob_s_50_50_rows")["rows"] == [{"b": 2}]
    asked = [cells for kind, cells in google.requests if kind == "values"]
    assert asked == ["'Q1'!1:1000", "'Bob''s 50/50?'!1:1000"]


# --- tool names ----------------------------------------------------------------


def test_tool_names_do_not_depend_on_the_order_of_the_config(google, adapter):
    google.books["book-2"] = {"Q1": [["x"], [1]]}
    entries = [{"name": "budget", "spreadsheet_id": "book-1", "sheets": ["Q1"]}, {"name": "forecast", "spreadsheet_id": "book-2"}]
    names = _names(adapter(entries))
    assert names == ["fin_describe", "fin_budget_q1_rows", "fin_forecast_q1_rows"]
    assert sorted(_names(adapter(entries[::-1]))) == sorted(names)


def test_clashing_sheet_names_in_one_spreadsheet_get_a_suffix(google, adapter):
    google.books["book-1"] = {"Q-1": [["a"], [1]], "Q 1": [["a"], [2]]}
    a = adapter()
    assert _names(a) == _names(a) == ["fin_describe", "fin_budget_q_1_rows", "fin_budget_q_1_2_rows"]
    assert _call(a, "fin_budget_q_1_2_rows")["rows"] == [{"a": 2}]


def test_long_sheet_names_are_shortened_and_stay_distinct(google, adapter):
    google.books["book-1"] = {"x" * 80 + "north": [["a"], [1]], "x" * 80 + "south": [["a"], [2]]}
    a = adapter()
    names = _names(a)
    assert len(set(names)) == 3 and max(map(len, names)) <= 64
    assert _call(a, names[2])["rows"] == [{"a": 2}]


def test_the_same_tool_name_from_two_spreadsheets_is_an_error(google, adapter):
    google.books["book-1"] = {"2026 Q1": [["a"], [1]]}
    google.books["book-2"] = {"Q1": [["a"], [1]]}
    a = adapter([{"name": "sales", "spreadsheet_id": "book-1"}, {"name": "sales_2026", "spreadsheet_id": "book-2"}])
    with pytest.raises(AdapterError, match="would both become the tool 'fin_sales_2026_q1_rows'"):
        a.discover_tools()


# --- allowlist -------------------------------------------------------------------


def test_only_listed_sheets_are_read(google, adapter):
    a = adapter([{"name": "budget", "spreadsheet_id": "book-1", "sheets": ["Q2"]}])
    assert _names(a) == ["fin_describe", "fin_budget_q2_rows"]
    assert [s["name"] for s in _call(a, "fin_describe")["spreadsheets"][0]["sheets"]] == ["Q2"]
    assert [cells for kind, cells in google.requests if kind == "values"] == ["'Q2'!1:1000"]
    with pytest.raises(AdapterError, match="Unknown tool"):
        _call(a, "fin_budget_q1_rows")


def test_a_missing_sheet_lists_the_others_only_at_startup(google, adapter):
    entry = {"name": "budget", "spreadsheet_id": "book-1", "sheets": ["Q2"]}
    with pytest.raises(AdapterError, match="It has: 'Q1', 'Q2', 'Empty'"):
        adapter([{**entry, "sheets": ["Nope"]}]).discover_tools()
    a = adapter([entry], cache_seconds=0)
    a.discover_tools()
    del google.books["book-1"]["Q2"]
    for tool in ("fin_describe", "fin_budget_q2_rows"):
        with pytest.raises(AdapterError, match="'Q2'") as caught:
            _call(a, tool)
        assert "Q1" not in str(caught.value)  # the caller must not learn about sheets left out of the config


def test_a_sheet_added_later_is_described_without_a_tool(google, adapter):
    a = adapter(cache_seconds=0)
    a.discover_tools()
    google.books["book-1"]["Q3"] = [["a"], [1]]
    added = _call(a, "fin_describe")["spreadsheets"][0]["sheets"][-1]
    assert added["name"] == "Q3" and added["tool"] is None and "restart" in added["notes"][0]


# --- caching and limits ------------------------------------------------------------


def test_reads_are_cached_for_cache_seconds(google, adapter, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(module.time, "monotonic", lambda: now[0])
    a = adapter()
    a.discover_tools()
    asked = len(google.requests)
    assert asked == 4  # the spreadsheet and its three sheets
    google.books["book-1"]["Q2"] = [["n"], [2]]
    now[0] += 59
    assert _call(a, "fin_budget_q2_rows")["rows"] == [{"n": 1}] and len(google.requests) == asked
    now[0] += 2
    assert _call(a, "fin_budget_q2_rows")["rows"] == [{"n": 2}] and len(google.requests) == asked + 2


def test_zero_cache_seconds_reads_every_time(google, adapter):
    a = adapter(cache_seconds=0)
    a.discover_tools()
    google.books["book-1"]["Q2"] = [["n"], [2]]
    assert _call(a, "fin_budget_q2_rows")["rows"] == [{"n": 2}]


@pytest.mark.parametrize(
    ("rows", "cut"),
    [
        ([["n"], [1], [2]], False),  # exactly max_rows_loaded, then only blank rows
        ([["n"], [1], [2], [3]], True),
        ([["n"], [1], [2], [], [], [6]], True),  # blank rows at the cut hide what follows them
    ],
)
def test_max_rows_loaded_cuts_and_says_so(google, adapter, rows, cut):
    google.books["book-1"] = {"Big": rows}
    a = adapter(max_rows_loaded=2)
    a.discover_tools()
    out = _call(a, "fin_budget_big_rows")
    assert out["rows"] == [{"n": 1}, {"n": 2}]
    assert ("max_rows_loaded" in out.get("note", "")) is cut
    assert ("notes" in _call(a, "fin_describe")["spreadsheets"][0]["sheets"][0]) is cut


def test_max_response_bytes(google, adapter):
    google.books["book-1"] = {"Wide": [["n"], ["x" * 5000]]}
    with pytest.raises(AdapterError, match="max_response_bytes"):
        adapter(max_response_bytes=1000).discover_tools()


# --- errors ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (400, "Save as Google Sheets"),
        (403, "Share the spreadsheet"),
        (404, "no spreadsheet with this spreadsheet_id"),
        (429, "quota is used up.*cache_seconds"),
        (503, "not available right now"),
    ],
)
def test_google_errors_are_clear(google, adapter, status, message):
    google.status = status
    with pytest.raises(AdapterError, match=rf"'budget'.*{message}.*HTTP {status}") as caught:
        adapter().discover_tools()
    assert "detail from Google" not in str(caught.value)


def test_unreachable_google_is_a_clear_error(google, adapter, monkeypatch):
    monkeypatch.setattr(module, "API_URL", "http://127.0.0.1:1/v4/spreadsheets")
    with pytest.raises(AdapterError, match="Could not reach Google"):
        adapter().discover_tools()


@pytest.mark.parametrize("content", ["PRIVATE not json", "[]", '{"type": "authorized_user", "client_secret": "PRIVATE"}', None])
def test_a_bad_key_file_names_only_the_env_var(google, adapter, monkeypatch, tmp_path, content, caplog):
    path = tmp_path / "secret-path" / "bad.json"
    if content is not None:
        path.write_text(content)
    monkeypatch.setenv(KEY_ENV, str(path))
    with caplog.at_level(logging.DEBUG), pytest.raises(AdapterError, match=KEY_ENV) as caught:
        adapter().discover_tools()
    seen = f"{caught.value} {caught.value.__cause__} {caplog.text}"
    assert "secret-path" not in seen and "PRIVATE" not in seen


def test_an_unset_env_var_is_named(google, adapter, monkeypatch):
    monkeypatch.delenv(KEY_ENV)
    with pytest.raises(AdapterError, match=f"'{KEY_ENV}' is not set"):
        adapter().discover_tools()


def test_a_refused_key_names_only_the_env_var(google, adapter):
    google.token_error = True
    with pytest.raises(AdapterError, match=f"did not accept.*'{KEY_ENV}'") as caught:
        adapter().discover_tools()
    assert "secret-path" not in str(caught.value) and "example.invalid" not in str(caught.value)


# --- settings and server ----------------------------------------------------------


@pytest.mark.parametrize(
    ("cfg", "message"),
    [
        ({"spreadsheets": []}, "at least 1"),
        ({"spreadsheets": [{"spreadsheet_id": "x"}]}, "name"),
        ({"spreadsheets": [{"name": "a b", "spreadsheet_id": "x"}]}, "letters, digits"),
        ({"spreadsheets": [{"name": "a", "spreadsheet_id": "https://docs.google.com/spreadsheets/d/x/edit"}]}, "the ID alone"),
        ({"spreadsheets": [{"name": "a", "id": "x"}]}, "Extra inputs"),
        ({"spreadsheets": [{"name": "a", "spreadsheet_id": "x"}, {"name": "A", "spreadsheet_id": "y"}]}, "its own name"),
        ({"spreadsheets": [{"name": "a", "spreadsheet_id": "x", "sheets": ["Q1", "Q1"]}]}, "unique"),
        ({"cache_seconds": -1}, "greater than or equal to 0"),
        ({"allow_write_operations": True}, "Extra inputs"),
    ],
)
def test_settings_validation(cfg, message):
    base = {"credentials_env": KEY_ENV, "spreadsheets": [{"name": "a", "spreadsheet_id": "x"}]}
    with pytest.raises(ValidationError, match=message):
        GoogleSheetsAdapterSettings.model_validate({**base, **cfg})


def test_a_path_in_credentials_env_is_refused_without_repeating_it():
    with pytest.raises(ValidationError, match="name of an environment variable") as caught:
        GoogleSheetsAdapterSettings.model_validate({
            "credentials_env": "/home/me/key.json", "spreadsheets": [{"name": "a", "spreadsheet_id": "x"}],
        })
    assert "/home/me" not in str(caught.value)


def test_served_through_the_mcp_server_and_audited(google, tmp_path):
    audit = tmp_path / "audit.log"
    app = Legacy2McpApp(Legacy2McpConfig.model_validate({
        "security": {"audit": {"path": str(audit)}},
        "adapters": [{"id": "fin", "type": "google_sheets", "config": {
            "credentials_env": KEY_ENV, "spreadsheets": [{"name": "budget", "spreadsheet_id": "book-1"}],
        }}],
    }))
    try:
        filters = [{"column": "Order ID", "op": "eq", "value": 1002}]
        out = asyncio.run(app._dispatch("fin_budget_q1_rows", {"filters": filters}))
        assert json.loads(out[0].text)["rows"][0]["Customer"] == "Globex"
        with pytest.raises(Exception, match="schema validation"):
            asyncio.run(app._dispatch("fin_budget_q1_rows", {"filters": [{**filters[0], "column": "nope"}]}))
    finally:
        app.close()
    log = audit.read_text()
    assert [json.loads(line)["event"] for line in log.splitlines()][:2] == ["tool_call_start", "tool_call_success"]
    assert "secret-path" not in log and "fake-token" not in log


# --- legacy2mcp init <url> ----------------------------------------------------------


@pytest.mark.parametrize(
    "url",
    [
        "https://docs.google.com/spreadsheets/d/1AbC_d-9/edit#gid=0",
        "https://docs.google.com/spreadsheets/d/1AbC_d-9/edit?gid=12&usp=sharing",
        "https://docs.google.com/spreadsheets/u/1/d/1AbC_d-9/",
        "https://docs.google.com/spreadsheets/d/1AbC_d-9",
    ],
)
def test_detect_recognises_a_sheets_url_without_fetching(url):
    found = detect.detect(url, fetch=lambda u: pytest.fail(f"fetched {u}"))
    assert (found.kind, found.value) == ("google_sheets", "1AbC_d-9")


def test_detect_refuses_a_published_link():
    with pytest.raises(detect.DetectError, match="address bar"):
        detect.detect("https://docs.google.com/spreadsheets/d/e/2PACX-1v/pubhtml", fetch=lambda u: pytest.fail("fetched"))


@pytest.mark.parametrize(
    "url", ["https://docs.google.com/document/d/1AbC/edit", "https://example.com/spreadsheets/d/1AbC/edit"]
)
def test_other_urls_are_still_probed(url):
    asked = []
    with pytest.raises(detect.DetectError):
        detect.detect(url, fetch=lambda u: asked.append(u))
    assert asked


def test_init_writes_a_config_that_loads(tmp_path, capsys):
    out = tmp_path / "config.yaml"
    main(["init", "https://docs.google.com/spreadsheets/d/1AbC/edit#gid=0", "--out", str(out), "--no-chat"])
    assert "Detected: Google Sheets" in capsys.readouterr().err
    todo = out.read_text().split("# TODO:")[1]
    assert "credentials_env: set the environment variable" in todo
    settings = load_config(str(out)).adapters[0].google_sheets_settings()
    assert settings.spreadsheets[0].spreadsheet_id == "1AbC"
