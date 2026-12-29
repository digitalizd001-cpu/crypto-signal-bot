import json
import math
import os
import time
from datetime import datetime, timedelta, timezone

import ccxt
import pandas as pd
import requests

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")

BITUNIX_KLINE_URL = "https://fapi.bitunix.com/api/v1/futures/market/kline"

MAX_DAILY_SIGNALS = 30
SIGNALS_PER_SHIFT = 10

NEAR_EXTREME_PCT = float(os.getenv("NEAR_EXTREME_PCT", "1.5"))
AT_EXTREME_PCT = float(os.getenv("AT_EXTREME_PCT", "0.35"))
MIN_VOL_RATIO = float(os.getenv("MIN_VOL_RATIO", "1.35"))
RANGE_ALERT_STATE_FILE = "range_7d_alerts.json"
DAILY_TRACKER_FILE = "daily_signals.json"
TRADES_STATE_FILE = "active_trades.json"

EXTREME_SPIKE_SYMBOLS = {"GTC/USDT", "RARE/USDT", "PORTAL/USDT", "ACE/USDT"}

MOVE_PROFILES = {
    "ULTRA_FAST": {
        "fa_speed": "سیگنال فوق سریع",
        "speed_grade": "GRADE S+ (ULTRA)",
        "en_tag": "ULTRA-FAST (≤ 30m)",
        "timeframe": "5m",
        "min_move_pct": float(os.getenv("PUMP_DUMP_MIN_PCT_5M", "1.8")),
        "window_label": "حداکثر ۳۰ دقیقه (≤ 30 Min)",
        "sl_pct": 0.025,
        "tp1_pct": 0.055,
        "tp2_pct": 0.085,
        "tp3_pct": 0.130,
        "trail_tp1_pct": 0.015,
        "trail_tp2_pct": 0.050,
        "callback_pct": 1.8,
        "max_tp1_mins": 30,
        "risk_text": "🟡 ULTRA VELOCITY (آغاز موج لحظه‌ای)",
    },
    "FAST": {
        "fa_speed": "سیگنال سریع",
        "speed_grade": "GRADE A (FAST)",
        "en_tag": "FAST (1h - 3h)",
        "timeframe": "15m",
        "min_move_pct": float(os.getenv("PUMP_DUMP_MIN_PCT_15M", "2.5")),
        "window_label": "۱ تا ۳ ساعت (1h - 3h)",
        "sl_pct": 0.035,
        "tp1_pct": 0.075,
        "tp2_pct": 0.120,
        "tp3_pct": 0.180,
        "trail_tp1_pct": 0.020,
        "trail_tp2_pct": 0.055,
        "callback_pct": 2.5,
        "max_tp1_mins": 180,
        "risk_text": "🟠 HIGH MOMENTUM (موج تثبیتی)",
    },
}

BASE_WATCHLIST = [
    "INIT/USDT", "SOPH/USDT", "GTC/USDT", "MMT/USDT", "BLUR/USDT",
    "HUMA/USDT", "RARE/USDT", "PROM/USDT", "ACE/USDT",
    "EUL/USDT", "HAEDAL/USDT", "BARD/USDT", "PORTAL/USDT", "STRK/USDT",
    "MEME/USDT", "TIA/USDT", "MANTA/USDT", "1000PEPE/USDT",
    "1000BONK/USDT", "1000SHIB/USDT", "1000FLOKI/USDT", "1000LUNC/USDT",
    "1000RATS/USDT", "1000SATS/USDT", "1000CAT/USDT", "1000CHEEMS/USDT",
    "BOME/USDT", "DODO/USDT", "BEAMX/USDT", "VANA/USDT", "YB/USDT",
    "ANIME/USDT", "NIL/USDT", "WLFI/USDT", "AT/USDT", "ROBO/USDT",
    "MUBARAK/USDT", "METIS/USDT", "NEAR/USDT", "OP/USDT", "ENA/USDT",
    "RUNE/USDT", "INJ/USDT", "ARKM/USDT", "WLD/USDT", "ZRO/USDT", "PUMP/USDT",
    "PAXG/USDT", "XAU/USDT", "ETH/USDT", "SOL/USDT", "DOGE/USDT",
    "BTC/USDT",
]


def format_dynamic_price(val: float) -> str:
    if val is None or math.isnan(val):
        return "0.00"
    abs_v = abs(val)
    if abs_v >= 100:
        return f"{val:,.2f}"
    if abs_v >= 1:
        return f"{val:,.4f}"
    if abs_v >= 0.01:
        return f"{val:,.5f}"
    if abs_v >= 0.0001:
        return f"{val:,.7f}"
    return f"{val:,.9f}".rstrip("0").rstrip(".")


def get_tehran_datetime() -> datetime:
    return datetime.now(timezone(timedelta(hours=3, minutes=30)))


def get_tehran_time_str() -> str:
    return get_tehran_datetime().strftime("%H:%M:%S | %Y/%m/%d")


def get_tehran_date_str() -> str:
    return get_tehran_datetime().strftime("%Y-%m-%d")


def get_current_shift_id(hour: int) -> int:
    return (hour // 8) + 1


def send_telegram(message: str) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("[TELEGRAM ERROR]: Token or Chat ID not configured.")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    chunks = [message[i : i + 3900] for i in range(0, len(message), 3900)]
    ok = True
    for chunk in chunks:
        try:
            res = requests.post(
                url,
                json={"chat_id": TELEGRAM_CHAT_ID, "text": chunk, "parse_mode": "HTML"},
                timeout=12,
            )
            data = res.json() if res.content else {}
            if not (res.status_code == 200 and data.get("ok")):
                plain = (
                    chunk.replace("<b>", "").replace("</b>", "")
                    .replace("<i>", "").replace("</i>", "")
                    .replace("<code>", "").replace("</code>", "")
                )
                res2 = requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": plain}, timeout=12)
                if res2.status_code != 200:
                    print(f"[TELEGRAM ERROR]: {res2.text}")
                    ok = False
        except Exception as exc:
            print(f"[TELEGRAM EXCEPTION]: {exc}")
            ok = False
        time.sleep(0.35)
    return ok


class ShiftQuotaManager:
    @staticmethod
    def get_status() -> dict:
        today = get_tehran_date_str()
        default_data = {
            "date": today,
            "total_dispatched": 0,
            "shifts": {
                "1": {"count": 0, "symbols": []},
                "2": {"count": 0, "symbols": []},
                "3": {"count": 0, "symbols": []},
            },
        }
        if os.path.exists(DAILY_TRACKER_FILE):
            try:
                with open(DAILY_TRACKER_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if data.get("date") == today:
                        return data
            except Exception:
                pass
        return default_data

    @staticmethod
    def can_dispatch() -> tuple[bool, str]:
        status = ShiftQuotaManager.get_status()
        shift_id = str(get_current_shift_id(get_tehran_datetime().hour))
        if status["total_dispatched"] >= MAX_DAILY_SIGNALS:
            return False, "daily_cap"
        if status["shifts"][shift_id]["count"] >= SIGNALS_PER_SHIFT:
            return False, "shift_cap"
        return True, "ok"

    @staticmethod
    def record_dispatch(symbol: str):
        status = ShiftQuotaManager.get_status()
        shift_id = str(get_current_shift_id(get_tehran_datetime().hour))
        status["total_dispatched"] += 1
        status["shifts"][shift_id]["count"] += 1
        status["shifts"][shift_id]["symbols"].append(symbol)
        with open(DAILY_TRACKER_FILE, "w", encoding="utf-8") as f:
            json.dump(status, f, indent=2)


class TechnicalAgent:
    def __init__(self):
        self.exchanges = []
        for cls_ex in (
            lambda: ccxt.bybit({"enableRateLimit": True, "urls": {"api": {"public": "https://api.bytick.com"}}}),
            lambda: ccxt.okx({"enableRateLimit": True}),
        ):
            try:
                ex = cls_ex()
                ex.load_markets()
                self.exchanges.append(ex)
            except Exception:
                pass

    @staticmethod
    def _to_bitunix_symbol(symbol: str) -> str:
        clean = symbol.replace("/", "").replace(":USDT", "").upper()
        if clean in {"XAUUSDT", "XAUTUSDT"}:
            return "PAXGUSDT"
        if clean == "PEPEUSDT":
            return "1000PEPEUSDT"
        return clean

    def fetch_candle_data(self, symbol: str, timeframe: str = "5m", limit: int = 60):
        b_sym = self._to_bitunix_symbol(symbol)
        try:
            resp = requests.get(
                BITUNIX_KLINE_URL,
                params={"symbol": b_sym, "interval": timeframe, "limit": min(max(limit, 15), 200)},
                timeout=12,
            )
            resp.raise_for_status()
            payload = resp.json()
            if payload.get("code") == 0 and payload.get("data"):
                rows = [
                    [
                        int(item["time"]),
                        float(item["open"]),
                        float(item["high"]),
                        float(item["low"]),
                        float(item["close"]),
                        float(item.get("baseVol") or item.get("quoteVol") or 0.0),
                    ]
                    for item in payload["data"]
                ]
                rows.sort(key=lambda r: r[0])
                if len(rows) >= 7:
                    return rows, None, "Bitunix Futures"
        except Exception:
            pass

        search_symbols = ["PAXG/USDT", "PAXGUSDT"] if symbol in {"XAU/USDT", "PAXG/USDT", "XAUT/USDT"} else [symbol]
        for s in search_symbols:
            for ex in self.exchanges:
                if s in ex.markets:
                    try:
                        rows = ex.fetch_ohlcv(s, timeframe=timeframe, limit=limit)
                        if rows and len(rows) >= 30:
                            return rows, ex, ex.id
                    except Exception:
                        continue
        return None, None, ""

    def analyze_move_metrics(self, ohlcv) -> dict:
        df = pd.DataFrame(ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"])
        closed_df = df.iloc[:-1].copy()
        live_candle = df.iloc[-1]

        closed_df["vol_ma20"] = closed_df["volume"].rolling(20).mean()
        closed_df["prev_15_high"] = closed_df["high"].shift(1).rolling(15).max()
        closed_df["prev_15_low"] = closed_df["low"].shift(1).rolling(15).min()

        latest = closed_df.iloc[-1]
        vol_ma = latest["vol_ma20"] if pd.notna(latest["vol_ma20"]) and latest["vol_ma20"] > 0 else 0
        vol_ratio = (latest["volume"] / vol_ma) if vol_ma > 0 else 1.0

        up_pct = ((latest["close"] - latest["open"]) / latest["open"]) * 100 if latest["open"] > 0 else 0.0
        down_pct = ((latest["open"] - latest["close"]) / latest["open"]) * 100 if latest["open"] > 0 else 0.0

        up_breakout = bool(pd.notna(latest["prev_15_high"]) and latest["close"] > latest["prev_15_high"])
        down_breakdown = bool(pd.notna(latest["prev_15_low"]) and latest["close"] < latest["prev_15_low"])

        live_up_drift = ((live_candle["close"] - latest["close"]) / latest["close"]) * 100 if latest["close"] > 0 else 0.0
        live_dn_drift = ((latest["close"] - live_candle["close"]) / latest["close"]) * 100 if latest["close"] > 0 else 0.0

        return {
            "price": float(live_candle["close"]),
            "vol_ratio": float(vol_ratio),
            "up_pct": float(up_pct),
            "down_pct": float(down_pct),
            "up_breakout": up_breakout,
            "down_breakdown": down_breakdown,
            "up_cont": (-0.8 <= live_up_drift <= 2.0),
            "down_cont": (-0.8 <= live_dn_drift <= 2.0),
        }


def fetch_7d_range_report(symbol: str, tech_agent: TechnicalAgent, days: int = 7) -> dict | None:
    ohlcv, _, source_name = tech_agent.fetch_candle_data(symbol, timeframe="1d", limit=18)
    if not ohlcv:
        return None
    df = pd.DataFrame(ohlcv, columns=["ts", "open", "high", "low", "close", "volume"])
    cutoff_ms = int((datetime.now(timezone.utc) - timedelta(days=days + 1)).timestamp() * 1000)
    df_7d = df[df["ts"] >= cutoff_ms].tail(days).reset_index(drop=True)
    if df_7d.empty:
        df_7d = df.tail(days).reset_index(drop=True)
    if df_7d.empty:
        return None

    high_7d = float(df_7d["high"].max())
    low_7d = float(df_7d["low"].min())
    cur_price = float(df_7d["close"].iloc[-1])

    high_date = datetime.fromtimestamp(int(df_7d.loc[df_7d["high"].idxmax(), "ts"]) / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    low_date = datetime.fromtimestamp(int(df_7d.loc[df_7d["low"].idxmin(), "ts"]) / 1000, tz=timezone.utc).strftime("%Y-%m-%d")

    dist_low_pct = ((cur_price - low_7d) / low_7d * 100.0) if low_7d > 0 else 0.0
    dist_high_pct = ((high_7d - cur_price) / high_7d * 100.0) if high_7d > 0 else 0.0

    if dist_low_pct <= AT_EXTREME_PCT:
        status = "AT_7D_LOW"
    elif dist_high_pct <= AT_EXTREME_PCT:
        status = "AT_7D_HIGH"
    elif dist_low_pct <= NEAR_EXTREME_PCT:
        status = "NEAR_7D_LOW"
    elif dist_high_pct <= NEAR_EXTREME_PCT:
        status = "NEAR_7D_HIGH"
    else:
        status = "MID_RANGE"

    daily_rows = []
    for _, r in df_7d.iterrows():
        d_str = datetime.fromtimestamp(int(r["ts"]) / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        marks = []
        if math.isclose(float(r["high"]), high_7d, rel_tol=1e-9):
            marks.append("MAX7D")
        if math.isclose(float(r["low"]), low_7d, rel_tol=1e-9):
            marks.append("MIN7D")
        mark_str = f" [{','.join(marks)}]" if marks else ""
        daily_rows.append(
            f"• <code>{d_str}</code>: L=<code>{format_dynamic_price(float(r['low']))}</code> | "
            f"H=<code>{format_dynamic_price(float(r['high']))}</code> | "
            f"C=<code>{format_dynamic_price(float(r['close']))}</code>{mark_str}"
        )

    return {
        "symbol": symbol,
        "source": source_name,
        "current_price": cur_price,
        "high_7d": high_7d,
        "high_7d_date": high_date,
        "low_7d": low_7d,
        "low_7d_date": low_date,
        "dist_low_pct": dist_low_pct,
        "dist_high_pct": dist_high_pct,
        "status": status,
        "daily_rows": daily_rows,
    }


def dispatch_single_7d_extreme_alert(rep: dict) -> None:
    if not rep or rep["status"] == "MID_RANGE":
        return
    tag_map = {
        "AT_7D_LOW": "🔴 <b>در کف ۷ روزه (واچ LONG)</b>",
        "NEAR_7D_LOW": "🟡 <b>نزدیک کف ۷ روزه (واچ LONG)</b>",
        "AT_7D_HIGH": "🟢 <b>در سقف ۷ روزه (واچ SHORT)</b>",
        "NEAR_7D_HIGH": "🟠 <b>نزدیک سقف ۷ روزه (واچ SHORT)</b>",
    }
    sym_tag = rep["symbol"].replace("/", "_")
    msg = (
        f"📍 <b>#{sym_tag}</b> | {tag_map.get(rep['status'], rep['status'])} | <i>{rep['source']}</i>\n"
        f"━━━━━━━━━━━━━━━\n"
        f"💵 قیمت فعلی: <code>{format_dynamic_price(rep['current_price'])}</code>\n"
        f"📉 کف ۷ روزه: <code>{format_dynamic_price(rep['low_7d'])}</code> ({rep['low_7d_date']}) | فاصله: <b>+{rep['dist_low_pct']:.2f}%</b>\n"
        f"📈 سقف ۷ روزه: <code>{format_dynamic_price(rep['high_7d'])}</code> ({rep['high_7d_date']}) | فاصله: <b>-{rep['dist_high_pct']:.2f}%</b>\n"
        f"🗓️ <b>سقف و کف هر روز در ۷ روز گذشته:</b>\n"
        + "\n".join(rep["daily_rows"])
        + f"\n⏱️ <i>زمان تهران: {get_tehran_time_str()}</i>"
    )
    send_telegram(msg)


def evaluate_symbol_signal(tech_agent: TechnicalAgent, symbol: str, mode: str, stats: dict) -> dict | None:
    prof = MOVE_PROFILES[mode]
    ohlcv, _, source_name = tech_agent.fetch_candle_data(symbol, timeframe=prof["timeframe"], limit=60)
    if not ohlcv:
        stats["no_data"] += 1
        return None
    m = tech_agent.analyze_move_metrics(ohlcv)
    min_move = prof["min_move_pct"]

    if m["up_breakout"] and m["up_pct"] >= min_move and m["vol_ratio"] >= MIN_VOL_RATIO and m["up_cont"]:
        direction, move_pct = "LONG", m["up_pct"]
    elif m["down_breakdown"] and m["down_pct"] >= min_move and m["vol_ratio"] >= MIN_VOL_RATIO and m["down_cont"]:
        direction, move_pct = "SHORT", m["down_pct"]
    else:
        stats["filtered_out"] += 1
        return None

    return {
        "symbol": symbol,
        "mode": mode,
        "direction": direction,
        "price": m["price"],
        "move_pct": move_pct,
        "vol_ratio": m["vol_ratio"],
        "leverage": 5,
        "source": source_name,
    }


def dispatch_pump_dump_signal(setup: dict, shift_num: int, shift_count: int, total_count: int) -> None:
    prof = MOVE_PROFILES[setup["mode"]]
    symbol_tag = setup["symbol"].replace("/", "_")
    is_long = setup["direction"] == "LONG"
    price = setup["price"]
    if is_long:
        dir_fa, dir_emoji = "پامپ (LONG — BUY)", "🟢"
        sl = price * (1.0 - prof["sl_pct"])
        tp1, tp2, tp3 = price * (1.0 + prof["tp1_pct"]), price * (1.0 + prof["tp2_pct"]), price * (1.0 + prof["tp3_pct"])
    else:
        dir_fa, dir_emoji = "دامپ (SHORT — SELL)", "🔴"
        sl = price * (1.0 + prof["sl_pct"])
        tp1, tp2, tp3 = price * (1.0 - prof["tp1_pct"]), price * (1.0 - prof["tp2_pct"]), price * (1.0 - prof["tp3_pct"])

    warn = "\n⚠️ <b>هشدار اسپایک افراطی</b>" if setup["symbol"] in EXTREME_SPIKE_SYMBOLS else ""
    msg = (
        f"{dir_emoji} <b>{dir_fa}</b> | ⚡ <b>{prof['fa_speed']}</b>{warn}\n"
        f"<i>[شیفت {shift_num}: {shift_count}/{SIGNALS_PER_SHIFT} | کل: {total_count}/{MAX_DAILY_SIGNALS}]</i>\n"
        f"🪙 #{symbol_tag} | Vol: <b>{setup['vol_ratio']:.1f}x</b> | حرکت: <b>{setup['move_pct']:.2f}%</b>\n"
        f"ورود: <code>{format_dynamic_price(price)}</code> | SL: <code>{format_dynamic_price(sl)}</code>\n"
        f"TP1: <code>{format_dynamic_price(tp1)}</code> | TP2: <code>{format_dynamic_price(tp2)}</code> | TP3: <code>{format_dynamic_price(tp3)}</code>"
    )
    send_telegram(msg)


def main():
    tech_agent = TechnicalAgent()
    today = get_tehran_date_str()
    sent_7d_today = set()
    if os.path.exists(RANGE_ALERT_STATE_FILE):
        try:
            with open(RANGE_ALERT_STATE_FILE, "r", encoding="utf-8") as f:
                st = json.load(f)
                if st.get("date") == today:
                    sent_7d_today = set(st.get("sent", []))
        except Exception:
            pass

    stats = {"7d_alerts": 0, "signals": 0, "no_data": 0, "filtered_out": 0, "quota_blocked": 0}

    for symbol in BASE_WATCHLIST:
        rep = fetch_7d_range_report(symbol, tech_agent, days=7)
        if rep and rep["status"] != "MID_RANGE":
            key = f"{symbol}:{rep['status']}"
            if key not in sent_7d_today:
                dispatch_single_7d_extreme_alert(rep)
                sent_7d_today.add(key)
                stats["7d_alerts"] += 1

        for mode in ("ULTRA_FAST", "FAST"):
            allowed, _ = ShiftQuotaManager.can_dispatch()
            if not allowed:
                stats["quota_blocked"] += 1
                break
            setup = evaluate_symbol_signal(tech_agent, symbol, mode, stats)
            if not setup:
                continue
            ShiftQuotaManager.record_dispatch(symbol)
            quota = ShiftQuotaManager.get_status()
            shift_id = get_current_shift_id(get_tehran_datetime().hour)
            s_cnt = quota["shifts"][str(shift_id)]["count"]
            t_cnt = quota["total_dispatched"]
            dispatch_pump_dump_signal(setup, shift_id, s_cnt, t_cnt)
            stats["signals"] += 1

        time.sleep(0.15)

    with open(RANGE_ALERT_STATE_FILE, "w", encoding="utf-8") as f:
        json.dump({"date": today, "sent": sorted(sent_7d_today)}, f, indent=2)

    print(f"[DONE] {stats}")


if __name__ == "__main__":
    main()
