from __future__ import annotations

from pathlib import Path

from legacy2mcp.analysis.walk import read_source_text, walk


def _touch(root: Path, rel: str, text: str = "x = 1\n") -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _rels(result) -> list[str]:
    return [f.rel for f in result.files]


def test_detects_languages_and_skips_non_source(tmp_path):
    _touch(tmp_path, "app.py")
    _touch(tmp_path, "web/index.ts")
    _touch(tmp_path, "web/util.mjs")
    _touch(tmp_path, "src/Main.java")
    _touch(tmp_path, "routes/Routes.kt")
    _touch(tmp_path, "build.gradle.kts")
    _touch(tmp_path, "README.md")
    result = walk(tmp_path)
    assert {(f.rel, f.language) for f in result.files} == {
        ("app.py", "python"),
        ("web/index.ts", "typescript"),
        ("web/util.mjs", "javascript"),
        ("src/Main.java", "java"),
        ("routes/Routes.kt", "kotlin"),
        ("build.gradle.kts", "kotlin"),
    }
    assert result.excluded == {}


def test_respects_nested_gitignore_scoped_to_its_directory(tmp_path):
    _touch(tmp_path, ".gitignore", "*.gen.py\n")
    _touch(tmp_path, "pkg/.gitignore", "local_only.py\n")
    _touch(tmp_path, "a.gen.py")
    _touch(tmp_path, "pkg/local_only.py")
    _touch(tmp_path, "local_only.py")  # not ignored: pkg/.gitignore doesn't apply at the root
    _touch(tmp_path, "pkg/keep.py")
    result = walk(tmp_path)
    assert _rels(result) == ["local_only.py", "pkg/keep.py"]
    assert result.excluded == {"gitignore": 2}
    assert result.ignore_files == [".gitignore", "pkg/.gitignore"]


def test_legacy2mcpignore_and_exclude_flag(tmp_path):
    _touch(tmp_path, ".legacy2mcpignore", "scripts/\n")
    _touch(tmp_path, "scripts/one_off.py")
    _touch(tmp_path, "vendored/lib.py")
    _touch(tmp_path, "app.py")
    result = walk(tmp_path, exclude=["vendored/"])
    assert _rels(result) == ["app.py"]
    assert result.excluded == {"legacy2mcpignore": 1, "exclude_flag": 1}


def test_default_dirs_tests_and_migrations(tmp_path):
    _touch(tmp_path, "node_modules/x/index.js")
    _touch(tmp_path, ".venv/lib/site.py")
    _touch(tmp_path, "tests/test_app.py")
    _touch(tmp_path, "app/test_helpers.py")
    _touch(tmp_path, "web/button.test.tsx")
    _touch(tmp_path, "app/migrations/0001.py")
    _touch(tmp_path, "app/views.py")
    _touch(tmp_path, "types/global.d.ts")
    result = walk(tmp_path)
    assert _rels(result) == ["app/views.py"]
    assert result.excluded == {
        "default_excluded_dir": 2, "tests": 3, "migrations": 1, "type_declarations": 1,
    }

    with_tests = walk(tmp_path, include_tests=True)
    assert "tests/test_app.py" in _rels(with_tests)
    assert "web/button.test.tsx" in _rels(with_tests)


def test_skips_oversized_files(tmp_path):
    _touch(tmp_path, "huge.py", "x = 1\n" * 200_000)
    result = walk(tmp_path)
    assert result.files == []
    assert result.excluded == {"too_large": 1}


_VB_CLASS = 'VERSION 1.0 CLASS\nAttribute VB_Name = "Orders"\nOption Explicit\n'
_OTHER_CLS = {
    "Orders.cls": "public with sharing class Orders {\n  public void save() { insert o; }\n}\n",  # Apex
    "thesis.cls": "\\NeedsTeXFormat{LaTeX2e}\n\\ProvidesClass{thesis}\n",
    "Customer.cls": "CLASS Customer:\n  METHOD PUBLIC VOID save():\n  END METHOD.\nEND CLASS.\n",  # OpenEdge
    "game.bas": "10 PRINT \"HELLO\"\n20 GOTO 10\n",
}


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")


def test_vb_files_are_told_from_other_languages_with_the_same_extension(tmp_path):
    _write(tmp_path, {**_OTHER_CLS, "vb/Orders.cls": _VB_CLASS, "vb/Main.bas": "Option Explicit\n",
                      "vb/frmA.FRM": 'VERSION 5.00\nBegin VB.Form frmA\nEnd\nAttribute VB_Name = "frmA"\n'})
    result = walk(tmp_path)
    assert [(f.rel, f.language) for f in result.files] == [
        ("vb/Main.bas", "vb6"), ("vb/Orders.cls", "vb6"), ("vb/frmA.FRM", "vb6")]
    assert result.excluded == {}


def test_other_languages_cls_files_never_change_what_was_excluded(tmp_path):
    _write(tmp_path, {"app.py": "x = 1\n", ".gitignore": "ignored/\n*.old.cls\n"})
    before = walk(tmp_path)
    _write(tmp_path, {**_OTHER_CLS, "a.old.cls": "x", "test_a.cls": "x"})
    (tmp_path / "big.cls").write_text("x" * 1_000_001, encoding="utf-8")
    assert walk(tmp_path) == before


def test_excluded_vb_files_are_counted_in_a_vb_project(tmp_path):
    _write(tmp_path, {"Main.bas": "Option Explicit\n", "Old.cls": _VB_CLASS, ".gitignore": "Old.cls\n"})
    result = walk(tmp_path)
    assert [f.rel for f in result.files] == ["Main.bas"]
    assert result.excluded == {"gitignore": 1}


def test_a_windows_1252_vb_file_keeps_its_accents(tmp_path):
    path = tmp_path / "Main.bas"
    path.write_bytes("Sub Größe()\nEnd Sub\n".encode("cp1252"))
    assert read_source_text(path, "vb6").startswith("Sub Größe()")
