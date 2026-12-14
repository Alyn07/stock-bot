"""A worker: one bot, one symbol, one strategy. It charges, fires, rides the trail and locks profit.

The worker never talks to a broker directly. It asks a desk for quotes and fills, so the same code
runs in a replay (modeled fills) and in paper or live trading (real orders).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Protocol

from .indicators import Series
from .options import Contract, pick_strike
from .strategies import STRATEGIES

# status codes the city shows above each tower
WATCHING, CHARGING, HOLDING, LOCKED = 0, 1, 2, 3
STATUS_NAMES = {WATCHING: "watching", CHARGING: "charging", HOLDING: "holding", LOCKED: "done for the day"}

DEFAULTS = {
    "dte": 0,                  # 0 = same-day expiry (0DTE), 1 = next trading day
    "otm_steps": 0,            # strikes out of the money ($1 each)
    "risk_per_trade": 250.0,   # dollars lost if the stop is hit
    "max_contracts": 10,
    "max_position": 4000.0,    # most premium in one trade, dollars
    "stop_pct": 0.22,          # stop: premium down 22%
    "trail_arm_pct": 0.15,     # trail starts once premium is up 15%
    "trail_pct": 0.12,         # then exits if premium falls 12% from its best
    "flip_exit": True,         # exit if the underlying crosses back through the EMA50
    "max_hold_min": 90,
    "cooldown_min": 10,
    "entry_start_min": 15,     # 9:45 ET
    "entry_end_min": 345,      # 15:15 ET
    "skip_windows": [[120, 225]],   # no new trades 11:30-13:15 ET: midday chop
    "bell_min": 380,           # 15:50 ET: everything is closed
    "charging_at": 0.55,       # above this the beam lights up
    "daily_target": 1500.0,    # profit lock: stop for the day once up this much
    "daily_max_loss": 750.0,   # and once down this much
    "max_trades_per_day": 6,
}


class Desk(Protocol):
    def mark(self, contract: Contract, minute: int, spot: float) -> float | None: ...
    def buy(self, contract: Contract, qty: int, minute: int, spot: float) -> float | None: ...
    def sell(self, contract: Contract, qty: int, minute: int, spot: float) -> float | None: ...


@dataclass
class Position:
    contract: Contract
    qty: int
    entry: float
    opened_min: int
    peak: float
    spot_in: float
    armed: bool = False


@dataclass
class Worker:
    id: str
    name: str
    symbol: str
    strategy: str
    params: dict = field(default_factory=dict)

    def __post_init__(self):
        self.p = {**DEFAULTS, **self.params}
        self.signal_fn = STRATEGIES[self.strategy]
        self.pos: Position | None = None
        self.reset_day(None)

    # --- day bookkeeping -------------------------------------------------------------------
    def reset_day(self, day: date | None, next_day: date | None = None) -> None:
        self.day = day
        self.next_day = next_day or (day + timedelta(days=1) if day else None)
        self.day_pnl = 0.0
        self.trades_today = 0
        self.locked = False
        self.lock_reason = ""
        self.cool_until = -1
        self.status = WATCHING
        self.charge = 0.0
        self.side = "C"
        self.headline = "warming up"

    # --- one minute ------------------------------------------------------------------------
    def step(self, m: int, s: Series, desk: Desk) -> list[dict]:
        """Run one 1-minute bar. Returns the events it produced (fire, exit, lock, skip)."""
        events: list[dict] = []
        if not s.ready or len(s.closes) < 3:
            return events
        spot = s.closes[-1]
        p = self.p

        if self.pos:
            ev = self._manage(m, s, spot, desk)
            if ev:
                events.append(ev)
                lock = self._check_lock(m)
                if lock:
                    events.append(lock)

        sig = self.signal_fn(s, p)
        self.side, self.headline = sig.side, sig.detail
        self.charge = sig.charge

        if self.pos:
            self.status = HOLDING
            return events
        if self.locked:
            self.status = LOCKED
            return events
        self.status = CHARGING if sig.charge >= p["charging_at"] else WATCHING

        in_window = p["entry_start_min"] <= m <= p["entry_end_min"] and not any(a <= m < b for a, b in p["skip_windows"])
        if sig.fire and in_window and m >= self.cool_until:
            ev = self._open(m, sig, spot, desk)
            if ev:
                events.append(ev)
        elif "skipped" in sig.detail and in_window:
            events.append({"k": "skip", "w": self.id, "m": m, "why": sig.detail})
        return events

    def _open(self, m: int, sig, spot: float, desk: Desk) -> dict | None:
        p = self.p
        expiry = self.day if p["dte"] == 0 else self.next_day
        contract = Contract(self.symbol, expiry, pick_strike(spot, sig.side, p["otm_steps"]), sig.side)
        mark = desk.mark(contract, m, spot)
        if not mark or mark <= 0.05:
            return {"k": "skip", "w": self.id, "m": m, "why": f"{sig.detail} · no usable quote"}
        per_contract_risk = mark * 100 * p["stop_pct"]
        qty = int(p["risk_per_trade"] // per_contract_risk) if per_contract_risk > 0 else 0
        qty = max(1, min(qty, p["max_contracts"], int(p["max_position"] // (mark * 100)) or 1))
        px = desk.buy(contract, qty, m, spot)
        if px is None:
            return {"k": "skip", "w": self.id, "m": m, "why": f"{sig.detail} · order not filled"}
        qty = getattr(desk, "last_fill_qty", None) or qty     # a real order can fill partly
        self.pos = Position(contract, qty, px, m, px, spot)
        self.trades_today += 1
        self.status = HOLDING
        return {"k": "fire", "w": self.id, "m": m, "side": sig.side, "qty": qty, "px": round(px, 2),
                "spot": round(spot, 2), "contract": contract.label, "occ": contract.symbol, "why": sig.detail}

    def _manage(self, m: int, s: Series, spot: float, desk: Desk) -> dict | None:
        p, pos = self.p, self.pos
        mark = desk.mark(pos.contract, m, spot)
        if mark is None:
            mark = pos.peak if pos.armed else pos.entry
        pos.peak = max(pos.peak, mark)
        if not pos.armed and mark >= pos.entry * (1 + p["trail_arm_pct"]):
            pos.armed = True

        reason = None
        if m >= p["bell_min"]:
            reason = "closed at the bell"
        elif pos.armed and mark <= pos.peak * (1 - p["trail_pct"]):
            reason = "rode the trail"
        elif not pos.armed and mark <= pos.entry * (1 - p["stop_pct"]):
            reason = "stopped out"
        elif m - pos.opened_min >= p["max_hold_min"]:
            reason = "time stop"
        elif p["flip_exit"] and s.atr.value:
            e, atr = s.ema50.value, s.atr.value
            against = (e - spot) if pos.contract.right == "C" else (spot - e)
            if against > 0.5 * atr:
                reason = "signal flipped"
        if not reason:
            return None
        return self._close(m, spot, desk, reason)

    def _close(self, m: int, spot: float, desk: Desk, reason: str) -> dict | None:
        pos = self.pos
        px = desk.sell(pos.contract, pos.qty, m, spot)
        if px is None:
            return None          # try again next minute
        pnl = (px - pos.entry) * pos.qty * 100
        self.day_pnl += pnl
        self.pos = None
        self.cool_until = m + self.p["cooldown_min"]
        return {"k": "exit", "w": self.id, "m": m, "px": round(px, 2), "qty": pos.qty, "side": pos.contract.right,
                "entry": round(pos.entry, 2), "pnl": round(pnl, 2), "reason": reason,
                "held": m - pos.opened_min, "contract": pos.contract.label}

    def force_close(self, m: int, spot: float, desk: Desk) -> dict | None:
        return self._close(m, spot, desk, "closed at the bell") if self.pos else None

    def _check_lock(self, m: int) -> dict | None:
        p = self.p
        why = ""
        if self.day_pnl >= p["daily_target"]:
            why = f"profit lock at +${self.day_pnl:,.0f}"
        elif self.day_pnl <= -p["daily_max_loss"]:
            why = f"loss limit at -${abs(self.day_pnl):,.0f}"
        elif self.trades_today >= p["max_trades_per_day"]:
            why = f"{self.trades_today} trades, done for the day"
        if why and not self.locked:
            self.locked, self.lock_reason = True, why
            return {"k": "lock", "w": self.id, "m": m, "why": why}
        return None

    def lock(self, m: int, why: str) -> dict | None:
        if self.locked:
            return None
        self.locked, self.lock_reason = True, why
        return {"k": "lock", "w": self.id, "m": m, "why": why}

    def snapshot(self) -> dict:
        signed = int(round(self.charge * 100)) * (1 if self.side == "C" else -1)
        d = {"id": self.id, "name": self.name, "symbol": self.symbol, "strategy": self.strategy,
             "status": STATUS_NAMES[self.status], "side": self.side, "charge": signed,
             "headline": self.headline, "day_pnl": round(self.day_pnl, 2), "lock": self.lock_reason}
        if self.pos:
            d["position"] = {"contract": self.pos.contract.label, "qty": self.pos.qty,
                             "entry": round(self.pos.entry, 2), "peak": round(self.pos.peak, 2),
                             "armed": self.pos.armed}
        return d


def make_workers(cfg: list[dict]) -> list[Worker]:
    return [Worker(w["id"], w["name"], w["symbol"], w["strategy"], w.get("params", {})) for w in cfg]

