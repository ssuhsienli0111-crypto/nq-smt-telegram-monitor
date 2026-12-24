#!/usr/bin/env python3
"""
Daily Automated NQ ICT+SMT V4 Institutional Health Check & Liquidity Map
========================================================================
Runs automatically after daily CME close via GitHub Actions (06:15 Taipei):
  - Syncs the permanent V4 Trade Journal (6 Gauntlet-Verified Multi-Year Engines):
      1) 1H V4 旗艦  (48H + FVG/Disp + Daily EMA20 | LDN+NY PM 5R)
      2) 1H V4 進化  (PDH/PDL + Pure iFVG | LDN+NY PM 5R)
      3) 1H V4 週線  (PWH/PWL + True 3K FVG + 20D Trend + 1.5ATR 4R)
      4) 15m V4 尾盤 (12H Both SMT + Pure iFVG | NY PM 3.5R)
      5) 5m V4 Prop  (6H NQ Sweep + Pure iFVG + EMA20 + OTE 61.8% + 2R減半)
      6) 5m V4 亞盤  (Asia H/L + FVG + OTE 61.8% + 2R減半 | London KZ)
  - Broadcasts concise daily V4 defense-first performance + tomorrow's full
    ICT Institutional Map (Daily EMA20, 20D/60D Mid, PWH/PWL, PDH/PDL, Asia, MO)
    to Telegram (including Group).
"""

import json
import sys
import time
from pathlib import Path
import numpy as np
import pandas as pd

from monitor import (
    fetch_live_chart,
    align_data,
    compute_session_levels,
    send_telegram_message,
)


def attach_causal_htf_levels(df: pd.DataFrame) -> pd.DataFrame:
    """Strictly causal ET-calendar PDH/PDL, 20-day Dealing Range Midpoint, and Asia H/L (18-02 ET)."""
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


def main():
    import trade_journal

    trade_journal.main()
    j_path = Path(__file__).resolve().parent / "docs" / "journal_data.json"
    j_data = json.loads(j_path.read_text(encoding="utf-8"))
    j_eng = {e["id"]: e["summary"] for e in j_data["engines"]}
    j_all = j_data["overall"]

    # Fetch fresh HTF Institutional Reference Map (Daily EMA20, DR20/60, PWH/PWL, PDH/PDL, Asia, MO)
    nq1d, _ = fetch_live_chart("NQ=F", "1d", "180d"); time.sleep(0.15)
    nq15, _ = fetch_live_chart("NQ=F", "15m", "10d"); time.sleep(0.15)
    es15, _ = fetch_live_chart("ES=F", "15m", "10d"); time.sleep(0.15)
    ym15, _ = fetch_live_chart("YM=F", "15m", "10d")

    df15 = align_data(nq15.iloc[:-1], es15.iloc[:-1], ym15.iloc[:-1])
    slv = compute_session_levels(df15)
    last_px = float(df15["nq_close"].iloc[-1])

    d_idx = nq1d.index.tz_convert("America/New_York").date if nq1d.index.tz else nq1d.index.date
    dnq = pd.DataFrame({
        "h": nq1d["high"].astype(float).to_numpy(),
        "l": nq1d["low"].astype(float).to_numpy(),
        "c": nq1d["close"].astype(float).to_numpy(),
    }, index=d_idx)
    dnq = dnq[~dnq.index.duplicated(keep="last")].sort_index()
    ema20_val = float(dnq["c"].ewm(span=20, adjust=False).mean().iloc[-1])
    dr20_val = float(0.5 * (dnq["h"].tail(20).max() + dnq["l"].tail(20).min()))
    dr60_val = float(0.5 * (dnq["h"].tail(60).max() + dnq["l"].tail(60).min()))

    iso = pd.to_datetime(dnq.index).isocalendar()
    wk_key = (iso.year.astype(str) + "-" + iso.week.astype(str)).to_numpy()
    wk_agg = dnq.groupby(wk_key, sort=False).agg(h=("h", "max"), l=("l", "min"))
    pwh_val = float(wk_agg["h"].iloc[-2]) if len(wk_agg) >= 2 else float(wk_agg["h"].iloc[-1])
    pwl_val = float(wk_agg["l"].iloc[-2]) if len(wk_agg) >= 2 else float(wk_agg["l"].iloc[-1])

    ema_bias = "🟢 多頭順勢 (站上日線EMA20)" if last_px > ema20_val else "🔴 空頭順勢 (跌破日線EMA20)"
    now_tpe = pd.Timestamp.now(tz="Asia/Taipei").strftime("%Y-%m-%d %H:%M 台北時間")

    def _row(eid: str, title: str) -> str:
        s = j_eng.get(eid, {})
        return (
            f"<b>{title}</b>\n"
            f"   保本成功 <b>{s.get('defense_rate', 0)}%</b> "
            f"(✅{s.get('tp_cnt', 0)} 🛡BE{s.get('be_cnt', 0)} 🛑{s.get('sl_cnt', 0)})｜"
            f"PF <b>{s.get('pf', 0)}</b>｜<b>{s.get('total_pts', 0):+.1f}點</b>"
        )

    msg = (
        f"<b>📊 每日 NQ ICT+SMT V4 體檢＆保本防守戰績</b>\n"
        f"⏰ {now_tpe}｜NQ 收盤 <code>{last_px:.2f}</code>\n"
        f"🏆 V4 全策略保本達標：<b>{j_all['defense_rate']}%</b> "
        f"({j_all['defense_ok']}/{j_all['total']}單｜✅{j_all['tp_cnt']} 🛡BE{j_all['be_cnt']} 🛑{j_all['sl_cnt']}｜PF <b>{j_all['pf']}</b>)\n"
        f"━━━━━━━━━━━━━━\n"
        + _row("v4_1h_48h", "1️⃣ 1H V4 旗艦｜48H+FVG+EMA20 (倫敦+尾盤 5R)") + "\n"
        + _row("v4_1h_pdhl", "2️⃣ 1H V4 進化｜PDH/PDL 純iFVG (倫敦+尾盤 5R)") + "\n"
        + _row("v4_1h_pwhl", "3️⃣ 1H V4 週線｜PWH/PWL 真FVG+20D (4R)") + "\n"
        + _row("v4_15m_nypm", "4️⃣ 15m V4 尾盤｜12H雙向SMT+純iFVG (3.5R)") + "\n"
        + _row("v4_5m_prop", "5️⃣ 5m V4 Prop｜6H NQ掃+iFVG+OTE61.8%") + "\n"
        + _row("v4_5m_asia", "6️⃣ 5m V4 亞盤｜倫敦亞盤+OTE61.8%") + "\n"
        + f"━━━━━━━━━━━━━━\n"
        f"🗺 <b>明日 NQ V4 關鍵 ICT 流動性＆趨勢防線</b>\n"
        f"• 日線 EMA20 (V4主濾網)：<code>{ema20_val:.2f}</code> → <b>{ema_bias}</b>\n"
        f"• 20日 / 60日結構中軸：<code>{dr20_val:.1f}</code> / <code>{dr60_val:.1f}</code>\n"
        f"• 前週高/低 (PWL~PWH)：<code>{pwl_val:.2f} ~ {pwh_val:.2f}</code>\n"
        f"• 前日高/低 (PDL~PDH)：<code>{slv['pdl']} ~ {slv['pdh']}</code>\n"
        f"• 亞盤高/低 (Asia) ：<code>{slv['asia_low']} ~ {slv['asia_high']}</code>\n"
        f"• 午夜開盤 (00:00 ET)：<code>{slv['midnight_open']}</code>\n"
        f"📒 <a href=\"https://ssuhsienli0111-crypto.github.io/nq-smt-telegram-monitor/\">點此開啟 V4 線上逐筆開單紀錄總表</a>"
    )
    print(msg.replace("<b>", "").replace("</b>", "").replace("<code>", "").replace("</code>", ""))
    if "--notify" in sys.argv:
        send_telegram_message(msg)


if __name__ == "__main__":
    main()
