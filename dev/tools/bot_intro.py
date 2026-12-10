"""The picture the Telegram bot sends with /start (round 11, "Brand"): square, readable at phone size, no text under 44 px.
Usage: .venv/bin/python dev/tools/bot_intro.py   writes apps/dashboard/static/bot-intro.png (served at /static/bot-intro.png)."""

from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
MARK = """<svg viewBox="0 0 512 512"><g fill="none" stroke="#fff" stroke-width="30" stroke-linejoin="round">
<path d="M236 166l100 54v112l-100 54-100-54V220z"/><path d="M136 220l100 54 100-54M236 274v112"/></g>
<path fill="#fff" d="M372 104l13 38 38 13-38 13-13 38-13-38-38-13 38-13z"/></svg>"""
PAGE = f"""<!doctype html><meta charset="utf-8"><style>
* {{ box-sizing: border-box; margin: 0; }}
body {{ width: 1080px; height: 1080px; overflow: hidden; position: relative; font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
  -webkit-font-smoothing: antialiased; color: #fff; }}
.sky {{ position: absolute; inset: 0; background: radial-gradient(620px 520px at 88% 8%, rgb(244 114 182 / .55), transparent 70%),
  radial-gradient(700px 600px at 0% 100%, rgb(56 189 248 / .55), transparent 70%), radial-gradient(900px 700px at 30% 20%, #6d28d9, transparent 75%),
  linear-gradient(150deg, #5b21b6, #1d4ed8); }}
.grain {{ position: absolute; inset: 0; opacity: .18; background-image: radial-gradient(rgb(255 255 255 / .5) 1px, transparent 1.4px);
  background-size: 26px 26px; -webkit-mask-image: linear-gradient(180deg, #000, transparent 70%); }}
.wrap {{ position: relative; height: 100%; padding: 104px 96px 96px; display: flex; flex-direction: column; }}
.badge {{ width: 196px; height: 196px; border-radius: 56px; background: rgb(255 255 255 / .16); border: 2px solid rgb(255 255 255 / .35);
  display: grid; place-items: center; box-shadow: 0 30px 60px -20px rgb(20 10 60 / .5), inset 0 2px 0 rgb(255 255 255 / .25); }}
.badge svg {{ width: 132px; height: 132px; }}
h1 {{ font-size: 136px; letter-spacing: -.035em; line-height: .95; margin-top: 64px; text-shadow: 0 6px 30px rgb(20 10 60 / .35); }}
p {{ font-size: 68px; font-weight: 700; line-height: 1.12; letter-spacing: -.01em; margin-top: 36px; text-shadow: 0 3px 18px rgb(20 10 60 / .45); }}
.chips {{ margin-top: auto; display: flex; gap: 18px; }}
.chips span {{ font: 700 44px ui-monospace, "SF Mono", Menlo, monospace; color: #3b0f8c; background: #fff; border-radius: 999px; padding: 18px 34px;
  box-shadow: 0 16px 30px -14px rgb(20 10 60 / .6); }}
</style><div class="sky"></div><div class="grain"></div>
<div class="wrap"><div class="badge">{MARK}</div><h1>Stock Helper</h1><p>WB и Ozon под контролем<br>прямо в Telegram</p>
<div class="chips"><span>CP-0173</span><span>/last</span><span>/orders</span></div></div>"""


def main() -> None:
    out = ROOT / "apps/dashboard/static/bot-intro.png"
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1080, "height": 1080})
        page.set_content(PAGE)
        page.screenshot(path=out)
        browser.close()
    print(f"wrote {out} ({out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
