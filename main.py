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

NEAR_EXTREME_PCT = 3.0
AT_EXTREME_PCT = 0.35
RANGE_ALERT_STATE_FILE = "range_7d_alerts.json"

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
        "risk_text": "🟡 ULTRA VELOCITY (آغاز موج لحظه‌ای)",
    },
    "FAST": {
        "fa_speed": "سیگنال سریع",
        "speed_grade": "GRADE A (FAST)",
        "en_tag": "FAST (1h - 3h)",
        "timeframe": "15m",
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

DAILY_TRACKER_FILE = "daily_signals.json"
TRADES_STATE_FILE = "active_trades.json"
OFFSET_FILE = "telegram_offset.json"

# واچ‌لیست هماهنگ با قراردادهای فیوچرز بیتونیکس
BASE_WATCHLIST = [
    # Tier 1: نمادهای پرتحرک ۶۰ روزه + اسپایک افراطی با هشدار
    "INIT/USDT", "SOPH/USDT", "GTC/USDT", "MMT/USDT", "BLUR/USDT",
    "HUMA/USDT", "RARE/USDT", "PROM/USDT", "ACE/USDT",
    "EUL/USDT", "HAEDAL/USDT", "BARD/USDT", "PORTAL/USDT", "STRK/USDT",
    "MEME/USDT", "TIA/USDT", "MANTA/USDT", "1000PEPE/USDT",
    # Tier 2: نمادهای پرنوسان و میم‌های تاییدشده روی بیتونیکس
    "1000BONK/USDT", "1000SHIB/USDT", "1000FLOKI/USDT", "1000LUNC/USDT",
    "1000RATS/USDT", "1000SATS/USDT", "1000CAT/USDT", "1000CHEEMS/USDT",
    "BOME/USDT", "DODO/USDT", "BEAMX/USDT", "VANA/USDT", "YB/USDT",
    "ANIME/USDT", "NIL/USDT", "WLFI/USDT", "AT/USDT", "ROBO/USDT",
    "MUBARAK/USDT", "METIS/USDT", "NEAR/USDT", "OP/USDT", "ENA/USDT",
    "RUNE/USDT", "INJ/USDT", "ARKM/USDT", "WLD/USDT", "ZRO/USDT", "PUMP/USDT",
    # Tier 3: طلا و نمادهای بزرگ
    "PAXG/USDT", "XAU/USDT", "ETH/USDT", "SOL/USDT", "DOGE/USDT",
    "BTC/USDT",
]


def format_dynamic_price(val: float) -> str:
    if val is None or math.isnan(val):
        return "0.00"
    abs_v = abs(val)
    if abs_v >= 100:
        return f"{val:,.2f}"
    elif abs_v >= 1:
        return f"{val:,.4f}"
    elif abs_v >= 0.01:
        return f"{val:,.5f}"
    elif abs_v >= 0.0001:
        return f"{val:,.7f}"
    else:
        return f"{val:,.9f}".rstrip("0").rstrip(".")


def get_tehran_datetime() -> datetime:
    tehran_tz = timezone(timedelta(hours=3, minutes=30))
    return datetime.now(tehran_tz)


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
        payload = {"chat_id": TELEGRAM_CHAT_ID, "text": chunk, "parse_mode": "HTML"}
        try:
            res = requests.post(url, json=payload, timeout=12)
            data = res.json() if res.content else {}
            if not (res.status_code == 200 and data.get("ok")):
                plain = (
                    chunk.replace("<b>", "")
                    .replace("</b>", "")
                    .replace("<i>", "")
                    .replace("</i>", "")
                    .replace("<code>", "")
                    .replace("</code>", "")
                )
                res2 = requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": plain}, timeout=12)
                if res2.status_code != 200:
                    print(f"[TELEGRAM ERROR]: {res2.text}")
                    ok = False
        except Exception as e:
            print(f"[TELEGRAM EXCEPTION]: {e}")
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
                        if "shifts" not in data:
                            data["shifts"] = default_data["shifts"]
                            data["total_dispatched"] = data.get("dispatched_count", 0)
                        return data
            except Exception:
                pass
        return default_data

    @staticmethod
    def can_dispatch() -> tuple[bool, str]:
        status = ShiftQuotaManager.get_status()
        current_shift = str(get_current_shift_id(get_tehran_datetime().hour))

        if status["total_dispatched"] >= MAX_DAILY_SIGNALS:
            return False, f"سقف روزانه ({MAX_DAILY_SIGNALS} سیگنال) تکمیل است."

        shift_count = status["shifts"][current_shift]["count"]
        if shift_count >= SIGNALS_PER_SHIFT:
            return False, f"سهمیه شیفت {current_shift} ({SIGNALS_PER_SHIFT} سیگنال) تکمیل است."

        return True, "مجاز به ارسال"

    @staticmethod
    def record_dispatch(symbol: str):
        status = ShiftQuotaManager.get_status()
        current_shift = str(get_current_shift_id(get_tehran_datetime().hour))
        status["total_dispatched"] += 1
        status["shifts"][current_shift]["count"] += 1
        status["shifts"][current_shift]["symbols"].append(symbol)
        try:
            with open(DAILY_TRACKER_FILE, "w", encoding="utf-8") as f:
                json.dump(status, f, indent=2)
        except Exception as e:
            print(f"[TRACKER ERROR]: {e}")


class TradeLifecycleAgent:
    @staticmethod
    def load_trades():
        if os.path.exists(TRADES_STATE_FILE):
            try:
                with open(TRADES_STATE_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {}

    @staticmethod
    def save_trades(trades):
        try:
            with open(TRADES_STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(trades, f, indent=2)
        except Exception as e:
            print(f"[TRADES SAVE ERROR]: {e}")

    @classmethod
    def register_trade(cls, setup: dict):
        trades = cls.load_trades()
        symbol = setup["symbol"]
        if symbol in trades:
            return
        prof = MOVE_PROFILES[setup["mode"]]
        trades[symbol] = {
            "mode": setup["mode"],
            "direction": setup["direction"],
            "fa_speed": prof["fa_speed"],
            "speed_grade": prof["speed_grade"],
            "entry": setup["price"],
            "sl": setup["sl"],
            "tp1": setup["tp1"],
            "tp2": setup["tp2"],
            "tp3": setup["tp3"],
            "tp1_pct": prof["tp1_pct"] * 100,
            "tp2_pct": prof["tp2_pct"] * 100,
            "tp3_pct": prof["tp3_pct"] * 100,
            "trail_tp1_pct": prof["trail_tp1_pct"],
            "trail_tp2_pct": prof["trail_tp2_pct"],
            "callback_pct": prof["callback_pct"],
            "sl_pct": prof["sl_pct"] * 100,
            "max_tp1_mins": prof["max_tp1_mins"],
            "leverage": setup["leverage"],
            "tp1_hit": False,
            "tp2_hit": False,
            "risk_free": False,
            "trailing_active": False,
            "timeout_warned": False,
            "opened_ts": get_tehran_datetime().timestamp(),
            "opened_at": get_tehran_time_str(),
        }
        cls.save_trades(trades)

    @classmethod
    def monitor_active_trades(cls, tech_agent):
        trades = cls.load_trades()
        if not trades:
            return
        remaining = {}
        now_dt = get_tehran_datetime()
        now_tehran = now_dt.strftime("%H:%M:%S | %Y/%m/%d")
        now_ts = now_dt.timestamp()

        for symbol, t in list(trades.items()):
            try:
                ohlcv, _, _ = tech_agent.fetch_candle_data(symbol, timeframe="5m", limit=20)
                if not ohlcv or len(ohlcv) < 2:
                    remaining[symbol] = t
                    continue
                recent_candles = ohlcv[-3:]
                high_p = max(c[2] for c in recent_candles)
                low_p = min(c[3] for c in recent_candles)
                closed = False
                is_long = t.get("direction", "LONG") == "LONG"
                elapsed_minutes = (now_ts - t.get("opened_ts", now_ts)) / 60.0
                dir_color = "🟢" if is_long else "🔴"
                tag = f"[{dir_color} {t.get('direction', 'LONG')} | {t.get('speed_grade', t.get('fa_speed', 'سیگنال'))}]"

                tp1_reached = (high_p >= t["tp1"]) if is_long else (low_p <= t["tp1"])
                if not t.get("tp1_hit", False) and tp1_reached:
                    t["tp1_hit"] = True
                    t["risk_free"] = True
                    t["trailing_active"] = True
                    trail_tp1 = t["entry"] * ((1.0 + t["trail_tp1_pct"]) if is_long else (1.0 - t["trail_tp1_pct"]))
                    t["sl"] = max(t["sl"], trail_tp1) if is_long else min(t["sl"], trail_tp1)
                    send_telegram(
                        f"🎯 <b>تارگت اول (+{t['tp1_pct']:.1f}%) تاچ شد!</b> {tag}\n"
                        f"🌐 #{symbol.replace('/', '_')} (Bitunix) | زمان: <b>{int(elapsed_minutes)} دقیقه</b>\n"
                        f"تریلینگ SL: <code>{format_dynamic_price(t['sl'])}</code>"
                    )

                tp2_reached = (high_p >= t["tp2"]) if is_long else (low_p <= t["tp2"])
                if t.get("tp1_hit", False) and not t.get("tp2_hit", False) and tp2_reached:
                    t["tp2_hit"] = True
                    trail_tp2 = t["entry"] * ((1.0 + t["trail_tp2_pct"]) if is_long else (1.0 - t["trail_tp2_pct"]))
                    t["sl"] = max(t["sl"], trail_tp2) if is_long else min(t["sl"], trail_tp2)
                    send_telegram(
                        f"🚀 <b>تارگت دوم (+{t['tp2_pct']:.1f}%) تاچ شد!</b> {tag}\n"
                        f"🌐 #{symbol.replace('/', '_')} (Bitunix) | SL: <code>{format_dynamic_price(t['sl'])}</code>"
                    )

                tp3_reached = (high_p >= t["tp3"]) if is_long else (low_p <= t["tp3"])
                if tp3_reached:
                    send_telegram(
                        f"🏆 <b>تارگت نهایی (+{t['tp3_pct']:.1f}%) تکمیل شد!</b> {tag}\n"
                        f"⏱️ <i>{now_tehran}</i>"
                    )
                    closed = True

                sl_reached = (low_p <= t["sl"]) if is_long else (high_p >= t["sl"])
                if sl_reached and not closed:
                    send_telegram(
                        f"🛑 <b>خروج پوزیشن:</b> #{symbol.replace('/', '_')} {tag} @ <code>{format_dynamic_price(t['sl'])}</code>"
                    )
                    closed = True

                if not closed:
                    remaining[symbol] = t
            except Exception as e:
                print(f"[TRADE MONITOR ERROR {symbol}]: {e}")
                remaining[symbol] = t
        cls.save_trades(remaining)


class TechnicalAgent:
    def __init__(self):
        self.exchanges = self._init_exchanges()

    def _init_exchanges(self):
        pools = []
        for cls_ex, name in [
            (lambda: ccxt.bybit({"enableRateLimit": True, "urls": {"api": {"public": "https://api.bytick.com"}}}), "Bybit"),
            (lambda: ccxt.okx({"enableRateLimit": True}), "OKX"),
        ]:
            try:
                ex = cls_ex()
                ex.load_markets()
                pools.append((name, ex))
            except Exception:
                pass
        return pools

    @staticmethod
    def _to_bitunix_symbol(symbol: str) -> str:
        clean = symbol.replace("/", "").replace(":USDT", "").upper()
        if clean in ["XAUUSDT", "XAUTUSDT"]:
            return "PAXGUSDT"
        if clean == "PEPEUSDT":
            return "1000PEPEUSDT"
        return clean

    def _fetch_bitunix_ohlcv(self, symbol: str, timeframe="5m", limit=60):
        b_sym = self._to_bitunix_symbol(symbol)
        params = {"symbol": b_sym, "interval": timeframe, "limit": min(max(limit, 15), 200)}
        resp = requests.get(BITUNIX_KLINE_URL, params=params, timeout=12)
        resp.raise_for_status()
        payload = resp.json()
        if payload.get("code") != 0 or not payload.get("data"):
            return None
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
        return rows if len(rows) >= 7 else None

    def fetch_candle_data(self, symbol: str, timeframe="5m", limit=60):
        try:
            ohlcv = self._fetch_bitunix_ohlcv(symbol, timeframe=timeframe, limit=limit)
            if ohlcv:
                return ohlcv, None, "Bitunix Futures"
        except Exception:
            pass

        search_symbols = ["PAXG/USDT", "PAXGUSDT", "XAUT/USDT"] if symbol in ["XAU/USDT", "PAXG/USDT", "XAUT/USDT"] else [symbol]
        for s in search_symbols:
            for name, ex in self.exchanges:
                if s in ex.markets:
                    try:
                        ohlcv = ex.fetch_ohlcv(s, timeframe=timeframe, limit=limit)
                        if ohlcv and len(ohlcv) >= 30:
                            return ohlcv, ex, name
                    except Exception:
                        continue
        return None, None, ""

    def analyze_orderbook_imbalance(self, exchange, symbol: str) -> float:
        try:
            b_sym = self._to_bitunix_symbol(symbol)
            res = requests.get(
                "https://fapi.bitunix.com/api/v1/futures/market/depth",
                params={"symbol": b_sym, "limit": 25},
                timeout=5,
            ).json()
            if res.get("code") == 0 and isinstance(res.get("data"), dict):
                bids = sum(float(b[1]) for b in (res["data"].get("bids") or []) if len(b) >= 2)
                asks = sum(float(a[1]) for a in (res["data"].get("asks") or []) if len(a) >= 2)
                if (bids + asks) > 0:
                    return round((bids - asks) / (bids + asks), 2)
        except Exception:
            pass
        return 0.0

    def analyze_move_metrics(self, ohlcv) -> dict:
        df = pd.DataFrame(ohlcv, columns=["timestamp", "open", "high", "low", "close", "volume"])
        closed_df = df.iloc[:-1].copy()
        live_candle = df.iloc[-1]

        delta = closed_df["close"].diff()
        gain = (delta.where(delta > 0, 0)).rolling(14).mean()
        loss = (-delta.where(delta < 0, 0)).rolling(14).mean()
        rs = gain / (loss + 1e-8)
        closed_df["rsi"] = 100 - (100 / (1 + rs))
        closed_df["vol_ma20"] = closed_df["volume"].rolling(20).mean()
        closed_df["prev_15_high"] = closed_df["high"].shift(1).rolling(15).max()
        closed_df["prev_15_low"] = closed_df["low"].shift(1).rolling(15).min()

        latest = closed_df.iloc[-1]
        vol_ma = latest["vol_ma20"] if pd.notna(latest["vol_ma20"]) and latest["vol_ma20"] > 0 else 0
        vol_ratio = (latest["volume"] / vol_ma) if vol_ma > 0 else 1.0
        candle_range = latest["high"] - latest["low"]

        up_pct = ((latest["close"] - latest["open"]) / latest["open"]) * 100 if latest["open"] > 0 else 0.0
        up_body = (latest["close"] - latest["open"]) / candle_range if candle_range > 0 else 0.0
        up_breakout = bool(pd.notna(latest["prev_15_high"]) and latest["close"] > latest["prev_15_high"])
        dist_high_pct = ((latest["prev_15_high"] - latest["close"]) / latest["close"]) * 100 if pd.notna(latest["prev_15_high"]) and latest["close"] > 0 else 0.0
        live_up_drift = ((live_candle["close"] - latest["close"]) / latest["close"]) * 100 if latest["close"] > 0 else 0.0
        up_cont = (-0.4 <= live_up_drift <= 1.2)

        down_pct = ((latest["open"] - latest["close"]) / latest["open"]) * 100 if latest["open"] > 0 else 0.0
        down_body = (latest["open"] - latest["close"]) / candle_range if candle_range > 0 else 0.0
        down_breakdown = bool(pd.notna(latest["prev_15_low"]) and latest["close"] < latest["prev_15_low"])
        dist_low_pct = ((latest["close"] - latest["prev_15_low"]) / latest["close"]) * 100 if pd.notna(latest["prev_15_low"]) and latest["close"] > 0 else 0.0
        live_dn_drift = ((latest["close"] - live_candle["close"]) / latest["close"]) * 100 if latest["close"] > 0 else 0.0
        down_cont = (-0.4 <= live_dn_drift <= 1.2)

        return {
            "price": float(live_candle["close"]),
            "rsi": float(latest["rsi"]) if pd.notna(latest["rsi"]) else 50.0,
            "vol_ratio": float(vol_ratio),
            "up_pct": float(up_pct),
            "up_body": float(up_body),
            "up_breakout": up_breakout,
            "dist_high_pct": float(dist_high_pct),
            "up_cont": bool(up_cont),
            "down_pct": float(down_pct),
            "down_body": float(down_body),
            "down_breakdown": down_breakdown,
            "dist_low_pct": float(dist_low_pct),
            "down_cont": bool(down_cont),
        }


class WhaleAgent:
    @staticmethod
    def inspect(symbol: str, period: str = "5m") -> dict:
        clean = symbol.replace("/", "").replace(":USDT", "")
        if "XAU" in clean:
            clean = "PAXGUSDT"
        metrics = {"top_ratio": 1.0, "whale_bias": "NEUTRAL"}
        try:
            rr = requests.get(
                f"https://fapi.binance.com/futures/data/topLongShortAccountRatio?symbol={clean}&period={period}&limit=1",
                timeout=3,
            ).json()
            if isinstance(rr, list) and len(rr) > 0:
                ratio = float(rr[0].get("longShortRatio", 1.0))
                metrics["top_ratio"] = round(ratio, 2)
                metrics["whale_bias"] = (
                    "WHALES LONG 🐋🟢" if ratio > 1.12 else ("WHALES SHORT 🐋🔴" if ratio < 0.88 else "BALANCED")
                )
        except Exception:
            pass
        return metrics


class MacroAIOfficerAgent:
    def review_setup(self, payload: dict) -> dict:
        prof = MOVE_PROFILES[payload["mode"]]
        move_type = "PUMP (LONG)" if payload["direction"] == "LONG" else "DUMP (SHORT)"
        prompt = (
            f"Analyze {move_type} | {prof['en_tag']} on Bitunix Futures:\n"
            f"Symbol: {payload['symbol']} | TF: {prof['timeframe']} | Volume Surge: {payload['vol_ratio']:.1f}x | "
            f"Initial Candle Move: {payload['move_pct']:.2f}% | RSI: {payload['rsi']:.1f}\n"
            f"Start strictly with 'VERDICT: CONFIRMED' or 'VERDICT: REJECTED'."
        )
        if GEMINI_API_KEY:
            try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-1.5-flash:generateContent?key={GEMINI_API_KEY}"
                res = requests.post(url, json={"contents": [{"parts": [{"text": prompt}]}]}, timeout=6).json()
                txt = res["candidates"][0]["content"]["parts"][0]["text"].strip()
                return {"approved": "CONFIRMED" in txt.upper(), "engine": "Gemini Flash", "thesis": txt}
            except Exception:
                pass
        if GROQ_API_KEY:
            try:
                url = "https://api.groq.com/openai/v1/chat/completions"
                res = requests.post(
                    url,
                    headers={"Authorization": f"Bearer {GROQ_API_KEY}"},
                    json={"model": "llama-3.1-8b-instant", "messages": [{"role": "user", "content": prompt}], "max_tokens": 60},
                    timeout=6,
                ).json()
                txt = res["choices"][0]["message"]["content"].strip()
                return {"approved": "CONFIRMED" in txt.upper(), "engine": "Groq Llama-3", "thesis": txt}
            except Exception:
                pass
        return {"approved": True, "engine": "Bitunix Quant", "thesis": "Early-stage breakout confirmed."}


class DispatchAgent:
    @staticmethod
    def send(data: dict, shift_num: int, shift_count: int, total_count: int):
        prof = MOVE_PROFILES[data["mode"]]
        symbol_tag = data["symbol"].replace("/", "_")
        is_long = data["direction"] == "LONG"
        price = data["price"]
        if is_long:
            dir_fa, dir_emoji = "پامپ (LONG — BUY)", "🟢"
            sl = price * (1.0 - prof["sl_pct"])
            tp1, tp2, tp3 = price * (1.0 + prof["tp1_pct"]), price * (1.0 + prof["tp2_pct"]), price * (1.0 + prof["tp3_pct"])
        else:
            dir_fa, dir_emoji = "دامپ (SHORT — SELL)", "🔴"
            sl = price * (1.0 + prof["sl_pct"])
            tp1, tp2, tp3 = price * (1.0 - prof["tp1_pct"]), price * (1.0 - prof["tp2_pct"]), price * (1.0 - prof["tp3_pct"])

        spike_warning = "\n⚠️ <b>هشدار اسپایک افراطی</b>" if data["symbol"] in EXTREME_SPIKE_SYMBOLS else ""
        msg = (
            f"{dir_emoji} <b>{dir_fa}</b> | ⚡ <b>{prof['fa_speed']}</b>{spike_warning}\n"
            f"<i>[شیفت {shift_num}: {shift_count}/{SIGNALS_PER_SHIFT} | کل: {total_count}/{MAX_DAILY_SIGNALS}]</i>\n"
            f"🪙 #{symbol_tag} | Vol: <b>{data['vol_ratio']:.1f}x</b> | ⚡ <b>{data['leverage']}x</b>\n"
            f"ورود: <code>{format_dynamic_price(price)}</code> | SL: <code>{format_dynamic_price(sl)}</code>\n"
            f"TP1: <code>{format_dynamic_price(tp1)}</code> | TP2: <code>{format_dynamic_price(tp2)}</code> | TP3: <code>{format_dynamic_price(tp3)}</code>"
        )
        send_telegram(msg)


# =====================================================================
# ماژول گزارش جداگانه سقف و کف ۷ روزه (هر نماد در یک پیام مستقل)
# =====================================================================
def fetch_7d_range_report(symbol: str, tech_agent: TechnicalAgent, days: int = 7) -> dict | None:
    ohlcv, _, source_name = tech_agent.fetch_candle_data(symbol, timeframe="1d", limit=18)
    if not ohlcv:
        return None
    df = pd.DataFrame(ohlcv, columns=["ts", "open", "high", "low", "close", "volume"])
    cutoff_ms = int((datetime.now(timezone.utc) - timedelta(days=days + 1)).timestamp() * 1000)
    df_7d = df[df["ts"] >= cutoff_ms].tail(days).reset_index(drop=True)
    if df_7d.empty:
        df_7d = df.tail(days).reset_index(drop=True)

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


def evaluate_symbol_signal(tech_agent: TechnicalAgent, symbol: str, mode: str) -> dict | None:
    prof = MOVE_PROFILES[mode]
    ohlcv, ex, source_name = tech_agent.fetch_candle_data(symbol, timeframe=prof["timeframe"], limit=60)
    if not ohlcv:
        return None
    m = tech_agent.analyze_move_metrics(ohlcv)
    if m["up_breakout"] and m["up_pct"] >= 3.5 and m["vol_ratio"] >= 1.5 and m["up_cont"]:
        direction, move_pct = "LONG", m["up_pct"]
    elif m["down_breakdown"] and m["down_pct"] >= 3.5 and m["vol_ratio"] >= 1.5 and m["down_cont"]:
        direction, move_pct = "SHORT", m["down_pct"]
    else:
        return None

    imbalance = tech_agent.analyze_orderbook_imbalance(ex, symbol)
    whale = WhaleAgent.inspect(symbol, period=prof["timeframe"])
    return {
        "symbol": symbol,
        "mode": mode,
        "direction": direction,
        "price": m["price"],
        "move_pct": move_pct,
        "vol_ratio": m["vol_ratio"],
        "rsi": m["rsi"],
        "imbalance": imbalance,
        "top_ratio": whale["top_ratio"],
        "leverage": 5,
        "source": source_name,
    }


def main():
    tech_agent = TechnicalAgent()
    ai_agent = MacroAIOfficerAgent()

    TradeLifecycleAgent.monitor_active_trades(tech_agent)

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

    extreme_count = 0
    signal_count = 0

    for symbol in BASE_WATCHLIST:
        # ۱. گزارش مستقل سقف/کف ۷ روزه (هر نماد در یک پیام جدا)
        rep = fetch_7d_range_report(symbol, tech_agent, days=7)
        if rep and rep["status"] != "MID_RANGE":
            key = f"{symbol}:{rep['status']}"
            if key not in sent_7d_today:
                dispatch_single_7d_extreme_alert(rep)
                sent_7d_today.add(key)
                extreme_count += 1

        # ۲. سیگنال‌های پامپ و دامپ (جداگانه و با سهمیه شیفت‌های روزانه)
        for mode in ("ULTRA_FAST", "FAST"):
            allowed, _ = ShiftQuotaManager.can_dispatch()
            if not allowed:
                break
            setup = evaluate_symbol_signal(tech_agent, symbol, mode)
            if not setup:
                continue
            verdict = ai_agent.review_setup(setup)
            if not verdict.get("approved", True):
                continue

            ShiftQuotaManager.record_dispatch(symbol)
            quota = ShiftQuotaManager.get_status()
            shift_id = get_current_shift_id(get_tehran_datetime().hour)
            s_cnt = quota["shifts"][str(shift_id)]["count"]
            t_cnt = quota["total_dispatched"]
            DispatchAgent.send(setup, shift_id, s_cnt, t_cnt)
            TradeLifecycleAgent.register_trade(setup)
            signal_count += 1

        time.sleep(0.15)

    try:
        with open(RANGE_ALERT_STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"date": today, "sent": sorted(sent_7d_today)}, f, indent=2)
    except Exception as e:
        print(f"[7D STATE ERROR]: {e}")

    print(f"[DONE] 7d_alerts_sent={extreme_count} | signals_sent={signal_count}")


if __name__ == "__main__":
    main()
