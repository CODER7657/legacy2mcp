"""Read Delphi / Object Pascal source into declarations and statements, without compiling it.

The parser goes on after an error: what follows is still read, and the error is
kept with its line, so the routine it is in is never taken for harmless.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import NamedTuple

from legacy2mcp.analysis.analyzers.delphi.lexer import RESERVED, Token, lex

_MAX_DEPTH = 60  # of blocks and brackets inside each other
_MAX_ERRORS = 50
_MAX_GENERIC = 60  # tokens looked at to tell `List<Integer>` from `a < b`


# -- expressions ------------------------------------------------------------


@dataclass
class Str:
    line: int
    text: str


@dataclass
class Num:
    line: int
    text: str


@dataclass
class Part:
    """One step of a chain: `.Name`, `(arguments)`, `[index]` or `^`."""

    kind: str
    line: int
    name: str = ""
    args: list[Expr] = field(default_factory=list)


@dataclass
class Chain:
    """`Orders.FieldByName('Id').AsInteger`. `inner` is set for `(Sender as TButton).Tag`."""

    line: int
    name: str
    parts: list[Part] = field(default_factory=list)
    inner: Expr | None = None
    inherited: bool = False


@dataclass
class Op:
    line: int
    op: str
    items: list[Expr]


@dataclass
class Anon:
    """A method without a name, written where a value goes."""

    line: int
    routine: Routine


Expr = Str | Num | Chain | Op | Anon


# -- statements -------------------------------------------------------------


@dataclass
class Assign:
    line: int
    target: Expr
    value: Expr
    grows: bool = False  # `+=` in Free Pascal


@dataclass
class Do:
    """An expression as a statement: a call."""

    line: int
    expr: Expr
    raises: bool = False


@dataclass
class Branch:
    """`if`, `case` or a compiler condition: one of the bodies runs, or none if it isn't complete."""

    line: int
    tests: list[Expr]
    bodies: list[list[Statement]]
    complete: bool


@dataclass
class Loop:
    line: int
    header: list[Expr]
    body: list[Statement]
    variable: Expr | None = None
    source: Expr | None = None  # `for x in source`


@dataclass
class With:
    line: int
    objects: list[Expr]
    body: list[Statement]


@dataclass
class Try:
    line: int
    body: list[Statement]
    handlers: list[list[Statement]]
    final: list[Statement] | None


@dataclass
class Local:
    """A variable declared inside a block."""

    line: int
    names: list[str]
    type: str
    value: Expr | None


@dataclass
class Unread:
    """Code that is there but not followed: `asm`, an include file, a jump or a syntax error."""

    line: int
    what: str
    kind: str


Statement = Assign | Do | Branch | Loop | With | Try | Local | Unread


# -- declarations -----------------------------------------------------------


@dataclass
class Param:
    name: str
    type: str
    mode: str = ""  # "const", "var", "out" or ""
    optional: bool = False
    written: str = ""  # the type for the report, as in the source


class Attribute(NamedTuple):
    """`[ResourceSuffix('list', '/')]` before a class, a field or a method."""

    name: str  # in lower case
    args: list[Expr]


@dataclass
class Header:
    kind: str  # "procedure", "function", "constructor", "destructor" or "operator"
    name: str
    line: int
    params: list[Param] = field(default_factory=list)
    returns: str = ""
    owner: str = ""  # `TOrderForm` in `procedure TOrderForm.Save`
    visibility: str = ""
    words: set[str] = field(default_factory=set)  # directives: virtual, override, external, ...
    message: bool = False
    library: str = ""
    attributes: list[Attribute] = field(default_factory=list)


@dataclass
class Property:
    name: str
    type: str
    read: str = ""
    write: str = ""
    default: bool = False
    indexed: bool = False


@dataclass
class Constant:
    name: str
    line: int
    values: list[Expr]
    is_list: bool = False


@dataclass
class ClassType:
    name: str
    kind: str  # "class", "interface", "record", "object" or "helper"
    line: int
    bases: list[str] = field(default_factory=list)
    written_bases: list[str] = field(default_factory=list)  # for the report
    fields: dict[str, str] = field(default_factory=dict)  # name in lower case -> type
    shown: dict[str, str] = field(default_factory=dict)  # name in lower case -> as written
    methods: list[Header] = field(default_factory=list)
    properties: dict[str, Property] = field(default_factory=dict)
    constants: list[Constant] = field(default_factory=list)
    renamed: dict[str, str] = field(default_factory=dict)  # `procedure IStore.Save = Keep`
    attributes: list[Attribute] = field(default_factory=list)
    marks: dict[str, list[Attribute]] = field(default_factory=dict)  # field in lower case -> its attributes
    places: dict[str, int] = field(default_factory=dict)  # field in lower case -> its line


@dataclass
class Routine:
    header: Header
    end_line: int
    locals: dict[str, str] = field(default_factory=dict)
    constants: list[Constant] = field(default_factory=list)
    nested: list[Routine] = field(default_factory=list)
    body: list[Statement] = field(default_factory=list)
    has_body: bool = False
    code: int = 0  # tells two readings of one routine apart
    mixed: bool = False  # more conditions inside its statements than the readings can combine

    @property
    def line(self) -> int:
        return self.header.line


@dataclass
class PasFile:
    kind: str = "unit"
    name: str = ""
    uses: list[str] = field(default_factory=list)
    classes: list[ClassType] = field(default_factory=list)
    aliases: dict[str, str] = field(default_factory=dict)  # `TOrders = TFDQuery`
    enums: set[str] = field(default_factory=set)
    variables: dict[str, str] = field(default_factory=dict)
    public: set[str] = field(default_factory=set)  # names from the interface part
    constants: list[Constant] = field(default_factory=list)
    declared: list[Header] = field(default_factory=list)  # headings without a body: interface, forward, external
    routines: list[Routine] = field(default_factory=list)
    main: Routine | None = None  # `begin ... end.` of a program
    setup: list[Routine] = field(default_factory=list)  # initialization and finalization
    includes: list[tuple[int, str]] = field(default_factory=list)
    errors: list[tuple[int, str]] = field(default_factory=list)


_VISIBILITY = frozenset("private protected public published automated".split())
_SECTIONS = frozenset(
    "interface implementation uses type var threadvar const resourcestring label exports procedure function constructor destructor"
    " operator class property initialization finalization begin asm end generic".split()
)
_ROUTINES = frozenset(("procedure", "function", "constructor", "destructor", "operator"))
_DIRECTIVES = frozenset(
    "virtual dynamic abstract override overload reintroduce static inline assembler cdecl stdcall safecall register pascal varargs"
    " external forward export far near platform deprecated library experimental message final unsafe dispid delayed nostackframe"
    " interrupt local saveregisters winapi noreturn unimplemented alias public vectorcall mwpascal softfloat compilerproc cppdecl"
    " enumerator iocheck".split()
)
_HINTS = frozenset(("platform", "deprecated", "library", "experimental", "unimplemented"))
_RELATIONS = frozenset(("=", "<>", "<", ">", "<=", ">=", "in", "is"))
_ADDING = frozenset(("+", "-", "or", "xor"))
_MULTIPLYING = frozenset(("*", "/", "div", "mod", "and", "shl", "shr", "as"))
_LEVELS = (_RELATIONS, _ADDING, _MULTIPLYING)
_ENDS_STATEMENT = frozenset((";", "end", "else", "until", "finally", "except", ""))
_ENDS_BLOCK = frozenset(("end", "until", "finally", "except", ""))
_AFTER_GENERIC = frozenset(". ( ) , ; ] = <> then do of to end else and or until".split())
_NOT_A_VALUE = RESERVED - {"inherited", "nil", "string", "file", "exports", "label", "library", "property", "program", "unit"}


class _Failed(Exception):
    pass


class _TooDeep(Exception):
    pass


def parse(text: str) -> PasFile:
    lexed = lex(text)
    files = [_Parser(tokens).file() for tokens in lexed.readings]
    file = files[0]
    for other in files[1:]:
        _merge(file, other)
    file.includes = lexed.includes
    file.errors = sorted(set(lexed.errors + [e for f in files for e in f.errors]))[:_MAX_ERRORS]
    if lexed.split_lines:
        for routine in _with_nested([*file.routines, *file.setup, *([file.main] if file.main else [])]):
            symbols = {symbol for line, symbol in lexed.split_lines if routine.line < line <= routine.end_line}
            routine.mixed = len(symbols) > 1
    return file


def _with_nested(routines: list[Routine]) -> Iterator[Routine]:
    todo = list(routines)
    while todo:
        routine = todo.pop()
        yield routine
        todo += routine.nested


def _both(one: list[Attribute], other: list[Attribute]) -> list[Attribute]:
    """Those of two readings: `{$IFDEF A} [ResourceName('a')] {$ELSE} [ResourceName('b')] {$ENDIF}`"""
    known = {repr(attribute) for attribute in one}
    return one + [attribute for attribute in other if repr(attribute) not in known]


def _merge(file: PasFile, other: PasFile) -> None:
    """Another reading of the same text, with other sides of its conditions."""
    file.uses += [name for name in other.uses if name not in file.uses]
    file.aliases = {**other.aliases, **file.aliases}
    file.variables = {**other.variables, **file.variables}
    file.enums |= other.enums
    file.public |= other.public
    file.name = file.name or other.name
    seen = {(c.name.lower(), c.line) for c in file.constants}
    file.constants += [c for c in other.constants if (c.name.lower(), c.line) not in seen]
    lines = {(h.name, h.line) for h in file.declared}
    file.declared += [h for h in other.declared if (h.name, h.line) not in lines]
    classes = {c.name.lower(): c for c in file.classes}
    for cls in other.classes:
        mine = classes.get(cls.name.lower())
        if mine is None:
            file.classes.append(cls)
            continue
        mine.bases += [b for b in cls.bases if b not in mine.bases]
        mine.fields = {**cls.fields, **mine.fields}
        mine.shown = {**cls.shown, **mine.shown}
        for name, marks in cls.marks.items():
            mine.marks[name] = _both(mine.marks.get(name, []), marks)
        mine.places = {**cls.places, **mine.places}
        mine.attributes = _both(mine.attributes, cls.attributes)
        mine.properties = {**cls.properties, **mine.properties}
        lines_of = {(m.name, m.line): m for m in mine.methods}
        for method in cls.methods:
            if (method.name, method.line) in lines_of:
                same = lines_of[method.name, method.line]
                same.attributes = _both(same.attributes, method.attributes)
        known = lines_of.keys()
        mine.methods += [m for m in cls.methods if (m.name, m.line) not in known]
    for routines, others in ((file.routines, other.routines), (file.setup, other.setup)):
        known = {(r.header.owner, r.header.name, r.line, r.code) for r in routines}
        routines += [r for r in others if (r.header.owner, r.header.name, r.line, r.code) not in known]
    if other.main is not None:
        if file.main is None:
            file.main = other.main
        elif file.main.code != other.main.code:
            file.main.body.append(Branch(file.main.line, [], [other.main.body], False))


class _Parser:
    def __init__(self, tokens: list[Token]):
        self.tokens = tokens
        self.at = 0
        self.depth = 0
        self.in_body = 0
        self.result = PasFile()
        self.section = "interface"
        self.nested = 0  # classes that are being read
        self.token = tokens[0]
        self.key = ""
        self._settle()

    # -- tokens ---------------------------------------------------------------

    def _settle(self) -> None:
        if not self.in_body:  # both sides of a condition are declared
            while self.tokens[self.at].kind == "mark":
                self.at += 1
        self.token = self.tokens[self.at]
        self.key = self.token.key

    def advance(self) -> Token:
        token = self.token
        if self.at < len(self.tokens) - 1:
            self.at += 1
        self._settle()
        return token

    def peek(self, count: int = 1) -> str:
        return self.tokens[min(self.at + count, len(self.tokens) - 1)].key

    def accept(self, key: str) -> bool:
        if self.key != key:
            return False
        self.advance()
        return True

    def expect(self, key: str) -> None:
        if not self.accept(key):
            raise _Failed(f"'{key}' expected")

    def error(self, message: str) -> None:
        if len(self.result.errors) < _MAX_ERRORS:
            self.result.errors.append((self.token.line, message))

    @property
    def ended(self) -> bool:
        return self.token.kind == "end"

    def name(self) -> str:
        if self.token.kind != "word":
            raise _Failed("a name expected")
        return self.advance().text

    def dotted(self) -> str:
        name = self.name()
        while self.key == "." and self.tokens[self.at + 1].kind == "word":
            self.advance()
            name += "." + self.advance().text
        return name

    def skip_to(self, *keys: str) -> None:
        """To one of these keys outside of any brackets, or to the end."""
        level = 0
        while not self.ended:
            if level <= 0 and self.key in keys:
                return
            if self.key in ("(", "["):
                level += 1
            elif self.key in (")", "]"):
                level -= 1
            elif self.key in ("begin", "implementation"):
                return
            self.advance()

    def skip_brackets(self) -> None:
        level = 0
        while not self.ended:
            if self.key in ("(", "["):
                level += 1
            elif self.key in (")", "]"):
                level -= 1
            self.advance()
            if level <= 0:
                return

    def code(self, start: int) -> int:
        """The same number for the same tokens on the same lines."""
        return hash(tuple((t.line, t.kind, t.text) for t in self.tokens[start:self.at]))

    def deeper(self) -> None:
        self.depth += 1
        if self.depth > _MAX_DEPTH:
            raise _TooDeep

    # -- the file -------------------------------------------------------------

    def file(self) -> PasFile:
        result = self.result
        if self.key in ("unit", "program", "library") or self.key == "package" and self.tokens[self.at + 1].kind == "word":
            result.kind = self.advance().key
            try:
                result.name = self.dotted()
            except _Failed as failed:
                self.error(str(failed))
            self.skip_to(";")
            self.accept(";")
        else:
            result.kind = "program"
        if result.kind != "unit":
            self.section = "implementation"
        while not self.ended:
            start = self.at
            try:
                if self.declaration(None):
                    return result
            except _Failed as failed:
                self.error(str(failed))
                self.skip_to(";", *_SECTIONS)
                self.accept(";")
            except _TooDeep:
                self.depth = self.in_body = 0
                self.error("code that is nested too deep")
                self.skip_to(";")
            if self.at == start:
                self.error("a declaration expected")
                self.advance()
        self.error("the file ends too early")
        return result

    def declaration(self, routine: Routine | None) -> bool:
        """One section or routine. True at the end of the file."""
        key, result = self.key, self.result
        if key == ";":
            self.advance()
        elif key == "[":
            self.skip_brackets()
        elif key == "{include":
            self.advance()
        elif key == "generic":  # Free Pascal: `generic function Max<T>`
            self.advance()
        elif key in ("uses", "requires", "contains"):
            self.uses(key == "uses")
        elif key == "type":
            self.advance()
            self.types()
        elif key in ("var", "threadvar"):
            self.advance()
            self.variables(result.variables if routine is None else routine.locals, routine is None)
        elif key in ("const", "resourcestring"):
            self.advance()
            constants = self.constants()
            (result.constants if routine is None else routine.constants).extend(constants)
            if routine is None and self.section == "interface":
                result.public.update(c.name.lower() for c in constants)
        elif key in ("label", "exports"):
            self.skip_to(";")
            self.accept(";")
        elif key == "property":
            self.advance()
            self.property_()
        elif key in _ROUTINES or key == "class" and self.peek() in _ROUTINES:
            self.routine(routine)
        elif routine is not None:
            return False
        elif key in ("interface", "implementation"):
            self.section = key
            self.advance()
        elif key in ("initialization", "finalization"):
            self.setup(key)
        elif key in ("begin", "asm"):
            return self.main()
        elif key == "end":
            self.advance()
            if self.key != ".":
                raise _Failed("'.' expected")
            return True
        return False

    def uses(self, keep: bool) -> None:
        self.advance()
        while not self.ended and self.key != ";":
            name = self.dotted()
            if keep and name.lower() not in self.result.uses:
                self.result.uses.append(name.lower())
            if self.accept("in"):
                self.advance()
            if not self.accept(","):
                break
        self.expect(";")

    def setup(self, key: str) -> None:
        routine = Routine(Header("procedure", key, self.token.line), self.token.line, has_body=True)
        start = self.at
        self.in_body += 1
        self.advance()
        routine.body = self.statements(("finalization",))
        if self.ended:
            routine.body.append(Unread(self.token.line, "code that ends too early", "parse error"))
        self.in_body -= 1
        self._settle()
        routine.end_line, routine.code = self.token.line, self.code(start)
        self.result.setup.append(routine)

    def main(self) -> bool:
        name = "initialization" if self.result.kind == "unit" else self.result.name or "main"
        routine = Routine(Header("procedure", name, self.token.line), self.token.line, has_body=True)
        self.block(routine)
        if self.result.kind == "unit":
            self.result.setup.append(routine)
        else:
            self.result.main = routine
        if self.key != ".":
            raise _Failed("'.' expected")
        return True

    # -- types ----------------------------------------------------------------

    def types(self) -> None:
        marks: list[Attribute] = []
        while self.token.kind == "word" and (self.key not in RESERVED or self.key == "generic") or self.key == "[":
            if self.key == "[":
                marks += self.attributes()
                continue
            if self.key in _VISIBILITY | {"strict"} and self.peek() != "=":
                return
            if self.key == "generic":
                self.advance()
            line, name = self.token.line, self.name()
            if self.key == "<":
                self.type_arguments()
            self.expect("=")
            if self.key == "type" and self.peek() != "of":  # also Free Pascal's `type helper for`
                self.advance()
            if self.section == "interface":
                self.result.public.add(name.lower())
            before = len(self.result.classes)
            shown = self.type_(name, line)
            if len(self.result.classes) == before and shown:
                self.result.aliases[name.lower()] = shown
            elif len(self.result.classes) > before:
                self.result.classes[before].attributes = marks
            marks = []
            self.hints()
            self.expect(";")
            self.conventions()

    def conventions(self) -> None:
        """`TCallback = procedure; stdcall;`"""
        while self.key in _DIRECTIVES and self.peek() == ";":
            self.advance()
            self.advance()

    def type_arguments(self) -> str:
        """`<Integer, TOrder>` or `<T: class, constructor>`."""
        level, text = 0, ""
        while not self.ended:
            key = self.key
            if key in (";", ")") and level <= 1 and key == ")":
                break
            level += (key == "<") - (key == ">")
            text += self.advance().text.lower() + (" " if key in ("class", "constructor", "record") else "")
            if key == ">=":  # `TList<Integer>= class`
                raise _Failed("a type expected")
            if level <= 0:
                break
        return text

    def type_(self, name: str, line: int) -> str:
        self.deeper()
        try:
            return self._type(name, line)
        finally:
            self.depth -= 1

    def _type(self, name: str, line: int) -> str:
        """The type as text in lower case. A class or record is added to the file."""
        while self.key in ("packed", "bitpacked", "specialize"):
            self.advance()
        key = self.key
        if key == "class" and self.peek() == "of":
            self.advance()
            self.advance()
            return "class of " + self.type_("", line)
        if key in ("class", "interface", "dispinterface", "object", "record") or key == "helper" and self.peek() == "for":
            return self.class_(name, line)
        if key in ("procedure", "function"):
            self.advance()
            if self.key == "(":
                self.params()
            result = self.type_("", line) if key == "function" and self.accept(":") else ""
            if self.key == "of" or self.key == "is":
                self.advance()
                self.advance()
            while self.key in _DIRECTIVES:
                self.advance()
            return f"{key}:{result}"
        if key == "reference" and self.peek() == "to":
            self.advance()
            self.advance()
            return self.type_("", line)
        if key == "^":
            self.advance()
            return "^" + self.type_("", line)
        if key == "array":
            self.advance()
            if self.key == "[":
                self.skip_brackets()
            self.expect("of")
            if self.accept("const"):
                return "array of const"
            return "array of " + self.type_("", line)
        if key in ("set", "file"):
            self.advance()
            return f"{key} of " + self.type_("", line) if self.accept("of") else key
        if key == "(":
            self.advance()
            while not self.ended and self.key != ")":
                if self.token.kind == "word" and self.peek() in (",", ")", "=", ":="):
                    self.result.enums.add(self.key)
                self.advance()
            self.expect(")")
            return "enum"
        if self.token.kind == "word" and key not in RESERVED or key == "string":
            shown = self.dotted().lower()
            if self.key == "<":
                shown += self.type_arguments()
                while self.key == ".":
                    self.advance()
                    shown += "." + self.name().lower()
            elif self.key == "[" and shown.endswith("string"):
                self.skip_brackets()
            elif self.key == "(" and shown.endswith("string"):  # `AnsiString(1252)`
                self.skip_brackets()
            if self.key == "..":
                self.advance()
                self.expression()
                return "range"
            return shown
        self.expression()  # `1..5` or `'a'..'z'`
        if self.accept(".."):
            self.expression()
        return "range"

    def class_(self, name: str, line: int) -> str:
        cls = ClassType(name or f"record at line {line}", self.advance().key, line)
        cls.kind = "interface" if cls.kind == "dispinterface" else cls.kind
        while self.key in ("sealed", "abstract") and self.peek() != ":":
            self.advance()
        if self.key == "helper":
            cls.kind = "helper"
            self.advance()
        if self.key == "(":
            self.advance()
            while not self.ended and self.key != ")":
                if self.token.kind == "word" and self.key != "specialize":
                    base = self.dotted()
                    cls.written_bases.append(base)
                    base = base.lower()
                    cls.bases.append(base + (self.type_arguments() if self.key == "<" else ""))
                else:
                    self.advance()
            self.expect(")")
        if cls.kind == "helper" and self.accept("for"):
            cls.bases.insert(0, self.type_("", line))
        if self.key == ";":
            if cls.bases:  # `EOrder = class(Exception);`, not the announcement `TOrder = class;`
                self.result.classes.append(cls)
            return ""
        self.result.classes.append(cls)
        self.members(cls)
        self.expect("end")
        return cls.name.lower()

    def attributes(self) -> list[Attribute]:
        """`[ResourceName('orders'), AllowAnonymous]`. What can't be read is left out."""
        start, depth = self.at, self.depth
        self.skip_brackets()
        after = self.at
        self.at = start
        self._settle()
        self.advance()
        found: list[Attribute] = []
        try:
            while self.at < after - 1:
                name = self.dotted().lower().rpartition(".")[2].removesuffix("attribute")
                found.append(Attribute(name, self.arguments(")") if self.accept("(") else []))
                if not self.accept(","):
                    break
        except _Failed:
            self.depth = depth
        self.at = after
        self._settle()
        return found

    def members(self, cls: ClassType) -> None:
        self.nested += 1
        try:
            self._members(cls)
        finally:
            self.nested -= 1

    def _members(self, cls: ClassType) -> None:
        visibility = "published" if cls.kind == "class" else "public"
        marks: list[Attribute] = []
        while not self.ended and self.key != "end":
            start, key = self.at, self.key
            try:
                if key in _VISIBILITY and self.peek() not in (":", ","):
                    visibility = key
                    self.advance()
                elif key == "strict" and self.peek() in _VISIBILITY:
                    self.advance()
                elif key == ";" or key == "{include":
                    self.advance()
                elif key == "[":
                    marks += self.attributes()
                    continue
                elif key == "class" and self.peek() in ("var", "property", "threadvar", *_ROUTINES):
                    self.advance()
                elif key in ("var", "threadvar"):
                    self.advance()
                elif key in ("const", "resourcestring"):
                    self.advance()
                    cls.constants += self.constants(in_class=True)
                elif key == "type":
                    self.advance()
                    self.types()
                elif key in _ROUTINES:
                    self.method(cls, visibility, marks)
                elif key == "property":
                    self.advance()
                    prop = self.property_()
                    cls.properties[prop.name.lower()] = prop
                elif key == "case":
                    self.variant(cls)
                elif key == "generic":
                    self.advance()
                elif key in RESERVED:
                    return
                else:
                    self.fields(cls, marks)
            except _Failed as failed:
                self.error(str(failed))
                self.skip_to(";", "end", *_VISIBILITY, *_ROUTINES)
            if key != "class":  # of `class procedure`
                marks = []
            if self.at == start:
                self.advance()

    def method(self, cls: ClassType, visibility: str, marks: list[Attribute]) -> None:
        header = self.header()
        if self.key == "=":  # `procedure IStore.Save = Keep;`
            self.advance()
            cls.renamed[f"{header.owner}.{header.name}".lower()] = self.name().lower()
            self.accept(";")
            return
        header.owner, header.visibility, header.attributes = cls.name, visibility, marks
        cls.methods.append(header)

    def fields(self, cls: ClassType, marks: list[Attribute] | None = None) -> None:
        line, names = self.token.line, [self.name()]
        while self.accept(","):
            names.append(self.name())
        self.expect(":")
        kind = self.type_("", self.token.line)
        for name in names:
            cls.fields[name.lower()] = kind
            cls.shown[name.lower()] = name
            cls.places[name.lower()] = line
            if marks:
                cls.marks[name.lower()] = marks
        self.hints()
        if self.key not in ("end", ")"):
            self.expect(";")
            self.conventions()

    def variant(self, cls: ClassType) -> None:
        """`case Kind: Integer of 0: (Id: Integer); 1: (Name: string);` in a record."""
        self.deeper()
        self.advance()
        if self.peek() == ":":
            name = self.name()
            cls.shown[name.lower()] = name
            self.advance()
            cls.fields[name.lower()] = self.type_("", self.token.line)
        else:
            self.type_("", self.token.line)
        self.expect("of")
        while not self.ended and self.key not in ("end", ")"):
            self.skip_to(":")
            self.expect(":")
            self.expect("(")
            while not self.ended and self.key != ")":
                if self.key == "case":
                    self.variant(cls)
                elif not self.accept(";"):
                    self.fields(cls)
            self.expect(")")
            self.accept(";")
        self.depth -= 1

    def property_(self) -> Property:
        prop = Property(self.name(), "")
        if self.key == "[":
            prop.indexed = True
            self.skip_brackets()
        if self.accept(":"):
            prop.type = self.type_("", self.token.line)
        while not self.ended and self.key != ";":
            key = self.advance().key
            if key in ("read", "write") and self.token.kind == "word":
                setattr(prop, key, self.dotted().lower())
            elif key in ("(", "["):
                self.at -= 1
                self._settle()
                self.skip_brackets()
        self.expect(";")
        if self.key == "default" and self.peek() == ";":
            prop.default = True
            self.advance()
            self.advance()
        while self.key in _HINTS and self.peek() not in (":", ","):
            self.hints()
            self.accept(";")
        return prop

    def hints(self) -> None:
        while self.key in _HINTS:
            self.advance()
            if self.token.kind == "string":
                self.advance()

    # -- variables and constants ----------------------------------------------

    def variables(self, into: dict[str, str], shared: bool) -> None:
        while self.token.kind == "word" and self.key not in RESERVED or self.key == "[":
            if self.key == "[":
                self.skip_brackets()
                continue
            names = [self.name().lower()]
            while self.accept(","):
                names.append(self.name().lower())
            self.expect(":")
            kind = self.type_("", self.token.line)
            into.update(dict.fromkeys(names, kind))
            if shared and self.section == "interface":
                self.result.public.update(names)
            self.hints()
            if self.key == "=" or self.key == "absolute":
                self.advance()
                self.constant_values()
            while self.key and self.key != ";" and self.key in _DIRECTIVES | {"name", "cvar"}:
                self.advance()
                self.skip_to(";")
            self.expect(";")
            self.conventions()
            while self.key in ("cvar", "external", "public", "export") and self.peek() not in (":", ","):
                self.skip_to(";")
                self.accept(";")

    def constants(self, in_class: bool = False) -> list[Constant]:
        found = []
        while self.token.kind == "word" and self.key not in RESERVED or self.key == "[":
            if in_class and (self.key in _VISIBILITY or self.key == "strict") and self.peek() != "=":
                break
            if self.key == "[":
                self.skip_brackets()
                continue
            line, name = self.token.line, self.name()
            if self.accept(":"):
                self.type_("", line)
            self.expect("=")
            is_list = self.key == "("
            found.append(Constant(name, line, self.constant_values(), is_list))
            self.hints()
            self.expect(";")
        return found

    def constant_values(self) -> list[Expr]:
        """The value, or every text in a list of them."""
        start = self.at
        if self.key != "(":
            return [self.expression()]
        self.skip_brackets()
        after = self.at
        if self.key == ";":
            texts: list[Expr] = [Str(t.line, t.text) for t in self.tokens[start:after] if t.kind == "string"]
            if texts and after - start > 3:
                return texts
        self.at = start
        self._settle()
        try:
            return [self.expression()]
        except _Failed:  # `(X: 1; Y: 2)`
            self.at = after
            self._settle()
            return []

    # -- routines -------------------------------------------------------------

    def params(self) -> list[Param]:
        found: list[Param] = []
        self.expect("(")
        while not self.ended and self.key != ")":
            if self.key == "[":
                self.skip_brackets()
                continue
            if self.accept(";"):
                continue
            mode = self.advance().key if self.key in ("const", "var", "out", "constref") and self.peek() not in (":", ",") else ""
            if self.key == "[":
                self.skip_brackets()
            names = [self.name()]
            while self.accept(","):
                names.append(self.name())
            has_type = self.accept(":")
            start = self.at
            kind = self.type_("", self.token.line) if has_type else ""
            written = self.written(start) if has_type else ""
            optional = self.key == "="
            if self.accept("="):
                self.expression()
            found += [Param(name, kind, "const" if mode == "constref" else mode, optional, written) for name in names]
        self.expect(")")
        return found

    def written(self, start: int) -> str:
        """The source from a token up to here, `array of string`."""
        text = ""
        for token in self.tokens[start:self.at]:
            if token.kind in ("word", "op", "number"):
                text += (" " if token.kind == "word" and text[-1:].isalnum() else "") + token.text
        return text

    def header(self) -> Header:
        line, kind = self.token.line, self.advance().key
        header = Header(kind, "", line)
        if self.token.kind == "word":
            header.name = self.name()
            while self.key in (".", "<"):
                if self.key == "<":
                    self.type_arguments()
                    continue
                self.advance()
                header.owner = f"{header.owner}.{header.name}" if header.owner else header.name
                header.name = self.name() if self.token.kind == "word" else self.advance().text
        elif kind == "operator":
            header.name = self.advance().text
        else:
            raise _Failed("a name expected")
        if self.key == "(":
            header.params = self.params()
        if kind == "operator" and self.token.kind == "word" and self.peek() == ":":
            self.advance()  # Free Pascal: `operator + (a, b: TMoney) sum: TMoney`
        if self.accept(":"):
            header.returns = self.type_("", line)
        if self.key == "=":
            return header
        self.directives(header)
        return header

    def directives(self, header: Header) -> None:
        self.accept(";")
        while (self.key in _DIRECTIVES or self.key == "[") and self.peek() not in (":", ",", "="):
            if self.key == "[":
                if self.tokens[self.at + 1].kind != "string" and (self.section == "interface" or self.nested):
                    return  # an attribute of what follows
                self.skip_brackets()
                self.accept(";")
                continue
            if self.key == "public" and self.peek() not in ("name", ";", "alias"):
                return  # the next part of a class
            word = self.advance().key
            header.words.add(word)
            header.message = header.message or word == "message"
            if word == "external" and self.token.kind in ("string", "word") and self.key != "name":
                header.library = self.token.text
            while not self.ended and self.key != ";" and self.key not in _DIRECTIVES and self.key not in _SECTIONS:
                self.advance()
            self.accept(";")

    def routine(self, outer: Routine | None) -> None:
        start = self.at
        self.accept("class")
        header = self.header()
        if self.key == "=" and self.accept("="):
            self.skip_to(";")
            self.accept(";")
            return
        routine = Routine(header, header.line)
        if self.section == "interface" or header.words & {"forward", "external"}:
            self.result.declared.append(header)
            if self.section == "interface":
                self.result.public.add(header.name.lower())
            if header.words & {"external"} and outer is None or self.section == "interface" or "forward" in header.words:
                return
        self.deeper()
        try:
            while self.key not in ("begin", "asm"):
                before = self.at
                self.declaration(routine)
                if self.at == before:
                    self.error("a routine without a body")
                    break
            else:
                self.block(routine)
                self.accept(";")
        finally:
            self.depth -= 1
            routine.end_line = max(self.tokens[max(self.at - 1, 0)].line, header.line)
            routine.code = self.code(start)
            (self.result.routines if outer is None else outer.nested).append(routine)

    def block(self, routine: Routine) -> None:
        """`begin ... end` or `asm ... end`."""
        routine.has_body = True
        start = self.at
        self.in_body += 1
        depth = self.depth
        try:
            if self.key == "asm":
                routine.body = [self.assembler()]
            else:
                self.advance()
                routine.body = self.statements()
                if self.ended or self.key != "end":
                    self.error("'end' expected")
                    routine.body.append(Unread(self.token.line, "code that ends too early", "parse error"))
                else:
                    self.advance()
        except _TooDeep:
            # The rest of it is passed over, so it can't be read-only
            self.depth = depth
            self.at = start
            self._settle()
            self.error("code that is nested too deep")
            routine.body = [Unread(self.token.line, "code that is nested too deep", "parse error")]
            self.pass_over()
        finally:
            self.in_body -= 1
            self._settle()
        routine.end_line = self.token.line
        routine.code = self.code(start)

    def pass_over(self) -> None:
        """From `begin` to its `end`, whatever is in between."""
        level = 0
        while not self.ended:
            word = self.advance()
            if word.key in ("begin", "case", "try", "asm"):
                level += 1
            elif word.key == "end":
                level -= 1
                if level <= 0:
                    return

    # -- statements -----------------------------------------------------------

    def statements(self, stops: tuple[str, ...] = ()) -> list[Statement]:
        """Up to the word that ends this block, which is left for the caller."""
        found: list[Statement] = []
        while self.key not in _ENDS_BLOCK or self.token.kind in ("string", "number"):
            if self.key in stops or self.key == "else" and "else" in stops:
                break
            if self.key in ("{else", "{end", "{end if"):
                break
            if self.accept(";"):
                continue
            start = self.at
            line, first = self.token.line, self.token.kind
            try:
                self.statement(found)
                if self.key not in _ENDS_STATEMENT and "mark" not in (first, self.token.kind) and self.key not in stops:
                    raise _Failed("';' expected")
            except _Failed as failed:
                self.error(str(failed))
                found.append(Unread(line, "code that could not be parsed", "parse error"))
                if self.at == start:
                    self.advance()
            if self.key == "else" and "else" not in stops:
                self.error("'else' without 'if'")
                self.advance()
        return found

    def one(self) -> list[Statement]:
        """The single statement after `then`, `else` or `do`."""
        found: list[Statement] = []
        if self.key not in _ENDS_STATEMENT or self.token.kind in ("string", "number"):
            self.statement(found)
        return found

    def statement(self, found: list[Statement]) -> None:
        self.deeper()
        depth = self.depth
        try:
            self._statement(found)
        finally:
            self.depth = depth - 1

    def _statement(self, found: list[Statement]) -> None:
        key, line = self.key, self.token.line
        if self.peek() == ":" and self.token.kind in ("word", "number") and key not in _NOT_A_VALUE:
            self.advance()  # a label
            self.advance()
            found.append(Unread(line, "a label", "label"))
            found += self.one()
        elif key == "begin":
            self.advance()
            found += self.statements()
            self.expect("end")
        elif key == "if":
            found.append(self.if_())
        elif key == "case":
            found.append(self.case())
        elif key == "while":
            self.advance()
            test = self.expression()
            self.expect("do")
            found.append(Loop(line, [test], self.one()))
        elif key == "repeat":
            self.advance()
            body = self.statements()
            self.expect("until")
            body.append(Do(self.token.line, self.expression()))
            found.append(Loop(line, [], body))
        elif key == "for":
            found.append(self.for_())
        elif key == "with":
            self.advance()
            objects = [self.expression()]
            while self.accept(","):
                objects.append(self.expression())
            self.expect("do")
            found.append(With(line, objects, self.one()))
        elif key == "try":
            found.append(self.try_())
        elif key == "raise":
            self.advance()
            if self.key not in _ENDS_STATEMENT or self.token.kind == "string":
                found.append(Do(line, self.expression(), raises=True))
                if self.accept("at"):
                    self.expression()
        elif key == "goto":
            self.advance()
            self.advance()
            found.append(Unread(line, "a jump", "goto"))
        elif key == "asm":
            found.append(self.assembler())
        elif key in ("var", "const") and self.tokens[self.at + 1].kind == "word":
            found.append(self.local())
        elif key == "{include":
            found.append(Unread(line, self.advance().text, "include"))
        elif key == "{if":
            bodies = []
            while self.key in ("{if", "{else"):
                self.advance()
                bodies.append(self.statements())
            found.append(Branch(line, [], bodies, self.key == "{end"))
            if self.key not in ("{end", "{end if"):
                raise _Failed("the end of a compiler condition expected")
            self.advance()
        else:
            self.simple(found)

    def simple(self, found: list[Statement]) -> None:
        line = self.token.line
        target = self.expression()
        if self.key in (":=", "+=", "-=", "*=", "/="):
            grows = self.advance().key != ":="
            found.append(Assign(line, target, self.expression(), grows))
        else:
            found.append(Do(line, target))

    def if_(self) -> Branch:
        branch = Branch(self.token.line, [], [], False)
        while self.accept("if"):
            branch.tests.append(self.expression())
            self.expect("then")
            branch.bodies.append(self.one())
            if not self.accept("else"):
                return branch
        branch.bodies.append(self.one())
        branch.complete = True
        return branch

    def case(self) -> Branch:
        branch = Branch(self.token.line, [], [], False)
        self.advance()
        branch.tests.append(self.expression())
        self.expect("of")
        while not self.ended and self.key != "end":
            if self.key in ("else", "otherwise"):
                self.advance()
                branch.bodies.append(self.statements())
                branch.complete = True
                break
            if self.token.kind == "mark" and self.key != "{include" or self.key == ";":
                self.advance()
                continue
            while not self.ended:
                self.expression()
                if self.accept(".."):
                    self.expression()
                if not self.accept(","):
                    break
            self.expect(":")
            branch.bodies.append(self.one())
            if self.key not in (";", "else", "otherwise", "end") and self.token.kind != "mark":
                raise _Failed("';' expected")
        self.expect("end")
        return branch

    def for_(self) -> Loop:
        loop = Loop(self.advance().line, [], [])
        if self.key == "var":
            self.advance()
        loop.variable = Chain(self.token.line, self.name())
        while self.key in (".", "["):  # Free Pascal takes a field here
            self.advance()
            self.skip_to(":=", "in", "do")
        if self.accept(":"):
            self.type_("", loop.line)
        if self.accept("in"):
            loop.source = self.expression()
        else:
            self.expect(":=")
            loop.header.append(self.expression())
            if self.key not in ("to", "downto"):
                raise _Failed("'to' expected")
            self.advance()
            loop.header.append(self.expression())
            if self.key == "step":
                self.advance()
                self.expression()
        self.expect("do")
        loop.body = self.one()
        return loop

    def try_(self) -> Try:
        node = Try(self.advance().line, [], [], None)
        node.body = self.statements()
        if self.accept("finally"):
            node.final = self.statements()
        elif self.accept("except"):
            rest: list[Statement] = []
            while not self.ended and self.key != "end":
                if self.key == "on" and self.tokens[self.at + 1].kind == "word":
                    self.advance()
                    self.skip_to("do", ";", "end")
                    self.expect("do")
                    node.handlers.append(self.one())
                elif self.key == "else":
                    self.advance()
                    node.handlers.append(self.statements())
                elif not self.accept(";"):
                    before = self.at
                    rest += self.statements(("on", "else"))
                    if self.at == before:
                        break
            node.handlers.append(rest)
        self.expect("end")
        return node

    def local(self) -> Local:
        line = self.advance().line
        names = [self.name().lower()]
        while self.accept(","):
            names.append(self.name().lower())
        kind = self.type_("", line) if self.accept(":") else ""
        value = self.expression() if self.accept(":=") or self.accept("=") else None
        return Local(line, names, kind, value)

    def assembler(self) -> Unread:
        line = self.advance().line
        before = ""
        while not self.ended and (self.key != "end" or before in ("@", "&", ".")):
            before = self.advance().key
        self.expect("end")
        return Unread(line, "assembler code", "asm")

    # -- expressions ----------------------------------------------------------

    def expression(self, level: int = 0) -> Expr:
        if level == 0:
            self.deeper()
        if level == len(_LEVELS):
            return self.unary()
        first = self.expression_above(level)
        items = [first]
        line, op = self.token.line, ""
        while self.key in _LEVELS[level] or level == 0 and self.key == "not" and self.peek() == "in":
            self.accept("not")
            op = op if op in ("", self.key) else "mixed"
            op = op or self.key
            self.advance()
            self.accept("not")  # `is not`
            items.append(self.expression_above(level))
        if level == 0:
            self.depth -= 1
        return Op(line, op, items) if op else first

    def expression_above(self, level: int) -> Expr:
        return self.unary() if level == len(_LEVELS) - 1 else self.expression(level + 1)

    def unary(self) -> Expr:
        line, op = self.token.line, ""
        while self.key in ("not", "-", "+", "@"):
            op = self.advance().key
        value = self.primary()
        return Op(line, op, [value]) if op in ("not", "-") else value

    def primary(self) -> Expr:
        token, key = self.token, self.key
        chain: Chain
        if token.kind == "string":
            self.advance()
            if self.key not in (".", "["):
                return Str(token.line, token.text)
            chain = Chain(token.line, "", inner=Str(token.line, token.text))
        elif token.kind == "number":
            self.advance()
            return Num(token.line, token.text)
        elif key == "(":
            self.advance()
            inner = self.expression()
            while self.accept(","):  # a constant list
                self.expression()
            self.expect(")")
            if self.key not in (".", "[", "^", "("):
                return inner
            chain = Chain(token.line, "", inner=inner)
        elif key == "[":
            self.advance()
            return Op(token.line, "set", self.arguments("]"))
        elif key in ("procedure", "function"):
            return self.anonymous()
        elif key == "if":  # `x := if a then b else c`
            self.advance()
            items = [self.expression()]
            self.expect("then")
            items.append(self.expression())
            self.expect("else")
            items.append(self.expression())
            return Op(token.line, "if", items)
        elif key == "inherited":
            self.advance()
            chain = Chain(token.line, "", inherited=True)
            if self.token.kind == "word" and self.key not in _NOT_A_VALUE:
                chain.name = self.advance().text
        elif key == "^" and self.tokens[self.at + 1].kind == "word":  # `^M`: a control character
            self.advance()
            self.advance()
            return Num(token.line, "^")
        elif token.kind == "word" and key not in _NOT_A_VALUE:
            if key == "specialize":
                self.advance()
            chain = Chain(self.token.line, self.name())
        else:
            raise _Failed("an expression expected")
        self.postfix(chain)
        return chain

    def postfix(self, chain: Chain) -> None:
        while True:
            line, key = self.token.line, self.key
            if key == ".":
                self.advance()
                if self.token.kind != "word":
                    raise _Failed("a name expected")
                chain.parts.append(Part(".", line=self.token.line, name=self.advance().text))
            elif key in ("(", "["):
                self.advance()
                chain.parts.append(Part(key, line, args=self.arguments(")" if key == "(" else "]")))
            elif key == "^":
                self.advance()
                chain.parts.append(Part("^", line))
            elif key == "<" and self.is_generic():
                self.type_arguments()
            else:
                return

    def is_generic(self) -> bool:
        level = 0
        for token in self.tokens[self.at:self.at + _MAX_GENERIC]:
            if token.key == "<":
                level += 1
            elif token.key == ">":
                level -= 1
                if level == 0:
                    after = self.tokens[min(self.tokens.index(token, self.at) + 1, len(self.tokens) - 1)].key
                    return after in _AFTER_GENERIC
            elif token.key not in (",", ".", "[", "]") and (token.kind != "word" or token.key in RESERVED - {"string", "array", "of"}):
                return False
        return False

    def arguments(self, close: str) -> list[Expr]:
        found: list[Expr] = []
        while not self.ended and self.key != close:
            if self.accept(","):
                continue
            if self.token.kind == "word" and self.peek() == ":=":  # `Sheet.Copy(After := Last)`
                self.advance()
                self.advance()
            value = self.expression()
            if self.key == "..":  # `1..5` in a set
                line = self.advance().line
                value = Op(line, "..", [value, self.expression()])
            while self.accept(":"):  # `x:8:2`
                self.expression()
            found.append(value)
            if self.key not in (",", close):
                break
        self.expect(close)
        return found

    def anonymous(self) -> Anon:
        line = self.token.line
        header = Header(self.advance().key, "", line)
        if self.key == "(":
            header.params = self.params()
        if header.kind == "function" and self.accept(":"):
            header.returns = self.type_("", line)
        while self.key in _DIRECTIVES:
            self.advance()
        routine = Routine(header, line)
        while self.key not in ("begin", "asm"):
            before = self.at
            self.declaration(routine)
            if self.at == before:
                raise _Failed("'begin' expected")
        self.block(routine)
        return Anon(line, routine)
