"""Read-only Google Sheets adapter.

Tools:
  * `<id>_describe` -- the exposed spreadsheets and sheets, their columns,
    inferred column types and row counts.
  * `<id>_<name>_<sheet>_rows` (one per sheet) -- rows as objects, with the
    same filters, column selection and paging as the `spreadsheet` adapter
    (both use `legacy2mcp.tabular`).

Safety model:
  * Read-only: there is no write tool, and the access token is requested with
    the `spreadsheets.readonly` scope only, so Google refuses writes too.
  * Only the configured spreadsheets, with an optional sheet allowlist each.
  * Errors name the environment variable that points at the key file, never
    its path or contents, and never repeat what Google answered.
  * Bounded: response size, rows loaded per sheet and rows returned per call
    are all capped, and a cut result says so.

`google-auth` is imported when the first request is made.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any
from urllib.parse import quote

import requests

from legacy2mcp.adapters.base import AdapterError, BaseAdapter, ToolDefinition
from legacy2mcp.config import GoogleSheetsAdapterSettings, GoogleSpreadsheetSettings
from legacy2mcp.tabular import (
    MAX_TOOL_NAME,
    Sheet,
    assign_tool_suffixes,
    column_summary,
    describe_sheet,
    finish_sheet,
    first_nonempty,
    query_rows,
    rows_input_schema,
    rows_tool_name,
    slug,
)

API_URL = "https://sheets.googleapis.com/v4/spreadsheets"
SCOPES = ("https://www.googleapis.com/auth/spreadsheets.readonly",)


class _ResponseTooLarge(AdapterError):
    pass


@dataclass(frozen=True)
class _Spreadsheet:
    """What Google says about a spreadsheet, before any cells are read."""

    title: str
    grid_rows: dict[str, int]  # sheet title -> rows in its grid, blank ones included


class GoogleSheetsAdapter(BaseAdapter):
    """Read-only access to an explicit list of Google Sheets spreadsheets."""

    adapter_type = "google_sheets"

    def __init__(self, adapter_id: str, settings: GoogleSheetsAdapterSettings):
        super().__init__(adapter_id, settings.model_dump())
        self.settings = settings
        # Held while reading from Google, so parallel calls share one read instead of each using quota.
        self._lock = threading.RLock()
        self._session: requests.Session | None = None
        self._cache: dict[tuple[str, ...], tuple[float, Any]] = {}
        self._tools: dict[str, tuple[GoogleSpreadsheetSettings, str]] = {}

    # --- talking to Google -----------------------------------------------------

    def _open_session(self) -> requests.Session:
        try:
            from google.auth.transport.requests import AuthorizedSession
            from google.oauth2 import service_account
        except ImportError as exc:  # pragma: no cover - exercised only without the extra
            raise AdapterError(
                "Reading Google Sheets needs google-auth: pip install 'legacy2mcp[google-sheets]'."
            ) from exc
        try:
            path = self.settings.resolve_credentials_path()
        except ValueError as exc:
            raise AdapterError(str(exc)) from exc
        try:
            credentials = service_account.Credentials.from_service_account_file(path, scopes=list(SCOPES))
        except Exception:
            # `from None`: the original error can quote the path or parts of the key.
            raise AdapterError(
                f"The file named by environment variable '{self.settings.credentials_env}' could not be loaded "
                f"as a Google service-account key (JSON)."
            ) from None
        return AuthorizedSession(credentials)

    def _get(self, entry: GoogleSpreadsheetSettings, path: str, params: dict[str, str]) -> dict[str, Any]:
        with self._lock:
            if self._session is None:
                self._session = self._open_session()
            session = self._session
        from google.auth.exceptions import GoogleAuthError, TransportError

        body = bytearray()
        try:
            with session.get(
                f"{API_URL}/{entry.spreadsheet_id}{path}",
                params=params,
                timeout=self.settings.timeout_seconds,
                stream=True,
                allow_redirects=False,
            ) as response:
                if response.status_code != 200:
                    raise self._http_error(entry, response.status_code)
                for chunk in response.iter_content(chunk_size=64 * 1024):
                    body.extend(chunk)
                    if len(body) > self.settings.max_response_bytes:
                        raise _ResponseTooLarge(
                            f"A sheet in spreadsheet '{entry.name}' is over max_response_bytes "
                            f"({self.settings.max_response_bytes}). Lower max_rows_loaded, or leave the sheet out."
                        )
        except (TransportError, requests.RequestException) as exc:
            raise AdapterError(
                f"Could not reach Google to read spreadsheet '{entry.name}' ({type(exc).__name__})."
            ) from exc
        except GoogleAuthError:
            raise AdapterError(
                f"Google did not accept the service-account key named by environment variable "
                f"'{self.settings.credentials_env}'. Check that the key hasn't been deleted or disabled."
            ) from None
        try:
            data = json.loads(body)
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise AdapterError(f"Google's answer for spreadsheet '{entry.name}' was not the expected JSON.")
        return data

    def _http_error(self, entry: GoogleSpreadsheetSettings, status: int) -> AdapterError:
        if status == 429:
            hint = (
                "the Sheets API read quota is used up. Try again in a minute, or raise cache_seconds "
                "so fewer calls reach Google"
            )
        elif status in (401, 403):
            hint = (
                "access was refused. Share the spreadsheet with the service account's email address (Viewer is "
                "enough), and check that the Google Sheets API is enabled in its Google Cloud project"
            )
        elif status == 404:
            hint = "there is no spreadsheet with this spreadsheet_id"
        elif status == 400:
            hint = (
                "the request was refused. An Excel file opened in Google Drive has to be saved as a Google "
                "Sheet first (File > Save as Google Sheets)"
            )
        else:
            hint = "Google Sheets is not available right now"
        return AdapterError(f"Could not read spreadsheet '{entry.name}': {hint} (HTTP {status}).")

    # --- loading -------------------------------------------------------------

    def _cached(self, key: tuple[str, ...], read: Callable[[], Any]) -> Any:
        with self._lock:
            hit = self._cache.get(key)
            if hit is not None and time.monotonic() - hit[0] < self.settings.cache_seconds:
                return hit[1]
            value = read()
            if self.settings.cache_seconds > 0:
                self._cache[key] = (time.monotonic(), value)
            return value

    def _spreadsheet(self, entry: GoogleSpreadsheetSettings) -> _Spreadsheet:
        def read() -> _Spreadsheet:
            data = self._get(entry, "", {
                "fields": "properties.title,sheets.properties(title,sheetType,gridProperties.rowCount)",
            })
            grid_rows = {}
            for sheet in data.get("sheets", []):
                props = sheet.get("properties", {})
                if props.get("sheetType", "GRID") == "GRID":  # a chart on its own tab has no cells
                    grid_rows[props["title"]] = props.get("gridProperties", {}).get("rowCount", 0)
            return _Spreadsheet(data.get("properties", {}).get("title", ""), grid_rows)

        return self._cached((entry.name,), read)

    def _values(self, entry: GoogleSpreadsheetSettings, title: str, first: int, last: int) -> list[list[Any]]:
        # Quoted, because a sheet called Q1 is otherwise read as the cell Q1.
        quoted = "'" + title.replace("'", "''") + "'"
        data = self._get(entry, f"/values/{quote(f'{quoted}!{first}:{last}', safe='')}", {
            "majorDimension": "ROWS",
            "valueRenderOption": "UNFORMATTED_VALUE",
            "dateTimeRenderOption": "FORMATTED_STRING",
        })
        return data.get("values", [])

    def _sheet(self, entry: GoogleSpreadsheetSettings, title: str, grid_rows: int) -> Sheet:
        def read() -> Sheet:
            keep = self.settings.max_rows_loaded + 1  # the header, too
            last = min(grid_rows, keep + 1)
            rows = self._values(entry, title, 1, last) if last else []
            truncated = len(rows) > keep
            if not truncated and grid_rows > last:
                # Google leaves out blank rows at the end of a range, so a blank row at
                # the cut doesn't prove that nothing follows it.
                try:
                    truncated = bool(self._values(entry, title, last + 1, grid_rows))
                except _ResponseTooLarge:
                    truncated = True
            rows = rows[:keep]
            start = first_nonempty(rows)
            if start is None:
                note = (
                    "No header was found within max_rows_loaded." if truncated else "The sheet is empty."
                )
                return Sheet(name=title, tool_suffix=slug(title), columns=[], types={}, rows=[], notes=[note])
            return finish_sheet(title, rows[start], rows[start + 1:], from_text=False, truncated=truncated)

        return self._cached((entry.name, title), read)

    def _exposed(self, entry: GoogleSpreadsheetSettings, *, at_start: bool = False) -> list[Sheet]:
        spreadsheet = self._spreadsheet(entry)
        missing = [t for t in entry.sheets if t not in spreadsheet.grid_rows]
        if missing:
            message = f"Sheet(s) {', '.join(map(repr, missing))} not found in spreadsheet '{entry.name}'."
            if at_start:  # helps whoever wrote the config; a caller must not learn of sheets left out of it
                message += f" It has: {', '.join(map(repr, spreadsheet.grid_rows))}."
            raise AdapterError(message)
        return [self._sheet(entry, t, spreadsheet.grid_rows[t]) for t in entry.sheets or spreadsheet.grid_rows]

    # --- tools ---------------------------------------------------------------

    def discover_tools(self) -> list[ToolDefinition]:
        names = ", ".join(f"'{e.name}'" for e in self.settings.spreadsheets)
        tools = [
            ToolDefinition(
                name=f"{self.adapter_id}_describe",
                description=(
                    f"List the sheets of the Google Sheets spreadsheet(s) {names} with their columns, inferred "
                    f"column types and row counts. Call this first to see what can be filtered."
                ),
                input_schema={"type": "object", "properties": {}, "additionalProperties": False},
                metadata={"adapter_type": self.adapter_type, "side_effect": "read", "confidence": "high"},
            )
        ]
        found: dict[str, tuple[GoogleSpreadsheetSettings, str]] = {}
        for entry in self.settings.spreadsheets:
            prefix = f"{self.adapter_id}_{entry.name}"
            # Copies: the cached sheets keep their own suffix, so discovering twice gives the same names.
            sheets = [replace(s) for s in self._exposed(entry, at_start=True)]
            room = MAX_TOOL_NAME - len(f"{prefix}__rows")
            for sheet in sheets:
                if len(sheet.tool_suffix) > room:  # shorten first, so `_2` isn't what gets cut off
                    sheet.tool_suffix = sheet.tool_suffix[:max(room - 3, 1)]
            assign_tool_suffixes(sheets)
            for sheet in sheets:
                if not sheet.columns:
                    continue
                name = rows_tool_name(prefix, sheet)
                if name in found:
                    other, title = found[name]
                    raise AdapterError(
                        f"Sheet '{title}' of spreadsheet '{other.name}' and sheet '{sheet.name}' of spreadsheet "
                        f"'{entry.name}' would both become the tool '{name}'. Give one of the spreadsheets "
                        f"another `name`."
                    )
                found[name] = (entry, sheet.name)
                tools.append(
                    ToolDefinition(
                        name=name,
                        description=(
                            f"Read rows of sheet '{sheet.name}' in the Google Sheets spreadsheet '{entry.name}' "
                            f"({len(sheet.rows)} rows). Columns: {column_summary(sheet)}. "
                            f"Filter with column/op/value; text comparisons ignore case."
                        ),
                        input_schema=rows_input_schema(sheet, self.settings.max_rows_per_call),
                        metadata={"adapter_type": self.adapter_type, "side_effect": "read", "confidence": "high",
                                  "spreadsheet": entry.name, "sheet": sheet.name},
                    )
                )
        self._tools = found
        return tools

    def _describe(self) -> dict[str, Any]:
        tool_of = {(entry.name, title): tool for tool, (entry, title) in self._tools.items()}
        spreadsheets = []
        for entry in self.settings.spreadsheets:
            sheets = []
            for sheet in self._exposed(entry):
                tool = tool_of.get((entry.name, sheet.name))
                described = describe_sheet(sheet, tool)
                if sheet.columns and tool is None:
                    described["notes"] = [*sheet.notes, "New since the server started; restart it to get a rows tool."]
                sheets.append(described)
            spreadsheets.append({"name": entry.name, "title": self._spreadsheet(entry).title, "sheets": sheets})
        return {"spreadsheets": spreadsheets}

    def _rows(self, entry: GoogleSpreadsheetSettings, title: str, arguments: dict[str, Any]) -> dict[str, Any]:
        grid_rows = self._spreadsheet(entry).grid_rows.get(title)
        if grid_rows is None:
            raise AdapterError(
                f"Sheet '{title}' is no longer in spreadsheet '{entry.name}'. If it was renamed, restart the server."
            )
        sheet = self._sheet(entry, title, grid_rows)
        return {"spreadsheet": entry.name, **query_rows(sheet, arguments, self.settings.max_rows_per_call)}

    async def invoke(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        if tool_name == f"{self.adapter_id}_describe":
            return await asyncio.to_thread(self._describe)
        if tool_name not in self._tools:
            raise AdapterError(f"Unknown tool '{tool_name}'.")
        entry, title = self._tools[tool_name]
        return await asyncio.to_thread(self._rows, entry, title, arguments)

    def close(self) -> None:
        with self._lock:
            if self._session is not None:
                self._session.close()
                self._session = None
