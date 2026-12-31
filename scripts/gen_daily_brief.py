#!/usr/bin/env python3
"""Mode B Daily Pre-NY Brief Generator & Private Telegram Draft Pusher.

Zero third-party dependencies (Python stdlib only).
Reads real data from data/treasury-yields.json, data/metal-stocks.json, and
best-effort NY Fed Markets Data API (SOFR/EFFR/ON RRP).

Usage:
  python scripts/gen_daily_brief.py             # Dry-run: write ops/daily-brief-latest.md & preview
  python scripts/gen_daily_brief.py --send-tg   # Push 2 private review messages to TG_CHAT_ID
  python scripts/gen_daily_brief.py --get-chat-id  # Print recent Telegram chat IDs via getUpdates

Environment variables (NEVER hardcode secrets in code):
  TG_BOT_TOKEN  - Bot token from @BotFather (store in GitHub Actions Secrets)
  TG_CHAT_ID    - Your personal Telegram chat_id for Mode B private review
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
OPS_DIR = ROOT / "ops"
OUT_MD = OPS_DIR / "daily-brief-latest.md"

SITE_A_URL = "https://macro-public-data.gh0574.workers.dev/"
STOCKS_URL = "https://macro-public-data.gh0574.workers.dev/stocks.html"
MINIAPP_URL = "https://t.me/moneycommingBot/calc"
OZ_PER_T = 32150.7466


def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"Missing data file: {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def fetch_nyfed_snapshot() -> dict[str, Any] | None:
    """Best-effort fetch of latest SOFR, EFFR, and ON RRP from NY Fed Markets API."""
    try:
        end = dt.datetime.now(dt.timezone.utc).date()
        start = end - dt.timedelta(days=14)
        q = f"startDate={start.isoformat()}&endDate={end.isoformat()}"
        base = "https://markets.newyorkfed.org/api"
        hdrs = {"User-Agent": "Mozilla/5.0 (compatible; MacroBriefBot/1.0)"}

        def get(u: str) -> dict[str, Any]:
            req = urllib.request.Request(u, headers=hdrs)
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read().decode("utf-8"))

        sofr_list = get(f"{base}/rates/secured/sofr/search.json?{q}").get("refRates") or []
        effr_list = get(f"{base}/rates/unsecured/effr/search.json?{q}").get("refRates") or []
        ops_list = (get(f"{base}/rp/results/search.json?{q}").get("repo") or {}).get("operations") or []

        sofr_latest = sorted(sofr_list, key=lambda x: x.get("effectiveDate", ""))[-1] if sofr_list else None
        effr_latest = sorted(effr_list, key=lambda x: x.get("effectiveDate", ""))[-1] if effr_list else None
        rrp_ops = [
            o for o in ops_list
            if o.get("auctionStatus") == "Results" and o.get("operationType") == "Reverse Repo" and o.get("totalAmtAccepted") is not None
        ]
        rrp_latest = sorted(rrp_ops, key=lambda x: x.get("operationDate", ""))[-1] if rrp_ops else None

        if not sofr_latest or not effr_latest:
            return None
        s_rate = float(sofr_latest["percentRate"])
        e_rate = float(effr_latest["percentRate"])
        spread_bp = round((s_rate - e_rate) * 100)
        return {
            "date": sofr_latest.get("effectiveDate"),
            "sofr": s_rate,
            "effr": e_rate,
            "spread_bp": spread_bp,
            "rrp_b": round(float(rrp_latest["totalAmtAccepted"]) / 1e9, 2) if rrp_latest else None,
            "rrp_cpty": rrp_latest.get("acceptedCpty") if rrp_latest else None,
        }
    except Exception as exc:
        print(f"[WARN] NY Fed live snapshot skipped: {exc}", file=sys.stderr)
        return None


def lookback(hist: list[dict[str, Any]], days_back: int) -> dict[str, Any] | None:
    if not hist:
        return None
    last_d = dt.date.fromisoformat(hist[-1]["date"][:10])
    target = (last_d - dt.timedelta(days=days_back)).isoformat()
    for row in reversed(hist):
        if row.get("date", "") <= target:
            return row
    return None


def fmt_sgn(v: float | None, dec: int = 1, unit: str = "") -> str:
    if v is None:
        return "—"
    return f"{v:+.{dec}f}{unit}"


def fmt_num(v: float | None, dec: int = 1, unit: str = "") -> str:
    if v is None:
        return "—"
    return f"{v:,.{dec}f}{unit}"


def build_context() -> dict[str, Any]:
    tr = load_json(DATA_DIR / "treasury-yields.json")
    ms = load_json(DATA_DIR / "metal-stocks.json")
    fed = fetch_nyfed_snapshot()

    tr_latest = tr.get("latest") or {}
    tr_prev = tr.get("prev") or {}
    y10 = (tr_latest.get("rates") or {}).get("10Y")
    y10_prev = (tr_prev.get("rates") or {}).get("10Y")
    y10_d_bp = round((y10 - y10_prev) * 100, 1) if (y10 is not None and y10_prev is not None) else None
    sp102 = tr_latest.get("spread_10y_2y")
    sp102_prev = tr_prev.get("spread_10y_2y")
    sp102_d = round(sp102 - sp102_prev, 1) if (sp102 is not None and sp102_prev is not None) else None

    pm = ms.get("market_premiums") or {}
    bm = pm.get("benchmark") or {}
    fx = pm.get("fx") or {}
    regs = pm.get("regions") or {}

    ex = ms.get("exchanges") or {}
    cx_g = (ex.get("comex_gold") or {}).get("latest") or {}
    cx_s = (ex.get("comex_silver") or {}).get("latest") or {}
    sh_g = (ex.get("shfe_gold") or {}).get("latest") or {}
    sh_s = (ex.get("shfe_silver") or {}).get("latest") or {}

    etfs = ms.get("etfs") or {}
    gld = etfs.get("gld") or {}
    slv = etfs.get("slv") or {}
    gld_l = gld.get("latest") or {}
    gld_30 = lookback(gld.get("history") or [], 30)
    gld_d30 = round(gld_l["tonnes"] - gld_30["tonnes"], 1) if (gld_l.get("tonnes") is not None and gld_30 and gld_30.get("tonnes") is not None) else None
    slv_l = slv.get("latest") or {}

    return {
        "today": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d"),
        "fed": fed,
        "tr_date": tr_latest.get("date", "—"),
        "y10": y10,
        "y10_d_bp": y10_d_bp,
        "sp102": sp102,
        "sp102_d": sp102_d,
        "spot_au": bm.get("gold_usd_oz"),
        "spot_ag": bm.get("silver_usd_oz"),
        "fx": fx,
        "ny_au_pct": ((regs.get("ny") or {}).get("gold") or {}).get("premium_pct"),
        "ny_ag_pct": ((regs.get("ny") or {}).get("silver") or {}).get("premium_pct"),
        "cn_au_pct": ((regs.get("china") or {}).get("gold") or {}).get("premium_pct"),
        "cn_ag_pct": ((regs.get("china") or {}).get("silver") or {}).get("premium_pct"),
        "in_au_pct": ((regs.get("india") or {}).get("gold") or {}).get("premium_pct"),
        "in_ag_pct": ((regs.get("india") or {}).get("silver") or {}).get("premium_pct"),
        "cx_g_t": cx_g.get("total_t"),
        "cx_g_chg_t": round(cx_g["tot_chg_oz"] / OZ_PER_T, 2) if cx_g.get("tot_chg_oz") is not None else None,
        "cx_s_moz": round(cx_s["total_oz"] / 1e6, 1) if cx_s.get("total_oz") is not None else None,
        "cx_s_chg_moz": round(cx_s["tot_chg_oz"] / 1e6, 2) if cx_s.get("tot_chg_oz") is not None else None,
        "sh_g_t": sh_g.get("tonnes"),
        "sh_g_chg_t": sh_g.get("chg_t"),
        "sh_s_t": sh_s.get("tonnes"),
        "sh_s_chg_t": sh_s.get("chg_t"),
        "sh_date": sh_s.get("date") or sh_g.get("date") or "—",
        "gld_t": gld_l.get("tonnes"),
        "gld_d30": gld_d30,
        "slv_t": slv_l.get("tonnes"),
    }


def detect_highlights(ctx: dict[str, Any]) -> list[tuple[float, str, str]]:
    """Return top notable real signals sorted by magnitude: (score, zh_text, en_text)."""
    items: list[tuple[float, str, str]] = []
    if ctx["cn_ag_pct"] is not None and abs(ctx["cn_ag_pct"]) >= 3.0:
        items.append((
            abs(ctx["cn_ag_pct"]) * 2.0,
            f"上海白银溢价 {ctx['cn_ag_pct']:+.2f}%",
            f"Shanghai silver premium {ctx['cn_ag_pct']:+.2f}%",
        ))
    if ctx["in_au_pct"] is not None and abs(ctx["in_au_pct"]) >= 5.0:
        items.append((
            abs(ctx["in_au_pct"]) * 1.4,
            f"印度黄金溢价 {ctx['in_au_pct']:+.2f}%",
            f"India gold premium {ctx['in_au_pct']:+.2f}%",
        ))
    if ctx["in_ag_pct"] is not None and abs(ctx["in_ag_pct"]) >= 5.0:
        items.append((
            abs(ctx["in_ag_pct"]) * 1.3,
            f"印度白银溢价 {ctx['in_ag_pct']:+.2f}%",
            f"India silver premium {ctx['in_ag_pct']:+.2f}%",
        ))
    if ctx["sh_s_chg_t"] is not None and abs(ctx["sh_s_chg_t"]) >= 10.0:
        items.append((
            abs(ctx["sh_s_chg_t"]) * 0.8,
            f"SHFE 白银仓单单日 {ctx['sh_s_chg_t']:+.1f}t",
            f"SHFE silver warrants {ctx['sh_s_chg_t']:+.1f}t d/d",
        ))
    if ctx["cx_s_chg_moz"] is not None and abs(ctx["cx_s_chg_moz"]) >= 1.0:
        items.append((
            abs(ctx["cx_s_chg_moz"]) * 8.0,
            f"COMEX 白银库存变动 {ctx['cx_s_chg_moz']:+.2f} Moz",
            f"COMEX silver stocks {ctx['cx_s_chg_moz']:+.2f} Moz",
        ))
    if ctx["gld_d30"] is not None and abs(ctx["gld_d30"]) >= 5.0:
        items.append((
            abs(ctx["gld_d30"]) * 0.5,
            f"GLD 近 30 日 {ctx['gld_d30']:+.1f}t",
            f"GLD 30D {ctx['gld_d30']:+.1f}t",
        ))
    if ctx["fed"] and ctx["fed"]["spread_bp"] != 0:
        sp = ctx["fed"]["spread_bp"]
        items.append((
            abs(sp) * 3.0,
            f"SOFR−EFFR 利差 {sp:+d} bp",
            f"SOFR−EFFR spread {sp:+d} bp",
        ))
    items.sort(key=lambda x: x[0], reverse=True)
    return items[:2]


def build_tg_html(ctx: dict[str, Any], highlights: list[tuple[float, str, str]]) -> str:
    esc = html.escape
    hl_zh = " ｜ ".join(h[1] for h in highlights) if highlights else "今日各指标运行平稳"

    lines = [
        f"<b>📊 每日宏观与贵金属简报 | {esc(ctx['today'])}</b>",
        f"<b>今日焦点：</b>{esc(hl_zh)}",
        "",
        "<b>1️⃣ 美元流动性与美债</b>",
    ]
    if ctx["fed"]:
        f = ctx["fed"]
        rrp_txt = f" ｜ ON RRP <code>${f['rrp_b']:.1f}B</code>" if f.get("rrp_b") is not None else ""
        lines.append(f"• SOFR−EFFR：<code>{f['spread_bp']:+d} bp</code>（SOFR {f['sofr']:.2f}% / EFFR {f['effr']:.2f}%）{rrp_txt}")
    if ctx["y10"] is not None:
        lines.append(
            f"• 美债 10Y：<code>{ctx['y10']:.2f}%</code>（{fmt_sgn(ctx['y10_d_bp'], 1, 'bp')}）"
            f"｜ 10Y−2Y：<code>{fmt_sgn(ctx['sp102'], 1, 'bp')}</code>（{esc(ctx['tr_date'])}）"
        )

    lines.extend(["", "<b>2️⃣ 四地溢价（相对西方现货基准）</b>"])
    if ctx["spot_au"] is not None and ctx["spot_ag"] is not None:
        lines.append(f"• 基准现货：Au <code>${ctx['spot_au']:,.2f}</code> ｜ Ag <code>${ctx['spot_ag']:.2f}</code>")
    lines.append(
        f"• 纽约 COMEX：Au <code>{fmt_sgn(ctx['ny_au_pct'], 2, '%')}</code> ｜ Ag <code>{fmt_sgn(ctx['ny_ag_pct'], 2, '%')}</code>"
    )
    lines.append(
        f"• 中国 SHFE：Au <code>{fmt_sgn(ctx['cn_au_pct'], 2, '%')}</code> ｜ Ag <code>{fmt_sgn(ctx['cn_ag_pct'], 2, '%')}</code>"
    )
    lines.append(
        f"• 印度 IBJA：Au <code>{fmt_sgn(ctx['in_au_pct'], 2, '%')}</code> ｜ Ag <code>{fmt_sgn(ctx['in_ag_pct'], 2, '%')}</code>"
    )

    lines.extend(["", "<b>3️⃣ 交易所仓单与 ETF 持仓</b>"])
    if ctx["cx_s_moz"] is not None:
        lines.append(f"• COMEX 白银：<code>{ctx['cx_s_moz']:.1f} Moz</code>（日 {fmt_sgn(ctx['cx_s_chg_moz'], 2, ' Moz')}）")
    if ctx["sh_s_t"] is not None:
        lines.append(f"• SHFE 白银仓单：<code>{ctx['sh_s_t']:,.1f} t</code>（日 {fmt_sgn(ctx['sh_s_chg_t'], 1, ' t')}，{esc(ctx['sh_date'])}）")
    if ctx["gld_t"] is not None:
        lines.append(f"• GLD：<code>{ctx['gld_t']:,.1f} t</code>（30D {fmt_sgn(ctx['gld_d30'], 1, ' t')}）｜ SLV：<code>{ctx['slv_t']:,.1f} t</code>" if ctx["slv_t"] else f"• GLD：<code>{ctx['gld_t']:,.1f} t</code>")

    lines.extend([
        "",
        "🔗 <b>数据看板与工具</b>",
        f"• 实时看板：<a href=\"{SITE_A_URL}\">macro-public-data.gh0574.workers.dev</a>",
        f"• 全球库存：<a href=\"{STOCKS_URL}\">查看完整历史曲线</a>",
        f"• 独立风控计算器：<a href=\"{MINIAPP_URL}\">打开 TG 小程序</a>",
        "",
        "<i>公开数据整理，非投资建议。独立 IB 风控工具并非 Exness 所有或由 Exness 运营，Trading is risky. T&amp;Cs apply. exness.com</i>",
    ])
    return "\n".join(lines)


def build_x_drafts(ctx: dict[str, Any], highlights: list[tuple[float, str, str]]) -> dict[str, str]:
    hl_zh = highlights[0][1] if highlights else "贵金属溢价与短端利率快照"
    hl_en = highlights[0][2] if highlights else "Precious metals premiums & USD funding check"
    fed_zh = f"• SOFR−EFFR：{ctx['fed']['spread_bp']:+d} bp ｜ ON RRP ${ctx['fed']['rrp_b']:.1f}B\n" if (ctx["fed"] and ctx["fed"].get("rrp_b") is not None) else ""
    fed_en = f"• SOFR−EFFR: {ctx['fed']['spread_bp']:+d} bp | ON RRP ${ctx['fed']['rrp_b']:.1f}B\n" if (ctx["fed"] and ctx["fed"].get("rrp_b") is not None) else ""

    zh_main = (
        f"今日宏观与贵金属盘前快照（{ctx['today']}）· 焦点：{hl_zh}\n"
        f"{fed_zh}"
        f"• 美债 10Y：{fmt_num(ctx['y10'], 2, '%')}（10Y−2Y {fmt_sgn(ctx['sp102'], 1, 'bp')}）\n"
        f"• 白银溢价：上海 {fmt_sgn(ctx['cn_ag_pct'], 2, '%')} ｜ 印度 {fmt_sgn(ctx['in_ag_pct'], 2, '%')}\n"
        f"• 仓单：SHFE 白银 {fmt_num(ctx['sh_s_t'], 1, 't')}（{fmt_sgn(ctx['sh_s_chg_t'], 1, 't')}）｜ GLD {fmt_num(ctx['gld_t'], 1, 't')}\n"
        f"公开数据整理，非投资建议。"
    )
    zh_reply = f"完整四地溢价、ETF 曲线与美元流动性看板：{SITE_A_URL}\n免费 1% 风险仓位计算器（TG 小程序）：{MINIAPP_URL}"

    en_main = (
        f"Pre-NY Macro & Metals Brief ({ctx['today']}) · {hl_en}\n"
        f"{fed_en}"
        f"• US 10Y: {fmt_num(ctx['y10'], 2, '%')} (10Y−2Y {fmt_sgn(ctx['sp102'], 1, 'bp')})\n"
        f"• Silver premiums: China {fmt_sgn(ctx['cn_ag_pct'], 2, '%')} | India {fmt_sgn(ctx['in_ag_pct'], 2, '%')}\n"
        f"• Stocks: SHFE Ag {fmt_num(ctx['sh_s_t'], 1, 't')} ({fmt_sgn(ctx['sh_s_chg_t'], 1, 't')}) | GLD {fmt_num(ctx['gld_t'], 1, 't')}\n"
        f"Public data notes only, not financial advice."
    )
    en_reply = f"Full regional premiums, ETF curves & NY Fed ledger: {SITE_A_URL}\nFree XAUUSD 1% risk calculator (TG Mini App): {MINIAPP_URL}"

    return {"zh_main": zh_main, "zh_reply": zh_reply, "en_main": en_main, "en_reply": en_reply}


class TelegramApiError(RuntimeError):
    """Sanitized Telegram Bot API error (never contains bot token or request URL)."""


def clean_tg_token(raw: str) -> str:
    val = raw.strip().strip("'\"")
    if val.upper().startswith("TG_BOT_TOKEN="):
        val = val.split("=", 1)[1].strip().strip("'\"")
    if re.match(r"^bot(?=\d)", val):
        val = val[3:]
    return val.strip()


def clean_tg_chat_id(raw: str) -> str:
    val = raw.strip().strip("'\"")
    if val.upper().startswith("TG_CHAT_ID="):
        val = val.split("=", 1)[1].strip().strip("'\"")
    if val:
        first = val.split()[0].strip("'\"")
        if re.match(r"^(-?\d+|@[A-Za-z0-9_]+)$", first):
            return first
    return val.strip()


def _tg_error_hint(status: int, description: str) -> str:
    desc_l = description.lower()
    if status in (401, 404):
        return "Hint: TG_BOT_TOKEN appears invalid, revoked, or malformed. Re-check @BotFather and GitHub Secret TG_BOT_TOKEN."
    if status == 403:
        return "Hint: Send /start to the bot first, ensure the bot is not blocked, and verify admin rights if posting to a channel."
    if status == 400 and "chat not found" in desc_l:
        return "Hint: TG_CHAT_ID is wrong or you have not sent /start to the bot yet."
    if status == 400 and "can't parse entities" in desc_l:
        return "Hint: HTML tag formatting error in the generated Telegram message."
    return ""


def tg_api_call(token: str, method: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
    url = f"https://api.telegram.org/bot{token}/{method}"
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            url,
            data=data,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
    else:
        req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raw_body = exc.read().decode("utf-8", errors="replace")
        err_code = exc.code
        desc = exc.reason or "HTTP error"
        try:
            body_json = json.loads(raw_body)
            if isinstance(body_json, dict):
                err_code = body_json.get("error_code", exc.code)
                desc = str(body_json.get("description") or desc)
        except ValueError:
            pass
        hint = _tg_error_hint(exc.code, desc)
        msg = f"Telegram API {method} failed (HTTP {exc.code}, error_code={err_code}): {desc}"
        if hint:
            msg = f"{msg} | {hint}"
        raise TelegramApiError(msg) from None
    except urllib.error.URLError as exc:
        raise TelegramApiError(f"Telegram API {method} network error: {exc.reason}") from None


def main() -> int:
    parser = argparse.ArgumentParser(description="Mode B Daily Macro Brief Generator")
    parser.add_argument("--send-tg", action="store_true", help="Send private review drafts to TG_CHAT_ID")
    parser.add_argument("--get-chat-id", action="store_true", help="List recent Telegram chat IDs via getUpdates")
    args = parser.parse_args()

    if args.get_chat_id:
        token = clean_tg_token(os.environ.get("TG_BOT_TOKEN", ""))
        if not token:
            print("ERROR: TG_BOT_TOKEN env var is required.", file=sys.stderr)
            return 1
        try:
            res = tg_api_call(token, "getUpdates")
        except TelegramApiError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        seen = {}
        for upd in res.get("result") or []:
            msg = upd.get("message") or upd.get("channel_post") or {}
            chat = msg.get("chat") or {}
            cid = chat.get("id")
            if cid is not None:
                seen[cid] = (chat.get("type"), chat.get("title") or chat.get("username") or chat.get("first_name"))
        if not seen:
            print("No chats found. Open your bot in Telegram, send /start, then rerun --get-chat-id.")
        else:
            for cid, (ctype, name) in seen.items():
                print(f"TG_CHAT_ID={cid}  (type={ctype}, name={name})")
        return 0

    ctx = build_context()
    highlights = detect_highlights(ctx)
    tg_html = build_tg_html(ctx, highlights)
    x = build_x_drafts(ctx, highlights)

    md_text = (
        f"# 每日盘前简报草稿（Mode B · {ctx['today']}）\n\n"
        f"## 1. Telegram 频道直发稿（可直接转发至 `public macro 每日数据汇总`）\n\n"
        f"```html\n{tg_html}\n```\n\n"
        f"## 2. X 中文主贴（不含外链）\n\n> " + x["zh_main"].replace("\n", "\n> ") + "\n\n"
        f"**评论区第 1 条：**\n> " + x["zh_reply"].replace("\n", "\n> ") + "\n\n"
        f"## 3. X English Main Post (No Link)\n\n> " + x["en_main"].replace("\n", "\n> ") + "\n\n"
        f"**Reply #1:**\n> " + x["en_reply"].replace("\n", "\n> ") + "\n"
    )
    OPS_DIR.mkdir(parents=True, exist_ok=True)
    OUT_MD.write_text(md_text, encoding="utf-8")
    print(f"[OK] Wrote preview to {OUT_MD}")

    if args.send_tg:
        token = clean_tg_token(os.environ.get("TG_BOT_TOKEN", ""))
        chat_id = clean_tg_chat_id(os.environ.get("TG_CHAT_ID", ""))
        if not token or not chat_id:
            print("ERROR: Both TG_BOT_TOKEN and TG_CHAT_ID env vars are required for --send-tg.", file=sys.stderr)
            return 1
        if ":" in chat_id:
            print("ERROR: TG_CHAT_ID contains ':' — it looks like TG_BOT_TOKEN was pasted into TG_CHAT_ID.", file=sys.stderr)
            return 1
        if token.lstrip("-").isdigit() or ":" not in token:
            print("ERROR: TG_BOT_TOKEN format invalid (expected '<digits>:<secret>') — check if TG_BOT_TOKEN and TG_CHAT_ID were swapped or truncated.", file=sys.stderr)
            return 1

        try:
            # Message 1: Clean ready-to-forward channel brief (no wrapper noise!)
            tg_api_call(token, "sendMessage", {
                "chat_id": chat_id,
                "text": tg_html,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            })
            # Message 2: Copy-ready X drafts for manual review
            x_msg = (
                "<b>[Mode B · X 草稿审阅]</b>\n\n"
                "<b>中文主贴（无外链）：</b>\n" + html.escape(x["zh_main"]) + "\n\n"
                "<b>中文评论区 #1：</b>\n" + html.escape(x["zh_reply"]) + "\n\n"
                "<b>English Main (No Link)：</b>\n" + html.escape(x["en_main"]) + "\n\n"
                "<b>English Reply #1：</b>\n" + html.escape(x["en_reply"])
            )
            tg_api_call(token, "sendMessage", {
                "chat_id": chat_id,
                "text": x_msg,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            })
        except TelegramApiError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        print("[OK] Sent 2 Mode B draft messages to TG_CHAT_ID.")
    else:
        print("\n--- Preview (dry-run; pass --send-tg to push privately) ---")
        print(x["zh_main"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
