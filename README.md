# CLEXER Bot

Runs the CLEXER Zone Confirmation Pine rules on about 140 BingX coins, from Telegram.
It paper trades every signal and can also send the orders to your BingX **demo** or **real** account.

## Rules
Same as the Pine script: zone, sweep, MSS, FVG, then a limit at the sweep point. SL 1.6 ATR. Limits never expire by time.
At 50% of the way to TP half is closed and the SL moves to entry. At 75% the SL moves to 25% of the way.
Once half is booked, the trade counts as a win. A coin is traded on one timeframe at a time: only the trade that opened first counts in the balance. Stats shows the result of the second one on its own line.

## Deploy on Railway
1. **New Project > Deploy from GitHub repo**.
2. Add a **Volume** with mount path `/data`. This keeps your data on redeploy.
3. In **Variables**, add:

| Variable | Value |
|---|---|
| `BOT_TOKEN` | token from @BotFather |
| `OWNER_ID` | your numeric Telegram ID |
| `DATA_DIR` | `/data` |

4. Use the EU West region and **1 replica**, then send `/start` to the bot. **Admin > System** must show `SAFE Storage`.

## Use
The bot is a house with four rooms:

- 📈 **Trades**: limit orders, open trades, history, BingX orders, trade rules
- 📊 **Results**: stats, day by day, progress, backtest, coin test (15M result of every BingX coin on its own, $100 margin each). After it, only coins above +$9 are traded. Switch this rule in Admin > Trading > Coins > Winners only
- 👑 **Admin**: a dashboard of what is ON and OFF, then
  - 💹 **Trading**: BingX (OFF, DEMO, REAL, API key), trade size (margin, leverage, paper balance), coins (scanner, timeframes, coin list)
  - 💬 **Messages**: my alerts, channel, broadcast
  - 👥 **Users**: allow, ban, open for everyone
  - 🛠 **System**: problems, backup, BingX test, help
- ⚙️ **Settings**: images, animations, keypad

Use a futures-only API key, never one that can withdraw. For the channel, add the bot as administrator with Post and Edit messages. The channel gets entries, booked profit and results, each trade in its own reply thread. Limit orders are not posted there. Just after midnight IST it also gets a pinned scoreboard of the day: the trades on the REAL BingX account with exact amounts. Nothing is posted while REAL is off and no real trade closed.

## Real money
REAL starts OFF and needs your confirmation in the bot. It follows the same rules as paper.
- The bot sends one limit order for each waiting signal, as far as your free balance allows.
- BingX accepts whole leverage only. At 2.5x the bot sets 3x there and keeps the trade size at margin x 2.5.
- There is no daily loss limit. Start small: you can lose real money.
- Turning it OFF cancels waiting orders. Open trades are managed until they close.

## Progress goals
200 closed trades, profit factor 1.3 or more after fees, average trade in profit, drawdown under 20%, and both halves of the trades in profit.

## Backup
The bot sends a database backup every day. To restore, send that `.db` file back to the bot.

## Files
| File | Job |
|---|---|
| `main.py` | start-up, admin screens |
| `zc_engine.py` | the trading rules |
| `zc.py` | scanner and paper trades |
| `zc_live.py` | BingX orders, demo and real |
| `zc_ui.py`, `pads.py` | screens and keypads |
| `bt.py` | backtest |
| `render.py`, `notify.py` | images, alerts, broadcasts |
| `keys.py`, `db.py`, `bingx.py`, `tg.py` | encrypted keys, storage, BingX and Telegram |

Fonts in `assets` are Space Grotesk and JetBrains Mono (SIL Open Font License).
