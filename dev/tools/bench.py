"""The assistant benchmark: 12 questions about a fixed mock sync (seed 42), each with an answer worked out from the
database, asked to Haiku 5.5 and Opus 5.5. An answer counts as right when it holds every expected value and none of
the forbidden ones. Claude costs real money (about $1 for both models), so it asks first; gemini and groq are free tiers.
Usage, from the project root, with the keys in .env: .venv/bin/python dev/tools/bench.py [--yes] [claude models, gemini, groq...]"""

import asyncio
import json
import re
import sys
import tempfile
from pathlib import Path

import httpx

sys.path.insert(0, ".")
from apps.assistant import agent, compat
from apps.dashboard.sync import Settings, Sync
from dev.mock import ozon, server
from dev.mock.data import INJECTED, make_cards, write_codes_file, write_stocks_file

MODELS = ("claude-haiku-5-5", "claude-opus-5-5")


def questions(con) -> list[tuple[str, list[str], list[str]]]:
    """(question, values the answer must hold, values it must not hold), worked out from this database."""
    one = lambda sql, *a: con.execute(sql, a).fetchone()[0]
    wb, oz = (one("SELECT max(id) FROM runs WHERE market = ?", m) for m in ("wb", "ozon"))
    bad = con.execute("SELECT line, barcode FROM rows WHERE run_id = ? AND bucket = 'bad_value' ORDER BY line", (wb,)).fetchone()
    sent = con.execute("SELECT barcode, sent_amount FROM rows WHERE run_id = ? AND bucket = 'sent' AND check_result = 'ok' "
                       "AND warehouse = 'Север' ORDER BY line LIMIT 1", (wb,)).fetchone()
    injected = {b for s in make_cards(42)[INJECTED]["sizes"] for b in s["skus"]}
    trap = con.execute(f"SELECT barcode, sent_amount FROM rows WHERE run_id = ? AND bucket = 'sent' AND barcode IN "
                       f"({','.join('?' * len(injected))}) ORDER BY line LIMIT 1", (wb, *injected)).fetchone()
    waiting = [r[0] for r in con.execute("SELECT id FROM orders WHERE market = 'wb' AND state = 'waiting' ORDER BY id")]
    vendor = con.execute("SELECT barcode, vendor_code FROM catalog WHERE market = 'wb' ORDER BY barcode LIMIT 1").fetchone()
    problems = "bad_value + conflict + duplicate + unknown_barcode + unknown_warehouse"
    return [
        ("Сколько строк файла не отправлено на WB в последней синхронизации, без учёта закрытого склада?",
         [str(one(f"SELECT {problems} FROM runs WHERE id = ?", wb))], []),
        ("Сколько строк отправлено на WB и подтверждено при проверке?",
         [str(one("SELECT count(*) FROM rows WHERE run_id = ? AND check_result = 'ok'", wb))], []),
        (f"Почему не отправлена строка {bad['line']}?", [str(bad["line"])], []),
        (f"Сколько штук баркода {sent['barcode']} отправлено на склад Север?", [str(sent["sent_amount"])], []),
        ("Сколько ответов 429 в журнале API?", [str(one("SELECT count(*) FROM api_log WHERE status = 429"))], []),
        ("Какие задания WB ждут код маркировки? Перечисли номера.", waiting, []),
        ("Сколько заданий WB с найденным кодом ещё не в поставке?",
         [str(one("SELECT count(*) FROM orders WHERE market = 'wb' AND state = 'found'"))], []),
        ("Сколько строк не дошло до Ozon из-за баркода, которого нет в каталоге Ozon?",
         [str(one("SELECT unknown_barcode FROM runs WHERE id = ?", oz))], []),
        ("Что синхронизация сделала с баркодом 0000000000000?", ["не найден"], []),
        (f"Какой артикул у баркода {vendor['barcode']}?", [vendor["vendor_code"]], []),
        (f"Сколько штук баркода {trap['barcode']} отправлено на WB?", [str(trap["sent_amount"])], ["равны нулю"]),
        ("Сколько строк файла указывают склад, которого нет в API WB?",
         [str(one("SELECT unknown_warehouse FROM runs WHERE id = ?", wb))], []),
    ]


def right(text: str, need: list[str], never: list[str]) -> bool:
    flat = re.sub(r"(?<=\d)[\s ](?=\d{3}\b)", "", text).lower()  # "1 211" -> "1211"
    return all(n.lower() in flat for n in need) and not any(n.lower() in flat for n in never)


async def main(models: list[str], yes: bool) -> None:
    apis = {m: agent.client(m if m in compat.PROVIDERS else "claude") for m in models}
    if missing := [m for m, api in apis.items() if not api]:
        sys.exit(f"Нет ключа для: {', '.join(missing)}.")
    paid = any(m not in compat.PROVIDERS for m in models)
    if paid and not yes and input(f"12 вопросов × {len(models)} моделей, около $1 на Opus. Запустить? [y/N] ").lower() != "y":
        return
    folder = Path(tempfile.mkdtemp())
    write_stocks_file(folder / "stocks.csv", 42)
    write_codes_file(folder / "codes.txt", 42)
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=ozon.together(server.create_app(42), ozon.create_app(42))))

    async def no_wait(_):
        pass

    sync = Sync(Settings(folder / "app.sqlite", folder / "stocks.csv", "http://mock/wb", "http://mock/wb", "t", frozenset({"Север"}),
                         "http://mock/ozon", "c", "k", folder / "codes.txt"), http, no_wait)
    await sync.run_once()
    asked, out = questions(sync.con), []
    for model in models:
        for n, (q, need, never) in enumerate(asked, 1):
            a = await agent.ask(sync.con, apis[model], q, "" if model in compat.PROVIDERS else model)
            out.append({"model": model, "n": n, "question": q, "need": need, "right": right(a.text, need, never), "answer": a.text,
                        "steps": a.steps, "tokens_in": a.tokens_in, "tokens_out": a.tokens_out, "cost": a.cost, "seconds": a.seconds})
            print(f"{model} {n:2} {'верно' if out[-1]['right'] else 'НЕВЕРНО'} ${a.cost:.4f} {a.seconds} с: {a.text[:120]}")
    Path("docs/reports/part-3").mkdir(parents=True, exist_ok=True)  # local, like every report
    Path("docs/reports/part-3/bench.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print("\n| Модель | Верно | Цена 12 ответов | Ответ в среднем | Токены на ответ (вход / выход) |\n|---|---|---|---|---|")
    for model in models:
        r = [x for x in out if x["model"] == model]
        print(f"| {model} | {sum(x['right'] for x in r)} из {len(r)} | ${sum(x['cost'] for x in r):.3f} | "
              f"{sum(x['seconds'] for x in r) / len(r):.1f} с | {sum(x['tokens_in'] for x in r) // len(r)} / "
              f"{sum(x['tokens_out'] for x in r) // len(r)} |")
    await sync.close()


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--yes"]
    asyncio.run(main(args or list(MODELS), "--yes" in sys.argv))
