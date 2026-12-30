"""Small plugin interface every language analyzer implements."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Protocol

from legacy2mcp.analysis.model import EntryPoint, Module
from legacy2mcp.analysis.walk import SourceFile

if TYPE_CHECKING:
    from legacy2mcp.analysis.analyzers.php.analyzer import PhpUnit
    from legacy2mcp.analysis.analyzers.vb6.project import Vb6Unit


@dataclass
class Mount:
    """A route table mounted under a prefix from somewhere else, e.g. Django's
    `path("api/", include("shop.urls"))` or Express's `app.use("/api", router)`.
    Resolved across modules by the pipeline once every file is parsed."""

    framework: str
    prefix: str
    target: str  # module name (Python) or module path (JS) whose routes get the prefix
    file: str
    line: int
    # FastAPI: only routes on this router in `target` get the prefix, and `via`
    # is the router in `file` it was included on (its own mounts apply too).
    # Starlette: the same, for the variable that holds a route table.
    router: str | None = None
    via: str | None = None

@dataclass
class NestJSGlobalPrefix:
    """A NestJS global prefix and its statically known exclusions."""

    prefix: str | None
    excluded_routes: list[tuple[str, str | None]] = field(default_factory=list)
    valid: bool = True


@dataclass
class CliGroups:
    """The click/typer groups a Python file defines and attaches, joined across
    files by the pipeline."""

    # variable -> (parent variable or None for a program's top group, its own
    # name or None when unknown); None when the variable may hold another group
    groups: dict[str, tuple[str | None, str | None] | None] = field(default_factory=dict)
    # (variable, parent variable, name) of each group declared under a parent, also when
    # `groups` has None for it: it may still replace another group of that name
    declared: list[tuple[str, str, str]] = field(default_factory=list)
    # `parent.add_command(child, "name")` / `add_typer`: (child, parent, name). The name is
    # None when none is given, so the child keeps its own; the parent is None when the call can't be read
    attached: list[tuple[str, str | None, str | None]] = field(default_factory=list)
    # qualified names of imports passed on as a value (in a list, to a helper, under
    # another name), so a group among them may be attached in a way not read here
    unread: set[str] = field(default_factory=set)
    # module-level imports: local name -> qualified target, and star-imported modules
    imports: dict[str, str] = field(default_factory=dict)
    stars: list[str] = field(default_factory=list)
    # (entry point, group variable, command name) of each decorated command
    commands: list[tuple[EntryPoint, str, str]] = field(default_factory=list)


@dataclass
class Blueprints:
    """The Flask blueprints a Python file defines, uses and registers, joined
    across files by the pipeline. A blueprint is named as the file sees it: a
    variable of its own, or the qualified target of an import."""

    # variable -> the blueprint's own `url_prefix`; None when it can't be read
    own: dict[str, str | None] = field(default_factory=dict)
    # module-level imports, to follow a blueprint re-exported by a package; a name
    # that is bound again is left out
    imports: dict[str, str] = field(default_factory=dict)
    # (entry point, blueprint, path as written on the route)
    routes: list[tuple[EntryPoint, str, str]] = field(default_factory=list)
    # `parent.register_blueprint(child, url_prefix=...)`: (child, what the parent may
    # be, whether the parent and the prefix could be read, the prefix or None when the
    # call gives none)
    registered: list[tuple[str, list[str], bool, str | None]] = field(default_factory=list)


@dataclass
class FileResult:
    module: Module
    entry_points: list[EntryPoint] = field(default_factory=list)
    mounts: list[Mount] = field(default_factory=list)
    # Starlette: (route, variable holding the table it is in), for `Mount.router`
    route_tables: list[tuple[EntryPoint, str]] = field(default_factory=list)
    cli: CliGroups = field(default_factory=CliGroups)
    blueprints: Blueprints = field(default_factory=Blueprints)
    frameworks: set[str] = field(default_factory=set)
    nestjs_global_prefixes: list[NestJSGlobalPrefix] = field(default_factory=list)
    # CFML: an Application.cfc whose per-request prelude checks the caller
    # gates every page in the app, which is a cross-file fact the pipeline
    # applies once all files are read.
    cfml_application_guard: list[str] = field(default_factory=list)
    # PHP: what the file declares, until `link_php` has read every file.
    php: PhpUnit | None = None
    # VB6 and VBA: the same, until `link_vb6`.
    vb6: Vb6Unit | None = None


class Analyzer(Protocol):
    languages: tuple[str, ...]

    def analyze(self, source: SourceFile, text: str) -> FileResult: ...
