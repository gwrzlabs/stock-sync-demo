"""Clicks through the dashboard the way a person would and reports anything broken.

Usage: .venv/bin/python dev/tools/explore.py
At three window sizes and in both themes, on every tab of the full state and on the demo page, it opens every menu
and ticks its checkboxes, opens the first rows' side panels and moves through them with the arrow keys, tries each
filter, searches, and folds the assistant card and asks it a saved question. It never presses a button that writes
(sync, supply, settings forms). After every step it checks for horizontal overflow, an open menu or side panel
that something covers or that runs off the screen, page and console errors, failed requests and 5xx answers. The dark
theme passes put every page section on its own layer, which is how a covered menu showed up in a real browser.
The server's own errors are added at the end. Exits 1 when it finds anything.
"""

import asyncio
import sys
import time
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from dev.tools.shots import FULL_PAGES, ROOT, build, serve

SIZES = ((1280, 800), (1440, 900), (1920, 1080))
LAYERS = """() => {  // each open layer: covered by something else, or past the window's edge
  const out = [], open = [...document.querySelectorAll('.menu.open > .pop')];
  const side = document.querySelector('#side'); if (side && side.offsetWidth && side.innerHTML.trim()) open.push(side);
  for (const el of open) {
    const r = el.getBoundingClientRect(), bad = new Set(), name = el.id ? '#' + el.id : 'menu';
    if (r.left < 0 || r.right > innerWidth + 1) out.push(`${name} runs off the side of the window`);
    if (r.bottom > innerHeight + 1 && el.id !== 'side') out.push(`${name} runs off the bottom of the window`);
    for (let x = r.left + 4; x < Math.min(r.right, innerWidth) - 4; x += 24)
      for (let y = r.top + 4; y < Math.min(r.bottom, innerHeight) - 4; y += 12) {
        const e = document.elementFromPoint(x, y);
        if (e && !el.contains(e)) bad.add(e.tagName.toLowerCase() + (e.id ? '#' + e.id : '') + '.' + (e.className.baseVal ?? e.className));
      }
    if (bad.size) out.push(`${name} covered by ${[...bad].slice(0, 3).join(', ')}`);
  }
  const over = document.documentElement.scrollWidth - innerWidth;
  if (over > 0) out.push(`horizontal overflow ${over}px`);
  return out; }"""


class Explorer:
    def __init__(self, page, label: str):
        self.page, self.label, self.found, self.steps, self.where = page, label, [], 0, ""
        self.layered = "dark" in label
        page.on("pageerror", lambda e: self.note(f"page error: {e}"))
        page.on("console", lambda m: m.type == "error" and self.note(f"console error: {m.text}"))
        page.on("response", lambda r: r.status >= 500 and self.note(f"{r.status} from {r.url}"))
        page.on("requestfailed", lambda r: "ERR_ABORTED" not in (r.failure or "") and self.note(f"request failed: {r.url} {r.failure}"))

    def note(self, problem: str) -> None:
        self.found.append(f"{self.label} {self.where}: {problem}")

    def check(self, where: str) -> None:
        self.where, self.steps = where, self.steps + 1
        self.page.wait_for_timeout(120)
        for problem in self.page.evaluate(LAYERS):
            self.note(problem)

    def visible(self, selector: str):
        return [el for el in self.page.locator(selector).all() if el.is_visible()]

    def tab(self, base: str, name: str, path: str) -> None:
        page = self.page
        page.goto(base + path)
        page.wait_for_load_state("networkidle")
        if self.layered:  # every section on its own layer, as some browsers and extensions do: menus must still win
            page.add_style_tag(content="body > *, .main > * { will-change: transform; }")
        self.check(name)
        for i, toggle in enumerate(self.visible("[data-toggle]")):
            toggle.click()
            self.check(f"{name}, menu {i + 1}")
            for j, box in enumerate(self.visible(".menu.open .pop input[type=checkbox]:not([disabled])")):
                if box.evaluate("b => !b.closest('form[method=post]')"):
                    box.click()
                    self.check(f"{name}, menu {i + 1}, checkbox {j + 1}")
                    box.click()
            page.keyboard.press("Escape")
        for i, row in enumerate(self.visible("#table tr[data-side]")[:2]):
            row.click()
            page.wait_for_selector("#side .pc", timeout=5000)
            self.check(f"{name}, row {i + 1} panel")
            page.keyboard.press("ArrowDown")
            page.wait_for_load_state("networkidle")
            self.check(f"{name}, row {i + 1} panel, arrow down")
            page.keyboard.press("Escape")
        for i, select in enumerate(self.visible(".tools select")):
            values = select.evaluate("s => [...s.options].map(o => o.value)")
            for value in values[1:3]:
                select.select_option(value)
                page.wait_for_load_state("networkidle")
                self.check(f"{name}, filter {i + 1} = {value}")
            select.select_option(values[0])
            page.wait_for_load_state("networkidle")
        page.wait_for_timeout(300)  # the filters' last swap settles first, or the link below is a stale copy
        if (more := page.locator("#table tr.more a").first).count():  # «Показать ещё» keeps the reader's place in the table
            more.scroll_into_view_if_needed()
            before, count = page.evaluate("document.querySelector('#table').scrollTop"), page.locator("#table tbody tr[data-side]").count()
            more.click()
            try:  # the next rows must arrive, or the scroll check below proves nothing
                page.wait_for_function(f"document.querySelectorAll('#table tbody tr[data-side]').length > {count}", timeout=10000)
            except PlaywrightTimeout:
                self.note("«Показать ещё» loaded no new rows")
            page.wait_for_timeout(200)
            if (after := page.evaluate("document.querySelector('#table').scrollTop")) < before - 40:
                self.note(f"«Показать ещё» moved the table from {before:.0f}px to {after:.0f}px")
            self.check(f"{name}, more rows")
        if search := self.visible(".tools input.search"):
            search[0].fill("кепка")
            page.wait_for_timeout(500)
            page.wait_for_load_state("networkidle")
            self.check(f"{name}, search")

    def card(self, base: str) -> None:
        page = self.page
        page.goto(base + "/")
        page.wait_for_load_state("networkidle")
        if fold := self.visible("#brief [data-fold]"):
            fold[0].click()
            self.check("assistant card folded")
            page.locator(".tools .brief-open").click()  # the tools row's «Сводка» brings it back
            self.check("assistant card unfolded")
        if chip := self.visible("#brief .sugg button"):
            chip[0].click()  # the first preset has a saved answer in the full state: no API call
            page.wait_for_selector("#brief .hd a", timeout=5000)
            self.check("assistant answer")
            page.locator("#brief .hd a").click()
            page.wait_for_selector("#brief .hd small", timeout=5000)
            self.check("assistant summary again")


def main() -> int:
    work = ROOT / "dev/design/explore"
    asyncio.run(build("full", work / "full"))
    started, found, steps = time.time(), [], 0
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        for demo, pages in ((False, FULL_PAGES), (True, {"main": "/", "orders": "/?view=orders"})):
            with serve(work / "full", demo, key=not demo) as (base, errors):
                for (w, h), theme in ((s, t) for s in SIZES for t in ("light", "dark")):
                    page = browser.new_page(viewport={"width": w, "height": h}, color_scheme=theme)
                    explorer = Explorer(page, f"{'demo' if demo else 'full'} {w}x{h} {theme}")
                    for name, path in pages.items():
                        explorer.tab(base, name, path)
                    explorer.card(base)
                    found += explorer.found
                    steps += explorer.steps
                    page.close()
            found += [f"{'demo' if demo else 'full'} server: {line}" for line in errors]
        browser.close()
    found = list(dict.fromkeys(found))
    print("\n".join(found) or "nothing broken")
    print(f"{steps} checks in {time.time() - started:.0f} s")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
