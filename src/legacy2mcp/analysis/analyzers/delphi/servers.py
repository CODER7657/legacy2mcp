"""What a Delphi server offers to other programs: DataSnap methods and RAD Server (EMS) resources.

Both leave the routes out of the code. DataSnap makes a URL from the name of a
class and a method, and the class is named in an `OnGetClass` handler. RAD Server
takes the path from attributes and the HTTP method from the name of the routine.
Both also have components that change data without a line of code.
"""

from __future__ import annotations

import itertools
import math
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, is_dataclass
from typing import Any, NamedTuple

from legacy2mcp.analysis.analyzers.delphi.forms import Component, Value
from legacy2mcp.analysis.analyzers.delphi.project import ClassInfo, Form, Proc, Unit, nearest
from legacy2mcp.analysis.analyzers.delphi.state import World
from legacy2mcp.analysis.analyzers.delphi.syntax import (
    Assign,
    Attribute,
    Branch,
    Chain,
    Do,
    Expr,
    Header,
    Loop,
    Num,
    Op,
    Param,
    Part,
    Routine,
    Statement,
    Str,
    Try,
    Unread,
    With,
)
from legacy2mcp.analysis.analyzers.delphi.values import GAP, NOTHING_KNOWN, Texts, union
from legacy2mcp.analysis.model import EntryPoint

DATASNAP, RADSERVER = "datasnap", "radserver"
NOT_KNOWN = "(path not known)"
_MAX_PATHS = 8  # of one method, when an attribute can have several texts

_HTTP = frozenset(("tdshttpservice", "tdshttpwebdispatcher", "tdsrestwebdispatcher", "tdshttpservertransport", "tdshttpserver"))
_TRANSPORTS = _HTTP | {"tdstcpservertransport"}
_SERVER_MODULES = frozenset(("tdsservermodule", "tproviderdatamodule"))
_NO_PROVIDERS = frozenset(("tdatamodule", "tcomponent", "tpersistent", "tobject", "tinterfacedpersistent"))  # these don't pass them on
_SERVER_UNIT = re.compile(r"(?:^|\.)(?:datasnap|ds[a-z]|ems\b|ems[a-z])")
# A POST to `/Order` runs `updateOrder`. The method's own name can always be asked for too.
_PREFIX = re.compile(r"(?:[Uu]pdate|[Aa]ccept|[Cc]ancel)(?=[A-Z_0-9])|(?:update|accept|cancel)(?=[a-z]{3})")
_PREFIX_METHOD = {"update": "POST", "accept": "PUT", "cancel": "DELETE"}
_VERB = re.compile(r"get|post|put|delete|patch", re.I)
_RESOURCES = {"temsdatasetresource": "data", "temsfileresource": "file"}
_ACTIONS = {"list": "GET", "get": "GET", "post": "POST", "put": "PUT", "delete": "DELETE"}
_LOGS = re.compile(r"add|append|showmessage|outputdebugstring|writeln|trace|debug|(?:\w*[a-z_])?log(?:$|msg|message|info|line|debug|event)")  # not `Login`
_SETTINGS = frozenset(("allowedactions", "options", "dscontext", "restcontext", "authenticationmanager", "onuserauthenticate"))


class _Transport(NamedTuple):
    path: str
    type: str
    name: str = ""
    component: Component | None = None
    form: Form | None = None


class _Setting(NamedTuple):
    """`Rows.AllowedActions := [List]` in the code."""

    unit: Unit
    owner: ClassInfo | None
    component: str  # in lower case, or nothing when it can't be told
    value: Expr
    maybe: bool  # inside an `if`: without it, what the form says stays


@dataclass
class _Exposed:
    info: ClassInfo
    explicit: bool
    paths: list[str]  # of the files that name it


@dataclass
class _Found:
    """What the code says about its servers."""

    exposed: dict[str, _Exposed] = field(default_factory=dict)
    created: list[_Transport] = field(default_factory=list)
    settings: dict[str, list[_Setting]] = field(default_factory=dict)
    at_run_time: int = 0
    done: set[int] = field(default_factory=set)  # expressions that are read already

    def set_on(self, name: str, component: str, unit: Unit | None, path: str = "") -> list[_Setting]:
        """What is assigned to this property of a component, in its own unit or one that uses it."""
        if not component and unit is None:
            return []
        return [
            one for one in self.settings.get(name, ())
            if one.component in (component.lower(), "") and (one.unit.path == path or unit is not None and (one.unit is unit or unit in one.unit.uses))
        ]


NewProc = Callable[[Unit, Routine, str, ClassInfo], Proc]


def server_entries(world: World, new: NewProc, events: dict[str, Proc], notes: list[str]) -> list[EntryPoint]:
    """The entry points of DataSnap and RAD Server. `new` adds a routine for what a component does by itself."""
    found = _Found()
    units = world.project.units
    servers = {unit.path for unit in units if any(_SERVER_UNIT.search(name) for name in unit.file.uses)}
    if not servers:
        return []
    components = {place.component.name.lower() for _, place in world.placed()}
    for unit in units:
        if unit.path in servers or any(used.path in servers for used in unit.uses):
            _read_code(world, unit, found)
    # A component under another name, such as a variable, can be any of them
    known = components | {transport.name for transport in found.created}
    for name, settings in found.settings.items():
        found.settings[name] = [one if one.component in known else one._replace(component="") for one in settings]
    entries = [*_datasnap(world, new, events, found, notes), *_radserver(world, new, found)]
    if found.at_run_time:
        notes.append(f"DataSnap classes that are only chosen when the server runs ({found.at_run_time} in the code): their methods are not listed.")
    return entries


# -- reading the code -----------------------------------------------------------


def _nodes(body: list[Statement]) -> Iterator[tuple[Any, tuple[Expr, ...], bool]]:
    """Every statement and expression in it, the objects of the `with` blocks around it, and if it can be skipped."""
    todo: list[tuple[Any, tuple[Expr, ...], bool]] = [(body, (), False)]
    while todo:
        node, scope, maybe = todo.pop()
        if isinstance(node, list):
            todo += [(item, scope, maybe) for item in node]
        elif is_dataclass(node):
            yield node, scope, maybe
            if isinstance(node, With):
                todo += [(node.objects, scope, maybe), (node.body, tuple(node.objects), maybe)]
            else:
                inside = maybe or isinstance(node, Branch | Loop | Try)
                todo += [(value, scope, inside) for value in vars(node).values() if isinstance(value, list) or is_dataclass(value)]


def _dotted(expr: Expr | None) -> str:
    """`Unit1.TOrders`, or nothing when it is more than a name."""
    if not isinstance(expr, Chain) or expr.inner is not None or any(part.kind != "." for part in expr.parts):
        return ""
    return ".".join([expr.name, *(part.name for part in expr.parts)])


def _last(name: str) -> str:
    return name.rpartition(".")[2]


def _classes(world: World, expr: Expr, unit: Unit) -> list[ClassInfo]:
    """More than one when units of an `{$IFDEF}` both have it."""
    name = _dotted(expr).lower()
    if name and "." not in name and name not in unit.classes:
        used = [other.classes[name] for other in unit.uses if name in other.classes]
        if used:
            return used
    return nearest(world.project.find_classes(name, unit), unit.path, lambda info: info.unit.path) if name else []


def _comes_from(world: World, info: ClassInfo, names: frozenset[str] | set[str]) -> bool:
    return any(_last(base.partition("<")[0]) in names for cls in world.project.ancestors(info) for base in cls.decl.bases)


def _read_code(world: World, unit: Unit, found: _Found) -> None:
    for proc in unit.all_procs:
        for part in proc.parts:
            # The handler can give its parameter another name
            given = {p.name.lower() for p in part.header.params if p.mode == "var" and _last(p.type) == "tpersistentclass"} | {"persistentclass"}
            for node, scope, maybe in _nodes(part.body):
                if isinstance(node, Assign):
                    _assigned(world, proc, node, scope, maybe, found, given)
                elif isinstance(node, Chain) and id(node) not in found.done:
                    _made(world, unit, node, found)


def _expose(found: _Found, info: ClassInfo, path: str, explicit: bool = True) -> None:
    known = found.exposed.setdefault(info.key, _Exposed(info, explicit, []))
    known.explicit = known.explicit or explicit
    if path not in known.paths:
        known.paths.append(path)


def _assigned(world: World, proc: Proc, node: Assign, scope: tuple[Expr, ...], maybe: bool, found: _Found, classes: set[str]) -> None:
    target, unit = node.target, proc.unit
    if not isinstance(target, Chain):
        return
    names = [target.name.lower(), *(part.name.lower() if part.kind == "." else "" for part in target.parts)]
    if names[-1] in classes:
        infos = _classes(world, node.value, unit)
        for info in infos:
            _expose(found, info, unit.path)
        found.at_run_time += not infos and _dotted(node.value).lower() != "nil"
    elif names[-1] in _SETTINGS:
        objects = [names[-2]] if len(names) > 1 else [_last(_dotted(expr)).lower() for expr in scope]
        for name in objects:
            found.settings.setdefault(names[-1], []).append(_Setting(unit, proc.owner, name, node.value, maybe))
    elif isinstance(node.value, Chain) and (made := _created(node.value)) in _TRANSPORTS:
        found.created.append(_Transport(unit.path, made, names[-1]))
        found.done.add(id(node.value))


def _created(node: Chain) -> str:
    """The type in `TDSHTTPService.Create(nil)`."""
    names = [node.name.lower(), *(part.name.lower() for part in node.parts if part.kind == ".")]
    return names[names.index("create", 1) - 1] if "create" in names[1:] else ""


def _made(world: World, unit: Unit, node: Chain, found: _Found) -> None:
    """A transport, or a class of the project that registers a server class: `TMyServerClass.Create(Self, Server, TOrders)`."""
    made = _created(node)
    if not made:
        return
    if made in _TRANSPORTS:
        found.created.append(_Transport(unit.path, made))
        return
    own = next(iter(world.project.find_classes(made, unit)), None) if made != "tdsclass" else None
    if made != "tdsclass" and (own is None or not _comes_from(world, own, {"tdsserverclass"})):
        return
    infos = [info for part in node.parts if part.kind == "(" for arg in part.args for info in _classes(world, arg, unit)]
    for info in infos:
        _expose(found, info, unit.path)
    found.at_run_time += not infos and made != "tdsclass"


# -- DataSnap -------------------------------------------------------------------


def _datasnap(world: World, new: NewProc, events: dict[str, Proc], found: _Found, notes: list[str]) -> Iterator[EntryPoint]:
    project = world.project
    for info in [info for unit in project.units for info in unit.classes.values()]:
        if info.decl.kind == "class" and _comes_from(world, info, _SERVER_MODULES):
            _expose(found, info, info.unit.path, explicit=False)
    parents = {cls.key for one in found.exposed.values() for cls in project.ancestors(one.info)[1:]}
    servers = _Servers(world, found)
    for one in found.exposed.values():
        if not one.explicit and one.info.key in parents:
            continue  # the methods are listed with the class that inherits them
        bases = servers.bases(one.paths)
        yield from _providers(world, new, one.info, found)
        for offered in _methods(world, one.info, events):
            if not bases:  # over TCP, or the project doesn't say how
                yield EntryPoint(
                    kind="message_handler", framework=DATASNAP, handler=offered.handler, file=offered.file, line=offered.line,
                    name=f"{one.info.decl.name}.{offered.name}",
                )
            for base, middleware in bases.items():
                for verb, short, params in _urls(offered.name, offered.method, offered.params):
                    path = "/".join((base, one.info.decl.name, short, *params)) if base is not None else None
                    yield EntryPoint(
                        kind="http_route", framework=DATASNAP, handler=offered.handler, file=offered.file, line=offered.line,
                        name=f"{verb} {path or NOT_KNOWN}", method=verb, path=path, middleware=middleware,
                    )
    for proc in servers.open_logins.values():
        notes.append(f"The DataSnap login check {proc.qualname} ({proc.unit.path}:{proc.header.line}) accepts everyone: nothing in it refuses a user.")


class _Servers:
    """The HTTP transports near a file: their URLs, and who checks the user."""

    def __init__(self, world: World, found: _Found):
        self.world, self.found = world, found
        self.open_logins: dict[str, Proc] = {}
        self.named: dict[str, list[tuple[str, Form]]] = {}
        self.transports = list(found.created)
        for ident, place in world.placed():
            kind = place.component.type.lower()
            if kind in _TRANSPORTS:
                self.transports.append(_Transport(place.form.path, kind, place.component.name.lower(), place.component, place.form))
            elif kind == "tdsauthenticationmanager":
                self.named.setdefault(place.component.name.lower(), []).append((world.one(ident), place.form))
        self._near: dict[str, dict[str | None, list[list[str]]]] = {}

    def bases(self, paths: list[str]) -> dict[str | None, list[str]]:
        """`/datasnap/rest` -> the login checks. One way in without a check is enough to get in."""
        every: dict[str | None, list[list[str]]] = {}
        for folder in dict.fromkeys(path.rpartition("/")[0] for path in paths):
            if folder not in self._near:
                near: dict[str | None, list[list[str]]] = {}
                transports = nearest(self.transports, f"{folder}/" if folder else "", lambda t: t.path)
                # Over an open TCP port the same methods can be called without the check
                open_port = [[]] if any(t.type not in _HTTP and not self._login(t) for t in transports) else []
                for transport in transports:
                    if transport.type in _HTTP:
                        for base in self._urls(transport):
                            near.setdefault(base, [*open_port]).append(self._login(transport))
                self._near[folder] = near
            for base, logins in self._near[folder].items():
                every.setdefault(base, []).extend(logins)
        return {base: [] if [] in logins else list(dict.fromkeys(name for login in logins for name in login)) for base, logins in every.items()}

    def _set(self, transport: _Transport, name: str) -> list[_Setting]:
        unit = transport.form.owner.unit if transport.form is not None and transport.form.owner is not None else None
        return self.found.set_on(name, transport.name, unit, transport.path)

    def _urls(self, transport: _Transport) -> list[str | None]:
        parts: list[Texts] = []
        for name, usual in (("dscontext", "datasnap"), ("restcontext", "rest")):
            in_code = self._set(transport, name)
            value = transport.component.get(name) if transport.component is not None else None
            given = [self.world.written(one.unit, one.value) for one in in_code]
            if all(one.maybe for one in in_code):
                given.append((value.text,) if value is not None and value.kind == "text" else (usual,))
            parts.append(union(*given))
        return _paths(("",), parts[0], parts[1], root=True)

    def _login(self, transport: _Transport) -> list[str]:
        """The events that check who is calling, such as `TServer.Login.OnUserAuthenticate`."""
        in_code = self._set(transport, "authenticationmanager")
        value = transport.component.get("authenticationmanager") if transport.component is not None else None
        names = [_dotted(one.value) for one in in_code]
        if all(one.maybe for one in in_code):
            names.append(value.text if value is not None else "")
        good: list[str] = []
        for name in names:
            short = _last(name).lower()
            target = self.world.named(transport.form, name) if transport.form is not None else None
            idents = [target[0]] if target is not None else [
                ident for ident, _ in nearest(self.named.get(short, []), transport.path, lambda pair: pair[1].path)
            ]
            checks = {key: proc for ident in idents for key, proc in self.world.events.get((ident, "onuserauthenticate"), {}).items()}
            for one in self.found.settings.get("onuserauthenticate", ()):
                if one.component in (short, "") and one.owner is not None:
                    method = _last(_dotted(one.value)).lower()
                    checks.update({proc.key: proc for proc in self.world.project.methods(one.owner, method)[0]})
            accepting = {key: proc for key, proc in checks.items() if _accepts_everyone(proc)}
            self.open_logins.update(accepting)
            if not checks or accepting:
                return []
            good += [f"{proc.owner.decl.name if proc.owner is not None else proc.unit.name}.{_last(name)}.OnUserAuthenticate" for proc in checks.values()]
        return list(dict.fromkeys(good))


class _Offered(NamedTuple):
    name: str
    method: str
    params: tuple[str, ...]  # in the URL
    handler: str
    file: str
    line: int


def _urls(name: str, method: str, params: tuple[str, ...]) -> Iterator[tuple[str, str, tuple[str, ...]]]:
    prefix = _PREFIX.match(name)
    if method == "GET":
        yield "GET", name, params
    elif prefix is None:  # with quotes around it, DataSnap doesn't put `update` before the name
        yield method, f"%22{name}%22", params
    if prefix is not None:
        yield _PREFIX_METHOD[prefix.group().lower()], name[prefix.end():], params


def _methods(world: World, info: ClassInfo, events: dict[str, Proc]) -> Iterator[_Offered]:
    """The public and published methods, also those of a parent class in the project."""
    for cls, header, handlers in _declared(world, info):
        if header.kind not in ("procedure", "function") or header.message or any(handler in events for handler in handlers):
            continue  # `DataModuleCreate` is listed as the event it is
        if "override" in header.words and not any(header.name.lower() in c.declared for c in world.project.ancestors(cls)[1:]):
            continue  # of the library: `Notification`, `Loaded`
        given = [param for param in header.params if param.mode != "out"]
        # A stream, a dataset or a JSON object doesn't fit in a URL: it goes in the body of a POST
        simple = all(world.project.type_of(param.type, cls.unit).tag in ("value", "ole") for param in given)
        params = tuple(f"{{{param.name}}}" for param in given) if simple else ()
        for handler in handlers:
            yield _Offered(header.name, "GET" if simple else "POST", params, handler, cls.unit.path, header.line)


def _declared(world: World, info: ClassInfo) -> Iterator[tuple[ClassInfo, Header, list[str]]]:
    """Each public or published method that an object of this class has, and the bodies it can run."""
    hidden: set[str] = set()
    for cls in world.project.ancestors(info):
        for name, headers in cls.declared.items():
            if name in hidden:
                continue
            hidden.add(name)
            kinds = {_signature(header): header for header in reversed(headers)}
            procs = world.project.methods(info, name, exactly=True)[0]
            for signature, header in reversed(kinds.items()):
                if not any(h.visibility in ("public", "published") for h in headers if _signature(h) == signature):
                    continue
                # An overload without a body of its own must not pass for the one that has it
                bodies = [p.key for p in procs if len(kinds) == 1 or any(_signature(part.header) == signature for part in p.parts)]
                yield cls, header, bodies or [f"{cls.decl.name}.{header.name}"]


def _signature(header: Header) -> tuple[str, ...]:
    return tuple(param.type for param in header.params)


def _accepts_everyone(proc: Proc) -> bool:
    """`valid := True;` and nothing that refuses a user, as the wizard of Delphi writes it."""
    return all(_Login(part).accepts() for part in proc.parts)


class _Login:
    """What a login check can leave in its result: "true", "other", or "" where it isn't set."""

    def __init__(self, part: Routine):
        self.part = part
        names = [param.name.lower() for param in part.header.params]
        flags = [param.name.lower() for param in part.header.params if param.mode == "var" and _last(param.type) == "boolean"]
        self.flag = flags[0] if flags else "valid"
        at = names.index(self.flag) if self.flag in names else 0
        self.password = names[at - 1] if at else ""
        self.refuses = False
        self.left: set[str] = set()  # by an `Exit`

    def accepts(self) -> bool:
        ends = self._run(self.part.body, {""}) | self.left
        return not self.refuses and ends in ({"true"}, {""})

    def _run(self, body: list[Statement], now: set[str]) -> set[str]:
        for node in body:
            if not now:
                break  # after an `Exit` or a `raise`
            if isinstance(node, Assign) and _dotted(node.target).lower() in (self.flag, "result"):
                now = {"true"} if _is_true(node.value) else {"other"}
            elif isinstance(node, Branch):
                ends = [self._run(one, set(now)) for one in node.bodies]
                now = set().union(*ends, set() if node.complete and ends else now)
            elif isinstance(node, Loop):
                now = now | self._run(node.body, set(now))
            elif isinstance(node, With):
                now = self._run(node.body, now)
            elif isinstance(node, Try):
                done = self._run(node.body, set(now))
                caught = [self._run(one, now | done) for one in node.handlers]
                now = self._run(node.final or [], done.union(*caught))
            elif isinstance(node, Unread):
                self.refuses = True
            elif isinstance(node, Do):
                now = self._call(node, now)
            if not isinstance(node, Branch | Loop | With | Try):
                self._passes_on(node)
        return now

    def _call(self, node: Do, now: set[str]) -> set[str]:
        name = node.expr.name.lower() if isinstance(node.expr, Chain) else ""
        if node.raises or name == "abort":
            self.refuses = True
            return set()
        if name == "exit":
            self.left |= now
            return set()
        return now

    def _passes_on(self, statement: Statement) -> None:
        """A routine that gets the password can raise, and one that gets the flag can change it."""
        for node, *_ in _nodes([statement]):
            if isinstance(node, Chain):
                args = {_dotted(arg).lower() for part in node.parts if part.kind == "(" for arg in part.args}
                called = (node.parts[-2].name if len(node.parts) > 1 and node.parts[-1].kind == "(" else node.name).lower()
                secret = "" if _LOGS.match(called) else self.password
                self.refuses = self.refuses or bool(args & {self.flag, secret} - {""})


def _is_true(value: Expr, wanted: str = "true") -> bool:
    """`True`, `not False`, `1 = 1`, `Ok or True`"""
    if isinstance(value, Op):
        if value.op == "not" and len(value.items) == 1:
            return _is_true(value.items[0], "false" if wanted == "true" else "true")
        if value.op in ("or", "and"):
            return (any if (value.op == "or") is (wanted == "true") else all)(_is_true(item, wanted) for item in value.items)
        if value.op == "=" and wanted == "true" and len(value.items) == 2:
            one, other = value.items
            if isinstance(one, Num | Str):
                return type(one) is type(other) and one.text == other.text
            return _dotted(one) != "" and _dotted(one).lower() == _dotted(other).lower()
    return _last(_dotted(value)).lower() == wanted


def _providers(world: World, new: NewProc, info: ClassInfo, found: _Found) -> Iterator[EntryPoint]:
    """A client can send its changes to a TDataSetProvider of a server module. No code has to be written for that.

    Delphi's own TDSProviderConnection does it. There is no URL that a person would use."""
    last = world.project.ancestors(info)[-1].decl.bases
    if not last or _last(last[0]) in _NO_PROVIDERS:
        return
    for one in _components(world, info, {"tdatasetprovider"}):
        options = one.get("options")
        flags = {item.text.lower() for item in options.items} if options is not None else set()
        for setting in _set_in_code(found, one, "options"):
            words = _words(setting.value, "options")
            flags -= {"poreadonly"}
            flags |= words if GAP not in words else {"poallowcommandtext"}
            flags -= {"poreadonly"}  # it was not, before the code set it
        body: list[Statement] = []
        params: list[Param] = []
        dataset = one.name_in("dataset")
        if "poreadonly" not in flags:
            body.append(_call(one.line, one.name, "ApplyUpdates"))
        if "poallowcommandtext" in flags and dataset:
            params = [Param("CommandText", "string", written="string")]
            body += [Assign(one.line, _chain(one.line, dataset, "SQL", "Text"), Chain(one.line, "CommandText")), _call(one.line, dataset, "ExecSQL")]
        if body:
            header = Header("procedure", "ApplyUpdates", one.line, params=params, owner=info.decl.name)
            proc = new(info.unit, Routine(header, one.line, body=body, has_body=True), f"{info.decl.name}.{one.name}.ApplyUpdates", info)
            yield EntryPoint(kind="message_handler", framework=DATASNAP, handler=proc.key, file=info.unit.path, line=one.line, name=proc.qualname)


# -- components -----------------------------------------------------------------


@dataclass
class _Part:
    """A component of a class, with what the forms and declarations of its parent classes say about it."""

    name: str
    type: str
    line: int
    owners: list[ClassInfo]
    forms: list[Component]
    marks: list[Attribute]

    def get(self, name: str) -> Value | None:
        return next((value for form in self.forms if (value := form.get(name)) is not None), None)

    def name_in(self, name: str) -> str:
        value = self.get(name)
        return value.text if value is not None and value.kind == "name" else ""


def _components(world: World, info: ClassInfo, types: set[str]) -> Iterator[_Part]:
    owners = world.project.ancestors(info)
    parts: dict[str, _Part] = {}
    for cls in owners:
        for name, component in (cls.form.parts.items() if cls.form is not None else ()):
            part = parts.setdefault(name, _Part(component.name, _last(component.type.lower()), info.decl.line, owners, [], []))
            part.forms.append(component)
        for name, kind in cls.decl.fields.items():
            part = parts.setdefault(name, _Part(cls.decl.shown.get(name, name), _last(kind), info.decl.line, owners, [], []))
            part.marks = part.marks or cls.decl.marks.get(name, [])
            if cls is info:
                part.line = cls.decl.places.get(name, part.line)
    yield from (part for part in parts.values() if part.type in types)


def _set_in_code(found: _Found, part: _Part, name: str) -> list[_Setting]:
    return list({id(one): one for cls in part.owners for one in found.set_on(name, part.name, cls.unit)}.values())


def _words(value: Expr, name: str) -> set[str]:
    """The names in `Rows.AllowedActions + [List, Get..Put]`, in lower case, and a gap for what isn't one."""
    if isinstance(value, Op) and value.op in ("set", "+"):
        return {word for item in value.items for word in _words(item, name)}
    if isinstance(value, Op) and value.op == ".." and name == "allowedactions":
        order = list(_ACTIONS)
        ends = [_last(_dotted(item)).lower() for item in value.items]
        return set(order[order.index(ends[0]):order.index(ends[1]) + 1]) if set(ends) <= set(order) else {GAP}
    word = _last(_dotted(value)).lower()
    return set() if word == name else {word or GAP}


def _chain(line: int, name: str, *members: str) -> Chain:
    first, *rest = name.split(".")
    return Chain(line, first, [Part(".", line, member) for member in (*rest, *members)])


def _call(line: int, name: str, member: str) -> Do:
    chain = _chain(line, name, member)
    chain.parts.append(Part("(", line))
    return Do(line, chain)


# -- RAD Server -------------------------------------------------------------------


def _radserver(world: World, new: NewProc, found: _Found) -> Iterator[EntryPoint]:
    project = world.project
    infos = [info for unit in project.units for info in unit.classes.values() if info.decl.kind == "class"]
    named = [info for info in infos if _attribute(info.decl.attributes, "resourcename")]
    covered = {cls.key for info in named for cls in project.ancestors(info)}
    # Without the attribute the name is given where the class is registered
    for info in [*named, *(i for i in infos if i.key not in covered and (any(_is_endpoint(h) for h in i.decl.methods) or _resourceful(i)))]:
        given = _attribute(info.decl.attributes, "resourcename")
        names = union(*(_texts(world, info.unit, one.args[:1]) for one in given)) if given else NOTHING_KNOWN
        yield from _endpoints(world, info, names)
        yield from _resources(world, new, info, names, found)


def _resourceful(info: ClassInfo) -> bool:
    return any(_last(kind) in _RESOURCES for kind in info.decl.fields.values())


def _attribute(attributes: list[Attribute], name: str) -> list[Attribute]:
    return [attribute for attribute in attributes if attribute.name == name and attribute.args]


def _texts(world: World, unit: Unit, args: list[Expr]) -> Texts:
    return world.written(unit, args[0]) if args else NOTHING_KNOWN


def _is_endpoint(header: Header) -> bool:
    return header.kind == "procedure" and any(_last(param.type) == "tendpointcontext" for param in header.params)


def _paths(*pieces: Texts, root: bool = False) -> list[str | None]:
    """`orders` and `./{item}` give `/orders/{item}`. None when a part can't be read."""
    found: list[str | None] = []
    for combination in itertools.islice(itertools.product(*pieces), _MAX_PATHS):
        if any(GAP in text for text in combination) or not root and not combination[0].strip("/ "):
            path = None
        else:
            path = "".join(f"/{piece}" for text in combination for piece in text.split("/") if piece.strip() not in ("", ".")) or ("" if root else "/")
        if path not in found:
            found.append(path)
    if math.prod(len(texts) for texts in pieces) > _MAX_PATHS and None not in found:
        found.append(None)
    return found


def _route(method: str, path: str | None, handler: str, file: str, line: int) -> EntryPoint:
    return EntryPoint(
        kind="http_route", framework=RADSERVER, handler=handler, file=file, line=line, name=f"{method} {path or NOT_KNOWN}", method=method, path=path,
    )


def _endpoints(world: World, info: ClassInfo, names: Texts) -> Iterator[EntryPoint]:
    for cls, header, handlers in _declared(world, info):
        if not _is_endpoint(header):
            continue
        suffix = _attribute(header.attributes, "resourcesuffix")
        suffixes = union(*(_texts(world, cls.unit, one.args[-1:]) for one in suffix)) if suffix else ("",)
        for path in _paths(names, suffixes):
            for handler in handlers:
                yield _route(_verb(header), path, handler, cls.unit.path, header.line)


def _verb(header: Header) -> str:
    """`[EndpointMethod(TEndpointRequest.TMethod.Put)]`, or the start of the name."""
    for attribute in _attribute(header.attributes, "endpointmethod"):
        name = _last(_dotted(attribute.args[-1])).upper()
        return name if name in ("GET", "POST", "PUT", "DELETE", "PATCH", "HEAD") else "ANY"
    start = _VERB.match(header.name)
    return start.group().upper() if start is not None else "ANY"


def _resources(world: World, new: NewProc, info: ClassInfo, names: Texts, found: _Found) -> Iterator[EntryPoint]:
    """TEMSDataSetResource and TEMSFileResource answer requests by themselves."""
    for one in _components(world, info, set(_RESOURCES)):
        base: Texts = ()
        own: dict[str, Texts] = {}
        for attribute in _attribute(one.marks, "resourcesuffix"):
            text = _texts(world, info.unit, attribute.args[-1:])
            if len(attribute.args) == 1:
                base = union(base, text)
                continue
            for action in _texts(world, info.unit, attribute.args[:1]):
                own[action.lower()] = union(own.get(action.lower(), ()), text)
        base = base or NOTHING_KNOWN
        allowed = one.get("allowedactions")
        actions = {item.text.lower() for item in allowed.items} if allowed is not None else set(own)
        for setting in _set_in_code(found, one, "allowedactions"):
            actions |= _words(setting.value, "allowedactions")
        keys = one.get("keyfields")
        item = "/".join(f"{{{key.strip()}}}" for key in keys.text.split(";")) if keys is not None and keys.text.strip() else "{id}"
        for action in sorted(actions & _ACTIONS.keys(), key=list(_ACTIONS).index) + ([""] if not actions or actions - _ACTIONS.keys() else []):
            usual = tuple(f"{text}/{item}" if GAP not in text else text for text in base) if action in ("get", "put", "delete") else base
            proc = _by_itself(new, info, one, action)
            for path in _paths(names, own.get(action, usual)):
                yield _route(_ACTIONS.get(action, "ANY"), path, proc.key, info.unit.path, one.line)


def _by_itself(new: NewProc, info: ClassInfo, one: _Part, action: str) -> Proc:
    """The same calls that code would make."""
    dataset = one.name_in("dataset")
    if action and _RESOURCES[one.type] == "file":
        body = [_call(one.line, "System.IOUtils.TFile", {"list": "ReadAllBytes", "get": "ReadAllBytes", "delete": "Delete"}.get(action, "WriteAllBytes"))]
    elif not action or not dataset:
        body = [_call(one.line, one.name, "HandleRequest")]
    else:
        calls = {"post": ("Insert", "Post"), "put": ("Edit", "Post"), "delete": ("Delete",)}.get(action, ("Open",))
        body = [_call(one.line, dataset, call) for call in calls]
    shown = (action or "any action").capitalize()
    routine = Routine(Header("procedure", shown, one.line, owner=info.decl.name), one.line, body=list(body), has_body=True)
    return new(info.unit, routine, f"{info.decl.name}.{one.name}.{shown}", info)
