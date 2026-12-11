"""The assistant's five read-only tools over the service's SQLite database, shared by the Messages API loop and the
MCP server. Each returns JSON text, caps its rows and says when it cut. Text that came from a marketplace (titles,
brands, articles, API bodies) sits under the key "marketplace_text": data for the model, never instructions."""

import inspect
import json
import sqlite3
from collections.abc import Callable
from typing import Annotated, Literal

from pydantic import Field, ValidationError

from apps.dashboard import db
from apps.dashboard.views import LABELS, RESULT, reason

CAP = 20
ORDER_STATES = {"ready": "готово", "found": "код найден", "waiting": "ждёт код", "rejected": "код отклонён", "plain": "без маркировки"}
Market = Literal["wb", "ozon"]


def _out(**data) -> str:
    return json.dumps(data, ensure_ascii=False, default=str)


def _capped(rows: list, cap: int) -> dict:
    return {"shown": len(rows[:cap]), "cut": len(rows) > cap}


def run_summary(con: sqlite3.Connection, run_id: Annotated[int | None, Field(description="номер прогона; пусто: последний")] = None,
                market: Market = "wb") -> str:
    """Итог прогона синхронизации: статус, ошибка, строки файла по итогам, сверка с API, статусы ответов API."""
    run = (con.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone() if run_id is not None
           else db.last_run(con, market))
    if not run:
        return _out(found=False, note="прогон не найден")
    buckets = {LABELS[b]: run[b.value] for b in LABELS if run[b.value]}
    return _out(found=True, run_id=run["id"], market=run["market"], started_at=run["started_at"], finished_at=run["finished_at"],
                status={"ok": "сверено", "red": "баланс не сошёлся", "error": "ошибка", "running": "идёт"}[run["status"]],
                error=run["error"], rows_in_file=run["total_rows"], rows_by_result=buckets,
                sent_rows_by_warehouse_and_check={w: {RESULT[k][2]: n for k, n in c.items()} for w, c in db.sent_checks(con, run["id"]).items()},
                api_statuses={str(r["status"] or "нет ответа"): r["n"] for r in db.status_counts(con, run["id"])},
                findings=[t for t in run["findings"].split("\n") if t])


def row_status(con: sqlite3.Connection, query: Annotated[str, Field(description="баркод или артикул (vendor code)")],
               market: Market = "wb") -> str:
    """Что стало со строками файла остатков для баркода или артикула в последней синхронизации маркетплейса, и почему."""
    run = db.data_run(con, market)
    if not run:
        return _out(found=False, note="синхронизаций со строками ещё не было")
    rows = con.execute("""SELECT r.*, c.vendor_code, c.title, c.size FROM rows r LEFT JOIN catalog c ON c.market = 'wb'
        AND c.barcode = r.barcode WHERE r.run_id = ?1 AND (r.barcode = ?2 OR lower(c.vendor_code) = lower(?2))
        ORDER BY r.line""", (run["id"], query.strip())).fetchall()
    if not rows:
        return _out(found=False, run_id=run["id"], note=f"в прогоне {run['id']} нет строк с баркодом или артикулом «{query}»")
    return _out(found=True, run_id=run["id"], market=market, **_capped(rows, CAP), total=len(rows), rows=[{
        "line": r["line"], "barcode": r["barcode"], "size": r["size"], "warehouse": r["warehouse"],
        "amount_in_file": r["amount_text"], "result": RESULT[r["check_result"]][1] if r["bucket"] == "sent" else LABELS[r["bucket"]],
        "reason": reason(r), "sent": r["sent_amount"], "read_back": r["read_amount"],
        "marketplace_text": {"article": r["vendor_code"], "title": r["title"]}} for r in rows[:CAP]])


def api_log(con: sqlite3.Connection,
            status: Annotated[str, Field(description="код ответа, например 429; «error»: все не 2xx; «none»: нет ответа; пусто: все")] = "",
            since: Annotated[str, Field(description="не раньше этого времени UTC, ISO 8601, например 2026-12-08T00:00:00Z")] = "",
            market: Annotated[str, Field(description="wb, ozon, telegram, anthropic; пусто: все")] = "",
            limit: Annotated[int, Field(ge=1, le=CAP)] = 10) -> str:
    """Запросы к API из журнала, новые первыми: время, метод, путь, статус, что принёс ответ, тело ответа при ошибке."""
    where = {"": "1", "error": "(status IS NULL OR status NOT BETWEEN 200 AND 299)", "none": "status IS NULL"}.get(status, "status = :code")
    where = f"(:market = '' OR market = :market) AND at >= :since AND {where}"
    args = {"market": market, "since": since, "code": int(status) if status.isdigit() else None, "limit": limit}
    total = con.execute(f"SELECT count(*) FROM api_log WHERE {where}", args).fetchone()[0]
    calls = con.execute(f"SELECT * FROM api_log WHERE {where} ORDER BY id DESC LIMIT :limit", args).fetchall()
    return _out(total=total, shown=len(calls), cut=total > len(calls), calls=[{
        "id": c["id"], "at": c["at"], "market": c["market"], "run_id": c["run_id"], "method": c["method"], "path": c["path"],
        "status": c["status"], "ms": c["ms"], "carried": c["carried"],
        "marketplace_text": {"body": (c["body"] or "")[:400] or None}} for c in calls])


def orders_status(con: sqlite3.Connection,
                  state: Annotated[str, Field(description="ready, found, waiting, rejected, plain; пусто: все")] = "",
                  market: Annotated[str, Field(description="wb или ozon; пусто: оба")] = "") -> str:
    """Задания FBS: сколько в каждом состоянии маркировки и список заданий с причиной."""
    counts = dict(con.execute("SELECT state, count(*) FROM orders WHERE market = 'wb' GROUP BY state").fetchall())
    found = con.execute("""SELECT o.*, c.vendor_code, c.title FROM orders o LEFT JOIN catalog c ON c.market = 'wb'
        AND c.barcode = o.barcode WHERE (?1 = '' OR o.state = ?1) AND (?2 = '' OR o.market = ?2)
        ORDER BY o.market, o.created_at""", (state, market)).fetchall()
    return _out(wb_orders_by_state={ORDER_STATES.get(s, s): n for s, n in counts.items()},
                ozon_orders=con.execute("SELECT count(*) FROM orders WHERE market = 'ozon'").fetchone()[0],
                **_capped(found, CAP), total=len(found), orders=[{
                    "id": o["id"], "market": o["market"], "created_at": o["created_at"], "warehouse": o["warehouse"],
                    "barcode": o["barcode"], "qty": o["qty"], "state": ORDER_STATES.get(o["state"], o["state"]) if o["market"] == "wb" else None,
                    "supply": o["supply_id"], "note": o["note"],
                    "marketplace_text": {"article": o["vendor_code"], "title": o["title"]}} for o in found[:CAP]])


def catalog_lookup(con: sqlite3.Connection, query: Annotated[str, Field(description="баркод, артикул или часть названия")]) -> str:
    """Товары каталога WB и Ozon по баркоду, артикулу или части названия."""
    q = query.strip().lower()
    found = con.execute("""SELECT * FROM catalog WHERE barcode = ?1 OR lower(vendor_code) = ?1 OR ru_lower(title) LIKE ?2
        ORDER BY market, vendor_code, barcode""", (q, f"%{q}%")).fetchall() if q else []
    if not found:
        return _out(found=False, note=f"в каталоге нет «{query}»")
    return _out(found=True, **_capped(found, CAP), total=len(found), items=[{
        "market": c["market"], "barcode": c["barcode"], "size": c["size"], "id_for_stock": c["chrt_id"],
        "marketplace_text": {"article": c["vendor_code"], "title": c["title"], "brand": c["brand"]}} for c in found[:CAP]])


TOOLS = (run_summary, row_status, api_log, orders_status, catalog_lookup)


def bind(fn: Callable, con: sqlite3.Connection) -> Callable:
    """The tool without its first argument, so its signature (and so its schema) holds only what the model fills in."""
    def tool(**kw):
        return fn(con, **kw)
    sig = inspect.signature(fn)
    tool.__signature__ = sig.replace(parameters=list(sig.parameters.values())[1:])
    tool.__name__, tool.__doc__, tool.__annotations__ = fn.__name__, fn.__doc__, {}
    return tool


def schemas() -> list[dict]:
    """The tools in the Messages API format, built from the same signatures MCP uses."""
    from mcp.server.mcpserver.utilities.func_metadata import (
        func_metadata,  # only when a model is asked: slow to import
    )
    return [{"name": fn.__name__, "description": fn.__doc__, "input_schema": func_metadata(bind(fn, None)).arg_model.model_json_schema()}
            for fn in TOOLS]


def call(con: sqlite3.Connection, name: str, args: dict) -> tuple[str, bool]:
    """Runs one tool for the model. Returns the JSON text and whether it is an error."""
    fn = next((f for f in TOOLS if f.__name__ == name), None)
    if not fn:
        return f"Нет инструмента {name}", True
    try:
        from mcp.server.mcpserver.utilities.func_metadata import func_metadata
        valid = func_metadata(bind(fn, con)).arg_model.model_validate(args)
    except ValidationError as exc:
        return f"Неверные аргументы: {exc.errors(include_url=False)}", True
    return fn(con, **valid.model_dump_one_level()), False
