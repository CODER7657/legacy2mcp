"""Offline tests for the read-only ISO 8583 capture decoder."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from legacy2mcp.adapters.base import AdapterError
from legacy2mcp.adapters.iso8583_adapter import Iso8583Adapter
from legacy2mcp.config import (
    AdapterConfig,
    AuditConfig,
    ConfigError,
    Iso8583AdapterSettings,
    Legacy2McpConfig,
    SecurityConfig,
    ServerConfig,
    load_config,
)
from legacy2mcp.server import Legacy2McpApp

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "iso8583"
SPEC_PATH = FIXTURES_DIR / "synthetic_spec.json"
MESSAGE_HEX = (FIXTURES_DIR / "message.hex").read_text().strip()


def _spec_file(tmp_path: Path, **overrides) -> Path:
    data = json.loads(SPEC_PATH.read_text())
    data.update(overrides)
    path = tmp_path / "synthetic_spec.json"
    path.write_text(json.dumps(data))
    return path


def _settings(
    tmp_path: Path, *, length_prefix: str = "none", **overrides
) -> Iso8583AdapterSettings:
    path = _spec_file(tmp_path, length_prefix=length_prefix)
    config = {
        "allow_write_operations": False,
        "max_message_bytes": 4096,
        "sensitive_fields": ["56"],
        "specs": [{"name": "synthetic", "path": str(path)}],
    }
    config.update(overrides)
    return Iso8583AdapterSettings.model_validate(config)


def _adapter(tmp_path: Path, *, length_prefix: str = "none", **overrides) -> Iso8583Adapter:
    return Iso8583Adapter("iso", _settings(tmp_path, length_prefix=length_prefix, **overrides))


def test_discovers_one_closed_decode_tool(tmp_path):
    adapter = _adapter(tmp_path)
    tools = adapter.discover_tools()
    assert [tool.name for tool in tools] == ["iso_decode_message"]
    tool = tools[0]
    assert tool.input_schema["additionalProperties"] is False
    assert tool.input_schema["properties"]["spec"]["enum"] == ["synthetic"]
    assert tool.input_schema["properties"]["message_hex"]["maxLength"] == 8192
    assert tool.metadata["adapter_type"] == "iso8583"
    assert tool.metadata["side_effect"] == "read"
    assert tool.metadata["audit_log_arguments"] == ["spec"]
    assert tool.metadata["specs"][0]["name"] == "synthetic"
    assert tool.metadata["specs"][0]["description"].startswith("Synthetic offline")
    assert "Synthetic offline" in tool.description


def test_load_config_resolves_relative_spec_paths(tmp_path):
    specs_dir = tmp_path / "specs"
    specs_dir.mkdir()
    spec_file = specs_dir / "synthetic_spec.json"
    spec_file.write_text(SPEC_PATH.read_text())
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        """server:
  name: test
adapters:
  - id: iso
    type: iso8583
    config:
      specs:
        - name: synthetic
          path: ./specs/synthetic_spec.json
"""
    )
    config = load_config(str(config_file))
    resolved = config.adapters[0].config["specs"][0]["path"]
    assert Path(resolved) == spec_file.resolve()


def test_load_config_leaves_url_spec_path_for_the_validator(tmp_path):
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        """server:
  name: test
adapters:
  - id: iso
    type: iso8583
    config:
      specs:
        - name: synthetic
          path: https://example.test/spec.json
"""
    )
    config = load_config(str(config_file))
    assert config.adapters[0].config["specs"][0]["path"] == "https://example.test/spec.json"
    with pytest.raises(ValidationError, match="local file path, not a URL"):
        config.adapters[0].iso8583_settings()


def test_load_config_normalizes_whitespace_and_tilde_spec_paths(tmp_path, monkeypatch):
    specs_dir = tmp_path / "specs"
    specs_dir.mkdir()
    spec_file = specs_dir / "synthetic_spec.json"
    spec_file.write_text(SPEC_PATH.read_text())
    monkeypatch.setenv("HOME", str(tmp_path))
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        """server:
  name: test
adapters:
  - id: iso
    type: iso8583
    config:
      specs:
        - name: synthetic
          path: "  ~/specs/synthetic_spec.json  "
"""
    )
    config = load_config(str(config_file))
    assert Path(config.adapters[0].config["specs"][0]["path"]) == spec_file.resolve()


def test_iso8583_spec_settings_reject_nul_path():
    with pytest.raises(ValidationError, match="NUL"):
        Iso8583AdapterSettings(specs=[{"name": "synthetic", "path": "specs/a\x00b.json"}])


def test_load_config_rejects_unresolvable_tilde_with_config_error(tmp_path):
    config_file = tmp_path / "config.yaml"
    config_file.write_text(
        """server:
  name: test
adapters:
  - id: iso
    type: iso8583
    config:
      specs:
        - name: synthetic
          path: "~zzz_nouser_123/spec.json"
"""
    )
    with pytest.raises(ConfigError, match="home directory"):
        load_config(str(config_file))


def test_write_setting_does_not_add_any_tools(tmp_path):
    adapter = _adapter(tmp_path, allow_write_operations=True)
    assert [tool.name for tool in adapter.discover_tools()] == ["iso_decode_message"]


def test_settings_validate_spec_allowlist(tmp_path):
    path = _spec_file(tmp_path)
    with pytest.raises(ValidationError):
        Iso8583AdapterSettings(specs=[])
    with pytest.raises(ValidationError):
        Iso8583AdapterSettings(
            specs=[
                {"name": "same", "path": str(path)},
                {"name": "same", "path": str(path)},
            ]
        )
    with pytest.raises(ValidationError):
        Iso8583AdapterSettings(specs=[{"name": "bad name", "path": str(path)}])
    with pytest.raises(ValidationError):
        Iso8583AdapterSettings(specs=[{"name": "url", "path": "https://example.test/spec.json"}])
    with pytest.raises(ValidationError):
        Iso8583AdapterSettings(
            sensitive_fields=["not-a-field"], specs=[{"name": "synthetic", "path": str(path)}]
        )


def test_spec_file_validation_fails_cleanly(tmp_path):
    missing = tmp_path / "missing.json"
    with pytest.raises(AdapterError, match="Could not read"):
        Iso8583Adapter(
            "iso", Iso8583AdapterSettings(specs=[{"name": "missing", "path": str(missing)}])
        )

    broken = tmp_path / "broken.json"
    broken.write_text("{not json")
    with pytest.raises(AdapterError, match="not valid UTF-8 JSON"):
        Iso8583Adapter(
            "iso", Iso8583AdapterSettings(specs=[{"name": "broken", "path": str(broken)}])
        )

    data = json.loads(SPEC_PATH.read_text())
    del data["iso8583"]["t"]
    bad_spec = tmp_path / "bad_spec.json"
    bad_spec.write_text(json.dumps(data))
    with pytest.raises(AdapterError, match="missing required field entry 't'"):
        Iso8583Adapter(
            "iso", Iso8583AdapterSettings(specs=[{"name": "bad", "path": str(bad_spec)}])
        )


def test_spec_description_falls_back_to_config(tmp_path):
    data = json.loads(SPEC_PATH.read_text())
    data["description"] = ""
    path = tmp_path / "no_description.json"
    path.write_text(json.dumps(data))
    adapter = Iso8583Adapter(
        "iso",
        Iso8583AdapterSettings(
            specs=[
                {
                    "name": "synthetic",
                    "path": str(path),
                    "description": "Config fallback description",
                }
            ]
        ),
    )
    tool = adapter.discover_tools()[0]
    assert tool.metadata["specs"][0]["description"] == "Config fallback description"
    assert "Config fallback description" in tool.description


def test_decode_masks_sensitive_fields(tmp_path):
    result = asyncio.run(
        _adapter(tmp_path).invoke(
            "iso_decode_message", {"spec": "synthetic", "message_hex": MESSAGE_HEX}
        )
    )
    assert result["spec"] == "synthetic"
    assert result["mti"] == "0200"
    assert result["length_prefix"] == "none"
    assert result["fields"]["2"] == "************1111"
    assert result["fields"]["35"].endswith("7890")
    assert result["fields"]["35"].startswith("*")
    assert result["fields"]["48"] == "*" * len("CVV2=123;private")
    assert result["fields"]["52"] == "*" * 16
    assert result["fields"]["55"] == "*" * len("9F2608AABBCCDD11223344")
    assert result["fields"]["56"] == "*" * len("customer-note")
    assert result["fields"]["3"] == "000000"
    assert result["fields"]["39"] == "00"
    assert result["masked_fields"] == ["2", "35", "48", "52", "55", "56"]
    assert MESSAGE_HEX not in json.dumps(result)


def test_config_cannot_shrink_default_sensitive_fields(tmp_path):
    adapter = _adapter(tmp_path, sensitive_fields=[])
    result = asyncio.run(
        adapter.invoke("iso_decode_message", {"spec": "synthetic", "message_hex": MESSAGE_HEX})
    )
    assert result["fields"]["2"] == "************1111"
    assert result["fields"]["35"].startswith("*")
    # 48 comes from the spec file and must stay masked even with empty config extras.
    assert result["fields"]["48"] == "*" * len("CVV2=123;private")


@pytest.mark.parametrize("prefix", ["2byte_binary", "4digit_ascii"])
def test_optional_length_prefixes(tmp_path, prefix):
    raw = bytes.fromhex(MESSAGE_HEX)
    if prefix == "2byte_binary":
        framed = len(raw).to_bytes(2, "big") + raw
    else:
        framed = f"{len(raw):04d}".encode("ascii") + raw
    result = asyncio.run(
        _adapter(tmp_path, length_prefix=prefix).invoke(
            "iso_decode_message", {"spec": "synthetic", "message_hex": framed.hex()}
        )
    )
    assert result["mti"] == "0200"
    assert result["length_prefix"] == prefix
    assert result["fields"]["2"] == "************1111"


def test_length_prefix_mismatch_is_clean_error(tmp_path):
    raw = bytes.fromhex(MESSAGE_HEX)
    framed = (len(raw) + 1).to_bytes(2, "big") + raw
    with pytest.raises(AdapterError, match="length prefix declares"):
        asyncio.run(
            _adapter(tmp_path, length_prefix="2byte_binary").invoke(
                "iso_decode_message", {"spec": "synthetic", "message_hex": framed.hex()}
            )
        )


def test_malformed_4digit_ascii_prefix_is_clean_error(tmp_path):
    raw = bytes.fromhex(MESSAGE_HEX)
    framed = b"12x4" + raw
    with pytest.raises(AdapterError, match="four ASCII digits"):
        asyncio.run(
            _adapter(tmp_path, length_prefix="4digit_ascii").invoke(
                "iso_decode_message", {"spec": "synthetic", "message_hex": framed.hex()}
            )
        )


def test_oversized_spec_file_is_rejected(tmp_path):
    with pytest.raises(AdapterError, match="max_spec_bytes"):
        _adapter(tmp_path, max_spec_bytes=10)


def test_missing_pyiso8583_has_install_hint(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "iso8583", None)
    with pytest.raises(AdapterError, match="needs pyiso8583"):
        asyncio.run(
            _adapter(tmp_path).invoke(
                "iso_decode_message", {"spec": "synthetic", "message_hex": MESSAGE_HEX}
            )
        )


def test_bad_inputs_raise_clean_adapter_errors(tmp_path):
    adapter = _adapter(tmp_path)
    with pytest.raises(AdapterError, match="hexadecimal"):
        asyncio.run(
            adapter.invoke("iso_decode_message", {"spec": "synthetic", "message_hex": "not-hex"})
        )
    with pytest.raises(AdapterError, match="Unknown or missing"):
        asyncio.run(
            adapter.invoke("iso_decode_message", {"spec": "other", "message_hex": MESSAGE_HEX})
        )
    with pytest.raises(AdapterError, match="max_message_bytes"):
        asyncio.run(
            adapter.invoke(
                "iso_decode_message",
                {"spec": "synthetic", "message_hex": "00" * 4097},
            )
        )
    with pytest.raises(AdapterError, match="position"):
        asyncio.run(
            adapter.invoke(
                "iso_decode_message",
                {"spec": "synthetic", "message_hex": "0200"},
            )
        )


def test_end_to_end_call_is_audited_without_raw_message(tmp_path):
    settings = _settings(tmp_path)
    config = Legacy2McpConfig(
        server=ServerConfig(name="test"),
        adapters=[
            AdapterConfig(
                id="iso",
                type="iso8583",
                config=settings.model_dump(),
            )
        ],
        security=SecurityConfig(audit=AuditConfig(enabled=True, path=str(tmp_path / "audit.log"))),
    )
    app = Legacy2McpApp(config)
    result = asyncio.run(
        app._dispatch("iso_decode_message", {"spec": "synthetic", "message_hex": MESSAGE_HEX})
    )
    assert json.loads(result[0].text)["mti"] == "0200"
    audit = app.audit.path.read_text()
    assert MESSAGE_HEX not in audit
    assert '"message_hex": "[redacted]"' in audit
    assert '"spec": "synthetic"' in audit
    assert "tool_call_success" in audit
    app.close()


def test_validation_error_audit_does_not_echo_invalid_message(tmp_path):
    settings = _settings(tmp_path)
    config = Legacy2McpConfig(
        server=ServerConfig(name="test"),
        adapters=[AdapterConfig(id="iso", type="iso8583", config=settings.model_dump())],
        security=SecurityConfig(audit=AuditConfig(enabled=True, path=str(tmp_path / "audit.log"))),
    )
    app = Legacy2McpApp(config)
    bad = "not-a-valid-message-hex"
    with pytest.raises(ValueError):
        asyncio.run(app._dispatch("iso_decode_message", {"spec": "synthetic", "message_hex": bad}))
    audit = app.audit.path.read_text()
    assert bad not in audit
    assert '"message_hex": "[redacted]"' in audit
    assert "Arguments failed schema validation." in audit
    app.close()


def test_validation_error_audit_redacts_escaped_and_non_string_message_values(tmp_path):
    settings = _settings(tmp_path)
    config = Legacy2McpConfig(
        server=ServerConfig(name="test"),
        adapters=[AdapterConfig(id="iso", type="iso8583", config=settings.model_dump())],
        security=SecurityConfig(audit=AuditConfig(enabled=True, path=str(tmp_path / "audit.log"))),
    )
    app = Legacy2McpApp(config)
    for bad in ("3032\n3030", ["30", "32"]):
        with pytest.raises(ValueError):
            asyncio.run(
                app._dispatch("iso_decode_message", {"spec": "synthetic", "message_hex": bad})
            )
    audit = app.audit.path.read_text()
    assert "3032" not in audit
    assert "['30', '32']" not in audit
    assert "Arguments failed schema validation." in audit
    app.close()


def test_short_sensitive_values_are_redacted_in_audit(tmp_path):
    settings = _settings(tmp_path)
    config = Legacy2McpConfig(
        server=ServerConfig(name="test"),
        adapters=[AdapterConfig(id="iso", type="iso8583", config=settings.model_dump())],
        security=SecurityConfig(audit=AuditConfig(enabled=True, path=str(tmp_path / "audit.log"))),
    )
    app = Legacy2McpApp(config)
    for bad in ("a", "string"):
        with pytest.raises(ValueError):
            asyncio.run(
                app._dispatch("iso_decode_message", {"spec": "synthetic", "message_hex": bad})
            )
    audit = app.audit.path.read_text()
    assert '"message_hex": "[redacted]"' in audit
    assert "Arguments failed schema validation." in audit
    app.close()


def test_catch_all_handler_re_raises_and_redacts_audit_error(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    config = Legacy2McpConfig(
        server=ServerConfig(name="test"),
        adapters=[AdapterConfig(id="iso", type="iso8583", config=settings.model_dump())],
        security=SecurityConfig(audit=AuditConfig(enabled=True, path=str(tmp_path / "audit.log"))),
    )
    app = Legacy2McpApp(config)

    async def boom(_tool_name, arguments):
        raise RuntimeError(f"unexpected failure: {arguments['message_hex']}")

    monkeypatch.setattr(app._adapters["iso"], "invoke", boom)
    with pytest.raises(RuntimeError):
        asyncio.run(
            app._dispatch("iso_decode_message", {"spec": "synthetic", "message_hex": MESSAGE_HEX})
        )
    audit = app.audit.path.read_text()
    assert MESSAGE_HEX not in audit
    assert "Unexpected error: RuntimeError" in audit
    app.close()
