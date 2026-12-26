"""S12 RSI Divergence Reversal. Exact handover rules. Do not edit during the 200-trade test."""

TF_MS = 15 * 60 * 1000
PERIOD = 14
LOOKBACK = 14
LONG_MAX, SHORT_MIN, RSI_GAP = 42, 58, 3
SL_ATR, TP_ATR = 1, 2
RISK_PCT = 0.005
FEE_RATE = 0.0005
MAX_NEW_PER_SCAN = 2
MAX_OPEN = 6
HOLD_MS = 16 * TF_MS
NEED = PERIOD + LOOKBACK + 1

COINS = ["BTC-USDT", "SOL-USDT", "XRP-USDT", "TAO-USDT", "UNI-USDT",
         "LTC-USDT", "OP-USDT", "AAVE-USDT", "LINK-USDT", "DOGE-USDT"]


def rsi(closes):
    """Simple 14-candle average gain/loss RSI (not Wilder) at the last close."""
    c = closes[-(PERIOD + 1):]
    diff = [b - a for a, b in zip(c, c[1:])]
    gain = sum(d for d in diff if d > 0)
    loss = -sum(d for d in diff if d < 0)
    return 50.0 if gain + loss == 0 else 100 * gain / (gain + loss)


def atr(candles):
    """Simple 14-candle average of true range."""
    c = candles[-(PERIOD + 1):]
    return sum(max(b["h"] - b["l"], abs(b["h"] - a["c"]), abs(b["l"] - a["c"]))
               for a, b in zip(c, c[1:])) / PERIOD


def analyse(candles):
    """candles: closed 15m candles, oldest first. Returns all values plus side (or None)."""
    if len(candles) < NEED:
        return None
    last = candles[-NEED:]
    if any(b["t"] - a["t"] != TF_MS for a, b in zip(last, last[1:])):
        return None                                    # a candle is missing: never guess
    cl = [x["c"] for x in last]
    now, prev, old = cl[-1], cl[-2], cl[-1 - LOOKBACK]
    r, r_old, a = rsi(cl), rsi(cl[:-LOOKBACK]), atr(last)
    side = None
    if a > 0:
        if now < old and r > r_old + RSI_GAP and r < LONG_MAX and now > prev:
            side = "LONG"
        elif now > old and r < r_old - RSI_GAP and r > SHORT_MIN and now < prev:
            side = "SHORT"
    return dict(side=side, price=now, prev=prev, old=old, rsi=r, rsi_old=r_old, atr=a, t=last[-1]["t"])


def levels(side, entry, a):
    d = 1 if side == "LONG" else -1
    return entry - d * SL_ATR * a, entry + d * TP_ATR * a


def size(balance, entry, a, mult=1.0):
    """Position value so that a 1 ATR stop loses RISK_PCT x mult of the balance."""
    return balance * RISK_PCT * mult / (a / entry)


def check_exit(tr, candles, now_ms):
    """Walk candles after entry. Returns (reason, price, time) or None. SL wins a tie."""
    d = 1 if tr["side"] == "LONG" else -1
    end = tr["opened"] + HOLD_MS
    for i, c in enumerate(candles):
        if c["t"] < tr["opened"]:
            continue
        worst, best = (c["l"], c["h"]) if d == 1 else (c["h"], c["l"])
        stamp = min(now_ms, c["t"] + TF_MS)
        if (worst - tr["sl"]) * d <= 0:
            return "SL", tr["sl"], stamp
        if (best - tr["tp"]) * d >= 0:
            return "TP", tr["tp"], stamp
        if c["t"] + TF_MS >= end:
            final = i + 1 < len(candles) or now_ms >= c["t"] + TF_MS + 15000
            return ("TIME", c["c"], c["t"] + TF_MS) if final else None
    return None


def hit_1r(tr, candles):
    d = 1 if tr["side"] == "LONG" else -1
    goal = tr["entry"] + d * tr["atr"]
    return any(((c["h"] if d == 1 else c["l"]) - goal) * d >= 0
               for c in candles if c["t"] >= tr["opened"])


def result(tr, exit_price):
    d = 1 if tr["side"] == "LONG" else -1
    gross = (exit_price - tr["entry"]) * d * tr["qty"]
    fees = (tr["entry"] + exit_price) * tr["qty"] * FEE_RATE
    return gross - fees, fees
