"""Telegram screens for Zone Confirmation. main.py passes in its own helpers."""
import asyncio
import re
import time

import bingx
import db
import live
import render
import zc
import zc_live
from tg import btn, kb

show = pad = is_owner = None
STAGE = ("", "\n💰 Half booked, SL at entry", "\n🔒 Half booked, SL in profit")
ZB = btn("⬅️ Zone signals", "zc")


def on(v):
    return "success" if v else "danger"


def cash(x):
    return f"{'-' if x < 0 else '+'}${abs(x):,.2f}"


async def menu(ctx, u, *_):
    await pad(ctx, u, "zc")
    db.set_user(u["id"], state="")
    c, s, h = zc.cfg(), zc.stats(), zc.health
    n = lambda st: db.one("SELECT COUNT(*) n FROM zc_trades WHERE status=?", st)["n"]
    text = (f"🎯 <b>Zone Confirmation</b>  ·  paper\n\nStatus  <b>{'ON' if c['on'] else 'PAUSED'}</b>\n"
            f"Timeframes  <b>{', '.join(t.upper() for t in c['tfs']) or 'none'}</b>\n"
            f"Each trade  <b>${c['margin']:g} margin at {c['lev']:g}x</b>  (${c['margin'] * c['lev']:,.0f} position)\n\n"
            f"Limit orders waiting  <b>{n('limit')}</b>\nOpen trades  <b>{n('open')}</b>\n"
            f"Closed  <b>{s['n']}</b>  ·  net  <b>{cash(s['net'])}</b>\n\n🧪 BingX demo orders  <b>{demo_state()}</b>")
    if h["loading"]:
        text += f"\n\n⏳ First load, {h['loading']}"
    elif h["scan"]:
        text += f"\n\nLast scan {int(time.time() - h['scan'])}s ago, {h['coins']} coins"
    if h["error"] and is_owner(u["id"]):
        text += f"\nLast problem  <code>{tg_safe(h['error'][:120])}</code>"
    await show(ctx, text, kb([btn("⏳ Limit orders", "zcl:0", "primary"), btn("📈 Zone trades", "zct:0", "primary")],
                             [btn("🧪 Demo orders", "zcd", "primary")] if is_owner(u["id"]) else [],
                             [btn("📊 Zone results", "zcr", "primary"), btn("📘 Zone rules", "zci")],
                             [btn("⚙️ Zone settings", "zcs", "success")] if is_owner(u["id"]) else [], [btn("⬅️ Menu", "home")]))


def demo_state():
    if live.cfg()["mode"] != "demo":
        return "OFF, turn on DEMO in Exchange trading"
    return "ON" if zc_live.ready() else "OFF"


async def demo(ctx, u, *_):
    """What is really on the BingX demo account for this strategy."""
    await pad(ctx, u, "zc")
    rest, open_ = zc_live.active("rest"), zc_live.active("open")
    done = db.rows("SELECT * FROM zc_demo WHERE status='closed' ORDER BY closed DESC,id DESC")
    px, P, out = await prices({r["symbol"] for r in open_}), render.price, []
    for r in open_[:10]:
        now, d = px[r["symbol"]], 1 if r["side"] == "LONG" else -1
        out.append(f"{'🟢' if d == 1 else '🔴'} <b>{r['symbol'].replace('-USDT', '')} {r['side']}</b>  ·  {r['tf'].upper()}\n"
                   f"Entry <code>{P(r['entry'])}</code>  Now <code>{P(now) if now else '-'}</code>\n"
                   f"TP <code>{P(r['tp'])}</code>  SL <code>{P(zc_live.stop_level(r))}</code>{STAGE[r['stage'] or 0]}")
    net = sum(r["net"] or 0 for r in done)
    text = (f"🧪 <b>BingX demo orders</b>\n\nStatus  <b>{demo_state()}</b>\nLimit orders on BingX  <b>{len(rest)}</b>\nOpen positions  <b>{len(open_)}</b>\n"
            f"Closed  <b>{len(done)}</b>  ·  {sum((r['net'] or 0) > 0 for r in done)} wins  ·  net  <b>{net:+,.2f} VST</b>")
    if zc_live.health["ok"]:
        text += f"\nLast check {int(time.time() - zc_live.health['ok'])}s ago"
    if zc_live.health["error"]:
        text += f"\nLast problem  <code>{tg_safe(zc_live.health['error'][:120])}</code>"
    refused = db.rows("SELECT symbol,tf,reason FROM zc_demo WHERE final=1 AND status='cancelled' ORDER BY id DESC LIMIT 3")
    if refused:
        text += "\n\n<b>Not placed or cancelled</b>\n" + "\n".join(f"{r['symbol'].replace('-USDT', '')} {r['tf'].upper()}: {tg_safe((r['reason'] or '')[:80])}" for r in refused)
    if out:
        text += "\n\n" + "\n\n".join(out)
    await show(ctx, text, kb([btn("🔄 Refresh", "zcd", "primary"), btn("💹 Exchange trading", "live")], [ZB]))


def tg_safe(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


async def prices(syms):
    gate = asyncio.Semaphore(8)

    async def one(s):
        async with gate:
            try:
                return s, (await bingx.klines(s, limit=2, interval="5m"))[-1]["c"]
            except (bingx.BxError, IndexError):
                return s, None
    return dict(await asyncio.gather(*(one(s) for s in syms)))


def pages(name, page, more):
    return ([btn("◀️ Back", f"{name}:{page - 1}")] if page else []) + ([btn("More ▶️", f"{name}:{page + 1}")] if more else [])


async def limits(ctx, u, page="0"):
    await pad(ctx, u, "zc")
    page, size = int(page), 8
    ts = db.rows("SELECT * FROM zc_trades WHERE status='limit'")
    px = await prices({t["symbol"] for t in ts})
    gap = lambda t: 100 * (t["entry"] / px[t["symbol"]] - 1) if px[t["symbol"]] else 999
    ts.sort(key=lambda t: abs(gap(t)))
    P, out = render.price, []
    for t in ts[page * size:(page + 1) * size]:
        far = f"{gap(t):+.2f}% from price" if px[t["symbol"]] else "price not available"
        out.append(f"{'🟢' if t['side'] == 'LONG' else '🔴'} <b>{t['symbol'].replace('-USDT', '')} {t['side']}</b>  ·  {t['tf'].upper()}\n"
                   f"Limit <code>{P(t['entry'])}</code>  ({far})\nTP <code>{P(t['tp'])}</code>  SL <code>{P(t['sl'])}</code>  R:R 1:{t['rr']:.1f}\n"
                   f"<i>Placed {render.when(t['placed'])}</i>")
    await show(ctx, f"⏳ <b>Limit orders</b>  ·  {len(ts)} waiting, nearest first\n\n" + ("\n\n".join(out) or "None waiting right now."),
               kb(pages("zcl", page, len(ts) > (page + 1) * size), [btn("🔄 Refresh", f"zcl:{page}", "primary"), ZB]))


async def trades(ctx, u, page="0"):
    await pad(ctx, u, "zc")
    page, size = int(page), 8
    ts = db.rows("SELECT * FROM zc_trades WHERE status='open' ORDER BY opened DESC,id DESC")
    px = await prices({t["symbol"] for t in ts})
    move = lambda t, p: (p / t["entry"] - 1) * (1 if t["side"] == "LONG" else -1) * t["margin"] * t["lev"]
    half = lambda t: (t["entry"] + t["tp"]) / 2                            # half is closed here once stage 1 is reached
    pnl = lambda t: (move(t, px[t["symbol"]]) if not t["stage"] else (move(t, half(t)) + move(t, px[t["symbol"]])) / 2) if px[t["symbol"]] else 0
    P, out = render.price, []
    for t in ts[page * size:(page + 1) * size]:
        now = P(px[t["symbol"]]) if px[t["symbol"]] else "-"
        out.append(f"{'🟢' if t['side'] == 'LONG' else '🔴'} <b>{t['symbol'].replace('-USDT', '')} {t['side']}</b>  ·  {t['tf'].upper()}\n"
                   f"Entry <code>{P(t['entry'])}</code>  Now <code>{now}</code>\nTP <code>{P(t['tp'])}</code>  SL <code>{P(t['cur_sl'] or t['sl'])}</code>{STAGE[t['stage'] or 0]}\n<b>{cash(pnl(t))}</b>")
    text = f"📈 <b>Zone trades</b>  ·  {len(ts)} open\n\n" + ("\n\n".join(out) or "None open. A trade opens when price touches a limit order.")
    if ts:
        text += f"\n\nAll open, before fees  <b>{cash(sum(map(pnl, ts)))}</b>\nMargin in use  <b>${sum(t['margin'] for t in ts):,.0f}</b>"
    await show(ctx, text, kb(pages("zct", page, len(ts) > (page + 1) * size), [btn("🔄 Refresh", f"zct:{page}", "primary"), ZB]))


async def results(ctx, u, *_):
    await pad(ctx, u, "zc")
    s, lines = zc.stats(), []
    for tf in zc.TF:
        x = zc.stats(tf)
        if x["n"]:
            lines.append(f"{tf.upper()}: {x['n']} trades, {x['wr']:.0f}% wins, {x['r']:+.1f}R, {cash(x['net'])}")
    last = db.rows("SELECT * FROM zc_trades WHERE status='closed' ORDER BY closed DESC,id DESC LIMIT 10")
    hist = [f"{'✅' if t['net'] > 0 else '❌'} {t['symbol'].replace('-USDT', '')} {t['tf'].upper()} {t['side'].lower()}  {t['r']:+.2f}R  {cash(t['net'])}" for t in last]
    await show(ctx, f"📊 <b>Zone results</b>  ·  paper, after 0.05% cost per side\n\nClosed  <b>{s['n']}</b>\nWin rate  <b>{s['wr']:.1f}%</b>\n"
               f"Net  <b>{cash(s['net'])}</b>  ({s['r']:+.1f}R)\nProfit factor  <b>{('%.2f' % s['pf']) if s['pf'] is not None else '-'}</b>\nMax drawdown  <b>${s['dd']:,.2f}</b>"
               + ("\n\n" + "\n".join(lines) if lines else "") + ("\n\n<b>Last closed</b>\n" + "\n".join(hist) if hist else ""),
               kb([btn("🔄 Refresh", "zcr", "primary"), ZB]))


async def rules(ctx, u, *_):
    await show(ctx, "📘 <b>Zone Confirmation rules</b>\nSame as the Pine script. Short side shown, longs are the mirror.\n\n"
               "1. Price reaches a supply zone. 5M uses 1H zones, 15M uses 4H.\n2. It sweeps a swing high inside the zone and closes back below within 5 candles.\n"
               "3. MSS within 20 candles, with a body of at least 1 ATR.\n4. The move leaves an FVG of at least 0.1 ATR.\n"
               "5. Sell limit at the top of the sweep, if R:R is 1.5 or more.\n\nSL 1.6 ATR  ·  TP at the zone's liquidity target\nOne trade per zone\n\n<b>In a trade</b>\n50% of the way to TP: half is closed, SL moves to entry\n75% of the way: SL moves to 25% of the way\n\n"
               "<b>One timeframe per coin</b>\nWhile a 5M trade is open, a 15M entry on that coin is a signal only, and the other way round.\n\n"
               "A limit never expires by time. It is cancelled only if price reaches TP first, the zone is lost, or price opens beyond the SL.\n\n"
               "<i>Everything is decided on closed candles, so alerts come at the candle close.</i>", kb([ZB]))


async def settings(ctx, u, act=None, val=None):
    await pad(ctx, u, "zcs")
    db.set_user(u["id"], state="")
    c, note = zc.cfg(), ""
    nxt = lambda v, all_: all_[(all_.index(v) + 1) % len(all_)] if v in all_ else all_[0]
    if act == "margin":
        c["margin"] = nxt(c["margin"], [100, 200, 500, 10, 25, 50])
    elif act == "lev":
        c["lev"] = nxt(c["lev"], [2, 3, 5, 10, 1])
    elif act in ("on", "limits", "fills", "chan", "demo"):
        c[act] = not c[act]
        if act == "on":
            note = "" if c["on"] else "Paused: no new limits are added. Limits already waiting and open trades still run."
    elif act == "tf" and val in zc.TF:
        c["tfs"] = [t for t in zc.TF if (t in c["tfs"]) != (t == val)]
    elif act == "top":
        try:
            note = f"{await zc.refresh_coins()} new coins added from today's top 100."
        except bingx.BxError:
            note = "BingX did not answer. Try again in a minute."
    if act:
        with db.tx():
            db.put("zc", c)
            if act == "tf" and val in zc.TF:
                if val not in c["tfs"]:
                    zc.drop_limits("tf=?", val)
                else:
                    zc.done.pop(val, None)
    t = lambda name, k: btn(f"{name}: {'ON' if c[k] else 'OFF'}", f"zcs:{k}", on(c[k]))
    await show(ctx, "⚙️ <b>Zone settings</b>\n\nMargin and leverage apply to new limit orders." + (f"\n\n{note}" if note else ""),
               kb([btn(f"💵 Margin ${c['margin']:g}", "zcs:margin", "primary"), btn(f"🎚 Leverage {c['lev']:g}x", "zcs:lev", "primary")],
                  [btn(f"{x.upper()}: {'ON' if x in c['tfs'] else 'OFF'}", f"zcs:tf:{x}", on(x in c["tfs"])) for x in zc.TF],
                  [t("⏳ Limit alerts", "limits"), t("🔔 Entry and exit", "fills")],
                  [t("📢 Post to channel", "chan"), t("🎯 Scanner", "on")],
                  [t("🧪 BingX demo orders", "demo")],
                  [btn("🪙 Zone coins", "zcc:0", "primary"), btn("➕ Add top 100", "zcs:top", "primary")], [ZB]))


async def coins(ctx, u, page="0"):
    await pad(ctx, u, "zcs")
    db.set_user(u["id"], state="zccoin")
    page, size = int(page), 24
    cs = db.rows("SELECT * FROM zc_coins ORDER BY pos")
    b = [btn(("✅ " if c["status"] == "on" else "🚫 ") + c["symbol"].replace("-USDT", ""), f"zcb:{c['symbol']}:{page}", on(c["status"] == "on"))
         for c in cs[page * size:(page + 1) * size]]
    await show(ctx, f"🪙 <b>Zone coins</b>  ·  {sum(c['status'] == 'on' for c in cs)} active\n\nTap to ban or unban. Send a name such as <code>ETH</code> to add it.\n"
               "Banning a coin also cancels its waiting limits.", kb(*[b[i:i + 3] for i in range(0, len(b), 3)], pages("zcc", page, len(cs) > (page + 1) * size),
                                                                     [btn("⬅️ Zone settings", "zcs")]))


async def ban(ctx, u, sym, page="0"):
    c = db.one("SELECT * FROM zc_coins WHERE symbol=?", sym)
    if c:
        with db.tx():
            db.run("UPDATE zc_coins SET status=? WHERE symbol=?", "banned" if c["status"] == "on" else "on", sym)
            if c["status"] == "on":
                zc.drop_limits("symbol=?", sym)
    await coins(ctx, u, page)


async def add(ctx, u, text):
    try:
        listed = await bingx.contracts()
    except bingx.BxError:
        return await show(ctx, "BingX did not answer. Send the names again in a minute.")
    out = []
    for n in list(dict.fromkeys(re.findall(r"[A-Z0-9]+", re.sub(r"[-/]?USDT\b", "", text.upper()))))[:30]:
        sym = f"{n}-USDT"
        if db.one("SELECT 1 x FROM zc_coins WHERE symbol=?", sym):
            out.append(f"▫️ {n} is already in the list")
        elif int(listed.get(sym, {}).get("status") or 0) != 1:
            out.append(f"❌ {n} is not an active BingX USDT perpetual")
        else:
            db.run("INSERT INTO zc_coins(symbol,pos) VALUES(?,(SELECT COALESCE(MAX(pos),0)+1 FROM zc_coins))", sym)
            out.append(f"✅ {n} added. It joins at the next candle close.")
    await show(ctx, "\n".join(out) or "No coin names found.", kb([btn("⬅️ Zone coins", "zcc:0", "primary")]))


USER = {"zc": menu, "zcl": limits, "zct": trades, "zcr": results, "zci": rules}
OWNER_ONLY = {"zcd": demo, "zcs": settings, "zcc": coins, "zcb": ban}
