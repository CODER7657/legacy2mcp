"""Tell VB6 and VBA files from other languages that use .bas and .cls."""

from __future__ import annotations

import re

_VB_ONLY = re.compile(r"(?im)^[ \t]*attribute[ \t]+vb_name\b")
# Statements that VB6 and VBA don't have: QBasic, FreeBASIC and other BASICs
_OTHER_BASIC = re.compile(
    r"(?im)^[ \t]*(?:#[ \t]*(?:include|inclib|define|macro|lang|undef|pragma)\b|dim[ \t]+(?:shared|as)\b|namespace\b"
    r"|def(?:int|lng)[ \t]|screen(?:res)?[ \t]+\d|declare[ \t]+(?:sub|function)[ \t]+\w+[$%&!#]?[ \t]*(?:\(|$)"
    r"|(?:end[ \t]+)?(?:constructor|destructor|operator)\b|print[ \t]*(?:[\"?]|$)|\d+[ \t]+(?:print|rem)\b)"
    r"|\bas[ \t]+(?:const[ \t]+)?\w+[ \t]+ptr\b|/'"
)
_VB_STYLE = re.compile(
    r"(?im)^[ \t]*(?:option[ \t]+(?:explicit|compare|base|private)\b|version[ \t]+\d+\.\d+[ \t]*(?:class)?[ \t]*$"
    r"|(?:(?:public|private|friend)[ \t]+)?(?:static[ \t]+)?(?:sub|function|property[ \t]+(?:get|let|set))[ \t]+\w+[$%&!#@]?[ \t]*\("
    r"|(?:(?:public|private)[ \t]+)?declare[ \t]+(?:ptrsafe[ \t]+)?(?:sub|function)[ \t]+\w+[ \t]+lib\b"
    r"|(?:public|private)[ \t]+(?:const|withevents|\w+[ \t]+as)[ \t]+\w)"
)


def looks_like_vb(text: str) -> bool:
    """An exported file names its module; an older or hand-saved one is told by its statements."""
    source = text.lstrip("\ufeff").replace("\r", "\n")
    if _VB_ONLY.search(source):
        return True
    if source.lstrip().startswith("<?") or _OTHER_BASIC.search(source):  # `<?`: PHP and XML
        return False
    return bool(_VB_STYLE.search(source))
