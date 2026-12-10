"""Builds one implementation report: docs/reports/<name>/report.py -> page.html and one .svg per diagram beside it.
Run from the project root: python3 dev/tools/report/build.py docs/reports/<name>
report.py sets TITLE and BODY (HTML; figures from dev/tools/report/diagram.py). The page goes through the round-page
builder, so questions to the owner get pick buttons and the answer pen."""
import runpy
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from dev.tools.report.diagram import CSS, SVG_CSS, Fig, marks, scoped

folder = Path(sys.argv[1]).resolve()
ns = runpy.run_path(str(folder / "report.py"))
for old in folder.glob("*.svg"):
    old.unlink()
for fig in Fig.made:
    (folder / f"{fig.key}.svg").write_text(fig.svg(standalone=True) + "\n")
with tempfile.TemporaryDirectory() as tmp:
    body = Path(tmp) / "body.html"
    body.write_text(f"<style>{CSS}{scoped(SVG_CSS)}</style>\n{marks(ns['BODY'], ns.get('MARKS', {}))}")
    subprocess.run(["node", str(ROOT / "dev/tools/round-page/design.mts"), str(body), tmp, "--title", ns["TITLE"]], check=True,
                   stdout=subprocess.DEVNULL)
    shutil.copy(Path(tmp) / "preview.html", folder / "page.html")
print(f"wrote {folder.relative_to(ROOT)}/page.html and {len(Fig.made)} svg")
