"""CLEXER Zone Confirmation, ported 1:1 from the Pine script. Only the Pine rules, nothing added.
Settings are the Pine defaults, except the owner's choices: SL 1.6 ATR, limits never expire, and trade management:
at 50% of the way to TP half is closed and the SL moves to entry; at 75% the SL moves to 25% of the way."""

HL, HR, H_DISP, Z_MAX = 2, 1, 1.5, 5            # HTF zone
LL, LR, LVL_AGE, BACK = 2, 2, 100, 5            # liquidity sweep
MSS_BARS, DISP, ATR_LEN, FVG_MIN = 20, 1.0, 14, 0.1
SL_ATR, MIN_RR, FEE = 1.6, 1.5, 0.05            # FEE: cost per side in %
KEEP = 1000
MANAGE = True
PART_AT, LOCK_AT, LOCK_SL = 0.5, 0.75, 0.25

NAMES = {1: "SHORT", -1: "LONG"}
SWEEP, LIMIT, FILL, TP, SL, CANCEL, FILL_SL, PART, LOCK = range(1, 10)


class Series:
    """Rolling candles with absolute numbering, plus Wilder ATR (same as ta.atr)."""

    def __init__(self, d=None):
        d = d or {}
        self.n, self.atr, self.seed, self.last = d.get("n", -1), d.get("atr"), d.get("seed", 0.0), d.get("last", 0)
        self.b, self.base, self.prev = [], self.n + 1, None

    def fill(self, bars):
        """After a restart: put the already processed candles back, without processing them again."""
        self.b = [x for x in bars if x["t"] <= self.last][-KEEP:]
        self.base = self.n + 1 - len(self.b)

    def push(self, x):
        p = self.b[-1]["c"] if self.b else None
        tr = x["h"] - x["l"] if p is None else max(x["h"] - x["l"], abs(x["h"] - p), abs(x["l"] - p))
        self.n += 1
        if self.n < ATR_LEN:
            self.seed += tr
            self.atr = self.seed / ATR_LEN if self.n == ATR_LEN - 1 else None
        else:
            self.atr = (self.atr * (ATR_LEN - 1) + tr) / ATR_LEN
        self.b.append(x)
        self.last = x["t"]
        if len(self.b) > KEEP + 500:
            cut = len(self.b) - KEEP
            del self.b[:cut]
            self.base += cut

    def dump(self):
        return dict(n=self.n, atr=self.atr, seed=self.seed, last=self.last)

    def value(self):
        """ATR, or NaN during the first 14 candles: comparisons are then false, as with na in Pine."""
        return float("nan") if self.atr is None else self.atr

    def bar(self, back):
        return self.b[-1 - back]

    # g = 1 for shorts, -1 for longs on negated prices, exactly like the Pine code
    def H(self, g, i): return self.b[-1 - i]["h"] if g == 1 else -self.b[-1 - i]["l"]
    def L(self, g, i): return self.b[-1 - i]["l"] if g == 1 else -self.b[-1 - i]["h"]
    def O(self, g, i): return g * self.b[-1 - i]["o"]
    def C(self, g, i): return g * self.b[-1 - i]["c"]

    def pivot(self, high, g, left, right, k):
        """ta.pivothigh (k=1) / ta.pivotlow (k=-1) of H (high=True) or L, confirmed on the current candle.
        Runs for every candle of every coin, so it reads the list directly and stops at the first candle that rules it out."""
        b = self.b
        mid = len(b) - 1 - right
        if mid < left:
            return None
        key = "h" if high == (g == 1) else "l"
        p = b[mid][key]
        if g == k:                                                         # a top in real prices
            for i in range(mid + 1, mid + right + 1):
                if b[i][key] >= p:
                    return None
            for i in range(mid - 1, mid - left - 1, -1):
                if b[i][key] > p:
                    return None
        else:                                                              # a bottom
            for i in range(mid + 1, mid + right + 1):
                if b[i][key] <= p:
                    return None
            for i in range(mid - 1, mid - left - 1, -1):
                if b[i][key] < p:
                    return None
        return p if g == 1 else -p


def score(z):
    fresh = {0: 25, 1: 15, 2: 5}.get(z["tch"], 0)
    return int(min(z["mv"] / 4, 1) * 40 + z["gap"] * 20 + max(min(z["vol"] - 1, 1), 0) * 15 + fresh + 0.5)


def new_side(g):
    return dict(g=g, st=0, zones=[], lv=[], z=None, cnt=0, ord=False, last=None, bsl=None, bslB=0, swH=None, swB=0,
                mss=None, fvT=None, tgt=None, en=None, sl=None, tp=None, rr=None, ordT=None, enT=None)


def new_htf(g):
    return dict(g=g, phB=None, slP=None, ref=None, z=None)


def htf_step(s, h):
    """Last opposite candle at the origin of the move that breaks HTF structure."""
    g, n = h["g"], s.n
    ph, pl = s.pivot(True, g, HL, HR, 1), s.pivot(False, g, HL, HR, -1)
    if ph is not None:
        h["phB"] = n - HR
    if pl is not None:
        h["slP"], h["ref"] = pl, h["phB"]
    if h["slP"] is None or h["ref"] is None or s.C(g, 0) >= h["slP"]:
        return
    span = min(n - h["ref"], 150, len(s.b) - 1)
    pk = 0
    for i in range(span + 1):
        if s.H(g, i) > s.H(g, pk):
            pk = i
    lo = 0
    for i in range(pk + 1):
        if s.L(g, i) < s.L(g, lo):
            lo = i
    k, found = pk, False
    for i in range(pk, min(pk + 5, len(s.b) - 1) + 1):
        if s.C(g, i) > s.O(g, i):
            k, found = i, True
            break
    top, base = s.H(g, pk), s.O(g, k) if found else s.L(g, k)
    if s.atr is not None and top - s.C(g, 0) >= H_DISP * s.atr and base < top:
        vm = max(s.bar(i)["v"] for i in range(pk + 1))
        va = sum(s.bar(i)["v"] for i in range(20)) / 20 if len(s.b) >= 20 else 0
        gap = any(i + 2 < len(s.b) and s.L(g, i + 2) - s.H(g, i) > 0.1 * s.atr for i in range(pk))
        h["z"] = dict(top=top, bot=base, ext=s.L(g, lo), t=s.bar(k)["t"], mv=(top - s.C(g, 0)) / s.atr if s.atr > 0 else 0,
                      gap=int(gap), vol=vm / va if va > 0 else 1.0)
    h["slP"] = None


def reset(s):
    s.update(st=0, z=None, bsl=None, swH=None, mss=None, fvT=None, tgt=None, ord=False)


def place(s, b):
    risk = SL_ATR * b.value()
    s["en"], s["sl"], s["tp"] = s["swH"], s["swH"] + risk, s["tgt"]
    s["rr"] = (s["en"] - s["tp"]) / risk if risk > 0 else 0
    if s["rr"] >= MIN_RR and s["rr"] > 0:
        s["ord"], s["ordT"] = True, b.last
        return True
    return False


def step(s, b, zone, manage=None):
    """One closed candle for one side. Returns a list of (event, details)."""
    g, n, at = s["g"], b.n, b.value()
    manage = MANAGE if manage is None else manage
    o, h, l, c = b.O(g, 0), b.H(g, 0), b.L(g, 0), b.C(g, 0)
    if zone and zone["t"] != s["last"]:
        if not any(q["t"] == zone["t"] for q in s["zones"]) and c <= zone["top"]:
            s["zones"].append(dict(zone, live=True, used=False, tch=0, inz=False))
            if len(s["zones"]) > Z_MAX:
                s["zones"].pop(0)["live"] = False
        s["last"] = zone["t"]
    for i in range(len(s["zones"]) - 1, -1, -1):
        q = s["zones"][i]
        if h >= q["bot"]:
            q["inz"] = True
        elif q["inz"] and h < q["bot"] - 0.5 * at:
            q["inz"] = False
            q["tch"] += 1
        if l < q["ext"]:
            q["ext"] = l
        if c > q["top"]:
            q["live"] = False
            s["zones"].pop(i)

    pv = b.pivot(True, g, LL, LR, 1)
    if pv is not None:
        s["lv"].append([pv, n - LR])
    hit = hz = None
    for i in range(len(s["lv"]) - 1, -1, -1):
        p, at_bar = s["lv"][i]
        if h > p:
            if s["st"] <= 1:
                m = None
                for q in s["zones"]:
                    if q["bot"] <= p <= q["top"] and not q["used"]:
                        m = q
                if m and (hit is None or p > hit[0]):
                    hit, hz = (p, at_bar), m
            s["lv"].pop(i)
        elif n - at_bar > LVL_AGE:
            s["lv"].pop(i)

    ev, why, out, extra = 0, "", None, []
    snap = lambda: dict(side=NAMES[g], entry=g * s["en"], sl=g * s["sl"], tp=g * s["tp"], rr=s["rr"], strength=score(s["z"]),
                        placed=s["ordT"])
    if s["st"] == 3 and s["ord"] and h >= s["swH"]:                        # the limit was already resting
        if o > s["en"]:
            s["en"] = o
            s["rr"] = (o - s["tp"]) / (s["sl"] - o) if s["sl"] > o else 0.0
        if o >= s["sl"]:
            ev, why, out = CANCEL, "price opened beyond the SL", snap()
            reset(s)
        else:
            s.update(enT=b.last, st=4, cnt=n, cur=s["sl"], stage=0)
            s["z"]["used"] = True
            ev, out = FILL, snap()
    if 1 <= s["st"] <= 3 and not s["z"]["live"]:
        if s["ord"]:
            ev, why, out = CANCEL, "the zone is no longer valid", snap()
        reset(s)
    if s["st"] == 4:                                                       # on the fill candle only the SL counts
        cur, stage = s.get("cur") or s["sl"], s.get("stage", 0)
        way = lambda f: s["en"] - f * (s["en"] - s["tp"])                  # price at part f of the way to TP
        stop, is_tp = h >= cur, False
        if not stop and n > s["cnt"]:
            if manage and stage < 1 and l <= way(PART_AT):
                stage, cur = 1, s["en"]
                extra.append((PART, dict(snap(), price=g * way(PART_AT), cur=g * cur)))
            if manage and stage < 2 and l <= way(LOCK_AT):
                stage, cur = 2, way(LOCK_SL)
                extra.append((LOCK, dict(snap(), price=g * way(LOCK_AT), cur=g * cur)))
            is_tp = l <= s["tp"]
            stop = not is_tp and stage > s.get("stage", 0) and c >= cur    # came all the way back in the same candle
        s["cur"], s["stage"] = cur, stage
        if stop or is_tp:
            px = s["tp"] if is_tp else cur
            rest = (s["en"] - px) / (s["sl"] - s["en"])
            r = rest if stage == 0 else 0.5 * PART_AT * s["rr"] + 0.5 * rest
            out = dict(snap(), exit=g * px, stage=stage, r=r)
            ev = TP if is_tp else FILL_SL if ev == FILL else SL
            reset(s)
    if s["st"] <= 1 and ev == 0 and hit:
        fresh = s["st"] == 0
        s.update(st=1, z=hz, cnt=n, bsl=hit[0], bslB=hit[1])
        if fresh:
            s.update(swH=h, swB=n)
    if s["st"] == 3 and n > s["cnt"]:
        if s["fvT"] is None and n - s["cnt"] == 1:
            gap = b.L(g, 2) - h
            if gap > 0 and gap >= FVG_MIN * at:
                s["fvT"] = b.L(g, 2)
        if s["fvT"] is None or l <= s["tgt"]:
            if s["ord"]:
                ev, why, out = CANCEL, "price reached the TP before the entry", snap()
            reset(s)
        elif not s["ord"]:
            if place(s, b):
                ev, out = LIMIT, snap()
            else:
                reset(s)
    if s["st"] == 2 and h > s["swH"]:
        s.update(st=1, cnt=n)
    if s["st"] == 1:
        if h > s["swH"]:
            s.update(swH=h, swB=n)
        if c < s["bsl"]:
            a = n - s["swB"]
            m = a
            for i in range(a, min(n - s["bslB"], len(b.b) - 1) + 1):
                if b.L(g, i) < b.L(g, m):
                    m = i
            s.update(mss=b.L(g, m), tgt=s["z"]["ext"], st=2, cnt=n)
            ev = SWEEP
        elif n - s["cnt"] > BACK:
            reset(s)
    if s["st"] == 2:
        if c < s["mss"]:
            k = n - s["swB"]
            body = max(0.0, max(b.O(g, i) - b.C(g, i) for i in range(k + 1)))
            if body >= DISP * at:
                best = FVG_MIN * at
                s["fvT"] = None
                for i in range(k):
                    gap = b.L(g, i + 2) - b.H(g, i)
                    if gap > 0 and gap >= best:
                        best, s["fvT"] = gap, b.L(g, i + 2)
                s.update(st=3, cnt=n)
                if s["fvT"] is not None:
                    if place(s, b):
                        ev, out = LIMIT, snap()
                    else:
                        reset(s)
            else:
                reset(s)
        elif n - s["cnt"] > MSS_BARS:
            reset(s)
    return [(k, dict(x, t=b.last)) for k, x in extra] + ([(ev, dict(out, t=b.last, why=why))] if out else [])


class Engine:
    """One coin on one timeframe. The state survives restarts, so a waiting limit is never forgotten."""

    def __init__(self, ms, hms, d=None, manage=None):
        d = d or {}
        self.ms, self.hms, self.manage = ms, hms, manage
        self.b, self.hb = Series(d.get("b")), Series(d.get("hb"))
        self.sides = d.get("sides") or [new_side(1), new_side(-1)]
        self.htf = d.get("htf") or [new_htf(1), new_htf(-1)]
        for s in self.sides:                                               # share the zone object again after loading
            for q in s["zones"]:
                if s["z"] and q["t"] == s["z"]["t"]:
                    s["z"] = q

    def dump(self):
        return dict(b=self.b.dump(), hb=self.hb.dump(), sides=self.sides, htf=self.htf)

    def feed(self, bars, hbars):
        """bars / hbars: closed candles, oldest first. Already processed ones are ignored."""
        out, k = [], 0
        hbars = [x for x in hbars if x["t"] > self.hb.last]
        for x in bars:
            if x["t"] <= self.b.last:
                continue
            start = x["t"] // self.hms * self.hms
            while k < len(hbars) and hbars[k]["t"] < start:
                self.hb.push(hbars[k])
                for h in self.htf:
                    htf_step(self.hb, h)
                k += 1
            self.b.push(x)
            for s, h in zip(self.sides, self.htf):
                out += step(s, self.b, h["z"], self.manage)
        return out
