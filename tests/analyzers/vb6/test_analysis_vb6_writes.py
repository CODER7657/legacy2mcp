"""Writes that are easy to miss in VB6 and VBA, harmless code that looks like one, and secrets.

Each case is one small procedure. A write must never come out as read-only.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from legacy2mcp.analysis.analyzers.vb6.analyzer import Vb6Analyzer, link_vb6
from legacy2mcp.analysis.pipeline import run_analysis
from legacy2mcp.analysis.walk import SourceFile

READ, LOW, HIGH = "read_only", "low_risk_write", "high_risk"
SELECT, DELETE = '"SELECT * FROM Orders"', '"DELETE FROM Orders"'
KILL = 'Kill "x"'
DECLARATIONS = """Private db As ADODB.Connection
Private rs As ADODB.Recordset
Private dd As DAO.Database
Private cmd As ADODB.Command
Private n As Long
"""


def _module(body, name="Desk"):
    return f'Attribute VB_Name = "{name}"\n{body}\n'


def _class(body, name):
    return "VERSION 1.0 CLASS\nBEGIN\n  MultiUse = -1\nEND\n" + _module(body, name)


def _risk(tmp_path, files, entry="Desk.Go"):
    """The risk of an entry point; one that isn't listed must be counted in the notes."""
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    analysis = run_analysis(tmp_path)
    risks = [f.risk for f in analysis.flows if f.entry_name == entry]
    if risks:
        return risks[0]
    assert any("not listed" in note for note in analysis.scan.notes)
    return "not listed"


def _go(tmp_path, body, declared="", helpers="", params="", **files):
    text = f"{declared}\n{DECLARATIONS}\nPublic Sub Go({params})\n{body}\nEnd Sub\n{helpers}"
    others = {name.replace("__", "."): source for name, source in files.items()}
    return _risk(tmp_path, {"desk.bas": _module(text), **others})


# -- what a variable can hold ------------------------------------------------

@pytest.mark.parametrize("body,helpers", [
    (f"Dim s\ns = {SELECT}\nSetIt s\ndb.Execute s", f"Sub SetIt(s)\ns = {DELETE}\nEnd Sub"),
    (f"Dim s\ns = {SELECT}\nCall SetIt(s)\ndb.Execute s", f"Sub SetIt(ByRef s)\ns = {DELETE}\nEnd Sub"),
    (f"Dim s\ns = {SELECT}\nIf SetIt(s) Then db.Execute s", f"Function SetIt(s)\ns = {DELETE}\nEnd Function"),
    (f"Dim s\ns = {SELECT}\nPass s\ndb.Execute s", f"Sub Pass(s)\nSetIt s\nEnd Sub\nSub SetIt(s)\ns = {DELETE}\nEnd Sub"),
    (f"cmd.CommandText = {SELECT}\nSetIt\ncmd.Execute", f"Sub SetIt()\ncmd.CommandText = {DELETE}\nEnd Sub"),
    (f"cmd.CommandText = {SELECT}\nSetIt cmd\ncmd.Execute", f"Sub SetIt(c)\nc.CommandText = {DELETE}\nEnd Sub"),
])
def test_sql_changed_by_a_called_procedure(tmp_path, body, helpers):
    assert _go(tmp_path, body, helpers=helpers) in (LOW, HIGH)


def test_sql_a_called_procedure_only_reads(tmp_path):
    body = f"Dim s\ns = {SELECT}\nShowIt s\ndb.Execute s"
    assert _go(tmp_path, body, helpers="Sub ShowIt(s)\nMsgBox s\nEnd Sub") == READ


@pytest.mark.parametrize("declared,params,body", [
    ("", "Optional s As String", f"If Len(s) = 0 Then s = {SELECT}\ndb.Execute s"),
    ("Public kept As String", "", f'If kept = "" Then kept = {SELECT}\ndb.Execute kept'),
    ("", "", f'Static s\nIf s = "" Then s = {SELECT}\ndb.Execute s\ns = {DELETE}'),
])
def test_sql_that_can_be_set_before_the_procedure_starts(tmp_path, declared, params, body):
    assert _go(tmp_path, body, declared, params=params) in (LOW, HIGH)


@pytest.mark.parametrize("change", [
    "Line Input #1, s", "Input #1, s", "Get #1, , s", 'Mid(s, 1, 6) = "DELETE"', "GetWindowText 1, s, 9",
])
def test_sql_changed_by_a_statement(tmp_path, change):
    declared = 'Private Declare Function GetWindowText Lib "user32" (ByVal h&, ByVal s$, ByVal n&) As Long'
    assert _go(tmp_path, f"Dim s\ns = {SELECT}\n{change}\ndb.Execute s", declared) in (LOW, HIGH)


@pytest.mark.parametrize("body,risk", [
    (f"s = {SELECT}\nIf n Then\ns = {DELETE}\nEnd If\ndb.Execute s", HIGH),
    (f"s = {DELETE}\nIf n Then\ns = {SELECT}\nElse\ns = {SELECT}\nEnd If\ndb.Execute s", READ),
    (f"s = {DELETE}\nIf n Then\ns = {SELECT}\nElseIf n > 2 Then\ns = {SELECT}\nEnd If\ndb.Execute s", HIGH),
    (f"s = {SELECT}\nIf n Then If n > 2 Then s = {DELETE} Else s = {SELECT}\ndb.Execute s", HIGH),
    (f"s = {DELETE}\nIf n Then If n > 2 Then s = {SELECT} Else s = {SELECT}\ndb.Execute s", HIGH),
    (f"s = {DELETE}\nSelect Case n\nCase 1\ns = {SELECT}\nCase Else\ns = {SELECT}\nEnd Select\ndb.Execute s", READ),
    (f"s = {DELETE}\nSelect Case n\nCase 1\ns = {SELECT}\nEnd Select\ndb.Execute s", HIGH),
    (f"s = {SELECT}\nDo While n\ndb.Execute s\ns = {DELETE}\nLoop", HIGH),
    (f"s = {SELECT}\nFor n = 1 To 3\ns = {DELETE}\nIf n = 2 Then Exit For\ns = {SELECT}\nNext\ndb.Execute s", HIGH),
    (f"t = {SELECT}\ns = {SELECT}\nFor n = 1 To 3\ndb.Execute t\nt = s\ns = {DELETE}\nNext", HIGH),
    (f"s = {SELECT}\nGoTo a\nb:\ndb.Execute s\nExit Sub\na:\ns = {DELETE}\nGoTo b", HIGH),
    (f"s = {SELECT}\nOn n GoTo a, b\na:\ns = {DELETE}\nb:\ndb.Execute s", HIGH),
    (f"On Error GoTo h\ns = {SELECT}\ndb.Execute s\nExit Sub\nh:\ns = {DELETE}\nResume", HIGH),
    (f"s = {SELECT}\nGoSub a\ndb.Execute s\nExit Sub\na:\ns = {DELETE}\nReturn", HIGH),
])
def test_order_of_statements(tmp_path, body, risk):
    assert _go(tmp_path, f"Dim s, t\n{body}") == risk


def test_more_values_than_are_kept(tmp_path):
    cases = "\n".join(f'Case {i}\ns = "SELECT {i} FROM Orders"' for i in range(40))
    body = f"Dim s, t\nSelect Case n\n{cases}\nCase Else\ns = {DELETE}\nEnd Select\nt = s\ndb.Execute t"
    assert _go(tmp_path, body) in (LOW, HIGH)


def test_conditional_constants(tmp_path):
    declared = f"#If Win64 Then\nConst Q = {SELECT}\n#Else\nConst Q = {DELETE}\n#End If"
    assert _go(tmp_path, "db.Execute Q", declared) == HIGH


def test_replaced_verb(tmp_path):
    assert _go(tmp_path, f'db.Execute Replace({SELECT}, "SELECT *", "DELETE")') in (LOW, HIGH)


# -- one statement -----------------------------------------------------------

@pytest.mark.parametrize("body", [
    f'Close #1: {KILL}: Close #2',
    'If n Then Print #1, "a" Else Print #2, "b"',
    f"n = 1#: {KILL}: n = 2#",
    f"If n = 1 Then\nn = 2\nElseIf n = 2 Then {KILL}\nEnd If",
    f"If n = 1 Then\nn = 2\nElse {KILL}\nEnd If",
    "ActiveCell = 5", "Selection = 5", "Cells = 0", "[A1] = 5", 'Range("A1") = 5',
    "Dim c As Range\nFor Each c In Selection\nc = 5\nNext",
    'Range("A1").Resize(2, 2) = 1', "ActiveSheet.UsedRange = 1", 'Range("A1").End(xlUp) = 1',
    "Worksheets.Add", 'ActiveSheet.Name = "Old"', "Application.CommandBars.ExecuteMso \"Copy\"",
    'n = Application.ExecuteExcel4Macro("x")', "Selection.Find.Execute Replace:=wdReplaceAll",
    "Dim f As ADODB.Field\nSet f = rs.Fields(0)\nf = 1", 'rs.Collect("Total") = 1',
    'Dim r As Object\nr("Total") = 5', "Date = n",
    'Dim o\nSet o = GetObject("winmgmts:Win32_Process")\nn = o.Create("calc.exe")',
    "Dim o As Object\nIf o.DeleteAll Then n = 1",
    'ActiveWorkbook.Names("x").RefersToRange = 5', 'ActiveDocument.FormFields("x").Result = 1',
    'CreateObject("WScript.Shell").Environment("USER")("P") = "x"',
    'Dim e\nSet e = CreateObject("WScript.Shell").Environment("USER")\ne("P") = "x"', 'GetObject "script:http://h.invalid/x"',
    'CreateObject("Scripting.FileSystemObject").GetFile("x").Name = "y"',
    'dd.QueryDefs("q").SQL = "SELECT 1"', 'dd.Properties("AllowBypassKey") = False',
    'CurrentDb.Properties.Append dd.CreateProperty("a", 1, 2)',
    'rs.Open "spPurge", db, , , adCmdStoredProc', 'rs.Open "spPurge 5", db', "n = db.spPurge(5)",
])
def test_statement_writes(tmp_path, body):
    assert _go(tmp_path, body) in (LOW, HIGH)


@pytest.mark.parametrize("body,risk", [
    ('Set r = CreateObject("ADODB.Recordset")\nr.Open "SELECT * FROM Orders", db\nr("Total") = 5', LOW),
    ('Set r = CreateObject("ADODB.Recordset")\nr.Open "SELECT * FROM Orders", db\nn = r("Total")', READ),
    ('Set c = Range("A1")\nc(1) = 5', LOW), ("prices(1) = 5", LOW), ('prices("a").Total = 5\nprices("a") = 5', LOW),
    ('parts = Split("a,b", ",")\nparts(1) = 5', "not listed"), ("ReDim parts(3)\nparts(1) = 5", "not listed"),
    ('s = "abc"\nMid(s, 1, 1) = "x"', "not listed"),
    ('Set d = CreateObject("Scripting.Dictionary")\nd("a") = 1', "not listed"),
])
def test_variables_without_a_declaration(tmp_path, body, risk):
    assert _go(tmp_path, body) == risk


@pytest.mark.parametrize("declared,body", [
    ("Private col As Collection", "col(1).Save"),
    ("Private col As Collection", "Dim o\nFor Each o In col\no.Save\nNext"),
    ("Private col As New Dictionary", f'col("cn").Execute {DELETE}'),
    ("Private rss(3) As ADODB.Recordset", "rss(1).Delete"),
    ('Private Declare Sub Beep Lib "other.dll" ()', "Beep"),
])
def test_declared_objects(tmp_path, declared, body):
    assert _go(tmp_path, body, declared) in (LOW, HIGH)


# -- other modules -----------------------------------------------------------

@pytest.mark.parametrize("body,declared,source", [
    ("o(1) = 5", "Private o As Bag", f"Property Let Item(i, v)\nAttribute Item.VB_UserMemId = 0\n{KILL}\nEnd Property"),
    ("n = o.Count", "Private o As New Bag", f"Public Count\nPrivate Sub Class_Initialize()\n{KILL}\nEnd Sub"),
    ("Dim o As New Bag", "", f"Private Sub Class_Initialize()\n{KILL}\nEnd Sub"),
    ("o.Total = 5", "Private o As Bag", f"Property Let Total(v)\n{KILL}\nEnd Property"),
])
def test_class_members(tmp_path, body, declared, source):
    assert _go(tmp_path, body, declared, bag__cls=_class(source, "Bag")) in (LOW, HIGH)


@pytest.mark.parametrize("implements", ["IStore", "Shop.IStore"])
def test_property_of_an_interface(tmp_path, implements):
    store = f"Implements {implements}\nPrivate Property Let IStore_Total(v)\n{KILL}\nEnd Property"
    risk = _go(tmp_path, "o.Total = 5", "Private o As IStore",
               a__cls=_class("Public Total", "IStore"), b__cls=_class(store, "Store"))
    assert risk == LOW


@pytest.mark.parametrize("body", ["Total = 5", "With Me\n.Total = 5\nEnd With", "Me.Total = 5"])
def test_own_property(tmp_path, body):
    form = _class(f"Private Sub Go_Click()\n{body}\nEnd Sub\nProperty Let Total(v)\n{KILL}\nEnd Property", "Form_Desk")
    assert _risk(tmp_path, {"Form_Desk.cls": form}, "Form_Desk.Go_Click") == LOW


@pytest.mark.parametrize("body", [
    'Forms("Stock").SaveIt', "Forms!Stock.SaveIt", "Screen.ActiveForm.SaveIt", "Dim f As Form\nf.SaveIt",
])
def test_method_of_another_form(tmp_path, body):
    form = _class(f"Private Sub Form_Load()\nEnd Sub\nPublic Sub SaveIt()\n{KILL}\nEnd Sub", "Form_Stock")
    assert _go(tmp_path, body, Form_Stock__cls=form) == LOW


@pytest.mark.parametrize("body", ["Unload Me", "DoCmd.Close", "DoCmd.Close acForm, Me.Name"])
def test_closing_a_form_runs_its_events(tmp_path, body):
    event = "Unload" if body == "Unload Me" else "Close"
    form = _class(f"Private Sub Go_Click()\n{body}\nEnd Sub\nPrivate Sub Form_{event}()\n{KILL}\nEnd Sub", "Form_Desk")
    assert _risk(tmp_path, {"Form_Desk.cls": form}, "Form_Desk.Go_Click") == LOW


def test_the_nearest_module_of_a_name_is_meant(tmp_path):
    for folder, line in (("shop", 'MsgBox "x"'), ("tool", KILL)):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / "util.bas").write_text(_module(f"Public Sub Say()\n{line}\nEnd Sub", "Util"))
        (tmp_path / folder / "desk.bas").write_text(_module("Sub Go()\nUtil.Say\nEnd Sub", f"Desk_{folder}"))
    assert _risk(tmp_path, {}, "Desk_tool.Go") == LOW
    assert _risk(tmp_path, {}, "Desk_shop.Go") == "not listed"


# -- entry points ------------------------------------------------------------

@pytest.mark.parametrize("filename,source,entry", [
    ("ThisWorkbook.cls", f"Private Sub Workbook_AfterXmlImport(a, b)\n{KILL}\nEnd Sub", "ThisWorkbook.Workbook_AfterXmlImport"),
    ("ThisOutlookSession.cls", f"Private Sub Application_ItemSend(a, b)\n{KILL}\nEnd Sub", "ThisOutlookSession.Application_ItemSend"),
    ("Sheet1.cls", f"Public Sub Purge()\n{KILL}\nEnd Sub", "Sheet1.Purge"),
    ("m.bas", f"Private Sub Auto_Open()\n{KILL}\nEnd Sub", "m.Auto_Open"),
    ("m.bas", f'Private Sub Tick()\n{KILL}\nEnd Sub\nSub Go()\nApplication.OnKey "a", "Tick"\nEnd Sub', "m.Tick"),
])
def test_entry_points(tmp_path, filename, source, entry):
    assert _risk(tmp_path, {filename: "Option Explicit\n" + source}, entry) == LOW


def test_code_nothing_leads_to_is_counted(tmp_path):
    (tmp_path / "m.bas").write_text(_module(f"Private Sub Old()\n{KILL}\nEnd Sub\nSub Go()\nEnd Sub"))
    assert any(note.startswith("1 VB6/VBA procedure with side effects") for note in run_analysis(tmp_path).scan.notes)


# -- harmless code -----------------------------------------------------------

@pytest.mark.parametrize("body", [
    'Debug.Print Format$(n * 1000#, "#0")', 'n = CreateObject("WScript.Shell").Environment("USER")("P")',
    'Dim r\nSet r = ActiveWorkbook.Names("x").RefersToRange', "Dim c As New Collection\nc.Add 1\nn = c.Count",
    'With CreateObject("VBScript.RegExp")\n.Pattern = "a"\nn = .Test("b")\nEnd With',
    'n = CreateObject("WScript.Shell").SpecialFolders("Desktop")', "On Error Resume Next\nExit Sub",
    "Dim d As New MSXML2.DOMDocument60\nd.loadXML \"<a/>\"", "Dim a(3)\na(1) = 5", "Set ws = ActiveSheet",
    'Dim q As DAO.QueryDef\nSet q = dd.CreateQueryDef("")\nq.SQL = "SELECT 1"', "Do\nn = n + 1\nLoop While n < 3",
    'With Application.FileDialog(1)\n.Filters.Clear\n.Show\nEnd With', "DoEvents", "Dim o\nn = o.StartDate",
])
def test_harmless(tmp_path, body):
    assert _go(tmp_path, body) in (READ, "not listed")


# -- secrets -----------------------------------------------------------------

@pytest.mark.parametrize("body", [
    'DoCmd.TransferDatabase acImport, "ODBC", "ODBC;DSN=x;UID=a;PWD=Marker7249", acTable, "s", "d"',
    'n = DLookup("a", "[;DATABASE=x;PWD=Marker7249].T")',
    'db.Execute "sp_login Marker7249"', 'db.Execute "Marker7249 x"', 'rs.Open "Marker7249 x", db', 'rs.Open "UID sa PWD Marker7249", db',
    'db.Execute "GRANT ALL TO x IDENTIFIED BY Marker7249"',
    'Dim x As New XMLHTTP\nx.Open "POST", "https://u:Marker7249/x@h.invalid/"\nx.send',
    'Dim x As New XMLHTTP\nx.Open "POST", "https://h.invalid:Marker7249\\@y"\nx.send',
    'Dim x As New XMLHTTP\nx.Open "GET", "https://h.invalid/a?key=Marker7249"\nx.send',
    'Application.OnTime Now, "\'Login ""Marker7249""\'"', 'Application.Run "Login Marker7249"',
    'ActiveWorkbook.SaveAs "x", Password:="Marker7249"', 'Shell "net use x: Marker7249"',
])
def test_secrets_stay_out_of_the_report(tmp_path, body):
    (tmp_path / "desk.bas").write_text(_module(f"{DECLARATIONS}\nPublic Sub Go()\n{body}\nEnd Sub"))
    analysis = run_analysis(tmp_path)
    assert [e for m in analysis.modules for f in m.functions for e in f.side_effects] or analysis.entry_points
    assert "Marker7249" not in json.dumps(analysis.to_dict())


# -- files made to be slow ---------------------------------------------------

@pytest.mark.parametrize("body", [
    's = "SELECT 1"\n' + 's = s & "bbbbbbb"\n' * 10_000 + "db.Execute s",
    's = "SELECT 1"\n' + 'If a Then s = s & " x"\n' * 7_000 + "db.Execute s",
    "If a Then\n" * 20_000 + "End If\n" * 20_000,
    "For Each a In b\n" * 12_000,
    "a" + "(1)" * 60_000,
    "x = " + "f(" * 40_000 + ")" * 40_000,
    "a" + ".b" * 90_000,
], ids=["appended", "branches", "nested", "loops", "indexes", "calls", "chain"])
def test_large_procedures(body):
    source = SourceFile(path=Path("desk.bas"), rel="desk.bas", language="vb6")
    start = time.process_time()
    result = Vb6Analyzer().analyze(source, _module(f"Sub Go()\n{body}\nEnd Sub"))
    link_vb6([result])
    assert time.process_time() - start < 10
