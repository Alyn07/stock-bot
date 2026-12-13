"""Trading signals with research.

A trigger (the fast average crossing the slow one) makes a bot look closer. Before buying,
the bot researches the stock: six checks, each worth points, adding up to a score out of 100.
It only buys when the score reaches `min_research_score`. Every check is written down, so you
can read why the bot bought (or skipped) a stock on your phone.

Pure functions: easy to test, and no network calls.
"""
from __future__ import annotations

import zlib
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
    setup: str | None = None                         # named chart setup that fired (buys)
    plan: dict | None = None                         # stop, target, time limit (buys)
    odds: dict | None = None                         # Time Machine results (buys)
    ai: list | None = None                           # second opinions from Claude / Grok (buys)


def _rp(x) -> float:
    x = float(x)
    return round(x, 2) if abs(x) >= 1 else float(f"{x:.4g}")


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Wilder-style RSI (same numbers as the pandas ewm version, about 10x faster)."""
    import numpy as np
    c = np.asarray(close, dtype=float)
    out = np.full(len(c), np.nan)
    if len(c) < 2:
        return pd.Series(out, index=close.index)
    d = np.diff(c)
    a = 1.0 / period
    g = l = 0.0
    first = True
    for i, x in enumerate(d, start=1):
        up, dn = (x, 0.0) if x > 0 else (0.0, -x)
        if first:
            g, l, first = up, dn, False
        else:
            g += a * (up - g); l += a * (dn - l)
        out[i] = 100 - 100 / (1 + g / (l if l else 1e-12))
    return pd.Series(out, index=close.index)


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


def stock_stats(bars: pd.DataFrame, params: dict, peer_momentum: float = 0.0) -> dict:
    """Everything the phone shows when you tap a stock: research score, checks and indicators."""
    close = bars["close"]
    out: dict = {"bars": len(close)}
    if len(close) < 2:
        return out
    price = float(close.iloc[-1])
    out.update(price=_rp(price), change_pct=round((price / float(close.iloc[-2]) - 1) * 100, 2),
               high=_rp(close.max()), low=_rp(close.min()),
               closes=[_rp(x) for x in close.tail(60)])
    if len(close) >= params["slow_sma"]:
        score, notes = research(bars, params, peer_momentum)
        f = float(close.tail(params["fast_sma"]).mean())
        s = float(close.tail(params["slow_sma"]).mean())
        out.update(score=score, notes=notes, rsi=round(float(rsi(close, params["rsi_period"]).iloc[-1]), 1),
                   sma_fast=_rp(f), sma_slow=_rp(s), trend="up" if f > s else "down",
                   momentum_pct=round(momentum(close) * 100, 2), peer_momentum_pct=round(peer_momentum * 100, 2),
                   volatility_pct=round(float(close.pct_change().tail(20).std()) * 100, 2))
        try:
            from .playbook import setups
            out["setups"] = [f"{x['name']}: {x['detail']}" for x in setups(bars)]
        except Exception:
            out["setups"] = []
        n = params.get("trend_sma", 50)
        if len(close) >= n:
            out["sma_long"] = _rp(close.tail(n).mean())
        if "volume" in bars and len(bars) > 21:
            vol = bars["volume"]
            out["volume_ratio"] = round(float(vol.tail(3).mean() / max(vol.iloc[-23:-3].mean(), 1)), 2)
    return out


def evaluate(symbol: str, bars: pd.DataFrame | pd.Series, params: dict, peer_momentum: float = 0.0,
             playbook: dict | None = None, market: dict | None = None) -> Signal | None:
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

    found = []
    if playbook and playbook.get("use_setups", True):
        from .playbook import setups
        found = setups(bars)
    if crossed_up or found:
        score, notes = research(bars, params, peer_momentum)
        if score < params.get("min_research_score", 60):
            return None
        setup = found[0] if found else None
        why = setup["name"] if setup else f"SMA{fast} crossed above SMA{slow}"
        notes = ([f"✓ Setup: {s['name']}: {s['detail']}" for s in found] or [f"✓ Trigger: SMA{fast} crossed above SMA{slow}"]) + notes
        sig = Signal(symbol, "buy", price, f"{why} · research {score}/100", score=score, notes=notes,
                     setup=setup["name"] if setup else None)
        if playbook is not None:
            from .playbook import exit_plan, time_machine
            sig.plan = exit_plan(bars, price, setup["key"] if setup else None, playbook)
            if market:   # the whole market's trend, this stock's momentum rank, how much it trades
                sig.plan.update(risk_on=market.get("risk_on"), mom_rank=market.get("rank", {}).get(symbol),
                                dollar_vol=market.get("dollar_vol", {}).get(symbol))
            sig.odds = time_machine(bars, sig.plan, n=int(playbook.get("replays", 10_000)),
                                    seed=zlib.crc32(symbol.encode()) & 0xFFFF,
                                    setup_key=setup["key"] if setup and playbook.get("tm_history", True) else None)
        return sig
    if crossed_down and r > params["rsi_sell_min"]:
        return Signal(symbol, "sell", price, f"SMA{fast} crossed below SMA{slow}, RSI {r:.0f}",
                      notes=[f"✗ Short-term trend turned down (SMA{fast} under SMA{slow})"])
    return None
