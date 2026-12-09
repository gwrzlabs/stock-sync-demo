"""Shared by the marketplace clients: every call is logged, 429 and 5xx retried, answers parsed into the types below."""

import asyncio
import time
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from dataclasses import dataclass

import httpx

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


@dataclass(frozen=True)
class CatalogItem:
    """One barcode of the seller's catalog. item: the id the stock call takes (WB chrtId, Ozon product_id).
    group: the product it belongs to (WB nmID, Ozon model). ref: a second id a client needs (Ozon sku)."""
    barcode: str
    item: int
    group: int
    vendor_code: str
    title: str
    brand: str
    size: str
    photo: str
    ref: str = ""


@dataclass(frozen=True)
class Order:
    """A new order as the marketplace sent it. key: the size's id in the order (WB chrtId, Ozon sku)."""
    id: str
    created_at: str  # UTC, ISO 8601 with Z
    warehouse_id: int
    key: int
    barcode: str  # empty when the order does not carry one (Ozon); the catalog fills it in
    qty: int
    marking: bool = False


class ApiError(Exception):
    def __init__(self, path: str, status: int | None, detail: str):
        super().__init__(f"{path}: {status or 'нет ответа'} {detail[:300]}".strip())
        self.path, self.status, self.detail = path, status, detail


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
        body = resp.json()
        return str(body.get("title") or body.get("detail") or body.get("message") or "")[:120]
    except (ValueError, AttributeError):
        return resp.text[:120]


def retry_wait(headers: httpx.Headers, attempt: int) -> float:
    for name in ("X-Ratelimit-Retry", "Retry-After"):
        try:
            return min(float(headers[name]), MAX_WAIT)
        except (KeyError, ValueError):
            pass
    return min(2.0**attempt, MAX_WAIT)


class Api:
    """One marketplace's connection: base URL, login headers, the log. Subclasses add the calls."""
    market = ""
    batch = 1000  # sizes per stock write

    def __init__(self, http: httpx.AsyncClient, base: str, headers: dict[str, str], log: Callable[[ApiCall], None],
                 sleep: Callable[[float], Awaitable] = asyncio.sleep):
        self.http, self.base, self.headers, self.log, self.sleep = http, base.rstrip("/"), headers, log, sleep
        self.findings: list[str] = []  # unexpected but survivable answers, shown in the dashboard
        self.refs: dict[int, str] = {}  # item -> ref, from the stored catalog, for clients that need it

    async def call(self, method: str, path: str, json: dict | None = None,
                   carried: Callable[[httpx.Response], str] | None = None, base: str | None = None) -> httpx.Response:
        for attempt in range(RETRIES + 1):
            start = time.perf_counter()
            try:
                resp = await self.http.request(method, (base or self.base) + path, json=json, headers=self.headers)
            except httpx.HTTPError as exc:
                self.log(ApiCall(method, path, None, round((time.perf_counter() - start) * 1000), repr(exc)))
                raise ApiError(path, None, repr(exc)) from exc
            ms = round((time.perf_counter() - start) * 1000)
            temporary = status_kind(resp.status_code) == "temporary"
            said = self.note(resp, carried) if resp.is_success else None if not temporary else (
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

    @staticmethod
    def note(resp: httpx.Response, carried: Callable[[httpx.Response], str] | None) -> str | None:
        """The log line for a 2xx call. A body the note cannot read gets none; the caller's parse reports it."""
        try:
            return carried(resp) if carried else None
        except (ValueError, KeyError, TypeError, AttributeError):
            return None

    async def json(self, method: str, path: str, json: dict | None = None,
                   carried: Callable[[httpx.Response], str] | None = None, base: str | None = None):
        resp = await self.call(method, path, json, carried, base)
        try:
            return resp.json()
        except ValueError as exc:
            raise ApiError(path, resp.status_code, f"ответ не JSON: {resp.text[:200]!r}") from exc

    def check_catalog(self, items: list[CatalogItem]) -> list[CatalogItem]:
        seen: dict[str, int] = {}
        for item in items:
            if seen.setdefault(item.barcode, item.item) != item.item:
                self.findings.append(f"баркод {item.barcode} в двух размерах каталога, взят первый")
        if not items:
            self.findings.append("каталог пустой")
        return items
