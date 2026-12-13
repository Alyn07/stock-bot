"""Backtest: replay the bot's own rules over past daily prices and see how they would have done.

    python -m bot.backtest                      # 120 stocks, about 2 years, Alpaca data (needs your keys)
    python -m bot.backtest --symbols 300 --days 750
    python -m bot.backtest --sim                # made-up prices: only checks that everything runs

Walks forward one day at a time and only ever looks at prices up to that day (no peeking at the future).
Uses the same research, setups, exit plans, Time Machine, risk checks, sizing and trailing stops as the live
bot, pays a little slippage on every fill, and compares the result with simply holding SPY.
Results go to state/backtest.json, and the phone shows them on the Plan tab.

A backtest is a sanity check, not a promise: past prices can't show the future, and the more rules are
tuned to fit the past, the worse they tend to do live (backtest results often explain little of live results).
"""
from __future__ import annotations

import argparse
import json
import math
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from .broker import Position
from .playbook import market_context, pre_trade_checks, size_by_risk
from .risk import RiskManager
from .strategy import evaluate, momentum


def run(bars: dict, strategy: dict, playbook: dict, risk: dict, cash: float = 100_000.0, warmup: int = 210,
        slippage: float = 0.0005, replays: int = 300, bench: str = "SPY", progress=None) -> dict:
    """bars: symbol -> DataFrame (close, high, low, volume), oldest first, all covering the same days."""
    n = min(len(df) for df in bars.values())
    bars = {s: df.tail(n).reset_index(drop=True) for s, df in bars.items()}
    pb = {**playbook, "replays": replays, "tm_history": False}   # the history replay is slow; the odds still come from the replays
    rm = RiskManager(risk)
    pos: dict[str, dict] = {}            # symbol -> {qty, entry, plan, day}
    plans: dict[str, dict] = {}
    equity_curve, trades = [], []
    day0 = date(2000, 1, 3)
    budget_cap = risk.get("max_capital")
    tradable = list(bars)

    def value(t):
        return cash + sum(p["qty"] * float(bars[s]["close"].iloc[t]) for s, p in pos.items())

    for t in range(warmup, n):
        today = day0 + timedelta(days=int((t - warmup) * 7 / 5))
        # 1. exits: intraday stop first (the cautious assumption), then the plan's target / trailing / time rules
        for sym in list(pos):
            p, row = pos[sym], bars[sym].iloc[t]
            px = None
            if float(row["low"]) <= plans[sym]["stop"]:
                px, why = plans[sym]["stop"], "stop"
            else:
                sig = rm.exits({sym: Position(sym, p["qty"], p["entry"], float(row["close"]))}, plans, today)
                if sig:
                    px, why = float(row["close"]), sig[0].reason.split(" ")[0]
            if px is not None:
                px *= 1 - slippage
                cash += p["qty"] * px
                trades.append({"symbol": sym, "profit": round(p["qty"] * (px - p["entry"]), 2),
                               "pct": round((px / p["entry"] - 1) * 100, 2), "days": t - p["day"], "why": why})
                del pos[sym], plans[sym]
        # 2. entries, judged on data up to today's close
        window = {s: df.iloc[max(0, t - 259): t + 1] for s, df in bars.items()}
        market = market_context(window, bench)
        moms = sorted(momentum(w["close"]) for w in window.values() if len(w) > 21)
        peer = moms[len(moms) // 2] if moms else 0.0
        eq = value(t)
        budget = min(eq, budget_cap) if budget_cap else eq
        buys_today = 0
        for sym in tradable:
            if sym in pos or len(pos) >= risk.get("max_open_positions", 40):
                continue
            sig = evaluate(sym, window[sym], strategy, peer, pb, market)
            if not sig or sig.action != "buy" or not sig.plan:
                continue
            price = sig.price * (1 + slippage)
            q_risk, _ = size_by_risk(budget, sig.plan, pb)
            dollars = min(budget * risk.get("position_size_pct", .02), cash * .995)
            qty = math.floor(min(q_risk, dollars / price) * 10_000) / 10_000
            checks = pre_trade_checks(qty=qty, plan=sig.plan, odds=sig.odds, limits=pb, budget=budget,
                                      buys_today=buys_today, halted=False, check_window=False)
            if qty <= 0 or qty * price < 1 or not all(c["ok"] for c in checks):
                continue
            cash -= qty * price
            pos[sym] = {"qty": qty, "entry": price, "day": t}
            plans[sym] = {**sig.plan, "opened": today.isoformat(), "breakeven_after_r": pb.get("breakeven_after_r", 1.0),
                          "trail_atr": pb.get("trail_atr", 2.0), "let_winners_run": pb.get("let_winners_run", True)}
            buys_today += 1
        equity_curve.append(round(value(t), 2))
        if progress and (t - warmup) % 25 == 0:
            progress(t - warmup, n - warmup)

    for sym, p in pos.items():   # mark what's still open at the last close
        px = float(bars[sym]["close"].iloc[-1])
        trades.append({"symbol": sym, "profit": round(p["qty"] * (px - p["entry"]), 2), "pct": round((px / p["entry"] - 1) * 100, 2),
                       "days": n - 1 - p["day"], "why": "still open"})
    return summarize(equity_curve, trades, bars.get(bench), warmup)


def summarize(curve: list, trades: list, bench_df, warmup: int) -> dict:
    days = len(curve)
    start, end = (curve[0], curve[-1]) if curve else (1, 1)
    peak, mdd = -1e18, 0.0
    for v in curve:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    closed = [x for x in trades if x["why"] != "still open"]
    wins = [x for x in closed if x["profit"] > 0]
    gross_win = sum(x["profit"] for x in wins)
    gross_loss = -sum(x["profit"] for x in closed if x["profit"] <= 0)
    years = max(days / 252, 1 / 252)
    out = {"days": days, "total_return_pct": round((end / start - 1) * 100, 2),
           "yearly_return_pct": round(((end / start) ** (1 / years) - 1) * 100, 2) if start > 0 else None,
           "max_drawdown_pct": round(mdd * 100, 2), "trades": len(closed),
           "win_rate_pct": round(len(wins) / len(closed) * 100, 1) if closed else None,
           "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
           "avg_trade_pct": round(sum(x["pct"] for x in closed) / len(closed), 2) if closed else None,
           "avg_days_held": round(sum(x["days"] for x in closed) / len(closed), 1) if closed else None,
           "exits": {k: sum(1 for x in closed if x["why"] == k) for k in sorted({x["why"] for x in closed})},
           "curve": curve[:: max(1, days // 120)]}
    if bench_df is not None and len(bench_df) > warmup:
        b = bench_df["close"].astype(float).iloc[-days:]
        bpk, bdd = -1e18, 0.0
        for v in b:
            bpk = max(bpk, v)
            bdd = min(bdd, v / bpk - 1)
        out["spy_return_pct"] = round((float(b.iloc[-1]) / float(b.iloc[0]) - 1) * 100, 2)
        out["spy_max_drawdown_pct"] = round(bdd * 100, 2)
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--symbols", type=int, default=120, help="how many stocks (most liquid first is not known offline: first N of the list)")
    ap.add_argument("--days", type=int, default=500, help="trading days to test (after a 210-day warm-up)")
    ap.add_argument("--replays", type=int, default=300, help="Time Machine replays per buy idea (fewer = faster)")
    ap.add_argument("--sim", action="store_true", help="made-up prices (checks the machinery only)")
    a = ap.parse_args()
    from .config import load_config
    from .universe import load_universe
    cfg = load_config(a.config)
    syms = load_universe(cfg.root / cfg.universe_file, cfg.extra_symbols)
    pick = list(dict.fromkeys(["SPY"] + syms[: a.symbols]))
    lookback = a.days + 210
    if a.sim or not (cfg.api_key and cfg.secret_key):
        from .data import SimData
        bars = SimData(seed=7, lookback=lookback).get_bars(pick)
        source = "simulated prices"
    else:
        from .data import AlpacaData
        bars = AlpacaData(cfg.api_key, cfg.secret_key, "1Day", lookback).get_bars(pick)
        source = "Alpaca daily bars"
    t0 = time.time()
    res = run(bars, cfg.strategy, cfg.playbook, cfg.risk, replays=a.replays,
              progress=lambda i, n: print(f"  day {i}/{n}", flush=True))
    res.update(source=source, symbols=len(bars), seconds=round(time.time() - t0),
               finished=datetime.now(timezone.utc).isoformat(timespec="minutes"))
    out = cfg.root / "state" / "backtest.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(res))
    print(json.dumps({k: v for k, v in res.items() if k != "curve"}, indent=2))


if __name__ == "__main__":
    main()
