---
name: legacy2mcp-analyze
description: >-
  Analyze a whole local codebase with legacy2mcp, offline, to find its
  business flows, how risky each one is and which MCP tools to build, then
  turn the flows the user approves into a server config. Use when the user
  wants to understand a legacy application, plan its modernization, or
  expose an existing app's routes to an AI agent.
---

# Analyze a codebase with legacy2mcp

`legacy2mcp analyze` reads source code statically and writes a report. It
runs nothing from the analyzed code and, with `--no-ai`, sends nothing
anywhere. It reads Python, JavaScript/TypeScript, Java, Kotlin, Scala, Go,
C++, Fortran, PHP, Ruby, Perl, Elixir, VB.NET, VB6/VBA, Classic ASP,
ColdFusion, PL/SQL and T-SQL.

## 1. Run the analysis

```bash
legacy2mcp analyze <path-to-repo> --no-ai --out ./legacy2mcp-analysis
```

Use `uvx legacy2mcp ...` if it isn't installed. Language parsers come with
the `analyze` extra: `pip install "legacy2mcp[analyze]"`.

Only drop `--no-ai` if the user explicitly asks for AI-written summaries.
That mode sends flow descriptions to an LLM provider and asks first; tell
the user what would be sent before they agree.

## 2. Explain the result

Read `legacy2mcp-analysis/analysis.json` (the HTML report next to it,
`report.html`, shows the same for people). Summarize for the user:

- the business flows found, grouped by area;
- each flow's risk: **read-only**, **low-risk write** or **high-risk**, with
  its reasons (each reason has a `file:line`);
- the proposed MCP tools. Read-only tools start selected; writes start
  unselected.

Be clear about the limits: this is static analysis. "Read-only" means no
write was found, not a proof. Flows with an unresolved handler or a call
that couldn't be followed are marked for review.

## 3. Generate a server for the approved flows

Ask which flows the user wants to expose. Then either:

```bash
legacy2mcp generate ./legacy2mcp-analysis --flows <id1,id2> --base-url "<where the app runs>" --out config.yaml
```

or, if they exported `selections.json` from the HTML report:

```bash
legacy2mcp generate ./legacy2mcp-analysis --selections selections.json --base-url "<url>" --out config.yaml
```

Never add `--allow-writes` on your own. Write tools stay hidden unless the
user asks for them after you've explained what they change. Point
`--base-url` at a staging copy, not production, unless the user says
otherwise.

Then run `legacy2mcp inspect --config config.yaml` and show the tools, and
follow the `legacy2mcp-wire` skill to connect it to an MCP client.
