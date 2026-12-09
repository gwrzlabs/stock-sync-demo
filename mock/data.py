"""Seeded demo data: WB-format catalog cards and a stocks file with every kind of bad row."""

import random
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

WAREHOUSES = [
    {"name": "Север", "officeId": 101, "id": 507001, "cargoType": 1, "deliveryType": 1,
     "isDeleting": False, "isProcessing": False},
    {"name": "Юг", "officeId": 102, "id": 507002, "cargoType": 1, "deliveryType": 1,
     "isDeleting": False, "isProcessing": False},
]
KINDS = {"Футболка": "TS", "Худи": "HD", "Свитшот": "SW", "Брюки": "PT", "Шорты": "SH",
         "Куртка": "JK", "Платье": "DR", "Рубашка": "SR", "Носки": "SK", "Кепка": "CP"}
GENDER = {"Футболка": 1, "Худи": 0, "Свитшот": 0, "Брюки": 3, "Шорты": 3, "Куртка": 1, "Платье": 2, "Рубашка": 1,
          "Носки": 3, "Кепка": 1}  # index into a colour's forms: masculine, feminine, neuter, plural
COLORS = [("чёрный", "чёрная", "чёрное", "чёрные"), ("белый", "белая", "белое", "белые"),
          ("серый", "серая", "серое", "серые"), ("синий", "синяя", "синее", "синие"),
          ("зелёный", "зелёная", "зелёное", "зелёные"), ("бежевый", "бежевая", "бежевое", "бежевые"),
          ("красный", "красная", "красное", "красные")]
BRANDS = ["Северная нить", "Простые вещи", "Городской крой", "Ткань и форма"]
SIZES = ["XS", "S", "M", "L", "XL", "XXL"]
CARDS = 300
HEADER = "баркод;склад;остаток"


def ean13(rng: random.Random) -> str:
    body = "20" + "".join(rng.choice("0123456789") for _ in range(10))
    total = sum(int(d) * (3 if i % 2 else 1) for i, d in enumerate(body))
    return body + str((10 - total % 10) % 10)


def make_cards(seed: int) -> list[dict]:
    rng = random.Random(seed)
    start = datetime(2026, 11, 1, tzinfo=UTC)
    cards, chrt = [], 30_000_000
    for i in range(CARDS):
        kind = rng.choice(list(KINDS))
        count = rng.randint(2, 5)
        first = rng.randint(0, len(SIZES) - count)
        sizes = []
        for tech in SIZES[first:first + count]:
            chrt += 1
            skus = [ean13(rng)] + ([ean13(rng)] if rng.random() < 0.15 else [])
            sizes.append({"chrtID": chrt, "techSize": tech, "wbSize": "", "skus": skus})
        nm = 210_000_000 + i * 37
        stamp = (start + timedelta(minutes=17 * i)).strftime("%Y-%m-%dT%H:%M:%SZ")
        cards.append({"nmID": nm, "imtID": nm + 5, "subjectName": kind, "brand": rng.choice(BRANDS),
                      "vendorCode": f"{KINDS[kind]}-{i:04d}", "title": f"{kind} {rng.choice(COLORS)[GENDER[kind]]}",
                      "sizes": sizes, "createdAt": stamp, "updatedAt": stamp})
    return cards


def lost_chrt_ids(cards: list[dict]) -> set[int]:
    """Two sizes the mock accepts on PUT but never stores. Only the read-back check catches them."""
    return {cards[10]["sizes"][0]["chrtID"], cards[20]["sizes"][0]["chrtID"]}


def make_stock_rows(cards: list[dict], seed: int) -> list[tuple[str, str, str]]:
    rng = random.Random(seed + 1)
    rows: list[tuple[str, str, str]] = []
    for card in cards:
        for size in card["sizes"]:
            for sku in size["skus"]:
                rows.append((sku, "Север", str(rng.randint(0, 60))))
                if rng.random() < 0.25:
                    rows.append((sku, "Юг", str(rng.randint(0, 40))))
    lost_skus = {sku for card in cards for size in card["sizes"]
                 if size["chrtID"] in lost_chrt_ids(cards) for sku in size["skus"]}
    pool = [i for i, row in enumerate(rows) if row[0] not in lost_skus]
    picks = iter(rng.sample(pool, 36))
    for _ in range(8):  # identical duplicates: counted once
        rows.append(rows[next(picks)])
    for _ in range(5):  # same barcode and warehouse, different amount: whole group skipped
        barcode, warehouse, amount = rows[next(picks)]
        rows.append((barcode, warehouse, str(int(amount) + 3)))
    for bad in ["-3", "-1", "-12", "12,5", "3.5", "1,0", "", "", "н/д", "Н/Д", " ", "abc",
                "-7", "0,5", "н/д", "", "2.0", "-2", "7,25", "н/д"]:
        i = next(picks)
        rows[i] = (rows[i][0], rows[i][1], bad)
    for _ in range(20):  # barcodes that no card has
        rows.append((ean13(rng), rng.choice(["Север", "Юг"]), str(rng.randint(0, 30))))
    for _ in range(3):  # a warehouse the API does not have
        rows.append((rows[next(picks)][0], "Восток", str(rng.randint(0, 30))))
    rng.shuffle(rows)
    return rows


def write_stocks_file(path: Path, seed: int) -> int:
    rows = make_stock_rows(make_cards(seed), seed)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join([HEADER, *(";".join(row) for row in rows)]) + "\n", encoding="utf-8")
    return len(rows)


if __name__ == "__main__":
    seed = int(sys.argv[1]) if len(sys.argv) > 1 else 42
    print(write_stocks_file(Path("data/stocks.csv"), seed), "rows")
