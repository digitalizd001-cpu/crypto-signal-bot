import json
import os
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import pandas as pd
import requests

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

BITUNIX_KLINE_URL = "https://fapi.bitunix.com/api/v1/futures/market/kline"
WATCHLIST_PATH = os.getenv("WATCHLIST_PATH", "custom_watchlist.json")
DAILY_SIGNALS_PATH = os.getenv("DAILY_SIGNALS_PATH", "daily_signals.json")
ACTIVE_TRADES_PATH = os.getenv("ACTIVE_TRADES_PATH", "active_trades.json")

MAX_DAILY_SIGNALS = 30
NEAR_EXTREME_PCT = 3.0          # فاصله تا سقف/کف ۷ روزه برای «نزدیک» (%)
AT_EXTREME_PCT = 0.35           # فاصله بسیار کم برای برچسب «در کف/سقف» (%)
PUMP_DUMP_THRESHOLD_PCT = 5.0
REQUEST_SLEEP_SEC = 0.20
MESSAGE_GAP_SEC = 0.35

EXTREME_SPIKE_SYMBOLS = {"GTC/USDT", "RARE/USDT", "PORTAL/USDT", "ACE/USDT"}

MOVE_PROFILES = {
    "ULTRA_FAST": {
        "fa_speed": "سیگنال فوق سریع",
        "timeframe": "5m",
        "sl_pct": 0.025,
        "tp1_pct": 0.055,
        "tp2_pct": 0.085,
        "tp3_pct": 0.130,
    },
    "FAST": {
        "fa_speed": "سیگنال سریع",
        "timeframe": "15m",
        "sl_pct": 0.035,
        "tp1_pct": 0.075,
        "tp2_pct": 0.120,
        "tp3_pct": 0.180,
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
        print(f"[WARN] Watchlist not found at {path}, using fallback.")
        return ["BTC/USDT", "ETH/USDT", "SOL/USDT", "ARB/USDT", "TIA/USDT"]
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception as exc:
        print(f"[ERR] Failed to read watchlist {path}: {exc}")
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
    params = {"symbol": api_sym, "interval": interval, "limit": limit, "endTime": now_ms}
    try:
        resp = requests.get(BITUNIX_KLINE_URL, params=params, timeout=15)
        resp.raise_for_status()
        payload = resp.json()
    except Exception as exc:
        print(f"[WARN] kline fetch failed for {symbol} ({interval}): {exc}")
        return pd.DataFrame()

    if not isinstance(payload, dict) or payload.get("code") != 0:
        print(f"[WARN] kline API non-zero for {symbol} ({interval}): {payload}")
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

    return (
        pd.DataFrame(parsed)
        .drop_duplicates(subset=["ts"])
        .sort_values("ts")
        .reset_index(drop=True)
    )


def fetch_7d_extremes_report(symbol: str, days: int = 7) -> Optional[Dict[str, Any]]:
    df = fetch_klines(symbol, interval="1d", limit=max(days + 6, 16))
    if df.empty:
        return None

    cutoff_ms = int((datetime.now(timezone.utc) - timedelta(days=days + 1)).timestamp() * 1000)
    df_7d = df[df["ts"] >= cutoff_ms].tail(days).reset_index(drop=True)
    if df_7d.empty:
        df_7d = df.tail(days).reset_index(drop=True)

    high_7d = float(df_7d["high"].max())
    low_7d = float(df_7d["low"].min())
    cur_price = float(df_7d["close"].iloc[-1])

    high_date = datetime.fromtimestamp(
        int(df_7d.loc[df_7d["high"].idxmax(), "ts"]) / 1000, tz=timezone.utc
    ).strftime("%Y-%m-%d")
    low_date = datetime.fromtimestamp(
        int(df_7d.loc[df_7d["low"].idxmin(), "ts"]) / 1000, tz=timezone.utc
    ).strftime("%Y-%m-%d")

    dist_to_low_pct = ((cur_price - low_7d) / low_7d * 100.0) if low_7d > 0 else 0.0
    dist_to_high_pct = ((high_7d - cur_price) / high_7d * 100.0) if high_7d > 0 else 0.0
    range_span_pct = ((high_7d - low_7d) / low_7d * 100.0) if low_7d > 0 else 0.0
    pos_in_range_pct = (
        ((cur_price - low_7d) / (high_7d - low_7d) * 100.0)
        if (high_7d - low_7d) > 0
        else 50.0
    )

    if dist_to_low_pct <= AT_EXTREME_PCT:
        range_status = "AT_7D_LOW"
    elif dist_to_high_pct <= AT_EXTREME_PCT:
        range_status = "AT_7D_HIGH"
    elif dist_to_low_pct <= NEAR_EXTREME_PCT:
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
        high_p = float(row["high"])
        low_p = float(row["low"])
        chg_pct = ((close_p - open_p) / open_p * 100.0) if open_p > 0 else 0.0
        marks = []
        if math.isclose(high_p, high_7d, rel_tol=1e-9):
            marks.append("MAX7D")
        if math.isclose(low_p, low_7d, rel_tol=1e-9):
            marks.append("MIN7D")
        daily_history.append(
            {
                "date": day_str,
                "open": open_p,
                "high": high_p,
                "low": low_p,
                "close": close_p,
                "chg_pct": chg_pct,
                "mark": ",".join(marks),
            }
        )

    return {
        "symbol": symbol,
        "current_price": cur_price,
        "high_7d": high_7d,
        "high_7d_date": high_date,
        "low_7d": low_7d,
        "low_7d_date": low_date,
        "range_span_pct": range_span_pct,
        "pos_in_range_pct": pos_in_range_pct,
        "dist_to_low_pct": dist_to_low_pct,
        "dist_to_high_pct": dist_to_high_pct,
        "range_status": range_status,
        "daily_history": daily_history,
    }


def format_single_symbol_7d_message(rep: Dict[str, Any]) -> str:
    status_fa = {
        "AT_7D_LOW": "🔴 در کف ۷ روزه (واچ LONG)",
        "NEAR_7D_LOW": "🟡 نزدیک کف ۷ روزه (واچ LONG)",
        "AT_7D_HIGH": "🟢 در سقف ۷ روزه (واچ SHORT)",
        "NEAR_7D_HIGH": "🟠 نزدیک سقف ۷ روزه (واچ SHORT)",
    }.get(rep["range_status"], rep["range_status"])

    lines = [
        f"📍 گزارش ۷ روزه | {rep['symbol']} | {status_fa}",
        f"قیمت فعلی: {rep['current_price']:.6g} | موقعیت در بازه: {rep['pos_in_range_pct']:.1f}%",
        f"کف ۷ روزه: {rep['low_7d']:.6g} ({rep['low_7d_date']}) | فاصله فعلی: +{rep['dist_to_low_pct']:.2f}%",
        f"سقف ۷ روزه: {rep['high_7d']:.6g} ({rep['high_7d_date']}) | فاصله فعلی: -{rep['dist_to_high_pct']:.2f}%",
        f"وسعت بازه ۷ روزه: {rep['range_span_pct']:.2f}%",
        "مقایسه روزانه ۷ روز گذشته:",
    ]
    for d in rep["daily_history"]:
        mark = f" [{d['mark']}]" if d["mark"] else ""
        lines.append(
            f"• {d['date']}: L={d['low']:.6g} | H={d['high']:.6g} | C={d['close']:.6g} ({d['chg_pct']:+.2f}%){mark}"
        )
    return "\n".join(lines)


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


def format_single_signal_message(sig: Dict[str, Any]) -> str:
    prof = MOVE_PROFILES[sig["profile"]]
    warn = "\n⚠️ هشدار اسپایک شدید / شدو برگشتی" if sig["extreme_spike_warning"] else ""
    return (
        f"🚨 سیگنال {sig['signal_type']} ({sig['side']}) | {sig['symbol']} | {prof['fa_speed']}{warn}\n"
        f"ورود: {sig['entry']:.6g} | SL: {sig['sl']:.6g}\n"
        f"TP1: {sig['tp1']:.6g} | TP2: {sig['tp2']:.6g} | TP3: {sig['tp3']:.6g}\n"
        f"تغییر کندل: {sig['move_pct']:+.2f}% | نسبت حجم: {sig['vol_ratio']:.2f}x"
    )


def send_telegram_message(text: str) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("[ERR] TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is missing.")
        return False
    if not text:
        return False

    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    chunks = [text[i : i + 3900] for i in range(0, len(text), 3900)]
    ok = True
    for idx, chunk in enumerate(chunks, start=1):
        try:
            resp = requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": chunk}, timeout=15)
            if resp.status_code != 200:
                print(f"[ERR] Telegram chunk {idx} failed ({resp.status_code}): {resp.text}")
                ok = False
        except Exception as exc:
            print(f"[ERR] Telegram chunk {idx} exception: {exc}")
            ok = False
        time.sleep(MESSAGE_GAP_SEC)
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

    extreme_statuses = {"AT_7D_LOW", "NEAR_7D_LOW", "AT_7D_HIGH", "NEAR_7D_HIGH"}

    for sym in symbols:
        rep = fetch_7d_extremes_report(sym, days=7)
        if rep:
            reports_7d[sym] = rep
            if rep["range_status"] in extreme_statuses:
                extreme_alerts.append(rep)
                # پیام مستقل مخصوص همین نماد برای وضعیت سقف/کف ۷ روزه و آمار روزانه
                send_telegram_message(format_single_symbol_7d_message(rep))

        for prof_key in ("ULTRA_FAST", "FAST"):
            if len(signals) >= MAX_DAILY_SIGNALS:
                break
            sig = detect_pump_dump_signal(sym, prof_key)
            if sig:
                signals.append(sig)
                # پیام کاملاً جداگانه مخصوص همین سیگنال پامپ/دامپ
                send_telegram_message(format_single_signal_message(sig))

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

    print(
        f"[DIAG] watchlist={len(symbols)} | 7d_ok={len(reports_7d)} | "
        f"extremes_msgs={len(extreme_alerts)} | signal_msgs={len(signals)}"
    )


if __name__ == "__main__":
    run_scanner()
