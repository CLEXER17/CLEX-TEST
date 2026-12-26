"""BingX keys entered in Telegram. Stored encrypted; the encryption key comes from BOT_TOKEN, never the database."""
import base64
import hashlib
import json

from cryptography.fernet import Fernet, InvalidToken

import bingx
import db
import tg

ENV = (bingx.KEY, bingx.SECRET)


def box():
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(b"clexer-s12-keys:" + tg.TOKEN.encode()).digest()))


def save(key, secret):
    db.put("api", box().encrypt(json.dumps([key, secret]).encode()).decode())
    bingx.KEY, bingx.SECRET = key, secret


def load():
    """Keys saved in the bot win over Railway Variables. Returns False if saved keys cannot be opened."""
    bingx.KEY, bingx.SECRET = ENV
    blob = db.get("api")
    if not blob:
        return True
    try:
        bingx.KEY, bingx.SECRET = json.loads(box().decrypt(blob.encode()))
        return True
    except (InvalidToken, ValueError):
        return False


def remove():
    db.put("api", None)
    bingx.KEY, bingx.SECRET = ENV


def source():
    return "saved in bot" if db.get("api") and bingx.KEY else "from Railway" if bingx.KEY else ""
