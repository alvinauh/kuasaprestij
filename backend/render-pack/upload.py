"""Upload approved images from final/ to a public Supabase Storage bucket.

    SUPABASE_URL=... SUPABASE_SERVICE_KEY=... python upload.py [--bucket sejarah-quest]

Use the service-role key (not the anon key). Creates the bucket if it is missing. Needs: pip install requests
"""
import argparse
import os
from pathlib import Path

import requests

ap = argparse.ArgumentParser()
ap.add_argument("--bucket", default="sejarah-quest")
b = ap.parse_args().bucket
url, key = os.environ["SUPABASE_URL"].rstrip("/"), os.environ["SUPABASE_SERVICE_KEY"]
H = {"Authorization": f"Bearer {key}", "apikey": key}
requests.post(f"{url}/storage/v1/bucket", headers=H, json={"id": b, "name": b, "public": True})  # 4xx if it exists: fine
for p in sorted((Path(__file__).parent / "final").glob("*.png")):
    r = requests.post(f"{url}/storage/v1/object/{b}/{p.name}", headers={**H, "x-upsert": "true", "Content-Type": "image/png"},
                      data=p.read_bytes())
    print(p.name, r.status_code, "" if r.ok else r.text[:120])
print(f"public base: {url}/storage/v1/object/public/{b}/")
