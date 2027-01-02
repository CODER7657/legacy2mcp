"""Follow the statements of a routine: what each name means, which texts it holds and what is called."""

from __future__ import annotations

import re
from typing import NamedTuple

from legacy2mcp.analysis.analyzers.delphi import api
from legacy2mcp.analysis.analyzers.delphi.project import (
    MAX_OVERRIDES,
    UNKNOWN,
    VALUE,
    ClassInfo,
    Member,
    Proc,
    Type,
    Unit,
)
from legacy2mcp.analysis.analyzers.delphi.state import ANY, Route, Run, Summary, World
from legacy2mcp.analysis.analyzers.delphi.syntax import (
    Anon,
    Assign,
    Branch,
    Chain,
    Do,
    Expr,
    Local,
    Loop,
    Num,
    Op,
    Part,
    Statement,
    Str,
    Try,
    Unread,
    With,
)
from legacy2mcp.analysis.analyzers.delphi.values import (
    EMPTY,
    GAP,
    MAX_WORK,
    NOTHING_KNOWN,
    State,
    Texts,
    classify,
    fill,
    format_text,
    join,
    mark,
    marks,
    not_read_yet,
    read,
    replace_text,
    union,
    unmarked,
)
from legacy2mcp.analysis.analyzers.vb6.body import NOT_FOR_REPORT, host_of
from legacy2mcp.analysis.model import SideEffect

_MAX_DEPTH = 40  # of blocks inside each other that are followed in order
_MAX_CALL = 80  # characters of a call in the report
_LOOP_ROUNDS = 3
_MAX_RUNS = 24
_SLOTS = ("sql", "insertsql", "modifysql", "deletesql", "refreshsql", "table", "proc", "method", "program", "provider")
# `clRed`, `mrOk`, `WM_USER`: a constant of a library, not a function without arguments
_CONSTANT = re.compile(r"(?:[a-z]{1,4}[A-Z]\w*|[A-Z][A-Z0-9_]+|E[A-Z]\w+|T[A-Z]\w+)$")
# A function that can't be seen, called without brackets: it reads like a value, unless its name says it acts
_ACTS = re.compile(
    r"(?:do|run|exec|execute|save|store|post|send|delete|remove|insert|add|append|update|write|create|set|put|apply|process|import|export|commit|call"
    r"|start|stop|print|move|copy|clear|reset|close|open|load|register|cancel|confirm|generate|import|sync|upload|download|make|build|drop|truncate|erase"
    r"|exclu\w*|grava\w*|insere\w*|inclu\w*|alter\w*|atualiza\w*|salva\w*|apaga\w*|elimina\w*|guarda\w*|borra\w*|actualiza\w*|envia\w*|exporta\w*|importa\w*)"
    r"(?=[A-Z_0-9]|$)",
    re.I,
)
# A cast to a type of a library that isn't here: `TcxEdit(Sender)`
_TYPE_NAME = re.compile(r"T(?:frx?|cx|dx|adv|jv|rz|pp|ql|id|ib|fd|my|ms|ora|uni)?(?!CP|LS)[A-Z]|[IP][A-Z][a-z]")
_EXCEPTION = re.compile(r"E[A-Z][a-z]\w+$")
# commctrl.pas: `TreeView_GetItem` and the like send a message to a control
_WINDOW_MACRO = re.compile(r"(?:treeview|listview|header|tabctrl|toolbar|datetime|monthcal|imagelist|animate|updown)_")
# Messages that ask a control or window for something on the screen
_WINDOW_MESSAGE = re.compile(r"(?:em|lb|cb|lvm|tvm|tcm|tb|hdm|dtm|mcm|pbm|sb|bm|stm|ttm|udm|tbm|rb)_|wm_(?:setredraw|[hv]scroll|settext|gettext|getfont|setfont"
                             r"|syscommand|nclbuttondown|copy|cut|paste|undo|paint|erasebkgnd|size|move|seticon|geticon|setfocus|killfocus|changeuistate|nextdlgctl)$")
_FILLS = frozenset(  # functions of the libraries that change a variable they are given
    "delete insert setlength setstring str val read readln getdir move copymemory movememory fillchar zeromemory uniquestring blockread fileread"
    " strpcopy strcopy strcat strlcopy strplcopy trystrtoint trystrtofloat trystrtodate decodedate decodetime inputquery getmem reallocmem new"
    " exchange swap loadstring getmodulefilename gettemppath gettempfilename getwindowtext getcomputername getusername readfile reallocmemory".split()
)
_LEAVES = frozenset(("exit", "abort", "halt", "raiselastoserror", "raiselastwin32error"))
_SYSTEM_UNITS = frozenset(
    "system winapi vcl fmx data soap xml web datasnap firedac rest sysutils windows classes messages dialogs forms controls graphics strutils dateutils math"
    " variants shellapi ioutils types stdctrls extctrls registry inifiles fileutil lazfileutils lazutf8 process comobj activex db ansistrings character".split()
)
# Setting these from code runs the handler as if the user had done it
_CHANGES = {
    "text": ("onchange",), "checked": ("onclick", "onchange"), "position": ("onchange",), "value": ("onchange",), "date": ("onchange",),
    "ischecked": ("onchange",), "down": ("onclick",), "lines": ("onchange",),
}
_OBJECT_SLOT = "sql"


_ENDS = ("free", "destroy", "disposeof")


class Ref(NamedTuple):
    """What an expression gives: its type, the objects it can be and the texts it can hold."""

    type: Type = VALUE
    ids: tuple[str, ...] = ()
    texts: Texts | None = None
    slot: str = ""
    static: bool = False  # the class itself, as in `TOrder.Create`
    new: bool = False
    procs: tuple[Proc, ...] = ()
    also: tuple[Type, ...] = ()  # the other types it can have


NOTHING = Ref(texts=NOTHING_KNOWN)
_OBJECT = Type("object")


class Body:
    def __init__(self, world: World, proc: Proc, recording: bool):
        self.world = world
        self.project = world.project
        self.proc = proc
        self.unit: Unit = proc.unit
        self.recording = recording
        self.effects: dict[tuple[str, ...], SideEffect] = {}
        self.calls: dict[str, int] = {}
        self.pushed: list[tuple[str, int]] = []  # SQL that only the callers know
        self.in_memory: dict[str, tuple[str, int]] = {}  # component of a form file that is changed, without a database -> (call, line)
        self.summary = Summary()
        self.known = world.summary(proc)
        self.state = State(self._initial)
        self.dirty: set[str] = set()
        self.published: dict[str, Texts] = {}
        self.scopes: list[Ref] = []
        self.exits: list[dict[str, Texts]] = []
        self.breaks: list[list[dict[str, Texts]]] = []
        self.dead = False
        self.mixed = False
        self.work = 0
        self.depth = 0
        self.outer: list[Proc] = []
        above = proc.outer
        while above is not None:
            self.outer.append(above)
            above = above.outer
        self.owner: ClassInfo | None = (self.outer[-1] if self.outer else proc).owner
        self.shares = bool(proc.nested or proc.outer)  # a nested routine sees these variables
        self.params: dict[str, int] = {}
        self.types: dict[str, str] = {}
        self.locals_of: dict[str, tuple[Proc, str]] = {}
        for level in reversed([proc, *self.outer]):
            for part in level.parts:
                for param in part.header.params:
                    self.locals_of[param.name.lower()] = (level, param.type)
                for name, kind in part.locals.items():
                    self.locals_of[name] = (level, kind)
            returns = next((p.header.returns for p in level.parts if p.header.returns), "")
            if returns:
                self.locals_of["result"] = (level, returns)

    # -- the whole routine ----------------------------------------------------

    def run(self) -> Summary:
        for part in self.proc.parts:
            self.params = {p.name.lower(): i for i, p in enumerate(part.header.params)}
            self.state.now = {}
            self.dead = False
            self.exits = []
            self.scopes = []
            jumps = _jumps(part.body)
            self.anywhere: dict[str, Texts] | None = {} if jumps else None
            self.state.traces = [self.anywhere] if self.anywhere is not None else []
            self.mixed = part.mixed
            self.part = part
            if jumps:
                self._rounds([part.body])
            else:
                self.block(part.body)
            if not self.dead:
                self.exits.append(self.state.copy())
            if self.exits:
                self.state.merge(self.exits)
            self._publish()
            self._leave()
        return self.summary

    def _leave(self) -> None:
        """What the callers can see of this routine."""
        if "result" in self.locals_of and self.locals_of["result"][0] is self.proc:
            ident = self._local_id("result")
            self.summary.result = union(self.summary.result, map(read, self.state.get(f"{ident}|")))
            ids = self._objects(ident)
            self.summary.result_ids = tuple(dict.fromkeys([*self.summary.result_ids, *(i for i in ids if not i.startswith("l:"))]))
            self.summary.result_sql = union(self.summary.result_sql, *(map(read, self.state.get(f"{i}|{_OBJECT_SLOT}")) for i in ids))

    def _initial(self, key: str) -> Texts:
        if key[0] == "@":
            return (key[1:],)
        ident, _, slot = key.partition("|")
        if ident.startswith("l:"):
            name = ident[2:]
            if name in self.params:
                return (mark(self.params[name], slot),)
            return NOTHING_KNOWN if slot or name == "result" else EMPTY
        if ident == ANY or ident.startswith("n:"):
            return NOTHING_KNOWN
        return self.world.initial(key)

    # -- objects and texts ----------------------------------------------------

    def _local_id(self, name: str) -> str:
        level = self.locals_of[name][0]
        return f"{level.key}!{name}" if self.shares else f"l:{name}"

    def _objects(self, ident: str) -> tuple[str, ...]:
        return self.state.get(f"@{ident}")

    def _texts(self, ref: Ref) -> Texts:
        if ref.texts is not None:
            return ref.texts
        if not ref.ids:
            return NOTHING_KNOWN
        return union(*(self.state.get(f"{i}|{ref.slot}") for i in ref.ids))

    def _get(self, ids: tuple[str, ...], slot: str) -> Texts:
        return union(*(self.state.get(f"{i}|{slot}") for i in ids)) if ids else NOTHING_KNOWN

    def _set(self, ids: tuple[str, ...], slot: str, texts: Texts) -> None:
        self.work += sum(map(len, texts))
        if self.work > MAX_WORK:
            texts = NOTHING_KNOWN
        weak = len(ids) != 1
        for ident in ids or (ANY,):
            if ident == ANY:
                self.dirty.add(f"*{self.unit.path}|{slot}")
                self.state.set(f"*{self.unit.path}|{slot}", union(self.state.now.get(f"*{self.unit.path}|{slot}", ()), texts))
                continue
            key = f"{ident}|{slot}"
            self.state.set(key, union(self.state.get(key), texts) if weak else texts)
            if ident.startswith("l:"):
                if slot and ident[2:] in self.params:
                    self.summary.changed.add(self.params[ident[2:]])
            elif not ident.startswith("n:"):
                self.dirty.add(key)

    def _publish(self) -> None:
        """From here on other routines can see what this one stored."""
        for key in self.dirty:
            texts = self.state.now.get(key)
            if texts is not None and self.published.get(key) != texts:
                self.published[key] = texts
                self.world.store(key, texts, self.proc.key)

    def _fresh(self, ids: tuple[str, ...]) -> None:
        for slot in _SLOTS:
            self._set(ids, slot, ("rmGET",) if slot == "method" else EMPTY)

    # -- statements -----------------------------------------------------------

    def block(self, body: list[Statement]) -> None:
        self.depth += 1
        for statement in body:
            self.statement(statement)
        self.depth -= 1

    def statement(self, node: Statement) -> None:
        if isinstance(node, Do):
            self._do(node)
        elif isinstance(node, Assign):
            self._assign(node)
        elif isinstance(node, Branch):
            for test in node.tests:
                self.value(test)
            self._branches(node.bodies, node.complete)
        elif isinstance(node, Loop):
            self._loop(node)
        elif isinstance(node, With):
            for expr in node.objects:
                self.scopes.append(self.value(expr))
            self.block(node.body)
            del self.scopes[len(self.scopes) - len(node.objects):]
        elif isinstance(node, Try):
            self._try(node)
        elif isinstance(node, Local):
            given = self.value(node.value) if node.value is not None else None
            for name in node.names:
                kind = node.type or (given.type.name if given is not None and given.type.cls is None else "")
                self.locals_of[name] = (self.proc, kind)
                if given is not None:
                    self._keep(self._local_id(name), given, self.project.type_of(node.type, self.unit) if node.type else given.type)
        elif isinstance(node, Unread):
            if node.kind == "include":
                self.add("unresolved", "unknown", node.what, node.line, verb="include")
            elif node.kind == "label" and self.anywhere:  # a jump can come here from anywhere in the routine
                for key, texts in list(self.anywhere.items()):
                    self.state.set(key, union(self.state.get(key), texts))
            elif node.kind in ("asm", "parse error"):
                self.add("unresolved", "unknown", node.what, node.line, verb="parse error")

    def _do(self, node: Do) -> None:
        expr = node.expr
        if isinstance(expr, Chain) and expr.name and not expr.inherited:
            name = expr.name.lower()
            if len(expr.parts) <= 1 and (not expr.parts or expr.parts[0].kind == "(") and name not in self.locals_of:
                if name in ("break", "continue") and self.breaks:
                    self.breaks[-1].append(self.state.copy())
                    self.dead = True
                    return
                if name in _LEAVES and not self._found_in_scopes(name):
                    for arg in expr.parts[0].args if expr.parts else []:
                        given = self.value(arg)
                        if name == "exit" and "result" in self.locals_of:
                            self._keep(self._local_id("result"), given, given.type)
                    self.exits.append(self.state.copy())
                    self.dead = True
                    return
        self.value(expr, True)

    def _branches(self, bodies: list[list[Statement]], complete: bool) -> None:
        before = self.state.copy()
        was_dead = self.dead
        ends = [] if complete and bodies else [before]
        for body in bodies:
            self.state.now = dict(before)
            self.dead = was_dead
            self.block(body)
            if not self.dead or was_dead:
                ends.append(self.state.now)
        self.dead = was_dead or not ends
        if ends:
            self.state.merge(ends)

    def _rounds(self, bodies: list[list[Statement]]) -> None:
        """Repeat until nothing new is stored; what still changes then is not known."""
        for attempt in range(_LOOP_ROUNDS):
            before = self.state.copy()
            self.breaks.append([])
            was_dead = self.dead
            for body in bodies:
                self.block(body)
            ends = [before, *self.breaks.pop(), self.state.now]
            self.dead = was_dead
            self.state.merge(ends)
            changed = [key for key, texts in self.state.now.items() if key not in before or before[key] != texts]
            if not changed or self.depth > _MAX_DEPTH or attempt == _LOOP_ROUNDS - 1:
                return
            if attempt == _LOOP_ROUNDS - 2 or self.work > MAX_WORK:
                for key in changed:
                    if key[0] != "@":
                        self.state.now[key] = union(self.state.now[key], NOTHING_KNOWN)

    def _loop(self, node: Loop) -> None:
        for expr in node.header:
            self.value(expr)
        if node.source is not None:
            source = self.value(node.source)
            if isinstance(node.variable, Chain) and node.variable.name:
                name = node.variable.name.lower()
                if name not in self.locals_of and self._member_of_self(name) is None:
                    self.locals_of[name] = (self.proc, "")
                if name in self.locals_of:
                    ident = self._local_id(name)
                    item = self._item_type(source.type)
                    if item.cls is not None and not self.locals_of[name][1]:
                        self.locals_of[name] = (self.proc, item.cls.decl.name.lower())
                    self._set((ident,), "", source.texts or NOTHING_KNOWN)
                    self.state.set(f"@{ident}", (ANY,))
        elif isinstance(node.variable, Chain) and node.variable.name.lower() in self.locals_of:
            self._set((self._local_id(node.variable.name.lower()),), "", NOTHING_KNOWN)
        self._rounds([node.body])

    def _try(self, node: Try) -> None:
        before = self.state.copy()
        was_dead = self.dead
        trace: dict[str, Texts] = {}
        self.state.traces.append(trace)
        self.block(node.body)
        self.state.traces.pop()
        end, body_dead = self.state.now, self.dead
        anywhere = dict(before)
        for key, texts in trace.items():
            anywhere[key] = union(before[key] if key in before else self._initial(key), texts)
        ends = [] if body_dead and not was_dead else [end]
        for body in node.handlers:
            self.state.now = dict(anywhere)
            self.dead = was_dead
            self.block(body)
            if not self.dead or was_dead:
                ends.append(self.state.now)
        if node.final is not None:
            self.state.now = dict(anywhere)  # also after an exception anywhere in the body
            self.dead = was_dead
            self.block(node.final)
            if ends and trace:
                self.state.now = end
                self.block(node.final)
                ends = [self.state.now]
            elif ends:
                ends = [self.state.now]
        self.dead = was_dead or not ends
        if ends:
            self.state.merge(ends)

    # -- assignments ----------------------------------------------------------

    def _keep(self, ident: str, given: Ref, kind: Type) -> None:
        """`Variable := value`, for a text or an object."""
        if kind.cls is None and kind.tag in api.GENERAL:
            self._remember_type(ident, given, kind)
        self._set((ident,), "", self._texts(given) if given.slot != "sql" or given.type.tag != "strings" else NOTHING_KNOWN)
        if kind.tag in ("value", "routine") and kind.cls is None and not given.ids:
            if given.procs:
                self._remember_routine(ident, given.procs)
            return
        if kind.tag == "ole":  # `Conn := CreateOleObject('ADODB.Connection')`
            self.state.set(f"{ident}|type", (given.type.tag,))
        local = ident.startswith("l:")
        if given.new:
            self.state.set(f"@{ident}", (ident,))
            self._fresh((ident,))
            return
        if kind.tag == "strings" and given.slot and given.slot != "sql":  # `List := Query1.InsertSQL`
            self.state.set(f"@{ident}", (ident,))
            self._set((ident,), "sql", self._texts(given))
            return
        ids = given.ids
        if local or "!" in ident:
            self.state.set(f"@{ident}", ids or (ANY,))
            return
        self._share(ident, ids)

    def _remember_type(self, ident: str, given: Ref, kind: Type) -> None:
        if given.type.tag == "value" and given.type.cls is None:  # `Stream := nil`
            return
        for one in (given.type, *given.also):
            special = one.cls is not None or one.name and one.tag not in ("unknown", "any", "routine") and one.name != kind.name
            one = one if special else kind
            self.world.held.setdefault(self._held_key(ident), {})[one.tag, one.name, one.cls.key if one.cls is not None else ""] = one

    def _share(self, ident: str, ids: tuple[str, ...]) -> None:
        """A field that keeps an object from elsewhere."""
        for other in ids or (ANY,):
            if other.startswith("l:") and other[2:] in self.params:
                self.summary.kept.setdefault(self.params[other[2:]], set()).add(ident)
                self._set((ident,), "sql", NOTHING_KNOWN)
            elif other == ANY or other.startswith(("l:", "n:")) or "!" in other:
                for slot in _SLOTS:
                    self._set((ident,), slot, self._get((other,), slot))
                if other != ANY:
                    self._escape(other)
            elif other != ident:
                self.world.join(ident, other)

    def _escape(self, ident: str) -> None:
        """What becomes of the object elsewhere isn't followed."""
        for slot in _SLOTS:
            self._set((ident,), slot, union(self._get((ident,), slot), NOTHING_KNOWN))

    def _remember_routine(self, ident: str, procs: tuple[Proc, ...]) -> None:
        """A routine in a variable or field. In one like `FOnSave` it is an event handler."""
        event = re.split(r"[.!:]", ident)[-1].startswith(("on", "fon", "before", "after"))
        for proc in procs:
            self.world.add_event(ident, "", proc)
            if event:
                self.world.set_in_code.setdefault(proc.key, proc)

    def _assign(self, node: Assign) -> None:
        target = node.target
        if not isinstance(target, Chain):
            self.value(target)
            self.value(node.value)
            return
        last = target.parts[-1] if target.parts else None
        name = (last.name if last is not None and last.kind == "." else target.name if last is None else "").lower()
        if name.startswith(("on", "before", "after")) or self._holds_routine(target):
            procs = self._routines_named(node.value)
            given = Ref(Type("routine"), procs=tuple(procs)) if procs else self.value(node.value)
        else:
            given = self.value(node.value)
        if node.grows:
            given = given._replace(texts=join([self._texts(self.value(target)), self._texts(given)]))
        if last is None:
            self._assign_name(target, given, node)
            return
        owner = self._chain(target, len(target.parts) - 1)
        if last.kind == ".":
            self._assign_member(owner, last.name, given, node, target)
        elif last.kind == "[":
            for arg in last.args:
                self.value(arg)
            self._assign_item(owner, last, given, node, target)
        elif last.kind == "^" or last.kind == "(":
            self._set(owner.ids, "", NOTHING_KNOWN)

    def _assign_name(self, target: Chain, given: Ref, node: Assign) -> None:
        name = target.name.lower()
        scope = self._found_in_scopes(name)
        if scope is not None:
            self._assign_member(scope, target.name, given, node, target)
            if self._is_guess(scope, name) and name in self.locals_of:
                ident = self._local_id(name)
                self._set((ident,), "", union(self.state.get(f"{ident}|"), self._texts(given)))
            return
        own = [p for p in (self.proc, *self.outer) if name == p.header.name.lower() and p.header.returns]
        if own and name not in self.locals_of:
            name = "result"
        if name in self.locals_of:
            self._keep(self._local_id(name), given, self.project.type_of(self.locals_of[name][1], self.unit))
            return
        if self.owner is not None:
            me = Ref(Type(self.project.type_of(self.owner.decl.name.lower(), self.unit).tag, self.owner.decl.name.lower(), self.owner))
            if self.project.member(self.owner, name) is not None or self._is_member(me.type.tag, name, False):
                self._assign_member(me._replace(ids=(self.owner.key,)), target.name, given, node, target)
                return
        found = self.project.variable(self.unit, name)
        if found is not None:
            home, kind = found
            self._keep(self.world.one(f"{home.path}::{name}"), given, self.project.type_of(kind, home))

    def _assign_member(self, owner: Ref, shown: str, given: Ref, node: Assign, target: Chain) -> None:
        if owner.also:
            for kind in (owner.type, *owner.also):
                self._assign_member(owner._replace(type=kind, also=()), shown, given, node, target)
            return
        name = shown.lower()
        call = _shown(target)
        cls = owner.type.cls
        if cls is not None:
            member = self.project.member(cls, name)
            for _ in range(10):  # a property can stand for another one
                if member is None or member.kind != "property" or member.prop is None:
                    break
                write = member.prop.write
                if not write:
                    member = None
                    break
                following = self.project.member(member.owner, write.partition(".")[0])
                if following is not None and following.kind == "method":
                    self._call_method(cls, following.name, [given], node.line, call, owner)
                    return
                if following is None or following == member:
                    break
                member = following
            if member is not None and member.kind in ("field", "component"):
                self._keep(self._field_id(member), given, self.project.type_of(member.type, member.owner.unit))
                return
        self._assign_library(owner, name, given, node.line, call)

    def _assign_item(self, owner: Ref, last: Part, given: Ref, node: Assign, target: Chain) -> None:
        tag = owner.type.tag
        call = _shown(target)
        if owner.type.cls is not None:
            default = next((p for c in self.project.ancestors(owner.type.cls) for p in c.decl.properties.values() if p.default), None)
            if default is not None:
                self._assign_member(owner, default.name, given, node, target)
                return
        if tag in api.DATASETS or tag == "field values":
            self._field_write(owner, call, node.line)
        elif tag == "strings":
            slot = owner.slot or "sql"
            self._set(owner.ids, slot, self._line_replaced(self._get(owner.ids, slot), last.args, self._texts(given)))
        elif tag == "macros" and owner.ids:
            return
        else:
            self._set(owner.ids, "", union(self._get(owner.ids, ""), self._texts(given)))
            if owner.ids and given.ids:
                for ident in given.ids:
                    if ident != ANY:
                        self._escape(ident)

    @staticmethod
    def _line_replaced(texts: Texts, args: list[Expr], new: Texts) -> Texts:
        if len(args) != 1 or not isinstance(args[0], Num) or not args[0].text.isdecimal():
            return NOTHING_KNOWN
        at = int(args[0].text)
        found = []
        for text in texts:
            lines = text.split("\n")
            if at >= len(lines) or any(GAP in line or marks(line) for line in lines[:at + 1]):  # it can be more than one line
                return NOTHING_KNOWN
            found += ["\n".join([*lines[:at], line, *lines[at + 1:]]) for line in new]
        return union(found)

    def _assign_library(self, owner: Ref, name: str, given: Ref, line: int, call: str) -> None:
        tag, ids = owner.type.tag, owner.ids
        texts = self._texts(given)
        sql_owner = tag in api.DATASETS or tag in ("command", "updatesql")
        if tag == "memory" and name in api.REPLACES:
            self._in_memory(owner, call, line)
        if sql_owner and name in api.SQL_PROPERTIES:
            self._set(ids, api.SQL_PROPERTIES[name], self._get(given.ids, given.slot or "sql") if given.type.tag == "strings" else texts)
        elif sql_owner and name in api.TABLE_PROPERTIES:
            self._set(ids, api.TABLE_PROPERTIES[name], texts)
        elif tag == "strings":
            slot = owner.slot or "sql"
            if name == "text":
                self._set(ids, slot, texts)
            elif name in ("commatext", "delimitedtext", "strings", "values", "valuefromindex"):
                self._set(ids, slot, NOTHING_KNOWN)
        elif name in api.ACTING and (sql_owner or tag == "connection"):
            off = texts == ("False",)
            if tag == "connection":
                self._trigger(ids, ("beforedisconnect", "afterdisconnect") if off else ("beforeconnect", "onlogin", "afterconnect"), line)
            elif off:
                self._trigger(ids, api.EVENTS_OF["close"], line)
            else:
                self.library(owner, "open", [], call, line)
        elif name in ("connected", "active") and tag in ("socket", "smtp", "ftp") and texts != ("False",):
            self.library(owner, "connect", [], call, line)
        elif name.startswith(("on", "before", "after")) and (given.procs or given.type.tag == "routine"):
            for ident in ids:
                for proc in given.procs:
                    self.world.add_event(ident, name, proc)
            for proc in given.procs:
                self.world.set_in_code.setdefault(proc.key, proc)
            if tag == "web action":
                self._route(ids, line).handlers += [p for p in given.procs if p not in self._route(ids, line).handlers]
        elif tag == "web action" and name in ("pathinfo", "methodtype", "name", "producer"):
            route = self._route(ids, line)
            if name == "pathinfo":
                route.path = union(route.path, texts)
            elif name == "methodtype":
                route.method = union(route.method, texts)
            elif name == "producer":
                route.producer = route.producer or "a producer component"
        elif tag == "field" and name in api.FIELD_VALUES:
            self._field_write(owner, call, line)
        elif tag == "field values":
            self._field_write(owner, call, line)
        elif name == "size" and tag in ("file stream", "stream"):  # it cuts or extends the file
            self.library(owner, "writebuffer", [], call, line)
        elif name in ("method", "methodstring", "requestmethod") and tag in ("http", "rest"):
            self._set(ids, "method", texts)
        elif tag == "process" and name == "active":  # of Free Pascal: True starts it
            if texts != ("False",):
                self.library(owner, "execute", [], call, line)
        elif tag == "process" and name in ("executable", "commandline", "applicationname"):
            self._set(ids, "program", texts)
        elif tag == "client" and name == "providername":
            self._set(ids, "provider", texts)
        elif tag == "unknown" and name not in api.COMMON and name not in api.FORM_SAFE:
            component = any(self.world.component(i) is not None for i in ids)
            if not component or name in api.ACTING or name in api.SQL_PROPERTIES or _ACTS.match(name):
                self.add("unresolved", "unknown", call, line)
        if name in _CHANGES and tag not in ("field", "params"):
            self._trigger(ids, _CHANGES[name], line)
        elif name == "recno" and tag in api.DATASETS:
            self._trigger(ids, api.EVENTS_OF["move"], line)

    def _route(self, ids: tuple[str, ...], line: int) -> Route:
        ident = ids[0] if len(ids) == 1 else f"{ANY}{line}"
        key = f"{self.proc.key}|{ident}"
        route = self.world.routes.get(key)
        if route is None:
            at = int(ident[2:]) if ident.startswith("n:") and ident[2:].isdecimal() else line
            route = self.world.routes[key] = Route(self.unit.path, at, self.unit.path, module=self.owner)
        return route

    def _field_write(self, owner: Ref, call: str, line: int) -> None:
        dataset = self._dataset_of(owner)
        if dataset.type.tag == "memory":
            self._in_memory(dataset, call, line)
            return
        self.add("db", "write", call, line, self._table(dataset), "update")
        if owner.type.tag == "field":
            self._trigger(owner.ids, ("onchange", "onvalidate", "onsettext"), line)

    def _in_memory(self, dataset: Ref, call: str, line: int) -> None:
        for ident in dataset.ids:
            if self.world.component(ident) is not None:
                self.in_memory.setdefault(self.world.one(ident), (call, line))

    def _dataset_of(self, owner: Ref) -> Ref:
        """The dataset a field belongs to: the one it was asked from, or the one it is written under in the form."""
        if owner.type.tag != "field":
            return owner
        for ident in owner.ids:
            if ident.startswith("of:"):
                parent = tuple(i[3:] for i in owner.ids if i.startswith("of:"))
                return Ref(Type(owner.type.name or "query"), parent)
        for ident in owner.ids:
            found = self.world.dataset_of_field(ident)
            if found is not None:
                return Ref(self.project.type_of(found[1], self.unit), (found[0],))
        return Ref(Type("query"))

    def _table(self, dataset: Ref) -> str:
        if not dataset.ids:
            return ""
        names = {t for t in self._get(dataset.ids, "table") if t and t != GAP}
        if not names:
            names = {classify(unmarked(t))[1] for t in self._get(dataset.ids, "sql") if t}
        name = names.pop() if len(names) == 1 else ""
        return "" if GAP in name or marks(name) else name

    # -- effects --------------------------------------------------------------

    def add(self, kind: str, op: str, call: str, line: int, detail: str = "", verb: str = "") -> None:
        if not self.recording:
            return
        if GAP in detail or marks(detail) or len(detail) > 120 or NOT_FOR_REPORT.search(detail) and kind != "http_out":
            detail = ""
        same = (kind, op, verb, detail, "" if detail else call)
        self.effects.setdefault(same, SideEffect(kind=kind, op=op, call=call[:_MAX_CALL], line=line, detail=detail, verb=verb))

    def _run_sql(self, texts: Texts, call: str, line: int, macros: bool = False, reading: bool = False) -> None:
        some = [t for t in texts if t.strip()] or [GAP]
        for text in some:
            self.work += len(text)
            op, detail, verb = classify(unmarked(text), macros)
            if self.mixed and op == "read":
                op, detail, verb = "unknown", "", ""
            if op == "unknown" and marks(text):
                run = Run(read(text), reading, macros)
                if len(self.summary.runs) < _MAX_RUNS:
                    self.summary.runs.add(run)
                    if self.known is not None and run in self.known.runs:
                        self.pushed.append((call, line))
                        continue
            self.add("db", op, call, line, detail, verb)

    def _call(self, proc: Proc, args: list[Ref], line: int, call: str) -> Ref:
        self._publish()
        if self.recording:
            self.calls.setdefault(proc.key, line)
        self.world.callers.setdefault(proc.key, set()).add(self.proc.key)
        summary = self.world.summary(proc)
        given = self._given(args)
        if summary is not None:
            for run in sorted(summary.runs):
                self._run_sql(fill((run.text,), given), call, line, run.macros, run.reading)
        self._after(proc, args, summary)
        returns = next((p.header.returns for p in proc.parts if p.header.returns), "")
        kind = self.project.type_of(returns, proc.unit) if returns else VALUE
        if summary is None:
            return Ref(kind, (ANY,) if returns else (), NOTHING_KNOWN)
        texts = fill(summary.result, given) if summary.result else NOTHING_KNOWN
        ids = summary.result_ids
        if not ids and returns and kind.tag != "value":
            ident = f"n:{line}"
            ids = (ident,)
            self._set(ids, "sql", fill(summary.result_sql, given) if summary.result_sql else NOTHING_KNOWN)
        return Ref(kind, tuple(self.world.one(i) for i in ids), texts)

    def _given(self, args: list[Ref]):
        def given(position: int, slot: str) -> Texts:
            if position >= len(args):
                return NOTHING_KNOWN
            return self._get(args[position].ids, slot) if slot else self._texts(args[position])

        return given

    def _after(self, proc: Proc, args: list[Ref], summary: Summary | None) -> None:
        """What a call can have changed."""
        for key in [k for k in self.state.now if k[0] not in "@*" and not k.startswith(("l:", "n:"))]:
            if self.world.can_store(proc, key):
                self.state.set(key, union(self.state.now[key], self.world.initial(key)))
        for position, arg in enumerate(args):
            by_ref = any(position < len(p.header.params) and p.header.params[position].mode in ("var", "out") for p in proc.parts)
            if by_ref and arg.ids and not arg.slot:
                self._set(arg.ids, "", NOTHING_KNOWN)
            if not arg.ids or arg.type.tag == "value" and arg.type.cls is None:
                continue
            slots = [arg.slot] if arg.slot else ["sql", "insertsql", "modifysql", "deletesql", "table", "proc", "method", "program"]
            for ident in arg.ids:
                if ident.startswith("l:") and ident[2:] in self.params:
                    self.summary.passed.setdefault(self.params[ident[2:]], set()).add((proc.key, position))
            if summary is None:  # the first pass: whether it changes the object is known in the next one
                for ident in arg.ids:
                    if not ident.startswith(("l:", "n:")) and ident != ANY:
                        for slot in slots:
                            self.state.set(f"{ident}|{slot}", (not_read_yet(f"{ident}|{slot}"),))
            elif position in summary.changed or by_ref:
                for slot in slots:
                    self._set(arg.ids, slot, NOTHING_KNOWN)
            for field in sorted(summary.kept.get(position, ())) if summary is not None else ():
                self._share(field, arg.ids)

    def _trigger(self, ids: tuple[str, ...], events: tuple[str, ...], line: int) -> None:
        for ident in ids:
            for event in events:
                for proc in list(self.world.events.get((self.world.one(ident), event), {}).values()):
                    self._call(proc, [], line, proc.qualname)

    # -- expressions ----------------------------------------------------------

    def value(self, expr: Expr, statement: bool = False) -> Ref:
        if isinstance(expr, Str):
            return Ref(texts=(expr.text,))
        if isinstance(expr, Num):
            return NOTHING
        if isinstance(expr, Chain):
            return self._chain(expr, len(expr.parts), statement)
        if isinstance(expr, Anon):
            before = self.state.copy()
            for param in expr.routine.header.params:
                self.locals_of.setdefault(param.name.lower(), (self.proc, param.type))
                self.state.now[f"{self._local_id(param.name.lower())}|"] = NOTHING_KNOWN
            for name, kind in expr.routine.locals.items():
                self.locals_of.setdefault(name, (self.proc, kind))
            was_dead, exits, self.exits = self.dead, self.exits, []
            self._rounds([expr.routine.body])
            self.state.merge([before, self.state.now, *self.exits])
            self.dead, self.exits = was_dead, exits
            return Ref(Type("routine"))
        if expr.op == "+":
            refs = [self.value(item) for item in expr.items]
            texts = join([self._texts(ref) for ref in refs])
            self.work += sum(map(len, texts))
            return Ref(texts=texts if self.work <= MAX_WORK else NOTHING_KNOWN)
        if expr.op == "as" and len(expr.items) == 2:
            ref = self.value(expr.items[0])
            kind = self._named_type(expr.items[1])
            return ref._replace(type=kind, ids=ref.ids or (ANY,), also=())
        if expr.op == "if" and len(expr.items) == 3:
            self.value(expr.items[0])
            one, other = self.value(expr.items[1]), self.value(expr.items[2])
            return Ref(one.type, tuple(dict.fromkeys([*one.ids, *other.ids])), union(self._texts(one), self._texts(other)))
        for item in expr.items:
            self.value(item)
        return NOTHING

    def _named_type(self, expr: Expr) -> Type:
        if isinstance(expr, Chain):
            names = [expr.name, *(p.name for p in expr.parts if p.kind == ".")]
            return self.project.type_of(".".join(names).lower(), self.unit)
        return UNKNOWN

    def _holds_routine(self, target: Chain) -> bool:
        if target.parts:
            return False
        name = target.name.lower()
        if name in self.locals_of:
            return self.project.type_of(self.locals_of[name][1], self.unit).tag == "routine"
        member = self._member_of_self(name)
        if member is not None:
            return self.project.type_of(member.type, member.owner.unit).tag == "routine"
        found = self.project.variable(self.unit, name)
        return found is not None and self.project.type_of(found[1], found[0]).tag == "routine"

    def _routines_named(self, expr: Expr) -> list[Proc]:
        """`Button1.OnClick := SaveOrder` names a method, it doesn't call it."""
        if not isinstance(expr, Chain) or expr.inherited or expr.inner is not None or any(p.kind != "." for p in expr.parts):
            return []
        name = (expr.parts[-1].name if expr.parts else expr.name).lower()
        if expr.parts:
            owner = self._chain(expr, len(expr.parts) - 1)
            return self.project.methods(owner.type.cls, name)[0] if owner.type.cls is not None else []
        if name in self.locals_of:
            return []
        for level in (self.proc, *self.outer):
            if name in level.nested:
                return [level.nested[name]]
        if self.owner is not None and (found := self.project.methods(self.owner, name)[0]):
            return found
        return self.project.routines(self.unit, name)

    def _member_of_self(self, name: str) -> Member | None:
        return self.project.member(self.owner, name) if self.owner is not None else None

    def _me(self) -> Ref:
        assert self.owner is not None
        return Ref(self.project.type_of(self.owner.decl.name.lower(), self.owner.unit), (self.owner.key,))

    def _found_in_scopes(self, name: str, called: bool = False) -> Ref | None:
        """The object of a surrounding `with` that has a member of this name, the last object first."""
        for scope in reversed(self.scopes):
            if name in _ENDS and scope.type.cls is not None and scope.type.cls.decl.kind != "record":  # every object has these
                return scope
            if scope.type.cls is not None and self.project.member(scope.type.cls, name) is not None:
                return scope
            if self._is_member(scope.type.tag, name, called):
                return scope
        return None

    @staticmethod
    def _is_member(tag: str, name: str, called: bool, common: bool = True) -> bool:
        if tag in ("value", "own", "routine"):
            return False
        if name in api.EFFECTS.get(tag, ()) or name in api.SAFE.get(tag, ()) or (tag, name) in api.MEMBERS:
            return True
        if tag in api.DATASETS or tag in ("command", "updatesql"):
            if name in api.SQL_PROPERTIES or name in api.TABLE_PROPERTIES or name in ("active", "providername"):
                return True
        if tag == "strings" and name in _STRINGS or tag == "field" and name in api.FIELD_VALUES or tag == "form" and name in api.FORM_SAFE:
            return True
        if tag == "web action" and name in ("pathinfo", "methodtype", "onaction", "producer", "default", "enabled", "name"):
            return True
        if tag in ("http", "rest") and name in ("method", "methodstring", "requestmethod"):
            return True
        if called and (name in api.FUNCTIONS or name in api.SAFE_FUNCTIONS):
            return False
        return common and (name in api.COMMON or name in api.ANY_MEMBER or name.startswith(("onc", "ond", "one", "onk", "onm", "ong")))

    def _chain(self, chain: Chain, end: int, statement: bool = False) -> Ref:
        """Follow `Orders.FieldByName('Id').AsInteger` up to part `end`."""
        parts = chain.parts
        shown = _Shown(chain)
        at = 0
        if chain.inner is not None:
            ref = self.value(chain.inner)
        elif chain.inherited:
            args, at = self._arguments(parts, 0, end)
            ref = self._inherited(chain, args, shown.upto(at))
        elif not chain.name:
            ref = NOTHING
        else:
            at, within = self._skip_units(chain, end)
            name, line = (parts[at - 1].name, parts[at - 1].line) if at else (chain.name, chain.line)
            has_args = at < end and parts[at].kind == "("
            last = at + has_args >= end
            following, args = at, None
            if has_args:
                args, following = self._arguments(parts, at, end)
            ref = self._name(name, line, args, shown.upto(following), statement and last, parts[at].args if has_args else [], within)
            at = following
        while at < end:
            part = parts[at]
            at += 1
            if part.kind == ".":
                args = None
                raw: list[Expr] = []
                last = at >= end
                if at < end and parts[at].kind == "(":
                    raw = parts[at].args
                    args, at = self._arguments(parts, at, end)
                    last = at >= end
                ref = self._member(ref, part.name, part.line, args, shown.upto(at), statement and last, raw)
            elif part.kind == "[":
                for arg in part.args:
                    self.value(arg)
                ref = self._item(ref, part)
            elif part.kind == "(":
                args = [self.value(arg) for arg in part.args]
                ref = self._call_value(ref, args, part.line, shown.upto(at))
        return ref

    def _arguments(self, parts: list[Part], at: int, end: int) -> tuple[list[Ref] | None, int]:
        if at < end and parts[at].kind == "(":
            return [self.value(arg) for arg in parts[at].args], at + 1
        return None, at

    def _skip_units(self, chain: Chain, end: int) -> tuple[int, str]:
        """How many names of `SysUtils.DeleteFile` or `System.SysUtils.DeleteFile` are a unit's, and that unit."""
        name = chain.name.lower()
        if not end or chain.parts[0].kind != "." or name in self.locals_of or self._member_of_self(name) is not None or self._found_in_scopes(name):
            return 0, ""
        at, within = 0, ""
        dotted = name
        for index, part in enumerate(chain.parts[:end]):
            if part.kind != ".":
                break
            if dotted in self.project.named and (dotted == self.unit.name or dotted in (u.lower() for u in self.unit.file.uses)):
                return index + 1, dotted
            if dotted.rpartition(".")[2] in _SYSTEM_UNITS and self.project.variable(self.unit, dotted) is None:
                at, within = index + 1, dotted
            dotted += "." + part.name.lower()
        return at, within

    def _item_type(self, kind: Type) -> Type:
        if kind.item and kind.home is not None:
            return self.project.type_of(kind.item, kind.home)
        return {"fields": Type("field"), "strings": VALUE, "params": Type("params"), "web actions": Type("web action")}.get(
            kind.tag, UNKNOWN if kind.tag == "unknown" else _OBJECT)

    def _item(self, ref: Ref, part: Part) -> Ref:
        kind = ref.type
        if kind.cls is not None:
            default = next((p for c in self.project.ancestors(kind.cls) for p in c.decl.properties.values() if p.default), None)
            if default is not None:
                return self._member(ref, default.name, part.line, [NOTHING] * len(part.args), default.name, False, [])
        if kind.tag == "value":
            return Ref(texts=self._texts(ref) if ref.ids else NOTHING_KNOWN)
        if kind.tag in api.DATASETS:
            return NOTHING
        if kind.tag == "fields":
            return Ref(Type("field", kind.name), ref.ids)
        if kind.tag in ("params", "macros", "ole"):
            return ref
        item = self._item_type(kind)
        if item.tag == "value":
            return Ref(texts=self._texts(ref._replace(texts=None)) if ref.ids and kind.tag == "list" else NOTHING_KNOWN)
        return Ref(item, (ANY,))

    # -- names ----------------------------------------------------------------

    def _name(self, shown: str, line: int, args: list[Ref] | None, call: str, statement: bool, raw: list[Expr], within: str) -> Ref:
        name = shown.lower()
        if not within:
            scope = self._found_in_scopes(name, args is not None)
            if scope is not None and args is None and self._is_guess(scope, name) and self._names_an_object(name):
                scope = None
            if scope is not None:
                if self._is_guess(scope, name):
                    self._also(name, args or [], line, call)
                    if name in self.locals_of and self.project.type_of(self.locals_of[name][1], self.unit).tag == "value":
                        found = self._member(scope, shown, line, args, call, statement, raw)
                        return found._replace(texts=union(self._texts(found), self.state.get(f"{self._local_id(name)}|")))
                return self._member(scope, shown, line, args, call, statement, raw)
            if name == "self" and self.owner is not None:
                return self._me()
            if name in self.locals_of and not (args is not None and name == self.proc.header.name.lower()):
                return self._variable(self._local_id(name), self.project.type_of(self.locals_of[name][1], self.unit), args, line, call, statement)
            for level in (self.proc, *self.outer):
                if name in level.nested:
                    return self._call(level.nested[name], args or [], line, call)
            if self.owner is not None:
                me = self._me()
                if self.project.member(self.owner, name) is not None:
                    return self._member(me, shown, line, args, call, statement, raw)
                if self._is_member(me.type.tag, name, args is not None, common=False):
                    self._also(name, args or [], line, call)
                    return self._member(me, shown, line, args, call, statement, raw)
        procs = self.project.routines(self.unit, name, within)
        if procs:
            return self._any_of([self._call(proc, args or [], line, call) for proc in procs])
        header = self.project.external(self.unit, name, within)
        if header is not None and header.library:
            return self._library_function(name, header.library, args or [], raw, line, call)
        found = self.project.variable(self.unit, name, within)
        if found is not None:
            home, kind = found
            return self._variable(self.world.one(f"{home.path}::{name}"), self.project.type_of(kind, home), args, line, call, statement)
        constant = self.project.constant(self.unit, name, within)
        for part in self.part.constants if hasattr(self, "part") else ():
            if part.name.lower() == name:
                constant = (self.unit, part)
        if constant is not None:
            return Ref(texts=self.world.constant(*constant))
        classes = self.project.find_classes(name, self.unit)
        if classes or name in self.unit.file.aliases or any(name in u.file.aliases for u in self.unit.uses):
            kind = self.project.type_of(name, self.unit)
            if args:  # a cast
                return args[0]._replace(type=kind if kind.tag != "value" or not args[0].type.cls else args[0].type, also=())
            return Ref(kind, static=True)
        return self._library_name(shown, line, args, call, statement, raw)

    def _is_guess(self, scope: Ref, name: str) -> bool:
        """The class isn't in the project, and the name is only in the lists for every object."""
        if scope.type.cls is not None and self.project.member(scope.type.cls, name) is not None:
            return False
        tag = scope.type.tag
        return name not in api.EFFECTS.get(tag, ()) and (tag, name) not in api.MEMBERS and name not in api.SQL_PROPERTIES

    def _names_an_object(self, name: str) -> bool:
        """Whether a variable or field of this name holds an object: then it is meant, not a member that is only guessed."""
        if name in self.locals_of:
            kind = self.project.type_of(self.locals_of[name][1], self.unit)
        elif self.owner is not None and (member := self.project.member(self.owner, name)) is not None:
            if member.kind == "method" or not member.type:
                return False
            kind = self.project.type_of(member.type, member.owner.unit)
        elif (found := self.project.variable(self.unit, name, "")) is not None:
            kind = self.project.type_of(found[1], found[0])
        else:
            return False
        return kind.tag != "value"

    def _also(self, name: str, args: list[Ref], line: int, call: str) -> None:
        """A routine of the project with the same name as a member that a library's class may have: count what both do."""
        for level in (self.proc, *self.outer):
            if name in level.nested:
                self._call(level.nested[name], args, line, call)
                return
        if self.owner is not None and self.scopes and (found := self.project.methods(self.owner, name)[0]):
            for proc in found:
                self._call(proc, args, line, call)
            return
        for proc in self.project.routines(self.unit, name):
            self._call(proc, args, line, call)

    def _variable(self, ident: str, kind: Type, args: list[Ref] | None, line: int, call: str, statement: bool) -> Ref:
        if kind.tag == "routine":
            if args is None and not statement:
                return Ref(kind, (ident,), procs=tuple(self.world.events.get((ident, ""), {}).values()))
            return self._call_value(Ref(kind, (ident,)), args or [], line, call)
        ids = tuple(dict.fromkeys(self.world.one(i) for i in self._objects(ident)))
        if kind.tag == "value" and kind.cls is None or not ids:
            ids = (ident,)
        if kind.tag == "strings":
            return Ref(kind, ids, slot="sql")
        texts = self.state.get(f"{ident}|") if kind.tag in ("value", "unknown", "list", "ole") else None
        if kind.tag == "ole":
            held = self.state.now.get(f"{ident}|type")
            if held and len(held) == 1 and held[0] in ("connection", "query", "command"):
                kind = Type(held[0])
        if kind.cls is None and kind.tag in api.GENERAL and (types := self._held(ident)):
            return Ref(types[0], ids, texts, also=types[1:])
        return Ref(kind, ids, texts)

    def _held(self, ident: str) -> tuple[Type, ...]:
        """What a variable of a general type is known to hold. For a parameter only its callers know."""
        if ident.startswith("l:") and ident[2:] in self.params:
            return ()
        key = self._held_key(ident)
        types = tuple({**self.world.held_before.get(key, {}), **self.world.held.get(key, {})}.values())
        return types if len(types) <= MAX_OVERRIDES else (*types[:MAX_OVERRIDES], UNKNOWN)

    def _held_key(self, ident: str) -> str:
        return f"{self.proc.key}|{ident}" if ident.startswith("l:") else ident

    def _call_value(self, ref: Ref, args: list[Ref], line: int, call: str) -> Ref:
        """A call through a variable: one of the routines that are assigned to it somewhere."""
        if ref.type.tag != "routine":
            return ref
        procs = [p for i in ref.ids for p in self.world.events.get((self.world.one(i), ""), {}).values()]
        if not procs or any(i.startswith("l:") and i[2:] in self.params for i in ref.ids):
            self.add("unresolved", "unknown", call, line)
        for proc in procs:
            self._call(proc, args, line, call)
        return NOTHING

    def _inherited(self, chain: Chain, args: list[Ref] | None, call: str) -> Ref:
        name = (chain.name or (self.outer[-1] if self.outer else self.proc).header.name).lower()
        if self.owner is None:
            return NOTHING
        parents = self.project.ancestors(self.owner)[1:]
        if parents:
            found, _ = self.project.methods(parents[0], name, exactly=True)
            if found:
                result = NOTHING
                for proc in found:
                    result = self._call(proc, args or [], chain.line, call)
                return result
            if self.project.member(parents[0], name) is not None and not any(
                "abstract" in h.words for c in parents for h in c.declared.get(name, ())
            ) and self.project.member(parents[0], name).kind == "method":  # type: ignore[union-attr]
                self.add("unresolved", "unknown", call, chain.line)
                return NOTHING
        tag = self.project.type_of(self.owner.decl.name.lower(), self.owner.unit).tag
        if name != "create" and (name in api.EFFECTS.get(tag, ()) or tag == "source" and name in ("edit", "updaterecord", "applyupdates")):
            return self.library(Ref(Type(tag), (self.owner.key,)), name, args or [], call, chain.line)
        message = not chain.name and name.startswith(("wm", "cm", "cn"))  # `inherited;` in `WMPaste`: what the window does anyway
        if tag == "unknown" and not message and name not in api.COMMON and name not in api.FORM_SAFE and name != "create":
            self.add("unresolved", "unknown", call, chain.line)
        return NOTHING

    # -- members --------------------------------------------------------------

    def _field_id(self, member: Member) -> str:
        return self.world.one(f"{member.owner.key}.{member.name}")

    def _member(self, ref: Ref, shown: str, line: int, args: list[Ref] | None, call: str, statement: bool, raw: list[Expr]) -> Ref:
        if ref.also:
            return self._any_of([self._member(ref._replace(type=kind, also=()), shown, line, args, call, statement, raw) for kind in (ref.type, *ref.also)])
        name = shown.lower()
        cls = ref.type.cls
        if cls is not None:
            member = self.project.member(cls, name)
            for _ in range(10):
                if member is None or member.kind != "property" or member.prop is None or not member.prop.read:
                    break
                following = self.project.member(member.owner, member.prop.read.partition(".")[0])
                if following is None or following == member:
                    break
                if following.kind == "method":
                    result = self._call_method(cls, following.name, args or [], line, call, ref)
                    return self._call_value(result, args or [], line, call) if statement and result.type.tag == "routine" else result
                if "." in member.prop.read:
                    return self._member(self._field(following, None, line, call, False), member.prop.read.partition(".")[2], line, args, call, statement, raw)
                member = following
            if member is not None:
                if member.kind == "method":
                    return self._call_method(cls, name, args or [], line, call, ref)
                if member.kind == "constant":
                    constant = next(c for c in member.owner.decl.constants if c.name.lower() == name)
                    return Ref(texts=self.world.constant(member.owner.unit, constant))
                if member.kind in ("field", "component"):
                    return self._field(member, args, line, call, statement)
                if member.prop is not None and member.type:
                    kind = self.project.type_of(member.type, member.owner.unit)
                    return Ref(kind, (self._field_id(member),))
            if name in ("create", "free", "destroy", "disposeof") or ref.static and name.startswith("create"):
                return self._life(ref, name, args or [], line, call)
        elif (helper := self.project.helper(ref.type.name, name)) is not None:
            return self._call_method(helper, name, args or [], line, call, ref)
        if ref.type.tag == "routine":
            if name == "invoke":
                return self._call_value(ref, args or [], line, call)
            if args is not None or statement:
                self.add("unresolved", "unknown", call, line)
            return NOTHING
        if ref.static and name.startswith("create") and ref.type.tag not in ("file stream", "file writer", "file reader", "TFile", "TDirectory"):
            return self._life(ref, name, args or [], line, call)
        if ref.static and ref.type.tag == "unknown" and name.startswith(("rm", "mt")) and args is None:  # `TRESTRequestMethod.rmGET`
            return Ref(texts=(shown,))
        if ref.type.tag == "own":
            if name not in api.COMMON and name not in ("newinstance", "classinfo", "create", "createfmt", "message", "count", "add"):
                self.add("unresolved", "unknown", call, line)
            return NOTHING
        return self.library(ref, name, args, call, line, statement, raw)

    def _field(self, member: Member, args: list[Ref] | None, line: int, call: str, statement: bool) -> Ref:
        kind = self.project.type_of(member.type, member.owner.unit)
        ident = self._field_id(member)
        if kind.tag == "form" and member.kind == "component":
            return Ref(kind, (ident,))
        return self._variable(ident, kind, args, line, call, statement)

    def _call_method(self, cls: ClassInfo, name: str, args: list[Ref], line: int, call: str, ref: Ref) -> Ref:
        procs, complete = self.project.methods(cls, name, exactly=ref.static)
        results = [self._call(proc, args, line, call) for proc in procs]
        if not complete:
            header = next((h for c in self.project.ancestors(cls) for h in c.declared.get(name, ())), None)
            if header is not None and header.library:
                return self._library_function(name, header.library, args, [], line, call)
            self.add("unresolved", "unknown", call, line)
            if not procs:
                returns = header.returns if header is not None else ""
                return Ref(self.project.type_of(returns, cls.unit) if returns else VALUE, (ANY,) if returns else (), NOTHING_KNOWN)
        kinds = {h.kind for c in self.project.ancestors(cls) for h in c.declared.get(name, ())}
        if "constructor" in kinds:
            return self._life(ref, name, args, line, call, called=True)
        if "destructor" in kinds:
            self._life(ref, name, args, line, call, called=True)
        return self._any_of(results)

    def _any_of(self, results: list[Ref]) -> Ref:
        if len(results) < 2:
            return results[0] if results else NOTHING
        return Ref(results[0].type, tuple(dict.fromkeys(i for r in results for i in r.ids)), union(*(self._texts(r) for r in results)))

    def _life(self, ref: Ref, name: str, args: list[Ref], line: int, call: str, called: bool = False) -> Ref:
        """Creating, showing or freeing an object runs its own handlers too."""
        cls, tag = ref.type.cls, ref.type.tag
        creates = name.startswith("create")
        if cls is not None:
            if not called:
                procs = self.project.methods(cls, "create" if creates else "destroy")[0]
                if not creates and not ref.new:  # `Destroy` is virtual in every class: the object can be of a class below this one
                    procs = [*procs, *(c.procs["destroy"] for c in self.project.descendants(cls) if "destroy" in c.procs)]
                if len(procs) > MAX_OVERRIDES:
                    self.add("unresolved", "unknown", call, line)
                for proc in list({proc.key: proc for proc in procs}.values())[:MAX_OVERRIDES]:
                    self._call(proc, args, line, call)
            if tag == "form":
                self._form_events(cls, api.FORM_EVENTS.get("create" if creates else "free", ()), line)
            if tag == "thread" and creates:
                for proc in self.project.methods(cls, "execute")[0]:
                    self._call(proc, [], line, call)
            for hook in ("afterconstruction",) if creates else ("beforedestruction",):
                for proc in self.project.methods(cls, hook)[0]:
                    self._call(proc, [], line, call)
        elif not creates:
            return NOTHING
        if not creates:
            return NOTHING
        self._fresh((f"n:{line}",))
        return Ref(ref.type, (f"n:{line}",), None, "sql" if tag == "strings" else "", new=True)

    def _form_events(self, cls: ClassInfo, events: tuple[str, ...], line: int) -> None:
        for proc in self.world.form_events(cls, events):
            self._call(proc, [], line, proc.qualname)

    def _wait(self) -> None:
        """The user can do anything now, so other handlers can have run."""
        for key in [k for k in self.state.now if k[0] not in "@*" and not k.startswith(("l:", "n:"))]:
            self.state.set(key, union(self.state.now[key], self.world.initial(key)))

    # -- the libraries --------------------------------------------------------

    def library(self, ref: Ref, name: str, args: list[Ref] | None, call: str, line: int, statement: bool = True, raw: list[Expr] | None = None) -> Ref:
        """A member of an object whose class is not in the project."""
        tag, ids = ref.type.tag, ref.ids
        given = args or []
        raw = raw or []
        if ref.new and name == "free":
            return NOTHING
        fills = api.FILLS.match(name) or tag == "http" and api.EFFECTS["http"].get(name, ("", ""))[1] != "write"
        if fills and tag not in ("file stream", "stream", "own"):
            into = {kind.tag for arg in given for kind in (arg.type, *arg.also)}
            if "file stream" in into:
                self.add("file", "write", call, line)
            elif "stream" in into:
                self.add("unresolved", "unknown", call, line)
        if tag == "strings" and (name in _STRINGS or name == "loadfromfile"):
            return self._strings(ref, name, given, raw, call, line)
        if tag == "source" and name in ("edit", "updaterecord", "applyupdates"):  # it passes them on to its dataset
            return self.library(self.library(ref, "dataset", None, call, line), "edit" if name == "updaterecord" else name, args, call, line)
        if tag == "memory" and name in api.REPLACES and (args is not None or statement):
            self._in_memory(ref, call, line)
        effect = api.EFFECTS.get(tag, {}).get(name) or api.ANY_MEMBER.get(name)
        if effect is None and api.WRITES_FILE.match(name):
            effect = api.ANY_MEMBER["savetofile"]
        if tag == "own" or tag == "http" and name == "request" and args is None:  # `Http.Request.UserAgent`
            effect = None
        if effect is not None:
            return self._effect(effect, ref, name, given, raw, call, line)
        if tag in ("form", "application") or ref.type.cls is not None and tag == "form":
            return self._form_member(ref, name, given, raw, line, call, args is not None or statement)
        if tag in ("control", "unknown") and name in api.CONTROL_EVENTS:
            component = any((self.world.one(i), e) in self.world.events for i in ids for e in api.CONTROL_EVENTS[name])
            self._trigger(ids, api.CONTROL_EVENTS[name], line)
            if component or tag == "control":
                return NOTHING
        if acts_on_event(name) and tag in ("control", "form", "unknown", *api.DATASETS) and (args is not None or statement):
            if any((self.world.one(i), name) in self.world.events for i in ids):  # `Button1.OnClick(Self)`
                self._trigger(ids, (name,), line)
                return NOTHING
        if tag in api.DATASETS:
            self._trigger(ids, api.EVENTS_OF.get(name, ()), line)
        if tag == "connection" and name in ("close", "commit", "rollback"):
            self._trigger(ids, ("beforedisconnect", "afterdisconnect") if name == "close" else (f"before{name}", f"after{name}"), line)
        if tag == "thread" and ref.type.cls is not None and name in ("start", "resume", "execute"):
            for proc in self.project.methods(ref.type.cls, "execute")[0]:
                self._call(proc, [], line, call)
            return NOTHING
        if tag in api.DATASETS or tag in ("command", "updatesql"):
            if name in api.SQL_PROPERTIES:
                slot = api.SQL_PROPERTIES[name]
                return Ref(VALUE, (), self._get(ids, slot)) if name == "commandtext" else Ref(Type("strings"), ids or (ANY,), None, slot)
            if name in api.TABLE_PROPERTIES:
                return Ref(VALUE, (), self._get(ids, api.TABLE_PROPERTIES[name]))
        result = api.MEMBERS.get((tag, name)) or (api.DATA_MEMBERS.get(name) if tag not in ("unknown", "ole", "value") else None)
        if result is not None:
            if result == "field":
                return Ref(Type("field", tag), tuple(f"of:{i}" for i in ids if not i.startswith("of:")) or ids)
            if result == "fields":
                return Ref(Type("fields", tag), tuple(f"of:{i}" for i in ids))
            if result == "web action":
                return Ref(Type("web action"), (f"n:{line}",))
            if result in ("params", "macros", "field values"):
                return Ref(Type(result), ids)
            if result == "dataset":
                found = [d for i in ids if (d := self.world.dataset_behind(i)) is not None]
                return Ref(Type(result) if len(found) != 1 else self.project.type_of(found[0][1], self.unit), tuple(d[0] for d in found) or (ANY,))
            return Ref(Type(result), (ANY,), None, "list" if result == "strings" else "")
        if name in api.SAFE.get(tag, ()) or name in api.COMMON:
            return Ref(_OBJECT, (ANY,)) if tag != "unknown" else Ref(Type("object"), (ANY,))
        if tag == "field" and name in api.FIELD_VALUES:
            return NOTHING
        acts = args is not None or statement
        if tag == "unknown" and (acts or _ACTS.match(name)) or tag in api.STRICT and tag != "unknown" and acts or acts and self._part_acts(ref, name):
            self.add("unresolved", "unknown", call, line)
        return Ref(ref.type if tag == "ole" else UNKNOWN if tag in ("unknown", "answer") else _OBJECT, (ANY,), NOTHING_KNOWN)

    @staticmethod
    def _part_acts(ref: Ref, name: str) -> bool:
        """A call on something a library gave, that only says by its name that it acts."""
        if api.DATA_VERBS.match(name):
            return True
        return ref.type.tag == "object" and not ref.type.name and name not in api.PART_SAFE and api.PART_VERBS.match(name) is not None

    def _strings(self, ref: Ref, name: str, args: list[Ref], raw: list[Expr], call: str, line: int) -> Ref:
        ids, slot = ref.ids, ref.slot or "sql"
        now = self._get(ids, slot)
        first = self._texts(args[0]) if args else NOTHING_KNOWN
        if args and args[0].type.tag == "strings":
            first = self._get(args[0].ids, args[0].slot or "sql")
        if name == "text":
            return Ref(texts=now)
        if name in ("addstrings", "assign") and args and args[0].type.tag != "strings":  # `AddStrings(['select', 'from'])`
            lines = raw[0].items if raw and isinstance(raw[0], Op) and raw[0].op == "set" else None
            first = join([piece for item in lines for piece in (self._texts(self.value(item)), ("\n",))]) if lines else NOTHING_KNOWN
        if name in ("add", "append", "addobject", "addstrings", "addpair"):
            texts = first if name != "addpair" else NOTHING_KNOWN
            self._set(ids, slot, union(*(texts if old == "" else join([(old + "\n",), texts]) for old in now)))
        elif name == "clear":
            self._set(ids, slot, EMPTY)
        elif name in ("assign", "settext"):
            self._set(ids, slot, first)
        elif name in ("insert", "insertobject"):
            at = raw[0].text if raw and isinstance(raw[0], Num) else ""
            new = self._texts(args[1]) if len(args) > 1 else NOTHING_KNOWN
            if at == "0":
                self._set(ids, slot, union(*(join([new, ("\n" + old,)]) for old in now)))
            else:
                self._set(ids, slot, NOTHING_KNOWN)
        elif name == "loadfromfile":
            self._set(ids, slot, NOTHING_KNOWN)
            self.add("file", "read", call, line)
        elif name in ("delete", "loadfromstream", "sort", "exchange", "move", "strings", "customsort"):
            if name == "strings":  # `SQL.Strings[0]` is `SQL[0]`
                return ref
            self._set(ids, slot, NOTHING_KNOWN)
        return NOTHING

    def _form_member(self, ref: Ref, name: str, args: list[Ref], raw: list[Expr], line: int, call: str, acts: bool) -> Ref:
        if ref.type.tag == "application":
            what = api.APPLICATION.get(name)
            if what == "create":
                if args and args[0].type.cls is not None:
                    self._life(args[0]._replace(static=True), "create", [], line, call)
                elif args:
                    self.add("unresolved", "unknown", call, line)
            elif what == "wait":
                self._wait()
            return Ref(Type("form"), (ANY,)) if name == "mainform" else NOTHING
        if name in ("free", "release", "destroy") and ref.type.cls is not None:
            return self._life(ref, "free", args, line, call)
        if name in ("show", "showmodal") and ref.type.cls is None:  # some form: what it does when it opens isn't known
            self.add("unresolved", "unknown", call, line)
        if name in api.FORM_EVENTS and ref.type.cls is not None:
            self._form_events(ref.type.cls, api.FORM_EVENTS[name], line)
        if name in api.WAITS:
            self._wait()
        result = api.MEMBERS.get(("form", name))
        if result:
            return Ref(Type(result), ref.ids)
        if name not in api.FORM_SAFE and name not in api.COMMON and name not in api.FORM_EVENTS:
            if args or acts and ref.type.cls is not None:
                self.add("unresolved", "unknown", call, line)
        return Ref(_OBJECT, (ANY,))

    def _effect(self, effect: tuple[str, str, str, str], ref: Ref, name: str, args: list[Ref], raw: list[Expr], call: str, line: int) -> Ref:
        kind, op, verb, detail = effect
        tag, ids = ref.type.tag, ref.ids
        if kind == "run":
            self._trigger(ids, api.EVENTS_OF["open" if name in ("open", "refresh", "requery", "opencursor") else "run"], line)
            self._run_object(ref, name, args, raw, call, line)
            return Ref(Type("query" if tag == "connection" else "object"), (ANY,), NOTHING_KNOWN)
        if kind == "edit":
            self.add("db", "write", call, line, self._table(ref), verb)
            self._trigger(ids, api.EVENTS_OF.get(name, ()), line)
        elif kind in ("memory", "move", "close", "load"):
            if kind == "memory":
                self._in_memory(ref, call, line)
            self._trigger(ids, api.EVENTS_OF.get({"load": "open"}.get(kind, kind if kind != "memory" else name), ()), line)
        elif kind == "connect":
            self._trigger(ids, ("beforeconnect", "onlogin", "afterconnect"), line)
        elif kind == "field":
            self._field_write(ref, call, line)
        elif kind == "request":
            self.add("http_out", op, call, line, host_of(list(self._texts(args[0]))) if args else "", name if op == "write" else "")
        elif kind in ("method", "rest"):
            given = self._texts(args[0]) if args and name in ("httpmethod", "dorequest", "beginexecute") else self._get(ids, "method")
            for method in given:
                word = unmarked(method).upper().removeprefix("RM")
                how = "read" if word in ("GET", "HEAD", "OPTIONS", "TRACE") else "write" if word in ("POST", "PUT", "PATCH", "DELETE") else "unknown"
                url = self._texts(args[1]) if kind == "method" and len(args) > 1 else NOTHING_KNOWN
                self.add("http_out", how, call, line, host_of(list(url)), word.lower() if how == "write" else "")
        elif kind == "fetch":
            self.add("http_out", "read", call, line, host_of(list(self._texts(args[0]))) if args else "")
            self.add("file", "write", call, line)
        elif kind == "stream":
            self._open_file(raw[1:], call, line)
            return Ref(Type("file stream", "tfilestream"), (ANY,))
        elif kind in ("writer", "reader"):
            if args and args[0].type.tag not in ("value", "unknown", "file stream", "stream"):
                return Ref(Type("object", "tstringwriter"), (ANY,))
            if not args or args[0].type.tag in ("value", "unknown"):
                self.add("file", "write" if kind == "writer" else "read", call, line)
            return Ref(ref.type, (ANY,))
        elif kind == "process" and verb == "dynamic":
            texts = [t for t in self._get(ids, "program") if t]
            self.add("process", "write", call, line, verb="" if texts and not any(GAP in t or marks(t) for t in texts) else "dynamic")
        elif kind == "open key":
            if len(args) < 2 or self._texts(args[1]) != ("False",):  # it creates a key that isn't there
                self.add("file", "write", call, line, "registry")
        elif kind != "safe":
            self.add(kind, op, call, line, detail, verb)
        return NOTHING

    def _run_object(self, ref: Ref, name: str, args: list[Ref], raw: list[Expr], call: str, line: int) -> None:
        tag, ids = ref.type.tag, ref.ids
        macros = bool(api.MACRO_TYPES.match(ref.type.name)) if ref.type.cls is None else True
        reading = name in ("open", "refresh", "requery")
        given = args[0] if args and self._is_sql(args[0], raw[0] if raw else None) else None
        if given is not None:
            texts = self._get(given.ids, given.slot) if given.type.tag == "strings" else self._texts(given)
            if tag != "connection" and texts == NOTHING_KNOWN:
                texts = union(texts, self._get(ids, "sql"))
            self._run_sql(texts, call, line, macros, reading)
            return
        if tag == "connection":
            self._run_sql(NOTHING_KNOWN, call, line)
        elif tag == "table":
            self.add("db", "read", call, line, self._table(ref))
        elif tag == "proc":
            names = {t for t in self._get(ids, "proc") if t}
            only = names.pop() if len(names) == 1 else ""
            self.add("db", "unknown", call, line, only if re.fullmatch(r"[\w.\[\]\"$]+", only) else "", "stored procedure")
        elif tag == "client":
            self._open_client(ids, call, line, macros)
        else:
            self._run_sql(self._get(ids, "sql"), call, line, macros, reading)

    def _open_client(self, ids: tuple[str, ...], call: str, line: int, macros: bool) -> None:
        """A client dataset gets its records from the dataset behind its provider, or from its own `CommandText`."""
        texts = [t for t in self._get(ids, "sql") if t]
        if texts and texts != [GAP]:
            self._run_sql(tuple(texts), call, line, macros)
            return
        behind = [found for ident in ids if (found := self.world.behind_provider(ident)) is not None]
        for ident, kind in behind:
            source = Ref(self.project.type_of(kind, self.unit), (ident,))
            if source.type.tag != "client":
                self._run_object(source, "open", [], [], call, line)
        if not behind:
            self.add("db", "read", call, line)

    def _is_sql(self, ref: Ref, raw: Expr | None) -> bool:
        if raw is None or isinstance(raw, Num) or isinstance(raw, Op) and raw.op not in ("+", "if"):
            return ref.type.tag == "strings"
        if ref.type.tag not in ("value", "strings", "unknown"):
            return False
        if isinstance(raw, Chain) and raw.name.lower() in ("true", "false", "nil", "emptyparam", "null"):
            return False
        return not re.search(r"^(?:integer|int64|word|boolean|cardinal|longint|tdatetime|double|array|set)\b", ref.type.name)

    def _open_file(self, mode: list[Expr], call: str, line: int) -> None:
        words = {word for expr in mode for word in _words(expr)}
        reads = words & {"fmopenread", "topenmode.omopen", "omopen"} and not words & {"fmcreate", "fmopenwrite", "fmopenreadwrite"}
        self.add("file", "read" if reads else "write", call, line)

    # -- functions of the libraries -------------------------------------------

    def _library_name(self, shown: str, line: int, args: list[Ref] | None, call: str, statement: bool, raw: list[Expr]) -> Ref:
        name = shown.lower()
        given = args or []
        if name in ("true", "false"):
            return Ref(texts=(name.capitalize(),))
        if name == "nil":
            return Ref(VALUE, (), EMPTY)
        if name in api.CONSTANTS:
            return Ref(texts=(api.CONSTANTS[name],))
        if name in api.FUNCTIONS and (args is not None or statement or api.FUNCTIONS[name][0] not in ("append", "print", "input")):
            return self._function(api.FUNCTIONS[name], name, given, raw, line, call)
        if name in ("sendmessage", "postmessage", "sendnotifymessage", "perform") and len(raw) > 1 and _is_window_message(raw[1]):
            return NOTHING
        if name in _FILLS:
            for arg in given:
                if arg.ids:
                    self._set(arg.ids, arg.slot, NOTHING_KNOWN)
        if name == "freeandnil" and given and given[0].type.cls is not None:
            self._life(given[0], "free", [], line, call)
            return NOTHING
        if name in api.GLOBALS:
            return Ref(Type(api.GLOBALS[name]), (ANY,), NOTHING_KNOWN)
        texts = self._text_function(name, given, raw)
        if texts is not None:
            return Ref(texts=texts)
        if name in api.SAFE_FUNCTIONS or _WINDOW_MACRO.match(name):
            return NOTHING
        if name == "registerresource" and any(used.startswith("ems.") for used in self.unit.file.uses):
            return NOTHING  # of RAD Server
        if _EXCEPTION.match(shown):
            return Ref(_OBJECT, static=True)
        tag = api.type_tag(name)
        if tag is not None or _TYPE_NAME.match(shown) and len(given) < 2:
            kind = self.project.type_of(name, self.unit)
            if args:
                return args[0]._replace(type=kind, also=())
            return Ref(kind, static=True)
        if args is None and not statement and (_CONSTANT.match(shown) or not _ACTS.match(shown)):
            return Ref(UNKNOWN, (ANY,), (shown,) if shown[:2].lower() in ("rm", "mt") else NOTHING_KNOWN)
        if self.owner is not None and (name in api.COMMON or self._me().type.tag == "unknown" and name in api.FORM_SAFE):
            return Ref(_OBJECT, (ANY,), NOTHING_KNOWN)
        self.add("unresolved", "unknown", call, line)
        return Ref(UNKNOWN, (ANY,), NOTHING_KNOWN)

    def _text_function(self, name: str, args: list[Ref], raw: list[Expr]) -> Texts | None:
        if name in api.SAME_TEXT and args:
            return self._texts(args[0])
        if name in ("format", "wideformat") and args:
            values = None
            if len(raw) > 1 and isinstance(raw[1], Op) and raw[1].op == "set":
                values = [(item.text,) if isinstance(item, Num) else self._texts(self.value(item)) for item in raw[1].items]
            return format_text(self._texts(args[0]), values)
        if name in ("stringreplace", "ansireplacestr", "ansireplacetext", "replacestr", "replacetext") and len(args) > 2:
            return replace_text(self._texts(args[0]), self._texts(args[1]), self._texts(args[2]))
        if name in ("quotedstr", "ansiquotedstr") and args:
            return ("'" + GAP + "'",)
        if name in ("ifthen", "iif") and len(args) > 1:
            return union(self._texts(args[1]), self._texts(args[2]) if len(args) > 2 else EMPTY)
        if name == "concat":
            return join([self._texts(arg) for arg in args])
        return None

    def _function(self, effect: tuple[str, str, str, str], name: str, args: list[Ref], raw: list[Expr], line: int, call: str) -> Ref:
        kind, op, verb, detail = effect
        first = args[0] if args else NOTHING
        if kind == "shell":
            texts = [t for arg in args if arg.type.tag == "value" for t in self._texts(arg) if arg.type.name not in ("hwnd", "thandle")]
            known = [t for t in texts if t and GAP not in t and not marks(t)]
            unknown = any(GAP in t or marks(t) for arg, expr in zip(args, raw, strict=False) for t in self._texts(arg) if _is_text(expr, arg))
            self.add("process", "write", call, line, verb="" if known and not unknown else "dynamic")
        elif kind == "open mode":
            self._open_file(raw[1:], call, line)
        elif kind == "file" and op == "unknown":
            words = {word for expr in raw[1:] for word in _words(expr)}
            self.add("file", "read" if "generic_read" in words and "generic_write" not in words else "write", call, line)
        elif kind == "append":
            self.add("file", "write", call, line)
        elif kind == "print":
            if first.type.tag == "text file":
                self.add("file", "write", call, line)
        elif kind == "input":
            for arg in args:
                if arg.ids and arg.type.tag != "text file":
                    self._set(arg.ids, arg.slot, NOTHING_KNOWN)
            if first.type.tag == "text file":
                self.add("file", "read", call, line)
        elif kind == "fetch":
            self.add("http_out", "read", call, line, host_of([t for arg in args for t in self._texts(arg) if "://" in t]))
            if name in ("urldownloadtofile", "downloadfile"):
                self.add("file", "write", call, line)
        elif kind == "ole":
            tags = {"adodb.connection": "connection", "adodb.recordset": "query", "adodb.command": "command"}
            text = self._texts(first)
            return Ref(Type(tags.get(text[0].lower(), "ole") if len(text) == 1 else "ole"), (f"n:{line}",), NOTHING_KNOWN)
        elif kind == "http_out":
            self.add(kind, op, call, line, host_of([t for arg in args for t in self._texts(arg) if "://" in t]), verb)
        else:
            self.add(kind, op, call, line, detail, verb)
        return NOTHING

    def _library_function(self, name: str, library: str, args: list[Ref], raw: list[Expr], line: int, call: str) -> Ref:
        """`external 'user32.dll'`: a function of Windows is known by its name, another library can do anything."""
        short = name[:-1] if name[-1:] in "aw" and name not in api.FUNCTIONS and name not in api.SAFE_DLL_FUNCTIONS else name
        system = library.lower().strip("'\" ").rpartition("\\")[2].removesuffix(".dll") in api.SYSTEM_LIBRARIES
        for arg in args:
            if arg.ids:
                self._set(arg.ids, arg.slot, NOTHING_KNOWN)
        if system and short in api.FUNCTIONS:
            return self._function(api.FUNCTIONS[short], short, args, raw, line, call)
        if not (system and short in api.SAFE_FUNCTIONS):
            shown = library.strip("'\" ")
            self.add("process", "write", call, line, shown if re.fullmatch(r"[\w.\-]+", shown) else "")
        return NOTHING


_STRINGS = frozenset(
    "text add append addobject addstrings addpair clear assign settext insert insertobject delete loadfromstream sort exchange move strings customsort".split()
)


def acts_on_event(name: str) -> bool:
    return name.startswith(("on", "before", "after"))


def _is_text(expr: Expr, ref: Ref) -> bool:
    """Whether an argument can be the program or its parameters, not a window handle or a constant."""
    if isinstance(expr, Num):
        return False
    if isinstance(expr, Chain):
        last = (expr.parts[-1].name if expr.parts and expr.parts[-1].kind == "." else expr.name).lower()
        if last in ("handle", "nil", "application", "self", "true", "false", "hinstance") or last.startswith("sw_"):
            return False
    return not re.match(r"(?:hwnd|thandle|integer|cardinal|word|tstartupinfo|tprocessinformation|tshellexecuteinfo)", ref.type.name)


def _is_window_message(expr: Expr) -> bool:
    return isinstance(expr, Chain) and not expr.parts and bool(_WINDOW_MESSAGE.match(expr.name.lower()))


def _words(expr: Expr) -> list[str]:
    if isinstance(expr, Chain):
        inner = _words(expr.inner) if expr.inner is not None else []
        return inner + [expr.name.lower(), *(p.name.lower() for p in expr.parts)] + [w for p in expr.parts for a in p.args for w in _words(a)]
    return [word for item in expr.items for word in _words(item)] if isinstance(expr, Op) else []


def _jumps(body: list[Statement]) -> bool:
    todo = list(body)
    while todo:
        node = todo.pop()
        if isinstance(node, Unread) and node.kind in ("label", "goto"):
            return True
        if isinstance(node, Branch):
            todo += [s for b in node.bodies for s in b]
        elif isinstance(node, Loop | With):
            todo += node.body
        elif isinstance(node, Try):
            todo += [*node.body, *(s for b in node.handlers for s in b), *(node.final or [])]
    return False


class _Shown:
    """A call for the report: the names only, because an argument can hold a password."""

    def __init__(self, chain: Chain):
        self.chain = chain

    def upto(self, end: int) -> str:
        first = self.chain.name or ("" if self.chain.inner is None else "(...)")
        names = [("inherited " + first).strip() if self.chain.inherited else first]
        names += [p.name for p in self.chain.parts[:min(end, _MAX_CALL)] if p.kind == "."]
        return ".".join(n for n in names if n) or "a call"


def _shown(chain: Chain) -> str:
    return _Shown(chain).upto(len(chain.parts))

