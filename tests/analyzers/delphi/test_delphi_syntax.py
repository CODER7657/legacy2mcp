"""The Pascal lexer and parser. All code is made up; nothing is compiled."""

from __future__ import annotations

import random
import time

import pytest

from legacy2mcp.analysis.analyzers.delphi import syntax as s
from legacy2mcp.analysis.analyzers.delphi.lexer import lex


def show(node) -> str:
    """A tree as short text."""
    match node:
        case list():
            return "; ".join(map(show, node))
        case s.Str():
            return repr(node.text)
        case s.Num():
            return node.text
        case s.Op():
            return f"({node.op} {' '.join(map(show, node.items))})"
        case s.Anon():
            return f"anon[{show(node.routine.body)}]"
        case s.Chain():
            text = ("inherited " if node.inherited else "") + (f"({show(node.inner)})" if node.inner else node.name)
            for part in node.parts:
                closing = {"(": ")", "[": "]"}.get(part.kind, "")
                text += part.kind + (part.name or ", ".join(map(show, part.args))) + closing
            return text
        case s.Assign():
            return f"{show(node.target)} {'+' if node.grows else ':'}= {show(node.value)}"
        case s.Do():
            return show(node.expr)
        case s.Branch():
            return f"branch{'!' if node.complete else ''}<{' | '.join(map(show, node.bodies))}>"
        case s.Loop():
            return f"loop<{show(node.body)}>"
        case s.With():
            return f"with {', '.join(map(show, node.objects))} <{show(node.body)}>"
        case s.Try():
            final = "" if node.final is None else f" finally <{show(node.final)}>"
            return f"try <{show(node.body)}>" + "".join(f" on <{show(h)}>" for h in node.handlers) + final
        case s.Local():
            return f"var {','.join(node.names)}: {node.type} := {show(node.value) if node.value else ''}"
        case s.Unread():
            return f"?{node.kind}"
    raise AssertionError(node)


def unit(code: str, interface: str = "") -> s.PasFile:
    return s.parse(f"unit U;\ninterface\n{interface}\nimplementation\n{code}\nend.\n")


def body(statements: str, errors: int = 0) -> str:
    file = unit(f"procedure P;\nbegin\n{statements}\nend;")
    assert len(file.errors) == errors, file.errors
    return show(file.routines[0].body)


@pytest.mark.parametrize(("code", "expected"), [
    ("x := 'It''s'#13#10'b'#$41;", "x := " + repr("It's\r\nbA")),
    ("x := '''abc'; y := 'd''';", "x := \"'abc\"; y := \"d'\""),
    ("x := '''a' + b + 'c''';", "x := (+ \"'a\" b \"c'\")"),
    ("x := '';", "x := ''"),
    ("x := '{ no comment }'; // y\n { z } (* w *) a;", "x := '{ no comment }'; a"),
    ("x := $FF + 1.5e3 + 1_000 + 1.;", "x := (+ $FF 1.5e3 1_000 1.)"),
    ("Q.SQL.Text := '''\n    select *\n      from a\n    ''';", "Q.SQL.Text := 'select *\\n  from a'"),
    ("&begin := &Type.&End;", "begin := Type.End"),
    ("a.b(1, 'c')[2]^.d;", "a.b(1, 'c')[2]^.d"),
    ("(Sender as TButton).Tag := 1;", "((as Sender TButton)).Tag := 1"),
    ("inherited; inherited Create(x);", "inherited ; inherited Create(x)"),
    ("if a then b else if c then d else e;", "branch!<b | d | e>"),
    ("if a then begin b; c end; d", "branch<b; c>; d"),
    ("if a then if b then c else d;", "branch<branch!<c | d>>"),
    ("case x of 1, 3..5: a; 'z': begin b end; else c; d end;", "branch!<a | b | c; d>"),
    ("case x of 1: ; 2: a end", "branch< | a>"),
    ("while a do b; repeat c; d until e; for i := 1 to 9 do f; for x in y do g;", "loop<b>; loop<c; d; e>; loop<f>; loop<g>"),
    ("for var i: Integer := 1 to 9 do f;", "loop<f>"),
    ("with A, B.C do begin d; e end;", "with A, B.C <d; e>"),
    ("try a finally b end; try c except on E: Exception do d; on EOther do e else f end;",
     "try <a> finally <b>; try <c> on <d> on <e> on <f> on <>"),
    ("try a except b; c end", "try <a> on <b; c>"),
    ("raise Exception.Create('x') at Addr; raise;", "Exception.Create('x')"),
    ("goto done; done: a;", "?goto; ?label; a"),
    ("asm\n mov eax, 1\n @@end: jmp @end\n end; a;", "?asm; a"),
    ("var n: Integer := 5; var t := 'x'; const c = 2;", "var n: integer := 5; var t:  := 'x'; var c:  := 2"),
    ("Run(procedure begin a end, 1);", "Run(anon[a], 1)"),
    ("f := function(x: Integer): Integer begin Result := x end;", "f := anon[Result := x]"),
    ("L := TList<TPair<string, Integer>>.Create; if a < b then c;", "L := TList.Create; branch<c>"),
    ("if L.IsType<string> then c; x := (a < b) or (c > d);", "branch<c>; x := (or (< a b) (> c d))"),
    ("Doc.Range(start := 0, end := 9); Write(x:8:2);", "Doc.Range(0, 9); Write(x)"),
    ("s += 'x';", "s += 'x'"),
    ("x := a is not B; y := c not in [1, 2..3];", "x := (is a B); y := (in c (set 1 (.. 2 3)))"),
    ("x := if a then 'b' else 'c';", "x := (if a 'b' 'c')"),
    ("{$I part.inc} a;", "?include; a"),
])
def test_statements(code, expected):
    assert body(code) == expected


@pytest.mark.parametrize(("code", "readings"), [
    ("{$IFDEF A} b; {$ELSE} c; {$ENDIF} d;", ["branch!<b | c>; d"]),
    ("{$IFDEF A} b; {$ENDIF} d;", ["branch<b>; d"]),
    ("(*$IFNDEF A*) b; (*$ENDIF*) d;", ["branch<b>; d"]),
    ("{$IF Defined(A)} b; {$ELSEIF B} c; {$ELSE} e; {$IFEND} d;", ["branch!<b | c | e>; d"]),
    ("{$IFDEF A} b {$ENDIF} {$IFDEF C} c {$ENDIF}", ["branch<b>; branch<c>"]),
    ("{$IFDEF A} if x then begin {$ELSE} if y then begin {$ENDIF} d; end;", ["branch<d>", "branch<d>"]),
    ("a := {$IFDEF A} 'b' {$ELSE} 'c' {$ENDIF};", ["a := 'b'", "a := 'c'"]),
    ("{$IFDEF A} begin b; {$ELSE} begin c; {$ENDIF} end;", ["b", "c"]),
    ("{$IFDEF A} {$R x.res} {$ENDIF} d;", ["d"]),
])
def test_both_sides_of_a_condition(code, readings):
    file = unit(f"procedure P;\nbegin\n{code}\nend;")
    assert file.errors == []
    assert [show(r.body) for r in file.routines] == readings


def test_two_headings_that_share_a_body():
    file = unit("{$IFDEF A}\nprocedure P(a: Integer);\n{$ELSE}\nfunction Q(b: string): string;\n{$ENDIF}\nbegin x; end;")
    assert [(r.header.kind, r.header.name, show(r.body)) for r in file.routines] == [("procedure", "P", "x"), ("function", "Q", "x")]
    assert file.errors == []


def test_begin_on_both_sides_keeps_the_next_routine():
    file = unit("procedure P;\n{$IFDEF A}\nvar i: Integer;\nbegin\n{$ELSE}\nbegin\n{$ENDIF}\n x;\nend;\nprocedure Q; begin y end;")
    assert file.errors == []
    assert [r.header.name for r in file.routines] == ["P", "Q", "P"]


def test_conditions_on_the_same_name_are_combined():
    code = "a := {$IFDEF X} 'b' {$ELSE} 'c' {$ENDIF}; d := {$IFNDEF X} 'e' {$ELSE} 'f' {$ENDIF};"
    file = unit(f"procedure P; begin {code} end;")
    assert [show(r.body) for r in file.routines] == ["a := 'b'; d := 'f'", "a := 'c'; d := 'e'"]
    assert not any(r.mixed for r in file.routines)


def test_conditions_on_other_names_mark_the_routine():
    code = "a := {$IFDEF X} 'b' {$ELSE} 'c' {$ENDIF};\nd := {$IFDEF Y} 'e' {$ELSE} 'f' {$ENDIF};"
    file = unit(f"procedure P;\nbegin\n{code}\nend;")
    assert all(r.mixed for r in file.routines)


def test_a_name_the_file_defines_can_change():
    code = "{$IFDEF X} a := ( {$ELSE} b := ( {$ENDIF} 1); {$DEFINE X} c := {$IFNDEF X} 2 {$ELSE} 3 {$ENDIF};"
    file = unit(f"procedure P;\nbegin\n{code}\nend;")
    assert file.errors == []
    assert {p for r in file.routines for p in show(r.body).split("; ")} == {"a := 1", "b := 1", "c := 2", "c := 3"}


def test_declarations():
    file = s.parse("""unit Shop.Orders;
interface
uses SysUtils, Shop.Data in 'data\\Shop.Data.pas';
type
  TOrders = class;
  TKind = (okNew, okPaid);
  TQuery2 = type TFDQuery;
  TNotify = procedure(Sender: TObject) of object; stdcall;
  EOrder = class(Exception);
  IStore = interface(IUnknown)
    ['{00000000-0000-0000-0000-000000000001}']
    procedure Save(const Name: string);
  end;
  TBox<T: class, constructor> = class(TObject, IStore)
    Item: T;
  strict private
    FA, FB: TList<T>;
    class var Total: Integer;
    const Limit = 5;
  protected
    procedure WMClose(var M: TMessage); message WM_CLOSE;
    procedure IStore.Save = Keep;
  public
    constructor Create(AOwner: TObject = nil); override;
    function Find(Id: Integer; out Name: string): Boolean; virtual; abstract;
    property Items[Index: Integer]: T read GetItem write SetItem; default;
    property Count: Integer read FCount;
  published
    btnSave: TButton;
  end;
  TPoint3 = packed record
    X, Y: Integer;
    case Kind: Byte of
      0: (Z: Integer);
      1: (Name: string[20]);
  end;
  THelp = record helper for TPoint3
    function Sum: Integer;
  end;
const
  SELECT_ALL = 'select * ' + 'from orders';
  Names: array[0..1] of string = ('a', 'b');
var
  Main: TBox<TOrders>;
procedure Beep2; stdcall; external 'user32.dll' name 'Beep';
implementation
resourcestring rsHi = 'Hi';
initialization
  a;
finalization
  b;
end.
text after the end is no code
""")
    assert file.errors == []
    assert (file.kind, file.name, file.uses) == ("unit", "Shop.Orders", ["sysutils", "shop.data"])
    assert file.aliases["tquery2"] == "tfdquery" and file.enums == {"oknew", "okpaid"}
    classes = {c.name: c for c in file.classes}
    assert list(classes) == ["EOrder", "IStore", "TBox", "TPoint3", "THelp"]
    box = classes["TBox"]
    assert box.bases == ["tobject", "istore"] and box.renamed == {"istore.save": "keep"}
    assert box.fields == {"item": "t", "fa": "tlist<t>", "fb": "tlist<t>", "total": "integer", "btnsave": "tbutton"}
    assert [(m.name, m.visibility, m.message) for m in box.methods] == [
        ("WMClose", "protected", True), ("Create", "public", False), ("Find", "public", False)]
    assert box.methods[2].params == [s.Param("Id", "integer", written="Integer"), s.Param("Name", "string", "out", written="string")]
    assert "abstract" in box.methods[2].words and box.methods[1].params[0].optional
    assert box.properties["items"] == s.Property("Items", "t", "getitem", "setitem", default=True, indexed=True)
    assert classes["TPoint3"].fields == {"x": "integer", "y": "integer", "kind": "byte", "z": "integer", "name": "string"}
    assert classes["THelp"].kind == "helper" and classes["THelp"].bases == ["tpoint3"]
    assert [(c.name, show(c.values)) for c in file.constants] == [
        ("SELECT_ALL", "(+ 'select * ' 'from orders')"), ("Names", "'a'; 'b'"), ("rsHi", "'Hi'")]
    assert file.variables == {"main": "tbox<torders>"}
    assert [(h.name, h.library) for h in file.declared] == [("Beep2", "user32.dll")]
    assert [(r.header.name, show(r.body)) for r in file.setup] == [("initialization", "a"), ("finalization", "b")]


def test_nested_routines_and_lines():
    file = unit("procedure TForm1.Run(Q: TQuery);\nvar n: Integer;\n  procedure Inner;\n  begin\n    a;\n  end;\nbegin\n  Inner;\nend;")
    run = file.routines[0]
    assert (run.header.owner, run.header.name, run.line, run.end_line) == ("TForm1", "Run", 5, 13)
    assert run.locals == {"n": "integer"} and [r.header.name for r in run.nested] == ["Inner"]
    assert run.body[0].line == 12


def test_a_program():
    file = s.parse("program Clean;\n{$APPTYPE CONSOLE}\nuses A in 'a.pas';\nvar x: Integer;\nprocedure P; begin b end;\nbegin\n  P;\nend.")
    assert file.errors == [] and file.kind == "program"
    assert show(file.main.body) == "P" and file.main.header.name == "Clean"


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"])
def test_lines_for_every_kind_of_line_end(newline):
    code = "unit U;\ninterface\nimplementation\n{ a\n b }\nprocedure P;\nbegin\n x := '''\n  y\n  ''';\n z;\nend;\nend."
    routine = s.parse(code.replace("\n", newline)).routines[0]
    assert [n.line for n in routine.body] == [8, 11]


@pytest.mark.parametrize(("code", "line", "message"), [
    ("procedure P;\nbegin\n  x := 'abc;\nend;", 7, "a text that is not closed"),
    ("procedure P;\nbegin\n  x := ;\n  y;\nend;", 7, "an expression expected"),
    ("procedure P;\nbegin\n  x y;\nend;", 7, "';' expected"),
    ("{$IFDEF A}\nprocedure P; begin end;", 5, "a compiler condition that is not closed"),
    ("procedure P; begin a end; { b", 5, "a comment that is not closed"),
    ("{$ENDIF}", 5, "a compiler condition that was not opened"),
])
def test_an_error_has_its_line_and_the_rest_is_read(code, line, message):
    file = unit(code)
    assert (line, message) in file.errors


def test_code_after_an_error_is_kept():
    file = unit("procedure P;\nbegin\n  x := ;\n  Query1.ExecSQL;\nend;\nprocedure Q; begin b end;")
    assert show(file.routines[0].body) == "?parse error; Query1.ExecSQL"
    assert file.routines[1].header.name == "Q"


def test_an_error_never_shows_the_code():
    file = unit("procedure P;\nbegin\n  Password := 'geheim123' 'x\nend;")
    assert file.errors and "geheim" not in str(file.errors)


CUT = """unit U;
interface
type TA = class procedure P; end;
implementation
{$IFDEF A} uses B; {$ENDIF}
procedure TA.P;
begin
  if a then with b do begin c('x'); end else try d; finally e; end;
end;
end."""


def test_a_file_cut_anywhere_has_an_error():
    assert s.parse(CUT).errors == []
    assert [i for i in range(len(CUT)) if not s.parse(CUT[:i]).errors] == []


def test_random_damage_never_raises():
    rng = random.Random(7)
    pieces = ["begin", "end", "'", "{", "}", "(", ")", "[", "<", ">", ";", ":", "{$IFDEF X}", "{$ELSE}", "{$ENDIF}", "class", "procedure",
              "case", "of", "with", "\n", "'''\n", "asm", "&", "^", "#", ".."]
    for _ in range(3000):
        text = CUT
        for _ in range(rng.randrange(1, 6)):
            at = rng.randrange(len(text))
            text = text[:at] + rng.choice(pieces) + text[at + rng.randrange(4):]
        s.parse(text)


@pytest.mark.parametrize("piece", [
    "{", "(*", "'", "'''\n", "''", "(", "[", "begin ", "a.", "a . ", "a(", "a<", "a<b,", "if a then ", "if a then b else ", "x := 'a' + ",
    "case a of ", "try ", "with a do ", "{$IFDEF A} ", "{$IFDEF A} b; {$ENDIF} ", "{$IFDEF A} begin {$ELSE} ( {$ENDIF} ", "{$IF  ", "#", "^", "not ",
    "procedure ", "procedure P; ", "a: ", "asm ", "@", "{$I a.inc} ", "&", "function(a: b", "$", "1 ", "for a in ", "{$ELSE}", " ",
])
@pytest.mark.parametrize("start", ["unit U; implementation procedure P; begin ", "unit U; interface type T = class ", ""])
def test_long_repetitions_are_read_in_linear_time(start, piece):
    begun = time.perf_counter()
    s.parse(start + piece * 24_000)
    assert time.perf_counter() - begun < 4


def test_a_directive_with_a_long_gap():
    begun = time.perf_counter()
    lex("{$IFDEF" + " " * 50_000 + "a" + " " * 50_000 + "b}")
    assert time.perf_counter() - begun < 1


def test_deep_nesting_is_reported_and_the_next_routine_is_read():
    file = unit("procedure P; begin " + "begin " * 500 + "x;" + " end;" * 500 + " end;\nprocedure Q; begin b end;")
    assert "code that is nested too deep" in [m for _, m in file.errors]
    assert show(file.routines[0].body) == "?parse error"
    assert [r.header.name for r in file.routines] == ["P", "Q"]


def test_a_long_chain_of_else_if_is_no_nesting():
    assert body("if a then b" + " else if a then b" * 3000 + ";").count("|") == 3000
