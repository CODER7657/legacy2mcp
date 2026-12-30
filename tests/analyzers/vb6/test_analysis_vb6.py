"""Public pipeline contract for exported VB6 and VBA source."""

from __future__ import annotations

import json
import re
import shutil
import time
from pathlib import Path

import pytest

from legacy2mcp.analysis.pipeline import run_analysis

READ, LOW, HIGH = "read_only", "low_risk_write", "high_risk"
SELECT = 'db.Execute "SELECT * FROM Orders"'
DELETE = 'db.Execute "DELETE FROM Orders"'
DB = "Private db As ADODB.Connection"
ORDERS = Path(__file__).parents[2] / "fixtures" / "analyze" / "vb6_orders"


def _module(body, name="Desk"):
    return f'Attribute VB_Name = "{name}"\nOption Explicit\n{DB}\n{body}\n'


def _form(body, controls="", name="Desk", kind="VB.Form"):
    return f"VERSION 5.00\nBegin {kind} {name}\n{controls}\nEnd\n" + _module(body, name)


def _scan(tmp_path, **files):
    for filename, source in files.items():
        (tmp_path / filename).write_text(source, encoding="utf-8")
    analysis = run_analysis(tmp_path)
    assert not analysis.tools
    assert not any(m.parse_error for m in analysis.modules)
    return analysis


def _flow(analysis, name="Desk.Main", kind="cli_command"):
    flow, = (f for f in analysis.flows if f.entry_name == name and f.entry_kind == kind)
    if flow.risk != READ:
        assert any(r.level == flow.risk and r.text for r in flow.reasons)
    return flow


def _main(tmp_path, body, declarations="", helpers=""):
    source = _module(f"{declarations}\nSub Main()\n{body}\nEnd Sub\n{helpers}")
    return _flow(_scan(tmp_path, **{"export.bas": source}))


# 1. Include a real module so an empty scan cannot pass as successful filtering.
@pytest.mark.parametrize("filename,source", [
    ("Receipt.cls", "public class Receipt { public void listOrders() {} }"),
    ("receipt.cls", r"\ProvidesClass{receipt}"),
    ("receipt.cls", "CLASS Receipt:\nEND CLASS."),
    ("receipt.bas", 'CLS\nPRINT "Receipt"\nEND'),
])
def test_other_languages_are_skipped(tmp_path, filename, source):
    result = _scan(tmp_path, **{filename: source, "ok.bas": _module(f"Sub Main()\n{SELECT}\nEnd Sub")})
    assert [m.path for m in result.modules] == ["ok.bas"]
    assert _flow(result).risk == READ


@pytest.mark.parametrize("source", ["", "' Call Missing", "Rem Kill fileName"])
def test_empty_or_comment_only(tmp_path, source):
    assert not _scan(tmp_path, **{"blank.bas": source}).flows


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "cp1252"])
@pytest.mark.parametrize("newline", ["\n", "\r", "\r\n"])
def test_export_formats(tmp_path, encoding, newline):
    source = _module('Sub Main()\nDoCmd.OpenQuery "Crème"\nEnd Sub')
    (tmp_path / "export.bas").write_bytes(source.replace("\n", newline).encode(encoding))
    flow = _flow(_scan(tmp_path))
    assert flow.risk in (LOW, HIGH)
    assert any("Crème" in r.text for r in flow.reasons)


# 2–3. Keep statement boundaries and both conditional definitions.
@pytest.mark.parametrize("body", [
    'Call db.Execute( _\n "DELETE FROM Orders")',
    'db.Execute "DEL" & _\n "ETE FROM Orders"',
    f"{SELECT}: {DELETE}",
    f"If ready Then {SELECT}: {DELETE} Else Debug.Print 0",
    f"If ready Then {SELECT} Else {DELETE}",
    'With rs\nWith db\n.Execute "DELETE FROM Orders"\nEnd With\nEnd With',
    f"100 {DELETE}",
    f"again: {DELETE}",
    f"On Error Resume Next\n{DELETE}",
])
def test_statement_forms(tmp_path, body):
    assert _main(tmp_path, body, "Dim ready As Boolean, rs As ADODB.Recordset").risk == HIGH


@pytest.mark.parametrize("first,second", [(SELECT, DELETE), (DELETE, SELECT), (SELECT, SELECT)])
def test_conditional_definitions(tmp_path, first, second):
    source = _module(f"""#If VBA7 Then
Sub Main()
{first}
End Sub
#Else
Sub Main()
{second}
End Sub
#End If""")
    result = _scan(tmp_path, **{"desk.bas": source})
    assert len(result.flows) == 1
    assert _flow(result).risk == (HIGH if DELETE in (first, second) else READ)


def test_nested_with_restores_outer_receiver(tmp_path):
    body = """With db
With rs
.MoveNext
End With
.Execute "SELECT * FROM Orders"
End With"""
    assert _main(tmp_path, body, "Dim rs As ADODB.Recordset").risk == READ


# 4. Even a complete read in the damaged module cannot be trusted.
@pytest.mark.parametrize("tail", [
    'MsgBox "unfinished\nEnd Sub', "", "Call db.Execute( _", "End Sub\nEnd Sub",
])
def test_parse_error_is_local(tmp_path, tail):
    (tmp_path / "bad.bas").write_text(_module(f"Sub Browse()\n{SELECT}\n{tail}", "Bad"))
    (tmp_path / "good.bas").write_text(_module(f"Sub Main()\n{SELECT}\nEnd Sub"))
    result = run_analysis(tmp_path)
    modules = {m.path: m for m in result.modules}
    assert modules["bad.bas"].parse_error
    assert not modules["good.bas"].parse_error
    assert _flow(result).risk == READ
    assert all(f.risk != READ for f in result.flows if f.entry_name.startswith("Bad."))


# 5. ADO can persist an edit without an explicit Update.
@pytest.mark.parametrize("library,body", [
    ("ADODB", "rs!Total = 1"),
    ("ADODB", 'rs("Total") = 1'),
    ("ADODB", 'rs.Fields("Total").Value = 1'),
    ("ADODB", "With rs\n!Total = 1\nEnd With"),
    ("ADODB", "rs!Total = 1\nrs.MoveNext"),
    ("ADODB", "rs.AddNew"),
    ("DAO", "rs.Edit"),
    ("DAO", "rs.Update"),
    ("ADODB", "rs.UpdateBatch"),
    ("DAO", "rs.Delete"),
    ("ADODB", "rs.Delete"),
])
def test_recordset(tmp_path, library, body):
    flow = _main(tmp_path, body, f"Dim rs As {library}.Recordset")
    assert flow.risk == (HIGH if body == "rs.Delete" else LOW)


# 6–7. Only fully known SQL may be classified as a read.
@pytest.mark.parametrize("body,risk", [
    ('s = "SELECT * "\ns = s & "FROM Orders"\ndb.Execute s', READ),
    ('s = "DEL"\ns = s & "ETE FROM Orders"\ndb.Execute s', HIGH),
    (f's = "DELETE FROM Orders"\n{SELECT}', READ),
    ('s = "SELECT * FROM Orders"\ndb.Execute s\ns = "DELETE FROM Orders"\ndb.Execute s', HIGH),
    ('DoCmd.RunSQL "UPDATE Orders SET Paid = 1"', LOW),
    ('db.Execute "INSERT INTO Orders (Total) VALUES (1)"', LOW),
    ('rs.Open "SELECT * FROM Orders", db', READ),
    ('db.Execute "SELECT * INTO [Order Archive] FROM Orders"', LOW),
])
def test_sql(tmp_path, body, risk):
    assert _main(tmp_path, body, "Dim s As String, rs As ADODB.Recordset").risk == risk


@pytest.mark.parametrize("build", [
    "s = part",
    's = "SELECT * FROM Orders"\nIf flag Then\ns = part\nElse\ns = "SELECT 1"\nEnd If',
    'If flag Then\ns = "SELECT 1"\nElse\ns = "DELETE FROM Orders"\nEnd If',
    'If flag Then\ns = "DELETE FROM Orders"\nElse\ns = "SELECT 1"\nEnd If',
])
def test_partial_sql(tmp_path, build):
    source = _module(f"""Public Sub Browse(part As String, flag As Boolean)
Dim s As String, i As Long
{build}
db.Execute s
End Sub""")
    result = _scan(tmp_path, **{"desk.bas": source})
    assert _flow(result, "Desk.Browse").risk in (LOW, HIGH)


# As in the other languages: what the statement does is known, only its table or filter isn't.
@pytest.mark.parametrize("build", [
    's = "SELECT * FROM " & part',
    's = "SELECT 1"\nFor i = 1 To 3\ns = s & part\nNext i',
])
def test_sql_that_starts_as_a_select_is_a_read(tmp_path, build):
    source = _module(f"""Public Sub Browse(part As String, flag As Boolean)
Dim s As String, i As Long
{build}
db.Execute s
End Sub""")
    result = _scan(tmp_path, **{"desk.bas": source})
    assert _flow(result, "Desk.Browse").risk == READ


def test_control_supplies_sql(tmp_path):
    form = _form('Private Sub Form_Load()\ndb.Execute txtSql.Text\nEnd Sub', "Begin VB.TextBox txtSql\nEnd")
    result = _scan(tmp_path, **{"desk.frm": form})
    assert _flow(result, "Desk.Form_Load", "message_handler").risk in (LOW, HIGH)


@pytest.mark.parametrize("verb,risk", [("SELECT *", READ), ("DELETE", HIGH)])
def test_public_sql_constant(tmp_path, verb, risk):
    constants = _module(f'Public Const QueryText As String = "{verb}" & " FROM Orders"', "Queries")
    main = _module("Sub Main()\ndb.Execute QueryText\nEnd Sub")
    assert _flow(_scan(tmp_path, **{"a.bas": constants, "b.bas": main})).risk == risk


# 8. A visible read must not mask an unresolved operation.
@pytest.mark.parametrize("call", [
    'DoCmd.OpenQuery "qryBatch"',
    "Application.Run taskName",
    "CallByName target, taskName, vbMethod",
    "target.Browse",
    "Call Missing",
    "ExternalTask",
])
def test_unverified_calls(tmp_path, call):
    declarations = 'Private Declare Sub ExternalTask Lib "DeskTools.dll" ()\nDim taskName As String, target As Object'
    flow = _main(tmp_path, f"{SELECT}\n{call}", declarations)
    assert flow.risk in (LOW, HIGH)
    if "OpenQuery" in call:
        assert any("qryBatch" in r.text for r in flow.reasons)


@pytest.mark.parametrize("command,risk", [
    ('"viewer.exe"', LOW), ('"viewer" & ".exe"', LOW), ("cmd", HIGH), ('"viewer " & cmd', HIGH),
])
def test_shell(tmp_path, command, risk):
    flow = _main(tmp_path, f"Shell {command}", "Dim cmd As String")
    assert flow.risk == risk
    assert any("runs a program" in r.text for r in flow.reasons)


# 9–10. Follow the graph even in the presence of cycles and error handling.
def test_depth_limit(tmp_path):
    helpers = "".join(f"Private Sub Hop{i}()\nHop{i+1}\nEnd Sub\n" for i in range(12))
    helpers += f"Private Sub Hop12()\n{DELETE}\nEnd Sub"
    assert _main(tmp_path, f"{SELECT}\nHop0", helpers=helpers).risk in (LOW, HIGH)


def test_cycle(tmp_path):
    helpers = f"Private Sub CheckBatch()\nIf retry Then Main\n{DELETE}\nEnd Sub"
    assert _main(tmp_path, "CheckBatch", "Dim retry As Boolean", helpers).risk == HIGH


@pytest.mark.parametrize("call,risk", [("Browse", HIGH), ("West.Browse", READ), ("East.Browse", HIGH)])
def test_two_public_matches(tmp_path, call, risk):
    result = _scan(tmp_path, **{
        "a.bas": _module(f"Sub Main()\n{call}\nEnd Sub"),
        "b.bas": _module(f"Public Sub Browse()\n{SELECT}\nEnd Sub", "West"),
        "c.bas": _module(f"Public Sub Browse()\n{DELETE}\nEnd Sub", "East"),
    })
    flow = _flow(result)
    assert flow.risk == risk
    if call == "Browse":
        assert any("resolved" in r.text for r in flow.reasons)


def test_same_module_wins(tmp_path):
    local = _module(f"Sub Main()\nBrowse\nEnd Sub\nPrivate Sub Browse()\n{SELECT}\nEnd Sub")
    other = _module(f"Public Sub Browse()\n{DELETE}\nEnd Sub", "West")
    assert _flow(_scan(tmp_path, **{"a.bas": local, "b.bas": other})).risk == READ


# 11–13. Anchor each negative case with a read so dropped flows fail too.
@pytest.mark.parametrize("body", [
    "Dim items As New Collection\nitems.Add 1",
    "Dim a(3) As Long\na(1) = 2",
    'Debug.Print "Shell cmd"',
    'MsgBox "DELETE FROM Orders: Call Missing"',
    f"Rem {DELETE}",
    f"' {DELETE}",
    f"' continued _\n{DELETE}",
    "On Error Resume Next",
    "Dim rs As ADODB.Recordset\nDebug.Print rs!Total",
])
def test_no_spurious_writes(tmp_path, body):
    assert _main(tmp_path, f"{body}\n{SELECT}").risk == READ


@pytest.mark.parametrize("call,helper", [
    ('Kill "x"', "Private Sub Kill(path As String)\nDebug.Print path\nEnd Sub"),
    ('Shell "x"', "Private Function Shell(cmd As String) As Long\nShell = 0\nEnd Function"),
    ("Browse", f"Private Sub Browse()\n{SELECT}\nEnd Sub"),
])
def test_known_calls(tmp_path, call, helper):
    assert _main(tmp_path, f"{call}\n{SELECT}", helpers=helper).risk == READ


def test_excel_rows_are_not_recordset_deletes(tmp_path):
    assert _main(tmp_path, f"{SELECT}\nRows(1).Delete").risk != HIGH


def test_cell_writes_count_once(tmp_path):
    flow = _main(tmp_path, 'Range("A1").Value = 1\nCells(2, 1).Value = 2')
    assert flow.risk == LOW
    assert len([r for r in flow.reasons if r.level == LOW]) == 1


@pytest.mark.parametrize("target", ['Range("A1")', "Cells(2, 1)"])
def test_individual_cell_write(tmp_path, target):
    assert _main(tmp_path, f"{target}.Value = 1").risk == LOW


# 14–15. Form identity, event sources and qualified calls.
def test_control_must_belong_to_the_form(tmp_path):
    handlers = f"""Private Sub cmdSave_Click()
{DELETE}
End Sub
Private Sub cmdOld_Click()
{DELETE}
End Sub"""
    control = "Begin VB.Frame fraActions\nBegin VB.CommandButton cmdSave\nEnd\nEnd"
    result = _scan(tmp_path, **{f"{n}.frm": _form(handlers, control, n) for n in ("East", "West")})
    assert len(result.flows) == 2
    assert len({f.id for f in result.flows}) == 2
    for name in ("East", "West"):
        assert _flow(result, f"{name}.cmdSave_Click", "message_handler").risk == HIGH


@pytest.mark.parametrize("control,params,property_line", [
    ("cmd_Save", "", ""), ("cmdSave", "Index As Integer", "Index = 0"),
])
def test_control_names(tmp_path, control, params, property_line):
    name = f"{control}_Click"
    form = _form(f"Private Sub {name}({params})\n{SELECT}\nEnd Sub",
                 f"Begin VB.CommandButton {control}\n{property_line}\nEnd")
    assert _flow(_scan(tmp_path, **{"x.frm": form}), f"Desk.{name}", "message_handler").risk == READ


def test_userform_without_control_list(tmp_path):
    form = _form(f"Private Sub cmdView_Click()\n{SELECT}\nEnd Sub",
                 kind="{C62A69F0-16DC-11CE-9E98-00AA00574A4F}")
    result = _scan(tmp_path, **{"x.frm": form})
    assert _flow(result, "Desk.cmdView_Click", "message_handler").risk == READ


def test_with_events(tmp_path):
    source = _module(f"""Private WithEvents button As MSForms.CommandButton
Private Sub button_Click()
{DELETE}
End Sub""")
    result = _scan(tmp_path, **{"events.cls": source})
    assert _flow(result, "Desk.button_Click", "message_handler").risk == HIGH


def test_me_and_caption(tmp_path):
    source = _form(f"""Private Sub Form_Load()
Me.Caption = "Orders"
Me.bROWSE
End Sub
Private Sub Browse()
{SELECT}
End Sub""")
    result = _scan(tmp_path, **{"desk.frm": source})
    assert _flow(result, "Desk.Form_Load", "message_handler").risk == READ


@pytest.mark.parametrize("suffix,call", [
    ("bas", "bRowse 1"), ("bas", "wEST.bROWSE 1"), ("cls", "Dim obj As New West\nobj.Browse 1"),
])
def test_known_target(tmp_path, suffix, call):
    helper = _module(f"Public Sub Browse(n As Long)\n{DELETE}\nEnd Sub", "West")
    main = _module(f"Sub Main()\n{call}\nEnd Sub")
    result = _scan(tmp_path, **{"desk.bas": main, f"export.{suffix}": helper})
    assert _flow(result).risk == HIGH
    assert len(result.flows) == 1


@pytest.mark.parametrize("signature,end", [
    ("Sub Browse()", "Sub"), ("Public Sub Browse(Optional n As Long = 1)", "Sub"),
    ("Public Sub Browse(n As Long)", "Sub"), ("Public Function Browse(n As Long) As Long", "Function"),
])
def test_uncalled_public_procedure_and_filename_fallback(tmp_path, signature, end):
    source = f"Option Explicit\n{DB}\n{signature}\n{SELECT}\nEnd {end}"
    assert _flow(_scan(tmp_path, **{"Desk.bas": source}), "Desk.Browse").risk == READ


@pytest.mark.parametrize("params", ["", "Optional n As Long = 1"])
def test_callable_macro_stays_an_entry_when_called(tmp_path, params):
    source = _module(f"Sub Main()\nBrowse\nEnd Sub\nPublic Sub Browse({params})\n{SELECT}\nEnd Sub")
    result = _scan(tmp_path, **{"desk.bas": source})
    assert _flow(result).risk == _flow(result, "Desk.Browse").risk == READ


@pytest.mark.parametrize("options", ["", ", Schedule:=False"])
def test_ontime(tmp_path, options):
    source = _module(f"""Sub Main()
Dim t As Date
Application.OnTime t, "Browse"{options}
End Sub
Public Sub Browse()
{SELECT}
End Sub""")
    result = _scan(tmp_path, **{"desk.bas": source})
    jobs = [f.entry_name for f in result.flows if f.entry_kind == "scheduled_job"]
    assert jobs == ([] if options else ["Desk.Browse"])
    if options:
        assert _flow(result, "Desk.Browse").risk == READ


def test_effectless_entries_are_counted_together(tmp_path):
    source = _module("Sub Main()\nDebug.Print 1\nEnd Sub\nPublic Sub Browse()\nEnd Sub")
    result = _scan(tmp_path, **{"desk.bas": source})
    assert not result.flows
    assert len([note for note in result.scan.notes if re.search(r"\b2\b", note)]) == 1


@pytest.mark.parametrize("mode,risk", [
    ("Input", READ), ("Output", LOW), ("Append", LOW), ("Binary", LOW), ("Random", LOW),
])
def test_file_modes(tmp_path, mode, risk):
    assert _main(tmp_path, f'Open "orders.dat" For {mode} As #1\nClose #1').risk == risk


@pytest.mark.parametrize("body", [
    'Kill "batch.dat"', 'FileCopy "a.dat", "b.dat"',
    'Dim fs As New Scripting.FileSystemObject\nfs.CreateTextFile "batch.txt"',
])
def test_file_writes(tmp_path, body):
    assert _main(tmp_path, body).risk == LOW


@pytest.mark.parametrize("client", ["MSXML2.XMLHTTP", "WinHttp.WinHttpRequest"])
@pytest.mark.parametrize("method,risk", [("GET", READ), ("POST", HIGH)])
def test_http(tmp_path, client, method, risk):
    body = f'req.Open "{method}", "https://orders.invalid/batch", False\nreq.Send'
    assert _main(tmp_path, body, f"Dim req As {client}").risk == risk


@pytest.mark.parametrize("client", ["Outlook.MailItem", "CDO.Message"])
def test_mail(tmp_path, client):
    assert _main(tmp_path, "msg.Send", f"Dim msg As {client}").risk == HIGH


@pytest.mark.parametrize("body", [
    'db.Open "Provider=Example;User ID=desk;Password=Marker7249;"',
    'Const conn As String = "DSN=Example;PWD=Marker7249;"\ndb.Open conn',
    'Dim req As MSXML2.XMLHTTP\nreq.Open "POST", "https://desk:Marker7249@orders.invalid/"\nreq.Send',
])
def test_credentials_stay_out_of_json(tmp_path, body):
    source = _module(f"Sub Main()\n{body}\n{SELECT}\nEnd Sub")
    result = _scan(tmp_path, **{"desk.bas": source})
    _flow(result)
    assert "Marker7249" not in json.dumps(result.to_dict())


def test_orders_project(tmp_path):
    shutil.copytree(ORDERS, tmp_path, dirs_exist_ok=True)
    result = _scan(tmp_path)
    assert {m.path for m in result.modules if m.language == "vb6"} == {
        "frmOrder.frm", "clsOrder.cls", "modMain.bas", "modPayments.bas",
    }
    assert _flow(result, "frmOrder.Form_Load", "message_handler").risk == READ
    assert _flow(result, "frmOrder.cmdSave_Click", "message_handler").risk == LOW
    assert _flow(result, "modPayments.ReconcilePayments").risk == HIGH
    assert _flow(result, "modPayments.RefreshLedger").risk in (LOW, HIGH)
    assert _flow(result, "modMain.Main").risk in (LOW, HIGH)
    assert "frmOrder.lstOrders_Click" not in {f.entry_name for f in result.flows}


def test_python_flows_unchanged(tmp_path):
    (tmp_path / "app.py").write_text("""from flask import Flask
app = Flask(__name__)

@app.get("/orders")
def orders():
    missing_helper()
    return "orders"
""")
    before = run_analysis(tmp_path).flows
    assert before
    shutil.copytree(ORDERS, tmp_path, dirs_exist_ok=True)
    result = run_analysis(tmp_path)
    assert _flow(result, "modPayments.ReconcilePayments").risk == HIGH
    assert [f for f in result.flows if f.entry_kind == "http_route"] == before


def test_long_line_is_read_quickly(tmp_path):
    body = 'MsgBox "' + "Call a." * 4000 + '"'
    start = time.perf_counter()
    assert _main(tmp_path, f"{body}\n{DELETE}").risk == HIGH
    assert time.perf_counter() - start < 10
