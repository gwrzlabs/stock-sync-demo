"""FBS orders and Честный знак codes: which bucket each order and each code line lands in. No I/O.
A code is 01 + GTIN (14 digits) + 21 + serial, then GS-separated tails (91, 92). Its GTIN must equal the size's
barcode padded to 14 digits with leading zeros."""

import re
from dataclasses import dataclass
from enum import StrEnum

GS = "\x1d"
CODE = re.compile(r"01(\d{14})21([^\x1d]{1,20})(?:\x1d.+)?", re.DOTALL)


class OrderState(StrEnum):
    READY = "ready"  # in the supply, code attached and confirmed
    FOUND = "found"  # the codes file has a code for it; it joins the supply with the next assembly
    WAITING = "waiting"  # needs a code, the file has none: stays out of the supply
    REJECTED = "rejected"  # in the supply, the code was refused or not confirmed
    PLAIN = "plain"  # no marking needed


class CodeState(StrEnum):
    ATTACHED = "attached"
    FOUND = "found"  # an order is waiting for it
    REPEAT = "repeat"
    NO_ORDER = "no_order"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class Mark:
    """What matching needs of an order. state and code: kept from an earlier assembly (ready or rejected)."""
    id: str
    gtin: str
    marking: bool
    state: str | None = None
    code: str | None = None


@dataclass(frozen=True, slots=True)
class CodeLine:
    line: int
    code: str
    gtin: str
    state: CodeState
    order: str | None
    reason: str


def gtin(barcode: str) -> str:
    """A 13-digit EAN becomes a 14-digit GTIN with a leading zero."""
    return barcode.zfill(14) if barcode.isdigit() and 8 <= len(barcode) <= 14 else ""


def code_gtin(code: str) -> str | None:
    m = CODE.fullmatch(code)
    return m and m[1]


def read_codes(text: str) -> list[tuple[int, str]]:
    """(line, code) for each non-blank line, the whole code with its GS separators."""
    return [(n, line.strip(" \r\t")) for n, line in enumerate(text.lstrip("﻿").split("\n"), 1) if line.strip(" \r\t")]


def match(orders: list[Mark], codes: list[tuple[int, str]]) -> tuple[dict[str, tuple[OrderState, str | None]], list[CodeLine]]:
    """Each order's state and code, and each code line's bucket. A code goes to the first waiting order with its GTIN."""
    done = {o.code: o for o in orders if o.state in (OrderState.READY, OrderState.REJECTED) and o.code}
    queue: dict[str, list[Mark]] = {}
    finished = {d.id for d in done.values()}
    for o in orders:
        if o.marking and o.id not in finished:
            queue.setdefault(o.gtin, []).append(o)
    found: dict[str, str] = {}
    seen: dict[str, int] = {}
    lines = []
    for line, code in codes:
        g = code_gtin(code)
        if g is None:
            out = (CodeState.REJECTED, None, "код не разобран: ждали 01, GTIN из 14 цифр, 21 и серийный номер")
        elif code in seen:
            out = (CodeState.REPEAT, None, f"повтор строки {seen[code]}, учтён один раз")
        elif code in done:
            o = done[code]
            out = (CodeState.ATTACHED, o.id, "прикреплён, проверка пройдена") if o.state == OrderState.READY else (
                CodeState.REJECTED, o.id, "API отклонил код или не подтвердил его")
        elif queue.get(g):
            o = queue[g].pop(0)
            found[o.id] = code
            out = (CodeState.FOUND, o.id, "задание найдено, код прикрепится при сборке поставки")
        else:
            out = (CodeState.NO_ORDER, None, "нет задания с таким GTIN")
        seen.setdefault(code, line)
        lines.append(CodeLine(line, code, g or "", *out))
    states = {o.id: (OrderState.PLAIN, None) if not o.marking else (OrderState(o.state), o.code) if o.id in finished
              else (OrderState.FOUND, found[o.id]) if o.id in found else (OrderState.WAITING, None) for o in orders}
    return states, lines


def balanced(orders: list[Mark], codes: list[tuple[int, str]], states: dict, lines: list[CodeLine]) -> bool:
    """Every order and every code line in exactly one bucket."""
    return (sorted(states) == sorted(o.id for o in orders) and len({o.id for o in orders}) == len(orders)
            and [c.line for c in lines] == [n for n, _ in codes])
