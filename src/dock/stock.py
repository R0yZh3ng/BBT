"""Candles and key statistics for one symbol: Futu OpenD when reachable, else Yahoo."""
from __future__ import annotations

import math
import threading
import time

import yfinance as yf

from .futu_src import FutuSource, is_futu_symbol
from .quotes import to_yahoo

# tf -> (Futu KLType/SubType name, bars to ask Futu for, Yahoo period, Yahoo interval)
TIMEFRAMES = {
    "time": ("K_1M", 1000, "5d", "1m"),
    "5d": ("K_5M", 500, "5d", "5m"),
    "day": ("K_DAY", 750, "3y", "1d"),
    "week": ("K_WEEK", 600, "10y", "1wk"),
    "month": ("K_MON", 400, "max", "1mo"),
    "year": ("K_YEAR", 100, "max", "1mo"),
    "1m": ("K_1M", 1000, "5d", "1m"),
    "5m": ("K_5M", 1000, "1mo", "5m"),
    "15m": ("K_15M", 1000, "1mo", "15m"),
    "30m": ("K_30M", 800, "1mo", "30m"),
    "60m": ("K_60M", 800, "6mo", "60m"),
}
SESSION_MINUTES = {"US": 390, "HK": 330, "SH": 240, "SZ": 240}

# our name -> (Futu snapshot column, Yahoo info key)
STATS = {
    "price": ("last_price", "regularMarketPrice"),
    "prev_close": ("prev_close_price", "regularMarketPreviousClose"),
    "open": ("open_price", "regularMarketOpen"),
    "high": ("high_price", "regularMarketDayHigh"),
    "low": ("low_price", "regularMarketDayLow"),
    "volume": ("volume", "regularMarketVolume"),
    "turnover": ("turnover", None),
    "turnover_rate": ("turnover_rate", None),
    "avg_price": ("avg_price", None),
    "amplitude": ("amplitude", None),
    "volume_ratio": ("volume_ratio", None),
    "avg_volume": (None, "averageVolume"),
    "market_cap": ("total_market_val", "marketCap"),
    "float_cap": ("circular_market_val", None),
    "shares": ("issued_shares", "sharesOutstanding"),
    "pe_ttm": ("pe_ttm_ratio", "trailingPE"),
    "pe": ("pe_ratio", "forwardPE"),
    "pb": ("pb_ratio", "priceToBook"),
    "eps": (None, "trailingEps"),
    "div_yield": ("dividend_ratio_ttm", "dividendYield"),
    "beta": (None, "beta"),
    "high52": ("highest52weeks_price", "fiftyTwoWeekHigh"),
    "low52": ("lowest52weeks_price", "fiftyTwoWeekLow"),
    "bid": ("bid_price", "bid"),
    "ask": ("ask_price", "ask"),
    "bid_size": ("bid_vol", "bidSize"),
    "ask_size": ("ask_vol", "askSize"),
    "lot": ("lot_size", None),
    "pre_price": ("pre_price", "preMarketPrice"),
    "after_price": ("after_price", "postMarketPrice"),
}


def _num(x) -> float | None:
    try:
        f = float(x)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def yearly(bars: list[list]) -> list[list]:
    out: list[list] = []
    for t, o, h, l, c, v in bars:
        if out and out[-1][0][:4] == t[:4]:
            y = out[-1]
            y[0], y[2], y[3], y[4], y[5] = t, max(y[2], h), min(y[3], l), c, y[5] + v
        else:
            out.append([t, o, h, l, c, v])
    return out


def trim(bars: list[list], tf: str) -> list[list]:
    """Intraday views show only the latest 1 or 5 trading days."""
    days = {"time": 1, "5d": 5}.get(tf)
    if not days:
        return bars
    keep = set(sorted({b[0][:10] for b in bars})[-days:])
    return [b for b in bars if b[0][:10] in keep]


def yahoo_bars(symbol: str, tf: str) -> list[list]:
    _, _, period, interval = TIMEFRAMES[tf]
    df = yf.Ticker(to_yahoo(symbol)).history(period=period, interval=interval, auto_adjust=False)
    fmt = "%Y-%m-%d %H:%M" if interval.endswith("m") else "%Y-%m-%d"
    out = []
    for ts, r in df.iterrows():
        ohlc = [_num(r[k]) for k in ("Open", "High", "Low", "Close")]
        if None not in ohlc:
            out.append([ts.strftime(fmt), *(round(x, 4) for x in ohlc), _num(r["Volume"]) or 0])
    return yearly(out) if tf == "year" else out


def yahoo_stats(symbol: str) -> dict:
    info = yf.Ticker(to_yahoo(symbol)).info
    out = {k: _num(info.get(y)) if y else None for k, (_, y) in STATS.items()}
    return {**out, "name": info.get("longName") or info.get("shortName") or "", "currency": info.get("currency") or ""}


def futu_stats(row: dict) -> dict:
    out = {k: _num(row.get(f)) if f else None for k, (f, _) in STATS.items()}
    for k in out:  # OpenD reports "not applicable" as 0
        if out[k] == 0 and k not in ("volume", "turnover", "turnover_rate", "amplitude"):
            out[k] = None
    return {**out, "name": str(row.get("name", "")), "currency": ""}


class StockData:
    """Short-lived cache so an open chart can refresh often without hammering the source."""

    def __init__(self, futu: FutuSource | None):
        self.futu = futu
        self._cache: dict[tuple, tuple[float, dict]] = {}
        self._lock = threading.Lock()

    def _cached(self, key: tuple, make) -> dict:
        with self._lock:
            hit = self._cache.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        value, ttl = make()
        with self._lock:
            if len(self._cache) > 200:
                self._cache.clear()
            self._cache[key] = (time.monotonic() + ttl, value)
        return value

    def chart(self, symbol: str, tf: str) -> dict:
        def make():
            bars, source, error = [], "yahoo", None
            if self.futu and is_futu_symbol(symbol):
                try:
                    bars, source = self.futu.kline(symbol, TIMEFRAMES[tf][0], TIMEFRAMES[tf][1]), "futu"
                except Exception as e:
                    error = str(e)
            if not bars:
                bars, source = yahoo_bars(symbol, tf), "yahoo"
            slots = SESSION_MINUTES.get(symbol[:2]) if tf == "time" and is_futu_symbol(symbol) else None
            ttl = 3 if source == "futu" else (15 if tf == "time" or tf.endswith("m") else 60)
            return {"symbol": symbol, "tf": tf, "source": source, "futu_error": error,
                    "slots": slots, "bars": trim(bars, tf)[-1500:]}, ttl if bars else 5
        return self._cached(("chart", symbol, tf), make)

    def stats(self, symbol: str) -> dict:
        def make():
            if self.futu and is_futu_symbol(symbol):
                try:
                    return {**futu_stats(self.futu.snapshot(symbol)), "source": "futu"}, 3
                except Exception:
                    pass
            return {**yahoo_stats(symbol), "source": "yahoo"}, 30
        return self._cached(("stats", symbol), make)
