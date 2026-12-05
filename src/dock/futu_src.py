"""Read-only Futu/Niuniu/moomoo connection via the local OpenD gateway.

SAFETY: this module only ever calls quote and *query* APIs. It never calls
place_order / modify_order / unlock_trade (enforced by tests/test_readonly.py).
"""
from __future__ import annotations

import socket
import threading

from futu import RET_OK, KLType, OpenQuoteContext, OpenSecTradeContext, SubType, TrdEnv, TrdMarket

PREFIXES = ("US.", "HK.", "SH.", "SZ.")


def is_futu_symbol(s: str) -> bool:
    return s.startswith(PREFIXES)


class FutuSource:
    def __init__(self, host: str = "127.0.0.1", port: int = 11111, markets: list[str] | None = None):
        self.host, self.port = host, port
        self.markets = markets or ["US", "HK"]
        self._quote: OpenQuoteContext | None = None
        self._lock = threading.Lock()
        self._subscribed: set[str] = set()
        self._ksubs: set[tuple[str, str]] = set()
        self.error: str | None = None

    def _probe(self) -> None:
        """Fail fast if OpenD isn't listening; the SDK would otherwise retry forever."""
        try:
            socket.create_connection((self.host, self.port), timeout=1).close()
        except OSError as e:
            raise ConnectionError(f"OpenD not reachable at {self.host}:{self.port}") from e

    def _ctx(self) -> OpenQuoteContext:
        self._probe()
        if self._quote is None:
            self._quote = OpenQuoteContext(host=self.host, port=self.port)
        return self._quote

    def _reset(self) -> None:
        self._ksubs.clear()
        if self._quote is not None:
            try:
                self._quote.close()
            finally:
                self._quote = None

    def quotes(self, symbols: list[str]) -> dict[str, dict]:
        with self._lock:
            try:
                q = self._ctx()
                new = [s for s in symbols if s not in self._subscribed]
                if new:
                    ret, msg = q.subscribe(new, [SubType.K_1M], subscribe_push=False)
                    if ret != RET_OK:
                        raise RuntimeError(msg)
                    self._subscribed.update(new)
                ret, snap = q.get_market_snapshot(symbols)
                if ret != RET_OK:
                    raise RuntimeError(snap)
                out: dict[str, dict] = {}
                for _, r in snap.iterrows():
                    code = r["code"]
                    last, prev = float(r["last_price"]), float(r["prev_close_price"])
                    spark: list[float] = []
                    ret, k = q.get_cur_kline(code, 90, KLType.K_1M)
                    if ret == RET_OK:
                        spark = [round(float(x), 4) for x in k["close"].tolist()]
                    out[code] = {
                        "symbol": code,
                        "name": str(r.get("name", "")),
                        "price": last,
                        "change": last - prev,
                        "pct": (last - prev) / prev * 100 if prev else 0.0,
                        "spark": spark,
                    }
                self.error = None
                return out
            except Exception as e:
                self.error = str(e)
                self._reset()
                self._subscribed.clear()
                raise

    def kline(self, symbol: str, ktype: str, num: int) -> list[list]:
        """Latest candles as [time, open, high, low, close, volume]; time is exchange-local."""
        with self._lock:
            q = self._ctx()
            if (symbol, ktype) not in self._ksubs:
                ret, msg = q.subscribe([symbol], [getattr(SubType, ktype)], subscribe_push=False)
                if ret != RET_OK:
                    raise RuntimeError(msg)
                self._ksubs.add((symbol, ktype))
            ret, k = q.get_cur_kline(symbol, num, getattr(KLType, ktype))
            if ret != RET_OK:
                raise RuntimeError(k)
            width = 10 if ktype in ("K_DAY", "K_WEEK", "K_MON", "K_YEAR") else 16
            return [[str(r.time_key)[:width], float(r.open), float(r.high), float(r.low), float(r.close), float(r.volume)]
                    for r in k.itertuples()]

    def snapshot(self, symbol: str) -> dict:
        with self._lock:
            ret, snap = self._ctx().get_market_snapshot([symbol])
            if ret != RET_OK:
                raise RuntimeError(snap)
            return snap.iloc[0].to_dict()

    def positions(self) -> dict:
        """Positions + P&L across configured markets (real account, read-only)."""
        self._probe()
        rows, totals = [], {"market_val": 0.0, "pl_val": 0.0}
        for m in self.markets:
            ctx = OpenSecTradeContext(
                filter_trdmarket=getattr(TrdMarket, m), host=self.host, port=self.port
            )
            try:
                ret, df = ctx.position_list_query(trd_env=TrdEnv.REAL)
                if ret != RET_OK:
                    raise RuntimeError(df)
                for _, r in df.iterrows():
                    if float(r["qty"]) == 0:
                        continue
                    cost, px = float(r["cost_price"]), float(r["nominal_price"])
                    row = {
                        "symbol": r["code"],
                        "name": str(r["stock_name"]),
                        "qty": float(r["qty"]),
                        "cost": cost,
                        "price": px,
                        "market_val": float(r["market_val"]),
                        "pl_val": float(r["pl_val"]),
                        "pl_pct": (px - cost) / cost * 100 if cost else 0.0,
                        "market": m,
                    }
                    rows.append(row)
                    totals["market_val"] += row["market_val"]
                    totals["pl_val"] += row["pl_val"]
            finally:
                ctx.close()
        rows.sort(key=lambda x: -abs(x["market_val"]))
        return {"positions": rows, "totals": totals}

    def close(self) -> None:
        self._reset()
