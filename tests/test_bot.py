import pandas as pd

from bot.broker import Position, SimBroker
from bot.risk import RiskManager
from bot.strategy import Signal, evaluate
from bot.universe import load_universe, shard
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PARAMS = dict(fast_sma=3, slow_sma=5, rsi_period=14, rsi_buy_max=101, rsi_sell_min=-1)
LIMITS = dict(max_open_positions=2, position_size_pct=0.1, max_position_pct=0.15, stop_loss_pct=0.07,
              take_profit_pct=0.2, max_daily_loss_pct=0.03, min_price=5, allow_short=False)


def test_universe_has_500_plus_and_shards_cover_all():
    syms = load_universe(ROOT / "tickers.csv")
    assert len(syms) >= 500
    parts = shard(syms, 5)
    assert sorted(sum(parts, [])) == sorted(syms)
    assert max(map(len, parts)) - min(map(len, parts)) <= 1


def test_crossover_signals():
    up = pd.Series([10, 10, 10, 10, 10, 9, 8, 8, 13.0])
    down = pd.Series([10, 10, 10, 10, 10, 11, 12, 12, 7.0])
    assert evaluate("X", up, PARAMS).action == "buy"
    assert evaluate("X", down, PARAMS).action == "sell"
    assert evaluate("X", pd.Series([10.0] * 9), PARAMS) is None


def test_risk_limits():
    r = RiskManager(LIMITS)
    pos = {}
    qty, _ = r.size(Signal("A", "buy", 50, ""), 100_000, pos)
    assert qty == 200                                     # 10% of 100k / $50
    assert r.size(Signal("P", "buy", 2, ""), 100_000, pos)[0] == 0   # penny stock
    assert r.size(Signal("A", "sell", 50, ""), 100_000, pos)[0] == 0  # nothing to sell / no shorting
    full = {"A": Position("A", 1, 1, 1), "B": Position("B", 1, 1, 1)}
    assert r.size(Signal("C", "buy", 50, ""), 100_000, full)[0] == 0  # max positions
    assert r.check_daily_loss(96_000, 100_000) is True
    assert r.size(Signal("D", "buy", 50, ""), 100_000, {})[0] == 0   # halted


def test_stop_loss_and_take_profit():
    r = RiskManager(LIMITS)
    exits = r.exits({"L": Position("L", 10, 100, 92), "W": Position("W", 10, 100, 125),
                     "H": Position("H", 10, 100, 101)})
    assert {s.symbol for s in exits} == {"L", "W"}


def test_sim_broker_round_trip():
    b = SimBroker(10_000)
    b.market_order("A", 10, "buy", 100)
    b.update_price("A", 110)
    assert b.equity() == 10_100
    b.market_order("A", 10, "sell", 110)
    assert b.cash == 10_100 and not b.positions


def _executor(tmp_path):
    from bot.bots import ExecutionBot
    from bot.config import load_config
    cfg = load_config(ROOT / "config.yaml")
    cfg.root = tmp_path
    return ExecutionBot(cfg, broker=SimBroker(100_000))


def test_pause_blocks_buys_but_not_sells(tmp_path):
    ex = _executor(tmp_path)
    ex.handle_signal(Signal("AAA", "buy", 50, "t"))
    assert "AAA" in ex.broker.positions
    ex.paused = True
    ex.handle_signal(Signal("BBB", "buy", 50, "t"))
    assert "BBB" not in ex.broker.positions
    ex.handle_signal(Signal("AAA", "sell", 55, "t"))
    assert "AAA" not in ex.broker.positions


def test_sell_all_and_snapshot(tmp_path):
    ex = _executor(tmp_path)
    for s in ("AAA", "BBB", "CCC"):
        ex.handle_signal(Signal(s, "buy", 40, "t"))
    assert len(ex.snapshot()["positions"]) == 3
    ex.sell_all()
    snap = ex.snapshot()
    assert snap["positions"] == [] and snap["trades"] == 6 and snap["equity"] == 100_000


def test_brain_data_in_snapshot(tmp_path):
    ex = _executor(tmp_path)
    ex.shards = [["AAA"], ["BBB"]]
    ex._process("prices", 0, {"AAA": 40.0})
    sig = Signal("AAA", "buy", 40, "t", bot_id=0)
    ex._process("signal", 0, sig)
    snap = ex.snapshot()
    assert snap["prices"] == {"AAA": 40.0}
    assert snap["signals"][-1] == {"seq": 1, "symbol": "AAA", "action": "buy", "bot": 0}
    ex.sell_all()  # sells decided by the core also show up, marked bot -1
    assert ex.snapshot()["signals"][-1]["bot"] == -1


def test_spending_cap(tmp_path):
    r = RiskManager({**LIMITS, "max_open_positions": 50, "max_capital": 1000})
    # sized from the $1,000 cap, not the $100,000 account: 10% = $100 -> 2 shares at $50
    assert r.size(Signal("A", "buy", 50, ""), 100_000, {})[0] == 2
    # fractional shares: $100 of a $300 stock
    assert r.size(Signal("B", "buy", 300, ""), 100_000, {})[0] == 0.3333
    # $950 already invested -> only $50 of room left
    held = {f"S{i}": Position(f"S{i}", 1, 95, 95) for i in range(10)}
    assert r.size(Signal("C", "buy", 10, ""), 100_000, held)[0] == 5
    full = {f"S{i}": Position(f"S{i}", 1, 100, 100) for i in range(10)}
    qty, why = r.size(Signal("C", "buy", 10, ""), 100_000, full)
    assert qty == 0 and "cap" in why
    # daily loss is measured against the cap: -$40 on a $1,000 cap is -4%
    assert r.check_daily_loss(99_960, 100_000) is True


def test_live_mode_needs_a_cap(tmp_path, monkeypatch):
    import pytest
    from bot.config import load_config
    for k, v in {"BOT_MODE": "live", "ALPACA_API_KEY": "k", "ALPACA_SECRET_KEY": "s",
                 "CONFIRM_LIVE_TRADING": "yes"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("MAX_CAPITAL", raising=False)
    with pytest.raises(ValueError, match="spending cap"):
        load_config(ROOT / "config.yaml")
    monkeypatch.setenv("MAX_CAPITAL", "$1,500")
    assert load_config(ROOT / "config.yaml").risk["max_capital"] == 1500
    monkeypatch.setenv("MAX_CAPITAL", "none")
    assert load_config(ROOT / "config.yaml").risk["max_capital"] is None
    monkeypatch.setenv("MAX_CAPITAL", "lots")
    with pytest.raises(ValueError, match="MAX_CAPITAL"):
        load_config(ROOT / "config.yaml")
