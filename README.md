<!-- mcp-name: io.github.OWASP/legacy2mcp -->

<p align="center">
  <a href="https://owasp.org/projects/legacy2mcp" target="_blank">
    <img alt="OWASP legacy2mcp: analyze a codebase, label every business flow by risk, and turn the approved flows into safe MCP tools" src="https://raw.githubusercontent.com/OWASP/legacy2mcp/main/assets/banner-analyze.svg" width="100%"/>
  </a>
</p>

<p align="center">
<a href="https://github.com/OWASP/legacy2mcp/blob/main/LICENSE">
  <img src="https://img.shields.io/badge/License-Apache%202.0-blue.svg" alt="License">
</a>
</p>

<h3 align="center">Let AI agents query your database without letting them write SQL.</h3>

<p align="center"><b>One command turns a database into a read-only, audit-logged MCP server.</b><br />Postgres, MySQL, SQL Server, Oracle, SQLite and more. An OWASP project.</p>

<p align="center">
  <img alt="legacy2mcp init detects a Postgres database and lists one read-only tool per table; an agent reads the claims table and the call lands in the audit log" src="https://raw.githubusercontent.com/OWASP/legacy2mcp/main/demo/legacy2mcp-database.gif" width="100%" />
</p>

<p align="center">
  <a href="#-try-it-now"><b>Try it now</b></a> ·
  <a href="https://pypi.org/project/legacy2mcp/">PyPI</a> ·
  <a href="docs/security.md">Security model</a> ·
  <a href="docs/cli.md">CLI guide</a> ·
  <a href="https://owasp.org/slack/invite">Slack: #project-legacy2mcp</a>
</p>

<p align="center">⭐ <b>Want this for your own database? Star the repo so you can find it again.</b></p>

## 🔒 What the agent can't do

| The agent tries to | What happens |
|---|---|
| Write its own SQL | There is no tool for that. It only supplies values to typed tools. |
| Read a table you didn't list | The table has no tool. |
| Insert data | Off unless you list the operation and set `allow_write_operations: true`. |
| Send bad or extra arguments | Rejected by the JSON Schema before reaching the database. |
| Act without a trace | Every tool call goes to a local audit log. |

`init` lists the tables it finds in your config, so **review that file before connecting real data.** For production, also use a read-only database user.

## 🚀 Try it now

You need [uv](https://docs.astral.sh/uv/) and Python. No database server. On macOS or Linux:

```bash
python3 -c 'import sqlite3; c = sqlite3.connect("shop.db"); c.executescript("create table orders(id integer primary key, status text, total real); insert into orders values (1001, \"shipped\", 84.98), (1002, \"pending\", 30.0);"); c.commit()'
export SHOP_DB="$PWD/shop.db"
uvx legacy2mcp init SHOP_DB
```

Paste the client config it prints into Claude Desktop or Cursor and ask: *"Which orders are still pending?"*

**Your own system?** `uvx legacy2mcp start` asks what you have and runs the right command.

## 🧭 Point it at your codebase

Python, JavaScript, TypeScript, Java, Go, PHP and more. Every flow is labelled **read-only**, **low-risk write** or **high-risk**, with the file and line behind each reason.

```bash
uvx --from "legacy2mcp[analyze]" legacy2mcp analyze ./my-app --no-ai
```

![Analysis report summary with flow-risk breakdown](https://raw.githubusercontent.com/OWASP/legacy2mcp/main/assets/report-summary.png)

## 🏛️ REST, SOAP and older systems too

A REST API or SOAP service is one command: `uvx legacy2mcp init <URL>`. Operations named like writes stay hidden until you allow them.

## 📊 Spreadsheets work the same way

<p align="center">
  <img alt="legacy2mcp init sales-2026.xlsx detects an Excel workbook and lists one read-only tool per sheet; an AI agent's MCP call returns the paid orders over 1000, and the call lands in the audit log (35 seconds)" src="https://raw.githubusercontent.com/OWASP/legacy2mcp/main/demo/legacy2mcp-spreadsheet.gif" width="100%" />
  <br />
  <sub>Full-quality video: <a href="https://github.com/OWASP/legacy2mcp/raw/main/demo/legacy2mcp-spreadsheet.mp4">legacy2mcp-spreadsheet.mp4</a> (35 s, 410 KB). Try it: <code>uvx legacy2mcp init your-file.xlsx</code>, then paste the client config it prints.</sub>
</p>

<p align="center"><strong>Connect AI agents to:</strong></p>
<div class="flex" align="center">
  <img alt="PostgreSQL" title="PostgreSQL" src="https://cdn.simpleicons.org/postgresql" width="32">
  <img alt="MySQL" title="MySQL" src="https://cdn.simpleicons.org/mysql" width="32">
  <img alt="SQLite" title="SQLite" src="https://cdn.simpleicons.org/sqlite" width="32">
  <img alt="MongoDB" title="MongoDB" src="https://cdn.simpleicons.org/mongodb" width="32">
  <img alt="Redis" title="Redis" src="https://cdn.simpleicons.org/redis" width="32">
  <img alt="Apache Cassandra" title="Apache Cassandra" src="https://cdn.simpleicons.org/apachecassandra" width="32">
  <img alt="Elasticsearch" title="Elasticsearch" src="https://cdn.simpleicons.org/elasticsearch" width="32">
  <img alt="RabbitMQ" title="RabbitMQ" src="https://cdn.simpleicons.org/rabbitmq" width="32">
  <img alt="Apache Kafka" title="Apache Kafka" src="https://cdn.simpleicons.org/apachekafka" width="32">
  <img alt="MQTT" title="MQTT" src="https://cdn.simpleicons.org/mqtt" width="32">
  <img alt="SAP" title="SAP" src="https://cdn.simpleicons.org/sap" width="32">
  <img alt="GraphQL" title="GraphQL" src="https://cdn.simpleicons.org/graphql" width="32">
  <img alt="OpenAPI / REST" title="OpenAPI / REST" src="https://cdn.simpleicons.org/openapiinitiative" width="32">
</div>
<p align="center"><sub>…plus SOAP/WSDL, IBM MQ, Amazon SQS, JMS, gRPC, ONC RPC, OPC UA, HL7 v2, SWIFT MT, ISO 8583, EDI, IBM i TN5250 and mainframe TN3270 screens, SFTP/FTP file drops and plain websites.</sub></p>

<p align="center"><strong>Understand the code behind them:</strong></p>
<div class="flex" align="center">
  <img alt="Python" title="Python" src="https://cdn.simpleicons.org/python" width="32">
  <img alt="JavaScript" title="JavaScript" src="https://cdn.simpleicons.org/javascript" width="32">
  <img alt="TypeScript" title="TypeScript" src="https://cdn.simpleicons.org/typescript" width="32">
  <img alt="Java" title="Java" src="https://cdn.simpleicons.org/openjdk" width="32">
  <img alt="Go" title="Go" src="https://cdn.simpleicons.org/go" width="32">
  <img alt="Kotlin" title="Kotlin" src="https://cdn.simpleicons.org/kotlin" width="32">
  <img alt="Scala" title="Scala" src="https://cdn.simpleicons.org/scala" width="32">
  <img alt="Elixir" title="Elixir" src="https://cdn.simpleicons.org/elixir" width="32">
  <img alt="Ruby" title="Ruby" src="https://cdn.simpleicons.org/ruby" width="32">
  <img alt="Perl" title="Perl" src="https://cdn.simpleicons.org/perl" width="32">
  <img alt="C++" title="C++" src="https://cdn.simpleicons.org/cplusplus" width="32">
  <img alt="Fortran" title="Fortran" src="https://cdn.simpleicons.org/fortran" width="32">
  <img alt="PHP" title="PHP" src="https://cdn.simpleicons.org/php" width="32">
</div>
<p align="center"><sub>…plus ColdFusion (CFML), VB.NET, VB6/VBA, Delphi, Oracle PL/SQL, T-SQL (SQL Server), Classic ASP and Progress 4GL.</sub></p>

<p align="center"><strong>With your favorite AI client:</strong></p>
<div class="flex" align="center">
  <a href="docs/clients.md#claude-desktop" title="Claude Desktop"><img alt="Claude Desktop" src="https://cdn.simpleicons.org/claude" width="32"></a>
  <a href="docs/clients.md#claude-code" title="Claude Code"><img alt="Claude Code" src="https://cdn.simpleicons.org/anthropic" width="32"></a>
  <a href="docs/clients.md#cursor" title="Cursor"><img alt="Cursor" src="https://cdn.simpleicons.org/cursor" width="32"></a>
  <a href="docs/clients.md#vs-code" title="VS Code (GitHub Copilot)"><img alt="VS Code (GitHub Copilot)" src="https://cdn.simpleicons.org/githubcopilot" width="32"></a>
  <a href="docs/clients.md#mcp-inspector" title="MCP Inspector"><img alt="MCP Inspector" src="https://cdn.simpleicons.org/modelcontextprotocol" width="32"></a>
</div>

<br />


<details>
<summary><b>All commands and client setup</b></summary>
<br />

```bash
pip install "legacy2mcp[analyze]"
legacy2mcp start
```

`legacy2mcp start` asks what you have and runs the right command. No install? `uvx legacy2mcp start` runs it without installing anything. If something doesn't work, `legacy2mcp doctor` checks your install and prints the exact fix.

Or skip the choosing: `legacy2mcp init <anything>` works out what it was given (a WSDL or SOAP endpoint, a REST API with an OpenAPI spec, a plain website, a git repo, a source folder, a WSDL/OpenAPI/Postman/HAR file, an Excel/CSV spreadsheet, a JSON Lines file, a Google Sheets URL, a Mastodon server, or the *name* of an env var holding a database connection string) and prints what it detected and why.

| You have | Run |
|---|---|
| Anything below, and you'd rather not choose | `legacy2mcp init <url, path, or ENV_VAR name>` |
| A codebase on your computer | `legacy2mcp analyze ./my-app --no-ai` |
| A SOAP service (WSDL URL) | `legacy2mcp init --wsdl-url <url>` |
| A REST API | `legacy2mcp init --rest-url <url>` |
| A website or web app | `legacy2mcp init --webpage-url <url>` |
| A database | `legacy2mcp init --db-dialect <dialect> --db-dsn-env <ENV_VAR>` |
| An Excel workbook or CSV file | `legacy2mcp init sales.xlsx` |
| A JSON Lines file (`.jsonl`, `.ndjson`) | `legacy2mcp init export.jsonl` |
| A Google Sheets spreadsheet | `legacy2mcp init "https://docs.google.com/spreadsheets/d/<id>/edit"` (needs `pip install "legacy2mcp[google-sheets]"`) |
| A Mastodon (fediverse) server | `legacy2mcp init https://mastodon.social` |

For a codebase, open `legacy2mcp-analysis/report.html`, tick the tools you want (read-only tools are ticked for you), export `selections.json`, then:

```bash
legacy2mcp generate ./legacy2mcp-analysis --selections selections.json --base-url https://staging.my-app.example
legacy2mcp inspect --config config.yaml
```

Add it to your MCP client (Claude Desktop, Claude Code, Cursor, VS Code). Per-client setup is in [docs/clients.md](docs/clients.md).

```json
{
  "mcpServers": {
    "legacy2mcp": {
      "command": "legacy2mcp",
      "args": ["run", "--config", "/absolute/path/to/config.yaml"]
    }
  }
}
```

### Use it from your coding agent

legacy2mcp ships as an agent plugin with skills that walk the agent through connecting a source, analyzing a codebase and wiring the server into your client (read-only by default):

```bash
# Claude Code
claude plugin marketplace add OWASP/legacy2mcp
claude plugin install legacy2mcp@legacy2mcp

# Codex
codex plugin marketplace add OWASP/legacy2mcp

# Gemini CLI / Antigravity
gemini extensions install https://github.com/OWASP/legacy2mcp
```

Cursor, Grok Build and OpenClaw: see [plugins/legacy2mcp/README.md](plugins/legacy2mcp/README.md).

The full walkthrough is in the [analyze guide](docs/analyze.md) and the [CLI guide](docs/cli.md). See also a [sample report from a real open-source app](docs/sample-report/).

</details>

<details>
<summary><b>Features and tech stack</b></summary>
<br />

| ![Executive summary of the analysis report: KPIs, recommended first steps and flow-risk breakdown](https://raw.githubusercontent.com/OWASP/legacy2mcp/main/assets/report-summary.png) | ![Proposed agent topology: a coordinator, specialist agents per domain, and approval gates in front of write tools](https://raw.githubusercontent.com/OWASP/legacy2mcp/main/assets/report-topology.png) |
| ------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------- |
| ![One command: legacy2mcp init INSURANCE_DB detects Postgres and lists the tools it serves](https://raw.githubusercontent.com/OWASP/legacy2mcp/main/assets/demo-command.png) | ![Then an AI agent calls a tool: rows served from the live database, audit-logged](https://raw.githubusercontent.com/OWASP/legacy2mcp/main/assets/demo-answer.png) |


- Map every entry point in an existing codebase (HTTP routes, CLI commands, scheduled jobs, queue consumers) and the business flow behind it.
- Label each flow **read-only**, **low-risk write** or **high-risk**, with the file and line behind every reason.
- Get proposed MCP tools, an agent setup with approval points, and a phased roadmap in one offline report.
- Generate an MCP server for only the flows you approve, or point `legacy2mcp init` straight at a live SOAP service, database, REST API or website.
- Every tool call is schema-validated before it reaches your backend and written to an audit log.

## Tech Stack

- Python 3.10+
- The official MCP Python SDK (stdio and streamable HTTP transports)
- zeep (SOAP/WSDL introspection)
- tree-sitter (static code analysis, nothing executed)
- Pydantic + JSON Schema (typed, validated tool inputs)

</details>

<details>
<summary><b>Supported languages and frameworks</b></summary>
<br />

| Language | Frameworks and jobs |
|---|---|
| **Python** | Flask, FastAPI, Starlette, Django, click/typer, argparse, Celery, APScheduler |
| **JavaScript / TypeScript** | Express, Fastify, NestJS (controllers and route guards), Next.js API routes, commander, node-cron, BullMQ, amqplib, kafkajs |
| **Java** | Spring Boot, Java Servlets (`@WebServlet`, `web.xml`), JAX-RS |
| **Go** | net/http, Gin (routes and groups), Cobra |
| **Kotlin** | Spring Boot, `@Scheduled` jobs, Ktor routing |
| **Scala** | Play `conf/routes`, Akka HTTP / Pekko directives |
| **Elixir** | Phoenix routers, Ecto, Oban, Broadway, Quantum |
| **Ruby** | Rails routes, Sinatra, ActiveJob/Sidekiq, Rake, `whenever` |
| **Perl** | CGI, Mojolicious, Dancer/Dancer2, Catalyst |
| **C++** | Crow, Drogon, Pistache, cpprestsdk, Boost.Beast (best-effort) |
| **Fortran** | `program` units and public module procedures as batch jobs, embedded SQL, file I/O, `system`/`execute_command_line` |
| **PHP** | Laravel (routes, Artisan, scheduler), Symfony (attributes, annotations), plain PHP pages |
| **ColdFusion (CFML)** | `.cfm` pages, remote CFC methods, ColdBox, FW/1 |
| **VB.NET** | ASP.NET MVC / Web API controllers, WebForms code-behind, `Web.config` authorization, ADO.NET, Entity Framework, typed DataSets, `HttpWebRequest`/`WebClient`/`HttpClient`, `SmtpClient`, MSMQ |
| **VB6 / VBA** | Exported `.bas`, `.cls` and `.frm` files: form and workbook events, macros, ADO, DAO, Access `DoCmd` and saved queries, `FileSystemObject`, Outlook/CDO, `MSXML2`, `Shell`, DLL calls |
| **Delphi / Object Pascal** | `.pas`, `.dpr` and Lazarus sources with `.dfm`, `.lfm` and `.fmx` forms: form events, actions, `message` methods, WebBroker, DataSnap and RAD Server routes, BDE, ADO, FireDAC, dbExpress, InterBase, Zeos, Indy, `TRESTRequest`, files, registry, `ShellExecute`, DLL calls |
| **Oracle PL/SQL** | Packages, ORDS REST handlers, Oracle Scheduler, `DBMS_JOB` |
| **T-SQL (SQL Server)** | Stored procedures, functions, triggers, SQL Server Agent jobs |
| **Classic ASP** | `.asp` pages and `#include`d modules, ADO, CDO, `MSXML2` |
| **Progress 4GL / OpenEdge ABL** | PASOE `WebHandler` routes (placeholder paths non-exposable), standalone `.p`/`.w` batch procedures, `.i` includes, buffer-resolved DB reads/writes, `OUTPUT TO`, `OpenEdge.Net.HTTP`, `smtpmail.p` |

Every flag, the side effects detected per language, and optional AI enrichment (bring your own key) are in the [analyze guide](docs/analyze.md). Each adapter's settings are in [Configuration](docs/configuration.md).

</details>

## Hand-written MCP server vs. legacy2mcp

| Area | Hand-written MCP server | legacy2mcp |
|---|---|---|
| **Setup time** | Days to weeks per system: write an adapter and a schema for every endpoint | One command per system, then review the generated config |
| **Knowing what's safe to expose** | Read the code yourself and hope nothing writes | Every flow labelled read-only, low-risk write or high-risk, with the file and line behind each reason |
| **Writes** | Whatever you wired up | Hidden unless you set `allow_write_operations: true` |
| **Input validation** | Up to each handler | Every call checked against a JSON Schema before it reaches your backend |
| **Audit trail** | Build your own | Every tool call written to an audit log |
| **Database access** | Often raw SQL | An explicit table and column allowlist from the live schema, never arbitrary SQL |
| **Your code and data** | Depends on the tools you use | Parsed, never imported or executed; stays local unless you enable AI enrichment |
| **Secrets** | Often in config files | Read from environment variables named in the config |
| **Cost** | Engineering time | Free and open source (Apache 2.0) |

<br />
<br />

## Security and privacy

- Nothing in the scanned repo is imported or executed. Analysis runs locally and nothing is sent anywhere unless you turn on AI enrichment.
- Generated servers are read-only unless you opt in to writes. SOAP writes are detected by operation name, so review the config before pointing it at real data.
- Every tool call is schema-validated before it reaches your backend, and written to an audit log.
- AI enrichment is off unless you provide a key, it only runs after you confirm, and it never changes a risk level or which tools are selected.
- Credentials come from environment variables, never from the YAML itself.

See the [security model](docs/security.md) and [Data flow and privacy](docs/security.md#data-flow-and-privacy). Report security issues privately per the [security policy](SECURITY.md).

## Community and contributing

- **OWASP Slack:** [`#project-legacy2mcp`](https://owasp.org/slack/invite)
- **Issues:** good starting points are labelled [`good first issue`](https://github.com/OWASP/legacy2mcp/labels/good%20first%20issue). Want a new system connected? Pick one from the [connector catalog](docs/connectors.md) (about 600 systems) and propose it on [#644](https://github.com/OWASP/legacy2mcp/issues/644). To add a legacy system, see [adding an adapter](docs/adding-an-adapter.md), [adding an analyzer](docs/adding-an-analyzer.md) and the [`legacy-tech`](https://github.com/OWASP/legacy2mcp/labels/legacy-tech) issues.
- **Contributing:** [CONTRIBUTING.md](CONTRIBUTING.md) and the [Code of Conduct](CODE_OF_CONDUCT.md)
- **Docs:** [How it works](docs/how-it-works.md) · [Roadmap](docs/roadmap.md) · [Changelog](CHANGELOG.md)

### Authors & maintainers

- **[Balaji Venkatasubramaniyar](https://github.com/bvenkata)**: Project Creator and Lead Maintainer
- **[J Jeffrey Shalom](https://github.com/jeffrey-theog06)**: Core Team Member (Java analyzer)
- **[Rahul Jha](https://github.com/rahulsjha)**: Core Team Member (saved HTML pages, live database configs, HTTP transport)

See [AUTHORS](AUTHORS) and [MAINTAINERS.md](MAINTAINERS.md).

### Contributors

Thank you to everyone who has contributed code, docs and fixes to legacy2mcp:

<a href="https://github.com/OWASP/legacy2mcp/graphs/contributors">
  <img alt="Avatars of everyone who has contributed to legacy2mcp" src="https://contrib.rocks/image?repo=OWASP/legacy2mcp&max=200&columns=12" />
</a>

The picture updates itself as new pull requests merge. If legacy2mcp helps you, a ⭐ on the repo helps others find it.

### How to cite

Use GitHub's "Cite this repository" button ([CITATION.cff](CITATION.cff)), or:

```bibtex
@software{legacy2mcp,
  author  = {Venkatasubramaniyar, Balaji},
  title   = {OWASP legacy2mcp: Safe, Typed, Audit-Logged MCP Servers for Legacy Systems},
  url     = {https://github.com/OWASP/legacy2mcp},
  license = {Apache-2.0}
}
```

## License

This repository's source code is available under the [Apache 2.0 license](LICENSE).

<br /><br />

<p align="center">
  <a href="https://owasp.org/projects/legacy2mcp"><img src="https://img.shields.io/badge/OWASP-Incubator%20Project-2f80ed?style=for-the-badge" alt="OWASP Incubator Project"></a>
</p>

<p align="center"><b>If this saved you from writing an adapter by hand, <a href="https://github.com/OWASP/legacy2mcp">⭐ star the repo</a>.</b></p>
