from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request

import pytest

from legacy2mcp.adapters.base import ToolDefinition
from legacy2mcp.config import AdapterConfig, AuditConfig, Legacy2McpConfig, SecurityConfig, ServerConfig
from legacy2mcp.server import Legacy2McpApp
from legacy2mcp.webui import (
    _tools_json,
    answer_question,
    example_question,
    extract_params,
    pick_tool,
    render_page,
    start_server,
)
from tests.mock_rest_service import create_app

PORT = 8296
BASE_URL = f"http://127.0.0.1:{PORT}"

GET_PET = ToolDefinition(
    name="legacy_getPetById",
    description="Fetch a pet by id.",
    input_schema={
        "type": "object",
        "properties": {"petId": {"type": "integer"}},
        "required": ["petId"],
    },
)
FIND_BY_STATUS = ToolDefinition(
    name="legacy_findPetsByStatus",
    description="Find pets by status.",
    input_schema={
        "type": "object",
        "properties": {"status": {"type": "string"}},
        "required": ["status"],
    },
)
TOOLS = [GET_PET, FIND_BY_STATUS]


def test_pick_tool_matches_camel_case_name_split_across_words():
    assert pick_tool("get pet by id 4", TOOLS).name == "legacy_getPetById"


def test_pick_tool_matches_on_description_keywords():
    assert pick_tool("find pets by status available", TOOLS).name == "legacy_findPetsByStatus"


def test_pick_tool_returns_none_for_unrelated_question():
    assert pick_tool("what's the weather today", TOOLS) is None


def test_pick_tool_ignores_shared_stopwords():
    # Regression: "Logs user into the system." and "what is the weather"
    # used to "match" on nothing but the shared stopword "the".
    login = ToolDefinition(
        name="legacy_loginUser",
        description="Logs user into the system.",
        input_schema={"type": "object", "properties": {}, "required": []},
    )
    assert pick_tool("what is the weather", [login, *TOOLS]) is None


def test_extract_params_pulls_bare_number_for_integer_param():
    params, missing = extract_params("get pet by id 4", GET_PET)
    assert params == {"petId": 4}
    assert missing == []


def test_extract_params_pulls_explicit_name_value_mention():
    params, missing = extract_params("findPetsByStatus status=available", FIND_BY_STATUS)
    assert params == {"status": "available"}
    assert missing == []


def test_extract_params_reports_missing_required_param():
    params, missing = extract_params("get a pet please", GET_PET)
    assert missing == ["petId"]


def test_example_question_fills_in_known_integer_param():
    assert example_question(GET_PET) == "get pet by id 4"


def test_example_question_uses_heuristic_for_known_string_param_name():
    assert example_question(FIND_BY_STATUS) == "find pets by status available"


def test_example_question_omits_unguessable_required_string_param():
    tool_def = ToolDefinition(
        name="legacy_cancelOrder",
        description="Cancel an order.",
        input_schema={
            "type": "object",
            "properties": {"reasonCode": {"type": "string"}},
            "required": ["reasonCode"],
        },
    )
    # "reasonCode" isn't a name we can confidently guess a real value for,
    # so it's left out rather than echoing the param name back as "the value".
    assert example_question(tool_def) == "cancel order"


def test_render_page_defaults_to_relative_fetch_paths():
    page = render_page()
    assert "const API_BASE = '';" in page
    assert "fetch(API_BASE + '/tools'," in page


def test_render_page_with_base_url_bakes_in_absolute_paths():
    page = render_page("http://127.0.0.1:9999")
    assert "const API_BASE = 'http://127.0.0.1:9999';" in page
    assert "__API_BASE__" not in page


def test_every_discovered_tool_round_trips_through_its_own_example():
    # The point of an auto-generated example is that clicking it actually
    # re-matches the same tool it was generated from.
    for tool_def in TOOLS:
        matched = pick_tool(example_question(tool_def), TOOLS)
        assert matched is not None and matched.name == tool_def.name


@pytest.fixture(scope="module", autouse=True)
def mock_rest_service():
    app = create_app()
    thread = threading.Thread(
        target=lambda: app.run(host="127.0.0.1", port=PORT, use_reloader=False),
        daemon=True,
    )
    thread.start()
    time.sleep(1)
    yield


def _build_app() -> Legacy2McpApp:
    config = Legacy2McpConfig(
        server=ServerConfig(name="test"),
        adapters=[
            AdapterConfig(
                id="legacy",
                type="rest",
                config={
                    "base_url": BASE_URL,
                    "endpoints": [
                        {
                            "name": "get_order",
                            "method": "GET",
                            "path": "/orders/{order_id}",
                            "params": [{"name": "order_id", "location": "path", "type": "integer"}],
                        }
                    ],
                },
            )
        ],
        security=SecurityConfig(audit=AuditConfig(enabled=False)),
    )
    return Legacy2McpApp(config)


def test_answer_question_calls_the_real_adapter():
    app = _build_app()
    try:
        result = answer_question(app, "get order order_id 1")
        assert result["tool"] == "legacy_get_order"
        assert result["params"] == {"order_id": 1}
        parsed = json.loads(result["answer"])
        assert "id" in parsed or "order_id" in parsed or isinstance(parsed, dict)
    finally:
        app.close()


def _serve(app):
    server = start_server(app)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def _call(url, *, token=None, method="GET", body=None, headers=None):
    """(status, headers, body bytes) of one request, also for 4xx answers."""
    all_headers = dict(headers or {})
    if token is not None:
        all_headers["X-Legacy2mcp-Token"] = token
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        all_headers.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=data, headers=all_headers, method=method)
    try:
        with urllib.request.urlopen(req) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.headers, exc.read()


@pytest.fixture
def chat():
    app = _build_app()
    server, base = _serve(app)
    yield server, base
    server.shutdown()
    server.server_close()
    app.close()


def test_chat_server_serves_tools_and_answers_over_http(chat):
    server, base = chat
    token = server.chat_token

    status, headers, body = _call(f"{base}/")
    assert status == 200 and b"legacy2mcp" in body
    assert f"const TOKEN = '{token}';".encode() in body  # the page it serves can call back
    assert headers.get("Access-Control-Allow-Origin") is None  # never readable cross-site

    status, headers, body = _call(f"{base}/tools", token=token)
    assert status == 200
    assert any(t["name"] == "legacy_get_order" for t in json.loads(body))
    assert headers.get("Access-Control-Allow-Origin") is None

    status, _, body = _call(f"{base}/ask", token=token, method="POST", body={"question": "get order order_id 1"})
    assert status == 200 and json.loads(body)["tool"] == "legacy_get_order"


@pytest.mark.parametrize("token", [None, "", "wrong"])
def test_chat_server_wants_the_session_token(chat, token):
    _, base = chat
    assert _call(f"{base}/tools", token=token)[0] == 403
    assert _call(f"{base}/ask", token=token, method="POST", body={"question": "get order order_id 1"})[0] == 403


def test_a_website_cant_ask_the_chat_even_as_a_simple_request(chat):
    # A cross-site page can send text/plain without a preflight; it's refused for its
    # Origin, and would be refused without the token and for its content type anyway.
    server, base = chat
    for headers in ({"Origin": "https://evil.example"}, {"Origin": "http://127.0.0.1.evil.example"}):
        status, resp_headers, _ = _call(f"{base}/ask", token=server.chat_token, method="POST",
                                        body={"question": "get order order_id 1"},
                                        headers={**headers, "Content-Type": "text/plain"})
        assert status == 403
        assert resp_headers.get("Access-Control-Allow-Origin") is None
    status, _, _ = _call(f"{base}/ask", token=server.chat_token, method="POST",
                         body={"question": "get order order_id 1"}, headers={"Content-Type": "text/plain"})
    assert status == 415


def test_dns_rebinding_host_is_refused_even_for_the_page(chat):
    # A rebinding page reaches 127.0.0.1 under its own name, and would read the token off '/'.
    server, base = chat
    for path in ("/", "/tools"):
        assert _call(f"{base}{path}", token=server.chat_token, headers={"Host": "evil.example"})[0] == 403


def test_saved_chat_html_origin_null_passes_preflight_and_gets_cors(chat):
    server, base = chat
    status, headers, _ = _call(f"{base}/ask", method="OPTIONS", headers={
        "Origin": "null", "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type,x-legacy2mcp-token"})
    assert status == 204
    assert headers["Access-Control-Allow-Origin"] == "null"
    assert "X-Legacy2mcp-Token" in headers["Access-Control-Allow-Headers"]
    status, headers, body = _call(f"{base}/ask", token=server.chat_token, method="POST",
                                  body={"question": "get order order_id 1"}, headers={"Origin": "null"})
    assert status == 200 and headers["Access-Control-Allow-Origin"] == "null"
    assert _call(f"{base}/ask", method="OPTIONS", headers={"Origin": "https://evil.example"})[0] == 403


def test_oversized_body_is_refused(chat):
    server, base = chat
    status, _, _ = _call(f"{base}/ask", token=server.chat_token, method="POST",
                         body={"question": "x" * (70 * 1024)})
    assert status == 413


@pytest.mark.parametrize("host", ["0.0.0.0", "192.168.1.10", "example.com", "::"])
def test_chat_server_refuses_a_non_loopback_host(host):
    app = _build_app()
    try:
        with pytest.raises(ValueError, match="loopback"):
            start_server(app, host=host)
    finally:
        app.close()


def test_each_server_gets_its_own_token():
    app = _build_app()
    one, two = start_server(app), start_server(app)
    try:
        assert one.chat_token != two.chat_token and len(one.chat_token) >= 32
    finally:
        for server in (one, two):
            server.server_close()
        app.close()


def test_write_tools_are_never_offered_or_run_from_the_chat():
    config = Legacy2McpConfig(
        server=ServerConfig(name="test"),
        adapters=[AdapterConfig(id="legacy", type="rest", config={
            "base_url": BASE_URL,
            "allow_write_operations": True,
            "endpoints": [
                {"name": "get_order", "method": "GET", "path": "/orders/{order_id}",
                 "params": [{"name": "order_id", "location": "path", "type": "integer"}]},
                {"name": "cancel_order", "method": "POST", "path": "/orders/{order_id}/cancel",
                 "params": [{"name": "order_id", "location": "path", "type": "integer"}]},
            ],
        })],
        security=SecurityConfig(audit=AuditConfig(enabled=False)),
    )
    app = Legacy2McpApp(config)
    try:
        assert "legacy_cancel_order" in app._tools  # registered for MCP clients
        names = [t["name"] for t in _tools_json(app)]
        assert "legacy_get_order" in names and "legacy_cancel_order" not in names
        assert answer_question(app, "cancel order order_id 1")["tool"] != "legacy_cancel_order"
    finally:
        app.close()


def test_render_page_refuses_a_token_that_could_break_out_of_the_script():
    with pytest.raises(ValueError):
        render_page(token="x';alert(1);'")
