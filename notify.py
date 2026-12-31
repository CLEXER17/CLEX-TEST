"""Durable sender: alerts wait in the database until Telegram accepts them, so a redeploy loses none."""
import asyncio
import html
import json
import logging
import time

import bingx
import db
import render
import strategy as S
import tg
import zc

log = logging.getLogger("notify")
cache = {}                 # (kind, signal, mode) -> Telegram file_id, so each image is uploaded once
last_error = {"t": 0, "text": ""}


async def picture(t, kind):
    """kind: entry | exit | replay. Returns (media type, bytes or file_id) or None."""
    key = (kind, t["signal_id"], t["mode"], t["reason"], round(t["pct"] or 0, 2))
    if t["mode"] == "paper" and key in cache:
        return key, cache[key]
    try:
        start = t["opened"] - 28 * S.TF_MS
        if kind == "entry":
            c = await bingx.klines(t["symbol"], limit=60, start=start)
            c = [x for x in c if x["t"] < t["opened"]]
            data = await asyncio.to_thread(render.entry_card, t, c)
        else:
            n = int((db.now_ms() - start) / S.TF_MS) + 3
            c = await bingx.klines(t["symbol"], limit=min(n, 1000), start=start)
            c = [x for x in c if x["t"] < t["closed"]]
            fn = render.exit_replay if kind == "replay" else render.exit_card
            data = await asyncio.to_thread(fn, t, c)
        return key, ("animation" if kind == "replay" else "photo", data)
    except Exception as e:
        log.warning("image failed: %s", type(e).__name__)
        return None


def money(x):
    return f"{'-' if x < 0 else '+'}${abs(x):,.2f}"


def caption(t, kind, chan):
    P, long = render.price, t["side"] == "LONG"
    head = f"{'🟢' if long else '🔴'} <b>{t['symbol']} {t['side']}</b>  ·  {render.label(t)}"
    if kind == "entry":
        s = (f"{head}\n\nEntry: <code>{P(t['entry'])}</code>\nTP: <code>{P(t['tp'])}</code>\n"
             f"SL: <code>{P(t['sl'])}</code>\nCloses after 4 hours if neither is hit")
        if not chan:
            s += (f"\n\nPosition ${t['notional']:,.2f} at {t['lev']}x\nMargin ${t['margin']:,.2f}  ·  "
                  f"Risk ${t['risk']:,.2f}")
    elif kind == "one_r":
        s = f"⚡ <b>{t['symbol']}</b> reached +1R. SL and TP stay where they are."
    else:
        icon = "✅" if t["net"] > 0 else "❌"
        why = {"TP": "Take profit hit", "SL": "Stop loss hit", "TIME": "Closed after 4 hours",
               "MANUAL": "Closed manually"}.get(t["reason"], t["reason"])
        s = f"{icon} <b>{t['symbol']} {t['side']}</b>  ·  {why}\n\nExit: <code>{P(t['exit'])}</code>\n"
        s += f"Result  <b>{t['r']:+.2f}R</b>" + (f"  ·  {t['pct']:+.2f}% of account" if t["pct"] is not None else "")
        if not chan:
            s += f"\nNet  <b>{money(t['net'])}</b> after fees"
            if t["bal_after"] is not None:
                s += f"\nBalance  <b>${t['bal_after']:,.2f}</b>"
    if chan and kind == "entry":
        s += "\n\n<i>Paper trade. Not financial advice.</i>"
    return s


def board_text():
    owner = db.get("owner")
    u, s = db.user(owner), db.stats(owner)
    n = db.one("SELECT COUNT(*) n FROM trades WHERE user_id=? AND mode='paper' AND status='open'", owner)["n"]
    return (f"📌 <b>CLEXER S12 paper scoreboard</b>\n\nTrades closed  <b>{s['n']} / 200</b>\nOpen now  <b>{n}</b>\n"
            f"Win rate  <b>{s['wr']:.0f}%</b>\nProfit factor  <b>{('%.2f' % s['pf']) if s['pf'] else '-'}</b>\n"
            f"Return  <b>{100 * (u['balance'] / u['start_balance'] - 1):+.2f}%</b>\nMax drawdown  <b>{s['dd']:.2f}%</b>\n\n"
            f"<i>Updated {render.when(db.now_ms())}. Paper results only.</i>")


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


async def trade_alert(b):
    t, kind, chan = db.trade(b["trade"]), b["k"], b["to"] == "chan"
    if not t or t["status"] == "void":
        return
    u = db.user(t["user_id"])
    chat = db.get("channel") if chan else u["id"]
    if not chat or (not chan and (not u["alerts"] or u["blocked"])):
        return
    col = "chan_msg" if chan else "msg"
    images = db.get("chan_images", True) if chan else u["images"]
    anim = db.get("chan_anim", True) if chan else u["anim"]
    pin = db.get("chan_pin", False) if chan else u["pin"]
    text, prior = caption(t, kind, chan), t[col]
    markup = None
    if kind == "entry" and not chan:
        markup = tg.kb([tg.btn("📈 Open trades", "open", "primary")])
    effect = None if chan or kind != "exit" else "party" if t["net"] > 0 else None
    m, pic = None, None
    if images and kind != "one_r":
        pic = await picture(t, "entry" if kind == "entry" else "replay" if anim else "exit")
    if pic:
        key, (typ, data) = pic
        name = f"{t['symbol']}.{'gif' if typ == 'animation' else 'png'}"
        try:
            m = await tg.media(chat, typ, data, name, text, markup, prior, effect)
            media = m.get(typ) or m.get("document")
            if t["mode"] == "paper" and media:
                cache[key] = (typ, (media[-1] if isinstance(media, list) else media)["file_id"])
                while len(cache) > 200:
                    cache.pop(next(iter(cache)))
        except tg.TgError as e:
            if e.code != 400:
                raise
            log.warning("picture refused, sending text: %s", e)
    if not m:
        m = await tg.send(chat, text, markup, prior, effect)
    if kind == "entry":
        db.set_trade(t["id"], **{col: m["message_id"]})
        if pin:
            await tg.pin(chat, m["message_id"])
    elif kind == "exit":
        if prior and pin:
            await tg.pin(chat, prior, False)
        if chan:
            await board()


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
    else:
        await trade_alert(b)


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
                    uid = body.get("chat") or (db.get("owner") if body["k"] == "zc" else None) or (db.trade(body["trade"]) or {}).get("user_id")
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
