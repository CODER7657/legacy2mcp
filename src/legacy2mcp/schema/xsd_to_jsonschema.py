"""
Converts zeep's parsed XSD type objects into JSON Schema.

This is the piece that makes the SOAP adapter safe to point an LLM at:
every WSDL operation's parameters get a real, typed JSON Schema, so
`jsonschema.validate()` can reject malformed calls before they ever
reach the SOAP endpoint (see security/validation.py).

zeep represents WSDL types as a small class hierarchy:
  - Builtin simple types (zeep.xsd.types.builtins.*) -- String, Int,
    Boolean, Float, Double, Decimal, Date, DateTime, etc.
  - Restricted simple types -- a new class per type, named after the type
    in the WSDL and derived from the builtin it restricts. zeep drops the
    enumeration values, so they come from schema/xsd_enumerations.py.
  - ListType / UnionType -- xsd:list and xsd:union.
  - ComplexType -- has `.elements`, a list of (name, Element) pairs.
  - An Element wraps a type and carries occurrence info (`max_occurs`,
    `is_optional`).

We walk that structure recursively and produce a plain JSON Schema
dict. Recursion is depth-limited (`_MAX_DEPTH`) because some
real-world enterprise WSDLs have self-referential or very deeply
nested complex types; past that depth we fall back to an open
"any object" schema rather than hanging or recursing forever.
"""

from __future__ import annotations

import math
from typing import Any

from zeep.xsd.types import AnySimpleType, ListType, UnionType

from legacy2mcp.schema.xsd_enumerations import XsdEnumerations

_MAX_DEPTH = 8

# An enum is repeated in every field that uses it and is read by the model, so
# one that is very long or holds more than plain short text is left out. The
# largest found in PayPal's and FedEx's WSDLs has 267 values of up to 86 characters.
_MAX_ENUM_VALUES = 500
_MAX_ENUM_VALUE_LENGTH = 200

# The module zeep puts on every class it creates for a type in the WSDL.
_ZEEP_DYNAMIC_MODULE = "zeep.xsd.dynamic_types"

# Map zeep builtin type class names -> (json_type, format)
_SIMPLE_TYPE_MAP: dict[str, tuple[str, str | None]] = {
    "String": ("string", None),
    "NormalizedString": ("string", None),
    "Token": ("string", None),
    "Name": ("string", None),
    "NCName": ("string", None),
    "Language": ("string", None),
    "AnyURI": ("string", "uri"),
    "QName": ("string", None),
    "Boolean": ("boolean", None),
    "Int": ("integer", None),
    "Integer": ("integer", None),
    "Long": ("integer", None),
    "Short": ("integer", None),
    "Byte": ("integer", None),
    "UnsignedInt": ("integer", None),
    "UnsignedLong": ("integer", None),
    "UnsignedShort": ("integer", None),
    "UnsignedByte": ("integer", None),
    "NonNegativeInteger": ("integer", None),
    "NonPositiveInteger": ("integer", None),
    "PositiveInteger": ("integer", None),
    "NegativeInteger": ("integer", None),
    "Float": ("number", None),
    "Double": ("number", None),
    "Decimal": ("number", None),
    "Date": ("string", "date"),
    "DateTime": ("string", "date-time"),
    "Time": ("string", "time"),
    "Duration": ("string", None),
    "Base64Binary": ("string", "byte"),
    "HexBinary": ("string", None),
    "AnyType": (None, None),  # left untyped on purpose
    "AnySimpleType": (None, None),
}


def _builtin_name(cls: type) -> str | None:
    """
    Name of the zeep builtin that `cls` is, or restricts, if we map it.

    Classes zeep created from the WSDL are skipped: their name is whatever the
    WSDL author chose, and a type called "Name" or "Date" isn't the builtin.
    """
    for base in cls.__mro__:
        if base.__module__ == _ZEEP_DYNAMIC_MODULE:
            continue
        if base.__name__ in _SIMPLE_TYPE_MAP:
            return base.__name__
        if base.__name__ in ("BuiltinType", "ComplexType", "ListType", "UnionType"):
            return None
    return None


def _simple_schema(
    type_obj: Any, enumerations: XsdEnumerations | None = None
) -> dict[str, Any] | None:
    """Return a JSON Schema fragment if `type_obj` is, or restricts, a known builtin type."""
    name = _builtin_name(type(type_obj))
    if name is None:
        return None
    json_type, fmt = _SIMPLE_TYPE_MAP[name]
    if json_type is None:
        return {}  # accept anything
    schema: dict[str, Any] = {"type": json_type}
    if fmt:
        schema["format"] = fmt
    if enumerations is not None:
        values = enumerations.values(getattr(type_obj, "qname", None))
        allowed = _enum_values(values, name, json_type) if values else None
        if allowed:
            schema["enum"] = allowed
    return schema


def _enum_values(values: list[str], builtin: str, json_type: str) -> list[Any] | None:
    """Convert enumeration values, which are XML text, to the JSON type of the field."""
    # A QName's prefix only means something inside the XSD, and XSD doesn't
    # allow an enumeration on a boolean.
    if builtin in ("QName", "Boolean") or len(values) > _MAX_ENUM_VALUES:
        return None
    if any(len(v) > _MAX_ENUM_VALUE_LENGTH or not v.isprintable() for v in values):
        return None
    if builtin not in ("String", "NormalizedString"):
        values = [" ".join(value.split()) for value in values]
    converted: list[Any] = list(values)
    try:
        if json_type == "integer":
            converted = [int(v) for v in values]
        elif json_type == "number":
            converted = [float(v) for v in values]
            if not all(map(math.isfinite, converted)):  # INF and NaN aren't JSON
                return None
    except ValueError:
        return None
    return list(dict.fromkeys(converted))


def _list_schema(
    type_obj: ListType, depth: int, enumerations: XsdEnumerations | None
) -> dict[str, Any] | None:
    # zeep loses the item type of a restricted xsd:list and can't send one.
    if not isinstance(type_obj.item_type, AnySimpleType):
        return None
    return {
        "type": "array",
        "items": type_to_jsonschema(type_obj.item_type, depth, enumerations),
    }


def _union_schema(
    type_obj: UnionType, depth: int, enumerations: XsdEnumerations | None
) -> dict[str, Any]:
    members = [type_to_jsonschema(t, depth, enumerations) for t in type_obj.item_types]
    # zeep formats the value with the class all members share. Without one it
    # writes the value as is, so only text is safe to accept.
    members = [
        {"type": "string"}
        if m.get("type") == "object" or (type_obj.item_class is None and m.get("type") != "string")
        else m
        for m in members
    ]
    unique = [m for i, m in enumerate(members) if m not in members[:i]]
    return unique[0] if len(unique) == 1 else {"anyOf": unique}


def element_to_jsonschema(
    element: Any, depth: int = 0, enumerations: XsdEnumerations | None = None
) -> dict[str, Any]:
    """
    Convert a single zeep Element (has .type, .is_optional, .max_occurs)
    into a JSON Schema fragment, applying array wrapping when the
    element can repeat (maxOccurs > 1 or "unbounded").
    """
    base = type_to_jsonschema(element.type, depth, enumerations)

    max_occurs = getattr(element, "max_occurs", 1)
    is_array = max_occurs == "unbounded" or (isinstance(max_occurs, int) and max_occurs > 1)
    if is_array:
        return {"type": "array", "items": base}
    return base


def type_to_jsonschema(
    type_obj: Any, depth: int = 0, enumerations: XsdEnumerations | None = None
) -> dict[str, Any]:
    """
    Convert a zeep xsd type object (builtin or restricted simple type, list,
    union or ComplexType) into a JSON Schema fragment.
    """
    if depth > _MAX_DEPTH:
        return {"type": "object", "description": "Nested type truncated (max depth reached)."}

    simple = _simple_schema(type_obj, enumerations)
    if simple is None and isinstance(type_obj, ListType):
        simple = _list_schema(type_obj, depth, enumerations)
    if simple is None and isinstance(type_obj, UnionType):
        simple = _union_schema(type_obj, depth, enumerations)
    if simple is not None:
        return simple

    # Complex type: has a `.elements` list of (name, Element) pairs.
    elements = getattr(type_obj, "elements", None)
    if elements is not None:
        properties: dict[str, Any] = {}
        required: list[str] = []
        for name, el in elements:
            properties[name] = element_to_jsonschema(el, depth + 1, enumerations)
            if not getattr(el, "is_optional", False):
                required.append(name)
        schema: dict[str, Any] = {"type": "object", "properties": properties}
        if required:
            schema["required"] = required
        schema["additionalProperties"] = False
        return schema

    # Fallback for anything we don't recognize (xsd:any, extension
    # types zeep couldn't fully resolve, etc.) -- accept any object
    # rather than silently dropping the field.
    return {"type": "object", "description": f"Unrecognized XSD type: {type(type_obj).__name__}"}


def operation_input_schema(
    operation: Any, enumerations: XsdEnumerations | None = None
) -> dict[str, Any]:
    """
    Build the top-level JSON Schema for a WSDL operation's input
    message. Each top-level element/param becomes a schema property,
    mirroring how you'd call `client.service.OperationName(param=...)`
    with zeep.
    """
    body_type = operation.input.body.type
    return type_to_jsonschema(body_type, enumerations=enumerations)


def operation_output_schema(
    operation: Any, enumerations: XsdEnumerations | None = None
) -> dict[str, Any]:
    """Build the JSON Schema describing what an operation returns (informational only)."""
    if operation.output is None or operation.output.body is None:
        return {"type": "null"}
    return type_to_jsonschema(operation.output.body.type, enumerations=enumerations)
