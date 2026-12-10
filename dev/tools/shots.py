"""Screenshots of every dashboard state at 1440x900.

Usage: .venv/bin/python dev/tools/shots.py [out_dir]   (default: dev/design/shots/)
Shoots each state twice, with the browser's system theme set to light and to dark, into out_dir/light and
out_dir/dark. The full state also gets every tab, the side panels, the open menus and the design system page.
Builds one SQLite file per state against the in-process mock, serves each with uvicorn, shoots with Playwright.
"""

import asyncio
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from apps.assistant import agent
from apps.dashboard import db
from apps.dashboard.sync import Settings, Sync
from core.rules import stock
from dev.mock import ozon, server
from dev.mock.data import write_codes_file, write_stocks_file

ROOT = Path(__file__).resolve().parents[2]
SIZES = {"desktop": (1440, 900)}  # desktop only; phones are not tested
FULL_PAGES = {"sever": "/", "all": "/?view=all", "yug": "/?view=Юг", "problems": "/?view=problems",
              "mismatch": "/?view=mismatch", "log": "/?view=log", "ozon": "/?m=ozon", "ozon-mismatch": "/?m=ozon&view=mismatch",
              "orders": "/?view=orders", "codes": "/?view=codes", "supply": "/?view=supply"}
STATES = ("empty", "running", "error", "down", "red", "full")


async def build(state: str, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for f in folder.glob("app.sqlite*"):
        f.unlink()
    write_stocks_file(folder / "stocks.csv", 42)
    write_codes_file(folder / "codes.txt", 42)
    settings = Settings(folder / "app.sqlite", folder / "stocks.csv", "http://mock/wb", "http://mock/wb", "demo",
                        frozenset({"Север"}), "http://mock/ozon", "demo", "demo", folder / "codes.txt")
    saved = dict(server.FAILURES)
    if state == "error":  # every stock write fails: rows are planned, none confirmed
        server.FAILURES["write"] = (503, 1, 1)
    if state == "down":  # the catalog never answers: the run stops before the file is planned
        server.FAILURES["cards"] = (503, 1, 1)
    mock = ozon.together(server.create_app(42, token="demo"), ozon.create_app(42, "demo"))
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=mock))

    async def no_wait(_):
        pass

    sync = Sync(settings, http, no_wait)
    if state in ("full", "error", "down"):
        await sync.run_once()
    if state == "full":  # the supply assembled once: orders in every state
        await sync.assemble()
        sync.con.execute(agent.TABLE)  # saved answers for the assistant card's layout only: the page makes no API call
        runs = ",".join(str(r["id"]) for m in ("wb", "ozon") if (r := db.last_run(sync.con, m)))
        for q, a, tools_used, cost in SAMPLE_ASKS:
            sync.con.execute("INSERT INTO asks VALUES (NULL, ?, 'dashboard', ?, ?, ?, 3, ?, 4000, 300, ?, 6.2, ?, 1)",
                             (db.now(), q, a, agent.MODEL, tools_used, cost, runs))
    elif state == "running":
        await sync.run_once()
        db.start_run(sync.con)
    elif state == "red":  # core never loses a row, so fake one lost row to show the screen
        await sync.run_once()
        rows = stock.parse_file(settings.stocks_file.read_text(encoding="utf-8"))
        plan = stock.plan(rows, db.catalog_map(sync.con), {"Север": 507001, "Юг": 507002}, {"Север"})
        counts, _ = stock.balance(rows, plan.outcomes[1:])
        run_id = db.start_run(sync.con)
        db.finish_run(sync.con, run_id, "red", f"Баланс строк не сошёлся: {stock.unaccounted(rows, plan.outcomes[1:])}. "
                      "В API ничего не записано.", [],
                      len(rows), plan.outcomes[1:], counts, {})
    server.FAILURES.update(saved)
    await sync.close()


SAMPLE_ASKS = [
    (agent.BRIEF, ("Синхронизация прошла, но два размера не сошлись с API: строки 74 и 587. На Север ушли 1 211 строк, "
     "API подтвердил 1 209. 49 строк не отправлены из-за ошибок в файле, ещё 319 относятся к закрытому складу Юг. "
     "Код маркировки ждут 4 задания WB."), "run_summary, orders_status", 0.0012),
    ("Почему часть строк не отправлена?", ("В прогоне 1 не отправлены 49 строк из 1 579. «Ошибка в строке»: 20 строк, например "
     "строка 304 с остатком «-3». «Дубли с разными остатками»: 10 строк. «Неизвестный баркод»: 8, «Неизвестный склад»: 3. "
     "Ещё 319 строк относятся к закрытому складу Юг."), "run_summary, api_log", 0.0012),
    ("Какие задания WB ждут код маркировки?", ("Ждут код 4 задания: 4100000084, 4100000091, 4100000098 и 4100000105. "
     "В файле кодов нет кодов с их GTIN, поэтому в поставку они не добавлены."), "orders_status", 0.0006)]


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def serve(folder: Path, demo: bool = False, key: bool = False):
    """Serves one state's files with uvicorn. Yields the base URL and a list that gets the server's errors on exit.
    key: a fake ANTHROPIC_API_KEY, so the assistant card renders from saved answers (no API call is made)."""
    port, errors = free_port(), []
    env = {"DB_PATH": str(folder / "app.sqlite"), "STOCKS_FILE": str(folder / "stocks.csv"), "WB_TOKEN": "demo",
           "CODES_FILE": str(folder / "codes.txt"), "OZON_API_KEY": "demo", "PATH": "/usr/bin:/bin",
           **({"DEMO": "1"} if demo else {}), **({"ANTHROPIC_API_KEY": "layout-only"} if key else {})}
    proc = subprocess.Popen([str(ROOT / ".venv/bin/uvicorn"), "apps.dashboard.main:create_app", "--factory", "--port",
                             str(port)], cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    try:
        for _ in range(50):
            try:
                httpx.get(f"http://127.0.0.1:{port}/health", timeout=1)
                break
            except httpx.HTTPError:
                time.sleep(0.1)
        yield f"http://127.0.0.1:{port}", errors
    finally:
        proc.terminate()
        errors += [line for line in proc.communicate(timeout=5)[1].decode().splitlines() if "Traceback" in line or "ERROR" in line]


def shoot(state: str, folder: Path, out: Path, browser, demo: bool = False) -> list[str]:
    """demo: the public demo's look (DEMO=1) on the state's data, shot as demo-*.png."""
    problems = []
    with serve(folder, demo, key=state == "full" and not demo) as (base, errors):
        pages = {"main": "/"} if demo or state != "full" else FULL_PAGES
        name_of = "demo" if demo else state
        for (size, (w, h)), theme in ((s, t) for s in SIZES.items() for t in ("light", "dark")):
            page = browser.new_page(viewport={"width": w, "height": h}, color_scheme=theme)
            shot = out / theme
            for name, path in pages.items():
                page.goto(base + path)
                page.wait_for_load_state("networkidle")
                overflow = page.evaluate("document.documentElement.scrollWidth - window.innerWidth")
                if overflow > 0:
                    problems.append(f"{name_of}/{name}/{size}: horizontal overflow {overflow}px")
                page.screenshot(path=shot / f"{name_of}-{name}-{size}.png")
            if demo:
                for name, button in (("badge", ".top .demo"), ("sync-menu", ".actions [data-toggle] >> nth=0"),
                                     ("more-menu", ".actions [data-toggle] >> nth=1")):
                    page.goto(base + "/")
                    page.wait_for_load_state("networkidle")
                    page.locator(button).click()
                    page.wait_for_timeout(250)
                    problems += covered(page, f"demo/{name}/{size}/{theme}")
                    page.screenshot(path=shot / f"demo-{name}-{size}.png")
            elif state == "full":
                problems += extras(page, base, shot, size, theme)
            page.close()
    return problems + [f"{state}: server: {line}" for line in errors]


COVER = """() => { const pop = document.querySelector('.menu.open > .pop'); if (!pop) return ['no menu opened'];
  const r = pop.getBoundingClientRect(), bad = new Set();
  for (let x = r.left + 4; x < r.right - 4; x += 24) for (let y = r.top + 4; y < r.bottom - 4; y += 12) {
    const e = document.elementFromPoint(x, y); if (e && !pop.contains(e)) bad.add(e.tagName.toLowerCase() + '.' + (e.className.baseVal ?? e.className)); }
  return [...bad]; }"""


def covered(page, where: str) -> list[str]:
    """An open menu must be on top: anything drawn over any point of it is a layering bug."""
    return [f"{where}: menu covered by {', '.join(found)}" for found in [page.evaluate(COVER)] if found]


def extras(page, base: str, shot: Path, size: str, theme: str) -> list[str]:
    """The full state's interactions: side panels, menus, the design system page."""
    problems: list[str] = []
    def snap(name: str) -> None:
        page.wait_for_timeout(250)
        page.screenshot(path=shot / f"full-{name}-{size}.png")
    page.goto(base + "/")
    page.locator("#table tr[data-side]").nth(2).click()
    page.wait_for_selector("#side .pc img")
    snap("card")
    page.keyboard.press("ArrowDown")
    page.wait_for_timeout(300)
    page.keyboard.press("Escape")
    page.goto(base + "/?view=mismatch")
    page.locator("#table tr[data-side]").first.click()
    page.wait_for_selector("#side .pc")
    snap("card-mismatch")
    page.goto(base + "/?view=orders&state=rejected")
    page.locator("#table tr[data-side]").first.click()
    page.wait_for_selector("#side .pc .steps")
    snap("order")
    page.goto(base + "/")
    page.wait_for_selector("#brief .sugg button")
    page.locator("#brief .sugg button").first.click()
    page.wait_for_selector("#brief .hd a")
    snap("ask")
    page.goto(base + "/?view=log")
    page.locator("#table tr[data-side] .st-temporary").first.click()
    page.wait_for_selector("#side .pc .body")
    snap("call")
    for name, button in (("attention", ".status [data-toggle]"), ("sync-menu", ".actions [data-toggle] >> nth=0"),
                         ("more-menu", ".actions [data-toggle] >> nth=1"), ("settings", ".tools .sp + .menu [data-toggle]")):
        page.goto(base + "/")
        page.wait_for_load_state("networkidle")
        page.locator(button).click()
        snap(name)
        problems += covered(page, f"full/{name}/{size}/{theme}")
    page.goto(base + "/")
    page.fill("input.search", "кепка")
    page.wait_for_timeout(700)
    snap("search")
    page.goto(base + "/health")  # same origin, so the design system page loads /static
    page.set_content((ROOT / "docs/design/system.html").read_text(encoding="utf-8").replace("../../apps/dashboard/static/", "/static/"))
    page.wait_for_timeout(200)
    page.screenshot(path=shot / f"system-{size}.png", full_page=True)
    return problems


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else ROOT / "dev" / "design" / "shots")
    for theme in ("light", "dark"):
        (out / theme).mkdir(parents=True, exist_ok=True)
    work = out / "_state"
    problems = []
    states = STATES
    for state in states:
        asyncio.run(build(state, work / state))
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")  # the installed Chrome; Playwright's own build may be missing
        for state in states:
            problems += shoot(state, work / state, out, browser)
        problems += shoot("full", work / "full", out, browser, demo=True)
        browser.close()
    print("\n".join(problems) or "no overflow, no covered menus, no server errors")
    print(f"shots in {out}")


if __name__ == "__main__":
    main()
