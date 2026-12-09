"""The dashboard's «Спросить» side panel: preset questions, a free question, the last answers and the hour's limit."""

import sqlite3
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from assistant import agent


def router(con: sqlite3.Connection, pages: Jinja2Templates) -> APIRouter:
    r, api = APIRouter(), agent.client()

    def panel(request: Request, said: agent.Answer | None = None, question: str = ""):
        return pages.TemplateResponse(request, "ask.html", {"on": bool(api), "presets": agent.PRESETS, "left": agent.left(con),
                                                            "hourly": agent.HOURLY, "model": agent.MODEL, "said": said,
                                                            "question": question, "recent": agent.recent(con)})

    @r.get("/ask", response_class=HTMLResponse)
    async def show(request: Request):
        return panel(request)

    @r.post("/ask", response_class=HTMLResponse)
    async def ask(request: Request):
        question = parse_qs((await request.body()).decode()).get("q", [""])[0].strip()
        return panel(request, await agent.answer(con, api, question, "dashboard") if question else None, question)

    return r
