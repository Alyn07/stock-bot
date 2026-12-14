"""Start the trading system: N scanner bots + 1 execution bot.

    python main.py                 # run with config.yaml
    python main.py --cycles 30     # stop after 30 scan cycles (handy for testing)
"""
from __future__ import annotations

import os

# One math thread per bot: the bots already run in parallel, and thread pools don't survive forking.
for _v in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
    os.environ.setdefault(_v, "1")

import argparse
import logging
import multiprocessing as mp
import signal
import threading
import time

from bot.bots import ExecutionBot, scanner_bot
from bot.config import load_config
from bot.dashboard import start_dashboard
from bot.universe import load_profiles, load_universe, shard


def _works_on_other_account(AlpacaBroker, cfg):
    """Keys refused: see if they belong to the other kind of account (paper vs live), only to give a
    clear message. Nothing is traded here."""
    try:
        AlpacaBroker(cfg.api_key, cfg.secret_key, paper=not cfg.paper).account()
        return "live" if cfg.paper else "paper"
    except Exception:
        return None


def connect_schwab(cfg, log):
    """Schwab: needs your weekly sign-in (Broker tab -> Connect Schwab). Until then: practice on the simulator."""
    from bot.bots import schwab_tokens
    from bot.schwab import SchwabBroker, SchwabError
    t = schwab_tokens(cfg)
    if not t.status()["connected"]:
        cfg.issues.append("Schwab isn't connected yet: open the Broker tab and tap Connect Schwab (Schwab asks again every 7 days).")
        cfg.mode = "sim"
        log.warning(cfg.issues[-1])
        return None
    for attempt in range(4):
        try:
            broker = SchwabBroker(t)
            broker.equity()
            log.info("connected to Schwab account ••••%s | equity $%s | cash the bot may use $%s",
                     broker.number[-4:], broker.equity(), broker.cash_available())
            return broker
        except SchwabError as e:
            if "(401)" in str(e) or "sign-in" in str(e).lower():
                cfg.issues.append(f"Schwab: {e} Tap Connect Schwab in the Broker tab.")
                cfg.mode = "sim"
                return None
            log.warning("can't reach Schwab yet (%s); retrying", e)
            time.sleep(5 * (attempt + 1))
    raise SystemExit("Can't reach Schwab. Exiting so the host restarts the bot.")


def connect_broker(cfg, log):
    """Check the brokerage connection before trading. Bad keys: fall back to the simulator and say
    why on the phone. Alpaca unreachable: retry, then exit so the host restarts the bot."""
    if cfg.mode == "sim":
        return None
    if cfg.broker == "schwab":
        return connect_schwab(cfg, log)
    from bot.broker import AlpacaBroker
    for attempt in range(6):
        try:
            broker = AlpacaBroker(cfg.api_key, cfg.secret_key, paper=cfg.paper)
            acct = broker.account()
            break
        except Exception as e:
            try:
                code = e.status_code
            except Exception:
                code = None
            if code in (401, 403):
                kind = "paper" if cfg.paper else "live"
                other = _works_on_other_account(AlpacaBroker, cfg)
                if other == "live":
                    msg = ("These are LIVE (real money) Alpaca keys, but the bot is set to practice. To trade real money set "
                           "BOT_MODE=live, MAX_CAPITAL (your cap) and CONFIRM_LIVE_TRADING=yes; or use paper keys to practice.")
                elif other == "paper":
                    msg = "These are PAPER (practice) Alpaca keys, but the bot is set to live. Use your live-account keys for real money."
                else:
                    msg = (f"Alpaca rejected your keys (error {code}). Check they're copied exactly (no spaces), "
                           f"and that they are {kind}-account keys (paper and live keys are different).")
                cfg.issues.append(msg)
                cfg.mode = "sim"
                log.error(cfg.issues[-1])
                return None
            log.warning("can't reach Alpaca yet (%s); retrying", e)
            time.sleep(min(60, 3 * 2 ** attempt))
    else:
        raise SystemExit("Can't reach Alpaca. Exiting so the host restarts the bot.")
    status = str(getattr(acct.status, "value", acct.status))
    if status != "ACTIVE" or acct.trading_blocked or acct.account_blocked:
        cfg.issues.append(f"Your Alpaca account can't trade yet (status {status}). Finish setting it up on alpaca.markets.")
        cfg.mode = "sim"
        log.error(cfg.issues[-1])
        return None
    log.info("connected to Alpaca %s account ••••%s | equity $%s | cash $%s", "PAPER" if cfg.paper else "LIVE",
             str(acct.account_number)[-4:], acct.equity, acct.cash)
    return broker


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--keep-dashboard", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--cycles", type=int, default=None, help="stop after N scan cycles")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [executor] %(message)s")
    log = logging.getLogger("bot")
    executor = crypto = None
    while True:   # one pass per trading session; starts again when the broker setup changes (e.g. Schwab connected)
        cfg = load_config(args.config)
        for issue in cfg.issues:
            log.warning("setup: %s", issue)
        try:
            broker = connect_broker(cfg, log)
        except SystemExit:
            raise
        except Exception as e:   # never take the website down: practice instead and say why on the phone
            log.exception("broker connection failed")
            cfg.issues.append(f"Couldn't connect to the broker ({type(e).__name__}: {str(e)[:160]}). Practicing until it's fixed.")
            cfg.mode, broker = "sim", None
        symbols = load_universe(cfg.root / cfg.universe_file, cfg.extra_symbols, cfg.max_symbols)
        shards = shard(symbols, cfg.num_scanner_bots)
        log.info("mode=%s | broker=%s | %d stocks | %d scanner bots (~%d stocks each)",
                 cfg.mode.upper(), cfg.broker, len(symbols), len(shards), len(shards[0]))
        if cfg.mode == "live":
            log.warning("*** LIVE TRADING WITH REAL MONEY ***")
        try:
            ctx = mp.get_context("forkserver")
            ctx.set_forkserver_preload(["numpy", "pandas", "bot.strategy", "bot.playbook", "bot.data", "bot.bots",
                                        "alpaca.data.historical", "alpaca.data.requests"])
        except ValueError:
            ctx = mp.get_context("spawn")
        q, stop = ctx.Queue(), ctx.Event()
        signal.signal(signal.SIGINT, lambda *_: stop.set())
        signal.signal(signal.SIGTERM, lambda *_: stop.set())
        # the crypto desk: a second galaxy with its own bots and budget
        ccfg, cshards = None, []
        if cfg.crypto.get("enabled", True) and os.getenv("CRYPTO", "").strip().lower() not in ("off", "no", "0", "false"):
            from bot import crypto as cr
            try:
                ccfg = cr.desk_config(cfg)
            except Exception as e:
                log.exception("crypto desk setup failed")
                cfg.issues.append(f"The crypto desk couldn't start ({type(e).__name__}: {str(e)[:120]}).")
                ccfg = None
        if ccfg is not None:
            for issue in ccfg.issues:
                log.warning("crypto setup: %s", issue)
            same = ccfg.mode == cfg.mode and ccfg.mode != "sim" and cfg.broker == "alpaca" and ccfg.broker == "alpaca"
            if ccfg.broker == "kraken" and ccfg.mode != "sim":
                from bot.kraken import tradable_pairs as kraken_pairs
                tradable = kraken_pairs()
            else:
                tradable = cr.tradable_pairs(cfg.api_key, cfg.secret_key, cfg.paper) if same else None
            cshards = cr.shards(tradable)
            cbroker = broker if same else None
        if executor is None:
            executor = ExecutionBot(cfg, broker=broker)
            executor.profiles = load_profiles(cfg.root / cfg.universe_file)
            state_dir = cfg.root / "state"
            if os.getenv("PORT") and not os.path.ismount(state_dir):   # on Render without a disk
                executor.notice("Saved data (exit plans, P&L calendar, Schwab sign-in) is erased whenever Render restarts the bot. "
                                "Fix: Render → your service → Disks → Add disk, mount path /app/state, 1 GB.")
            elif os.path.ismount(state_dir):
                log.info("saved data is on a disk at %s: it survives restarts", state_dir)
            from bot.feeds import CongressFeed, NewsFeed
            if cfg.playbook.get("congress", True):
                executor.congress = CongressFeed(set(symbols))
                executor.congress.start()
            if ccfg:
                crypto = ExecutionBot(ccfg, broker=cbroker)
                crypto.profiles = cr.profiles()
            if cfg.dashboard.get("enabled", True):
                start_dashboard(executor, int(os.getenv("PORT") or cfg.dashboard.get("port", 8080)), desks={"crypto": crypto} if crypto else None)
        else:
            with executor.lock:
                executor.switch(cfg, broker)
                executor.restart_requested = False
            executor.notice(f"Trading restarted: {executor.broker_info()['broker']} ({cfg.mode})")
        executor.shards = shards
        executor.news = None
        if cfg.mode in ("paper", "live") and cfg.broker == "alpaca":
            from bot.feeds import NewsFeed
            try:
                executor.news = NewsFeed(cfg.api_key, cfg.secret_key)
            except Exception as e:
                log.warning("news unavailable: %s", e)
        # the scanner bots share a few processes (each process costs ~25 MB; a 512 MB plan has no room for 13)
        n_proc = max(1, min(len(shards), int(os.getenv("SCANNER_PROCESSES") or cfg.dashboard.get("scanner_processes") or 2)))
        groups = [list(range(len(shards)))[k::n_proc] for k in range(n_proc)]
        procs = [ctx.Process(target=scanner_bot, args=(g, [shards[i] for i in g], cfg, q, stop, args.cycles), daemon=True)
                 for g in groups if g]
        cthread = None
        if crypto and ccfg:
            if crypto.cfg is not ccfg:
                with crypto.lock:
                    crypto.switch(ccfg, cbroker)
            crypto.shards = cshards
            cq = ctx.Queue()
            ids = [i for i, s_ in enumerate(cshards) if s_]   # all coin families share one process (saves memory)
            procs.append(ctx.Process(target=scanner_bot, args=(ids, [cshards[i] for i in ids], ccfg, cq, stop, args.cycles), daemon=True))
            n_c = len(ids)
            cthread = threading.Thread(target=crypto.run, args=(cq, n_c, stop), daemon=True, name="crypto-desk")
        for p in procs:
            p.start()
        if cthread:
            cthread.start()
        try:
            executor.run(q, len(shards), stop)
        finally:
            stop.set()
            for p in procs:
                p.join(timeout=10)
            if cthread:
                cthread.join(timeout=15)
        if not executor.restart_requested:
            break
    if args.keep_dashboard:  # used for testing the phone page after a short run
        import time
        time.sleep(3600)


if __name__ == "__main__":
    main()
