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

4. Use the EU West region and **1 replica**, then send `/start` to the bot. **Admin** must show `Storage ✅ volume`.

## Use
- **Stats / Day by day**: paper balance, growth, wins and losses
- **Progress**: how close the paper results are to the goals below
- **Zone settings**: margin and leverage (decimals such as 2.5 work), starting balance, timeframes, coins, alerts
- **Backtest**: replays the current rules on recent BingX candles
- **Admin > BingX trading**: OFF, DEMO or REAL. Add the key in **API keys**. Use a futures-only key, never one that can withdraw.
- **Admin > Channel**: add the bot as administrator with Post and Edit messages. New limits, entries, results and the scoreboard are posted there. A cancelled limit sends no message, the old post is only marked.
- **Admin > Broadcast**: one message to every user
- **Settings**: images, animations and keypad on or off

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
