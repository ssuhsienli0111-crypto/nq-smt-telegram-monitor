#!/usr/bin/env python3
"""
NQ Futures V3 High-R:R ICT + SMT 15-Second Live Relay Monitor
=============================================================
Walk-Forward OOS Verified High Risk:Reward (3.5R - 4.0R) ICT+SMT 3-Engine System:
  - Engine 1 (15m Flagship): 12H Triad SMT + FVG/Displacement + Tight Wick SL (0.35 ATR) -> TP 3.5R, BE @ 1.5R
  - Engine 2 (1H 2Y Beast) : 24H Triad SMT + ICT iFVG / CISD + Midnight Open PO3 -> TP 3.5R, BE @ 1.5R
  - Engine 3 (5m Sniper)   : 12H Triad SMT + FVG/Displacement -> TP 4.0R, BE @ 1.5R

Real-Time 15-Second Relay Architecture:
  - Polls live NQ=F / ES=F / YM=F quotes & 5m candles every 15 seconds inside each 5-minute
    cloud relay job (refreshes 15m/1h data on bar boundaries to keep API usage whisper-light).
  - Checks active position TP, SL, and +1.5R Breakeven triggers at 15-second tick precision
    (strictly post-entry bars + live ticks, zero pre-entry wick false exits).
  - Detects intra-bar SMT Liquidity Sweeps for immediate PRE-ALERT and immediate INVALIDATION,
    while keeping ENTRY triggers strictly causal on closed candles to match backtest fidelity.
  - Privacy-hardened for Public GitHub Actions (unlimited free 24/5 minutes): reads encrypted
    TELEGRAM_BOT_TOKEN & TELEGRAM_CHAT_IDS from environment secrets; zero personal IDs in repo/logs.
"""

import argparse
import base64
import hashlib
import json
import os
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import requests

from smt_engine import align_data, compute_atr


BASE_DIR = Path(__file__).resolve().parent
STATE_PATH = BASE_DIR / "monitor_state.json"
VAULT_PATH = BASE_DIR / "subscribers.enc"

SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "Mozilla/5.0 (compatible; NQ-SMT-V3-Relay/3.0)"})

STOP_REQUESTED = False


def _handle_sigterm(signum, frame):
    global STOP_REQUESTED
    STOP_REQUESTED = True


signal.signal(signal.SIGTERM, _handle_sigterm)
signal.signal(signal.SIGINT, _handle_sigterm)


def is_cme_nq_open(now_et: pd.Timestamp) -> Tuple[bool, str]:
    """
    CME Globex E-mini Nasdaq-100 (NQ) Trading Hours (America/New_York, DST-aware):
      - Open Sunday 18:00 ET through Friday 17:00 ET
      - Daily maintenance halt Mon-Thu 17:00 - 18:00 ET
    """
    wd = now_et.weekday()  # Mon=0 .. Fri=4, Sat=5, Sun=6
    hr = now_et.hour
    if wd == 5:
        return False, "週末休市 (Saturday)"
    if wd == 6 and hr < 18:
        return False, "週末休市（台北週一早盤開市前）"
    if wd == 4 and hr >= 17:
        return False, "週五收盤休市"
    if wd in (0, 1, 2, 3) and hr == 17:
        return False, "CME 每日結算維護 (17:00–18:00 ET)"
    return True, "OPEN"


def fetch_live_chart(symbol: str, interval: str = "15m", rng: str = "5d", retries: int = 2) -> Tuple[pd.DataFrame, dict]:
    url = (
        f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
        f"?range={rng}&interval={interval}&includePrePost=true"
    )
    last_err = None
    for attempt in range(retries + 1):
        try:
            r = SESSION.get(url, timeout=12)
            r.raise_for_status()
            res = r.json()["chart"]["result"][0]
            ts = res["timestamp"]
            q = res["indicators"]["quote"][0]
            df = pd.DataFrame({
                "timestamp": pd.to_datetime(ts, unit="s", utc=True),
                "open": q["open"],
                "high": q["high"],
                "low": q["low"],
                "close": q["close"],
                "volume": q["volume"],
            }).dropna(subset=["open", "high", "low", "close"])
            df = df.set_index("timestamp").sort_index()
            floor_rule = {"1m": "1min", "5m": "5min", "15m": "15min", "1h": "h"}.get(interval, "5min")
            df.index = df.index.floor(floor_rule)
            df = df[~df.index.duplicated(keep="last")]
            return df, res["meta"]
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(0.8 * (attempt + 1))
    raise RuntimeError(f"Failed fetching {symbol} {interval}: {last_err}")


def classify_killzone(now_et: pd.Timestamp) -> Tuple[str, bool]:
    """Returns (Killzone label in Traditional Chinese, is_prime_killzone)."""
    hm = now_et.hour * 60 + now_et.minute
    if 2 * 60 <= hm < 5 * 60:
        return "🔥 倫敦 Killzone (02:00–05:00 ET)", True
    if 8 * 60 + 30 <= hm < 12 * 60:
        return "🔥 紐約早盤 Killzone (08:30–12:00 ET)", True
    if 13 * 60 + 30 <= hm < 16 * 60:
        return "🔥 紐約尾盤 Killzone (13:30–16:00 ET)", True
    if 12 * 60 <= hm < 13 * 60 + 30:
        return "☕ 紐約午休 (12:00–13:30 ET)", False
    if 5 * 60 <= hm < 8 * 60 + 30:
        return "⏳ 美盤開盤前夕 (05:00–08:30 ET)", False
    if 0 <= hm < 2 * 60:
        return "⏳ 倫敦開盤前夕 (00:00–02:00 ET)", False
    if 20 * 60 <= hm:
        return "🌏 亞洲盤建倉區 (20:00–00:00 ET)", False
    return "🌙 盤後／交接時段 (16:00–20:00 ET)", False


def load_telegram_token() -> str:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    if token:
        return token
    secret_path = BASE_DIR / ".telegram_secret"
    if secret_path.exists():
        return secret_path.read_text().strip()
    return ""


def _load_permanent_chat_ids() -> List[str]:
    chat_ids: List[str] = []
    for env_key in ("TELEGRAM_CHAT_IDS", "TELEGRAM_CHAT_ID"):
        raw = os.environ.get(env_key, "").strip()
        if raw:
            for part in raw.replace("\n", ",").split(","):
                cid = part.strip()
                if cid and cid not in chat_ids:
                    chat_ids.append(cid)
    local_file = BASE_DIR / ".telegram_chat_ids"
    if local_file.exists():
        for part in local_file.read_text().replace("\n", ",").split(","):
            cid = part.strip()
            if cid and cid not in chat_ids:
                chat_ids.append(cid)
    return chat_ids


def _hash_cid(cid: str) -> str:
    return hashlib.sha256(f"nq_smt_sub:{cid}".encode("utf-8")).hexdigest()[:12]


def _get_vault_key() -> Optional[bytes]:
    raw = os.environ.get("SUBSCRIBERS_KEY", "").strip()
    if not raw:
        return None
    try:
        key = base64.b64decode(raw)
        return key if len(key) == 32 else hashlib.sha256(key).digest()
    except Exception:
        return hashlib.sha256(raw.encode("utf-8")).digest()


def load_encrypted_subscribers() -> List[str]:
    """Decrypts subscribers.enc using AES-256-GCM (SUBSCRIBERS_KEY secret)."""
    key = _get_vault_key()
    if not key or not VAULT_PATH.exists():
        return []
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        env = json.loads(VAULT_PATH.read_text())
        nonce = base64.b64decode(env["nonce"])
        ct = base64.b64decode(env["ct"])
        pt = AESGCM(key).decrypt(nonce, ct, b"nq-smt-subscribers-v1")
        data = json.loads(pt.decode("utf-8"))
        return [str(x).strip() for x in data.get("chat_ids", []) if str(x).strip()]
    except Exception:
        return []


def save_encrypted_subscribers(chat_ids: List[str]) -> bool:
    """Encrypts chat_ids with AES-256-GCM and a fresh 96-bit nonce into subscribers.enc."""
    key = _get_vault_key()
    if not key:
        return False
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        nonce = os.urandom(12)
        payload = json.dumps({"chat_ids": list(dict.fromkeys(chat_ids))}, separators=(",", ":")).encode("utf-8")
        ct = AESGCM(key).encrypt(nonce, payload, b"nq-smt-subscribers-v1")
        envelope = {
            "v": 1,
            "alg": "AES-256-GCM",
            "nonce": base64.b64encode(nonce).decode("ascii"),
            "ct": base64.b64encode(ct).decode("ascii"),
        }
        VAULT_PATH.write_text(json.dumps(envelope, indent=2, sort_keys=True) + "\n")
        return True
    except Exception:
        return False


def discover_telegram_subscribers(token: str, st: Optional[dict] = None) -> List[str]:
    """
    Merges permanent secret TELEGRAM_CHAT_IDS + AES-256 encrypted subscribers.enc vault
    + live Telegram getUpdates. Automatically & permanently saves newly joined friends,
    groups, or channels into subscribers.enc (encrypted) with zero plaintext IDs in repo/logs.
    """
    perm_ids = _load_permanent_chat_ids()
    vault_ids = load_encrypted_subscribers()
    initial_set = list(dict.fromkeys(perm_ids + vault_ids))
    chat_ids = list(initial_set)
    newly_joined: Dict[str, str] = {}

    try:
        r = SESSION.get(
            f"https://api.telegram.org/bot{token}/getUpdates",
            params={"allowed_updates": json.dumps(["message", "channel_post", "my_chat_member"])},
            timeout=8,
        )
        r.raise_for_status()
        updates = r.json().get("result", [])
        for upd in updates:
            for key in ("message", "edited_message", "channel_post", "my_chat_member"):
                obj = upd.get(key)
                if obj and obj.get("chat", {}).get("id"):
                    chat = obj["chat"]
                    cid = str(chat["id"])
                    if key == "my_chat_member":
                        status = obj.get("new_chat_member", {}).get("status", "")
                        if status in ("kicked", "left"):
                            if cid in chat_ids and cid not in perm_ids:
                                chat_ids.remove(cid)
                            newly_joined.pop(cid, None)
                            continue
                    if cid not in chat_ids:
                        chat_ids.append(cid)
                        ctype = chat.get("type", "private")
                        name = chat.get("title") or chat.get("first_name") or chat.get("username") or "新訂閱者"
                        label = f"群組/頻道「{name}」" if ctype in ("group", "supergroup", "channel") else str(name)
                        newly_joined[cid] = label
    except Exception:
        pass

    vault_needs_init = (_get_vault_key() is not None) and (not VAULT_PATH.exists()) and bool(chat_ids)
    membership_changed = set(chat_ids) != set(vault_ids) if VAULT_PATH.exists() else False
    if vault_needs_init or membership_changed or bool(newly_joined):
        saved = save_encrypted_subscribers(chat_ids)
        if saved and newly_joined:
            print(f"[Vault] Auto-saved {len(newly_joined)} new subscriber(s) into encrypted vault (total={len(chat_ids)}).")

    if newly_joined:
        seen_hashes = st.setdefault("notified_subscriber_hashes", []) if st is not None else []
        for cid, label in newly_joined.items():
            h = _hash_cid(cid)
            if h not in seen_hashes:
                if st is not None:
                    seen_hashes.append(h)
                _post_tg(
                    token,
                    cid,
                    "<b>✅ 已自動永久加入 NQ ICT+SMT 15秒即時推播！</b>\n"
                    "後續所有 NQ 預警、高盈虧比進場、+1.5R 移保本、失效取消與出場通知都會自動同步推播給您。",
                )
                if perm_ids:
                    _post_tg(
                        token,
                        perm_ids[0],
                        f"<b>🆕 已自動永久加入新訂閱者</b>\n"
                        f"對象：{label}\n"
                        f"🔐 已透過 AES-256 自動加密存檔（目前共 <b>{len(chat_ids)}</b> 個訂閱目標），無須手動設定。",
                    )
    return chat_ids


def _post_tg(token: str, cid: str, text: str, parse_mode: str = "HTML") -> bool:
    try:
        r = SESSION.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": cid, "text": text, "parse_mode": parse_mode, "disable_web_page_preview": True},
            timeout=10,
        )
        r.raise_for_status()
        return True
    except Exception:
        masked = f"***{cid[-3:]}" if len(cid) >= 3 else "***"
        print(f"[Telegram] sendMessage failed for target {masked}", file=sys.stderr)
        return False


def send_telegram_message(text: str, parse_mode: str = "HTML", st: Optional[dict] = None, cached_cids: Optional[List[str]] = None) -> bool:
    token = load_telegram_token()
    if not token:
        print("[Telegram] TELEGRAM_BOT_TOKEN not set.", file=sys.stderr)
        return False
    chat_ids = cached_cids if cached_cids is not None else discover_telegram_subscribers(token, st=st)
    if not chat_ids:
        print("[Telegram] No subscribers configured.", file=sys.stderr)
        return False
    sent_any = False
    for cid in chat_ids:
        if _post_tg(token, cid, text, parse_mode=parse_mode):
            sent_any = True
    return sent_any


def load_monitor_state() -> dict:
    if STATE_PATH.exists():
        try:
            d = json.loads(STATE_PATH.read_text())
            d.setdefault("active_position", None)
            d.setdefault("pending_prealert", None)
            d.setdefault("last_signal_bar", "")
            d.setdefault("last_prealert_bar", "")
            d.setdefault("notified_subscriber_hashes", [])
            return d
        except Exception:
            pass
    return {
        "active_position": None,
        "pending_prealert": None,
        "last_signal_bar": "",
        "last_prealert_bar": "",
        "notified_subscriber_hashes": [],
    }


def save_monitor_state(st: dict) -> bool:
    """Writes monitor_state.json only if content changed. Returns True if written."""
    new_text = json.dumps(st, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    old_text = STATE_PATH.read_text() if STATE_PATH.exists() else ""
    if new_text != old_text:
        STATE_PATH.write_text(new_text)
        return True
    return False


def check_cisd_at(df: pd.DataFrame, idx_pos: int) -> Tuple[bool, bool]:
    """Checks causal ICT CISD (Change in State of Delivery) at bar idx_pos."""
    o = df["nq_open"].to_numpy()
    c = df["nq_close"].to_numpy()
    i = idx_pos if idx_pos >= 0 else len(df) + idx_pos
    if i < 6:
        return False, False
    bull = bear = False
    if c[i] > o[i]:
        j = i - 1
        if c[j] >= o[j] and j > 1 and c[j - 1] < o[j - 1]:
            j -= 1
        if c[j] < o[j]:
            sj = j
            while sj > max(0, i - 6) and c[sj - 1] < o[sj - 1]:
                sj -= 1
            if c[i] > o[sj]:
                bull = True
    if c[i] < o[i]:
        j = i - 1
        if c[j] <= o[j] and j > 1 and c[j - 1] > o[j - 1]:
            j -= 1
        if c[j] > o[j]:
            sj = j
            while sj > max(0, i - 6) and c[sj - 1] > o[sj - 1]:
                sj -= 1
            if c[i] < o[sj]:
                bear = True
    return bull, bear


def check_ifvg_at(df: pd.DataFrame, idx_pos: int, max_age: int = 12) -> Tuple[bool, bool]:
    """Checks causal ICT Inversion FVG (iFVG) triggered on close of bar idx_pos."""
    h = df["nq_high"].to_numpy()
    l = df["nq_low"].to_numpy()
    c = df["nq_close"].to_numpy()
    i = idx_pos if idx_pos >= 0 else len(df) + idx_pos
    if i < 4:
        return False, False
    bull_ifvg = bear_ifvg = False
    start = max(2, i - max_age)
    for k in range(start, i):
        if h[k] < l[k - 2]:
            ub = l[k - 2]
            if c[i] > ub and (np.max(c[k + 1 : i]) <= ub if (i > k + 1) else True):
                bull_ifvg = True
        if l[k] > h[k - 2]:
            lb = h[k - 2]
            if c[i] < lb and (np.min(c[k + 1 : i]) >= lb if (i > k + 1) else True):
                bear_ifvg = True
    return bull_ifvg, bear_ifvg


def compute_session_levels(df15: pd.DataFrame) -> dict:
    df_et = df15.copy()
    df_et.index = df_et.index.tz_convert("America/New_York")
    dates = sorted(set(df_et.index.date))
    today_d = dates[-1]
    prev_d = dates[-2] if len(dates) >= 2 else today_d
    prev_day = df_et[df_et.index.date == prev_d]
    today_bars = df_et[df_et.index.date == today_d]
    asia_mask = ((df_et.index.date == prev_d) & (df_et.index.hour >= 18)) | (
        (df_et.index.date == today_d) & (df_et.index.hour < 2)
    )
    asia = df_et[asia_mask] if asia_mask.any() else today_bars

    midnight_open = float(today_bars["nq_open"].iloc[0]) if len(today_bars) else float(df_et["nq_open"].iloc[-1])
    return {
        "midnight_open": round(midnight_open, 2),
        "asia_high": round(float(asia["nq_high"].max()), 2),
        "asia_low": round(float(asia["nq_low"].min()), 2),
        "pdh": round(float(prev_day["nq_high"].max()), 2),
        "pdl": round(float(prev_day["nq_low"].min()), 2),
    }


def evaluate_engine(
    df: pd.DataFrame,
    nq_price: float,
    engine_name: str,
    lookback: int,
    sweep_win: int,
    min_atr: float,
    sl_mode: str,
    sl_buf_atr: float,
    rr_ratio: float,
    be_r: float,
    min_risk_pts: float,
    require_ym: bool,
    mode: str,
    midnight_open: Optional[float] = None,
    live_nq_hi: Optional[float] = None,
    live_nq_lo: Optional[float] = None,
    live_es_hi: Optional[float] = None,
    live_es_lo: Optional[float] = None,
    live_ym_hi: Optional[float] = None,
    live_ym_lo: Optional[float] = None,
) -> dict:
    nq_df = df[["nq_open", "nq_high", "nq_low", "nq_close"]].rename(
        columns={"nq_open": "open", "nq_high": "high", "nq_low": "low", "nq_close": "close"}
    )
    atr = float(compute_atr(nq_df, 14).iloc[-2])  # strictly closed bar ATR
    ref = df.iloc[-(lookback + sweep_win + 1) : -(sweep_win + 1)]
    win_closed = df.iloc[-(sweep_win + 1) : -1]  # strictly closed bars for causal ENTRY
    closed = df.iloc[-2]
    bar_ts = df.index[-2].tz_convert("America/New_York").strftime("%Y-%m-%d %H:%M ET")
    live_bar_ts = df.index[-1].tz_convert("America/New_York").strftime("%Y-%m-%d %H:%M ET")

    nq_rh, nq_rl = float(ref["nq_high"].max()), float(ref["nq_low"].min())
    es_rh, es_rl = float(ref["es_high"].max()), float(ref["es_low"].min())
    ym_rh, ym_rl = float(ref["ym_high"].max()), float(ref["ym_low"].min())

    # 1) Strictly closed-bar Bidirectional Triad SMT (for zero-repaint ENTRY)
    #    Case A: NQ sweeps liquidity while ES (+ YM) hold
    #    Case B: ES (+ YM) sweep liquidity while NQ holds (institutional relative strength/weakness SMT)
    nq_sw_l = float(win_closed["nq_low"].min()) < nq_rl
    es_sw_l = float(win_closed["es_low"].min()) < es_rl
    ym_sw_l = float(win_closed["ym_low"].min()) < ym_rl

    nq_sw_h = float(win_closed["nq_high"].max()) > nq_rh
    es_sw_h = float(win_closed["es_high"].max()) > es_rh
    ym_sw_h = float(win_closed["ym_high"].max()) > ym_rh

    bull_nq_sweep = nq_sw_l and (not es_sw_l) and ((not ym_sw_l) if require_ym else True)
    bull_es_sweep = es_sw_l and (not nq_sw_l) and (ym_sw_l if require_ym else True)
    bear_nq_sweep = nq_sw_h and (not es_sw_h) and ((not ym_sw_h) if require_ym else True)
    bear_es_sweep = es_sw_h and (not nq_sw_h) and (ym_sw_h if require_ym else True)

    bull_triad_closed = bull_nq_sweep or bull_es_sweep
    bear_triad_closed = bear_nq_sweep or bear_es_sweep

    # 2) Live intra-bar sweep state (for instant 15-second PRE-ALERT & INVALIDATION!)
    ref_live = df.iloc[-(lookback + sweep_win) : -sweep_win]
    win_live = df.iloc[-sweep_win:]
    nq_lrh, nq_lrl = float(ref_live["nq_high"].max()), float(ref_live["nq_low"].min())
    es_lrh, es_lrl = float(ref_live["es_high"].max()), float(ref_live["es_low"].min())
    ym_lrh, ym_lrl = float(ref_live["ym_high"].max()), float(ref_live["ym_low"].min())

    nq_wl_live = min(float(win_live["nq_low"].min()), live_nq_lo if live_nq_lo is not None else nq_price)
    nq_wh_live = max(float(win_live["nq_high"].max()), live_nq_hi if live_nq_hi is not None else nq_price)
    es_wl_live = min(float(win_live["es_low"].min()), live_es_lo) if live_es_lo is not None else float(win_live["es_low"].min())
    es_wh_live = max(float(win_live["es_high"].max()), live_es_hi) if live_es_hi is not None else float(win_live["es_high"].max())
    ym_wl_live = min(float(win_live["ym_low"].min()), live_ym_lo) if live_ym_lo is not None else float(win_live["ym_low"].min())
    ym_wh_live = max(float(win_live["ym_high"].max()), live_ym_hi) if live_ym_hi is not None else float(win_live["ym_high"].max())

    live_nq_sw_l = nq_wl_live < nq_lrl
    live_es_sw_l = es_wl_live < es_lrl
    live_ym_sw_l = ym_wl_live < ym_lrl

    live_nq_sw_h = nq_wh_live > nq_lrh
    live_es_sw_h = es_wh_live > es_lrh
    live_ym_sw_h = ym_wh_live > ym_lrh

    live_bull_nq = live_nq_sw_l and (not live_es_sw_l) and ((not live_ym_sw_l) if require_ym else True)
    live_bull_es = live_es_sw_l and (not live_nq_sw_l) and (live_ym_sw_l if require_ym else True)
    live_bear_nq = live_nq_sw_h and (not live_es_sw_h) and ((not live_ym_sw_h) if require_ym else True)
    live_bear_es = live_es_sw_h and (not live_nq_sw_h) and (live_ym_sw_h if require_ym else True)

    bull_triad_live = live_bull_nq or live_bull_es
    bear_triad_live = live_bear_nq or live_bear_es

    # Confirmation checks on last closed bar (-2)
    h2, l2 = float(df["nq_high"].iloc[-4]), float(df["nq_low"].iloc[-4])
    rng_bar = max(0.25, float(closed["nq_high"] - closed["nq_low"]))
    bull_fvg_disp = (float(closed["nq_low"]) > h2) or ((float(closed["nq_close"] - closed["nq_open"]) / rng_bar) >= 0.55)
    bear_fvg_disp = (float(closed["nq_high"]) < l2) or ((float(closed["nq_open"] - closed["nq_close"]) / rng_bar) >= 0.55)
    bull_cisd, bear_cisd = check_cisd_at(df, -2)
    bull_ifvg, bear_ifvg = check_ifvg_at(df, -2)

    if mode == "fvg_close":
        bull_conf = (float(closed["nq_close"]) > float(closed["nq_open"])) and (float(closed["nq_close"]) > nq_rl) and bull_fvg_disp
        bear_conf = (float(closed["nq_close"]) < float(closed["nq_open"])) and (float(closed["nq_close"]) < nq_rh) and bear_fvg_disp
        conf_label = "FVG/強力位移收盤"
    else:
        bull_conf = (bull_cisd or bull_ifvg) and (midnight_open is None or float(win_closed["nq_low"].min()) < midnight_open)
        bear_conf = (bear_cisd or bear_ifvg) and (midnight_open is None or float(win_closed["nq_high"].max()) > midnight_open)
        conf_label = "ICT iFVG/CISD + PO3" if midnight_open is not None else "ICT iFVG/CISD"

    def calc_risk(direction: int, wick_min: float, wick_max: float) -> Tuple[float, bool]:
        if sl_mode == "wick":
            raw = ((nq_price - wick_min) if direction == 1 else (wick_max - nq_price)) + atr * sl_buf_atr
            if raw > atr * 3.0:
                return float(atr * 3.0), False
            return float(max(min_risk_pts, raw)), True
        return float(max(min_risk_pts, atr * sl_buf_atr)), True

    status = "WATCHING"
    signal_obj = None

    if bull_triad_closed and atr >= min_atr and bull_conf:
        risk, risk_ok = calc_risk(1, float(win_closed["nq_low"].min()), float(win_closed["nq_high"].max()))
        if risk_ok:
            status = "ENTRY_LONG"
            smt_desc = "NQ 掃低且 ES/YM 堅守" if bull_nq_sweep else "ES/YM 掃低且 NQ 強勢不破低"
            signal_obj = {
                "engine": engine_name,
                "direction": "LONG",
                "reason": f"三指數看多 SMT（{smt_desc}），收盤觸發 {conf_label}",
                "entry": round(nq_price, 2),
                "stop_loss": round(nq_price - risk, 2),
                "be_trigger": round(nq_price + risk * be_r, 2),
                "take_profit": round(nq_price + risk * rr_ratio, 2),
                "risk_pts": round(risk, 2),
                "rr_ratio": rr_ratio,
                "be_r": be_r,
                "risk_usd_nq": round(risk * 20, 0),
                "risk_usd_mnq": round(risk * 2, 0),
                "tp_usd_nq": round(risk * rr_ratio * 20, 0),
                "tp_usd_mnq": round(risk * rr_ratio * 2, 0),
            }
    elif bear_triad_closed and atr >= min_atr and bear_conf:
        risk, risk_ok = calc_risk(-1, float(win_closed["nq_low"].min()), float(win_closed["nq_high"].max()))
        if risk_ok:
            status = "ENTRY_SHORT"
            smt_desc = "NQ 掃高且 ES/YM 未過" if bear_nq_sweep else "ES/YM 掃高且 NQ 弱勢不過高"
            signal_obj = {
                "engine": engine_name,
                "direction": "SHORT",
                "reason": f"三指數看空 SMT（{smt_desc}），收盤觸發 {conf_label}",
                "entry": round(nq_price, 2),
                "stop_loss": round(nq_price + risk, 2),
                "be_trigger": round(nq_price - risk * be_r, 2),
                "take_profit": round(nq_price - risk * rr_ratio, 2),
                "risk_pts": round(risk, 2),
                "rr_ratio": rr_ratio,
                "be_r": be_r,
                "risk_usd_nq": round(risk * 20, 0),
                "risk_usd_mnq": round(risk * 2, 0),
                "tp_usd_nq": round(risk * rr_ratio * 20, 0),
                "tp_usd_mnq": round(risk * rr_ratio * 2, 0),
            }
    elif bull_triad_live or bull_triad_closed:
        risk, _ = calc_risk(1, nq_wl_live, nq_wh_live)
        status = "PRE_ALERT_LONG"
        lvl = nq_lrl if bull_triad_live else nq_rl
        smt_desc = f"NQ 掃破低點 {lvl:.2f} 且 ES/YM 堅守" if (live_bull_nq or bull_nq_sweep) else f"ES/YM 破低但 NQ 強勢守住 {lvl:.2f}"
        signal_obj = {
            "engine": engine_name,
            "direction": "WATCH_LONG",
            "reason": f"盤中即時偵測到看多 SMT（{smt_desc}），等待收盤 {conf_label} 進場",
            "trigger_level": round(lvl, 2),
            "est_sl": round(nq_price - risk, 2),
            "est_tp": round(nq_price + risk * rr_ratio, 2),
            "rr_ratio": rr_ratio,
            "prealert_bar": live_bar_ts if bull_triad_live else bar_ts,
        }
    elif bear_triad_live or bear_triad_closed:
        risk, _ = calc_risk(-1, nq_wl_live, nq_wh_live)
        status = "PRE_ALERT_SHORT"
        lvl = nq_lrh if bear_triad_live else nq_rh
        smt_desc = f"NQ 掃破高點 {lvl:.2f} 且 ES/YM 未過" if (live_bear_nq or bear_nq_sweep) else f"ES/YM 破高但 NQ 弱勢受阻 {lvl:.2f}"
        signal_obj = {
            "engine": engine_name,
            "direction": "WATCH_SHORT",
            "reason": f"盤中即時偵測到看空 SMT（{smt_desc}），等待收盤 {conf_label} 進場",
            "trigger_level": round(lvl, 2),
            "est_sl": round(nq_price + risk, 2),
            "est_tp": round(nq_price - risk * rr_ratio, 2),
            "rr_ratio": rr_ratio,
            "prealert_bar": live_bar_ts if bear_triad_live else bar_ts,
        }

    return {
        "engine": engine_name,
        "bar_time": bar_ts,
        "live_bar_time": live_bar_ts,
        "atr_14": round(atr, 2),
        "range_high": round(nq_rh, 2),
        "range_low": round(nq_rl, 2),
        "dist_high": round(nq_rh - nq_price, 2),
        "dist_low": round(nq_price - nq_rl, 2),
        "sweep_state": {
            "nq_swept_high": nq_sw_h or live_nq_sw_h,
            "es_swept_high": es_sw_h or live_es_sw_h,
            "ym_swept_high": ym_sw_h or live_ym_sw_h,
            "nq_swept_low": nq_sw_l or live_nq_sw_l,
            "es_swept_low": es_sw_l or live_es_sw_l,
            "ym_swept_low": ym_sw_l or live_ym_sw_l,
        },
        "status": status,
        "signal": signal_obj,
    }


class LiveMarketFeed:
    """Polls 1m (2d) every 15s and refreshes 5m/15m/1h frames immediately on bar boundaries."""

    def __init__(self):
        self.df5: Optional[pd.DataFrame] = None
        self.df15: Optional[pd.DataFrame] = None
        self.df1h: Optional[pd.DataFrame] = None
        self.last_5m_bucket: Optional[Tuple[int, int]] = None
        self.last_15m_bucket: Optional[Tuple[int, int]] = None
        self.last_1h_bucket: Optional[Tuple[int, int]] = None

    def fetch_snapshot(self, force_all: bool = False) -> Tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, pd.DataFrame, dict]:
        now_utc = datetime.now(timezone.utc)
        b5 = (now_utc.hour, now_utc.minute // 5)
        b15 = (now_utc.hour, now_utc.minute // 15)
        b1h = (now_utc.day, now_utc.hour)

        # Always fetch ultra-fast 1m (2d, ~1500 bars) + live regularMarketPrice (~0.15s total)
        nq1, meta_nq = fetch_live_chart("NQ=F", "1m", "2d")
        es1, _ = fetch_live_chart("ES=F", "1m", "2d")
        ym1, _ = fetch_live_chart("YM=F", "1m", "2d")
        df1 = align_data(nq1, es1, ym1)

        need_5m = force_all or self.df5 is None or (b5 != self.last_5m_bucket and now_utc.second >= 4)
        if need_5m:
            nq5, _ = fetch_live_chart("NQ=F", "5m", "2d")
            es5, _ = fetch_live_chart("ES=F", "5m", "2d")
            ym5, _ = fetch_live_chart("YM=F", "5m", "2d")
            self.df5 = align_data(nq5, es5, ym5)
            self.last_5m_bucket = b5

        need_15m = force_all or self.df15 is None or (b15 != self.last_15m_bucket and now_utc.second >= 4)
        if need_15m:
            nq15, _ = fetch_live_chart("NQ=F", "15m", "5d")
            es15, _ = fetch_live_chart("ES=F", "15m", "5d")
            ym15, _ = fetch_live_chart("YM=F", "15m", "5d")
            self.df15 = align_data(nq15, es15, ym15)
            self.last_15m_bucket = b15

        need_1h = force_all or self.df1h is None or (b1h != self.last_1h_bucket and now_utc.second >= 4)
        if need_1h:
            nq1h, _ = fetch_live_chart("NQ=F", "1h", "30d")
            es1h, _ = fetch_live_chart("ES=F", "1h", "30d")
            ym1h, _ = fetch_live_chart("YM=F", "1h", "30d")
            self.df1h = align_data(nq1h, es1h, ym1h)
            self.last_1h_bucket = b1h

        return df1, self.df5, self.df15, self.df1h, meta_nq


ENGINE_TIMING = {
    "1H 波段 iFVG/CISD+PO3 (3.5R)": {"max_hold_hrs": 36.0, "expire_min": 90.0},
    "15m 旗艦 FVG 極窄停損 (3.5R)": {"max_hold_hrs": 10.0, "expire_min": 30.0},
    "5m 狙擊 FVG (4.0R)": {"max_hold_hrs": 6.0, "expire_min": 20.0},
    "1m 狙擊 iFVG/CISD (4.0R)": {"max_hold_hrs": 1.5, "expire_min": 8.0},
}


def analyze_live_state(
    feed: Optional[LiveMarketFeed] = None,
    price_above: Optional[float] = None,
    price_below: Optional[float] = None,
    force_all: bool = False,
) -> Dict:
    feed = feed or LiveMarketFeed()
    df1, df5, df15, df1h, meta_nq = feed.fetch_snapshot(force_all=force_all)

    now_utc = datetime.now(timezone.utc)
    now_et = pd.Timestamp(now_utc).tz_convert("America/New_York")
    now_tpe = pd.Timestamp(now_utc).tz_convert("Asia/Taipei")
    kz_label, is_prime_kz = classify_killzone(now_et)

    nq_price = float(meta_nq.get("regularMarketPrice") or df1["nq_close"].iloc[-1])
    nq_prev = float(meta_nq.get("previousClose") or meta_nq.get("chartPreviousClose") or nq_price)
    nq_chg = (nq_price - nq_prev) / nq_prev * 100
    sess_levels = compute_session_levels(df15)

    # Live forming 1m extremes for real-time sweep detection
    cur1 = df1.iloc[-1]
    live_nq_hi = max(nq_price, float(cur1["nq_high"]))
    live_nq_lo = min(nq_price, float(cur1["nq_low"]))
    live_es_hi, live_es_lo = float(cur1["es_high"]), float(cur1["es_low"])
    live_ym_hi, live_ym_lo = float(cur1["ym_high"]), float(cur1["ym_low"])

    live_kw = dict(
        live_nq_hi=live_nq_hi, live_nq_lo=live_nq_lo,
        live_es_hi=live_es_hi, live_es_lo=live_es_lo,
        live_ym_hi=live_ym_hi, live_ym_lo=live_ym_lo,
    )

    # All 4 engines synced 1:1 with TradingView Pine Script V2.1 (Auto 1m/5m/15m/1H)
    e_1h = evaluate_engine(
        df1h, nq_price, "1H 波段 iFVG/CISD+PO3 (3.5R)",
        lookback=24, sweep_win=4, min_atr=25.0, sl_mode="wick", sl_buf_atr=0.35,
        rr_ratio=3.5, be_r=1.5, min_risk_pts=30.0, require_ym=True, mode="cisd_or_ifvg",
        midnight_open=sess_levels["midnight_open"], **live_kw,
    )
    e_15m = evaluate_engine(
        df15, nq_price, "15m 旗艦 FVG 極窄停損 (3.5R)",
        lookback=48, sweep_win=3, min_atr=12.0, sl_mode="wick", sl_buf_atr=0.35,
        rr_ratio=3.5, be_r=1.5, min_risk_pts=18.0, require_ym=True, mode="fvg_close",
        **live_kw,
    )
    e_5m = evaluate_engine(
        df5, nq_price, "5m 狙擊 FVG (4.0R)",
        lookback=144, sweep_win=6, min_atr=8.0, sl_mode="atr", sl_buf_atr=1.50,
        rr_ratio=4.0, be_r=1.5, min_risk_pts=12.0, require_ym=True, mode="fvg_close",
        **live_kw,
    )
    e_1m = evaluate_engine(
        df1, nq_price, "1m 狙擊 iFVG/CISD (4.0R)",
        lookback=120, sweep_win=10, min_atr=5.0, sl_mode="wick", sl_buf_atr=0.50,
        rr_ratio=4.0, be_r=1.5, min_risk_pts=8.0, require_ym=True, mode="cisd_or_ifvg",
        midnight_open=None, **live_kw,
    )

    # Priority: higher timeframe ENTRY first (1H > 15m > 5m > 1m), else PRE_ALERT
    engines = [e_1h, e_15m, e_5m, e_1m]
    primary = e_15m
    for eng in engines:
        if eng["status"] in ("ENTRY_LONG", "ENTRY_SHORT"):
            primary = eng
            break
    else:
        for eng in engines:
            if eng["status"] in ("PRE_ALERT_LONG", "PRE_ALERT_SHORT"):
                primary = eng
                break

    price_alerts = []
    if price_above is not None and nq_price >= price_above:
        price_alerts.append(f"NQ 突破高價警戒線 {price_above:.2f}（現價 {nq_price:.2f}）")
    if price_below is not None and nq_price <= price_below:
        price_alerts.append(f"NQ 跌破低價警戒線 {price_below:.2f}（現價 {nq_price:.2f}）")

    # Save recent 1m bars (epoch, high, low) for ultra-precise post-entry TP/SL/BE checking
    recent_1m = [
        {
            "epoch": int(ts.timestamp()),
            "high": float(row["nq_high"]),
            "low": float(row["nq_low"]),
        }
        for ts, row in df1.tail(20).iterrows()
    ]

    return {
        "timestamp_et": now_et.strftime("%Y-%m-%d %H:%M:%S ET"),
        "timestamp_tpe": now_tpe.strftime("%Y-%m-%d %H:%M:%S 台北時間"),
        "timestamp_epoch": int(now_utc.timestamp()),
        "killzone": kz_label,
        "is_prime_kz": is_prime_kz,
        "nq": {"price": round(nq_price, 2), "chg_pct": round(nq_chg, 2)},
        "session_levels": sess_levels,
        "recent_1m": recent_1m,
        "primary": primary,
        "engines": {"1h": e_1h, "15m": e_15m, "5m": e_5m, "1m": e_1m},
        "price_alerts": price_alerts,
    }


def process_and_notify(
    state: Dict,
    st: dict,
    notify: bool = True,
    cached_cids: Optional[List[str]] = None,
) -> List[str]:
    events: List[str] = []
    nq = state["nq"]["price"]
    pri = state["primary"]
    slv = state["session_levels"]
    kz = state["killzone"]

    # 1) Active Position Lifecycle: strictly post-entry 1m bars + live 15-second tick
    pos = st.get("active_position")
    if pos:
        d = pos["direction"]
        cur_sl = pos["stop_loss"]
        be_moved = pos.get("be_moved", False)
        entry_ep = pos["entry_epoch"]
        max_hold_hrs = float(pos.get("max_hold_hrs", 10.0))
        elapsed_sec = state["timestamp_epoch"] - entry_ep
        elapsed_hrs = elapsed_sec / 3600.0

        # Strictly only inspect ticks/1m-bars AFTER entry_epoch (zero pre-entry wick false exits!)
        hi = nq
        lo = nq
        for b in state.get("recent_1m", []):
            if b["epoch"] >= entry_ep:
                hi = max(hi, b["high"])
                lo = min(lo, b["low"])

        exit_reason = None
        exit_price = nq

        if elapsed_sec >= 5:
            if d == "LONG":
                if lo <= cur_sl:
                    exit_reason = "BE 保本出場 🛡" if be_moved else "SL 停損出場 🛑"
                    exit_price = cur_sl
                elif hi >= pos["take_profit"]:
                    exit_reason = f"TP 止盈達標 🎯 ({pos.get('rr_ratio', 3.5)}R)"
                    exit_price = pos["take_profit"]
                elif (not be_moved) and pos.get("be_trigger") and hi >= pos["be_trigger"]:
                    pos["stop_loss"] = round(pos["entry"] + 0.75, 2)
                    pos["be_moved"] = True
                    msg = (
                        f"<b>🛡 NQ 移動保本通知｜已達 +{pos.get('be_r', 1.5)}R！</b>\n"
                        f"⏰ {state['timestamp_tpe']}｜{kz}\n"
                        f"📊 引擎：{pos.get('engine', 'ICT SMT V3.1')}\n"
                        f"━━━━━━━━━━━━━━\n"
                        f"📌 方向：<b>做多 LONG</b>（進場 <code>{pos['entry']:.2f}</code>）\n"
                        f"📈 NQ 現價：<code>{nq:.2f}</code>\n"
                        f"🔒 <b>請將停損上移至保本價</b>：<code>{pos['stop_loss']:.2f}</code>\n"
                        f"🎯 續抱大目標 TP：<code>{pos['take_profit']:.2f}</code>（{pos.get('rr_ratio', 3.5)}R）"
                    )
                    if notify:
                        send_telegram_message(msg, st=st, cached_cids=cached_cids)
                    events.append("BE_MOVED:LONG")
                elif elapsed_hrs >= max_hold_hrs:
                    exit_reason, exit_price = "TIME 時間出場 ⏱", nq
            else:
                if hi >= cur_sl:
                    exit_reason = "BE 保本出場 🛡" if be_moved else "SL 停損出場 🛑"
                    exit_price = cur_sl
                elif lo <= pos["take_profit"]:
                    exit_reason = f"TP 止盈達標 🎯 ({pos.get('rr_ratio', 3.5)}R)"
                    exit_price = pos["take_profit"]
                elif (not be_moved) and pos.get("be_trigger") and lo <= pos["be_trigger"]:
                    pos["stop_loss"] = round(pos["entry"] - 0.75, 2)
                    pos["be_moved"] = True
                    msg = (
                        f"<b>🛡 NQ 移動保本通知｜已達 +{pos.get('be_r', 1.5)}R！</b>\n"
                        f"⏰ {state['timestamp_tpe']}｜{kz}\n"
                        f"📊 引擎：{pos.get('engine', 'ICT SMT V3.1')}\n"
                        f"━━━━━━━━━━━━━━\n"
                        f"📌 方向：<b>做空 SHORT</b>（進場 <code>{pos['entry']:.2f}</code>）\n"
                        f"📉 NQ 現價：<code>{nq:.2f}</code>\n"
                        f"🔒 <b>請將停損下移至保本價</b>：<code>{pos['stop_loss']:.2f}</code>\n"
                        f"🎯 續抱大目標 TP：<code>{pos['take_profit']:.2f}</code>（{pos.get('rr_ratio', 3.5)}R）"
                    )
                    if notify:
                        send_telegram_message(msg, st=st, cached_cids=cached_cids)
                    events.append("BE_MOVED:SHORT")
                elif elapsed_hrs >= max_hold_hrs:
                    exit_reason, exit_price = "TIME 時間出場 ⏱", nq

        if exit_reason:
            pnl_pts = ((exit_price - pos["entry"]) if d == "LONG" else (pos["entry"] - exit_price)) - 0.75
            icon = "✅" if pnl_pts > 0 else ("🛡" if abs(pnl_pts) < 2 else "🛑")
            dur_str = f"{elapsed_sec/60.0:.0f} 分鐘" if elapsed_hrs < 1.0 else f"{elapsed_hrs:.1f} 小時"
            msg = (
                f"<b>{icon} NQ 出場通知｜{exit_reason}</b>\n"
                f"⏰ {state['timestamp_tpe']}｜{kz}\n"
                f"━━━━━━━━━━━━━━\n"
                f"📊 引擎：{pos.get('engine', 'ICT SMT V3.1')}\n"
                f"📌 方向：<b>{'做多 LONG' if d == 'LONG' else '做空 SHORT'}</b>\n"
                f"🔹 進場價：<code>{pos['entry']:.2f}</code> → 🔸 出場價：<code>{exit_price:.2f}</code>\n"
                f"💵 淨損益：<b>{pnl_pts:+.2f} 點</b>\n"
                f"   • 1口 NQ ：<b>${pnl_pts*20:+,.0f}</b>\n"
                f"   • 1口 MNQ：<b>${pnl_pts*2:+,.0f}</b>\n"
                f"⏱ 持倉時間：{dur_str}"
            )
            if notify:
                send_telegram_message(msg, st=st, cached_cids=cached_cids)
            events.append(f"EXIT:{exit_reason}:{pnl_pts:+.1f}pts")
            st["active_position"] = None

    # 2) New High-R:R Entry Signal (causal closed-bar confirmed across 1H / 15m / 5m / 1m)
    if st.get("active_position") is None and pri["status"] in ("ENTRY_LONG", "ENTRY_SHORT"):
        bar_key = f"{pri['engine']}|{pri['bar_time']}|{pri['status']}"
        if st.get("last_signal_bar") != bar_key:
            sig = pri["signal"]
            timing = ENGINE_TIMING.get(sig["engine"], {"max_hold_hrs": 10.0, "expire_min": 30.0})
            is_long = sig["direction"] == "LONG"
            icon = "🟢" if is_long else "🔴"
            dir_zh = "做多 LONG" if is_long else "做空 SHORT"
            kz_note = "（⭐⭐⭐ A+ 黃金時段｜高盈虧比共振）" if state["is_prime_kz"] else "（⚠️ B 級非高峰時段｜建議減半倉位）"
            msg = (
                f"<b>{icon} NQ 高盈虧比進場｜{dir_zh}（{sig['rr_ratio']}R）</b>\n"
                f"⏰ {state['timestamp_tpe']}\n"
                f"🕒 時段：{kz}\n"
                f"🏅 等級：{kz_note}\n"
                f"📊 引擎：<b>{sig['engine']}</b>\n"
                f"━━━━━━━━━━━━━━\n"
                f"📌 建議進場：<code>{sig['entry']:.2f}</code>\n"
                f"🛑 極窄停損：<code>{sig['stop_loss']:.2f}</code>（-{sig['risk_pts']:.1f} 點）\n"
                f"🛡 保本觸發：<code>{sig['be_trigger']:.2f}</code>（達 +{sig['be_r']}R 移保本）\n"
                f"🎯 高盈虧TP：<code>{sig['take_profit']:.2f}</code>（+{sig['risk_pts']*sig['rr_ratio']:.1f} 點｜<b>{sig['rr_ratio']}R</b>）\n"
                f"━━━━━━━━━━━━━━\n"
                f"💰 1口 NQ ：風險 -${sig['risk_usd_nq']:,.0f} / 目標 <b>+${sig['tp_usd_nq']:,.0f}</b>\n"
                f"💰 1口 MNQ：風險 -${sig['risk_usd_mnq']:,.0f} / 目標 <b>+${sig['tp_usd_mnq']:,.0f}</b>\n"
                f"📌 觸發依據：{sig['reason']}\n"
                f"📐 關鍵位：午夜開盤 <code>{slv['midnight_open']}</code>｜亞盤 <code>{slv['asia_low']}~{slv['asia_high']}</code>"
            )
            if notify:
                send_telegram_message(msg, st=st, cached_cids=cached_cids)
            st["active_position"] = {
                "engine": sig["engine"],
                "direction": sig["direction"],
                "entry": sig["entry"],
                "stop_loss": sig["stop_loss"],
                "be_trigger": sig["be_trigger"],
                "take_profit": sig["take_profit"],
                "rr_ratio": sig["rr_ratio"],
                "be_r": sig["be_r"],
                "max_hold_hrs": timing["max_hold_hrs"],
                "be_moved": False,
                "entry_time": state["timestamp_tpe"],
                "entry_epoch": state["timestamp_epoch"],
            }
            st["pending_prealert"] = None
            st["last_signal_bar"] = bar_key
            events.append(f"ENTRY:{sig['engine']}:{sig['direction']}@{sig['entry']}:{sig['rr_ratio']}R")

    # 3) Instant Intra-Bar or Closed-Bar Pre-Alert (with polite 10m anti-spam cooldown for 1m)
    elif st.get("active_position") is None and st.get("pending_prealert") is None and pri["status"] in ("PRE_ALERT_LONG", "PRE_ALERT_SHORT"):
        sig = pri["signal"]
        pre_bar = sig.get("prealert_bar", pri["bar_time"])
        pre_key = f"{pri['engine']}|{pre_bar}|{pri['status']}"
        is_1m = sig["engine"].startswith("1m ")
        last_1m_ep = int(st.get("last_1m_prealert_epoch", 0))
        cooldown_ok = (not is_1m) or ((state["timestamp_epoch"] - last_1m_ep) >= 600)
        if st.get("last_prealert_bar") != pre_key and cooldown_ok:
            timing = ENGINE_TIMING.get(sig["engine"], {"max_hold_hrs": 10.0, "expire_min": 30.0})
            dir_zh = "準備做多" if "LONG" in sig["direction"] else "準備做空"
            kz_tag = "⭐⭐⭐ A+ 黃金時段" if state["is_prime_kz"] else "⚠️ B 級非高峰時段"
            msg = (
                f"<b>🟡 NQ SMT 15秒即時預警｜{dir_zh}（目標 {sig['rr_ratio']}R）</b>\n"
                f"⏰ {state['timestamp_tpe']}\n"
                f"🕒 時段：{kz}｜{kz_tag}\n"
                f"📊 引擎：<b>{sig['engine']}</b>\n"
                f"━━━━━━━━━━━━━━\n"
                f"📈 NQ 現價：<code>{nq:.2f}</code>\n"
                f"🛑 預估停損：<code>{sig['est_sl']:.2f}</code>｜🎯 預估目標：<code>{sig['est_tp']:.2f}</code>\n"
                f"📌 狀態：{sig['reason']}"
            )
            if notify:
                send_telegram_message(msg, st=st, cached_cids=cached_cids)
            st["pending_prealert"] = {
                "engine": sig["engine"],
                "direction": "LONG" if "LONG" in sig["direction"] else "SHORT",
                "ref_level": sig["trigger_level"],
                "expire_min": timing["expire_min"],
                "created_epoch": state["timestamp_epoch"],
                "created_time": state["timestamp_tpe"],
            }
            st["last_prealert_bar"] = pre_key
            if is_1m:
                st["last_1m_prealert_epoch"] = state["timestamp_epoch"]
            events.append(f"PRE_ALERT:{sig['engine']}:{sig['direction']}")

    # 4) Instant Setup Invalidation (Cancel Entry within 15 seconds if divergence breaks!)
    elif st.get("pending_prealert") is not None:
        pa = st["pending_prealert"]
        eng_map = {v["engine"]: v for v in state["engines"].values()}
        src_eng = eng_map.get(pa["engine"], pri)
        sw_st = src_eng["sweep_state"]
        elapsed_min = (state["timestamp_epoch"] - pa["created_epoch"]) / 60.0
        exp_min = float(pa.get("expire_min", 30.0))
        invalid_reason = None
        if pa["direction"] == "LONG":
            if sw_st["nq_swept_low"] and (sw_st["es_swept_low"] or sw_st["ym_swept_low"]):
                invalid_reason = "NQ 與 ES/YM 盤中同步破低，SMT 背離破功（轉為真下破，不接刀）"
            elif src_eng["status"] == "WATCHING":
                invalid_reason = "K 棒收盤未能出現 FVG / iFVG / CISD 有效反轉，本次機會作廢"
            elif elapsed_min >= exp_min:
                invalid_reason = f"超過 {exp_min:.0f} 分鐘未出現高盈虧比確認訊號，預警逾時取消"
        else:
            if sw_st["nq_swept_high"] and (sw_st["es_swept_high"] or sw_st["ym_swept_high"]):
                invalid_reason = "NQ 與 ES/YM 盤中同步破高，SMT 背離破功（轉為真上破，不逆勢空）"
            elif src_eng["status"] == "WATCHING":
                invalid_reason = "K 棒收盤未能出現 FVG / iFVG / CISD 有效反轉，本次機會作廢"
            elif elapsed_min >= exp_min:
                invalid_reason = f"超過 {exp_min:.0f} 分鐘未出現高盈虧比確認訊號，預警逾時取消"

        if invalid_reason:
            dir_zh = "做多" if pa["direction"] == "LONG" else "做空"
            msg = (
                f"<b>⚪ NQ 訊號失效｜取消{dir_zh}（不進場）</b>\n"
                f"⏰ {state['timestamp_tpe']}｜{kz}\n"
                f"━━━━━━━━━━━━━━\n"
                f"📈 NQ 現價：<code>{nq:.2f}</code>\n"
                f"📌 原預警：{pa['engine']}（{dir_zh}參考位 <code>{pa['ref_level']:.2f}</code>）\n"
                f"❌ 失效原因：{invalid_reason}\n"
                f"🛡 操作建議：空手觀望，保留子彈等下一筆 3.5R+ 機會"
            )
            if notify:
                send_telegram_message(msg, st=st, cached_cids=cached_cids)
            st["pending_prealert"] = None
            events.append(f"INVALIDATED:{pa['direction']}")

    if state["price_alerts"]:
        msg = f"<b>🔔 NQ 價格警戒線觸發（現價 {nq:.2f}）</b>\n⏰ {state['timestamp_tpe']}\n" + "\n".join(state["price_alerts"])
        if notify:
            send_telegram_message(msg, st=st, cached_cids=cached_cids)
        events.append("PRICE_ALERT")

    return events


def run_relay_loop(
    duration_sec: int = 270,
    interval_sec: int = 15,
    notify: bool = True,
    above: Optional[float] = None,
    below: Optional[float] = None,
    force_closed: bool = False,
) -> int:
    now_et = pd.Timestamp.now(tz="America/New_York")
    market_open, market_note = is_cme_nq_open(now_et)
    if not market_open and not force_closed:
        print(f"[Relay] CME NQ closed ({market_note}) at {now_et.strftime('%Y-%m-%d %H:%M ET')}. Exiting cleanly.")
        return 0

    st = load_monitor_state()
    token = load_telegram_token()
    cached_cids = discover_telegram_subscribers(token, st=st) if (notify and token) else []
    feed = LiveMarketFeed()

    start_mono = time.monotonic()
    tick = 0
    total_events: List[str] = []

    print(f"[Relay] Starting 15s live 4-engine relay (1m/5m/15m/1H) for {duration_sec}s (interval={interval_sec}s, subscribers={len(cached_cids)})")
    while not STOP_REQUESTED:
        tick_start = time.monotonic()
        elapsed = tick_start - start_mono
        if tick > 0 and elapsed >= duration_sec:
            break

        # Refresh Telegram subscriber list every ~30s to auto-enroll new friends/groups promptly
        if notify and token and tick > 0 and tick % 2 == 0:
            cached_cids = discover_telegram_subscribers(token, st=st)

        try:
            state = analyze_live_state(feed=feed, price_above=above, price_below=below, force_all=(tick == 0))
            events = process_and_notify(state, st=st, notify=notify, cached_cids=cached_cids)
            if events:
                total_events.extend(events)
                save_monitor_state(st)
                print(
                    f"[Tick {tick:02d}] {state['timestamp_et']} | NQ={state['nq']['price']:.2f} | "
                    f"Primary={state['primary']['status']} | EVENTS={events}"
                )
            elif tick == 0 or tick % 4 == 0:
                print(
                    f"[Tick {tick:02d}] {state['timestamp_et']} | NQ={state['nq']['price']:.2f} | "
                    f"{state['killzone']} | Primary={state['primary']['engine']} ({state['primary']['status']})"
                )
        except Exception as e:
            print(f"[Tick {tick:02d}] Transient error (will retry next tick): {e}", file=sys.stderr)

        tick += 1
        remaining = duration_sec - (time.monotonic() - start_mono)
        if remaining <= 2 or STOP_REQUESTED:
            break
        sleep_for = max(1.0, min(interval_sec - (time.monotonic() - tick_start), remaining))
        time.sleep(sleep_for)

    changed = save_monitor_state(st)
    print(f"[Relay] Completed {tick} ticks in {time.monotonic() - start_mono:.1f}s | Events={total_events} | StateSaved={changed}")
    return 0


def send_telegram_test() -> int:
    st = load_monitor_state()
    state = analyze_live_state(force_all=True)
    slv = state["session_levels"]
    e15 = state["engines"]["15m"]
    e1m = state["engines"]["1m"]
    msg = (
        f"<b>⚡ NQ SMT V3.1｜已與 TradingView 四週期完全同步！</b>\n"
        f"⏰ {state['timestamp_tpe']}\n"
        f"🕒 當前時段：{state['killzone']}\n"
        f"━━━━━━━━━━━━━━\n"
        f"📈 NQ=F 現價：<code>{state['nq']['price']:.2f}</code> ({state['nq']['chg_pct']:+.2f}%)\n"
        f"📐 12H 流動性區間：<code>{e15['range_low']} ~ {e15['range_high']}</code>\n"
        f"⚡ 2H 短線流動性(1m)：<code>{e1m['range_low']} ~ {e1m['range_high']}</code>\n"
        f"🕛 午夜開盤 (PO3)：<code>{slv['midnight_open']}</code>\n"
        f"📊 前日高低 (PDL/PDH)：<code>{slv['pdl']} ~ {slv['pdh']}</code>\n"
        f"━━━━━━━━━━━━━━\n"
        f"🔥 <b>Telegram 已同步啟用全部 4 套高盈虧比引擎（每 15 秒即時推播）</b>：\n"
        f"• <b>1m 狙擊手</b>：2H 雙向SMT + iFVG/CISD + 影線停損（<b>4.0R + 1.5R保本</b>）\n"
        f"• <b>5m 狙擊手</b>：12H 雙向SMT + FVG（<b>4.0R + 1.5R保本</b>）\n"
        f"• <b>15m 旗艦</b>：12H 雙向SMT + FVG 極窄影線停損（<b>3.5R + 1.5R保本</b>）\n"
        f"• <b>1H 波段王</b>：24H 雙向SMT + iFVG/CISD + PO3（<b>3.5R + 1.5R保本</b>）\n"
        f"🔍 目前狀態：<b>{state['primary']['engine']} → {state['primary']['status']}</b>"
    )
    ok = send_telegram_message(msg, st=st)
    save_monitor_state(st)
    print("V3.1 4-engine (1m/5m/15m/1H) live brief sent!" if ok else "Telegram send failed")
    return 0 if ok else 1


def main():
    parser = argparse.ArgumentParser(description="NQ Futures V3 15-Second Live Relay ICT+SMT Monitor")
    parser.add_argument("--once", action="store_true", help="Run a single scan")
    parser.add_argument("--relay", action="store_true", help="Run continuous 15-second relay loop")
    parser.add_argument("--duration", type=int, default=270, help="Relay loop duration in seconds (default 270)")
    parser.add_argument("--interval", type=int, default=15, help="Polling interval in seconds (default 15)")
    parser.add_argument("--force", action="store_true", help="Run relay even during CME closed hours")
    parser.add_argument("--notify", action="store_true", help="Send Telegram notifications")
    parser.add_argument("--test-telegram", action="store_true", help="Send V3 status brief to Telegram")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--above", type=float, default=None)
    parser.add_argument("--below", type=float, default=None)
    args = parser.parse_args()

    if args.test_telegram:
        sys.exit(send_telegram_test())

    if args.relay:
        sys.exit(
            run_relay_loop(
                duration_sec=args.duration,
                interval_sec=args.interval,
                notify=args.notify,
                above=args.above,
                below=args.below,
                force_closed=args.force,
            )
        )

    st = load_monitor_state()
    state = analyze_live_state(price_above=args.above, price_below=args.below, force_all=True)
    events = process_and_notify(state, st=st, notify=args.notify)
    save_monitor_state(st)
    if args.json:
        state["events"] = events
        print(json.dumps(state, indent=2, ensure_ascii=False))
    else:
        print(
            f"NQ={state['nq']['price']} | {state['killzone']} | "
            f"Primary={state['primary']['engine']} ({state['primary']['status']}) | Events={events}"
        )


if __name__ == "__main__":
    main()
