"""Fetch U.S. Department of the Treasury daily yield curve CSVs (Public Domain)
and emit data/treasury-yields.json + data/treasury-yields.js for Site A.

Zero third-party dependencies (Python stdlib only).
Source: https://home.treasury.gov/resource-center/data-chart-center/interest-rates/
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
JSON_OUT = DATA_DIR / "treasury-yields.json"
JS_OUT = DATA_DIR / "treasury-yields.js"

TENOR_MAP = [
    ("1M", "1 Mo"),
    ("2M", "2 Mo"),
    ("3M", "3 Mo"),
    ("4M", "4 Mo"),
    ("6M", "6 Mo"),
    ("1Y", "1 Yr"),
    ("2Y", "2 Yr"),
    ("3Y", "3 Yr"),
    ("5Y", "5 Yr"),
    ("7Y", "7 Yr"),
    ("10Y", "10 Yr"),
    ("20Y", "20 Yr"),
    ("30Y", "30 Yr"),
]
TENOR_KEYS = [k for k, _ in TENOR_MAP]

CSV_URL_TPL = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "daily-treasury-rates.csv/{year}/all"
    "?type=daily_treasury_yield_curve&field_tdr_date_value={year}&page&_format=csv"
)


def fetch_year_csv(year: int) -> list[dict]:
    url = CSV_URL_TPL.format(year=year)
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (compatible; MacroPublicDataBot/1.0)",
            "Accept": "text/csv,text/plain,*/*",
        },
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        text = resp.read().decode("utf-8-sig")

    reader = csv.DictReader(io.StringIO(text))
    rows: list[dict] = []
    for raw in reader:
        date_str = (raw.get("Date") or "").strip()
        if not date_str:
            continue
        try:
            d_obj = dt.datetime.strptime(date_str, "%m/%d/%Y").date()
        except ValueError:
            continue

        rates: dict[str, float | None] = {}
        for key, col in TENOR_MAP:
            val_str = (raw.get(col) or "").strip()
            if val_str == "":
                rates[key] = None
            else:
                try:
                    rates[key] = round(float(val_str), 3)
                except ValueError:
                    rates[key] = None

        y10 = rates.get("10Y")
        y2 = rates.get("2Y")
        y3m = rates.get("3M")
        sp_10_2 = round((y10 - y2) * 100, 1) if (y10 is not None and y2 is not None) else None
        sp_10_3m = round((y10 - y3m) * 100, 1) if (y10 is not None and y3m is not None) else None

        rows.append(
            {
                "date": d_obj.isoformat(),
                "rates": rates,
                "spread_10y_2y": sp_10_2,
                "spread_10y_3m": sp_10_3m,
            }
        )
    return rows


def main() -> int:
    cur_year = dt.datetime.now(dt.timezone.utc).year
    years = [cur_year - 1, cur_year]
    by_date: dict[str, dict] = {}
    counts: dict[str, int] = {}

    for yr in years:
        try:
            yr_rows = fetch_year_csv(yr)
            counts[str(yr)] = len(yr_rows)
            for row in yr_rows:
                by_date[row["date"]] = row
            print(f"Fetched {yr}: {len(yr_rows)} rows")
        except Exception as exc:  # pragma: no cover - network dependent
            print(f"WARN: failed to fetch {yr}: {exc}", file=sys.stderr)
            counts[str(yr)] = 0

    rows = [by_date[d] for d in sorted(by_date.keys())]
    if not rows:
        if JSON_OUT.exists():
            print("[WARN] No new Treasury rows fetched; keeping cached data.", file=sys.stderr)
            return 0
        print("ERROR: No U.S. Treasury yield rows fetched.", file=sys.stderr)
        return 1

    latest = rows[-1]
    prev = rows[-2] if len(rows) >= 2 else None

    payload = {
        "meta": {
            "source": "U.S. Department of the Treasury",
            "source_url": "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/",
            "license": "Public Domain (U.S. Government Work)",
            "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "years": years,
            "year_counts": counts,
            "row_count": len(rows),
            "tenors": TENOR_KEYS,
            "latest_date": latest["date"],
            "prev_date": prev["date"] if prev else None,
        },
        "latest": latest,
        "prev": prev,
        "history": rows,
    }

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    json_text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    JSON_OUT.write_text(json_text, encoding="utf-8")
    JS_OUT.write_text(f"window.__TREASURY_YIELDS__ = {json_text};\n", encoding="utf-8")
    print(
        f"Wrote {JSON_OUT.name} & {JS_OUT.name} ({len(rows)} rows, latest={latest['date']}, "
        f"10Y={latest['rates'].get('10Y')}%, 10Y-2Y={latest['spread_10y_2y']}bp)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
