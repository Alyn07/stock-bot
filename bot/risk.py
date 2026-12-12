"""Risk manager: decides whether a signal becomes an order, and how big."""
from __future__ import annotations

import math

from .broker import Position
from .strategy import Signal


class RiskManager:
    def __init__(self, limits: dict):
        self.r = limits
        self.halted = False

    def check_daily_loss(self, equity: float, start_of_day_equity: float) -> bool:
        if start_of_day_equity > 0:
            dd = (equity - start_of_day_equity) / start_of_day_equity
            if dd <= -self.r["max_daily_loss_pct"]:
                self.halted = True
        return self.halted

    def exits(self, positions: dict[str, Position]) -> list[Signal]:
        """Stop-loss / take-profit checks across all open positions."""
        out = []
        for p in positions.values():
            if p.avg_entry <= 0 or p.qty <= 0:
                continue
            chg = p.current_price / p.avg_entry - 1
            if chg <= -self.r["stop_loss_pct"]:
                out.append(Signal(p.symbol, "sell", p.current_price, f"stop-loss {chg:.1%}"))
            elif chg >= self.r["take_profit_pct"]:
                out.append(Signal(p.symbol, "sell", p.current_price, f"take-profit {chg:.1%}"))
        return out

    def size(self, sig: Signal, equity: float, positions: dict[str, Position]) -> tuple[float, str]:
        """Return (qty, reason). qty == 0 means rejected."""
        held = positions.get(sig.symbol)

        if sig.action == "sell":
            if not held or held.qty <= 0:
                return 0, "no position to sell" + ("" if self.r.get("allow_short") else " (shorting disabled)")
            return held.qty, "close position"

        if self.halted:
            return 0, "daily loss limit hit; new buys halted"
        if sig.price < self.r["min_price"]:
            return 0, f"price below ${self.r['min_price']}"
        if not held and len(positions) >= self.r["max_open_positions"]:
            return 0, "max open positions reached"

        target = equity * self.r["position_size_pct"]
        cap = equity * self.r["max_position_pct"] - (held.market_value if held else 0)
        dollars = min(target, cap)
        if dollars <= sig.price:
            return 0, "position already at max size"
        qty = math.floor(dollars / sig.price)
        return (qty, "ok") if qty > 0 else (0, "too small")
