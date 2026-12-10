"""The picture the Telegram bot sends with /start: what it does and what an answer looks like.
Usage: .venv/bin/python dev/tools/bot_intro.py   writes apps/dashboard/static/bot-intro.png (served at /static/bot-intro.png)."""

from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
AVATAR = """<svg viewBox="0 0 512 512"><defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#7c3aed"/>
<stop offset="1" stop-color="#2563eb"/></linearGradient></defs><rect width="512" height="512" rx="256" fill="url(#g)"/>
<g fill="none" stroke="#fff" stroke-width="22" stroke-linejoin="round"><path d="M236 176l96 52v108l-96 52-96-52V228z"/>
<path d="M140 228l96 52 96-52M236 280v108"/></g><path fill="#fff" d="M352 126l10 29 29 10-29 10-10 29-10-29-29-10 29-10z"/></svg>"""
ROWS = [("L", "27", "✓", "файл 30"), ("M", "11", "✓", ""), ("XL", "38", "✓", ""), ("XXL", "96", "✓", "")]
PAGE = f"""<!doctype html><html><head><meta charset="utf-8"><style>
* {{ box-sizing: border-box; margin: 0; }}
body {{ width: 1280px; height: 640px; font: 15px system-ui, -apple-system, "Segoe UI", sans-serif; color: #1f2430;
  background: radial-gradient(900px 500px at 0% 0%, #efe9ff, transparent), radial-gradient(800px 500px at 100% 100%, #e6efff, transparent), #f8f8fb;
  display: grid; grid-template-columns: 1fr 520px; gap: 56px; padding: 40px 72px; align-items: center; }}
.who {{ display: flex; gap: 18px; align-items: center; margin-bottom: 26px; }} .who svg {{ width: 84px; height: 84px; }}
h1 {{ font-size: 46px; letter-spacing: -.02em; }} .tag {{ color: #6b6f7b; font-size: 19px; margin-top: 4px; }}
.lead {{ font-size: 24px; line-height: 1.4; margin-bottom: 28px; max-width: 560px; }}
.step {{ display: flex; gap: 14px; align-items: baseline; font-size: 19px; margin: 12px 0; }}
.step code {{ font: 600 17px ui-monospace, Menlo, monospace; color: #5b21b6; background: #efe9ff; border-radius: 6px; padding: 3px 9px; min-width: 112px; text-align: center; }}
.note {{ margin-top: 30px; color: #8a8e99; font-size: 15px; }}
.chat {{ background: #fff; border-radius: 22px; padding: 20px 22px; box-shadow: 0 30px 60px -28px rgb(60 40 140 / .45); }}
.me {{ margin-left: auto; width: fit-content; background: #e3f2ff; border-radius: 16px 16px 4px 16px; padding: 9px 14px; font-size: 17px; margin: 0 0 10px auto; }} .bot + .me {{ margin-top: 16px; }}
.bot {{ background: #f4f4f7; border-radius: 16px 16px 16px 4px; padding: 14px 16px; font-size: 16px; }}
.bot b {{ font-size: 17px; }} pre {{ font: 16px/1.55 ui-monospace, Menlo, monospace; margin-top: 8px; }}
.ok {{ color: #2f7d4f; }} .dim {{ color: #8a8e99; }}
.keys {{ display: grid; grid-template-columns: 1fr 1fr; gap: 8px; margin-top: 12px; }}
.keys span {{ background: #f0edfb; color: #5b21b6; border-radius: 10px; text-align: center; padding: 9px; font-size: 15px; font-weight: 600; }}
</style></head><body>
<div><div class="who">{AVATAR}<div><h1>Stock Helper</h1><div class="tag">остатки и заказы WB и Ozon · демо</div></div></div>
<p class="lead">Остатки по размерам, итог синхронизации и задания с маркировкой прямо в Telegram.</p>
<div class="step"><code>CP-0173</code>артикул или баркод: остатки по размерам</div>
<div class="step"><code>/last</code>итог синхронизации, подробности по кнопке</div>
<div class="step"><code>/orders</code>задания WB и коды маркировки</div>
<div class="step"><code>/ask</code>вопрос ИИ-ассистенту по данным</div>
<p class="note">Данные тестовые, с Wildberries и Ozon проект не связан</p></div>
<div class="chat"><div class="me">CP-0173</div><div class="bot"><b>CP-0173</b> Кепка бежевая · Север
<pre>{"".join(f'{s:<4} {n:>3}  <span class="ok">{c}</span>  <span class="dim">{f}</span>' + chr(10) for s, n, c, f in ROWS).rstrip()}</pre></div>
<div class="me">/last</div><div class="bot">✅ <b>Синхронизация 09:30 UTC</b>
<pre>      ушло  нет  ⚠
WB    1 211   49  0
Ozon  1 174   86  0</pre></div>
<div class="keys"><span>WB подробно</span><span>Ozon подробно</span></div></div>
</body></html>"""


def main() -> None:
    out = ROOT / "apps/dashboard/static/bot-intro.png"
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1280, "height": 640}, device_scale_factor=1.5)
        page.set_content(PAGE)
        page.screenshot(path=out)
        browser.close()
    print(f"wrote {out} ({out.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
