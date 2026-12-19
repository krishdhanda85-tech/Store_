"""Admin panel inside the bot (/admin). Owner-only parts: admins list and ownership transfer."""
import asyncio
import html

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from . import config as cfg
from . import database as d
from .i18n import lang as user_lang, tr
from .ui import EMO, EM_IDS, ClearState, IsAdmin, btn, e, edit, ikb, load_emojis
from .user import stock_count

router = Router()
router.callback_query.middleware(ClearState())
router.message.filter(IsAdmin())
router.callback_query.filter(IsAdmin())

SETTINGS = {"welcome_text": "Welcome text ({name} = username)", "welcome_photo": "Welcome photo",
            "support_username": "Support username (e.g. @yourname)",
            "pay_tron": "USDT TRON (TRC20) address / details", "pay_ton": "USDT TON address / details",
            "pay_bep20": "USDT BEP20 address / details (manual mode)",
            "support_url": "Support link (optional, instead of username)", "misc_text": "Misc screen text"}
BACK = [btn("Back", "a_home", "back")]


class ProdDesc(StatesGroup): text = State()
class AddCat(StatesGroup): name = State()
class AddProd(StatesGroup): name = State(); price = State()
class AddStock(StatesGroup): data = State()
class Bal(StatesGroup): uid = State(); amount = State()
class Bcast(StatesGroup): text = State()
class SetVal(StatesGroup): val = State()
class Emo(StatesGroup): wait = State()
class AddAdm(StatesGroup): uid = State()
class Xfer(StatesGroup): uid = State()


async def panel(uid):
    rows = [[btn("Categories", "a_cats"), btn("Products", "a_prods")],
            [btn("Add stock", "a_stockmenu"), btn("Stock overview", "a_stockview")],
            [btn("Add balance", "a_bal"), btn("Pending top-ups", "a_pend")],
            [btn("Broadcast", "a_bc"), btn("Settings", "a_set")],
            [btn("Premium emojis", "a_emo"), btn("Payment status", "a_paystat")]]
    if uid == await d.owner_id():
        rows.append([btn("Admins", "a_adms"), btn("Transfer ownership", "a_xfer")])
    rows.append([btn("Back", "home", "back")])
    return "<b>Admin Panel</b>", ikb(rows)


@router.message(Command("admin"))
async def a_cmd(m: Message, state: FSMContext):
    await state.clear()
    t, k = await panel(m.from_user.id)
    await m.answer(t, reply_markup=k)


@router.callback_query(F.data == "a_home")
async def a_home(cb: CallbackQuery):
    t, k = await panel(cb.from_user.id)
    await edit(cb, t, k)


# ---------- categories ----------
@router.callback_query(F.data == "a_cats")
async def a_cats(cb: CallbackQuery):
    rows = [[btn(f"🗑 {c['name']}", f"a_dcat:{c['id']}"), btn("Emoji ✔" if c["emoji_id"] else "Emoji", f"a_ce:{c['id']}")]
            for c in await d.fetch("SELECT * FROM categories")]
    rows += [[btn("Add category", "a_acat", "ok")], BACK]
    await edit(cb, "<b>Categories</b> (🗑 = delete)", ikb(rows))


@router.callback_query(F.data == "a_acat")
async def a_acat(cb: CallbackQuery, state: FSMContext):
    await state.set_state(AddCat.name)
    await cb.message.answer("Send category name:")
    await cb.answer()


@router.message(AddCat.name)
async def a_acat_n(m: Message, state: FSMContext):
    await state.clear()
    await d.run("INSERT INTO categories(name) VALUES(?)", m.text)
    await m.answer("Category added. Set its premium emoji from /admin → Categories. /admin")


@router.callback_query(F.data.startswith("a_dcat:"))
async def a_dcat(cb: CallbackQuery):
    cid = int(cb.data.split(":")[1])
    for p in await d.fetch("SELECT id FROM products WHERE cat_id=?", cid):
        await d.run("DELETE FROM stock WHERE product_id=?", p[0])
    await d.run("DELETE FROM products WHERE cat_id=?", cid)
    await d.run("DELETE FROM categories WHERE id=?", cid)
    await cb.answer("Deleted")
    await a_cats(cb)


# ---------- products ----------
@router.callback_query(F.data == "a_prods")
async def a_prods(cb: CallbackQuery):
    rows = []
    for p in await d.fetch("SELECT * FROM products"):
        rows.append([btn(f"🗑 {p['name']} ({p['price']})", f"a_dprod:{p['id']}")])
        rows.append([btn("Emoji ✔" if p["emoji_id"] else "Emoji", f"a_pe:{p['id']}"),
                     btn("Description ✔" if p["description"] else "Description", f"a_pdesc:{p['id']}")])
    rows += [[btn("Add product", "a_aprod", "ok")], BACK]
    await edit(cb, "<b>Products</b> (🗑 = delete)", ikb(rows))


@router.callback_query(F.data.startswith("a_pdesc:"))
async def a_pdesc(cb: CallbackQuery, state: FSMContext):
    pid = int(cb.data.split(":")[1])
    p = await d.one("SELECT description FROM products WHERE id=?", pid)
    await state.set_state(ProdDesc.text)
    await state.update_data(pid=pid)
    cur = html.escape((p["description"] or "")[:300]) if p else ""
    await cb.message.answer(f"Current: <code>{cur or '-'}</code>\n\nSend the product description (text, bold/italic and "
                            f"premium emojis are kept). Send <code>-</code> to remove it.")
    await cb.answer()


@router.message(ProdDesc.text)
async def a_pdesc_s(m: Message, state: FSMContext):
    pid = (await state.get_data())["pid"]
    if not m.text:
        return await m.answer("Send text.")
    if m.text.strip().lower() == "skip":
        await state.clear()
        return await m.answer("Skipped. Add stock from /admin → Add stock.")
    val = "" if m.text.strip() == "-" else (m.html_text or "")
    if len(val) > 800:
        return await m.answer("Too long (max 800 characters). Send a shorter one.")
    await state.clear()
    await d.run("UPDATE products SET description=? WHERE id=?", val, pid)
    await m.answer("Description saved. /admin")


@router.callback_query(F.data.startswith("a_dprod:"))
async def a_dprod(cb: CallbackQuery):
    pid = int(cb.data.split(":")[1])
    await d.run("DELETE FROM stock WHERE product_id=?", pid)
    await d.run("DELETE FROM products WHERE id=?", pid)
    await cb.answer("Deleted")
    await a_prods(cb)


@router.callback_query(F.data == "a_aprod")
async def a_aprod(cb: CallbackQuery):
    rows = [[btn(c["name"], f"a_apc:{c['id']}")] for c in await d.fetch("SELECT * FROM categories")]
    await edit(cb, "Choose category for the new product:" if rows else "Add a category first.", ikb(rows + [BACK]))


@router.callback_query(F.data.startswith("a_apc:"))
async def a_apc(cb: CallbackQuery, state: FSMContext):
    await state.set_state(AddProd.name)
    await state.update_data(cat=int(cb.data.split(":")[1]))
    await cb.message.answer("Send product name:")
    await cb.answer()


@router.message(AddProd.name)
async def a_ap_n(m: Message, state: FSMContext):
    await state.update_data(name=m.text)
    await state.set_state(AddProd.price)
    await m.answer("Send price in USDT (e.g. 5.70):")


@router.message(AddProd.price)
async def a_ap_p(m: Message, state: FSMContext):
    try:
        price = float((m.text or "").replace(",", "."))
    except Exception:
        return await m.answer("Send a valid number.")
    data = await state.get_data()
    await state.clear()
    pid = await d.run("INSERT INTO products(cat_id,name,price) VALUES(?,?,?)", data["cat"], data["name"], price)
    await state.set_state(Emo.wait)
    await state.update_data(key=f"prod:{pid}", newprod=True)
    await m.answer("Product added. Step 1/2: send ONE premium emoji for it "
                   "(or send <code>skip</code> to leave it without).")


# ---------- stock ----------
@router.callback_query(F.data == "a_stockmenu")
async def a_stockmenu(cb: CallbackQuery):
    rows = [[btn(p["name"], f"a_stk:{p['id']}")] for p in await d.fetch("SELECT * FROM products")]
    await edit(cb, "Choose product to add stock:", ikb(rows + [BACK]))


@router.callback_query(F.data.startswith("a_stk:"))
async def a_stk(cb: CallbackQuery, state: FSMContext):
    await state.set_state(AddStock.data)
    await state.update_data(pid=int(cb.data.split(":")[1]))
    await cb.message.answer("Send stock items, <b>one per line</b> (e.g. email:pass:2fa):")
    await cb.answer()


@router.message(AddStock.data)
async def a_stk_d(m: Message, state: FSMContext):
    pid = (await state.get_data())["pid"]
    await state.clear()
    lines = [x.strip() for x in (m.text or "").splitlines() if x.strip()]
    for ln in lines:
        await d.db.execute("INSERT INTO stock(product_id,data) VALUES(?,?)", (pid, ln))
    await d.db.commit()
    await m.answer(f"{e('ok')} Added: {len(lines)}\n{e('stock')} In stock: {await stock_count(pid)}")


@router.callback_query(F.data == "a_stockview")
async def a_stockview(cb: CallbackQuery):
    rows = await d.fetch("SELECT * FROM products")
    lines = [f"{html.escape(p['name'])} · {p['price']:.2f} USDT · {await stock_count(p['id'])} pcs" for p in rows]
    await edit(cb, f"{e('stock')} <b>In stock</b>\n\n" + ("\n".join(lines) or "-"), ikb([BACK]))


# ---------- balance ----------
@router.callback_query(F.data == "a_bal")
async def a_bal(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Bal.uid)
    await cb.message.answer("Send user ID:")
    await cb.answer()


@router.message(Bal.uid)
async def a_bal_u(m: Message, state: FSMContext):
    if not (m.text or "").strip().isdigit() or not await d.one("SELECT 1 FROM users WHERE id=?", int(m.text)):
        return await m.answer("User not found. Send numeric user ID.")
    await state.update_data(uid=int(m.text))
    await state.set_state(Bal.amount)
    await m.answer("Amount in USDT (negative to deduct):")


@router.message(Bal.amount)
async def a_bal_a(m: Message, state: FSMContext, bot: Bot):
    try:
        amt = float((m.text or "").replace(",", "."))
    except Exception:
        return await m.answer("Invalid number.")
    uid = (await state.get_data())["uid"]
    await state.clear()
    await d.run("UPDATE users SET balance=balance+?, topups=topups+? WHERE id=?", amt, max(amt, 0), uid)
    await m.answer("Done.")
    try:
        await bot.send_message(uid, f"{e('money')} " + tr(await user_lang(uid), "bal_upd", amt=f"{amt:+.2f}"))
    except Exception:
        pass


# ---------- manual top-ups (RUB / when auto is off) ----------
async def tp_decide(cb: CallbackQuery, bot: Bot, ok: bool):
    tid = int(cb.data.split(":")[1])
    async with d.LOCK:
        t = await d.one("SELECT * FROM topups WHERE id=?", tid)
        if not t or t["status"] != "pending":
            return await cb.answer("Already handled", show_alert=True)
        await d.run("UPDATE topups SET status=? WHERE id=?", "approved" if ok else "rejected", tid)
        if ok:
            await d.run("UPDATE users SET balance=balance+?, topups=topups+? WHERE id=?", t["amount"], t["amount"], t["user_id"])
    await cb.answer("Approved" if ok else "Rejected")
    try:
        await cb.message.edit_text(cb.message.html_text + f"\n\n<b>{'APPROVED' if ok else 'REJECTED'}</b>")
    except Exception:
        pass
    try:
        lg = await user_lang(t["user_id"])
        await bot.send_message(t["user_id"], f"{e('ok')} " + tr(lg, "tp_ok", amt=t["amount"]) if ok
                               else tr(lg, "tp_no", amt=t["amount"]))
    except Exception:
        pass


@router.callback_query(F.data.startswith("a_tpok:"))
async def a_tpok(cb: CallbackQuery, bot: Bot):
    await tp_decide(cb, bot, True)


@router.callback_query(F.data.startswith("a_tpno:"))
async def a_tpno(cb: CallbackQuery, bot: Bot):
    await tp_decide(cb, bot, False)


@router.callback_query(F.data == "a_pend")
async def a_pend(cb: CallbackQuery):
    rows = await d.fetch("SELECT * FROM topups WHERE status='pending'")
    await cb.answer()
    if not rows:
        return await cb.message.answer("No pending top-ups.")
    for t in rows:
        await cb.message.answer(f"<b>Top-up #{t['id']}</b>\nUser: <code>{t['user_id']}</code>\n{t['amount']} USDT · {t['method']}\n"
                                f"Proof: {html.escape(t['proof'][:200])}",
                                reply_markup=ikb([[btn("Approve", f"a_tpok:{t['id']}", "ok"), btn("Reject", f"a_tpno:{t['id']}", "back")]]))


@router.callback_query(F.data == "a_paystat")
async def a_paystat(cb: CallbackQuery):
    pend = {r[0]: r[1] for r in await d.fetch("SELECT method, COUNT(*) FROM invoices WHERE status='pending' GROUP BY method")}
    ok = lambda b: "✅ ON (auto)" if b else "❌ OFF (manual approval)"
    txt = (f"<b>Payment status</b>\n\nUSDT TRON: {ok(cfg.AUTO['tron'])}\nUSDT BEP20: {ok(cfg.AUTO['bep20'])}\n"
           f"USDT TON: manual approval\n\nPending invoices: TRON {pend.get('tron', 0)} · BEP20 {pend.get('bep20', 0)}\n"
           f"Last BSC block: {await d.get('bsc_last', '-')}\nInvoice validity: {cfg.INVOICE_MINUTES} min · poll: {cfg.POLL_SECONDS}s")
    await edit(cb, txt, ikb([BACK]))


# ---------- broadcast ----------
@router.callback_query(F.data == "a_bc")
async def a_bc(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Bcast.text)
    await cb.message.answer("Send the message to broadcast (text/photo):")
    await cb.answer()


@router.message(Bcast.text)
async def a_bc_s(m: Message, state: FSMContext):
    await state.clear()
    ok = bad = 0
    for u in await d.fetch("SELECT id FROM users"):
        try:
            await m.copy_to(u[0])
            ok += 1
        except Exception:
            bad += 1
        await asyncio.sleep(0.05)
    await m.answer(f"Broadcast done. Sent: {ok}, failed: {bad}")


# ---------- settings ----------
@router.callback_query(F.data == "a_set")
async def a_set(cb: CallbackQuery):
    rows = [[btn(v, f"a_sv:{k}")] for k, v in SETTINGS.items()]
    await edit(cb, "<b>Settings</b>", ikb(rows + [BACK]))


@router.callback_query(F.data.startswith("a_sv:"))
async def a_sv(cb: CallbackQuery, state: FSMContext):
    k = cb.data[5:]
    await state.set_state(SetVal.val)
    await state.update_data(key=k)
    cur = await d.get(k)
    await cb.message.answer(f"<b>{SETTINGS[k]}</b>\nCurrent: <code>{html.escape(cur[:300]) or '-'}</code>\n\n"
                            f"Send new value{' (photo)' if k == 'welcome_photo' else ''}. Premium emojis are kept. "
                            f"Send <code>-</code> to clear.")
    await cb.answer()


@router.message(SetVal.val)
async def a_sv_s(m: Message, state: FSMContext):
    k = (await state.get_data())["key"]
    if k == "welcome_photo":
        val = m.photo[-1].file_id if m.photo else ("" if (m.text or "") == "-" else None)
        if val is None:
            return await m.answer("Send a photo.")
    else:
        val = "" if (m.text or "") == "-" else (m.html_text or "")
    await state.clear()
    await d.put(k, val)
    await m.answer("Saved. /admin")


# ---------- premium emojis ----------
@router.callback_query(F.data == "a_emo")
async def a_emo(cb: CallbackQuery):
    rows = [[btn(f"{k} {'✔' if k in EM_IDS else ''}", f"a_ev:{k}")] for k in EMO]
    await edit(cb, "<b>Premium emojis</b>\nPick a slot, then send ONE premium emoji.\n"
                   "(Categories/products: set from their own lists. Works only if the bot owner has Telegram Premium.)",
               ikb(rows + [BACK]))


@router.callback_query(F.data.startswith("a_ev:"))
async def a_ev(cb: CallbackQuery, state: FSMContext):
    await state.set_state(Emo.wait)
    await state.update_data(key=cb.data[5:])
    await cb.message.answer("Send one premium emoji now (or <code>reset</code> to remove).")
    await cb.answer()


@router.callback_query(F.data.startswith(("a_ce:", "a_pe:")))
async def a_item_emoji(cb: CallbackQuery, state: FSMContext):
    kind = "cat" if cb.data.startswith("a_ce:") else "prod"
    await state.set_state(Emo.wait)
    await state.update_data(key=f"{kind}:{cb.data.split(':')[1]}")
    await cb.message.answer("Send one premium emoji for this item (or <code>reset</code> to remove).")
    await cb.answer()


async def ask_desc(m: Message, state: FSMContext, pid):
    await state.set_state(ProdDesc.text)
    await state.update_data(pid=pid, newprod=True)
    await m.answer("Step 2/2: send the product description (bold/italic and premium emojis are kept) "
                   "or <code>skip</code>.\nThen add stock from /admin → Add stock.")


@router.message(Emo.wait)
async def a_ev_s(m: Message, state: FSMContext):
    data = await state.get_data()
    k, newprod = data["key"], data.get("newprod")
    ents = [x for x in (m.entities or []) if x.type == "custom_emoji"]
    if (m.text or "").strip().lower() == "skip":
        await state.clear()
        if newprod:
            return await ask_desc(m, state, int(k.split(":")[1]))
        return await m.answer("Skipped. /admin")
    reset = (m.text or "").strip().lower() == "reset"
    if not reset and not ents:
        return await m.answer("That is not a premium emoji. Send a premium emoji (or <code>reset</code>).")
    eid = None if reset else ents[0].custom_emoji_id
    if k.startswith(("cat:", "prod:")):
        tbl = "categories" if k.startswith("cat:") else "products"
        await d.run(f"UPDATE {tbl} SET emoji_id=? WHERE id=?", eid, int(k.split(":")[1]))
        await state.clear()
        if newprod:
            return await ask_desc(m, state, int(k.split(":")[1]))
        return await m.answer("Updated. /admin")
    if reset:
        await d.run("DELETE FROM emojis WHERE key=?", k)
    else:
        await d.run("INSERT INTO emojis(key,emoji_id) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET emoji_id=excluded.emoji_id", k, eid)
    await state.clear()
    await load_emojis()
    await m.answer(f"Updated: {e(k)}  /admin")


# ---------- admins & ownership (owner only) ----------
async def _owner_only(cb: CallbackQuery):
    if cb.from_user.id != await d.owner_id():
        await cb.answer("Owner only", show_alert=True)
        return False
    return True


@router.callback_query(F.data == "a_adms")
async def a_adms(cb: CallbackQuery):
    if not await _owner_only(cb):
        return
    rows = [[btn(f"🗑 {r[0]}", f"a_radm:{r[0]}")] for r in await d.fetch("SELECT user_id FROM admins")]
    rows += [[btn("Add admin", "a_aadm", "ok")], BACK]
    await edit(cb, "<b>Admins</b> (🗑 = remove)", ikb(rows))


@router.callback_query(F.data == "a_aadm")
async def a_aadm(cb: CallbackQuery, state: FSMContext):
    if not await _owner_only(cb):
        return
    await state.set_state(AddAdm.uid)
    await cb.message.answer("Send the new admin's numeric user ID:")
    await cb.answer()


@router.message(AddAdm.uid)
async def a_aadm_s(m: Message, state: FSMContext):
    if m.from_user.id != await d.owner_id() or not (m.text or "").strip().isdigit():
        return await m.answer("Numeric ID only (owner only).")
    await state.clear()
    await d.run("INSERT OR IGNORE INTO admins(user_id) VALUES(?)", int(m.text))
    await m.answer("Admin added. /admin")


@router.callback_query(F.data.startswith("a_radm:"))
async def a_radm(cb: CallbackQuery):
    if not await _owner_only(cb):
        return
    await d.run("DELETE FROM admins WHERE user_id=?", int(cb.data.split(":")[1]))
    await cb.answer("Removed")
    await a_adms(cb)


@router.callback_query(F.data == "a_xfer")
async def a_xfer(cb: CallbackQuery, state: FSMContext):
    if not await _owner_only(cb):
        return
    await state.set_state(Xfer.uid)
    await cb.message.answer("⚠️ Send the numeric user ID of the NEW owner (they must have started the bot):")
    await cb.answer()


@router.message(Xfer.uid)
async def a_xfer_s(m: Message, state: FSMContext):
    if m.from_user.id != await d.owner_id():
        return
    if not (m.text or "").strip().isdigit() or not await d.one("SELECT 1 FROM users WHERE id=?", int(m.text)):
        return await m.answer("User not found. They must /start the bot first.")
    await state.clear()
    await m.answer(f"Transfer ownership to <code>{m.text}</code>? You will become a normal admin.",
                   reply_markup=ikb([[btn("Confirm", f"a_xy:{m.text}", "ok"), btn("Cancel", "a_home", "back")]]))


@router.callback_query(F.data.startswith("a_xy:"))
async def a_xy(cb: CallbackQuery, bot: Bot):
    old = await d.owner_id()
    if cb.from_user.id != old:
        return await cb.answer("Owner only", show_alert=True)
    new = int(cb.data.split(":")[1])
    await d.put("owner_id", str(new))
    await d.run("DELETE FROM admins WHERE user_id=?", new)
    await d.run("INSERT OR IGNORE INTO admins(user_id) VALUES(?)", old)
    await cb.message.edit_text("Ownership transferred.")
    try:
        await bot.send_message(new, "You are now the owner of this bot. Open /admin")
    except Exception:
        pass
