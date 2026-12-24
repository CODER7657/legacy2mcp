"""Parser for SWIFT MT103 (payment) and MT940 (statement) messages.

It refuses instead of guessing: a layout, field order or value it can't read for
certain raises `SwiftMtError` for that message, never a partial result. The error
names the field and never quotes the message.

Results are typed so the adapter can't show an account number by accident: every
account is an `Account`, amounts are `Decimal`, dates are `date`, and any other
`str` is text from the message, which may still have an account written in it.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import lru_cache
from typing import Any
from uuid import UUID


class SwiftMtError(ValueError):
    """A message that can't be read for certain. Never quotes its content."""


class Account(str):
    """An account number or IBAN."""


class Identifier(str):
    """A birth date, passport number or other personal identifier."""


@dataclass
class Message:
    """One message with its envelope read and its fields not yet interpreted."""

    text: str = ""
    type: str | None = None  # "MT940"; None when the message doesn't say
    type_inferred: bool = False
    header: dict[str, Any] | None = None  # None for a bare statement file


# --------------------------------------------------------------------- envelope

# Everything below 0x20 except newline and tab, and the C1 range that shows up when
# text is decoded with the wrong code page.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\ufffd]")
_SUBBLOCKS = r"(?:\{[0-9A-Z]{3}:[^{}]*\})*"
_FIN = re.compile(
    r"\{1:[FAL]\d\d(?P<own>[A-Z0-9]{12})\d{10}\}"
    r"\{2:(?:I(?P<in>\d{3})(?P<to>[A-Z0-9]{12})(?:[SUN]\d?(?:\d{3})?)?"
    r"|O(?P<out>\d{3})\d{10}(?P<from>[A-Z0-9]{12})\d{10}\d{10}[SUN]?)\}"
    rf"(?:\{{3:(?P<user>{_SUBBLOCKS})\}})?"
    r"\{4:\n(?P<text>[^{}]*)\n-\}"
    rf"(?:\{{5:(?P<trailer>{_SUBBLOCKS})\}})?"
    rf"(?:\{{S:{_SUBBLOCKS}\}})?",
    re.ASCII,
)
_SERVICE = re.compile(rf"\{{1:[FAL]21[A-Z0-9]{{22}}\}}\{{4:{_SUBBLOCKS}\}}", re.ASCII)


def split_messages(raw: str) -> list[str]:
    """The messages in a file, each still to be read by `read_message`."""
    # some old systems still end a text file with \x1a (DOS end of file)
    text = raw.removeprefix("\ufeff").removesuffix("\x1a").replace("\r\n", "\n").replace("\r", "\n")
    if _CONTROL.search(text):
        raise SwiftMtError("the file has control characters: it is not text, or its encoding is not the configured one")
    text = text.strip(" \n\t")
    # `{` can't occur inside a field, so each `{1:` starts a message even after a cut-off one
    start = r"\{1:" if text.startswith("{") else "^:20:"
    starts = [found.start() for found in re.finditer(start, text, re.MULTILINE)]
    if not starts or starts[0] != 0:
        raise SwiftMtError("the file starts with neither a {1: block nor a :20: field")
    between = " \n\t$" if text.startswith("{") else " \n\t"  # `$` separates FIN messages
    return [text[a:b].rstrip(between) for a, b in zip(starts, [*starts[1:], len(text)], strict=True)]


def _bic(terminal: str) -> str:
    """BANKBEBBAXXX -> BANKBEBBXXX: the ninth character is the terminal, not the BIC."""
    return terminal[:8] + terminal[9:]


def _subblocks(text: str | None) -> dict[str, str]:
    return dict(re.findall(r"\{([0-9A-Z]{3}):([^{}]*)\}", text or ""))


def read_message(raw: str) -> Message:
    if not raw.startswith("{"):
        lines = raw.split("\n")
        if lines[-1] == "-":
            lines.pop()
        text = "\n".join(lines)
        is_statement = re.search(r"^:60[FM]:", text, re.M) is not None
        return Message(text, "MT940" if is_statement else None, type_inferred=is_statement)
    if _SERVICE.fullmatch(raw):
        return Message()  # the network's acknowledgement of a message, not a message
    found = _FIN.fullmatch(raw)
    if found is None:
        if "{4:" in raw and "\n-}" not in raw:
            raise SwiftMtError("the message is cut off: block 4 has no end")
        raise SwiftMtError("the message's blocks are not laid out as {1:}{2:}{3:}{4:}{5:}")
    outgoing = found["in"] is not None
    user, trailer = _subblocks(found["user"]), _subblocks(found["trailer"])
    header: dict[str, Any] = {
        "sender": _bic(found["own"] if outgoing else found["from"]),
        "receiver": _bic(found["to"] if outgoing else found["own"]),
        "possible_duplicate": "PDE" in trailer or "PDM" in trailer,
        "test_message": "TNG" in trailer,
    }
    if "108" in user:
        header["user_reference"] = user["108"]
    if "121" in user:
        try:
            header["uetr"] = UUID(user["121"])
        except ValueError:
            raise SwiftMtError("the payment reference (UETR) in block 3 is not valid") from None
    return Message(found["text"], f"MT{found['in'] or found['out']}", header=header)


# ----------------------------------------------------------------------- fields

_MAX_FIELD = 10_000  # SWIFT limits a whole message to this
_TAG = re.compile(r":([0-9]{2}[A-Z]?):")


def read_fields(text: str) -> list[tuple[str, str]]:
    """(tag, value) of each field, in order; a value keeps its line breaks."""
    fields: list[tuple[str, list[str]]] = []
    for line in text.split("\n"):
        if tag := _TAG.match(line):
            fields.append((tag[1], [line[tag.end():]]))
            continue
        after = f" after :{fields[-1][0]}:" if fields else ""
        if line == "-":
            raise SwiftMtError(f"there is text behind the end of the message{after}")
        if not fields or line.startswith(":") or not line.strip():
            raise SwiftMtError(f"a line{after} is neither a field nor the continuation of one")
        fields[-1][1].append(line)
    read = [(tag, "\n".join(lines)) for tag, lines in fields]
    for tag, value in read:
        if len(value) > _MAX_FIELD:
            raise SwiftMtError(f":{tag}: is longer than any field of a SWIFT message")
    return read


def _in_order(kind: str, fields: list[tuple[str, str]], order: str) -> None:
    """Check the tags against `order`, a pattern over ` 20 25 28C ...`. A missing,
    repeated or misplaced field means text was lost or misread."""
    tags = [tag for tag, _ in fields]
    if re.fullmatch(order, "".join(f" {tag}" for tag in tags)) is None:
        shown = " ".join(tags[:12]) + (f" ... {tags[-1]}" if len(tags) > 12 else "")
        raise SwiftMtError(f"the fields are not those of an {kind}, in its order: {shown}")


def _match(tag: str, pattern: str, value: str, what: str) -> re.Match[str]:
    if (found := re.fullmatch(pattern, value, re.ASCII)) is None:
        raise SwiftMtError(f":{tag}: is not {what}")
    return found


def _account(tag: str, text: str) -> Account:
    if len(text) > 35:
        raise SwiftMtError(f":{tag}: has an account longer than 35 characters")
    return Account(text)


def _line(tag: str, value: str) -> str:
    if "\n" in value or not value.strip():
        raise SwiftMtError(f":{tag}: is not one line of text")
    return value


def _date(tag: str, text: str) -> date:
    year = int(text[:2])
    try:
        return date(year + (1900 if year > 79 else 2000), int(text[2:4]), int(text[4:]))
    except ValueError:
        raise SwiftMtError(f":{tag}: has a date that doesn't exist") from None


def _decimal(tag: str, text: str) -> Decimal:
    """`415,75`: at most 15 characters, always with a comma."""
    if len(text) > 15 or re.fullmatch(r"[0-9]+,[0-9]*", text) is None:
        raise SwiftMtError(f":{tag}: has an amount that is not digits with one decimal comma")
    return Decimal(text.replace(",", ".").rstrip("."))


# Currencies whose amounts don't have two decimals (ISO 4217); None: no fixed number.
_DECIMALS = {
    currency: decimals
    for decimals, currencies in (
        (0, "BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX UYI VND VUV XAF XOF XPF"),
        (3, "BHD IQD JOD KWD LYD OMR TND"), (4, "CLF UYW"), (None, "XAG XAU XPD XPT"),
    )
    for currency in currencies.split()
}


def _amount(tag: str, currency: str, text: str) -> Decimal:
    """An amount of money: `JPY1,25` can't be one, so a digit or the comma is wrong."""
    amount, decimals = _decimal(tag, text), _DECIMALS.get(currency, 2)
    if decimals is not None and amount * 10**decimals % 1:
        raise SwiftMtError(f":{tag}: has more decimals than its currency")
    return amount


def _money(tag: str, value: str) -> dict[str, Any]:
    found = _match(tag, r"([A-Z]{3})([0-9,]+)", value, "a currency and an amount")
    return {"currency": found[1], "amount": _amount(tag, found[1], found[2])}


# ------------------------------------------------------------------------ MT940

_MT940_ORDER = r" 20( 21)?( 25P?)( 28C?)( 13D)? 60[FM]( 61( 86)?)* 62[FM]( 64)?( 65)*( 86)?"
# The German subfields of :86:, in the order they must have. A `?` with other digits
# behind it can't be told from text.
_SUBFIELDS = ("00", "10", *(f"{n}" for n in range(20, 30)), "30", "31", "32", "33", "34", "60", "61", "62", "63")


def _balance(tag: str, value: str) -> dict[str, Any]:
    found = _match(tag, r"([CD])(\d{6})([A-Z]{3})([0-9,]+)", value, "a balance")
    amount = _amount(tag, found[3], found[4])
    return {
        "date": _date(tag, found[2]), "currency": found[3], "amount": amount, "mark": found[1],
        "signed_amount": amount if found[1] == "C" else -amount,
    }


def _entry(value: str, currency: str) -> dict[str, Any]:
    first, *more = value.split("\n")
    found = _match(
        "61", r"(\d{6})(\d{4})?(R?[CD])([A-Z])?([0-9,]+)(S\d{3}|[NF][A-Z0-9]{3})(.*)", first, "a statement entry")
    if len(more) > 1:
        raise SwiftMtError(":61: has more than one line of details")
    amount = _amount("61", currency, found[5])
    reference, _, bank_reference = found[7].partition("//")
    return {
        "value_date": _date("61", found[1]),
        "entry_date": found[2],  # month and day; `parse_mt940` finds the year
        "mark": found[3],
        "amount": amount,
        # a reversed debit (RD) puts money back, a reversed credit (RC) takes it out
        "signed_amount": amount if found[3] in {"C", "RD"} else -amount,
        "funds_code": found[4],
        "type": found[6],
        "reference": reference or None,
        "bank_reference": bank_reference or None,
        "details": more[0] if more else None,
        "information": None,
    }


def _information(value: str) -> dict[str, Any]:
    """:86: as written, or by subfield when it has the German structure `166?00...?20...`."""
    # Banks wrap at 65 characters wherever that falls, also inside a `?21` or an IBAN,
    # so the lines are joined before anything is looked for.
    joined = value.replace("\n", "")
    if re.match(r"[0-9]{3}\?[0-9]{2}", joined) is None:
        return {"text": value}
    code, *parts = re.split(r"\?(?=[0-9]{2})", joined)
    subfields = {part[:2]: part[2:] for part in parts}
    codes = [part[:2] for part in parts]
    if len(code) != 3 or codes != [known for known in _SUBFIELDS if known in subfields]:
        raise SwiftMtError(":86: has subfields that are unknown, repeated or out of order")

    def text(*names: str) -> str | None:
        return "".join(subfields.get(name, "") for name in names) or None

    account = text("31")
    return {
        "transaction_code": code,
        "posting_text": text("00"),
        "journal_number": text("10"),
        # one text cut into pieces: only whole can an IBAN in it be recognised
        "purpose": text(*_SUBFIELDS[2:12], "60", "61", "62", "63"),
        "bank_code": text("30"),
        "account": _account("86", account) if account else None,
        "name": text("32", "33"),
        "text_key_extension": text("34"),
    }


@lru_cache(maxsize=1024)  # a long statement asks for the same few days again and again
def _entry_date(month_day: str, opening: date, closing: date) -> tuple[date, bool]:
    """The date of an entry that gives no year, and whether the statement proves it.

    The value date doesn't settle the year: an entry booked in December can be valued
    in March. The booking lies between the two balances, so that period does."""
    days = []
    for year in range(opening.year - 1, closing.year + 2):
        try:
            days.append(date(year, int(month_day[:2]), int(month_day[2:])))
        except ValueError:  # 0229 exists only in some years
            continue
    if not days:
        raise SwiftMtError(":61: has an entry date that doesn't exist")
    inside = [day for day in days if opening <= day <= closing]
    if len(inside) == 1:
        return inside[0], True
    return min(days, key=lambda day: abs(day - closing)), False


def _balance_check(opening: dict[str, Any], closing: dict[str, Any], entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Whether the opening balance and the entries add up to the closing balance."""
    computed = opening["signed_amount"] + sum((entry["signed_amount"] for entry in entries), Decimal(0))
    difference = computed - closing["signed_amount"]
    check = {
        "ok": difference == 0, "difference": difference, "currency": closing["currency"],
        "computed_closing": computed, "stated_closing": closing["signed_amount"],
    }
    if difference:
        # leads for whoever looks into it: the single changes that would make it add up
        check["would_balance_if"] = [
            {"entry": number, "change": change}
            for number, entry in enumerate(entries, 1)
            for change, effect in (("removed", 1), ("sign_reversed", 2))
            if entry["signed_amount"] * effect == difference
        ][:5]
    return check


def parse_mt940(text: str) -> dict[str, Any]:
    fields = read_fields(text)
    _in_order("MT940", fields, _MT940_ORDER)
    statement: dict[str, Any] = {"related_reference": None, "available": None, "forward_available": [], "information": None}
    entries: list[dict[str, Any]] = []
    for index, (tag, value) in enumerate(fields):
        name = tag[:2]
        if name == "20":
            statement["reference"] = _line(tag, value)
        elif name == "21":
            statement["related_reference"] = _line(tag, value)
        elif name == "25":
            account, *bic = value.split("\n") if tag == "25P" else [_line(tag, value)]
            statement["account"] = _account(tag, _line(tag, account))
            if tag == "25P":
                statement["account_owner_bic"] = _match(tag, _BIC, "\n".join(bic), "an account and a BIC")[0]
        elif name == "28":
            found = _match(tag, r"(\d{1,5})(?:/(\d{1,5}))?", value, "a statement number")
            statement["statement_number"], statement["sequence_number"] = found[1], found[2]
        elif name == "13":
            statement["created"] = _match(tag, r"\d{10}[+-]\d{4}", value, "a date and time")[0]
        elif name in {"60", "62", "64"}:
            key = {"60": "opening", "62": "closing", "64": "available"}[name]
            statement[key] = _balance(tag, value)
        elif name == "65":
            statement["forward_available"].append(_balance(tag, value))
        elif name == "61":
            entries.append({"number": len(entries) + 1, **_entry(value, statement["opening"]["currency"])})
        elif fields[index - 1][0] == "61":
            entries[-1]["information"] = _information(value)
        else:
            statement["information"] = _information(value)

    opening, closing = statement["opening"], statement["closing"]
    balances = [opening, closing, statement["available"], *statement["forward_available"]]
    if len({balance["currency"] for balance in balances if balance}) > 1:
        raise SwiftMtError("the balances are in different currencies")
    if closing["date"] < opening["date"]:
        raise SwiftMtError("the closing balance is dated before the opening balance")
    unproven = []
    for entry in entries:
        if entry["entry_date"]:
            entry["entry_date"], proven = _entry_date(entry["entry_date"], opening["date"], closing["date"])
            if not proven:
                unproven.append(entry["number"])
    tags = {tag for tag, _ in fields}
    # :60M:/:62M: are the balances of one page of a longer statement
    statement["partial"] = bool(tags & {"60M", "62M"})
    return {
        "statement": statement,
        "balance_check": _balance_check(opening, closing, entries),
        "entries_with_unproven_year": unproven,
        "entry_count": len(entries),
        "entries": entries,
    }


# ------------------------------------------------------------------------ MT103

_BIC = r"[A-Z]{6}[A-Z0-9]{2}(?:[A-Z0-9]{3})?"
_MT103_ORDER = (
    r" 20( 13C)* 23B( 23E)*( 26T)? 32A( 33B)?( 36)? 50[AFK]( 51A)?( 52[AD])?( 53[ABD])?( 54[ABD])?( 55[ABD])?"
    r"( 56[ACD])?( 57[ABCD])? 59[AF]?( 70)? 71A( 71F)*( 71G)?( 72)?( 77B)?"
)
_PARTIES = {
    "50": "ordering_customer", "51": "sending_institution", "52": "ordering_institution",
    "53": "senders_correspondent", "54": "receivers_correspondent", "55": "third_reimbursement_institution",
    "56": "intermediary_institution", "57": "account_with_institution", "59": "beneficiary",
}


def _party(tag: str, value: str) -> dict[str, Any]:
    """A customer or bank: an account line, then a BIC, a name and address, or neither."""
    option, lines = tag[2:], value.split("\n")
    party: dict[str, Any] = {}
    if option == "F" and (found := re.fullmatch(r"([A-Z]{4})/([A-Z]{2})/(.+)", lines[0])):
        party.update(identifier_type=found[1], identifier_country=found[2], identifier=Identifier(found[3]))
        lines.pop(0)
    elif found := re.fullmatch(r"//(.+)", lines[0]):
        party["clearing_code"] = found[1]  # a bank's routing code, `//FW021000089`
        lines.pop(0)
    elif found := re.fullmatch(r"/(?:[CD]/)?(.+)", lines[0]):
        party["account"] = _account(tag, found[1])
        lines.pop(0)
    elif option in {"C", "F"} or lines[0].startswith("/"):
        raise SwiftMtError(f":{tag}: doesn't start with an account or identifier")

    if option == "A":
        party["bic"] = _match(tag, _BIC, "\n".join(lines), "an optional account and a BIC")[0]
    elif option == "C":
        _match(tag, "", "\n".join(lines), "only an account")
    elif option == "B":
        if len(lines) > 1 or not (lines or party):
            raise SwiftMtError(f":{tag}: is not an account and a location")
        party["location"] = lines[0] if lines else None
    elif not 1 <= len(lines) <= 4:
        raise SwiftMtError(f":{tag}: doesn't have one to four lines of name and address")
    elif option == "F":
        numbered = [_match(tag, r"([1-8])/(.+)", line, "lines numbered 1/ to 8/") for line in lines]
        party["name_and_address"] = [line[2] for line in numbered if line[1] in "123"]
        # 4 and up: birth date and place, customer and national identity numbers
        if other := [Identifier(line[2]) for line in numbered if line[1] not in "123"]:
            party["other_identifiers"] = other
    else:
        party["name_and_address"] = lines
    return party


def parse_mt103(text: str) -> dict[str, Any]:
    fields = read_fields(text)
    _in_order("MT103", fields, _MT103_ORDER)
    payment: dict[str, Any] = {"remittance_information": None}
    single: dict[str, tuple[str, Callable[[str, str], Any]]] = {
        "20": ("reference", _line),
        "23B": ("bank_operation_code", _line),
        "26T": ("transaction_type_code", _line),
        "33B": ("instructed", _money),
        "36": ("exchange_rate", _decimal),
        "70": ("remittance_information", lambda _, value: value),
        "71A": ("details_of_charges", lambda tag, value: _match(tag, "OUR|SHA|BEN", value, "OUR, SHA or BEN")[0]),
        "71G": ("receiver_charges", _money),
        "72": ("sender_to_receiver_information", lambda _, value: value),
        "77B": ("regulatory_reporting", lambda _, value: value),
    }
    repeated: dict[str, tuple[str, Callable[[str, str], Any]]] = {
        "13C": ("time_indications", _line), "23E": ("instruction_codes", _line), "71F": ("sender_charges", _money),
    }
    for tag, value in fields:
        if tag == "32A":
            found = _match(tag, r"(\d{6})([A-Z]{3}[0-9,]+)", value, "a date, currency and amount")
            payment.update(value_date=_date(tag, found[1]), **_money(tag, found[2]))
        elif tag in single:
            name, read = single[tag]
            payment[name] = read(tag, value)
        elif tag in repeated:
            name, read = repeated[tag]
            payment.setdefault(name, []).append(read(tag, value))
        else:
            payment[_PARTIES[tag[:2]]] = _party(tag, value)
    instructed = payment.get("instructed", {}).get("currency", payment["currency"])
    if (instructed != payment["currency"]) != ("exchange_rate" in payment):
        raise SwiftMtError(":36: must be there exactly when :33B: and :32A: have different currencies")
    return {"payment": payment}


PARSERS: dict[str, Callable[[str], dict[str, Any]]] = {"MT103": parse_mt103, "MT940": parse_mt940}
