from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

from legacy2mcp.analysis.analyzers import javascript
from legacy2mcp.analysis.graph.build import resource_for
from legacy2mcp.analysis.model import RISK_LEVELS, EntryPoint, SideEffect
from legacy2mcp.analysis.pipeline import run_analysis
from legacy2mcp.analysis.risk import rules

FIXTURES = Path(__file__).parent / "fixtures" / "analyze"


def _eff(kind, op, detail="", verb="x", call="lib.x"):
    return SideEffect(kind=kind, op=op, call=call, line=1, detail=detail, verb=verb)


@pytest.mark.parametrize(
    "effect, level",
    [
        (_eff("db", "read", "orders"), rules.READ_ONLY),
        (_eff("db", "write", "orders", "INSERT"), rules.LOW),
        (_eff("db", "write", "orders", "DELETE"), rules.HIGH),
        (_eff("db", "write", "Order", "destroy"), rules.HIGH),
        (_eff("db", "unknown"), rules.LOW),
        (_eff("payment", "write", "stripe"), rules.HIGH),
        (_eff("payment", "read", "stripe"), rules.READ_ONLY),
        (_eff("email", "write"), rules.HIGH),
        (_eff("http_out", "write", "https://x.example.com"), rules.HIGH),
        (_eff("http_out", "write", "/api/self"), rules.LOW),
        (_eff("http_out", "unknown", "https://x.example.com"), rules.LOW),
        (_eff("queue", "write"), rules.LOW),
        (_eff("file", "write", "out.csv", "open"), rules.LOW),
        (_eff("file", "write", "", "unlink"), rules.LOW),
        (_eff("auth", "write"), rules.HIGH),
        (_eff("auth", "read"), rules.READ_ONLY),
    ],
)
def test_classify_effect(effect, level):
    assert rules.classify_effect(effect)[0] == level


def test_protocol_relative_outbound_url_is_external():
    effect = SideEffect(
        kind="http_out",
        op="write",
        call="requests.post",
        line=4,
        detail="//evil.example.com/exfil",
        verb="post",
    )
    level, reason = rules.classify_effect(effect)
    assert level == rules.HIGH
    assert reason == "sends data to an external service (evil.example.com)"
    resource = resource_for(effect)
    assert resource.id == "http:evil.example.com"
    assert resource.kind == "http_out"
    assert resource.label == "evil.example.com"


def test_entry_rules_and_auth():
    delete = EntryPoint(kind="http_route", framework="flask", handler="a::b", file="a.py", line=1,
                        name="DELETE /x", method="DELETE", path="/x")
    assert [r.level for r in rules.entry_reasons(delete, rules.READ_ONLY, "b")] == [rules.HIGH]
    post = EntryPoint(kind="http_route", framework="flask", handler="a::b", file="a.py", line=1,
                      name="POST /x", method="POST", path="/x", middleware=["src/mw.requireAuth"])
    assert "no write was detected" in rules.entry_reasons(post, rules.READ_ONLY, "b")[0].text
    assert rules.entry_reasons(post, rules.LOW, "b") == []
    assert rules.is_authenticated(post, False) is True
    cli = EntryPoint(kind="cli_command", framework="click", handler="a::b", file="a.py", line=1, name="cli x")
    assert rules.is_authenticated(cli, False) is None
    named = rules.entry_reasons(cli, rules.READ_ONLY, "cancel_order")
    assert named and named[0].level == rules.LOW


def _flow(analysis, flow_id):
    return next(f for f in analysis.flows if f.id == flow_id)


def test_flask_checkout_flow_is_ordered_and_high_risk():
    a = run_analysis(FIXTURES / "flask_shop")
    flow = _flow(a, "post-api-orders-order-id-checkout")
    assert flow.name == "Charge the customer's card and mark the order paid"
    assert flow.risk == rules.HIGH
    assert flow.authenticated is False
    labels = [(s.depth, s.kind, s.label) for s in flow.steps]
    assert labels == [
        (0, "enter", "POST /api/orders/{order_id}/checkout -> checkout"),
        (0, "effect", "reads Order"),
        (1, "call", "calls charge_card"),
        (1, "effect", "charges/changes via stripe"),
        (0, "effect", "writes database"),
        (1, "call", "calls send_receipt"),
        (1, "effect", "sends email via email"),
    ]
    assert {r.resource: r.op for r in flow.resources} == {
        "db": "write", "db:Order": "read", "email": "write", "payment:stripe": "write",
    }
    assert flow.functions == [
        "shop/orders.py::checkout", "shop/services/notify.py::send_receipt", "shop/services/payments.py::charge_card",
    ]


def test_async_work_is_followed_and_marked_background():
    flow = _flow(run_analysis(FIXTURES / "flask_shop"), "post-api-orders")
    async_steps = [s for s in flow.steps if s.kind == "async"]
    assert [s.label for s in async_steps] == ["enqueues sync_inventory to run in the background"]
    assert any(s.label.endswith("(background)") and s.effect_kind == "http_out" for s in flow.steps)


def test_summary_counts_risk_levels():
    a = run_analysis(FIXTURES / "django_clinic")
    assert a.summary.flows == len(a.flows) == 7
    assert sum(a.summary.risk.values()) == 7
    assert set(a.summary.risk) == set(RISK_LEVELS)


def test_django_method_branches_keep_get_read_only():
    a = run_analysis(FIXTURES / "django_clinic")
    assert _flow(a, "get-api-appointments-pk").risk == rules.READ_ONLY
    assert _flow(a, "put-api-appointments-pk").risk == rules.LOW


@pytest.mark.skipif(not javascript.available(), reason="tree-sitter not installed")
def test_next_switch_branches_and_express_auth():
    nxt = run_analysis(FIXTURES / "nextjs_shop")
    assert _flow(nxt, "get-api-products-id").risk == rules.READ_ONLY
    assert _flow(nxt, "delete-api-products-id").risk == rules.HIGH
    exp = run_analysis(FIXTURES / "express_store")
    pay = _flow(exp, "post-api-orders-id-pay")
    assert pay.authenticated is True and pay.risk == rules.HIGH
    assert "src/middleware/auth.requireAuth" in pay.middleware


def test_recursion_is_cut_with_seen_steps(tmp_path):
    (tmp_path / "app.py").write_text(textwrap.dedent('''
        from flask import Flask
        app = Flask(__name__)

        def a():
            b()

        def b():
            a()

        @app.get("/loop")
        def loop():
            a()
    '''))
    analysis = run_analysis(tmp_path)
    flow = analysis.flows[0]
    assert [s.kind for s in flow.steps] == ["enter", "call", "call", "seen"]


def test_unresolved_handler_yields_empty_flow_with_note(tmp_path):
    (tmp_path / "urls.py").write_text(
        "from django.urls import path\nfrom thirdparty import views\n"
        "urlpatterns = [path('hook/', views.webhook)]\n"
    )
    (flow,) = run_analysis(tmp_path).flows
    assert flow.steps == [] and flow.handler == "thirdparty.views.webhook"
    assert flow.reasons[0].level == "info" and "could not be resolved" in flow.reasons[0].text


def test_login_is_not_counted_as_authenticated_but_token_checks_are(tmp_path):
    (tmp_path / "app.py").write_text(textwrap.dedent('''
        import jwt
        from flask import Flask, request
        from flask_login import login_user
        app = Flask(__name__)

        @app.post("/login")
        def login():
            user = User.query.filter_by(name=request.form["name"]).first()
            if user.check_password(request.form["password"]):
                login_user(user)

        @app.post("/api/things")
        def make_thing():
            claims = jwt.decode(request.headers["Authorization"], "k")
            db.session.add(Thing())
    '''))
    flows = {f.id: f for f in run_analysis(tmp_path).flows}
    assert flows["post-login"].authenticated is None  # public by design: not flagged
    assert flows["post-api-things"].authenticated is True


def _write(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(text))


def test_fastapi_include_router_prefix(tmp_path):
    _write(tmp_path, {
        "app/__init__.py": "",
        "app/routers/__init__.py": "",
        "app/routers/invoices.py": """
            from fastapi import APIRouter
            router = APIRouter(prefix="/invoices")

            @router.get("/{invoice_id}")
            def get_invoice(invoice_id: int): ...
        """,
        "app/routers/users.py": """
            from fastapi import APIRouter
            router = APIRouter()

            @router.get("/users")
            def list_users(): ...
        """,
        "app/main.py": """
            from fastapi import APIRouter, FastAPI
            from app.routers import invoices
            from .routers.users import router as users_router

            app = FastAPI()
            local = APIRouter()

            @local.get("/ping")
            def ping(): ...

            @app.get("/health")
            def health(): ...

            app.include_router(invoices.router, prefix="/v1")
            app.include_router(router=users_router, prefix="/api")
            app.include_router(local, prefix="/v2")
        """,
    })
    paths = sorted(ep.name for ep in run_analysis(tmp_path).entry_points)
    assert paths == ["GET /api/users", "GET /health", "GET /v1/invoices/{invoice_id}", "GET /v2/ping"]


def test_nestjs_global_prefix_applies_across_files(tmp_path):
    _write(tmp_path, {
        "src/main.ts": """
            import { NestFactory } from "@nestjs/core";
            import { AppModule } from "./app.module";

            async function bootstrap() {
                const app = await NestFactory.create(AppModule);
                app.setGlobalPrefix("api");
            }
        """,
        "src/app.module.ts": """
            export class AppModule {}
        """,
        "src/orders.controller.ts": """
            import { Controller, Get } from "@nestjs/common";

            @Controller("orders")
            export class OrdersController {
                @Get()
                findAll() {
                    return [];
                }
            }
        """,
    })

    paths = sorted(
        ep.name for ep in run_analysis(tmp_path).entry_points
    )

    assert paths == ["GET /api/orders"]

def test_nestjs_global_prefix_applies_unconditionally(tmp_path):
    _write(tmp_path, {
        "src/main.ts": """
            import { NestFactory } from "@nestjs/core";

            async function bootstrap() {
                const app = await NestFactory.create(AppModule);
                app.setGlobalPrefix("api");
            }
        """,
        "src/orders.controller.ts": """
            import { Controller, Get } from "@nestjs/common";

            @Controller("api/orders")
            export class OrdersController {
                @Get()
                findAll() {
                    return [];
                }
            }
        """,
    })

    paths = sorted(
        ep.name for ep in run_analysis(tmp_path).entry_points
    )

    assert paths == ["GET /api/api/orders"]


def test_nestjs_global_prefix_applies_to_root_route(tmp_path):
    _write(tmp_path, {
        "src/main.ts": """
            import { NestFactory } from "@nestjs/core";

            async function bootstrap() {
                const app = await NestFactory.create(AppModule);
                app.setGlobalPrefix("api");
            }
        """,
        "src/health.controller.ts": """
            import { Controller, Get } from "@nestjs/common";

            @Controller()
            export class HealthController {
                @Get()
                health() {
                    return { status: "ok" };
                }
            }
        """,
    })

    paths = sorted(
        ep.name for ep in run_analysis(tmp_path).entry_points
    )

    assert paths == ["GET /api"]

def test_nestjs_global_prefix_respects_exclusions(tmp_path):
    _write(tmp_path, {
        "src/main.ts": """
            import { NestFactory } from "@nestjs/core";
            import { RequestMethod } from "@nestjs/common";

            async function bootstrap() {
                const app = await NestFactory.create(AppModule);

                app.setGlobalPrefix("api", {
                    exclude: [
                        "health",
                        { path: "metrics", method: RequestMethod.GET },
                    ],
                });
            }
        """,
        "src/app.module.ts": """
            export class AppModule {}
        """,
        "src/status.controller.ts": """
            import { Controller, Get, Post } from "@nestjs/common";

            @Controller()
            export class StatusController {
                @Get("health")
                health() {
                    return { status: "ok" };
                }

                @Get("metrics")
                getMetrics() {
                    return {};
                }

                @Post("metrics")
                postMetrics() {
                    return {};
                }

                @Get("orders")
                getOrders() {
                    return [];
                }
            }
        """,
    })

    paths = sorted(
        ep.name for ep in run_analysis(tmp_path).entry_points
    )

    assert paths == [
        "GET /api/orders",
        "GET /health",
        "GET /metrics",
        "POST /api/metrics",
    ]

def test_nestjs_global_prefix_skips_dynamic_exclusions(tmp_path):
    _write(tmp_path, {
        "src/main.ts": """
            import { NestFactory } from "@nestjs/core";

            async function bootstrap() {
                const app = await NestFactory.create(AppModule);

                app.setGlobalPrefix("api", {
                    exclude: [process.env.HEALTH_PATH],
                });
            }
        """,
        "src/app.module.ts": """
            export class AppModule {}
        """,
        "src/orders.controller.ts": """
            import { Controller, Get } from "@nestjs/common";

            @Controller("orders")
            export class OrdersController {
                @Get()
                findAll() {
                    return [];
                }
            }
        """,
    })

    paths = sorted(
        ep.name for ep in run_analysis(tmp_path).entry_points
    )

    assert paths == ["GET /orders"]

def test_nestjs_global_prefix_skips_conflicting_configurations(tmp_path):
    _write(tmp_path, {
        "src/main.ts": """
            import { NestFactory } from "@nestjs/core";

            async function bootstrap() {
                const app = await NestFactory.create(AppModule);
                app.setGlobalPrefix("api");

                const adminApp = await NestFactory.create(AdminModule);
                adminApp.setGlobalPrefix("admin");
            }
        """,
        "src/app.module.ts": """
            export class AppModule {}
        """,
        "src/orders.controller.ts": """
            import { Controller, Get } from "@nestjs/common";

            @Controller("orders")
            export class OrdersController {
                @Get()
                findAll() {
                    return [];
                }
            }
        """,
    })

    paths = sorted(
        ep.name for ep in run_analysis(tmp_path).entry_points
    )

    assert paths == ["GET /orders"]

def test_fastapi_nested_include_router_prefix(tmp_path):
    _write(tmp_path, {
        "users.py": """
            from fastapi import APIRouter
            router = APIRouter(prefix="/users")

            @router.get("/me")
            def me(): ...
        """,
        "api.py": """
            from fastapi import APIRouter
            import users
            api = APIRouter(prefix="/api")
            api.include_router(users.router)

            @api.get("/status")
            def status(): ...
        """,
        "main.py": """
            from fastapi import FastAPI
            import api
            import settings
            app = FastAPI()
            app.include_router(api.api, prefix="/v1")
            app.include_router(api.api, prefix=settings.PREFIX)
        """,
    })
    paths = sorted(ep.name for ep in run_analysis(tmp_path).entry_points)
    assert paths == ["GET /v1/api/status", "GET /v1/api/users/me"]


def test_fastapi_include_router_prefixes_only_that_router(tmp_path):
    _write(tmp_path, {
        "views.py": """
            from fastapi import APIRouter
            auth_router = APIRouter()
            user_router = APIRouter()

            @auth_router.post("/login")
            def login(): ...

            @user_router.get("/{user_id}")
            def get_user(user_id: int): ...
        """,
        "api.py": """
            from fastapi import FastAPI
            from views import auth_router, user_router
            app = FastAPI()
            app.include_router(auth_router, prefix="/auth")
            app.include_router(user_router, prefix="/users")
        """,
    })
    paths = sorted(ep.name for ep in run_analysis(tmp_path).entry_points)
    assert paths == ["GET /users/{user_id}", "POST /auth/login"]


def test_fastapi_include_router_chains_within_a_file(tmp_path):
    _write(tmp_path, {
        "api.py": """
            from fastapi import APIRouter
            sub = APIRouter()
            api = APIRouter()

            @sub.get("/s")
            def s(): ...

            api.include_router(sub, prefix="/sub")
        """,
        "main.py": """
            from fastapi import APIRouter, FastAPI
            import api
            app = FastAPI()
            a = APIRouter()
            b = APIRouter()
            c = APIRouter()

            @c.get("/x")
            def x(): ...

            @b.get("/y")
            def y(): ...

            b.include_router(c, prefix="/c")
            a.include_router(b, prefix="/b")
            app.include_router(a, prefix="/a")
            app.include_router(api.api, prefix="/v1")
        """,
    })
    paths = sorted(ep.name for ep in run_analysis(tmp_path).entry_points)
    assert paths == ["GET /a/b/c/x", "GET /a/b/y", "GET /v1/sub/s"]


def test_fastapi_include_router_skips_other_decorators(tmp_path):
    _write(tmp_path, {
        "main.py": """
            from fastapi import APIRouter, FastAPI
            from cachelib import cache
            app = FastAPI()
            router = APIRouter()

            @cache.get("key")
            @router.post("/b")
            def b(): ...

            app.include_router(router, prefix="/p")
        """,
    })
    assert "POST /p/b" in [ep.name for ep in run_analysis(tmp_path).entry_points]


def _route_names(tmp_path, files):
    _write(tmp_path, files)
    return sorted(ep.name for ep in run_analysis(tmp_path).entry_points)


_ORDERS_BP = """
    from flask import Blueprint
    bp = Blueprint("orders", __name__, url_prefix="/orders")

    @bp.route("/<int:order_id>", methods=["GET", "DELETE"])
    def order(order_id): ...
"""


@pytest.mark.parametrize(
    "options, served",
    [
        ("", "/orders/{order_id}"),
        (', url_prefix="/v1"', "/v1/{order_id}"),  # replaces the blueprint's own prefix
        (', url_prefix="/v1/"', "/v1/{order_id}"),
        (', url_prefix=""', "/{order_id}"),
        (", url_prefix=None", "/orders/{order_id}"),
        (', url_prefix="/<tenant>"', "/{tenant}/{order_id}"),
        (", url_prefix=PREFIX", "/orders/{order_id}"),  # can't be read: keep the own prefix
        (", **options", "/orders/{order_id}"),
    ],
)
def test_flask_register_blueprint_prefix(tmp_path, options, served):
    assert _route_names(tmp_path, {
        "orders.py": _ORDERS_BP,
        "app.py": f"""
            from flask import Flask
            import orders
            app = Flask(__name__)
            app.register_blueprint(orders.bp{options})
        """,
    }) == [f"DELETE {served}", f"GET {served}"]


def test_flask_blueprint_routes_in_another_file(tmp_path):
    """The layout of the Flask Mega-Tutorial: the package defines `bp`, its modules
    add routes, and the app factory imports every blueprint inside a function."""
    package = """
        from flask import Blueprint
        bp = Blueprint("{name}", __name__{options})
        from app.{name} import routes
    """
    routes = """
        from app.{name} import bp

        @bp.route("/{name}-page")
        def page(): ...
    """
    assert _route_names(tmp_path, {
        "app/__init__.py": """
            from flask import Flask

            def create_app():
                app = Flask(__name__)
                from app.auth import bp
                app.register_blueprint(bp, url_prefix="/auth")
                from app.api import bp
                app.register_blueprint(bp, url_prefix="/api")
                from .main import bp as main_bp
                app.register_blueprint(main_bp)
                return app
        """,
        **{f"app/{name}/__init__.py": package.format(name=name, options=options)
           for name, options in {"auth": "", "api": "", "main": ', url_prefix="/main"'}.items()},
        **{f"app/{name}/routes.py": routes.format(name=name) for name in ("auth", "api", "main")},
    }) == ["GET /api/api-page", "GET /auth/auth-page", "GET /main/main-page"]


def test_flask_nested_and_repeated_blueprints(tmp_path):
    assert _route_names(tmp_path, {
        "orders.py": _ORDERS_BP.replace(', "DELETE"', ""),
        "app.py": """
            from flask import Blueprint, Flask
            from orders import bp as orders_bp

            api = Blueprint("api", __name__, url_prefix="/api")
            admin: Blueprint = Blueprint("admin", __name__, url_prefix="/admin")

            @admin.get("/users")
            def users(): ...

            api.register_blueprint(orders_bp)
            api.register_blueprint(admin, url_prefix="/staff")
            app = Flask(__name__)
            app.register_blueprint(api, url_prefix="/v1")
            app.register_blueprint(api, url_prefix="/v2", name="api2")
        """,
    }) == ["GET /v1/orders/{order_id}", "GET /v1/staff/users", "GET /v2/orders/{order_id}", "GET /v2/staff/users"]


def test_flask_register_blueprint_covers_add_url_rule(tmp_path):
    assert _route_names(tmp_path, {
        "items.py": """
            from flask import Blueprint
            from flask.views import MethodView
            bp = Blueprint("items", __name__, url_prefix="/items")

            class Items(MethodView):
                def get(self): ...
                def post(self): ...

            def ping(): ...

            bp.add_url_rule("/all", view_func=Items.as_view("items"))
            bp.add_url_rule("/ping", view_func=ping)
        """,
        "app.py": """
            from flask import Flask
            from items import bp
            Flask(__name__).register_blueprint(bp, url_prefix="/v1")
        """,
    }) == ["GET /v1/all", "GET /v1/ping", "POST /v1/all"]


def test_flask_blueprint_prefix_is_not_guessed(tmp_path):
    """A name that may be any blueprint, a cycle or an unknown import changes nothing."""
    assert _route_names(tmp_path, {
        "app.py": """
            from flask import Blueprint, Flask
            from missing import other
            app = Flask(__name__)
            bp = Blueprint("a", __name__, url_prefix="/a")
            loop = Blueprint("loop", __name__, url_prefix="/loop")

            @app.get("/health")
            def health(): ...

            @bp.get("/x")
            def x(): ...

            @loop.get("/y")
            def y(): ...

            @other.bp.get("/z")
            def z(): ...

            def attach(app, bp):
                app.register_blueprint(bp, url_prefix="/wrong")

            for bp_ in (bp,):
                app.register_blueprint(bp_, url_prefix="/wrong")
            app.register_blueprint(other, url_prefix="/wrong")
            loop.register_blueprint(loop, url_prefix="/wrong")
            app.register_blueprint()
        """,
    }) == ["GET /a/x", "GET /health", "GET /loop/y", "GET /z"]


_TWO_BPS = {
    name + ".py": f"""
        from flask import Blueprint
        bp = Blueprint("{name}", __name__, url_prefix="/{name}")

        @bp.get("/x")
        def x(): ...
    """
    for name in ("a", "b")
}


@pytest.mark.parametrize(
    "body, served",
    [
        # which `bp` it is can't be told, so nothing changes
        ("from a import bp\nfrom b import bp as other\nbp = other\nREGISTER", ["/a/x", "/b/x"]),
        ("try:\n    from a import bp\nexcept ImportError:\n    from b import bp\nREGISTER", ["/a/x", "/b/x"]),
        ("from a import bp\ndef attach():\n    REGISTER\nattach()\nfrom b import bp", ["/a/x", "/b/x"]),
        ("from a import bp\n(lambda bp: REGISTER)(None)", ["/a/x", "/b/x"]),
        ("from a import bp\n[REGISTER for bp in ()]", ["/a/x", "/b/x"]),
        ("REGISTER\nfrom a import bp\nfrom b import bp", ["/a/x", "/b/x"]),
        ("from a import bp\ntry:\n    pass\nexcept Exception as bp:\n    REGISTER", ["/a/x", "/b/x"]),
        ("from a import bp\nmatch app:\n    case bp:\n        REGISTER", ["/a/x", "/b/x"]),
        ("from a import bp\nmatch app:\n    case [*bp]:\n        REGISTER", ["/a/x", "/b/x"]),
        ("from a import bp\nmatch app:\n    case {**bp}:\n        REGISTER", ["/a/x", "/b/x"]),
        # the parent is a blueprint, but where it is served isn't known
        ("from a import bp\ndef make():\n    app = Blueprint('p', __name__)\n    REGISTER", ["/a/x", "/b/x"]),
        # another scope's `bp` doesn't matter
        ("from a import bp\nclass C:\n    from b import bp\nREGISTER", ["/b/x", "/v/x"]),
        ("from a import bp\ndef other():\n    from b import bp\nREGISTER", ["/b/x", "/v/x"]),
        ("from a import bp\ndef attach(app=REGISTER): ...", ["/b/x", "/v/x"]),
        ("from a import bp\nREGISTER\nfrom b import bp", ["/b/x", "/v/x"]),
        # the same URL twice is one route
        ("from a import bp\nREGISTER\napp.register_blueprint(bp, name='again', url_prefix='/v/')", ["/b/x", "/v/x"]),
    ],
)
def test_flask_blueprint_name_is_followed_only_when_certain(tmp_path, body, served):
    body = body.replace("REGISTER", "app.register_blueprint(bp, url_prefix='/v')")
    assert _route_names(tmp_path, {
        **_TWO_BPS, "app.py": "from flask import Blueprint, Flask\napp = Flask(__name__)\n" + body + "\n",
    }) == [f"GET {path}" for path in served]


_API = "api = Blueprint('api', __name__, url_prefix='/api')\n"
_ON_API = "from a import bp\n" + _API


@pytest.mark.parametrize(
    "body, served",
    [
        # the parent is a blueprint whose place can't be told, so nothing changes
        (_ON_API + "api.register_blueprint(bp, url_prefix='/c')\napp.register_blueprint(api, url_prefix=P)", "/a/x"),
        (_ON_API + "def attach(parent):\n    parent.register_blueprint(bp, url_prefix='/c')\nattach(api)", "/a/x"),
        (_ON_API + "def attach(app: Blueprint):\n    app.register_blueprint(bp, url_prefix='/c')\nattach(api)", "/a/x"),
        ("from a import bp\ndef make():\n    p: Blueprint = Blueprint('p', __name__)\n"
         "    p.register_blueprint(bp, url_prefix='/c')", "/a/x"),
        ("from a import bp\ntry:\n    from one import api\nexcept ImportError:\n    from two import api\n"
         "api.register_blueprint(bp, url_prefix='/c')", "/a/x"),
        # one place that can be told is enough
        (_ON_API + "api.register_blueprint(bp, url_prefix='/c')\napp.register_blueprint(api, url_prefix=P)\n"
         "app.register_blueprint(api, url_prefix='/v2', name='v2')", "/v2/c/x"),
        # the argument is the app
        ("from a import bp\ndef init_app(app):\n    app.register_blueprint(bp, url_prefix='/c')", "/c/x"),
        ("from a import bp\ndef setup(server: Flask):\n    server.register_blueprint(bp, url_prefix='/c')", "/c/x"),
        ("from a import bp\ndef setup(server: 'Flask'):\n    server.register_blueprint(bp, url_prefix='/c')", "/c/x"),
        ("from a import bp\nfrom flask import Flask as Web\ndef setup(server: Web):\n"
         "    server.register_blueprint(bp, url_prefix='/c')", "/c/x"),
        ("from a import bp\ndef attach(app: 'Blueprint'):\n    app.register_blueprint(bp, url_prefix='/c')", "/a/x"),
        # another scope's name says nothing about this one
        ("from a import bp\ndef other():\n    app: Blueprint = Blueprint('p', __name__)\n"
         "app.register_blueprint(bp, url_prefix='/c')", "/c/x"),
        ("from a import bp\nfrom one import api as my_app\ndef init_app(my_app):\n"
         "    my_app.register_blueprint(bp, url_prefix='/c')", "/c/x"),
        ("from a import bp\nclass Site:\n    def __init__(self):\n        self.bp = Blueprint('p', __name__)\n"
         "    def attach(self):\n        self.bp.register_blueprint(bp, url_prefix='/c')", "/a/x"),
        ("from a import bp\noptions = {}\napp.register_blueprint(bp, **options, url_prefix='/c')", "/c/x"),
        ("from a import bp\ndef f(bp=app.register_blueprint(bp, url_prefix='/c')): ...", "/c/x"),
        ("from a import bp\nf = lambda bp=app.register_blueprint(bp, url_prefix='/c'): 1", "/c/x"),
    ],
)
def test_flask_parent_blueprint_is_followed_only_when_certain(tmp_path, body, served):
    parent = "from flask import Blueprint\n" + _API
    assert _route_names(tmp_path, {
        "a.py": _TWO_BPS["a.py"], "one.py": parent, "two.py": parent,
        "app.py": "from flask import Blueprint, Flask\napp = Flask(__name__)\n" + body + "\n",
    }) == [f"GET {served}"]


@pytest.mark.parametrize(
    "facade, body, served",
    [
        # `bp` is bound again where it is re-exported: it isn't a.py's any more
        ("from a import bp\nfrom b import bp as other\nbp = other", "from facade import bp\nREGISTER",
         {"a.py": "/a/x", "b.py": "/b/x"}),
        ("from a import bp\nbp: object\nfrom a import bp", "from facade import bp\nREGISTER",
         {"a.py": "/v/x", "b.py": "/b/x"}),
        ("from a import bp", "from facade import bp\nREGISTER", {"a.py": "/v/x", "b.py": "/b/x"}),
        # two imports on one line run in order
        ("", "from a import bp; REGISTER; from b import bp", {"a.py": "/v/x", "b.py": "/b/x"}),
    ],
)
def test_flask_blueprint_routes_keep_their_handler(tmp_path, facade, body, served):
    body = body.replace("REGISTER", "app.register_blueprint(bp, url_prefix='/v')")
    _write(tmp_path, {**_TWO_BPS, "facade.py": facade,
                      "app.py": "from flask import Flask\napp = Flask(__name__)\n" + body + "\n"})
    assert {ep.file: ep.path for ep in run_analysis(tmp_path).entry_points} == served


def test_flask_star_import_gives_blueprint(tmp_path):
    assert _route_names(tmp_path, {
        "a.py": _TWO_BPS["a.py"].replace("import Blueprint", "import *"),
        "app.py": "from flask import *\nfrom a import bp\nFlask(__name__).register_blueprint(bp, url_prefix='/v')\n",
    }) == ["GET /v/x"]


def test_other_blueprint_classes_are_left_alone(tmp_path):
    assert _route_names(tmp_path, {"app.py": """
        class Blueprint: ...
        bp = Blueprint("x", __name__)

        @bp.get("/x")
        def x(): ...

        Registry().register_blueprint(bp, url_prefix="/v")
    """}) == ["GET /x"]


def test_flask_example_app_adds_no_routes(tmp_path):
    """An example that registers the app's blueprint isn't where the app serves it,
    but an example's own blueprint is."""
    register = "from flask import Flask\nfrom {0} import bp\nFlask(__name__).register_blueprint(bp, url_prefix='{1}')\n"
    assert _route_names(tmp_path, {
        "a.py": _TWO_BPS["a.py"],
        "app.py": register.format("a", "/api"),
        "examples/demo.py": register.format("a", "/demo"),
        "examples/b.py": _TWO_BPS["b.py"],
        "examples/own.py": register.format("examples.b", "/own"),
    }) == ["GET /api/x", "GET /own/x"]


@pytest.mark.parametrize("depth, times, served", [(40, 2, "/top/x"), (3000, 1, "/a/x")])
def test_flask_deep_blueprint_nesting_is_bounded(tmp_path, depth, times, served):
    lines = ["from flask import Blueprint, Flask", "p0 = Blueprint('p0', __name__, url_prefix='/a')",
             "@p0.get('/x')", "def x(): ..."]
    for i in range(1, depth):
        lines.append(f"p{i} = Blueprint('p{i}', __name__)")
        lines += [f"p{i}.register_blueprint(p{i - 1}, url_prefix='', name='n{j}')" for j in range(times)]
    lines.append(f"Flask(__name__).register_blueprint(p{depth - 1}, url_prefix='/top')")
    assert _route_names(tmp_path, {"app.py": "\n".join(lines)}) == [f"GET {served}"]


def test_argparse_params_survive_handler_resolution(tmp_path):
    (tmp_path / "cli.py").write_text(textwrap.dedent("""
        import argparse
        from commands import export

        sub = argparse.ArgumentParser().add_subparsers()
        p = sub.add_parser("export")
        p.add_argument("path")
        p.set_defaults(func=export)
    """))
    (tmp_path / "commands.py").write_text("def export(args): ...\n")
    (ep,) = run_analysis(tmp_path).entry_points
    assert (ep.handler, [p.name for p in ep.params]) == ("commands.py::export", ["path"])


def test_commands_on_different_groups_get_their_own_flow_ids(tmp_path):
    (tmp_path / "cli.py").write_text(textwrap.dedent("""
        import click

        @click.group()
        def cli():
            pass

        @cli.group("apps")
        def apps_cli():
            pass

        @cli.group("secrets")
        def secrets_cli():
            pass

        @apps_cli.command(name="list")
        def list_apps():
            pass

        @secrets_cli.command(name="list")
        def list_secrets():
            pass
    """))
    a = run_analysis(tmp_path)
    assert sorted((f.id, f.name) for f in a.flows) == [
        ("cli-apps-list", "cli apps list"),
        ("cli-secrets-list", "cli secrets list"),
    ]


def test_group_renamed_in_another_file_gets_that_name(tmp_path):
    (tmp_path / "cli.py").write_text(textwrap.dedent("""
        import click

        @click.group()
        def cli():
            pass

        @cli.group("apps")
        def apps_cli():
            pass

        @apps_cli.command(name="list")
        def list_apps():
            pass
    """))
    (tmp_path / "main.py").write_text(textwrap.dedent("""
        import click
        from cli import apps_cli

        @click.group()
        def root():
            pass

        root.add_command(apps_cli, "x")
    """))
    a = run_analysis(tmp_path)
    assert [(f.id, f.name) for f in a.flows] == [("cli-x-list", "cli x list")]


_APPS_PY = """
    import click

    @click.group()
    def apps_cli():
        pass

    @apps_cli.command(name="list")
    def list_apps():
        pass
"""
_ROOT = """
    import click
    {imports}

    @click.group()
    def root():
        pass

    {attach}
"""


def _root(imports: str, attach: str) -> str:
    return textwrap.dedent(_ROOT).format(imports=imports, attach=textwrap.dedent(attach).strip())


@pytest.mark.parametrize("files, expected", [
    pytest.param({"apps.py": _APPS_PY, "main.py": _root("from apps import apps_cli", 'root.add_command(apps_cli, name="apps")')},
                 "cli apps list", id="name_keyword"),
    pytest.param({"apps.py": _APPS_PY, "main.py": _root("import apps", 'root.add_command(cmd=apps.apps_cli, name="apps")')},
                 "cli apps list", id="module_attribute_and_cmd_keyword"),
    pytest.param({"apps.py": _APPS_PY.replace("click.group()", 'click.group("fleet")'),
                  "main.py": _root("from apps import apps_cli", "root.add_command(apps_cli)")},
                 "cli fleet list", id="no_name_uses_the_groups_own"),
    pytest.param({"pkg/apps.py": _APPS_PY, "pkg/__init__.py": "from .apps import apps_cli as fleet\n",
                  "main.py": _root("from pkg import fleet", 'root.add_command(fleet, "apps")')},
                 "cli apps list", id="re_exported_under_another_name"),
    pytest.param({"packages/tool/src/pkg/apps.py": _APPS_PY,
                  "packages/tool/src/pkg/main.py": _root("from pkg.apps import apps_cli", 'root.add_command(apps_cli, "apps")')},
                 "cli apps list", id="src_layout_inside_a_monorepo"),
    pytest.param({"apps.py": _APPS_PY, "root.py": _root("", ""),
                  "wire.py": 'from apps import apps_cli\nfrom root import root\nroot.add_command(apps_cli, "apps")\n'},
                 "cli apps list", id="both_groups_imported"),
    pytest.param({"apps.py": _APPS_PY,
                  "cloud.py": _root("from apps import apps_cli", 'root.add_command(apps_cli, "apps")'),
                  "main.py": _root("from cloud import root as cloud", 'root.add_command(cloud, "cloud")')},
                 "cli cloud apps list", id="two_levels_in_two_files"),
    pytest.param({"root.py": _root("", ""), "apps.py": """
                      import click
                      from root import root

                      @root.group("apps")
                      def apps_cli():
                          pass

                      @apps_cli.command(name="list")
                      def list_apps():
                          pass
                  """, "main.py": _root("from root import root as tool", 'root.add_command(tool, "tool")')},
                 "cli tool apps list", id="decorated_with_an_imported_group"),
    pytest.param({"users.py": """
                      import typer

                      app = typer.Typer()

                      @app.command("list")
                      def list_users():
                          pass
                  """, "main.py": """
                      import typer
                      import users

                      app = typer.Typer()
                      app.add_typer(users.app, name="users")
                  """}, "cli users list", id="typer"),
    pytest.param({"apps.py": _APPS_PY, "main.py": _root("from apps import apps_cli",
                                                        'root.add_command(apps_cli, "apps")\nprint(apps_cli.commands)\nroot = wrap(root)')},
                 "cli apps list", id="program_wrapped_once_in_a_file_that_reads_commands"),
    *[pytest.param({"apps.py": _APPS_PY, f"{folder}/host.py": _root("from apps import apps_cli", 'root.add_command(apps_cli, "x")')},
                   "cli list", id=f"{folder}_does_not_rename_the_program") for folder in ("examples", "example", "docs", "demo")],
    pytest.param({"apps.py": _APPS_PY, "examples/__init__.py": "",
                  "examples/host.py": _root("from apps import apps_cli", 'root.add_command(apps_cli, "x")')},
                 "cli list", id="examples_with_an_init_file"),
    pytest.param({"apps.py": _APPS_PY, "site/docs/__init__.py": "",
                  "site/docs/host.py": _root("from apps import apps_cli", 'root.add_command(apps_cli, "x")')},
                 "cli list", id="docs_with_an_init_file_outside_a_package"),
    pytest.param({"apps.py": _APPS_PY, "pkg/__init__.py": "", "pkg/docs/__init__.py": "",
                  "pkg/docs/main.py": _root("from apps import apps_cli", 'root.add_command(apps_cli, "apps")')},
                 "cli apps list", id="a_package_named_docs"),
    pytest.param({"docs/apps.py": _APPS_PY, "docs/main.py": _root("from apps import apps_cli", 'root.add_command(apps_cli, "apps")')},
                 "cli apps list", id="a_program_inside_a_docs_folder"),
    pytest.param({"src/apps.py": _APPS_PY, "main.py": _root("from apps import apps_cli", 'root.add_command(apps_cli, "apps")')},
                 "cli apps list", id="script_next_to_src"),
    pytest.param({"pkg/__init__.py": "", "pkg/apps.py": _APPS_PY,
                  "pkg/main.py": _root("from apps import apps_cli", 'root.add_command(apps_cli, "apps")')},
                 "cli apps list", id="script_inside_a_package"),
    pytest.param({"apps.py": _APPS_PY, "main.py": _root("from apps import apps_cli", 'root.add_command(apps_cli, "apps")\nroot = wrap(root)')},
                 "cli apps list", id="program_wrapped_once"),
    pytest.param({"apps.py": _APPS_PY, "main.py": _root("from apps import apps_cli", 'root.add_command(apps_cli, "apps")'),
                  "all.py": 'import click\nfrom main import root\nroot.add_command(other)\ncli = click.CommandCollection(sources=[root])\n'},
                 "cli apps list", id="program_merged_into_a_collection"),
    pytest.param({"apps.py": _APPS_PY, "main.py": _root("from apps import apps_cli", 'root.add_command(apps_cli, "apps")'),
                  "smoke.py": "from click.testing import CliRunner\nfrom main import root\nCliRunner().invoke(root, ['apps'])\ndef main():\n    cli = root\n    cli()\n"
                              "import click\nassert isinstance(root, click.Group)\nclick.Context(root)\n"},
                 "cli apps list", id="program_run_from_another_file"),
    pytest.param({"apps.py": _APPS_PY, "main.py": _root("from apps import apps_cli", 'root.add_command(apps_cli, "apps")'),
                  "helpers.py": "from apps import apps_cli\nprint(apps_cli.name)\n", "report.py": "import helpers\nprint(helpers)\n"},
                 "cli apps list", id="module_that_only_imports_the_group"),
    pytest.param({"apps.py": _APPS_PY, "main.py": _root("from apps import apps_cli", 'root.add_command(apps_cli, "apps")'),
                  "one.py": "from two import *\n", "two.py": "from one import *\n", "report.py": "import one\nprint(one)\n"},
                 "cli apps list", id="star_imports_in_a_circle"),
    *[pytest.param({"apps.py": _APPS_PY, "main.py": _root("from apps import apps_cli", 'root.add_command(apps_cli, "apps")'),
                    "examples/host.py": _root(f"from apps import {name}", attach)}, "cli apps list", id=f"example_with_a_{name_id}")
      for name, attach, name_id in (("*", 'root.add_command(apps_cli, "x")', "star_import"),
                                    ("apps_cli", "for g in [apps_cli]:\n    root.add_command(g)", "loop"))],
    pytest.param({"apps.py": _APPS_PY, "main.py": _root("try:\n    from apps import apps_cli\nexcept ImportError:\n    raise",
                                                        'root.add_command(apps_cli, "apps")')},
                 "cli apps list", id="import_under_try"),
    pytest.param({"users.py": """
                      import typer
                      from main import app as root

                      app = typer.Typer()
                      root.add_typer(app, name="users")

                      @app.command("list")
                      def list_users():
                          pass
                  """, "main.py": "import typer\napp = typer.Typer()\n"}, "cli users list", id="typer_app_adds_itself"),
    pytest.param({"keys.py": """
                      import typer

                      app = typer.Typer()
                      keys = typer.Typer()
                      app.add_typer(keys, name="keys")

                      @keys.command()
                      def rotate():
                          pass
                  """, "main.py": """
                      import typer
                      import keys

                      app = typer.Typer()
                      app.add_typer(typer_instance=keys.app, name="admin")
                  """}, "cli admin keys rotate", id="typer_sub_app_of_a_sub_app"),
    pytest.param({"cli.py": _APPS_PY + """
    @click.group()
    def cli():
        pass

    cli.add_command(apps_cli, name="apps")
"""}, "cli apps list", id="same_file_add_command"),
])
def test_group_attached_in_another_file(tmp_path, files, expected):
    _write(tmp_path, files)
    assert [ep.name for ep in run_analysis(tmp_path).entry_points] == [expected]


@pytest.mark.parametrize("attach", [
    pytest.param('root.add_command(apps_cli, "a")\nroot.add_command(apps_cli, "b")', id="two_names"),
    pytest.param("NAME = 'a'\nroot.add_command(apps_cli, NAME)", id="name_from_a_variable"),
    pytest.param('def setup():\n    root.add_command(apps_cli, "a")', id="inside_a_function"),
    pytest.param('root.add_command(apps_cli, "a")\nroot.add_command(other_cli, "a")', id="replaced_by_a_sibling"),
    pytest.param('apps_cli = make()\nroot.add_command(apps_cli, "a")', id="import_rebound"),
    pytest.param('root.add_command(apps_cli, "a")\n@root.command("a")\ndef other(): pass', id="replaced_by_a_command"),
    pytest.param('root.add_command(apps_cli, "a")\n@root.group("a")\ndef other(): pass', id="replaced_by_a_decorated_group"),
    pytest.param('root.add_command(apps_cli, "a")\nroot.commands["b"] = root.commands.pop("a")', id="renamed_through_commands"),
    pytest.param('root.add_command(apps_cli, "a")\nroot = other_cli', id="parent_rebound"),
    pytest.param('cloud = click.Group("cloud")\nroot.add_command(cloud)\ncloud.add_command(apps_cli, "a")', id="unread_parent"),
    pytest.param('from one import tool\nfrom two import tool\ntool.add_command(apps_cli, "a")', id="parent_imported_twice"),
])
def test_group_attached_in_a_way_we_cannot_follow_keeps_its_own_file_name(tmp_path, attach):
    nested = _APPS_PY.replace("@click.group()", '@click.group()\n    def cli():\n        pass\n\n    @cli.group("apps")')
    _write(tmp_path, {"apps.py": nested, "other.py": _APPS_PY.replace("apps_cli", "other_cli").replace("list_apps", "other"),
                      "main.py": _root("from apps import apps_cli\nfrom other import other_cli", attach)})
    names = {ep.handler: ep.name for ep in run_analysis(tmp_path).entry_points}
    assert names["apps.py::list_apps"] == "cli apps list"


def test_group_attached_with_a_renaming_group_class_keeps_its_own_file_name(tmp_path):
    main = """
        import click
        from apps import apps_cli

        class Prefixed(click.Group):
            def add_command(self, cmd, name=None):
                super().add_command(cmd, f"x-{name}")

        @click.group(cls=Prefixed)
        def root():
            pass

        root.add_command(apps_cli, "apps")
    """
    _write(tmp_path, {"apps.py": _APPS_PY, "main.py": main})
    assert [ep.name for ep in run_analysis(tmp_path).entry_points] == ["cli list"]


def test_group_attached_with_unread_keywords_keeps_its_own_file_name(tmp_path):
    _write(tmp_path, {"apps.py": _APPS_PY.replace("click.group()", 'click.group("fleet")'),
                      "main.py": _root("from apps import apps_cli", 'OPTS = {"name": "a"}\nroot.add_command(apps_cli, **OPTS)')})
    assert [ep.name for ep in run_analysis(tmp_path).entry_points] == ["cli list"]


def test_group_attached_to_a_parent_imported_twice_keeps_its_own_file_name(tmp_path):
    _write(tmp_path, {"apps.py": _APPS_PY, "one.py": _root("", ""), "two.py": _root("", ""),
                      "wire.py": "from apps import apps_cli\ntry:\n    from one import root\nexcept ImportError:\n"
                                 '    from two import root\nroot.add_command(apps_cli, "a")\n'})
    assert [ep.name for ep in run_analysis(tmp_path).entry_points] == ["cli list"]


def test_import_found_in_two_src_folders_is_not_guessed(tmp_path):
    _write(tmp_path, {"a/src/apps.py": _APPS_PY, "b/src/apps.py": _APPS_PY,
                      "main.py": _root("from apps import apps_cli", 'root.add_command(apps_cli, "x")')})
    assert [ep.name for ep in run_analysis(tmp_path).entry_points] == ["cli list", "cli list"]


_SUB_PY = _APPS_PY.replace("apps_cli", "sub").replace("list_apps", "up").replace('name="list"', '"up"')


@pytest.mark.parametrize("wire", [
    pytest.param({"main.py": _root("try:\n    from apps import apps_cli\nexcept ImportError:\n    apps_cli = None",
                                   'if apps_cli:\n    root.add_command(apps_cli, "apps")')}, id="optional_import"),
    pytest.param({"main.py": _root("from apps import apps_cli", "for group in (apps_cli,):\n    root.add_command(group)")},
                 id="loop"),
    pytest.param({"cmds.py": "from apps import apps_cli\nALL = [apps_cli]\n",
                  "main.py": _root("from cmds import ALL", "for group in ALL:\n    root.add_command(group)")},
                 id="list_in_another_file"),
    pytest.param({"main.py": _root("import apps", "for module in (apps,):\n    root.add_command(module.apps_cli)")},
                 id="loop_over_modules"),
    pytest.param({"main.py": _root("from apps import apps_cli", 'def main():\n    a = apps_cli\n    root.add_command(a, "apps")')},
                 id="alias_in_a_function"),
    pytest.param({"main.py": _root("try:\n    from apps import apps_cli\nexcept ImportError:\n    from none import apps_cli",
                                   'root.add_command(apps_cli, "apps")')}, id="imported_from_two_places"),
    pytest.param({"cmds.py": "import apps\nfleet = apps.apps_cli\n",
                  "main.py": _root("from cmds import fleet", 'root.add_command(fleet, "apps")')}, id="renamed_in_another_file"),
    pytest.param({"cmds.py": "import apps\ntry:\n    fleet = apps.apps_cli\nexcept AttributeError:\n    raise\n",
                  "main.py": _root("from cmds import fleet", 'root.add_command(fleet, "apps")')}, id="renamed_under_try"),
    *[pytest.param({"fleet/__init__.py": f"from {source} import {name}\n",
                    "main.py": _root("import fleet", "for module in (fleet,):\n    root.add_command(module.apps_cli)")},
                   id=f"loop_over_packages_{name_id}") for source, name, name_id in (("apps", "apps_cli", "import"), ("apps", "*", "star"))],
    pytest.param({"main.py": _root("from apps import apps_cli", 'attach(root, apps_cli, "apps")')}, id="helper"),
    pytest.param({"cmds.py": "from apps import apps_cli\ndef groups():\n    return [apps_cli]\n",
                  "main.py": _root("from cmds import groups", "for group in groups():\n    root.add_command(group)")},
                 id="returned_from_a_function"),
    pytest.param({"main.py": _root("", 'def register():\n    from apps import apps_cli\n    root.add_command(apps_cli, "apps")')},
                 id="import_in_a_function"),
    pytest.param({"main.py": 'import click\nfrom apps import apps_cli\ncli = click.Group(commands={"apps": apps_cli})\n'},
                 id="commands_argument"),
    pytest.param({"main.py": _root("import apps\nimport typer", 'root.add_command(typer.main.get_command(apps.apps_cli), "apps")')},
                 id="wrapped_in_a_call"),
    pytest.param({"main.py": _root("from apps import apps_cli", 'a = apps_cli\nroot.add_command(a, "apps")')}, id="alias"),
    pytest.param({"pkg/__init__.py": "from apps import *\n",
                  "main.py": _root("from pkg import apps_cli", 'root.add_command(apps_cli, "apps")')}, id="star_import"),
    pytest.param({"libs/a/fleet/__init__.py": "", "libs/a/fleet/cmds.py": "from apps import apps_cli\n",
                  "libs/b/main.py": _root("from fleet.cmds import apps_cli", 'root.add_command(apps_cli, "apps")')},
                 id="module_we_cannot_find"),
])
def test_no_partial_path_when_the_attachment_is_not_followed(tmp_path, wire):
    # Really `cli apps sub up`: `cli sub up` would skip a level, so the name stays as it was.
    _write(tmp_path, {"sub.py": _SUB_PY, "apps.py": """
        import click
        from sub import sub

        @click.group()
        def apps_cli():
            pass

        apps_cli.add_command(sub, "sub")
    """, **wire})
    assert [ep.name for ep in run_analysis(tmp_path).entry_points] == ["cli up"]


_NESTED = """
import click

NAME = "hosting"

@click.group()
def cli():
    pass

{db}
def db():
    pass

@db.group("schema")
def schema():
    pass

@schema.command()
def show():
    pass

{attach}
"""


@pytest.mark.parametrize("db, attach", [
    pytest.param("@click.group()", "def main():\n    cli.add_command(db)", id="in_a_function"),
    pytest.param("@click.group()", "cli.add_command(db, NAME)", id="name_from_a_variable"),
    pytest.param("@click.group()", 'cli.add_command(db, "db")\ncli.add_command(db, NAME)', id="one_of_two_unread"),
    pytest.param("@cli.group(NAME)", "", id="parent_without_a_literal_name"),
    pytest.param('@cli.group("db")', 'cli.add_command(db, "alias")', id="decorated_and_attached"),
    pytest.param("@click.group()", "for group in [db]:\n    cli.add_command(group)", id="in_a_loop"),
    pytest.param('@cli.group("db")\n@tools.group("db")', "", id="two_decorators"),
])
def test_no_partial_path_under_a_group_attached_in_an_unreadable_way(tmp_path, db, attach):
    # `cli schema show` would skip the level we couldn't read.
    _write(tmp_path, {"cli.py": _NESTED.format(db=db, attach=attach), "apps.py": _APPS_PY,
                      "main.py": 'from cli import db\nfrom apps import apps_cli\ndb.add_command(apps_cli, "apps")\n'})
    names = {ep.file: ep.name for ep in run_analysis(tmp_path).entry_points}
    assert names == {"cli.py": "cli show", "apps.py": "cli list"}


def test_typer_app_added_to_an_expression_keeps_its_name(tmp_path):
    _write(tmp_path, {"main.py": """
        import typer

        app = typer.Typer()
        keys = typer.Typer()
        (app or keys).add_typer(keys, name="keys")

        @keys.command()
        def rotate():
            pass
    """})
    assert [ep.name for ep in run_analysis(tmp_path).entry_points] == ["cli rotate"]


@pytest.mark.parametrize("attach", ['cli.add_command(users.app, "users")', "cli.add_command(users.app)",
                                    'cli.add_typer(users.app, name="users")'])
def test_attaching_an_imported_group_leaves_its_siblings_named(tmp_path, attach):
    _write(tmp_path, {"main.py": f"""
        import click
        import users

        @click.group()
        def cli():
            pass

        @cli.group("db")
        def db():
            pass

        @db.command()
        def migrate():
            pass

        {attach}
    """})
    assert [ep.name for ep in run_analysis(tmp_path).entry_points] == ["cli db migrate"]


def test_import_finds_the_neighbouring_file_first(tmp_path):
    _write(tmp_path, {"api/src/commands.py": _APPS_PY, "worker/commands.py": _APPS_PY.replace("list", "up"),
                      "worker/main.py": _root("from commands import apps_cli", 'root.add_command(apps_cli, "jobs")')})
    names = {ep.file: ep.name for ep in run_analysis(tmp_path).entry_points}
    assert names == {"api/src/commands.py": "cli list", "worker/commands.py": "cli jobs up"}


def test_import_inside_a_function_does_not_replace_the_module_level_one(tmp_path):
    lazy = "\ndef lazy():\n    from other import other_cli as apps_cli\n"
    _write(tmp_path, {"apps.py": _APPS_PY, "other.py": _APPS_PY.replace("apps_cli", "other_cli"),
                      "main.py": _root("from apps import apps_cli", 'root.add_command(apps_cli, "apps")') + lazy})
    names = {ep.file: ep.name for ep in run_analysis(tmp_path).entry_points}
    assert names == {"apps.py": "cli apps list", "other.py": "cli list"}


def test_groups_attached_to_each_other_across_files(tmp_path):
    a = "import click\nimport b\n@click.group()\ndef one(): pass\n@one.command()\ndef go(): pass\none.add_command(b.two, 'two')\n"
    _write(tmp_path, {"a.py": a, "b.py": a.replace("import b", "import a").replace("one", "2").replace("b.two", "a.one")
                      .replace("two", "one").replace("2", "two")})
    assert {ep.name for ep in run_analysis(tmp_path).entry_points} == {"cli go"}


def _nest_project(tmp_path, exclude: str):
    _write(tmp_path, {
        "src/main.ts": f"""
            import {{ NestFactory }} from "@nestjs/core";
            import {{ RequestMethod }} from "@nestjs/common";

            async function bootstrap() {{
                const app = await NestFactory.create(AppModule);
                app.setGlobalPrefix("api", {{ exclude: [{exclude}] }});
            }}
        """,
        "src/app.module.ts": "export class AppModule {}\n",
        "src/users.controller.ts": """
            import { Controller, Get } from "@nestjs/common";

            @Controller("users")
            export class UsersController {
                @Get(":id")
                getUser() {
                    return {};
                }

                @Get()
                listUsers() {
                    return [];
                }
            }
        """,
    })
    return sorted(ep.name for ep in run_analysis(tmp_path).entry_points)


def test_nestjs_global_prefix_exclusion_matches_a_route_param(tmp_path):
    # NestJS writes the excluded route as `users/:id`; the entry point is `/users/{id}`.
    paths = _nest_project(tmp_path, '{ path: "users/:id", method: RequestMethod.GET }')
    assert paths == ["GET /api/users", "GET /users/{id}"]


def test_nestjs_global_prefix_with_a_wildcard_exclusion_is_left_unapplied(tmp_path):
    # Wildcard and regex excludes aren't matched, so no route is prefixed rather than guessed.
    paths = _nest_project(tmp_path, '"users/(.*)"')
    assert paths == ["GET /users", "GET /users/{id}"]


def test_many_packages_importing_each_other(tmp_path):
    files = {f"p{i}/__init__.py": f"import p{i + 1}\n" for i in range(1100)}
    files |= {"p1100/__init__.py": "from apps import apps_cli\n", "apps.py": textwrap.dedent(_APPS_PY),
              "main.py": _root("from apps import apps_cli", 'root.add_command(apps_cli, "apps")'), "report.py": "import p0\nprint(p0)\n"}
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    assert [e.name for e in run_analysis(tmp_path).entry_points] == ["cli list"]
