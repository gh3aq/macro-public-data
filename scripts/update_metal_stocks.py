#!/usr/bin/env python3
"""
Global Precious Metals Inventory Collector
Sources (100% public & real, zero fabricated data):
  1. COMEX Gold & Silver Vault Stocks (CME daily XLS reports) -> incremental daily history
  2. LBMA London Vault Holdings (official monthly XLSX, 2016-present)
  3. SPDR Gold Shares (GLD) & MiniShares (GLDM) daily AUM (SSGA XLSX) + Yahoo Finance GC=F 1D close
     -> derived implied physical gold holdings (~2Y daily)
  4. iShares Gold Trust (IAU) & Silver Trust (SLV) exact Tonnes/Ounces in Trust -> incremental daily history
  5. SHFE Shanghai Gold & Silver official daily warehouse warrants (shfe.com.cn) -> daily history with 30D/1Y backfill
  6. Regional Market Premiums (NY COMEX, London Spot, China SHFE, India IBJA) converted via ECB FX (Frankfurter)
  7. Central Bank Official Gold Reserves (IMF IFS via DBnomics API, 15 major central banks, 10Y monthly)

Outputs:
  - data/metal-stocks.json
  - data/metal-stocks.js   (window.__METAL_STOCKS__ = ...; for zero-server local file:// preview)
"""

from __future__ import annotations

import datetime as dt
import html as html_lib
import io
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import openpyxl
import requests
import xlrd

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
JSON_OUT = DATA_DIR / "metal-stocks.json"
JS_OUT = DATA_DIR / "metal-stocks.js"

OZ_PER_TONNE = 32150.7466
TONNES_PER_MOZ = 31.1034768

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
HEADERS = {"User-Agent": UA, "Accept": "*/*"}

CENTRAL_BANKS = [
    ("US", "美国", "United States"),
    ("DE", "德国", "Germany"),
    ("IT", "意大利", "Italy"),
    ("FR", "法国", "France"),
    ("RU", "俄罗斯", "Russia"),
    ("CN", "中国", "China"),
    ("CH", "瑞士", "Switzerland"),
    ("IN", "印度", "India"),
    ("JP", "日本", "Japan"),
    ("NL", "荷兰", "Netherlands"),
    ("TR", "土耳其", "Türkiye"),
    ("PL", "波兰", "Poland"),
    ("PT", "葡萄牙", "Portugal"),
    ("GB", "英国", "United Kingdom"),
    ("KZ", "哈萨克斯坦", "Kazakhstan"),
]


def load_existing() -> dict[str, Any]:
    if JSON_OUT.exists():
        try:
            return json.loads(JSON_OUT.read_text(encoding="utf-8"))
        except Exception as exc:
            print(f"[WARN] Could not parse existing JSON: {exc}", file=sys.stderr)
    return {}


def fetch_bytes(url: str, timeout: int = 20, prefer_node: bool = False) -> bytes:
    """Fetch binary bytes via Node fetch (bypasses some Akamai TLS blocks) or Python requests."""
    if prefer_node and shutil.which("node"):
        script = (
            "const u=process.argv[1];"
            "fetch(u,{headers:{'User-Agent':process.argv[2]}})"
            ".then(async r=>{if(!r.ok)throw new Error('HTTP '+r.status);"
            "const b=Buffer.from(await r.arrayBuffer());process.stdout.write(b);})"
            ".catch(e=>{console.error(e.message);process.exit(1);});"
        )
        proc = subprocess.run(
            ["node", "-e", script, url, UA],
            capture_output=True,
            timeout=timeout + 5,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout
        print(f"[WARN] Node fetch failed for {url}: {proc.stderr.decode('utf-8', 'ignore').strip()}")
    r = requests.get(url, headers=HEADERS, timeout=timeout)
    r.raise_for_status()
    return r.content


def parse_mdy_date(text: str) -> str | None:
    m = re.search(r"(\d{1,2})/(\d{1,2})/(\d{4})", text)
    if not m:
        return None
    mm, dd, yyyy = int(m.group(1)), int(m.group(2)), int(m.group(3))
    return f"{yyyy:04d}-{mm:02d}-{dd:02d}"


def merge_by_date(existing: list[dict[str, Any]], new_items: list[dict[str, Any]], key: str = "date") -> list[dict[str, Any]]:
    by_k: dict[str, dict[str, Any]] = {}
    for row in existing or []:
        if row.get(key):
            by_k[str(row[key])] = row
    for row in new_items or []:
        if row.get(key):
            by_k[str(row[key])] = row
    return [by_k[k] for k in sorted(by_k.keys())]


def to_float(val: Any) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", "")
    if not s or s in ("-", "NA", "N/A"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_comex_xls(raw: bytes, metal: str) -> dict[str, Any]:
    if not raw.startswith(b"\xd0\xcf\x11\xe0"):
        raise ValueError(f"Non-XLS response for COMEX {metal}: {raw[:120]!r}")
    wb = xlrd.open_workbook(file_contents=raw)
    sh = wb.sheet_by_index(0)

    report_date = None
    activity_date = None
    totals: dict[str, list[float | None]] = {}

    for r in range(sh.nrows):
        cells = [sh.cell_value(r, c) for c in range(sh.ncols)]
        joined = " ".join(str(x).strip() for x in cells if str(x).strip())
        upper = joined.upper()
        if "REPORT DATE:" in upper and not report_date:
            report_date = parse_mdy_date(joined)
        if "ACTIVITY DATE:" in upper and not activity_date:
            activity_date = parse_mdy_date(joined)

        for label in ("TOTAL REGISTERED", "TOTAL ELIGIBLE", "COMBINED TOTAL"):
            if upper.startswith(label) or any(str(c).strip().upper() == label for c in cells):
                nums = [to_float(c) for c in cells if to_float(c) is not None]
                # Standard CME columns: Prev Total, Received, Withdrawn, Net Change, Adjustment, Total Today
                if len(nums) >= 6:
                    totals[label] = nums[-6:]
                elif len(nums) >= 1:
                    totals[label] = [None, None, None, None, None, nums[-1]]

    if "TOTAL REGISTERED" not in totals or "TOTAL ELIGIBLE" not in totals:
        raise ValueError(f"Missing TOTAL REGISTERED/ELIGIBLE rows in COMEX {metal}")

    reg_today = totals["TOTAL REGISTERED"][-1] or 0.0
    reg_chg = totals["TOTAL REGISTERED"][3] or 0.0
    eli_today = totals["TOTAL ELIGIBLE"][-1] or 0.0
    eli_chg = totals["TOTAL ELIGIBLE"][3] or 0.0
    comb = totals.get("COMBINED TOTAL")
    tot_today = comb[-1] if comb and comb[-1] is not None else reg_today + eli_today
    tot_chg = comb[3] if comb and comb[3] is not None else reg_chg + eli_chg

    date_key = activity_date or report_date or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
    return {
        "date": date_key,
        "report_date": report_date or date_key,
        "registered_oz": round(reg_today, 2),
        "eligible_oz": round(eli_today, 2),
        "total_oz": round(tot_today, 2),
        "registered_t": round(reg_today / OZ_PER_TONNE, 3),
        "eligible_t": round(eli_today / OZ_PER_TONNE, 3),
        "total_t": round(tot_today / OZ_PER_TONNE, 3),
        "reg_chg_oz": round(reg_chg, 2),
        "eli_chg_oz": round(eli_chg, 2),
        "tot_chg_oz": round(tot_chg, 2),
    }


def fetch_comex(existing_exchanges: dict[str, Any]) -> dict[str, Any]:
    out = {
        "comex_gold": existing_exchanges.get("comex_gold") or {"name": "COMEX Gold", "unit": "oz", "history": []},
        "comex_silver": existing_exchanges.get("comex_silver") or {"name": "COMEX Silver", "unit": "oz", "history": []},
    }
    for key, url, label in (
        ("comex_gold", "https://www.cmegroup.com/delivery_reports/Gold_Stocks.xls", "Gold"),
        ("comex_silver", "https://www.cmegroup.com/delivery_reports/Silver_stocks.xls", "Silver"),
    ):
        try:
            raw = fetch_bytes(url, prefer_node=True)
            rec = parse_comex_xls(raw, label)
            hist = merge_by_date(out[key].get("history", []), [rec], key="date")
            out[key] = {
                "name": f"COMEX {label}",
                "source": url,
                "frequency": "daily",
                "latest": hist[-1],
                "history": hist,
            }
            print(f"[OK] COMEX {label}: {rec['date']} total={rec['total_oz']:,.0f} oz ({rec['total_t']:.2f} t) reg={rec['registered_oz']:,.0f} oz (pts={len(hist)})")
        except Exception as exc:
            print(f"[WARN] COMEX {label} failed, keeping cached data: {exc}", file=sys.stderr)
    return out


def fetch_lbma(existing_lbma: dict[str, Any] | None) -> dict[str, Any]:
    base_url = "https://www.lbma.org.uk/prices-and-data/london-vault-data"
    try:
        page = fetch_bytes(base_url, prefer_node=True).decode("utf-8", "ignore")
        m = (
            re.search(r'https?://[^"\'\s]+LBMA-London-Vault-Holdings-Data[^"\'\s]+\.xlsx', page, re.I)
            or re.search(r'/downloads/LBMA-London-Vault-Holdings-Data[^"\'\s]+\.xlsx', page, re.I)
        )
        if not m:
            raise ValueError("Could not locate LBMA XLSX download URL")
        xlsx_url = m.group(0)
        if xlsx_url.startswith("/"):
            xlsx_url = "https://www.lbma.org.uk" + xlsx_url

        raw = fetch_bytes(xlsx_url, prefer_node=True)
        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
        sh = wb[wb.sheetnames[0]]

        rows_out = []
        for idx, row in enumerate(sh.iter_rows(values_only=True), start=1):
            if idx < 4 or not row or row[0] is None:
                continue
            dval = row[0]
            if isinstance(dval, (dt.datetime, dt.date)):
                ym = dval.strftime("%Y-%m")
            else:
                ms = re.search(r"(\d{4})-(\d{2})", str(dval))
                if not ms:
                    continue
                ym = f"{ms.group(1)}-{ms.group(2)}"
            g_koz = to_float(row[1]) if len(row) > 1 else None
            s_koz = to_float(row[2]) if len(row) > 2 else None
            if g_koz is None and s_koz is None:
                continue
            rows_out.append({
                "date": ym,
                "gold_moz": round(g_koz / 1000.0, 3) if g_koz is not None else None,
                "gold_t": round((g_koz * 1000.0) / OZ_PER_TONNE, 2) if g_koz is not None else None,
                "silver_moz": round(s_koz / 1000.0, 3) if s_koz is not None else None,
                "silver_t": round((s_koz * 1000.0) / OZ_PER_TONNE, 2) if s_koz is not None else None,
            })
        wb.close()
        hist = merge_by_date([], rows_out, key="date")
        if not hist:
            raise ValueError("Parsed 0 rows from LBMA XLSX")
        print(f"[OK] LBMA Vaults: {len(hist)} months ({hist[0]['date']} .. {hist[-1]['date']}), Au={hist[-1]['gold_t']}t, Ag={hist[-1]['silver_t']}t")
        return {
            "name": "LBMA London Vaults",
            "source": xlsx_url,
            "frequency": "monthly",
            "latest": hist[-1],
            "history": hist,
        }
    except Exception as exc:
        print(f"[WARN] LBMA failed, keeping cached data: {exc}", file=sys.stderr)
        return existing_lbma or {"name": "LBMA London Vaults", "frequency": "monthly", "history": []}


def fetch_yahoo_gold_closes() -> dict[str, float]:
    """Fetch 2Y daily COMEX gold futures (GC=F) closes from Yahoo Finance (replaces CNBC)."""
    url = "https://query1.finance.yahoo.com/v8/finance/chart/GC=F?interval=1d&range=2y"
    r = requests.get(url, headers=HEADERS, timeout=20)
    r.raise_for_status()
    data = r.json()
    res = ((data.get("chart") or {}).get("result") or [None])[0]
    if not res:
        raise ValueError("Empty Yahoo Finance GC=F chart result")
    timestamps = res.get("timestamp") or []
    quotes = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    closes = quotes.get("close") or []
    out: dict[str, float] = {}
    for ts, c in zip(timestamps, closes):
        if ts is None or c is None:
            continue
        cv = to_float(c)
        if cv is None or cv <= 0:
            continue
        ymd = dt.datetime.fromtimestamp(int(ts), tz=dt.timezone.utc).strftime("%Y-%m-%d")
        out[ymd] = round(cv, 4)
    return out


def parse_shfe_stock_html(html_text: str, metal: str) -> dict[str, Any] | None:
    """Parse SHFE official dailystock HTML fragment (unit: kg)."""
    rows = re.findall(r"<tr[^>]*>(.*?)</tr>", html_text, re.S | re.I)
    date_m = re.search(r"(\d{4}-\d{2}-\d{2})", html_text)
    date_str = date_m.group(1) if date_m else None

    target_row = None
    fallback_row = None
    for row in rows:
        cells = [
            re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", html_lib.unescape(c))).strip()
            for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S | re.I)
        ]
        if not cells:
            continue
        joined = " ".join(cells)
        if metal == "gold":
            if "上期所指定交割金库" in joined:
                target_row = cells
                break
            if "总计" in joined:
                fallback_row = cells
        else:
            if "总计" in joined:
                target_row = cells
                break

    chosen = target_row or fallback_row
    if not chosen:
        return None
    nums = [to_float(c) for c in chosen if to_float(c) is not None]
    if len(nums) < 2:
        return None
    warrant_kg, chg_kg = nums[-2], nums[-1]
    if warrant_kg is None or chg_kg is None:
        return None
    if not date_str:
        return None
    return {
        "date": date_str,
        "warrant_kg": int(round(warrant_kg)),
        "chg_kg": int(round(chg_kg)),
        "tonnes": round(warrant_kg / 1000.0, 3),
        "moz": round((warrant_kg * 32.1507466) / 1e6, 3),
        "chg_t": round(chg_kg / 1000.0, 3),
        "chg_moz": round((chg_kg * 32.1507466) / 1e6, 3),
    }


def _fetch_shfe_day(date_obj: dt.date, metal: str) -> dict[str, Any] | None:
    code = "au" if metal == "gold" else "ag"
    ymd = date_obj.strftime("%Y%m%d")
    url = f"https://www.shfe.com.cn/data/tradedata/future/stockdata/dailystock_{ymd}/ZH/shfe/{code}.html"
    hdrs = {"User-Agent": UA, "Referer": "https://www.shfe.com.cn/"}
    try:
        r = requests.get(url, headers=hdrs, timeout=12)
        if r.status_code != 200 or not r.text or len(r.text) < 200:
            return None
        return parse_shfe_stock_html(r.text, metal)
    except Exception:
        return None


def _find_shfe_anchor(target: dt.date, metal: str, radius: int = 5) -> dict[str, Any] | None:
    offsets = [0]
    for d in range(1, radius + 1):
        offsets.extend([-d, d])
    for off in offsets:
        cand = target + dt.timedelta(days=off)
        if cand.weekday() >= 5:
            continue
        rec = _fetch_shfe_day(cand, metal)
        if rec:
            return rec
    return None


def fetch_shfe_stocks(existing_exchanges: dict[str, Any]) -> dict[str, Any]:
    """Fetch SHFE official daily gold & silver warehouse warrants with smart 30D/1Y backfill."""
    out: dict[str, Any] = {}
    today = dt.datetime.now(dt.timezone.utc).date()

    for key, metal, label in (
        ("shfe_gold", "gold", "SHFE Gold"),
        ("shfe_silver", "silver", "SHFE Silver"),
    ):
        prev_obj = existing_exchanges.get(key) or {"name": label, "frequency": "daily", "history": []}
        prev_hist = prev_obj.get("history") or []
        new_recs: list[dict[str, Any]] = []

        try:
            # Find latest trading day within past 7 calendar days
            latest_date = None
            latest_rec = None
            for back in range(0, 8):
                cand = today - dt.timedelta(days=back)
                if cand.weekday() >= 5:
                    continue
                rec = _fetch_shfe_day(cand, metal)
                if rec:
                    latest_date = cand
                    latest_rec = rec
                    new_recs.append(rec)
                    break

            if latest_date and latest_rec:
                if len(prev_hist) < 12:
                    # Backfill up to 10 recent trading days before latest
                    found = 0
                    step = 1
                    while found < 10 and step < 22:
                        cand = latest_date - dt.timedelta(days=step)
                        step += 1
                        if cand.weekday() >= 5:
                            continue
                        rec = _fetch_shfe_day(cand, metal)
                        if rec:
                            new_recs.append(rec)
                            found += 1
                    # Backfill ~30D anchor and ~1Y anchor for immediate real deltas
                    for days_back in (30, 365):
                        anchor = _find_shfe_anchor(latest_date - dt.timedelta(days=days_back), metal, radius=5)
                        if anchor:
                            new_recs.append(anchor)

                hist = merge_by_date(prev_hist, new_recs, key="date")
                out[key] = {
                    "name": label,
                    "source": "https://www.shfe.com.cn/reports/tradedata/dailyandweeklydata/",
                    "frequency": "daily",
                    "latest": hist[-1],
                    "history": hist,
                }
                print(
                    f"[OK] {label}: {hist[-1]['date']} {hist[-1]['tonnes']:,.2f} t "
                    f"({hist[-1]['moz']:.2f} Moz, chg={hist[-1]['chg_t']:+.3f} t, pts={len(hist)})"
                )
            else:
                out[key] = prev_obj
                print(f"[WARN] {label}: no recent trading day found, keeping cached data", file=sys.stderr)
        except Exception as exc:
            out[key] = prev_obj
            print(f"[WARN] {label} failed, keeping cached data: {exc}", file=sys.stderr)
    return out


def _fetch_spot_baseline() -> tuple[dict[str, float | None], str]:
    """Fetch London/Western spot baseline (USD/oz) from Gold-API with Swissquote fallback."""
    spot: dict[str, float | None] = {"gold": None, "silver": None}
    src = "api.gold-api.com"
    for metal, sym in (("gold", "XAU"), ("silver", "XAG")):
        try:
            r = requests.get(f"https://api.gold-api.com/price/{sym}", headers=HEADERS, timeout=12)
            r.raise_for_status()
            p = to_float(r.json().get("price"))
            if p and p > 0:
                spot[metal] = round(p, 4)
        except Exception as exc:
            print(f"[WARN] Gold-API {sym} failed: {exc}", file=sys.stderr)

    if spot["gold"] is None or spot["silver"] is None:
        used_sq = False
        for metal, sym in (("gold", "XAU"), ("silver", "XAG")):
            if spot[metal] is not None:
                continue
            try:
                url = f"https://forex-data-feed.swissquote.com/public-quotes/bboquotes/instrument/{sym}/USD"
                r = requests.get(url, headers=HEADERS, timeout=12)
                r.raise_for_status()
                arr = r.json()
                profiles = (arr[0] if arr else {}).get("spreadProfilePrices") or []
                if profiles:
                    bid = to_float(profiles[0].get("bid"))
                    ask = to_float(profiles[0].get("ask"))
                    if bid and ask and bid > 0 and ask > 0:
                        spot[metal] = round((bid + ask) / 2.0, 4)
                        used_sq = True
            except Exception as exc:
                print(f"[WARN] Swissquote {sym}/USD failed: {exc}", file=sys.stderr)
        if used_sq:
            src = "api.gold-api.com / Swissquote"
    return spot, src


def _fetch_fx_rates() -> dict[str, Any]:
    """Fetch official ECB FX rates via Frankfurter with Open ER-API fallback."""
    try:
        r = requests.get("https://api.frankfurter.app/latest?from=USD&to=CNY,INR", headers=HEADERS, timeout=12)
        r.raise_for_status()
        j = r.json()
        rates = j.get("rates") or {}
        cny = to_float(rates.get("CNY"))
        inr = to_float(rates.get("INR"))
        if cny and inr:
            return {"usd_cny": round(cny, 4), "usd_inr": round(inr, 4), "date": j.get("date"), "source": "Frankfurter (ECB)"}
    except Exception as exc:
        print(f"[WARN] Frankfurter FX failed: {exc}", file=sys.stderr)

    try:
        r = requests.get("https://open.er-api.com/v6/latest/USD", headers=HEADERS, timeout=12)
        r.raise_for_status()
        j = r.json()
        rates = j.get("rates") or {}
        cny = to_float(rates.get("CNY"))
        inr = to_float(rates.get("INR"))
        if cny and inr:
            return {
                "usd_cny": round(cny, 4),
                "usd_inr": round(inr, 4),
                "date": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d"),
                "source": "Open ER-API",
            }
    except Exception as exc:
        print(f"[WARN] Open ER-API FX failed: {exc}", file=sys.stderr)
    raise RuntimeError("All FX rate sources failed")


def _fetch_yf_front_future(sym: str) -> dict[str, Any] | None:
    try:
        r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1d&range=5d", headers=HEADERS, timeout=12)
        r.raise_for_status()
        meta = (((r.json().get("chart") or {}).get("result") or [{}])[0]).get("meta") or {}
        price = to_float(meta.get("regularMarketPrice"))
        prev = to_float(meta.get("chartPreviousClose"))
        if price and price > 0:
            ts = meta.get("regularMarketTime")
            dstr = dt.datetime.fromtimestamp(int(ts), tz=dt.timezone.utc).strftime("%Y-%m-%d") if ts else None
            return {"price": round(price, 4), "prev_close": round(prev, 4) if prev else None, "date": dstr}
    except Exception as exc:
        print(f"[WARN] Yahoo Finance {sym} failed: {exc}", file=sys.stderr)
    return None


def _fetch_shfe_active_prices() -> dict[str, Any] | None:
    today = dt.datetime.now(dt.timezone.utc).date()
    hdrs = {"User-Agent": UA, "Referer": "https://www.shfe.com.cn/"}
    for back in range(0, 8):
        cand = today - dt.timedelta(days=back)
        if cand.weekday() >= 5:
            continue
        ymd = cand.strftime("%Y%m%d")
        url = f"https://www.shfe.com.cn/data/tradedata/future/dailydata/kx{ymd}.dat"
        try:
            r = requests.get(url, headers=hdrs, timeout=12)
            if r.status_code != 200:
                continue
            j = r.json()
            insts = j.get("o_curinstrument") or []

            def pick_top(prod: str) -> dict[str, Any] | None:
                cands = [
                    x for x in insts
                    if str(x.get("PRODUCTID") or "").strip() == prod
                    and str(x.get("DELIVERYMONTH") or "").strip() not in ("", "小计")
                ]
                if not cands:
                    return None
                cands.sort(key=lambda x: to_float(x.get("VOLUME")) or 0.0, reverse=True)
                top = cands[0]
                px = to_float(top.get("CLOSEPRICE"))
                if not px or px <= 0:
                    px = to_float(top.get("SETTLEMENTPRICE"))
                if not px or px <= 0:
                    return None
                return {
                    "contract": f"{prod.replace('_f', '').upper()}{str(top.get('DELIVERYMONTH')).strip()}",
                    "price_cny": px,
                    "volume": int(round(to_float(top.get("VOLUME")) or 0.0)),
                }

            au = pick_top("au_f")
            ag = pick_top("ag_f")
            if au and ag:
                return {"date": cand.isoformat(), "gold": au, "silver": ag}
        except Exception:
            continue
    return None


def _fetch_ibja_india_prices() -> dict[str, Any] | None:
    """Parse India IBJA 999 purity Gold (INR/10g) and Silver (INR/1kg) benchmark rates."""
    try:
        r = requests.get("https://ibjarates.com/", headers=HEADERS, timeout=15)
        r.raise_for_status()
        page = r.text
    except Exception as exc:
        print(f"[WARN] IBJA India failed: {exc}", file=sys.stderr)
        return None
    # Extract clean row text lines matching: DD/MM/YYYY g999 g995 g916 g750 g585 s999 [plat999]
    row_re = re.compile(
        r"(\d{2}/\d{2}/\d{4})\s+([\d,]+(?:\.\d+)?)\s+([\d,]+(?:\.\d+)?)\s+"
        r"([\d,]+(?:\.\d+)?)\s+([\d,]+(?:\.\d+)?)\s+([\d,]+(?:\.\d+)?)\s+([\d,]+(?:\.\d+)?)"
    )
    matches: list[tuple[str, float, float]] = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S | re.I):
        txt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html_lib.unescape(tr))).strip()
        m = row_re.search(txt)
        if not m:
            continue
        d_raw = m.group(1)
        g999 = to_float(m.group(2))
        s999 = to_float(m.group(7))
        if g999 and s999 and g999 > 10000 and s999 > 10000:
            try:
                iso_d = dt.datetime.strptime(d_raw, "%d/%m/%Y").strftime("%Y-%m-%d")
            except ValueError:
                continue
            matches.append((iso_d, g999, s999))

    if matches:
        latest_d = max(x[0] for x in matches)
        same_day = [x for x in matches if x[0] == latest_d]
        # Prefer last match (PM rates) for the latest date
        chosen_d, g999, s999 = same_day[-1]
        return {
            "date": chosen_d,
            "gold_inr_10g": g999,
            "silver_inr_1kg": s999,
            "session": "PM" if len(same_day) >= 2 else "Latest",
        }

    # Fallback: gold only from GoldRatesCompare999 (INR per 1g * 10)
    mg = re.search(r'id=["\']GoldRatesCompare999["\'][^>]*>\s*([\d,\.]+)', page, re.I)
    if mg:
        g1 = to_float(mg.group(1))
        if g1 and g1 > 1000:
            return {
                "date": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d"),
                "gold_inr_10g": round(g1 * 10.0, 2),
                "silver_inr_1kg": None,
                "session": "Compare",
            }
    return None


def _build_premium_entry(usd_oz: float | None, spot_usd: float | None, local_label: str, contract: str, as_of: str | None) -> dict[str, Any]:
    if usd_oz is None or spot_usd is None or spot_usd <= 0:
        return {"usd_oz": None, "premium_usd": None, "premium_pct": None, "local": local_label, "contract": contract, "date": as_of}
    return {
        "usd_oz": round(usd_oz, 2),
        "premium_usd": round(usd_oz - spot_usd, 2),
        "premium_pct": round(((usd_oz / spot_usd) - 1.0) * 100.0, 2),
        "local": local_label,
        "contract": contract,
        "date": as_of,
    }


def fetch_market_premiums(existing_premiums: dict[str, Any] | None) -> dict[str, Any]:
    """Collect NY, London, China, and India precious metals prices and premiums vs Western spot."""
    prev = existing_premiums or {}
    try:
        spot, spot_src = _fetch_spot_baseline()
        if spot["gold"] is None or spot["silver"] is None:
            raise RuntimeError(f"Incomplete spot baseline: {spot}")

        fx = _fetch_fx_rates()
        usd_cny, usd_inr = fx["usd_cny"], fx["usd_inr"]

        ny_g = _fetch_yf_front_future("GC=F")
        ny_s = _fetch_yf_front_future("SI=F")
        cn = _fetch_shfe_active_prices()
        ind = _fetch_ibja_india_prices()

        today_str = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")

        # China USD/oz conversions
        cn_g_usd = (cn["gold"]["price_cny"] * TONNES_PER_MOZ) / usd_cny if cn else None
        cn_s_usd = ((cn["silver"]["price_cny"] / 1000.0) * TONNES_PER_MOZ) / usd_cny if cn else None

        # India USD/oz conversions
        in_g_usd = ((ind["gold_inr_10g"] / 10.0) * TONNES_PER_MOZ) / usd_inr if (ind and ind.get("gold_inr_10g")) else None
        in_s_usd = ((ind["silver_inr_1kg"] / 1000.0) * TONNES_PER_MOZ) / usd_inr if (ind and ind.get("silver_inr_1kg")) else None

        def keep_or_new(new_entry: dict[str, Any], reg_k: str, met_k: str) -> dict[str, Any]:
            if new_entry.get("usd_oz") is None:
                cached = ((prev.get("regions") or {}).get(reg_k) or {}).get(met_k)
                if cached and cached.get("usd_oz") is not None:
                    return cached
            return new_entry

        regions = {
            "ny": {
                "label_zh": "纽约 NY",
                "label_en": "New York (COMEX)",
                "gold": keep_or_new(_build_premium_entry(
                    ny_g["price"] if ny_g else None,
                    spot["gold"],
                    f"${ny_g['price']:,.2f}/oz" if ny_g else "—",
                    "COMEX GC=F",
                    ny_g["date"] if ny_g else today_str,
                ), "ny", "gold"),
                "silver": keep_or_new(_build_premium_entry(
                    ny_s["price"] if ny_s else None,
                    spot["silver"],
                    f"${ny_s['price']:,.2f}/oz" if ny_s else "—",
                    "COMEX SI=F",
                    ny_s["date"] if ny_s else today_str,
                ), "ny", "silver"),
            },
            "london": {
                "label_zh": "伦敦 London",
                "label_en": "London / Western Spot",
                "gold": _build_premium_entry(spot["gold"], spot["gold"], f"${spot['gold']:,.2f}/oz", "Spot XAU/USD", today_str),
                "silver": _build_premium_entry(spot["silver"], spot["silver"], f"${spot['silver']:,.2f}/oz", "Spot XAG/USD", today_str),
            },
            "china": {
                "label_zh": "中国上海 SHFE",
                "label_en": "China (SHFE)",
                "gold": keep_or_new(_build_premium_entry(
                    cn_g_usd,
                    spot["gold"],
                    f"¥{cn['gold']['price_cny']:,.2f}/g" if cn else "—",
                    f"SHFE {cn['gold']['contract']}" if cn else "SHFE au_f",
                    cn["date"] if cn else None,
                ), "china", "gold"),
                "silver": keep_or_new(_build_premium_entry(
                    cn_s_usd,
                    spot["silver"],
                    f"¥{cn['silver']['price_cny']:,.0f}/kg" if cn else "—",
                    f"SHFE {cn['silver']['contract']}" if cn else "SHFE ag_f",
                    cn["date"] if cn else None,
                ), "china", "silver"),
            },
            "india": {
                "label_zh": "印度 India",
                "label_en": "India (IBJA 999)",
                "gold": keep_or_new(_build_premium_entry(
                    in_g_usd,
                    spot["gold"],
                    f"₹{ind['gold_inr_10g']:,.0f}/10g" if (ind and ind.get("gold_inr_10g")) else "—",
                    f"IBJA 999 ({ind['session']})" if ind else "IBJA 999",
                    ind["date"] if ind else None,
                ), "india", "gold"),
                "silver": keep_or_new(_build_premium_entry(
                    in_s_usd,
                    spot["silver"],
                    f"₹{ind['silver_inr_1kg']:,.0f}/kg" if (ind and ind.get("silver_inr_1kg")) else "—",
                    f"IBJA 999 ({ind['session']})" if ind else "IBJA 999",
                    ind["date"] if ind else None,
                ), "india", "silver"),
            },
        }

        snap = {
            "date": today_str,
            "spot_gold": round(spot["gold"], 2),
            "spot_silver": round(spot["silver"], 2),
            "ny_gold_pct": regions["ny"]["gold"]["premium_pct"],
            "ny_silver_pct": regions["ny"]["silver"]["premium_pct"],
            "china_gold_pct": regions["china"]["gold"]["premium_pct"],
            "china_silver_pct": regions["china"]["silver"]["premium_pct"],
            "india_gold_pct": regions["india"]["gold"]["premium_pct"],
            "india_silver_pct": regions["india"]["silver"]["premium_pct"],
        }
        hist = merge_by_date(prev.get("history") or [], [snap], key="date")
        if len(hist) > 90:
            hist = hist[-90:]

        # Attach 30D average premium % when >= 2 history snapshots exist
        recent30 = hist[-30:]
        for reg_k in ("ny", "london", "china", "india"):
            for met_k in ("gold", "silver"):
                if reg_k == "london":
                    regions[reg_k][met_k]["avg_30d_pct"] = 0.0
                    continue
                if len(recent30) >= 2:
                    vals = [x.get(f"{reg_k}_{met_k}_pct") for x in recent30 if x.get(f"{reg_k}_{met_k}_pct") is not None]
                    regions[reg_k][met_k]["avg_30d_pct"] = round(sum(vals) / len(vals), 2) if vals else None
                else:
                    regions[reg_k][met_k]["avg_30d_pct"] = None

        print(
            f"[OK] Market Premiums ({spot_src}, FX CNY={usd_cny} INR={usd_inr}): "
            f"Spot Au=${spot['gold']} Ag=${spot['silver']} | "
            f"NY Au={regions['ny']['gold']['premium_pct']}% Ag={regions['ny']['silver']['premium_pct']}% | "
            f"CN Au={regions['china']['gold']['premium_pct']}% Ag={regions['china']['silver']['premium_pct']}% | "
            f"IN Au={regions['india']['gold']['premium_pct']}% Ag={regions['india']['silver']['premium_pct']}%"
        )
        return {
            "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "fx": fx,
            "benchmark": {
                "gold_usd_oz": round(spot["gold"], 2),
                "silver_usd_oz": round(spot["silver"], 2),
                "source": spot_src,
            },
            "regions": regions,
            "history": hist,
        }
    except Exception as exc:
        print(f"[WARN] Market premiums failed, keeping cached data: {exc}", file=sys.stderr)
        return prev


def fetch_ssga_gold_etf(sym: str, name: str, xau_closes: dict[str, float], existing: dict[str, Any] | None) -> dict[str, Any]:
    url = f"https://www.ssga.com/us/en/intermediary/library-content/products/fund-data/etfs/us/navhist-us-en-{sym.lower()}.xlsx"
    try:
        raw = fetch_bytes(url, prefer_node=False)
        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True, read_only=True)
        sh = wb.active

        sorted_xau_dates = sorted(xau_closes.keys())

        def nearest_xau(dstr: str) -> float | None:
            if dstr in xau_closes:
                return xau_closes[dstr]
            prev = [d for d in sorted_xau_dates if d <= dstr]
            return xau_closes[prev[-1]] if prev else None

        items: list[dict[str, Any]] = []
        for idx, row in enumerate(sh.iter_rows(values_only=True), start=1):
            if idx <= 4 or not row or not row[0]:
                continue
            ds = str(row[0]).strip()
            try:
                parsed_d = dt.datetime.strptime(ds, "%d-%b-%Y").strftime("%Y-%m-%d")
            except ValueError:
                continue
            nav = to_float(row[1]) if len(row) > 1 else None
            shares = to_float(row[2]) if len(row) > 2 else None
            aum = to_float(row[3]) if len(row) > 3 else None
            if not aum or aum <= 0:
                continue
            xau = nearest_xau(parsed_d)
            if not xau or xau <= 0:
                continue
            est_oz = aum / xau
            est_t = est_oz / OZ_PER_TONNE
            items.append({
                "date": parsed_d,
                "tonnes": round(est_t, 2),
                "moz": round(est_oz / 1e6, 3),
                "aum_b": round(aum / 1e9, 2),
                "nav": round(nav, 2) if nav is not None else None,
                "shares_m": round(shares / 1e6, 2) if shares is not None else None,
            })
        wb.close()
        hist = merge_by_date((existing or {}).get("history", []), items, key="date")
        # Keep up to ~600 daily points (~2.3 years)
        if len(hist) > 600:
            hist = hist[-600:]
        if not hist:
            raise ValueError(f"0 matched history rows for {sym}")
        print(f"[OK] ETF {sym.upper()}: {len(hist)} days ({hist[0]['date']} .. {hist[-1]['date']}), est={hist[-1]['tonnes']} t, AUM=${hist[-1]['aum_b']}B")
        return {
            "ticker": sym.upper(),
            "name": name,
            "metal": "gold",
            "source": url,
            "method": "implied_from_aum_and_xau_close",
            "frequency": "daily",
            "latest": hist[-1],
            "history": hist,
        }
    except Exception as exc:
        print(f"[WARN] ETF {sym.upper()} failed, keeping cached data: {exc}", file=sys.stderr)
        return existing or {"ticker": sym.upper(), "name": name, "metal": "gold", "history": []}


def fetch_ishares_etf(ticker: str, name: str, metal: str, url: str, existing: dict[str, Any] | None) -> dict[str, Any]:
    try:
        page = fetch_bytes(url, prefer_node=True, timeout=25).decode("utf-8", "ignore")
        unesc = html_lib.unescape(page)

        m_t = re.search(r'"Tonnes in Trust"\s*,\s*"formattedValue"\s*:\s*"([\d,\.]+)"', unesc)
        m_oz = re.search(r'"Ounces in Trust"\s*,\s*"formattedValue"\s*:\s*"([\d,\.]+)"', unesc)
        m_dt = re.search(r'as of ([A-Z][a-z]{2}\s+\d{1,2},\s+\d{4})', unesc)

        if not m_t or not m_oz:
            raise ValueError(f"Could not extract Tonnes/Ounces in Trust from {ticker}")
        tonnes = to_float(m_t.group(1))
        oz = to_float(m_oz.group(1))
        if tonnes is None or oz is None:
            raise ValueError(f"Invalid numeric values for {ticker}")

        if m_dt:
            try:
                as_of = dt.datetime.strptime(m_dt.group(1), "%b %d, %Y").strftime("%Y-%m-%d")
            except ValueError:
                as_of = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")
        else:
            as_of = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d")

        rec = {
            "date": as_of,
            "tonnes": round(tonnes, 2),
            "moz": round(oz / 1e6, 3),
            "oz": round(oz, 2),
        }
        hist = merge_by_date((existing or {}).get("history", []), [rec], key="date")
        print(f"[OK] ETF {ticker}: {as_of} {rec['tonnes']:,.2f} t / {rec['moz']:.3f} Moz (pts={len(hist)})")
        return {
            "ticker": ticker,
            "name": name,
            "metal": metal,
            "source": url,
            "method": "official_reported_trust_holdings",
            "frequency": "daily",
            "latest": hist[-1],
            "history": hist,
        }
    except Exception as exc:
        print(f"[WARN] ETF {ticker} failed, keeping cached data: {exc}", file=sys.stderr)
        return existing or {"ticker": ticker, "name": name, "metal": metal, "history": []}


def fetch_central_banks(existing_cb: dict[str, Any] | None) -> dict[str, Any]:
    countries_out: list[dict[str, Any]] = []
    existing_map = {c["iso"]: c for c in (existing_cb or {}).get("countries", []) if c.get("iso")}
    cutoff_ym = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=3700)).strftime("%Y-%m")

    all_months: set[str] = set()
    per_country_series: dict[str, dict[str, float]] = {}

    for iso, name_zh, name_en in CENTRAL_BANKS:
        url = f"https://api.db.nomics.world/v22/series/IMF/IFS/M.{iso}.RAFAGOLDV_OZT?observations=1"
        try:
            raw = fetch_bytes(url, prefer_node=False, timeout=18)
            j = json.loads(raw.decode("utf-8"))
            docs = (j.get("series") or {}).get("docs") or []
            if not docs:
                raise ValueError("Empty DBnomics docs")
            doc = docs[0]
            periods = doc.get("period") or []
            values = doc.get("value") or []

            series = []
            smap: dict[str, float] = {}
            for p, v in zip(periods, values):
                if not p or v is None or v == "NA":
                    continue
                fv = to_float(v)
                if fv is None or fv < 0:
                    continue
                ym = str(p)[:7]
                if ym < cutoff_ym:
                    continue
                tonnes = round(fv * TONNES_PER_MOZ, 2)
                series.append({"date": ym, "tonnes": tonnes, "moz": round(fv, 3)})
                smap[ym] = tonnes
                all_months.add(ym)

            if not series:
                raise ValueError("No valid observations in window")

            series.sort(key=lambda x: x["date"])
            per_country_series[iso] = smap
            latest = series[-1]

            def delta_months(months_ago: int) -> float | None:
                y, m = int(latest["date"][:4]), int(latest["date"][5:7])
                total = y * 12 + (m - 1) - months_ago
                ty, tm = total // 12, (total % 12) + 1
                target = f"{ty:04d}-{tm:02d}"
                prev = [x for x in series if x["date"] <= target]
                return round(latest["tonnes"] - prev[-1]["tonnes"], 2) if prev else None

            countries_out.append({
                "iso": iso,
                "name_zh": name_zh,
                "name_en": name_en,
                "latest_period": latest["date"],
                "tonnes": latest["tonnes"],
                "moz": latest["moz"],
                "chg_1m_t": delta_months(1),
                "chg_1y_t": delta_months(12),
                "chg_3y_t": delta_months(36),
                "history": series,
            })
            print(f"[OK] IMF {iso} ({name_en}): {latest['tonnes']:,.1f} t @ {latest['date']} (1Y Δ={delta_months(12)})")
        except Exception as exc:
            print(f"[WARN] IMF {iso} failed, using cached entry: {exc}", file=sys.stderr)
            if iso in existing_map:
                c = existing_map[iso]
                countries_out.append(c)
                smap = {x["date"]: x["tonnes"] for x in c.get("history", []) if x.get("date") and x.get("tonnes") is not None}
                if smap:
                    per_country_series[iso] = smap
                    all_months.update(smap.keys())

    if not countries_out:
        return existing_cb or {"name": "IMF Official Gold Reserves", "countries": [], "aggregate": []}

    countries_out.sort(key=lambda x: x["tonnes"], reverse=True)

    # Aggregate Top-N monthly curve using carry-forward of each country's latest reported month
    sorted_months = sorted(all_months)
    # Only start aggregate once at least 80% of tracked countries have observations
    agg = []
    last_seen: dict[str, float] = {}
    min_needed = max(1, int(len(per_country_series) * 0.8))
    for ym in sorted_months:
        for iso, smap in per_country_series.items():
            if ym in smap:
                last_seen[iso] = smap[ym]
        if len(last_seen) >= min_needed:
            total_t = round(sum(last_seen.values()), 2)
            agg.append({
                "date": ym,
                "tonnes": total_t,
                "moz": round(total_t / TONNES_PER_MOZ, 2),
                "reporting_count": len(last_seen),
            })

    return {
        "name": "IMF IFS Official Gold Reserves (Top 15 Tracked)",
        "source": "https://api.db.nomics.world/v22/series/IMF/IFS/M.{ISO}.RAFAGOLDV_OZT",
        "frequency": "monthly",
        "countries_count": len(countries_out),
        "latest_total_t": agg[-1]["tonnes"] if agg else round(sum(c["tonnes"] for c in countries_out), 2),
        "latest_total_moz": agg[-1]["moz"] if agg else round(sum(c["moz"] for c in countries_out), 2),
        "countries": countries_out,
        "aggregate": agg,
    }


def main() -> int:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    existing = load_existing()

    print("=== Updating Global Precious Metals Inventory ===")
    old_exchanges = existing.get("exchanges", {})
    exchanges = fetch_comex(old_exchanges)
    exchanges["lbma"] = fetch_lbma(old_exchanges.get("lbma"))
    exchanges.update(fetch_shfe_stocks(old_exchanges))

    market_premiums = fetch_market_premiums(existing.get("market_premiums"))

    xau_closes: dict[str, float] = {}
    try:
        xau_closes = fetch_yahoo_gold_closes()
        print(f"[OK] Yahoo Finance GC=F 1D closes: {len(xau_closes)} days")
    except Exception as exc:
        print(f"[WARN] Yahoo Finance GC=F closes failed: {exc}", file=sys.stderr)

    old_etfs = existing.get("etfs") or {}
    etfs = {
        "gld": fetch_ssga_gold_etf("GLD", "SPDR Gold Shares", xau_closes, old_etfs.get("gld")),
        "gldm": fetch_ssga_gold_etf("GLDM", "SPDR Gold MiniShares", xau_closes, old_etfs.get("gldm")),
        "iau": fetch_ishares_etf("IAU", "iShares Gold Trust", "gold", "https://www.ishares.com/us/products/239561/ishares-gold-trust-fund", old_etfs.get("iau")),
        "slv": fetch_ishares_etf("SLV", "iShares Silver Trust", "silver", "https://www.ishares.com/us/products/239855/ishares-silver-trust-fund", old_etfs.get("slv")),
    }

    central_banks = fetch_central_banks(existing.get("central_banks"))

    payload = {
        "meta": {
            "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "oz_per_tonne": OZ_PER_TONNE,
            "notes": [
                "COMEX Gold/Silver daily vault stocks are fetched from CME official delivery reports and accumulated incrementally.",
                "LBMA London Vault Holdings are monthly official data (Excel).",
                "SHFE Gold/Silver daily registered warehouse warrants are fetched from shfe.com.cn.",
                "Market premiums compare NY (COMEX GC=F/SI=F), China (SHFE active contract), and India (IBJA 999) against Western spot (Gold-API / Swissquote) using ECB FX (Frankfurter).",
                "GLD & GLDM daily tonnes are implied from official SSGA Total Net Assets divided by Yahoo Finance GC=F daily close.",
                "IAU & SLV are exact official reported Tonnes/Ounces in Trust from iShares product pages, accumulated incrementally.",
                "Central Bank reserves are IMF IFS monthly official gold volume (Moz × 31.1034768 = metric tonnes) via DBnomics.",
            ],
        },
        "market_premiums": market_premiums,
        "exchanges": exchanges,
        "etfs": etfs,
        "central_banks": central_banks,
    }

    json_text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    JSON_OUT.write_text(json_text, encoding="utf-8")
    JS_OUT.write_text(f"window.__METAL_STOCKS__ = {json_text};\n", encoding="utf-8")
    print(f"[DONE] Wrote {JSON_OUT} ({len(json_text):,} bytes) and {JS_OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
