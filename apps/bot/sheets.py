"""Google Sheets after each sync: writes «Остатки» and «Проблемы», reads «Пороги». Barcodes go in as text (RAW), so a
leading zero survives. A bad «Пороги» row is kept with its reason, and the dashboard shows it."""

import asyncio
import json
import os

from apps.dashboard import db
from apps.dashboard.sync import Sync
from apps.dashboard.views import LABELS, reason, result
from core.rules import stock

STOCK_HEAD = ["Баркод", "Артикул", "Товар", "Размер", "Склад", "В файле", "Отправлено", "WB", "Ozon"]
PROBLEM_HEAD = ["Строка", "Баркод", "Склад", "В файле", "Итог", "Причина"]


class Sheets:
    def __init__(self, sync: Sync, book):
        """book: a gspread Spreadsheet, or anything with worksheet(name) -> clear(), update(), get_all_values()."""
        self.sync, self.con, self.book = sync, sync.con, book

    @classmethod
    def from_env(cls, sync: Sync) -> "Sheets | None":
        account, sheet = os.environ.get("GOOGLE_SERVICE_ACCOUNT", ""), os.environ.get("SHEET_ID", "")
        if not account or not sheet:
            return None
        import gspread  # loaded only when Sheets is set up
        return cls(sync, gspread.service_account_from_dict(json.loads(account)).open_by_key(sheet))

    def tables(self) -> tuple[list[list], list[list]]:
        """«Остатки»: every row sent or held for a closed warehouse, with each marketplace's result. «Проблемы»: the rest."""
        run, oz = db.data_run(self.con, "wb"), db.data_run(self.con, "ozon")
        if not run:
            return [STOCK_HEAD], [PROBLEM_HEAD]
        ozon = {r["line"]: r for r in self.con.execute("SELECT * FROM rows WHERE run_id = ?", (oz["id"] if oz else 0,))}
        stocks, problems = [STOCK_HEAD], [PROBLEM_HEAD]
        for r in db.rows(self.con, run["id"], [b.value for b in LABELS], limit=-1):
            if r["bucket"] in ("sent", "closed_warehouse"):
                o = ozon.get(r["line"])
                stocks.append([r["barcode"], r["vendor_code"] or "", r["title"] or "", r["size"] or "", r["warehouse"], r["amount_text"],
                               r["sent_amount"] if r["sent_amount"] is not None else "", result(r)[1], result(o)[1] if o else ""])
            else:
                problems.append([r["line"], r["barcode"], r["warehouse"], r["amount_text"], result(r)[1], reason(r)])
        return stocks, problems

    def write(self) -> None:
        stocks, problems = self.tables()
        for name, values in (("Остатки", stocks), ("Проблемы", problems)):
            sheet = self.book.worksheet(name)
            sheet.clear()
            sheet.update(values, "A1", value_input_option="RAW")
        good, bad = stock.thresholds(self.book.worksheet("Пороги").get_all_values())
        with self.con:
            self.con.execute("BEGIN")
            self.con.execute("DELETE FROM thresholds")
            self.con.executemany("INSERT INTO thresholds VALUES (?, ?)", good.items())
            self.con.execute("DELETE FROM threshold_issues")
            self.con.executemany("INSERT INTO threshold_issues VALUES (?, ?, ?)", bad)

    async def after_sync(self) -> None:
        try:
            await asyncio.to_thread(self.write)
            self.sync.sheets_error = ""
        except Exception as exc:  # noqa: BLE001 gspread, google-auth and requests raise their own; the sheet is optional: a failure is shown, the sync stays as it was
            self.sync.sheets_error = f"Таблица не обновилась: {exc.__class__.__name__}: {str(exc)[:200]}"
