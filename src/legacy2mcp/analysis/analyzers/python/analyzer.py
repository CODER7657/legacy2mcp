"""
Python analyzer for `legacy2mcp analyze`, built on the standard library's
`ast` module. Nothing is imported or executed from the scanned repo.

Per file it extracts imports (alias -> fully qualified name), functions and
methods with their call sites, classes, side effects at each call site
(database, outbound HTTP, email, payment, queue, file, auth), and entry
points: Flask/FastAPI route decorators, Django URLconfs, Starlette route
tables, click/typer commands, argparse sub-commands, Celery tasks, APScheduler
jobs and Django management commands.

Static analysis is best effort. A call through a variable whose type isn't
visible locally (`client.get(...)` where `client` came from elsewhere) is
recorded as a call but not tagged as a side effect, rather than guessed.
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from collections.abc import Iterable, Iterator
from typing import TypeGuard

from legacy2mcp.analysis.analyzers.base import Blueprints, CliGroups, FileResult, Mount
from legacy2mcp.analysis.analyzers.common import sql_effect
from legacy2mcp.analysis.model import (
    Class,
    EntryPoint,
    Function,
    MethodBranch,
    Module,
    Param,
    SideEffect,
)
from legacy2mcp.analysis.walk import SourceFile

HTTP_METHODS = ("get", "post", "put", "patch", "delete")
_SKIP_PARAMS = {"self", "cls", "request", "req", "response", "res"}
_FLASK_PATH_RE = re.compile(r"<(?:[\w]+:)?(\w+)>")
# Starlette's `{order_id:int}` path converters
_STARLETTE_PATH_RE = re.compile(r"\{(\w+):\w+\}")
_STARLETTE_ROUTE = "starlette.routing.Route"
_STARLETTE_MOUNT = "starlette.routing.Mount"
# FastAPI's app and router are subclasses of Starlette's, so they can hold its routes too
_FASTAPI_ROUTERS = {f"fastapi.{name}" for name in ("FastAPI", "applications.FastAPI", "APIRouter", "routing.APIRouter")}
# objects that take `routes=[...]`, with the position of that argument
_STARLETTE_ROUTERS = {"starlette.applications.Starlette": 1, "starlette.routing.Router": 0,
                      **dict.fromkeys(_FASTAPI_ROUTERS, 0)}
_DJANGO_REGEX_GROUP_RE = re.compile(r"\(\?P<(\w+)>[^)]*\)")

_HTTP_LIBS = ("requests.", "httpx.", "aiohttp.", "urllib.request.", "urllib3.")
_HTTP_READ_VERBS = {"get", "head", "options", "urlopen"}
_PAYMENT_LIBS = (
    "stripe.",
    "braintree.",
    "paypalrestsdk.",
    "square.",
    "adyen.",
    "razorpay.",
    "mollie.",
    "lemonsqueezy.",
)
_PAYMENT_READ_VERBS = {"retrieve", "list", "search", "find", "get"}
# Calls that run another program. The command is "dynamic" (high-risk) unless
# every part of it is a string literal.
_PROCESS_CALLS = {
    "subprocess.run", "subprocess.call", "subprocess.check_call", "subprocess.check_output",
    "subprocess.Popen", "subprocess.getoutput", "subprocess.getstatusoutput",
    "os.system", "os.popen", "os.startfile",
    "asyncio.create_subprocess_exec", "asyncio.create_subprocess_shell",
    "pty.spawn", "commands.getoutput", "commands.getstatusoutput",
}
_PROCESS_PREFIXES = ("os.exec", "os.spawn", "os.posix_spawn")


def _process_effect(call: ast.Call, qualified: str) -> tuple[str, str] | None:
    """(verb, detail) when `call` runs another program."""
    if qualified not in _PROCESS_CALLS and not qualified.startswith(_PROCESS_PREFIXES):
        return None
    name = qualified.rpartition(".")[2]
    command = call.args[0] if call.args else next(
        (kw.value for kw in call.keywords if kw.arg in {"args", "cmd", "command", "path", "file"}), None)
    if command is None:
        return "dynamic", ""
    parts = command.elts if isinstance(command, (ast.List, ast.Tuple)) else [command]
    literal = [_str_const(part) for part in parts]
    if any(part is None for part in literal):
        return "dynamic", ""
    # exec*/spawn* and asyncio's exec variant take the arguments separately.
    for arg in call.args[1:]:
        if name.startswith(("exec", "spawn", "posix_spawn", "create_subprocess_exec")) and _str_const(arg) is None:
            return "dynamic", " ".join(literal)[:120]
    return name, " ".join(literal)[:120]


_EMAIL_LIBS = ("smtplib.", "django.core.mail.", "sendgrid.", "flask_mail.", "yagmail.")
_EMAIL_CALLS = {
    "send_mail", "sendmail", "send_email", "send_mass_mail", "send_templated_mail",
    # Amazon SES and SESv2 through boto3, besides send_email
    "send_raw_email", "send_templated_email", "send_bulk_templated_email", "send_bulk_email",
    "send_custom_verification_email",
}
# Mailgun and Postmark clients. `messages.create` is also how the Twilio and
# Anthropic SDKs spell a call, so a call is only tagged when the client type is
# visible locally: a constructor chain, or a variable bound to one of these
# constructors in the same file.
_EMAIL_CLIENTS = {
    "mailgun.Client",
    "mailgun.AsyncClient",
    "mailgun.client.Client",
    "mailgun.client.AsyncClient",
    "postmark.ServerClient",
    "postmark.sync.ServerClient",
    "postmarker.core.PostmarkClient",
    "postmarker.core.AsyncPostmarkClient",
}
_EMAIL_CLIENT_SENDS = {
    "messages.create",
    "emails.send", "emails.send_batch", "emails.send_with_template", "emails.send_template_batch",
    "outbound.send", "outbound.send_batch", "outbound.send_bulk", "outbound.send_with_template",
    "outbound.send_batch_with_template",
}
_QUEUE_CALLS = {"delay", "apply_async", "send_task", "basic_publish", "enqueue", "enqueue_call", "enqueue_in"}
_AUTH_WRITE = {
    "set_password", "login_user", "logout_user", "create_access_token", "create_refresh_token",
    "grant_permission", "add_permission", "set_unusable_password",
}
_AUTH_WRITE_QUALIFIED = {"django.contrib.auth.login", "django.contrib.auth.logout", "jwt.encode"}
_AUTH_READ = {"check_password", "authenticate", "verify_password", "get_jwt_identity"}
_AUTH_READ_QUALIFIED = {"jwt.decode"}
_SQLA_SESSION_WRITE = {"add", "add_all", "delete", "merge", "commit", "flush", "bulk_save_objects"}
_DJANGO_ORM_WRITE = {
    "create", "update", "delete", "bulk_create", "bulk_update", "get_or_create", "update_or_create",
}
_MONGO_WRITE = {
    "insert_one", "insert_many", "update_one", "update_many", "delete_one", "delete_many",
    "replace_one", "find_one_and_update", "find_one_and_delete",
}
# redis-py writes. `set`/`publish` alone say nothing about the receiver, so a
# call is only tagged when the client type is visible locally: a `redis.` chain,
# or a variable assigned from a redis client constructor in the same file.
_REDIS_WRITE = {"set", "setnx", "hset", "hmset", "lpush", "rpush", "publish"}
_REDIS_CLIENTS = {"redis.Redis", "redis.StrictRedis", "redis.asyncio.Redis"}
# Elasticsearch/OpenSearch clients. Method names like `index`/`search`/`delete`
# say nothing about the receiver, so a call is only tagged when the client type
# is visible locally: an `elasticsearch.`/`opensearchpy.` chain, or a variable
# assigned from one of these constructors in the same file.
_ES_WRITE = {"index", "create", "update", "delete", "delete_by_query", "bulk"}
_ES_READ = {"search", "get", "mget", "count", "exists", "scroll"}
_ES_CLIENTS = {
    "elasticsearch.Elasticsearch",
    "elasticsearch.AsyncElasticsearch",
    "opensearchpy.OpenSearch",
    "opensearchpy.AsyncOpenSearch",
}
# Kafka producer clients: kafka-python's `KafkaProducer`, confluent-kafka's
# `Producer` and aiokafka's `AIOKafkaProducer`. `send`/`send_and_wait`/`produce`
# say nothing about the receiver, so a call is only tagged when the producer
# type is visible locally: a variable assigned from one of these constructors
# in the same file, or a receiver named like a producer (one that arrives as a
# parameter, so the flow can't come out read-only).
_KAFKA_CLIENTS = {"kafka.KafkaProducer", "confluent_kafka.Producer", "aiokafka.AIOKafkaProducer"}
_KAFKA_SEND_CALLS = {"send", "send_and_wait", "produce"}
_FILE_WRITE_QUALIFIED = {"os.remove", "os.unlink", "os.rename", "os.makedirs", "shutil.rmtree", "shutil.move", "shutil.copy"}
_FILE_WRITE_METHODS = {"write_text", "write_bytes", "unlink", "rmdir"}
_REQUEST_CONTAINERS = {
    "request.args": "query", "request.GET": "query", "request.query_params": "query",
    "request.form": "form", "request.POST": "form", "request.data": "body",
}
# set_defaults(<key>=handler) keys that name the function a sub-command dispatches to.
_ARGPARSE_HANDLER_KWARGS = {"func", "handler", "callback", "command", "cmd"}
# `cur`, `curs` and `con` count only as a whole word, so `current_task` and `icon` don't.
_DB_RECEIVER_HINT = re.compile(
    r"(cursor|conn|connection|session|db|engine|(?<![a-z])(?:curs?|con)(?![a-z]))", re.IGNORECASE
)
_DB_EXECUTE = {"execute", "executemany", "executescript"}


def module_name_for(rel: str) -> str:
    parts = rel[: -len(".py")].split("/") if rel.endswith(".py") else rel.split("/")
    if parts and parts[0] == "src" and len(parts) > 1:
        parts = parts[1:]
    if parts and parts[-1] == "__init__":
        parts = parts[:-1]
    return ".".join(parts)


_DRF_POLICY_DECORATORS = {"permission_classes", "authentication_classes"}


def _decorator_names(node: ast.AST, imports) -> list[str]:
    """Qualified decorator names. For DRF's @permission_classes([...]) /
    @authentication_classes([...]) the listed classes are recorded instead,
    because they, not the decorator, say whether the view is public
    (`AllowAny`) or protected (`IsAuthenticated`)."""
    names: list[str] = []
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        name = dotted(target)
        if not name:
            continue
        if (isinstance(dec, ast.Call) and name.split(".")[-1] in _DRF_POLICY_DECORATORS and dec.args
                and isinstance(dec.args[0], (ast.List, ast.Tuple))):
            classes = [dotted(e) for e in dec.args[0].elts]
            if classes and all(classes):
                names.extend(imports.qualify(c) for c in classes)
                continue
        names.append(imports.qualify(name))
    return names


def dotted(node: ast.AST) -> str | None:
    """Render a call target as written: `a.b().c[]`. None for anything exotic."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        base = dotted(node.value)
        return f"{base}.{node.attr}" if base else None
    if isinstance(node, ast.Call):
        base = dotted(node.func)
        return f"{base}()" if base else None
    if isinstance(node, ast.Subscript):
        base = dotted(node.value)
        return f"{base}[]" if base else None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return "''"
    return None


def _str_const(node: ast.AST | None) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _url_prefix(call: ast.Call) -> tuple[bool, str | None]:
    """The `url_prefix` a call gives, None when it gives none, and whether it could be read."""
    given = {kw.arg: kw.value for kw in call.keywords}
    if "url_prefix" not in given:
        return None not in given, None  # **options may hold one
    value = given["url_prefix"]
    if isinstance(value, ast.Constant) and value.value is None:
        return True, None
    return _str_const(value) is not None, _str_const(value)


def _is_blueprint(node: ast.AST | None, imports: _Imports) -> TypeGuard[ast.Call]:
    # imported from Flask or a library built on it, not a class this file defines
    return isinstance(node, ast.Call) and imports.qualify(dotted(node.func) or "").endswith(".Blueprint")


def _click_default_name(func_name: str) -> str | None:
    """The name click gives a group taken from its function, or None when click
    versions disagree (8.2+ drops a `_command`/`_cmd`/`_group`/`_grp` ending)."""
    name = func_name.lower().replace("_", "-")
    _, sep, suffix = name.rpartition("-")
    return None if sep and suffix in {"command", "cmd", "group", "grp"} else name


def _possible_names(func_name: str) -> set[str]:
    """Every name click or typer may give a command named from its function."""
    name = func_name.lower().replace("_", "-")
    return {name, _click_default_name(func_name) or name.rpartition("-")[0]}


def _module_level_nodes(tree: ast.Module) -> list[ast.AST]:
    """Nodes run at module level (decorators, defaults and bases, not function or class bodies)."""
    top: list[ast.AST] = []
    stack: list[ast.AST] = list(tree.body)
    while stack:
        node = stack.pop()
        top.append(node)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            stack.extend([*getattr(node, "decorator_list", []), *node.args.defaults,
                          *(d for d in node.args.kw_defaults if d)])
        elif isinstance(node, ast.ClassDef):
            stack.extend([*node.decorator_list, *node.bases, *node.keywords])
        else:
            stack.extend(ast.iter_child_nodes(node))
    return top


def _module_level_statements(node: ast.AST) -> Iterator[ast.AST]:
    """Statements run at module level, in order, also under `if`, `try` or `with`."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.stmt, ast.ExceptHandler, ast.match_case)):
            yield child
            if not isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                yield from _module_level_statements(child)


def _bound_at_top(top: list[ast.AST]) -> Counter[str]:
    """How often each module-level name is bound."""
    bound: Counter[str] = Counter()
    for node in top:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            bound[node.id] += 1
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            bound[node.name] += 1
        elif isinstance(node, (ast.MatchAs, ast.MatchStar)) and node.name:
            bound[node.name] += 1
        elif isinstance(node, ast.MatchMapping) and node.rest:
            bound[node.rest] += 1
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            for alias in node.names:
                if alias.name != "*":
                    bound[alias.asname or alias.name.split(".")[0]] += 1
    return bound


def _rebound_names(tree: ast.Module, bound: Counter[str]) -> set[str]:
    """Module-level names bound twice, through `global`, or inside a class body."""
    names = {name for name, count in bound.items() if count > 1}
    for node in ast.walk(tree):
        if isinstance(node, ast.Global):
            names.update(node.names)
        elif isinstance(node, ast.ClassDef):
            body: list[ast.AST] = list(node.body)
            while body:
                child = body.pop()
                if isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                    names.add(child.id)
                elif isinstance(child, (ast.Import, ast.ImportFrom)):
                    names.update(alias.asname or alias.name.split(".")[0] for alias in child.names)
                elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    names.add(child.name)
                if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                    body.extend(getattr(child, "decorator_list", []))
                else:
                    body.extend(ast.iter_child_nodes(child))
    return names


def _local_names(func: ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda) -> set[str]:
    """Parameters of `func` and names it assigns itself (not nested functions, lambdas or comprehensions)."""
    args = func.args
    names = {arg.arg for arg in [*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg] if arg}
    stack: list[ast.AST] = list(func.body) if isinstance(func.body, list) else [func.body]
    while stack:
        node = stack.pop()
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
            names.add(node.id)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            names.add(node.name)
        elif not isinstance(node, (ast.Lambda, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            stack.extend(ast.iter_child_nodes(node))
    return names


def _click_programs(tree: ast.Module, imports: _Imports) -> set[str]:
    """Module-level `@click.group()` functions that stay the program's top group:
    bound once, or once more by a wrapper (`cli = wrap(cli)`), and whose
    `.commands` this file doesn't touch."""
    top = _module_level_nodes(tree)
    bound = _bound_at_top(top)
    for node in top:
        if (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and node.value.args
                and (name := dotted(node.targets[0])) and dotted(node.value.args[0]) == name):
            bound[name] -= 1
    touched = {dotted(node.value) for node in ast.walk(tree) if isinstance(node, ast.Attribute) and node.attr == "commands"}
    return {node.name for node in tree.body if isinstance(node, ast.FunctionDef)
            and any(imports.qualify(dotted(dec.func if isinstance(dec, ast.Call) else dec) or "") == "click.group"
                    for dec in node.decorator_list)} - touched - _rebound_names(tree, bound)


def _attached_as_values(tree: ast.Module, up: dict[int, ast.AST], top_ids: set[int], groups: set[str],
                        roots: set[str], many_roots: bool) -> set[str]:
    """Groups that may be attached under a name not read here: passed as
    `commands=`/`sources=`/`typer_instance=`, merged (CommandCollection, typer's
    `get_command`), kept in a container or loop where the name isn't a function's
    local, renamed via typer's `.info.name`, or, for a top group in a file with
    several programs, used as any plain value. Calling it or reading attributes is fine."""
    locals_of: dict[int, set[str]] = {}

    def is_local(name: ast.Name) -> bool:  # a parameter of, or assigned in, the function using it
        child: ast.AST = name
        func = up.get(id(name))
        while func is not None:
            if isinstance(func, ast.Lambda) and func.body is child:
                break
            if isinstance(func, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(n is child for n in func.body):
                break  # defaults, decorators and annotations run in the enclosing scope
            child, func = func, up.get(id(func))
        if func is None:
            return False
        if id(func) not in locals_of:
            locals_of[id(func)] = _local_names(func)
        return name.id in locals_of[id(func)]

    found: set[str] = set()
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load) and node.id in groups):
            continue
        direct = holder = up.get(id(node))
        called_or_read = isinstance(direct, ast.Attribute) or (isinstance(direct, ast.Call) and direct.func is node)
        while isinstance(holder, (ast.List, ast.Tuple, ast.Set, ast.Dict, ast.Starred)):
            holder = up.get(id(holder))
        # In a list or loop, maybe to be attached (skipped where the name is a function's local).
        listed = (holder is not direct
                  or (isinstance(direct, (ast.For, ast.AsyncFor, ast.comprehension)) and direct.iter is node)
                  ) and (id(node) in top_ids or not is_local(node))
        attached = (listed
                    or (isinstance(holder, ast.keyword) and holder.arg in {"commands", "sources", "typer_instance"}))
        merged = isinstance(holder, ast.Call) and (dotted(holder.func) or "").endswith(
            ("CommandCollection", "get_command", "get_group"))  # typer.main.get_command(app) goes elsewhere
        renamed = False  # typer reads `sub.info.name` only when the CLI is built
        if isinstance(direct, ast.Attribute) and direct.attr == "info":
            outer = up.get(id(direct))
            renamed = isinstance(direct.ctx, ast.Store) or (isinstance(outer, ast.Attribute)
                                                            and isinstance(outer.ctx, ast.Store))
        by_hand = isinstance(direct, ast.Call) and (dotted(direct.func) or "").endswith(".add_command")  # read apart
        if attached or merged or renamed or (node.id in roots and many_roots and not called_or_read and not by_hand):
            found.add(node.id)
    return found


_GROUP_CALLS = {"group", "Typer", "add_typer", "callback"}  # calls that take a group class as `cls=`


def _group_aliases(tree: ast.Module, groups: set[str]) -> dict[str, str]:
    """Names assigned a group (`p = db`), mapped to that group."""
    aliases: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
            targets, value = [node.target], node.value
        else:
            continue
        if isinstance(value, ast.Name) and value.id in groups:
            aliases.update({t.id: value.id for t in targets if isinstance(t, ast.Name) and t.id not in groups})
    return aliases


def _plain_add_command(func: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """`add_command(self, cmd, name)` that only calls `super().add_command(cmd, name)` with both untouched."""
    params = [arg.arg for arg in func.args.args[1:3]]
    calls = [node for node in ast.walk(func) if isinstance(node, ast.Call)
             and (dotted(node.func) or "").endswith(".add_command")]
    return len(params) == 2 and bool(calls) and all(
        dotted(call.func) == "super().add_command" and not call.keywords
        and [a.id if isinstance(a, ast.Name) else None for a in call.args] == params for call in calls) and not any(
        (isinstance(node, ast.Name) and node.id in params and not isinstance(node.ctx, ast.Load))
        or (isinstance(node, ast.Attribute) and node.attr == "name" and not isinstance(node.ctx, ast.Load))
        for node in ast.walk(func))


def _group_classes_here(tree: ast.Module, imports: "_Imports") -> set[str] | None:
    """The group classes defined here, or None when this file may register a
    group, or its children, under another name than declared: `.commands` or
    `.registered_groups` used, a star import, `cli.command("x")(fn)`, a `**`
    splat or a `cls=` alias in a group call, a `group_class` that isn't a class
    here, or a group class here (or its mixins) with its own `__init__`,
    `command`/`group`, `self.name` or renaming `add_command`. Imported group
    classes (llm's DefaultGroup) are trusted."""
    classes = {node.name: node for node in ast.walk(tree) if isinstance(node, ast.ClassDef)}
    wired: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in {"commands", "registered_groups"}:
            return None
        if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
            return None
        if isinstance(node, ast.Call):
            func = dotted(node.func) or ""
            if (func in {"setattr", "delattr"} and len(node.args) > 1 and _str_const(node.args[1]) in {
                    "commands", "registered_groups", "name", "group_class"}) or func.endswith((".command()", ".group()")):
                return None  # also `cli.command("apps")(fn)`, which may replace a group unseen
            if func.rpartition(".")[2] in _GROUP_CALLS:
                for key in node.keywords:
                    cls = dotted(key.value) if key.arg == "cls" else None
                    if key.arg is None or (key.arg == "cls" and not (
                            cls in classes or (cls or "").split(".")[0] in imports.map)):
                        return None  # `**options` or `cls=PICK` may hide a renaming class
                    if cls in classes:
                        wired.add(cls)
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            for target in node.targets if isinstance(node, ast.Assign) else [node.target]:
                if getattr(target, "id", getattr(target, "attr", None)) == "group_class":
                    value = dotted(node.value) if node.value is not None else None
                    if value != "type" and value not in classes:
                        return None
                    wired |= {value} & set(classes)
    group_like = wired | {name for name, node in classes.items() if any(
        (dotted(base) or "").rpartition(".")[2].endswith(("Group", "MultiCommand", "CommandCollection"))
        and not (dotted(base) or "").endswith("OptionGroup") for base in node.bases)}
    grew = True
    while grew:  # and their subclasses here
        grew = False
        for name, node in classes.items():
            if name not in group_like and any(dotted(base) in group_like for base in node.bases):
                group_like.add(name)
                grew = True
    checked, todo = set(group_like), list(group_like)
    while todo:  # and the classes here they are made from
        for base in classes[todo.pop()].bases:
            if (name := dotted(base)) in classes and name not in checked:
                checked.add(name)
                todo.append(name)
    for name in checked:
        for node in ast.walk(classes[name]):
            if (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "self"
                    and node.attr == "name" and not isinstance(node.ctx, ast.Load)):
                return None
            if (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and (node.name in {"__init__", "__setattr__", "name", "command", "group"}
                         or (node.name == "add_command" and not _plain_add_command(node)))):
                return None
    return group_like


def _str_template(node: ast.AST | None) -> str | None:
    """A string literal, or an f-string with each `{...}` part shown as `{}`
    (keeps the scheme and host of f"https://api.example.com/{path}")."""
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) and isinstance(v.value, str) else "{}" for v in node.values)
    # "https://host/path?x={}".format(...)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "format":
        return _str_const(node.func.value)
    return _str_const(node)


def _index_name(call: ast.Call) -> str:
    """The index an Elasticsearch/OpenSearch call targets: the `index=` keyword,
    or the first positional string argument."""
    for kw in call.keywords:
        if kw.arg == "index":
            return _str_const(kw.value) or ""
    return _str_const(call.args[0]) if call.args else ""


def _first_doc_line(node: ast.AST) -> str:
    doc = ast.get_docstring(node)  # type: ignore[arg-type]
    return doc.strip().splitlines()[0].strip() if doc and doc.strip() else ""


def _segments(name: str) -> list[str]:
    return [s.rstrip("()[]") for s in name.split(".")]


class _Imports:
    def __init__(self, module_name: str, is_package: bool):
        self.module_name = module_name
        self.is_package = is_package
        self.map: dict[str, str] = {}

    def _resolve_relative(self, level: int, module: str | None) -> str:
        package = self.module_name.split(".") if self.is_package else self.module_name.split(".")[:-1]
        if level > 1:
            package = package[: len(package) - (level - 1)]
        base = ".".join(p for p in package if p)
        if module:
            return f"{base}.{module}" if base else module
        return base

    def source(self, node: ast.ImportFrom) -> str:
        """The module a `from ... import` reads."""
        return self._resolve_relative(node.level, node.module) if node.level else (node.module or "")

    def add(self, node: ast.Import | ast.ImportFrom) -> None:
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname:
                    self.map[alias.asname] = alias.name
                else:
                    head = alias.name.split(".")[0]
                    self.map[head] = head
            return
        source = self.source(node)
        for alias in node.names:
            if alias.name == "*":
                if source == "flask":
                    self.map.setdefault("Blueprint", "flask.Blueprint")
                continue
            target = f"{source}.{alias.name}" if source else alias.name
            self.map[alias.asname or alias.name] = target

    def qualify(self, name: str) -> str:
        """`post` -> `requests.post` if `from requests import post`."""
        head, _, rest = name.partition(".")
        target = self.map.get(head.rstrip("()[]"))
        if target is None:
            return name
        suffix = head[len(head.rstrip("()[]")):]
        return f"{target}{suffix}.{rest}" if rest else f"{target}{suffix}"


def classify_call(
    call: ast.Call,
    name: str,
    imports: _Imports,
    redis_vars: frozenset[str] = frozenset(),
    es_vars: frozenset[str] = frozenset(),
    email_vars: frozenset[str] = frozenset(),
    db_vars: frozenset[str] = frozenset(),
    kafka_vars: frozenset[str] = frozenset(),
) -> SideEffect | None:
    """Tag one call site with a side-effect kind, or None if it has none we can see."""
    qualified = imports.qualify(name)
    segs = _segments(qualified)
    last = segs[-1]
    receiver = ".".join(segs[:-1])
    line = call.lineno

    def effect(kind: str, op: str, detail: str | None = "", verb: str | None = None) -> SideEffect:
        return SideEffect(kind=kind, op=op, call=qualified, line=line, detail=detail or "",
                          verb=verb if verb is not None else qualified.split(".")[-1].rstrip("()[]"))

    process = _process_effect(call, qualified)
    if process is not None:
        return effect("process", "write", process[1], verb=process[0])

    if qualified.startswith(_PAYMENT_LIBS):
        return effect("payment", "read" if last in _PAYMENT_READ_VERBS else "write", segs[0])

    if qualified.startswith(_EMAIL_LIBS) or last in _EMAIL_CALLS or (last == "send" and "mail" in receiver.lower()):
        return effect("email", "write")
    if ".".join(segs[-2:]) in _EMAIL_CLIENT_SENDS and (
        segs[0] in email_vars or ".".join(segs[:-2]) in _EMAIL_CLIENTS
    ):
        return effect("email", "write")

    if last in _QUEUE_CALLS or (last == "send_message" and re.search(r"sqs|queue", receiver, re.I)):
        return effect("queue", "write", receiver.split(".")[-1] if last in {"delay", "apply_async"} else "")
    # Kafka producers: the topic is the first argument, or the `topic` keyword, when a literal.
    if last in _KAFKA_SEND_CALLS and (segs[0] in kafka_vars or re.search(r"producer|kafka", receiver, re.I)):
        topic = _str_const(call.args[0]) if call.args else None
        if topic is None:
            topic = next((_str_const(kw.value) for kw in call.keywords if kw.arg == "topic"), None)
        return effect("queue", "write", topic or "")

    if qualified.startswith(_HTTP_LIBS):
        url = _str_template(call.args[0]) if call.args else None
        if last == "request" and call.args:
            verb = (_str_const(call.args[0]) or "").lower()
            url = _str_const(call.args[1]) if len(call.args) > 1 else None
            op = "read" if verb in _HTTP_READ_VERBS else ("write" if verb else "unknown")
        else:
            op = "read" if last in _HTTP_READ_VERBS else ("write" if last in HTTP_METHODS else "unknown")
        return effect("http_out", op, url or "")

    if qualified in _AUTH_WRITE_QUALIFIED or last in _AUTH_WRITE:
        return effect("auth", "write")
    if qualified in _AUTH_READ_QUALIFIED or last in _AUTH_READ:
        return effect("auth", "read")

    # Django ORM: Model.objects.<op>(...)
    if "objects" in segs:
        idx = segs.index("objects")
        model = segs[idx - 1] if idx > 0 else ""
        ops = segs[idx + 1:]
        op = "write" if any(o in _DJANGO_ORM_WRITE for o in ops) else "read"
        return effect("db", op, model)
    # SQLAlchemy session / Flask-SQLAlchemy
    if "session" in segs and last in _SQLA_SESSION_WRITE:
        return effect("db", "write")
    if "session" in segs and last in {"query", "get", "scalars", "scalar"}:
        return effect("db", "read", _str_const(call.args[0]) or (dotted(call.args[0]) or "") if call.args else "")
    if "query" in segs and segs.index("query") > 0:
        model = segs[segs.index("query") - 1]
        return effect("db", "read", "" if model == "session" else model)
    if last in _MONGO_WRITE:
        return effect("db", "write", segs[-2] if len(segs) > 1 else "")
    if last in _REDIS_WRITE and ("redis" in segs[:-1] or segs[0] in redis_vars):
        detail = _str_const(call.args[0]) if call.args else None
        if last == "publish":
            return effect("queue", "write", detail or "")
        return effect("db", "write", detail or "")
    if last in _ES_WRITE | _ES_READ and (
        "elasticsearch" in segs[:-1] or "opensearchpy" in segs[:-1] or segs[0] in es_vars
    ):
        op = "write" if last in _ES_WRITE else "read"
        return effect("db", op, _index_name(call))
    if last in _DB_EXECUTE and (_DB_RECEIVER_HINT.search(receiver) or name.rpartition(".")[0] in db_vars):
        sql = _str_template(call.args[0]) if call.args else None
        parsed = sql_effect(sql) if sql else None
        if parsed:
            return effect("db", parsed[0], parsed[1], verb=parsed[2])
        return effect("db", "unknown")
    if last == "callproc" and receiver:  # DB-API: cur.callproc("purge_orders", args)
        return effect("db", "unknown", (_str_const(call.args[0]) if call.args else None) or "")
    if last in {"save", "delete"} and receiver and call.args == [] and not receiver.startswith(("self", "os", "Path")):
        owner = receiver.split(".")[-1]
        return effect("db", "write", owner if owner[:1].isupper() else "")

    # Files
    if qualified == "open" or last == "open" and receiver in {"io", "builtins"}:
        mode = _str_const(call.args[1]) if len(call.args) > 1 else None
        for kw in call.keywords:
            if kw.arg == "mode":
                mode = _str_const(kw.value)
        if mode and any(c in mode for c in "wax+"):
            return effect("file", "write", _str_const(call.args[0]) if call.args else "")
        return None
    if qualified in _FILE_WRITE_QUALIFIED or (last in _FILE_WRITE_METHODS and receiver):
        return effect("file", "write")

    return None


class _FunctionVisitor(ast.NodeVisitor):
    """Collect calls inside one function body, including nested defs/lambdas."""

    def __init__(
        self,
        imports: _Imports,
        redis_vars: frozenset[str] = frozenset(),
        es_vars: frozenset[str] = frozenset(),
        email_vars: frozenset[str] = frozenset(),
        db_vars: frozenset[str] = frozenset(),
        kafka_vars: frozenset[str] = frozenset(),
    ):
        self.imports = imports
        self.redis_vars = redis_vars
        self.es_vars = es_vars
        self.email_vars = email_vars
        self.db_vars = db_vars
        self.kafka_vars = kafka_vars
        self.calls: set[str] = set()
        self.effects: list[SideEffect] = []
        self.request_methods: set[str] = set()
        self.request_params: dict[str, Param] = {}
        self.call_sites: dict[str, int] = {}
        self.branches: list[MethodBranch] = []
        self._chained: set[int] = set()

    def visit_Call(self, node: ast.Call) -> None:
        name = dotted(node.func)
        if name:
            qualified_name = self.imports.qualify(name)
            self.calls.add(qualified_name)
            self.call_sites.setdefault(qualified_name, node.lineno)
            # `Order.query.filter_by(...).all()`: tag only the outermost call of a
            # chain that matches a rule, so one statement doesn't count as several
            # side effects -- but fall through to inner calls when the outer one
            # (`.first()` on `session.execute(...)`) matches nothing.
            effect = None
            if id(node) not in self._chained:
                effect = classify_call(
                    node, name, self.imports, self.redis_vars, self.es_vars, self.email_vars, self.db_vars,
                    self.kafka_vars
                )
                if effect:
                    self.effects.append(effect)
            suppress_inner = effect is not None or id(node) in self._chained
            inner = node.func.value if suppress_inner and isinstance(node.func, ast.Attribute) else None
            while isinstance(inner, (ast.Call, ast.Attribute, ast.Subscript)):
                if isinstance(inner, ast.Call):
                    self._chained.add(id(inner))
                    inner = inner.func
                else:
                    inner = inner.value
            self._request_param(node, name)
        self.generic_visit(node)

    def visit_Subscript(self, node: ast.Subscript) -> None:
        # request.args["x"] / request.POST["x"] -> required input
        container = dotted(node.value) or ""
        key = _str_const(node.slice)
        location = _REQUEST_CONTAINERS.get(container)
        if location and key and key not in self.request_params:
            self.request_params[key] = Param(name=key, required=True, location=location)
        self.generic_visit(node)

    def _request_param(self, node: ast.Call, name: str) -> None:
        # request.args.get("x") / request.GET.get("x", default) -> optional input
        container, _, method = name.rpartition(".")
        location = _REQUEST_CONTAINERS.get(container)
        if location and method in {"get", "getlist"} and node.args:
            key = _str_const(node.args[0])
            if key and key not in self.request_params:
                self.request_params[key] = Param(name=key, required=False, location=location)

    def visit_If(self, node: ast.If) -> None:
        # `if request.method == "POST":` -> the body only runs for POST.
        test = node.test
        # Flask-WTF: `if form.validate_on_submit():` only passes on a POST.
        if isinstance(test, ast.Call) and (dotted(test.func) or "").endswith(".validate_on_submit") and node.body:
            start, end = node.body[0].lineno, node.body[-1].end_lineno or node.body[-1].lineno
            self.branches.append(MethodBranch(method="POST", start=start, end=end))
            self.request_methods.add("POST")
        elif isinstance(test, ast.Compare) and dotted(test.left) == "request.method" and node.body \
                and len(test.ops) == 1 and isinstance(test.ops[0], (ast.Eq, ast.In)):
            comp = test.comparators[0]
            values = comp.elts if isinstance(comp, (ast.Tuple, ast.List, ast.Set)) else [comp]
            start, end = node.body[0].lineno, node.body[-1].end_lineno or node.body[-1].lineno
            for v in values:
                s = _str_const(v)
                if s:
                    self.branches.append(MethodBranch(method=s.upper(), start=start, end=end))
        self.generic_visit(node)

    def visit_Compare(self, node: ast.Compare) -> None:
        # Django function views branching on `request.method == "POST"`.
        if dotted(node.left) == "request.method":
            for comp in node.comparators:
                values = comp.elts if isinstance(comp, (ast.Tuple, ast.List, ast.Set)) else [comp]
                for v in values:
                    s = _str_const(v)
                    if s:
                        self.request_methods.add(s.upper())
        self.generic_visit(node)


_FASTAPI_DEPENDENCIES = {"Depends", "Security"}
_FASTAPI_LOCATIONS = {
    "Path": "path", "Query": "query", "Header": "header", "Cookie": "cookie", "Body": "body", "Form": "form",
}


def _call_name(node: ast.AST | None) -> str:
    """`Depends` for `Depends(get_db)` or `fastapi.Depends(get_db)`, "" when it isn't a call."""
    return (dotted(node.func) or "").split(".")[-1] if isinstance(node, ast.Call) else ""


def _split_annotated(annotation: ast.expr | None) -> tuple[ast.expr | None, set[str]]:
    """`Annotated[int, Query(le=100)]` -> the `int` node and {"Query"}. Any other annotation is kept as is."""
    if (isinstance(annotation, ast.Subscript) and (dotted(annotation.value) or "").split(".")[-1] == "Annotated"
            and isinstance(annotation.slice, ast.Tuple) and annotation.slice.elts):
        return annotation.slice.elts[0], {_call_name(extra) for extra in annotation.slice.elts[1:]}
    return annotation, set()


def _params(func: ast.FunctionDef | ast.AsyncFunctionDef) -> list[Param]:
    args = func.args
    positional = args.posonlyargs + args.args
    defaults: list[ast.AST | None] = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
    pairs = list(zip(positional, defaults)) + list(zip(args.kwonlyargs, args.kw_defaults))
    params = []
    for arg, default in pairs:
        if arg.arg in _SKIP_PARAMS:
            continue
        annotation, extras = _split_annotated(arg.annotation)
        if _FASTAPI_DEPENDENCIES & {_call_name(default), *extras}:
            continue  # FastAPI dependency injection, not a caller-supplied input
        params.append(
            Param(
                name=arg.arg,
                type=ast.unparse(annotation) if annotation is not None else None,
                required=default is None,
                location=next((_FASTAPI_LOCATIONS[e] for e in sorted(extras) if e in _FASTAPI_LOCATIONS), None),
            )
        )
    return params


def _argparse_param(call: ast.Call) -> Param | None:
    """One `add_argument()` call, named and typed as the handler sees it on
    `args`. None if it stores nothing or its name isn't a literal."""
    kwargs = {kw.arg: kw.value for kw in call.keywords if getattr(kw.value, "value", ...) is not None}  # x=None is unset
    # "store_true", or argparse.BooleanOptionalAction -> "BooleanOptionalAction"
    action, nargs = (_str_const(v) or (dotted(v) or "").split(".")[-1] for v in (kwargs.get("action"), kwargs.get("nargs")))
    flags = [_str_const(a) for a in call.args]
    if action in {"help", "version"}:
        return None
    if "dest" in kwargs:
        name, positional = _str_const(kwargs["dest"]), not flags
    elif flags and None not in flags:
        name = next((f for f in flags if f.startswith("--")), flags[0])
        positional = not name.startswith("-")
        if not positional:
            name = name.lstrip("-").replace("-", "_")
    else:
        name = None
    if not name:
        return None

    if action in {"store_true", "store_false", "BooleanOptionalAction"}:
        type_ = "bool"
    elif action == "count":
        type_ = "int"
    elif action in {"store_const", "append_const"}:
        type_ = None
    else:
        convert = kwargs.get("type")
        type_ = dotted(convert) if isinstance(convert, (ast.Name, ast.Attribute)) else None  # a lambda, FileType("r"), ...
        if convert is None:
            type_ = "str"
        if action in {"append", "extend"} or ("nargs" in kwargs and nargs not in {"?", "OPTIONAL"}):
            type_ = f"list[{type_ or 'Any'}]"
    if positional:
        required = nargs not in {"?", "*", "...", "OPTIONAL", "ZERO_OR_MORE", "REMAINDER"}
    else:
        required = getattr(kwargs.get("required"), "value", False) is True
    return Param(name=name, type=type_, required=required)


_REQUIRE_DECORATORS = {"require_GET": {"GET"}, "require_POST": {"POST"}, "require_safe": {"GET", "HEAD"}}


def _view_decorator_methods(func: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Methods pinned by Django's require_* decorators or DRF's @api_view([...])."""
    methods: set[str] = set()
    for dec in func.decorator_list:
        call = dec if isinstance(dec, ast.Call) else None
        last = (dotted(call.func if call else dec) or "").split(".")[-1]
        if last in _REQUIRE_DECORATORS:
            methods |= _REQUIRE_DECORATORS[last]
        elif last in {"require_http_methods", "api_view"} and call and call.args:
            arg = call.args[0]
            if isinstance(arg, (ast.List, ast.Tuple)):
                methods |= {m.upper() for m in (_str_const(e) for e in arg.elts) if m}
    return methods


def normalize_path(raw: str) -> str:
    path = _FLASK_PATH_RE.sub(r"{\1}", raw)
    return path if path.startswith("/") else "/" + path


_LITESTAR_PARAM_RE = re.compile(r"\{([A-Za-z_]\w*)(?::[^}]*)?\}")


def litestar_path(raw: str) -> str:
    """Litestar writes a path parameter as `{order_id:int}`; the tool models it as `{order_id}`."""
    return _LITESTAR_PARAM_RE.sub(r"{\1}", raw)


def django_route(raw: str, regex: bool) -> str:
    if regex:
        raw = _DJANGO_REGEX_GROUP_RE.sub(r"<\1>", raw).lstrip("^").rstrip("$")
    return _FLASK_PATH_RE.sub(r"{\1}", raw)


def join_route(prefix: str, route: str) -> str:
    joined = prefix.rstrip("/") + "/" + route.lstrip("/") if prefix else route
    return joined if joined.startswith("/") else "/" + joined


class _BlueprintNames:
    """Which blueprint a name stands for where it is used. App factories import their
    blueprints inside a function, often each one as `bp`, so the closest import above
    the use counts. A name that could be something else is not resolved."""

    def __init__(self, tree: ast.Module, imports: _Imports, own: Iterable[str]):
        self.own = set(own)
        self._tree = tree
        self._names = imports
        self._scopes: dict[int, tuple[ast.AST, ...]] = {}  # call -> the scopes around it
        self._bound: dict[int, set[str]] = {}  # scope -> names it binds other than by an import
        self._made: dict[int, set[str]] = {}  # scope -> names it gives a new blueprint
        self._attributes: set[str] = set()  # `self.bp` and the like that hold one
        # scope -> name -> (position, target, block it is in) of each import
        self._imports: dict[int, dict[str, list[tuple[tuple[int, int], str, int]]]] = {}

    def _read_scopes(self) -> None:
        stack: list[tuple[ast.AST, tuple[ast.AST, ...]]] = [(self._tree, (self._tree,))]
        while stack:
            node, scopes = stack.pop()
            bound = self._bound.setdefault(id(scopes[-1]), set())
            for _, value in ast.iter_fields(node):
                for child in value if isinstance(value, list) else [value]:
                    if not isinstance(child, ast.AST):
                        continue
                    inner = scopes
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                        # a method doesn't see the names of its class body
                        inner = (*(s for s in scopes if not isinstance(s, ast.ClassDef)), child)
                    elif isinstance(child, ast.ClassDef):
                        inner = (*scopes, child)
                    elif isinstance(child, ast.Call):
                        self._scopes[id(child)] = scopes
                    elif isinstance(child, (ast.Import, ast.ImportFrom)):
                        imports = _Imports(self._names.module_name, self._names.is_package)
                        imports.add(child)
                        for name, target in imports.map.items():
                            self._imports.setdefault(id(scopes[-1]), {}).setdefault(name, []).append(
                                ((child.lineno, child.col_offset), target, id(value)))
                    elif isinstance(child, ast.Name) and isinstance(child.ctx, ast.Store):
                        # a module's bare `bp: Blueprint` binds nothing
                        if not (isinstance(node, ast.AnnAssign) and node.value is None and scopes[-1] is self._tree):
                            bound.add(child.id)
                    elif isinstance(child, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
                        if _is_blueprint(child.value, self._names):
                            for target in child.targets if isinstance(child, ast.Assign) else [child.target]:
                                if isinstance(target, ast.Name):
                                    self._made.setdefault(id(scopes[-1]), set()).add(target.id)
                                elif isinstance(target, ast.Attribute) and (on := dotted(target)):
                                    self._attributes.add(on)
                    elif isinstance(child, ast.arg):
                        bound.add(child.arg)
                    elif isinstance(child, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)) and child.name:
                        bound.add(child.name)
                    elif isinstance(child, ast.MatchMapping) and child.rest:
                        bound.add(child.rest)
                    elif isinstance(child, ast.Global):
                        self._bound[id(self._tree)].update(child.names)
                    # decorators, defaults and base classes run in the enclosing scope
                    outside: list[ast.expr | None] = []
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                        bound.add(child.name)
                        outside += child.decorator_list
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                        outside += [*child.args.defaults, *child.args.kw_defaults]
                    elif isinstance(child, ast.ClassDef):
                        outside += [*child.bases, *(kw.value for kw in child.keywords)]
                    stack.extend((ast.Expr(value=node), scopes) for node in outside if node)
                    stack.append((child, inner))

    def resolve(self, name: str | None, call: ast.Call) -> str | None:
        """The blueprint `name` refers to at `call`, or None when it can't be told."""
        if not name or "()" in name or "[]" in name:
            return None
        if not self._bound:  # most files have no route or blueprint to look up
            self._read_scopes()
        head, _, rest = name.partition(".")
        scopes = self._scopes[id(call)]
        for scope in reversed(scopes):
            imported = self._imports.get(id(scope), {}).get(head, [])
            if head in self._bound.get(id(scope), ()):
                return head if head in self.own and scope is self._tree and not imported and not rest else None
            if not imported:
                continue
            if len({target for _, target, _ in imported}) > 1:
                # `bp` imported from several modules: follow only imports that run one after the other
                if scope is not scopes[-1] or len({block for _, _, block in imported}) > 1:
                    return None
                imported = [found for found in imported if found[0] < (call.lineno, call.col_offset)]
            if not imported:
                return None
            target = max(imported)[1]
            return f"{target}.{rest}" if rest else target
        return None

    def candidates(self, name: str | None, call: ast.Call) -> list[str]:
        """What `name` may refer to at `call` when several imports bind it."""
        head, _, rest = (name or "").partition(".")
        for scope in reversed(self._scopes.get(id(call), ())):
            if head in self._bound.get(id(scope), ()):
                return []
            if imported := self._imports.get(id(scope), {}).get(head):
                return sorted({f"{target}.{rest}" if rest else target for _, target, _ in imported})
        return []

    def is_unplaced_parent(self, name: str | None, call: ast.Call) -> bool:
        """Whether `name` is, or may be, a blueprint whose own place isn't known: one made in
        a function, or an argument. `def init_app(app)` and `def setup(server: Flask)` take
        the app, `def attach(parent)` may take a blueprint."""
        if name in self._attributes:
            return True
        for scope in reversed(self._scopes.get(id(call), ())):
            if name in self._made.get(id(scope), ()):
                return True
            if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                args = scope.args
                for arg in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg):
                    if arg and arg.arg == name:
                        # an annotation may be quoted
                        written = _str_const(arg.annotation) or (dotted(arg.annotation) if arg.annotation else None)
                        kind = self._names.qualify(written or "").split(".")[-1]
                        return kind == "Blueprint" or not ("app" in name.lower() or kind in {"Flask", "Quart"})
            if name in self._bound.get(id(scope), ()) or name in self._imports.get(id(scope), {}):
                return False
        return False


class _StarletteRoutes:
    """Routes from Starlette's route tables: `Route(path, endpoint, methods=[...])` in a
    list, `Router` or `Starlette`, and `app.add_route(...)`.

    A prefix from a `Mount` around the route is applied here. A table that is held in a
    variable and mounted elsewhere, in this file or another, becomes a `Mount` for the
    pipeline to join. A prefix that isn't a string literal is not followed.

    FastAPI's own `@app.get(...)` routes are found by `_decorator_entry_points`, never
    here. A FastAPI app only matters here as something that is mounted or mounts."""

    def __init__(self, tree: ast.Module, rel: str, imports: _Imports):
        self.rel = rel
        self.imports = imports
        self.entry_points: list[EntryPoint] = []
        # (entry point, variable holding its table)
        self.tables: list[tuple[EntryPoint, str]] = []
        self.mounts: list[Mount] = []
        self.enclosing_class: str | None = None
        if not any(t.split(".")[0] in {"starlette", "fastapi"} for t in imports.map.values()):
            return
        nodes = list(ast.walk(tree))
        self.classes = {n.name for n in nodes if isinstance(n, ast.ClassDef)}
        self.functions = {n.name for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        # a name given two tables may hold either one, so it is not followed
        held = Counter(name for n in nodes if (name := self._assigned(n)))
        self.names = {name for name, count in held.items() if count == 1}
        self.fastapi = {name for n in nodes if (name := self._assigned(n)) and isinstance(n.value, ast.Call)
                        and self._called(n.value) in _FASTAPI_ROUTERS}
        self._visit(tree)

    def _assigned(self, node: ast.AST) -> str | None:
        """`x` in `x = [Route(...)]`, `x = Router(...)` and the like."""
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            target = node.target
        else:
            return None
        return target.id if isinstance(target, ast.Name) and self._is_table(node.value) else None

    @staticmethod
    def _operands(node: ast.AST | None) -> list[ast.AST]:
        """`a + b + c` -> [a, b, c]. A loop, since generated code can join thousands."""
        found: list[ast.AST] = []
        stack = [node] if node is not None else []
        while stack:
            node = stack.pop()
            if isinstance(node, ast.BinOp):
                stack += [node.right, node.left]
            else:
                found.append(node)
        return found

    def _is_table(self, node: ast.AST | None) -> bool:
        return any(
            isinstance(part, (ast.List, ast.Tuple)) or isinstance(part, ast.Call)
            and self._called(part) in {_STARLETTE_ROUTE, _STARLETTE_MOUNT, *_STARLETTE_ROUTERS}
            for part in self._operands(node)
        )

    def _called(self, call: ast.Call) -> str:
        return self.imports.qualify(dotted(call.func) or "")

    def _visit(self, root: ast.AST) -> None:
        """Look for tables in code that isn't part of one."""
        outer = self.enclosing_class
        stack = [(root, outer)]
        while stack:
            node, self.enclosing_class = stack.pop()
            if self._read(node):
                continue
            inner = self.enclosing_class
            if isinstance(node, ast.ClassDef):
                inner = f"{inner}.{node.name}" if inner else node.name
            stack += [(child, inner) for child in reversed(list(ast.iter_child_nodes(node)))]
        self.enclosing_class = outer

    def _read(self, node: ast.AST) -> bool:
        """Read `node` if it declares a table, or adds to one."""
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and self._is_table(node.value):
            name = self._assigned(node)
            self._table(node.value, "", name if name in self.names else None)
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and node.target.id in self.names:
            self._table(node.value, "", node.target.id)
        elif isinstance(node, ast.Call) and self._is_table(node):
            self._table(node, "", None)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            receiver = dotted(node.func.value)
            owner = receiver if receiver in self.names else None
            if node.func.attr == "add_route":
                self._route(node, "", owner)
            elif node.func.attr == "mount":
                self._mount(node, "", owner)
            elif owner and node.func.attr in {"append", "extend", "insert"} and node.args:
                self._table(node.args[-1], "", owner)
            else:
                return False
        else:
            return False
        return True

    def _table(self, node: ast.AST | None, prefix: str, owner: str | None) -> None:
        """Read `node` as (part of) the table held in `owner`, served under `prefix`."""
        if isinstance(node, (ast.List, ast.Tuple)):
            for item in node.elts:
                # `[orders.router, users.router]` can be a list of FastAPI routers to include,
                # so an imported name is followed as `*orders.routes`, not as an element
                if not isinstance(item, (ast.Name, ast.Attribute)) or dotted(item) in self.names - self.fastapi:
                    self._table(item, prefix, owner)
        elif isinstance(node, ast.Starred):
            self._table(node.value, prefix, owner)
        elif isinstance(node, ast.BinOp):
            for part in self._operands(node):
                self._table(part, prefix, owner)
        elif isinstance(node, (ast.Name, ast.Attribute)):
            self._reference(node, prefix, owner)
        elif isinstance(node, ast.Call):
            called = self._called(node)
            if called == _STARLETTE_ROUTE:
                self._route(node, prefix, owner)
            elif called == _STARLETTE_MOUNT:
                self._mount(node, prefix, owner)
            elif called in _STARLETTE_ROUTERS:
                position = _STARLETTE_ROUTERS[called]
                routes = next((kw.value for kw in node.keywords if kw.arg == "routes"), None)
                self._table(routes or (node.args[position] if len(node.args) > position else None), prefix, owner)
            else:  # e.g. an app wrapped in a middleware, or a list built by a helper
                for child in ast.iter_child_nodes(node):
                    self._visit(child)
        elif node is not None:
            self._visit(node)

    def _mount(self, call: ast.Call, prefix: str, owner: str | None) -> None:
        """`Mount(path, app=None, routes=None)` and `app.mount(path, app)`."""
        kwargs = {kw.arg: kw.value for kw in call.keywords if kw.arg}
        path = _str_const(call.args[0] if call.args else kwargs.get("path"))
        inner = [*call.args[1:3], *(kwargs[name] for name in ("app", "routes") if name in kwargs)]
        for table in inner:
            if path is not None:
                self._table(table, join_route(prefix, path).rstrip("/"), owner)
            elif not isinstance(table, (ast.Name, ast.Attribute)):
                self._table(table, prefix, owner)

    def _reference(self, node: ast.Name | ast.Attribute, prefix: str, owner: str | None) -> None:
        name = dotted(node)
        if not name or "()" in name or "[]" in name or name == owner:
            return
        if name in self.names:
            target, router = self.imports.module_name, name
        elif name.partition(".")[0] in self.imports.map:
            target = self.imports.qualify(name)
            router = target.rpartition(".")[2]
        else:
            return
        self.mounts.append(Mount(framework="starlette", prefix=prefix, target=target, file=self.rel,
                                 line=node.lineno, router=router, via=owner))

    def _route(self, call: ast.Call, prefix: str, owner: str | None) -> None:
        """`Route(path, endpoint, methods=None)` and `app.add_route(path, route, methods=None)`."""
        kwargs = {kw.arg: kw.value for kw in call.keywords if kw.arg}
        raw_path = _str_const(call.args[0] if call.args else kwargs.get("path"))
        view = call.args[1] if len(call.args) > 1 else kwargs.get("endpoint") or kwargs.get("route")
        target = dotted(view) if view is not None else None
        if raw_path is None or not target or "()" in target or "[]" in target:
            return
        # an endpoint that isn't defined in this file is taken for a class by its name
        is_class = target in self.classes or (
            target not in self.functions and target.rpartition(".")[2][:1].isupper())
        receiver, _, attr = target.rpartition(".")
        if receiver == "self" and self.enclosing_class:
            target, local = f"{self.enclosing_class}.{attr}", True
        else:
            local = not receiver and target not in self.imports.map
        path = _STARLETTE_PATH_RE.sub(r"{\1}", join_route(prefix, raw_path))
        given = kwargs.get("methods") or (call.args[2] if len(call.args) > 2 else None)
        for method in self._methods(given, is_class):
            self.entry_points.append(
                EntryPoint(
                    kind="http_route", framework="starlette",
                    handler=f"{self.rel}::{target}" if local else self.imports.qualify(target),
                    file=self.rel, line=call.lineno, name=f"{method} {path}", method=method, path=path,
                )
            )
            if owner:
                self.tables.append((self.entry_points[-1], owner))

    def _methods(self, given: ast.AST | None, is_class: bool) -> list[str]:
        """The methods a route answers. "ANY" when they can't be read, and for a class
        (`HTTPEndpoint`), which the pipeline expands into the verbs it defines."""
        if given is None or isinstance(given, ast.Constant) and given.value is None:
            return ["ANY"] if is_class else ["GET"]  # Starlette's default for a function is GET
        if isinstance(given, (ast.List, ast.Tuple, ast.Set)) and given.elts:
            methods = [_str_const(e) for e in given.elts]
            if all(methods):
                return list(dict.fromkeys(m.upper() for m in methods if m))
        return ["ANY"]


class PythonAnalyzer:
    languages = ("python",)

    def analyze(self, source: SourceFile, text: str) -> FileResult:
        name = module_name_for(source.rel)
        module = Module(path=source.rel, language="python", name=name, lines=text.count("\n") + (0 if text.endswith("\n") or not text else 1))
        result = FileResult(module=module)
        try:
            tree = ast.parse(text, filename=source.rel)
        except (SyntaxError, ValueError) as exc:
            module.parse_error = f"{type(exc).__name__}: {exc}"
            return result

        imports = _Imports(name, source.rel.endswith("__init__.py"))
        nodes = list(ast.walk(tree))
        for node in nodes:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                imports.add(node)
        module.imports = dict(sorted(imports.map.items()))
        result.frameworks |= self._frameworks(imports)

        prefixes = self._router_prefixes(tree, imports)
        litestar_prefixes = self._litestar_handler_prefixes(tree, imports)
        groups, result.cli = self._cli_group_paths(tree, imports)
        top_imports = _Imports(name, imports.is_package)
        for node in _module_level_statements(tree):
            if not isinstance(node, (ast.Import, ast.ImportFrom)):
                continue
            top_imports.add(node)
            if isinstance(node, ast.ImportFrom) and node.names[0].name == "*":
                result.cli.stars.append(top_imports.source(node))
        result.cli.imports = top_imports.map
        if "add_command" in text or "add_typer" in text:
            result.cli.attached = self._cli_attachments(tree, result.cli.groups)
        result.cli.unread = self._cli_unread(tree, nodes, imports, top_imports.map)
        result.mounts.extend(self._include_router_mounts(tree, source.rel, imports, prefixes))
        result.blueprints = Blueprints(own=self._own_blueprints(tree, imports),
                                       imports=self._kept_imports(tree, top_imports))
        blueprint_names = _BlueprintNames(tree, imports, result.blueprints.own)
        result.blueprints.registered = self._registered_blueprints(nodes, imports, blueprint_names)
        redis_vars = self._client_vars(tree, imports, _REDIS_CLIENTS)
        es_vars = self._client_vars(tree, imports, _ES_CLIENTS)
        email_vars = self._client_vars(tree, imports, _EMAIL_CLIENTS)
        kafka_vars = self._client_vars(tree, imports, _KAFKA_CLIENTS)
        db_vars = self._db_vars(tree, imports)

        def add_function(node: ast.FunctionDef | ast.AsyncFunctionDef, qualname: str) -> None:
            visitor = _FunctionVisitor(imports, redis_vars, es_vars, email_vars, db_vars, kafka_vars)
            for stmt in node.body:
                visitor.visit(stmt)
            http_methods = set(visitor.request_methods)
            if http_methods:
                http_methods.add("GET")  # the non-POST branch of `if request.method == "POST"`
            http_methods |= _view_decorator_methods(node)
            module.functions.append(
                Function(
                    qualname=qualname,
                    line=node.lineno,
                    end_line=node.end_lineno or node.lineno,
                    params=_params(node) + [p for n, p in sorted(visitor.request_params.items())
                                            if n not in {a.arg for a in node.args.args + node.args.kwonlyargs}],
                    decorators=_decorator_names(node, imports),
                    calls=sorted(visitor.calls),
                    side_effects=sorted(visitor.effects, key=lambda e: (e.line, e.kind, e.call)),
                    docstring=_first_doc_line(node),
                    is_async=isinstance(node, ast.AsyncFunctionDef),
                    http_methods=sorted(http_methods),
                    call_sites=dict(sorted(visitor.call_sites.items())),
                    method_branches=sorted(visitor.branches, key=lambda b: (b.start, b.method)),
                )
            )
            result.entry_points.extend(self._decorator_entry_points(node, qualname, source.rel, imports, prefixes,
                                                                    litestar_prefixes, groups,
                                                                    result.cli, result.blueprints, blueprint_names))

        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                add_function(node, node.name)
            elif isinstance(node, ast.ClassDef):
                methods = []
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        methods.append(item.name)
                        add_function(item, f"{node.name}.{item.name}")
                bases = [imports.qualify(b) for b in (dotted(b) for b in node.bases) if b]
                module.classes.append(
                    Class(name=node.name, line=node.lineno, bases=bases, methods=methods, docstring=_first_doc_line(node))
                )
                if "/management/commands/" in f"/{source.rel}" and node.name == "Command" and "handle" in methods:
                    command = source.rel.rsplit("/", 1)[-1][: -len(".py")]
                    result.entry_points.append(
                        EntryPoint(
                            kind="cli_command", framework="django", handler=f"{source.rel}::Command.handle",
                            file=source.rel, line=node.lineno, name=f"manage.py {command}",
                        )
                    )
                    result.frameworks.add("django")

        if source.rel.endswith("urls.py"):
            eps, mounts = self._django_urls(tree, source.rel, imports)
            result.entry_points.extend(eps)
            result.mounts.extend(mounts)
            if eps or mounts:
                result.frameworks.add("django")

        call_eps = self._call_entry_points(tree, source.rel, imports, prefixes, result.blueprints, blueprint_names)
        if any(ep.framework == "flask" for ep in call_eps):
            result.frameworks.add("flask")
        result.entry_points.extend(call_eps)

        starlette = _StarletteRoutes(tree, source.rel, imports)
        if starlette.entry_points:
            result.frameworks.add("starlette")
        result.entry_points.extend(starlette.entry_points)
        result.route_tables.extend(starlette.tables)
        result.mounts.extend(starlette.mounts)
        return result

    # -- frameworks ---------------------------------------------------------

    @staticmethod
    def _frameworks(imports: _Imports) -> set[str]:
        found = set()
        targets = set(imports.map.values())
        for fw in ("flask", "fastapi", "litestar", "django", "celery", "click", "typer", "apscheduler"):
            if any(t == fw or t.startswith(fw + ".") for t in targets):
                found.add(fw)
        if "flask" not in found and any(t.startswith("flask_") for t in targets):
            found.add("flask")
        return found

    @staticmethod
    def _litestar_handler_prefixes(tree: ast.Module, imports: _Imports) -> dict[str, str]:
        """`Router(path="/v1", route_handlers=[...])` and `Controller(path=..., route_handlers=[...])`
        put a prefix in front of the handlers they list, including nested routers."""
        groups: dict[str, ast.Call] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and len(node.targets) == 1:
                target = node.targets[0]
                ctor = (dotted(node.value.func) or "").split(".")[-1]
                if isinstance(target, ast.Name) and ctor in {"Router", "Controller"}:
                    groups[target.id] = node.value

        prefixes: dict[str, str] = {}

        def walk(call: ast.Call, prefix: str, seen: frozenset[str]) -> None:
            own = next((_str_const(k.value) or "" for k in call.keywords if k.arg == "path"), "")
            here = join_route(prefix, own) if own else prefix
            listed = next((k.value for k in call.keywords if k.arg == "route_handlers"), None)
            if not isinstance(listed, (ast.List, ast.Tuple)):
                return
            for element in listed.elts:
                short = (dotted(element) or "").rsplit(".", 1)[-1]
                if not short:
                    continue
                if short in groups and short not in seen:
                    walk(groups[short], here, seen | {short})
                else:
                    prefixes.setdefault(short, here)

        for name, call in groups.items():
            if name not in prefixes:
                walk(call, "", frozenset({name}))

        # `class UserController(Controller): path = "/users"` prefixes its own handlers,
        # on top of any router that lists the class in its route_handlers.
        for node in ast.walk(tree):
            if not isinstance(node, ast.ClassDef):
                continue
            bases = [(imports.qualify(dotted(base) or "") or "") for base in node.bases]
            if not any(base.startswith("litestar.") and base.endswith("Controller") for base in bases):
                continue
            own = next(
                (_str_const(stmt.value) or "" for stmt in node.body
                 if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1
                 and isinstance(stmt.targets[0], ast.Name) and stmt.targets[0].id == "path"),
                "",
            )
            outer = prefixes.get(node.name, "")
            class_prefix = join_route(outer, own) if own else outer
            for method in node.body:
                if isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    # Keyed by the qualified name: two controllers in one module can
                    # both define `remove`, and one bare-name key would give them
                    # whichever prefix was recorded first.
                    prefixes.setdefault(f"{node.name}.{method.name}", class_prefix)
        return prefixes

    @staticmethod
    def _router_prefixes(tree: ast.Module, imports: _Imports) -> dict[str, str]:
        """`bp = Blueprint(..., url_prefix="/api")` / `router = APIRouter(prefix="/api")`."""
        prefixes: dict[str, str] = {}
        for node in tree.body:
            if not (isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and len(node.targets) == 1):
                continue
            target = node.targets[0]
            ctor = imports.qualify(dotted(node.value.func) or "").split(".")[-1]
            if not isinstance(target, ast.Name) or ctor not in {"Blueprint", "APIRouter"}:
                continue
            for kw in node.value.keywords:
                if kw.arg in {"url_prefix", "prefix"} and _str_const(kw.value):
                    prefixes[target.id] = _str_const(kw.value) or ""
        return prefixes

    @staticmethod
    def _own_blueprints(tree: ast.Module, imports: _Imports) -> dict[str, str | None]:
        """Module-level `bp = Blueprint("orders", __name__, url_prefix="/orders")`, with its
        prefix ("" when it has none). A name bound twice is left out."""
        own: dict[str, str | None] = {}
        for node in _module_level_statements(tree):
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
            elif isinstance(node, ast.AnnAssign):
                target = node.target
            else:
                continue
            if isinstance(target, ast.Name) and _is_blueprint(node.value, imports):
                readable, prefix = _url_prefix(node.value)
                own[target.id] = (prefix or "") if readable else None
        if own:
            bound = _bound_at_top(_module_level_nodes(tree))
            own = {name: prefix for name, prefix in own.items() if bound[name] == 1}
        return own

    @staticmethod
    def _kept_imports(tree: ast.Module, imports: _Imports) -> dict[str, str]:
        """The module-level imports whose name isn't bound to anything else in the module."""
        top = _module_level_nodes(tree)
        bound = _bound_at_top(top)
        same: Counter[tuple[str, str]] = Counter()
        for node in top:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                one = _Imports(imports.module_name, imports.is_package)
                one.add(node)
                same.update(one.map.items())
            elif isinstance(node, ast.AnnAssign) and node.value is None and isinstance(node.target, ast.Name):
                bound[node.target.id] -= 1  # `bp: Blueprint` binds nothing
        return {name: target for name, target in imports.map.items() if same[name, target] == bound[name]}

    @staticmethod
    def _registered_blueprints(
        nodes: list[ast.AST], imports: _Imports, names: _BlueprintNames
    ) -> list[tuple[str, list[str], bool, str | None]]:
        """Each `parent.register_blueprint(child, url_prefix=...)` whose child is known."""
        found = []
        for node in nodes:
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "register_blueprint"):
                continue
            kwargs = {kw.arg: kw.value for kw in node.keywords}
            child = names.resolve(dotted(node.args[0] if node.args else kwargs.get("blueprint")), node)
            on = dotted(node.func.value)
            parent = names.resolve(on, node)
            readable, prefix = _url_prefix(node)
            if child:
                unknown = parent is None and names.is_unplaced_parent(on, node)
                parents = [parent] if parent else names.candidates(on, node)
                found.append((child, parents, readable and not unknown, prefix))
        return found

    @staticmethod
    def _cli_group_paths(
        tree: ast.Module, imports: _Imports
    ) -> tuple[dict[str, list[str]], CliGroups]:
        """Command path of each click group / typer app defined in this file, and
        each one's (parent, name) for the pipeline to join across files:
        `@cli.group("apps")` and `app.add_typer(sub, name="apps")` nest under
        their parent, while `@click.group()` and an un-added `typer.Typer()`
        are the program itself.

        Only this file is read, so a group whose name could change in a way not
        read here keeps `cli <name>`: a name from a variable or `**kwargs`, a
        name bound twice, a group attached by hand (`add_command`, a loop,
        `commands=[...]`), a same-named sibling, a non-click decorator under a
        group named from its function, or a name click/typer versions spell
        differently; a file `_group_classes_here` flags gets no paths. The
        pipeline then follows `add_command`, here and in other files, and
        `add_typer` in other files (`_apply_cli_groups`)."""
        if not any(t.startswith(("click", "typer")) for t in imports.map.values()):
            return {}, CliGroups()
        group_classes = _group_classes_here(tree, imports)
        if group_classes is None:
            return {}, CliGroups({name: (None, None) for name in _click_programs(tree, imports)})
        unknown = object()  # a parent or name we can't resolve
        parents: dict[str, list[tuple[object, object]]] = {}  # variable -> [(parent variable or None, name)]
        # parent variable -> [(owner, name or unknown)] per child: same-named children replace each other
        claims: dict[str, list[tuple[object, object]]] = {}

        def claim(parent: str, owner: object, names: object) -> None:
            for name in names if isinstance(names, set) else {names}:
                claims.setdefault(parent, []).append((owner, name))
        own: dict[str, object] = {}  # top click group -> the name it gives itself
        by_hand: set[str] = set()  # groups passed to add_command here
        typers: dict[str, object] = {}  # module-level typer.Typer() variable -> its literal name, None, or unknown
        top = _module_level_nodes(tree)
        top_ids = {id(node) for node in top}
        top_bound = _bound_at_top(top)
        ambiguous = _rebound_names(tree, top_bound)  # names whose group may not be the one read here
        up = {id(child): node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}

        def literal(node: ast.AST | None) -> object:
            if node is None or (isinstance(node, ast.Constant) and node.value is None):
                return None
            return _str_const(node) or unknown

        # 1. Groups from decorators, and module-level typer apps.
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for index, dec in enumerate(node.decorator_list):
                    call = dec if isinstance(dec, ast.Call) else None
                    raw = dotted(call.func if call else dec) or ""
                    kind = imports.qualify(raw).split(".")[-1]
                    receiver = raw.rpartition(".")[0]
                    if kind not in {"command", "group"} or imports.qualify(receiver).startswith("click_option_group"):
                        continue  # `@optgroup.group("Server")` groups options, not commands
                    pos = call.args[0] if call and call.args else None
                    kw = next((k.value for k in call.keywords if k.arg == "name"), None) if call else None
                    name = literal(pos if pos is not None else kw)
                    if call and any(k.arg is None for k in call.keywords):
                        name = unknown  # `**options` may carry a name
                    if kind == "command":  # its name, for clashes with a sibling group
                        if receiver and imports.qualify(receiver) not in {"click", "typer"}:
                            claim(receiver, id(dec), _possible_names(node.name) if name is None else name)
                        continue
                    if id(node) not in top_ids and top_bound[node.name]:
                        ambiguous.add(node.name)  # a group in a function or class may shadow a module-level name
                    if (imports.qualify(receiver) == "click" if receiver
                            else imports.qualify(raw).startswith("click.")):
                        parents.setdefault(node.name, []).append((None, None))
                        receiver = ""  # a program's top group; its own name is used if another file attaches it
                    claimed = name
                    if name is None:  # named from the function, unless a wrapper below may change __name__
                        wrapped = not all(imports.qualify(dotted(below.func if isinstance(below, ast.Call) else below)
                                                          or "").startswith("click.")
                                          for below in node.decorator_list[index + 1:])
                        name = unknown if wrapped else _click_default_name(node.name) or unknown
                        claimed = _possible_names(node.name)
                    if not receiver:
                        own[node.name] = name
                        continue
                    claim(receiver, node.name, claimed)
                    parents.setdefault(node.name, []).append((receiver, name))
            elif (id(node) in top_ids and isinstance(node, (ast.Assign, ast.AnnAssign))
                  and isinstance(target := node.targets[0] if isinstance(node, ast.Assign) else node.target, ast.Name)
                  and (isinstance(node, ast.AnnAssign) or len(node.targets) == 1)
                  and isinstance(node.value, ast.Call)
                  and imports.qualify(dotted(node.value.func) or "") in {"typer.Typer", "typer.main.Typer"}):
                typers[target.id] = literal(next((k.value for k in node.value.keywords if k.arg == "name"), None))
        # 2. typer < 0.14 also took a name from sub.callback(...); read before add_typer below.
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "callback"
                    and isinstance(node.func.value, ast.Name) and node.func.value.id in typers
                    and (node.args or any(k.arg == "name" for k in node.keywords))):
                typers[node.func.value.id] = unknown
        aliases = _group_aliases(tree, set(parents) | set(typers))
        # 3. Groups attached by a call: add_typer is followed here, add_command by the pipeline.
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            if node.func.attr == "add_command":
                cmd = node.args[0] if node.args else next((k.value for k in node.keywords if k.arg == "cmd"), None)
                if isinstance(cmd, ast.Name):
                    by_hand.add(cmd.id)
                given = node.args[1] if len(node.args) > 1 else next((k.value for k in node.keywords
                                                                      if k.arg == "name"), None)
                name = literal(given)
                if name is None:  # its own name: an import's is usually its variable's, anything else is unknown
                    ref = dotted(cmd) or "" if cmd is not None else ""  # `users`, or `users.cli` after `import users`
                    imported = ref.split(".")[0] in imports.map and "(" not in ref and given is None and not any(
                        k.arg is None for k in node.keywords)
                    name = _possible_names(ref.rpartition(".")[2]) if imported else unknown
                if receiver := dotted(node.func.value):
                    claim(receiver, id(node), name)
            elif node.func.attr == "add_typer":
                var = node.args[0].id if node.args and isinstance(node.args[0], ast.Name) else None
                if var not in typers or id(node) not in top_ids:  # a sub-app not read here, or in a function
                    if receiver := dotted(node.func.value):  # without a literal name it may take any sibling's
                        claim(receiver, id(node), _str_const(next((k.value for k in node.keywords if k.arg == "name"),
                                                                  None)) or unknown)
                    if var in typers:
                        parents.setdefault(var, []).append((unknown, unknown))
                    continue
                # add_typer(name=) wins over Typer(name=); name=None merges the commands into the parent
                kw = next((k for k in node.keywords if k.arg == "name"), None)
                name = literal(kw.value) if kw else typers[var]
                parents.setdefault(var, []).append((dotted(node.func.value) or unknown,
                                                    unknown if name is None else name))
                if receiver := dotted(node.func.value):
                    claim(receiver, var, unknown if name is None else name)
        for var in typers:
            parents.setdefault(var, [(None, None)])
        for alias, group in aliases.items():  # `p = db; p.add_command(x, "schema")` adds to db
            claims.setdefault(group, []).extend(claims.get(alias, []))
        for var, links in parents.items():  # another child of the same parent may take this name
            if len(links) == 1 and isinstance(links[0][0], str):
                parent, name = links[0]
                if any(owner != var and other in {name, unknown} for owner, other in claims.get(parent, [])):
                    ambiguous.add(var)
        roots = {var for var, links in parents.items() if links == [(None, None)]}
        typer_values = {id(node.value) for node in top if isinstance(node, (ast.Assign, ast.AnnAssign))
                        and isinstance(node.targets[0] if isinstance(node, ast.Assign) else node.target, ast.Name)
                        and getattr(node.targets[0] if isinstance(node, ast.Assign) else node.target, "id", "") in typers}
        made = sum(1 for node in ast.walk(tree) if isinstance(node, ast.Call) and id(node) not in typer_values  # programs
                   and (dotted(node.func) in group_classes or (dotted(node.func) or "").rpartition(".")[2].endswith(
                       ("Group", "MultiCommand", "CommandCollection", "Typer"))))
        values = _attached_as_values(tree, up, top_ids, set(parents), roots, len(roots) + made > 1)
        ambiguous |= values
        unread = ambiguous - (_click_programs(tree, imports) - values)
        table: dict[str, tuple[str | None, str | None] | None] = {name: None for name in unread}
        for var, found in parents.items():
            parent, name = found[0]
            if var in unread or len(set(found)) > 1 or parent is unknown or (parent is not None and name is unknown):
                table[var] = None
            else:
                name = own.get(var, typers.get(var)) if parent is None else name
                table[var] = (parent, name if isinstance(name, str) else None)
        ambiguous |= by_hand  # attached under a second name here, which the pipeline follows

        # 4. Walk each chain child-first, without recursion: chains can be deep.
        paths: dict[str, list[str] | None] = {}
        for var in parents:
            chain: list[str] = []
            cur = var
            while cur not in paths:
                links = parents.get(cur)
                if cur in chain or not links or len(set(links)) > 1 or cur in ambiguous:
                    paths[cur] = None
                    break
                parent, name = links[0]
                if parent is None:
                    paths[cur] = []
                    break
                if not isinstance(parent, str) or not isinstance(name, str):
                    paths[cur] = None
                    break
                chain.append(cur)
                cur = parent
            base = paths[cur]
            for child in reversed(chain):
                base = None if base is None else [*base, parents[child][0][1]]
                paths[child] = base
        declared = [(var, parent, name) for var, links in parents.items() for parent, name in links
                    if isinstance(parent, str) and isinstance(name, str)]
        return {var: path for var, path in paths.items() if path is not None}, CliGroups(table, declared)

    @staticmethod
    def _cli_attachments(tree: ast.Module, groups: dict[str, object]) -> list[tuple[str, str | None, str | None]]:
        """Each `parent.add_command(child, "name")` and `parent.add_typer(child, name="name")`
        as (child, parent, name). The parent is None when the call can't be read: inside a
        function, a name from a variable or `**kwargs`, a parent bound twice, or a file
        whose own group class may rename what is added to it."""
        calls = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                 and isinstance(node.func, ast.Attribute) and node.func.attr in {"add_command", "add_typer"}]
        top = _module_level_nodes(tree)
        top_ids = {id(node) for node in top}
        rebound = _rebound_names(tree, _bound_at_top(top))
        renames = any(isinstance(node, ast.FunctionDef) and node.name == "add_command" and not _plain_add_command(node)
                      for node in ast.walk(tree))
        attached: list[tuple[str, str | None, str | None]] = []
        for call in calls:
            kwargs = {kw.arg: kw.value for kw in call.keywords}
            args = [*call.args, *(kwargs[key] for key in ("cmd", "typer_instance") if key in kwargs)]
            child, parent = dotted(args[0]) if args else None, dotted(call.func.value)
            if not child:
                continue
            named = kwargs.get("name") or (args[1] if len(args) > 1 else None)
            if (renames or id(call) not in top_ids or None in kwargs or (named is not None and not _str_const(named))
                    or (parent and parent not in groups and parent.split(".")[0] in rebound)):
                parent = None
            attached.append((child, parent, _str_const(named)))
        return attached

    @staticmethod
    def _cli_unread(tree: ast.Module, nodes: list[ast.AST], imports: _Imports, top_imports: dict[str, str]) -> set[str]:
        """Imported names this file passes on as a value, so that a group among them may
        be attached in a way `_cli_attachments` doesn't read. Fine are calling one, reading
        its attributes, attaching it, another name inside a function (`a = cli`) that isn't
        passed on itself, and uses that never attach it: `runner.invoke(cli)`, `Context(cli)`,
        `isinstance(cli, ...)` and `CommandCollection(sources=[cli])`, which adds no level."""
        rebound: set[str] | None = None
        fine: set[int] = set()
        renamed: list[tuple[str, ast.AST]] = []
        top = {id(node) for node in _module_level_statements(tree)}
        values: list[ast.Name | ast.Attribute] = []
        for node in nodes:
            if isinstance(node, ast.Name):
                values.append(node)
            elif isinstance(node, ast.Attribute):
                values.append(node)
                fine.add(id(node.value))
            elif (isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, (ast.Name, ast.Attribute))
                    and id(node) not in top):  # another file may import a module-level one
                target = node.targets[0] if isinstance(node, ast.Assign) else node.target
                if isinstance(target, ast.Name):
                    renamed.append((target.id, node.value))
            elif isinstance(node, ast.Call):
                fine.add(id(node.func))
                func = getattr(node.func, "attr", getattr(node.func, "id", ""))
                if func in {"add_command", "add_typer"}:
                    if rebound is None:
                        rebound = _rebound_names(tree, _bound_at_top(_module_level_nodes(tree)))
                    for child in [*node.args[:1], *(kw.value for kw in node.keywords if kw.arg in {"cmd", "typer_instance"})]:
                        head = (dotted(child) or "").split(".")[0]
                        if head in top_imports and head not in rebound:
                            fine.add(id(child))
                elif func in {"invoke", "Context", "isinstance"}:
                    fine.update(id(arg) for arg in node.args[:1])
                elif func == "CommandCollection":
                    fine.update(id(cli) for arg in [*node.args, *(kw.value for kw in node.keywords)]
                                if isinstance(arg, (ast.List, ast.Tuple)) for cli in arg.elts)
        passed = [node for node in values if id(node) not in fine and isinstance(node.ctx, ast.Load)]
        own = {node.id for node in passed if isinstance(node, ast.Name)}
        unused = {id(value) for name, value in renamed if name not in own}
        names = {name for node in passed if id(node) not in unused
                 and (name := dotted(node)) and name.split(".")[0] in imports.map}
        if not names:
            return set()
        targets: dict[str, set[str]] = {}  # a name may be imported from two places
        for node in nodes:
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                one = _Imports(imports.module_name, imports.is_package)
                one.add(node)
                for local, target in one.map.items():
                    targets.setdefault(local, set()).add(target)
        return {target + name[len(head):] for name in names for head in [name.split(".")[0]] for target in targets.get(head, ())}

    @staticmethod
    def _client_vars(tree: ast.Module, imports: _Imports, client_ctors: set[str]) -> frozenset[str]:
        """Names bound to one of `client_ctors` constructors anywhere in the file:
        `cache = redis.Redis()` at module level or inside a function, or
        `with Client() as client:`."""
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target, value = node.targets[0], node.value
            elif isinstance(node, ast.withitem):
                target, value = node.optional_vars, node.context_expr
            else:
                continue
            if (isinstance(target, ast.Name) and isinstance(value, ast.Call)
                    and imports.qualify(dotted(value.func) or "") in client_ctors):
                found.add(target.id)
        return frozenset(found)

    @staticmethod
    def _db_vars(tree: ast.Module, imports: _Imports) -> frozenset[str]:
        """Names, such as `c` or `self.c`, bound to a database cursor or connection
        anywhere in the file: the result of a `.cursor()` or `connect()` call, also
        when awaited or wrapped in `contextlib.closing()`."""
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                targets, value = node.targets, node.value
            elif isinstance(node, (ast.AnnAssign, ast.NamedExpr)):
                targets, value = [node.target], node.value
            elif isinstance(node, ast.withitem):
                targets, value = [node.optional_vars], node.context_expr
            else:
                continue
            if isinstance(value, ast.Await):
                value = value.value
            if isinstance(value, ast.Call) and value.args \
                    and imports.qualify(dotted(value.func) or "") == "contextlib.closing":
                value = value.args[0]
            if isinstance(value, ast.Call) \
                    and _segments(imports.qualify(dotted(value.func) or ""))[-1] in {"cursor", "connect"}:
                found.update(name for name in map(dotted, filter(None, targets)) if name)
        return frozenset(found)

    @staticmethod
    def _include_router_mounts(tree: ast.Module, rel: str, imports: _Imports, own: dict[str, str]) -> list[Mount]:
        """FastAPI `app.include_router(router, prefix="/v1")` becomes a mount on the
        module that defines the router, limited to that router's routes. The
        including router's own prefix comes first."""
        if not any(t.startswith("fastapi") for t in imports.map.values()):
            return []
        routers = set()  # names bound to APIRouter() in this file
        for node in tree.body:
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call) and len(node.targets) == 1:
                ctor = imports.qualify(dotted(node.value.func) or "").split(".")[-1]
                if ctor == "APIRouter" and isinstance(node.targets[0], ast.Name):
                    routers.add(node.targets[0].id)

        def concat(prefix: str, route: str) -> str:
            return join_route(prefix, route) if prefix and route else prefix or route

        mounts: list[Mount] = []
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "include_router"):
                continue
            kwargs = {kw.arg: kw.value for kw in node.keywords}
            router = node.args[0] if node.args else kwargs.get("router")
            prefix = _str_const(kwargs["prefix"]) if "prefix" in kwargs else ""
            name = dotted(router) if router is not None else None
            if prefix is None or not name or "()" in name or "[]" in name:
                continue  # a prefix from a variable, or a router we can't name
            prefix = concat(own.get(dotted(node.func.value) or "", ""), prefix)
            if name in routers:  # a router in this file: chain through the router it was included on
                mounts.append(Mount(framework="fastapi", prefix=prefix, target=imports.module_name, file=rel,
                                    line=node.lineno, router=name, via=dotted(node.func.value)))
            elif "." in name or name in imports.map:
                target = imports.qualify(name)
                mounts.append(Mount(framework="fastapi", prefix=prefix, target=target, file=rel,
                                    line=node.lineno, router=target.rpartition(".")[2],
                                    via=dotted(node.func.value)))
        return mounts

    # -- entry points ---------------------------------------------------------

    @staticmethod
    def _route_methods(keywords: list[ast.keyword], default: str) -> list[str]:
        """Extract uppercase HTTP methods from a `methods=[...]` keyword, or `[default]`.
        A set counts only when every element is a string literal. A method named twice counts once."""
        for kw in keywords:
            if kw.arg == "methods" and (isinstance(kw.value, (ast.List, ast.Tuple)) or isinstance(kw.value, ast.Set)
                                        and all(_str_const(e) is not None for e in kw.value.elts)):
                names = [m.upper() for m in (_str_const(e) for e in kw.value.elts) if m]
                return list(dict.fromkeys(names)) or [default]
        return [default]

    def _decorator_entry_points(self, func, qualname, rel, imports, prefixes, litestar_prefixes, groups, cli: CliGroups,
                                blueprints: Blueprints, blueprint_names: _BlueprintNames) -> list[EntryPoint]:
        eps: list[EntryPoint] = []
        handler = f"{rel}::{qualname}"
        params = _params(func)
        for dec in func.decorator_list:
            call = dec if isinstance(dec, ast.Call) else None
            raw_name = dotted(call.func if call else dec)
            if not raw_name:
                continue
            qualified = imports.qualify(raw_name)
            segs = qualified.split(".")
            attr, receiver = segs[-1], raw_name.rsplit(".", 1)[0] if "." in raw_name else ""

            # Litestar routes are bare decorators imported from litestar (`@get("/x")`), with
            # no app or router receiver, a positional or `path=` target that may be a list,
            # and `{param:type}` path converters.
            if call is not None and not receiver and attr in HTTP_METHODS and qualified.startswith("litestar."):
                target = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "path"), None)
                raw_paths = ([_str_const(e) for e in target.elts] if isinstance(target, (ast.List, ast.Tuple))
                             else [_str_const(target)])
                prefix = litestar_prefixes.get(qualname, "")
                for raw_path in raw_paths:
                    # `@get()` with no path is the controller's (or router's) root.
                    if raw_path is None:
                        path = normalize_path(prefix or "/")
                    else:
                        path = normalize_path(join_route(prefix, litestar_path(raw_path)))
                    eps.append(
                        EntryPoint(
                            kind="http_route", framework="litestar", handler=handler, file=rel, line=func.lineno,
                            name=f"{attr.upper()} {path}", method=attr.upper(), path=path, params=params,
                        )
                    )
                continue

            # Flask / FastAPI routes
            path_arg = None
            if call and attr in ("route", *HTTP_METHODS) and receiver:
                # Flask's `route(rule=...)` / FastAPI's `get(path=...)` keyword forms
                kw_name = "rule" if attr == "route" else "path"
                path_arg = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == kw_name), None)
            if path_arg is not None and _str_const(path_arg) is not None:
                raw_path = _str_const(path_arg) or ""
                methods = self._route_methods(call.keywords, "GET") if attr == "route" else [attr.upper()]
                framework = "fastapi" if any(t.startswith("fastapi") for t in imports.map.values()) else "flask"
                path = normalize_path(join_route(prefixes.get(receiver, ""), raw_path))
                blueprint = blueprint_names.resolve(receiver, call) if framework == "flask" else None
                for method in methods:
                    eps.append(
                        EntryPoint(
                            kind="http_route", framework=framework, handler=handler, file=rel, line=func.lineno,
                            name=f"{method} {path}", method=method, path=path, params=params,
                        )
                    )
                    if blueprint:
                        blueprints.routes.append((eps[-1], blueprint, raw_path))
                continue

            # Django REST framework / django.views.decorators method restrictions are
            # applied in _django_urls via func_methods; nothing to emit here.

            # click / typer
            if attr == "command" and any(t.startswith(("click", "typer")) for t in imports.map.values()):
                fw = "typer" if any(t.startswith("typer") for t in imports.map.values()) else "click"
                pos = call.args[0] if call and call.args else None
                kw = next((k.value for k in call.keywords if k.arg == "name"), None) if call else None
                cmd = _str_const(pos) or _str_const(kw) or func.name.replace("_", "-")
                eps.append(
                    EntryPoint(kind="cli_command", framework=fw, handler=handler, file=rel, line=func.lineno,
                               name=" ".join(["cli", *groups.get(receiver, []), cmd]), params=params)
                )
                cli.commands.append((eps[-1], receiver, cmd))
                continue

            # Celery tasks are consumed from a broker queue -> message handlers.
            if qualified in {"celery.shared_task"} or (attr == "task" and receiver and "celery" in {t.split(".")[0] for t in imports.map.values()}):
                eps.append(
                    EntryPoint(kind="message_handler", framework="celery", handler=handler, file=rel, line=func.lineno,
                               name=f"task {func.name}", params=params)
                )
                continue
            if attr in {"periodic_task", "scheduled_job"}:
                eps.append(
                    EntryPoint(kind="scheduled_job", framework="celery" if attr == "periodic_task" else "apscheduler",
                               handler=handler, file=rel, line=func.lineno, name=f"job {func.name}")
                )
        return eps

    def _call_entry_points(
        self,
        tree: ast.Module,
        rel: str,
        imports: _Imports,
        prefixes: dict[str, str],
        blueprints: Blueprints,
        blueprint_names: _BlueprintNames,
    ) -> list[EntryPoint]:
        """Entry points registered by a call rather than a decorator."""
        as_view_vars: dict[str, str] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                callee = dotted(node.value.func) or ""
                if callee.endswith(".as_view"):
                    cls_target = callee[: -len(".as_view")]
                    if cls_target and "()" not in cls_target:
                        for target_node in node.targets:
                            if isinstance(target_node, ast.Name):
                                as_view_vars[target_node.id] = cls_target

        eps: list[EntryPoint] = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = dotted(node.func) or ""
            last = name.split(".")[-1]
            receiver = name.rsplit(".", 1)[0] if "." in name else ""
            # Flask app.add_url_rule(rule, endpoint=None, view_func=None, ...)
            if last == "add_url_rule" and receiver:
                kwargs = {kw.arg: kw.value for kw in node.keywords if kw.arg}
                raw_path = _str_const(node.args[0] if node.args else kwargs.get("rule"))
                view = kwargs.get("view_func") or (node.args[2] if len(node.args) >= 3 else None)
                if raw_path is None or view is None:
                    continue
                if isinstance(view, ast.Call) and (dotted(view.func) or "").endswith(".as_view"):
                    target = (dotted(view.func) or "")[: -len(".as_view")]
                    is_as_view = True
                else:
                    raw_view = dotted(view)
                    if raw_view and raw_view in as_view_vars:
                        target = as_view_vars[raw_view]
                        is_as_view = True
                    else:
                        target = raw_view
                        is_as_view = False
                if not target or "()" in target or "[]" in target:
                    continue
                local = target if "." not in target and target not in imports.map else None
                handler = f"{rel}::{local}" if local else imports.qualify(target)
                path = normalize_path(join_route(prefixes.get(receiver, ""), raw_path))
                blueprint = blueprint_names.resolve(receiver, node)
                for method in self._route_methods(node.keywords, "ANY" if is_as_view else "GET"):
                    eps.append(
                        EntryPoint(
                            kind="http_route",
                            framework="flask",
                            handler=handler,
                            file=rel,
                            line=node.lineno,
                            name=f"{method} {path}",
                            method=method,
                            path=path,
                        )
                    )
                    if blueprint:
                        blueprints.routes.append((eps[-1], blueprint, raw_path))
            # scheduler.add_job(func, "cron", ...)
            elif last == "add_job" and node.args:
                target = dotted(node.args[0])
                if target and "()" not in target:
                    eps.append(EntryPoint(kind="scheduled_job", framework="apscheduler",
                                          handler=imports.qualify(target) if "." in target or target in imports.map else f"{rel}::{target}",
                                          file=rel, line=node.lineno, name=f"job {target.split('.')[-1]}"))
            # schedule.every(...).<unit>.do(func)
            elif last == "do" and name.startswith("schedule.every") and node.args:
                target = dotted(node.args[0])
                if target:
                    eps.append(EntryPoint(kind="scheduled_job", framework="schedule",
                                          handler=imports.qualify(target) if target in imports.map else f"{rel}::{target}",
                                          file=rel, line=node.lineno, name=f"job {target.split('.')[-1]}"))
            # channel.basic_consume(queue=..., on_message_callback=func)
            elif last == "basic_consume":
                for kw in node.keywords:
                    if kw.arg == "on_message_callback":
                        target = dotted(kw.value)
                        if target:
                            eps.append(EntryPoint(kind="message_handler", framework="pika",
                                                  handler=imports.qualify(target) if target in imports.map else f"{rel}::{target}",
                                                  file=rel, line=node.lineno, name=f"consumer {target.split('.')[-1]}"))
        eps.extend(self._argparse_entry_points(tree, rel, imports))
        return eps

    @staticmethod
    def _argparse_entry_points(tree: ast.Module, rel: str, imports: _Imports) -> list[EntryPoint]:
        """argparse sub-commands: `sub.add_parser("run")` plus `.set_defaults(func=handler)`
        on it, chained or through a variable. Nested sub-commands keep their
        full path ("cli db migrate"). Params are the sub-command's own
        `add_argument()` calls, not the options of the parsers above it."""
        parsers: dict[str, list[str]] = {}  # variable -> command path of a sub-command parser
        arguments: dict[str, list[Param]] = {}  # parser or argument-group variable -> its params
        helpers: dict[tuple[str, int], list[Param]] = {}  # (function, position) -> params it adds to that argument
        shared: list[tuple[list[Param], list[Param]]] = []  # (params, more params that also end up on it)
        groups: dict[str, list[str]] = {}  # variable -> command path an add_subparsers() hangs off
        classes = [n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)]
        methods = {n for c in classes for n in c.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        local_defs = {n.name for n in ast.walk(tree)
                      if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n not in methods}

        def receiver(node: ast.AST | None, method: str) -> ast.expr | None:
            """The `x` of an `x.<method>(...)` call."""
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == method:
                return node.func.value
            return None

        def parser_path(node: ast.AST) -> list[str] | None:
            if isinstance(node, ast.Call) and (group := receiver(node, "add_parser")) is not None:
                name = _str_const(node.args[0]) if node.args else next(
                    (_str_const(kw.value) for kw in node.keywords if kw.arg == "name"), None)
                return group_path(group) + [name] if name else None
            return parsers.get(dotted(node) or "")

        def group_path(node: ast.AST) -> list[str]:
            if (parser := receiver(node, "add_subparsers")) is not None:
                return parser_path(parser) or []
            return groups.get(dotted(node) or "", [])

        def add(params: list[Param], param: Param) -> bool:
            new = param.name not in {p.name for p in params}
            if new:
                params.append(param)
            return new

        def params_of(node: ast.AST | None) -> list[Param] | None:
            """The list an `add_argument()` on `node` adds to."""
            for method in ("add_argument_group", "add_mutually_exclusive_group"):
                if (parser := receiver(node, method)) is not None:
                    return params_of(parser)
            if not isinstance(node, ast.Call):
                return arguments.get(dotted(node) or "")
            made_by = node.func.attr if isinstance(node.func, ast.Attribute) else dotted(node.func)
            if made_by not in {"add_parser", "ArgumentParser"}:
                return None
            parents = next((kw.value for kw in node.keywords if kw.arg == "parents"), None)
            params: list[Param] = []
            shared.extend((params, known) for known in each_params(parents))
            return params

        def each_params(node: ast.AST | None) -> list[list[Param]]:
            """The params of every parser in a literal `[a, b]` or `(a, b)`."""
            elts = node.elts if isinstance(node, (ast.List, ast.Tuple)) else []
            return [params for e in elts if (params := params_of(e)) is not None]

        def handler(target: str, line: int) -> str | None:
            """Only names that point at a real function; a loop variable or a
            parameter (`func=fn`) would otherwise become a handler that doesn't exist."""
            head, _, attr = target.partition(".")
            owner = [c for c in classes if c.lineno <= line <= (c.end_lineno or c.lineno)]
            if not attr and owner:
                # A bare name reaches a method only in the class body itself, below
                # its `def`. Inside another method it means the module-level name.
                body = [f for f in owner[-1].body if f in methods]
                in_method = any(f.lineno <= line <= (f.end_lineno or f.lineno) for f in ast.walk(owner[-1])
                                if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)))
                if not in_method and any(f.name == target and f.lineno < line for f in body):
                    return f"{rel}::{owner[-1].name}.{target}"
            if head in imports.map:
                return imports.qualify(target)
            if not attr:
                return f"{rel}::{target}" if target in local_defs else None
            if head in {"self", "cls"} and "." not in attr:
                return f"{rel}::{owner[-1].name}.{attr}" if owner else None
            return f"{rel}::{target}" if head in {c.name for c in classes} else None

        eps: list[EntryPoint] = []
        # Source order matters: the usual `p = sub.add_parser("a"); p.set_defaults(...)`
        # reuses `p` for the next sub-command, so each set_defaults must see the
        # binding in force at that line, not the last one in the file.
        scoped = (ast.Assign, ast.AnnAssign, ast.For, ast.Call, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)
        nodes = [n for n in ast.walk(tree) if isinstance(n, scoped)]
        variables = (parsers, groups, arguments)
        # A helper is known by its name alone, so one defined twice is skipped.
        functions = Counter(n.name for n in nodes if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n not in methods)
        hidden: list[tuple[int, list[tuple[dict, str, list | None]]]] = []  # (function's last line, what its own names hide)
        for node in sorted(nodes, key=lambda n: (n.lineno, n.col_offset)):
            while hidden and node.lineno > hidden[-1][0]:
                for known, name, value in reversed(hidden.pop()[1]):
                    known.pop(name, None)
                    if value is not None:
                        known[name] = value
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
                # A parameter is a new binding: `def register(sub)` must not
                # inherit some other function's `sub`.
                a = node.args
                names = [arg.arg for arg in [*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg] if arg]
                hidden.append((node.end_lineno, [(known, n, known.pop(n, None)) for known in variables for n in names]))
                if not isinstance(node, ast.Lambda) and node not in methods and functions[node.name] == 1:
                    for i, arg in enumerate([*a.posonlyargs, *a.args]):
                        arguments[arg.arg] = helpers.setdefault((node.name, i), [])
                continue
            if isinstance(node, (ast.Assign, ast.AnnAssign, ast.For)):
                value = None if isinstance(node, ast.For) else node.value
                group = group_path(value) if receiver(value, "add_subparsers") is not None else None
                path = parser_path(value) if receiver(value, "add_parser") is not None else None
                params = params_of(value)
                if isinstance(node, ast.For) and (looped := each_params(node.iter)):
                    params = []  # for p in (run, show): p.add_argument(...)
                    shared.extend((known, params) for known in looped)
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                unpacked = [e for t in targets if isinstance(t, (ast.Tuple, ast.List)) for e in t.elts]
                for target in [*targets, *unpacked]:
                    key = dotted(target)
                    if not key or "[]" in key:
                        continue
                    old = [(known, key, known.pop(key, None)) for known in variables]
                    if hidden and (isinstance(node, ast.For) or target in unpacked):
                        hidden[-1][1].extend(old)  # a loop in a handler mustn't hide the parser outside it
                    if params is not None:
                        arguments[key] = params
                    if group is not None:
                        groups[key] = group
                    elif path:
                        parsers[key] = path
                continue
            if (owner := receiver(node, "add_argument")) is not None:
                params, param = params_of(owner), _argparse_param(node)
                if params is not None and param:
                    add(params, param)
                continue
            if isinstance(node.func, ast.Name):
                # `add_common_args(p)`: whatever that function adds to its parameter lands on `p`.
                for i, arg in enumerate(node.args):
                    if (params := params_of(arg)) is not None:
                        shared.append((params, helpers.setdefault((node.func.id, i), [])))
            if (parser := receiver(node, "set_defaults")) is None:
                continue
            path = parser_path(parser)
            if not path:
                continue  # the top-level parser's defaults, or a receiver we can't trace
            for kw in node.keywords:
                if kw.arg not in _ARGPARSE_HANDLER_KWARGS or not isinstance(kw.value, (ast.Name, ast.Attribute)):
                    continue
                target = dotted(kw.value)
                ref = handler(target, node.lineno) if target else None
                if ref:
                    params = params_of(parser)
                    eps.append(EntryPoint(kind="cli_command", framework="argparse", handler=ref,
                                          file=rel, line=node.lineno, name="cli " + " ".join(path),
                                          params=[] if params is None else params))
                    break
        # A helper can call another helper, so repeat until nothing new turns up.
        while eps and any([add(params, param) for params, more in shared for param in list(more)]):
            pass
        return eps

    def _django_urls(self, tree, rel, imports) -> tuple[list[EntryPoint], list[Mount]]:
        """Every path()/re_path() is emitted with method "ANY"; the pipeline
        narrows that once the view function (often in another module) is known."""
        eps: list[EntryPoint] = []
        mounts: list[Mount] = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            fn = imports.qualify(dotted(node.func) or "")
            last = fn.split(".")[-1]
            if last not in {"path", "re_path", "url"} or len(node.args) < 2:
                continue
            raw = _str_const(node.args[0])
            if raw is None:
                continue
            route = django_route(raw, regex=last != "path")
            view = node.args[1]

            # include("app.urls") / include(("app.urls", "ns"))
            if isinstance(view, ast.Call) and (dotted(view.func) or "").split(".")[-1] == "include" and view.args:
                arg = view.args[0]
                if isinstance(arg, (ast.Tuple, ast.List)) and arg.elts:
                    arg = arg.elts[0]
                target = _str_const(arg)
                if target is None and dotted(arg):
                    target = imports.qualify(dotted(arg) or "")
                if target:
                    mounts.append(Mount(framework="django", prefix=route, target=target, file=rel, line=node.lineno))
                continue

            # Class-based view: SomeView.as_view() -> expanded per HTTP method by the pipeline.
            if isinstance(view, ast.Call) and (dotted(view.func) or "").endswith(".as_view"):
                target = (dotted(view.func) or "")[: -len(".as_view")]
            else:
                target = dotted(view)
            if not target or "()" in target:
                continue
            local = target if "." not in target and target not in imports.map else None
            handler = f"{rel}::{local}" if local else imports.qualify(target)
            path = join_route("", route)
            eps.append(
                EntryPoint(kind="http_route", framework="django", handler=handler, file=rel, line=node.lineno,
                           name=f"ANY {path}", method="ANY", path=path)
            )
        return eps, mounts
