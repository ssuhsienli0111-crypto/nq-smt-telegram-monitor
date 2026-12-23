#!/usr/bin/env python3
"""
Daily Automated NQ ICT+SMT Walk-Forward Backtest & Strategy Health Check
========================================================================
Runs automatically after daily CME close via GitHub Actions so the system
never sits idle: re-fetches fresh CME futures data (5m/15m 60d + 1h 2y),
evaluates all 4 High-R:R ICT+SMT engines, and broadcasts a concise daily
strategy health report & tomorrow's ICT liquidity map to Telegram.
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


def compute_midnight_open_arr(df: pd.DataFrame) -> np.ndarray:
    ts_et = df.index.tz_convert("America/New_York")
    dates = ts_et.date
    opens = df["nq_open"].to_numpy()
    mo = np.full(len(df), np.nan)
    cur = np.nan
    last_d = None
    for i in range(len(df)):
        if dates[i] != last_d:
            cur = opens[i]
            last_d = dates[i]
        mo[i] = cur
    return mo


def quick_backtest_high_rr(
    df: pd.DataFrame,
    lookback: int,
    sw: int,
    min_atr: float,
    sl_mode: str,
    sl_buf: float,
    rr: float,
    be_r: float,
    min_r: float,
    max_hold: int,
    mode: str = "fvg_close",
    use_po3: bool = False,
) -> dict:
    nq_df = df[["nq_open", "nq_high", "nq_low", "nq_close"]].rename(
        columns={"nq_open": "open", "nq_high": "high", "nq_low": "low", "nq_close": "close"}
    )
    atr = compute_atr(nq_df, 14).to_numpy()
    o, h, l, c = df["nq_open"].to_numpy(), df["nq_high"].to_numpy(), df["nq_low"].to_numpy(), df["nq_close"].to_numpy()
    es_h, es_l = df["es_high"].to_numpy(), df["es_low"].to_numpy()
    ym_h, ym_l = df["ym_high"].to_numpy(), df["ym_low"].to_numpy()

    nq_rh = pd.Series(h).rolling(lookback).max().shift(sw).to_numpy()
    nq_rl = pd.Series(l).rolling(lookback).min().shift(sw).to_numpy()
    es_rh = pd.Series(es_h).rolling(lookback).max().shift(sw).to_numpy()
    es_rl = pd.Series(es_l).rolling(lookback).min().shift(sw).to_numpy()
    ym_rh = pd.Series(ym_h).rolling(lookback).max().shift(sw).to_numpy()
    ym_rl = pd.Series(ym_l).rolling(lookback).min().shift(sw).to_numpy()

    nq_wh = pd.Series(h).rolling(sw).max().to_numpy()
    nq_wl = pd.Series(l).rolling(sw).min().to_numpy()
    es_wh = pd.Series(es_h).rolling(sw).max().to_numpy()
    es_wl = pd.Series(es_l).rolling(sw).min().to_numpy()
    ym_wh = pd.Series(ym_h).rolling(sw).max().to_numpy()
    ym_wl = pd.Series(ym_l).rolling(sw).min().to_numpy()

    nq_sw_l, es_sw_l, ym_sw_l = (nq_wl < nq_rl), (es_wl < es_rl), (ym_wl < ym_rl)
    nq_sw_h, es_sw_h, ym_sw_h = (nq_wh > nq_rh), (es_wh > es_rh), (ym_wh > ym_rh)

    # Bidirectional Triad SMT (NQ sweep while ES+YM hold, OR ES+YM sweep while NQ holds)
    bull_smt = (nq_sw_l & (~es_sw_l) & (~ym_sw_l)) | (es_sw_l & (~nq_sw_l) & ym_sw_l)
    bear_smt = (nq_sw_h & (~es_sw_h) & (~ym_sw_h)) | (es_sw_h & (~nq_sw_h) & ym_sw_h)

    ts_et = df.index.tz_convert("America/New_York")
    hm = ts_et.hour * 60 + ts_et.minute
    ldn_ny = ((hm >= 120) & (hm < 300)) | ((hm >= 510) & (hm < 960))  # 02:00-05:00 & 08:30-16:00 ET

    n = len(df)
    if mode == "fvg_close":
        h_s2 = pd.Series(h).shift(2).to_numpy()
        l_s2 = pd.Series(l).shift(2).to_numpy()
        bull_disp = (l > h_s2) | ((c - o) >= 0.55 * np.maximum(0.25, h - l))
        bear_disp = (h < l_s2) | ((o - c) >= 0.55 * np.maximum(0.25, h - l))
        b_conf = (c > o) & (c > nq_rl) & bull_disp
        s_conf = (c < o) & (c < nq_rh) & bear_disp
    else:
        b_conf = np.zeros(n, dtype=bool)
        s_conf = np.zeros(n, dtype=bool)
        for i in np.flatnonzero(bull_smt | bear_smt):
            bc, sc = check_cisd_at(df, i)
            bi, si = check_ifvg_at(df, i)
            b_conf[i] = bc or bi
            s_conf[i] = sc or si

    if use_po3:
        mo = compute_midnight_open_arr(df)
        b_po3 = (~np.isnan(mo)) & (nq_wl < mo)
        s_po3 = (~np.isnan(mo)) & (nq_wh > mo)
    else:
        b_po3 = s_po3 = np.ones(n, dtype=bool)

    b_sig = bull_smt & b_conf & b_po3 & ldn_ny & (atr >= min_atr)
    s_sig = bear_smt & s_conf & s_po3 & ldn_ny & (atr >= min_atr)

    pnls = []
    last_exit = -999
    for i in range(max(lookback + sw + 5, 50), n - 2):
        if (i - last_exit) < 3:
            continue
        d = 1 if b_sig[i] else (-1 if s_sig[i] else 0)
        if d == 0:
            continue
        eb = i + 1
        ep = o[eb]
        if sl_mode == "wick":
            ws = max(0, i - sw + 1)
            raw = ((ep - np.min(l[ws : i + 1])) if d == 1 else (np.max(h[ws : i + 1]) - ep)) + atr[i] * sl_buf
            if raw > atr[i] * 3.0:
                continue
            risk = max(min_r, raw)
        else:
            risk = max(min_r, atr[i] * sl_buf)
        cur_sl = ep - risk if d == 1 else ep + risk
        tp = ep + risk * rr if d == 1 else ep - risk * rr
        be_done = False
        xb, xp = min(n - 1, eb + max_hold), c[min(n - 1, eb + max_hold)]
        for j in range(eb, min(n, eb + max_hold + 1)):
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
        return {"n": 0, "wr": 0.0, "pf": 0.0, "payoff": 0.0, "pts": 0.0}
    arr = np.array(pnls)
    w, ls = arr[arr > 0], arr[arr < 0]
    pf = float(w.sum() / abs(ls.sum())) if len(ls) else 99.0
    payoff = float(w.mean() / abs(ls.mean())) if (len(w) and len(ls)) else 0.0
    return {"n": len(arr), "wr": round(len(w) / len(arr) * 100, 1), "pf": round(pf, 2), "payoff": round(payoff, 2), "pts": round(float(arr.sum()), 1)}


def main():
    nq15, _ = fetch_live_chart("NQ=F", "15m", "60d"); time.sleep(0.2)
    es15, _ = fetch_live_chart("ES=F", "15m", "60d"); time.sleep(0.2)
    ym15, _ = fetch_live_chart("YM=F", "15m", "60d"); time.sleep(0.2)
    df15 = align_data(nq15.iloc[:-1], es15.iloc[:-1], ym15.iloc[:-1])

    nq5, _ = fetch_live_chart("NQ=F", "5m", "60d"); time.sleep(0.2)
    es5, _ = fetch_live_chart("ES=F", "5m", "60d"); time.sleep(0.2)
    ym5, _ = fetch_live_chart("YM=F", "5m", "60d"); time.sleep(0.2)
    df5 = align_data(nq5.iloc[:-1], es5.iloc[:-1], ym5.iloc[:-1])

    nq1m, _ = fetch_live_chart("NQ=F", "1m", "7d"); time.sleep(0.2)
    es1m, _ = fetch_live_chart("ES=F", "1m", "7d"); time.sleep(0.2)
    ym1m, _ = fetch_live_chart("YM=F", "1m", "7d"); time.sleep(0.2)
    df1m = align_data(nq1m.iloc[:-1], es1m.iloc[:-1], ym1m.iloc[:-1])

    nq1h, _ = fetch_live_chart("NQ=F", "1h", "730d"); time.sleep(0.2)
    es1h, _ = fetch_live_chart("ES=F", "1h", "730d"); time.sleep(0.2)
    ym1h, _ = fetch_live_chart("YM=F", "1h", "730d")
    df1h = align_data(nq1h.iloc[:-1], es1h.iloc[:-1], ym1h.iloc[:-1])

    m1m_scalp = quick_backtest_high_rr(df1m, 120, 10, 5.0, "wick", 0.50, 4.0, 1.5,  8.0, 90, mode="cisd_or_ifvg")
    m5_snip   = quick_backtest_high_rr(df5,  144,  6, 8.0, "atr",  1.50, 4.0, 1.5, 12.0, 72, mode="fvg_close")
    m15_wick  = quick_backtest_high_rr(df15,  48,  3, 12.0, "wick", 0.35, 3.5, 1.5, 18.0, 40, mode="fvg_close")
    m1h_po3   = quick_backtest_high_rr(df1h,  24,  4, 25.0, "wick", 0.35, 3.5, 1.5, 30.0, 36, mode="cisd_or_ifvg", use_po3=True)

    slv = compute_session_levels(df15)
    now_tpe = pd.Timestamp.now(tz="Asia/Taipei").strftime("%Y-%m-%d %H:%M 台北時間")

    msg = (
        f"<b>📊 每日 NQ ICT/SMT 四週期高盈虧比自動回測體檢</b>\n"
        f"⏰ {now_tpe}\n"
        f"━━━━━━━━━━━━━━\n"
        f"<b>1️⃣ 1m iFVG/CISD 狙擊 (4.0R｜7日)</b>\n"
        f"   {m1m_scalp['n']}筆｜盈虧比 <b>{m1m_scalp['payoff']}:1</b>｜PF <b>{m1m_scalp['pf']}</b>｜<b>{m1m_scalp['pts']:+.1f} 點</b>\n"
        f"<b>2️⃣ 5m FVG 高倍狙擊 (4.0R｜60日)</b>\n"
        f"   {m5_snip['n']}筆｜盈虧比 <b>{m5_snip['payoff']}:1</b>｜PF <b>{m5_snip['pf']}</b>｜<b>{m5_snip['pts']:+.1f} 點</b>\n"
        f"<b>3️⃣ 15m FVG 極窄影線停損 (3.5R｜60日)</b>\n"
        f"   {m15_wick['n']}筆｜盈虧比 <b>{m15_wick['payoff']}:1</b>｜PF <b>{m15_wick['pf']}</b>｜<b>{m15_wick['pts']:+.1f} 點</b>\n"
        f"<b>4️⃣ 1H iFVG/CISD + PO3 波段王 (3.5R｜2年)</b>\n"
        f"   {m1h_po3['n']}筆｜盈虧比 <b>{m1h_po3['payoff']}:1</b>｜PF <b>{m1h_po3['pf']}</b>｜<b>{m1h_po3['pts']:+.1f} 點</b>\n"
        f"━━━━━━━━━━━━━━\n"
        f"🗺 <b>明日 NQ 關鍵 ICT 流動性作戰位</b>\n"
        f"• 前日高/低 (PDL/PDH)：<code>{slv['pdl']} ~ {slv['pdh']}</code>\n"
        f"• 亞盤高/低 (Asia) ：<code>{slv['asia_low']} ~ {slv['asia_high']}</code>\n"
        f"• 午夜開盤 (00:00 ET)：<code>{slv['midnight_open']}</code>"
    )
    print(msg.replace("<b>", "").replace("</b>", "").replace("<code>", "").replace("</code>", ""))
    if "--notify" in sys.argv:
        send_telegram_message(msg)


if __name__ == "__main__":
    main()
