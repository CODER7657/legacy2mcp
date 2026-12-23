from __future__ import annotations

from pathlib import Path

import pytest

from legacy2mcp.analysis.graph import Resolver, build_graph, resource_for
from legacy2mcp.analysis.model import Function, Module, SideEffect
from legacy2mcp.analysis.pipeline import run_analysis

FIXTURES = Path(__file__).parent / "fixtures" / "analyze"


def _mod(path, name, language="python", functions=(), exports=None):
    return Module(path=path, language=language, name=name, lines=1,
                  functions=[Function(qualname=q, line=1, end_line=1) for q in functions],
                  exports=exports or {})


def test_resolver_python_and_js():
    modules = [
        _mod("shop/pay.py", "shop.pay", functions=["charge", "Gateway.send"]),
        _mod("src/lib/email.ts", "src/lib/email", "typescript", ["sendMail"], {"sendMail": "sendMail"}),
        _mod("src/routes/index.js", "src/routes/index", "javascript", ["router"], {"default": "router"}),
    ]
    r = Resolver(modules)
    assert r.function("shop.pay.charge") == "shop/pay.py::charge"
    assert r.function("shop.pay.Gateway.send") == "shop/pay.py::Gateway.send"
    assert r.function("charge", modules[0]) == "shop/pay.py::charge"
    assert r.function("self.send", modules[0], "Gateway.other") == "shop/pay.py::Gateway.send"
    assert r.function("@/lib/email.sendMail") == "src/lib/email.ts::sendMail"
    assert r.function("src/routes") == "src/routes/index.js::router"
    assert r.function("stripe.Charge.create") is None
    assert r.function("x().y") is None
    assert r.async_target("shop.pay.charge.delay") == "shop/pay.py::charge"


def test_resolver_exact_registered_key_resolves_despite_parentheses():
    modules = [_mod("src/Application.kt", "Application", "kotlin", ["<GET /<makePath()>>", "listOrders"])]
    r = Resolver(modules)
    assert r.function("src/Application.kt::<GET /<makePath()>>") == "src/Application.kt::<GET /<makePath()>>"
    assert r.function("src/Application.kt::missing") is None
    assert r.function("x().y") is None


def test_resource_ids():
    def eff(kind, detail="", op="write"):
        return SideEffect(kind=kind, op=op, call="x", line=1, detail=detail)

    assert resource_for(eff("http_out", "https://api.example.com/v1/x")).id == "http:api.example.com"
    assert resource_for(eff("http_out", "/api/self")).id == "http:self"
    assert resource_for(eff("http_out", "")).id == "http:external"
    assert resource_for(eff("db", "orders")).id == "db:orders"
    assert resource_for(eff("db")).label == "database"
    assert resource_for(eff("email", "ignored")).id == "email"


def test_flask_graph_edges():
    g = run_analysis(FIXTURES / "flask_shop").graph
    edges = {(e.source, e.target, e.kind) for e in g.call_edges}
    assert ("shop/orders.py::checkout", "shop/services/payments.py::charge_card", "call") in edges
    assert ("shop/orders.py::create_order", "shop/tasks.py::sync_inventory", "async") in edges
    data = {(d.function, d.resource, d.op) for d in g.data_edges}
    assert ("shop/services/payments.py::charge_card", "payment:stripe", "write") in data
    assert {"shop/orders.py", "shop/services/payments.py"} <= {e.source for e in g.module_edges} | {e.target for e in g.module_edges}


def test_express_cross_module_graph():
    a = run_analysis(FIXTURES / "express_store")
    edges = {(e.source, e.target) for e in a.graph.call_edges}
    assert ("src/routes/orders.js::<POST /{id}/pay>", "src/services/payments.js::chargeOrder") in edges
    assert ("bin/cli.js::<cli refund>", "src/services/payments.js::refundOrder") in edges
    assert "stripe" in a.graph.stats["external_packages"]
    assert "Pool()" not in a.graph.stats["external_packages"]


def test_js_counted_but_not_parsed_without_tree_sitter(monkeypatch):
    from legacy2mcp.analysis.analyzers import javascript

    monkeypatch.setattr(javascript, "available", lambda: False)
    a = run_analysis(FIXTURES / "express_store")
    assert a.summary.languages["javascript"].files == 11
    assert a.entry_points == []
    assert a.scan.notes and "11 javascript file(s) counted but not parsed" in a.scan.notes[0]


def test_resource_for_survives_a_malformed_url():
    def eff(detail):
        return SideEffect(kind="http_out", op="write", call="requests.post", line=1, detail=detail)

    for detail in ("https://[::1/charge", "https://example.test／charge"):
        res = resource_for(eff(detail))
        assert res.id == "http:external"
        assert res.label == "external HTTP"
        assert res.kind == "http_out"
    assert resource_for(eff("https://payments.example.com/charge")).id == "http:payments.example.com"
    assert resource_for(eff("/health")).id == "http:self"
    assert resource_for(eff("https://example.test/a?next=://[x")).id == "http:example.test"


def test_analysis_finishes_with_a_malformed_outbound_url(tmp_path):
    (tmp_path / "app.py").write_text(
        "import requests\n"
        "from flask import Flask\n"
        "\n"
        "app = Flask(__name__)\n"
        "\n"
        "\n"
        '@app.route("/health")\n'
        "def health():\n"
        "    return {'ok': True}\n"
        "\n"
        "\n"
        "def charge(order_id):\n"
        '    r = requests.post("https://[::1/charge", timeout=5)\n'
        "    return r.status_code\n"
    )
    a = run_analysis(tmp_path)
    charge = next(f for f in a.modules[0].functions if f.qualname == "charge")
    assert [(e.kind, e.detail) for e in charge.side_effects] == [("http_out", "https://[::1/charge")]
    assert any(ep.path == "/health" for ep in a.entry_points)
    assert any(r.id == "http:external" for r in a.graph.resources)


def _effects_of_function(analysis, path, qualname):
    module = next(m for m in analysis.modules if m.path == path)
    function = next(f for f in module.functions if f.qualname == qualname)
    return [(e.kind, e.op, e.detail) for e in function.side_effects]


@pytest.mark.parametrize(
    "filename, source, qualname, expected",
    [
        (
            "app.py",
            "import requests\n"
            "from flask import Flask\n"
            "\n"
            "app = Flask(__name__)\n"
            "\n"
            "\n"
            '@app.route("/charge", methods=["POST"])\n'
            "def charge():\n"
            '    requests.post("https://example-user:FAKE_PASSWORD@example.test/charge")\n',
            "charge",
            ("http_out", "write", "https://example.test/charge"),
        ),
        (
            "app.py",
            "def dump():\n"
            '    open("ftp://example-user:FAKE_PASSWORD@example.test/dump.csv", "w")\n',
            "dump",
            ("file", "write", "ftp://example.test/dump.csv"),
        ),
        (
            "app.py",
            "def dump():\n"
            '    open("data/out.csv", "w")\n',
            "dump",
            ("file", "write", "data/out.csv"),
        ),
        (
            "app.js",
            "async function send() {\n"
            '  await fetch("https://example-user:FAKE_PASSWORD@example.test/charge",'
            ' { method: "POST" });\n'
            "}\n",
            "send",
            ("http_out", "write", "https://example.test/charge"),
        ),
        (
            "app.ts",
            "async function send() {\n"
            '  await fetch("https://example-user:FAKE_PASSWORD@example.test/charge",'
            ' { method: "POST" });\n'
            "}\n",
            "send",
            ("http_out", "write", "https://example.test/charge"),
        ),
        (
            "App.java",
            "package app;\n"
            "\n"
            "public class App {\n"
            "    public void charge(RestTemplate rest) {\n"
            "        rest.postForObject(\n"
            '            "https://example-user:FAKE_PASSWORD@example.test/charge",\n'
            "            request, String.class);\n"
            "    }\n"
            "}\n",
            "App.charge",
            ("http_out", "write", "https://example.test/charge"),
        ),
        (
            "Application.kt",
            "package app\n"
            "\n"
            "import io.ktor.client.HttpClient\n"
            "import io.ktor.client.engine.cio.CIO\n"
            "import io.ktor.client.request.*\n"
            "import io.ktor.server.application.Application\n"
            "import io.ktor.server.application.routing\n"
            "import io.ktor.server.routing.get\n"
            "\n"
            "fun Application.module() {\n"
            "    val http = HttpClient(CIO)\n"
            "    routing {\n"
            '        get("/pay") {\n'
            '            http.patch("https://example-user:FAKE_PASSWORD@example.test/charge")\n'
            "        }\n"
            "    }\n"
            "}\n",
            "<GET /pay>",
            ("http_out", "write", "https://example.test/charge"),
        ),
    ],
    ids=[
        "python-http",
        "python-file-url",
        "python-file-path",
        "javascript-fetch",
        "typescript-fetch",
        "java-resttemplate",
        "kotlin-ktor-patch",
    ],
)
def test_run_analysis_strip_userinfo_from_recorded_urls(tmp_path, filename, source, qualname, expected):
    # Every producer records the outbound URL it was given; the recorded detail
    # must be the same URL without its userinfo part.
    source_dir = tmp_path / "src"
    source_dir.mkdir()
    (source_dir / filename).write_text(source)
    analysis = run_analysis(source_dir)
    effects = _effects_of_function(analysis, filename, qualname)
    assert len(effects) == 1, f"expected one side effect on {qualname}, got {effects!r}"
    assert effects[0] == expected


def test_run_analysis_collapses_credentials_into_one_host_resource(tmp_path):
    # Accounts are not part of a resource's identity: the same host collapses
    # into one resource regardless of whose credentials the URL carried, while
    # an explicit port keeps its own resource.
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text(
        "import requests\n"
        "from flask import Flask\n"
        "\n"
        "app = Flask(__name__)\n"
        "\n"
        "\n"
        '@app.route("/charge", methods=["POST"])\n'
        "def charge():\n"
        '    requests.post("https://example-user:FAKE_PASSWORD@example.test/charge")\n'
        "\n"
        "\n"
        '@app.route("/refund", methods=["POST"])\n'
        "def refund():\n"
        '    requests.post("https://example-user@example.test/refund")\n'
        "\n"
        "\n"
        '@app.route("/status", methods=["GET"])\n'
        "def status():\n"
        '    requests.post("https://example.test/status")\n'
        "\n"
        "\n"
        '@app.route("/secure", methods=["POST"])\n'
        "def secure():\n"
        '    requests.post("https://example-user:FAKE_PASSWORD@example.test:8443/charge")\n'
    )
    analysis = run_analysis(tmp_path / "src")
    http_resources = sorted(r.id for r in analysis.graph.resources if r.kind == "http_out")
    assert http_resources == ["http:example.test", "http:example.test:8443"]
    data = {(d.function, d.resource, d.op) for d in analysis.graph.data_edges}
    assert ("app.py::charge", "http:example.test", "write") in data, sorted(data)
    assert ("app.py::refund", "http:example.test", "write") in data, sorted(data)
    assert ("app.py::status", "http:example.test", "write") in data, sorted(data)
    assert ("app.py::secure", "http:example.test:8443", "write") in data, sorted(data)
    for resource in analysis.graph.resources:
        assert "example-user" not in resource.id and "FAKE_PASSWORD" not in resource.id
        assert "example-user" not in resource.label and "FAKE_PASSWORD" not in resource.label
        assert "@" not in resource.id and "@" not in resource.label


@pytest.mark.parametrize(
    "detail, resource_id, label",
    [
        ("https://example-user:FAKE_PASSWORD@example.test/charge", "http:example.test", "example.test"),
        ("https://[REDACTED]@example.test/charge", "http:example.test", "example.test"),
        ("https://example.test/charge", "http:example.test", "example.test"),
        ("  https://example-user:FAKE_PASSWORD@example.test/charge", "http:example.test", "example.test"),
        ("HTTPS://example-user:FAKE_PASSWORD@Example.Test:8443/p?#", "http:Example.Test:8443",
         "Example.Test:8443"),
        ("https://example-user:FAKE_PASSWORD@[2001:db8::1]:443/p", "http:[2001:db8::1]:443",
         "[2001:db8::1]:443"),
        ("https://example-user:FAKE_PASSWORD@[::1/charge", "http:external", "external HTTP"),
        ("https://example-user:FAKE_PASSWORD@/charge", "http:external", "external HTTP"),
        ("https://exa mpl@e.test/", "http:external", "external HTTP"),
        ("/health", "http:self", "own API (relative URL)"),
        ("//example-user:FAKE_PASSWORD@example.test/charge", "http:self", "own API (relative URL)"),
    ],
    ids=[
        "raw-userinfo",
        "masked-userinfo",
        "clean-url",
        "leading-whitespace",
        "uppercase-scheme-explicit-port",
        "ipv6-host",
        "malformed-host",
        "missing-host",
        "space-in-authority",
        "relative-path",
        "scheme-relative",
    ],
)
def test_resource_for_ignores_url_userinfo(detail, resource_id, label):
    # The resource identity never keeps userinfo, and the caller's effect is
    # not mutated: its detail stays the very same string object.
    effect = SideEffect(kind="http_out", op="write", call="x", line=1, detail=detail)
    resource = resource_for(effect)
    assert resource.id == resource_id
    assert resource.label == label
    assert resource.kind == "http_out"
    assert effect.detail is detail


def _module_with_one_effect(path, detail):
    return Module(
        path=path, language="python", name=path.rsplit(".", 1)[0], lines=1,
        functions=[Function(
            qualname="run", line=1, end_line=1,
            side_effects=[SideEffect(kind="http_out", op="write", call="requests.post", line=1, detail=detail)],
        )],
    )


def test_build_graph_direct_effects_collapse_credentials():
    # Raw, previously masked and already clean versions of one URL are one
    # resource, and the caller's effects keep their original details.
    raw = "https://example-user:FAKE_PASSWORD@example.test/charge"
    masked = "https://[REDACTED]@example.test/charge"
    clean = "https://example.test/charge"
    modules = [
        _module_with_one_effect("raw.py", raw),
        _module_with_one_effect("masked.py", masked),
        _module_with_one_effect("clean.py", clean),
    ]
    graph = build_graph(modules)
    assert [(r.id, r.label) for r in graph.resources] == [("http:example.test", "example.test")]
    assert {(d.function, d.resource, d.op) for d in graph.data_edges} == {
        ("raw.py::run", "http:example.test", "write"),
        ("masked.py::run", "http:example.test", "write"),
        ("clean.py::run", "http:example.test", "write"),
    }
    assert [m.functions[0].side_effects[0].detail for m in modules] == [raw, masked, clean]
