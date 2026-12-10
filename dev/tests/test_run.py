"""One full run against the mock with its failures on, plus bad files, concurrency and load."""

import asyncio
import random
import re
import time
from collections import Counter

import httpx
import pytest

from apps.dashboard import db
from apps.dashboard.sync import Settings, Sync
from core.rules import stock
from dev.mock import server
from dev.mock.data import lost_chrt_ids, make_cards, write_stocks_file

SEED = 42


@pytest.fixture
async def setup(tmp_path):
    mock = server.create_app(SEED)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=mock), base_url="http://mock",
                             headers={"Authorization": "test-token"})  # for the test's own calls to the mock
    file_rows = write_stocks_file(tmp_path / "stocks.csv", SEED)
    waits: list[float] = []

    async def sleep(seconds: float) -> None:
        waits.append(seconds)

    settings = Settings(tmp_path / "app.sqlite", tmp_path / "stocks.csv", "http://mock", "http://mock",
                        "test-token", frozenset({"Север"}), codes_file=tmp_path / "codes.txt")
    sync = Sync(settings, http, sleep)
    yield sync, http, mock.state.mock, file_rows, waits
    await sync.close()


async def test_full_run(setup):
    sync, http, state, file_rows, waits = setup
    run_id = await sync.run_once()
    run = db.last_run(sync.con)
    assert run["id"] == run_id and run["status"] == "ok", run["error"]

    # balance: every file row in exactly one bucket
    rows = sync.con.execute("SELECT bucket, count(*) n FROM rows WHERE run_id = ? GROUP BY bucket",
                            (run_id,)).fetchall()
    counts = {r["bucket"]: r["n"] for r in rows}
    assert sum(counts.values()) == run["total_rows"] == file_rows
    assert counts["bad_value"] == 20 and counts["duplicate"] == 8 and counts["conflict"] == 10
    assert counts["unknown_warehouse"] == 3

    # the two lost sizes show up as read-back mismatches, nothing else does
    mismatched = {r["chrt_id"] for r in sync.con.execute(
        "SELECT DISTINCT chrt_id FROM rows WHERE run_id = ? AND check_result != 'ok'", (run_id,))}
    assert mismatched == lost_chrt_ids(make_cards(SEED))
    assert run["mismatches"] == 2

    # nothing written to Юг, according to the mock's own journal
    journal = (await http.get("/mock/journal")).json()
    assert journal["writes"] == {"507001": 2, "507002": 0}

    # what the mock stored equals what we sent, except the two lost sizes
    sent = dict(sync.con.execute("SELECT DISTINCT chrt_id, sent_amount FROM rows WHERE run_id = ? "
                                 "AND bucket = 'sent'", (run_id,)).fetchall())
    assert {c: a for c, a in sent.items() if c not in state.lost} == state.stocks[507001]

    # every planned failure is logged, retried, and the 429 wait came from the header
    statuses = Counter({r["status"]: r["n"] for r in db.status_counts(sync.con, run_id)})
    assert {429, 500, 503} <= set(statuses) and set(statuses) <= {200, 204, 429, 500, 503}
    assert 1.0 in waits

    # every 2xx call says what it carried; the read-back that lost two sizes shows it
    notes = sync.con.execute("SELECT method, path, status, carried FROM api_log WHERE run_id = ?", (run_id,)).fetchall()
    assert all(n["carried"] for n in notes if 200 <= n["status"] < 300)
    # a temporary failure says the service retried it; every planned failure here was retried
    assert all(n["carried"] == "временный отказ, сервис повторил запрос" for n in notes if n["status"] >= 300)
    def numbers(text):  # "в ответе 1 050 размеров из 1 052" -> [1050, 1052]
        return [int(x.replace("\u00a0", "")) for x in re.findall(r"\d[\d\u00a0]*\d|\d", text)]

    assert sum(numbers(n["carried"])[0] for n in notes if n["method"] == "PUT" and n["status"] == 204) == len(sent)
    reads = [numbers(n["carried"]) for n in notes if n["method"] == "POST" and n["status"] == 200
             and n["path"].startswith("/api/v3/stocks")]
    assert sum(asked - got for got, asked in reads) == 2

    # a size sent without one of its barcodes is flagged (seed 42 has one)
    assert len(db.partial_sizes(sync.con, run_id)) == 1


async def test_retries_stop_after_three(setup, monkeypatch):
    sync, _, state, _, _ = setup
    monkeypatch.setitem(server.FAILURES, "write", (503, 1, 1))  # every write fails
    run_id = await sync.run_once()
    run = db.last_run(sync.con)
    assert run["status"] == "error" and "503" in run["error"]
    puts = sync.con.execute("SELECT count(*) FROM api_log WHERE run_id = ? AND method = 'PUT'",
                            (run_id,)).fetchone()[0]
    assert puts == 2 * 4  # two batches, one try plus three retries each
    assert state.stocks[507001] == {}
    checks = {r[0] for r in sync.con.execute("SELECT DISTINCT check_result FROM rows "
                                             "WHERE run_id = ? AND bucket = 'sent'", (run_id,))}
    assert checks == {"write_failed"}


async def test_lost_row_makes_the_run_red_and_writes_nothing(setup, monkeypatch):
    sync, _, state, file_rows, _ = setup
    real_plan = stock.plan

    def plan_losing_a_row(*args):
        result = real_plan(*args)
        return stock.Plan(result.outcomes[1:], result.writes)

    monkeypatch.setattr(stock, "plan", plan_losing_a_row)
    run_id = await sync.run_once()
    run = db.last_run(sync.con)
    bucket_sum = sum(run[b.value] for b in stock.Bucket)
    assert run["status"] == "red"
    assert run["total_rows"] == file_rows  # the file's count, not the bucket sum
    assert "строка 2 (" in run["error"] and "не попала ни в одну группу" in run["error"]  # names the lost line
    assert bucket_sum == file_rows - 1
    assert sync.con.execute("SELECT count(*) FROM api_log WHERE run_id = ? AND method = 'PUT'",
                            (run_id,)).fetchone()[0] == 0
    assert state.stocks[507001] == {}


async def test_second_run_while_running_is_refused(setup):
    sync, *_ = setup
    async with sync.lock:
        assert await sync.run_once() is None


async def test_every_view_renders_and_counts_match(tmp_path, monkeypatch):
    """The dashboard before and after a run: every tab, filter, side panel and export answers 200,
    and each tab's count is the number of rows it lists."""
    from apps.dashboard.main import create_app

    write_stocks_file(tmp_path / "stocks.csv", SEED)
    monkeypatch.setenv("USE_MOCK", "1")
    app = create_app(Settings(tmp_path / "app.sqlite", tmp_path / "stocks.csv", "", "", "demo", frozenset({"Север"})))
    page = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app")
    assert "Синхронизаций ещё не было" in (await page.get("/")).text
    await app.state.sync.run_once()
    shown = re.compile(r'id="shown">показано (\d[\d ]*)(?: из (\d[\d ]*))?')
    for view in ("all", "Север", "Юг", "problems", "mismatch"):
        html = (await page.get(f"/?view={view}&limit=5000")).text
        tab = re.search(rf'view={view}" class="on"[^>]*>.*?<span[^>]*>([\d ]+)</span>', html).group(1)
        listed = shown.search(html)
        assert listed.group(1) == tab and listed.group(2) is None, view
        assert html.count('data-side="/card/') == int(tab.replace(" ", "")), view
    assert '?view=mismatch" class="">Не сошлось с API<' in (await page.get("/")).text  # the tab is named by its rows
    for path in ("/?view=log", "/?view=log&status=429", "/?view=all&q=кепка&sort=amount&desc=1", "/?view=all&zero=1&max=5",
                 "/call/1", "/card/0000"):
        assert (await page.get(path)).status_code == 200, path
    barcode = re.search(r'data-side="/card/(\d+)"', (await page.get("/")).text).group(1)
    assert "Остатки по размерам" in (await page.get(f"/card/{barcode}")).text
    csv = (await page.get("/rows.csv?view=problems&format=file")).text.lstrip("﻿").splitlines()
    assert csv[0] == "баркод;склад;остаток" and len(csv) == 1 + sum(
        db.last_run(app.state.sync.con)[b] for b in ("bad_value", "conflict", "duplicate", "unknown_barcode", "unknown_warehouse"))
    # the export says what the API confirmed, like the screen: a size the read did not return is not «Отправлено»
    full = (await page.get("/rows.csv?view=mismatch")).text.lstrip("\ufeff").splitlines()
    assert full[1:] and all(";Не сошлось;API не вернул этот размер при чтении" in line for line in full[1:])
    await page.aclose()
    await app.state.sync.close()


async def test_two_syncs_at_once_run_one(setup):
    sync, *_ = setup
    results = await asyncio.gather(sync.run_once(), sync.run_once())
    assert sorted(r is None for r in results) == [False, True]
    assert sync.con.execute("SELECT count(*) FROM runs").fetchone()[0] == 1


@pytest.mark.parametrize("content, error", [
    (None, "Файл остатков не найден"),
    (b"\xff\xfe\x00b\x00a\x00r", "Файл остатков не в кодировке UTF-8. Сохраните его как CSV UTF-8"),
    (b"barcode;warehouse;amount\n1;2;3\n", "Первая строка файла должна быть «баркод;склад;остаток»."),
])
async def test_unreadable_file_stops_the_run_in_plain_words(setup, content, error):
    sync, _, state, *_ = setup
    if content is None:
        sync.settings.stocks_file.unlink()
    else:
        sync.settings.stocks_file.write_bytes(content)
    await sync.run_once()
    run = db.last_run(sync.con)
    assert (run["status"], run["error"].split(":")[0] if "не найден" in error else run["error"]) == ("error", error)
    assert state.stocks[507001] == {}


async def test_header_only_file_is_a_clean_empty_run(setup):
    sync, _, state, *_ = setup
    sync.settings.stocks_file.write_text("баркод;склад;остаток\n", encoding="utf-8")
    await sync.run_once()
    run = db.last_run(sync.con)
    assert (run["status"], run["total_rows"], run["sent"]) == ("ok", 0, 0)
    assert db.data_run(sync.con)["id"] == run["id"]  # the dashboard shows it as a run, with no rows
    assert state.stocks[507001] == {}


async def test_load_100001_rows(tmp_path, monkeypatch):
    """A big chain's file: the balance holds, writes go in batches of 1,000, pages answer fast, the CSV has every row.
    Bigger files: dev/tools/scale.py (1,000,000 rows measured in docs/decisions.md)."""
    import dev.mock.data
    from apps.dashboard.main import create_app

    monkeypatch.setattr(dev.mock.data, "CARDS", 13_000)  # about 50,000 barcodes, so each line is its own size and warehouse
    wb = server.create_app(SEED)
    barcodes = [b for c in wb.state.mock.cards for s in c["sizes"] for b in s["skus"]]
    rng = random.Random(7)
    lines = [f"{b};{w};{rng.randint(0, 99)}" for b in barcodes for w in ("Север", "Юг")][:100_001]
    (tmp_path / "stocks.csv").write_text("\n".join(["баркод;склад;остаток", *lines]) + "\n", encoding="utf-8")

    async def no_wait(_: float) -> None:
        pass

    settings = Settings(tmp_path / "app.sqlite", tmp_path / "stocks.csv", "http://mock", "http://mock", "test-token",
                        frozenset({"Север"}))
    sync = Sync(settings, httpx.AsyncClient(transport=httpx.ASGITransport(app=wb), base_url="http://mock"), no_wait)
    started = time.perf_counter()
    await sync.run_once()
    took = time.perf_counter() - started
    run = db.last_run(sync.con)
    assert run["total_rows"] == 100_001 and sum(run[b.value] for b in stock.Bucket) == 100_001, run["error"]
    sizes = [int(re.search(r"(\d[\d\xa0 ]*) размер", n["carried"]).group(1).replace("\xa0", "").replace(" ", ""))
             for n in sync.con.execute("SELECT carried FROM api_log WHERE method = 'PUT' AND status = 204")]
    assert len(sizes) > 40 and max(sizes) == 1000
    assert took < 30, f"sync took {took:.1f}s"

    app = create_app(sync.settings)
    app.state.sync.con.close()
    app.state.sync.con = sync.con
    page = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app")
    for path in ("/?view=all", "/?view=all&q=2&sort=amount&desc=1", "/rows.csv?view=all"):
        started = time.perf_counter()
        answer = await page.get(path)
        assert answer.status_code == 200
        assert time.perf_counter() - started < 3, path
    assert len(answer.text.splitlines()) == 1 + 100_001  # no silent cut-off
    await page.aclose()
    await sync.close()


async def test_old_runs_drop_their_rows(setup):
    """A big file every minute would fill the disk: only the last KEEP_ROWS runs keep their rows."""
    sync, *_ = setup
    for _ in range(db.KEEP_ROWS + 2):
        await sync.run_once()
    kept = [r[0] for r in sync.con.execute("SELECT DISTINCT run_id FROM rows ORDER BY run_id")]
    last = db.last_run(sync.con)["id"]
    assert kept == list(range(last - db.KEEP_ROWS + 1, last + 1))
    assert sync.con.execute("SELECT count(*) FROM runs").fetchone()[0] == db.KEEP_ROWS + 2  # the run history stays


async def test_demo_mode_limits_what_visitors_can_change(tmp_path, monkeypatch):
    """DEMO=1: a visible «Демо-доступ» badge, auto-sync and catalog refresh off, one sync per minute per visitor and
    one every 10 s for everyone. The visitor is the last X-Forwarded-For entry, the one the host's proxy adds, so a
    forged header does not reset the limit. Syncs run inside the request, because a serverless host may freeze
    work left after the response, and the first visit runs one so it sees rows."""
    import importlib

    monkeypatch.setenv("VERCEL", "1")  # what Vercel sets; the module then builds `app` with demo defaults
    monkeypatch.setattr("secrets.token_hex", lambda n: "random-token")
    monkeypatch.setattr("tempfile.gettempdir", lambda: str(tmp_path))
    for key in ("DEMO", "DB_PATH", "STOCKS_FILE", "WB_TOKEN"):
        monkeypatch.delenv(key, raising=False)
    from apps.dashboard import main
    app = importlib.reload(main).app
    monkeypatch.delenv("VERCEL")
    assert app.state.sync.settings.db_path == tmp_path / "app.sqlite"
    page = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app")
    home = (await page.get("/")).text
    assert "Демо-доступ" in home and db.last_run(app.state.sync.con)["status"] == "ok"
    assert 'name="on" value="1" disabled' in home and 'action="/catalog"' not in home

    assert (await page.post("/loop", content="on=1&every=1")).headers["location"].endswith("notice=demo_off")
    assert not app.state.sync.looping
    assert (await page.post("/catalog")).headers["location"].endswith("notice=demo_off")

    visitor = {"X-Forwarded-For": "1.1.1.1, 10.0.0.1"}
    assert (await page.post("/run", headers=visitor)).headers["location"] == "/"
    assert db.last_run(app.state.sync.con)["status"] == "ok"  # finished before the answer
    forged = {"X-Forwarded-For": "9.9.9.9, 10.0.0.1"}  # same proxy entry: the same visitor
    assert (await page.post("/run", headers=forged)).headers["location"].endswith("notice=cooldown")
    other = {"X-Forwarded-For": "10.0.0.2"}  # another visitor, but within 10 s of the last sync
    assert (await page.post("/run", headers=other)).headers["location"].endswith("notice=busy")
    await page.aclose()
    await app.state.sync.close()
