"""The VB6 and VBA analyzer: `analyzer.py` is where it starts; see README.md.

Names read from this package (`from ...analyzers.vb6 import X`) come from
`analyzer.py`, as for the other languages.
"""

from __future__ import annotations

import importlib
from typing import Any

_SUBMODULES = {"analyzer", "api", "body", "project", "syntax", "values"}


def __getattr__(name: str) -> Any:
    if name.startswith("__") or name in _SUBMODULES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(importlib.import_module(f"{__name__}.analyzer"), name)
