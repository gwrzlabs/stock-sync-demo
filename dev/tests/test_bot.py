"""Part 2: the Telegram bot's answers and alerts, the Sheets export and the «Пороги» import, with fakes for both services."""

import json

import httpx
import pytest

from apps.bot.sheets import Sheets
from apps.bot.telegram import Bot
from apps.dashboard import db
from apps.dashboard.sync import Settings, Sync
from core.rules.stock import thresholds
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


async def test_bot_answers_short_and_its_buttons_open_the_details(synced):
    sync, bot, _, sent = synced
    vc = sync.con.execute("SELECT vendor_code FROM catalog WHERE market = 'wb' ORDER BY vendor_code LIMIT 1").fetchone()[0]
    text, buttons = bot.answer(vc.lower())  # a bare article works like /stock
    assert text.startswith(f"<b>{vc}</b>") and "<pre>" in text and ("✓" in text or "✗" in text) and bot.answer(f"/stock {vc}")[0] == text
    assert "Не нашёл" in bot.answer("/stock nothing")[0]
    text, buttons = bot.answer("/last")
    assert "Синхронизация" in text and "WB" in text and "Ozon" in text and len(text.splitlines()) <= 6  # short first
    assert ("WB подробно", "/last wb") in buttons and ("Панель ↗", "https://demo") in buttons
    detail, _ = bot.answer("/last wb")
    assert "Строк в файле" in detail and "Не отправлено" in detail and "API " in detail
    text, buttons = bot.answer("/orders")
    assert text.startswith("<b>Задания WB: 40</b>") and all(cmd.startswith("/orders ") for _, cmd in buttons)
    assert "CP-0173" in bot.answer("/start")[0]
    sent.clear()  # a tap on a button runs its command
    await bot.handle({"callback_query": {"id": "q1", "data": "/last wb", "message": {"chat": {"id": 7}}}})
    assert [m["method"] for m in sent] == ["answerCallbackQuery", "sendMessage"] and sent[-1]["text"] == detail
    assert sent[-1]["parse_mode"] == "HTML"
    await bot.handle({"message": {"chat": {"id": 7}, "text": "/start"}})  # newcomers get the picture and first buttons
    assert sent[-1]["method"] == "sendPhoto" and sent[-1]["photo"] == "https://demo/static/bot-intro.png"
    assert "CP-0173" in sent[-1]["caption"] and len(sent[-1]["reply_markup"]["inline_keyboard"]) == 2
    assert "Как пользоваться" in bot.answer("/help")[0]


async def test_alerts_go_to_allowed_chats_only(synced, monkeypatch):
    sync, bot, _, sent = synced
    alerts = [m for m in sent if m["method"] == "sendMessage"]
    assert alerts and {m["chat_id"] for m in alerts} == {42}
    assert any("Ниже порога: <code>TS-0001</code>" in m["text"] for m in alerts)  # 1000 pieces is more than any article holds
    sent.clear()
    monkeypatch.setitem(server.FAILURES, "write", (503, 1, 1))  # a red sync on WB
    await sync.run_once()
    assert any(m["text"].startswith("❌ WB") and "не прошла" in m["text"] for m in sent)
    await bot.handle({"message": {"chat": {"id": 7}, "text": "/orders"}})  # anyone may read
    assert sent[-1]["chat_id"] == 7 and sent[-1]["text"].startswith("<b>Задания WB")
