"""Web server for Options City: the 3D city page, the replay recording and the live state.

Run:  python -m city            (http://localhost:8080)

Environment:
  SCHWAB_APP_KEY / SCHWAB_APP_SECRET / SCHWAB_CALLBACK_URL
                        your Schwab developer app; then press CONNECT SCHWAB in the city
  SCHWAB_ACCOUNT        optional: last digits of the account to trade, if you have several
  BOT_MODE              live (real orders), paper (real quotes, simulated fills) or sim
  CONFIRM_LIVE_TRADING  must be "yes" for real orders
  MAX_CAPITAL           most premium held at once across all five bots (required for real orders)
  DASHBOARD_PASSWORD    sign-in password (username "bot"); required once it's online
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

from .live import LiveEngine, state_dir
from .market import simulate, weekdays_back
from .replay import run_replay

log = logging.getLogger("city")
HERE = Path(__file__).parent
STATIC = HERE / "static"


def load_config(path: Path | None = None) -> dict:
    return yaml.safe_load((path or HERE / "city.yaml").read_text())


def resolve_mode(env=os.environ, schwab_connected: bool = False) -> tuple[str, str]:
    """Returns (mode, note). Real orders need Schwab signed in plus three separate settings, on purpose."""
    want = env.get("BOT_MODE", "auto").strip().lower()
    has_app = bool(env.get("SCHWAB_APP_KEY") and env.get("SCHWAB_APP_SECRET") and env.get("SCHWAB_CALLBACK_URL"))
    if want == "sim" or not has_app:
        return "sim", "simulation: add your Schwab app in the environment to trade" if not has_app else "simulation (BOT_MODE=sim)"
    if not schwab_connected:
        return "sim", "Schwab isn't signed in: press CONNECT SCHWAB"
    if want == "live":
        if env.get("CONFIRM_LIVE_TRADING", "").lower() != "yes":
            return "paper", "BOT_MODE=live needs CONFIRM_LIVE_TRADING=yes: paper until then"
        try:
            cap = float(env.get("MAX_CAPITAL") or 0)
        except ValueError:
            cap = 0
        if cap <= 0:
            return "paper", "BOT_MODE=live needs MAX_CAPITAL: paper until then"
        return "live", f"LIVE: real orders on Schwab, at most ${cap:,.0f} in options at once"
    return "paper", "paper: real Schwab quotes, simulated fills, no orders sent (BOT_MODE=live for real money)"


class App:
    def __init__(self, cfg: dict, env=os.environ):
        self.cfg = cfg
        self.env = env
        self.tokens = None
        if env.get("SCHWAB_APP_KEY"):
            from .schwab import tokens
            self.tokens = tokens(Path(env.get("STATE_DIR", state_dir())))
            self.tokens.key = env.get("SCHWAB_APP_KEY", "").strip()
            self.tokens.secret = env.get("SCHWAB_APP_SECRET", "").strip()
            self.tokens.callback = env.get("SCHWAB_CALLBACK_URL", "").strip()
        self.market = None
        self.live: LiveEngine | None = None
        self._cache: dict[tuple, tuple[float, bytes]] = {}
        self._building: dict[tuple, threading.Event] = {}
        self._lock = threading.Lock()
        self.connect()

    def schwab_status(self) -> dict:
        if not self.tokens or not self.tokens.configured:
            return {"configured": False, "connected": False, "days_left": 0}
        return {"configured": True, **self.tokens.status()}

    def connect(self) -> None:
        """(Re)build the Schwab connection and the live engine from the current sign-in."""
        st = self.schwab_status()
        self.mode, self.mode_note = resolve_mode(self.env, st["connected"])
        if self.live:
            self.live.stop_event.set()
            self.live = None
        self.market = None
        if self.mode == "sim":
            return
        try:
            from bot.schwab import SchwabAPI
            from .schwab import SchwabAccount, SchwabMarket, SchwabOptionsDesk
            api = SchwabAPI(self.tokens)
            self.market = SchwabMarket(api)
            account = SchwabAccount(api, self.env.get("SCHWAB_ACCOUNT", "").strip())
            cap = float(self.env.get("MAX_CAPITAL") or 5000)
            desk = SchwabOptionsDesk(self.market, account, cap, live=self.mode == "live")
            self.live = LiveEngine(self.cfg, self.market, account, desk, self.mode)
            log.info("Schwab account ••••%s · %s", account.number[-4:], self.mode_note)
        except Exception as e:
            log.exception("could not connect to Schwab")
            self.mode, self.mode_note = "sim", f"Schwab connection failed ({e})"
            self.market, self.live = None, None
        with self._lock:
            self._cache.clear()

    def start(self) -> None:
        if self.live:
            self.live.start()

    # -- replay -------------------------------------------------------------------------------
    def replay_bytes(self, days: int, source: str) -> bytes:
        days = max(3, min(days, 60))
        use_real = source != "sim" and self.market is not None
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
                sessions = self.market.sessions(days, symbols)
                if len(sessions) >= 2:
                    src = f"Schwab 1-minute bars, {sessions[1].day:%b %-d} to {sessions[-1].day:%b %-d}"
                    return run_replay(sessions, self.cfg, source=src)
                raise RuntimeError("Schwab returned too few days of bars")
            except Exception as e:
                log.exception("real replay failed, falling back to the simulation")
                out = self._sim(days, symbols)
                out["summary"]["source"] += f" (Schwab data failed: {e})"
                return out
        return self._sim(days, symbols)

    def _sim(self, days: int, symbols: list[str]) -> dict:
        sessions = simulate(weekdays_back(days + 1), symbols)
        return run_replay(sessions, self.cfg, source="SIMULATED MARKET: made-up prices, not real history")

    def status(self) -> dict:
        return {"mode": self.mode, "note": self.mode_note, "live": bool(self.live), "schwab": self.schwab_status(),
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
            if url.path == "/schwab/connect":
                if not app.tokens or not app.tokens.configured:
                    return self._page("Schwab isn't set up yet", "Add SCHWAB_APP_KEY, SCHWAB_APP_SECRET and "
                                      "SCHWAB_CALLBACK_URL to the environment first.", 400)
                self.send_response(302)
                self.send_header("Location", app.tokens.authorize_url())
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return
            if url.path == "/schwab/callback":
                code = (q.get("code") or [""])[0]
                if not code or not app.tokens:
                    return self._page("Schwab didn't connect", "Schwab didn't send a sign-in code. Try CONNECT SCHWAB again.", 400)
                try:
                    app.tokens.exchange(code)
                except Exception as e:
                    return self._page("Schwab didn't connect", str(e), 400)
                app.connect()
                app.start()
                return self._page("Schwab connected ✓", f"{app.mode_note}. Schwab asks you to sign in again every 7 days; "
                                  "the city reminds you. <a href='/'>Back to the city</a>")
            if url.path.startswith("/static/"):
                f = (STATIC / url.path[len("/static/"):]).resolve()
                if STATIC.resolve() in f.parents and f.is_file():
                    ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
                    if f.suffix == ".js":
                        ctype = "text/javascript"
                    return self._send(200, f.read_bytes(), ctype, "public, max-age=300")
            self._send(404, b"not found", "text/plain")

        def _page(self, title: str, text: str, code: int = 200):
            from html import escape
            body = (f"<!doctype html><meta name=viewport content='width=device-width'><title>{escape(title)}</title>"
                    f"<body style='background:#0a0630;color:#f3f1ff;font:16px system-ui;padding:32px;max-width:560px'>"
                    f"<h2>{escape(title)}</h2><p>{text}</p></body>").encode()
            self._send(code, body, "text/html; charset=utf-8")

        def do_POST(self):
            url = urlparse(self.path)
            if expected and not hmac.compare_digest(self.headers.get("Authorization", ""), expected):
                self.send_response(401)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            if self.headers.get("X-Options-City") != "1":          # blocks other websites from pressing buttons
                return self._send(403, b"forbidden", "text/plain")
            if url.path == "/api/stop-all":
                if not app.live:
                    return self._json({"ok": False, "message": "Nothing is trading."})
                return self._json(app.live.stop_all())
            self._send(404, b"not found", "text/plain")

    return Handler


def serve(port: int | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    app = App(load_config())
    app.start()
    port = port or int(os.environ.get("PORT", 8080))
    password = os.environ.get("DASHBOARD_PASSWORD") or None
    if not password:
        if app.mode == "live":
            raise SystemExit("Real-money trading needs DASHBOARD_PASSWORD: anyone with the link could press STOP ALL")
        log.warning("DASHBOARD_PASSWORD is not set: anyone with the link can open the city")
    log.info("Options City on port %d · %s", port, app.mode_note)
    threading.Thread(target=app.replay_bytes, args=(app.cfg.get("city", {}).get("replay_days", 23), "auto"),
                     daemon=True).start()   # warm the replay cache
    ThreadingHTTPServer(("0.0.0.0", port), make_handler(app, password)).serve_forever()
