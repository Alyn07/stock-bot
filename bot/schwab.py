"""Charles Schwab: trading and market data through Schwab's official Trader API (individual developer access).

Setup (once):
  1. developer.schwab.com: register, choose the Individual developer role, request "Trader API - Individual",
     create an app whose callback URL is  https://<your-bot>.onrender.com/schwab/callback  and wait until it is Ready.
  2. On Render -> Environment: BROKER=schwab, SCHWAB_APP_KEY, SCHWAB_APP_SECRET, SCHWAB_CALLBACK_URL (that same URL).
     Schwab has no practice account, so trading through it is real money: BOT_MODE=live, MAX_CAPITAL and
     CONFIRM_LIVE_TRADING=yes are required as with Alpaca live.
  3. On your phone: Broker tab -> Connect Schwab, log in at Schwab and allow access.

Schwab's sign-in lasts 7 days (their rule), so the phone asks you to reconnect once a week. The sign-in is kept
in the bot's working folder: after Render restarts or redeploys the bot, connect again (or add a Render disk).
Schwab trades whole shares only (no fractions) through the API.

Endpoints follow Schwab's Trader API as used by the open-source Schwabdev library (MIT).
"""
from __future__ import annotations

import base64
import json
import logging
import math
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from .broker import Position

log = logging.getLogger("bot")
API = "https://api.schwabapi.com"
ACCESS_TTL = 25 * 60          # Schwab access tokens last 30 minutes; refresh a little early
REFRESH_TTL = 7 * 24 * 3600   # the sign-in itself lasts 7 days


class SchwabError(RuntimeError):
    pass


def _http(method: str, url: str, headers: dict, body: bytes | None = None, timeout: float = 30):
    """One HTTP call. Returns (status, headers, parsed JSON or None)."""
    req = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, dict(r.headers), (json.loads(raw) if raw.strip() else None)
    except urllib.error.HTTPError as e:
        raw = e.read()
        try:
            data = json.loads(raw)
        except Exception:
            data = {"message": raw[:300].decode("utf-8", "replace")}
        return e.code, dict(e.headers or {}), data


class SchwabTokens:
    """The Schwab sign-in, kept in a small file every bot process can read."""

    def __init__(self, path: Path, app_key: str | None = None, app_secret: str | None = None, callback: str | None = None):
        self.path = Path(path)
        self.key = app_key if app_key is not None else os.getenv("SCHWAB_APP_KEY", "").strip()
        self.secret = app_secret if app_secret is not None else os.getenv("SCHWAB_APP_SECRET", "").strip()
        self.callback = callback if callback is not None else os.getenv("SCHWAB_CALLBACK_URL", "").strip()
        self.lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.key and self.secret and self.callback)

    def authorize_url(self) -> str:
        q = urllib.parse.urlencode({"client_id": self.key, "redirect_uri": self.callback})
        return f"{API}/v1/oauth/authorize?{q}"

    def _load(self) -> dict:
        try:
            return json.loads(self.path.read_text())
        except Exception:
            return {}

    def _save(self, t: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(t))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)   # atomic: other processes never see half a file

    def _token_call(self, data: dict) -> dict:
        auth = base64.b64encode(f"{self.key}:{self.secret}".encode()).decode()
        code, _, body = _http("POST", f"{API}/v1/oauth/token",
                              {"Authorization": f"Basic {auth}", "Content-Type": "application/x-www-form-urlencoded"},
                              urllib.parse.urlencode(data).encode())
        if code != 200 or not body or "access_token" not in body:
            raise SchwabError(f"Schwab sign-in failed ({code}): {(body or {}).get('error_description') or (body or {}).get('message') or body}")
        return body

    def exchange(self, code: str) -> None:
        """After you log in at Schwab: trade the one-time code for the sign-in."""
        b = self._token_call({"grant_type": "authorization_code", "code": code, "redirect_uri": self.callback})
        now = time.time()
        self._save({"access_token": b["access_token"], "refresh_token": b["refresh_token"],
                    "access_at": now, "refresh_at": now})

    def status(self) -> dict:
        t = self._load()
        if not t.get("refresh_token"):
            return {"connected": False, "days_left": 0}
        left = REFRESH_TTL - (time.time() - t.get("refresh_at", 0))
        return {"connected": left > 0, "days_left": round(max(0, left) / 86400, 1)}

    def access_token(self) -> str:
        with self.lock:
            t = self._load()
            if not t.get("refresh_token"):
                raise SchwabError("Schwab isn't connected yet: tap Connect Schwab in the Broker tab.")
            if time.time() - t.get("refresh_at", 0) > REFRESH_TTL:
                raise SchwabError("Your weekly Schwab sign-in ran out: tap Connect Schwab in the Broker tab.")
            if time.time() - t.get("access_at", 0) > ACCESS_TTL:
                b = self._token_call({"grant_type": "refresh_token", "refresh_token": t["refresh_token"]})
                t.update(access_token=b["access_token"], access_at=time.time())
                if b.get("refresh_token") and b["refresh_token"] != t["refresh_token"]:
                    t.update(refresh_token=b["refresh_token"], refresh_at=time.time())
                self._save(t)
            return t["access_token"]


class SchwabAPI:
    def __init__(self, tokens: SchwabTokens):
        self.tokens = tokens

    def call(self, method: str, path: str, params: dict | None = None, body: dict | None = None):
        url = API + path + ("?" + urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None}) if params else "")
        for attempt in range(3):
            h = {"Authorization": f"Bearer {self.tokens.access_token()}", "Accept": "application/json"}
            data = None
            if body is not None:
                h["Content-Type"] = "application/json"
                data = json.dumps(body).encode()
            code, headers, out = _http(method, url, h, data)
            if code == 429 or code >= 500:          # busy: back off and retry
                time.sleep(1.5 * (attempt + 1))
                continue
            if code == 401 and attempt == 0:        # access token just expired: refresh and retry once
                t = self.tokens._load(); t["access_at"] = 0; self.tokens._save(t)
                continue
            if code >= 400:
                msg = (out or {}).get("message") or (out or {}).get("errors") or out
                raise SchwabError(f"Schwab {method} {path} failed ({code}): {str(msg)[:200]}")
            return code, headers, out
        raise SchwabError(f"Schwab {method} {path}: still busy after retries")


class SchwabBroker:
    """Same interface as AlpacaBroker, so the trading bot doesn't care which one it talks to."""

    name = "Schwab"

    def __init__(self, tokens: SchwabTokens, account: str | None = None):
        self.api = SchwabAPI(tokens)
        self.tokens = tokens
        self._cache: dict[str, tuple[float, object]] = {}
        self._lock = threading.RLock()
        self.paper = False   # Schwab has no practice accounts
        nums = self.api.call("GET", "/trader/v1/accounts/accountNumbers")[2] or []
        if not nums:
            raise SchwabError("No Schwab accounts are linked to this sign-in.")
        want = (account or os.getenv("SCHWAB_ACCOUNT", "")).strip()
        pick = next((a for a in nums if want and a["accountNumber"].endswith(want)), nums[0])
        self.hash, self.number = pick["hashValue"], pick["accountNumber"]

    def _cached(self, key: str, ttl: float, fetch):
        with self._lock:
            hit = self._cache.get(key)
            if hit and time.time() - hit[0] < ttl:
                return hit[1]
            val = fetch()
            self._cache[key] = (time.time(), val)
            return val

    def _forget(self) -> None:
        with self._lock:
            self._cache.pop("acct", None)

    def _acct(self) -> dict:
        return self._cached("acct", 3, lambda: self.api.call("GET", f"/trader/v1/accounts/{self.hash}", {"fields": "positions"})[2]["securitiesAccount"])

    # --- account
    def equity(self) -> float:
        return float(self._acct()["currentBalances"].get("liquidationValue", 0))

    def last_equity(self) -> float:
        a = self._acct()
        return float((a.get("initialBalances") or {}).get("liquidationValue") or a["currentBalances"].get("liquidationValue", 0))

    def cash_available(self) -> float:
        """Money the bot may spend without borrowing: never uses margin."""
        cb = self._acct()["currentBalances"]
        vals = [float(cb[k]) for k in ("cashAvailableForTrading", "availableFundsNonMarginableTrade", "cashBalance") if cb.get(k) is not None]
        return max(0.0, min(vals)) if vals else 0.0

    def market_is_open(self) -> bool:
        def fetch():
            d = self.api.call("GET", "/marketdata/v1/markets", {"markets": "equity"})[2] or {}
            eq = (d.get("equity") or {})
            info = eq.get("EQ") or next(iter(eq.values()), {})
            reg = ((info.get("sessionHours") or {}).get("regularMarket") or [])
            now = datetime.now(timezone.utc)
            return bool(info.get("isOpen")) and any(datetime.fromisoformat(s["start"]) <= now <= datetime.fromisoformat(s["end"]) for s in reg)
        return self._cached("clock", 60, fetch)

    def day_trades_left(self) -> int | None:
        a = self._acct()
        if a.get("isDayTrader") or a.get("type") != "MARGIN" or self.equity() >= 25_000:
            return None
        return max(0, 3 - int(a.get("roundTrips") or 0))

    def get_positions(self) -> dict[str, Position]:
        out = {}
        for p in self._acct().get("positions", []) or []:
            ins = p.get("instrument") or {}
            q = float(p.get("longQuantity") or 0)
            if ins.get("assetType") != "EQUITY" and ins.get("assetType") != "COLLECTIVE_INVESTMENT" or q <= 0:
                continue
            out[ins["symbol"]] = Position(ins["symbol"], q, float(p.get("averageLongPrice") or p.get("averagePrice") or 0),
                                          float(p.get("marketValue") or 0) / q)
        return out

    def update_price(self, symbol: str, price: float) -> None:
        pass   # Schwab tracks prices itself

    def tradable_qty(self, symbol: str, qty: float) -> float:
        return float(math.floor(qty))   # whole shares only through Schwab's API

    def market_order(self, symbol: str, qty: float, side: str, price: float) -> str:
        q = int(math.floor(qty))
        if q <= 0:
            raise SchwabError("Schwab trades whole shares only; this order rounds to 0 shares.")
        order = {"orderType": "MARKET", "session": "NORMAL", "duration": "DAY", "orderStrategyType": "SINGLE",
                 "orderLegCollection": [{"instruction": "BUY" if side == "buy" else "SELL", "quantity": q,
                                         "instrument": {"symbol": symbol, "assetType": "EQUITY"}}]}
        try:
            _, headers, _ = self.api.call("POST", f"/trader/v1/accounts/{self.hash}/orders", body=order)
        finally:
            self._forget()
        loc = headers.get("Location") or headers.get("location") or ""
        return loc.rsplit("/", 1)[-1] or "schwab-order"

    def info(self) -> dict:
        """For the phone's Broker tab."""
        a = self._acct()
        cb = a["currentBalances"]
        st = self.tokens.status()
        return {"account": "••••" + self.number[-4:], "status": "ACTIVE" if not a.get("isClosingOnlyRestricted") else "CLOSING ONLY",
                "equity": float(cb.get("liquidationValue", 0)), "cash": float(cb.get("cashBalance", 0)),
                "buying_power": float(cb.get("buyingPower", cb.get("cashAvailableForTrading", 0)) or 0),
                "cash_available": self.cash_available(), "pattern_day_trader": bool(a.get("isDayTrader")),
                "day_trades_left": self.day_trades_left(), "margin": a.get("type") == "MARGIN",
                "market_open": self.market_is_open(), "schwab_days_left": st["days_left"]}


class SchwabData:
    """Daily bars from Schwab: each stock's year of daily history is loaded once a day (slowly, to stay well
    inside Schwab's rate limits), and today's bar is kept current from one batched quote request per scan."""

    def __init__(self, tokens: SchwabTokens, lookback: int, per_minute: int = 9):
        self.api = SchwabAPI(tokens)
        self.lookback = lookback
        self.hist: dict[str, tuple[str, list[dict]]] = {}   # symbol -> (day loaded, candles)
        self.gap = 60.0 / per_minute
        self.next_call = 0.0

    def _history(self, sym: str) -> list[dict]:
        d = self.api.call("GET", "/marketdata/v1/pricehistory",
                          {"symbol": sym, "periodType": "year", "period": 1, "frequencyType": "daily", "frequency": 1})[2] or {}
        return [c for c in d.get("candles", []) if c.get("close")]

    def get_bars(self, symbols: list[str]):
        import pandas as pd
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        for sym in symbols:   # load history a few stocks per scan; the rest wait for later scans
            if self.hist.get(sym, ("",))[0] == today or time.time() < self.next_call:
                continue
            try:
                self.hist[sym] = (today, self._history(sym))
            except SchwabError as e:
                log.warning("Schwab history for %s: %s", sym, e)
            self.next_call = time.time() + self.gap
        have = [s for s in symbols if s in self.hist and self.hist[s][1]]
        quotes: dict = {}
        for i in range(0, len(have), 150):
            try:
                quotes.update(self.api.call("GET", "/marketdata/v1/quotes", {"symbols": ",".join(have[i:i + 150]), "fields": "quote"})[2] or {})
            except SchwabError as e:
                log.warning("Schwab quotes: %s", e)
        out = {}
        for sym in have:
            rows = [{"close": c["close"], "high": c["high"], "low": c["low"], "volume": c.get("volume", 0),
                     "day": datetime.fromtimestamp(c["datetime"] / 1000, timezone.utc).strftime("%Y-%m-%d")} for c in self.hist[sym][1]]
            q = (quotes.get(sym) or {}).get("quote") or {}
            if q.get("lastPrice"):
                bar = {"close": q["lastPrice"], "high": q.get("highPrice") or q["lastPrice"], "low": q.get("lowPrice") or q["lastPrice"],
                       "volume": q.get("totalVolume") or 0, "day": today}
                if rows and rows[-1]["day"] == today:
                    rows[-1] = bar
                else:
                    rows.append(bar)
            df = pd.DataFrame(rows[-self.lookback:])
            out[sym] = df[["close", "high", "low", "volume"]].reset_index(drop=True)
        return out
