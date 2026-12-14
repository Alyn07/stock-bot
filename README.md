# Multi-bot stock tracker and trader

> **New: [Options City](OPTIONS_CITY.md).** Five bots day trading SPY, QQQ and IWM options on Schwab, shown as a neon 3D city. Run it with `python -m city`.

Tracks **503 S&P 500 stocks** using several bots working in parallel, and trades them through Alpaca.

```
                 ┌─ scanner-0  (~63 stocks) ─┐
                 ├─ scanner-1  (~63 stocks) ─┤
 tickers.csv ───►├─ 8 bots in all           ─┼──► signals ──► EXECUTION BOT ──► broker
                 ├─ scanner-6  (~63 stocks) ─┤                (risk limits,
                 └─ scanner-7  (~63 stocks) ─┘                 stop-loss/take-profit,
                                                                trade log)
```

* **Scanner bots** (`num_scanner_bots`, default 8, one per planet): each runs in its own process, fetches prices for its share of the stocks, and sends buy/sell signals.
* **Execution bot** (1): the only bot that places orders, on purpose: one place checks every order against the cash, the spending cap and the day-trade limit, so two bots can never spend the same money. It checks every signal against the risk limits, so the scanners together can never go past them.

## Quick start

```bash
pip install -r requirements.txt
python -m pytest -q          # run the tests
python main.py               # no keys yet: SIM mode (fake prices, fake money); with keys: paper trading
```

Every trade is written to `logs/trades.csv`. Press Ctrl+C to stop.


## The playbook (what the bot checks before every buy)

Inspired by the free, MIT-licensed [day-trader-skill](https://github.com/Jakeschincariol/day-trader-skill),
rebuilt into this bot (it holds stocks for days, on daily bars):

| Part | What it does |
| --- | --- |
| Chart scanner | Looks for named setups: 20-day high breakout, bull flag, oversold bounce (plus the trend turn) |
| Exit planner | Sets the stop (under the pattern) and the target (1.5x the risk) before buying; out within 10 days; stop moves to break-even once up 1x the risk |
| Time Machine | Replays the next 10 days 10,000 times from the stock's own past days, plus every past time the setup fired; poor odds are blocked |
| Budget | Shares = most you're willing to lose on one trade (0.5% of your budget) / risk per share |
| Risk check | Max loss per trade, daily loss limit, trades per day, reward to risk, entry window. PASS or BLOCK, with the reason on your phone |
| Approve every buy | Optional: each buy waits on the phone for your tap (Plan tab, or `APPROVE_TRADES=yes`) |
| Alerts | With `NTFY_TOPIC` set: a push for every buy, sale and ticket waiting for you |
| News | Headlines for any stock you tap, tagged earnings / deal / analyst / guidance / legal (paper or live) |
| Congress trades | Stock trades disclosed by members of the House (public STOCK Act filings), on the Plan tab and in each stock |

All the settings are in `config.yaml` under `playbook:`. Not financial advice: the replays use the past and
can't see the future, and most people who trade often lose money.

### Research-backed rules and the backtester

From studying other bots (Freqtrade, Jesse, Lumibot, QuantConnect LEAN) and the research they lean on:

- **Market trend** (Faber; Daniel & Moskowitz): no new buys while SPY (or Bitcoin, for crypto) is below its
  200-day average. Momentum strategies tend to crash in falling markets.
- **Momentum rank** (Jegadeesh & Titman): buys only stocks stronger than 60% of the market over 6 months,
  skipping the latest month. The most-studied edge in stock picking.
- **Liquidity**: at least $20M traded a day, so orders fill near the quoted price.
- **More symbols**: Nasdaq-100 leaders outside the S&P 500 (ASML, ARM, MELI, PDD, AZN, TRI, MSTR) and major
  ETFs (SPY, QQQ, IWM, DIA, SMH, sector funds, gold, long bonds).
- **Backtester**: `python -m bot.backtest` (or **Plan tab → Run a backtest** on the phone) replays the bot's
  exact rules over about 2 years of daily prices for 120 stocks, never looking past each day, with slippage,
  and compares the result with simply holding SPY.

Honest limits: nobody can know ahead of time which stocks will be very profitable. These rules tilt the odds
using decades of evidence, but backtests overstate live results, so paper-trade first.

### The P&L calendar

The **Calendar** tab shows every day of the month in green (profit) or red (loss) with the dollar amount;
the brighter the square, the bigger the day. Tap a day to see the account value through the day, the high and
low, what was locked in by sells versus still riding on open positions, the win rate, profit by stock, and
every buy and sell. Days are saved in `state/calendar.json`. With Alpaca, past days (and days the server was
restarting) are filled in from Alpaca's own account history.

### Crypto on Kraken

The crypto desk trades through Alpaca by default. To trade coins on Kraken instead (stocks stay on Alpaca):

1. On kraken.com: Settings → API → Create API key. Tick **Query Funds**, **Query Open Orders & Trades**,
   **Query Closed Orders & Trades** and **Create & Modify Orders**. Never tick Withdraw Funds.
2. In Render → Environment: `CRYPTO_BROKER=kraken`, `KRAKEN_API_KEY`, `KRAKEN_API_SECRET`, and `CRYPTO_MAX_CAPITAL`.
3. Kraken has no practice account, so crypto trades on Kraken only in live mode (`BOT_MODE=live`,
   `CONFIRM_LIVE_TRADING=yes`); until then the crypto desk practices with fake money.

The bot only manages coins it bought itself (each order is tagged, so it finds them again after a restart).
Coins you already had on Kraken are never sold and don't count toward its budget. Prices come from Kraken,
so the bot sees the prices it trades at. Fees are about 0.4% per market order on Kraken's lowest tier.

### Meme mode: Solana meme coins, following the whales

On the crypto Plan tab, **Meme mode** makes the crypto desk buy only Solana meme coins listed on Kraken (BONK, WIF,
POPCAT, PENGU, FARTCOIN, MEW, BOME, PNUT, GOAT, MOODENG, AI16Z, MELANIA, GIGA, FWOG, TRUMP), even while Bitcoin is below
its 200-day average. With `BIRDEYE_API_KEY` set, it also follows the whales: every 15 minutes it reads each coin's top
10 traders over 24 hours from Birdeye, buys only while they're net buying, and sells early when they're selling.
Bots and market makers are left out where Birdeye tags them, and a coin whose Solana address can't be confirmed is
skipped. Orders still go through Kraken; there's no wallet key on the server. Stops, sizes and budgets still apply.

### Saved data on Render

Render erases the bot's files whenever it restarts or redeploys. A 1 GB disk mounted at `/app/state`
(about $0.25/month, already in `render.yaml`) keeps each position's exit plan, the P&L calendar and the
Schwab sign-in. Without it, the phone shows a notice explaining how to add one.

### The crypto galaxy

A second desk trades coins 24/7 through Alpaca, with its own galaxy on the phone (tap **₿ Crypto** at the top,
or open `/crypto`). The ₿ sun is the crypto trading bot; five planets are scanner bots for coin families
(Layer 1, Payments, DeFi, Web3, Meme); the moons are the coins. It has its **own budget** (`CRYPTO_MAX_CAPITAL`,
required for live crypto), wider stops for crypto's bigger swings, and no market hours or day-trade rule.
It uses the same playbook and safety checks, and keeps its positions apart from the stock desk's.
Turn it off with `CRYPTO=off`. Schwab's API has no crypto, so with `BROKER=schwab` the crypto desk practices.

### Charles Schwab

The bot can trade through Schwab instead of Alpaca (`BROKER=schwab`), using Schwab's official Trader API.
Schwab has **no practice account**, so this is real money only, with the same safety checks as Alpaca live
(`BOT_MODE=live`, `MAX_CAPITAL`, `CONFIRM_LIVE_TRADING=yes`). Orders are whole shares.

1. At developer.schwab.com: register with your Schwab login email, choose the **Individual** developer role,
   request **Trader API – Individual**, and create an app with callback URL
   `https://<your-service>.onrender.com/schwab/callback`. Wait until it shows *Ready for use*.
2. On Render → Environment: `BROKER=schwab`, `SCHWAB_APP_KEY`, `SCHWAB_APP_SECRET`, `SCHWAB_CALLBACK_URL`.
3. On your phone: **Broker tab → Connect Schwab**, log in at Schwab, allow access. Trading restarts with Schwab.

Schwab's sign-in lasts **7 days**; the bot pushes a reminder and the Broker tab shows **Renew**. A Render
restart or redeploy also needs a new sign-in (the sign-in is kept in the service's temporary disk).
Market data then comes from Schwab too (each stock's daily history loads gradually over the first ~10 minutes).

### Buy low, sell high, and AI second opinions

- **Buy low:** a *pullback in an uptrend* setup (a 3–10% dip while above the 50-day average, short-term
  oversold, turning back up), and a **Not chasing** check that blocks buys more than 2 daily ranges above the
  10-day average, with RSI over 75, or already up 5% today.
- **Sell high:** once a trade is up 1x its risk, the stop follows the price up (2 daily ranges under the high).
  At the target it keeps riding with a 1-range trailing stop and sells on the first dip.
- **AI second opinions:** set `ANTHROPIC_API_KEY` (Claude) and/or `XAI_API_KEY` (Grok). Every buy that passed
  the risk check is reviewed with its numbers and headlines; in `veto` mode a confident SKIP stops it
  (AI can stop a trade, never start one). At most 60 reviews a day by default (`AI_MAX_CALLS_PER_DAY`).

No rule guarantees buying at the bottom or selling at the top; these tilt the odds and keep losses small.

### Planets

The planets travel their orbits and get bigger as they come toward you, smaller behind the sun.
Surface maps: NASA (public domain); Earth via the three.js example maps; Mercury, Venus and Uranus by
[Solar System Scope](https://www.solarsystemscope.com/textures/) (CC BY 4.0).

### Deep space on the phone

Past the planets, each object shows something about your money:
the **Milky Way** glows brighter when most stocks are rising; the **black hole** grows with today's losses
(losing sales spiral into it); the **pulsar nebula** blooms with today's gains (winning sales fly in as gold);
the **wormhole** opens when a buy waits for your yes; the **Capitol station** carries Congress's stock trades;
**meteors** are buys the risk check blocked, burning up on the sun's shield. Tap any of them for details.

## Run it in the cloud and open it on your iPhone (recommended)

This runs the bot 24/7 on Render (about $7/month) and gives you a secure `https://` link.

1. Put this folder in a GitHub repository (it can be private).
2. Create an account at render.com and connect your GitHub.
3. In Render, click **New → Blueprint** and pick the repository. Render reads `render.yaml`.
4. When it asks for the settings, fill in:
   * `DASHBOARD_PASSWORD`: a long password (at least 8 characters). Skip it and the bot makes one and shows it in Render → Logs as "YOUR PHONE PASSWORD" (username `bot`)
   * `ALPACA_API_KEY` / `ALPACA_SECRET_KEY`: your Alpaca **paper** keys (or leave blank for now)
   * The others (`MAX_CAPITAL`, `NTFY_TOPIC`, `CONFIRM_LIVE_TRADING`) can stay blank.
5. Click **Deploy**. After a few minutes Render shows a link like `https://stock-bot-xxxx.onrender.com`.
6. Open that link in Safari on your iPhone and log in with username `bot` and your password.
7. Tap **Share → Add to Home Screen**.

`BOT_MODE` is `auto`: without keys it practices on simulated prices; once you add Alpaca keys
(service → **Environment** → save) it restarts by itself and paper-trades with real prices.
The **Broker** tab on your phone shows whether it's connected and walks you through each step.
If anything is wrong (a key typo, paper keys in live mode, a missing cap), the bot keeps running
in practice mode and the phone tells you exactly what to fix. It never falls back to real money.
Keep the `starter` plan: the free plan goes to sleep and stops trading.

Note: in the cloud the trade log (`logs/trades.csv`) is erased when the bot restarts. In paper or
live mode your positions and full order history stay safe in your Alpaca account.

## Use it from your iPhone with your own computer

The bot runs on a computer (a laptop, a home PC, or a cheap cloud server). Your iPhone opens
a dashboard page where you can see what it's doing and control it.

1. In `.env`, set `DASHBOARD_PASSWORD=` to a long password.
2. Start the bot: `python main.py`
3. Find the computer's local IP address (Mac: System Settings → Wi-Fi → Details; Windows: `ipconfig`).
4. On your iPhone (on the same Wi-Fi), open Safari and go to `http://<that-ip>:8080`.
   Log in with username `bot` and your password.
5. Tap **Share → Add to Home Screen**. It now opens full-screen like an app.

The dashboard is drawn as a solar system: the sun is the trading bot, each planet is a scanner bot, and each stock is a moon circling the planet whose bot watches it. A moon flashes green (buy) or red (sell) and sends a comet to the sun when it signals. Stocks you own glow blue, and you can tap any moon to see which stock it is. Planets are real 3D spheres that spin on tilted axes, lit by the sun. Earth, Mars, Jupiter, Saturn and Neptune use real surface maps from spacecraft images (NASA, public domain; Earth's maps come from the three.js examples), with Earth's clouds, city lights, ocean glint and terrain relief; Mercury, Venus and Uranus are generated. Double-tap a planet to zoom in on just that bot and its stocks; double-tap again or tap ‹ All planets to zoom out. Below it shows account value with a chart, today's change, open positions with profit/loss,
recent trades, and the health of each scanner bot. It refreshes every 5 seconds. Buttons:

* **Pause buying**: no new buys. Stop-losses and take-profits keep running.
* **Sell everything**: sells every position at market price and pauses buying (asks you to confirm first).

**Away from home:** don't open port 8080 to the internet. The page uses plain HTTP, so the password
isn't encrypted. Install [Tailscale](https://tailscale.com) (free) on the computer and the iPhone,
then use the computer's Tailscale address instead of the Wi-Fi IP.

## Modes (set `mode:` in config.yaml)

| mode  | prices     | money                       | needs                                         |
|-------|------------|-----------------------------|-----------------------------------------------|
| auto  | (default)  | paper once keys are set, otherwise sim | nothing                            |
| sim   | random     | fake                        | nothing                                       |
| paper | real       | fake (Alpaca paper account) | Alpaca keys in `.env`                         |
| live  | real       | **REAL**                    | keys + `CONFIRM_LIVE_TRADING=yes` in `.env`   |

To get paper keys: create a free account at alpaca.markets, open the Paper Trading dashboard,
and generate API keys. Then `cp .env.example .env` and fill in your keys.

## Strategy

Default: buy when the 10-bar average crosses above the 30-bar average (unless RSI > 70);
sell when it crosses back below. Risk rules: 4% of equity per position, 8% max per stock,
20 positions max, −7% stop-loss, +20% take-profit, buying stops for the day after a −3% day.
All of these are in `config.yaml`. The strategy itself is in `bot/strategy.py`.

## How the bots decide (research)

Each scanner bot watches its stocks for a trigger: the 10-bar average crossing above the 30-bar
average. Before buying, it researches the stock with six checks and adds up a score out of 100:

| Check | Points |
|---|---|
| Above its 50-bar average (long-term uptrend) | 25 |
| Beating the other stocks that bot watches over 20 bars | 20 |
| Short-term trend clearly up | 15 |
| RSI between 45 and 70 (rising, not overheated) | 15 |
| Volume at least 1.1× normal (real buying interest) | 15 |
| Calm enough (typical daily move under 3%) | 10 |

It only buys at 60 or more (`min_research_score`). On your phone, tap any trade to read every check.

**Small trades:** each position is 2% of the cap (at most 4% in one stock, up to 40 stocks). The bot
locks in profit at +6% and cuts losses at −4%. All of this is in `config.yaml`. No setting can
guarantee a profit: small, quick trades also mean more trades that lose a little.

## Hourly P&L on your iPhone

Every hour while the market is open (plus a closing report), the bot writes a profit-and-loss
report: this hour, today, profit locked in by sells, open positions, best and worst stock.
It appears in the **P&L** tab of the dashboard and in `logs/pnl.csv`.

To get it as a notification on your iPhone:
1. Install the free **ntfy** app from the App Store.
2. In the app, tap **+** and subscribe to a topic with a long, random name, e.g. `stockbot-7f3k29xq8m`.
   Anyone who knows the name can read your reports, so make it hard to guess.
3. In Render → Environment, set `NTFY_TOPIC` to the same name.

## Spending cap

`MAX_CAPITAL` (or `max_capital` in config.yaml) is the most money the bot may have in stocks at
once. With `MAX_CAPITAL=1000` the bot never holds more than $1,000 of stock, sizes each position
from the $1,000 (about $40 each), and measures the daily loss limit against it, even if your
account holds much more. Fractional shares are on, so a small cap still spreads across many stocks.
**Live mode will not trade without a cap** (it stays in practice mode and the phone says why). Set `MAX_CAPITAL=none` only if you really want the bot
to use your whole account. Your phone dashboard shows how much of the cap is in use.

Note: the bot manages *every* position in the Alpaca account, including stocks you bought yourself
(its stop-loss may sell them, and they count toward the cap). Use an account only for the bot.

## Going live with real money

1. Open and fund a live Alpaca account; it has its own API keys (not the paper ones).
2. In Render → Environment set `ALPACA_API_KEY` / `ALPACA_SECRET_KEY` to the live keys,
   `MAX_CAPITAL` to the amount you're willing to risk, `BOT_MODE` to `live`, and add
   `CONFIRM_LIVE_TRADING` = `yes`. Save; the bot restarts and the badge on your phone turns red.

## Real-money safety rails

* **Never borrows.** Buys are limited to cash in the account; margin is never used.
* **Day-trade protection.** Margin accounts under $25,000 get 3 same-day round trips per 5 days
  (the pattern-day-trader rule). The bot holds a stock bought today until tomorrow instead of
  taking profit the same day, and saves its day trades for stop-losses.
* **Whole shares where needed.** Stocks Alpaca can't trade in fractions are rounded down to whole shares.
* **Real-time prices on a free account.** Market data comes from the IEX feed
  (set `ALPACA_DATA_FEED=sip` if you pay for Alpaca's full feed). Prices are split-adjusted.
* Spending cap, daily loss limit, stop-loss and take-profit, Pause and Sell everything.

## Before you use real money

This is a starting framework, **not a proven profitable strategy**. Profits in sim mode come
from random prices and mean nothing. Run it in paper mode for weeks, compare it with just
holding an index fund, and never risk money you can't afford to lose.
