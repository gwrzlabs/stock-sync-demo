"""Telegram bot: /stock, /last, /orders and alerts after each sync. Uses core, apps/dashboard/db.py, apps/dashboard/orders.py and apps/dashboard/sync.py,
never the dashboard's routes or templates. Updates come by long polling, or by webhook where the app runs as a function."""

import asyncio
import os

import httpx
from fastapi import APIRouter, Request

from apps.assistant import agent
from apps.dashboard import db, orders
from apps.dashboard.sync import NAMES, Sync
from core.markets.http import Api, ApiError, status_kind
from core.rules.words import number as n

HELP = ("Команды:\n/stock артикул или баркод: остатки по складам из последней синхронизации\n"
        "/last: итог последней синхронизации\n/orders: задания WB и коды маркировки\n"
        "/ask вопрос: ответ ИИ-ассистента по данным (только в разрешённых чатах)")
CHECK = {"ok": "подтверждено", "mismatch": "не сошлось", "write_failed": "не записано", "read_failed": "не проверено"}


class Bot:
    def __init__(self, sync: Sync, token: str, chats: set[int], link: str, http: httpx.AsyncClient | None = None):
        self.sync, self.con, self.chats, self.link, self.ai = sync, sync.con, chats, link, agent.client()
        self.api = Api(http or httpx.AsyncClient(timeout=40), f"https://api.telegram.org/bot{token}", {},
                       lambda call: db.log_call(sync.con, "telegram", None, call))

    @classmethod
    def from_env(cls, sync: Sync) -> "Bot | None":
        token = os.environ.get("TELEGRAM_TOKEN", "")
        chats = {int(c) for c in os.environ.get("TELEGRAM_CHATS", "").replace(" ", "").split(",") if c.lstrip("-").isdigit()}
        return cls(sync, token, chats, os.environ.get("PUBLIC_URL", "")) if token else None

    # --- answers: plain text from the database, no network ---

    def answer(self, text: str) -> str:
        cmd, _, arg = text.strip().partition(" ")
        cmd = cmd.split("@")[0].lower()
        if cmd == "/stock":
            return self.stock(arg.strip()) if arg.strip() else "Напишите артикул или баркод: /stock TS-0001"
        if cmd == "/last":
            return self.last()
        if cmd == "/orders":
            return self.orders()
        return HELP

    def stock(self, query: str) -> str:
        run = db.data_run(self.con, "wb")
        rows = self.con.execute("""SELECT r.*, c.vendor_code, c.title, c.size FROM rows r LEFT JOIN catalog c ON c.market = 'wb'
            AND c.barcode = r.barcode WHERE r.run_id = ? AND (r.barcode = ?2 OR lower(c.vendor_code) = lower(?2))
            ORDER BY c.size, r.warehouse, r.line LIMIT 30""", (run["id"] if run else 0, query)).fetchall()
        if not rows:
            return f"«{query}» нет в последней синхронизации. Проверьте артикул или баркод." if run else "Синхронизаций ещё не было."
        return "\n".join([f"{rows[0]['vendor_code'] or query} {rows[0]['title'] or ''}".strip()] + [
            f"{r['size'] or r['barcode']}, {r['warehouse']}: в файле {r['amount_text'] or 'пусто'}, " + (
                f"отправлено {r['sent_amount']}, {CHECK.get(r['check_result'], 'нет данных')}" if r["bucket"] == "sent"
                else f"не отправлено: {r['reason']}") for r in rows])

    def last(self) -> str:
        out = []
        for m in self.sync.settings.markets:
            run = db.last_run(self.con, m)
            if not run:
                return "Синхронизаций ещё не было."
            state = {"ok": "сверено", "error": "с ошибкой", "red": "баланс не сошёлся", "running": "идёт"}[run["status"]]
            text = f"{NAMES[m]}: синхронизация {run['started_at'][11:16]} UTC, {state}."
            if run["total_rows"] is not None and run["sent"] is not None:
                text += (f" Строк в файле {n(run['total_rows'])}: отправлено {n(run['sent'])}, закрытый склад "
                         f"{n(run['closed_warehouse'])}, не отправлено {n(run['total_rows'] - run['sent'] - run['closed_warehouse'])}.")
                text += f" Не подтверждено API: {run['mismatches']}." if run["mismatches"] else ""
            text += f" {run['error']}." if run["error"] else ""
            out.append(text + " API: " + ", ".join(f"{s['status'] or 'нет ответа'} ×{s['n']}" for s in db.status_counts(self.con, run["id"])))
        return "\n\n".join(out) + (f"\n\nПанель: {self.link}" if self.link else "")

    def orders(self) -> str:
        c = orders.counts(self.con)
        return (f"Заданий WB: {c.get('all_wb', 0)}. Готово {c.get('ready', 0)}, ждут код {c.get('waiting', 0)}, "
                f"код найден {c.get('found', 0)}, код отклонён {c.get('rejected', 0)}, без маркировки {c.get('plain', 0)}."
                + (f"\nЗаказов Ozon: {c['all_ozon']}." if c.get("all_ozon") else ""))

    def alerts(self) -> list[str]:
        """What the allowed chats hear after a sync: a failed run, an unexpected API answer, stock under its threshold."""
        out = []
        for m in self.sync.settings.markets:
            run = db.last_run(self.con, m)
            if run and run["status"] in ("red", "error"):
                out.append(f"{NAMES[m]}: синхронизация {run['started_at'][11:16]} UTC не прошла. {run['error'] or ''}".strip())
            odd = [s for s in db.status_counts(self.con, run["id"]) if status_kind(s["status"]) == "unexpected"] if run else []
            if odd:
                out.append(f"{NAMES[m]}: неожиданные ответы API: " + ", ".join(f"{s['status'] or 'нет ответа'} ×{s['n']}" for s in odd))
        run = db.data_run(self.con, "wb")
        if run:
            for key, low, have in self.con.execute("""SELECT t.key, t.min, coalesce(sum(s.sent), 0) FROM thresholds t
                    LEFT JOIN (SELECT DISTINCT r.warehouse, r.chrt_id, r.sent_amount AS sent, r.barcode, c.vendor_code FROM rows r
                    LEFT JOIN catalog c ON c.market = 'wb' AND c.barcode = r.barcode WHERE r.run_id = ? AND r.bucket = 'sent') s
                    ON s.barcode = t.key OR s.vendor_code = t.key GROUP BY t.key HAVING coalesce(sum(s.sent), 0) < t.min""", (run["id"],)):
                out.append(f"Остаток ниже порога: {key}, {have} шт. при пороге {low}.")
        return out

    # --- Telegram ---

    async def call(self, method: str, payload: dict) -> dict:
        """A Bot API call through the shared client: logged in api_log (as market telegram), 429 and 5xx retried."""
        try:
            return await self.api.json("POST", f"/{method}", payload)
        except ApiError:  # the failed call is in api_log
            return {}

    async def handle(self, update: dict) -> None:
        msg = update.get("message") or {}
        chat, text = msg.get("chat", {}).get("id"), msg.get("text") or ""
        if text and chat is not None:
            await self.call("sendMessage", {"chat_id": chat, "text": await self.reply(chat, text)})

    async def reply(self, chat: int, text: str) -> str:
        cmd, _, question = text.strip().partition(" ")
        if cmd.split("@")[0].lower() == "/ask":
            return await agent.from_chat(self.con, self.ai, chat in self.chats, question)
        return self.answer(text)

    async def after_sync(self) -> None:
        for text in self.alerts():
            for chat in self.chats:
                await self.call("sendMessage", {"chat_id": chat, "text": text})

    async def poll(self) -> None:
        offset = 0
        while True:
            got = await self.call("getUpdates", {"offset": offset, "timeout": 30})
            for update in got.get("result", []):
                offset = update["update_id"] + 1
                await self.handle(update)
            if not got:
                await asyncio.sleep(5)

    def router(self, secret: str) -> APIRouter:
        """POST /tg/<secret>, for setWebhook. Telegram sends the secret back in a header, which is checked too."""
        router = APIRouter()

        @router.post(f"/tg/{secret}")
        async def webhook(request: Request):
            if request.headers.get("X-Telegram-Bot-Api-Secret-Token") != secret:
                return {"ok": False}
            if not db.last_run(self.con):  # a fresh serverless instance: sync once so the answers have data
                await self.sync.run_once()
            await self.handle(await request.json())
            return {"ok": True}

        return router
