# Dashboard design

## 0. Brief

Two people open this screen.

- A visitor follows the public demo link once and gives it about two minutes. In the first ten seconds they should see what the service did on the last run, and that it reports failures instead of hiding them.
- A seller's operator opens it several times a day. They need three answers: did the last run go through, what needs a person, which rows to send back to the warehouse.

The screen makes these easy:
1. Seeing whether the last run is fine, from the top of the screen, without scrolling.
2. Getting from a problem to its rows in one click.
3. Copying problem rows in the file's own format to send to the warehouse.

## 1. Pillars and references

Pillars, each ruling something out:
- **Accountable.** Every number adds up to the file's row count on screen. Rules out rounded or summarised figures without their parts.
- **Dense.** An ops tool, read as tables. Rules out card grids, hero sections, decorative charts.
- **Quiet.** Colour only for status (ok, warning, error). Rules out brand colour on chrome, gradients, illustrations.

Structure references (layout only, not their look):
- GitHub Actions run page: one status line on top, then a list of annotations that link to their source.
- Sentry issues list: a triage list with a count per issue, filters as chips.
- Stripe balance summary: one total with its parts listed underneath.

## 2. Foundations

Tokens are in `apps/dashboard/static/tokens.css`, taken from the round 6 prototype of layout 5. The one-page design system is `docs/design/system.html`; it loads the app's own CSS, and `dev/tools/shots.py` shoots it in both themes.

## 3. Screen structure (layout 5, «одна таблица»)

1. Top bar: title, a status line with the worst issue of the last sync (the rest under «ещё N»), the sync menu (file, auto-sync and its interval), «Ещё» (catalog, CSV, copy in the file's format), and the one primary button «Синхронизировать остатки».
2. Tabs with counts: Все строки, one tab per warehouse the API knows (a lock on closed ones), Не отправлено, Не сошлось с API, then Журнал API.
3. Tools row: search, Итог, Склад, the amount filter, the column picker, «показано N из M», and «Настройки» (theme, time zone, page refresh).
4. One table, sortable by any column, 300 rows per page. A row opens a 600px side panel: the product card with each size per warehouse and the file lines, or, in the log, the API call with its body.
5. Footer: the file's row count and that each row was counted once, what was sent, what did not match, what was not sent, closed warehouses, and the API statuses (hover a code for its meaning).

States: no sync yet, sync running (the table keeps the last sync's rows), API error with rows planned, API down before any rows (the log opens), balance off, full run of 1,579 rows.
A sent row is green only when the read-back confirms it. Otherwise it shows «Не сошлось», «Не записано», «Не проверено» or «Запись остановлена».
