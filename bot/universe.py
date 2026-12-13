"""The list of stocks to track, and splitting it between scanner bots."""
from __future__ import annotations

import csv
from pathlib import Path


def load_universe(path: Path, extra: list[str] | None = None, limit: int | None = None) -> list[str]:
    symbols: list[str] = []
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            # Alpaca uses "BRK.B"; some lists use "BRK-B"
            symbols.append(row["Symbol"].strip().upper().replace("-", "."))
    symbols += [s.strip().upper() for s in (extra or [])]
    symbols = list(dict.fromkeys(s for s in symbols if s))  # de-dupe, keep order
    return symbols[:limit] if limit else symbols


def shard(symbols: list[str], n: int) -> list[list[str]]:
    """Split symbols into n near-equal groups (round-robin)."""
    return [symbols[i::n] for i in range(n)]


# Each sector's SPDR fund: an ETF that holds the stock alongside its sector peers.
SECTOR_ETF = {
    "Communication Services": "XLC", "Consumer Discretionary": "XLY", "Consumer Staples": "XLP",
    "Energy": "XLE", "Financials": "XLF", "Health Care": "XLV", "Industrials": "XLI",
    "Information Technology": "XLK", "Materials": "XLB", "Real Estate": "XLRE", "Utilities": "XLU",
}


def load_profiles(path: Path) -> dict[str, dict]:
    """Company facts for each stock, from the same CSV (name, sector, headquarters, ...)."""
    out: dict[str, dict] = {}
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            sym = row["Symbol"].strip().upper().replace("-", ".")
            g = lambda k: (row.get(k) or "").strip()
            sector = g("GICS Sector")
            out[sym] = {"name": g("Security") or sym, "sector": sector, "industry": g("GICS Sub-Industry"),
                        "hq": g("Headquarters Location"), "added": g("Date added"), "founded": g("Founded"),
                        "cik": g("CIK"), "etfs": (["SPY", "IVV", "VOO"] + ([SECTOR_ETF[sector]] if sector in SECTOR_ETF else []))
                        if g("Security") else []}
    return out
