"""
個股強弱：抓 Tiingo 日 K → 計算 → 輸出 site1/strength/data/latest.json 與 latest.js。

- 價格快取在 tools/strength/cache/，之後每次只補抓最近幾天，省 Tiingo 額度
- latest.js 讓頁面用 <script> 載入，直接雙擊 index.html（file://）也能看
- 平常由 strength_gui.py 的按鈕呼叫 run()，不需要下指令
"""

from __future__ import annotations

import csv
import json
import os
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

import pandas as pd
import requests

from strength_calc import compute_strength

TOOL_DIR = Path(__file__).resolve().parent
SITE_DIR = TOOL_DIR.parent.parent                   # site1/
OUT_DIR = SITE_DIR / "strength" / "data"
CACHE_DIR = TOOL_DIR / "cache"
WATCHLIST = TOOL_DIR / "watchlist.csv"
ENV_FILE = TOOL_DIR / ".env"

HISTORY_DAYS = 800          # 第一次抓約 2.2 年（12 個月報酬 + 200 日線都夠用）
REFETCH_OVERLAP_DAYS = 10   # 增量更新時往回重抓幾天，涵蓋除權息調整
TIINGO_URL = "https://api.tiingo.com/tiingo/daily/{sym}/prices"


# ── 設定 ──
def load_api_key() -> str:
    # GitHub Actions 用環境變數；本機用 .env
    if os.environ.get("TIINGO_API_KEY"):
        return os.environ["TIINGO_API_KEY"].strip()
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("TIINGO_API_KEY="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def save_api_key(key: str) -> None:
    lines = []
    if ENV_FILE.exists():
        lines = [l for l in ENV_FILE.read_text(encoding="utf-8").splitlines()
                 if not l.strip().startswith("TIINGO_API_KEY=")]
    lines.append(f"TIINGO_API_KEY={key.strip()}")
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


def load_watchlist() -> list[dict]:
    items = []
    with open(WATCHLIST, encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            sym = (row.get("symbol") or "").strip().upper()
            if not sym or sym.startswith("#"):
                continue
            items.append({
                "symbol": sym,
                "name": (row.get("name") or "").strip() or sym,
                "group": (row.get("group") or "").strip(),
                "benchmark": (row.get("benchmark") or "SPY").strip().upper() or "SPY",
                "is_benchmark": str(row.get("is_benchmark") or "0").strip() in ("1", "true", "TRUE", "是"),
            })
    if not items:
        raise ValueError("watchlist.csv 沒有任何代號")
    return items


# ── Tiingo 抓取（含快取）──
def _cache_path(sym: str) -> Path:
    return CACHE_DIR / f"{sym}.csv"


def _fetch_tiingo(sym: str, start: date, api_key: str) -> pd.DataFrame:
    resp = requests.get(
        TIINGO_URL.format(sym=sym.lower()),
        params={"startDate": start.isoformat(), "token": api_key},
        headers={"Content-Type": "application/json"},
        timeout=30,
    )
    if resp.status_code == 404:
        raise RuntimeError(f"{sym}：Tiingo 找不到這個代號")
    if resp.status_code == 429:
        raise RuntimeError("Tiingo 回傳 429：超過每小時請求上限，請稍後再更新")
    if resp.status_code in (401, 403):
        raise RuntimeError("Tiingo API 金鑰無效或未授權")
    resp.raise_for_status()
    rows = resp.json()
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"]).dt.tz_localize(None).dt.normalize()
    keep = ["date", "open", "high", "low", "close", "volume",
            "adjOpen", "adjHigh", "adjLow", "adjClose", "adjVolume", "divCash", "splitFactor"]
    return df[[c for c in keep if c in df.columns]]


def get_prices(sym: str, api_key: str, log: Callable[[str], None]) -> pd.Series:
    """回傳還原收盤價 Series；有快取就只補抓最近幾天。"""
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    path = _cache_path(sym)
    cached = pd.DataFrame()
    if path.exists():
        cached = pd.read_csv(path, parse_dates=["date"])

    if cached.empty:
        start = date.today() - timedelta(days=HISTORY_DAYS)
    else:
        start = cached["date"].max().date() - timedelta(days=REFETCH_OVERLAP_DAYS)

    new = _fetch_tiingo(sym, start, api_key)

    # 有除權息或分割時，舊的還原價會整段改變：比對重疊日期的 adjClose，不一致就整段重抓
    if not cached.empty and not new.empty:
        overlap = cached.merge(new, on="date", suffixes=("_old", "_new"))
        has_event = len(overlap) > 0 and (
            (overlap["adjClose_new"] / overlap["adjClose_old"] - 1).abs().max() > 1e-4
        )
        if has_event:
            log(f"  {sym}：近期有除權息／分割，整段重抓")
            new = _fetch_tiingo(sym, date.today() - timedelta(days=HISTORY_DAYS), api_key)
            cached = pd.DataFrame()

    merged = pd.concat([cached, new], ignore_index=True) if not cached.empty else new
    if merged.empty:
        return pd.Series(dtype=float)
    merged = merged.drop_duplicates("date", keep="last").sort_values("date")
    cutoff = pd.Timestamp(date.today() - timedelta(days=HISTORY_DAYS))
    merged = merged[merged["date"] >= cutoff]
    merged.to_csv(path, index=False)
    return merged.set_index("date")["adjClose"].astype(float)


# ── 主流程 ──
def run(api_key: str, log: Callable[[str], None] = print,
        progress: Callable[[int, int], None] | None = None) -> Path:
    if not api_key:
        raise ValueError("請先填入 Tiingo API 金鑰")
    watchlist = load_watchlist()
    symbols = list(dict.fromkeys(
        [w["symbol"] for w in watchlist] + [w["benchmark"] for w in watchlist]
    ))
    log(f"清單 {len(watchlist)} 檔，需抓取 {len(symbols)} 個代號（含基準）")

    prices: dict[str, pd.Series] = {}
    failed = []
    for i, sym in enumerate(symbols, 1):
        try:
            s = get_prices(sym, api_key, log)
            if len(s):
                prices[sym] = s
                log(f"[{i}/{len(symbols)}] {sym} ✓ 到 {s.index.max():%Y-%m-%d}（{len(s)} 筆）")
            else:
                failed.append(sym)
                log(f"[{i}/{len(symbols)}] {sym} ✗ 沒有資料")
        except RuntimeError as e:
            failed.append(sym)
            log(f"[{i}/{len(symbols)}] ✗ {e}")
            if "429" in str(e) or "金鑰" in str(e):
                raise
        except Exception as e:  # 網路等其他錯誤：記下來繼續下一檔
            failed.append(sym)
            log(f"[{i}/{len(symbols)}] {sym} ✗ {type(e).__name__}: {e}")
        if progress:
            progress(i, len(symbols))
        time.sleep(0.3)

    # 基準抓不到的，改用 SPY
    for w in watchlist:
        if w["benchmark"] not in prices:
            log(f"  {w['symbol']} 的基準 {w['benchmark']} 沒有資料，改用 SPY")
            w["benchmark"] = "SPY"

    log("計算強弱指標…")
    result = compute_strength(prices, watchlist)
    result["meta"]["generated_at"] = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    result["meta"]["source"] = "Tiingo 日 K（還原收盤價）"
    result["meta"]["failed"] = failed

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
    (OUT_DIR / "latest.json").write_text(payload, encoding="utf-8")
    (OUT_DIR / "latest.js").write_text(f"window.STRENGTH_DATA={payload};\n", encoding="utf-8")
    log(f"完成：資料日期 {result['meta']['as_of']}，已寫入 strength/data/")
    if failed:
        log(f"未成功：{', '.join(failed)}")
    return OUT_DIR / "latest.json"


if __name__ == "__main__":
    run(load_api_key())
