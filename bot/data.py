"""Price data sources: Alpaca (paper/live) or a random-walk simulator (sim)."""
from __future__ import annotations

import os
import time
import zlib

import numpy as np
import pandas as pd


class SimData:
    """Random-walk prices and volumes per symbol; advances one bar per call."""

    def __init__(self, seed: int = 42, lookback: int = 80):
        self.seed = seed
        self.lookback = lookback
        self.state: dict[str, dict] = {}

    def _init(self, sym: str) -> dict:
        rng = np.random.default_rng(self.seed + zlib.crc32(sym.encode()))
        start = float(rng.uniform(20, 400))
        drift, vol = float(rng.normal(0.0004, 0.0008)), float(rng.uniform(0.01, 0.025))
        closes = list(start * np.cumprod(1 + rng.normal(drift, vol, self.lookback)))
        base_vol = float(rng.uniform(1e6, 2e7))
        volumes = list(base_vol * rng.lognormal(0, 0.35, self.lookback))
        return {"rng": rng, "drift": drift, "vol": vol, "base": base_vol, "close": closes, "volume": volumes}

    def get_bars(self, symbols: list[str]) -> dict[str, pd.DataFrame]:
        out = {}
        for sym in symbols:
            st = self.state.get(sym) or self._init(sym)
            r = st["rng"]
            move = r.normal(st["drift"], st["vol"])
            st["close"] = (st["close"] + [st["close"][-1] * (1 + move)])[-self.lookback:]
            # bigger moves come with bigger volume, like real markets
            st["volume"] = (st["volume"] + [st["base"] * r.lognormal(0, 0.35) * (1 + 25 * abs(move))])[-self.lookback:]
            self.state[sym] = st
            cl = np.array(st["close"])
            prev = np.concatenate([[cl[0]], cl[:-1]])
            # each day's high and low: a little beyond the open (yesterday's close) and the close
            wig = st["vol"] * 0.6 * np.abs(np.random.default_rng(len(cl) + zlib.crc32(sym.encode())).normal(1, .3, len(cl)))
            out[sym] = pd.DataFrame({"close": cl, "high": np.maximum(cl, prev) * (1 + wig),
                                     "low": np.minimum(cl, prev) * (1 - wig), "volume": st["volume"]})
        return out


IEX_SHARE = float(os.getenv("IEX_VOLUME_SHARE", "0.025"))   # IEX's share of US stock trading


class AlpacaData:
    """Fetches historical bars in batches (Alpaca accepts many symbols per request)."""

    BATCH = 100

    def __init__(self, api_key: str, secret_key: str, timeframe: str, lookback: int):
        from alpaca.data.historical import StockHistoricalDataClient

        self.client = StockHistoricalDataClient(api_key, secret_key)
        # Free Alpaca accounts get real-time prices from the IEX feed; SIP needs a paid plan.
        self.feed = os.getenv("ALPACA_DATA_FEED", "iex").strip().lower()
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

    def get_bars(self, symbols: list[str]) -> dict[str, pd.DataFrame]:
        from alpaca.data.requests import StockBarsRequest

        out: dict[str, pd.DataFrame] = {}
        for i in range(0, len(symbols), self.BATCH):
            batch = symbols[i : i + self.BATCH]
            for attempt in range(4):
                try:
                    from alpaca.data.enums import Adjustment, DataFeed
                    req = StockBarsRequest(
                        symbol_or_symbols=batch, timeframe=self.timeframe, start=self._start(),
                        feed=DataFeed(self.feed), adjustment=Adjustment.SPLIT,  # no fake crashes on stock splits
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
                g = g[["close", "high", "low", "volume"]].tail(self.lookback).reset_index(drop=True)
                if self.feed == "iex":
                    # The free IEX feed only counts trades on IEX, about 1/40 of all trading. Scale it up so the
                    # liquidity rule ("$20M traded a day") means the whole market, as it does in a backtest.
                    g["volume"] = g["volume"].astype(float) / IEX_SHARE
                out[sym] = g
        return out
