"""The crypto desk: a second galaxy that trades coins around the clock.

Same idea as the stock desk: one trading bot (the sun) places every order, and scanner bots (planets) each
watch one family of coins (moons). It runs beside the stock desk with its own budget (CRYPTO_MAX_CAPITAL),
its own risk limits tuned for crypto's bigger swings, and the same playbook (setups, exit plans, Time Machine,
risk check, optional AI second opinions).

Crypto trades 24/7, so there are no market hours, no entry window and no day-trade rule. Orders go through
Alpaca (paper or live). Schwab's API has no crypto, so with BROKER=schwab the crypto desk practices on the
simulator. Not financial advice: coins can fall 20% in a day.
"""
from __future__ import annotations

import copy
import os

# The coins, grouped into the scanner bots (planets). Only coins Alpaca lists as tradable are traded.
FAMILIES = {
    "Layer 1": ["BTC", "ETH", "SOL", "AVAX", "DOT", "XTZ"],
    "Payments": ["XRP", "LTC", "BCH", "XLM"],
    "DeFi": ["UNI", "AAVE", "CRV", "SUSHI", "MKR", "YFI", "LINK"],
    "Web3": ["GRT", "BAT", "FIL", "RENDER"],
    "Meme": ["DOGE", "SHIB", "PEPE", "BONK", "WIF", "TRUMP", "POPCAT", "PENGU", "FARTCOIN", "MEW", "BOME", "PNUT",
             "GOAT", "MOODENG", "AI16Z", "MELANIA", "GIGA", "FWOG",   # BONK to FWOG: Solana meme coins (Meme mode)
             "FLOKI", "TURBO", "BRETT", "MOG", "NEIRO", "SPX", "PONKE", "SLERF", "MYRO", "WEN", "TREMP", "MICHI",
             "SUNDOG", "DOG", "BABYDOGE", "CHILLGUY", "PUMP", "DOGS", "ACT", "ZEREBRO", "GRIFFAIN", "ARC",
             "SWARMS", "VINE", "USELESS", "TROLL", "ANIME", "KEKIUS", "PORK", "APU", "COQ", "KEYCAT", "NPC",
             "BODEN", "MOTHER", "RETARDIO", "HPOS10I", "LADYS", "SHIB2", "PEOPLE", "MEME", "BAN", "LUCE", "PEPECOIN"],
             # meme coins for No-limits mode; only the ones your exchange lists are traded
}

PROFILES = {
    "BTC": ("Bitcoin", "Digital gold, the first cryptocurrency", 2009),
    "ETH": ("Ethereum", "Smart-contract platform", 2015),
    "SOL": ("Solana", "Fast smart-contract platform", 2020),
    "AVAX": ("Avalanche", "Smart-contract platform", 2020),
    "DOT": ("Polkadot", "Network of blockchains", 2020),
    "XTZ": ("Tezos", "Self-upgrading blockchain", 2018),
    "XRP": ("XRP", "Payments and transfers", 2012),
    "LTC": ("Litecoin", "Faster, lighter Bitcoin", 2011),
    "BCH": ("Bitcoin Cash", "Bitcoin fork for payments", 2017),
    "XLM": ("Stellar", "Cross-border payments", 2014),
    "UNI": ("Uniswap", "Decentralized exchange", 2020),
    "AAVE": ("Aave", "Lending and borrowing", 2020),
    "CRV": ("Curve", "Stablecoin exchange", 2020),
    "SUSHI": ("SushiSwap", "Decentralized exchange", 2020),
    "MKR": ("Maker", "Runs the DAI stablecoin", 2017),
    "YFI": ("yearn.finance", "Yield strategies", 2020),
    "LINK": ("Chainlink", "Price feeds for blockchains", 2017),
    "GRT": ("The Graph", "Indexing blockchain data", 2020),
    "BAT": ("Basic Attention Token", "Brave browser ads", 2017),
    "FIL": ("Filecoin", "Decentralized storage", 2020),
    "RENDER": ("Render", "GPU rendering network", 2017),
    "DOGE": ("Dogecoin", "The original meme coin", 2013),
    "SHIB": ("Shiba Inu", "Meme coin", 2020),
    "PEPE": ("Pepe", "Meme coin", 2023),
    "TRUMP": ("Official Trump", "Solana meme coin", 2025),
    "BONK": ("Bonk", "Solana meme coin", 2022),
    "WIF": ("dogwifhat", "Solana meme coin", 2023),
    "POPCAT": ("Popcat", "Solana meme coin", 2023),
    "PENGU": ("Pudgy Penguins", "Solana meme coin", 2024),
    "FARTCOIN": ("Fartcoin", "Solana meme coin", 2024),
    "MEW": ("cat in a dogs world", "Solana meme coin", 2024),
    "BOME": ("BOOK OF MEME", "Solana meme coin", 2024),
    "PNUT": ("Peanut the Squirrel", "Solana meme coin", 2024),
    "GOAT": ("Goatseus Maximus", "Solana meme coin", 2024),
    "MOODENG": ("Moo Deng", "Solana meme coin", 2024),
    "AI16Z": ("ai16z", "Solana AI-agent meme coin", 2024),
    "MELANIA": ("Official Melania", "Solana meme coin", 2025),
    "GIGA": ("Gigachad", "Solana meme coin", 2024),
    "FWOG": ("Fwog", "Solana meme coin", 2024),
}


def pair(coin: str) -> str:
    return f"{coin}/USD"


def is_crypto(symbol: str) -> bool:
    return "/" in symbol


def shards(tradable: set[str] | None = None) -> list[list[str]]:
    """One scanner bot per family, keeping only coins the broker can trade."""
    out = []
    for coins in FAMILIES.values():
        lst = [pair(c) for c in coins if tradable is None or pair(c) in tradable]
        out.append(lst)
    return out


def profiles() -> dict:
    out = {}
    for fam, coins in FAMILIES.items():
        for c in coins:
            name, what, year = PROFILES.get(c, (c, "", None))
            out[pair(c)] = {"name": name, "sector": fam, "industry": what, "founded": str(year or ""), "hq": "Decentralized"}
    return out


def desk_config(cfg):
    """The stock config, adjusted for crypto."""
    c = copy.deepcopy(cfg)
    raw = cfg.crypto
    c.desk = "crypto"
    c.num_scanner_bots = len(FAMILIES)
    c.strategy.update(raw.get("strategy") or {})
    c.risk.update(raw.get("risk") or {})
    c.playbook.update(raw.get("playbook") or {})
    c.playbook["entry_window"] = False          # markets never close
    c.playbook["congress"] = False
    cap = os.getenv("CRYPTO_MAX_CAPITAL", "").strip().replace("$", "").replace(",", "")
    c.risk["max_capital"] = float(cap) if cap else raw.get("max_capital")
    c.issues = []
    if os.getenv("CRYPTO_BROKER", "").strip().lower() == "kraken":
        return _kraken_desk(c)
    if c.broker == "schwab" and c.mode != "sim":
        c.issues.append("Schwab's API has no crypto, so the crypto desk practices on simulated prices.")
        c.mode = "sim"
    if c.mode == "live" and not c.risk.get("max_capital"):
        c.issues.append("Live crypto trading needs its own cap: set CRYPTO_MAX_CAPITAL (e.g. 200). Practicing until then.")
        c.mode = "sim"
    return c


class AlpacaCryptoData:
    """Daily coin bars from Alpaca (works for paper and live accounts)."""

    def __init__(self, api_key: str, secret_key: str, lookback: int):
        from alpaca.data.historical import CryptoHistoricalDataClient
        self.client = CryptoHistoricalDataClient(api_key, secret_key)
        self.lookback = lookback

    def get_bars(self, symbols: list[str]):
        import pandas as pd
        from alpaca.data.requests import CryptoBarsRequest
        from alpaca.data.timeframe import TimeFrame
        if not symbols:
            return {}
        start = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=self.lookback + 5)
        df = self.client.get_crypto_bars(CryptoBarsRequest(symbol_or_symbols=symbols, timeframe=TimeFrame.Day, start=start)).df
        out = {}
        if df.empty:
            return out
        for sym, g in df.groupby(level="symbol"):
            out[sym] = g[["close", "high", "low", "volume"]].tail(self.lookback).reset_index(drop=True)
        return out


def tradable_pairs(api_key: str, secret_key: str, paper: bool) -> set[str] | None:
    """Coins Alpaca lets this account trade (None if it can't be checked: then all are tried)."""
    try:
        from alpaca.trading.client import TradingClient
        from alpaca.trading.enums import AssetClass
        from alpaca.trading.requests import GetAssetsRequest
        assets = TradingClient(api_key, secret_key, paper=paper).get_all_assets(GetAssetsRequest(asset_class=AssetClass.CRYPTO))
        return {a.symbol if "/" in a.symbol else a.symbol[:-3] + "/USD" for a in assets if a.tradable}
    except Exception:
        return None


def _kraken_desk(c):
    """Crypto on Kraken: real money only, so only in live mode with a crypto cap; checks the key first."""
    c.broker = "kraken"
    c.kraken_key = os.getenv("KRAKEN_API_KEY", "").strip()
    c.kraken_secret = os.getenv("KRAKEN_API_SECRET", "").strip()
    if not (c.kraken_key and c.kraken_secret):
        c.issues.append("Kraken is chosen for crypto but KRAKEN_API_KEY / KRAKEN_API_SECRET aren't set. Practicing until then.")
        c.mode = "sim"
    elif c.mode != "live":
        c.issues.append("Kraken has no practice account, so crypto practices with fake money until the bot is in live mode "
                        "(BOT_MODE=live and CONFIRM_LIVE_TRADING=yes).")
        c.mode = "sim"
    elif not c.risk.get("max_capital"):
        c.issues.append("Live crypto trading needs its own cap: set CRYPTO_MAX_CAPITAL (e.g. 200). Practicing until then.")
        c.mode = "sim"
    else:
        from .kraken import KrakenBroker, KrakenError
        try:
            KrakenBroker(c.kraken_key, c.kraken_secret, c.root / "state").check()
        except KrakenError as e:
            msg = str(e)
            why = ("the key or secret is wrong (copy them again, no spaces)" if "Invalid key" in msg or "Invalid signature" in msg
                   else "the key is missing a permission (it needs Query Funds, Query Orders & Trades, and Create & Modify Orders)"
                   if "Permission denied" in msg else msg)
            c.issues.append(f"Kraken refused the API key: {why}. Practicing until it's fixed.")
            c.mode = "sim"
        except Exception as e:
            c.issues.append(f"Couldn't reach Kraken ({type(e).__name__}). Practicing until it's back.")
            c.mode = "sim"
    return c
