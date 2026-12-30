# Configuration

Hand-written `config.yaml` examples for each adapter, and every config key. `legacy2mcp init` and `legacy2mcp generate` write these files for you; see [cli.md](cli.md).

**Each adapter has its own page now**, with its setup guide, every config key and its security notes together: see [docs/adapters/](adapters/README.md). This page keeps the settings shared by every adapter (the [configuration reference](#configuration-reference), [HTTP transport](#http-transport) and [authorization](#authorization)); the per-adapter headings below are kept so old links still land somewhere useful.

## Point it at your own WSDL

Moved to [SOAP / WSDL](adapters/soap.md#point-it-at-your-own-wsdl).

## Point it at your own database

Moved to [Databases (SQL)](adapters/db.md#point-it-at-your-own-database).

## Point it at Apache Cassandra or ScyllaDB

Moved to [Apache Cassandra / ScyllaDB](adapters/cassandra.md#point-it-at-apache-cassandra-or-scylladb).

## Point it at your own REST API

Moved to [REST APIs](adapters/rest.md#point-it-at-your-own-rest-api).

## Point it at a RabbitMQ queue

Moved to [Message queues (RabbitMQ, IBM MQ, Kafka, SQS, MSMQ)](adapters/queue.md#point-it-at-a-rabbitmq-queue).

## Point it at a JMS queue or topic

Moved to [JMS](adapters/jms.md#point-it-at-a-jms-queue-or-topic).

## Point it at an IBM MQ queue

Moved to [Message queues (RabbitMQ, IBM MQ, Kafka, SQS, MSMQ)](adapters/queue.md#point-it-at-an-ibm-mq-queue).

## Point it at a Kafka topic

Moved to [Message queues (RabbitMQ, IBM MQ, Kafka, SQS, MSMQ)](adapters/queue.md#point-it-at-a-kafka-topic).

## Point it at an Amazon SQS queue

Moved to [Message queues (RabbitMQ, IBM MQ, Kafka, SQS, MSMQ)](adapters/queue.md#point-it-at-an-amazon-sqs-queue).

## Point it at a Microsoft Message Queuing (MSMQ) queue

Moved to [Message queues (RabbitMQ, IBM MQ, Kafka, SQS, MSMQ)](adapters/queue.md#point-it-at-a-microsoft-message-queuing-msmq-queue).

## Point it at a Redis key space

Moved to [Redis](adapters/redis.md#point-it-at-a-redis-key-space).

## Decode captured ISO 8583 messages

Moved to [ISO 8583](adapters/iso8583.md#decode-captured-iso-8583-messages).

## Point it at a MongoDB database

Moved to [MongoDB](adapters/mongodb.md#point-it-at-a-mongodb-database).

## Look people and groups up in LDAP or Active Directory

Moved to [LDAP / Active Directory](adapters/ldap.md#look-people-and-groups-up-in-ldap-or-active-directory).

## Point it at MQTT telemetry

Moved to [MQTT](adapters/mqtt.md#point-it-at-mqtt-telemetry).

## Point it at OPC UA variables

Moved to [OPC UA](adapters/opcua.md#point-it-at-opc-ua-variables).

## Read SWIFT MT files

Moved to [SWIFT MT](adapters/swift_mt.md#read-swift-mt-files).

## Point it at SFTP or FTP file drops

Moved to [SFTP / FTP file drops](adapters/file_drop.md#point-it-at-sftp-or-ftp-file-drops).

## Point it at a gRPC service

Moved to [gRPC](adapters/grpc.md#point-it-at-a-grpc-service).

## Point it at an ONC RPC (Sun RPC) service

Moved to [ONC RPC (Sun RPC)](adapters/oncrpc.md#point-it-at-an-onc-rpc-sun-rpc-service).

## Point it at a GraphQL API

Moved to [GraphQL](adapters/graphql.md#point-it-at-a-graphql-api).

## Search an Elasticsearch or OpenSearch index

Moved to [Elasticsearch / OpenSearch](adapters/elasticsearch.md#search-an-elasticsearch-or-opensearch-index).

## Java RMI

Moved to [Java RMI](adapters/rmi.md#java-rmi).

## SAP RFC / BAPI

Moved to [SAP RFC / BAPI](adapters/sap_rfc.md#sap-rfc--bapi).

## Query an HL7 v2 (MLLP) endpoint

Moved to [HL7 v2 (MLLP)](adapters/hl7.md#query-an-hl7-v2-mllp-endpoint).

## Configuration reference

| Key | Default | Meaning |
|---|---|---|
| `server.name` | `legacy2mcp` | MCP server name reported to clients |
| `server.transport` | `stdio` | `stdio`, or `http` for Streamable HTTP (see [HTTP transport](#http-transport)) |
| `server.host` | `127.0.0.1` | `http` only: the address to listen on; any non-loopback address needs `server.token_env` or `authorization.roles` |
| `server.port` | `8000` | `http` only |
| `server.path` | `/mcp` | `http` only: the MCP endpoint's path |
| `server.token_env` | — | `http` only: the environment variable holding the bearer token callers must send |
| `adapters[].id` | — | prefix for this adapter's tool names |
| `adapters[].type` | — | `soap`, `db`, `rest`, `queue` (RabbitMQ, IBM MQ, Kafka or SQS), `jms`, `graphql`, `sap_rfc`, `rmi`, `elasticsearch`, `redis`, `cassandra`, `edi`, `mongodb`, `ldap`, `mqtt`, `hl7`, `swift_mt`, `grpc`, `iso8583`, `file_drop`, or `google_sheets` |
| `adapters[].authorization` | unset | allow/deny tool patterns and per-role patterns (see [Authorization](#authorization)) |
| `authorization` | unset | caller roles (see [Authorization](#authorization)) |

**SOAP adapter config:** see [SOAP / WSDL](adapters/soap.md#config-keys).

**DB adapter config:** see [Databases (SQL)](adapters/db.md#config-keys).

**Elasticsearch/OpenSearch adapter config:** see [Elasticsearch / OpenSearch](adapters/elasticsearch.md#config-keys).

**Cassandra adapter config:** see [Apache Cassandra / ScyllaDB](adapters/cassandra.md#config-keys).

**REST adapter config:** see [REST APIs](adapters/rest.md#config-keys).

**Queue adapter config:** see [Message queues (RabbitMQ, IBM MQ, Kafka, SQS, MSMQ)](adapters/queue.md#config-keys).

**JMS adapter config:** see [JMS](adapters/jms.md#config-keys).

**MQTT adapter config:** see [MQTT](adapters/mqtt.md#config-keys).

**GraphQL adapter config:** see [GraphQL](adapters/graphql.md#config-keys).

**Java RMI adapter config:** See [Java RMI](adapters/rmi.md#java-rmi).

**SAP RFC adapter config:** see [SAP RFC / BAPI](adapters/sap_rfc.md#config-keys).

**MongoDB adapter config:** see [MongoDB](adapters/mongodb.md#config-keys).

**gRPC adapter config:** see [gRPC](adapters/grpc.md#config-keys).

**EDI adapter config:** see [EDI (X12 / EDIFACT)](adapters/edi.md#config-keys).

**SWIFT MT adapter config:** see [SWIFT MT](adapters/swift_mt.md#config-keys).

**File drop adapter config:** see [SFTP / FTP file drops](adapters/file_drop.md#config-keys).

**Google Sheets adapter config:** see [Google Sheets](adapters/google_sheets.md#config-keys).

**Security config:**

| Key | Default | Meaning |
|---|---|---|
| `security.audit.enabled` | `true` | write the audit log |
| `security.audit.path` | `./legacy2mcp-audit.log` | audit log location |

## HTTP transport

`legacy2mcp run` speaks MCP over stdio by default, the transport a client
uses when it launches the server itself. For a client that connects over
HTTP instead (a hosted agent, or anything that can't start a subprocess),
set `server.transport: http`:

```yaml
server:
  name: orders
  transport: http
  port: 8765
  token_env: LEGACY2MCP_HTTP_TOKEN # optional on localhost, required beyond it
```

```bash
export LEGACY2MCP_HTTP_TOKEN="$(openssl rand -hex 32)"
legacy2mcp run --config config.yaml   # Serving MCP over HTTP at http://127.0.0.1:8765/mcp
```

The server speaks the MCP SDK's Streamable HTTP transport at
`http://<host>:<port><path>`, with the same tools, validation, audit log
and writes-off defaults as over stdio. A client sends
`Authorization: Bearer <token>` on every request; without it, or with
another token, the answer is `401`. See
[docs/security.md](security.md#the-http-transport) for what is checked.

## Authorization

Two optional blocks narrow what callers can do and record who they are.
Without them, every discovered tool is served and `server.token_env` works
as described above.

```yaml
server:
  transport: http
authorization:
  stdio_role: operator              # over stdio, the role is this
  roles:                            # over HTTP, the role is whose token the request carries
    reader:   {token_env: L2M_READER_TOKEN}
    operator: {token_env: L2M_OPERATOR_TOKEN}
adapters:
  - id: orders
    type: db
    config: {...}
    authorization:                  # sibling of config, so it works for every adapter type
      allowed_tool_patterns: ["select_*", "query_*"]
      denied_tool_patterns: ["query_internal_*"]
      roles:                        # once set, a role not listed here gets none of these tools
        reader:   ["select_*"]
        operator: ["select_*", "query_*"]
```

**Tool patterns.** `allowed_tool_patterns` and `denied_tool_patterns` are
case-sensitive globs (`*`, `?`, `[...]`) over the adapter's tool names,
written without the `<adapter_id>_` prefix: `select_*` matches
`orders_select_customers`. A tool is served only if it matches an allowed
pattern (when the list is set; an empty list allows nothing) and no denied
pattern. Deny wins. The patterns apply to what the adapter discovered, so
`allow_write_operations`, `include_operations` / `exclude_operations`,
the DB/REST/SAP `write` flags and a queue's `direction` / `peek` stay the
ceiling: `["*"]` never brings back a write the adapter hid, such as a
queue's `publish_*` tool while writes are off (or `put_*` on IBM MQ). A hidden
tool is left out of `tools/list` and
`describe_capabilities`, and calling it answers `Unknown tool`, the same as
a tool that doesn't exist. A pattern that matches no discovered tool logs a
warning at startup.

**Per-role patterns.** An adapter's `authorization.roles` maps a role to
the patterns that role may use, in the same glob form. They narrow what
the allow/deny patterns left, per caller and on every request: a caller
sees only the tools that match one of its role's patterns, in `tools/list`
and in `describe_capabilities`, and calling any other tool of that adapter
answers `Unknown tool`. Once an adapter has a `roles` map, a role it
doesn't list gets none of its tools, and so does a caller with no role:
a stdio caller when `stdio_role` is unset, and an HTTP caller that sent
`server.token_env`'s token. An empty map (`roles: {}`) serves the adapter
to nobody. Adapters without a `roles` map serve every caller, as before.
A role pattern that matches none of the adapter's tools, a role that is
neither in `authorization.roles` nor `stdio_role`, and an empty map each
log a warning at startup, so a typo shows. `describe_capabilities` itself
is never filtered.

**Roles.** Each role's bearer token is read from its own environment
variable. Over HTTP a request must carry one of the role tokens or
`server.token_env`'s token, compared in constant time against all of them.
Two entries sharing a token, or a role whose variable is unset, stop `run`
at startup. When `roles` is set, `stdio_role` must name one of them. The
role goes into every audit line as `identity`: `"stdio:operator"`,
`"http:reader"`, or `"http:server.token_env"` for a caller that sent
`server.token_env`'s token. A caller with no role is logged as
`"unknown"`, as before. Role names use letters, digits, `_` and `-`.

| Key | Default | Meaning |
|---|---|---|
| `authorization.stdio_role` | — | the role of stdio callers, recorded in the audit log and matched against adapters' `roles` |
| `authorization.roles.<name>.token_env` | — | `http` only: the environment variable holding that role's bearer token |
| `adapters[].authorization.allowed_tool_patterns` | unset (all) | globs a tool must match to be served |
| `adapters[].authorization.denied_tool_patterns` | `[]` | globs that hide a tool; deny wins |
| `adapters[].authorization.roles.<role>` | unset (every caller) | globs a caller with that role must match; once `roles` is set, an unlisted role gets none of the adapter's tools |
