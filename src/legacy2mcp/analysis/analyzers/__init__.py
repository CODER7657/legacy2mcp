"""Language analyzers. Each one maps a source file to a `FileResult`.

One folder per language (`analyzers/<language>/analyzer.py`, with a README
linking its tests and sample apps). Shared code stays here: `base.py` (the
protocol), `common.py` (SQL and other helpers) and `jvm.py` (Java + Kotlin).
`default_analyzers()` below is the registry.
"""

from __future__ import annotations

from legacy2mcp.analysis.analyzers.asp.analyzer import AspAnalyzer
from legacy2mcp.analysis.analyzers.base import Analyzer, FileResult, Mount
from legacy2mcp.analysis.analyzers.cfml.analyzer import CFMLAnalyzer
from legacy2mcp.analysis.analyzers.cpp import analyzer as cpp
from legacy2mcp.analysis.analyzers.cpp.analyzer import CppAnalyzer
from legacy2mcp.analysis.analyzers.elixir import analyzer as elixir
from legacy2mcp.analysis.analyzers.elixir.analyzer import ElixirAnalyzer
from legacy2mcp.analysis.analyzers.fortran import analyzer as fortran
from legacy2mcp.analysis.analyzers.fortran.analyzer import FortranAnalyzer
from legacy2mcp.analysis.analyzers.go import analyzer as go
from legacy2mcp.analysis.analyzers.go.analyzer import GoAnalyzer
from legacy2mcp.analysis.analyzers.java import analyzer as java
from legacy2mcp.analysis.analyzers.java.analyzer import JavaAnalyzer
from legacy2mcp.analysis.analyzers.javascript import analyzer as javascript
from legacy2mcp.analysis.analyzers.kotlin import analyzer as kotlin
from legacy2mcp.analysis.analyzers.kotlin.analyzer import KotlinAnalyzer
from legacy2mcp.analysis.analyzers.perl import analyzer as perl
from legacy2mcp.analysis.analyzers.perl.analyzer import PerlAnalyzer
from legacy2mcp.analysis.analyzers.php import analyzer as php
from legacy2mcp.analysis.analyzers.php.analyzer import PhpAnalyzer
from legacy2mcp.analysis.analyzers.plsql.analyzer import PLSQLAnalyzer
from legacy2mcp.analysis.analyzers.python.analyzer import PythonAnalyzer
from legacy2mcp.analysis.analyzers.ruby import analyzer as ruby
from legacy2mcp.analysis.analyzers.ruby.analyzer import RubyAnalyzer
from legacy2mcp.analysis.analyzers.scala import analyzer as scala
from legacy2mcp.analysis.analyzers.scala.analyzer import ScalaAnalyzer
from legacy2mcp.analysis.analyzers.tsql.analyzer import TSQLAnalyzer
from legacy2mcp.analysis.analyzers.vb6.analyzer import Vb6Analyzer
from legacy2mcp.analysis.analyzers.vbnet.analyzer import VBnetAnalyzer


def default_analyzers() -> list[Analyzer]:
    analyzers: list[Analyzer] = [
        PythonAnalyzer(), PLSQLAnalyzer(), TSQLAnalyzer(), CFMLAnalyzer(), AspAnalyzer(), VBnetAnalyzer(),
        Vb6Analyzer(),
    ]
    if javascript.available():
        analyzers.append(javascript.JavaScriptAnalyzer())
    if java.available():
        analyzers.append(java.JavaAnalyzer())
    if kotlin.available():
        analyzers.append(kotlin.KotlinAnalyzer())
    if elixir.available():
        analyzers.append(elixir.ElixirAnalyzer())
    if scala.available():
        analyzers.append(scala.ScalaAnalyzer())
    if ruby.available():
        analyzers.append(ruby.RubyAnalyzer())
    if perl.available():
        analyzers.append(perl.PerlAnalyzer())
    if cpp.available():
        analyzers.append(cpp.CppAnalyzer())
    if fortran.available():
        analyzers.append(fortran.FortranAnalyzer())
    if php.available():
        analyzers.append(php.PhpAnalyzer())
    if go.available():
        analyzers.append(go.GoAnalyzer())
    return analyzers


__all__ = [
    "Analyzer",
    "AspAnalyzer",
    "CFMLAnalyzer",
    "CppAnalyzer",
    "ElixirAnalyzer",
    "FileResult",
    "FortranAnalyzer",
    "GoAnalyzer",
    "JavaAnalyzer",
    "KotlinAnalyzer",
    "Mount",
    "PLSQLAnalyzer",
    "PerlAnalyzer",
    "PhpAnalyzer",
    "PythonAnalyzer",
    "RubyAnalyzer",
    "ScalaAnalyzer",
    "TSQLAnalyzer",
    "VBnetAnalyzer",
    "Vb6Analyzer",
    "default_analyzers",
]
