import pytest

from core.rules.stock import (
    Bucket,
    Check,
    FileFormatError,
    Row,
    SizeResult,
    balance,
    batches,
    parse_file,
    plan,
    reconcile,
    unaccounted,
)

CATALOG = {"2000000000011": 1, "2000000000028": 1, "2000000000035": 2, "2000000000042": 3}
WAREHOUSES = {"Север": 10, "Юг": 20}
WRITABLE = {"Север"}


def run(lines: list[str]):
    rows = parse_file("\n".join(["баркод;склад;остаток", *lines]))
    result = plan(rows, CATALOG, WAREHOUSES, WRITABLE)
    counts, ok = balance(rows, result.outcomes)
    assert ok
    return result, counts


def buckets(lines: list[str]) -> list[Bucket]:
    return [o.bucket for o in run(lines)[0].outcomes]


@pytest.mark.parametrize("amount, reason", [
    ("-3", "отрицательный"), ("12,5", "дробный"), ("3.5", "дробный"), ("", "пустой"),
    ("н/д", "не число"), ("abc", "не число"),
])
def test_bad_values_are_skipped_not_zeroed(amount, reason):
    result, _ = run([f"2000000000035;Север;{amount}"])
    [outcome] = result.outcomes
    assert outcome.bucket is Bucket.BAD_VALUE and reason in outcome.reason
    assert result.writes == {}


def test_zero_is_sent():
    assert run(["2000000000035;Север;0"])[0].writes == {10: {2: 0}}


@pytest.mark.parametrize("lines, expected", [
    (["2000000000035;Север;5", "2000000000035;Север;5"], [Bucket.SENT, Bucket.DUPLICATE]),
    (["2000000000035;Север;5", "2000000000035;Север;6"], [Bucket.CONFLICT, Bucket.CONFLICT]),
    (["2000000000035;Север;5", "2000000000035;Север;н/д"], [Bucket.CONFLICT, Bucket.BAD_VALUE]),
    (["2000000000035;Север;5", "2000000000035;Юг;6"], [Bucket.SENT, Bucket.CLOSED_WAREHOUSE]),
    (["2000000000035;Восток;5"], [Bucket.UNKNOWN_WAREHOUSE]),
    (["9999999999999;Север;5"], [Bucket.UNKNOWN_BARCODE]),
    (["9999999999999;Юг;5"], [Bucket.CLOSED_WAREHOUSE]),
    (["abc;Север;5", "2000000000035;;5", "2000000000035;Север;5;1"], [Bucket.BAD_VALUE] * 3),
])
def test_buckets(lines, expected):
    assert buckets(lines) == expected


def test_conflict_skips_the_whole_group():
    result, _ = run(["2000000000035;Север;5", "2000000000035;Север;6", "2000000000035;Север;5"])
    assert result.writes == {}


def test_barcodes_of_one_size_are_summed_per_warehouse():
    result, counts = run(["2000000000011;Север;3", "2000000000028;Север;4", "2000000000042;Север;1"])
    assert result.writes == {10: {1: 7, 3: 1}}
    assert counts[Bucket.SENT] == 3


def test_size_with_a_bad_barcode_row_sends_the_good_part():
    result, _ = run(["2000000000011;Север;3", "2000000000028;Север;-1"])
    assert result.writes == {10: {1: 3}}


def test_closed_warehouse_never_planned():
    result, _ = run(["2000000000035;Юг;5"])
    assert result.writes == {}


def test_header_must_match():
    with pytest.raises(FileFormatError):
        parse_file("barcode;wh;qty\n1;Север;1")


def test_blank_lines_are_not_rows():
    rows = parse_file("﻿баркод;склад;остаток\n\n2000000000035;Север;5\n\n")
    assert [r.line for r in rows] == [3]


def test_balance_catches_a_lost_or_doubled_row():
    rows = [Row(2, "1", "Север", "1"), Row(3, "2", "Север", "1")]
    outcomes = plan(rows, {}, WAREHOUSES, WRITABLE).outcomes
    assert not balance(rows, outcomes[:1])[1]
    assert not balance(rows, [outcomes[0], outcomes[0]])[1]


def test_batches_of_1000():
    assert [len(b) for b in batches({i: 1 for i in range(2500)})] == [1000, 1000, 500]


def test_reconcile():
    assert reconcile({1: 5, 2: 0, 3: 7}, {1: 5, 2: 1}) == {
        1: SizeResult(5, 5, Check.OK), 2: SizeResult(0, 1, Check.MISMATCH), 3: SizeResult(7, None, Check.MISMATCH)}


def test_unaccounted_names_lost_and_double_lines():
    rows = parse_file("баркод;склад;остаток\n111;Север;1\n222;Север;2\n333;Север;3\n")
    result = plan(rows, {"111": 1, "222": 2, "333": 3}, {"Север": 9}, {"Север"})
    assert unaccounted(rows, result.outcomes) == ""
    broken = [result.outcomes[0], result.outcomes[0], result.outcomes[2]]  # line 2 twice, line 3 lost
    assert unaccounted(rows, broken) == ("строка 3 (222;Север;2) не попала ни в одну группу; "
                                               "строка 2 учтена 2 раза")


def test_file_quirks_from_spreadsheet_exports():
    """A BOM, Windows line ends, spaces around cells and a header in another case all parse to the same rows."""
    rows = parse_file("﻿ Баркод ; СКЛАД ;остаток\r\n2000000000011 ; Север ; 7 \r\n\r\n")
    assert [(r.line, r.barcode, r.warehouse, r.amount_text) for r in rows] == [(2, "2000000000011", "Север", "7")]


@pytest.mark.parametrize("line, reason", [
    ("2000000000011;Север;7;лишнее", "в строке 4 столбцов вместо 3"),
    ("2000000000011;Север", "в строке 2 столбцов вместо 3"),
    ("2000000000011;Север;+7", "остаток не число"),
    ("2000000000011;Север;1e3", "остаток не число"),
    ("20000000000-11;Север;7", "баркод пустой или не из цифр"),
])
def test_malformed_rows_are_bad_values(line, reason):
    outcome = run([line])[0].outcomes[0]
    assert (outcome.bucket, outcome.reason) == (Bucket.BAD_VALUE, reason)
