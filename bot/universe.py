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


# Beyond the S&P 500: Nasdaq-100 leaders that aren't in it, and the big index and sector ETFs.
EXTRAS = {
    "ASML": ("ASML Holding (ADR)", "Information Technology", "Semiconductor equipment"),
    "ARM": ("Arm Holdings (ADR)", "Information Technology", "Chip designs"),
    "TRI": ("Thomson Reuters", "Industrials", "Information services"),
    "MSTR": ("Strategy Inc", "Information Technology", "Software and bitcoin holdings"),
    "MELI": ("MercadoLibre", "Consumer Discretionary", "E-commerce and payments"),
    "PDD": ("PDD Holdings (ADR)", "Consumer Discretionary", "E-commerce"),
    "AZN": ("AstraZeneca (ADR)", "Health Care", "Pharmaceuticals"),
    "SPY": ("SPDR S&P 500 ETF", "ETF", "The 500 largest US companies"),
    "QQQ": ("Invesco QQQ (Nasdaq-100)", "ETF", "The 100 largest Nasdaq companies"),
    "IWM": ("iShares Russell 2000", "ETF", "US small companies"),
    "DIA": ("SPDR Dow Jones Industrial", "ETF", "The 30 Dow stocks"),
    "SMH": ("VanEck Semiconductor ETF", "ETF", "Chip makers"),
    "XLK": ("Technology Select Sector SPDR", "ETF", "S&P 500 technology"),
    "XLF": ("Financial Select Sector SPDR", "ETF", "S&P 500 financials"),
    "XLE": ("Energy Select Sector SPDR", "ETF", "S&P 500 energy"),
    "XLV": ("Health Care Select Sector SPDR", "ETF", "S&P 500 health care"),
    "XLI": ("Industrial Select Sector SPDR", "ETF", "S&P 500 industrials"),
    "GLD": ("SPDR Gold Shares", "ETF", "Gold"),
    "TLT": ("iShares 20+ Year Treasury Bond", "ETF", "Long-term US government bonds"),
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
    for sym, (name, sector, what) in EXTRAS.items():
        out.setdefault(sym, {"name": name, "sector": sector, "industry": what, "etfs": []})
    return out
