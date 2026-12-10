"""The demo's clock-driven data (dev/mock/live.py): two copies of the demo agree at the same moment, and the day moves on."""

import time
from datetime import UTC, datetime

import httpx
import pytest

from apps.dashboard import db
from apps.dashboard.sync import Settings, Sync
from dev.mock import live, ozon, server

SEED = 42
NOON = datetime(2026, 12, 9, 12, 10, tzinfo=UTC).timestamp()  # 15:10 in Moscow, between two order slots


async def copy(folder, clock) -> Sync:
    """One demo copy: its own mocks, folder and database, as a fresh serverless instance has."""
    folder.mkdir()
    live.files(folder / "stocks.csv", folder / "codes.txt", SEED, True)
    mocks = ozon.together(server.create_app(SEED, live=True), ozon.create_app(SEED, live=True))

    async def sleep(_):
        pass

    return Sync(Settings(folder / "app.sqlite", folder / "stocks.csv", "http://mock/wb", "http://mock/wb", "t", frozenset({"Север"}),
                         "http://mock/ozon", "c", "k", folder / "codes.txt"),
                httpx.AsyncClient(transport=httpx.ASGITransport(app=mocks)), sleep)


def snapshot(sync: Sync) -> tuple:
    con = sync.con
    return (sorted(tuple(r) for r in con.execute("SELECT market, id, state FROM orders")),
            sorted(tuple(r) for r in con.execute("SELECT warehouse, chrt_id, sent_amount FROM rows r JOIN runs u ON u.id = r.run_id "
                                                 "WHERE u.market = 'wb' AND bucket = 'sent'")),
            sorted(tuple(r) for r in con.execute("SELECT line, state FROM codes")))


@pytest.fixture
def clock(monkeypatch):
    now = {"t": NOON}
    monkeypatch.setattr(time, "time", lambda: now["t"])
    return now


async def test_two_demo_copies_show_the_same_data_at_the_same_moment(tmp_path, clock):
    a, b = await copy(tmp_path / "a", clock), await copy(tmp_path / "b", clock)
    await a.run_once()
    clock["t"] += 40  # the second copy wakes up a little later, within the same half hour
    await b.run_once()
    assert snapshot(a) == snapshot(b)
    wb_orders = a.con.execute("SELECT count(*) FROM orders WHERE market = 'wb'").fetchone()[0]
    assert wb_orders == 24 * 3600 // live.WB_EVERY  # the last 24 hours, one every 30 minutes
    states = dict(a.con.execute("SELECT state, count(*) FROM orders WHERE market = 'wb' GROUP BY state").fetchall())
    assert states.get("waiting") and states.get("found") and states.get("plain")
    assert "минус" in a.con.execute("SELECT group_concat(reason) FROM rows").fetchone()[0]  # orders since 06:00 lower the stock
    for s in (a, b):
        await s.close()


async def test_the_day_moves_on_new_orders_then_a_new_morning_file(tmp_path, clock):
    a = await copy(tmp_path / "a", clock)
    await a.run_once()
    first = {r[0] for r in a.con.execute("SELECT id FROM orders WHERE market = 'wb'")}
    clock["t"] += 2 * 3600
    await a.run_once()
    now_ids = {r[0] for r in a.con.execute("SELECT id FROM orders WHERE market = 'wb'")}
    assert len(now_ids - first) == 4  # four new WB orders in two hours
    stocks = a.settings.stocks_file
    before = (stocks.stat().st_mtime, stocks.read_text())
    clock["t"] = live.file_time(NOON) + live.DAY + 60  # the next morning, a minute after 06:00 Moscow time
    live.files(stocks, a.settings.codes_file, SEED, True)
    assert stocks.stat().st_mtime == live.file_time(clock["t"]) > before[0] and stocks.read_text() != before[1]
    live.files(stocks, a.settings.codes_file, SEED, True)  # the same morning: not written again
    assert stocks.stat().st_mtime == live.file_time(clock["t"])
    await a.close()


async def test_a_live_supply_attaches_codes_and_the_mock_refuses_some(tmp_path, clock):
    a = await copy(tmp_path / "a", clock)
    await a.run_once()
    said = await a.assemble()
    assert said.startswith("Поставка WB-GI-1000001")
    states = dict(a.con.execute("SELECT state, count(*) FROM orders WHERE market = 'wb' GROUP BY state").fetchall())
    assert states.get("ready") and "found" not in states
    assert db.last_run(a.con, "wb")["status"] == "ok"
    await a.close()
