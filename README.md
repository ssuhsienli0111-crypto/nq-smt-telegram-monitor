# NQ Futures ICT + SMT V4.3 Master Radar & Full-Spectrum Institutional System

Automated **CME E-mini Nasdaq-100 (`NQ1!` / `NQ=F`)** ICT + SMT Divergence quantitative system, validated across **all 9 standard CME timeframes (`1m / 2m / 3m / 5m / 15m / 30m / 1H / 2H / 4H`)** on **1.0 to 13.8 years of real TradingView Premium CME continuous futures data (`NQ1!` / `ES1!` / `YM1!`)** under strict live-desk execution parity (`$25 / $75 RT` slippage, 2-tick limit penetration, Prop Firm Intraday Trailing Drawdown, IS/OOS walk-forward, 8-point parameter neighborhood torture tests, and 1,000-trial Monte Carlo).

- **🧠 V4.3.1 Hardened Master All-in-One Radar (`nq_smt_v43_master_radar.pine` — Recommended for Live Alerts)**: Attach ONCE to a **`1m`** chart and create **ONLY ONE TradingView Alert** to monitor **ALL 11 champions (`1m / 3m / 5m×2 / 15m Unicorn / 30m / 1H×2 / 2H / 4H×2`)** simultaneously through a real-time **Master Anti-Conflict & Zero-Noise Arbiter** (`barstate.isconfirmed` + `alert.freq_once_per_bar_close` + `19` multi-year pre-warmed `request.security()` feeds + exact HTF bar-open Killzone parity = **`100.0%`** match vs native CME charts, `0` opposite conflicts, `0` bursts, global max-2 cap, 2-SL daily kill-switch, equal-risk `$300/R` sizing). Multi-year verified: **1Y All-11** `PF_R 2.23 → 2.69` (`+124.4R` / `+17,040 pt`), **3Y All-9 (`5m~4H`)** `PF_R 2.30 → 2.54` (`3/3` winning years, `30/36` months).
- **📊 Single-TF Deep Backtest Strategy (`nq_smt_v4_strategy.pine` V4.2/V4.3)**: Auto `1m~4H` TradingView Strategy Tester / Premium Deep Backtesting script with default-off pre-alert spam suppression (`sendPreAlerts=false`).
- **📒 Live Permanent Trade Journal (GitHub Pages)**: Auto-synced every 30 minutes during CME hours across **ALL 12 live engines (`1m` through `4H`)** at `https://ssuhsienli0111-crypto.github.io/nq-smt-telegram-monitor/`.
- **🗓 Daily Post-Close V4.3 Health Check**: GitHub Actions (`daily_backtest_optimize.yml`) runs every weekday at `22:15 UTC` (`06:15 Taipei`).

## V4.2 Ultimate Auto Champions (`nq_smt_v4_strategy.pine`)
1. **`1m` Auto (`Asia Unicorn Triad`)**: Asia H/L + Triad `ES+YM` NQ-Sweep + **ICT Unicorn (Breaker Block & 3K FVG Overlap)** + NY Cash AM (`09:30–12:00 ET`) + `1.5 ATR SL` → `5R + 2R Partial` (`1.0Y` Real CME: **BE `59.5%`**, **PF `$25/$75` = `2.46 / 2.27`**, **MinNB `1.99`**, `10/12` mo, `ClDD 152` / `TrDD 220`, **Prop `2×MNQ` `100%`**, Long PF `2.27` / Short PF `2.82`).
2. **`2m` Auto (`6H NY Cash AM Triad`)**: 6H Rolling + Triad `ES+YM` NQ-Sweep + FVG/Disp + `1H EMA20` + NY Cash AM + `1.5 ATR SL` → `5R + 2R Partial` (**BE `54.8%`**, **PF `2.15 / 2.00`**, **MinNB `1.70`**, `TrDD 251`, Prop `99.9%`).
3. **`3m` Auto (`London H/L Pure iFVG`)**: London H/L + NQ-Sweep + **Pure iFVG** + NY PM (`13:30–16:00 ET`) + `1.5 ATR SL` → `5R + 2R Partial` (**PF `2.21 / 1.98`**, **H1/H2 = `2.20 / 2.22`**, **MinNB `2.00`**, `ClDD 170` / `TrDD 186`, **Prop `2×MNQ` `100%`**, Long PF `2.44` / Short PF `2.01`; **ZERO conflict** with `1m` AM & `5m` London!).
4. **`5m` Auto (`12H Prop King`)**: 12H NQ Sweep + Pure iFVG + Daily EMA20 + OTE 61.8% + `+2R` 50% Partial (`3/3 Yrs`, `PF 1.85`, `ClDD 216`, `Prop 98.3%`); plus **`5m London Asia+EMA20`** (`TrDD 249`, `100% Prop`) and **`5m 12H+4H EMA20`** (`ClDD 137`, `TrDD 189`, `PF 2.06`).
5. **`15m` Auto (`ICT Unicorn`)**: London H/L Sweep + Both SMT + **Breaker Block & 3K FVG Overlap CE Limit** (`4/4 Yrs`, **BE `66.7%`**, **PF `3.49` / `3.90` w/ DOL**, `ClDD 191`, `MC 100%`); plus **`15m NY PM OTE 61.8%`** (`PF 2.64`, `TrDD 265`).
6. **`30m` Auto (`48H+EMA20+1.5ATR`)**: 48H + FVG/Disp + Daily EMA20 + `1.5 ATR SL` → `4R` + 4h Stale Cut (`4/4 Yrs`, **BE `62.3%`**, **PF `3.64`**, `+4,312 pts`, `ClDD 314`).
7. **`1H` Auto (`48H+EMA20+6h Stale Cut`)**: `4/4 Yrs`, **BE `55.0%`**, **PF `4.15`**, `ClDD 311`; plus **`1H PDH/PDL Pure iFVG + 6h Stale Cut`** (**PF `4.44`**, `+8,044 pts`, `TrDD -25%`).
8. **`2H` Auto (`3-Day + True 3K FVG + 60D`)**: `4/4 Yrs`, **BE `59.0%`**, **PF `3.13 / 3.98`**, `ClDD 356`.
9. **`4H` Auto (`13.8Y Weekly Shield Wick`)**: `PWH/PWL` + True 3K FVG + Wick `0.35 ATR` → `4R` (**PF `2.02`**, `IS/OOS 1.90/2.05`, `+8,794 pts`, `10/13 Yrs`); plus **`4H 5-Day Triad Pure iFVG`** (**PF `2.15`**, `+9,801 pts`, **`2022 Bear PF 7.72`**).

## Required GitHub Actions Secrets
Configure under **Settings → Secrets and variables → Actions**:
- `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_IDS`, `SUBSCRIBERS_KEY`
