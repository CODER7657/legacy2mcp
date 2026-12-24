"""Read-only SWIFT MT adapter: payment (MT103) and statement (MT940) files.

Two tools over allowlisted folders:
  * `list_messages` -- each message's file, position, type, reference, date and account.
  * `get_message` -- one MT103 or MT940 as structured JSON; a statement comes with a
    check that its opening balance and entries add up to its closing balance.

Safety model:
  * Files are only read. There is no network code and no way to send a message.
  * A file name from the model never becomes part of a path: it is compared with the
    folder's own listing, so there is no path to escape with.
  * A message that can't be read for certain is an `AdapterError`, and `list_messages`
    shows it with its error instead of leaving it out.
  * Account numbers are masked in all output, also where they are repeated in free text,
    references or file names. Errors and the audit log never hold message content.
"""

from __future__ import annotations

import asyncio
import re
import stat
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from legacy2mcp.adapters.base import AdapterError, BaseAdapter, ToolDefinition
from legacy2mcp.adapters.swift_mt_parser import (
    PARSERS,
    Account,
    Identifier,
    SwiftMtError,
    read_fields,
    read_message,
    split_messages,
)
from legacy2mcp.config import SwiftMtAdapterSettings, SwiftMtFolderSettings

# ---------------------------------------------------------------------- masking

_MASK = "****"
# How long an IBAN is, by country (SWIFT IBAN registry).
_IBAN_LENGTHS = {
    country: length
    for length, countries in {
        15: "NO", 16: "BE", 18: "DK FI FK FO GL NL SD", 19: "MK SI", 20: "AT BA EE KZ LT LU MN XK",
        21: "CH HR LI LV", 22: "BG BH CR DE GB GE IE ME RS VA", 23: "AE GI IL IQ OM SO TL",
        24: "AD CZ ES MD PK RO SA SE SK TN VG", 25: "LY PT ST", 26: "IS TR", 27: "BI DJ FR GR IT MC MR SM",
        28: "AL AZ BY CY DO GT HU LB NI PL SV", 29: "BR EG PS QA UA", 30: "JO KW MU YE", 31: "MT SC", 32: "LC",
        33: "RU",
    }.items()
    for country in countries.split()
}
_SHORTEST_IBAN = 15
_SHORTEST_KNOWN = 5  # masking a shorter account in free text would blank out ordinary words
_IBAN_START = re.compile(  # a bank may break the line anywhere, also inside `DE89`
    "(?=" + "|".join(rf"{first}\n?{second}" for first, second in _IBAN_LENGTHS) + ")"
    r"(?=([A-Z]\n?[A-Z]\n?[0-9]\n?[0-9]))", re.IGNORECASE | re.ASCII)
# An account in a file name: an IBAN, or eight digits or more that aren't a date (and
# time). `list_messages` never shows one, and refusing it in the schema keeps it out of
# the audit log, which only takes values that fit the schema.
_NUMBER_IN_NAME = (
    r"(?<![0-9])(?!(?:19|20)[0-9]{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])(?:[0-9]{4}|[0-9]{6})?(?![0-9]))[0-9]{8,}"
)
_ACCOUNT_IN_NAME = (  # JSON Schema has no ignore-case flag, hence `[Dd][Ee]`
    _NUMBER_IN_NAME + "|(?:" + "|".join(f"[{a}{a.lower()}][{b}{b.lower()}]" for a, b in _IBAN_LENGTHS) + ")"
    rf"[0-9]{{2}}(?:[A-Za-z0-9]{{{_SHORTEST_IBAN - 4},}}|[ .-][A-Za-z0-9]{{4}}(?:[ .-][0-9]{{4}}){{2,}}(?:[ .-][0-9]{{1,3}})?)"
)


def _mask(account: str) -> str:
    """The last four characters, or none when they would be half of it or more."""
    compact = re.sub(r"[^A-Za-z0-9]", "", account)
    return _MASK + (compact[-4:] if len(compact) > 8 else "")


def _iban_end(text: str, start: int) -> int | None:
    """Where the IBAN starting at `start` ends, or None when it isn't one."""
    length = _IBAN_LENGTHS[text[start:start + 3].replace("\n", "")[:2].upper()]
    compact, end, groups = "", start, []
    for group in re.compile(r"[\s.-]{0,3}([A-Za-z0-9]+)", re.ASCII).finditer(text, start, start + 4 * length):
        if group.start() != end:
            break
        taken = group[1][: length - len(compact)]
        compact, end = compact + taken, group.start(1) + len(taken)
        groups.append(len(taken))
        if len(compact) == length:
            break
    if len(compact) == length:
        if int("".join(str(int(char, 36)) for char in compact[4:] + compact[:4])) % 97 == 1:
            return end
        # a mistyped one is still an account, when it is written like one
        grouped = len(groups) > 2 and set(groups[:-1]) == {4}
        wrapped = len(groups) == 2 and text[start + groups[0]] == "\n" and not text[end:end + 1].isalnum()
        if (len(groups) == 1 or grouped or wrapped) and _mostly_digits(compact):
            return end
    if _SHORTEST_IBAN <= groups[0] < length and _mostly_digits(compact[: groups[0]]):
        return start + groups[0]  # cut short
    return None


def _mostly_digits(text: str) -> bool:
    return 2 * sum(char.isdigit() for char in text) >= len(text)


def _iban_spans(text: str) -> list[tuple[int, int]]:
    spans = ((found.start(), _iban_end(text, found.start())) for found in _IBAN_START.finditer(text))
    return [(start, end) for start, end in spans if end]


def _mask_spans(text: str, spans: list[tuple[int, int]]) -> str:
    """Mask each span; overlapping ones as one, so that no part of either stays."""
    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if merged and start < merged[-1][1]:
            start, end = merged[-1][0], max(end, merged.pop()[1])
        merged.append((start, end))
    out, copied = [], 0
    for start, end in merged:
        out += [text[copied:start], _mask(text[start:end])]
        copied = end
    return "".join([*out, text[copied:]])


class _Masker:
    """Turns a parser result into JSON values with every account masked.

    An account named in one field of a message is masked wherever the message repeats
    it: a payer's own number often comes back in a reference or in the purpose text."""

    def __init__(self, result: Any, enabled: bool):
        self._enabled = enabled
        self._known = {part.upper() for account in self._accounts(result) for part in self._parts(account)}
        self._starts = {part[:_SHORTEST_KNOWN] for part in self._known}
        self._lengths = sorted({len(part) for part in self._known}, reverse=True)

    @classmethod
    def _accounts(cls, value: Any) -> Iterator[str]:
        if isinstance(value, (Account, Identifier)):
            yield value
        elif isinstance(value, dict):
            for item in value.values():
                yield from cls._accounts(item)
        elif isinstance(value, list):
            for item in value:
                yield from cls._accounts(item)

    @staticmethod
    def _parts(account: str) -> Iterator[str]:
        """`37040044/0532013000EUR` -> itself, `0532013000EUR`, `0532013000` and `532013000`; an IBAN ->
        itself and its endings, which in most countries are the account number."""
        number = account.rpartition("/")[2]
        plain = re.sub(r"(?<=[0-9])[A-Z]{3}$", "", number)
        for part in (account, number, plain, plain.lstrip("0")):
            compact = re.sub(r"[^A-Za-z0-9]", "", part)
            if len(compact) >= _SHORTEST_KNOWN:
                yield compact
            if _IBAN_START.match(compact) and len(compact) >= _SHORTEST_IBAN:
                yield from (compact[at:] for at in range(4, len(compact) - 6))

    def text(self, value: str) -> str:
        if not self._enabled:
            return value
        return _mask_spans(value, _iban_spans(value) + self._known_spans(value))

    def _known_spans(self, text: str) -> list[tuple[int, int]]:
        # Looked up without the spaces and line breaks people put into account numbers.
        # A set, not one long pattern: a statement can name thousands of accounts.
        places = [found.start() for found in re.finditer(r"[^\s./-]", text)]
        # letter by letter, because upper() can change the length ("\u00df" becomes "SS")
        upper = "".join(char.upper() if char.isascii() else char for char in (text[place] for place in places))
        spans = []
        for at in range(len(upper) - _SHORTEST_KNOWN + 1):
            if upper[at:at + _SHORTEST_KNOWN] in self._starts:
                for size in self._lengths:
                    if at + size <= len(upper) and upper[at:at + size] in self._known:
                        spans.append((places[at], places[at + size - 1] + 1))
                        break
        return spans

    def __call__(self, value: Any) -> Any:
        if isinstance(value, dict):
            return {key: self(item) for key, item in value.items()}
        if isinstance(value, list):
            if value and all(type(item) is str for item in value):
                return self.text("\n".join(value)).split("\n")  # an IBAN may run over two lines
            return [self(item) for item in value]
        if isinstance(value, Account) and self._enabled:
            return _mask(re.sub(r"(?<=[0-9])[A-Z]{3}$", "", value))
        if isinstance(value, Identifier) and self._enabled:
            return _MASK
        if isinstance(value, str):
            return self.text(str(value))
        if isinstance(value, Decimal):
            return f"{value:f}"
        if isinstance(value, date):
            return value.isoformat()
        return str(value) if isinstance(value, UUID) else value


# ---------------------------------------------------------------------- adapter


class SwiftMtAdapter(BaseAdapter):
    """Read-only access to SWIFT MT files in allowlisted folders."""

    adapter_type = "swift_mt"

    def __init__(self, adapter_id: str, settings: SwiftMtAdapterSettings):
        super().__init__(adapter_id, settings.model_dump())
        self.settings = settings
        self._folders = {folder.name: folder for folder in settings.folders}

    def discover_tools(self) -> list[ToolDefinition]:
        described = [f"{name}: {item.description}" for name, item in self._folders.items() if item.description]
        folder = {
            "type": "string",
            "enum": list(self._folders),
            "description": " ".join(["Configured folder name.", *described]),
        }
        file: dict[str, Any] = {
            "type": "string",
            "minLength": 1,
            "maxLength": 255,
            "description": "File name as list_messages returns it.",
        }
        logged = ["folder", "message", "first_entry"]
        if self.settings.mask_accounts:  # otherwise names are listed as they are, and not logged
            file["not"] = {"pattern": _ACCOUNT_IN_NAME}
            logged.append("file")
        metadata = {
            "adapter_type": self.adapter_type,
            "side_effect": "read",
            "confidence": "high",
            "folders": list(self._folders),
        }
        return [
            ToolDefinition(
                name=f"{self.adapter_id}_list_messages",
                description=(
                    "List the SWIFT MT messages in a folder, newest file first: file, position, type, reference, "
                    "date and masked account. A message that can't be read is listed with its error."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "folder": folder,
                        "type": {
                            "type": "string",
                            "pattern": "^MT[0-9]{3}$",
                            "description": "Only messages of this type, e.g. MT940. Unreadable ones are still listed.",
                        },
                        "limit": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": self.settings.max_list_results,
                            "description": "Maximum number of messages to return.",
                        },
                    },
                    "required": ["folder"],
                    "additionalProperties": False,
                },
                metadata={**metadata, "audit_log_arguments": ["folder", "type", "limit"]},
            ),
            ToolDefinition(
                name=f"{self.adapter_id}_get_message",
                description=(
                    "Read one MT103 payment or MT940 statement as structured fields. Amounts are exact decimals as "
                    "text. For a statement, balance_check.ok says whether the entries add up to the closing balance; "
                    "if it is false, don't rely on the statement being complete."
                ),
                input_schema={
                    "type": "object",
                    "properties": {
                        "folder": folder,
                        "file": file,
                        "message": {
                            "type": "integer",
                            "minimum": 1,
                            "description": "Position of the message in the file, from 1 (the default).",
                        },
                        "first_entry": {
                            "type": "integer",
                            "minimum": 1,
                            "description": (
                                f"MT940: number of the first entry to return, from 1. At most "
                                f"{self.settings.max_entries} are returned at once."
                            ),
                        },
                    },
                    "required": ["folder", "file"],
                    "additionalProperties": False,
                },
                metadata={**metadata, "audit_log_arguments": logged},
            ),
        ]

    # ------------------------------------------------------------------- files

    def _files(self, folder: SwiftMtFolderSettings) -> list[tuple[str, Path]]:
        """(shown name, path) of the folder's own files, newest first."""
        try:
            root = Path(folder.path).resolve(strict=True)
            entries = list(root.iterdir())
        except OSError:
            raise AdapterError(f"Folder '{folder.name}' does not exist or can't be read.") from None
        found = []
        for entry in entries:
            try:
                path = entry.resolve(strict=True)
                info = path.stat()
            except (OSError, RuntimeError):  # deleted meanwhile, or a link that leads nowhere
                continue
            allowed = {entry.suffix.lower(), path.suffix.lower()} <= set(folder.extensions)
            if allowed and stat.S_ISREG(info.st_mode) and path.is_relative_to(root):
                found.append((-info.st_mtime_ns, entry.name, path))
        return [(self._shown(name), path) for _, name, path in sorted(found)]

    def _shown(self, name: str) -> str:
        """Bank exports are often named after the account, so a name is masked too."""
        if not self.settings.mask_accounts:
            return name
        return re.sub(_ACCOUNT_IN_NAME, lambda found: _mask(found[0]), _mask_spans(name, _iban_spans(name)))

    def _read(self, folder: SwiftMtFolderSettings, shown: str, path: Path) -> list[str]:
        limit = self.settings.max_file_bytes
        try:
            with path.open("rb") as file:
                raw = file.read(limit + 1)
        except OSError:
            raise AdapterError(f"'{shown}' can't be read.") from None
        if len(raw) > limit:
            raise AdapterError(f"'{shown}' is larger than max_file_bytes ({limit}).")
        for encoding in [folder.encoding] if folder.encoding else ["utf-8", "latin-1"]:
            try:
                return split_messages(raw.decode(encoding))
            except UnicodeDecodeError:
                continue
            except SwiftMtError as exc:
                raise AdapterError(f"'{shown}': {exc}.") from None
        raise AdapterError(f"'{shown}' is not {folder.encoding} text.")

    # ------------------------------------------------------------------- tools

    def _summary(self, raw: str) -> dict[str, Any]:
        message = read_message(raw)
        summary: dict[str, Any] = {"type": message.type, "type_inferred": message.type_inferred}
        if message.type is None and not message.text:
            return {**summary, "note": "network acknowledgement"}
        accounts: Any = None
        if parse := PARSERS.get(message.type or ""):
            accounts = parse(message.text)
            if statement := accounts.get("statement"):
                summary.update(reference=statement["reference"], date=statement["closing"]["date"],
                               account=statement["account"], balance_ok=accounts["balance_check"]["ok"])
            else:
                payment = accounts["payment"]
                summary.update(reference=payment["reference"], date=payment["value_date"])
        else:
            fields = read_fields(message.text)
            reference = next((value for tag, value in fields if tag == "20"), "")
            summary["reference"] = reference or None
            summary["note"] = "type not supported by get_message"
            accounts = [Account(value.lstrip("/").split("\n")[0]) for tag, value in fields if tag[:2] == "25"]
            # its other accounts aren't known, so a long number in the reference may be one
            accounts += map(Account, re.findall(r"[0-9]{8,}", reference))
        return _Masker(accounts, self.settings.mask_accounts)(summary)

    def _list_messages(self, folder: SwiftMtFolderSettings, kind: str | None, limit: int) -> dict[str, Any]:
        limit = min(limit or self.settings.max_list_results, self.settings.max_list_results)
        files = self._files(folder)
        messages: list[dict[str, Any]] = []
        truncated = len(files) > self.settings.max_scan_files
        for shown, path in files[: self.settings.max_scan_files]:
            try:
                raws = self._read(folder, shown, path)
            except AdapterError as exc:
                raws, found = [], [{"file": shown, "message": None, "error": str(exc)}]
            else:
                found = []
            for number, raw in enumerate(raws, 1):
                if len(messages) + len(found) > limit:
                    break
                try:
                    summary = self._summary(raw)
                except SwiftMtError as exc:
                    summary = {"error": f"{exc}."}
                if kind is None or "error" in summary or summary["type"] == kind:
                    found.append({"file": shown, "message": number, **summary})
            messages += found
            if len(messages) > limit:
                truncated = True
                break
        messages = messages[:limit]
        return {"folder": folder.name, "count": len(messages), "messages": messages, "truncated": truncated}

    def _get_message(self, folder: SwiftMtFolderSettings, file: str, number: int, first_entry: int) -> dict[str, Any]:
        matching = [(shown, path) for shown, path in self._files(folder) if shown == file]
        if not matching:
            raise AdapterError(f"No such file in folder '{folder.name}'. Use a name that list_messages returns.")
        if len(matching) > 1:
            raise AdapterError(
                f"Several files in folder '{folder.name}' have this name once their account numbers are masked. "
                "Rename one of them.")
        shown, path = matching[0]
        raws = self._read(folder, shown, path)
        if number > len(raws):
            raise AdapterError(f"'{shown}' has {len(raws)} message(s), there is no message {number}.")
        try:
            message = read_message(raws[number - 1])
            parse = PARSERS.get(message.type or "")
            if parse is None:
                raise SwiftMtError(f"only {' and '.join(PARSERS)} can be read, this is {message.type or 'of unknown type'}")
            result = parse(message.text)
        except SwiftMtError as exc:
            raise AdapterError(f"'{shown}', message {number}: {exc}.") from None
        masked = _Masker(result, self.settings.mask_accounts)
        if "entries" in result:
            if first_entry > max(1, result["entry_count"]):
                raise AdapterError(f"The statement has {result['entry_count']} entries, there is no entry {first_entry}.")
            last = first_entry - 1 + self.settings.max_entries
            result["more_entries"] = result["entry_count"] > last
            result["entries"] = result["entries"][first_entry - 1:last]
        return {
            "folder": folder.name, "file": shown, "message": number, "type": message.type,
            "type_inferred": message.type_inferred, "header": masked(message.header), **masked(result),
        }

    async def invoke(self, tool_name: str, arguments: dict[str, Any]) -> Any:
        folder = self._folders.get(arguments.get("folder", ""))
        if tool_name not in {f"{self.adapter_id}_list_messages", f"{self.adapter_id}_get_message"}:
            raise AdapterError(f"Unknown tool '{tool_name}'.")
        # JSON has one number type: a schema `integer` may arrive as 1.0, hence the int()s
        if folder is None:
            raise AdapterError("This folder is not configured.")
        if tool_name.endswith("_list_messages"):
            return await asyncio.to_thread(self._list_messages, folder, arguments.get("type"), int(arguments.get("limit", 0)))
        return await asyncio.to_thread(
            self._get_message, folder, arguments["file"],
            int(arguments.get("message", 1)), int(arguments.get("first_entry", 1)))
