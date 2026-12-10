"""How the sync and the dashboard behave with a big chain's file. Usage, from the project root:
.venv/bin/python dev/tools/scale.py 100000 [more sizes...]
Each size gets its own mock catalog (one line per barcode and warehouse), a full sync and timed page loads."""

import asyncio
import random
import resource
import sys
import tempfile
import time
from pathlib import Path

import httpx

sys.path.insert(0, ".")
import dev.mock.data
from apps.dashboard import db
from apps.dashboard.main import create_app
from apps.dashboard.sync import Settings, Sync
from dev.mock import ozon, server

PAGES = ("/?view=all", "/?view=all&q=худи", "/?view=all&sort=amount&desc=1", "/?view=problems",
         "/card/{barcode}", "/rows.csv?view=all")


async def measure(rows: int, folder: Path) -> None:
    dev.mock.data.CARDS = rows // 8 + 1  # about four barcodes a card, two warehouses
    app_mock, ozon_mock = server.create_app(7, token="demo"), ozon.create_app(7, "demo")
    app_mock.state.mock.lost, ozon_mock.state.mock.lost = set(), set()
    barcodes = [b for c in app_mock.state.mock.cards for s in c["sizes"] for b in s["skus"]][: rows // 2]
    rng = random.Random(1)
    lines = [f"{b};{w};{rng.randint(0, 500)}" for b in barcodes for w in ("Север", "Юг")]
    (folder / "stocks.csv").write_text("\n".join(["баркод;склад;остаток", *lines]) + "\n", encoding="utf-8")
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ozon.together(app_mock, ozon_mock)), timeout=120)

    async def no_wait(_: float) -> None:
        pass

    settings = Settings(folder / "app.sqlite", folder / "stocks.csv", "http://mock/wb", "http://mock/wb", "demo",
                        frozenset({"Север", "Юг"}), "http://mock/ozon", "demo", "demo", folder / "codes.txt")
    sync = Sync(settings, http, no_wait)
    started = time.perf_counter()
    await sync.run_once()
    took = time.perf_counter() - started
    calls = dict(sync.con.execute("SELECT market || ' ' || method, count(*) FROM api_log GROUP BY 1").fetchall())
    print(f"\n{len(lines):,} rows: sync of WB and Ozon {took:.1f} s, calls {calls}")
    for market in ("wb", "ozon"):
        run = db.last_run(sync.con, market)
        print(f"  {market}: status {run['status']}, sent {run['sent']}, error {run['error'] or '-'}")
    print(f"  database {(folder / 'app.sqlite').stat().st_size / 2**20:.0f} MB, "
          f"peak memory {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 2**20:.0f} MB")
    app = create_app(settings)
    app.state.sync.con.close()
    app.state.sync.con = sync.con
    page = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app", timeout=600)
    for path in PAGES:
        path = path.format(barcode=barcodes[len(barcodes) // 2])
        started = time.perf_counter()
        answer = await page.get(path)
        print(f"  {path:34} {answer.status_code} {time.perf_counter() - started:6.2f} s  {len(answer.content) / 2**20:5.1f} MB")
    await page.aclose()
    await sync.close()


async def main() -> None:
    for size in [int(a) for a in sys.argv[1:]] or [100_000]:
        with tempfile.TemporaryDirectory() as folder:
            await measure(size, Path(folder))


if __name__ == "__main__":
    asyncio.run(main())
