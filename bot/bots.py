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
import json
import math
import logging
import multiprocessing as mp
import os
import queue
import threading
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from .config import Config
from .risk import RiskManager
from .pnl import PnLReporter
from .playbook import pre_trade_checks, size_by_risk
from .strategy import Signal, evaluate, momentum, stock_stats

log = logging.getLogger("bot")


def px(x: float) -> float:
    """A price for display: cents for normal prices, enough digits for coins worth fractions of a cent."""
    x = float(x)
    return round(x, 2) if abs(x) >= 1 else float(f"{x:.4g}")


def schwab_tokens(cfg: Config):
    from .schwab import SchwabTokens
    return SchwabTokens(cfg.root / "state" / "schwab_tokens.json")


def make_data(cfg: Config, bot_id: int):
    s = cfg.strategy
    if cfg.mode == "sim":
        from .data import SimData
        return SimData(seed=cfg.sim.get("seed", 42), lookback=s["lookback_bars"])
    if getattr(cfg, "desk", "stocks") == "crypto" and cfg.broker == "kraken":
        from .kraken import KrakenData
        return KrakenData(s["lookback_bars"])
    if getattr(cfg, "desk", "stocks") == "crypto":
        from .crypto import AlpacaCryptoData
        return AlpacaCryptoData(cfg.api_key, cfg.secret_key, s["lookback_bars"])
    if cfg.broker == "schwab":
        from .schwab import SchwabData
        return SchwabData(schwab_tokens(cfg), s["lookback_bars"])
    from .data import AlpacaData
    return AlpacaData(cfg.api_key, cfg.secret_key, s["bar_timeframe"], s["lookback_bars"])


def make_broker(cfg: Config):
    if cfg.mode == "sim":
        from .broker import SimBroker
        return SimBroker(cfg.sim.get("starting_cash", 100_000))
    if cfg.broker == "kraken":
        from .kraken import KrakenBroker
        return KrakenBroker(cfg.kraken_key, cfg.kraken_secret, cfg.root / "state")
    if cfg.broker == "schwab" and getattr(cfg, "desk", "stocks") != "crypto":
        from .schwab import SchwabBroker
        return SchwabBroker(schwab_tokens(cfg))
    from .broker import AlpacaBroker
    return AlpacaBroker(cfg.api_key, cfg.secret_key, paper=cfg.paper)


# --------------------------------------------------------------------------- #
def scanner_bot(bot_id, symbols, cfg: Config, out_q: mp.Queue,
                stop: mp.Event, max_cycles: int | None = None) -> None:
    """One scanner bot, or several sharing one process (bot_id and symbols as lists): the crypto desk's
    five small bots run together, which saves memory on a small cloud plan."""
    groups = list(zip(bot_id, symbols)) if isinstance(bot_id, list) else [(bot_id, symbols)]
    name = ",".join(str(b) for b, _ in groups)
    logging.basicConfig(level=logging.INFO, format=f"%(asctime)s [scanner-{name}] %(message)s")
    data = make_data(cfg, groups[0][0])
    cycles = 0
    quiet: dict[str, float] = {}
    every = [sym for _, lst in groups for sym in lst]
    bench = "BTC/USD" if getattr(cfg, "desk", "stocks") == "crypto" else "SPY"   # for the market trend
    fetch = every + ([bench] if bench not in every else [])
    log.info("tracking %d symbols: %s ...", len(every), ", ".join(every[:5]))

    while not stop.is_set():
        t0 = time.time()
        try:
            all_bars = data.get_bars(fetch)
            from .playbook import market_context
            market = market_context(all_bars, bench)
        except Exception as e:  # keep the bot alive through API hiccups
            log.exception("scan failed: %s", e)
            for b, _ in groups:
                out_q.put(("error", b, str(e)))
            all_bars = None
        for bid, syms in groups if all_bars is not None else []:
            try:
                bars = {k: all_bars[k] for k in syms if k in all_bars}
                prices = {sym: float(b["close"].iloc[-1]) for sym, b in bars.items() if len(b)}
                out_q.put(("prices", bid, prices))
                # Research context: how the typical stock this bot watches has done lately.
                moms = sorted(momentum(b["close"]) for b in bars.values() if len(b) > 21)
                peer = moms[len(moms) // 2] if moms else 0.0
                out_q.put(("stats", bid, {sym: stock_stats(b, cfg.strategy, peer) for sym, b in bars.items()}))
                n_sig = 0
                for sym, b in bars.items():
                    if time.time() - quiet.get(sym, 0) < 1800:
                        continue   # gave a buy idea for this stock in the last 30 minutes
                    sig = evaluate(sym, b, cfg.strategy, peer, cfg.playbook, market)
                    if sig:
                        if sig.action == "buy":
                            quiet[sym] = time.time()
                        sig.bot_id = bid
                        out_q.put(("signal", bid, sig))
                        n_sig += 1
                out_q.put(("heartbeat", bid, {"tracked": len(syms), "got_data": len(bars),
                                              "signals": n_sig, "secs": round(time.time() - t0, 2)}))
            except Exception as e:
                log.exception("scan failed: %s", e)
                out_q.put(("error", bid, str(e)))

        cycles += 1
        if max_cycles and cycles >= max_cycles:
            break
        stop.wait(max(0.0, cfg.scan_interval_seconds - (time.time() - t0)))
    for b, _ in groups:
        out_q.put(("done", b, None))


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
        # Playbook: each position's exit plan, today's buys, blocked orders, tickets waiting for your yes
        self.pb = cfg.playbook
        self.plans_path = cfg.root / "state" / "plans.json"
        self.plans: dict[str, dict] = self._load_plans()
        self.buys_today = 0
        self.blocked: deque = deque(maxlen=30)
        self.approve_mode = bool(self.pb.get("approve_trades"))
        self.meme_path = cfg.root / "state" / "meme_mode.json"
        self.meme_mode = self._load_meme_mode()
        self.no_limits = self.meme_mode and self._load_flag("no_limits")
        self.whales = None   # whale watch for Solana meme coins (Meme mode, needs BIRDEYE_API_KEY)
        if getattr(cfg, "desk", "stocks") == "crypto" and os.getenv("BIRDEYE_API_KEY", "").strip():
            from .whales import WhaleWatch
            self.whales = WhaleWatch(os.getenv("BIRDEYE_API_KEY", ""))
            if self.meme_mode and cfg.mode != "sim":
                self.whales.start()
        self.tickets: dict[str, dict] = {}
        self.ticket_seq = 0
        self.news = None      # set by main.py (paper/live)
        from .ai import AIPanel
        self.ai = AIPanel(cfg.ai)   # Claude / Grok second opinions, if their keys are set
        self.congress = None  # set by main.py
        self.restart_requested = False   # e.g. after you connect Schwab: restart trading with the new broker
        self.schwab_warned = None
        rep = cfg.pnl_report
        self.pnl = PnLReporter(float(rep.get("every_minutes", 60)),
                               bool(rep.get("market_hours_only", True)) and cfg.mode != "sim",
                               cfg.root / "logs" / ("pnl_crypto.csv" if getattr(cfg, "desk", "stocks") == "crypto" else "pnl.csv"))
        if getattr(cfg, "desk", "stocks") == "crypto":   # coins trade all night: report every 4 hours, labelled
            self.pnl.every, self.pnl.prefix = 4 * 3600, "Crypto: "
            self.trades_path = cfg.root / "logs" / "trades_crypto.csv"
            self.plans_path = cfg.root / "state" / "plans_crypto.json"
            self.plans = self._load_plans()
        from .pnl_calendar import PnLCalendar
        crypto = getattr(cfg, "desk", "stocks") == "crypto"
        self.calendar = PnLCalendar(cfg.root / "state" / ("calendar_crypto.json" if crypto else "calendar.json"))
        if not crypto:   # one Alpaca account: its daily history belongs on the stock desk's calendar
            self.calendar.backfill(self.broker)

    # ---- Meme mode (crypto desk): buy only meme coins, even while Bitcoin is in a downtrend ----------------
    def _load_meme_mode(self) -> bool:
        if getattr(self.cfg, "desk", "stocks") != "crypto":
            return False
        try:
            return bool(json.loads(self.meme_path.read_text()).get("on"))
        except Exception:
            return os.getenv("CRYPTO_MEME_MODE", "").strip().lower() in ("on", "yes", "1", "true")

    def _load_flag(self, name: str) -> bool:
        try:
            return bool(json.loads(self.meme_path.read_text()).get(name))
        except Exception:   # nothing saved (e.g. Render restarted without a disk): the Render setting decides
            return os.getenv("CRYPTO_" + name.upper(), "").strip().lower() in ("on", "yes", "1", "true")

    def _save_meme(self) -> None:
        try:
            self.meme_path.parent.mkdir(exist_ok=True)
            self.meme_path.write_text(json.dumps({"on": self.meme_mode, "no_limits": self.no_limits}))
        except Exception as e:
            log.warning("meme mode: couldn't save: %s", e)

    # ---- No limits: any meme coin, none of the entry checks, only the money in the account -------------------
    NO_LIMITS_SLICE = 0.30     # each buy uses 30% of the crypto budget, or the exchange's minimum order if that's bigger

    def set_no_limits(self, on: bool) -> str:
        if self.desk != "crypto":
            return "No-limits mode is for the crypto desk."
        self.no_limits = bool(on)
        if on:
            self.meme_mode = True
            self._last_hunt = 0   # hunt right away
        self._save_meme()
        log.warning("NO-LIMITS meme mode %s from phone", "ON" if on else "OFF")
        return ("No limits on: the crypto bot buys any coin on the exchange it can afford, as many as the money allows, skipping "
                "every safety check. The hunter buys one every 2 minutes, biggest move today first. Each trade still has its sell "
                "rules (+25% / -12% / 7 days)."
                if on else "No limits off: Meme mode's normal checks are back.")

    @staticmethod
    def is_any_meme(symbol: str) -> bool:
        from .crypto import FAMILIES
        return symbol.split("/")[0] in FAMILIES.get("Meme", [])

    def min_order_cost(self, symbol: str, price: float) -> float:
        """The cheapest order the exchange accepts for this coin, in dollars (0 if unknown)."""
        if self.cfg.broker != "kraken" or self.cfg.mode == "sim":
            return 0.0
        from .kraken import pairs
        p = pairs().get(symbol)
        return max(p["ordermin"] * price, p["costmin"]) if p else 0.0

    def restricted(self, symbol: str) -> bool:
        """Coins the exchange refused for this account (e.g. not allowed in your state) are skipped for a day."""
        return time.time() - getattr(self, "_refused", {}).get(symbol, 0) < 86400

    def _no_limits_buy(self, sig: Signal, positions: dict, equity: float, approved: bool) -> str | None:
        if self.restricted(sig.symbol):
            return f"{sig.symbol} isn't allowed for this account (skipped for a day)."
        try:
            budget, cash = self.risk.budget(equity), self.broker.cash_available() * 0.98
            need = self.min_order_cost(sig.symbol, sig.price) * 1.03     # a little over the minimum, for price moves
            dollars = min(max(budget * self.NO_LIMITS_SLICE, need), cash)
            qty = self.broker.tradable_qty(sig.symbol, dollars / sig.price) if dollars >= max(need, 0.5) else 0.0
        except Exception as e:
            return f"Couldn't check with the exchange: {str(e)[:120]}"
        if qty <= 0:
            return f"Can't afford {sig.symbol}: its minimum order is about ${need:,.2f}, ${cash:,.2f} available."
        sig.notes = [n for n in sig.notes if not n.startswith("⚠")] + ["⚠ No-limits mode: safety checks skipped"]
        if self.approve_mode and not approved:
            self._ticket(sig, qty, [])
            return None
        return self._place(sig, qty, positions)

    # ---- the hunter: in No limits, buy the coin rising most today across the whole exchange -----------------
    HUNT_EVERY = 120
    HUNT_STOP, HUNT_TARGET, HUNT_DAYS = 0.12, 0.25, 7

    def hunt(self) -> str | None:
        if not (self.no_limits and self.desk == "crypto") or self.paused:
            return None
        if time.time() - getattr(self, "_last_hunt", 0) < self.HUNT_EVERY:
            return None
        self._last_hunt = time.time()
        held = self.positions()
        live = self.cfg.broker == "kraken" and self.cfg.mode != "sim"
        try:
            if live:
                from .kraken import movers, pairs
                ranked, ps = movers(min_volume_usd=0), pairs()
            else:   # practice: the coins the scanners watch, ranked by today's move
                ranked, ps = sorted(({"symbol": s, "change_pct": v["change_pct"], "price": v["price"]}
                                     for s, v in self.stats.items() if v.get("change_pct") is not None and v.get("price")),
                                    key=lambda m: -m["change_pct"]), {}
            spend = self.broker.cash_available() * 0.98
            # every coin on the exchange, biggest move today first
        except Exception as e:
            log.warning("hunter: %s", e)
            return self._hunt_report(f"couldn't read the market: {str(e)[:140]}", [])
        tried = []
        self._hunt_next = [{"symbol": m["symbol"], "change_pct": m["change_pct"], "price": m["price"],
                            "min_order": round((lambda i: max(i.get("ordermin", 0) * float(m["price"]), i.get("costmin", 0)) if i else 0)(ps.get(m["symbol"])), 2)}
                           for m in ranked if m["symbol"] not in held and not self.restricted(m["symbol"])][:6]
        for m in ranked:
            sym, p = m["symbol"], float(m["price"])
            if len(tried) >= 15:
                break
            if sym in held or self.restricted(sym):
                continue
            info = ps.get(sym)
            if info:
                need = max(info.get("ordermin", 0) * p, info.get("costmin", 0))
                if need > spend:
                    tried.append((sym, f"minimum order ${need:,.2f} is more than the ${spend:,.2f} available"))
                    continue
            plan = {"entry": p, "stop": p * (1 - self.HUNT_STOP), "target": p * (1 + self.HUNT_TARGET),
                    "risk_per_share": p * self.HUNT_STOP, "reward_risk": self.HUNT_TARGET / self.HUNT_STOP, "max_days": self.HUNT_DAYS}
            sig = Signal(sym, "buy", p, f"No-limits hunter: {m['change_pct']:+.1f}% today", -1,
                         notes=[f"⚠ No-limits hunter: {m['change_pct']:+.1f}% today" + (f", ${m['volume_usd']:,} traded in 24h" if m.get("volume_usd") else "")],
                         plan=plan)
            self._note_signal(sig)
            msg = self.handle_signal(sig) or "waiting for your approval on the Plan tab"
            log.info("hunter: %s -> %s", sym, msg)
            if msg.startswith("Buy") or msg.startswith("waiting"):
                return self._hunt_report(f"{sym} ({m['change_pct']:+.1f}% today): {msg}", tried, ok=True)
            tried.append((sym, msg))
        if not ranked:
            return self._hunt_report("no coins found on the exchange", tried)
        if not tried:
            return self._hunt_report("already holding every coin it can find", tried)
        return self._hunt_report("nothing affordable this round", tried)

    def _hunt_report(self, text: str, tried: list, ok: bool = False) -> str:
        self.hunter = {"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "ok": ok, "result": text,
                       "tried": [{"symbol": s, "why": w[:160]} for s, w in tried[:8]],
                       "next": getattr(self, "_hunt_next", []), "every_s": self.HUNT_EVERY}
        if ok or getattr(self, "_last_hunt_text", None) != text:   # tell the phone, without repeating itself
            self._last_hunt_text = text
            extra = "" if ok or not tried else " (tried " + "; ".join(f"{s}: {w[:70]}" for s, w in tried[:3]) + ")"
            self.notice(f"Hunter: {'bought ' if ok else ''}{text}{extra}")
        return text

    def set_meme_mode(self, on: bool) -> str:
        if self.desk != "crypto":
            return "Meme mode is for the crypto desk."
        self.meme_mode = bool(on)
        if not on:
            self.no_limits = False
        self._save_meme()
        log.info("meme mode %s from phone", "ON" if on else "OFF")
        if on and self.whales and self.cfg.mode != "sim":
            self.whales.start()
        follow = (" It follows the whales: a coin is bought only while its biggest traders are buying, and sold early when they sell."
                  if self.whales else " Add BIRDEYE_API_KEY on Render to also follow the whales.")
        return ("Meme mode on: the crypto bot now buys only Solana meme coins, even in a falling market. Stops and budgets still apply."
                + follow if on else "Meme mode off: back to normal crypto rules (no buys while Bitcoin is below its 200-day average).")

    @staticmethod
    def is_meme(symbol: str) -> bool:
        """Meme mode trades Solana meme coins."""
        from .whales import is_solana_meme
        return is_solana_meme(symbol)

    def whale_check(self, symbol: str) -> dict | None:
        """Meme mode's extra check: are this coin's biggest traders buying? (None = whale tracking is off)."""
        if not (self.meme_mode and self.whales and self.is_meme(symbol)):
            return None
        w = self.whales.signal(symbol)
        return {"name": "Whales", "ok": w.get("state") == "buying", "detail": w.get("why", "")}

    def _note_signal(self, sig: Signal) -> None:
        self.signal_seq += 1
        self.signals.append({"seq": self.signal_seq, "symbol": sig.symbol, "action": sig.action, "bot": sig.bot_id})
        self.last_signal[sig.symbol] = {"action": sig.action, "reason": sig.reason,
                                        "time": datetime.now(timezone.utc).isoformat(timespec="seconds")}

    def _load_plans(self) -> dict:
        try:
            return json.loads(self.plans_path.read_text())
        except Exception:
            return {}

    def _save_plans(self) -> None:
        try:
            self.plans_path.parent.mkdir(exist_ok=True)
            self.plans_path.write_text(json.dumps(self.plans))
        except Exception as e:
            log.warning("could not save exit plans: %s", e)

    def _block(self, sig: Signal, checks: list[dict]) -> None:
        bad = [c for c in checks if not c["ok"]]
        self.blocked.appendleft({"time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                 "symbol": sig.symbol, "setup": sig.setup, "price": px(sig.price),
                                 "reason": "; ".join(f"{c['name']}: {c['detail']}" for c in bad),
                                 "checks": checks, "plan": sig.plan, "odds": sig.odds, "ai": sig.ai})
        log.info("BLOCKED buy %s: %s", sig.symbol, self.blocked[0]["reason"])

    def _ticket(self, sig: Signal, qty: float, checks: list[dict]) -> None:
        """Approve mode: the buy waits on your phone until you tap Approve (or it expires)."""
        if any(t["symbol"] == sig.symbol for t in self.tickets.values()):
            return
        if len(self.tickets) >= int(self.pb.get("max_open_tickets", 3)):
            log.debug("ticket for %s skipped: %d already waiting for you", sig.symbol, len(self.tickets))
            return
        self.ticket_seq += 1
        tid = f"t{self.ticket_seq}"
        self.tickets[tid] = {"id": tid, "symbol": sig.symbol, "qty": qty, "price": px(sig.price), "ai": sig.ai,
                             "cost": round(qty * sig.price, 2), "setup": sig.setup, "reason": sig.reason,
                             "plan": sig.plan, "odds": sig.odds, "checks": checks, "notes": sig.notes,
                             "created": time.time(), "sig": sig}
        mins = self.pb.get("ticket_minutes", 15)
        self.pnl.push(f"Approve? Buy {sig.symbol}",
                      f"{qty:g} shares @ ~${sig.price:,.2f} (${qty * sig.price:,.0f})"
                      + (f"\nStop ${sig.plan['stop']:,.2f} · target ${sig.plan['target']:,.2f}" if sig.plan else "")
                      + (f"\nTime Machine: target first {sig.odds['target_first']:.0f}%, stop first {sig.odds['stop_first']:.0f}%"
                         if sig.odds and sig.odds.get("replays") else "")
                      + f"\nOpen the bot to approve. Expires in {mins} min.", "question")

    def expire_tickets(self) -> None:
        ttl = float(self.pb.get("ticket_minutes", 15)) * 60
        for tid in [k for k, t in self.tickets.items() if time.time() - t["created"] > ttl]:
            log.info("ticket %s for %s expired", tid, self.tickets[tid]["symbol"])
            del self.tickets[tid]

    def decide_ticket(self, tid: str, approve: bool) -> str:
        """Your answer from the phone. Approving re-checks everything at today's price first."""
        self.expire_tickets()
        t = self.tickets.pop(tid, None)
        if not t:
            return "That ticket expired or was already handled."
        if not approve:
            log.info("ticket %s: you skipped %s", tid, t["symbol"])
            return f"Skipped {t['symbol']}."
        sig: Signal = t["sig"]
        now = self.prices.get(sig.symbol, sig.price)
        if abs(now / sig.price - 1) > 0.015:
            return f"{sig.symbol} moved {now / sig.price - 1:+.1%} since the ticket; not buying at a different price."
        return self.handle_signal(sig, approved=True) or f"Buy {sig.symbol} sent."

    def switch(self, cfg: Config, broker) -> None:
        """Start trading with a new setup (same phone page, same history)."""
        self.cfg, self.broker, self.pb = cfg, broker or make_broker(cfg), cfg.playbook
        self.risk = RiskManager(cfg.risk)
        self.day, self.day_start_equity = None, self.broker.last_equity()
        self.health.clear()
        if self.desk == "stocks" and not self.calendar.backfilled:
            self.calendar.backfill(self.broker)

    def schwab_status(self) -> dict | None:
        if self.cfg.broker != "schwab":
            return None
        t = schwab_tokens(self.cfg)
        return {"configured": t.configured, **t.status(), "connect_url": "/schwab/connect"}

    # ---- backtest from the phone: a separate low-priority process, one at a time
    _bt_proc = None

    def backtest_status(self) -> dict:
        f = self.cfg.root / "state" / "backtest.json"
        try:
            res = json.loads(f.read_text())
        except Exception:
            res = None
        running = self._bt_proc is not None and self._bt_proc.poll() is None
        return {"running": running, "result": res}

    def start_backtest(self) -> str:
        import os
        import subprocess
        import sys
        if self._bt_proc is not None and self._bt_proc.poll() is None:
            return "A backtest is already running."
        try:   # leave room in the plan's memory for the live bot
            used = int(Path("/sys/fs/cgroup/memory.current").read_text()) / 2 ** 20
            if used > 360:
                return f"Not enough free memory right now ({used:.0f} MB in use). Try again later."
        except Exception:
            pass
        (self.cfg.root / "state").mkdir(exist_ok=True)
        self._bt_proc = subprocess.Popen([sys.executable, "-m", "bot.backtest", "--symbols", "120", "--days", "500"],
                                         cwd=str(self.cfg.root), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                         preexec_fn=lambda: os.nice(15))
        log.info("backtest started from phone")
        return "Backtest started: 120 stocks, about 2 years. It takes about 10 minutes; results appear here."

    def notice(self, text: str) -> None:
        log.info(text)
        self.notices.appendleft({"time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "text": text})

    @property
    def desk(self) -> str:
        return getattr(self.cfg, "desk", "stocks")

    def positions(self) -> dict:
        """This desk's positions only (the stock and crypto desks can share one brokerage account)."""
        from .crypto import is_crypto
        want = self.desk == "crypto"
        return {k: v for k, v in self.broker.get_positions().items() if is_crypto(k) == want}

    def _market_open(self) -> bool:
        if self.desk == "crypto":
            return True   # crypto never closes
        return self.broker.market_is_open() if hasattr(self.broker, "market_is_open") else True

    def _record(self, sig: Signal, qty: float, order_id: str, status: str) -> None:
        new = not self.trades_path.exists()
        with open(self.trades_path, "a", newline="") as f:
            w = csv.writer(f)
            if new:
                w.writerow(["time", "bot", "symbol", "action", "qty", "price", "reason", "status", "order_id"])
            w.writerow([datetime.now(timezone.utc).isoformat(timespec="seconds"), sig.bot_id, sig.symbol,
                        sig.action, qty, px(sig.price), sig.reason, status, order_id])

    def handle_ai(self) -> None:
        """Second opinions that came back: a confident SKIP blocks the buy (veto mode); otherwise it goes ahead."""
        if not self.ai.enabled:
            return
        for sig, ops in self.ai.ready():
            sig.ai = ops
            sig.notes = [n for n in sig.notes if not n.startswith(("✓ 🤖", "✗ 🤖"))] + [
                ("✗ " if o["verdict"] != "BUY" else "✓ ") + f"🤖 {o['ai']}: {o['verdict']} {o['confidence']}% · {o['reason']}" for o in ops]
            veto = self.ai.vetoed(ops)
            if veto:
                self._block(sig, [{"name": "AI second opinion", "ok": False,
                                   "detail": f"{veto['ai']} says SKIP ({veto['confidence']}%): {veto['reason']}"}])
                continue
            now = self.prices.get(sig.symbol, sig.price)
            if abs(now / sig.price - 1) > 0.01:
                log.info("AI reviewed %s but the price moved %+.1f%%; skipping", sig.symbol, (now / sig.price - 1) * 100)
                continue
            self.handle_signal(sig, ai_done=True)

    def handle_signal(self, sig: Signal, approved: bool = False, ai_done: bool = False) -> str | None:
        positions = self.positions()
        equity = self.broker.equity()
        if sig.action == "buy" and self.paused:
            return "Buying is paused."
        if sig.action == "buy" and sig.symbol in positions:
            return f"Already own {sig.symbol}."
        if sig.action == "buy" and self.no_limits and self.desk == "crypto":
            return self._no_limits_buy(sig, positions, equity, approved)
        if sig.action == "buy" and self.meme_mode and not self.is_meme(sig.symbol):
            return "Meme mode: only Solana meme coins are bought."
        qty, why = self.risk.size(sig, equity, positions)
        if qty <= 0:
            log.debug("skip %s %s: %s", sig.action, sig.symbol, why)
            return f"Not buying: {why}."
        if not self._market_open():
            log.debug("market closed, not placing %s %s", sig.action, sig.symbol)
            return "The market is closed."
        if sig.action == "buy" and sig.plan:
            # Budget manager: never risk more than max_loss_per_trade_pct of the budget at the stop.
            budget = self.risk.budget(equity)
            q_risk, _ = size_by_risk(budget, sig.plan, self.pb)
            qty = min(qty, math.floor(q_risk * 10_000) / 10_000 if self.cfg.risk.get("fractional_shares", True)
                      else math.floor(q_risk))
            limits = {**self.pb, "require_market_uptrend": False} if self.meme_mode and self.is_meme(sig.symbol) else self.pb
            checks = pre_trade_checks(qty=qty, plan=sig.plan, odds=sig.odds, limits=limits, budget=budget,
                                      buys_today=self.buys_today + (0 if approved else len(self.tickets)), halted=self.risk.halted,
                                      check_window=self.cfg.mode != "sim" and self.pb.get("entry_window", True))
            wc = self.whale_check(sig.symbol)
            if wc:
                checks.append(wc)
            names = {c["name"] for c in checks}   # (re-checked after an AI review: replace, don't repeat)
            sig.notes = [n for n in sig.notes if n[2:].split(":")[0] not in names] + [
                ("✓ " if c["ok"] else "✗ ") + f"{c['name']}: {c['detail']}" for c in checks]
            if qty <= 0 or not all(c["ok"] for c in checks):
                self._block(sig, checks)
                return "Blocked by the risk check: " + (self.blocked[0]["reason"] or "too small")
            if not ai_done and not approved and self.ai.enabled:
                news = (lambda s=sig.symbol: self.news.get(s)) if self.news else None
                if self.ai.submit(sig, news):
                    return f"Asking {' and '.join(self.ai.names())} for a second opinion on {sig.symbol}…"
            if self.approve_mode and not approved:
                self._ticket(sig, qty, checks)
                return None
        return self._place(sig, qty, positions)

    def _place(self, sig: Signal, qty: float, positions: dict) -> str | None:
        """Send an order that passed its checks (or a No-limits meme buy), and record it everywhere."""
        try:
            if sig.action == "buy":
                # Never borrow: shrink the buy to the cash actually in the account.
                cash = self.broker.cash_available()
                if qty * sig.price > cash:
                    qty = math.floor(cash * 0.995 / sig.price * 10_000) / 10_000
                qty = self.broker.tradable_qty(sig.symbol, qty)
                if qty <= 0 or qty * sig.price < 1:
                    log.debug("skip buy %s: not enough cash or whole shares only", sig.symbol)
                    return "Not enough cash."
            elif self.desk == "stocks" and self.opened_today.get(sig.symbol) == datetime.now(timezone.utc).date():
                # Selling a stock bought today is a "day trade". Small margin accounts get 3 per 5 days.
                left = self.broker.day_trades_left()
                urgent = sig.reason.lower().startswith(("stop-loss", "sell-all", "breakeven stop"))
                if left is not None and (left <= 0 or not urgent):
                    if sig.symbol not in self.day_trade_holds:
                        self.day_trade_holds.add(sig.symbol)
                        self.notice(f"Holding {sig.symbol} until tomorrow to avoid a day trade "
                                    f"({left} day trades left this week)")
                    return "Held to avoid a day trade."
        except Exception as e:
            log.warning("pre-trade check failed for %s: %s", sig.symbol, e)
            return "Could not check with the broker."
        try:
            entry = positions[sig.symbol].avg_entry if sig.symbol in positions else None
            oid = self.broker.market_order(sig.symbol, qty, sig.action, sig.price)
            self.n_trades += 1
            if sig.action == "buy":
                self.opened_today[sig.symbol] = datetime.now(timezone.utc).date()
                self.buys_today += 1
                if sig.plan:
                    self.plans[sig.symbol] = {**sig.plan, "opened": datetime.now(timezone.utc).date().isoformat(),
                                              "breakeven_after_r": self.pb.get("breakeven_after_r", 1.0),
                                              "trail_atr": self.pb.get("trail_atr", 2.0),
                                              "let_winners_run": self.pb.get("let_winners_run", True), "ai": sig.ai,
                                              "setup": sig.setup, "odds": sig.odds}
                    self._save_plans()
                p = sig.plan
                self.pnl.push(f"Bought {sig.symbol}", f"{qty:g} shares @ ~${sig.price:,.2f}"
                              + (f"\nStop ${p['stop']:,.2f} · target ${p['target']:,.2f} · out within {p['max_days']} days" if p else "")
                              + (f"\n{sig.setup}" if sig.setup else ""), "shopping_cart")
            else:
                self.opened_today.pop(sig.symbol, None)
                if self.plans.pop(sig.symbol, None) is not None:
                    self._save_plans()
                if entry:
                    gain = (sig.price - entry) * qty
                    self.pnl.push(f"Sold {sig.symbol}: {'+' if gain >= 0 else '-'}${abs(gain):,.2f}",
                                  f"{qty:g} shares @ ~${sig.price:,.2f} · {sig.reason}",
                                  "moneybag" if gain >= 0 else "small_red_triangle_down")
            self.pnl.on_trade(sig.action, qty, sig.price, entry)
            profit = round((sig.price - entry) * qty, 2) if sig.action == "sell" and entry else None
            self._record(sig, qty, oid, "submitted")
            if sig.bot_id < 0:  # sells decided by the trading bot itself (stop-loss etc.)
                self._note_signal(sig)
            self.recent_trades.appendleft({
                "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "symbol": sig.symbol, "action": sig.action, "qty": qty,
                "price": px(sig.price), "reason": sig.reason,
                "score": sig.score, "notes": sig.notes, "profit": profit,
                "setup": sig.setup, "plan": sig.plan, "odds": sig.odds, "ai": sig.ai,
                "source": "risk manager" if sig.bot_id < 0 else f"scanner-{sig.bot_id}"})
            try:
                start, now, _ = self.day_numbers()
                self.calendar.on_trade(self.recent_trades[0], now, start)
            except Exception as e:
                log.warning("calendar: %s", e)
            src = "risk manager" if sig.bot_id < 0 else f"scanner-{sig.bot_id}"
            log.info("%s %s x%s @ ~%.2f  (%s, from %s)",
                     sig.action.upper(), sig.symbol, qty, sig.price, sig.reason, src)
            return f"{sig.action.title()} {sig.symbol} sent."
        except Exception as e:
            self._record(sig, qty, "", f"failed: {e}")
            log.warning("order failed %s %s: %s", sig.action, sig.symbol, e)
            if sig.action == "buy" and any(k in str(e) for k in ("restricted", "Invalid permissions", "Unknown asset pair", "not available")):
                self._refused = {**getattr(self, "_refused", {}), sig.symbol: time.time()}
            self.notice(f"Order failed: {sig.action} {sig.symbol}: {str(e)[:140]}")
            return f"Order failed: {str(e)[:140]}"

    def risk_sweep(self) -> None:
        today = datetime.now(timezone.utc).date()
        if today != self.day:  # new trading day: reset the daily-loss halt
            self.day, self.risk.halted = today, False
            self.buys_today = 0
            self.day_trade_holds.clear()
            self.day_start_equity = self.broker.last_equity()
            self.pnl.new_day()
        if self.risk.check_daily_loss(self.broker.equity(), self.day_start_equity):
            log.warning("daily loss limit reached; buying halted until tomorrow")
        self.expire_tickets()
        self.handle_ai()
        st = self.schwab_status()
        if st and st["connected"] and st["days_left"] < 1 and self.schwab_warned != today:   # Schwab's weekly sign-in
            self.schwab_warned = today
            self.notice("Your Schwab sign-in ends within a day: tap Connect Schwab in the Broker tab to renew it.")
            self.pnl.push("Reconnect Schwab", "Schwab's sign-in lasts 7 days. Open the bot, Broker tab, Connect Schwab.", "warning")
        held = self.positions()
        if any(k not in held for k in self.plans):   # sold some other way (e.g. by hand)
            self.plans = {k: v for k, v in self.plans.items() if k in held}
            self._save_plans()
        exiting = set()
        for sig in self.risk.exits(held, self.plans, today):
            sig.bot_id = -1  # executor-generated
            exiting.add(sig.symbol)
            self.handle_signal(sig)
        try:
            self.hunt()
        except Exception as e:
            log.warning("hunter: %s", e)
        if self.meme_mode and self.whales:   # follow the whales out: sell a meme coin early when they're selling
            for sym, p in held.items():
                if sym not in exiting and self.is_meme(sym) and self.whales.signal(sym).get("state") == "selling":
                    self.handle_signal(Signal(sym, "sell", p.current_price, "whales are selling", -1))
        self.pnl.tick(self.broker.equity(), self.day_start_equity, self.positions(), self._market_open())
        start, now, _ = self.day_numbers()
        self.calendar.update(now, start, today)

    @property
    def shares_account(self) -> bool:
        """The crypto desk on the same Alpaca account as the stock desk: the account's numbers are both desks'."""
        return self.desk == "crypto" and hasattr(self.broker, "client") and self.cfg.mode in ("paper", "live")

    def day_numbers(self, eq: float | None = None) -> tuple[float, float, float]:
        """(start, now, P&L) for today. On a shared account the crypto desk counts only its own coins:
        sells today plus today's move in the coins it holds."""
        eq = self.broker.equity() if eq is None else eq
        if not self.shares_account:
            return self.day_start_equity, eq, eq - self.day_start_equity
        pnl = self.pnl.realized_day + sum(p.day_pl or 0 for p in self.positions().values())
        base = self.risk.budget(self.day_start_equity or eq)
        return base, base + pnl, pnl

    def status(self) -> str:
        pos = self.positions()
        tracked = sum(h.get("got_data", 0) for h in self.health.values())
        return (f"equity ${self.broker.equity():,.0f} | {len(pos)} positions | {self.n_trades} trades | "
                f"{len(self.health)}/{self.cfg.num_scanner_bots} scanners up, {tracked} stocks with data"
                + (" | HALTED" if self.risk.halted else ""))

    # ---- a small test trade on Kraken, from the phone: proves buying and selling both work -------------
    TEST_DOLLARS = 10.0

    def test_trade(self) -> str:
        if self.desk != "crypto" or self.cfg.broker != "kraken" or self.cfg.mode != "live":
            return ("The test trade works once crypto runs on Kraken in live mode: set CRYPTO_BROKER=kraken, the Kraken keys "
                    "and CRYPTO_MAX_CAPITAL on Render (the Broker tab shows what's missing).")
        if time.time() - getattr(self, "_last_test", 0) < 600:
            return "One test trade every 10 minutes. The last one is still running or just finished."
        from .kraken import tickers
        sym = "BTC/USD"
        try:
            price = tickers([sym])[sym]["last"]
            if self.broker.cash_available() < self.TEST_DOLLARS * 1.02:
                return f"Not enough US dollars on Kraken for a ${self.TEST_DOLLARS:.0f} test."
            qty = self.broker.tradable_qty(sym, self.TEST_DOLLARS / price)
            if qty <= 0:
                return "Kraken's minimum Bitcoin order is bigger than the test amount right now."
        except Exception as e:
            return f"Couldn't reach Kraken: {str(e)[:140]}"
        self._last_test = time.time()
        res = self._test_fill(Signal(sym, "buy", price, "test trade from the phone"), qty, None)
        if not res.startswith("Bought"):
            return res
        threading.Timer(60, self._test_sell, args=(sym, qty, price)).start()
        return f"{res} It sells back automatically in 1 minute; watch the Trades tab."

    def _test_sell(self, sym: str, qty: float, entry: float) -> None:
        from .kraken import tickers
        try:
            price = tickers([sym])[sym]["last"]
        except Exception:
            price = entry
        held = self.positions().get(sym)
        qty = min(qty, held.qty) if held else qty
        msg = self._test_fill(Signal(sym, "sell", price, "test trade: selling it back"), qty, entry)
        self.notice("Kraken test trade: " + msg)
        self.pnl.push("Kraken test trade done", msg, "white_check_mark" if msg.startswith("Sold") else "warning")

    def _test_fill(self, sig: Signal, qty: float, entry: float | None) -> str:
        with self.lock:
            try:
                oid = self.broker.market_order(sig.symbol, qty, sig.action, sig.price)
            except Exception as e:
                self._record(sig, qty, "", f"failed: {e}")
                return f"Kraken refused the test {sig.action}: {str(e)[:160]}"
            self.n_trades += 1
            profit = round((sig.price - entry) * qty, 2) if entry else None
            self.pnl.on_trade(sig.action, qty, sig.price, entry)
            self._record(sig, qty, oid, "submitted")
            self._note_signal(sig)
            self.recent_trades.appendleft({
                "time": datetime.now(timezone.utc).isoformat(timespec="seconds"), "symbol": sig.symbol, "action": sig.action,
                "qty": qty, "price": px(sig.price), "reason": sig.reason, "score": None, "notes": [], "profit": profit,
                "setup": None, "plan": None, "odds": None, "ai": None, "source": "risk manager"})
            try:
                start, now, _ = self.day_numbers()
                self.calendar.on_trade(self.recent_trades[0], now, start)
            except Exception as e:
                log.warning("calendar: %s", e)
            log.info("TEST %s %s x%s @ ~%.2f (Kraken order %s)", sig.action.upper(), sig.symbol, qty, sig.price, oid)
        cost = qty * sig.price
        return (f"Bought {qty:g} BTC (about ${cost:,.2f}) on Kraken, order {oid}." if sig.action == "buy"
                else f"Sold {qty:g} BTC (about ${cost:,.2f}) on Kraken, order {oid}. Buying and selling both work.")

    def sell_all(self) -> None:
        for p in self.positions().values():
            self.handle_signal(Signal(p.symbol, "sell", p.current_price, "sell-all from phone", -1))

    def snapshot(self) -> dict:
        with self.lock:
            pos = self.positions()
            eq = self.broker.equity()
            day = self.day_numbers(eq)
            return {
                "mode": self.cfg.mode, "equity": round(eq, 2),
                "day_change_pct": round(day[2] / day[0] * 100, 2) if day[0] else 0,
                "paused": self.paused, "halted": self.risk.halted, "trades": self.n_trades,
                "max_capital": self.risk.cap, "invested": round(self.risk.invested(pos), 2),
                "uptime_min": int((time.time() - self.started) / 60),
                "scanners": [{"id": k, **v} for k, v in sorted(self.health.items())],
                "num_scanners": self.cfg.num_scanner_bots,
                "positions": sorted(({"symbol": p.symbol, "qty": p.qty, "entry": px(p.avg_entry),
                                      "price": px(p.current_price), "value": round(p.market_value, 2),
                                      "pl_pct": round((p.current_price / p.avg_entry - 1) * 100, 2) if p.avg_entry else 0}
                                     for p in pos.values()), key=lambda x: -x["value"]),
                "recent_trades": list(self.recent_trades)[:25],
                "equity_history": list(self.equity_history),
                "signals": list(self.signals),
                "pnl_reports": list(reversed(self.pnl.reports)),
                "pnl_every_minutes": self.pnl.every / 60,
                "realized_today": round(self.pnl.realized_day, 2),
                "day_pnl": round(day[2], 2),
                "win_rate": round(self.pnl.wins / (self.pnl.wins + self.pnl.losses) * 100)
                if self.pnl.wins + self.pnl.losses else None,
                "notifications": bool(self.pnl.topic),
                "prices": {k: px(v) for k, v in self.prices.items()},
                "broker": self.broker_info(),
                "notices": list(self.notices),
                "changes": {k: v["change_pct"] for k, v in self.stats.items() if "change_pct" in v},
                "risk": {k: self.cfg.risk.get(k) for k in ("stop_loss_pct", "take_profit_pct", "max_open_positions",
                                                           "max_daily_loss_pct", "position_size_pct")},
                "min_score": self.cfg.strategy.get("min_research_score", 60),
                "bar_timeframe": self.cfg.strategy.get("bar_timeframe", "1Day"),
                "ai": {"enabled": self.ai.enabled, "mode": self.ai.mode, "models": self.ai.names(),
                       "calls_today": self.ai.calls, "max_calls": self.ai.max_calls},
                "whales": self.whales.snapshot() if self.whales else None,
                "hunter": getattr(self, "hunter", None),
                "playbook": {"approve_mode": self.approve_mode, "meme_mode": self.meme_mode, "no_limits": self.no_limits,
                             "buys_today": self.buys_today,
                             "ticket_minutes": self.pb.get("ticket_minutes", 15),
                             "max_trades_per_day": self.pb.get("max_trades_per_day", 20),
                             "max_loss_per_trade": round(self.risk.budget(eq) * float(self.pb.get("max_loss_per_trade_pct", 0.005)), 2),
                             "reward_risk": self.pb.get("reward_risk", 1.5),
                             "tickets": [{k: v for k, v in t.items() if k != "sig"} |
                                         {"expires_in": max(0, int(float(self.pb.get("ticket_minutes", 15)) * 60 - (time.time() - t["created"])))}
                                         for t in self.tickets.values()],
                             "blocked": list(self.blocked)[:12],
                             "plans": self.plans},
                "congress": self.congress.snapshot() if self.congress else None,
                "backtest": self.backtest_status() if self.desk == "stocks" else None,
            }

    def broker_info(self) -> dict:
        """Connection status for the phone's Broker tab."""
        cfg = self.cfg
        info = {"mode": cfg.mode, "requested": getattr(cfg, "requested_mode", cfg.mode),
                "issues": list(getattr(cfg, "issues", [])), "connected": cfg.mode in ("paper", "live"),
                "broker": {"schwab": "Schwab", "kraken": "Kraken"}.get(cfg.broker, "Alpaca") if cfg.mode in ("paper", "live") else "Simulator",
                "which": cfg.broker, "schwab": self.schwab_status()}
        b = self.broker
        if hasattr(b, "info"):   # Schwab
            try:
                info.update(b.info())
            except Exception as e:
                info["error"] = str(e)[:200]
        elif hasattr(b, "account"):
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
            pos = self.positions().get(sym)
            r = self.cfg.risk
            held = None
            if pos:
                held = {"qty": pos.qty, "entry": px(pos.avg_entry), "price": px(pos.current_price),
                        "value": round(pos.market_value, 2),
                        "pl": round((pos.current_price - pos.avg_entry) * pos.qty, 2),
                        "pl_pct": round((pos.current_price / pos.avg_entry - 1) * 100, 2) if pos.avg_entry else 0,
                        "stop": round(pos.avg_entry * (1 - r["stop_loss_pct"]), 2),
                        "target": round(pos.avg_entry * (1 + r["take_profit_pct"]), 2)}
                if sym in self.plans:   # bought with an exit plan: its own stop and target
                    held.update(stop=self.plans[sym]["stop"], target=self.plans[sym]["target"])
            return {"symbol": sym, "bot": bot, "profile": self.profiles.get(sym, {}),
                    "stats": self.stats.get(sym, {}), "price": self.prices.get(sym),
                    "position": held, "last_signal": self.last_signal.get(sym),
                    "min_score": self.cfg.strategy.get("min_research_score", 60),
                    "fast": self.cfg.strategy["fast_sma"], "slow": self.cfg.strategy["slow_sma"],
                    "long": self.cfg.strategy.get("trend_sma", 50),
                    "trades": [t for t in self.recent_trades if t["symbol"] == sym][:5],
                    "plan": self.plans.get(sym),
                    "setups": self.stats.get(sym, {}).get("setups", []),
                    "blocked": next((b for b in self.blocked if b["symbol"] == sym), None),
                    "ticket": next(({k: v for k, v in t.items() if k != "sig"} for t in self.tickets.values()
                                    if t["symbol"] == sym), None),
                    "congress": self.congress.for_symbol(sym) if self.congress else []}

    def run(self, in_q: mp.Queue, n_scanners: int, stop: mp.Event) -> None:
        done, last_status = 0, 0.0
        while done < n_scanners:
            if self.sell_all_requested:
                with self.lock:
                    self.sell_all_requested = False
                    self.sell_all()
            if self.restart_requested:
                log.info("restarting trading with the new broker setup")
                break
            try:
                kind, bot_id, payload = in_q.get(timeout=1)
            except queue.Empty:
                if stop.is_set():
                    break
                with self.lock:
                    self.handle_ai()   # second opinions that arrived while the market was quiet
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
