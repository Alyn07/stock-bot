"""Risk manager: decides whether a signal becomes an order, and how big."""
from __future__ import annotations

import math
from datetime import date

from .broker import Position
from .strategy import Signal
from .playbook import rp


class RiskManager:
    def __init__(self, limits: dict):
        self.r = limits
        self.halted = False

    @property
    def cap(self) -> float | None:
        """Most money the bot may have in stocks at once (None = no cap)."""
        return self.r.get("max_capital")

    def budget(self, equity: float) -> float:
        """The money the bot sizes trades from: the cap, or the whole account if smaller."""
        return min(equity, self.cap) if self.cap else equity

    @staticmethod
    def invested(positions: dict[str, Position]) -> float:
        return sum(max(p.market_value, 0) for p in positions.values())

    def check_daily_loss(self, equity: float, start_of_day_equity: float) -> bool:
        if start_of_day_equity > 0:
            # With a cap, a 3% limit means 3% of the cap, not 3% of the whole account.
            dd = (equity - start_of_day_equity) / self.budget(start_of_day_equity)
            if dd <= -self.r["max_daily_loss_pct"]:
                self.halted = True
        return self.halted

    def exits(self, positions: dict[str, Position], plans: dict | None = None, today=None) -> list[Signal]:
        """Stop-loss / take-profit checks across all open positions. A position bought with an exit
        plan follows its plan: its own stop and target, the stop raised to the buy price once the
        trade is up 1x its risk, and a sale after max_days."""
        out = []
        plans = plans or {}
        for p in positions.values():
            if p.avg_entry <= 0 or p.qty <= 0:
                continue
            plan = plans.get(p.symbol)
            if plan:
                px = p.current_price
                plan["high"] = max(plan.get("high", plan["entry"]), px)
                be, a = plan.get("breakeven_after_r"), plan.get("atr") or plan["risk_per_share"] / 1.5
                if be and not plan.get("at_breakeven") and px >= plan["entry"] + be * plan["risk_per_share"]:
                    plan["stop"], plan["at_breakeven"] = max(plan["stop"], plan["entry"]), True
                if plan.get("at_breakeven") and plan.get("trail_atr"):   # sell high: the stop follows the price up
                    k = 1.0 if plan.get("ran") else float(plan["trail_atr"])
                    plan["stop"] = max(plan["stop"], rp(plan["high"] - k * a))
                if px <= plan["stop"]:
                    kind = ("trailing stop" if plan["stop"] > plan["entry"] else "breakeven stop") if plan.get("at_breakeven") else "stop-loss (plan)"
                    out.append(Signal(p.symbol, "sell", px, f"{kind} {px / p.avg_entry - 1:+.1%}"))
                elif px >= plan["target"]:
                    if plan.get("let_winners_run") and plan.get("trail_atr"):
                        if not plan.get("ran"):   # target reached: keep riding, but sell on the first 1-day-range dip
                            plan["ran"], plan["at_breakeven"] = True, True
                            plan["stop"] = max(plan["stop"], rp(px - a))
                    else:
                        out.append(Signal(p.symbol, "sell", px, f"target hit {px / p.avg_entry - 1:+.1%}"))
                elif today and plan.get("opened") and plan.get("max_days") and \
                        (today - date.fromisoformat(plan["opened"])).days >= plan["max_days"] * 7 / 5:
                    out.append(Signal(p.symbol, "sell", px, f"time limit ({plan['max_days']} trading days) {px / p.avg_entry - 1:+.1%}"))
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

        base = self.budget(equity)
        target = base * self.r["position_size_pct"]
        per_stock_room = base * self.r["max_position_pct"] - (held.market_value if held else 0)
        dollars = min(target, per_stock_room)
        if self.cap:
            room = self.cap - self.invested(positions)
            if room < 1:
                return 0, f"spending cap of ${self.cap:,.0f} reached"
            dollars = min(dollars, room)
        if self.r.get("fractional_shares", True):
            # Fractional shares let a small cap still spread across many stocks.
            if dollars < 1:
                return 0, "position already at max size"
            qty = math.floor(dollars / sig.price * 10_000) / 10_000
        else:
            if dollars < sig.price:
                return 0, "less than one share fits (turn on fractional_shares)"
            qty = math.floor(dollars / sig.price)
        return (qty, "ok") if qty > 0 else (0, "too small")
