# `legacy2mcp analyze`, `report` and `generate`

Point legacy2mcp at a local Python, JavaScript/TypeScript, Java, Kotlin, Scala, Elixir, Ruby, Perl, PHP, Fortran, C++, ColdFusion, Classic ASP, VB.NET, VB6/VBA, Delphi / Object Pascal, Oracle PL/SQL, T-SQL (SQL Server) or Progress 4GL / OpenEdge ABL codebase and it
tells you what the code does, which business flows exist, how risky each one
is, which MCP tools to build and in what order. It can then generate the MCP
server for the flows you approve.

```bash
pip install "legacy2mcp[analyze]"
legacy2mcp analyze ./my-app --no-ai          # offline, 0 tokens
open legacy2mcp-analysis/report.html          # review, tick tools, export selections.json
legacy2mcp generate legacy2mcp-analysis --selections selections.json \
  --base-url https://staging.my-app.example --out config.yaml
legacy2mcp run --config config.yaml           # or let your MCP client launch it
```

A sample report generated from a public open-source app is in
[`docs/sample-report/`](sample-report/).

## What it finds

|  | Python (stdlib `ast`) | JavaScript / TypeScript (tree-sitter) | Java (tree-sitter) | Kotlin (tree-sitter) | Scala (tree-sitter) | Elixir (tree-sitter) | Ruby (tree-sitter) | Perl (tree-sitter) | PHP (tree-sitter) | ColdFusion (tag scanner) | Classic ASP (tokenizer) | VB.NET (scanner) | C++ (tree-sitter) | Fortran (tree-sitter) | T-SQL (tokenizer) | Progress 4GL / OpenEdge ABL (scanner) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| HTTP routes | Flask (incl. blueprints and `register_blueprint()` prefixes), FastAPI (incl. `APIRouter` and `include_router()` prefixes), Starlette (`Route`, `add_route()`, `HTTPEndpoint` classes, `Mount` and `app.mount()` prefixes, also in a FastAPI app), Django URLconfs (`include()`, class-based views) | Express (`app.get`, `router.route().get()`, `app.use()` mounts), Fastify (`fastify.get`, `fastify.route({…})`, `fastify.register(…, { prefix })` mounts), Next.js pages router and app router, Next.js server actions (`"use server"` files, one `POST` entry point per exported async function) | Spring Boot (`@RestController`, `@RequestMapping`, `@GetMapping`/..., `@PreAuthorize`/`@Secured`), Java Servlets (`@WebServlet`, `WEB-INF/web.xml`), JAX-RS (`@Path`, `@GET`/`@POST`/...) | Spring Boot (`@RestController`, `@Controller`, `@RequestMapping`, `@GetMapping`/…, `@PreAuthorize`/`@Secured`), Ktor (`routing { }`, nesting through `route(…)`, `method(…)` and `authenticate { }`, the `get`/`post`/… verbs, same-file `fun Route.x()` route groups) | Play `conf/routes`, Akka HTTP / Pekko directives | Phoenix router `scope`, `pipe_through`, `get`/`post`/`put`/`patch`/`delete` and `resources` | Rails `config/routes.rb` (`get`/`post`/…, `match`, `root`, `resources`/`resource` with `only:`/`except:`, `namespace`/`scope` prefixes, nested resources, `member`/`collection`, and routes inside `if`/`case`), Sinatra `get "/x" do … end` at the top level or in a `Sinatra::Base` subclass | CGI scripts (one route at the file's own path, `POST` when it reads form data), Mojolicious::Lite `get '/x' => sub {}`, Mojolicious route tables (`$r->get('/x')->to('orders#create')`, `$r->under('/admin')` bridges, `->route(...)->via(...)`), Dancer/Dancer2 routes with `prefix`, Catalyst `:Path`/`:Local`/`:Global`/`:Chained` with `:Args`/`:CaptureArgs` | Laravel `Route::get/post/put/patch/delete/match/any`, `resource`/`apiResource` (with `only`/`except`), closures and every controller form, `prefix`/`middleware`/`controller` groups, and the prefix a route file is loaded under; Symfony `#[Route]` attributes and `@Route` annotations; plain PHP pages at their own path (`POST` when the page reads `$_POST`) | Every `.cfm` page at its own path (`index.cfm` is its directory, `Application.cfm` is not a URL); `<cffunction access="remote">` at `/path/File.cfc?method=name`; ColdBox handler actions at `/{handler}/{action}` (the default `:handler/:action?` route, `index` at `/{handler}`); FW/1 controller actions at `/index.cfm?action={section}.{item}` | Each `.asp` page as a route at its path (`POST` when reading `Request.Form`, `GET` otherwise); `#include` links shared `.inc` modules | ASP.NET MVC / Web API actions from `<HttpGet>`/`<HttpPost>`/…, `<AcceptVerbs>`, `<Route>` and `<RoutePrefix>` (including `[controller]`/`[action]`, route constraints and optional/catch-all segments normalized), plus WebForms code-behind `Page_Load` and `Handles ... .Click` event handlers at the `.aspx` path | Crow (`CROW_ROUTE`, `.methods`), Drogon (`ADD_METHOD_TO`/`METHOD_ADD` inside `METHOD_LIST_BEGIN`..`END`, `PATH_ADD` inside `PATH_LIST_BEGIN`..`END`, `registerHandler`), Pistache (`Routes::Get`/... and `router->get`/`post`/.../`addRoute`), cpprestsdk (`http_listener` + `.support(methods::...)`), Boost.Beast (best-effort `target()`/`method()` checks in handlers taking a request) | — no HTTP routes: `.f`, `.f90` and `.for` files are batch programs and modules | — a database script has no routes | PASOE `OpenEdge.Web.WebHandler` subclasses (`HandleGet`/`HandlePost`/`HandlePut`/`HandleDelete`/`HandlePatch`/`HandleHead`/`HandleOptions`) with placeholder paths kept non-exposable until URI mappings are configured |
| Other entry points | click / typer commands, argparse sub-commands, Django management commands, Celery tasks, APScheduler and `schedule` jobs, pika consumers | commander commands, node-cron / node-schedule jobs, BullMQ workers, amqplib and kafkajs consumers | `@Async` Spring background methods | `@Scheduled` Spring jobs | None yet: routes are the only entry points a Scala file contributes | Oban worker `perform/1`; Broadway `handle_message/3` and `handle_batch/4`; literal Quantum `config ..., Scheduler, jobs: [{cron, {Module, :function, args}}]` entries. Dynamic job lists and callback closures are skipped. | ActiveJob and Sidekiq `perform`, Rake `task` blocks, `whenever` `every … do runner "Class.method" end` schedules | — no job or CLI convention is detected: a cron-driven script is analyzed for its side effects only | Artisan command classes (`$signature`), Laravel scheduler `command`/`job`/`call` entries | None yet: a scheduled task is configured in the ColdFusion administrator, not in source | — no CLI or scheduled-job convention | None yet: MVC actions and WebForms pages are the only HTTP entry points; scheduled jobs and console entry points are analyzed for effects only | — no job or CLI convention is detected: routes are the only entry points a C++ file contributes | `program` units and public module procedures as `cli_command` batch entry points; `scheduled_job` is not inferred | Stored procedures and functions, triggers, SQL Server Agent job steps (`sp_add_jobstep`) | Standalone `.p`/`.w` procedures as `cli_command` batch entry points |
| Side effects | SQLAlchemy, Django ORM, raw SQL on a DB-API cursor or connection (table names), PyMongo, `requests`/`httpx`/`aiohttp`, Stripe/Braintree, `smtplib`/Django mail/SendGrid/Amazon SES/Postmark/Mailgun, Celery/RQ queues, file writes, auth (`login_user`, `set_password`, JWT) | Prisma, Mongoose/Sequelize/TypeORM, raw SQL (pg, mysql2, mssql, SQLite, pg-promise, `knex.raw`, `` sql`...` ``, Prisma `$queryRaw`/`$executeRaw`), `fetch`/axios, Stripe, nodemailer/Resend/SendGrid, BullMQ/amqplib/SQS, `fs` writes, jwt/bcrypt | Spring Data JPA, `JdbcTemplate`, `EntityManager`, raw SQL, `RestTemplate`/`WebClient`/`HttpClient`, Stripe/PayPal, `JavaMailSender`, `KafkaTemplate`/`JmsTemplate`/`RabbitTemplate`, `Files` writes, `PasswordEncoder` | Spring Data JPA (incl. repository interfaces declared in the same file), `JdbcTemplate`, raw SQL, Exposed (`insert`/`update`/`deleteWhere` vs `select`), `RestTemplate`/`WebClient`, Stripe, `JavaMailSender`, `KafkaTemplate`/`RabbitTemplate`, Ktor `HttpClient` (`get`, `post`/`put`/`patch`/`delete`, `submitForm`, `send`/`exchange`) | See the Scala notes under [Limits](#limits) | Ecto `Repo.all`/`get`/`one` and writes/transactions, raw SQL queries, HTTPoison/Req/Tesla, Swoosh/Bamboo, Stripe, `File` mutations, Oban inserts | ActiveRecord (`create`/`save`/`update`/`destroy`/`delete_all`/`update_all` vs `find`/`where`/`pluck`), raw SQL through `execute`/`find_by_sql`, `Net::HTTP`/Faraday/HTTParty/RestClient, Stripe/Braintree, ActionMailer `deliver_now`/`deliver_later`, `perform_later`/`perform_async`/Bunny `publish`, `File`/`FileUtils` writes, ActiveStorage `attach`, Devise `sign_in` and password changes | DBI `do`/`prepare`/`execute` with the table and verb taken from the SQL (heredocs included), DBIx::Class `create`/`update`/`delete` against the result class named in `->model('DB::Order')`, LWP::UserAgent/HTTP::Tiny/Mojo::UserAgent/WWW::Mechanize, Net::SMTP/Email::Sender/MIME::Lite and `open` pipes to `sendmail`, `open` writes/`unlink`/`rename`/File::Path/File::Slurp/Path::Tiny, `authenticate`/`login`/password changes | PDO, mysqli and `mysql_query()` SQL (verb and table), Eloquent, Laravel query builder, Doctrine, curl, Guzzle, Laravel `Http`, `file_get_contents()` on a URL, `mail()`, `Mail::`, PHPMailer, Symfony Mailer, Stripe, PayPal, `dispatch()`/`Queue::`, php-amqplib, file functions and `Storage`, `password_hash()`, `Auth::`, sessions, `exec()`/`system()`/`shell_exec()` and backticks (`process`) | `<cfquery>` and `queryExecute()` (verb and first table), `<cfstoredproc>`, `<cfhttp>`, `<cfmail>`, `<cffile>`/`<cfdirectory>` and `fileWrite()`/`fileDelete()`, `<cflogin>`/`<cfloginuser>`/`<cflogout>`/`getAuthUser()` | ADO `Conn.Execute` / `Recordset` SQL (tables and verbs from literal or concatenated SQL), `CDO.Message.Send`, `MSXML2.ServerXMLHTTP`, `Scripting.FileSystemObject`, `Session` auth reads/writes | ADO.NET `SqlCommand` (`ExecuteNonQuery` vs `ExecuteReader`/`ExecuteScalar`, SQL text tracked through `CommandText`/string variables), Entity Framework (`SaveChanges`, `ExecuteSql*`/`SqlQuery`, `DbSet` operations), `TableAdapter`/`DataAdapter`, `HttpWebRequest`/`WebClient`/`HttpClient`, `SmtpClient`, `File` calls and MSMQ `MessageQueue` | ODBC, OTL, SOCI, libpqxx and Qt SQL, Drogon `execSqlSync`, libcurl and cpprest `http_client`, `ofstream`/`fstream`/`fopen` writes, `system`/`popen`/Windows process calls as the shared `process` kind, auth name heuristics | `open`/`read`/`write`/`close` on units and literal file paths, `call system`/`execute_command_line` (`process`, with mailer commands as `email` and `curl`/`wget` as `http_out`), embedded `EXEC SQL ... END-EXEC` blocks (`db`) | `SELECT`, `INSERT`/`UPDATE`/`DELETE`/`MERGE`/`TRUNCATE`, `SELECT INTO`, DDL and `GRANT`/`DENY`/`REVOKE`, linked servers, dynamic SQL (`EXEC (@sql)`, `sp_executesql`, `OPENQUERY`), `sp_send_dbmail`, HTTP through `sp_OACreate`, and external programs (`xp_cmdshell`, other COM objects, CLR routines, non-T-SQL job steps) | `FOR EACH`/`FIND` reads vs `CREATE`/`ASSIGN`/`DELETE`/`BUFFER-COPY` writes on persistent tables and resolved buffer aliases (temp-tables, local variables and handle `CREATE`/`DELETE` excluded), `OUTPUT TO` files, `OUTPUT THROUGH` (`process`), `OpenEdge.Net.HTTP` client calls, SMTP via `smtpmail.p`; unresolved buffers, includes and dynamic calls flagged |
| Inputs | signature params, `request.args`/`request.form`/`request.GET`/`request.POST`, argparse `add_argument()` | `req.body`/`req.query`/`req.params`, destructuring, `await request.json()`, `searchParams.get()` | `@PathVariable`/`@PathParam`, `@RequestParam`/`@QueryParam`, `@RequestBody`, `@FormParam`, `req.getParameter()` | `@PathVariable`, `@RequestParam` (incl. `required = false` and nullable types), `@RequestBody`, `@RequestHeader`, `@CookieValue`, `@RequestPart` | See the Scala notes under [Limits](#limits) | Phoenix `:id` route parameters are marked as path inputs. Other function parameters, including `params`, keep an unclassified location unless they match a route parameter; underscore-prefixed unused params and `conn` are omitted. | `params[:x]`, `params.require(:x).permit(…)`, `:id` route segments; Devise `before_action`/`skip_before_action` decide the route's `authenticated` flag | `$q->param`, `$c->param`, `route_parameters`/`body_parameters`/`query_parameters`, `$c->req->params->{x}`, `:id` route segments, and Catalyst `:Args(n)`/`:CaptureArgs(n)` captures named after the parameters they fill when the sub names them | route placeholders, `$_GET` (`query`), `$_POST` (`form`), `$_REQUEST`, `filter_input()`, `$request->input()`/`query()`/`post()`, Symfony `$request->query`/`request`, command arguments and options | `url.x` and `form.x` reads (including inside `<cfqueryparam>`), `<cfparam name="url.x">`, `<cfargument>`, ColdBox `event.getValue()`, FW/1 `rc.x`; a write to one of those scopes is not an input | `Request.QueryString(...)` (`query`), `Request.Form(...)` (`form`), `Request.Cookies(...)` (`cookie`), `Request(...)` | Signature parameters (MVC route parameters become path inputs), `Request.QueryString`/`Form`/`Cookies`/`Headers` reads | Crow `url_params.get()`/`get_header_value()`, Drogon `getParameter()`/`getHeader()`/`getCookie()`, Pistache `query()`/`headers()`/`param()`, cpprest `headers().find()`, and `:id`/`{id}`/`<int:id>` path parameters | — no HTTP request inputs; subroutine and function parameters are recorded on entry points, with `optional` marked not required | Procedure and function parameters with their types; one with a default is optional | Method and procedure parameter declarations with types |

**NestJS guards:** Static guards passed to `@UseGuards()` are recorded in each
route's `middleware` metadata. Controller-level guards are inherited by the
controller's routes and combined with method-level guards; multiple guards
are retained without duplicate entries. Authentication inference is narrower
than guard detection: `AuthGuard` (including `@nestjs/passport`'s
`AuthGuard('jwt')`) and names containing `Auth` or `Jwt` count as authentication,
while `RolesGuard`, `PermissionsGuard` and `ThrottlerGuard` do not by themselves.
This is a name-based static heuristic, not inspection of a guard's implementation.
Dynamic guard expressions and global registration through
`app.useGlobalGuards()` or `APP_GUARD` are not detected.

**Oracle PL/SQL** uses a lightweight, dependency-free parser:

- Entry points: public package declarations, standalone procedures
  and functions, ORDS REST handlers and Oracle scheduled jobs.
- Public package routines and standalone procedures/functions appear
  as `stored_procedure` entry points in the analysis report.
  `generate` can turn standalone ones into tools (see
  [Stored procedures](#stored-procedures)); packaged ones are skipped.
- Files with `.pks`, `.pkb`, `.prc` and `.fnc` extensions are recognized
  as PL/SQL. Generic `.sql` files are analyzed only when their content
  contains recognizable Oracle-specific syntax. Files with SQL Server
  syntax go to the T-SQL analyzer below. Other SQL files are skipped and
  counted in the report's appendix.
- Side effects: static DML, SELECT queries, outbound HTTP, email,
  queue operations, file access and dynamic SQL.
- Package specifications and implementations are resolved across
  files, including calls from public routines to private helpers.
- Dynamic SQL and SELECT FOR UPDATE are flagged for review.
- Source is analyzed offline. No Oracle connection is required.

**Fortran** is analyzed with tree-sitter:

- Entry points: `program` units and public module procedures, recorded as
  `cli_command` batch entry points. `scheduled_job` is only used when a
  schedule is visible in source; Fortran batch units have no such convention
  here.
- Module visibility follows the module's default `private`/`public` statement
  and `private ::`/`public ::` lists, so helpers stay out of entry points.
- Side effects: `open`/`read`/`write`/`close` on units and literal file paths,
  `call system`/`execute_command_line` (`process`, with mailer commands kept
  as `email` and `curl`/`wget` as `http_out`), and embedded
  `EXEC SQL ... END-EXEC` blocks classified as `db`.
- `print`, `write(*,*)` and writes to units 6, `output_unit` and `error_unit`
  are stdout and ignored.
- Batch entry points are reported for risk mapping and are not exposed as MCP
  tools.


**T-SQL (SQL Server)** uses a lightweight, dependency-free tokenizer:

- Entry points: each stored procedure and function (`stored_procedure`), each
  trigger (`message_handler`), and each SQL Server Agent job step added with
  `sp_add_jobstep` (`scheduled_job`). `generate` can turn procedures and
  functions into tools (see [Stored procedures](#stored-procedures)), but not
  triggers or job steps.
- A `.sql` file is read as T-SQL only when it has T-SQL syntax (`GO`
  separators, `CREATE PROCEDURE ... AS`, `[bracketed]` names, `@variables`,
  `sp_`/`xp_` calls) and none from another dialect. No file is read as both
  PL/SQL and T-SQL.
- A write through a linked server is a database write on the four-part name.
- `EXEC` is followed into other files. Names are matched without regard to
  case, and a name without a schema is looked up in the caller's schema,
  then in `dbo`. A procedure that isn't in the scanned code is flagged for
  review.
- Dynamic SQL (`EXEC (@sql)`, `sp_executesql`, `OPENQUERY`) is flagged for
  review and never read-only.
- Source is analyzed offline. No SQL Server connection is required.

**Progress 4GL / OpenEdge ABL** uses a lightweight, dependency-free scanner:

- Entry points: PASOE `OpenEdge.Web.WebHandler` HTTP handler methods (`HandleGet` through `HandleOptions`) as `http_route` with placeholder paths kept non-exposable (`exposable=False`, `include=False`) until `openedge.properties` URI mappings are configured, and standalone `.p`/`.w` procedures as `cli_command` batch entry points. Unresolved route mappings keep `read_only` when the handler body itself only reads (matching `ktor_shop`), whereas any unresolved execution path (missing/dynamic include, unresolved `RUN`, unresolved buffer assignment, `CREATE VALUE(...)`, `RUN VALUE(...)`, `QUERY-PREPARE`, unresolved handler, or parse error) is never `read_only`.
- Content checks in `abl_detection.py` keep `.cls`, `.p`, `.w` and `.i` files conservative in mixed repositories: `.cls` files check `looks_like_vb()` first so VB6/VBA classes coexist with OpenEdge ABL classes, `.w` files check `is_abl_procedure_text()` (with AppBuilder markers and CWEB exclusion), and Apex, LaTeX, Prolog, MATLAB, C/SWIG and CWEB files are left alone.
- Side effects: `FOR EACH`/`FIND` reads vs `CREATE`/`ASSIGN`/`DELETE`/`BUFFER-COPY` writes on persistent tables and resolved buffer aliases (excluding declared `TEMP-TABLE`/`WORK-TABLE`, local variables, and handle `CREATE`/`DELETE`), `OUTPUT TO` files (`TERMINAL` and `CLIPBOARD` ignored), `OUTPUT THROUGH` (`process`), `OpenEdge.Net.HTTP` calls, and SMTP via `smtpmail.p`.
- Include files (`{file.i}`) propagate `TEMP-TABLE` and `BUFFER` declarations when present in the scanned repo.
- Limits: preprocessor conditionals (`&IF`/`&ELSE`) and macro argument substitution (`{1}`, `{&param}`) are not evaluated, and URI mappings outside source files are not parsed. Validation uses Progress documentation and synthetic fixtures offline.

Handlers that branch on the HTTP method (`if request.method == "POST"`,
`form.validate_on_submit()`, `switch (req.method)`) are traced per method,
so a GET flow doesn't inherit its POST branch's writes.

## The pipeline

1. **Discovery** respects every `.gitignore`, a `.legacy2mcpignore` (same
   syntax) and `--exclude PATTERN`, and skips tests and migrations unless you
   pass `--include-tests`. Every exclusion is counted in the report's appendix.
2. **Parsing** happens per language. Nothing is imported, installed or executed.
3. **Graphs**: the call graph (internal calls, plus queue hand-offs as async
   edges), the module graph (imports) and the data-access graph (function → table, host, payment provider, queue, email, file, auth, external program).
4. **Flows**: one per entry point, depth-first in source order, each function
   expanded once. A flow is cut after 8 levels of functions (the handler is the
   first) or 150 steps.
5. **Risk** is assigned by rules first: *read-only*, *low-risk write*, or *high-risk*
   (payments, database deletes, external HTTP sends, email, credential and
   token changes, dangerous process commands, HTTP DELETE). Each reason carries its `file:line`. A write
   with no visible authentication middleware or token check is flagged;
   sign-in, sign-up and password-reset routes are public by design and not flagged.
   If the analyzer cannot resolve an HTTP route's handler, it has not assessed
   the handler's effects. It rates DELETE as high risk and every other method
   as low-risk write, including GET. The report explains that the risk is
   unverified. These proposals are excluded by default even when the route is
   exposable.
6. **AI enrichment** (optional, see below).
7. **Orchestration blueprint**: a coordinator, one specialist agent per
   business domain (at most 8), an operations agent for background flows, and an approval
   point on every write tool. Multimodal opportunities (documents, images,
   voice) are inferred from names, each with its evidence.
8. **Roadmap**: phase 1 is read-only tools, phase 2 is low-risk writes with
   approval, and phase 3 is orchestration. Each phase has effort, risk,
   prerequisites and exit criteria.
9. **Report**: `report.html`, one self-contained file.
10. **Generate**: approved HTTP tools become a `type: rest` adapter, and approved
    stored procedures a `type: db` adapter.

### How risk is decided

Each side effect a flow step makes has one row here. A flow's risk is the
highest level any of its steps or its entry point earns, and `info` reasons
never raise it. The table is checked against `analysis/risk/rules.py` by
`tests/test_analysis_risk_table.py`, so a rule change that misses the docs
fails the test.

| Kind | Op | Risk | Rule |
| --- | --- | --- | --- |
| `db` | `read` | read-only | reads never add risk |
| `db` | `write` | low-risk write | writes the target rows, or moves a sequence (`NEXT VALUE FOR`, `NEXTVAL`, `setval`, `GEN_ID`); a delete verb (`DELETE`, `DROP`, `TRUNCATE`, `destroy`, `deleteMany`, ...) is high-risk |
| `db` | `unknown` | low-risk write | SQL that couldn't be classified as read or write, including `SELECT FOR UPDATE`, dynamic SQL (`EXECUTE IMMEDIATE`, `EXEC (@sql)`, `sp_executesql`), unresolved PL/SQL and procedures whose source isn't in the scanned code |
| `http_out` | `read` | read-only | reads never add risk |
| `http_out` | `write` | high-risk write | sends data to an external service; a relative path starting with a single `/` (the app's own API) is low-risk, while `//host/path` is an external URL |
| `http_out` | `unknown` | low-risk write | an outbound call whose method couldn't be read |
| `email` | `read` | read-only | reads never add risk |
| `email` | `write` | high-risk write | sends email outside the system |
| `email` | `unknown` | high-risk write | sends email outside the system |
| `payment` | `read` | read-only | reads never add risk |
| `payment` | `write` | high-risk write | moves money through the payment provider |
| `payment` | `unknown` | high-risk write | moves money through the payment provider |
| `queue` | `read` | read-only | reads never add risk |
| `queue` | `write` | low-risk write | enqueues background work |
| `queue` | `unknown` | low-risk write | enqueues background work |
| `file` | `read` | read-only | reads never add risk |
| `file` | `write` | low-risk write | writes or deletes local files |
| `file` | `unknown` | low-risk write | writes or deletes local files |
| `auth` | `read` | read-only | reads never add risk |
| `auth` | `write` | high-risk write | changes credentials or issues tokens |
| `auth` | `unknown` | high-risk write | changes credentials or issues tokens |
| `process` | `read` | low-risk write | runs a program outside the analyzed code (`system`, `popen`, `subprocess`, `child_process`, `Runtime.exec`, `exec.Command`, `Process.Start`, `execute_command_line`, ...); always a write, high-risk when the command is dynamic or `xp_cmdshell` |
| `process` | `write` | low-risk write | runs a program outside the analyzed code (`system`, `popen`, `subprocess`, `child_process`, `Runtime.exec`, `exec.Command`, `Process.Start`, `execute_command_line`, ...); always a write, high-risk when the command is dynamic or `xp_cmdshell` |
| `process` | `unknown` | low-risk write | runs a program outside the analyzed code (`system`, `popen`, `subprocess`, `child_process`, `Runtime.exec`, `exec.Command`, `Process.Start`, `execute_command_line`, ...); always a write, high-risk when the command is dynamic or `xp_cmdshell` |
| `unresolved` | `read` | read-only | never recorded: an unresolved call is always `unknown` |
| `unresolved` | `write` | low-risk write | never recorded: an unresolved call is always `unknown` |
| `unresolved` | `unknown` | low-risk write | a call, include or unparsed code whose effects aren't known (PHP, VB6/VBA and Delphi only) |

**Running another program** is a `process` effect in every analyzer: Python
`subprocess`, `os.system`/`os.popen`/`os.exec*`/`os.spawn*` and asyncio
subprocesses; Node `child_process`, `execa` and `shelljs.exec`; Java and Kotlin
`Runtime.exec` and `ProcessBuilder.start`; Go `exec.Command`/`CommandContext`,
`syscall.Exec` and `os.StartProcess`; VB.NET `Process.Start` and `Shell()`;
VB6/VBA `Shell`, `WScript.Shell` `Run`/`Exec` and DLL functions;
Delphi `ShellExecute`, `WinExec`, `CreateProcess`, `TProcess` and DLL functions;
C/C++ `system`/`popen`/`exec*`; Fortran `execute_command_line`; T-SQL
`xp_cmdshell`; PHP `exec`, `system`, `shell_exec`, `passthru`, `popen`,
`proc_open`, `pcntl_exec` and backticks. A command made only of string literals
is a low-risk write. Any other argument (request input, a variable, a
concatenation or a `ProcessBuilder`, whose command is set elsewhere) makes it
high-risk.

The entry point itself adds rules. An HTTP `DELETE` is a high-risk write,
and a `POST`/`PUT`/`PATCH` whose handler shows no write is a low-risk write
with a "verify" reason. A read-only flow whose handler name suggests a write
gets the same low-risk reason. An HTTP route whose handler cannot be resolved
is never read-only: `DELETE` is a high-risk write and every other method,
including `GET`, is a low-risk write with unverified risk.

A flow cut at the depth or step limit is never read-only, because nothing past
the limit was checked. If no write was found before the cut, it is a low-risk
write with an "unverified" reason, and its tool starts unselected. A flow that
is already higher keeps its level. In both cases the tool carries a note to
check the rest of the route.

Authentication is tracked separately: a write
with no visible auth middleware or token check is flagged, but that flag does
not change the risk level.

## The report

`report.html` opens offline from disk. Cytoscape.js is inlined and a
Content-Security-Policy blocks every network request. Sections: executive summary
and recommended first steps, codebase map, call-graph/data-flow view,
business flows, proposed MCP tools (with include toggles and a
**Export selections.json** button), agent topology, multimodal
opportunities, phased roadmap, and a methodology/scope appendix. It has search,
risk filters, light and dark themes, and a print-to-PDF layout. Link to one
flow with `report.html#flow=<flow-id>`.

`legacy2mcp report <analysis.json|dir> [--out file.html]` regenerates the
HTML from a saved `analysis.json`.

## AI enrichment (optional, bring your own key)

The offline result is complete. With a key, an LLM writes plain-English flow
names and descriptions, tool names and descriptions, review notes, agent
descriptions and orchestration advice.

```bash
pip install "legacy2mcp[analyze,ai]"
export ANTHROPIC_API_KEY=...        # or OPENAI_API_KEY + --provider openai
legacy2mcp analyze ./my-app --ai-dry-run    # writes ai-payload.json, sends nothing
legacy2mcp analyze ./my-app                 # preview, confirm, send
```

| Flag | Meaning |
|---|---|---|
| `--provider anthropic\|openai` | default: whichever key is set (`anthropic` also works with an `ant auth login` profile when named explicitly) |
| `--model` | default `claude-opus-5-5` (Anthropic) / `gpt-4o-mini` (OpenAI) |
| `--max-tokens-budget N` | hard cap on input+output tokens (default 200,000; 0 = none); requests that would exceed it are skipped. Tokens billed by failed requests (refusal, truncation, bad JSON) count too |
| `--ai-snippets` | also send up to 40 lines of each handler's source (redacted). Default: structure only |
| `--ai-dry-run` | write the payloads to `<out>/ai-payload.json` and stop (the orchestration request is shown with rule-based flow names; when sent, it carries the AI names from the earlier requests instead) |
| `--yes` | don't ask before sending (non-interactive runs without it stay offline) |
| `--api-key-env`, `--base-url` | custom key variable; OpenAI-compatible gateway |

Guarantees:
- **You see it first.** A preview shows the request count, estimated tokens and
  cost, and the number of redactions before anything is sent.
- **Minimal data.** By default it sends entry points, step labels, resource names,
  risk reasons and parameter names, never file contents.
- **Secret redaction.** Every payload is scanned for secrets by content (provider
  API keys, cloud/SaaS tokens, JWTs, bearer tokens, private keys,
  credentials in connection strings, `password = "..."`-style assignments)
  and scrubbed before sending. Each text field is scanned on its own before
  the payload is encoded, then the encoded payload is scanned again. Analysis
  removes userinfo from recorded URL details before building the structure
  used for AI requests and `--ai-dry-run`. Opt-in source snippets are separate
  and still use the existing pattern-based redaction; review them before
  sharing.
- **Rules win.** AI never changes a risk level, a tool's safe flag, or what's
  selected by default. Invented flow ids are ignored, and names are sanitized
  and capped.
- **Failure is harmless.** A refusal, timeout, bad JSON or exhausted budget leaves the
  offline result in place.

## `generate`

```bash
legacy2mcp generate <analysis.json|dir> [--flows id,id] [--selections selections.json]
    [--base-url URL] [--allow-writes] [--auth-token-env VAR] [--server-name NAME] [--out config.yaml]
```

It selects tools from `--flows` (flow ids or tool names), the report's
`selections.json`, or by default the read-only tools. It then writes a config for
the existing REST adapter (HTTP routes) and db adapter (stored procedures),
so every tool gets JSON-Schema validation and audit logging.
Selected write tools are in the config but stay hidden until
`allow_write_operations: true` (`--allow-writes`). If you explicitly select
an exposable route with an unresolved handler, the generated endpoint is
marked `write: true` and `needs_review: true`, even for GET, as long as the
analysis is fresh; a selection does not re-derive the risk of an older
analysis (next paragraph). It stays hidden unless write operations are
enabled. The config's `# TODO` header lists what static analysis couldn't
settle: structured request bodies to spell out field by field, form-encoded
endpoints, header or cookie inputs the REST endpoint can't send (left out),
missing auth, the base URL, and the human approval your MCP client should
require for high-risk tools (legacy2mcp audit-logs every call but doesn't
pause for approval). Check the result
with `legacy2mcp inspect --config config.yaml`.

When you generate from a fresh analysis, tool descriptions omit userinfo from
recorded absolute outbound URLs. Regenerate the analysis first if it was saved
by an older version that recorded those credentials. An analysis saved by a
version that still rated unresolved routes as read-only keeps those read-only
proposals, and `generate` trusts the saved proposals, so re-run `analyze`
before `generate` after upgrading. A `selections.json` exported from an older
report can still name such a route: `generate` matches selections by flow id
or tool name and does not re-check why a route was selected, so review a
pre-upgrade selection file before passing it to `generate`.

### `generate --scaffold`: a wrapper for functions with no entry point

A library, a calculator class or a pricing module has functions but nothing
callable, so no tool can come from it. `--scaffold` writes a thin HTTP wrapper
around the functions you pick. Then the existing REST path does the rest.

```bash
legacy2mcp generate <analysis.json|dir> --scaffold python                       # list the functions it can wrap
legacy2mcp generate <analysis.json|dir> --scaffold python \
    --functions pricing/calc.py::Calculator.add,pricing/store.py::save_price [--out .] [--force]
```

It writes one file, `legacy2mcp_wrapper.py`, a FastAPI app. legacy2mcp never
imports, builds or runs it: review it, keep it in the repository root, then
from there:

```bash
uvicorn legacy2mcp_wrapper:app --app-dir . --host 127.0.0.1 --port 8000
legacy2mcp init http://127.0.0.1:8000
```

The wrapper has **no authentication**, so keep it on localhost.

- **Routes.** Each function becomes `/<dotted module>/<qualname>`, e.g.
  `/pricing.calc/Calculator.add`, with the operationId
  `pricing_calc__Calculator_add`, which `init` uses as the tool name. Two picks
  that would get the same route or operationId stop the command with an error.
- **GET or POST.** A route is a GET only when the function is provably pure:
  no side effect of its own, and every call it makes, however deep, resolves
  to another pure function in the repo or is a known-pure builtin (`round`,
  `sum`, `len`, `math.*`, ...). Anything else, including a call that can't be
  resolved such as a method on a parameter, makes it a POST with a JSON body,
  so it becomes a write tool hidden behind `allow_write_operations`.
- **Parameters.** Types come from the annotations: `int`, `float`, `str`,
  `bool`, and lists of those. A missing or unknown type becomes a string with a
  `# TODO(legacy2mcp)` comment. A read-only function that takes a `dict` is
  skipped, since a dict can't go in a query string.
- **What can be wrapped.** Module functions and methods of a top-level class.
  `@staticmethod` and `@classmethod` methods are called on the class; other
  methods on a new instance, but only when the class can be created with no
  arguments and has no base class. `async def` functions are awaited. Skipped
  functions are listed with the reason.
- **Module state.** A function that only assigns to module-level state
  (`CACHE[key] = value`, `global counter`) makes no call and has no side
  effect, so it stays a GET. It only changes the wrapper process's memory, but
  check such functions when you review the file.
- **Errors.** An exception in a wrapped function becomes a plain 500
  (`"The wrapped function failed."`) and is logged on the server; no traceback
  is sent.

Python is the first language; the wrapper needs FastAPI with Pydantic 2.

### Stored procedures

T-SQL and PL/SQL stored procedures and functions are proposed as tools. Those
you select become a `type: db` adapter, one per dialect (`mssql`, `oracle`):

```yaml
adapters:
  - id: legacy-db
    type: db
    config:
      dialect: mssql
      dsn_env: LEGACY2MCP_DB_DSN
      allow_write_operations: false
      procedures:
        - name: GetCustomer
          schema: dbo
          read_only: true
```

- Only read-only procedures are selected by default.
- You can select a procedure that writes with `--flows` or `--selections`, but
  it stays hidden unless you pass `--allow-writes`.
- Set `LEGACY2MCP_DB_DSN` to your database connection string before running the
  server. If you generate both dialects, both adapters name this variable, so
  give one of them a different `dsn_env`.
- `--base-url` is only needed when the config also has HTTP tools.
- `procedures:` calls standalone routines only. Packaged Oracle routines are
  skipped with a TODO at the top of the config. Any dotted PL/SQL name is
  treated as packaged, so this includes schema-qualified standalone routines.

The db adapter reads each procedure's parameters from the live database at
startup. See the [db adapter](adapters/db.md) for what it can call.

## `analysis.json`

`analysis.json` is versioned (`schema_version: "1"`) and deterministic. Paths are
repo-relative, lists are sorted, and run-specific values sit under `meta`, which
never contains an absolute local path. Top-level sections: `summary`, `scan`,
`modules`, `entry_points`, `graph`, `flows`, `tools`, `orchestration`,
`multimodal`, `roadmap`, `meta`. See `src/legacy2mcp/analysis/model.py`.

## Limits

This is static analysis. Calls through dynamic dispatch, dependency
injection containers, reflection, or variables whose type isn't visible
locally aren't followed, so "read-only" means "no write was found". A route
whose handler cannot be resolved is not marked read-only. Treat
the report as a map to review, not a proof. Python, JS/TS, Java, Kotlin, Scala, Elixir, Ruby, PHP, Perl, C++, Fortran,
ColdFusion, Classic ASP, VB.NET, VB6/VBA, Delphi, PL/SQL and T-SQL are currently supported;
other languages are on the [roadmap](roadmap.md).

In JavaScript and TypeScript, queries built with Drizzle, Knex, Kysely and
Supabase are recognized by the name of the handle: `db`, `database`, `knex`,
`trx`, `tx`, `transaction`, `supabase`, or a name that ends in one of these
(`ordersDb`). A Knex instance created in the same file can have any name.
Knex's `knex.schema` and Supabase's `rpc()` and `storage` are not covered.

A Prisma client is recognized by the name `prisma`, a name that contains it
(`prismaClient`), `db`, `database`, `tx`, `trx`, or a name that ends in one of
these (`ctx.db.order.create()`). The client that `prisma.$transaction(async
(tx) => ...)` passes to its callback can have any name.

PL/SQL analysis is deliberately limited to common static patterns.
It is not a complete Oracle grammar or a runtime security audit.
Overloaded and nested routine declarations are not supported.
ORDS module, template and handler registrations must be visible in
the same file, and their route arguments must be static literals.
Dynamically constructed handler sources cannot be resolved.
Procedure parameter signatures, package initialization effects,
database privileges and ORDS authorization policies are not modeled.
Authentication warnings mean that no supported authentication check
was detected, not that access is necessarily unrestricted.
Only standalone routines can be generated as tools; see
[Stored procedures](#stored-procedures).

C++ support has limits of its own. Tree-sitter reads the source; nothing is
compiled, loaded or run. A file the parser cannot fully read sets `parse_error`
and still contributes what could be parsed. Declarations, inline route lambdas
and calls are followed within one file; calls into another file are recorded
but not followed, and macro-generated or preprocessor-selected declarations
may be missing. Crow routes are recognized from `CROW_ROUTE`/`CROW_BP_ROUTE`
with literal paths and optional `.methods(...)` chains; Drogon route macros are
rewritten in memory to same-shaped statements with unchanged line numbers
before parsing, so only the documented `ADD_METHOD_TO`/`METHOD_ADD`/`PATH_ADD`
forms are seen. cpprestsdk routes need the `http_listener` and its literal URI
in the same file, and Boost.Beast handlers are a best-effort heuristic over
literal `target()` and `method()` comparisons. CORBA servants are not part of
this analyzer yet; they are planned with the CORBA adapter. SQL is classified
from literal statements and string concatenation; SQL assembled across calls
or stored in variables stays `db`/`unknown` rather than being assumed
read-only. Prepared statements are tracked only for simple same-handle
patterns. File writes are recognized for stream constructors/`open()` and
`fopen`/`remove` calls, not for arbitrary library code hiding writes behind
custom wrappers. Process calls (`system`, `popen`, `exec*`, Windows process
APIs) are always the shared `process` kind: a literal command is low-risk by
default, while a request-derived/dynamic command or `xp_cmdshell` is high-risk.
Authentication detection is name-based (middleware/filter names and helper
names); it does not inspect filter implementations. Control flow is followed
only for HTTP-method branches, not arbitrary `if` conditions.
Fortran support has limits of its own. Tree-sitter reads `.f`, `.f90` and
`.for` source; nothing is preprocessed, compiled, loaded or run. A file the
parser cannot fully read sets `parse_error` and still contributes what could
be parsed. Fixed-form source is best effort: leading `C`/`c`/`*` comment lines
are skipped, but continuation rules and preprocessor directives are not
modeled. File effects follow literal `file=` paths and simple integer or
`newunit=` unit assignments within one procedure; a unit passed in, opened
across calls or built from expressions is recorded without a path. `print`
and writes to units 6, `output_unit` and `error_unit` are ignored. `call
system` and `call execute_command_line` are classified from literal commands
only: a dynamic command is recorded as a high-risk `process` effect, mailer
commands become `email`, and `curl`/`wget` become `http_out`. Embedded SQL is
read only in `EXEC SQL ... END-EXEC` or one-line `EXEC SQL ...` blocks.
Generic interfaces are not resolved, and batch entry points are reported for
risk mapping but are not exposed as MCP tools.
T-SQL analysis covers common static patterns and is not a complete
SQL Server grammar. Dynamic SQL is flagged, but the statement inside it is
not read. A write that fires a trigger is not linked to that trigger, which
is listed as its own flow. Statements outside a procedure, function, trigger
or job step, such as a deployment script's own `INSERT`s, are not reported.
Service Broker messages, `BACKUP`, `RESTORE` and `DBCC` are not reported
either. A three-part name (`db.schema.proc`) is matched on its last two parts,
and a name defined in more than one file is left unresolved rather than
guessed. Database permissions and authentication are not modeled, so a T-SQL
write carries no missing-authentication warning. A T-SQL file with none of the
syntax listed above, such as plain ANSI `SELECT`s, is counted as skipped.

Kotlin has a few limits of its own. A file the parser cannot fully read is
flagged, and the mapping or `@Scheduled` entry points it could not reach are
reported by line (up to five) rather than silently missing. Calls through an
interface to its implementation, companion members called by class name
from another file, and a same-repo class spelled with its fully-qualified
name, are recorded but not followed. A repository is recognized by name
(`*Repository`, `*Repo`, `*Dao`, `*Mapper`) or by a Spring Data base
interface declared in the same file; a Spring Data interface with a
nonstandard name declared in another file is not recognized. An Exposed
table is recognized only when the file declares it or imports it by name —
a table in the same package or imported by wildcard is not. Top-level
functions are not followed across files; a call to one in another file is
recorded, but not followed. Declarations nested deeper than 64 levels are
not read, and the file says so, with the line where the cap was hit. A
file the parser otherwise read cleanly is still flagged when a declaration
in it could not be recovered from the parser's output. Recorded call names
and effect details taken from a type or receiver name are capped at 120
characters. Literal details are not truncated. Before building the graph,
analysis removes the username and password part (userinfo) from recorded
effect details that start with an absolute `scheme://` URL, regardless of
scheme or effect kind. It leaves the rest of the URL unchanged. This applies
to fresh `analysis.json` and its HTML report, including a report rebuilt
from that JSON.

Ktor support has limits of its own. Routes are found only where the routing
DSL is recognized: server `webSocket`/`webSocketRaw`, typed-body verbs
(`get<T> { }`), regex routes, static/SPA content, HTMX enhancer routes
(`hx.get { }`), the plugin builders `rateLimit(…) { }`, `resource<T> { }`
and `port(…) { }`, and the type-safe authentication builders
`authenticateWith(…) { }`, `authenticateWithOptional(…) { }` and
`authenticateWithAnyOf(…) { }` are not mapped; a verb inside any other
call's lambda is not reported. Helper expansion is same-file only: a
`fun Route.x()` group declared in another file, one that is never called
or only called from bodies the analyzer does not walk, and one cut by its
bounds are reported at an empty prefix with their own paths; recursive or
very large group structures are only partially expanded.

Some routes are listed for review and never made exposable: dynamic paths
such as `GET /<LEGACY_ORDERS>`, paths with an optional or tailcard segment
(`{id?}`, `{path...}`), a wildcard segment (`/files/*`), `HEAD`, `OPTIONS`
and `QUERY` routes, and `handle { }` routes whose method is missing or is
not an `HttpMethod.X` constant (shown as `ANY`). A route mounted under optional authentication
only is reported as not authenticated, because the handler runs without
credentials. An unresolved `::handler` passed as the route argument, such as
`get("/x", ::h)`, leaves the route listed with an empty trace and an
unresolved-handler note. An unresolved reference inside a recognized route
body does not by itself make the entry handler unresolved.

Inputs are the direct visible uses in a handler, not full body or form
schemas: `call.parameters["x"]` counts as a path parameter only when the
name appears in the composed route, otherwise as a query parameter. Client
calls are recognized on a receiver whose type resolves to `HttpClient`:
`get` is a read, `post`/`put`/`patch`/`delete` and `submitForm` are writes,
`send` and `exchange` are recorded as an HTTP effect with an unknown
operation and no URL, and `head`, `options`, `query`, `request`,
`prepareGet`/`preparePost` and `unixSocket` are not recognized. When a
file does not parse cleanly, a literal-path verb line the scan can still
see but no route was reported for is listed by line, and a `were not
checked` clause is added when the scan sees a routing body; both are a
coverage warning, not an inventory: they say nothing about why a line is
missing, and never list path-less, typed, regex or otherwise invisible
registrations (an expression-bodied `fun Route.x() = …` group is not such
a body).

Scala support has limits of its own, and they are the ones this analyzer was
built to be honest about.

**Routes.** Play routes come from `conf/routes` and `conf/*.routes` only; a
route table elsewhere is not read. `->  /api  api.Routes` prefixes an included
*route table* (`conf/api.routes`); an include whose target is a hand-written
router (`extends SimpleRouter` with `case GET(p"/x")`) produces no entry
points, and the routes it serves are missing from the report. Akka and Pekko
routes are found where the directive DSL is visible: `path`/`pathPrefix`/
`pathEnd`/`pathSingleSlash`/`rawPathPrefix`, the `get`/`post`/… verbs,
`&` conjunctions and `~`/`concat` alternation, the auth directives, and the
pass-through wrappers (`respondWith*`, `withRequestTimeout`, `logRequest*`,
`handleExceptions`, `entity`, `parameter`, `onSuccess`, …). A custom directive
whose definition lives in another file is reported at the prefix where it is
used, with no method (`ANY`), because what it adds to the path is not visible
there. A `get { }` block inside a directive *implementation* — akka-http's own
source, or a helper that returns a route fragment — is reported as a route at
the current prefix; in an application this is rare, in akka-http's own source
it produces a handful. A path segment built from a variable or a `PathMatcher`
value is not read, so such a route's path can come out shorter than it really
is. A route that delegates to another `Route` value
(`pathPrefix("api") { apiRoutes }`) is reported as one route at that prefix
with no method (`ANY`), and the routes `apiRoutes` declares are reported
separately at the paths they declare — so such a table appears twice, once at
the mount point and once unprefixed, and the delegated bodies are not merged
into the mount. A Scala service whose HTTP layer is http4s, Scalatra, Finatra, ZIO HTTP or
Lift gets **no entry points at all**: those frameworks are not read, and the
report will look empty rather than wrong. snowplow's collector is the worked
example of that.

**Handlers.** A Play handler resolves when the controller's file is named
after its class, or the class is the first type in the file. A file that
declares several controllers resolves only the first. Two files declaring the
same package and class name — a monorepo of sample apps — are ambiguous, and
the handler is reported as unresolved rather than guessed at, so a route can
show "handler could not be resolved" when the class exists elsewhere under
the same name; its risk is then reported as unverified, not read-only.

**Auth.** Play's action builder is read from the expression the method
returns: `Action`, `SecuredAction`, `AuthenticatedAction`, `UserAwareAction`
and any name ending in `Action` become the route's middleware, and `Action`
alone is not authentication. A method that reaches its builder through a
helper, a `match`, or a builder defined in another file is reported without
that middleware, so the "no authentication detected" note is a question, not a
verdict. Akka `authenticateBasic`/`authenticateOAuth2`/`authenticate`/
`authorize` become the middleware of the routes they enclose; a custom
`Directive1` that wraps them is not followed.

**Effects.** Slick's table name comes from a `TableQuery` value declared in the
same file (otherwise the val's own name is used). Anorm, Doobie and Slick
plain SQL are read from the literal: the verb and the first table. A query
whose SQL is assembled from a variable, a `doobie` `Fragment` combination, or
an Anorm `SQL(...)` kept in a val and executed elsewhere is not classified.
A Slick `DBIO` built in one method and run in another carries its effect on the
method that builds it, not the one that runs it. Outbound calls are recognized
for Play WS, sttp and `Http().singleRequest`; an `Http().outgoingConnection`
piped through a stream, a Kafka `Producer.plainSink`, and an Akka `Actor` that
does the work are not followed, so a route that sends through them looks
read-only. Stripe and the other payment SDKs are recognized only when the
class is imported from a payment package; a wrapper of your own around them
is followed through the call graph if it is in the repo, and not otherwise.

**Imports.** A wildcard import (`import models._`) names no file, so a call is
resolved by the type the receiver was declared with — the class parameter, the
`def` parameter or the typed `val`. That resolves a call when exactly one
Scala type in the repo declares that method; two types with the same name and
method leave it unresolved, and the write behind it is not seen.

**Parsing.** `tree-sitter-scala` cannot read every construct: a `try`/`catch`
inside a single-line `if` (two files in `scala/scala`) and a few similar
one-liners come back as syntax errors. The file is still read for what parsed,
`parse_error` names the lines, and the run continues. `build.sbt` is parsed as
Scala and contributes nothing. 7,200 truncated and mangled variants of 800 real
files raised no exception.

ColdFusion has limits of its own, and they follow from ColdFusion's own
conventions.

**Web root.** Every `.cfm` is reported at its own path, because a ColdFusion
server serves any template under the web root. The scan does not know your web
root: paths are relative to the scanned root, so an app deployed from `www/`
shows `/www/...`, and a framework directory that ships inside the repo
(`wheels/`, `coldbox/system/`) is listed at its path even though a deployment
usually keeps it outside the web root. `Application.cfm` is not a URL -- it
runs inside every request -- and is not listed; a `.cfm` used purely as an
include fragment still is, because it is still reachable.

**What is not read at all.** REST mappings (`restInitApplication`, the
`restpath`/`httpmethod` attributes), `<cfthread>`, `cfexecute`, `.cfr` scripts
and scheduled tasks (they live in the server administrator, not in source)
contribute nothing. A custom tag is a call into another file and is followed --
`<cf_myTag>` is `customtags/myTag.cfm`, `<cfmodule name="myTag">` the same,
`<cfmodule template="x.cfm">` a template relative to the calling file, and
`<ui:button>` is `tags/button.cfm` after a
`<cfimport taglib="/tags" prefix="ui">`. Two limits remain: a tag directory
configured in `this.customtagpaths` or the server administrator is not known, so
only the conventional `customtags/` is resolved, and a tag whose prefix was
never imported is not a custom tag at all (`<o:p>` pasted out of Word is not
one).

**The tag scanner.** A tag header ends at the first `>` outside quotes, so a
bare `>` comparison inside a tag expression (`<cfif a > 5>`) ends the tag early
and the rest of that line is read as text; `GT` (as the CFML documentation
recommends) cannot hit this. An unterminated quote, `<cfscript>`, `<cfquery>` or
`<!--- --->` comment sets `parse_error` and the scan resumes at the next `<`, so
a broken tag does not hide the rest of the file. A file that starts with a
byte-order mark is read normally.

**Encoding.** A CFML file that is not valid UTF-8 is decoded as Windows-1252,
which is what a page authored on a Windows box usually is, so an accented
character in a literal (a file path, a table name, a message) survives instead
of becoming a replacement character. A file that is valid UTF-8 is never
re-read that way, and a file that is valid in neither is read with replacement
characters so one odd byte cannot lose the rest of the file.

**Entry points are conventions.** A remote method is
`/path/File.cfc?method=name`. A ColdBox action is `/{handler}/{action}`, and
`/{handler}` for `index`, under the framework's default `:handler/:action?`
route: an app whose `config/Router.cfc` removes that route or maps it under a
namespace has different URLs, and the custom routes declared in that router are
not read at all. An FW/1 action is `/index.cfm?action={section}.{item}`, the URL
the FW/1 documentation uses; `generateSES` pretty URLs (`/section/item`) are not
reported, a controller under a subsystem directory is skipped, and an action is
recognized by its `rc`-only signature. A ColdBox handler is recognized by its
`handlers/` location and an `extends` that ends in `EventHandler`: a handler CFC
that extends anything else, or nothing, produces **no routes at all** and its
actions are missing from the report rather than reported at a guessed path. The
same is true of `handlers/` or `controllers/` below the scanned root rather than
at it (a sample app under `test-harness/`, say).

**Auth.** `<cflogin>` counts as a gate only when the block it opens contains a
`<cflocation>`, `<cfabort>`, `<cfthrow>` or an `isUserLoggedIn()`/`getAuthUser()`
check; a `<cflogin>` block that only renders something is not authentication,
and neither is `isUserLoggedIn()` used to decide what to display. `getAuthUser()`
throws for a caller who is not logged in, so it is a gate -- but only where it
is not itself inside a branch that already asked whether the caller is logged
in. `if (isUserLoggedIn()) { who = getAuthUser(); }` -- with or without the
braces -- is a page anyone can fetch; `if (getAuthUser() != "") { ... }` is a
gated page, because the question is asked in the condition. A non-empty
`roles="..."` is a gate too.

A login check in `Application.cfc`'s `onRequestStart` (or `onRequest`), the
usual app-wide guard, is applied to what it covers, and the route's middleware
names the file it came from (`admin/Application.cfc::onRequestStart`). Coverage
follows ColdFusion's own rule: the `Application.cfc` closest to the requested
file is the one that runs, so a subdirectory's prelude replaces the one above it
rather than adding to it, and a prelude that does not check the caller gates
nothing even when the directory above it does. `onRequestStart` runs for every
request, so it gates pages and remote component methods alike; `onRequest`
wraps a template, so it gates pages only. Only a prelude that already counts as
a gate below is attributed -- one that asks `isUserLoggedIn()` to decide what to
render still does not.

Two guards are **not** attributed, on purpose, and a page that relies on one
is reported as not authenticated -- the safe direction, and a question rather
than a verdict:

- a guard in an included file (`<cfinclude template="_auth.cfm">`) is not
  applied to the page that includes it, although the included file's own code is
  read;
- the hand-written inverted guard is not read either, because only a guard
  inside `<cflogin>` counts:

  ```cfm
  <cfif NOT isUserLoggedIn()>
    <cflocation url="/login.cfm">
  </cfif>
  ```

  This shape is the most common way a login gate is written by hand, so treat a
  "not authenticated" note on such a page as the question it is, and check the
  page before acting on it.

**Effects.** A `<cfquery>` body gives its verb and first table, read from the
literal text of the statement. A body that interpolates variables is read the
same way, with each `#expression#` standing where its value goes, so
`SELECT id FROM orders WHERE id = #url.id#` is a read of `orders` and not an
unknown statement. A hole outside a `<cfqueryparam>` is the classic ColdFusion
injection risk, and the flow carries a reason saying so -- at `info` level, so
it does not turn a read into a write:

> builds SQL on orders by interpolating #variables# without `<cfqueryparam>`;
> verify it cannot be injected

A hole inside a `<cfqueryparam>` is bound and is not reported, `##` is CFML's
literal `#` and is not a hole, and a hole holding a call with no arguments
(`#now()#`, `#createUUID()#`) is a value the code computes rather than a
variable a caller can reach. A statement whose verb and table are both invisible
(`<cfquery>#variables.sql#</cfquery>`, or `queryExecute()` given a variable
instead of a literal) is reported as an unclassified database effect and never
as read-only. `<cfquery dbtype="query">` is a query of queries, not a database
access. A `<cfstoredproc>` is a low-risk write to review, because the procedure
body is not in the repo. `<cfhttp>` with no `method` is a `GET`, which is
ColdFusion's default. `<cfquery>` text inside an HTML or CFML comment is not
read.

**Tags and CFScript.** Both dialects are read. In a `<cfscript>` block or a
script-syntax component, `queryExecute()`, `cffile()` and `cfhttp()` are the
same effects as their tag forms, the `file*()` functions (`fileWrite`,
`fileRead`, `fileDelete`, `fileMove`, `fileCopy`, `fileRename`, `fileUpload`)
are file effects, and `new http(...)` is an HTTP request reported where it is
sent -- `req.send()`, or `new http(...).send()` inline -- carrying the `method`
and `url` the object was built with. A `new http()` that is never sent is not
reported as a call. The method and URL are only read when they are literals at
the construction site: `req.setUrl(...)`/`req.setMethod(...)` called afterwards
are not followed, so such a request is reported with an unknown method, which is
a low-risk call to review and never a read.

**Calls.** `createObject("component", ...)`, `new path.To.Cfc()`,
`getInstance()`, `<cfobject>`, `<cfinvoke>`, `<cfinclude>`, `<cfmodule>` and
custom tags are followed when the component path or template names a file in
the repo, and a variable holding one of those keeps its component path for the
rest of the function. A call
through a component the scan cannot see (`application.orderService.refund()`, a
WireBox id resolved at runtime, `arguments.svc.save()`) is recorded but not
followed, so a write behind it is not seen. `<cfinclude>` with a dynamic
template (`template="#variables.page#.cfm"`) is not followed.

Ruby has limits of its own. A route's handler is the controller constant the
route names, and the analyzer finds it by constant path rather than by file
path, so a controller under any directory resolves. It does not follow a
`concern`, an included module or a parent controller: an action defined in one
of those is reported as an unresolved handler with its `file:line` instead of
being guessed, and `before_action` filters declared in `ApplicationController`
are invisible from a subclass, so a route can be flagged "no authentication
detected" when its parent applies the filter -- check that note against the
parent before acting on it. `devise_for`, `mount`, `redirect` routes and
`concern`/`concerns` route declarations, `with_options` blocks and route files
loaded with `draw :admin` produce no entry point, and
`shallow: true` nested resources keep their full nested path. A route with
`format: true` is shown without its extension. As in Rails, a
route verb straight inside `resources :orders` is at `/orders/:order_id/...`,
and `on: :member` or `on: :collection` changes that. A strong-params helper
method's inputs are recorded on the helper, not merged into the action that calls it. An
ActiveRecord write on an instance variable (`@order.update!`) is reported as a
database write without a table name, because Ruby gives the analyzer no type
for the variable; only a constant receiver (`Order.find`) names its table.
Side effects inside a `before_action` filter are not traced into the actions it
wraps. A login filter with `if:` or `unless:` doesn't count as
protection, because it may not run. `resource :person` finds `PeopleController`
with Rails' default inflections, not with ones the app adds. As everywhere else, "read-only" means no write was
found. A route whose handler cannot be resolved is never read-only: it is rated
as a write whose risk is unverified.

Perl has limits of its own. A route is only reported where the framework
names it, so a PSGI/Plack application (`$app = sub { my $env = shift }`,
`builder { mount '/x' => $app }`, which is how LedgerSMB is built) produces no
entry points at all, and neither does a Dancer2 route declared inside a `sub`,
a route whose table variable was never assigned from `->routes` and which has no
`->to(...)` target, or `->to(controller => 'orders', action => 'create')` in its
hash form. A route table built in a helper is followed as long as the helper
takes `$self->routes` into a variable or ends the route in `->to(...)`. Those files
are still parsed, so their side effects are counted; what is missing is the
route, and with it the flow. A `.pm` that merely `use`s CGI to parse parameters
is reported as a CGI route at its own path, which for a library module is
wrong. A CGI script's path is its path in the repository, not the URL a web
server maps it to, and it becomes a `POST` as soon as it reads form data, so a
script that only ever answers GETs through `param` is over-reported. A Catalyst
`:Args` with no count takes any number of segments and is reported with none.

A Perl handle is classified from what it was assigned: `my $dbh =
DBI->connect(...)` makes `$dbh->do(...)` a database call. A handle that arrives
as a parameter, sits in a package global (`our $dbh`) or comes back from a
factory (`$self->dbh`) is a call the analyzer records but cannot classify, so
the write it performs is missing, and a flow that only writes that way is
reported read-only. `$sth->execute` is a database call of unknown operation
when the `prepare` that would have named its SQL is in another sub. A method
dispatched through a variable (`$obj->refund($id)`) is not followed,
`$self->method` resolves only inside the same package, and a shell-out
(`system("rm ...")`, backticks) is not a file effect. DBIx::Class writes name
their result class only when the chain shows `->model(...)` or
`->resultset(...)`; a row handed back by a helper carries no type. `open` with
its mode in a variable is not classified as a write.

Two shapes are worth knowing about because they look covered and are not. A
Catalyst action that stashes a row and then acts on the stash -- the most common
way Catalyst deletes anything, `$c->stash(row =>
$c->model('DB::Row')->find($id));` followed by `$c->stash->{row}->delete` -- is
reported read-only: the row is a stash value with no type, so the `find` is a
read the analyzer can name and the `delete` on it is a call it cannot. A Dancer2
route given as a code reference (`get '/x' => \&handler`) produces no entry point
at all; only the `sub { ... }` form is read.

A file that does not parse is reported with `parse_error` and the run
continues. Across the public repositories tested that is 0-3% of files, nearly
all of them template skeletons carrying `[% %]` placeholders in a `.pm`. Perl
test files under `t/` are analyzed like any other Perl, because the walker only
knows the `tests`/`test`/`spec` directory names; pass `--exclude 't/**'` on a
CPAN-style repository. As everywhere else, "read-only" means no write was
found.

PHP is stricter than the paragraphs above: a flow is read-only only when every
call in the traced code was followed or recognised. A missing or dynamic handler, a call on
a value of unknown type, an unknown library, an `include`, or a file with a
syntax error makes the flow a low-risk write, with a reason naming the call and
its line. Expect more "verify" flows than in other languages, not fewer.

- Includes aren't followed yet, so a page that includes anything but Composer's
  autoloader is at least a low-risk write. The page's own code is still read.
- A page's path is its path in the repository, not the URL a web server maps it
  to. Only a file whose top-level code reads `$_GET`, `$_POST`, `$_REQUEST` or
  `filter_input()` is a page, and Blade templates never are.
- Not reported as entry points: `Route::view`, `redirect`, `fallback` and
  `singleton`, `Auth::routes()`, Artisan commands written as closures, and
  Symfony console commands and any route or prefix set in YAML, XML or PHP
  config.
- `Route::resource` lists `update` once, as `PUT`.
- The bodies of middleware, event listeners, model observers, form requests and
  mailables aren't traced into the flow.
- Names in Laravel validation rules or `$request->only([...])` aren't listed as
  inputs, and neither is input read inside a helper function.
- A class or function declared twice in the repository is unresolved, unless
  the calling file declares it itself.
- PostgreSQL's `pg_*` and other extension functions the analyzer doesn't know
  are unresolved calls, not `db` effects.
- CodeIgniter, CakePHP and WordPress aren't recognised yet.
VB.NET is read with a built-in scanner rather than a full compiler, so it has
limits of its own.

**Routes.** MVC and Web API actions are reported only where an HTTP method
attribute (`<HttpGet>`, `<HttpPost>`, `<HttpPut>`, `<HttpDelete>`,
`<HttpPatch>`, `<HttpHead>`, `<HttpOptions>`, `<AcceptVerbs>`) or
`<Route>`/`<RoutePrefix>` names them. Conventional route tables
(`RouteConfig.RegisterRoutes`, `MapRoute`) are not read, so an action that
relies only on a conventional `{controller}/{action}` mapping produces no
entry point. Class and method route templates can use `[controller]` and
`[action]`; route constraints and optional/catch-all markers (`{id:int}`,
`{id?}`, `{*path}`) are normalized to `{id}`/`{path}`. Areas, custom route
constraints, route names and endpoint routing in `Program.vb`/`Startup.vb` are
not expanded beyond the attributes. WebForms routes come only from
`.aspx.vb` code-behind files containing `Page_Load` or a `Handles` event
handler; inline `.aspx` markup, master pages, handlers wired by naming
convention without `Handles`, and pages whose code-behind lives elsewhere are
not matched. A `Page_Load`/page-lifecycle handler is reported at the `.aspx`
path as `GET`, and another `Handles` handler is reported there as `POST`.

**Auth.** `<Authorize>` on a class or method and `<AllowAnonymous>` on a method
are recognized; a method-level `<AllowAnonymous>` suppresses class/method
`<Authorize>` markers. The scanner looks for the nearest `Web.config` with an
explicit `<system.web><authorization>` rule for anonymous users (`users="?"`
or `users="*"` in a `deny`/`allow` element); the first matching rule decides,
and a closer config with an explicit rule overrides one farther up, mirroring
ASP.NET's config precedence. `<location path="...">` wrappers, role/user
specific rules (`roles`, `users` other than `?`/`*`), `<authentication>`
forms login redirects and custom authorization filters are not modeled, so a
route reported without a marker may still be gated by one of those. User
identity checks such as `User.Identity.IsAuthenticated` are recorded as an auth
read in the flow.

**Effects.** Receiver types are tracked from class fields, method-local `Dim`
declarations, `New Type(...)` initializers and method parameters, including
across files when exactly one VB.NET class declares the called method. Calls
on untyped receivers, interfaces, late-bound `Object` values, dependency
injection containers or reflection are recorded but not classified as effects.
ADO.NET SQL is read from a constructor/`CommandText` literal or a string
variable assigned a literal in the same method; SQL built by runtime string
concatenation or stored-procedure `CommandType` is classified by the execution
method alone (or from the literal fragments that are visible), not executed or
inspected. Entity Framework effects are recognized by method name (`SaveChanges`,
`ExecuteSql*`, `SqlQuery`/`FromSql*`, `DbSet` `Add`/`Update`/`Remove`/query
terminals), so a custom non-EF class with the same method name can be
over-reported. Typed `TableAdapter.Update`/`Fill` and `DataAdapter.Fill`/
`Update` similarly depend on conventional method and type names.
`HttpWebRequest` methods and URLs come from literal assignments to
`Method`/`RequestUri` (and `WebRequest.Create` literals); values built at
runtime are left as unknown or the default `GET`. `WebClient` and
`HttpClient` effects are recognized by method name, `SmtpClient.Send` is an
email effect, `File.*`/`My.Computer.FileSystem.*` calls are file effects, and
`MessageQueue.Send`/`Receive` are queue effects. Constructor field
initializers that perform I/O are not scanned as method effects.

**Parsing.** The scanner reads comments, strings (including doubled quotes and
interpolated strings), line continuations, attributes, class/module blocks,
methods, local declarations and common control flow. It is not a complete
VB.NET compiler: XML literals, `#If` conditional compilation beyond skipping
the directive line, complex generics, iterator/lambda bodies, properties with
accessors and partial-class merging are not analyzed in full. A file with an
unterminated string or missing `End Sub`/`End Class` is marked with
`parse_error` while the functions already read are kept. VB.NET files that are
not valid UTF-8 are decoded as Windows-1252, like CFML.

VB6 and VBA are read from exported source: `.bas`, `.cls` and `.frm` files,
including Access forms and reports saved with `SaveAsText`, and saved Access
queries (`.bas`, `.qdef`, `.qry` or `queries/*.sql`, see below). Code inside an
`.xlsm`, `.accdb` or `.docm` has to be exported first (in the VBA editor:
File > Export File). Files of other languages that use the same extensions,
such as Apex or LaTeX classes and other BASICs, are skipped. Nothing is run and
no parser package is needed.

**Entry points.** Event handlers of forms, controls, workbooks, sheets and
`WithEvents` variables, and procedures named in `OnAction` or `OnKey`, are
`message_handler`; public macros without required parameters, `Sub Main`, and
public procedures nothing in the project calls are `cli_command`;
`Application.OnTime` gives a `scheduled_job`. `generate` does not turn them into
tools. An entry point without any effect is counted in the scan notes, not
listed, and so is code with an effect that no entry point leads to.

**What can't be seen is never read-only.** A call to a procedure or object that
isn't in the project, `CallByName`, `Eval`, a DLL function that isn't known to be
harmless, a saved Access query that isn't in the repository and code that can't
be parsed are reported as effects to review. A call goes to the same module first, then to a public
procedure. If a repository holds several projects, the nearest module of that
name is meant; with two equally near ones the call stays unresolved and both are
followed.

**Effects.** ADO and DAO (SQL, recordsets, saved queries, table and query
definitions), Access `DoCmd`, files (`Open`, `Kill`, `FileSystemObject`), the
registry, workbook and document contents, `MSXML2`/`WinHttp` requests, Outlook
and CDO mail, `Shell` and DLL calls. SQL is followed through variables, branches,
loops, jumps and procedures that change it; the worst text it can be decides.
A field that is assigned (`rs!Total = 1`) counts as a write even without `Update`,
because ADO saves it when the record changes. Connection strings, passwords and
the path of a URL are not put in the report.

**Saved Access queries.** `DoCmd.OpenQuery "Clear orders"` gives only a name. If
the query is in the repository, it is shown as a step of its own with the tables
it reads or changes. Two formats are read: what `SaveAsText` writes (`.bas`,
`.qdef`, `.qry`), and plain SQL in a folder `queries` that has VBA code next to
it, as current versions of the
[Version Control Add-in](https://github.com/joyfullservice/msaccess-vcs-addin)
write it. If a query is there in both, the first one is read. A `.sql` file with
T-SQL or PL/SQL is read as that language, unless the add-in's `.json` file next to
it says that it is a query; a file that creates a procedure always is. Names
ignore case, and a query of the same database (the folder that `queries` is in)
comes first.
Queries and public VBA functions that a query uses are followed too. The result of
running one (`OpenQuery`, `Execute`) stays "unknown", or gets worse, when the file isn't enough to tell: code sets the
query's SQL to something else or loads another query under its name, it runs a
stored procedure on a server or a function that isn't in the repository, the call
goes through ADO, it can go to another database (`OpenDatabase`, or a second
Access), or the only query of that name belongs to another database in the
repository. If the code opens other databases anywhere, a query counts as its own
only where the procedure itself shows it, as in `Set db = CurrentDb`.

The file can be older than the query in the real database; that can't be seen. An
import tool in the project that loads objects of any type from text files
(`LoadFromText` without `acQuery` itself as the type) is taken to load these same
files.

**Not followed.** User controls (`.ctl`), project files (`.vbp`), the contents of
macros, forms bound to a table or query, printing, and events that start
because code sets a control or a cell. Formatting, protecting or closing a
document without saving it isn't counted. Some things look harmless and are not
reported when the object or module they belong to isn't in the project: setting or
reading a property (`x.Status = 5`, `n = x.NextNumber`), a function without
brackets (`n = NextNumber` looks like a variable), and in a UserForm or an Access
form, whose files don't list the controls, a method that controls have too
(`Store.Clear`). Other methods of third-party controls are reported as unresolved.

Delphi and Free Pascal/Lazarus are read from units and programs (`.pas`, `.pp`,
`.dpr`, `.lpr`) and form files (`.dfm`, `.lfm`, `.fmx`), as text or in the binary
format. Nothing is compiled or run and no parser package is needed. Code on both
sides of an `{$IFDEF}` is read. Form files can be up to 20 MB, because they hold
the pictures on the form. Puppet manifests (`.pp`) and Oracle forms (`.fmx`) are
skipped.

**Entry points.** The form file decides: a property whose value names a method of
the form's class or of a parent class is an event, and that method is a
`message_handler`. So are methods that code sets as an event
(`Button1.OnClick := Save`) and `message` methods. The name `Button1Click` or a
`Sender` parameter alone means nothing. Inherited forms and frames use the
components and events of their parent's form file. If a control has an `Action`
and an `OnClick`, both are followed. A program (`.dpr`, `.lpr`) is a
`cli_command`: its main block and the `initialization` of the units it uses, not
what the user does later. WebBroker actions are `http_route`, from the form file
and from code (`PathInfo`, `MethodType`, `OnAction`, `Producer`); one without a
single clear method isn't offered as a runnable tool. DataSnap methods and RAD
Server resources are read too, see below. `generate` doesn't turn
handlers into tools. The caption of a button is shown next to its handler as a
label; it has no influence on the risk. One that looks like a password, a connection
string or a URL is left out. An entry point without any effect is
counted in the scan notes, not listed, and so is code with an effect that no
entry point leads to.

**Effects.** SQL comes from the form file, `SQL.Text`, `SQL.Add`, `CommandText` or
the call itself (`ExecSQL('...')`), in BDE, ADO, FireDAC, dbExpress, InterBase,
Zeos, UniDAC and similar libraries. It is followed through variables, branches,
loops, `with` blocks, parameters and other routines; the worst text it can be
decides. On a dataset, `Edit`, `Append`, `Insert`, `Post`, `ApplyUpdates` and an
assigned field are writes and `Delete` is a high-risk write; `List.Delete(0)` on a
list is not. The object's type decides, not the name of the method. Events that a
call leads to (`AfterPost`, `OnShow`, a constructor, a thread's `Execute`) are
followed. Also: `TIdHTTP`, `TNetHTTPClient`, `THTTPSend` and `TRESTRequest` by
method, `TIdSMTP`, FTP, sockets, files, INI files, the registry, programs that are
started and DLL functions.

**DataSnap.** The public and published methods of a class that an `OnGetClass`
handler names, that code registers, or that comes from `TDSServerModule`, are
`http_route` when the project has an HTTP transport nearby, otherwise
`message_handler`. The URL is `/datasnap/rest/Class/Method/{parameters}`, with the
`DSContext` and `RESTContext` of the component if it sets them. A GET runs the method of
that name. A POST, PUT or DELETE to `/Order` runs `updateOrder`, `acceptOrder` or
`cancelOrder`, so `cancelOrder(Id)` is listed twice: DataSnap also runs it on a GET. A
method with an object as parameter, such as a stream or JSON, needs a POST with its name
in quotes (`%22Save%22`). An `OnUserAuthenticate` handler counts as a login check, but not if it
accepts everyone (`valid := True`, as the wizard writes it): a scan note names it. If two
transports give the same URL and one has no check, the route has none, and neither if the same server has an open TCP port. A `TDataSetProvider` on a
server module lets a client save changes without any code and is listed as a write.
A dataset in memory (`TFDMemTable`) is scratch paper in a program for one user, but
when a route changes one of another module, all clients see it: that is a write too, also
in WebBroker.

**RAD Server.** The path comes from `[ResourceName]` and `[ResourceSuffix]`, the
method from the start of the name (`GetItem`, `PostTask`) or from `[EndpointMethod]`. A
`TEMSDataSetResource` or `TEMSFileResource` has no code: each of its `AllowedActions`
is a route of its own, and `Post`, `Put` and `Delete` are writes. A path that the attributes
don't tell is shown as not known. Who may call a resource is in `emsserver.ini`, which is
not read, so check access control there.

**What can't be seen is reported for review.** SQL that can't be followed, a macro in
SQL (`&Where`, `!Filter`), a stored procedure, a function in a query that isn't a
common built-in one (`audit.log(id)` is the application's own) or a `dbo.` function of SQL Server, a call to something that isn't in the project, an
`{$I file}`, `asm` and code that can't be parsed are reported as effects to review.
As in the other languages, SQL that starts as a `SELECT` is a read when only the
text joined after it isn't known (`'SELECT * FROM t WHERE ' + Filter`). If several
units or classes have the same name and nothing says which one is meant, all of them
are followed.

**Not followed.** DataSnap classes that are only chosen when the server runs (counted in
the notes), SOAP and COM servers, RAD Server's attributes set in code, C++Builder code (its form files
are counted in the notes), the content of `{$I}` files, printing, and controls that change
data without any code, such as `TDBNavigator` (counted too). Connection strings,
passwords and the path of a URL are not put in the report. Some things look
harmless and are not reported when what they belong to isn't in the project:
reading a property (`x.Status`), a function without brackets whose name
doesn't say that it acts (`n := NextNumber` looks like a variable), and freeing an
object through a `TObject` when nothing shows what it really is.

Classic ASP analysis scans `<% ... %>` VBScript blocks with a dependency-free
tokenizer; `<script runat="server">` blocks and JScript pages are not parsed.
Variable values are tracked within one routine only, so SQL or URLs assembled
outside the enclosing routine are recorded as unknown-target database or HTTP
effects.

## Extending it

Language analyzers implement a two-member protocol
(`analysis/analyzers/base.py`: `languages` and `analyze(source, text) -> FileResult`);
side-effect rules are plain functions in each analyzer
(`classify_call` / `classify_js_call` / `classify_ruby_call` / `classify_perl_call`); risk rules live in
`analysis/risk/rules.py`.
See [CONTRIBUTING.md](../CONTRIBUTING.md) and
[good-first-issues.md](good-first-issues.md).

### Go static analysis

Install Go parsing support with `pip install "legacy2mcp[analyze]"`. Route discovery covers common Gin HTTP verbs, nested `Group` prefixes, middleware registered with `Use` and route arguments, and standard `net/http` `Handle`/`HandleFunc` registrations. Only literal route patterns are followed; method-prefixed ServeMux patterns are split into method and path, and Gin `:name` path segments are normalized to `{name}`.

Cobra discovery covers statically visible `cobra.Command` definitions and their `Run`/`RunE` handlers, including named functions and method-value handlers when the local receiver type and method target can be resolved unambiguously.

Selected database, payment, outbound HTTP and authentication-related operations are recorded as side effects. Typed receiver method calls resolve when local declarations, parameters or imports establish a type and the repository lookup identifies one unambiguous target.

Initial support covers standard `net/http`, Gin and Cobra; Echo, Chi, Gorilla Mux and gRPC are not supported. Dynamic registration and ambiguous dispatch are not resolved. Tree-sitter parses the source without invoking the Go toolchain or compiling or executing scanned code.
