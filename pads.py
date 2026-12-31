"""The keypad under the chat box. Each section of the bot has its own layout."""
import json

import db
import tg

HOME, ADM, SET = ("🏠 Main menu", "home", "primary"), ("⬅️ Back to admin", "adm", None), ("⬅️ Back to settings", "set", None)


def layout(sec, u, owner):
    paused, public = db.get("paused", False), db.get("public", False)
    if sec == "set":
        return [[("💵 Starting balance", "bal", "primary"), ("🎚 Leverage", "lev", "primary")],
                [("📐 Position size", "mult", "primary"), ("♻️ Reset account", "reset", "danger")], [HOME]]
    if sec == "bal":
        n = (15, 50, 100, 500, 1000, 5000)
        b = [(f"💵 ${x:,}", f"balok:{x}", "primary") for x in n]
        return [b[:3], b[3:], [SET, HOME]]
    if sec == "lev":
        b = [(f"🎚 {x}x", f"lev:{x}", "success" if x == u["leverage"] else "primary") for x in (1, 2, 3, 5, 10, 20)]
        return [b[:3], b[3:], [SET, HOME]]
    if sec == "mult":
        b = [(f"📐 Size {x:g}x", f"mult:{x:g}", "success" if x == u["mult"] else "primary") for x in (0.5, 1, 2, 3)]
        return [b[:2], b[2:], [SET, HOME]]
    if owner and sec == "adm":
        return [[("🪙 Coins", "coins:0", "primary"), ("👥 Users", "users:0", "primary")],
                [("📢 Channel", "chan", "primary"), ("📣 Broadcast", "bc", "primary")],
                [("💹 Exchange trading", "live", "primary"), ("💾 Backup", "backup", "success")],
                [("▶️ Start S12", "pause", "success") if paused else ("⏹ Stop S12", "pause", "danger"),
                 ("🔒 Make private", "pub", "danger") if public else ("🔓 Make public", "pub", "success")], [HOME]]
    if owner and sec == "live":
        return [[("⚪ Turn OFF", "live:off", "danger"), ("🧪 Turn on DEMO", "live:demo", "success")],
                [("🔌 Test BingX", "api", "primary"), ("🔑 API keys", "keys", "primary")], [ADM, HOME]]
    if owner and sec == "coins":
        return [[("➕ Add coins", "coinadd", "success"), ("🪙 Coin list", "coins:0", "primary")], [ADM, HOME]]
    if owner and sec == "chan":
        return [[("🧪 Send test post", "chan:test", "primary"), ("📋 New scoreboard", "chan:board!", "primary")], [ADM, HOME]]
    if owner and sec == "input":
        return [[("✖️ Cancel", "adm", "danger")]]
    if owner and sec == "keys":
        return [[("✖️ Cancel key setup", "live", "danger")]]
    if sec == "zc" or (owner and sec == "zcs"):
        return [[("⏳ Limit orders", "zcl:0", "success"), ("📈 Zone trades", "zct:0", "primary")],
                [("📊 Zone results", "zcr", "primary"), ("📘 Zone rules", "zci", None)],
                [("🧪 Demo orders", "zcd", "primary")] if owner else [],
                ([("⚙️ Zone settings", "zcs", None)] if owner else []) + [HOME]]
    if owner and sec == "back":
        return [[ADM, HOME]]
    return [[("📈 Open trades", "open", "primary"), ("📊 Stats", "stats", "primary")],
            [("🛰 Market now", "radar", "primary"), ("📜 History", "hist:0", "primary")],
            [("🎯 Zone signals", "zc", "success"), ("⏳ Limit orders", "zcl:0", "success")],
            [("⚙️ Settings", "set", None), ("📘 Strategy", "rules", None)],
            [("⏹ Stop S12", "tog:trading:home", "danger") if u["trading"] and not db.get("paused", False) else
             ("▶️ Start S12", "tog:trading:home", "success")],
            ([("👑 Admin", "adm", "success")] if owner else []) + [("🙈 Hide keypad", "keypad", None)]]


NAMES = {"main": "🏠 Main menu", "set": "⚙️ Settings", "bal": "💵 Starting balance", "lev": "🎚 Leverage", "mult": "📐 Position size",
         "adm": "👑 Admin", "live": "💹 Exchange trading", "coins": "🪙 Coins", "chan": "📢 Channel", "input": "✏️ Waiting for your message",
         "keys": "🔑 API key setup", "back": "👑 Admin", "zc": "🎯 Zone signals", "zcs": "🎯 Zone signals"}


def find(text, u, owner):
    """Turn a tapped keypad label into the same action as the matching menu button."""
    ui = db.get(f"ui:{u['id']}", {})
    for sec in [ui.get("sec", "main"), *NAMES]:
        for row in layout(sec, u, owner):
            for label, action, _ in row:
                if label == text:
                    return action
    return None


def hidden(uid):
    return db.get(f"nopad:{uid}", False)


async def hide(ctx, uid):
    db.put(f"nopad:{uid}", True)
    k = f"ui:{uid}"
    ui = db.get(k, {})
    db.put(k, {a: b for a, b in ui.items() if a not in ("sig", "pad")})
    await tg.call("sendMessage", chat_id=ctx["chat"], reply_markup={"remove_keyboard": True},
                  text="🙈 Keypad hidden. To bring it back, send /keypad or use ⚙️ Settings.")
    if ui.get("pad"):
        try:
            await tg.call("deleteMessage", chat_id=ctx["chat"], message_id=ui["pad"])
        except tg.TgError:
            pass
    if ctx.get("mid"):
        ctx["drop"], ctx["mid"] = ctx["mid"], None


async def show(ctx, u, sec, owner):
    """Swap the keypad only when the section or a label changed. One small message carries it."""
    if hidden(u["id"]):
        return
    u = db.user(u["id"])
    k = f"ui:{u['id']}"
    ui, rows = db.get(k, {}), layout(sec, u, owner)
    sig = json.dumps(rows)
    if ui.get("sig") == sig:
        return
    pad = {"keyboard": [[{"text": t, **({"style": s} if s else {})} for t, _, s in r] for r in rows if r],
           "resize_keyboard": True}
    m = await tg.call("sendMessage", chat_id=ctx["chat"], text=NAMES[sec], reply_markup=pad, disable_notification=True)
    old = ui.get("pad")
    db.put(k, {**ui, "sec": sec, "sig": sig, "pad": m["message_id"]})
    if old:
        try:
            await tg.call("deleteMessage", chat_id=ctx["chat"], message_id=old)
        except tg.TgError:
            pass
    if ctx.get("mid"):                                  # keep the menu below the keypad message
        ctx["drop"], ctx["mid"] = ctx["mid"], None
