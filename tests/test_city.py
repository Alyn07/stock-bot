"""Tests for Options City: indicators, pricing, strategies, the worker's exits, replays,
the live-trading safety switches and the web server."""
from __future__ import annotations

import base64
import json
import threading
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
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
APP = {"SCHWAB_APP_KEY": "k", "SCHWAB_APP_SECRET": "s", "SCHWAB_CALLBACK_URL": "https://x/schwab/callback"}
LIVE = {**APP, "BOT_MODE": "live", "CONFIRM_LIVE_TRADING": "yes", "MAX_CAPITAL": "2000"}


@pytest.mark.parametrize("env,connected,mode", [
    ({}, False, "sim"),
    (APP, False, "sim"),                                   # app set up but not signed in
    (APP, True, "paper"),
    ({**LIVE}, False, "sim"),
    ({**LIVE}, True, "live"),
    ({**LIVE, "CONFIRM_LIVE_TRADING": ""}, True, "paper"),
    ({**LIVE, "MAX_CAPITAL": ""}, True, "paper"),
    ({**LIVE, "MAX_CAPITAL": "abc"}, True, "paper"),
    ({**LIVE, "BOT_MODE": "sim"}, True, "sim"),
])
def test_real_orders_need_every_switch(env, connected, mode):
    assert resolve_mode(env, connected)[0] == mode


# --- Schwab, against a fake Schwab that answers like the real one ------------------------------
from city.schwab import SchwabAccount, SchwabMarket, SchwabOptionsDesk, fill_price as schwab_fill, schwab_symbol

SYM = "QQQ   260914C00716000"


class FakeSchwab:
    """Plays Schwab's Trader API: chains, quotes, accounts and orders."""

    def __init__(self, bid=3.00, ask=3.10, fills=None):
        self.bid, self.ask = bid, ask
        self.fills = list(fills or [])      # per order: (status, filled qty, price)
        self.orders: dict[str, dict] = {}
        self.placed: list[dict] = []
        self.cancelled: list[str] = []

    def call(self, method, path, params=None, body=None):
        if path.endswith("/accountNumbers"):
            return 200, {}, [{"accountNumber": "12345678", "hashValue": "HASH"}]
        if path == "/marketdata/v1/chains":
            key = "callExpDateMap" if params["contractType"] == "CALL" else "putExpDateMap"
            entries = {str(float(k)): [{"symbol": f"QQQ   260914C00{k}000", "strikePrice": float(k),
                                        "expirationDate": "2026-09-14T20:00:00.000+00:00", "bid": 3.0, "ask": 3.1}]
                       for k in (714, 715, 716, 717)}
            return 200, {}, {key: {"2026-09-14:0": entries}}
        if path == "/marketdata/v1/quotes":
            return 200, {}, {params["symbols"]: {"quote": {"bidPrice": self.bid, "askPrice": self.ask}}}
        if path.endswith("/orders") and method == "POST":
            oid = str(len(self.placed) + 1)
            self.placed.append(body)
            status, qty, px = self.fills.pop(0) if self.fills else ("FILLED", body["orderLegCollection"][0]["quantity"], 3.05)
            self.orders[oid] = {"status": status, "filledQuantity": qty, "quantity": body["orderLegCollection"][0]["quantity"],
                                "orderActivityCollection": [{"executionLegs": [{"quantity": qty, "price": px}]}] if qty else []}
            return 201, {"Location": f"https://api.schwabapi.com/trader/v1/accounts/HASH/orders/{oid}"}, None
        if "/orders/" in path and method == "GET":
            return 200, {}, self.orders[path.rsplit("/", 1)[-1]]
        if "/orders/" in path and method == "DELETE":
            oid = path.rsplit("/", 1)[-1]
            self.cancelled.append(oid)
            o = self.orders[oid]
            if o["status"] not in ("FILLED",):
                o["status"] = "CANCELED"
            return 200, {}, None
        if path.startswith("/trader/v1/accounts/HASH"):
            return 200, {}, {"securitiesAccount": {"positions": [
                {"instrument": {"symbol": SYM, "assetType": "OPTION"}, "longQuantity": 3}]}}
        raise AssertionError(f"unexpected call {method} {path}")


def _desk(api, live=True, cap=10_000):
    return SchwabOptionsDesk(SchwabMarket(api), SchwabAccount(api), cap, live=live)


def _qqq_call():
    return Contract("QQQ", date(2026, 9, 14), 716.3, "C")


def test_schwab_symbols_are_padded():
    assert schwab_symbol(Contract("QQQ", date(2026, 9, 14), 716, "C")) == SYM


def test_finds_the_nearest_listed_contract():
    c = _qqq_call()
    assert _desk(FakeSchwab()).mark(c, 30, 716.3) == pytest.approx(3.05)
    assert c.symbol == SYM and c.strike == 716


def test_live_buy_is_a_limit_at_the_ask():
    api = FakeSchwab()
    desk = _desk(api)
    c = _qqq_call()
    assert desk.buy(c, 3, 30, 716.3) == pytest.approx(3.05)
    leg = api.placed[0]["orderLegCollection"][0]
    assert api.placed[0]["orderType"] == "LIMIT" and api.placed[0]["price"] == "3.10"
    assert leg["instruction"] == "BUY_TO_OPEN" and leg["quantity"] == 3 and leg["instrument"]["assetType"] == "OPTION"


def test_buy_not_filled_is_cancelled():
    api = FakeSchwab(fills=[("WORKING", 0, 0)])
    desk = _desk(api)
    import city.schwab as cs
    orig = cs.SchwabAccount.wait_fill
    cs.SchwabAccount.wait_fill = lambda self, oid, seconds: orig(self, oid, 0)
    try:
        assert desk.buy(_qqq_call(), 3, 30, 716.3) is None
    finally:
        cs.SchwabAccount.wait_fill = orig
    assert api.cancelled == ["1"] and not desk.open_premium


def test_partial_buy_reports_what_filled():
    api = FakeSchwab(fills=[("CANCELED", 2, 3.08)])
    desk = _desk(api)
    assert desk.buy(_qqq_call(), 5, 30, 716.3) == pytest.approx(3.08)
    assert desk.last_fill_qty == 2


def test_max_capital_shrinks_the_order():
    api = FakeSchwab()
    desk = _desk(api, cap=700)                  # $3.10 x 100 = $310 a contract: 2 fit
    desk.buy(_qqq_call(), 5, 30, 716.3)
    assert api.placed[0]["orderLegCollection"][0]["quantity"] == 2


def test_wide_spread_is_refused():
    api = FakeSchwab(bid=2.0, ask=3.0)
    assert _desk(api).buy(_qqq_call(), 3, 30, 716.3) is None and not api.placed


def test_sell_tries_a_limit_then_market_for_the_rest():
    api = FakeSchwab(fills=[("FILLED", 3, 3.05), ("CANCELED", 1, 3.20), ("FILLED", 2, 3.10)])
    import city.schwab as cs
    orig = cs.SchwabAccount.wait_fill
    cs.SchwabAccount.wait_fill = lambda self, oid, seconds: orig(self, oid, 0)
    try:
        desk = _desk(api)
        c = _qqq_call()
        desk.buy(c, 3, 30, 716.3)
        px = desk.sell(c, 3, 40, 717.0)
    finally:
        cs.SchwabAccount.wait_fill = orig
    sells = [o for o in api.placed if o["orderLegCollection"][0]["instruction"] == "SELL_TO_CLOSE"]
    assert sells[0]["orderType"] == "LIMIT" and sells[0]["price"] == "3.00"
    assert sells[1]["orderType"] == "MARKET" and sells[1]["orderLegCollection"][0]["quantity"] == 2
    assert px == pytest.approx((3.20 + 2 * 3.10) / 3)
    assert not desk.open_premium


def test_paper_never_sends_orders():
    api = FakeSchwab()
    desk = _desk(api, live=False)
    c = _qqq_call()
    assert desk.buy(c, 3, 30, 716.3) == pytest.approx(3.10)     # pays the ask
    assert desk.sell(c, 3, 40, 716.3) == pytest.approx(3.00)    # gets the bid
    assert api.placed == []


def test_fill_price_averages_executions():
    o = {"orderActivityCollection": [{"executionLegs": [{"quantity": 1, "price": 2.0}, {"quantity": 3, "price": 3.0}]}]}
    assert schwab_fill(o) == pytest.approx(2.75)


def test_market_hours():
    now = datetime.now(timezone.utc)

    class API:
        def call(self, method, path, params=None, body=None):
            return 200, {}, {"option": {"EQO": {"isOpen": True, "sessionHours": {"regularMarket": [
                {"start": (now - timedelta(hours=1)).isoformat(), "end": (now + timedelta(hours=1)).isoformat()}]}}}}
    assert SchwabMarket(API()).market_status()[0] is True


def test_sessions_from_schwab_candles():
    days = weekdays_back(4)
    sim = simulate(days, ["QQQ"])

    class API:
        def call(self, method, path, params=None, body=None):
            lo, hi = params["startDate"], params["endDate"]
            candles = [{"datetime": b["t"] * 1000, "open": b["o"], "high": b["h"], "low": b["l"], "close": b["c"], "volume": b["v"]}
                       for se in sim for b in se.bars["QQQ"] if lo <= b["t"] * 1000 < hi]
            return 200, {}, {"candles": candles}
    out = SchwabMarket(API()).sessions(3, ["QQQ"])
    assert [o.day for o in out] == days[-4:]
    assert len(out[-1].bars["QQQ"]) == MINUTES


# --- the live engine --------------------------------------------------------------------------
class FakeMarket:
    def __init__(self, sessions):
        self.sess = sessions

    def market_status(self):
        return True, "open"

    def today(self, symbols, days_back=5):
        return {s: [{**b, "t": datetime.fromtimestamp(b["t"], NY)} for se in self.sess for b in se.bars[s]] for s in symbols}


class RecordingDesk:
    last_error = ""

    def __init__(self):
        self.buys, self.sells, self.open_premium = [], [], {}

    def mark(self, c, m, spot):
        return 2.0

    def buy(self, c, qty, m, spot):
        self.buys.append(m)
        return 2.0

    def sell(self, c, qty, m, spot):
        self.sells.append(m)
        return 2.0


def _engine(tmp_path, monkeypatch):
    from city.live import LiveEngine
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    today = datetime.now(NY).date()
    sess = simulate([today - timedelta(days=1), today], ["IWM", "QQQ", "SPY"])
    desk = RecordingDesk()
    eng = LiveEngine(load_config(), FakeMarket(sess), None, desk, "live")
    eng._start_day(today)
    return eng, desk, today


def test_catching_up_on_past_minutes_places_no_orders(tmp_path, monkeypatch):
    """After a restart mid-day, minutes that already happened must not trigger orders."""
    from city.live import _NoFills
    eng, desk, today = _engine(tmp_path, monkeypatch)
    bars = eng._today_bars(today)
    m_now = 300
    for m in range(0, m_now + 1):
        eng._step(m, bars, desk if m >= m_now - 1 else _NoFills())
    assert all(m >= m_now - 1 for m in desk.buys)


def test_stop_all_sells_and_stops_for_the_day(tmp_path, monkeypatch):
    eng, desk, today = _engine(tmp_path, monkeypatch)
    bars = eng._today_bars(today)
    for m in range(0, 60):
        eng._step(m, bars, desk)
    w = eng.workers[0]
    from city.worker import Position
    w.pos = Position(Contract("QQQ", today, 700, "C"), 2, 2.0, 50, 2.0, 700.0)
    out = eng.stop_all()
    assert out["ok"] and w.pos is None and desk.sells
    n = len(desk.buys)
    for m in range(60, 200):
        eng._step(m, bars, desk)
    assert len(desk.buys) == n                       # nothing new after STOP ALL
    assert all(x.locked for x in eng.workers)
    eng2, _, _ = _engine(tmp_path, monkeypatch)       # a restart the same day stays stopped
    assert eng2.halted_day == today and all(x.locked for x in eng2.workers)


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


def test_stop_all_needs_the_button_header(server):
    req = urllib.request.Request(server + "/api/stop-all", method="POST", data=b"")
    req.add_header("Authorization", "Basic " + base64.b64encode(b"bot:pw").decode())
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=10)
    assert e.value.code == 403
    req.add_header("X-Options-City", "1")
    assert json.loads(urllib.request.urlopen(req, timeout=10).read())["ok"] is False   # sim: nothing trading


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
