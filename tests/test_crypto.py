"""The crypto desk: its own coins, budget and rules, sharing an account with the stock desk."""
from pathlib import Path

from bot.broker import Position, SimBroker
from bot.strategy import Signal

ROOT = Path(__file__).resolve().parents[1]


def _cfg(monkeypatch, **env):
    from bot.config import load_config
    for k in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY", "CONFIRM_LIVE_TRADING", "MAX_CAPITAL", "BOT_MODE", "BROKER", "CRYPTO_MAX_CAPITAL"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return load_config(ROOT / "config.yaml")


def test_families_profiles_and_tradable_filter():
    from bot import crypto as cr
    sh = cr.shards()
    assert len(sh) == 5 and "BTC/USD" in sh[0] and "DOGE/USD" in sh[4]
    assert cr.shards({"BTC/USD", "DOGE/USD"}) == [["BTC/USD"], [], [], [], ["DOGE/USD"]]
    assert cr.profiles()["ETH/USD"]["sector"] == "Layer 1" and cr.is_crypto("BTC/USD") and not cr.is_crypto("AAPL")


def test_desk_config_has_its_own_budget_and_rules(monkeypatch):
    from bot.crypto import desk_config
    c = desk_config(_cfg(monkeypatch, ALPACA_API_KEY="k", ALPACA_SECRET_KEY="s", CRYPTO_MAX_CAPITAL="250"))
    assert c.desk == "crypto" and c.mode == "paper" and c.risk["max_capital"] == 250 and c.risk["min_price"] == 0
    assert c.playbook["entry_window"] is False and c.strategy["max_daily_volatility"] == 0.09 and c.playbook["min_odds_edge"] == 0.6
    live = desk_config(_cfg(monkeypatch, ALPACA_API_KEY="k", ALPACA_SECRET_KEY="s", BOT_MODE="live", MAX_CAPITAL="500", CONFIRM_LIVE_TRADING="yes"))
    assert live.mode == "sim" and "CRYPTO_MAX_CAPITAL" in live.issues[0]          # live crypto needs its own cap
    sch = desk_config(_cfg(monkeypatch, BROKER="schwab", SCHWAB_APP_KEY="k", SCHWAB_APP_SECRET="s", SCHWAB_CALLBACK_URL="https://x",
                           BOT_MODE="live", MAX_CAPITAL="500", CONFIRM_LIVE_TRADING="yes", CRYPTO_MAX_CAPITAL="100"))
    assert sch.mode == "sim" and "no crypto" in sch.issues[0]


def test_desks_share_an_account_but_not_positions(monkeypatch, tmp_path):
    from bot.bots import ExecutionBot
    from bot.crypto import desk_config
    cfg = _cfg(monkeypatch); cfg.root = tmp_path
    broker = SimBroker(100_000)
    stocks, coins = ExecutionBot(cfg, broker=broker), ExecutionBot(desk_config(cfg), broker=broker)
    stocks.handle_signal(Signal("AAPL", "buy", 100, "t"))
    coins.handle_signal(Signal("DOGE/USD", "buy", 0.1234, "t"))
    assert set(stocks.positions()) == {"AAPL"} and set(coins.positions()) == {"DOGE/USD"}
    assert coins._market_open() and coins.snapshot()["positions"][0]["price"] == 0.1234   # fractions of a dollar kept
    # crypto has no day-trade rule: selling a coin bought today is fine
    coins.handle_signal(Signal("DOGE/USD", "sell", 0.13, "take-profit"))
    assert "DOGE/USD" not in broker.positions


def test_alpaca_coin_positions_are_named_like_orders(monkeypatch):
    from bot.broker import AlpacaBroker

    class P:
        def __init__(self, sym, cls):
            self.symbol, self.asset_class, self.qty, self.avg_entry_price, self.current_price = sym, cls, "1", "10", "11"

    class Client:
        def get_all_positions(self):
            return [P("BTCUSD", "crypto"), P("AAPL", "us_equity")]

    b = AlpacaBroker.__new__(AlpacaBroker)
    import threading
    b.client, b._cache, b._lock, b._assets = Client(), {}, threading.RLock(), {}
    assert set(b.get_positions()) == {"BTC/USD", "AAPL"}
