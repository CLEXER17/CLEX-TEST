"""Scanner plus paper-trading engine. Every trade and its alert are saved in one database transaction."""
import asyncio
import logging
import time

import bingx
import db
import live
import strategy as S

log = logging.getLogger("engine")
lock = asyncio.Lock()
health = {"scan": 0, "poll": 0, "error": ""}
MAX_LATE = 120          # seconds. An older candle close is no longer a fair entry price.


def active_users():
    owner = db.get("owner")
    public = db.get("public", False)
    return [u for u in db.rows("SELECT * FROM users WHERE status='ok' AND trading=1 ORDER BY id")
            if public or u["id"] == owner or db.get(f"allow:{u['id']}")]


def alert(kind, tr, prio=0):
    db.queue({"k": kind, "trade": tr["id"], "to": "dm"}, prio)
    if tr["user_id"] == db.get("owner") and tr["mode"] == "paper" and db.get("channel"):
        db.queue({"k": kind, "trade": tr["id"], "to": "chan"}, prio)


# ---------------------------------------------------------------- paper trades

def open_paper(u, sig, new_count):
    """Applies the S12 limits for one user. Returns True when a trade was opened."""
    mine = db.rows("SELECT * FROM trades WHERE user_id=? AND mode='paper' AND status='open'", u["id"])
    if new_count >= S.MAX_NEW_PER_SCAN or len(mine) >= S.MAX_OPEN or any(t["symbol"] == sig["symbol"] for t in mine):
        return False
    bal = u["balance"]
    if bal <= 0:
        return False
    value = S.size(bal, sig["price"], sig["atr"], u["mult"])
    margin = value / u["leverage"]
    # Not enough margin, or the exchange would liquidate before the stop: a real account could not hold this.
    if margin > bal - sum(t["margin"] for t in mine) or sig["atr"] / sig["price"] >= 0.9 / u["leverage"]:
        db.run("UPDATE users SET skipped=skipped+1 WHERE id=?", u["id"])
        return False
    sl, tp = S.levels(sig["side"], sig["price"], sig["atr"])
    tid = db.insert("trades", user_id=u["id"], run=u["run"], mode="paper", signal_id=sig["id"],
                    symbol=sig["symbol"], side=sig["side"], entry=sig["price"], sl=sl, tp=tp, atr=sig["atr"],
                    qty=value / sig["price"], notional=value, margin=margin, lev=u["leverage"],
                    risk=bal * S.RISK_PCT * u["mult"], opened=sig["t"] + S.TF_MS, status="open")
    alert("entry", db.trade(tid))
    return True


def close_paper(tr, reason, price, when):
    net, fees = S.result(tr, price)
    u = db.user(tr["user_id"])
    bal = u["balance"] + net
    db.set_user(u["id"], balance=bal)
    db.set_trade(tr["id"], status="closed", exit=price, closed=when, reason=reason, net=net, fees=fees,
                 r=net / tr["risk"], pct=100 * net / u["balance"] if u["balance"] else 0, bal_after=bal)
    alert("exit", db.trade(tr["id"]))


async def check_open():
    """Real-time SL/TP/time checks, including any candles missed while the bot was offline."""
    open_ = db.rows("SELECT * FROM trades WHERE mode='paper' AND status='open' ORDER BY id")
    first = {}
    for t in open_:
        first[t["symbol"]] = min(first.get(t["symbol"], t["opened"]), t["opened"])

    async def fetch(sym):
        try:
            n = int((db.now_ms() - first[sym]) / S.TF_MS) + 3
            return sym, await bingx.klines(sym, limit=min(n, 1000), start=first[sym])
        except bingx.BxError as e:
            health["error"] = f"{sym}: {e}"
            return sym, []

    data = dict(await asyncio.gather(*(fetch(s) for s in first)))
    now = db.now_ms()
    for t in open_:
        candles = [c for c in data[t["symbol"]] if c["t"] >= t["opened"]]
        # A gap at the start would hide an SL touch, so wait for complete data.
        gap = not candles or candles[0]["t"] != t["opened"] or any(
            b["t"] - a["t"] != S.TF_MS for a, b in zip(candles, candles[1:]))
        if gap and (not candles or now < t["opened"] + S.HOLD_MS + 3_600_000):
            continue
        with db.tx():
            t = db.trade(t["id"])
            if t["status"] != "open":
                continue
            done = S.check_exit(t, candles, now)
            if done:
                close_paper(t, *done)
            elif not t["one_r"] and S.hit_1r(t, candles):
                db.set_trade(t["id"], one_r=1)
                alert("one_r", t)
    health["poll"] = time.time()


# ---------------------------------------------------------------- scanner

async def closed_candles(sym, boundary):
    """Candles up to the one that closed at `boundary`, once BingX has finished writing it."""
    for _ in range(12):
        try:
            c = await bingx.klines(sym, limit=60)
            if c and (c[-1]["t"] >= boundary or db.now_ms() > boundary + 15000):
                c = [x for x in c if x["t"] < boundary]
                if c and c[-1]["t"] == boundary - S.TF_MS:
                    return c
        except bingx.BxError as e:
            health["error"] = f"{sym}: {e}"
        await asyncio.sleep(2)
    return []


async def scan(boundary):
    coins = [r["symbol"] for r in db.rows("SELECT symbol FROM coins WHERE status='on' ORDER BY pos")]
    data = await asyncio.gather(*(closed_candles(c, boundary) for c in coins))
    signals = []
    for sym, candles in zip(coins, data):
        a = S.analyse(candles) if candles else None
        if a and a["side"]:
            try:
                bid, ask = await bingx.book(sym)      # real price at this moment, to measure slippage
            except (bingx.BxError, TypeError, ValueError, AttributeError):
                bid = ask = None
            signals.append(dict(symbol=sym, side=a["side"], t=a["t"], price=a["price"], atr=a["atr"],
                                rsi=a["rsi"], rsi_old=a["rsi_old"], bid=bid, ask=ask))
    async with lock:
        await check_open()                            # finished trades close first, then new entries
        with db.tx():
            for s in signals:
                db.run("INSERT OR IGNORE INTO signals(symbol,side,t,price,atr,rsi,rsi_old,bid,ask) "
                       "VALUES(?,?,?,?,?,?,?,?,?)", *s.values())
                s["id"] = db.one("SELECT id FROM signals WHERE symbol=? AND t=?", s["symbol"], s["t"])["id"]
            if not db.get("paused", False):
                for u in active_users():
                    n = 0
                    for s in signals:
                        n += open_paper(u, s, n)
            db.put("last_scan", boundary)
    health["scan"] = time.time()
    missing = [c for c, d in zip(coins, data) if not d]
    health["error"] = f"No candle data for {', '.join(missing)}" if missing else ""
    return signals


async def scan_loop():
    while True:
        try:
            now = db.now_ms()
            boundary = now // S.TF_MS * S.TF_MS
            if db.get("last_scan", 0) < boundary and now >= boundary + 3000:
                if db.get("paused", False) or now - boundary > MAX_LATE * 1000:
                    db.put("last_scan", boundary)     # started mid-candle: wait for the next close
                else:
                    signals = await scan(boundary)
                    if signals and not db.get("paused", False):
                        await live.on_signals(signals)
        except Exception as e:
            log.exception("scan failed")
            health["error"] = f"Scan: {type(e).__name__}"
            await asyncio.sleep(5)
        await asyncio.sleep(1)


async def paper_loop(every):
    while True:
        try:
            async with lock:
                await check_open()
        except Exception as e:
            log.exception("monitor failed")
            health["error"] = f"Monitor: {type(e).__name__}"
        await asyncio.sleep(every)


def reset(uid, balance=None):
    """Start a new run. Old trades stay in the database under the old run number."""
    with db.tx():
        u = db.user(uid)
        start = balance or u["start_balance"]
        for t in db.rows("SELECT * FROM trades WHERE user_id=? AND mode='paper' AND status='open'", uid):
            db.set_trade(t["id"], status="void", reason="RESET", closed=db.now_ms())
            for chat, mid in ((uid, t["msg"]), (db.get("channel"), t["chan_msg"])):
                if mid and chat:
                    db.queue({"k": "text", "chat": chat, "reply": mid, "unpin": mid,
                              "text": f"⚪ <b>{t['symbol']}</b> paper trade cancelled: account reset."})
        db.set_user(uid, start_balance=start, balance=start, run=u["run"] + 1, skipped=0)
