"""Demo data that follows the clock (MOCK_LIVE=1). Every copy of the demo works out the same orders, stocks file and
marking codes for the same moment, so the dashboard, the bot and a second browser agree, and the day moves on as time
passes. A new WB order comes every 30 minutes and an Ozon posting every 50, and each stays new for 24 hours. The
warehouse sends a new stocks file every morning at 06:00 Moscow time (03:00 UTC), so orders taken since then lower
the stock more as the day goes on. The catalog stays the same."""

import math
import os
import random
import time
import zlib
from datetime import UTC, datetime
from pathlib import Path

from dev.mock.data import (
    GS,
    HEADER,
    MARKED,
    code_for,
    make_cards,
    make_stock_rows,
    sellable,
    wb_order,
    write_codes_file,
    write_stocks_file,
)

WB_EVERY, OZON_EVERY, KEEP, DAY = 1800, 3000, 86_400, 86_400
FILE_AT = 3 * 3600  # 06:00 in Moscow
WAITING_EVERY = 4  # every 4th marked order has no code in the file


def iso(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def file_time(t: float) -> float:
    """When the latest morning file came: the last 03:00 UTC at or before t."""
    return t - (t - FILE_AT) % DAY


def slots(every: int, start: float, end: float) -> range:
    return range(math.ceil(start / every), math.floor(end / every) + 1)


def pick(cards: list[dict], seed: int, slot: int, tag: str) -> tuple[dict, dict, random.Random]:
    """The product of one order slot: four in ten need marking."""
    rng = random.Random(f"{tag}{seed}:{slot}")
    pool = sellable(cards)
    marked = [p for p in pool if p[0]["subjectName"] in MARKED]
    card, size = rng.choice(marked if rng.random() < 0.4 else [p for p in pool if p not in marked])
    return card, size, rng


def wb_orders(cards: list[dict], seed: int, t: float) -> list[dict]:
    """WB orders of the last 24 hours, as at time t."""
    out = []
    for slot in slots(WB_EVERY, t - KEEP, t):
        card, size, rng = pick(cards, seed, slot, "wb")
        out.append(wb_order(4_100_000_000 + slot, card, size, rng.random() < 0.17, rng.randint(9, 60) * 100, iso(slot * WB_EVERY)))
    return out


def ozon_slots(t: float) -> range:
    return slots(OZON_EVERY, t - KEEP, t)


def codes(cards: list[dict], seed: int, t: float) -> list[str]:
    """The codes file of the morning before t: codes for the marked WB orders of the day before and the day after,
    but every 4th, plus one repeated code and one code no order has."""
    start = file_time(t)
    out = []
    for slot in slots(WB_EVERY, start - KEEP, start + DAY):
        card, size, _ = pick(cards, seed, slot, "wb")
        if card["subjectName"] in MARKED and slot % WAITING_EVERY:
            out.append(code_for(size["skus"][0], random.Random(f"code{seed}:{slot}")))
    return out[:5] + out[1:2] + out[5:] + [code_for("2000000000000", random.Random(f"orphan{seed}:{start}"))]


def refused(code: str) -> bool:
    """About one code in nine is withdrawn from circulation, the same on every copy."""
    return zlib.crc32(code.split(GS)[0].encode()) % 9 == 0


def files(stocks: Path, codes_file: Path, seed: int, live: bool) -> None:
    """The demo's stocks and codes files. Not live: written once, if missing. Live: written again each morning, with
    the file's time set to that morning, so the orders taken since then count against it."""
    if not live:
        if not stocks.exists():
            write_stocks_file(stocks, seed)
        if not codes_file.exists():
            write_codes_file(codes_file, seed)
        return
    start = file_time(time.time())
    if stocks.exists() and codes_file.exists() and stocks.stat().st_mtime >= start:
        return
    cards = make_cards(seed)
    rows = make_stock_rows(cards, seed + int(start // DAY))  # a different count every morning, the same catalog
    stocks.parent.mkdir(parents=True, exist_ok=True)
    stocks.write_text("\n".join([HEADER, *(";".join(r) for r in rows)]) + "\n", encoding="utf-8")
    codes_file.write_text("\n".join(codes(cards, seed, start)) + "\n", encoding="utf-8")
    os.utime(stocks, (start, start))
