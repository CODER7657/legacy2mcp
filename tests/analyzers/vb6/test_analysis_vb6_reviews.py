"""Cases from independent reviews: a write that looked read-only, code that runs unseen, false alarms.

Each case is one small procedure, run through the whole analysis.
"""

from __future__ import annotations

import json
import random
import time

import pytest

from legacy2mcp.analysis.analyzers.vb6.analyzer import Vb6Analyzer, link_vb6
from legacy2mcp.analysis.analyzers.vb6.body import sql_text
from legacy2mcp.analysis.pipeline import run_analysis
from legacy2mcp.analysis.walk import SourceFile

SELECT, DELETE = '"SELECT * FROM Orders"', '"DELETE FROM Orders"'
KILL = 'Kill "x"'
HARMLESS = {"read_only", "not listed"}
DECLARATIONS = """Private db As ADODB.Connection
Private rs As ADODB.Recordset
Private dd As DAO.Database
Private cmd As ADODB.Command
"""


def _module(body, name="Desk"):
    return f'Attribute VB_Name = "{name}"\n{body}\n'


def _class(body, name):
    return "VERSION 1.0 CLASS\nBEGIN\n  MultiUse = -1\nEND\n" + _module(body, name)


def _form(body, name, kind="VB.Form"):
    return f"VERSION 5.00\nBegin {kind} {name}\nEnd\n" + _module(body, name)


def _analyze(tmp_path, body, declared="", helpers="", params="", **files):
    text = f"{declared}\n{DECLARATIONS}\nPublic Sub Go({params})\n{body}\nEnd Sub\n{helpers}"
    (tmp_path / "desk.bas").write_text(_module(text), encoding="utf-8")
    for name, source in files.items():
        (tmp_path / name.replace("__", ".")).write_text(source, encoding="utf-8")
    return run_analysis(tmp_path)


def _risk(analysis, entry="Desk.Go"):
    return next((f.risk for f in analysis.flows if f.entry_name == entry), "not listed")


def _effects(analysis):
    return [e for m in analysis.modules for f in m.functions for e in f.side_effects]


# -- conditional compilation, elements, aliases ------------------------------

@pytest.mark.parametrize("body", [
    f"#If Prod Then\ns = {DELETE}\n#Else\ns = {SELECT}\n#End If\ndb.Execute s",
    f"s = {SELECT}\n#If A Then\ns = {SELECT}\n#ElseIf B Then\ns = {DELETE}\n#End If\ndb.Execute s",
    # an `If` that begins in each branch and ends after them
    f"s = {DELETE}\n#If A Then\nIf x Then\n#Else\nIf y Then\n#End If\ns = {SELECT}\nEnd If\ndb.Execute s",
    f"s = {SELECT}\nDo\n#If A Then\ns = {DELETE}\n#End If\nLoop Until x\ndb.Execute s",
])
def test_conditional_compilation(tmp_path, body):
    assert _risk(_analyze(tmp_path, body)) == "high_risk"


@pytest.mark.parametrize("body", [
    f"Dim a(1) As String\na(0) = {DELETE}\na(1) = {SELECT}\ndb.Execute a(0)",
    f'Dim d As New Dictionary\nd("x") = {DELETE}\nd("y") = {SELECT}\ndb.Execute d("x")',
    f'Dim d As New Dictionary\nd.Add "x", {DELETE}\nd("y") = {SELECT}\ndb.Execute d("x")',
    f"Dim c(2) As ADODB.Command\nc(0).CommandText = {DELETE}\nc(1).CommandText = {SELECT}\nc(0).Execute",
    f"Dim c(2) As ADODB.Command\nc(1).CommandText = {DELETE}\nWith c(2)\n.CommandText = {SELECT}\nEnd With\nc(1).Execute",
])
def test_one_element_does_not_replace_another(tmp_path, body):
    assert _risk(_analyze(tmp_path, body)) not in HARMLESS


@pytest.mark.parametrize("body,helpers", [
    (f"Dim c As ADODB.Command\ncmd.CommandText = {SELECT}\nSet c = cmd\nc.CommandText = {DELETE}\ncmd.Execute", ""),
    (f"Dim c As ADODB.Command\nSet c = cmd\nSet e = c\ncmd.CommandText = {SELECT}\ne.CommandText = {DELETE}\ncmd.Execute", ""),
    (f"Set c = cmd\ncmd.CommandText = {SELECT}\nFill c\ncmd.Execute", f"Sub Fill(x)\nx.CommandText = {DELETE}\nEnd Sub"),
    # another object under the same name: nothing of the first one holds for it
    (f'Dim q As DAO.QueryDef\nSet q = dd.CreateQueryDef("", {SELECT})\nSet q = dd.QueryDefs("PurgeAll")\nq.Execute', ""),
    ('Dim r As New ADODB.Recordset\nr.Fields.Append "a", 3\nr.Open\nSet r = Load1()\nr.Delete',
     'Function Load1() As ADODB.Recordset\nDim q As New ADODB.Recordset\nq.Open "Orders", db\nSet Load1 = q\nEnd Function'),
])
def test_two_names_for_one_object(tmp_path, body, helpers):
    assert _risk(_analyze(tmp_path, body, helpers=helpers)) not in HARMLESS


def test_more_names_for_one_object_than_are_followed(tmp_path):
    chain = "\n".join(f"Set c{i + 1} = c{i}" for i in range(100))
    body = f"Set c0 = cmd\n{chain}\nc0.CommandText = {SELECT}\nc100.CommandText = {DELETE}\ncmd.CommandText = {SELECT}\nc0.Execute"
    assert _risk(_analyze(tmp_path, body)) not in HARMLESS


# -- names in other modules ---------------------------------------------------

@pytest.mark.parametrize("body", [
    f"Other.q = {SELECT}\nq = {DELETE}\ndb.Execute Other.q",
    f"q = {SELECT}\nOther.q = {DELETE}\ndb.Execute q",
    f"Other.q = {SELECT}\nOther.Change\ndb.Execute Other.q",
    f"q = {SELECT}\nPass\ndb.Execute q",
])
def test_a_public_variable_with_and_without_its_module(tmp_path, body):
    helpers = f"Sub Pass()\nFill q\nEnd Sub\nSub Fill(x)\nx = {DELETE}\nEnd Sub"
    other = _module(f"Public q As String\nPublic Sub Change()\nq = {DELETE}\nEnd Sub", "Other")
    assert _risk(_analyze(tmp_path, body, helpers=helpers, other__bas=other)) not in HARMLESS


def test_a_local_name_is_not_the_public_one(tmp_path):
    body = f"Dim q\nDesk.q = {DELETE}\nq = {SELECT}\ndb.Execute Desk.q"
    assert _risk(_analyze(tmp_path, body, declared="Public q As String")) == "high_risk"


# -- long loops, jumps --------------------------------------------------------

def test_a_loop_that_passes_a_text_along(tmp_path):
    names = [f"v{i}" for i in range(12)]
    moves = "\n".join(f"{a} = {b}" for a, b in zip(names, names[1:]))
    body = f"{names[0]} = {SELECT}\n{names[-1]} = {DELETE}\nDo\ndb.Execute {names[0]}\n{moves}\nLoop"
    assert _risk(_analyze(tmp_path, body)) not in HARMLESS


def test_a_jump_back(tmp_path):
    body = f"s = {SELECT}\nt = {SELECT}\nagain:\ndb.Execute s\ns = t\nt = {DELETE}\nIf n < 3 Then GoTo again"
    assert _risk(_analyze(tmp_path, body)) not in HARMLESS


# -- SQL text -----------------------------------------------------------------

@pytest.mark.parametrize("body,declared", [
    ('db.Execute "SELECT *" & vbCrLf & "INTO T2 FROM T1"', ""),
    ('db.Execute "SELECT *" & Chr(13) & "INTO T2 FROM T1"', ""),
    ('db.Execute "SELECT *" & NL & "INTO T2 FROM T1"', "Const NL = vbCrLf"),
    ('db.Execute "SELECT *" & NL & "INTO T2 FROM T1"', 'Const NL = " " & vbCrLf & " "'),
    ('db.Execute "SELECT 1" & vbCrLf & "UPDATE T SET a = 1"', ""),
    ('db.Execute Replace("SELECT 1; DExLETE FROM T", "X", "", 1, -1, vbTextCompare)', ""),
    ('db.Execute Replace("SELECT DELETE FROM T", "z", "", 8)', ""),
    ('db.Execute Replace("%v FROM Orders", "%v", act)', ""),
    ('db.Execute Replace("SELECT * FROM Orders", "SELECT *", act)', ""),
    (f'q.sql = {SELECT}\nMid(q.sql, 1, 8) = "DELETE  "\ndb.Execute q.sql', "Private Type TQ\nsql As String\nEnd Type\nPrivate q As TQ"),
])
def test_text_that_hides_a_write(tmp_path, body, declared):
    assert _risk(_analyze(tmp_path, body, declared=declared)) not in HARMLESS


def test_line_break_keeps_the_verb(tmp_path):
    assert _risk(_analyze(tmp_path, 'db.Execute "DELETE" & vbCrLf & "FROM T1"')) == "high_risk"


def test_a_function_of_the_project_named_like_a_built_in(tmp_path):
    helpers = f"Function Trim(s)\nTrim = {DELETE}\nEnd Function"
    assert _risk(_analyze(tmp_path, f"db.Execute Trim({SELECT})", helpers=helpers)) not in HARMLESS


@pytest.mark.parametrize("body", [
    'db.Execute "SELECT *" & vbCrLf & "FROM T1" & vbNewLine & "WHERE a = 1"',
    's = "SELECT * FROM T WHERE id = @id"\ns = Replace(s, "@ID", n, , , vbTextCompare)\ndb.Execute s',
    'db.Execute "SELECT * FROM T WHERE a = \'x\nDELETE FROM T\'"'.replace("\n", '" & vbCrLf & "'),
    'Set r = db.Execute("TRANSFORM Sum(v) SELECT k FROM T GROUP BY k PIVOT p")',
    f"#If A Then\ns = {SELECT}\n#Else\ns = {SELECT}\n#End If\ndb.Execute s",
])
def test_text_that_only_reads(tmp_path, body):
    assert _risk(_analyze(tmp_path, body)) in HARMLESS


# -- writes -------------------------------------------------------------------

@pytest.mark.parametrize("body", [
    "Sheet1.[A1] = 5",
    "Dim w As Worksheet\nSet w = ActiveSheet\nw.[A1] = 5",
    "With ActiveSheet\n.[A1] = 5\nEnd With",
    'Dim r As Object\nSet r = Range("A1")\nr = 5',
    'Dim f As Object\nrs.Open "T", db\nSet f = rs.Fields(0)\nf = 5',
    "Cell = 5", "Cell() = 5",
    "ActiveCell.Next = 5",
    'ActiveDocument.Content = "x"',
    'Range("A1:B9").AdvancedFilter Action:=xlFilterCopy, CopyToRange:=Range("D1")',
    'Range("A1").Comment.Text "new"',
    'Range("A1:B2").Merge',
    "ActiveDocument.Revisions(1).Accept",
    "ActiveDocument.Undo",
    "ActiveWorkbook.Close SaveChanges:=ok",
    'Application.Dialogs(5).Show "x"',
    'VBE.ActiveVBProject.VBComponents.Remove VBE.ActiveVBProject.VBComponents("x")',
    'Print#1, "x"',
    'Log "x"',
    'dd.TableDefs("T").Name = "U"',
    'dd.TableDefs("T").Fields("a").DefaultValue = "b"',
    'App.LogEvent "x"',
    'Dim f As New Scripting.FileSystemObject\nSet t = f.OpenTextFile("a", 1, True)',
    'Dim f As New Scripting.FileSystemObject\nSet t = f.OpenTextFile("a", Create:=True)',
    'Application.Run "Other.xlsm!Foo"',
    "Sheets(1).Move Sheets(3)",
    "Sheets(1).Copy After:=Sheets(3)",
    'Dim a As Object, b As Object\nSet a = Form.RecordsetClone\nSet b = a.Fields("x").Value\nIf Not b.EOF Then b.Delete',
    'Dim o As Outlook.Folder\no.Folders.Add "x"',
    'Dim r As New ADODB.Recordset\nr.Open "[dbo].[Purge] 5", db, 0, 1, adCmdStoredProc',
])
def test_writes(tmp_path, body):
    helpers = 'Function Cell() As Range\nSet Cell = Range("A1")\nEnd Function'
    assert _risk(_analyze(tmp_path, body, helpers=helpers)) not in HARMLESS


def test_objects_created_late(tmp_path):
    body = f'Dim c As Object\nSet c = CreateObject("ADODB.Connection")\nc.Execute {DELETE}'
    assert _risk(_analyze(tmp_path, body)) == "high_risk"


@pytest.mark.parametrize("body", [
    'Dim d As Object\nSet d = CreateObject("Scripting.Dictionary")\nd("a") = 1\nIf d.Exists("a") Then d.Remove "a"',
    'Dim r As Object\nSet r = CreateObject("VBScript.RegExp")\nr.Pattern = "a"\nIf r.Test(x) Then Beep',
    'Dim r\nSet r = Range("A1")\nr = 5',  # a Variant takes the new value itself
    'Range("A1:B9").AdvancedFilter xlFilterInPlace',
    "ActiveWorkbook.Close False",
    "Selection.Move wdWord, 1",
    "Selection.Move Unit:=wdWord, Count:=1",
    "ActiveWorkbook.Close",
    "DoCmd.LockNavigationPane True",
    'Dim f As New Scripting.FileSystemObject\nSet t = f.OpenTextFile("a", 1, False)',
])
def test_harmless(tmp_path, body):
    assert _risk(_analyze(tmp_path, body)) in HARMLESS


# -- code that runs without being called by name ------------------------------

@pytest.mark.parametrize("body,declared,files", [
    ('Tracker.Note "x"', "", {
        "m__bas": _module("Public Tracker As New Audit", "M"),
        "audit__cls": _class(f"Private Sub Class_Initialize()\n{KILL}\nEnd Sub\nPublic Sub Note(s)\nEnd Sub", "Audit")}),
    ('frmX.Caption = "a"', "", {"frmX__frm": _form(f"Private Sub Form_Load()\n{KILL}\nEnd Sub", "frmX")}),
    ("MsgBox c", "Private c As Count", {"count__cls": _class(
        f"Public Property Get Value()\nAttribute Value.VB_UserMemId = 0\n{KILL}\nEnd Property", "Count")}),
    ("For Each v In (Wipe())\nNext", "", {"m__bas": _module(f"Public Function Wipe()\n{KILL}\nEnd Function", "M")}),
    ("With (Wipe())\nEnd With", "", {"m__bas": _module(f"Public Function Wipe()\n{KILL}\nEnd Function", "M")}),
    ('Dim o As Object\nSet o = Pick()\no.Path = "x"', "", {
        "s__cls": _class(f"Public Property Let Path(v)\n{KILL}\nEnd Property", "S")}),
])
def test_code_that_runs(tmp_path, body, declared, files):
    analysis = _analyze(tmp_path, body, declared=declared, **files)
    assert _risk(analysis) not in HARMLESS
    assert any(e.call == "Kill" for e in _effects(analysis))


def test_a_dialog_can_change_public_variables(tmp_path):
    form = _form(f"Private Sub Ok_Click()\ngSql = {DELETE}\nUnload Me\nEnd Sub", "frmX")
    body = f"gSql = {SELECT}\nfrmX.Show vbModal\ndb.Execute gSql"
    analysis = _analyze(tmp_path, body, declared="Public gSql As String", frmX__frm=form)
    assert _risk(analysis) not in HARMLESS


def test_a_scheduled_procedure_in_two_modules(tmp_path):
    job = f"Public Sub Nightly()\n{KILL}\nEnd Sub"
    quiet = "Public Sub Nightly()\nEnd Sub"
    body = 'Application.OnTime Now, "Nightly"'
    analysis = _analyze(tmp_path, body, a__bas=_module(quiet, "A"), z__bas=_module(job, "Z"))
    assert [f.entry_name for f in analysis.flows if f.entry_kind == "scheduled_job"] == ["Z.Nightly"]


@pytest.mark.parametrize("statement", ["Store.Remove 5", 'Queue.Add "x"', "Session.Reset", 'UserForms.Add("frmQ").Show'])
def test_unknown_objects_in_a_user_form(tmp_path, statement):
    form = _form(f"Private Sub UserForm_Initialize()\n{statement}\nEnd Sub", "frmX", "{C62A69F0-16DC-11CE-9E98-00AA00574A4F}")
    assert _risk(_analyze(tmp_path, "", frmX__frm=form), "frmX.UserForm_Initialize") == "low_risk_write"


@pytest.mark.parametrize("statement", ["Store.Clear", "Repo.Refresh", "Orders.Move 5"])
def test_unknown_objects_in_a_vb6_form(tmp_path, statement):
    form = _form(f"Private Sub Form_Load()\n{statement}\nEnd Sub", "frmX")
    assert _risk(_analyze(tmp_path, "", frmX__frm=form), "frmX.Form_Load") == "low_risk_write"


# -- what the report shows, broken code ---------------------------------------

@pytest.mark.parametrize("body", [
    "Dim r As New ADODB.Recordset\nr.Open \"[Login] 'hunter2secret'\", db, 0, 1, adCmdStoredProc",
    'db.Execute "[sp_login] hunter2secret"',
    'DoCmd.OpenQuery "https://x/hunter2secret"',
    'dd.CreateQueryDef "https://x/hunter2secret", "SELECT 1"',
    'Dim h As New MSXML2.XMLHTTP\nh.Open "POST", "https://api.example/v1/hunter2secret"\nh.Send',
    'Dim h As New MSXML2.XMLHTTP\nh.Open "POST", "https://api.example?key=hunter2secret"\nh.Send',
])
def test_secrets(tmp_path, body):
    assert "hunter2secret" not in json.dumps(_analyze(tmp_path, body).to_dict(), default=str)


@pytest.mark.parametrize("body", ["Set", "Set x", "Set x =", "With", "For Each", "Let", "Call", "RaiseEvent", "#If", "#Else", "#End If",
                                  "db.Execute", "x(", ")", ".", "!", "New", "Open", "Print #", "ReDim", "Mid(", "On Error", "If Then"])
def test_unfinished_statements(tmp_path, body):
    assert _risk(_analyze(tmp_path, f"{body}\n{KILL}")) not in HARMLESS


def test_damaged_code_never_raises():
    source = _module(DECLARATIONS + f"""Private WithEvents app As Application
Public Sub Go(ByRef a, Optional b = 1)
#If VBA7 Then
s = {SELECT}
#Else
s = Replace({DELETE}, "D", "d", , , vbTextCompare)
#End If
With db.Execute(s & vbCrLf & Chr(13))
.Fields("a") = 1: !b = [A1]
End With
For Each v In dd.TableDefs: Set r = v.OpenRecordset: r.AddNew: r("x") = v.Name: r.Update: Next v
On Error GoTo fail
Select Case a: Case 1 To 5, Is > 7: Go a, b:=2: Case Else: Mid(s, 1) = "x": End Select
Open "f" For Output As #1: Print #1, s;: Close #1
Set q = CreateObject("ADODB.Command"): q.CommandText = s: q.Execute
Application.OnTime Now, "Go"
fail: If Err Then Resume Next Else GoTo fail
End Sub""")
    words = source.split(" ")
    rng = random.Random(7)
    analyzer = Vb6Analyzer()
    for _ in range(400):
        damaged = list(words)
        for _ in range(rng.randint(1, 8)):
            at = rng.randrange(len(damaged))
            action = rng.randrange(3)
            if action == 0:
                del damaged[at]
            elif action == 1:
                damaged[at] = damaged[at][:rng.randrange(len(damaged[at]) + 1)]
            else:
                damaged.insert(at, rng.choice(words + list('().,!:="&#[]')))
        text = " ".join(damaged)
        link_vb6([analyzer.analyze(SourceFile(path=None, rel="desk.bas", language="vb6"), text)])


def test_an_object_from_a_reported_call_is_still_followed(tmp_path):
    analysis = _analyze(tmp_path, "Set store = Missing.Pick()", declared="Private store As Object", helpers="Public Sub Later()\nstore.Remove 5\nEnd Sub")
    assert _risk(analysis, "Desk.Later") == "low_risk_write"


def test_a_property_of_some_class_does_not_hide_a_write(tmp_path):
    other = _class("Public Property Let Value(v)\nEnd Property", "Other")
    body = 'Dim p As Object\nSet p = Pick()\np.Value = 5'
    calls = [e.call for e in _effects(_analyze(tmp_path, body, other__cls=other))]
    assert "p.Value" in calls


def test_the_table_is_shown_only_if_it_is_certain(tmp_path):
    body = 'If a Then s = "Orders" Else s = "Invoices"\nSet rs = dd.OpenRecordset(s)\nrs.AddNew'
    assert {e.detail for e in _effects(_analyze(tmp_path, body)) if e.call == "rs.AddNew"} == {""}


# -- a third review: what reaches the caller ----------------------------------

FILL = f"Sub Fill(x As String)\nx = {DELETE}\nEnd Sub"


@pytest.mark.parametrize("body,declared,helpers", [
    (f"Dim q As TQ\nq.sql = {SELECT}\nFill q.sql\ndb.Execute q.sql", "Private Type TQ\nsql As String\nEnd Type", FILL),
    (f"With q\n.sql = {SELECT}\nFill .sql\ndb.Execute .sql\nEnd With", "Private Type TQ\nsql As String\nEnd Type\nPrivate q As TQ", FILL),
    (f"Dim a(1) As String\na(0) = {SELECT}\nFill a(0)\ndb.Execute a(0)", "", FILL),
    (f"Other.gSql = {SELECT}\nFill Other.gSql\ndb.Execute Other.gSql", "", FILL),
    (f"mSql = {SELECT}\nPurge\ndb.Execute mSql", "Private mSql As String", f"Sub Purge()\nFill x:=mSql\nEnd Sub\n{FILL}"),
    (f"q.sql = {SELECT}\nPurge\ndb.Execute q.sql", "Private Type TQ\nsql As String\nEnd Type\nPrivate q As TQ",
     f"Sub Purge()\nFill q.sql\nEnd Sub\n{FILL}"),
    (f"mSql = {SELECT}\nPurge\ndb.Execute mSql", "Private mSql As String",
     "Sub Purge()\nDim b As New Builder\nb.Build target:=mSql\nEnd Sub"),
    (f"cmd.CommandText = {SELECT}\nPrep cmd\ncmd.Execute", "",
     f"Sub Prep(c As ADODB.Command)\nDim d As ADODB.Command\nSet d = c\nd.CommandText = {DELETE}\nEnd Sub"),
    (f"Dim c As New Collection\ncmd.CommandText = {SELECT}\nc.Add cmd\nc(1).CommandText = {DELETE}\ncmd.Execute", "", ""),
])
def test_changed_through_an_argument(tmp_path, body, declared, helpers):
    files = {
        "other__bas": _module("Public gSql As String", "Other"),
        "builder__cls": _class(f"Public Sub Build(other As String, target As String)\ntarget = {DELETE}\nEnd Sub", "Builder"),
    }
    assert _risk(_analyze(tmp_path, body, declared=declared, helpers=helpers, **files)) not in HARMLESS


@pytest.mark.parametrize("body,helpers", [
    ("Ask", "Sub Ask()\nfrmX.Show vbModal\nEnd Sub"),
    ("If Ask() Then Beep", "Function Ask()\nfrmX.Show vbModal\nEnd Function"),
    ("Pause", "Sub Pause()\nWait1\nEnd Sub\nSub Wait1()\nDoEvents\nEnd Sub"),
    ("Dim f As Form\nSet f = New frmX\nf.Show 1", ""),
    ("DoEvents", ""),
])
def test_an_event_can_change_public_variables(tmp_path, body, helpers):
    form = _form(f"Private Sub Ok_Click()\ngSql = {DELETE}\nEnd Sub", "frmX")
    body = f"gSql = {SELECT}\n{body}\ndb.Execute gSql"
    assert _risk(_analyze(tmp_path, body, declared="Public gSql As String", helpers=helpers, frmX__frm=form)) not in HARMLESS


@pytest.mark.parametrize("sql", [
    "SELECT 1\nDELETE Orders WHERE id = 1", "SELECT 1\nINSERT Orders VALUES (1)", "SELECT 1\nEXEC sp_PurgeAll",
    "SELECT 1\nMERGE INTO t USING s ON 1 = 1 WHEN MATCHED THEN DELETE", "SELECT 1\nDROP VIEW v",
    "SELECT 1\nALTER TABLE t ADD c int", "SELECT 1\nCREATE INDEX i ON t(a)",
    "SELECT 1 SET NOCOUNT ON DELETE FROM a", "SELECT 1 SET IDENTITY_INSERT dbo.a ON INSERT INTO a VALUES (1)",
    "SELECT 1 SET XACT_ABORT ON EXEC dbo.Purge", "SELECT 1 SET ANSI_NULLS, QUOTED_IDENTIFIER ON UPDATE a SET q = 1",
    "SELECT 1 IF @a = 1 SELECT 2 ELSE DELETE FROM a", "SELECT 1 IF @a = 1 SELECT 2 ELSE EXEC p", "SELECT 1 DBCC FREEPROCCACHE",
    "SELECT * FROM a WHERE x = @set DELETE FROM b", "SELECT * FROM a WHERE x = @in UPDATE b SET q = 1",
    "SELECT * FROM [a]DELETE FROM b", "SELECT 1 EXEC[dbo].[Purge]", "SELECT 1 BACKUP DATABASE d TO DISK = 'x'",
    "SELECT 1 DBCC SHRINKDATABASE (d)", "SELECT 1 SHUTDOWN", "SELECT * FROM a WHERE x = '1' DELETE FROM a", "SELECT 'ok' DELETE FROM a", "SELECT * FROM a WHERE x LIKE 'a%' DELETE FROM a",
    "SELECT * FROM a WHERE x = '1' EXEC sp_clean", "SELECT 1 EXEC(@s)", "SELECT 1 EXEC ('DELETE FROM a')",
    "SELECT 1 UPDATE TOP (10) t SET q = 0", "SELECT (1) DELETE TOP (10) FROM t",
])
def test_two_statements_without_a_semicolon(tmp_path, sql):
    text = sql.replace("\n", '" & vbCrLf & "')
    assert _risk(_analyze(tmp_path, f'db.Execute "{text}"')) not in HARMLESS


def test_a_character_that_is_not_known(tmp_path):
    assert _risk(_analyze(tmp_path, 'db.Execute "SELECT *" & Chr(vbKeyReturn) & "INTO t2 FROM t"')) not in HARMLESS


@pytest.mark.parametrize("sql", [
    "SELECT Read, Update, Delete FROM Rights", "SELECT a AS create FROM t", "SELECT * FROM t ORDER BY update desc",
    "SELECT * FROM t WHERE a = 'x' AND note = 'please DELETE this'", "SELECT * FROM [Delete Queue]",
    "SELECT * FROM t WHERE d = '1' AND Delete = 1", "SELECT 'please delete from list' FROM t",
    "SELECT CASE WHEN x = 1 THEN Update ELSE Delete END FROM t", "SELECT CASE x WHEN 1 THEN 0 ELSE Create END AS Backup FROM t",
    "SELECT CASE WHEN x = 1 THEN y ELSE Dbcc END FROM t",
    "SELECT * FROM a JOIN b ON Update = 1", "SELECT Backup, Shutdown FROM t", "SELECT a.x FROM a INNER JOIN b ON Delete = a.y",
    "SELECT * FROM t WHERE Backup = 1", "SELECT [Create Date], Create FROM t",
    "SELECT t.Update FROM t", "SELECT last_update FROM t", "SELECT * FROM t FOR UPDATE",
])
def test_columns_named_like_a_statement(tmp_path, sql):
    assert _risk(_analyze(tmp_path, f'db.Execute "{sql}"')) in HARMLESS


@pytest.mark.parametrize("body,helpers", [
    ("Cell(1, 2) = 5", "Function Cell(r, c)\nSet Cell = Sheets(1).Cells(r, c)\nEnd Function"),
    ("Cell = 5", 'Function Cell() As Object\nSet Cell = Range("A1")\nEnd Function'),
    ("Cell() = 5", 'Function Cell() As Variant\nSet Cell = Range("A1")\nEnd Function'),
    ('Fill Range("A1")', "Sub Fill(o As Object)\no = 5\nEnd Sub"),
])
def test_default_member_of_an_object_without_a_type(tmp_path, body, helpers):
    assert _risk(_analyze(tmp_path, body, helpers=helpers)) not in HARMLESS


def test_own_property_with_an_argument(tmp_path):
    helpers = "Property Get Attr(n)\nAttr = 1\nEnd Property\nProperty Let Attr(n, v)\nBeep\nEnd Property"
    assert _risk(_analyze(tmp_path, 'Attr("title") = 5', helpers=helpers)) in HARMLESS


def test_a_scheduled_name_in_quotes(tmp_path):
    analysis = _analyze(tmp_path, """Application.OnTime Now, "'Desk.Nightly'\"""", helpers=f"Sub Nightly()\n{KILL}\nEnd Sub")
    assert ("Desk.Nightly", "scheduled_job") in {(f.entry_name, f.entry_kind) for f in analysis.flows}


@pytest.mark.parametrize("body", [
    'dd.OpenRecordset "sp_login hunter2secret"', 'rs.Open "sp_login hunter2secret", db', 'Application.OnTime Now, "hunter2secret is it"',
])
def test_words_that_can_be_a_secret(tmp_path, body):
    assert "hunter2secret" not in json.dumps(_analyze(tmp_path, body).to_dict(), default=str)


@pytest.mark.parametrize("source", [
    "Sub Go()\n" + "".join(f"v{i} = 1\n" for i in range(12000)) + "GoSub a\n" * 12000 + "a:\nReturn\nEnd Sub",
    "Sub Go()\nOn Error GoTo a\n" + "".join(f"v{i} = 1\n" for i in range(12000)) + "a:\n" * 12000 + "End Sub",
    "Sub Go()\n" + "".join(f'r.a{i} = "x"\n' for i in range(10000)) + "Set r = x\n" * 10000 + "End Sub",
    "Sub Go()\n" + "".join(f'g{i} = "x"\n' for i in range(199)) + "".join(f'v{i} = "1"\nP\n' for i in range(20000)) + "End Sub\nSub P()\ng1 = 1\nEnd Sub",
    'Public gS As String\nSub Go()\ngS = "x"\nP0\nEnd Sub\n' + "".join(f'Sub P{i}()\ngS = "y"\nP{i + 1}\nEnd Sub\n' for i in range(12000)),
], ids=["gosub", "label", "set", "shared", "chain"])
def test_time_does_not_grow_with_the_square_of_the_size(source):
    started = time.process_time()
    result = Vb6Analyzer().analyze(SourceFile(path=None, rel="desk.bas", language="vb6"), _module(source))
    link_vb6([result])
    assert time.process_time() - started < 20  # a few seconds; minutes before


def test_a_write_after_the_limit_is_still_seen(tmp_path):
    filler = "".join(f'r.a{i} = "x"\n' for i in range(3000)) + "Set r = x\n" * 200
    body = f"{filler}s = {SELECT}\nFill s\ndb.Execute s\n{KILL}"
    assert _risk(_analyze(tmp_path, body, helpers=FILL)) not in HARMLESS


@pytest.mark.parametrize("change", [
    f"For Each x In c\nx.CommandText = {DELETE}\nNext",
    f"c.Item(1).CommandText = {DELETE}",
    f"With c.Item(1)\n.CommandText = {DELETE}\nEnd With",
    f"With c(1)\n.CommandText = {DELETE}\nEnd With",
    f"Set x = c.Item(1)\nx.CommandText = {DELETE}",
])
def test_an_object_changed_through_its_collection(tmp_path, change):
    body = f"Dim c As New Collection, x\ncmd.CommandText = {SELECT}\nc.Add cmd\n{change}\ncmd.Execute"
    assert _risk(_analyze(tmp_path, body)) not in HARMLESS


def test_an_object_changed_through_an_array(tmp_path):
    body = f"Dim a(1), x\ncmd.CommandText = {SELECT}\nSet a(0) = cmd\nFor Each x In a\nx.CommandText = {DELETE}\nNext\ncmd.Execute"
    assert _risk(_analyze(tmp_path, body)) not in HARMLESS


def test_a_statement_added_after_a_quoted_value(tmp_path):
    body = 's = "SELECT * FROM a WHERE x = \'" & n & "\' "\ns = s & "DELETE FROM b"\ndb.Execute s'
    assert _risk(_analyze(tmp_path, body)) not in HARMLESS


@pytest.mark.parametrize("text", [
    "SELECT 1 set " + ("a" + " " * 24) * 6 + "b , delete x",
    "SELECT 1 set " + ("a ," + " " * 24) * 6 + "b , delete x",
    "SELECT 1 " + "set a on update x " * 11_000,
    "SELECT 1 " + "update x " * 22_000,
    "SELECT 1 " + "exec(" * 40_000,
    "SELECT 1 " + "exec p " * 28_000,
    "SELECT 1 " + "x ELSE exec [" * 15_000,
    "SELECT 1 update" + " " * 200_000,
])
def test_a_long_sql_text_is_read_quickly(text):
    start = time.process_time()
    sql_text(text, True)
    assert time.process_time() - start < 5


def test_the_worst_statement_counts_after_many_others():
    assert sql_text("SELECT 1 " + "update a set q = 1 " * 500 + "delete from b", True) == ("write", "b", "DELETE")
    assert sql_text("SELECT 1 " + "exec p " * 500 + "update a set q = 1", True)[0] == "write"


@pytest.mark.parametrize("sql", [
    "SELECT 1\nEXEC p @d = 1 delete from b",
    "SELECT 1 EXEC p 30 delete from b",
    "SELECT 1\nUPDATE a SET q = 1 delete from b",
])
def test_a_delete_after_a_query_and_another_statement_is_the_one_reported(sql):
    assert sql_text(sql, True) == ("write", "b", "DELETE")
