from __future__ import annotations

import json
import textwrap
from pathlib import Path

import pytest

from legacy2mcp.analysis.analyzers.python.analyzer import PythonAnalyzer, module_name_for
from legacy2mcp.analysis.pipeline import run_analysis
from legacy2mcp.analysis.walk import SourceFile
from legacy2mcp.cli import main


def _analyze(rel: str, code: str):
    return PythonAnalyzer().analyze(SourceFile(path=Path(rel), rel=rel, language="python"), textwrap.dedent(code))


def _effects(result, qualname: str) -> list[tuple[str, str]]:
    func = next(f for f in result.module.functions if f.qualname == qualname)
    return [(e.kind, e.op) for e in func.side_effects]


def test_module_names():
    assert module_name_for("shop/orders.py") == "shop.orders"
    assert module_name_for("src/shop/__init__.py") == "shop"
    assert module_name_for("manage.py") == "manage"


def test_imports_resolve_aliases_and_relative_imports():
    result = _analyze("pkg/sub/mod.py", """
        import requests as rq
        import os.path
        from ..models import Order
        from . import helpers
    """)
    assert result.module.imports == {
        "Order": "pkg.models.Order", "helpers": "pkg.sub.helpers", "os": "os", "rq": "requests",
    }


def test_side_effect_classification():
    result = _analyze("svc.py", """
        import requests, stripe, smtplib
        from requests import get as fetch

        def f(cursor, session, path):
            fetch("https://a.example.com")
            requests.post("https://b.example.com")
            stripe.Charge.create(amount=1)
            stripe.Customer.retrieve("c")
            smtplib.SMTP("localhost")
            task.delay(1)
            cursor.execute("DELETE FROM t")
            cursor.execute("SELECT 1")
            session.add(obj)
            Order.objects.filter(x=1).update(y=2)
            Order.objects.get(pk=1)
            open(path, "w")
            open(path)
            user.set_password("x")
            len(path)
    """)
    assert _effects(result, "f") == [
        ("http_out", "read"), ("http_out", "write"), ("payment", "write"), ("payment", "read"),
        ("email", "write"), ("queue", "write"), ("db", "write"), ("db", "read"), ("db", "write"),
        ("db", "write"), ("db", "read"), ("file", "write"), ("auth", "write"),
    ]


@pytest.mark.parametrize("body", [
    "cur = conn.cursor(); cur.execute(SQL)",
    "c = conn.cursor(); c.execute(SQL)",
    "c: Cursor = conn.cursor(); c.execute(SQL)",
    "c = await conn.cursor(); await c.execute(SQL)",
    "a = b = conn.cursor(); b.execute(SQL)",
    "(c := conn.cursor()).close(); c.execute(SQL)",
    "self.c = conn.cursor(); self.c.execute(SQL)",
    "c = conn.cursor(); c.executemany(SQL, rows)",
    "c = conn.cursor(); c.executescript(SQL)",
    "with conn.cursor() as c: c.execute(SQL)",
    "async with conn.cursor() as c: await c.execute(SQL)",
    "with closing(conn.cursor()) as c: c.execute(SQL)",
    "cnx = sqlite3.connect('shop.db'); cnx.execute(SQL)",
    "cnx = pg_connect(DSN); cnx.execute(SQL)",
    "with engine.connect() as c: c.execute(SQL)",
])
def test_sql_on_a_cursor_or_connection_under_any_name(body):
    result = _analyze("svc.py", f"""
        import sqlite3
        from contextlib import closing
        from psycopg import connect as pg_connect

        async def f(self, conn, engine, rows):
            {body.replace("SQL", '"DELETE FROM orders"')}
    """)
    (effect,) = result.module.functions[0].side_effects
    assert (effect.kind, effect.op, effect.detail, effect.verb) == ("db", "write", "orders", "DELETE")


@pytest.mark.parametrize("receiver", ["cur", "curs", "con", "self.cur", "self._cur", "pg_cur", "cur2"])
def test_a_cursor_passed_in_is_recognised_by_its_usual_names(receiver):
    result = _analyze("svc.py", f"""
        def f(self, cur, curs, con, pg_cur, cur2, sql):
            {receiver}.execute("DELETE FROM orders")
            {receiver}.execute("SELECT * FROM orders")
            {receiver}.execute(sql)
    """)
    assert _effects(result, "f") == [("db", "write"), ("db", "read"), ("db", "unknown")]


@pytest.mark.parametrize("receiver", ["command", "current_task", "icon", "self.concurrent", "recur", "curl"])
def test_execute_on_something_else_is_not_a_database_call(receiver):
    result = _analyze("svc.py", f"""
        def f(self, command, current_task, icon, recur, curl):
            {receiver}.execute("DELETE FROM orders")
    """)
    assert _effects(result, "f") == []


def test_a_route_that_deletes_through_cur_is_high_risk_and_not_exposed_by_default(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text(textwrap.dedent("""
        import psycopg
        from flask import Flask

        app = Flask(__name__)

        @app.get("/purge")
        def purge():
            with psycopg.connect("dbname=shop") as conn:
                with conn.cursor() as cur:
                    cur.execute("DELETE FROM orders")
    """), encoding="utf-8")
    out = tmp_path / "out"
    assert main(["analyze", str(repo), "--no-ai", "--out", str(out)]) in (None, 0)

    analysis = json.loads((out / "analysis.json").read_text(encoding="utf-8"))
    assert [f["risk"] for f in analysis["flows"]] == ["high_risk"]
    assert [t["include"] for t in analysis["tools"]] == [False]


def test_chained_call_counts_once():
    result = _analyze("q.py", """
        def f():
            return Order.query.filter_by(status="x").order_by("id").all()
    """)
    assert _effects(result, "f") == [("db", "read")]


def test_flask_blueprint_routes_and_request_params():
    result = _analyze("app.py", """
        from flask import Blueprint, request
        bp = Blueprint("o", __name__, url_prefix="/api")

        @bp.route("/items/<int:item_id>", methods=["GET", "PUT"])
        def item(item_id: int):
            q = request.args.get("q")
            name = request.form["name"]
    """)
    assert [(e.name, e.framework) for e in result.entry_points] == [
        ("GET /api/items/{item_id}", "flask"), ("PUT /api/items/{item_id}", "flask"),
    ]
    func = result.module.functions[0]
    assert [(p.name, p.location, p.required) for p in func.params] == [
        ("item_id", None, True), ("name", "form", True), ("q", "query", False),
    ]
    assert "flask" in result.frameworks


def test_fastapi_router_prefix_and_depends_skipped():
    result = _analyze("r.py", """
        from fastapi import APIRouter, Depends
        router = APIRouter(prefix="/v1")

        @router.post("/things")
        async def make(body: ThingIn, db=Depends(get_db)):
            ...
    """)
    (ep,) = result.entry_points
    assert (ep.name, ep.framework) == ("POST /v1/things", "fastapi")
    assert [p.name for p in result.module.functions[0].params] == ["body"]
    assert result.module.functions[0].is_async


def test_fastapi_annotated_params():
    result = _analyze("r.py", """
        from typing import Annotated
        import fastapi
        from fastapi import Depends, FastAPI, Header, Path, Query, Security
        app = FastAPI()

        @app.get("/orders/{order_id}")
        def read(
            order_id: Annotated[int, Path(ge=1)],
            db: Annotated[Session, Depends(get_db)],
            session: Annotated[Session, fastapi.Depends(get_db)],
            user: Annotated[User, Security(get_user, scopes=["orders"])],
            status: Annotated[str, Query(min_length=3)],
            x_token: Annotated[str, Header()],
            tag: Annotated[str | None, "free text"] = None,
            limit: Annotated[int, Query(le=100)] = 20,
            admin=Security(get_user, scopes=["admin"]),
        ):
            ...
    """)
    assert [(p.name, p.type, p.required, p.location) for p in result.entry_points[0].params] == [
        ("order_id", "int", True, "path"),
        ("status", "str", True, "query"),
        ("x_token", "str", True, "header"),
        ("tag", "str | None", False, None),
        ("limit", "int", False, "query"),
    ]


_GET, _POST = ("GET", "read_only", True), ("POST", "low_risk_write", False)
_DELETE = ("DELETE", "high_risk", False)
_FLASK = """
from flask import Blueprint, Flask
from flask.views import MethodView
app = Flask(__name__)
bp = Blueprint("shop", __name__, url_prefix="/shop")

def view():
    return "x"

class Items(MethodView):
    def get(self):
        return "x"

    def post(self):
        return "x"

    def delete(self):
        return "x"
"""
_ROUTE_FORMS = {
    "route": _FLASK + '@app.route("/d", methods=METHODS)\ndef d():\n    return "x"\n',
    "add_url_rule": _FLASK + 'app.add_url_rule("/d", view_func=view, methods=METHODS)\n',
    "blueprint": _FLASK + '@bp.route("/d", methods=METHODS)\ndef d():\n    return "x"\napp.register_blueprint(bp)\n',
    "class view": _FLASK + 'app.add_url_rule("/d", view_func=Items.as_view("items"), methods=METHODS)\n',
    "fastapi": 'from fastapi import FastAPI\napp = FastAPI()\n@app.route("/d", methods=METHODS)\ndef d(request):\n    return "x"\n',
    "starlette": 'from starlette.routing import Route\ndef d(request):\n    return "x"\nroutes = [Route("/d", d, methods=METHODS)]\n',
}


def _routes(tmp_path: Path, source: str) -> list[tuple[str, str, bool]]:
    """The method and risk of each route in `source`, and whether its tool starts selected."""
    (tmp_path / "app.py").write_text(source, encoding="utf-8")
    analysis = run_analysis(tmp_path)
    include = {tool.flow_id: tool.include for tool in analysis.tools}
    return [(flow.method, flow.risk, include[flow.id]) for flow in analysis.flows]


@pytest.mark.parametrize("form", _ROUTE_FORMS)
@pytest.mark.parametrize("methods, routes", [
    ('{"POST"}', [_POST]),
    ('{"post"}', [_POST]),
    ('{"GET"}', [_GET]),
    ('{"POST", "GET", "DELETE"}', [_DELETE, _GET, _POST]),
])
def test_a_set_of_methods_is_read_like_a_list(tmp_path, form, methods, routes):
    source = _ROUTE_FORMS[form]
    found = _routes(tmp_path, source.replace("METHODS", methods))
    assert sorted(found) == routes
    assert found == _routes(tmp_path, source.replace("METHODS", f"[{methods[1:-1]}]"))


def test_a_set_of_methods_keeps_the_order_of_the_source():
    result = _analyze("app.py", _ROUTE_FORMS["route"].replace("METHODS", '{"PUT", "DELETE", "GET", "POST"}'))
    assert [e.method for e in result.entry_points] == ["PUT", "DELETE", "GET", "POST"]


@pytest.mark.parametrize("form", _ROUTE_FORMS)
@pytest.mark.parametrize("methods, expected", [
    ('{"post", "POST"}', ["POST"]),
    ('{"POST", "POST"}', ["POST"]),
    ('["post", "POST"]', ["POST"]),
    ('("Get", "GET", "get")', ["GET"]),
    ('["PUT", "get", "put", "GET", "PUT"]', ["GET", "PUT"]),
])
def test_a_method_named_twice_gives_one_route(tmp_path, form, methods, expected):
    (tmp_path / "app.py").write_text(_ROUTE_FORMS[form].replace("METHODS", methods), encoding="utf-8")
    analysis = run_analysis(tmp_path)
    assert sorted(flow.method for flow in analysis.flows) == expected
    assert len(analysis.tools) == len(expected)


@pytest.mark.parametrize("methods", ['{"POST", EXTRA}', '{"POST", *EXTRA}', '{"POST", 1}', '{"POST"} | EXTRA', 'set(["POST"])', "METHODS"])
@pytest.mark.parametrize("form, routes", [
    ("route", [_GET]), ("add_url_rule", [_GET]), ("class view", [_DELETE, _GET, _POST]),
])
def test_a_set_that_is_not_all_literals_changes_nothing(tmp_path, form, routes, methods):
    assert sorted(_routes(tmp_path, _ROUTE_FORMS[form].replace("METHODS", methods))) == routes


def test_cli_task_and_job_entry_points():
    result = _analyze("jobs.py", """
        import click
        from celery import shared_task

        @click.command("sync-all")
        def sync():
            pass

        @shared_task
        def process(order_id):
            pass

        def nightly():
            pass

        scheduler.add_job(nightly, "cron", hour=1)
    """)
    assert sorted((e.kind, e.name) for e in result.entry_points) == [
        ("cli_command", "cli sync-all"),
        ("message_handler", "task process"),
        ("scheduled_job", "job nightly"),
    ]


def test_argparse_subcommand_entry_points():
    result = _analyze("tool/cli.py", """
        import argparse
        from tool import commands
        from tool.db import migrate

        STATS = "stats"

        def run(args): ...
        def show(args): ...
        def stats(args): ...

        def main():
            parser = argparse.ArgumentParser()
            parser.set_defaults(func=show)
            sub = parser.add_subparsers(dest="command")

            p = sub.add_parser("run", aliases=["r"])
            p.set_defaults(func=run, verbose=False)
            p = sub.add_parser("show")
            p.set_defaults(handler=show)

            sub.add_parser("sync").set_defaults(func=commands.sync)
            sub.add_parser("stats").set_defaults(command=STATS, func=stats)

            db = sub.add_parser("db")
            db_sub = db.add_subparsers()
            db_sub.add_parser("migrate").set_defaults(func=migrate)

            sub.add_parser("version").set_defaults(verbose=True)
            args = parser.parse_args()
            args.func(args)
    """)
    assert [(e.name, e.framework, e.handler) for e in result.entry_points] == [
        ("cli run", "argparse", "tool/cli.py::run"),
        ("cli show", "argparse", "tool/cli.py::show"),
        ("cli sync", "argparse", "tool.commands.sync"),
        ("cli stats", "argparse", "tool/cli.py::stats"),
        ("cli db migrate", "argparse", "tool.db.migrate"),
    ]


def test_argparse_bare_handler_in_a_class():
    result = _analyze("tool/cli.py", """
        from tool.commands import sync

        def serve(args): ...
        def build(args): ...

        class App:
            sub.add_parser("early").set_defaults(func=serve)

            def serve(args): ...
            def sync(args): ...
            def stop(args): ...

            sub.add_parser("serve").set_defaults(func=serve)
            sub.add_parser("sync").set_defaults(func=sync)
            sub.add_parser("build").set_defaults(func=build)

            def register(self, sub):
                sub.add_parser("inner").set_defaults(func=serve)
                sub.add_parser("stop").set_defaults(func=stop)

            if sub:
                def extra(self, sub):
                    sub.add_parser("extra").set_defaults(func=serve)
    """)
    assert [(e.name, e.handler) for e in result.entry_points] == [
        ("cli early", "tool/cli.py::serve"),
        ("cli serve", "tool/cli.py::App.serve"),
        ("cli sync", "tool/cli.py::App.sync"),
        ("cli build", "tool/cli.py::build"),
        ("cli inner", "tool/cli.py::serve"),  # not App.serve: a method body can't see it
        ("cli extra", "tool/cli.py::serve"),
    ]


def test_argparse_subcommands_in_helpers_and_classes():
    result = _analyze("tool/cli.py", """
        def migrate(args): ...
        def adduser(args): ...
        def fmt_json(args): ...

        def add_db(root):
            sub = root.add_parser("db").add_subparsers()
            sub.add_parser("migrate").set_defaults(func=migrate)

        def add_user(sub):
            sub.add_parser("adduser").set_defaults(formatter=fmt_json, func=adduser)
            for fn in HANDLERS:
                sub.add_parser("dynamic").set_defaults(func=fn)

        class App:
            def build(self, sub):
                sub.add_parser("serve").set_defaults(func=self.serve)

            def serve(self, args): ...
    """)
    assert [(e.name, e.handler) for e in result.entry_points] == [
        ("cli db migrate", "tool/cli.py::migrate"),
        ("cli adduser", "tool/cli.py::adduser"),
        ("cli serve", "tool/cli.py::App.serve"),
    ]


def test_cli_command_name_keyword():
    result = _analyze("cli.py", """
        import click
        import typer

        app = typer.Typer()

        @click.group()
        def cli():
            pass

        @cli.command(name="export")
        def export_orders():
            pass

        @app.command(name="list", help="List orders.")
        def list_cmd():
            pass

        @cli.command(help="No name given.")
        def sync_all():
            pass
    """)
    assert sorted(e.name for e in result.entry_points) == ["cli export", "cli list", "cli sync-all"]


def test_argparse_params():
    result = _analyze("tool/cli.py", """
        import argparse
        from pathlib import Path

        def run(args): ...

        parser = argparse.ArgumentParser()
        parser.add_argument("--log-level")
        sub = parser.add_subparsers()

        p = sub.add_parser("run")
        p.set_defaults(func=run)
        p.add_argument("source", type=Path)
        p.add_argument("target", nargs="?")
        p.add_argument("-n", "--dry-run", action="store_true")
        p.add_argument("--port", "-p", type=int, required=True)
        p.add_argument("--out", dest="output", default="-")
        p.add_argument("--exclude", action="append")
        p.add_argument("--ids", type=int, nargs="+")
        p.add_argument("--color", action=argparse.BooleanOptionalAction)
        p.add_argument("-v", action="count")
        p.add_argument("--since", type=lambda s: s)
        p.add_argument("--plain", nargs=None, type=None)
        p.add_argument("--version", action="version", version="1")
        p.add_argument(DYNAMIC)
        group = p.add_argument_group("auth")
        either = group.add_mutually_exclusive_group()
        either.add_argument("--token")
        p.add_mutually_exclusive_group().add_argument("--quiet", action="store_true")

        p = sub.add_parser("bare")
        p.set_defaults(func=run)
    """)
    run, bare = result.entry_points
    assert [(p.name, p.type, p.required) for p in run.params] == [
        ("source", "Path", True),
        ("target", "str", False),
        ("dry_run", "bool", False),
        ("port", "int", True),
        ("output", "str", False),
        ("exclude", "list[str]", False),
        ("ids", "list[int]", False),
        ("color", "bool", False),
        ("v", "int", False),
        ("since", None, False),
        ("plain", "str", False),
        ("token", "str", False),
        ("quiet", "bool", False),
    ]
    assert bare.params == []


def test_argparse_params_shared_between_subcommands():
    result = _analyze("tool/cli.py", """
        def run(args): ...

        def main():
            common = argparse.ArgumentParser(add_help=False)
            common.add_argument("--config")
            sub = argparse.ArgumentParser().add_subparsers()

            a = sub.add_parser("a", parents=[common])
            add_io(a)
            b = sub.add_parser("b")
            add_output(b)
            c = sub.add_parser("c")
            for p in (a, b):
                p.add_argument("--json", action="store_true")
            for p in others():
                p.add_argument("--unrelated")
            a.set_defaults(func=run)
            b.set_defaults(func=run)
            c.set_defaults(func=run)

        def add_io(parser):
            parser.add_argument("--input")
            add_output(parser)

        def add_output(parser):
            parser.add_argument("--output")
    """)
    assert {e.name: sorted(p.name for p in e.params) for e in result.entry_points} == {
        "cli a": ["config", "input", "json", "output"],
        "cli b": ["json", "output"],
        "cli c": [],
    }


def test_argparse_params_of_an_unnamed_subparsers_object():
    result = _analyze("tool/cli.py", """
        def run(args): ...

        sub = argparse.ArgumentParser().add_subparsers()
        p = (sub or other).add_parser("run")
        p.add_argument("--path")
        p.set_defaults(func=run)
        (sub or other).add_parser("show").set_defaults(func=run)
    """)
    assert [(e.name, [p.name for p in e.params]) for e in result.entry_points] == [
        ("cli run", ["path"]),
        ("cli show", []),
    ]


def test_argparse_parameters_hide_names_only_inside_their_function():
    result = _analyze("tool/cli.py", """
        def run(args): ...

        sub = argparse.ArgumentParser().add_subparsers()
        p = sub.add_parser("a")
        p.add_argument("--number", type=lambda p: int(p))

        def build(p, sub):
            p = sub.add_parser("b")

        p.add_argument("--path")
        p.set_defaults(func=run)
    """)
    assert [(e.name, [p.name for p in e.params]) for e in result.entry_points] == [
        ("cli a", ["number", "path"]),
    ]


def test_argparse_variables_survive_a_loop_in_the_handler():
    result = _analyze("tool/cli.py", """
        sub = argparse.ArgumentParser().add_subparsers()
        p = sub.add_parser("clean")

        def clean(args):
            for p, sub in find(args.root):
                p.unlink()

        p.add_argument("root")
        p.set_defaults(func=clean)

        def show(args):
            p, sub = args.pair

        sub.add_parser("show").set_defaults(func=show)
    """)
    assert [(e.name, [p.name for p in e.params]) for e in result.entry_points] == [
        ("cli clean", ["root"]),
        ("cli show", []),
    ]


def test_argparse_helpers_with_the_same_name_are_skipped():
    result = _analyze("tool/cli.py", """
        def run(args): ...

        def build_a(sub):
            def add(p):
                p.add_argument("--one")
            a = sub.add_parser("a")
            add(a)
            a.set_defaults(func=run)

        def build_b(sub):
            def add(p):
                p.add_argument("--two")
            b = sub.add_parser("b")
            add(b)
            b.set_defaults(func=run)
    """)
    assert {e.name: e.params for e in result.entry_points} == {"cli a": [], "cli b": []}


def test_argparse_params_do_not_leak_out_of_helpers():
    result = _analyze("tool/cli.py", """
        from other import add_output

        def run(args): ...

        sub = argparse.ArgumentParser().add_subparsers()
        p = sub.add_parser("a")
        p.set_defaults(func=run)

        def add_input(p):
            p.add_argument("--input")

        class Report:
            def add_output(parser):
                parser.add_argument("--method-only")

        p.add_argument("--own")
        add_output(p)

        b = sub.add_parser("b")
        add_input(b)
        b.set_defaults(func=run)
    """)
    assert {e.name: [p.name for p in e.params] for e in result.entry_points} == {
        "cli a": ["own"],
        "cli b": ["input"],
    }


def test_django_urls_emit_any_routes_and_mounts():
    result = _analyze("site/urls.py", """
        from django.urls import include, path, re_path
        from shop import views

        urlpatterns = [
            path("shop/", include("shop.urls")),
            path("about/", views.about),
            re_path(r"^items/(?P<pk>\\d+)/$", views.ItemView.as_view()),
        ]
    """)
    assert [(e.name, e.handler) for e in result.entry_points] == [
        ("ANY /about/", "shop.views.about"),
        ("ANY /items/{pk}/", "shop.views.ItemView"),
    ]
    assert [(m.prefix, m.target) for m in result.mounts] == [("shop/", "shop.urls")]


def test_django_view_methods_from_decorators_and_branches():
    result = _analyze("views.py", """
        from django.views.decorators.http import require_POST, require_http_methods

        @require_POST
        def a(request): ...

        @require_http_methods(["GET", "DELETE"])
        def b(request): ...

        def c(request):
            if request.method == "POST":
                pass
    """)
    methods = {f.qualname: f.http_methods for f in result.module.functions}
    assert methods == {"a": ["POST"], "b": ["DELETE", "GET"], "c": ["GET", "POST"]}


def test_syntax_error_is_recorded_not_raised():
    result = _analyze("broken.py", "def f(:\n")
    assert result.module.parse_error.startswith("SyntaxError")
    assert result.module.functions == []


def test_non_literal_detail_is_empty_string():
    result = _analyze("w.py", """
        def f(path, sql, cursor):
            open(path, "w")
            cursor.execute(sql)
    """)
    func = result.module.functions[0]
    assert [(e.kind, e.detail) for e in func.side_effects] == [("file", ""), ("db", "")]


def test_flask_wtf_validate_on_submit_is_a_post_branch():
    result = _analyze("views.py", """
        from flask import Flask
        app = Flask(__name__)

        @app.route("/", methods=["GET", "POST"])
        def index():
            form = PostForm()
            if form.validate_on_submit():
                db.session.add(Post())
                db.session.commit()
            return render_template("index.html")
    """)
    func = result.module.functions[0]
    assert [b.method for b in func.method_branches] == ["POST"]
    assert "POST" in func.http_methods


def test_rq_enqueue_and_fstring_urls():
    result = _analyze("svc.py", """
        import requests

        def f(queue, lang):
            queue.enqueue("app.tasks.export_posts", 1)
            requests.post(f"https://api.translator.example.com/translate?to={lang}")
            requests.get("https://api.example.org/v1?q={}".format(lang))
    """)
    assert [(e.kind, e.detail) for e in result.module.functions[0].side_effects] == [
        ("queue", ""), ("http_out", "https://api.translator.example.com/translate?to={}"),
        ("http_out", "https://api.example.org/v1?q={}"),
    ]


def test_flask_add_url_rule_and_method_view():
    result = _analyze("app.py", """
        from flask import Blueprint, Flask
        from flask.views import MethodView

        app = Flask(__name__)
        bp = Blueprint("items", __name__, url_prefix="/api")

        def health():
            return "ok"

        def submit_form():
            return "saved"

        class ItemAPI(MethodView):
            def get(self):
                return []

        class ItemDetailAPI(MethodView):
            def get(self, item_id):
                return {}

            def delete(self, item_id):
                return ""

        app.add_url_rule("/health", view_func=health)
        app.add_url_rule("/submit", "submit", submit_form, methods=["POST"])
        bp.add_url_rule("/items", view_func=ItemAPI.as_view("item_api"))
        detail_view = ItemDetailAPI.as_view("item_detail")
        bp.add_url_rule("/items/<int:item_id>", view_func=detail_view, methods=["GET", "DELETE"])
    """)
    assert "flask" in result.frameworks
    routes = [(ep.method, ep.path, ep.handler) for ep in result.entry_points]
    assert routes == [
        ("GET", "/health", "app.py::health"),
        ("POST", "/submit", "app.py::submit_form"),
        ("ANY", "/api/items", "app.py::ItemAPI"),
        ("GET", "/api/items/{item_id}", "app.py::ItemDetailAPI"),
        ("DELETE", "/api/items/{item_id}", "app.py::ItemDetailAPI"),
    ]


def test_flask_method_view_pipeline_resolution(tmp_path):
    from legacy2mcp.analysis.pipeline import run_analysis

    (tmp_path / "app.py").write_text("""from flask import Flask
from flask.views import MethodView

app = Flask(__name__)

class ItemAPI(MethodView):
    def get(self):
        return []

    def post(self, name: str):
        return {"name": name}

    def delete(self):
        return ""

class DetailAPI(MethodView):
    def get(self, item_id: int):
        return {"id": item_id}

    def delete(self, item_id: int):
        return ""

def ping():
    return "pong"

app.add_url_rule("/items", view_func=ItemAPI.as_view("items"))
detail = DetailAPI.as_view("detail")
app.add_url_rule("/items/<int:item_id>", view_func=detail, methods=["GET"])
app.add_url_rule("/ping", view_func=ping)
""", encoding="utf-8")

    analysis = run_analysis(tmp_path)
    routes = [(ep.method, ep.path, ep.handler) for ep in analysis.entry_points]
    assert routes == [
        ("DELETE", "/items", "app.py::ItemAPI.delete"),
        ("GET", "/items", "app.py::ItemAPI.get"),
        ("POST", "/items", "app.py::ItemAPI.post"),
        ("GET", "/items/{item_id}", "app.py::DetailAPI.get"),
        ("GET", "/ping", "app.py::ping"),
    ]


def test_template_string_sql_classification():
    result = _analyze("queries.py", """
        def f(cursor, t, uid):
            cursor.execute(f"DELETE FROM {t}")
            cursor.execute(f"DELETE FROM orders WHERE user_id = {uid}")
            cursor.execute("SELECT * FROM users WHERE id = {}".format(uid))
    """)
    effects = result.module.functions[0].side_effects
    assert [(e.kind, e.op, e.detail) for e in effects] == [
        ("db", "write", "DELETE"),
        ("db", "write", "orders"),
        ("db", "read", "users"),
    ]


def test_click_commands_get_their_group_path():
    result = _analyze("cli.py", """
        import click

        @click.group()
        def cli():
            pass

        @cli.group("apps")
        def apps_cli():
            pass

        @cli.group(name="secrets")
        def secrets_cli():
            pass

        @cli.group()
        def hosting():
            pass

        @hosting.group("apps")
        def hosting_apps():
            pass

        @apps_cli.command(name="list")
        def list_apps():
            pass

        @secrets_cli.command("list")
        def list_secrets():
            pass

        @hosting_apps.command(name="list")
        def list_hosted_apps():
            pass

        @hosting.command()
        def status():
            pass

        @cli.command()
        def sync_all():
            pass
    """)
    assert sorted((e.name, e.handler) for e in result.entry_points) == [
        ("cli apps list", "cli.py::list_apps"),
        ("cli hosting apps list", "cli.py::list_hosted_apps"),
        ("cli hosting status", "cli.py::status"),
        ("cli secrets list", "cli.py::list_secrets"),
        ("cli sync-all", "cli.py::sync_all"),
    ]


def test_typer_commands_get_their_sub_app_name():
    result = _analyze("cli.py", """
        import typer

        app = typer.Typer()
        users = typer.Typer()
        teams = typer.Typer(name="teams")
        admin = typer.Typer(name="ignored")
        app.add_typer(users, name="users")
        app.add_typer(teams)
        teams.add_typer(admin, name="admin")

        @users.command("list")
        def list_users():
            pass

        @teams.command(name="list")
        def list_teams():
            pass

        @admin.command()
        def purge():
            pass

        @app.command()
        def version():
            pass
    """)
    assert sorted((e.name, e.framework) for e in result.entry_points) == [
        ("cli teams admin purge", "typer"),
        ("cli teams list", "typer"),
        ("cli users list", "typer"),
        ("cli version", "typer"),
    ]


def test_cli_groups_without_a_literal_name_stay_unprefixed():
    result = _analyze("cli.py", """
        import click
        import typer
        from .main import root

        GROUP = "apps"
        app = typer.Typer()
        plain = typer.Typer()
        dynamic = typer.Typer()
        app.add_typer(plain)
        app.add_typer(dynamic, name=GROUP)

        @click.group()
        def cli():
            pass

        @cli.group(GROUP)
        def named_by_variable():
            pass

        @root.group("apps")
        def attached_elsewhere():
            pass

        @named_by_variable.command()
        def a():
            pass

        @attached_elsewhere.command()
        def b():
            pass

        @root.command()
        def c():
            pass

        @plain.command()
        def d():
            pass

        @dynamic.command()
        def e():
            pass
    """)
    assert sorted(e.name for e in result.entry_points) == ["cli a", "cli b", "cli c", "cli d", "cli e"]


def test_click_group_named_after_its_function():
    # click 8.2+ drops a -group/-cmd ending and older click keeps it, so such a group is left out
    result = _analyze("cli.py", """
        import click as c

        @c.group()
        def cli():
            pass

        @cli.group
        def Data_Group():
            pass

        @cli.group()
        def user_admin_cli():
            pass

        @Data_Group.command("export")
        def export_rows():
            pass

        @user_admin_cli.command("add")
        def add_user():
            pass
    """)
    assert sorted(e.name for e in result.entry_points) == ["cli export", "cli user-admin-cli add"]


def test_click_group_passed_to_add_command_stays_unprefixed():
    result = _analyze("cli.py", """
        import click
        import typer

        @click.group()
        def cli():
            pass

        @cli.group("apps")
        def apps_cli():
            pass

        @click.group()
        def jobs():
            pass

        cli.add_command(apps_cli, "applications")
        cli.add_command(cmd=jobs)

        sub = typer.Typer(name="first")
        sub = typer.Typer(name="second")
        app = typer.Typer()
        app.add_typer(sub)

        @apps_cli.command()
        def show():
            pass

        @jobs.command()
        def run():
            pass

        @sub.command()
        def ping():
            pass
    """)
    assert sorted(e.name for e in result.entry_points) == ["cli ping", "cli run", "cli show"]


def test_cli_group_names_given_as_none():
    result = _analyze("cli.py", """
        import click
        import typer

        @click.group()
        def cli():
            pass

        @cli.group(name=None)
        def my_apps():
            pass

        @my_apps.command("ls")
        def ls():
            pass

        app = typer.Typer()
        sub = typer.Typer(name="y")
        app.add_typer(sub, name=None)

        @sub.command("ping")
        def ping():
            pass
    """)
    assert sorted(e.name for e in result.entry_points) == ["cli my-apps ls", "cli ping"]


def test_cli_group_name_bound_twice_stays_unprefixed():
    result = _analyze("cli.py", """
        import click
        import typer

        try:
            from plugins import extra
        except ImportError:
            @click.group("extra")
            def extra():
                pass

        @click.group()
        def cli():
            pass

        @cli.group("admin")
        def admin():
            pass

        admin = click.Group("standalone")

        class Plugin:
            @cli.group("plugin")
            def tools():
                pass

        tools = click.Group("tools")

        app = typer.Typer()
        sub = typer.Typer()
        app.add_typer(sub, name="x")
        sub = typer.Typer()
        old = typer.Typer(name="old")
        app.add_typer(old)

        @old.callback(name="renamed")
        def old_main():
            pass

        @admin.command()
        def go():
            pass

        @tools.command()
        def use():
            pass

        @extra.command()
        def more():
            pass

        @sub.command("ls")
        def ls():
            pass

        @old.command("ping")
        def ping():
            pass
    """)
    assert sorted(e.name for e in result.entry_points) == ["cli go", "cli ls", "cli more", "cli ping", "cli use"]


def test_two_groups_on_each_other_is_a_cycle_not_a_hang():
    result = _analyze("cli.py", """
        import click

        @a.group()
        def b():
            pass

        @b.group()
        def a():
            pass

        @a.command()
        def run():
            pass
    """)
    assert [e.name for e in result.entry_points] == ["cli run"]


@pytest.mark.parametrize(("code", "expected"), [
    pytest.param("""
        import click
        from mainmod import cli

        @click.group()
        def db():
            pass

        @db.group("schema")
        def schema():
            pass

        @schema.command()
        def show():
            pass

        cli.add_command(db, "database")
    """, ['cli show'], id="root_added_to_an_imported_parent"),
    pytest.param("""
        import typer
        from tmainmod import app

        sub = typer.Typer()
        deep = typer.Typer()
        sub.add_typer(deep, name="deep")

        @deep.command()
        def ls():
            pass

        def register():
            app.add_typer(sub, name="tools")
    """, ['cli ls'], id="typer_sub_app_added_inside_a_function"),
    pytest.param("""
        import click

        class Prefixed(click.Group):
            def add_command(self, cmd, name=None):
                name = "x-" + (name or cmd.name)
                super().add_command(cmd, name)

        @click.group(cls=Prefixed)
        def cli():
            pass

        @cli.group()
        def apps():
            pass

        @apps.command()
        def ls():
            pass
    """, ['cli ls'], id="add_command_override_reassigning_the_name"),
    pytest.param("""
        import click

        class G(click.Group):
            def group(self, *args, **kwargs):
                return super().group(*args, **kwargs)

        @click.group(cls=G)
        def cli():
            pass

        @cli.group()
        def apps():
            pass

        @apps.command()
        def ls():
            pass
    """, ['cli ls'], id="group_class_with_its_own_group_method"),
    pytest.param("""
        import click
        from basemod import BaseCLI

        class Cli(BaseCLI):
            def add_command(self, cmd, name=None):
                super().add_command(cmd, (name or cmd.name).upper())

        @click.group(cls=Cli)
        def cli():
            pass

        @cli.group()
        def apps():
            pass

        @apps.command()
        def ls():
            pass
    """, ['cli ls'], id="cls_on_a_base_not_named_like_a_group"),
    pytest.param("""
        import typer

        app = typer.Typer()
        sub = typer.Typer(name="apps")
        opts = {"name": "tools"}
        app.add_typer(sub, **opts)

        @sub.command()
        def ls():
            pass
    """, ['cli ls'], id="splat_in_add_typer"),
])
def test_guards_against_renames_this_file_can_hide(code, expected):
    assert [e.name for e in _analyze("cli.py", code).entry_points] == expected


def test_deep_cli_group_chain_written_child_first():
    depth = 1500
    lines = ["import click", ""]
    lines += [f"@g{i - 1}.group('n{i}')\ndef g{i}():\n    pass\n" for i in range(depth, 0, -1)]
    lines += ["@click.group()\ndef g0():\n    pass\n", f"@g{depth}.command()\ndef leaf():\n    pass\n"]
    result = _analyze("cli.py", "\n".join(lines))
    assert [e.name for e in result.entry_points] == [" ".join(["cli", *(f"n{i}" for i in range(1, depth + 1)), "leaf"])]


def test_cli_group_rebound_in_other_scopes_stays_unprefixed():
    result = _analyze("cli.py", """
        import click
        import typer
        from plugins import *

        def require_login(f):
            def wrapper():
                return f()
            return wrapper

        @click.group()
        def cli():
            pass

        @cli.group()
        @require_login
        def admin():
            pass

        @cli.group("first")
        def apps():
            pass

        def swap():
            global apps
            apps = click.Group("second")

        def setup():
            @cli.group("fake")
            def extra():
                pass

        app = typer.Typer()

        def build():
            sub = typer.Typer(name="local")
            app.add_typer(sub)

        @admin.command()
        def a():
            pass

        @apps.command()
        def b():
            pass

        @extra.command()
        def c():
            pass

        @sub.command()
        def d():
            pass
    """)
    assert sorted(e.name for e in result.entry_points) == ["cli a", "cli b", "cli c", "cli d"]


def test_cli_group_hidden_by_class_body_or_collection_stays_unprefixed():
    result = _analyze("cli.py", """
        import click
        import typer

        @click.group()
        def cli():
            pass

        @cli.group("apps")
        def apps():
            pass

        @cli.group("jobs")
        def jobs():
            pass

        @cli.group()
        def group():
            pass

        merged = click.CommandCollection(sources=[jobs])

        class Plugin:
            apps = click.Group("other")

            @apps.command("ls")
            def ls():
                pass

        app = typer.Typer()
        sub = typer.Typer(name="tools")

        def register():
            sub = typer.Typer()
            app.add_typer(sub, name="x")

        @jobs.command()
        def run():
            pass

        @group.command()
        def a():
            pass

        @sub.command("ping")
        def ping():
            pass
    """)
    assert sorted(e.name for e in result.entry_points) == ["cli group a", "cli ls", "cli ping", "cli run"]


def test_cli_group_attached_as_a_value_stays_unprefixed():
    result = _analyze("cli.py", """
        import click
        import typer

        @click.group()
        def cli():
            pass

        @click.group()
        def db():
            pass

        @db.group()
        def migrate():
            pass

        @click.group()
        def jobs():
            pass

        @jobs.group("queue")
        def queue():
            pass

        @cli.group()
        def _grp():
            pass

        for group in (db,):
            cli.add_command(group)
        main = click.Group("main", commands=[jobs])

        app = typer.Typer()
        users = typer.Typer()
        roles = typer.Typer()
        users.add_typer(roles, name="roles")
        app.add_typer(typer_instance=users, name="users")
        roles.callback(name="r")

        @migrate.command()
        def up():
            pass

        @queue.command()
        def drain():
            pass

        @_grp.command()
        def hidden():
            pass

        @roles.command()
        def grant():
            pass
    """)
    assert sorted(e.name for e in result.entry_points) == ["cli drain", "cli grant", "cli hidden", "cli up"]


def test_cli_group_guards_for_cycles_imports_and_helpers():
    result = _analyze("cli.py", """
        import click
        import typer

        @click.group()
        def cli():
            pass

        try:
            from plugins import extra
        except ImportError:
            @cli.group("extra")
            def extra():
                pass

        def group(name, **kw):
            return cli.group(name, context_settings={"help_option_names": ["-h"]}, **kw)

        @group("apps")
        def apps():
            pass

        @apps.group("deploy")
        def deploy():
            pass

        @cli.group("one")
        @cli.group("two")
        def both():
            pass

        @cli.group("jobs")
        def jobs():
            pass

        merged = click.CommandCollection("merged", [jobs])

        a = typer.Typer()
        b = typer.Typer()
        a.add_typer(b, name="x")
        b.add_typer(a, name="y")

        @extra.command()
        def more():
            pass

        @deploy.command()
        def run():
            pass

        @both.command()
        def either():
            pass

        @jobs.command()
        def drain():
            pass

        @b.command()
        def loop():
            pass
    """)
    assert sorted(e.name for e in result.entry_points) == ["cli drain", "cli either", "cli loop", "cli more", "cli run"]


_ONE_ROOT_FALLBACKS = {
    "splat_in_a_group_call": """
        import click

        @click.group()
        def db():
            pass

        @db.group(**{"help": "h"})
        def schema():
            pass
    """,
    "group_class_with_its_own_init": """
        import click

        class Dashed(click.Group):
            def __init__(self, name=None, **kwargs):
                super().__init__(name.replace("_", "-") if name else name, **kwargs)

        @click.group()
        def db():
            pass

        @db.group(cls=Dashed)
        def schema():
            pass
    """,
    "group_class_given_through_an_alias": """
        import click
        from base import BaseCli

        GROUP_CLS = BaseCli

        @click.group()
        def db():
            pass

        @db.group(cls=GROUP_CLS)
        def schema():
            pass
    """,
    "registry_read_anywhere": """
        import click

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        def names():
            return sorted(db.commands)
    """,
    "typer_sub_app_added_in_a_loop": """
        import typer

        app = typer.Typer()
        tools = typer.Typer()
        app.add_typer(tools, name="tools")

        for name, plugin in load_plugins().items():
            app.add_typer(plugin, name=name)
    """,
    "command_registered_by_a_call": """
        import click

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        def reset():
            pass

        db.command("schema")(reset)
    """,
    "setattr_of_a_name": """
        import click

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        setattr(schema, "name", "tables")
    """,
    "group_class_imported": """
        import click

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        from base import Renaming

        db.group_class = Renaming
    """,
    "typer_instance_keyword": """

        import typer
        from typer.models import TyperInfo

        app = typer.Typer()
        tools = typer.Typer()
        app.add_typer(tools, name="tools")
        info = TyperInfo(typer_instance=tools, name="kit")
    """,
    "global_rebinding": """
        import click

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        def swap():
            global schema
            schema = None
    """,
    "splat_on_a_sibling_command": """
        import click

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        OPTS = {"name": "schema"}

        @db.command(**OPTS)
        def other():
            pass
    """,
    "add_command_of_an_expression": """
        import click

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        import plugins

        db.add_command(plugins.load())
    """,
    "module_list": """
        import click
        from rootapp import main

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        COMMANDS = [db]
        for cmd in COMMANDS:
            main.add_command(cmd, name="database")
    """,
    "loop_in_function": """
        import click
        from rootapp import main

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        def register(group):
            for g in (db,):
                group.add_command(g, name="database")
    """,
    "loop_in_function_after_nested_store": """
        import click
        from rootapp import main

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        def register(root):
            def helper():
                schema = None
                return schema
            names = [schema for schema in ()]
            for g in [schema]:
                root.add_command(g, name="tables")
    """,
    "class_body_import": """
        import click

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        class Plugin:
            from helpers import schema

            @schema.command()
            def show():
                pass
    """,
    "star_import_after_typer_app": """
        import typer

        app = typer.Typer()
        tools = typer.Typer()
        app.add_typer(tools, name="tools")
        from helpers import *
    """,
    "typer_info_name": """
        import typer

        team = typer.Typer(name="team")
        tools = typer.Typer()
        team.add_typer(tools, name="tools")
        team.info.name = "people"
    """,
    "same_named_siblings": """
        import click

        @click.group()
        def db():
            pass

        @db.group("schema")
        def schema_v1():
            pass

        @db.group("schema")
        def schema():
            pass
    """,
    "command_named_like_group_by_suffix": """
        import click

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        @db.command()
        def schema_cmd():
            pass
    """,
    "add_command_over_group": """
        import click
        from helpers import reset

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        db.add_command(reset, "schema")
    """,
    "add_command_named_after_variable": """
        import click
        from helpers import schema_cmd

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        db.add_command(schema_cmd)
    """,
    "commands_dict_swap": """
        import click

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        db.commands["tables"] = db.commands.pop("schema")
    """,
    "nested_default_named_like_group": """
        import click

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        def register(root):
            def add(schema=None, groups=[schema]):
                for g in groups:
                    root.add_command(g, name="tables")
            add()
    """,
    "command_added_through_alias": """
        import click

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        p = db

        @p.command("schema")
        def reset():
            pass
    """,
    "typer_sub_app_info_renamed_in_a_loop": """

        import typer

        app = typer.Typer()
        tools = typer.Typer()
        app.add_typer(tools, name="tools")
        for info in app.registered_groups:
            info.name = info.name.upper()
    """,
    "root_attached_through_a_helper": """
        import click

        main = click.Group("main")

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        def register(parent, *subs):
            for sub in subs:
                parent.add_command(sub)

        register(main, db)
    """,
    "add_command_of_a_loop_variable": """
        import click

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        for cmd in load_plugins():
            db.add_command(cmd)
    """,
    "root_attached_next_to_a_group_subclass_object": """
        import click

        class Ordered(click.Group):
            pass

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        def attach(parent, child, name):
            parent.add_command(child, name)

        main = Ordered("main")
        attach(main, db, "tool")
    """,
    "typer_command_named_like_group": """
        import typer

        app = typer.Typer()
        tools = typer.Typer()
        app.add_typer(tools, name="tools")

        @app.command("tools")
        def other():
            pass
    """,
}


@pytest.mark.parametrize("case", sorted(_ONE_ROOT_FALLBACKS))
def test_cli_group_that_may_change_unseen_stays_unprefixed(case):
    leaf = "tools" if "typer" in case else "schema"
    code = textwrap.dedent(_ONE_ROOT_FALLBACKS[case]) + textwrap.dedent(f"""
        @{leaf}.command()
        def show():
            pass
    """)
    result = _analyze("cli.py", code)
    assert [e.name for e in result.entry_points if e.handler == "cli.py::show"] == ["cli show"]


def test_a_wrapped_group_falls_back_without_its_siblings():
    result = _analyze("cli.py", """
        import click
        from options import common_options

        @click.group()
        def cli():
            pass

        @cli.group()
        @common_options
        def apps():
            pass

        @apps.command()
        def lst():
            pass

        @cli.group()
        def users():
            pass

        @users.command()
        def add():
            pass
    """)
    assert sorted(e.name for e in result.entry_points) == ["cli lst", "cli users add"]


def test_mixin_whose_group_method_renames_falls_back():
    result = _analyze("cli.py", """
        import click

        class StripPrefix(object):
            def group(self, *args, **kwargs):
                def decorator(f):
                    kwargs.setdefault("name", f.__name__.removeprefix("grp_"))
                    return super(StripPrefix, self).group(*args, **kwargs)(f)
                return decorator

        class Group(StripPrefix, click.Group):
            pass

        @click.group(cls=Group)
        def cli():
            pass

        @cli.group("grp_apps")
        def grp_apps():
            pass

        @grp_apps.command()
        def ls():
            pass
    """)
    assert [e.name for e in result.entry_points] == ["cli ls"]


def test_exceptions_and_dataclasses_made_here_are_not_extra_programs():
    result = _analyze("cli.py", """
        from dataclasses import dataclass

        import click

        class NotFound(Exception):
            pass

        @dataclass
        class Settings:
            debug: bool = False

        @click.group()
        @click.pass_context
        def cli(ctx):
            ctx.obj = Settings()
            if ctx.obj.debug:
                raise NotFound()

        @cli.group()
        def keys():
            pass

        @keys.command(name="list")
        def keys_list():
            pass

        main = cli
    """)
    assert [e.name for e in result.entry_points] == ["cli keys list"]


def test_typer_app_used_as_a_value_keeps_its_sub_apps():
    typer_file = _analyze("cli.py", """
        import typer

        app = typer.Typer()
        users = typer.Typer()
        items = typer.Typer()
        app.add_typer(users, name="users")
        app.add_typer(items, name="items")

        @users.command()
        def create():
            pass

        @items.command("list")
        def list_items():
            pass

        main = app
    """)
    assert sorted(e.name for e in typer_file.entry_points) == ["cli items list", "cli users create"]


def test_mixin_that_renames_children_falls_back():
    result = _analyze("cli.py", """
        import click

        class Dashes:
            def add_command(self, cmd, name=None):
                super().add_command(cmd, (name or cmd.name).replace("_", "-"))

        class Mixed(Dashes, click.Group):
            pass

        @click.group(cls=Mixed)
        def cli():
            pass

        @cli.group("user_admin")
        def user_admin():
            pass

        @user_admin.command()
        def ls():
            pass
    """)
    assert [e.name for e in result.entry_points] == ["cli ls"]


def test_group_class_whose_subgroups_rename_children_falls_back():
    result = _analyze("cli.py", """
        import click

        class Kebab(click.Group):
            def add_command(self, cmd, name=None):
                super().add_command(cmd, (name or cmd.name).replace("_", "-"))

        class Root(click.Group):
            group_class = Kebab

        @click.group(cls=Root)
        def cli():
            pass

        @cli.group("hosting")
        def hosting():
            pass

        @hosting.group("web_apps")
        def web_apps():
            pass

        @web_apps.command()
        def show():
            pass
    """)
    assert [e.name for e in result.entry_points] == ["cli show"]


def test_typer_app_turned_into_a_click_command_falls_back():
    result = _analyze("cli.py", """
        import click
        import typer

        app = typer.Typer()
        sub = typer.Typer()
        app.add_typer(sub, name="s")

        @sub.command()
        def run():
            pass

        cli = click.Group()
        cli.add_command(typer.main.get_command(app), "x")
    """)
    assert [e.name for e in result.entry_points] == ["cli run"]


@pytest.mark.parametrize("body", [
    """
        def add_command(self, cmd, name=None):
            super().add_command(cmd, (name or cmd.name).replace("_", "-"))
    """,
    """
        def add_command(self, cmd, name=None):
            super().add_command(cmd, name)
            self.commands[cmd.name.upper()] = self.commands.pop(cmd.name)
    """,
    """
        def add_command(self, cmd, name=None):
            if name is None:
                return super().add_command(cmd, cmd.name.replace("_", "-"))
            super().add_command(cmd, name)
    """,
])
def test_group_class_in_the_same_file_that_renames_children_falls_back(body):
    code = textwrap.dedent("""
        import click

        class Base(click.Group):
    """) + textwrap.indent(textwrap.dedent(body), "    ") + textwrap.dedent("""
        class Renaming(Base):
            pass

        @click.group(cls=Renaming)
        def cli():
            pass

        @cli.group("user_admin")
        def user_admin():
            pass

        @user_admin.command()
        def ls():
            pass
    """)
    result = _analyze("cli.py", code)
    assert [e.name for e in result.entry_points] == ["cli ls"]


def test_annotated_typer_app_and_local_list_keep_their_path():
    result = _analyze("cli.py", """
        import click
        import typer

        app: typer.Typer = typer.Typer()
        users: typer.Typer = typer.Typer()
        app.add_typer(users, name="users")

        @click.group()
        def db():
            pass

        @db.group()
        def schema():
            pass

        def names(schema):
            return [schema]

        @users.command()
        def add():
            pass

        @schema.command()
        def show():
            pass
    """)
    assert sorted(e.name for e in result.entry_points) == ["cli schema show", "cli users add"]


def test_redis_writes_are_side_effects():
    result = _analyze("app.py", """
        import redis
        from redis import Redis

        r = redis.Redis()
        client = Redis()

        def cache():
            r.set("k", "v")
            r.hset("h", "f", "v")
            client.lpush("queue", "job")
            redis.Redis().setnx("flag", "1")
            r.publish("events", "started")
            r.get("k")
    """)
    func = next(f for f in result.module.functions if f.qualname == "cache")
    assert [(e.kind, e.op, e.detail) for e in func.side_effects] == [
        ("db", "write", "k"),
        ("db", "write", "h"),
        ("db", "write", "queue"),
        ("db", "write", "flag"),
        ("queue", "write", "events"),
    ]


def test_untracked_set_call_is_not_a_redis_write():
    result = _analyze("app.py", """
        def f(cache):
            cache.set("k", "v")
    """)
    func = next(f for f in result.module.functions if f.qualname == "f")
    assert func.side_effects == []


def test_ses_sends_are_side_effects():
    result = _analyze("app.py", """
        import boto3

        ses = boto3.client("ses")

        def notify():
            ses.send_email(Source="a@example.com")
            ses.send_raw_email(RawMessage={})
            ses.send_templated_email(Template="t")
            ses.send_bulk_templated_email(Template="t")
            boto3.client("sesv2").send_bulk_email(DefaultContent={})
            ses.send_custom_verification_email(EmailAddress="a@example.com")
            ses.get_send_quota()
    """)
    assert _effects(result, "notify") == [("email", "write")] * 6


def test_postmark_sends_are_side_effects():
    result = _analyze("app.py", """
        import postmark
        from postmarker.core import PostmarkClient

        pm = PostmarkClient(server_token="t")

        def notify():
            pm.emails.send(To="a@example.com")
            pm.emails.send_batch({})
            pm.emails.send_with_template(TemplateId=1)
            pm.emails.send_template_batch({})
            pm.bounces.all()

        async def notify_async():
            async with postmark.ServerClient("t") as client:
                await client.outbound.send({})
                await client.outbound.send_batch([])
                await client.outbound.list()
    """)
    assert _effects(result, "notify") == [("email", "write")] * 4
    assert _effects(result, "notify_async") == [("email", "write")] * 2


def test_mailgun_sends_are_side_effects():
    result = _analyze("app.py", """
        import mailgun
        from mailgun.client import Client

        client = Client(auth=("api", "key"))

        def notify():
            client.messages.create(data={}, domain="example.com")
            mailgun.Client(auth=("api", "key")).messages.create(data={})
            client.domains.get()

        def notify_with():
            with mailgun.Client(auth=("api", "key")) as mg:
                mg.messages.create(data={}, domain="example.com")
    """)
    assert _effects(result, "notify") == [("email", "write")] * 2
    assert _effects(result, "notify_with") == [("email", "write")]


def test_messages_create_of_another_sdk_is_not_an_email():
    result = _analyze("app.py", """
        from anthropic import Anthropic

        client = Anthropic()

        def ask(other):
            client.messages.create(model="m", messages=[])
            other.messages.create(to="+100")
    """)
    assert _effects(result, "ask") == []


def test_elasticsearch_operations_are_side_effects():
    result = _analyze("app.py", """
        from elasticsearch import Elasticsearch
        from opensearchpy import OpenSearch

        es = Elasticsearch()
        client = OpenSearch()

        def write():
            es.index(index="orders", body={"id": 1})
            es.update(index="orders", id=1, body={"doc": {}})
            client.delete(index="orders", id=1)
            Elasticsearch().create(index="carts", id=1, body={})
            es.bulk(body=[])

        def read():
            es.search(index="orders", body={"query": {}})
            client.get(index="orders", id=1)
            es.count(index="orders")
    """)
    write = next(f for f in result.module.functions if f.qualname == "write")
    assert [(e.kind, e.op, e.detail) for e in write.side_effects] == [
        ("db", "write", "orders"),
        ("db", "write", "orders"),
        ("db", "write", "orders"),
        ("db", "write", "carts"),
        ("db", "write", ""),
    ]
    read = next(f for f in result.module.functions if f.qualname == "read")
    assert [(e.kind, e.op, e.detail) for e in read.side_effects] == [
        ("db", "read", "orders"),
        ("db", "read", "orders"),
        ("db", "read", "orders"),
    ]


def test_untracked_index_call_is_not_an_es_write():
    result = _analyze("app.py", """
        def f(search_client):
            search_client.index(index="orders", body={})
            search_client.search(index="orders")
    """)
    func = next(f for f in result.module.functions if f.qualname == "f")
    assert func.side_effects == []


def test_kafka_producer_sends_are_side_effects():
    result = _analyze("app.py", """
        from kafka import KafkaProducer
        from confluent_kafka import Producer
        from aiokafka import AIOKafkaProducer

        kp = KafkaProducer(bootstrap_servers="b:9092")
        ck = Producer({"bootstrap.servers": "b:9092"})
        aio = AIOKafkaProducer()

        def publish():
            kp.send("orders", b'{"id": 1}')
            ck.produce("orders", b'{"id": 1}')
            aio.send_and_wait("orders", b'{"id": 1}')
            AIOKafkaProducer().send("orders", b'{"id": 1}')
            kp.send(topic="orders", value=b'{"id": 1}')
            ck.produce(topic="returns", value=b'{"id": 1}')

        async def publish_async():
            await aio.send_and_wait("orders", b'{"id": 1}')
    """)
    publish = next(f for f in result.module.functions if f.qualname == "publish")
    assert [(e.kind, e.op, e.detail) for e in publish.side_effects] == [
        ("queue", "write", "orders"),
        ("queue", "write", "orders"),
        ("queue", "write", "orders"),
        ("queue", "write", "orders"),
        ("queue", "write", "orders"),   # topic= keyword instead of a positional arg
        ("queue", "write", "returns"),  # the keyword decides the detail here
    ]
    publish_async = next(f for f in result.module.functions if f.qualname == "publish_async")
    assert [(e.kind, e.op, e.detail) for e in publish_async.side_effects] == [
        ("queue", "write", "orders"),
    ]


def test_kafka_producer_variable_tracking():
    result = _analyze("app.py", """
        from kafka import KafkaProducer
        from confluent_kafka import Producer

        producer = KafkaProducer(bootstrap_servers="b:9092")

        def publish():
            producer.send("orders", b"x")
            local = Producer({"bootstrap.servers": "b:9092"})
            local.produce("returns", b"x")
            producer.send(topic, b"x")
    """)
    func = next(f for f in result.module.functions if f.qualname == "publish")
    assert [(e.kind, e.op, e.detail) for e in func.side_effects] == [
        ("queue", "write", "orders"),
        ("queue", "write", "returns"),
        ("queue", "write", ""),  # a topic that is not a literal has no detail
    ]


def test_kafka_send_on_an_untracked_producer_is_still_a_queue_write():
    result = _analyze("app.py", """
        def publish(producer):
            producer.send("orders", b"x")
    """)
    func = next(f for f in result.module.functions if f.qualname == "publish")
    assert [(e.kind, e.op, e.detail) for e in func.side_effects] == [("queue", "write", "orders")]


def test_bare_send_without_kafka_context_is_not_a_queue_write():
    result = _analyze("app.py", """
        def f(sock, client):
            sock.send(b"data")
            client.send("orders", b"x")
            client.produce("orders", b"x")
    """)
    func = next(f for f in result.module.functions if f.qualname == "f")
    assert func.side_effects == []


def test_payment_sdk_calls_are_side_effects():
    result = _analyze("pay.py", """
        import mollie
        import lemonsqueezy

        def charge():
            mollie.payments.create({"amount": 1})
            mollie.payments.get("tr_x")
            lemonsqueezy.checkouts.create({"variant_id": 1})
            lemonsqueezy.subscriptions.retrieve("sub_x")
    """)
    func = next(f for f in result.module.functions if f.qualname == "charge")
    assert [(e.kind, e.op, e.detail) for e in func.side_effects] == [
        ("payment", "write", "mollie"),
        ("payment", "read", "mollie"),
        ("payment", "write", "lemonsqueezy"),
        ("payment", "read", "lemonsqueezy"),
    ]


def test_route_keyword_path_literal_only():
    result = _analyze("app.py", """
        from flask import Flask

        app = Flask(__name__)
        PATH = "/dyn"

        @app.route(rule="/orders", methods=["POST"])
        def orders():
            return "ok"

        @app.get(path="/items")
        def items():
            return "ok"

        @app.route(rule=PATH)
        def dyn():
            return "ok"
    """)
    names = sorted(e.name for e in result.entry_points)
    assert names == ["GET /items", "POST /orders"]


def test_starlette_routes():
    result = _analyze("shop/app.py", """
        from starlette.applications import Starlette
        from starlette.endpoints import HTTPEndpoint
        from starlette.routing import Mount, Route, WebSocketRoute
        from shop import views

        METHODS = ["DELETE"]

        async def home(request): ...
        async def save(request): ...
        async def late(request): ...
        async def feed(websocket): ...

        class Order(HTTPEndpoint):
            async def get(self, request): ...

        app = Starlette(debug=True, routes=[
            Route("/", home),
            Route("/save", endpoint=save, methods=["post", "PUT"]),
            Route("/save-set", save, methods={"PATCH"}),
            Route("/clear", save, methods=METHODS),
            Route("/orders/{order_id:int}", Order),
            Route("/report", views.report),
            Route("/invoices", views.Invoices),
            Mount("/admin", routes=[Mount("/v1", routes=[Route("/users/{name}", home)])]),
            Mount("/", routes=[Route("/root", home)]),
            WebSocketRoute("/feed", feed),
            Route(PATH, home),
            Route("/inline", lambda request: None),
        ])
        app.add_route("/late", late, methods=["POST"])
        app.add_route("/later", late, ["PUT"])
    """)
    assert [(e.name, e.handler) for e in result.entry_points] == [
        ("GET /", "shop/app.py::home"),
        ("POST /save", "shop/app.py::save"),
        ("PUT /save", "shop/app.py::save"),
        ("PATCH /save-set", "shop/app.py::save"),
        ("ANY /clear", "shop/app.py::save"),  # unreadable methods are never taken for GET
        ("ANY /orders/{order_id}", "shop/app.py::Order"),
        ("GET /report", "shop.views.report"),
        ("ANY /invoices", "shop.views.Invoices"),
        ("GET /admin/v1/users/{name}", "shop/app.py::home"),
        ("GET /root", "shop/app.py::home"),
        ("POST /late", "shop/app.py::late"),
        ("PUT /later", "shop/app.py::late"),
    ]
    assert {e.framework for e in result.entry_points} == {"starlette"}
    assert result.frameworks == {"starlette"}


def test_starlette_route_to_a_method():
    result = _analyze("site.py", """
        from starlette.applications import Starlette
        from starlette.routing import Route

        class Site:
            def app(self):
                return Starlette(routes=[Route("/{path:path}", self.serve)])

            async def serve(self, request): ...
    """)
    assert [(e.name, e.handler) for e in result.entry_points] == [("GET /{path}", "site.py::Site.serve")]


def test_starlette_long_concatenations_are_read():
    result = _analyze("app.py", f"""
        from fastapi import FastAPI
        from starlette.routing import Route

        def home(request): ...

        TEXT = {" + ".join(['"a"'] * 1200)}
        routes = {" + ".join(["[]"] * 1200)} + [Route("/", home)]
        app = FastAPI(routes=routes)
    """)
    assert [e.name for e in result.entry_points] == ["GET /"]


def test_starlette_import_without_routes_is_not_a_starlette_app():
    result = _analyze("app.py", """
        from fastapi import FastAPI
        from starlette.middleware.cors import CORSMiddleware
        from starlette.staticfiles import StaticFiles

        app = FastAPI()
        app.add_middleware(CORSMiddleware)
        app.mount("/static", StaticFiles(directory="static"))

        @app.get("/health")
        def health(): ...
    """)
    assert [(e.name, e.framework) for e in result.entry_points] == [("GET /health", "fastapi")]
    assert result.frameworks == {"fastapi"}


def test_route_call_from_another_library_is_not_starlette():
    result = _analyze("app.py", """
        from starlette.responses import Response
        from werkzeug.routing import Route

        def home(request): ...

        routes = [Route("/", home)]
    """)
    assert result.entry_points == []


def test_litestar_bare_decorators_and_path_converters():
    result = _analyze("app.py", """
        from litestar import get, post

        @get("/users/{user_id:int}")
        async def read_user(user_id: int) -> dict:
            ...

        @post(path="/users")
        async def create_user(data: dict) -> dict:
            ...
    """)
    assert [(ep.name, ep.framework, ep.method) for ep in result.entry_points] == [
        ("GET /users/{user_id}", "litestar", "GET"),
        ("POST /users", "litestar", "POST"),
    ]
    assert result.frameworks == {"litestar"}


def test_litestar_decorator_takes_a_list_of_paths():
    result = _analyze("app.py", """
        from litestar import get

        @get(["/a", "/b"])
        async def both() -> None:
            ...
    """)
    assert [(ep.name, ep.path) for ep in result.entry_points] == [("GET /a", "/a"), ("GET /b", "/b")]


def test_litestar_two_controllers_in_one_module_keep_their_own_prefix():
    result = _analyze("app.py", """
        from litestar import Controller, delete, get

        class UserController(Controller):
            path = "/users"

            @get()
            async def list_items(self) -> list:
                ...

            @delete("/{item_id:int}")
            async def remove(self, item_id: int) -> None:
                ...

        class OrderController(Controller):
            path = "/orders"

            @get("/all")
            async def list_items(self) -> list:
                ...

            @delete("/{item_id:int}")
            async def remove(self, item_id: int) -> None:
                ...
    """)
    assert [(ep.method, ep.path) for ep in result.entry_points] == [
        ("GET", "/users"),
        ("DELETE", "/users/{item_id}"),
        ("GET", "/orders/all"),
        ("DELETE", "/orders/{item_id}"),
    ]


def test_litestar_decorator_without_a_path_is_the_root():
    result = _analyze("app.py", """
        from litestar import Controller, get

        @get()
        async def index() -> str:
            ...

        class UserController(Controller):
            path = "/users"

            @get()
            async def list_items(self) -> list:
                ...
    """)
    assert [(ep.method, ep.path) for ep in result.entry_points] == [
        ("GET", "/"),
        ("GET", "/users"),
    ]


def test_litestar_router_and_controller_prefixes_nest():
    result = _analyze("app.py", """
        from litestar import Controller, Router, get

        class UserController(Controller):
            path = "/users"

            @get("/{user_id:int}")
            async def read_user(self, user_id: int) -> dict:
                ...

        @get("/health")
        async def health() -> str:
            ...

        api = Router(path="/v1", route_handlers=[UserController, health])
    """)
    assert [ep.name for ep in result.entry_points] == ["GET /v1/users/{user_id}", "GET /v1/health"]
    assert {ep.framework for ep in result.entry_points} == {"litestar"}
