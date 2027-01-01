"""The keypad under the chat box. Each section of the bot has its own layout."""
import json

import db
import tg

HOME, ADM = ("🏠 Home", "home", "primary"), ("⬅️ Admin", "adm", None)


def layout(sec, u, owner):
    """The keypad of a room holds that room's own buttons, with the same names as in the message."""
    p = lambda label, action: (label, action, "primary")
    if sec == "zc":
        return [[p("⏳ Limit orders", "zcl:0"), p("📂 Open trades", "zct:0")],
                [p("📜 History", "zch:0")] + ([p("🏦 BingX orders", "zcd")] if owner else []), [HOME]]
    if sec == "res":
        return [[p("🧮 Stats", "zcr"), p("📅 Day by day", "zcy")], [p("🏁 Progress", "zcp")] + ([p("🔬 Backtest", "zck"), p("🪙 Coin test", "zcx")] if owner else []), [HOME]]
    if sec == "set":
        return [[("🙈 Hide keypad", "keypad", None)], [HOME]]
    if owner and sec == "adm":
        return [[p("💹 Trading", "tr"), p("💬 Messages", "msgs")], [p("👥 Users", "users:0"), p("🛠 System", "sys")], [HOME]]
    if owner and sec == "tr":
        return [[p("🏦 BingX", "live"), p("💵 Trade size", "size"), p("🪙 Coins", "scan")], [ADM, HOME]]
    if owner and sec == "msgs":
        return [[p("🔔 My alerts", "alerts"), p("📢 Channel", "chan"), p("📣 Broadcast", "bc")], [ADM, HOME]]
    if owner and sec == "sys":
        return [[p("💾 Backup", "backup"), p("🔌 Test BingX", "api"), p("❔ Help", "help")], [ADM, HOME]]
    if owner and sec == "input":
        return [[("✖️ Cancel", "msgs", "danger")]]
    if owner and sec == "keys":
        return [[("✖️ Cancel key setup", "live", "danger")]]
    return [[p("📈 Trades", "zc"), p("📊 Results", "res")], ([p("👑 Admin", "adm")] if owner else []) + [p("⚙️ Settings", "set")], [("🙈 Hide keypad", "keypad", None)]]


NAMES = {"main": "🏠 Home", "zc": "📈 Trades", "res": "📊 Results", "set": "⚙️ Settings", "adm": "👑 Admin", "tr": "💹 Trading", "msgs": "💬 Messages",
         "sys": "🛠 System", "input": "✏️ Waiting for your message", "keys": "🔑 API key setup"}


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
