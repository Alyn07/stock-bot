"""The trading playbook: setups, exit plans, Time Machine, sizing, risk checks, tickets."""
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from bot.broker import Position, SimBroker
from bot.playbook import (ET, exit_plan, in_entry_window, pre_trade_checks, setups, size_by_risk,
                          time_machine)
from bot.risk import RiskManager
from bot.strategy import Signal

ROOT = Path(__file__).resolve().parents[1]
LIM = {"stop_loss_pct": 0.04, "reward_risk": 1.5, "max_hold_days": 10, "min_stop_pct": 0.015,
       "max_loss_per_trade_pct": 0.005, "max_trades_per_day": 3, "min_reward_risk": 1.5, "min_odds_edge": 0.75}


def _bars(close, vol_last=2.0, spread=0.01):
    c = np.asarray(close, float)
    v = np.full(len(c), 1e6)
    v[-1] *= vol_last
    return pd.DataFrame({"close": c, "high": c * (1 + spread), "low": c * (1 - spread), "volume": v})


def test_breakout_needs_a_new_high_and_volume():
    base = list(100 + np.sin(np.arange(60)) * 2)
    assert "breakout" in [s["key"] for s in setups(_bars(base + [106.0]))]
    assert "breakout" not in [s["key"] for s in setups(_bars(base + [106.0], vol_last=1.0))]   # no volume
    assert "breakout" not in [s["key"] for s in setups(_bars(base + [101.0]))]                 # no new high


def test_bull_flag_and_oversold_bounce():
    flat = [100.0] * 40
    pole = list(np.linspace(100, 115, 8))               # +15% run
    flag = [113.5, 112.5, 112.0, 112.4]                  # gentle 2.6% rest
    keys = [s["key"] for s in setups(_bars(flat + pole + flag + [114.0], vol_last=1.0))]
    assert "flag" in keys
    fall = list(np.linspace(150, 100, 40))               # long slide: RSI deep under 30
    keys = [s["key"] for s in setups(_bars([150.0] * 20 + fall + [99.0, 102.5], vol_last=1.0))]
    assert "bounce" in keys


def test_exit_plan_stop_and_target():
    b = _bars(list(100 + np.sin(np.arange(60))) + [104.0])
    p = exit_plan(b, 104.0, "breakout", LIM)
    assert 104 * (1 - 0.08) <= p["stop"] <= 104 * (1 - 0.015)       # not too loose, not too tight
    assert abs((p["target"] - 104) - 1.5 * (104 - p["stop"])) < 0.02  # target = 1.5x the risk
    assert p["max_days"] == 10


def test_time_machine_counts_add_up_and_drift_matters():
    rng = np.random.default_rng(3)
    up = 100 * np.cumprod(1 + rng.normal(0.006, 0.01, 200))
    down = 100 * np.cumprod(1 + rng.normal(-0.006, 0.01, 200))
    plan = {"entry": 100.0, "stop": 97.0, "target": 104.5, "max_days": 10, "risk_per_share": 3.0}
    a = time_machine(_bars(up), plan, n=4000, seed=1)
    b = time_machine(_bars(down), plan, n=4000, seed=1)
    assert a["replays"] == 4000 and abs(a["target_first"] + a["stop_first"] + a["neither"] - 100) < 0.2
    assert a["target_first"] > a["stop_first"] and b["stop_first"] > b["target_first"]
    assert a == time_machine(_bars(up), plan, n=4000, seed=1)        # same seed, same answer
    h = time_machine(_bars(up), plan, n=100, setup_key="breakout")["history"]
    assert h["fired"] == h["target"] + h["stop"] + h["neither"]


def test_size_by_risk_caps_the_loss():
    plan = {"entry": 364.18, "stop": 358.32, "target": 370.04, "risk_per_share": 5.86}
    q, _ = size_by_risk(10_000, plan, {"max_loss_per_trade_pct": 0.005})   # $50 max loss
    assert abs(q * 5.86 - 50) < 1e-6


def test_pre_trade_checks_pass_and_block():
    plan = {"entry": 100, "stop": 97, "target": 104.5, "risk_per_share": 3.0}
    odds = {"replays": 100, "target_first": 40, "stop_first": 45}
    noon = datetime(2026, 12, 14, 12, 0, tzinfo=ET)
    ok = pre_trade_checks(qty=10, plan=plan, odds=odds, limits=LIM, budget=10_000, buys_today=0,
                          halted=False, check_window=True, now=noon)
    assert all(c["ok"] for c in ok)
    bad = pre_trade_checks(qty=30, plan=plan, odds={"replays": 1, "target_first": 20, "stop_first": 60},
                           limits=LIM, budget=10_000, buys_today=3, halted=True, check_window=True,
                           now=datetime(2026, 12, 14, 9, 35, tzinfo=ET))
    assert {c["name"] for c in bad if not c["ok"]} == {"Max loss per trade", "Daily loss limit", "Trades per day",
                                                       "Entry window", "Time Machine odds"}
    assert not in_entry_window(datetime(2026, 12, 14, 15, 50, tzinfo=ET))


def test_plan_exits_breakeven_target_and_time():
    r = RiskManager({"stop_loss_pct": 0.04, "take_profit_pct": 0.06})
    plan = {"entry": 100, "stop": 97, "target": 104.5, "risk_per_share": 3.0, "max_days": 10,
            "breakeven_after_r": 1.0, "opened": date.today().isoformat()}
    plans = {"A": dict(plan)}
    assert not r.exits({"A": Position("A", 1, 100, 103.1)}, plans, date.today())   # up 1R: no sale...
    assert plans["A"]["stop"] == 100                                                # ...but stop to break-even
    out = r.exits({"A": Position("A", 1, 100, 99.9)}, plans, date.today())
    assert out[0].reason.startswith("breakeven stop")
    out = r.exits({"A": Position("A", 1, 100, 105)}, {"A": dict(plan)}, date.today())
    assert out[0].reason.startswith("target hit")
    old = {**plan, "opened": (date.today() - timedelta(days=15)).isoformat()}
    out = r.exits({"A": Position("A", 1, 100, 101)}, {"A": old}, date.today())
    assert out[0].reason.startswith("time limit")


def _executor(tmp_path, approve=False):
    from bot.bots import ExecutionBot
    from bot.config import load_config
    cfg = load_config(ROOT / "config.yaml")
    cfg.root = tmp_path
    cfg.playbook["approve_trades"] = approve
    return ExecutionBot(cfg, broker=SimBroker(100_000))


def _sig(sym="AAA", price=100.0, t=50.0, s=30.0):
    plan = {"entry": price, "stop": price - 3, "target": price + 4.5, "risk_per_share": 3.0,
            "reward_risk": 1.5, "max_days": 10}
    return Signal(sym, "buy", price, "breakout", score=80, setup="20-day high breakout", plan=plan,
                  odds={"replays": 10, "target_first": t, "stop_first": s, "neither": 100 - t - s})


def test_executor_sizes_by_risk_saves_plan_and_blocks(tmp_path):
    ex = _executor(tmp_path)
    ex.handle_signal(_sig())
    q = ex.broker.positions["AAA"].qty
    assert q == 20 and q * 3.0 <= 100_000 * 0.005           # the 2% position size is smaller than the $500 risk limit
    ex.pb["max_loss_per_trade_pct"] = 0.0003                # $30 max loss: now risk sets the size
    ex.handle_signal(_sig("EEE"))
    assert abs(ex.broker.positions["EEE"].qty * 3.0 - 30) < 0.01
    assert ex.plans["AAA"]["stop"] == 97 and (tmp_path / "state" / "plans.json").exists()
    assert "Already own" in ex.handle_signal(_sig())
    assert "Blocked" in ex.handle_signal(_sig("BBB", t=10, s=70))   # poor Time Machine odds
    assert "BBB" not in ex.broker.positions and ex.blocked[0]["symbol"] == "BBB"
    ex.broker.update_price("AAA", 96.0)
    ex.risk_sweep()                                         # hits its own stop
    assert "AAA" not in ex.broker.positions and "AAA" not in ex.plans


def test_approve_mode_waits_for_your_yes(tmp_path):
    ex = _executor(tmp_path, approve=True)
    ex.handle_signal(_sig())
    assert "AAA" not in ex.broker.positions and len(ex.tickets) == 1
    tid = next(iter(ex.tickets))
    ex.prices["AAA"] = 100.5
    assert "sent" in ex.decide_ticket(tid, True)
    assert "AAA" in ex.broker.positions and not ex.tickets
    ex.handle_signal(_sig("BBB"))
    tid = next(iter(ex.tickets))
    assert "Skipped" in ex.decide_ticket(tid, False) and "BBB" not in ex.broker.positions
    ex.handle_signal(_sig("CCC"))
    tid = next(iter(ex.tickets))
    ex.prices["CCC"] = 104.0                                # price ran away: don't chase it
    assert "moved" in ex.decide_ticket(tid, True) and "CCC" not in ex.broker.positions
    ex.handle_signal(_sig("DDD"))
    ex.tickets[next(iter(ex.tickets))]["created"] -= 3600   # an hour old: expired
    ex.expire_tickets()
    assert not ex.tickets
    for sym in ("F1", "F2", "F3", "F4", "F5"):
        ex.handle_signal(_sig(sym))
    assert len(ex.tickets) == 3                             # never a pile of tickets


def test_congress_feed_reads_index_and_reports():
    import datetime as dt
    from bot.feeds import CongressFeed, loose_rows, tag_headline
    fx = ROOT / "tests" / "fixtures"
    feed = CongressFeed({"INTC", "BE"}, days=400)
    text = (fx / "ptr-20035143.txt").read_text()
    feed.refresh(index_bytes=(fx / "2026FD.zip").read_bytes(), fetch_pdf=lambda r: text, today=dt.date(2026, 10, 20))
    snap = feed.snapshot()
    assert snap["status"] == "ok" and snap["trades"]
    assert {t["ticker"] for t in snap["trades"]} == {"INTC", "BE"}           # stocks only, no options/LLCs
    assert all(t["type"] == "purchase" for t in snap["trades"]) and feed.for_symbol("INTC")
    n = len(feed.trades)
    feed.refresh(index_bytes=(fx / "2026FD.zip").read_bytes(), fetch_pdf=lambda r: text, today=dt.date(2026, 10, 20))
    assert len(feed.trades) == n                                              # each filing read once
    assert loose_rows("SP  Intel Corp (INTC) [ST]   S   07/24/2026 07/24/2026  $1,001 - $15,000")[0]["type_name"] == "sale"
    assert tag_headline("Tesla beats earnings, raises guidance") == ["earnings", "guidance"]
