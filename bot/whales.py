"""Whale watch: follow the biggest traders of Solana meme coins (Meme mode, crypto desk).

Every 15 minutes, for each Solana meme coin, the bot asks Birdeye (a Solana market-data service) for
that coin's top traders by volume over the last 24 hours, and how much each bought and sold:
    GET https://public-api.birdeye.so/defi/v2/tokens/top_traders   (headers X-API-KEY, x-chain: solana)
Bots, market makers and exchange wallets are left out where Birdeye tags them.

    buying   most of the whales' volume is buying, and most whales are net buyers  -> Meme mode may buy
    selling  most of their volume is selling                                       -> Meme mode sells early
    mixed    neither                                                               -> no new buys

Set BIRDEYE_API_KEY on Render (free at birdeye.so -> Developers). Without it, Meme mode still trades
Solana meme coins on the normal checks and the phone says whale tracking is off. If Birdeye answers with an
error (wrong key, plan doesn't include the data), the phone shows the reason and Meme mode buys nothing.

Each coin's Solana address is checked against Birdeye's name for it first; a coin whose name doesn't match is
skipped, so the bot never follows the wrong coin's whales. Orders still go through Kraken: no wallet keys here.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.parse
import urllib.request

log = logging.getLogger("bot")
API = "https://public-api.birdeye.so"

# Solana meme coins Kraken lists, with their Solana token (mint) addresses.
SOLANA_MEMES = {
    "BONK": "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263",
    "WIF": "EKpQGSJtjMFqKZ9KQanSqYXRcF8fBopzLHYxdM65zcjm",
    "POPCAT": "7GCihgDB8fe6KNjn2MYtkzZcRjQy3t9GHdC8uHYmW2hr",
    "MEW": "MEW1gQWJ3nEXg2qgERiKu7FAFj79PHvQVREQUzScPP5",
    "BOME": "ukHH6c7mMyiWCf1b9pnWe25TSpkDDt3H5pQZgZ74J82",
    "GIGA": "63LfDmNb3MQ8mw9MtZ2To9bEA2M71kZUUGq5tiJxcqj9",
    "PENGU": "2zMMhcVQEXDtdE6vsFS7S7D5oUodfJHE8vd1gnBouauv",
    "TRUMP": "6p6xgHyF7AeE6TZkSmFsko444wqoP15icUSqi2jfGiPN",
    "FARTCOIN": "9BB6NFEcjBCtnNLFko2FqVQBq8HHM13kCyYcdQbgpump",
    "PNUT": "2qEHjDLDLbuBgRYvsxhc5D6uDWAivNFZGan56P1tpump",
    "GOAT": "CzLSujWBLFsSjncfkh59rUFqvafWcY5tzedWJSuypump",
    "MOODENG": "ED5nyyWEzpPPiWimP8vYm7sD7TD3LAt3Q3gRTWHzPJBY",
    "AI16Z": "HeLp6NuQkmYB4pYWo2zYs22mESHXPQYzXbB8n4V98jwC",
    "MELANIA": "FUAfBo2jgks6gB4Z4LfZkqSZgzNucisEHqnNebaRxM1P",
    "FWOG": "A8C3xuqscfmyLrte3VmTqrAq8kgMASius9AFNANwpump",
}
# Addresses checked against Jupiter's public token list; the rest are checked against Birdeye at start-up.
CONFIRMED = {"BONK", "WIF", "POPCAT", "MEW", "BOME", "GIGA"}
SKIP_TAGS = ("bot", "mev", "arbitrage", "market maker", "market_maker", "mm", "exchange", "cex", "pool", "sniper")


def _http(url: str, headers: dict, timeout: float = 15) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "stock-bot", "accept": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _num(d: dict, *names) -> float:
    for n in names:
        v = d.get(n)
        if v is not None:
            try:
                return float(v)
            except (TypeError, ValueError):
                pass
    return 0.0


def read_traders(body: dict) -> list[dict]:
    """Top traders from Birdeye's answer, tolerant of small changes in its shape."""
    if body.get("success") is False:
        raise RuntimeError(str(body.get("message") or "Birdeye refused the request")[:160])
    data = body.get("data", body)
    items = data.get("items") if isinstance(data, dict) else data
    if not isinstance(items, list):
        raise RuntimeError("Birdeye's answer had no list of traders")
    out = []
    for t in items:
        if not isinstance(t, dict):
            continue
        tags = " ".join(map(str, t.get("tags") or [])).lower()
        out.append({"owner": str(t.get("owner") or t.get("address") or ""),
                    "buy": _num(t, "volumeBuy", "volume_buy", "buyVolume"),
                    "sell": _num(t, "volumeSell", "volume_sell", "sellVolume"),
                    "skip": any(k in tags for k in SKIP_TAGS)})
    return out


def judge(traders: list[dict], top: int = 10) -> dict:
    """buying / selling / mixed, from the top whales' buy and sell volume."""
    whales = [t for t in traders if not t["skip"] and (t["buy"] + t["sell"]) > 0][:top]
    buy, sell = sum(t["buy"] for t in whales), sum(t["sell"] for t in whales)
    if not whales or buy + sell <= 0:
        return {"state": "unknown", "buy_share": None, "buyers": 0, "whales": 0, "why": "no whale trades in the last 24 hours"}
    share = buy / (buy + sell)
    buyers = sum(1 for t in whales if t["buy"] > t["sell"])
    if share >= .55 and buyers >= max(3, len(whales) / 2):
        state = "buying"
    elif share <= .42:
        state = "selling"
    else:
        state = "mixed"
    words = {"buying": "whales are buying", "selling": "whales are selling", "mixed": "whales are split"}[state]
    return {"state": state, "buy_share": round(share, 3), "buyers": buyers, "whales": len(whales),
            "why": f"{words}: {buyers} of the top {len(whales)} bought more than they sold, {share:.0%} of their volume was buying (24h)"}


class WhaleWatch:
    REFRESH = 900

    def __init__(self, api_key: str, coins: dict[str, str] | None = None):
        self.key = api_key.strip()
        self.coins = dict(coins or SOLANA_MEMES)
        self.ok = {c: (c in CONFIRMED) for c in self.coins}   # address confirmed for this coin
        self.signals: dict[str, dict] = {}
        self.error: str | None = None
        self.checked_names = False
        self.lock = threading.Lock()
        self.thread = None

    def _get(self, path: str, params: dict) -> dict:
        return _http(f"{API}{path}?{urllib.parse.urlencode(params)}", {"X-API-KEY": self.key, "x-chain": "solana"})

    def check_names(self) -> None:
        """Confirm each unconfirmed address is the coin we think it is."""
        for coin, mint in self.coins.items():
            if self.ok.get(coin):
                continue
            try:
                d = self._get("/defi/v3/token/meta-data/single", {"address": mint}).get("data") or {}
                sym = str(d.get("symbol") or "").upper().lstrip("$")
                self.ok[coin] = sym == coin
                if not self.ok[coin]:
                    log.warning("whales: %s address belongs to %r, skipping it", coin, sym or "unknown")
            except Exception as e:
                log.warning("whales: couldn't confirm %s's address (%s); skipping it", coin, str(e)[:120])
            time.sleep(1.1)   # Birdeye's free plan: about one request a second
        self.checked_names = True

    def refresh(self) -> None:
        if not self.checked_names:
            self.check_names()
        errors = 0
        for coin, mint in self.coins.items():
            if not self.ok.get(coin):
                continue
            try:
                body = self._get("/defi/v2/tokens/top_traders", {"address": mint, "time_frame": "24h", "sort_type": "desc",
                                                                 "sort_by": "volume", "offset": 0, "limit": 10})
                sig = {**judge(read_traders(body)), "at": time.time()}
                self.error = None
            except Exception as e:
                errors += 1
                msg = str(getattr(e, "code", "") or "") + " " + str(e)
                self.error = ("Birdeye refused the key (check BIRDEYE_API_KEY)" if " 401" in msg or " 403" in msg
                              else f"Birdeye: {str(e)[:140]}")
                sig = {"state": "unknown", "why": self.error, "at": time.time()}
            with self.lock:
                self.signals[coin] = sig
            time.sleep(1.1)
        if errors:
            log.warning("whales: %d coins without data (%s)", errors, self.error)

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return

        def loop():
            while True:
                try:
                    self.refresh()
                except Exception as e:
                    log.warning("whales: %s", e)
                time.sleep(self.REFRESH)

        self.thread = threading.Thread(target=loop, daemon=True, name="whale-watch")
        self.thread.start()

    def signal(self, symbol: str) -> dict:
        coin = symbol.split("/")[0]
        if coin not in self.coins:
            return {"state": "unknown", "why": "not a Solana meme coin"}
        if not self.ok.get(coin) and self.checked_names:
            return {"state": "unknown", "why": "its Solana address couldn't be confirmed, so its whales aren't followed"}
        with self.lock:
            s = self.signals.get(coin)
        if not s:
            return {"state": "unknown", "why": "whale data is still loading"}
        if time.time() - s.get("at", 0) > 3 * self.REFRESH:
            return {"state": "unknown", "why": "whale data is out of date"}
        return s

    def snapshot(self) -> dict:
        with self.lock:
            sigs = dict(self.signals)
        return {"on": True, "error": self.error,
                "coins": [{"coin": c, "confirmed": bool(self.ok.get(c)), **{k: v for k, v in sigs.get(c, {"state": "unknown",
                          "why": "loading"}).items() if k != "at"}} for c in self.coins]}


def is_solana_meme(symbol: str) -> bool:
    return symbol.split("/")[0] in SOLANA_MEMES
