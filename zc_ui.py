"""Telegram screens for Zone Confirmation. main.py passes in its own helpers."""
import asyncio
import csv
import datetime as dt
import io
import math
import re
import time

import bingx
import bt
import db
import render
import tg
import zc
import zc_live
from tg import btn, kb

show = pad = is_owner = animate = admin = None
STAGE = ("", "\n💰 Half booked, SL at entry", "\n🔒 Half booked, SL in profit")
# Every page belongs to one room. The button goes back to that room, the first line of the page names it.
ZB, RES, ADM = btn("⬅️ Trades", "zc"), btn("⬅️ Results", "res"), btn("⬅️ Trading", "tr")
MSG = btn("⬅️ Messages", "msgs")


def on(v):
    return "success" if v else "danger"


def cash(x):
    return f"{'-' if x < 0 else '+'}${abs(x):,.2f}"


async def menu(ctx, u, *_):
    """Room 1: Trades."""
    await pad(ctx, u, "zc")
    db.set_user(u["id"], state="")
    n = lambda st: db.one("SELECT COUNT(*) n FROM zc_trades WHERE status=?", st)["n"]
    text = f"🏠 › 📈 <b>Trades</b>\n\n⏳ Waiting limits  <b>{n('limit')}</b>\n📂 Open trades  <b>{n('open')}</b>\n📜 Closed trades  <b>{zc.stats()['n']}</b>"
    own = is_owner(u["id"])
    if own:
        text += f"\n🏦 On BingX  <b>{len(zc_live.active('rest'))}</b> limits, <b>{len(zc_live.active('open'))}</b> open"
    if zc.health["loading"]:
        text += f"\n\n⏳ First load, {zc.health['loading']}"
    await show(ctx, text, kb([btn("⏳ Limit orders", "zcl:0", "primary"), btn("📂 Open trades", "zct:0", "primary")],
                             [btn("📜 History", "zch:0", "primary")] + ([btn("🏦 BingX orders", "zcd", "primary")] if own else []),
                             [btn("📘 Trade rules", "zci", "primary")], [btn("⬅️ Home", "home")]))


async def results_room(ctx, u, *_):
    """Room 2: Results."""
    await pad(ctx, u, "res")
    db.set_user(u["id"], state="")
    s = await summary()
    await show(ctx, f"🏠 › 📊 <b>Results</b>\n\n💼 Balance  <b>${s['balance']:,.2f}</b>  ({s['grow']:+.2f}%)\n📅 Today  <b>{cash(s['today'])}</b>\n"
               f"🏁 Progress  <b>{zc.readiness()['percent']:.0f}%</b>",
               kb([btn("🧮 Stats", "zcr", "primary"), btn("📅 Day by day", "zcy", "primary")],
                  [btn("🏁 Progress", "zcp", "primary")] + ([btn("🔬 Backtest", "zck", "primary")] if is_owner(u["id"]) else []),
                  [btn("🪙 Coin test", "zcx", "primary")] if is_owner(u["id"]) else [], [btn("⬅️ Home", "home")]))


async def trading_room(ctx, u, *_):
    """Admin > Trading: where, how big, which coins."""
    await pad(ctx, u, "tr")
    db.set_user(u["id"], state="")
    c, m = zc.cfg(), zc_live.mode()
    n = db.one("SELECT COUNT(*) n FROM zc_coins WHERE status='on'")["n"]
    await show(ctx, f"👑 Admin › 💹 <b>Trading</b>\n\n🏦 BingX  <b>{m.upper()}</b>\n💵 Trade size  <b>${c['margin']:g} at {c['lev']:g}x</b>\n"
               f"🪙 Coins  <b>{n}</b>, {' + '.join(x.upper() for x in c['tfs']) or 'no timeframe'}, {'RUNNING' if c['on'] else 'PAUSED'}",
               kb([btn("🏦 BingX", "live", "primary")], [btn("💵 Trade size", "size", "primary")], [btn("🪙 Coins", "scan", "primary")], [btn("⬅️ Admin", "adm")]))


async def follow(ctx):
    """Moves the backtest progress bar by itself while the test runs."""
    while bt.state["busy"]:
        await asyncio.sleep(3)
        if bt.state["busy"]:
            await show(ctx, f"🏠 › 📊 Results › 🔬 <b>Test is running</b>\n\n<code>{bar(bt.state['part'], 14)}</code>  {100 * bt.state['part']:.0f}%\n{bt.state['step']}",
                       kb([RES]))


def demo_state():
    m = zc_live.mode()
    if m == "off":
        return "OFF, turn it on in Admin > Trading > BingX"
    return ("REAL MONEY is ON" if m == "real" else "DEMO is ON") if zc_live.ready() else "OFF"


async def demo(ctx, u, *_):
    """What is really on BingX for this strategy: the real account while REAL is on, else demo."""
    await pad(ctx, u, "zc")
    a = "real" if zc_live.mode() == "real" or zc_live.active("open", only="real") else "demo"
    rest, open_ = zc_live.active("rest", only=a), zc_live.active("open", only=a)
    done = db.rows("SELECT * FROM zc_demo WHERE status='closed' AND acct=? ORDER BY closed DESC,id DESC", a)
    px, P, out = await prices({r["symbol"] for r in open_}), render.price, []
    for r in open_[:10]:
        now, d = px[r["symbol"]], 1 if r["side"] == "LONG" else -1
        out.append(f"{'🟢' if d == 1 else '🔴'} <b>{r['symbol'].replace('-USDT', '')} {r['side']}</b>  ·  {r['tf'].upper()}\n"
                   f"Entry <code>{P(r['entry'])}</code>  Now <code>{P(now) if now else '-'}</code>\n"
                   f"TP <code>{P(r['tp'])}</code>  SL <code>{P(zc_live.stop_level(r))}</code>{STAGE[r['stage'] or 0]}")
    net = sum(r["net"] or 0 for r in done)
    text = (f"🏠 › 📈 Trades › 🏦 <b>BingX {a} orders</b>\n\nStatus  <b>{demo_state()}</b>\nLimit orders on BingX  <b>{len(rest)}</b>\nOpen positions  <b>{len(open_)}</b>\n"
            f"Closed  <b>{len(done)}</b>  ·  {sum(map(demo_won, done))} wins  ·  net  <b>{net:+,.2f} {zc_live.unit(a)}</b>")
    if zc_live.health["ok"]:
        text += f"\nLast check {int(time.time() - zc_live.health['ok'])}s ago"
    if zc_live.health["error"]:
        text += f"\nLast problem  <code>{tg_safe(zc_live.health['error'][:120])}</code>"
    refused = db.rows("SELECT symbol,tf,reason FROM zc_demo WHERE final=1 AND status='cancelled' AND acct=? ORDER BY id DESC LIMIT 3", a)
    if refused:
        text += "\n\n<b>Not placed or cancelled</b>\n" + "\n".join(f"{r['symbol'].replace('-USDT', '')} {r['tf'].upper()}: {tg_safe((r['reason'] or '')[:80])}" for r in refused)
    if out:
        text += "\n\n" + "\n\n".join(out)
    await show(ctx, text, kb([btn("🔄 Refresh", "zcd", "primary")], [ZB]))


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
    if u["anim"] and not ctx.get("photo"):
        await animate(ctx, "⏳ <b>Reading live prices</b>", ("▰▱▱▱▱", "▰▰▰▱▱", "▰▰▰▰▰"))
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
    await show(ctx, f"🏠 › 📈 Trades › ⏳ <b>Limit orders</b>  ·  {len(ts)} waiting, nearest first\n\n" + ("\n\n".join(out) or "None waiting right now."),
               kb(pages("zcl", page, len(ts) > (page + 1) * size), [btn("🔄 Refresh", f"zcl:{page}", "primary"), ZB]))


async def trades(ctx, u, page="0"):
    await pad(ctx, u, "zc")
    page, size = int(page), 8
    ts = db.rows("SELECT * FROM zc_trades WHERE status='open' ORDER BY opened DESC,id DESC")
    px = await prices({t["symbol"] for t in ts})
    pnl = lambda t: sum(zc.open_pnl(t, px[t["symbol"]]))
    P, out = render.price, []
    for t in ts[page * size:(page + 1) * size]:
        now = P(px[t["symbol"]]) if px[t["symbol"]] else "-"
        out.append(f"{'🟢' if t['side'] == 'LONG' else '🔴'} <b>{t['symbol'].replace('-USDT', '')} {t['side']}</b>  ·  {t['tf'].upper()}\n"
                   f"Entry <code>{P(t['entry'])}</code>  Now <code>{now}</code>\nTP <code>{P(t['tp'])}</code>  SL <code>{P(t['cur_sl'] or t['sl'])}</code>{STAGE[t['stage'] or 0]}\n<b>{cash(pnl(t))}</b>  ·  margin ${t['margin']:,.0f}")
    text = f"🏠 › 📈 Trades › 📂 <b>Open trades</b>  ·  {len(ts)} open\n\n" + ("\n\n".join(out) or "None open. A trade opens when price touches a limit order.")
    if ts:
        text += f"\n\nProfit or loss on open trades  <b>{cash(sum(map(pnl, ts)))}</b>\nMargin in use  <b>${sum(t['margin'] for t in ts):,.0f}</b>"
    await show(ctx, text, kb(pages("zct", page, len(ts) > (page + 1) * size), [btn("🔄 Refresh", f"zct:{page}", "primary"), ZB]))


ICON = {"TP": "TP", "LOCK": "half + profit SL", "BE": "half + entry", "SL": "SL"}


def day_of(t):
    return dt.datetime.fromtimestamp(t["closed"] / 1000, render.IST).strftime("%Y-%m-%d")


async def summary():
    """All money numbers of the zone strategy: paper account and BingX demo."""
    open_, demo_ = db.rows("SELECT * FROM zc_trades WHERE status='open'"), zc_live.active("open")
    px = await prices({t["symbol"] for t in open_} | {r["symbol"] for r in demo_})
    s = zc.stats()
    parts = [zc.open_pnl(t, px[t["symbol"]]) for t in open_]
    s.update(open=len(open_), margin=sum(t["margin"] for t in open_), half=sum(p[0] for p in parts), running=sum(p[1] for p in parts))
    s["total"] = s["net"] + s["half"] + s["running"]
    s["balance"] = s["start"] + s["total"]
    s["grow"] = 100 * s["total"] / s["start"]
    today = dt.datetime.now(render.IST).strftime("%Y-%m-%d")
    s["today"] = sum(t["net"] for t in s["trades"] if day_of(t) == today)
    for a in zc_live.ACCTS:
        s[a] = account([r for r in demo_ if r["acct"] == a], a, px)
    return s


def account(open_, a, px):
    """Result of the orders on one BingX account."""
    done = db.rows("SELECT * FROM zc_demo WHERE status='closed' AND acct=?", a)
    run = 0
    for r in open_:
        d, now = 1 if r["side"] == "LONG" else -1, px[r["symbol"]]
        if now:
            half = r["stage"] and r["final"] != 2
            left = 0.5 if half else 1
            run += r["qty"] * d * (left * (now - r["entry"]) + (0.5 * (r["tp"] - r["entry"]) * 0.5 if half else 0))
    return dict(open=len(open_), rest=len(zc_live.active("rest", only=a)), n=len(done), wins=sum(demo_won(r) for r in done),
                net=sum(r["net"] or 0 for r in done), run=run, margin=sum(r["margin"] or 0 for r in open_))


def demo_won(r):
    return (bool(r["stage"]) and r["final"] != 2) or (r["net"] or 0) > 0    # final 2: too small to split, nothing was booked


async def results(ctx, u, *_):
    await pad(ctx, u, "res")
    s = await summary()
    k = s["kinds"]
    text = (f"🏠 › 📊 Results › 🧮 <b>Stats</b>\n\n💼 <b>Balance  ${s['balance']:,.2f}</b>\n{'📈' if s['total'] >= 0 else '📉'} <b>{cash(s['total'])}  ({s['grow']:+.2f}%)</b> from ${s['start']:,.2f}\n\nToday  {cash(s['today'])}\nClosed trades  {cash(s['net'])}\n"
            f"Half already booked  {cash(s['half'])}\nRunning now  {cash(s['running'])}\n\n"
            f"Margin in use  <b>${s['margin']:,.0f}</b>  ({s['open']} open)\n\n"
            f"Wins  <b>{s['wins']}</b>  ·  losses  <b>{s['losses']}</b>  ·  win rate  <b>{s['wr']:.0f}%</b>\n"
            f"TP {k['TP']}  ·  half + profit SL {k['LOCK']}  ·  half + entry {k['BE']}  ·  SL {k['SL']}\n")
    for tf in zc.TF:
        x = zc.stats(tf)
        if x["n"]:
            text += f"{tf.upper()}: {x['n']} trades, {x['wr']:.0f}% wins, {cash(x['net'])}\n"
    n2, net2 = zc.second_result()
    if n2:
        text += f"\nSecond timeframe on the same coin, <b>not in the balance</b>: {n2} trades, {cash(net2)}\n"
    if is_owner(u["id"]):
        for a, title in (("real", "💵 <b>BingX REAL</b>"), ("demo", "🧪 <b>BingX demo</b>")):
            m, coin = s[a], zc_live.unit(a)
            if a == "demo" or m["n"] or m["open"] or zc_live.mode() == "real":
                text += (f"\n{title}\nClosed  {m['net']:+,.2f} {coin}  ({m['n']} trades, {m['wins']} wins)\n"
                         f"Open now  {m['run']:+,.2f} {coin}  ({m['open']} trades, margin {m['margin']:,.2f})\n")
    markup = kb([btn("🔄 Refresh", "zcr", "primary")],
                [RES])
    if not u["images"]:
        return await show(ctx, text, markup)
    await picture(ctx, u, render.zone_anim if u["anim"] else render.zone_card, s, text, markup)


async def picture(ctx, u, draw, data, text, markup):
    """Send a card, still or animated. A refresh replaces the picture in the same message."""
    if not ctx.get("photo"):
        await animate(ctx, "✨ <b>Drawing</b>")
    pic = await asyncio.to_thread(draw, data)
    kind = "animation" if pic[:3] == b"GIF" else "photo"
    name = "card.gif" if kind == "animation" else "card.png"
    if ctx.get("photo"):
        return await tg.call("editMessageMedia", files={"pic": (name, pic)}, chat_id=ctx["chat"], message_id=ctx["photo"],
                             media={"type": kind, "media": "attach://pic", "caption": text, "parse_mode": "HTML"}, reply_markup=markup)
    await tg.media(ctx["chat"], kind, pic, name, text, markup)
    if ctx.get("mid"):                                                     # the loading message is no longer needed
        try:
            await tg.call("deleteMessage", chat_id=ctx["chat"], message_id=ctx["mid"])
        except tg.TgError:
            pass


def bar(part, size=10):
    n = round(max(0, min(1, part)) * size)
    return "▰" * n + "▱" * (size - n)


async def ready(ctx, u, *_):
    """Progress bar: how far this strategy is from being called ideal."""
    await pad(ctx, u, "res")
    r = zc.readiness()
    text = f"🏠 › 📊 Results › 🏁 <b>Progress</b>\n\n<b>{r['percent']:.0f}%</b>\n<code>{bar(r['percent'] / 100, 14)}</code>\n<b>{r['level']}</b>\n\n"
    for name, now, goal, score in r["rows"]:
        text += f"{'✅' if score >= 1 else '⏳'} {name}: <b>{now}</b> ({goal})\n<code>{bar(score)}</code>\n"
    text += ("\n<i>Counts only paper trades made with the 50% / 75% rules. It reaches 100% when every goal is met. "
             "Even then, future profit is not guaranteed.</i>")
    markup = kb([btn("🔄 Refresh", "zcp", "primary")],
                [RES])
    if not u["images"]:
        return await show(ctx, text, markup)
    await picture(ctx, u, render.ready_anim if u["anim"] else render.ready_card, r, text, markup)


async def daily(ctx, u, *_):
    """How the paper balance grew or fell on each day."""
    await pad(ctx, u, "res")
    s, days = zc.stats(), {}
    for t in s["trades"]:
        d = days.setdefault(day_of(t), [0, 0, 0])
        d[0] += t["net"]
        d[1 if zc.won(t) else 2] += 1
    bal, out = s["start"], []
    for day in sorted(days):
        net, w, l = days[day]
        bal += net
        out.append(f"{'📈' if net >= 0 else '📉'} <b>{dt.date.fromisoformat(day).strftime('%d %b')}</b>  ·  <b>{cash(net)}</b>\n"
                   f"{w} wins, {l} losses  ·  balance ${bal:,.2f}")
    await show(ctx, f"🏠 › 📊 Results › 📅 <b>Day by day</b>  ·  closed paper trades\nStart  ${s['start']:,.2f}\n\n" + ("\n\n".join(out[::-1][:21]) or "No closed trades yet."),
               kb([RES]))


async def backtest(ctx, u, act=None):
    """Replay the current rules on recent BingX history."""
    await pad(ctx, u, "res")
    if act == "go" and not bt.state["busy"]:
        asyncio.create_task(bt.run_and_report())
        asyncio.create_task(follow(dict(ctx)))
        await animate(ctx, "🔬 <b>Starting the backtest</b>")
    old = db.get("bt")
    if bt.state["busy"]:
        text = f"🏠 › 📊 Results › 🔬 <b>Backtest is running</b>\n\n<code>{bar(bt.state['part'], 14)}</code>\n{bt.state['step']}\n\nIt takes a few minutes. The result is sent here when it is ready."
    else:
        text = old["text"] if old else ("🔬 <b>Backtest</b>\n\nReplays today's rules on recent BingX candles for all zone coins, with your margin and leverage: "
                                        "about 14 days on 5M and 31 days on 15M.")
        if bt.state["error"]:
            text += f"\n\n⚠️ Last try failed: {tg_safe(bt.state['error'])}"
    await show(ctx, text, kb([btn("🔄 Refresh", "zck", "primary")] if bt.state["busy"] else [btn("▶️ Run a new test", "zck:go", "success")], [RES]))


async def coin_test(ctx, u, act=None, page="0"):
    """15M result of every BingX coin on its own."""
    await pad(ctx, u, "res")
    x = db.get("bt_coins")
    if act in ("go", "rest") and not bt.state["busy"]:
        asyncio.create_task(bt.coins_and_report(add=act == "rest" and bool(x)))
        asyncio.create_task(follow(dict(ctx)))
        await animate(ctx, "🪙 <b>Starting the coin test</b>")
    if act == "csv" and x:
        return await tg.media(ctx["chat"], "document", bt.coin_csv(x), "coin_test_15m.csv", "All coins, best first")
    head = "🏠 › 📊 Results › "
    if bt.state["busy"]:
        return await show(ctx, f"{head}🪙 <b>Coin test</b>\n\nA test is running\n<code>{bar(bt.state['part'], 14)}</code>  {100 * bt.state['part']:.0f}%\n{bt.state['step']}\n\n"
                          "The list is sent here when it is ready.", kb([btn("🔄 Refresh", "zcx", "primary")], [RES]))
    err = f"\n\n⚠️ Last try failed: {tg_safe(bt.state['error'])}" if bt.state["error"] else ""
    if not x:
        return await show(ctx, f"{head}🪙 <b>Coin test</b>\n\nRuns your rules on 15M for every BingX coin, with ${bt.COIN_MONEY} margin each, and lists PnL, wins, losses and win rate.{err}",
                          kb([btn("▶️ Run the test", "zcx:go", "success")], [RES]))
    if act in ("best", "worst", "name"):
        page, size = int(page), 25
        rows = sorted(x["rows"], key=(lambda r: r["s"]) if act == "name" else (lambda r: (not r["n"], -r["net"] if act == "best" else r["net"])))
        text = f"{head}🪙 <b>All coins</b>  ·  {len(rows)}  ·  page {page + 1} of {-(-len(rows) // size)}\n\n" + "\n".join(map(bt.coin_line, rows[page * size:(page + 1) * size]))
        return await show(ctx, text, kb(pages(f"zcx:{act}", page, len(rows) > (page + 1) * size),
                                        [btn(f"{'✅ ' if act == k else ''}{n}", f"zcx:{k}:0", "primary") for k, n in (("best", "Best"), ("worst", "Worst"), ("name", "A to Z"))],
                                        [btn("⬇️ Download CSV", "zcx:csv", "success"), btn("⬅️ Coin test", "zcx")]))
    if x.get("missing"):
        err = "\n\n<b>Not loaded</b>\n" + "\n".join(f"{a}: {tg_safe(b)}" for a, b in x["missing"][:8]) + ("\n..." if len(x["missing"]) > 8 else "") + err
    await show(ctx, bt.coin_summary(x) + err, kb([btn(f"🔄 Load the missing {x['bad']}", "zcx:rest", "success")] if x["bad"] else [], [btn("📋 All coins", "zcx:best:0", "primary"), btn("⬇️ Download CSV", "zcx:csv", "success")],
                                                 [btn("▶️ Run again", "zcx:go")], [RES]))


async def wallet(ctx, u, x=None):
    """Starting balance of the paper account, and a fresh start."""
    c, note = zc.cfg(), ""
    if x == "reset":
        return await show(ctx, "Start the paper results again from zero?\n\nBalance goes back to the starting amount and the win count restarts. "
                          "Waiting limits and open trades stay. Old trades stay in the CSV.",
                          kb([btn("♻️ Start again", "zcw:reset!", "danger"), btn("✖️ Cancel", "zcw")]))
    if x == "reset!":
        db.put("zc", {**c, "since": db.now_ms()})
        note = "\n\n✅ Results start again from now."
    elif x is not None:
        x = re.sub(r"[$,\s]", "", str(x))
        if not re.fullmatch(r"\d+(\.\d+)?", x) or not 1 <= float(x) <= 10_000_000:
            return await show(ctx, "Send an amount from 1 to 10,000,000.")
        db.put("zc", {**c, "start": float(x)})
        note = "\n\n✅ Saved."
    await pad(ctx, u, "tr")
    db.set_user(u["id"], state="zcstart")
    c = zc.cfg()
    b = lambda v: btn(f"${v:,}", f"zcw:{v}", "success" if v == c["start"] else "primary")
    await show(ctx, f"👑 Admin › 💹 Trading › 💵 Trade size › 💼 <b>Paper balance</b>\n\nStarting balance  <b>${c['start']:,.2f}</b>\n\nType any amount, or choose one. Growth in % is measured from it. "
               f"It does not limit how many trades open.{note}", kb([b(v) for v in (50, 100, 500)], [b(v) for v in (1000, 5000, 10000)],
                                                                [btn("♻️ Reset results", "zcw:reset", "danger")], [btn("⬅️ Trade size", "size")]))


async def export(ctx, u, *_):
    cols = ["id", "symbol", "tf", "side", "status", "entry", "sl", "tp", "exit", "reason", "rr", "margin", "lev", "fees", "net", "r", "placed", "opened", "closed"]
    f = io.StringIO()
    w = csv.writer(f)
    w.writerow(cols)
    for t in db.rows("SELECT * FROM zc_trades ORDER BY id"):
        for k in ("placed", "opened", "closed"):
            t[k] = render.when(t[k]) if t[k] else ""
        w.writerow([t[c] for c in cols])
    await tg.media(ctx["chat"], "document", f.getvalue().encode(), "zone_trades.csv")


async def history(ctx, u, page="0"):
    await pad(ctx, u, "zc")
    page, size = int(page), 10
    ts = db.rows("SELECT * FROM zc_trades WHERE status='closed' ORDER BY closed DESC,id DESC LIMIT ? OFFSET ?", size + 1, page * size)
    out = [f"{'✅' if zc.won(t) else '❌'} <b>{t['symbol'].replace('-USDT', '')} {t['side']}</b>  ·  {t['tf'].upper()}  ·  {ICON.get(t['reason'], '')}\n"
           f"<b>{cash(t['net'])}</b>  ({t['r']:+.2f}R)  ·  margin ${t['margin']:,.0f}\n<i>{render.when(t['closed'])}</i>" for t in ts[:size]]
    await show(ctx, "🏠 › 📈 Trades › 📜 <b>History</b>\n\n" + ("\n\n".join(out) or "No closed trades yet."),
               kb(pages("zch", page, len(ts) > size), [btn("⬇️ Download CSV", "zce", "success")], [ZB]))


async def rules(ctx, u, *_):
    await show(ctx, "🏠 › 📈 Trades › 📘 <b>Trade rules</b>\nSame as the Pine script. Short side shown, longs are the mirror.\n\n"
               "1. Price reaches a supply zone. 5M uses 1H zones, 15M uses 4H.\n2. It sweeps a swing high inside the zone and closes back below within 5 candles.\n"
               "3. MSS within 20 candles, with a body of at least 1 ATR.\n4. The move leaves an FVG of at least 0.1 ATR.\n"
               "5. Sell limit at the top of the sweep, if R:R is 1.5 or more.\n\nSL 1.6 ATR  ·  TP at the zone's liquidity target\nOne trade per zone\n\n<b>In a trade</b>\n50% of the way to TP: half is closed, SL moves to entry. From here the trade counts as a win.\n75% of the way: SL moves to 25% of the way\n\n"
               "<b>One timeframe per coin</b>\nWhile a 5M trade is open, a 15M entry on that coin is a signal only, and the other way round.\n\n"
               "A limit never expires by time. It is cancelled only if price reaches TP first, the zone is lost, or price opens beyond the SL.\n\n"
               "<i>Everything is decided on closed candles, so alerts come at the candle close.</i>", kb([ZB]))


async def settings(ctx, u, act=None, val=None):
    """Handles the switches of the admin groups, then shows the group again."""
    c, note = zc.cfg(), ""
    if act in ("on", "limits", "fills", "winners"):
        c[act] = not c[act]
        if act == "winners":
            note = (f"After each coin test only coins above +${zc.WIN_MIN} are traded." if c["winners"]
                    else "The list stays as it is now. Coin tests no longer change it.")
        if act == "on":
            note = "" if c["on"] else "Paused: no new limits are added. Limits already waiting and open trades still run."
    elif act == "tf" and val in zc.TF:
        c["tfs"] = [t for t in zc.TF if (t in c["tfs"]) != (t == val)]
    elif act == "top":
        try:
            note = f"{await zc.refresh_coins()} new coins added from today's top 100."
        except bingx.BxError:
            note = "BingX did not answer. Try again in a minute."
    else:
        return await admin(ctx, u)
    with db.tx():
        db.put("zc", c)
        if act == "tf" and val in zc.TF:
            if val not in c["tfs"]:
                zc.drop_limits("tf=?", val)
            else:
                zc.done.pop(val, None)
    await (alerts if act in ("limits", "fills") else scan)(ctx, u, note=note)


def light(v, name, word=None):
    """One dashboard line: a light, the state, then the name."""
    return f"{'🟢' if v else '⚪'} <code>{word or ('ON' if v else 'OFF'):<8}</code>{name}\n"


def switch(name, k):
    v = zc.cfg()[k]
    return btn(f"{name}: {'ON' if v else 'OFF'}", f"zcs:{k}", on(v))


async def size(ctx, u, note=""):
    """Trade size: margin, leverage and the paper balance."""
    await pad(ctx, u, "tr")
    db.set_user(u["id"], state="")
    c = zc.cfg()
    await show(ctx, f"👑 Admin › 💹 Trading › 💵 <b>Trade size</b>\n\n${c['margin']:g} margin × {c['lev']:g}x  =  <b>${c['margin'] * c['lev']:,.2f} trade</b>" + (f"\n\n{note}" if note else ""),
               kb([btn(f"💵 Margin: ${c['margin']:g}", "zcm", "primary")], [btn(f"🎚 Leverage: {c['lev']:g}x", "zcv", "primary")],
                  [btn(f"💼 Paper balance: ${c['start']:,.0f}", "zcw", "primary")], [ADM]))


async def scan(ctx, u, note=""):
    """What the bot watches: scanner, timeframes and coins."""
    await pad(ctx, u, "tr")
    db.set_user(u["id"], state="")
    c = zc.cfg()
    n = lambda st: db.one("SELECT COUNT(*) n FROM zc_coins WHERE status=?", st)["n"]
    text = "👑 Admin › 💹 Trading › 🪙 <b>Coins</b>\n\n" + light(c["on"], "Scanner", "RUNNING" if c["on"] else "PAUSED") + "".join(light(x in c["tfs"], x.upper()) for x in zc.TF)
    text += light(c["winners"], f"Only coins above +${zc.WIN_MIN} in the coin test")
    await show(ctx, text + f"\n<b>{n('on')}</b> coins active, <b>{n('banned')}</b> banned" + (f"\n\n{note}" if note else ""),
               kb([switch("🎯 Scanner", "on")], [btn(f"{x.upper()}: {'ON' if x in c['tfs'] else 'OFF'}", f"zcs:tf:{x}", on(x in c["tfs"])) for x in zc.TF],
                  [switch("🏆 Winners only", "winners")],
                  [btn("📋 Coin list", "zcc:0", "primary")] + ([] if c["winners"] else [btn("➕ Add top 100", "zcs:top", "primary")]), [ADM]))


async def alerts(ctx, u, note=""):
    """Which messages the owner gets in this chat."""
    await pad(ctx, u, "msgs")
    db.set_user(u["id"], state="")
    c = zc.cfg()
    await show(ctx, "👑 Admin › 💬 Messages › 🔔 <b>My alerts</b>\n\n" + light(c["limits"], "New limits") + light(c["fills"], "Trades: entry, 50%, 75%, result"),
               kb([switch("⏳ Limit alerts", "limits")], [switch("🎯 Trade alerts", "fills")], [MSG]))


async def margin(ctx, u, x=None):
    if x is not None:
        return await set_size(ctx, u, "margin", x)
    await pad(ctx, u, "tr")
    db.set_user(u["id"], state="zcmargin")
    c = zc.cfg()
    b = lambda v: btn(f"${v}", f"zcm:{v}", "success" if v == c["margin"] else "primary")
    await show(ctx, f"👑 Admin › 💹 Trading › 💵 Trade size › 💵 <b>Margin per trade</b>  ·  now ${c['margin']:g}\n\nType any amount, for example <code>2</code>. This is the money locked per trade, "
               f"not the trade size.\n\n$2 margin at {c['lev']:g}x = ${2 * c['lev']:g} trade.",
               kb([b(v) for v in (2, 5, 10, 25)], [b(v) for v in (50, 100, 200, 500)], [btn("⬅️ Trade size", "size")]))


async def leverage(ctx, u, x=None):
    if x is not None:
        return await set_size(ctx, u, "lev", x)
    await pad(ctx, u, "tr")
    db.set_user(u["id"], state="zclev")
    c = zc.cfg()
    b = lambda v: btn(f"{v}x", f"zcv:{v}", "success" if v == c["lev"] else "primary")
    await show(ctx, f"👑 Admin › 💹 Trading › 💵 Trade size › 🎚 <b>Leverage</b>  ·  now {c['lev']:g}x\n\nType any number from 1 to 125, for example <code>3</code> or <code>2.5</code>. Trade size is margin times leverage, "
               "so more leverage also means more profit and more loss.", kb([b(v) for v in (1, 2, 3, 5)], [b(v) for v in (10, 20, 50)], [btn("⬅️ Trade size", "size")]))


async def set_size(ctx, u, key, x):
    """Typed or tapped margin / leverage. Also applies to limits that are still waiting. Open trades keep their size."""
    x = re.sub(r"[$,x\s]", "", str(x).lower())
    low, high = (0.5, 1_000_000) if key == "margin" else (1, 125)
    if not re.fullmatch(r"\d+(\.\d+)?", x) or not low <= float(x) <= high:
        return await show(ctx, "Send an amount from 0.5 to 1,000,000." if key == "margin" else "Send a number from 1 to 125. Decimals such as 2.5 are fine.")
    v = round(float(x), 2)
    v = int(v) if v == int(v) else v
    with db.tx():
        c = {**zc.cfg(), key: v}
        db.put("zc", c)
        db.run("UPDATE zc_trades SET margin=?, lev=? WHERE status='limit'", c["margin"], c["lev"])
    value = c["margin"] * c["lev"]
    note = f"✅ Saved. Every new trade and every waiting limit now uses ${c['margin']:g} margin at {c['lev']:g}x. Trades already open keep their size."
    if value < 20:
        note += " At this size, BingX may refuse coins with a bigger minimum, and very small trades cannot be split in half."
    if c["lev"] != int(c["lev"]):
        note += (f" BingX itself only takes whole leverage, so there it is set to {math.ceil(c['lev'])}x while the trade size stays "
                 f"${value:g}. BingX then locks a little less margin.")
    if c["lev"] > 25:
        note += " At this leverage, some BingX trades are skipped because the SL is beyond liquidation. Paper does not simulate liquidation."
    await size(ctx, u, note=note)


async def coins(ctx, u, page="0"):
    await pad(ctx, u, "tr")
    db.set_user(u["id"], state="zccoin")
    page, size = int(page), 24
    cs = db.rows("SELECT * FROM zc_coins WHERE status<>'off' ORDER BY pos")
    b = [btn(("✅ " if c["status"] == "on" else "🚫 ") + c["symbol"].replace("-USDT", ""), f"zcb:{c['symbol']}:{page}", on(c["status"] == "on"))
         for c in cs[page * size:(page + 1) * size]]
    await show(ctx, f"👑 Admin › 💹 Trading › 🪙 Coins › 📋 <b>Coin list</b>  ·  {sum(c['status'] == 'on' for c in cs)} active\n\nTap to ban or unban. Send a name such as <code>ETH</code> to add it.\n"
               "Banning a coin also cancels its waiting limits.", kb(*[b[i:i + 3] for i in range(0, len(b), 3)], pages("zcc", page, len(cs) > (page + 1) * size),
                                                                     [btn("⬅️ Coins", "scan")]))


async def ban(ctx, u, sym, page="0"):
    c = db.one("SELECT * FROM zc_coins WHERE symbol=?", sym)
    if c:
        with db.tx():
            db.run("UPDATE zc_coins SET status=? WHERE symbol=?", "banned" if c["status"] == "on" else "on", sym)
            if c["status"] == "on":
                zc.drop_limits("symbol=?", sym)
            else:
                zc.fresh(sym)
    await coins(ctx, u, page)


async def add(ctx, u, text):
    try:
        listed = await bingx.contracts()
    except bingx.BxError:
        return await show(ctx, "BingX did not answer. Send the names again in a minute.")
    out = []
    for n in list(dict.fromkeys(re.findall(r"[A-Z0-9]+", re.sub(r"[-/]?USDT\b", "", text.upper()))))[:30]:
        sym = f"{n}-USDT"
        if db.one("SELECT 1 x FROM zc_coins WHERE symbol=? AND status<>'off'", sym):
            out.append(f"▫️ {n} is already in the list")
        elif int(listed.get(sym, {}).get("status") or 0) != 1:
            out.append(f"❌ {n} is not an active BingX USDT perpetual")
        else:
            zc.fresh(sym)
            db.run("INSERT INTO zc_coins(symbol,pos) VALUES(?,(SELECT COALESCE(MAX(pos),0)+1 FROM zc_coins)) "
                   "ON CONFLICT(symbol) DO UPDATE SET status='on'", sym)
            out.append(f"✅ {n} added. It joins at the next candle close.")
    await show(ctx, "\n".join(out) or "No coin names found.", kb([btn("⬅️ Zone coins", "zcc:0", "primary")]))


USER = {"res": results_room, "zc": menu, "zcl": limits, "zct": trades, "zcr": results, "zch": history, "zcy": daily, "zcp": ready, "zce": export, "zci": rules}
OWNER_ONLY = {"tr": trading_room, "zck": backtest, "zcx": coin_test, "zcw": wallet, "zcm": margin, "zcv": leverage, "zcd": demo, "zcs": settings, "size": size, "scan": scan, "alerts": alerts, "zcc": coins, "zcb": ban}
