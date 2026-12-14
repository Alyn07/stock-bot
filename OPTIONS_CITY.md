# Options City

Five Python bots that day trade SPY, QQQ and IWM options on **Charles Schwab**, shown as a neon 3D city.
Each bot is a tower. Its beam charges green while it leans toward a call and red while it leans
toward a put, then fires when the setup is there. Click a tower to go inside: the bot sits at its
desk with the Signal Scanner, the 1-minute chart and its earnings. The vault in front adds up
everyone's pay; tap it for payroll.

```bash
pip install -r requirements.txt
python -m city                 # http://localhost:8080
python -m pytest -q            # all tests: this app's and the original bot's
```

| Mode | What happens | Turned on by |
| --- | --- | --- |
| SIM | simulated market (made-up prices, labeled on screen), no orders | no Schwab app set up, or not signed in |
| PAPER | real Schwab quotes, fills simulated by the bot, **no orders sent** | Schwab signed in, `BOT_MODE` not `live` |
| **LIVE** | **real orders on your Schwab account** | Schwab signed in + `BOT_MODE=live` + `CONFIRM_LIVE_TRADING=yes` + `MAX_CAPITAL` |

Schwab has no paper account, which is why PAPER is simulated fills on real quotes. If any of the three
live settings is missing, it falls back to PAPER and the badge says so. In LIVE mode the page opens
straight to today, and it won't start without `DASHBOARD_PASSWORD`.

## Setting up real-money trading (on Railway)

The repo has a `railway.toml`, so Railway knows how to build and start the city.

**1. Create the service**
1. Go to **railway.com**, sign in with GitHub, and pick a plan (Hobby is about $5/month plus usage).
2. Click **New Project** → **Deploy from GitHub repo** → **stock-bot**. If Railway asks, allow it to
   see the repo.
3. Railway starts building right away. If you're asked for a branch, choose **main**.

**2. Add a volume** (keeps the Schwab sign-in and open positions across restarts)
1. In the project, right-click the service (or use **+ Create** / **⌘K**) → **Add Volume**.
2. Set the **Mount path** to `/app/state`.

**3. Get a web address**
1. Open the service → **Settings** → **Networking** → **Generate Domain**.
2. You get something like `https://stock-bot-production-abcd.up.railway.app`.

**4. Add the callback URL to your Schwab app**
1. At developer.schwab.com, open **Dashboard** → **Apps** → your app → **Modify**.
2. Add `https://<your railway address>/schwab/callback` to **Callback URL**. Keep the old URL, separated
   by a comma, or make a second app if it won't take two.
3. Wait for **Ready for use**, and note the **App Key** and **Secret**.

**5. Set the variables.** Open the service → **Variables** → **+ New Variable** (or **Raw Editor** to
paste them all):

```
BOT_MODE=live
SCHWAB_APP_KEY=<your App Key>
SCHWAB_APP_SECRET=<your Secret>
SCHWAB_CALLBACK_URL=https://<your railway address>/schwab/callback
DASHBOARD_PASSWORD=<a long password you make up>
MAX_CAPITAL=500
CONFIRM_LIVE_TRADING=yes
```

Railway redeploys on its own when you save.

**6. Connect Schwab**
1. Open your Railway address and sign in as `bot` with your `DASHBOARD_PASSWORD`.
2. Press **CONNECT SCHWAB**, log in at Schwab, pick the account, and click **Allow**.
3. The badge turns red **LIVE**. If it says PAPER, hover over it to see which setting is missing.

Schwab makes you sign in again every 7 days. The button comes back as
"RECONNECT SCHWAB · 1.2d left" before it runs out.

**Options approval:** the Schwab account needs options trading approved for buying calls and puts.

**STOP ALL** (red button, top right) sells every position the bots hold and stops them until the next
trading day, even across restarts. Positions you opened yourself are never touched.

## Things that will bite you with real money

- **The $25,000 rule.** In a margin account under $25k, a 4th day trade within 5 business days gets
  the account restricted. These bots day trade several times a day. Under $25k, either use a cash
  account (no day-trade limit, but each trade's money is locked until it settles the next day) or turn
  it down: fewer workers and `max_trades_per_day: 1` in `city/city.yaml`.
- **Start small.** `MAX_CAPITAL` caps the money in options at once across all five bots. Begin low, for
  example $500–$1,000, and raise it only after a few weeks of real results.
- **The replay isn't a promise.** Research on retail 0DTE traders finds they lose money on average
  (sources below). Same-day options lose value fast, and the bid/ask spread is a big slice of a cheap
  option. Watch the real results, not the replay.
- **The bots only sell what they bought.** If the service is down at 3:50 pm, a 0DTE position can expire.
  Railway keeps it running and positions are saved, but check the Schwab app on days you know
  something went wrong.

## The five workers

| Tower | Symbol | Strategy | Expiry |
| --- | --- | --- | --- |
| ★ QQQ (center, crosshair) | QQQ | Opening range breakout | same day (0DTE) |
| QQQ OG | QQQ | OG, stricter entry, wider trail | next day |
| QQQ TREND | QQQ | Trending | 0DTE |
| SPY | SPY | OG | 0DTE |
| IWM | IWM | Trending | 0DTE |

All of it is in `city/city.yaml`: symbols, strategies, sizes, stops, filters and the profit lock.

### The strategies
- **OG (EMA50 cross).** Fires a call when a 1-minute bar closes back above the 50-minute EMA, or a put
  below it. Only when price agrees with VWAP, the bar is a real move (a quarter of an ATR), and the EMA
  hasn't been crossed in the last 8 minutes (chop).
- **Trending.** Needs the 9 > 21 > 50 EMA stack sloping one way and price on the right side of VWAP.
  Then it waits for a pullback to the 21 EMA and fires when price takes back the 9 EMA.
- **Opening range breakout (ORB).** Marks the high and low of the first 15 minutes. Fires when a bar
  closes outside that range on the right side of VWAP, if the range was a normal size, until noon.

### Filters every entry must pass (from what other traders found)
- **Volume:** the entry bar trades at least 1.2x the average of the 20 bars before it.
- **Bigger trend:** price is on the same side of the 100-minute EMA (about a 20 EMA on 5-minute bars).
- **VWAP not flat:** a flat VWAP means the market is going sideways.
- **No lunch chop:** no new trades from 11:30 to 1:15 pm ET. Moves at the open are much bigger than
  midday ones.

Each filter can be turned off per worker (`min_volume_ratio: 0`, `trend_filter: false`, ...).

### Exits
- **Stop:** sells if the option drops 22% ("stopped out").
- **Trail:** once up 15%, sells when it falls 12% from its best ("rode the trail").
- **Signal flipped:** sells if price crosses back through the EMA50 by half an ATR.
- **Time stop** after 90 minutes. Everything is closed by 3:50 pm ET.
- **Orders:** buys are limit orders at the ask, cancelled if not filled in 10 seconds. It won't buy an
  option whose bid/ask spread is wider than 12%. Sells try a limit at the bid for 8 seconds, then sell
  what's left at market, so the exit always happens.

### Profit lock
Each worker stops for the day at its `daily_target` profit, its `daily_max_loss`, or after
`max_trades_per_day`. The whole city stops at `city_daily_target` or `city_daily_max_loss`. Set
`city_daily_max_loss` to what you're OK losing in a day.

## Replays

**REPLAY** plays past days sped up, like the video. With Schwab signed in it uses real Schwab 1-minute
bars. Schwab keeps no history of option prices, so replay option prices come from Black-Scholes on the
underlying. Fills are modeled (buys pay the ask, sells hit the bid, plus fees), so real fills can be
worse. Nothing is tuned to make the replay look good; expect red days. Judge filter and setting
changes on real-bar replays, not the simulated market, which is random by design.

## What other traders are doing (research, Dec 2026)

- **Opening range breakout** was the one 0DTE strategy that held up in an AI-assisted backtest of
  several (42.5% wins, small sample, single author). [Options Cafe][oc]
- **VWAP + EMA agreement, volume floors, higher-timeframe trend and skipping midday** recur across
  scalping write-ups. Most win-rate figures there are unverified. [chartinglens][cl] · [NYC Servers][nyc]
- **Selling premium with a regime filter** (positive-gamma days) had the strongest backtests in one
  17,100-strategy test, but at full spreads many setups lost money. It needs spreads and margin, so it
  isn't built here. [17,100 strategies][st]
- **Retail 0DTE buyers lose money on average:** about 4.6% per trade in one 2025 paper. An SEC staff study
  found customers using limit orders had low trading costs, so the losses mostly aren't spreads. That's
  why this bot uses limit orders. [LSU paper][lsu] · [SEC staff][sec] · [HKUST][hk]
- **Schwab's API** has no paper trading and no historical option prices, and wrappers report about
  120 requests a minute. [schwab-py][sp] · [schwabdev][sd]

[oc]: https://options.cafe/blog/how-i-used-ai-to-build-and-backtest-a-0dte-options-strategy/
[cl]: https://chartinglens.com/blog/scalping-trading-strategy
[nyc]: https://newyorkcityservers.com/blog/best-scalping-strategies-1-minute
[st]: https://medium.com/@diseasex/we-tested-17-100-option-selling-strategies-on-spy-and-qqq-53b60a640287
[lsu]: https://www.lsu.edu/business/files/event-files/2025-finance-mardi-gras/retail_option_trading_v2.pdf
[sec]: https://www.sec.gov/files/dera-hope-reasonable-prc-2503.pdf
[hk]: https://bm.hkust.edu.hk/bizinsight/2026/04/are-0dte-options-mispriced
[sp]: https://schwab-py.readthedocs.io/en/latest/order-templates.html
[sd]: https://docsearch.algolia.com/mcp/docs/repo/tylerebowers/schwabdev

## Files

```
city/
  city.yaml       workers, strategies, filters and limits
  indicators.py   EMA, VWAP, ATR, volume, opening range on 1-minute bars
  strategies.py   OG, Trending, ORB and the shared filters
  worker.py       one bot: charge, fire, stop, trail, profit lock
  options.py      contracts, Black-Scholes, modeled fills
  schwab.py       Schwab bars, chains, quotes and option orders
  market.py       sessions and the simulated market
  replay.py       runs the workers through past days
  live.py         today's trading, STOP ALL, restart safety
  server.py       web server: /api/status, /api/replay, /api/live, /api/stop-all, /schwab/connect
  static/         the 3D city (three.js bundled in vendor/, MIT license)
tests/test_city.py   includes a fake Schwab that answers like the real API
railway.toml         how Railway builds and starts it
```
