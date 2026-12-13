"""Trading signals with research.

A trigger (the fast average crossing the slow one) makes a bot look closer. Before buying,
the bot researches the stock: six checks, each worth points, adding up to a score out of 100.
It only buys when the score reaches `min_research_score`. Every check is written down, so you
can read why the bot bought (or skipped) a stock on your phone.

Pure functions: easy to test, and no network calls.
"""
from __future__ import annotations

from dataclasses import dataclass, field

import pandas as pd


@dataclass
class Signal:
    symbol: str
    action: str          # "buy" or "sell"
    price: float
    reason: str
    bot_id: int = -1
    score: int | None = None                         # research score out of 100 (buys)
    notes: list[str] = field(default_factory=list)   # one line per research check


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / period, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / period, adjust=False).mean()
    rs = gain / loss.replace(0, 1e-12)
    return 100 - 100 / (1 + rs)


def momentum(close: pd.Series, bars: int = 20) -> float:
    return float(close.iloc[-1] / close.iloc[-bars - 1] - 1) if len(close) > bars else 0.0


def research(bars: pd.DataFrame, params: dict, peer_momentum: float = 0.0) -> tuple[int, list[str]]:
    """Score a possible buy from 0 to 100, with a note per check (✓ passed, ✗ failed)."""
    close = bars["close"]
    price = float(close.iloc[-1])
    notes: list[str] = []
    score = 0

    def check(ok: bool, points: int, good: str, bad: str) -> None:
        nonlocal score
        score += points if ok else 0
        notes.append(("✓ " + good) if ok else ("✗ " + bad))

    # 1. Long-term trend: only buy stocks in an uptrend.
    n = params.get("trend_sma", 50)
    if len(close) >= n:
        sma = float(close.tail(n).mean())
        check(price > sma, 25, f"Above its {n}-bar average (uptrend)", f"Below its {n}-bar average (downtrend)")
    else:
        notes.append("✗ Not enough history for the long-term trend")

    # 2. Short-term trend strength: the fast average clearly above the slow one.
    f = float(close.tail(params["fast_sma"]).mean())
    s = float(close.tail(params["slow_sma"]).mean())
    gap = f / s - 1
    check(gap > 0.002, 15, f"Short-term trend up {gap:+.1%}", f"Short-term trend weak {gap:+.1%}")

    # 3. RSI in a healthy zone: rising, but not overheated.
    r = float(rsi(close, params["rsi_period"]).iloc[-1])
    check(45 <= r <= params["rsi_buy_max"], 15, f"RSI {r:.0f}: healthy momentum", f"RSI {r:.0f}: outside 45–{params['rsi_buy_max']}")

    # 4. Relative strength: beating the other stocks this bot watches.
    m = momentum(close)
    check(m > peer_momentum, 20, f"20-bar gain {m:+.1%} beats peers ({peer_momentum:+.1%})",
          f"20-bar gain {m:+.1%} trails peers ({peer_momentum:+.1%})")

    # 5. Volume confirmation: real buying interest behind the move.
    if "volume" in bars and len(bars) > 21:
        vol = bars["volume"]
        ratio = float(vol.tail(3).mean() / max(vol.iloc[-23:-3].mean(), 1))
        check(ratio >= params.get("min_volume_ratio", 1.1), 15, f"Volume {ratio:.1f}× normal: buyers stepping in",
              f"Volume {ratio:.1f}× normal: weak interest")
    else:
        notes.append("✗ No volume data")

    # 6. Volatility: avoid stocks that swing too wildly for small, steady gains.
    daily = float(close.pct_change().tail(20).std())
    check(daily <= params.get("max_daily_volatility", 0.03), 10, f"Calm enough ({daily:.1%} typical move)",
          f"Too jumpy ({daily:.1%} typical move)")

    return score, notes


def evaluate(symbol: str, bars: pd.DataFrame | pd.Series, params: dict, peer_momentum: float = 0.0) -> Signal | None:
    """Return a buy (if research passes) or sell signal when the averages cross."""
    if isinstance(bars, pd.Series):
        bars = pd.DataFrame({"close": bars})
    close = bars["close"]
    fast, slow = params["fast_sma"], params["slow_sma"]
    if len(close) < slow + 2:
        return None

    f = close.rolling(fast).mean()
    s = close.rolling(slow).mean()
    r = rsi(close, params["rsi_period"]).iloc[-1]
    price = float(close.iloc[-1])
    crossed_up = f.iloc[-2] <= s.iloc[-2] and f.iloc[-1] > s.iloc[-1]
    crossed_down = f.iloc[-2] >= s.iloc[-2] and f.iloc[-1] < s.iloc[-1]

    if crossed_up:
        score, notes = research(bars, params, peer_momentum)
        if score >= params.get("min_research_score", 60):
            return Signal(symbol, "buy", price, f"Research score {score}/100", score=score, notes=notes)
        return None
    if crossed_down and r > params["rsi_sell_min"]:
        return Signal(symbol, "sell", price, f"SMA{fast} crossed below SMA{slow}, RSI {r:.0f}",
                      notes=[f"✗ Short-term trend turned down (SMA{fast} under SMA{slow})"])
    return None
