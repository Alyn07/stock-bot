"""Option contracts and prices.

Replays price options with Black-Scholes from the underlying's 1-minute bars (or with real
historical option bars when the data feed has them). Live trading uses real quotes from the broker.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date

MINUTES_PER_YEAR = 252 * 390          # trading-time convention: intraday decay happens in market minutes


def _ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_price(spot: float, strike: float, minutes_left: float, iv: float, right: str, rate: float = 0.04) -> float:
    """Black-Scholes value of one share's worth of a call ("C") or put ("P")."""
    t = max(minutes_left, 1.0) / MINUTES_PER_YEAR
    intrinsic = max(spot - strike, 0.0) if right == "C" else max(strike - spot, 0.0)
    if iv <= 0:
        return intrinsic
    sd = iv * math.sqrt(t)
    d1 = (math.log(spot / strike) + (rate + 0.5 * iv * iv) * t) / sd
    d2 = d1 - sd
    disc = math.exp(-rate * t)
    if right == "C":
        v = spot * _ncdf(d1) - strike * disc * _ncdf(d2)
    else:
        v = strike * disc * _ncdf(-d2) - spot * _ncdf(-d1)
    return max(v, intrinsic, 0.01)


@dataclass
class Contract:
    underlying: str
    expiry: date
    strike: float
    right: str                 # "C" or "P"
    symbol: str = ""           # OCC symbol, e.g. QQQ260914C00716000

    def __post_init__(self):
        if not self.symbol:
            self.symbol = occ_symbol(self.underlying, self.expiry, self.right, self.strike)

    @property
    def label(self) -> str:
        return f"{self.underlying} {self.expiry:%m/%d} {self.strike:g}{self.right}"


def occ_symbol(underlying: str, expiry: date, right: str, strike: float) -> str:
    return f"{underlying}{expiry:%y%m%d}{right}{int(round(strike * 1000)):08d}"


def pick_strike(spot: float, right: str, otm_steps: int = 0, step: float = 1.0) -> float:
    """At the money, or a few $1 strikes out of the money."""
    atm = round(spot / step) * step
    return atm + otm_steps * step if right == "C" else atm - otm_steps * step


def fill_price(mid: float, side: str, spread_pct: float = 0.02, min_spread: float = 0.01) -> float:
    """Model paying the ask on a buy and hitting the bid on a sell."""
    half = max(mid * spread_pct / 2.0, min_spread)
    px = mid + half if side == "buy" else mid - half
    return max(round(px, 2), 0.01)
