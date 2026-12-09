"""
個股強弱趨勢計算核心（純計算，不碰網路與檔案）。

輸入：每檔股票的日 K（以還原收盤價 adj_close 計算）
輸出：每檔最新一天的強弱指標 + 四象限軌跡 + 60 日走勢，供 strength/index.html 使用。

指標說明
--------
1. 趨勢階段（stage）：收盤價、50 日線、200 日線相對位置 + 200 日線斜率
   - uptrend  多頭排列：價 > 50 日 > 200 日，且 200 日線上彎
   - basing   築底轉強：價站回 50 日線，但 50 日線仍在 200 日線下（或 200 日線仍下彎）
   - pullback 回檔整理：價跌破 50 日線，但仍守在 200 日線上
   - weakening 跌破年線：價跌破 200 日線，但 50 日線仍在 200 日線上
   - downtrend 空頭排列：價 < 50 日 < 200 日
2. RS 分數（rs_score, 1–99）：加權報酬在整個清單（含基準 ETF）裡的百分位
   加權報酬 = 0.4×3 個月 + 0.2×1 個月 + 0.2×6 個月 + 0.2×12 個月（歷史不足時按可用權重重新分配）
3. 四象限（RRG 簡化版）：
   - rs_ratio：個股 ÷ 基準 的比值（先 EMA 平滑），除以自身 50 日均值 ×100；> 100 代表比基準強
   - rs_mom  ：rs_ratio 相對 20 個交易日前的變化 ×100；> 100 代表強度正在上升
"""

from __future__ import annotations

import math

import numpy as np
import pandas as pd

# ── 參數（集中放這裡，之後回測調參只改這裡）──
MA_SHORT = 50
MA_LONG = 200
SLOPE_LOOKBACK = 20          # 200 日線斜率：與 20 個交易日前比較
RET_WINDOWS = {"r1m": 21, "r3m": 63, "r6m": 126, "r12m": 252}
RET_WEIGHTS = {"r1m": 0.2, "r3m": 0.4, "r6m": 0.2, "r12m": 0.2}
RS_CHG_LOOKBACK = 5          # RS 分數週變化
RRG_SMOOTH_SPAN = 10         # 比值 EMA 平滑
RRG_NORM_WINDOW = 50         # rs_ratio 正規化視窗
RRG_MOM_LOOKBACK = 20        # rs_mom 回看天數（約 4 週）
TRAIL_POINTS = 5             # 四象限軌跡點數（含今天）
TRAIL_STEP = 5               # 每點間隔 5 個交易日（約一週）
SPARK_DAYS = 60
HIGH_WINDOW = 252

STAGE_LABELS = {
    "uptrend": "多頭排列",
    "basing": "築底轉強",
    "pullback": "回檔整理",
    "weakening": "跌破年線",
    "downtrend": "空頭排列",
}
QUADRANT_LABELS = {
    "leading": "領先",
    "weakening": "轉弱",
    "lagging": "落後",
    "improving": "改善",
}


def classify_stage(close: float, ma50: float, ma200: float, slope: float) -> str | None:
    """依收盤價與均線判斷趨勢階段；資料不足回傳 None。"""
    if any(v is None or (isinstance(v, float) and math.isnan(v)) for v in (close, ma50, ma200)):
        return None
    if close > ma50:
        if ma50 > ma200 and (slope is not None and not math.isnan(slope) and slope > 0):
            return "uptrend"
        return "basing"
    if close >= ma200:
        return "pullback"
    if ma50 >= ma200:
        return "weakening"
    return "downtrend"


def classify_quadrant(rs_ratio: float, rs_mom: float) -> str | None:
    if rs_ratio is None or rs_mom is None or math.isnan(rs_ratio) or math.isnan(rs_mom):
        return None
    if rs_ratio >= 100:
        return "leading" if rs_mom >= 100 else "weakening"
    return "improving" if rs_mom >= 100 else "lagging"


def _per_symbol_frame(close: pd.Series) -> pd.DataFrame:
    """單一標的的均線、報酬、階段。"""
    df = pd.DataFrame({"close": close})
    df["ma50"] = close.rolling(MA_SHORT).mean()
    df["ma200"] = close.rolling(MA_LONG).mean()
    df["ma200_slope"] = df["ma200"] / df["ma200"].shift(SLOPE_LOOKBACK) - 1
    for k, n in RET_WINDOWS.items():
        df[k] = close / close.shift(n) - 1

    # 加權報酬：缺的期間不計，權重按剩下的重新分配
    num = pd.Series(0.0, index=df.index)
    den = pd.Series(0.0, index=df.index)
    for k, w in RET_WEIGHTS.items():
        ok = df[k].notna()
        num = num + df[k].fillna(0) * w
        den = den + ok * w
    # 至少要有 3 個月報酬才算
    df["rs_weighted"] = np.where(df["r3m"].notna() & (den > 0), num / den.replace(0, np.nan), np.nan)

    df["stage"] = [
        classify_stage(c, a, b, s)
        for c, a, b, s in zip(df["close"], df["ma50"], df["ma200"], df["ma200_slope"])
    ]
    df["high_52w"] = close.rolling(HIGH_WINDOW, min_periods=1).max()
    df["dist_high"] = close / df["high_52w"] - 1
    return df


def _rrg(close: pd.Series, bench: pd.Series) -> pd.DataFrame:
    """個股相對基準的 RRG 座標。"""
    aligned = pd.concat([close, bench], axis=1, join="inner").dropna()
    aligned.columns = ["s", "b"]
    ratio = (aligned["s"] / aligned["b"]).ewm(span=RRG_SMOOTH_SPAN, adjust=False).mean()
    rs_ratio = 100 * ratio / ratio.rolling(RRG_NORM_WINDOW).mean()
    rs_mom = 100 * rs_ratio / rs_ratio.shift(RRG_MOM_LOOKBACK)
    return pd.DataFrame({"rs_ratio": rs_ratio, "rs_mom": rs_mom})


def _r(v, nd=4):
    """轉成可寫進 JSON 的數字（NaN → None）。"""
    if v is None:
        return None
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, nd)


def compute_strength(prices: dict[str, pd.Series], watchlist: list[dict]) -> dict:
    """
    prices   : {symbol: 還原收盤價 Series（index 為日期，已排序）}
    watchlist: [{symbol, name, group, benchmark, is_benchmark}]
    回傳可直接序列化成 JSON 的 dict。
    """
    frames: dict[str, pd.DataFrame] = {}
    for item in watchlist:
        sym = item["symbol"]
        if sym in prices and len(prices[sym]) > 0:
            frames[sym] = _per_symbol_frame(prices[sym])

    if not frames:
        raise ValueError("沒有任何可計算的價格資料")

    # RS 分數：每天在整個池子裡排百分位
    rs_table = pd.DataFrame({s: f["rs_weighted"] for s, f in frames.items()})
    pct = rs_table.rank(axis=1, pct=False)
    n_valid = rs_table.notna().sum(axis=1)
    score = ((pct.sub(1).div((n_valid - 1).replace(0, np.nan), axis=0)) * 98 + 1).round()
    score_chg = score - score.shift(RS_CHG_LOOKBACK)

    # 以最新共同交易日為「資料日期」
    as_of = max(f.index.max() for f in frames.values())

    out_stocks = []
    for item in watchlist:
        sym = item["symbol"]
        if sym not in frames:
            out_stocks.append({**item, "error": "無價格資料"})
            continue
        f = frames[sym]
        last_date = f.index.max()
        last = f.loc[last_date]
        prev_close = f["close"].iloc[-2] if len(f) >= 2 else np.nan

        # 階段已持續幾天
        stages = f["stage"].tolist()
        cur_stage = stages[-1]
        stage_days = 0
        for s in reversed(stages):
            if s == cur_stage and s is not None:
                stage_days += 1
            else:
                break

        # RRG（基準自己不畫）
        bench = item.get("benchmark") or "SPY"
        rrg_now = {"rs_ratio": None, "rs_mom": None, "quadrant": None}
        trail = []
        if not item.get("is_benchmark") and bench in prices and bench != sym:
            rrg = _rrg(prices[sym], prices[bench]).dropna()
            if len(rrg) > 0:
                lr = rrg.iloc[-1]
                rrg_now = {
                    "rs_ratio": _r(lr["rs_ratio"], 2),
                    "rs_mom": _r(lr["rs_mom"], 2),
                    "quadrant": classify_quadrant(lr["rs_ratio"], lr["rs_mom"]),
                }
                idxs = [len(rrg) - 1 - i * TRAIL_STEP for i in range(TRAIL_POINTS)]
                idxs = sorted(i for i in idxs if i >= 0)
                trail = [
                    {
                        "date": rrg.index[i].strftime("%Y-%m-%d"),
                        "rs_ratio": _r(rrg["rs_ratio"].iloc[i], 2),
                        "rs_mom": _r(rrg["rs_mom"].iloc[i], 2),
                    }
                    for i in idxs
                ]

        spark = [_r(v, 2) for v in f["close"].tail(SPARK_DAYS).tolist()]
        sc = score[sym].get(last_date) if sym in score else np.nan
        scc = score_chg[sym].get(last_date) if sym in score_chg else np.nan

        out_stocks.append({
            "symbol": sym,
            "name": item.get("name") or sym,
            "group": item.get("group") or "",
            "benchmark": bench,
            "is_benchmark": bool(item.get("is_benchmark")),
            "date": last_date.strftime("%Y-%m-%d"),
            "stale": bool(last_date < as_of),
            "close": _r(last["close"], 2),
            "chg1d": _r(last["close"] / prev_close - 1 if prev_close else None),
            "ma50": _r(last["ma50"], 2),
            "ma200": _r(last["ma200"], 2),
            "ma50_gap": _r(last["close"] / last["ma50"] - 1 if last["ma50"] else None),
            "ma200_gap": _r(last["close"] / last["ma200"] - 1 if last["ma200"] else None),
            "ma200_slope": _r(last["ma200_slope"]),
            "stage": cur_stage,
            "stage_label": STAGE_LABELS.get(cur_stage),
            "stage_days": stage_days if cur_stage else None,
            "r1m": _r(last["r1m"]),
            "r3m": _r(last["r3m"]),
            "r6m": _r(last["r6m"]),
            "r12m": _r(last["r12m"]),
            "rs_score": None if pd.isna(sc) else int(sc),
            "rs_chg": None if pd.isna(scc) else int(scc),
            "dist_high": _r(last["dist_high"]),
            "high_52w": _r(last["high_52w"], 2),
            **rrg_now,
            "quadrant_label": QUADRANT_LABELS.get(rrg_now["quadrant"]),
            "trail": trail,
            "spark": spark,
        })

    return {
        "meta": {
            "as_of": as_of.strftime("%Y-%m-%d"),
            "params": {
                "ma": [MA_SHORT, MA_LONG],
                "rs_weights": RET_WEIGHTS,
                "rrg_norm_window": RRG_NORM_WINDOW,
                "rrg_mom_lookback": RRG_MOM_LOOKBACK,
                "trail_step_days": TRAIL_STEP,
            },
            "stage_labels": STAGE_LABELS,
            "quadrant_labels": QUADRANT_LABELS,
        },
        "stocks": out_stocks,
    }
