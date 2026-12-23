from __future__ import annotations

from pathlib import Path

from legacy2mcp import cli
from legacy2mcp.discovery.classify import build_config
from legacy2mcp.discovery.report import render_html
from legacy2mcp.discovery.scan import (
    DbFinding,
    DbTableFinding,
    RouteFinding,
    RouteParam,
    ScanResult,
    SoapFinding,
)


def test_rest_report_lists_endpoints_and_write_gating():
    scan = ScanResult(
        routes=[
            RouteFinding(
                name="get_order",
                method="GET",
                path="/orders/{id}",
                description="",
                params=[RouteParam(name="id", location="path", type="integer")],
            ),
            RouteFinding(name="create_order", method="POST", path="/orders", description="", params=[]),
        ]
    )
    config, todos = build_config(scan, base_url="https://api.example.com")
    html = render_html(config, "https://github.com/example/repo", todos)

    assert "<html" in html
    assert "get_order" in html
    assert "create_order" in html
    assert "https://api.example.com" in html
    assert "disabled" in html  # write ops gated by default


def test_db_report_lists_tables_and_columns():
    scan = ScanResult(
        db=DbFinding(dialect="postgres", tables=[DbTableFinding(table="orders", columns=["id", "status"], file="models.py")])
    )
    config, todos = build_config(scan)
    html = render_html(config, "repo", todos)

    assert "orders" in html
    assert "id, status" in html
    assert "postgres" in html


def test_soap_report_mentions_wsdl():
    scan = ScanResult(soap=SoapFinding(wsdl_url="https://svc.example.com/Legacy?wsdl", file="client.py"))
    config, todos = build_config(scan)
    html = render_html(config, "repo", todos)

    assert "https://svc.example.com/Legacy?wsdl" in html
    assert "disabled" in html and "by default" in html


def test_report_escapes_untrusted_strings():
    scan = ScanResult(
        routes=[RouteFinding(name="x", method="GET", path="/x", description="<script>alert(1)</script>", params=[])]
    )
    config, todos = build_config(scan, base_url="https://api.example.com")
    html = render_html(config, "repo", todos)

    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html


def test_report_lists_todos():
    config, todos = build_config(ScanResult())
    html = render_html(config, "repo", todos)

    assert todos  # scaffold always has at least one todo
    for todo in todos:
        assert todo in html


def test_queue_report_lists_queues_and_publish_gating():
    config = {
        "adapters": [
            {
                "id": "legacy",
                "type": "queue",
                "config": {
                    "broker": "rabbitmq",
                    "url_env": "LEGACY_AMQP_URL",
                    "allow_write_operations": False,
                    "queues": [
                        {"name": "order-events", "direction": "both", "fields": [{"name": "orderId"}]},
                        {"name": "audit-log", "direction": "read"},
                    ],
                },
            }
        ]
    }
    html = render_html(config, "queues.yaml", [])

    assert "has no report template" not in html
    assert "<code>order-events</code>" in html and "<code>audit-log</code>" in html
    assert "peek (read-only), publish (disabled)" in html
    assert "LEGACY_AMQP_URL" in html
    assert "publish tools are currently <strong>disabled</strong>" in html


ADVICE = (
    "If the WSDL requires HTTP Basic authentication, set `auth.type` to `basic`, supply `auth.username` "
    "manually, and set `auth.password_env` to the name of the password environment variable. "
    "Use HTTPS and keep credentials out of `wsdl_url`."
)


def _run_scan(tmp_path: Path, client_line: str) -> Path:
    """Scan a one-file SOAP source through the real init CLI and return the output directory."""
    source = tmp_path / "src"
    out = tmp_path / "out"
    source.mkdir()
    out.mkdir()
    (source / "soap_client.py").write_text(f"from zeep import Client\n\n{client_line}\n")
    cli.main(["init", "--local-path", str(source), "--scan-only", "--no-chat", "--out", str(out / "scan.yaml")])
    return out


def test_scan_html_omits_wsdl_url_userinfo(tmp_path):
    out = _run_scan(tmp_path, 'client = Client("https://example-user:FAKE_PASSWORD@example.test/Service?wsdl")')
    html = (out / "scan.html").read_text()

    assert html
    assert "This server wraps a SOAP service described at" in html
    # Read the WSDL URL out of the <code> element so a leaked value shows up
    # verbatim in the failure text.
    marker = "described at <code>"
    start = html.index(marker) + len(marker)
    wsdl_code = html[start : html.index("</code>", start)]
    assert wsdl_code == "https://example.test/Service?wsdl"
    assert "disabled" in html and "by default" in html
    assert "example-user" not in html
    assert "FAKE_PASSWORD" not in html
    assert "[REDACTED]" not in html
    assert "Review auth: and allow_write_operations: before running. " + ADVICE in html
