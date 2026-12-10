"""Orders from every marketplace, WB marking codes and the supply: the one writer of the orders, codes and supplies tables."""

import contextlib
import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from apps.dashboard import db
from core.markets.http import ApiError, Order
from core.markets.wb import WB
from core.rules import orders as rules
from core.rules.orders import OrderState
from core.rules.words import plural


def stamp(iso: str) -> str:
    """Any ISO time from an API as UTC to the second, so times compare as text."""
    return datetime.fromisoformat(iso).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def save(con: sqlite3.Connection, market: str, new: list[Order], warehouses: dict[str, int], findings: list[str]) -> None:
    """Saves orders not seen before. An order the API lists again changes nothing."""
    names = {wid: name for name, wid in warehouses.items()}
    barcodes = db.catalog_map(con, market, "ref", "barcode")
    rows = []
    for o in new:
        barcode = o.barcode or barcodes.get(str(o.key), "")
        if not barcode or o.warehouse_id not in names:
            findings.append(f"заказ {o.id}: {'товара нет в каталоге' if not barcode else 'склада нет в списке'}, остаток он не уменьшит")
        rows.append((market, o.id, stamp(o.created_at), names.get(o.warehouse_id, str(o.warehouse_id)), barcode, o.qty,
                     int(o.marking), rules.gtin(barcode), OrderState.WAITING if o.marking else OrderState.PLAIN))
    con.executemany("INSERT OR IGNORE INTO orders (market, id, created_at, warehouse, barcode, qty, marking, gtin, state) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)


def ordered(con: sqlite3.Connection, market: str, cutoff: datetime) -> dict[tuple[str, int], int]:
    """Pieces per (warehouse, size of this market) in orders from every marketplace taken after the stocks file was saved."""
    return {(r[0], r[1]): r[2] for r in con.execute(
        "SELECT o.warehouse, c.chrt_id, sum(o.qty) FROM orders o JOIN catalog c ON c.market = ? AND c.barcode = o.barcode "
        "WHERE o.created_at > ? GROUP BY o.warehouse, c.chrt_id", (market, cutoff.strftime("%Y-%m-%dT%H:%M:%SZ")))}


def rematch(con: sqlite3.Connection, codes_file: Path) -> str | None:
    """Matches the codes file to WB orders and stores each order's state and each code line's bucket.
    Returns an error when the buckets do not add up; nothing is stored then."""
    marks = [rules.Mark(r["id"], r["gtin"], bool(r["marking"]), r["state"], r["code"]) for r in
             con.execute("SELECT * FROM orders WHERE market = 'wb' ORDER BY created_at, id")]
    try:
        codes = rules.read_codes(codes_file.read_text(encoding="utf-8")) if codes_file.exists() else []
    except (OSError, UnicodeDecodeError):
        return f"Файл кодов {codes_file.name} не прочитан. Сохраните его как текст в UTF-8"
    states, lines = rules.match(marks, codes)
    if not rules.balanced(marks, codes, states, lines):
        return "Баланс заданий и кодов не сошёлся, поставка не собирается"
    with con:
        con.execute("BEGIN")
        con.executemany("UPDATE orders SET state = ?, code = ? WHERE market = 'wb' AND id = ?",
                        [(s.value, code, oid) for oid, (s, code) in states.items()])
        con.execute("DELETE FROM codes")
        con.executemany("INSERT INTO codes VALUES (?, ?, ?, ?, ?, ?)",
                        [(c.line, c.code, c.gtin, c.state.value, c.order, c.reason) for c in lines])
    return None


def active_supply(con: sqlite3.Connection) -> sqlite3.Row | None:
    return con.execute("SELECT * FROM supplies WHERE active = 1").fetchone()


async def assemble(con: sqlite3.Connection, api: WB, codes_file: Path) -> str:
    """«Собрать поставку»: create the supply if none is active, add each order that has its code or needs none,
    attach the code, read it back. An order without a code stays out. Returns what happened, in words."""
    if error := rematch(con, codes_file):
        return error
    todo = con.execute("SELECT * FROM orders WHERE market = 'wb' AND supply_id IS NULL AND state IN ('found', 'plain') "
                       "ORDER BY created_at, id").fetchall()
    if not todo:
        return "Нет заданий для поставки: у заданий с маркировкой нет кодов, остальные уже в поставке."
    supply = active_supply(con)
    try:
        if not supply:
            con.execute("INSERT INTO supplies VALUES (?, ?, 1)", (await api.create_supply(f"Поставка {db.now()[:10]}"), db.now()))
            supply = active_supply(con)
    except ApiError as exc:
        return f"Поставка не создана: API ответил {exc.status or 'ничего'}. Ответ в журнале."
    added, ready, refused = 0, 0, 0
    for o in todo:
        try:
            await api.add_to_supply(supply["id"], o["id"])
        except ApiError as exc:
            con.execute("UPDATE orders SET note = ? WHERE market = 'wb' AND id = ?", (f"в поставку не добавлено: {exc.status}", o["id"]))
            continue
        added += 1
        con.execute("UPDATE orders SET supply_id = ?, note = '' WHERE market = 'wb' AND id = ?", (supply["id"], o["id"]))
        if o["state"] == OrderState.FOUND:
            state, note = await attach(api, o["id"], o["code"])
            ready, refused = ready + (state == OrderState.READY), refused + (state == OrderState.REJECTED)
            con.execute("UPDATE orders SET state = ?, note = ? WHERE market = 'wb' AND id = ?", (state.value, note, o["id"]))
    rematch(con, codes_file)
    parts = [plural(added, "задание добавлено", "задания добавлены", "заданий добавлено")]
    parts += [plural(ready, "код принят", "кода приняты", "кодов принято")] * bool(ready)
    parts += [plural(refused, "код отклонён", "кода отклонены", "кодов отклонено")] * bool(refused)
    return f"Поставка {supply['id']}: {', '.join(parts)}."


async def attach(api: WB, order_id: str, code: str) -> tuple[OrderState, str]:
    """Attach the code, then read the order's codes back: only a code WB returns counts as attached."""
    try:
        await api.attach_code(order_id, code)
    except ApiError as exc:
        return OrderState.REJECTED, f"API отклонил код, ответ {exc.status} в журнале API"
    try:
        held = await api.codes_of(order_id)
    except ApiError as exc:
        return OrderState.REJECTED, f"код отправлен, но проверка не прошла: {exc.status}"
    return (OrderState.READY, "") if code in held else (OrderState.REJECTED, "API не вернул код при проверке")


async def recheck(con: sqlite3.Connection, api: WB) -> None:
    """«Обновить статусы»: read back the codes of ready orders; one WB no longer holds is marked rejected."""
    for o in con.execute("SELECT id, code FROM orders WHERE market = 'wb' AND state = 'ready'").fetchall():
        with contextlib.suppress(ApiError):  # a failed call is in api_log; the state stays as it was
            if o["code"] not in await api.codes_of(o["id"]):
                con.execute("UPDATE orders SET state = 'rejected', note = 'при повторной проверке кода нет' "
                            "WHERE market = 'wb' AND id = ?", (o["id"],))


# --- reads for the dashboard and the bot ---

def counts(con: sqlite3.Connection) -> dict[str, int]:
    """WB orders per state, code lines per bucket under code_<state>, orders of every marketplace under all_<market>,
    and orders in the supply under supply."""
    out = dict(con.execute("SELECT state, count(*) FROM orders WHERE market = 'wb' GROUP BY state").fetchall())
    out |= {f"code_{s}": n for s, n in con.execute("SELECT state, count(*) FROM codes GROUP BY state")}
    out |= {f"all_{m}": n for m, n in con.execute("SELECT market, count(*) FROM orders GROUP BY market")}
    return out | {"supply": con.execute("SELECT count(*) FROM orders WHERE supply_id IS NOT NULL").fetchone()[0],
                  "codes": con.execute("SELECT count(*) FROM codes").fetchone()[0]}


def listing(con: sqlite3.Connection, market: str = "", state: str = "", query: str = "", supply: bool = False) -> list[sqlite3.Row]:
    q = f"%{query.lower()}%"
    return con.execute("""SELECT o.*, c.vendor_code, c.title, c.size, c.nm_id FROM orders o
        LEFT JOIN catalog c ON c.market = 'wb' AND c.barcode = o.barcode
        WHERE (?1 = '' OR o.market = ?1) AND (?2 = '' OR o.state = ?2) AND (?4 = 0 OR o.supply_id IS NOT NULL)
          AND (?3 = '%%' OR lower(o.id) LIKE ?3 OR o.barcode LIKE ?3 OR lower(c.vendor_code) LIKE ?3 OR ru_lower(c.title) LIKE ?3)
        ORDER BY o.market != 'wb', CASE o.state WHEN 'waiting' THEN 0 WHEN 'rejected' THEN 1 WHEN 'found' THEN 2
          WHEN 'ready' THEN 3 ELSE 4 END, o.created_at DESC, o.id""", (market, state, q, int(supply))).fetchall()


def codes(con: sqlite3.Connection) -> list[sqlite3.Row]:
    return con.execute("SELECT * FROM codes ORDER BY line").fetchall()
