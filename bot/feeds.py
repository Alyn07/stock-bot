"""Outside information shown on your phone: stock news and Congress's stock trades.

  NewsFeed      - headlines for a stock from Alpaca's news API (paper/live accounts; free), tagged
                  earnings / deal / analyst / legal / guidance, cached for 15 minutes.
  CongressFeed  - House members' Periodic Transaction Reports (STOCK Act disclosures), read from the
                  House Clerk's public site once every few hours. Public data, filed days or weeks after
                  the trade: interesting, never inside information. Parsing borrows the MIT-licensed
                  reader from day-trader-skill (bot/ext/house_ptr.py).

Both run beside the bot: if a source is down, the bot trades as usual and the phone says so.
"""
from __future__ import annotations

import datetime as dt
import io
import logging
import re
import threading
import time
import urllib.request

log = logging.getLogger("bot")

TAGS = [("earnings", r"\bearnings|quarterly results|\bq[1-4]\b|\beps\b|revenue"),
        ("deal", r"merger|acqui|\bdeal\b|buyout|takeover"),
        ("analyst", r"upgrade|downgrade|price target|initiat|outperform|underperform"),
        ("guidance", r"guidance|outlook|forecast"),
        ("legal", r"lawsuit|probe|investigation|\bsec\b|settle|recall")]


def tag_headline(text: str) -> list[str]:
    t = text.lower()
    return [name for name, rx in TAGS if re.search(rx, t)]


class NewsFeed:
    def __init__(self, api_key: str, secret_key: str, ttl: float = 900):
        from alpaca.data.historical.news import NewsClient
        self.client = NewsClient(api_key, secret_key)
        self.ttl = ttl
        self.cache: dict[str, tuple[float, list[dict]]] = {}
        self.lock = threading.Lock()

    def get(self, symbol: str, hours: int = 48, limit: int = 6) -> list[dict]:
        with self.lock:
            hit = self.cache.get(symbol)
            if hit and time.time() - hit[0] < self.ttl:
                return hit[1]
        from alpaca.data.requests import NewsRequest
        try:
            start = dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=hours)
            res = self.client.get_news(NewsRequest(symbols=symbol, start=start, limit=limit, sort="desc"))
            items = res.data.get("news", []) if hasattr(res, "data") else list(res)
            out = [{"headline": n.headline, "source": n.source, "url": n.url,
                    "time": n.created_at.isoformat(timespec="minutes") if n.created_at else None,
                    "tags": tag_headline(f"{n.headline} {getattr(n, 'summary', '') or ''}")} for n in items]
        except Exception as e:
            log.warning("news for %s unavailable: %s", symbol, e)
            out = []
        with self.lock:
            self.cache[symbol] = (time.time(), out)
        return out


class CongressFeed:
    """Recent stock trades disclosed by members of the House, refreshed in the background."""

    UA = "stock-bot (personal trading dashboard)"

    def __init__(self, universe: set[str], every_hours: float = 6, days: int = 45, max_new_per_run: int = 12):
        self.universe, self.every, self.days, self.max_new = universe, every_hours * 3600, days, max_new_per_run
        self.trades: list[dict] = []
        self.seen: set[str] = set()
        self.status = "starting"
        self.updated: str | None = None
        self.lock = threading.Lock()

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="congress").start()

    def _loop(self) -> None:
        time.sleep(180)   # let the bot start trading first
        while True:
            try:
                self.refresh()
            except Exception as e:
                self.status = f"couldn't read the House site: {str(e)[:120]}"
                log.warning("congress trades: %s", e)
            time.sleep(self.every)

    def _get(self, url: str) -> bytes:
        req = urllib.request.Request(url, headers={"User-Agent": self.UA})
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read()

    def refresh(self, index_bytes: bytes | None = None, fetch_pdf=None, today: dt.date | None = None) -> None:
        from .ext import house_ptr as hp
        today = today or dt.date.today()
        rows = hp.parse_index(hp.read_index_bytes(index_bytes or self._get(hp.INDEX_URL % (today.year, "FD"))), today.year)
        since = (today - dt.timedelta(days=self.days)).isoformat()
        ptrs = [r for r in rows if r["type"] == "P" and (r["filed"] or "") >= since and r["doc_id"] not in self.seen]
        polite = fetch_pdf is None
        fetch_pdf = fetch_pdf or (lambda r: pdf_text(self._get(r["url"])))
        found = []
        for r in ptrs[: self.max_new]:
            self.seen.add(r["doc_id"])
            try:
                text = fetch_pdf(r)
                doc = hp.parse_ptr_text(text, r["filed"])
                if not doc["rows"]:
                    doc["rows"] = loose_rows(text)
            except Exception as e:
                log.debug("PTR %s unreadable: %s", r["doc_id"], e)
                continue
            for t in doc["rows"]:
                if t.get("ticker") and t.get("asset_type") in ("ST", None) and t["ticker"] in self.universe:
                    found.append({"member": r["name"], "district": r["district"], "ticker": t["ticker"],
                                  "type": t["type_name"], "owner": t["owner_name"], "date": t["date"],
                                  "filed": r["filed"], "amount": t["amount"], "url": r["url"]})
            if polite:
                time.sleep(0.5)   # be polite to the House site
        with self.lock:
            keep = [t for t in self.trades if (t["filed"] or "") >= since]
            self.trades = sorted(keep + found, key=lambda t: (t["filed"] or "", t["date"] or ""), reverse=True)[:200]
            self.status = "ok"
            self.updated = dt.datetime.now(dt.timezone.utc).isoformat(timespec="minutes")

    def for_symbol(self, sym: str) -> list[dict]:
        with self.lock:
            return [t for t in self.trades if t["ticker"] == sym][:8]

    def snapshot(self) -> dict:
        with self.lock:
            return {"status": self.status, "updated": self.updated, "trades": self.trades[:40]}


def pdf_text(data: bytes) -> str:
    """Text of a PDF with its column layout kept (what the PTR reader expects)."""
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(data))
    return "\n".join(p.extract_text(extraction_mode="layout") or "" for p in reader.pages)


def loose_rows(text: str) -> list[dict]:
    """Fallback when the PDF's layout didn't survive: any "(TICKER) [ST]" with a P/S nearby."""
    rows, lines = [], text.splitlines()
    for i, line in enumerate(lines):
        for m in re.finditer(r"\(([A-Z][A-Z0-9.]{0,6})\)\s*\[ST\]", line):
            near = " ".join(lines[max(0, i - 1): i + 1])
            kind = re.search(r"\s(P|S \(partial\)|S|E)\s+\d{2}/\d{2}/\d{4}", near)
            amt = re.search(r"\$[\d,]+\s*-\s*\$?[\d,]*", near)
            d = re.search(r"(\d{2})/(\d{2})/(\d{4})", near)
            rows.append({"ticker": m.group(1), "asset_type": "ST",
                         "type_name": {"P": "purchase", "S": "sale", "E": "exchange"}.get(kind.group(1)[0], "trade") if kind else "trade",
                         "owner_name": "", "date": f"{d.group(3)}-{d.group(1)}-{d.group(2)}" if d else None,
                         "amount": amt.group(0) if amt else ""})
    return rows
