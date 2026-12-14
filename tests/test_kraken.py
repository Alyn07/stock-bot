"""Kraken for the crypto desk, against a stand-in Kraken that answers like the real REST API."""
import json
import urllib.parse

import pytest

from bot import kraken
from bot.config import load_config
from bot.strategy import Signal

PAIRS = {
    "XXBTZUSD": {"altname": "XBTUSD", "wsname": "XBT/USD", "base": "XXBT", "quote": "ZUSD", "lot_decimals": 8, "ordermin": "0.00005", "costmin": "0.5", "status": "online"},
    "XETHZUSD": {"altname": "ETHUSD", "wsname": "ETH/USD", "base": "XETH", "quote": "ZUSD", "lot_decimals": 8, "ordermin": "0.002", "costmin": "0.5", "status": "online"},
    "XDGUSD": {"altname": "XDGUSD", "wsname": "XDG/USD", "base": "XXDG", "quote": "ZUSD", "lot_decimals": 8, "ordermin": "40", "costmin": "0.5", "status": "online"},
    "SOLUSD": {"altname": "SOLUSD", "wsname": "SOL/USD", "base": "SOL", "quote": "ZUSD", "lot_decimals": 8, "ordermin": "0.02", "costmin": "0.5", "status": "online"},
    "BONKUSD": {"altname": "BONKUSD", "wsname": "BONK/USD", "base": "BONK", "quote": "ZUSD", "lot_decimals": 5, "ordermin": "100000", "costmin": "0.5", "status": "online"},
    "WIFUSD": {"altname": "WIFUSD", "wsname": "WIF/USD", "base": "WIF", "quote": "ZUSD", "lot_decimals": 5, "ordermin": "4", "costmin": "0.5", "status": "online"},
    "PEPEUSD": {"altname": "PEPEUSD", "wsname": "PEPE/USD", "base": "PEPE", "quote": "ZUSD", "lot_decimals": 1, "ordermin": "2000000", "costmin": "0.5", "status": "online"},
    "POPCATUSD": {"altname": "POPCATUSD", "wsname": "POPCAT/USD", "base": "POPCAT", "quote": "ZUSD", "lot_decimals": 5, "ordermin": "3", "costmin": "0.5", "status": "online"},
    "USDCUSD": {"altname": "USDCUSD", "wsname": "USDC/USD", "base": "USDC", "quote": "ZUSD", "lot_decimals": 8, "ordermin": "5", "costmin": "0.5", "status": "online"},
    "XXBTZEUR": {"altname": "XBTEUR", "wsname": "XBT/EUR", "base": "XXBT", "quote": "ZEUR", "lot_decimals": 8, "ordermin": "0.00005", "status": "online"},
}
PRICE = {"XXBTZUSD": 90_000.0, "XETHZUSD": 3_000.0, "XDGUSD": .2, "SOLUSD": 150.0, "BONKUSD": .00002,
         "WIFUSD": 1.5, "PEPEUSD": .00001, "POPCATUSD": .5, "USDCUSD": 1.0}
ALT = {v["altname"]: k for k, v in PAIRS.items()}


class FakeKraken:
    def __init__(self):
        self.bal = {"ZUSD": 1000.0, "XETH": 2.0, "USDC": 50.0, "SOL.S": 10.0}   # the user's own ETH, stablecoins, staked SOL
        self.orders: dict = {}
        self.calls: list = []
        self.key_ok = True

    def __call__(self, url, data=None, headers=None, timeout=15):
        path = urllib.parse.urlparse(url).path
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        form = dict(urllib.parse.parse_qsl(data.decode())) if data else {}
        self.calls.append((path, form or q))
        if path.startswith("/0/private/"):
            assert headers["API-Key"] == "KEY" and headers["API-Sign"] == kraken.sign(path, form, "c2VjcmV0")
            if not self.key_ok:
                return {"error": ["EAPI:Invalid key"]}
        r = getattr(self, path.split("/")[-1])(form or q)
        return {"error": [], "result": r}

    # public
    def AssetPairs(self, q): return PAIRS
    CHANGE = {}   # today's move per pair key (default +2%)
    def Ticker(self, q):
        out = {}
        keys = [ALT[a] for a in q["pair"].split(",")] if q.get("pair") else [k for k in PRICE]
        for k in keys:
            p = PRICE[k]; o = p / (1 + self.CHANGE.get(k, .02))
            out[k] = {"c": [str(p), "1"], "o": str(o), "h": [str(p * 1.01), "0"], "l": [str(p * .97), "0"],
                      "v": ["1", str(1e9 / max(p, 1e-9) if k != "SOLUSD" else 10)], "p": [str(p), str(p)]}
        return out
    def OHLC(self, q):
        k = ALT[q["pair"]]; p = PRICE[k]
        rows = [[1700000000 + i * 86400, str(p), str(p * 1.02), str(p * .98), str(p * (1 + (i % 5 - 2) / 100)), str(p), "123.4", 99] for i in range(300)]
        return {k: rows, "last": 1}
    # private
    def Balance(self, f): return {k: f"{v:.8f}" for k, v in self.bal.items()}
    def TradeBalance(self, f):
        tot = self.bal["ZUSD"] + self.bal.get("USDC", 0) + sum(self.bal.get(PAIRS[k]["base"], 0) * PRICE[k] for k in PRICE if k != "USDCUSD")
        return {"eb": f"{tot:.4f}"}
    RESTRICTED = set()
    def AddOrder(self, f):
        if f["pair"] in self.RESTRICTED:
            raise kraken.KrakenError(f"EAccount:Invalid permissions:{f['pair'][:-3]} trading restricted for US:XX.")
        k = ALT[f["pair"]]; base = PAIRS[k]["base"]; vol = float(f["volume"]); px = PRICE[k]
        if f["type"] == "buy":
            self.bal["ZUSD"] -= vol * px * 1.004; self.bal[base] = self.bal.get(base, 0) + vol
        else:
            assert self.bal.get(base, 0) >= vol - 1e-12, "sold more than held"
            self.bal[base] -= vol; self.bal["ZUSD"] += vol * px * .996
        tx = f"O{len(self.orders) + 1}"
        self.orders[tx] = {"status": "closed", "price": str(px), "vol_exec": f["volume"], "closetm": len(self.orders), "userref": int(f.get("userref", 0)),
                           "descr": {"pair": f["pair"], "type": f["type"]}}
        return {"txid": [tx], "descr": {"order": "x"}}
    def QueryOrders(self, f): return {f["txid"]: self.orders[f["txid"]]}
    def ClosedOrders(self, f):
        mine = {k: o for k, o in self.orders.items() if o["userref"] == int(f["userref"])}
        return {"closed": mine if int(f.get("ofs", 0)) == 0 else {}, "count": len(mine)}


@pytest.fixture
def fake(monkeypatch):
    f = FakeKraken()
    monkeypatch.setattr(kraken, "_http", f)
    monkeypatch.setattr(kraken.time, "sleep", lambda s: None)
    kraken._pairs.update(at=0.0, by_sym={}, by_base={})
    return f


def test_signature_matches_krakens_published_example():
    data = {"nonce": 1616492376594, "ordertype": "limit", "pair": "XBTUSD", "price": 37500, "type": "buy", "volume": 1.25}
    secret = "kQH5HW/8p1uGOVjbgWA7FunAmGO8lsSUXNsu3eow76sz84Q18fWxnyRzBHCd3pd5nE9qa99HAZtuZuj6F1huXg=="
    assert kraken.sign("/0/private/AddOrder", data, secret) == "4/dpxb3iT4tp/ZCVEwSnEsLxx0bqyhLpdfOpc6fn7OR8+UClSV5n9E6aSS8MPtnRfp32bAb0nmbRn6H8ndwLUQ=="


def test_coin_names_and_prices(fake):
    ps = kraken.pairs()
    assert {"BTC/USD", "ETH/USD", "DOGE/USD", "SOL/USD"} <= set(ps) and "BTC/EUR" not in ps
    assert ps["BTC/USD"]["alt"] == "XBTUSD" and kraken.symbol_for_asset("XXDG") == "DOGE/USD"
    bars = kraken.KrakenData(260).get_bars(["BTC/USD", "SOL/USD", "NOPE/USD"])
    assert set(bars) == {"BTC/USD", "SOL/USD"} and len(bars["BTC/USD"]) == 260
    assert bars["BTC/USD"]["close"].iloc[-1] == 90_000.0          # today's bar is the live price
    assert list(bars["BTC/USD"].columns) == ["close", "high", "low", "volume"]


def make(tmp_path, fake):
    from bot.bots import ExecutionBot
    cfg = load_config("config.yaml")
    cfg.root, cfg.mode, cfg.desk, cfg.broker = tmp_path, "live", "crypto", "kraken"
    cfg.kraken_key, cfg.kraken_secret = "KEY", "c2VjcmV0"
    cfg.risk.update(max_capital=500)
    cfg.playbook = {**cfg.playbook, "approve_trades": False}
    return ExecutionBot(cfg)


def test_buys_and_sells_only_its_own_coins(tmp_path, fake):
    ex = make(tmp_path, fake)
    assert ex.positions() == {}                    # the user's ETH, USDC and staked SOL are not the bot's
    assert ex.broker.equity() == 1000.0            # the bot's money: dollars + coins it bought
    msg = ex.handle_signal(Signal("BTC/USD", "buy", 90_000.0, "test"), approved=True, ai_done=True)
    assert msg == "Buy BTC/USD sent.", msg
    path, form = [c for c in fake.calls if c[0] == "/0/private/AddOrder"][0]
    assert form["ordertype"] == "market" and form["type"] == "buy" and form["pair"] == "XBTUSD" and form["userref"] == str(kraken.BOT_REF)
    assert len(form["volume"].split(".")[1]) == 8
    pos = ex.positions()
    assert set(pos) == {"BTC/USD"} and pos["BTC/USD"].avg_entry == 90_000.0 and pos["BTC/USD"].day_pl > 0
    json.dumps(ex.snapshot())
    assert ex.broker_info()["broker"] == "Kraken"
    with pytest.raises(kraken.KrakenError):        # never sells the user's own ETH
        ex.broker.market_order("ETH/USD", 1, "sell", 3000)
    assert fake.bal["XETH"] == 2.0
    msg = ex.handle_signal(Signal("BTC/USD", "sell", 90_000.0, "stop-loss test"))
    assert msg == "Sell BTC/USD sent." and ex.positions() == {} and fake.bal["XXBT"] < 1e-12


def test_remembers_its_coins_after_a_restart_without_a_disk(tmp_path, fake):
    b = kraken.KrakenBroker("KEY", "c2VjcmV0", tmp_path)
    b.market_order("SOL/USD", 2, "buy", 150)
    b.market_order("BTC/USD", .001, "buy", 90_000)
    b.market_order("SOL/USD", .5, "sell", 150)
    (tmp_path / "kraken_bot_coins.json").unlink()   # Render restarted: the file is gone
    fresh = kraken.KrakenBroker("KEY", "c2VjcmV0", tmp_path)
    pos = fresh.get_positions()
    assert set(pos) == {"SOL/USD", "BTC/USD"} and abs(pos["SOL/USD"].qty - 1.5) < 1e-9


def test_order_size_rules(tmp_path, fake):
    b = kraken.KrakenBroker("KEY", "c2VjcmV0", tmp_path)
    assert b.tradable_qty("BTC/USD", 0.00001) == 0      # under Kraken's minimum
    assert b.tradable_qty("BTC/USD", 0.0123456789) == 0.01234567
    assert b.tradable_qty("NOPE/USD", 5) == 0


def test_setup_checks(tmp_path, fake, monkeypatch):
    from bot.crypto import desk_config
    monkeypatch.setenv("CRYPTO_BROKER", "kraken")
    cfg = load_config("config.yaml"); cfg.root = tmp_path
    cfg.mode = "paper"
    c = desk_config(cfg)
    assert c.mode == "sim" and "KRAKEN_API_KEY" in c.issues[0]
    monkeypatch.setenv("KRAKEN_API_KEY", "KEY"); monkeypatch.setenv("KRAKEN_API_SECRET", "c2VjcmV0")
    c = desk_config(cfg)
    assert c.mode == "sim" and "no practice account" in c.issues[0]
    cfg.mode = "live"
    monkeypatch.delenv("CRYPTO_MAX_CAPITAL", raising=False)
    cfg.crypto["max_capital"] = None
    c = desk_config(cfg)
    assert c.mode == "sim" and "CRYPTO_MAX_CAPITAL" in c.issues[0]
    monkeypatch.setenv("CRYPTO_MAX_CAPITAL", "300")
    c = desk_config(cfg)
    assert c.mode == "live" and c.broker == "kraken" and not c.issues
    fake.key_ok = False
    c = desk_config(cfg)
    assert c.mode == "sim" and "key or secret is wrong" in c.issues[0]


def test_phone_test_trade_buys_10_dollars_and_sells_it_back(tmp_path, fake, monkeypatch):
    import threading
    ex = make(tmp_path, fake)
    later = []
    monkeypatch.setattr(threading, "Timer", lambda secs, fn, args=(): type("T", (), {"start": lambda self: later.append((fn, args))})())
    msg = ex.test_trade()
    assert msg.startswith("Bought") and "sells back automatically" in msg, msg
    buy = [f for p, f in fake.calls if p == "/0/private/AddOrder"][0]
    assert buy["type"] == "buy" and buy["pair"] == "XBTUSD" and 9.5 < float(buy["volume"]) * 90_000 < 10.01
    assert "BTC/USD" in ex.positions()
    assert ex.test_trade().startswith("One test trade every 10 minutes")
    fn, args = later[0]; fn(*args)                       # a minute later
    sell = [f for p, f in fake.calls if p == "/0/private/AddOrder"][1]
    assert sell["type"] == "sell" and ex.positions() == {} and fake.bal["XETH"] == 2.0   # the user's own ETH untouched
    assert ex.recent_trades[0]["action"] == "sell" and ex.recent_trades[1]["action"] == "buy"
    assert "Buying and selling both work" in ex.notices[0]["text"]


def test_test_trade_explains_when_not_on_kraken(tmp_path):
    from bot.bots import ExecutionBot
    cfg = load_config("config.yaml"); cfg.root, cfg.mode, cfg.desk = tmp_path, "sim", "crypto"
    assert "CRYPTO_BROKER=kraken" in ExecutionBot(cfg).test_trade()


def crypto_rules(ex):
    from bot.risk import RiskManager
    c = load_config("config.yaml").crypto
    ex.cfg.risk.update(c["risk"]); ex.cfg.risk["max_capital"] = 500
    ex.pb.update(c["playbook"]); ex.pb.update(entry_window=False, approve_trades=False)
    ex.risk = RiskManager(ex.cfg.risk)
    return ex


def meme_sig(sym, px):
    plan = {"stop": px * .9, "target": px * 1.15, "risk_per_share": px * .1, "max_days": 10, "entry": px, "risk_on": False, "mom_rank": .9}
    return Signal(sym, "buy", px, "test", plan=plan, odds={"target_first": .5, "stop_first": .3, "n": 100})


def test_meme_mode_buys_only_solana_memes_even_in_a_downtrend(tmp_path, fake):
    ex = crypto_rules(make(tmp_path, fake))
    blocked = ex.handle_signal(meme_sig("BONK/USD", .00002), approved=True, ai_done=True)
    assert "Market trend" in blocked                      # normal rules: no buys while Bitcoin falls
    assert "Meme mode on" in ex.set_meme_mode(True)
    assert ex.handle_signal(meme_sig("SOL/USD", 150.0), approved=True, ai_done=True) == "Meme mode: only Solana meme coins are bought."
    assert ex.handle_signal(meme_sig("DOGE/USD", .2), approved=True, ai_done=True) == "Meme mode: only Solana meme coins are bought."
    assert ex.handle_signal(meme_sig("BONK/USD", .00002), approved=True, ai_done=True) == "Buy BONK/USD sent."
    assert ex.snapshot()["playbook"]["meme_mode"] is True
    again = make(tmp_path, fake)                          # survives a restart
    assert again.meme_mode is True
    again.set_meme_mode(False)
    assert make(tmp_path, fake).meme_mode is False


# ---- whale watch (Birdeye stand-in) ----
def birdeye(traders_by_mint, names=None, status=200):
    import urllib.error
    def http(url, headers, timeout=15):
        assert headers["X-API-KEY"] == "BKEY" and headers["x-chain"] == "solana"
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(url).query))
        if status != 200:
            raise urllib.error.HTTPError(url, status, "Unauthorized", {}, None)
        if "meta-data" in url:
            return {"success": True, "data": {"address": q["address"], "symbol": (names or {}).get(q["address"], "?")}}
        assert q["time_frame"] == "24h" and q["sort_by"] == "volume"
        return {"success": True, "data": {"items": traders_by_mint.get(q["address"], [])}}
    return http


def whale(buy, sell, tags=None):
    return {"owner": "W", "volumeBuy": buy, "volumeSell": sell, "tags": tags or []}


def test_whales_buying_selling_and_bots_ignored():
    from bot.whales import judge, read_traders
    buying = read_traders({"success": True, "data": {"items": [whale(90, 10)] * 6 + [whale(5, 50)] * 2 + [whale(10**9, 0, ["arbitrage-bot"])]}})
    j = judge(buying)
    assert j["state"] == "buying" and j["whales"] == 8 and j["buyers"] == 6      # the tagged bot is left out
    assert judge(read_traders({"data": {"items": [whale(10, 90)] * 5}}))["state"] == "selling"
    assert judge(read_traders({"data": {"items": [whale(50, 50)] * 5}}))["state"] == "mixed"
    assert judge([])["state"] == "unknown"
    with pytest.raises(RuntimeError):
        read_traders({"success": False, "message": "Your plan doesn't include this API"})


def test_meme_mode_follows_the_whales(tmp_path, fake, monkeypatch):
    from bot import whales as wh
    monkeypatch.setattr(wh.time, "sleep", lambda s: None)
    monkeypatch.setenv("BIRDEYE_API_KEY", "BKEY")
    bonk = wh.SOLANA_MEMES["BONK"]
    traders = {bonk: [whale(5, 50)] * 6}                   # whales dumping BONK
    monkeypatch.setattr(wh, "_http", birdeye(traders))
    monkeypatch.setattr(wh.WhaleWatch, "start", lambda self: None)   # refreshed by hand below, no background thread
    ex = crypto_rules(make(tmp_path, fake))
    ex.set_meme_mode(True)
    ex.whales.refresh()
    msg = ex.handle_signal(meme_sig("BONK/USD", .00002), approved=True, ai_done=True)
    assert "Whales" in msg and "selling" in msg, msg     # no buying while whales sell
    traders[bonk] = [whale(90, 10)] * 6                    # whales start buying
    ex.whales.refresh()
    assert ex.handle_signal(meme_sig("BONK/USD", .00002), approved=True, ai_done=True) == "Buy BONK/USD sent."
    assert "BONK/USD" in ex.positions()
    traders[bonk] = [whale(5, 80)] * 6                     # whales dump: the bot sells early
    ex.whales.refresh()
    ex.risk_sweep()
    assert "BONK/USD" not in ex.positions() and ex.recent_trades[0]["reason"] == "whales are selling"
    snap = ex.snapshot()["whales"]
    assert snap["on"] and any(c["coin"] == "BONK" and c["state"] == "selling" for c in snap["coins"])


def test_unconfirmed_coin_addresses_are_skipped_and_bad_keys_explained(monkeypatch):
    from bot import whales as wh
    monkeypatch.setattr(wh.time, "sleep", lambda s: None)
    pengu = wh.SOLANA_MEMES["PENGU"]
    monkeypatch.setattr(wh, "_http", birdeye({pengu: [whale(90, 10)] * 6}, names={pengu: "NOTPENGU"}))
    w = wh.WhaleWatch("BKEY", {"PENGU": pengu, "BONK": wh.SOLANA_MEMES["BONK"]})
    w.refresh()
    assert "couldn't be confirmed" in w.signal("PENGU/USD")["why"]      # address didn't match: never followed
    monkeypatch.setattr(wh, "_http", birdeye({}, status=401))
    w2 = wh.WhaleWatch("BKEY", {"BONK": wh.SOLANA_MEMES["BONK"]})
    w2.refresh()
    assert w2.signal("BONK/USD")["state"] == "unknown" and "BIRDEYE_API_KEY" in w2.snapshot()["error"]


def test_no_limits_with_approve_mode_waits_for_your_tap(tmp_path, fake):
    ex = crypto_rules(make(tmp_path, fake))
    ex.set_no_limits(True); ex.approve_mode = True
    assert ex.handle_signal(meme_sig("BONK/USD", .00002)) is None and len(ex.tickets) == 1
    tid = next(iter(ex.tickets))
    ex.decide_ticket(tid, True)
    assert "BONK/USD" in ex.positions()



def test_switches_come_back_after_a_restart_without_a_disk(tmp_path, fake, monkeypatch):
    monkeypatch.setenv("CRYPTO_MEME_MODE", "on"); monkeypatch.setenv("CRYPTO_NO_LIMITS", "on")
    ex = make(tmp_path, fake)
    assert ex.meme_mode and ex.no_limits



def test_no_limits_buys_any_meme_coin_it_can_afford_no_cap(tmp_path, fake):
    fake.bal["ZUSD"] = 10_000
    ex = crypto_rules(make(tmp_path, fake))
    bad = meme_sig("BONK/USD", .00002)
    bad.plan.update(risk_on=False, mom_rank=.01, stretch_atr=9, rsi=95, day_change=.5)   # fails every normal check
    bad.odds = {"target_first": .05, "stop_first": .9, "n": 100}
    assert "Blocked" in ex.handle_signal(bad, approved=True, ai_done=True)
    assert "No limits on" in ex.set_no_limits(True) and ex.meme_mode
    assert ex.handle_signal(meme_sig("SOL/USD", 150.0)) == "Buy SOL/USD sent."     # every coin, not only memes
    for sym, px in [("BONK/USD", .00002), ("DOGE/USD", .2), ("WIF/USD", 1.5), ("PEPE/USD", .00001), ("POPCAT/USD", .5)]:
        assert ex.handle_signal(meme_sig(sym, px)) == f"Buy {sym} sent."             # no cap on how many
    assert len(ex.positions()) == 6 and ex.broker.cash_available() >= 0
    again = make(tmp_path, fake)
    assert again.no_limits and again.meme_mode
    ex.set_meme_mode(False)
    assert not ex.no_limits


def test_no_limits_buys_the_minimum_when_money_is_short(tmp_path, fake):
    """About $24, like the live account: buys max(30% slice, Kraken's minimum) and explains what it can't afford."""
    fake.bal.update(ZUSD=24.0, XETH=0.0)
    ex = crypto_rules(make(tmp_path, fake)); ex.set_no_limits(True)
    assert ex.handle_signal(meme_sig("WIF/USD", 1.5)) == "Buy WIF/USD sent."
    wif = ex.positions()["WIF/USD"].qty * 1.5
    assert 6 <= wif <= 7.5                                                       # max(30% slice, minimum)
    pepe = ex.handle_signal(meme_sig("PEPE/USD", .00001))                         # minimum $20.60, about $16 left
    assert pepe.startswith("Can't afford PEPE/USD: its minimum order is about $20.60"), pepe
    assert ex.handle_signal(meme_sig("POPCAT/USD", .5)) == "Buy POPCAT/USD sent."  # $1.50 minimum: fine
    assert ex.broker.cash_available() >= 0


def test_hunter_buys_any_coin_every_2_minutes_until_the_money_runs_out(tmp_path, fake):
    fake.CHANGE = {"XDGUSD": .25, "XETHZUSD": .5, "BONKUSD": -.05, "WIFUSD": .1, "POPCATUSD": .03, "PEPEUSD": .2}
    fake.bal.update(ZUSD=24.0, XETH=0.0)
    ms = kraken.movers()
    assert all(m["symbol"] != "USDC/USD" for m in ms) and any(m["symbol"] == "SOL/USD" for m in kraken.movers(min_volume_usd=0))
    ex = crypto_rules(make(tmp_path, fake))
    assert ex.hunt() is None                                   # off unless No limits is on
    ex.set_no_limits(True)
    first = ex.hunt()
    assert "Buy ETH/USD sent." in first, first                 # biggest move today on the whole exchange (+50%)
    assert ex.hunt() is None                                   # waits 2 minutes
    bought = ["ETH/USD"]
    for _ in range(6):
        ex._last_hunt = 0
        r = ex.hunt()
        if "Buy" not in r:
            break
        bought.append(r.split("Buy ")[1].split(" sent")[0])
    assert bought[:3] == ["ETH/USD", "DOGE/USD", "WIF/USD"]   # next biggest moves, while $24 lasts
    assert set(ex.positions()) == set(bought) and len(bought) >= 3 and ex.broker.cash_available() >= 0
    h = ex.snapshot()["hunter"]
    assert not h["ok"] and h["result"] in ("nothing affordable this round", "already holding every coin it can find")
    assert ex.notices[0]["text"].startswith("Hunter:")



def test_coins_the_exchange_refuses_are_skipped_for_a_day(tmp_path, fake):
    fake.CHANGE = {"XDGUSD": .30, "WIFUSD": .10}
    fake.RESTRICTED = {"XDGUSD"}                              # like MIRA on the live account: not allowed in this state
    fake.bal["ZUSD"] = 100
    ex = crypto_rules(make(tmp_path, fake)); ex.set_no_limits(True)
    r = ex.hunt()
    assert "Buy WIF/USD sent." in r, r                       # DOGE refused -> next coin bought in the same round
    assert ex.restricted("DOGE/USD")
    assert "isn't allowed" in ex.handle_signal(meme_sig("DOGE/USD", .2))
    doge_tries = lambda: sum(1 for p, f in fake.calls if p == "/0/private/AddOrder" and f.get("pair") == "XDGUSD")
    assert doge_tries() == 1
    ex._last_hunt = 0; ex.hunt()
    assert doge_tries() == 1                                 # not tried again
