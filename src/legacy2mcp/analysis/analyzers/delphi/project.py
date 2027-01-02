"""The units and forms of a project together: which class, component or routine a name means."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import NamedTuple, TypeVar

from legacy2mcp.analysis.analyzers.delphi import api
from legacy2mcp.analysis.analyzers.delphi.forms import Component, FormFile
from legacy2mcp.analysis.analyzers.delphi.syntax import (
    ClassType,
    Constant,
    Header,
    PasFile,
    Property,
    Routine,
)
from legacy2mcp.analysis.model import Function

_MAX_ANCESTORS = 40
_MAX_ALIASES = 20
MAX_OVERRIDES = 40  # more methods than this for one call are not followed one by one
_POINTERS = ("^", "class of ")
_LISTS = frozenset(
    "tlist tobjectlist tqueue tobjectqueue tstack tobjectstack tthreadlist tarray ilist tfpglist tfpgobjectlist tfplist tenumerable".split()
)
_MAPS = frozenset("tdictionary tobjectdictionary tfpgmap tfpgmapobject idictionary".split())
_Item = TypeVar("_Item")


@dataclass
class Proc:
    """A routine, with all its overloads and readings."""

    unit: Unit
    qualname: str
    function: Function
    owner: ClassInfo | None = None
    outer: Proc | None = None
    parts: list[Routine] = field(default_factory=list)
    nested: dict[str, Proc] = field(default_factory=dict)
    pushed: list[tuple[str, int]] = field(default_factory=list)  # (call, line) that runs SQL which only its callers know
    in_memory: dict[str, tuple[str, int]] = field(default_factory=dict)  # dataset without a database -> where it is changed

    @property
    def key(self) -> str:
        return f"{self.unit.path}::{self.qualname}"

    @property
    def header(self) -> Header:
        return self.parts[0].header


@dataclass(eq=False)
class ClassInfo:
    unit: Unit
    decl: ClassType
    procs: dict[str, Proc] = field(default_factory=dict)  # name in lower case -> the method's body
    declared: dict[str, list[Header]] = field(default_factory=dict)
    form: Form | None = None
    children: list[ClassInfo] = field(default_factory=list)
    twins: list[ClassInfo] = field(default_factory=list)

    def __post_init__(self) -> None:
        for method in self.decl.methods:
            self.declared.setdefault(method.name.lower(), []).append(method)

    @property
    def key(self) -> str:
        return f"{self.unit.path}::{self.decl.name.lower()}"


@dataclass(eq=False)
class Form:
    path: str
    file: FormFile
    owner: ClassInfo | None = None
    parts: dict[str, Component] = field(default_factory=dict)  # name in lower case -> component

    def __post_init__(self) -> None:
        todo = [self.file.root] if self.file.root is not None else []
        while todo:
            component = todo.pop()
            if component.name:
                self.parts.setdefault(component.name.lower(), component)
            if component.how != "inline":  # the names in a frame are the frame's own
                todo += reversed(component.children)


@dataclass(eq=False)
class Unit:
    path: str
    file: PasFile
    procs: dict[str, Proc] = field(default_factory=dict)  # routines outside of a class, by name in lower case
    all_procs: list[Proc] = field(default_factory=list)
    classes: dict[str, ClassInfo] = field(default_factory=dict)
    constants: dict[str, Constant] = field(default_factory=dict)
    headers: dict[str, Header] = field(default_factory=dict)
    main: Proc | None = None
    setup: list[Proc] = field(default_factory=list)
    uses: list[Unit] = field(default_factory=list)
    unknown_uses: bool = False
    taken: set[str] = field(default_factory=set)  # the names of `all_procs`

    @property
    def name(self) -> str:
        return (self.file.name or self.path.rpartition("/")[2].rpartition(".")[0]).lower()


class Type(NamedTuple):
    """What is known of a type: the library's tag, the class in the project, or neither."""

    tag: str
    name: str = ""
    cls: ClassInfo | None = None
    item: str = ""  # of a list or array: the type of what is in it
    home: Unit | None = None  # where `item` was written


UNKNOWN = Type("unknown")
VALUE = Type("value")


class Member(NamedTuple):
    kind: str  # "field", "component", "property", "method", "constant"
    owner: ClassInfo
    name: str
    type: str
    prop: Property | None = None


def _same_folders(one: str, other: str) -> int:
    same = 0
    for a, b in zip(one.split("/")[:-1], other.split("/")[:-1], strict=False):
        if a != b:
            break
        same += 1
    return same


def nearest(found: list[_Item], path: str, path_of: Callable[[_Item], str]) -> list[_Item]:
    """Of several units, forms or classes with one name: those that share the most folders with `path`."""
    if len(found) < 2:
        return found
    near = [(_same_folders(path_of(item), path), -path_of(item).count("/")) for item in found]
    return [item for item, place in zip(found, near, strict=True) if place == max(near)]


class Project:
    def __init__(self, units: list[Unit], forms: list[Form]):
        self.units = units
        self.forms = forms
        self.classes: dict[str, list[ClassInfo]] = {}
        self.named: dict[str, list[Unit]] = {}
        self._types: dict[tuple[str, str], Type] = {}
        self._ancestors: dict[str, list[ClassInfo]] = {}
        self._members: dict[tuple[str, str], Member | None] = {}
        for unit in units:
            self.named.setdefault(unit.name, []).append(unit)
            for info in unit.classes.values():
                self.classes.setdefault(info.decl.name.lower(), []).append(info)
        for unit in units:
            for name in unit.file.uses:
                near = self._units_named(name, unit)
                if len(near) > 1:
                    for short in {short for other in near for short in other.classes}:
                        self._cannot_tell([other.classes[short] for other in near if short in other.classes])
                unit.uses += near
                unit.unknown_uses = unit.unknown_uses or not near
        for unit in units:
            for info in unit.classes.values():
                for base in info.decl.bases:
                    for parent in self.find_classes(base, unit):
                        if parent is not info:
                            parent.children.append(info)
        self.helpers: dict[str, list[ClassInfo]] = {}  # `class helper for TOrder` adds methods to every TOrder
        for unit in units:
            for info in unit.classes.values():
                if info.decl.kind == "helper" and info.decl.bases:
                    self.helpers.setdefault(info.decl.bases[-1].rpartition(".")[2], []).append(info)
        for form in forms:
            self._find_owner(form)

    def _units_named(self, name: str, unit: Unit) -> list[Unit]:
        found = self.named.get(name.lower()) or []
        return [other for other in nearest(found, unit.path, lambda u: u.path) if other is not unit]

    def _find_owner(self, form: Form) -> None:
        """The form of `Orders.pas` is `Orders.dfm`; without that unit, the nearest class of the same name."""
        root = form.file.root
        if root is None:
            return
        found = self.classes.get(root.type.lower(), [])
        stem = form.path.rpartition(".")[0].lower()
        beside = [info for info in found if info.unit.path.rpartition(".")[0].lower() == stem]
        for info in beside or nearest(found, form.path, lambda c: c.unit.path):
            form.owner = form.owner or info
            info.form = info.form or form

    # -- types ----------------------------------------------------------------

    def find_classes(self, name: str, unit: Unit) -> list[ClassInfo]:
        scope, _, short = name.partition("<")[0].lower().rpartition(".")
        if short in unit.classes and scope in ("", unit.name):
            return [unit.classes[short]]
        found = self.classes.get(short, [])
        if not found:
            return []
        if scope:
            return [info for info in found if info.unit.name == scope] or nearest(found, unit.path, lambda c: c.unit.path)
        for used in reversed(unit.uses):
            if short in used.classes:
                return [used.classes[short]]
        near = nearest(found, unit.path, lambda c: c.unit.path)
        self._cannot_tell(near)
        return near

    @staticmethod
    def _cannot_tell(found: list[ClassInfo]) -> None:
        """Classes with one name, and nothing says which one is meant: a call can run the method of each."""
        for info in found:
            info.twins += [other for other in found if other is not info and other not in info.twins]

    def type_of(self, text: str, unit: Unit) -> Type:
        key = (text, unit.path)
        if key not in self._types:
            self._types[key] = self._read_type(text, unit, 0)
        return self._types[key]

    def _read_type(self, text: str, unit: Unit, depth: int) -> Type:
        text = text.strip()
        for start in _POINTERS:
            text = text.removeprefix(start).strip()
        if text.startswith(("array", "packed array", "set of", "file of")):
            if text.startswith("file"):
                return Type("text file", text)
            item = text.partition(" of ")[2]
            return Type("list", text, item=item, home=unit) if not text.startswith("set") else VALUE
        if text.startswith(("procedure", "function", "reference to")):
            return Type("routine", text)
        if not text or text[0] in "(0123456789'-$" or ".." in text:
            return VALUE if text else UNKNOWN
        head, _, inside = text.partition("<")
        head = head.strip()
        short = head.rpartition(".")[2]
        found = self.find_classes(head, unit)
        if found:
            info = found[0]
            return Type(self._library_tag(info), short, info)
        if depth < _MAX_ALIASES:
            for home in (unit, *reversed(unit.uses)):
                if short in home.file.aliases and home.file.aliases[short] != text:
                    return self._read_type(home.file.aliases[short], home, depth + 1)
                if short in home.file.enums:
                    return VALUE
        if inside and short in _LISTS:
            return Type("list", short, item=inside.rstrip("> "), home=unit)
        if inside and short in _MAPS:
            return Type("list", short, item=inside.rstrip("> ").partition(",")[2].strip(), home=unit)
        tag = api.type_tag(short) or ("routine" if api.ROUTINE_TYPE.match(short) else None)
        return Type(tag or "unknown", short)

    def _library_tag(self, info: ClassInfo) -> str:
        """The tag of the first ancestor that is not in the project."""
        chain = self.ancestors(info)
        last = chain[-1]
        if last.decl.kind in ("record", "object") or last.decl.kind == "class" and not last.decl.bases:
            return "own"
        if last.decl.kind == "interface":
            return "own"
        tag = api.type_tag(last.decl.bases[0].partition("<")[0].rpartition(".")[2]) if last.decl.bases else "own"
        return "own" if tag in ("any", "object", "container", "stream") else tag or "unknown"

    def ancestors(self, info: ClassInfo) -> list[ClassInfo]:
        """The class itself, then its parent class and so on."""
        if info.key not in self._ancestors:
            chain = [info]
            while len(chain) < _MAX_ANCESTORS:
                bases = chain[-1].decl.bases[:1]
                parents = [p for base in bases for p in self.find_classes(base, chain[-1].unit)]
                if not parents or parents[0] in chain:
                    break
                chain.append(parents[0])
            self._ancestors[info.key] = chain
        return self._ancestors[info.key]

    # -- members --------------------------------------------------------------

    def member(self, info: ClassInfo, name: str) -> Member | None:
        key = (info.key, name)
        if key not in self._members:
            self._members[key] = self._find_member(info, name)
        return self._members[key]

    def _find_member(self, info: ClassInfo, name: str) -> Member | None:
        for cls in self.ancestors(info):
            if name in cls.decl.fields:
                component = cls.form is not None and name in cls.form.parts
                return Member("component" if component else "field", cls, name, cls.decl.fields[name])
            if name in cls.decl.properties:
                prop = cls.decl.properties[name]
                if prop.type or prop.read or prop.write:
                    return Member("property", cls, name, prop.type, prop)
            if name in cls.declared or name in cls.procs:
                headers = cls.declared.get(name) or [cls.procs[name].header]
                return Member("method", cls, name, headers[0].returns)
            if any(c.name.lower() == name for c in cls.decl.constants):
                return Member("constant", cls, name, "")
            if cls.form is not None and name in cls.form.parts:
                return Member("component", cls, name, cls.form.parts[name].type.lower())
        for cls in self.ancestors(info):
            for helper in self.helpers.get(cls.decl.name.lower(), ()):
                if helper is not info and (name in helper.declared or name in helper.decl.properties):
                    return self.member(helper, name)
        return None

    def helper(self, type_name: str, name: str) -> ClassInfo | None:
        """The helper that gives a library type, such as `string` or TDataSet, this method."""
        return next((h for h in self.helpers.get(type_name, ()) if name in h.declared), None)

    def component(self, member: Member) -> Component | None:
        return member.owner.form.parts.get(member.name) if member.owner.form else None

    def methods(self, info: ClassInfo, name: str, exactly: bool = False) -> tuple[list[Proc], bool]:
        """The bodies a call of `name` on a variable of this class can run, and whether those are all."""
        found: list[Proc] = []
        headers: list[Header] = []
        added = [helper for cls in self.ancestors(info) for helper in self.helpers.get(cls.decl.name.lower(), ())]
        for cls in [*self.ancestors(info), *added]:
            if name in cls.procs or name in cls.declared:
                headers = cls.declared.get(name, [])
                found += [c.procs[name] for c in (cls, *cls.twins) if name in c.procs]
                break
        else:
            return [], False
        complete = bool(found)
        words = set().union(*(h.words for h in headers)) if headers else set()
        if exactly or not (words & {"virtual", "dynamic", "abstract", "override"} or cls.decl.kind == "interface"):
            return found, complete
        if cls.decl.kind == "interface":  # a class can inherit the method that does it
            chains = [[c.procs[name] for c in self.ancestors(d) if name in c.procs][:1] for d in self.descendants(info)]
            below = list({proc.key: proc for chain in chains for proc in chain}.values())
        else:
            below = [d.procs[name] for d in self.descendants(info) if name in d.procs]
        complete = (complete or bool(below)) and len(below) <= MAX_OVERRIDES
        return found + below[:MAX_OVERRIDES], complete

    def descendants(self, info: ClassInfo) -> Iterator[ClassInfo]:
        seen = {id(info)}
        todo = list(info.children)
        while todo:
            child = todo.pop(0)
            if id(child) not in seen:
                seen.add(id(child))
                yield child
                todo += child.children

    def form_chain(self, info: ClassInfo) -> Iterator[Form]:
        for cls in self.ancestors(info):
            if cls.form is not None:
                yield cls.form

    # -- names outside of a class ---------------------------------------------

    def scopes(self, unit: Unit, within: str = "") -> Iterable[Unit]:
        """Where a name is looked up: the unit itself, then the units it uses, last one first. `within` is the unit written before the name."""
        return (home for home in (unit, *reversed(unit.uses)) if not within or home.name == within)

    def routines(self, unit: Unit, name: str, within: str = "") -> list[Proc]:
        """More than one only when several units have the same name and nothing says which is meant."""
        found: list[tuple[str, Proc]] = []
        for home in self.scopes(unit, within):
            proc = home.procs.get(name)
            if proc is not None and (home is unit or name in home.file.public or home.file.kind != "unit"):
                if home is unit:
                    return [proc]
                found.append((home.name, proc))
        return [proc for name_of, proc in found if name_of == found[0][0]]

    def external(self, unit: Unit, name: str, within: str = "") -> Header | None:
        for home in self.scopes(unit, within):
            if name in home.headers:
                return home.headers[name]
        return None

    def variable(self, unit: Unit, name: str, within: str = "") -> tuple[Unit, str] | None:
        for home in self.scopes(unit, within):
            if name in home.file.variables and (home is unit or name in home.file.public):
                return home, home.file.variables[name]
        return None

    def constant(self, unit: Unit, name: str, within: str = "") -> tuple[Unit, Constant] | None:
        for home in self.scopes(unit, within):
            if name in home.constants:
                return home, home.constants[name]
        return None
