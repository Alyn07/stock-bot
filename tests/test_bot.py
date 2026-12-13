import pandas as pd

from bot.broker import Position, SimBroker
from bot.risk import RiskManager
from bot.strategy import Signal, evaluate
from bot.universe import load_universe, shard
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PARAMS = dict(fast_sma=3, slow_sma=5, rsi_period=14, rsi_buy_max=101, rsi_sell_min=-1, min_research_score=0)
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
    """Anything missing for real money falls back to the simulator and says why; it never crashes."""
    import pytest
    from bot.config import load_config
    for k, v in {"BOT_MODE": "live", "ALPACA_API_KEY": "k", "ALPACA_SECRET_KEY": "s",
                 "CONFIRM_LIVE_TRADING": "yes"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("MAX_CAPITAL", raising=False)
    cfg = load_config(ROOT / "config.yaml")
    assert cfg.mode == "sim" and "spending cap" in cfg.issues[0]
    monkeypatch.setenv("MAX_CAPITAL", "$1,500")
    cfg = load_config(ROOT / "config.yaml")
    assert cfg.mode == "live" and cfg.risk["max_capital"] == 1500 and not cfg.issues
    monkeypatch.setenv("CONFIRM_LIVE_TRADING", "no")
    assert load_config(ROOT / "config.yaml").mode == "sim"
    monkeypatch.setenv("CONFIRM_LIVE_TRADING", "yes")
    monkeypatch.setenv("MAX_CAPITAL", "none")
    assert load_config(ROOT / "config.yaml").risk["max_capital"] is None
    monkeypatch.setenv("MAX_CAPITAL", "lots")
    with pytest.raises(ValueError, match="MAX_CAPITAL"):
        load_config(ROOT / "config.yaml")


def test_auto_mode_connects_when_keys_are_added(monkeypatch):
    from bot.config import load_config
    monkeypatch.setenv("BOT_MODE", "auto")
    monkeypatch.setenv("ALPACA_API_KEY", "")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "")
    assert load_config(ROOT / "config.yaml").mode == "sim"
    monkeypatch.setenv("ALPACA_API_KEY", "k")
    monkeypatch.setenv("ALPACA_SECRET_KEY", "s")
    assert load_config(ROOT / "config.yaml").mode == "paper"
    monkeypatch.setenv("BOT_MODE", "paper")
    monkeypatch.setenv("ALPACA_API_KEY", "")
    cfg = load_config(ROOT / "config.yaml")
    assert cfg.mode == "sim" and "Not connected" in cfg.issues[0]


RESEARCH = dict(fast_sma=10, slow_sma=30, rsi_period=14, rsi_buy_max=70, rsi_sell_min=30,
                min_research_score=60, trend_sma=50, min_volume_ratio=1.1, max_daily_volatility=0.03)


def _bars(closes, volumes=None):
    import numpy as np
    closes = list(closes)
    return pd.DataFrame({"close": closes, "volume": volumes or [1e6] * len(closes)})


def test_research_scores_a_healthy_uptrend_high_and_a_downtrend_low():
    from bot.strategy import research
    import numpy as np
    rng = np.random.default_rng(1)
    up = 100 * np.cumprod(1 + 0.004 + rng.normal(0, 0.006, 80))
    vol = [1e6] * 77 + [1.6e6] * 3
    score, notes = research(_bars(up, vol), RESEARCH, peer_momentum=0.0)
    assert score >= 80 and len(notes) == 6 and all(n[0] in "✓✗" for n in notes)
    down = 100 * np.cumprod(1 - 0.004 + rng.normal(0, 0.006, 80))
    assert research(_bars(down), RESEARCH, peer_momentum=0.0)[0] < 60


def test_buy_needs_research_score():
    from bot.strategy import evaluate
    # a sharp bounce after a long fall: the crossover fires, then research decides
    closes = [200 - i for i in range(70)] + [130, 129, 128, 127, 126, 140, 150, 160, 170, 185]
    sig = evaluate("X", _bars(closes), {**RESEARCH, "min_research_score": 0})
    assert sig and sig.action == "buy" and len(sig.notes) == 7   # the trigger + six checks
    assert any("Too jumpy" in n for n in sig.notes)             # research flags the wild swings
    assert evaluate("X", _bars(closes), {**RESEARCH, "min_research_score": sig.score + 1}) is None


def test_hourly_pnl_report(tmp_path, monkeypatch):
    import time as t
    from bot.pnl import PnLReporter
    sent = []
    monkeypatch.setenv("NTFY_TOPIC", "test-topic")
    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout: sent.append(req) or type("R", (), {"close": lambda s: None})())
    rep = PnLReporter(every_minutes=60, market_hours_only=True, path=tmp_path / "pnl.csv")
    pos = {"A": Position("A", 10, 100, 103), "B": Position("B", 5, 50, 48)}
    assert rep.tick(10_000, 10_000, pos, market_open=True) is None        # not due yet
    rep.on_trade("sell", 2, 110, 100)                                      # +$20 locked in
    rep.hour_start_time -= 3600
    r = rep.tick(10_050, 9_900, pos, market_open=True)
    assert r["hour_pnl"] == 50 and r["day_pnl"] == 150 and r["realized_hour"] == 20
    assert r["unrealized"] == 20 and r["best"] == ["A", 30] and r["worst"] == ["B", -10] and r["win_rate"] == 100
    assert (tmp_path / "pnl.csv").read_text().count("\n") == 2
    t.sleep(0.2)
    assert sent and sent[0].full_url.endswith("/test-topic") and b"Today: +$150.00" in sent[0].data
    # market closed: no hourly reports, but one closing report when the market shuts
    rep.hour_start_time -= 3600
    assert rep.tick(10_060, 9_900, pos, market_open=False)["kind"] == "close"
    rep.hour_start_time -= 3600
    assert rep.tick(10_060, 9_900, pos, market_open=False) is None


def test_tap_a_stock_info(tmp_path):
    """The bubble you get when you tap a stock: company facts, research, indicators, position."""
    from bot.strategy import stock_stats
    from bot.universe import load_profiles
    profiles = load_profiles(ROOT / "tickers.csv")
    assert profiles["AAPL"]["name"].startswith("Apple") and profiles["AAPL"]["etfs"][-1] == "XLK"
    assert all(p["name"] and p["sector"] for p in profiles.values())
    ex = _executor(tmp_path)
    ex.shards, ex.profiles = [["AAPL"], ["MSFT"]], profiles
    params = ex.cfg.strategy
    st = stock_stats(_bars([100 + i * .5 for i in range(80)]), params)
    assert st["score"] >= 0 and len(st["notes"]) == 6 and st["trend"] == "up" and len(st["closes"]) == 60
    ex._process("stats", 0, {"AAPL": st})
    ex.handle_signal(Signal("AAPL", "buy", 100, "t", bot_id=0))
    info = ex.stock_info("aapl")
    assert info["bot"] == 0 and info["profile"]["sector"] == "Information Technology"
    assert info["stats"]["rsi"] == st["rsi"] and info["position"]["stop"] == 96.0 and info["trades"]
    assert ex.stock_info("NOPE") is None


def test_bad_keys_fall_back_to_simulator(monkeypatch):
    import logging
    import bot.broker
    from bot.config import load_config
    from main import connect_broker

    class Rejected(Exception):
        status_code = 401

    class FakeAlpaca:
        def __init__(self, *a, **k):
            pass

        def account(self):
            raise Rejected("unauthorized")

    monkeypatch.setattr(bot.broker, "AlpacaBroker", FakeAlpaca)
    for k, v in {"BOT_MODE": "paper", "ALPACA_API_KEY": "k", "ALPACA_SECRET_KEY": "s"}.items():
        monkeypatch.setenv(k, v)
    cfg = load_config(ROOT / "config.yaml")
    assert connect_broker(cfg, logging.getLogger("t")) is None
    assert cfg.mode == "sim" and "rejected your keys" in cfg.issues[0]


def test_live_keys_in_practice_mode_get_a_clear_message(monkeypatch):
    import logging
    import bot.broker
    from bot.config import load_config
    from main import connect_broker

    class Rejected(Exception):
        status_code = 401

    class LiveOnly:
        def __init__(self, *a, paper=True, **k):
            self.paper = paper

        def account(self):
            if self.paper:
                raise Rejected("unauthorized")
            return object()

    monkeypatch.setattr(bot.broker, "AlpacaBroker", LiveOnly)
    for k, v in {"BOT_MODE": "paper", "ALPACA_API_KEY": "k", "ALPACA_SECRET_KEY": "s"}.items():
        monkeypatch.setenv(k, v)
    cfg = load_config(ROOT / "config.yaml")
    assert connect_broker(cfg, logging.getLogger("t")) is None
    assert cfg.mode == "sim" and "LIVE" in cfg.issues[0]


def test_never_borrows_and_avoids_day_trades(tmp_path):
    class SmallMargin(SimBroker):
        left = 3

        def day_trades_left(self):
            return self.left

    ex = _executor(tmp_path)
    ex.broker = SmallMargin(100_000)
    ex.broker.cash = 500  # only $500 in cash: a $2,000 buy shrinks to fit
    ex.handle_signal(Signal("AAA", "buy", 100, "t"))
    assert 0 < ex.broker.positions["AAA"].qty * 100 <= 500
    # take-profit on a stock bought today waits for tomorrow; a stop-loss may still use a day trade
    ex.handle_signal(Signal("AAA", "sell", 107, "take-profit 7%"))
    assert "AAA" in ex.broker.positions and "day trade" in ex.notices[0]["text"]
    ex.broker.left = 0
    ex.handle_signal(Signal("AAA", "sell", 95, "stop-loss -5%"))
    assert "AAA" in ex.broker.positions          # no day trades left: hold
    ex.broker.left = 2
    ex.handle_signal(Signal("AAA", "sell", 95, "stop-loss -5%"))
    assert "AAA" not in ex.broker.positions
    assert ex.snapshot()["broker"]["broker"] == "Simulator"


def test_made_password_is_stable_with_a_secret_key(monkeypatch):
    from bot.dashboard import made_password
    monkeypatch.setenv("ALPACA_SECRET_KEY", "secret-one")
    a = made_password()
    assert a == made_password() and len(a) == 14
    monkeypatch.setenv("ALPACA_SECRET_KEY", "secret-two")
    assert made_password() != a
