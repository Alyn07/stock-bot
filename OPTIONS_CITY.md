# Options City

Five Python bots that day trade SPY, QQQ and IWM options, shown as a neon 3D city.
Each bot is a tower. Its beam charges green while it leans toward a call and red while it leans
toward a put, then fires when the setup is there. Click a tower to go inside: the bot sits at its
desk with the Signal Scanner, the 1-minute chart and its earnings. The vault in front adds up
everyone's pay; tap it for payroll.

```bash
pip install -r requirements.txt
python -m city                 # http://localhost:8080
python -m pytest -q            # 100 tests, this app's and the original bot's
```

With no Alpaca keys it runs a **simulated market** (made-up prices, clearly labeled) so you can see
everything work. With keys it replays **real 1-minute bars** and paper trades for real on Alpaca's
paper account.

## The five workers

| Tower | Symbol | Strategy | Expiry |
| --- | --- | --- | --- |
| ★ QQQ (center, crosshair) | QQQ | OG | same day (0DTE) |
| QQQ OG | QQQ | OG, stricter entry, wider trail | next day |
| QQQ TREND | QQQ | Trending | 0DTE |
| SPY | SPY | OG | 0DTE |
| IWM | IWM | Trending | 0DTE |

All of it is in `city/city.yaml`: symbols, strategies, sizes, stops, the profit lock. Change a
number, restart, and replay to see what it does.

### The two strategies

**OG (EMA50 cross).** It watches the 50-minute EMA on the 1-minute chart. The scanner shows how far
price is from it in ATRs ("EMA50 cross ▲ CALL · 2.32 ATR away"), and the charge rises as price gets
closer. It fires a call when a 1-minute bar closes back above the EMA, or a put when it closes below,
but only when:
- price is on the same side of VWAP,
- the bar that crossed is at least a quarter of an ATR (a real move, not a twitch),
- the EMA hasn't been crossed in the last 8 minutes (that filters out chop),
- the EMA isn't sloping hard the other way.

**Trending.** It needs the 9 > 21 > 50 EMA stack sloping one way, with price on the right side of
VWAP. Then it waits for a pullback to the 21 EMA and fires when price takes back the 9 EMA and the
previous bar's high (or low, for puts).

### Exits ("rode the trail")
- **Stop:** sold if the option drops 22% from what was paid ("stopped out").
- **Trail:** once the option is up 15%, it's sold when it falls 12% from its best price ("rode the trail").
- **Signal flipped:** sold if price crosses back through the EMA50 by half an ATR.
- **Time stop** after 90 minutes. Everything is closed by 3:50 pm ET ("closed at the bell").

### Profit lock
Each worker stops for the day once it's up its `daily_target` (or down its `daily_max_loss`, or
after `max_trades_per_day`). The whole city stops once it's up `city_daily_target` or down
`city_daily_max_loss`.

### Sizing
Contracts = `risk_per_trade` ÷ (premium × 100 × stop %), capped by `max_contracts` and
`max_position`. So at a $300 risk and a $3.00 option: 300 ÷ (3.00 × 100 × 0.22) = 4 contracts.

## Replay vs paper vs live

| Mode | What it trades | How to turn it on |
| --- | --- | --- |
| SIM | nothing: simulated prices | default with no keys |
| PAPER | Alpaca **paper** account, fake money, real quotes | set `ALPACA_API_KEY` + `ALPACA_SECRET_KEY` (paper keys) |
| LIVE | **real money** | `BOT_MODE=live` **and** `CONFIRM_LIVE_TRADING=yes` **and** `MAX_CAPITAL`, with live keys |

Live needs all three switches on purpose; miss one and it stays on paper. `MAX_CAPITAL` caps the
premium held across all five bots at once.

**The REPLAY button** plays past days sped up, like the video. **The LIVE button** (paper or live
mode only) shows today as it trades: the same towers, driven by real orders.

How replays work, honestly:
- Prices are real 1-minute bars (Alpaca's free IEX feed) when keys are set.
- Option prices come from **real historical option bars** when Alpaca has them for that contract,
  otherwise from Black-Scholes on the underlying. The payroll screen says what share was real.
- Fills are modeled: buys pay the ask, sells hit the bid, plus fees. Real fills can be worse.
- Nothing is tuned to make the replay look good. Expect red days. A replay that's green every day is
  usually tuned to the days it was tested on, and won't hold up going forward.

How live and paper orders work:
- The bot looks up the real contract nearest the strike and expiry it wants.
- Buys are limit orders at the ask, cancelled if not filled within 10 seconds. It refuses any option
  whose bid/ask spread is wider than 12%.
- Sells are market orders.
- After a restart, the bot picks its own open positions back up from `state/`. Positions you opened
  yourself are never touched.
- Every trade is logged to `state/city_trades.jsonl`.

## Before trading real money

1. **Pattern day trader rule.** In a margin account under $25,000, more than 3 day trades in 5
   business days gets the account flagged, and Alpaca blocks the 4th. These bots day trade several
   times a day, so below $25k they'll hit that limit in the first day or two (paper accounts enforce
   it too). Either keep more than $25k in the account or turn the bots down (fewer workers,
   `max_trades_per_day: 1`).
2. **Options approval.** Buying calls and puts needs options trading enabled on the Alpaca account
   (Account → Configure → Options).
3. **Paper first.** Run on paper for a few weeks and compare it with the replay. If paper does much
   worse, the replay's modeled fills are too kind for these contracts.
4. **Small start.** Begin with a small `MAX_CAPITAL`. 0DTE options can go to zero within hours.

## Deploying on Render

`render.yaml` has an `options-city` service next to the existing `stock-bot`, using the same Docker
image and running `python -m city`. Adding it is a second paid service (Starter plus a 1 GB disk).
Open the Blueprint in Render, approve the new service, and set its environment: the Alpaca keys,
`DASHBOARD_PASSWORD` (sign in as `bot`), and the live switches only when you mean it.

## Files

```
city/
  city.yaml       workers, strategies and limits
  indicators.py   EMA, VWAP, ATR on 1-minute bars
  strategies.py   OG (EMA50 cross) and Trending
  worker.py       one bot: charge, fire, stop, trail, profit lock
  options.py      contracts, Black-Scholes, modeled fills
  market.py       Alpaca bars, real option bars, the simulated market
  replay.py       runs the workers through past days
  live.py         paper/live trading on Alpaca, with the safety rules
  server.py       web server and API (/api/status, /api/replay, /api/live)
  static/         the 3D city (three.js, bundled in vendor/, MIT license)
tests/test_city.py
```
