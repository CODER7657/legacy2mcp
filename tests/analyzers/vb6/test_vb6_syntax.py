"""Small examples for the VB6 and VBA reader."""

import random
from time import perf_counter

import pytest

from legacy2mcp.analysis.analyzers.vb6.syntax import (
    Control,
    Declare,
    Param,
    Token,
    Variable,
    parse,
)
from legacy2mcp.analysis.vb6_detection import looks_like_vb


def body(source):
    result = parse("Sub Run()\n" + source + "\nEnd Sub", ".bas")
    assert not result.errors
    return result.procedures[0].statements


def words(source):
    return [" ".join(t.text for t in s.tokens) for s in body(source)]


@pytest.mark.parametrize("newline", ["\r", "\n", "\r\n"])
def test_lines(newline):
    label, stmt = body("10 x = _" + newline + " n&")
    assert label.tokens == [Token("label", "10", 2)]
    assert stmt.line == 2
    assert stmt.tokens[-1] == Token("word", "n", 3)


def test_literals():
    tokens = body('[Order Details] = name$ & "it""s" : d = #1/2/2020#')[0].tokens
    assert tokens[0] == Token("word", "Order Details", 2, True)
    assert tokens[2].text == "name"
    assert tokens[-1] == Token("string", 'it"s', 2)
    assert body("d = #1/2/2020#")[0].tokens[-1].kind == "date"


def test_comment_markers():
    assert words("""x = "' Rem : hi" ' bye
Remote = 1: a.Rem: Rem ignore
Rem ignore""") == ["x = ' Rem : hi", "Remote = 1", "a . Rem"]


@pytest.mark.parametrize("marker", ["Rem", "'"])
def test_continued_comment(marker):
    assert words(marker + " skip _\nignored _\nstillIgnored\nok") == ["ok"]


def test_labels():
    assert words("Here:\nThere: Call x(a:=1): Other: Else: Loop:") == [
        "here",
        "there",
        "Call x ( a := 1 )",
        "Other",
        "Else",
        "Loop",
    ]


def test_inline_if():
    assert words("If c Then a: b Else c") == ["If c Then", "a", "b", "Else", "c"]


def test_exit_and_end():
    assert words("Exit Sub: End: more") == ["Exit Sub", "End", "more"]


def test_properties():
    result = parse(
        "".join(f"Friend Property {k} Count()\nEnd Property\n" for k in ("Get", "Let", "Set")),
        ".cls",
    )
    assert [p.kind for p in result.procedures] == ["get", "let", "set"]
    assert all(p.visibility == "friend" for p in result.procedures)


def test_static():
    a, b = parse(
        "Static Sub A()\nEnd Sub\nPublic Static Function B() As Long\nEnd Function", ".bas"
    ).procedures
    assert (a.name, a.visibility, b.returns, b.end_line) == ("A", "public", "Long", 4)


def test_params():
    p = parse(
        'Sub A(x, ByRef y As Long, Optional ByVal z As String = "a,b", ParamArray rest() As Variant)\nEnd Sub',
        ".bas",
    ).procedures[0]
    assert p.params == [
        Param("x", None, False, True, False),
        Param("y", "Long", False, True, False),
        Param("z", "String", True, False, False),
        Param("rest", "Variant", False, True, True, is_array=True),
    ]


def test_dll():
    result = parse(
        'Private Declare PtrSafe Function Read Lib "demo" Alias "ReadW" () As Long', ".bas"
    )
    assert result.declares == [Declare("Read", "demo", "ReadW", "private", 1)]


def test_variables():
    result = parse(
        """Dim WithEvents x As Y
Private c As New ADODB.Connection
Global a(1 To 3) As String, b, d As Long
Sub F()
Dim local
End Sub""",
        ".cls",
    )
    assert result.variables[:2] == [
        Variable("x", "Y", True, False, "private", 1),
        Variable("c", "ADODB.Connection", False, True, "private", 2),
    ]
    assert [v.type for v in result.variables[2:]] == ["String", None, "Long"]
    assert result.variables[-1].visibility == "public"


def test_constants():
    result = parse('Const a = "a" & "b" + "c", b = a & "!"', ".bas")
    assert [c.value for c in result.constants] == ["abc", None]


def test_class_metadata():
    result = parse(
        """Attribute VB_Name = "Box"
Implements IBox
Public Type Pair
Dim ignored
End Type
Enum Color
Red
End Enum
Public Event Changed()""",
        ".CLS",
    )
    assert (result.name, result.kind, result.implements) == ("Box", "class", ["IBox"])
    assert not result.variables


def test_form():
    result = parse(
        """Begin VB.Form Screen
BeginProperty Font
Name = "End Sub"
EndProperty
Begin VB.Frame Panel
Begin VB.Label Item
Index = 0
End
Begin VB.Label Item
Index = 1
End
End
End""",
        ".frm",
    )
    assert result.form_type == "VB.Form"
    assert result.controls == [
        Control("VB.Frame", "Panel", 5),
        Control("VB.Label", "Item", 6),
        Control("VB.Label", "Item", 9),
    ]
    assert not result.errors


def test_userform():
    assert parse("Begin {AB-CD} F\nEnd", ".frm").form_type == "{AB-CD}"


def test_branches():
    result = parse("#If X Then\nSub A()\nx\n#Else\nSub A()\ny\n#End If\nEnd Sub", ".bas")
    assert not result.errors
    (proc,) = result.procedures
    # Which branch is compiled isn't known, so the body says where they begin and end
    assert [(s.tokens[0].kind, s.tokens[0].text) for s in proc.statements] == [
        ("word", "x"), ("directive", "else"), ("word", "y"), ("directive", "end"),
    ]


def test_missing_end():
    result = parse("Sub A()\nx\nSub B()\ny", ".bas")
    assert [line for line, _ in result.errors] == [1, 3]
    assert len(result.procedures) == 2


def test_stray_end():
    assert parse("End Sub", ".bas").errors == [(1, "Stray End Sub")]


def test_open_form():
    assert parse("Begin VB.Form F", ".frm").errors == [(1, "Unclosed Begin")]


def test_detection():
    assert looks_like_vb("Option Explicit")
    assert not looks_like_vb("PRINT 42")
    assert not looks_like_vb("public class Box {}")
    assert not looks_like_vb(r"\ProvidesClass{box}")
    assert not looks_like_vb("CLASS Box: END CLASS.")


def test_broken_text():
    assert parse("", ".bas").name is None
    parse(random.Random(5).randbytes(30000).decode("latin-1"), ".bas")
    result = parse('Sub Run()\nx = "unfinished\ny\nEnd Sub', ".bas")
    assert [t.text for s in result.procedures[0].statements for t in s.tokens] == ["x", "=", "unfinished", "y"]
    assert result.errors == [(2, "Unclosed string")]


def test_long_input():
    source = (
        "Begin VB.Form F\n" * 5000
        + "End\n" * 5000
        + "Sub A()\n"
        + "[" * 30000
        + "\n"
        + ":x" * 30000
        + '\n"'
        + "a" * 50000
    )
    start = perf_counter()
    result = parse(source, ".frm")
    assert len(result.controls) == 4999
    assert perf_counter() - start < 5


def test_qbasic_declaration():
    assert not looks_like_vb("DECLARE SUB Draw ()\nSUB Draw ()\nEND SUB")


def test_many_then_tokens():
    source = "X" * 25000 + " Then" * 25000
    start = perf_counter()
    assert len(body(source)) == 1
    assert perf_counter() - start < 5


def test_an_unclosed_type_does_not_hide_the_procedures_after_it():
    result = parse('Type Row\n  Sub As Long\n  Get As Long\nPublic Sub Save()\n  Kill "a"\nEnd Sub\n', ".bas")
    assert [p.name for p in result.procedures] == ["Save"]
    assert result.errors == [(1, "Missing End Type")]
    assert parse("Enum Color\n  Red", ".bas").errors == [(1, "Missing End Enum")]


def test_a_closed_type_with_fields_named_like_keywords_is_no_error():
    result = parse("Type Row\n  Sub As Long\n  Function(3) As Long\nEnd Type\nEnum E\n  Set = 1\nEnd Enum", ".bas")
    assert (result.procedures, result.errors) == ([], [])


def test_the_type_suffix_of_a_hex_number_is_not_an_operator():
    tokens = parse('Sub A()\n  n = &HFF& + 1\nEnd Sub', ".bas").procedures[0].statements[0].tokens
    assert [t.text for t in tokens] == ["n", "=", "&HFF&", "+", "1"]


def test_php_in_a_cls_file_is_not_vb():
    assert not looks_like_vb("<?php\nclass A {\n  public function save() {}\n}")
