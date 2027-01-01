"""CLEXER bot: Telegram menus and start-up. Run with: python main.py"""
import asyncio
import logging
import os
import re
import signal
import sys
import time

import aiohttp

import bingx
import bt
import db
import keys
import notify
import pads
import render
import tg
import zc
import zc_live
import zc_ui
from notify import esc, money
from tg import btn, kb

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("main")
OWNER = int(os.getenv("OWNER_ID", "0") or 0)
BACK, SYS = btn("⬅️ Home", "home"), btn("⬅️ System", "sys")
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
    return {"off": "⚪ OFF", "demo": "🧪 DEMO is ON", "real": "💵 REAL MONEY is ON"}[zc_live.mode()]


def ask(uid, state):
    db.set_user(uid, state=state)


# ---------------------------------------------------------------- shared screens

async def home(ctx, u, *_):
    await pad(ctx, u, "main")
    ask(u["id"], "")
    s = await zc_ui.summary()
    waiting = db.one("SELECT COUNT(*) n FROM zc_trades WHERE status='limit'")["n"]
    r = zc.readiness()
    text = (f"🏠 <b>CLEXER</b>\n\n💼 Balance  <b>${s['balance']:,.2f}</b>\n"
            f"{'📈' if s['total'] >= 0 else '📉'} <b>{money(s['total'])}  ({s['grow']:+.2f}%)</b>\n📅 Today  <b>{money(s['today'])}</b>\n\n"
            f"Open  <b>{s['open']}</b>   ·   waiting  <b>{waiting}</b>\nWins  <b>{s['wins']}</b>   ·   losses  <b>{s['losses']}</b>\n\n"
            f"🏁 Progress  <b>{r['percent']:.0f}%</b>\n<code>{zc_ui.bar(r['percent'] / 100, 14)}</code>")
    if is_owner(u["id"]):
        m = zc_live.mode()
        text += f"\n\n🏦 BingX  <b>{m.upper()}</b>"
        if m != "off":
            text += f"  ·  <b>{s[m]['net'] + s[m]['run']:+,.2f} {zc_live.unit(m)}</b>"
    await show(ctx, text, kb(
        [btn("📈 Trades", "zc", "primary"), btn("📊 Results", "res", "primary")],
        ([btn("👑 Admin", "adm", "primary")] if is_owner(u["id"]) else []) + [btn("⚙️ Settings", "set", "primary")]))


async def settings(ctx, u, *_):
    await pad(ctx, u, "set")
    ask(u["id"], "")
    u = db.user(u["id"])
    await show(ctx, "🏠 › ⚙️ <b>Settings</b>\n\n" + zc_ui.light(u["images"], "Images") + zc_ui.light(u["anim"], "Animations") + zc_ui.light(not pads.hidden(u["id"]), "Keypad"),
               kb([btn(f"🖼 Images: {'ON' if u['images'] else 'OFF'}", "tog:images", on(u["images"])),
                   btn(f"🎬 Animations: {'ON' if u['anim'] else 'OFF'}", "tog:anim", on(u["anim"]))],
                  [btn(f"⌨️ Keypad: {'OFF' if pads.hidden(u['id']) else 'ON'}", "keypad:set", on(not pads.hidden(u["id"])))], [BACK]))


async def toggle(ctx, u, key="images", *_):
    key = "anim" if key == "anim" else "images"
    db.set_user(u["id"], **{key: 0 if u[key] else 1})
    await settings(ctx, u)


# ---------------------------------------------------------------- user screens

async def keypad(ctx, u, back="home"):
    """Hide or show the keypad under the chat box. The choice is remembered."""
    if pads.hidden(u["id"]):
        db.put(f"nopad:{u['id']}", False)
    else:
        await pads.hide(ctx, u["id"])
    await (settings if back == "set" else home)(ctx, u)


# ---------------------------------------------------------------- owner screens

async def admin(ctx, u, *_):
    """Dashboard: only what is running, ON or OFF. Details are inside each button, explanations in Help."""
    await pad(ctx, u, "adm")
    ask(u["id"], "")
    c, m, L = zc.cfg(), zc_live.mode(), zc_ui.light
    text = ("🏠 › 👑 <b>Admin</b>\n\n💹 <b>Trading</b>\n" + L(c["on"], "Scanner", "RUNNING" if c["on"] else "PAUSED")
            + L(m == "demo", "BingX DEMO") + L(m == "real", "BingX REAL money")
            + "\n💬 <b>Messages</b>\n" + L(c["limits"], "My limit alerts") + L(c["fills"], "My trade alerts")
            + L(c["chan"] and db.get("channel"), "Channel posts")
            + "\n👥 <b>Users</b>\n" + L(db.get("public", False), "Open for everyone") + "\n🛠 <b>System</b>\n" + system_line())
    await show(ctx, text, kb([btn("💹 Trading", "tr", "primary"), btn("💬 Messages", "msgs", "primary")],
                             [btn("👥 Users", "users:0", "primary"), btn("🛠 System", "sys", "primary")], [BACK]))


async def messages_room(ctx, u, *_):
    """Admin > Messages: to me, to the channel, to all users."""
    await pad(ctx, u, "msgs")
    ask(u["id"], "")
    c, L = zc.cfg(), zc_ui.light
    await show(ctx, "👑 Admin › 💬 <b>Messages</b>\n\n" + L(c["limits"], "My limit alerts") + L(c["fills"], "My trade alerts")
               + L(c["chan"] and db.get("channel"), "Channel posts"),
               kb([btn("🔔 My alerts", "alerts", "primary")], [btn("📢 Channel", "chan", "primary")], [btn("📣 Broadcast", "bc", "primary")], [ADMIN]))


def system_line():
    bad = not storage_ok() or zc.health["error"] or zc_live.health["error"]
    return "🔴 <code>PROBLEM </code>see 🛠 System\n" if bad else zc_ui.light(True, "Storage and connection", "OK")


async def help_(ctx, u, *_):
    await pad(ctx, u, "sys")
    await show(ctx, "👑 Admin › 🛠 System › ❔ <b>Help</b>\n\n"
               "💹 <b>TRADING</b>\n"
               "<b>BingX</b>  OFF: paper only. DEMO: also virtual money. REAL: also your own USDT. Paper always runs.\n"
               "<b>Trade size</b>  Margin is your money in one trade. Leverage makes the trade that many times bigger.\n"
               "<b>Coins</b>  Pause the scanner, choose timeframes, add or ban coins. Turning a timeframe off cancels its waiting limits.\n\n"
               "💬 <b>MESSAGES</b>\n"
               "<b>My alerts</b>  What you get in this chat.\n"
               "<b>Channel</b>  What is posted in your channel. Dollar amounts are never shown there.\n"
               "<b>Broadcast</b>  One message to all users.\n\n"
               "👥 <b>USERS</b>\nAllow or ban people, open the bot for everyone or keep it private.\n\n"
               "🛠 <b>SYSTEM</b>\nProblems, backup and BingX test. To restore a backup, send its file to me.", kb([SYS]))


async def system(ctx, u, *_):
    await pad(ctx, u, "sys")
    ask(u["id"], "")
    ago = lambda t: f"{int(time.time() - t)}s ago" if t else "not yet"
    L = zc_ui.light
    text = ("👑 Admin › 🛠 <b>System</b>\n\n" + (L(True, "Storage", "SAFE") if storage_ok() else "🔴 <code>MISSING </code>Storage: data is lost on redeploy\n")
            + f"\nLast coin scan  {ago(zc.health['scan'])}\nLast BingX check  {ago(zc_live.health['ok'])}")
    for name, h in (("Scan problem", zc.health), ("BingX problem", zc_live.health)):
        if h["error"]:
            text += f"\n\n🔴 {name}\n<code>{esc(h['error'][:150])}</code>"
    await show(ctx, text, kb([btn("💾 Backup", "backup", "primary"), btn("🔌 Test BingX", "api", "primary")], [btn("❔ Help", "help", "primary"), btn("🔄 Refresh", "sys")], [ADMIN]))


async def flip(ctx, u, key):
    db.put(key, not db.get(key, False))
    await users(ctx, u)


async def users(ctx, u, page="0"):
    await pad(ctx, u, "adm")
    page, size = int(page), 10
    us = db.rows("SELECT * FROM users WHERE id<>? ORDER BY created DESC LIMIT ? OFFSET ?", OWNER, size + 1, page * size)
    b = [[btn(f"{'🚫' if x['status'] == 'banned' else '✅' if allowed(x) else '⏳'} {(x['name'] or str(x['id']))[:28]}", f"user:{x['id']}",
              "danger" if x["status"] == "banned" else "success" if allowed(x) else None)] for x in us[:size]]
    nav = ([btn("◀️", f"users:{page - 1}")] if page else []) + ([btn("▶️", f"users:{page + 1}")] if len(us) > size else [])
    pub = db.get("public", False)
    b.insert(0, [btn("🔒 Make the bot private" if pub else "🔓 Make the bot public", "pub", "danger" if pub else "success")])
    await show(ctx, f"👑 Admin › 👥 <b>Users</b>\n\n{zc_ui.light(pub, 'Open for everyone')}\n" + ("Tap a name to allow or ban.\n✅ has access   ⏳ waiting   🚫 banned" if us else "Nobody else has opened the bot yet."),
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
    await show(ctx, f"👑 Admin › 👥 Users › 👤 <b>{esc(x['name'] or '')}</b>\n<code>{uid}</code>\n\nAccess  <b>{'BANNED' if x['status'] == 'banned' else 'YES' if allowed(x) else 'NO'}</b>",
               kb([btn("✅ Allow", f"user:{uid}:ok", "success"), btn("🚫 Ban", f"user:{uid}:ban", "danger")], [btn("⬅️ Users", "users:0")]))


async def channel(ctx, u, act=None):
    await pad(ctx, u, "msgs")
    ask(u["id"], "chan")
    flags = {"images": ("chan_images", True), "anim": ("chan_anim", True), "board": ("board", True), "day": ("day_score", True)}
    if act in flags:
        k, d = flags[act]
        db.put(k, not db.get(k, d))
        if act == "board" and db.get(k):
            await notify.board()
    elif act == "posts":
        db.put("zc", {**zc.cfg(), "chan": not zc.cfg()["chan"]})
    elif act == "off":
        for k in ("channel", "channel_name", "board_msg", "day_msg"):
            db.put(k, None)
    elif act == "test" and db.get("channel"):
        m = await tg.send(db.get("channel"), "🧪 Test post from CLEXER.")
        await tg.send(db.get("channel"), "↩️ Test reply. Trade results will be linked like this.", reply_to=m["message_id"])
    elif act == "board!":
        await notify.board(force=True)
    if not db.get("channel"):
        return await show(ctx, "👑 Admin › 💬 Messages › 📢 <b>Connect a channel</b>\n\n1. Open your channel, then Administrators, and add this bot.\n"
                          "2. Allow <b>Post messages</b> and <b>Edit messages</b> (needed for pins).\n"
                          "3. I will ask you here to confirm the channel.\n\nYou can also send the channel @username or ID here.", kb([btn("⬅️ Messages", "msgs")]))
    g = lambda name, a: btn(f"{name}: {'ON' if db.get(*flags[a]) else 'OFF'}", f"chan:{a}", on(db.get(*flags[a])))
    L = zc_ui.light
    await show(ctx, f"👑 Admin › 💬 Messages › 📢 <b>{esc(db.get('channel_name') or 'Channel')}</b>\n\n" + L(zc.cfg()["chan"], "Trade posts") + L(db.get("chan_images", True), "Images")
               + L(db.get("chan_anim", True), "Animations") + L(db.get("board", True), "Live scoreboard") + L(db.get("day_score", True), "Daily scoreboard, after midnight"),
               kb([btn(f"📣 Trade posts: {'ON' if zc.cfg()['chan'] else 'OFF'}", "chan:posts", on(zc.cfg()["chan"]))],
                  [g("🖼 Images", "images"), g("🎬 Animations", "anim")], [g("📋 Live score", "board"), g("📅 Daily score", "day")],
                  [btn("📋 New live scoreboard", "chan:board!", "primary")],
                  [btn("🧪 Send test", "chan:test", "primary"), btn("🔌 Disconnect", "chan:off", "danger")], [btn("⬅️ Messages", "msgs")]))


async def connect_channel(ctx, u, ref):
    ref = ref.strip()
    if re.fullmatch(r"(https?://)?t\.me/\w+", ref):
        ref = "@" + ref.rsplit("/", 1)[1]
    try:
        c = await tg.call("getChat", chat_id=ref)
        me = await tg.call("getChatMember", chat_id=c["id"], user_id=db.get("bot_id"))
    except tg.TgError:
        return await show(ctx, "I cannot open that channel. Add me as an administrator first, then send it again.", kb([btn("⬅️ Messages", "msgs")]))
    if c["type"] == "channel" and not me.get("can_post_messages"):
        return await show(ctx, "I need the <b>Post messages</b> right in that channel.", kb([btn("⬅️ Messages", "msgs")]))
    if c["id"] != db.get("channel"):
        db.put("board_msg", None)
        db.put("day_msg", None)
        db.run("UPDATE zc_trades SET chan_msg=NULL WHERE status IN ('limit','open')")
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
    await show(ctx, "👑 Admin › 💬 Messages › 📣 <b>Broadcast</b>\n\nSend the message now. Text, photo, video, GIF, voice and files all work, with formatting.\n\n"
               "You will see a preview before anything is sent.", kb([btn("✖️ Cancel", "msgs", "danger")]))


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
                  [btn("🌍 Send to both", "bcgo:both", "primary")] if chan and n else [], [btn("✖️ Cancel", "msgs", "danger")]))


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


async def key_problem():
    """Why this API key may not trade real money, or ''."""
    await bingx.sync_time()
    p = await bingx.signed("real", "GET", "/openApi/v1/account/apiRestrictions")
    yes = lambda k: str(p.get(k)).lower() == "true"
    if yes("enableWithdrawals"):
        return "This key can <b>withdraw</b> money. Turn that permission off in BingX, then add it again."
    if not yes("enableFutures"):
        return "This key has no <b>Perpetual Futures Trading</b> permission. Turn it on in BingX, then add it again."
    return ""


async def live_menu(ctx, u, act=None):
    """Where zone orders go: nowhere, the BingX demo account or the BingX real account."""
    ask(u["id"], "")
    await pad(ctx, u, "tr")
    note, c = "", zc.cfg()
    if act == "off":
        db.put("live", {"mode": "off"})
        note = "New orders stop and waiting ones are cancelled. Open BingX trades are still managed until they close."
    elif act in ("demo", "real", "real!") and not (bingx.KEY and bingx.SECRET):
        note = "Add your BingX API key first. Tap 🔑 API keys."
    elif act == "demo":
        try:
            await bingx.account("demo")
            db.put("live", {"mode": "demo"})
        except bingx.BxError as e:
            note = f"BingX refused the connection: {esc(str(e)[:150])}"
    elif act in ("real", "real!") and zc_live.mode() != "real":
        try:
            note, a = await key_problem(), await bingx.account("real")
        except bingx.BxError as e:
            note = f"BingX refused the connection: {esc(str(e)[:150])}"
        if not note and act == "real!":
            db.put("live", {"mode": "real", "confirmed": db.now_ms()})
        elif not note:
            n, r = db.one("SELECT COUNT(*) n FROM zc_trades WHERE status='limit'")["n"], zc.readiness()
            fit = min(n, zc_live.MAX_ORDERS, int(a["free"] / (c["margin"] * 1.05)))
            return await show(ctx, f"💵 <b>Turn on REAL money?</b>\n\nFutures balance  <b>{a['balance']:,.2f} USDT</b>  ·  free {a['free']:,.2f}\n"
                              f"Each trade  <b>${c['margin']:g} margin at {c['lev']:g}x</b>, a ${c['margin'] * c['lev']:,.2f} position\n"
                              f"Limits waiting now  <b>{n}</b>. Your free balance covers about <b>{fit}</b> of them, and they are sent right away.\n\n"
                              f"Strategy progress  <b>{r['percent']:.0f}%</b> ({r['level']})\n\n"
                              "Same rules as paper: SL 1.6 ATR, half closed at 50%, SL moved at 50% and 75%. "
                              "There is no daily loss limit. You can lose real money.",
                              kb([btn("💵 Yes, use REAL money", "live:real!", "danger")], [btn("💵 Change margin", "zcm", "primary"), btn("🎚 Change leverage", "zcv", "primary")],
                                 [btn("✖️ Cancel", "live")]))
    elif act == "close":
        return await show(ctx, "Close every BingX position of this bot at market price, demo and real, and cancel its waiting limits?",
                          kb([btn("✅ Close all", "live:close!", "danger"), btn("✖️ Cancel", "live")]))
    elif act == "close!":
        try:
            note = f"Close sent for {await zc_live.close_all()} position(s). Waiting limits are cancelled."
        except bingx.BxError as e:
            note = f"BingX error: {esc(str(e)[:150])}. Check your positions on BingX."
    m = zc_live.mode()
    text = "👑 Admin › 💹 Trading › 🏦 <b>BingX</b>\n\n" + zc_ui.light(m == "demo", "DEMO, virtual money") + zc_ui.light(m == "real", "REAL, your own money")
    if m != "off":
        try:
            a = await bingx.account(m)
            text += f"\nBalance  <b>{a['balance']:,.2f} {zc_live.unit(m)}</b>"
        except bingx.BxError as e:
            text += f"\nBalance unavailable: {esc(str(e)[:80])}"
    n = len(zc_live.active("open"))
    for a in zc_live.ACCTS:
        o, r = len(zc_live.active("open", only=a)), len(zc_live.active("rest", only=a))
        if o or r or a == m:
            text += f"\n{a.capitalize()}  <b>{o}</b> open, <b>{r}</b> waiting limits"
    if not (bingx.KEY and bingx.SECRET):
        text += "\nAPI key  <b>not added</b>"
    text += f"\n\n⚠️ {note}" if note else ""
    pick = lambda k, name: btn(f"✅ {name}" if m == k else name, f"live:{k}", "success" if m == k else None)
    await show(ctx, text, kb([pick("off", "OFF"), pick("demo", "DEMO"), pick("real", "REAL")], [btn("🔑 API key", "keys", "primary")],
                             [btn("🧯 Close all BingX trades", "live:close", "danger")] if n else [], [btn("⬅️ Trading", "tr")]))


def exchange_busy():
    return bool(zc_live.active("rest", "open"))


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
    await show(ctx, "👑 Admin › 🛠 System › 🔌 <b>BingX test</b>\n\n" + "\n\n".join(out) + f"\n\n{end}\nBingX trading: <b>{mode_text()}</b>\n"
               f"<i>Checked {render.when(db.now_ms())}. No order was sent.</i>",
               kb([btn("🔄 Test again", "api", "primary"), SYS]))


PENDING = {}                # the API key is held in memory only while the secret is being asked for


async def keys_menu(ctx, u, act=None):
    PENDING.pop("key", None)
    ask(u["id"], "")
    if act in ("add", "del", "del!") and exchange_busy():
        await pad(ctx, u, "tr")
        return await show(ctx, "Turn BingX trading OFF, wait a minute and close all BingX positions before changing the API keys.", kb([btn("⬅️ BingX", "live")]))
    if act == "add":
        await pad(ctx, u, "keys")
        ask(u["id"], "key")
        return await show(ctx, "🔑 <b>Step 1 of 2</b>\n\nPaste your BingX <b>API Key</b>.\n\n"
                          "Use a key with only <b>Read</b> and <b>Perpetual Futures Trading</b>. A key that can withdraw is refused.\n\n"
                          "<i>I delete your message right after reading it.</i>", kb([btn("✖️ Cancel", "live", "danger")]))
    if act == "del":
        return await show(ctx, "Remove the BingX keys saved in this bot? BingX trading will be turned OFF.",
                          kb([btn("🗑 Remove keys", "keys:del!", "danger"), btn("✖️ Cancel", "keys")]))
    if act == "del!":
        keys.remove()
        db.put("live", {"mode": "off"})
    await pad(ctx, u, "tr")
    have = f"✅ {keys.source()}, ending in <code>{esc(bingx.KEY[-4:])}</code>" if bingx.KEY else "➖ not added"
    await show(ctx, f"👑 Admin › 💹 Trading › 🏦 BingX › 🔑 <b>API key</b>\n\nStatus: {have}\n\nSaved keys are encrypted on your server and are not included in backups. "
               "If you change the bot token, add them again.",
               kb([btn("🔑 Replace keys" if bingx.KEY else "➕ Add keys", "keys:add", "success")],
                  [btn("🗑 Remove keys", "keys:del", "danger")] if db.get("api") else [], [btn("⬅️ BingX", "live")]))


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
    async with zc_live.lock:
        old = bingx.KEY, bingx.SECRET
        bingx.KEY, bingx.SECRET = key, text
        problem = ""
        try:
            problem = await key_problem()
        except bingx.BxError as e:
            problem = KEY_HELP.get(e.code) or f"BingX did not accept the check: {esc(str(e)[:120])}"
        if problem:
            bingx.KEY, bingx.SECRET = old
        else:
            keys.save(key, text)
            db.put("live", {"mode": "off"})
    if problem:
        await pad(ctx, u, "tr")
        return await show(ctx, f"❌ <b>Keys not saved</b>\n\n{problem}", kb([btn("🔑 Try again", "keys:add", "primary"), btn("⬅️ BingX", "live")]))
    await pad(ctx, u, "tr")
    await api_test(ctx, u)


async def send_backup(chat=None):
    data = db.backup()
    await tg.media(chat or OWNER, "document", data, f"clexer_{time.strftime('%Y%m%d_%H%M')}.db",
                   "💾 Backup of all trades, users and settings. API keys are not inside.\nTo restore, send this file back to me.")


async def backup_btn(ctx, u, *_):
    await send_backup(ctx["chat"])


async def restore(ctx, u, *_):
    st = u["state"]
    if not st.startswith("restore:"):
        return
    ask(u["id"], "")
    if exchange_busy():
        return await show(ctx, "Turn BingX trading OFF and close all BingX positions before restoring a backup.", kb([ADMIN]))
    f = await tg.call("getFile", file_id=st[8:])
    async with tg.session.get(f"{tg.BASE}/file/bot{tg.TOKEN}/{f['file_path']}") as r:
        data = await r.read()
    async with zc.lock, zc_live.lock:
        keep = {k: db.get(k) for k in ("offset", "bot_id", "api")}
        try:
            db.restore(data)
        except ValueError as e:
            return await show(ctx, str(e), kb([ADMIN]))
        db.run("DELETE FROM outbox")
        zc.engines.clear()
        zc.done.clear()
        for k, v in {**keep, "owner": OWNER, "live": {"mode": "off"}}.items():
            db.put(k, v)
        ensure_user(OWNER, "Owner")
        db.run("DELETE FROM kv WHERE k LIKE 'ui:%'")
    await show(ctx, "✅ Backup restored. BingX trading is OFF.", kb([ADMIN]))


# ---------------------------------------------------------------- routing

USER = {"home": home, "set": settings, "tog": toggle, "keypad": keypad}
OWNER_ONLY = {"adm": admin, "sys": system, "msgs": messages_room, "help": help_, "users": users, "user": user_, "chan": channel, "chanset": connect_channel, "bc": broadcast, "bcm": bc_menu,
              "bcgo": bcgo, "live": live_menu, "backup": backup_btn, "api": api_test, "keys": keys_menu, "restore": restore,
              "pub": lambda c, u, *_: flip(c, u, "public")}
USER.update(zc_ui.USER)
OWNER_ONLY.update(zc_ui.OWNER_ONLY)
zc_ui.show, zc_ui.pad, zc_ui.is_owner, zc_ui.animate, zc_ui.admin = show, pad, is_owner, animate, admin


def ensure_user(uid, name):
    if not db.user(uid):
        db.insert("users", id=uid, name=name, created=int(time.time()))
    return db.user(uid)


async def gate(ctx, u):
    if u["status"] == "banned":
        return
    await show(ctx, "🔒 <b>CLEXER is private right now.</b>\n\nYou can ask the owner for access.", kb([btn("🙋 Request access", "request", "primary")]))


async def on_button(q):
    who, msg = q["from"], q.get("message")
    asyncio.create_task(quiet(tg.call("answerCallbackQuery", callback_query_id=q["id"])))
    if not msg or msg["chat"]["type"] != "private":
        return
    ctx = {"chat": msg["chat"]["id"], "mid": msg["message_id"] if "text" in msg else None,
           "photo": msg["message_id"] if "photo" in msg or "animation" in msg else None}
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
    menu = {"/start": home, "/menu": home, "/trades": zc_ui.trades, "/stats": zc_ui.results, "/settings": settings, "/keypad": keypad}
    if cmd in ("/start", "/menu"):                      # bring the keypad back even if the chat was cleared
        ui = db.get(f"ui:{uid}", {})
        db.put(f"ui:{uid}", {k: v for k, v in ui.items() if k != "sig"})
    if cmd == "/start":
        w = await tg.send(ctx["chat"], "⚡")
        ctx["mid"] = w["message_id"]
        await animate(ctx, "<b>CLEXER</b>", ("▱▱▱▱▱", "▰▰▱▱▱", "▰▰▰▰▰"))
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
        if st == "zcstart" and text:
            return await zc_ui.wallet(ctx, u, text)
        if st in ("zcmargin", "zclev") and text:
            return await zc_ui.set_size(ctx, u, "margin" if st == "zcmargin" else "lev", text)
        if st == "zccoin" and text:
            return await zc_ui.add(ctx, u, text)
        if st == "chan" and text:
            return await connect_channel(ctx, u, text)
    await home(ctx, u)


async def on_member(x):
    chat, new = x["chat"], x["new_chat_member"]
    if chat["type"] == "channel" and new["status"] == "administrator" and is_owner(x["from"]["id"]) and chat["id"] != db.get("channel"):
        await tg.send(OWNER, f"📢 I was added to <b>{esc(chat.get('title', ''))}</b>. Connect it to this bot?",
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


def old_s12():
    """One time after the update: S12 is gone, so tell the owner about positions it may have left on the demo account."""
    if db.get("s12_removed") or not db.one("SELECT 1 x FROM sqlite_master WHERE type='table' AND name='trades'"):
        return
    left = db.rows("SELECT symbol,side FROM trades WHERE mode<>'paper' AND status IN ('open','pending')")
    db.put("s12_removed", True)
    if left:
        names = ", ".join(f"{x['symbol']} {x['side']}" for x in left)
        db.queue({"k": "text", "chat": OWNER, "text": f"⚠️ <b>S12 is removed.</b>\nThese old S12 trades may still be open on BingX: {names}.\n"
                  "Their SL and TP stay on BingX, but the 4-hour close no longer runs. Close them there if you do not want them."})


async def main():
    if not tg.TOKEN or not OWNER:
        sys.exit("Set BOT_TOKEN and OWNER_ID in Railway Variables.")
    db.connect()
    db.put("owner", OWNER)
    ensure_user(OWNER, "Owner")
    if not db.get("one_pos_v1"):
        with db.tx():
            zc_live.repair()
            db.put("one_pos_v1", True)
    if not db.get("one_tf_v1"):
        with db.tx():
            zc.split_overlaps()
            db.put("one_tf_v1", True)
    if db.get("zc", {}).get("demo") is False:          # the old second switch for BingX orders is gone: keep them OFF
        db.put("live", {"mode": "off"})
        db.put("zc", {k: v for k, v in zc.cfg().items() if k != "demo"})
    if not db.get("chan_on_v1"):                        # one time only: owner asked to post everything to the connected channel
        db.put("zc", {**zc.cfg(), "chan": True})
        db.put("chan_on_v1", True)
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
            ("menu", "Main menu"), ("trades", "Open trades"), ("stats", "Results"), ("settings", "Settings"), ("keypad", "Hide or show the keypad"))]))
        if not keys.load():
            db.queue({"k": "text", "chat": OWNER, "text": "⚠️ The saved BingX keys cannot be opened, because the bot token changed. Add them again in 🔑 API keys."})
        if bingx.KEY:
            try:
                await bingx.sync_time()
            except bingx.BxError as e:
                log.warning("BingX time: %s", e)
        n = db.one("SELECT COUNT(*) n FROM zc_trades")["n"]
        old_s12()
        db.queue({"k": "text", "chat": OWNER, "text": f"🟢 <b>CLEXER is online.</b> {n} trades in storage." if storage_ok() else
                  "🚨 <b>No Railway volume is connected.</b>\nAll data will be lost on the next redeploy. Add a volume with mount path <code>/data</code> to this service."})
        log.info("Started @%s, data in %s", me.get("username"), db.DATA_DIR)
        jobs = [asyncio.create_task(j) for j in (updates(), notify.loop(), notify.daily_loop(), daily_backup(), zc.loop(), zc_live.loop(), bt.first_run())]
        stop = asyncio.Event()
        for sig in (signal.SIGTERM, signal.SIGINT):
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        waiter = asyncio.create_task(stop.wait())
        done, _ = await asyncio.wait([*jobs, waiter], return_when=asyncio.FIRST_COMPLETED)
        async with zc_live.lock:                        # let a running trade step finish before stopping
            for j in jobs:
                j.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        db.con.close()
        for d in done:
            if d is not waiter and d.exception():
                raise d.exception()


if __name__ == "__main__":
    asyncio.run(main())
