"""Render assets.json through a local ComfyUI (run this on the machine with the GPU).

    python render.py --pilot                 # the 8 pilot assets only
    python render.py --status ready          # everything that has a final prompt
    python render.py --only archivist_happy  # one asset
    python render.py --dry-run               # print what would be rendered

Resumable: existing out/<id>/s<seed>.png files are skipped. Seeds are fixed per (asset, variant),
so a re-run reproduces the same images. Needs: pip install requests
"""
import argparse
import copy
import hashlib
import json
import time
from pathlib import Path

import requests

HERE = Path(__file__).parent
ap = argparse.ArgumentParser()
ap.add_argument("--server", default="http://127.0.0.1:8188")
ap.add_argument("--workflow", default=str(HERE / "workflow_flux_api.json"))
ap.add_argument("--pilot", action="store_true")
ap.add_argument("--status", default="ready", help="ready | needs-theme | needs-book | all")
ap.add_argument("--only")
ap.add_argument("--steps", type=int)
ap.add_argument("--dry-run", action="store_true")
args = ap.parse_args()

pack = json.loads((HERE / "assets.json").read_text())
style, wf0 = pack["style"], json.loads(Path(args.workflow).read_text())
todo = [a for a in pack["assets"]
        if (a["id"] == args.only if args.only else
            (a["pilot"] if args.pilot else args.status in ("all", a["status"])))]
print(f"{len(todo)} assets, {sum(a['variants'] for a in todo)} images")


def seed_for(asset_id: str, k: int) -> int:
    return int(hashlib.sha256(asset_id.encode()).hexdigest()[:8], 16) * 10 + k


def build(asset, seed):
    wf = copy.deepcopy(wf0)
    for node in wf.values():
        i = node["inputs"]
        for key, val in list(i.items()):
            if val == "__POSITIVE__":
                i[key] = f"{asset['prompt']}, {style['positive']}"
            elif val == "__NEGATIVE__":
                i[key] = style["negative"]
            elif val == "__PREFIX__":
                i[key] = f"skor/{asset['id']}"
        if node["class_type"] == "EmptyLatentImage":
            i["width"], i["height"] = asset["width"], asset["height"]
        if node["class_type"] == "KSampler":
            i["seed"] = seed
            if args.steps:
                i["steps"] = args.steps
    return wf


def run(wf) -> bytes:
    pid = requests.post(f"{args.server}/prompt", json={"prompt": wf}, timeout=30).json()["prompt_id"]
    while True:
        h = requests.get(f"{args.server}/history/{pid}", timeout=30).json()
        if pid in h:
            img = next(iter(h[pid]["outputs"].values()))["images"][0]
            return requests.get(f"{args.server}/view", params=img, timeout=60).content
        time.sleep(1.5)


for a in todo:
    for k in range(a["variants"]):
        seed = seed_for(a["id"], k)
        dest = HERE / "out" / a["id"] / f"s{seed}.png"
        if dest.exists():
            continue
        print(f"{a['id']} v{k + 1}/{a['variants']} seed {seed}", flush=True)
        if args.dry_run:
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(run(build(a, seed)))
print("done")
