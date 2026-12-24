import json
import math
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import ccxt
import pandas as pd
import requests

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")

BITUNIX_KLINE_URL = "https://fapi.bitunix.com/api/v1/futures/market/kline"
WATCHLIST_PATH = os.getenv("WATCHLIST_PATH", "custom_watchlist.json")
DAILY_SIGNALS_PATH = os.getenv("DAILY_SIGNALS_PATH", "daily_signals.json")
ACTIVE_TRADES_PATH = os.getenv("ACTIVE_TRADES_PATH", "active_trades.json")

MAX_DAILY_SIGNALS = 30
SIGNALS_PER_SHIFT = 10
NEAR_EXTREME_PCT = 2.0
PUMP_DUMP_THRESHOLD_PCT = 5.0
REQUEST_SLEEP_SEC = 0.15

# نمادهای دارای سابقه اسپایک تک‌کندلی افراطی (هشدار اسلیپیج / شدو برگشتی)
EXTREME_SPIKE_SYMBOLS = {"GTC/USDT", "RARE/USDT", "PORTAL/USDT", "ACE/USDT"}

MOVE_PROFILES = {
    "ULTRA_FAST": {
        "fa_speed": "سیگنال فوق سریع",
        "speed_grade": "GRADE S+ (ULTRA)",
        "en_tag": "ULTRA-FAST (≤ 30m)",
        "timeframe": "5m",
        "window_label": "حداکثر ۳۰ دقیقه (≤ 30 Min)",
        "sl_pct": 0.025,
        "tp1_pct": 0.055,
        "tp2_pct": 0.085,
        "tp3_pct": 0.130,
        "trail_tp1_pct": 0.015,
        "trail_tp2_pct": 0.050,
        "callback_pct": 1.8,
        "max_tp1_mins": 30,
    },
    "FAST": {
        "fa_speed": "سیگنال سریع",
        "speed_grade": "GRADE A (FAST)",
        "en_tag": "FAST (≤ 2h)",
        "timeframe": "15m",
        "window_label": "حداکثر ۲ ساعت (≤ 2h)",
        "sl_pct": 0.035,
        "tp1_pct": 0.075,
        "tp2_pct": 0.120,
        "tp3_pct": 0.180,
        "trail_tp1_pct": 0.025,
        "trail_tp2_pct": 0.070,
        "callback_pct": 2.5,
        "max_tp1_mins": 120,
    },
}


def to_bitunix_symbol(symbol: str) -> str:
    return symbol.replace("/", "").replace("_", "").upper().strip()


def normalize_watchlist_symbol(item: Any) -> Optional[str]:
    if isinstance(item, str):
        s = item.strip().upper()
        if not s:
            return None
        if "/" not in s and s.endswith("USDT"):
            return f"{s[:-4]}/USDT"
        return s
    if isinstance(item, dict):
        for key in ("symbol", "pair", "ticker"):
            if item.get(key):
                return normalize_watchlist_symbol(item[key])
    return None


def load_watchlist(path: str = WATCHLIST_PATH) -> List[str]:
    if not os.path.exists(path):
        return ["BTC/USDT", "ETH/USDT", "SOL/USDT", "ARB/USDT", "TIA/USDT"]
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return []

    source = raw.get("symbols") if isinstance(raw, dict) else raw
    if not isinstance(source, list):
        return []

    symbols: List[str] = []
    seen = set()
    for item in source:
        sym = normalize_watchlist_symbol(item)
        if sym and sym not in seen:
            seen.add(sym)
            symbols.append(sym)
    return symbols


def fetch_klines(symbol: str, interval: str = "1d", limit: int = 20) -> pd.DataFrame:
    api_sym = to_bitunix_symbol(symbol)
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    params = {
        "symbol": api_sym,
        "interval": interval,
        "limit": limit,
        "endTime": now_ms,
    }
    try:
        resp = requests.get(BITUNIX_KLINE_URL, params=params, timeout=12)
        resp.raise_for_status()
        payload = resp.json()
    except Exception:
        return pd.DataFrame()

    if not isinstance(payload, dict) or payload.get("code") != 0:
        return pd.DataFrame()

    rows = payload.get("data") or []
    if not rows:
        return pd.DataFrame()

    parsed = []
    for r in rows:
        try:
            parsed.append(
                {
                    "ts": int(r["time"]),
                    "open": float(r["open"]),
                    "high": float(r["high"]),
                    "low": float(r["low"]),
                    "close": float(r["close"]),
                    "volume": float(r.get("baseVol") or r.get("quoteVol") or 0.0),
                }
            )
        except (KeyError, TypeError, ValueError):
            continue

    if not parsed:
        return pd.DataFrame()

    df = (
        pd.DataFrame(parsed)
        .drop_duplicates(subset=["ts"])
        .sort_values("ts")
        .reset_index(drop=True)
    )
    return df


def fetch_7d_extremes_report(symbol: str, days: int = 7) -> Optional[Dict[str, Any]]:
    df = fetch_klines(symbol, interval="1d", limit=max(days + 5, 15))
    if df.empty:
        return None

    cutoff_ms = int((datetime.now(timezone.utc) - timedelta(days=days + 1)).timestamp() * 1000)
    df_7d = df[df["ts"] >= cutoff_ms].tail(days).reset_index(drop=True)
    if df_7d.empty:
        df_7d = df.tail(days).reset_index(drop=True)

    high_7d = float(df_7d["high"].max())
    low_7d = float(df_7d["low"].min())
    cur_price = float(df_7d["close"].iloc[-1])

    dist_to_low_pct = ((cur_price - low_7d) / low_7d * 100.0) if low_7d > 0 else 0.0
    dist_to_high_pct = ((high_7d - cur_price) / high_7d * 100.0) if high_7d > 0 else 0.0

    if dist_to_low_pct <= NEAR_EXTREME_PCT:
        range_status = "NEAR_7D_LOW"
    elif dist_to_high_pct <= NEAR_EXTREME_PCT:
        range_status = "NEAR_7D_HIGH"
    else:
        range_status = "MID_RANGE"

    daily_history = []
    for _, row in df_7d.iterrows():
        day_str = datetime.fromtimestamp(int(row["ts"]) / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        open_p = float(row["open"])
        close_p = float(row["close"])
        chg_pct = ((close_p - open_p) / open_p * 100.0) if open_p > 0 else 0.0
        daily_history.append(
            {
                "date": day_str,
                "open": open_p,
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": close_p,
                "chg_pct": chg_pct,
            }
        )

    return {
        "symbol": symbol,
        "current_price": cur_price,
        "high_7d": high_7d,
        "low_7d": low_7d,
        "dist_to_low_pct": dist_to_low_pct,
        "dist_to_high_pct": dist_to_high_pct,
        "range_status": range_status,
        "daily_history": daily_history,
    }


def detect_pump_dump_signal(symbol: str, profile_key: str = "ULTRA_FAST") -> Optional[Dict[str, Any]]:
    profile = MOVE_PROFILES[profile_key]
    df = fetch_klines(symbol, interval=profile["timeframe"], limit=30)
    if len(df) < 16:
        return None

    recent_15 = df.iloc[-16:-1]
    last_candle = df.iloc[-1]

    high_15 = float(recent_15["high"].max())
    low_15 = float(recent_15["low"].min())
    vol_avg_15 = float(recent_15["volume"].mean())

    cur_price = float(last_candle["close"])
    open_price = float(last_candle["open"])
    cur_vol = float(last_candle["volume"])

    move_pct = ((cur_price - open_price) / open_price * 100.0) if open_price > 0 else 0.0
    vol_ratio = (cur_vol / vol_avg_15) if vol_avg_15 > 0 else 0.0

    side = None
    signal_type = None
    if cur_price > high_15 and move_pct >= PUMP_DUMP_THRESHOLD_PCT and vol_ratio >= 1.5:
        side = "LONG"
        signal_type = "PUMP"
    elif cur_price < low_15 and move_pct <= -PUMP_DUMP_THRESHOLD_PCT and vol_ratio >= 1.5:
        side = "SHORT"
        signal_type = "DUMP"

    if not side:
        return None

    sl_pct = profile["sl_pct"]
    if side == "LONG":
        sl_price = cur_price * (1.0 - sl_pct)
        tp1_price = cur_price * (1.0 + profile["tp1_pct"])
        tp2_price = cur_price * (1.0 + profile["tp2_pct"])
        tp3_price = cur_price * (1.0 + profile["tp3_pct"])
    else:
        sl_price = cur_price * (1.0 + sl_pct)
        tp1_price = cur_price * (1.0 - profile["tp1_pct"])
        tp2_price = cur_price * (1.0 - profile["tp2_pct"])
        tp3_price = cur_price * (1.0 - profile["tp3_pct"])

    return {
        "symbol": symbol,
        "profile": profile_key,
        "signal_type": signal_type,
        "side": side,
        "entry": cur_price,
        "sl": sl_price,
        "tp1": tp1_price,
        "tp2": tp2_price,
        "tp3": tp3_price,
        "move_pct": move_pct,
        "vol_ratio": vol_ratio,
        "extreme_spike_warning": symbol in EXTREME_SPIKE_SYMBOLS,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


def format_7d_block(report: Optional[Dict[str, Any]]) -> str:
    if not report:
        return "📊 بازه ۷ روزه: داده در دسترس نیست."

    lines = [
        f"📊 وضعیت ۷ روزه ({report['range_status']}): "
        f"فعلی={report['current_price']:.6g} | "
        f"کف={report['low_7d']:.6g} (+{report['dist_to_low_pct']:.2f}%) | "
        f"سقف={report['high_7d']:.6g} (-{report['dist_to_high_pct']:.2f}%)"
    ]
    for d in report["daily_history"]:
        lines.append(
            f"• {d['date']}: L={d['low']:.6g} / H={d['high']:.6g} / C={d['close']:.6g} ({d['chg_pct']:+.2f}%)"
        )
    return "\n".join(lines)


def format_signal_message(sig: Dict[str, Any], report_7d: Optional[Dict[str, Any]]) -> str:
    prof = MOVE_PROFILES[sig["profile"]]
    warn = "\n⚠️ هشدار اسپایک شدید / شدو برگشتی روی این نماد" if sig["extreme_spike_warning"] else ""
    alignment = ""
    if report_7d:
        if sig["side"] == "LONG" and report_7d["range_status"] == "NEAR_7D_LOW":
            alignment = "\n✅ همگرا با کف ۷ روزه"
        elif sig["side"] == "SHORT" and report_7d["range_status"] == "NEAR_7D_HIGH":
            alignment = "\n✅ همگرا با سقف ۷ روزه"

    return (
        f"🚨 {sig['signal_type']} ({sig['side']}) | {sig['symbol']} | {prof['fa_speed']}{warn}{alignment}\n"
        f"ورود: {sig['entry']:.6g} | SL: {sig['sl']:.6g}\n"
        f"TP1: {sig['tp1']:.6g} | TP2: {sig['tp2']:.6g} | TP3: {sig['tp3']:.6g}\n"
        f"تغییر کندل: {sig['move_pct']:+.2f}% | نسبت حجم: {sig['vol_ratio']:.2f}x\n"
        f"{format_7d_block(report_7d)}"
    )


def send_telegram_message(text: str) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID or not text:
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    # تقسیم پیام‌های بلند برای محدودیت ۴۰۹۶ کاراکتری تلگرام
    chunks = [text[i : i + 3900] for i in range(0, len(text), 3900)]
    ok = True
    for chunk in chunks:
        try:
            resp = requests.post(
                url,
                json={"chat_id": TELEGRAM_CHAT_ID, "text": chunk},
                timeout=15,
            )
            if resp.status_code != 200:
                ok = False
        except Exception:
            ok = False
    return ok


def save_json(path: str, payload: Any) -> None:
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, indent=2, ensure_ascii=False)


def run_scanner() -> None:
    symbols = load_watchlist()
    reports_7d: Dict[str, Dict[str, Any]] = {}
    extreme_alerts: List[Dict[str, Any]] = []
    signals: List[Dict[str, Any]] = []

    for sym in symbols:
        rep = fetch_7d_extremes_report(sym, days=7)
        if rep:
            reports_7d[sym] = rep
            if rep["range_status"] in {"NEAR_7D_LOW", "NEAR_7D_HIGH"}:
                extreme_alerts.append(rep)

        for prof_key in ("ULTRA_FAST", "FAST"):
            if len(signals) >= MAX_DAILY_SIGNALS:
                break
            sig = detect_pump_dump_signal(sym, prof_key)
            if sig:
                signals.append(sig)
                msg = format_signal_message(sig, rep)
                send_telegram_message(msg)

        time.sleep(REQUEST_SLEEP_SEC)

    save_json(DAILY_SIGNALS_PATH, signals)
    save_json(
        ACTIVE_TRADES_PATH,
        {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            "extreme_7d_count": len(extreme_alerts),
            "extremes_7d": extreme_alerts,
            "reports_7d": reports_7d,
        },
    )

    if extreme_alerts:
        summary_lines = ["📌 نمادهای نزدیک سقف/کف ۷ روز گذشته:"]
        for item in extreme_alerts:
            summary_lines.append(
                f"• {item['symbol']} [{item['range_status']}] | فعلی={item['current_price']:.6g} "
                f"| L={item['low_7d']:.6g} (+{item['dist_to_low_pct']:.2f}%) "
                f"| H={item['high_7d']:.6g} (-{item['dist_to_high_pct']:.2f}%)"
            )
        send_telegram_message("\n".join(summary_lines))


if __name__ == "__main__":
    run_scanner()
