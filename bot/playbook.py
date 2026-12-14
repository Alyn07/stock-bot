"""The trading playbook: what a careful trader does before every buy.

  setups()        Chart Scanner   - named chart patterns: breakout, bull flag, oversold bounce
  exit_plan()     Exit Planner    - stop and target decided BEFORE buying, plus a time limit
  time_machine()  Time Machine    - replays the next days thousands of times from the stock's own
                                    past moves, and checks every past time the same setup fired
  size_by_risk()  Budget Manager  - shares = most you are willing to lose / risk per share
  pre_trade_checks() Risk Manager - PASS or BLOCK, with the reason, for every order

Pure functions on price bars (columns close, and when available high, low, volume): no network,
easy to test. Inspired by the free MIT-licensed day-trader-skill pack (github.com/Jakeschincariol),
reworked for a bot that holds stocks for days, on daily bars.

Not financial advice. The replays are a reality check built from the past, not a prediction.
"""
from __future__ import annotations

import math
from datetime import datetime, time as dtime
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from .strategy import rsi

ET = ZoneInfo("America/New_York")


def _hl(bars: pd.DataFrame) -> tuple[pd.Series, pd.Series, pd.Series]:
    c = bars["close"].astype(float)
    h = bars["high"].astype(float) if "high" in bars else c
    lo = bars["low"].astype(float) if "low" in bars else c
    return c, h, lo


def rp(x: float) -> float:
    """Round a price: cents normally, more digits for coins worth less than a dollar."""
    x = float(x)
    return round(x, 2) if abs(x) >= 1 else float(f"{x:.4g}")


def sig4(x: float) -> float:
    """A per-coin dollar amount kept to 4 significant digits, so coins worth a fraction of a cent don't round to 0."""
    x = float(x)
    return round(x, 4) if abs(x) >= 0.01 else float(f"{x:.4g}")


def atr(bars: pd.DataFrame, n: int = 14) -> float:
    """Average true range: how far the stock typically moves in one bar, in dollars."""
    c, h, lo = _hl(bars)
    prev = c.shift(1)
    tr = pd.concat([h - lo, (h - prev).abs(), (lo - prev).abs()], axis=1).max(axis=1).dropna()
    return float(tr.tail(n).mean()) if len(tr) else 0.0


# ---------------------------------------------------------------- Chart Scanner
SETUP_NAMES = {"pullback": "Pullback in an uptrend", "breakout": "20-day high breakout", "flag": "Bull flag", "bounce": "Oversold bounce"}


def setups(bars: pd.DataFrame) -> list[dict]:
    """Which named setups fire on the latest bar. Each: {key, name, detail}."""
    c, h, lo = _hl(bars)
    out: list[dict] = []
    if len(c) < 25:
        return out
    price, prev = float(c.iloc[-1]), float(c.iloc[-2])
    vol_ok = True
    if "volume" in bars and len(bars) > 21:
        v = bars["volume"].astype(float)
        vol_ok = float(v.iloc[-1]) >= 1.2 * max(float(v.iloc[-21:-1].mean()), 1)

    # Pullback in an uptrend (buy low): above its 50-day average, dipped 3-10% from its 20-day high with the 3-day RSI
    # under 25 (oversold), and today closed above yesterday's high - buyers are back. Buying dips in an uptrend
    # has historically beaten buying after a run-up (Connors & Alvarez); treat it as a tilt, not a promise.
    if len(c) >= 50:
        hi20, sma50 = float(h.iloc[-20:].max()), float(c.tail(50).mean())
        dip = 1 - float(lo.iloc[-6:].min()) / hi20
        r3 = rsi(c, 3)   # short-term RSI: deeply oversold during the dip
        if price > sma50 and .03 <= dip <= .10 and float(r3.iloc[-5:-1].min()) < 25 and price > float(h.iloc[-2]) and price < hi20:
            out.append({"key": "pullback", "name": SETUP_NAMES["pullback"],
                        "detail": f"{dip:.0%} dip from its 20-day high in an uptrend, turning back up"})

    # Breakout: closes above the highest high of the 20 bars before, on above-normal volume.
    top = float(h.iloc[-21:-1].max())
    if price > top and vol_ok:
        out.append({"key": "breakout", "name": SETUP_NAMES["breakout"],
                    "detail": f"closed {price / top - 1:.1%} above the 20-day high ({top:.2f})"})

    # Bull flag: a strong run up (the pole), a short gentle pullback (the flag), then up again.
    win = c.iloc[-13:-1]
    p = int(np.argmax(win.values))
    peak = float(win.iloc[p])
    bars_since = len(win) - 1 - p
    if 2 <= bars_since <= 7:
        at = len(c) - 13 + p                                   # where the peak is
        base = float(c.iloc[max(0, at - 10):at].min()) if at > 0 else peak
        pole = peak / base - 1 if base > 0 else 0
        dip = 1 - float(win.iloc[p:].min()) / peak
        if pole >= 0.08 and 0.015 <= dip <= 0.08 and price > float(h.iloc[-2]) and price < peak * 1.02:
            out.append({"key": "flag", "name": SETUP_NAMES["flag"],
                        "detail": f"ran up {pole:.0%}, rested {dip:.1%} for {bars_since} days, turning up again"})

    # Oversold bounce: RSI was under 30 in the last week, and today closed above yesterday's high.
    r = rsi(c, 14)
    if float(r.iloc[-6:-1].min()) < 30 and price > float(h.iloc[-2]) and price > prev * 1.005:
        out.append({"key": "bounce", "name": SETUP_NAMES["bounce"],
                    "detail": f"RSI hit {float(r.iloc[-6:-1].min()):.0f} (oversold) and today closed above yesterday's high"})
    return out


# ---------------------------------------------------------------- Exit Planner
def exit_plan(bars: pd.DataFrame, entry: float, setup_key: str | None, limits: dict) -> dict:
    """Stop, target and time limit, decided before buying.
    The stop goes where the chart says the idea is wrong; the target is reward_risk times that risk."""
    c, h, lo = _hl(bars)
    a = atr(bars) or entry * 0.02
    if setup_key == "pullback":
        stop = float(lo.iloc[-6:].min()) - 0.15 * a       # under the low of the dip
    elif setup_key == "flag":
        stop = float(lo.iloc[-6:].min()) - 0.1 * a        # under the flag
    elif setup_key == "bounce":
        stop = float(lo.iloc[-6:].min()) - 0.1 * a        # under the low it bounced from
    else:
        stop = entry - 1.5 * a                            # breakout / crossover: 1.5 typical days
    lo_pct, hi_pct = limits.get("min_stop_pct", 0.015), limits.get("stop_loss_pct", 0.04) * 2
    stop = min(max(stop, entry * (1 - hi_pct)), entry * (1 - lo_pct))   # not too tight, not too loose
    risk = entry - stop
    rr = float(limits.get("reward_risk", 1.5))
    return {"entry": rp(entry), "stop": rp(stop), "target": rp(entry + rr * risk),
            "risk_per_share": sig4(risk), "reward_risk": rr,
            "max_days": int(limits.get("max_hold_days", 10)), "atr": sig4(a),
            **stretch(bars),
            "why": f"stop {risk / entry:.1%} below ({'under the pattern' if setup_key in ('flag', 'bounce') else '1.5× the daily range'}), "
                   f"target {rr:g}× the risk"}


def stretch(bars: pd.DataFrame) -> dict:
    """How far the stock has already run: distance above its 10-day average in typical daily ranges, RSI,
    and today's move. Big numbers mean buying now would be chasing."""
    c = bars["close"].astype(float)
    a = atr(bars) or float(c.iloc[-1]) * .02
    return {"stretch_atr": round((float(c.iloc[-1]) - float(c.tail(10).mean())) / a, 2),
            "rsi": round(float(rsi(c, 14).iloc[-1]), 1),
            "day_change": round(float(c.iloc[-1] / c.iloc[-2] - 1), 4) if len(c) > 1 else 0.0}


def market_context(all_bars: dict, benchmark: str) -> dict:
    """What every buy decision should know about the whole market, worked out once per scan:
    - risk_on: the benchmark (SPY for stocks, BTC for crypto) is above its 200-day average. Momentum
      strategies crash in falling markets (Daniel & Moskowitz); this filter historically cut big drawdowns (Faber).
    - momentum rank of every symbol: 6-month return skipping the last month (Jegadeesh & Titman), as a
      percentile of everything scanned (1.0 = strongest).
    - average dollar volume over 20 days (liquidity)."""
    out = {"risk_on": None, "rank": {}, "dollar_vol": {}}
    b = all_bars.get(benchmark)
    if b is not None and len(b) >= 200:
        c = b["close"].astype(float)
        out["risk_on"] = bool(float(c.iloc[-1]) > float(c.tail(200).mean()))
    moms = {}
    for sym, df in all_bars.items():
        c = df["close"].astype(float)
        if len(c) >= 130:
            moms[sym] = float(c.iloc[-22] / c.iloc[-127] - 1)
        if "volume" in df and len(df) >= 20:
            out["dollar_vol"][sym] = float((c.tail(20) * df["volume"].astype(float).tail(20)).mean())
    order = sorted(moms, key=moms.get)
    n = max(1, len(order) - 1)
    out["rank"] = {s: i / n for i, s in enumerate(order)}
    return out


# ---------------------------------------------------------------- Time Machine
def _first_hit(lows: np.ndarray, highs: np.ndarray, stop: float, target: float) -> np.ndarray:
    """Per path: 1 = target first, -1 = stop first, 0 = neither. Lows/highs: (paths, days).
    If one day touches both, count the stop (the honest, cautious choice)."""
    hit_s, hit_t = lows <= stop, highs >= target
    big = lows.shape[1] + 1
    ds = np.where(hit_s.any(1), hit_s.argmax(1), big)
    dt = np.where(hit_t.any(1), hit_t.argmax(1), big)
    return np.where((ds == big) & (dt == big), 0, np.where(ds <= dt, -1, 1))


def time_machine(bars: pd.DataFrame, plan: dict, n: int = 10_000, seed: int = 7,
                 setup_key: str | None = None) -> dict:
    """Replay the next `max_days` days n times, each day drawn from the stock's own recent days
    (its moves, highs and lows relative to the day before). Then re-run the same setup on the
    stock's real history. Returns the odds of target first / stop first / neither."""
    c, h, lo = _hl(bars)
    days = plan["max_days"]
    entry, stop, target = plan["entry"], plan["stop"], plan["target"]
    prev = c.shift(1)
    rel = pd.DataFrame({"c": c / prev, "h": h / prev, "l": lo / prev}).dropna().tail(250)
    out: dict = {"replays": 0}
    if len(rel) >= 20 and entry > 0:
        rng = np.random.default_rng(seed)
        idx = rng.integers(0, len(rel), size=(n, days))
        rc, rh, rl = (rel[k].to_numpy()[idx] for k in ("c", "h", "l"))
        closes = entry * np.cumprod(rc, axis=1)
        before = np.concatenate([np.full((n, 1), entry), closes[:, :-1]], axis=1)
        res = _first_hit(before * rl, before * rh, stop, target)
        out.update(replays=n, days=days, target_first=round(float((res == 1).mean()) * 100, 1),
                   stop_first=round(float((res == -1).mean()) * 100, 1),
                   neither=round(float((res == 0).mean()) * 100, 1),
                   median_end_pct=round(float(np.median(closes[:, -1]) / entry * 100 - 100), 2))
    # The same rule on the stock's real past: every day the setup fired, what happened next.
    if setup_key:
        stop_pct, tgt_pct = 1 - stop / entry, target / entry - 1
        fired = tgt = stp = 0
        for i in range(30, len(c) - 1):
            if not any(s["key"] == setup_key for s in setups(bars.iloc[: i + 1])):
                continue
            e = float(c.iloc[i])
            fut_l, fut_h = lo.iloc[i + 1: i + 1 + days].to_numpy(), h.iloc[i + 1: i + 1 + days].to_numpy()
            r = int(_first_hit(fut_l[None, :], fut_h[None, :], e * (1 - stop_pct), e * (1 + tgt_pct))[0])
            fired += 1
            tgt += r == 1
            stp += r == -1
        out["history"] = {"fired": fired, "target": tgt, "stop": stp, "neither": fired - tgt - stp}
    if out["replays"]:
        t, s = out["target_first"], out["stop_first"]
        out["verdict"] = ("good odds" if t >= s * 1.3 else "close to a coin flip" if t >= s * 0.8 else "poor odds")
    return out


# ---------------------------------------------------------------- Budget Manager
def size_by_risk(budget: float, plan: dict, limits: dict) -> tuple[float, str]:
    """Most shares such that hitting the stop loses at most max_loss_per_trade_pct of the budget."""
    max_loss = budget * float(limits.get("max_loss_per_trade_pct", 0.005))
    rps = plan["risk_per_share"]
    if rps <= 0:
        return 0.0, "no risk per share"
    return max_loss / rps, f"${max_loss:,.2f} max loss ÷ ${rps:.2f} risk per share"


# ---------------------------------------------------------------- Risk Manager
def in_entry_window(now: datetime | None = None, open_buffer_min: int = 15, close_buffer_min: int = 15) -> bool:
    """Not in the wild first minutes after the open, nor the last minutes before the close (ET)."""
    t = (now or datetime.now(ET)).astimezone(ET).time()
    start = (datetime.combine(datetime.today(), dtime(9, 30)) + pd.Timedelta(minutes=open_buffer_min)).time()
    end = (datetime.combine(datetime.today(), dtime(16, 0)) - pd.Timedelta(minutes=close_buffer_min)).time()
    return start <= t <= end


def pre_trade_checks(*, qty: float, plan: dict, odds: dict | None, limits: dict, budget: float,
                     buys_today: int, halted: bool, check_window: bool, now: datetime | None = None) -> list[dict]:
    """Every rule, PASS or BLOCK, with the numbers. The order goes through only if all pass."""
    checks = []

    def add(name: str, ok: bool, detail: str) -> None:
        checks.append({"name": name, "ok": bool(ok), "detail": detail})

    max_loss = budget * float(limits.get("max_loss_per_trade_pct", 0.005))
    loss = qty * plan["risk_per_share"]
    add("Max loss per trade", loss <= max_loss + 0.01, f"${loss:,.2f} at the stop (limit ${max_loss:,.2f})")
    add("Daily loss limit", not halted, "not hit" if not halted else "hit today: no new buys")
    mt = int(limits.get("max_trades_per_day", 20))
    add("Trades per day", buys_today < mt, f"{buys_today} of {mt} today")
    rr = (plan["target"] - plan["entry"]) / plan["risk_per_share"] if plan["risk_per_share"] else 0
    need = float(limits.get("min_reward_risk", 1.5))
    add("Reward to risk", rr >= need - 0.02, f"{rr:.1f} to 1 (need {need:g})")   # cents rounding
    if "stretch_atr" in plan:   # buy low: never chase a stock that has already run
        ms, mr, md = float(limits.get("max_stretch_atr", 2.0)), float(limits.get("max_rsi", 75)), float(limits.get("max_day_gain", .05))
        ok = plan["stretch_atr"] <= ms and plan["rsi"] <= mr and plan["day_change"] <= md
        add("Not chasing", ok, f"{plan['stretch_atr']:.1f}× daily range above its 10-day average (max {ms:g}), "
                               f"RSI {plan['rsi']:.0f} (max {mr:g}), today {plan['day_change']:+.1%} (max {md:+.0%})")
    if plan.get("risk_on") is not None and limits.get("require_market_uptrend", True):
        bench = limits.get("benchmark_name", "the S&P 500")
        add("Market trend", plan["risk_on"], f"{bench} {'above' if plan['risk_on'] else 'below'} its 200-day average"
            + ("" if plan["risk_on"] else ": no new buys in a falling market"))
    if plan.get("mom_rank") is not None:
        need = float(limits.get("min_momentum_rank", 0.6))
        add("Momentum rank", plan["mom_rank"] >= need - 1e-9,
            f"stronger than {plan['mom_rank']:.0%} of the market over 6 months (need {need:.0%})")
    if plan.get("dollar_vol") is not None and float(limits.get("min_dollar_volume", 0)) > 0:
        need = float(limits["min_dollar_volume"])
        add("Liquidity", plan["dollar_vol"] >= need, f"${plan['dollar_vol'] / 1e6:,.0f}M traded a day (need ${need / 1e6:,.0f}M)")
    if check_window:
        add("Entry window", in_entry_window(now), "9:45 AM – 3:45 PM ET")
    if odds and odds.get("replays"):
        edge = float(limits.get("min_odds_edge", 0.75))
        t, s = odds["target_first"], odds["stop_first"]
        add("Time Machine odds", t >= s * edge, f"target first {t:.0f}% vs stop first {s:.0f}%")
    return checks
