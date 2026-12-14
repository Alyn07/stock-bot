"""Replay: run the five workers through past trading days, minute by minute, and record it all.

The city plays this recording back sped up (the video's "I have it sped up right now").
Fills are modeled: buys pay the ask, sells hit the bid, plus fees. Option prices come from Black-Scholes
on the underlying (or from real option bars, if a data source that has them is plugged in).
"""
from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass
from datetime import date

from .indicators import Series
from .market import MINUTES, Session
from .options import Contract, bs_price, fill_price
from .worker import Worker, make_workers

log = logging.getLogger("city.replay")
_NUM = re.compile(r"(\d+\.\d)\d")


@dataclass
class ReplayDesk:
    """Quotes and fills for a replay day."""
    session: Session
    iv: dict[str, float]
    spread_pct: float
    fee: float                     # dollars per contract, each way
    option_minutes=None            # callable(occ, day) -> {minute: close}, or None
    real_used: int = 0
    model_used: int = 0

    def _minutes_left(self, c: Contract, m: int) -> float:
        days_out = max(0, (c.expiry - self.session.day).days)
        trading_days_out = days_out - 2 * (days_out // 7) if days_out else 0   # skip weekends, roughly
        return (MINUTES - m) + trading_days_out * MINUTES

    def mark(self, c: Contract, m: int, spot: float) -> float | None:
        if self.option_minutes:
            real = self.option_minutes(c.symbol, self.session.day)
            if real:
                seen = [real[k] for k in range(m, max(-1, m - 15), -1) if k in real]   # last print, no peeking ahead
                if seen:
                    self.real_used += 1
                    return seen[0]
        self.model_used += 1
        return bs_price(spot, c.strike, self._minutes_left(c, m), self.iv.get(c.underlying, 0.2), c.right)

    def buy(self, c: Contract, qty: int, m: int, spot: float) -> float | None:
        mid = self.mark(c, m, spot)
        return None if mid is None else fill_price(mid, "buy", self.spread_pct) + self.fee / 100

    def sell(self, c: Contract, qty: int, m: int, spot: float) -> float | None:
        mid = self.mark(c, m, spot)
        return None if mid is None else max(fill_price(mid, "sell", self.spread_pct) - self.fee / 100, 0.0)


def realized_vol(bars: list[dict]) -> float:
    """Annualized volatility of 1-minute closes (trading-time)."""
    rets = [math.log(b["c"] / a["c"]) for a, b in zip(bars, bars[1:]) if a["c"] > 0 and b["c"] > 0]
    if len(rets) < 30:
        return 0.0
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var * 252 * 390)


def run_replay(sessions: list[Session], cfg: dict, option_minutes=None, source: str = "") -> dict:
    """sessions[0] only warms up the indicators; the rest are traded."""
    city = cfg.get("city", {})
    sym_cfg = cfg.get("symbols", {})
    workers = make_workers(cfg["workers"])
    symbols = sorted({w.symbol for w in workers})
    series = {s: Series() for s in symbols}

    # warm-up day
    warm = sessions[0]
    for s in symbols:
        for b in warm.bars[s]:
            series[s].update(b)

    days_out = []
    prev = warm
    real_total = model_total = 0
    for i, sess in enumerate(sessions[1:], start=1):
        nxt = sessions[i + 1].day if i + 1 < len(sessions) else None
        iv = {s: max(sym_cfg.get(s, {}).get("iv", 0.2), 1.1 * realized_vol(prev.bars[s])) for s in symbols}
        desk = ReplayDesk(sess, iv, city.get("spread_pct", 0.03), city.get("fee_per_contract", 0.03))
        desk.option_minutes = option_minutes
        day = _run_day(sess, nxt, workers, series, desk, symbols, city)
        real_total += desk.real_used
        model_total += desk.model_used
        days_out.append(day)
        prev = sess

    summary = summarize(days_out, workers)
    if option_minutes:
        share = real_total / max(1, real_total + model_total)
        summary["option_prices"] = f"{share:.0%} real option bars, rest estimated (Black-Scholes)"
    else:
        summary["option_prices"] = "estimated (Black-Scholes on the underlying)"
    summary["source"] = source
    return {"summary": summary, "days": days_out,
            "workers": [{"id": w.id, "name": w.name, "symbol": w.symbol, "strategy": w.strategy} for w in workers]}


def _run_day(sess: Session, next_day: date | None, workers: list[Worker], series: dict[str, Series],
             desk: ReplayDesk, symbols: list[str], city: dict) -> dict:
    for s in symbols:
        series[s].new_session()
    for w in workers:
        w.reset_day(sess.day, next_day)
    events: list[dict] = []
    track = {w.id: {"q": [], "s": []} for w in workers}
    heads = {w.id: [] for w in workers}
    sym_out = {s: {"c": [], "e": [], "v": []} for s in symbols}
    city_locked = False

    for m in range(MINUTES):
        for s in symbols:
            b = sess.bars[s][m]
            series[s].update(b)
            ser = series[s]
            sym_out[s]["c"].append(round(b["c"], 2))
            sym_out[s]["e"].append(round(ser.ema50.value, 2))
            sym_out[s]["v"].append(round(ser.vwap.value, 2))
        for w in workers:
            evs = w.step(m, series[w.symbol], desk)
            events.extend(evs)
            snap_charge = int(round(w.charge * 100)) * (1 if w.side == "C" else -1)
            track[w.id]["q"].append(snap_charge)
            track[w.id]["s"].append(w.status)
            h = _NUM.sub(r"\1", w.headline)
            if not heads[w.id] or heads[w.id][-1][1] != h:
                heads[w.id].append([m, h])
        city_locked = apply_city_lock(workers, city, m, city_locked, events)

    for w in workers:   # anything still open is closed at the last bar
        ev = w.force_close(MINUTES - 1, series[w.symbol].closes[-1], desk)
        if ev:
            events.append(ev)

    exits = [e for e in events if e["k"] == "exit"]
    per_worker = {w.id: round(sum(e["pnl"] for e in exits if e["w"] == w.id), 2) for w in workers}
    return {
        "date": sess.day.isoformat(), "label": sess.label,
        "pnl": round(sum(per_worker.values()), 2), "workers": per_worker,
        "trades": len(exits), "wins": sum(1 for e in exits if e["pnl"] > 0),
        "sym": sym_out, "track": {k: {"q": v["q"], "s": "".join(map(str, v["s"]))} for k, v in track.items()},
        "heads": heads, "events": events,
    }


def apply_city_lock(workers: list[Worker], city: dict, m: int, locked: bool, events: list[dict]) -> bool:
    """City-wide profit lock / loss limit: once hit, no worker opens anything new today."""
    if locked:
        return True
    realized = sum(w.day_pnl for w in workers)
    why = ""
    if realized >= city.get("city_daily_target", 1e12):
        why = f"city profit lock at +${realized:,.0f}"
    elif realized <= -city.get("city_daily_max_loss", 1e12):
        why = f"city loss limit at -${abs(realized):,.0f}"
    if not why:
        return False
    events.append({"k": "citylock", "m": m, "why": why})
    for w in workers:
        ev = w.lock(m, why)
        if ev:
            events.append(ev)
    return True


def summarize(days: list[dict], workers: list[Worker]) -> dict:
    total = sum(d["pnl"] for d in days)
    trades = sum(d["trades"] for d in days)
    wins = sum(d["wins"] for d in days)
    per = {w.id: round(sum(d["workers"].get(w.id, 0) for d in days), 2) for w in workers}
    best = max(days, key=lambda d: d["pnl"]) if days else None
    worst = min(days, key=lambda d: d["pnl"]) if days else None
    peak = run = dd = 0.0
    for d in days:
        run += d["pnl"]
        peak = max(peak, run)
        dd = min(dd, run - peak)
    return {
        "days": len(days), "total": round(total, 2), "green": sum(1 for d in days if d["pnl"] > 0),
        "red": sum(1 for d in days if d["pnl"] < 0), "trades": trades, "wins": wins,
        "win_rate": round(wins / trades, 3) if trades else 0.0,
        "best": {"label": best["label"], "pnl": best["pnl"]} if best else None,
        "worst": {"label": worst["label"], "pnl": worst["pnl"]} if worst else None,
        "max_drawdown": round(dd, 2), "workers": per, "n_workers": len(workers),
    }
