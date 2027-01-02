"""What the routines of a project tell each other: the texts they store, what they do with a parameter, the events they set."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import NamedTuple

from legacy2mcp.analysis.analyzers.delphi import api
from legacy2mcp.analysis.analyzers.delphi.forms import Component, Value
from legacy2mcp.analysis.analyzers.delphi.project import ClassInfo, Form, Proc, Project, Type, Unit
from legacy2mcp.analysis.analyzers.delphi.syntax import Chain, ClassType, Constant, Expr, Op, Str
from legacy2mcp.analysis.analyzers.delphi.values import (
    EMPTY,
    GAP,
    NOTHING_KNOWN,
    Texts,
    join,
    not_read_yet,
    union,
    unmarked,
)

ANY = "?"  # an object that can't be told
_MAX_SQL = 24
_MAX_CONSTANTS = 50  # that lead to each other


class Run(NamedTuple):
    """SQL made from a parameter: the callers know the text."""

    text: str
    reading: bool
    macros: bool


@dataclass
class Summary:
    result: Texts = ()
    result_sql: Texts = ()  # of the query or list a function gives back
    result_ids: tuple[str, ...] = ()
    runs: set[Run] = field(default_factory=set)
    changed: set[int] = field(default_factory=set)  # parameters whose object is changed
    passed: dict[int, set[tuple[str, int]]] = field(default_factory=dict)  # parameter -> where it is given on
    kept: dict[int, set[str]] = field(default_factory=dict)  # parameter -> the fields that keep its object


@dataclass
class Pass:
    """One reading of the whole project. Each reading uses what the one before found."""

    stored: dict[str, Texts] = field(default_factory=dict)
    storers: dict[str, set[str]] = field(default_factory=dict)
    summaries: dict[str, Summary] = field(default_factory=dict)


class Placed(NamedTuple):
    """A component of a form file, and the dataset or panel it is in."""

    component: Component
    form: Form
    parent: str


@dataclass
class Route:
    """A WebBroker action, from the form file or from code."""

    file: str
    line: int
    unit: str
    name: str = ""
    path: Texts = ()
    method: Texts = ()
    handlers: list[Proc] = field(default_factory=list)
    producer: str = ""
    module: ClassInfo | None = None
    missing: str = ""  # a handler that isn't there


class World:
    def __init__(self, project: Project):
        self.project = project
        self.before: Pass | None = None
        self.now = Pass()
        self.callers: dict[str, set[str]] = {}
        self.events: dict[tuple[str, str], dict[str, Proc]] = {}
        self.set_in_code: dict[str, Proc] = {}
        # What a variable of a general type is given somewhere: `F: TStream` that is a file, `Frm: TForm` that is one of ours
        self.held: dict[str, dict[tuple[str, str, str], Type]] = {}
        self.held_before: dict[str, dict[tuple[str, str, str], Type]] = {}
        self.routes: dict[str, Route] = {}
        self._same: dict[str, str] = {}
        self._constants: dict[tuple[str, str, int], Texts] = {}
        self._reach: dict[str, set[str]] = {}
        self._components: dict[str, list[Placed]] = {}
        for form in project.forms:
            if form.owner is not None and form.file.root is not None:
                self._place(form)

    def next_pass(self) -> None:
        self.before, self.now = self.now, Pass()
        self._reach = {}
        self.held_before, self.held = self.held, {}
        stored, storers = self.before.stored, self.before.storers
        for key in list(stored):  # two names that turned out to be the same object
            ident, _, slot = key.partition("|")
            if (new := f"{self.one(ident)}|{slot}") != key:
                stored[new] = union(stored.get(new, ()), stored.pop(key))
                storers.setdefault(new, set()).update(storers.pop(key))
        self._changed_further_on()

    def _changed_further_on(self) -> None:
        """A routine that gives its parameter to one that changes it changes it too."""
        assert self.before is not None
        givers: dict[tuple[str, int], list[tuple[str, int]]] = {}
        for key, summary in self.before.summaries.items():
            for position, targets in summary.passed.items():
                for target in targets:
                    givers.setdefault(target, []).append((key, position))
        todo = [(key, position) for key, summary in self.before.summaries.items() for position in summary.changed]
        while todo:
            for key, position in givers.get(todo.pop(), ()):
                if position not in self.before.summaries[key].changed:
                    self.before.summaries[key].changed.add(position)
                    todo.append((key, position))

    def _place(self, form: Form) -> None:
        """Give each component the name that code uses for it, also in a frame or an inherited form."""
        assert form.owner is not None and form.file.root is not None
        self._components.setdefault(form.owner.key, []).append(Placed(form.file.root, form, ""))
        todo = [(child, form.owner, form.owner.key) for child in form.file.root.children]
        while todo:
            component, home, parent = todo.pop()
            ident = f"{home.key}.{component.name.lower() or f'line {component.line}'}"
            self._components.setdefault(ident, []).append(Placed(component, form, parent))
            for cls in self.project.ancestors(home)[1:]:
                if component.name and (component.name.lower() in cls.decl.fields or cls.form is not None and component.name.lower() in cls.form.parts):
                    self.join(ident, f"{cls.key}.{component.name.lower()}")
            inside = home
            if component.how == "inline":
                found = self.project.find_classes(component.type, home.unit)
                inside = found[0] if found else ClassInfo(home.unit, ClassType(f"{home.decl.name}.{component.name}", "class", component.line))
            todo += [(child, inside, ident) for child in component.children]

    def placed(self) -> Iterator[tuple[str, Placed]]:
        for ident, places in list(self._components.items()):
            for place in places:
                yield self.one(ident), place

    # -- objects --------------------------------------------------------------

    def one(self, ident: str) -> str:
        """The same object has one name, also after `FQuery := Query1`."""
        while ident in self._same:
            ident = self._same[ident]
        return ident

    def join(self, one: str, other: str) -> None:
        one, other = self.one(one), self.one(other)
        if one != other:
            if one in self._components and other not in self._components:
                one, other = other, one
            self._same[one] = other
            if one in self._components:
                self._components.setdefault(other, []).extend(self._components.pop(one))
            for (ident, event), procs in list(self.events.items()):
                if ident == one:
                    self.events.setdefault((other, event), {}).update(procs)

    def component(self, ident: str) -> Component | None:
        found = self._components.get(self.one(ident))
        return found[0].component if found else None

    # -- texts ----------------------------------------------------------------

    def store(self, key: str, texts: Texts, proc: str) -> None:
        own = not_read_yet(key)  # says nothing new
        self.now.stored[key] = union(self.now.stored.get(key, ()), (unmarked(t) for t in texts if t != own))
        self.now.storers.setdefault(key, set()).add(proc)

    def initial(self, key: str) -> Texts:
        """What a field, component or global variable can hold when a routine begins."""
        if self.before is None:
            return (not_read_yet(key),)
        ident, _, slot = key.partition("|")
        stored = self.before.stored.get(key, ())
        anywhere = self.before.stored.get(f"*{ident.partition('::')[0]}|{slot}", ()) if slot else ()
        found = self._components.get(ident)
        if found is not None:
            written = [texts for place in found if (texts := _form_text(place.component, slot)) is not None]
            texts = union(*(written or [_DEFAULTS.get(slot, EMPTY)]), stored, anywhere)
            return union(texts, NOTHING_KNOWN) if any(place.form.file.errors for place in found) else texts
        return union(stored, anywhere) or NOTHING_KNOWN

    def summary(self, proc: Proc) -> Summary | None:
        return self.before.summaries.get(proc.key) if self.before is not None else None

    def can_store(self, proc: Proc, key: str) -> bool:
        """Whether the routine, or one it leads to, sets this text."""
        if self.before is None:
            return True
        if key not in self._reach:
            reach = set(self.before.storers.get(key, ()))
            todo = list(reach)
            while todo:
                for caller in self.callers.get(todo.pop(), ()):
                    if caller not in reach:
                        reach.add(caller)
                        todo.append(caller)
            self._reach[key] = reach
        return proc.key in self._reach[key]

    # -- events ---------------------------------------------------------------

    def add_event(self, ident: str, event: str, proc: Proc) -> None:
        self.events.setdefault((self.one(ident), event), {})[proc.key] = proc

    def form_events(self, cls: ClassInfo, events: tuple[str, ...]) -> list[Proc]:
        """The handlers a form of this class has for its own events, the nearest form file first."""
        found: list[Proc] = []
        for event in events:
            for owner in self.project.ancestors(cls):
                procs = self.events.get((owner.key, event))
                if procs:
                    for proc in procs.values():
                        name = proc.header.name.lower()
                        found += [p for p in self.project.methods(cls, name)[0] or [proc] if p not in found]
                    break
        return found

    # -- datasets behind something else ---------------------------------------

    def named(self, form: Form, name: str) -> tuple[str, str] | None:
        """(object, type) of a component that a form names, `Query1` or `DataModule1.Query1`."""
        module, _, short = name.lower().rpartition(".")
        if not module:
            homes = list(self.project.form_chain(form.owner)) if form.owner is not None else []
        else:
            homes = [f for f in self.project.forms if f.owner is not None and f.file.root is not None and f.file.root.name.lower() == module]
        for home in homes:
            if home.owner is not None and short in home.parts:
                return self.one(f"{home.owner.key}.{short}"), home.parts[short].type.lower()
        return None

    def _property_object(self, ident: str, name: str) -> tuple[str, str] | None:
        for place in self._components.get(self.one(ident), ()):
            value = place.component.get(name)
            if value is not None and value.text:
                return self.named(place.form, value.text)
        return None

    def dataset_behind(self, ident: str) -> tuple[str, str] | None:
        """`DataSource1.DataSet`"""
        return self._property_object(ident, "dataset")

    def behind_provider(self, ident: str) -> tuple[str, str] | None:
        """`ClientDataSet1.ProviderName` names a provider, and that one a dataset."""
        provider = self._property_object(ident, "providername")
        return self.dataset_behind(provider[0]) if provider is not None else None

    def dataset_of_field(self, ident: str) -> tuple[str, str] | None:
        """A field such as `Query1ID` is written inside its dataset in the form file."""
        for place in self._components.get(self.one(ident), ()):
            above = self._components.get(self.one(place.parent))
            if above:
                return self.one(place.parent), above[0].component.type.lower()
        return None

    # -- constants ------------------------------------------------------------

    def constant(self, home: Unit, constant: Constant, depth: int = 0) -> Texts:
        key = (home.path, constant.name, constant.line)
        if key not in self._constants:
            self._constants[key] = NOTHING_KNOWN  # until it is read: `A = A + B` in broken code
            found = [self._constant_text(home, value, depth) for value in constant.values]
            self._constants[key] = union(*found) or NOTHING_KNOWN
        return self._constants[key]

    def written(self, home: Unit, expr: Expr) -> Texts:
        """The texts of an expression outside of a routine: what an attribute is given."""
        return self._constant_text(home, expr, 0)

    def _constant_text(self, home: Unit, expr: Expr, depth: int) -> Texts:
        if isinstance(expr, Str):
            return (expr.text,)
        if isinstance(expr, Op) and expr.op in ("+", "set"):
            pieces = [self._constant_text(home, item, depth) for item in expr.items]
            return join(pieces) if expr.op == "+" else union(*pieces)
        if isinstance(expr, Chain) and expr.name and depth < _MAX_CONSTANTS:
            *scope, name = [expr.name.lower(), *(part.name.lower() for part in expr.parts)]
            if name in api.CONSTANTS:
                return (api.CONSTANTS[name],)
            other = self.project.constant(home, name, ".".join(scope))
            if other is None and scope:  # `TPaths.ORDERS`
                classes = self.project.find_classes(".".join(scope), home)
                other = next(((c.unit, one) for c in classes for one in c.decl.constants if one.name.lower() == name), None)
            if other is not None:
                return self.constant(other[0], other[1], depth + 1)
        return NOTHING_KNOWN


_FORM_SLOTS = {
    "sql": ("sql.strings", "sql.text", "sql", "commandtext", "selectsql.strings", "sqlscripts", "script.strings", "lines.strings", "strings", "items.strings",
            "strings.strings"),
    "insertsql": ("insertsql.strings", "insertsql"), "modifysql": ("modifysql.strings", "modifysql", "updatesql.strings", "updatesql"),
    "deletesql": ("deletesql.strings", "deletesql"), "refreshsql": ("refreshsql.strings", "refreshsql", "fetchrowsql.strings"),
    "table": ("tablename",), "proc": ("storedprocname", "procedurename"), "method": ("method", "methodstring", "requestmethod"),
    "program": ("executable", "commandline", "applicationname"),
}
_DEFAULTS = {"method": ("rmGET",)}


def _form_text(component: Component, slot: str) -> Texts | None:
    for name in _FORM_SLOTS.get(slot, ()):
        value = component.get(name)
        if value is not None:
            return value_texts(value)
    return None


def value_texts(value: Value) -> Texts:
    if value.kind in ("text", "name"):
        return (value.text,)
    if value.kind == "list":
        return ("\n".join(item.text if item.kind == "text" else GAP for item in value.items),)
    if value.kind == "items":  # TFDScript.SQLScripts = < item SQL.Strings = (...) end >
        found = [value_texts(p.value) for part in value.parts for p in part if p.name.lower() == "sql.strings"]
        return union(*found) or NOTHING_KNOWN
    return NOTHING_KNOWN
