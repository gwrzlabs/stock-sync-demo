"""What the dashboard shows: labels, the attention list, the table's query, the product card. No routes."""

import json
from urllib.parse import urlencode

from starlette.requests import Request

from apps.dashboard import db
from core.markets.http import status_kind
from core.rules.stock import Bucket
from core.rules.words import plural

PAGE = 300
LABELS = {Bucket.SENT: "Отправлено", Bucket.CLOSED_WAREHOUSE: "Закрытый склад", Bucket.BAD_VALUE: "Ошибка в строке",
          Bucket.CONFLICT: "Дубли с разными остатками", Bucket.DUPLICATE: "Дубль, учтён один раз",
          Bucket.UNKNOWN_BARCODE: "Неизвестный баркод", Bucket.UNKNOWN_WAREHOUSE: "Неизвестный склад"}
PROBLEMS = [b.value for b in Bucket if b not in (Bucket.SENT, Bucket.CLOSED_WAREHOUSE)]
# A sent row's read-back result: pill class, pill, the footer's word, the reason. Only a confirmed write is green.
RESULT = {"ok": ("sent", "Отправлено", "подтверждено", ""),
          "mismatch": ("check", "Не сошлось", "не сошлось", ""),  # the reason depends on what the read returned
          "write_failed": ("check", "Не записано", "не записано", "API не принял запись после трёх повторов"),
          "read_failed": ("unknown_barcode", "Не проверено", "не проверено", "записано, но API не ответил при проверке"),
          None: ("closed_warehouse", "Запись остановлена", "запись остановлена", "")}
CHECK_TEXT = {"mismatch": "Остаток в API не сошёлся с записанным", "write_failed": "API не принял запись после трёх повторов",
              "read_failed": "Записано, но API не ответил при проверке"}
# (sort key, header, css class, id when the column can be hidden). chrtId starts hidden, as in v2.
COLUMNS = [("line", "#", "line", ""), ("vc", "Артикул", "", ""), ("title", "Товар", "title", "title"),
           ("size", "Размер", "", "size"), ("barcode", "Баркод", "", ""), ("chrt", "chrtId", "", "chrt"),
           ("wh", "Склад", "", ""), ("amount", "В файле", "num", ""), ("bucket", "Итог", "", ""),
           ("sent", "Отправлено", "num", "sent"), ("api", "В API", "num", "api"), ("", "Причина", "", "reason")]


def result(r) -> tuple[str, str]:
    """Pill class and label of a row: its bucket, or for a sent row what the read-back found."""
    return RESULT[r["check_result"]][:2] if r["bucket"] == Bucket.SENT else (r["bucket"], LABELS[r["bucket"]])


def reason(r) -> str:
    """Why a row ended where it did: the plan's reason, and for a sent row what the read-back found first."""
    if r["bucket"] != Bucket.SENT:
        return r["reason"]
    check = RESULT[r["check_result"]][3] if r["check_result"] != "mismatch" else (
        "API вернул другой остаток" if r["read_amount"] is not None else "API не вернул этот размер при чтении")
    return "; ".join(t for t in (check, r["reason"]) if t)


def attention(run, statuses: dict, checks: dict, partial: list) -> list[tuple[str, str, str, str]]:
    """(level, text, count, link) for everything a person should look at, worst first."""
    items = []
    calls = lambda n: plural(n, "запрос", "запроса", "запросов")
    if run["status"] == "red":
        items.append(("error", run["error"] or "Баланс строк не сошёлся, в API ничего не записано", "", "?view=all"))
    if run["error"] and run["status"] != "red" and not checks:  # a failed write is named by its check below
        items.append(("error", run["error"], "", "?view=log"))
    odd = {s: n for s, n in statuses.items() if status_kind(s) == "unexpected"}
    if odd:
        items.append(("error", "Неожиданные ответы API: " + fmt(odd), calls(sum(odd.values())), "?view=log"))
    for check, n in sorted(checks.items()):
        items.append(("error", CHECK_TEXT[check], plural(n, "размер", "размера", "размеров"), "?view=mismatch"))
    if run["unknown_warehouse"]:
        items.append(("warning", "В файле есть склад, которого нет в API", plural(run["unknown_warehouse"], "строка",
                      "строки", "строк"), "?view=problems&bucket=unknown_warehouse"))
    for size in partial:
        lines = size["skipped_lines"].split(",")
        items.append(("warning", (f"{size['vendor_code']} {size['size']}, {size['warehouse']}: "
                      f"{'строка' if len(lines) == 1 else 'строки'} {', '.join(lines)} с ошибкой не "
                      f"{'вошла' if len(lines) == 1 else 'вошли'} в отправленный остаток"), "1 размер",
                      "?" + urlencode({"view": "all", "q": size["vendor_code"] or "", "wh": size["warehouse"]})))
    items += [("warning", f, "", "?view=log") for f in (run["findings"] or "").splitlines()]
    temporary = {s: n for s, n in statuses.items() if status_kind(s) == "temporary"}
    if temporary:
        items.append(("info", "API временно отказывал, сервис повторил запросы: " + fmt(temporary),
                      calls(sum(temporary.values())), "?view=log"))
    return items


def pretty(body: str) -> str:
    try:
        return json.dumps(json.loads(body), ensure_ascii=False, indent=2)
    except ValueError:
        return body


def fmt(counts: dict) -> str:
    return ", ".join(f"{s or 'нет ответа'}\u00a0×{n}" for s, n in counts.items())


def filters(request: Request) -> dict:
    """The table's query: view, search, bucket, warehouse, amount filter, sort and page size."""
    q = request.query_params
    most = q.get("max", "")
    return {"m": q.get("m", "wb"), "om": q.get("om", ""), "state": q.get("state", ""),
            "view": q.get("view", ""), "q": q.get("q", "").strip(), "bucket": q.get("bucket", ""), "wh": q.get("wh", ""),
            "zero": q.get("zero") == "1", "max": int(most) if most.isdigit() else None, "status": q.get("status", ""),
            "sort": q.get("sort", "line"), "desc": q.get("desc") == "1",
            "limit": min(int(q["limit"]), 20_000) if q.get("limit", "").isdigit() else PAGE}


def table_rows(con, run, f: dict, tabs: dict, limit: int) -> tuple:
    """A page of the view's rows (a cursor) and how many rows match in all. limit -1 means every row."""
    view, buckets, warehouse = f["view"], [b.value for b in Bucket], f["wh"]
    if view == "problems":
        buckets = PROBLEMS
    elif view in tabs["warehouses"]:
        buckets, warehouse = [Bucket.SENT.value, Bucket.CLOSED_WAREHOUSE.value], view
    if f["bucket"] in buckets:
        buckets = [f["bucket"]]
    match = (con, run["id"], buckets, f["q"], warehouse, view == "mismatch", f["zero"], f["max"])
    return db.rows(*match, f["sort"], f["desc"], limit), db.count(*match)


def tab_counts(con, run) -> dict:
    whs, checks = db.warehouses(con, run["id"]), db.sent_checks(con, run["id"])
    unconfirmed = {c for parts in checks.values() for c in parts if c not in ("ok", None)}
    return {"all": run["total_rows"], "problems": sum(run[b] or 0 for b in PROBLEMS),
            "mismatch": sum(n for parts in checks.values() for c, n in parts.items() if c not in ("ok", None)), "whs": whs, "checks": checks,
            "mismatch_label": "Не подтверждено API" if len(unconfirmed) > 1 else {"write_failed": "Не записано",
                "read_failed": "Не проверено API"}.get(next(iter(unconfirmed), "mismatch"), "Не сошлось с API"),
            "warehouses": {w["warehouse"]: w for w in whs if not w["unknown"]}}


def card_context(con, run, barcode: str) -> dict:
    """The product of this barcode: each size with its barcodes, and what the run did per warehouse."""
    catalog = db.card_sizes(con, barcode)
    lines = db.rows_for(con, run["id"], [c["barcode"] for c in catalog] or [barcode]) if run else []
    sizes: dict[int, dict] = {}
    for c in catalog:
        sizes.setdefault(c["chrt_id"], {"size": c["size"], "chrt": c["chrt_id"], "barcodes": [], "at": {}})["barcodes"].append(c["barcode"])
    size_of = {c["barcode"]: c["chrt_id"] for c in catalog}  # by barcode: an Ozon run's rows carry Ozon's ids
    for r in lines:
        if r["barcode"] in size_of:
            sizes[size_of[r["barcode"]]]["at"].setdefault(r["warehouse"], []).append(r)
    whs = [w for w in db.warehouses(con, run["id"]) if not w["unknown"]] if run else []
    picked = next((c for c in catalog if c["barcode"] == barcode), None)
    return {"card": picked, "sizes": list(sizes.values()), "lines": lines, "whs": whs, "barcode": barcode, "run": run}
