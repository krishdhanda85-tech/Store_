"""Customer side: menu, catalog, buying, profile/wallet, top-up flow."""
import html

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from . import config as cfg
from . import database as d
from .payments import create_invoice
from .ui import ClearState, btn, e, edit, ikb, pe

router = Router()
router.callback_query.middleware(ClearState())


async def rate():
    return float(await d.get("rub_rate", "85") or 85)


# ---------------- screens ----------------
async def send_main(msg: Message, user):
    name = f"@{user.username}" if user.username else html.escape(user.first_name or "")
    default = f"Welcome to {cfg.BRAND}, {{name}}!\n\nSelect an action below:"
    txt = f"{e('wave')} " + (await d.get("welcome_text", default)).replace("{name}", name)
    rows = [[btn("Catalog", "catalog", "catalog"), btn("Profile", "profile", "profile")],
            [btn("Misc", "misc", "misc")]]
    if await d.is_admin(user.id):
        rows.append([btn("Admin Panel", "a_home", "key")])
    photo = await d.get("welcome_photo")
    if photo:
        await msg.answer_photo(photo, caption=txt, reply_markup=ikb(rows))
    else:
        await msg.answer(txt, reply_markup=ikb(rows))


async def catalog_screen():
    rows = [[btn(c["name"], f"cat:{c['id']}", eid=c["emoji_id"])] for c in await d.fetch("SELECT * FROM categories ORDER BY id")]
    rows.append([btn("Back", "home", "back")])
    return "<b>Product Catalog</b>\nChoose a category:", ikb(rows)


async def stock_count(pid):
    return (await d.one("SELECT COUNT(*) FROM stock WHERE product_id=? AND sold=0", pid))[0]


async def products_screen(cid):
    r = await rate()
    rows = []
    for p in await d.fetch("SELECT * FROM products WHERE cat_id=? ORDER BY id", cid):
        n = await stock_count(p["id"])
        label = f"{p['name']} | {p['price']:.2f} $ / {p['price'] * r:.0f} ₽" + ("" if n else " (Out of stock)")
        rows.append([btn(label, f"prod:{p['id']}", eid=p["emoji_id"])])
    rows.append([btn("To Catalog", "catalog", "back")])
    return "Choose a product:", ikb(rows)


async def profile_screen(uid, username):
    u = await d.one("SELECT * FROM users WHERE id=?", uid)
    r = await rate()
    txt = (f"{e('profile')} <b>Your Profile</b>\n\n"
           f"Username: @{html.escape(username or '-')}\n"
           f"Balance: {u['balance']:.2f} {e('money')} / {u['balance'] * r:.0f} ₽\n\n"
           f"{e('stats')} <b>All-time stats</b>\n"
           f"Top-ups · {u['topups']:.2f} USDT\nFulfilled orders · {u['orders']}\n"
           f"Items purchased · {u['items']}\nPurchase total · {u['spent']:.2f} USDT\n"
           f"Refunds to balance · {u['refunds']:.2f} USDT")
    rows = [[btn("Top up balance", "topup", "money")], [btn("My purchases", "mypur", "catalog")]]
    sup = await d.get("support_url")
    if sup:
        rows.append([btn("Replacement", url=sup)])
    rows.append([btn("Back", "home", "back")])
    return txt, ikb(rows)


def topup_screen():
    return "Choose payment method:", ikb([
        [btn("Pay in RUB", "tpm:rub", "rub")], [btn("Binance Pay ID", "tpm:binance", "binance")],
        [btn("USDT BEP20", "tpm:bep20", "bep20")], [btn("Back", "profile", "back")]])


# ---------------- commands ----------------
@router.message(CommandStart())
async def h_start(m: Message, state: FSMContext):
    await state.clear()
    await send_main(m, m.from_user)


@router.message(Command("cancel"))
async def h_cancel(m: Message, state: FSMContext):
    await state.clear()
    await m.answer("Cancelled.")


@router.message(Command("products"))
async def h_products(m: Message):
    t, k = await catalog_screen()
    await m.answer(t, reply_markup=k)


@router.message(Command("profile", "wallet"))
async def h_profile(m: Message):
    t, k = await profile_screen(m.from_user.id, m.from_user.username)
    await m.answer(t, reply_markup=k)


@router.message(Command("deposit"))
async def h_deposit(m: Message):
    t, k = topup_screen()
    await m.answer(t, reply_markup=k)


# ---------------- callbacks ----------------
@router.callback_query(F.data == "home")
async def c_home(cb: CallbackQuery):
    try:
        await cb.message.delete()
    except Exception:
        pass
    await send_main(cb.message, cb.from_user)
    await cb.answer()


@router.callback_query(F.data == "catalog")
async def c_catalog(cb: CallbackQuery):
    t, k = await catalog_screen()
    await edit(cb, t, k)


@router.callback_query(F.data.startswith("cat:"))
async def c_cat(cb: CallbackQuery):
    t, k = await products_screen(int(cb.data[4:]))
    await edit(cb, t, k)


@router.callback_query(F.data.startswith("prod:"))
async def c_prod(cb: CallbackQuery):
    p = await d.one("SELECT * FROM products WHERE id=?", int(cb.data[5:]))
    if not p:
        return await cb.answer("Not found", show_alert=True)
    n = await stock_count(p["id"])
    r = await rate()
    txt = (f"{pe(p['emoji_id'])}<b>{html.escape(p['name'])}</b>\n{e('stock')} In stock: {n}\n"
           f"{e('money')} Price: {p['price']:.2f} / {p['price'] * r:.0f} ₽")
    rows = []
    if n:
        rows.append([btn("Buy now", f"buy:{p['id']}", "cart")])
    rows.append([btn("Back", f"cat:{p['cat_id']}", "back")])
    await edit(cb, txt, ikb(rows))


@router.callback_query(F.data.startswith("buy:"))
async def c_buy(cb: CallbackQuery):
    pid, uid = int(cb.data[4:]), cb.from_user.id
    async with d.LOCK:
        p = await d.one("SELECT * FROM products WHERE id=?", pid)
        u = await d.one("SELECT * FROM users WHERE id=?", uid)
        if not p:
            return await cb.answer("Product not found", show_alert=True)
        s = await d.one("SELECT * FROM stock WHERE product_id=? AND sold=0 ORDER BY id LIMIT 1", pid)
        if not s:
            return await cb.answer("Out of stock", show_alert=True)
        if u["balance"] < p["price"] - 1e-9:
            return await cb.answer("Not enough balance. Top up from Profile.", show_alert=True)
        await d.db.execute("UPDATE stock SET sold=1 WHERE id=?", (s["id"],))
        await d.db.execute("UPDATE users SET balance=balance-?, orders=orders+1, items=items+1, spent=spent+? WHERE id=?",
                           (p["price"], p["price"], uid))
        await d.db.execute("INSERT INTO purchases(user_id,product_name,price,data) VALUES(?,?,?,?)",
                           (uid, p["name"], p["price"], s["data"]))
        await d.db.commit()
    await cb.answer()
    await cb.message.answer(f"{e('ok')} <b>Purchase successful</b>\n{html.escape(p['name'])}\n\n"
                            f"<code>{html.escape(s['data'])}</code>")


@router.callback_query(F.data == "profile")
async def c_profile(cb: CallbackQuery):
    t, k = await profile_screen(cb.from_user.id, cb.from_user.username)
    await edit(cb, t, k)


@router.callback_query(F.data == "mypur")
async def c_mypur(cb: CallbackQuery):
    rows = await d.fetch("SELECT * FROM purchases WHERE user_id=? ORDER BY id DESC LIMIT 10", cb.from_user.id)
    txt = f"{e('catalog')} <b>My purchases</b>\n\n"
    txt += "\n\n".join(f"• {html.escape(r['product_name'])} · {r['price']:.2f} USDT\n<code>{html.escape(r['data'])}</code>"
                       for r in rows) if rows else "<i>No purchases</i>"
    await edit(cb, txt, ikb([[btn("Back", "profile", "back")]]))


@router.callback_query(F.data == "misc")
async def c_misc(cb: CallbackQuery):
    rows = []
    sup = await d.get("support_url")
    if sup:
        rows.append([btn("Support", url=sup, key="misc")])
    rows.append([btn("Back", "home", "back")])
    await edit(cb, await d.get("misc_text", "Contact the admin for support."), ikb(rows))


# ---------------- top-up flow ----------------
class Topup(StatesGroup):
    amount = State()
    proof = State()


@router.callback_query(F.data == "topup")
async def c_topup(cb: CallbackQuery):
    t, k = topup_screen()
    await edit(cb, t, k)


@router.callback_query(F.data.startswith("tpm:"))
async def c_tpm(cb: CallbackQuery, state: FSMContext):
    m = cb.data[4:]
    await state.set_state(Topup.amount)
    await state.update_data(method=m)
    if cfg.AUTO.get(m):
        await cb.message.answer(f"Send the amount in <b>USDT</b> to top up (min {cfg.MIN_TOPUP:g}) or /cancel:")
    else:
        info = await d.get(f"pay_{m}", "Payment details not set by admin yet.")
        await cb.message.answer(f"{info}\n\nSend the amount in <b>USDT</b> you will pay (or /cancel):")
    await cb.answer()


@router.message(Topup.amount)
async def s_amount(m: Message, state: FSMContext):
    try:
        amt = float((m.text or "").replace(",", "."))
        assert amt > 0
    except Exception:
        return await m.answer("Send a valid number, e.g. 5 or 10.5")
    data = await state.get_data()
    if cfg.AUTO.get(data["method"]):
        if amt < cfg.MIN_TOPUP:
            return await m.answer(f"Minimum is {cfg.MIN_TOPUP:g} USDT")
        await state.clear()
        return await create_invoice(m, data["method"], amt)
    await state.update_data(amount=amt)
    await state.set_state(Topup.proof)
    await m.answer("Now send payment proof: TXID / order ID / screenshot.")


@router.message(Topup.proof)
async def s_proof(m: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    proof = m.text or (f"photo:{m.photo[-1].file_id}" if m.photo else "attachment")
    tid = await d.run("INSERT INTO topups(user_id,amount,method,proof) VALUES(?,?,?,?)",
                      m.from_user.id, data["amount"], data["method"], proof)
    await m.answer("Request sent. Admin will verify and credit your balance.")
    for a in await d.all_admins():
        try:
            await m.copy_to(a)
            await bot.send_message(a, f"<b>Top-up #{tid}</b>\nUser: <code>{m.from_user.id}</code> @{m.from_user.username}\n"
                                      f"Amount: {data['amount']} USDT · {data['method']}",
                                   reply_markup=ikb([[btn("Approve", f"a_tpok:{tid}", "ok"), btn("Reject", f"a_tpno:{tid}", "back")]]))
        except Exception:
            pass


@router.callback_query(F.data.startswith("inv_cancel:"))
async def c_inv_cancel(cb: CallbackQuery):
    await d.run("UPDATE invoices SET status='cancelled' WHERE id=? AND user_id=? AND status='pending'",
                int(cb.data.split(":")[1]), cb.from_user.id)
    await cb.answer("Cancelled")
    try:
        await cb.message.edit_text("Invoice cancelled.")
    except Exception:
        pass
