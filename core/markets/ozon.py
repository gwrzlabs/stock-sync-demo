"""Ozon Seller API client. Shapes from the Apifox mirror of the docs and the typed Go client diphantxm/ozon-api-client:
docs.ozon.ru does not open for automated fetches, so they are unchecked against the official page."""

from datetime import UTC, datetime, timedelta

import httpx

from core.markets.http import Api, ApiError, CatalogItem, Order, shape
from core.rules.words import number, plural

PAGE = 1000


class Ozon(Api):
    market = "ozon"
    batch = 100  # POST /v2/products/stocks takes up to 100 products a call

    def __init__(self, http: httpx.AsyncClient, url: str, client_id: str, api_key: str, log, sleep=None):
        super().__init__(http, url, {"Client-Id": client_id, "Api-Key": api_key}, log, *([sleep] if sleep else []))

    async def warehouses(self) -> dict[str, int]:
        path = "/v1/warehouse/list"
        body = await self.json("POST", path, {}, lambda r: f"в ответе {plural(len(r.json()['result']), 'склад', 'склада', 'складов')}")
        with shape(path):
            found = {str(w["name"]): int(w["warehouse_id"]) for w in body["result"]}
        if not found:
            raise ApiError(path, 200, "ждали непустой список складов")
        return found

    async def catalog(self) -> list[CatalogItem]:
        ids, last = [], ""
        while True:
            body = await self.json("POST", "/v3/product/list", {"filter": {"visibility": "ALL"}, "last_id": last, "limit": PAGE},
                                   lambda r: f"в ответе {plural(len(r.json()['result']['items']), 'товар', 'товара', 'товаров')}")
            with shape("/v3/product/list"):
                page = [int(p["product_id"]) for p in body["result"]["items"]]
                ids, last = ids + page, body["result"]["last_id"]
            if len(page) < PAGE or not last:
                break
        items = []
        for start in range(0, len(ids), PAGE):
            body = await self.json("POST", "/v3/product/info/list", {"product_id": ids[start:start + PAGE]},
                                   lambda r: f"в ответе {plural(len(r.json()['items']), 'товар', 'товара', 'товаров')}")
            with shape("/v3/product/info/list"):
                items += [CatalogItem(str(code), int(p["id"]), int(p["model_info"]["model_id"]), p["offer_id"], p.get("name", ""),
                                      "", "", "", str(p["sku"])) for p in body["items"] for code in p.get("barcodes") or []]
        return self.check_catalog(items)

    async def write_stocks(self, warehouse_id: int, amounts: dict[int, int]) -> None:
        stocks = [{"product_id": pid, "stock": amount, "warehouse_id": warehouse_id} for pid, amount in amounts.items()]
        body = await self.json("POST", "/v2/products/stocks", {"stocks": stocks}, lambda _: f"в запросе {plural(len(stocks), 'товар', 'товара', 'товаров')}")
        with shape("/v2/products/stocks"):
            refused = [r for r in body["result"] if not r["updated"]]
        for r in refused[:3]:
            self.findings.append(f"Ozon не обновил товар {r.get('product_id')}: {(r.get('errors') or [{}])[0].get('message', '')}")

    async def read_stocks(self, warehouse_id: int, items: list[int]) -> dict[int, int]:
        """By sku, the only per-warehouse read. present is the stock on the shelf; the mock reserves nothing."""
        path = "/v1/product/info/stocks-by-warehouse/fbs"
        body = await self.json("POST", path, {"sku": [self.refs.get(i, "") for i in items]},
                               lambda r: f"в ответе {plural(len(r.json()['result']), 'товар', 'товара', 'товаров')} из {number(len(items))}")
        with shape(path):
            return {int(s["product_id"]): int(s["present"]) for s in body["result"] if int(s["warehouse_id"]) == warehouse_id}

    async def new_orders(self) -> list[Order]:
        path, now = "/v3/posting/fbs/unfulfilled/list", datetime.now(UTC)
        window = {"cutoff_from": (now - timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                  "cutoff_to": (now + timedelta(days=30)).strftime("%Y-%m-%dT%H:%M:%SZ")}
        body = await self.json("POST", path, {"dir": "ASC", "filter": window, "limit": PAGE, "offset": 0},
                               lambda r: f"в ответе {plural(len(r.json()['result']['postings']), 'отправление', 'отправления', 'отправлений')}")
        with shape(path):
            return [Order(f"{p['posting_number']}/{item['sku']}", p["in_process_at"], int(p["delivery_method"]["warehouse_id"]),
                          int(item["sku"]), "", int(item["quantity"])) for p in body["result"]["postings"] for item in p["products"]]
