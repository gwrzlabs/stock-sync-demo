"""Mock of the Ozon Seller API methods the service uses, built on the same seeded catalog as the WB mock.
Each WB size is one Ozon product (Ozon's stock call has no size field). Shapes follow the Apifox mirror of the docs
and the Go client diphantxm/ozon-api-client. Failures repeat by call number, as in the WB mock."""

import random
import time
from collections import Counter
from datetime import UTC, datetime

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from dev.mock import live
from dev.mock.data import make_cards, sellable
from dev.mock.server import created

WAREHOUSES = [{"warehouse_id": 22_000_001, "name": "Север", "is_rfbs": False, "status": "created"},
              {"warehouse_id": 22_000_002, "name": "Юг", "is_rfbs": False, "status": "created"}]
MAX_STOCKS = 100
FAILURES = {"stocks": (429, 14, 50), "read": (503, 15, 50), "postings": (500, 10**9, 1)}  # (status, first call, period):
# one of each from the second sync on (a sync makes 12 writes), so a fresh demo instance does not wait on them


def products(cards: list[dict]) -> list[dict]:
    """Every size of every card but each 25th card, which the seller does not sell on Ozon."""
    out = []
    for i, card in enumerate(cards):
        if i % 25 == 24:
            continue
        for size in card["sizes"]:
            n = size["chrtID"] - 30_000_000
            out.append({"id": 900_000 + n, "offer_id": f"{card['vendorCode']}-{size['techSize']}", "sku": 1_800_000_000 + n,
                        "name": f"{card['title']}, {size['techSize']}", "barcodes": size["skus"],
                        "model_info": {"model_id": 700_000 + i, "count": len(card["sizes"])}})
    return out


class State:
    def __init__(self, seed: int, live: bool = False):
        self.seed, self.live = seed, live
        self.reset()

    def reset(self) -> None:
        cards = make_cards(self.seed)
        self.products = products(cards)
        self.by_id = {p["id"]: p for p in self.products}
        self.lost = {self.products[7]["id"]}  # accepted on write, never stored: only the read-back finds it
        self.stocks: dict[int, dict[int, int]] = {w["warehouse_id"]: {} for w in WAREHOUSES}
        self.calls: Counter[str] = Counter()
        by_barcode = {b: p for p in self.products for b in p["barcodes"]}
        self.cards, self.by_barcode = cards, by_barcode
        self.picks = [s for _, s in sellable(cards) if s["skus"][0] in by_barcode]
        rng, start = random.Random(self.seed + 4), datetime.now(UTC)
        self.postings = [] if self.live else [self.posting(i, created(start, i), rng.sample(self.picks, 1 + (i % 4 == 0))) for i in range(12)]

    def posting(self, i: int, at: str, sizes: list[dict]) -> dict:
        lines = [self.by_barcode[s["skus"][0]] for s in sizes]
        return {"posting_number": f"0{88_000_000 + i}-0001-1", "order_id": 5_000_000 + i, "status": "awaiting_packaging",
                "in_process_at": at, "delivery_method": {"id": 1, "name": "Доставка", "warehouse_id": WAREHOUSES[0 if i % 5 else 1][
                    "warehouse_id"], "warehouse": WAREHOUSES[0 if i % 5 else 1]["name"]},
                "products": [{"sku": p["sku"], "offer_id": p["offer_id"], "name": p["name"],
                              "quantity": 1 + (i % 3 == 0), "price": "1990.00"} for p in lines]}

    def unfulfilled(self) -> list[dict]:
        """Live: the clock's postings of the last 24 hours, the same on every copy (dev/mock/live.py)."""
        if not self.live:
            return self.postings
        return [self.posting(slot, live.iso(slot * live.OZON_EVERY),
                             random.Random(f"ozon{self.seed}:{slot}").sample(self.picks, 1 + (slot % 4 == 0)))
                for slot in live.ozon_slots(time.time())]

    def planned_failure(self, route: str) -> int | None:
        self.calls[route] += 1
        status, first, period = FAILURES[route]
        n = self.calls[route]
        return status if n >= first and (n - first) % period == 0 else None


def error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"code": {400: 3, 401: 16, 404: 5, 429: 8}.get(status, 13), "message": message, "details": []}, status)


def create_app(seed: int = 42, api_key: str = "", live: bool = False) -> FastAPI:
    app = FastAPI(title="Ozon mock", docs_url=None, redoc_url=None, openapi_url=None)
    state = State(seed, live)
    app.state.mock = state

    @app.middleware("http")
    async def auth(request: Request, call_next):
        if not request.headers.get("Client-Id") or not request.headers.get("Api-Key") or (
                api_key and request.headers.get("Api-Key") != api_key):
            return error(401, "Client-Id or Api-Key is missing or wrong")
        return await call_next(request)

    @app.post("/v1/warehouse/list")
    async def warehouses():
        return {"result": WAREHOUSES}

    @app.post("/v3/product/list")
    async def product_list(request: Request):
        body = await request.json()
        limit, last = min(int(body.get("limit") or 100), 1000), int(body.get("last_id") or 0)
        page = [p for p in state.products if p["id"] > last][:limit]
        return {"result": {"items": [{"product_id": p["id"], "offer_id": p["offer_id"], "archived": False} for p in page],
                           "total": len(state.products), "last_id": str(page[-1]["id"]) if page else ""}}

    @app.post("/v3/product/info/list")
    async def product_info(request: Request):
        ids = (await request.json()).get("product_id") or []
        if len(ids) > 1000:
            return error(400, "too many product_id")
        return {"items": [state.by_id[int(i)] for i in ids if int(i) in state.by_id]}

    @app.post("/v2/products/stocks")
    async def set_stocks(request: Request):
        if status := state.planned_failure("stocks"):
            return error(status, "You have reached request rate limit per second" if status == 429 else "internal error")
        items = (await request.json()).get("stocks") or []
        if not items or len(items) > MAX_STOCKS:
            return error(400, f"stocks must have 1 to {MAX_STOCKS} items, got {len(items)}")
        result = []
        for item in items:
            pid, wid = item.get("product_id"), item.get("warehouse_id")
            ok = pid in state.by_id and wid in state.stocks and isinstance(item.get("stock"), int) and item["stock"] >= 0
            if ok and pid not in state.lost:
                state.stocks[wid][pid] = item["stock"]
            result.append({"product_id": pid, "offer_id": state.by_id.get(pid, {}).get("offer_id", ""), "warehouse_id": wid,
                           "updated": ok, "errors": [] if ok else [{"code": "NOT_FOUND", "message": "product or warehouse not found"}]})
        return {"result": result}

    @app.post("/v1/product/info/stocks-by-warehouse/fbs")
    async def read_stocks(request: Request):
        if status := state.planned_failure("read"):
            return error(status, "service unavailable")
        skus = {int(s) for s in (await request.json()).get("sku") or [] if str(s).isdigit()}
        return {"result": [{"sku": p["sku"], "fbs_sku": p["sku"], "product_id": pid, "present": amount, "reserved": 0,
                            "warehouse_id": wid, "warehouse_name": next(w["name"] for w in WAREHOUSES if w["warehouse_id"] == wid)}
                           for wid, stored in state.stocks.items() for pid, amount in stored.items()
                           if (p := state.by_id[pid])["sku"] in skus]}

    @app.post("/v3/posting/fbs/unfulfilled/list")
    async def unfulfilled():
        if status := state.planned_failure("postings"):
            return error(status, "internal error")
        postings = state.unfulfilled()
        return {"result": {"postings": postings, "count": len(postings)}}

    @app.post("/mock/reset")
    async def reset():
        state.reset()
        return {"ok": True}

    return app


def together(wb: FastAPI, ozon: FastAPI) -> FastAPI:
    """Both mocks in one app, WB at /wb and Ozon at /ozon, for in-process calls through httpx.ASGITransport."""
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.mount("/wb", wb)
    app.mount("/ozon", ozon)
    return app
