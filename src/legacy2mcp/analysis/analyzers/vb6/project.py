"""The files of a VB6 or VBA project taken together: which module or procedure a name means."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import NamedTuple

from legacy2mcp.analysis.analyzers.vb6 import api
from legacy2mcp.analysis.analyzers.vb6.syntax import Declare, Param, Procedure, Token, VbFile
from legacy2mcp.analysis.model import Function

MAX_NAMESAKES = 8  # more procedures of one name than this can't be told apart
_MAX_REACH = 3_000
_MAX_REACH_IN_ALL = 1_000_000
# While a dialog is open or in `DoEvents`, any event handler can run
WAITS = frozenset(("show", "doevents", "openform"))
_DOCUMENT_BASES = ("{00020819-", "{00020820-", "{00020821-", "{00020906-", "{0006f033-")  # workbook, sheet, chart, Word, Outlook
_DOCUMENT_NAME = re.compile(r"(?:thisworkbook|thisdocument|thisoutlooksession|diesearbeitsmappe|diesesdokument|(?:this|ce)_?classeur|(?:sheet|chart|tabelle|feuil|hoja|foglio|blad|plan)\d+)$", re.I)
ACCESS_NAME = re.compile(r"(?:form|report)_.", re.I)
_VB_FORMS = ("vb.form", "vb.mdiform", "vb.usercontrol", "vb.propertypage", "vb.userdocument")
CONDITIONS = frozenset("if elseif while until case loop do else select".split())
LEADING_WORDS = CONDITIONS | {"let", "call"}
PROCEDURE_KINDS = ("sub", "function", "get", "let", "set")


@dataclass
class Proc:
    """The parts of one procedure; `#If` can give it two bodies."""

    unit: Vb6Unit
    parts: list[Procedure]
    function: Function

    @property
    def name(self) -> str:
        return self.parts[0].name

    @property
    def key(self) -> str:
        return f"{self.unit.path}::{self.function.qualname}"


@dataclass
class Vb6Unit:
    """One file, until `link_vb6` has read them all."""

    path: str
    name: str
    file: VbFile
    procs: dict[tuple[str, str], Proc] = field(default_factory=dict)  # (name, kind) in lower case
    fields: dict[str, str | None] = field(default_factory=dict)  # module-level variable -> tag
    controls: dict[str, str | None] = field(default_factory=dict)
    arrays: set[str] = field(default_factory=set)
    constants: dict[str, list[str | None]] = field(default_factory=dict)  # `#If` can give one two values
    declares: dict[str, list[Declare]] = field(default_factory=dict)
    created: set[str] = field(default_factory=set)  # declared `As New`
    objects: set[str] = field(default_factory=set)  # declared `As Object`

    def __post_init__(self) -> None:
        self.arrays = {v.name.lower() for v in self.file.variables if v.is_array}
        self.created = {v.name.lower() for v in self.file.variables if v.is_new}
        self.objects = {v.name.lower() for v in self.file.variables if (v.type or "").lower() == "object"}
        for constant in self.file.constants:
            self.constants.setdefault(constant.name.lower(), []).append(constant.value)
        for declare in self.file.declares:
            self.declares.setdefault(declare.name.lower(), []).append(declare)

    @property
    def is_form(self) -> bool:
        """Also a form's code saved as a .cls without its header, told by its event handlers."""
        return self.file.kind == "form" or bool(ACCESS_NAME.match(self.name)) or self.file.kind == "class" and any(
            name.startswith(("form_", "report_", "userform_")) for name, _ in self.procs
        )

    @property
    def lists_controls(self) -> bool:
        return (self.file.form_type or "").lower() in _VB_FORMS

    @property
    def is_document(self) -> bool:
        base = self.file.attributes.get("vb_base", "").lower()
        return any(guid in base for guid in _DOCUMENT_BASES) or bool(_DOCUMENT_NAME.match(self.name))

    def find(self, name: str, kinds: Iterable[str] = ("sub", "function", "get")) -> Proc | None:
        return next((self.procs[name, kind] for kind in kinds if (name, kind) in self.procs), None)

    def has(self, name: str) -> bool:
        return self.find(name, ("sub", "function", "get", "let", "set")) is not None


def _same_folders(one: str, other: str) -> int:
    count = 0
    for a, b in zip(one.split("/")[:-1], other.split("/")[:-1], strict=False):
        if a != b:
            break
        count += 1
    return count


class _Passed(NamedTuple):
    """`sql` in `Fill sql` or `store.Fill target:=sql`."""

    variable: str
    call: str
    dotted: bool
    position: int
    given: str  # the name of the parameter, if the call says it

    def param_of(self, proc: Proc) -> Param | None:
        params = proc.parts[0].params
        if self.given:
            return next((p for p in params if p.name.lower() == self.given), None)
        return params[min(self.position, len(params) - 1)] if params else None


@dataclass
class _Facts:
    """What a procedure can change for its caller, read from its text alone."""

    assigned: set[str] = field(default_factory=set)
    calls: set[tuple[str, bool]] = field(default_factory=set)  # (name, whether it follows a dot)
    passed: list[_Passed] = field(default_factory=list)
    locals: set[str] = field(default_factory=set)
    outside: set[str] = field(default_factory=set)  # those assigned names that aren't its own variables
    callees: list[Proc] = field(default_factory=list)
    waits: bool = False  # for something the user does, which can run any event handler


class Project:
    """Every name one module can use from another. A repository can hold several VB
    projects, so of modules or procedures with the same name the nearest one is
    meant. If several are equally near, the call stays unresolved and all are followed."""

    def __init__(self, units: list[Vb6Unit]):
        self.units: dict[str, list[Vb6Unit]] = {}
        self.publics: dict[str, list[Proc]] = {}
        self.members: dict[str, list[Proc]] = {}  # not private, in any kind of module
        self.constants: dict[str, list[str | None]] = {}
        self.declares: dict[str, list[Declare]] = {}
        self.globals: dict[str, set[str | None]] = {}
        self.global_arrays: set[str] = set()
        self.global_owners: dict[str, int] = {}
        self.global_created: set[str] = set()
        self.implementers: dict[str, list[Vb6Unit]] = {}
        self.listeners: dict[str, list[tuple[Vb6Unit, str]]] = {}  # class -> (module, its WithEvents variable)
        self.types = {name.lower() for unit in units for name in unit.file.types}
        self.called: set[str] = set()
        self.handlers: set[str] = set()  # run by a button, a shape or a key
        self.jobs: list[tuple[str, str, int, list[Proc]]] = []
        self._nearest: dict[tuple[str, str, str], list] = {}
        self._facts: dict[str, _Facts] = {}
        self._reached = 0
        self._reach: dict[str, frozenset[str] | None] = {}
        self._changes: dict[tuple[str, str], bool] = {}
        for unit in units:
            self.units.setdefault(unit.name.lower(), []).append(unit)
            for name in unit.file.implements:
                self.implementers.setdefault(name.lower().rsplit(".", 1)[-1], []).append(unit)
            for variable in unit.file.variables:
                if variable.with_events and variable.type:
                    self.listeners.setdefault(variable.type.lower(), []).append((unit, variable.name.lower()))
        for unit in units:
            unit.controls = {c.name.lower(): self.tag(c.type) for c in unit.file.controls}
            unit.fields = {v.name.lower(): self.tag(v.type) for v in unit.file.variables}
            for (name, _), proc in unit.procs.items():
                if proc.parts[0].visibility != "private":
                    self.members.setdefault(name, []).append(proc)
                    if unit.file.kind == "module" and proc.parts[0].visibility == "public":
                        self.publics.setdefault(name, []).append(proc)
            if unit.file.kind != "module":
                continue
            for constant in unit.file.constants:
                if constant.visibility == "public":
                    self.constants.setdefault(constant.name.lower(), []).append(constant.value)
            for declare in unit.file.declares:
                if declare.visibility == "public":
                    self.declares.setdefault(declare.name.lower(), []).append(declare)

    def share_globals(self, units: list[Vb6Unit]) -> None:
        for unit in units:
            if unit.file.kind == "module":
                for variable in unit.file.variables:
                    if variable.visibility == "public":
                        name = variable.name.lower()
                        self.globals.setdefault(name, set()).add(unit.fields[name])
                        self.global_owners[name] = self.global_owners.get(name, 0) + 1
                        if variable.is_array:
                            self.global_arrays.add(name)
                        if variable.is_new:
                            self.global_created.add(name)

    def tag(self, type_name: str | None) -> str | None:
        """The project's own class wins over a library's class of the same name."""
        if not type_name:
            return None
        name = type_name.lower()
        last = name.rsplit(".", 1)[-1]
        if name in self.units or last in self.units and "." in name and api.type_tag(name) is None:
            return "class:" + last
        return "struct" if last in self.types else api.type_tag(name)

    def units_named(self, name: str, path: str) -> list[Vb6Unit]:
        return self._near("unit", name, path, self.units.get(name, []), lambda unit: unit.path)

    def publics_named(self, name: str, path: str) -> list[Proc]:
        return self._near("proc", name, path, self.publics.get(name, []), lambda proc: proc.unit.path)

    def _near(self, kind: str, name: str, path: str, found: list, path_of: Callable) -> list:
        if len(found) < 2:
            return found
        key = (kind, name, path.rpartition("/")[0])
        if key not in self._nearest:
            # Most folders in common, then the fewest folders further down
            near = [(_same_folders(path_of(item), path), -path_of(item).count("/")) for item in found]
            self._nearest[key] = [item for item, place in zip(found, near, strict=True) if place == max(near)]
        return self._nearest[key]

    # -- what a call can change for its caller --------------------------------

    def _callees(self, proc: Proc, name: str, dotted: bool) -> list[Proc]:
        own = [p for kind in PROCEDURE_KINDS if (p := proc.unit.procs.get((name, kind)))]
        return own or (self.members if dotted else self.publics).get(name, [])

    def assigned_by(self, proc: Proc) -> frozenset[str] | None:
        """Names outside of it that a procedure, or one it calls, assigns to; None if it can be any name.
        `cmd.` stands for the members of `cmd` only."""
        if proc.key not in self._reach:
            seen = {proc.key: proc}
            names: set[str] = set()
            todo = [proc]
            while todo and len(seen) <= _MAX_REACH and self._reached <= _MAX_REACH_IN_ALL:
                current = todo.pop()
                self._reached += 1
                facts = self.facts(current)
                if facts.waits:
                    todo.append(current)
                    break
                names |= facts.outside
                for passed in facts.passed:
                    if passed.variable not in facts.locals:
                        names |= self._changed_by_passing(current, passed)
                for callee in facts.callees:
                    if callee.key not in seen:
                        seen[callee.key] = callee
                        todo.append(callee)
            self._reach[proc.key] = None if todo else frozenset(names)
        return self._reach[proc.key]

    def _changed_by_passing(self, proc: Proc, passed: _Passed) -> set[str]:
        """`Fill sql`, where `Fill` assigns to its parameter."""
        found = set()
        for callee in self._callees(proc, passed.call, passed.dotted):
            param = passed.param_of(callee)
            if param is not None and self.changes(callee, param.name.lower()):
                found.add(passed.variable if param.by_ref else passed.variable + ".")
        return found

    def changes(self, proc: Proc, param: str, depth: int = 0) -> bool:
        """Whether a procedure, or one it passes the parameter on to, assigns to it."""
        key = (proc.key, param)
        if key not in self._changes:
            self._changes[key] = True  # until known, for procedures that call each other
            facts = self.facts(proc)
            self._changes[key] = param in facts.assigned or depth > 20 or any(
                (target := passed.param_of(callee)) is None or self.changes(callee, target.name.lower(), depth + 1)
                for passed in facts.passed if passed.variable == param
                for callee in self._callees(proc, passed.call, passed.dotted)
            )
        return self._changes[key]

    def facts(self, proc: Proc) -> _Facts:
        if proc.key not in self._facts:
            facts = self._facts[proc.key] = _Facts()
            for part in proc.parts:
                for statement in part.statements:
                    self._read_facts(facts, statement.tokens, proc.unit)
            facts.locals = _local_names(proc)
            facts.outside = facts.assigned - facts.locals
            facts.callees = [callee for name, dotted in sorted(facts.calls) for callee in self._callees(proc, name, dotted)]
        return self._facts[proc.key]

    def _read_facts(self, facts: _Facts, tokens: list[Token], unit: Vb6Unit) -> None:
        match = matching(tokens)
        keys = [key_of(t) for t in tokens]
        end = len(tokens)
        i = 0
        is_set = False
        while i < end and (keys[i] in LEADING_WORDS or keys[i] in ("set", "lset", "rset")):
            is_set = keys[i] == "set"
            i += 1
        facts.assigned.update(filled_by(keys, match))
        chain: list[str] = []
        at = i
        while at < end:
            if tokens[at].kind == "word":
                chain.append(tokens[at].text.lower())
                at += 1
            while at < end and keys[at] == "(" and at in match:
                at = match[at] + 1
            if at < end and keys[at] in (".", "!"):
                at += 1
            else:
                break
        if keys[i:i + 1] == ["with"]:
            facts.assigned.update(keys[i + 1:i + 2])
        elif at < end and keys[at] == "=" or chain[-1:] == ["open"]:
            facts.assigned.update(chain[:2])
            if is_set:  # `Set own = param`: what is set on `own` from here on is seen by the caller
                facts.assigned.update(_plain_chain(tokens, at + 1, end, match)[:1])
        facts.waits = facts.waits or not WAITS.isdisjoint(keys)
        for j, key in enumerate(keys):
            if tokens[j].kind == "word" and (key in self.members or unit.has(key)):
                dotted = j > 0 and keys[j - 1] in (".", "!")
                facts.calls.add((key, dotted))
                if keys[j + 1:j + 2] == ["("] and j + 1 in match:
                    ranges = split_arguments(tokens, j + 2, match[j + 1], match)
                elif j + 1 == at or j < i + 1:
                    ranges = split_arguments(tokens, j + 1, end, match)
                else:
                    continue
                for position, (begin, stop) in enumerate(ranges):
                    given = keys[begin] if keys[begin + 1:begin + 2] == [":="] else ""
                    for name in _plain_chain(tokens, begin + 2 if given else begin, stop, match)[:2]:
                        facts.passed.append(_Passed(name, key, dotted, position, given))


def _plain_chain(tokens: list[Token], start: int, end: int, match: dict[int, int]) -> list[str]:
    """The names in `sql`, `queries(1)` or `Orders.sql`, if that is all there is."""
    names = []
    i = start + 1 if start < end and tokens[start].text in (".", "!") else start
    while i < end and tokens[i].kind == "word":
        names.append(tokens[i].text.lower())
        i += 1
        while i < end and tokens[i].text == "(" and i in match:
            i = match[i] + 1
        if i >= end:
            return names
        if tokens[i].text not in (".", "!"):
            break
        i += 1
    return []


def _local_names(proc: Proc) -> set[str]:
    names = {p.name.lower() for part in proc.parts for p in part.params} | {proc.name.lower()}
    for part in proc.parts:
        for statement in part.statements:
            keys = [key_of(t) for t in statement.tokens]
            if keys[0] in ("dim", "static"):
                names.update(keys[b] for b, e in split_arguments(statement.tokens, 1, len(keys), matching(statement.tokens)) if b < e)
    return names


def filled_by(keys: list[str], match: dict[int, int]) -> list[str]:
    """Variables that `Line Input #1, s`, `Get #1, , s`, `Mid(s, 1, 6) = "x"` or `For Each s In list` change."""
    first = keys[0]
    if first in ("input", "get") or first == "line" and keys[1:2] == ["input"]:
        comma = keys.index(",") if "," in keys else len(keys)
        return [key for key in keys[comma + 1:] if key.isidentifier()]
    if first in ("mid", "midb") and keys[1:2] == ["("] and match.get(1, len(keys)) + 1 < len(keys) and keys[match[1] + 1] == "=":
        return keys[2:3]
    if first == "for":
        return keys[2:3] if keys[1:2] == ["each"] else keys[1:2]
    return []


# -- tokens ------------------------------------------------------------


def key_of(token: Token | None) -> str:
    if token is None or token.kind not in ("word", "op"):
        return ""
    return token.text.lower()


def matching(tokens: list[Token]) -> dict[int, int]:
    match: dict[int, int] = {}
    stack: list[int] = []
    for i, token in enumerate(tokens):
        if token.kind == "op":
            if token.text == "(":
                stack.append(i)
            elif token.text == ")" and stack:
                match[stack.pop()] = i
    return match


def split_arguments(tokens: list[Token], start: int, end: int, match: dict[int, int]) -> list[tuple[int, int]]:
    """The ranges between top-level commas."""
    parts: list[tuple[int, int]] = []
    begin = i = start
    while i < end:
        text = tokens[i].text if tokens[i].kind == "op" else ""
        if text == "(" and match.get(i, end) < end:
            i = match[i]
        elif text in (",", ";"):
            parts.append((begin, i))
            begin = i + 1
        i += 1
    parts.append((begin, end))
    return parts
