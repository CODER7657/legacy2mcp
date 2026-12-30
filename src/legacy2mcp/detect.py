"""Work out what `legacy2mcp init <target>` was pointed at.

`detect(target)` returns a `Detection` naming one of the source kinds
`init` already handles, with a one-line reason a person can check. It
never generates anything itself: the CLI passes the result to the same
code the explicit flags (`--wsdl-url`, `--rest-url`, ...) use, so
auto-detection changes which path is taken, not what that path produces.

What it looks at, in order:

1. The name of an environment variable holding a connection string:
   the value's scheme picks the database dialect (or MongoDB). The value
   itself is never printed or stored.
2. A path on disk: a folder is scanned as source code; a file is
   recognised by its extension and content (WSDL, OpenAPI/Swagger,
   Postman collection, HAR capture, contract.yaml/.html, saved HTML,
   Excel/CSV spreadsheet).
3. A git repo URL (github.com, gitlab.com, bitbucket.org, `.git`, `git@`).
4. A Google Sheets URL, recognised by its address alone; nothing is fetched.
5. Any other http(s) URL, probed with plain GETs (10 s timeout, size-capped):
   `?wsdl` in the URL; the page itself being a WSDL or an OpenAPI spec;
   `<url>?wsdl`; the usual OpenAPI paths; and finally, if the URL served
   a page, a website crawl.

A raw connection string (`postgres://user:pw@...`) given as the target is
refused: secrets belong in an environment variable, not shell history.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from legacy2mcp._url_userinfo import strip_url_userinfo

MAX_PROBE_BYTES = 5 * 1024 * 1024
PROBE_TIMEOUT = 10.0

# Kept in step with discovery/openapi.py's _CANDIDATE_PATHS.
OPENAPI_PATHS = ("/openapi.json", "/swagger.json", "/v1/openapi.json", "/api/openapi.json", "/api-docs", "/v3/api-docs")

_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SCP_GIT = re.compile(r"^[\w.-]+@[\w.-]+:[\w./~-]+$")
_GOOGLE_SHEET_PATH = re.compile(r"/spreadsheets/(?:u/\d+/)?d/(e/)?([A-Za-z0-9_-]+)(?:/|$)")
_GIT_HOSTS = {"github.com", "www.github.com", "gitlab.com", "bitbucket.org"}

# Connection-string scheme -> init kind/dialect. Order matters for prefixes.
_DSN_SCHEMES: tuple[tuple[str, str], ...] = (
    ("mongodb+srv", "mongodb"),
    ("mongodb", "mongodb"),
    ("postgresql", "postgres"),
    ("postgres", "postgres"),
    ("mysql", "mysql"),
    ("mariadb", "mysql"),
    ("mssql", "mssql"),
    ("sqlserver", "mssql"),
    ("oracle", "oracle"),
    ("sqlite", "sqlite"),
    ("db2", "db2"),
    ("ibm_db", "db2"),
    ("teradata", "teradata"),
    ("firebird", "firebird"),
    ("sybase", "sybase"),
    ("informix", "informix"),
)
_SECRET_SCHEMES = {s for s, _ in _DSN_SCHEMES} | {"amqp", "amqps", "redis", "rediss", "ldap", "ldaps", "sftp", "ftp"}


class DetectError(Exception):
    """The target couldn't be identified; the message says what to try instead."""


@dataclass
class Detection:
    kind: str  # one of the kinds cli._cmd_init handles
    value: str  # what that kind takes: URL, path, dialect name or env var name
    reason: str  # one line, safe to print (no secrets)
    label: str  # short technology name for the "Detected:" line
    db_dsn_env: str | None = None
    spec: dict[str, Any] | None = field(default=None, repr=False)  # an OpenAPI spec already fetched


@dataclass
class Response:
    status: int
    content_type: str
    body: bytes


Fetch = Callable[[str], "Response | None"]


def http_fetch(url: str) -> Response | None:
    """One GET, redirects followed, body capped at MAX_PROBE_BYTES. None on
    any network error. Only used for probing: nothing but a plain GET is sent."""
    import requests

    try:
        with requests.get(url, timeout=PROBE_TIMEOUT, stream=True, headers={"User-Agent": "legacy2mcp-detect"}) as r:
            body = bytearray()
            for chunk in r.iter_content(chunk_size=64 * 1024):
                body.extend(chunk)
                if len(body) > MAX_PROBE_BYTES:
                    break
            return Response(r.status_code, r.headers.get("Content-Type", ""), bytes(body[:MAX_PROBE_BYTES]))
    except requests.exceptions.RequestException:
        return None


# --- content sniffing -------------------------------------------------------


def looks_like_wsdl(body: bytes) -> bool:
    head = body[:200_000].decode("utf-8", errors="ignore")
    if "<" not in head:
        return False
    return bool(
        re.search(r"<(?:\w+:)?definitions\b", head) and "schemas.xmlsoap.org/wsdl" in head
        or re.search(r"<(?:\w+:)?description\b", head) and "www.w3.org/ns/wsdl" in head
    )


def openapi_spec(body: bytes | str) -> dict[str, Any] | None:
    """The parsed spec if `body` is an OpenAPI 3 / Swagger 2 document, else None."""
    import yaml

    text = body.decode("utf-8", errors="ignore") if isinstance(body, bytes) else body
    if "openapi" not in text[:5000] and "swagger" not in text[:5000]:
        return None
    try:
        spec = yaml.safe_load(text)
    except yaml.YAMLError:
        return None
    if isinstance(spec, dict) and (spec.get("openapi") or spec.get("swagger")) and isinstance(spec.get("paths"), dict):
        return spec
    return None


def looks_like_html(content_type: str, body: bytes) -> bool:
    if "html" in content_type.lower():
        return True
    head = body[:2000].lstrip().lower()
    return head.startswith((b"<!doctype html", b"<html")) or b"<body" in head


# --- the detector -----------------------------------------------------------


def detect(target: str, fetch: Fetch = http_fetch, environ: dict[str, str] | None = None) -> Detection:
    target = target.strip()
    if not target:
        raise DetectError("Nothing to detect: pass a URL, a path, or the name of an env var holding a connection string.")
    env = os.environ if environ is None else environ

    scheme = urlsplit(target).scheme.lower()
    if scheme in _SECRET_SCHEMES or scheme.split("+")[0] in _SECRET_SCHEMES:
        raise DetectError(
            "That looks like a connection string. Don't put it on the command line (it ends up in shell "
            "history and process listings): store it in an environment variable, e.g. "
            "`export LEGACY_DB_URL=...`, and run `legacy2mcp init LEGACY_DB_URL`."
        )

    if _ENV_NAME.match(target) and target in env and not Path(target).exists():
        return _from_env(target, env[target])

    path = Path(target).expanduser()
    if path.exists():
        return _from_path(path)

    if _SCP_GIT.match(target) or _is_git_url(target):
        return Detection("github_url", target, "it's a git repository URL; it will be cloned and scanned", "Source code repo")

    if scheme in {"http", "https"}:
        return _google_sheet(target) or _from_url(target, fetch)

    if _ENV_NAME.match(target):
        raise DetectError(
            f"'{target}' isn't a file, a folder or a URL, and no environment variable by that name is set. "
            f"If it should hold a connection string, export it first."
        )
    raise DetectError(
        f"Couldn't tell what '{target}' is: it isn't an existing file or folder, an http(s) URL, a git repo URL, "
        f"or the name of a set environment variable."
    )


def _from_env(name: str, value: str) -> Detection:
    value = value.strip()
    scheme = urlsplit(value).scheme.lower() if "://" in value or value.lower().startswith("sqlite:") else ""
    base = scheme.split("+")[0]
    for prefix, kind in _DSN_SCHEMES:
        if scheme == prefix or base == prefix:
            if kind == "mongodb":
                return Detection("mongodb", name, f"${name} holds a {prefix}:// connection string", "MongoDB database")
            return Detection(
                "db", kind, f"${name} holds a {prefix}:// connection string", f"{kind} database", db_dsn_env=name
            )
    low = value.lower()
    if "driver=" in low and "sql server" in low:
        return Detection("db", "mssql", f"${name} holds an ODBC connection string for SQL Server", "mssql database", db_dsn_env=name)
    if low.endswith((".sqlite", ".sqlite3", ".db")):
        return Detection("db", "sqlite", f"${name} points at a SQLite file", "sqlite database", db_dsn_env=name)
    raise DetectError(
        f"${name} is set, but its value isn't a connection string this can recognise "
        f"(expected a scheme such as postgresql://, mysql://, mssql://, oracle://, sqlite:, db2://, mongodb://). "
        f"Use --db-dialect <dialect> --db-dsn-env {name} to say which database it is."
    )


def _from_path(path: Path) -> Detection:
    shown = str(path)
    if path.is_dir():
        return Detection("local_path", shown, "it's a folder; its source code will be scanned", "Source code folder")
    suffix = path.suffix.lower()
    try:
        raw = path.read_bytes()[:MAX_PROBE_BYTES]
    except OSError as exc:
        raise DetectError(f"Couldn't read '{shown}': {exc}") from exc
    text = raw.decode("utf-8", errors="ignore")

    if suffix == ".wsdl" or looks_like_wsdl(raw):
        return Detection("wsdl", str(path.resolve()), "the file is a WSDL document", "SOAP service (WSDL file)")

    if suffix in (".html", ".htm"):
        from legacy2mcp.discovery.contract import _HTML_CONTRACT_RE

        if _HTML_CONTRACT_RE.search(text):
            return Detection("from_contract", shown, "it's a contract.html written by `legacy2mcp discover`", "Reviewed contract")
        return Detection("html_file", shown, "it's a saved HTML page; its forms and content will be read", "Saved web page")

    if suffix in (".xlsx", ".xlsm", ".csv", ".tsv"):
        kind = "Excel workbook" if suffix in (".xlsx", ".xlsm") else "CSV file"
        what = "each sheet becomes" if suffix in (".xlsx", ".xlsm") else "it becomes"
        return Detection("spreadsheet", str(path.resolve()), f"{what} a read-only rows tool", f"Spreadsheet ({kind})")
    if suffix == ".xls":
        raise DetectError(f"'{shown}' is an old binary .xls workbook; save it as .xlsx or .csv first.")

    if suffix == ".har":
        return Detection("har", shown, "it's a HAR capture of browser traffic", "Recorded HTTP traffic (HAR)")

    data: Any = None
    if suffix in (".json", ".yaml", ".yml", "") or text.lstrip()[:1] in ("{", "["):
        try:
            data = json.loads(text)
        except ValueError:
            import yaml

            try:
                data = yaml.safe_load(text)
            except yaml.YAMLError:
                data = None

    if isinstance(data, dict):
        if isinstance(data.get("log"), dict) and isinstance(data["log"].get("entries"), list):
            return Detection("har", shown, "it's a HAR capture of browser traffic", "Recorded HTTP traffic (HAR)")
        info = data.get("info")
        if isinstance(data.get("item"), list) and isinstance(info, dict) and (
            "_postman_id" in info or "postman" in str(info.get("schema", "")).lower()
        ):
            return Detection("postman", shown, "it's a Postman collection", "Postman collection")
        if (data.get("openapi") or data.get("swagger")) and isinstance(data.get("paths"), dict):
            version = data.get("openapi") or data.get("swagger")
            return Detection("openapi_file", shown, f"it's an OpenAPI/Swagger {version} spec", "REST API (OpenAPI file)")
        if isinstance(data.get("operations"), list) and "source_label" in data:
            return Detection("from_contract", shown, "it's a contract.yaml written by `legacy2mcp discover`", "Reviewed contract")

    raise DetectError(
        f"'{shown}' is a file, but not one this recognises (WSDL, OpenAPI/Swagger, Postman collection, "
        f"HAR, contract.yaml, a saved HTML page, or an Excel/CSV spreadsheet). Point at the folder it lives in to scan the source instead."
    )


def _is_git_url(url: str) -> bool:
    parts = urlsplit(url)
    if parts.scheme not in {"https", "http", "ssh"} or not parts.hostname:
        return False
    if parts.path.endswith(".git"):
        return True
    segments = [s for s in parts.path.split("/") if s]
    # github.com/<owner>/<repo>, optionally /tree/<branch>... -- not github.com itself or a profile page.
    return parts.hostname.lower() in _GIT_HOSTS and len(segments) >= 2


def _google_sheet(url: str) -> Detection | None:
    parts = urlsplit(url)
    match = _GOOGLE_SHEET_PATH.match(parts.path) if (parts.hostname or "").lower() == "docs.google.com" else None
    if match is None:
        return None
    if match.group(1):  # /d/e/<id>/pubhtml: "Publish to web" links carry another id, which the API doesn't know
        raise DetectError(
            "That's a \"Publish to web\" link, which doesn't contain the spreadsheet's ID. Open the spreadsheet "
            "itself and use the URL from the address bar (https://docs.google.com/spreadsheets/d/<id>/edit)."
        )
    return Detection(
        "google_sheets", match.group(2), "the URL is a Google Sheets spreadsheet; each sheet becomes a read-only rows tool",
        "Google Sheets",
    )


def _with_query(url: str, query: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))


def _from_url(url: str, fetch: Fetch) -> Detection:
    shown = strip_url_userinfo(url)
    parts = urlsplit(url)
    if parts.query.lower().split("&")[0] in ("wsdl", "singlewsdl") or parts.path.lower().endswith(".wsdl"):
        return Detection("wsdl", url, "the URL points at a WSDL", "SOAP service")

    first = fetch(url)
    if first is not None and 200 <= first.status < 300:
        if looks_like_wsdl(first.body):
            return Detection("wsdl", url, f"{shown} returned a WSDL document", "SOAP service")
        spec = openapi_spec(first.body)
        if spec is not None:
            return Detection("openapi_url", url, f"{shown} returned an OpenAPI/Swagger spec", "REST API (OpenAPI)", spec=spec)

    wsdl_url = _with_query(url, "wsdl")
    probe = fetch(wsdl_url)
    if probe is not None and 200 <= probe.status < 300 and looks_like_wsdl(probe.body):
        return Detection("wsdl", wsdl_url, f"{strip_url_userinfo(wsdl_url)} returned a WSDL document", "SOAP service")

    base = urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), "", ""))
    for suffix in OPENAPI_PATHS:
        probe = fetch(base + suffix)
        if probe is not None and probe.status == 200 and openapi_spec(probe.body) is not None:
            return Detection("rest", base, f"an OpenAPI/Swagger spec was found at {strip_url_userinfo(base + suffix)}", "REST API")

    if first is not None and 200 <= first.status < 300 and looks_like_html(first.content_type, first.body):
        return Detection(
            "webpage",
            url,
            f"{shown} serves web pages but no WSDL or OpenAPI spec was found; the site will be crawled "
            f"(every tool lands as low confidence / needs review)",
            "Website (no API docs)",
        )

    if first is None:
        raise DetectError(f"Couldn't reach {shown}. Check the URL and your network, or pass the source explicitly (e.g. --wsdl-url).")
    raise DetectError(
        f"{shown} answered (HTTP {first.status}) but isn't a WSDL, an OpenAPI spec or a web page, and no "
        f"?wsdl or OpenAPI spec was found next to it. Pass the source explicitly (--wsdl-url / --rest-url / --webpage-url)."
    )


def spec_base_url(spec: dict[str, Any], spec_url: str) -> str:
    """The API's base URL for a spec fetched from `spec_url`: its first
    `servers` entry (OpenAPI 3) or host + basePath (Swagger 2), resolved
    against the spec's own URL; the spec URL's origin if it names none."""
    from urllib.parse import urljoin

    servers = spec.get("servers")
    if isinstance(servers, list) and servers and isinstance(servers[0], dict) and servers[0].get("url"):
        return urljoin(spec_url, str(servers[0]["url"])).rstrip("/")
    parts = urlsplit(spec_url)
    if spec.get("swagger"):
        host = spec.get("host") or parts.netloc
        schemes = spec.get("schemes") or [parts.scheme]
        return f"{schemes[0]}://{host}{spec.get('basePath', '')}".rstrip("/")
    return f"{parts.scheme}://{parts.netloc}"
