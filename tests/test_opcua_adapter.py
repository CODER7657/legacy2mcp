"""OPC UA adapter tests. The adapter's real asyncua client reads from
tests/opcua_test_server.py, asyncua's own server on a localhost port, so
nothing here needs network access or a real PLC."""

from __future__ import annotations

import time

import pytest
from pydantic import ValidationError

from legacy2mcp.adapters.base import AdapterError
from legacy2mcp.adapters.opcua_adapter import AsyncuaReader, OpcUaAdapter, OpcUaReading
from legacy2mcp.config import AdapterConfig, OpcUaAdapterSettings
from legacy2mcp.server import build_adapter

# The opcua extra is optional: without asyncua this module is skipped and
# the rest of the suite still runs on the core install.
pytest.importorskip("asyncua")

from tests.opcua_test_server import OpcUaTestServer, free_port  # noqa: E402

USER, PASSWORD = "plant-reader", "s3cret-pass"

NODES = [
    {
        "name": "boiler_temp",
        "node_id": "ns=2;s=Boiler.Temperature",
        "unit": "degC",
        "description": "Water.",
    },
    {
        "name": "raw-counts",
        "node_id": "ns=2;s=Boiler.RawCounts",
        "scale": 0.1,
        "offset": -10,
        "unit": "bar",
    },
    {"name": "running", "node_id": "ns=2;s=Boiler.Running"},
    {"name": "recipe", "node_id": "ns=2;s=Boiler.Recipe"},
    {"name": "zones", "node_id": "ns=2;s=Boiler.Zones", "scale": 2},
    {"name": "label", "node_id": "ns=2;s=Boiler.Label"},
    {"name": "blob", "node_id": "ns=2;s=Boiler.Blob"},
    {"name": "last_service", "node_id": "ns=2;s=Boiler.LastService"},
    {"name": "pressure", "node_id": "ns=2;s=Boiler.Pressure"},
    {"name": "missing", "node_id": "ns=2;s=Boiler.DoesNotExist"},
    {"name": "server_state", "node_id": "i=2259"},
]


@pytest.fixture(scope="module")
def server():
    server = OpcUaTestServer().start()
    yield server
    server.stop()


@pytest.fixture()
def opcua_url(monkeypatch, server):
    monkeypatch.setenv("PLANT_OPCUA_URL", server.url)
    return server.url


def _settings(**overrides) -> OpcUaAdapterSettings:
    config = {"url_env": "PLANT_OPCUA_URL", "timeout_seconds": 5, "nodes": NODES, **overrides}
    return OpcUaAdapterSettings.model_validate(config)


def _adapter(**overrides) -> OpcUaAdapter:
    adapter = OpcUaAdapter("plant", _settings(**overrides))
    adapter.discover_tools()
    return adapter


# --- config ------------------------------------------------------------------


@pytest.mark.parametrize("node_id", ["Boiler.Temperature", "ns=2;Boiler", "ns=x;s=a", "s=", ""])
def test_a_malformed_node_id_is_a_config_error(node_id):
    with pytest.raises(ValidationError, match="node"):
        _settings(nodes=[{"name": "bad", "node_id": node_id}])


@pytest.mark.parametrize(
    "node_id",
    [
        "i=2258",
        "ns=2;s=A.B",
        "ns=3;g=09087e75-8e5e-499b-954f-f2a9603db28a",
        "ns=1;b=M/RbKBsRVkePCePcx24oRA==",
        "nsu=urn:plant;s=Line 1/Temp",
    ],
)
def test_well_formed_node_ids_are_accepted(node_id):
    _settings(nodes=[{"name": "ok", "node_id": node_id}])


def test_names_that_collide_after_sanitising_are_rejected():
    with pytest.raises(ValidationError, match="same tool name"):
        _settings(nodes=[{"name": "a-b", "node_id": "i=1"}, {"name": "a_b", "node_id": "i=2"}])


def test_there_is_no_write_switch_to_flip():
    with pytest.raises(ValidationError, match="allow_write_operations"):
        _settings(allow_write_operations=True)


def test_a_security_policy_needs_a_client_certificate_and_key():
    with pytest.raises(ValidationError, match="client_cert_env and client_key_env"):
        _settings(security_policy="Basic256Sha256", client_cert_env="CERT")
    _settings(security_policy="Basic256Sha256", client_cert_env="CERT", client_key_env="KEY")


def test_certificates_without_a_security_policy_are_rejected():
    with pytest.raises(ValidationError, match="security_policy other than 'None'"):
        _settings(client_cert_env="CERT", client_key_env="KEY")


def test_build_adapter_wires_up_type_opcua():
    adapter = build_adapter(
        AdapterConfig(
            id="plant", type="opcua", config={"url_env": "PLANT_OPCUA_URL", "nodes": NODES[:1]}
        )
    )
    assert isinstance(adapter, OpcUaAdapter)
    assert [t.name for t in adapter.discover_tools()] == ["plant_read_boiler_temp"]


# --- discovery ---------------------------------------------------------------


def test_one_read_tool_per_node_and_no_arguments():
    tools = OpcUaAdapter("plant", _settings()).discover_tools()
    assert [t.name for t in tools][:3] == [
        "plant_read_boiler_temp",
        "plant_read_raw_counts",
        "plant_read_running",
    ]
    for tool in tools:
        assert tool.input_schema == {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        }
        assert tool.metadata["write"] is False
        assert tool.metadata["side_effect"] == "read"
    assert "degC" in tools[0].description and "ns=2;s=Boiler.Temperature" in tools[0].description


def test_listing_tools_needs_neither_the_url_nor_a_server(monkeypatch):
    monkeypatch.delenv("PLANT_OPCUA_URL", raising=False)
    assert len(OpcUaAdapter("plant", _settings()).discover_tools()) == len(NODES)


# --- reads -------------------------------------------------------------------


async def test_reads_a_double_with_its_unit_and_timestamps(opcua_url):
    result = await _adapter().invoke("plant_read_boiler_temp", {})
    assert result["value"] == 71.5
    assert result["unit"] == "degC"
    assert result["good"] is True and result["status"] == "Good"
    assert result["node_id"] == "ns=2;s=Boiler.Temperature"
    assert result["server_timestamp"]  # ISO text
    assert "raw_value" not in result


async def test_scale_and_offset_apply_and_keep_the_raw_value(opcua_url):
    result = await _adapter().invoke("plant_read_raw_counts", {})
    assert result["raw_value"] == 1234
    assert result["value"] == pytest.approx(113.4)
    assert result["unit"] == "bar"


async def test_scale_applies_to_each_element_of_a_numeric_array(opcua_url):
    result = await _adapter().invoke("plant_read_zones", {})
    assert result["raw_value"] == [70.0, 72.5, 75.0]
    assert result["value"] == [140.0, 145.0, 150.0]


@pytest.mark.parametrize(
    "tool, expected",
    [
        ("plant_read_running", True),
        ("plant_read_recipe", "PVC-40"),
        ("plant_read_label", "Boiler one"),
        ("plant_read_blob", "AQID"),
        ("plant_read_last_service", "2026-11-02T08:30:00"),
        ("plant_read_server_state", 0),
    ],
)
async def test_values_come_back_as_plain_json(opcua_url, tool, expected):
    result = await _adapter().invoke(tool, {})
    assert result["good"] is True
    if tool == "plant_read_last_service":
        assert result["value"].startswith(expected)
    else:
        assert result["value"] == expected


async def test_a_bad_status_is_reported_not_raised(opcua_url):
    result = await _adapter().invoke("plant_read_pressure", {})
    assert result["good"] is False
    assert result["status"] == "BadSensorFailure"
    assert result["value"] is None


async def test_an_unknown_node_is_reported_with_its_status(opcua_url):
    result = await _adapter().invoke("plant_read_missing", {})
    assert result == {
        "node_id": "ns=2;s=Boiler.DoesNotExist",
        "value": None,
        "unit": "",
        "good": False,
        "status": "BadNodeIdUnknown",
        "source_timestamp": None,
        "server_timestamp": None,
    }


async def test_scale_on_a_non_numeric_value_is_an_adapter_error(opcua_url):
    adapter = _adapter(nodes=[{"name": "recipe", "node_id": "ns=2;s=Boiler.Recipe", "scale": 2}])
    with pytest.raises(AdapterError, match="non-numeric"):
        await adapter.invoke("plant_read_recipe", {})


async def test_unknown_tool_is_an_adapter_error(opcua_url):
    with pytest.raises(AdapterError, match="Unknown tool"):
        await _adapter().invoke("plant_read_nope", {})


# --- connection and credentials ---------------------------------------------


async def test_an_unset_url_env_is_an_adapter_error(monkeypatch):
    monkeypatch.delenv("PLANT_OPCUA_URL", raising=False)
    with pytest.raises(AdapterError, match="PLANT_OPCUA_URL"):
        await _adapter().invoke("plant_read_boiler_temp", {})


@pytest.mark.parametrize(
    "url", ["http://127.0.0.1:4840", "opc.tcp:///no-host", "opc.tcp://h:4840/x?y=1"]
)
async def test_a_bad_url_is_an_adapter_error(monkeypatch, url):
    monkeypatch.setenv("PLANT_OPCUA_URL", url)
    with pytest.raises(AdapterError, match="PLANT_OPCUA_URL"):
        await _adapter().invoke("plant_read_boiler_temp", {})


async def test_nothing_listening_fails_fast_without_showing_the_url(monkeypatch):
    port = free_port()
    monkeypatch.setenv("PLANT_OPCUA_URL", f"opc.tcp://{USER}:{PASSWORD}@127.0.0.1:{port}")
    started = time.monotonic()
    with pytest.raises(AdapterError) as info:
        await _adapter(timeout_seconds=2, allow_insecure_credentials=True).invoke(
            "plant_read_boiler_temp", {}
        )
    assert time.monotonic() - started < 5
    assert f"127.0.0.1:{port}" in str(info.value)
    assert PASSWORD not in str(info.value) and USER not in str(info.value)


@pytest.fixture(scope="module")
def secured_server():
    server = OpcUaTestServer(username=USER, password=PASSWORD).start()
    yield server
    server.stop()


async def test_username_and_password_from_the_url_open_a_session(monkeypatch, secured_server):
    url = secured_server.url.replace("opc.tcp://", f"opc.tcp://{USER}:{PASSWORD}@")
    monkeypatch.setenv("PLANT_OPCUA_URL", url)
    result = await _adapter(allow_insecure_credentials=True).invoke("plant_read_boiler_temp", {})
    assert result["value"] == 71.5


async def test_a_wrong_password_is_refused_without_echoing_it(monkeypatch, secured_server):
    url = secured_server.url.replace("opc.tcp://", f"opc.tcp://{USER}:wrong-{PASSWORD}@")
    monkeypatch.setenv("PLANT_OPCUA_URL", url)
    with pytest.raises(AdapterError) as info:
        await _adapter(allow_insecure_credentials=True).invoke("plant_read_boiler_temp", {})
    assert PASSWORD not in str(info.value)
    assert f"127.0.0.1:{secured_server.port}" in str(info.value)


async def test_credentials_without_a_security_policy_are_refused(monkeypatch, secured_server):
    url = secured_server.url.replace("opc.tcp://", f"opc.tcp://{USER}:{PASSWORD}@")
    monkeypatch.setenv("PLANT_OPCUA_URL", url)
    sessions_before = secured_server.sessions_opened
    with pytest.raises(AdapterError, match="allow_insecure_credentials") as info:
        await _adapter().invoke("plant_read_boiler_temp", {})
    assert PASSWORD not in str(info.value) and USER not in str(info.value)
    assert secured_server.sessions_opened == sessions_before  # refused before anything was sent


async def test_no_credentials_and_no_security_policy_still_reads(opcua_url):
    result = await _adapter().invoke("plant_read_boiler_temp", {})
    assert result["value"] == 71.5


def test_listing_tools_warns_when_security_policy_is_none(caplog):
    with caplog.at_level("WARNING", logger="legacy2mcp.opcua"):
        OpcUaAdapter("plant", _settings()).discover_tools()
    assert any("security_policy 'None'" in r.getMessage() for r in caplog.records)


def test_listing_tools_does_not_warn_with_a_security_policy(caplog):
    settings = _settings(
        security_policy="Basic256Sha256", client_cert_env="CERT", client_key_env="KEY"
    )
    with caplog.at_level("WARNING", logger="legacy2mcp.opcua"):
        OpcUaAdapter("plant", settings).discover_tools()
    assert not [r for r in caplog.records if r.levelname == "WARNING"]


# --- security string ---------------------------------------------------------


class _FakeClient:
    def __init__(self, url, timeout):
        self.url = url
        self.security_string = None
        self.user = None
        self.password = None

    def set_user(self, user):
        self.user = user

    def set_password(self, password):
        self.password = password

    async def set_security_string(self, string):
        self.security_string = string


class _FakeAsyncua:
    Client = _FakeClient


async def test_security_settings_become_an_asyncua_security_string(monkeypatch):
    monkeypatch.setenv("PLANT_OPCUA_URL", "opc.tcp://op%40plant:p%3Ass@plc.local/UA/Server")
    monkeypatch.setenv("CERT", "/certs/client.der")
    monkeypatch.setenv("KEY", "/certs/client.pem")
    monkeypatch.setenv("SERVER_CERT", "/certs/server.der")
    settings = _settings(
        security_policy="Basic256Sha256",
        security_mode="Sign",
        client_cert_env="CERT",
        client_key_env="KEY",
        server_cert_env="SERVER_CERT",
    )
    reader = AsyncuaReader(settings)
    monkeypatch.setattr(reader, "_asyncua", lambda: _FakeAsyncua)
    target = reader._target()
    assert target.url == "opc.tcp://plc.local:4840/UA/Server"  # no credentials, default port
    client = await reader._client(target)
    assert (
        client.security_string
        == "Basic256Sha256,Sign,/certs/client.der,/certs/client.pem,/certs/server.der"
    )
    assert (client.user, client.password) == ("op@plant", "p:ss")


async def test_an_unset_certificate_env_is_an_adapter_error(monkeypatch):
    monkeypatch.setenv("PLANT_OPCUA_URL", "opc.tcp://plc.local:4840")
    monkeypatch.delenv("CERT", raising=False)
    settings = _settings(
        security_policy="Basic256Sha256", client_cert_env="CERT", client_key_env="KEY"
    )
    reader = AsyncuaReader(settings)
    monkeypatch.setattr(reader, "_asyncua", lambda: _FakeAsyncua)
    with pytest.raises(AdapterError, match="'CERT' is not set"):
        await reader._client(reader._target())


# --- the reader seam -----------------------------------------------------------


class _StubReader:
    def __init__(self, reading):
        self.reading = reading
        self.calls = []

    async def read(self, node_ids):
        self.calls.append(node_ids)
        return [self.reading]

    def close(self):
        pass


async def test_the_adapter_only_ever_reads_the_configured_node():
    stub = _StubReader(OpcUaReading(value=float("nan"), status="Good", good=True))
    adapter = OpcUaAdapter("plant", _settings(), reader=stub)
    adapter.discover_tools()
    result = await adapter.invoke("plant_read_boiler_temp", {})
    assert stub.calls == [["ns=2;s=Boiler.Temperature"]]
    assert result["value"] == "nan"  # not a bare NaN, which isn't valid JSON
