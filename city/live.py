"""Paper and live trading on Alpaca: the same workers as the replay, with real quotes and real orders.

Safety rules:
  * Paper unless BOT_MODE=live AND CONFIRM_LIVE_TRADING=yes AND MAX_CAPITAL is set.
  * MAX_CAPITAL caps the premium held across all five workers at once.
  * Buys use a limit order at the ask, cancelled if not filled within 10 seconds (no chasing).
  * A buy is refused when the bid/ask spread is wider than 12% of the price.
  * Every worker is flat by 15:50 New York time.
  * Positions the bots open are written to state/, so after a restart they are picked up again;
    positions you opened yourself are never touched.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time as _time
from datetime import date, datetime, time, timedelta
from pathlib import Path

from .indicators import Series
from .market import MINUTES, NY, AlpacaData, align
from .options import Contract
from .replay import apply_city_lock
from .worker import Position, make_workers

log = logging.getLogger("city.live")
STATE_DIR = Path(os.environ.get("STATE_DIR", "state"))


class AlpacaOptionsDesk:
    def __init__(self, data: AlpacaData, max_capital: float, live: bool):
        self.data = data
        self.trading = data.trading
        self.max_capital = max_capital
        self.live = live
        self.open_premium: dict[str, float] = {}       # occ -> dollars held
        self._resolved: dict[tuple, Contract] = {}
        self.last_error = ""

    # -- contracts and quotes ---------------------------------------------------------------
    def resolve(self, c: Contract) -> bool:
        """Swap the wanted contract for the nearest one that really trades. False if none."""
        key = (c.underlying, c.expiry, c.right, c.strike)
        if key in self._resolved:
            r = self._resolved[key]
        else:
            from alpaca.trading.enums import AssetStatus, ContractType
            from alpaca.trading.requests import GetOptionContractsRequest
            req = GetOptionContractsRequest(
                underlying_symbols=[c.underlying], status=AssetStatus.ACTIVE,
                type=ContractType.CALL if c.right == "C" else ContractType.PUT,
                expiration_date_gte=c.expiry, expiration_date_lte=c.expiry + timedelta(days=7),
                strike_price_gte=str(c.strike - 5), strike_price_lte=str(c.strike + 5), limit=200)
            found = self.trading.get_option_contracts(req).option_contracts or []
            if not found:
                return False
            best = min(found, key=lambda o: (o.expiration_date, abs(float(o.strike_price) - c.strike)))
            r = Contract(c.underlying, best.expiration_date, float(best.strike_price), c.right, best.symbol)
            self._resolved[key] = r
        c.expiry, c.strike, c.symbol = r.expiry, r.strike, r.symbol
        return True

    def quote(self, occ: str) -> tuple[float, float] | None:
        from alpaca.data.requests import OptionLatestQuoteRequest
        q = self.data.options.get_option_latest_quote(OptionLatestQuoteRequest(symbol_or_symbols=occ)).get(occ)
        if not q or not q.bid_price or not q.ask_price or q.bid_price <= 0 or q.ask_price <= 0:
            return None
        return float(q.bid_price), float(q.ask_price)

    def mark(self, c: Contract, minute: int, spot: float) -> float | None:
        try:
            if not c.symbol or c.symbol not in self.open_premium:
                if not self.resolve(c):
                    return None
            q = self.quote(c.symbol)
            return None if q is None else (q[0] + q[1]) / 2
        except Exception as e:
            self.last_error = f"quote {c.symbol}: {e}"
            log.warning(self.last_error)
            return None

    # -- orders -----------------------------------------------------------------------------
    def buy(self, c: Contract, qty: int, minute: int, spot: float) -> float | None:
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import LimitOrderRequest
        try:
            q = self.quote(c.symbol)
            if q is None:
                return None
            bid, ask = q
            mid = (bid + ask) / 2
            if (ask - bid) / mid > 0.12:
                self.last_error = f"{c.symbol}: spread too wide ({bid:.2f}/{ask:.2f})"
                return None
            held = sum(self.open_premium.values())
            while qty > 0 and held + qty * ask * 100 > self.max_capital:
                qty -= 1
            if qty <= 0:
                self.last_error = f"MAX_CAPITAL ${self.max_capital:,.0f} reached"
                return None
            order = self.trading.submit_order(LimitOrderRequest(
                symbol=c.symbol, qty=qty, side=OrderSide.BUY, time_in_force=TimeInForce.DAY, limit_price=round(ask, 2)))
            filled = self._wait_fill(order.id, 10)
            if filled is None:
                self.trading.cancel_order_by_id(order.id)
                filled = self._wait_fill(order.id, 2)    # it may have filled while cancelling
                if filled is None:
                    return None
            px, got = filled
            self.open_premium[c.symbol] = px * got * 100
            return px
        except Exception as e:
            self.last_error = f"buy {c.symbol}: {e}"
            log.warning(self.last_error)
            return None

    def sell(self, c: Contract, qty: int, minute: int, spot: float) -> float | None:
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import MarketOrderRequest
        try:
            order = self.trading.submit_order(MarketOrderRequest(
                symbol=c.symbol, qty=qty, side=OrderSide.SELL, time_in_force=TimeInForce.DAY))
            filled = self._wait_fill(order.id, 15)
            if filled is None:
                self.trading.cancel_order_by_id(order.id)
                return None
            self.open_premium.pop(c.symbol, None)
            return filled[0]
        except Exception as e:
            self.last_error = f"sell {c.symbol}: {e}"
            log.warning(self.last_error)
            return None

    def _wait_fill(self, order_id, seconds: float) -> tuple[float, int] | None:
        end = _time.time() + seconds
        while _time.time() < end:
            o = self.trading.get_order_by_id(order_id)
            status = str(o.status).lower()
            if "filled" in status and "partially" not in status:
                return float(o.filled_avg_price), int(float(o.filled_qty))
            if any(s in status for s in ("canceled", "rejected", "expired")):
                if o.filled_qty and float(o.filled_qty) > 0:
                    return float(o.filled_avg_price), int(float(o.filled_qty))
                return None
            _time.sleep(0.5)
        return None


class _NoFills:
    """Used while catching up on minutes that already passed: it never trades."""
    def mark(self, *a): return None
    def buy(self, *a): return None
    def sell(self, *a): return None


class LiveEngine(threading.Thread):
    def __init__(self, cfg: dict, data: AlpacaData, desk: AlpacaOptionsDesk, mode: str):
        super().__init__(daemon=True, name="city-live")
        self.cfg, self.data, self.desk, self.mode = cfg, data, desk, mode
        self.workers = make_workers(cfg["workers"])
        self.symbols = sorted({w.symbol for w in self.workers})
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.status = "starting"
        self.day: date | None = None
        self.series: dict[str, Series] = {}
        self.done_minute = -1
        self.city_locked = False
        self.today: dict = {}
        STATE_DIR.mkdir(parents=True, exist_ok=True)

    # -- public view for the UI --------------------------------------------------------------
    def view(self) -> dict:
        with self.lock:
            return {"mode": self.mode, "status": self.status, "minute": self.done_minute,
                    "day": self.today, "workers": [w.snapshot() for w in self.workers],
                    "error": self.desk.last_error}

    def run(self) -> None:
        while not self.stop_event.is_set():
            try:
                self._tick()
            except Exception as e:
                log.exception("live tick failed")
                self.status = f"error: {e}"
            self.stop_event.wait(15)

    def _tick(self) -> None:
        clock = self.data.trading.get_clock()
        now = datetime.now(NY)
        if not clock.is_open:
            self.status = f"market closed · opens {clock.next_open.astimezone(NY):%a %-m/%-d %-I:%M %p} ET"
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
        self.status = "trading"

    def _start_day(self, d: date) -> None:
        raw = self.data.today(self.symbols)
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

    def _today_bars(self, d: date) -> dict[str, list[dict]] | None:
        raw = self.data.today(self.symbols, days_back=0)
        out = {}
        for s in self.symbols:
            rows = [b for b in raw.get(s, []) if b["t"].date() == d]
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
            for ev in events:
                ev["mode"] = self.mode
                self.today["events"].append(ev)
                _append_log(ev, self.day)
            self.done_minute = m
            self._save_positions()

    # -- restart safety -------------------------------------------------------------------
    def _save_positions(self) -> None:
        held = {w.id: {"occ": w.pos.contract.symbol, "underlying": w.pos.contract.underlying,
                       "expiry": w.pos.contract.expiry.isoformat(), "strike": w.pos.contract.strike,
                       "right": w.pos.contract.right, "qty": w.pos.qty, "entry": w.pos.entry,
                       "opened": w.pos.opened_min, "peak": w.pos.peak, "armed": w.pos.armed}
                for w in self.workers if w.pos}
        (STATE_DIR / "city_positions.json").write_text(json.dumps({"day": self.day.isoformat(), "held": held}))

    def _restore_positions(self) -> None:
        f = STATE_DIR / "city_positions.json"
        if not f.exists():
            return
        try:
            saved = json.loads(f.read_text())
            if saved.get("day") != self.day.isoformat():
                return
            open_syms = {p.symbol for p in self.data.trading.get_all_positions()}
            for w in self.workers:
                h = saved["held"].get(w.id)
                if h and h["occ"] in open_syms:
                    c = Contract(h["underlying"], date.fromisoformat(h["expiry"]), h["strike"], h["right"], h["occ"])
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
    last_m = max(int((r["t"] - open_).total_seconds() // 60) for r in rows)
    slots = {int((r["t"] - open_).total_seconds() // 60): r for r in rows}
    out, last = [], rows[0]["o"]
    for m in range(0, last_m + 1):
        r = slots.get(m)
        if r:
            out.append({"t": 0, "o": r["o"], "h": r["h"], "l": r["l"], "c": r["c"], "v": r["v"]})
            last = r["c"]
        else:
            out.append({"t": 0, "o": last, "h": last, "l": last, "c": last, "v": 0.0})
    return out


def _append_log(ev: dict, day: date) -> None:
    if ev["k"] not in ("fire", "exit", "lock", "citylock"):
        return
    with open(STATE_DIR / "city_trades.jsonl", "a") as f:
        f.write(json.dumps({"day": day.isoformat(), **ev}) + "\n")
