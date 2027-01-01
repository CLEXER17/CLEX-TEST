"""Trade cards, replay animation and stats card, drawn on the server with Pillow."""
import datetime as dt
import io
import os

from PIL import Image, ImageDraw, ImageFont


HERE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
BG, PANEL, GRID, TEXT, MUTE = "#10141B", "#171D27", "#232B38", "#F3F5F8", "#8D99AB"
UP, DOWN, AMBER = "#2FC98B", "#F2566B", "#F5B544"
_fonts = {}


def font(name, px):
    if (name, px) not in _fonts:
        _fonts[name, px] = ImageFont.truetype(os.path.join(HERE, name + ".ttf"), px)
    return _fonts[name, px]


def price(x):
    n = 2 if x >= 100 else 3 if x >= 10 else 4 if x >= 1 else 5 if x >= 0.1 else 6 if x >= 0.01 else 8
    return f"{x:,.{n}f}"


def when(ms):
    return dt.datetime.fromtimestamp(ms / 1000, IST).strftime("%d %b %H:%M IST")


def mix(a, b, k):
    f = lambda h: [int(h[i:i + 2], 16) for i in (1, 3, 5)]
    return tuple(round(x + (y - x) * k) for x, y in zip(f(a), f(b)))


def tag(d, x, y, text, fill, ink="#0B0E13", px=34, right=False):
    f = font("bold", px)
    w = d.textlength(text, font=f) + px * 1.1
    if right:
        x -= w
    d.rounded_rectangle((x, y, x + w, y + px * 1.6), px * 0.35, fill=fill)
    d.text((x + w / 2, y + px * 0.8), text, font=f, fill=ink, anchor="mm")
    return x + w


def label(t):
    return {"paper": "PAPER", "demo": "DEMO", "real": "REAL"}[t["mode"]]


def card(t, candles, closed=False, shown=None):
    """1080x1080 card. `shown` limits visible candles (used for the replay)."""
    W = 1080
    im = Image.new("RGB", (W, W), BG)
    d = ImageDraw.Draw(im)
    long = t["side"] == "LONG"
    done = closed and (shown is None or shown >= len(candles))
    x = tag(d, 56, 52, t["side"], UP if long else DOWN)
    d.text((x + 24, 79), t["symbol"].replace("-USDT", ""), font=font("bold", 58), fill=TEXT, anchor="lm")
    d.text((W - 56, 79), f"{label(t)}  {t.get('tf', '15m')}", font=font("medium", 30), fill=MUTE, anchor="rm")

    top, bot, left, right = 170, 740, 56, W - 210
    see = candles if shown is None else candles[:shown]
    vals = [t["sl"], t["tp"], t["entry"]] + [c["h"] for c in candles] + [c["l"] for c in candles]
    lo, hi = min(vals), max(vals)
    pad = (hi - lo) * 0.05 or 1
    lo, hi = lo - pad, hi + pad
    Y = lambda p: bot - (p - lo) / (hi - lo) * (bot - top)
    n = len(candles) + (0 if closed else 8)
    step = (right - left) / max(n, 1)
    X = lambda i: left + (i + 0.5) * step
    at = next((i for i, c in enumerate(candles) if c["t"] >= t["opened"]), len(candles))
    x0 = left + at * step

    d.rectangle((left, top, right, bot), fill=PANEL)
    if len(see) >= at:
        for p, colour in ((t["tp"], UP), (t["sl"], DOWN)):
            a, b = sorted((Y(p), Y(t["entry"])))
            d.rectangle((x0, a, right, b), fill=mix(PANEL, colour, 0.2))
    for i, c in enumerate(see):
        col = UP if c["c"] >= c["o"] else DOWN
        w = max(step * 0.32, 1.5)
        d.line((X(i), Y(c["h"]), X(i), Y(c["l"])), fill=col, width=max(2, round(step * 0.08)))
        a, b = sorted((Y(c["o"]), Y(c["c"])))
        d.rectangle((X(i) - w, a, X(i) + w, max(b, a + 2)), fill=col)

    marks = [("TP", t["tp"], UP), ("ENTRY", t["entry"], TEXT), ("SL", t["sl"], DOWN)]
    if done and t["reason"] not in ("SL", "TP"):
        marks.append(("EXIT", t["exit"], AMBER))
    marks.sort(key=lambda m: Y(m[1]))
    ys = [Y(m[1]) for m in marks]
    for i in range(1, len(ys)):
        ys[i] = max(ys[i], ys[i - 1] + 66)
    over = max(0, ys[-1] - (bot - 26))
    ys = [y - over for y in ys]
    for i in range(len(ys) - 2, -1, -1):
        ys[i] = min(ys[i], ys[i + 1] - 66)
    for (name, p, col), ty in zip(marks, ys):
        d.line((left, Y(p), right, Y(p)), fill=col, width=2)
        d.text((right + 16, ty - 14), name, font=font("bold", 24), fill=col, anchor="lm")
        d.text((right + 16, ty + 15), price(p), font=font("mono", 25), fill=TEXT, anchor="lm")

    if done:
        win = t["net"] > 0
        col = UP if win else DOWN
        head = {"TP": "Take profit hit", "SL": "Stop loss hit", "TIME": "Closed after 4 hours",
                "BE": "Half booked, rest at entry", "LOCK": "Closed at the profit SL"}.get(
            t["reason"], "Closed")
        d.text((56, 812), head, font=font("medium", 36), fill=MUTE, anchor="lm")
        d.text((52, 900), f"{t['r']:+.2f}R", font=font("bold", 118), fill=col, anchor="lm")
        mins = max(0, (t["closed"] - t["opened"]) // 60000)
        facts = [("Account", f"{t['pct']:+.2f}%" if t["pct"] is not None else "-"),
                 ("Exit", price(t["exit"])), ("Held", f"{mins // 60}h {mins % 60:02d}m")]
        if "rr" in t:
            facts[0] = ("R:R", f"1:{t['rr']:.1f}")
    else:
        risk = 100 * abs(t["entry"] - t["sl"]) / t["entry"]
        d.text((56, 812), t.get("head", "Entry"), font=font("medium", 36), fill=MUTE, anchor="lm")
        d.text((52, 900), price(t["entry"]), font=font("bold", 104), fill=TEXT, anchor="lm")
        facts = [("Stop", f"{risk:.2f}%"), ("Target", f"{2 * risk:.2f}%"), ("Time limit", "4h 00m")]
        if "rr" in t:
            facts = [("Stop", f"{risk:.2f}%"), ("Target", f"{risk * t['rr']:.2f}%"), ("R:R", f"1:{t['rr']:.1f}")]
    for i, (k, v) in enumerate(facts):
        y = 818 + i * 54
        d.text((690, y), k, font=font("medium", 30), fill=MUTE, anchor="lm")
        d.text((W - 56, y), v, font=font("mono", 32), fill=TEXT, anchor="rm")
    d.line((56, 990, W - 56, 990), fill=GRID, width=2)
    d.text((56, 1030), "CLEXER", font=font("bold", 32), fill=TEXT, anchor="lm")
    d.text((W - 56, 1030), when(t["closed"] if done else t["opened"]), font=font("medium", 27), fill=MUTE, anchor="rm")
    return im


def png(im):
    b = io.BytesIO()
    im.save(b, "PNG")
    return b.getvalue()


def entry_card(t, candles):
    return png(card(t, candles))


def exit_card(t, candles):
    return png(card(t, candles, closed=True))


def draw_curve(im, d, c, box, col, part=1.0):
    x0, y0, x1, y1 = box
    if len(c) > 1:
        lo, hi = min(c), max(c)
        pad = (hi - lo) * 0.12 or 1
        lo, hi = lo - pad, hi + pad
        P = [(x0 + i * (x1 - x0) / (len(c) - 1), y1 - (v - lo) / (hi - lo) * (y1 - y0)) for i, v in enumerate(c)]
        big = im.crop((x0, y0, x1, y1)).resize(((x1 - x0) * 2, (y1 - y0) * 2))
        g = ImageDraw.Draw(big)
        if part < 1:                                                       # cut the line at `part` of its width
            end = x0 + (x1 - x0) * part
            keep = [p for p in P if p[0] <= end]
            if len(keep) < len(P):
                (ax, ay), (bx, by) = keep[-1], P[len(keep)]
                keep.append((end, ay + (by - ay) * (end - ax) / (bx - ax)))
            P = keep
        Q = [((x - x0) * 2, (y - y0) * 2) for x, y in P]
        g.polygon(Q + [(Q[-1][0], big.height), (Q[0][0], big.height)], fill=mix(PANEL, col, 0.2))
        g.line(Q, fill=col, width=8, joint="curve")
        im.paste(big.resize((x1 - x0, y1 - y0), Image.LANCZOS), (x0, y0))
    else:
        d.text(((x0 + x1) / 2, (y0 + y1) / 2), "The curve starts after the first closed trade",
               font=font("medium", 32), fill=MUTE, anchor="mm")


def zone_image(s, part=1.0):
    """part: how much of the curve is drawn, for the animation."""
    W = 1080
    im = Image.new("RGB", (W, W), BG)
    d = ImageDraw.Draw(im)
    cash = lambda x: f"{'-' if x < 0 else '+'}${abs(x):,.2f}"
    col = UP if s["total"] >= 0 else DOWN
    d.text((56, 80), "Paper balance", font=font("medium", 38), fill=MUTE, anchor="lm")
    d.text((W - 56, 80), "PAPER", font=font("medium", 34), fill=MUTE, anchor="rm")
    d.text((52, 190), f"${s['start'] + s['total'] * part:,.2f}", font=font("bold", 112), fill=TEXT, anchor="lm")
    d.text((56, 285), f"{cash(s['total'])}  ({s['grow']:+.2f}%) from ${s['start']:,.2f}", font=font("medium", 38), fill=col, anchor="lm")
    box = (56, 345, W - 56, 640)
    d.rectangle(box, fill=PANEL)
    c = s["curve"] + ([s["balance"]] if s["open"] else [])
    draw_curve(im, d, c, box, col, part)
    cells = [("Win rate", f"{s['wr']:.0f}%"), ("Margin in use", f"${s['margin']:,.0f}"), ("Open trades", str(s["open"])),
             ("Max drawdown", f"${s['dd']:,.2f}")]
    for i, (k, v) in enumerate(cells):
        d.text((56 + i * 246, 700), k, font=font("medium", 28), fill=MUTE, anchor="lm")
        d.text((56 + i * 246, 752), v, font=font("bold", 44), fill=TEXT, anchor="lm")
    d.text((56, 850), f"{s['wins']} wins", font=font("medium", 34), fill=UP, anchor="lm")
    d.text((W - 56, 850), f"{s['losses']} losses", font=font("medium", 34), fill=DOWN, anchor="rm")
    d.rectangle((56, 885, W - 56, 911), fill=DOWN if s["losses"] else GRID)
    if s["wins"]:
        d.rectangle((56, 885, 56 + (W - 112) * s["wins"] / s["n"] * part, 911), fill=UP)
    d.line((56, 990, W - 56, 990), fill=GRID, width=2)
    d.text((56, 1030), "CLEXER", font=font("bold", 32), fill=TEXT, anchor="lm")
    d.text((W - 56, 1030), dt.datetime.now(IST).strftime("%d %b %Y %H:%M IST"), font=font("medium", 27), fill=MUTE, anchor="rm")
    return im


def zone_card(s):
    return png(zone_image(s))


def gif(draw, parts, step=70, hold=6000):
    """draw(part) for every part, as a GIF that plays once per loop and rests on the last picture.
    Frames are drawn one at a time: a full-size frame needs 3.5 MB, and only one of them is in memory."""
    small = lambda p: draw(p).resize((720, 720), Image.LANCZOS)
    last = small(parts[-1])
    pal = last.quantize(128, method=Image.Quantize.MEDIANCUT)
    frames = [small(p).quantize(palette=pal, dither=Image.Dither.NONE) for p in parts[:-1]]
    frames.append(last.quantize(palette=pal, dither=Image.Dither.NONE))
    b = io.BytesIO()
    frames[0].save(b, "GIF", save_all=True, append_images=frames[1:], duration=[step] * (len(frames) - 1) + [hold], loop=0)
    return b.getvalue()


def ease(n):
    return [1 - (1 - i / n) ** 3 for i in range(1, n + 1)]


def zone_anim(s):
    return gif(lambda p: zone_image(s, p), ease(18))


def exit_replay(t, candles):
    """Candle-by-candle replay from entry to exit, ending on the result."""
    at = next((i for i, c in enumerate(candles) if c["t"] >= t["opened"]), len(candles) - 1)
    a, b = max(1, at - 3), len(candles)
    every = max(1, -(-(b - a) // 36))
    return gif(lambda i: card(t, candles, True, *i), [(i,) for i in range(a, b, every)] + [()], 130, 5000)


def ready_image(r, part=1.0):
    W = 1080
    im = Image.new("RGB", (W, W), BG)
    d = ImageDraw.Draw(im)
    full = r["percent"] >= 100
    d.text((56, 80), "Strategy progress", font=font("medium", 38), fill=MUTE, anchor="lm")
    d.text((W - 56, 80), "PAPER", font=font("medium", 34), fill=MUTE, anchor="rm")
    d.text((52, 200), f"{r['percent'] * part:.0f}%", font=font("bold", 150), fill=UP if full else TEXT, anchor="lm")
    d.text((W - 56, 215), r["level"], font=font("bold", 44), fill=UP if full else AMBER, anchor="rm")
    d.rounded_rectangle((56, 310, W - 56, 358), 24, fill=GRID)
    if r["percent"] * part >= 1:
        d.rounded_rectangle((56, 310, 56 + max(48, (W - 112) * r["percent"] / 100 * part), 358), 24, fill=UP if full else AMBER)
    for i, (name, now, goal, score) in enumerate(r["rows"]):
        y = 440 + i * 106
        ok = score >= 1
        d.text((56, y), name, font=font("medium", 34), fill=TEXT, anchor="lm")
        d.text((W - 56, y), now, font=font("bold", 36), fill=UP if ok else TEXT, anchor="rm")
        d.rounded_rectangle((56, y + 30, W - 56, y + 44), 7, fill=GRID)
        if score * part > 0.02:
            d.rounded_rectangle((56, y + 30, 56 + (W - 112) * min(1, score) * part, y + 44), 7, fill=UP if ok else AMBER)
        d.text((56 + 470, y), goal, font=font("medium", 28), fill=MUTE, anchor="lm")
    d.line((56, 990, W - 56, 990), fill=GRID, width=2)
    d.text((56, 1030), "CLEXER", font=font("bold", 32), fill=TEXT, anchor="lm")
    d.text((W - 56, 1030), dt.datetime.now(IST).strftime("%d %b %Y %H:%M IST"), font=font("medium", 27), fill=MUTE, anchor="rm")
    return im


def ready_card(r):
    return png(ready_image(r))


def ready_anim(r):
    return gif(lambda p: ready_image(r, p), ease(20))
