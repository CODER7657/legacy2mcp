"""Tests for stripping userinfo from the URL at the start of a text."""

from __future__ import annotations

import pytest

from legacy2mcp._url_userinfo import strip_url_userinfo

# (input, expected) pairs. Each row also checks idempotency: feeding the
# expected output back through the function returns it unchanged.
ROWS = [
    ("https://alex:FAKE_PW@example.test/charge", "https://example.test/charge"),
    ("https://[REDACTED]@example.test/charge", "https://example.test/charge"),
    ("http://alex@example.test", "http://example.test"),
    ("http://alex:@example.test", "http://example.test"),
    ("https://:FAKE_PW@example.test", "https://example.test"),
    ("https://@example.test", "https://example.test"),
    ("https://alex:a@b@@example.test/pay", "https://example.test/pay"),
    ("https://a%40b:p%3A%40@example.test/a%40b", "https://example.test/a%40b"),
    ("HTTPS://alex:pw@Example.Test:8443/p?#", "HTTPS://Example.Test:8443/p?#"),
    ("https://alex:pw@[2001:db8::1]:443/p", "https://[2001:db8::1]:443/p"),
    ("https://alex:pw@example.test/a@b?q=x@y#z@t", "https://example.test/a@b?q=x@y#z@t"),
    ("https://example.test?q=alex:pw@other.test#f@g", "https://example.test?q=alex:pw@other.test#f@g"),
    ("https://example.test#alex:pw@other.test", "https://example.test#alex:pw@other.test"),
    ("https://{}:{@host", "https://host"),
    ("https://{user}:{pw}@host", "https://host"),
    ("https://alex:pw@[::1/charge", "https://[::1/charge"),
    ("https://[::1/charge", "https://[::1/charge"),
    ("https://alex:pw@/charge", "https:///charge"),
    ("wss://alex:pw@host/socket", "wss://host/socket"),
    ("/people/alex@example.test", "/people/alex@example.test"),
    ("//alex:pw@host/p", "//alex:pw@host/p"),
    ("postgresql://alex:pw@db.test/app", "postgresql://db.test/app"),
    ("amqp://alex:pw@broker.test:5672/queue", "amqp://broker.test:5672/queue"),
    ("mongodb://alex:pw@db.test/app", "mongodb://db.test/app"),
    ("redis://alex:pw@cache.test/0", "redis://cache.test/0"),
    ("x+v1.ext-test://alex:pw@host", "x+v1.ext-test://host"),
    ("1invalid://alex:pw@host", "1invalid://alex:pw@host"),
    ("alex@example.test", "alex@example.test"),
    ("", ""),
    ("\tHTTPS://alex:pw@host/p", "\tHTTPS://host/p"),
    ("https://a%40b%3Ac.example.test/p", "https://a%40b%3Ac.example.test/p"),
    ("See https://alex:pw@host/p for details.", "See https://alex:pw@host/p for details."),
    ("https://a:b@one.test https://c:d@two.test/p", "https://one.test https://c:d@two.test/p"),
    ("https://one.test contact alex@example.test", "https://one.test contact alex@example.test"),
]


@pytest.mark.parametrize(
    ("row_number", "raw", "expected"),
    [
        (number, raw, expected)
        for number, (raw, expected) in enumerate(ROWS, start=1)
    ],
    ids=[f"row-{number}" for number in range(1, len(ROWS) + 1)],
)
def test_strip_url_userinfo(row_number: int, raw: str, expected: str) -> None:
    """Each row strips once and is idempotent: a second pass changes nothing."""
    actual = strip_url_userinfo(raw)
    assert actual == expected, (
        f"row {row_number}: input {raw!r}, expected {expected!r}, "
        f"actual {actual!r}"
    )
    second_pass = strip_url_userinfo(expected)
    assert second_pass == expected, (
        f"row {row_number} second pass: input {expected!r}, "
        f"expected {expected!r}, actual {second_pass!r}"
    )
