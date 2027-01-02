"""Check that time grows with the size of the input, not with its square.

A limit in seconds fails on a slow machine and misses a real slowdown on a fast
one. This compares one large input with 8 inputs of an eighth of the size: about
the same time when it grows with the size, 8 times as long when it grows with the
square.
"""

from __future__ import annotations

from collections.abc import Callable
from time import process_time
from typing import TypeVar

T = TypeVar("T")

_PARTS = 8
_LIMIT = 2.5
# Too short to measure, or to matter.
_NOISE = 0.05
_ATTEMPTS = 4


def assert_linear(build: Callable[[int], T], run: Callable[[T], object], size: int) -> None:
    """Fail when run(build(size)) takes much longer than 8 times run(build(size // 8))."""
    small, large = build(size // _PARTS), build(size)

    def seconds(data: T, times: int) -> float:
        # Processor time, so other programs on the machine don't count.
        start = process_time()
        for _ in range(times):
            run(data)
        return process_time() - start

    parts = whole = float("inf")
    # One slow run isn't a failure: the best of each is compared.
    for _ in range(_ATTEMPTS):
        parts = min(parts, seconds(small, _PARTS))
        whole = min(whole, seconds(large, 1))
        if whole <= max(_NOISE, parts * _LIMIT):
            return
    raise AssertionError(f"the whole input took {whole:.3f} s, but {_PARTS} parts of it took {parts:.3f} s")
