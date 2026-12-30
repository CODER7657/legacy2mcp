"""Every language analyzer keeps its code, README and tests together.

`src/legacy2mcp/analysis/analyzers/<language>/` holds `analyzer.py` and a
README, and its tests are in `tests/analyzers/<language>/`. Shared code
(`base.py`, `common.py`, `jvm.py`) is the only thing left at the top level.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ANALYZERS_DIR = ROOT / "src" / "legacy2mcp" / "analysis" / "analyzers"
LANGUAGES = sorted(p.name for p in ANALYZERS_DIR.iterdir() if p.is_dir() and (p / "__init__.py").exists())
SHARED = {"__init__.py", "base.py", "common.py", "jvm.py"}


def test_only_shared_modules_are_left_at_the_top_level():
    flat = sorted(p.name for p in ANALYZERS_DIR.glob("*.py") if p.name not in SHARED)
    assert not flat, f"put these in an analyzers/<language>/ folder: {flat}"
    assert len(LANGUAGES) >= 17


@pytest.mark.parametrize("language", LANGUAGES)
def test_each_language_has_its_own_folder_and_tests(language):
    folder = ANALYZERS_DIR / language
    for name in ("__init__.py", "analyzer.py", "README.md"):
        assert (folder / name).is_file(), f"missing {folder / name}"
    tests = ROOT / "tests" / "analyzers" / language
    assert (tests / "__init__.py").is_file() and list(tests.glob("test_*.py")), f"no tests in {tests}"


@pytest.mark.parametrize("language", LANGUAGES)
def test_each_readme_links_only_to_files_that_exist(language):
    folder = ANALYZERS_DIR / language
    text = (folder / "README.md").read_text(encoding="utf-8")
    links = [link.split("#")[0] for link in re.findall(r"\]\(([^)]+)\)", text) if not link.startswith("http")]
    assert links
    broken = [link for link in links if link and not (folder / link).resolve().exists()]
    assert not broken, f"broken links in {language}/README.md: {broken}"


def test_every_registered_analyzer_comes_from_a_language_folder():
    from legacy2mcp.analysis.analyzers import default_analyzers

    for analyzer in default_analyzers():
        module = type(analyzer).__module__
        assert re.fullmatch(r"legacy2mcp\.analysis\.analyzers\.[a-z0-9]+\.analyzer", module), module


@pytest.mark.parametrize("language", LANGUAGES)
def test_the_old_module_path_still_exposes_the_analyzer(language):
    package = importlib.import_module(f"legacy2mcp.analysis.analyzers.{language}")
    analyzer = importlib.import_module(f"legacy2mcp.analysis.analyzers.{language}.analyzer")
    public = [name for name in vars(analyzer) if name.endswith("Analyzer") and not name.startswith("_")]
    assert public, f"{language}/analyzer.py defines no *Analyzer class"
    for name in public:
        assert getattr(package, name) is getattr(analyzer, name)
