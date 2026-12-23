from __future__ import annotations

import json
import re
from html.parser import HTMLParser
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from legacy2mcp import cli
from legacy2mcp.analysis.model import Analysis
from legacy2mcp.analysis.pipeline import run_analysis
from legacy2mcp.analysis.report import render_html

FIXTURES = Path(__file__).parent / "fixtures" / "analyze"


@pytest.fixture(scope="module")
def html() -> str:
    return render_html(run_analysis(FIXTURES / "express_store"))


class _Scripts(HTMLParser):
    """Collect every <script> element (any case) with its attributes and text."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.scripts: list[tuple[dict, str]] = []
        self.links = 0
        self._attrs: dict | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "script":
            self._attrs, self._buf = dict(attrs), []
        elif tag == "link":
            self.links += 1

    def handle_data(self, data):
        if self._attrs is not None:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._attrs is not None:
            self.scripts.append((self._attrs, "".join(self._buf)))
            self._attrs = None


def _parse(html: str) -> _Scripts:
    parser = _Scripts()
    parser.feed(html)
    return parser


def _embedded(html: str) -> dict:
    (data,) = [text for attrs, text in _parse(html).scripts if attrs.get("id") == "analysis-data"]
    return json.loads(data)


def test_report_is_self_contained(html):
    # No external scripts, styles, fonts, images or fetches.
    parsed = _parse(html)
    assert all("src" not in attrs for attrs, _ in parsed.scripts)
    assert parsed.links == 0
    assert "@import" not in html
    assert not re.search(r"url\(\s*['\"]?https?:", html)
    assert "connect-src 'none'" in html
    assert re.search(r"fetch\(|XMLHttpRequest", _app_js(html)) is None


def _inline_js(html: str) -> list[str]:
    return [text for attrs, text in _parse(html).scripts if not attrs]


def _app_js(html: str) -> str:
    return _inline_js(html)[-1]


def test_embedded_analysis_round_trips(html):
    data = _embedded(html)
    assert Analysis.from_dict(data).project == "express_store"
    assert len(data["flows"]) == 10 and data["tools"]


def _embedded_raw(html: str) -> str:
    (data,) = [text for attrs, text in _parse(html).scripts if attrs.get("id") == "analysis-data"]
    return data


def test_hostile_strings_cannot_break_out_of_script(tmp_path):
    (tmp_path / "app.py").write_text(
        'from flask import Flask\napp = Flask(__name__)\n\n@app.get("/x")\n'
        'def x():\n    """</script><script>alert(1)</script> <!-- &  """\n'
    )
    out = render_html(run_analysis(tmp_path))
    assert "<script>alert(1)" not in out
    assert "</script>" not in _embedded_raw(out)
    assert _embedded(out)["flows"][0]["name"].startswith("</script><script>alert(1)</script>")


def test_report_has_every_section_hook(html):
    js = _app_js(html)
    for title in ("Executive summary", "Codebase map", "Call graph and data flow", "Business flows",
                  "Proposed MCP tools", "Appendix: methodology and scope"):
        assert title in js
    assert "legacy2mcp-selections/1" in js


def test_report_has_copy_as_markdown(html):
    js = _app_js(html)
    assert "Copy as Markdown" in js
    assert "function flowMarkdown" in js
    assert "navigator.clipboard.writeText" in js


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_inline_scripts_parse(html, tmp_path):
    scripts = _inline_js(html)
    assert len(scripts) == 2  # cytoscape + app
    for i, js in enumerate(scripts):
        path = tmp_path / f"s{i}.js"
        path.write_text(js)
        result = subprocess.run(["node", "--check", str(path)], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr


def test_cli_analyze_writes_html_and_report_regenerates(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", ["legacy2mcp", "analyze", str(FIXTURES / "flask_shop"), "--no-ai", "--out", str(tmp_path)])
    cli.main()
    assert (tmp_path / "report.html").is_file() and (tmp_path / "analysis.json").is_file()
    (tmp_path / "report.html").unlink()
    monkeypatch.setattr(sys, "argv", ["legacy2mcp", "report", str(tmp_path)])
    cli.main()
    assert "flask_shop" in (tmp_path / "report.html").read_text()
    assert "Wrote" in capsys.readouterr().out


def test_cli_report_missing_file(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(sys, "argv", ["legacy2mcp", "report", str(tmp_path)])
    with pytest.raises(SystemExit) as exc:
        cli.main()
    assert exc.value.code == 1
    assert "run `legacy2mcp analyze` first" in capsys.readouterr().err


# A Ktor handler whose outbound URL literal carries userinfo credentials must
# still be analyzed and reported, but neither the raw detail nor any string
# derived from it (graph resource, risk reason, step label, tool description,
# approval reason) may keep those credentials in the saved artifacts.

KTOR_APP_WITH_CREDENTIAL_URL = """\
package app

import io.ktor.client.HttpClient
import io.ktor.client.engine.cio.CIO
import io.ktor.client.request.*
import io.ktor.server.application.Application
import io.ktor.server.application.routing
import io.ktor.server.routing.get
import io.ktor.server.routing.post

fun Application.module() {
    val http = HttpClient(CIO)
    routing {
        post("/charge") {
            http.patch("https://example-user:FAKE_PASSWORD@example.test/charge")
        }
        get("/control") {
            http.patch("https://control.example.test/status")
        }
    }
}
"""


def _analyze_ktor_app(monkeypatch, tmp_path):
    """Analyze the Ktor source with the real CLI and return the output directory."""
    source = tmp_path / "src"
    out = tmp_path / "out"
    source.mkdir()
    out.mkdir()
    (source / "App.kt").write_text(KTOR_APP_WITH_CREDENTIAL_URL)
    monkeypatch.setattr(
        sys, "argv", ["legacy2mcp", "analyze", str(source), "--no-ai", "--out", str(out)]
    )
    cli.main()
    return out


def _json_module(data, path):
    return next(m for m in data["modules"] if m["path"] == path)


def _effects_of(data, path, qualname):
    fn = next(f for f in _json_module(data, path)["functions"] if f["qualname"] == qualname)
    return [(e["kind"], e["op"], e["call"], e["detail"], e["verb"]) for e in fn["side_effects"]]


def _check_saved_analysis_omits_outbound_url_userinfo(data):
    """The saved analysis keeps the host but loses the userinfo credentials.

    Positive fields are checked first (entry points, the flows, their effect
    steps, the graph resources, the proposals and the approvals must all be
    present and populated), then every credential-bearing value is pinned to
    its exact clean form.
    """
    entries = {e["name"] for e in data["entry_points"]}
    assert {"POST /charge", "GET /control"} <= entries
    flow = next(f for f in data["flows"] if f["id"] == "post-charge")
    control_flow = next(f for f in data["flows"] if f["id"] == "get-control")
    proposal = next(t for t in data["tools"] if t["flow_id"] == "post-charge")
    control_proposal = next(t for t in data["tools"] if t["flow_id"] == "get-control")
    approval = next(a for a in data["orchestration"]["approvals"] if a["flow_id"] == "post-charge")
    control_approval = next(a for a in data["orchestration"]["approvals"] if a["flow_id"] == "get-control")
    assert flow["steps"] and control_flow["steps"]

    resources = {r["id"]: r for r in data["graph"]["resources"]}
    assert "http:example.test" in resources, f"resource ids: {sorted(resources)}"
    assert "http:control.example.test" in resources, f"resource ids: {sorted(resources)}"
    assert resources["http:example.test"] == {
        "id": "http:example.test", "kind": "http_out", "label": "example.test"
    }

    assert _effects_of(data, "App.kt", "<POST /charge>") == [
        ("http_out", "write", "http.patch", "https://example.test/charge", "PATCH")
    ]
    assert _effects_of(data, "App.kt", "<GET /control>") == [
        ("http_out", "write", "http.patch", "https://control.example.test/status", "PATCH")
    ]

    data_edges = {(d["function"], d["resource"], d["op"]) for d in data["graph"]["data_edges"]}
    assert ("App.kt::<POST /charge>", "http:example.test", "write") in data_edges, sorted(data_edges)
    assert ("App.kt::<GET /control>", "http:control.example.test", "write") in data_edges, sorted(data_edges)

    assert flow["risk"] == "high_risk"
    assert ("high_risk", "sends data to an external service (example.test)") in [
        (r["level"], r["text"]) for r in flow["reasons"]
    ], [(r["level"], r["text"]) for r in flow["reasons"]]
    effect_steps = [s for s in flow["steps"] if s["kind"] == "effect"]
    assert [(s["label"], s["resource"], s["op"]) for s in effect_steps] == [
        ("sends to example.test", "http:example.test", "write")
    ]
    assert [(fr["resource"], fr["op"]) for fr in flow["resources"]] == [("http:example.test", "write")]

    assert control_flow["risk"] == "high_risk"
    assert ("high_risk", "sends data to an external service (control.example.test)") in [
        (r["level"], r["text"]) for r in control_flow["reasons"]
    ], [(r["level"], r["text"]) for r in control_flow["reasons"]]

    assert proposal["description"] == "POST /charge. Changes example.test."
    assert control_proposal["description"] == "GET /control. Changes control.example.test."
    assert (approval["level"], approval["reason"]) == (
        "human", "sends data to an external service (example.test)")
    assert (control_approval["level"], control_approval["reason"]) == (
        "human", "sends data to an external service (control.example.test)")


def _assert_no_credentials_or_marker(text):
    assert "example-user" not in text
    assert "FAKE_PASSWORD" not in text
    # Nothing replaces the removed userinfo either: the artifact must not
    # carry a masking marker where the credentials used to be.
    assert "[REDACTED]" not in text


def test_analysis_json_omits_outbound_url_userinfo(monkeypatch, tmp_path):
    out = _analyze_ktor_app(monkeypatch, tmp_path)
    path = out / "analysis.json"
    assert path.is_file() and path.stat().st_size > 0
    data = json.loads(path.read_text())
    _check_saved_analysis_omits_outbound_url_userinfo(data)
    _assert_no_credentials_or_marker(path.read_text())


def test_report_html_omits_outbound_url_userinfo(monkeypatch, tmp_path):
    out = _analyze_ktor_app(monkeypatch, tmp_path)
    path = out / "report.html"
    assert path.is_file() and path.stat().st_size > 0
    html = path.read_text()
    _check_saved_analysis_omits_outbound_url_userinfo(_embedded(html))
    _assert_no_credentials_or_marker(html)

    # The saved JSON alone must rebuild the same clean report.
    path.unlink()
    monkeypatch.setattr(sys, "argv", ["legacy2mcp", "report", str(out)])
    cli.main()
    assert path.is_file() and path.stat().st_size > 0
    html = path.read_text()
    _check_saved_analysis_omits_outbound_url_userinfo(_embedded(html))
    _assert_no_credentials_or_marker(html)
