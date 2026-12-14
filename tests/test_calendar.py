from datetime import date

from bot.pnl_calendar import PnLCalendar


def test_days_trades_and_detail(tmp_path):
    cal = PnLCalendar(tmp_path / "cal.json")
    d1 = date(2026, 12, 10)
    cal.update(10_000, 10_000, d1)
    cal.update(10_250, 10_000, d1)
    cal.update(9_900, 10_000, d1)
    cal.update(10_120, 10_000, d1)
    s = cal.month_summary()["2026-12-10"]
    assert s["pnl"] == 120 and round(s["pct"], 2) == 1.2
    day = cal.days["2026-12-10"]
    assert day["high"] == 10_250 and day["low"] == 9_900
    cal.save()
    again = PnLCalendar(tmp_path / "cal.json")   # survives a restart
    assert again.month_summary()["2026-12-10"]["pnl"] == 120


def test_trades_count_wins_and_losses(tmp_path):
    cal = PnLCalendar(tmp_path / "cal.json")
    cal.on_trade({"symbol": "AAPL", "action": "buy", "qty": 2, "price": 100, "profit": None}, 10_000, 10_000)
    cal.on_trade({"symbol": "AAPL", "action": "sell", "qty": 2, "price": 110, "profit": 20.0}, 10_020, 10_000)
    cal.on_trade({"symbol": "MSFT", "action": "sell", "qty": 1, "price": 90, "profit": -5.0}, 10_015, 10_000)
    key = next(iter(cal.days))
    d = cal.detail(key)
    assert d["wins"] == 1 and d["losses"] == 1 and d["realized"] == 15
    assert d["best"]["symbol"] == "AAPL" and d["worst"]["symbol"] == "MSFT"
    assert d["by_symbol"][0] == ("AAPL", 20.0) or d["by_symbol"][0] == ["AAPL", 20.0]
    assert len(d["trades"]) == 3
    assert cal.detail("1999-01-01") is None
