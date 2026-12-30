"""Sheets as read-only tools: the part that adapters serving tables share.

An adapter reads its source into plain lists of cells. This module does the rest,
so every such adapter behaves the same: it names and types the columns, builds the
rows tool's name and input schema, and applies filters, column selection and paging.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time
from typing import Any

from legacy2mcp.adapters.base import AdapterError

FILTER_OPS = ("eq", "ne", "contains", "gt", "gte", "lt", "lte")
MAX_TOOL_NAME = 64
_BOOL_WORDS = {"true": True, "false": False, "yes": True, "no": False}
_INT_RE = re.compile(r"^[+-]?\d+$")
_NUM_RE = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?)?$")


@dataclass
class Sheet:
    name: str
    tool_suffix: str
    columns: list[str]
    types: dict[str, str]
    rows: list[dict[str, Any]]
    truncated: bool = False
    notes: list[str] = field(default_factory=list)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_") or "sheet"


def header_names(raw: list[Any]) -> list[str]:
    """Header cells as unique, non-empty column names: blanks become `column_N`,
    a repeated name gets `_2`, `_3`, ..."""
    names: list[str] = []
    used: set[str] = set()
    for i, cell in enumerate(raw, start=1):
        name = str(cell).strip() if cell is not None else ""
        name = name or f"column_{i}"
        candidate, n = name, 2
        while candidate in used:
            candidate, n = f"{name}_{n}", n + 1
        used.add(candidate)
        names.append(candidate)
    return names


def cell_value(value: Any) -> Any:
    """An Excel cell as a JSON value: dates as ISO strings, whole floats as ints."""
    if isinstance(value, datetime):
        return value.isoformat(sep="T") if (value.hour or value.minute or value.second) else value.date().isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer() and abs(value) < 2**53:
        return int(value)
    if isinstance(value, str):
        value = value.strip()
        return value if value else None
    return value


def text_type(text: str) -> str:
    low = text.lower()
    if low in _BOOL_WORDS:
        return "boolean"
    if _INT_RE.match(text):
        return "integer"
    if _NUM_RE.match(text):
        return "number"
    if _DATE_RE.match(text):
        return "date"
    return "string"


def value_type(value: Any) -> str:
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "date" if _DATE_RE.match(value) else "string"
    return "string"


def column_type(kinds: set[str]) -> str:
    if not kinds:
        return "string"
    if len(kinds) == 1:
        return next(iter(kinds))
    if kinds <= {"integer", "number"}:
        return "number"
    return "string"


def convert_text(text: str, kind: str) -> Any:
    """A CSV cell typed by its column's inferred type."""
    if kind == "boolean":
        return _BOOL_WORDS[text.lower()]
    if kind == "integer":
        return int(text)
    if kind == "number":
        number = float(text)
        return int(number) if number.is_integer() and _INT_RE.match(text) else number
    return text


def finish_sheet(name: str, header: list[Any], body: list[list[Any]], from_text: bool, truncated: bool) -> Sheet:
    columns = header_names(header)
    width = len(columns)
    kinds: dict[str, set[str]] = {c: set() for c in columns}
    cleaned: list[list[Any]] = []
    notes: list[str] = []
    extra_cells = 0
    for raw in body:
        values = [cell_value(v) if not from_text else ((v.strip() or None) if isinstance(v, str) else v) for v in raw]
        if all(v is None for v in values):
            continue
        if len(values) > width:
            if any(v is not None for v in values[width:]):
                extra_cells += 1
            values = values[:width]
        values += [None] * (width - len(values))
        for col, v in zip(columns, values):
            if v is not None:
                kinds[col].add(text_type(v) if from_text else value_type(v))
        cleaned.append(values)
    types = {c: column_type(kinds[c]) for c in columns}
    rows: list[dict[str, Any]] = []
    for values in cleaned:
        row = {}
        for col, v in zip(columns, values):
            if from_text and v is not None:
                v = convert_text(v, types[col])
            row[col] = v
        rows.append(row)
    if extra_cells:
        notes.append(f"{extra_cells} row(s) had cells past the last header column; those cells were left out.")
    if truncated:
        notes.append("The sheet has more rows than max_rows_loaded; only the first rows are served.")
    return Sheet(name=name, tool_suffix=slug(name), columns=columns, types=types, rows=rows,
                 truncated=truncated, notes=notes)


def first_nonempty(rows: list[list[Any]]) -> int | None:
    for i, row in enumerate(rows):
        if any(v is not None and str(v).strip() != "" for v in row):
            return i
    return None


def matches(value: Any, op: str, wanted: Any) -> bool:
    if op == "contains":
        return value is not None and str(wanted).casefold() in str(value).casefold()
    if value is None:  # an empty cell equals only null / ""; it is never greater or smaller
        empty = wanted is None or wanted == ""
        return empty if op == "eq" else (not empty if op == "ne" else False)
    if isinstance(value, str) and isinstance(wanted, str):
        a, b = value.casefold(), wanted.casefold()
    elif isinstance(value, bool) or isinstance(wanted, bool):
        a = value
        b = _BOOL_WORDS.get(wanted.lower(), wanted) if isinstance(wanted, str) else wanted
    elif isinstance(value, (int, float)):
        try:
            a, b = value, float(wanted)
        except (TypeError, ValueError):
            a, b = str(value), str(wanted)
    else:
        a, b = str(value), str(wanted)
    try:
        if op == "eq":
            return a == b
        if op == "ne":
            return a != b
        if op == "gt":
            return a > b
        if op == "gte":
            return a >= b
        if op == "lt":
            return a < b
        if op == "lte":
            return a <= b
    except TypeError:
        return False
    return False


def assign_tool_suffixes(sheets: list[Sheet]) -> None:
    """Give clashing sheet names `_2`, `_3`, ... in sheet order."""
    used: set[str] = set()
    for sheet in sheets:
        base, n = sheet.tool_suffix, 1
        while sheet.tool_suffix in used:
            n += 1
            sheet.tool_suffix = f"{base}_{n}"
        used.add(sheet.tool_suffix)


def rows_tool_name(prefix: str, sheet: Sheet) -> str:
    name = f"{prefix}_{sheet.tool_suffix}_rows"
    if len(name) > MAX_TOOL_NAME:
        keep = MAX_TOOL_NAME - len(prefix) - len("__rows")
        name = f"{prefix}_{sheet.tool_suffix[:max(keep, 1)]}_rows"
    return name


def column_summary(sheet: Sheet) -> str:
    column_list = ", ".join(f"{c} ({sheet.types[c]})" for c in sheet.columns[:40])
    if len(sheet.columns) > 40:
        column_list += f", ... ({len(sheet.columns)} columns in all)"
    return column_list


def rows_input_schema(sheet: Sheet, max_rows_per_call: int) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "filters": {
                "type": "array",
                "description": "All filters must match (AND).",
                "items": {
                    "type": "object",
                    "properties": {
                        "column": {"type": "string", "enum": sheet.columns},
                        "op": {"type": "string", "enum": list(FILTER_OPS)},
                        "value": {"type": ["string", "number", "boolean", "null"]},
                    },
                    "required": ["column", "op", "value"],
                    "additionalProperties": False,
                },
            },
            "columns": {
                "type": "array",
                "description": "Only return these columns (default: all).",
                "items": {"type": "string", "enum": sheet.columns},
                "uniqueItems": True,
            },
            "limit": {"type": "integer", "minimum": 1, "maximum": max_rows_per_call},
            "offset": {"type": "integer", "minimum": 0},
        },
        "additionalProperties": False,
    }


def describe_sheet(sheet: Sheet, tool: str | None) -> dict[str, Any]:
    return {
        "name": sheet.name,
        "tool": tool,
        "row_count": len(sheet.rows),
        "columns": [{"name": c, "type": sheet.types[c]} for c in sheet.columns],
        **({"notes": sheet.notes} if sheet.notes else {}),
    }


def query_rows(sheet: Sheet, arguments: dict[str, Any], max_rows_per_call: int) -> dict[str, Any]:
    filters = arguments.get("filters") or []
    for f in filters:
        if f["column"] not in sheet.columns:  # schema enum already checks; keep a guard
            raise AdapterError(f"Unknown column '{f['column']}' in sheet '{sheet.name}'.")
    selected = arguments.get("columns") or sheet.columns
    limit = min(arguments.get("limit") or max_rows_per_call, max_rows_per_call)
    offset = arguments.get("offset") or 0
    matching = [r for r in sheet.rows if all(matches(r.get(f["column"]), f["op"], f["value"]) for f in filters)]
    page = matching[offset:offset + limit]
    result: dict[str, Any] = {
        "sheet": sheet.name,
        "columns": list(selected),
        "rows": [{c: r.get(c) for c in selected} for r in page],
        "total_matching": len(matching),
        "offset": offset,
        "returned": len(page),
    }
    if offset + len(page) < len(matching):
        result["next_offset"] = offset + len(page)
    if sheet.truncated:
        result["note"] = "The sheet was cut at max_rows_loaded; rows past that point are not searched."
    return result
