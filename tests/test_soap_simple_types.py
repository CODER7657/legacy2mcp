"""Offline tests for restricted simple types (enums, lists, unions) in SOAP tools."""

from __future__ import annotations

import asyncio
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import jsonschema
import pytest
from lxml import etree

from legacy2mcp.adapters.soap_adapter import SoapAdapter
from legacy2mcp.config import SoapAdapterSettings
from legacy2mcp.schema.xsd_enumerations import XsdEnumerations

WSDL = """<definitions xmlns="http://schemas.xmlsoap.org/wsdl/"
  xmlns:soap="http://schemas.xmlsoap.org/wsdl/soap/" xmlns:t="urn:t"
  xmlns:x="http://www.w3.org/2001/XMLSchema" {xmlns} targetNamespace="urn:t">
<types><x:schema targetNamespace="urn:t" elementFormDefault="qualified">{top}{types}
<x:element name="Find"><x:complexType><x:sequence>{fields}</x:sequence></x:complexType></x:element>
<x:element name="FindResponse"><x:complexType><x:sequence>
  <x:element name="found" type="x:string"/></x:sequence></x:complexType></x:element>
</x:schema></types>
<message name="i"><part name="parameters" element="t:Find"/></message>
<message name="o"><part name="parameters" element="t:FindResponse"/></message>
<portType name="P"><operation name="Find">
  <input message="t:i"/><output message="t:o"/></operation></portType>
<binding name="B" type="t:P"><soap:binding transport="http://schemas.xmlsoap.org/soap/http"/>
<operation name="Find"><soap:operation soapAction=""/><input><soap:body use="literal"/></input>
<output><soap:body use="literal"/></output></operation></binding>
<service name="S"><port name="Po" binding="t:B"><soap:address location="{url}"/></port></service>
</definitions>"""

RESPONSE = b"""<e:Envelope xmlns:e="http://schemas.xmlsoap.org/soap/envelope/"><e:Body>
<FindResponse xmlns="urn:t"><found>yes</found></FindResponse></e:Body></e:Envelope>"""


@pytest.fixture
def service():
    """A local SOAP endpoint that records the text of every field it's sent."""
    received: list[dict[str, str | None]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            # No entity expansion or network access, even in a test fake.
            parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False)
            body = etree.fromstring(self.rfile.read(int(self.headers["Content-Length"])), parser)
            find = body.find(".//{urn:t}Find")
            received.append({etree.QName(el).localname: el.text for el in find})
            self.send_response(200)
            self.send_header("Content-Type", "text/xml")
            self.send_header("Content-Length", str(len(RESPONSE)))
            self.end_headers()
            self.wfile.write(RESPONSE)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/", received
    server.shutdown()
    server.server_close()


def simple(name: str, base: str, *values: str, facets: str = "") -> str:
    items = "".join(f'<x:enumeration value="{v}"/>' for v in values)
    named = f' name="{name}"' if name else ""
    return (
        f'<x:simpleType{named}><x:restriction base="{base}">{items}{facets}'
        "</x:restriction></x:simpleType>"
    )


def field(name: str, type_name: str, extra: str = "") -> str:
    return f'<x:element name="{name}" type="{type_name}" {extra}/>'


@pytest.fixture
def make(tmp_path):
    adapters = []

    def _make(types: str, fields: str, url="http://127.0.0.1:9/", xmlns="", top=""):
        path = tmp_path / "service.wsdl"
        path.write_text(
            WSDL.format(types=types, fields=fields, url=url, xmlns=xmlns, top=top),
            encoding="utf-8",
        )
        adapter = SoapAdapter("s", SoapAdapterSettings(wsdl_url=str(path)))
        adapters.append(adapter)
        return adapter

    yield _make
    for adapter in adapters:
        adapter.close()


def properties(adapter: SoapAdapter) -> dict:
    (tool,) = adapter.discover_tools()
    return tool.input_schema["properties"]


def test_required_enum_can_be_called(make, service):
    url, received = service
    adapter = make(simple("Status", "x:string", "OPEN", "CLOSED"), field("status", "t:Status"), url)
    (tool,) = adapter.discover_tools()

    assert tool.input_schema["properties"]["status"] == {
        "type": "string",
        "enum": ["OPEN", "CLOSED"],
    }
    assert tool.input_schema["required"] == ["status"]
    jsonschema.validate({"status": "OPEN"}, tool.input_schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"status": "BROKEN"}, tool.input_schema)

    assert asyncio.run(adapter.invoke("s_Find", {"status": "OPEN"})) == {"found": "yes"}
    assert received == [{"status": "OPEN"}]


@pytest.mark.parametrize(
    ("type_def", "expected"),
    [
        (simple("T", "x:string", facets='<x:maxLength value="5"/>'), {"type": "string"}),
        (simple("T", "x:int", facets='<x:minInclusive value="1"/>'), {"type": "integer"}),
        (simple("T", "x:date"), {"type": "string", "format": "date"}),
        (simple("T", "x:boolean"), {"type": "boolean"}),
        (simple("T", "x:int", "1", " 02 "), {"type": "integer", "enum": [1, 2]}),
        (simple("T", "x:decimal", "0.5", "1"), {"type": "number", "enum": [0.5, 1.0]}),
        (simple("T", "x:string", "", " a "), {"type": "string", "enum": ["", " a "]}),
        (simple("T", "x:token", " a  b "), {"type": "string", "enum": ["a b"]}),
        (simple("T", "x:float", "1", "INF"), {"type": "number"}),
        (simple("T", "x:boolean", "true"), {"type": "boolean"}),
        (simple("T", "x:integer", "1" + "0" * 150), {"type": "integer", "enum": [10**150]}),
        (simple("T", "x:string", "a&#10;b"), {"type": "string"}),
        (simple("T", "x:string", "a" * 201), {"type": "string"}),
        (simple("T", "x:string", *map(str, range(501))), {"type": "string"}),
        (simple("T", "x:QName", "t:a"), {"type": "string"}),
        (simple("B", "x:string", "a") + simple("T", "t:B"), {"type": "string", "enum": ["a"]}),
        (
            simple("B", "x:string", "a", "b") + simple("T", "t:B", "b"),
            {"type": "string", "enum": ["b"]},
        ),
    ],
)
def test_restricted_type_maps_to_its_base(make, type_def, expected):
    assert properties(make(type_def, field("f", "t:T")))["f"] == expected


def test_builtin_derived_from_a_mapped_type():
    import zeep.xsd.types.builtins as b

    from legacy2mcp.schema.xsd_to_jsonschema import type_to_jsonschema

    assert type_to_jsonschema(b.NmToken()) == {"type": "string"}
    assert type_to_jsonschema(b.ID()) == {"type": "string"}


def test_type_named_like_a_builtin_is_not_the_builtin(make, service):
    url, received = service
    types = (
        '<x:complexType name="Name"><x:sequence>'
        f'{field("first", "x:string")}</x:sequence></x:complexType>'
        + simple("Date", "x:int")
    )
    adapter = make(types, field("who", "t:Name") + field("day", "t:Date"), url)
    props = properties(adapter)

    assert props["who"]["type"] == "object"
    assert props["who"]["required"] == ["first"]
    assert props["day"] == {"type": "integer"}
    asyncio.run(adapter.invoke("s_Find", {"who": {"first": "Ada"}, "day": 3}))
    assert received[0]["day"] == "3"


def test_repeated_enum_is_an_array(make):
    adapter = make(
        simple("S", "x:string", "a"), field("f", "t:S", 'minOccurs="0" maxOccurs="unbounded"')
    )
    assert properties(adapter)["f"] == {
        "type": "array",
        "items": {"type": "string", "enum": ["a"]},
    }


def test_list_type(make, service):
    url, received = service
    types = simple("S", "x:string", "a", "b") + (
        '<x:simpleType name="L"><x:list itemType="t:S"/></x:simpleType>'
    )
    adapter = make(types, field("f", "t:L"), url)
    assert properties(adapter)["f"] == {
        "type": "array",
        "items": {"type": "string", "enum": ["a", "b"]},
    }
    asyncio.run(adapter.invoke("s_Find", {"f": ["a", "b"]}))
    assert received == [{"f": "a b"}]


@pytest.mark.parametrize(
    ("members", "expected", "value", "sent"),
    [
        ("t:S x:string", {"anyOf": [{"type": "string", "enum": ["a"]}, {"type": "string"}]}, "z", "z"),
        ("x:int x:short", {"type": "integer"}, 5, "5"),
        ("x:int x:string", {"anyOf": [{"type": "integer"}, {"type": "string"}]}, 5, "5"),
        ("x:boolean x:string", {"anyOf": [{"type": "boolean"}, {"type": "string"}]}, True, "true"),
        ("x:float x:double", {"type": "number"}, 1.5, "1.5"),
        ("x:gYear x:string", {"type": "string"}, "2026", "2026"),
        # No common class: zeep writes the value as it is, so only text works.
        ("t:N x:int", {"type": "string"}, "5", "5"),
    ],
)
def test_union_type(make, service, members, expected, value, sent):
    url, received = service
    types = simple("S", "x:string", "a") + (
        '<x:simpleType name="N"><x:union memberTypes="x:int x:short"/></x:simpleType>'
        f'<x:simpleType name="U"><x:union memberTypes="{members}"/></x:simpleType>'
    )
    adapter = make(types, field("f", "t:U"), url)
    assert properties(adapter)["f"] == expected
    asyncio.run(adapter.invoke("s_Find", {"f": value}))
    assert received == [{"f": sent}]


def inline(name: str, simple_type: str) -> str:
    return f'<x:element name="{name}">{simple_type}</x:element>'


def test_inline_enum(make):
    adapter = make("", inline("f", simple("", "x:string", "a", "b")))
    assert properties(adapter)["f"] == {"type": "string", "enum": ["a", "b"]}


def test_inline_types_with_the_same_name_never_refuse_a_valid_value(make):
    # zeep calls both "f", so they can't be told apart.
    other = (
        '<x:element name="Other"><x:complexType><x:sequence>{}</x:sequence>'
        "</x:complexType></x:element>"
    )
    both = make(
        other.format(inline("f", simple("", "x:string", "c"))),
        inline("f", simple("", "x:string", "a")),
    )
    assert sorted(properties(both)["f"]["enum"]) == ["a", "c"]

    open_ended = make(
        other.format(inline("f", simple("", "x:string"))),
        inline("f", simple("", "x:string", "a")),
    )
    assert properties(open_ended)["f"] == {"type": "string"}


def test_enum_from_imported_and_included_schemas(make, tmp_path):
    head = '<x:schema xmlns:x="http://www.w3.org/2001/XMLSchema"'
    status = simple("Status", "x:string", "OPEN")
    (tmp_path / "imported.xsd").write_text(
        f'{head} targetNamespace="urn:other">{status}</x:schema>', encoding="utf-8"
    )
    # Without a targetNamespace: it takes the one of the including schema.
    (tmp_path / "included.xsd").write_text(
        f'{head}>{simple("Kind", "x:string", "A")}</x:schema>', encoding="utf-8"
    )
    adapter = make(
        simple("Status", "x:string", "local"),
        field("a", "o:Status") + field("b", "t:Kind") + field("c", "t:Status"),
        xmlns='xmlns:o="urn:other"',
        top='<x:import namespace="urn:other" schemaLocation="imported.xsd"/>'
        '<x:include schemaLocation="included.xsd"/>',
    )
    props = properties(adapter)
    assert props["a"]["enum"] == ["OPEN"]
    assert props["b"]["enum"] == ["A"]
    assert props["c"]["enum"] == ["local"]


def test_type_that_restricts_itself_does_not_loop():
    root = etree.fromstring(
        '<x:schema xmlns:x="http://www.w3.org/2001/XMLSchema" xmlns:t="urn:t" '
        f'targetNamespace="urn:t">{simple("A", "t:B")}{simple("B", "t:A")}</x:schema>'
    )
    assert XsdEnumerations([root]).values(etree.QName("urn:t", "A")) is None
    assert XsdEnumerations([root]).values(etree.QName("urn:t", "Missing")) is None
    assert XsdEnumerations([root]).values(None) is None


def test_a_chain_of_types_defined_twice_is_read_once_each():
    # Read again for every path to it, this would take 2**40 steps.
    chain = "".join(simple(f"T{i}", f"t:T{i - 1}") for i in range(1, 40))
    root = etree.fromstring(
        '<x:schema xmlns:x="http://www.w3.org/2001/XMLSchema" xmlns:t="urn:t" '
        f'targetNamespace="urn:t">{simple("T0", "x:string", "a")}{chain}</x:schema>'
    )
    assert XsdEnumerations([root, root]).values(etree.QName("urn:t", "T39")) == ["a"]


def test_a_very_long_chain_of_types_keeps_the_operation(make):
    chain = "".join(simple(f"T{i}", f"t:T{i - 1}") for i in range(1, 400))
    adapter = make(simple("T0", "x:string", "a") + chain, field("f", "t:T399"))
    assert properties(adapter)["f"] == {"type": "string"}


def test_elements_named_like_a_builtin_do_not_restrict_it(make, tmp_path):
    names = "".join(inline(n, simple("", "x:string", "zzz")) for n in ("date", "string"))
    (tmp_path / "plain.xsd").write_text(
        f'<x:schema xmlns:x="http://www.w3.org/2001/XMLSchema">{names}</x:schema>',
        encoding="utf-8",
    )
    adapter = make(
        simple("Free", "x:string"),
        field("a", "x:date") + field("b", "x:string") + field("c", "t:Free"),
        top='<x:include schemaLocation="plain.xsd"/>',
    )
    assert properties(adapter) == {
        "a": {"type": "string", "format": "date"},
        "b": {"type": "string"},
        "c": {"type": "string"},
    }


def test_inline_type_that_restricts_the_type_it_is_named_after(make):
    adapter = make(
        simple("Status", "x:string", "OPEN"),
        inline("Status", simple("", "t:Status")) + field("other", "t:Status"),
    )
    props = properties(adapter)
    assert props["Status"]["enum"] == ["OPEN"]
    assert props["other"]["enum"] == ["OPEN"]


def test_each_document_is_downloaded_once():
    schema = (
        '<x:schema xmlns:x="http://www.w3.org/2001/XMLSchema" targetNamespace="urn:other">'
        f'{simple("Status", "x:string", "OPEN")}</x:schema>'
    )
    wsdl = WSDL.format(
        types="",
        fields=field("a", "o:Status"),
        url="http://127.0.0.1:9/",
        xmlns='xmlns:o="urn:other"',
        top='<x:import namespace="urn:other" schemaLocation="other.xsd"/>',
    )
    pages = {"/service.wsdl": wsdl, "/other.xsd": schema}
    requested = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requested.append(self.path)
            body = pages[self.path].encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    adapter = SoapAdapter(
        "s",
        SoapAdapterSettings(wsdl_url=f"http://127.0.0.1:{server.server_port}/service.wsdl"),
    )
    try:
        assert properties(adapter)["a"]["enum"] == ["OPEN"]
    finally:
        adapter.close()
        server.shutdown()
        server.server_close()
    assert sorted(requested) == ["/other.xsd", "/service.wsdl"]
