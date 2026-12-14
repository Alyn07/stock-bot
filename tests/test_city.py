"""Tests for Options City: indicators, pricing, strategies, the worker's exits, replays,
the live-trading safety switches and the web server."""
from __future__ import annotations

import base64
import json
import threading
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta
from http.server import ThreadingHTTPServer

import pytest

from city.indicators import ATR, EMA, VWAP, Series
from city.market import MINUTES, NY, simulate, weekdays_back
from city.options import Contract, bs_price, fill_price, occ_symbol, pick_strike
from city.replay import run_replay
from city.server import App, load_config, make_handler, resolve_mode
from city.strategies import og_signal
from city.worker import HOLDING, LOCKED, Worker


# --- indicators -------------------------------------------------------------------------------
def test_ema_matches_formula():
    e = EMA(3)
    for x in [1, 2, 3, 4]:
        e.update(x)
    # k = 0.5: 1 -> 1.5 -> 2.25 -> 3.125
    assert e.value == pytest.approx(3.125)


def test_vwap_weights_by_volume():
    v = VWAP()
    v.update(10, 10, 10, 100)
    v.update(20, 20, 20, 300)
    assert v.value == pytest.approx(17.5)


def test_atr_seeds_then_smooths():
    a = ATR(3)
    for h, l, c in [(11, 9, 10), (12, 10, 11), (13, 11, 12)]:
        a.update(h, l, c)
    assert a.value == pytest.approx(2.0)


# --- option pricing ---------------------------------------------------------------------------
def test_put_call_parity_roughly_holds():
    s, k, mins, iv = 700.0, 700.0, 300, 0.2
    c, p = bs_price(s, k, mins, iv, "C"), bs_price(s, k, mins, iv, "P")
    assert abs((c - p) - (s - k)) < 0.2
    assert 1.0 < c < 6.0          # a same-day ATM QQQ-like call costs a few dollars


def test_option_loses_value_into_the_close():
    assert bs_price(700, 701, 360, 0.2, "C") > bs_price(700, 701, 30, 0.2, "C")


def test_fills_pay_the_spread():
    assert fill_price(2.00, "buy", 0.03) > 2.00 > fill_price(2.00, "sell", 0.03)


def test_contract_symbols():
    assert occ_symbol("QQQ", date(2026, 9, 14), "C", 716) == "QQQ260914C00716000"
    assert pick_strike(715.4, "C") == 715 and pick_strike(715.4, "P", otm_steps=2) == 713


# --- strategies -------------------------------------------------------------------------------
def _series(closes, vol=1000):
    s = Series()
    for c in closes:
        s.update({"h": c + 0.05, "l": c - 0.05, "c": c, "v": vol})
    return s


def test_og_fires_a_call_on_a_clean_cross_above_vwap():
    closes = [100 - i * 0.02 for i in range(80)] + [98.4 + i * 0.001 for i in range(15)]
    s = _series(closes)
    # one strong bar up through the EMA50 and VWAP
    s.update({"h": 100.6, "l": 98.4, "c": 100.5, "v": 50_000})
    sig = og_signal(s, {"min_body_atr": 0.25})
    assert sig.side == "C" and sig.fire, sig.detail


def test_og_waits_while_far_from_the_ema():
    s = _series([100 - i * 0.05 for i in range(120)])
    sig = og_signal(s, {})
    assert not sig.fire and sig.side == "C" and "ATR away" in sig.detail


# --- the worker -------------------------------------------------------------------------------
class FakeDesk:
    """Quotes come from a script: one premium per minute."""
    def __init__(self, marks):
        self.marks = marks

    def mark(self, c, m, spot):
        return self.marks.get(m, self.marks[max(k for k in self.marks if k <= m)])

    def buy(self, c, qty, m, spot):
        return self.mark(c, m, spot)

    def sell(self, c, qty, m, spot):
        return self.mark(c, m, spot)


def _worker_holding(entry=2.0, **params):
    w = Worker("t", "TEST", "QQQ", "og", {"flip_exit": False, **params})
    w.reset_day(date(2026, 9, 14))
    from city.worker import Position
    w.pos = Position(Contract("QQQ", date(2026, 9, 14), 700, "C"), 5, entry, 30, entry, 700.0)
    return w


def _ready_series():
    return _series([700 + (i % 3) * 0.01 for i in range(80)])


def test_rides_the_trail_after_a_gain():
    w = _worker_holding()
    s = _ready_series()
    desk = FakeDesk({40: 2.0, 41: 2.5, 42: 3.0, 43: 2.5})   # up 50%, then 17% off the high
    out = []
    for m in range(40, 44):
        out += w.step(m, s, desk)
    exits = [e for e in out if e["k"] == "exit"]
    assert exits and exits[0]["reason"] == "rode the trail" and exits[0]["pnl"] == pytest.approx(250.0)


def test_stops_out_on_a_loss():
    w = _worker_holding()
    desk = FakeDesk({40: 1.5})
    out = w.step(40, _ready_series(), desk)
    assert out[0]["reason"] == "stopped out" and out[0]["pnl"] < 0


def test_profit_lock_stops_new_trades():
    w = _worker_holding(daily_target=200)
    desk = FakeDesk({40: 2.0, 41: 3.0, 42: 2.6})   # trail exit at 2.60: +$300
    for m in range(40, 43):
        w.step(m, _ready_series(), desk)
    assert w.locked and "profit lock" in w.lock_reason
    assert w.status == LOCKED


def test_everything_is_closed_at_the_bell():
    w = _worker_holding()
    out = w.step(380, _ready_series(), FakeDesk({0: 2.0}))
    assert out[0]["reason"] == "closed at the bell" and w.pos is None and w.status != HOLDING


# --- replays ----------------------------------------------------------------------------------
@pytest.fixture(scope="module")
def replay():
    cfg = load_config()
    sessions = simulate(weekdays_back(9, date(2026, 9, 30)), ["IWM", "QQQ", "SPY"])
    return run_replay(sessions, cfg, source="test")


def test_replay_shape(replay):
    days = replay["days"]
    assert len(days) == 8 and replay["summary"]["days"] == 8
    for d in days:
        assert set(d["sym"]) == {"IWM", "QQQ", "SPY"}
        assert all(len(t["q"]) == MINUTES and len(t["s"]) == MINUTES for t in d["track"].values())


def test_replay_books_add_up(replay):
    s = replay["summary"]
    exits = [e for d in replay["days"] for e in d["events"] if e["k"] == "exit"]
    fires = [e for d in replay["days"] for e in d["events"] if e["k"] == "fire"]
    assert len(exits) == len(fires) == s["trades"]          # every trade opened is closed the same day
    assert sum(e["pnl"] for e in exits) == pytest.approx(s["total"], abs=0.05)
    assert sum(s["workers"].values()) == pytest.approx(s["total"], abs=0.05)
    assert all(e["m"] < MINUTES for e in exits)


def test_replay_is_repeatable(replay):
    cfg = load_config()
    again = run_replay(simulate(weekdays_back(9, date(2026, 9, 30)), ["IWM", "QQQ", "SPY"]), cfg, source="test")
    assert again["summary"]["total"] == replay["summary"]["total"]


def test_replay_never_trades_outside_the_window(replay):
    for d in replay["days"]:
        for e in d["events"]:
            if e["k"] == "fire":
                assert 15 <= e["m"] <= 345


# --- live-trading safety ----------------------------------------------------------------------
KEYS = {"ALPACA_API_KEY": "k", "ALPACA_SECRET_KEY": "s"}


@pytest.mark.parametrize("env,mode", [
    ({}, "sim"),
    ({**KEYS}, "paper"),
    ({**KEYS, "BOT_MODE": "live"}, "paper"),
    ({**KEYS, "BOT_MODE": "live", "CONFIRM_LIVE_TRADING": "yes"}, "paper"),
    ({**KEYS, "BOT_MODE": "live", "MAX_CAPITAL": "500"}, "paper"),
    ({**KEYS, "BOT_MODE": "live", "CONFIRM_LIVE_TRADING": "yes", "MAX_CAPITAL": "500"}, "live"),
    ({"BOT_MODE": "live", "CONFIRM_LIVE_TRADING": "yes", "MAX_CAPITAL": "500"}, "sim"),
    ({**KEYS, "BOT_MODE": "sim"}, "sim"),
])
def test_live_needs_every_switch(env, mode):
    assert resolve_mode(env)[0] == mode


def test_catching_up_on_past_minutes_places_no_orders():
    """After a restart mid-day, minutes that already happened must not trigger orders."""
    from city.live import LiveEngine

    class Clock:
        is_open = True
        next_open = datetime.now(NY)

    class Trading:
        def get_clock(self):
            return Clock()

        def get_all_positions(self):
            return []

    today = datetime.now(NY).date()
    sess = simulate([today - timedelta(days=1), today], ["IWM", "QQQ", "SPY"])

    class Data:
        trading = Trading()

        def today(self, symbols, days_back=5):
            out = {}
            for s in symbols:
                rows = []
                for se in sess:
                    for b in se.bars[s]:
                        rows.append({**b, "t": datetime.fromtimestamp(b["t"], NY)})
                out[s] = rows
            return out

    class Desk:
        last_error = ""
        open_premium = {}

        def __init__(self):
            self.buys = []

        def mark(self, c, m, spot):
            return 2.0

        def buy(self, c, qty, m, spot):
            self.buys.append(m)
            return 2.0

        def sell(self, c, qty, m, spot):
            return 2.0

    desk = Desk()
    eng = LiveEngine(load_config(), Data(), desk, "paper")
    eng._start_day(today)
    bars = eng._today_bars(today)
    m_now = 300
    for m in range(0, m_now + 1):
        from city.live import _NoFills
        eng._step(m, bars, desk if m >= m_now - 1 else _NoFills())
    assert all(m >= m_now - 1 for m in desk.buys)


# --- the web server ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def server():
    app = App(load_config(), env={})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app, "pw"))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def _get(url, auth=True):
    req = urllib.request.Request(url)
    if auth:
        req.add_header("Authorization", "Basic " + base64.b64encode(b"bot:pw").decode())
    return urllib.request.urlopen(req, timeout=30)


def test_password_required(server):
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(server + "/", auth=False)
    assert e.value.code == 401
    assert _get(server + "/healthz", auth=False).read() == b"ok"


def test_pages_and_api(server):
    assert b"Options City" in _get(server + "/").read()
    status = json.loads(_get(server + "/api/status").read())
    assert status["mode"] == "sim" and len(status["workers"]) == 5
    rep = json.loads(_get(server + "/api/replay?days=4").read())
    assert rep["summary"]["days"] == 4 and rep["summary"]["source"].startswith("SIMULATED")
    assert _get(server + "/static/city.js").status == 200


def test_static_files_cannot_escape(server):
    with pytest.raises(urllib.error.HTTPError) as e:
        _get(server + "/static/../server.py")
    assert e.value.code == 404
