# NQ Futures ICT + SMT V4 Multi-Year Institutional Strategy & Daily Monitor

Automated **CME E-mini Nasdaq-100 (`NQ1!` / `NQ=F`)** ICT + SMT Divergence quantitative system, validated on **3.0 to 13.8 years of real TradingView Premium CME continuous futures data (`NQ1!` / `ES1!` / `YM1!`)** under exact TradingView execution friction (`$25 RT = 1.25 NQ pts`), 3× slippage stress (`$75 RT`), year-by-year profitability, strict IS/OOS walk-forward, 5-point parameter neighborhood checks, and 1,000-trial Monte Carlo simulation.

- **Zero-Delay Live Alerts**: TradingView Pine Script v5 (`nq_smt_v4_strategy.pine`, plus legacy `nq_smt_v3_strategy.pine` & `nq_smt_v2_strategy.pine`) running on real-time CME data with native Telegram JSON Webhook delivery.
- **Live Permanent Trade Journal (GitHub Pages)**: Auto-synced every 30 minutes during CME sessions (`trade_journal_sync.yml`) at `https://ssuhsienli0111-crypto.github.io/nq-smt-telegram-monitor/`.
- **Daily Post-Close V4 Health Check**: GitHub Actions (`daily_backtest_optimize.yml`) runs every weekday at `22:15 UTC` (`06:15 Taipei`) to verify all 6 live V4 engines and broadcast tomorrow's ICT Institutional Liquidity & Trend Map (`Daily EMA20`, `20D/60D Mid`, `PWH/PWL`, `PDH/PDL`, `Asia H/L`, `Midnight Open`).

## Gauntlet-Verified V4 Institutional Models (`nq_smt_v4_strategy.pine`)
1. **1H V4 Flagship (`48H Both SMT + FVG/Disp + Daily EMA20 | LDN+NY PM 5.0R`)**: 4/4 years profitable (`2023–2026`), BE Defense `55.0%`, PF `3.78` (`3.68` at 3× slip), `+5,366 pts`, MaxDD `311 pts` (`Calmar 17.28`).
2. **1H V4 PDH/PDL Evolution (`ET-Day PDH/PDL Both SMT + Pure iFVG | LDN+NY PM 5.0R`)**: 4/4 years profitable, BE Defense `48.1%`, PF `3.37`, `+7,354 pts`, MC `P(Profit) = 100.0%`.
3. **1H V4 Weekly Level (`PWH/PWL Both SMT + True 3K FVG + 20D Trend + 1.5 ATR SL | 4.0R`, All Sessions)**: 4/4 years profitable, BE Defense `59.0%`, PF `3.27`, `+3,994 pts`.
4. **5m V4 Prop King (`6H NQ Sweep Only + Pure iFVG + Daily EMA20 + OTE 61.8% + 2R 50% Partial + 1.5R BE -> 5.0R`)**: 3/3 full years profitable (`2024–2026`), BE Defense `50.6%`, PF `1.90`, MaxDD `311 pts`, Prop `$2.5k DD` survival `99.8%` (`2×MNQ`).
5. **5m V4 London Asia Sniper (`Asia H/L Both SMT + FVG + OTE 61.8% + 2R 50% Partial -> 5.0R | 02-05 ET`)**: 3/3 years profitable (`153` trades), BE Defense `49.0%`, PF `1.60`, MaxDD `280 pts`, Prop survival `100.0%`.
6. **15m V4 NY PM Sniper (`12H Both SMT + Pure iFVG | NY PM 13:30-16:00 ET 3.5R`)**: 4/4 years profitable (`2023–2026`), PF `1.99`, `+2,304 pts`, MaxDD `448 pts`.
7. **4H V4 13.8-Year All-Weather Swing (`3-Day Triad SMT ES+YM + FVG + 60D Trend | 5.0R`)**: **10/11 years profitable** (`2017–2026` ten consecutive winning years), PF `1.76`, `+7,605 pts`.
8. **4H V4 13.8-Year Weekly Shield (`PWH/PWL Both SMT + True 3K FVG + 1.5 ATR SL | 4.0R`)**: 9/13 years profitable including **2022 Bear Market (`PF 2.47 / +2,165 pts`)**, PF `1.72`, `Calmar 7.03`.

## Required GitHub Actions Secrets
Configure these encrypted Repository Secrets under **Settings → Secrets and variables → Actions**:
- `TELEGRAM_BOT_TOKEN`: Telegram Bot API token from `@BotFather`
- `TELEGRAM_CHAT_IDS`: Comma-separated Telegram chat / group IDs
- `SUBSCRIBERS_KEY`: AES-256-GCM key for encrypted subscriber vault
