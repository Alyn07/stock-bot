"""Kraken, the crypto exchange, for the crypto desk.

Set in Render -> Environment:
    CRYPTO_BROKER=kraken
    KRAKEN_API_KEY=...        (create it at kraken.com -> Settings -> API)
    KRAKEN_API_SECRET=...
The key needs only: Query Funds, Query Open Orders & Trades, Query Closed Orders & Trades,
Create & Modify Orders. Never give it Withdraw Funds.

Kraken has no practice account, so the crypto desk trades on Kraken only in live mode
(BOT_MODE=live, CONFIRM_LIVE_TRADING=yes and CRYPTO_MAX_CAPITAL); otherwise it practices.

Prices come from Kraken's public API (no key needed), so the bot sees the prices it trades at.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import math
import threading
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from .broker import Position

log = logging.getLogger("bot")
API = "https://api.kraken.com"
ALIAS = {"XBT": "BTC", "XDG": "DOGE"}            # Kraken's names -> everyone else's
STABLE = {"USDC", "USDT", "DAI", "PYUSD", "USDG", "TUSD", "EUR", "GBP", "CAD", "AUD", "CHF", "JPY"}
CASH = ("ZUSD", "USD")
BOT_REF = 7_070_707   # every order the bot places carries this tag, so it can find its own coins again


class KrakenError(RuntimeError):
    pass


def _http(url: str, data: bytes | None = None, headers: dict | None = None, timeout: float = 15) -> dict:
    """One request to Kraken (kept separate so tests can stand in for Kraken)."""
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "stock-bot", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode())


def _result(body: dict):
    err = body.get("error") or []
    if err:
        raise KrakenError(", ".join(map(str, err)))
    return body.get("result", {})


def public(path: str, params: dict | None = None, tries: int = 3):
    q = ("?" + urllib.parse.urlencode(params)) if params else ""
    for k in range(tries):
        try:
            return _result(_http(f"{API}/0/public/{path}{q}"))
        except KrakenError:
            raise
        except Exception:
            if k == tries - 1:
                raise
            time.sleep(1.5 * (k + 1))


def sign(path: str, data: dict, secret: str) -> str:
    """Kraken's API-Sign: HMAC-SHA512 of (path + SHA256(nonce + body)), keyed with the decoded secret."""
    body = urllib.parse.urlencode(data)
    digest = hashlib.sha256((str(data["nonce"]) + body).encode()).digest()
    mac = hmac.new(base64.b64decode(secret), path.encode() + digest, hashlib.sha512)
    return base64.b64encode(mac.digest()).decode()


# ---- which coins Kraken trades against US dollars ------------------------------------------
_pairs: dict = {"at": 0.0, "by_sym": {}, "by_base": {}}
_pairs_lock = threading.Lock()


def pairs(max_age: float = 6 * 3600) -> dict:
    """{"BTC/USD": {"key": "XXBTZUSD", "alt": "XBTUSD", "base": "XXBT", "lot": 8, "ordermin": 0.00005, ...}}"""
    with _pairs_lock:
        if _pairs["by_sym"] and time.time() - _pairs["at"] < max_age:
            return _pairs["by_sym"]
        res = public("AssetPairs")
        by_sym, by_base = {}, {}
        for key, v in res.items():
            if v.get("quote") not in CASH or not v.get("wsname") or key.endswith(".d"):
                continue
            base = v["wsname"].split("/")[0]
            sym = ALIAS.get(base, base) + "/USD"
            info = {"key": key, "alt": v.get("altname", key), "base": v.get("base", base), "lot": int(v.get("lot_decimals", 8)),
                    "ordermin": float(v.get("ordermin") or 0), "costmin": float(v.get("costmin") or 0),
                    "online": v.get("status", "online") == "online"}
            by_sym[sym] = info
            by_base[info["base"]] = sym
            by_base[base] = sym
        _pairs.update(at=time.time(), by_sym=by_sym, by_base=by_base)
        return by_sym


def symbol_for_asset(asset: str) -> str | None:
    pairs()
    return _pairs["by_base"].get(asset)


def tradable_pairs() -> set[str] | None:
    try:
        return {s for s, p in pairs().items() if p["online"]}
    except Exception as e:
        log.warning("couldn't read Kraken's coin list: %s", e)
        return None


def tickers(symbols: list[str]) -> dict[str, dict]:
    """Last price, today's open, high and low for many coins in one request."""
    ps = pairs()
    want = {ps[s]["key"]: s for s in symbols if s in ps}
    if not want:
        return {}
    res = public("Ticker", {"pair": ",".join(ps[s]["alt"] for s in symbols if s in ps)})
    alt_to_sym = {ps[s]["alt"]: s for s in symbols if s in ps}
    out = {}
    for k, t in res.items():
        s = want.get(k) or alt_to_sym.get(k)
        if s:
            out[s] = {"last": float(t["c"][0]), "open": float(t["o"]), "high": float(t["h"][0]), "low": float(t["l"][0])}
    return out


def movers(min_volume_usd: float = 25_000) -> list[dict]:
    """Every coin Kraken trades against US dollars, biggest gain today first (one request for the whole market).
    Leaves out stablecoins and coins with under min_volume_usd traded in 24 hours."""
    ps = pairs()
    by_key = {p["key"]: s for s, p in ps.items()} | {p["alt"]: s for s, p in ps.items()}
    out = []
    for k, t in public("Ticker").items():
        sym = by_key.get(k)
        if not sym or not ps[sym]["online"] or sym.split("/")[0] in STABLE:
            continue
        try:
            last, open_, vol, vwap = float(t["c"][0]), float(t["o"]), float(t["v"][1]), float(t["p"][1])
        except (KeyError, ValueError, IndexError, TypeError):
            continue
        if last <= 0 or open_ <= 0 or vol * vwap < min_volume_usd:
            continue
        out.append({"symbol": sym, "change_pct": round((last / open_ - 1) * 100, 2), "volume_usd": round(vol * vwap), "price": last})
    return sorted(out, key=lambda m: -m["change_pct"])


# ---- price bars for the scanner bots ----------------------------------------------------------
class KrakenData:
    """Daily coin bars from Kraken. Full history is re-read every 15 minutes (Kraken asks for about one
    public request a second); in between, one ticker request a scan keeps today's bar current."""
    REFRESH = 900

    def __init__(self, lookback: int):
        self.lookback = lookback
        self.cache: dict[str, tuple[float, object]] = {}

    def _ohlc(self, sym: str):
        import pandas as pd
        p = pairs()[sym]
        res = public("OHLC", {"pair": p["alt"], "interval": 1440})
        rows = next(v for k, v in res.items() if k != "last")
        df = pd.DataFrame(rows, columns=["time", "open", "high", "low", "close", "vwap", "volume", "count"])
        return df[["close", "high", "low", "volume"]].astype(float).tail(self.lookback).reset_index(drop=True)

    def get_bars(self, symbols: list[str]):
        ps = pairs()
        syms = [s for s in symbols if s in ps]
        now = time.time()
        for s in syms:
            hit = self.cache.get(s)
            if hit and now - hit[0] < self.REFRESH:
                continue
            try:
                self.cache[s] = (time.time(), self._ohlc(s))
            except Exception as e:
                log.warning("Kraken bars for %s: %s", s, e)
            time.sleep(1.05)
        try:
            live = tickers(syms)
        except Exception:
            live = {}
        out = {}
        for s in syms:
            if s not in self.cache:
                continue
            df = self.cache[s][1].copy()
            t = live.get(s)
            if t is not None and len(df):   # today's candle, up to this second
                i = df.index[-1]
                df.loc[i, "close"] = t["last"]
                df.loc[i, "high"] = max(df.loc[i, "high"], t["high"])
                df.loc[i, "low"] = min(df.loc[i, "low"], t["low"])
            out[s] = df
        return out


# ---- your Kraken account -----------------------------------------------------------------------
class KrakenBroker:
    """Real orders on Kraken. Balances are cached for 10 seconds (the account total for a minute)
    so the phone page and the bots stay far below Kraken's request limits.

    The bot only manages coins it bought itself: it records each buy (amount and average price) in
    state/kraken_bot_coins.json. Coins you already had on Kraken are never sold and don't count as
    the bot's. The bot's account value is your US dollars plus the coins it bought."""

    def __init__(self, api_key: str, api_secret: str, state_dir: Path):
        self.key, self.secret = api_key.strip(), api_secret.strip()
        self.state = Path(state_dir)
        self._cache: dict[str, tuple[float, object]] = {}
        self._lock = threading.RLock()
        self._nonce = 0
        self.coins_path = self.state / "kraken_bot_coins.json"
        self.day_path = self.state / "kraken_day.json"
        self.coins: dict[str, dict] = self._load(self.coins_path)   # {"BTC/USD": {"qty": .01, "entry": 90000}}
        self._rebuilt = self.coins_path.exists()   # no file (e.g. Render restarted without a disk): rebuild from Kraken

    # -- plumbing
    @staticmethod
    def _load(p: Path) -> dict:
        try:
            return json.loads(p.read_text())
        except Exception:
            return {}

    def _save(self, p: Path, data: dict) -> None:
        try:
            self.state.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(data))
        except Exception as e:
            log.warning("Kraken: couldn't save %s: %s", p.name, e)

    def private(self, method: str, data: dict | None = None, retry: bool = True):
        path = f"/0/private/{method}"
        for k in range(3 if retry else 1):
            with self._lock:
                self._nonce = max(self._nonce + 1, int(time.time() * 1000))
                body = {"nonce": self._nonce, **(data or {})}
            headers = {"API-Key": self.key, "API-Sign": sign(path, body, self.secret),
                       "Content-Type": "application/x-www-form-urlencoded; charset=utf-8"}
            try:
                return _result(_http(API + path, urllib.parse.urlencode(body).encode(), headers))
            except KrakenError:
                raise
            except Exception:
                if not retry or k == 2:
                    raise
                time.sleep(1.5 * (k + 1))

    def _cached(self, key: str, ttl: float, fetch):
        with self._lock:
            hit = self._cache.get(key)
            if hit and time.time() - hit[0] < ttl:
                return hit[1]
        val = fetch()
        with self._lock:
            self._cache[key] = (time.time(), val)
        return val

    def _forget(self) -> None:
        with self._lock:
            for k in ("balance", "tradebalance", "tickers"):
                self._cache.pop(k, None)

    # -- account
    def balance(self) -> dict:
        return self._cached("balance", 10, lambda: {k: float(v) for k, v in self.private("Balance").items()})

    def account_total(self) -> float:
        """Everything in your Kraken account, in dollars (your own coins included)."""
        tb = self._cached("tradebalance", 60, lambda: self.private("TradeBalance", {"asset": "ZUSD"}))
        return float(tb.get("eb", 0))

    def equity(self) -> float:
        """The bot's money: your dollars plus the coins the bot bought."""
        return self.cash_available() + sum(p.market_value for p in self.get_positions().values())

    def last_equity(self) -> float:
        """Account value at the start of today (UTC). Kraken doesn't keep it, so the bot does."""
        today = datetime.now(timezone.utc).date().isoformat()
        d = self._load(self.day_path)
        if d.get("day") != today:
            d = {"day": today, "equity": self.equity()}
            self._save(self.day_path, d)
        return float(d["equity"])

    def cash_available(self) -> float:
        b = self.balance()
        return max(0.0, sum(b.get(k, 0.0) for k in CASH))

    def day_trades_left(self) -> int | None:
        return None

    def market_is_open(self) -> bool:
        return True

    def update_price(self, symbol: str, price: float) -> None:
        pass

    def _holdings(self) -> dict[str, float]:
        out: dict[str, float] = {}
        for asset, amt in self.balance().items():
            if amt <= 0 or "." in asset or asset in CASH:
                continue
            sym = symbol_for_asset(asset)
            if not sym or sym.split("/")[0] in STABLE:
                continue
            out[sym] = out.get(sym, 0.0) + amt
        return out

    def rebuild_from_kraken(self) -> None:
        """Work out the bot's coins from its tagged orders on Kraken (oldest first: buys add, sells take away)."""
        orders, ofs = [], 0
        for _ in range(20):
            res = self.private("ClosedOrders", {"userref": BOT_REF, "ofs": ofs})
            page = list(res.get("closed", {}).values())
            orders += page
            ofs += len(page)
            if not page or ofs >= int(res.get("count", 0)):
                break
        by_key = {p["key"]: s for s, p in pairs().items()} | {p["alt"]: s for s, p in pairs().items()}
        coins: dict[str, dict] = {}
        for o in sorted(orders, key=lambda o: float(o.get("closetm") or o.get("opentm") or 0)):
            d, vol, px = o.get("descr", {}), float(o.get("vol_exec") or 0), float(o.get("price") or 0)
            sym = by_key.get(d.get("pair", ""))
            if not sym or vol <= 0:
                continue
            c = coins.get(sym, {"qty": 0.0, "entry": px})
            if d.get("type") == "buy":
                coins[sym] = {"qty": c["qty"] + vol, "entry": (c["entry"] * c["qty"] + px * vol) / (c["qty"] + vol)}
            else:
                left = c["qty"] - vol
                if left > 1e-9:
                    coins[sym] = {**c, "qty": left}
                else:
                    coins.pop(sym, None)
        self.coins = coins
        self._save(self.coins_path, coins)
        log.info("Kraken: found %d coins the bot bought, from its tagged orders", len(coins))

    def get_positions(self) -> dict[str, Position]:
        def fetch():
            if not self._rebuilt:
                self._rebuilt = True
                try:
                    self.rebuild_from_kraken()
                except Exception as e:
                    log.warning("Kraken: couldn't rebuild the bot's coins: %s", e)
            if not self.coins:
                return {}
            held = self._holdings()
            live = tickers(list(self.coins))
            out = {}
            for sym, c in self.coins.items():
                qty = min(float(c["qty"]), held.get(sym, 0.0))   # sold some by hand? the bot only counts what's left
                t = live.get(sym)
                if qty <= 0 or not t:
                    continue
                out[sym] = Position(sym, qty, float(c["entry"]), t["last"], (t["last"] - t["open"]) * qty)
            return out
        return dict(self._cached("positions", 5, fetch))

    # -- orders
    def tradable_qty(self, symbol: str, qty: float) -> float:
        p = pairs().get(symbol)
        if not p or not p["online"]:
            return 0.0
        q = math.floor(qty * 10 ** p["lot"]) / 10 ** p["lot"]
        return q if q >= p["ordermin"] else 0.0

    def market_order(self, symbol: str, qty: float, side: str, price: float) -> str:
        p = pairs().get(symbol)
        if not p:
            raise KrakenError(f"Kraken doesn't trade {symbol}")
        mine = float(self.coins.get(symbol, {}).get("qty", 0.0))
        held = min(mine, self._holdings().get(symbol, 0.0))
        if side == "sell":
            if held <= 0:
                raise KrakenError(f"The bot doesn't hold any {symbol} it bought")
            qty = held if qty >= held * 0.999 else min(qty, held)   # selling all of the bot's coins: leave no dust
        vol = math.floor(qty * 10 ** p["lot"]) / 10 ** p["lot"]
        if vol < p["ordermin"]:
            raise KrakenError(f"{symbol}: {vol} is under Kraken's minimum order ({p['ordermin']})")
        try:   # never retried: a retry could place the order twice
            res = self.private("AddOrder", {"ordertype": "market", "type": side, "volume": f"{vol:.{p['lot']}f}", "pair": p["alt"], "userref": BOT_REF}, retry=False)
        finally:
            self._forget()
            self._cache.pop("positions", None)
        txid = (res.get("txid") or [""])[0]
        fill = self._fill_price(txid) or price
        c = self.coins.get(symbol, {"qty": 0.0, "entry": fill})
        if side == "buy":
            q0 = float(c["qty"])
            self.coins[symbol] = {"qty": q0 + vol, "entry": (float(c["entry"]) * q0 + fill * vol) / (q0 + vol)}
        else:
            left = float(c["qty"]) - vol
            if left <= 10 ** -p["lot"]:
                self.coins.pop(symbol, None)
            else:
                self.coins[symbol] = {**c, "qty": left}
        self._save(self.coins_path, self.coins)
        return txid

    def _fill_price(self, txid: str) -> float | None:
        if not txid:
            return None
        for _ in range(3):
            try:
                o = self.private("QueryOrders", {"txid": txid}).get(txid, {})
                if o.get("status") == "closed" and float(o.get("price") or 0):
                    return float(o["price"])
            except Exception:
                return None
            time.sleep(.7)
        return None

    def info(self) -> dict:
        """For the phone's Broker tab."""
        return {"broker": "Kraken", "account": f"Kraken · ${self.account_total():,.0f} in the whole account", "status": "ACTIVE",
                "equity": round(self.equity(), 2),
                "cash": round(self.cash_available(), 2), "cash_available": round(self.cash_available(), 2),
                "market_open": True, "day_trades_left": None, "pattern_day_trader": False, "margin": False}

    def check(self) -> None:
        """Raises with a plain reason if the key doesn't work (wrong key, missing permission)."""
        self.private("Balance", retry=False)
        self.private("TradeBalance", {"asset": "ZUSD"}, retry=False)
