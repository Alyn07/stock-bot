"""Charles Schwab for Options City: 1-minute bars, option chains, quotes and option orders.

Reuses the bot's Schwab sign-in (bot/schwab.py): the same app key, secret and callback, and the same
7-day sign-in rule. Endpoints follow Schwab's Trader API (individual developer access).

Schwab has no paper account. So:
  * PAPER mode: real Schwab quotes, fills simulated here (pay the ask, sell at the bid), no orders sent.
  * LIVE mode: real orders on your Schwab account.
Schwab also has no history of option prices, so replays price options with Black-Scholes.
"""
from __future__ import annotations

import logging
import time as _time
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from bot.schwab import SchwabAPI, SchwabError, SchwabTokens

from .market import MINUTES, NY, Session, align
from .options import Contract

log = logging.getLogger("city.schwab")


def tokens(state_dir: Path) -> SchwabTokens:
    return SchwabTokens(Path(state_dir) / "schwab_tokens.json")


def schwab_symbol(c: Contract) -> str:
    """Schwab writes option symbols with the root padded to 6 characters: 'QQQ   260914C00716000'."""
    return f"{c.underlying:<6}{c.expiry:%y%m%d}{c.right}{int(round(c.strike * 1000)):08d}"


class SchwabMarket:
    """Market data: minute bars, market hours, option chains and quotes."""

    def __init__(self, api: SchwabAPI):
        self.api = api
        self._hours: tuple[float, dict] | None = None

    # -- bars -------------------------------------------------------------------------------------
    def minute_bars(self, symbol: str, start: datetime, end: datetime) -> list[dict]:
        """Regular and extended 1-minute candles between two times, as rows with aware NY datetimes."""
        rows: list[dict] = []
        s = start
        while s < end:                                     # 10 days per request keeps each answer small
            e = min(end, s + timedelta(days=10))
            d = self.api.call("GET", "/marketdata/v1/pricehistory", {
                "symbol": symbol, "frequencyType": "minute", "frequency": 1,
                "startDate": int(s.timestamp() * 1000), "endDate": int(e.timestamp() * 1000),
                "needExtendedHoursData": "false"})[2] or {}
            for c in d.get("candles", []):
                rows.append({"t": datetime.fromtimestamp(c["datetime"] / 1000, timezone.utc).astimezone(NY),
                             "o": float(c["open"]), "h": float(c["high"]), "l": float(c["low"]),
                             "c": float(c["close"]), "v": float(c.get("volume") or 0)})
            s = e
        rows.sort(key=lambda r: r["t"])
        return rows

    def sessions(self, n_days: int, symbols: list[str]) -> list[Session]:
        """The last n_days complete trading days (plus one warm-up day before them)."""
        now = datetime.now(NY)
        start = now - timedelta(days=int(n_days * 1.6) + 6)
        by_sym = {s: self.minute_bars(s, start, now) for s in symbols}
        days = sorted({r["t"].date() for r in by_sym[symbols[0]] if time(9, 30) <= r["t"].time() < time(16, 0)})
        if days and days[-1] == now.date() and now.time() < time(16, 5):
            days = days[:-1]                               # today isn't finished yet
        out = []
        for d in days:
            aligned = {s: align(d, [r for r in by_sym[s] if r["t"].date() == d]) for s in symbols}
            if all(aligned.values()):
                out.append(Session(d, aligned))
        return out[-(n_days + 1):]

    def today(self, symbols: list[str], days_back: int = 5) -> dict[str, list[dict]]:
        now = datetime.now(NY)
        start = datetime.combine(now.date() - timedelta(days=days_back), time(9, 30), NY)
        return {s: self.minute_bars(s, start, now) for s in symbols}

    # -- market hours ---------------------------------------------------------------------------
    def market_status(self) -> tuple[bool, str]:
        """(open now?, a short note). Cached for a minute."""
        if self._hours and _time.time() - self._hours[0] < 60:
            info = self._hours[1]
        else:
            d = self.api.call("GET", "/marketdata/v1/markets", {"markets": "option"})[2] or {}
            opt = d.get("option") or {}
            info = opt.get("EQO") or next(iter(opt.values()), {})
            self._hours = (_time.time(), info)
        sessions = (info.get("sessionHours") or {}).get("regularMarket") or []
        now = datetime.now(timezone.utc)
        for s in sessions:
            start, end = datetime.fromisoformat(s["start"]), datetime.fromisoformat(s["end"])
            if start <= now <= end:
                return bool(info.get("isOpen", True)), "open"
            if now < start:
                return False, f"market closed · opens {start.astimezone(NY):%-I:%M %p} ET"
        return False, "market closed"

    # -- options --------------------------------------------------------------------------------
    def find_contract(self, c: Contract) -> dict | None:
        """The listed contract nearest the wanted strike, on the wanted expiry or the next one listed.
        Returns Schwab's chain entry (symbol, bid, ask, strikePrice, expirationDate, ...)."""
        d = self.api.call("GET", "/marketdata/v1/chains", {
            "symbol": c.underlying, "contractType": "CALL" if c.right == "C" else "PUT", "strikeCount": 12,
            "fromDate": c.expiry.isoformat(), "toDate": (c.expiry + timedelta(days=7)).isoformat(),
            "includeUnderlyingQuote": "false"})[2] or {}
        exp_map = d.get("callExpDateMap" if c.right == "C" else "putExpDateMap") or {}
        best = None
        for exp_key in sorted(exp_map):                       # "2026-09-14:0"; earliest expiry first
            for strike, entries in exp_map[exp_key].items():
                for e in entries:
                    if e.get("nonStandard"):
                        continue
                    gap = abs(float(strike) - c.strike)
                    if best is None or gap < best[0]:
                        best = (gap, e)
            if best:
                break
        return best[1] if best else None

    def quote(self, symbol: str) -> tuple[float, float] | None:
        """(bid, ask) or None when there's no two-sided market."""
        d = self.api.call("GET", "/marketdata/v1/quotes", {"symbols": symbol, "fields": "quote"})[2] or {}
        q = (d.get(symbol) or {}).get("quote") or {}
        bid, ask = float(q.get("bidPrice") or 0), float(q.get("askPrice") or 0)
        return (bid, ask) if bid > 0 and ask > 0 and ask >= bid else None


class SchwabAccount:
    """Your Schwab account: the one the bot trades in (SCHWAB_ACCOUNT picks one by its last digits)."""

    def __init__(self, api: SchwabAPI, account: str = ""):
        self.api = api
        nums = api.call("GET", "/trader/v1/accounts/accountNumbers")[2] or []
        if not nums:
            raise SchwabError("No Schwab accounts are linked to this sign-in.")
        pick = next((a for a in nums if account and a["accountNumber"].endswith(account)), nums[0])
        self.hash, self.number = pick["hashValue"], pick["accountNumber"]

    def option_positions(self) -> dict[str, int]:
        a = self.api.call("GET", f"/trader/v1/accounts/{self.hash}", {"fields": "positions"})[2]["securitiesAccount"]
        out = {}
        for p in a.get("positions") or []:
            ins = p.get("instrument") or {}
            if ins.get("assetType") == "OPTION" and float(p.get("longQuantity") or 0) > 0:
                out[ins["symbol"]] = int(float(p["longQuantity"]))
        return out

    def place(self, symbol: str, qty: int, instruction: str, limit: float | None = None) -> str:
        order = {"session": "NORMAL", "duration": "DAY", "orderStrategyType": "SINGLE",
                 "complexOrderStrategyType": "NONE",
                 "orderLegCollection": [{"instruction": instruction, "quantity": qty,
                                         "instrument": {"symbol": symbol, "assetType": "OPTION"}}]}
        if limit is None:
            order["orderType"] = "MARKET"
        else:
            order.update(orderType="LIMIT", price=f"{limit:.2f}")
        _, headers, _ = self.api.call("POST", f"/trader/v1/accounts/{self.hash}/orders", body=order)
        loc = headers.get("Location") or headers.get("location") or ""
        oid = loc.rstrip("/").rsplit("/", 1)[-1]
        if not oid:
            raise SchwabError("Schwab took the order but didn't say its number")
        return oid

    def order(self, order_id: str) -> dict:
        return self.api.call("GET", f"/trader/v1/accounts/{self.hash}/orders/{order_id}")[2] or {}

    def cancel(self, order_id: str) -> None:
        try:
            self.api.call("DELETE", f"/trader/v1/accounts/{self.hash}/orders/{order_id}")
        except SchwabError as e:          # usually: it filled or was already cancelled
            log.info("cancel %s: %s", order_id, e)

    def wait_fill(self, order_id: str, seconds: float) -> tuple[float, int] | None:
        """(average price, contracts filled), or None if nothing filled in time."""
        end = _time.time() + seconds
        while True:
            o = self.order(order_id)
            status = o.get("status", "")
            filled = int(float(o.get("filledQuantity") or 0))
            if status == "FILLED" or (status in ("CANCELED", "REJECTED", "EXPIRED") and filled > 0):
                return fill_price(o), filled
            if status in ("CANCELED", "REJECTED", "EXPIRED") or _time.time() >= end:
                return None
            _time.sleep(0.5)


def fill_price(order: dict) -> float:
    """Average execution price across an order's fills."""
    qty = px = 0.0
    for act in order.get("orderActivityCollection") or []:
        for leg in act.get("executionLegs") or []:
            q = float(leg.get("quantity") or 0)
            qty += q
            px += q * float(leg.get("price") or 0)
    return px / qty if qty else float(order.get("price") or 0)


class SchwabOptionsDesk:
    """Quotes and fills for the workers. live=False is PAPER: real quotes, simulated fills, no orders."""

    MAX_SPREAD = 0.12          # refuse to buy when bid/ask is wider than 12% of the price

    def __init__(self, market: SchwabMarket, account: SchwabAccount | None, max_capital: float, live: bool):
        if live and account is None:
            raise ValueError("live trading needs a Schwab account")
        self.market, self.account, self.live = market, account, live
        self.max_capital = max_capital
        self.open_premium: dict[str, float] = {}
        self._resolved: dict[tuple, Contract] = {}
        self._selling: dict[str, tuple[int, float]] = {}   # symbol -> (contracts sold so far, dollars per share x qty)
        self.last_fill_qty = None
        self.last_error = ""

    def _resolve(self, c: Contract) -> bool:
        key = (c.underlying, c.expiry, c.right, c.strike)
        r = self._resolved.get(key)
        if r is None:
            e = self.market.find_contract(c)
            if not e:
                return False
            exp = date.fromisoformat(str(e.get("expirationDate", ""))[:10]) if e.get("expirationDate") else c.expiry
            r = Contract(c.underlying, exp, float(e["strikePrice"]), c.right, e["symbol"])
            self._resolved[key] = r
        c.expiry, c.strike, c.symbol = r.expiry, r.strike, r.symbol
        return True

    def _quote(self, c: Contract) -> tuple[float, float] | None:
        if c.symbol not in self.open_premium and not self._resolve(c):
            return None
        return self.market.quote(c.symbol)

    def mark(self, c: Contract, minute: int, spot: float) -> float | None:
        try:
            q = self._quote(c)
            return None if q is None else (q[0] + q[1]) / 2
        except SchwabError as e:
            self.last_error = f"quote: {e}"
            log.warning(self.last_error)
            return None

    def buy(self, c: Contract, qty: int, minute: int, spot: float) -> float | None:
        self.last_fill_qty = None
        try:
            q = self._quote(c)
            if q is None:
                return None
            bid, ask = q
            if (ask - bid) / ((ask + bid) / 2) > self.MAX_SPREAD:
                self.last_error = f"{c.symbol.strip()}: spread too wide ({bid:.2f}/{ask:.2f})"
                return None
            held = sum(self.open_premium.values())
            while qty > 0 and held + qty * ask * 100 > self.max_capital:
                qty -= 1
            if qty <= 0:
                self.last_error = f"MAX_CAPITAL ${self.max_capital:,.0f} reached"
                return None
            if not self.live:
                px, got = ask, qty                         # paper: you pay the ask
            else:
                oid = self.account.place(c.symbol, qty, "BUY_TO_OPEN", limit=ask)
                filled = self.account.wait_fill(oid, 10)
                if filled is None:
                    self.account.cancel(oid)
                    filled = self.account.wait_fill(oid, 3)   # it may have filled while cancelling
                if not filled or filled[1] <= 0:
                    return None
                px, got = filled
                if got != qty:
                    log.info("%s: only %d of %d filled", c.symbol.strip(), got, qty)
            self.open_premium[c.symbol] = px * got * 100
            self.last_fill_qty = got
            return px
        except SchwabError as e:
            self.last_error = f"buy: {e}"
            log.warning(self.last_error)
            return None

    def sell(self, c: Contract, qty: int, minute: int, spot: float) -> float | None:
        try:
            if not self.live:
                q = self.market.quote(c.symbol)
                if q is None:
                    return None
                px = q[0]                                  # paper: you get the bid
            else:
                # limit at the bid first (market orders on wide 0DTE spreads give away money);
                # whatever isn't sold in 8 seconds goes out at market so the exit always happens
                sold, value = self._selling.get(c.symbol, (0, 0.0))   # carried over from a partial sale
                q = self.market.quote(c.symbol)
                for limit in ([q[0]] if q else []) + [None]:     # first a limit at the bid, then market
                    if sold >= qty:
                        break
                    need = qty - sold
                    oid = self.account.place(c.symbol, need, "SELL_TO_CLOSE", limit=limit)
                    got = self.account.wait_fill(oid, 8 if limit is not None else 15)
                    if got is None or got[1] < need:
                        self.account.cancel(oid)
                        got = self.account.wait_fill(oid, 3) or got
                    if got and got[1] > 0:
                        sold, value = sold + got[1], value + got[0] * got[1]
                        self._selling[c.symbol] = (sold, value)
                if sold < qty:
                    self.last_error = f"{c.symbol.strip()}: only {sold} of {qty} sold, will keep trying"
                    return None
                self._selling.pop(c.symbol, None)
                px = value / sold
            self.open_premium.pop(c.symbol, None)
            return px
        except SchwabError as e:
            self.last_error = f"sell: {e}"
            log.warning(self.last_error)
            return None
