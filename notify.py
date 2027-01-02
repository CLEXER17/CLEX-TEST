"""Durable sender: alerts wait in the database until Telegram accepts them, so a redeploy loses none."""
import asyncio
import html
import json
import logging
import time
from decimal import Decimal

import db
import render
import tg
import zc
import zc_live

log = logging.getLogger("notify")
last_error = {"t": 0, "text": ""}


def money(x):
    return f"{'-' if x < 0 else '+'}${abs(x):,.2f}"


def board_text():
    s = zc.stats()
    n = db.one("SELECT COUNT(*) n FROM zc_trades WHERE status='open'")["n"]
    return (f"📌 <b>CLEXER paper scoreboard</b>\n\nClosed trades  <b>{s['n']}</b>\nOpen now  <b>{n}</b>\n"
            f"Wins  <b>{s['wins']}</b>  ·  losses  <b>{s['losses']}</b>\nWin rate  <b>{s['wr']:.0f}%</b>\n"
            f"Balance growth  <b>{100 * s['net'] / s['start']:+.2f}%</b>\n\n"
            f"<i>A trade counts as a win once half was booked in profit. Updated {render.when(db.now_ms())}. Paper results only.</i>")


async def board(force=False):
    """One pinned channel message that keeps itself up to date."""
    chan = db.get("channel")
    if not chan or not db.get("board", True):
        return
    mid = db.get("board_msg")
    if mid and not force:
        try:
            await tg.edit(chan, mid, board_text())
            return
        except tg.TgError as e:
            if "not found" not in e.text:
                return
    m = await tg.send(chan, board_text())
    db.put("board_msg", m["message_id"])
    await tg.pin(chan, m["message_id"])


DAY = 86_400_000
SHIFT = 19_800_000                                                          # IST is 5:30 ahead of UTC
WAIT = 6 * 60_000                                                           # the last candles of the day must be checked first


def exact(v, sign=True):
    """An amount with every digit BingX gave, at least two decimals, never rounded."""
    a = format(abs(v).normalize(), "f")
    whole, _, rest = a.partition(".")
    return f"{('-' if v < 0 else '+') if sign else ''}{int(whole):,}.{rest.ljust(2, '0')}"


def day_trades(start):
    """The bot's trades on the REAL BingX account that closed on this IST day. Money is counted in exact decimals."""
    t = db.rows("SELECT symbol,side,tf,stage,net,reason FROM zc_demo WHERE acct='real' AND status='closed' AND closed>? AND closed<=? ORDER BY closed,id",
                start, start + DAY)
    for x in t:
        x["net"] = None if x["net"] is None else Decimal(str(x["net"]))
    return t


def day_text(start, t, part=1.0):
    """The scoreboard. part below 1 is one step of the text animation."""
    known = [x for x in t if x["net"] is not None]
    up, down = sum((x["net"] for x in known if x["net"] > 0), Decimal(0)), sum((x["net"] for x in known if x["net"] <= 0), Decimal(0))
    wins, net = sum(x["net"] > 0 or bool(x["stage"]) for x in known), up + down
    head = f"📅 <b>Daily scoreboard  ·  {render.when(start).rsplit(' ', 2)[0]}</b>\n💵 BingX real account\n\n"
    if not t:
        return head + "No trade closed today."
    if part < 1:
        n, k = round(part * 10), Decimal(str(part))
        show = lambda v: exact((v * k).quantize(Decimal("0.01")))
        return (head + f"⏳ Counting {len(known)} trades\n<code>{'▰' * n}{'▱' * (10 - n)}</code>\n\n"
                f"🟢 Profit  <b>{show(up)}</b>\n🔴 Loss  <b>{show(down) if down else '0.00'}</b>")
    text = head + (f"✅ Wins  <b>{wins}</b>   ·   ❌ Losses  <b>{len(known) - wins}</b>\nWin rate  <b>{100 * wins / len(known) if known else 0:.0f}%</b>\n\n"
                   f"🟢 Profit  <b>{exact(up)} USDT</b>\n🔴 Loss  <b>{exact(down) if down else '0.00'} USDT</b>\n"
                   f"{'📈' if net >= 0 else '📉'} <b>Total  {exact(net)} USDT</b>\n\n<b>Trades</b>\n")
    for x in t[:25]:
        good = x["net"] is not None and (x["net"] > 0 or x["stage"])
        text += f"{'✅' if good else '❌' if x['net'] is not None else '❔'} {x['symbol'].replace('-USDT', '')} {x['side']} {x['tf'].upper()}  <code>{'no result from BingX' if x['net'] is None else exact(x['net'])}</code>\n"
    return text + (f"and {len(t) - 25} more\n" if len(t) > 25 else "") + "\n<i>After fees.</i>"


async def post_day(chan, start, t):
    """Send the scoreboard. The animation is the same text message being edited, no picture, video or GIF."""
    final = day_text(start, t)
    if not t or not db.get("chan_anim", True):
        return await tg.send(chan, final)
    m = await tg.send(chan, day_text(start, t, 0.1))
    for p in (0.3, 0.5, 0.7, 0.9):
        await asyncio.sleep(1.2)
        try:
            await tg.edit(chan, m["message_id"], day_text(start, t, p))
        except tg.TgError:
            break
    for wait in (1.2, 5, 15, 30):                                          # the exact result must always arrive
        await asyncio.sleep(wait)
        try:
            await tg.edit(chan, m["message_id"], final)
            return m
        except tg.TgError as e:
            log.warning("daily scoreboard edit: %s", e)
    return await tg.send(chan, final)


def clean():
    """Remove what nobody needs again. Closed trades stay: balance, stats and progress are counted from them."""
    old = db.now_ms() - 2 * DAY
    with db.tx():
        db.run("DELETE FROM zc_trades WHERE status='cancelled' AND COALESCE(closed,placed)<? AND id<(SELECT MAX(id) FROM zc_trades) "
               "AND id NOT IN (SELECT trade_id FROM zc_demo WHERE status IN ('rest','open') AND trade_id IS NOT NULL)", old)
        db.run("DELETE FROM zc_state WHERE symbol NOT IN (SELECT symbol FROM zc_coins WHERE status='on') "
               "AND symbol NOT IN (SELECT symbol FROM zc_trades WHERE status IN ('open','signal'))")


async def daily_score():
    """After midnight IST: post the day that ended, pin it, unpin the one before. Only its message id is remembered."""
    now = db.now_ms()
    today = (now + SHIFT) // DAY * DAY - SHIFT
    if db.get("day_done") is None:
        db.put("day_done", today)                                          # the first one comes after the first full or started day
    if db.get("day_done") >= today or now < today + WAIT:
        return
    chan = db.get("channel")
    t = day_trades(today - DAY)
    if chan and db.get("day_score", True) and (t or zc_live.mode() == "real"):   # REAL is off and nothing closed: nothing to post
        try:
            m = await post_day(chan, today - DAY, t)
        except tg.TgError as e:
            if e.code in (0, 429) or e.code >= 500:
                return                                                     # Telegram trouble: again in a minute
            log.warning("daily scoreboard: %s", e)
            m = None
        db.put("day_done", today)
        if m:
            before = db.get("day_msg")
            db.put("day_msg", m["message_id"])
            for mid, on in ((m["message_id"], True), (before, False)):
                if mid:
                    try:
                        await tg.pin(chan, mid, on)
                    except tg.TgError as e:
                        log.warning("daily scoreboard pin: %s", e)
    db.put("day_done", today)
    clean()


async def daily_loop():
    while True:
        try:
            await daily_score()
        except Exception:
            log.exception("daily scoreboard failed")
        await asyncio.sleep(60)


async def deliver(b):
    if b["k"] == "text":
        await tg.send(b["chat"], b["text"], reply_to=b.get("reply"))
        if b.get("unpin"):
            await tg.pin(b["chat"], b["unpin"], False)
    elif b["k"] == "copy":
        m = await tg.call("copyMessage", chat_id=b["chat"], from_chat_id=b["from"], message_id=b["mid"])
        if b.get("pin"):
            await tg.pin(b["chat"], m["message_id"])
        db.put("bc_ok", db.get("bc_ok", 0) + 1)
    elif b["k"] == "bcdone":
        await tg.send(b["chat"], f"📣 Broadcast finished. Delivered to <b>{db.get('bc_ok', 0)}</b> of {b['total']}.")
    elif b["k"] == "zc":
        await zc.send_alert(b)
        if b["kind"] == "exit":
            await board()


async def loop():
    while True:
        try:
            r = db.one("SELECT * FROM outbox WHERE due<=? ORDER BY prio,id LIMIT 1", int(time.time()))
            if not r:
                await asyncio.sleep(0.4)
                continue
            body = json.loads(r["body"])
            try:
                await deliver(body)
            except tg.TgError as e:
                last_error.update(t=time.time(), text=str(e))
                if e.code == 403 and body.get("to") != "chan":
                    uid = body.get("chat") or db.get("owner")
                    db.run("UPDATE users SET blocked=1 WHERE id=?", uid)
                elif e.code in (0, 429) or e.code >= 500:           # Telegram or network trouble: keep trying
                    db.run("UPDATE outbox SET tries=tries+1, due=? WHERE id=?",
                           int(time.time()) + min(300, 5 * 2 ** min(r["tries"], 6)), r["id"])
                    continue
                else:
                    log.warning("message dropped: %s", e)
            db.run("DELETE FROM outbox WHERE id=?", r["id"])
            await asyncio.sleep(0.05)
        except Exception:
            log.exception("sender error")
            if "r" in locals() and r:
                db.run("UPDATE outbox SET tries=tries+1, due=? WHERE id=?", int(time.time()) + 30, r["id"])
                db.run("DELETE FROM outbox WHERE id=? AND tries>8", r["id"])
            await asyncio.sleep(1)


esc = html.escape
