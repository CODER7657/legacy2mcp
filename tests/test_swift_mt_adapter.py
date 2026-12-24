"""Offline tests for the read-only SWIFT MT adapter. No real SWIFT system was used."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import time
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from legacy2mcp.adapters.base import AdapterError
from legacy2mcp.adapters.swift_mt_adapter import SwiftMtAdapter, _Masker
from legacy2mcp.adapters.swift_mt_parser import (
    Account,
    SwiftMtError,
    parse_mt103,
    parse_mt940,
    read_message,
    split_messages,
)
from legacy2mcp.config import (
    AdapterConfig,
    AuditConfig,
    Legacy2McpConfig,
    SecurityConfig,
    ServerConfig,
    SwiftMtAdapterSettings,
)
from legacy2mcp.server import Legacy2McpApp, build_adapter

FIXTURES = Path(__file__).parent / "fixtures" / "swift_mt"
SEPA = "mt940-sepa-structured-86.sta"

STATEMENT = """\
:20:STMT1
:25:37040044/0532013000EUR
:28C:00001/001
:60F:C251230EUR1000,00
:61:2512301231C100,00NTRFREF1//BANK1
FIRST ENTRY
:86:ONE LINE
AND ANOTHER
:61:2601020102D30,50NCHGNONREF
:61:2601020102RC10,00NRTIREF3
:86:166?00TRANSFER?20PURPOSE ?21TEXT?32A NAME
:62F:C260102EUR1059,50
:64:C260102EUR1059,50
:86:END OF STATEMENT
"""


def _adapter(folder: Path, **settings) -> SwiftMtAdapter:
    options = {key: settings.pop(key) for key in ("extensions", "encoding") if key in settings}
    return SwiftMtAdapter("mt", SwiftMtAdapterSettings(folders=[{"name": "in", "path": str(folder), **options}], **settings))


def _list(adapter: SwiftMtAdapter, **arguments) -> dict:
    return asyncio.run(adapter.invoke("mt_list_messages", {"folder": "in", **arguments}))


def _get(adapter: SwiftMtAdapter, file: str = "a.sta", **arguments) -> dict:
    return asyncio.run(adapter.invoke("mt_get_message", {"folder": "in", "file": file, **arguments}))


def _write(folder: Path, text: str, name: str = "a.sta") -> SwiftMtAdapter:
    (folder / name).write_text(text, encoding="utf-8", newline="")
    return _adapter(folder)


def _fin(text: str, kind: str = "940") -> str:
    return "{1:F01BANKBEBBAXXX0000000000}{2:I%s BANKDEFFXXXXN}{4:\n%s\n-}".replace(" ", "", 1) % (kind, text.rstrip("\n"))


# ---------------------------------------------------------------------- MT940


def test_stmtrecon_sepa_statement(tmp_path):
    """Expected values from stmtrecon-core's own test of this file."""
    shutil.copy(FIXTURES / SEPA, tmp_path)
    result = _get(_adapter(tmp_path), SEPA)
    assert [(entry["mark"], entry["signed_amount"]) for entry in result["entries"]] == [
        ("C", "415.75"), ("D", "-90.00"), ("RD", "90.00")]
    first = result["entries"][0]
    assert (first["value_date"], first["entry_date"]) == ("2026-01-28", "2026-01-29")
    assert first["information"]["purpose"] == "EREF+TEST-26-00417/SVWZ+INVOICE LOT-042/03"
    assert first["information"]["bank_code"] == "TSTXDE00XXX"
    assert first["information"]["account"] == "****0002"
    assert first["information"]["name"] == "Fictive Alloy Works GmbH"
    assert result["balance_check"] == {
        "ok": False, "difference": "0.01", "currency": "EUR",
        "computed_closing": "2415.75", "stated_closing": "2415.74", "would_balance_if": [],
    }


def test_statement_fields():
    result = parse_mt940(STATEMENT.rstrip("\n"))
    statement = result["statement"]
    assert (statement["reference"], statement["account"]) == ("STMT1", "37040044/0532013000EUR")
    assert (statement["statement_number"], statement["sequence_number"]) == ("00001", "001")
    assert statement["information"] == {"text": "END OF STATEMENT"}
    assert statement["partial"] is False
    assert result["balance_check"]["ok"] is True
    first, second, third = result["entries"]
    assert (first["reference"], first["bank_reference"], first["details"]) == ("REF1", "BANK1", "FIRST ENTRY")
    assert first["information"] == {"text": "ONE LINE\nAND ANOTHER"}
    assert (second["type"], second["information"]) == ("NCHG", None)
    assert third["signed_amount"] == Decimal("-10.00")  # a credit taken back
    assert third["information"]["purpose"] == "PURPOSE TEXT"


@pytest.mark.parametrize("line", [line for line in STATEMENT.splitlines() if line[:4] in {":60F", ":61:", ":62F"}])
def test_a_lost_or_repeated_line_never_looks_complete(line):
    lines = STATEMENT.splitlines()
    at = lines.index(line)
    for damaged in (lines[:at] + lines[at + 1:], lines[:at] + [line] + lines[at:]):
        try:
            assert parse_mt940("\n".join(damaged))["balance_check"]["ok"] is False
        except SwiftMtError:
            pass


def test_a_file_cut_anywhere_never_looks_complete():
    raw = _fin(STATEMENT)
    for end in range(1, len(raw)):
        with pytest.raises(SwiftMtError):
            read_message(split_messages(raw[:end])[0])
    closing = STATEMENT.index("EUR1059,50") + len("EUR1059,5")
    for end in range(1, closing):  # a bare file has no end mark, only its closing balance
        try:
            message = read_message(split_messages(STATEMENT[:end])[0])
            assert message.type is None or parse_mt940(message.text)["balance_check"]["ok"] is False
        except SwiftMtError:
            pass


def test_any_changed_digit_in_an_amount_is_noticed():
    for number, line in enumerate(lines := STATEMENT.splitlines()):
        if line[:4] not in {":60F", ":61:", ":62F"}:
            continue
        comma = line.index(",")
        for at in [i for i in range(comma - 2, comma + 3) if line[i].isdigit()]:
            changed = line[:at] + str((int(line[at]) + 1) % 10) + line[at + 1:]
            damaged = "\n".join([*lines[:number], changed, *lines[number + 1:]])
            assert parse_mt940(damaged)["balance_check"]["ok"] is False


@pytest.mark.parametrize(
    "extra, lead",
    [
        (":61:2601020102D30,50NCHGNONREF", {"entry": 2, "change": "removed"}),
        (":61:2601020102C7,00NTRFX", {"entry": 4, "change": "removed"}),
    ],
)
def test_a_mismatch_names_the_entries_that_would_explain_it(extra, lead):
    text = STATEMENT.rstrip("\n").replace(":62F:", f"{extra}\n:62F:")
    assert lead in parse_mt940(text)["balance_check"]["would_balance_if"]


def test_a_wrong_sign_is_named():
    check = parse_mt940(STATEMENT.rstrip("\n").replace("0102D30,50", "0102C30,50"))["balance_check"]
    assert check["difference"] == Decimal("61.00")
    assert check["would_balance_if"] == [{"entry": 2, "change": "sign_reversed"}]


@pytest.mark.parametrize(
    "opening, closing, value, entry, expected, proven",
    [
        ("251230", "260102", "251231", "0102", date(2026, 1, 2), True),
        ("251230", "260102", "260102", "1231", date(2025, 12, 31), True),
        # booked in December, valued in March before: the nearest year to the value date is wrong
        ("251219", "251222", "250301", "1220", date(2025, 12, 20), True),
        ("240228", "240301", "240229", "0229", date(2024, 2, 29), True),
        ("250101", "251231", "250203", "0203", date(2025, 2, 3), True),  # a yearly statement
        ("251229", "251230", "251230", "0102", date(2026, 1, 2), False),  # after the closing balance
    ],
)
def test_entry_date_year_comes_from_the_statement_period(opening, closing, value, entry, expected, proven):
    result = parse_mt940(f":20:X\n:25:1\n:28C:1\n:60F:C{opening}EUR1,\n:61:{value}{entry}C1,NTRFX\n:62F:C{closing}EUR2,")
    assert result["entries"][0]["entry_date"] == expected
    assert result["entries_with_unproven_year"] == ([] if proven else [1])


def test_wrapped_86_is_joined_before_it_is_split():
    purpose = "INVOICE 1 PAID FROM DE89370400440532013000 THANK YOU"
    whole = f"166?00TRANSFER?20{purpose[:27]}?21{purpose[27:]}?30BANKDEFF?31DE02120300000000202051?32A NAME"
    for width in range(1, len(whole)):  # every place a bank can break the line, also inside `?21`
        wrapped = f"{whole[:width]}\n{whole[width:]}"
        information = parse_mt940(STATEMENT.rstrip("\n").replace("ONE LINE\nAND ANOTHER", wrapped))["entries"][0]["information"]
        assert (information["purpose"], information["account"]) == (purpose, "DE02120300000000202051")


@pytest.mark.parametrize(
    "old, new, reason",
    [
        (":28C:00001/001\n", "", "in its order: 20 25 60F"),
        (":62F:C260102EUR1059,50\n", "", "in its order"),
        (":60F:C251230", ":60F:X251230", ":60F: is not a balance"),
        ("1000,00", "1000.00", ":60F: is not a balance"),
        ("1000,00", "10,00,00", "an amount that is not digits with one decimal comma"),
        ("1000,00", "1000,005", ":60F: has more decimals than its currency"),
        ("C100,00", "C100,001", ":61: has more decimals than its currency"),
        ("1000,00", "1234567890123,00", "an amount that is not digits with one decimal comma"),
        ("C251230", "C251330", "a date that doesn't exist"),
        ("2512301231C", "2512300230C", ":61: has an entry date that doesn't exist"),
        ("1231C100", "1231EC100", ":61: is not a statement entry"),
        ("FIRST ENTRY", "FIRST ENTRY\nSECOND LINE", ":61: has more than one line of details"),
        (":62F:C260102EUR", ":62F:C260102USD", "different currencies"),
        (":62F:C260102", ":62F:C251229", "dated before the opening balance"),
        ("?21TEXT", "?20TEXT", ":86: has subfields that are unknown, repeated or out of order"),
        ("?21TEXT", "?99TEXT", ":86: has subfields that are unknown, repeated or out of order"),
        ("AND ANOTHER", ":NS:ANOTHER", "a line after :86: is neither a field nor the continuation of one"),
        ("AND ANOTHER", "", "a line after :86: is neither a field nor the continuation of one"),
        ("ONE LINE", "X" * 10_001, ":86: is longer than any field"),
        ("37040044/0532013000EUR", "1" * 36, ":25: has an account longer than 35 characters"),
        (":62F:", "-\n:62F:", "text behind the end of the message"),
    ],
)
def test_statement_that_cannot_be_read_for_certain_is_refused(old, new, reason):
    assert STATEMENT.count(old) >= 1
    with pytest.raises(SwiftMtError) as error:
        parse_mt940(STATEMENT.rstrip("\n").replace(old, new, 1))
    assert reason in str(error.value)


def test_a_page_of_a_statement_says_so():
    assert parse_mt940(STATEMENT.rstrip("\n").replace(":60F:", ":60M:"))["statement"]["partial"] is True
    assert parse_mt940(STATEMENT.rstrip("\n").replace(":62F:", ":62M:"))["statement"]["partial"] is True


@pytest.mark.parametrize("money, valid", [
    ("JPY1,", True), ("JPY1,00", True), ("JPY1,25", False), ("KWD1,255", True), ("KWD1,2555", False), ("XAU1,23456", True)])
def test_decimals_of_the_currency(money, valid):
    text = PAYMENT.replace("EUR10,00", money)
    if valid:
        assert parse_mt103(text)["payment"]["amount"] == Decimal(money[3:].replace(",", ".") + "0")
    else:
        with pytest.raises(SwiftMtError, match=":32A: has more decimals than its currency"):
            parse_mt103(text)


def test_only_a_fin_file_has_dollar_separators():
    assert split_messages(":20:X\n:86:PAY $\n") == [":20:X\n:86:PAY $"]


def test_exact_decimals():
    """0,1 + 0,2 is not 0,3 in floats, and 15 digits don't fit one either."""
    text = (":20:X\n:25:1\n:28C:1\n:60F:C260101EUR99999999999,99\n:61:260101C0,1NTRFX\n:61:260101C0,2NTRFX\n"
            ":62F:C260101EUR100000000000,29")
    assert parse_mt940(text)["balance_check"]["ok"] is True


# ---------------------------------------------------------------------- MT103


def test_mt103(tmp_path):
    shutil.copy(FIXTURES / "mt103.fin", tmp_path)
    adapter = _adapter(tmp_path)
    result = _get(adapter, "mt103.fin")
    assert result["type"] == "MT103"
    assert result["header"] == {
        "sender": "BANKBEBBXXX", "receiver": "BANKDEFFXXX", "possible_duplicate": True, "test_message": False,
        "user_reference": "MSG0001", "uetr": "180f1e65-90e0-44d5-a49a-92b55eb3025f",
    }
    assert result["payment"] == {
        "reference": "PAY-2026-0001",
        "bank_operation_code": "CRED",
        "value_date": "2026-01-15", "currency": "EUR", "amount": "1250.5",
        "instructed": {"currency": "USD", "amount": "1361.17"},
        "exchange_rate": "0.9184",
        "ordering_customer": {
            "account": "****7034",
            "name_and_address": ["EXAMPLE EXPORTS NV", "RUE DE LA LOI 1", "1000 BRUSSELS"],
        },
        "ordering_institution": {"bic": "BANKBEBB"},
        "account_with_institution": {"clearing_code": "FW021000089", "name_and_address": ["EXAMPLE BANK", "NEW YORK"]},
        "beneficiary": {
            "account": "****3000",
            "name_and_address": ["SAMPLE IMPORTS GMBH", "HAUPTSTRASSE 5", "10115 BERLIN"],
        },
        "remittance_information": "INVOICE 2026-17 FROM ACCOUNT\n****7034",
        "details_of_charges": "SHA",
        "sender_charges": [{"currency": "EUR", "amount": "3"}],
    }
    assert _list(adapter)["messages"] == [{
        "file": "mt103.fin", "message": 1, "type": "MT103", "type_inferred": False,
        "reference": "PAY-2026-0001", "date": "2026-01-15",
    }]


def test_received_message_swaps_sender_and_receiver():
    raw = ("{1:F01BANKDEFFAXXX2222123456}{2:O9401200260115BANKBEBBAXXX22221234562601151201N}"
           "{4:\n" + STATEMENT.rstrip("\n") + "\n-}")
    header = read_message(split_messages(raw)[0]).header
    assert header is not None
    assert (header["sender"], header["receiver"]) == ("BANKBEBBXXX", "BANKDEFFXXX")


PAYMENT = """\
:20:P1
:23B:CRED
:32A:260115EUR10,00
:50K:/BE68539007547034
PAYER
:59:/DE89370400440532013000
PAYEE
:71A:SHA"""


@pytest.mark.parametrize(
    "old, new, expected",
    [
        (":50K:/BE68539007547034\nPAYER", ":50A:/BE68539007547034\nBANKBEBB", {"account": "BE68539007547034", "bic": "BANKBEBB"}),
        (":50K:/BE68539007547034\nPAYER", ":50K:/C/123456789\nPAYER", {"account": "123456789", "name_and_address": ["PAYER"]}),
        (":50K:/BE68539007547034\nPAYER", ":50F:/BE68539007547034\n1/PAYER\n2/STREET 1\n3/BE/BRUSSELS\n",
         {"account": "BE68539007547034", "name_and_address": ["PAYER", "STREET 1", "BE/BRUSSELS"]}),
        (":50K:/BE68539007547034\nPAYER", ":50F:CCPT/BE/P1234567\n1/PAYER\n4/19700131",
         {"identifier_type": "CCPT", "identifier_country": "BE", "identifier": "P1234567",
          "name_and_address": ["PAYER"], "other_identifiers": ["19700131"]}),
    ],
)
def test_party_options(old, new, expected):
    assert parse_mt103(PAYMENT.replace(old, new.rstrip("\n")))["payment"]["ordering_customer"] == expected


@pytest.mark.parametrize(
    "old, new, reason",
    [
        (":23B:CRED\n", "", "in its order"),
        (":71A:SHA", ":71A:SHA\n:99Z:X", "in its order"),
        (":71A:SHA", ":71A:ALL", ":71A: is not OUR, SHA or BEN"),
        ("EUR10,00", "10,00", ":32A: is not a date, currency and amount"),
        ("\nPAYER", "", ":50K: doesn't have one to four lines"),
        ("\nPAYER", "\nA\nB\nC\nD\nE", ":50K: doesn't have one to four lines"),
        (":50K:", ":50A:", ":50A: is not an optional account and a BIC"),
        (":50K:/BE68539007547034", ":50F:PAYER", ":50F: doesn't start with an account or identifier"),
        (":50K:/BE68539007547034", ":50K:/", ":50K: doesn't start with an account or identifier"),
        # a rate without a second currency, or the other way round: a field was lost
        (":50K:", ":36:1,1\n:50K:", ":36: must be there exactly when"),
        (":50K:", ":33B:USD11,00\n:50K:", ":36: must be there exactly when"),
    ],
)
def test_payment_that_cannot_be_read_for_certain_is_refused(old, new, reason):
    with pytest.raises(SwiftMtError) as error:
        parse_mt103(PAYMENT.replace(old, new, 1))
    assert reason in str(error.value)


# ---------------------------------------------------------------------- files


def test_one_bad_message_does_not_hide_the_others(tmp_path):
    cut = _fin(STATEMENT)[:-40]
    adapter = _write(tmp_path, "$\r\n".join([_fin(STATEMENT), cut, _fin(PAYMENT, "103"), _fin(":20:OTHER", "199")]).replace("\n", "\r\n"))
    listed = _list(adapter)["messages"]
    assert [message.get("type") for message in listed] == ["MT940", None, "MT103", "MT199"]
    assert listed[1] == {"file": "a.sta", "message": 2, "error": "the message is cut off: block 4 has no end."}
    assert listed[3]["note"] == "type not supported by get_message"
    assert _get(adapter, message=3)["payment"]["reference"] == "P1"
    for number, reason in ((2, "cut off"), (4, "this is MT199"), (5, "there is no message 5")):
        with pytest.raises(AdapterError, match=reason):
            _get(adapter, message=number)


def test_bare_file_with_several_statements(tmp_path):
    adapter = _write(tmp_path, STATEMENT + "-\n" + STATEMENT.replace("STMT1", "STMT2") + "-\n")
    assert [message["reference"] for message in _list(adapter)["messages"]] == ["STMT1", "STMT2"]
    assert _get(adapter, message=2)["statement"]["reference"] == "STMT2"


@pytest.mark.parametrize(
    "raw, reason",
    [
        (b"", "starts with neither"),
        (b"HEADER\n:20:X", "starts with neither"),
        (b"{4:\n:20:X\n-}", "starts with neither"),
        (b"\x00\x01:20:X", "control characters"),
        (STATEMENT.encode("utf-16"), "control characters"),
        (b":20:X" + b" " * 2_000_000, "larger than max_file_bytes"),
    ],
)
def test_unreadable_file_is_listed_with_its_error(tmp_path, raw, reason):
    (tmp_path / "a.sta").write_bytes(raw)
    (entry,) = _list(_adapter(tmp_path))["messages"]
    assert entry["message"] is None and reason in entry["error"]
    with pytest.raises(AdapterError, match=reason):
        _get(_adapter(tmp_path))


def test_acknowledgement_is_listed_not_parsed(tmp_path):
    ack = "{1:F21BANKBEBBAXXX2222123456}{4:{177:2601151201}{451:0}}"
    listed = _list(_write(tmp_path, ack + _fin(STATEMENT)))["messages"]
    assert [message["type"] for message in listed] == [None, "MT940"]
    assert listed[0]["note"] == "network acknowledgement"


def test_dos_end_of_file_mark_is_ignored(tmp_path):
    assert _get(_write(tmp_path, STATEMENT + "\x1a"))["balance_check"]["ok"] is True


def test_encodings(tmp_path):
    text = STATEMENT.replace("FIRST ENTRY", "MÜLLER")
    (tmp_path / "a.sta").write_bytes(text.encode("latin-1"))
    assert _get(_adapter(tmp_path))["entries"][0]["details"] == "MÜLLER"
    (tmp_path / "a.sta").write_bytes(text.encode("cp850"))  # reads as a control character in latin-1
    with pytest.raises(AdapterError, match="encoding is not the configured one"):
        _get(_adapter(tmp_path))
    assert _get(_adapter(tmp_path, encoding="cp850"))["entries"][0]["details"] == "MÜLLER"
    with pytest.raises(AdapterError, match="is not utf-8 text"):
        _get(_adapter(tmp_path, encoding="utf-8"))


def test_only_the_folders_own_files_can_be_opened(tmp_path):
    inbox = tmp_path / "in"
    (inbox / "sub").mkdir(parents=True)
    for path in (tmp_path / "secret.sta", inbox / "sub" / "b.sta", inbox / "notes.csv", inbox / "a.sta"):
        path.write_text(STATEMENT)
    adapter = _adapter(inbox)
    assert [message["file"] for message in _list(adapter)["messages"]] == ["a.sta"]
    for name in ("../secret.sta", "..\\secret.sta", str(tmp_path / "secret.sta"), "sub/b.sta", "./a.sta", "notes.csv",
                 "a.sta:stream", "a.sta::$DATA", "a.sta.", "..", "sub"):
        with pytest.raises(AdapterError, match="No such file") as error:
            _get(adapter, name)
        assert str(tmp_path) not in str(error.value)


def test_links_out_of_the_folder_or_to_another_extension_are_not_followed(tmp_path):
    inbox = tmp_path / "in"
    inbox.mkdir()
    (tmp_path / "secret.sta").write_text(STATEMENT)
    (inbox / "key.pem").write_text(STATEMENT)
    try:
        os.symlink(tmp_path / "secret.sta", inbox / "out.sta")
        os.symlink(inbox / "key.pem", inbox / "key.sta")
    except OSError:
        pytest.skip("symlinks are not available")
    assert _list(_adapter(inbox))["messages"] == []


def test_limits_say_that_something_was_left_out(tmp_path):
    for index in range(4):
        path = tmp_path / f"{index}.sta"
        path.write_text(STATEMENT)
        os.utime(path, (1_000 + index, 1_000 + index))
    listed = _list(_adapter(tmp_path), limit=2)
    assert ([message["file"] for message in listed["messages"]], listed["truncated"]) == (["3.sta", "2.sta"], True)
    assert _list(_adapter(tmp_path), limit=4)["truncated"] is False
    assert _list(_adapter(tmp_path, max_scan_files=3))["truncated"] is True
    assert _list(_adapter(tmp_path), type="MT103")["messages"] == []

    first = _get(_adapter(tmp_path, max_entries=2), "0.sta")
    assert ([entry["number"] for entry in first["entries"]], first["entry_count"], first["more_entries"]) == ([1, 2], 3, True)
    assert first["balance_check"]["ok"] is True  # over all entries, not only those returned
    rest = _get(_adapter(tmp_path, max_entries=2), "0.sta", first_entry=3)
    assert ([entry["number"] for entry in rest["entries"]], rest["more_entries"]) == ([3], False)
    with pytest.raises(AdapterError, match="there is no entry 4"):
        _get(_adapter(tmp_path), "0.sta", first_entry=4)


def test_whole_numbers_may_arrive_as_floats(tmp_path):
    adapter = _write(tmp_path, STATEMENT)
    assert _get(adapter, message=1.0, first_entry=2.0)["entries"][0]["number"] == 2
    assert _list(adapter, limit=1.0)["count"] == 1


def test_folder_description_is_shown(tmp_path):
    settings = SwiftMtAdapterSettings.model_validate(
        {"folders": [{"name": "in", "path": str(tmp_path), "description": "Bank statements."}]})
    for tool in SwiftMtAdapter("mt", settings).discover_tools():
        assert tool.input_schema["properties"]["folder"]["description"] == "Configured folder name. in: Bank statements."


def test_missing_folder_does_not_show_its_path(tmp_path):
    with pytest.raises(AdapterError) as error:
        _list(_adapter(tmp_path / "gone"))
    assert str(error.value) == "Folder 'in' does not exist or can't be read."


# ---------------------------------------------------------------------- masking


@pytest.mark.parametrize(
    "text, masked",
    [
        ("DE89370400440532013000", "****3000"),
        ("IBAN DE89 3704 0044 0532 0130 00 INVOICE 5", "IBAN ****3000 INVOICE 5"),
        ("SVWZ+DE89370400440532013000EREF+1", "SVWZ+****3000EREF+1"),
        ("de89370400440532013000", "****3000"),
        ("DE89 3704 0044\n0532 0130 00", "****3000"),
        ("DE89-370400440-532013000", "****3000"),
        ("BE68539007547034 AND NL91ABNA0417164300", "****7034 AND ****4300"),
        ("DE00000000000000000001", "****0001"),  # a wrong check digit is still an account
        ("DE8937040044053201", "****3201"),  # cut short
        ("DE8937040044053201 PAID", "****3201 PAID"),
        ("DE00000000000000\n000001 PAID", "****0001 PAID"),  # wrapped, with a wrong check digit
        ("\u0130T12 \u0131T12 1234567890123", "\u0130T12 \u0131T12 1234567890123"),  # letters that lower to `i`
        ("NO12DE89370400440532013000", "****3000"),  # two that overlap
        ("GB82 WEST 1234 5698 7654 32", "****5432"),
        # not accounts
        ("DE89 2024 RENT PAID FULL OK", "DE89 2024 RENT PAID FULL OK"),
        ("INVOICE DE26 LOT 12345 OF MAY", "INVOICE DE26 LOT 12345 OF MAY"),
        ("RF18539007547034", "RF18539007547034"),  # an ISO 11649 creditor reference
        ("180f1e65-90e0-44d5-a49a-92b55eb3025f", "180f1e65-90e0-44d5-a49a-92b55eb3025f"),
        ("STMT_20260128093015.sta", "STMT_20260128093015.sta"),
    ],
)
def test_iban_masking(text, masked):
    assert _Masker(None, True).text(text) == masked


def test_an_iban_is_masked_wherever_its_line_breaks(tmp_path):
    iban = "DE89370400440532013000"
    for width in range(1, len(iban)):
        assert _Masker(None, True).text(f"FROM {iban[:width]}\n{iban[width:]} PAID") == "FROM ****3000 PAID"


def test_an_account_is_masked_wherever_the_message_repeats_it(tmp_path):
    text = (STATEMENT.replace(":20:STMT1", ":20:0532013000").replace("FIRST ENTRY", "FROM 0532 013 000")
            .replace("ONE LINE\nAND ANOTHER", "ACCOUNT 05320\n13000 OR 053/2013000 OR 532013000").replace("PURPOSE ?21TEXT", "TO 05320?2113000"))
    adapter = _write(tmp_path, text)
    result, listed = _get(adapter), _list(adapter)
    assert result["statement"]["account"] == "****3000"
    assert result["entries"][0]["details"] == "FROM ****3000"
    assert result["entries"][0]["information"] == {"text": "ACCOUNT ****3000 OR ****3000 OR ****3000"}
    assert result["entries"][2]["information"]["purpose"] == "TO ****3000"
    assert (listed["messages"][0]["reference"], listed["messages"][0]["account"]) == ("****3000", "****3000")
    assert _get(_adapter(tmp_path, mask_accounts=False))["statement"]["account"] == "37040044/0532013000EUR"


@pytest.mark.parametrize("reference", ["0532013000", "532013000", "370400440532013000", "0532 0130 00"])
def test_the_account_number_inside_an_iban_is_masked_on_its_own(tmp_path, reference):
    text = STATEMENT.replace("37040044/0532013000EUR", "DE89370400440532013000").replace("NTRFREF1", f"NTRF{reference}")
    adapter = _write(tmp_path, text.replace("STMT1", reference))
    result = _get(adapter)
    assert (result["statement"]["reference"], result["entries"][0]["reference"]) == ("****3000", "****3000")
    assert _list(adapter)["messages"][0]["reference"] == "****3000"


def test_overlapping_accounts_are_masked_as_one():
    masker = _Masker([Account("12345"), Account("456789012345")], True)
    assert masker.text("PAY 123456789012345 NOW") == "PAY ****2345 NOW"


def test_without_masking_every_listed_name_opens_and_none_is_logged(tmp_path):
    _write(tmp_path, STATEMENT, "0532013000.sta")
    adapter = _adapter(tmp_path, mask_accounts=False)
    tool = adapter.discover_tools()[1]
    assert _list(adapter)["messages"][0]["file"] == "0532013000.sta"
    assert _get(adapter, "0532013000.sta")["balance_check"]["ok"] is True
    assert "not" not in tool.input_schema["properties"]["file"]
    assert "file" not in tool.metadata["audit_log_arguments"]


def test_a_long_number_in_the_reference_of_an_unknown_message_is_masked(tmp_path):
    adapter = _write(tmp_path, _fin(":20:0532013000\n:79:TEXT", "199"))
    assert _list(adapter)["messages"][0]["reference"] == "****3000"


def test_masking_stays_fast_with_thousands_of_accounts(tmp_path):
    entries = "".join(
        f":61:2601020102C0,00NTRFX\n:86:166?20FROM {number:010}?31DE8937040044{number:010}\n" for number in range(10**9, 10**9 + 9_000))
    adapter = _write(tmp_path, STATEMENT.replace(":62F:", entries + ":62F:"))
    started = time.monotonic()
    result = _get(adapter, first_entry=9_003)
    _list(adapter)
    assert time.monotonic() - started < 20  # a pattern per account took minutes on a slow machine
    assert result["entries"][0]["information"]["purpose"] == "FROM ****8999"


def test_reading_stays_fast_with_long_broken_fields(tmp_path):
    broken = ":20:" + "x" * 9_900 + "\nq\n:25:1\n:28C:1\n:60F:C260101EUR0,\n:62F:C260101EUR0,\n"
    started = time.monotonic()
    listed = _list(_write(tmp_path, broken * 90))["messages"]
    assert time.monotonic() - started < 5
    assert {message["error"] for message in listed} == {":20: is not one line of text."}


def test_personal_identifiers_are_masked_completely(tmp_path):
    payment = PAYMENT.replace(":50K:/BE68539007547034\nPAYER", ":50F:CCPT/BE/P1234567\n1/PAYER\n4/19700131")
    result = _get(_write(tmp_path, _fin(payment, "103")))
    assert result["payment"]["ordering_customer"] == {
        "identifier_type": "CCPT", "identifier_country": "BE", "identifier": "****",
        "name_and_address": ["PAYER"], "other_identifiers": ["****"],
    }


def test_account_in_a_file_name_is_masked_and_the_masked_name_opens_it(tmp_path):
    name = "DE89370400440532013000_20260102.sta"
    adapter = _write(tmp_path, STATEMENT, name)
    assert _list(adapter)["messages"][0]["file"] == "****3000_20260102.sta"
    assert _get(adapter, "****3000_20260102.sta")["file"] == "****3000_20260102.sta"
    with pytest.raises(AdapterError, match="No such file"):
        _get(adapter, name)
    _write(tmp_path, STATEMENT, "DE02120300000000203000_20260102.sta")
    with pytest.raises(AdapterError, match="Several files"):
        _get(adapter, "****3000_20260102.sta")


@pytest.mark.parametrize(
    "name, shown",
    [("0532013000_20260102.sta", "****3000_20260102.sta"), ("stmt-20260128093015-0001.sta", "stmt-20260128093015-0001.sta"),
     ("260128.sta", "260128.sta"), ("DE89 3704 0044 0532 0130 00.sta", "****3000.sta"),
     ("DE89-3704-0044-0532-0130-01.sta", "****3001.sta"), ("De89 3704 0044 0532 0130 00.sta", "****3000.sta"), ("DE26 from 2026 data.sta", "DE26 from 2026 data.sta")],
)
def test_domestic_account_in_a_file_name_is_masked(tmp_path, name, shown):
    adapter = _write(tmp_path, "no statement", name)
    (entry,) = _list(adapter)["messages"]
    assert entry["file"] == shown and entry["error"].startswith(f"'{shown}'")
    allowed = adapter.discover_tools()[1].input_schema["properties"]["file"]["not"]["pattern"]
    assert (re.search(allowed, name) is None) == (name == shown) and re.search(allowed, shown) is None


def test_errors_never_quote_the_message(tmp_path):
    lines = STATEMENT.splitlines()
    for number, line in enumerate(lines):
        tag, _, value = line.rpartition(":")
        adapter = _write(tmp_path, "\n".join([*lines[:number], f"{tag}:CANARY{value}\n:CANARY", *lines[number + 1:]]))
        with pytest.raises(AdapterError) as error:
            _get(adapter)
        assert "CANARY" not in str(error.value)
        assert "CANARY" not in json.dumps(_list(adapter))


# ---------------------------------------------------------------------- server


def test_tools_are_closed_and_read_only(tmp_path):
    tools = _adapter(tmp_path).discover_tools()
    assert [tool.name for tool in tools] == ["mt_list_messages", "mt_get_message"]
    for tool in tools:
        assert tool.input_schema["additionalProperties"] is False
        assert tool.input_schema["properties"]["folder"]["enum"] == ["in"]
        assert tool.metadata["side_effect"] == "read"


@pytest.mark.parametrize(
    "settings",
    [
        {"folders": []},
        {"folders": [{"name": "a", "path": "x"}, {"name": "a", "path": "y"}]},
        {"folders": [{"name": " ", "path": "x"}]},
        {"folders": [{"name": "a", "path": "x", "extensions": []}]},
        {"folders": [{"name": "a", "path": "x", "extensions": ["."]}]},
        {"folders": [{"name": "a", "path": "x", "encoding": "nope"}]},
        {"folders": [{"name": "a", "path": "x", "encoding": "hex"}]},
        {"folders": [{"name": "a", "path": "x"}], "allow_write_operations": True},
        {"folders": [{"name": "a", "path": "x"}], "unknown": 1},
    ],
)
def test_settings_reject_mistakes(settings):
    with pytest.raises(ValidationError):
        SwiftMtAdapterSettings.model_validate(settings)


def test_extensions_default_and_normalisation():
    folder = SwiftMtAdapterSettings.model_validate({"folders": [{"name": "a", "path": "x"}]}).folders[0]
    assert folder.extensions == [".fin", ".mt", ".sta", ".txt"]
    custom = SwiftMtAdapterSettings.model_validate({"folders": [{"name": "a", "path": "x", "extensions": ["STA", ".940"]}]})
    assert custom.folders[0].extensions == [".sta", ".940"]


def test_calls_are_audited_without_message_content(tmp_path):
    inbox, log = tmp_path / "in", tmp_path / "audit.jsonl"
    inbox.mkdir()
    (inbox / "a.sta").write_text(STATEMENT)
    (inbox / "bad.sta").write_text(STATEMENT.replace("1000,00", "0532013000"))
    adapter = AdapterConfig(id="mt", type="swift_mt", config={"folders": [{"name": "in", "path": str(inbox)}]})
    assert isinstance(build_adapter(adapter), SwiftMtAdapter)
    app = Legacy2McpApp(Legacy2McpConfig(
        server=ServerConfig(name="t"), adapters=[adapter],
        security=SecurityConfig(audit=AuditConfig(enabled=True, path=str(log)))))
    try:
        listed = json.loads(asyncio.run(app._dispatch("mt_list_messages", {"folder": "in"}))[0].text)
        assert {message["file"] for message in listed["messages"]} == {"a.sta", "bad.sta"}
        asyncio.run(app._dispatch("mt_get_message", {"folder": "in", "file": "a.sta"}))
        for file in ("bad.sta", "1234567890.sta", "DE89370400440532013000.sta"):
            with pytest.raises(ValueError):
                asyncio.run(app._dispatch("mt_get_message", {"folder": "in", "file": file}))
    finally:
        app.close()
    logged = log.read_text(encoding="utf-8")
    assert '"a.sta"' in logged and "tool_call_success" in logged and "tool_call_error" in logged
    for secret in ("0532013000", "1234567890", "DE8937", "STMT1", "PURPOSE"):
        assert secret not in logged
