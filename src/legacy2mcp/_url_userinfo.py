"""Strip userinfo from the URL at the start of a text.

Analyzers record the URL of each outbound call as a side-effect detail
string. When the source literal carries userinfo -- the optional
``user:password`` part of a URL's authority, sitting between ``://`` and
the host and separated from the host by an ``@`` sign -- that credential
would reach the analysis artifacts. This helper removes it so details
keep the scheme and host but lose the credentials.
"""

from __future__ import annotations

import re

# ASCII whitespace: exactly space, tab, newline, carriage return, form
# feed and vertical tab. Unicode whitespace must not touch the text, so
# `str.strip()` and friends are never used on it.
_ASCII_WHITESPACE = " \t\n\r\f\v"

# An absolute `scheme://` at the very start of the text, after optional
# leading ASCII whitespace. Any scheme spelling is accepted, and it is
# kept as written. Only this leading URL is processed: a URL later in the
# text is never touched.
_LEADING_URL = re.compile(rf"[{_ASCII_WHITESPACE}]*[A-Za-z][A-Za-z0-9+.\-]*://")

# The authority: from just after `://` up to the first literal `/`, `?`,
# `#` or ASCII whitespace, or the end of the text.
_AUTHORITY = re.compile(rf"[^{_ASCII_WHITESPACE}/?#]*")


def strip_url_userinfo(text: str) -> str:
    """Return `text` with the userinfo of its leading URL removed.

    The leading URL is the first absolute `scheme://` after optional
    leading ASCII whitespace. Its authority runs from just after `://` to
    the first literal `/`, `?`, `#` or ASCII whitespace, or the end of the
    text, and everything from the start of that authority through its last
    literal `@` is removed. An authority without an `@` leaves the text
    unchanged, so nonmatching text comes back byte-identical. Percent
    escapes such as `%40` are delimiters only as written, never decoded,
    and any suffix after the authority (including an empty `?` or `#`) is
    kept as is. URLs embedded later in the text are never touched.

    The function is pure and idempotent and never raises: any string input
    yields a string result.
    """
    url = _LEADING_URL.match(text)
    if url is None:
        return text
    authority = _AUTHORITY.match(text, url.end())
    cut = authority.end()
    at = text.rfind("@", url.end(), cut)
    if at == -1:
        return text
    # Slice, never split-and-rebuild: keep the scheme, drop the authority
    # through its last `@`, keep the rest unchanged.
    return text[:url.end()] + text[at + 1:]
