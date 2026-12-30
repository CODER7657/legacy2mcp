# VB6 / VBA analyzer

Part of `legacy2mcp analyze`. Reads exported VB6 and VBA source (`.bas`, `.cls`, `.frm`) with a hand-written tokenizer, never running it, and reports entry points, calls and side effects. The shared pipeline then builds flows, risk and proposed MCP tools.

A VB file names neither the module a call goes to nor the type of a shared variable, so files are first read one by one and then linked: `link_vb6` goes through every procedure with the whole project at hand.

## Files

| File | What it is |
| --- | --- |
| [`analyzer.py`](analyzer.py) | the analyzer for one file, `link_vb6` for all of them, and the entry points |
| [`syntax.py`](syntax.py) | tokens, statements, declarations and procedures of one file |
| [`project.py`](project.py) | which module, procedure or class a name means, and what a call can change for its caller |
| [`body.py`](body.py) | what one procedure does: calls and side effects |
| [`values.py`](values.py) | which SQL texts a variable can hold at each point of a procedure |
| [`api.py`](api.py) | what the objects and built-in functions of VB, Office, ADO and DAO do |

Files of other languages with the same extensions are told apart in [`vb6_detection.py`](../../vb6_detection.py).

## Tests

- [`test_analysis_vb6.py`](../../../../../tests/analyzers/vb6/test_analysis_vb6.py): the design, end to end
- [`test_analysis_vb6_writes.py`](../../../../../tests/analyzers/vb6/test_analysis_vb6_writes.py): writes that are easy to miss, harmless code that looks like one, secrets, large files
- [`test_analysis_vb6_reviews.py`](../../../../../tests/analyzers/vb6/test_analysis_vb6_reviews.py): what independent reviews of the analyzer found
- [`test_vb6_syntax.py`](../../../../../tests/analyzers/vb6/test_vb6_syntax.py) and [`test_vb6_values.py`](../../../../../tests/analyzers/vb6/test_vb6_values.py)

## Sample apps and golden files

Small realistic apps the golden test analyzes; review the golden diff when output changes (`UPDATE_GOLDEN=1 pytest tests/test_analysis_golden.py`).

- [`tests/fixtures/analyze/vb6_orders/`](../../../../../tests/fixtures/analyze/vb6_orders/) → [golden](../../../../../tests/golden/analyze/vb6_orders.json)

## Docs

- What it detects: [docs/analyze.md](../../../../../docs/analyze.md#what-it-finds)
- Changing or adding an analyzer: [docs/adding-an-analyzer.md](../../../../../docs/adding-an-analyzer.md), or `/legacy2mcp-add-analyzer` in Claude Code
