"""The bot against a stand-in Alpaca account: the same calls, fields and enums the real alpaca-py
client gives, so every Alpaca code path (account, clock, assets, orders, positions, history) runs."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace as NS

from alpaca.trading.enums import AccountStatus, AssetClass, AssetStatus, OrderSide, TimeInForce

from bot.bots import ExecutionBot
from bot.broker import AlpacaBroker
from bot.config import load_config
from bot.strategy import Signal


class FakeAlpaca:
    """Behaves like alpaca.trading.client.TradingClient for the calls the bot makes."""

    def __init__(self, equity=10_000.0):
        self.cash = equity
        self.last_equity = equity
        self.pos: dict[str, dict] = {}   # alpaca symbol -> {qty, entry, price, crypto}
        self.orders: list = []
        self.calls: list[str] = []

    def _equity(self):
        return self.cash + sum(p["qty"] * p["price"] for p in self.pos.values())

    def get_account(self):
        self.calls.append("account")
        e = self._equity()
        return NS(equity=str(e), last_equity=str(self.last_equity), cash=str(self.cash), buying_power=str(self.cash * 2),
                  pattern_day_trader=False, multiplier="2", daytrade_count=1, status=AccountStatus.ACTIVE,
                  trading_blocked=False, account_blocked=False, account_number="PA1234567")

    def get_clock(self):
        now = datetime.now(timezone.utc)
        return NS(is_open=True, next_open=now + timedelta(hours=18), next_close=now + timedelta(hours=3))

    def get_all_positions(self):
        return [NS(symbol=s, qty=str(p["qty"]), avg_entry_price=str(p["entry"]), current_price=str(p["price"]),
                   asset_class=AssetClass.CRYPTO if p["crypto"] else AssetClass.US_EQUITY,
                   unrealized_intraday_pl=str((p["price"] - p["entry"]) * p["qty"])) for s, p in self.pos.items()]

    def get_asset(self, symbol):
        return NS(tradable=True, status=AssetStatus.ACTIVE, fractionable=symbol != "BRK.A")

    def _fill(self, symbol, qty, side, price):
        crypto = symbol.endswith("USD") and "/" not in symbol or "/" in symbol
        key = symbol.replace("/", "")
        if side == "buy":
            self.cash -= qty * price
            self.pos[key] = {"qty": qty, "entry": price, "price": price, "crypto": crypto}
        else:
            p = self.pos[key]
            self.cash += qty * p["price"]
            p["qty"] -= qty
            if p["qty"] <= 1e-9:
                del self.pos[key]
        o = NS(id=f"ord-{len(self.orders) + 1}", symbol=key, side=OrderSide.BUY if side == "buy" else OrderSide.SELL,
               filled_qty=str(qty), filled_avg_price=str(price), filled_at=datetime.now(timezone.utc))
        self.orders.append(o)
        return o

    def submit_order(self, req):
        self.calls.append(f"submit {req.symbol} {req.side.value} {req.qty} {req.time_in_force.value}")
        return self._fill(req.symbol, float(req.qty), req.side.value, self.price_of(req.symbol))

    def close_position(self, symbol):
        self.calls.append(f"close {symbol}")
        return self._fill(symbol, self.pos[symbol]["qty"], "sell", self.pos[symbol]["price"])

    def get_orders(self, req):
        return [o for o in self.orders if req.after <= o.filled_at <= req.until]

    def get_portfolio_history(self, req):
        days = [datetime(2026, 12, d, 21, tzinfo=timezone.utc) for d in (7, 8, 9)]
        return NS(timestamp=[int(d.timestamp()) for d in days], equity=[10_000.0, 10_120.0, 10_060.0],
                  profit_loss=[0.0, 120.0, -60.0], profit_loss_pct=[0.0, 0.012, -0.0059])

    prices = {"AAPL": 200.0, "BTCUSD": 90_000.0}

    def price_of(self, symbol):
        return self.prices[symbol.replace("/", "")]


def make(tmp_path, desk="stocks", fake=None):
    cfg = load_config("config.yaml")
    cfg.mode, cfg.root = "paper", tmp_path
    cfg.desk = desk
    cfg.playbook = {**cfg.playbook, "approve_trades": False}
    b = AlpacaBroker.__new__(AlpacaBroker)
    b.client, b.paper, b._cache, b._assets = fake or FakeAlpaca(), True, {}, {}
    import threading
    b._lock = threading.RLock()
    return ExecutionBot(cfg, broker=b), b.client


def test_buy_sell_and_snapshot(tmp_path):
    ex, fake = make(tmp_path)
    msg = ex.handle_signal(Signal("AAPL", "buy", 200.0, "test buy"), approved=True, ai_done=True)
    assert msg == "Buy AAPL sent.", msg
    assert any(c.startswith("submit AAPL buy") and c.endswith(" day") for c in fake.calls)
    assert "AAPL" in ex.positions()
    fake.pos["AAPL"]["price"] = 210.0
    ex.broker._forget()
    held = ex.handle_signal(Signal("AAPL", "sell", 210.0, "target hit"))
    assert held == "Held to avoid a day trade."   # under $25k on margin: same-day sells wait (except stops)
    msg = ex.handle_signal(Signal("AAPL", "sell", 210.0, "stop-loss test"))
    assert msg == "Sell AAPL sent." and "close AAPL" in fake.calls
    snap = ex.snapshot()
    json.dumps(snap)   # the phone reads this as JSON
    b = snap["broker"]
    assert b["connected"] and b["account"] == "••••4567" and b["status"] == "ACTIVE" and b["market_open"]
    assert snap["recent_trades"][0]["profit"] > 0
    ex.risk_sweep()   # stops, AI, P&L tick, calendar
    day = ex.calendar.detail(datetime.now(timezone.utc).date().isoformat())
    assert len(day["trades"]) == 2 and day["wins"] == 1


def test_crypto_uses_gtc_and_only_sees_coins(tmp_path):
    ex, fake = make(tmp_path, desk="crypto")
    fake.pos["AAPL"] = {"qty": 1, "entry": 200, "price": 200, "crypto": False}
    msg = ex.handle_signal(Signal("BTC/USD", "buy", 90_000.0, "test"), approved=True, ai_done=True)
    assert msg == "Buy BTC/USD sent.", msg
    assert any(c.startswith("submit BTC/USD buy") and c.endswith(" gtc") for c in fake.calls)
    assert set(ex.positions()) == {"BTC/USD"}   # the stock desk's AAPL is not the crypto desk's


def test_calendar_backfill_and_orders_from_alpaca(tmp_path):
    ex, fake = make(tmp_path)
    for _ in range(100):
        if ex.calendar.days.get("2026-12-08"):
            break
        import time
        time.sleep(.02)
    days = ex.calendar.month_summary()
    assert days["2026-12-08"]["pnl"] == 120 and days["2026-12-09"]["pnl"] == -60
    assert "2026-12-07" not in days     # nothing happened that day
    fake.orders.append(NS(id="x", symbol="MSFT", side=OrderSide.BUY, filled_qty="3", filled_avg_price="400",
                          filled_at=datetime(2026, 12, 8, 15, tzinfo=timezone.utc)))
    d = ex.calendar.detail("2026-12-08", ex.broker)
    assert d["source"] == "broker" and d["trades"][0]["symbol"] == "MSFT" and d["trades"][0]["action"] == "buy"


def test_crypto_desk_day_pnl_ignores_stocks_on_shared_account(tmp_path):
    ex, fake = make(tmp_path, desk="crypto")
    fake.pos["AAPL"] = {"qty": 10, "entry": 200, "price": 260, "crypto": False}   # stocks up $600 today
    fake.pos["BTCUSD"] = {"qty": 0.01, "entry": 90_000, "price": 89_000, "crypto": True}   # coins down $10
    snap = ex.snapshot()
    assert snap["day_pnl"] == -10.0
