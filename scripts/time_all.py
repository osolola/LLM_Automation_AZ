"""Upload every FHX file in data/input to a running `dds serve`, wait for each report and print how long it took.

Usage: uv run dds serve   (in one terminal)   then   uv run python scripts/time_all.py [--url http://127.0.0.1:8000]
No file leaves this machine unless a model switch is on; by default the server calls no model.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path


def call(url: str, data: bytes | None = None, headers: dict | None = None) -> dict:
    req = urllib.request.Request(url, data=data, headers=headers or {}, method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=600) as r:
        return json.loads(r.read())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--input", type=Path, default=Path("data/input"))
    args = ap.parse_args()
    rows = []
    for f in sorted(args.input.glob("*.fhx")):
        t0 = time.monotonic()
        try:
            job = call(f"{args.url}/upload?filename={urllib.parse.quote(f.name)}", f.read_bytes())["job_id"]
        except urllib.error.HTTPError as exc:
            rows.append((f.name, "-", "rejected", f"{exc.code}: {json.loads(exc.read()).get('detail', '')[:70]}", "-"))
            continue
        while True:
            s = call(f"{args.url}/jobs/{job}")
            if s["status"] in ("done", "failed"):
                break
            time.sleep(0.2)
        wall = time.monotonic() - t0
        rows.append((f.name, (s.get("summary") or {}).get("kind", "-"), s["status"], f"{wall:.1f} s", "; ".join(f"{v} {k}" for k, v in (s.get("summary") or {}).get("stats", [])[:3])))
    print(f"{'file':<24}{'kind':<7}{'status':<9}{'time':<10}summary")
    for r in rows:
        print(f"{r[0]:<24}{r[1]:<7}{r[2]:<9}{r[3]:<10}{r[4]}")
    return 0 if all(r[2] == "done" for r in rows) else 1


if __name__ == "__main__":
    sys.exit(main())
