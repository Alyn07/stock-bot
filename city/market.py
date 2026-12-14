"""1-minute bars for SPY, QQQ and IWM: real ones from Alpaca, or a simulated market when no keys are set.

A session is 390 one-minute bars, 9:30 to 16:00 New York time. Missing minutes are filled with the
last close (no volume), so every day lines up minute for minute across symbols.
"""
from __future__ import annotations

import logging
import math
import random
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

log = logging.getLogger("city.market")
NY = ZoneInfo("America/New_York")
MINUTES = 390


@dataclass
class Session:
    day: date
    bars: dict[str, list[dict]] = field(default_factory=dict)   # symbol -> 390 bars {t,o,h,l,c,v}

    @property
    def label(self) -> str:
        return f"{self.day:%a} {self.day.month}/{self.day.day}"


def minute_time(day: date, m: int) -> datetime:
    return datetime.combine(day, time(9, 30), NY) + timedelta(minutes=m)


def align(day: date, raw: list[dict]) -> list[dict] | None:
    """Put raw bars (with 't' as an aware datetime) into 390 minute slots, forward-filling gaps."""
    open_ = datetime.combine(day, time(9, 30), NY)
    slots: list[dict | None] = [None] * MINUTES
    for b in raw:
        m = int((b["t"] - open_).total_seconds() // 60)
        if 0 <= m < MINUTES:
            slots[m] = b
    first = next((b for b in slots if b), None)
    if first is None:
        return None
    filled = sum(1 for b in slots if b)
    if filled < MINUTES * 0.6:     # too thin to trade on (half day or data hole)
        return None
    out, last = [], first["o"]
    for m, b in enumerate(slots):
        t = int(minute_time(day, m).timestamp())
        if b:
            out.append({"t": t, "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": b.get("v", 0.0)})
            last = b["c"]
        else:
            out.append({"t": t, "o": last, "h": last, "l": last, "c": last, "v": 0.0})
    return out


# --------------------------------------------------------------------------------------------
# Simulated market (no keys): realistic-looking days, the same every time for the same dates
# --------------------------------------------------------------------------------------------
START_PRICES = {"SPY": 690.0, "QQQ": 715.0, "IWM": 245.0}
BETAS = {"SPY": 1.0, "QQQ": 1.25, "IWM": 1.35}


def weekdays_back(n: int, end: date | None = None) -> list[date]:
    d = end or datetime.now(NY).date()
    out = []
    while len(out) < n:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            out.append(d)
    return sorted(out)


def simulate(days: list[date], symbols: list[str], seed: int = 7) -> list[Session]:
    rng = random.Random(seed * 1_000_003 + days[0].toordinal())
    price = {s: START_PRICES.get(s, 100.0) for s in symbols}
    sessions = []
    for d in days:
        drng = random.Random(seed * 7919 + d.toordinal())
        regime = drng.choice(["trend_up", "trend_down", "chop", "chop", "trend_up", "reversal"])
        day_vol = drng.uniform(0.00035, 0.0006)       # per-minute stdev of the market factor
        drift = {"trend_up": 1, "trend_down": -1}.get(regime, 0) * day_vol * drng.uniform(0.08, 0.18)
        gap = drng.gauss(0, 0.003)
        flip_at = drng.randint(150, 260)
        mean_rev = 0.04 if regime == "chop" else 0.0
        bars = {s: [] for s in symbols}
        anchor = {s: price[s] * (1 + gap * BETAS.get(s, 1)) for s in symbols}
        cur = dict(anchor)
        for m in range(MINUTES):
            u = 1.0 + 1.4 * math.exp(-m / 25.0) + 0.6 * math.exp(-(MINUTES - m) / 30.0)   # busy open and close
            d_m = drift if not (regime == "reversal" and m > flip_at) else -drift - day_vol * 0.15
            if regime == "reversal" and m <= flip_at:
                d_m = day_vol * 0.12
            mkt = drng.gauss(d_m, day_vol * u)
            t = int(minute_time(d, m).timestamp())
            for s in symbols:
                b = BETAS.get(s, 1.0)
                r = b * mkt + drng.gauss(0, day_vol * 0.35 * u)
                if mean_rev:
                    r -= mean_rev * math.log(cur[s] / anchor[s]) / 10
                o = cur[s]
                c = o * math.exp(r)
                wick = abs(drng.gauss(0, day_vol * 0.5 * u)) * o
                h, l = max(o, c) + wick * drng.random(), min(o, c) - wick * drng.random()
                v = (8000 + 40000 * u) * drng.uniform(0.6, 1.4) * (3 if s == "SPY" else 2 if s == "QQQ" else 1)
                bars[s].append({"t": t, "o": round(o, 2), "h": round(h, 2), "l": round(l, 2), "c": round(c, 2), "v": round(v)})
                cur[s] = c
        for s in symbols:
            price[s] = cur[s] * (1 + rng.gauss(0, 0.002))   # overnight move
        sessions.append(Session(d, bars))
    return sessions


# --------------------------------------------------------------------------------------------
# Alpaca: real bars
# --------------------------------------------------------------------------------------------
class AlpacaData:
    def __init__(self, key: str, secret: str, paper: bool = True, feed: str = "iex"):
        from alpaca.data.historical.option import OptionHistoricalDataClient
        from alpaca.data.historical.stock import StockHistoricalDataClient
        from alpaca.trading.client import TradingClient
        self.stocks = StockHistoricalDataClient(key, secret)
        self.options = OptionHistoricalDataClient(key, secret)
        self.trading = TradingClient(key, secret, paper=paper)
        self.feed = feed
        self._opt_cache: dict[tuple[str, date], dict[int, float]] = {}

    def trading_days(self, n: int, end: date | None = None) -> list[date]:
        from alpaca.trading.requests import GetCalendarRequest
        end = end or datetime.now(NY).date()
        cal = self.trading.get_calendar(GetCalendarRequest(start=end - timedelta(days=int(n * 1.6) + 10), end=end))
        days = [c.date for c in cal if c.date < end or datetime.now(NY).time() > time(16, 5)]
        return days[-n:]

    def sessions(self, days: list[date], symbols: list[str]) -> list[Session]:
        from alpaca.data.enums import DataFeed
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame
        start = datetime.combine(days[0], time(9, 30), NY)
        end = datetime.combine(days[-1], time(16, 0), NY)
        req = StockBarsRequest(symbol_or_symbols=symbols, timeframe=TimeFrame.Minute, start=start, end=end,
                               feed=DataFeed(self.feed))
        data = self.stocks.get_stock_bars(req).data
        by_day: dict[date, dict[str, list[dict]]] = {d: {s: [] for s in symbols} for d in days}
        for sym, rows in data.items():
            for b in rows:
                t = b.timestamp.astimezone(NY)
                if t.date() in by_day:
                    by_day[t.date()][sym].append({"t": t, "o": b.open, "h": b.high, "l": b.low, "c": b.close, "v": b.volume})
        out = []
        for d in days:
            aligned = {s: align(d, by_day[d][s]) for s in symbols}
            if all(aligned.values()):
                out.append(Session(d, aligned))
            else:
                log.info("skipping %s: not enough bars", d)
        return out

    def today(self, symbols: list[str], days_back: int = 5) -> dict[str, list[dict]]:
        """Bars from days_back calendar days ago until now (live mode), as rows with aware datetimes."""
        from alpaca.data.enums import DataFeed
        from alpaca.data.requests import StockBarsRequest
        from alpaca.data.timeframe import TimeFrame
        d = datetime.now(NY).date()
        req = StockBarsRequest(symbol_or_symbols=symbols, timeframe=TimeFrame.Minute,
                               start=datetime.combine(d - timedelta(days=days_back), time(9, 30), NY),
                               feed=DataFeed(self.feed))
        data = self.stocks.get_stock_bars(req).data
        out = {}
        for sym, rows in data.items():
            out[sym] = [{"t": b.timestamp.astimezone(NY), "o": b.open, "h": b.high, "l": b.low,
                         "c": b.close, "v": b.volume} for b in rows]
        return out

    def option_minutes(self, occ: str, day: date) -> dict[int, float]:
        """Real 1-minute closes for one option contract on one day: {minute: close}. Empty if none."""
        key = (occ, day)
        if key in self._opt_cache:
            return self._opt_cache[key]
        out: dict[int, float] = {}
        try:
            from alpaca.data.requests import OptionBarsRequest
            from alpaca.data.timeframe import TimeFrame
            req = OptionBarsRequest(symbol_or_symbols=occ, timeframe=TimeFrame.Minute,
                                    start=datetime.combine(day, time(9, 30), NY), end=datetime.combine(day, time(16, 0), NY))
            rows = self.options.get_option_bars(req).data.get(occ, [])
            open_ = datetime.combine(day, time(9, 30), NY)
            for b in rows:
                m = int((b.timestamp.astimezone(NY) - open_).total_seconds() // 60)
                if 0 <= m < MINUTES:
                    out[m] = float(b.close)
        except Exception as e:   # no data for this contract, plan without options data, or a network hiccup
            log.debug("option bars for %s: %s", occ, e)
        self._opt_cache[key] = out
        return out
