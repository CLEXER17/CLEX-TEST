"""BingX USDT-M perpetual futures client: public market data plus signed trading calls."""
import asyncio
import hashlib
import hmac
import json
import os
import time
from urllib.parse import quote

import aiohttp
from yarl import URL

REAL = [os.getenv("BINGX_BASE", "https://open-api.bingx.com"), "https://open-api.bingx.pro"]
DEMO = [os.getenv("BINGX_DEMO_BASE", "https://open-api-vst.bingx.com"), "https://open-api-vst.bingx.pro"]
KEY = os.getenv("BINGX_API_KEY", "")
SECRET = os.getenv("BINGX_API_SECRET", "")
session = None
_contracts = {"t": 0, "d": {}}
_offset = 0


class BxError(Exception):
    """code 0 means the outcome is unknown (network problem): check before trying again."""
    def __init__(self, code, msg):
        super().__init__(f"{code}: {msg}")
        self.code, self.msg = code, msg


async def _http(method, url, headers=None):
    try:
        async with session.request(method, URL(url, encoded=True), headers=headers,
                                   timeout=aiohttp.ClientTimeout(total=12)) as r:
            j = json.loads(await r.text())
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
        raise BxError(0, type(e).__name__) from None
    if "code" not in j and method == "GET":            # a few account endpoints answer without a wrapper
        return j
    if j.get("code") != 0:
        c = j.get("code") or -1
        raise BxError(0 if c in (109500, 109702) else c, str(j.get("msg", ""))[:200])
    return j.get("data")


async def public(path, **p):
    q = "&".join(f"{k}={v}" for k, v in p.items())
    err = None
    for attempt in range(3):
        try:
            return await _http("GET", f"{REAL[attempt % 2]}{path}?{q}")
        except BxError as e:
            err = e
            if e.code not in (0, 100410):
                raise
            await asyncio.sleep(0.4 * (attempt + 1))
    raise err


async def klines(symbol, limit=60, start=None, interval="15m", end=None):
    p = dict(symbol=symbol, interval=interval, limit=limit)
    if start:
        p["startTime"] = start
        p["endTime"] = int(time.time() * 1000)
    elif end:
        p["endTime"] = end
    d = await public("/openApi/swap/v3/quote/klines", **p)
    out = {int(x["time"]): dict(t=int(x["time"]), o=float(x["open"]), h=float(x["high"]),
                                l=float(x["low"]), c=float(x["close"]), v=float(x.get("volume") or 0)) for x in d or []}
    return [out[k] for k in sorted(out)]


async def book(symbol):
    d = await public("/openApi/swap/v2/quote/bookTicker", symbol=symbol)
    if isinstance(d, list):
        d = d[0]
    d = d.get("book_ticker", d)
    pick = lambda a, b: float(d.get(a) or d.get(b))
    return pick("bidPrice", "bid_price"), pick("askPrice", "ask_price")


async def last_prices():
    d = await public("/openApi/swap/v1/ticker/price")
    return {x["symbol"]: float(x["price"]) for x in (d if isinstance(d, list) else [d]) if float(x.get("price") or 0) > 0}


async def volumes():
    """24-hour traded value in USDT for every contract."""
    return {x["symbol"]: float(x.get("quoteVolume") or 0) for x in await public("/openApi/swap/v2/quote/ticker")}


async def contracts():
    if time.time() - _contracts["t"] > 3600:
        d = await public("/openApi/swap/v2/quote/contracts")
        _contracts.update(t=time.time(), d={x["symbol"]: x for x in d})
    return _contracts["d"]


async def sync_time():
    global _offset
    d = await public("/openApi/swap/v2/server/time")
    _offset = int(d["serverTime"]) - int(time.time() * 1000)


async def signed(mode, method, path, **p):
    """mode: 'demo' (BingX virtual VST money) or 'real'. Writes are never repeated automatically."""
    p["timestamp"] = int(time.time() * 1000) + _offset
    p["recvWindow"] = 5000
    p = {k: ("true" if v is True else "false" if v is False else str(v)) for k, v in sorted(p.items())}
    raw = "&".join(f"{k}={v}" for k, v in p.items())
    sig = hmac.new(SECRET.encode(), raw.encode(), hashlib.sha256).hexdigest()
    if "[" in raw or "{" in raw:
        raw = "&".join(f"{k}={quote(v, safe='')}" for k, v in p.items())
    base = (REAL if mode == "real" else DEMO)[0]
    return await _http(method, f"{base}{path}?{raw}&signature={sig}", {"X-BX-APIKEY": KEY})


async def account(mode):
    want = "USDT" if mode == "real" else "VST"
    d = await signed(mode, "GET", "/openApi/swap/v3/user/balance")
    for x in d if isinstance(d, list) else [d.get("balance", d)]:
        if x.get("asset") == want:
            return dict(balance=float(x["balance"]), equity=float(x["equity"]), free=float(x["availableMargin"]))
    raise BxError(-1, f"No {want} futures balance found")


async def positions(mode, symbol=None):
    p = {"symbol": symbol} if symbol else {}
    d = await signed(mode, "GET", "/openApi/swap/v2/user/positions", **p)
    return [x for x in d or [] if float(x.get("positionAmt") or 0) != 0]
