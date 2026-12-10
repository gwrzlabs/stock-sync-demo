"""Telegram bot: short answers with buttons for the details, alerts after each sync. Uses core and the dashboard's db,
orders, sync and views modules, never its routes or templates. A button sends its command back, so a tap and a typed
command give the same answer. Updates come by long polling, or by webhook where the app runs as a function."""

import asyncio
import os
from html import escape as e

import httpx
from fastapi import APIRouter, Request

from apps.assistant import agent
from apps.dashboard import db, orders
from apps.dashboard.sync import NAMES, Sync
from apps.dashboard.views import LABELS, PROBLEMS
from core.markets.http import Api, ApiError, status_kind
from core.rules.words import number as n

ASK = "Напишите артикул или баркод, например <code>CP-0173</code>"
START = ("<b>Stock Helper</b> показывает остатки и заказы WB и Ozon из демо-панели синхронизации. Данные тестовые, "
         "новые заказы приходят каждые 30 минут.\n\nНажмите кнопку ниже или напишите артикул, например <code>CP-0173</code>.")
GUIDE = ("<b>Как пользоваться</b>\n\n<b>Остатки товара</b>\n" + ASK + "\n✓ API подтвердил · ⚠ не сошлось · ✗ не отправлено\n\n"
         "<b>/last</b>  итог последней синхронизации\nКнопки «подробно» открывают отчёт по WB и Ozon\n\n"
         "<b>/orders</b>  задания WB и коды маркировки\nКнопки открывают список заданий\n\n"
         "<b>/ask</b>  вопрос ИИ-ассистенту по данным\n<code>/ask почему не отправлены строки?</code>\n\n"
         "<i>Данные демо, с Wildberries и Ozon проект не связан</i>")
FIRST = [("Остатки CP-0173", "CP-0173"), ("Итог синхронизации", "/last"), ("Задания", "/orders"), ("Как пользоваться", "/help")]
MARK = {"ok": "✓", "mismatch": "⚠ не сошлось", "write_failed": "✗ не записано", "read_failed": "? не проверено"}
STATE = {"ready": "готово", "waiting": "ждут код", "found": "код найден", "rejected": "код отклонён", "plain": "без маркировки"}
Reply = tuple[str, list[tuple[str, str]]]  # the HTML text and its buttons: (label, command or https link)


def table(rows: list[tuple]) -> str:
    """Columns in a monospace block: numbers aligned right, text left."""
    w = [max(len(str(r[i])) for r in rows) for i in range(len(rows[0]))]
    right = [[str(c).replace(" ", "").isdigit() for c in r] for r in rows]
    return "<pre>" + "\n".join("  ".join(e(str(c)).rjust(w[i]) if right[j][i] else e(str(c)).ljust(w[i]) for i, c in enumerate(r)).rstrip()
                               for j, r in enumerate(rows)) + "</pre>"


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

    # --- answers: HTML from the database, no network ---

    def answer(self, text: str) -> Reply:
        cmd, _, arg = text.strip().partition(" ")
        cmd, arg = cmd.split("@")[0].lower(), arg.strip()
        if not cmd.startswith("/") or cmd == "/stock":  # a bare article or barcode is the most common message
            return self.stock(arg if cmd == "/stock" else text.strip())
        if cmd == "/last":
            return self.detail(arg) if arg in NAMES else self.last()
        if cmd == "/start":
            return START, FIRST
        return self.orders(arg) if cmd == "/orders" else (GUIDE, FIRST[:3] + ([("Панель ↗", self.link)] if self.link else []))

    def stock(self, query: str) -> Reply:
        run = db.data_run(self.con, "wb")
        rows = self.con.execute("""SELECT r.warehouse, c.size, c.vendor_code, c.title, r.bucket, r.check_result, r.sent_amount,
            sum(CAST(r.amount_text AS INTEGER)) AS file FROM rows r LEFT JOIN catalog c ON c.market = 'wb' AND c.barcode = r.barcode
            WHERE r.run_id = ? AND (r.barcode = ?2 OR lower(c.vendor_code) = lower(?2)) GROUP BY r.warehouse,
            coalesce(r.chrt_id, r.barcode), r.bucket ORDER BY r.warehouse, c.size LIMIT 30""", (run["id"] if run else 0, query)).fetchall()
        if not query or not rows:
            return (f"Не нашёл <code>{e(query)}</code> в последней синхронизации. {ASK}" if query else ASK), []
        many, sent = len({r["warehouse"] for r in rows}) > 1, [r["bucket"] == "sent" for r in rows]
        lines = [([r["warehouse"]] if many else []) + [r["size"] or "—", r["sent_amount"] if s else "—", MARK.get(r["check_result"], "")
                 if s else f"✗ {LABELS.get(r['bucket'], '').lower()}", f"файл {r['file']}" if s and r["file"] != r["sent_amount"] else ""]
                 for r, s in zip(rows, sent, strict=True)]
        return (f"<b>{e(rows[0]['vendor_code'] or query)}</b> {e(rows[0]['title'] or '')}" + ("" if many else f" · {e(rows[0]['warehouse'])}")
                + "\n" + table(lines) + ("<i>файл: столько было в файле, остальное ушло на заказы</i>" if any(x[-1] for x in lines) else "")), []

    def runs(self) -> dict:
        return {m: run for m in self.sync.settings.markets if (run := db.last_run(self.con, m))}

    def last(self) -> Reply:
        if not (runs := self.runs()):
            return "Синхронизаций ещё не было", []
        first, bad = next(iter(runs.values())), any(r["status"] in ("red", "error") for r in runs.values())
        icon = "❌" if bad else "⏳" if first["status"] == "running" else "⚠️" if any(r["mismatches"] for r in runs.values()) else "✅"
        rows = [("", "ушло", "нет", "⚠")] + [(NAMES[m], n(r["sent"] or 0), n((r["total_rows"] or 0) - (r["sent"] or 0)
                                                - (r["closed_warehouse"] or 0)), r["mismatches"] or 0) for m, r in runs.items()]
        return (f"{icon} <b>Синхронизация {first['started_at'][11:16]} UTC</b>\n{table(rows)}<i>нет: не отправлено, ⚠: не сошлось с API</i>",
                [(f"{NAMES[m]} подробно", f"/last {m}") for m in runs] + ([("Панель ↗", self.link)] if self.link else []))

    def detail(self, m: str) -> Reply:
        if not (run := self.runs().get(m)) or run["total_rows"] is None:
            return f"{NAMES[m]}: {e(run['error'] or 'строки не разобраны') if run else 'синхронизаций ещё не было'}", []
        why = self.con.execute(f"SELECT bucket, count(*) FROM rows WHERE run_id = ? AND bucket IN ({','.join('?' * len(PROBLEMS))}) "
                               "GROUP BY bucket ORDER BY 2 DESC", (run["id"], *PROBLEMS)).fetchall()
        rows = [("Строк в файле", n(run["total_rows"])), ("Отправлено", n(run["sent"])), ("  не сошлось с API", run["mismatches"]),
                ("Закрытый склад", n(run["closed_warehouse"])), ("Не отправлено", n(sum(c for _, c in why)))]
        api = " ".join(f"{s['status'] or '—'}×{s['n']}" for s in db.status_counts(self.con, run["id"]))
        return (f"<b>{NAMES[m]}</b> · {run['started_at'][11:16]} UTC\n" + table(rows + [(f"  {LABELS[b].lower()}", c) for b, c in why])
                + f"API {api}" + (f"\n{e(run['error'])}" if run["error"] else ""),
                [("Строки в панели ↗", f"{self.link}/?{'m=ozon&' if m == 'ozon' else ''}view=problems")] if self.link and why else [])

    def orders(self, state: str = "") -> Reply:
        if state in STATE:
            got = orders.listing(self.con, "wb", state)
            return (f"<b>Задания WB · {STATE[state]}: {len(got)}</b>\n" + table([(o["id"], o["vendor_code"] or o["barcode"], o["warehouse"])
                                                                         for o in got[:15]]) + ("…" if len(got) > 15 else "") if got else "Таких заданий нет"), []
        c = orders.counts(self.con)
        return (f"<b>Задания WB: {c.get('all_wb', 0)}</b>\n" + table([(v, c[k]) for k, v in STATE.items() if c.get(k)] or [("нет", "")])
                + f"Ozon: {c.get('all_ozon', 0)}", [(f"{STATE[s].capitalize()} {c[s]}", f"/orders {s}") for s in ("waiting", "rejected") if c.get(s)])

    def alerts(self) -> list[str]:
        """What the allowed chats hear after a sync: a failed run, an unexpected API answer, stock under its threshold."""
        out = []
        for m, run in self.runs().items():
            if run["status"] in ("red", "error"):
                out.append(f"❌ {NAMES[m]} {run['started_at'][11:16]} UTC: синхронизация не прошла. {e(run['error'] or '')}".strip())
            if odd := [s for s in db.status_counts(self.con, run["id"]) if status_kind(s["status"]) == "unexpected"]:
                out.append(f"⚠️ {NAMES[m]}: неожиданные ответы API " + " ".join(f"{s['status'] or '—'}×{s['n']}" for s in odd))
        if run := db.data_run(self.con, "wb"):
            for key, low, have in self.con.execute("""SELECT t.key, t.min, coalesce(sum(s.sent), 0) FROM thresholds t
                    LEFT JOIN (SELECT DISTINCT r.warehouse, r.chrt_id, r.sent_amount AS sent, r.barcode, c.vendor_code FROM rows r
                    LEFT JOIN catalog c ON c.market = 'wb' AND c.barcode = r.barcode WHERE r.run_id = ? AND r.bucket = 'sent') s
                    ON s.barcode = t.key OR s.vendor_code = t.key GROUP BY t.key HAVING coalesce(sum(s.sent), 0) < t.min""", (run["id"],)):
                out.append(f"📉 Ниже порога: <code>{e(key)}</code> · {have} шт. при пороге {low}")
        return out

    # --- Telegram ---

    async def call(self, method: str, payload: dict) -> dict:
        """A Bot API call through the shared client: logged in api_log (as market telegram), 429 and 5xx retried."""
        try:
            return await self.api.json("POST", f"/{method}", payload)
        except ApiError:  # the failed call is in api_log
            return {}

    async def send(self, chat: int, text: str, buttons: list[tuple[str, str]] = (), photo: str = "") -> None:
        """A message, or a picture with the text as its caption. Buttons go two to a row."""
        keys = [{"text": t, "url": c} if c.startswith("http") else {"text": t, "callback_data": c} for t, c in buttons]
        body = {"chat_id": chat, "parse_mode": "HTML", **({"reply_markup": {"inline_keyboard": [keys[i:i + 2] for i in range(0, len(keys), 2)]}}
                                                         if keys else {})}
        await self.call(*(("sendPhoto", body | {"photo": photo, "caption": text}) if photo else
                          ("sendMessage", body | {"text": text, "link_preview_options": {"is_disabled": True}})))

    async def handle(self, update: dict) -> None:
        if tap := update.get("callback_query"):  # a button: answer the tap, then run its command
            await self.call("answerCallbackQuery", {"callback_query_id": tap["id"]})
        msg = (tap or {}).get("message") or update.get("message") or {}
        chat, text = msg.get("chat", {}).get("id"), (tap or {}).get("data") or msg.get("text") or ""
        if text and chat is not None:  # /start greets newcomers with the picture from the dashboard's static files
            intro = f"{self.link}/static/bot-intro.png" if self.link and text.split()[0].split("@")[0] == "/start" else ""
            await self.send(chat, *await self.reply(chat, text), photo=intro)

    async def reply(self, chat: int, text: str) -> Reply:
        cmd, _, question = text.strip().partition(" ")
        if cmd.split("@")[0].lower() == "/ask":
            return e(await agent.from_chat(self.con, self.ai, chat in self.chats, question)), []
        return self.answer(text)

    async def after_sync(self) -> None:
        for text in self.alerts():
            for chat in self.chats:
                await self.send(chat, text)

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
