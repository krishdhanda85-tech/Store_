"""Supplier offers - Telegram bot side (bottom menu button "Supplier").

A person taps Supplier -> registers once (name + contact) -> sends offers (product + his rate).
The offer goes ONLY to the shop admins (Telegram message + the website page "Supplier offers").
The admin decides; the supplier is told "accepted" or "rejected" in the bot. Only the MAIN shop's bot has this menu.
All texts are English (like growth_bot.py).
"""
import logging

import market

log = logging.getLogger(__name__)

PAGE_SIZE = 8


def _B():
    import bot          # imported lazily: bot.py imports this module
    return bot


def enabled():
    """Only the main shop's bot offers the Supplier menu."""
    try:
        import tenancy
        return bool(tenancy.cur().is_main)
    except Exception:
        return False


def _cancel():
    B = _B()
    return [B.Btn("✖️ Cancel", callback_data="mk:home", style="danger")]


def _back_row():
    B = _B()
    return [B.Btn("⬅️ Supplier menu", callback_data="mk:home", style="primary")]


def _skip_row():
    B = _B()
    return [B.Btn("⏭ Skip", callback_data="mk:skip", style="primary")]


# ---------------------------------------------------------------- views
def home_view(user):
    B = _B()
    db = B.db
    if not enabled():
        return "This menu is not available here.", B.Markup([B.main_menu_row(B.lang(user.id))])
    s = market.get_supplier(db, user.id)
    if not s:
        text = ("🏭 <b>Supplier</b>\n\nAre you a supplier? Send us your product and your rate. "
                "The shop owner reviews it and, if it fits, adds it to the shop and contacts you.\n\n"
                "Your offers are seen by the shop owner only.")
        return text, B.Markup([[B.Btn("➕ Become a supplier", callback_data="mk:reg", style="success")],
                               B.main_menu_row(B.lang(user.id))])
    if s["status"] != "active":
        return "🏭 <b>Supplier</b>\n\n⛔ Your supplier account is blocked. Please contact support.", \
            B.Markup([B.main_menu_row(B.lang(user.id))])
    n = market.supplier_counts(db, user.id)
    text = (f"🏭 <b>Supplier: {B.esc(s['name'])}</b>\n"
            f"📞 Contact: {B.esc(s['contact'] or '-')}\n\n"
            f"📨 Offers sent: <b>{n['n']}</b>  ·  ⏳ Waiting: <b>{n['pending']}</b>  ·  "
            f"✅ Accepted: <b>{n['added']}</b>  ·  ❌ Rejected: <b>{n['rejected']}</b>")
    rows = [[B.Btn("➕ Send product & rate", callback_data="mk:add", style="success")],
            [B.Btn("📦 My offers", callback_data="mk:my:0", style="primary"),
             B.Btn("✏️ Edit profile", callback_data="mk:reg", style="primary")],
            B.main_menu_row(B.lang(user.id))]
    return text, B.Markup(rows)


def _status_label(o):
    return {"pending": "⏳ Waiting for the shop owner", "added": "✅ Accepted", "rejected": "❌ Rejected"}.get(o["status"], o["status"])


def list_view(uid, page):
    B = _B()
    items = market.my_offers(B.db, uid)
    pages = max(1, (len(items) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = max(0, min(page, pages - 1))
    chunk = items[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    if not items:
        return "📦 <b>My offers</b>\n\nYou have not sent any offer yet.", B.Markup(
            [[B.Btn("➕ Send product & rate", callback_data="mk:add", style="success")], _back_row()])
    icon = {"pending": "⏳", "added": "✅", "rejected": "❌"}
    rows = [[B.Btn(f"{icon.get(o['status'], '')} {o['name'][:26]} · {market.fmt_rate(o['rate'])}", callback_data=f"mk:p:{o['id']}")]
            for o in chunk]
    nav = []
    if page > 0:
        nav.append(B.Btn("◀️", callback_data=f"mk:my:{page - 1}"))
    if page < pages - 1:
        nav.append(B.Btn("▶️", callback_data=f"mk:my:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append(_back_row())
    return f"📦 <b>My offers</b> ({len(items)})  ·  page {page + 1}/{pages}", B.Markup(rows)


def offer_view(uid, oid):
    B = _B()
    o = market.get_my_offer(B.db, uid, oid)
    if not o:
        return None
    text = (f"📦 <b>{B.esc(o['name'])}</b>\n"
            f"🏷 Category: {B.esc(o['category'] or '-')}\n"
            f"💰 Your rate: <b>{market.fmt_rate(o['rate'])}</b>\n"
            f"📊 Stock: {market.stock_text(o['stock'])}\n"
            f"📌 Status: {_status_label(o)}")
    if o["description"]:
        text += f"\n\n{B.esc(o['description'])}"
    if o["status"] == "rejected" and o["note"]:
        text += f"\n\n💬 Reason: {B.esc(o['note'])}"
    rows = []
    if o["status"] == "pending":
        rows.append([B.Btn("💰 Change rate", callback_data=f"mk:rate:{oid}", style="primary"),
                     B.Btn("📊 Change stock", callback_data=f"mk:stk:{oid}", style="primary")])
        rows.append([B.Btn("🗑 Withdraw offer", callback_data=f"mk:del:{oid}", style="danger")])
    rows.append([B.Btn("⬅️ My offers", callback_data="mk:my:0", style="primary")])
    return text, B.Markup(rows)


# ---------------------------------------------------------------- prompts
async def _ask(update, text, rows):
    B = _B()
    await B.respond(update, text, B.Markup(rows))


async def _ask_contact(update, context, name):
    B = _B()
    context.user_data["await"] = {"type": "mk_contact", "name": name}
    rows = []
    u = update.effective_user
    if u.username:
        rows.append([B.Btn(f"Use @{u.username}", callback_data="mk:cuser", style="success")])
    rows.append(_cancel())
    await _ask(update, "📞 <b>Contact</b>\n\nSend the contact the shop owner should use to reach you: your @telegram "
                       "username, a t.me link or a WhatsApp number (with country code).", rows)


async def _ask_step(update, context, st):
    kind = st["type"]
    context.user_data["await"] = st
    if kind == "mk_pname":
        await _ask(update, "➕ <b>New offer</b> · step 1/5\n\nSend the <b>product name</b>.\nExample: <i>Netflix Premium 1 month</i>", [_cancel()])
    elif kind == "mk_pcat":
        await _ask(update, "Step 2/5 · Send the <b>category</b> (e.g. Streaming, Gaming, Software).", [_skip_row(), _cancel()])
    elif kind == "mk_prate":
        await _ask(update, "Step 3/5 · Send your <b>rate</b> (price per piece in USD), numbers only.\nExample: <i>2.5</i>", [_cancel()])
    elif kind == "mk_pstock":
        await _ask(update, "Step 4/5 · How many pieces can you supply? Send a number, or <b>Skip</b>.", [_skip_row(), _cancel()])
    elif kind == "mk_pdesc":
        await _ask(update, "Step 5/5 · Send a short <b>description</b> (delivery time, warranty, details) or <b>Skip</b>.",
                   [_skip_row(), _cancel()])


# ---------------------------------------------------------------- callbacks
async def _show_home(update, context):
    B = _B()
    B.clear_await(context)
    text, markup = home_view(update.effective_user)
    await B.respond(update, text, markup)


async def cb(update, context, arg):
    B = _B()
    q = update.callback_query
    uid = q.from_user.id
    parts = (arg or "").split(":")
    act = parts[0]
    await q.answer()
    if not enabled():
        return
    db = B.db

    if act in ("", "home"):
        await _show_home(update, context)
        return

    s = market.get_supplier(db, uid)
    if act == "reg":
        if s and s["status"] != "active":
            await _show_home(update, context)
            return
        B.clear_await(context)
        context.user_data["await"] = {"type": "mk_name"}
        await _ask(update, "🏭 <b>Supplier profile</b>\n\nSend your <b>supplier / shop name</b>.", [_cancel()])
        return
    if act == "cuser":
        st = context.user_data.get("await") or {}
        if st.get("type") == "mk_contact" and q.from_user.username:
            await _finish_profile(update, context, st["name"], "@" + q.from_user.username)
        return
    if not s or s["status"] != "active":
        await _show_home(update, context)
        return

    num = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
    if act == "add":
        if market.open_count(db, uid) >= market.max_open(db):
            await B.respond(update, f"⚠️ You already have {market.max_open(db)} offers waiting. "
                                    "Please wait for the shop owner to answer them.", B.Markup([_back_row()]))
            return
        B.clear_await(context)
        await _ask_step(update, context, {"type": "mk_pname"})
    elif act == "skip":
        st = context.user_data.get("await") or {}
        if st.get("type") in ("mk_pcat", "mk_pstock", "mk_pdesc"):
            await _step(update, context, st, "")
    elif act == "my":
        B.clear_await(context)
        text, markup = list_view(uid, num or 0)
        await B.respond(update, text, markup)
    elif act == "p" and num is not None:
        B.clear_await(context)
        view = offer_view(uid, num)
        if view:
            await B.respond(update, *view)
    elif act in ("rate", "stk") and num is not None:
        o = market.get_my_offer(db, uid, num)
        if not o or o["status"] != "pending":
            return
        B.clear_await(context)
        context.user_data["await"] = {"type": "mk_erate" if act == "rate" else "mk_estock", "oid": num}
        msg = ("💰 Send the new <b>rate</b> (numbers only)." if act == "rate"
               else "📊 Send the new <b>stock</b> number, or <b>-</b> to clear it.")
        await _ask(update, msg, [[B.Btn("✖️ Cancel", callback_data=f"mk:p:{num}", style="danger")]])
    elif act == "del" and num is not None:
        await B.respond(update, "🗑 Withdraw this offer? The shop owner will no longer see it.", B.Markup([[
            B.Btn("✅ Yes, withdraw", callback_data=f"mk:delok:{num}", style="danger"),
            B.Btn("↩️ No", callback_data=f"mk:p:{num}", style="primary")]]))
    elif act == "delok" and num is not None:
        market.delete_my_offer(db, uid, num)
        text, markup = list_view(uid, 0)
        await B.respond(update, "🗑 Offer withdrawn.\n\n" + text, markup)


# ---------------------------------------------------------------- typed answers
async def _finish_profile(update, context, name, contact):
    B = _B()
    u = update.effective_user
    market.save_supplier(B.db, u.id, u.username or "", name, contact)
    B.clear_await(context)
    text, markup = home_view(u)
    await B.respond(update, "✅ Supplier profile saved.\n\n" + text, markup)


async def _notify_admins(context, text):
    B = _B()
    try:
        ids = B.admin_ids()
    except Exception:
        return
    for aid in ids:
        try:
            await context.bot.send_message(aid, text, parse_mode=B.HTML)
        except Exception:
            pass


async def text(update, context, st):
    await _step(update, context, st, (update.message.text or "").strip())


async def _step(update, context, st, value):
    B = _B()
    db = B.db
    u = update.effective_user
    kind = st["type"]
    msg = update.effective_message

    async def bad(m):
        await msg.reply_text("❌ " + m, parse_mode=B.HTML)

    if kind == "mk_name":
        if not 2 <= len(value) <= 60:
            return await bad("Name must be 2-60 characters. Try again.")
        return await _ask_contact(update, context, value)
    if kind == "mk_contact":
        if not 3 <= len(value) <= 100:
            return await bad("Contact must be 3-100 characters. Try again.")
        return await _finish_profile(update, context, st["name"], value)

    s = market.get_supplier(db, u.id)
    if not s or s["status"] != "active":
        B.clear_await(context)
        return await bad("Your supplier account is not active.")

    if kind == "mk_pname":
        if not 2 <= len(value) <= market.MAX_NAME:
            return await bad(f"Product name must be 2-{market.MAX_NAME} characters. Try again.")
        return await _ask_step(update, context, {"type": "mk_pcat", "name": value})
    if kind == "mk_pcat":
        if len(value) > market.MAX_CAT:
            return await bad(f"Category is too long (max {market.MAX_CAT}).")
        return await _ask_step(update, context, {**st, "type": "mk_prate", "category": value})
    if kind == "mk_prate":
        r = market.parse_rate(value)
        if r is None:
            return await bad("Send a valid rate, numbers only. Example: <i>2.5</i>")
        return await _ask_step(update, context, {**st, "type": "mk_pstock", "rate": r})
    if kind == "mk_pstock":
        stock = None
        if value:
            if not value.isdigit() or int(value) > 10_000_000:
                return await bad("Send a whole number, or press Skip.")
            stock = int(value)
        return await _ask_step(update, context, {**st, "type": "mk_pdesc", "stock": stock})
    if kind == "mk_pdesc":
        if len(value) > market.MAX_DESC:
            return await bad(f"Description is too long (max {market.MAX_DESC} characters).")
        if market.open_count(db, u.id) >= market.max_open(db):
            B.clear_await(context)
            return await bad("You have too many offers waiting.")
        oid = market.add_offer(db, u.id, st["name"], st.get("category", ""), st["rate"], st.get("stock"), value)
        B.clear_await(context)
        view = offer_view(u.id, oid)
        await B.respond(update, "✅ <b>Offer sent to the shop owner.</b> You will get a message here when it is "
                                "accepted or rejected.\n\n" + view[0], view[1])
        await _notify_admins(context,
                             f"🏭 <b>New supplier offer</b>\n\n📦 <b>{B.esc(st['name'])}</b>\n"
                             f"🏷 {B.esc(st.get('category') or '-')}\n💰 Rate: <b>{market.fmt_rate(st['rate'])}</b>\n"
                             f"📊 Stock: {market.stock_text(st.get('stock'))}\n"
                             + (f"📝 {B.esc(value)}\n" if value else "")
                             + f"\n👤 {B.esc(s['name'])} · {B.esc(s['contact'] or '-')}"
                             + (f" (@{B.esc(u.username)})" if u.username else "")
                             + "\n\nOpen the website → <b>Supplier offers</b> to add it to your shop or reject it.")
        return
    if kind in ("mk_erate", "mk_estock"):
        oid = int(st["oid"])
        o = market.get_my_offer(db, u.id, oid)
        if not o or o["status"] != "pending":
            B.clear_await(context)
            return
        if kind == "mk_erate":
            r = market.parse_rate(value)
            if r is None:
                return await bad("Send a valid rate, numbers only.")
            market.update_my_offer(db, u.id, oid, rate=r)
        else:
            if value == "-":
                market.update_my_offer(db, u.id, oid, stock=None)
            elif value.isdigit() and int(value) <= 10_000_000:
                market.update_my_offer(db, u.id, oid, stock=int(value))
            else:
                return await bad("Send a whole number, or - to clear it.")
        B.clear_await(context)
        view = offer_view(u.id, oid)
        if view:
            await B.respond(update, "✅ Saved.\n\n" + view[0], view[1])
