"""Stock rules: which bucket each file row lands in, what to send, what the read-back found. No I/O."""

import csv
import re
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum

HEADER = ["баркод", "склад", "остаток"]
BATCH = 1000


class Bucket(StrEnum):
    SENT = "sent"
    DUPLICATE = "duplicate"
    BAD_VALUE = "bad_value"
    CONFLICT = "conflict"
    UNKNOWN_WAREHOUSE = "unknown_warehouse"
    CLOSED_WAREHOUSE = "closed_warehouse"
    UNKNOWN_BARCODE = "unknown_barcode"


class Check(StrEnum):
    OK = "ok"
    MISMATCH = "mismatch"
    WRITE_FAILED = "write_failed"
    READ_FAILED = "read_failed"


class FileFormatError(ValueError):
    pass


@dataclass(frozen=True, slots=True)
class Row:
    line: int
    barcode: str
    warehouse: str
    amount_text: str
    columns: int = 3


@dataclass(frozen=True, slots=True)
class Outcome:
    row: Row
    bucket: Bucket
    reason: str
    chrt_id: int | None = None


@dataclass(frozen=True, slots=True)
class SizeResult:
    sent: int
    read: int | None
    check: Check


@dataclass(frozen=True, slots=True)
class Plan:
    outcomes: list[Outcome]
    writes: dict[int, dict[int, int]]  # warehouse id -> chrtId -> amount


def parse_file(text: str) -> list[Row]:
    reader = csv.reader(text.lstrip("﻿").splitlines(), delimiter=";")
    header = next(reader, None)
    if header is None or [cell.strip().lower() for cell in header] != HEADER:
        raise FileFormatError("Первая строка файла должна быть «баркод;склад;остаток».")
    rows = []
    for line, cells in enumerate(reader, 2):
        if not cells:
            continue
        padded = [cell.strip() for cell in cells] + [""] * (3 - len(cells))
        rows.append(Row(line, padded[0], padded[1], padded[2], len(cells)))
    return rows


def row_problem(row: Row) -> str | None:
    """Why a row cannot be sent on its own merits, or None."""
    text = row.amount_text
    if row.columns != 3:
        return f"в строке {row.columns} столбцов вместо 3"
    if not re.fullmatch(r"\d+", row.barcode):
        return "баркод пустой или не из цифр"
    if not row.warehouse:
        return "склад не указан"
    if not text:
        return "остаток пустой"
    if re.fullmatch(r"-\d+", text):
        return "отрицательный остаток, ошибка учёта склада"
    if re.fullmatch(r"-?\d+[.,]\d+", text):
        return "дробный остаток"
    if not re.fullmatch(r"\d+", text):
        return "остаток не число"
    return None


def plan(rows: list[Row], catalog: Mapping[str, int], warehouses: Mapping[str, int],
         writable: Collection[str], ordered: Mapping[tuple[str, int], int] | None = None) -> Plan:
    """ordered: pieces per (warehouse, size) in orders taken after the file was saved. They lower the size's total."""
    ordered = ordered or {}
    groups: dict[tuple[str, str], list[Row]] = defaultdict(list)
    for row in rows:
        groups[(row.warehouse, row.barcode)].append(row)
    outcomes = []
    writes: dict[int, dict[int, int]] = defaultdict(lambda: defaultdict(int))
    for row in rows:
        group = groups[(row.warehouse, row.barcode)]
        chrt_id = catalog.get(row.barcode)
        if problem := row_problem(row):
            bucket, reason = Bucket.BAD_VALUE, problem
        elif row.warehouse not in warehouses:
            bucket, reason = Bucket.UNKNOWN_WAREHOUSE, f"склада «{row.warehouse}» нет в списке складов API"
        elif len({r.amount_text for r in group}) > 1:
            lines = ", ".join(str(r.line) for r in group)
            bucket, reason = Bucket.CONFLICT, f"баркод на этом складе с разными остатками, строки {lines}"
        elif row is not group[0]:
            bucket, reason = Bucket.DUPLICATE, f"повтор строки {group[0].line}, учтён один раз"
        elif row.warehouse not in writable:
            bucket, reason = Bucket.CLOSED_WAREHOUSE, "запись в этот склад выключена в настройках"
        elif chrt_id is None:
            bucket, reason = Bucket.UNKNOWN_BARCODE, "баркода нет в каталоге"
        else:
            n = ordered.get((row.warehouse, chrt_id), 0)
            bucket, reason = Bucket.SENT, f"минус {n} шт. в заказах после файла" if n else ""
            writes[warehouses[row.warehouse]][chrt_id] += int(row.amount_text)
        outcomes.append(Outcome(row, bucket, reason, chrt_id))
    for (name, item), n in ordered.items():
        if item in writes.get(warehouses.get(name, -1), {}):
            writes[warehouses[name]][item] = max(0, writes[warehouses[name]][item] - n)
    return Plan(outcomes, {wid: dict(sizes) for wid, sizes in writes.items()})


def balance(rows: list[Row], outcomes: list[Outcome]) -> tuple[dict[Bucket, int], bool]:
    """Bucket counts, and whether every row landed in exactly one bucket."""
    counts = Counter(o.bucket for o in outcomes)
    lines = Counter(o.row.line for o in outcomes)
    ok = sum(counts.values()) == len(rows) and lines == Counter(r.line for r in rows)
    return {b: counts.get(b, 0) for b in Bucket}, ok


def unaccounted(rows: list[Row], outcomes: list[Outcome], show: int = 3) -> str:
    """Which file lines broke the balance: lines in no bucket, lines in more than one. Empty when balanced."""
    seen = Counter(o.row.line for o in outcomes)
    lost = [r for r in rows if not seen[r.line]]
    twice = sorted(line for line, n in seen.items() if n > 1)
    parts = [f"строка {r.line} ({r.barcode};{r.warehouse};{r.amount_text}) не попала ни в одну группу" for r in lost[:show]]
    parts += [f"строка {line} учтена {seen[line]} раза" for line in twice[:show]]
    rest = len(lost) + len(twice) - len(parts)
    return "; ".join(parts) + (f"; и ещё {rest}" if rest > 0 else "")


def batches(sizes: Mapping[int, int], size: int = BATCH) -> Iterable[dict[int, int]]:
    items = sorted(sizes.items())
    for start in range(0, len(items), size):
        yield dict(items[start:start + size])


def reconcile(sent: Mapping[int, int], read: Mapping[int, int]) -> dict[int, SizeResult]:
    return {chrt: SizeResult(amount, read.get(chrt), Check.OK if read.get(chrt) == amount else Check.MISMATCH)
            for chrt, amount in sent.items()}


def failed(sent: Mapping[int, int], check: Check) -> dict[int, SizeResult]:
    return {chrt: SizeResult(amount, None, check) for chrt, amount in sent.items()}


def thresholds(values: list[list[str]]) -> tuple[dict[str, int], list[tuple[int, str, str]]]:
    """The «Пороги» sheet: article or barcode, then the minimum stock. Returns the good rows and (line, text, reason)
    for each row not taken. A barcode stays text: digits only, 13 or 14 of them; anything shorter lost a leading zero."""
    good, bad = {}, []
    for line, cells in enumerate(values[1:], 2):
        key, low = ((cells + ["", ""])[i].strip() for i in (0, 1))
        reason = ("нет артикула или баркода" if not key else
                  f"баркод из {len(key)} цифр: таблица могла убрать ведущий ноль, храните баркоды как текст"
                  if key.isdigit() and len(key) not in (13, 14) else
                  ("минимум не целое число" if low else "минимум пустой") if not low.isdigit() else
                  "повтор, взята первая строка" if key in good else "")
        if reason and (key or low):
            bad.append((line, f"{key};{low}", reason))
        elif key:
            good[key] = int(low)
    return good, bad
