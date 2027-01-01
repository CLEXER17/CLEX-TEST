"""Zone Confirmation scanner and its paper account."""
import asyncio
import json
import logging
import time

import bingx
import db
import render
import tg
import zc_engine as Z

log = logging.getLogger("zc")
lock = asyncio.Lock()
MIN = 60_000
# chart timeframe: (length, zone timeframe on BingX, its length, candles loaded at first start). Same 16:1 table as the Pine script.
TF = {"5m": (5 * MIN, "1h", 60 * MIN, 4000), "15m": (15 * MIN, "4h", 240 * MIN, 3000),
      "30m": (30 * MIN, "6h", 360 * MIN, 2000), "1h": (60 * MIN, "1d", 1440 * MIN, 2000)}
L2 = ("ARB OP STRK ZK IMX MNT POL MANTA TAIKO STX LINEA ALT CELO SKL CTSI MERL B2 SOPH ERA LAYER MOVE AEVO LUMIA CYBER "
      "RON XAI METIS HEMI ZORA MEGA PLUME CARV G ZKP CORE S AZTEC BARD FRAX LSK APEX DUSK ESPORTS SOON NIL BABY RIF").split()
DEFAULT = {"start": 1000, "since": 0, "on": True, "tfs": ["5m", "15m"], "margin": 100, "lev": 2, "limits": True, "fills": True, "chan": False,
           "winners": True}                                                # trade only the coins above WIN_MIN in the 15M coin test
WIN_MIN = 9
engines = {}
done = {}
health = {"scan": 0, "coins": 0, "error": "", "loading": ""}


def cfg():
    return {**DEFAULT, **db.get("zc", {})}


def top_symbols(contracts, volume, n=100):
    """Crypto USDT perpetuals by 24h volume. BingX stocks, forex, indices and commodities are left out."""
    ok = [s for s, c in contracts.items() if s.endswith("-USDT") and int(c.get("status") or 0) == 1
          and not s.startswith(("NCCO", "NCSI", "NCSK", "NCFX")) and s != "XAUT-USDT"]
    ok.sort(key=lambda s: -volume.get(s, 0))
    l2 = [f"{x}-USDT" for x in L2 if f"{x}-USDT" in ok]
    return list(dict.fromkeys(ok[:n] + l2))


async def refresh_coins():
    """Adds today's top 100 and the Layer 2 list. Never removes or unbans a coin."""
    syms = top_symbols(await bingx.contracts(), await bingx.volumes())
    have = {r["symbol"] for r in db.rows("SELECT symbol FROM zc_coins")}
    new = [s for s in syms if s not in have]
    with db.tx():
        for s in new:
            db.run("INSERT INTO zc_coins(symbol,pos) VALUES(?,(SELECT COALESCE(MAX(pos),0)+1 FROM zc_coins))", s)
    return len(new)


def fresh(sym):
    """A coin that was off starts again from today's state, so candles from the time it was off can never become trades."""
    if not db.one("SELECT 1 x FROM zc_trades WHERE symbol=? AND status='open' LIMIT 1", sym):
        db.run("DELETE FROM zc_state WHERE symbol=?", sym)
        for tf in TF:
            engines.pop((sym, tf), None)


async def use_coins(syms):
    """Trade exactly these coins. Others are switched off: their waiting limits go, open trades run to their end.
    A coin the owner banned stays banned. Returns (coins active now, switched on, switched off)."""
    async with lock:
        with db.tx():
            have = {r["symbol"]: r["status"] for r in db.rows("SELECT symbol,status FROM zc_coins")}
            new = [s for s in syms if have.get(s, "off") == "off"]
            gone = [s for s, st in have.items() if st == "on" and s not in syms]
            for s in gone:
                db.run("UPDATE zc_coins SET status='off' WHERE symbol=?", s)
                drop_limits("symbol=?", s)
            for s in new:
                fresh(s)
            for i, s in enumerate(syms):
                db.run("INSERT INTO zc_coins(symbol,pos) VALUES(?,?) ON CONFLICT(symbol) DO UPDATE SET pos=excluded.pos,"
                       "status=CASE status WHEN 'off' THEN 'on' ELSE status END", s, i - 100_000)
        done.clear()                                                       # load the new coins right away
    return [s for s in syms if have.get(s) != "banned"], new, gone


# ---------------------------------------------------------------- candles

async def history(sym, interval, ms, since, count):
    """All candles after `since` (or the newest `count`), oldest first, including the running one."""
    got, end = {}, None
    want = count if not since else int((db.now_ms() - since) / ms) + 4
    while want > 0:
        c = await bingx.klines(sym, limit=min(1000, max(want, 5)), interval=interval, end=end)
        fresh = [x for x in c if x["t"] not in got]
        if not fresh:
            break
        got.update((x["t"], x) for x in fresh)
        want -= len(fresh)
        end = min(x["t"] for x in fresh) - 1
        if len(c) < min(1000, 5):
            break
    return [got[k] for k in sorted(got)]


async def load(sym, tf):
    ms, hi, hms, count = TF[tf]
    row = db.one("SELECT body FROM zc_state WHERE symbol=? AND tf=?", sym, tf)
    if not row:
        return Z.Engine(ms, hms), True
    e = Z.Engine(ms, hms, json.loads(row["body"]))
    e.b.fill(await history(sym, tf, ms, e.b.last - 1000 * ms, 0))
    e.hb.fill(await history(sym, hi, hms, e.hb.last - 400 * hms, 0))
    return e, False


async def update(sym, tf):
    """Feed every candle closed since the last run. State, trades and alerts are saved together.
    Returns True when BingX was not finished with the newest candle, so the coin needs another try."""
    ms, hi, hms, count = TF[tf]
    e, first = engines.get((sym, tf)), False
    if not e:
        e, first = await load(sym, tf)
    bars = await history(sym, tf, ms, e.b.last, count)
    now = db.now_ms()
    late = bool(bars) and bars[-1]["t"] + ms <= now < bars[-1]["t"] + ms + 15_000
    if late:
        bars = bars[:-1]                                                   # BingX may still be writing this candle
    bars = [x for x in bars if x["t"] + ms <= now]
    if not bars or bars[-1]["t"] <= e.b.last:
        engines[sym, tf] = e
        return late
    # The zone candle that ended before the newest candle must be here first, otherwise wait for the next round.
    need = bars[-1]["t"] // hms * hms - hms
    hbars = []
    if e.hb.last < need:
        hbars = [x for x in await history(sym, hi, hms, e.hb.last, 1000) if x["t"] + hms <= now]
        if hbars[-1]["t"] < need if hbars else e.hb.last:
            return True
    engines.pop((sym, tf), None)                                           # only put back after a successful save
    events = await asyncio.to_thread(e.feed, bars, hbars)
    with db.tx():
        db.run("INSERT INTO zc_state VALUES(?,?,?) ON CONFLICT(symbol,tf) DO UPDATE SET body=excluded.body",
               sym, tf, json.dumps(e.dump(), separators=(",", ":")))
        if first:                                                          # adopt limits that are waiting right now
            for s in e.sides:
                if s["st"] == 3 and s["ord"]:
                    g = s["g"]
                    add_limit(sym, tf, dict(side=Z.NAMES[g], entry=g * s["en"], sl=g * s["sl"], tp=g * s["tp"], rr=s["rr"],
                                            strength=Z.score(s["z"]), placed=s["ordT"] + ms), quiet=True)
        else:
            for ev, x in events:
                apply(sym, tf, ms, ev, x)
    engines[sym, tf] = e
    return late


# ---------------------------------------------------------------- paper trades

CHANNEL = ("fill", "part", "lock", "exit")                                # the channel gets real trades only: no limits, no untraded signals


def alert(kind, tid):
    c = cfg()
    if kind == "cancel" or (c["limits"] if kind == "limit" else c["fills"]):
        db.queue({"k": "zc", "kind": kind, "trade": tid, "to": "dm"}, 1)
    if c["chan"] and db.get("channel") and kind in CHANNEL + ("cancel",):  # cancel only marks a limit post from older versions
        db.queue({"k": "zc", "kind": kind, "trade": tid, "to": "chan"}, 1)


def add_limit(sym, tf, x, quiet=False):
    c = cfg()
    coin = db.one("SELECT status FROM zc_coins WHERE symbol=?", sym)
    if not c["on"] or tf not in c["tfs"] or not coin or coin["status"] != "on":
        return
    tid = db.insert("zc_trades", symbol=sym, tf=tf, side=x["side"], status="limit", entry=x["entry"], sl=x["sl"], tp=x["tp"],
                    rr=x["rr"], strength=x["strength"], placed=x["placed"], margin=c["margin"], lev=c["lev"])
    if not quiet:
        alert("limit", tid)


def save(tid, **kw):
    db.con.execute(f"UPDATE zc_trades SET {','.join(k + '=?' for k in kw)} WHERE id=?", (*kw.values(), tid))


def other_open(sym, tf, candle):
    """Safety rule: one coin is traded on one timeframe at a time. Also counts a trade that was open during the
    fill candle but has closed since, because a 15M fill is only known when its candle closes."""
    return db.one("SELECT * FROM zc_trades WHERE symbol=? AND tf<>? AND (status='open' OR (status='closed' AND closed>?)) LIMIT 1",
                  sym, tf, candle)


def apply(sym, tf, ms, ev, x):
    when = x["t"] + ms                                                     # decisions are made when the candle closes
    if ev == Z.LIMIT:
        return add_limit(sym, tf, dict(x, placed=when))
    state = "'limit'" if ev in (Z.FILL, Z.FILL_SL, Z.CANCEL) else "'open','signal'"
    t = db.one(f"SELECT * FROM zc_trades WHERE symbol=? AND tf=? AND side=? AND status IN ({state}) ORDER BY id DESC LIMIT 1",
               sym, tf, x["side"])
    if not t:
        return                                                             # signal only, or started before the bot was watching
    if ev == Z.CANCEL:
        save(t["id"], status="cancelled", closed=when, reason=x["why"])
        return alert("cancel", t["id"])
    second = t["status"] == "signal"                                       # followed silently, never part of the balance
    if ev in (Z.FILL, Z.FILL_SL):
        busy = other_open(sym, tf, x["t"])
        save(t["id"], opened=x["t"], entry=x["entry"], rr=x["rr"], cur_sl=x["sl"], stage=0,
             status="signal" if busy else "open", reason=f"a {busy['tf'].upper()} trade already has this coin" if busy else None)
        alert("signal" if busy else "fill", t["id"])
        second = bool(busy)
    if ev in (Z.PART, Z.LOCK):
        save(t["id"], stage=1 if ev == Z.PART else 2, cur_sl=x["cur"])
        return None if second else alert("part" if ev == Z.PART else "lock", t["id"])
    if ev in (Z.TP, Z.SL, Z.FILL_SL):
        value = t["margin"] * t["lev"]
        fees = 2 * Z.FEE / 100 * value
        risk = value * abs(x["entry"] - x["sl"]) / x["entry"]
        net = risk * x["r"] - fees
        save(t["id"], status="extra" if second else "closed", closed=when, exit=x["exit"], fees=fees, net=net, r=net / risk,
             reason="TP" if ev == Z.TP else ("SL", "BE", "LOCK")[x["stage"]])
        if not second:
            alert("exit", t["id"])


def split_overlaps():
    """One time: older versions let 5M and 15M trade the same coin together. Only the trade that opened first stays in the balance."""
    kept = {}
    t = db.rows("SELECT * FROM zc_trades WHERE status IN ('open','closed') AND opened IS NOT NULL")
    for x in sorted(t, key=lambda x: (x["opened"] + TF[x["tf"]][0], TF[x["tf"]][0], x["id"])):
        mine = kept.setdefault(x["symbol"], [])
        if any(k["tf"] != x["tf"] and (k["closed"] or 1e18) > x["opened"] for k in mine):
            save(x["id"], status="signal" if x["status"] == "open" else "extra")
        else:
            mine.append(x)


def second_result():
    """Trades of the second timeframe on a coin that was already in a trade: (count, profit). Not in the balance."""
    t = db.rows("SELECT net FROM zc_trades WHERE status='extra' AND closed>?", cfg()["since"])
    return len(t), sum(x["net"] for x in t)


def drop_limits(where, *a):
    """Used when the owner bans a coin or turns a timeframe off."""
    db.run(f"UPDATE zc_trades SET status='cancelled', reason='turned off by owner', closed={db.now_ms()} WHERE status='limit' AND {where}", *a)


def won(t):
    """Owner's rule: once half was booked in profit the trade is a win, even when the rest closes at entry."""
    return t["reason"] in ("TP", "BE", "LOCK")


def stats(tf=None):
    c = cfg()
    q, a = "SELECT * FROM zc_trades WHERE status='closed' AND closed>?", [c["since"]]
    if tf:
        q, a = q + " AND tf=?", a + [tf]
    t = db.rows(q + " ORDER BY closed,id", *a)
    gain, loss = sum(x["net"] for x in t if x["net"] > 0), -sum(x["net"] for x in t if x["net"] <= 0)
    total, peak, dd, curve = c["start"], c["start"], 0, [c["start"]]
    for x in t:
        total += x["net"]
        curve.append(total)
        peak = max(peak, total)
        dd = max(dd, peak - total)
    wins, n = sum(map(won, t)), len(t)
    kinds = {k: sum(x["reason"] == k for x in t) for k in ("TP", "LOCK", "BE", "SL")}
    return dict(n=n, wins=wins, losses=n - wins, wr=100 * wins / n if n else 0, net=total - c["start"], start=c["start"], trades=t, r=sum(x["r"] for x in t),
                pf=gain / loss if loss else None, dd=dd, curve=curve, kinds=kinds)


GOAL = dict(n=200, pf=1.3, dd=20)


def readiness():
    """How close the paper results are to a strategy worth trusting. Only trades made with the 50% / 75% rules count.
    The result can never run ahead of the evidence: with 20 of 200 trades it is at most 10%."""
    c = cfg()
    t = db.rows("SELECT * FROM zc_trades WHERE status='closed' AND cur_sl IS NOT NULL AND closed>? ORDER BY closed,id", c["since"])
    n, gain, loss = len(t), sum(x["net"] for x in t if x["net"] > 0), -sum(x["net"] for x in t if x["net"] <= 0)
    pf = gain / loss if loss else (9.99 if gain else 0)
    total = peak = dd = 0
    half = [0, 0]
    for i, x in enumerate(t):
        total += x["net"]
        peak = max(peak, total)
        dd = max(dd, peak - total)
        half[i >= n / 2] += x["net"]
    dd_pct, avg = 100 * dd / c["start"], total / n if n else 0
    clip = lambda v: max(0.0, min(1.0, v))
    some = 1 if n else 0
    seen = clip(n / GOAL["n"])
    score = dict(pf=clip(pf / GOAL["pf"]) if n else 0, avg=float(avg > 0), dd=some * (1.0 if dd_pct <= GOAL["dd"] else GOAL["dd"] / dd_pct),
                 half=some * sum(h > 0 for h in half) / 2)
    good = sum(score.values()) / 4
    percent = 100 * seen * (0.4 + 0.6 * good)
    ready = seen >= 1 and all(v >= 1 for v in score.values())
    percent = 100.0 if ready else min(percent, 99.0)
    level = "Ideal" if ready else "Collecting data" if n < 50 else "Early signs" if n < GOAL["n"] else "Not there yet"
    money = f"{'-' if avg < 0 else '+'}${abs(avg):,.2f}"
    rows = [("Closed trades", str(n), f"goal {GOAL['n']}", seen), ("Profit factor", f"{pf:.2f}" if n else "-", f"goal {GOAL['pf']}", score["pf"]),
            ("Average trade", money if n else "-", "goal above $0", score["avg"]), ("Max drawdown", f"{dd_pct:.1f}%" if n else "-", f"goal under {GOAL['dd']}%", score["dd"]),
            ("Both halves in profit", f"{sum(h > 0 for h in half)} of 2" if n else "-", "goal 2 of 2", score["half"])]
    return dict(percent=percent, level=level, rows=rows, n=n, ready=ready)


def open_pnl(t, price):
    """(already booked, still running) in dollars. The booked half has its fees taken off, the running part has not."""
    value, d = t["margin"] * t["lev"], 1 if t["side"] == "LONG" else -1
    move = lambda px: value * d * (px / t["entry"] - 1)
    if not t["stage"]:
        return 0.0, move(price) if price else 0.0
    half = t["entry"] + Z.PART_AT * (t["tp"] - t["entry"])
    return move(half) / 2 - 2 * Z.FEE / 100 * value / 2, move(price) / 2 if price else 0.0


# ---------------------------------------------------------------- loop

async def cycle(tf):
    c = cfg()
    coins = {r["symbol"] for r in db.rows("SELECT symbol FROM zc_coins WHERE status='on'")} if tf in c["tfs"] else set()
    coins |= {r["symbol"] for r in db.rows("SELECT DISTINCT symbol FROM zc_trades WHERE status='open' AND tf=?", tf)}
    order = [r["symbol"] for r in db.rows("SELECT symbol FROM zc_coins ORDER BY pos")]
    todo = [s for s in order if s in coins] + sorted(coins - set(order))
    fresh = sum((s, tf) not in engines for s in todo)
    gate, n, bad, again = asyncio.Semaphore(6), 0, [], []

    async def one(sym):
        nonlocal n
        async with gate:
            try:
                if await update(sym, tf):
                    again.append(sym)
            except bingx.BxError as e:
                bad.append(f"{sym} {tf}: {e}")
            except Exception as e:
                engines.pop((sym, tf), None)
                log.exception("%s %s", sym, tf)
                bad.append(f"{sym} {tf}: {type(e).__name__}")
            n += 1
            if fresh > 20:
                health["loading"] = f"{tf}: {n} of {len(todo)} coins"
    await asyncio.gather(*(one(s) for s in todo))
    if again:
        await asyncio.sleep(9)
        await asyncio.gather(*(one(s) for s in again[:]))
    health.update(scan=time.time(), coins=len(todo), loading="", error=f"{len(bad)} coins failed, first: {bad[0]}" if bad else "")


async def loop():
    while True:
        try:
            if not db.one("SELECT 1 x FROM zc_coins LIMIT 1"):
                await refresh_coins()
            now = db.now_ms()
            for tf, (ms, *_) in TF.items():
                boundary = now // ms * ms
                if done.get(tf, 0) < boundary and now >= boundary + 8000:  # BingX needs a moment to finish the candle
                    async with lock:
                        await cycle(tf)
                    done[tf] = boundary
            if not db.get("zc_ready") and all(t in done for t in cfg()["tfs"]):
                db.put("zc_ready", True)
                w = db.one("SELECT COUNT(*) n FROM zc_trades WHERE status='limit'")["n"]
                db.queue({"k": "text", "chat": db.get("owner"), "text": f"🎯 <b>Zone Confirmation is running.</b>\n{health['coins']} coins, "
                          f"{w} limit orders waiting now. See 📈 Trades > ⏳ Limit orders."})
        except bingx.BxError as e:
            health["error"] = str(e)
            await asyncio.sleep(20)
        except Exception as e:
            log.exception("zone loop failed")
            health["error"] = type(e).__name__
            await asyncio.sleep(20)
        await asyncio.sleep(1)


# ---------------------------------------------------------------- alerts

def chan_text(t, kind):
    """Channel posts: the entry starts a thread, everything after it is a reply."""
    P = render.price
    dot, head = "🟢" if t["side"] == "LONG" else "🔴", f"<b>{t['symbol']} {t['side']}</b>  ·  {t['tf'].upper()}"
    if kind == "fill":
        return (f"{dot} {head}\n<b>ENTRY TRIGGERED</b>\n\nEntry: <code>{P(t['entry'])}</code>\nTP: <code>{P(t['tp'])}</code>\nSL: <code>{P(t['sl'])}</code>\n"
                f"R:R  <b>1:{t['rr']:.1f}</b>\n\n<i>Paper trade. Not financial advice.</i>")
    at = f"<i>At {t['lev']:g}x, after fees</i>"
    if kind == "part":                                                     # half of the size at half of the way
        got = 100 * t["lev"] * (abs(t["tp"] - t["entry"]) / t["entry"] * 0.25 - Z.FEE / 100)
        return f"💰 {head}\n<b>PROFIT BOOKED: 50% CLOSED</b>\n\nBooked  <b>{got:+.2f}%</b>\nSL moved to entry <code>{P(t['cur_sl'])}</code>\n{at}"
    if kind == "lock":
        return f"🔒 {head}\n<b>PROFIT LOCKED</b>\n\nSL moved to <code>{P(t['cur_sl'])}</code>"
    name = {"TP": "TAKE PROFIT HIT", "SL": "SL HIT", "BE": "PROFIT BOOKED, REST CLOSED AT ENTRY", "LOCK": "PROFIT BOOKED, REST CLOSED IN PROFIT"}.get(t["reason"], "CLOSED")
    return f"{'✅' if won(t) else '❌'} {head}\n<b>{name}</b>\n\nExit: <code>{P(t['exit'])}</code>\nTotal result  <b>{100 * t['net'] / t['margin']:+.2f}%</b>\n{at}"


def text(t, kind, chan=False):
    if chan and kind in CHANNEL:
        return chan_text(t, kind)
    P = render.price
    dot, head = "🟢" if t["side"] == "LONG" else "🔴", f"<b>{t['symbol']} {t['side']}</b>  ·  {t['tf'].upper()}"
    lv = f"Entry: <code>{P(t['entry'])}</code>\nTP: <code>{P(t['tp'])}</code>\nSL: <code>{P(t['sl'])}</code>\nR:R  <b>1:{t['rr']:.1f}</b>"
    size = "" if chan else f"\n\nMargin ${t['margin']:,.0f} at {t['lev']:g}x  ·  position ${t['margin'] * t['lev']:,.0f}"
    note = "\n\n<i>Zone Confirmation paper trade. Not financial advice.</i>" if chan else "\n<i>Zone Confirmation, paper</i>"
    if kind == "limit":
        return f"⏳ {head}\n<b>LIMIT ORDER</b>\n\n{lv}{size}{note}"
    if kind == "cancel":
        return f"⚪ {head}\nLimit order cancelled: {t['reason']}."
    if kind == "fill":
        return f"{dot} {head}\n<b>ENTRY FILLED</b>\n\n{lv}{size}{note}"
    if kind == "signal":
        return f"{dot} {head}\n<b>SIGNAL ONLY, NO TRADE</b>\n\n{lv}\n\nNot traded and not added to the balance: {t['reason']}."
    if kind == "part":
        return f"💰 {head}\n<b>50% of the way to TP</b>\n\nHalf of the trade is closed in profit. SL moved to entry <code>{P(t['cur_sl'])}</code>."
    if kind == "lock":
        return f"🔒 {head}\n<b>75% of the way to TP</b>\n\nSL moved to <code>{P(t['cur_sl'])}</code>, 25% of the way in profit."
    name = {"TP": "TAKE PROFIT HIT", "SL": "STOP LOSS HIT", "BE": "WIN: HALF BOOKED, REST CLOSED AT ENTRY",
            "LOCK": "WIN: HALF BOOKED, REST CLOSED IN PROFIT"}.get(t["reason"], "CLOSED")
    s = f"{'✅' if won(t) else '❌'} {head}\n<b>{name}</b>\n\nExit: <code>{P(t['exit'])}</code>\nResult  <b>{t['r']:+.2f}R</b> after fees"
    return s if chan else s + f"\nNet  <b>{'-' if t['net'] < 0 else '+'}${abs(t['net']):,.2f}</b>"


async def picture(t, kind, anim=False):
    ms = TF[t["tf"]][0]
    try:
        at = t["placed"] if kind == "limit" else t["opened"]
        until = at + (ms if kind == "fill" else 0) if kind != "exit" else t["closed"]
        n = int((until - at) / ms) + 60
        c = [x for x in await bingx.klines(t["symbol"], limit=min(n, 1000), interval=t["tf"], end=until - 1) if x["t"] < until]
        card = dict(t, mode="paper", reason=t["reason"], tf=t["tf"].upper(), head="Limit order" if kind == "limit" else "Entry", opened=at, pct=None)
        return await asyncio.to_thread((render.exit_replay if anim else render.exit_card) if kind == "exit" else render.entry_card, card, c)
    except Exception as e:
        log.warning("image failed: %s", type(e).__name__)
        return None


async def send_alert(b):
    t, kind, chan = db.one("SELECT * FROM zc_trades WHERE id=?", b["trade"]), b["kind"], b["to"] == "chan"
    if not t:
        return
    owner = db.user(db.get("owner"))
    chat, col = (db.get("channel"), "chan_msg") if chan else (owner["id"], "msg")
    if not chat:
        return
    if chan and kind in ("limit", "signal"):                               # still queued from an older version
        return
    if kind == "cancel":                                                   # no new message: only mark the old limit post
        if t[col]:
            try:
                await tg.edit(chat, t[col], text(t, "limit", chan) + f"\n\n⚪ <b>Cancelled</b>: {t['reason']}.")
            except tg.TgError:
                pass                                                       # deleted or too old to edit
        return
    body, m = text(t, kind, chan), None
    anim = db.get("chan_anim", True) if chan else owner["anim"]
    images = db.get("chan_images", True) if chan else owner["images"]
    pic = await picture(t, kind, anim) if images and kind in ("fill", "exit") else None
    if pic:
        try:
            moving = pic[:3] == b"GIF"
            m = await tg.media(chat, "animation" if moving else "photo", pic, f"{t['symbol']}.{'gif' if moving else 'png'}", body, None, t[col],
                               "party" if kind == "exit" and won(t) and not chan else None)
        except tg.TgError as e:
            if e.code != 400:
                raise
    m = m or await tg.send(chat, body, None, t[col])
    if kind == "limit" or not t[col]:
        save(t["id"], **{col: m["message_id"]})
