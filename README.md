# NQ Futures ICT + SMT V3 Institutional Strategy & Daily Monitor

Automated **CME E-mini Nasdaq-100 (`NQ1!` / `NQ=F`)** ICT + SMT Divergence quantitative framework:
- **Zero-Delay Live Alerts**: TradingView Pine Script v5 (`nq_smt_v3_strategy.pine` & `nq_smt_v2_strategy.pine`) running on real-time CME data with native Telegram JSON Webhook delivery.
- **Daily Post-Close V3 Backtest Health Check**: GitHub Actions (`daily_backtest_optimize.yml`) runs every weekday at `22:15 UTC` (`06:15 Taipei`) to evaluate all verified V3 models and broadcast tomorrow's ICT liquidity & 20-day institutional orderflow map to Telegram.

## Verified V3 Institutional Models (`nq_smt_v3_strategy.pine`)
1. **15m Flagship (`FVG + London/NY AM S-Grade | 3.5R + 1.5R BE`)**: Pure CME `NQ+ES`, 3/3 folds profitable, Payoff `3.73:1`, PF `4.47`.
2. **5m OTE 70.5% Passive Limit Sniper (`4.0R + 1.5R BE`)**: Pullback limit order at ICT 70.5% OTE with automatic runaway/timeout cancellation; Payoff `4.48:1`, MaxDD `123.8 pts`, 100% Prop-Firm `$2.5k DD` survival (2×MNQ).
3. **5m Asia High/Low Sweep (`5.0R + 1.5R BE`)**: Strictly causal `18:00–02:00 ET` Asia liquidity sweep; Payoff `4.53:1`, 3/3 folds profitable.
4. **1H PDH/PDL + Pure iFVG (`5.0R + 1.5R BE`, 2.4-Year Verified)**: Pure CME `NQ+ES` without CISD noise; 4/4 chronological regimes profitable, PF `3.07`, MC `P(Profit) = 100%`.
5. **1H Pure iFVG + 20-Day Dealing Range Orderflow (`3.5R + 1.5R BE`, 2.4-Year Verified)**: PF `5.03`, Calmar `12.83`.

## Required GitHub Actions Secrets
Configure these encrypted Repository Secrets under **Settings → Secrets and variables → Actions**:
- `TELEGRAM_BOT_TOKEN`: Telegram Bot API token from `@BotFather`
- `TELEGRAM_CHAT_IDS`: Comma-separated Telegram chat / group IDs
- `SUBSCRIBERS_KEY`: AES-256-GCM key for encrypted subscriber vault
