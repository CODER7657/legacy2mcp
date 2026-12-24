from __future__ import annotations

import json
import re
import socket
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest
import requests
import yaml

from legacy2mcp import cli
from legacy2mcp.adapters.rest_adapter import RestAdapter
from legacy2mcp.analysis.generate import GenerateError, build_config, load_selections
from legacy2mcp.analysis.pipeline import run_analysis
from legacy2mcp.config import Legacy2McpConfig, load_config

FIXTURES = Path(__file__).parent / "fixtures" / "analyze"


def _endpoints(result):
    return {e["name"]: e for e in result.config["adapters"][0]["config"]["endpoints"]}


def test_default_selection_is_read_only_and_valid():
    a = run_analysis(FIXTURES / "flask_shop")
    result = build_config(a, base_url="http://localhost:5000")
    eps = _endpoints(result)
    assert set(eps) == {t.name for t in a.tools if t.include}
    assert all(not e["write"] for e in eps.values())
    cfg = result.config["adapters"][0]["config"]
    assert cfg["allow_write_operations"] is False and cfg["base_url"] == "http://localhost:5000"
    assert eps["get_orders_by_order_id"]["params"] == [{"name": "order_id", "location": "path", "type": "integer", "required": True}]
    Legacy2McpConfig.model_validate(result.config)


def test_explicit_flows_writes_stay_hidden_unless_allowed():
    a = run_analysis(FIXTURES / "flask_shop")
    result = build_config(a, flows=["post-api-orders-order-id-checkout", "task-sync-inventory", "nope"])
    eps = _endpoints(result)
    assert list(eps) == ["checkout_orders_by_order_id"]
    ep = eps["checkout_orders_by_order_id"]
    assert ep["write"] is True and ep["needs_review"] is True and "HIGH-RISK" in ep["description"]
    assert result.config["adapters"][0]["config"]["allow_write_operations"] is False
    assert any("hidden until you set allow_write_operations" in t for t in result.todos)
    assert any("human approval" in t for t in result.todos)
    assert any("Set base_url" in t for t in result.todos)
    assert sorted(s.split(":")[0] for s in result.skipped) == ["nope", "task-sync-inventory"]
    allowed = build_config(a, flows=["post-api-orders-order-id-checkout"], allow_writes=True, token_env="APP_TOKEN")
    cfg = allowed.config["adapters"][0]["config"]
    assert cfg["allow_write_operations"] is True and cfg["auth"] == {"type": "bearer", "token_env": "APP_TOKEN"}


def test_selections_file_round_trip(tmp_path):
    a = run_analysis(FIXTURES / "express_store")
    sel = {"schema": "legacy2mcp-selections/1", "tools": [
        {"name": t.name, "flow_id": t.flow_id, "include": t.name in ("list_orders", "create_orders")} for t in a.tools]}
    path = tmp_path / "selections.json"
    path.write_text(json.dumps(sel))
    result = build_config(a, selections=load_selections(path))
    assert set(_endpoints(result)) == {"list_orders", "create_orders"}
    # a tool renamed after export (e.g. by AI enrichment) still matches by flow id
    next(t for t in a.tools if t.name == "list_orders").name = "renamed_by_ai"
    assert set(_endpoints(build_config(a, selections=load_selections(path)))) == {"renamed_by_ai", "create_orders"}


def test_bad_selections_and_empty_selection(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text('{"tools": []}')
    with pytest.raises(GenerateError, match="legacy2mcp-selections/1"):
        load_selections(bad)
    a = run_analysis(FIXTURES / "flask_shop")
    with pytest.raises(GenerateError, match="no tools selected"):
        build_config(a, selections={})


def test_structured_and_form_params_become_todos():
    fb = run_analysis(FIXTURES / "fastapi_billing")
    result = build_config(fb, flows=["post-invoices"])
    assert _endpoints(result)["create_invoices"]["params"] == []
    assert any("structured object (InvoiceIn)" in t for t in result.todos)
    dj = run_analysis(FIXTURES / "django_clinic")
    result = build_config(dj, flows=["post-api-appointments-pk-pay"])
    assert {p["name"]: p["location"] for p in _endpoints(result)["pay_appointments_by_pk"]["params"]} == {"pk": "path", "nonce": "body"}
    assert any("form field" in t for t in result.todos)


@pytest.mark.parametrize("java_type", ["Long", "long"])
def test_spring_long_path_parameter(tmp_path, java_type):
    (tmp_path / "ItemController.java").write_text(textwrap.dedent(f'''\
        import org.springframework.web.bind.annotation.*;

        @RestController
        public class ItemController {{
            @GetMapping("/items/{{id}}")
            public String item(@PathVariable {java_type} id) {{
                return "ok";
            }}
        }}
    '''), encoding="utf-8")
    result = build_config(run_analysis(tmp_path), base_url="https://app.example.test")
    assert _endpoints(result)["get_items_by_id"]["params"] == [
        {"name": "id", "location": "path", "type": "integer", "required": True},
    ]
    assert result.todos == []


def test_spring_map_of_all_path_variables_is_not_a_parameter(tmp_path):
    # `vars` receives every path variable; the URL has no `{vars}` to fill.
    (tmp_path / "ItemController.java").write_text(textwrap.dedent('''\
        import java.util.Map;
        import org.springframework.web.bind.annotation.*;

        @RestController
        public class ItemController {
            @GetMapping("/items/{id}")
            public String item(@PathVariable Map<String, String> vars) {
                return "ok";
            }
        }
    '''), encoding="utf-8")
    result = build_config(run_analysis(tmp_path), base_url="https://app.example.test")
    params = _endpoints(result)["get_items_by_id"]["params"]
    assert [p["name"] for p in params] == ["id"]
    assert len(result.todos) == 1 and "'vars' is a structured object" in result.todos[0]


async def test_uuid_path_and_query_reach_rest_adapter(tmp_path, monkeypatch):
    (tmp_path / "app.py").write_text(textwrap.dedent('''\
        from uuid import UUID
        from fastapi import FastAPI, Query
        from pydantic import UUID4

        app = FastAPI()

        @app.get("/items/{id}")
        def item(id: UUID4 | str, owner: UUID, tags: list[str] = Query()):
            return {"id": id}
    '''), encoding="utf-8")
    analysis = run_analysis(tmp_path)
    result = build_config(analysis, base_url="https://app.example.test")
    config_path = tmp_path / "config.yaml"
    config_path.write_text(yaml.safe_dump(result.config), encoding="utf-8")
    config = load_config(str(config_path)).adapters[0]
    adapter = RestAdapter(config.id, config.rest_settings())
    tool, = adapter.discover_tools()
    requests_seen = []

    def fake_request(method, url, **kwargs):
        prepared = requests.Request(method, url, params=kwargs["params"]).prepare()
        requests_seen.append(prepared.url)
        response = requests.Response()
        response.status_code = 200
        response._content = b'{"ok": true}'
        response.headers["Content-Type"] = "application/json"
        return response

    monkeypatch.setattr(requests, "request", fake_request)
    item_id = "123e4567-e89b-42d3-a456-426614174000"
    owner_id = "123e4567-e89b-42d3-a456-426614174001"
    await adapter.invoke(tool.name, {"id": item_id, "owner": owner_id})
    assert requests_seen == [f"https://app.example.test/items/{item_id}?owner={owner_id}"]
    assert tool.input_schema["properties"] == {"id": {"type": "string"}, "owner": {"type": "string"}}
    assert tool.input_schema["required"] == ["id", "owner"]
    assert len(result.todos) == 1 and "parameter 'tags' is a structured array" in result.todos[0]

    # A saved report may still have the old schema for the path parameter.
    result.selected[0].input_schema["properties"]["id"]["type"] = "object"
    rebuilt = build_config(analysis, base_url="https://app.example.test")
    assert rebuilt.config == result.config
    assert rebuilt.todos == result.todos


@pytest.mark.parametrize("rel, src", [
    ("OrderController.java", textwrap.dedent('''
        package demo;

        import org.springframework.web.bind.annotation.*;

        @RestController
        @RequestMapping("/api")
        public class OrderController {
            @GetMapping("/orders/{id}")
            public String order(@PathVariable int id, @RequestHeader("X-Api-Key") String apiKey,
                                @CookieValue("session") String session) {
                return "ok";
            }
        }
    ''')),
    ("OrderController.kt", textwrap.dedent('''
        package demo

        import org.springframework.web.bind.annotation.*

        @RestController
        @RequestMapping("/api")
        class OrderController {
            @GetMapping("/orders/{id}")
            fun order(@PathVariable id: Int, @RequestHeader("X-Api-Key") apiKey: String,
                      @CookieValue("session") session: String): String {
                return id.toString()
            }
        }
    ''')),
], ids=["java", "kotlin"])
def test_header_and_cookie_params_are_left_out_with_todo(rel, src, tmp_path):
    # The REST adapter sends path, query and body inputs only, so a header or
    # cookie input must not reach the endpoint's params (it failed config
    # validation before); it becomes a TODO and marks the endpoint for review.
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / rel).write_text(src)
    analysis = run_analysis(tmp_path)
    result = build_config(analysis, base_url="http://localhost:5000")
    Legacy2McpConfig.model_validate(result.config)
    endpoints = result.config["adapters"][0]["config"]["endpoints"]
    assert len(endpoints) == 1
    assert endpoints[0]["params"] == [{"name": "id", "location": "path", "type": "integer", "required": True}]
    assert endpoints[0]["needs_review"] is True
    tool = next(t for t in analysis.tools if t.include)
    assert tool.notes == []  # needs_review must come from the dropped inputs alone
    todos = [t for t in result.todos if " is sent as an HTTP " in t]
    assert all(t.startswith(f"{tool.name}: ") for t in todos)
    assert sorted(re.findall(r"'([^']+)' is sent as an HTTP (\w+)", " ".join(todos))) == [
        ("X-Api-Key", "header"), ("session", "cookie")]


# ---------------------------------------------------------------- end to end
APP = textwrap.dedent('''
    from flask import Flask, jsonify, request

    app = Flask(__name__)
    ITEMS = {1: {"id": 1, "name": "widget", "stock": 5}}


    @app.get("/api/items/<int:item_id>")
    def get_item(item_id: int):
        """Fetch one item."""
        return jsonify(ITEMS[item_id])


    @app.post("/api/items/<int:item_id>/restock")
    def restock(item_id: int):
        """Add stock to an item."""
        qty = request.get_json()["qty"]
        ITEMS[item_id]["stock"] += qty
        db.session.commit()
        return jsonify(ITEMS[item_id])
''')


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture()
def live_app(tmp_path):
    src = tmp_path / "app"
    src.mkdir()
    (src / "app.py").write_text(APP)
    namespace: dict = {"__name__": "__main__", "db": type("DB", (), {"session": type("S", (), {"commit": staticmethod(lambda: None)})})}
    exec(compile(APP, "app.py", "exec"), namespace)
    port = _free_port()
    threading.Thread(target=lambda: namespace["app"].run(host="127.0.0.1", port=port, use_reloader=False), daemon=True).start()
    time.sleep(0.8)
    return src, f"http://127.0.0.1:{port}"


async def test_analyze_generate_run_end_to_end(live_app, tmp_path, monkeypatch):
    from legacy2mcp.server import Legacy2McpApp

    src, base_url = live_app
    out = tmp_path / "out"
    monkeypatch.setattr(sys, "argv", ["legacy2mcp", "analyze", str(src), "--no-ai", "--out", str(out)])
    cli.main()
    analysis = json.loads((out / "analysis.json").read_text())
    restock = next(t for t in analysis["tools"] if t["path"] == "/api/items/{item_id}/restock")
    monkeypatch.setattr(sys, "argv", ["legacy2mcp", "generate", str(out), "--flows",
                                      f"get-api-items-item-id,{restock['flow_id']}", "--base-url", base_url,
                                      "--out", str(tmp_path / "config.yaml")])
    cli.main()
    config = yaml.safe_load((tmp_path / "config.yaml").read_text())
    config["security"]["audit"]["path"] = str(tmp_path / "audit.log")

    # Writes stay hidden by default...
    app = Legacy2McpApp(Legacy2McpConfig.model_validate(config))
    names = set(app._tools)
    assert "app_get_items_by_item_id" in names and not any("restock" in n for n in names)
    content = await app._dispatch("app_get_items_by_item_id", {"item_id": 1})
    assert json.loads(content[0].text)["name"] == "widget"
    with pytest.raises(ValueError):  # schema validation rejects a bad argument before any HTTP call
        await app._dispatch("app_get_items_by_item_id", {"item_id": "one"})
    app.close()

    # ...and appear only when explicitly allowed. The body field the analyzer
    # couldn't see (request.get_json()["qty"]) is added by hand, as the TODO says.
    config["adapters"][0]["config"]["allow_write_operations"] = True
    ep = next(e for e in config["adapters"][0]["config"]["endpoints"] if "restock" in e["name"])
    ep["params"].append({"name": "qty", "location": "body", "type": "integer", "required": True})
    app = Legacy2McpApp(Legacy2McpConfig.model_validate(config))
    restock_tool = next(n for n in app._tools if "restock" in n)
    result = await app._dispatch(restock_tool, {"item_id": 1, "qty": 3})
    assert json.loads(result[0].text)["stock"] == 8
    app.close()
    log = [json.loads(line) for line in (tmp_path / "audit.log").read_text().splitlines()]
    assert {e["tool"] for e in log} >= {"app_get_items_by_item_id", restock_tool}


FLASK_APP_WITH_CREDENTIAL_URL = (
    "import requests\n"
    "from flask import Flask\n"
    "\n"
    "app = Flask(__name__)\n"
    "\n"
    "\n"
    '@app.route("/charge", methods=["POST"])\n'
    "def charge():\n"
    '    requests.post("https://example-user:FAKE_PASSWORD@example.test/charge")\n'
)


def test_generate_tool_description_omits_outbound_url_userinfo(tmp_path, monkeypatch, capsys):
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    (app_dir / "app.py").write_text(FLASK_APP_WITH_CREDENTIAL_URL)
    out = tmp_path / "out"
    config_path = tmp_path / "config.yaml"
    expected = "POST /charge. Changes example.test. HIGH-RISK: require a human to approve every call."

    monkeypatch.setattr(sys, "argv", ["legacy2mcp", "analyze", str(app_dir), "--no-ai", "--out", str(out)])
    cli.main()
    capsys.readouterr()
    monkeypatch.setattr(sys, "argv", ["legacy2mcp", "generate", str(out), "--flows", "post-charge",
                                      "--allow-writes", "--base-url", "https://app.example.test",
                                      "--out", str(config_path)])
    cli.main()
    capsys.readouterr()

    yaml_text = config_path.read_text()
    config = yaml.safe_load(yaml_text)
    adapters = config["adapters"]
    assert yaml_text.strip() and len(adapters) == 1
    adapter_config = adapters[0]["config"]
    assert adapter_config["allow_write_operations"] is True
    assert adapter_config["base_url"] == "https://app.example.test"
    endpoints = adapter_config["endpoints"]
    assert len(endpoints) == 1
    endpoint = endpoints[0]
    assert endpoint["name"] == "charge"
    assert endpoint["method"] == "POST"
    assert endpoint["path"] == "/charge"
    assert endpoint["write"] is True
    assert endpoint["description"]  # populated before the exact-value checks below
    assert endpoint["description"] == expected
    assert "example-user" not in yaml_text and "FAKE_PASSWORD" not in yaml_text and "[REDACTED]" not in yaml_text

    # inspect starts no server and calls no tool; the generated audit path is
    # relative, so keep the working directory inside tmp_path.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["legacy2mcp", "inspect", "--config", str(config_path), "--tool", "app_charge"])
    cli.main()
    stdout = capsys.readouterr().out
    tools = json.loads(stdout)
    assert len(tools) == 1 and tools[0]["name"] == "app_charge"
    assert tools[0]["description"] == expected
    assert tools[0]["metadata"]["write"] is True
    assert tools[0]["metadata"]["side_effect"] == "write"
    assert "example-user" not in stdout and "FAKE_PASSWORD" not in stdout and "[REDACTED]" not in stdout
