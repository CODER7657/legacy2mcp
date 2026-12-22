"""
Classic ASP (VBScript) analyzer for `legacy2mcp analyze`.

Parses `<% ... %>` blocks with a dependency-free VBScript-aware tokenizer
and follows `<!-- #include ... -->` directives only to record which shared
module a page uses. Nothing from the scanned repo is compiled, loaded, or run.
"""

from __future__ import annotations

import posixpath
import re
from dataclasses import dataclass

from legacy2mcp.analysis.analyzers.base import FileResult
from legacy2mcp.analysis.analyzers.common import sql_effect
from legacy2mcp.analysis.model import Class, EntryPoint, Function, Module, Param, SideEffect
from legacy2mcp.analysis.walk import SourceFile

_INCLUDE_RE = re.compile(
    r'<!--\s*#include\s+(file|virtual)\s*=\s*["\']([^"\']+)["\']\s*-->',
    re.IGNORECASE,
)

_TOKEN_RE = re.compile(
    r"[ \t]+|"
    r"[A-Za-z_][A-Za-z0-9_]*|"
    r"\[[^\]]+\]|"
    r"\d+(?:\.\d+)?|"
    r"<=|>=|<>|"
    r"[^\s]",
)

_ADO_CONN_NAMES = {"conn", "oconn", "cn", "db", "dbconn", "cmd", "ocmd"}
_ADO_RS_NAMES = {"rs", "ors", "recordset"}
_MAIL_NAMES = {"msg", "mail", "omail", "cdo", "cdomsg", "mailer", "email"}
_HTTP_NAMES = {"xhr", "http", "xmlhttp", "oxmlhttp", "winhttp", "req"}
_FSO_NAMES = {"fso", "ofso", "fs", "filesys"}
_STREAM_NAMES = {"ts", "stream", "ofile", "txt", "logfile"}

_FSO_WRITE_METHODS = {
    "createtextfile",
    "deletefile",
    "deletefolder",
    "copyfile",
    "movefile",
    "createfolder",
    "copyfolder",
    "movefolder",
}
_FSO_READ_METHODS = {"fileexists", "folderexists", "getfile", "getfolder", "openastextstream"}

_AUTH_SESSION_KEY_RE = re.compile(
    r"^(user|user_?id|uid|username|auth|authenticated|admin|role|login|logged_?in|member_?id|"
    r"account_?id|operator|staff|principal)$",
    re.IGNORECASE,
)
_AUTH_CALL_RE = re.compile(
    r"^(require_?auth|check_?auth|verify_?auth|ensure_?auth|require_?login|check_?login|"
    r"check_?session|verify_?session|require_?session|authenticate|authorize)$",
    re.IGNORECASE,
)

_VBSCRIPT_KEYWORDS = {
    "abs", "and", "array", "asc", "atn", "byref", "byval", "call", "case", "cbool", "cbyte",
    "ccur", "cdate", "cdbl", "chr", "cint", "class", "clng", "const", "cos", "createobject",
    "csng", "cstr", "date", "dateadd", "datediff", "datepart", "dateserial", "datevalue", "day",
    "dim", "do", "each", "else", "elseif", "empty", "end", "eqv", "erase", "err", "eval",
    "execute", "executeglobal", "exit", "exp", "explicit", "false", "filter", "fix", "for",
    "formatcurrency", "formatdatetime", "formatnumber", "formatpercent", "function", "getobject",
    "goto", "hex", "hour", "if", "imp", "in", "inputbox", "instr", "instrrev", "int",
    "isarray", "isdate", "isempty", "isnull", "isnumeric", "isobject", "is", "join", "lbound",
    "lcase", "left", "len", "let", "loop", "ltrim", "mid", "minute", "mod", "month",
    "monthname", "msgbox", "new", "next", "not", "nothing", "now", "null", "oct", "on",
    "option", "or", "preserve", "private", "property", "public", "randomize", "redim", "rem",
    "replace", "request", "response", "resume", "rgb", "right", "rnd", "round", "rtrim",
    "second", "select", "server", "session", "set", "sgn", "sin", "space", "split", "sqr",
    "step", "strcomp", "string", "strreverse", "sub", "tan", "then", "time", "timer",
    "timeserial", "timevalue", "to", "trim", "true", "typename", "ubound", "ucase", "until",
    "vartype", "weekday", "weekdayname", "wend", "while", "with", "xor", "year",
}


class _ParseError(ValueError):
    """Invalid or unclosed Classic ASP / VBScript construct."""


@dataclass(frozen=True)
class _Token:
    kind: str  # "word" | "string" | "number" | "date" | "symbol" | "newline"
    value: str
    line: int

    def lower(self) -> str:
        return self.value.lower()


@dataclass
class _Routine:
    qualname: str
    method_name: str
    line: int
    end_line: int
    params: list[Param]
    statements: list[list[_Token]]


class _Env:
    def __init__(self) -> None:
        self.var_types: dict[str, str] = {}
        self.var_str: dict[str, str] = {}
        self.var_http: dict[str, tuple[str, str]] = {}
        self.var_file: dict[str, str] = {}


def available() -> bool:
    return True


def _resolve_include(caller_rel: str, kind: str, target: str) -> str:
    cleaned = target.replace("\\", "/").strip()
    if kind.lower() == "virtual":
        norm = posixpath.normpath(cleaned.lstrip("/"))
    else:
        base_dir = posixpath.dirname(caller_rel)
        joined = posixpath.join(base_dir, cleaned) if base_dir else cleaned
        norm = posixpath.normpath(joined)
    while norm.startswith("./"):
        norm = norm[2:]
    return norm


def _scan_asp_blocks(text: str) -> tuple[list[tuple[str, int, bool]], list[tuple[int, int]]]:
    """Return ([(block_text, start_line, is_expr), ...], [(span_start, span_end), ...])."""
    blocks: list[tuple[str, int, bool]] = []
    spans: list[tuple[int, int]] = []
    i = 0
    n = len(text)
    while i < n:
        start = text.find("<%", i)
        if start == -1:
            break
        start_line = 1 + text.count("\n", 0, start)
        j = start + 2
        is_expr = j < n and text[j] == "="
        is_directive = j < n and text[j] == "@"
        if is_expr or is_directive:
            j += 1
        body_start = j
        in_string = False
        in_comment = False
        closed = False
        while j < n:
            ch = text[j]
            if in_comment:
                if ch == "\n":
                    in_comment = False
                elif ch == "%" and j + 1 < n and text[j + 1] == ">":
                    closed = True
                    break
                j += 1
                continue
            if in_string:
                if ch == '"':
                    if j + 1 < n and text[j + 1] == '"':
                        j += 2
                        continue
                    in_string = False
                elif ch == "\n":
                    in_string = False
                j += 1
                continue
            if ch == "%":
                if j + 1 < n and text[j + 1] == ">":
                    closed = True
                    break
            elif ch == '"':
                in_string = True
            elif ch == "'":
                in_comment = True
            j += 1
        if not closed:
            raise _ParseError(f"Unclosed <% block at line {start_line}")
        if not is_directive:
            blocks.append((text[body_start:j], start_line, is_expr))
        spans.append((start, j + 2))
        i = j + 2
    return blocks, spans


def _extract_includes(text: str, spans: list[tuple[int, int]], caller_rel: str) -> dict[str, str]:
    """Collect `#include` directives outside `<% ... %>` blocks without executing them."""
    includes: dict[str, str] = {}
    masked_parts: list[str] = []
    pos = 0
    for s, e in spans:
        masked_parts.append(text[pos:s])
        pos = e
    masked_parts.append(text[pos:])
    html_only = "\n".join(masked_parts)
    for match in _INCLUDE_RE.finditer(html_only):
        resolved = _resolve_include(caller_rel, match.group(1), match.group(2))
        mod_name = resolved.rsplit(".", 1)[0]
        includes[resolved] = mod_name
    return dict(sorted(includes.items()))


def _tokenize_vbscript(block: str, start_line: int) -> list[_Token]:
    tokens: list[_Token] = []
    pos = 0
    line = start_line
    n = len(block)
    stmt_start = True

    while pos < n:
        ch = block[pos]
        if ch == "\r":
            pos += 1
            continue
        if ch == "\n":
            tokens.append(_Token("newline", "\n", line))
            line += 1
            pos += 1
            stmt_start = True
            continue
        if ch == "'":
            end = block.find("\n", pos)
            if end == -1:
                break
            pos = end
            continue
        if ch == '"':
            j = pos + 1
            chars: list[str] = []
            closed = False
            while j < n:
                c = block[j]
                if c == '"':
                    if j + 1 < n and block[j + 1] == '"':
                        chars.append('"')
                        j += 2
                        continue
                    closed = True
                    j += 1
                    break
                if c == "\n":
                    raise _ParseError(f"Unterminated string literal at line {line}")
                chars.append(c)
                j += 1
            if not closed:
                raise _ParseError(f"Unterminated string literal at line {line}")
            tokens.append(_Token("string", "".join(chars), line))
            pos = j
            stmt_start = False
            continue
        if ch == "#":
            end = block.find("#", pos + 1)
            if end != -1 and "\n" not in block[pos + 1:end]:
                tokens.append(_Token("date", block[pos + 1:end], line))
                pos = end + 1
                stmt_start = False
                continue

        # Line continuation `_` followed by optional horizontal whitespace / comment and newline.
        if ch == "_" and (pos + 1 == n or block[pos + 1] in " \t'\r\n"):
            rest_end = block.find("\n", pos + 1)
            rest = block[pos + 1:n if rest_end == -1 else rest_end]
            stripped = rest.strip()
            if not stripped or stripped.startswith("'"):
                if rest_end == -1:
                    break
                line += 1
                pos = rest_end + 1
                continue

        match = _TOKEN_RE.match(block, pos)
        assert match is not None
        raw = match.group()
        end = match.end()

        if raw[0] in " \t":
            pos = end
            continue

        if stmt_start and raw.lower() == "rem" and (end == n or block[end] in " \t\r\n:"):
            nl = block.find("\n", end)
            if nl == -1:
                break
            pos = nl
            continue

        if raw.startswith("[") and raw.endswith("]"):
            tokens.append(_Token("word", raw[1:-1], line))
            stmt_start = False
        elif raw[0].isalpha() or raw[0] == "_":
            tokens.append(_Token("word", raw, line))
            stmt_start = False
        elif raw[0].isdigit():
            tokens.append(_Token("number", raw, line))
            stmt_start = False
        else:
            tokens.append(_Token("symbol", raw, line))
            stmt_start = raw == ":"

        pos = end

    return tokens


def _split_statements(tokens: list[_Token]) -> list[list[_Token]]:
    """Split tokens into logical statements at newlines and `:` outside parentheses."""
    stmts: list[list[_Token]] = []
    current: list[_Token] = []
    depth = 0
    for tok in tokens:
        if tok.kind == "symbol" and tok.value == "(":
            depth += 1
            current.append(tok)
        elif tok.kind == "symbol" and tok.value == ")":
            depth = max(0, depth - 1)
            current.append(tok)
        elif tok.kind == "newline" or (depth == 0 and tok.kind == "symbol" and tok.value == ":"):
            if current:
                stmts.append(current)
                current = []
        else:
            current.append(tok)
    if current:
        stmts.append(current)
    return stmts


def _is_word(tok: _Token, word: str) -> bool:
    return tok.kind == "word" and tok.lower() == word


def _is_sym(tok: _Token, sym: str) -> bool:
    return tok.kind == "symbol" and tok.value == sym


def _parse_param_list(tokens: list[_Token], start: int) -> list[Param]:
    if start >= len(tokens) or not _is_sym(tokens[start], "("):
        return []
    params: list[Param] = []
    i = start + 1
    while i < len(tokens) and not _is_sym(tokens[i], ")"):
        tok = tokens[i]
        if tok.kind == "word" and tok.lower() not in {"byval", "byref", "optional"}:
            params.append(Param(name=tok.value, required=True))
            i += 1
            while i < len(tokens) and not _is_sym(tokens[i], ",") and not _is_sym(tokens[i], ")"):
                i += 1
            continue
        i += 1
    return params


def _extract_routines_and_main(
    blocks: list[tuple[str, int, bool]],
) -> tuple[list[Class], list[_Routine], list[list[_Token]]]:
    """Validate block nesting and split statements into classes, routines, and top-level code."""
    classes: list[Class] = []
    routines: list[_Routine] = []
    main_stmts: list[list[_Token]] = []

    stack: list[tuple[str, int]] = []
    current_class: Class | None = None
    active_routine: _Routine | None = None

    for block_text, start_line, is_expr in blocks:
        tokens = _tokenize_vbscript(block_text, start_line)
        if is_expr:
            if tokens:
                if active_routine is not None:
                    active_routine.statements.append(tokens)
                else:
                    main_stmts.append(tokens)
            continue

        # Group by physical lines first so we accurately distinguish single-line `If` from block `If`.
        phys_lines: list[list[_Token]] = []
        buf: list[_Token] = []
        for tok in tokens:
            if tok.kind == "newline":
                if buf:
                    phys_lines.append(buf)
                    buf = []
            else:
                buf.append(tok)
        if buf:
            phys_lines.append(buf)

        for phys in phys_lines:
            sub_stmts = _split_statements(phys)
            for idx, stmt in enumerate(sub_stmts):
                head = stmt[0]
                words = [t.lower() for t in stmt[:3]]

                offset = 0
                if words[0] in {"public", "private"}:
                    offset = 1
                    if len(stmt) > 1 and _is_word(stmt[1], "default"):
                        offset = 2

                decl_tok = stmt[offset] if offset < len(stmt) else head
                decl = decl_tok.lower() if decl_tok.kind == "word" else ""

                if decl == "class" and offset + 1 < len(stmt) and stmt[offset + 1].kind == "word":
                    if active_routine is not None:
                        raise _ParseError(f"Nested Class inside routine at line {decl_tok.line}")
                    cname = stmt[offset + 1].value
                    current_class = Class(name=cname, line=decl_tok.line)
                    classes.append(current_class)
                    stack.append(("class", decl_tok.line))
                    continue

                if decl in {"sub", "function"} and offset + 1 < len(stmt) and stmt[offset + 1].kind == "word":
                    if active_routine is not None:
                        raise _ParseError(f"Nested {decl} at line {decl_tok.line}")
                    rname = stmt[offset + 1].value
                    qual = f"{current_class.name}.{rname}" if current_class is not None else rname
                    params = _parse_param_list(stmt, offset + 2)
                    active_routine = _Routine(
                        qualname=qual,
                        method_name=rname,
                        line=decl_tok.line,
                        end_line=decl_tok.line,
                        params=params,
                        statements=[],
                    )
                    stack.append((decl, decl_tok.line))
                    continue

                if decl == "property" and offset + 2 < len(stmt) and stmt[offset + 1].lower() in {"get", "let", "set"}:
                    if active_routine is not None:
                        raise _ParseError(f"Nested property at line {decl_tok.line}")
                    rname = stmt[offset + 2].value
                    qual = f"{current_class.name}.{rname}" if current_class is not None else rname
                    params = _parse_param_list(stmt, offset + 3)
                    active_routine = _Routine(
                        qualname=qual,
                        method_name=rname,
                        line=decl_tok.line,
                        end_line=decl_tok.line,
                        params=params,
                        statements=[],
                    )
                    stack.append(("property", decl_tok.line))
                    continue

                if _is_word(head, "end") and len(stmt) >= 2 and stmt[1].kind == "word":
                    end_kind = stmt[1].lower()
                    if end_kind in {"sub", "function", "property", "class", "if", "select", "with"}:
                        if not stack or stack[-1][0] != end_kind:
                            raise _ParseError(f"Unexpected End {stmt[1].value} at line {head.line}")
                        stack.pop()
                        if end_kind in {"sub", "function", "property"} and active_routine is not None:
                            active_routine.end_line = head.line
                            routines.append(active_routine)
                            if current_class is not None:
                                current_class.methods.append(active_routine.method_name)
                            active_routine = None
                        elif end_kind == "class":
                            current_class = None
                        continue

                if _is_word(head, "if"):
                    then_idx = next((i for i, t in enumerate(stmt) if _is_word(t, "then")), None)
                    if then_idx is not None:
                        is_block_if = then_idx == len(stmt) - 1 and idx == len(sub_stmts) - 1
                        if is_block_if:
                            stack.append(("if", head.line))
                            cond_tokens = stmt[1:then_idx]
                            if cond_tokens:
                                target = active_routine.statements if active_routine else main_stmts
                                target.append(cond_tokens)
                            continue
                        target = active_routine.statements if active_routine else main_stmts
                        cond_tokens = stmt[1:then_idx]
                        if cond_tokens:
                            target.append(cond_tokens)
                        tail = stmt[then_idx + 1:]
                        else_idx = next((i for i, t in enumerate(tail) if _is_word(t, "else")), None)
                        if else_idx is None:
                            if tail:
                                target.append(tail)
                        else:
                            if tail[:else_idx]:
                                target.append(tail[:else_idx])
                            if tail[else_idx + 1:]:
                                target.append(tail[else_idx + 1:])
                        continue

                if _is_word(head, "elseif"):
                    if not stack or stack[-1][0] != "if":
                        raise _ParseError(f"Unexpected ElseIf at line {head.line}")
                    then_idx = next((i for i, t in enumerate(stmt) if _is_word(t, "then")), None)
                    cond_tokens = stmt[1:then_idx] if then_idx is not None else stmt[1:]
                    if cond_tokens:
                        target = active_routine.statements if active_routine else main_stmts
                        target.append(cond_tokens)
                    continue

                if _is_word(head, "else"):
                    if not stack or stack[-1][0] != "if":
                        raise _ParseError(f"Unexpected Else at line {head.line}")
                    if len(stmt) > 1:
                        target = active_routine.statements if active_routine else main_stmts
                        target.append(stmt[1:])
                    continue

                if _is_word(head, "select") and len(stmt) >= 2 and _is_word(stmt[1], "case"):
                    stack.append(("select", head.line))
                elif _is_word(head, "with"):
                    stack.append(("with", head.line))

                target = active_routine.statements if active_routine is not None else main_stmts
                target.append(stmt)

    if stack:
        kind, open_line = stack[-1]
        raise _ParseError(f"Unclosed {kind} block starting at line {open_line}")

    return classes, routines, main_stmts


def _read_dotted(tokens: list[_Token], start: int) -> tuple[str, int]:
    if start >= len(tokens) or tokens[start].kind != "word":
        return "", start
    parts = [tokens[start].value]
    idx = start + 1
    while idx + 1 < len(tokens) and _is_sym(tokens[idx], ".") and tokens[idx + 1].kind == "word":
        parts.append(tokens[idx + 1].value)
        idx += 2
    return ".".join(parts), idx


def _matching_paren(tokens: list[_Token], open_idx: int) -> int:
    depth = 0
    for i in range(open_idx, len(tokens)):
        if _is_sym(tokens[i], "("):
            depth += 1
        elif _is_sym(tokens[i], ")"):
            depth -= 1
            if depth == 0:
                return i
    return len(tokens) - 1


def _split_args(tokens: list[_Token]) -> list[list[_Token]]:
    args: list[list[_Token]] = []
    buf: list[_Token] = []
    depth = 0
    for tok in tokens:
        if _is_sym(tok, "("):
            depth += 1
            buf.append(tok)
        elif _is_sym(tok, ")"):
            depth = max(0, depth - 1)
            buf.append(tok)
        elif depth == 0 and _is_sym(tok, ","):
            args.append(buf)
            buf = []
        else:
            buf.append(tok)
    if buf:
        args.append(buf)
    return args


def _eval_str(tokens: list[_Token], env: _Env) -> str:
    """Resolve a literal string, string variable, or leading string concatenation."""
    if not tokens:
        return ""
    if len(tokens) == 1:
        if tokens[0].kind == "string":
            return tokens[0].value
        if tokens[0].kind == "word":
            return env.var_str.get(tokens[0].lower(), "")
        return ""
    if tokens[0].kind == "string" and len(tokens) >= 2 and tokens[1].kind == "symbol" and tokens[1].value in {"&", "+"}:
        return tokens[0].value
    if tokens[0].kind == "word" and len(tokens) >= 2 and tokens[1].kind == "symbol" and tokens[1].value in {"&", "+"}:
        return env.var_str.get(tokens[0].lower(), "")
    return ""


def _int_value(tokens: list[_Token]) -> int | None:
    if len(tokens) == 1 and tokens[0].kind == "number":
        try:
            return int(tokens[0].value)
        except ValueError:
            return None
    return None


class _BodyAnalyzer:
    def __init__(self, known_local_subs: dict[str, str]) -> None:
        self.known_local_subs = known_local_subs
        self.env = _Env()
        self.calls: set[str] = set()
        self.call_sites: dict[str, int] = {}
        self.effects: list[SideEffect] = []
        self.params: dict[str, Param] = {}
        self.reads_form = False
        self.auth_checks: list[str] = []

    def analyze_statements(self, statements: list[list[_Token]]) -> None:
        for stmt in statements:
            self._scan_stmt(stmt)

    def _record_call(self, name: str, line: int) -> None:
        low = name.lower()
        if "." not in name and low in _VBSCRIPT_KEYWORDS:
            return
        canonical = self.known_local_subs.get(low, name)
        self.calls.add(canonical)
        self.call_sites.setdefault(canonical, line)
        if "." not in canonical and _AUTH_CALL_RE.match(canonical):
            if canonical not in self.auth_checks:
                self.auth_checks.append(canonical)

    def _scan_expr_calls_and_inputs(self, tokens: list[_Token]) -> None:
        i = 0
        n = len(tokens)
        while i < n:
            tok = tokens[i]
            if tok.kind != "word":
                i += 1
                continue
            if i > 0 and _is_sym(tokens[i - 1], "."):
                i += 1
                continue
            dotted, end = _read_dotted(tokens, i)
            low = dotted.lower()
            line = tok.line

            if low == "request.form":
                self.reads_form = True

            if low == "session" and end < n and _is_sym(tokens[end], "("):
                close = _matching_paren(tokens, end)
                args = _split_args(tokens[end + 1:close])
                key = _eval_str(args[0], self.env) if args else ""
                if key and _AUTH_SESSION_KEY_RE.match(key):
                    self.effects.append(
                        SideEffect(
                            kind="auth",
                            op="read",
                            call=f'Session("{key}")',
                            line=line,
                            detail=key,
                            verb="getSession",
                        )
                    )
                i = end + 1
                continue

            if low in {
                "request.querystring",
                "request.querystring.item",
                "request.form",
                "request.form.item",
                "request.cookies",
                "request",
            } and end < n and _is_sym(tokens[end], "("):
                close = _matching_paren(tokens, end)
                args = _split_args(tokens[end + 1:close])
                param_name = _eval_str(args[0], self.env) if args else ""
                if param_name:
                    if low.startswith("request.form"):
                        self.reads_form = True
                        loc: str | None = "form"
                    elif low.startswith("request.querystring"):
                        loc = "query"
                    elif low == "request.cookies":
                        loc = "cookie"
                    else:
                        loc = None
                    self.params.setdefault(
                        param_name,
                        Param(name=param_name, required=False, location=loc),
                    )
                i = end + 1
                continue

            if end < n and _is_sym(tokens[end], "("):
                if "." not in dotted and low not in _VBSCRIPT_KEYWORDS:
                    self._record_call(dotted, line)
                elif "." in dotted:
                    self._handle_dotted_call(
                        dotted, _split_args(tokens[end + 1:_matching_paren(tokens, end)]), line
                    )
                i = end + 1
                continue

            i = end

    def _handle_dotted_call(self, dotted: str, args: list[list[_Token]], line: int) -> None:
        head, _, tail = dotted.rpartition(".")
        head_low = head.lower()
        tail_low = tail.lower()
        var_type = self.env.var_types.get(head_low, "")

        if dotted.lower() == "session.abandon":
            self.effects.append(
                SideEffect(kind="auth", op="write", call=dotted, line=line, detail="session", verb="abandon")
            )
            return

        if tail_low == "execute":
            sql = _eval_str(args[0], self.env) if args else self.env.var_str.get(head_low, "")
            parsed = sql_effect(sql) if sql else None
            if parsed is not None:
                self.effects.append(
                    SideEffect(kind="db", op=parsed[0], call=dotted, line=line, detail=parsed[1], verb=parsed[2])
                )
                return
            if var_type.startswith("adodb.") or head_low in _ADO_CONN_NAMES:
                self.effects.append(
                    SideEffect(kind="db", op="unknown", call=dotted, line=line, detail="", verb="execute")
                )
                return

        if tail_low == "open":
            first_str = _eval_str(args[0], self.env) if args else ""
            if (
                var_type in {"msxml2.serverxmlhttp", "xmlhttp", "winhttp"}
                or head_low in _HTTP_NAMES
                or (len(args) >= 2 and first_str.upper() in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"})
            ):
                method = first_str.upper() if first_str else ""
                url = _eval_str(args[1], self.env) if len(args) >= 2 else ""
                self.env.var_http[head_low] = (method, url)
                return
            sql = first_str
            parsed = sql_effect(sql) if sql else None
            if parsed is not None:
                self.effects.append(
                    SideEffect(kind="db", op=parsed[0], call=dotted, line=line, detail=parsed[1], verb=parsed[2])
                )
                return
            if var_type == "adodb.recordset" or head_low in _ADO_RS_NAMES:
                self.effects.append(
                    SideEffect(kind="db", op="unknown", call=dotted, line=line, detail="", verb="open")
                )
                return

        if (var_type == "adodb.recordset" or head_low in _ADO_RS_NAMES) and tail_low in {
            "addnew",
            "update",
            "updatebatch",
            "delete",
        }:
            verb = "delete" if tail_low == "delete" else tail_low
            self.effects.append(SideEffect(kind="db", op="write", call=dotted, line=line, detail="", verb=verb))
            return

        if (var_type == "adodb.connection" or head_low in _ADO_CONN_NAMES) and tail_low in {
            "committrans",
            "rollbacktrans",
            "begintrans",
        }:
            verb = "commit" if tail_low == "committrans" else tail_low
            self.effects.append(
                SideEffect(kind="db", op="write", call=dotted, line=line, detail="transaction", verb=verb)
            )
            return

        if tail_low == "send":
            if var_type in {"cdo.message", "cdonts.newmail"}:
                self.effects.append(
                    SideEffect(kind="email", op="write", call=dotted, line=line, detail="CDO.Message", verb="Send")
                )
                return
            if head_low in self.env.var_http or var_type in {"msxml2.serverxmlhttp", "xmlhttp", "winhttp"}:
                http_method, url = self.env.var_http.get(head_low, ("", ""))
                if http_method in {"GET", "HEAD"}:
                    op = "read"
                elif http_method in {"POST", "PUT", "PATCH", "DELETE"}:
                    op = "write"
                else:
                    op = "unknown"
                verb = http_method.lower() if http_method else "send"
                self.effects.append(
                    SideEffect(kind="http_out", op=op, call=dotted, line=line, detail=url, verb=verb)
                )
                return
            if head_low in _MAIL_NAMES:
                self.effects.append(
                    SideEffect(kind="email", op="write", call=dotted, line=line, detail="CDO.Message", verb="Send")
                )
                return
            if head_low in _HTTP_NAMES:
                self.effects.append(
                    SideEffect(kind="http_out", op="unknown", call=dotted, line=line, detail="", verb="send")
                )
                return

        if var_type == "scripting.filesystemobject" or head_low in _FSO_NAMES or tail_low in _FSO_WRITE_METHODS:
            path = _eval_str(args[0], self.env) if args else ""
            if tail_low == "opentextfile":
                mode = _int_value(args[1]) if len(args) >= 2 else 1
                op = "write" if mode in {2, 8} else "read"
                self.effects.append(
                    SideEffect(kind="file", op=op, call=dotted, line=line, detail=path, verb="open_text_file")
                )
                return
            if tail_low in _FSO_WRITE_METHODS:
                verb = "delete" if tail_low in {"deletefile", "deletefolder"} else tail_low
                self.effects.append(
                    SideEffect(kind="file", op="write", call=dotted, line=line, detail=path, verb=verb)
                )
                return
            if tail_low in _FSO_READ_METHODS:
                self.effects.append(
                    SideEffect(kind="file", op="read", call=dotted, line=line, detail=path, verb=tail_low)
                )
                return

        if var_type == "scripting.textstream" or head_low in _STREAM_NAMES:
            path = self.env.var_file.get(head_low, "")
            if tail_low in {"write", "writeline", "writeblanklines"}:
                self.effects.append(
                    SideEffect(kind="file", op="write", call=dotted, line=line, detail=path, verb=tail_low)
                )
                return
            if tail_low in {"read", "readline", "readall"}:
                self.effects.append(
                    SideEffect(kind="file", op="read", call=dotted, line=line, detail=path, verb=tail_low)
                )
                return

    def _scan_stmt(self, stmt: list[_Token]) -> None:
        if not stmt:
            return
        head = stmt[0]
        if head.kind == "word" and head.lower() in {"dim", "redim", "const", "option", "on"}:
            return

        self._scan_expr_calls_and_inputs(stmt)

        idx = 1 if _is_word(head, "set") else 0
        if idx < len(stmt) and stmt[idx].kind == "word":
            lhs, after_lhs = _read_dotted(stmt, idx)
            if lhs.lower() == "session" and after_lhs < len(stmt) and _is_sym(stmt[after_lhs], "("):
                close = _matching_paren(stmt, after_lhs)
                if close + 1 < len(stmt) and _is_sym(stmt[close + 1], "="):
                    args = _split_args(stmt[after_lhs + 1:close])
                    key = _eval_str(args[0], self.env) if args else ""
                    self.effects.append(
                        SideEffect(
                            kind="auth",
                            op="write",
                            call=f'Session("{key}") =',
                            line=head.line,
                            detail=key or "session",
                            verb="set_session",
                        )
                    )
                    return

            if after_lhs < len(stmt) and _is_sym(stmt[after_lhs], "="):
                rhs = stmt[after_lhs + 1:]
                self._handle_assignment(lhs, rhs)
                return

        call_start = 1 if _is_word(head, "call") else 0
        if call_start < len(stmt) and stmt[call_start].kind == "word":
            target, after_target = _read_dotted(stmt, call_start)
            if after_target < len(stmt) and _is_sym(stmt[after_target], "("):
                return
            if "." not in target:
                if target.lower() not in _VBSCRIPT_KEYWORDS:
                    self._record_call(target, stmt[call_start].line)
                return
            args = _split_args(stmt[after_target:]) if after_target < len(stmt) else []
            self._handle_dotted_call(target, args, stmt[call_start].line)

    def _handle_assignment(self, lhs: str, rhs: list[_Token]) -> None:
        lhs_low = lhs.lower()
        if not rhs:
            return
        rhs_name, after_rhs = _read_dotted(rhs, 0)
        rhs_low = rhs_name.lower()

        if rhs_low in {"server.createobject", "createobject"} and after_rhs < len(rhs) and _is_sym(rhs[after_rhs], "("):
            close = _matching_paren(rhs, after_rhs)
            args = _split_args(rhs[after_rhs + 1:close])
            prog_id = _eval_str(args[0], self.env).lower() if args else ""
            if prog_id.startswith("msxml2.") or "xmlhttp" in prog_id:
                self.env.var_types[lhs_low] = "msxml2.serverxmlhttp"
            elif prog_id.startswith("winhttp."):
                self.env.var_types[lhs_low] = "winhttp"
            elif prog_id:
                self.env.var_types[lhs_low] = prog_id
            return

        if "." in rhs_name and after_rhs < len(rhs) and _is_sym(rhs[after_rhs], "("):
            close = _matching_paren(rhs, after_rhs)
            args = _split_args(rhs[after_rhs + 1:close])
            _, _, tail = rhs_low.rpartition(".")
            if tail == "execute":
                self.env.var_types[lhs_low] = "adodb.recordset"
            elif tail in {"opentextfile", "createtextfile"}:
                self.env.var_types[lhs_low] = "scripting.textstream"
                if args:
                    self.env.var_file[lhs_low] = _eval_str(args[0], self.env)
            return

        val = _eval_str(rhs, self.env)
        if val:
            if lhs_low.endswith(".commandtext"):
                owner = lhs_low.rpartition(".")[0]
                self.env.var_str[owner] = val
            else:
                self.env.var_str[lhs_low] = val


class AspAnalyzer:
    """Analyze Classic ASP (`.asp` and `.inc`) files without executing them."""

    languages = ("asp",)

    def analyze(self, source: SourceFile, text: str) -> FileResult:
        rel = source.rel
        lines = text.count("\n") + (0 if text.endswith("\n") or not text else 1)
        module = Module(
            path=rel,
            language="asp",
            name=rel.rsplit(".", 1)[0],
            lines=lines,
        )

        try:
            blocks, spans = _scan_asp_blocks(text)
            module.imports = _extract_includes(text, spans, rel)
            classes, routines, main_stmts = _extract_routines_and_main(blocks)
        except _ParseError as err:
            module.parse_error = str(err)
            return FileResult(module=module)

        known_local = {r.qualname.lower(): r.qualname for r in routines}
        functions: list[Function] = []
        all_params: dict[str, Param] = {}
        reads_form = False
        auth_checks: list[str] = []

        for routine in routines:
            scanner = _BodyAnalyzer(known_local)
            scanner.analyze_statements(routine.statements)
            reads_form = reads_form or scanner.reads_form
            for chk in scanner.auth_checks:
                if chk not in auth_checks:
                    auth_checks.append(chk)
            for pname, p in scanner.params.items():
                all_params.setdefault(pname, p)
            functions.append(
                Function(
                    qualname=routine.qualname,
                    line=routine.line,
                    end_line=routine.end_line,
                    params=routine.params,
                    calls=sorted(scanner.calls),
                    side_effects=sorted(scanner.effects, key=lambda e: (e.line, e.kind, e.call)),
                    call_sites=dict(sorted(scanner.call_sites.items())),
                )
            )

        main_scanner = _BodyAnalyzer(known_local)
        main_scanner.analyze_statements(main_stmts)
        reads_form = reads_form or main_scanner.reads_form
        for chk in main_scanner.auth_checks:
            if chk not in auth_checks:
                auth_checks.append(chk)
        for pname, p in main_scanner.params.items():
            all_params.setdefault(pname, p)

        is_page = rel.lower().endswith(".asp")
        if is_page or main_scanner.calls or main_scanner.effects or all_params:
            default_loc = "form" if reads_form else "query"
            page_params = [
                Param(
                    name=p.name,
                    type=p.type,
                    required=p.required,
                    location=p.location or default_loc,
                )
                for _, p in sorted(all_params.items())
            ]
            functions.append(
                Function(
                    qualname="<main>",
                    line=1,
                    end_line=max(1, lines),
                    params=page_params,
                    calls=sorted(main_scanner.calls),
                    side_effects=sorted(
                        main_scanner.effects, key=lambda e: (e.line, e.kind, e.call)
                    ),
                    call_sites=dict(sorted(main_scanner.call_sites.items())),
                )
            )

        functions.sort(key=lambda f: (f.line, f.qualname))
        module.classes = classes
        module.functions = functions

        entry_points: list[EntryPoint] = []
        frameworks: set[str] = set()
        if is_page:
            frameworks.add("asp")
            method = "POST" if reads_form else "GET"
            path = "/" + rel.lstrip("/")
            entry_points.append(
                EntryPoint(
                    kind="http_route",
                    framework="asp",
                    handler=f"{rel}::<main>",
                    file=rel,
                    line=1,
                    name=f"{method} {path}",
                    method=method,
                    path=path,
                    params=list(next(f for f in functions if f.qualname == "<main>").params),
                    middleware=auth_checks,
                )
            )

        return FileResult(
            module=module,
            entry_points=entry_points,
            frameworks=frameworks,
        )