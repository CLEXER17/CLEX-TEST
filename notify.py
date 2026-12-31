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
