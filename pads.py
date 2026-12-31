"""The keypad under the chat box. Each section of the bot has its own layout."""
import json

import db
import tg

HOME, ADM = ("🏠 Main menu", "home", "primary"), ("⬅️ Back to admin", "adm", None)


def layout(sec, u, owner):
    public = db.get("public", False)
    if sec == "set":
        return [[("🖼 Images on/off", "tog:images", "primary"), ("🎬 Animations on/off", "tog:anim", "primary")], [("🙈 Hide keypad", "keypad", None)], [HOME]]
    if owner and sec == "adm":
        return [[("🪙 Coins", "zcc:0", "primary"), ("👥 Users", "users:0", "primary")],
                [("📢 Channel", "chan", "primary"), ("📣 Broadcast", "bc", "primary")],
                [("💹 BingX trading", "live", "primary"), ("💾 Backup", "backup", "success")],
                [("⚙️ Zone settings", "zcs", None), ("🔒 Make private", "pub", "danger") if public else ("🔓 Make public", "pub", "success")], [HOME]]
    if owner and sec == "live":
        return [[("⚪ Turn OFF", "live:off", "danger"), ("🧪 Turn on DEMO", "live:demo", "success"), ("💵 REAL money", "live:real", "danger")],
                [("🔌 Test BingX", "api", "primary"), ("🔑 API keys", "keys", "primary")], [ADM, HOME]]
    if owner and sec == "chan":
        return [[("🧪 Send test post", "chan:test", "primary"), ("📋 New scoreboard", "chan:board!", "primary")], [ADM, HOME]]
    if owner and sec == "input":
        return [[("✖️ Cancel", "adm", "danger")]]
    if owner and sec == "keys":
        return [[("✖️ Cancel key setup", "live", "danger")]]
    if owner and sec == "zcs":
        return [[("💵 Margin", "zcm", "primary"), ("🎚 Leverage", "zcv", "primary")],
                [("💼 Paper balance", "zcw", "primary"), ("🪙 Coins", "zcc:0", "primary")],
                [("⚙️ Zone settings", "zcs", None), HOME]]
    if sec == "zc":
        return [[("⏳ Limit orders", "zcl:0", "success"), ("📈 Open trades", "zct:0", "primary")],
                [("📊 Stats", "zcr", "primary"), ("📘 Zone rules", "zci", None)],
                [("💹 BingX orders", "zcd", "primary"), ("🔬 Backtest", "zck", "primary")] if owner else [],
                ([("⚙️ Zone settings", "zcs", None)] if owner else []) + [HOME]]
    if owner and sec == "back":
        return [[ADM, HOME]]
    return [[("📈 Open trades", "zct:0", "primary"), ("📊 Stats", "zcr", "primary")],
            [("⏳ Limit orders", "zcl:0", "success"), ("📜 History", "zch:0", "primary")],
            [("🏁 Progress", "zcp", "success"), ("📅 Day by day", "zcy", "primary")],
            [("🎯 Zone signals", "zc", "success"), ("⚙️ Settings", "set", None)] + ([("👑 Admin", "adm", "success")] if owner else []), [("🙈 Hide keypad", "keypad", None)]]


NAMES = {"main": "🏠 Main menu", "set": "⚙️ Settings", "adm": "👑 Admin", "live": "💹 BingX trading", "chan": "📢 Channel",
         "input": "✏️ Waiting for your message", "keys": "🔑 API key setup", "back": "👑 Admin", "zc": "🎯 Zone signals", "zcs": "⚙️ Zone settings"}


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
