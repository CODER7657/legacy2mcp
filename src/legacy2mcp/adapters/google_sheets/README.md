# Google Sheets adapter (`type: google_sheets`)

Reads an explicit list of Google Sheets spreadsheets: one rows tool per sheet, with the same column filters and paging as the [spreadsheet adapter](../spreadsheet/README.md), plus a `describe` tool.

Read-only: there is no write tool, and Google is only asked for the `spreadsheets.readonly` scope. Every call is audit-logged.

## Files

| File | What it is |
| --- | --- |
| [`adapter.py`](adapter.py) | the adapter: discovers tools and runs calls |
| [`settings.py`](settings.py) | its config model (what's allowed under `config:`), re-exported from `legacy2mcp.config` |
| [`tabular.py`](../../tabular.py) | header, filter and paging code shared with the spreadsheet adapter |

## Tests

In [`tests/adapters/google_sheets/`](../../../../tests/adapters/google_sheets/):

- [`test_google_sheets_adapter.py`](../../../../tests/adapters/google_sheets/test_google_sheets_adapter.py)

## Example configs

- [`examples/google_sheets/`](../../../../examples/google_sheets/)

## Docs

- Full docs (setup, every config key, security notes): [docs/adapters/google_sheets.md](../../../../docs/adapters/google_sheets.md)
- Adding or changing an adapter: [docs/adding-an-adapter.md](../../../../docs/adding-an-adapter.md)
