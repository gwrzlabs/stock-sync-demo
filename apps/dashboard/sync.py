"""One run: read the file, plan, write in batches, read back, save. Plus the once-a-minute loop."""

import asyncio
import contextlib
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx

from apps.dashboard import db, orders
from core.markets.http import Api, ApiError, status_kind
from core.markets.ozon import Ozon
from core.markets.wb import WB
from core.rules import stock
from core.rules.stock import Check, SizeResult

INTERVALS = (1, 5, 15, 30, 60)  # auto-sync choices, in minutes
NAMES = {"wb": "WB", "ozon": "Ozon"}
STOPPED = {"cards": "Каталог не загрузился", "product/": "Каталог не загрузился", "warehouse": "Список складов не загрузился",
           "orders/new": "Заказы не загрузились", "posting": "Заказы не загрузились"}


def plain(exc: ApiError, what: str = "") -> str:
    """A failed call in words for the status line: what did not work and what the API answered. The raw answer is in the log."""
    what = what or next((t for k, t in STOPPED.items() if k in exc.path), f"Запрос {exc.path} не прошёл")
    if exc.status is None:
        return f"{what}: API не ответил"
    retried = " после трёх повторов" if status_kind(exc.status) == "temporary" else ""
    return f"{what}: API ответил {exc.status}{retried}"


@dataclass(frozen=True)
class Settings:
    db_path: Path
    stocks_file: Path
    content_url: str
    marketplace_url: str
    token: str
    writable: frozenset[str]
    ozon_url: str = ""  # empty: Ozon is off
    ozon_client_id: str = ""
    ozon_api_key: str = ""
    codes_file: Path = Path("data/codes.txt")

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ.get
        return cls(Path(env("DB_PATH", "data/app.sqlite")), Path(env("STOCKS_FILE", "data/stocks.csv")),
                   env("WB_CONTENT_URL", "http://127.0.0.1:8000/wb"),
                   env("WB_MARKETPLACE_URL", "http://127.0.0.1:8000/wb"), env("WB_TOKEN", ""),
                   frozenset(n.strip() for n in env("WRITE_WAREHOUSES", "Север").split(",") if n.strip()),
                   env("OZON_URL", "http://127.0.0.1:8000/ozon"), env("OZON_CLIENT_ID", ""), env("OZON_API_KEY", ""),
                   Path(env("CODES_FILE", "data/codes.txt")))

    @property
    def markets(self) -> tuple[str, ...]:
        return ("wb", "ozon") if self.ozon_url else ("wb",)


async def send(api: Api, warehouse_id: int, batch: dict[int, int]) -> tuple[dict[int, SizeResult], str | None]:
    """Write one batch and read it back. A failure marks the batch instead of stopping the run."""
    try:
        await api.write_stocks(warehouse_id, batch)
    except ApiError as exc:
        return stock.failed(batch, Check.WRITE_FAILED), plain(exc, "Запись остатков не прошла")
    try:
        return stock.reconcile(batch, await api.read_stocks(warehouse_id, list(batch))), None
    except ApiError as exc:
        return stock.failed(batch, Check.READ_FAILED), plain(exc, "Проверка записанных остатков не прошла")


class Sync:
    def __init__(self, settings: Settings, http: httpx.AsyncClient | None = None,
                 sleep: Callable[[float], Awaitable] = asyncio.sleep):
        self.settings, self.sleep = settings, sleep
        self.con = db.connect(settings.db_path)
        self.http = http or httpx.AsyncClient(timeout=30)
        self.lock = asyncio.Lock()
        self.loop_task: asyncio.Task | None = None
        self.every = 5  # minutes between auto-sync runs
        self.next_at: float | None = None  # loop clock time of the next auto-sync run
        self.after: list[Callable[[], Awaitable]] = []  # run after each sync: the Sheets export, then the bot's alerts
        self.sheets_error = ""  # the last Sheets failure, shown in the dashboard

    def api(self, market: str = "wb", run_id: int | None = None) -> WB | Ozon:
        s, log = self.settings, lambda call: db.log_call(self.con, market, run_id, call)
        api = (Ozon(self.http, s.ozon_url, s.ozon_client_id, s.ozon_api_key, log, self.sleep) if market == "ozon" else
               WB(self.http, s.content_url, s.marketplace_url, s.token, log, self.sleep))
        api.refs = db.catalog_map(self.con, market, "chrt_id", "ref")
        return api

    async def refresh_catalog(self, market: str = "wb", api: Api | None = None) -> None:
        api = api or self.api(market)
        db.save_catalog(self.con, market, await api.catalog())
        api.refs = db.catalog_map(self.con, market, "chrt_id", "ref")

    async def run_once(self) -> int | None:
        """One sync of every marketplace. Returns the WB run id, or None when a sync is already going."""
        if self.lock.locked():
            return None
        async with self.lock:
            ids = await self._run()
        for hook in self.after:
            with contextlib.suppress(Exception):  # an alert or export failure never fails the sync; each logs its own
                await hook()
        return ids["wb"]

    async def load(self, market: str, api: Api) -> dict[str, int]:
        """The market's warehouses, its catalog if none is stored, and its new orders, saved once."""
        if not db.catalog_map(self.con, market):
            await self.refresh_catalog(market, api)
        warehouses = await api.warehouses()
        orders.save(self.con, market, await api.new_orders(), warehouses, api.findings)
        return warehouses

    async def _run(self) -> dict[str, int]:
        ids = {m: db.start_run(self.con, m) for m in self.settings.markets}
        apis = {m: self.api(m, ids[m]) for m in ids}
        loaded, stopped = {}, ""
        for m, api in apis.items():
            try:
                loaded[m] = await self.load(m, api)
            except ApiError as exc:
                stopped = f"{NAMES[m]}. {plain(exc)}. Остатки не отправлены ни на один маркетплейс, чтобы не продать лишнее"
        orders.rematch(self.con, self.settings.codes_file)
        for m, api in apis.items():
            await self._send(m, ids[m], api, loaded.get(m, {}), stopped)
        return ids

    async def _send(self, market: str, run_id: int, api: Api, warehouses: dict[str, int], stopped: str) -> None:
        file_rows, outcomes, counts, balanced, error = None, [], {}, True, stopped or None
        results: dict[tuple[str, int], SizeResult] = {}  # (warehouse name, item)
        try:
            rows = stock.parse_file(self.settings.stocks_file.read_text(encoding="utf-8"))
            file_rows = len(rows)
            if stopped:
                return
            catalog = db.catalog_map(self.con, market)
            cutoff = datetime.fromtimestamp(self.settings.stocks_file.stat().st_mtime, UTC)
            plan = stock.plan(rows, catalog, warehouses, self.settings.writable, orders.ordered(self.con, market, cutoff))
            outcomes = plan.outcomes
            counts, balanced = stock.balance(rows, outcomes)
            if not balanced:
                raise ValueError(f"Баланс строк не сошёлся: {stock.unaccounted(rows, outcomes)}. В API ничего не записано.")
            names = {wid: name for name, wid in warehouses.items()}
            for wid, sizes in plan.writes.items():
                if names[wid] not in self.settings.writable:  # core guarantees it; the writer checks again
                    raise ValueError(f"План пишет в закрытый склад {names[wid]}, запись остановлена.")
                for batch in stock.batches(sizes, api.batch):
                    sized, batch_error = await send(api, wid, batch)
                    error = batch_error or error
                    results |= {(names[wid], item): r for item, r in sized.items()}
        except ApiError as exc:
            error = plain(exc) + ". Остатки не отправлены"
        except FileNotFoundError:
            error = f"Файл остатков не найден: {self.settings.stocks_file}"
        except UnicodeDecodeError:
            error = "Файл остатков не в кодировке UTF-8. Сохраните его как CSV UTF-8"
        except (ValueError, OSError) as exc:
            error = str(exc)
        except Exception as exc:  # a bug: still close the run so it does not hang as "running"
            error = f"Внутренняя ошибка: {exc!r}"
            raise
        finally:
            status = "red" if not balanced else "error" if error else "ok"
            db.finish_run(self.con, run_id, status, error, api.findings, file_rows, outcomes, counts, results)

    async def refresh_orders(self) -> str:
        """«Обновить заказы и статусы»: new orders from every marketplace, codes matched again, attached codes read back."""
        async with self.lock:
            for m in self.settings.markets:
                try:
                    await self.load(m, self.api(m))
                except ApiError as exc:
                    return f"{NAMES[m]}. {plain(exc)}"
            if error := orders.rematch(self.con, self.settings.codes_file):
                return error
            await orders.recheck(self.con, self.api("wb"))
            c = orders.counts(self.con)
            return f"Заказы обновлены. Ждут код: {c.get('waiting', 0)}, код найден: {c.get('found', 0)}."

    async def assemble(self) -> str:
        async with self.lock:
            return await orders.assemble(self.con, self.api("wb"), self.settings.codes_file)

    @property
    def looping(self) -> bool:
        return self.loop_task is not None and not self.loop_task.done()

    def set_loop(self, on: bool, every: int | None = None) -> None:
        """Turns auto-sync on or off. A new interval restarts the wait, the first run comes at once."""
        if every in INTERVALS and every != self.every:
            self.every = every
            self.set_loop(False)
        if on and not self.looping:
            self.loop_task = asyncio.create_task(self._loop())
        elif not on and self.looping:
            self.loop_task.cancel()
            self.loop_task, self.next_at = None, None

    def next_in(self) -> int | None:
        """Seconds to the next auto-sync run, or None when auto-sync is off or a run is going."""
        if not self.looping or self.next_at is None:
            return None
        return max(0, round(self.next_at - asyncio.get_running_loop().time()))

    async def _loop(self) -> None:
        while True:
            self.next_at = None
            await self.run_once()
            self.next_at = asyncio.get_running_loop().time() + self.every * 60
            await asyncio.sleep(self.every * 60)

    async def close(self) -> None:
        self.set_loop(False)
        with contextlib.suppress(Exception):
            await self.http.aclose()
        self.con.close()
