#!/usr/bin/env python3
"""
Daily Automated NQ ICT+SMT V3 Institutional Backtest & Strategy Health Check
============================================================================
Runs automatically after daily CME close via GitHub Actions (06:15 Taipei):
  - Fetches fresh CME futures data (1m 7d, 5m/15m 60d, 1h 2y)
  - Evaluates all verified V3 Institutional ICT+SMT Champions:
      1) 1m Scalper (iFVG/CISD 4.0R)
      2) 5m V3 OTE 70.5% Passive Limit Sniper (4.0R | Prop-Firm Safest)
      3) 5m V3 Asia High/Low Sweep 5.0R (High-Frequency Payoff)
      4) 15m V3 London + NY AM Flagship (3.5R | Pure NQ+ES)
      5) 1H V3 PDH/PDL + Pure iFVG 5.0R (4/4 Folds Swing King)
      6) 1H V3 Pure iFVG + 20-Day Dealing Range Orderflow 3.5R (PF King)
  - Broadcasts concise daily health check + tomorrow's complete ICT Liquidity
    & 20-Day Institutional Orderflow Map to Telegram (including Group).
"""

import sys
import time
import numpy as np
import pandas as pd
from monitor import (
    fetch_live_chart,
    align_data,
    compute_atr,
    compute_session_levels,
    send_telegram_message,
    check_cisd_at,
    check_ifvg_at,
)


def attach_causal_htf_levels(df: pd.DataFrame) -> pd.DataFrame:
    """Strictly causal PDH/PDL, 20-day Dealing Range Midpoint, and Asia H/L (18-02 ET)."""
    out = df.copy()
    ts_et = df.index.tz_convert("America/New_York")
    dates = ts_et.date
    hours = ts_et.hour.to_numpy()
    n = len(df)

    tmp = pd.DataFrame({
        "d": dates,
        "nq_h": df["nq_high"].to_numpy(), "nq_l": df["nq_low"].to_numpy(),
        "es_h": df["es_high"].to_numpy(), "es_l": df["es_low"].to_numpy(),
        "ym_h": df["ym_high"].to_numpy(), "ym_l": df["ym_low"].to_numpy(),
    })
    day_agg = tmp.groupby("d", sort=False).agg(
        nq_h=("nq_h", "max"), nq_l=("nq_l", "min"),
        es_h=("es_h", "max"), es_l=("es_l", "min"),
        ym_h=("ym_h", "max"), ym_l=("ym_l", "min"),
    )
    prev_day = day_agg.shift(1)
    dr20_h = day_agg["nq_h"].rolling(20).max().shift(1)
    dr20_l = day_agg["nq_l"].rolling(20).min().shift(1)
    prev_day["dr20_mid"] = 0.5 * (dr20_h + dr20_l)

    for src, dst in [
        ("nq_h", "pdh_nq"), ("nq_l", "pdl_nq"),
        ("es_h", "pdh_es"), ("es_l", "pdl_es"),
        ("ym_h", "pdh_ym"), ("ym_l", "pdl_ym"),
        ("dr20_mid", "dr20_mid"),
    ]:
        out[dst] = pd.Series(dates).map(prev_day[src]).to_numpy()

    # Completed Asia session (18:00 prev day - 02:00 ET), valid 02:00-17:00 ET
    asia_nq_h, asia_nq_l = np.full(n, np.nan), np.full(n, np.nan)
    asia_es_h, asia_es_l = np.full(n, np.nan), np.full(n, np.nan)
    asia_ym_h, asia_ym_l = np.full(n, np.nan), np.full(n, np.nan)
    nq_h, nq_l = df["nq_high"].to_numpy(), df["nq_low"].to_numpy()
    es_h, es_l = df["es_high"].to_numpy(), df["es_low"].to_numpy()
    ym_h, ym_l = df["ym_high"].to_numpy(), df["ym_low"].to_numpy()

    cur_ah = [-1e9, -1e9, -1e9]
    cur_al = [1e9, 1e9, 1e9]
    fin_ah = [np.nan, np.nan, np.nan]
    fin_al = [np.nan, np.nan, np.nan]
    in_asia_prev = False

    for i in range(n):
        hr = int(hours[i])
        is_asia = (hr >= 18) or (hr < 2)
        if is_asia:
            if not in_asia_prev:
                cur_ah = [nq_h[i], es_h[i], ym_h[i]]
                cur_al = [nq_l[i], es_l[i], ym_l[i]]
            else:
                cur_ah[0] = max(cur_ah[0], nq_h[i]); cur_al[0] = min(cur_al[0], nq_l[i])
                cur_ah[1] = max(cur_ah[1], es_h[i]); cur_al[1] = min(cur_al[1], es_l[i])
                cur_ah[2] = max(cur_ah[2], ym_h[i]); cur_al[2] = min(cur_al[2], ym_l[i])
            in_asia_prev = True
        else:
            if in_asia_prev:
                fin_ah, fin_al = list(cur_ah), list(cur_al)
                in_asia_prev = False
            if hr < 17:
                asia_nq_h[i], asia_nq_l[i] = fin_ah[0], fin_al[0]
                asia_es_h[i], asia_es_l[i] = fin_ah[1], fin_al[1]
                asia_ym_h[i], asia_ym_l[i] = fin_ah[2], fin_al[2]

    out["asia_h_nq"], out["asia_l_nq"] = asia_nq_h, asia_nq_l
    out["asia_h_es"], out["asia_l_es"] = asia_es_h, asia_es_l
    out["asia_h_ym"], out["asia_l_ym"] = asia_ym_h, asia_ym_l
    return out


def quick_backtest_v3(
    df: pd.DataFrame,
    lookback: int,
    sw: int,
    min_atr: float,
    sl_buf: float,
    rr: float,
    be_r: float,
    min_r: float,
    max_hold: int,
    liq_src: str = "rolling",    # "rolling", "pdhl", "asia"
    trigger: str = "fvg",        # "fvg", "ifvg", "cisd_ifvg", "any"
    session: str = "ldn_ny",     # "ldn_ny", "ldn_ny_am"
    use_ym: bool = True,
    use_ote705: bool = False,
    max_wait: int = 6,
    use_dr20: bool = False,
) -> dict:
    nq_df = df[["nq_open", "nq_high", "nq_low", "nq_close"]].rename(
        columns={"nq_open": "open", "nq_high": "high", "nq_low": "low", "nq_close": "close"}
    )
    atr = compute_atr(nq_df, 14).to_numpy()
    o, h, l, c = df["nq_open"].to_numpy(), df["nq_high"].to_numpy(), df["nq_low"].to_numpy(), df["nq_close"].to_numpy()
    es_h, es_l = df["es_high"].to_numpy(), df["es_low"].to_numpy()
    ym_h, ym_l = df["ym_high"].to_numpy(), df["ym_low"].to_numpy()
    n = len(df)

    nq_wh, nq_wl = pd.Series(h).rolling(sw).max().to_numpy(), pd.Series(l).rolling(sw).min().to_numpy()
    es_wh, es_wl = pd.Series(es_h).rolling(sw).max().to_numpy(), pd.Series(es_l).rolling(sw).min().to_numpy()
    ym_wh, ym_wl = pd.Series(ym_h).rolling(sw).max().to_numpy(), pd.Series(ym_l).rolling(sw).min().to_numpy()

    if liq_src == "pdhl":
        nq_rh, nq_rl = df["pdh_nq"].to_numpy(), df["pdl_nq"].to_numpy()
        es_rh, es_rl = df["pdh_es"].to_numpy(), df["pdl_es"].to_numpy()
        ym_rh, ym_rl = df["pdh_ym"].to_numpy(), df["pdl_ym"].to_numpy()
    elif liq_src == "asia":
        nq_rh, nq_rl = df["asia_h_nq"].to_numpy(), df["asia_l_nq"].to_numpy()
        es_rh, es_rl = df["asia_h_es"].to_numpy(), df["asia_l_es"].to_numpy()
        ym_rh, ym_rl = df["asia_h_ym"].to_numpy(), df["asia_l_ym"].to_numpy()
    else:
        nq_rh, nq_rl = pd.Series(h).rolling(lookback).max().shift(sw).to_numpy(), pd.Series(l).rolling(lookback).min().shift(sw).to_numpy()
        es_rh, es_rl = pd.Series(es_h).rolling(lookback).max().shift(sw).to_numpy(), pd.Series(es_l).rolling(lookback).min().shift(sw).to_numpy()
        ym_rh, ym_rl = pd.Series(ym_h).rolling(lookback).max().shift(sw).to_numpy(), pd.Series(ym_l).rolling(lookback).min().shift(sw).to_numpy()

    nq_sw_l = (~np.isnan(nq_rl)) & (nq_wl < nq_rl)
    es_sw_l = (~np.isnan(es_rl)) & (es_wl < es_rl)
    ym_sw_l = (~np.isnan(ym_rl)) & (ym_wl < ym_rl)
    nq_sw_h = (~np.isnan(nq_rh)) & (nq_wh > nq_rh)
    es_sw_h = (~np.isnan(es_rh)) & (es_wh > es_rh)
    ym_sw_h = (~np.isnan(ym_rh)) & (ym_wh > ym_rh)

    bull_smt = (nq_sw_l & (~es_sw_l) & ((~ym_sw_l) if use_ym else True)) | (es_sw_l & (~nq_sw_l) & (ym_sw_l if use_ym else True))
    bear_smt = (nq_sw_h & (~es_sw_h) & ((~ym_sw_h) if use_ym else True)) | (es_sw_h & (~nq_sw_h) & (ym_sw_h if use_ym else True))

    ts_et = df.index.tz_convert("America/New_York")
    hm = ts_et.hour * 60 + ts_et.minute
    if session == "ldn_ny_am":
        sess_ok = ((hm >= 120) & (hm < 300)) | ((hm >= 510) & (hm < 720))  # 02-05 & 08:30-12:00 ET
    else:
        sess_ok = ((hm >= 120) & (hm < 300)) | ((hm >= 510) & (hm < 960))  # 02-05 & 08:30-16:00 ET

    h_s2, l_s2 = pd.Series(h).shift(2).to_numpy(), pd.Series(l).shift(2).to_numpy()
    bull_disp = (l > h_s2) | ((c - o) >= 0.55 * np.maximum(0.25, h - l))
    bear_disp = (h < l_s2) | ((o - c) >= 0.55 * np.maximum(0.25, h - l))
    b_fvg = (c > o) & (~np.isnan(nq_rl)) & (c > nq_rl) & bull_disp
    s_fvg = (c < o) & (~np.isnan(nq_rh)) & (c < nq_rh) & bear_disp

    if trigger == "fvg":
        b_conf, s_conf = b_fvg, s_fvg
    else:
        b_ci = np.zeros(n, dtype=bool)
        s_ci = np.zeros(n, dtype=bool)
        b_if = np.zeros(n, dtype=bool)
        s_if = np.zeros(n, dtype=bool)
        for i in np.flatnonzero(bull_smt | bear_smt):
            if trigger in ("cisd_ifvg", "any"):
                bc, sc = check_cisd_at(df, i)
                b_ci[i], s_ci[i] = bc, sc
            bi, si = check_ifvg_at(df, i)
            b_if[i], s_if[i] = bi, si
        if trigger == "ifvg":
            b_conf, s_conf = b_if, s_if
        elif trigger == "cisd_ifvg":
            b_conf, s_conf = (b_ci | b_if), (s_ci | s_if)
        else:
            b_conf, s_conf = (b_fvg | b_ci | b_if), (s_fvg | s_ci | s_if)

    if use_dr20 and "dr20_mid" in df.columns:
        dr20 = df["dr20_mid"].to_numpy()
        b_htf = (~np.isnan(dr20)) & (c > dr20)
        s_htf = (~np.isnan(dr20)) & (c < dr20)
    else:
        b_htf = s_htf = np.ones(n, dtype=bool)

    b_sig = bull_smt & b_conf & b_htf & sess_ok & (atr >= min_atr)
    s_sig = bear_smt & s_conf & s_htf & sess_ok & (atr >= min_atr)

    pnls = []
    last_exit = -999
    last_l = last_s = -999
    gap = max(4, sw)
    start_i = max(lookback + sw + 5, 50)
    for i in range(start_i, n - 3):
        d = 0
        if b_sig[i] and (i - last_l) >= gap:
            d = 1; last_l = i
        elif s_sig[i] and (i - last_s) >= gap:
            d = -1; last_s = i
        if d == 0 or (i - last_exit) < 3:
            continue
        cur_atr = float(atr[i])
        anc = float(nq_wl[i]) if d == 1 else float(nq_wh[i])
        sl = (anc - cur_atr * sl_buf) if d == 1 else (anc + cur_atr * sl_buf)

        if not use_ote705:
            eb = i + 1
            ep = float(o[eb])
            same_bar_ok = True
        else:
            lpx = (float(h[i]) - 0.705 * (float(h[i]) - anc)) if d == 1 else (float(l[i]) + 0.705 * (anc - float(l[i])))
            sig_c = float(c[i])
            if d == 1 and (lpx >= sig_c or lpx <= sl + min_r * 0.5):
                continue
            if d == -1 and (lpx <= sig_c or lpx >= sl - min_r * 0.5):
                continue
            raw_sig_r = max(min_r, abs(sig_c - sl))
            runaway = (sig_c + raw_sig_r * 2.0) if d == 1 else (sig_c - raw_sig_r * 2.0)
            eb, ep = -1, np.nan
            for k in range(i + 1, min(n - 1, i + max_wait + 1)):
                if d == 1:
                    if l[k] <= lpx:
                        ep, eb = min(float(o[k]), lpx), k; break
                    if h[k] >= runaway:
                        break
                else:
                    if h[k] >= lpx:
                        ep, eb = max(float(o[k]), lpx), k; break
                    if l[k] <= runaway:
                        break
            if eb < 0:
                continue
            same_bar_ok = False

        raw_risk = (ep - sl) if d == 1 else (sl - ep)
        if raw_risk < min_r:
            sl = (ep - min_r) if d == 1 else (ep + min_r)
            risk = min_r
        elif raw_risk > cur_atr * 3.0:
            continue
        else:
            risk = raw_risk

        cur_sl = sl
        tp = (ep + risk * rr) if d == 1 else (ep - risk * rr)
        be_done = False
        xb, xp = min(n - 1, eb + max_hold), float(c[min(n - 1, eb + max_hold)])
        start_j = eb
        if not same_bar_ok:
            if (d == 1 and l[eb] <= cur_sl) or (d == -1 and h[eb] >= cur_sl):
                xb, xp, start_j = eb, cur_sl, n
            else:
                start_j = eb + 1

        for j in range(start_j, min(n, eb + max_hold + 1)):
            if d == 1:
                if l[j] <= cur_sl:
                    xb, xp = j, cur_sl; break
                if h[j] >= tp:
                    xb, xp = j, tp; break
                if not be_done and h[j] >= ep + risk * be_r:
                    cur_sl = ep + 0.75; be_done = True
            else:
                if h[j] >= cur_sl:
                    xb, xp = j, cur_sl; break
                if l[j] <= tp:
                    xb, xp = j, tp; break
                if not be_done and l[j] <= ep - risk * be_r:
                    cur_sl = ep - 0.75; be_done = True

        net = ((xp - ep) if d == 1 else (ep - xp)) - 0.75
        pnls.append(net)
        last_exit = xb

    if not pnls:
        return {"n": 0, "wr": 0.0, "pf": 0.0, "payoff": 0.0, "pts": 0.0, "dd": 0.0}
    arr = np.array(pnls, dtype=float)
    w, ls = arr[arr > 0], arr[arr < 0]
    pf = float(w.sum() / abs(ls.sum())) if len(ls) else 99.0
    payoff = float(w.mean() / abs(ls.mean())) if (len(w) and len(ls)) else 0.0
    eq = np.cumsum(arr)
    pk = np.maximum.accumulate(np.insert(eq, 0, 0.0))[1:]
    dd = float((pk - eq).max())
    return {
        "n": len(arr),
        "wr": round(len(w) / len(arr) * 100, 1),
        "pf": round(pf, 2),
        "payoff": round(payoff, 2),
        "pts": round(float(arr.sum()), 1),
        "dd": round(dd, 1),
    }


def main():
    nq15, _ = fetch_live_chart("NQ=F", "15m", "60d"); time.sleep(0.2)
    es15, _ = fetch_live_chart("ES=F", "15m", "60d"); time.sleep(0.2)
    ym15, _ = fetch_live_chart("YM=F", "15m", "60d"); time.sleep(0.2)
    df15 = attach_causal_htf_levels(align_data(nq15.iloc[:-1], es15.iloc[:-1], ym15.iloc[:-1]))

    nq5, _ = fetch_live_chart("NQ=F", "5m", "60d"); time.sleep(0.2)
    es5, _ = fetch_live_chart("ES=F", "5m", "60d"); time.sleep(0.2)
    ym5, _ = fetch_live_chart("YM=F", "5m", "60d"); time.sleep(0.2)
    df5 = attach_causal_htf_levels(align_data(nq5.iloc[:-1], es5.iloc[:-1], ym5.iloc[:-1]))

    nq1m, _ = fetch_live_chart("NQ=F", "1m", "7d"); time.sleep(0.2)
    es1m, _ = fetch_live_chart("ES=F", "1m", "7d"); time.sleep(0.2)
    ym1m, _ = fetch_live_chart("YM=F", "1m", "7d"); time.sleep(0.2)
    df1m = align_data(nq1m.iloc[:-1], es1m.iloc[:-1], ym1m.iloc[:-1])

    nq1h, _ = fetch_live_chart("NQ=F", "1h", "730d"); time.sleep(0.2)
    es1h, _ = fetch_live_chart("ES=F", "1h", "730d"); time.sleep(0.2)
    ym1h, _ = fetch_live_chart("YM=F", "1h", "730d")
    df1h = attach_causal_htf_levels(align_data(nq1h.iloc[:-1], es1h.iloc[:-1], ym1h.iloc[:-1]))

    # Evaluate all verified V3 Institutional Champions
    m1m_scalp = quick_backtest_v3(df1m, 120, 10,  5.0, 0.50, 4.0, 1.5,  8.0, 90, liq_src="rolling", trigger="cisd_ifvg", session="ldn_ny",    use_ym=True)
    m5_ote    = quick_backtest_v3(df5,  144,  6,  8.0, 0.25, 4.0, 1.5, 10.0, 80, liq_src="rolling", trigger="any",       session="ldn_ny",    use_ym=True,  use_ote705=True, max_wait=6)
    m5_asia   = quick_backtest_v3(df5,  144,  6,  8.0, 0.35, 5.0, 1.5, 10.0, 80, liq_src="asia",    trigger="fvg",       session="ldn_ny",    use_ym=True)
    m15_flag  = quick_backtest_v3(df15,  48,  3, 12.0, 0.35, 3.5, 1.5, 14.0, 44, liq_src="rolling", trigger="fvg",       session="ldn_ny_am", use_ym=False)
    m1h_pdhl  = quick_backtest_v3(df1h,  24,  4, 25.0, 0.35, 5.0, 1.5, 22.0, 44, liq_src="pdhl",    trigger="ifvg",      session="ldn_ny",    use_ym=False)
    m1h_dr20  = quick_backtest_v3(df1h,  24,  4, 25.0, 0.35, 3.5, 1.5, 22.0, 44, liq_src="rolling", trigger="ifvg",      session="ldn_ny",    use_ym=True,  use_dr20=True)

    # Sync permanent V3.2 trade journal & pull unified breakeven-defense + PF stats
    import trade_journal
    trade_journal.main()
    j_data = __import__("json").loads((__import__("pathlib").Path(__file__).resolve().parent / "docs" / "journal_data.json").read_text(encoding="utf-8"))
    j_eng = {e["id"]: e["summary"] for e in j_data["engines"]}
    j_all = j_data["overall"]

    slv = compute_session_levels(df15)
    last_px = float(df1h["nq_close"].iloc[-1])
    dr20_val = float(df1h["dr20_mid"].dropna().iloc[-1]) if df1h["dr20_mid"].notna().any() else np.nan
    bias_str = "🟢 多頭順勢 (站上20日中軸)" if (not np.isnan(dr20_val) and last_px > dr20_val) else "🔴 空頭順勢 (跌破20日中軸)"
    now_tpe = pd.Timestamp.now(tz="Asia/Taipei").strftime("%Y-%m-%d %H:%M 台北時間")

    msg = (
        f"<b>📊 每日 NQ ICT+SMT V3.2 體檢＆保本防守戰績</b>\n"
        f"⏰ {now_tpe}\n"
        f"🏆 全策略保本達標成功率：<b>{j_all['defense_rate']}%</b> ({j_all['defense_ok']}/{j_all['total']}單｜✅{j_all['tp_cnt']} 🛡BE{j_all['be_cnt']} 🛑{j_all['sl_cnt']})\n"
        f"━━━━━━━━━━━━━━\n"
        f"<b>1️⃣ 15m V3.2 倫敦+紐約早盤 (NQ掃蕩 3.5R)</b>\n"
        f"   保本成功 <b>{j_eng['v3_15m_flag']['defense_rate']}%</b> (✅{j_eng['v3_15m_flag']['tp_cnt']} 🛡BE{j_eng['v3_15m_flag']['be_cnt']} 🛑{j_eng['v3_15m_flag']['sl_cnt']})｜PF <b>{j_eng['v3_15m_flag']['pf']}</b>｜<b>{j_eng['v3_15m_flag']['total_pts']:+.1f}點</b>\n"
        f"<b>2️⃣ 5m V3.2 OTE 70.5% 限價狙擊 (4.0R｜Prop最強)</b>\n"
        f"   保本成功 <b>{j_eng['v3_5m_ote']['defense_rate']}%</b> (✅{j_eng['v3_5m_ote']['tp_cnt']} 🛡BE{j_eng['v3_5m_ote']['be_cnt']} 🛑{j_eng['v3_5m_ote']['sl_cnt']})｜PF <b>{j_eng['v3_5m_ote']['pf']}</b>｜<b>{j_eng['v3_5m_ote']['total_pts']:+.1f}點</b>\n"
        f"<b>3️⃣ 5m V3.2 亞盤掃蕩 (NQ掃+現貨早盤 5.0R)</b>\n"
        f"   保本成功 <b>{j_eng['v3_5m_asia']['defense_rate']}%</b> (✅{j_eng['v3_5m_asia']['tp_cnt']} 🛡BE{j_eng['v3_5m_asia']['be_cnt']} 🛑{j_eng['v3_5m_asia']['sl_cnt']})｜PF <b>{j_eng['v3_5m_asia']['pf']}</b>｜<b>{j_eng['v3_5m_asia']['total_pts']:+.1f}點</b>\n"
        f"<b>4️⃣ 1H V3.2 PDH/PDL 純iFVG (5.0R｜2年)</b>\n"
        f"   保本成功 <b>{j_eng['v3_1h_pdhl']['defense_rate']}%</b> (✅{j_eng['v3_1h_pdhl']['tp_cnt']} 🛡BE{j_eng['v3_1h_pdhl']['be_cnt']} 🛑{j_eng['v3_1h_pdhl']['sl_cnt']})｜PF <b>{j_eng['v3_1h_pdhl']['pf']}</b>｜<b>{j_eng['v3_1h_pdhl']['total_pts']:+.1f}點</b>\n"
        f"<b>5️⃣ 1H V3.2 純iFVG + 20日順勢 (3.5R｜2年)</b>\n"
        f"   保本成功 <b>{j_eng['v3_1h_dr20']['defense_rate']}%</b> (✅{j_eng['v3_1h_dr20']['tp_cnt']} 🛡BE{j_eng['v3_1h_dr20']['be_cnt']} 🛑{j_eng['v3_1h_dr20']['sl_cnt']})｜PF <b>{j_eng['v3_1h_dr20']['pf']}</b>｜<b>{j_eng['v3_1h_dr20']['total_pts']:+.1f}點</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"🗺 <b>明日 NQ 關鍵 ICT 流動性與大結構作戰位</b>\n"
        f"• 20日大結構中軸：<code>{dr20_val:.2f}</code> → <b>{bias_str}</b>\n"
        f"• 前日高/低 (PDL~PDH)：<code>{slv['pdl']} ~ {slv['pdh']}</code>\n"
        f"• 亞盤高/低 (Asia) ：<code>{slv['asia_low']} ~ {slv['asia_high']}</code>\n"
        f"• 午夜開盤 (00:00 ET)：<code>{slv['midnight_open']}</code>\n"
        f"📒 <a href=\"https://ssuhsienli0111-crypto.github.io/nq-smt-telegram-monitor/\">點此開啟線上逐筆開單紀錄總表</a>"
    )
    print(msg.replace("<b>", "").replace("</b>", "").replace("<code>", "").replace("</code>", ""))
    if "--notify" in sys.argv:
        send_telegram_message(msg)


if __name__ == "__main__":
    main()
