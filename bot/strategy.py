"""Signal logic: SMA crossover with an RSI filter. Pure functions, easy to test."""
from __future__ import annotations

from dataclasses import dataclass

import pandas as pd


@dataclass
class Signal:
    symbol: str
    action: str          # "buy" or "sell"
    price: float
    reason: str
    bot_id: int = -1


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    rs = gain / loss.replace(0, 1e-12)
    return 100 - 100 / (1 + rs)


def evaluate(symbol: str, close: pd.Series, params: dict) -> Signal | None:
    """Return a buy/sell signal when the fast SMA crosses the slow SMA."""
    fast, slow = params["fast_sma"], params["slow_sma"]
    if len(close) < slow + 2:
        return None

    f = close.rolling(fast).mean()
    s = close.rolling(slow).mean()
    r = rsi(close, params["rsi_period"]).iloc[-1]
    price = float(close.iloc[-1])

    crossed_up = f.iloc[-2] <= s.iloc[-2] and f.iloc[-1] > s.iloc[-1]
    crossed_down = f.iloc[-2] >= s.iloc[-2] and f.iloc[-1] < s.iloc[-1]

    if crossed_up and r < params["rsi_buy_max"]:
        return Signal(symbol, "buy", price, f"SMA{fast} crossed above SMA{slow}, RSI {r:.0f}")
    if crossed_down and r > params["rsi_sell_min"]:
        return Signal(symbol, "sell", price, f"SMA{fast} crossed below SMA{slow}, RSI {r:.0f}")
    return None
