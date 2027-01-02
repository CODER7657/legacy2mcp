"""
`legacy2mcp analyze` pipeline: walk -> parse -> cross-module resolution.

Later milestones append stages (graph, flows, risk, AI enrichment, ...);
each one adds a section to the same `Analysis` object.
"""

from __future__ import annotations

import importlib.metadata
import re
from collections.abc import Callable, Collection, Iterable
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

from legacy2mcp._url_userinfo import strip_url_userinfo
from legacy2mcp.analysis import frameworks as fw_detect
from legacy2mcp.analysis.analyzers import Analyzer, FileResult, Mount, default_analyzers
from legacy2mcp.analysis.analyzers.abl.analyzer import link_abl
from legacy2mcp.analysis.analyzers.base import NestJSGlobalPrefix
from legacy2mcp.analysis.analyzers.delphi.analyzer import finish_delphi, link_delphi, scan_notes
from legacy2mcp.analysis.analyzers.php.analyzer import link_php
from legacy2mcp.analysis.analyzers.python.analyzer import join_route, normalize_path
from legacy2mcp.analysis.analyzers.vb6.analyzer import drop_quiet_entry_points, link_vb6
from legacy2mcp.analysis.flows import trace_flows
from legacy2mcp.analysis.graph import Resolver, build_graph
from legacy2mcp.analysis.orchestration import build_orchestration, find_multimodal
from legacy2mcp.analysis.roadmap import build_roadmap
from legacy2mcp.analysis.tools import propose_tools
from legacy2mcp.analysis.model import RISK_LEVELS, Analysis, EntryPoint, LanguageStats, Module, Param, ScanInfo, Summary
from legacy2mcp.analysis.walk import read_source_text, walk

_HTTP_VERBS = ("get", "post", "put", "patch", "delete")
_MAX_BLUEPRINT_PLACES = 1000


def run_analysis(
    root: str | Path,
    exclude: list[str] | None = None,
    include_tests: bool = False,
    analyzers: list[Analyzer] | None = None,
) -> Analysis:
    root_path = Path(root).resolve()
    walked = walk(root_path, exclude=exclude, include_tests=include_tests)
    by_language: dict[str, Analyzer] = {}
    for analyzer in analyzers or default_analyzers():
        for lang in analyzer.languages:
            by_language[lang] = analyzer

    results: list[FileResult] = []
    unparsed: dict[str, int] = {}
    for source in walked.files:
        try:
            text = read_source_text(source.path, source.language)
        except OSError:  # permissions, or deleted since the walk: count it, don't abort
            walked.excluded["unreadable"] = walked.excluded.get("unreadable", 0) + 1
            continue
        analyzer = by_language.get(source.language)
        if analyzer is None:
            # Counted in the summary (size, languages) but not parsed.
            unparsed[source.language] = unparsed.get(source.language, 0) + 1
            lines = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
            results.append(FileResult(module=Module(path=source.rel, language=source.language,
                                                    name=source.rel.rsplit(".", 1)[0], lines=lines)))
            continue
        results.append(analyzer.analyze(source, text))

    notes = [
        f"{count} {lang} file(s) counted but not parsed: install the analyze extra "
        f"(pip install \"legacy2mcp[analyze]\") for tree-sitter support."
        for lang, count in sorted(unparsed.items())
    ]
    link_php(results)
    link_abl(results)
    link_vb6(results)
    notes += scan_notes(results)
    captions = link_delphi(results, notes)
    modules = [r.module for r in results]
    # Analyzers record each outbound URL with whatever userinfo the source
    # literal carries. Strip that userinfo here, once, before any graph,
    # flow, risk reason or report text is derived from a detail. These are
    # the same module objects the later stages read, so assigning `detail`
    # in place is the intended mechanism.
    for module in modules:
        for function in module.functions:
            for effect in function.side_effects:
                effect.detail = strip_url_userinfo(effect.detail)
    mounts = [m for r in results for m in r.mounts]
    _apply_cli_groups(results)
    _apply_flask_blueprints(results)
    entry_points = [e for r in results for e in r.entry_points]
    tables = {id(ep): table for r in results for ep, table in r.route_tables}
    entry_points = _apply_mounts(entry_points, mounts, modules, tables)
    entry_points = _apply_nestjs_global_prefixes(
        entry_points,
        [
            config
            for result in results
            for config in result.nestjs_global_prefixes
        ],
    )
    entry_points = _apply_cfml_application_guard(
        entry_points,
        [guard for result in results for guard in result.cfml_application_guard],
    )
    resolver = Resolver(modules)
    _drop_visible_procedure_calls(modules, resolver)
    entry_points = _resolve_handlers(entry_points, resolver)
    entry_points = [_locate_params(e) for e in entry_points]
    entry_points.sort(key=lambda e: (e.kind, e.path or "", e.method or "", e.name, e.file, e.line))

    frameworks = set(fw_detect.from_manifests(root_path))
    for r in results:
        frameworks |= r.frameworks

    analysis = Analysis(
        project=root_path.name,
        scan=ScanInfo(
            included_files=len(results),
            excluded=dict(sorted(walked.excluded.items())),
            ignore_files=walked.ignore_files,
            exclude_patterns=list(exclude or []),
            notes=notes,
        ),
        modules=modules,
        entry_points=entry_points,
        graph=build_graph(modules, resolver),
        meta={
            "legacy2mcp_version": _version(),
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "ai": False,
        },
    )
    analysis.flows = trace_flows(analysis)
    drop_quiet_entry_points(analysis)
    finish_delphi(analysis, captions)
    analysis.tools = propose_tools(analysis)
    analysis.orchestration = build_orchestration(analysis)
    analysis.multimodal = find_multimodal(analysis)
    analysis.roadmap = build_roadmap(analysis)
    analysis.summary = summarize(analysis, frameworks)
    return analysis


def summarize(analysis: Analysis, frameworks: set[str]) -> Summary:
    languages: dict[str, LanguageStats] = {}
    effects: dict[str, int] = {}
    functions = 0
    for m in analysis.modules:
        stats = languages.setdefault(m.language, LanguageStats())
        stats.files += 1
        stats.lines += m.lines
        functions += len(m.functions)
        for f in m.functions:
            for e in f.side_effects:
                effects[e.kind] = effects.get(e.kind, 0) + 1
    return Summary(
        files=len(analysis.modules),
        lines=sum(m.lines for m in analysis.modules),
        languages=dict(sorted(languages.items())),
        frameworks=sorted(frameworks),
        entry_points=len(analysis.entry_points),
        functions=functions,
        side_effects=dict(sorted(effects.items())),
        flows=len(analysis.flows),
        risk={level: sum(1 for f in analysis.flows if f.risk == level) for level in RISK_LEVELS},
    )


def _version() -> str:
    try:
        return importlib.metadata.version("legacy2mcp")
    except importlib.metadata.PackageNotFoundError:  # pragma: no cover
        return "unknown"


_DEMO_DIRS = {"demo", "demos", "doc", "docs", "docs_src", "example", "examples", "sample", "samples"}


def _python_modules(files: Iterable[str]) -> dict[str, str]:
    """`shop/orders` -> `shop/orders.py`, and a package -> its `__init__.py`."""
    return {path.removesuffix(".py").removesuffix("/__init__"): path for path in files}


def _module_finder(files: Collection[str]) -> Callable[[str, str], str | None]:
    """Looks up the file a Python file gets when it imports a module."""
    modules = _python_modules(files)
    src_dirs = {path[: path.rindex("src/") + 4] for path in files if "/src/" in f"/{path}"}

    def module_file(importer: str, module: str) -> str | None:
        """The file `importer` gets for `import module`: from the closest folder above it that
        isn't a package, as Python finds a script's neighbours, else from the only `src/` that has it."""
        name = module.replace(".", "/")
        folders = [importer[: i + 1] for i, char in enumerate(importer) if char == "/"][::-1] + [""]
        near = [folder for folder in folders if folder + name in modules]
        found = [folder for folder in near if f"{folder}__init__.py" not in files] or near
        if not found and len(found := [folder for folder in src_dirs if folder + name in modules]) != 1:
            return None
        return modules[found[0] + name]

    return module_file


def _is_demo(file: str, target: str, files: Collection[str]) -> bool:
    """Whether `file` is an example that uses the program in `target`: it doesn't rename its
    commands or add routes to it. `docs` inside a package is no example."""
    folders = file.split("/")[:-1]
    return any(folder in _DEMO_DIRS and folder not in target.split("/")
               and not all(f"{'/'.join(folders[:end])}/__init__.py" in files for end in (i, i + 1))
               for i, folder in enumerate(folders))


def _apply_cli_groups(results: list[FileResult]) -> None:
    """Name click/typer commands with the group path `add_command` and other files
    give them: `cli.add_command(apps, "x")` in main.py makes the commands on `apps`
    `cli x ...`, whatever apps.py calls the group. When a group is attached in two
    places, or another file uses it in a way that isn't followed, its commands and
    those of the groups below it keep the names their own file gave. Not noticed: a
    group its own file hands out (`def get(): return apps`), and a loop over modules
    that only import their group."""
    files = {r.module.path: r for r in results if r.module.language == "python"}
    if not any(r.cli.commands for r in files.values()):
        return
    modules = _python_modules(files)
    module_file = _module_finder(files)

    def locate(file: str, ref: str | None) -> tuple[str, str] | None:
        """(file, variable) of the group `ref` names in `file`, through imports and re-exports."""
        seen = set()
        while ref and (file, ref) not in seen:
            seen.add((file, ref))
            if ref in files[file].cli.groups:
                return (file, ref) if files[file].cli.groups[ref] else None
            head, _, rest = ref.partition(".")
            target = files[file].cli.imports.get(head, "")
            module, _, ref = (f"{target}.{rest}" if rest else target).rpartition(".")
            if not module or (found := module_file(file, module)) is None:
                return None
            file = found
        return None

    # files a group can be reached from by following imports; the rest needn't be searched
    importers: dict[str, set[str]] = {}
    for file, r in files.items():
        for target in {*r.cli.imports.values(), *(f"{star}.*" for star in r.cli.stars)}:
            for module in (target, target.rpartition(".")[0]):
                if module and (found := module_file(file, module)):
                    importers.setdefault(found, set()).add(file)
    todo = [file for file, r in files.items() if r.cli.groups]
    reach = set(todo)
    while todo:
        new = importers.get(todo.pop(), set()) - reach
        reach |= new
        todo.extend(new)
    by_name: dict[str, list[str]] = {}  # last part of a module's path -> such modules
    for module, file in modules.items():
        if file in reach:
            by_name.setdefault(module.rpartition("/")[2], []).append(module)

    def maybe(file: str, ref: str, seen: set[tuple[str, str]], whole: list[str]) -> set[tuple[str, str]]:
        """Every group `ref` could name in `file`, also through a star import."""
        if file not in reach or (file, ref) in seen:
            return set()
        seen.add((file, ref))
        if ref in files[file].cli.groups:
            return {(file, ref)}
        head, _, rest = ref.partition(".")
        if target := files[file].cli.imports.get(head):
            return maybe_imported(file, f"{target}.{rest}" if rest else target, seen, whole)
        return {group for star in files[file].cli.stars for group in maybe_imported(file, f"{star}.{ref}", seen, whole)}

    def maybe_imported(file: str, target: str, seen: set[tuple[str, str]], whole: list[str]) -> set[tuple[str, str]]:
        """Like `maybe` for a qualified name; one we can't find is any file whose path ends
        like it. If the name is a module instead, that is added to `whole`."""
        module, _, ref = target.rpartition(".")
        if found := module_file(file, module) if module else None:
            groups = maybe(found, ref, seen, whole)
        else:
            path = module.replace(".", "/")
            groups = {group for other in by_name.get(path.rpartition("/")[2], ()) if f"/{other}".endswith(f"/{path}")
                      for group in maybe(modules[other], ref, seen, whole)}
        if not groups and (found := module_file(file, target)):
            whole.append(found)
        return groups

    def all_groups(lookup: Callable[..., set[tuple[str, str]]], file: str, name: str) -> set[tuple[str, str]]:
        """Every group a name could stand for, looked up with one of the two above. A module
        stands for all its groups, and a package also for those it imports."""
        seen: set[tuple[str, str]] = set()
        whole: list[str] = []
        done: set[str] = set()
        groups = lookup(file, name, seen, whole)
        while whole:
            if (found := whole.pop()) in done:
                continue
            done.add(found)
            cli = files[found].cli
            for ref in (*cli.groups, *(cli.imports if found.endswith("__init__.py") else ())):
                groups |= maybe(found, ref, seen, whole)
            for star in cli.stars:
                groups |= maybe_imported(found, star, seen, whole)
        return groups

    # group -> (parent, name) of each place that attaches it, or None for one that can't be followed
    attached: dict[tuple[str, str], set[tuple[tuple[str, str], str] | None]] = {}
    # (parent, name) -> its children: click keeps only the last of two with one name
    children: dict[tuple[tuple[str, str] | None, str | None], set[object]] = {}
    unread: dict[tuple[str, str], set[tuple[str, str]]] = {}  # (folder, target) -> its groups
    for file, r in files.items():
        for child, parent, name in r.cli.attached:
            if (group := locate(file, child)) is None:
                for group in all_groups(maybe, file, child):
                    if not _is_demo(file, group[0], files):
                        attached.setdefault(group, set()).add(None)
                continue
            if _is_demo(file, group[0], files):
                continue
            declared, own_name = files[group[0]].cli.groups[group[1]]
            name = name or own_name
            up = locate(file, parent)
            if file == group[0] and declared and (parent, name) != (declared, own_name):
                up = None  # an alias next to its own `@cli.group("apps")`
            attached.setdefault(group, set()).add((up, name) if up and name else None)
            children.setdefault((up, name), set()).add(group)
        for target in r.cli.unread:
            key = (file.rpartition("/")[0], target)
            if key not in unread:
                unread[key] = all_groups(maybe_imported, file, target)
            for group in unread[key]:
                if not _is_demo(file, group[0], files):
                    attached.setdefault(group, set()).add(None)
        for var, parent, name in r.cli.declared:
            children.setdefault((locate(file, parent), name), set()).add((file, var))
        for ep, parent, name in r.cli.commands:
            children.setdefault((locate(file, parent), name), set()).add(ep.handler)

    def path_of(group: tuple[str, str] | None) -> list[str] | None:
        path: list[str] = []
        seen = set()
        while group is not None and group not in seen:
            seen.add(group)
            parent, name = files[group[0]].cli.groups[group[1]]
            if group in attached:
                place = next(iter(attached[group]))
                if place is None or len(attached[group]) > 1 or len(children[place]) > 1:
                    return None
                group, name = place
            elif parent is None:
                return path
            else:
                group = locate(group[0], parent)
            path.insert(0, name)
        return None

    for file, r in files.items():
        for ep, group, command in r.cli.commands:
            path = path_of(locate(file, group))
            if path is not None:
                ep.name = " ".join(["cli", *path, command])


def _apply_flask_blueprints(results: list[FileResult]) -> None:
    """Give Flask routes the URL their blueprint is registered at. The prefix in
    `register_blueprint(bp, url_prefix="/v1")` replaces the blueprint's own one, a
    blueprint registered on another one comes after its prefix, and one registered in
    two places serves its routes at both. A registration in an example app is skipped,
    and so is one whose place can't be told: the prefix can't be read, or the parent may
    be one of several or has no known place itself. When none is left, the blueprint's
    own prefix is used."""
    files = {r.module.path: r for r in results if r.module.language == "python"}
    if not any(r.blueprints.routes for r in files.values()):
        return
    module_file = _module_finder(files)

    def locate(file: str, ref: str | None) -> tuple[str, str] | None:
        """(file, variable) of the blueprint `ref` names in `file`, through imports and re-exports."""
        seen = set()
        while ref and (file, ref) not in seen:
            seen.add((file, ref))
            module, _, var = ref.rpartition(".")
            if module:
                if (found := module_file(file, module)) is None:
                    return None
                file = found
            if var in files[file].blueprints.own:
                return (file, var)
            ref = files[file].blueprints.imports.get(var)
        return None

    # blueprint -> (blueprint it is registered on or None for the app, prefix the call
    # gives) of each registration, or None for one that can't be followed
    places: dict[tuple[str, str], list[tuple[tuple[str, str] | None, str | None] | None]] = {}
    for file, r in files.items():
        for child, parents, readable, prefix in r.blueprints.registered:
            blueprint = locate(file, child)
            if blueprint and not _is_demo(file, blueprint[0], files):
                found = {locate(file, parent) for parent in parents} or {None}
                known = readable and len(found) == 1
                places.setdefault(blueprint, []).append((found.pop(), prefix) if known else None)

    served_at: dict[tuple[str, str], list[str]] = {}

    def prefixes_of(blueprint: tuple[str, str]) -> list[str]:
        """Every prefix the blueprint is served at, or its own one when that isn't known."""
        if blueprint in served_at:
            return served_at[blueprint]
        found: list[str] = []
        todo = [(blueprint, "")]
        seen = set(todo)
        while todo:
            current, below = todo.pop(0)
            for place in places.get(current, [(None, None)]):
                if place is None:
                    continue
                parent, given = place
                prefix = files[current[0]].blueprints.own[current[1]] if given is None else given
                if prefix is None:
                    continue
                prefix = join_route(prefix, below) if prefix and below else prefix or below
                if parent is None:
                    found.append(prefix)
                elif (parent, prefix) not in seen:
                    seen.add((parent, prefix))
                    todo.append((parent, prefix))
            if len(seen) > _MAX_BLUEPRINT_PLACES:  # a cycle, or not a real app
                found = []
                break
        own = files[blueprint[0]].blueprints.own[blueprint[1]]
        if not found and own is not None:
            found = [own]
        served_at[blueprint] = found
        return found

    for file, r in files.items():
        served: dict[int, list[EntryPoint]] = {}
        for ep, ref, route in r.blueprints.routes:
            blueprint = locate(file, ref)
            prefixes = prefixes_of(blueprint) if blueprint else []
            if paths := dict.fromkeys(normalize_path(join_route(prefix, route)) for prefix in prefixes):
                served[id(ep)] = [replace(ep, path=path, name=f"{ep.method} {path}") for path in paths]
        r.entry_points = [new for ep in r.entry_points for new in served.get(id(ep), [ep])]


def _apply_mounts(entry_points: list[EntryPoint], mounts: list[Mount], modules: list[Module],
                  tables: dict[int, str]) -> list[EntryPoint]:
    """Prefix routes declared in a mounted route table (Django include(), Express
    app.use(), FastAPI include_router(), Starlette Mount()). `tables` names the
    variable that holds a Starlette route, by the route's id()."""
    if not mounts:
        return entry_points
    resolver = Resolver(modules)
    path_of = {name: m.path for name, m in resolver.by_name.items()}
    # (file, router) -> list of (prefix, parent file, router there); router is None
    # for Django and Express, where the whole file is mounted
    parents: dict[tuple[str, str | None], list[tuple[str, str, str | None]]] = {}
    for mount in mounts:
        target_file = path_of.get(mount.target, mount.target)
        if mount.framework in {"fastapi", "starlette"} and mount.target not in path_of:
            # `invoices.router` names a router inside the module `invoices`
            target_file = path_of.get(mount.target.rpartition(".")[0], target_file)
        parents.setdefault((target_file, mount.router), []).append((mount.prefix, mount.file, mount.via))

    def prefixes_for(key: tuple[str, str | None], seen: frozenset[tuple[str, str | None]] = frozenset()) -> list[str]:
        if key not in parents or key in seen:
            return [""]
        out = []
        for prefix, parent, via in parents[key]:
            for upper in prefixes_for((parent, via), seen | {key}):
                out.append(join_route(upper, prefix) if upper and prefix else upper or prefix)
        return out

    def router_of(ep: EntryPoint) -> str | None:
        """The router a FastAPI route was declared on: `user_router` for `@user_router.get(...)`."""
        found = resolver.functions.get(ep.handler)
        for name in found[1].decorators if found else []:
            head, _, verb = name.rpartition(".")
            router = head.rpartition(".")[2]
            if verb in _ROUTE_DECORATORS and (ep.file, router) in parents:  # skips e.g. @cache.get("key")
                return router
        return None

    result: list[EntryPoint] = []
    for ep in entry_points:
        key = (ep.file, router_of(ep) if ep.framework == "fastapi" else tables.get(id(ep)))
        if ep.kind != "http_route" or key not in parents or ep.path is None:
            result.append(ep)
            continue
        for prefix in dict.fromkeys(prefixes_for(key)):
            path = join_route(prefix, ep.path) if prefix else ep.path
            if ep.framework == "express" and len(path) > 1:
                path = path.rstrip("/")  # Express treats "/api/orders/" and "/api/orders" alike
            result.append(replace(ep, path=path, name=f"{ep.method} {path}"))
    return result


def _apply_cfml_application_guard(entry_points: list[EntryPoint], guards: list[str]) -> list[EntryPoint]:
    """Apply a login check in an `Application.cfc` prelude to the pages it covers.

    ColdFusion picks the `Application.cfc` closest to the requested file up the
    directory tree and runs its `onRequestStart` before it, so a check there
    gates every page and remote component method in that application. `onRequest`
    wraps a template only, so it gates pages. A guard is
    `"<file>::<methods>"` for every prelude, empty when it does not check the
    caller, and a page is covered by the prelude in the nearest ancestor
    directory -- the one ColdFusion would actually run."""
    if not guards:
        return entry_points
    by_dir: dict[str, list[str]] = {}
    for guard in guards:
        file, _, methods = guard.rpartition("::")
        directory = file.rpartition("/")[0]
        by_dir[directory] = [m for m in methods.split(",") if m]
    for entry in entry_points:
        if entry.framework not in ("cfml", "coldbox", "fw1"):
            continue
        covering = [d for d in by_dir if d == "" or entry.file.startswith(d + "/")]
        if not covering:
            continue
        covered = max(covering, key=len)  # the closest Application.cfc wins
        page = entry.file.lower().endswith(".cfm")
        for method in by_dir[covered]:
            if method == "onRequest" and not page:
                continue  # onRequest wraps a template; onRequestStart runs for every request
            marker = f"{covered + '/' if covered else ''}Application.cfc::{method}"
            if marker not in entry.middleware:
                entry.middleware = sorted([*entry.middleware, marker])
    return entry_points


def _apply_nestjs_global_prefixes(
    entry_points: list[EntryPoint],
    configs: list[NestJSGlobalPrefix],
) -> list[EntryPoint]:
    """Apply a NestJS global prefix while respecting excluded routes.

    Conflicting or partially dynamic configurations are ignored rather
    than guessing which application configuration should take precedence.
    """

    if not configs:
        return entry_points

    # If any configuration is ambiguous, do not modify routes.
    if any(not config.valid or config.prefix is None for config in configs):
        return entry_points

    def normalize_path(path: str) -> str:
        normalized = "/" + path.strip("/")
        return normalized or "/"

    # Build normalized configurations so equivalent configurations
    # discovered in different files are treated as one configuration.
    normalized_configs = {
        (
            normalize_path(config.prefix),
            tuple(
                sorted(
                    (
                        # NestJS writes route params as `:id`; entry points carry `{id}`.
                        normalize_path(re.sub(r":(\w+)", r"{\1}", path)),
                        method.upper() if method else None,
                    )
                    for path, method in config.excluded_routes
                )
            ),
        )
        for config in configs
    }

    # Multiple different configurations cannot safely be assigned
    # to individual routes with the current cross-file analysis.
    if len(normalized_configs) != 1:
        return entry_points

    prefix, exclusions = next(iter(normalized_configs))

    result: list[EntryPoint] = []

    for ep in entry_points:
        if (
            ep.framework != "nestjs"
            or ep.kind != "http_route"
            or ep.path is None
        ):
            result.append(ep)
            continue

        original_path = normalize_path(ep.path)
        route_method = ep.method.upper()

        # Check exclusions against the original route, before prefixing.
        is_excluded = any(
            original_path == excluded_path
            and (
                excluded_method is None
                or excluded_method == "ALL"
                or route_method == excluded_method
            )
            for excluded_path, excluded_method in exclusions
        )

        if is_excluded:
            result.append(ep)
            continue

        # NestJS applies the global prefix unconditionally.
        # Do not skip routes that already contain the prefix.
        path = (
            prefix
            if original_path == "/"
            else join_route(prefix, original_path)
        )

        result.append(
            replace(
                ep,
                path=path,
                name=f"{ep.method} {path}",
            )
        )

    return result


def _drop_visible_procedure_calls(modules: list[Module], resolver: Resolver) -> None:
    """The T-SQL analyzer reports every EXEC as an effect that can't be seen. Where the
    procedure is in the repo, its own effects are traced instead."""
    for module in modules:
        if module.language != "tsql":
            continue
        for function in module.functions:
            function.side_effects = [
                effect for effect in function.side_effects
                if effect.verb != "stored procedure"
                or resolver.function(effect.detail, module, function.qualname) is None
            ]


def _resolve_handlers(entry_points: list[EntryPoint], resolver: Resolver) -> list[EntryPoint]:
    """Turn handler names into `<file>::<qualname>`, expand class-based views
    into one entry point per HTTP method, and narrow method "ANY" using what
    the view function visibly handles."""
    out: list[EntryPoint] = []
    modules_by_path = {module.path: module for module in resolver.modules}
    for ep in entry_points:
        found_cls = resolver.cls(ep.handler) if ep.kind == "http_route" else None
        if found_cls is not None:
            mod, cls = found_cls
            verbs = [v for v in _HTTP_VERBS if v in cls.methods] if ep.method == "ANY" else [ep.method.lower()]
            for verb in verbs or ["get"]:
                method = verb.upper() if ep.method == "ANY" else ep.method
                key = f"{mod.path}::{cls.name}.{verb}"
                func = resolver.functions.get(key)
                out.append(replace(ep, handler=key if func else f"{mod.path}::{cls.name}", method=method,
                                   name=f"{method} {ep.path}", params=list(func[1].params) if func else ep.params))
            continue
        caller_module = modules_by_path.get(ep.file) if ep.framework == "cobra" else None
        key = resolver.function(ep.handler, caller_module) if caller_module is not None else resolver.function(ep.handler)
        if key is not None:
            _, func = resolver.functions[key]
            # The function's params include request-derived inputs
            # (request.args.get(...)) that a decorator alone can't see. An argparse
            # handler only takes `args`; its inputs are the add_argument() calls.
            if ep.framework == "argparse":
                params = ep.params
            elif ep.framework == "gin":
                params = _merge_params(ep.params, list(func.params))
            else:
                params = list(func.params)
            ep = replace(ep, handler=key, params=params)
            if ep.kind == "http_route" and not ep.middleware:
                ep = replace(ep, middleware=[d for d in func.decorators if d.split(".")[-1] not in _ROUTE_DECORATORS])
            if ep.method == "ANY" and func.http_methods:
                for method in func.http_methods:
                    out.append(replace(ep, method=method, name=f"{method} {ep.path}"))
                continue
        out.append(ep)
    return out


_ROUTE_DECORATORS = {"route", "get", "post", "put", "patch", "delete", "head", "options", "api_view"}
_JS_FRAMEWORKS = {"express", "nextjs", "fastify"}
# C++ HTTP frameworks: the handler signature is request/response plumbing,
# not caller inputs.
_CPP_FRAMEWORKS = {"crow", "drogon", "pistache", "cpprestsdk", "boost-beast"}
_RUBY_FRAMEWORKS = {"rails", "sinatra"}
# Perl's `param` merges query and body values the same way, so its frameworks
# take the same rule.
_PERL_FRAMEWORKS = {"cgi", "mojolicious", "dancer", "catalyst"}
# So does `$request->input()`, and `$_REQUEST` itself.
_PHP_FRAMEWORKS = {"laravel", "symfony", "php"}
_JS_PLUMBING = {"req", "res", "request", "response", "next", "ctx", "context"}

_PRIMITIVES = {None, "str", "int", "float", "bool", "Optional[str]", "Optional[int]", "int | None", "str | None",
               "float | None", "bool | None", "list[str]", "list[int]"}
_PATH_PARAM_RE = re.compile(r"\{(\w+)\}")


def _locate_params(ep: EntryPoint) -> EntryPoint:
    """Give every HTTP route param a location, and make sure every `{x}` in
    the path is a required param even when the handler signature hides it
    (a class-based view's `**kwargs`, say)."""
    if ep.kind != "http_route" or ep.path is None:
        return ep
    if ep.framework == "ktor":
        # Ktor's analyzer already classified each input authoritatively:
        # optional `{id?}` / `{rest...}` path params, query-vs-path by the
        # route's own names, and body/form reads even on GET/HEAD/DELETE
        # (`call.receive<Payload>()`). This pass's `{x}` regex would both
        # re-write those and invent phantom params from braces inside
        # dynamic path markers like /<m["{x}"]>, so Ktor is left as emitted.
        return ep
    path_names = _PATH_PARAM_RE.findall(ep.path)
    if ep.framework == "phoenix":
        path_names.extend(re.findall(r"(?<!:):([A-Za-z_]\w*)", ep.path))
    params = []
    for p in ep.params:
        if ep.framework == "phoenix" and p.name == "conn":
            continue  # Phoenix connection plumbing is not a caller input.
        if ep.framework == "phoenix" and p.name.startswith("_"):
            continue  # Elixir underscore-prefixed parameters are intentionally unused.
        if ep.framework in _JS_FRAMEWORKS and p.location is None:
            continue  # handler signature (req, res, { params }) is plumbing; inputs come from req.*
        if ep.framework in _CPP_FRAMEWORKS and p.location is None:
            continue  # request/response/callback parameters are plumbing
        if (
            ep.framework != "gin"
            and ep.method in {"GET", "HEAD", "DELETE"}
            and p.location in {"form", "body"}
        ):
            continue  # read by another method's branch of the same view
        if p.name in path_names:
            p = replace(p, location="path", required=True)
        elif ep.framework in {"phoenix", "cfml", "coldbox", "fw1"}:
            # `params` (and ColdBox's `event.getValue()`, FW/1's `rc`) combine
            # path/query/body values without proving a location.
            params.append(p)
            continue
        elif p.location is None:
            if ep.framework in _RUBY_FRAMEWORKS | _PERL_FRAMEWORKS | _PHP_FRAMEWORKS:
                # Ruby's `params` merges path, query and body values, so a bare
                # `params[:x]` has no location of its own: the verb decides.
                p = replace(p, location="query" if ep.method in {"GET", "HEAD", "DELETE", "OPTIONS"} else "body")
            else:
                primitive = p.type in _PRIMITIVES
                p = replace(p, location="query" if primitive or ep.method in {"GET", "DELETE", "HEAD"} else "body")
        params.append(p)
    known = {p.name for p in params}
    params = [Param(name=n, required=True, location="path") for n in path_names if n not in known] + params
    if ep.framework == "gin":
        params = _merge_params([], params)
    return replace(ep, params=params)


def _merge_params(*groups: list[Param]) -> list[Param]:
    """Merge inputs while keeping a proven path parameter required."""
    merged: dict[tuple[str, str | None], Param] = {}
    order: list[tuple[str, str | None]] = []
    for group in groups:
        for param in group:
            key = (param.name, param.location)
            old = merged.get(key)
            if old is None:
                merged[key] = param
                order.append(key)
            else:
                merged[key] = replace(
                    old, required=old.required or param.required, type=old.type or param.type
                )
    return [merged[key] for key in order]
