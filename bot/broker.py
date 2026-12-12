"""Order execution: Alpaca (paper or live) or an in-memory simulated broker."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Position:
    symbol: str
    qty: float
    avg_entry: float
    current_price: float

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
    def __init__(self, api_key: str, secret_key: str, paper: bool):
        from alpaca.trading.client import TradingClient

        self.client = TradingClient(api_key, secret_key, paper=paper)

    def equity(self) -> float:
        return float(self.client.get_account().equity)

    def last_equity(self) -> float:
        return float(self.client.get_account().last_equity)  # yesterday's close equity

    def market_is_open(self) -> bool:
        return bool(self.client.get_clock().is_open)

    def get_positions(self) -> dict[str, Position]:
        return {
            p.symbol: Position(p.symbol, float(p.qty), float(p.avg_entry_price), float(p.current_price))
            for p in self.client.get_all_positions()
        }

    def update_price(self, symbol: str, price: float) -> None:
        pass  # Alpaca tracks prices itself

    def market_order(self, symbol: str, qty: float, side: str, price: float) -> str:
        from alpaca.trading.enums import OrderSide, TimeInForce
        from alpaca.trading.requests import MarketOrderRequest

        order = self.client.submit_order(
            MarketOrderRequest(
                symbol=symbol,
                qty=round(qty, 4),
                side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
                time_in_force=TimeInForce.DAY,
            )
        )
        return str(order.id)
