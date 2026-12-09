"""One run: read the file, plan, write in batches, read back, save. Plus the once-a-minute loop."""

import asyncio
import contextlib
import os
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

import httpx

from app import db
from core import stock
from core.stock import Check, SizeResult
from wb.client import WB, ApiError, status_kind

INTERVALS = (1, 5, 15, 30, 60)  # auto-sync choices, in minutes
STOPPED = {"cards": "Каталог не загрузился", "warehouses": "Список складов не загрузился"}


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

    @classmethod
    def from_env(cls) -> "Settings":
        env = os.environ.get
        return cls(Path(env("DB_PATH", "data/app.sqlite")), Path(env("STOCKS_FILE", "data/stocks.csv")),
                   env("WB_CONTENT_URL", "http://127.0.0.1:8000/wb"),
                   env("WB_MARKETPLACE_URL", "http://127.0.0.1:8000/wb"), env("WB_TOKEN", ""),
                   frozenset(n.strip() for n in env("WRITE_WAREHOUSES", "Север").split(",") if n.strip()))


async def send(api: WB, warehouse_id: int, batch: dict[int, int]) -> tuple[dict[int, SizeResult], str | None]:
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

    def api(self, run_id: int | None) -> WB:
        self.http.headers["Authorization"] = self.settings.token
        return WB(self.http, self.settings.content_url, self.settings.marketplace_url,
                  lambda call: db.log_call(self.con, run_id, call), self.sleep)

    async def refresh_catalog(self, api: WB | None = None) -> dict[str, int]:
        api = api or self.api(None)
        db.save_catalog(self.con, await api.catalog())
        return db.catalog_map(self.con)

    async def run_once(self) -> int | None:
        """Returns the run id, or None when a run is already going."""
        if self.lock.locked():
            return None
        async with self.lock:
            return await self._run()

    async def _run(self) -> int:
        run_id = db.start_run(self.con)
        api = self.api(run_id)
        file_rows, outcomes, counts, balanced, error = None, [], {}, True, None
        results: dict[tuple[str, int], SizeResult] = {}  # (warehouse name, chrtId)
        try:
            rows = stock.parse_file(self.settings.stocks_file.read_text(encoding="utf-8"))
            file_rows = len(rows)
            catalog = db.catalog_map(self.con) or await self.refresh_catalog(api)
            warehouses = await api.warehouses()
            plan = stock.plan(rows, catalog, warehouses, self.settings.writable)
            outcomes = plan.outcomes
            counts, balanced = stock.balance(rows, outcomes)
            if not balanced:
                raise ValueError(f"Баланс строк не сошёлся: {stock.unaccounted(rows, outcomes)}. В API ничего не записано.")
            names = {wid: name for name, wid in warehouses.items()}
            for wid, sizes in plan.writes.items():
                if names[wid] not in self.settings.writable:  # core guarantees it; the writer checks again
                    raise ValueError(f"План пишет в закрытый склад {names[wid]}, запись остановлена.")
                for batch in stock.batches(sizes):
                    sized, batch_error = await send(api, wid, batch)
                    error = batch_error or error
                    results |= {(names[wid], chrt): r for chrt, r in sized.items()}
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
        return run_id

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
