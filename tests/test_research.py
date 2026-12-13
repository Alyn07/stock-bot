"""Research-backed rules (market trend, momentum rank, liquidity), the wider universe, and the backtester."""
from pathlib import Path

import numpy as np
import pandas as pd

from bot.playbook import market_context, pre_trade_checks

ROOT = Path(__file__).resolve().parents[1]


def _bars(close, vol=1e6):
    c = np.asarray(close, float)
    return pd.DataFrame({"close": c, "high": c * 1.01, "low": c * .99, "volume": np.full(len(c), vol)})


def test_market_context_trend_rank_and_liquidity():
    up, down = np.linspace(100, 160, 260), np.linspace(160, 100, 260)
    ctx = market_context({"SPY": _bars(up), "WIN": _bars(up * 2, vol=5e5), "LOSE": _bars(down)}, "SPY")
    assert ctx["risk_on"] is True
    assert ctx["rank"]["LOSE"] == 0 and ctx["rank"]["WIN"] > ctx["rank"]["LOSE"]
    assert abs(ctx["dollar_vol"]["WIN"] - float(np.mean(up[-20:] * 2 * 5e5))) < 1
    assert market_context({"SPY": _bars(down)}, "SPY")["risk_on"] is False
    assert market_context({"SPY": _bars(up[:100])}, "SPY")["risk_on"] is None      # not enough history: no opinion


def test_new_checks_pass_and_block():
    plan = {"entry": 100, "stop": 97, "target": 104.5, "risk_per_share": 3.0, "risk_on": True, "mom_rank": .8, "dollar_vol": 5e7}
    lim = {"min_momentum_rank": .6, "min_dollar_volume": 2e7}
    ok = {c["name"]: c["ok"] for c in pre_trade_checks(qty=1, plan=plan, odds=None, limits=lim, budget=1e5, buys_today=0, halted=False, check_window=False)}
    assert ok["Market trend"] and ok["Momentum rank"] and ok["Liquidity"]
    bad = {**plan, "risk_on": False, "mom_rank": .3, "dollar_vol": 1e6}
    ok = {c["name"]: c["ok"] for c in pre_trade_checks(qty=1, plan=bad, odds=None, limits=lim, budget=1e5, buys_today=0, halted=False, check_window=False)}
    assert not ok["Market trend"] and not ok["Momentum rank"] and not ok["Liquidity"]
    ok = {c["name"] for c in pre_trade_checks(qty=1, plan=bad, odds=None, limits={**lim, "require_market_uptrend": False, "min_dollar_volume": 0},
                                              budget=1e5, buys_today=0, halted=False, check_window=False)}
    assert "Market trend" not in ok and "Liquidity" not in ok                       # each can be switched off


def test_universe_has_nasdaq_leaders_and_etfs():
    from bot.config import load_config
    from bot.universe import load_profiles, load_universe
    cfg = load_config(ROOT / "config.yaml")
    syms = load_universe(ROOT / cfg.universe_file, cfg.extra_symbols)
    assert {"ASML", "ARM", "MELI", "SPY", "QQQ", "SMH"} <= set(syms) and len(syms) == len(set(syms))
    prof = load_profiles(ROOT / cfg.universe_file)
    assert prof["ASML"]["name"].startswith("ASML") and prof["QQQ"]["sector"] == "ETF" and prof["AAPL"]["sector"]


def test_backtest_runs_without_peeking_at_the_future():
    from bot import backtest
    from bot.config import load_config
    from bot.data import SimData
    cfg = load_config(ROOT / "config.yaml")
    bars = SimData(seed=3, lookback=280).get_bars(["SPY"] + [f"S{i}" for i in range(8)])
    res = backtest.run(bars, cfg.strategy, cfg.playbook, cfg.risk, replays=50)
    assert res["days"] == 70 and len(res["curve"]) > 0 and "spy_return_pct" in res and res["max_drawdown_pct"] <= 0
    # changing prices after day t must not change anything decided up to day t
    cut = {s: df.iloc[:250].copy() for s, df in bars.items()}
    early = backtest.run(cut, cfg.strategy, cfg.playbook, cfg.risk, replays=50)
    full_curve = backtest.run({s: df.copy() for s, df in bars.items()}, cfg.strategy, cfg.playbook, cfg.risk, replays=50)
    assert early["days"] == 40 and full_curve["days"] == 70
    assert early["curve"] == full_curve["curve"][:40]   # identical decisions: no look-ahead
