"""Zone Confirmation orders on BingX: the DEMO account (virtual VST money) or the REAL account. Same rules for both.
Real orders are sent only after the owner turned REAL on inside the bot.

A waiting limit becomes a resting LIMIT order with its stop-loss attached. After the fill the bot adds:
half at 50% of the way to TP, and the full TP. Then it moves the stop: to entry at 50%, to 25% of the way at 75%."""
import asyncio
import json
import logging
import math
import time
from decimal import ROUND_DOWN, Decimal

import bingx
import db
import render
import zc_engine as Z

log = logging.getLogger("zc_live")
lock = asyncio.Lock()
ACCTS = ("demo", "real")
acct = "demo"                                          # the account being handled; only changed while `lock` is held
ORDER = "/openApi/swap/v2/trade/order"
health = {"ok": 0, "error": ""}
gone, partial, placed, told, missed, cut = {}, {}, {}, set(), {}, {}
MAX_ORDERS = 190                                       # BingX allows 200 open orders


def mode():
    """'off', 'demo' or 'real'. Real needs the owner's confirmation from this version; an older saved mode never counts."""
    v = db.get("live", {})
    return "real" if v.get("mode") == "real" and v.get("confirmed") else "demo" if v.get("mode") == "demo" else "off"


def unit(a):
    return "USDT" if a == "real" else "VST"


def floor_to(x, places):
    return Decimal(str(x)).quantize(Decimal(1).scaleb(-int(places)), rounding=ROUND_DOWN)


def ready():
    return mode() != "off" and bool(bingx.KEY and bingx.SECRET)


def active(*status, only=None):
    return [r for r in db.rows(f"SELECT * FROM zc_demo WHERE status IN ({','.join('?' * len(status))}) ORDER BY id", *status)
            if only in (None, r["acct"])]


def save(rid, **kw):
    db.con.execute(f"UPDATE zc_demo SET {','.join(k + '=?' for k in kw)} WHERE id=?", (*kw.values(), rid))


def tell(r, text):
    t = db.one("SELECT msg FROM zc_trades WHERE id=?", r["trade_id"]) or {}
    db.queue({"k": "text", "chat": db.get("owner"), "reply": t.get("msg"),
              "text": f"{'💵' if r['acct'] == 'real' else '🧪'} <b>{r['symbol']} {r['side']}</b>  ·  {r['tf'].upper()}  ·  {r['acct'].upper()}\n{text}"}, 1)


def missing(e):
    return e.code in (80016, 109404, 109414, 109421) or "not exist" in e.msg.lower()


async def call(method, path, **p):
    r = await bingx.signed(acct, method, path, **p)
    if method != "GET":
        await asyncio.sleep(0.15)                      # stay well below the order rate limit
    return r


def side_of(p):
    s = p.get("positionSide")
    return s if s in ("LONG", "SHORT") else "LONG" if float(p["positionAmt"]) > 0 else "SHORT"


def orders_of(r, orders, kind):
    """Open exit orders of this position. kind: STOP or TAKE_PROFIT."""
    exit_side = "SELL" if r["side"] == "LONG" else "BUY"
    return [o for o in orders if o.get("symbol") == r["symbol"] and o.get("side") == exit_side
            and o.get("type") in (kind, kind + "_MARKET") and o.get("positionSide") in (r["side"], "BOTH", None)]


def way(r, part):
    return r["entry"] + part * (r["tp"] - r["entry"])


def stop_level(r):
    return (r["sl"], r["entry"], way(r, Z.LOCK_SL))[r["stage"]]


async def cancel(r, order_id):
    await call("DELETE", ORDER, symbol=r["symbol"], orderId=order_id)


async def exit_order(r, kind, price, qty, whole):
    """whole: close everything that is left. Otherwise only qty."""
    info = (await bingx.contracts())[r["symbol"]]
    p = dict(symbol=r["symbol"], side="SELL" if r["side"] == "LONG" else "BUY", type=kind + "_MARKET",
             positionSide=r["side"] if r["hedge"] else "BOTH", quantity=format(qty, "f"),
             stopPrice=round(price, int(info["pricePrecision"])), workingType="CONTRACT_PRICE")
    if whole:
        p["closePosition"] = True
    elif not r["hedge"]:
        p["reduceOnly"] = True
    return await call("POST", ORDER, **p)


async def add_exit(r, kind, price, qty, whole, name):
    """Place a missing exit order. Not repeated within 30 seconds, because BingX can list a new order late."""
    key = (r["id"], name)
    if time.time() - placed.get(key, 0) < 30:
        return
    placed[key] = time.time()
    try:
        o = await exit_order(r, kind, price, qty, whole)
        o = (o or {}).get("order", o) or {}
        if not whole and o.get("orderId"):
            db.put(f"zchalf:{r['id']}", str(o["orderId"]))
    except bingx.BxError as e:
        if e.code != 0 and key not in told:
            told.add(key)
            tell(r, f"⚠️ BingX refused the {name} order: {render_safe(e)}. I keep trying.")


def levels(r):
    """Every price where this trade can have an exit order."""
    return [r["sl"], r["entry"], way(r, Z.LOCK_SL), way(r, Z.PART_AT), r["tp"]]


async def sweep(orders):
    """Exit orders left from trades that already ended are cancelled, so they can never close a newer trade on the same coin.
    Only orders at the price levels of this bot's own trades are touched."""
    exits = [o for o in orders if str(o.get("type", "")).startswith(("STOP", "TAKE_PROFIT")) and float(o.get("stopPrice") or 0) > 0]
    if not exits:
        return
    names = {o.get("symbol") for o in exits}
    ended = [r for r in db.rows("SELECT * FROM zc_demo WHERE (status='closed' OR reason='merged') AND acct=? AND closed>?", acct, db.now_ms() - 30 * 86_400_000)
             if r["symbol"] in names]
    live = active("rest", "open", only=acct)
    for o in exits:
        px, fits = float(o["stopPrice"]), lambda r: bool(orders_of(r, [o], "STOP") or orders_of(r, [o], "TAKE_PROFIT"))
        old = [r for r in ended if fits(r)]
        if not old:
            continue
        tick = 10 ** -int((await bingx.contracts())[o["symbol"]]["pricePrecision"])
        at = lambda r: any(abs(px - x) <= max(tick, x * 1e-6) * 1.01 for x in levels(r))
        if any(fits(r) and at(r) for r in live) or not any(at(r) for r in old):
            continue
        try:
            await cancel(old[0], o["orderId"])
            orders.remove(o)
            log.info("%s: leftover %s order at %s cancelled", o["symbol"], o["type"], px)
        except bingx.BxError as e:
            if not missing(e):
                health["error"] = f"{o['symbol']}: a leftover order could not be cancelled: {e}"
                log.warning("%s", health["error"])


async def close_now(r, why):
    db.put(f"zcexit:{r['id']}", why)
    try:
        await call("POST", "/openApi/swap/v1/trade/closePosition", positionId=r["position_id"])
    except bingx.BxError as e:
        if e.code not in (0, 101205) and not missing(e):
            raise


# ---------------------------------------------------------------- new orders

def wanted(orders, positions, price):
    """Waiting limits that may rest on BingX now, nearest to price first."""
    out, seen = [], set()
    running = db.rows("SELECT symbol,tf FROM zc_trades WHERE status='open'")
    mine, resting = active("open", only=acct), active("rest", only=acct)
    for t in db.rows("SELECT * FROM zc_trades WHERE status='limit'"):
        if t["symbol"] in price:
            t["gap"] = abs(t["entry"] / price[t["symbol"]] - 1)
            out.append(t)
    out.sort(key=lambda t: (t["gap"], t["id"]))
    ok = []
    for t in out:
        key = (t["symbol"], t["side"])
        if key in seen:
            continue                                   # same coin and side on another timeframe: only the nearer limit rests
        seen.add(key)
        if any(x["symbol"] == t["symbol"] and x["tf"] != t["tf"] for x in running):
            continue                                   # that coin is already traded on the other timeframe
        if any(m["symbol"] == t["symbol"] and (m["tf"] != t["tf"] or m["side"] == t["side"]) for m in mine):
            continue
        if any(p["symbol"] == t["symbol"] and side_of(p) == t["side"] for p in positions) and not any(
                r["trade_id"] == t["id"] for r in resting):
            continue                                   # a position that is not from this bot
        ok.append(t)
    return ok


def size_key(t):
    return f"{t['margin']:g}x{t['lev']:g}"


async def place(t, price, hedge):
    info, d = (await bingx.contracts())[t["symbol"]], 1 if t["side"] == "LONG" else -1
    if (price - t["sl"]) * d <= 0:
        return                                         # price is already beyond the SL
    top = int(info.get("maxLongLeverage" if d == 1 else "maxShortLeverage") or t["lev"])
    lev, places = min(math.ceil(t["lev"]), top), int(info["pricePrecision"])   # BingX takes whole leverage only
    qty = floor_to(t["margin"] * min(t["lev"], top) / t["entry"], info["quantityPrecision"])
    entry, sl = round(t["entry"], places), round(t["sl"], places)
    row = dict(trade_id=t["id"], symbol=t["symbol"], tf=t["tf"], side=t["side"], entry=t["entry"], sl=t["sl"], tp=t["tp"],
               lev=lev, margin=t["margin"], hedge=int(hedge), sent=db.now_ms(), acct=acct)
    small = qty <= 0 or float(qty) < float(info.get("tradeMinQuantity") or 0) or float(qty) * entry < float(info.get("tradeMinUSDT") or 0)
    if abs(entry - sl) / entry >= 0.8 / lev:
        rid = db.insert("zc_demo", status="cancelled", final=1, reason=f"SL is beyond liquidation at {lev}x", qty=float(qty), **row)
        return tell(db.one("SELECT * FROM zc_demo WHERE id=?", rid), f"No order: at {lev}x the SL is beyond the liquidation price.")
    if small or (entry - sl) * d <= 0:
        rid = db.insert("zc_demo", status="cancelled", final=1, reason="below the BingX minimum", qty=float(qty), **row)
        return tell(db.one("SELECT * FROM zc_demo WHERE id=?", rid), "No order: this size is below the BingX minimum.")
    setup = f"zcset:{'real:' if acct == 'real' else ''}{t['symbol']}:{t['side'] if hedge else 'BOTH'}"
    if db.get(setup) != lev:
        m = await call("GET", "/openApi/swap/v2/trade/marginType", symbol=t["symbol"])
        if m.get("marginType") != "ISOLATED":
            await call("POST", "/openApi/swap/v2/trade/marginType", symbol=t["symbol"], marginType="ISOLATED")
        await call("POST", "/openApi/swap/v2/trade/leverage", symbol=t["symbol"], side=t["side"] if hedge else "BOTH", leverage=lev)
        db.put(setup, lev)
    coid = f"zc_{t['id']}_{db.now_ms()}"
    # Saved before sending, so a lost answer or a restart can never create a second order.
    rid = db.insert("zc_demo", status="rest", qty=float(qty), coid=coid, reason=size_key(t), **row)
    try:
        o = await call("POST", ORDER, symbol=t["symbol"], side="BUY" if d == 1 else "SELL", type="LIMIT",
                       positionSide=t["side"] if hedge else "BOTH", price=entry, quantity=format(qty, "f"), clientOrderId=coid,
                       timeInForce="GTC", stopLoss=json.dumps({"type": "STOP_MARKET", "stopPrice": sl, "workingType": "CONTRACT_PRICE"},
                                                              separators=(",", ":")))
        o = (o or {}).get("order", o) or {}
        if o.get("orderId"):
            save(rid, order_id=str(o["orderId"]))
    except bingx.BxError as e:
        if e.code != 0:
            save(rid, status="cancelled", final=1, reason=str(e)[:200])
            tell(db.one("SELECT * FROM zc_demo WHERE id=?", rid), f"BingX refused the limit order: {render_safe(e)}")


def render_safe(e):
    return str(e)[:160].replace("&", "&amp;").replace("<", "&lt;")


# ---------------------------------------------------------------- resting orders

async def check_rest(r, orders, pos, keep):
    o = next((x for x in orders if (r["order_id"] and str(x.get("orderId")) == r["order_id"])
              or str(x.get("clientOrderId", "")).lower() == r["coid"]), None)
    if o and not r["order_id"]:
        save(r["id"], order_id=str(o["orderId"]))
        r["order_id"] = str(o["orderId"])
    if pos and (not o or float(o.get("executedQty") or 0) > 0):
        if o:                                          # partly filled: give it a minute, then keep what was filled
            if time.time() - partial.setdefault(r["id"], time.time()) < 60:
                return
            await cancel(r, r["order_id"])
        partial.pop(r["id"], None)
        entry, qty = float(pos["avgPrice"]), abs(float(pos["positionAmt"]))
        save(r["id"], status="open", reason=None, entry=entry, qty=qty, position_id=str(pos["positionId"]), opened=db.now_ms())
        P = render.price
        tell(r, f"<b>Limit filled</b> at <code>{P(entry)}</code>\nPosition ${entry * qty:,.2f} {unit(r['acct'])} at {r['lev']:g}x\n"
                f"TP <code>{P(r['tp'])}</code>  SL <code>{P(r['sl'])}</code>")
        return
    if o:
        if r["trade_id"] not in keep:
            try:
                await cancel(r, r["order_id"])
                save(r["id"], status="cancelled", reason="not needed now")
            except bingx.BxError as e:
                if e.code != 0 and not missing(e):
                    raise
        return
    if db.now_ms() - r["sent"] < 15_000:
        return
    try:
        q = {"orderId": r["order_id"]} if r["order_id"] else {"clientOrderId": r["coid"]}
        x = await call("GET", ORDER, symbol=r["symbol"], **q)
        x = x.get("order", x)
        state = x.get("status")
        if state == "FILLED":                          # filled and already closed again
            save(r["id"], status="open", opened=int(x.get("updateTime") or db.now_ms()), entry=float(x.get("avgPrice") or r["entry"]),
                 position_id=str(x.get("positionID") or x.get("positionId") or ""), qty=float(x.get("executedQty") or r["qty"]))
            tell(r, "<b>Limit filled</b>")
        elif state in ("CANCELLED", "CANCELED", "EXPIRED", "FAILED", "REJECTED"):
            save(r["id"], status="cancelled", final=1, reason=f"order {state.lower()} on BingX")
    except bingx.BxError as e:
        if missing(e) and db.now_ms() - r["sent"] > 60_000:
            save(r["id"], status="cancelled", reason="never reached BingX")


# ---------------------------------------------------------------- open positions

async def result(r):
    now = db.now_ms()
    d = await call("GET", "/openApi/swap/v1/trade/positionHistory", symbol=r["symbol"], startTs=r["sent"] - 60_000,
                   endTs=now + 1000, pageIndex=0, pageSize=100)
    items = (d.get("positionHistory") or []) if isinstance(d, dict) else d or []
    p = next((x for x in items if r["position_id"] and str(x.get("positionId")) == r["position_id"]), None)
    if not p and not r["position_id"]:                 # filled and closed between two checks: find it by side and time
        used = {x["position_id"] for x in db.rows("SELECT position_id FROM zc_demo WHERE symbol=? AND id<>? AND acct=?", r["symbol"], r["id"], r["acct"])}
        p = next((x for x in items if x.get("positionSide") in (r["side"], "BOTH") and int(x.get("openTime") or 0) >= r["sent"] - 5000
                  and str(x.get("positionId")) not in used), None)
    if not p:
        if now - gone[r["id"]] > 900_000:
            save(r["id"], status="closed", closed=now, reason="result not available")
            tell(r, "The position is closed, but BingX gave no result for it.")
        return
    px, net = float(p.get("avgClosePrice") or r["entry"]), float(p.get("netProfit") or 0)
    if r["stage"] and worse(r, px):
        save(r["id"], stage=0)
        r["stage"] = 0
    half = r["stage"] and r["final"] != 2
    why = db.get(f"zcexit:{r['id']}") or ("Win: half was booked, rest closed" if half else "Closed in profit" if net > 0 else "Closed")
    with db.tx():
        save(r["id"], status="closed", closed=int(p.get("updateTime") or now), exit=px, net=net, reason=why)
        tell(r, f"{'✅' if net > 0 or half else '❌'} <b>{why}</b>\nAverage exit <code>{render.price(px)}</code>\n"
                f"Net  <b>{'-' if net < 0 else '+'}{abs(net):,.2f} {unit(r['acct'])}</b> after fees")
    gone.pop(r["id"], None)


async def protect(r, orders, amt, price):
    """The stop for the current stage must exist first. Old stops are removed only after the new one is in place."""
    info, d = (await bingx.contracts())[r["symbol"]], 1 if r["side"] == "LONG" else -1
    tick = 10 ** -int(info["pricePrecision"])
    near = lambda o, px: abs(float(o.get("stopPrice") or 0) - px) <= max(tick, px * 1e-6) * 1.01
    qty, level = floor_to(amt, info["quantityPrecision"]), stop_level(r)
    stops = orders_of(r, orders, "STOP")
    if not any(near(o, level) for o in stops) and time.time() - placed.get((r["id"], level), 0) > 30:
        if (price - level) * d <= 0:                   # price is already back at the new stop
            await close_now(r, "Closed at the moved SL")
            return
        known = [r["sl"], r["entry"], way(r, Z.LOCK_SL)]
        old = [o for o in stops if any(near(o, x) for x in known)]
        try:
            await exit_order(r, "STOP", level, qty, True)
        except bingx.BxError as e:
            if e.code == 0:
                return                                 # unknown result: look again in the next round
            for o in old:                              # BingX may allow only one: swap it
                await cancel(r, o["orderId"])
            old = []
            try:
                await exit_order(r, "STOP", level, qty, True)
            except bingx.BxError as e2:
                if e2.code == 0:
                    return
                tell(r, f"🚨 The SL could not be placed ({render_safe(e2)}). Closing this position.")
                await close_now(r, "Closed, SL not possible")
                return
        placed[r["id"], level] = time.time()
        for o in old:
            try:
                await cancel(r, o["orderId"])
            except bingx.BxError as e:
                if not missing(e):
                    log.warning("old stop not removed: %s", e)
    takes = orders_of(r, orders, "TAKE_PROFIT")
    if not any(near(o, r["tp"]) for o in takes):
        await add_exit(r, "TAKE_PROFIT", r["tp"], qty, True, "take-profit")
    half = floor_to(r["qty"] / 2, info["quantityPrecision"])
    if r["stage"] == 0 and half >= Decimal(str(info.get("tradeMinQuantity") or 0)) and half > 0 and not any(
            near(o, way(r, Z.PART_AT)) for o in takes):
        if (way(r, Z.PART_AT) - price) * d > 0:
            await add_exit(r, "TAKE_PROFIT", way(r, Z.PART_AT), half, False, "50% take-profit")


async def half_filled(r, orders, best):
    """True only when the 50% order really filled. A smaller position alone proves nothing: an SL can close a part too."""
    if any(abs(float(o.get("stopPrice") or 0) / way(r, Z.PART_AT) - 1) < 1e-4 for o in orders_of(r, orders, "TAKE_PROFIT")):
        return False                                   # still waiting
    if best >= Z.PART_AT * 0.98:
        return True
    oid = db.get(f"zchalf:{r['id']}")
    if not oid:
        return False
    try:
        x = await call("GET", ORDER, symbol=r["symbol"], orderId=oid)
        return x.get("order", x).get("status") == "FILLED"
    except bingx.BxError as e:
        if missing(e):
            return False
        raise


async def merge(positions):
    """BingX keeps one position per coin and side. If two trades point to it, the first one follows it alone."""
    first = {}
    for r in active("open", only=acct):
        key = (r["symbol"], r["side"])
        if key not in first:
            first[key] = r
            continue
        pos = next((p for p in positions if p["symbol"] == r["symbol"] and side_of(p) == r["side"]), None)
        if not pos:
            continue                                   # already closed: the result decides
        k, amt = first[key], abs(float(pos["positionAmt"]))
        if not k["stage"]:
            save(k["id"], qty=amt, entry=float(pos["avgPrice"]))
        k = db.one("SELECT * FROM zc_demo WHERE id=?", k["id"])
        info = (await bingx.contracts())[k["symbol"]]
        await exit_order(k, "STOP", stop_level(k), floor_to(amt, info["quantityPrecision"]), True)   # one SL for everything
        save(r["id"], status="cancelled", final=1, reason="merged", closed=db.now_ms())


def worse(r, px):
    """Exit on the losing side of the entry: then no half was booked in profit, whatever the bot believed."""
    return (px - r["entry"]) * (1 if r["side"] == "LONG" else -1) < 0


def repair():
    """One time: results from before this fix. One position counts once, and a false 'half booked' is not a win."""
    seen = set()
    for r in db.rows("SELECT * FROM zc_demo WHERE status='closed' ORDER BY id"):
        key = (r["acct"], r["symbol"], r["position_id"])
        if r["position_id"] and key in seen:
            save(r["id"], status="cancelled", final=1, reason="merged")
            continue
        seen.add(key)
        if r["stage"] and r["exit"] and worse(r, r["exit"]):
            save(r["id"], stage=0)


async def check_open(r, orders, pos):
    if not pos:
        if r["id"] in gone:                            # must be missing twice in a row
            await result(r)
        else:
            gone[r["id"]] = db.now_ms()
        return
    gone.pop(r["id"], None)
    if r["position_id"] != str(pos["positionId"]):
        save(r["id"], position_id=str(pos["positionId"]))
        r["position_id"] = str(pos["positionId"])
    d, amt = 1 if r["side"] == "LONG" else -1, abs(float(pos["positionAmt"]))
    c = await bingx.klines(r["symbol"], limit=2, interval="1m")
    if not c:
        return
    price = c[-1]["c"]
    seen = [price] + [x["h"] if d == 1 else x["l"] for x in c if x["t"] >= r["opened"]]
    best = max((x - r["entry"]) / (r["tp"] - r["entry"]) for x in seen)
    P = render.price
    if r["stage"] == 0:
        less = amt < r["qty"] * 0.75
        half_done = less and await half_filled(r, orders, best)
        cut[r["id"]] = cut.get(r["id"], 0) + 1 if less and not half_done else 0
        if cut[r["id"]] >= 2:                          # part of it was closed, but not by the 50% order: go on with the rest
            for o in orders_of(r, orders, "TAKE_PROFIT"):
                if abs(float(o.get("stopPrice") or 0) / way(r, Z.PART_AT) - 1) < 1e-4:
                    try:
                        await cancel(r, o["orderId"])  # its size no longer fits, a new one follows
                    except bingx.BxError as e:
                        if not missing(e):
                            raise
                    placed.pop((r["id"], "50% take-profit"), None)
            save(r["id"], qty=amt)
            r["qty"], cut[r["id"]] = amt, 0
        if not less and best >= Z.PART_AT and (price - way(r, Z.PART_AT)) * d >= 0 and not any(
                abs(float(o.get("stopPrice") or 0) / way(r, Z.PART_AT) - 1) < 1e-4 for o in orders_of(r, orders, "TAKE_PROFIT")):
            missed[r["id"]] = missed.get(r["id"], 0) + 1
            if missed[r["id"]] in (1, 3):              # seen twice in a row, and never sent more than once
                return
            info = (await bingx.contracts())[r["symbol"]]          # the half order is not resting: close half at market
            half = floor_to(r["qty"] / 2, info["quantityPrecision"])
            if half > 0 and half >= Decimal(str(info.get("tradeMinQuantity") or 0)) and missed[r["id"]] == 2:
                p = {} if r["hedge"] else {"reduceOnly": True}
                await call("POST", ORDER, symbol=r["symbol"], side="SELL" if d == 1 else "BUY", type="MARKET",
                           positionSide=r["side"] if r["hedge"] else "BOTH", quantity=format(half, "f"), **p)
                return
            save(r["id"], stage=1, final=2)            # too small to split, or BingX refused the half
            r["stage"] = 1
            tell(r, f"⚠️ <b>50% of the way</b>\nHalf could not be closed, the trade is too small to split. SL moves to entry <code>{P(r['entry'])}</code>")
        elif half_done:
            save(r["id"], stage=1)
            r["stage"] = 1
            tell(r, f"💰 <b>Half closed in profit</b> at 50% of the way\nSL moves to entry <code>{P(r['entry'])}</code>")
    if r["stage"] == 1 and best >= Z.LOCK_AT:
        save(r["id"], stage=2)
        r["stage"] = 2
        tell(r, f"🔒 <b>75% of the way</b>\nSL moves to <code>{P(way(r, Z.LOCK_SL))}</code>")
    await protect(r, orders, amt, price)


# ---------------------------------------------------------------- loop

async def step():
    """One round for each account. The account that is not selected only finishes what is already there."""
    global acct
    first = None
    for acct in ACCTS:
        try:
            await round_()
        except Exception as e:                         # trouble on one account must not stop the other
            first = first or e
    if first:
        raise first


async def round_():
    rows, on = active("rest", "open", only=acct), ready() and mode() == acct
    recent = db.one("SELECT 1 x FROM zc_demo WHERE status='closed' AND acct=? AND closed>? LIMIT 1", acct, db.now_ms() - 600_000)
    if not rows and not on and not recent:
        return
    d = await call("GET", "/openApi/swap/v2/trade/openOrders")   # orders first: a fill in between then looks unfinished, not lost
    orders = (d.get("orders") or []) if isinstance(d, dict) else d or []
    positions = await bingx.positions(acct)
    await sweep(orders)
    try:
        await merge(positions)
    except bingx.BxError as e:
        health["error"] = f"merged position: {e}"
        log.warning("%s", health["error"])
    rows = active("rest", "open", only=acct)
    price = await bingx.last_prices()
    todo = wanted(orders, positions, price) if on else []
    keep = {t["id"] for t in todo}
    # A limit touched on BingX keeps resting while the paper trade that came from it is still running.
    keep |= {t["id"] for t in db.rows("SELECT id FROM zc_trades WHERE status='open'")} if on else set()
    busy = {(r["symbol"], r["tf"]) for r in rows if r["status"] == "open"}
    blocked = {r["trade_id"] for r in rows if r["status"] == "rest" and any(s == r["symbol"] and tf != r["tf"] for s, tf in busy)}
    keep -= blocked
    size = {t["id"]: t for t in todo}                  # margin or leverage was changed: replace the resting order
    keep -= {r["trade_id"] for r in rows if r["status"] == "rest" and r["trade_id"] in size
             and (r["reason"] or f"{r['margin']:g}x{r['lev']:g}") != size_key(size[r["trade_id"]])}
    for r in rows:
        pos = next((p for p in positions if p["symbol"] == r["symbol"] and side_of(p) == r["side"]), None)
        try:
            await (check_rest(r, orders, pos, keep) if r["status"] == "rest" else check_open(r, orders, pos))
        except bingx.BxError as e:
            health["error"] = f"{r['symbol']}: {e}"
            log.warning("%s: %s", r["symbol"], e)
    if not on:
        return
    have = {r["trade_id"] for r in active("rest", "open", only=acct)} | {
        r["trade_id"] for r in db.rows("SELECT trade_id FROM zc_demo WHERE (status='closed' OR final=1) AND acct=?", acct)}
    room = MAX_ORDERS - len(orders)
    used = {(r["symbol"], r["side"]) for r in active("rest", "open", only=acct)}   # never two entries on one position
    new = [t for t in todo if t["id"] not in have and (t["symbol"], t["side"]) not in used][:min(10, max(room, 0))]
    if new:
        free = (await bingx.account(acct))["free"]
        hedge = str((await call("GET", "/openApi/swap/v1/positionSide/dual")).get("dualSidePosition")).lower() == "true"
        taken = {(p["symbol"]) for p in positions} | {r["symbol"] for r in active("rest", "open", only=acct)}
        for t in new:
            if not hedge and t["symbol"] in taken:
                continue                               # one-way mode cannot hold both sides of a coin
            if free < t["margin"] * 1.05:
                health["error"] = f"Not enough free {unit(acct)} for more limit orders"
                break
            try:
                await place(t, price[t["symbol"]], hedge)
            except bingx.BxError as e:                 # margin mode or leverage was refused: no order was sent
                health["error"] = f"{t['symbol']}: {e}"
                if e.code != 0:
                    rid = db.insert("zc_demo", trade_id=t["id"], symbol=t["symbol"], tf=t["tf"], side=t["side"], status="cancelled",
                                    final=1, reason=str(e)[:200], entry=t["entry"], sl=t["sl"], tp=t["tp"], sent=db.now_ms(), acct=acct)
                    tell(db.one("SELECT * FROM zc_demo WHERE id=?", rid), f"No order: {render_safe(e)}")
                continue
            free -= t["margin"]
            taken.add(t["symbol"])


async def loop():
    fails = 0
    while True:
        try:
            health["error"] = ""
            async with lock:
                await step()
            health["ok"], fails = time.time(), 0
        except Exception as e:
            fails += 1
            health["error"] = str(e) if isinstance(e, bingx.BxError) else type(e).__name__
            log.warning("BingX check failed: %s", health["error"], exc_info=not isinstance(e, bingx.BxError))
            if fails == 12 and active("open"):
                db.queue({"k": "text", "chat": db.get("owner"), "text": "🚨 I cannot read your BingX account. SL and TP orders already on BingX stay "
                          "active, but the SL is not being moved right now."})
        await asyncio.sleep(5)


async def close_all():
    """Cancel every resting zone order and close every zone position, on both accounts."""
    global acct
    async with lock:
        n = 0
        for r in active("rest"):
            acct = r["acct"]
            if r["order_id"]:
                try:
                    await cancel(r, r["order_id"])
                except bingx.BxError as e:
                    if not missing(e):
                        raise
            save(r["id"], status="cancelled", final=1, reason="closed by owner")
        for r in active("open"):
            acct = r["acct"]
            await close_now(r, "Closed by you")
            n += 1
        return n
