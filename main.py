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
