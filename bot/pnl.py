"""Hourly profit-and-loss (P&L) reports.

Every `every_minutes` (default 60) the trading bot writes a report:
  * on your phone dashboard (P&L tab)
  * in logs/pnl.csv
  * as a push notification to your iPhone, if NTFY_TOPIC is set (free ntfy app, see README)

In paper/live mode, reports are sent while the market is open, plus one closing report.
"""
from __future__ import annotations

import csv
import logging
import os
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("bot")


def _money(x: float) -> str:
    return f"{'-' if x < 0 else '+'}${abs(x):,.2f}"


class PnLReporter:
    def __init__(self, every_minutes: float, market_hours_only: bool, path: Path):
        self.every = every_minutes * 60
        self.market_hours_only = market_hours_only
        self.path = path
        self.reports: list[dict] = []
        self.hour_start_equity: float | None = None
        self.hour_start_time = time.time()
        self.realized_hour = 0.0   # profit locked in by sells this hour
        self.realized_day = 0.0
        self.trades_hour = 0
        self.wins = self.losses = 0
        self.was_open = False
        self.topic = os.getenv("NTFY_TOPIC", "").strip()
        self.prefix = ""   # "Crypto: " on the crypto desk
        self.server = os.getenv("NTFY_SERVER", "https://ntfy.sh").rstrip("/")

    # called by the trading bot ------------------------------------------------
    def on_trade(self, action: str, qty: float, price: float, entry: float | None) -> None:
        self.trades_hour += 1
        if action == "sell" and entry:
            gain = (price - entry) * qty
            self.realized_hour += gain
            self.realized_day += gain
            if gain >= 0:
                self.wins += 1
            else:
                self.losses += 1

    def new_day(self) -> None:
        self.realized_day = 0.0

    def tick(self, equity: float, day_start_equity: float, positions: dict, market_open: bool) -> dict | None:
        """Write a report if one is due. Returns the report, if any."""
        if self.hour_start_equity is None:
            self.hour_start_equity = equity
        closing = self.was_open and not market_open
        self.was_open = market_open
        due = time.time() - self.hour_start_time >= self.every
        if self.market_hours_only and not market_open and not closing:
            # Market closed: keep the hour window fresh so the first report after the open covers market time.
            if due:
                self._reset(equity)
            return None
        if not (due or closing):
            return None
        return self._report(equity, day_start_equity, positions, closing)

    # --------------------------------------------------------------------------
    def _reset(self, equity: float) -> None:
        self.hour_start_equity = equity
        self.hour_start_time = time.time()
        self.realized_hour = 0.0
        self.trades_hour = 0

    def _report(self, equity: float, day_start: float, positions: dict, closing: bool) -> dict:
        unreal = {s: (p.current_price - p.avg_entry) * p.qty for s, p in positions.items() if p.avg_entry}
        best = max(unreal.items(), key=lambda kv: kv[1], default=None)
        worst = min(unreal.items(), key=lambda kv: kv[1], default=None)
        hour = equity - self.hour_start_equity
        day = equity - day_start
        closed = self.wins + self.losses
        rep = {
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "kind": "close" if closing else "hourly",
            "equity": round(equity, 2),
            "hour_pnl": round(hour, 2),
            "hour_pct": round(hour / self.hour_start_equity * 100, 3) if self.hour_start_equity else 0,
            "day_pnl": round(day, 2),
            "realized_hour": round(self.realized_hour, 2),
            "realized_day": round(self.realized_day, 2),
            "unrealized": round(sum(unreal.values()), 2),
            "trades_hour": self.trades_hour,
            "positions": len(positions),
            "win_rate": round(self.wins / closed * 100) if closed else None,
            "best": [best[0], round(best[1], 2)] if best else None,
            "worst": [worst[0], round(worst[1], 2)] if worst else None,
        }
        self.reports.append(rep)
        self.reports = self.reports[-72:]
        self._write(rep)
        log.info("P&L %s: hour %s, today %s, equity $%s", rep["kind"], _money(hour), _money(day), f"{equity:,.0f}")
        self._notify(rep)
        self._reset(equity)
        return rep

    def _write(self, rep: dict) -> None:
        self.path.parent.mkdir(exist_ok=True)
        new = not self.path.exists()
        with open(self.path, "a", newline="") as f:
            w = csv.writer(f)
            cols = ["time", "kind", "equity", "hour_pnl", "day_pnl", "realized_hour", "unrealized", "trades_hour", "positions"]
            if new:
                w.writerow(cols)
            w.writerow([rep[c] for c in cols])

    @staticmethod
    def message(rep: dict) -> tuple[str, str]:
        title = f"{'Closing' if rep['kind'] == 'close' else 'Hourly'} P&L: {_money(rep['hour_pnl'])} this hour"
        lines = [
            f"Today: {_money(rep['day_pnl'])}  ·  Account: ${rep['equity']:,.0f}",
            f"Locked in this hour: {_money(rep['realized_hour'])}  ·  Open positions: {_money(rep['unrealized'])}",
            f"{rep['trades_hour']} trades this hour  ·  {rep['positions']} positions"
            + (f"  ·  {rep['win_rate']}% of sells profitable" if rep["win_rate"] is not None else ""),
        ]
        if rep["best"]:
            lines.append(f"Best: {rep['best'][0]} {_money(rep['best'][1])}  ·  Worst: {rep['worst'][0]} {_money(rep['worst'][1])}")
        return title, "\n".join(lines)

    def push(self, title: str, body: str, tags: str = "bell") -> None:
        """A phone alert (fills, stops, targets, tickets waiting for your yes). Needs NTFY_TOPIC."""
        if not self.topic:
            return

        def send():
            try:
                req = urllib.request.Request(f"{self.server}/{self.topic}", data=body.encode(), method="POST",
                                             headers={"Title": (self.prefix + title).encode("ascii", "ignore").decode(), "Tags": tags})
                urllib.request.urlopen(req, timeout=10).close()
            except Exception as e:
                log.warning("could not send alert: %s", e)

        threading.Thread(target=send, daemon=True).start()

    def _notify(self, rep: dict) -> None:
        if not self.topic:
            return
        title, body = self.message(rep)

        def send():
            try:
                req = urllib.request.Request(
                    f"{self.server}/{self.topic}", data=body.encode(), method="POST",
                    headers={"Title": (self.prefix + title).encode("ascii", "ignore").decode(), "Tags": "chart_with_upwards_trend"
                             if rep["hour_pnl"] >= 0 else "chart_with_downwards_trend"})
                urllib.request.urlopen(req, timeout=10).close()
            except Exception as e:
                log.warning("could not send P&L notification: %s", e)

        threading.Thread(target=send, daemon=True).start()
