"""Small Telegram Bot API client (raw HTTP, so new fields such as button colours just work)."""
import asyncio
import json
import logging
import os

import aiohttp

log = logging.getLogger("tg")
BASE = os.getenv("TG_API_BASE", "https://api.telegram.org")
TOKEN = os.getenv("BOT_TOKEN", "")
EFFECT = {"fire": "5104841245755180586", "party": "5046509860389126442", "like": "5107584321108051014"}
session = None


class TgError(Exception):
    def __init__(self, code, text):
        super().__init__(f"{code}: {text}")
        self.code, self.text = code, text


async def call(method, files=None, http_timeout=40, **p):
    p = {k: v for k, v in p.items() if v is not None}
    for attempt in range(4):
        try:
            kw = {"json": p}
            if files:
                form = aiohttp.FormData()
                for k, v in p.items():
                    form.add_field(k, v if isinstance(v, str) else json.dumps(v))
                for k, (name, data) in files.items():
                    form.add_field(k, data, filename=name)
                kw = {"data": form}
            async with session.post(f"{BASE}/bot{TOKEN}/{method}",
                                    timeout=aiohttp.ClientTimeout(total=http_timeout), **kw) as r:
                j = await r.json(content_type=None)
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as e:
            # The URL holds the token, so only the error type is ever logged.
            if attempt == 3 or method == "getUpdates":
                raise TgError(0, type(e).__name__) from None
            await asyncio.sleep(1 + attempt)
            continue
        if j.get("ok"):
            return j["result"]
        code, text = j.get("error_code", 0), j.get("description", "")
        if code == 429:
            await asyncio.sleep(j.get("parameters", {}).get("retry_after", 2) + 0.5)
            continue
        if "EFFECT" in text.upper() and "message_effect_id" in p:
            p.pop("message_effect_id")
            continue
        raise TgError(code, text)
    raise TgError(429, "Too many retries")


def btn(text, data=None, style=None, url=None):
    """style: 'primary' blue, 'success' green, 'danger' red, None default."""
    b = {"text": text}
    if url:
        b["url"] = url
    else:
        b["callback_data"] = data
    if style:
        b["style"] = style
    return b


def kb(*rows_):
    return {"inline_keyboard": [list(r) for r in rows_ if r]}


def reply(mid):
    return {"message_id": mid, "allow_sending_without_reply": True} if mid else None


async def send(chat, text, markup=None, reply_to=None, effect=None, **k):
    return await call("sendMessage", chat_id=chat, text=text, parse_mode="HTML", reply_markup=markup,
                      reply_parameters=reply(reply_to), message_effect_id=EFFECT.get(effect),
                      link_preview_options={"is_disabled": True}, **k)


async def edit(chat, mid, text, markup=None):
    try:
        return await call("editMessageText", chat_id=chat, message_id=mid, text=text, parse_mode="HTML",
                          reply_markup=markup, link_preview_options={"is_disabled": True})
    except TgError as e:
        if "not modified" not in e.text:
            raise


async def media(chat, kind, data, name, caption=None, markup=None, reply_to=None, effect=None):
    """data: bytes to upload, or a file_id string to reuse."""
    method = {"photo": "sendPhoto", "animation": "sendAnimation", "document": "sendDocument"}[kind]
    p = dict(chat_id=chat, caption=caption, parse_mode="HTML", reply_markup=markup,
             reply_parameters=reply(reply_to), message_effect_id=EFFECT.get(effect))
    if isinstance(data, str):
        return await call(method, **{kind: data}, **p)
    return await call(method, files={kind: (name, data)}, http_timeout=90, **p)


async def pin(chat, mid, on=True):
    try:
        await call("pinChatMessage" if on else "unpinChatMessage", chat_id=chat, message_id=mid,
                   disable_notification=True if on else None)
    except TgError as e:
        log.warning("pin failed in %s: %s", chat, e)
