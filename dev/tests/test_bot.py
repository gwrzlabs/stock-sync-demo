"""Part 2: the Telegram bot's answers and alerts, the Sheets export and the «Пороги» import, with fakes for both services."""

import html
import json
import re
from datetime import datetime, timedelta

import httpx
import pytest

from apps.bot.answers import KEYS, when
from apps.bot.sheets import Sheets
from apps.bot.telegram import Bot
from apps.dashboard import db
from apps.dashboard.sync import Settings, Sync
from core.rules.stock import thresholds
from core.rules.words import number as n
from core.rules.words import plural
from dev.mock import ozon, server
from dev.mock.data import write_codes_file, write_stocks_file

SEED = 42


class Sheet:
    def __init__(self, values=None):
        self.values = values or []

    def clear(self):
        self.values = []

    def update(self, values, start, value_input_option):
        assert start == "A1" and value_input_option == "RAW"  # RAW keeps barcodes as text
        self.values = values

    def get_all_values(self):
        return self.values


class Book:
    def __init__(self, limits):
        self.sheets = {"Остатки": Sheet(), "Проблемы": Sheet(), "Пороги": Sheet(limits)}

    def worksheet(self, name):
        return self.sheets[name]


@pytest.fixture
async def synced(tmp_path):
    wb, oz = server.create_app(SEED), ozon.create_app(SEED)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ozon.together(wb, oz)), base_url="http://mock")
    write_stocks_file(tmp_path / "stocks.csv", SEED)
    write_codes_file(tmp_path / "codes.txt", SEED)

    async def sleep(_):
        pass

    sync = Sync(Settings(tmp_path / "db.sqlite", tmp_path / "stocks.csv", "http://mock/wb", "http://mock/wb", "t",
                         frozenset({"Север"}), "http://mock/ozon", "c", "k", tmp_path / "codes.txt"), http, sleep)
    sent: list[dict] = []

    async def telegram(request: httpx.Request) -> httpx.Response:
        sent.append({"method": request.url.path.rsplit("/", 1)[-1], **json.loads(request.content)})
        return httpx.Response(200, json={"ok": True, "result": []})

    bot = Bot(sync, "123:abc", {42}, "https://demo", httpx.AsyncClient(transport=httpx.MockTransport(telegram)))
    book = Book([["Артикул или баркод", "Минимум"], ["TS-0001", "1000"], ["0123456789", "5"], ["HD-0002", "пять"], ["", ""]])
    sync.after += [Sheets(sync, book).after_sync, bot.after_sync]
    await sync.run_once()
    yield sync, bot, book, sent
    await sync.close()


def test_threshold_rows_lose_no_zeros_quietly():
    good, bad = thresholds([["key", "min"], ["0460000000001", "3"], ["460000000001", "3"], ["TS-1", "x"], ["TS-1", ""], ["TS-2", "4"]])
    assert good == {"0460000000001": 3, "TS-2": 4}
    assert [line for line, *_ in bad] == [3, 4, 5] and "ведущий ноль" in bad[0][2]


async def test_sheets_get_both_tabs_and_bad_thresholds_reach_the_dashboard(synced):
    sync, _, book, _ = synced
    stocks, problems = book.sheets["Остатки"].values, book.sheets["Проблемы"].values
    run = db.last_run(sync.con)
    assert len(stocks) - 1 == run["sent"] + run["closed_warehouse"]
    assert len(problems) - 1 == run["total_rows"] - run["sent"] - run["closed_warehouse"]
    assert all(isinstance(r[0], str) for r in stocks[1:])  # barcodes as text
    assert {r[8] for r in stocks[1:]} >= {"Отправлено", "Закрытый склад"}  # the Ozon column
    issues = sync.con.execute("SELECT * FROM threshold_issues ORDER BY line").fetchall()
    assert [i["line"] for i in issues] == [3, 4]


def every_answer(bot) -> list:
    return [bot.answer(t) for t in ("/start", "/help", "/last", "/last wb", "/last ozon", "/orders", "/orders waiting",
                                    "/orders rejected", "/low", "кепка", "CP-01", "CP-0173", "nothing", "SH-0003")]


async def test_bot_answers_short_and_its_buttons_open_the_details(synced):
    sync, bot, _, _ = synced
    vc = sync.con.execute("SELECT vendor_code FROM catalog WHERE market = 'wb' ORDER BY vendor_code LIMIT 1").fetchone()[0]
    text, buttons = bot.answer(vc.lower())  # a bare article works like /stock
    assert text.startswith(f"<b>{vc}</b>") and "<pre>" in text and "✓" in text and bot.answer(f"/stock {vc}")[0] == text
    assert text.splitlines()[1].split() == ["<pre>Север", "WB", "Ozon"]  # both marketplaces side by side
    assert ("В панели ↗", f"https://demo/?q={vc}") in buttons
    text, buttons = bot.answer("/last")
    assert "Синхронизация" in text and "Не отправлено" in text and len(text.splitlines()) <= 6  # short first
    assert ("WB подробно", "/last wb|/last") in buttons and ("Панель ↗", "https://demo") in buttons
    detail, _ = bot.answer("/last wb")
    assert "Строк в файле" in detail and "Не отправлено" in detail and "Ответы API: " in detail
    text, buttons = bot.answer("/orders")
    assert text.startswith("📦 <b>Задания WB: 40</b>") and all(cmd.startswith("/orders ") for _, cmd in buttons[:-1])
    assert "Ozon: " in text and "кепка" in bot.answer("/start")[0] and "Как пользоваться" in bot.answer("/help")[0]


async def test_bot_finds_by_name_or_part_of_an_article(synced):
    sync, bot, _, _ = synced
    caps = sync.con.execute("SELECT count(DISTINCT vendor_code) FROM catalog WHERE market = 'wb' AND title LIKE 'Кепка%'").fetchone()[0]
    text, buttons = bot.answer("КЕПКА")  # any case, Cyrillic too
    assert text.startswith(f"Нашёл {plural(caps, 'товар', 'товара', 'товаров')} по «КЕПКА»") and caps > 8
    picks = [b for b in buttons if not b[1].startswith("http")]
    assert len(picks) == 8 and all(cmd.endswith("|КЕПКА") for _, cmd in picks) and buttons[-1][0] == "Все в панели ↗"
    assert bot.answer(picks[0][1].split("|")[0])[0].startswith(f"<b>{picks[0][0]}</b>")  # a pick opens that product
    text, buttons = bot.answer("cp-01")
    assert all(cmd.split("|")[0].startswith("CP-01") for _, cmd in buttons if not cmd.startswith("http"))
    one = sync.con.execute("SELECT vendor_code, title, barcode FROM catalog WHERE market = 'wb' LIMIT 1").fetchone()
    assert bot.answer(one["barcode"])[0].startswith(f"<b>{one['vendor_code']}</b>")  # a barcode opens its product
    words = bot.answer(f"{one['title'].split()[1]} {one['title'].split()[0]}")[0]  # every word must match, in any order
    assert one["vendor_code"] in words
    text, buttons = bot.answer("nothing")
    assert text.startswith("Не нашёл «nothing»") and ("Пример: кепка", "кепка|") in buttons


async def test_bot_times_are_moscow_and_lists_of_sizes_running_out(synced):
    sync, bot, _, _ = synced
    assert when("2026-12-10T18:00:09Z").endswith("21:00 МСК")
    started = datetime.fromisoformat(db.last_run(sync.con)["started_at"]) + timedelta(hours=3)
    assert f"Синхронизация {started:%H:%M} МСК" in bot.answer("/last")[0]
    text, buttons = bot.answer("/low")
    left = sync.con.execute("""SELECT count(*) FROM (SELECT max(sent_amount) AS s FROM rows WHERE run_id = ? AND bucket = 'sent'
                               GROUP BY warehouse, chrt_id HAVING s <= 3)""", (db.data_run(sync.con)["id"],)).fetchone()[0]
    assert text.startswith(f"📉 <b>Заканчиваются: {plural(left, 'размер', 'размера', 'размеров')}</b>")
    vc, cmd = buttons[0]
    assert cmd == f"{vc}|/low" and vc in text and buttons[-1] == ("Все в панели ↗", "https://demo/?max=3")


async def test_bot_escapes_data_and_keeps_buttons_and_tables_small(synced):
    sync, bot, _, _ = synced
    sync.con.execute("UPDATE catalog SET title = 'Кепка <b>& «x»' WHERE vendor_code IN ('CP-0173', 'CP-0122')")
    assert "Кепка &lt;b&gt;&amp; «x»" in bot.answer("CP-0173")[0] and "Кепка &lt;b&gt;&amp; «x»" in bot.answer("<b>")[0]
    assert "«&lt;i&gt;»" in bot.answer("<i>")[0]
    picks = [cmd for _, cmd in bot.answer("кепка " * 10)[1] if not cmd.startswith("http")]  # 2 bytes a letter
    assert picks and all(cmd.endswith("|") and len(cmd.encode()) <= 64 for cmd in picks)  # too long to come back to
    for text, buttons in every_answer(bot):
        assert all(len(cmd.encode()) <= 64 for _, cmd in buttons if not cmd.startswith("http")), buttons
        for block in re.findall(r"<pre>(.*?)</pre>", text, re.DOTALL):
            assert all(len(html.unescape(line)) <= 32 for line in block.split("\n")), block  # fits a phone screen


async def test_taps_edit_their_message_and_the_reply_keyboard_routes(synced):
    _, bot, _, sent = synced
    sent.clear()
    msg = {"message_id": 5, "chat": {"id": 7}, "text": "…"}
    await bot.handle({"callback_query": {"id": "q1", "data": "/last wb|/last", "message": msg}})
    tap, edit = sent
    assert tap == {"method": "answerCallbackQuery", "callback_query_id": "q1"} and edit["method"] == "editMessageText"
    assert edit["message_id"] == 5 and edit["text"] == bot.answer("/last wb")[0] and edit["parse_mode"] == "HTML"
    back = edit["reply_markup"]["inline_keyboard"][-1][-1]
    assert back == {"text": "← Назад", "callback_data": "/last|"}
    await bot.handle({"callback_query": {"id": "q2", "data": back["callback_data"], "message": msg}})
    assert sent[-1]["method"] == "editMessageText" and sent[-1]["text"] == bot.answer("/last")[0]  # one message, back and forth
    photo = {"message_id": 6, "chat": {"id": 7}, "photo": [{}], "caption": "…"}  # a caption cannot take editMessageText
    await bot.handle({"callback_query": {"id": "q3", "data": "/last ozon|/last", "message": photo}})
    assert sent[-1]["method"] == "sendMessage" and "message_id" not in sent[-1]
    await bot.handle({"callback_query": {"id": "q4", "data": "/orders", "message": msg}})  # a button without "|" posts anew
    assert sent[-1]["method"] == "sendMessage"
    await bot.handle({"message": {"chat": {"id": 7, "type": "private"}, "text": "/start"}})  # the picture and the keyboard
    start = sent[-1]
    assert start["method"] == "sendPhoto" and start["photo"] == "https://demo/static/bot-intro.png" and "кепка" in start["caption"]
    assert start["reply_markup"]["is_persistent"] and [[k["text"] for k in row] for row in start["reply_markup"]["keyboard"]] == [
        list(KEYS)[:2], list(KEYS)[2:]]
    for label, cmd in KEYS.items():  # the keyboard's texts come as plain messages and must not become a product search
        await bot.handle({"message": {"chat": {"id": 7, "type": "private"}, "text": label}})
        assert sent[-1]["text"] == bot.answer(cmd)[0] and "Не нашёл" not in sent[-1]["text"]
    await bot.handle({"message": {"chat": {"id": 7, "type": "private"}, "sticker": {}}})  # no text: the hint
    assert "Напишите название" in sent[-1]["text"] and sent[-1]["reply_markup"]["keyboard"]
    await bot.handle({"message": {"chat": {"id": 7, "type": "private"}, "text": "/ask что с остатками?"}})
    assert [m["method"] for m in sent[-2:]] == ["sendChatAction", "sendMessage"] and "разрешённых" in sent[-1]["text"]


async def test_bot_without_data_or_link_says_what_to_do(tmp_path):
    sync = Sync(Settings(tmp_path / "db.sqlite", tmp_path / "s.csv", "http://mock/wb", "http://mock/wb", "t", frozenset({"Север"}),
                         "http://mock/ozon", "c", "k", tmp_path / "codes.txt"), httpx.AsyncClient())
    sent: list[dict] = []

    async def telegram(request: httpx.Request) -> httpx.Response:
        sent.append({"method": request.url.path.rsplit("/", 1)[-1], **json.loads(request.content)})
        return httpx.Response(200, json={"ok": True, "result": []})

    bot = Bot(sync, "123:abc", {42}, "", httpx.AsyncClient(transport=httpx.MockTransport(telegram)))
    assert bot.answer("/last")[0].startswith("Данных ещё нет") and bot.answer("/low")[0].startswith("Данных ещё нет")
    assert bot.answer("/orders")[0].startswith("📦 <b>Задания WB: 0</b>\nНовых заданий нет")
    await bot.handle({"message": {"chat": {"id": 7, "type": "private"}, "text": "/start"}})  # no PUBLIC_URL: no picture
    assert sent[-1]["method"] == "sendMessage" and sent[-1]["reply_markup"]["keyboard"]
    await sync.close()


async def test_alerts_go_to_allowed_chats_only_and_once(synced, monkeypatch):
    sync, bot, _, sent = synced
    alerts = [m for m in sent if m["method"] == "sendMessage"]
    assert len(alerts) == 1 and alerts[0]["chat_id"] == 42  # one message per sync
    assert "Ниже порога: <code>TS-0001</code>" in alerts[0]["text"]  # 1000 pieces is more than any article holds
    sent.clear()
    await sync.run_once()  # nothing changed: nothing is told twice
    assert not [m for m in sent if m["method"] == "sendMessage"]
    monkeypatch.setitem(server.FAILURES, "write", (503, 1, 1))  # a red sync on WB
    await sync.run_once()
    red = [m for m in sent if m["method"] == "sendMessage"][-1]
    assert red["text"].startswith("❌ <b>WB</b>: синхронизация") and "не прошла" in red["text"]
    assert {"text": "WB подробно", "callback_data": "/last wb"} in [k for row in red["reply_markup"]["inline_keyboard"] for k in row]
    await bot.handle({"message": {"chat": {"id": 7}, "text": "/orders"}})  # anyone may read
    assert sent[-1]["chat_id"] == 7 and sent[-1]["text"].startswith("📦 <b>Задания WB")


async def test_threshold_counts_a_size_with_two_barcodes_once(synced):
    sync, bot, _, _ = synced
    run = db.data_run(sync.con)["id"]
    vc = sync.con.execute("""SELECT c.vendor_code FROM rows r JOIN catalog c ON c.market = 'wb' AND c.barcode = r.barcode
        WHERE r.run_id = ? AND r.bucket = 'sent' GROUP BY r.warehouse, r.chrt_id HAVING count(*) > 1 LIMIT 1""", (run,)).fetchone()[0]
    have = sync.con.execute("""SELECT sum(s) FROM (SELECT max(r.sent_amount) AS s FROM rows r JOIN catalog c ON c.market = 'wb'
        AND c.barcode = r.barcode WHERE r.run_id = ? AND r.bucket = 'sent' AND c.vendor_code = ? GROUP BY r.warehouse, r.chrt_id)""",
                            (run, vc)).fetchone()[0]
    sync.con.execute("INSERT INTO thresholds VALUES (?, ?)", (vc, have + 1))  # one piece more than the sizes hold
    assert f"Ниже порога: <code>{vc}</code>, осталось {n(have)} шт." in "\n".join(bot.alerts()[0])
