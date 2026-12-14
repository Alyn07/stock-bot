"""Trading today on Schwab: the same five workers as the replay, with real quotes and (in live mode) real orders.

Safety rules:
  * Real orders only with BOT_MODE=live AND CONFIRM_LIVE_TRADING=yes AND MAX_CAPITAL set. Otherwise PAPER:
    real Schwab quotes, simulated fills, nothing sent.
  * MAX_CAPITAL caps the premium held across all five workers at once.
  * Buys are limit orders at the ask, cancelled if not filled in 10 seconds (no chasing).
  * A buy is refused when the bid/ask spread is wider than 12% of the price.
  * Every worker is flat by 15:50 New York time; the daily loss limits stop new trades.
  * STOP ALL (button in the city) sells every bot position and stops trading until tomorrow.
  * Positions the bots open are saved in state/, so after a restart they're picked up again.
    Positions you opened yourself are never touched.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from datetime import date, datetime, time, timedelta
from pathlib import Path

from .indicators import Series
from .market import MINUTES, NY, align
from .options import Contract
from .replay import apply_city_lock
from .worker import Position, make_workers

log = logging.getLogger("city.live")


def state_dir() -> Path:
    return Path(os.environ.get("STATE_DIR", "state"))


class _NoFills:
    """Used while catching up on minutes that already passed: it never trades."""
    def mark(self, *a): return None
    def buy(self, *a): return None
    def sell(self, *a): return None


class LiveEngine(threading.Thread):
    """market: bars and hours (SchwabMarket). account: your positions (SchwabAccount, or None). desk: fills."""

    def __init__(self, cfg: dict, market, account, desk, mode: str):
        super().__init__(daemon=True, name="city-live")
        self.cfg, self.market, self.account, self.desk, self.mode = cfg, market, account, desk, mode
        self.workers = make_workers(cfg["workers"])
        self.symbols = sorted({w.symbol for w in self.workers})
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.status = "starting"
        self.day: date | None = None
        self.series: dict[str, Series] = {}
        self.done_minute = -1
        self.city_locked = False
        self.halted_day: date | None = None
        self.today: dict = {}
        state_dir().mkdir(parents=True, exist_ok=True)

    # -- for the city page -------------------------------------------------------------------
    def view(self) -> dict:
        with self.lock:
            return {"mode": self.mode, "status": self.status, "minute": self.done_minute,
                    "day": self.today or None, "workers": [w.snapshot() for w in self.workers],
                    "error": getattr(self.desk, "last_error", ""), "halted": self.halted_day == self.day}

    def run(self) -> None:
        while not self.stop_event.is_set():
            try:
                self._tick()
            except Exception as e:
                log.exception("live tick failed")
                self.status = f"error: {e}"
            self.stop_event.wait(15)

    def _tick(self) -> None:
        is_open, note = self.market.market_status()
        now = datetime.now(NY)
        if not is_open:
            self.status = note
            return
        if self.day != now.date():
            self._start_day(now.date())
        m_now = int((now - datetime.combine(now.date(), time(9, 30), NY)).total_seconds() // 60) - 1  # last finished bar
        if m_now <= self.done_minute:
            return
        bars = self._today_bars(now.date())
        if bars is None:
            return
        for m in range(self.done_minute + 1, min(m_now, MINUTES - 1) + 1):
            self._step(m, bars, self.desk if m >= m_now - 1 else _NoFills())
        self.status = "stopped for today (STOP ALL)" if self.halted_day == self.day else "trading"

    def _start_day(self, d: date) -> None:
        raw = self.market.today(self.symbols)
        self.series = {s: Series() for s in self.symbols}
        for s in self.symbols:                    # warm up on earlier days
            for b in raw.get(s, []):
                if b["t"].date() < d and time(9, 30) <= b["t"].time() < time(16, 0):
                    self.series[s].update(b)
            self.series[s].new_session()
        nxt = d + timedelta(days=3 if d.weekday() == 4 else 1)
        for w in self.workers:
            w.reset_day(d, nxt)
        self.day, self.done_minute, self.city_locked = d, -1, False
        self.today = {"date": d.isoformat(), "label": f"{d:%a} {d.month}/{d.day}", "events": [],
                      "sym": {s: {"c": [], "e": [], "v": []} for s in self.symbols},
                      "track": {w.id: {"q": [], "s": ""} for w in self.workers}, "heads": {w.id: [] for w in self.workers}}
        self._restore_positions()
        if self.halted_day == d:
            for w in self.workers:
                w.lock(0, "stopped by STOP ALL")

    def _today_bars(self, d: date) -> dict[str, list[dict]] | None:
        raw = self.market.today(self.symbols, days_back=0)
        out = {}
        for s in self.symbols:
            rows = [b for b in raw.get(s, []) if b["t"].date() == d and time(9, 30) <= b["t"].time() < time(16, 0)]
            if not rows:
                return None
            out[s] = _align_partial(d, rows)
        return out

    def _step(self, m: int, bars: dict, desk) -> None:
        with self.lock:
            for s in self.symbols:
                b = bars[s][m] if m < len(bars[s]) else bars[s][-1]
                self.series[s].update(b)
                ser = self.series[s]
                self.today["sym"][s]["c"].append(round(b["c"], 2))
                self.today["sym"][s]["e"].append(round(ser.ema50.value, 2))
                self.today["sym"][s]["v"].append(round(ser.vwap.value, 2))
            events = []
            for w in self.workers:
                for ev in w.step(m, self.series[w.symbol], desk):
                    if isinstance(desk, _NoFills) and ev["k"] == "skip":
                        continue
                    events.append(ev)
                t = self.today["track"][w.id]
                t["q"].append(int(round(w.charge * 100)) * (1 if w.side == "C" else -1))
                t["s"] += str(w.status)
                h = self.today["heads"][w.id]
                if not h or h[-1][1] != w.headline:
                    h.append([m, w.headline])
            self.city_locked = apply_city_lock(self.workers, self.cfg.get("city", {}), m, self.city_locked, events)
            self._record(events)
            self.done_minute = m
            self._save_positions()

    def _record(self, events: list[dict]) -> None:
        for ev in events:
            ev["mode"] = self.mode
            self.today["events"].append(ev)
            if ev["k"] in ("fire", "exit", "lock", "citylock", "halt"):
                with open(state_dir() / "city_trades.jsonl", "a") as f:
                    f.write(json.dumps({"day": self.day.isoformat() if self.day else "", **ev}) + "\n")

    # -- STOP ALL -------------------------------------------------------------------------------
    def stop_all(self) -> dict:
        """Sell every position the bots hold and stop opening new ones until tomorrow."""
        with self.lock:
            d = self.day or datetime.now(NY).date()
            self.halted_day = d
            m = max(self.done_minute, 0)
            events, still_open = [{"k": "halt", "m": m, "why": "STOP ALL pressed"}], []
            for w in self.workers:
                ev = w.lock(m, "stopped by STOP ALL")
                if ev:
                    events.append(ev)
                if w.pos:
                    spot = self.series[w.symbol].closes[-1] if self.series.get(w.symbol) and self.series[w.symbol].closes else 0.0
                    ev = w._close(m, spot, self.desk, "STOP ALL")
                    if ev:
                        events.append(ev)
                    else:
                        still_open.append(w.name)
            if self.today:
                self._record(events)
                self._save_positions()
            self.status = "stopped for today (STOP ALL)"
            msg = "All bots stopped for today."
            if still_open:
                msg += f" Couldn't sell for {', '.join(still_open)}: check Schwab and sell by hand."
            return {"ok": not still_open, "message": msg}

    # -- restart safety -------------------------------------------------------------------------
    def _save_positions(self) -> None:
        held = {w.id: {"symbol": w.pos.contract.symbol, "underlying": w.pos.contract.underlying,
                       "expiry": w.pos.contract.expiry.isoformat(), "strike": w.pos.contract.strike,
                       "right": w.pos.contract.right, "qty": w.pos.qty, "entry": w.pos.entry,
                       "opened": w.pos.opened_min, "peak": w.pos.peak, "armed": w.pos.armed}
                for w in self.workers if w.pos}
        (state_dir() / "city_positions.json").write_text(json.dumps(
            {"day": self.day.isoformat() if self.day else "", "mode": self.mode, "held": held,
             "halted": self.halted_day.isoformat() if self.halted_day else ""}))

    def _restore_positions(self) -> None:
        f = state_dir() / "city_positions.json"
        if not f.exists():
            return
        try:
            saved = json.loads(f.read_text())
            if saved.get("halted") == self.day.isoformat():
                self.halted_day = self.day
            if saved.get("day") != self.day.isoformat() or saved.get("mode") != self.mode:
                return
            open_now = self.account.option_positions() if self.account else None
            for w in self.workers:
                h = saved["held"].get(w.id)
                if not h or (open_now is not None and h["symbol"] not in open_now):
                    continue
                c = Contract(h["underlying"], date.fromisoformat(h["expiry"]), h["strike"], h["right"], h["symbol"])
                w.pos = Position(c, h["qty"], h["entry"], h["opened"], h["peak"], 0.0, h["armed"])
                self.desk.open_premium[c.symbol] = h["entry"] * h["qty"] * 100
                log.info("picked up %s position %s x%d after restart", w.name, c.label, h["qty"])
        except Exception:
            log.exception("could not restore positions")


def _align_partial(d: date, rows: list[dict]) -> list[dict]:
    full = align(d, rows) if len(rows) >= MINUTES * 0.6 else None
    if full:
        return full
    # early in the day: forward-fill up to the latest bar only
    open_ = datetime.combine(d, time(9, 30), NY)
    slots = {int((r["t"] - open_).total_seconds() // 60): r for r in rows}
    out, last = [], rows[0]["o"]
    for m in range(0, max(slots) + 1):
        r = slots.get(m)
        if r:
            out.append({"t": 0, "o": r["o"], "h": r["h"], "l": r["l"], "c": r["c"], "v": r["v"]})
            last = r["c"]
        else:
            out.append({"t": 0, "o": last, "h": last, "l": last, "c": last, "v": 0.0})
    return out
