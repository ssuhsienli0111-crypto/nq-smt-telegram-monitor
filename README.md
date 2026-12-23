# NQ Futures ICT + SMT High-R:R 15-Second Live Relay Monitor

24/5 automated **CME E-mini Nasdaq-100 (`NQ=F`)** ICT + SMT Divergence real-time monitoring, Telegram alerting, daily walk-forward backtest health check, and TradingView Pine Script v5 strategy.

## Architecture (V3 — 15-Second Cloud Relay)
- **3 Walk-Forward OOS Verified High-R:R Engines (3.5R–4.0R + 1.5R Breakeven)**:
  1. **15m Flagship (`FVG / Displacement + Tight Sweep-Wick SL 0.35 ATR`)**: 3.5R target, +1.5R BE move.
  2. **1H 2-Year Swing (`ICT iFVG / CISD + 00:00 ET Midnight Open PO3`)**: 3.5R target, +1.5R BE move.
  3. **5m Sniper (`FVG / Displacement + 1.5 ATR SL`)**: 4.0R target, +1.5R BE move.
- **15-Second Live Polling**: Every 5-minute GitHub Actions relay job polls live `NQ=F`, `ES=F`, and `YM=F` quotes every **15 seconds** (24/5 across CME Globex, skipping weekend & daily CME maintenance break automatically).
- **5-Stage Real-Time Alert Lifecycle**:
  1. 🟡 **15s Intra-Bar Pre-Alert**: Immediate notification when NQ sweeps liquidity while ES/YM holds.
  2. 🟢 / 🔴 **Causal Entry Signal**: Fires on closed-bar FVG / iFVG / CISD + PO3 confirmation with Entry, Tight SL, +1.5R BE trigger, TP, NQ/MNQ USD sizing, and current ICT Killzone label.
  3. 🛡 **+1.5R Breakeven Alert**: Triggers within 15 seconds when price reaches +1.5R.
  4. ⚪ **Setup Invalidated**: Fires within 15 seconds if ES/YM breaks divergence or reversal fails.
  5. ✅ / 🛑 **Exit Alert**: Tracks active position on strictly post-entry bars/ticks for TP, SL, BE, or time stop.
- **TradingView Integration**: Copy `nq_smt_v2_strategy.pine` into TradingView Pine Editor on `NQ1!` / `MNQ1!` for millisecond chart alerts & Strategy Tester verification.

## Required GitHub Actions Secrets
Configure these encrypted Repository Secrets under **Settings → Secrets and variables → Actions**:
- `TELEGRAM_BOT_TOKEN`: Telegram Bot API token from `@BotFather`
- `TELEGRAM_CHAT_IDS`: Comma-separated Telegram chat / group / channel IDs
