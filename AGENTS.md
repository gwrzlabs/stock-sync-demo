# AGENTS.md

Stock sync and FBS orders for WB and Ozon against mock APIs, with a dashboard, a Telegram bot, Google Sheets and an AI assistant. Read `docs/handoff.md` first if it exists, then the specs in `docs/specs/` (start with its README). Decisions: `docs/decisions.md`.

**API work**
- Log every request and response to `api_log`. Never drop or swallow a response.
- Read the endpoint docs before coding a call. If the docs and the responses disagree, note it in the README and ask.
- After every live run, count each status and report anything unexpected: an unplanned status, an empty body, an unknown field. At the end of a task, say whether the logs hold anything for the owner, and say "nothing" only after reading them.

**Data**
- Every row, order and code lands in exactly one bucket, and the buckets add up to the input. A mismatch fails the run.
- After a write, read back and compare. Retry only `429` and `5xx`, at most three times.
- Never write to a warehouse that is not on the allowed list.
- If a requirement names something the code does not handle, ask. Don't call it out of scope.

**Code**
- Few folders, one job each. `apps/` holds what runs: `apps/dashboard/` (dashboard, sync), `apps/bot/` (Telegram bot, Sheets; uses `core/`, `apps/dashboard/` and `apps/assistant/` modules, never the dashboard's routes or templates), `apps/assistant/` (Claude tools, the question loop, MCP server). `core/` holds what they share: `core/rules/` (no I/O, clock or network) and `core/markets/` (WB and Ozon API clients). `dev/` holds `dev/mock/` (the demo runs on it), `dev/tests/`, `dev/tools/` and the local `dev/design/` and `dev/out/`. Then `docs/`. Ask before adding a folder or a root file.
- Files up to 300 lines. Product code (`core/`, `apps/dashboard/`) stays under 1,500 lines; mocks and tests are counted apart, `apps/bot/` has its own 300 and `apps/assistant/` its own 400. Going 10 to 20% over is allowed only when nothing else can be cut, with the reason in `docs/decisions.md`.
- Prefer deleting code to adding it. No secrets in code, logs, commits or prompts. Questions from the dashboard and the bot pause once the last hour's answers cost `ASSISTANT_BUDGET`, every Anthropic API call is logged with its cost, and the benchmark asks before it spends.

**Tests**
- Run `.venv/bin/pytest` and `.venv/bin/ruff check` after every change. A bug gets a failing test before the fix.
- UI changes: run `dev/tools/shots.py` and look at every state at 1440×900, light and dark. Then run `dev/tools/explore.py`, which clicks every menu, row, filter and the assistant card at three window sizes in both themes, and fails on overflow, covered or clipped layers, page errors and 5xx answers. Desktop only.

**Writing**
- Chat replies, round pages, reports and reviews: `unslop`, then `plain-language`. The README and public pages: `voices` (release voice), then `unslop`.
- The README is in Russian and short, in the order set in `docs/specs/README.md`. Russian text needs correct number and gender agreement.
- Code style for identifiers, paths, API paths, commands and config keys. Bold only for a list item's lead-in or one status line. Reports color marketplace names.
- Owner picks go on an HTML page with pick buttons (`dev/tools/round-page/`, `dev/tools/report/`), never as links in chat.
- Favicons: the app uses `apps/dashboard/static/favicon.svg`. Round pages and reports use the gray page icon that `dev/tools/round-page/design.mts` adds.

**Skills**
- `.claude/skills/` holds the project's skills: `architect`, `structure-review`, `bug-fix`, `design` and `layout-explore` (six layouts on real data when a screen feels poor). The writing skills (`unslop`, `plain-language`, `voices`) and `favicon` are local links, not in git.
- Never run or import a file from another repo. Copy it into `dev/tools/`.

**Working notes (local, never in git)**
- `docs/handoff.md` (where things stand), `docs/decisions.md` and `docs/reports/` are local working notes and stay out of git. Commit messages say what the code does.
- One report page per big implementation, written before the code: `docs/reports/<name>/report.py`, built by `dev/tools/report/build.py`. A claim about another API links its docs or is marked unchecked.
- One line per non-obvious decision in `docs/decisions.md`: what, why, what was rejected.
