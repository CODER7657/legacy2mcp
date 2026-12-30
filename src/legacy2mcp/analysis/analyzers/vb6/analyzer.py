"""VB6 and VBA: forms, modules and classes exported as .frm, .bas and .cls files.

Nothing is run or compiled. `Vb6Analyzer` reads each file, and `link_vb6` then
goes through every procedure with the whole project at hand, because a VB file
names neither the module a call goes to nor the type of a shared variable.

What can't be seen is never read-only: a call that leads to no known procedure,
an object without a known type or an SQL text that can't be read is recorded as
an effect to review.
"""

from __future__ import annotations

from collections.abc import Iterator

from legacy2mcp.analysis.analyzers.base import FileResult
from legacy2mcp.analysis.analyzers.vb6 import api
from legacy2mcp.analysis.analyzers.vb6.body import Body, macro_name
from legacy2mcp.analysis.analyzers.vb6.project import Proc, Project, Vb6Unit
from legacy2mcp.analysis.analyzers.vb6.syntax import Procedure, parse
from legacy2mcp.analysis.model import Analysis, Class, EntryPoint, Function, Module, Param
from legacy2mcp.analysis.walk import SourceFile


class Vb6Analyzer:
    languages = ("vb6",)

    def analyze(self, source: SourceFile, text: str) -> FileResult:
        suffix = source.rel[source.rel.rfind("."):]
        file = parse(text, suffix)
        stem = source.rel.rsplit("/", 1)[-1][: -len(suffix)]
        if file.form_type in ("Access.Form", "Access.Report"):
            stem = f"{file.form_type[7:]}_{stem}"
        unit = Vb6Unit(source.rel, file.name or stem, file)
        # The path with its extension: `Utils.bas` must not take the module name of a `Utils.js`.
        module = Module(path=source.rel, language="vb6", name=source.rel, lines=text.count("\n") + bool(text and text[-1] != "\n"))
        if file.errors:
            line, message = file.errors[0]
            module.parse_error = f"line {line}: {message}"
        for part in file.procedures:
            key = (part.name.lower(), part.kind)
            if key in unit.procs:
                unit.procs[key].parts.append(part)
                continue
            accessor = f" ({part.kind.title()})" if part.kind in ("get", "let", "set") else ""
            function = Function(
                qualname=f"{unit.name}.{part.name}{accessor}", line=part.line, end_line=part.end_line, params=_params(part),
            )
            unit.procs[key] = Proc(unit, [part], function)
            module.functions.append(function)
        if file.kind != "module":
            module.classes.append(Class(name=unit.name, line=1, bases=list(file.implements),
                                        methods=sorted({p.name for p in file.procedures})))
        return FileResult(module=module, vb6=unit)


def _params(part: Procedure) -> list[Param]:
    return [Param(name=p.name, type=p.type, required=not (p.optional or p.param_array)) for p in part.params]


# -- the whole project --------------------------------------------------------


def link_vb6(results: list[FileResult]) -> None:
    """Fill in the calls, effects and entry points of every VB file."""
    linked = [r for r in results if r.vb6 is not None]
    if not linked:
        return
    units = [r.vb6 for r in linked if r.vb6 is not None]
    project = Project(units)
    for unit in units:
        _late_bound_fields(project, unit)
    project.share_globals(units)
    for unit in units:
        for proc in unit.procs.values():
            Body(project, proc).run()
    vb6 = any(u.lists_controls for u in units)
    for result in linked:
        unit = result.vb6
        if unit is None:
            continue
        result.entry_points = list(_entry_points(project, unit, "vb6" if vb6 else "vba"))
        result.frameworks |= {e.framework for e in result.entry_points}
    for text, path, line, procs in project.jobs:
        owner = next(r for r in linked if r.module.path == path)
        name = macro_name(text)
        for handler, shown in [(p.key, p.function.qualname) for p in procs] or [(name, name or "a macro")]:
            owner.entry_points.append(EntryPoint(
                kind="scheduled_job", framework="vb6" if vb6 else "vba", handler=handler, file=path, line=line, name=shown,
            ))
    for result in linked:
        result.vb6 = None


def _late_bound_fields(project: Project, unit: Vb6Unit) -> None:
    """`Private xl As Object` and, somewhere in the module, `Set xl = CreateObject("Excel.Application")`."""
    untyped = {name for name, tag in unit.fields.items() if tag is None}
    if untyped:
        for proc in unit.procs.values():
            Body(project, proc)._walk()


def _entry_points(project: Project, unit: Vb6Unit, dialect: str) -> Iterator[EntryPoint]:
    listed = unit.lists_controls
    has_events = unit.is_form or unit.is_document
    events = {v.name.lower() for v in unit.file.variables if v.with_events}
    if listed:
        events |= {c.name.lower() for c in unit.file.controls}
        events |= {"form", "mdiform", "usercontrol", "propertypage", "userdocument"}
    interfaces = {name.lower().rsplit(".", 1)[-1] for name in unit.file.implements}
    form_dialect = "vb6" if listed else "vba" if unit.file.kind == "form" or has_events else dialect
    for (name, kind), proc in unit.procs.items():
        part = proc.parts[0]
        source, _, event = name.rpartition("_")
        if proc.key in project.handlers:
            yield _entry(proc, "message_handler", form_dialect)
        elif kind == "sub" and source and _is_handler(name, source, event, events, interfaces, listed, has_events, project, proc):
            yield _entry(proc, "message_handler", form_dialect)
        elif kind not in ("sub", "function") or unit.file.kind != "module" and not unit.is_document:
            continue
        elif name in api.STARTUP_MACROS or name == "main" and unit.file.kind == "module":
            yield _entry(proc, "cli_command", dialect)
        elif part.visibility == "public":
            free = kind == "sub" and all(p.optional or p.param_array for p in part.params)
            if free or proc.key not in project.called and unit.file.kind == "module":
                yield _entry(proc, "cli_command", dialect)


def _is_handler(
    name: str, source: str, event: str, events: set[str], interfaces: set[str], listed: bool, has_events: bool,
    project: Project, proc: Proc,
) -> bool:
    if source in events or listed and any(name.startswith(e + "_") for e in events):
        return True
    if listed or not has_events or source in interfaces:
        return False
    # The file doesn't list its controls. A name like an event's that nothing calls is taken for one.
    return event in api.EVENTS or proc.key not in project.called


def _entry(proc: Proc, kind: str, framework: str) -> EntryPoint:
    return EntryPoint(kind=kind, framework=framework, handler=proc.key, file=proc.unit.path, line=proc.function.line,
                      name=proc.function.qualname, params=list(proc.function.params) if kind == "cli_command" else [])


def drop_quiet_entry_points(analysis: Analysis) -> None:
    """Most event handlers only touch the form. Those with nothing to report are counted, not listed."""
    pairs = [(e, f, e.framework in ("vb6", "vba")) for e, f in zip(analysis.entry_points, analysis.flows, strict=True)]
    kept = [(e, f) for e, f, is_vb in pairs if not is_vb or f.resources or f.risk != "read_only"]
    if not any(is_vb for _, _, is_vb in pairs) and not any(m.language == "vb6" for m in analysis.modules):
        return
    _count_unreached(analysis)
    if len(kept) == len(pairs):
        return
    total = sum(is_vb for _, _, is_vb in pairs)
    analysis.entry_points = [e for e, _ in kept]
    analysis.flows = [f for _, f in kept]
    analysis.scan.notes.append(
        f"{len(pairs) - len(kept)} of {total} VB6/VBA entry points are not listed: no side effect was found in them."
    )


def _count_unreached(analysis: Analysis) -> None:
    """Code with an effect that no entry point leads to would otherwise go unmentioned."""
    functions = {f"{m.path}::{f.qualname}": f for m in analysis.modules if m.language == "vb6" for f in m.functions}
    todo = [e.handler for e in analysis.entry_points if e.handler in functions]
    reached = set(todo)
    while todo:
        for callee in functions[todo.pop()].calls:
            if callee in functions and callee not in reached:
                reached.add(callee)
                todo.append(callee)
    count = sum(any(e.op != "read" for e in f.side_effects) for key, f in functions.items() if key not in reached)
    if count:
        noun = "procedure" if count == 1 else "procedures"
        analysis.scan.notes.append(f"{count} VB6/VBA {noun} with side effects: no entry point that leads there was found.")
