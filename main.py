"""Start the trading system: N scanner bots + 1 execution bot.

    python main.py                 # run with config.yaml
    python main.py --cycles 30     # stop after 30 scan cycles (handy for testing)
"""
from __future__ import annotations

import argparse
import logging
import multiprocessing as mp
import signal

from bot.bots import ExecutionBot, scanner_bot
from bot.config import load_config
from bot.dashboard import start_dashboard
from bot.universe import load_profiles, load_universe, shard


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="config.yaml")
    ap.add_argument("--keep-dashboard", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--cycles", type=int, default=None, help="stop after N scan cycles")
    args = ap.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [executor] %(message)s")
    log = logging.getLogger("bot")
    cfg = load_config(args.config)

    symbols = load_universe(cfg.root / cfg.universe_file, cfg.extra_symbols, cfg.max_symbols)
    shards = shard(symbols, cfg.num_scanner_bots)
    log.info("mode=%s | %d stocks | %d scanner bots (~%d stocks each)",
             cfg.mode.upper(), len(symbols), len(shards), len(shards[0]))
    if cfg.mode == "live":
        log.warning("*** LIVE TRADING WITH REAL MONEY ***")

    ctx = mp.get_context("spawn")
    q, stop = ctx.Queue(), ctx.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())

    executor = ExecutionBot(cfg)  # build before starting scanners so bad keys fail fast
    executor.shards = shards
    executor.profiles = load_profiles(cfg.root / cfg.universe_file)
    if cfg.dashboard.get("enabled", True):
        start_dashboard(executor, int(cfg.dashboard.get("port", 8080)))
    procs = [ctx.Process(target=scanner_bot, args=(i, s, cfg, q, stop, args.cycles), daemon=True)
             for i, s in enumerate(shards)]
    for p in procs:
        p.start()
    try:
        executor.run(q, len(procs), stop)
    finally:
        stop.set()
        for p in procs:
            p.join(timeout=10)
    if args.keep_dashboard:  # used for testing the phone page after a short run
        import time
        time.sleep(3600)


if __name__ == "__main__":
    main()
