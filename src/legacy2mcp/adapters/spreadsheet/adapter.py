"""Read-only spreadsheet adapter: Excel workbooks (.xlsx/.xlsm) and CSV/TSV files.

Tools:
  * `<id>_describe` -- the exposed sheets, their columns, inferred column
    types and row counts.
  * `<id>_<sheet>_rows` (one per sheet) -- rows as objects, with optional
    column filters (`eq`, `ne`, `contains`, `gt`, `gte`, `lt`, `lte`), a
    column selection and limit/offset paging.

Safety model:
  * Read-only: there is no write tool. Formula cells are read as their last
    cached value and never evaluated; macros in .xlsm files are never run.
  * Exactly one configured file; for Excel, an optional sheet allowlist.
  * Bounded: file size, rows loaded per sheet and rows returned per call are
    all capped, and a cut result says so.
  * The file is re-read when its size or modification time changes, so the
    tools follow edits without a restart.
"""

from __future__ import annotations

import asyncio
import csv
import io
import logging
import threading
from pathlib import Path
from typing import Any

from legacy2mcp.adapters.base import AdapterError, BaseAdapter, ToolDefinition
from legacy2mcp.config import SpreadsheetAdapterSettings
from legacy2mcp.tabular import (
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

logger = logging.getLogger("legacy2mcp.adapters.spreadsheet")


def read_csv(path: Path, settings: SpreadsheetAdapterSettings) -> list[Sheet]:
    try:
        text = path.read_text(encoding=settings.encoding)
    except UnicodeDecodeError as exc:
        raise AdapterError(
            f"'{path.name}' is not valid {settings.encoding} text; set `encoding:` in the config "
            f"(e.g. cp1252 or latin-1)."
        ) from exc
    delimiter = settings.delimiter
    if delimiter is None:
        if path.suffix.lower() == ".tsv":
            delimiter = "\t"
        else:
            try:
                delimiter = csv.Sniffer().sniff(text[:20_000], delimiters=",;\t|").delimiter
            except csv.Error:
                delimiter = ","
    rows: list[list[Any]] = []
    truncated = False
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    try:
        for row in reader:
            rows.append(row)
            if len(rows) > settings.max_rows_loaded + 1:
                truncated = True
                rows.pop()
                break
    except csv.Error as exc:
        raise AdapterError(f"'{path.name}' could not be read as CSV: {exc}") from exc
    start = first_nonempty(rows)
    if start is None:
        return [Sheet(name=path.stem, tool_suffix=slug(path.stem), columns=[], types={}, rows=[],
                      notes=["The file is empty."])]
    return [finish_sheet(path.stem, rows[start], rows[start + 1:], from_text=True, truncated=truncated)]


def read_xlsx(path: Path, settings: SpreadsheetAdapterSettings) -> list[Sheet]:
    try:
        import openpyxl
    except ImportError as exc:  # pragma: no cover - exercised only without the extra
        raise AdapterError(
            "Reading Excel files needs openpyxl: pip install 'legacy2mcp[spreadsheet]'."
        ) from exc
    try:
        # read_only streams rows; data_only gives a formula's cached value, never evaluates it.
        workbook = openpyxl.load_workbook(path, read_only=True, data_only=True)
    except Exception as exc:  # zipfile.BadZipFile, InvalidFileException, KeyError, ...
        raise AdapterError(
            f"'{path.name}' could not be opened as an Excel workbook ({type(exc).__name__}). "
            f"Password-protected and damaged workbooks aren't supported."
        ) from exc
    try:
        available = list(workbook.sheetnames)
        wanted = settings.sheets or available
        missing = [s for s in wanted if s not in available]
        if missing:
            raise AdapterError(
                f"Sheet(s) {', '.join(repr(s) for s in missing)} not found in '{path.name}'. "
                f"It has: {', '.join(repr(s) for s in available)}."
            )
        sheets: list[Sheet] = []
        for name in wanted:
            ws = workbook[name]
            rows: list[list[Any]] = []
            truncated = False
            for row in ws.iter_rows(values_only=True):
                rows.append(list(row))
                if len(rows) > settings.max_rows_loaded + 1:
                    truncated = True
                    rows.pop()
                    break
            start = first_nonempty(rows)
            if start is None:
                sheets.append(Sheet(name=name, tool_suffix=slug(name), columns=[], types={}, rows=[],
                                    notes=["The sheet is empty."]))
                continue
            sheets.append(finish_sheet(name, rows[start], rows[start + 1:], from_text=False, truncated=truncated))
        return sheets
    finally:
        workbook.close()


class SpreadsheetAdapter(BaseAdapter):
    """Read-only access to one Excel workbook or CSV/TSV file."""

    adapter_type = "spreadsheet"

    def __init__(self, adapter_id: str, settings: SpreadsheetAdapterSettings):
        super().__init__(adapter_id, settings.model_dump())
        self.settings = settings
        self._path = Path(settings.path).expanduser()
        self._lock = threading.Lock()
        self._cache_key: tuple[int, int] | None = None
        self._sheets: list[Sheet] = []

    # --- loading -------------------------------------------------------------

    def _load(self) -> list[Sheet]:
        try:
            st = self._path.stat()
        except OSError as exc:
            raise AdapterError(f"Spreadsheet file '{self._path.name}' could not be found or read.") from exc
        if not self._path.is_file():
            raise AdapterError(f"'{self._path.name}' is not a file.")
        if st.st_size > self.settings.max_file_bytes:
            raise AdapterError(
                f"'{self._path.name}' is {st.st_size} bytes, over max_file_bytes ({self.settings.max_file_bytes})."
            )
        key = (st.st_mtime_ns, st.st_size)
        with self._lock:
            if key != self._cache_key:
                if self._path.suffix.lower() in (".csv", ".tsv"):
                    sheets = read_csv(self._path, self.settings)
                else:
                    sheets = read_xlsx(self._path, self.settings)
                assign_tool_suffixes(sheets)
                self._sheets, self._cache_key = sheets, key
            return self._sheets

    def _tool_name(self, sheet: Sheet) -> str:
        return rows_tool_name(self.adapter_id, sheet)

    # --- tools ---------------------------------------------------------------

    def discover_tools(self) -> list[ToolDefinition]:
        sheets = self._load()
        source = self._path.name
        tools = [
            ToolDefinition(
                name=f"{self.adapter_id}_describe",
                description=(
                    f"List the sheets of the spreadsheet '{source}' with their columns, inferred column "
                    f"types and row counts. Call this first to see what can be filtered."
                ),
                input_schema={"type": "object", "properties": {}, "additionalProperties": False},
                metadata={"adapter_type": self.adapter_type, "side_effect": "read", "confidence": "high",
                          "file": source},
            )
        ]
        for sheet in sheets:
            if not sheet.columns:
                continue
            tools.append(
                ToolDefinition(
                    name=self._tool_name(sheet),
                    description=(
                        f"Read rows of sheet '{sheet.name}' in '{source}' ({len(sheet.rows)} rows). "
                        f"Columns: {column_summary(sheet)}. Filter with column/op/value; text comparisons ignore case."
                    ),
                    input_schema=rows_input_schema(sheet, self.settings.max_rows_per_call),
                    metadata={"adapter_type": self.adapter_type, "side_effect": "read", "confidence": "high",
                              "file": source, "sheet": sheet.name},
                )
            )
        return tools

    def _describe(self) -> dict[str, Any]:
        sheets = self._load()
        return {
            "file": self._path.name,
            "sheets": [describe_sheet(s, self._tool_name(s) if s.columns else None) for s in sheets],
        }

    async def invoke(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        if tool_name == f"{self.adapter_id}_describe":
            return await asyncio.to_thread(self._describe)
        sheets = await asyncio.to_thread(self._load)
        for sheet in sheets:
            if sheet.columns and self._tool_name(sheet) == tool_name:
                return await asyncio.to_thread(query_rows, sheet, arguments, self.settings.max_rows_per_call)
        raise AdapterError(f"Unknown tool '{tool_name}' (has the spreadsheet changed since the server started?).")
