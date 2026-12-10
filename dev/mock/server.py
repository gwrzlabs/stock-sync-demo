"""Mock of the WB methods the service uses: stocks, catalog, FBS orders, supplies and marking codes. Same request and response shapes as the sandbox logs.

Failures come from per-route call counters, not from the clock, so a run after reset always
sees the same sequence. See FAILURES.
"""

import time
import uuid
from collections import Counter
from datetime import UTC, datetime, timedelta

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response

from dev.mock import live
from dev.mock.data import WAREHOUSES, lost_chrt_ids, make_cards, make_orders, rejected_code

MAX_STOCKS = 1000
RETRY_SECONDS = 1
# route -> call numbers (counted from 1 since reset) that fail, repeating with the period
FAILURES = {
    "cards": (500, 2, 5),   # every 5th catalog page call starting at the 2nd
    "read": (503, 1, 4),    # every 4th stock read starting at the 1st
    "write": (429, 2, 3),   # every 3rd stock write starting at the 2nd
}
TITLES = {400: "Bad Request", 401: "Unauthorized", 404: "Not Found", 405: "Method Not Allowed", 409: "Conflict",
          429: "Too Many Requests", 500: "Internal Server Error", 503: "Service Unavailable"}


def created(start: datetime, i: int) -> str:
    """Orders come in one a second after a reset, so they are newer than a stocks file written at start."""
    return (start + timedelta(seconds=i + 1)).strftime("%Y-%m-%dT%H:%M:%SZ")


class State:
    def __init__(self, seed: int, live: bool = False):
        self.seed, self.live = seed, live
        self.reset()

    def reset(self) -> None:
        self.cards = make_cards(self.seed)
        self.chrt_ids = {s["chrtID"] for c in self.cards for s in c["sizes"]}
        self.lost = lost_chrt_ids(self.cards)
        self.stocks: dict[int, dict[int, int]] = {w["id"]: {} for w in WAREHOUSES}
        self.calls: Counter[str] = Counter()
        self.writes: Counter[int] = Counter()
        start = datetime.now(UTC)
        self.orders = {} if self.live else {o["id"]: o | {"createdAt": created(start, i)}
                                            for i, o in enumerate(make_orders(self.cards, self.seed))}
        self.supplies: dict[str, list[int]] = {}
        self.codes: dict[int, list[str]] = {}
        self.rejected = rejected_code(self.seed)

    def new(self) -> list[dict]:
        """Orders not in a supply. Live: the clock's orders of the last 24 hours (dev/mock/live.py)."""
        if self.live:
            self.orders |= {o["id"]: o for o in live.wb_orders(self.cards, self.seed, time.time()) if o["id"] not in self.orders}
            self.orders = {k: o for k, o in self.orders.items() if o["createdAt"] >= live.iso(time.time() - live.KEEP)}
        taken = {o for ids in self.supplies.values() for o in ids}
        return [o for oid, o in self.orders.items() if oid not in taken]

    def refuses(self, code: str) -> bool:
        return live.refused(code) if self.live else code == self.rejected

    def planned_failure(self, route: str) -> int | None:
        self.calls[route] += 1
        status, first, period = FAILURES[route]
        n = self.calls[route]
        return status if n >= first and (n - first) % period == 0 else None


def problem(status: int, detail: str, headers: dict | None = None) -> JSONResponse:
    body = {"title": TITLES[status], "detail": detail, "code": "", "requestId": uuid.uuid4().hex,
            "origin": "mock", "status": status, "statusText": TITLES[status],
            "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
    return JSONResponse(body, status, headers=headers, media_type="application/problem+json")


def failure(status: int) -> JSONResponse:
    if status == 429:
        # The WB sandbox sends X-Ratelimit-*; the spec asks for Retry-After. The mock sends both.
        retry = str(RETRY_SECONDS)
        return problem(429, "limited by mock", {"X-Ratelimit-Retry": retry, "X-Ratelimit-Limit": "1",
                                                "X-Ratelimit-Reset": retry, "Retry-After": retry})
    return problem(status, "planned mock failure")


def create_app(seed: int = 42, token: str = "", photo_base: str = "/wb", live: bool = False) -> FastAPI:
    """token: when set, API calls must send exactly it, so the public demo's mock is not writable by others.
    photo_base: photo URLs are relative to the dashboard's host, where the mock is mounted."""
    app = FastAPI(title="WB mock", docs_url=None, redoc_url=None, openapi_url=None)
    state = State(seed, live)
    app.state.mock = state

    @app.middleware("http")
    async def auth(request: Request, call_next):
        path = request.url.path.removeprefix(request.scope.get("root_path", ""))
        sent = request.headers.get("Authorization")
        if not path.startswith("/mock/photo/") and (not sent or (token and sent != token)):
            return problem(401, "token is missing or wrong")
        return await call_next(request)

    @app.get("/api/v3/warehouses")
    async def warehouses():
        return WAREHOUSES

    @app.post("/content/v2/get/cards/list")
    async def cards_list(request: Request):
        if status := state.planned_failure("cards"):
            return failure(status)
        cursor = ((await request.json()).get("settings") or {}).get("cursor") or {}
        limit = min(int(cursor.get("limit", 100)), 100)
        after = (cursor.get("updatedAt", ""), cursor.get("nmID", 0))
        page = [c for c in state.cards if (c["updatedAt"], c["nmID"]) > after][:limit]
        cards = [{**c, "photos": [{"big": f"{photo_base}/mock/photo/{c['nmID']}.svg",
                                   "c246x328": f"{photo_base}/mock/photo/{c['nmID']}.svg"}]} for c in page]
        last = page[-1] if page else {"updatedAt": after[0], "nmID": after[1]}
        return {"cards": cards, "cursor": {"updatedAt": last["updatedAt"], "nmID": last["nmID"],
                                           "total": len(page)}}

    @app.put("/api/v3/stocks/{warehouse_id}")
    async def write_stocks(warehouse_id: int, request: Request):
        if warehouse_id not in state.stocks:
            return problem(404, "warehouse not found")
        if status := state.planned_failure("write"):
            return failure(status)
        items = (await request.json()).get("stocks") or []
        if not items or len(items) > MAX_STOCKS:
            return problem(400, f"stocks must have 1 to {MAX_STOCKS} items, got {len(items)}")
        unknown = [i.get("chrtId") for i in items if i.get("chrtId") not in state.chrt_ids]
        if unknown or any(not isinstance(i.get("amount"), int) or i["amount"] < 0 for i in items):
            return problem(400, f"bad items, unknown chrtIds: {unknown[:5]}")
        state.writes[warehouse_id] += 1
        for item in items:
            if item["chrtId"] not in state.lost:
                state.stocks[warehouse_id][item["chrtId"]] = item["amount"]
        return Response(status_code=204)

    @app.post("/api/v3/stocks/{warehouse_id}")
    async def read_stocks(warehouse_id: int, request: Request):
        if warehouse_id not in state.stocks:
            return problem(404, "warehouse not found")
        if status := state.planned_failure("read"):
            return failure(status)
        wanted = (await request.json()).get("chrtIds") or []
        if len(wanted) > MAX_STOCKS:
            return problem(400, f"chrtIds must have at most {MAX_STOCKS} items")
        stored = state.stocks[warehouse_id]
        return {"stocks": [{"chrtId": c, "amount": stored[c]} for c in wanted if c in stored]}

    @app.get("/api/v3/orders/new")
    async def new_orders():
        return {"orders": state.new()}

    @app.post("/api/v3/supplies", status_code=201)
    async def create_supply(request: Request):
        name = (await request.json()).get("name") or ""
        if not name:
            return problem(400, "name is required")
        supply_id = f"WB-GI-{1_000_000 + len(state.supplies) + 1}"
        state.supplies[supply_id] = []
        return {"id": supply_id}

    @app.get("/api/v3/supplies")
    async def list_supplies():
        return problem(405, "method is not allowed in the sandbox")  # as in the WB sandbox: the service keeps the ID itself

    @app.patch("/api/v3/supplies/{supply_id}/orders/{order_id}")
    async def add_to_supply(supply_id: str, order_id: int):
        if supply_id not in state.supplies or order_id not in state.orders:
            return problem(404, "supply or order not found")
        if order_id not in state.supplies[supply_id]:
            state.supplies[supply_id].append(order_id)
        return Response(status_code=204)

    @app.put("/api/v3/orders/{order_id}/meta/sgtin")
    async def attach_code(order_id: int, request: Request):
        if order_id not in state.orders:
            return problem(404, "order not found")
        if not any(order_id in ids for ids in state.supplies.values()):
            return problem(409, "order is not in a supply")
        codes = (await request.json()).get("sgtins") or []
        if not codes or any(state.refuses(c) for c in codes):
            return problem(400, "code is withdrawn from circulation" if codes else "sgtins is required")
        state.codes.setdefault(order_id, []).extend(c for c in codes if c not in state.codes.get(order_id, []))
        return Response(status_code=204)

    @app.get("/api/v3/orders/{order_id}/meta")
    async def order_meta(order_id: int):
        if order_id not in state.orders:
            return problem(404, "order not found")
        return {"meta": {"imei": "", "uin": "", "gtin": "", "sgtin": state.codes.get(order_id, [])}}

    @app.post("/mock/reset")
    async def reset():
        state.reset()
        return {"ok": True}

    @app.get("/mock/journal")
    async def journal():
        """Writes per warehouse since reset: the test checks that Юг got none."""
        return {"writes": {str(w["id"]): state.writes[w["id"]] for w in WAREHOUSES},
                "calls": dict(state.calls)}

    @app.get("/mock/photo/{nm_id}.svg")
    async def photo(nm_id: int):
        card = next((c for c in state.cards if c["nmID"] == nm_id), None)
        if card is None:
            return problem(404, "card not found")
        hue = nm_id % 360
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="246" height="328">'
               f'<rect width="100%" height="100%" fill="hsl({hue},35%,82%)"/>'
               f'<text x="50%" y="50%" text-anchor="middle" font-family="sans-serif" font-size="22" '
               f'fill="hsl({hue},40%,25%)">{card["subjectName"]}</text></svg>')
        return Response(svg, media_type="image/svg+xml")

    return app
