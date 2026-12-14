"""Order execution: Alpaca (paper or live) or an in-memory simulated broker."""
from __future__ import annotations

import math
import threading
import time
from dataclasses import dataclass


@dataclass
class Position:
    symbol: str
    qty: float
    avg_entry: float
    current_price: float
    day_pl: float | None = None   # Alpaca: profit or loss on this position today

    @property
    def market_value(self) -> float:
        return self.qty * self.current_price


class SimBroker:
    def __init__(self, cash: float):
        self.cash = cash
        self.positions: dict[str, Position] = {}
        self.start_equity = cash

    def equity(self) -> float:
        return self.cash + sum(p.market_value for p in self.positions.values())

    def last_equity(self) -> float:
        return self.start_equity

    def get_positions(self) -> dict[str, Position]:
        return dict(self.positions)

    def cash_available(self) -> float:
        return max(self.cash, 0.0)

    def day_trades_left(self) -> int | None:
        return None

    def tradable_qty(self, symbol: str, qty: float) -> float:
        return qty

    def update_price(self, symbol: str, price: float) -> None:
        if symbol in self.positions:
            self.positions[symbol].current_price = price

    def market_order(self, symbol: str, qty: float, side: str, price: float) -> str:
        if side == "buy":
            cost = qty * price
            if cost > self.cash:
                raise RuntimeError("insufficient cash")
            self.cash -= cost
            p = self.positions.get(symbol)
            if p:
                total = p.qty + qty
                p.avg_entry = (p.avg_entry * p.qty + price * qty) / total
                p.qty, p.current_price = total, price
            else:
                self.positions[symbol] = Position(symbol, qty, price, price)
        else:
            p = self.positions.get(symbol)
            if not p:
                raise RuntimeError("no position to sell")
            qty = min(qty, p.qty)
            self.cash += qty * price
            p.qty -= qty
            if p.qty <= 1e-9:
                del self.positions[symbol]
        return f"sim-{symbol}-{side}"


class AlpacaBroker:
    """Real orders through Alpaca. Account, positions and the market clock are cached for a few
    seconds, so the phone page and the bots never flood Alpaca with requests."""

    def __init__(self, api_key: str, secret_key: str, paper: bool):
        from alpaca.trading.client import TradingClient

        self.client = TradingClient(api_key, secret_key, paper=paper)
        self.paper = paper
        self._cache: dict[str, tuple[float, object]] = {}
        self._assets: dict[str, object] = {}
        self._lock = threading.RLock()

    def _cached(self, key: str, ttl: float, fetch):
        with self._lock:
            hit = self._cache.get(key)
            if hit and time.time() - hit[0] < ttl:
                return hit[1]
            val = fetch()
            self._cache[key] = (time.time(), val)
            return val

    def _forget(self) -> None:
        with self._lock:
            self._cache.pop("account", None)
            self._cache.pop("positions", None)

    def account(self):
        return self._cached("account", 3, self.client.get_account)

    def clock(self):
        return self._cached("clock", 30, self.client.get_clock)

    def equity(self) -> float:
        return float(self.account().equity)

    def last_equity(self) -> float:
        return float(self.account().last_equity)  # yesterday's close equity

    def cash_available(self) -> float:
        """Money the bot may spend without borrowing: never uses margin."""
        a = self.account()
        return max(0.0, min(float(a.cash), float(a.buying_power)))

    def market_is_open(self) -> bool:
        return bool(self.clock().is_open)

    def day_trades_left(self) -> int | None:
        """How many more same-day round trips are allowed (None = no limit).
        The pattern-day-trader rule only applies to margin accounts under $25,000."""
        a = self.account()
        if a.pattern_day_trader or float(a.equity) >= 25_000 or float(a.multiplier or 1) <= 1:
            return None
        return max(0, 3 - int(a.daytrade_count or 0))

    def get_positions(self) -> dict[str, Position]:
        def fetch():
            def name(p):   # Alpaca reports coins as BTCUSD; the bot calls them BTC/USD
                crypto = "crypto" in str(getattr(p.asset_class, "value", p.asset_class)).lower()
                return p.symbol[:-3] + "/USD" if crypto and "/" not in p.symbol and p.symbol.endswith("USD") else p.symbol
            def day(p):
                v = getattr(p, "unrealized_intraday_pl", None)
                return float(v) if v not in (None, "") else None
            return {name(p): Position(name(p), float(p.qty), float(p.avg_entry_price), float(p.current_price or 0), day(p))
                    for p in self.client.get_all_positions()}
        return dict(self._cached("positions", 3, fetch))

    def update_price(self, symbol: str, price: float) -> None:
        pass  # Alpaca tracks prices itself

    def asset(self, symbol: str):
        if symbol not in self._assets:
            self._assets[symbol] = self.client.get_asset(symbol.replace("/", ""))
        return self._assets[symbol]

    def tradable_qty(self, symbol: str, qty: float) -> float:
        """Round an order to what Alpaca accepts for this stock (whole shares if not fractionable)."""
        a = self.asset(symbol)
        if not a.tradable or str(getattr(a.status, "value", a.status)) != "active":
            return 0.0
        return round(qty, 4) if a.fractionable else float(math.floor(qty))

    def market_order(self, symbol: str, qty: float, side: str, price: float) -> str:
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import MarketOrderRequest

        try:
            held = self.get_positions().get(symbol)
            crypto = "/" in symbol
            if side == "sell" and held and qty >= held.qty - 1e-6:
                order = self.client.close_position(symbol.replace("/", ""))  # sells the whole position, fractions included
            else:
                order = self.client.submit_order(MarketOrderRequest(
                    symbol=symbol, qty=round(qty, 4),
                    side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
                    time_in_force=TimeInForce.GTC if crypto else TimeInForce.DAY))   # coins: good till cancelled
        finally:
            self._forget()
        return str(getattr(order, "id", "") or order)
