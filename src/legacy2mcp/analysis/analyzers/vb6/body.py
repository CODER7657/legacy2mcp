"""What one VB6 or VBA procedure does: its calls and side effects."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, replace

from legacy2mcp.analysis.analyzers.common import sql_code, sql_effect
from legacy2mcp.analysis.analyzers.vb6 import api
from legacy2mcp.analysis.analyzers.vb6.project import (
    ACCESS_NAME,
    CONDITIONS,
    LEADING_WORDS,
    MAX_NAMESAKES,
    Proc,
    Project,
    Vb6Unit,
    filled_by,
    key_of,
    matching,
    split_arguments,
)
from legacy2mcp.analysis.analyzers.vb6.syntax import TEXT_CONSTANTS, Statement, Token
from legacy2mcp.analysis.analyzers.vb6.values import GAP, MAX_TEXT, WRITE_WORD, Values, union
from legacy2mcp.analysis.model import SideEffect

_MAX_NESTING = 40
_MAX_READINGS = 4  # of a procedure with loops or jumps, until its texts settle
_MAX_KEY = 200
_URL_HOST = re.compile(r"(https?://[a-z0-9.-]+(?::\d+)?)(?:[/?#]|$)", re.I)
_NOT_A_NAME = frozenset(
    "and or not xor eqv imp mod is like to as new true false nothing null empty then step byval byref typeof in addressof"
    " each output input append binary random read write lock shared access do sub function property while until".split()
)
_IGNORED = frozenset(
    "exit goto gosub return next wend resume option end stop beep close reset get seek lock unlock width erase attribute deftype defint defstr"
    " deflng defbool defdbl defvar defobj implements event declare type enum version object".split()
)
_READING_METHODS = frozenset(("get", "head", "options"))


@dataclass
class _Segment:
    name: str
    line: int
    separator: str = ""  # "", "." or "!"
    args: list[tuple[int, int]] | None = None
    bracketed: bool = False
    written: str = ""


@dataclass
class _Late:
    """An effect whose text is known once the whole procedure was read."""

    effect: SideEffect
    key: str
    kind: str


@dataclass
class _Result:
    """What a chain of names gives: the tag of its object and how it is written."""

    tag: str | None = None
    key: str = ""
    content: bool = False  # assigning to it changes a cell or a field


class Body:
    """Reads one procedure twice: first what its variables can hold, then what it does."""

    def __init__(self, project: Project, proc: Proc):
        self.project = project
        self.proc = proc
        self.unit = proc.unit
        self.effects: dict[tuple, SideEffect] = {}
        self.calls: dict[str, int] = {}
        self.late: list[_Late] = []
        self.recording = False
        self.locals: dict[str, str | None] = {}
        self.arrays: set[str] = set()
        self.objects: set[str] = set()  # declared `As Object`: `x = 5` then sets the object's default member
        self.constants: dict[str, list[str | None]] = {}
        self.kept: set[str] = set()  # Static variables and parameters: set before the procedure starts
        self.guessed: dict[str, str] = {}
        self.one_of: set[str] = set()  # objects of a `With` that are one of several under their name
        # names a plain value was given to, declared or not
        self.assigned: set[str] = set()
        self.in_memory: set[str] = set()
        self.backed: set[str] = set()
        self.values = Values(self._is_outside)
        self._told_at = -1
        self._told_names: dict[str, list[str]] = {}
        self.line_row = -1  # where the `If` on one line that is open now begins
        self.members: dict[str, str] | None = None
        self.statements = [s for part in proc.parts for s in part.statements]
        for part in proc.parts:
            for param in part.params:
                name = param.name.lower()
                self.locals[name] = project.tag(param.type)
                if (param.type or "").lower() == "object":
                    self.objects.add(name)
                self.kept.add(name)
                if param.is_array or param.param_array:
                    self.arrays.add(name)
            if part.kind in ("function", "get"):
                self.locals[part.name.lower()] = project.tag(part.returns)
        self.targets = self._jump_targets()
        self._declare_locals()

    # -- reading the procedure ------------------------------------------------

    def run(self) -> None:
        self._walk()
        before = self.values.summary()
        changed = [name for _, name in before]
        for _ in range(_MAX_READINGS):
            if not changed:
                break
            self._walk()
            after = self.values.summary()
            changed = [key[1] for key, outline in after.items() if outline != before.get(key)]
            before = after
        self.values.give_up(changed)
        self.recording = True
        self._walk()
        for late in self.late:
            self._finish(late)
        errors = self.unit.file.errors
        if errors:
            self._add("unresolved", "unknown", "code that could not be parsed", errors[0][0], verb="parse error")
        function = self.proc.function
        function.side_effects = sorted(self.effects.values(), key=lambda e: (e.line, e.kind, e.call))
        function.call_sites = dict(sorted(self.calls.items()))
        function.calls = sorted(self.calls)

    def _declare_locals(self) -> None:
        for statement in self.statements:
            tokens = statement.tokens
            keys = [key_of(t) for t in tokens]
            if keys[0] not in ("dim", "static", "redim", "const"):
                continue
            start = 2 if keys[1:2] == ["preserve"] else 1
            match = matching(tokens)
            for begin, end in split_arguments(tokens, start, len(tokens), match):
                if begin >= end or tokens[begin].kind != "word":
                    continue
                name = keys[begin]
                if keys[0] == "const":
                    equals = next((i for i in range(begin, end) if keys[i] == "="), end)
                    texts = [t for t in tokens[equals + 1:end] if key_of(t) not in ("&", "+")]
                    known = texts and all(t.kind == "string" or key_of(t) in TEXT_CONSTANTS for t in texts)
                    text = "".join(TEXT_CONSTANTS.get(key_of(t), t.text) for t in texts)
                    self.constants.setdefault(name, []).append(text if known else None)
                    self.locals.setdefault(name, "value")
                    continue
                if keys[begin + 1:begin + 2] == ["("]:
                    self.arrays.add(name)
                if keys[0] == "static":
                    self.kept.add(name)
                declared = None
                if "as" in keys[begin:end]:
                    i = keys.index("as", begin) + 1
                    i += keys[i:i + 1] == ["new"]
                    declared = "".join(t.text for t in tokens[i:end] if t.kind == "word" or t.text == ".")
                    if keys[i - 1:i] == ["new"]:
                        self.guessed.setdefault(name, "")
                if declared or name not in self.locals:
                    self.locals[name] = self.project.tag(declared)
                if (declared or "").lower() == "object":
                    self.objects.add(name)

    def _is_outside(self, name: str) -> bool:
        """Whether a name can have a value this procedure didn't give it."""
        return "." in name or name in self.kept or name not in self.locals and name not in self.arrays

    def _jump_targets(self) -> set[str]:
        targets: set[str] = set()
        for statement in self.statements:
            keys = [t.text.lower() for t in statement.tokens]
            for word in ("goto", "gosub", "resume"):
                if word in keys and statement.tokens[0].kind == "word" and keys[0] in ("goto", "gosub", "resume", "on", "if"):
                    targets.update(k for k in keys[keys.index(word) + 1:] if k not in (",", "next", "0"))
        return targets

    def _walk(self) -> None:
        values = self.values
        values.restart()
        values.follow_jumps(len(self.targets))
        values.after_label = False
        self.withs: list[_Result] = []
        resumes = any(key_of(s.tokens[0]) == "resume" for s in self.statements)
        for index, statement in enumerate(self.statements):
            values.next_statement()
            tokens = statement.tokens
            first = key_of(tokens[0])
            second = key_of(tokens[1]) if len(tokens) > 1 else ""
            if values.in_block("line") and statement.row != self.line_row:
                values.close("line")
            if tokens[0].kind == "directive":  # `#If Win64 Then`: only one of the parts is compiled
                word = tokens[0].text
                if word == "if":
                    values.open("#if")
                elif word == "end":
                    values.close("#if")
                else:
                    values.branch(("#if",), last=word == "else")
                continue
            if tokens[0].kind == "label":
                if tokens[0].text in self.targets:
                    values.jump_target()
                    values.after_label = resumes
                continue
            following = self.statements[index + 1] if index + 1 < len(self.statements) else None
            one_line = first == "if" and following is not None and following.row == statement.row
            if one_line and values.in_block("line"):
                values.not_complete()
                self._statement(statement)
            elif one_line:
                self._statement(statement)
                values.open("line")
                self.line_row = statement.row
            elif first in ("if", "select") and (first == "if" or second == "case"):
                self._statement(statement)
                values.open(first)
            elif first in ("do", "while", "for"):
                values.open("loop")
                self._statement(statement)
            elif first in ("else", "elseif") and second != "=":
                values.branch(("if", "line"), last=first == "else")
                self._statement(statement)
            elif first == "case":
                values.branch(("select",), last=second == "else")
                self._statement(statement)
            elif first in ("loop", "wend", "next") and second != "=":
                self._statement(statement)
                values.close("loop")
            elif first == "end" and second in ("if", "select"):
                values.close(second)
            else:
                self._statement(statement)
                if first == "gosub":
                    values.jump_target()

    def _statement(self, statement: Statement) -> None:
        self.tokens = tokens = statement.tokens
        self.match = matching(tokens)
        self.nesting = 0
        end = len(tokens)
        i = 0
        while i < end and key_of(tokens[i]) in LEADING_WORDS and key_of(tokens[i + 1] if i + 1 < end else None) != "=":
            i += 1
        if i >= end:
            return
        first = key_of(tokens[i])
        line = tokens[i].line
        for name in filled_by([key_of(t) for t in tokens[i:]], {k - i: v - i for k, v in self.match.items()} if i else self.match):
            self.values.store(name, [GAP])
            self.values.forget_object(name)
        if i and key_of(tokens[i - 1]) in CONDITIONS:
            self._scan(i, end)
        elif first == "for" and i + 1 < end:
            self._for(i + 1, end)
        elif first in ("dim", "static", "redim", "const"):
            for begin, stop in self.match.items():  # the sizes of arrays, not the names of types
                self._scan(begin + 1, stop)
            self._new_objects(i, end, line)
        elif first == "on":
            self._scan(i + 1, end)
        elif first == "with":
            result, after = self._chain(i + 1, end, "read")
            self.withs.append(result)
            if any(key_of(t) == "(" for t in tokens[i + 1:after]):
                self.one_of.add(result.key)
            if not result.key:  # an object without a name of its own
                result.key = f"with {line}"
            if key_of(tokens[i + 1] if i + 1 < end else None) == "new":
                self.withs[-1] = _Result(self._created(i + 2, end, line), f"with {line}")
        elif first == "end" and end > i + 1:
            if key_of(tokens[i + 1]) == "with" and self.withs:
                self.withs.pop()
        elif first == "open" and any(key_of(t) == "as" for t in tokens) and key_of(tokens[i + 1] if i + 1 < end else None) != "=":
            self._open_file(i + 1, end, line)
        elif first in ("print", "write", "put") and key_of(tokens[i + 1] if i + 1 < end else None) == "#" or (
            first == "put" and end > i + 1 and key_of(tokens[i + 1]) not in ("=", "(")
        ):
            self._scan(i + 2, end)
            self._add("file", "write", first.title() + " #", line)
        elif first in ("line", "input") and any(key_of(t) == "#" for t in tokens[i + 1:i + 3]):
            self._scan(i + 1, end)
            self._add("file", "read", "Input #", line)
        elif first == "name" and any(key_of(t) == "as" for t in tokens[i + 1:]) and key_of(tokens[i + 1]) != "=":
            self._scan(i + 1, end)
            self._add("file", "write", "Name", line)
        elif first == "raiseevent" and end > i + 1:
            self._raise_event(tokens[i + 1])
            self._scan(i + 2, end)
            for i in range(i + 2, end):
                self.values.forget(key_of(tokens[i]))
        elif first in ("load", "unload") and end > i + 1 and key_of(tokens[i + 1]) not in ("=", "(", "."):
            name = key_of(tokens[i + 1])
            tag = self._own_tag() if name == "me" else self._variable_tag(name) or ""
            self._form_events(tag[6:] if tag.startswith("class:") else name, first, line)
            self._scan(i + 1, end)
        elif first in ("set", "lset", "rset") and key_of(tokens[i + 1] if i + 1 < end else None) != "=":
            self._assign_or_call(i + 1, end, "set" if first == "set" else "let")
        elif first in _IGNORED and self._lookup(first) is None and key_of(tokens[i + 1] if i + 1 < end else None) != "=":
            self._scan(i + 1, end)
        else:
            self._assign_or_call(i, end, "let")

    def _for(self, i: int, end: int) -> None:
        if key_of(self.tokens[i]) == "each" and i + 1 < end:
            variable = key_of(self.tokens[i + 1])
            result, _ = self._chain(i + 3, end, "read")
            if result.key and self.values.is_object(result.key):  # the elements include what was added to it
                self.values.replace_object(variable)
                self.values.same_object(variable, result.key)
            if result.tag and result.tag != "value":
                self._set_type(variable, {"store": "unknown", "forms": "form"}.get(result.tag, result.tag))
            return
        self._scan(i, end)

    def _assign_or_call(self, i: int, end: int, how: str) -> None:
        """`target = value` or a call written as a statement."""
        tokens = self.tokens
        if i >= end:  # `Set` and nothing after it
            self._add("unresolved", "unknown", "code that could not be parsed", tokens[0].line, verb="parse error")
            return
        if key_of(tokens[i]) not in (".", "!") and tokens[i].kind != "word":
            self._scan(i, end)
            return
        segments, after = self._segments(i, end)
        if not segments:
            self._scan(i, end)
            return
        if after < end and key_of(tokens[after]) == "=" and tokens[after].kind == "op":
            self._assign(segments, tokens[i], after + 1, end, how)
            return
        if after < end:  # `conn.Execute sql, n` or `Kill (path) & ".bak"`: the arguments have no brackets
            last = segments[-1]
            start = after
            if last.args is not None:
                start = self._name_position(last, i) + 1
            last.args = split_arguments(tokens, start, end, self.match)
        self._resolve(segments, "call")

    def _name_position(self, segment: _Segment, start: int) -> int:
        """Where the name of the last segment is: just before its opening bracket."""
        begin = segment.args[0][0] if segment.args else start
        return begin - 2

    def _assign(self, segments: list[_Segment], first: Token, start: int, end: int, how: str) -> None:
        target = segments[0].name
        plain = len(segments) == 1 and segments[0].separator == "" and segments[0].args is None
        # `queries(1) = sql` or `.CommandText = sql` in `With commands(1)` leaves the others as they are
        one_of_many = any(s.args is not None for s in segments) or bool(
            segments[0].separator and self.withs and self.withs[-1].key in self.one_of
        )
        if how == "set":
            tag = self._created(start + 1, end, first.line) if key_of(self.tokens[start] if start < end else None) == "new" else None
            value = _Result(tag)
            if tag is None:
                value, after = self._chain(start, end, "read")
                self._scan(after, end)
            key = target if plain else self._written(segments)
            if not one_of_many:
                self.values.replace_object(key)
            if value.key not in self.in_memory:
                self.backed.add(key)  # from here on it can be another object, with a table behind it
            if value.key:
                self._copy(value.key, key, one_of_many)
                if not _NEW_OBJECT.match(value.key.rpartition(".")[2]):
                    self.values.same_object(key, value.key)
            if plain:
                self._set_type(target, value.tag)
                if value.tag or not self._property(segments, "set"):
                    return
            if not plain:
                self._resolve(segments, "set")
            return
        self._scan(start, end)
        texts = self._texts(start, end)
        if plain:
            self._keep(target, texts, False)
            self._assign_plain(segments, first)
            return
        if len(segments) == 1 and not segments[0].separator and self._lookup(target) == "procedure":
            self._write_returned(segments)
        key = self._written(segments)
        if texts != [GAP] or key in self.values.every or segments[-1].name in ("commandtext", "sql", "source", "recordsource"):
            self._keep(key, texts, one_of_many)
        self._resolve(segments, "let")
        if segments[-1].name == "onaction" and texts:
            for text in texts:
                self._add_handler(text)

    def _assign_plain(self, segments: list[_Segment], first: Token) -> None:
        """`name = value`: a variable, a property, or the default member of an object."""
        target, line = segments[0].name, first.line
        self.assigned.add(target)
        declared = self._lookup(target)
        if declared == "variable":
            tag = self._declared_tag(target)
            if target in self.objects or target not in self.locals and target in self.unit.objects:
                tag = tag or self.guessed.get(target)
                if tag == "office":  # only a cell has a default member to set
                    tag = "range"
                if tag in (None, "unknown"):  # it can be a cell or a field
                    self._add("unresolved", "unknown", first.text, line)
            if tag == "field":
                self._record_write(first.text, line, "update", target)
            elif tag == "range":
                self._add("file", "write", first.text, line, detail="document contents")
            elif tag and tag.startswith("class:"):
                self._default_member(tag, segments[0], "let")
        elif self._property(segments, "let"):
            return
        elif declared == "procedure":
            self._write_returned(segments)
        elif declared is None:
            if target in ("activecell", "selection", "cells") or first.bracketed:
                self._add("file", "write", f"[{first.text}]" if first.bracketed else first.text, line, detail="document contents")
            elif target in ("date", "time"):
                self._add("process", "write", first.text, line, detail="the system clock")

    def _write_returned(self, segments: list[_Segment]) -> None:
        """`Target = 5` or `Target() = 5`: the default member of the cell or field that the function `Target` gives."""
        if self._find(segments[0].name, _KINDS["let"]):
            return  # a property, which `_resolve` calls
        for proc in self._find(segments[0].name, _KINDS["read"]):
            self._call(proc, segments[0].line)
            tag = self.project.tag(proc.parts[0].returns)
            if tag in ("range", "field"):
                self._write_content(segments, _Result(tag, segments[0].name))
            elif proc.parts[0].kind in ("function", "get"):
                self._add("unresolved", "unknown", segments[0].written, segments[0].line)

    # -- texts ----------------------------------------------------------------

    def _keep(self, key: str, texts: list[str], one_of_many: bool) -> None:
        """Remember what was assigned to a name."""
        head = key.partition(".")[0]
        own = head in self.locals or head in self.arrays or head in self.unit.fields
        if one_of_many or not own and self.project.global_owners.get(head, 0) > 1:
            self.values.add(key, texts, complete=key in self.arrays)
        else:
            self.values.store(key, texts)

    def _copy(self, source: str, target: str, one_of_many: bool) -> None:
        for suffix in ("", ".commandtext", ".sql", ".source", ".method", ".url"):
            texts = self.values.known(source + suffix)
            if texts:
                self._keep(target + suffix, texts, one_of_many)
        for names in (self.in_memory, self.backed):
            if source in names:
                names.add(target)

    def _texts(self, start: int, end: int) -> list[str]:
        """The texts an expression can be, with `GAP` for each part that isn't known."""
        tokens = self.tokens
        while start < end and key_of(tokens[start]) == "(" and self.match.get(start) == end - 1:
            start, end = start + 1, end - 1
        parts: list[list[str]] = []
        known = False
        i = start
        while i < end:
            token = tokens[i]
            key = key_of(token)
            if key in ("&", "+"):
                i += 1
                continue
            if token.kind == "string":
                choices, i, known = [token.text], i + 1, True
            elif token.kind in ("number", "date"):
                choices, i = [token.text], i + 1
            elif token.kind == "word" and key not in _NOT_A_NAME:
                choices, i = self._operand(i, end)
                known = known or choices != [GAP]
            else:
                return [GAP]
            if i < end and key_of(tokens[i]) not in ("&", "+"):
                return [GAP]
            parts.append(choices)
        return self.values.join(parts) if known else [GAP]

    def _operand(self, i: int, end: int) -> tuple[list[str], int]:
        name = key_of(self.tokens[i])
        following = key_of(self.tokens[i + 1]) if i + 1 < end else ""
        builtin = self._lookup(name) is None
        if builtin and name in ("chr", "chrw") and following == "(" and self.match.get(i + 1) == i + 3:
            code = self.tokens[i + 2].text
            return [chr(int(code)) if code.isdecimal() and 9 <= int(code) < 127 else GAP], i + 4
        if following not in ("(", ".", "!"):
            return self.values.known(name) or self._constant(name), i + 1
        if builtin and following == "(" and i + 1 in self.match and name in api.TEXT_FUNCTIONS and self.nesting < _MAX_NESTING:
            close = self.match[i + 1]
            ranges = split_arguments(self.tokens, i + 2, close, self.match)
            self.nesting += 1
            texts = self._texts(*ranges[0])
            if name == "replace":
                texts = self._replaced(texts, ranges)
            elif any(WRITE_WORD.search(t) for r in ranges[1:] for t in self._texts(*r)):
                texts = [GAP]
            self.nesting -= 1
            return texts, close + 1
        segments, after = self._segments(i, end)
        return self.values.known(self._written(segments)) or [GAP], max(after, i + 1)

    def _replaced(self, texts: list[str], ranges: list[tuple[int, int]]) -> list[str]:
        """`Replace(sql, "@id", id)`, as far as its arguments are known."""
        if len(ranges) < 3 or any(key_of(self.tokens[b + 1]) == ":=" for b, e in ranges if b + 1 < e):
            return [GAP]
        olds, news = self._texts(*ranges[1]), self._texts(*ranges[2])
        if any(GAP in old for old in olds):
            return [GAP]
        if len(ranges) > 3 and ranges[3][0] < ranges[3][1] and [t.text for t in self.tokens[slice(*ranges[3])]] != ["1"]:
            return [GAP]  # it starts later in the text
        results = [[] if len(ranges) == 3 else texts]  # with a count or without case, not all may be replaced
        for old in olds:
            for new in news:
                for text in texts:
                    if len(text) + text.lower().count(old.lower() or "\0") * len(new) > MAX_TEXT:
                        return [GAP]
                    results.append([text.replace(old, new) if old else text])
                    if old and len(ranges) > 3:
                        results.append([re.sub(re.escape(old), lambda _, new=new: new, text, flags=re.I)])
        return union(*results)

    def _constant(self, name: str) -> list[str]:
        if name in TEXT_CONSTANTS and self._lookup(name) is None:
            return [TEXT_CONSTANTS[name]]
        if name in self.locals or name in self.arrays:
            found = self.constants.get(name)
        elif name in self.unit.constants:
            found = self.unit.constants[name]
        else:
            found = None if name in self.unit.fields else self.project.constants.get(name)
        return union(GAP if value is None else value for value in found) if found else [GAP]

    # -- names ----------------------------------------------------------------

    def _lookup(self, name: str) -> str | None:
        """How the project declares a name: "variable", "procedure", "ambiguous", "unit", or None."""
        if name in self.locals or name in self.arrays:
            return "variable"
        if self.unit.has(name):
            return "procedure"
        if name in self.unit.fields or name in self.unit.controls or name in self.unit.constants:
            return "variable"
        if name in self.unit.declares:
            return "declare"
        publics = self.project.publics_named(name, self.unit.path)
        if publics:
            return "procedure" if len({p.unit.path for p in publics}) <= MAX_NAMESAKES else "ambiguous"
        if name in self.project.declares:
            return "declare"
        if name in self.project.globals or name in self.project.constants:
            return "variable"
        if name in self.project.units:
            return "unit"
        return None

    def _declared_tag(self, name: str) -> str | None:
        if name in self.locals or name in self.arrays:
            return self.locals.get(name)
        if name in self.unit.fields:
            return self.unit.fields[name]
        tags = self.project.globals.get(name, set())
        return next(iter(tags)) if len(tags) == 1 else None

    def _variable_tag(self, name: str) -> str | None:
        guess = self.guessed.get(name)
        if name in self.locals or name in self.arrays:
            return self.locals.get(name) or guess
        if name in self.unit.fields:
            return self.unit.fields[name] or guess
        if name in self.unit.controls:
            return self.unit.controls[name]
        tags = self.project.globals.get(name, set())
        return (next(iter(tags)) if len(tags) == 1 else None) or guess

    def _set_type(self, name: str, tag: str | None) -> None:
        """Remember what an untyped variable was set to; two different kinds make it unknown."""
        if tag in (None, "reported", "value"):  # a call on it later is one more thing to review
            return
        if self.guessed.setdefault(name, tag) != tag and self.guessed[name]:
            self.guessed[name] = "unknown"
        elif not self.guessed[name]:
            self.guessed[name] = tag
        if name not in self.locals and self.unit.fields.get(name, "") is None:
            self.unit.fields[name] = tag

    def _find(self, name: str, kinds: Iterable[str]) -> list[Proc]:
        """A procedure called without a module: this module's own, else the public ones nearby."""
        own = self.unit.find(name, kinds)
        if own is not None:
            return [own]
        found = [p for p in self.project.publics_named(name, self.unit.path) if p.parts[0].kind in kinds]
        return found if len({p.unit.path for p in found}) <= MAX_NAMESAKES else []

    # -- chains ---------------------------------------------------------------

    def _scan(self, start: int, end: int) -> None:
        """Every call inside an expression."""
        i = start
        while i < end:
            token = self.tokens[i]
            key = key_of(token)
            if key == "new" and i + 1 < end:
                self._created(i + 1, end, token.line)
                i += 2
                while i + 1 < end and key_of(self.tokens[i]) == ".":
                    i += 2
            elif key == "addressof" and i + 1 < end:
                names, i = self._segments(i + 1, end)
                for proc in self._named(".".join(s.name for s in names)):
                    self._call(proc, token.line)
            elif (token.kind == "word" and key not in _NOT_A_NAME) or (
                key in (".", "!") and i + 1 < end and self.tokens[i + 1].kind == "word"
            ):
                if i + 1 < end and key_of(self.tokens[i + 1]) == ":=":
                    i += 2
                    continue
                _, i = self._chain(i, end, "read")
            else:
                i += 1

    def _chain(self, start: int, end: int, how: str) -> tuple[_Result, int]:
        close = self.match.get(start, end) if start < end else end
        if close < end and self.nesting < _MAX_NESTING:  # `With (Orders)`
            self.nesting += 1
            result, after = self._chain(start + 1, close, how)
            self._scan(after, close)
            self.nesting -= 1
            return result, close + 1
        segments, after = self._segments(start, end)
        if not segments:
            return _Result(), max(after, min(start + 1, end))
        return self._resolve(segments, how), after

    def _segments(self, start: int, end: int) -> tuple[list[_Segment], int]:
        tokens = self.tokens
        segments: list[_Segment] = []
        i = start
        separator = ""
        if i < end and key_of(tokens[i]) in (".", "!") and tokens[i].kind == "op":
            separator = tokens[i].text
            i += 1
        while i < end and tokens[i].kind == "word":
            segment = _Segment(tokens[i].text.lower(), tokens[i].line, separator, bracketed=tokens[i].bracketed, written=tokens[i].text)
            segments.append(segment)
            i += 1
            while i < end and key_of(tokens[i]) == "(" and i in self.match and self.match[i] < end:
                if segment.args is not None:  # `rs.Fields(0)(1)`: the default member of the result
                    segment = _Segment("item", tokens[i].line, ".", written="Item")
                    segments.append(segment)
                segment.args = split_arguments(tokens, i + 1, self.match[i], self.match)
                i = self.match[i] + 1
            if i + 1 < end and tokens[i].kind == "op" and tokens[i].text in (".", "!") and tokens[i + 1].kind == "word":
                separator = tokens[i].text
                i += 1
            else:
                break
        return segments, i

    def _written(self, segments: list[_Segment]) -> str:
        """The chain without arguments, as the key of what is known about its object."""
        # `queries.Item(1)` is `queries(1)`
        names = [s.name for i, s in enumerate(segments[:_MAX_NESTING]) if not i or s.name not in ("item", "items")]
        if segments[0].separator:
            owner = self.withs[-1].key if self.withs else "?"
            names = [owner, *names] if owner != "me" else names
        elif names[0] == "me" and len(names) > 1:
            names = names[1:]
        if len(names) > 1 and not segments[0].separator:
            names[:2] = [self._module_key(names[0], names[1])]
        return ".".join(names)[:_MAX_KEY]

    def _module_key(self, module: str, name: str) -> str:
        """`Orders.sql` is the `sql` that is declared in the module `Orders`, unless another `sql` is nearer."""
        if module not in self.project.units or self._lookup(module) != "unit":
            return f"{module}.{name}"
        units = self.project.units_named(module, self.unit.path)
        if not any(name in unit.fields for unit in units) or name in self.locals or name in self.arrays:
            return f"{module}.{name}"
        return name if self.unit in units or name not in self.unit.fields else f"{module}.{name}"

    def _shown(self, segments: list[_Segment], upto: int) -> str:
        shown = segments[max(0, upto - 5): upto + 1]
        return "".join(s.separator + (s.written or s.name) for s in shown).lstrip(".!")[:_MAX_KEY]

    def _arguments(self, segment: _Segment) -> None:
        if segment.args is None:
            return
        if self.nesting >= _MAX_NESTING:
            self._add("unresolved", "unknown", "a deeply nested expression", segment.line)
            return
        self.nesting += 1
        for begin, stop in segment.args:
            self._scan(begin, stop)
        self.nesting -= 1

    def _resolve(self, segments: list[_Segment], how: str) -> _Result:
        """Follow a chain from its first name. `how` is what happens to its end:
        "read", "call" (a statement of its own), "let" or "set" (assigned to)."""
        for segment in segments:
            self._arguments(segment)
        if segments[0].separator:
            result = _Result(self.withs[-1].tag, self.withs[-1].key) if self.withs else _Result("unknown")
            index = 0
        else:
            result, index = self._head(segments, how)  # may drop a leading `Me` or `VBA`
        last = len(segments) - 1
        while index <= last:
            result = self._member(segments, index, result, how if index == last else "read")
            index += 1
        if how in ("let", "set") and result.content:
            self._write_content(segments, result)
        return result

    def _head(self, segments: list[_Segment], how: str) -> tuple[_Result, int]:
        """The first name of a chain, and the index of the segment to go on with."""
        head = segments[0]
        name = head.name
        alone = len(segments) == 1
        use = how if alone else "read"
        if head.bracketed and alone and how == "read" and self._lookup(name) is None:
            return _Result(), 1  # `[A1]` or a field in a query expression
        if name == "me":
            if alone:
                return _Result(self._own_tag(), "me"), 1
            own = segments[1]
            if own.separator == "!" and self.unit.is_form:
                return self._form_field(segments, how), len(segments)
            if self.unit.has(own.name) or own.name in self.unit.controls or own.name in self.unit.fields:
                own.separator = ""
                del segments[0]
                return self._head(segments, how)
            return _Result(self._own_tag(), "me"), 1
        if name in api.LIBRARY_PREFIXES and not alone and self._lookup(name) is None:
            del segments[0]
            segments[0].separator = ""
            return self._head(segments, how)
        declared = self._lookup(name)
        if declared == "variable":
            return self._variable(head, segments[1].name if not alone else "", use), 1
        if declared == "procedure":
            procs = self._find(name, _KINDS[use])
            for proc in procs:
                self._call(proc, head.line, head)
            if len({proc.unit.path for proc in procs}) > 1:
                self._unresolved(head, segments, 0)
            if procs:
                result = _Result(self.project.tag(procs[0].parts[0].returns), name)
                if head.args is not None and not procs[0].parts[0].params:
                    result = self._item(result, head, use)
                return result, 1
            if name not in api.GLOBALS:
                return _Result("unknown", name), 1
        if declared == "ambiguous" and not (use == "read" and name in api.GLOBALS):
            return self._unresolved(head, segments, 0), 1
        if declared == "declare":
            self._dll_call(head)
            return _Result("value"), 1
        if declared == "unit" and not alone:
            return self._module_member(segments, how)
        if name in api.GLOBALS:
            tag = api.GLOBALS[name]
            result = _Result(tag, name)
            if tag == "forms" and head.args:
                return self._open_form(self._argument(head.args, 0), name), 1
            if head.args is not None and tag == "office" or name in ("range", "cells", "activecell", "selection"):
                result.content = True
            return result, 1
        if not alone and name in ("createobject", "getobject"):
            return self._builtin(head, use), 1
        if head.args is not None and self.guessed.get(name):  # `Set rs = ...` without a `Dim`, then `rs("Total")`
            return self._variable(head, segments[1].name if not alone else "", use), 1
        if head.args is not None and use in ("let", "set") and name not in api.SAFE_FUNCTIONS:
            if name in self.assigned:  # `parts = Split(...)`, then `parts(1) = 5`
                return self._item(_Result(None, name), head, use), 1
            return _Result("unknown", name, content=True), 1  # `prices(1) = 5`: whatever it is, it isn't here
        if not alone:
            tag = self._used_as(name) if self.guessed.get(name) in (None, "", "unknown") else self.guessed[name]
            if tag is None and segments[1].name in api.MEMBER_TAGS:
                tag = api.MEMBER_TAGS[segments[1].name]
            if tag is None and self.unit.is_form and not self.unit.lists_controls and name not in self.guessed:
                # A UserForm or an Access form doesn't list its controls
                tag = None if segments[1].name in api.NOT_OF_A_CONTROL else "control"
            return _Result(tag or "unknown", name), 1
        return self._builtin(head, use), 1

    def _variable(self, head: _Segment, member: str, use: str) -> _Result:
        name = head.name
        tag = self._variable_tag(name)
        if tag in (None, "", "unknown"):
            tag = self._used_as(name) or tag or None
        if name in self.locals and name == self.proc.name.lower() and head.args is not None and name not in self.arrays:
            self._call(self.proc, head.line, head)  # a function that calls itself
        created = name in self.unit.created or name not in self.unit.fields and name in self.project.global_created
        if created and name not in self.locals and tag and tag.startswith("class:"):
            # `Private store As New Orders` creates it on first use
            self._lifecycle(tag[6:], head.line)
        if not member and use == "read" and head.args is None and tag and tag.startswith("class:"):
            self._default_member(tag, head, use)  # `MsgBox order`
        result = _Result(tag, name)
        is_array = name in self.arrays or name not in self.locals and (
            name in self.unit.arrays or name not in self.unit.fields and name in self.project.global_arrays
        )
        if head.args is not None and not is_array:
            result = self._item(result, head, use)
        return result

    def _open_form(self, names: list[str], collection: str) -> _Result:
        """`Forms("Orders")`: the module of that form, if its name is known and the file is there."""
        if len(names) == 1:
            for prefix in ("form_" if collection == "forms" else "report_", ""):
                if prefix + names[0].lower() in self.project.units:
                    return _Result("class:" + prefix + names[0].lower(), names[0].lower())
        return _Result("form", collection)

    def _own_tag(self) -> str:
        return f"class:{self.unit.name.lower()}"

    def _used_as(self, name: str) -> str | None:
        """What an object without a type is, going by a member that only one kind has."""
        if self.members is None:
            self.members = {}
            for statement in self.statements:
                tokens = statement.tokens
                for i in range(len(tokens) - 2):
                    if tokens[i].kind == "word" and tokens[i + 1].text == "." and tokens[i + 1].kind == "op":
                        tag = api.MEMBER_TAGS.get(key_of(tokens[i + 2]))
                        if tag and (i == 0 or key_of(tokens[i - 1]) not in (".", "!")):
                            self.members.setdefault(key_of(tokens[i]), tag)
        return self.members.get(name)

    def _item(self, result: _Result, segment: _Segment, how: str) -> _Result:
        """`rs("Total")`, `Sheets(1)`: the default member of an object."""
        tag = result.tag
        if tag == "rs":
            return _Result("field", result.key, content=True)
        if tag in ("office", "range", "properties", "environment", "field"):
            return _Result(tag, result.key, content=True)
        if tag == "store":
            return _Result("unknown", result.key)
        if tag and tag.startswith("class:") and self._default_member(tag, segment, how):
            return _Result("unknown", result.key)
        if tag in (None, "unknown"):
            # `r("Total") = 5`: an array has no text index, so `r` is an object
            text = any(self.tokens[b].kind == "string" for b, e in segment.args or [] if b < e)
            return _Result("unknown" if tag or text else None, result.key, content=bool(tag or text))
        return _Result(tag, result.key)

    def _default_member(self, tag: str, segment: _Segment, how: str) -> bool:
        """`order(1) = 5` where the class of `order` has a default property."""
        found = False
        for unit in self._units(tag):
            proc = unit.find((unit.file.default_member or "").lower(), _KINDS[how])
            if proc is not None:
                self._call(proc, segment.line, segment)
                found = True
        return found

    def _units(self, tag: str) -> list[Vb6Unit]:
        name = tag.partition(":")[2]
        return [self.unit] if name == self.unit.name.lower() else self.project.units_named(name, self.unit.path)

    def _module_member(self, segments: list[_Segment], how: str) -> tuple[_Result, int]:
        """`Module.Proc`, or a member of a form or class used by its own name."""
        head, member = segments[0], segments[1]
        if head.name in api.LIBRARY_PREFIXES and member.name in api.SAFE_FUNCTIONS:
            return _Result("value"), 2
        units = self.project.units_named(head.name, self.unit.path)
        if all(u.is_document for u in units):  # each workbook has its own `Sheet1`
            return _Result("office" if len(units) > 1 else f"class:{head.name}", head.name), 1
        if len(units) > MAX_NAMESAKES:
            return self._unresolved(member, segments, 1), 2
        if any(u.file.kind != "module" for u in units):
            return _Result(f"class:{head.name}", head.name), 1
        use = how if len(segments) == 2 else "read"
        result = None
        for unit in units:
            proc = unit.find(member.name, _KINDS[use])
            if proc is not None and proc.parts[0].visibility != "private":
                self._call(proc, member.line, member)
                result = result or _Result(self.project.tag(proc.parts[0].returns), member.name)
            elif member.name in unit.fields:
                found = _Result(unit.fields[member.name], self._module_key(head.name, member.name))
                if member.name in unit.created and (found.tag or "").startswith("class:"):
                    self._lifecycle((found.tag or "")[6:], member.line)
                indexed = member.args is not None and member.name not in unit.arrays
                result = result or (self._item(found, member, use) if indexed else found)
            elif member.name in unit.constants:
                result = result or _Result("value")
            elif member.name in unit.declares:
                self._dll_call(member, unit)
                result = result or _Result("value")
        if result is not None:
            if len(units) > 1:
                self._unresolved(member, segments, 1)
            return result, 2
        if how != "read" or member.args is not None or api.sounds_like_action(member.written):
            return self._unresolved(member, segments, 1), 2
        return _Result("unknown"), 2

    def _member(self, segments: list[_Segment], index: int, owner: _Result, how: str) -> _Result:
        segment = segments[index]
        name = segment.name
        if owner.tag == "range":
            owner = replace(owner, tag="office")
        tag = owner.tag
        key = f"{owner.key}.{name}"[:_MAX_KEY] if owner.key not in ("", "me") else name
        if name == "show":
            self._others_run()
        if tag and tag.startswith("class:"):
            return self._class_member(segments, index, owner, how)
        if tag == "reported":
            return owner
        if segment.separator == "!":
            if tag == "rs":
                return _Result("field", owner.key, content=True)
            if tag == "forms":
                return self._open_form([name], owner.key)
            if tag in ("ui", "control", "form", "memory"):
                return _Result("memory" if tag == "memory" else "control", key)
            if tag == "store":
                return _Result("unknown", key)
            if how in ("let", "set"):
                self._unresolved(segment, segments, index)
            return _Result(None, key)
        if name in ("currentdb", "docmd", "currentproject") and tag == "office":
            return _Result(api.GLOBALS[name], name)
        if tag == "office" and (name in api.DOMAIN_FUNCTIONS or name in api.OPAQUE_FUNCTIONS):
            return self._builtin(segment, how)
        if tag == "office" and name in ("run", "ontime"):
            self._run_procedure(segment, segments, index)
            return _Result(None, key)
        if tag == "office" and name == "onkey":
            for text in self._argument(segment.args or [], 1, "procedure"):
                self._add_handler(text)
        if tag == "mail" and name == "add" and index and segments[index - 1].name == "folders":
            self._add("file", "write", self._shown(segments, index), segment.line, detail="mail folder")
        if tag == "project":
            return _Result("conn" if name in ("connection", "accessconnection") else "memory", key)
        if tag == "forms":
            if name == "add":
                form = self._open_form(self._argument(segment.args or [], 0), owner.key)
                return form if form.tag != "form" else self._unresolved(segment, segments, index)
            return _Result("form", key)
        if tag in ("db", "tdf", "qdf") and name == "properties" and segment.args is not None:
            return _Result("properties", key, content=True)
        if tag in ("form", "control") and name not in api.SAFE_CONTROL_METHODS and self._form_method(segment, how):
            return _Result("unknown", key)
        if tag in (None, "unknown"):
            self._somebodys_member(segment, how)
        if tag == "store" and name == "add":  # `commands.Add cmd`: `commands(1)` is `cmd` from here on
            for variable, _ in self._variables_passed(segment):
                if variable:
                    self.values.same_object(owner.key, variable)
        if tag == "store" and name in ("item", "items"):
            return _Result("unknown", owner.key)
        if tag == "http" and name == "open":
            self.values.store(f"{owner.key}.method", self._argument(segment.args or [], 0, "bstrmethod", "method") or [GAP])
            self.values.store(f"{owner.key}.url", self._argument(segment.args or [], 1, "bstrurl", "url") or [GAP])
        if tag == "field" and name == "append":
            self.in_memory.add(owner.key)  # a recordset built from `Fields.Append` has no table behind it
        effect = api.EFFECTS.get(tag or "", {}).get(name)
        if effect is not None and (how in ("call", "read")) and not (how == "read" and name in ("sort", "filter") and segment.args is None):
            self._effect(effect, segments, index, owner)
        elif how in ("call", "read") and not self._is_known(owner.tag, segment, how):
            return self._unresolved(segment, segments, index)
        result = _Result(api.RESULTS.get((tag, name), tag if tag in api.CLOSED else None), key)
        if kind_of := (effect or ("",))[0]:
            if kind_of == "querydef" and self._argument(segment.args or [], 0, "name") in ([""], ["vbnullstring"]):
                self.in_memory.add(key)  # a query without a name isn't saved
        if tag == "rs" and name == "fields":
            result.key = owner.key
            result.content = segment.args is not None
        elif tag == "field":
            result = _Result("field" if name in ("item", "value") else "value", owner.key, content=name in ("item", "value"))
        elif tag == "office":
            ranged = segment.bracketed or name in api.RANGES and (segment.args is not None or name not in ("end", "offset", "resize"))
            result.content = name in api.CONTENT_PROPERTIES or ranged or name in ("item", "end") and segment.args is not None
            if name == "name" and how == "let" and index and segments[index - 1].name in api.SHEETS:
                result.content = True
            if name in ("customdocumentproperties", "builtindocumentproperties", "variables") and segment.args is not None:
                result.content = True
        elif tag in ("properties", "environment") and name in ("item", "value"):
            result.content = True
        elif tag in (None, "unknown"):
            result.tag = "office" if api.MEMBER_TAGS.get(name) == "office" else "unknown"
            result.content = name in ("value", "value2", "formula") or segment.bracketed  # `x.[A1] = 5`
            if how == "read" and segment.args is not None:
                for variable, _ in self._variables_passed(segment):
                    self.values.forget(variable)
        elif tag == "struct":
            result.tag = "unknown"
        if tag in ("control", "form") and result.tag is None:
            result.tag = "control"
        if how in ("let", "set"):
            self._let_member(tag, segment, segments, index, owner)
        if how == "read" and tag in (None, "unknown", "control", "form") and segment.args is None and result.tag is None:
            result.tag = "unknown"
        return result

    def _let_member(self, tag: str | None, segment: _Segment, segments: list[_Segment], index: int, owner: _Result) -> None:
        """Properties that save something as soon as they are set."""
        name, shown = segment.name, self._shown(segments, index)
        if name == "name" and tag in ("tdf", "qdf", "field"):
            self._add("db", "write", shown, segment.line, verb="rename")
        elif tag in ("tdf", "field") and name in ("defaultvalue", "validationrule", "required", "allowzerolength"):
            self._add("db", "write", shown, segment.line, verb="alter")
        elif name == "dirty" and tag in ("ui", "control", "form"):
            self._add("db", "write", shown, segment.line, verb="update")
        elif tag == "qdf" and name in ("sql", "connect"):
            self._record_write(shown, segment.line, "update", owner.key)
        elif tag == "path" and name in ("name", "attributes"):
            self._add("file", "write", shown, segment.line)
        elif tag == "rs" and name == "collect":
            self._record_write(shown, segment.line, "update", owner.key)
        elif tag in ("form", "control"):
            self._form_method(segment, "let")

    def _somebodys_member(self, segment: _Segment, how: str) -> None:
        """A property that one of the project's classes has, on an object without a known type."""
        if how == "call" or segment.args is not None:
            return  # reported as unresolved
        found = [p for p in self.project.members.get(segment.name, [])
                 if p.unit.file.kind != "module" and not p.unit.is_document and p.parts[0].kind in _KINDS[how]]
        for proc in found if len(found) <= MAX_NAMESAKES else []:
            self._call(proc, segment.line, segment)

    def _form_method(self, segment: _Segment, how: str) -> bool:
        """A method of the project's own on a form that isn't known: any form that has one can be meant."""
        found = [p for p in self.project.members.get(segment.name, [])
                 if p.unit.is_form and p.parts[0].kind in _KINDS[how]]
        if len(found) > MAX_NAMESAKES:
            self._add("unresolved", "unknown", segment.written, segment.line)
        else:
            for proc in found:
                self._call(proc, segment.line, segment)
        return bool(found)

    def _class_member(self, segments: list[_Segment], index: int, owner: _Result, how: str) -> _Result:
        """A member of one of the project's own classes or forms."""
        segment = segments[index]
        name = segment.name
        tag = owner.tag or ""
        class_name = tag.partition(":")[2]
        units = self._units(tag)
        key = f"{owner.key}.{name}"[:_MAX_KEY] if owner.key not in ("", "me") else name
        if not units or len(units) > MAX_NAMESAKES:
            return self._unresolved(segment, segments, index)
        result = None
        for unit in units:
            proc = unit.find(name, _KINDS[how])
            if proc is not None and (proc.parts[0].visibility != "private" or unit is self.unit):
                self._call(proc, segment.line, segment)
                self.values.forget_object(owner.key)
                found = _Result(self.project.tag(proc.parts[0].returns), key)
                if segment.args is not None and not proc.parts[0].params:
                    found = self._item(found, segment, how)
                result = result or found
            elif name in unit.fields:
                found = _Result(unit.fields[name], key)
                if segment.args is not None and name not in unit.arrays:
                    found = self._item(found, segment, how)
                result = result or found
            elif name in unit.controls:
                result = result or _Result(unit.controls[name], key)
        if result is not None:
            if len(units) > 1 and (how == "call" or segment.args is not None):
                self._unresolved(segment, segments, index)
            for other in self.project.implementers.get(class_name, []):
                own = other.find(f"{class_name}_{name}", _KINDS[how])
                if own is not None:
                    self._call(own, segment.line, segment)
            return result
        if any(unit.is_document for unit in units):
            return self._member(segments, index, _Result("office", owner.key), how)
        if any(unit.is_form for unit in units):
            if name != "hide" and self.unit not in units:  # any use of a form's own name loads it
                self._form_events(class_name, "load", segment.line)
            return self._member(segments, index, _Result("form", owner.key), how)
        if api.MEMBER_TAGS.get(name) == "office":  # a sheet whose file was given another name
            return self._member(segments, index, _Result("office", owner.key), how)
        if how == "read" and any(unit.has(name) for unit in units):  # a property that can only be set
            return _Result(None, key)
        return self._unresolved(segment, segments, index)

    def _property(self, segments: list[_Segment], how: str) -> bool:
        """`Total = 5` where `Total` is a property of this module or a public one."""
        name = segments[0].name
        if name in self.locals:
            return False
        procs = self._find(name, _KINDS[how])
        for proc in procs:
            self._call(proc, segments[0].line)
        return bool(procs)

    # -- effects --------------------------------------------------------------

    def _add(self, kind: str, op: str, call: str, line: int, detail: str = "", verb: str = "") -> SideEffect | None:
        if not self.recording:
            return None
        if _NOT_FOR_REPORT.search(detail):  # a connection string where a table was expected
            detail = ""
        elif "://" in detail:
            detail = _host([detail])
        effect = SideEffect(kind=kind, op=op, call=call, line=line, detail=detail, verb=verb)
        same = (kind, op, verb, detail, "" if detail else call)
        return self.effects.setdefault(same, effect)

    def _call(self, proc: Proc, line: int, segment: _Segment | None = None) -> None:
        if self.recording:
            self.calls.setdefault(proc.key, line)
            if proc is not self.proc:
                self.project.called.add(proc.key)
        params = proc.parts[0].params
        for position, (name, given) in enumerate(self._variables_passed(segment)):
            at = next((i for i, p in enumerate(params) if p.name.lower() == given), position) if given else position
            param = params[min(at, len(params) - 1)] if params else None
            if param is not None and name and self.project.changes(proc, param.name.lower()):
                if param.by_ref:
                    self.values.forget(name)
                self.values.forget_object(name)
        told = self._told()
        if told:
            assigned = self.project.assigned_by(proc)
            for word in list(told) if assigned is None else assigned & told.keys():
                for name in told[word]:
                    self.values.forget(name)

    def _told(self) -> dict[str, list[str]]:
        """The names with a known text that other procedures can set, by the words an assignment to them has."""
        if self.values.exhausted:  # nothing is certain any more, so there is nothing to forget
            return {}
        if self._told_at != self.values.version:
            self.values.work += len(self.values.shared)
            self._told_at, self._told_names = self.values.version, {}
            for name in sorted(self.values.shared):
                head, dot, rest = name.partition(".")
                if head in self.locals or head in self.arrays or self.values.known(name) in ([], [GAP]):
                    continue
                words = [head, head + "."] if dot else [head]
                if head in self.project.units:  # `Orders.sql`, which is just `sql` in that module
                    words.append(rest.partition(".")[0])
                for word in words:
                    self._told_names.setdefault(word, []).append(name)
        return self._told_names

    def _others_run(self) -> None:
        """While a dialog is open or in `DoEvents`, any event handler can run."""
        for names in list(self._told().values()):
            for name in names:
                self.values.forget(name)

    def _variables_passed(self, segment: _Segment | None) -> list[tuple[str, str]]:
        """(variable, name of the parameter if it is given) for each argument; "" for an expression."""
        found = []
        for begin, end in segment.args or [] if segment else []:
            given = key_of(self.tokens[begin]) if begin + 1 < end and key_of(self.tokens[begin + 1]) == ":=" else ""
            begin += 2 if given else 0
            segments, after = self._segments(begin, end)
            found.append((self._written(segments) if segments and after == end else "", given))
        return found

    def _unresolved(self, segment: _Segment, segments: list[_Segment], index: int) -> _Result:
        """One effect for the call; what follows in the same chain isn't reported again."""
        self._add("unresolved", "unknown", self._shown(segments, index), segment.line)
        return _Result("reported", segment.name)

    @staticmethod
    def _is_known(tag: str | None, segment: _Segment, how: str) -> bool:
        """A method call without an effect on record is fine only if it is known to have none."""
        name = segment.name
        if tag in api.ALL_SAFE or tag == "shortcut":
            return True
        listed = name in api.SAFE_CONTROL_METHODS if tag in ("control", "form") else name in api.SAFE.get(tag or "", ())
        if listed or name in api.PLAIN_MEMBERS or (tag, name) in api.RESULTS:
            return listed or how == "read"
        if how == "call":
            return False
        if segment.args is None or tag in ("office", "mail"):
            return not api.sounds_like_action(segment.written)
        return tag == "properties"

    def _write_content(self, segments: list[_Segment], result: _Result) -> None:
        line = segments[-1].line
        shown = self._shown(segments, len(segments) - 1)
        if result.tag == "field":
            self._record_write(shown, line, "update", result.key)
        elif result.tag in ("office", "range"):
            self._add("file", "write", shown, line, detail="document contents")
        elif result.tag == "environment":
            self._add("process", "write", shown, line, detail="environment variables")
        elif result.tag == "properties":
            self._add("db", "write", shown, line, detail="a database property")
        elif result.tag == "unknown":
            self._add("unresolved", "unknown", shown, line)

    def _form_field(self, segments: list[_Segment], how: str) -> _Result:
        """`Me!Total = 5` can change a record, depending on what the form is bound to."""
        if how in ("let", "set") and ACCESS_NAME.match(self.unit.name) and len(segments) == 2:
            self._add("unresolved", "unknown", self._shown(segments, 1), segments[1].line)
        elif len(segments) > 2:
            return self._resolve_rest(segments, how)
        return _Result("ui")

    def _resolve_rest(self, segments: list[_Segment], how: str) -> _Result:
        result = _Result("control", segments[1].name)
        for index in range(2, len(segments)):
            result = self._member(segments, index, result, how if index == len(segments) - 1 else "read")
        if how in ("let", "set") and result.content:
            self._write_content(segments, result)
        return result

    def _record_write(self, call: str, line: int, verb: str, key: str) -> None:
        if not self.recording:
            return
        effect = SideEffect(kind="db", op="write", call=call, line=line, verb=verb)
        self.late.append(_Late(effect, key, "record"))

    def _effect(self, effect: tuple[str, str, str, str], segments: list[_Segment], index: int, owner: _Result) -> None:
        kind, op, verb, detail = effect
        segment = segments[index]
        line = segment.line
        call = self._shown(segments, index)
        args = segment.args or []
        if kind == "record":
            self._record_write(call, line, verb, owner.key)
        elif kind == "sql":
            self._sql(self._argument(args, 0, "commandtext", "sqlstatement", "query"), call, line, reading=False)
        elif kind == "open":
            self._open_recordset(args, owner, call, line, segment.name)
        elif kind == "command":
            self._sql(self._stored(owner.key, ".commandtext", ".sql"), call, line, reading=False)
        elif kind == "source":
            self._add("db", "read", call, line)
        elif kind == "querydef":
            texts = self._argument(args, 1, "sqltext")
            if texts:
                self.values.store(f"{owner.key}.{segment.name}.sql", texts)
            names = self._argument(args, 0, "name")
            if args and names != [""] and names != ["vbnullstring"]:
                self._add("db", "write", call, line, verb="create", detail=_name(names))
        elif kind == "saved query":
            view = self._argument_words(args, 1, "view")
            if not view & {"acviewdesign", "acdesign", "1"}:
                self._add("db", "unknown", call, line, detail=_name(self._argument(args, 0, "queryname")), verb="saved query")
        elif kind == "send":
            self._send(owner.key, call, line)
        elif kind == "load":
            texts = self._argument(args, 0)
            web = any(re.match(r"https?:", t, re.I) for t in texts)
            self._add("http_out" if web else "file", "read", call, line, detail=_host(texts) if web else "")
        elif kind == "opentext":
            position = 1 if segment.name == "opentextfile" else 0
            mode = self._argument_words(args, position, "iomode")
            creates = segment.name == "opentextfile" and self._argument_words(args, 2, "create") - {"false", "0"}
            self._add("file", "write" if creates or mode - {"1", "forreading"} else "read", call, line)
        elif kind == "shell":
            self._add("process", "write", call, line, detail="a command", verb=self._command_verb(args, 0))
        elif kind == "close":
            if self._argument_words(args, 0, "savechanges") - {"false", "0", "xldonotsavechanges", "wddonotsavechanges"}:
                self._add("file", "write", call, line)
        elif kind == "copy":
            if args:
                self._add("file", "write", call, line, detail="document contents")
        elif kind == "move":  # a sheet; in Word, `Selection.Move wdWord` only moves the cursor
            if args and not any(w == "unit" or w.startswith("wd") for w in self._argument_words(args, 0, "unit")):
                self._add("file", "write", call, line, detail="document contents")
        elif kind == "filter":
            if self._argument_words(args, 0, "action") - {"xlfilterinplace", "1"}:
                self._add("file", "write", call, line, detail="document contents")
        elif kind == "transfer":
            mode = self._argument_words(args, 0, "transfertype")
            if mode & {"acexport", "acexportdelim", "acexportfixed", "acexporthtml", "acexportmerge", "1"}:
                self._add("file", "write", call, line)
            else:
                # In `TransferDatabase` the third argument is a connection string
                table = [] if segment.name == "transferdatabase" else self._argument(args, 2, "tablename")
                self._add("db", "write", call, line, detail=_name(table), verb="insert")
        elif kind == "access":
            command = self._argument_words(args, 0, "command")
            if command & {"accmddelete", "accmddeleterecord", "accmdcut"}:
                self._add("db", "write", call, line, verb="delete")
            elif command & {"accmdpasteappend", "accmdpaste"}:
                self._add("db", "write", call, line, verb="insert")
            elif command & {"accmdsaverecord", "accmdundo"} == {"accmdsaverecord"}:
                self._add("db", "write", call, line, verb="update")
            elif not any(w.startswith("accmd") for w in command) or any(_OPAQUE_COMMAND.match(w) for w in command):
                self._add("unresolved", "unknown", call, line)
        elif kind == "find":
            mode = self._argument_words(args, 10, "replace")
            if "mailmerge" in owner.key:
                self._add("unresolved", "unknown", call, line)
            elif mode - {"wdreplacenone", "0"}:
                self._add("file", "write", call, line, detail="document contents")
        elif kind == "add":
            if not {"workbooks", "documents", "presentations"} & {owner.key.rpartition(".")[2]}:
                self._add("file", "write", call, line, detail="document contents")
        elif kind == "form" and segment.name == "close":
            names = self._argument(args, 1, "objectname") if args else []
            if any(GAP in name for name in names) or not names:  # `DoCmd.Close acForm, Me.Name`
                names = [self.unit.name.partition("_")[2]] if ACCESS_NAME.match(self.unit.name) else []
            for text in names:
                for prefix in ("form_", "report_"):
                    self._form_events(prefix + text.lower(), "unload", line)
        elif kind == "form":
            prefix = "form_" if segment.name == "openform" else "report_"
            for text in self._argument(args, 0, "formname", "reportname"):
                self._form_events(prefix + text.lower(), "load", line)
            self._others_run()
        else:
            self._add(kind, op, call, line, detail=detail, verb=verb)

    def _argument(self, args: list[tuple[int, int]], position: int, *names: str) -> list[str]:
        """The texts of an argument, by name (`CommandText:=sql`) or by position."""
        found = self._argument_range(args, position, *names)
        return self._texts(*found) if found and found[0] < found[1] else []

    def _argument_range(self, args: list[tuple[int, int]], position: int, *names: str) -> tuple[int, int] | None:
        for begin, end in args:
            if begin + 1 < end and key_of(self.tokens[begin + 1]) == ":=" and key_of(self.tokens[begin]) in names:
                return begin + 2, end
        if position < len(args):
            begin, end = args[position]
            if not (begin + 1 < end and key_of(self.tokens[begin + 1]) == ":="):
                return begin, end
        return None

    def _argument_words(self, args: list[tuple[int, int]], position: int, *names: str) -> set[str]:
        found = self._argument_range(args, position, *names)
        if not found:
            return set()
        return {t.text.lower() for t in self.tokens[found[0]:found[1]] if t.kind in ("word", "number")}

    def _command_verb(self, args: list[tuple[int, int]], position: int, *names: str) -> str:
        """"dynamic", as in the other languages, unless the command is made of string literals only."""
        texts = self._argument(args, position, *names)
        return "" if texts and not any(GAP in t for t in texts) else "dynamic"

    def _sql(self, texts: list[str], call: str, line: int, reading: bool) -> None:
        op, detail, verb = _worst_sql(texts, reading)
        self._add("db", op, call, line, detail=detail, verb=verb)

    def _open_recordset(self, args: list[tuple[int, int]], owner: _Result, call: str, line: int, name: str) -> None:
        self.backed.add(owner.key)
        source = self._argument_range(args, 0, "source", "name")
        if owner.tag == "db":
            texts = self._argument(args, 0, "source", "name")
            self.values.store(f"{owner.key}.{name}", texts or [GAP])
            self._sql(texts, call, line, reading=True)
            return
        if source is None or source[0] >= source[1]:
            texts = self._stored(owner.key, ".source")
            if not texts and owner.key in self.in_memory:
                self.backed.discard(owner.key)
                return
            self._sql(texts, call, line, reading=True)
            return
        words = [key_of(t) for t in self.tokens[source[0]:source[1]]]
        if len(words) == 1 and self._variable_tag(words[0]) == "cmd":
            self._sql(self._stored(words[0], ".commandtext"), call, line, reading=False)
            return
        texts = self._argument(args, 0, "source")
        self.values.store(owner.key, texts)
        # A stored procedure can be opened too: by its option, its arguments or its usual prefix
        stored = self._argument_words(args, 4, "options") & {"adcmdstoredproc", "4"}
        for text in texts:
            name = text.strip()
            with_arguments = " " in name if name[:1] != "[" else not _TABLE_NAME.fullmatch(name)
            if _PLAIN_NAME.match(name) and (stored or with_arguments or re.match(r"u?sp_?[A-Z_]|xp_", name)):
                self._sql([text], call, line, reading=False)
                texts = [t for t in texts if t != text]
        if texts:
            self._sql(texts, call, line, reading=True)

    def _stored(self, key: str, *suffixes: str) -> list[str]:
        return [text for suffix in suffixes for text in self.values.known(key + suffix)]

    def _send(self, key: str, call: str, line: int) -> None:
        methods = {m.lower() for m in self.values.known(f"{key}.method")}
        op = "unknown"
        if methods & {"post", "put", "patch", "delete"}:
            op = "write"
        elif methods and not any(GAP in m for m in methods):
            op = "read" if methods <= _READING_METHODS else "write"
        self._add("http_out", op, call, line, detail=_host(self.values.known(f"{key}.url")))

    def _finish(self, late: _Late) -> None:
        """A change to a record: of which table, unless the recordset was only built in memory."""
        effect, key = late.effect, late.key
        if key not in self.in_memory or key in self.backed:
            self._add(effect.kind, effect.op, effect.call, effect.line, _table(self.values.every.get(key, [])), effect.verb)

    def _builtin(self, head: _Segment, how: str) -> _Result:
        """A name the project doesn't declare."""
        name, line = head.name, head.line
        args = head.args or []
        written = head.written or name
        if how in ("let", "set"):
            return _Result(self.guessed.get(name), name)
        if name == "shell":
            self._add("process", "write", written, line, detail="a command", verb=self._command_verb(args, 0, "pathname"))
            return _Result("value")
        if name in api.FILE_STATEMENTS and (how == "call" or head.args is not None):
            kind, op, verb, detail = api.FILE_STATEMENTS[name]
            self._add(kind, op, written, line, detail=detail, verb=verb)
            return _Result("value")
        if name in api.DOMAIN_FUNCTIONS and head.args is not None:
            self._add("db", "read", written, line, detail=_table(self._argument(args, 1)))
            return _Result("value")
        if name in ("createobject", "getobject") and head.args is not None:
            texts = self._argument(args, 0 if name == "createobject" else 1, "class")
            tags = {self.project.tag(t) for t in texts}
            tag = tags.pop() if len(tags) == 1 else None
            if name == "getobject" and tag is None and args:
                path = self._argument(args, 0, "pathname")
                if any(t.lower().startswith(("script:", "scriptlet:")) for t in path):
                    self._add("process", "write", written, line, detail="a script")
                if path and all(_OFFICE_FILE.search(t) for t in path):
                    tag = "office"  # `GetObject("C:\\Orders.xlsx")`, but not `GetObject("winmgmts:...")`
            return _Result(tag or "unknown", "")
        if name == "runcommand":  # Access: the same as `DoCmd.RunCommand`
            self._effect(api.EFFECTS["docmd"][name], [head], 0, _Result("docmd"))
            return _Result("value")
        if name in api.OPAQUE_FUNCTIONS and (how == "call" or head.args is not None):
            if name != "callbyname" or not self._argument_words(args, 2) & {"vbget", "2"}:
                self._add("unresolved", "unknown", written, line)
            return _Result("reported")
        if how == "call" or head.args is not None or api.sounds_like_action(written) and name not in self.guessed:
            if name == "doevents":
                self._others_run()
            if name in api.SAFE_FUNCTIONS and not (how == "call" and name in api.VALUE_FUNCTIONS):
                return _Result("value")
            if how == "read" and name in self.guessed:
                return _Result(self.guessed[name], name)
            self._add("unresolved", "unknown", written, line)
            return _Result("unknown", name)
        return _Result(self.guessed.get(name), name)

    def _dll_call(self, head: _Segment, unit: Vb6Unit | None = None) -> None:
        declares = (unit or self.unit).declares.get(head.name) or self.project.declares.get(head.name, [])
        for name, _ in self._variables_passed(head):
            self.values.forget(name)  # texts are how these functions give their result
        names = {_dll_name(d) for d in declares}
        libraries = {re.split(r"[\\/]", d.lib.lower())[-1].partition(".")[0] for d in declares}
        if names <= api.SAFE_DLL_FUNCTIONS and libraries <= api.SYSTEM_DLLS:
            return
        verb = ""
        for name in names & set(api.RUN_DLL_FUNCTIONS):
            positions = [p for p in api.RUN_DLL_FUNCTIONS[name] if p < len(head.args or [])]
            if not positions or any(self._command_verb(head.args or [], p) for p in positions):
                verb = "dynamic"
        library = declares[0].lib.rsplit("\\", 1)[-1] if declares else ""
        self._add("process", "write", head.written or head.name, head.line, detail=library, verb=verb)

    def _open_file(self, start: int, end: int, line: int) -> None:
        words = [key_of(t) for t in self.tokens]
        mode = words[words.index("for") + 1] if "for" in words[start:] and words.index("for") + 1 < end else "random"
        stop = next((i for i in range(start, end) if words[i] in ("for", "access", "as", "lock", "shared")), end)
        self._scan(start, stop)
        access = words[words.index("access") + 1:words.index("access") + 3] if "access" in words[start:] else []
        reads = mode == "input" or access[:1] == ["read"] and access[1:] != ["write"]
        self._add("file", "read" if reads else "write", f"Open For {mode.title()}", line)

    def _created(self, start: int, end: int, line: int) -> str | None:
        """`New Orders`: its tag. Creating a class also runs its Initialize and, later, its Terminate."""
        tokens = self.tokens
        stop = start
        while stop < end and (tokens[stop].kind == "word" and key_of(tokens[stop]) not in _NOT_A_NAME or tokens[stop].text == "."):
            stop += 1
        tag = self.project.tag("".join(t.text for t in tokens[start:stop]))
        if tag and tag.startswith("class:"):
            self._lifecycle(tag[6:], line)
        return tag or "unknown"

    def _lifecycle(self, class_name: str, line: int) -> None:
        for unit in self._units("class:" + class_name):
            for name in ("class_initialize", "class_terminate", "userform_initialize", "form_initialize"):
                proc = unit.find(name)
                if proc is not None:
                    self._call(proc, line)

    def _new_objects(self, start: int, end: int, line: int) -> None:
        for i in range(start, end):
            if key_of(self.tokens[i]) == "new" and i + 1 < end:
                self._created(i + 1, end, line)

    def _form_events(self, name: str, action: str, line: int) -> None:
        events = ("initialize", "load", "open", "activate") if action == "load" else ("queryunload", "unload", "close", "terminate")
        for unit in self._units("class:" + name):
            for prefix in ("form", "userform", "mdiform", "report"):
                for event in events:
                    proc = unit.find(f"{prefix}_{event}")
                    if proc is not None:
                        self._call(proc, line)

    def _raise_event(self, token: Token) -> None:
        for unit, variable in self.project.listeners.get(self.unit.name.lower(), []):
            proc = unit.find(f"{variable}_{key_of(token)}")
            if proc is not None:
                self._call(proc, token.line)

    def _run_procedure(self, segment: _Segment, segments: list[_Segment], index: int) -> None:
        """`Application.Run "Name"` and `Application.OnTime when, "Name"`."""
        args = segment.args or []
        scheduled = segment.name == "ontime"
        if scheduled and self._argument_words(args, 3, "schedule") & {"false", "0"}:
            return
        texts = self._argument(args, 1, "procedure") if scheduled else self._argument(args, 0, "macro", "procedure")
        call = self._shown(segments, index)
        if not texts or any(GAP in t or not _MACRO_NAME.search(t) for t in texts):
            self._add("unresolved", "unknown", call, segment.line)
            return
        for text in texts:
            procs = self._named(text)
            if "!" in text:  # `Tools.xlsm!Clean` can be a macro of another file, also if there is a `Clean` here
                if scheduled and self.recording:
                    self.project.jobs.append((text, self.unit.path, segment.line, []))
                elif not scheduled:
                    self._add("unresolved", "unknown", call, segment.line)
                if not procs:
                    continue
            if scheduled:
                if self.recording:
                    self.project.jobs.append((text, self.unit.path, segment.line, procs))
            elif not procs:
                self._add("unresolved", "unknown", call, segment.line)
            for proc in procs if not scheduled else []:
                self._call(proc, segment.line)

    def _add_handler(self, text: str) -> None:
        """`Shape.OnAction = "Name"` and `Application.OnKey "^s", "Name"`: a click or key runs it."""
        if self.recording and GAP not in text:
            self.project.handlers.update(proc.key for proc in self._named(text))

    def _named(self, text: str) -> list[Proc]:
        """`Module.Name`, `'Book.xlsm'!Name`, `'Name "argument"'` or `Name`, as a text."""
        module, _, name = macro_name(text).lower().rpartition(".")
        if module:
            units = self.project.units_named(module.rpartition(".")[2], self.unit.path)
            return [p for p in (u.find(name) for u in units[:MAX_NAMESAKES]) if p is not None]
        return self._find(name, ("sub", "function"))


def macro_name(text: str) -> str:
    """The name alone: what follows it are arguments, which can hold a password."""
    found = re.match(r"[\w.]+", text.rpartition("!")[2].strip("' "))
    return found[0] if found else ""


def _dll_name(declare) -> str:
    """`GetUserNameA` -> `getusername`: the exported name without its A or W."""
    name = (declare.alias or declare.name).lower()
    if name not in api.SAFE_DLL_FUNCTIONS and name not in api.RUN_DLL_FUNCTIONS and name[-1:] in ("a", "w"):
        return name[:-1]
    return name


_SQL_RANK = {"read": 0, "unknown": 1, "write": 2}
# A word that begins a statement, and before which words it is a name instead: `SELECT a, Delete FROM Rights`
_NEXT_STATEMENT = re.compile(
    r"(?<=[\s)\]])(delete|insert|update|merge|exec|execute|drop|alter|create|truncate|grant|revoke)"
    r"(?:\s+|(?=\[))(?!(?:as|and|or|is|in|like|asc|desc|between|not|end)\b)[\w\[#@(\".]"
    r"|(?<=[\s)\]])(exec|execute)\s*\("
    r"|(?<=[\s)\]])(backup|restore|shutdown)(?:\s+(?:database|log|with)\b|\s*\Z)"
    r"|(?<=[\s)\]])(dbcc)\s+(?!(?:as|from|end)\b)\w",
    re.I,
)
# These are statements after any word. `Delete FROM` isn't here: it also ends `SELECT a, Delete FROM Rights`
_CERTAIN_STATEMENT = re.compile(
    r"(?:insert|merge)\s+into\b|update\s+\S+\s+set\b|truncate\s+table\b"
    r"|(?:drop|alter|create)\s+(?:table|view|index|proc|procedure|function|trigger|database|user|login)\s+[\w\[]",
    re.I,
)
_WORST_VERBS = ("DELETE", "TRUNCATE", "DROP")
_MAX_STATEMENTS = 100  # after so many writes, only a worse one matters
_STATEMENT_START = 2_000  # enough to find the table; the whole text each time would be slow
_SET_OPTION_ON = re.compile(r"\bset\s+(?:[\w.\[\]]+(?:\s*,\s*|\s+)){1,6}on\s*\Z", re.I)  # `SET NOCOUNT ON`, not a join's `ON`
_LAST_WORD = re.compile(r"(?:[@#]?\w+|[^\w\s])\s*\Z")
_BEFORE_A_NAME = frozenset(
    "select distinct all by and or on where from join as for having not between like in when then set , . ( = < > + - * / %".split()
)
_MACRO_NAME = re.compile(r"(?:^'?|!)[\w.]+'?$")  # `Orders.Clean`, `'Orders.Clean'`, `'My tools.xlsm'!Clean`
_PLAIN_NAME = re.compile(r"\[[^\]]+\]|[\w ]+$")
_TABLE_NAME = re.compile(r"(?:\[[^\]]+\]|\w+)(?:\.(?:\[[^\]]+\]|\w+))*")
_NEW_OBJECT = re.compile(r"create|open|execute|add|clone|new")
_NOT_FOR_REPORT = re.compile(r"[;=\"]|://")
_OPAQUE_COMMAND = re.compile(r"accmd(?:run|import|export|compact|convert|replicate|synchronize|sendto|output|makemde|append|delete\w*table)", re.I)
_OFFICE_FILE = re.compile(r"\.(?:xl\w{1,2}|doc\w?|ppt\w?)$", re.I)
_KINDS = {
    "read": ("function", "get"), "call": ("sub", "function", "get"), "let": ("let", "set"), "set": ("set", "let"),
}


def _worst_sql(texts: list[str], reading: bool) -> tuple[str, str, str]:
    """(op, table, verb) of the most dangerous text; unknown when there is none to read."""
    found = [_sql_text(text, reading) for text in texts if text.strip()]
    if not found:
        return "unknown", "", ""
    return max(found, key=lambda e: (_SQL_RANK[e[0]], e[2].upper() in _WORST_VERBS))


def _sql_text(text: str, reading: bool) -> tuple[str, str, str]:
    text = text.rstrip("\0").strip()
    if text[:10].upper() == "PARAMETERS" and ";" in text:  # Access: `PARAMETERS a Long; SELECT ...`
        text = text.partition(";")[2].strip()
    if text.startswith(GAP):
        effect = sql_effect(text[len(GAP):])
        return _clean(effect) if effect and effect[0] == "write" else ("unknown", "", "")
    effect = sql_effect(text)
    if effect is not None and effect[0] == "read":
        effect = _later_write(text) or effect
    if effect is not None:
        return _clean(effect)
    if text[:10].upper() == "TRANSFORM ":  # an Access crosstab query
        select = sql_effect(text[max(0, text.upper().find("SELECT")):])
        return ("read" if select is None else select[0], "" if select is None or GAP in select[1] else select[1], "TRANSFORM")
    if GAP in text:
        return "unknown", "", ""
    if _PLAIN_NAME.match(text):  # a table to open, or a saved query or stored procedure to run
        # Several words are not shown: `Order Details` is a name, but `sp_login secret` holds a password
        words = [text[1:text.index("]")]] if text[0] == "[" else text.split()
        name = words[0] if len(words) == 1 else ""
        return ("read", name, "") if reading else ("unknown", name, "saved query")
    return "unknown", "", ""


def _later_write(text: str) -> tuple[str, str, str] | None:
    """T-SQL needs no `;` between two statements: `SELECT 1 DELETE FROM Orders`."""
    text = text.replace(GAP, f" {GAP} ")  # what isn't known can be a line break
    if GAP in text and (whole := sql_effect(text)) and whole[0] == "write":
        return whole
    found, written = [], 0
    code = sql_code(text, True)
    for m in _NEXT_STATEMENT.finditer(code):
        verb = m[m.lastindex].upper()
        if written >= _MAX_STATEMENTS and verb not in _WORST_VERBS:
            continue
        before = _LAST_WORD.search(code[max(0, m.start() - 60):m.start()])
        if (
            before is None
            or before[0].strip().lower() not in _BEFORE_A_NAME
            or text[:m.start()].rstrip().endswith("'")  # a quoted value, which `code` leaves out
            or _CERTAIN_STATEMENT.match(code, m.start())
            or _SET_OPTION_ON.search(code[max(0, m.start() - 200):m.start()])
        ):
            effect = sql_effect(text[m.start():m.start() + _STATEMENT_START])
            found.append(effect if effect and effect[0] != "read" else ("write", "", verb))
            written += found[-1][0] == "write"
            if found[-1][2].upper() in _WORST_VERBS:  # nothing is worse
                break
    return max(found, key=lambda e: (_SQL_RANK[e[0]], e[2].upper() in _WORST_VERBS), default=None)


def _clean(effect: tuple[str, str, str]) -> tuple[str, str, str]:
    op, detail, verb = effect
    return op, "" if GAP in detail else detail, verb


def _table(texts: list[str]) -> str:
    """The table all of these texts name, if they name the same one."""
    found = {_sql_text(text, True)[1] for text in texts if text != GAP}
    return found.pop() if len(found) == 1 else ""


def _name(texts: list[str]) -> str:
    return texts[0] if len(texts) == 1 and GAP not in texts[0] else ""


def _host(texts: list[str]) -> str:
    """Scheme and host only: a path or query can hold a key."""
    hosts = {m[1] for m in (_URL_HOST.match(t) for t in texts) if m and GAP not in m[1]}
    return hosts.pop() if len(hosts) == 1 else ""
