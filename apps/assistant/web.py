"""The dashboard's assistant card above the table: the last sync's summary, or the answer to a question asked in it.
The page loads the card with GET /ask after it renders, so a model call never holds up the table."""

import sqlite3
from urllib.parse import parse_qs

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from apps.assistant import agent


def router(con: sqlite3.Connection, pages: Jinja2Templates) -> APIRouter:
    r, api = APIRouter(), agent.client()

    async def card(request: Request, question: str = ""):
        said = await agent.answer(con, api, question or agent.BRIEF, "dashboard") if api else None
        return pages.TemplateResponse(request, "ask.html", {"on": bool(api), "presets": agent.PRESETS, "said": said, "question": question})

    @r.get("/ask", response_class=HTMLResponse)
    async def summary(request: Request):
        return await card(request)

    @r.post("/ask", response_class=HTMLResponse)
    async def ask(request: Request):
        return await card(request, parse_qs((await request.body()).decode()).get("q", [""])[0].strip())

    return r
