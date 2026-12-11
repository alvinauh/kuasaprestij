"""Build out/sheet.html: every rendered variant per asset, click-free review on one page.

Pick a winner per asset by copying it to final/<asset_id>.png (the file name is the asset id).
"""
import json
from pathlib import Path

HERE = Path(__file__).parent
assets = json.loads((HERE / "assets.json").read_text())["assets"]
rows = []
for a in assets:
    imgs = sorted((HERE / "out" / a["id"]).glob("*.png"))
    if imgs:
        cells = "".join(f'<figure><img src="{p.relative_to(HERE / "out")}" height="220"><figcaption>{p.stem}</figcaption></figure>' for p in imgs)
        rows.append(f"<h3>{a['id']} <small>{a['kind']} {a['status']}</small></h3><div class=r>{cells}</div>")
(HERE / "out").mkdir(exist_ok=True)
(HERE / "out" / "sheet.html").write_text(
    "<meta charset=utf-8><style>body{font:14px sans-serif;margin:16px}.r{display:flex;gap:8px;flex-wrap:wrap}figure{margin:0}"
    "figcaption{font-size:11px;color:#666}</style>" + "".join(rows))
print(f"{len(rows)} assets on out/sheet.html")
