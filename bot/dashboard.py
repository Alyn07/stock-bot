"""Phone dashboard: a small web server inside the execution bot.

Open http://<computer-ip>:8080 in Safari on your iPhone, then
Share -> "Add to Home Screen" to get an app icon.

Security: set DASHBOARD_PASSWORD in .env. Without it the dashboard only listens
on this computer (127.0.0.1), so your phone can't reach it.
"""
from __future__ import annotations

import base64
import gzip
import hmac
import json
from html import escape
import logging
import os
import struct
import threading
import time
from datetime import date, datetime, timezone
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

log = logging.getLogger("bot")
STATIC = Path(__file__).parent / "static"
# Planet surface maps (NASA public-domain images), served only by exact file name.
TEXTURES = {f.name: f.read_bytes() for f in sorted((STATIC / "tex").glob("*.jpg"))}


def _icon_png(size: int = 180) -> bytes:
    """App icon (iOS needs a PNG): dark tile with a rising green line."""
    bg, fg = (16, 20, 28), (52, 199, 89)
    pts = [(0.15, 0.72), (0.38, 0.52), (0.55, 0.62), (0.85, 0.28)]
    seg = [(pts[i], pts[i + 1]) for i in range(len(pts) - 1)]
    w = size * 0.055

    def on_line(x, y):
        for (x1, y1), (x2, y2) in seg:
            x1, y1, x2, y2 = x1 * size, y1 * size, x2 * size, y2 * size
            dx, dy = x2 - x1, y2 - y1
            t = max(0, min(1, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy)))
            if (x - x1 - t * dx) ** 2 + (y - y1 - t * dy) ** 2 <= w * w:
                return True
        return False

    rows = b"".join(b"\x00" + bytes(c for x in range(size) for c in (fg if on_line(x, y) else bg))
                    for y in range(size))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows, 9)) + chunk(b"IEND", b""))


MANIFEST = json.dumps({
    "name": "Stock Bot", "short_name": "Stock Bot", "start_url": "/", "display": "standalone",
    "background_color": "#0b0e14", "theme_color": "#0b0e14",
    "icons": [{"src": "/icon.png", "sizes": "180x180", "type": "image/png"}],
}).encode()


def made_password() -> str:
    """A password for when none was set. Derived from your Alpaca secret key when there is one, so it
    stays the same across restarts; otherwise random each start. Easy to type on a phone."""
    import hashlib
    import secrets
    abc = "abcdefghjkmnpqrstuvwxyz23456789"
    seed = os.getenv("ALPACA_SECRET_KEY", "")
    raw = hashlib.sha256(b"stock-bot dashboard|" + seed.encode()).digest() if seed else secrets.token_bytes(32)
    chars = "".join(abc[b % len(abc)] for b in raw[:12])
    return "-".join(chars[i:i + 4] for i in range(0, 12, 4))


def start_dashboard(executor, port: int = 8080, desks: dict | None = None) -> ThreadingHTTPServer:
    desks = {k: v for k, v in (desks or {}).items() if v}
    password = os.getenv("DASHBOARD_PASSWORD", "")
    if os.getenv("PORT") and len(password) < 8:
        # Running on a cloud host (it sets PORT): never expose controls without a password,
        # so make one and show it in the host's private logs.
        password = made_password()
        log.warning("=" * 60)
        log.warning("YOUR PHONE PASSWORD:  %s   (username: bot)", password)
        log.warning("To choose your own, set DASHBOARD_PASSWORD in your host's environment settings.")
        log.warning("=" * 60)
    host = "0.0.0.0" if password else "127.0.0.1"
    page = (STATIC / "dashboard.html").read_bytes()
    streams, stream_lock = [0], threading.Lock()   # live connections open right now
    page_gz = gzip.compress(page, compresslevel=9)        # compressed once, not on every visit
    page_tag = '"%08x"' % zlib.crc32(page)                # unchanged page: the phone reuses its copy (304)
    icon = _icon_png()
    expected = "Basic " + base64.b64encode(f"bot:{password}".encode()).decode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):  # keep the console quiet
            pass

        def _authed(self) -> bool:
            if not password:
                return True
            if hmac.compare_digest(self.headers.get("Authorization", ""), expected):
                return True
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Basic realm="Stock Bot"')
            self.end_headers()
            return False

        def _send(self, body: bytes, ctype: str, code: int = 200, cache: str = "no-store"):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            if len(body) > 1024 and ctype != "image/jpeg" and "gzip" in self.headers.get("Accept-Encoding", ""):
                body = gzip.compress(body, compresslevel=5)   # ~5x smaller: faster on mobile data
                self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", cache)
            self.end_headers()
            self.wfile.write(body)

        def _stream(self, ex):
            with stream_lock:
                if streams[0] >= 8:   # a few phones and computers at most; the rest fall back to polling
                    return self._send(b'{"error":"busy"}', "application/json", 503)
                streams[0] += 1
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Accel-Buffering", "no")
                gz = "gzip" in self.headers.get("Accept-Encoding", "")
                if gz:
                    self.send_header("Content-Encoding", "gzip")
                self.end_headers()
                comp = zlib.compressobj(6, zlib.DEFLATED, 31) if gz else None

                def send(b: bytes) -> None:
                    if comp:
                        b = comp.compress(b) + comp.flush(zlib.Z_SYNC_FLUSH)
                    self.wfile.write(b)
                    self.wfile.flush()

                send(b"retry: 3000\n\n")
                last, beat, until = None, time.time(), time.time() + 600   # reconnect every 10 minutes (keeps threads fresh)
                while time.time() < until:
                    body = json.dumps(ex.snapshot(), separators=(",", ":"))
                    if body != last:
                        send(b"data: " + body.encode() + b"\n\n")
                        last, beat = body, time.time()
                    elif time.time() - beat > 15:
                        send(b": still here\n\n")
                        beat = time.time()
                    time.sleep(1)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                with stream_lock:
                    streams[0] -= 1

        def do_GET(self):
            if self.path == "/healthz":  # for the host's uptime check; reveals nothing
                return self._send(b"ok", "text/plain")
            if self.path in ("/icon.png", "/apple-touch-icon.png"):
                return self._send(icon, "image/png")
            if not self._authed():
                return
            ex, path = self._desk()
            if path in ("/", "/crypto"):   # the stock galaxy, or the crypto galaxy
                if self.headers.get("If-None-Match") == page_tag:
                    self.send_response(304); self.send_header("ETag", page_tag); self.end_headers()
                    return
                gz = "gzip" in self.headers.get("Accept-Encoding", "")
                body = page_gz if gz else page
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                if gz:
                    self.send_header("Content-Encoding", "gzip")
                self.send_header("Vary", "Accept-Encoding")
                self.send_header("ETag", page_tag)
                self.send_header("Cache-Control", "private, no-cache")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if path.startswith("/tex/") and path[5:] in TEXTURES:   # planet surface maps
                return self._send(TEXTURES[path[5:]], "image/jpeg", cache="private, max-age=604800")
            if path == "/manifest.json":
                return self._send(MANIFEST, "application/manifest+json")
            if path == "/api/universe":  # which bot watches which stock (for the brain)
                return self._send(json.dumps({"shards": ex.shards, "profiles": ex.profiles}).encode(),
                                  "application/json")
            if path.startswith("/api/stock/"):  # tap a stock: company facts + the bot's research
                info = ex.stock_info(unquote(path[len("/api/stock/"):])[:12])
                if info is None:
                    return self._send(b'{"error":"unknown stock"}', "application/json", 404)
                info["news"] = ex.news.get(info["symbol"]) if ex.news else None   # outside the lock
                return self._send(json.dumps(info).encode(), "application/json")
            if path == "/api/calendar":   # every day's profit or loss (Calendar tab)
                return self._send(json.dumps({"days": ex.calendar.month_summary(),
                                              "today": datetime.now(timezone.utc).date().isoformat()}).encode(), "application/json")
            if path.startswith("/api/calendar/"):   # tap a day: the details
                key = path[len("/api/calendar/"):][:10]
                try:
                    date.fromisoformat(key)
                except ValueError:
                    return self._send(b'{"error":"bad date"}', "application/json", 400)
                d = ex.calendar.detail(key, ex.broker)
                return self._send(json.dumps(d or {"date": key, "empty": True}).encode(), "application/json")
            if path == "/api/brief":   # just today's change (the Stocks/Crypto switch shows the other desk's)
                eq = ex.broker.equity()
                start, _, pnl = ex.day_numbers(eq)
                return self._send(json.dumps({"day_change_pct": round(pnl / start * 100, 2) if start else 0}).encode(),
                                  "application/json")
            if path == "/api/stream":   # live: the snapshot again the moment it changes (at most once a second)
                return self._stream(ex)
            if path == "/api/status":
                return self._send(json.dumps(ex.snapshot()).encode(), "application/json")
            if self.path.startswith("/schwab/"):
                return self._schwab()
            self._send(b"not found", "text/plain", 404)

        def _desk(self):
            """/api/crypto/... talks to the crypto desk; everything else to the stock desk."""
            if self.path.startswith("/api/crypto/") and "crypto" in desks:
                return desks["crypto"], "/api/" + self.path[len("/api/crypto/"):]
            return executor, self.path

        def _page(self, title: str, text: str, code: int = 200):
            body = (f'<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)}</title>'
                    f'<body style="font:17px -apple-system,system-ui,sans-serif;background:#0b0e14;color:#e8eef8;padding:28px;line-height:1.5">'
                    f'<h2>{escape(title)}</h2><p>{escape(text)}</p><p><a style="color:#7cc4ff" href="/">Back to the bot</a></p>')
            return self._send(body.encode(), "text/html; charset=utf-8", code)

        def _schwab(self):
            """Connect Schwab: send you to Schwab's login, then take the one-time code it sends back."""
            from .bots import schwab_tokens
            from .schwab import SchwabError
            t = schwab_tokens(executor.cfg)
            u = urlparse(self.path)
            if not t.configured:
                return self._page("Schwab isn't set up yet", "Add BROKER=schwab, SCHWAB_APP_KEY, SCHWAB_APP_SECRET and "
                                  "SCHWAB_CALLBACK_URL in Render's Environment settings first.", 400)
            if u.path == "/schwab/connect":
                self.send_response(302)
                self.send_header("Location", t.authorize_url())
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                return None
            if u.path == "/schwab/callback":
                code = (parse_qs(u.query).get("code") or [""])[0]
                if not code:
                    return self._page("Schwab didn't connect", "Schwab didn't send a sign-in code. Try Connect Schwab again.", 400)
                try:
                    t.exchange(code)
                except SchwabError as e:
                    return self._page("Schwab didn't connect", str(e), 400)
                with executor.lock:
                    executor.restart_requested = True
                log.info("Schwab connected from phone; restarting trading with Schwab")
                return self._page("Schwab connected ✓", "Trading restarts with your Schwab account in a few seconds. "
                                  "Schwab asks you to sign in again every 7 days; the bot will remind you.")
            return self._send(b"not found", "text/plain", 404)

        def do_POST(self):
            if not self._authed():
                return
            # Custom header blocks other websites from pressing the buttons (CSRF).
            if self.headers.get("X-Stock-Bot") != "1":
                return self._send(b"forbidden", "text/plain", 403)
            ex, path = self._desk()
            if path == "/api/test-trade":   # Kraken: buy $10 of Bitcoin, sell it back a minute later
                msg = ex.test_trade()
                return self._send(json.dumps({"ok": True, "message": msg}).encode(), "application/json")
            if path == "/api/backtest":
                msg = ex.start_backtest()
                return self._send(json.dumps({"ok": True, "message": msg}).encode(), "application/json")
            if path in ("/api/ticket", "/api/approve-mode", "/api/meme-mode", "/api/no-limits"):
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    body = json.loads(self.rfile.read(min(n, 2000)) or b"{}")
                except Exception:
                    return self._send(b'{"error":"bad request"}', "application/json", 400)
                with ex.lock:
                    if path == "/api/ticket":
                        msg = ex.decide_ticket(str(body.get("id", "")), bool(body.get("approve")))
                    elif path == "/api/meme-mode":
                        msg = ex.set_meme_mode(bool(body.get("on")))
                    elif path == "/api/no-limits":
                        msg = ex.set_no_limits(bool(body.get("on")))
                    else:
                        ex.approve_mode = bool(body.get("on"))
                        msg = ("Every buy now waits for your yes." if ex.approve_mode
                               else "The bot buys on its own again (every risk check still applies).")
                        log.info("approve mode %s from phone", "ON" if ex.approve_mode else "OFF")
                return self._send(json.dumps({"ok": True, "message": msg}).encode(), "application/json")
            with ex.lock:
                if path == "/api/pause":
                    ex.paused = True
                    log.info("PAUSED from phone (no new buys)")
                elif path == "/api/resume":
                    ex.paused = False
                    log.info("RESUMED from phone")
                elif path == "/api/sell-all":
                    ex.paused = True
                    ex.sell_all_requested = True
                    log.warning("SELL ALL requested from phone; buying paused")
                else:
                    return self._send(b"not found", "text/plain", 404)
            self._send(b'{"ok":true}', "application/json")

    server = ThreadingHTTPServer((host, port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    if os.getenv("PORT"):
        log.info("phone dashboard: open your service's https:// address (user: bot)")
    elif password:
        log.info("phone dashboard: http://<this-computer's-IP>:%d  (user: bot)", port)
    else:
        log.info("phone dashboard: http://127.0.0.1:%d  (set DASHBOARD_PASSWORD to open it on your phone)", port)
    return server
