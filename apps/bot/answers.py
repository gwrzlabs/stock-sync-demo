"""The bot's answers: short HTML from the database with buttons, no network. A button is (label, command or https link);
a command written as "cmd|back" opens in the same message, and the transport adds «← Назад» to back."""

from datetime import datetime, timedelta, timezone
from html import escape as e
from urllib.parse import quote

from apps.dashboard import db, orders
from apps.dashboard.sync import NAMES
from apps.dashboard.views import LABELS, PROBLEMS
from core.markets.http import status_kind
from core.rules.words import number as n
from core.rules.words import plural

MSK = timezone(timedelta(hours=3))  # Moscow keeps UTC+3 all year, so no time zone database is needed
LOW, SHOW = 3, 8  # /low lists sizes with 3 pieces or fewer; lists show 8 items
KEYS = {"📊 Итог": "/last", "📦 Задания": "/orders", "📉 Заканчиваются": "/low", "❓ Помощь": "/help"}  # the reply keyboard
ASK = "Напишите название, артикул или баркод товара, например <code>кепка</code> или <code>CP-0173</code>."
START = ("<b>Stock Helper</b> показывает остатки и задания WB и Ozon из демо-панели синхронизации. Данные тестовые, "
         f"новые заказы приходят каждые 30 минут.\n\n{ASK}\nКнопки внизу открывают итог, задания и товары, которые заканчиваются.")
GUIDE = (f"<b>Как пользоваться</b>\n\n<b>Остатки</b>\n{ASK} Подойдёт и часть артикула: <code>CP-01</code>.\n✓ API подтвердил · "
         "≠ не сошлось с API · — не отправлено\n\n📊 /last  итог синхронизации WB и Ozon\n📦 /orders  задания WB и коды маркировки\n"
         f"📉 /low  размеры, где осталось {LOW} шт. или меньше\n💬 /ask  вопрос ИИ-ассистенту:\n<code>/ask почему не отправлены строки?</code>"
         "\n\n<i>Данные демо, с Wildberries и Ozon проект не связан</i>")
MARK = {"ok": "✓", "mismatch": "≠", "write_failed": "✗", "read_failed": "?"}
MARKS = {"≠": "≠ не сошлось с API", "✗": "✗ API не принял запись", "?": "? API не ответил при проверке"}
STATE = {"ready": "готово", "waiting": "ждут код", "found": "код найден", "rejected": "код отклонён", "plain": "без маркировки"}
WHY = {"waiting": "\nВ файле кодов нет кода с GTIN этих размеров. Без кода задание в поставку не идёт.",
       "rejected": "\nЗадание в поставке, но API не принял код. Нужен другой код."}
NO_DATA = "Данных ещё нет: синхронизация не прошла ни разу. Её запускает панель, сама или по кнопке."
Reply = tuple[str, list[tuple[str, str]]]


def table(rows: list[tuple], align: str) -> str:
    """Columns in a monospace block, l or r per column; ints get thousands spaces, None is a dash."""
    cells = [[n(c) if isinstance(c, int) else "—" if c is None else str(c) for c in r] for r in rows]
    w = [max(len(r[i]) for r in cells) for i in range(len(align))]
    return "<pre>" + "\n".join(e("  ".join(c.rjust(w[i]) if align[i] == "r" else c.ljust(w[i]) for i, c in enumerate(r)).rstrip())
                               for r in cells) + "</pre>"


def sub(label: str, cmd: str, back: str) -> tuple[str, str]:
    """A button that opens cmd in the same message, with a way back when both fit in Telegram's 64 bytes."""
    return label, f"{cmd}|{back}" if len(f"{cmd}|{back}".encode()) <= 64 else f"{cmd}|"


def when(iso: str) -> str:
    t = datetime.fromisoformat(iso).astimezone(MSK)
    return t.strftime("%H:%M МСК" if t.date() == datetime.now(MSK).date() else "%d.%m %H:%M МСК")


class Answers:
    con, markets, link = None, ("wb",), ""

    def answer(self, text: str) -> Reply:
        cmd, _, arg = KEYS.get(text.strip(), text.strip()).partition(" ")
        cmd, arg = cmd.split("@")[0].lower(), arg.strip()
        if not cmd.startswith("/") or cmd == "/stock":  # a bare name, article or barcode is the most common message
            return self.find(arg if cmd == "/stock" else text.strip())
        go = {"/last": lambda: self.detail(arg) if arg in NAMES else self.last(), "/orders": lambda: self.orders(arg),
              "/low": self.low, "/start": lambda: (START, [])}
        return go[cmd]() if cmd in go else (GUIDE, [sub("Пример: кепка", "кепка", "/help"), sub("Пример: CP-01", "CP-01", "/help")]
                                            + self.panel(""))

    def panel(self, path: str, label: str = "Панель ↗") -> list[tuple[str, str]]:
        return [(label, f"{self.link}/{path}".rstrip("/"))] if self.link else []

    def runs(self) -> dict:
        return {m: run for m in self.markets if (run := db.last_run(self.con, m))}

    def find(self, q: str) -> Reply:
        """A whole article or barcode opens its stock; otherwise every word must be in the article, title or barcode."""
        if not (words := q.lower().split()):
            return ASK, []
        like = " AND ".join(["ru_lower(vendor_code || ' ' || title || ' ' || barcode) LIKE ?"] * len(words))
        hits = self.con.execute(f"""SELECT vendor_code, min(title) AS title, min(barcode) AS barcode, max(lower(vendor_code) = ?1
            OR barcode = ?1) AS exact FROM catalog WHERE market = 'wb' AND {like} GROUP BY vendor_code ORDER BY exact DESC, vendor_code""",
                                (q.lower(), *(f"%{w}%" for w in words))).fetchall()
        if hits and (hits[0]["exact"] or len(hits) == 1):
            return self.stock(hits[0]["vendor_code"], hits[0]["title"])
        if not hits:
            return f"Не нашёл «{e(q)}». {ASK}", [sub("Пример: кепка", "кепка", ""), sub("Пример: CP-01", "CP-01", "")]
        left = {h["vendor_code"]: sum(r["sent"] for r in self.sizes(h["vendor_code"]) if r["bucket"] == "sent" and r["market"] == "wb")
                for h in hits[:SHOW]}  # pieces on WB, to tell apart products with the same title
        more = f"\n\nПоказаны первые {SHOW}. Уточните запрос или откройте все в панели." if len(hits) > SHOW else ""
        return (f"Нашёл {plural(len(hits), 'товар', 'товара', 'товаров')} по «{e(q)}»\n\n" + "\n".join(
                f"<code>{e(h['vendor_code'])}</code> {e(h['title'])} · {n(left[h['vendor_code']])} шт." for h in hits[:SHOW])
                + more, [sub(h["vendor_code"][:20], h["vendor_code"] if len(h["vendor_code"].encode()) <= 32 else h["barcode"],
                             q.replace("|", " ")) for h in hits[:SHOW]] + (self.panel(f"?q={quote(q)}", "Все в панели ↗") if more else []))

    def sizes(self, vc: str) -> list[dict]:
        """The product's rows per warehouse, size, marketplace and bucket in the last runs with rows, sent ones first."""
        ids = {run["id"]: m for m in self.markets if (run := db.data_run(self.con, m))}
        return [dict(r, market=ids[r["run_id"]]) for r in self.con.execute(f"""SELECT r.run_id, r.warehouse, c.size, r.bucket,
            coalesce(min(nullif(r.check_result, 'ok')), 'ok') AS chk, max(r.sent_amount) AS sent
            FROM rows r JOIN catalog c ON c.market = 'wb' AND c.barcode = r.barcode
            WHERE r.run_id IN ({','.join('?' * len(ids)) or 'NULL'}) AND c.vendor_code = ? GROUP BY r.run_id, r.warehouse,
            c.chrt_id, r.bucket ORDER BY r.warehouse, c.chrt_id, r.bucket != 'sent'""", (*ids, vc))]

    def stock(self, vc: str, title: str) -> Reply:
        """Sizes in rows, WB and Ozon side by side; a size that was not sent gets its reason under the table."""
        rows = self.sizes(vc)
        off = {r["warehouse"]: LABELS[r["bucket"]].lower() for r in rows if r["bucket"] in ("closed_warehouse", "unknown_warehouse")}
        cells, notes, many = {}, {}, len({r["warehouse"] for r in rows} - off.keys()) > 1
        for r in (r for r in rows if r["warehouse"] not in off):
            size = cells.setdefault(r["warehouse"], {}).setdefault(r["size"] or "—", {})
            if r["market"] not in size and r["bucket"] != "sent":  # a size's sent row comes first and wins
                why = LABELS[r["bucket"]].lower() + (f" ({NAMES[r['market']]})" if r["bucket"] == "unknown_barcode" else "")
                notes.setdefault(why, {})[e(f"{r['warehouse']} {r['size']}" if many else r["size"])] = 1
            size.setdefault(r["market"], r)
        names = [m for m in self.markets if any(m in s for by in cells.values() for s in by.values())]
        text = [f"<b>{e(vc)}</b> {e(title)}"] + [table([(wh, *(f"{NAMES[m]}  " for m in names))] + [(s, *(
            f"{c['sent']} {MARK[c['chk']]}" if (c := by.get(m)) and c["bucket"] == "sent" else "—  " for m in names))
            for s, by in sizes.items()], "l" + "r" * len(names)) for wh, sizes in cells.items()]
        text += [MARKS[k] for k in MARKS if any(k in t for t in text[1:])] + [f"{', '.join(at)}: {why}" for why, at in notes.items()]
        text += [f"{e(wh)}: {why}, туда остатки не отправляются" for wh, why in off.items()]
        text += [] if rows else ["В последнем файле остатков этого товара нет."]
        return "\n".join(text), self.panel(f"?q={quote(vc)}", "В панели ↗")

    def last(self) -> Reply:
        if not (runs := self.runs()):
            return NO_DATA, self.panel("")
        first, bad = next(iter(runs.values())), [m for m, r in runs.items() if r["status"] in ("red", "error")]
        icon = "❌" if bad else "⏳" if first["status"] == "running" else "⚠️" if any(r["mismatches"] for r in runs.values()) else "✅"
        rows = [(label, *(None if r["total_rows"] is None else f(r) for r in runs.values())) for label, f in (
            ("Отправлено", lambda r: r["sent"]), ("Не отправлено", lambda r: r["total_rows"] - r["sent"] - r["closed_warehouse"]),
            ("Не сошлось с API", lambda r: r["mismatches"] or 0))]
        return (f"{icon} <b>Синхронизация {when(first['started_at'])}</b>\n" + table([("", *(NAMES[m] for m in runs))] + rows,
                "l" + "r" * len(runs)) + "".join(f"\n❌ {NAMES[m]}: {e(runs[m]['error'] or 'синхронизация не прошла')}" for m in bad),
                [sub(f"{NAMES[m]} подробно", f"/last {m}", "/last") for m in runs] + self.panel(""))

    def detail(self, m: str) -> Reply:
        if not (run := self.runs().get(m)) or run["total_rows"] is None:
            return f"<b>{NAMES[m]}</b>: {e(run['error'] or 'строки не разобраны') if run else 'синхронизаций ещё не было'}", self.panel("")
        why = self.con.execute(f"SELECT bucket, count(*) FROM rows WHERE run_id = ? AND bucket IN ({','.join('?' * len(PROBLEMS))}) "
                               "GROUP BY bucket ORDER BY 2 DESC", (run["id"], *PROBLEMS)).fetchall()
        rows = [("Строк в файле", run["total_rows"]), ("Отправлено", run["sent"]), ("  не сошлось с API", run["mismatches"]),
                ("Закрытый склад", run["closed_warehouse"]), ("Не отправлено", sum(c for _, c in why))]
        api = ", ".join(f"{s['status'] or 'нет ответа'}×{s['n']}" for s in db.status_counts(self.con, run["id"]))
        return (f"<b>{NAMES[m]}</b> · {when(run['started_at'])}\n" + table(rows, "lr") + "".join(f"\n· {LABELS[b].lower()}: {n(c)}"
                for b, c in why) + f"\nОтветы API: {api}" + (f"\n❌ {e(run['error'])}" if run["error"] else ""),
                self.panel(f"?{'m=ozon&' if m == 'ozon' else ''}view=problems", "Строки в панели ↗") if why else [])

    def orders(self, state: str = "") -> Reply:
        if state in STATE:
            got = orders.listing(self.con, "wb", state)
            body = table([(o["id"], o["vendor_code"] or o["barcode"], o["warehouse"]) for o in got[:15]], "lll") + WHY.get(state, "") \
                if got else "Таких заданий сейчас нет."
            return f"📦 <b>Задания WB: {STATE[state]}, {len(got)}</b>\n{body}", self.panel(f"?view=orders&state={state}", "В панели ↗")
        c = orders.counts(self.con)
        rows = [(v, c[k]) for k, v in STATE.items() if c.get(k)]
        return (f"📦 <b>Задания WB: {c.get('all_wb', 0)}</b>\n" + (table(rows, "lr") + "\n" if rows else "Новых заданий нет.\n")
                + f"Ozon: {plural(c.get('all_ozon', 0), 'задание', 'задания', 'заданий')}, маркировка не нужна",
                [sub(f"{STATE[s].capitalize()} · {c[s]}", f"/orders {s}", "/orders") for s in ("waiting", "rejected") if c.get(s)]
                + self.panel("?view=orders"))

    def low(self) -> Reply:
        """Sizes with LOW pieces or fewer on the open warehouses, a line per product, those with nothing left first."""
        if not (run := db.data_run(self.con, "wb")):
            return NO_DATA, self.panel("")
        got = self.con.execute("""SELECT c.vendor_code, c.title, c.size, s.warehouse, s.left FROM (SELECT warehouse, min(barcode) AS barcode,
            max(sent_amount) AS left FROM rows WHERE run_id = ? AND bucket = 'sent' GROUP BY warehouse, chrt_id HAVING left <= ?) s
            JOIN catalog c ON c.market = 'wb' AND c.barcode = s.barcode ORDER BY c.vendor_code, c.chrt_id""", (run["id"], LOW)).fetchall()
        if not got:
            return f"✅ У всех размеров больше {LOW} шт.", self.panel("")
        many, items = len({r["warehouse"] for r in got}) > 1, {}
        for r in got:
            items.setdefault(r["vendor_code"], [r["title"]]).append((r["left"], f"{r['size']}{' ' + r['warehouse'] if many else ''}"))
        top = sorted(items, key=lambda vc: (min(k for k, _ in items[vc][1:]), vc))[:SHOW]
        return (f"📉 <b>Заканчиваются: {plural(len(got), 'размер', 'размера', 'размеров')}</b>\nОсталось {LOW} шт. или меньше\n\n"
                + "\n".join(f"<code>{e(vc)}</code> {e(items[vc][0])} · {e(', '.join(f'{s}: {k}' for k, s in items[vc][1:]))}" for vc in top)
                + (f"\n\nЕщё {plural(len(items) - SHOW, 'товар', 'товара', 'товаров')} в панели" if len(items) > SHOW else ""),
                [sub(vc[:20], vc, "/low") for vc in top if len(vc.encode()) <= 32] + self.panel(f"?max={LOW}", "Все в панели ↗"))

    def alerts(self) -> tuple[list[str], list[tuple[str, str]]]:
        """Alert lines after a sync, one per problem and the same while nothing changes, and buttons to look closer."""
        out, buttons = [], []
        for m, run in self.runs().items():
            odd = ", ".join(f"{s['status'] or 'нет ответа'}×{s['n']}" for s in db.status_counts(self.con, run["id"])
                            if status_kind(s["status"]) == "unexpected")
            new = [f"❌ <b>{NAMES[m]}</b>: синхронизация {when(run['started_at'])} не прошла. {e(run['error'] or '')}".strip()] * (
                run["status"] in ("red", "error")) + [f"⚠️ <b>{NAMES[m]}</b>: неожиданные ответы API {odd}"] * bool(odd)
            out, buttons = out + new, buttons + [(f"{NAMES[m]} подробно", f"/last {m}")] * bool(new)
        if run := db.data_run(self.con, "wb"):
            for key, low, have in self.con.execute("""SELECT * FROM (SELECT t.key, t.min, (SELECT coalesce(sum(s), 0) FROM (SELECT
                    max(r.sent_amount) AS s FROM rows r LEFT JOIN catalog c ON c.market = 'wb' AND c.barcode = r.barcode WHERE r.run_id = ?
                    AND r.bucket = 'sent' AND t.key IN (r.barcode, c.vendor_code) GROUP BY r.warehouse, r.chrt_id)) AS have  -- a size once
                    FROM thresholds t) WHERE have < min""", (run["id"],)):
                out.append(f"📉 Ниже порога: <code>{e(key)}</code>, осталось {n(have)} шт. при пороге {n(low)}")
                buttons += [(key[:20], key)] * (len(buttons) < 6 and len(key.encode()) <= 64)
        return out, buttons
