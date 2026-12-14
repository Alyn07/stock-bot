"""Incremental indicators on 1-minute bars: EMA, session VWAP and ATR (Wilder)."""
from __future__ import annotations


class EMA:
    def __init__(self, length: int):
        self.k = 2.0 / (length + 1)
        self.length = length
        self.value: float | None = None
        self.count = 0

    def update(self, x: float) -> float:
        self.count += 1
        self.value = x if self.value is None else self.value + self.k * (x - self.value)
        return self.value

    @property
    def ready(self) -> bool:
        return self.count >= self.length


class VWAP:
    """Volume-weighted average price since the session open (resets every day)."""

    def __init__(self):
        self.pv = 0.0
        self.vol = 0.0
        self.value: float | None = None

    def update(self, high: float, low: float, close: float, volume: float) -> float:
        typical = (high + low + close) / 3.0
        v = max(volume, 1.0)          # a bar with no reported volume still counts a little
        self.pv += typical * v
        self.vol += v
        self.value = self.pv / self.vol
        return self.value


class ATR:
    def __init__(self, length: int = 14):
        self.length = length
        self.value: float | None = None
        self.prev_close: float | None = None
        self.count = 0
        self._seed: list[float] = []

    def update(self, high: float, low: float, close: float) -> float | None:
        tr = high - low if self.prev_close is None else max(
            high - low, abs(high - self.prev_close), abs(low - self.prev_close))
        self.prev_close = close
        self.count += 1
        if self.value is None:
            self._seed.append(tr)
            if len(self._seed) >= self.length:
                self.value = sum(self._seed) / len(self._seed)
        else:
            self.value = (self.value * (self.length - 1) + tr) / self.length
        return self.value


class Series:
    """Everything a strategy reads for one symbol, updated bar by bar.

    EMAs carry over from day to day (the 50-minute EMA needs history at the open);
    VWAP resets at each session start.
    """

    def __init__(self):
        self.ema9 = EMA(9)
        self.ema21 = EMA(21)
        self.ema50 = EMA(50)
        self.ema100 = EMA(100)        # the bigger trend: about a 20-period EMA on 5-minute bars
        self.atr = ATR(14)
        self.vwap = VWAP()
        self.closes: list[float] = []
        self.highs: list[float] = []
        self.lows: list[float] = []
        self.volumes: list[float] = []
        self.ema50_hist: list[float] = []
        self.ema100_hist: list[float] = []
        self.vwap_hist: list[float] = []
        self.session_bars = 0
        self.or_high: float | None = None    # opening range (first minutes of the session)
        self.or_low: float | None = None
        self.or_minutes = 15

    def new_session(self) -> None:
        self.vwap = VWAP()
        self.vwap_hist = []
        self.session_bars = 0
        self.or_high = self.or_low = None

    def update(self, bar: dict) -> None:
        h, l, c, v = bar["h"], bar["l"], bar["c"], bar.get("v", 0.0)
        self.ema9.update(c)
        self.ema21.update(c)
        self.ema50_hist.append(self.ema50.update(c))
        self.ema100_hist.append(self.ema100.update(c))
        self.atr.update(h, l, c)
        self.vwap_hist.append(self.vwap.update(h, l, c, v))
        self.closes.append(c)
        self.highs.append(h)
        self.lows.append(l)
        self.volumes.append(v)
        if self.session_bars < self.or_minutes:
            self.or_high = h if self.or_high is None else max(self.or_high, h)
            self.or_low = l if self.or_low is None else min(self.or_low, l)
        self.session_bars += 1
        if len(self.closes) > 600:   # keep memory flat over long replays
            for lst in (self.closes, self.highs, self.lows, self.volumes, self.ema50_hist, self.ema100_hist):
                del lst[:200]

    def volume_ratio(self, bars: int = 20) -> float:
        """This bar's volume against the average of the bars before it (1.0 = normal)."""
        past = [v for v in self.volumes[-bars - 1:-1] if v > 0]
        if not past or self.volumes[-1] <= 0:
            return 1.0
        return self.volumes[-1] / (sum(past) / len(past))

    def vwap_slope(self, bars: int = 10) -> float:
        """How far VWAP moved over the last few minutes, in ATRs."""
        if len(self.vwap_hist) <= bars or not self.atr.value:
            return 0.0
        return (self.vwap_hist[-1] - self.vwap_hist[-bars - 1]) / self.atr.value

    @property
    def opening_range_done(self) -> bool:
        return self.session_bars > self.or_minutes

    @property
    def ready(self) -> bool:
        return self.ema50.ready and self.atr.value is not None and self.vwap.value is not None
