"""Conservative identification of Classic ASP in generic `.inc` files."""

from __future__ import annotations

import posixpath
import re

INCLUDE_RE = re.compile(
    r'<!--\s*#include\s+(file|virtual)\s*=\s*["\']([^"\']+)["\']\s*-->',
    re.IGNORECASE,
)


def resolve_include(caller_rel: str, kind: str, target: str) -> str:
    """Resolve an ASP `#include` target to a repo-relative POSIX path."""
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


def include_targets(text: str, caller_rel: str) -> list[str]:
    """Return resolved POSIX paths referenced by ASP `#include` directives."""
    return [
        resolve_include(caller_rel, kind, target)
        for kind, target in INCLUDE_RE.findall(text)
    ]


def is_asp_include_text(text: str) -> bool:
    """Return whether a `.inc` file contains Classic ASP markers directly."""
    return "<%" in text or INCLUDE_RE.search(text) is not None
