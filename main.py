"""CLEXER S12 bot: Telegram menus and start-up. Run with: python main.py"""
import asyncio
import csv
import io
import logging
import os
import re
import signal
import sys
import time

import aiohttp

import bingx
import db
import engine
import keys
import live
import notify
import pads
import render
import strategy as S
import tg
import zc
import zc_live
import zc_ui
from notify import esc, money
from tg import btn, kb

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("main")
OWNER = int(os.getenv("OWNER_ID", "0") or 0)
POLL = max(2, float(os.getenv("POLL_SECONDS", "5") or 5))
BACK = btn("⬅️ Menu", "home")
ADMIN = btn("⬅️ Admin", "adm")
locks = {}


# ---------------------------------------------------------------- helpers

def is_owner(uid):
    return uid == OWNER


def allowed(u):
    return u["id"] == OWNER or (u["status"] == "ok" and (db.get("public", False) or db.get(f"allow:{u['id']}", False)))


def on(v):
    return "success" if v else "danger"


def storage_ok():
    """On Railway, files survive a redeploy only on a mounted volume."""
    if not os.getenv("RAILWAY_ENVIRONMENT_ID") and not os.getenv("RAILWAY_PROJECT_ID"):
        return True
    mount = os.getenv("RAILWAY_VOLUME_MOUNT_PATH")
    return bool(mount) and os.path.realpath(db.DATA_DIR).startswith(os.path.realpath(mount))


async def show(ctx, text, markup=None):
    """Edit the current menu, or send a new one and remove the old one."""
    if ctx.get("mid"):
        try:
            await tg.edit(ctx["chat"], ctx["mid"], text, markup)
            return
        except tg.TgError:
            pass
    m = await tg.send(ctx["chat"], text, markup)
    ctx["mid"] = m["message_id"]
    k = f"ui:{ctx['chat']}"
    db.put(k, {**db.get(k, {}), "menu": ctx["mid"]})
    old = ctx.pop("drop", None)
    if old:
        await quiet(tg.call("deleteMessage", chat_id=ctx["chat"], message_id=old))


async def pad(ctx, u, sec):
    await pads.show(ctx, u, sec, is_owner(u["id"]))


async def animate(ctx, title, steps=("▱▱▱▱▱", "▰▱▱▱▱", "▰▰▰▱▱", "▰▰▰▰▰")):
    for s in steps:
        await show(ctx, f"{title}\n\n<code>{s}</code>")
        await asyncio.sleep(0.3)


def mode_text():
    return {"off": "⚪ OFF", "demo": "🧪 DEMO is ON", "real": "🚨 REAL MONEY is ON"}[live.cfg()["mode"]]


def ask(uid, state):
    db.set_user(uid, state=state)


# ---------------------------------------------------------------- user screens

def s12_on(u):
    return bool(u["trading"]) and not db.get("paused", False)


async def home(ctx, u, *_):
    await pad(ctx, u, "main")
    ask(u["id"], "")
    n = db.one("SELECT COUNT(*) n FROM trades WHERE user_id=? AND mode='paper' AND status='open'", u["id"])["n"]
    s = db.stats(u["id"])
    ret = 100 * (u["balance"] / u["start_balance"] - 1)
    text = (f"<b>CLEXER S12</b>\nPaper trading on live BingX prices\n\n"
            f"Balance  <b>${u['balance']:,.2f}</b>  ({ret:+.2f}%)\n"
            f"Open  <b>{n}</b>   ·   Closed  <b>{s['n']} / 200</b>\n"
            f"Leverage  <b>{u['leverage']}x</b>   ·   Size  <b>{u['mult']:g}x</b>\n"
            f"S12 paper trading  <b>{'ON' if s12_on(u) else 'STOPPED'}</b>")
    if is_owner(u["id"]):
        text += f"\nExchange trading  <b>{mode_text()}</b>"
    if db.get("paused", False):
        text += "\n\n⏹ S12 is stopped. 🎯 Zone signals runs separately."
    await show(ctx, text, kb(
        [btn("📈 Open trades", "open", "primary"), btn("📊 Stats", "stats", "primary")],
        [btn("🛰 Market now", "radar", "primary"), btn("📜 History", "hist:0", "primary")],
        [btn("🎯 Zone signals", "zc", "success"), btn("⏳ Limit orders", "zcl:0", "success")],
        [btn("⚙️ Settings", "set"), btn("📘 Strategy", "rules")],
        [btn("⏹ Stop S12" if s12_on(u) else "▶️ Start S12", "tog:trading:home", "danger" if s12_on(u) else "success")],
        [btn("👑 Admin", "adm", "success")] if is_owner(u["id"]) else []))


async def open_trades(ctx, u, *_):
    ts = db.rows("SELECT * FROM trades WHERE user_id=? AND status IN ('open','pending') ORDER BY mode DESC,id", u["id"])
    syms = sorted({t["symbol"] for t in ts})

    async def last(sym):
        try:
            return sym, (await bingx.klines(sym, limit=2))[-1]["c"]
        except (bingx.BxError, IndexError):
            return sym, None
    px = dict(await asyncio.gather(*(last(s) for s in syms)))
    out, total = [], 0
    for t in ts:
        p, d = px[t["symbol"]], 1 if t["side"] == "LONG" else -1
        left = max(0, t["opened"] + S.HOLD_MS - db.now_ms()) // 60000
        line = f"{'🟢' if d == 1 else '🔴'} <b>{t['symbol']} {t['side']}</b>  ·  {render.label(t)}"
        if t["status"] == "pending":
            line += "\nWaiting for BingX to confirm"
        elif p:
            pnl = (p - t["entry"]) * d * t["qty"]
            total += pnl if t["mode"] == "paper" else 0
            line += (f"\nEntry <code>{render.price(t['entry'])}</code>  Now <code>{render.price(p)}</code>"
                     f"\nTP <code>{render.price(t['tp'])}</code>  SL <code>{render.price(t['sl'])}</code>"
                     f"\n<b>{money(pnl)}</b>  ({pnl / t['risk']:+.2f}R)  ·  closes in {left // 60}h {left % 60:02d}m")
        out.append(line)
    text = "<b>Open trades</b>\n\n" + ("\n\n".join(out) if out else "None right now. The next scan runs at the next 15-minute close.")
    if out:
        text += f"\n\nPaper total before fees  <b>{money(total)}</b>"
    await show(ctx, text, kb([btn("🔄 Refresh", "open", "primary"), BACK]))


async def history(ctx, u, page="0"):
    page, size = int(page), 8
    ts = db.rows("SELECT * FROM trades WHERE user_id=? AND status='closed' ORDER BY closed DESC,id DESC LIMIT ? OFFSET ?",
                 u["id"], size + 1, page * size)
    lines = [f"{'✅' if t['net'] > 0 else '❌'} <b>{t['symbol'].replace('-USDT', '')}</b> {t['side'].lower()}  "
             f"{t['r']:+.2f}R  {money(t['net'])}  {t['reason']}"
             f"{'' if t['mode'] == 'paper' else '  ' + render.label(t)}\n<i>{render.when(t['closed'])}</i>" for t in ts[:size]]
    nav = [btn("◀️ Newer", f"hist:{page - 1}")] if page else []
    if len(ts) > size:
        nav.append(btn("Older ▶️", f"hist:{page + 1}"))
    await show(ctx, "<b>Trade history</b>\n\n" + ("\n".join(lines) or "No closed trades yet."),
               kb(nav, [btn("⬇️ Download CSV", "csv", "success"), BACK]))


async def stats(ctx, u, *_):
    s = db.stats(u["id"])

    def split(key, val):
        t = [x for x in s["trades"] if x[key] == val]
        return f"{len(t)} trades, {sum(x['r'] for x in t):+.1f}R"
    slip = db.rows("SELECT s.side,s.price,s.bid,s.ask FROM trades t JOIN signals s ON s.id=t.signal_id "
                   "WHERE t.user_id=? AND t.mode='paper' AND t.run=? AND s.ask IS NOT NULL", u["id"], u["run"])
    bad = [100 * ((x["ask"] - x["price"]) if x["side"] == "LONG" else (x["price"] - x["bid"])) / x["price"] for x in slip]
    text = (f"<b>S12 stats</b>  ·  run {u['run']}\n\nLongs  {split('side', 'LONG')}\nShorts  {split('side', 'SHORT')}\n"
            f"TP {sum(t['reason'] == 'TP' for t in s['trades'])}  ·  SL {sum(t['reason'] == 'SL' for t in s['trades'])}"
            f"  ·  Time {sum(t['reason'] == 'TIME' for t in s['trades'])}\n")
    if u["skipped"]:
        text += f"Skipped for margin  {u['skipped']}\n"
    if bad:
        text += (f"\nReal entry slippage  <b>{sum(bad) / len(bad):+.3f}%</b> average\n"
                 f"<i>Measured from BingX bid/ask. Not deducted from the balance.</i>\n")
    coins = {}
    for t in s["trades"]:
        coins[t["symbol"]] = coins.get(t["symbol"], 0) + t["r"]
    if coins:
        text += "\n" + "\n".join(f"{c.replace('-USDT', '')}  {r:+.1f}R" for c, r in sorted(coins.items(), key=lambda x: -x[1])[:15])
    if u["images"]:
        pic = await asyncio.to_thread(render.stats_card, u["name"] or "", s, u["start_balance"], u["balance"])
        await tg.media(ctx["chat"], "photo", pic, "stats.png", text, kb([BACK]))
    else:
        text += (f"\n\nWin rate {s['wr']:.0f}%  ·  PF {('%.2f' % s['pf']) if s['pf'] else '-'}"
                 f"\nMax drawdown {s['dd']:.2f}%  ·  Per trade {s['exp']:+.3f}%")
        await show(ctx, text, kb([BACK]))


async def radar(ctx, u, *_):
    if not ctx.get("photo"):
        await animate(ctx, "🛰 <b>Reading live BingX candles</b>")
    names = [r["symbol"] for r in db.rows("SELECT symbol FROM coins WHERE status='on' ORDER BY pos LIMIT 40")]
    cut = db.now_ms() // S.TF_MS * S.TF_MS

    async def look(sym):
        try:
            c = await bingx.klines(sym, limit=40)
            return sym, S.analyse([x for x in c if x["t"] < cut])
        except bingx.BxError:
            return sym, None
    got = await asyncio.gather(*(look(c) for c in names))
    rows = [(sym.replace("-USDT", ""), a["price"], a["rsi"], a["rsi_old"], a["side"]) if a else
            (sym.replace("-USDT", ""), None, 0, 0, None) for sym, a in got]
    nxt = S.TF_MS - db.now_ms() % S.TF_MS
    foot = f"Next scan in {nxt // 60000}m {nxt // 1000 % 60:02d}s"
    markup = kb([btn("🔄 Refresh", "radar", "primary"), BACK])
    if not u["images"]:
        lines = [f"<b>{n}</b>: {render.price(p)}\nRSI {r:.1f}, 14 ago {o:.1f}{', <b>' + sd + ' setup</b>' if sd else ''}" if p is not None
                 else f"<b>{n}</b>: no data" for n, p, r, o, sd in rows]
        return await show(ctx, "🛰 <b>Market now</b>\n\n" + "\n\n".join(lines) + f"\n\n{foot}", markup)
    pic = await asyncio.to_thread(render.market_card, rows, cut)
    cap = f"🛰 <b>Market now</b>\n{foot}"
    if ctx.get("photo"):                                # Refresh: replace the picture in the same message
        await tg.call("editMessageMedia", files={"pic": ("market.png", pic)}, chat_id=ctx["chat"], message_id=ctx["photo"],
                      media={"type": "photo", "media": "attach://pic", "caption": cap, "parse_mode": "HTML"}, reply_markup=markup)
        return
    await tg.media(ctx["chat"], "photo", pic, "market.png", cap, markup)
    if ctx.get("mid"):
        await quiet(tg.call("deleteMessage", chat_id=ctx["chat"], message_id=ctx["mid"]))


async def rules(ctx, u, *_):
    await show(ctx, "📘 <b>S12 rules</b>  ·  15m\n\n"
               "<b>Long</b>, all four:\n• Close below the close 14 candles ago\n• RSI more than 3 above RSI 14 candles ago\n"
               "• RSI below 42\n• Close above the previous close\n\n"
               "<b>Short</b>, all four:\n• Close above the close 14 candles ago\n• RSI more than 3 below RSI 14 candles ago\n"
               "• RSI above 58\n• Close below the previous close\n\n"
               "SL 1 ATR  ·  TP 2 ATR  ·  closes after 4 hours\nRisk 0.5% of balance at 1x size\n"
               "Up to 2 new trades per scan, 6 open, 1 per coin\nFee 0.05% each way\n\n"
               "<i>Under test until 200 closed trades. Past results do not guarantee future profit.</i>", kb([BACK]))


async def settings(ctx, u, *_):
    await pad(ctx, u, "set")
    ask(u["id"], "")
    u = db.user(u["id"])
    t = lambda name, key: btn(f"{name}: {'ON' if u[key] else 'OFF'}", f"tog:{key}:set", on(u[key]))
    await show(ctx, f"⚙️ <b>Settings</b>\n\nStarting balance  <b>${u['start_balance']:,.2f}</b>\nLeverage  <b>{u['leverage']}x</b>\n"
               f"Position size  <b>{u['mult']:g}x</b>  ({u['mult'] * 0.5:g}% risk per trade)\n\n"
               "<i>Leverage only changes the margin each trade locks. Position size changes profit, loss and risk.</i>",
               kb([btn("💵 Starting balance", "bal", "primary"), btn("🎚 Leverage", "lev", "primary")],
                  [btn("📐 Position size", "mult", "primary")],
                  [t("🔔 Alerts", "alerts"), t("🖼 Images", "images")],
                  [t("🎬 Animation", "anim"), t("📌 Pin trades", "pin")],
                  [btn(f"⌨️ Keypad: {'OFF' if pads.hidden(u['id']) else 'ON'}", "keypad:set", on(not pads.hidden(u["id"])))],
                  [btn("♻️ Reset paper account", "reset", "danger")], [BACK]))


async def toggle(ctx, u, key, back):
    if key == "trading" and is_owner(u["id"]):          # the owner's button starts or stops S12 for everyone
        start = not s12_on(u)
        db.put("paused", not start)
        if start:
            db.set_user(u["id"], trading=1)
    elif key in ("alerts", "images", "anim", "pin", "trading"):
        db.set_user(u["id"], **{key: 0 if u[key] else 1})
    await (home if back == "home" else settings)(ctx, db.user(u["id"]))


async def keypad(ctx, u, back="home"):
    """Hide or show the keypad under the chat box. The choice is remembered."""
    if pads.hidden(u["id"]):
        db.put(f"nopad:{u['id']}", False)
    else:
        await pads.hide(ctx, u["id"])
    await (settings if back == "set" else home)(ctx, u)


async def bal(ctx, u, *_):
    await pad(ctx, u, "bal")
    ask(u["id"], "bal")
    await show(ctx, "💵 <b>Starting balance</b>\n\nChoose one, or type any amount from 10 to 10,000,000.",
               kb([btn(f"${x:,}", f"balok:{x}", "primary") for x in (15, 100, 500)],
                  [btn(f"${x:,}", f"balok:{x}", "primary") for x in (1000, 5000, 10000)], [btn("⬅️ Settings", "set")]))


async def balok(ctx, u, amount):
    ask(u["id"], "")
    await show(ctx, f"Start a new paper run with <b>${float(amount):,.2f}</b>?\n\nOpen paper trades are cancelled and the "
               "count restarts at 0. Old trades stay in the CSV.",
               kb([btn("✅ Start new run", f"resetgo:{amount}", "success"), btn("✖️ Cancel", "set", "danger")]))


async def reset(ctx, u, *_):
    await balok(ctx, u, u["start_balance"])


async def resetgo(ctx, u, amount):
    amount = float(amount)
    if not 10 <= amount <= 10_000_000:
        return
    async with engine.lock:
        engine.reset(u["id"], amount)
    await animate(ctx, "♻️ <b>Starting a new run</b>")
    await tg.send(ctx["chat"], f"✨ New paper run started with <b>${amount:,.2f}</b>.", effect="fire")
    await home(ctx, db.user(u["id"]))


async def lev(ctx, u, x=None):
    if x:
        x = int(x)
        if not 1 <= x <= 125:
            return
        db.set_user(u["id"], leverage=x, state="")
        return await settings(ctx, u)
    ask(u["id"], "lev")
    await pad(ctx, u, "lev")
    b = lambda v: btn(f"{v}x", f"lev:{v}", "success" if v == u["leverage"] else "primary")
    await show(ctx, "🎚 <b>Leverage</b>\n\nChoose one, or type a number from 1 to 125. It applies to new trades.\n\n"
               "At 1x, a trade needs its full position value as margin, so <b>most S12 trades can be skipped</b>. Skips are counted in Stats.",
               kb([b(v) for v in (1, 2, 3, 5)], [b(v) for v in (10, 20, 50)], [btn("⬅️ Settings", "set")]))


async def mult(ctx, u, x=None):
    if x:
        if float(x) in (0.5, 1, 2, 3, 5):
            db.set_user(u["id"], mult=float(x))
        return await settings(ctx, u)
    await pad(ctx, u, "mult")
    b = lambda v: btn(f"{v:g}x = {v * 0.5:g}% risk", f"mult:{v}", "success" if v == u["mult"] else "danger" if v > 2 else "primary")
    await show(ctx, "📐 <b>Position size</b>\n\nS12 is tested at 1x. A change applies to new trades, so use 1x for the clean 200-trade result.",
               kb([b(0.5), b(1)], [b(2), b(3)], [b(5)], [btn("⬅️ Settings", "set")]))


async def send_csv(ctx, u, *_):
    ts = db.rows("SELECT t.*,s.rsi,s.rsi_old,s.bid,s.ask FROM trades t LEFT JOIN signals s ON s.id=t.signal_id "
                 "WHERE t.user_id=? ORDER BY t.id", u["id"])
    if not ts:
        await tg.send(ctx["chat"], "No trades to download yet.")
        return
    cols = ["id", "run", "mode", "status", "symbol", "side", "opened", "closed", "entry", "sl", "tp", "exit", "reason", "atr",
            "qty", "notional", "margin", "lev", "risk", "fees", "net", "r", "pct", "bal_after", "rsi", "rsi_old", "bid", "ask"]
    f = io.StringIO()
    w = csv.writer(f)
    w.writerow(cols)
    for t in ts:
        t["opened"], t["closed"] = render.when(t["opened"]), render.when(t["closed"]) if t["closed"] else ""
        w.writerow([t[c] for c in cols])
    await tg.media(ctx["chat"], "document", f.getvalue().encode(), "s12_trades.csv")


# ---------------------------------------------------------------- owner screens

async def admin(ctx, u, *_):
    await pad(ctx, u, "adm")
    ask(u["id"], "")
    h, age = engine.health, lambda t: f"{int(time.time() - t)}s ago" if t else "waiting"
    users = db.one("SELECT COUNT(*) n FROM users")["n"]
    chan = db.get("channel_name") or "not connected"
    text = (f"👑 <b>Admin</b>\n\nAccess  <b>{'PUBLIC' if db.get('public', False) else 'PRIVATE'}</b>  ·  {users} users\n"
            f"Channel  <b>{esc(chan)}</b>\nExchange trading  <b>{mode_text()}</b>\n"
            f"Last scan  {age(h['scan'])}\nLast price check  {age(h['poll'])}\n"
            f"Storage  {'✅ volume' if storage_ok() else '🚨 NO VOLUME: data is lost on redeploy'}")
    if h["error"]:
        text += f"\nLast problem  <code>{esc(h['error'][:120])}</code>"
    p = db.get("paused", False)
    await show(ctx, text, kb(
        [btn("🪙 Coins", "coins:0", "primary"), btn("👥 Users", "users:0", "primary")],
        [btn("📢 Channel", "chan", "primary"), btn("📣 Broadcast", "bc", "primary")],
        [btn("🔓 Make public" if not db.get("public", False) else "🔒 Make private", "pub", on(not db.get("public", False)))],
        [btn("▶️ Start S12" if p else "⏹ Stop S12", "pause", on(p))],
        [btn("💹 Exchange trading", "live", "primary"), btn("💾 Backup", "backup", "success")], [BACK]))


async def flip(ctx, u, key):
    db.put(key, not db.get(key, False))
    await admin(ctx, u)


async def coins(ctx, u, page="0"):
    await pad(ctx, u, "coins")
    ask(u["id"], "")
    page, size = int(page), 16
    cs = db.rows("SELECT * FROM coins ORDER BY pos")
    b = [btn(("✅ " if c["status"] == "on" else "🚫 ") + c["symbol"].replace("-USDT", ""), f"coin:{c['symbol']}", on(c["status"] == "on"))
         for c in cs[page * size:(page + 1) * size]]
    nav = ([btn("◀️", f"coins:{page - 1}")] if page else []) + ([btn("▶️", f"coins:{page + 1}")] if len(cs) > (page + 1) * size else [])
    await show(ctx, f"🪙 <b>Coins</b>  ·  {sum(c['status'] == 'on' for c in cs)} active\n\nTap a coin to ban, unban or remove it. "
               "The order below is the scan order.\n\n<i>Changing the list changes the S12 test. For a clean 200-trade result, keep the first 10.</i>",
               kb(*[b[i:i + 2] for i in range(0, len(b), 2)], nav, [btn("➕ Add coins", "coinadd", "primary"), ADMIN]))


async def coin(ctx, u, sym, act=None):
    c = db.one("SELECT * FROM coins WHERE symbol=?", sym)
    if not c:
        return await coins(ctx, u)
    if act == "flip":
        db.run("UPDATE coins SET status=? WHERE symbol=?", "banned" if c["status"] == "on" else "on", sym)
        return await coins(ctx, u)
    if act == "del":
        db.run("DELETE FROM coins WHERE symbol=?", sym)
        return await coins(ctx, u)
    live_ = c["status"] == "on"
    await show(ctx, f"🪙 <b>{sym}</b>\n\nStatus  <b>{'ACTIVE' if live_ else 'BANNED'}</b>\n\n"
               "A banned or removed coin opens no new trades. Trades already open are still managed until they close.",
               kb([btn("🚫 Ban" if live_ else "✅ Unban", f"coin:{sym}:flip", "danger" if live_ else "success")],
                  [btn("🗑 Remove", f"coin:{sym}:del", "danger"), btn("⬅️ Coins", "coins:0")]))


async def coinadd(ctx, u, *_):
    await pad(ctx, u, "input")
    ask(u["id"], "coin")
    await show(ctx, "➕ <b>Add coins</b>\n\nSend one or more names, for example:\n<code>ETH AVAX SUI</code>\n\n"
               "Each one is checked on BingX first.", kb([btn("⬅️ Coins", "coins:0")]))


async def add_coins(ctx, u, text):
    names = list(dict.fromkeys(re.findall(r"[A-Z0-9]+", re.sub(r"[-/]?USDT\b", "", text.upper()))))[:30]
    try:
        listed = await bingx.contracts()
    except bingx.BxError:
        return await show(ctx, "BingX did not answer. Send the names again in a minute.")
    out = []
    for n in names:
        sym = f"{n}-USDT"
        if db.one("SELECT 1 x FROM coins WHERE symbol=?", sym):
            out.append(f"▫️ {n} is already in the list")
        elif int(listed.get(sym, {}).get("status") or 0) != 1:
            out.append(f"❌ {n} is not an active BingX USDT perpetual")
        else:
            db.run("INSERT INTO coins(symbol,pos) VALUES(?,(SELECT COALESCE(MAX(pos),0)+1 FROM coins))", sym)
            out.append(f"✅ {n} added")
    ask(u["id"], "")
    await show(ctx, "\n".join(out) or "No coin names found.", kb([btn("⬅️ Coins", "coins:0", "primary")]))


async def users(ctx, u, page="0"):
    await pad(ctx, u, "back")
    page, size = int(page), 10
    us = db.rows("SELECT * FROM users WHERE id<>? ORDER BY created DESC LIMIT ? OFFSET ?", OWNER, size + 1, page * size)
    b = [[btn(f"{'🚫' if x['status'] == 'banned' else '✅' if allowed(x) else '⏳'} {(x['name'] or str(x['id']))[:28]}", f"user:{x['id']}",
              "danger" if x["status"] == "banned" else "success" if allowed(x) else None)] for x in us[:size]]
    nav = ([btn("◀️", f"users:{page - 1}")] if page else []) + ([btn("▶️", f"users:{page + 1}")] if len(us) > size else [])
    await show(ctx, "👥 <b>Users</b>\n\n" + ("✅ has access   ⏳ waiting   🚫 banned" if us else "Nobody else has opened the bot yet."),
               kb(*b, nav, [ADMIN]))


async def user_(ctx, u, uid, act=None):
    uid = int(uid)
    x = db.user(uid)
    if not x or uid == OWNER:
        return await users(ctx, u)
    if act:
        db.set_user(uid, status="banned" if act == "ban" else "ok")
        db.put(f"allow:{uid}", act == "ok")
        if act == "ok":
            db.queue({"k": "text", "chat": uid, "text": "✅ Your access is approved. Send /start to open the bot."})
        x = db.user(uid)
    s = db.stats(uid)
    await show(ctx, f"👤 <b>{esc(x['name'] or '')}</b>\n<code>{uid}</code>\n\nAccess  <b>{'BANNED' if x['status'] == 'banned' else 'YES' if allowed(x) else 'NO'}</b>\n"
               f"Paper balance  ${x['balance']:,.2f}\nClosed trades  {s['n']}",
               kb([btn("✅ Allow", f"user:{uid}:ok", "success"), btn("🚫 Ban", f"user:{uid}:ban", "danger")], [btn("⬅️ Users", "users:0")]))


async def channel(ctx, u, act=None):
    await pad(ctx, u, "chan")
    ask(u["id"], "chan")
    flags = {"images": ("chan_images", True), "anim": ("chan_anim", True), "pin": ("chan_pin", False), "board": ("board", True)}
    if act in flags:
        k, d = flags[act]
        db.put(k, not db.get(k, d))
        if act == "board" and db.get(k):
            await notify.board()
    elif act == "off":
        for k in ("channel", "channel_name", "board_msg"):
            db.put(k, None)
    elif act == "test" and db.get("channel"):
        m = await tg.send(db.get("channel"), "🧪 Test post from CLEXER S12.")
        await tg.send(db.get("channel"), "↩️ Test reply. Trade results will be linked like this.", reply_to=m["message_id"])
    elif act == "board!":
        await notify.board(force=True)
    if not db.get("channel"):
        return await show(ctx, "📢 <b>Connect a channel</b>\n\n1. Open your channel, then Administrators, and add this bot.\n"
                          "2. Allow <b>Post messages</b> and <b>Edit messages</b> (needed for pins).\n"
                          "3. I will ask you here to confirm the channel.\n\nYou can also send the channel @username or ID here.", kb([ADMIN]))
    g = lambda name, a: btn(f"{name}: {'ON' if db.get(*flags[a]) else 'OFF'}", f"chan:{a}", on(db.get(*flags[a])))
    await show(ctx, f"📢 <b>{esc(db.get('channel_name') or '')}</b>\n\nYour paper trades are posted here. +1R updates and results reply to the entry post. "
               "No dollar amounts are shown.",
               kb([g("🖼 Images", "images"), g("🎬 Animation", "anim")], [g("📌 Pin open trades", "pin"), g("📋 Scoreboard", "board")],
                  [btn("📋 New pinned scoreboard", "chan:board!", "primary")],
                  [btn("🧪 Send test", "chan:test", "primary"), btn("🔌 Disconnect", "chan:off", "danger")], [ADMIN]))


async def connect_channel(ctx, u, ref):
    ref = ref.strip()
    if re.fullmatch(r"(https?://)?t\.me/\w+", ref):
        ref = "@" + ref.rsplit("/", 1)[1]
    try:
        c = await tg.call("getChat", chat_id=ref)
        me = await tg.call("getChatMember", chat_id=c["id"], user_id=db.get("bot_id"))
    except tg.TgError:
        return await show(ctx, "I cannot open that channel. Add me as an administrator first, then send it again.", kb([ADMIN]))
    if c["type"] == "channel" and not me.get("can_post_messages"):
        return await show(ctx, "I need the <b>Post messages</b> right in that channel.", kb([ADMIN]))
    if c["id"] != db.get("channel"):
        db.put("board_msg", None)
        db.run("UPDATE trades SET chan_msg=NULL WHERE status='open'")
    db.put("channel", c["id"])
    db.put("channel_name", c.get("title", ref))
    try:
        await notify.board()
    except tg.TgError as e:
        log.warning("scoreboard: %s", e)
    await channel(ctx, u)


async def broadcast(ctx, u, *_):
    await pad(ctx, u, "input")
    ask(u["id"], "bc")
    await show(ctx, "📣 <b>Broadcast</b>\n\nSend the message now. Text, photo, video, GIF, voice and files all work, with formatting.\n\n"
               "You will see a preview before anything is sent.", kb([btn("✖️ Cancel", "adm", "danger")]))


def audience():
    return [x["id"] for x in db.rows("SELECT * FROM users WHERE blocked=0") if allowed(x) and x["id"] != OWNER]


async def bc_menu(ctx, u, act=None):
    b = db.get("bc")
    if not b:
        return await admin(ctx, u)
    if act == "pin":
        b["pin"] = not b["pin"]
        db.put("bc", b)
    n, chan = len(audience()), db.get("channel")
    await show(ctx, f"📣 <b>Send this message?</b>\n\nUsers  <b>{n}</b>\nChannel  <b>{esc(db.get('channel_name') or 'not connected')}</b>",
               kb([btn(f"📌 Pin it: {'ON' if b['pin'] else 'OFF'}", "bcm:pin", on(b["pin"]))],
                  [btn(f"👥 Send to {n} users", "bcgo:users", "success")] if n else [],
                  [btn("📢 Send to channel", "bcgo:chan", "success")] if chan else [],
                  [btn("🌍 Send to both", "bcgo:both", "primary")] if chan and n else [], [btn("✖️ Cancel", "adm", "danger")]))


async def bcgo(ctx, u, target):
    with db.tx():
        b = db.get("bc")
        if not b:
            return
        to = (audience() if target in ("users", "both") else []) + ([db.get("channel")] if target in ("chan", "both") and db.get("channel") else [])
        db.put("bc", None)
        db.put("bc_ok", 0)
        for chat in to:
            db.queue({"k": "copy", "chat": chat, "from": b["chat"], "mid": b["mid"], "pin": b["pin"]}, prio=1)
        db.queue({"k": "bcdone", "chat": OWNER, "total": len(to)}, prio=1)
    await animate(ctx, "📣 <b>Broadcast started</b>")
    await admin(ctx, u)


def cap_text(c):
    return f"${c['capital']:,.0f}" if c["capital"] else "full balance"


async def capital(ctx, u, x=None):
    """How much of the BingX balance the bot may use for sizing exchange trades."""
    if x is not None:
        x = float(x)
        if x != 0 and not 5 <= x <= 10_000_000:
            return
        db.put("live", {**live.cfg(), "capital": x})
        return await live_menu(ctx, u)
    await pad(ctx, u, "live")
    ask(u["id"], "cap")
    c = live.cfg()
    b = lambda v, name: btn(name, f"cap:{v}", "success" if c["capital"] == v else "primary")
    await show(ctx, f"💼 <b>Trading balance</b>\n\nNow  <b>{cap_text(c)}</b>\n\nExchange trades are sized as if the account held this amount. "
               "If the account holds less, the smaller amount is used.\n\nChoose one, or type an amount from 5. It applies to new trades.",
               kb([b(v, f"${v:,}") for v in (15, 100, 500)], [b(v, f"${v:,}") for v in (1000, 5000, 10000)],
                  [btn("⚠️ Use full balance", "cap:0", "danger")], [btn("⬅️ Exchange", "live")]))


async def live_menu(ctx, u, act=None):
    await pad(ctx, u, "live")
    ask(u["id"], "")
    c = live.cfg()
    step = {"risk": (0.25, 0.5, 1.0), "lev": (1, 2, 3, 5, 10, 20), "max_open": (1, 2, 3, 4, 6), "day_stop": (2.0, 3.0, 5.0)}
    note = ""
    if act in step:
        v = step[act]
        c[act] = v[(v.index(c[act]) + 1) % len(v)] if c[act] in v else v[0]
        db.put("live", c)
    elif act == "off":
        c["mode"] = "off"
        db.put("live", c)
    elif act in ("demo", "real"):
        if not (bingx.KEY and bingx.SECRET):
            note = "Add your BingX API key first. Tap 🔑 API keys."
        elif act == "real" and not live.real_allowed():
            note = "Real trading is locked. Set ALLOW_REAL_TRADING=yes in Railway Variables to unlock it."
        else:
            try:
                a = await bingx.account(act)
                if act == "demo":
                    c["mode"] = "demo"
                    db.put("live", c)
                else:
                    ask(u["id"], "real")
                    n = db.stats(OWNER)["n"]
                    return await show(ctx, f"🚨 <b>Real money trading</b>\n\nFutures balance  <b>${a['balance']:,.2f}</b>\nRisk per trade  <b>{c['risk']}%</b> "
                                      f"(${live.base(c, a['balance']) * c['risk'] / 100:,.2f})\nTrading balance  <b>{cap_text(c)}</b>\nMost trades open  <b>{c['max_open']}</b>\nLeverage  <b>{c['lev']}x isolated</b>\n"
                                      f"Daily loss stop  <b>{c['day_stop']}%</b>\n\nThe bot will place and close orders by itself, set margin to isolated, and close a position if its stop-loss "
                                      f"cannot be placed. Losses can exceed the planned risk when price gaps.\n\nThis bot has <b>{n} of 200</b> test trades."
                                      "\n\nType <code>START REAL</code> to turn it on.", kb([btn("✖️ Cancel", "live", "danger")]))
            except bingx.BxError as e:
                note = f"BingX refused the connection: {esc(str(e)[:150])}"
    elif act == "close":
        return await show(ctx, "Close every exchange position opened by this bot at market price?",
                          kb([btn("✅ Close all", "live:close!", "danger"), btn("✖️ Cancel", "live")]))
    elif act == "close!":
        try:
            note = f"Close sent for {await live.close_all() + await zc_live.close_all()} position(s). Resting zone limits are cancelled. Results follow in a moment."
        except bingx.BxError as e:
            note = f"BingX error: {esc(str(e)[:150])}. Check your positions on BingX."
    bal_ = ""
    if c["mode"] != "off":
        try:
            a = await bingx.account(c["mode"])
            bal_ = f"\nBalance  <b>{a['balance']:,.2f}</b>  ·  free {a['free']:,.2f}\nBot trades with  <b>${live.base(c, a['balance']):,.2f}</b>"
        except bingx.BxError as e:
            bal_ = f"\nBalance unavailable: {esc(str(e)[:80])}"
    n = db.one("SELECT COUNT(*) n FROM trades WHERE mode IN ('demo','real') AND status='open'")["n"] + len(zc_live.active("open"))
    mode_btn = lambda m, name: btn(f"✅ {name} (now)" if c["mode"] == m else name, f"live:{m}", "success" if c["mode"] == m else None)
    await show(ctx, f"💹 <b>Exchange trading</b>\n\nNow  <b>{mode_text()}</b>{bal_}\nOpen positions  <b>{n}</b>\n"
               f"API keys  {'✅ ' + keys.source() if bingx.KEY and bingx.SECRET else '➖ not added'}\n\n"
               "DEMO sends real orders to BingX using virtual VST money. Test that before REAL.\nOFF stops new entries. Open positions are still managed."
               + (f"\n\n⚠️ {note}" if note else ""),
               kb([mode_btn("off", "OFF"), mode_btn("demo", "DEMO"), mode_btn("real", "REAL")],
                  [btn(f"💼 Trading balance: {cap_text(c)}", "cap", "primary")],
                  [btn(f"Risk {c['risk']:g}%", "live:risk"), btn(f"Leverage {c['lev']}x", "live:lev")],
                  [btn(f"Max open {c['max_open']}", "live:max_open"), btn(f"REAL daily stop {c['day_stop']:g}%", "live:day_stop")],
                  [btn("🔌 Test BingX connection", "api", "primary"), btn("🔑 API keys", "keys", "primary")],
                  [btn("🧯 Close all positions", "live:close", "danger")] if n else [], [ADMIN]))


KEY_HELP = {100413: "API key is wrong, expired or deleted", 100419: "this server's IP is not in the key's whitelist",
            100001: "API secret is wrong", 100421: "clock mismatch", 100412: "signature missing"}


async def api_test(ctx, u, *_):
    """Read-only checks. No order is sent and no setting is changed."""
    await animate(ctx, "🔌 <b>Testing BingX</b>")
    out, good = [], True

    def fail(name, e):
        out.append(f"❌ <b>{name}</b>\n{KEY_HELP.get(e.code) or esc(str(e)[:120])}")
    t = time.time()
    try:
        c = await bingx.klines("BTC-USDT", limit=2)
        out.append(f"✅ <b>Live prices</b>\nBTC {render.price(c[-1]['c'])}, answered in {int((time.time() - t) * 1000)} ms")
    except (bingx.BxError, IndexError) as e:
        fail("Live prices", e if isinstance(e, bingx.BxError) else bingx.BxError(-1, "no candles returned"))
        good = False
    if not (bingx.KEY and bingx.SECRET):
        out.append("➖ <b>API keys</b>\nNot added. Paper trading does not need them.")
        good = False
    else:
        try:
            await bingx.sync_time()
            p = await bingx.signed("real", "GET", "/openApi/v1/account/apiRestrictions")
            yes = lambda k: str(p.get(k)).lower() == "true"
            out.append("✅ <b>API key accepted</b>")
            out.append("✅ <b>Futures permission</b>\nON" if yes("enableFutures") else
                       "❌ <b>Futures permission</b>\nOFF. Turn on Perpetual Futures Trading for this key.")
            good = good and yes("enableFutures")
            if yes("enableWithdrawals"):
                out.append("🚨 <b>Withdraw permission is ON</b>\nTurn it off in BingX. The bot never needs it.")
        except bingx.BxError as e:
            fail("API key", e)
            good = False
        for m, name, unit in (("demo", "Demo account", "VST"), ("real", "Real futures account", "USDT")):
            try:
                a = await bingx.account(m)
                out.append(f"✅ <b>{name}</b>\nBalance {a['balance']:,.2f} {unit}")
            except bingx.BxError as e:
                fail(name, e)
                good = good and m != "demo"
    end = "Ready for DEMO." if good else "DEMO is not ready yet." if bingx.KEY else ""
    await show(ctx, "🔌 <b>BingX connection test</b>\n\n" + "\n\n".join(out) + f"\n\n{end}\nExchange trading: <b>{mode_text()}</b>\n"
               f"<i>Checked {render.when(db.now_ms())}. No order was sent.</i>",
               kb([btn("🔄 Test again", "api", "primary"), btn("⬅️ Exchange", "live")]))


PENDING = {}                # the API key is held in memory only while the secret is being asked for


def exchange_busy():
    return bool(db.one("SELECT 1 x FROM trades WHERE mode IN ('demo','real') AND status IN ('open','pending')") or zc_live.active("rest", "open"))


async def keys_menu(ctx, u, act=None):
    PENDING.pop("key", None)
    ask(u["id"], "")
    if act in ("add", "del", "del!") and exchange_busy():
        await pad(ctx, u, "live")
        return await show(ctx, "Turn Exchange trading OFF, wait a minute and close all exchange positions before changing the API keys.", kb([btn("⬅️ Exchange", "live")]))
    if act == "add":
        await pad(ctx, u, "keys")
        ask(u["id"], "key")
        return await show(ctx, "🔑 <b>Step 1 of 2</b>\n\nPaste your BingX <b>API Key</b>.\n\n"
                          "Use a key with only <b>Read</b> and <b>Perpetual Futures Trading</b>. A key that can withdraw is refused.\n\n"
                          "<i>I delete your message right after reading it.</i>", kb([btn("✖️ Cancel", "live", "danger")]))
    if act == "del":
        return await show(ctx, "Remove the BingX keys saved in this bot? Exchange trading will be turned OFF.",
                          kb([btn("🗑 Remove keys", "keys:del!", "danger"), btn("✖️ Cancel", "keys")]))
    if act == "del!":
        keys.remove()
        db.put("live", {**live.cfg(), "mode": "off"})
    await pad(ctx, u, "live")
    have = f"✅ {keys.source()}, ending in <code>{esc(bingx.KEY[-4:])}</code>" if bingx.KEY else "➖ not added"
    await show(ctx, f"🔑 <b>BingX API keys</b>\n\nStatus: {have}\n\nSaved keys are encrypted on your server and are not included in backups. "
               "If you change the bot token, add them again.",
               kb([btn("🔑 Replace keys" if bingx.KEY else "➕ Add keys", "keys:add", "success")],
                  [btn("🗑 Remove keys", "keys:del", "danger")] if db.get("api") else [], [btn("🔌 Test", "api", "primary"), btn("⬅️ Exchange", "live")]))


async def take_key(ctx, u, m, text):
    """Reads a pasted key or secret, deletes the message, checks the pair with BingX, then saves it."""
    try:
        await tg.call("deleteMessage", chat_id=ctx["chat"], message_id=m["message_id"])
    except tg.TgError:
        await tg.send(ctx["chat"], "⚠️ I could not delete your message. Please delete it yourself now.")
    if not re.fullmatch(r"[A-Za-z0-9_\-]{20,200}", text):
        return await show(ctx, "That does not look like a BingX key. Copy it again without spaces and paste it here.", kb([btn("✖️ Cancel", "live", "danger")]))
    if u["state"] == "key" or "key" not in PENDING:
        if u["state"] == "secret":                      # the bot restarted between the two steps
            return await keys_menu(ctx, u, "add")
        PENDING["key"] = text
        ask(u["id"], "secret")
        return await show(ctx, "🔑 <b>Step 2 of 2</b>\n\nNow paste your BingX <b>Secret Key</b>.\n\n<i>I delete this message too.</i>",
                          kb([btn("✖️ Cancel", "live", "danger")]))
    key = PENDING.pop("key")
    ask(u["id"], "")
    if exchange_busy():
        return await keys_menu(ctx, u, "add")
    async with live.lock:
        old = bingx.KEY, bingx.SECRET
        bingx.KEY, bingx.SECRET = key, text
        problem = ""
        try:
            await bingx.sync_time()
            p = await bingx.signed("real", "GET", "/openApi/v1/account/apiRestrictions")
            yes = lambda k: str(p.get(k)).lower() == "true"
            if yes("enableWithdrawals"):
                problem = "This key can <b>withdraw</b> money. Turn that permission off in BingX, then add it again."
            elif not yes("enableFutures"):
                problem = "This key has no <b>Perpetual Futures Trading</b> permission. Turn it on in BingX, then add it again."
        except bingx.BxError as e:
            problem = KEY_HELP.get(e.code) or f"BingX did not accept the check: {esc(str(e)[:120])}"
        if problem:
            bingx.KEY, bingx.SECRET = old
        else:
            keys.save(key, text)
            db.put("live", {**live.cfg(), "mode": "off"})
    if problem:
        await pad(ctx, u, "live")
        return await show(ctx, f"❌ <b>Keys not saved</b>\n\n{problem}", kb([btn("🔑 Try again", "keys:add", "primary"), btn("⬅️ Exchange", "live")]))
    await pad(ctx, u, "live")
    await api_test(ctx, u)


async def send_backup(chat=None):
    data = db.backup()
    await tg.media(chat or OWNER, "document", data, f"clexer_s12_{time.strftime('%Y%m%d_%H%M')}.db",
                   "💾 Backup of all trades, users and settings. API keys are not inside.\nTo restore, send this file back to me.")


async def backup_btn(ctx, u, *_):
    await send_backup(ctx["chat"])


async def restore(ctx, u, *_):
    st = u["state"]
    if not st.startswith("restore:"):
        return
    ask(u["id"], "")
    if exchange_busy():
        return await show(ctx, "Turn Exchange trading OFF and close all exchange positions before restoring a backup.", kb([ADMIN]))
    f = await tg.call("getFile", file_id=st[8:])
    async with tg.session.get(f"{tg.BASE}/file/bot{tg.TOKEN}/{f['file_path']}") as r:
        data = await r.read()
    async with engine.lock, live.lock, zc.lock, zc_live.lock:
        keep = {k: db.get(k) for k in ("offset", "bot_id", "api")}
        try:
            db.restore(data)
        except ValueError as e:
            return await show(ctx, str(e), kb([ADMIN]))
        db.run("DELETE FROM outbox")
        zc.engines.clear()
        zc.done.clear()
        for k, v in {**keep, "owner": OWNER, "live": {**live.cfg(), "mode": "off"}}.items():
            db.put(k, v)
        ensure_user(OWNER, "Owner")
        db.run("DELETE FROM kv WHERE k LIKE 'ui:%'")
    await show(ctx, "✅ Backup restored. Exchange trading is OFF.", kb([ADMIN]))


# ---------------------------------------------------------------- routing

USER = {"home": home, "open": open_trades, "hist": history, "stats": stats, "radar": radar, "rules": rules, "set": settings,
        "tog": toggle, "bal": bal, "balok": balok, "reset": reset, "resetgo": resetgo, "lev": lev, "mult": mult, "csv": send_csv, "keypad": keypad}
OWNER_ONLY = {"adm": admin, "coins": coins, "coin": coin, "coinadd": coinadd, "users": users, "user": user_, "chan": channel,
              "chanset": connect_channel, "bc": broadcast, "bcm": bc_menu, "bcgo": bcgo, "live": live_menu, "backup": backup_btn, "api": api_test, "keys": keys_menu, "cap": capital,
              "restore": restore, "pub": lambda c, u, *_: flip(c, u, "public"), "pause": lambda c, u, *_: flip(c, u, "paused")}


USER.update(zc_ui.USER)
OWNER_ONLY.update(zc_ui.OWNER_ONLY)
zc_ui.show, zc_ui.pad, zc_ui.is_owner = show, pad, is_owner


def ensure_user(uid, name):
    if not db.user(uid):
        db.insert("users", id=uid, name=name, created=int(time.time()))
    return db.user(uid)


async def gate(ctx, u):
    if u["status"] == "banned":
        return
    await show(ctx, "🔒 <b>CLEXER S12 is private right now.</b>\n\nYou can ask the owner for access.", kb([btn("🙋 Request access", "request", "primary")]))


async def on_button(q):
    who, msg = q["from"], q.get("message")
    asyncio.create_task(quiet(tg.call("answerCallbackQuery", callback_query_id=q["id"])))
    if not msg or msg["chat"]["type"] != "private":
        return
    ctx = {"chat": msg["chat"]["id"], "mid": msg["message_id"] if "text" in msg else None,
           "photo": msg["message_id"] if "photo" in msg else None}
    u = ensure_user(who["id"], who.get("first_name", ""))
    name, *args = q.get("data", "").split(":")
    if name == "request" and u["status"] == "ok" and not allowed(u):
        if db.get(f"asked:{u['id']}", 0) < time.time() - 86400:
            db.put(f"asked:{u['id']}", time.time())
            await tg.send(OWNER, f"🙋 <b>{esc(u['name'] or '')}</b> (<code>{u['id']}</code>) asks for access.",
                          kb([btn("✅ Allow", f"user:{u['id']}:ok", "success"), btn("🚫 Ban", f"user:{u['id']}:ban", "danger")]))
        return await show(ctx, "🙋 Request sent. You will get a message here when it is approved.")
    if not allowed(u):
        return await gate(ctx, u)
    fn = USER.get(name) or (OWNER_ONLY.get(name) if is_owner(u["id"]) else None)
    if fn:
        await fn(ctx, u, *args)


async def on_message(m):
    if m["chat"]["type"] != "private" or "from" not in m:
        return
    uid, ctx = m["from"]["id"], {"chat": m["chat"]["id"], "mid": None}
    u = ensure_user(uid, m["from"].get("first_name", ""))
    db.set_user(uid, name=m["from"].get("first_name", ""), blocked=0)
    if not allowed(u):
        return await gate(ctx, u)
    text = (m.get("text") or "").strip()
    if u["state"] in ("key", "secret") and is_owner(uid) and text and not text.startswith("/") and not pads.find(text, u, True):
        ctx["mid"] = db.get(f"ui:{uid}", {}).get("menu")
        return await take_key(ctx, u, m, text)
    action = pads.find(text, u, is_owner(uid)) if text else None
    if action:                                          # a keypad tap works like the matching menu button
        await quiet(tg.call("deleteMessage", chat_id=ctx["chat"], message_id=m["message_id"]))
        ctx["drop"] = db.get(f"ui:{uid}", {}).get("menu")
        name, *args = action.split(":")
        fn = USER.get(name) or (OWNER_ONLY.get(name) if is_owner(uid) else None)
        return await fn(ctx, db.user(uid), *args)
    cmd = text.split()[0].split("@")[0].lower() if text.startswith("/") else ""
    menu = {"/start": home, "/menu": home, "/trades": open_trades, "/stats": stats, "/market": radar, "/settings": settings, "/keypad": keypad}
    if cmd in ("/start", "/menu"):                      # bring the keypad back even if the chat was cleared
        ui = db.get(f"ui:{uid}", {})
        db.put(f"ui:{uid}", {k: v for k, v in ui.items() if k != "sig"})
    if cmd == "/start":
        w = await tg.send(ctx["chat"], "⚡")
        ctx["mid"] = w["message_id"]
        await animate(ctx, "<b>CLEXER S12</b>", ("▱▱▱▱▱", "▰▰▱▱▱", "▰▰▰▰▰"))
    if cmd in menu:
        return await menu[cmd](ctx, u)
    if cmd == "/admin" and is_owner(uid):
        return await admin(ctx, u)
    st = u["state"]
    if is_owner(uid):
        doc = m.get("document") or {}
        if st != "bc" and doc.get("file_name", "").endswith(".db"):
            ask(uid, "restore:" + doc["file_id"])
            return await show(ctx, "Replace <b>all current data</b> with this backup? The current database is kept on the volume as a copy.",
                              kb([btn("♻️ Restore", "restore", "danger"), btn("✖️ Cancel", "adm")]))
        if st == "bc":
            ask(uid, "")
            db.put("bc", {"chat": m["chat"]["id"], "mid": m["message_id"], "pin": False})
            await tg.call("copyMessage", chat_id=uid, from_chat_id=m["chat"]["id"], message_id=m["message_id"])
            return await bc_menu(ctx, u)
        if st == "zccoin" and text:
            return await zc_ui.add(ctx, u, text)
        if st == "coin":
            return await add_coins(ctx, u, text)
        if st == "chan" and text:
            return await connect_channel(ctx, u, text)
        if st == "cap":
            num = re.sub(r"[$,\s]", "", text)
            if re.fullmatch(r"\d+(\.\d+)?", num) and 5 <= float(num) <= 10_000_000:
                return await capital(ctx, u, num)
            return await show(ctx, "Send an amount from 5 to 10,000,000.", kb([btn("⬅️ Exchange", "live")]))
        if st == "real":
            ask(uid, "")
            if text == "START REAL" and live.real_allowed():
                db.put("live", {**live.cfg(), "mode": "real"})
                await tg.send(ctx["chat"], "🟢 Real trading is <b>ON</b>.")
            return await live_menu(ctx, u)
    if st in ("bal", "lev"):
        num = re.sub(r"[$,x\s]", "", text.lower())
        if re.fullmatch(r"\d+(\.\d+)?", num):
            if st == "bal" and 10 <= float(num) <= 10_000_000:
                return await balok(ctx, u, num)
            if st == "lev" and num.isdigit() and 1 <= int(num) <= 125:
                return await lev(ctx, u, num)
        return await show(ctx, "Send a number from 10 to 10,000,000." if st == "bal" else "Send a whole number from 1 to 125.")
    await home(ctx, u)


async def on_member(x):
    chat, new = x["chat"], x["new_chat_member"]
    if chat["type"] == "channel" and new["status"] == "administrator" and is_owner(x["from"]["id"]) and chat["id"] != db.get("channel"):
        await tg.send(OWNER, f"📢 I was added to <b>{esc(chat.get('title', ''))}</b>. Post S12 trades there?",
                      kb([btn("✅ Connect", f"chanset:{chat['id']}", "success"), btn("✖️ Not now", "adm")]))


async def quiet(coro):
    try:
        await coro
    except tg.TgError:
        pass


async def handle(up):
    src = up.get("callback_query") or up.get("message") or up.get("my_chat_member")
    if not src:
        return
    who = src.get("from", {}).get("id", 0)
    async with locks.setdefault(who, asyncio.Lock()):
        try:
            if "callback_query" in up:
                await on_button(src)
            elif "message" in up:
                await on_message(src)
            else:
                await on_member(src)
        except tg.TgError as e:
            log.warning("reply failed: %s", e)
        except Exception:
            log.exception("update failed")
            if is_owner(who):
                await quiet(tg.send(OWNER, "Something went wrong with that button. Details are in the Railway log."))


async def updates():
    tasks = set()
    while True:
        try:
            ups = await tg.call("getUpdates", http_timeout=45, offset=db.get("offset", 0), timeout=30,
                                allowed_updates=["message", "callback_query", "my_chat_member"])
            for up in ups:
                db.put("offset", up["update_id"] + 1)
                t = asyncio.create_task(handle(up))
                tasks.add(t)
                t.add_done_callback(tasks.discard)
        except tg.TgError as e:
            if e.code == 401:
                sys.exit("BOT_TOKEN is wrong. Copy it again from @BotFather.")
            if e.code == 409:
                log.warning("Another copy of this bot is running with the same token.")
            await asyncio.sleep(3)


async def daily_backup():
    while True:
        if time.time() - db.get("last_backup", 0) > 86400:
            try:
                await send_backup()
                db.put("last_backup", time.time())
            except tg.TgError as e:
                log.warning("backup not sent: %s", e)
        await asyncio.sleep(600)


async def main():
    if not tg.TOKEN or not OWNER:
        sys.exit("Set BOT_TOKEN and OWNER_ID in Railway Variables.")
    db.connect()
    db.put("owner", OWNER)
    ensure_user(OWNER, "Owner")
    if not db.get("s12_stopped_v1"):                    # one time only: owner asked to stop S12 and run Zone Confirmation
        db.put("paused", True)
        db.put("s12_stopped_v1", True)
    if not db.get("lev_1x_done"):                       # one time only: owner asked for 1x leverage
        with db.tx():
            db.set_user(OWNER, leverage=1)
            db.put("live", {**live.cfg(), "lev": 1})
            db.put("lev_1x_done", True)
    async with aiohttp.ClientSession(trust_env=True) as s:
        tg.session = bingx.session = s
        while True:
            try:
                me = await tg.call("getMe")
                break
            except tg.TgError as e:
                if e.code in (401, 404):
                    sys.exit("BOT_TOKEN is wrong. Copy it again from @BotFather.")
                await asyncio.sleep(5)
        db.put("bot_id", me["id"])
        await quiet(tg.call("deleteWebhook"))
        await quiet(tg.call("setMyCommands", commands=[{"command": c, "description": d} for c, d in (
            ("menu", "Main menu"), ("trades", "Open trades"), ("stats", "Results"), ("market", "Live market"), ("settings", "Settings"), ("keypad", "Hide or show the keypad"))]))
        if not keys.load():
            db.queue({"k": "text", "chat": OWNER, "text": "⚠️ The saved BingX keys cannot be opened, because the bot token changed. Add them again in 🔑 API keys."})
        if bingx.KEY:
            try:
                await bingx.sync_time()
            except bingx.BxError as e:
                log.warning("BingX time: %s", e)
        n = db.one("SELECT COUNT(*) n FROM trades")["n"]
        db.queue({"k": "text", "chat": OWNER, "text": f"🟢 <b>CLEXER S12 is online.</b> {n} trades in storage." if storage_ok() else
                  "🚨 <b>No Railway volume is connected.</b>\nAll data will be lost on the next redeploy. Add a volume with mount path <code>/data</code> to this service."})
        log.info("Started @%s, data in %s", me.get("username"), db.DATA_DIR)
        jobs = [asyncio.create_task(j) for j in (updates(), notify.loop(), engine.scan_loop(), engine.paper_loop(POLL), live.loop(), daily_backup(), zc.loop(), zc_live.loop())]
        stop = asyncio.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        waiter = asyncio.create_task(stop.wait())
        done, _ = await asyncio.wait([*jobs, waiter], return_when=asyncio.FIRST_COMPLETED)
        async with engine.lock, live.lock:              # let a running trade step finish before stopping
            for j in jobs:
                j.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        db.con.close()
        for d in done:
            if d is not waiter and d.exception():
                raise d.exception()


if __name__ == "__main__":
    asyncio.run(main())
