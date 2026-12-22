from __future__ import annotations

from pathlib import Path

from legacy2mcp.analysis.analyzers import asp, default_analyzers
from legacy2mcp.analysis.pipeline import run_analysis
from legacy2mcp.analysis.risk import rules
from legacy2mcp.analysis.walk import LANGUAGE_BY_EXT, SourceFile

FIXTURES = Path(__file__).parent / "fixtures" / "analyze"


def analyze(tmp_path: Path, rel: str, text: str):
    source = SourceFile(path=tmp_path / Path(rel).name, rel=rel, language="asp")
    return asp.AspAnalyzer().analyze(source, text)


def effects(result):
    return [(e.kind, e.op, e.detail, e.verb) for f in result.module.functions for e in f.side_effects]


def test_asp_extensions_and_registration():
    assert LANGUAGE_BY_EXT[".asp"] == LANGUAGE_BY_EXT[".inc"] == "asp"
    assert ("asp",) in [a.languages for a in default_analyzers()]


def test_page_route_query_and_form_methods(tmp_path: Path):
    get_res = analyze(
        tmp_path,
        "reports/orders.asp",
        '<% id = Request.QueryString("id") %>',
    )
    assert [(e.method, e.path) for e in get_res.entry_points] == [("GET", "/reports/orders.asp")]
    assert [(p.name, p.location) for p in get_res.entry_points[0].params] == [("id", "query")]

    post_res = analyze(
        tmp_path,
        "submit.asp",
        '<% note = Request.Form("note") %>',
    )
    assert [(e.method, e.path) for e in post_res.entry_points] == [("POST", "/submit.asp")]
    assert [(p.name, p.location) for p in post_res.entry_points[0].params] == [("note", "form")]


def test_include_directives_record_module_imports_and_inc_has_no_route(tmp_path: Path):
    inc_res = analyze(
        tmp_path,
        "includes/helper.inc",
        """<%
Sub Helper()
End Sub
%>
""",
    )
    assert inc_res.entry_points == []

    page_res = analyze(
        tmp_path,
        "admin/page.asp",
        """<!-- #include file="../includes/helper.inc" -->
<!-- #include virtual="/includes/auth.inc" -->
<% Response.Write "ok" %>
""",
    )
    assert page_res.module.imports == {
        "includes/auth.inc": "includes/auth",
        "includes/helper.inc": "includes/helper",
    }


def test_ado_sql_cdo_http_and_fso_side_effects(tmp_path: Path):
    res = analyze(
        tmp_path,
        "ops.asp",
        """<%
Dim conn, rs, msg, xhr, fso, ts
Set conn = Server.CreateObject("ADODB.Connection")
Set rs = conn.Execute("SELECT id FROM orders")
conn.Execute "DELETE FROM audit_log WHERE id = " & Request.Form("id")

Set msg = Server.CreateObject("CDO.Message")
msg.Send

Set xhr = Server.CreateObject("MSXML2.ServerXMLHTTP")
xhr.Open "POST", "https://hooks.example.com/notify", False
xhr.Send "{}"

Set fso = Server.CreateObject("Scripting.FileSystemObject")
Set ts = fso.OpenTextFile("logs/audit.log", 2, True)
ts.WriteLine "done"
%>
""",
    )
    found = effects(res)
    assert ("db", "read", "orders", "SELECT") in found
    assert ("db", "write", "audit_log", "DELETE") in found
    assert ("email", "write", "CDO.Message", "Send") in found
    assert ("http_out", "write", "https://hooks.example.com/notify", "post") in found
    assert ("file", "write", "logs/audit.log", "open_text_file") in found
    assert ("file", "write", "logs/audit.log", "writeline") in found


def test_single_line_if_parses_cleanly_and_broken_blocks_set_parse_error(tmp_path: Path):
    ok = analyze(
        tmp_path,
        "ok.asp",
        """<%
If Request.QueryString("mode") = "fast" Then Response.Write "ok"
%>
""",
    )
    assert ok.module.parse_error is None

    for bad_name, bad_src in (
        ("unclosed_tag.asp", "<% Dim x\nx = 1\n"),
        ("unclosed_str.asp", '<% Response.Write "hello\n%>'),
        ("unclosed_sub.asp", "<% Sub Broken()\nResponse.Write 1\n%>"),
        ("unclosed_if.asp", "<% If True Then\nResponse.Write 1\n%>"),
    ):
        bad = analyze(tmp_path, bad_name, bad_src)
        assert bad.module.parse_error is not None
        assert bad.module.language == "asp"


def test_intranet_fixture_flows_and_risk_reasons():
    analysis = run_analysis(FIXTURES / "asp_intranet")
    flows = {f.entry_name: f for f in analysis.flows}

    assert set(flows) == {"GET /orders.asp", "POST /update_note.asp", "POST /cancel_order.asp"}

    orders = flows["GET /orders.asp"]
    assert orders.risk == rules.READ_ONLY
    assert orders.authenticated is True

    note = flows["POST /update_note.asp"]
    assert note.risk == rules.LOW
    assert note.authenticated is False

    cancel = flows["POST /cancel_order.asp"]
    assert cancel.risk == rules.HIGH
    assert cancel.authenticated is True
    assert any(s.kind == "call" and s.function == "includes/notify.inc::PurgeOrderAndNotify" for s in cancel.steps)
    assert any(r.level == rules.HIGH and r.where.startswith("includes/notify.inc:") for r in cancel.reasons)
