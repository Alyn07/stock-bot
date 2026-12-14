"""Web server for Options City: the 3D city page, the replay recording and the live state.

Run:  python -m city            (http://localhost:8080)

Environment:
  ALPACA_API_KEY / ALPACA_SECRET_KEY   real bars for replays, and paper trading
  BOT_MODE              auto (paper when keys are set, else sim), sim, paper or live
  CONFIRM_LIVE_TRADING  must be "yes" for live, real-money trading
  MAX_CAPITAL           most premium held at once across all workers (required for live)
  DASHBOARD_PASSWORD    sign-in password (username "bot"); strongly recommended once online
  PORT                  default 8080
"""
from __future__ import annotations

import base64
import gzip
import hmac
import json
import logging
import mimetypes
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import yaml

from .market import AlpacaData, simulate, weekdays_back
from .replay import run_replay

log = logging.getLogger("city")
HERE = Path(__file__).parent
STATIC = HERE / "static"


def load_config(path: Path | None = None) -> dict:
    return yaml.safe_load((path or HERE / "city.yaml").read_text())


def resolve_mode(env=os.environ) -> tuple[str, str]:
    """Returns (mode, note). Live needs three separate switches, on purpose."""
    want = env.get("BOT_MODE", "auto").strip().lower()
    has_keys = bool(env.get("ALPACA_API_KEY") and env.get("ALPACA_SECRET_KEY"))
    if want == "live":
        if not has_keys:
            return "sim", "BOT_MODE=live but no Alpaca keys: running the simulation"
        if env.get("CONFIRM_LIVE_TRADING", "").lower() != "yes":
            return "paper", "BOT_MODE=live needs CONFIRM_LIVE_TRADING=yes: paper trading instead"
        if not env.get("MAX_CAPITAL"):
            return "paper", "BOT_MODE=live needs MAX_CAPITAL: paper trading instead"
        return "live", "LIVE: real money"
    if want in ("paper", "auto") and has_keys:
        return "paper", "paper trading on Alpaca"
    if want == "paper":
        return "sim", "BOT_MODE=paper but no Alpaca keys: running the simulation"
    return "sim", "simulation: no Alpaca keys"


class App:
    def __init__(self, cfg: dict, env=os.environ):
        self.cfg = cfg
        self.mode, self.mode_note = resolve_mode(env)
        self.data: AlpacaData | None = None
        self.live = None
        self._cache: dict[tuple, tuple[float, bytes]] = {}
        self._building: dict[tuple, threading.Event] = {}
        self._lock = threading.Lock()
        if self.mode in ("paper", "live"):
            try:
                self.data = AlpacaData(env["ALPACA_API_KEY"], env["ALPACA_SECRET_KEY"], paper=self.mode == "paper",
                                       feed=env.get("ALPACA_DATA_FEED", "iex"))
                from .live import AlpacaOptionsDesk, LiveEngine
                cap = float(env.get("MAX_CAPITAL") or 5000)
                desk = AlpacaOptionsDesk(self.data, cap, live=self.mode == "live")
                self.live = LiveEngine(cfg, self.data, desk, self.mode)
            except Exception as e:
                log.exception("could not connect to Alpaca")
                self.mode, self.mode_note = "sim", f"Alpaca connection failed ({e}): running the simulation"
                self.data = None

    def start(self) -> None:
        if self.live:
            self.live.start()

    # -- replay -------------------------------------------------------------------------------
    def replay_bytes(self, days: int, source: str) -> bytes:
        days = max(3, min(days, 60))
        use_real = source != "sim" and self.data is not None
        key = (days, "real" if use_real else "sim")
        with self._lock:
            hit = self._cache.get(key)
            if hit and time.time() - hit[0] < 3600:
                return hit[1]
            ev = self._building.get(key)
            owner = ev is None
            if owner:
                ev = self._building[key] = threading.Event()
        if not owner:
            ev.wait(300)
            return self._cache.get(key, (0, b"{}"))[1]
        try:
            body = json.dumps(self._build(days, use_real), separators=(",", ":")).encode()
            with self._lock:
                self._cache[key] = (time.time(), body)
            return body
        finally:
            ev.set()
            with self._lock:
                self._building.pop(key, None)

    def _build(self, days: int, use_real: bool) -> dict:
        symbols = sorted({w["symbol"] for w in self.cfg["workers"]})
        if use_real:
            try:
                tdays = self.data.trading_days(days + 1)
                sessions = self.data.sessions(tdays, symbols)
                if len(sessions) >= 2:
                    src = f"Alpaca {self.data.feed.upper()} 1-minute bars, {sessions[1].day:%b %-d} to {sessions[-1].day:%b %-d}"
                    return run_replay(sessions, self.cfg, option_minutes=self.data.option_minutes, source=src)
            except Exception as e:
                log.exception("real replay failed, falling back to the simulation")
                out = self._sim(days, symbols)
                out["summary"]["source"] += f" (real data failed: {e})"
                return out
        return self._sim(days, symbols)

    def _sim(self, days: int, symbols: list[str]) -> dict:
        sessions = simulate(weekdays_back(days + 1), symbols)
        return run_replay(sessions, self.cfg, source="SIMULATED MARKET: made-up prices, not real history")

    def status(self) -> dict:
        return {"mode": self.mode, "note": self.mode_note, "live": bool(self.live),
                "workers": [{"id": w["id"], "name": w["name"], "symbol": w["symbol"], "strategy": w["strategy"]}
                            for w in self.cfg["workers"]],
                "replay_days": self.cfg.get("city", {}).get("replay_days", 23)}


def make_handler(app: App, password: str | None):
    expected = "Basic " + base64.b64encode(f"bot:{password}".encode()).decode() if password else None

    class Handler(BaseHTTPRequestHandler):
        server_version = "OptionsCity"

        def log_message(self, fmt, *args):
            log.debug(fmt, *args)

        def _send(self, code: int, body: bytes, ctype: str, cache: str = "no-store"):
            if len(body) > 1024 and "gzip" in self.headers.get("Accept-Encoding", ""):
                body = gzip.compress(body, 5)
                self.send_response(code)
                self.send_header("Content-Encoding", "gzip")
            else:
                self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass      # the browser went away mid-download

        def _json(self, obj) -> None:
            self._send(200, json.dumps(obj, separators=(",", ":")).encode(), "application/json")

        def do_GET(self):
            url = urlparse(self.path)
            if url.path == "/healthz":
                return self._send(200, b"ok", "text/plain")
            if expected and not hmac.compare_digest(self.headers.get("Authorization", ""), expected):
                self.send_response(401)
                self.send_header("WWW-Authenticate", 'Basic realm="Options City"')
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            q = parse_qs(url.query)
            if url.path in ("/", "/index.html"):
                return self._send(200, (STATIC / "index.html").read_bytes(), "text/html; charset=utf-8")
            if url.path == "/api/status":
                return self._json(app.status())
            if url.path == "/api/replay":
                days = int(q.get("days", [app.cfg.get("city", {}).get("replay_days", 23)])[0])
                return self._send(200, app.replay_bytes(days, q.get("source", ["auto"])[0]), "application/json")
            if url.path == "/api/live":
                if not app.live:
                    return self._json({"mode": app.mode, "status": app.mode_note, "day": None, "workers": []})
                return self._json(app.live.view())
            if url.path.startswith("/static/"):
                f = (STATIC / url.path[len("/static/"):]).resolve()
                if STATIC.resolve() in f.parents and f.is_file():
                    ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
                    if f.suffix == ".js":
                        ctype = "text/javascript"
                    return self._send(200, f.read_bytes(), ctype, "public, max-age=300")
            self._send(404, b"not found", "text/plain")

    return Handler


def serve(port: int | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    app = App(load_config())
    app.start()
    port = port or int(os.environ.get("PORT", 8080))
    password = os.environ.get("DASHBOARD_PASSWORD") or None
    if not password:
        log.warning("DASHBOARD_PASSWORD is not set: anyone with the link can open the city")
    log.info("Options City on port %d · %s", port, app.mode_note)
    threading.Thread(target=app.replay_bytes, args=(app.cfg.get("city", {}).get("replay_days", 23), "auto"),
                     daemon=True).start()   # warm the replay cache
    ThreadingHTTPServer(("0.0.0.0", port), make_handler(app, password)).serve_forever()
