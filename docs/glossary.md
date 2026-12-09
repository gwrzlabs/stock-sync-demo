# Glossary

## HTTP statuses

| Code | Meaning | What the service does |
|---|---|---|
| 200 | OK, body has data | Parses it |
| 204 | OK, no body (stock write accepted) | Reads the stocks back to confirm |
| 400 | Bad request (over 1,000 items, unknown `chrtId`, bad amount) | Not retried. A bug on our side |
| 401 | No or wrong token | Not retried |
| 404 | Warehouse not found | Not retried |
| 405 | Method not allowed (sandbox `GET /api/v3/supplies`, part 2) | Expected in part 2, keeps the supply ID itself |
| 409 | Conflict (part 2: code attached before the order is in a supply) | Part 2: must not happen in normal order |
| 429 | Too many requests | Waits `X-Ratelimit-Retry`, else `Retry-After`, else 1, 2, 4 s; at most 3 retries |
| 500 | Server error | Retries, at most 3 times |
| 503 | Service unavailable | Retries, at most 3 times |
| none | No response (network error, timeout) | Logged with status empty, not retried |

A final error on the warehouses or the catalog stops the run. On a stock write or read it marks that batch "write failed" or "read failed", and the run goes on with the next batch and ends as "error".

Every call, whatever its status, is written to `api_log`. Anything other than 200 and 204 shows in the dashboard.

## WB API methods (part 1)

| Method | Does | Limit |
|---|---|---|
| `GET /api/v3/warehouses` | Seller warehouses: `name`, `id` | |
| `POST /content/v2/get/cards/list` | Catalog cards: sizes (`chrtID`), barcodes (`skus`), photos | 100 per page, cursor `updatedAt` + `nmID`, last page has `total` < 100 |
| `PUT /api/v3/stocks/{warehouseId}` | Write stocks `{"stocks": [{"chrtId", "amount"}]}`, answers 204 | 1,000 items |
| `POST /api/v3/stocks/{warehouseId}` | Read stocks `{"chrtIds": [...]}` | 1,000 items |

## Mock-only routes

| Route | Does |
|---|---|
| `POST /mock/reset` | Back to the starting state: empty stocks, failure counters at zero |
| `GET /mock/journal` | Writes per warehouse and calls per route since reset |
| `GET /mock/photo/{nmID}.svg` | Placeholder product photo |

Planned failures, counted per route from reset: catalog call 2, 7, 12... gives 500; stock read 1, 5, 9... gives 503; stock write 2, 5, 8... gives 429. Two sizes are accepted on write and never stored.

## Words

| Word | Meaning |
|---|---|
| Run (прогон) | One pass: read the file, write stocks, read them back, save |
| Bucket (корзина) | The one outcome of a file row: sent, duplicate, bad value, conflict, unknown warehouse, closed warehouse, unknown barcode |
| Balance (баланс) | Rows in all buckets add up to the rows in the file. If not, the run is red and nothing is written |
| Read-back (сверка) | After writing, read the stocks and compare. Marks: ok, mismatch, write failed, read failed |
| `chrtId` | WB's id of one size of one card. Several barcodes can share it; their amounts are summed |
| Partly sent size | A size sent with only some of its barcodes, because another barcode's row was skipped |
| Closed warehouse | On the API's list but not in `WRITE_WAREHOUSES`; never written |

## Dashboard routes

| Route | Does |
|---|---|
| `GET /` | The page. `tab` = warehouse name, `problems` or `log`; `bucket`, `q`, `status` filter |
| `POST /run` | Starts one run now; writes to the API. One per IP per minute |
| `POST /loop` | Turns the once-a-minute run on or off |
| `POST /catalog` | Reloads the catalog from the API |
| `GET /card/{barcode}` | Product card from the local catalog, no API call |
| `GET /problems.csv` | Problem rows in the file's format plus a reason column |
| `GET /health` | `{"ok": true, "last_run": "<status>"}` |
