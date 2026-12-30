# Google Sheets (`type: google_sheets`)

Everything about the `google_sheets` adapter on one page. Its code, tests and a short overview are in [`src/legacy2mcp/adapters/google_sheets/`](../../src/legacy2mcp/adapters/google_sheets/), and an example config in [`examples/google_sheets/`](../../examples/google_sheets/). For Excel and CSV files, see [Spreadsheets](spreadsheet.md).

[Setup](#setup) · [Config keys](#config-keys) · [Security](#security)

## Setup

### 1. Let the adapter read the spreadsheet

The adapter signs in with a Google **service account**: an account for programs, with its own email address.

1. In the [Google Cloud console](https://console.cloud.google.com/), create or pick a project and enable the **Google Sheets API** for it.
2. Under **IAM & Admin > Service Accounts**, create a service account. It needs no project roles.
3. Under its **Keys** tab, add a key of type JSON. Keep the downloaded file outside your repository.
4. In Google Sheets, **share** each spreadsheet with the service account's email address, as **Viewer**.

### 2. Make the config

```bash
pip install "legacy2mcp[google-sheets]"     # adds google-auth
export GOOGLE_APPLICATION_CREDENTIALS=/path/to/service-account-key.json
legacy2mcp init "https://docs.google.com/spreadsheets/d/1AbC.../edit" --out config.yaml
# Detected: Google Sheets -- the URL is a Google Sheets spreadsheet; each sheet becomes a read-only rows tool.
legacy2mcp inspect --config config.yaml
```

`init` recognises the URL without fetching it. "Publish to web" links (`/d/e/...`) don't contain the spreadsheet's ID, so use the URL from the address bar.

Or write it by hand:

```yaml
# config.yaml
adapters:
  - id: finance
    type: google_sheets
    config:
      credentials_env: GOOGLE_APPLICATION_CREDENTIALS
      spreadsheets:
        - name: budget              # part of the tool names
          spreadsheet_id: 1AbC...   # from the URL
          sheets: [Q1, Q2]          # optional; default every sheet
```

### Tools

| Tool | What it does |
| --- | --- |
| `<id>_describe` | Lists the spreadsheets and their sheets, with each sheet's columns, inferred types (integer, number, boolean, date, string) and row count. |
| `<id>_<name>_<sheet>_rows` | Rows as objects. Optional `filters` (all must match), `columns` to return, `limit` and `offset`. |

The config above gives `finance_describe`, `finance_budget_q1_rows` and `finance_budget_q2_rows`. Filters and paging work exactly as in the [spreadsheet adapter](spreadsheet.md#tools).

- **Stable names:** the order of `spreadsheets` doesn't matter. If two sheets of one spreadsheet have names that end up the same (`Q-1` and `Q 1`), the later one gets `_2`.
- **Renamed or new sheets:** tools are made when the server starts, so restart it after adding or renaming a sheet.

### How a sheet is read

- **Header:** the first non-empty row, as in the spreadsheet adapter. Empty rows are skipped, and an empty sheet gets no rows tool.
- **Numbers** come back unformatted (`1250.5`, not `$1,250.50`).
- **Dates** come back as the text the sheet shows. Use the format `yyyy-mm-dd` in the sheet (**Format > Number > Custom date and time**) if you want `gt`, `gte`, `lt` and `lte` to compare them correctly.
- **Formula cells** return the result Google calculated.
- **Edits** show up after `cache_seconds` at most.

### Quota

Google allows [60 read requests a minute per user](https://developers.google.com/workspace/sheets/api/limits), and a service account counts as one user. Reading a spreadsheet takes one request, plus one per sheet, or two for a sheet with more than `max_rows_loaded` rows in its grid. What was read is reused for `cache_seconds`. If you run out of quota, the error says so; raise `cache_seconds`, or list only the `sheets` you need.

## Config keys

| Key | Default | |
| --- | --- | --- |
| `credentials_env` | required | The **name** of an environment variable that holds the **path** of the service-account key file. |
| `spreadsheets` | required | The spreadsheets to expose, at least one. |
| `spreadsheets[].name` | required | A short, unique name that goes into the tool names: letters, digits and underscores, at most 32 characters. |
| `spreadsheets[].spreadsheet_id` | required | The part of the spreadsheet's URL between `/d/` and the next slash. |
| `spreadsheets[].sheets` | every sheet | The sheets (tabs) to expose. A missing sheet is an error at startup that names the sheets there are. |
| `cache_seconds` | `60` | How long a sheet that was read is reused. `0` turns caching off, so every call reads from Google. |
| `max_rows_per_call` | `200` | Rows returned per call (at most 5000). |
| `max_rows_loaded` | `100000` | Rows read per sheet. A bigger sheet is cut, and `describe` and every result say so. |
| `max_response_bytes` | 50 MB | A bigger answer from Google is refused. |
| `timeout_seconds` | `30` | For connecting, and for each wait for data. |

## Security

- **Read-only, twice:** the adapter has no write tool, and it only asks Google for the `spreadsheets.readonly` scope, so its token can't change anything. `allow_write_operations` doesn't apply to it.
- **Only what you list:** the config names every spreadsheet, and `sheets` limits which of its sheets are visible. Without `sheets`, every sheet is exposed, **hidden ones included**.
- **Share narrowly too:** the service account can read whatever is shared with it, so share only the spreadsheets it needs.
- **The key stays out of the config, logs and errors:** the config has only the name of an environment variable, and errors name that variable, never the file's path or contents.
- **Bounded:** response size, rows read and rows returned are all capped, and a cut result is labelled as cut.
- **Audit-logged:** every call goes to the audit log like any other tool, including the filters used.
- **The spreadsheet is the source of truth:** anyone who can edit it controls what the tools return, including sheet and column names, which appear in tool descriptions.
