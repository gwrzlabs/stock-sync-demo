"""WB API client: every call is logged, 429 and 5xx retried, responses parsed into plain types here."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from dataclasses import dataclass

import httpx

from core.words import plural

RETRIES = 3
MAX_WAIT = 30.0


@dataclass(frozen=True)
class ApiCall:
    method: str
    path: str
    status: int | None  # None: no response (network error)
    ms: int
    body: str | None  # response body on non-2xx, error text on network error
    carried: str | None = None  # what the call carried in words (2xx), or what the service did after a temporary failure


def note(resp: httpx.Response, carried: Callable[[httpx.Response], str] | None) -> str | None:
    """The log line for a 2xx call. A body the note cannot read gets none; the caller's parse reports it."""
    try:
        return carried(resp) if carried and resp.is_success else None
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


@dataclass(frozen=True)
class CatalogItem:
    barcode: str
    chrt_id: int
    nm_id: int
    vendor_code: str
    title: str
    brand: str
    size: str
    photo: str


class ApiError(Exception):
    def __init__(self, path: str, status: int | None, detail: str):
        super().__init__(f"{path}: {status or 'нет ответа'} {detail[:300]}".strip())
        self.path, self.status = path, status


@contextmanager
def shape(path: str):
    """A missing or mistyped field becomes an ApiError naming the path, not a bare KeyError."""
    try:
        yield
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise ApiError(path, 200, f"неожиданная форма ответа: {exc!r}") from exc


def status_kind(status: int | None) -> str:
    """ok, temporary (429 and 5xx: retried) or unexpected (everything else, including no response)."""
    if status is not None and 200 <= status < 300:
        return "ok"
    return "temporary" if status is not None and (status == 429 or status >= 500) else "unexpected"


def brief(resp: httpx.Response) -> str:
    """The error's title for messages; the full body is in api_log."""
    try:
        return str(resp.json().get("title") or resp.json().get("detail") or "")[:120]
    except (ValueError, AttributeError):
        return resp.text[:120]


def retry_wait(headers: httpx.Headers, attempt: int) -> float:
    for name in ("X-Ratelimit-Retry", "Retry-After"):
        try:
            return min(float(headers[name]), MAX_WAIT)
        except (KeyError, ValueError):
            pass
    return min(2.0**attempt, MAX_WAIT)


def parse_cards(cards: list[dict]) -> list[CatalogItem]:
    items = []
    for card in cards:
        photo = (card.get("photos") or [{}])[0].get("c246x328", "")
        for size in card["sizes"]:
            items += [CatalogItem(str(sku), int(size["chrtID"]), int(card["nmID"]), card["vendorCode"],
                                  card.get("title", ""), card.get("brand", ""), size.get("techSize", ""), photo)
                      for sku in size["skus"]]
    return items


class WB:
    def __init__(self, http: httpx.AsyncClient, content_url: str, marketplace_url: str,
                 log: Callable[[ApiCall], None], sleep: Callable[[float], Awaitable] = asyncio.sleep):
        self.http, self.content, self.market = http, content_url.rstrip("/"), marketplace_url.rstrip("/")
        self.log, self.sleep = log, sleep
        self.findings: list[str] = []  # unexpected but survivable answers, shown in the dashboard

    async def _call(self, method: str, base: str, path: str, json: dict | None = None,
                    carried: Callable[[httpx.Response], str] | None = None) -> httpx.Response:
        for attempt in range(RETRIES + 1):
            start = time.perf_counter()
            try:
                resp = await self.http.request(method, base + path, json=json)
            except httpx.HTTPError as exc:
                self.log(ApiCall(method, path, None, round((time.perf_counter() - start) * 1000), repr(exc)))
                raise ApiError(path, None, repr(exc)) from exc
            ms = round((time.perf_counter() - start) * 1000)
            temporary = status_kind(resp.status_code) == "temporary"
            said = note(resp, carried) if resp.is_success else None if not temporary else (
                "временный отказ, сервис повторил запрос" if attempt < RETRIES else
                "временный отказ, повторы кончились, сервис остановился")
            self.log(ApiCall(method, path, resp.status_code, ms, None if resp.is_success else resp.text[:4000], said))
            if temporary and attempt < RETRIES:
                await self.sleep(retry_wait(resp.headers, attempt))
                continue
            if not resp.is_success:
                raise ApiError(path, resp.status_code, brief(resp))
            return resp
        raise AssertionError("unreachable")

    async def _json(self, method: str, base: str, path: str, json: dict | None = None,
                    carried: Callable[[httpx.Response], str] | None = None):
        resp = await self._call(method, base, path, json, carried)
        try:
            return resp.json()
        except ValueError as exc:
            raise ApiError(path, resp.status_code, f"ответ не JSON: {resp.text[:200]!r}") from exc

    async def warehouses(self) -> dict[str, int]:
        body = await self._json("GET", self.market, "/api/v3/warehouses",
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
            body = await self._json("POST", self.content, path,
                                    {"settings": {"cursor": cursor, "filter": {"withPhoto": -1}}},
                                    lambda r: f"в ответе {plural(len(r.json()['cards']), 'карточка', 'карточки', 'карточек')}")
            with shape(path):
                items += parse_cards(body["cards"])
                page = body["cursor"]
                if page["total"] < cursor["limit"]:
                    break
                cursor = {"limit": 100, "updatedAt": page["updatedAt"], "nmID": page["nmID"]}
        seen: dict[str, int] = {}
        for item in items:
            if seen.setdefault(item.barcode, item.chrt_id) != item.chrt_id:
                self.findings.append(f"баркод {item.barcode} в двух размерах каталога, взят первый")
        if not items:
            self.findings.append("каталог пустой")
        return items

    async def write_stocks(self, warehouse_id: int, sizes: dict[int, int]) -> None:
        stocks = [{"chrtId": chrt, "amount": amount} for chrt, amount in sizes.items()]
        resp = await self._call("PUT", self.market, f"/api/v3/stocks/{warehouse_id}", {"stocks": stocks},
                                lambda _: f"в запросе {plural(len(stocks), 'размер', 'размера', 'размеров')}")
        if resp.status_code != 204:
            self.findings.append(f"запись остатков ответила {resp.status_code}, ждали 204")

    async def read_stocks(self, warehouse_id: int, chrt_ids: list[int]) -> dict[int, int]:
        path = f"/api/v3/stocks/{warehouse_id}"
        body = await self._json("POST", self.market, path, {"chrtIds": chrt_ids}, lambda r: (
            f"в ответе {plural(len(r.json()['stocks']), 'размер', 'размера', 'размеров')} из {len(chrt_ids):,}".replace(",", "\u00a0")))
        if not isinstance(body, dict) or not isinstance(body.get("stocks"), list):
            raise ApiError(path, 200, f"нет списка stocks: {str(body)[:200]}")
        with shape(path):
            return {int(s["chrtId"]): int(s["amount"]) for s in body["stocks"]}
