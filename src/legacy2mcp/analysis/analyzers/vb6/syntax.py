"""Read VB6 and VBA source without executing it."""

from __future__ import annotations

import re
from dataclasses import dataclass, field


@dataclass
class Token:
    kind: str
    text: str
    line: int
    bracketed: bool = False


@dataclass
class Statement:
    line: int
    tokens: list[Token]
    row: int = 0  # line its logical line starts on: `If a Then b: c` is three statements of one row


@dataclass
class Param:
    name: str
    type: str | None
    optional: bool
    by_ref: bool
    param_array: bool
    is_array: bool = False


@dataclass
class Procedure:
    name: str
    kind: str
    visibility: str
    params: list[Param]
    returns: str | None
    line: int
    end_line: int
    statements: list[Statement] = field(default_factory=list)


@dataclass
class Declare:
    name: str
    lib: str
    alias: str | None
    visibility: str
    line: int


@dataclass
class Variable:
    name: str
    type: str | None
    with_events: bool
    is_new: bool
    visibility: str
    line: int
    is_array: bool = False


@dataclass
class Constant:
    name: str
    value: str | None
    visibility: str
    line: int


@dataclass
class Control:
    type: str
    name: str
    line: int


@dataclass
class VbFile:
    name: str | None
    kind: str
    form_type: str | None
    controls: list[Control] = field(default_factory=list)
    variables: list[Variable] = field(default_factory=list)
    constants: list[Constant] = field(default_factory=list)
    declares: list[Declare] = field(default_factory=list)
    procedures: list[Procedure] = field(default_factory=list)
    implements: list[str] = field(default_factory=list)
    attributes: dict[str, str] = field(default_factory=dict)  # `Attribute VB_Base = "..."`, name in lower case
    types: list[str] = field(default_factory=list)  # `Type Order`
    default_member: str | None = None  # `Attribute Item.VB_UserMemId = 0`
    errors: list[tuple[int, str]] = field(default_factory=list)


_KEYWORDS = set(
    """else loop next end stop return do while wend then if for select case exit
resume on error call let set get print close open reset redim erase unload load show
beep debug rem with goto gosub sub function property dim static public private friend
global const as new each to step until elseif option type enum event declare""".split()
)

# The text of the built-in constants that end up in SQL
TEXT_CONSTANTS = {
    "vbcrlf": "\r\n", "vbnewline": "\r\n", "vbcr": "\r", "vblf": "\n", "vbtab": "\t", "vbnullstring": "", "vbnullchar": " ",
}

_TOKEN = re.compile(
    r'(?P<string>"(?:[^"]|"")*"?)|(?P<bracket>\[[^\]]*\]?)'
    r"|(?P<number>(?:&[hH][0-9a-fA-F]+|&[oO][0-7]+)&?|\d+(?:\.\d*)?(?:[Ee][+-]?\d+)?[#!@%^]?)"
    r"|(?P<word>\w+)(?:[$%&@^]|#(?!\w)|!(?![\w\[]))?"
    r"|(?P<date>#(?=[ ]?(?:\d{1,4}[ ]?[-/][ ]?\w|\d{1,2}:\d|\d{1,2}[ ][AaPp][Mm]|[A-Za-z]{3,9}[ ]\d))[\w/:,. -]{1,40}#)|(?P<op>:=|<=|>=|<>|.)"
)


_CODE_BEHIND = re.compile(r"(?m)^CodeBehindForm[ \t]*\r?$")
_ACCESS_REPORT = re.compile(r"(?m)^Begin Report[ \t]*\r?$")
_LINE_END = re.compile(r"\r\n?|\n")


def _key(t):
    return (
        t.text.lower() if t.kind == "word" and not t.bracketed else t.text if t.kind == "op" else ""
    )


def _lines(text, errors):
    tokens = []
    comment = False
    start = True
    for n, line in enumerate(re.split(r"\r\n?|\n", text.lstrip("\ufeff")), 1):
        line = line.rstrip()
        continued = len(line) > 1 and line[-1] == "_" and line[-2].isspace()
        if not comment:
            for m in _TOKEN.finditer(line):
                raw = m[0]
                if raw.isspace():
                    continue
                kind = m.lastgroup
                if raw == "'" or (start and kind == "word" and raw.lower() == "rem"):
                    comment = True
                    break
                if continued and m.end() == len(line):
                    if raw == "_":
                        break
                    continued = False
                if not tokens and kind == "number" and raw.isdecimal():
                    kind = "label"
                if kind == "bracket":
                    token = Token("word", raw[1:].removesuffix("]"), n, True)
                elif kind == "string":
                    if raw.count('"') % 2:
                        errors.append((n, "Unclosed string"))
                    token = Token(kind, raw[1:].removesuffix('"').replace('""', '"'), n)
                else:
                    token = Token(kind, m["word"] or raw, n)
                tokens.append(token)
                start = _key(token) in (":", "then", "else")
        if not continued:
            if tokens:
                yield tokens
            tokens = []
            start = True
            comment = False
    if tokens:
        yield tokens


def _statements(tokens):
    label = (
        len(tokens) > 1
        and tokens[0].kind == "word"
        and _key(tokens[1]) == ":"
        and _key(tokens[0]) not in _KEYWORDS
    )
    part = []
    inline = False
    first = 0
    if label or tokens[0].kind == "label":
        yield Statement(tokens[0].line, [Token("label", tokens[0].text.lower(), tokens[0].line)])
        first = 2 if label else 1
    for t in tokens[first:]:
        key = _key(t)
        if key == ":" or (key == "else" and (inline or not part)):
            if part:
                yield Statement(part[0].line, part)
                part = []
            if key == "else":
                yield Statement(t.line, [t])
            continue
        if not part:
            starts_if = key in ("if", "elseif")
        part.append(t)
        if key == "then" and starts_if:
            inline = True
            yield Statement(part[0].line, part)
            part = []
    if part:
        yield Statement(part[0].line, part)


def _groups(tokens):
    depth = 0
    begin = 0
    for i, t in enumerate(tokens):
        key = _key(t)
        if key == "(":
            depth += 1
        elif key == ")":
            depth = max(0, depth - 1)
        elif not depth and key == ",":
            yield tokens[begin:i]
            begin = i + 1
    yield tokens[begin:]


def _type(tokens):
    keys = list(map(_key, tokens))
    for i, key in enumerate(keys):
        if key == "=":
            break
        if key == "as":
            j = i + 1
            if keys[j : j + 1] == ["new"]:
                j += 1
            end = j
            while end < len(tokens) and (tokens[end].kind == "word" or keys[end] == "."):
                end += 1
            return "".join(t.text for t in tokens[j:end]) or None
    return None


def _procedure(tokens, kind, visibility):
    params = []
    depth = 0
    end = 1
    if len(tokens) > 1 and _key(tokens[1]) == "(":
        end = len(tokens)
        for i in range(1, len(tokens)):
            key = _key(tokens[i])
            depth += (key == "(") - (key == ")")
            if depth == 0:
                end = i + 1
                break
        for group in _groups(tokens[2 : end - 1]):
            mods = set()
            for i, t in enumerate(group):
                key = _key(t)
                if key not in ("optional", "byref", "byval", "paramarray"):
                    params.append(
                        Param(
                            t.text,
                            _type(group[i:]),
                            "optional" in mods,
                            "byval" not in mods,
                            "paramarray" in mods,
                            [_key(x) for x in group[i + 1 : i + 2]] == ["("],
                        )
                    )
                    break
                mods.add(key)
    line = tokens[0].line
    return Procedure(tokens[0].text, kind, visibility, params, _type(tokens[end:]), line, line)


def _module_item(result, tokens, visibility, line):
    keys = list(map(_key, tokens))
    if not keys:
        return
    if keys[0] == "implements":
        result.implements.append("".join(t.text for t in tokens[1:]))
    elif keys[0] == "declare":
        i = 3 if keys[1:2] == ["ptrsafe"] else 2
        if keys[i + 1 : i + 2] == ["lib"] and len(tokens) > i + 2:
            alias = tokens[i + 4].text if len(tokens) > i + 4 and keys[i + 3] == "alias" else None
            result.declares.append(
                Declare(tokens[i].text, tokens[i + 2].text, alias, visibility or "public", line)
            )
    elif keys[0] == "const":
        for group in _groups(tokens[1:]):
            expr = list(map(_key, group))
            if "=" not in expr or not group:
                continue
            parts = group[expr.index("=") + 1 :]
            value = None
            if len(parts) % 2 and all(
                t.kind == "string" or _key(t) in TEXT_CONSTANTS if i % 2 == 0 else _key(t) in ("&", "+")
                for i, t in enumerate(parts)
            ):
                value = "".join(TEXT_CONSTANTS.get(_key(t), t.text) for t in parts[::2])
            result.constants.append(Constant(group[0].text, value, visibility or "private", line))
    elif keys[0] == "dim" or visibility:
        for group in _groups(tokens[int(keys[0] == "dim") :]):
            events = bool(group and _key(group[0]) == "withevents")
            if len(group) > events and group[events].kind == "word":
                result.variables.append(
                    Variable(
                        group[events].text,
                        _type(group),
                        events,
                        any(_key(t) == "new" for t in group),
                        visibility or "private",
                        line,
                        [_key(t) for t in group[events + 1 : events + 2]] == ["("],
                    )
                )


def parse(text: str, suffix: str) -> VbFile:
    """Read declarations and keep statements from every conditional branch."""
    result = VbFile(None, {".frm": "form", ".cls": "class"}.get(suffix.lower(), "module"), None)
    code = _CODE_BEHIND.search(text)
    if code:  # Access `SaveAsText`: the form's layout, then its code
        result.kind = "form"
        result.form_type = "Access.Report" if _ACCESS_REPORT.search(text, 0, code.start()) else "Access.Form"
        text = "\n" * len(_LINE_END.findall(text, 0, code.end())) + text[code.end():]
    blocks = []
    skip = None
    proc = None
    proc_name = ""
    branch = False
    last = 0
    for row in _lines(text, result.errors):
        last = row[-1].line
        first = _key(row[0])
        if blocks or (not proc and first == "begin" and result.kind != "module"):
            if first in ("begin", "beginproperty"):
                if first == "begin" and len(row) >= 3 and result.kind == "form":
                    typ = "".join(t.text for t in row[1:-1])
                    if blocks:
                        result.controls.append(Control(typ, row[-1].text, row[0].line))
                    else:
                        result.form_type = typ
                blocks.append((first, row[0].line))
            elif first in ("end", "endproperty"):
                blocks.pop()
            continue
        if first == "#":
            if proc and len(row) > 1 and _key(row[1]) in ("if", "else", "elseif", "end"):
                proc.statements.append(Statement(row[0].line, [Token("directive", _key(row[1]), row[0].line)], row[0].line))
            if len(row) > 1 and _key(row[1]) in ("else", "elseif"):
                branch = True
            elif len(row) > 1 and _key(row[1]) == "end":
                branch = False
            continue
        for stmt in _statements(row):
            ts = stmt.tokens
            keys = list(map(_key, ts))
            line = stmt.line
            stmt.row = row[0].line
            if skip:
                if keys[:2] == ["end", skip[0]]:
                    skip = None
                    continue
                if not _starts_procedure(keys):
                    continue
                # Without this, an unclosed block would hide every procedure after it.
                result.errors.append((skip[1], "Missing End " + skip[0].title()))
                skip = None
            if keys[0] == "attribute":
                if keys[2:3] == ["="] and len(ts) > 3:
                    result.attributes[keys[1]] = ts[3].text
                    if keys[1] == "vb_name":
                        result.name = ts[3].text
                elif keys[2:5] == [".", "vb_usermemid", "="] and [t.text for t in ts[5:]] == ["0"]:
                    result.default_member = ts[1].text
                continue
            if keys[:2] in (["end", "sub"], ["end", "function"], ["end", "property"]):
                if proc and keys[1] == _closing(proc):
                    proc.end_line = line
                    proc = None
                else:
                    result.errors.append((line, "Stray End " + keys[1].title()))
                continue
            vis = ""
            i = 0
            if keys[0] in ("global", "public", "private", "friend"):
                vis = "public" if keys[0] == "global" else keys[0]
                i += 1
            if keys[i : i + 1] == ["static"]:
                i += 1
            if i >= len(keys):
                if proc:
                    proc.statements.append(stmt)
                continue
            kind = keys[i]
            if kind == "property" and i + 1 < len(keys):
                i += 1
                kind = keys[i]
            if (
                (
                    kind in ("sub", "function")
                    or (i and keys[i - 1] == "property" and kind in ("get", "let", "set"))
                )
                and i + 1 < len(ts)
                and ts[i + 1].kind == "word"
            ):
                new = _procedure(ts[i + 1 :], kind, vis or "public")
                new.line = line
                if proc:
                    if branch and new.kind == proc.kind and new.name.lower() == proc_name:
                        branch = False
                        continue
                    _missing(result, proc, line)
                proc = new
                proc_name = new.name.lower()
                branch = False
                result.procedures.append(proc)
            elif proc:
                proc.statements.append(stmt)
            elif kind in ("type", "enum"):
                skip = (kind, line)
                if kind == "type" and len(ts) > i + 1:
                    result.types.append(ts[i + 1].text)
            elif kind != "event":
                _module_item(result, ts[i:], vis, line)
    if proc:
        _missing(result, proc, last)
    if skip:
        result.errors.append((skip[1], "Missing End " + skip[0].title()))
    for block, line in blocks:
        result.errors.append(
            (line, "Unclosed " + ("Begin" if block == "begin" else "BeginProperty"))
        )
    return result


def _starts_procedure(keys):
    """`Sub Name`, not a `Type` field or `Enum` member that is called `Sub`."""
    i = 0
    while keys[i : i + 1] and keys[i] in ("public", "private", "friend", "global", "static"):
        i += 1
    if keys[i : i + 1] == ["property"]:
        i += 1
    return keys[i : i + 1] in (["sub"], ["function"], ["get"], ["let"], ["set"]) and keys[i + 1 : i + 2] not in (
        [], ["as"], ["="], ["("],
    )


def _closing(proc):
    return proc.kind if proc.kind in ("sub", "function") else "property"


def _missing(result, proc, last):
    proc.end_line = last
    result.errors.append((proc.line, "Missing End " + _closing(proc).title()))
