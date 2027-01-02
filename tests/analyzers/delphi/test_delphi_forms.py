"""Synthetic Delphi form streams. No component code is loaded."""

from dataclasses import asdict
from random import Random
from struct import pack

import pytest

from legacy2mcp.analysis.analyzers.delphi.forms import (
    Component,
    FormFile,
    Property,
    Value,
    read_form,
)

from ..growth import assert_linear


def short(data):
    return bytes([len(data)]) + data


def binary(props=b"", children=b"", prefix=b""):
    return b"TPF0" + prefix + short(b"TMain") + short(b"Main") + props + b"\0" + children + b"\0"


def resource(data, size=None):
    return b"\xff\x0a\x00MAIN\0\x30\x10" + pack("<I", len(data) if size is None else size) + data


def root(raw):
    form = read_form(raw)
    assert form.errors == []
    assert form.root is not None
    return form.root


_TEXT = b"""inherited Main: TMain [2]
  Caption = 'It''s'#13#10 +
    #$41
  Actions = <item OnClick = Run end item end>
  Options = [One, Two]
  SQL.Strings = ('a' 'b')
  Data = {00 FF}
  inline Panel: TPanel
    object TLabel end
  end
end"""
_BINARY = binary(
    short(b"Caption")
    + b"\x06"
    + short(b"It's\r\nA")
    + short(b"Actions")
    + b"\x0e\x02\x00\x01"
    + short(b"OnClick")
    + b"\x07"
    + short(b"Run")
    + b"\0\x01\0\0"
    + short(b"Options")
    + b"\x0b"
    + short(b"One")
    + short(b"Two")
    + b"\0"
    + short(b"SQL.Strings")
    + b"\x01\x06\x01a\x06\x01b\0"
    + short(b"Data")
    + b"\x0a\x02\0\0\0\x00\xff",
    children=b"\xf4" + short(b"TPanel") + short(b"Panel") + b"\0" + short(b"TLabel") + b"\0" * 4,
    prefix=b"\xf3\x03\x02\0",
)


@pytest.mark.parametrize("raw", [_BINARY, resource(_BINARY)])
def test_same_tree_except_lines(raw):
    def without_lines(pairs):
        return {key: val for key, val in pairs if key != "line"}

    text = root(_TEXT)
    assert not read_form(_TEXT).binary
    assert read_form(raw).binary
    assert asdict(text, dict_factory=without_lines) == asdict(root(raw), dict_factory=without_lines)
    assert [(c.how, c.name, c.type, c.line) for c in text.walk()] == [
        ("inherited", "Main", "TMain", 1),
        ("inline", "Panel", "TPanel", 8),
        ("object", "", "TLabel", 9),
    ]
    assert text.get("Caption") == Value("text", "It's\r\nA", line=2)
    assert text.get("Data") == Value("data", line=7)
    assert text.get("Actions").parts == [[Property("OnClick", Value("name", "Run", line=4), 4)], []]


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig", "utf-16", "cp1252", "utf-16-be"])
def test_encoding_and_line_numbers(encoding):
    data = "object T\rFont.Name =\r\n '€é'\nData = {FF\r00}\r\nobject B end\nend".encode(encoding)
    if encoding == "utf-16-be":
        data = b"\xfe\xff" + data
    form = root(data)
    assert form.properties == [
        Property("Font.Name", Value("text", "€é", line=3), 2),
        Property("Data", Value("data", line=4), 4),
    ]
    assert form.children == [Component("object", "", "B", 6)]


def test_names_order_duplicates_and_walk():
    form = root(b"""OBJECT T OnClick = btnSaveClick onCLICK = DM.Query1 Flag = True
        object A object B end end object C end END""")
    assert form.properties == [
        Property("OnClick", Value("name", "btnSaveClick", line=1), 1),
        Property("onCLICK", Value("name", "DM.Query1", line=1), 1),
        Property("Flag", Value("name", "True", line=1), 1),
    ]
    assert form.get("onclick") is form.properties[1].value
    assert form.get("missing") is None
    assert [c.type for c in form.walk()] == ["T", "A", "B", "C"]


def test_literals_and_nested_collections():
    form = root(b"""object T P = <item Q = <item X = [] end> end>
        L = ('' '''', #65'b'
        #66, (1)) S = [a,
        B] E = <> D = {} end""")
    inner = Value("items", parts=[[Property("X", Value("set", line=1), 1)]], line=1)
    assert form.get("P") == Value("items", parts=[[Property("Q", inner, 1)]], line=1)
    assert form.get("L").items == [Value("text", s, line=2) for s in ("", "'", "Ab")] + [
        Value("text", "B", line=3),
        Value("list", items=[Value("number", "1", line=3)], line=3),
    ]
    assert form.get("S").items == [Value("name", "a", line=3), Value("name", "B", line=4)]
    assert form.get("E") == Value("items", line=4)
    assert form.get("D") == Value("data", line=4)


def test_numbers_as_written():
    numbers = ["+12", "-42", "$1F", "-$0f", "+.125E-1", "1.5s", "-12.34c", "38455d"]
    form = root(("object T P = (" + " ".join(numbers) + ") end").encode())
    assert form.get("P").items == [Value("number", s, line=1) for s in numbers]


@pytest.mark.parametrize(
    ("encoded", "expected"),
    [
        (b"\x00", Value("name", "nil")),
        (b"\x01\x02\x01\0", Value("list", items=[Value("number", "1")])),
        (b"\x02\xff", Value("number", "-1")),
        (b"\x03" + pack("<h", -257), Value("number", "-257")),
        (b"\x04" + pack("<i", 70000), Value("number", "70000")),
        (b"\x05" + pack("<QH", 3 << 62, 0xBFFF), Value("number", "-1.5")),
        (b"\x06\x01A", Value("text", "A")),
        (b"\x07\x01A", Value("name", "A")),
        (b"\x08", Value("name", "False")),
        (b"\x09", Value("name", "True")),
        (b"\x0a\x03\0\0\0abc", Value("data")),
        (b"\x0b\x01A\0", Value("set", items=[Value("name", "A")])),
        (b"\x0c\x01\0\0\0\x80", Value("text", "€")),
        (b"\x0d", Value("name", "nil")),
        (
            b"\x0e\x01\x01X\x0e\x01\0\0\0\0",
            Value("items", parts=[[Property("X", Value("items", parts=[[]]), 0)]]),
        ),
        (b"\x0f" + pack("<f", 1.25), Value("number", "1.25")),
        (b"\x10" + pack("<q", -42), Value("number", "-0.0042")),
        (b"\x11" + pack("<d", 123.5), Value("number", "123.5")),
        (b"\x12\x02\0\0\0" + "😀".encode("utf-16-le"), Value("text", "😀")),
        (b"\x13" + pack("<q", -(2**63)), Value("number", str(-(2**63)))),
        (b"\x14\x02\0\0\0\xc3\xa9", Value("text", "é")),
        (b"\x15" + pack("<d", -0.125), Value("number", "-0.125")),
    ],
)
def test_binary_values(encoded, expected):
    assert root(binary(short(b"P") + encoded)).properties == [Property("P", expected, 0)]


@pytest.mark.parametrize(
    "data", [_TEXT, _TEXT.decode().encode("utf-16"), _BINARY, resource(_BINARY)]
)
def test_every_truncation(data):
    root(data)
    for i in range(len(data)):
        assert read_form(data[:i]).errors, i


def test_damage_preserves_prefix():
    for raw in (_TEXT[:-10], _BINARY[:-3], resource(_BINARY)[:-3]):
        form = read_form(raw)
        assert form.errors
        assert [c.type for c in form.root.walk()] == ["TMain", "TPanel", "TLabel"]
        assert form.root.get("Caption").text == "It's\r\nA"


def test_empty_and_trailing():
    assert read_form(b"") == FormFile(None, False, [(1, "empty file")])
    assert root(_TEXT + b"\0 \r\n\0") == root(_TEXT)
    assert read_form(_TEXT + b"\nend").errors == [(12, "trailing data after root component")]
    assert read_form(_BINARY + b"\0").errors == [(0, "trailing data after root component")]


@pytest.mark.parametrize(
    "suffix",
    [
        b"{0}",
        b"{GG}",
        b"#1114112",
        b"#" + b"9" * 20000,
        b"'x'+4",
        b"'oops\n'",
        b"[A,]",
        b"(1]",
        b"<item end",
        b"Other = 1",
        b"@",
    ],
)
def test_damaged_text(suffix):
    result = read_form(b"object T\nPasswordSecret = " + suffix + b" end")
    assert result.errors
    assert "Secret" not in str(result.errors)


@pytest.mark.parametrize(
    "data",
    [
        resource(_BINARY, 0xFFFFFFFF),
        resource(_BINARY, 1),
        b"\xff\x0a\0X\0xx",
        binary(prefix=b"\xf2\xff"),
        binary(b"\xff"),
        binary(b"\x01P\xff"),
        binary(b"\x01P\x0e\x09"),
        binary(b"\x01P\x14\x01\0\0\0\xff"),
    ],
)
def test_binary_errors(data):
    assert read_form(data).errors


@pytest.mark.parametrize("tag", [10, 12, 18, 20])
def test_false_lengths(tag):
    raw = binary(short(b"Secret") + bytes([tag]) + b"\xff" * 4)
    assert read_form(raw).errors == [(0, "unexpected end of stream")]


@pytest.mark.parametrize("count", [200, 201])
def test_depth_limit(count):
    n = count - 1
    for data in [
        b"object T " * count + b"end " * count,
        b"TPF0" + b"\x01T\0\0" * count + b"\0" * count,
        b"object T P=" + b"(" * n + b")" * n + b" end",
        b"object T " + b"P=<item " * n + b"end>" * n + b" end",
        binary(b"\x01P" + b"\x01" * n + b"\0" * n),
        binary(b"\x01P\x0e\x01" * n + b"\0\0" * n),
    ]:
        form = read_form(data)
        assert form.errors == (
            [] if count == 200 else [(0 if form.binary else 1, "nesting exceeds 200")]
        )


def test_error_omits_secret_and_preserves_last_complete_property():
    form = read_form(b"object T\nEnabled = True\nPassword = 'secret-123")
    assert form.errors == [(3, "unterminated string")]
    assert form.root.properties == [Property("Enabled", Value("name", "True", line=2), 2)]


def test_random_damage():
    rng = Random(71)
    for _ in range(1000):
        noise = rng.randbytes(rng.randrange(1, 128))
        for data in (noise, b"TPF0" + noise):
            assert read_form(data).errors
        source = rng.choice([_TEXT, _BINARY])
        pos = rng.randrange(len(source))
        assert isinstance(read_form(source[:pos] + noise + source[pos:]), FormFile)


@pytest.mark.parametrize(
    ("prefix", "piece"),
    [
        (b"object T P='", b"''"),
        (b"object T P=", b"'x'+\n"),
        (b"object T P=#", b"9"),
        (b"\xff\x0a\0", b"A"),
        (b"TPF0\x01T\0", b"\x01P\x09"),
        (b"TPF0\x01T\0\0", b"\x01C\0\0\0"),
        (b"object T P={", b"af"),
        (b"object T P=(", b"0 "),
        (b"object T P=[A", b",A"),
        (b"object T P=<", b"item end "),
        (b"object T ", b"object C end "),
        (b"TPF0\x01T\0\x01P\x01", b"\x02\x01"),
        (b"TPF0\x01T\0\x01P\x0e", b"\x01\0"),
        (b"TPF0\x01T\0\x01P\x0b", b"\x01A"),
        (b"object T P=", b"("),
        (b"object T ", b"P=<item "),
        (b"", b"object T "),
    ],
)
def test_unclosed_linear_time(prefix, piece):
    def read(data):
        assert read_form(data).errors

    assert_linear(lambda n: prefix + piece * n, read, 100_000)
