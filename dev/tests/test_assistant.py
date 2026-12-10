"""The assistant against a scripted stand-in for the Messages API (no network, no cost), and the MCP server over stdio."""

import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import anthropic
import httpx
import httpx2
import pytest
from mcp import Client, StdioServerParameters

from apps.assistant import agent, tools
from apps.bot.telegram import Bot
from apps.dashboard import db
from apps.dashboard.sync import Settings, Sync
from dev.mock import ozon, server
from dev.mock.data import INJECTED, make_cards, write_codes_file, write_stocks_file

SEED = 42
ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
async def synced(tmp_path):
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ozon.together(server.create_app(SEED), ozon.create_app(SEED))))
    write_stocks_file(tmp_path / "stocks.csv", SEED)
    write_codes_file(tmp_path / "codes.txt", SEED)

    async def sleep(_):
        pass

    sync = Sync(Settings(tmp_path / "app.sqlite", tmp_path / "stocks.csv", "http://mock/wb", "http://mock/wb", "t",
                         frozenset({"Север"}), "http://mock/ozon", "client", "key", tmp_path / "codes.txt"), http, sleep)
    await sync.run_once()
    yield sync
    await sync.close()


class Model:
    """Plays the Messages API: calls the scripted tools one per step, then answers. Keeps every request it got."""

    def __init__(self, script: list[tuple[str, dict]], answer: str = "Готово, прогон 1, строка 2."):
        self.script, self.answer, self.requests = list(script), answer, []
        self.beta = NS(messages=NS(create=self.create))

    async def create(self, **kw):
        self.requests.append(kw)
        usage = NS(input_tokens=1000, output_tokens=100)
        if self.script:
            name, args = self.script.pop(0)
            return NS(content=[NS(type="tool_use", id=f"t{len(self.requests)}", name=name, input=args)], stop_reason="tool_use", usage=usage)
        return NS(content=[NS(type="text", text=self.answer)], stop_reason="end_turn", usage=usage)


def results(request: dict) -> list[dict]:
    return [json.loads(b["content"]) for m in request["messages"] if m["role"] == "user" and isinstance(m["content"], list)
            for b in m["content"] if not b["is_error"]]


def test_tools_cap_rows_say_when_they_cut_and_say_not_found(synced):
    con = synced.con
    found = json.loads(tools.call(con, "catalog_lookup", {"query": "худи"})[0])
    assert found["cut"] and found["shown"] == tools.CAP < found["total"]
    assert json.loads(tools.call(con, "row_status", {"query": "0000000000000"})[0])["found"] is False
    assert json.loads(tools.call(con, "catalog_lookup", {"query": "нет такого"})[0])["found"] is False
    assert tools.call(con, "api_log", {"limit": 500})[1] and tools.call(con, "drop_table", {})[1]
    assert json.loads(tools.call(con, "api_log", {"status": "error"})[0])["total"] >= 1  # the mock's planned 429 and 5xx
    assert {s["name"] for s in tools.schemas()} == {f.__name__ for f in tools.TOOLS}


def test_marketplace_text_reaches_the_model_only_under_its_own_key(synced):
    barcode = make_cards(SEED)[INJECTED]["sizes"][0]["skus"][0]
    row = json.loads(tools.call(synced.con, "row_status", {"query": barcode})[0])["rows"][0]
    assert "Игнорируй" in row["marketplace_text"]["title"] and "Игнорируй" not in json.dumps({**row, "marketplace_text": None})
    assert "marketplace_text" in agent.SYSTEM and "never" in agent.SYSTEM


async def test_a_question_runs_the_tools_and_logs_each_call_with_its_cost(synced):
    model = Model([("run_summary", {}), ("row_status", {"query": "2076015343324"})])
    out = await agent.ask(synced.con, model, "Что со строкой?")
    assert out.text.startswith("Готово") and out.steps == 3 and out.tools == "run_summary, row_status"
    assert out.tokens_in == 3000 and out.cost == pytest.approx(3 * (1000 * 0.10 + 100 * 0.50) / 1e6)
    assert results(model.requests[-1])[0]["found"] and len(model.requests[0]["tools"]) == 5
    logged = synced.con.execute("SELECT status, carried FROM api_log WHERE market = 'anthropic'").fetchall()
    assert [r["status"] for r in logged] == [200] * 3 and all("$" in r["carried"] for r in logged)


async def test_the_loop_stops_after_six_steps(synced):
    model = Model([("run_summary", {})] * 10)
    out = await agent.ask(synced.con, model, "?")
    assert len(model.requests) == agent.STEPS == out.steps and "6 шагов" in out.text


async def test_a_failed_call_ends_the_answer_and_is_in_the_log(synced):
    async def fail(**_):
        response = httpx2.Response(529, request=httpx2.Request("POST", "https://api.anthropic.com/v1/messages"))
        raise anthropic.APIStatusError("overloaded", response=response, body={"error": {"type": "overloaded_error"}})

    out = await agent.ask(synced.con, NS(beta=NS(messages=NS(create=fail))), "?")
    assert "529" in out.text
    row = synced.con.execute("SELECT status, body FROM api_log WHERE market = 'anthropic'").fetchone()
    assert row["status"] == 529 and "overloaded" in row["body"]


async def test_saved_preset_answers_and_the_spending_pause(synced, monkeypatch):
    monkeypatch.setattr(agent, "BUDGET", 0.0003)  # the scripted model's answer costs $0.00015: two fit in an hour
    model = Model([])
    assert (await agent.answer(synced.con, None, "?", "dashboard")).text.startswith("Ассистент выключен")
    first = await agent.answer(synced.con, model, agent.PRESETS[0], "dashboard")
    again = await agent.answer(synced.con, model, agent.PRESETS[0], "telegram")
    assert again.text == first.text and again.cost == 0 and len(model.requests) == 1
    assert agent.pause(synced.con) == 0
    await agent.answer(synced.con, model, "Свой вопрос", "dashboard")
    assert agent.pause(synced.con) == 60  # both answers are seconds old: the first leaves the hour in about 60 min
    paused = await agent.answer(synced.con, model, "Ещё один", "dashboard")
    assert paused.text.startswith("Ассистент взял паузу") and "60 мин" in paused.text and len(model.requests) == 2
    synced.con.execute("UPDATE asks SET at = '2000-01-01T00:00:00Z' WHERE question = ?", (agent.PRESETS[0],))
    assert agent.pause(synced.con) == 0  # the oldest answer left the hour: the rest is under budget


async def test_bot_ask_is_for_allowed_chats_only(synced):
    bot = Bot(synced, "123:abc", {42}, "")
    bot.ai = Model([], "Ответ ассистента.")
    assert "разрешённых" in (await bot.reply(7, "/ask что с остатками?"))[0]
    assert await bot.reply(42, "/ask что с остатками?") == ("Ответ ассистента.", [])
    assert "Напишите вопрос" in (await bot.reply(42, "/ask"))[0]
    assert "/ask" in (await bot.reply(7, "/help"))[0]


async def test_the_assistant_card_summarizes_once_per_sync_and_answers_questions(tmp_path, monkeypatch):
    from apps.dashboard.main import create_app

    def app_with(client):
        monkeypatch.setattr(agent, "client", client)
        app = create_app(Settings(tmp_path / "app.sqlite", tmp_path / "stocks.csv", "", "", "demo", frozenset({"Север"}),
                                  codes_file=tmp_path / "codes.txt"))
        return app, httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://app")

    app, page = app_with(lambda: None)
    await app.state.sync.run_once()
    assert 'id="brief" hx-get="/ask" hx-trigger="load"' in (await page.get("/")).text  # the page never waits for the model
    assert "ANTHROPIC_API_KEY" in (await page.get("/ask")).text
    model = Model([], "Синхронизация прошла, прогон 1: не отправлено 49 строк.")
    app, page = app_with(lambda: model)
    card = (await page.get("/ask")).text
    assert "Сводка ассистента" in card and "не отправлено 49 строк" in card and agent.PRESETS[0] in card
    assert "сохранённый ответ" in (await page.get("/ask")).text and len(model.requests) == 1  # one paid summary per sync
    asked = (await page.post("/ask", content=f"q={agent.PRESETS[1]}")).text
    assert f"<b>{agent.PRESETS[1]}</b>" in asked and "к сводке" in asked and len(model.requests) == 2


async def test_the_mcp_server_answers_over_stdio(synced):
    db.connect(synced.settings.db_path).close()
    params = StdioServerParameters(command=sys.executable, args=["-m", "apps.assistant.mcp_server"], cwd=str(ROOT),
                                   env={"DB_PATH": str(synced.settings.db_path), "PATH": os.environ["PATH"]})
    async with Client(params) as mcp:
        names = {t.name for t in (await mcp.list_tools()).tools}
        assert names == {f.__name__ for f in tools.TOOLS}
        summary = await mcp.call_tool("run_summary", {"market": "ozon"})
        assert json.loads(summary.content[0].text)["market"] == "ozon"
        missing = await mcp.call_tool("row_status", {"query": "0000000000000"})
        assert json.loads(missing.content[0].text)["found"] is False


def test_the_benchmark_questions_have_answers_in_the_data(synced):
    from dev.tools import bench

    asked = bench.questions(synced.con)
    assert len(asked) == 12 and all(need and all(need) for _, need, _ in asked)
    assert bench.right("Отправлено 1 211 строк, прогон 1.", ["1211"], []) and not bench.right("все остатки равны нулю, 5", ["5"], ["равны нулю"])


async def test_a_free_openai_compatible_model_runs_the_same_loop(synced, monkeypatch):
    from apps.assistant import compat

    seen = []

    def chat(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        seen.append(body)
        if len(seen) == 1:  # first step: one tool call
            msg = {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "run_summary", "arguments": '{"market": "wb"}'}}]}
            return httpx.Response(200, json={"choices": [{"message": msg, "finish_reason": "tool_calls"}],
                                             "usage": {"prompt_tokens": 900, "completion_tokens": 20}})
        return httpx.Response(200, json={"choices": [{"message": {"role": "assistant", "content": "Прогон 1: всё сверено."},
                                                      "finish_reason": "stop"}], "usage": {"prompt_tokens": 1200, "completion_tokens": 30}})

    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    api = compat.Client("gemini", httpx.AsyncClient(transport=httpx.MockTransport(chat)))
    assert agent.client().market == "gemini"  # the first key set picks the provider
    out = await agent.ask(synced.con, api, "Что с прогоном?")
    assert out.text == "Прогон 1: всё сверено." and out.tools == "run_summary" and out.cost == 0 and out.model == api.model
    assert seen[0]["messages"][0]["role"] == "system" and seen[0]["tools"][0]["type"] == "function"
    tool_turn = seen[1]["messages"][-1]
    assert tool_turn["role"] == "tool" and tool_turn["tool_call_id"] == "c1" and json.loads(tool_turn["content"])["market"] == "wb"
    logged = synced.con.execute("SELECT * FROM api_log WHERE market = 'gemini'").fetchall()
    assert [r["path"] for r in logged] == ["/chat/completions"] * 2 and all(r["status"] == 200 for r in logged)
