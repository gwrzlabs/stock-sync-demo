"""Telegram transport for apps/bot/answers.py: a tap sends its button's command back, so typed and tapped commands share
one path, and a "cmd|back" tap edits its own message. Updates come by long polling, or by webhook on a serverless host."""

import asyncio
import os
from html import escape as e

import httpx
from fastapi import APIRouter, Request

from apps.assistant import agent
from apps.bot.answers import KEYS, Answers, Reply
from apps.dashboard import db
from apps.dashboard.sync import Sync
from core.markets.http import Api, ApiError

KEYBOARD = {"keyboard": [[{"text": k} for k in list(KEYS)[i:i + 2]] for i in (0, 2)], "resize_keyboard": True,
            "is_persistent": True, "input_field_placeholder": "Название, артикул или баркод"}


class Bot(Answers):
    def __init__(self, sync: Sync, token: str, chats: set[int], link: str, http: httpx.AsyncClient | None = None):
        self.sync, self.con, self.chats, self.link, self.ai = sync, sync.con, chats, link.rstrip("/"), agent.client()
        self.markets, self.alerted = sync.settings.markets, set()
        self.api = Api(http or httpx.AsyncClient(timeout=40), f"https://api.telegram.org/bot{token}", {},
                       lambda call: db.log_call(sync.con, "telegram", None, call))

    @classmethod
    def from_env(cls, sync: Sync) -> "Bot | None":
        token = os.environ.get("TELEGRAM_TOKEN", "")
        chats = {int(c) for c in os.environ.get("TELEGRAM_CHATS", "").replace(" ", "").split(",") if c.lstrip("-").isdigit()}
        return cls(sync, token, chats, os.environ.get("PUBLIC_URL", "")) if token else None

    async def call(self, method: str, payload: dict) -> dict:
        """A Bot API call through the shared client: logged in api_log (as market telegram), 429 and 5xx retried."""
        try:
            return await self.api.json("POST", f"/{method}", payload)
        except ApiError:  # the failed call is in api_log
            return {}

    async def send(self, chat: int, text: str, buttons: list[tuple[str, str]] = (), photo: str = "", edit: int = 0) -> None:
        """A message, a picture with the text as its caption, or an edit of message `edit` (never a picture's: a caption needs
        another method). Buttons go two to a row; a new message without them carries the reply keyboard, which then stays."""
        keys = [{"text": t, "url": c} if c.startswith("http") else {"text": t, "callback_data": c} for t, c in buttons]
        markup = {"inline_keyboard": [keys[i:i + 2] for i in range(0, len(keys), 2)]} if keys else None if edit else KEYBOARD
        body = {"chat_id": chat, "parse_mode": "HTML"} | ({"reply_markup": markup} if markup else {})
        page = {"text": text, "link_preview_options": {"is_disabled": True}}
        await self.call(*(("sendPhoto", body | {"photo": photo, "caption": text}) if photo else ("sendMessage", body | page)
                          if not edit else ("editMessageText", body | page | {"message_id": edit})))

    async def handle(self, update: dict) -> None:
        tap = update.get("callback_query") or {}
        msg = tap.get("message") or update.get("message") or {}
        chat, text = msg.get("chat", {}).get("id"), tap.get("data") or msg.get("text") or ""
        if tap:  # stops the button's spinner at once
            await self.call("answerCallbackQuery", {"callback_query_id": tap["id"]})
        if chat is None or not (text or msg.get("chat", {}).get("type") == "private"):
            return
        cmd, edit, back = text.partition("|") if tap else (text or "/stock", "", "")  # a sticker or photo gets the hint
        first = (cmd.split() or [""])[0].split("@")[0].lower()
        if first == "/ask":  # the assistant takes seconds
            await self.call("sendChatAction", {"chat_id": chat, "action": "typing"})
        html, buttons = await self.reply(chat, cmd)
        buttons = buttons + [("← Назад", f"{back}|")] * bool(back)
        intro = f"{self.link}/static/bot-intro.png" if self.link and first == "/start" else ""
        await self.send(chat, html, buttons, photo=intro, edit=msg.get("message_id", 0) if edit and "photo" not in msg else 0)

    async def reply(self, chat: int, text: str) -> Reply:
        cmd, _, question = text.strip().partition(" ")
        if cmd.split("@")[0].lower() == "/ask":
            return e(await agent.from_chat(self.con, self.ai, chat in self.chats, question)), []
        return self.answer(text)

    async def after_sync(self) -> None:
        """One message per sync with the alert lines that are new since the last one, so a lasting problem is told once."""
        lines, buttons = self.alerts()
        new, self.alerted = [line for line in lines if line not in self.alerted], set(lines)
        for chat in self.chats if new else ():
            await self.send(chat, "\n".join(new[:15]) + (f"\nи ещё {len(new) - 15}" if len(new) > 15 else ""), buttons + self.panel(""))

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
