"""Telegram redeem bot for Netflix CDK keys (replaces the customer website).

Buyer flow
----------
/start            -> "send your 12-character key"
<12-char key>     -> key is bound to a free profile and LOCKED to this Telegram ID
/myprofile        -> email / profile / PIN / days left
/otp              -> newest Netflix code from the assigned mailbox

Owner + store admins (OWNER_ID and everyone added as admin in the store bot)
------------------------------
/genkey [n] [days] make n fresh one-time keys (default 1 key, 30 days)
/keys             full record: who redeemed which key, which profile, when (paged)
/keyinfo <key>    status, buyer, profile, expiry
/revoke  <key>    revoke the key and free its slot (asks to confirm)
/unbind  <key>    remove the Telegram lock so another account can use the key (asks to confirm)

Railway variables
-----------------
CDK_BOT_TOKEN       token of the NEW bot from @BotFather (required, must differ from BOT_TOKEN)
CDK_BOT_USERNAME    username of this bot without @ (shown in the delivered key message)
OWNER_ID            your numeric Telegram ID (already used by the store)

Buttons are coloured with Telegram's button style: green = "success", red = "danger".
"""
import asyncio
import functools
import html
import logging
import os
import threading
import time
from datetime import datetime, timedelta

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (Application, CallbackQueryHandler, CommandHandler, ContextTypes,
                          MessageHandler, filters)

import cdk_portal as P
import netflix_otp
import tenancy
from provider import decrypt

log = logging.getLogger("cdk_bot")

TOKEN = os.getenv("CDK_BOT_TOKEN", "").strip()
try:
    OWNER = int(os.getenv("OWNER_ID", "0") or 0)
except ValueError:
    OWNER = 0

_fails = {}          # telegram id -> [timestamps] of wrong keys
MAX_FAILS = 8        # per 10 minutes



def _shop(fn):
    """Run a blocking DB function inside the main shop's tenant context (the store needs it for every DB call)."""
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        t = tenancy.get_tenant(tenancy.MAIN_ID)
        if t is None:
            raise RuntimeError("main shop not found")
        with tenancy.use(t):
            return fn(*a, **kw)
    return wrapper

# ----------------------------------------------------------------- helpers
def B(text, data, style=None):
    """Inline button. style: 'success' (green) or 'danger' (red)."""
    kw = {"api_kwargs": {"style": style}} if style else {}
    return InlineKeyboardButton(text, callback_data=data, **kw)


def esc(x):
    return html.escape(str(x if x not in (None, "") else "-"))


def _blocked(uid):
    t = time.time()
    _fails[uid] = [x for x in _fails.get(uid, []) if t - x < 600]
    return len(_fails[uid]) >= MAX_FAILS


def _fail(uid):
    _fails.setdefault(uid, []).append(time.time())


def _digits(text):
    """Kept under the old name: keys are now letters + digits (old all-digit keys still work)."""
    return P._norm(text)


def _name(u):
    return ("@" + u.username) if u.username else (u.full_name or str(u.id))


_JOIN = """SELECT k.*, p.profile, p.passcode, m.id mid, m.email, COALESCE(NULLIF(m.login_email,''),m.email) AS shown, m.pwd_enc, m.imap_host
           FROM cdk_keys k JOIN cdk_profiles p ON p.id=k.profile_id JOIN otp_mails m ON m.id=p.mail_id"""


@_shop
def _active_key(uid):
    """Newest active key of this Telegram user (dict) or None."""
    c = P._conn()
    try:
        r = c.execute(_JOIN + " WHERE k.tg_id=? AND k.status='used' AND k.expires_at>? "
                              "ORDER BY k.redeemed_at DESC LIMIT 1", (uid, P._now())).fetchone()
        return dict(r) if r else None
    finally:
        c.close()


def profile_text(k):
    left = P._left_days(k["expires_at"])
    bought = f"🛒 Bought: {esc(P._ist(k['bought_at']))}\n" if k.get("bought_at") else ""
    return ("🎬 <b>Netflix profile</b>\n\n"
            f"📧 Email: <code>{esc(k['shown'])}</code>\n"
            f"👤 Profile: <b>{esc(k['profile'])}</b>\n"
            f"🔢 PIN: <code>{esc(k['passcode'])}</code>\n\n"
            + bought +
            f"✅ Redeemed: {esc(P._ist(k['redeemed_at']))}\n"
            f"⏳ {left} day(s) left (till {esc(P._ist(k['expires_at']))})\n"
            f"🔑 OTP used: {k['otp_used']}/{k['otp_limit']}")


def profile_kb():
    return InlineKeyboardMarkup([[B("🔑 Get OTP", "otp", "success")],
                                 [B("🔄 Refresh", "profile", "success")]])


# ----------------------------------------------------------------- blocking DB work
@_shop
def _redeem(uid, uname, code):
    """-> (state, key_dict_or_None).  state: ok | again | invalid | taken | expired | nofree"""
    c = P._conn()
    alert = None
    state = "invalid"
    try:
        c.execute("BEGIN IMMEDIATE")           # two buyers can never take the same slot
        k = c.execute("SELECT * FROM cdk_keys WHERE code=?", (code,)).fetchone()
        if not k or k["status"] == "revoked":
            c.rollback()
            return "invalid", None
        if k["status"] == "new":
            start = datetime.utcnow()                         # admin-made keys: days start at redeem
            if k["bought_at"]:                                # sold keys: days start at purchase
                try:
                    start = datetime.strptime(k["bought_at"], "%Y-%m-%d %H:%M:%S")
                except ValueError:
                    pass
            exp_dt = start + timedelta(days=k["days"])
            if exp_dt <= datetime.utcnow():
                c.rollback()
                return "expired", None
            p = P._free_profile(c, uid, k["buyer_id"], k["pin_profile_id"])
            if not p:
                c.rollback()
                return "nofree", None
            exp = exp_dt.strftime("%Y-%m-%d %H:%M:%S")
            c.execute("UPDATE cdk_keys SET status='used', profile_id=?, redeemed_at=?, expires_at=?, "
                      "tg_id=?, tg_name=? WHERE id=?", (p["id"], P._now(), exp, uid, uname, k["id"]))
            mail = c.execute("SELECT email FROM otp_mails WHERE id=?", (p["mail_id"],)).fetchone()
            c.commit()
            alert = ("\U0001F511 Netflix key REDEEMED (bot)\n"
                     f"Key: {P._fmt_key(code)}\nTime: {P._ist(P._now())}\n"
                     f"Buyer: {uname} (ID {uid})\n"
                     f"Profile: {p['profile']} ({mail['email'] if mail else '-'})\n"
                     f"Bought: {P._ist(k['bought_at']) if k['bought_at'] else 'not tracked'}"
                     f" (store user {k['buyer_id'] or '-'} {k['order_ref'] or ''})\n"
                     f"Plan: {k['days']} days - active till {P._ist(exp)}\n"
                     f"Note: {k['note'] or '-'}")
            state = "ok"
        else:
            if P._left_days(k["expires_at"]) < 0:
                c.rollback()
                return "expired", None
            if k["tg_id"] == uid:
                c.rollback()
                state = "again"
            elif k["tg_id"] is None and not k["device_hash"]:    # admin unbound it -> new owner
                c.execute("UPDATE cdk_keys SET tg_id=?, tg_name=? WHERE id=?", (uid, uname, k["id"]))
                c.commit()
                alert = (f"\U0001F501 Key {P._fmt_key(code)} re-bound to {uname} (ID {uid})")
                state = "ok"
            else:                                               # other Telegram user / old website key
                c.rollback()
                return "taken", None
    finally:
        c.close()
    if alert:
        P._notify_admin(alert)
    return state, _active_key(uid)


@_shop
def _otp(uid):
    """-> (state, data).  state: ok(code, link) | nokey | limit | wait(seconds) | nomail | err | empty"""
    c = P._conn()
    try:
        k = c.execute(_JOIN + " WHERE k.tg_id=? AND k.status='used' AND k.expires_at>? "
                              "ORDER BY k.redeemed_at DESC LIMIT 1", (uid, P._now())).fetchone()
        if not k:
            return "nokey", None
        if k["otp_used"] >= k["otp_limit"]:
            return "limit", None
        wait = P.OTP_COOLDOWN - (time.time() - k["last_otp_at"])
        if wait > 0:
            return "wait", int(wait) + 1
        c.execute("UPDATE cdk_keys SET last_otp_at=? WHERE id=?", (time.time(), k["id"]))
        c.commit()
        pwd = decrypt(k["pwd_enc"])
        if not pwd:
            return "nomail", None
        try:
            res = netflix_otp.fetch_netflix_mail(k["email"], pwd, k["imap_host"], k["shown"])
        except Exception as e:
            log.warning("OTP check failed for %s: %s", k["email"], type(e).__name__)
            return "err", None
        if not res:
            return "empty", None
        c.execute("UPDATE cdk_keys SET otp_used=otp_used+1 WHERE id=?", (k["id"],))
        c.commit()
        return "ok", res
    finally:
        c.close()


@_shop
def _keyrow(code):
    c = P._conn()
    try:
        r = c.execute("""SELECT k.*, p.profile, m.email FROM cdk_keys k
                         LEFT JOIN cdk_profiles p ON p.id=k.profile_id
                         LEFT JOIN otp_mails m ON m.id=p.mail_id WHERE k.code=?""", (code,)).fetchone()
        return dict(r) if r else None
    finally:
        c.close()


@_shop
def _setkey(code, sql):
    c = P._conn()
    try:
        n = c.execute(sql, (code,)).rowcount
        c.commit()
        return n
    finally:
        c.close()


# ----------------------------------------------------------------- Telegram handlers
async def _send_profile(msg, uid, edit=False):
    k = await asyncio.to_thread(_active_key, uid)
    if not k:
        text, kb = "You have no active key. Send your 12-character key.", None
    else:
        text, kb = profile_text(k), profile_kb()
    if edit:
        try:
            await msg.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
            return
        except Exception:
            pass          # "message is not modified" etc.
    await msg.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if await asyncio.to_thread(_active_key, uid):
        await _send_profile(update.message, uid)
    else:
        await update.message.reply_text("🎬 Send your 12-character Netflix key.\nExample: K7MQ-X2WD-9PHT")


async def cmd_profile(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await _send_profile(update.message, update.effective_user.id)


async def _do_otp(msg, uid):
    state, d = await asyncio.to_thread(_otp, uid)
    if state == "ok":
        txt = "✅ <b>Your Netflix code</b>\n\n"
        if d.get("code"):
            txt += f"<code>{esc(d['code'])}</code>"
        if d.get("link"):
            txt += ("\n" if d.get("code") else "") + f"{esc(d['link'])}"
        await msg.reply_text(txt, parse_mode=ParseMode.HTML,
                             reply_markup=InlineKeyboardMarkup([[B("🔑 Get OTP again", "otp", "success")]]))
        return
    text = {
        "nokey": "You have no active key. Send your 12-character key.",
        "limit": "OTP limit finished for this key.",
        "nomail": "Mail is not set up correctly. Try again later.",
        "err": "Could not check the mail right now. Try again in a minute.",
        "empty": (f"No new Netflix mail in the last {netflix_otp.MAX_AGE_MIN} min.\n"
                  "Ask Netflix to send the code first, then press again. (This try was not counted.)"),
        "wait": f"Please wait {d} seconds and press again.",
    }.get(state, "Something went wrong.")
    kb = InlineKeyboardMarkup([[B("🔑 Get OTP", "otp", "success")]]) if state in ("empty", "wait", "err") else None
    await msg.reply_text(text, reply_markup=kb)


async def cmd_otp(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await _do_otp(update.message, update.effective_user.id)


async def on_text(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    if _blocked(u.id):
        await update.message.reply_text("Too many wrong attempts. Try again in 10 minutes.")
        return
    code = _digits(update.message.text)
    if len(code) != 12:
        _fail(u.id)
        await update.message.reply_text("Key must be 12 characters. Example: K7MQ-X2WD-9PHT")
        return
    state, k = await asyncio.to_thread(_redeem, u.id, _name(u), code)
    if state in ("ok", "again"):
        head = "✅ Key redeemed. Your profile is ready.\n\n" if state == "ok" else ""
        await update.message.reply_text(head + profile_text(k), parse_mode=ParseMode.HTML,
                                        reply_markup=profile_kb())
        return
    if state in ("invalid", "taken"):
        _fail(u.id)
    await update.message.reply_text({
        "invalid": "❌ Invalid key.",
        "taken": "❌ This key is already redeemed by another account.",
        "expired": "❌ This key has expired. Days are counted from the purchase date.",
        "nofree": "No profile is free right now. Please try again later.",
    }.get(state, "Something went wrong."))


# ----------------------------------------------------------------- owner commands
@_shop
def _is_admin_id(uid):
    """Owner, or anyone added as an admin in the store bot."""
    if OWNER and uid == OWNER:
        return True
    try:
        c = tenancy.db.conn()
        try:
            return bool(c.execute("SELECT 1 FROM admins WHERE user_id=?", (uid,)).fetchone())
        finally:
            c.close()
    except Exception:
        return False


def _is_owner(update):
    """Name kept: now true for the owner AND the store admins."""
    return bool(update.effective_user) and _is_admin_id(update.effective_user.id)


async def cmd_keyinfo(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if not _is_owner(update):
        return
    code = _digits(" ".join(ctx.args))
    r = await asyncio.to_thread(_keyrow, code) if len(code) == 12 else None
    if not r:
        await update.message.reply_text("Usage: /keyinfo K7MQX2WD9PHT (key not found or wrong format)")
        return
    await update.message.reply_text(
        f"🔑 {P._fmt_key(r['code'])}\nStatus: {r['status']}\n"
        f"Bought: {P._ist(r['bought_at']) if r.get('bought_at') else '-'}"
        f" (store user {r.get('buyer_id') or '-'} {r.get('order_ref') or ''})\n"
        f"Redeemed by: {r.get('tg_name') or '-'} (ID {r.get('tg_id') or '-'})\n"
        f"Profile: {r.get('profile') or '-'} ({r.get('email') or '-'})\n"
        f"Redeemed: {P._ist(r['redeemed_at']) if r.get('redeemed_at') else '-'}\n"
        f"Expires: {P._ist(r['expires_at']) if r.get('expires_at') else '-'}\n"
        f"OTP: {r['otp_used']}/{r['otp_limit']}")


@_shop
def _generate(n, days, by):
    c = P._conn()
    try:
        return P.generate_keys(c, n, days, f"bot /genkey by {by}")
    finally:
        c.close()


async def cmd_genkey(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    """/genkey [count] [days]  -> fresh one-time keys (days start when the buyer redeems)."""
    if not _is_owner(update):
        return
    try:
        n = min(100, max(1, int(ctx.args[0]))) if ctx.args else 1
        days = min(365, max(1, int(ctx.args[1]))) if len(ctx.args) > 1 else P.DEFAULT_DAYS
    except ValueError:
        await update.message.reply_text("Usage: /genkey [how many] [days]\nExample: /genkey 5 30")
        return
    keys = await asyncio.to_thread(_generate, n, days, update.effective_user.id)
    await update.message.reply_text(f"🔑 <b>{len(keys)} key(s) · {days} days</b>\n\n"
                                    + "\n".join(f"<code>{k}</code>" for k in keys), parse_mode=ParseMode.HTML)


PAGE = 8


@_shop
def _record(page):
    """-> (text, has_next).  Newest redeems first, then a count of unused keys."""
    c = P._conn()
    try:
        now = P._now()
        n_new = c.execute("SELECT COUNT(*) FROM cdk_keys WHERE status='new'").fetchone()[0]
        n_act = c.execute("SELECT COUNT(*) FROM cdk_keys WHERE status='used' AND expires_at>?", (now,)).fetchone()[0]
        n_all = c.execute("SELECT COUNT(*) FROM cdk_keys WHERE status IN ('used','revoked') AND redeemed_at IS NOT NULL"
                          ).fetchone()[0]
        rows = c.execute("""SELECT k.*, p.profile, m.email FROM cdk_keys k
                            LEFT JOIN cdk_profiles p ON p.id=k.profile_id LEFT JOIN otp_mails m ON m.id=p.mail_id
                            WHERE k.redeemed_at IS NOT NULL ORDER BY k.redeemed_at DESC LIMIT ? OFFSET ?""",
                         (PAGE + 1, page * PAGE)).fetchall()
    finally:
        c.close()
    out = [f"📋 <b>Key record</b>  ·  unused {n_new}  ·  active {n_act}  ·  redeemed {n_all}\n"]
    for r in rows[:PAGE]:
        state = ("revoked" if r["status"] == "revoked" else "active" if (r["expires_at"] or "") > now else "expired")
        out.append(f"🔑 <code>{P._fmt_key(r['code'])}</code> · {state}\n"
                   f"👤 {esc(r['tg_name'])} (<code>{esc(r['tg_id'])}</code>)\n"
                   f"🎬 {esc(r['profile'])} ({esc(r['email'])})\n"
                   f"🕒 {esc(P._ist(r['redeemed_at']))} → {esc(P._ist(r['expires_at'])[:11])}"
                   + (f"\n🛒 bought {esc(P._ist(r['bought_at']))} · store user <code>{esc(r['buyer_id'])}</code> {esc(r['order_ref'] or '')}"
                      if r["bought_at"] else ""))
    if not rows:
        out.append("No key redeemed yet.")
    return "\n\n".join(out), len(rows) > PAGE


async def _show_record(msg, page, edit=False):
    text, more = await asyncio.to_thread(_record, page)
    nav = []
    if page > 0:
        nav.append(B("⬅️ Newer", f"kp:{page - 1}"))
    if more:
        nav.append(B("Older ➡️", f"kp:{page + 1}"))
    kb = InlineKeyboardMarkup([nav]) if nav else None
    if edit:
        try:
            await msg.edit_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)
            return
        except Exception:
            return
    await msg.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=kb)


async def cmd_keys(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    if _is_owner(update):
        await _show_record(update.message, 0)


async def _confirm(update, ctx, prefix, verb):
    if not _is_owner(update):
        return
    code = _digits(" ".join(ctx.args))
    if len(code) != 12:
        await update.message.reply_text(f"Usage: /{verb} K7MQX2WD9PHT")
        return
    await update.message.reply_text(
        f"{verb.capitalize()} key {P._fmt_key(code)}?",
        reply_markup=InlineKeyboardMarkup([[B(f"🛑 Yes, {verb}", f"{prefix}:{code}", "danger"),
                                            B("Cancel", "x", "success")]]))


async def cmd_revoke(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await _confirm(update, ctx, "rv", "revoke")


async def cmd_unbind(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    await _confirm(update, ctx, "ub", "unbind")


async def on_button(update: Update, ctx: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    uid = q.from_user.id
    data = q.data or ""
    await q.answer()
    if data == "profile":
        await _send_profile(q.message, uid, edit=True)
    elif data == "otp":
        await _do_otp(q.message, uid)
    elif data == "x":
        await q.message.edit_text("Cancelled.")
    elif data.startswith("kp:") and _is_admin_id(uid):
        try:
            await _show_record(q.message, max(0, int(data[3:])), edit=True)
        except ValueError:
            pass
    elif data[:3] in ("rv:", "ub:") and _is_admin_id(uid):
        code = data[3:]
        if data.startswith("rv:"):
            n = await asyncio.to_thread(_setkey, code, "UPDATE cdk_keys SET status='revoked' WHERE code=?")
            await q.message.edit_text("🛑 Key revoked." if n else "Key not found.")
        else:
            n = await asyncio.to_thread(
                _setkey, code, "UPDATE cdk_keys SET device_hash=NULL, tg_id=NULL, tg_name=NULL WHERE code=?")
            await q.message.edit_text("🔓 Unbound. The next Telegram user who sends this key gets it."
                                      if n else "Key not found.")


async def on_error(update, ctx: ContextTypes.DEFAULT_TYPE):
    log.error("cdk_bot handler error: %r", ctx.error, exc_info=ctx.error)
    try:
        if getattr(update, "effective_message", None):
            await update.effective_message.reply_text("Something went wrong. Please try again in a minute.")
    except Exception:
        pass


# ----------------------------------------------------------------- runner
def _run():
    asyncio.set_event_loop(asyncio.new_event_loop())
    app = Application.builder().token(TOKEN).build()
    private = filters.ChatType.PRIVATE
    app.add_handler(CommandHandler("start", cmd_start, filters=private))
    app.add_handler(CommandHandler("myprofile", cmd_profile, filters=private))
    app.add_handler(CommandHandler("otp", cmd_otp, filters=private))
    app.add_handler(CommandHandler("keyinfo", cmd_keyinfo, filters=private))
    app.add_handler(CommandHandler("genkey", cmd_genkey, filters=private))
    app.add_handler(CommandHandler("keys", cmd_keys, filters=private))
    app.add_handler(CommandHandler("revoke", cmd_revoke, filters=private))
    app.add_handler(CommandHandler("unbind", cmd_unbind, filters=private))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_error_handler(on_error)
    app.add_handler(MessageHandler(private & filters.TEXT & ~filters.COMMAND, on_text))
    log.info("CDK bot started")
    app.run_polling(stop_signals=None, close_loop=False, bootstrap_retries=-1)


def start():
    """Call once from run.py (same pattern as marketing_bot.start())."""
    if not TOKEN:
        log.warning("CDK_BOT_TOKEN not set - CDK bot is off")
        return
    if TOKEN == os.getenv("BOT_TOKEN", "").strip():
        log.error("CDK_BOT_TOKEN must be a different bot than BOT_TOKEN - CDK bot is off")
        return
    threading.Thread(target=_run, daemon=True, name="cdk_bot").start()
