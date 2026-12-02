"""Background pollers. Futu symbols (US.NVDA, HK.00700) use OpenD when it is
reachable and fall back to Yahoo; anything else (e.g. BTC-USD) uses Yahoo."""
from __future__ import annotations

import threading
import time
from typing import Callable

import yfinance as yf

from .futu_src import FutuSource, is_futu_symbol


def to_yahoo(s: str) -> str:
    if s.startswith("US."):
        return s[3:]
    if s.startswith("HK."):
        return s[3:].lstrip("0").zfill(4) + ".HK"
    if s.startswith("SH."):
        return s[3:] + ".SS"
    if s.startswith("SZ."):
        return s[3:] + ".SZ"
    return s


def yahoo_fetch(symbols: list[str]) -> dict[str, dict]:
    ymap = {to_yahoo(s): s for s in symbols}
    ys = list(ymap)
    df = yf.download(ys, period="1d", interval="5m", group_by="ticker",
                     progress=False, threads=True, prepost=True, auto_adjust=False)
    out: dict[str, dict] = {}
    for y, orig in ymap.items():
        try:
            sub = df[y] if (hasattr(df.columns, "levels") and y in df.columns.get_level_values(0)) else df
            closes = sub["Close"].dropna()
            if closes.empty:
                continue
            pc = yf.Ticker(y).fast_info.get("previousClose") or float(closes.iloc[0])
            last = float(closes.iloc[-1])
            out[orig] = {"symbol": orig, "name": "", "price": last, "change": last - pc,
                         "pct": (last - pc) / pc * 100,
                         "spark": [round(float(x), 4) for x in closes.tolist()]}
        except Exception:
            continue
    return out


class QuoteFeed:
    def __init__(self, symbols: list[str], futu: FutuSource | None):
        self.symbols, self.futu = symbols, futu
        self.source = "yahoo"

    def __call__(self) -> dict[str, dict]:
        return self.fetch(list(self.symbols))

    def fetch(self, symbols: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        rest = list(symbols)
        if self.futu:
            fs = [s for s in symbols if is_futu_symbol(s)]
            try:
                if fs:
                    out.update(self.futu.quotes(fs))
                    rest = [s for s in symbols if s not in out]
                    self.source = "futu"
            except Exception:
                self.source = "yahoo"
        if rest:
            out.update(yahoo_fetch(rest))
        return out


class Poller:
    """Runs fn() every `every` seconds; keeps last good result."""

    def __init__(self, fn: Callable[[], object], every: float):
        self.fn, self.every = fn, every
        self.data: object | None = None
        self.updated = 0.0
        self.error: str | None = None
        self._stop = threading.Event()

    def poll_once(self) -> None:
        try:
            self.data = self.fn()
            self.updated, self.error = time.time(), None
        except Exception as e:
            self.error = str(e)

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.poll_once()
            self._stop.wait(self.every)
