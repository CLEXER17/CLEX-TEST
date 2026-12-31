[README.md](https://github.com/user-attachments/files/36870430/README.md)
# CLEXER S12 Bot

Paper trades the S12 strategy on live BingX prices, from Telegram. Exchange trading is included but off.

## 1. Create the bot
1. In Telegram, open **@BotFather**, send `/newbot`, and copy the token.
2. Open **@userinfobot** and copy your numeric ID.

Use a new bot. Two programs cannot share one token.

## 2. Put the code on GitHub (Termux)
Create an empty **private** repo named `clexer-s12` on GitHub, then:

```bash
termux-setup-storage
pkg install -y git unzip
cd ~ && unzip ~/storage/downloads/clexer-s12.zip && cd clexer-s12
git init -b main && git add . && git commit -m "CLEXER S12 bot"
git remote add origin https://github.com/CLEXER17/clexer-s12.git
git push -u origin main
```

If git asks who you are, run `git config --global user.name "CLEXER"` and
`git config --global user.email "your-email"`, then repeat the commit.

## 3. Deploy on Railway
1. **New Project > Deploy from GitHub repo** and choose `clexer-s12`.
2. Add a **Volume** to the service with mount path `/data`. This is what keeps your data on redeploy.
3. In **Variables**, add:

| Variable | Value |
|---|---|
| `BOT_TOKEN` | token from BotFather |
| `OWNER_ID` | your numeric Telegram ID |
| `DATA_DIR` | `/data` |

4. In **Settings**, choose the EU West region and keep **1 replica**.
5. Deploy, then send `/start` to your bot. **Admin** must show `Storage ✅ volume`.

## 4. Connect a channel
Add the bot as a channel administrator with **Post messages** and **Edit messages**.
The bot then asks you in private to connect it.

## 5. Exchange trading (later)
1. Create a BingX API key with futures trading only. **Never enable withdrawals.**
2. In the bot, open **Admin > Exchange trading > API keys** and add the key, then the secret. The bot deletes both messages, checks the pair, and stores it encrypted. Keys that can withdraw are refused.
   (Railway Variables `BINGX_API_KEY` and `BINGX_API_SECRET` still work as an alternative.)
3. **Admin > Exchange trading > DEMO** uses virtual VST money. Check entries, SL, TP and the 4-hour exit there first.
4. REAL also needs the variable `ALLOW_REAL_TRADING=yes`, then typing `START REAL` in the bot.

Defaults: 0.5% risk, 2 open positions, 1x isolated, 3% daily loss stop. Only the owner can trade on an exchange.

To check your keys, use **Admin > Exchange trading > Test BingX connection**. It is read-only.

## Zone Confirmation (paper)
Runs the CLEXER Zone Confirmation Pine rules on about 140 BingX coins, separate from S12. Open **Zone signals** in the bot.
SL is 1.6 ATR and limits never expire by time.
At 50% of the way to TP half is closed and the SL moves to entry. At 75% the SL moves to 25% of the way.
A coin is traded on one timeframe at a time; the other timeframe sends a signal only.
With Exchange trading on DEMO, limits are also placed on the BingX demo account. This strategy never sends real-money orders. Margin, leverage, timeframes, coins and alerts are in **Zone settings**.

## Backup
The bot sends you a database backup every day. To restore, send that `.db` file back to the bot.

## Files
| File | Job |
|---|---|
| `main.py` | menus and start-up |
| `strategy.py` | S12 rules |
| `engine.py` | scanner and paper trades |
| `live.py` | BingX demo and real orders |
| `render.py` | trade images and replay |
| `notify.py` | alerts, replies, pins, broadcasts |
| `pads.py` | keypad for each section |
| `keys.py` | encrypted BingX keys |
| `zc_engine.py` | Zone Confirmation rules, same as the Pine script |
| `zc_live.py` | BingX demo orders for the zone strategy |
| `zc.py`, `zc_ui.py` | zone scanner, paper trades and screens |
| `db.py`, `bingx.py`, `tg.py` | storage, BingX API, Telegram API |

Fonts in `assets` are Space Grotesk and JetBrains Mono (SIL Open Font License).
