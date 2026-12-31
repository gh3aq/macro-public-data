"""Build a clean, physically isolated upload folder for Site A (dist-site-a/).

Only copies pure non-commercial public-data files. Explicitly excludes ib-site/,
ops/, scripts/, .github/, and any hidden/dev artifacts.
"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist-site-a"

PUBLIC_FILES = [
    "index.html",
    "stocks.html",
    "robots.txt",
    "sitemap.xml",
    "data/treasury-yields.json",
    "data/treasury-yields.js",
    "data/metal-stocks.json",
    "data/metal-stocks.js",
]

FORBIDDEN_ENTRIES = {"ib-site", "ops", "scripts", ".github", "toolkit.html", "assets", "zh", "en"}


def main() -> int:
    if DIST.exists():
        shutil.rmtree(DIST)
    DIST.mkdir(parents=True, exist_ok=True)

    missing = []
    for rel in PUBLIC_FILES:
        src = ROOT / rel
        if not src.exists():
            missing.append(rel)
            continue
        dst = DIST / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    if missing:
        print(f"ERROR: Missing required Site A files: {missing}", file=sys.stderr)
        return 1

    top_names = {p.name for p in DIST.iterdir()}
    leaked = top_names & FORBIDDEN_ENTRIES
    if leaked:
        print(f"ERROR: Forbidden entries leaked into dist-site-a/: {leaked}", file=sys.stderr)
        return 1

    all_files = sorted(str(p.relative_to(DIST)).replace("\\", "/") for p in DIST.rglob("*") if p.is_file())
    print(f"Built {DIST} with {len(all_files)} public files:")
    for f in all_files:
        sz = (DIST / f).stat().st_size
        print(f"  - {f} ({sz:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
