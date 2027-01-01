"""Durable sender: alerts wait in the database until Telegram accepts them, so a redeploy loses none."""
import asyncio
import html
import json
import logging
import time

import db
import render
import tg
import zc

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


def day_text(start):
    """Result of one IST day. Made from the closed trades when it is posted, never stored itself."""
    t = db.rows("SELECT net,margin,lev,reason FROM zc_trades WHERE status='closed' AND closed>? AND closed<=?", max(start, zc.cfg()["since"]), start + DAY)
    pct = [100 * x["net"] / x["margin"] for x in t]
    up, down, wins = sum(p for p in pct if p > 0), sum(p for p in pct if p <= 0), sum(zc.won(x) for x in t)
    head = f"📅 <b>Daily scoreboard  ·  {render.when(start).rsplit(' ', 2)[0]}</b>\n\n"
    if not t:
        return head + "No trade closed today.\n\n<i>Paper results.</i>"
    return (head + f"✅ Wins  <b>{wins}</b>\n❌ Losses  <b>{len(t) - wins}</b>\nWin rate  <b>{100 * wins / len(t):.0f}%</b>\n\n"
            f"🟢 Profit  <b>{up:+.2f}%</b>\n🔴 Loss  <b>{down:+.2f}%</b>\n{'📈' if up + down >= 0 else '📉'} Day total  <b>{up + down:+.2f}%</b>\n\n"
            "<i>All trades of the day added up, in % of the margin of a trade, after fees. Paper results.</i>")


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
    if chan and db.get("day_score", True):
        try:
            m = await tg.send(chan, day_text(today - DAY))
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
