"""
Configuration schema for legacy2mcp.

Config is a single YAML file. Anything secret (passwords, API keys,
connection strings) is referenced by *_env fields and read from the
process environment at startup -- never written into the YAML
directly. This keeps config files safe to commit to a repo alongside
the app.

v0.1 implements the "soap" adapter type. v0.2 adds "db" (Postgres /
SQL Server / Oracle, table allowlist + named parameterized queries
only -- no arbitrary SQL from the LLM, ever). "queue" (RabbitMQ, IBM MQ
through pymqi, Kafka through confluent-kafka, or Amazon SQS through boto3)
publishes to and reads the queues or topics listed in config.
"""

from __future__ import annotations

import codecs
import ipaddress
import json
import os
import re
import ssl
import unicodedata
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import (
    BaseModel,
    Field,
    PrivateAttr,
    ValidationError,
    field_validator,
    model_validator,
)

from legacy2mcp.adapters.cassandra.settings import (
    CassandraAdapterSettings,
    CassandraTableSettings,
)
from legacy2mcp.adapters.db.settings import (
    PROCEDURE_NAME_PATTERN,
    DbAdapterSettings,
    DbProcedureSettings,
    DbQueryParamSettings,
    DbQuerySettings,
    DbTableSettings,
)
from legacy2mcp.adapters.edi.settings import (
    EdiAdapterSettings,
    EdiFolderSettings,
)
from legacy2mcp.adapters.elasticsearch.settings import (
    ElasticsearchAdapterSettings,
    SearchIndexSettings,
)
from legacy2mcp.adapters.file_drop.settings import (
    ISO8583_DEFAULT_SENSITIVE_FIELDS,
    FileDropAdapterSettings,
    FileDropColumnSettings,
    FileDropSettings,
)
from legacy2mcp.adapters.google_sheets.settings import (
    GoogleSheetsAdapterSettings,
    GoogleSpreadsheetSettings,
)
from legacy2mcp.adapters.graphql.settings import (
    GraphQLAdapterSettings,
    GraphQLOperationSettings,
)
from legacy2mcp.adapters.grpc.settings import (
    _DNS_LABEL,
    _GRPC_MAX_RESPONSE_BYTES,
    _GRPC_METHOD_NAME,
    _GRPC_SERVICE_NAME,
    _GRPC_TARGET,
    GrpcAdapterSettings,
    GrpcOperationSettings,
    _valid_grpc_host,
)
from legacy2mcp.adapters.hl7.settings import (
    _HL7_FIELD_NUMBER,
    _HL7_NAME,
    _HL7_SEPARATORS,
    _HL7_SITE_SEGMENT,
    _HL7_STANDARD_SEGMENTS,
    HL7_SSN_FIELDS,
    Hl7AdapterSettings,
    Hl7QueryParamSettings,
    Hl7QuerySettings,
    _hl7_fixed_value,
    hl7_unsafe_character,
    is_hl7_segment_name,
)
from legacy2mcp.adapters.iso8583.settings import (
    _ISO8583_FIELD_ID_RE,
    _ISO8583_SPEC_NAME_RE,
    Iso8583AdapterSettings,
    Iso8583SpecSettings,
)
from legacy2mcp.adapters.jms.settings import (
    JmsAdapterSettings,
    JmsDestinationSettings,
    JmsFieldSettings,
)
from legacy2mcp.adapters.ldap.settings import (
    _LDAP_ATTRIBUTE_NAME,
    LDAP_OPERATIONS,
    LDAP_SECRET_ATTRIBUTES,
    LdapAdapterSettings,
    is_ldap_secret_attribute,
)
from legacy2mcp.adapters.mongodb.settings import (
    _MONGO_FIELD_NAME,
    _MONGO_RANGE_TYPES,
    MongoAdapterSettings,
    MongoCollectionSettings,
    MongoFieldSettings,
    mongo_tool_suffix,
)
from legacy2mcp.adapters.mqtt.settings import (
    MqttAdapterSettings,
    MqttFieldSettings,
    MqttTopicSettings,
    _mqtt_topic_problem,
)
from legacy2mcp.adapters.oncrpc.settings import (
    OncRpcAdapterSettings,
    OncRpcProcedureSettings,
)
from legacy2mcp.adapters.opcua.settings import (
    _OPCUA_NODE_ID_RE,
    OpcUaAdapterSettings,
    OpcUaNodeSettings,
)
from legacy2mcp.adapters.queue.settings import (
    _CREDENTIAL_KEYS,
    _IBMMQ_KEYS,
    _KAFKA_KEYS,
    _SQS_KEYS,
    QueueAdapterSettings,
    QueueFieldSettings,
    QueueSettings,
)
from legacy2mcp.adapters.redis.settings import (
    _REDIS_PLACEHOLDER_RE,
    _REDIS_RESERVED_PLACEHOLDERS,
    RedisAdapterSettings,
    RedisKeySettings,
    redis_tool_suffix,
)
from legacy2mcp.adapters.rest.settings import (
    RestAdapterSettings,
    RestEndpointSettings,
    RestParamSettings,
)
from legacy2mcp.adapters.rmi.settings import (
    RmiAdapterSettings,
    RmiMethod,
)
from legacy2mcp.adapters.sap_rfc.settings import (
    _SAP_BLOCKED_FUNCTIONS,
    SapAdapterSettings,
    SapConnectionSettings,
    SapFunctionSettings,
    sap_tool_suffix,
)
from legacy2mcp.adapters.soap.settings import (
    SoapAdapterSettings,
    SoapSignatureSettings,
    SoapTlsSettings,
    SoapUsernameTokenSettings,
    SoapWsseSettings,
)
from legacy2mcp.adapters.spreadsheet.settings import SpreadsheetAdapterSettings
from legacy2mcp.adapters.swift_mt.settings import (
    SwiftMtAdapterSettings,
    SwiftMtFolderSettings,
)

# Each adapter's config model lives next to its code, in
# `legacy2mcp/adapters/<type>/settings.py`, and shared building blocks in
# `config_base.py`. They're all re-exported here, so existing imports from
# `legacy2mcp.config` keep working.
from legacy2mcp.config_base import (
    _MALFORMED_OPERATION_NAME_CATEGORIES,
    ApiKeyAuthConfig,
    AuthConfig,
    BasicAuthConfig,
    BearerAuthConfig,
    ConfigError,
    HttpAuthConfig,
    NoAuthConfig,
    OAuth2AuthConfig,
    PositiveFiniteFloat,
    RestAuthConfig,
    SoapAuthConfig,
    _resolve_file_from_env,
    has_control_characters,
    has_malformed_operation_name_characters,
    queue_tool_suffix,
)


class AdapterAuthorizationConfig(BaseModel):
    """`adapters[].authorization`: glob patterns over this adapter's tool
    names, written without the `<adapter_id>_` prefix. They are applied to
    what `discover_tools()` returned, so they only ever narrow it: the
    write gates and operation filters stay the ceiling.

    `roles` maps a caller's role to the patterns that role may use. Once an
    adapter has it, a role it doesn't list (or a caller with no role) gets
    none of this adapter's tools."""

    model_config = {"extra": "forbid"}

    # None = every discovered tool passes this step; [] = none does.
    allowed_tool_patterns: list[str] | None = None
    # Deny wins over allow.
    denied_tool_patterns: list[str] = Field(default_factory=list)
    # None = every caller sees what the two lists above leave; {} = nobody does.
    roles: dict[str, list[str]] | None = None

    @field_validator("allowed_tool_patterns", "denied_tool_patterns")
    @classmethod
    def _non_empty_patterns(cls, patterns: list[str] | None) -> list[str] | None:
        for pattern in patterns or []:
            if not pattern.strip():
                raise ValueError("a tool pattern must not be empty")
        return patterns

    @field_validator("roles")
    @classmethod
    def _valid_role_patterns(
        cls, roles: dict[str, list[str]] | None
    ) -> dict[str, list[str]] | None:
        for name, patterns in (roles or {}).items():
            if not _ROLE_NAME.match(name):
                raise ValueError(f"role name '{name}' may only use letters, digits, '_' and '-'")
            for pattern in patterns:
                if not pattern.strip():
                    raise ValueError(f"a tool pattern for role '{name}' must not be empty")
        return roles


class AdapterConfig(BaseModel):
    id: str
    type: Literal[
        "soap",
        "db",
        "rest",
        "queue",
        "sap_rfc",
        "rmi",
        "graphql",
        "elasticsearch",
        "redis",
        "cassandra",
        "jms",


        "edi",
        "mongodb",
        "ldap",
        "mqtt",
        "hl7",
        "grpc",
        "oncrpc",
        "opcua",
        "swift_mt",
        "iso8583",
        "file_drop",
        "spreadsheet",
        "google_sheets",
    ]
    enabled: bool = True
    config: dict[str, Any] = Field(default_factory=dict)
    authorization: AdapterAuthorizationConfig | None = None

    @model_validator(mode="after")
    def _soap_config_is_valid_at_load(self) -> AdapterConfig:
        # A SOAP adapter's settings are pure config (secrets are *_env
        # names, resolved later), so validate them when the config loads
        # rather than when the adapter is built: an
        # `operation_policy: allowlist` with no include_operations (#241)
        # is a config error the operator should see from `inspect`/`run`
        # immediately, not a server that starts with no tools.
        if self.type == "soap":
            SoapAdapterSettings.model_validate(self.config)
        if self.type == "rmi":
            self.rmi_settings()
        return self

    def rmi_settings(self) -> RmiAdapterSettings:
        if self.type != "rmi":
            raise ValueError(f"Adapter '{self.id}' is not RMI.")
        return RmiAdapterSettings.model_validate(self.config)

    def soap_settings(self) -> SoapAdapterSettings:
        if self.type != "soap":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'soap'.")
        return SoapAdapterSettings.model_validate(self.config)

    def db_settings(self) -> DbAdapterSettings:
        if self.type != "db":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'db'.")
        return DbAdapterSettings.model_validate(self.config)

    def cassandra_settings(self) -> CassandraAdapterSettings:
        if self.type != "cassandra":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'cassandra'.")
        return CassandraAdapterSettings.model_validate(self.config)

    def rest_settings(self) -> RestAdapterSettings:
        if self.type != "rest":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'rest'.")
        return RestAdapterSettings.model_validate(self.config)

    def queue_settings(self) -> QueueAdapterSettings:
        if self.type != "queue":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'queue'.")
        return QueueAdapterSettings.model_validate(self.config)

    def graphql_settings(self) -> GraphQLAdapterSettings:
        if self.type != "graphql":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'graphql'.")
        return GraphQLAdapterSettings.model_validate(self.config)

    def elasticsearch_settings(self) -> ElasticsearchAdapterSettings:
        if self.type != "elasticsearch":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'elasticsearch'.")
        return ElasticsearchAdapterSettings.model_validate(self.config)

    def sap_rfc_settings(self) -> SapAdapterSettings:
        if self.type != "sap_rfc":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'sap_rfc'.")
        return SapAdapterSettings.model_validate(self.config)

    def redis_settings(self) -> RedisAdapterSettings:
        if self.type != "redis":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'redis'.")
        return RedisAdapterSettings.model_validate(self.config)

    def jms_settings(self) -> JmsAdapterSettings:
        if self.type != "jms":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'jms'.")
        return JmsAdapterSettings.model_validate(self.config)


    def edi_settings(self) -> EdiAdapterSettings:
        if self.type != "edi":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'edi'.")
        return EdiAdapterSettings.model_validate(self.config)

    def spreadsheet_settings(self) -> SpreadsheetAdapterSettings:
        if self.type != "spreadsheet":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'spreadsheet'.")
        return SpreadsheetAdapterSettings.model_validate(self.config)

    def google_sheets_settings(self) -> GoogleSheetsAdapterSettings:
        if self.type != "google_sheets":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'google_sheets'.")
        return GoogleSheetsAdapterSettings.model_validate(self.config)

    def swift_mt_settings(self) -> SwiftMtAdapterSettings:
        if self.type != "swift_mt":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'swift_mt'.")
        return SwiftMtAdapterSettings.model_validate(self.config)

    def iso8583_settings(self) -> Iso8583AdapterSettings:
        if self.type != "iso8583":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'iso8583'.")
        return Iso8583AdapterSettings.model_validate(self.config)

    def mongodb_settings(self) -> MongoAdapterSettings:
        if self.type != "mongodb":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'mongodb'.")
        return MongoAdapterSettings.model_validate(self.config)

    def ldap_settings(self) -> LdapAdapterSettings:
        if self.type != "ldap":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'ldap'.")
        return LdapAdapterSettings.model_validate(self.config)

    def mqtt_settings(self) -> MqttAdapterSettings:
        if self.type != "mqtt":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'mqtt'.")
        return MqttAdapterSettings.model_validate(self.config)

    def hl7_settings(self) -> Hl7AdapterSettings:
        if self.type != "hl7":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'hl7'.")
        return Hl7AdapterSettings.model_validate(self.config)
    def grpc_settings(self) -> GrpcAdapterSettings:
        if self.type != "grpc":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'grpc'.")
        return GrpcAdapterSettings.model_validate(self.config)

    def oncrpc_settings(self) -> OncRpcAdapterSettings:
        if self.type != "oncrpc":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'oncrpc'.")
        return OncRpcAdapterSettings.model_validate(self.config)

    def opcua_settings(self) -> OpcUaAdapterSettings:
        if self.type != "opcua":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'opcua'.")
        return OpcUaAdapterSettings.model_validate(self.config)

    def file_drop_settings(self) -> FileDropAdapterSettings:
        if self.type != "file_drop":
            raise ValueError(f"Adapter '{self.id}' is type '{self.type}', not 'file_drop'.")
        return FileDropAdapterSettings.model_validate(self.config)


class AuditConfig(BaseModel):
    enabled: bool = True
    path: str = "./legacy2mcp-audit.log"


class SecurityConfig(BaseModel):
    audit: AuditConfig = Field(default_factory=AuditConfig)


class ServerConfig(BaseModel):
    name: str = "legacy2mcp"
    transport: Literal["stdio", "http"] = "stdio"
    # The HTTP transport's address. Localhost by default: listening beyond the
    # local machine is a choice, and needs a token (see
    # Legacy2McpConfig._http_needs_a_token).
    host: str = "127.0.0.1"
    port: int = 8000
    path: str = "/mcp"
    # The environment variable holding the bearer token HTTP callers must send.
    # Only its name is in the config, never the token.
    token_env: str | None = None

    @model_validator(mode="after")
    def _path_is_absolute(self) -> "ServerConfig":
        if not self.path.startswith("/"):
            raise ValueError(f"server.path must start with '/': '{self.path}'")
        return self

    def http_token(self) -> str | None:
        """The bearer token from token_env; None when no token_env is set."""
        if not self.token_env:
            return None
        token = os.environ.get(self.token_env, "").strip()
        if not token:
            raise ConfigError(
                f"Environment variable '{self.token_env}' is not set (server.token_env: the HTTP bearer token)."
            )
        return token


# What the audit log calls a caller that sent server.token_env's token, once
# authorization.roles is set (with no roles it stays "unknown", as before).
# Not a valid role name, so it can't collide with one.
LEGACY_TOKEN_LABEL = "server.token_env"


_ROLE_NAME = re.compile(r"^[A-Za-z0-9_-]+$")


class RoleConfig(BaseModel):
    model_config = {"extra": "forbid"}

    # The environment variable holding this role's bearer token.
    token_env: str


class AuthorizationConfig(BaseModel):
    """The top-level `authorization` block: who the caller is. Over stdio the
    role is `stdio_role`; over HTTP it is the role whose token the request
    carried."""

    model_config = {"extra": "forbid"}

    stdio_role: str | None = None
    roles: dict[str, RoleConfig] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _valid_roles(self) -> "AuthorizationConfig":
        for name in self.roles:
            if not _ROLE_NAME.match(name):
                raise ValueError(f"role name '{name}' may only use letters, digits, '_' and '-'")
        if self.stdio_role is not None:
            if not _ROLE_NAME.match(self.stdio_role):
                raise ValueError(
                    f"stdio_role '{self.stdio_role}' may only use letters, digits, '_' and '-'"
                )
            if self.roles and self.stdio_role not in self.roles:
                raise ValueError(
                    f"stdio_role '{self.stdio_role}' is not one of authorization.roles "
                    f"({', '.join(sorted(self.roles))})"
                )
        seen: dict[str, str] = {}
        for name, role in self.roles.items():
            if role.token_env in seen:
                raise ValueError(
                    f"roles '{seen[role.token_env]}' and '{name}' use the same token_env "
                    f"'{role.token_env}'; each role needs its own token"
                )
            seen[role.token_env] = name
        return self


class Legacy2McpConfig(BaseModel):
    server: ServerConfig = Field(default_factory=ServerConfig)
    authorization: AuthorizationConfig = Field(default_factory=AuthorizationConfig)
    adapters: list[AdapterConfig] = Field(default_factory=list)
    security: SecurityConfig = Field(default_factory=SecurityConfig)

    @model_validator(mode="after")
    def _http_needs_a_token(self) -> "Legacy2McpConfig":
        from legacy2mcp.http_auth import is_loopback

        server = self.server
        has_token = bool(server.token_env or self.authorization.roles)
        if server.transport == "http" and not is_loopback(server.host) and not has_token:
            raise ValueError(
                f"server.host '{server.host}' is reachable from other machines: set server.token_env "
                f"(or authorization.roles) to the environment variable holding a bearer token, "
                f"or use host 127.0.0.1"
            )
        return self

    def http_tokens(self) -> dict[str, str | None]:
        """Every bearer token the HTTP transport accepts, mapped to the label
        the audit log records for its caller: the role name for a role's
        token, and for server.token_env's token LEGACY_TOKEN_LABEL when roles
        are set, else None (an anonymous caller, as before roles existed).
        Empty when no token is configured. Raises ConfigError for an unset
        variable or two entries sharing one token."""
        named: list[tuple[str, str, str | None]] = []
        legacy = self.server.http_token()
        if legacy is not None:
            label = LEGACY_TOKEN_LABEL if self.authorization.roles else None
            named.append(("server.token_env", legacy, label))
        for name, role in self.authorization.roles.items():
            token = os.environ.get(role.token_env, "").strip()
            if not token:
                raise ConfigError(
                    f"Environment variable '{role.token_env}' is not set "
                    f"(authorization.roles.{name}.token_env: that role's HTTP bearer token)."
                )
            named.append((f"authorization.roles.{name}", token, name))

        tokens: dict[str, str | None] = {}
        owner: dict[str, str] = {}
        for where, token, label in named:
            if token in tokens:
                raise ConfigError(
                    f"{owner[token]} and {where} hold the same token; each needs its own"
                )
            tokens[token] = label
            owner[token] = where
        return tokens

    @field_validator("adapters")
    @classmethod
    def _unique_adapter_ids(cls, adapters: list[AdapterConfig]) -> list[AdapterConfig]:
        seen = set()
        for a in adapters:
            if a.id in seen:
                raise ValueError(f"Duplicate adapter id: '{a.id}'")
            seen.add(a.id)
        return adapters


def load_config(path: str) -> Legacy2McpConfig:
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except FileNotFoundError as exc:
        raise ConfigError(f"config file not found: '{path}'") from exc
    except OSError as exc:
        raise ConfigError(f"could not read config file '{path}': {exc.strerror or exc}") from exc

    try:
        raw = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        where = ""
        mark = getattr(exc, "problem_mark", None)
        if mark is not None:
            where = f" (line {mark.line + 1}, column {mark.column + 1})"
        problem = getattr(exc, "problem", None) or "parse error"
        raise ConfigError(f"config file '{path}' is not valid YAML{where}: {problem}") from exc

    try:
        cfg = Legacy2McpConfig.model_validate(raw)
        config_dir = Path(path).resolve().parent
        for adapter in cfg.adapters:
            if adapter.type == "soap" and isinstance(adapter.config, dict):
                auth_cfg = adapter.config.get("auth")
                if isinstance(auth_cfg, dict) and auth_cfg.get("type") == "oauth2":
                    f_val = auth_cfg.get("file")
                    if f_val and not Path(f_val).is_absolute():
                        auth_cfg["file"] = str((config_dir / f_val).resolve())
            # Files that are named relative to the config file.
            file_key = {"grpc": "descriptor_set", "oncrpc": "definition"}.get(adapter.type)
            if file_key:
                d_val = adapter.config.get(file_key)
                # A NUL is left for the settings model to refuse: resolve()
                # would raise a bare ValueError on it here.
                if (
                    isinstance(d_val, str)
                    and d_val
                    and "\x00" not in d_val
                    and not Path(d_val).is_absolute()
                ):
                    adapter.config[file_key] = str((config_dir / d_val).resolve())
            if adapter.type == "iso8583":
                specs = adapter.config.get("specs")
                if isinstance(specs, list):
                    for spec in specs:
                        if not isinstance(spec, dict):
                            continue
                        p_val = spec.get("path")
                        if not isinstance(p_val, str) or not p_val:
                            continue
                        stripped = p_val.strip()
                        # Leave URLs and NULs for Iso8583SpecSettings to reject
                        # with its own message; expand ~ like the adapter does.
                        if not stripped or "://" in stripped or "\x00" in stripped:
                            continue
                        try:
                            expanded = Path(stripped).expanduser()
                        except RuntimeError as exc:
                            raise ConfigError(
                                f"config file '{path}' is invalid: adapter '{adapter.id}': "
                                "spec path home directory could not be resolved."
                            ) from exc
                        if not expanded.is_absolute():
                            spec["path"] = str((config_dir / expanded).resolve())
                        else:
                            spec["path"] = str(expanded)
        return cfg
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(part) for part in err['loc']) or '(top level)'}: {err['msg']}"
            for err in exc.errors()
        )
        raise ConfigError(f"config file '{path}' is invalid: {problems}") from exc
