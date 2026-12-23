"""
NQ Futures ICT SMT Divergence Strategy Engine & Backtester
=========================================================
Zero-lookahead causal backtesting engine for E-mini Nasdaq-100 (NQ=F)
paired with E-mini S&P 500 (ES=F) and optional E-mini Dow (YM=F).

Contract Specs (CME NQ):
  - Point Value: $20 / point (MNQ = $2 / point)
  - Tick Size: 0.25 points ($5.00)
  - Default Friction: $5 commission + 0.50 pt ($10) slippage = $15 RT (0.75 pts)
"""

from dataclasses import dataclass, asdict
from typing import List, Dict, Optional, Tuple
import numpy as np
import pandas as pd


@dataclass
class SMTParams:
    timeframe: str = "15m"
    swing_order: int = 3          # bars on each side to confirm a pivot (causal: known at i + swing_order)
    smt_window: int = 6           # max bars between NQ and ES sweeps/pivots to count as divergence
    smt_mode: str = "both"        # "both", "nq_strong" (ES sweeps, NQ holds), "nq_sweep" (NQ sweeps, ES holds)
    confirm_mode: str = "close"   # "close" (reversal candle close), "mss" (micro structure break), "immediate"
    session: str = "ny_all"       # "all", "ny_am" (8:30-12:00 ET), "ny_all" (8:30-16:00 ET), "ldn_ny"
    trend_ema: int = 0            # 0 = off, >0 = EMA period filter (long above EMA, short below EMA)
    use_ym_confirm: bool = False  # require YM to also diverge with the swept asset
    sl_mode: str = "atr"          # "atr" or "swing"
    sl_mult: float = 1.5          # ATR multiplier for SL (or buffer if swing)
    rr_ratio: float = 2.0         # Take profit Risk:Reward multiple
    be_trigger_r: float = 0.0     # 0 = off, >0 = move SL to breakeven once +be_trigger_r reached
    max_hold_bars: int = 48       # time exit if neither SL nor TP hit
    min_atr_pts: float = 8.0      # skip dead/low-volatility chop
    cooldown_bars: int = 3        # minimum bars between trades
    point_value: float = 20.0     # $20 per point for NQ ($2 for MNQ)
    friction_pts: float = 0.75    # 0.50 pt slippage + $5 ($0.25 pt) commission = 0.75 pts RT


@dataclass
class Trade:
    entry_time: str
    exit_time: str
    direction: str          # "LONG" or "SHORT"
    smt_type: str           # "NQ_STRONG_ES_SWEEP", "NQ_SWEEP_ES_HOLD", etc.
    entry_price: float
    stop_loss: float
    take_profit: float
    exit_price: float
    exit_reason: str        # "TP", "SL", "BE", "TIME", "EOD"
    pnl_pts: float
    pnl_usd_nq: float
    pnl_usd_mnq: float
    r_multiple: float
    hold_bars: int
    nq_ref_level: float
    es_ref_level: float


def compute_atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    h, l, c = df["high"], df["low"], df["close"]
    tr = pd.concat([
        h - l,
        (h - c.shift(1)).abs(),
        (l - c.shift(1)).abs(),
    ], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def compute_causal_swings(df: pd.DataFrame, order: int) -> Tuple[np.ndarray, np.ndarray]:
    """
    Returns arrays (last_sh_price, last_sh_idx, last_sl_price, last_sl_idx)
    strictly causal: a pivot at index p is ONLY known starting at index p + order.
    """
    n = len(df)
    highs = df["high"].to_numpy()
    lows = df["low"].to_numpy()

    is_sh = np.zeros(n, dtype=bool)
    is_sl = np.zeros(n, dtype=bool)

    for p in range(order, n - order):
        win_h = highs[p - order : p + order + 1]
        win_l = lows[p - order : p + order + 1]
        if highs[p] == win_h.max() and np.sum(win_h == highs[p]) == 1:
            is_sh[p] = True
        if lows[p] == win_l.min() and np.sum(win_l == lows[p]) == 1:
            is_sl[p] = True

    # Causal rolling most recent confirmed swing high / low at bar i
    # At bar i, pivots up to p = i - order are confirmed.
    sh_price = np.full(n, np.nan)
    sl_price = np.full(n, np.nan)
    sh_idx = np.full(n, -1, dtype=int)
    sl_idx = np.full(n, -1, dtype=int)

    cur_sh, cur_sh_i = np.nan, -1
    cur_sl, cur_sl_i = np.nan, -1

    for i in range(n):
        p = i - order
        if p >= order:
            if is_sh[p]:
                cur_sh, cur_sh_i = highs[p], p
            if is_sl[p]:
                cur_sl, cur_sl_i = lows[p], p
        sh_price[i] = cur_sh
        sh_idx[i] = cur_sh_i
        sl_price[i] = cur_sl
        sl_idx[i] = cur_sl_i

    return (sh_price, sh_idx, sl_price, sl_idx)


def in_session(ts_et: pd.Timestamp, session: str) -> bool:
    if session == "all":
        return True
    hm = ts_et.hour * 60 + ts_et.minute
    if session == "ny_am":
        return (8 * 60 + 30) <= hm <= (12 * 60)
    if session == "ny_all":
        return (8 * 60 + 30) <= hm <= (15 * 60 + 45)
    if session == "ldn_ny":
        return ((2 * 60) <= hm <= (5 * 60)) or ((8 * 60 + 30) <= hm <= (15 * 60 + 45))
    return True


def align_data(nq: pd.DataFrame, es: pd.DataFrame, ym: Optional[pd.DataFrame] = None) -> pd.DataFrame:
    """Inner-join NQ, ES (and optional YM) on exact UTC timestamps."""
    df = nq[["open", "high", "low", "close", "volume"]].rename(
        columns=lambda c: f"nq_{c}"
    ).join(
        es[["open", "high", "low", "close"]].rename(columns=lambda c: f"es_{c}"),
        how="inner",
    )
    if ym is not None:
        df = df.join(
            ym[["open", "high", "low", "close"]].rename(columns=lambda c: f"ym_{c}"),
            how="inner",
        )
    df = df.sort_index()
    df["ts_et"] = df.index.tz_convert("America/New_York")
    return df


def detect_smt_signals(df: pd.DataFrame, params: SMTParams) -> pd.DataFrame:
    """
    Strictly causal SMT Divergence signal detection on aligned NQ/ES(/YM) DataFrame.
    Returns a DataFrame with signal columns attached.
    """
    n = len(df)
    nq_df = df[["nq_open", "nq_high", "nq_low", "nq_close"]].rename(
        columns={"nq_open": "open", "nq_high": "high", "nq_low": "low", "nq_close": "close"}
    )
    es_df = df[["es_open", "es_high", "es_low", "es_close"]].rename(
        columns={"es_open": "open", "es_high": "high", "es_low": "low", "es_close": "close"}
    )

    atr = compute_atr(nq_df, 14).to_numpy()
    ema = (
        nq_df["close"].ewm(span=params.trend_ema, adjust=False).mean().to_numpy()
        if params.trend_ema > 0
        else None
    )

    nq_sh, nq_shi, nq_sl, nq_sli = compute_causal_swings(nq_df, params.swing_order)
    es_sh, es_shi, es_sl, es_sli = compute_causal_swings(es_df, params.swing_order)

    has_ym = "ym_high" in df.columns and params.use_ym_confirm
    if has_ym:
        ym_df = df[["ym_open", "ym_high", "ym_low", "ym_close"]].rename(
            columns={"ym_open": "open", "ym_high": "high", "ym_low": "low", "ym_close": "close"}
        )
        ym_sh, _, ym_sl, _ = compute_causal_swings(ym_df, params.swing_order)
        ym_h = df["ym_high"].to_numpy()
        ym_l = df["ym_low"].to_numpy()
    else:
        ym_sh = ym_sl = ym_h = ym_l = None

    nq_o = df["nq_open"].to_numpy()
    nq_h = df["nq_high"].to_numpy()
    nq_l = df["nq_low"].to_numpy()
    nq_c = df["nq_close"].to_numpy()

    es_h = df["es_high"].to_numpy()
    es_l = df["es_low"].to_numpy()

    ts_et = df["ts_et"]

    # Track recent swing sweeps causally
    # For bar i, did NQ or ES sweep their respective confirmed swing high/low within smt_window bars?
    sig_dir = np.zeros(n, dtype=int)      # +1 = LONG, -1 = SHORT
    sig_type = [""] * n
    sig_nq_ref = np.full(n, np.nan)
    sig_es_ref = np.full(n, np.nan)

    # Track last consumed swing indices to avoid firing repeatedly on the exact same swing level
    last_used_long_key = (-1, -1)
    last_used_short_key = (-1, -1)

    w = params.smt_window
    start_bar = max(30, params.swing_order * 3 + w)

    for i in range(start_bar, n):
        if np.isnan(nq_sh[i]) or np.isnan(es_sh[i]) or np.isnan(nq_sl[i]) or np.isnan(es_sl[i]):
            continue
        if atr[i] < params.min_atr_pts:
            continue
        if not in_session(ts_et.iloc[i], params.session):
            continue

        # Check window [i - w + 1 .. i] for liquidity sweeps against the confirmed swing levels
        # Ensure NQ and ES swings are roughly contemporaneous (within 10 bars of each other)
        lo_win_start = max(0, i - w + 1)

        # --- BULLISH SMT (Low sweeps) ---
        if abs(nq_sli[i] - es_sli[i]) <= max(8, params.swing_order * 3):
            nq_swept_low = np.min(nq_l[lo_win_start : i + 1]) < nq_sl[i]
            es_swept_low = np.min(es_l[lo_win_start : i + 1]) < es_sl[i]

            bull_candidate = None
            if es_swept_low and (not nq_swept_low) and params.smt_mode in ("both", "nq_strong"):
                # ES swept its low, NQ held higher low (NQ relative strength)
                if (not has_ym) or (np.min(ym_l[lo_win_start : i + 1]) < ym_sl[i] or nq_l[i] > nq_sl[i]):
                    bull_candidate = "NQ_STRONG_ES_SWEEP"
            elif nq_swept_low and (not es_swept_low) and params.smt_mode in ("both", "nq_sweep"):
                # NQ swept its low (SSL sweep), ES held higher low
                if (not has_ym) or (np.min(ym_l[lo_win_start : i + 1]) >= ym_sl[i]):
                    bull_candidate = "NQ_SWEEP_ES_HOLD"

            if bull_candidate is not None:
                key = (int(nq_sli[i]), int(es_sli[i]))
                if key != last_used_long_key:
                    # Confirmation check
                    confirmed = False
                    if params.confirm_mode == "immediate":
                        confirmed = True
                    elif params.confirm_mode == "close":
                        # Bullish reversal candle closing above open & above prior low (reclaim)
                        confirmed = (nq_c[i] > nq_o[i]) and (nq_c[i] > nq_sl[i])
                    elif params.confirm_mode == "mss":
                        # Close above highest high of previous 3 bars (micro structure shift)
                        confirmed = (nq_c[i] > np.max(nq_h[i - 3 : i])) and (nq_c[i] > nq_sl[i])

                    # Trend filter
                    if confirmed and ema is not None:
                        confirmed = nq_c[i] > ema[i]

                    if confirmed:
                        sig_dir[i] = 1
                        sig_type[i] = bull_candidate
                        sig_nq_ref[i] = nq_sl[i]
                        sig_es_ref[i] = es_sl[i]
                        last_used_long_key = key
                        continue  # don't fire both long and short on same bar

        # --- BEARISH SMT (High sweeps) ---
        if abs(nq_shi[i] - es_shi[i]) <= max(8, params.swing_order * 3):
            nq_swept_high = np.max(nq_h[lo_win_start : i + 1]) > nq_sh[i]
            es_swept_high = np.max(es_h[lo_win_start : i + 1]) > es_sh[i]

            bear_candidate = None
            if es_swept_high and (not nq_swept_high) and params.smt_mode in ("both", "nq_strong"):
                # ES swept its high, NQ failed to break (NQ relative weakness)
                if (not has_ym) or (np.max(ym_h[lo_win_start : i + 1]) > ym_sh[i] or nq_h[i] < nq_sh[i]):
                    bear_candidate = "NQ_WEAK_ES_SWEEP"
            elif nq_swept_high and (not es_swept_high) and params.smt_mode in ("both", "nq_sweep"):
                # NQ swept its high (BSL sweep), ES held lower high
                if (not has_ym) or (np.max(ym_h[lo_win_start : i + 1]) <= ym_sh[i]):
                    bear_candidate = "NQ_SWEEP_ES_HOLD"

            if bear_candidate is not None:
                key = (int(nq_shi[i]), int(es_shi[i]))
                if key != last_used_short_key:
                    confirmed = False
                    if params.confirm_mode == "immediate":
                        confirmed = True
                    elif params.confirm_mode == "close":
                        confirmed = (nq_c[i] < nq_o[i]) and (nq_c[i] < nq_sh[i])
                    elif params.confirm_mode == "mss":
                        confirmed = (nq_c[i] < np.min(nq_l[i - 3 : i])) and (nq_c[i] < nq_sh[i])

                    if confirmed and ema is not None:
                        confirmed = nq_c[i] < ema[i]

                    if confirmed:
                        sig_dir[i] = -1
                        sig_type[i] = bear_candidate
                        sig_nq_ref[i] = nq_sh[i]
                        sig_es_ref[i] = es_sh[i]
                        last_used_short_key = key

    out = df.copy()
    out["atr"] = atr
    out["nq_sh"] = nq_sh
    out["nq_sl"] = nq_sl
    out["es_sh"] = es_sh
    out["es_sl"] = es_sl
    out["signal"] = sig_dir
    out["smt_type"] = sig_type
    out["nq_ref"] = sig_nq_ref
    out["es_ref"] = sig_es_ref
    return out


def run_backtest(df_sig: pd.DataFrame, params: SMTParams) -> Tuple[List[Trade], Dict]:
    """
    Executes single-position causal backtest.
    - Signal detected at close of bar i -> enters at bar i close (next bar i+1 open for zero-lookahead).
      To be strictly causal and conservative, we enter at bar i+1 OPEN!
    - Checks SL before TP if both touched on same bar (conservative assumption).
    - Deducts realistic commission + slippage (friction_pts) on every trade.
    """
    n = len(df_sig)
    o = df_sig["nq_open"].to_numpy()
    h = df_sig["nq_high"].to_numpy()
    l = df_sig["nq_low"].to_numpy()
    c = df_sig["nq_close"].to_numpy()
    atr = df_sig["atr"].to_numpy()
    sig = df_sig["signal"].to_numpy()
    stype = df_sig["smt_type"].tolist()
    nq_ref = df_sig["nq_ref"].to_numpy()
    es_ref = df_sig["es_ref"].to_numpy()
    idx = df_sig.index

    trades: List[Trade] = []
    i = 0
    last_exit_bar = -999

    while i < n - 2:
        if sig[i] != 0 and (i - last_exit_bar) >= params.cooldown_bars:
            direction = sig[i]
            entry_bar = i + 1
            entry_price = float(o[entry_bar])
            cur_atr = float(atr[i])

            if params.sl_mode == "atr":
                risk_pts = max(params.min_atr_pts * 0.8, cur_atr * params.sl_mult)
            else:
                # Swing extreme over recent smt_window + buffer
                w_start = max(0, i - params.smt_window)
                if direction == 1:
                    swing_ext = float(np.min(l[w_start : i + 1]))
                    risk_pts = (entry_price - swing_ext) + cur_atr * params.sl_mult
                else:
                    swing_ext = float(np.max(h[w_start : i + 1]))
                    risk_pts = (swing_ext - entry_price) + cur_atr * params.sl_mult
                # Sanity clamp risk to avoid tiny or giant stops
                risk_pts = float(np.clip(risk_pts, cur_atr * 0.8, cur_atr * 3.5))

            if risk_pts <= 0:
                i += 1
                continue

            if direction == 1:
                sl_price = entry_price - risk_pts
                tp_price = entry_price + risk_pts * params.rr_ratio
            else:
                sl_price = entry_price + risk_pts
                tp_price = entry_price - risk_pts * params.rr_ratio

            cur_sl = sl_price
            be_moved = False
            exit_bar = min(n - 1, entry_bar + params.max_hold_bars)
            exit_price = float(c[exit_bar])
            exit_reason = "TIME"

            for j in range(entry_bar, min(n, entry_bar + params.max_hold_bars + 1)):
                if direction == 1:
                    # Conservative: check SL first
                    if l[j] <= cur_sl:
                        exit_bar = j
                        exit_price = float(cur_sl)
                        exit_reason = "BE" if be_moved else "SL"
                        break
                    if h[j] >= tp_price:
                        exit_bar = j
                        exit_price = float(tp_price)
                        exit_reason = "TP"
                        break
                    if params.be_trigger_r > 0 and (not be_moved):
                        if h[j] >= entry_price + risk_pts * params.be_trigger_r:
                            cur_sl = entry_price + params.friction_pts
                            be_moved = True
                else:
                    if h[j] >= cur_sl:
                        exit_bar = j
                        exit_price = float(cur_sl)
                        exit_reason = "BE" if be_moved else "SL"
                        break
                    if l[j] <= tp_price:
                        exit_bar = j
                        exit_price = float(tp_price)
                        exit_reason = "TP"
                        break
                    if params.be_trigger_r > 0 and (not be_moved):
                        if l[j] <= entry_price - risk_pts * params.be_trigger_r:
                            cur_sl = entry_price - params.friction_pts
                            be_moved = True

            raw_pts = (exit_price - entry_price) if direction == 1 else (entry_price - exit_price)
            net_pts = raw_pts - params.friction_pts
            r_mult = net_pts / risk_pts

            trades.append(Trade(
                entry_time=idx[entry_bar].tz_convert("America/New_York").strftime("%Y-%m-%d %H:%M ET"),
                exit_time=idx[exit_bar].tz_convert("America/New_York").strftime("%Y-%m-%d %H:%M ET"),
                direction="LONG" if direction == 1 else "SHORT",
                smt_type=stype[i],
                entry_price=round(entry_price, 2),
                stop_loss=round(sl_price, 2),
                take_profit=round(tp_price, 2),
                exit_price=round(exit_price, 2),
                exit_reason=exit_reason,
                pnl_pts=round(net_pts, 2),
                pnl_usd_nq=round(net_pts * params.point_value, 2),
                pnl_usd_mnq=round(net_pts * 2.0, 2),
                r_multiple=round(r_mult, 2),
                hold_bars=int(exit_bar - entry_bar),
                nq_ref_level=round(float(nq_ref[i]), 2),
                es_ref_level=round(float(es_ref[i]), 2),
            ))

            last_exit_bar = exit_bar
            i = exit_bar + 1
        else:
            i += 1

    metrics = summarize_trades(trades, params)
    return trades, metrics


def summarize_trades(trades: List[Trade], params: SMTParams) -> Dict:
    if not trades:
        return {
            "total_trades": 0,
            "win_rate": 0.0,
            "profit_factor": 0.0,
            "total_pts": 0.0,
            "total_usd_nq": 0.0,
            "total_usd_mnq": 0.0,
            "avg_r": 0.0,
            "expectancy_pts": 0.0,
            "max_dd_pts": 0.0,
            "max_dd_usd_nq": 0.0,
            "sharpe": 0.0,
            "calmar": 0.0,
            "avg_win_pts": 0.0,
            "avg_loss_pts": 0.0,
            "long_trades": 0,
            "short_trades": 0,
        }

    pnls = np.array([t.pnl_pts for t in trades], dtype=float)
    rs = np.array([t.r_multiple for t in trades], dtype=float)

    wins = pnls[pnls > 0]
    losses = pnls[pnls <= 0]

    gross_profit = float(wins.sum()) if len(wins) else 0.0
    gross_loss = float(abs(losses.sum())) if len(losses) else 0.0
    pf = (gross_profit / gross_loss) if gross_loss > 0 else (99.0 if gross_profit > 0 else 0.0)

    equity = np.cumsum(pnls)
    peak = np.maximum.accumulate(np.insert(equity, 0, 0.0))[1:]
    dd = peak - equity
    max_dd = float(dd.max()) if len(dd) else 0.0

    std = float(pnls.std(ddof=1)) if len(pnls) > 1 else 0.0
    # Trade-level annualized-ish Sharpe proxy (scaled by sqrt(N))
    sharpe = float((pnls.mean() / std) * np.sqrt(len(pnls))) if std > 1e-9 else 0.0
    total_pts = float(pnls.sum())
    calmar = (total_pts / max_dd) if max_dd > 1e-9 else (total_pts if total_pts > 0 else 0.0)

    return {
        "total_trades": len(trades),
        "win_rate": round(float(len(wins) / len(trades) * 100), 2),
        "profit_factor": round(pf, 2),
        "total_pts": round(total_pts, 2),
        "total_usd_nq": round(total_pts * params.point_value, 2),
        "total_usd_mnq": round(total_pts * 2.0, 2),
        "avg_r": round(float(rs.mean()), 3),
        "expectancy_pts": round(float(pnls.mean()), 2),
        "max_dd_pts": round(max_dd, 2),
        "max_dd_usd_nq": round(max_dd * params.point_value, 2),
        "sharpe": round(sharpe, 2),
        "calmar": round(calmar, 2),
        "avg_win_pts": round(float(wins.mean()), 2) if len(wins) else 0.0,
        "avg_loss_pts": round(float(losses.mean()), 2) if len(losses) else 0.0,
        "long_trades": sum(1 for t in trades if t.direction == "LONG"),
        "short_trades": sum(1 for t in trades if t.direction == "SHORT"),
    }
