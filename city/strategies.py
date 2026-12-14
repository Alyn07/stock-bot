"""The two strategies from the video: the OG strategy and the trending strategy.

Each one looks at a symbol's 1-minute indicators and answers three things every minute:
  * which way it is leaning (call or put),
  * how "charged" it is (0 to 1: how close it is to firing),
  * whether it fires now, and why (the text on the Signal Scanner).

OG (EMA50 cross): fires a call when price closes back above the 50-minute EMA, a put when it
closes below, but only when VWAP agrees, the crossing bar has real size, and the EMA had not been
crossed in the last few minutes (that filters out chop).

TREND (trend pullback): needs the 9 > 21 > 50 EMA stack sloping one way with price on the right
side of VWAP, then waits for a pullback to the 21 EMA and fires when price takes back the 9 EMA and
the previous bar's high (low, for puts).
"""
from __future__ import annotations

from dataclasses import dataclass

from .indicators import Series


@dataclass
class Signal:
    side: str = "C"          # "C" call or "P" put: the way it is leaning
    charge: float = 0.0      # 0..1
    fire: bool = False
    detail: str = ""         # Signal Scanner headline


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return max(lo, min(hi, x))


def _arrow(side: str) -> str:
    return "▲ CALL" if side == "C" else "▼ PUT"


def og_signal(s: Series, p: dict) -> Signal:
    c, prev = s.closes[-1], s.closes[-2]
    e, e_prev = s.ema50.value, s.ema50_hist[-2]
    atr = max(s.atr.value or 0.0, 1e-6)
    vw = s.vwap.value
    dist = (c - e) / atr

    crossed_up = prev <= e_prev and c > e
    crossed_dn = prev >= e_prev and c < e

    if crossed_up or crossed_dn:
        side = "C" if crossed_up else "P"
        body = abs(c - prev) / atr
        vwap_ok = c > vw if side == "C" else c < vw
        quiet = _no_cross_within(s, p.get("whipsaw_bars", 8))
        slope = (e - s.ema50_hist[-6]) / atr if len(s.ema50_hist) >= 6 else 0.0
        slope_ok = slope > -p.get("max_counter_slope", 0.08) if side == "C" else slope < p.get("max_counter_slope", 0.08)
        ok = vwap_ok and quiet and slope_ok and body >= p.get("min_body_atr", 0.25)
        why = "EMA50 cross " + _arrow(side)
        if not ok:
            miss = ("VWAP disagrees" if not vwap_ok else "chop: crossed recently" if not quiet
                    else "EMA50 sloping against" if not slope_ok else "weak bar")
            return Signal(side, 0.9, False, f"{why} · skipped, {miss}")
        return Signal(side, 1.0, True, f"{why} · {body:.2f} ATR bar")

    # Not crossing this minute: lean toward the cross that would come next
    side = "C" if c < e else "P"
    charge = _clamp(1.0 - abs(dist) / p.get("charge_atr", 3.0))
    vwap_ok = (side == "C" and e > vw) or (side == "P" and e < vw)   # crossing would land on VWAP's right side
    if not vwap_ok:
        charge *= 0.6
    return Signal(side, charge, False, f"EMA50 cross {_arrow(side)} · {abs(dist):.2f} ATR away")


def _no_cross_within(s: Series, bars: int) -> bool:
    cl, em = s.closes, s.ema50_hist
    n = min(bars, len(cl) - 2)
    for i in range(2, n + 2):
        a_above = cl[-i] > em[-i]
        b_above = cl[-i - 1] > em[-i - 1]
        if a_above != b_above:
            return False
    return True


def trend_signal(s: Series, p: dict) -> Signal:
    c = s.closes[-1]
    e9, e21, e50 = s.ema9.value, s.ema21.value, s.ema50.value
    atr = max(s.atr.value or 0.0, 1e-6)
    vw = s.vwap.value
    look = p.get("slope_bars", 10)
    slope = (e50 - s.ema50_hist[-look]) / atr if len(s.ema50_hist) >= look else 0.0
    min_slope = p.get("min_slope_atr", 0.10)
    pull = p.get("pullback_bars", 6)
    near = p.get("pullback_atr", 0.25)

    up_stack, dn_stack = e9 > e21 > e50, e9 < e21 < e50
    side = "C" if (up_stack or (not dn_stack and c >= e50)) else "P"
    sign = 1 if side == "C" else -1

    stack = up_stack if side == "C" else dn_stack
    vwap_ok = (c - vw) * sign > 0
    slope_ok = slope * sign > min_slope
    if side == "C":
        pulled = min(s.lows[-pull - 1:-1]) <= e21 + near * atr
        trigger = c > e9 and c > s.highs[-2]
    else:
        pulled = max(s.highs[-pull - 1:-1]) >= e21 - near * atr
        trigger = c < e9 and c < s.lows[-2]

    charge = 0.30 * stack + 0.20 * vwap_ok + 0.20 * _clamp(slope * sign / (2 * min_slope)) + 0.30 * pulled
    if stack and vwap_ok and slope_ok and pulled and trigger:
        return Signal(side, 1.0, True, f"trend {_arrow(side)} · pullback to EMA21 reclaimed")
    if stack and vwap_ok and slope_ok and pulled:
        return Signal(side, min(charge, 0.95), False, f"trend {_arrow(side)} · pulled back, waiting to reclaim EMA9")
    if stack and vwap_ok and slope_ok:
        return Signal(side, charge, False, f"trend {_arrow(side)} · waiting for a pullback to EMA21")
    missing = "EMA stack" if not stack else "VWAP side" if not vwap_ok else "slope"
    return Signal(side, charge, False, f"trend {_arrow(side)} · no trend yet ({missing})")


STRATEGIES = {"og": og_signal, "trend": trend_signal}
