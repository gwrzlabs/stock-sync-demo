"""Dashboard: FastAPI, Jinja and htmx, layout «одна таблица». The WB mock is mounted at /wb and called in-process."""

import asyncio
import json
import os
import secrets
import tempfile
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from app import db
from app.sync import INTERVALS, Settings, Sync
from core.stock import HEADER, Bucket
from core.words import plural
from mock import server as mock_server
from mock.data import write_stocks_file
from wb.client import ApiError, status_kind

HERE = Path(__file__).parent
LABELS = {Bucket.SENT: "Отправлено", Bucket.CLOSED_WAREHOUSE: "Закрытый склад", Bucket.BAD_VALUE: "Ошибка в строке",
          Bucket.CONFLICT: "Дубли с разными остатками", Bucket.DUPLICATE: "Дубль, учтён один раз",
          Bucket.UNKNOWN_BARCODE: "Неизвестный баркод", Bucket.UNKNOWN_WAREHOUSE: "Неизвестный склад"}
PROBLEMS = [b.value for b in Bucket if b not in (Bucket.SENT, Bucket.CLOSED_WAREHOUSE)]
# A sent row's read-back result: pill class, pill, the footer's word, the reason. Only a confirmed write is green.
RESULT = {"ok": ("sent", "Отправлено", "подтверждено", ""),
          "mismatch": ("check", "Не сошлось", "не сошлось", ""),  # the reason depends on what the read returned
          "write_failed": ("check", "Не записано", "не записано", "API не принял запись после трёх повторов"),
          "read_failed": ("unknown_barcode", "Не проверено", "не проверено", "записано, но API не ответил при проверке"),
          None: ("closed_warehouse", "Запись остановлена", "запись остановлена", "")}
CHECK_TEXT = {"mismatch": "Остаток в API не сошёлся с записанным", "write_failed": "API не принял запись после трёх повторов",
              "read_failed": "Записано, но API не ответил при проверке"}
# (sort key, header, css class, id when the column can be hidden). chrtId starts hidden, as in v2.
COLUMNS = [("line", "#", "line", ""), ("vc", "Артикул", "", ""), ("title", "Товар", "title", "title"),
           ("size", "Размер", "", "size"), ("barcode", "Баркод", "", ""), ("chrt", "chrtId", "", "chrt"),
           ("wh", "Склад", "", ""), ("amount", "В файле", "num", ""), ("bucket", "Итог", "", ""),
           ("sent", "Отправлено", "num", "sent"), ("api", "В API", "num", "api"), ("", "Причина", "", "reason")]
PAGE = 300
RESET_EVERY = 3600
RUN_COOLDOWN = 60  # demo: one manual run per visitor per minute
RUN_GAP = 10  # demo: and one every 10 s for everyone, so forged addresses cannot keep the server busy


def result(r) -> tuple[str, str]:
    """Pill class and label of a row: its bucket, or for a sent row what the read-back found."""
    return RESULT[r["check_result"]][:2] if r["bucket"] == Bucket.SENT else (r["bucket"], LABELS[r["bucket"]])


def reason(r) -> str:
    """Why a row ended where it did, from the plan or from the read-back."""
    if r["reason"] or r["bucket"] != Bucket.SENT:
        return r["reason"]
    if r["check_result"] == "mismatch":
        return "API вернул другой остаток" if r["read_amount"] is not None else "API не вернул этот размер при чтении"
    return RESULT[r["check_result"]][3]


def attention(run, statuses: dict, checks: dict, partial: list) -> list[tuple[str, str, str, str]]:
    """(level, text, count, link) for everything a person should look at, worst first."""
    items = []
    calls = lambda n: plural(n, "запрос", "запроса", "запросов")
    if run["status"] == "red":
        items.append(("error", run["error"] or "Баланс строк не сошёлся, в API ничего не записано", "", "?view=all"))
    if run["error"] and run["status"] != "red" and not checks:  # a failed write is named by its check below
        items.append(("error", run["error"], "", "?view=log"))
    odd = {s: n for s, n in statuses.items() if status_kind(s) == "unexpected"}
    if odd:
        items.append(("error", "Неожиданные ответы API: " + fmt(odd), calls(sum(odd.values())), "?view=log"))
    for check, n in sorted(checks.items()):
        items.append(("error", CHECK_TEXT[check], plural(n, "размер", "размера", "размеров"), "?view=mismatch"))
    if run["unknown_warehouse"]:
        items.append(("warning", "В файле есть склад, которого нет в API", plural(run["unknown_warehouse"], "строка",
                      "строки", "строк"), "?view=problems&bucket=unknown_warehouse"))
    for size in partial:
        lines = size["skipped_lines"].split(",")
        items.append(("warning", (f"{size['vendor_code']} {size['size']}, {size['warehouse']}: "
                      f"{'строка' if len(lines) == 1 else 'строки'} {', '.join(lines)} с ошибкой не "
                      f"{'вошла' if len(lines) == 1 else 'вошли'} в отправленный остаток"), "1 размер",
                      "?" + urlencode({"view": "all", "q": size["vendor_code"] or "", "wh": size["warehouse"]})))
    items += [("warning", f, "", "?view=log") for f in (run["findings"] or "").splitlines()]
    temporary = {s: n for s, n in statuses.items() if status_kind(s) == "temporary"}
    if temporary:
        items.append(("info", "API временно отказывал, сервис повторил запросы: " + fmt(temporary),
                      calls(sum(temporary.values())), "?view=log"))
    return items


def pretty(body: str) -> str:
    try:
        return json.dumps(json.loads(body), ensure_ascii=False, indent=2)
    except ValueError:
        return body


def fmt(counts: dict) -> str:
    return ", ".join(f"{s or 'нет ответа'}\u00a0×{n}" for s, n in counts.items())


def filters(request: Request) -> dict:
    """The table's query: view, search, bucket, warehouse, amount filter, sort and page size."""
    q = request.query_params
    most = q.get("max", "")
    return {"view": q.get("view", ""), "q": q.get("q", "").strip(), "bucket": q.get("bucket", ""), "wh": q.get("wh", ""),
            "zero": q.get("zero") == "1", "max": int(most) if most.isdigit() else None, "status": q.get("status", ""),
            "sort": q.get("sort", "line"), "desc": q.get("desc") == "1",
            "limit": min(int(q["limit"]), 20_000) if q.get("limit", "").isdigit() else PAGE}


def table_rows(con, run, f: dict, tabs: dict, limit: int) -> tuple:
    """A page of the view's rows (a cursor) and how many rows match in all. limit -1 means every row."""
    view, buckets, warehouse = f["view"], [b.value for b in Bucket], f["wh"]
    if view == "problems":
        buckets = PROBLEMS
    elif view in tabs["warehouses"]:
        buckets, warehouse = [Bucket.SENT.value, Bucket.CLOSED_WAREHOUSE.value], view
    if f["bucket"] in buckets:
        buckets = [f["bucket"]]
    match = (con, run["id"], buckets, f["q"], warehouse, view == "mismatch", f["zero"], f["max"])
    return db.rows(*match, f["sort"], f["desc"], limit), db.count(*match)


def tab_counts(con, run) -> dict:
    whs, checks = db.warehouses(con, run["id"]), db.sent_checks(con, run["id"])
    unconfirmed = {c for parts in checks.values() for c in parts if c not in ("ok", None)}
    return {"all": run["total_rows"], "problems": sum(run[b] or 0 for b in PROBLEMS),
            "mismatch": db.mismatch_rows(con, run["id"]), "whs": whs, "checks": checks,
            "mismatch_label": "Не подтверждено API" if len(unconfirmed) > 1 else {"write_failed": "Не записано",
                "read_failed": "Не проверено API"}.get(next(iter(unconfirmed), "mismatch"), "Не сошлось с API"),
            "warehouses": {w["warehouse"]: w for w in whs if not w["unknown"]}}


def card_context(con, run, barcode: str) -> dict:
    """The product of this barcode: each size with its barcodes, and what the run did per warehouse."""
    catalog = db.card_sizes(con, barcode)
    lines = db.rows_for(con, run["id"], [c["barcode"] for c in catalog] or [barcode]) if run else []
    sizes: dict[int, dict] = {}
    for c in catalog:
        sizes.setdefault(c["chrt_id"], {"size": c["size"], "chrt": c["chrt_id"], "barcodes": [], "at": {}})["barcodes"].append(c["barcode"])
    for r in lines:
        if r["chrt_id"] in sizes:
            sizes[r["chrt_id"]]["at"].setdefault(r["warehouse"], []).append(r)
    whs = [w for w in db.warehouses(con, run["id"]) if not w["unknown"]] if run else []
    picked = next((c for c in catalog if c["barcode"] == barcode), None)
    return {"card": picked, "sizes": list(sizes.values()), "lines": lines, "whs": whs, "barcode": barcode, "run": run}


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    mock = mock_server.create_app(int(os.environ.get("MOCK_SEED", "42")), token=settings.token)
    http = None
    if os.environ.get("USE_MOCK", "1") == "1":
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=mock), timeout=30)
        settings = replace(settings, content_url="http://mock", marketplace_url="http://mock")
        if not settings.stocks_file.exists():
            write_stocks_file(settings.stocks_file, int(os.environ.get("MOCK_SEED", "42")))
    sync = Sync(settings, http)
    demo = os.environ.get("DEMO") == "1"  # the public demo: auto-sync and catalog refresh off, syncs rationed
    last_click: dict[str, float] = {"": -RUN_GAP}

    async def hourly_reset():
        while True:
            await asyncio.sleep(RESET_EVERY)
            mock.state.mock.reset()

    @asynccontextmanager
    async def lifespan(_):
        task = asyncio.create_task(hourly_reset())
        yield
        task.cancel()
        await sync.close()

    app = FastAPI(title="Остатки", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.mount("/wb", mock)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    app.state.sync = sync
    pages = Jinja2Templates(directory=HERE / "templates")
    pages.env.filters["kind"] = status_kind
    pages.env.filters["pretty"] = pretty
    pages.env.filters["result"] = lambda r: Markup('<span class="pill p-{}">{}</span>').format(*result(r))
    pages.env.filters["reason"] = reason
    pages.env.filters["n"] = lambda v: f"{v:,}".replace(",", " ") if isinstance(v, int) else v
    pages.env.globals |= {"demo": demo, "plural": plural, "labels": LABELS, "results": RESULT, "columns": COLUMNS,
                          "intervals": INTERVALS, "page_size": PAGE}

    @app.get("/", response_class=HTMLResponse)
    async def page(request: Request):
        if demo and not db.last_run(sync.con):  # a fresh serverless instance has an empty /tmp: sync once first
            await sync.run_once()
        run, shown = db.last_run(sync.con), db.data_run(sync.con)
        f = filters(request)
        stocks = settings.stocks_file
        ctx = {"run": run, "shown": shown, "f": f, "looping": sync.looping, "every": sync.every,
               "next_in": sync.next_in(), "running": sync.lock.locked() or (run and run["status"] == "running"),
               "notice": request.query_params.get("notice"), "file": stocks.name,
               "file_at": datetime.fromtimestamp(stocks.stat().st_mtime, UTC).isoformat() if stocks.exists() else None,
               "catalog_size": sync.con.execute("SELECT count(*) FROM catalog").fetchone()[0], "attention": [], "statuses": {},
               "url": lambda **kw: "/?" + urlencode({k: v for k, v in ({**request.query_params, **kw}).items()
                                                     if v not in ("", None, False) and k != "notice"})}
        if run and run["status"] != "running":
            statuses = {r["status"]: r["n"] for r in db.status_counts(sync.con, run["id"])}
            checks = db.check_counts(sync.con, run["id"]) if run["total_rows"] is not None else {}
            partial = db.partial_sizes(sync.con, run["id"]) if run["total_rows"] is not None else []
            ctx |= {"statuses": statuses, "attention": attention(run, statuses, checks, partial)}
        if shown:
            tabs = tab_counts(sync.con, shown)
            if not f["view"]:
                f["view"] = next((w for w, r in tabs["warehouses"].items() if r["open"]), "all")
            ctx |= {"tabs": tabs, "units": db.units_sent(sync.con, shown["id"]),
                    "log_n": sum(r["n"] for r in db.status_counts(sync.con, shown["id"]))}
            if (not run or shown["id"] != run["id"]) and not ctx["statuses"]:
                ctx["statuses"] = {r["status"]: r["n"] for r in db.status_counts(sync.con, shown["id"])}
            if f["view"] != "log":
                page_rows, ctx["total"] = table_rows(sync.con, shown, f, tabs, f["limit"])
                ctx["rows"] = page_rows.fetchall()
        if run and not shown:  # no run has rows yet: the API log is all there is to show
            f["view"] = "log"
        if f["view"] == "log":
            ctx["log"] = db.api_log(sync.con, f["status"])
        return pages.TemplateResponse(request, "index.html", ctx)

    @app.post("/run")
    async def run(request: Request):
        # the host's proxy appends the visitor's address last; anything before it the visitor can forge
        forwarded = request.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
        ip = forwarded or (request.client.host if request.client else "")
        now = time.monotonic()
        if demo and now - last_click.get(ip, -RUN_COOLDOWN) < RUN_COOLDOWN:
            return RedirectResponse("/?notice=cooldown", 303)
        if demo and now - last_click[""] < RUN_GAP:
            return RedirectResponse("/?notice=busy", 303)
        last_click[ip] = last_click[""] = now
        if demo:  # a serverless host may freeze work left after the answer, so the demo's run finishes first
            await sync.run_once()
            return RedirectResponse("/", 303)
        asyncio.create_task(sync.run_once())
        await asyncio.sleep(0)  # let the run open its row so the page shows it running
        return RedirectResponse("/", 303)

    @app.post("/loop")
    async def loop(request: Request):
        if demo:
            return RedirectResponse("/?notice=demo_off", 303)
        form = parse_qs((await request.body()).decode())  # two fields; python-multipart is not worth a dependency
        on, every = form.get("on") == ["1"], form.get("every", [""])[0]
        sync.set_loop(on, int(every) if every.isdigit() else None)
        return RedirectResponse("/?notice=" + ("auto_on" if on else "auto_off"), 303)

    @app.post("/catalog")
    async def catalog():
        if demo:
            return RedirectResponse("/?notice=demo_off", 303)
        try:
            await sync.refresh_catalog()
        except ApiError:  # the failed call is in api_log, the log view shows it
            return RedirectResponse("/?view=log&notice=catalog_error", 303)
        return RedirectResponse("/?notice=catalog", 303)

    @app.get("/card/{barcode}", response_class=HTMLResponse)
    async def card(request: Request, barcode: str):
        return pages.TemplateResponse(request, "card.html", card_context(sync.con, db.data_run(sync.con), barcode))

    @app.get("/call/{call_id}", response_class=HTMLResponse)
    async def call(request: Request, call_id: int):
        return pages.TemplateResponse(request, "call.html", {"c": db.api_call(sync.con, call_id)})

    @app.get("/rows.csv")
    async def rows_csv(request: Request, format: str = ""):
        """The rows of the current view, with search and filters. format=file gives the stocks file's own three columns."""
        shown, f = db.data_run(sync.con), filters(request)
        rows = table_rows(sync.con, shown, f, tab_counts(sync.con, shown), -1)[0] if shown else []
        name = f["view"] if f["view"].isascii() and f["view"] else "sklad"  # headers are latin-1
        if format == "file":
            body = [";".join(HEADER)] + [f"{r['barcode']};{r['warehouse']};{r['amount_text']}" for r in rows]
        else:
            body = [";".join([*HEADER, "итог", "причина"])] + [
                f"{r['barcode']};{r['warehouse']};{r['amount_text']};{result(r)[1]};{reason(r)}" for r in rows]
        return Response(("\n".join(body) + "\n").encode("utf-8-sig"), media_type="text/csv",
                        headers={"Content-Disposition": f"attachment; filename=ostatki-{name}.csv"})

    @app.get("/health")
    async def health():
        run = db.last_run(sync.con)
        return JSONResponse({"ok": True, "last_run": run["status"] if run else None, "run_id": run["id"] if run else None})

    return app


if os.environ.get("VERCEL"):  # Vercel imports `app` from here; /tmp is a function's only writable folder
    for key, value in {"DEMO": "1", "DB_PATH": f"{tempfile.gettempdir()}/app.sqlite",
                       "STOCKS_FILE": f"{tempfile.gettempdir()}/stocks.csv", "WB_TOKEN": secrets.token_hex(16)}.items():
        os.environ.setdefault(key, value)
    app = create_app()
