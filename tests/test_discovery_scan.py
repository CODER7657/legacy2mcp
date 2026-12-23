from __future__ import annotations

from pathlib import Path

import pytest

from legacy2mcp.discovery.classify import build_config
from legacy2mcp.discovery.scan import scan_repo

FLASK_APP = '''
from flask import Flask

app = Flask(__name__)


@app.get("/orders/<int:order_id>")
def get_order(order_id: int):
    """Fetch one order."""
    return {}


@app.route("/orders", methods=["POST"])
def create_order(total: float):
    return {}
'''

FASTAPI_APP = '''
from fastapi import FastAPI, Depends

app = FastAPI()


@app.get("/items/{item_id}")
def read_item(item_id: int, q: str = None):
    return {}


@app.post("/items")
def create_item(session=Depends(get_session), price: float = 0):
    return {}
'''

FLASK_REQUEST_ARGS_APP = '''
from flask import Flask, request

app = Flask(__name__)


@app.get("/orders")
def list_orders():
    status = request.args.get("status")
    limit = request.args["limit"]
    return {}
'''

SQLALCHEMY_MODEL = '''
import psycopg2
from sqlalchemy import Column, Integer, String
from sqlalchemy.orm import declarative_base

Base = declarative_base()


class Order(Base):
    __tablename__ = "orders"
    id = Column(Integer, primary_key=True)
    status = Column(String)
    customer_email = Column(String)
'''

SOAP_CLIENT = '''
import zeep

client = zeep.Client("https://service.example.com/Legacy?wsdl")
'''


def test_scan_flask_routes(tmp_path):
    (tmp_path / "app.py").write_text(FLASK_APP)
    result = scan_repo(tmp_path)

    by_name = {r.name: r for r in result.routes}
    assert "get_order" in by_name
    get_order = by_name["get_order"]
    assert get_order.method == "GET"
    assert get_order.path == "/orders/{order_id}"
    path_params = [p for p in get_order.params if p.location == "path"]
    assert path_params[0].name == "order_id"
    assert path_params[0].type == "integer"

    assert "create_order" in by_name
    assert by_name["create_order"].method == "POST"
    body_or_query = {p.name: p for p in by_name["create_order"].params}
    assert body_or_query["total"].type == "number"


def test_scan_flask_request_args_params(tmp_path):
    (tmp_path / "app.py").write_text(FLASK_REQUEST_ARGS_APP)
    result = scan_repo(tmp_path)

    by_name = {r.name: r for r in result.routes}
    params = {p.name: p for p in by_name["list_orders"].params}
    assert params["status"].location == "query"
    assert params["status"].required is False
    assert params["limit"].required is True


def test_scan_fastapi_routes(tmp_path):
    (tmp_path / "main.py").write_text(FASTAPI_APP)
    result = scan_repo(tmp_path)

    by_name = {r.name: r for r in result.routes}
    assert by_name["read_item"].path == "/items/{item_id}"
    params = {p.name: p for p in by_name["read_item"].params}
    assert params["item_id"].location == "path"
    assert params["q"].location == "query"

    # Depends(...) params are dependency injection, not client-facing args.
    create_params = {p.name for p in by_name["create_item"].params}
    assert "session" not in create_params
    assert "price" in create_params


def test_scan_sqlalchemy_model(tmp_path):
    (tmp_path / "models.py").write_text(SQLALCHEMY_MODEL)
    result = scan_repo(tmp_path)

    assert result.db is not None
    assert result.db.dialect == "postgres"
    assert len(result.db.tables) == 1
    table = result.db.tables[0]
    assert table.table == "orders"
    assert set(table.columns) == {"id", "status", "customer_email"}


@pytest.mark.parametrize("driver_import", ["import pymysql", "import MySQLdb", "import mysql.connector", "from pymysql import connect"])
def test_scan_takes_the_mysql_dialect_from_a_driver_import(tmp_path, driver_import):
    (tmp_path / "models.py").write_text(SQLALCHEMY_MODEL.replace("import psycopg2", driver_import))
    result = scan_repo(tmp_path)

    assert result.db.dialect == "mysql"
    config, _ = build_config(result)
    assert config["adapters"][0]["config"]["dialect"] == "mysql"


def test_scan_takes_the_sqlite_dialect_from_a_sqlite3_import(tmp_path):
    (tmp_path / "models.py").write_text(SQLALCHEMY_MODEL.replace("import psycopg2", "import sqlite3"))
    result = scan_repo(tmp_path)

    assert result.db.dialect == "sqlite"
    assert result.db.needs_review is False
    config, todos = build_config(result)
    assert config["adapters"][0]["config"]["dialect"] == "sqlite"
    assert not any("defaulted to 'postgres'" in todo for todo in todos)


def test_scan_flags_a_sqlite_dialect_taken_from_a_sqlite3_import(tmp_path):
    # the models may use create_engine("postgresql://...") with no driver import,
    # while a stray `import sqlite3` elsewhere is all the scan sees
    (tmp_path / "models.py").write_text(SQLALCHEMY_MODEL.replace("import psycopg2\n", ""))
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "export.py").write_text("import sqlite3\n")
    result = scan_repo(tmp_path)

    assert result.db.dialect == "sqlite"
    _, todos = build_config(result)
    sqlite_todos = [todo for todo in todos if "set to 'sqlite' from" in todo]
    assert len(sqlite_todos) == 1
    assert str(Path("scripts") / "export.py") in sqlite_todos[0]


@pytest.mark.parametrize("imports", ["import sqlite3\nimport psycopg2", "import psycopg2\nimport sqlite3"])
def test_scan_keeps_a_server_driver_over_sqlite3_in_the_same_file(tmp_path, imports):
    (tmp_path / "models.py").write_text(SQLALCHEMY_MODEL.replace("import psycopg2", imports))
    result = scan_repo(tmp_path)

    assert result.db.dialect == "postgres"
    _, todos = build_config(result)
    assert not any("set to 'sqlite'" in todo for todo in todos)


@pytest.mark.parametrize("cache_file", ["a_cache.py", "z_cache.py"])
def test_scan_keeps_a_server_driver_over_sqlite3_in_another_file(tmp_path, cache_file):
    # sqlite3 is in the standard library: a cache or a test importing it
    # doesn't make it the database the models live in, whichever file is read first
    (tmp_path / "models.py").write_text(SQLALCHEMY_MODEL)
    (tmp_path / cache_file).write_text("import sqlite3\n")

    assert scan_repo(tmp_path).db.dialect == "postgres"


MODELS_WITHOUT_DRIVER = SQLALCHEMY_MODEL.replace("import psycopg2\n", "")


@pytest.mark.parametrize(
    "engine_call, dialect",
    [
        ('create_engine("postgresql://app@db/orders")', "postgres"),
        ('create_engine("postgres://app@db/orders")', "postgres"),
        ('sqlalchemy.create_engine(url="postgresql+psycopg2://app@db/orders")', "postgres"),
        ('create_async_engine("postgresql+asyncpg://app@db/orders")', "postgres"),
        ('create_engine("mssql+pyodbc://app@dsn")', "mssql"),
        ('create_engine("oracle+oracledb://app@db:1521/?service_name=orders")', "oracle"),
        ('create_engine("mysql+pymysql://app@db/orders")', "mysql"),
        ('create_engine("mariadb+mariadbconnector://app@db/orders")', "mysql"),
    ],
)
def test_scan_takes_the_dialect_from_a_create_engine_url(tmp_path, engine_call, dialect):
    # SQLAlchemy imports the driver itself, so the app never does
    (tmp_path / "models.py").write_text(MODELS_WITHOUT_DRIVER)
    (tmp_path / "db.py").write_text(f"engine = {engine_call}\n")
    result = scan_repo(tmp_path)

    assert result.db.dialect == dialect
    assert result.db.needs_review is False
    _, todos = build_config(result)
    assert not any("defaulted to 'postgres'" in todo or "set to 'sqlite'" in todo for todo in todos)


def test_scan_flags_a_sqlite_dialect_taken_from_a_create_engine_url(tmp_path):
    # the app's URL comes from the environment; a seed script's sqlite URL is all
    # the scan can read, so the result is flagged rather than taken as certain
    (tmp_path / "models.py").write_text(MODELS_WITHOUT_DRIVER + 'engine = create_engine(os.environ["DATABASE_URL"])\n')
    (tmp_path / "seed_local.py").write_text('engine = create_engine("sqlite:///local.db")\n')
    result = scan_repo(tmp_path)

    assert result.db.dialect == "sqlite"
    _, todos = build_config(result)
    sqlite_todos = [todo for todo in todos if "set to 'sqlite' from" in todo]
    assert len(sqlite_todos) == 1
    assert "seed_local.py" in sqlite_todos[0]


@pytest.mark.parametrize("engine_file", ["a_db.py", "z_db.py"])
def test_scan_prefers_a_create_engine_url_over_a_driver_import(tmp_path, engine_file):
    (tmp_path / "models.py").write_text(SQLALCHEMY_MODEL)
    (tmp_path / engine_file).write_text('engine = create_engine("mssql+pyodbc://app@dsn")\n')

    assert scan_repo(tmp_path).db.dialect == "mssql"


def test_scan_prefers_a_create_engine_url_over_a_sqlite3_import(tmp_path):
    (tmp_path / "models.py").write_text(MODELS_WITHOUT_DRIVER + 'engine = create_engine("postgresql://app@db/orders")\n')
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "export.py").write_text("import sqlite3\n")
    result = scan_repo(tmp_path)

    assert result.db.dialect == "postgres"
    _, todos = build_config(result)
    assert not any("set to 'sqlite'" in todo for todo in todos)


def test_scan_keeps_a_server_driver_over_a_sqlite_url(tmp_path):
    (tmp_path / "models.py").write_text(SQLALCHEMY_MODEL)
    (tmp_path / "seed_local.py").write_text('engine = create_engine("sqlite:///local.db")\n')

    assert scan_repo(tmp_path).db.dialect == "postgres"


@pytest.mark.parametrize(
    "etl_source",
    ['engine = create_engine("mssql+pyodbc://legacy@dsn")\n', "import pyodbc\n"],
)
def test_scan_flags_two_server_dialects(tmp_path, etl_source):
    # a common legacy layout: the app on Postgres plus an ETL script reading the old system
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "db.py").write_text(MODELS_WITHOUT_DRIVER + 'engine = create_engine("postgresql://app@db/orders")\n')
    (tmp_path / "etl").mkdir()
    (tmp_path / "etl" / "load.py").write_text(etl_source)
    result = scan_repo(tmp_path)

    _, todos = build_config(result)
    both = [todo for todo in todos if "the scan found" in todo]
    assert len(both) == 1
    assert str(Path("app") / "db.py") in both[0] and str(Path("etl") / "load.py") in both[0]
    assert "'mssql'" in both[0] and "'postgres'" in both[0]
    assert f"set to '{result.db.dialect}'" in both[0]


def test_scan_does_not_flag_one_server_dialect_seen_twice(tmp_path):
    (tmp_path / "models.py").write_text(SQLALCHEMY_MODEL)
    (tmp_path / "db.py").write_text('engine = create_engine("postgresql+psycopg2://app@db/orders")\n')
    (tmp_path / "seed_local.py").write_text('engine = create_engine("sqlite:///local.db")\n')

    _, todos = build_config(scan_repo(tmp_path))
    assert not any("the scan found" in todo for todo in todos)


@pytest.mark.parametrize("url", ['os.environ["DATABASE_URL"]', "DATABASE_URL", '"db2://app@db/orders"'])
def test_scan_defaults_to_postgres_for_an_unresolved_engine_url(tmp_path, url):
    (tmp_path / "models.py").write_text(MODELS_WITHOUT_DRIVER + f"engine = create_engine({url})\n")
    result = scan_repo(tmp_path)

    assert result.db.dialect is None
    _, todos = build_config(result)
    assert any("defaulted to 'postgres'" in todo for todo in todos)


def test_scan_soap_client(tmp_path):
    (tmp_path / "client.py").write_text(SOAP_CLIENT)
    result = scan_repo(tmp_path)

    assert result.soap is not None
    assert result.soap.wsdl_url == "https://service.example.com/Legacy?wsdl"


def test_scan_empty_repo_finds_nothing(tmp_path):
    (tmp_path / "util.py").write_text("def add(a, b):\n    return a + b\n")
    result = scan_repo(tmp_path)

    assert result.routes == []
    assert result.soap is None
    assert result.db is None


ADVICE = (
    "If the WSDL requires HTTP Basic authentication, set `auth.type` to `basic`, supply `auth.username` "
    "manually, and set `auth.password_env` to the name of the password environment variable. "
    "Use HTTPS and keep credentials out of `wsdl_url`."
)

REVIEW_TODO = "SOAP target: 'soap_client.py'. Review auth: and allow_write_operations: before running. " + ADVICE

NO_URL_TODO = (
    "Set adapters[0].config.wsdl_url -- a zeep.Client(...) call was found in 'soap_client.py' "
    "but its WSDL URL wasn't a literal string, so it couldn't be read statically."
)


@pytest.mark.parametrize(
    ("import_line", "client_line"),
    [
        pytest.param(
            "from zeep import Client",
            'client = Client("https://example-user:FAKE_PASSWORD@example.test/Service?wsdl")',
            id="user-and-password",
        ),
        pytest.param(
            "from zeep import Client",
            'client = Client("https://example-user@example.test/Service?wsdl")',
            id="username-only",
        ),
        pytest.param(
            "import zeep",
            'client = zeep.Client("https://example-user:FAKE_PASSWORD@example.test/Service?wsdl")',
            id="zeep-client",
        ),
    ],
)
def test_scan_soap_client_omits_wsdl_url_userinfo(tmp_path, import_line, client_line):
    source = tmp_path / "src"
    source.mkdir()
    (source / "soap_client.py").write_text(f"{import_line}\n\n{client_line}\n")
    result = scan_repo(source)

    assert result.soap is not None
    assert result.soap.wsdl_url == "https://example.test/Service?wsdl"
    assert result.soap.file == "soap_client.py"


def test_scan_soap_client_without_a_literal_url_reports_no_url(tmp_path):
    source = tmp_path / "src"
    source.mkdir()
    (source / "soap_client.py").write_text("import zeep\n\nclient = zeep.Client(WSDL_URL)\n")
    result = scan_repo(source)

    assert result.soap is not None
    assert result.soap.wsdl_url is None
    assert result.soap.file == "soap_client.py"

    config, todos = build_config(result)
    assert config["adapters"][0]["config"]["wsdl_url"] == "REPLACE_ME_WSDL_URL"
    assert config["adapters"][0]["config"]["allow_write_operations"] is False
    assert todos == [NO_URL_TODO]


def test_scan_ignores_an_imported_client_call_without_a_literal_url(tmp_path):
    source = tmp_path / "src"
    source.mkdir()
    (source / "soap_client.py").write_text("from zeep import Client\n\nclient = Client(WSDL_URL)\n")
    result = scan_repo(source)

    assert result.soap is None


def test_scan_soap_client_keeps_a_local_wsdl_path_and_gets_the_review_todo(tmp_path):
    source = tmp_path / "src"
    source.mkdir()
    (source / "soap_client.py").write_text('from zeep import Client\n\nclient = Client("./service.wsdl")\n')
    result = scan_repo(source)

    assert result.soap.wsdl_url == "./service.wsdl"
    assert build_config(result)[1] == [REVIEW_TODO]


def test_scan_soap_review_todo_is_the_same_with_and_without_userinfo(tmp_path):
    clean_dir = tmp_path / "clean"
    credentialed_dir = tmp_path / "credentialed"
    clean_dir.mkdir()
    credentialed_dir.mkdir()
    (clean_dir / "soap_client.py").write_text(
        'from zeep import Client\n\nclient = Client("https://example.test/Service?wsdl")\n'
    )
    (credentialed_dir / "soap_client.py").write_text(
        'from zeep import Client\n\nclient = Client("https://example-user:FAKE_PASSWORD@example.test/Service?wsdl")\n'
    )
    clean = build_config(scan_repo(clean_dir))
    credentialed = build_config(scan_repo(credentialed_dir))

    assert credentialed[0]["adapters"][0]["config"]["wsdl_url"] == "https://example.test/Service?wsdl"
    assert clean == credentialed
    assert clean[0]["adapters"][0]["config"] == {
        "wsdl_url": "https://example.test/Service?wsdl",
        "allow_write_operations": False,
    }
    assert clean[1] == [REVIEW_TODO]
