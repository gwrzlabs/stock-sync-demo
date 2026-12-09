"""Report diagrams: boxes with a one-line
subtitle, labelled arrows, a step and control table under, one "done when" rule at the bottom.
Each Fig renders twice: inline in the report page, and as a standalone .svg that a README or a pull request shows
as an image (GitHub strips inline <svg> and <style> from markdown, but shows .svg files)."""
import re
from html import escape
from typing import ClassVar

H = 60  # box height
CSS = """
.page{--wb:#7a2fc4;--ozon:#1f5fff}@media (prefers-color-scheme:dark){.page{--wb:#c08bff;--ozon:#7aa2ff}}
.mp{font-weight:600}.mp-wb{color:var(--wb)}.mp-ozon{color:var(--ozon)}
.page code{color:inherit;background:var(--gray-bg);border-radius:4px;padding:1px 5px;font-size:.88em}
.dg{margin:0 0 34px;--dg-hl:#c4332e}
.dg-head{display:flex;align-items:flex-start;gap:12px;margin-bottom:10px}.dg-head h4{margin:0;font-size:18px}
.dg-head p{margin:2px 0 0;color:var(--muted);font-size:14px}
.dg-status{margin-left:auto;font-size:12px;padding:2px 9px;border-radius:999px;background:var(--gray-bg);white-space:nowrap}
.dg-svg{width:100%;height:auto;display:block;color:var(--ink,#37352f);font-family:var(--f-ui,system-ui)}
.dg-t{width:100%;border-collapse:collapse;margin-top:14px;font-size:14px}
.dg-t th{text-align:left;font-weight:500;background:var(--gray-bg);padding:6px 10px}
.dg-t td{padding:6px 10px;border-bottom:1px solid var(--line);vertical-align:top}.dg-t td:first-child{width:130px;white-space:nowrap}
.dg-rule{margin:10px 0 0;font-size:14px}.dg figcaption{margin-top:6px;font-size:13px;color:var(--muted)}
"""


def scoped(css: str) -> str:
    """A <style> inside inline svg applies to the whole page, so the page copy gets every rule under .dg-svg."""
    return "}".join(f".dg-svg {r.strip()}" if r.strip() else r for r in css.split("}"))
# Shared by the inline and the standalone svg. The standalone one sets its own colours, with a dark variant.
SVG_CSS = """rect{stroke-width:1.2}polyline{stroke-width:1.1}rect.hl,polyline.hl{stroke:var(--dg-hl)}
.bt{font-size:14px;font-weight:500;fill:currentColor}.bs,.al{fill:var(--muted,#787774)}.bs{font-size:11.5px}.al{font-size:11px}
text{stroke:none}text.hl{fill:var(--dg-hl)}text.mp-wb{fill:var(--wb)}text.mp-ozon{fill:var(--ozon)}rect.mp-wb{stroke:var(--wb)}rect.mp-ozon{stroke:var(--ozon)}.mk{fill:currentColor}.mk.hl{fill:var(--dg-hl);stroke:none}"""
STANDALONE = """svg{color:#37352f;--muted:#787774;--dg-hl:#c4332e;--wb:#7a2fc4;--ozon:#1f5fff;font-family:system-ui,-apple-system,sans-serif}
@media (prefers-color-scheme:dark){svg{color:#e6e6e3;--muted:#9b9a97;--dg-hl:#ff6b63;--wb:#c08bff;--ozon:#7aa2ff}}"""


class Fig:
    made: ClassVar[list["Fig"]] = []

    def __init__(self, key: str, w: int, h: int):
        self.key, self.w, self.h, self.parts, self.claim = key, w, h, [], ""
        Fig.made.append(self)

    def box(self, x, y, w, title, sub="", hl=False, dash=False, mark=""):
        """mark: a name from the report's MARKS (a marketplace), which colours the title."""
        cls = "hl" if hl else f"mp-{mark}" if mark else ""
        dashed = ' stroke-dasharray="4 3"' if dash else ""
        self.parts.append(f'<rect class="{cls}" x="{x}" y="{y}" width="{w}" height="{H}" fill="none" stroke="currentColor"{dashed}/>'
                          f'<text class="bt {cls}" x="{x + w / 2}" y="{y + (25 if sub else 35)}" text-anchor="middle">{escape(title)}</text>')
        if sub:
            self.parts.append(f'<text class="bs" x="{x + w / 2}" y="{y + 44}" text-anchor="middle">{escape(sub)}</text>')

    def arrow(self, pts, label="", at=None, anchor="middle", hl=False, dash=False):
        d = " ".join(f"{x},{y}" for x, y in pts)
        dashed = ' stroke-dasharray="4 3"' if dash else ""
        self.parts.append(f'<polyline class="{"hl" if hl else ""}" points="{d}" fill="none" stroke="currentColor" '
                          f'marker-end="url(#{self.key}-a{"h" if hl else ""})"{dashed}/>')
        if label:
            x, y = at or ((pts[0][0] + pts[-1][0]) / 2, pts[0][1] - 7)
            self.parts.append(f'<text class="al {"hl" if hl else ""}" x="{x}" y="{y}" text-anchor="{anchor}">{escape(label)}</text>')

    def svg(self, standalone=False):
        def marker(i, cls):
            return (f'<marker id="{self.key}-{i}" viewBox="0 0 8 8" refX="7.5" refY="4" markerWidth="7" markerHeight="7" '
                    f'orient="auto-start-reverse"><path class="{cls}" d="M0,0 L8,4 L0,8 z"/></marker>')
        style = f"<style>{STANDALONE}{SVG_CSS}</style>" if standalone else ""
        ns = ' xmlns="http://www.w3.org/2000/svg"' if standalone else ""
        return (f'<svg{ns} class="dg-svg" viewBox="0 0 {self.w} {self.h}" role="img" aria-label="{escape(self.claim)}">'
                f'{style}<defs>{marker("a", "mk")}{marker("ah", "mk hl")}</defs>{"".join(self.parts)}</svg>')


SKIP = re.compile(r"(<(svg|code|style|textarea)\b.*?</\2>|<[^>]+>)", re.DOTALL)


def marks(html: str, names: dict[str, str]) -> str:
    """Colours each listed name (WB, Ozon) in the page's text, not inside tags, code, svg or styles."""
    if not names:
        return html
    word = re.compile(r"\b(" + "|".join(map(re.escape, names)) + r")\b")
    parts = SKIP.split(html)
    out, i = [], 0
    while i < len(parts):
        out.append(word.sub(lambda m: f'<span class="mp mp-{names[m[1]]}">{m[1]}</span>', parts[i]))
        if i + 1 < len(parts):
            out.append(parts[i + 1])
        i += 3
    return "".join(out)


def md(text: str) -> str:
    """Escaped text, with `identifiers` in backticks shown as code."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", escape(text))


def figure(fig: Fig, title: str, sub: str, claim: str, rows: list[tuple[str, str]], rule: str, status: str) -> str:
    fig.claim = claim.replace("`", "")
    table = "".join(f"<tr><td>{escape(a)}</td><td>{md(b)}</td></tr>" for a, b in rows)
    return (f'<figure class="dg" id="{fig.key}"><div class="dg-head"><div><h4>{escape(title)}</h4><p>{escape(sub)}</p></div>'
            f'<span class="dg-status">{escape(status)}</span></div>{fig.svg()}'
            f'<table class="dg-t"><thead><tr><th>Step</th><th>Control</th></tr></thead><tbody>{table}</tbody></table>'
            f'<p class="dg-rule">{md(rule)}</p><figcaption>{md(claim)}</figcaption></figure>')
