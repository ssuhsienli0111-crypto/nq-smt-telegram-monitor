#!/usr/bin/env python3
"""
NQ Futures ICT + SMT V4.2 Automated Trade Journal & Breakeven-Defense Ledger
============================================================================
Records EVERY single trade opened by all 9 live V4.2 Full-Spectrum Verified
ICT+SMT engines (1m~4H Live-Desk + 8-Point Neighborhood Passed) including:
  - 1m  V4.2 Asia Unicorn (Asia H/L Triad NQ-Sweep + Breaker+FVG, NY Cash AM)
  - 3m  V4.2 London H/L Pure iFVG (NQ-Sweep + Pure iFVG, NY PM)
  - 15m V4.1 ICT Unicorn (London H/L Sweep + Breaker Block & 3K FVG Overlap)
  - 30m V4.1 48H + FVG + Daily EMA20 + 1.5ATR (4R + 4h Stale Cut)
  - 1H  V4.1 Flagship 48H + EMA20 (5R + 6h Stale Cut)
  - 1H  V4.1 PDH/PDL Pure iFVG (5R + 6h Stale Cut)
  - 15m V4.1 NY PM OTE 61.8% (12H + Pure iFVG + 2h Stale Cut)
  - 5m  V4.1 12H Prop King (NQ Sweep + iFVG + EMA20 + OTE 61.8% + 2R Partial)
  - 5m  V4.1 London Asia + EMA20 + OTE 61.8% + 2R Partial

Explicit Final Outcome Tags:
  TP / PART_BE / BE / STALE / TIME_BE / TIME_WIN / TIME_LOSS / SL / OPEN_BE / OPEN
"""

import csv
import json
import time
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from monitor import (
    fetch_live_chart,
    align_data,
    compute_atr,
    check_cisd_at,
    check_ifvg_at,
)
from daily_research import attach_causal_htf_levels

REPO_DIR = Path(__file__).resolve().parent
DOCS_DIR = REPO_DIR / "docs"
JOURNAL_DIR = REPO_DIR / "journal"
FRICTION_PTS = 1.25  # TV-exact $25 RT = 1.25 NQ pts


def compute_midnight_open_arr(df: pd.DataFrame) -> np.ndarray:
    ts_et = df.index.tz_convert("America/New_York")
    dates = ts_et.date
    opens = df["nq_open"].to_numpy()
    mo = np.full(len(df), np.nan)
    cur = np.nan
    last_d = None
    for i in range(len(df)):
        if dates[i] != last_d:
            cur = float(opens[i])
            last_d = dates[i]
        mo[i] = cur
    return mo


def attach_london_hl(df: pd.DataFrame) -> pd.DataFrame:
    """Strictly causal Completed London Session H/L (02-05 ET -> valid 05-17 ET)."""
    out = df.copy()
    hours = df.index.tz_convert("America/New_York").hour.to_numpy()
    n = len(df)
    h_nq, l_nq = df["nq_high"].to_numpy(), df["nq_low"].to_numpy()
    h_es, l_es = df["es_high"].to_numpy(), df["es_low"].to_numpy()
    h_ym, l_ym = df["ym_high"].to_numpy(), df["ym_low"].to_numpy()

    lh = [np.full(n, np.nan) for _ in range(3)]
    ll = [np.full(n, np.nan) for _ in range(3)]
    ch = [-1e9, -1e9, -1e9]; cl = [1e9, 1e9, 1e9]
    fh = [np.nan, np.nan, np.nan]; fl = [np.nan, np.nan, np.nan]
    in_l = False
    for i in range(n):
        hr = int(hours[i])
        if 2 <= hr < 5:
            if not in_l:
                ch = [h_nq[i], h_es[i], h_ym[i]]
                cl = [l_nq[i], l_es[i], l_ym[i]]
            else:
                if h_nq[i] > ch[0]: ch[0] = h_nq[i]
                if l_nq[i] < cl[0]: cl[0] = l_nq[i]
                if h_es[i] > ch[1]: ch[1] = h_es[i]
                if l_es[i] < cl[1]: cl[1] = l_es[i]
                if h_ym[i] > ch[2]: ch[2] = h_ym[i]
                if l_ym[i] < cl[2]: cl[2] = l_ym[i]
            in_l = True
        else:
            if in_l:
                fh, fl = list(ch), list(cl)
                in_l = False
            if 5 <= hr < 17:
                lh[0][i], ll[0][i] = fh[0], fl[0]
                lh[1][i], ll[1][i] = fh[1], fl[1]
                lh[2][i], ll[2][i] = fh[2], fl[2]
    out["ldn_h_nq"], out["ldn_l_nq"] = lh[0], ll[0]
    out["ldn_h_es"], out["ldn_l_es"] = lh[1], ll[1]
    out["ldn_h_ym"], out["ldn_l_ym"] = lh[2], ll[2]
    return out


def resample_ohlc_bar(df_raw: pd.DataFrame, rule: str) -> pd.DataFrame:
    agg = {}
    for s in ("nq", "es", "ym"):
        agg[f"{s}_open"] = "first"
        agg[f"{s}_high"] = "max"
        agg[f"{s}_low"] = "min"
        agg[f"{s}_close"] = "last"
    return df_raw[list(agg.keys())].resample(rule, label="left", closed="left").agg(agg).dropna()


def resample_30m_from_15m(df15_raw: pd.DataFrame) -> pd.DataFrame:
    return resample_ohlc_bar(df15_raw, "30min")


def compute_unicorn_arrays(df: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Causal ICT Unicorn (Breaker Block + 3K FVG overlap) matching Pine V4.1 line-for-line."""
    o = df["nq_open"].to_numpy()
    h = df["nq_high"].to_numpy()
    l = df["nq_low"].to_numpy()
    c = df["nq_close"].to_numpy()
    n = len(df)
    h2 = np.roll(h, 2); h2[:2] = np.nan
    l2 = np.roll(l, 2); l2[:2] = np.nan
    b_uni = np.zeros(n, dtype=bool)
    s_uni = np.zeros(n, dtype=bool)
    b_lim = np.full(n, np.nan)
    s_lim = np.full(n, np.nan)

    for i in np.flatnonzero((c > o) & (l > h2)):
        if i < 16:
            continue
        f_lo, f_hi = h[i - 2], l[i]
        rel = int(np.argmax(h[i - 12:i - 2]))
        bk_i = i - 12 + rel
        bk_lo, bk_hi = min(o[bk_i], c[bk_i]), max(o[bk_i], c[bk_i])
        if c[i] > h[bk_i]:
            if min(f_hi, bk_hi) >= max(f_lo, bk_lo) or abs(f_hi - bk_hi) <= (f_hi - f_lo):
                b_uni[i] = True
                b_lim[i] = 0.5 * (f_lo + f_hi)

    for i in np.flatnonzero((c < o) & (h < l2)):
        if i < 16:
            continue
        f_lo, f_hi = h[i], l[i - 2]
        rel = int(np.argmin(l[i - 12:i - 2]))
        bk_i = i - 12 + rel
        bk_lo, bk_hi = min(o[bk_i], c[bk_i]), max(o[bk_i], c[bk_i])
        if c[i] < l[bk_i]:
            if min(f_hi, bk_hi) >= max(f_lo, bk_lo) or abs(f_lo - bk_lo) <= (f_hi - f_lo):
                s_uni[i] = True
                s_lim[i] = 0.5 * (f_lo + f_hi)
    return b_uni, s_uni, b_lim, s_lim


def classify_session_et(ts_et: pd.Timestamp) -> tuple[str, str]:
    hm = ts_et.hour * 60 + ts_et.minute
    if 120 <= hm < 300:
        return "倫敦 KZ (02-05 ET)", "⭐⭐⭐ V4.1 S+ 黃金時段"
    if 810 <= hm < 960:
        return "紐約尾盤 KZ (13:30-16 ET)", "⭐⭐⭐ V4.1 S+ 黃金時段"
    if 510 <= hm < 720:
        return "紐約早盤 (08:30-12 ET)", "⭐⭐⭐ 獨角獸/5m早盤有效"
    if 720 <= hm < 810:
        return "紐約午休 (12-13:30 ET)", "⚠️ B級 午休時段"
    if hm >= 1080 or hm < 120:
        return "亞洲盤 (18-02 ET)", "⚠️ B級 亞盤時段"
    return "非高峰時段", "⚠️ B級 非高峰"


def attach_daily_and_weekly_maps(
    df: pd.DataFrame,
    daily_maps: dict[str, pd.Series],
    weekly_maps: dict[str, pd.Series],
) -> pd.DataFrame:
    out = df.copy()
    ts_et = df.index.tz_convert("America/New_York")
    dates = pd.Series(ts_et.date)
    iso = ts_et.isocalendar()
    weeks = pd.Series((iso.year.astype(str) + "-" + iso.week.astype(str)).to_numpy())
    for col, s in daily_maps.items():
        reidx = s.reindex(pd.Index(dates.unique()).union(s.index)).sort_index().ffill()
        out[col] = dates.map(reidx).to_numpy()
    for col, s in weekly_maps.items():
        out[col] = weeks.map(s).ffill().to_numpy()
    return out


def build_daily_weekly_maps() -> tuple[dict[str, pd.Series], dict[str, pd.Series], pd.DataFrame]:
    nq1d, _ = fetch_live_chart("NQ=F", "1d", "365d"); time.sleep(0.15)
    es1d, _ = fetch_live_chart("ES=F", "1d", "365d"); time.sleep(0.15)
    ym1d, _ = fetch_live_chart("YM=F", "1d", "365d"); time.sleep(0.15)

    def _clean_d(d: pd.DataFrame) -> pd.DataFrame:
        idx = d.index.tz_convert("America/New_York").date if d.index.tz else d.index.date
        x = pd.DataFrame({
            "h": d["high"].astype(float).to_numpy(),
            "l": d["low"].astype(float).to_numpy(),
            "c": d["close"].astype(float).to_numpy(),
        }, index=idx)
        return x[~x.index.duplicated(keep="last")].sort_index()

    dnq, des, dym = _clean_d(nq1d), _clean_d(es1d), _clean_d(ym1d)
    daily_maps = {
        "ema20_1d": dnq["c"].ewm(span=20, adjust=False).mean().shift(1),
        "dr20_mid": 0.5 * (dnq["h"].rolling(20).max().shift(1) + dnq["l"].rolling(20).min().shift(1)),
        "dr60_mid": 0.5 * (dnq["h"].rolling(60).max().shift(1) + dnq["l"].rolling(60).min().shift(1)),
    }

    def _wk_hl(ddf: pd.DataFrame) -> pd.DataFrame:
        iso = pd.to_datetime(ddf.index).isocalendar()
        wk_key = (iso.year.astype(str) + "-" + iso.week.astype(str)).to_numpy()
        return ddf.groupby(wk_key, sort=False).agg(h=("h", "max"), l=("l", "min")).shift(1)

    wnq, wes, wym = _wk_hl(dnq), _wk_hl(des), _wk_hl(dym)
    weekly_maps = {
        "pwh_nq": wnq["h"], "pwl_nq": wnq["l"],
        "pwh_es": wes["h"], "pwl_es": wes["l"],
        "pwh_ym": wym["h"], "pwl_ym": wym["l"],
    }
    return daily_maps, weekly_maps, dnq


def generate_engine_journal(
    df: pd.DataFrame,
    engine_id: str,
    engine_name: str,
    tf: str,
    lookback: int,
    sw: int,
    min_atr: float,
    sl_buf: float,
    rr: float,
    be_r: float,
    min_r: float,
    max_hold: int,
    liq_src: str = "rolling",
    trigger: str = "fvg",
    htf_filt: str = "none",
    session: str = "ldn_nypm",
    use_ym: bool = False,
    entry_mode: str = "mkt",  # "mkt", "ote62", "uni_ce"
    max_wait: int = 6,
    sl_mode: str = "wick",
    partial_r: float = 0.0,
    stale_bars: int = 0,
    smt_mode: str = "both",
) -> list[dict[str, Any]]:
    nq_df = df[["nq_open", "nq_high", "nq_low", "nq_close"]].rename(
        columns={"nq_open": "open", "nq_high": "high", "nq_low": "low", "nq_close": "close"}
    )
    atr = compute_atr(nq_df, 14).to_numpy()
    o, h, l, c = (
        df["nq_open"].to_numpy(),
        df["nq_high"].to_numpy(),
        df["nq_low"].to_numpy(),
        df["nq_close"].to_numpy(),
    )
    es_h, es_l = df["es_high"].to_numpy(), df["es_low"].to_numpy()
    ym_h, ym_l = df["ym_high"].to_numpy(), df["ym_low"].to_numpy()
    mo = compute_midnight_open_arr(df)
    ema20 = df["ema20_1d"].to_numpy() if "ema20_1d" in df.columns else np.full(len(df), np.nan)
    dr20 = df["dr20_mid"].to_numpy() if "dr20_mid" in df.columns else np.full(len(df), np.nan)
    dr60 = df["dr60_mid"].to_numpy() if "dr60_mid" in df.columns else np.full(len(df), np.nan)
    n = len(df)
    idx = df.index

    nq_wh, nq_wl = pd.Series(h).rolling(sw).max().to_numpy(), pd.Series(l).rolling(sw).min().to_numpy()
    es_wh, es_wl = pd.Series(es_h).rolling(sw).max().to_numpy(), pd.Series(es_l).rolling(sw).min().to_numpy()
    ym_wh, ym_wl = pd.Series(ym_h).rolling(sw).max().to_numpy(), pd.Series(ym_l).rolling(sw).min().to_numpy()

    if liq_src == "pdhl":
        nq_rh, nq_rl = df["pdh_nq"].to_numpy(), df["pdl_nq"].to_numpy()
        es_rh, es_rl = df["pdh_es"].to_numpy(), df["pdl_es"].to_numpy()
        ym_rh, ym_rl = df["pdh_ym"].to_numpy(), df["pdl_ym"].to_numpy()
        liq_label_l, liq_label_s = "前日低點 PDL", "前日高點 PDH"
    elif liq_src == "pwhl":
        nq_rh, nq_rl = df["pwh_nq"].to_numpy(), df["pwl_nq"].to_numpy()
        es_rh, es_rl = df["pwh_es"].to_numpy(), df["pwl_es"].to_numpy()
        ym_rh, ym_rl = df["pwh_ym"].to_numpy(), df["pwl_ym"].to_numpy()
        liq_label_l, liq_label_s = "前週低點 PWL", "前週高點 PWH"
    elif liq_src == "asia":
        nq_rh, nq_rl = df["asia_h_nq"].to_numpy(), df["asia_l_nq"].to_numpy()
        es_rh, es_rl = df["asia_h_es"].to_numpy(), df["asia_l_es"].to_numpy()
        ym_rh, ym_rl = df["asia_h_ym"].to_numpy(), df["asia_l_ym"].to_numpy()
        liq_label_l, liq_label_s = "亞盤低點 (18-02 ET)", "亞盤高點 (18-02 ET)"
    elif liq_src == "ldnhl":
        nq_rh, nq_rl = df["ldn_h_nq"].to_numpy(), df["ldn_l_nq"].to_numpy()
        es_rh, es_rl = df["ldn_h_es"].to_numpy(), df["ldn_l_es"].to_numpy()
        ym_rh, ym_rl = df["ldn_h_ym"].to_numpy(), df["ldn_l_ym"].to_numpy()
        liq_label_l, liq_label_s = "倫敦低點 (02-05 ET)", "倫敦高點 (02-05 ET)"
    else:
        nq_rh = pd.Series(h).rolling(lookback).max().shift(sw).to_numpy()
        nq_rl = pd.Series(l).rolling(lookback).min().shift(sw).to_numpy()
        es_rh = pd.Series(es_h).rolling(lookback).max().shift(sw).to_numpy()
        es_rl = pd.Series(es_l).rolling(lookback).min().shift(sw).to_numpy()
        ym_rh = pd.Series(ym_h).rolling(lookback).max().shift(sw).to_numpy()
        ym_rl = pd.Series(ym_l).rolling(lookback).min().shift(sw).to_numpy()
        liq_label_l, liq_label_s = f"{lookback}根K滾動低點", f"{lookback}根K滾動高點"

    nq_sw_l = (~np.isnan(nq_rl)) & (nq_wl < nq_rl)
    es_sw_l = (~np.isnan(es_rl)) & (es_wl < es_rl)
    ym_sw_l = (~np.isnan(ym_rl)) & (ym_wl < ym_rl)
    nq_sw_h = (~np.isnan(nq_rh)) & (nq_wh > nq_rh)
    es_sw_h = (~np.isnan(es_rh)) & (es_wh > es_rh)
    ym_sw_h = (~np.isnan(ym_rh)) & (ym_wh > ym_rh)

    bull_nq_sw = nq_sw_l & (~es_sw_l) & ((~ym_sw_l) if use_ym else True)
    bull_es_sw = es_sw_l & (~nq_sw_l) & (ym_sw_l if use_ym else True)
    bear_nq_sw = nq_sw_h & (~es_sw_h) & ((~ym_sw_h) if use_ym else True)
    bear_es_sw = es_sw_h & (~nq_sw_h) & (ym_sw_h if use_ym else True)

    if smt_mode == "nq_only":
        bull_smt, bear_smt = bull_nq_sw, bear_nq_sw
    else:
        bull_smt, bear_smt = (bull_nq_sw | bull_es_sw), (bear_nq_sw | bear_es_sw)

    ts_et_idx = idx.tz_convert("America/New_York")
    hm = ts_et_idx.hour * 60 + ts_et_idx.minute
    if session == "all":
        sess_ok = np.ones(n, dtype=bool)
    elif session == "ldn":
        sess_ok = (hm >= 120) & (hm < 300)
    elif session == "ny_cash_am":
        sess_ok = (hm >= 570) & (hm < 720)
    elif session == "ny_pm":
        sess_ok = (hm >= 810) & (hm < 960)
    elif session == "ldn_nypm":
        sess_ok = ((hm >= 120) & (hm < 300)) | ((hm >= 810) & (hm < 960))
    else:
        sess_ok = ((hm >= 120) & (hm < 300)) | ((hm >= 510) & (hm < 720)) | ((hm >= 810) & (hm < 960))

    h_s2, l_s2 = pd.Series(h).shift(2).to_numpy(), pd.Series(l).shift(2).to_numpy()
    bull_true_fvg = (c > o) & (l > h_s2)
    bear_true_fvg = (c < o) & (h < l_s2)
    bull_disp = bull_true_fvg | ((c > o) & ((c - o) >= 0.55 * np.maximum(0.25, h - l)))
    bear_disp = bear_true_fvg | ((c < o) & ((o - c) >= 0.55 * np.maximum(0.25, h - l)))
    b_fvg = (~np.isnan(nq_rl)) & (c > nq_rl) & bull_disp
    s_fvg = (~np.isnan(nq_rh)) & (c < nq_rh) & bear_disp
    b_tfvg = (~np.isnan(nq_rl)) & (c > nq_rl) & bull_true_fvg
    s_tfvg = (~np.isnan(nq_rh)) & (c < nq_rh) & bear_true_fvg

    b_uni, s_uni, b_uni_lim, s_uni_lim = compute_unicorn_arrays(df) if trigger == "unicorn" else (np.zeros(n, bool), np.zeros(n, bool), np.full(n, np.nan), np.full(n, np.nan))
    b_ci = np.zeros(n, dtype=bool)
    s_ci = np.zeros(n, dtype=bool)
    b_if = np.zeros(n, dtype=bool)
    s_if = np.zeros(n, dtype=bool)
    if trigger in ("ifvg", "cisd_ifvg", "any"):
        for i in np.flatnonzero(bull_smt | bear_smt):
            if trigger in ("cisd_ifvg", "any"):
                bc, sc = check_cisd_at(df, i)
                b_ci[i], s_ci[i] = bc, sc
            bi, si = check_ifvg_at(df, i)
            b_if[i], s_if[i] = bi, si

    if trigger == "unicorn":
        b_conf, s_conf = b_uni, s_uni
    elif trigger == "fvg":
        b_conf, s_conf = b_fvg, s_fvg
    elif trigger == "true_fvg":
        b_conf, s_conf = b_tfvg, s_tfvg
    elif trigger == "ifvg":
        b_conf, s_conf = b_if, s_if
    elif trigger == "cisd_ifvg":
        b_conf, s_conf = (b_ci | b_if), (s_ci | s_if)
    else:
        b_conf, s_conf = (b_fvg | b_ci | b_if), (s_fvg | s_ci | s_if)

    if htf_filt == "ema20_trend":
        b_htf = (~np.isnan(ema20)) & (c > ema20)
        s_htf = (~np.isnan(ema20)) & (c < ema20)
    elif htf_filt == "dr20_trend":
        b_htf = (~np.isnan(dr20)) & (c > dr20)
        s_htf = (~np.isnan(dr20)) & (c < dr20)
    elif htf_filt == "dr60_trend":
        b_htf = (~np.isnan(dr60)) & (c > dr60)
        s_htf = (~np.isnan(dr60)) & (c < dr60)
    else:
        b_htf = s_htf = np.ones(n, dtype=bool)

    b_sig = bull_smt & b_conf & b_htf & sess_ok & (atr >= min_atr)
    s_sig = bear_smt & s_conf & s_htf & sess_ok & (atr >= min_atr)

    trades: list[dict[str, Any]] = []
    last_exit = -999
    last_l = last_s = -999
    gap = max(4, sw)
    start_i = max(lookback + sw + 5, 60)

    for i in range(start_i, n - 1):
        d = 0
        if b_sig[i] and (i - last_l) >= gap:
            d = 1; last_l = i
        elif s_sig[i] and (i - last_s) >= gap:
            d = -1; last_s = i
        if d == 0 or (i - last_exit) < 3:
            continue

        cur_atr = float(atr[i])
        if np.isnan(cur_atr) or cur_atr <= 0:
            continue
        anc = float(nq_wl[i]) if d == 1 else float(nq_wh[i])

        if entry_mode == "mkt":
            eb = i + 1
            if eb >= n:
                continue
            ep = float(o[eb])
            if sl_mode == "atr":
                risk = max(min_r, cur_atr * sl_buf)
                sl = (ep - risk) if d == 1 else (ep + risk)
                sl_rule = f"波動率 {sl_buf} ATR (風險 {risk:.1f} 點)"
            else:
                sl = (anc - cur_atr * sl_buf) if d == 1 else (anc + cur_atr * sl_buf)
                raw_risk = (ep - sl) if d == 1 else (sl - ep)
                if raw_risk > cur_atr * 3.0:
                    continue
                if raw_risk < min_r:
                    sl = (ep - min_r) if d == 1 else (ep + min_r)
                    risk = min_r
                else:
                    risk = raw_risk
                sl_rule = f"掃蕩影線 + {sl_buf} ATR (風險 {risk:.1f} 點)"
            entry_method = "收盤確認市價進場"
            same_bar_ok = True
        else:
            sl = (anc - cur_atr * sl_buf) if d == 1 else (anc + cur_atr * sl_buf)
            if entry_mode == "uni_ce":
                lpx = float(b_uni_lim[i]) if d == 1 else float(s_uni_lim[i])
                lim_lbl = "獨角獸 Breaker+FVG 中點掛單"
            else:
                lpx = (float(h[i]) - 0.618 * (float(h[i]) - anc)) if d == 1 else (float(l[i]) + 0.618 * (anc - float(l[i])))
                lim_lbl = "ICT OTE 61.8% 限價回踩"
            sig_c = float(c[i])
            if np.isnan(lpx):
                continue
            if d == 1 and (lpx >= sig_c or lpx <= sl + min_r * 0.5):
                continue
            if d == -1 and (lpx <= sig_c or lpx >= sl - min_r * 0.5):
                continue
            raw_sig_r = max(min_r, abs(sig_c - sl))
            runaway = (sig_c + raw_sig_r * 2.0) if d == 1 else (sig_c - raw_sig_r * 2.0)
            eb, ep = -1, np.nan
            for k in range(i + 1, min(n, i + max_wait + 1)):
                if d == 1:
                    if l[k] <= (lpx - 0.50):
                        ep, eb = min(float(o[k]), lpx), k; break
                    if h[k] >= runaway:
                        break
                else:
                    if h[k] >= (lpx + 0.50):
                        ep, eb = max(float(o[k]), lpx), k; break
                    if l[k] <= runaway:
                        break
            if eb < 0:
                continue
            raw_risk = (ep - sl) if d == 1 else (sl - ep)
            if raw_risk > cur_atr * 3.0:
                continue
            if raw_risk < min_r:
                sl = (ep - min_r) if d == 1 else (ep + min_r)
                risk = min_r
            else:
                risk = raw_risk
            sl_rule = f"掃蕩影線 + {sl_buf} ATR (風險 {risk:.1f} 點)"
            entry_method = f"{lim_lbl} (掛單 {lpx:.2f})"
            same_bar_ok = False

        init_sl = sl
        cur_sl = sl
        be_px = (ep + risk * be_r) if d == 1 else (ep - risk * be_r)
        part_px = (ep + risk * partial_r) if d == 1 else (ep - risk * partial_r)
        tp = (ep + risk * rr) if d == 1 else (ep - risk * rr)
        be_done = False
        part_done = False
        realized = 0.0
        rem_w = 1.0
        be_hit_time_et = None
        mfe_pts = 0.0
        mae_pts = 0.0

        closed = False
        reason = "OPEN"
        xb = n - 1
        xp = float(c[n - 1])

        start_j = eb
        if not same_bar_ok:
            if (d == 1 and l[eb] <= cur_sl) or (d == -1 and h[eb] >= cur_sl):
                xb, xp, reason, closed = eb, cur_sl, "SL", True
                realized = (xp - ep) if d == 1 else (ep - xp)
                rem_w = 0.0; mae_pts = risk; start_j = n
            else:
                fav = (float(h[eb]) - ep) if d == 1 else (ep - float(l[eb]))
                adv = (ep - float(l[eb])) if d == 1 else (float(h[eb]) - ep)
                mfe_pts = max(mfe_pts, fav); mae_pts = max(mae_pts, adv); start_j = eb + 1

        max_j = min(n, eb + max_hold + 1)
        for j in range(start_j, max_j):
            if d == 1:
                adv, fav = ep - float(l[j]), float(h[j]) - ep
                if adv > mae_pts: mae_pts = adv
                if l[j] <= cur_sl:
                    xb, xp = j, cur_sl; realized += rem_w * (xp - ep); rem_w = 0.0
                    reason = "PART_BE" if part_done else ("BE" if be_done else "SL")
                    closed = True; break
                if fav > mfe_pts: mfe_pts = fav
                if partial_r > 0 and not part_done and h[j] >= part_px:
                    realized += 0.5 * (risk * partial_r); rem_w = 0.5; part_done = True
                    cur_sl = max(cur_sl, ep + FRICTION_PTS); be_done = True
                    if be_hit_time_et is None:
                        be_hit_time_et = idx[j].tz_convert("America/New_York").strftime("%Y-%m-%d %H:%M ET")
                if h[j] >= tp:
                    xb, xp = j, tp; realized += rem_w * (xp - ep); rem_w = 0.0; be_done = True
                    if be_hit_time_et is None:
                        be_hit_time_et = idx[j].tz_convert("America/New_York").strftime("%Y-%m-%d %H:%M ET")
                    reason = "TP"; closed = True; break
                if not be_done and h[j] >= be_px:
                    cur_sl = max(cur_sl, ep + FRICTION_PTS); be_done = True
                    be_hit_time_et = idx[j].tz_convert("America/New_York").strftime("%Y-%m-%d %H:%M ET")
                if stale_bars > 0 and not be_done and not part_done and (j - eb) == stale_bars and c[j] < ep:
                    xb, xp = j, float(c[j]); realized += rem_w * (xp - ep); rem_w = 0.0
                    reason = "STALE"; closed = True; break
            else:
                adv, fav = float(h[j]) - ep, ep - float(l[j])
                if adv > mae_pts: mae_pts = adv
                if h[j] >= cur_sl:
                    xb, xp = j, cur_sl; realized += rem_w * (ep - xp); rem_w = 0.0
                    reason = "PART_BE" if part_done else ("BE" if be_done else "SL")
                    closed = True; break
                if fav > mfe_pts: mfe_pts = fav
                if partial_r > 0 and not part_done and l[j] <= part_px:
                    realized += 0.5 * (risk * partial_r); rem_w = 0.5; part_done = True
                    cur_sl = min(cur_sl, ep - FRICTION_PTS); be_done = True
                    if be_hit_time_et is None:
                        be_hit_time_et = idx[j].tz_convert("America/New_York").strftime("%Y-%m-%d %H:%M ET")
                if l[j] <= tp:
                    xb, xp = j, tp; realized += rem_w * (ep - xp); rem_w = 0.0; be_done = True
                    if be_hit_time_et is None:
                        be_hit_time_et = idx[j].tz_convert("America/New_York").strftime("%Y-%m-%d %H:%M ET")
                    reason = "TP"; closed = True; break
                if not be_done and l[j] <= be_px:
                    cur_sl = min(cur_sl, ep - FRICTION_PTS); be_done = True
                    be_hit_time_et = idx[j].tz_convert("America/New_York").strftime("%Y-%m-%d %H:%M ET")
                if stale_bars > 0 and not be_done and not part_done and (j - eb) == stale_bars and c[j] > ep:
                    xb, xp = j, float(c[j]); realized += rem_w * (ep - xp); rem_w = 0.0
                    reason = "STALE"; closed = True; break

        if not closed:
            if (n - 1 - eb) >= max_hold:
                xb = eb + max_hold; xp = float(c[xb])
                realized += rem_w * ((xp - ep) if d == 1 else (ep - xp))
                raw_t = realized - FRICTION_PTS
                reason = "TIME_BE" if be_done else ("TIME_WIN" if raw_t > 0 else "TIME_LOSS")
                closed = True
            else:
                reason = "OPEN_BE" if be_done else "OPEN"
                xb = n - 1; xp = float(c[n - 1])
                realized += rem_w * ((xp - ep) if d == 1 else (ep - xp))

        net_pts = (realized - FRICTION_PTS) if closed else realized
        r_mult = net_pts / risk
        mfe_r = max(0.0, mfe_pts / risk)
        mae_r = max(0.0, mae_pts / risk)
        defense_success = bool(be_done or part_done or reason == "TP")

        exit_label_map = {
            "TP": "✅ 止盈離場 (TP)",
            "PART_BE": "🛡 減半保本離場 (+2R減半·防守)",
            "BE": "🛡 打保本離場 (BE·成功防守)",
            "STALE": "✂️ 動能逾時減損 (STALE)",
            "SL": "🛑 止損離場 (SL)",
            "TIME_BE": "⏱ 時間出場 (已達保本)",
            "TIME_WIN": "⏱ 時間出場 (小幅獲利)",
            "TIME_LOSS": "⏱ 時間出場 (虧損)",
            "OPEN_BE": "🛡 持倉中 (已鎖保本)",
            "OPEN": "⏳ 持倉中 (追蹤中)",
        }

        peer_txt = "ES+YM" if use_ym else "ES"
        if d == 1:
            smt_desc = f"NQ 掃破低點，{peer_txt} 堅守未破 (看多背離)" if bull_nq_sw[i] else f"{peer_txt} 掃破低點，NQ 堅守不破 (強勢看多背離)"
            liq_desc = f"{liq_label_l} ({float(nq_rl[i]):.2f})"
            ict_tags = []
            if b_uni[i]: ict_tags.append("獨角獸 Breaker+FVG")
            if b_if[i]: ict_tags.append("純 iFVG 反轉缺口")
            if b_tfvg[i] and not b_uni[i]: ict_tags.append("真 3K FVG")
            elif b_fvg[i] and not b_uni[i]: ict_tags.append("強勢位移陽K (≥55%實體)")
        else:
            smt_desc = f"NQ 掃破高點，{peer_txt} 堅守未破 (看空背離)" if bear_nq_sw[i] else f"{peer_txt} 掃破高點，NQ 堅守不破 (弱勢看空背離)"
            liq_desc = f"{liq_label_s} ({float(nq_rh[i]):.2f})"
            ict_tags = []
            if s_uni[i]: ict_tags.append("獨角獸 Breaker+FVG")
            if s_if[i]: ict_tags.append("純 iFVG 反轉缺口")
            if s_tfvg[i] and not s_uni[i]: ict_tags.append("真 3K FVG")
            elif s_fvg[i] and not s_uni[i]: ict_tags.append("強勢位移陰K (≥55%實體)")

        ict_desc = " + ".join(ict_tags) if ict_tags else trigger.upper()
        if entry_mode == "ote62": ict_desc += " → OTE 61.8%"
        elif entry_mode == "uni_ce": ict_desc += " → FVG 中點掛單"
        if partial_r > 0: ict_desc += f" (+{partial_r:.0f}R減半)"
        if stale_bars > 0: ict_desc += f" (✂️{stale_bars}K剪刀)"

        sig_ts_et = idx[i].tz_convert("America/New_York")
        ent_ts_et = idx[eb].tz_convert("America/New_York")
        ent_ts_tpe = idx[eb].tz_convert("Asia/Taipei")
        ext_ts_et = idx[xb].tz_convert("America/New_York")
        ext_ts_tpe = idx[xb].tz_convert("Asia/Taipei")
        sess_name, sess_grade = classify_session_et(sig_ts_et)

        e20_v = float(ema20[i]) if not np.isnan(ema20[i]) else None
        htf_desc = (f"🟢 站上日線EMA20 ({e20_v:.1f}，順多)" if float(c[i]) > e20_v else f"🔴 跌破日線EMA20 ({e20_v:.1f}，順空)") if e20_v is not None else "無日線資料"
        mo_v = float(mo[i]) if not np.isnan(mo[i]) else None
        po3_desc = (f"折價區 (< 午夜開盤 {mo_v:.1f})" if float(c[i]) < mo_v else f"溢價區 (> 午夜開盤 {mo_v:.1f})") if mo_v is not None else "N/A"

        tid = f"{engine_id.upper()}-{ent_ts_et.strftime('%Y%m%d-%H%M')}-{'L' if d == 1 else 'S'}"
        trades.append({
            "trade_id": tid, "engine_id": engine_id, "engine_name": engine_name, "tf": tf.upper(),
            "direction": "LONG" if d == 1 else "SHORT",
            "status": "CLOSED" if closed else ("OPEN_BE" if be_done else "OPEN"),
            "entry_time_et": ent_ts_et.strftime("%Y-%m-%d %H:%M"),
            "entry_time_tpe": ent_ts_tpe.strftime("%Y-%m-%d %H:%M"),
            "exit_time_et": ext_ts_et.strftime("%Y-%m-%d %H:%M") if closed else "進行中",
            "exit_time_tpe": ext_ts_tpe.strftime("%Y-%m-%d %H:%M") if closed else "進行中",
            "entry_px": round(ep, 2), "sl_px": round(init_sl, 2), "be_trigger_px": round(be_px, 2),
            "tp_px": round(tp, 2), "exit_px": round(xp, 2), "risk_pts": round(risk, 2),
            "rr_target": rr, "be_target_r": be_r, "be_reached": be_done, "be_hit_time_et": be_hit_time_et,
            "defense_success": defense_success, "exit_reason": reason, "exit_label": exit_label_map[reason],
            "mfe_r": round(mfe_r, 2), "mae_r": round(mae_r, 2), "pnl_pts": round(net_pts, 2),
            "r_mult": round(r_mult, 2), "hold_bars": int(xb - eb),
            "criteria": {
                "liquidity": liq_desc, "smt": smt_desc, "ict_confirm": ict_desc,
                "entry_method": entry_method, "session": sess_name, "session_grade": sess_grade,
                "dr20_bias": htf_desc, "po3_zone": po3_desc, "atr_pts": round(cur_atr, 1), "sl_rule": sl_rule,
            },
        })
        last_exit = xb

    return trades


def summarize_engine(trades: list[dict[str, Any]]) -> dict[str, Any]:
    closed = [t for t in trades if t["status"] == "CLOSED"]
    open_tr = [t for t in trades if t["status"] != "CLOSED"]
    n = len(closed)
    if n == 0:
        return {
            "total": 0, "open": len(open_tr), "defense_ok": 0, "defense_rate": 0.0,
            "tp_cnt": 0, "be_cnt": 0, "sl_cnt": 0, "time_cnt": 0,
            "tp_rate": 0.0, "be_rate": 0.0, "sl_rate": 0.0,
            "pf": 0.0, "payoff": 0.0, "total_pts": 0.0, "max_dd_pts": 0.0, "avg_mfe_on_success_r": 0.0,
        }
    tp_cnt = sum(1 for t in closed if t["exit_reason"] == "TP")
    be_cnt = sum(1 for t in closed if t["exit_reason"] in ("BE", "PART_BE"))
    sl_cnt = sum(1 for t in closed if t["exit_reason"] == "SL")
    time_cnt = sum(1 for t in closed if t["exit_reason"].startswith("TIME") or t["exit_reason"] == "STALE")
    def_ok = sum(1 for t in closed if t["defense_success"])

    pnls = np.array([t["pnl_pts"] for t in closed], dtype=float)
    wins, losses = pnls[pnls > 0], pnls[pnls < 0]
    gp = float(wins.sum()) if len(wins) else 0.0
    gl = float(abs(losses.sum())) if len(losses) else 0.0
    pf = (gp / gl) if gl > 0 else (99.0 if gp > 0 else 0.0)
    payoff = (float(wins.mean()) / float(abs(losses.mean()))) if (len(wins) and len(losses)) else 0.0
    eq = np.cumsum(pnls)
    pk = np.maximum.accumulate(np.insert(eq, 0, 0.0))[1:]
    dd = float((pk - eq).max())
    succ_mfes = [t["mfe_r"] for t in closed if t["defense_success"]]
    return {
        "total": n, "open": len(open_tr), "defense_ok": def_ok, "defense_rate": round(def_ok / n * 100, 1),
        "tp_cnt": tp_cnt, "be_cnt": be_cnt, "sl_cnt": sl_cnt, "time_cnt": time_cnt,
        "tp_rate": round(tp_cnt / n * 100, 1), "be_rate": round(be_cnt / n * 100, 1), "sl_rate": round(sl_cnt / n * 100, 1),
        "pf": round(pf, 2), "payoff": round(payoff, 2), "total_pts": round(float(pnls.sum()), 1),
        "max_dd_pts": round(dd, 1), "avg_mfe_on_success_r": round(float(np.mean(succ_mfes)) if succ_mfes else 0.0, 2),
    }


def main():
    print("Fetching latest CME NQ/ES/YM multi-timeframe datasets for V4.2 Journal...")
    daily_maps, weekly_maps, _ = build_daily_weekly_maps()

    df1, df3 = None, None
    try:
        nq1, _ = fetch_live_chart("NQ=F", "1m", "7d"); time.sleep(0.15)
        es1, _ = fetch_live_chart("ES=F", "1m", "7d"); time.sleep(0.15)
        ym1, _ = fetch_live_chart("YM=F", "1m", "7d"); time.sleep(0.15)
        df1_al = align_data(nq1.iloc[:-1], es1.iloc[:-1], ym1.iloc[:-1])
        if len(df1_al) >= 200:
            df1 = attach_london_hl(attach_daily_and_weekly_maps(attach_causal_htf_levels(df1_al), daily_maps, weekly_maps))
            df3_al = resample_ohlc_bar(df1_al, "3min")
            if len(df3_al) >= 120:
                df3 = attach_london_hl(attach_daily_and_weekly_maps(attach_causal_htf_levels(df3_al), daily_maps, weekly_maps))
    except Exception as exc:
        print(f"Warning: 1m/3m live Yahoo fetch skipped ({exc}); preserving historical ledger entries.")

    nq15, _ = fetch_live_chart("NQ=F", "15m", "60d"); time.sleep(0.15)
    es15, _ = fetch_live_chart("ES=F", "15m", "60d"); time.sleep(0.15)
    ym15, _ = fetch_live_chart("YM=F", "15m", "60d"); time.sleep(0.15)
    df15_al = align_data(nq15.iloc[:-1], es15.iloc[:-1], ym15.iloc[:-1])
    df15 = attach_london_hl(attach_daily_and_weekly_maps(attach_causal_htf_levels(df15_al), daily_maps, weekly_maps))
    df30 = attach_london_hl(attach_daily_and_weekly_maps(attach_causal_htf_levels(resample_30m_from_15m(df15_al)), daily_maps, weekly_maps))

    nq5, _ = fetch_live_chart("NQ=F", "5m", "60d"); time.sleep(0.15)
    es5, _ = fetch_live_chart("ES=F", "5m", "60d"); time.sleep(0.15)
    ym5, _ = fetch_live_chart("YM=F", "5m", "60d"); time.sleep(0.15)
    df5 = attach_london_hl(attach_daily_and_weekly_maps(attach_causal_htf_levels(align_data(nq5.iloc[:-1], es5.iloc[:-1], ym5.iloc[:-1])), daily_maps, weekly_maps))

    nq1h, _ = fetch_live_chart("NQ=F", "1h", "730d"); time.sleep(0.15)
    es1h, _ = fetch_live_chart("ES=F", "1h", "730d"); time.sleep(0.15)
    ym1h, _ = fetch_live_chart("YM=F", "1h", "730d")
    df1h_al = align_data(nq1h.iloc[:-1], es1h.iloc[:-1], ym1h.iloc[:-1])
    df1h = attach_london_hl(attach_daily_and_weekly_maps(attach_causal_htf_levels(df1h_al), daily_maps, weekly_maps))
    df2h = attach_london_hl(attach_daily_and_weekly_maps(attach_causal_htf_levels(resample_ohlc_bar(df1h_al, "2h")), daily_maps, weekly_maps))
    df4h = attach_london_hl(attach_daily_and_weekly_maps(attach_causal_htf_levels(resample_ohlc_bar(df1h_al, "4h")), daily_maps, weekly_maps))

    # All 12 Live V4.3 Full-Spectrum Champions (1m through 4H!)
    engines_cfg = [
        ("v42_1m_uni", "1m V4.2 亞盤獨角獸｜09:30-12 ET 三指數 (5R+2R減半)", "1m", df1,
         dict(lookback=120, sw=18, min_atr=5.0, sl_buf=1.50, rr=5.0, be_r=1.5, min_r=10.0, max_hold=90,
              liq_src="asia", trigger="unicorn", htf_filt="none", session="ny_cash_am",
              use_ym=True, entry_mode="mkt", sl_mode="atr", partial_r=2.0, stale_bars=0, smt_mode="nq_only")),
        ("v42_3m_ifvg", "3m V4.2 倫敦高低純iFVG｜尾盤 13:30-16 ET (5R+2R減半)", "3m", df3,
         dict(lookback=40, sw=4, min_atr=8.5, sl_buf=1.50, rr=5.0, be_r=1.5, min_r=13.0, max_hold=30,
              liq_src="ldnhl", trigger="ifvg", htf_filt="none", session="ny_pm",
              use_ym=False, entry_mode="mkt", sl_mode="atr", partial_r=2.0, stale_bars=0, smt_mode="nq_only")),
        ("v41_5m_prop", "5m V4.1 12H Prop王｜NQ掃+iFVG+EMA20+OTE61.8%", "5m", df5,
         dict(lookback=144, sw=6, min_atr=10.0, sl_buf=0.35, rr=5.0, be_r=1.5, min_r=14.0, max_hold=72,
              liq_src="rolling", trigger="ifvg", htf_filt="ema20_trend", session="prime_kz",
              use_ym=False, entry_mode="ote62", max_wait=6, sl_mode="wick", partial_r=2.0, stale_bars=0, smt_mode="nq_only")),
        ("v41_5m_asia", "5m V4.1 倫敦亞盤｜亞盤+EMA20+OTE61.8%", "5m", df5,
         dict(lookback=144, sw=6, min_atr=10.0, sl_buf=0.35, rr=5.0, be_r=1.5, min_r=14.0, max_hold=72,
              liq_src="asia", trigger="fvg", htf_filt="ema20_trend", session="ldn",
              use_ym=False, entry_mode="ote62", max_wait=6, sl_mode="wick", partial_r=2.0, stale_bars=0, smt_mode="both")),
        ("v41_15m_uni", "15m V4.1 獨角獸｜倫敦高低+破壞塊FVG (5R+2R減半)", "15m", df15,
         dict(lookback=48, sw=4, min_atr=15.0, sl_buf=0.35, rr=5.0, be_r=1.5, min_r=18.0, max_hold=44,
              liq_src="ldnhl", trigger="unicorn", htf_filt="none", session="prime_kz",
              use_ym=False, entry_mode="uni_ce", max_wait=8, sl_mode="wick", partial_r=2.0, stale_bars=0, smt_mode="both")),
        ("v41_15m_ote", "15m V4.1 尾盤｜12H+iFVG+OTE61.8% (2h剪刀)", "15m", df15,
         dict(lookback=48, sw=3, min_atr=15.0, sl_buf=0.35, rr=5.0, be_r=1.5, min_r=18.0, max_hold=44,
              liq_src="rolling", trigger="ifvg", htf_filt="none", session="ny_pm",
              use_ym=False, entry_mode="ote62", max_wait=6, sl_mode="wick", partial_r=2.0, stale_bars=8, smt_mode="both")),
        ("v41_30m_48h", "30m V4.1 黑馬｜48H+FVG+EMA20+1.5ATR (4R+剪刀)", "30m", df30,
         dict(lookback=96, sw=4, min_atr=18.0, sl_buf=1.50, rr=4.0, be_r=1.5, min_r=20.0, max_hold=44,
              liq_src="rolling", trigger="fvg", htf_filt="ema20_trend", session="ldn_nypm",
              use_ym=False, entry_mode="mkt", sl_mode="atr", partial_r=0.0, stale_bars=8, smt_mode="both")),
        ("v41_1h_48h", "1H V4.1 旗艦｜48H+FVG+EMA20 (5R+6h剪刀)", "1h", df1h,
         dict(lookback=48, sw=4, min_atr=22.0, sl_buf=0.35, rr=5.0, be_r=1.5, min_r=22.0, max_hold=44,
              liq_src="rolling", trigger="fvg", htf_filt="ema20_trend", session="ldn_nypm",
              use_ym=False, entry_mode="mkt", sl_mode="wick", partial_r=0.0, stale_bars=6, smt_mode="both")),
        ("v41_1h_pdhl", "1H V4.1 淨利王｜PDH/PDL 純iFVG (5R+6h剪刀)", "1h", df1h,
         dict(lookback=24, sw=4, min_atr=25.0, sl_buf=0.35, rr=5.0, be_r=1.5, min_r=22.0, max_hold=44,
              liq_src="pdhl", trigger="ifvg", htf_filt="none", session="ldn_nypm",
              use_ym=False, entry_mode="mkt", sl_mode="wick", partial_r=0.0, stale_bars=6, smt_mode="both")),
        ("v43_2h_3d", "2H V4.3 3日波段｜真3K FVG+60D+1.5ATR (5R+2R減半)", "2h", df2h,
         dict(lookback=36, sw=4, min_atr=28.0, sl_buf=1.50, rr=5.0, be_r=1.5, min_r=26.0, max_hold=36,
              liq_src="rolling", trigger="true_fvg", htf_filt="dr60_trend", session="all",
              use_ym=False, entry_mode="mkt", sl_mode="atr", partial_r=2.0, stale_bars=5, smt_mode="both")),
        ("v43_4h_pwhl", "4H V4.3 13.8年週線神盾｜PWH/PWL+真3K FVG (4R)", "4h", df4h,
         dict(lookback=20, sw=3, min_atr=25.0, sl_buf=0.35, rr=4.0, be_r=1.5, min_r=25.0, max_hold=30,
              liq_src="pwhl", trigger="true_fvg", htf_filt="none", session="all",
              use_ym=False, entry_mode="mkt", sl_mode="wick", partial_r=0.0, stale_bars=0, smt_mode="both")),
        ("v43_4h_5d", "4H V4.3 13.8年5日三指數純iFVG｜1.5ATR (5R)", "4h", df4h,
         dict(lookback=30, sw=3, min_atr=25.0, sl_buf=1.50, rr=5.0, be_r=1.5, min_r=25.0, max_hold=30,
              liq_src="rolling", trigger="ifvg", htf_filt="none", session="all",
              use_ym=True, entry_mode="mkt", sl_mode="atr", partial_r=0.0, stale_bars=0, smt_mode="both")),
    ]

    valid_ids = {cfg[0] for cfg in engines_cfg}
    all_trades: list[dict[str, Any]] = []
    engine_summaries = []

    for eid, ename, tf, df_in, kw in engines_cfg:
        if df_in is None or len(df_in) < 60:
            trs = []
            r_start = pd.Timestamp.now(tz="America/New_York").strftime("%Y-%m-%d")
            r_end = r_start
        else:
            trs = generate_engine_journal(df_in, eid, ename, tf, **kw)
            r_start = df_in.index[0].tz_convert("America/New_York").strftime("%Y-%m-%d")
            r_end = df_in.index[-1].tz_convert("America/New_York").strftime("%Y-%m-%d")
        sm = summarize_engine(trs)
        engine_summaries.append({
            "id": eid, "name": ename, "tf": tf.upper(),
            "range_start": r_start,
            "range_end": r_end,
            "summary": sm,
        })
        all_trades.extend(trs)
        print(
            f"[{eid:11s}] n={sm['total']:2d} (open={sm['open']}) | "
            f"🏆保本={sm['defense_ok']:2d} ({sm['defense_rate']:5.1f}%) | "
            f"✅TP={sm['tp_cnt']:2d} 🛡BE={sm['be_cnt']:2d} 🛑SL={sm['sl_cnt']:2d} ✂️⏱={sm['time_cnt']:2d} | "
            f"PF={sm['pf']:4.2f} Pts={sm['total_pts']:+8.1f}"
        )

    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    JOURNAL_DIR.mkdir(parents=True, exist_ok=True)
    store_path = JOURNAL_DIR / "ledger_store.json"
    existing_by_id: dict[str, dict[str, Any]] = {}
    if store_path.exists():
        try:
            old_list = json.loads(store_path.read_text(encoding="utf-8"))
            if isinstance(old_list, list):
                for item in old_list:
                    if isinstance(item, dict) and item.get("trade_id") and item.get("engine_id") in valid_ids:
                        existing_by_id[item["trade_id"]] = item
        except Exception:
            existing_by_id = {}

    for t in all_trades:
        existing_by_id[t["trade_id"]] = t

    merged_trades = sorted(existing_by_id.values(), key=lambda t: t["entry_time_et"], reverse=True)
    store_path.write_text(json.dumps(merged_trades, ensure_ascii=False, indent=2), encoding="utf-8")

    by_eng: dict[str, list[dict[str, Any]]] = {}
    for t in merged_trades:
        by_eng.setdefault(t["engine_id"], []).append(t)
    for es in engine_summaries:
        eng_list = sorted(by_eng.get(es["id"], []), key=lambda t: t["entry_time_et"])
        es["summary"] = summarize_engine(eng_list)
        if eng_list:
            es["range_start"] = min(es["range_start"], eng_list[0]["entry_time_et"][:10])

    overall = summarize_engine(merged_trades)
    now_tpe = pd.Timestamp.now(tz="Asia/Taipei").strftime("%Y-%m-%d %H:%M 台北時間")
    now_utc = pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ")

    payload = {
        "version": "V4.3",
        "updated_tpe": now_tpe,
        "updated_utc": now_utc,
        "success_rule": "V4.3 全週期總控防打架版（含 1m/3m/5m/15m獨角獸/30m/1H/2H/4H 共 12 引擎）｜達 +1.5R 保本即成功防守",
        "overall": overall,
        "engines": engine_summaries,
        "trades": merged_trades,
    }

    json_path = DOCS_DIR / "journal_data.json"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    csv_path = JOURNAL_DIR / "trades_ledger.csv"
    csv_cols = [
        "trade_id", "engine_name", "tf", "entry_time_tpe", "exit_time_tpe", "direction",
        "defense_success", "exit_label", "exit_reason", "be_reached",
        "entry_px", "sl_px", "be_trigger_px", "tp_px", "exit_px",
        "risk_pts", "mfe_r", "mae_r", "r_mult", "pnl_pts",
        "liquidity", "smt", "ict_confirm", "entry_method",
        "session_grade", "dr20_bias", "po3_zone", "sl_rule",
    ]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(csv_cols)
        for t in merged_trades:
            cr = t["criteria"]
            w.writerow([
                t["trade_id"], t["engine_name"], t["tf"], t["entry_time_tpe"], t["exit_time_tpe"], t["direction"],
                "成功(達保本)" if t["defense_success"] else "未達保本",
                t["exit_label"], t["exit_reason"], "是" if t["be_reached"] else "否",
                t["entry_px"], t["sl_px"], t["be_trigger_px"], t["tp_px"], t["exit_px"],
                t["risk_pts"], t["mfe_r"], t["mae_r"], t["r_mult"], t["pnl_pts"],
                cr["liquidity"], cr["smt"], cr["ict_confirm"], cr["entry_method"],
                cr["session_grade"], cr["dr20_bias"], cr["po3_zone"], cr["sl_rule"],
            ])

    print(
        f"\nOVERALL V4.2 PERMANENT LEDGER: {overall['total']} closed ({overall['open']} open) | "
        f"🏆 Defense Success (+1.5R BE) = {overall['defense_ok']}/{overall['total']} ({overall['defense_rate']}%) | "
        f"TP={overall['tp_cnt']} BE/PART={overall['be_cnt']} SL={overall['sl_cnt']} STALE/TIME={overall['time_cnt']} | "
        f"PF={overall['pf']} Pts={overall['total_pts']:+.1f}"
    )


if __name__ == "__main__":
    main()
