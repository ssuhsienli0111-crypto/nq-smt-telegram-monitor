#!/usr/bin/env python3
"""
NQ Futures ICT + SMT Automated Trade Journal & Breakeven-Defense Ledger
=======================================================================
Records EVERY single trade opened by all verified V3 ICT+SMT engines along
with its complete institutional entry criteria (判斷標準), intrabar MFE/MAE,
and defense-first grading:
  - Defense Success (達保本標準 = 成功):
      Any trade that reaches +1.5R breakeven trigger (including Full TP,
      Breakeven Exit after locking BE, and Time-Exit trades that reached BE).
  - Explicit Final Outcome Tag (最終離場標記):
      TP        -> ✅ 止盈離場 (TP)          [成功]
      BE        -> 🛡 打保本離場 (BE·成功防守) [成功]
      TIME_BE   -> ⏱ 時間出場 (曾達保本)     [成功]
      TIME_WIN  -> ⏱ 時間出場 (小幅獲利)     [未達保本]
      TIME_LOSS -> ⏱ 時間出場 (虧損離場)     [失敗]
      SL        -> 🛑 止損離場 (SL)          [失敗]
      OPEN_BE   -> 🛡 持倉中 (已鎖保本)       [進行中·已成功防守]
      OPEN      -> ⏳ 持倉中 (尚未達保本)     [進行中]

Outputs:
  - docs/journal_data.json     (for live GitHub Pages interactive web journal)
  - journal/trades_ledger.csv  (UTF-8-BOM CSV for Excel / Numbers / Sheets)
"""

import csv
import json
import sys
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
FRICTION_PTS = 0.75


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


def classify_session_et(ts_et: pd.Timestamp) -> tuple[str, str]:
    hm = ts_et.hour * 60 + ts_et.minute
    if 120 <= hm < 300:
        return "倫敦 KZ (02-05 ET)", "⭐⭐⭐ S級 倫敦/紐約早盤"
    if 510 <= hm < 720:
        return "紐約早盤 KZ (08:30-12 ET)", "⭐⭐⭐ S級 倫敦/紐約早盤"
    if 720 <= hm < 810:
        return "紐約午休 (12-13:30 ET)", "⚠️ B級 午休時段"
    if 810 <= hm < 960:
        return "紐約尾盤 (13:30-16 ET)", "⭐⭐ A級 美盤午後"
    if hm >= 1080 or hm < 120:
        return "亞洲盤 (18-02 ET)", "⚠️ B級 亞盤時段"
    return "非高峰時段", "⚠️ B級 非高峰"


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
    session: str = "ldn_ny",
    use_ym: bool = True,
    use_ote705: bool = False,
    max_wait: int = 6,
    use_dr20: bool = False,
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
    dr20 = df["dr20_mid"].to_numpy() if "dr20_mid" in df.columns else np.full(len(df), np.nan)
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
    elif liq_src == "asia":
        nq_rh, nq_rl = df["asia_h_nq"].to_numpy(), df["asia_l_nq"].to_numpy()
        es_rh, es_rl = df["asia_h_es"].to_numpy(), df["asia_l_es"].to_numpy()
        ym_rh, ym_rl = df["asia_h_ym"].to_numpy(), df["asia_l_ym"].to_numpy()
        liq_label_l, liq_label_s = "亞盤低點 (18-02 ET)", "亞盤高點 (18-02 ET)"
    else:
        nq_rh = pd.Series(h).rolling(lookback).max().shift(sw).to_numpy()
        nq_rl = pd.Series(l).rolling(lookback).min().shift(sw).to_numpy()
        es_rh = pd.Series(es_h).rolling(lookback).max().shift(sw).to_numpy()
        es_rl = pd.Series(es_l).rolling(lookback).min().shift(sw).to_numpy()
        ym_rh = pd.Series(ym_h).rolling(lookback).max().shift(sw).to_numpy()
        ym_rl = pd.Series(ym_l).rolling(lookback).min().shift(sw).to_numpy()
        win_txt = f"{lookback}根K棒滾動"
        liq_label_l, liq_label_s = f"{win_txt}低點", f"{win_txt}高點"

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
        bull_smt = bull_nq_sw
        bear_smt = bear_nq_sw
    else:
        bull_smt = bull_nq_sw | bull_es_sw
        bear_smt = bear_nq_sw | bear_es_sw

    ts_et_idx = idx.tz_convert("America/New_York")
    hm = ts_et_idx.hour * 60 + ts_et_idx.minute
    if session == "ldn_ny_cash_am":
        sess_ok = ((hm >= 120) & (hm < 300)) | ((hm >= 570) & (hm < 720))
    elif session == "ldn_ny_am":
        sess_ok = ((hm >= 120) & (hm < 300)) | ((hm >= 510) & (hm < 720))
    elif session == "ldn_ny_no_prebell":
        sess_ok = (((hm >= 120) & (hm < 300)) | ((hm >= 510) & (hm < 960))) & (~((hm >= 555) & (hm < 570)))
    else:
        sess_ok = ((hm >= 120) & (hm < 300)) | ((hm >= 510) & (hm < 960))

    h_s2, l_s2 = pd.Series(h).shift(2).to_numpy(), pd.Series(l).shift(2).to_numpy()
    bull_true_fvg = l > h_s2
    bear_true_fvg = h < l_s2
    bull_disp = bull_true_fvg | ((c - o) >= 0.55 * np.maximum(0.25, h - l))
    bear_disp = bear_true_fvg | ((o - c) >= 0.55 * np.maximum(0.25, h - l))
    b_fvg = (c > o) & (~np.isnan(nq_rl)) & (c > nq_rl) & bull_disp
    s_fvg = (c < o) & (~np.isnan(nq_rh)) & (c < nq_rh) & bear_disp

    b_ci = np.zeros(n, dtype=bool)
    s_ci = np.zeros(n, dtype=bool)
    b_if = np.zeros(n, dtype=bool)
    s_if = np.zeros(n, dtype=bool)
    if trigger != "fvg":
        for i in np.flatnonzero(bull_smt | bear_smt):
            if trigger in ("cisd_ifvg", "any"):
                bc, sc = check_cisd_at(df, i)
                b_ci[i], s_ci[i] = bc, sc
            bi, si = check_ifvg_at(df, i)
            b_if[i], s_if[i] = bi, si

    if trigger == "fvg":
        b_conf, s_conf = b_fvg, s_fvg
    elif trigger == "ifvg":
        b_conf, s_conf = b_if, s_if
    elif trigger == "cisd_ifvg":
        b_conf, s_conf = (b_ci | b_if), (s_ci | s_if)
    else:
        b_conf, s_conf = (b_fvg | b_ci | b_if), (s_fvg | s_ci | s_if)

    if use_dr20:
        b_htf = (~np.isnan(dr20)) & (c > dr20)
        s_htf = (~np.isnan(dr20)) & (c < dr20)
    else:
        b_htf = s_htf = np.ones(n, dtype=bool)

    b_sig = bull_smt & b_conf & b_htf & sess_ok & (atr >= min_atr)
    s_sig = bear_smt & s_conf & s_htf & sess_ok & (atr >= min_atr)

    trades: list[dict[str, Any]] = []
    last_exit = -999
    last_l = last_s = -999
    gap = max(4, sw)
    start_i = max(lookback + sw + 5, 50)

    for i in range(start_i, n - 1):
        d = 0
        if b_sig[i] and (i - last_l) >= gap:
            d = 1
            last_l = i
        elif s_sig[i] and (i - last_s) >= gap:
            d = -1
            last_s = i
        if d == 0 or (i - last_exit) < 3:
            continue

        cur_atr = float(atr[i])
        if np.isnan(cur_atr) or cur_atr <= 0:
            continue
        anc = float(nq_wl[i]) if d == 1 else float(nq_wh[i])
        sl = (anc - cur_atr * sl_buf) if d == 1 else (anc + cur_atr * sl_buf)

        if not use_ote705:
            eb = i + 1
            if eb >= n:
                continue
            ep = float(o[eb])
            entry_method = "收盤確認市價進場"
            same_bar_ok = True
        else:
            lpx = (
                (float(h[i]) - 0.705 * (float(h[i]) - anc))
                if d == 1
                else (float(l[i]) + 0.705 * (anc - float(l[i])))
            )
            sig_c = float(c[i])
            if d == 1 and (lpx >= sig_c or lpx <= sl + min_r * 0.5):
                continue
            if d == -1 and (lpx <= sig_c or lpx >= sl - min_r * 0.5):
                continue
            raw_sig_r = max(min_r, abs(sig_c - sl))
            runaway = (sig_c + raw_sig_r * 2.0) if d == 1 else (sig_c - raw_sig_r * 2.0)
            eb, ep = -1, np.nan
            for k in range(i + 1, min(n, i + max_wait + 1)):
                if d == 1:
                    if l[k] <= lpx:
                        ep, eb = min(float(o[k]), lpx), k
                        break
                    if h[k] >= runaway:
                        break
                else:
                    if h[k] >= lpx:
                        ep, eb = max(float(o[k]), lpx), k
                        break
                    if l[k] <= runaway:
                        break
            if eb < 0:
                continue
            entry_method = f"ICT OTE 70.5% 限價回踩 (掛單 {lpx:.2f})"
            same_bar_ok = False

        raw_risk = (ep - sl) if d == 1 else (sl - ep)
        if raw_risk < min_r:
            sl = (ep - min_r) if d == 1 else (ep + min_r)
            risk = min_r
        elif raw_risk > cur_atr * 3.0:
            continue
        else:
            risk = raw_risk

        init_sl = sl
        cur_sl = sl
        be_px = (ep + risk * be_r) if d == 1 else (ep - risk * be_r)
        tp = (ep + risk * rr) if d == 1 else (ep - risk * rr)
        be_done = False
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
                mae_pts = risk
                start_j = n
            else:
                fav = (float(h[eb]) - ep) if d == 1 else (ep - float(l[eb]))
                adv = (ep - float(l[eb])) if d == 1 else (float(h[eb]) - ep)
                mfe_pts = max(mfe_pts, fav)
                mae_pts = max(mae_pts, adv)
                start_j = eb + 1

        max_j = min(n, eb + max_hold + 1)
        for j in range(start_j, max_j):
            if d == 1:
                adv = ep - float(l[j])
                fav = float(h[j]) - ep
                if adv > mae_pts:
                    mae_pts = adv
                if l[j] <= cur_sl:
                    xb, xp = j, cur_sl
                    reason = "BE" if be_done else "SL"
                    closed = True
                    break
                if fav > mfe_pts:
                    mfe_pts = fav
                if h[j] >= tp:
                    xb, xp = j, tp
                    be_done = True
                    if be_hit_time_et is None:
                        be_hit_time_et = idx[j].tz_convert("America/New_York").strftime("%Y-%m-%d %H:%M ET")
                    reason = "TP"
                    closed = True
                    break
                if (not be_done) and h[j] >= be_px:
                    cur_sl = ep + FRICTION_PTS
                    be_done = True
                    be_hit_time_et = idx[j].tz_convert("America/New_York").strftime("%Y-%m-%d %H:%M ET")
            else:
                adv = float(h[j]) - ep
                fav = ep - float(l[j])
                if adv > mae_pts:
                    mae_pts = adv
                if h[j] >= cur_sl:
                    xb, xp = j, cur_sl
                    reason = "BE" if be_done else "SL"
                    closed = True
                    break
                if fav > mfe_pts:
                    mfe_pts = fav
                if l[j] <= tp:
                    xb, xp = j, tp
                    be_done = True
                    if be_hit_time_et is None:
                        be_hit_time_et = idx[j].tz_convert("America/New_York").strftime("%Y-%m-%d %H:%M ET")
                    reason = "TP"
                    closed = True
                    break
                if (not be_done) and l[j] <= be_px:
                    cur_sl = ep - FRICTION_PTS
                    be_done = True
                    be_hit_time_et = idx[j].tz_convert("America/New_York").strftime("%Y-%m-%d %H:%M ET")

        if not closed:
            if (n - 1 - eb) >= max_hold:
                xb = eb + max_hold
                xp = float(c[xb])
                raw_t = ((xp - ep) if d == 1 else (ep - xp)) - FRICTION_PTS
                reason = "TIME_BE" if be_done else ("TIME_WIN" if raw_t > 0 else "TIME_LOSS")
                closed = True
            else:
                reason = "OPEN_BE" if be_done else "OPEN"
                xb = n - 1
                xp = float(c[n - 1])

        net_pts = (((xp - ep) if d == 1 else (ep - xp)) - FRICTION_PTS) if closed else (((xp - ep) if d == 1 else (ep - xp)))
        r_mult = net_pts / risk
        mfe_r = max(0.0, mfe_pts / risk)
        mae_r = max(0.0, mae_pts / risk)

        # Defense-first Success Criterion (user rule: reaching +1.5R BE threshold = SUCCESS!)
        defense_success = bool(be_done or reason == "TP")

        # Build human-readable final outcome label
        exit_label_map = {
            "TP": "✅ 止盈離場 (TP)",
            "BE": "🛡 打保本離場 (BE·成功防守)",
            "SL": "🛑 止損離場 (SL)",
            "TIME_BE": "⏱ 時間出場 (已達保本)",
            "TIME_WIN": "⏱ 時間出場 (小幅獲利)",
            "TIME_LOSS": "⏱ 時間出場 (虧損)",
            "OPEN_BE": "🛡 持倉中 (已鎖保本)",
            "OPEN": "⏳ 持倉中 (追蹤中)",
        }

        # Build full Entry Criteria (判斷標準)
        peer_txt = "ES+YM" if use_ym else "ES"
        if d == 1:
            smt_desc = (
                f"NQ 掃破低點，{peer_txt} 堅守未破 (看多背離)"
                if bull_nq_sw[i]
                else f"{peer_txt} 掃破低點，NQ 堅守不破 (強勢看多背離)"
            )
            liq_val = float(nq_rl[i])
            liq_desc = f"{liq_label_l} ({liq_val:.2f})"
            ict_tags = []
            if b_if[i]:
                ict_tags.append("純 iFVG 反轉缺口")
            if b_ci[i]:
                ict_tags.append("CISD 交付狀態轉換")
            if b_fvg[i]:
                ict_tags.append("FVG 缺口" if bull_true_fvg[i] else "強勢位移陽K (≥55%實體)")
        else:
            smt_desc = (
                f"NQ 掃破高點，{peer_txt} 堅守未破 (看空背離)"
                if bear_nq_sw[i]
                else f"{peer_txt} 掃破高點，NQ 堅守不破 (弱勢看空背離)"
            )
            liq_val = float(nq_rh[i])
            liq_desc = f"{liq_label_s} ({liq_val:.2f})"
            ict_tags = []
            if s_if[i]:
                ict_tags.append("純 iFVG 反轉缺口")
            if s_ci[i]:
                ict_tags.append("CISD 交付狀態轉換")
            if s_fvg[i]:
                ict_tags.append("FVG 缺口" if bear_true_fvg[i] else "強勢位移陰K (≥55%實體)")

        ict_desc = " + ".join(ict_tags) if ict_tags else trigger.upper()
        if use_ote705:
            ict_desc += " → OTE 70.5% 回踩掛單"

        sig_ts_et = idx[i].tz_convert("America/New_York")
        ent_ts_et = idx[eb].tz_convert("America/New_York")
        ent_ts_tpe = idx[eb].tz_convert("Asia/Taipei")
        ext_ts_et = idx[xb].tz_convert("America/New_York")
        ext_ts_tpe = idx[xb].tz_convert("Asia/Taipei")
        sess_name, sess_grade = classify_session_et(sig_ts_et)

        dr20_v = float(dr20[i]) if not np.isnan(dr20[i]) else None
        if dr20_v is not None:
            dr20_desc = (
                f"🟢 站上20日中軸 ({dr20_v:.1f}，順多)"
                if float(c[i]) > dr20_v
                else f"🔴 跌破20日中軸 ({dr20_v:.1f}，順空)"
            )
        else:
            dr20_desc = "無20日資料"

        mo_v = float(mo[i]) if not np.isnan(mo[i]) else None
        if mo_v is not None:
            po3_desc = (
                f"折價區 (< 午夜開盤 {mo_v:.1f})"
                if float(c[i]) < mo_v
                else f"溢價區 (> 午夜開盤 {mo_v:.1f})"
            )
        else:
            po3_desc = "N/A"

        tid = f"{engine_id.upper()}-{ent_ts_et.strftime('%Y%m%d-%H%M')}-{'L' if d == 1 else 'S'}"
        trades.append({
            "trade_id": tid,
            "engine_id": engine_id,
            "engine_name": engine_name,
            "tf": tf.upper(),
            "direction": "LONG" if d == 1 else "SHORT",
            "status": "CLOSED" if closed else ("OPEN_BE" if be_done else "OPEN"),
            "entry_time_et": ent_ts_et.strftime("%Y-%m-%d %H:%M"),
            "entry_time_tpe": ent_ts_tpe.strftime("%Y-%m-%d %H:%M"),
            "exit_time_et": ext_ts_et.strftime("%Y-%m-%d %H:%M") if closed else "進行中",
            "exit_time_tpe": ext_ts_tpe.strftime("%Y-%m-%d %H:%M") if closed else "進行中",
            "entry_px": round(ep, 2),
            "sl_px": round(init_sl, 2),
            "be_trigger_px": round(be_px, 2),
            "tp_px": round(tp, 2),
            "exit_px": round(xp, 2),
            "risk_pts": round(risk, 2),
            "rr_target": rr,
            "be_target_r": be_r,
            "be_reached": be_done,
            "be_hit_time_et": be_hit_time_et,
            "defense_success": defense_success,
            "exit_reason": reason,
            "exit_label": exit_label_map[reason],
            "mfe_r": round(mfe_r, 2),
            "mae_r": round(mae_r, 2),
            "pnl_pts": round(net_pts, 2),
            "r_mult": round(r_mult, 2),
            "hold_bars": int(xb - eb),
            "criteria": {
                "liquidity": liq_desc,
                "smt": smt_desc,
                "ict_confirm": ict_desc,
                "entry_method": entry_method,
                "session": sess_name,
                "session_grade": sess_grade,
                "dr20_bias": dr20_desc,
                "po3_zone": po3_desc,
                "atr_pts": round(cur_atr, 1),
                "sl_rule": f"掃蕩影線 + {sl_buf} ATR (風險 {risk:.1f} 點)",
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
            "pf": 0.0, "payoff": 0.0, "total_pts": 0.0, "max_dd_pts": 0.0,
            "avg_mfe_on_success_r": 0.0,
        }

    tp_cnt = sum(1 for t in closed if t["exit_reason"] == "TP")
    be_cnt = sum(1 for t in closed if t["exit_reason"] == "BE")
    sl_cnt = sum(1 for t in closed if t["exit_reason"] == "SL")
    time_cnt = sum(1 for t in closed if t["exit_reason"].startswith("TIME"))
    def_ok = sum(1 for t in closed if t["defense_success"])

    pnls = np.array([t["pnl_pts"] for t in closed], dtype=float)
    wins = pnls[pnls > 0]
    losses = pnls[pnls < 0]
    gp = float(wins.sum()) if len(wins) else 0.0
    gl = float(abs(losses.sum())) if len(losses) else 0.0
    pf = (gp / gl) if gl > 0 else (99.0 if gp > 0 else 0.0)
    payoff = (float(wins.mean()) / float(abs(losses.mean()))) if (len(wins) and len(losses)) else 0.0
    eq = np.cumsum(pnls)
    pk = np.maximum.accumulate(np.insert(eq, 0, 0.0))[1:]
    dd = float((pk - eq).max())

    succ_mfes = [t["mfe_r"] for t in closed if t["defense_success"]]
    avg_mfe_succ = float(np.mean(succ_mfes)) if succ_mfes else 0.0

    return {
        "total": n,
        "open": len(open_tr),
        "defense_ok": def_ok,
        "defense_rate": round(def_ok / n * 100, 1),
        "tp_cnt": tp_cnt,
        "be_cnt": be_cnt,
        "sl_cnt": sl_cnt,
        "time_cnt": time_cnt,
        "tp_rate": round(tp_cnt / n * 100, 1),
        "be_rate": round(be_cnt / n * 100, 1),
        "sl_rate": round(sl_cnt / n * 100, 1),
        "pf": round(pf, 2),
        "payoff": round(payoff, 2),
        "total_pts": round(float(pnls.sum()), 1),
        "max_dd_pts": round(dd, 1),
        "avg_mfe_on_success_r": round(avg_mfe_succ, 2),
    }


def main():
    print("Fetching latest CME NQ/ES/YM multi-timeframe datasets...")
    nq1d, _ = fetch_live_chart("NQ=F", "1d", "180d"); time.sleep(0.15)
    d_idx = nq1d.index.tz_convert("America/New_York").date if nq1d.index.tz else nq1d.index.date
    d_df = pd.DataFrame({"h": nq1d["high"].to_numpy(), "l": nq1d["low"].to_numpy()}, index=d_idx)
    d_df = d_df[~d_df.index.duplicated(keep="last")]
    dr20_map = 0.5 * (d_df["h"].rolling(20).max().shift(1) + d_df["l"].rolling(20).min().shift(1))

    nq15, _ = fetch_live_chart("NQ=F", "15m", "60d"); time.sleep(0.15)
    es15, _ = fetch_live_chart("ES=F", "15m", "60d"); time.sleep(0.15)
    ym15, _ = fetch_live_chart("YM=F", "15m", "60d"); time.sleep(0.15)
    df15 = attach_causal_htf_levels(align_data(nq15.iloc[:-1], es15.iloc[:-1], ym15.iloc[:-1]))
    df15["dr20_mid"] = pd.Series(df15.index.tz_convert("America/New_York").date).map(dr20_map).ffill().to_numpy()

    nq5, _ = fetch_live_chart("NQ=F", "5m", "60d"); time.sleep(0.15)
    es5, _ = fetch_live_chart("ES=F", "5m", "60d"); time.sleep(0.15)
    ym5, _ = fetch_live_chart("YM=F", "5m", "60d"); time.sleep(0.15)
    df5 = attach_causal_htf_levels(align_data(nq5.iloc[:-1], es5.iloc[:-1], ym5.iloc[:-1]))
    df5["dr20_mid"] = pd.Series(df5.index.tz_convert("America/New_York").date).map(dr20_map).ffill().to_numpy()

    nq1m, _ = fetch_live_chart("NQ=F", "1m", "7d"); time.sleep(0.15)
    es1m, _ = fetch_live_chart("ES=F", "1m", "7d"); time.sleep(0.15)
    ym1m, _ = fetch_live_chart("YM=F", "1m", "7d"); time.sleep(0.15)
    df1m = align_data(nq1m.iloc[:-1], es1m.iloc[:-1], ym1m.iloc[:-1])
    df1m["dr20_mid"] = pd.Series(df1m.index.tz_convert("America/New_York").date).map(dr20_map).ffill().to_numpy()

    nq1h, _ = fetch_live_chart("NQ=F", "1h", "730d"); time.sleep(0.15)
    es1h, _ = fetch_live_chart("ES=F", "1h", "730d"); time.sleep(0.15)
    ym1h, _ = fetch_live_chart("YM=F", "1h", "730d")
    df1h = attach_causal_htf_levels(align_data(nq1h.iloc[:-1], es1h.iloc[:-1], ym1h.iloc[:-1]))

    engines_cfg = [
        ("v3_15m_flag", "15m V3.2 倫敦+紐約早盤 (NQ掃蕩 3.5R)", "15m", df15,
         dict(lookback=48, sw=3, min_atr=12.0, sl_buf=0.35, rr=3.5, be_r=1.5, min_r=14.0, max_hold=44,
              liq_src="rolling", trigger="fvg", session="ldn_ny_am", use_ym=False, smt_mode="nq_only")),
        ("v3_5m_ote", "5m V3.2 OTE 70.5% 限價狙擊 (4.0R)", "5m", df5,
         dict(lookback=144, sw=6, min_atr=8.0, sl_buf=0.25, rr=4.0, be_r=1.5, min_r=10.0, max_hold=80,
              liq_src="rolling", trigger="any", session="ldn_ny", use_ym=True, use_ote705=True, max_wait=6, smt_mode="both")),
        ("v3_5m_asia", "5m V3.2 亞盤掃蕩 (NQ掃+現貨早盤 5.0R)", "5m", df5,
         dict(lookback=144, sw=6, min_atr=8.0, sl_buf=0.35, rr=5.0, be_r=1.5, min_r=10.0, max_hold=80,
              liq_src="asia", trigger="fvg", session="ldn_ny_cash_am", use_ym=True, smt_mode="nq_only")),
        ("v3_1h_pdhl", "1H V3.2 PDH/PDL 純iFVG (5.0R)", "1h", df1h,
         dict(lookback=24, sw=4, min_atr=25.0, sl_buf=0.35, rr=5.0, be_r=1.5, min_r=22.0, max_hold=44,
              liq_src="pdhl", trigger="ifvg", session="ldn_ny", use_ym=False, smt_mode="both")),
        ("v3_1h_dr20", "1H V3.2 純iFVG + 20日順勢 (3.5R)", "1h", df1h,
         dict(lookback=24, sw=4, min_atr=25.0, sl_buf=0.35, rr=3.5, be_r=1.5, min_r=22.0, max_hold=44,
              liq_src="rolling", trigger="ifvg", session="ldn_ny", use_ym=True, use_dr20=True, smt_mode="both")),
        ("v3_1m_scalp", "1m V3.2 iFVG/CISD 狙擊 (避09:15-30)", "1m", df1m,
         dict(lookback=120, sw=10, min_atr=5.0, sl_buf=0.50, rr=4.0, be_r=1.5, min_r=8.0, max_hold=90,
              liq_src="rolling", trigger="cisd_ifvg", session="ldn_ny_no_prebell", use_ym=True, smt_mode="both")),
    ]

    all_trades: list[dict[str, Any]] = []
    engine_summaries = []

    for eid, ename, tf, df_in, kw in engines_cfg:
        trs = generate_engine_journal(df_in, eid, ename, tf, **kw)
        sm = summarize_engine(trs)
        engine_summaries.append({
            "id": eid,
            "name": ename,
            "tf": tf.upper(),
            "range_start": df_in.index[0].tz_convert("America/New_York").strftime("%Y-%m-%d"),
            "range_end": df_in.index[-1].tz_convert("America/New_York").strftime("%Y-%m-%d"),
            "summary": sm,
        })
        all_trades.extend(trs)
        print(
            f"[{eid:11s}] n={sm['total']:2d} (open={sm['open']}) | "
            f"🏆保本達標成功={sm['defense_ok']:2d} ({sm['defense_rate']:5.1f}%) | "
            f"✅TP={sm['tp_cnt']:2d} 🛡BE={sm['be_cnt']:2d} 🛑SL={sm['sl_cnt']:2d} ⏱TIME={sm['time_cnt']:2d} | "
            f"PF={sm['pf']:4.2f} Pts={sm['total_pts']:+8.1f} | 成功單平均MFE=+{sm['avg_mfe_on_success_r']:.2f}R"
        )

    # Persistent merge: keep all previously CLOSED historical trades forever even when rolling 7d/60d windows move on!
    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    JOURNAL_DIR.mkdir(parents=True, exist_ok=True)
    store_path = JOURNAL_DIR / "ledger_store.json"
    existing_by_id: dict[str, dict[str, Any]] = {}
    if store_path.exists():
        try:
            old_list = json.loads(store_path.read_text(encoding="utf-8"))
            if isinstance(old_list, list):
                for item in old_list:
                    if isinstance(item, dict) and item.get("trade_id"):
                        existing_by_id[item["trade_id"]] = item
        except Exception:
            existing_by_id = {}

    # Upsert freshly computed trades (updating OPEN trades or refreshing recent window while keeping older closed trades)
    for t in all_trades:
        existing_by_id[t["trade_id"]] = t

    merged_trades = sorted(existing_by_id.values(), key=lambda t: t["entry_time_et"], reverse=True)
    store_path.write_text(json.dumps(merged_trades, ensure_ascii=False, indent=2), encoding="utf-8")

    # Recompute engine summaries over merged permanent history
    by_eng: dict[str, list[dict[str, Any]]] = {}
    for t in merged_trades:
        by_eng.setdefault(t["engine_id"], []).append(t)
    for es in engine_summaries:
        eng_list = sorted(by_eng.get(es["id"], []), key=lambda t: t["entry_time_et"])
        es["summary"] = summarize_engine(eng_list)
        if eng_list:
            es["range_start"] = min(es["range_start"], eng_list[0]["entry_time_et"][:10])

    all_trades = merged_trades
    overall = summarize_engine(all_trades)
    now_tpe = pd.Timestamp.now(tz="Asia/Taipei").strftime("%Y-%m-%d %H:%M 台北時間")
    now_utc = pd.Timestamp.now(tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ")

    payload = {
        "updated_tpe": now_tpe,
        "updated_utc": now_utc,
        "success_rule": "達到 +1.5R 保本觸發標準即算成功防守（涵蓋止盈 TP、打保本離場 BE 與曾達保本時間單）",
        "overall": overall,
        "engines": engine_summaries,
        "trades": all_trades,
    }

    json_path = DOCS_DIR / "journal_data.json"
    json_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")

    # Export Excel-friendly UTF-8-BOM CSV ledger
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
        for t in all_trades:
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
        f"\nOVERALL PERMANENT LEDGER: {overall['total']} closed ({overall['open']} open) | "
        f"🏆 Defense Success (+1.5R BE Reached) = {overall['defense_ok']}/{overall['total']} ({overall['defense_rate']}%) | "
        f"TP={overall['tp_cnt']} BE={overall['be_cnt']} SL={overall['sl_cnt']} TIME={overall['time_cnt']}"
    )
    print(f"Saved: {json_path} ({json_path.stat().st_size:,} bytes), {store_path.name}, & {csv_path} ({csv_path.stat().st_size:,} bytes)")


if __name__ == "__main__":
    main()
