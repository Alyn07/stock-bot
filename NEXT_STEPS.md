# Where we left off (Dec 13)

**Your bot:** https://stock-bot-24bl.onrender.com (username bot; password in Render → Logs)

**Done**
- Bot is on GitHub (alyn07/stock-bot) and running on Render. Status: Live.
- You can sign in at your `.onrender.com` link: username `bot`, password from Render → Logs
  ("YOUR PHONE PASSWORD"). The password changes if your Alpaca secret key changes.
- Badge says PRACTICE: the bot trades fake money until Alpaca keys work.

**New (Dec 13):** the bot now has a playbook. Each buy gets a chart setup, an exit plan, 10,000 Time Machine
replays, risk-based sizing and a PASS/BLOCK risk check. There's also an optional "approve every buy"
switch (Plan tab), news, Congress trades and buy/sell alerts.

**Next**
1. Alpaca: open the live (real money) account at app.alpaca.markets ("Open Live Account").
   Approval takes about 1–3 business days. Then link your bank and deposit.
2. Meanwhile (optional): Paper account → API Keys → Generate. In Render → Environment set
   `ALPACA_API_KEY`, `ALPACA_SECRET_KEY`, `BOT_MODE=auto`. The badge turns PAPER.
3. Once live is approved: switch to Live in Alpaca → API Keys → Generate. In Render → Environment set
   `ALPACA_API_KEY`, `ALPACA_SECRET_KEY`, `BOT_MODE=live`, `MAX_CAPITAL` (for example 100),
   `CONFIRM_LIVE_TRADING=yes`. Save, rebuild and deploy. The badge turns red LIVE.
4. Optional: Render's free plan sleeps when idle. Upgrade to Starter for nonstop trading.

Never paste keys or passwords into chat. They only go in Render → Environment.
