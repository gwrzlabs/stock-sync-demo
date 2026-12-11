"""Dashboard routes: FastAPI, Jinja and htmx, layout «одна таблица». The WB and Ozon mocks are mounted at /wb and /ozon
and called in-process. What the pages show is worked out in apps/dashboard/views.py."""

import asyncio
import os
import secrets
import tempfile
import time
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markupsafe import Markup

from apps.assistant.web import router as ask_router
from apps.bot.sheets import Sheets
from apps.bot.telegram import Bot
from apps.dashboard import db, orders, views
from apps.dashboard.sync import INTERVALS, NAMES, Settings, Sync
from core.markets.http import ApiError, status_kind
from core.rules.stock import HEADER
from core.rules.words import plural
from dev.mock import live
from dev.mock import ozon as ozon_mock
from dev.mock import server as wb_mock

HERE = Path(__file__).parent
RESET_EVERY = 3600
RUN_COOLDOWN = 60  # demo: one manual run per visitor per minute
RUN_GAP = 10  # demo: and one every 10 s for everyone, so forged addresses cannot keep the server busy
ORDER_VIEWS = ("orders", "codes", "supply")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    seed = int(os.environ.get("MOCK_SEED", "42"))
    clock = os.environ.get("MOCK_LIVE") == "1"  # demo data that follows the clock, the same on every copy (dev/mock/live.py)
    mocks = {"wb": wb_mock.create_app(seed, token=settings.token, live=clock), "ozon": ozon_mock.create_app(seed, settings.ozon_api_key, clock)}
    http = None
    if os.environ.get("USE_MOCK", "1") == "1":
        both = ozon_mock.together(mocks["wb"], mocks["ozon"])
        http = httpx.AsyncClient(transport=httpx.ASGITransport(app=both), timeout=30)
        settings = replace(settings, content_url="http://mock/wb", marketplace_url="http://mock/wb", ozon_url="http://mock/ozon",
                           ozon_client_id=settings.ozon_client_id or "demo", ozon_api_key=settings.ozon_api_key or "demo")
        live.files(settings.stocks_file, settings.codes_file, seed, clock)
    async def no_wait(_: float) -> None:  # the in-process mock answers at once: retry, but don't wait out a backoff
        await asyncio.sleep(0)

    sync = Sync(settings, http, no_wait) if http else Sync(settings, http)
    sheets, bot = Sheets.from_env(sync), Bot.from_env(sync)
    sync.after += [hook.after_sync for hook in (sheets, bot) if hook]  # Sheets first: alerts use the thresholds it reads
    secret = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")  # set: Telegram calls /tg/<secret>; empty: the bot polls
    demo = os.environ.get("DEMO") == "1"  # the public demo: auto-sync and catalog refresh off, syncs rationed
    last_click: dict[str, float] = {"": -RUN_GAP}

    async def hourly_reset():
        while True:
            await asyncio.sleep(RESET_EVERY)
            for mock in mocks.values():
                mock.state.mock.reset()
            if clock:  # the morning's new file; never in real mode, where the stocks file is the seller's
                live.files(settings.stocks_file, settings.codes_file, seed, clock)

    @asynccontextmanager
    async def lifespan(_):
        tasks = [asyncio.create_task(hourly_reset())] + ([asyncio.create_task(bot.poll())] if bot and not secret else [])
        yield
        for task in tasks:
            task.cancel()
        await sync.close()

    app = FastAPI(title="Остатки", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.mount("/wb", mocks["wb"])  # photos load from here
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    app.state.sync = sync
    if bot and secret:
        app.include_router(bot.router(secret))
    pages = Jinja2Templates(directory=HERE / "templates")
    app.include_router(ask_router(sync.con, pages))
    pages.env.filters["kind"] = status_kind
    pages.env.filters["pretty"] = views.pretty
    pages.env.filters["result"] = lambda r: Markup('<span class="pill p-{}">{}</span>').format(*views.result(r))
    pages.env.filters["reason"] = views.reason
    pages.env.filters["n"] = lambda v: f"{v:,}".replace(",", " ") if isinstance(v, int) else v
    pages.env.filters["code"] = lambda c: Markup('<span class="gs">GS</span>').join(c.split("\x1d")) if c else ""
    pages.env.globals |= {"demo": demo, "plural": plural, "labels": views.LABELS, "results": views.RESULT, "columns": views.COLUMNS,
                          "intervals": INTERVALS, "page_size": views.PAGE, "markets": {m: NAMES[m] for m in settings.markets}}

    def limited(request: Request) -> str | None:
        """Demo only: the notice when this visitor or anyone synced too recently, else None and the click counts."""
        if not demo:
            return None
        # the host's proxy appends the visitor's address last; anything before it the visitor can forge
        forwarded = request.headers.get("X-Forwarded-For", "").split(",")[-1].strip()
        ip, now = forwarded or (request.client.host if request.client else ""), time.monotonic()
        if now - last_click.get(ip, -RUN_COOLDOWN) < RUN_COOLDOWN:
            return "cooldown"
        if now - last_click[""] < RUN_GAP:
            return "busy"
        last_click[ip] = last_click[""] = now
        return None

    @app.get("/", response_class=HTMLResponse)
    async def page(request: Request):
        if demo and (not (last := db.last_run(sync.con)) or last["started_at"] < live.iso(time.time() - 1800)):
            await sync.run_once()  # a fresh serverless copy has an empty /tmp; one idle for 30 min catches up with the clock
        f = views.filters(request)
        m = f["m"] = f["m"] if f["m"] in settings.markets else "wb"
        run, shown = db.last_run(sync.con, m), db.data_run(sync.con, m)
        stocks = settings.stocks_file
        ctx = {"run": run, "shown": shown, "f": f, "looping": sync.looping, "every": sync.every,
               "next_in": sync.next_in(), "running": sync.lock.locked() or (run and run["status"] == "running"),
               "notice": request.query_params.get("notice"), "say": request.query_params.get("say", ""), "file": stocks.name,
               "file_at": datetime.fromtimestamp(stocks.stat().st_mtime, UTC).isoformat() if stocks.exists() else None,
               "catalog_size": len(db.catalog_map(sync.con, m)), "attention": [], "statuses": {},
               "oc": orders.counts(sync.con), "supply": orders.active_supply(sync.con),
               "sheet": {"url": os.environ.get("SHEET_URL", ""), "on": bool(sheets), "error": sync.sheets_error,
                         "issues": sync.con.execute("SELECT * FROM threshold_issues ORDER BY line").fetchall()}, "bot_url": os.environ.get("TELEGRAM_BOT_URL", ""),
               "url": lambda **kw: "/?" + urlencode({k: v for k, v in ({**request.query_params, **kw}).items()
                                                     if v not in ("", None, False) and k not in ("notice", "say")})}
        if run and run["status"] != "running":
            statuses = {r["status"]: r["n"] for r in db.status_counts(sync.con, run["id"])}
            checks = db.check_counts(sync.con, run["id"]) if run["total_rows"] is not None else {}
            partial = db.partial_sizes(sync.con, run["id"]) if run["total_rows"] is not None else []
            ctx |= {"statuses": statuses, "attention": views.attention(run, statuses, checks, partial)}
        if shown:
            tabs = views.tab_counts(sync.con, shown)
            if not f["view"]:
                f["view"] = next((w for w, r in tabs["warehouses"].items() if r["open"]), "all")
            ctx |= {"tabs": tabs, "units": db.units_sent(sync.con, shown["id"]),
                    "log_n": sum(r["n"] for r in db.status_counts(sync.con, shown["id"]))}
            if (not run or shown["id"] != run["id"]) and not ctx["statuses"]:
                ctx["statuses"] = {r["status"]: r["n"] for r in db.status_counts(sync.con, shown["id"])}
            if f["view"] not in ("log", *ORDER_VIEWS):
                page_rows, ctx["total"] = views.table_rows(sync.con, shown, f, tabs, f["limit"])
                ctx["rows"] = page_rows.fetchall()
        if run and not shown and f["view"] not in ORDER_VIEWS:  # no run has rows yet: the API log is all there is
            f["view"] = "log"
        if f["view"] == "log":
            ctx["log"] = db.api_log(sync.con, m, f["status"])
        elif f["view"] == "codes":
            ctx["codes"] = orders.codes(sync.con)
        elif f["view"] in ORDER_VIEWS:
            ctx["orders"] = orders.listing(sync.con, f["om"], f["state"], f["q"], f["view"] == "supply")
        return pages.TemplateResponse(request, "index.html", ctx)

    @app.post("/run")
    async def run(request: Request):
        if notice := limited(request):
            return RedirectResponse(f"/?notice={notice}", 303)
        if demo:  # a serverless host may freeze work left after the answer, so the demo's run finishes first
            await sync.run_once()
            return RedirectResponse("/", 303)
        asyncio.create_task(sync.run_once())
        await asyncio.sleep(0)  # let the run open its row so the page shows it running
        return RedirectResponse("/", 303)

    @app.post("/orders/{action}")
    async def order_action(request: Request, action: str):
        view = "supply" if action == "assemble" else "orders"
        if notice := limited(request):
            return RedirectResponse(f"/?view={view}&notice={notice}", 303)
        said = await (sync.assemble() if action == "assemble" else sync.refresh_orders())
        return RedirectResponse(f"/?view={view}&say={quote(said)}", 303)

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
            for m in settings.markets:
                await sync.refresh_catalog(m)
        except ApiError:  # the failed call is in api_log, the log view shows it
            return RedirectResponse("/?view=log&notice=catalog_error", 303)
        return RedirectResponse("/?notice=catalog", 303)

    @app.get("/card/{barcode}", response_class=HTMLResponse)
    async def card(request: Request, barcode: str, m: str = "wb"):
        return pages.TemplateResponse(request, "card.html", views.card_context(sync.con, db.data_run(sync.con, m), barcode))

    @app.get("/order/{market}/{order_id}", response_class=HTMLResponse)
    async def order(request: Request, market: str, order_id: str):
        o = next((r for r in orders.listing(sync.con, market) if r["id"] == order_id), None)
        lines = [c for c in orders.codes(sync.con) if o and c["order_id"] == o["id"]]
        return pages.TemplateResponse(request, "order.html", {"o": o, "lines": lines, "supply": orders.active_supply(sync.con)})

    @app.get("/call/{call_id}", response_class=HTMLResponse)
    async def call(request: Request, call_id: int):
        return pages.TemplateResponse(request, "call.html", {"c": sync.con.execute("SELECT * FROM api_log WHERE id = ?", (call_id,)).fetchone()})

    @app.get("/rows.csv")
    async def rows_csv(request: Request, format: str = ""):
        """The rows of the current view, with search and filters. format=file gives the stocks file's own three columns."""
        f = views.filters(request)
        shown = db.data_run(sync.con, f["m"])
        rows = views.table_rows(sync.con, shown, f, views.tab_counts(sync.con, shown), -1)[0] if shown else []
        name = f["view"] if f["view"].isascii() and f["view"] else "sklad"  # headers are latin-1
        if format == "file":
            body = [";".join(HEADER)] + [f"{r['barcode']};{r['warehouse']};{r['amount_text']}" for r in rows]
        else:
            body = [";".join([*HEADER, "итог", "причина"])] + [
                f"{r['barcode']};{r['warehouse']};{r['amount_text']};{views.result(r)[1]};{views.reason(r)}" for r in rows]
        return Response(("\n".join(body) + "\n").encode("utf-8-sig"), media_type="text/csv",
                        headers={"Content-Disposition": f"attachment; filename=ostatki-{name}.csv"})

    @app.get("/health")
    async def health():
        run = db.last_run(sync.con, "wb")
        return JSONResponse({"ok": True, "last_run": run["status"] if run else None, "run_id": run["id"] if run else None})

    return app


if os.environ.get("VERCEL"):  # Vercel imports `app` from here; /tmp is a function's only writable folder
    for key, value in {"DEMO": "1", "DB_PATH": f"{tempfile.gettempdir()}/app.sqlite",
                       "STOCKS_FILE": f"{tempfile.gettempdir()}/stocks.csv", "CODES_FILE": f"{tempfile.gettempdir()}/codes.txt", "MOCK_LIVE": "1",
                       "WB_TOKEN": secrets.token_hex(16), "OZON_API_KEY": secrets.token_hex(16)}.items():
        os.environ.setdefault(key, value)
    app = create_app()
