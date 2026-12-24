"""
Reads the `xsd:enumeration` values of simple types from WSDL/XSD documents.

zeep parses a restricted simple type but doesn't keep its enumeration values,
so the SOAP adapter hands the documents zeep loaded to this module, and
`xsd_to_jsonschema` looks a type up by the qualified name zeep gave it.

zeep names an inline (anonymous) simple type after the element it's declared
in, so one name can stand for several types. When that happens the values are
merged, and if any of those types has no enumeration, the name gets none. A
schema that allows too much is still checked by the service. One that allows
too little would refuse a valid call.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

_XSD_NAMESPACE = "http://www.w3.org/2001/XMLSchema"
_XSD = f"{{{_XSD_NAMESPACE}}}"

# How many restrictions of restrictions to follow. Real WSDLs have a few.
_MAX_BASES = 50

# (namespace, local name). The namespace is None for a schema without a
# targetNamespace, which takes the one of the schema that includes it.
_Key = tuple[str | None, str]


class XsdEnumerations:
    """Enumeration values by the qualified name of the simple type."""

    def __init__(self, documents: Iterable[Any] = ()) -> None:
        self._named: dict[_Key, list[Any]] = {}
        self._inline: dict[_Key, list[Any]] = {}
        self._bases: dict[_Key, list[str] | None] = {}
        for root in documents:
            for schema in root.iter(f"{_XSD}schema"):
                namespace = schema.get("targetNamespace")
                for node in schema.iter(f"{_XSD}simpleType"):
                    name, types = node.get("name"), self._named
                    if name is None:
                        name, types = node.getparent().get("name", "Anonymous"), self._inline
                    types.setdefault((namespace, name.strip()), []).append(node)

    def values(self, qname: Any) -> list[str] | None:
        """The values allowed for the type `qname` (an lxml QName), or None."""
        if qname is None or qname.namespace == _XSD_NAMESPACE:
            return None
        key = (qname.namespace, qname.localname)
        return self._merge(_find(self._named, key) + _find(self._inline, key), 0)

    def _merge(self, nodes: list[Any], depth: int) -> list[str] | None:
        merged: dict[str, None] = {}
        for node in nodes:
            values = self._node_values(node, depth)
            if values is None:
                return None
            merged.update(dict.fromkeys(values))
        return list(merged) or None

    def _node_values(self, node: Any, depth: int) -> list[str] | None:
        restriction = node.find(f"{_XSD}restriction")
        if restriction is None or depth > _MAX_BASES:  # a list or a union, or too deep
            return None
        values = [item.get("value", "") for item in restriction.findall(f"{_XSD}enumeration")]
        if values:
            return values
        # No values of its own: a restriction keeps the ones of its base type.
        base = restriction.get("base")
        if base is None:
            inline = restriction.find(f"{_XSD}simpleType")
            return None if inline is None else self._node_values(inline, depth + 1)
        prefix, _, name = base.strip().rpartition(":")
        key = (restriction.nsmap.get(prefix or None), name)
        if key[0] == _XSD_NAMESPACE:
            return None
        if key not in self._bases:
            self._bases[key] = None  # what a type that restricts itself gets
            self._bases[key] = self._merge(_find(self._named, key), depth + 1)
        return self._bases[key]


def _find(types: dict[_Key, list[Any]], key: _Key) -> list[Any]:
    nodes = types.get(key, [])
    return nodes if key[0] is None else nodes + types.get((None, key[1]), [])
