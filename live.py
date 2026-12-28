"""Owner-only exchange trading. Off by default. 'demo' uses BingX virtual VST money, 'real' uses USDT."""
import asyncio
import datetime as dt
import html
import json
import logging
import os
from decimal import ROUND_DOWN, Decimal

import bingx
import db
import strategy as S

log = logging.getLogger("live")
lock = asyncio.Lock()
gone = {}
state = {"guard": 0}
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
DEFAULT = {"mode": "off", "risk": 0.5, "lev": 10, "max_open": 2, "day_stop": 3.0, "capital": 1000}   # capital 0 = full balance


def cfg():
    return {**DEFAULT, **db.get("live", {})}


def real_allowed():
    return os.getenv("ALLOW_REAL_TRADING", "").lower() in ("yes", "true", "1")


def tell(text, reply=None):
    db.queue({"k": "text", "chat": db.get("owner"), "text": text, "reply": reply})


def floor_to(x, places):
    return Decimal(str(x)).quantize(Decimal(1).scaleb(-int(places)), rounding=ROUND_DOWN)


def base(c, balance):
    """Money used for sizing: the trading balance the owner chose, never more than the account holds."""
    return min(balance, c["capital"]) if c["capital"] else balance


def day_loss_pct(c):
    """Today's result in percent of the trading balance. Uses R, so a changed trade size does not distort it."""
    midnight = dt.datetime.now(IST).replace(hour=0, minute=0, second=0, microsecond=0)
    r = db.one("SELECT SUM(r) s FROM trades WHERE mode=? AND status='closed' AND closed>=?",
               c["mode"], int(midnight.timestamp() * 1000))
    return -(r["s"] or 0) * c["risk"]


def alert(kind, tid):
    db.queue({"k": kind, "trade": tid, "to": "dm"})


async def on_signals(signals):
    async with lock:
        opened = 0
        for s in signals:
            c = cfg()
            if c["mode"] == "off" or opened >= S.MAX_NEW_PER_SCAN:
                return
            mine = db.rows("SELECT * FROM trades WHERE mode IN ('demo','real') AND status IN ('open','pending')")
            if len(mine) >= min(c["max_open"], S.MAX_OPEN) or any(t["symbol"] == s["symbol"] for t in mine):
                continue
            try:
                opened += await enter(c, s)
            except bingx.BxError as e:
                tell(f"⚠️ <b>{s['symbol']}</b> {c['mode']} order was not placed.\nReason: {html.escape(str(e)[:180])}")
            except Exception as e:
                log.exception("entry failed")
                tell(f"⚠️ <b>{s['symbol']}</b> {c['mode']} entry error: {type(e).__name__}. Check BingX.")


async def enter(c, s):
    mode, sym, side = c["mode"], s["symbol"], s["side"]
    acc = await bingx.account(mode)
    money = base(c, acc["balance"])
    if mode == "real" and day_loss_pct(c) >= c["day_stop"]:      # DEMO keeps trading so the test stays complete
        tell(f"🛑 REAL money daily loss stop ({c['day_stop']}%) reached. {sym} was skipped. New entries resume tomorrow (IST).")
        return 0
    if await bingx.positions(mode, sym):
        tell(f"⚠️ {sym} skipped: your BingX account already has a position in it.")
        return 0
    info = (await bingx.contracts())[sym]
    bid, ask = await bingx.book(sym)
    ref = ask if side == "LONG" else bid
    sl, tp = S.levels(side, ref, s["atr"])
    d = 1 if side == "LONG" else -1
    lev = min(c["lev"], int(info.get("maxLongLeverage" if d == 1 else "maxShortLeverage") or c["lev"]))
    value = money * c["risk"] / 100 / (s["atr"] / ref)
    qty = floor_to(value / ref, info["quantityPrecision"])
    value = float(qty) * ref
    if float(qty) < float(info.get("tradeMinQuantity") or 0) or value < float(info.get("tradeMinUSDT") or 0) or qty <= 0:
        tell(f"⚠️ {sym} skipped: ${value:.2f} is below the BingX minimum order. The size is never rounded up.")
        return 0
    if value / lev > acc["free"] * 0.95:
        tell(f"⚠️ {sym} {mode} trade skipped: it needs {value / lev:,.2f} margin at {lev}x, but only {acc['free']:,.2f} is free.")
        return 0
    if s["atr"] / ref >= 0.8 / lev:
        tell(f"⚠️ {sym} {mode} trade skipped: at {lev}x the stop-loss is too close to liquidation. Lower the leverage.")
        return 0
    places = int(info["pricePrecision"])
    sl, tp = round(sl, places), round(tp, places)
    if (ref - sl) * d <= 0 or (tp - ref) * d <= 0:
        return 0

    hedge = str((await bingx.signed(mode, "GET", "/openApi/swap/v1/positionSide/dual"))
                .get("dualSidePosition")).lower() == "true"
    m = await bingx.signed(mode, "GET", "/openApi/swap/v2/trade/marginType", symbol=sym)
    if m.get("marginType") != "ISOLATED":
        await bingx.signed(mode, "POST", "/openApi/swap/v2/trade/marginType", symbol=sym, marginType="ISOLATED")
    await bingx.signed(mode, "POST", "/openApi/swap/v2/trade/leverage", symbol=sym,
                       side=side if hedge else "BOTH", leverage=lev)

    owner, coid = db.get("owner"), f"s12_{mode}_{s['id']}_{db.now_ms()}"
    # Saved BEFORE sending: a crash or timeout can never lead to a forgotten or doubled order.
    tid = db.insert("trades", user_id=owner, run=0, mode=mode, signal_id=s["id"], symbol=sym, side=side,
                    entry=ref, sl=sl, tp=tp, atr=s["atr"], qty=float(qty), notional=value, margin=value / lev,
                    lev=lev, risk=money * c["risk"] / 100, opened=s["t"] + S.TF_MS,
                    status="pending", coid=coid)
    db.put(f"base:{tid}", money)
    leg = lambda kind, px: json.dumps({"type": kind, "stopPrice": px, "workingType": "CONTRACT_PRICE"},
                                      separators=(",", ":"))
    try:
        await bingx.signed(mode, "POST", "/openApi/swap/v2/trade/order", symbol=sym,
                           side="BUY" if d == 1 else "SELL", positionSide=side if hedge else "BOTH",
                           type="MARKET", quantity=format(qty, "f"), clientOrderId=coid,
                           stopLoss=leg("STOP_MARKET", sl), takeProfit=leg("TAKE_PROFIT_MARKET", tp))
    except bingx.BxError as e:
        if e.code != 0:                                # BingX clearly refused it
            db.set_trade(tid, status="void", reason=str(e)[:200])
            raise
    for wait in (0.6, 1.5, 3):                         # success or unknown: ask BingX what happened
        await asyncio.sleep(wait)
        if await confirm(db.trade(tid)):
            break
    return 1


async def confirm(t):
    """Turn a pending trade into an open one after BingX shows the position."""
    try:
        pos = await bingx.positions(t["mode"], t["symbol"])
    except bingx.BxError:
        return False
    if pos:
        p = pos[0]
        entry, qty = float(p["avgPrice"]), abs(float(p["positionAmt"]))
        with db.tx():
            db.set_trade(t["id"], status="open", entry=entry, qty=qty, notional=entry * qty,
                         margin=entry * qty / t["lev"], position_id=str(p["positionId"]))
            alert("entry", t["id"])
        state["guard"] = 0
        return True
    if db.now_ms() - t["opened"] > 90_000:
        try:
            o = await bingx.signed(t["mode"], "GET", "/openApi/swap/v2/trade/order",
                                   symbol=t["symbol"], clientOrderId=t["coid"])
            o = o.get("order", o)
            if o.get("status") == "FILLED":            # filled and already closed again
                p = await history(t, None)
                if p:
                    with db.tx():
                        db.set_trade(t["id"], status="open", entry=float(p["avgPrice"]),
                                     position_id=str(p["positionId"]))
                        alert("entry", t["id"])
                    return True
                return False
            if o.get("status") not in ("CANCELLED", "FAILED"):
                return False
            why = o.get("status")
        except bingx.BxError as e:
            if e.code not in (80016, 109404):
                return False
            why = "not found"
        with db.tx():
            db.set_trade(t["id"], status="void", reason=why)
            tell(f"⚪ {t['symbol']} {t['mode']} order was not filled ({why}). No position was opened.")
    return False


async def history(t, pid):
    now = db.now_ms()
    d = await bingx.signed(t["mode"], "GET", "/openApi/swap/v1/trade/positionHistory", symbol=t["symbol"],
                           startTs=t["opened"] - 60_000, endTs=now + 1000, pageIndex=0, pageSize=100)
    items = d.get("positionHistory") or [] if isinstance(d, dict) else d or []
    for p in items:
        if (str(p.get("positionId")) == pid) if pid else (p.get("positionSide") in (t["side"], "BOTH")
                                                         and int(p.get("openTime") or 0) >= t["opened"]):
            return p
    return None


async def finish(t):
    """The position is gone from BingX: record its true exit price, fees and funding."""
    p = await history(t, t["position_id"])
    if not p:
        if db.now_ms() - gone[t["id"]] > 600_000 and not db.get(f"nohist:{t['id']}"):
            db.put(f"nohist:{t['id']}", 1)
            tell(f"⚠️ {t['symbol']} closed on BingX, but its result is not available yet. I will keep checking.")
        return
    px = float(p.get("avgClosePrice") or t["entry"])
    net = float(p.get("netProfit") or 0)
    asked = db.get(f"exit:{t['id']}")
    reason = asked or ("TP" if abs(px - t["tp"]) < abs(px - t["sl"]) else "SL")
    if not asked and min(abs(px - t["tp"]), abs(px - t["sl"])) > 0.35 * t["atr"]:
        reason = "MANUAL"
    try:
        bal = (await bingx.account(t["mode"]))["balance"]
    except bingx.BxError:
        bal = None
    used = db.get(f"base:{t['id']}") or (bal - net if bal else 0)
    with db.tx():
        db.set_trade(t["id"], status="closed", exit=px, closed=int(p.get("updateTime") or db.now_ms()),
                     reason=reason, net=net, fees=abs(float(p.get("positionCommission") or 0)), r=net / t["risk"],
                     pct=100 * net / used if used else None, bal_after=bal)
        alert("exit", t["id"])
    gone.pop(t["id"], None)


async def close(t, reason):
    db.put(f"exit:{t['id']}", reason)
    try:
        await bingx.signed(t["mode"], "POST", "/openApi/swap/v1/trade/closePosition", positionId=t["position_id"])
    except bingx.BxError as e:
        if e.code not in (0, 101205):
            db.put(f"exit:{t['id']}", None)
            raise


async def guard(t, pos):
    """Make sure a stop-loss and take-profit really exist on BingX. Replace a missing one."""
    orders = await bingx.signed(t["mode"], "GET", "/openApi/swap/v2/trade/openOrders", symbol=t["symbol"])
    orders = orders.get("orders") or [] if isinstance(orders, dict) else orders or []
    exit_side = "SELL" if t["side"] == "LONG" else "BUY"
    kinds = {o.get("type") for o in orders if o.get("side") == exit_side}
    for kind, name, px in (("STOP", "stop-loss", t["sl"]), ("TAKE_PROFIT", "take-profit", t["tp"])):
        if kinds & {kind, kind + "_MARKET", "TRAILING_TP_SL"}:
            continue
        hedge = str((await bingx.signed(t["mode"], "GET", "/openApi/swap/v1/positionSide/dual"))
                    .get("dualSidePosition")).lower() == "true"
        extra = {"positionSide": t["side"]} if hedge else {"positionSide": "BOTH", "reduceOnly": True}
        try:
            await bingx.signed(t["mode"], "POST", "/openApi/swap/v2/trade/order", symbol=t["symbol"],
                               side=exit_side, type=kind + "_MARKET", stopPrice=px, workingType="CONTRACT_PRICE",
                               quantity=format(Decimal(str(abs(float(pos["positionAmt"])))), "f"), **extra)
            tell(f"🛡 {t['symbol']}: the {name} was missing on BingX, so I placed it again.", t["msg"])
        except bingx.BxError as e:
            if kind == "STOP" and e.code != 0:
                tell(f"🚨 {t['symbol']}: the stop-loss could not be placed ({e}). Closing the position now.", t["msg"])
                await close(t, "NO SL")
                return
            tell(f"⚠️ {t['symbol']}: the {name} could not be placed ({e}). Check BingX.", t["msg"])


async def check():
    active = db.rows("SELECT * FROM trades WHERE mode IN ('demo','real') AND status IN ('open','pending')")
    if not active:
        return
    state["guard"] += 1
    for mode in {t["mode"] for t in active}:
        pos = {str(p["positionId"]): p for p in await bingx.positions(mode)}
        for t in [x for x in active if x["mode"] == mode]:
            if t["status"] == "pending":
                await confirm(t)
                continue
            p = pos.get(t["position_id"])
            if not p:
                if t["id"] in gone:                    # must be missing twice in a row
                    await finish(t)
                else:
                    gone[t["id"]] = db.now_ms()
                continue
            gone.pop(t["id"], None)
            if db.now_ms() >= t["opened"] + S.HOLD_MS:
                await close(t, "TIME")
            elif state["guard"] % 6 == 1:
                await guard(t, p)


async def loop():
    fails = 0
    while True:
        try:
            if bingx.KEY:
                async with lock:
                    await check()
            fails = 0
        except Exception as e:
            fails += 1
            log.warning("live check failed: %s", e if isinstance(e, bingx.BxError) else type(e).__name__)
            if fails == 6:
                tell("🚨 I cannot read your BingX account. SL and TP orders already on BingX stay active, "
                     "but the 4-hour exit is not being checked. Please look at BingX.")
        await asyncio.sleep(10)


async def close_all():
    async with lock:
        n = 0
        for t in db.rows("SELECT * FROM trades WHERE mode IN ('demo','real') AND status='open'"):
            await close(t, "MANUAL")
            n += 1
        return n
