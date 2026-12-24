"""Read-only ISO 8583 capture decoder.

The adapter never talks to a card switch: there is no socket, no client and no
send path. It loads explicitly allowlisted local spec files, decodes a hex
capture with the optional ``pyiso8583`` package, and masks sensitive fields
before anything is returned.

Spec files are local JSON documents. They carry the pyiso8583 field table plus
optional metadata:

``{
  "description": "synthetic test spec",
  "length_prefix": "none",
  "sensitive_fields": ["48"],
  "iso8583": {"h": {...}, "p": {...}, "t": {...}, ...}
}``

``length_prefix`` can be ``none``, ``2byte_binary`` (two-byte big-endian length
before the message) or ``4digit_ascii`` (four ASCII decimal digits before the
message). The built-in sensitive fields are always masked, and spec/config
entries can only add to that set. ``pyiso8583`` is imported lazily inside
``invoke()`` so tool discovery works without the optional package.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError, field_validator, model_validator

from legacy2mcp.adapters.base import AdapterError, BaseAdapter, ToolDefinition
from legacy2mcp.config import (
    ISO8583_DEFAULT_SENSITIVE_FIELDS,
    Iso8583AdapterSettings,
    Iso8583SpecSettings,
)

logger = logging.getLogger("legacy2mcp.iso8583")

LengthPrefix = Literal["none", "2byte_binary", "4digit_ascii"]
_HEX_MESSAGE_RE = re.compile(r"^(?:[0-9a-fA-F]{2})+$")
_FIELD_ID_RE = re.compile(r"^[1-9][0-9]{0,2}$")
_PARTIAL_MASK_FIELDS = frozenset({"2", "35", "36", "45"})


def _normalize_field_ids(values: Any) -> list[str]:
    if values is None:
        return []
    if not isinstance(values, (list, tuple, set)):
        raise ValueError("sensitive_fields must be a list of ISO 8583 field numbers")
    normalized: list[str] = []
    for value in values:
        field = str(value).strip()
        if not _FIELD_ID_RE.fullmatch(field):
            raise ValueError(f"sensitive_fields entry '{value}' must be an ISO 8583 field number")
        normalized.append(field)
    return list(dict.fromkeys(normalized))


class Iso8583SpecFile(BaseModel):
    """Validated contents of one local ISO 8583 spec file."""

    model_config = {"extra": "forbid"}

    description: str = ""
    length_prefix: LengthPrefix = "none"
    sensitive_fields: list[str] = Field(default_factory=list)
    iso8583: dict[str, dict[str, Any]]

    @model_validator(mode="before")
    @classmethod
    def _accept_spec_alias(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        if "iso8583" not in data:
            if "spec" in data:
                data = dict(data)
                data["iso8583"] = data.pop("spec")
            elif "p" in data and "t" in data:
                # Also accept a bare pyiso8583 spec; metadata stays at defaults.
                data = {"iso8583": data}
        return data

    @field_validator("sensitive_fields", mode="before")
    @classmethod
    def _normalize_sensitive_fields(cls, values: Any) -> list[str]:
        return _normalize_field_ids(values)

    @model_validator(mode="after")
    def _validate_table(self) -> Iso8583SpecFile:
        if not self.iso8583:
            raise ValueError("iso8583 must contain a non-empty field table")
        for required in ("h", "p", "t"):
            if required not in self.iso8583:
                raise ValueError(f"iso8583 table is missing required field entry '{required}'")
        for field, definition in self.iso8583.items():
            if not isinstance(field, str) or not field:
                raise ValueError("iso8583 field names must be non-empty strings")
            if not isinstance(definition, dict):
                raise ValueError(f"iso8583 field '{field}' must be an object")
            for key in ("data_enc", "len_enc", "len_type", "max_len"):
                if key not in definition:
                    raise ValueError(f"iso8583 field '{field}' is missing '{key}'")
            if not isinstance(definition["data_enc"], str) or not definition["data_enc"]:
                raise ValueError(f"iso8583 field '{field}' has an invalid data_enc")
            if not isinstance(definition["len_enc"], str) or not definition["len_enc"]:
                raise ValueError(f"iso8583 field '{field}' has an invalid len_enc")
            len_type = definition["len_type"]
            if (
                isinstance(len_type, bool)
                or not isinstance(len_type, int)
                or not 0 <= len_type <= 4
            ):
                raise ValueError(f"iso8583 field '{field}' has an invalid len_type")
            max_len = definition["max_len"]
            if isinstance(max_len, bool) or not isinstance(max_len, int) or max_len < 0:
                raise ValueError(f"iso8583 field '{field}' has an invalid max_len")
        unknown = sorted(set(self.sensitive_fields) - set(self.iso8583))
        if unknown:
            raise ValueError(
                f"sensitive_fields references unknown iso8583 field(s): {', '.join(unknown)}"
            )
        return self


@dataclass(frozen=True)
class _LoadedSpec:
    name: str
    description: str
    length_prefix: LengthPrefix
    sensitive_fields: frozenset[str]
    iso8583: dict[str, dict[str, Any]]


def load_iso8583_spec(settings: Iso8583SpecSettings, max_spec_bytes: int) -> _LoadedSpec:
    """Read and validate one allowlisted spec file. Failures never include file bytes."""
    path = Path(settings.path).expanduser()
    try:
        if path.is_dir():
            raise AdapterError(f"ISO 8583 spec '{settings.name}' path is a directory, not a file.")
        with path.open("rb") as handle:
            raw = handle.read(max_spec_bytes + 1)
    except AdapterError:
        raise
    except OSError as exc:
        message = f"Could not read ISO 8583 spec '{settings.name}'."
        if exc.strerror:
            message += f" {exc.strerror}."
        raise AdapterError(message) from exc
    if len(raw) > max_spec_bytes:
        raise AdapterError(
            f"ISO 8583 spec '{settings.name}' is larger than max_spec_bytes ({max_spec_bytes})."
        )
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AdapterError(f"ISO 8583 spec '{settings.name}' is not valid UTF-8 JSON.") from exc
    try:
        spec_file = Iso8583SpecFile.model_validate(parsed)
    except ValidationError as exc:
        detail = exc.errors()[0].get("msg", "invalid spec") if exc.errors() else "invalid spec"
        raise AdapterError(f"ISO 8583 spec '{settings.name}' is invalid: {detail}.") from exc

    sensitive = set(ISO8583_DEFAULT_SENSITIVE_FIELDS)
    if spec_file.sensitive_fields:
        sensitive.update(spec_file.sensitive_fields)
    description = spec_file.description or settings.description
    return _LoadedSpec(
        name=settings.name,
        description=description,
        length_prefix=spec_file.length_prefix,
        sensitive_fields=frozenset(sensitive),
        iso8583=spec_file.iso8583,
    )


def _mask_value(field: str, value: Any) -> str:
    """Hide a sensitive value; keep only the last four characters for PAN/track fields."""
    text = value if isinstance(value, str) else str(value)
    if not text:
        return text
    if field in _PARTIAL_MASK_FIELDS and len(text) > 4:
        return "*" * (len(text) - 4) + text[-4:]
    return "*" * len(text)


class Iso8583Adapter(BaseAdapter):
    adapter_type = "iso8583"

    def __init__(self, adapter_id: str, settings: Iso8583AdapterSettings):
        super().__init__(adapter_id, settings.model_dump())
        self.settings = settings
        self._specs = {
            spec.name: load_iso8583_spec(spec, settings.max_spec_bytes) for spec in settings.specs
        }
        # Config-level sensitive fields are an extension. The built-in and
        # spec-file lists are always applied, so config can only add entries.
        config_sensitive = set(settings.sensitive_fields)
        if config_sensitive:
            self._specs = {
                name: _LoadedSpec(
                    name=loaded.name,
                    description=loaded.description,
                    length_prefix=loaded.length_prefix,
                    sensitive_fields=frozenset(set(loaded.sensitive_fields) | config_sensitive),
                    iso8583=loaded.iso8583,
                )
                for name, loaded in self._specs.items()
            }
        self._tool_name = f"{adapter_id}_decode_message"

    def discover_tools(self) -> list[ToolDefinition]:
        names = list(self._specs)
        lengths = [spec.length_prefix for spec in self._specs.values()]
        spec_details = [
            {
                "name": name,
                "description": loaded.description,
                "length_prefix": loaded.length_prefix,
            }
            for name, loaded in self._specs.items()
        ]
        described = [
            f"{entry['name']}: {entry['description']}"
            for entry in spec_details
            if entry["description"]
        ]
        description = (
            f"Decode one captured ISO 8583 message using an allowlisted local spec "
            f"(adapter: {self.adapter_id}). Read-only: there is no network or send path; "
            f"PAN, track data, PIN block, EMV data and other spec-sensitive fields are masked."
        )
        if described:
            description += " Configured specs: " + "; ".join(described) + "."
        return [
            ToolDefinition(
                name=self._tool_name,
                description=description,
                input_schema={
                    "type": "object",
                    "properties": {
                        "spec": {
                            "type": "string",
                            "enum": names,
                            "description": "Allowlisted ISO 8583 spec name.",
                        },
                        "message_hex": {
                            "type": "string",
                            "pattern": "^(?:[0-9a-fA-F]{2})+$",
                            "minLength": 2,
                            "maxLength": self.settings.max_message_bytes * 2,
                            "description": (
                                "Hex-encoded captured ISO 8583 message. Include the spec's "
                                "declared length prefix when length_prefix is not 'none'."
                            ),
                        },
                    },
                    "required": ["spec", "message_hex"],
                    "additionalProperties": False,
                },
                output_schema={
                    "type": "object",
                    "properties": {
                        "spec": {"type": "string"},
                        "mti": {"type": "string"},
                        "fields": {"type": "object"},
                        "masked_fields": {"type": "array", "items": {"type": "string"}},
                        "length_prefix": {"type": "string"},
                    },
                    "required": ["spec", "mti", "fields", "masked_fields", "length_prefix"],
                },
                metadata={
                    "adapter_type": self.adapter_type,
                    "adapter_id": self.adapter_id,
                    "side_effect": "read",
                    "write": False,
                    "operation": "decode_message",
                    "audit_log_arguments": ["spec"],
                    "length_prefixes": lengths,
                    "specs": spec_details,
                },
            )
        ]

    @staticmethod
    def _strip_length_prefix(raw: bytes, prefix: LengthPrefix) -> bytes:
        if prefix == "none":
            return raw
        if prefix == "2byte_binary":
            if len(raw) < 2:
                raise AdapterError(
                    "ISO 8583 message is too short to contain its 2-byte binary length prefix."
                )
            declared = int.from_bytes(raw[:2], "big")
            body = raw[2:]
        else:
            if len(raw) < 4:
                raise AdapterError(
                    "ISO 8583 message is too short to contain its 4-digit ASCII length prefix."
                )
            prefix_bytes = raw[:4]
            if not re.fullmatch(rb"[0-9]{4}", prefix_bytes):
                raise AdapterError("ISO 8583 message's length prefix must be four ASCII digits.")
            declared = int(prefix_bytes.decode("ascii"))
            body = raw[4:]
        if declared != len(body):
            raise AdapterError(
                f"ISO 8583 length prefix declares {declared} bytes but message body has {len(body)}."
            )
        if not body:
            raise AdapterError("ISO 8583 message body is empty.")
        return body

    def _format_decoded(self, spec: _LoadedSpec, decoded: dict[str, Any]) -> dict[str, Any]:
        fields: dict[str, Any] = {}
        masked: list[str] = []
        for key, value in decoded.items():
            if key in {"h", "p", "t", "1", "65"}:
                continue
            text = value if isinstance(value, str) else str(value)
            if key in spec.sensitive_fields:
                fields[key] = _mask_value(key, text)
                masked.append(key)
            else:
                fields[key] = text
        mti = decoded.get("t", "")
        return {
            "spec": spec.name,
            "mti": mti if isinstance(mti, str) else str(mti),
            "fields": fields,
            "masked_fields": sorted(masked, key=lambda item: (len(item), item)),
            "length_prefix": spec.length_prefix,
        }

    async def invoke(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        if tool_name != self._tool_name:
            raise AdapterError(f"Unknown tool '{tool_name}' for adapter '{self.adapter_id}'.")
        spec_name = arguments.get("spec")
        if not isinstance(spec_name, str) or spec_name not in self._specs:
            raise AdapterError("Unknown or missing ISO 8583 spec name.")
        spec = self._specs[spec_name]

        raw_hex = arguments.get("message_hex")
        if not isinstance(raw_hex, str) or not _HEX_MESSAGE_RE.fullmatch(raw_hex):
            raise AdapterError("message_hex must be an even-length hexadecimal string.")
        if len(raw_hex) > self.settings.max_message_bytes * 2:
            raise AdapterError(
                f"message_hex is over max_message_bytes ({self.settings.max_message_bytes})."
            )
        try:
            raw = bytes.fromhex(raw_hex)
        except ValueError:
            raise AdapterError("message_hex must be an even-length hexadecimal string.") from None
        if len(raw) > self.settings.max_message_bytes:
            raise AdapterError(
                f"message is {len(raw)} bytes, over max_message_bytes ({self.settings.max_message_bytes})."
            )

        payload = self._strip_length_prefix(raw, spec.length_prefix)
        try:
            import iso8583
        except ImportError as exc:
            raise AdapterError(
                "The ISO 8583 adapter needs pyiso8583: pip install 'legacy2mcp[iso8583]'"
            ) from exc

        try:
            decoded, _encoded = iso8583.decode(payload, spec.iso8583)
        except Exception as exc:
            if isinstance(exc, iso8583.DecodeError):
                field = getattr(exc, "field", "") or "unknown"
                position = getattr(exc, "pos", "?")
                detail = getattr(exc, "msg", "decode failed")
                raise AdapterError(
                    f"ISO 8583 decode failed at field {field}, position {position}: {detail}."
                ) from None
            raise AdapterError("ISO 8583 decode failed.") from None
        if not isinstance(decoded, dict):
            raise AdapterError("ISO 8583 decode returned an unexpected result.")
        return self._format_decoded(spec, decoded)
