"""Screenshots of every HTML mock in a folder at 1440x900, light and dark, next to the mocks in shots/.
Prints page errors and horizontal overflow for each. Usage: .venv/bin/python dev/tools/shoot_mocks.py <mocks-dir> [name-prefix]"""

import sys
from pathlib import Path

from playwright.sync_api import sync_playwright

folder = Path(sys.argv[1]).resolve()
only = sys.argv[2] if len(sys.argv) > 2 else ""
(folder / "shots").mkdir(exist_ok=True)
bad = 0
with sync_playwright() as p:
    browser = p.chromium.launch(channel="chrome")
    for mock in sorted(folder.glob(f"{only}*.html")):
        for scheme in ("light", "dark"):
            page = browser.new_page(viewport={"width": 1440, "height": 900}, color_scheme=scheme)
            errors: list[str] = []
            page.on("pageerror", lambda e, errors=errors: errors.append(str(e)))
            page.goto(mock.as_uri())
            page.wait_for_timeout(600)
            overflow = page.evaluate("document.documentElement.scrollWidth - innerWidth")
            page.screenshot(path=folder / "shots" / f"{mock.stem}-{scheme}.png")
            bad += bool(errors or overflow > 0)
            print(f"{mock.stem:24} {scheme:5} errors: {errors or 'none'}  overflow: {overflow}px")
            page.close()
    browser.close()
sys.exit(1 if bad else 0)
