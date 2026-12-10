"""Part 2: marking codes and orders in core, then a full sync against both mocks, the supply and the cut-off rule."""

import os
import time

import httpx
import pytest

from apps.dashboard import db, orders
from apps.dashboard.sync import Settings, Sync
from core.rules.orders import GS, CodeState, Mark, OrderState, balanced, code_gtin, gtin, match, read_codes
from dev.mock import ozon, server
from dev.mock.data import make_cards, make_codes, make_orders, write_codes_file, write_stocks_file

SEED = 42
CODE = f"0104600000000010215Abc123{GS}91EE10{GS}92xyz"


def test_code_with_gs_is_read_whole_and_ean13_matches_gtin14():
    assert code_gtin(CODE) == "04600000000010"
    assert gtin("4600000000010") == "04600000000010"  # 13-digit barcode, 14-digit GTIN with a leading zero
    assert read_codes(f"﻿{CODE}\r\n\n{CODE}\n") == [(1, CODE), (3, CODE)]  # GS kept, blank line skipped
    assert code_gtin("0104600000000010") is None and code_gtin("not a code") is None


def test_every_order_and_code_lands_in_one_bucket():
    g = "04600000000010"
    marks = [Mark("1", g, True), Mark("2", g, True), Mark("3", "", False), Mark("4", "09999999999999", True),
             Mark("5", g, True, "ready", "done-code")]
    other = CODE.replace("Abc123", "Zzz999")
    codes = [(1, CODE), (2, CODE), (3, "garbage"), (4, f"01{'1' * 14}21serial"), (5, other), (6, "done-code")]
    states, lines = match(marks, codes)
    assert balanced(marks, codes, states, lines)
    assert {k: v[0] for k, v in states.items()} == {"1": OrderState.FOUND, "2": OrderState.FOUND, "3": OrderState.PLAIN,
                                                   "4": OrderState.WAITING, "5": OrderState.READY}
    assert [c.state for c in lines] == [CodeState.FOUND, CodeState.REPEAT, CodeState.REJECTED, CodeState.NO_ORDER,
                                        CodeState.FOUND, CodeState.REJECTED]  # "done-code" does not parse
    assert states["1"][1] == CODE and states["2"][1] == other  # someone else's code is never attached


@pytest.fixture
async def both(tmp_path):
    wb, oz = server.create_app(SEED), ozon.create_app(SEED)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ozon.together(wb, oz)), base_url="http://mock")
    write_stocks_file(tmp_path / "stocks.csv", SEED)
    os.utime(tmp_path / "stocks.csv", (0, 0))  # an old file: every mock order came after it
    write_codes_file(tmp_path / "codes.txt", SEED)

    async def sleep(_):
        pass

    settings = Settings(tmp_path / "app.sqlite", tmp_path / "stocks.csv", "http://mock/wb", "http://mock/wb", "t",
                        frozenset({"Север"}), "http://mock/ozon", "client", "key", tmp_path / "codes.txt")
    sync = Sync(settings, http, sleep)
    yield sync, wb.state.mock, oz.state.mock
    await sync.close()


def sent(con, market: str) -> dict[int, int]:
    run = db.last_run(con, market)
    return dict(con.execute("SELECT DISTINCT chrt_id, sent_amount FROM rows WHERE run_id = ? AND bucket = 'sent'", (run["id"],)))


async def test_one_sync_writes_both_marketplaces_and_orders_lower_both(both):
    sync, wb, oz = both
    await sync.run_once()
    for market in ("wb", "ozon"):
        run = db.last_run(sync.con, market)
        assert run["status"] == "ok", run["error"]
        assert sum(run[b] for b in ("sent", "duplicate", "bad_value", "conflict", "unknown_warehouse", "closed_warehouse",
                                    "unknown_barcode")) == run["total_rows"]
    assert {k: v for k, v in sent(sync.con, "wb").items() if k not in wb.lost} == wb.stocks[507001]
    assert {k: v for k, v in sent(sync.con, "ozon").items() if k not in oz.lost} == oz.stocks[22_000_001]
    assert wb.stocks[507002] == {} and oz.stocks[22_000_002] == {}  # Юг is closed on both
    # an order from either marketplace lowers the size on both, by the same pieces
    o = sync.con.execute("SELECT * FROM orders WHERE market = 'ozon' AND warehouse = 'Север' LIMIT 1").fetchone()
    row = sync.con.execute("SELECT reason FROM rows WHERE run_id = ? AND barcode = ? AND bucket = 'sent'",
                           (db.last_run(sync.con, "wb")["id"], o["barcode"])).fetchone()
    assert row and "в заказах после файла" in row["reason"]
    ordered = orders.ordered(sync.con, "wb", db.datetime.fromtimestamp(0, db.UTC))
    assert sum(ordered.values()) == sync.con.execute("SELECT sum(qty) FROM orders WHERE warehouse != ''").fetchone()[0] - \
        sync.con.execute("SELECT coalesce(sum(qty), 0) FROM orders o WHERE NOT EXISTS (SELECT 1 FROM catalog c "
                         "WHERE c.market = 'wb' AND c.barcode = o.barcode)").fetchone()[0]


async def test_an_order_listed_twice_lowers_stock_once(both):
    sync, *_ = both
    await sync.run_once()
    first = sent(sync.con, "wb")
    await sync.run_once()  # the mocks list the same orders again
    assert sent(sync.con, "wb") == first
    assert sync.con.execute("SELECT count(*) FROM orders").fetchone()[0] == 40 + sum(
        len(p["products"]) for p in both[2].postings)


async def test_a_newer_stocks_file_resets_the_count(both):
    sync, *_ = both
    await sync.run_once()
    assert any("в заказах после файла" in r[0] for r in sync.con.execute("SELECT reason FROM rows"))
    later = time.time() + 3600
    os.utime(sync.settings.stocks_file, (later, later))  # a file saved after every order
    await sync.run_once()
    run = db.last_run(sync.con, "wb")["id"]
    assert not sync.con.execute("SELECT count(*) FROM rows WHERE run_id = ? AND reason LIKE '%заказах%'", (run,)).fetchone()[0]


async def test_ozon_failure_does_not_stop_wb(both, monkeypatch):
    sync, wb, oz = both
    monkeypatch.setitem(ozon.FAILURES, "stocks", (503, 1, 1))  # every Ozon write fails
    await sync.run_once()
    assert db.last_run(sync.con, "wb")["status"] == "ok" and wb.stocks[507001]
    assert db.last_run(sync.con, "ozon")["status"] == "error" and oz.stocks[22_000_001] == {}


async def test_orders_that_did_not_load_stop_every_write(both, monkeypatch):
    sync, wb, oz = both
    monkeypatch.setitem(ozon.FAILURES, "postings", (500, 1, 1))  # the posting list always answers 500
    await sync.run_once()
    for market in ("wb", "ozon"):
        assert "чтобы не продать лишнее" in db.last_run(sync.con, market)["error"]
    assert wb.stocks[507001] == {} and oz.stocks[22_000_001] == {}


async def test_supply_takes_orders_with_codes_and_never_gets_409(both):
    sync, wb, _ = both
    said = await sync.refresh_orders()
    assert "Ждут код: 4" in said
    said = await sync.assemble()
    assert said == "Поставка WB-GI-1000001: 36 заданий добавлено, 11 кодов принято, 1 код отклонён."
    c = orders.counts(sync.con)
    assert (c["ready"], c["rejected"], c["waiting"], c["plain"]) == (11, 1, 4, 24)
    assert sum(c.get(s, 0) for s in OrderState) == 40 and sum(c.get(f"code_{s}", 0) for s in CodeState) == c["codes"] == 14
    assert (c["code_attached"], c["code_rejected"], c["code_repeat"], c["code_no_order"]) == (11, 1, 1, 1)
    waiting = {r["id"] for r in sync.con.execute("SELECT id FROM orders WHERE state = 'waiting'")}
    assert waiting and not waiting & {str(o) for ids in wb.supplies.values() for o in ids}
    statuses = {r["status"] for r in sync.con.execute("SELECT status FROM api_log")}
    assert 409 not in statuses and 400 in statuses  # the mock refuses one code, as planned
    assert (await sync.assemble()).startswith("Нет заданий для поставки")  # a second press adds nothing
    assert len(wb.supplies) == 1  # one active supply, its ID kept by the service


def test_codes_file_has_the_planned_cases():
    codes = make_codes(make_orders(make_cards(SEED), SEED), SEED)
    assert len(codes) == 14 and len(set(codes)) == 13 and all(GS in c for c in codes)


async def test_orders_screens_and_the_ozon_view_render(tmp_path, monkeypatch):
    from apps.dashboard.main import create_app

    write_stocks_file(tmp_path / "stocks.csv", SEED)
    monkeypatch.setenv("USE_MOCK", "1")
    app = create_app(Settings(tmp_path / "app.sqlite", tmp_path / "stocks.csv", "", "", "demo", frozenset({"Север"}),
                              codes_file=tmp_path / "codes.txt"))
    page = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app")
    await app.state.sync.run_once()
    orders_page = (await page.get("/?view=orders")).text
    assert orders_page.count('data-side="/order/') == 40 + sum(len(p["products"]) for p in ozon.State(SEED).postings)
    assert "Ждёт код" in orders_page and 'class="mp mp-ozon"' in orders_page
    assert (await page.get("/?view=orders&om=ozon&q=0880")).status_code == 200
    codes_page = (await page.get("/?view=codes")).text
    assert codes_page.count('<span class="gs">GS</span>') == 2 * 14 and "Нет задания" in codes_page
    assert "Активной поставки нет" in (await page.get("/?view=supply")).text
    done = await page.post("/orders/assemble")
    assert done.status_code == 303 and "say=" in done.headers["location"]
    supply = (await page.get(done.headers["location"])).text
    assert "WB-GI-1000001" in supply and "Поставка WB-GI-1000001: 36" in supply
    assert (await page.post("/orders/refresh")).status_code == 303
    order_id = app.state.sync.con.execute("SELECT id FROM orders WHERE state = 'ready'").fetchone()[0]
    assert "Код прикреплён и проверен" in (await page.get(f"/order/wb/{order_id}")).text
    ozon_page = (await page.get("/?m=ozon&view=all")).text
    assert 'class="mp-ozon on"' in ozon_page and 'data-side="/card/' in ozon_page and "?m=ozon" in ozon_page
    barcode = app.state.sync.con.execute("SELECT barcode FROM orders WHERE market = 'ozon'").fetchone()[0]
    assert "Остатки по размерам" in (await page.get(f"/card/{barcode}?m=ozon")).text
    assert "/ozon/v2/products/stocks" not in (await page.get("/?m=ozon&view=log")).text  # paths are stored without the base
    assert "/v2/products/stocks" in (await page.get("/?m=ozon&view=log")).text
    await page.aclose()
    await app.state.sync.close()


async def test_an_unreadable_codes_file_does_not_stop_the_stock_sync(both):
    sync, *_ = both
    sync.settings.codes_file.write_bytes(b"\xff\xfe\x00broken")
    await sync.run_once()
    assert db.last_run(sync.con, "wb")["status"] == "ok"
    assert "UTF-8" in await sync.refresh_orders()
