"""Backtest: replays the live rules on recent BingX candles, with and without the 50% / 75% trade management.
Uses its own engines, so running it never touches the live scanner or the paper account."""
import asyncio
import csv
import io
import logging

import bingx
import db
import render
import tg
import zc
import zc_engine as Z

log = logging.getLogger("bt")
state = {"busy": False, "step": "", "error": "", "part": 0}


def trades_of(sym, tf, events, price):
    """Pair every entry with its exit. A trade still open at the end is valued at the last price."""
    ms, out, live = zc.TF[tf][0], [], {}
    for ev, x in events:
        k = x["side"]
        if ev in (Z.FILL, Z.FILL_SL):
            live[k] = dict(symbol=sym, tf=tf, side=k, start=x["t"], end=None, entry=x["entry"], sl=x["sl"], tp=x["tp"], rr=x["rr"], stage=0)
        elif ev in (Z.PART, Z.LOCK) and k in live:
            live[k]["stage"] = 1 if ev == Z.PART else 2
        if ev in (Z.TP, Z.SL, Z.FILL_SL) and k in live:
            out.append(dict(live.pop(k), end=x["t"] + ms, r=x["r"], stage=x["stage"]))
    for t in live.values():
        move = (price - t["entry"]) / (t["entry"] - t["sl"])               # in R, same sign rule for longs and shorts
        t["r"] = move if not t["stage"] else 0.5 * Z.PART_AT * t["rr"] + 0.5 * move
        out.append(t)
    return out


def one_timeframe(trades, ms_of):
    """The live safety rule: while a coin is traded on one timeframe, entries on the other are signals only."""
    kept = []
    for t in sorted(trades, key=lambda t: (t["start"] + ms_of[t["tf"]], ms_of[t["tf"]])):
        if not any(k["symbol"] == t["symbol"] and k["tf"] != t["tf"] and k["start"] < t["start"] + ms_of[t["tf"]]
                   and (k["end"] is None or k["end"] > t["start"]) for k in kept):
            kept.append(t)
    return kept


def measure(trades, margin, lev, start):
    value = margin * lev
    for t in trades:
        t["net"] = value * abs(t["entry"] - t["sl"]) / t["entry"] * t["r"] - 2 * Z.FEE / 100 * value
    done = sorted((t for t in trades if t["end"]), key=lambda t: t["end"])
    run = [t for t in trades if not t["end"]]
    net = peak = dd = 0
    streak = worst = 0
    for t in done:
        net += t["net"]
        peak = max(peak, net)
        dd = max(dd, peak - net)
        streak = 0 if t["net"] > 0 or t["stage"] else streak + 1
        worst = max(worst, streak)
    gain, loss = sum(t["net"] for t in done if t["net"] > 0), -sum(t["net"] for t in done if t["net"] <= 0)
    marks = sorted([(t["start"], 1) for t in trades] + [(t["end"], -1) for t in done], key=lambda m: (m[0], m[1]))
    now = most = 0
    for _, d in marks:
        now += d
        most = max(most, now)
    n, wins = len(done), sum(1 for t in done if t["net"] > 0 or t["stage"])
    half = [0, 0]
    if done:
        middle = (done[0]["end"] + done[-1]["end"]) / 2
        for t in done:
            half[t["end"] > middle] += t["net"]
    return dict(n=n, wins=wins, wr=100 * wins / n if n else 0, net=net, pf=gain / loss if loss else None, dd=dd, dd_pct=100 * dd / start,
                avg=net / n if n else 0, streak=worst, open=len(run), running=sum(t["net"] for t in run), most=most, half=half)


async def run():
    """Returns {True: result with trade management, False: without it}."""
    c = zc.cfg()
    coins = [r["symbol"] for r in db.rows("SELECT symbol FROM zc_coins WHERE status='on' ORDER BY pos")]
    tfs = c["tfs"] or ["5m", "15m"]
    all_, gate, done, bad = {True: [], False: []}, asyncio.Semaphore(4), 0, 0
    first = {}

    async def one(sym, tf):
        nonlocal done, bad
        ms, hi, hms, count = zc.TF[tf]
        async with gate:
            try:
                now = db.now_ms()
                bars = [x for x in await zc.history(sym, tf, ms, 0, count) if x["t"] + ms <= now]
                hbars = [x for x in await zc.history(sym, hi, hms, 0, 1000) if x["t"] + hms <= now]
                if len(bars) > 100:
                    first[tf] = min(first.get(tf, bars[0]["t"]), bars[0]["t"])
                    for manage in (True, False):
                        ev = await asyncio.to_thread(Z.Engine(ms, hms, manage=manage).feed, bars, hbars)
                        all_[manage] += trades_of(sym, tf, ev, bars[-1]["c"])
            except bingx.BxError as e:
                bad += 1
                log.warning("%s %s: %s", sym, tf, e)
            done += 1
            state.update(step=f"{done} of {len(coins) * len(tfs)} charts checked", part=done / (len(coins) * len(tfs)))
    await asyncio.gather(*(one(s, tf) for tf in tfs for s in coins))
    ms_of = {tf: v[0] for tf, v in zc.TF.items()}
    out = {}
    for manage in (True, False):
        kept = one_timeframe(all_[manage], ms_of)
        out[manage] = measure(kept, c["margin"], c["lev"], c["start"])
        out[manage]["tf"] = {tf: measure([t for t in kept if t["tf"] == tf], c["margin"], c["lev"], c["start"]) for tf in tfs}
    out["first"], out["end"] = {tf: first[tf] for tf in tfs if tf in first}, db.now_ms()
    out["coins"], out["bad"], out["cfg"] = len(coins), bad, c
    return out


def report(x):
    a, b, c = x[True], x[False], x["cfg"]
    cash = lambda v: f"{'-' if v < 0 else '+'}${abs(v):,.2f}"
    pf = lambda r: f"{r['pf']:.2f}" if r["pf"] is not None else "-"
    ok = lambda v: "✅" if v else "❌"
    s = (f"🔬 <b>Backtest</b>  ·  {render.when(db.now_ms())}\n{x['coins']} coins"
         + "".join(f"\n{tf.upper()}: {render.when(t)} to {render.when(x['end'])} ({(x['end'] - t) / 86_400_000:.0f} days)" for tf, t in x["first"].items())
         + f"\n${c['margin']:g} margin at {c['lev']:g}x, after 0.05% cost per side\n\n"
         f"<b>Your rules now</b> (half at 50%, SL moves)\nClosed trades  <b>{a['n']}</b>\nWin rate  <b>{a['wr']:.0f}%</b>\n"
         f"Net  <b>{cash(a['net'])}</b>\nStill open  {a['open']} trades, {cash(a['running'])}\nProfit factor  <b>{pf(a)}</b>\n"
         f"Average trade  <b>{cash(a['avg'])}</b>\nMax drawdown  <b>${a['dd']:,.2f}</b>  ({a['dd_pct']:.0f}% of ${c['start']:,.0f})\n"
         f"Longest losing run  {a['streak']} trades\nMost open at once  {a['most']}  (margin ${a['most'] * c['margin']:,.0f})\n"
         f"First half  {cash(a['half'][0])}  ·  second half  {cash(a['half'][1])}\n")
    for tf, r in a["tf"].items():
        s += f"{tf.upper()}: {r['n']} trades, {r['wr']:.0f}% wins, PF {pf(r)}, {cash(r['net'])}\n"
    s += (f"\n<b>Old rules</b> (no half, SL fixed)\n{b['n']} trades, {b['wr']:.0f}% wins, PF {pf(b)}, net {cash(b['net'])}, "
          f"open {cash(b['running'])}, drawdown ${b['dd']:,.2f}\n\n<b>Ready for real money?</b>\n"
          f"{ok(a['n'] >= 200)} 200 or more trades\n{ok((a['pf'] or 0) >= 1.3)} Profit factor 1.3 or more\n{ok(a['avg'] > 0)} Average trade in profit\n"
          f"{ok(a['dd_pct'] <= 20)} Drawdown under 20% of balance\n{ok(min(a['half']) > 0)} Both halves in profit\n\n"
          "<i>Past candles only. Slippage and funding are not included, so real results are usually a little worse.</i>")
    if x["bad"]:
        s += f"\n<i>{x['bad']} charts could not be loaded.</i>"
    return s


async def run_and_report():
    if state["busy"]:
        return
    state.update(busy=True, step="Starting", error="", part=0)
    try:
        text = report(await run())
        db.put("bt", {"t": db.now_ms(), "text": text})
        db.queue({"k": "text", "chat": db.get("owner"), "text": text}, 1)
    except Exception as e:
        log.exception("backtest failed")
        state["error"] = type(e).__name__
    finally:
        state["busy"] = False


# ---------------------------------------------------------------- every coin on its own

COIN_MONEY = 100                                                           # margin of every trade in the coin test, in $


async def coins_run(old=None):
    """15M, every crypto perpetual on BingX. Each coin has its own $100: that is the margin of each of its trades.
    old: an earlier result. Then only the coins missing in it are loaded and added."""
    tf, lev = "15m", old["lev"] if old else zc.cfg()["lev"]
    ms, hi, hms, count = zc.TF[tf]
    syms = zc.top_symbols(await bingx.contracts(), await bingx.volumes(), 10 ** 6)
    rows = list(old["rows"]) if old else []
    have = {r["s"] + "-USDT" for r in rows}
    syms = [s for s in syms if s not in have]
    short, failed, why, first, done = 0, list(syms), {}, old["first"] if old else None, 0

    async def one(sym, gate):
        nonlocal first, short, done
        async with gate:
            try:
                now = db.now_ms()
                bars = [x for x in await zc.history(sym, tf, ms, 0, count) if x["t"] + ms <= now]
                hbars = [x for x in await zc.history(sym, hi, hms, 0, 1000) if x["t"] + hms <= now]
            except bingx.BxError as e:
                log.warning("coin test %s: %s", sym, e)
                why[sym] = str(e)[:80]
                return
            failed.remove(sym)
            done += 1
            state.update(step=f"{done} of {len(syms)} coins checked", part=done / len(syms))
            if len(bars) < 100:
                short += 1
                return
            first = min(first or bars[0]["t"], bars[0]["t"])
            ev = await asyncio.to_thread(Z.Engine(ms, hms, manage=True).feed, bars, hbars)
            m = measure(trades_of(sym, tf, ev, bars[-1]["c"]), COIN_MONEY, lev, COIN_MONEY)
            days = (bars[-1]["t"] + ms - bars[0]["t"]) / 86_400_000
            rows.append(dict(s=sym.replace("-USDT", ""), n=m["n"], w=m["wins"], l=m["n"] - m["wins"], wr=m["wr"], net=m["net"],
                             open=m["open"], run=m["running"], dd=m["dd"], days=days))
    for wait in (0, 15, 30, 60, 90, 120):                                  # BingX limits requests: wait longer and go slower each time
        if not failed:
            break
        if wait:
            state["step"] = f"{done} of {len(syms)} coins checked, {len(failed)} left. Waiting {wait}s, then trying them again"
            await asyncio.sleep(wait)
        gate, before = asyncio.Semaphore(1 if wait else 3), len(failed)
        await asyncio.gather(*(one(s, gate) for s in list(failed)))
        if wait >= 60 and len(failed) == before:
            break                                                          # two slow tries changed nothing: BingX has no candles for them
    if not rows:
        raise RuntimeError("no candles")
    return dict(t=db.now_ms(), first=first, lev=lev, rows=rows, short=short, bad=len(failed),
                missing=[[s.replace("-USDT", ""), why.get(s, "")] for s in failed])


def coin_line(r):
    cash = f"{'-' if r['net'] < 0 else '+'}${abs(r['net']):,.2f}"
    return f"{'🟢' if r['net'] > 0 else '🔴' if r['n'] else '⚪'} <b>{r['s']}</b>  <b>{cash}</b>  ·  {r['w']}W {r['l']}L  ·  {r['wr']:.0f}%"


def coin_summary(x):
    rows = x["rows"]
    traded = [r for r in rows if r["n"]]
    n, w, net = sum(r["n"] for r in rows), sum(r["w"] for r in rows), sum(r["net"] for r in rows)
    run = sum(r["run"] for r in rows)
    cash = lambda v: f"{'-' if v < 0 else '+'}${abs(v):,.2f}"
    best = sorted(traded, key=lambda r: -r["net"])
    return (f"🪙 <b>Coin test</b>  ·  15M\n{render.when(x['first'])} to {render.when(x['t'])} ({(x['t'] - x['first']) / 86_400_000:.0f} days)\n"
            f"${COIN_MONEY} margin per trade at {x['lev']:g}x, after fees\n\n"
            f"Coins tested  <b>{len(rows)}</b>\nIn profit  <b>{sum(r['net'] > 0 for r in traded)}</b>  ·  in loss  <b>{sum(r['net'] <= 0 for r in traded)}</b>"
            f"  ·  no trade  <b>{len(rows) - len(traded)}</b>\n"
            f"Trades  <b>{n}</b>  ·  {w} wins, {n - w} losses  ·  win rate <b>{100 * w / n if n else 0:.0f}%</b>\n"
            f"Total PnL  <b>{cash(net)}</b>  ·  still open {cash(run)}\n\n"
            "<b>Best 10</b>\n" + ("\n".join(map(coin_line, best[:10])) or "No trades.")
            + "\n\n<b>Worst 10</b>\n" + ("\n".join(map(coin_line, best[::-1][:10])) or "No trades.")
            + "\n\n<i>A coin has only a few trades here, so a good result can be luck. It does not mean the coin will keep winning.</i>"
            + (f"\n<i>{x['short']} coins are too new, {x['bad']} could not be loaded.</i>" if x["short"] or x["bad"] else ""))


def coin_csv(x):
    f = io.StringIO()
    w = csv.writer(f)
    w.writerow(["coin", "trades", "wins", "losses", "win_rate_%", "pnl_$", "open_trades", "open_pnl_$", "max_drawdown_$", "days"])
    for r in sorted(x["rows"], key=lambda r: -r["net"]):
        w.writerow([r["s"], r["n"], r["w"], r["l"], round(r["wr"], 1), round(r["net"], 2), r["open"], round(r["run"], 2), round(r["dd"], 2), round(r["days"], 1)])
    return f.getvalue().encode()


async def pick(x):
    """Owner's rule: only coins above $9 PnL in the coin test are traded. Returns the message about it."""
    if not zc.cfg()["winners"]:
        return ""
    if x.get("bad", 0) > len(x["rows"]):
        return "⚠️ Too many coins could not be loaded, so the trading list was not changed."
    good = [r["s"] + "-USDT" for r in sorted(x["rows"], key=lambda r: -r["net"]) if r["net"] > zc.WIN_MIN]
    if not good:
        return f"⚠️ No coin made more than ${zc.WIN_MIN}, so the trading list was not changed."
    now, new, gone = await zc.use_coins(good)
    db.put("picked", db.now_ms())
    return (f"🏆 <b>Trading list updated</b>\n\nOnly coins above +${zc.WIN_MIN} are traded now: <b>{len(now)}</b>\n"
            f"<code>{' '.join(s.replace('-USDT', '') for s in now)}</code>\n\nAdded {len(new)}, switched off {len(gone)}. "
            "Limits of switched off coins are cancelled. Trades already open run to their end.")


async def coins_and_report(add=False):
    if state["busy"]:
        return
    state.update(busy=True, step="Reading the coin list", error="", part=0)
    try:
        x = await coins_run(db.get("bt_coins") if add else None)
        db.put("bt_coins", x)
        await tg.media(db.get("owner"), "document", coin_csv(x), "coin_test_15m.csv", "All coins, best first")
        db.queue({"k": "text", "chat": db.get("owner"), "text": coin_summary(x)}, 1)
        note = await pick(x)
        if note:
            db.queue({"k": "text", "chat": db.get("owner"), "text": note}, 1)
    except Exception as e:
        log.exception("coin test failed")
        state["error"] = str(e)[:100] or type(e).__name__
    finally:
        state["busy"] = False


async def first_run():
    """Runs once by itself after this update, when the scanner has finished loading."""
    while not db.get("bt_first") and not (db.get("zc_ready") and zc.health["scan"] and not zc.health["loading"]):
        await asyncio.sleep(5)
    if not db.get("bt_first"):
        await asyncio.sleep(20)
        await run_and_report()
        db.put("bt_first", True)
    if db.get("bt_coins") and not db.get("picked"):                        # use the result that is already there
        note = await pick(db.get("bt_coins"))
        if note:
            db.queue({"k": "text", "chat": db.get("owner"), "text": note}, 1)
    if (db.get("bt_coins") or {}).get("bad") and not db.get("coins_rest"):    # coins the first version gave up on
        while not (zc.health["scan"] and not zc.health["loading"]):
            await asyncio.sleep(5)
        await coins_and_report(add=True)
        db.put("coins_rest", True)
    if not db.get("coins_first"):                                          # the owner asked for this list: run it once by itself
        while not (zc.health["scan"] and not zc.health["loading"]):
            await asyncio.sleep(5)
        await coins_and_report()
        if db.get("bt_coins"):
            db.put("coins_first", True)
    await asyncio.Event().wait()                                           # stay alive: main stops when any job ends
