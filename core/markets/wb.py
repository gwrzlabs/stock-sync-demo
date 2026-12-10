"""WB API client: stocks, catalog, FBS orders, the supply and marking codes."""

import httpx

from core.markets.http import Api, ApiError, CatalogItem, Order, shape
from core.rules.words import number, plural


def parse_cards(cards: list[dict]) -> list[CatalogItem]:
    items = []
    for card in cards:
        photo = (card.get("photos") or [{}])[0].get("c246x328", "")
        for size in card["sizes"]:
            items += [CatalogItem(str(sku), int(size["chrtID"]), int(card["nmID"]), card["vendorCode"],
                                  card.get("title", ""), card.get("brand", ""), size.get("techSize", ""), photo)
                      for sku in size["skus"]]
    return items


class WB(Api):
    market = "wb"

    def __init__(self, http: httpx.AsyncClient, content_url: str, marketplace_url: str, token: str, log, sleep=None):
        super().__init__(http, marketplace_url, {"Authorization": token}, log, *([sleep] if sleep else []))
        self.content = content_url.rstrip("/")

    async def warehouses(self) -> dict[str, int]:
        body = await self.json("GET", "/api/v3/warehouses",
                               carried=lambda r: f"в ответе {plural(len(r.json()), 'склад', 'склада', 'складов')}")
        if not isinstance(body, list) or not body:
            raise ApiError("/api/v3/warehouses", 200, f"ждали непустой список складов, пришло {body!r:.200}")
        names = [w.get("name") for w in body]
        if len(set(names)) != len(names):
            raise ApiError("/api/v3/warehouses", 200, f"названия складов повторяются: {names}")
        with shape("/api/v3/warehouses"):
            return {str(w["name"]): int(w["id"]) for w in body}

    async def catalog(self) -> list[CatalogItem]:
        path, cursor, items = "/content/v2/get/cards/list", {"limit": 100}, []
        while True:
            body = await self.json("POST", path, {"settings": {"cursor": cursor, "filter": {"withPhoto": -1}}},
                                   lambda r: f"в ответе {plural(len(r.json()['cards']), 'карточка', 'карточки', 'карточек')}",
                                   self.content)
            with shape(path):
                items += parse_cards(body["cards"])
                page = body["cursor"]
                if page["total"] < cursor["limit"]:
                    break
                cursor = {"limit": 100, "updatedAt": page["updatedAt"], "nmID": page["nmID"]}
        return self.check_catalog(items)

    async def write_stocks(self, warehouse_id: int, amounts: dict[int, int]) -> None:
        stocks = [{"chrtId": chrt, "amount": amount} for chrt, amount in amounts.items()]
        resp = await self.call("PUT", f"/api/v3/stocks/{warehouse_id}", {"stocks": stocks},
                               lambda _: f"в запросе {plural(len(stocks), 'размер', 'размера', 'размеров')}")
        if resp.status_code != 204:
            self.findings.append(f"запись остатков ответила {resp.status_code}, ждали 204")

    async def read_stocks(self, warehouse_id: int, items: list[int]) -> dict[int, int]:
        path = f"/api/v3/stocks/{warehouse_id}"
        body = await self.json("POST", path, {"chrtIds": items}, lambda r: (
            f"в ответе {plural(len(r.json()['stocks']), 'размер', 'размера', 'размеров')} из {number(len(items))}"))
        if not isinstance(body, dict) or not isinstance(body.get("stocks"), list):
            raise ApiError(path, 200, f"нет списка stocks: {str(body)[:200]}")
        with shape(path):
            return {int(s["chrtId"]): int(s["amount"]) for s in body["stocks"]}

    async def new_orders(self) -> list[Order]:
        path = "/api/v3/orders/new"
        body = await self.json("GET", path, carried=lambda r: f"в ответе {plural(len(r.json()['orders']), 'задание', 'задания', 'заданий')}")
        with shape(path):
            return [Order(str(o["id"]), o["createdAt"], int(o["warehouseId"]), int(o["chrtId"]), str((o.get("skus") or [""])[0]),
                          1, "sgtin" in (o.get("requiredMeta") or [])) for o in body["orders"]]

    async def create_supply(self, name: str) -> str:
        body = await self.json("POST", "/api/v3/supplies", {"name": name}, lambda r: f"создана поставка {r.json()['id']}")
        with shape("/api/v3/supplies"):
            return str(body["id"])

    async def add_to_supply(self, supply_id: str, order_id: str) -> None:
        await self.call("PATCH", f"/api/v3/supplies/{supply_id}/orders/{order_id}", carried=lambda _: f"задание {order_id} в поставке")

    async def attach_code(self, order_id: str, code: str) -> None:
        await self.call("PUT", f"/api/v3/orders/{order_id}/meta/sgtin", {"sgtins": [code]}, lambda _: "код прикреплён")

    async def codes_of(self, order_id: str) -> list[str]:
        """The marking codes WB holds for the order: the check after attaching."""
        path = f"/api/v3/orders/{order_id}/meta"
        body = await self.json("GET", path, carried=lambda r: f"в ответе {plural(len(r.json()['meta']['sgtin']), 'код', 'кода', 'кодов')}")
        with shape(path):
            return [str(c) for c in body["meta"]["sgtin"]]
