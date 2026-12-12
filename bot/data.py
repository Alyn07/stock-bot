"""Price data sources: Alpaca (paper/live) or a random-walk simulator (sim)."""
from __future__ import annotations

import time
import zlib

import numpy as np
import pandas as pd


class SimData:
    """Deterministic random-walk prices per symbol; advances one bar per call."""

    def __init__(self, seed: int = 42, lookback: int = 60):
        self.seed = seed
        self.lookback = lookback
        self.series: dict[str, list[float]] = {}

    def _init(self, sym: str) -> list[float]:
        rng = np.random.default_rng(self.seed + zlib.crc32(sym.encode()))
        start = float(rng.uniform(20, 400))
        rets = rng.normal(0.0003, 0.02, self.lookback)
        return list(start * np.cumprod(1 + rets))

    def get_closes(self, symbols: list[str]) -> dict[str, pd.Series]:
        out = {}
        for sym in symbols:
            s = self.series.get(sym) or self._init(sym)
            rng = np.random.default_rng(self.seed + zlib.crc32(sym.encode()) + len(s))
            s.append(s[-1] * (1 + rng.normal(0.0003, 0.02)))
            self.series[sym] = s[-self.lookback:]
            out[sym] = pd.Series(self.series[sym])
        return out


class AlpacaData:
    """Fetches historical bars in batches (Alpaca accepts many symbols per request)."""

    BATCH = 100

    def __init__(self, api_key: str, secret_key: str, timeframe: str, lookback: int):
        from alpaca.data.historical import StockHistoricalDataClient

        self.client = StockHistoricalDataClient(api_key, secret_key)
        self.timeframe = self._tf(timeframe)
        self.timeframe_str = timeframe
        self.lookback = lookback

    @staticmethod
    def _tf(s: str):
        from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

        units = {"Min": TimeFrameUnit.Minute, "Hour": TimeFrameUnit.Hour, "Day": TimeFrameUnit.Day}
        for suffix, unit in units.items():
            if s.endswith(suffix):
                return TimeFrame(int(s[: -len(suffix)] or 1), unit)
        raise ValueError(f"Unknown timeframe {s}")

    def _start(self) -> pd.Timestamp:
        # Over-fetch calendar time so we get `lookback` trading bars.
        tf = self.timeframe_str
        mult = int("".join(c for c in tf if c.isdigit()) or 1)
        if tf.endswith("Day"):
            delta = pd.Timedelta(days=self.lookback * mult * 1.6 + 10)
        elif tf.endswith("Hour"):
            delta = pd.Timedelta(hours=self.lookback * mult * 4 + 72)
        else:
            delta = pd.Timedelta(minutes=self.lookback * mult * 4 + 3 * 24 * 60)
        return pd.Timestamp.now(tz="UTC") - delta

    def get_closes(self, symbols: list[str]) -> dict[str, pd.Series]:
        from alpaca.data.requests import StockBarsRequest

        out: dict[str, pd.Series] = {}
        for i in range(0, len(symbols), self.BATCH):
            batch = symbols[i : i + self.BATCH]
            for attempt in range(4):
                try:
                    req = StockBarsRequest(
                        symbol_or_symbols=batch, timeframe=self.timeframe, start=self._start()
                    )
                    df = self.client.get_stock_bars(req).df
                    break
                except Exception:
                    if attempt == 3:
                        raise
                    time.sleep(2 ** attempt)  # rate limit / network backoff
            if df.empty:
                continue
            for sym, g in df.groupby(level="symbol"):
                out[sym] = g["close"].tail(self.lookback).reset_index(drop=True)
        return out
