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
