"""Delphi and Free Pascal: units and programs (.pas, .pp, .dpr, .lpr) and form files (.dfm, .lfm, .fmx).

Nothing is run or compiled. `DelphiAnalyzer` reads each file, and `link_delphi`
then follows every routine with the whole project at hand, because the form
file says which method a click runs and which SQL a query has.

What can't be seen is never read-only: a call that leads to no known routine or
an SQL text that can't be read is recorded as an effect to review.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator

from legacy2mcp.analysis.analyzers.base import FileResult
from legacy2mcp.analysis.analyzers.delphi.body import Body
from legacy2mcp.analysis.analyzers.delphi.forms import Component, read_form
from legacy2mcp.analysis.analyzers.delphi.project import ClassInfo, Form, Proc, Project, Unit
from legacy2mcp.analysis.analyzers.delphi.servers import DATASNAP, RADSERVER, server_entries
from legacy2mcp.analysis.analyzers.delphi.state import Route, World, value_texts
from legacy2mcp.analysis.analyzers.delphi.syntax import Header, Routine, parse
from legacy2mcp.analysis.analyzers.delphi.values import GAP
from legacy2mcp.analysis.delphi_detection import FORM_SUFFIXES
from legacy2mcp.analysis.model import (
    Analysis,
    Class,
    EntryPoint,
    Function,
    Module,
    Param,
    SideEffect,
)
from legacy2mcp.analysis.walk import SourceFile

FRAMEWORKS = ("delphi", "webbroker", DATASNAP, RADSERVER)
_PASSES = 3  # the last one records; the ones before collect what the routines tell each other
_MAX_CAPTION = 60
_MAX_CAPTIONS = 3
_NAVIGATOR_WRITES = frozenset(("nbinsert", "nbdelete", "nbedit", "nbpost", "nbapplyupdates"))
_WRITING_ACTIONS = frozenset(("tdatasetinsert", "tdatasetdelete", "tdatasetedit", "tdatasetpost", "tclientdatasetapply"))
_METHODS = {"mtget": "GET", "mtpost": "POST", "mtput": "PUT", "mtdelete": "DELETE", "mthead": "HEAD", "mtpatch": "PATCH"}
_INVISIBLE = re.compile(r"[\s\x00-\x1f\x7f-\x9f]+")


class DelphiAnalyzer:
    languages = ("delphi",)

    def analyze(self, source: SourceFile, text: str) -> FileResult:
        # The path with its extension: `Orders.pas` must not take the module name of an `Orders.js`.
        module = Module(path=source.rel, language="delphi", name=source.rel, lines=text.count("\n") + bool(text and text[-1] != "\n"))
        if source.rel.lower().endswith(FORM_SUFFIXES):
            return _form(source, module)
        file = parse(text)
        unit = Unit(source.rel, file)
        if file.errors:
            module.parse_error = f"line {file.errors[0][0]}: {file.errors[0][1]}"
        for decl in file.classes:
            if decl.name.lower() not in unit.classes:
                unit.classes[decl.name.lower()] = ClassInfo(unit, decl)
                methods = sorted({m.name for m in decl.methods})
                module.classes.append(Class(name=decl.name, line=decl.line, bases=list(decl.written_bases), methods=methods))
        for constant in file.constants:
            unit.constants.setdefault(constant.name.lower(), constant)
        for routine in file.routines:
            _add(unit, module, routine)
        for header in file.declared:
            if header.library or "external" in header.words:
                unit.headers.setdefault(header.name.lower(), header)
        for routine in file.setup:
            unit.setup.append(_new(unit, module, routine, routine.header.name))
        if file.main is not None:
            unit.main = _new(unit, module, file.main, "main")
        return FileResult(module=module, delphi=unit)


def _form(source: SourceFile, module: Module) -> FileResult:
    try:
        file = read_form(source.path.read_bytes())
    except OSError:
        module.parse_error = "the file could not be read"
        return FileResult(module=module)
    if file.binary:
        module.lines = 0
    if file.errors:
        module.parse_error = f"line {file.errors[0][0]}: {file.errors[0][1]}"
    return FileResult(module=module, delphi=Form(source.rel, file))


def _params(header: Header) -> list[Param]:
    return [Param(name=p.name, type=p.written or None, required=not p.optional) for p in header.params]


def _new(unit: Unit, module: Module, routine: Routine, qualname: str, owner: ClassInfo | None = None, outer: Proc | None = None) -> Proc:
    if qualname in unit.taken:
        qualname = f"{qualname} (line {routine.line})"
    unit.taken.add(qualname)
    function = Function(qualname=qualname, line=routine.line, end_line=routine.end_line, params=_params(routine.header))
    proc = Proc(unit, qualname, function, owner, outer, [routine])
    unit.all_procs.append(proc)
    module.functions.append(function)
    for nested in routine.nested:
        _add_nested(unit, module, proc, nested)
    return proc


def _add_nested(unit: Unit, module: Module, outer: Proc, routine: Routine) -> None:
    name = routine.header.name.lower()
    if name in outer.nested:
        outer.nested[name].parts.append(routine)
        for nested in routine.nested:
            _add_nested(unit, module, outer.nested[name], nested)
        return
    outer.nested[name] = _new(unit, module, routine, f"{outer.qualname}.{routine.header.name}", outer.owner, outer)


def _add(unit: Unit, module: Module, routine: Routine) -> None:
    header = routine.header
    owner = unit.classes.get(header.owner.rpartition(".")[2].partition("<")[0].lower()) if header.owner else None
    home = owner.procs if owner is not None else unit.procs
    name = header.name.lower() if owner is not None or not header.owner else f"{header.owner}.{header.name}".lower()
    if name in home:  # an overload, or the same routine for another platform
        home[name].parts.append(routine)
        for nested in routine.nested:
            _add_nested(unit, module, home[name], nested)
        return
    qualname = f"{header.owner}.{header.name}" if header.owner else header.name
    home[name] = _new(unit, module, routine, qualname, owner)


# -- the whole project --------------------------------------------------------


def link_delphi(results: list[FileResult], notes: list[str]) -> dict[str, list[str]]:
    """Fill in the calls, effects and entry points, and add to the notes what stays unknown.

    Gives the captions of the controls that run each handler."""
    linked = {r.module.path: r for r in results if r.delphi is not None}
    if not linked:
        return {}
    units = [r.delphi for r in linked.values() if isinstance(r.delphi, Unit)]
    forms = [r.delphi for r in linked.values() if isinstance(r.delphi, Form)]
    world = World(Project(units, forms))
    handlers, captions, entries = _form_events(world)

    def new(unit: Unit, routine: Routine, name: str, owner: ClassInfo) -> Proc:
        return _new(unit, linked[unit.path].module, routine, name, owner)

    entries += server_entries(world, new, handlers, notes)
    procs = [proc for unit in units for proc in unit.all_procs]
    for number in range(_PASSES):
        for proc in procs:
            body = Body(world, proc, recording=number == _PASSES - 1)
            world.now.summaries[proc.key] = body.run()
            if body.recording:
                proc.function.side_effects = sorted(body.effects.values(), key=lambda e: (e.line, e.kind, e.call, e.detail))
                proc.function.calls = sorted(body.calls)
                proc.function.call_sites = body.calls
                proc.pushed = body.pushed
                proc.in_memory = body.in_memory
        if number < _PASSES - 1:
            world.next_pass()
    for proc in procs:
        _unread(proc)
    entries += [_entry(proc, "message_handler") for key, proc in (handlers | world.set_in_code).items()]
    entries += [_entry(p, "message_handler") for p in procs if p.key not in handlers and p.key not in world.set_in_code and _is_message(p)]
    for unit in units:
        if unit.main is not None:
            _run_setup(unit)
            entries.append(_entry(unit.main, "cli_command"))
    entries += [entry for route in world.routes.values() for entry in _routes(world, route)]
    _shared_memory(world, procs, entries)
    called = {callee for proc in procs for callee in proc.function.calls}
    started = {entry.handler for entry in entries}
    for proc in procs:
        if proc.pushed and (proc.key in started or proc.key not in called):
            for call, line in proc.pushed:  # nobody gives this SQL a text that can be read
                proc.function.side_effects.append(SideEffect("db", "unknown", call, line))
    for entry in entries:
        result = linked[entry.file]
        result.entry_points.append(entry)
        result.frameworks.add(entry.framework)
    for result in linked.values():
        result.delphi = None
    return captions


def _shared_memory(world: World, procs: list[Proc], entries: list[EntryPoint]) -> None:
    """In a program for one user, a dataset in memory is scratch paper. In a server, all clients see it.

    One on the server class itself can be made again for each call, so only those of other modules count."""
    by_key = {proc.key: proc for proc in procs}
    for start in dict.fromkeys(entry.handler for entry in entries if entry.kind == "http_route" or entry.framework == DATASNAP):
        if start not in by_key:
            continue
        owner = by_key[start].owner
        own = {cls.key for cls in world.project.ancestors(owner)} if owner is not None else set()
        seen, todo = {start}, [start]
        while todo:
            proc = by_key[todo.pop()]
            for ident, (call, line) in proc.in_memory.items():
                component = world.component(ident)
                name = component.name if component is not None else ""
                if ident.rpartition(".")[0] in own or any(e.call == call and e.line == line and e.kind == "db" for e in proc.function.side_effects):
                    continue
                proc.function.side_effects.append(SideEffect("db", "write", call, line, name, "update"))
            for callee in proc.function.calls:
                if callee in by_key and callee not in seen:
                    seen.add(callee)
                    todo.append(callee)


def _is_message(proc: Proc) -> bool:
    declared = proc.owner.declared.get(proc.header.name.lower(), []) if proc.owner is not None and proc.outer is None else []
    return any(header.message for header in [proc.header, *declared])


def _unread(proc: Proc) -> None:
    """A syntax error inside a routine can hide anything."""
    effects = proc.function.side_effects
    if any(e.kind == "unresolved" and e.verb == "parse error" for e in effects):
        return
    for line, _ in proc.unit.file.errors:
        if any(part.line <= line <= part.end_line for part in proc.parts):
            effects.append(SideEffect("unresolved", "unknown", "code that could not be parsed", line, verb="parse error"))
            return


def _run_setup(program: Unit) -> None:
    """A program first runs the initialization of every unit it uses, directly or not."""
    assert program.main is not None
    seen = {program.path}
    todo = [program]
    while todo:
        unit = todo.pop()
        for proc in unit.setup:
            program.main.function.call_sites.setdefault(proc.key, program.main.function.line)
        for used in unit.uses:
            if used.path not in seen:
                seen.add(used.path)
                todo.append(used)
    program.main.function.calls = sorted(program.main.function.call_sites)


def _entry(proc: Proc, kind: str) -> EntryPoint:
    function = proc.function
    name = function.qualname if kind != "cli_command" else proc.unit.path.rpartition("/")[2]
    return EntryPoint(kind=kind, framework="delphi", handler=proc.key, file=proc.unit.path, line=function.line, name=name)


def _form_events(world: World) -> tuple[dict[str, Proc], dict[str, list[str]], list[EntryPoint]]:
    """A form property is an event when its value names a method of the form's class or of a parent class."""
    project = world.project
    handlers: dict[str, Proc] = {}
    captions: dict[str, list[str]] = {}
    missing: dict[tuple[str, str], EntryPoint] = {}
    actions: list[tuple[str, Form, str, str]] = []
    for ident, place in world.placed():
        owner = place.form.owner
        assert owner is not None
        component = place.component
        for prop in component.properties:
            name = prop.name.lower()
            if prop.value.kind == "items" and name == "actions":
                _form_routes(world, place.form, component, prop.value.parts)
            if prop.value.kind != "name":
                continue
            text = prop.value.text
            if name == "action":
                actions.append((ident, place.form, text, _caption(component)))
                continue
            procs = project.methods(owner, text.rpartition(".")[2].lower())[0]
            for proc in procs:
                world.add_event(ident, name, proc)
                handlers[proc.key] = proc
                if name in ("onclick", "onexecute", "ondblclick") and (caption := _caption(component)):
                    captions.setdefault(proc.key, []).append(caption)
            if not procs and name.startswith(("on", "before", "after")) and text.lower() not in ("nil", "true", "false"):
                line = component.line if place.form.file.binary else prop.line
                shown = f"{owner.decl.name}.{text}"
                missing.setdefault((place.form.path, text.lower()), EntryPoint(
                    kind="message_handler", framework="delphi", handler=shown, file=place.form.path, line=max(line, 1), name=shown,
                ))
    for ident, form, name, caption in actions:
        target = world.named(form, name)
        if target is None:
            continue
        for proc in list(world.events.get((world.one(target[0]), "onexecute"), {}).values()):
            world.add_event(ident, "onclick", proc)
            if caption:
                captions.setdefault(proc.key, []).append(caption)
    return handlers, captions, list(missing.values())


# In FireMonkey the caption of a button is its `Text`. In an edit box that is what the user typed.
_HAS_LABEL = re.compile(r"button|menu|action|label|item|check|radio|switch|tab", re.I)
_SENSITIVE = re.compile(
    r"://|(?:password|passwd|pwd|passwort|senha|clave|token|secret|api.?key|authorization)\w{0,40}\s{0,20}[=:]\s*\S"
    r"|(?:\b|_)(?:user[ _]?id|uid|data source|server|host)\s*[=:]\s*\S|\bbearer\s+\S", re.I,
)


def _caption(component: Component) -> str:
    """The text on a button. It comes from a file and is only ever shown."""
    value = component.get("caption") or (component.get("text") if _HAS_LABEL.search(component.type) else None)
    if value is None or value.kind != "text":
        return ""
    text = _INVISIBLE.sub(" ", value.text.replace("&&", "\0").replace("&", "").replace("\0", "&"))
    text = "".join(c for c in text if unicodedata.category(c) not in ("Cf", "Cs", "Co", "Cn", "Zl", "Zp")).strip()
    if _SENSITIVE.search(value.text) or _SENSITIVE.search(text):  # `Pass&word: x` is shown as `Password: x`
        return ""
    return text if len(text) <= _MAX_CAPTION else text[:_MAX_CAPTION - 1].rstrip() + "…"


# -- WebBroker ----------------------------------------------------------------


def _form_routes(world: World, form: Form, module: Component, items: list) -> None:
    """`Actions = < item Name = ... PathInfo = '/orders' MethodType = mtGet OnAction = ... end >`"""
    owner = form.owner
    assert owner is not None
    for number, item in enumerate(items):
        given = {p.name.lower(): p for p in item}
        if not given.keys() & {"pathinfo", "onaction", "producer", "methodtype", "default"}:
            continue
        line = min((p.line for p in item), default=module.line) if not form.file.binary else 1
        route = Route(form.path, max(line, 1), owner.unit.path, module=owner)
        route.path = value_texts(given["pathinfo"].value) if "pathinfo" in given else ("",)
        route.method = value_texts(given["methodtype"].value) if "methodtype" in given else ()
        if "onaction" in given:
            text = given["onaction"].value.text
            route.handlers = world.project.methods(owner, text.lower())[0]
            if not route.handlers:
                route.missing = f"{owner.decl.name}.{text}"
        for name in ("producer", "producercontent"):
            if name in given:
                route.producer = f"{owner.decl.name}.{given[name].value.text}"
        world.routes[f"{form.path}|{number}|{line}"] = route


def _routes(world: World, route: Route) -> Iterator[EntryPoint]:
    methods = {_METHODS.get(text.lower(), "ANY") for text in route.method} or {"ANY"}
    method = methods.pop() if len(methods) == 1 else "ANY"
    before = world.form_events(route.module, ("beforedispatch",)) if route.module is not None else []
    handlers = list({proc.key: proc for proc in route.handlers})
    for proc in route.handlers:
        for guard in before:
            proc.function.call_sites.setdefault(guard.key, proc.function.line)
        proc.function.calls = sorted(proc.function.call_sites)
    for path in dict.fromkeys(route.path) or ("",):
        known = GAP not in path
        shown = "/" + path.strip().lstrip("/") if known else "(path not known)"
        for handler in handlers or [route.missing or route.producer or "(no handler)"]:
            yield EntryPoint(
                kind="http_route", framework="webbroker", handler=handler, file=route.file, line=route.line, name=f"{method} {shown}",
                method=method, path=shown if known else None, middleware=[proc.qualname for proc in before],
            )


# -- after the flows are traced -------------------------------------------------


def finish_delphi(analysis: Analysis, captions: dict[str, list[str]]) -> None:
    """Leave out the entry points with nothing to report, and put the caption of a button next to its handler.

    This runs when the risk of each flow is known, so a caption can't change it."""
    if not any(m.language == "delphi" for m in analysis.modules):
        return
    pairs = list(zip(analysis.entry_points, analysis.flows, strict=True))
    ours = [(e, f) for e, f in pairs if e.framework == "delphi"]
    _count_unreached(analysis)
    quiet = {id(e) for e, f in ours if not f.resources and f.risk == "read_only"}
    if quiet:
        analysis.entry_points = [e for e, _ in pairs if id(e) not in quiet]
        analysis.flows = [f for e, f in pairs if id(e) not in quiet]
        analysis.scan.notes.append(f"{len(quiet)} of {len(ours)} Delphi entry points are not listed: no side effect was found in them.")
    for flow in analysis.flows:
        found = list(dict.fromkeys(captions.get(flow.handler, ()))) if flow.framework == "delphi" else []
        if found:
            more = ", …" if len(found) > _MAX_CAPTIONS else ""
            flow.name = f"{flow.name} ({', '.join(f'“{c}”' for c in found[:_MAX_CAPTIONS])}{more})"


def _count_unreached(analysis: Analysis) -> None:
    """Code with an effect that no entry point leads to would otherwise go unmentioned."""
    functions = {f"{m.path}::{f.qualname}": f for m in analysis.modules if m.language == "delphi" for f in m.functions}
    todo = [e.handler for e in analysis.entry_points if e.handler in functions]
    reached = set(todo)
    while todo:
        for callee in functions[todo.pop()].calls:
            if callee in functions and callee not in reached:
                reached.add(callee)
                todo.append(callee)
    count = sum(key not in reached and any(e.op != "read" for e in f.side_effects) for key, f in functions.items())
    if count:
        noun = "routine" if count == 1 else "routines"
        analysis.scan.notes.append(f"{count} Delphi {noun} with side effects: no entry point that leads there was found.")


def scan_notes(results: list[FileResult]) -> list[str]:
    """What the analyzer saw but doesn't follow. Read before `link_delphi`, which lets go of the files."""
    units = [r.delphi for r in results if isinstance(r.delphi, Unit)]
    forms = [r.delphi for r in results if isinstance(r.delphi, Form)]
    classes = {name for unit in units for name in unit.classes}
    includes = {name.lower() for unit in units for _, name in unit.file.includes}
    alone = sum(form.file.root is not None and form.file.root.type.lower() not in classes for form in forms)
    controls = sum(_writes_alone(c) for form in forms if form.file.root is not None for c in form.file.root.walk())
    notes = []
    if includes:
        notes.append(f"{_count(len(includes), 'Pascal include file')} ({{$I ...}}) not followed: a routine that includes one is never read-only.")
    if alone:
        notes.append(f"{_count(alone, 'form file')} without a Pascal class in this project (C++Builder, or a missing unit): handlers not listed.")
    if controls:
        notes.append(f"{_count(controls, 'form control')}, such as TDBNavigator, can change data without any code: not listed as entry points.")
    return notes


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}{'' if number == 1 else 's'}"


def _writes_alone(component: Component) -> bool:
    kind = component.type.lower()
    if kind == "tdbnavigator":
        visible = component.get("VisibleButtons")
        return visible is None or any(item.text.lower() in _NAVIGATOR_WRITES for item in visible.items)
    return kind in _WRITING_ACTIONS
