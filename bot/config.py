"""Load config.yaml + environment variables, with safety checks."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip())


@dataclass
class Config:
    mode: str
    num_scanner_bots: int
    scan_interval_seconds: float
    universe_file: str
    extra_symbols: list[str]
    max_symbols: int | None
    strategy: dict
    risk: dict
    sim: dict
    dashboard: dict = field(default_factory=dict)
    pnl_report: dict = field(default_factory=dict)
    playbook: dict = field(default_factory=dict)
    ai: dict = field(default_factory=dict)
    crypto: dict = field(default_factory=dict)
    desk: str = "stocks"     # stocks or crypto
    issues: list[str] = field(default_factory=list)   # setup problems to show on the phone
    requested_mode: str = ""
    broker: str = "alpaca"   # alpaca or schwab
    api_key: str | None = None
    secret_key: str | None = None
    root: Path = field(default_factory=Path.cwd)

    @property
    def paper(self) -> bool:
        return self.mode != "live"


def load_config(path: str | Path = "config.yaml") -> Config:
    path = Path(path).resolve()
    _load_dotenv(path.parent / ".env")
    raw = yaml.safe_load(path.read_text())

    cfg = Config(
        mode=(os.getenv("BOT_MODE") or raw.get("mode", "auto")).strip().lower(),
        num_scanner_bots=int(raw.get("num_scanner_bots", 5)),
        scan_interval_seconds=float(raw.get("scan_interval_seconds", 60)),
        universe_file=raw.get("universe_file", "tickers.csv"),
        extra_symbols=list(raw.get("extra_symbols") or []),
        max_symbols=raw.get("max_symbols"),
        strategy=raw["strategy"],
        risk=raw["risk"],
        sim=raw.get("sim", {}),
        pnl_report=raw.get("pnl_report") or {},
        playbook={"stop_loss_pct": raw["risk"].get("stop_loss_pct", 0.04), **(raw.get("playbook") or {})},
        ai=raw.get("ai") or {},
        crypto=raw.get("crypto") or {},
        dashboard={**(raw.get("dashboard") or {}), **({"port": int(os.environ["PORT"])} if os.getenv("PORT") else {})},
        api_key=(os.getenv("ALPACA_API_KEY") or "").strip() or None,
        secret_key=(os.getenv("ALPACA_SECRET_KEY") or "").strip() or None,
        root=path.parent,
    )

    if cfg.mode not in ("auto", "sim", "paper", "live"):
        raise ValueError(f"BOT_MODE must be auto, sim, paper or live (got {cfg.mode!r})")
    cfg.requested_mode = cfg.mode
    cfg.broker = (os.getenv("BROKER") or raw.get("broker") or "alpaca").strip().lower()
    if cfg.broker not in ("alpaca", "schwab"):
        raise ValueError(f"BROKER must be alpaca or schwab (got {cfg.broker!r})")
    if os.getenv("APPROVE_TRADES", "").strip().lower() in ("yes", "true", "1", "on"):
        cfg.playbook["approve_trades"] = True
    has_keys = bool(cfg.api_key and cfg.secret_key)
    if cfg.broker == "schwab":
        # Schwab has no practice account: choosing it means real money (with every live-trading safety check below)
        schwab_ready = all(os.getenv(k, "").strip() for k in ("SCHWAB_APP_KEY", "SCHWAB_APP_SECRET", "SCHWAB_CALLBACK_URL"))
        has_keys = schwab_ready
        if cfg.mode == "auto":
            cfg.mode = "live"
        if cfg.mode == "paper":
            cfg.issues.append("Schwab has no practice account. Use BOT_MODE=live for real money with Schwab, or BROKER=alpaca to practice.")
            cfg.mode = "sim"
        if cfg.mode == "live" and not schwab_ready:
            cfg.issues.append("To trade through Schwab, add SCHWAB_APP_KEY, SCHWAB_APP_SECRET and SCHWAB_CALLBACK_URL on Render.")
            cfg.mode = "sim"
    if cfg.mode == "auto":  # connected to a broker? practice with paper money; otherwise simulate
        cfg.mode = "paper" if has_keys else "sim"
        if not has_keys:
            cfg.issues.append("Not connected to a brokerage yet. Add your Alpaca keys to start trading.")

    cap = os.getenv("MAX_CAPITAL", "").strip().lower().replace("$", "").replace(",", "")
    cap_disabled = cap in ("none", "off", "0")
    if cap and not cap_disabled:
        try:
            cfg.risk["max_capital"] = float(cap)
        except ValueError:
            raise ValueError(f"MAX_CAPITAL must be a dollar amount like 1000, or none (got {cap!r})")
    elif cap_disabled:
        cfg.risk["max_capital"] = None
    if cfg.risk.get("max_capital") is not None and cfg.risk["max_capital"] <= 0:
        raise ValueError("max_capital must be more than 0")

    # Anything missing for real trading: run the simulator instead (never real money by accident)
    # and show what to fix on the phone, rather than crashing the website.
    def fall_back(why: str) -> None:
        cfg.issues.append(why)
        cfg.mode = "sim"
    if cfg.mode in ("paper", "live") and not has_keys and cfg.broker == "alpaca":
        fall_back("Not connected to a brokerage yet: add ALPACA_API_KEY and ALPACA_SECRET_KEY.")
    if cfg.mode == "live" and cfg.risk.get("max_capital") is None and not cap_disabled:
        fall_back("Live trading needs a spending cap first, e.g. MAX_CAPITAL=1000 "
                  "(or MAX_CAPITAL=none to let the bot use your whole account).")
    if cfg.mode == "live" and os.getenv("CONFIRM_LIVE_TRADING", "").strip().lower() != "yes":
        fall_back("Live trading uses REAL money. Set CONFIRM_LIVE_TRADING=yes to turn it on.")
    if cfg.num_scanner_bots < 1:
        raise ValueError("num_scanner_bots must be >= 1")
    return cfg
