"""SQLite: schema, the one writer of each table, and the reads the dashboard needs."""

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

from core.stock import Bucket, Check, Outcome, SizeResult
from markets.http import ApiCall, CatalogItem

KEEP_RUNS = 50
SCHEMA_VERSION = 2  # 2: WB and Ozon (2026-12-09)
KEEP_ROWS = 3  # runs that keep their rows: a big file every minute would otherwise fill the disk
BUCKET_COLUMNS = ", ".join(b.value for b in Bucket)
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS runs (
  id INTEGER PRIMARY KEY, market TEXT NOT NULL DEFAULT 'wb', started_at TEXT NOT NULL, finished_at TEXT,
  status TEXT NOT NULL CHECK (status IN ('running', 'ok', 'red', 'error')),
  error TEXT, findings TEXT NOT NULL DEFAULT '', total_rows INTEGER, mismatches INTEGER,
  {", ".join(f"{b.value} INTEGER" for b in Bucket)}
);
CREATE TABLE IF NOT EXISTS rows (
  run_id INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
  line INTEGER NOT NULL, barcode TEXT NOT NULL, warehouse TEXT NOT NULL, amount_text TEXT NOT NULL,
  bucket TEXT NOT NULL CHECK (bucket IN ({", ".join(f"'{b.value}'" for b in Bucket)})),
  reason TEXT NOT NULL, chrt_id INTEGER, sent_amount INTEGER, read_amount INTEGER,
  check_result TEXT CHECK (check_result IN ({", ".join(f"'{c.value}'" for c in Check)})),
  PRIMARY KEY (run_id, line)
);
CREATE INDEX IF NOT EXISTS rows_bucket ON rows(run_id, bucket);
CREATE INDEX IF NOT EXISTS rows_size ON rows(run_id, warehouse, chrt_id);
CREATE INDEX IF NOT EXISTS rows_warehouse ON rows(run_id, warehouse, bucket, check_result);
CREATE TABLE IF NOT EXISTS api_log (
  id INTEGER PRIMARY KEY, run_id INTEGER REFERENCES runs(id) ON DELETE SET NULL, at TEXT NOT NULL,
  method TEXT NOT NULL, path TEXT NOT NULL, status INTEGER, ms INTEGER NOT NULL, body TEXT, carried TEXT,
  market TEXT NOT NULL DEFAULT 'wb'
);
CREATE INDEX IF NOT EXISTS api_log_run ON api_log(run_id, status);
CREATE INDEX IF NOT EXISTS api_log_status ON api_log(status, id);
-- chrt_id: the id a stock call takes (WB chrtId, Ozon product_id); nm_id: the product (WB nmID, Ozon model); ref: Ozon sku
CREATE TABLE IF NOT EXISTS catalog (
  market TEXT NOT NULL, barcode TEXT NOT NULL, chrt_id INTEGER NOT NULL, nm_id INTEGER NOT NULL, vendor_code TEXT NOT NULL,
  title TEXT NOT NULL, brand TEXT NOT NULL, size TEXT NOT NULL, photo TEXT NOT NULL, ref TEXT NOT NULL DEFAULT '',
  PRIMARY KEY (market, barcode)
);
CREATE INDEX IF NOT EXISTS catalog_vendor ON catalog(vendor_code);
-- orders from every marketplace, saved once; state, code and supply only for WB orders with marking
CREATE TABLE IF NOT EXISTS orders (
  market TEXT NOT NULL, id TEXT NOT NULL, created_at TEXT NOT NULL, warehouse TEXT NOT NULL, barcode TEXT NOT NULL,
  qty INTEGER NOT NULL, marking INTEGER NOT NULL, gtin TEXT NOT NULL, state TEXT NOT NULL, code TEXT, supply_id TEXT,
  note TEXT NOT NULL DEFAULT '', PRIMARY KEY (market, id)
);
CREATE TABLE IF NOT EXISTS codes (
  line INTEGER PRIMARY KEY, code TEXT NOT NULL, gtin TEXT NOT NULL, state TEXT NOT NULL, order_id TEXT, reason TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS supplies (id TEXT PRIMARY KEY, created_at TEXT NOT NULL, active INTEGER NOT NULL);
-- «Пороги» from Google Sheets: the minimum stock per article or barcode; bad sheet rows are kept to show them
CREATE TABLE IF NOT EXISTS thresholds (key TEXT PRIMARY KEY, min INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS threshold_issues (line INTEGER PRIMARY KEY, text TEXT NOT NULL, reason TEXT NOT NULL);
"""


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect(path: Path | str) -> sqlite3.Connection:
    con = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.create_function("ru_lower", 1, lambda s: s and s.lower(), deterministic=True)  # SQLite lower() is ASCII only
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    if con.execute("PRAGMA user_version").fetchone()[0] < SCHEMA_VERSION:  # an older layout: runs and the catalog are
        con.executescript("DROP TABLE IF EXISTS rows; DROP TABLE IF EXISTS api_log; DROP TABLE IF EXISTS runs; "  # rebuilt by
                          f"DROP TABLE IF EXISTS catalog; PRAGMA user_version = {SCHEMA_VERSION};")  # the next sync
    con.executescript(SCHEMA)
    return con


# --- writers: one function per stored value ---

def start_run(con: sqlite3.Connection, market: str = "wb") -> int:
    con.execute("UPDATE runs SET status = 'error', error = 'прогон прерван перезапуском сервиса' "
                "WHERE status = 'running' AND market = ?", (market,))
    run_id = con.execute("INSERT INTO runs (market, started_at, status) VALUES (?, ?, 'running')", (market, now())).lastrowid
    old = "SELECT id FROM runs WHERE market = ? ORDER BY id DESC LIMIT -1 OFFSET ?"  # per market: ids alternate between them
    con.execute(f"DELETE FROM rows WHERE run_id IN ({old})", (market, KEEP_ROWS))
    con.execute(f"DELETE FROM runs WHERE id IN ({old})", (market, KEEP_RUNS))
    con.execute("DELETE FROM api_log WHERE run_id IS NULL AND id < (SELECT max(id) - 5000 FROM api_log)")
    return run_id


def log_call(con: sqlite3.Connection, market: str, run_id: int | None, call: ApiCall) -> None:
    con.execute("INSERT INTO api_log (run_id, at, method, path, status, ms, body, carried, market) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (run_id, now(), call.method, call.path, call.status, call.ms, call.body, call.carried, market))


def finish_run(con: sqlite3.Connection, run_id: int, status: str, error: str | None, findings: list[str],
               file_rows: int | None, outcomes: list[Outcome], counts: dict[Bucket, int],
               results: dict[tuple[str, int], SizeResult]) -> None:
    """Saves the rows and the totals in one transaction. Result keys are (warehouse name, chrtId)."""
    rows = []
    for o in outcomes:
        r = results.get((o.row.warehouse, o.chrt_id)) if o.bucket is Bucket.SENT else None
        rows.append((run_id, o.row.line, o.row.barcode, o.row.warehouse, o.row.amount_text, o.bucket.value,
                     o.reason, o.chrt_id, r and r.sent, r and r.read, r and r.check))
    mismatches = sum(r.check is not Check.OK for r in results.values())
    with con:
        con.execute("BEGIN")
        con.executemany("INSERT INTO rows VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        con.execute(f"UPDATE runs SET finished_at = ?, status = ?, error = ?, findings = ?, total_rows = ?, "
                    f"mismatches = ?, {', '.join(f'{b.value} = ?' for b in Bucket)} WHERE id = ?",
                    (now(), status, error, "\n".join(findings), file_rows, mismatches,
                     *(counts.get(b) if counts else None for b in Bucket), run_id))


def save_catalog(con: sqlite3.Connection, market: str, items: list[CatalogItem]) -> None:
    with con:
        con.execute("BEGIN")
        con.execute("DELETE FROM catalog WHERE market = ?", (market,))
        con.executemany("INSERT OR IGNORE INTO catalog VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        [(market, i.barcode, i.item, i.group, i.vendor_code, i.title, i.brand, i.size, i.photo, i.ref)
                         for i in items])


# --- reads ---

def catalog_map(con: sqlite3.Connection, market: str = "wb", key: str = "barcode", value: str = "chrt_id") -> dict:
    """One catalog column by another: barcode -> item by default; (chrt_id, ref) and (ref, barcode) for Ozon's sku."""
    return dict(con.execute(f"SELECT {key}, {value} FROM catalog WHERE market = ? AND {key} != ''", (market,)).fetchall())


def last_run(con: sqlite3.Connection, market: str = "wb") -> sqlite3.Row | None:
    return con.execute("SELECT * FROM runs WHERE market = ? ORDER BY id DESC LIMIT 1", (market,)).fetchone()


def status_counts(con: sqlite3.Connection, run_id: int) -> list[sqlite3.Row]:
    return con.execute("SELECT status, count(*) AS n FROM api_log WHERE run_id = ? GROUP BY status "
                       "ORDER BY status", (run_id,)).fetchall()


def check_counts(con: sqlite3.Connection, run_id: int) -> dict[str, int]:
    """Sizes per read-back result other than ok."""
    return dict(con.execute("SELECT check_result, count(DISTINCT warehouse || chrt_id) FROM rows WHERE run_id = ? "
                            "AND check_result != 'ok' GROUP BY check_result", (run_id,)).fetchall())


def partial_sizes(con: sqlite3.Connection, run_id: int) -> list[sqlite3.Row]:
    """Sizes sent with only some of their barcodes: another barcode's row was skipped."""
    return con.execute("""
        SELECT s.warehouse, s.chrt_id, c.vendor_code, c.size, group_concat(DISTINCT o.line) AS skipped_lines
        FROM rows o CROSS JOIN rows s ON s.run_id = o.run_id AND s.warehouse = o.warehouse
             AND s.chrt_id = o.chrt_id AND s.bucket = 'sent'
        LEFT JOIN catalog c ON c.market = 'wb' AND c.barcode = s.barcode
        WHERE o.run_id = ? AND o.bucket IN ('bad_value', 'conflict') GROUP BY s.warehouse, s.chrt_id""", (run_id,)).fetchall()


AMOUNT = "CASE WHEN r.amount_text GLOB '[0-9]*' AND r.amount_text NOT GLOB '*[^0-9]*' THEN CAST(r.amount_text AS INTEGER) END"
SORT = {"line": "r.line", "vc": "coalesce(c.vendor_code, '~')", "title": "c.title", "size": "c.size", "barcode": "r.barcode",
        "chrt": "r.chrt_id", "wh": "r.warehouse", "amount": AMOUNT, "bucket": "r.bucket", "sent": "r.sent_amount",
        "api": "r.read_amount"}


def _match(run_id: int, buckets: list[str], query: str, warehouse: str, not_ok_only: bool, zero: bool,
           most: int | None) -> tuple[str, tuple]:
    """The WHERE clause shared by a page of rows and its count."""
    marks = ", ".join("?" * len(buckets))
    where = f"""r.run_id = ? AND r.bucket IN ({marks}) AND (? = '' OR r.warehouse = ?)
          AND (? = 0 OR r.check_result != 'ok') AND (? = 0 OR {AMOUNT} = 0) AND (? IS NULL OR {AMOUNT} <= ?)"""
    args = (run_id, *buckets, warehouse, warehouse, int(not_ok_only), int(zero), most, most)
    if query:  # the only part that needs the catalog
        where += " AND (r.barcode LIKE ? OR lower(c.vendor_code) LIKE ? OR ru_lower(c.title) LIKE ?)"
        args += (f"%{query.lower()}%",) * 3
    return where, args


def rows(con: sqlite3.Connection, run_id: int, buckets: list[str], query: str = "", warehouse: str = "",
         not_ok_only: bool = False, zero: bool = False, most: int | None = None, sort: str = "line",
         desc: bool = False, limit: int = 300) -> sqlite3.Cursor:
    """The run's rows joined with the catalog, as a cursor so an export streams. limit -1 means all."""
    where, args = _match(run_id, buckets, query, warehouse, not_ok_only, zero, most)
    order = f"{SORT.get(sort, 'r.line')} {'DESC' if desc else 'ASC'}, r.line"
    return con.execute(f"""SELECT r.*, c.vendor_code, c.title, c.size FROM rows r
        LEFT JOIN catalog c ON c.market = 'wb' AND c.barcode = r.barcode WHERE {where} ORDER BY {order} LIMIT ?""", (*args, limit))


def count(con: sqlite3.Connection, run_id: int, buckets: list[str], query: str = "", warehouse: str = "",
          not_ok_only: bool = False, zero: bool = False, most: int | None = None) -> int:
    """How many rows match. Counted apart from the page: a window count over a million rows took seconds."""
    where, args = _match(run_id, buckets, query, warehouse, not_ok_only, zero, most)
    join = "LEFT JOIN catalog c ON c.market = 'wb' AND c.barcode = r.barcode" if query else ""
    return con.execute(f"SELECT count(*) FROM rows r {join} WHERE {where}", args).fetchone()[0]


def data_run(con: sqlite3.Connection, market: str = "wb") -> sqlite3.Row | None:
    """The newest finished run that has rows to show."""
    return con.execute("SELECT * FROM runs WHERE market = ? AND sent IS NOT NULL AND status != 'running' "
                       "ORDER BY id DESC LIMIT 1", (market,)).fetchone()


def warehouses(con: sqlite3.Connection, run_id: int) -> list[sqlite3.Row]:
    """Each warehouse named in the file, with its row count and whether the API knows it and allows writes."""
    return con.execute("""SELECT warehouse, count(*) AS n, sum(bucket IN ('sent', 'closed_warehouse')) AS shown,
        max(bucket = 'sent') AS open, max(bucket = 'closed_warehouse') AS closed,
        max(bucket = 'unknown_warehouse') AS unknown FROM rows WHERE run_id = ? GROUP BY warehouse
        ORDER BY unknown, closed, n DESC""", (run_id,)).fetchall()


def sent_checks(con: sqlite3.Connection, run_id: int) -> dict[str, dict[str | None, int]]:
    """Rows of the sent bucket per warehouse and read-back result."""
    out: dict[str, dict[str | None, int]] = {}
    for wh, check, n in con.execute("SELECT warehouse, check_result, count(*) FROM rows WHERE run_id = ? AND bucket = 'sent' "
                                    "GROUP BY warehouse, check_result", (run_id,)):
        out.setdefault(wh, {})[check] = n
    return out


def mismatch_rows(con: sqlite3.Connection, run_id: int) -> int:
    return con.execute("SELECT count(*) FROM rows WHERE run_id = ? AND check_result != 'ok'", (run_id,)).fetchone()[0]


def units_sent(con: sqlite3.Connection, run_id: int) -> int:
    """Pieces sent: each size counts once, though several barcodes may add up to it."""
    return con.execute("SELECT coalesce(sum(s), 0) FROM (SELECT max(sent_amount) AS s FROM rows WHERE run_id = ? "
                       "AND bucket = 'sent' GROUP BY warehouse, chrt_id)", (run_id,)).fetchone()[0]


def card_sizes(con: sqlite3.Connection, barcode: str, market: str = "wb") -> list[sqlite3.Row]:
    """Every catalog barcode of the product that has this barcode."""
    return con.execute("SELECT * FROM catalog WHERE market = ?1 AND nm_id = (SELECT nm_id FROM catalog WHERE market = ?1 "
                       "AND barcode = ?2) ORDER BY chrt_id, barcode", (market, barcode)).fetchall()


def rows_for(con: sqlite3.Connection, run_id: int, barcodes: list[str]) -> list[sqlite3.Row]:
    return con.execute(f"SELECT * FROM rows WHERE run_id = ? AND barcode IN ({', '.join('?' * len(barcodes))}) "
                       "ORDER BY line", (run_id, *barcodes)).fetchall()


def api_call(con: sqlite3.Connection, call_id: int) -> sqlite3.Row | None:
    return con.execute("SELECT * FROM api_log WHERE id = ?", (call_id,)).fetchone()


def api_log(con: sqlite3.Connection, market: str = "", status: str = "", limit: int = 200) -> list[sqlite3.Row]:
    code = None if status == "none" else int(status) if status.isdigit() else ""
    return con.execute("SELECT * FROM api_log WHERE (?1 = '' OR market = ?1) AND (?2 = '' OR status IS ?3) "
                       "ORDER BY id DESC LIMIT ?4", (market, status, code, limit)).fetchall()

