"""Which texts a VB variable can hold at each point of a procedure, for `body.py`.

`sql = "SELECT ..."` followed by `If all Then sql = "DELETE ..."` leaves two
texts, and `conn.Execute sql` is judged by the worse one. A value that comes
from outside the procedure or can't be read is `GAP`, never left out.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

# Stands for the part of a text that isn't known; it must read as an SQL name
GAP = "vb_expression"
MAX_VALUES = 16
MAX_TEXT = 8_000
# Deeper blocks or more jumps than this: the order of the statements is no longer followed
_MAX_DEPTH = 60
_MAX_JUMPS = 100
_MAX_SHARED = 200
_MAX_TWINS = 50
# Characters put together for one procedure before its texts are given up
_MAX_CHANGES = 200_000
_BUDGET = 20_000_000
_CUT = "\0"  # ends a text that was cut off
WRITE_WORD = re.compile(r"\b(?:delete|update|insert|drop|truncate|alter|create|exec|execute|into|merge)\b", re.I)


def union(*lists: Iterable[str]) -> list[str]:
    """All texts, without repeats. A list that gets too long ends in `GAP`."""
    merged = list(dict.fromkeys(text for texts in lists for text in texts))
    if len(merged) > MAX_VALUES:
        merged = [text for text in merged if text != GAP][: MAX_VALUES - 1] + [GAP]
    return merged


@dataclass
class _Block:
    kind: str  # "if", "line" (an If on one line), "select", "loop" or "#if"
    before: dict[str, list[str] | None] = field(default_factory=dict)  # what this branch replaced
    after: dict[str, list[str]] = field(default_factory=dict)  # what the finished branches left
    changed_by: dict[str, int] = field(default_factory=dict)  # in how many of them
    branches: int = 0
    complete: bool = False  # it has an Else, so one of the branches runs
    stored: dict[str, list[str]] = field(default_factory=dict)  # a loop: everything stored in it


class Values:
    """`is_outside(name)` tells whether something else can set a name before the procedure runs."""

    def __init__(self, is_outside: Callable[[str], bool]):
        self.is_outside = is_outside
        self.every: dict[str, list[str]] = {}
        self.volatile: set[str] = set()
        self.unordered = False
        self.after_label = False
        self.jumps = False
        self.version = 0  # goes up with every change
        self.work = 0  # past `_MAX_CHANGES`, a name can be anything it ever was
        self._loops: dict[int, dict[str, list[str]]] = {}
        self._twins: dict[str, set[str]] = {}  # names of the same object, after `Set a = b`
        self._tangled = False  # too many of them
        self._read: set[str] = set()  # names read by this statement
        self._sources: dict[str, set[str]] = {}  # name -> the names its texts were made from
        self._spent = 0
        self.restart()

    def restart(self) -> None:
        """Begin another reading; what the loops store is known from the last one."""
        self.now: dict[str, list[str]] = {}
        self.members: dict[str, set[str]] = {}  # object -> its names, `cmd` -> {`cmd.commandtext`}
        self.shared: set[str] = set()
        self._blocks: list[_Block] = []
        self._too_deep: list[str] = []
        self._loop_count = 0

    # -- texts ----------------------------------------------------------------

    def known(self, name: str) -> list[str]:
        """What a name can hold here; nothing for a name that was never given a text."""
        self._read.add(name)
        return self._known(name)

    @property
    def exhausted(self) -> bool:
        return self.work > _MAX_CHANGES

    def _known(self, name: str) -> list[str]:
        if self.exhausted:
            return union(self.every.get(name, []), [GAP])
        if (self.unordered or name in self.volatile) and name in self.every:
            return union(self.every[name], [GAP] if self.is_outside(name) else [])
        texts = self.now.get(name, [])
        return union(texts, [GAP]) if self._tangled and "." in name else texts

    def next_statement(self) -> None:
        self._read = set()

    def store(self, name: str, texts: list[str]) -> None:
        """`name` holds one of these texts now. Another name of the same object may, too."""
        self._store(name, texts)
        for twin in self._other_names(name):
            self._store(twin, union(self._before(twin), texts))

    def add(self, name: str, texts: list[str], complete: bool = False) -> None:
        """One of several values under this name was set, as in `queries(1) = sql`: the others are still there."""
        self.store(name, union(self._before(name), texts, [] if complete else [GAP]))

    def same_object(self, one: str, other: str) -> None:
        """`Set one = other`: what is set through one name is seen through the other."""
        if self._tangled:
            return
        names = self._twins.get(one, {one}) | self._twins.get(other, {other})
        heads = {name.partition(".")[0] for name in names if "." in name}
        # `Set node = node.Next` gives an object names without end
        if len(names) > _MAX_TWINS or heads & names:
            self._tangled = True
            self._twins.clear()
            return
        for name in names:
            self._twins[name] = names

    def is_object(self, name: str) -> bool:
        return name in self.members or name in self._twins

    def _other_names(self, name: str) -> list[str]:
        if not self._twins or "." not in name:
            return []
        found = []
        at = name.find(".")
        while at > 0:
            found += [twin + name[at:] for twin in sorted(self._twins.get(name[:at], ())) if twin != name[:at]]
            at = name.find(".", at + 1)
        return found

    def _store(self, name: str, texts: list[str]) -> None:
        texts = union(texts)
        self.work += 1 + len(self._blocks)
        self._sources.setdefault(name, set()).update(self._read)
        self.every[name] = union(self.every.get(name, []), texts)
        if self.after_label:
            self.volatile.add(name)
        for block in self._blocks:
            if block.kind == "loop":
                block.stored[name] = union(block.stored.get(name, []), texts)
        self._put(name, texts)

    def forget(self, name: str) -> None:
        """Something else may have changed it."""
        if not self.exhausted and (name in self.now or name in self.every):
            read, self._read = self._read, set()  # this value isn't made from what the statement reads
            self.store(name, union(self._known(name), [GAP]))
            self._read = read

    def replace_object(self, name: str) -> None:
        """`Set name = ...`: nothing is known about the new object."""
        for member in sorted(self.members.get(name, ())) if not self.exhausted else []:
            self._store(member, [GAP])

    def forget_object(self, name: str) -> None:
        for owner in sorted(self._twins.get(name, {name})) if not self.exhausted else []:
            for member in sorted(self.members.get(owner, ())):
                self.forget(member)

    def join(self, choices: list[list[str]]) -> list[str]:
        """Every text that takes one choice from each part."""
        results = [""]
        run: list[str] = []
        for part in [*choices, None]:
            if part is not None and len(part) == 1:
                run.append(part[0])
                continue
            for texts in ([["".join(run)]] if run else []) + ([part] if part else []):
                if self._spent > _BUDGET:
                    return [GAP]
                joined = []
                for start in results:
                    for text in texts:
                        whole = start if start.endswith(_CUT) else start + text
                        if len(whole) > MAX_TEXT and not whole.endswith(_CUT):
                            whole = whole[:MAX_TEXT] + _CUT
                            joined.append(GAP)
                        self._spent += len(whole)
                        joined.append(whole)
                results = union(joined)
            run = []
        return results

    def _put(self, name: str, texts: list[str]) -> None:
        if self._blocks and name not in self._blocks[-1].before:
            self._blocks[-1].before[name] = self.now.get(name)
        self.now[name] = texts
        self.version += 1
        self.work += 1
        head, dot, _ = name.partition(".")
        if dot:
            self.members.setdefault(head, set()).add(name)
        if self.is_outside(name):
            self.shared.add(name)
            if len(self.shared) > _MAX_SHARED:
                self.unordered = True

    def _before(self, name: str) -> list[str]:
        return self.now.get(name) or ([GAP] if self.is_outside(name) else [])

    # -- the order of statements ----------------------------------------------

    def open(self, kind: str) -> None:
        if len(self._blocks) >= _MAX_DEPTH:
            self.unordered = True
            self._too_deep.append(kind)
            return
        block = _Block(kind)
        if kind == "loop":
            self._loop_count += 1
            block.stored = self._loops.setdefault(self._loop_count, {})
            for name, texts in list(block.stored.items()):  # what the last round left
                self._put(name, union(self._before(name), texts))
        self._blocks.append(block)

    def branch(self, kinds: tuple[str, ...], last: bool = False) -> None:
        """`Else`, `ElseIf` or `Case`: go back to what was known before the block."""
        if "#if" in kinds and (self._blocks[-1].kind != "#if" if self._blocks else self.now):
            self.unordered = True  # `#If` parts that open or close a block, each in its own way
        if self._too_deep or not self._blocks or self._blocks[-1].kind not in kinds:
            return
        block = self._blocks[-1]
        if block.kind != "select" or block.branches or block.before:
            self._end_branch(block)
        block.complete = block.complete or last

    def close(self, *kinds: str) -> None:
        """The end of the innermost block of these kinds; unclosed ones inside it end too."""
        if self._too_deep:
            self._too_deep.pop()
            return
        if not any(block.kind in kinds for block in self._blocks):
            return
        if self._blocks[-1].kind not in kinds and "#if" in (*kinds, self._blocks[-1].kind):
            self.unordered = True
        while True:
            block = self._blocks[-1]
            self._end_branch(block)
            self._blocks.pop()
            for name, texts in block.after.items():
                if block.changed_by[name] < block.branches or not block.complete:
                    texts = union(self._before(name), texts)
                self._put(name, union(texts, block.stored.get(name, [])))
            if block.kind in kinds:
                return

    def in_block(self, kind: str) -> bool:
        return bool(self._blocks) and self._blocks[-1].kind == kind

    def not_complete(self) -> None:
        """`If a Then If b Then x Else y`: the Else belongs to the inner If."""
        if self._blocks:
            self._blocks[-1].branches += 1

    def jump_target(self) -> None:
        """A label that is jumped to: anything stored before or after it can be there."""
        for name, texts in self.every.items() if not self.exhausted else ():
            self._put(name, union(self._before(name), texts))

    def follow_jumps(self, count: int) -> None:
        self.jumps = count > 0
        if count > _MAX_JUMPS:
            self.unordered = True

    def _end_branch(self, block: _Block) -> None:
        block.branches += 1
        for name, old in block.before.items():
            block.after[name] = union(block.after.get(name, []), self.now[name])
            block.changed_by[name] = block.changed_by.get(name, 0) + 1
            if old is None:
                del self.now[name]
            else:
                self.now[name] = old
        block.before = {}

    # -- loops and jumps ------------------------------------------------------

    def summary(self) -> dict[tuple[int, str], frozenset]:
        """What another reading could still change, for each loop and, with jumps, for the whole procedure.
        `sql = sql & x` grows for ever, so a text counts by its first word and the writes in it."""
        stored = list(self._loops.items())
        if self.jumps or self.unordered or self.volatile:
            stored.append((0, self.every))
        return {(loop, name): frozenset(map(_outline, texts)) for loop, names in stored for name, texts in names.items()}

    def give_up(self, names: Iterable[str]) -> None:
        """These still change after several readings: they, and all that is made from them, can be anything."""
        users: dict[str, list[str]] = {}
        for name, sources in self._sources.items():
            for source in sources:
                users.setdefault(source, []).append(name)
        unknown: set[str] = set()
        todo = list(names)
        while todo:
            name = todo.pop()
            if name not in unknown:
                unknown.add(name)
                todo += users.get(name, [])
        for stored in (*self._loops.values(), self.every):
            for name in unknown & stored.keys():
                stored[name] = union(stored[name], [GAP])


def _outline(text: str) -> tuple[str, frozenset[str]]:
    first = text.split(None, 1)[0][:20].upper() if text.strip() else ""
    return first, frozenset(word.upper() for word in WRITE_WORD.findall(text))
