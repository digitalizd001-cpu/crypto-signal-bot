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

BITUNIX_KLINE_URL = "https://fapi.bitunix.com/api/v1/futures/market/kline"

MAX_DAILY_SIGNALS = 30
SIGNALS_PER_SHIFT = 10
MAX_SAME_DIR_PER_SHIFT = 5

MIN_VOL_RATIO = float(os.getenv("MIN_VOL_RATIO", "1.35"))
MAX_OPPOSITE_WICK_RATIO = float(os.getenv("MAX_OPPOSITE_WICK_RATIO", "0.85"))

DAILY_TRACKER_FILE = "daily_signals.json"
TRADES_HISTORY_FILE = "trades_history.json"
REPORT_STATE_FILE = "winrate_reports.json"

EXTREME_SPIKE_SYMBOLS = {"GTC/USDT", "RARE/USDT", "PORTAL/USDT", "ACE/USDT"}

MOVE_PROFILES = {
    "ULTRA_FAST": {
        "fa_speed": "سیگنال فوق سریع",
        "timeframe": "5m",
        "min_move_pct": float(os.getenv("PUMP_DUMP_MIN_PCT_5M", "1.8")),
        "sl_pct": 0.025,
        "tp1_pct": 0.055,
        "tp2_pct": 0.085,
        "tp3_pct": 0.130,
    },
    "FAST": {
        "fa_speed": "سیگنال سریع",
        "timeframe": "15m",
        "min_move_pct": float(os.getenv("PUMP_DUMP_MIN_PCT_15M", "2.5")),
        "sl_pct": 0.035,
        "tp1_pct": 0.075,
        "tp2_pct": 0.120,
        "tp3_pct": 0.180,
    },
}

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
    # Tier 3: طلا و نمادهای اضافه‌شده
    "XAU/USDT", "SOL/USDT", "DOGE/USDT", "GALA/USDT", "4/USDT",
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


def get_tehran_date_str(dt: datetime | None = None) -> str:
    return (dt or get_tehran_datetime()).strftime("%Y-%m-%d")


def get_current_shift_id(hour: int) -> int:
    return (hour // 8) + 1


def send_telegram(message: str) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("[TELEGRAM ERROR]: Token or Chat ID not configured.")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    try:
        res = requests.post(
            url,
            json={"chat_id": TELEGRAM_CHAT_ID, "text": message, "parse_mode": "HTML"},
            timeout=12,
        )
        data = res.json() if res.content else {}
        if not (res.status_code == 200 and data.get("ok")):
            plain = (
                message.replace("<b>", "").replace("</b>", "")
                .replace("<i>", "").replace("</i>", "")
                .replace("<code>", "").replace("</code>", "")
            )
            res2 = requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": plain}, timeout=12)
            if res2.status_code != 200:
                print(f"[TELEGRAM ERROR]: {res2.text}")
                return False
        return True
    except Exception as exc:
        print(f"[TELEGRAM EXCEPTION]: {exc}")
        return False


class ShiftQuotaManager:
    @staticmethod
    def get_status() -> dict:
        today = get_tehran_date_str()
        default_data = {
            "date": today,
            "total_dispatched": 0,
            "shifts": {
                "1": {"count": 0, "symbols": [], "LONG": 0, "SHORT": 0},
                "2": {"count": 0, "symbols": [], "LONG": 0, "SHORT": 0},
                "3": {"count": 0, "symbols": [], "LONG": 0, "SHORT": 0},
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
    def can_dispatch(direction: str | None = None) -> tuple[bool, str]:
        status = ShiftQuotaManager.get_status()
        shift_id = str(get_current_shift_id(get_tehran_datetime().hour))
        if status["total_dispatched"] >= MAX_DAILY_SIGNALS:
            return False, "daily_cap"
        sh = status["shifts"][shift_id]
        if sh["count"] >= SIGNALS_PER_SHIFT:
            return False, "shift_cap"
        if direction and sh.get(direction, 0) >= MAX_SAME_DIR_PER_SHIFT:
            return False, "shift_dir_cap"
        return True, "ok"

    @staticmethod
    def record_dispatch(symbol: str, direction: str):
        status = ShiftQuotaManager.get_status()
        shift_id = str(get_current_shift_id(get_tehran_datetime().hour))
        status["total_dispatched"] += 1
        sh = status["shifts"][shift_id]
        sh["count"] += 1
        sh["symbols"].append(symbol)
        sh[direction] = sh.get(direction, 0) + 1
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
                params={"symbol": b_sym, "interval": timeframe, "limit": min(max(limit, 25), 200)},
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
                if len(rows) >= 25:
                    return rows, "Bitunix Futures"
        except Exception:
            pass

        search_symbols = ["PAXG/USDT", "PAXGUSDT"] if symbol in {"XAU/USDT", "PAXG/USDT", "XAUT/USDT"} else [symbol]
        for s in search_symbols:
            for ex in self.exchanges:
                if s in ex.markets:
                    try:
                        rows = ex.fetch_ohlcv(s, timeframe=timeframe, limit=limit)
                        if rows and len(rows) >= 25:
                            return rows, ex.id
                    except Exception:
                        continue
        return None, ""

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

        o, h, l, c = float(latest["open"]), float(latest["high"]), float(latest["low"]), float(latest["close"])
        body = abs(c - o)
        upper_wick = max(0.0, h - max(o, c))
        lower_wick = max(0.0, min(o, c) - l)

        up_pct = ((c - o) / o) * 100 if o > 0 else 0.0
        down_pct = ((o - c) / o) * 100 if o > 0 else 0.0

        up_breakout = bool(pd.notna(latest["prev_15_high"]) and c > latest["prev_15_high"])
        down_breakdown = bool(pd.notna(latest["prev_15_low"]) and c < latest["prev_15_low"])

        live_up_drift = ((float(live_candle["close"]) - c) / c) * 100 if c > 0 else 0.0
        live_dn_drift = ((c - float(live_candle["close"])) / c) * 100 if c > 0 else 0.0

        return {
            "price": float(live_candle["close"]),
            "vol_ratio": float(vol_ratio),
            "up_pct": float(up_pct),
            "down_pct": float(down_pct),
            "body": body,
            "upper_wick": upper_wick,
            "lower_wick": lower_wick,
            "up_breakout": up_breakout,
            "down_breakdown": down_breakdown,
            "up_cont": (-0.8 <= live_up_drift <= 2.0),
            "down_cont": (-0.8 <= live_dn_drift <= 2.0),
        }


class WinRateTracker:
    @staticmethod
    def load_trades() -> list[dict]:
        if os.path.exists(TRADES_HISTORY_FILE):
            try:
                with open(TRADES_HISTORY_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, list):
                        return data
            except Exception:
                pass
        return []

    @staticmethod
    def save_trades(trades: list[dict]) -> None:
        with open(TRADES_HISTORY_FILE, "w", encoding="utf-8") as f:
            json.dump(trades, f, indent=2)

    @staticmethod
    def record_signal(setup: dict, entry: float, sl: float, tp1: float) -> None:
        trades = WinRateTracker.load_trades()
        now_dt = get_tehran_datetime()
        trades.append({
            "id": f"{setup['symbol']}_{int(time.time())}",
            "symbol": setup["symbol"],
            "mode": setup["mode"],
            "direction": setup["direction"],
            "entry": entry,
            "sl": sl,
            "tp1": tp1,
            "opened_at_ms": int(time.time() * 1000),
            "opened_date": get_tehran_date_str(now_dt),
            "status": "OPEN",
            "closed_date": None,
        })
        WinRateTracker.save_trades(trades[-500:])

    @staticmethod
    def update_open_trades(tech_agent: TechnicalAgent) -> int:
        trades = WinRateTracker.load_trades()
        changed = 0
        for t in trades:
            if t.get("status") != "OPEN":
                continue
            ohlcv, _ = tech_agent.fetch_candle_data(t["symbol"], timeframe="15m", limit=96)
            if not ohlcv:
                continue
            for row in ohlcv:
                ts, _, hi, lo, _, _ = row
                if ts <= t["opened_at_ms"]:
                    continue
                if t["direction"] == "LONG":
                    if lo <= t["sl"]:
                        t["status"] = "LOSS"
                    elif hi >= t["tp1"]:
                        t["status"] = "WIN"
                else:
                    if hi >= t["sl"]:
                        t["status"] = "LOSS"
                    elif lo <= t["tp1"]:
                        t["status"] = "WIN"
                if t["status"] != "OPEN":
                    t["closed_date"] = get_tehran_date_str()
                    changed += 1
                    break
        if changed:
            WinRateTracker.save_trades(trades)
        return changed

    @staticmethod
    def build_report(title: str, start_date: str, end_date: str) -> str:
        trades = WinRateTracker.load_trades()
        period = [t for t in trades if start_date <= t.get("opened_date", "") <= end_date]
        wins = sum(1 for t in period if t["status"] == "WIN")
        losses = sum(1 for t in period if t["status"] == "LOSS")
        opens = sum(1 for t in period if t["status"] == "OPEN")
        closed = wins + losses
        wr = (wins / closed * 100.0) if closed > 0 else 0.0

        return (
            f"📊 <b>{title}</b>\n"
            f"🗓 بازه: <code>{start_date}</code> تا <code>{end_date}</code>\n"
            f"━━━━━━━━━━━━━━━\n"
            f"• کل سیگنال‌ها: <b>{len(period)}</b>\n"
            f"• برد (رسیده به TP1): <b>{wins}</b> ✅\n"
            f"• باخت (رسیده به SL): <b>{losses}</b> ❌\n"
            f"• در جریان (باز): <b>{opens}</b> ⏳\n"
            f"• نرخ برد (Win Rate): <b>{wr:.1f}%</b>\n"
            f"⏱️ <i>{get_tehran_time_str()}</i>"
        )

    @staticmethod
    def maybe_send_scheduled_reports() -> None:
        now = get_tehran_datetime()
        today = get_tehran_date_str(now)
        week_start = get_tehran_date_str(now - timedelta(days=6))
        week_key = now.strftime("%Y-W%W")

        is_end_of_day = (now.hour == 23 and now.minute >= 45)
        is_end_of_week = (now.weekday() == 4 and is_end_of_day)

        state = {"last_daily": "", "last_weekly": ""}
        if os.path.exists(REPORT_STATE_FILE):
            try:
                with open(REPORT_STATE_FILE, "r", encoding="utf-8") as f:
                    state = json.load(f)
            except Exception:
                pass

        updated = False
        if is_end_of_day and state.get("last_daily") != today:
            send_telegram(WinRateTracker.build_report("گزارش روزانه وین‌ریت", today, today))
            state["last_daily"] = today
            updated = True

        if is_end_of_week and state.get("last_weekly") != week_key:
            send_telegram(WinRateTracker.build_report("گزارش هفتگی وین‌ریت (۷ روز اخیر)", week_start, today))
            state["last_weekly"] = week_key
            updated = True

        if updated:
            with open(REPORT_STATE_FILE, "w", encoding="utf-8") as f:
                json.dump(state, f, indent=2)


def evaluate_symbol_signal(tech_agent: TechnicalAgent, symbol: str, mode: str, stats: dict) -> dict | None:
    prof = MOVE_PROFILES[mode]
    ohlcv, source_name = tech_agent.fetch_candle_data(symbol, timeframe=prof["timeframe"], limit=60)
    if not ohlcv:
        return None

    m = tech_agent.analyze_move_metrics(ohlcv)
    min_move = prof["min_move_pct"]
    min_vol = MIN_VOL_RATIO + (0.25 if symbol in EXTREME_SPIKE_SYMBOLS else 0.0)

    if m["up_breakout"] and m["up_pct"] >= min_move and m["vol_ratio"] >= min_vol and m["up_cont"]:
        direction, move_pct = "LONG", m["up_pct"]
        opp_wick = m["upper_wick"]
    elif m["down_breakdown"] and m["down_pct"] >= min_move and m["vol_ratio"] >= min_vol and m["down_cont"]:
        direction, move_pct = "SHORT", m["down_pct"]
        opp_wick = m["lower_wick"]
    else:
        return None

    if m["body"] > 0 and (opp_wick / m["body"]) > MAX_OPPOSITE_WICK_RATIO:
        return None

    return {
        "symbol": symbol,
        "mode": mode,
        "direction": direction,
        "price": m["price"],
        "move_pct": move_pct,
        "vol_ratio": m["vol_ratio"],
        "source": source_name,
    }


def diagnose_rejection(tech_agent: TechnicalAgent, symbol: str, mode: str, stats: dict) -> None:
    prof = MOVE_PROFILES[mode]
    ohlcv, _ = tech_agent.fetch_candle_data(symbol, timeframe=prof["timeframe"], limit=60)
    if not ohlcv:
        stats["no_data"] += 1
        return

    m = tech_agent.analyze_move_metrics(ohlcv)
    min_move = prof["min_move_pct"]
    min_vol = MIN_VOL_RATIO + (0.25 if symbol in EXTREME_SPIKE_SYMBOLS else 0.0)

    if not (m["up_breakout"] or m["down_breakdown"]):
        stats["no_breakout"] += 1
        return
    if m["up_breakout"]:
        if m["up_pct"] < min_move:
            stats["pct_low"] += 1
            return
        if m["vol_ratio"] < min_vol:
            stats["vol_low"] += 1
            return
        if not m["up_cont"]:
            stats["drift_reject"] += 1
            return
        opp_wick = m["upper_wick"]
    else:
        if m["down_pct"] < min_move:
            stats["pct_low"] += 1
            return
        if m["vol_ratio"] < min_vol:
            stats["vol_low"] += 1
            return
        if not m["down_cont"]:
            stats["drift_reject"] += 1
            return
        opp_wick = m["lower_wick"]

    if m["body"] > 0 and (opp_wick / m["body"]) > MAX_OPPOSITE_WICK_RATIO:
        stats["wick_reject"] += 1


def dispatch_pump_dump_signal(setup: dict, shift_num: int, shift_count: int, total_count: int) -> None:
    prof = MOVE_PROFILES[setup["mode"]]
    symbol_tag = setup["symbol"].replace("/", "_")
    is_long = setup["direction"] == "LONG"
    price = setup["price"]

    if is_long:
        dir_fa, dir_emoji = "پامپ (LONG — BUY)", "🟢"
        sl = price * (1.0 - prof["sl_pct"])
        tp1 = price * (1.0 + prof["tp1_pct"])
        tp2 = price * (1.0 + prof["tp2_pct"])
        tp3 = price * (1.0 + prof["tp3_pct"])
    else:
        dir_fa, dir_emoji = "دامپ (SHORT — SELL)", "🔴"
        sl = price * (1.0 + prof["sl_pct"])
        tp1 = price * (1.0 - prof["tp1_pct"])
        tp2 = price * (1.0 - prof["tp2_pct"])
        tp3 = price * (1.0 - prof["tp3_pct"])

    warn = "\n⚠️ <b>هشدار اسپایک افراطی</b>" if setup["symbol"] in EXTREME_SPIKE_SYMBOLS else ""
    msg = (
        f"{dir_emoji} <b>{dir_fa}</b> | ⚡ <b>{prof['fa_speed']}</b> | <i>{setup['source']}</i>{warn}\n"
        f"<i>[شیفت {shift_num}: {shift_count}/{SIGNALS_PER_SHIFT} | کل: {total_count}/{MAX_DAILY_SIGNALS}]</i>\n"
        f"🪙 #{symbol_tag} | Vol: <b>{setup['vol_ratio']:.1f}x</b> | حرکت: <b>{setup['move_pct']:.2f}%</b>\n"
        f"ورود: <code>{format_dynamic_price(price)}</code> | SL: <code>{format_dynamic_price(sl)}</code>\n"
        f"TP1: <code>{format_dynamic_price(tp1)}</code> | TP2: <code>{format_dynamic_price(tp2)}</code> | TP3: <code>{format_dynamic_price(tp3)}</code>\n"
        f"⏱️ <i>{get_tehran_time_str()}</i>"
    )
    if send_telegram(msg):
        WinRateTracker.record_signal(setup, price, sl, tp1)
    time.sleep(0.35)


def main():
    tech_agent = TechnicalAgent()

    closed_now = WinRateTracker.update_open_trades(tech_agent)
    WinRateTracker.maybe_send_scheduled_reports()

    stats = {
        "closed_now": closed_now,
        "signals": 0,
        "no_data": 0,
        "no_breakout": 0,
        "pct_low": 0,
        "vol_low": 0,
        "drift_reject": 0,
        "wick_reject": 0,
        "quota_blocked": 0,
    }

    for symbol in BASE_WATCHLIST:
        for mode in ("ULTRA_FAST", "FAST"):
            allowed, _ = ShiftQuotaManager.can_dispatch()
            if not allowed:
                stats["quota_blocked"] += 1
                break

            setup = evaluate_symbol_signal(tech_agent, symbol, mode, stats)
            if not setup:
                diagnose_rejection(tech_agent, symbol, mode, stats)
                continue

            allowed_dir, _ = ShiftQuotaManager.can_dispatch(setup["direction"])
            if not allowed_dir:
                stats["quota_blocked"] += 1
                continue

            ShiftQuotaManager.record_dispatch(symbol, setup["direction"])
            quota = ShiftQuotaManager.get_status()
            shift_id = get_current_shift_id(get_tehran_datetime().hour)
            s_cnt = quota["shifts"][str(shift_id)]["count"]
            t_cnt = quota["total_dispatched"]
            dispatch_pump_dump_signal(setup, shift_id, s_cnt, t_cnt)
            stats["signals"] += 1
        time.sleep(0.15)

    print(f"[DONE] {stats}")


if __name__ == "__main__":
    main()
