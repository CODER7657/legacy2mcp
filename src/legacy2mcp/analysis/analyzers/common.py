"""Language-independent helpers shared by the analyzers."""

from __future__ import annotations

import re

SQL_WRITE_VERBS = {"INSERT", "UPDATE", "DELETE", "MERGE", "DROP", "TRUNCATE", "ALTER", "CREATE", "REPLACE", "UPSERT"}
SQL_READ_VERBS = {"SELECT", "WITH", "SHOW", "EXPLAIN"}

_SQL_TABLE_RE = re.compile(
    r"\b(?:FROM|INTO|UPDATE|JOIN|TABLE)\s+[\"`\[]?([A-Za-z_][\w.]*)", re.IGNORECASE
)
# `WITH name AS (`, however the name is written
_CTE_RE = re.compile(r"\bAS\s+(?:NOT\s+)?(?:MATERIALIZED\s+)?\(", re.IGNORECASE)

# EXPLAIN only plans a statement; with ANALYZE, PostgreSQL also runs it.
_EXPLAIN_RE = re.compile(r"EXPLAIN\s+(?:\(([^)]*)\)|((?:(?:ANALY[ZS]E|VERBOSE)\b\s*)+))", re.IGNORECASE)
_EXPLAIN_ANALYZE_RE = re.compile(r"\bANALY[ZS]E\b(?!\s+(?:FALSE|OFF|0)\b)", re.IGNORECASE)
# `SELECT ... INTO backup FROM orders` creates a table. A temporary table
# (`INTO TEMP t`, `INTO #t`) and variables (`INTO @x`, `INTO a, b`) don't count.
_SELECT_INTO_RE = re.compile(
    r"\bINTO\s+(?!TEMP\b|TEMPORARY\b)(?:UNLOGGED\s+)?(?:TABLE\s+)?"
    r"(?P<target>(?:OUTFILE|DUMPFILE)\b|(?:[A-Za-z_\[{][\w.\[\]{}]*)\s+FROM\b)",
    re.IGNORECASE,
)
# A routine's body isn't run by the statement that creates it.
_SQL_ROUTINE_RE = re.compile(
    r"\s*(?:CREATE|ALTER)\b[^;(]*?\b(?:TRIGGER|PROCEDURE|PROC|FUNCTION)\b", re.IGNORECASE
)
_SQL_NAME_RE = re.compile(r"[\"`\[]?([A-Za-z_][\w.]*)")
_SQL_DELETE_VERBS = {"DELETE", "TRUNCATE", "DROP"}


def sql_code(sql: str) -> str:
    """Remove SQL comments and quoted content while keeping token boundaries."""
    clean = list(sql)
    i = 0
    size = len(sql)
    while i < size:
        if sql.startswith("--", i):
            end = sql.find("\n", i + 2)
            end = size if end < 0 else end
            clean[i:end] = " " * (end - i)
            i = end
            continue
        if sql.startswith("/*", i):
            start = i
            i += 2
            depth = 1
            while i < size and depth:
                if sql.startswith("/*", i):
                    depth += 1
                    i += 2
                elif sql.startswith("*/", i):
                    depth -= 1
                    i += 2
                else:
                    i += 1
            clean[start:i] = " " * (i - start)
            continue
        if sql[i] == "'":
            start = i
            i += 1
            while i < size:
                if sql[i] == "'":
                    if i + 1 < size and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    break
                if sql[i] == "\\" and i + 1 < size:
                    i += 2
                else:
                    i += 1
            clean[start:i] = " " * (i - start)
            continue
        if sql[i] in '"`':
            start = i
            quote = sql[i]
            i += 1
            while i < size:
                if sql[i] == quote:
                    if i + 1 < size and sql[i + 1] == quote:
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
            clean[start:i] = "Q" + " " * (i - start - 1)
            continue
        if sql[i] == "$":
            delimiter = re.match(r"\$[A-Za-z_0-9]*\$", sql[i:])
            if delimiter:
                marker = delimiter.group(0)
                start = i
                close = sql.find(marker, i + len(marker))
                i = size if close < 0 else close + len(marker)
                clean[start:i] = " " * (i - start)
                continue
        i += 1
    return "".join(clean)


def _sql_word(code: str, position: int) -> tuple[str, int]:
    match = re.match(r"\s*([A-Za-z_][A-Za-z_0-9]*)\b", code[position:])
    if not match:
        return "", position
    return match.group(1).upper(), position + match.end()


def _sql_close_paren(code: str, position: int) -> int:
    if position >= len(code) or code[position] != "(":
        return -1
    depth = 0
    for index in range(position, len(code)):
        if code[index] == "(":
            depth += 1
        elif code[index] == ")":
            depth -= 1
            if depth == 0:
                return index
    return -1


def sql_statement_verb(code: str, position: int = 0) -> tuple[str, int]:
    """(verb, offset just past it) of a statement in `sql_code` output, walking
    WITH CTEs and their main statement. A CTE that writes wins over the main
    statement. The verb is "" when the statement can't be followed."""
    while position < len(code) and (code[position].isspace() or code[position] == "("):
        position += 1
    verb, end = _sql_word(code, position)
    if verb != "WITH":
        return verb, end

    position = end
    next_word, next_end = _sql_word(code, position)
    if next_word == "RECURSIVE":
        position = next_end

    while True:
        bracketed = re.match(r"\s*\[[^\]]+\]", code[position:])  # SQL Server: [name]
        if bracketed:
            position += bracketed.end()
        elif (name := _sql_word(code, position))[0]:
            position = name[1]
        else:
            return "", position
        while position < len(code) and code[position].isspace():
            position += 1
        if position < len(code) and code[position] == "(":
            close = _sql_close_paren(code, position)
            if close < 0:
                return "", position
            position = close + 1

        keyword, position = _sql_word(code, position)
        if keyword != "AS":
            return "", position
        keyword, keyword_end = _sql_word(code, position)
        if keyword == "NOT":
            keyword, position = _sql_word(code, keyword_end)
            if keyword != "MATERIALIZED":
                return "", position
        elif keyword == "MATERIALIZED":
            position = keyword_end

        while position < len(code) and code[position].isspace():
            position += 1
        close = _sql_close_paren(code, position)
        if close < 0:
            return "", position
        cte_verb, cte_end = sql_statement_verb(code, position + 1)
        if cte_verb in {"INSERT", "UPDATE", "DELETE", "MERGE"}:
            return cte_verb, cte_end
        position = close + 1
        while position < len(code) and code[position].isspace():
            position += 1
        if position < len(code) and code[position] == ",":
            position += 1
            continue
        return sql_statement_verb(code, position)


def sql_select_into(code: str) -> int:
    """Offset of the table or file that a SELECT in `sql_code` output writes with
    INTO, or -1. Only the outermost query can have one."""
    depth = 0
    outer = []
    for char in code:
        depth -= char == ")" and depth > 0
        outer.append(" " if depth else char)
        depth += char == "("
    match = _SELECT_INTO_RE.search("".join(outer))
    return match.start("target") if match else -1


def _select_kind(statement: str, verb: str) -> tuple[str, str]:
    """(verb, op) of a query, which writes when it is a SELECT ... INTO."""
    if sql_select_into(sql_code(statement)) >= 0:
        return "SELECT INTO", "write"
    return verb, "read"


def _sql_statement_effect(stripped: str) -> tuple[str, str, str] | None:
    """`sql_effect` for one statement with no surrounding whitespace."""
    if not stripped:
        return None
    verb = stripped.split(None, 1)[0].upper()
    if verb == "WITH":
        # The CTEs or the statement after them can write.
        main_verb, end = sql_statement_verb(sql_code(stripped))
        if main_verb in SQL_WRITE_VERBS:
            m = _SQL_TABLE_RE.search(stripped, end - len(main_verb))
            return "write", (m.group(1) if m else main_verb), main_verb
        if main_verb in {"SELECT", "VALUES", "TABLE"}:
            verb, op = _select_kind(stripped, verb)
        elif _CTE_RE.search(stripped):
            op = "unknown"
        else:
            return None  # prose, e.g. a log message starting with "With"
    elif verb in SQL_WRITE_VERBS:
        op = "write"
    elif verb == "SELECT":
        verb, op = _select_kind(stripped, verb)
    elif verb in SQL_READ_VERBS:
        explain = _EXPLAIN_RE.match(sql_code(stripped)) if verb == "EXPLAIN" else None
        if explain and _EXPLAIN_ANALYZE_RE.search(explain.group(0)):
            explained = _sql_statement_effect(stripped[explain.end():].strip())
            if explained and explained[0] != "read":
                return explained
        op = "read"
    else:
        return None
    if verb == "SELECT INTO":
        m = _SQL_NAME_RE.match(stripped, sql_select_into(sql_code(stripped)))
        return op, (m.group(1) if m else verb), verb
    m = _SQL_TABLE_RE.search(stripped)
    return op, (m.group(1) if m else verb), verb


def sql_effect(sql: str) -> tuple[str, str, str] | None:
    """(op, detail, verb) for a literal SQL string, or None if it doesn't look like SQL.

    detail is the first table named (FROM/INTO/UPDATE/...), falling back to
    the statement verb when no table can be pulled out. When the string holds
    several statements, the most dangerous one is reported: a delete, then any
    other write, then one that can't be classified, then a read."""
    stripped = sql.strip()
    if not stripped:
        return None
    code = sql_code(stripped)
    end = code.find(";")
    if end < 0 or _SQL_ROUTINE_RE.match(code):
        return _sql_statement_effect(stripped)
    worst = _sql_statement_effect(stripped[:end].strip())
    if worst is None:
        return None
    start = 0
    while end >= 0 and not _SQL_ROUTINE_RE.match(code, start):
        start = end + 1
        end = code.find(";", start)
        stop = len(code) if end < 0 else end
        # Skip comments between statements.
        start += len(code[start:stop]) - len(code[start:stop].lstrip())
        effect = _sql_statement_effect(stripped[start:stop].strip()) if start < stop else None
        if effect and _sql_danger(effect) > _sql_danger(worst):
            worst = effect
    return worst


def _sql_danger(effect: tuple[str, str, str]) -> int:
    op, _detail, verb = effect
    if op == "write":
        return 3 if verb in _SQL_DELETE_VERBS else 2
    return 1 if op == "unknown" else 0
