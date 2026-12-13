"""Schwab: sign-in, account, positions, orders, market data and the phone's Connect Schwab flow,
against a fake Schwab (no network)."""
import json
import socket
import time
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

import bot.schwab as sw

ROOT = Path(__file__).resolve().parents[1]
ACCT = {"securitiesAccount": {
    "type": "MARGIN", "accountNumber": "12345678", "roundTrips": 1, "isDayTrader": False, "isClosingOnlyRestricted": False,
    "initialBalances": {"liquidationValue": 9_800.0},
    "currentBalances": {"liquidationValue": 10_000.0, "cashBalance": 4_000.0, "cashAvailableForTrading": 3_500.0,
                        "availableFundsNonMarginableTrade": 3_600.0, "buyingPower": 8_000.0},
    "positions": [{"longQuantity": 10.0, "averageLongPrice": 100.0, "marketValue": 1_050.0, "instrument": {"assetType": "EQUITY", "symbol": "AAPL"}},
                  {"longQuantity": 2.0, "averageLongPrice": 5.0, "marketValue": 12.0, "instrument": {"assetType": "OPTION", "symbol": "X_C"}}]}}


class FakeSchwab:
    def __init__(self):
        self.calls, self.orders, self.token_calls = [], [], []
        self.fail_once_401 = False

    def __call__(self, method, url, headers, body=None, timeout=30):
        u = urllib.parse.urlparse(url)
        self.calls.append((method, u.path, u.query))
        if u.path == "/v1/oauth/token":
            form = dict(urllib.parse.parse_qsl(body.decode()))
            assert headers["Authorization"].startswith("Basic ")
            self.token_calls.append(form["grant_type"])
            return 200, {}, {"access_token": f"AT{len(self.token_calls)}", "refresh_token": "RT", "expires_in": 1800}
        assert headers["Authorization"].startswith("Bearer AT")
        if self.fail_once_401:
            self.fail_once_401 = False
            return 401, {}, {"message": "expired"}
        if u.path == "/trader/v1/accounts/accountNumbers":
            return 200, {}, [{"accountNumber": "12345678", "hashValue": "HASH1"}]
        if u.path == "/trader/v1/accounts/HASH1":
            return 200, {}, ACCT
        if u.path == "/trader/v1/accounts/HASH1/orders" and method == "POST":
            self.orders.append(json.loads(body))
            return 201, {"Location": "https://api.schwabapi.com/trader/v1/accounts/HASH1/orders/987"}, None
        if u.path == "/marketdata/v1/markets":
            return 200, {}, {"equity": {"EQ": {"isOpen": True, "sessionHours": {"regularMarket": [
                {"start": "2000-01-01T09:30:00-05:00", "end": "2100-01-01T16:00:00-05:00"}]}}}}
        if u.path == "/marketdata/v1/pricehistory":
            day = 86_400_000
            return 200, {}, {"candles": [{"open": 10, "high": 11 + i, "low": 9, "close": 10 + i, "volume": 1000, "datetime": 1_700_000_000_000 + i * day} for i in range(30)]}
        if u.path == "/marketdata/v1/quotes":
            return 200, {}, {s: {"quote": {"lastPrice": 99.5, "highPrice": 100.0, "lowPrice": 98.0, "totalVolume": 5000}} for s in dict(urllib.parse.parse_qsl(u.query))["symbols"].split(",")}
        return 404, {}, {"message": "unknown " + u.path}


@pytest.fixture
def fake(monkeypatch):
    f = FakeSchwab()
    monkeypatch.setattr(sw, "_http", f)
    return f


def _tokens(tmp_path):
    return sw.SchwabTokens(tmp_path / "state" / "schwab_tokens.json", "KEY", "SECRET", "https://bot.example/schwab/callback")


def test_sign_in_refresh_and_retry(tmp_path, fake):
    t = _tokens(tmp_path)
    assert "client_id=KEY" in t.authorize_url() and "redirect_uri=https%3A%2F%2Fbot.example%2Fschwab%2Fcallback" in t.authorize_url()
    with pytest.raises(sw.SchwabError):
        t.access_token()                                  # not connected yet
    t.exchange("C0DE@")
    assert t.status()["connected"] and t.status()["days_left"] == 7.0 and t.access_token() == "AT1"
    d = json.loads(t.path.read_text()); d["access_at"] -= 26 * 60; t.path.write_text(json.dumps(d))
    assert t.access_token() == "AT2" and fake.token_calls == ["authorization_code", "refresh_token"]
    fake.fail_once_401 = True                             # a 401 mid-session: refresh once and retry
    assert sw.SchwabAPI(t).call("GET", "/trader/v1/accounts/accountNumbers")[2][0]["hashValue"] == "HASH1"
    d = json.loads(t.path.read_text()); d["refresh_at"] -= 8 * 86400; t.path.write_text(json.dumps(d))
    assert not t.status()["connected"]                    # Schwab's weekly sign-in ran out
    with pytest.raises(sw.SchwabError, match="weekly"):
        t.access_token()


def test_broker_account_positions_and_orders(tmp_path, fake):
    t = _tokens(tmp_path); t.exchange("c")
    b = sw.SchwabBroker(t)
    assert b.equity() == 10_000 and b.last_equity() == 9_800
    assert b.cash_available() == 3_500                    # never margin: the smallest cash figure
    assert set(b.get_positions()) == {"AAPL"} and b.get_positions()["AAPL"].current_price == 105.0   # options skipped
    assert b.day_trades_left() == 2 and b.market_is_open()
    assert b.tradable_qty("AAPL", 3.7) == 3.0             # whole shares only
    assert b.market_order("AAPL", 3.7, "buy", 100) == "987"
    leg = fake.orders[0]["orderLegCollection"][0]
    assert fake.orders[0]["orderType"] == "MARKET" and leg == {"instruction": "BUY", "quantity": 3, "instrument": {"symbol": "AAPL", "assetType": "EQUITY"}}
    with pytest.raises(sw.SchwabError):
        b.market_order("AAPL", 0.4, "sell", 100)
    assert b.info()["account"] == "••••5678" and b.info()["schwab_days_left"] == 7.0


def test_market_data_history_plus_live_quote(tmp_path, fake):
    t = _tokens(tmp_path); t.exchange("c")
    d = sw.SchwabData(t, lookback=20, per_minute=10**9)   # no pacing in the test
    bars = d.get_bars(["AAPL", "MSFT"])
    assert set(bars) == {"AAPL", "MSFT"} and len(bars["AAPL"]) == 20
    assert list(bars["AAPL"].columns) == ["close", "high", "low", "volume"] and bars["AAPL"]["close"].iloc[-1] == 99.5
    n = sum(1 for c in fake.calls if c[1] == "/marketdata/v1/pricehistory")
    d.get_bars(["AAPL", "MSFT"])
    assert sum(1 for c in fake.calls if c[1] == "/marketdata/v1/pricehistory") == n   # history once a day


def test_config_schwab_is_real_money_only(monkeypatch):
    from bot.config import load_config
    for k in ("ALPACA_API_KEY", "ALPACA_SECRET_KEY", "CONFIRM_LIVE_TRADING", "MAX_CAPITAL", "BOT_MODE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("BROKER", "schwab")
    cfg = load_config(ROOT / "config.yaml")
    assert cfg.mode == "sim" and "SCHWAB_APP_KEY" in cfg.issues[0]
    for k, v in {"SCHWAB_APP_KEY": "k", "SCHWAB_APP_SECRET": "s", "SCHWAB_CALLBACK_URL": "https://x/schwab/callback"}.items():
        monkeypatch.setenv(k, v)
    cfg = load_config(ROOT / "config.yaml")
    assert cfg.mode == "sim" and any("spending cap" in i for i in cfg.issues)       # live rules still apply
    monkeypatch.setenv("MAX_CAPITAL", "500"); monkeypatch.setenv("CONFIRM_LIVE_TRADING", "yes")
    cfg = load_config(ROOT / "config.yaml")
    assert cfg.mode == "live" and cfg.broker == "schwab"
    monkeypatch.setenv("BOT_MODE", "paper")
    assert load_config(ROOT / "config.yaml").mode == "sim"                        # no practice account at Schwab


def test_connect_schwab_from_the_phone(tmp_path, fake, monkeypatch):
    from bot.bots import ExecutionBot
    from bot.broker import SimBroker
    from bot.config import load_config
    from bot.dashboard import start_dashboard
    for k, v in {"BROKER": "schwab", "SCHWAB_APP_KEY": "KEY", "SCHWAB_APP_SECRET": "S", "SCHWAB_CALLBACK_URL": "https://bot.example/schwab/callback",
                 "DASHBOARD_PASSWORD": "testpass1"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("PORT", raising=False)
    cfg = load_config(ROOT / "config.yaml"); cfg.root = tmp_path
    ex = ExecutionBot(cfg, broker=SimBroker(1000))
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    srv = start_dashboard(ex, port)
    try:
        auth = {"Authorization": "Basic Ym90OnRlc3RwYXNzMQ=="}   # bot:testpass1
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        op = urllib.request.build_opener(NoRedirect)
        try:
            op.open(urllib.request.Request(f"http://127.0.0.1:{port}/schwab/connect", headers=auth))
        except urllib.error.HTTPError as e:
            assert e.code == 302 and e.headers["Location"].startswith("https://api.schwabapi.com/v1/oauth/authorize?client_id=KEY")
        r = urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}/schwab/callback?code=AB%40CD&session=x", headers=auth))
        assert b"Schwab connected" in r.read() and ex.restart_requested
        assert ex.schwab_status()["connected"]
        snap = ex.snapshot()["broker"]
        assert snap["schwab"]["connected"] and snap["which"] == "schwab"
    finally:
        srv.shutdown()
