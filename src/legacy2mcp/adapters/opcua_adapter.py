"""OPC UA adapter (read-only).

Exposes one tool per node listed in config. No tool takes a node id as an
argument, so the model can only read the variables the config owner
allowlisted:

  * `read_<node>`: connects, opens a session, reads the node's Value
    attribute, and disconnects. It returns the value (scaled when the node
    sets `scale` / `offset`), its unit, the OPC UA status code and the
    source/server timestamps. A Bad status is a result, not an error: the
    server answered, and the model should see why the value isn't usable.

There is no write or method-call path in this version.

The OPC UA client sits behind the small `OpcUaReader` protocol. `asyncua`
is imported lazily inside `AsyncuaReader`, only when a call is made, so
`inspect` and tool listing work without it.
"""

from __future__ import annotations

import asyncio
import base64
import dataclasses
import datetime
import logging
import math
import uuid
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import unquote, urlsplit, urlunsplit

from legacy2mcp.adapters.base import AdapterError, BaseAdapter, ToolDefinition
from legacy2mcp.config import OpcUaAdapterSettings, OpcUaNodeSettings, queue_tool_suffix

logger = logging.getLogger("legacy2mcp.opcua")


@dataclass
class OpcUaReading:
    value: Any
    status: str
    good: bool
    source_timestamp: datetime.datetime | None = None
    server_timestamp: datetime.datetime | None = None


class OpcUaReader(Protocol):
    async def read(self, node_ids: list[str]) -> list[OpcUaReading]:
        """Connect, read the Value attribute of each node, disconnect."""

    def close(self) -> None: ...


@dataclass(frozen=True)
class _Target:
    url: str  # without credentials
    where: str  # host:port, safe to show
    username: str | None
    password: str | None


class AsyncuaReader:
    """An OPC UA server through asyncua, one session per call.

    The endpoint URL and certificate paths are read from the environment at
    call time, so tool listing works without credentials."""

    def __init__(self, settings: OpcUaAdapterSettings):
        self.settings = settings

    def _asyncua(self) -> Any:
        try:
            import asyncua
        except ImportError as exc:
            raise AdapterError(
                "The OPC UA adapter needs asyncua: pip install 'legacy2mcp[opcua]'"
            ) from exc
        return asyncua

    def _target(self) -> _Target:
        env = self.settings.url_env
        try:
            raw_url = self.settings.resolve_url()
        except ValueError as exc:
            raise AdapterError(str(exc)) from exc
        try:
            parsed = urlsplit(raw_url)
            port = parsed.port
        except ValueError as exc:
            raise AdapterError(f"The OPC UA URL in '{env}' could not be parsed.") from exc
        if parsed.scheme.lower() != "opc.tcp":
            raise AdapterError(f"The OPC UA URL in '{env}' must use opc.tcp://.")
        if not parsed.hostname:
            raise AdapterError(f"The OPC UA URL in '{env}' must include a host.")
        if parsed.query or parsed.fragment:
            raise AdapterError(f"The OPC UA URL in '{env}' must not include a query or fragment.")
        port = port or 4840
        host = f"[{parsed.hostname}]" if ":" in parsed.hostname else parsed.hostname
        # The credentials go to the session, not into the URL asyncua sees,
        # so they can't end up in its logs or in an exception message.
        clean = urlunsplit(("opc.tcp", f"{host}:{port}", parsed.path, "", ""))
        return _Target(
            url=clean,
            where=f"{host}:{port}",
            username=unquote(parsed.username) if parsed.username is not None else None,
            password=unquote(parsed.password) if parsed.password is not None else None,
        )

    async def _client(self, target: _Target) -> Any:
        asyncua = self._asyncua()
        settings = self.settings
        client = asyncua.Client(url=target.url, timeout=settings.timeout_seconds)
        client.name = "legacy2mcp"
        client.application_uri = "urn:legacy2mcp:client"
        if (
            target.username is not None
            and settings.security_policy == "None"
            and not settings.allow_insecure_credentials
        ):
            raise AdapterError(
                f"The OPC UA URL in '{settings.url_env}' has a username and password, but "
                "security_policy is 'None', so they would be sent unencrypted. Set a "
                "security_policy, or allow_insecure_credentials: true for a lab or isolated network."
            )
        if target.username is not None:
            client.set_user(target.username)
            client.set_password(target.password or "")
        if settings.security_policy != "None":
            try:
                parts = [
                    settings.security_policy,
                    settings.security_mode,
                    settings.resolve_file(settings.client_cert_env),
                    settings.resolve_file(settings.client_key_env),
                ]
                server_cert = settings.resolve_file(settings.server_cert_env)
            except ValueError as exc:  # an unset certificate env var
                raise AdapterError(str(exc)) from exc
            if server_cert:
                parts.append(server_cert)
            try:
                await client.set_security_string(",".join(str(p) for p in parts))
            except OSError as exc:  # a certificate or key file that can't be read
                raise AdapterError(
                    f"Could not load the OPC UA certificate files: {exc.strerror or type(exc).__name__}"
                ) from exc
            except Exception as exc:
                raise AdapterError(
                    f"Could not set up OPC UA security: {type(exc).__name__}"
                ) from exc
        return client

    async def read(self, node_ids: list[str]) -> list[OpcUaReading]:
        target = self._target()
        try:
            return await asyncio.wait_for(
                self._read(target, node_ids), self.settings.timeout_seconds
            )
        except asyncio.TimeoutError as exc:
            raise AdapterError(
                f"Reading from the OPC UA server at {target.where} timed out after "
                f"{self.settings.timeout_seconds:g}s."
            ) from exc

    async def _read(self, target: _Target, node_ids: list[str]) -> list[OpcUaReading]:
        asyncua = self._asyncua()
        ua = asyncua.ua
        try:
            parsed_ids = [ua.NodeId.from_string(node_id) for node_id in node_ids]
        except Exception as exc:
            raise AdapterError(f"Invalid OPC UA node id in config: {type(exc).__name__}") from exc
        client = await self._client(target)
        try:
            await client.connect()
        except BaseException as exc:
            # A half-open connection (refused session, or the call timing
            # out mid-handshake) still holds a socket.
            try:
                client.disconnect_socket()
            except Exception:
                logger.debug("Closing the OPC UA socket failed.", exc_info=True)
            if isinstance(exc, ua.UaStatusCodeError):
                raise AdapterError(
                    f"The OPC UA server at {target.where} refused the session: {_status_name(exc.code)}"
                ) from exc
            if isinstance(exc, Exception):
                # Never the URL or password: the exception type is enough.
                raise AdapterError(
                    f"Could not connect to the OPC UA server at {target.where}: {type(exc).__name__}"
                ) from exc
            raise
        try:
            nodes = [client.get_node(node_id) for node_id in parsed_ids]
            data_values = await client.read_attributes(nodes, ua.AttributeIds.Value)
        except ua.UaStatusCodeError as exc:
            raise AdapterError(f"The OPC UA read failed: {_status_name(exc.code)}") from exc
        finally:
            try:
                await client.disconnect()
            except Exception:
                logger.debug("Closing the OPC UA session failed.", exc_info=True)
        readings = []
        for dv in data_values:
            status = dv.StatusCode
            good = bool(status.is_good())
            readings.append(
                OpcUaReading(
                    value=dv.Value.Value if dv.Value is not None and good else None,
                    status=_status_name(status.value),
                    good=good,
                    source_timestamp=dv.SourceTimestamp,
                    server_timestamp=dv.ServerTimestamp,
                )
            )
        return readings

    def close(self) -> None:
        return None  # nothing is held between calls


def _status_name(code: int) -> str:
    try:
        from asyncua.ua import status_codes

        return status_codes.get_name_and_doc(code)[0]
    except Exception:
        return f"0x{code:08X}"


def _jsonable(value: Any) -> Any:
    """Turn an asyncua value into plain JSON: numbers, text, lists, objects."""
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray)):
        return base64.b64encode(bytes(value)).decode("ascii")
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    if hasattr(value, "Text") and hasattr(value, "Locale"):  # LocalizedText
        return value.Text
    if hasattr(value, "to_string"):  # NodeId, ExpandedNodeId, QualifiedName
        return value.to_string()
    if dataclasses.is_dataclass(value) and not isinstance(value, type):  # decoded structures
        return {f.name: _jsonable(getattr(value, f.name)) for f in dataclasses.fields(value)}
    return str(value)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class OpcUaAdapter(BaseAdapter):
    adapter_type = "opcua"

    def __init__(
        self, adapter_id: str, settings: OpcUaAdapterSettings, reader: OpcUaReader | None = None
    ):
        super().__init__(adapter_id, settings.model_dump())
        self.settings = settings
        self.reader = reader or AsyncuaReader(settings)
        self._tool_index: dict[str, OpcUaNodeSettings] = {}

    def _tool_name(self, node: OpcUaNodeSettings) -> str:
        return f"{self.adapter_id}_read_{queue_tool_suffix(node.name)}"

    def discover_tools(self) -> list[ToolDefinition]:
        if self.settings.security_policy == "None":
            logger.warning(
                "OPC UA adapter '%s' uses security_policy 'None': reads are neither signed nor "
                "encrypted. Set a security_policy for anything outside a lab or isolated network.",
                self.adapter_id,
            )
        return [self._read_tool(node) for node in self.settings.nodes]

    def _read_tool(self, node: OpcUaNodeSettings) -> ToolDefinition:
        name = self._tool_name(node)
        self._tool_index[name] = node
        unit = f" in {node.unit}" if node.unit else ""
        return ToolDefinition(
            name=name,
            description=(
                f"Read the current value{unit} of OPC UA node '{node.node_id}' "
                f"(adapter: {self.adapter_id}). Check 'good': when false the server could not give "
                f"a usable value and 'status' says why. {node.description}"
            ).strip(),
            input_schema={"type": "object", "properties": {}, "additionalProperties": False},
            output_schema={
                "type": "object",
                "properties": {
                    "value": {},
                    "unit": {"type": "string"},
                    "good": {"type": "boolean"},
                    "status": {"type": "string"},
                    "source_timestamp": {"type": ["string", "null"]},
                    "server_timestamp": {"type": ["string", "null"]},
                },
            },
            metadata={
                "adapter_type": "opcua",
                "adapter_id": self.adapter_id,
                "opcua_node_id": node.node_id,
                "opcua_operation": "read",
                "write": False,
                "side_effect": "read",
            },
        )

    async def invoke(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        if tool_name not in self._tool_index:
            raise AdapterError(f"Unknown tool '{tool_name}' for adapter '{self.adapter_id}'.")
        node = self._tool_index[tool_name]
        try:
            (reading,) = await self.reader.read([node.node_id])
        except AdapterError:
            raise
        except Exception as exc:
            raise AdapterError(f"OPC UA error on tool '{tool_name}': {type(exc).__name__}") from exc
        return self._result(node, reading)

    def _result(self, node: OpcUaNodeSettings, reading: OpcUaReading) -> dict[str, Any]:
        value = _jsonable(reading.value)
        result: dict[str, Any] = {"node_id": node.node_id}
        if reading.good and (node.scale is not None or node.offset is not None):
            scale = 1.0 if node.scale is None else node.scale
            offset = 0.0 if node.offset is None else node.offset
            if _is_number(value):
                result["raw_value"] = value
                value = value * scale + offset
            elif isinstance(value, list) and value and all(_is_number(v) for v in value):
                result["raw_value"] = value
                value = [v * scale + offset for v in value]
            else:
                raise AdapterError(
                    f"OPC UA node '{node.name}' has scale/offset set but returned a non-numeric value."
                )
        result.update(
            {
                "value": value,
                "unit": node.unit,
                "good": reading.good,
                "status": reading.status,
                "source_timestamp": _jsonable(reading.source_timestamp),
                "server_timestamp": _jsonable(reading.server_timestamp),
            }
        )
        return result

    def close(self) -> None:
        self.reader.close()
