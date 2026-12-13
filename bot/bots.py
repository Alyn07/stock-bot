"""The bots.

  ScannerBot x N  - each runs in its own process and watches its own slice of the
                    universe (e.g. 5 bots x ~100 stocks). Emits buy/sell signals.
  ExecutionBot x 1 - the only bot allowed to place orders. Applies risk limits to
                    every signal, runs stop-loss / take-profit, logs every trade.

Having one executor means the scanners can never collectively blow through risk
limits (e.g. 5 bots each opening 20 positions).
"""
from __future__ import annotations

import csv
import math
import logging
import multiprocessing as mp
import queue
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from .config import Config
from .risk import RiskManager
from .pnl import PnLReporter
from .strategy import Signal, evaluate, momentum, stock_stats

log = logging.getLogger("bot")


def make_data(cfg: Config, bot_id: int):
    s = cfg.strategy
    if cfg.mode == "sim":
        from .data import SimData
        return SimData(seed=cfg.sim.get("seed", 42), lookback=s["lookback_bars"])
    from .data import AlpacaData
    return AlpacaData(cfg.api_key, cfg.secret_key, s["bar_timeframe"], s["lookback_bars"])


def make_broker(cfg: Config):
    if cfg.mode == "sim":
        from .broker import SimBroker
        return SimBroker(cfg.sim.get("starting_cash", 100_000))
    from .broker import AlpacaBroker
    return AlpacaBroker(cfg.api_key, cfg.secret_key, paper=cfg.paper)


# --------------------------------------------------------------------------- #
def scanner_bot(bot_id: int, symbols: list[str], cfg: Config, out_q: mp.Queue,
                stop: mp.Event, max_cycles: int | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format=f"%(asctime)s [scanner-{bot_id}] %(message)s")
    data = make_data(cfg, bot_id)
    cycles = 0
    log.info("tracking %d stocks: %s ...", len(symbols), ", ".join(symbols[:5]))

    while not stop.is_set():
        t0 = time.time()
        try:
            bars = data.get_bars(symbols)
            prices = {sym: float(b["close"].iloc[-1]) for sym, b in bars.items() if len(b)}
            out_q.put(("prices", bot_id, prices))
            # Research context: how the typical stock this bot watches has done lately.
            moms = sorted(momentum(b["close"]) for b in bars.values() if len(b) > 21)
            peer = moms[len(moms) // 2] if moms else 0.0
            out_q.put(("stats", bot_id, {sym: stock_stats(b, cfg.strategy, peer) for sym, b in bars.items()}))
            n_sig = 0
            for sym, b in bars.items():
                sig = evaluate(sym, b, cfg.strategy, peer)
                if sig:
                    sig.bot_id = bot_id
                    out_q.put(("signal", bot_id, sig))
                    n_sig += 1
            out_q.put(("heartbeat", bot_id, {"tracked": len(symbols), "got_data": len(bars),
                                             "signals": n_sig, "secs": round(time.time() - t0, 2)}))
        except Exception as e:  # keep the bot alive through API hiccups
            log.exception("scan failed: %s", e)
            out_q.put(("error", bot_id, str(e)))

        cycles += 1
        if max_cycles and cycles >= max_cycles:
            break
        stop.wait(max(0.0, cfg.scan_interval_seconds - (time.time() - t0)))
    out_q.put(("done", bot_id, None))


# --------------------------------------------------------------------------- #
class ExecutionBot:
    def __init__(self, cfg: Config, broker=None):
        self.cfg = cfg
        self.broker = broker or make_broker(cfg)
        self.risk = RiskManager(cfg.risk)
        self.health: dict[int, dict] = {}
        self.trades_path = cfg.root / "logs" / "trades.csv"
        self.trades_path.parent.mkdir(exist_ok=True)
        self.n_trades = 0
        self.day = None
        self.day_start_equity = self.broker.last_equity()
        # State shared with the phone dashboard (bot/dashboard.py)
        self.lock = threading.RLock()
        self.paused = False            # pause button: blocks new buys, exits still run
        self.sell_all_requested = False
        self.recent_trades: deque = deque(maxlen=50)
        self.equity_history: deque = deque(maxlen=500)
        self.started = time.time()
        # For the brain view: which scanner bot watches each stock, live prices, recent signals.
        self.shards: list[list[str]] = []
        self.prices: dict[str, float] = {}
        self.signals: deque = deque(maxlen=150)
        self.signal_seq = 0
        self.stats: dict[str, dict] = {}       # latest research + indicators per stock (tap a moon)
        self.profiles: dict[str, dict] = {}    # company facts (set by main.py)
        self.last_signal: dict[str, dict] = {}
        self.opened_today: dict[str, object] = {}   # symbol -> day bought (day-trade protection)
        self.day_trade_holds: set[str] = set()
        self.notices: deque = deque(maxlen=20)      # things you should know, shown on the phone
        self.broker_status: dict = {}               # set by main.py's connection check
        rep = cfg.pnl_report
        self.pnl = PnLReporter(float(rep.get("every_minutes", 60)),
                               bool(rep.get("market_hours_only", True)) and cfg.mode != "sim",
                               cfg.root / "logs" / "pnl.csv")

    def _note_signal(self, sig: Signal) -> None:
        self.signal_seq += 1
        self.signals.append({"seq": self.signal_seq, "symbol": sig.symbol, "action": sig.action, "bot": sig.bot_id})
        self.last_signal[sig.symbol] = {"action": sig.action, "reason": sig.reason,
                                        "time": datetime.now(timezone.utc).isoformat(timespec="seconds")}

    def notice(self, text: str) -> None:
        log.info(text)
        self.notices.appendleft({"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "text": text})

    def _market_open(self) -> bool:
        return self.broker.market_is_open() if hasattr(self.broker, "market_is_open") else True

    def _record(self, sig: Signal, qty: float, order_id: str, status: str) -> None:
        new = not self.trades_path.exists()
        with open(self.trades_path, "a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["time", "bot", "symbol", "action", "qty", "price", "reason", "status", "order_id"])
            w.writerow([datetime.now(timezone.utc).isoformat(timespec="seconds"), sig.bot_id, sig.symbol,
                        sig.action, qty, round(sig.price, 2), sig.reason, status, order_id])

    def handle_signal(self, sig: Signal) -> None:
        positions = self.broker.get_positions()
        equity = self.broker.equity()
        if sig.action == "buy" and self.paused:
            return
        qty, why = self.risk.size(sig, equity, positions)
        if qty <= 0:
            log.debug("skip %s %s: %s", sig.action, sig.symbol, why)
            return
        if not self._market_open():
            log.debug("market closed, not placing %s %s", sig.action, sig.symbol)
            return
        try:
            if sig.action == "buy":
                # Never borrow: shrink the buy to the cash actually in the account.
                cash = self.broker.cash_available()
                if qty * sig.price > cash:
                    qty = math.floor(cash * 0.995 / sig.price * 10_000) / 10_000
                qty = self.broker.tradable_qty(sig.symbol, qty)
                if qty <= 0 or qty * sig.price < 1:
                    log.debug("skip buy %s: not enough cash or whole shares only", sig.symbol)
                    return
            elif self.opened_today.get(sig.symbol) == datetime.now(timezone.utc).date():
                # Selling a stock bought today is a "day trade". Small margin accounts get 3 per 5 days.
                left = self.broker.day_trades_left()
                urgent = sig.reason.lower().startswith(("stop-loss", "sell-all"))
                if left is not None and (left <= 0 or not urgent):
                    if sig.symbol not in self.day_trade_holds:
                        self.day_trade_holds.add(sig.symbol)
                        self.notice(f"Holding {sig.symbol} until tomorrow to avoid a day trade "
                                    f"({left} day trades left this week)")
                    return
        except Exception as e:
            log.warning("pre-trade check failed for %s: %s", sig.symbol, e)
            return
        try:
            entry = positions[sig.symbol].avg_entry if sig.symbol in positions else None
            oid = self.broker.market_order(sig.symbol, qty, sig.action, sig.price)
            self.n_trades += 1
            if sig.action == "buy":
                self.opened_today[sig.symbol] = datetime.now(timezone.utc).date()
            else:
                self.opened_today.pop(sig.symbol, None)
            self.pnl.on_trade(sig.action, qty, sig.price, entry)
            profit = round((sig.price - entry) * qty, 2) if sig.action == "sell" and entry else None
            self._record(sig, qty, oid, "submitted")
            if sig.bot_id < 0:  # sells decided by the trading bot itself (stop-loss etc.)
                self._note_signal(sig)
            self.recent_trades.appendleft({
                "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "symbol": sig.symbol, "action": sig.action, "qty": qty,
                "price": round(sig.price, 2), "reason": sig.reason,
                "score": sig.score, "notes": sig.notes, "profit": profit,
                "source": "risk manager" if sig.bot_id < 0 else f"scanner-{sig.bot_id}"})
            src = "risk manager" if sig.bot_id < 0 else f"scanner-{sig.bot_id}"
            log.info("%s %s x%s @ ~%.2f  (%s, from %s)",
                     sig.action.upper(), sig.symbol, qty, sig.price, sig.reason, src)
        except Exception as e:
            self._record(sig, qty, "", f"failed: {e}")
            log.warning("order failed %s %s: %s", sig.action, sig.symbol, e)
            self.notice(f"Order failed: {sig.action} {sig.symbol}: {str(e)[:140]}")

    def risk_sweep(self) -> None:
        today = datetime.now(timezone.utc).date()
        if today != self.day:  # new trading day: reset the daily-loss halt
            self.day, self.risk.halted = today, False
            self.day_trade_holds.clear()
            self.day_start_equity = self.broker.last_equity()
            self.pnl.new_day()
        if self.risk.check_daily_loss(self.broker.equity(), self.day_start_equity):
            log.warning("daily loss limit reached; buying halted until tomorrow")
        for sig in self.risk.exits(self.broker.get_positions()):
            sig.bot_id = -1  # executor-generated
            self.handle_signal(sig)
        self.pnl.tick(self.broker.equity(), self.day_start_equity, self.broker.get_positions(), self._market_open())

    def status(self) -> str:
        pos = self.broker.get_positions()
        tracked = sum(h.get("got_data", 0) for h in self.health.values())
        return (f"equity ${self.broker.equity():,.0f} | {len(pos)} positions | {self.n_trades} trades | "
                f"{len(self.health)}/{self.cfg.num_scanner_bots} scanners up, {tracked} stocks with data"
                + (" | HALTED" if self.risk.halted else ""))

    def sell_all(self) -> None:
        for p in self.broker.get_positions().values():
            self.handle_signal(Signal(p.symbol, "sell", p.current_price, "sell-all from phone", -1))

    def snapshot(self) -> dict:
        with self.lock:
            pos = self.broker.get_positions()
            eq = self.broker.equity()
            return {
                "mode": self.cfg.mode, "equity": round(eq, 2),
                "day_change_pct": round((eq / self.day_start_equity - 1) * 100, 2) if self.day_start_equity else 0,
                "paused": self.paused, "halted": self.risk.halted, "trades": self.n_trades,
                "max_capital": self.risk.cap, "invested": round(self.risk.invested(pos), 2),
                "uptime_min": int((time.time() - self.started) / 60),
                "scanners": [{"id": k, **v} for k, v in sorted(self.health.items())],
                "num_scanners": self.cfg.num_scanner_bots,
                "positions": sorted(({"symbol": p.symbol, "qty": p.qty, "entry": round(p.avg_entry, 2),
                                      "price": round(p.current_price, 2), "value": round(p.market_value, 2),
                                      "pl_pct": round((p.current_price / p.avg_entry - 1) * 100, 2) if p.avg_entry else 0}
                                     for p in pos.values()), key=lambda x: -x["value"]),
                "recent_trades": list(self.recent_trades)[:25],
                "equity_history": list(self.equity_history),
                "signals": list(self.signals),
                "pnl_reports": list(reversed(self.pnl.reports)),
                "pnl_every_minutes": self.pnl.every / 60,
                "realized_today": round(self.pnl.realized_day, 2),
                "day_pnl": round(eq - self.day_start_equity, 2),
                "win_rate": round(self.pnl.wins / (self.pnl.wins + self.pnl.losses) * 100)
                if self.pnl.wins + self.pnl.losses else None,
                "notifications": bool(self.pnl.topic),
                "prices": {k: round(v, 2) for k, v in self.prices.items()},
                "broker": self.broker_info(),
                "notices": list(self.notices),
                "changes": {k: v["change_pct"] for k, v in self.stats.items() if "change_pct" in v},
                "risk": {k: self.cfg.risk.get(k) for k in ("stop_loss_pct", "take_profit_pct", "max_open_positions",
                                                           "max_daily_loss_pct", "position_size_pct")},
                "min_score": self.cfg.strategy.get("min_research_score", 60),
                "bar_timeframe": self.cfg.strategy.get("bar_timeframe", "1Day"),
            }

    def broker_info(self) -> dict:
        """Connection status for the phone's Broker tab."""
        cfg = self.cfg
        info = {"mode": cfg.mode, "requested": getattr(cfg, "requested_mode", cfg.mode),
                "issues": list(getattr(cfg, "issues", [])), "connected": cfg.mode in ("paper", "live"),
                "broker": "Alpaca" if cfg.mode in ("paper", "live") else "Simulator"}
        b = self.broker
        if hasattr(b, "account"):
            try:
                a, c = b.account(), b.clock()
                num = str(a.account_number or "")
                info.update(account="••••" + num[-4:] if num else "", status=str(getattr(a.status, "value", a.status)),
                            equity=float(a.equity), cash=float(a.cash), buying_power=float(a.buying_power),
                            cash_available=b.cash_available(), pattern_day_trader=bool(a.pattern_day_trader),
                            day_trades_left=b.day_trades_left(), margin=float(a.multiplier or 1) > 1,
                            market_open=bool(c.is_open), next_open=c.next_open.isoformat(), next_close=c.next_close.isoformat())
            except Exception as e:
                info["error"] = str(e)[:200]
        else:
            info.update(equity=round(b.equity(), 2), cash=round(b.cash_available(), 2), market_open=True)
        return info

    def stock_info(self, sym: str) -> dict | None:
        """Everything about one stock, for the bubble you get when you tap it on the phone."""
        sym = sym.strip().upper().replace("-", ".")
        with self.lock:
            bot = next((b for b, lst in enumerate(self.shards) if sym in lst), None)
            if bot is None and sym not in self.profiles:
                return None
            pos = self.broker.get_positions().get(sym)
            r = self.cfg.risk
            held = None
            if pos:
                held = {"qty": pos.qty, "entry": round(pos.avg_entry, 2), "price": round(pos.current_price, 2),
                        "value": round(pos.market_value, 2),
                        "pl": round((pos.current_price - pos.avg_entry) * pos.qty, 2),
                        "pl_pct": round((pos.current_price / pos.avg_entry - 1) * 100, 2) if pos.avg_entry else 0,
                        "stop": round(pos.avg_entry * (1 - r["stop_loss_pct"]), 2),
                        "target": round(pos.avg_entry * (1 + r["take_profit_pct"]), 2)}
            return {"symbol": sym, "bot": bot, "profile": self.profiles.get(sym, {}),
                    "stats": self.stats.get(sym, {}), "price": self.prices.get(sym),
                    "position": held, "last_signal": self.last_signal.get(sym),
                    "min_score": self.cfg.strategy.get("min_research_score", 60),
                    "fast": self.cfg.strategy["fast_sma"], "slow": self.cfg.strategy["slow_sma"],
                    "long": self.cfg.strategy.get("trend_sma", 50),
                    "trades": [t for t in self.recent_trades if t["symbol"] == sym][:5]}

    def run(self, in_q: mp.Queue, n_scanners: int, stop: mp.Event) -> None:
        done, last_status = 0, 0.0
        while done < n_scanners:
            if self.sell_all_requested:
                with self.lock:
                    self.sell_all_requested = False
                    self.sell_all()
            try:
                kind, bot_id, payload = in_q.get(timeout=1)
            except queue.Empty:
                if stop.is_set():
                    break
                continue
            with self.lock:
                self._process(kind, bot_id, payload)
            if kind == "done":
                done += 1
            if time.time() - last_status > 10:
                log.info(self.status())
                last_status = time.time()
        log.info("final: %s", self.status())

    def _process(self, kind: str, bot_id: int, payload) -> None:
        if kind == "prices":
            self.prices.update(payload)
            for sym, px in payload.items():
                self.broker.update_price(sym, px)
        elif kind == "stats":
            self.stats.update(payload)
        elif kind == "signal":
            self._note_signal(payload)
            self.handle_signal(payload)
        elif kind == "heartbeat":
            self.health[bot_id] = payload
            self.risk_sweep()
            self.equity_history.append([int(time.time()), round(self.broker.equity(), 2)])
        elif kind == "error":
            log.warning("scanner-%s error: %s", bot_id, payload)
