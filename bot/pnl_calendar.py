"""Daily profit-and-loss calendar for the phone's Calendar tab.

Each day keeps: start and end account value, profit or loss in dollars and percent,
the high and low of the day, every buy and sell (with the profit on each sell),
wins and losses, and a small chart of the account value through the day.

Saved in state/calendar.json (calendar_crypto.json for the crypto desk). On Alpaca,
days from before the bot started (or lost when the server restarted) are filled in
from Alpaca's own daily account history, and a tapped day's orders are read from Alpaca.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

log = logging.getLogger("bot")

KEEP_DAYS = 400
CURVE_EVERY = 600      # one chart point every 10 minutes
SAVE_EVERY = 300


class PnLCalendar:
    def __init__(self, path: Path):
        self.path = path
        self.lock = threading.RLock()
        self.days: dict[str, dict] = {}
        self._last_point = 0.0
        self._last_save = 0.0
        self.backfilled = False
        try:
            self.days = json.loads(path.read_text()).get("days", {})
        except Exception:
            self.days = {}

    # ------------------------------------------------------------------ updates
    def _day(self, key: str, equity: float, start: float) -> dict:
        d = self.days.get(key)
        if d is None or d.get("source") == "broker":   # the bot's own record replaces Alpaca's summary
            old = d or {}
            d = self.days[key] = {"start": round(start or equity, 2), "end": round(equity, 2), "pnl": 0.0, "pct": 0.0,
                                  "high": round(equity, 2), "low": round(equity, 2), "realized": 0.0,
                                  "wins": 0, "losses": 0, "trades": [], "curve": [], "source": "bot",
                                  **({"broker_pnl": old["pnl"]} if "pnl" in old else {})}
        return d

    def update(self, equity: float, day_start: float, today: date | None = None) -> None:
        """Called every few seconds by the trading bot with the account value."""
        if not equity:
            return
        key = (today or datetime.now(timezone.utc).date()).isoformat()
        with self.lock:
            d = self._day(key, equity, day_start)
            if day_start:
                d["start"] = round(day_start, 2)
            d["end"] = round(equity, 2)
            d["pnl"] = round(equity - d["start"], 2)
            d["pct"] = round((equity / d["start"] - 1) * 100, 3) if d["start"] else 0.0
            d["high"] = round(max(d["high"], equity), 2)
            d["low"] = round(min(d["low"], equity), 2)
            now = time.time()
            if now - self._last_point >= CURVE_EVERY or not d["curve"]:
                self._last_point = now
                d["curve"].append([int(now), round(equity, 2)])
                d["curve"] = d["curve"][-160:]
            if now - self._last_save >= SAVE_EVERY:
                self.save()

    def on_trade(self, trade: dict, equity: float, day_start: float) -> None:
        """A buy or sell went in (trade = the same dict the Trades tab shows)."""
        key = datetime.now(timezone.utc).date().isoformat()
        with self.lock:
            d = self._day(key, equity, day_start)
            d["trades"].append({k: trade.get(k) for k in ("time", "symbol", "action", "qty", "price", "profit", "reason", "setup")})
            d["trades"] = d["trades"][-200:]
            p = trade.get("profit")
            if p is not None:
                d["realized"] = round(d["realized"] + p, 2)
                d["wins" if p >= 0 else "losses"] += 1
            self.save()

    # ------------------------------------------------------------------ broker history
    def backfill(self, broker) -> None:
        """Fill in past days from Alpaca's daily account history (runs once, in the background)."""
        client = getattr(broker, "client", None)
        if client is None or self.backfilled:
            return
        self.backfilled = True

        def run():
            try:
                from alpaca.trading.requests import GetPortfolioHistoryRequest
                h = client.get_portfolio_history(GetPortfolioHistoryRequest(period="1A", timeframe="1D"))
                ts, eq, pl, pc = h.timestamp or [], h.equity or [], h.profit_loss or [], h.profit_loss_pct or []
                added = 0
                with self.lock:
                    for i, t in enumerate(ts):
                        if i >= len(eq) or eq[i] in (None, 0):
                            continue
                        key = datetime.fromtimestamp(t, timezone.utc).date().isoformat()
                        if key in self.days and self.days[key].get("source") == "bot":
                            continue
                        p = float(pl[i] or 0) if i < len(pl) else 0.0
                        e = float(eq[i])
                        if p == 0 and (i == 0 or eq[i - 1] == eq[i]):
                            continue   # nothing happened (weekend/holiday, or before the account was funded)
                        self.days[key] = {"start": round(e - p, 2), "end": round(e, 2), "pnl": round(p, 2),
                                          "pct": round(float(pc[i] or 0) * 100, 3) if i < len(pc) else 0.0,
                                          "source": "broker"}
                        added += 1
                    self.save()
                log.info("calendar: %d past days filled in from the broker", added)
            except Exception as e:
                log.warning("calendar: could not read past days from the broker: %s", e)

        threading.Thread(target=run, daemon=True).start()

    def broker_orders(self, broker, key: str) -> list[dict]:
        """Filled orders on one day, read from Alpaca (for days the bot has no record of)."""
        client = getattr(broker, "client", None)
        if client is None:
            return []
        try:
            from alpaca.trading.enums import QueryOrderStatus
            from alpaca.trading.requests import GetOrdersRequest
            day = date.fromisoformat(key)
            start = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
            orders = client.get_orders(GetOrdersRequest(status=QueryOrderStatus.CLOSED, after=start,
                                                        until=start + timedelta(days=1), limit=200))
            out = []
            for o in orders:
                if not o.filled_at or not float(o.filled_qty or 0):
                    continue
                out.append({"time": o.filled_at.isoformat(), "symbol": o.symbol,
                            "action": str(getattr(o.side, "value", o.side)).lower(),
                            "qty": float(o.filled_qty), "price": round(float(o.filled_avg_price or 0), 4),
                            "profit": None, "reason": "from your Alpaca orders", "setup": None})
            return sorted(out, key=lambda t: t["time"])
        except Exception as e:
            log.warning("calendar: could not read orders for %s: %s", key, e)
            return []

    # ------------------------------------------------------------------ reading
    def month_summary(self) -> dict:
        """Every day's headline numbers (small: no trades or charts)."""
        with self.lock:
            return {k: {"pnl": d.get("pnl", 0), "pct": d.get("pct", 0),
                        "n": len(d.get("trades", [])), "src": d.get("source", "bot")}
                    for k, d in sorted(self.days.items())}

    def detail(self, key: str, broker=None) -> dict | None:
        with self.lock:
            d = self.days.get(key)
            d = json.loads(json.dumps(d)) if d else None
        if d is None:
            return None
        if not d.get("trades") and broker is not None:
            d["trades"] = self.broker_orders(broker, key)
        sells = [t for t in d.get("trades", []) if t.get("profit") is not None]
        by_sym: dict[str, float] = {}
        for t in sells:
            by_sym[t["symbol"]] = round(by_sym.get(t["symbol"], 0) + t["profit"], 2)
        d["by_symbol"] = sorted(by_sym.items(), key=lambda kv: -kv[1])
        d["best"] = max(sells, key=lambda t: t["profit"], default=None)
        d["worst"] = min(sells, key=lambda t: t["profit"], default=None)
        d["unrealized"] = round(d.get("pnl", 0) - d.get("realized", 0), 2) if d.get("source") == "bot" else None
        d["date"] = key
        return d

    def save(self) -> None:
        with self.lock:
            if len(self.days) > KEEP_DAYS:
                for k in sorted(self.days)[:-KEEP_DAYS]:
                    del self.days[k]
            self._last_save = time.time()
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text(json.dumps({"days": self.days}, separators=(",", ":")))
                tmp.replace(self.path)
            except Exception as e:
                log.warning("calendar: could not save: %s", e)
