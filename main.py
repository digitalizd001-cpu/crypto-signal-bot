import os
import requests
import json
import math
from datetime import datetime, timezone, timedelta
import pandas as pd
import ccxt

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
GROQ_API_KEY = os.getenv("GROQ_API_KEY")

BITUNIX_KLINE_URL = "https://fapi.bitunix.com/api/v1/futures/market/kline"

MAX_DAILY_SIGNALS = 30
SIGNALS_PER_SHIFT = 10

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
        "max_tp1_mins": 30,
        "risk_text": "🟡 ULTRA VELOCITY (نوسان لحظه‌ای)"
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
        "max_tp1_mins": 180,
        "risk_text": "🟠 HIGH MOMENTUM (موج تثبیتی)"
    }
}

DAILY_TRACKER_FILE = "daily_signals.json"
TRADES_STATE_FILE = "active_trades.json"
OFFSET_FILE = "telegram_offset.json"

# واچ‌لیست هماهنگ با قراردادهای فیوچرز بیتونیکس (شامل 1000PEPE/USDT و سایر نمادهای تاییدشده)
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
    "BTC/USDT"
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
        return f"{val:,.9f}".rstrip('0').rstrip('.')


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
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text
