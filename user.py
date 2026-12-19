"""Customer side: menu, catalog, buying, profile/wallet, top-up flow."""
import html
import math

from aiogram import Bot, F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from . import config as cfg
from . import database as d
from .i18n import LANGS, lang as user_lang, tr
from .payments import create_invoice, send_purchase
from .ui import ClearState, btn, e, edit, ikb, pe

router = Router()
router.callback_query.middleware(ClearState())


async def support_link():
    v = (await d.get("support_username") or await d.get("support_url") or "").strip()
    if not v:
        return ""
    if v.lower().startswith(("http://", "https://", "tg://")):
        return v
    return "https://t.me/" + v.lstrip("@").replace("t.me/", "")


MAX_QTY = 100
METHODS = {"tron": "USDT TRON (TRC20)", "ton": "USDT TON", "bep20": "USDT BEP20"}


# ---------------- screens ----------------
async def send_main(msg: Message, user):
    name = f"@{user.username}" if user.username else html.escape(user.first_name or "")
    lg = await user_lang(user.id)
    default = tr(lg, "welcome", brand=cfg.BRAND, name="{name}")
    txt = f"{e('wave')} " + (await d.get("welcome_text") or default).replace("{name}", name)
    rows = [[btn(tr(lg, "b_catalog"), "catalog", "catalog"), btn(tr(lg, "b_profile"), "profile", "profile")],
            [btn(tr(lg, "b_misc"), "misc", "misc")]]
    if await d.is_admin(user.id):
        rows.append([btn("Admin Panel", "a_home", "key")])
    photo = await d.get("welcome_photo")
    if photo:
        await msg.answer_photo(photo, caption=txt, reply_markup=ikb(rows))
    else:
        await msg.answer(txt, reply_markup=ikb(rows))


async def catalog_screen(lg):
    rows = [[btn(c["name"], f"cat:{c['id']}", eid=c["emoji_id"])] for c in await d.fetch("SELECT * FROM categories ORDER BY id")]
    rows.append([btn(tr(lg, "b_back"), "home", "back")])
    return tr(lg, "cat_title"), ikb(rows)


async def stock_count(pid):
    return (await d.one("SELECT COUNT(*) FROM stock WHERE product_id=? AND sold=0", pid))[0]


async def products_screen(cid, lg):
    rows = []
    for p in await d.fetch("SELECT * FROM products WHERE cat_id=? ORDER BY id", cid):
        n = await stock_count(p["id"])
        label = f"{p['name']} | {p['price']:.2f} $" + ("" if n else tr(lg, "oos"))
        rows.append([btn(label, f"prod:{p['id']}", eid=p["emoji_id"])])
    rows.append([btn(tr(lg, "b_tocat"), "catalog", "back")])
    return tr(lg, "choose_prod"), ikb(rows)


async def profile_screen(uid, username):
    lg = await user_lang(uid)
    u = await d.one("SELECT * FROM users WHERE id=?", uid)
    txt = (f"{e('profile')} <b>{tr(lg, 'profile_t')}</b>\n\n"
           f"{tr(lg, 'p_username')}: @{html.escape(username or '-')}\n"
           f"{tr(lg, 'p_balance')}: {u['balance']:.2f} {e('money')}\n\n"
           f"{e('stats')} <b>{tr(lg, 'p_stats')}</b>\n"
           f"{tr(lg, 'p_topups')} · {u['topups']:.2f} USDT\n{tr(lg, 'p_orders')} · {u['orders']}\n"
           f"{tr(lg, 'p_items')} · {u['items']}\n{tr(lg, 'p_spent')} · {u['spent']:.2f} USDT\n"
           f"{tr(lg, 'p_refunds')} · {u['refunds']:.2f} USDT")
    rows = [[btn(tr(lg, "b_topup"), "topup", "money")], [btn(tr(lg, "b_mypur"), "mypur", "catalog")]]
    sup = await support_link()
    if sup:
        rows.append([btn(tr(lg, "b_repl"), url=sup)])
    rows.append([btn(tr(lg, "b_back"), "home", "back")])
    return txt, ikb(rows)


def topup_screen(lg):
    rows = [[btn(label, f"tpm:{k}", k)] for k, label in METHODS.items()]
    return tr(lg, "choose_method"), ikb(rows + [[btn(tr(lg, "b_back"), "profile", "back")]])


# ---------------- commands ----------------
LANG_PROMPT = "🌐 Choose your language / Выберите язык / Chọn ngôn ngữ / 请选择语言"


def lang_picker():
    return ikb([[btn(name, f"slang:{k}")] for k, name in LANGS.items()])


@router.message(CommandStart())
async def h_start(m: Message, state: FSMContext):
    await state.clear()
    r = await d.one("SELECT lang_ok FROM users WHERE id=?", m.from_user.id)
    if r and not r[0]:                                  # first time: ask the language before the menu
        return await m.answer(LANG_PROMPT, reply_markup=lang_picker())
    await send_main(m, m.from_user)


@router.callback_query(F.data.startswith("slang:"))
async def c_slang(cb: CallbackQuery):
    k = cb.data.split(":")[1]
    if k not in LANGS:
        return await cb.answer()
    await d.run("UPDATE users SET lang=?, lang_ok=1 WHERE id=?", k, cb.from_user.id)
    await cb.answer(tr(k, "lang_saved"))
    try:
        await cb.message.delete()
    except Exception:
        pass
    await send_main(cb.message, cb.from_user)


@router.message(Command("cancel"))
async def h_cancel(m: Message, state: FSMContext):
    await state.clear()
    await m.answer(tr(await user_lang(m.from_user.id), "cancelled"))


@router.message(Command("products"))
async def h_products(m: Message):
    t, k = await catalog_screen(await user_lang(m.from_user.id))
    await m.answer(t, reply_markup=k)


@router.message(Command("profile", "wallet"))
async def h_profile(m: Message):
    t, k = await profile_screen(m.from_user.id, m.from_user.username)
    await m.answer(t, reply_markup=k)


@router.message(Command("deposit"))
async def h_deposit(m: Message):
    t, k = topup_screen(await user_lang(m.from_user.id))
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
    t, k = await catalog_screen(await user_lang(cb.from_user.id))
    await edit(cb, t, k)


@router.callback_query(F.data.startswith("cat:"))
async def c_cat(cb: CallbackQuery):
    t, k = await products_screen(int(cb.data[4:]), await user_lang(cb.from_user.id))
    await edit(cb, t, k)


@router.callback_query(F.data.startswith("prod:"))
async def c_prod(cb: CallbackQuery):
    lg = await user_lang(cb.from_user.id)
    p = await d.one("SELECT * FROM products WHERE id=?", int(cb.data[5:]))
    if not p:
        return await cb.answer(tr(lg, "not_found"), show_alert=True)
    n = await stock_count(p["id"])
    desc = f"\n{p['description']}\n" if p["description"] else ""
    txt = (f"{pe(p['emoji_id'])}<b>{html.escape(p['name'])}</b>\n{desc}\n{e('stock')} {tr(lg, 'in_stock')}: {n}\n"
           f"{e('money')} {tr(lg, 'price')}: {p['price']:.2f}")
    rows = []
    if n:
        rows.append([btn(tr(lg, "b_buy"), f"buy:{p['id']}", "cart")])
    rows.append([btn(tr(lg, "b_back"), f"cat:{p['cat_id']}", "back")])
    await edit(cb, txt, ikb(rows))


class Qty(StatesGroup):
    amount = State()


async def buy_now(bot, uid, pid, qty, cb=None, msg=None):
    """Buy qty items; with too little balance offer direct payment on a chain."""
    lg = await user_lang(uid)
    reply = (lambda t, k=None: edit(cb, t, k)) if cb else (lambda t, k=None: msg.answer(t, reply_markup=k))
    st, p, rows, u = await d.purchase(uid, pid, qty)
    if st == "nop":
        return await reply(tr(lg, "not_found"))
    if st == "nostock":
        return await reply(tr(lg, "only_n", n=len(rows)) if rows else tr(lg, "oos_alert"))
    if st == "nobal":
        total = p["price"] * qty
        need = math.ceil((total - u["balance"]) * 100 - 1e-9) / 100
        kb = [[btn(label, f"dpay:{pid}:{qty}:{k}", k)] for k, label in METHODS.items()]
        kb.append([btn(tr(lg, "b_back"), f"prod:{pid}", "back")])
        return await reply(tr(lg, "need_more", qty=qty, name=html.escape(p["name"]), price=f"{total:.2f}",
                              bal=f"{u['balance']:.2f}", need=f"{need:.2f}"), ikb(kb))
    await send_purchase(bot, uid, lg, p, rows)


@router.callback_query(F.data.startswith("buy:"))
async def c_buy(cb: CallbackQuery):
    pid, uid = int(cb.data[4:]), cb.from_user.id
    lg = await user_lang(uid)
    p = await d.one("SELECT * FROM products WHERE id=?", pid)
    if not p:
        return await cb.answer(tr(lg, "not_found"), show_alert=True)
    n = await stock_count(pid)
    if n <= 0:
        return await cb.answer(tr(lg, "oos_alert"), show_alert=True)
    await cb.answer()
    if n == 1:
        return await buy_now(cb.bot, uid, pid, 1, cb=cb)
    top = min(n, MAX_QTY)
    quick = [q for q in (1, 2, 5, 10, 25) if q <= top]
    rows = [[btn(f"{q}", f"qty:{pid}:{q}") for q in quick[i:i + 3]] for i in range(0, len(quick), 3)]
    rows.append([btn(tr(lg, "b_custom"), f"qtyc:{pid}")])
    rows.append([btn(tr(lg, "b_back"), f"prod:{pid}", "back")])
    await edit(cb, tr(lg, "qty_title", name=html.escape(p["name"]), price=f"{p['price']:.2f}", n=n), ikb(rows))


@router.callback_query(F.data.startswith("qty:"))
async def c_qty(cb: CallbackQuery):
    _, pid, q = cb.data.split(":")
    await cb.answer()
    await buy_now(cb.bot, cb.from_user.id, int(pid), int(q), cb=cb)


@router.callback_query(F.data.startswith("qtyc:"))
async def c_qtyc(cb: CallbackQuery, state: FSMContext):
    pid = int(cb.data.split(":")[1])
    lg = await user_lang(cb.from_user.id)
    n = min(await stock_count(pid), MAX_QTY)
    if n <= 0:
        return await cb.answer(tr(lg, "oos_alert"), show_alert=True)
    await state.set_state(Qty.amount)
    await state.update_data(pid=pid, max=n)
    await cb.message.answer(tr(lg, "ask_qty", max=n))
    await cb.answer()


@router.message(Qty.amount)
async def s_qty(m: Message, state: FSMContext):
    data = await state.get_data()
    lg = await user_lang(m.from_user.id)
    try:
        q = int((m.text or "").strip())
        assert 1 <= q <= data["max"]
    except Exception:
        return await m.answer(tr(lg, "bad_qty", max=data["max"]))
    await state.clear()
    await buy_now(m.bot, m.from_user.id, data["pid"], q, msg=m)


@router.callback_query(F.data.startswith("dpay:"))
async def c_dpay(cb: CallbackQuery, state: FSMContext):
    _, pid, qty, m = cb.data.split(":")
    pid, qty, uid = int(pid), int(qty), cb.from_user.id
    lg = await user_lang(uid)
    p = await d.one("SELECT * FROM products WHERE id=?", pid)
    u = await d.one("SELECT * FROM users WHERE id=?", uid)
    if m not in METHODS or not p or qty < 1:
        return await cb.answer(tr(lg, "not_found"), show_alert=True)
    n = await stock_count(pid)
    if n < qty:
        return await cb.answer(tr(lg, "only_n", n=n) if n else tr(lg, "oos_alert"), show_alert=True)
    need = max(math.ceil((p["price"] * qty - u["balance"]) * 100 - 1e-9) / 100, 0.01)
    await cb.answer()
    if cfg.AUTO.get(m):                                 # auto chain: invoice now, product delivered on payment
        return await create_invoice(cb.message, m, max(need, cfg.MIN_TOPUP), lg, uid=uid, pid=pid, qty=qty)
    info = await d.get(f"pay_{m}") or tr(lg, "no_details")      # manual chain: admin approves the proof
    await state.set_state(Topup.proof)
    await state.update_data(method=m, amount=need)
    await cb.message.answer(f"{info}\n\n" + tr(lg, "manual_direct", need=f"{need:.2f}"))


@router.callback_query(F.data == "profile")
async def c_profile(cb: CallbackQuery):
    t, k = await profile_screen(cb.from_user.id, cb.from_user.username)
    await edit(cb, t, k)


@router.callback_query(F.data == "mypur")
async def c_mypur(cb: CallbackQuery):
    lg = await user_lang(cb.from_user.id)
    rows = await d.fetch("SELECT * FROM purchases WHERE user_id=? ORDER BY id DESC LIMIT 10", cb.from_user.id)
    txt = f"{e('catalog')} <b>{tr(lg, 'b_mypur')}</b>\n\n"
    txt += "\n\n".join(f"• {html.escape(r['product_name'])} · {r['price']:.2f} USDT\n<code>{html.escape(r['data'])}</code>"
                       for r in rows) if rows else f"<i>{tr(lg, 'no_pur')}</i>"
    await edit(cb, txt, ikb([[btn(tr(lg, "b_back"), "profile", "back")]]))


async def misc_screen(lg):
    rows = []
    sup = await support_link()
    if sup:
        rows.append([btn(tr(lg, "b_support"), url=sup, key="misc")])
    rows.append([btn(tr(lg, "b_lang"), "lang", "lang")])
    rows.append([btn(tr(lg, "b_back"), "home", "back")])
    return (await d.get("misc_text") or tr(lg, "misc_default")), ikb(rows)


@router.callback_query(F.data == "misc")
async def c_misc(cb: CallbackQuery):
    t, k = await misc_screen(await user_lang(cb.from_user.id))
    await edit(cb, t, k)


@router.callback_query(F.data == "lang")
async def c_lang(cb: CallbackQuery):
    lg = await user_lang(cb.from_user.id)
    rows = [[btn(("✅ " if k == lg else "") + name, f"setlang:{k}")] for k, name in LANGS.items()]
    rows.append([btn(tr(lg, "b_back"), "misc", "back")])
    await edit(cb, tr(lg, "choose_lang"), ikb(rows))


@router.callback_query(F.data.startswith("setlang:"))
async def c_setlang(cb: CallbackQuery):
    k = cb.data.split(":")[1]
    if k not in LANGS:
        return await cb.answer()
    await d.run("UPDATE users SET lang=?, lang_ok=1 WHERE id=?", k, cb.from_user.id)
    await cb.answer(tr(k, "lang_saved"))
    t, kb = await misc_screen(k)
    await edit(cb, t, kb)


# ---------------- top-up flow ----------------
class Topup(StatesGroup):
    amount = State()
    proof = State()


@router.callback_query(F.data == "topup")
async def c_topup(cb: CallbackQuery):
    t, k = topup_screen(await user_lang(cb.from_user.id))
    await edit(cb, t, k)


@router.callback_query(F.data.startswith("tpm:"))
async def c_tpm(cb: CallbackQuery, state: FSMContext):
    m = cb.data[4:]
    if m not in METHODS:
        return await cb.answer()
    lg = await user_lang(cb.from_user.id)
    await state.set_state(Topup.amount)
    await state.update_data(method=m)
    if cfg.AUTO.get(m):
        await cb.message.answer(tr(lg, "amt_auto", min=f"{cfg.MIN_TOPUP:g}"))
    else:
        info = await d.get(f"pay_{m}") or tr(lg, "no_details")
        await cb.message.answer(f"{info}\n\n{tr(lg, 'amt_manual')}")
    await cb.answer()


@router.message(Topup.amount)
async def s_amount(m: Message, state: FSMContext):
    lg = await user_lang(m.from_user.id)
    try:
        amt = float((m.text or "").replace(",", "."))
        assert amt > 0
    except Exception:
        return await m.answer(tr(lg, "bad_num"))
    data = await state.get_data()
    if cfg.AUTO.get(data["method"]):
        if amt < cfg.MIN_TOPUP:
            return await m.answer(tr(lg, "min_is", min=f"{cfg.MIN_TOPUP:g}"))
        await state.clear()
        return await create_invoice(m, data["method"], amt, lg)
    await state.update_data(amount=amt)
    await state.set_state(Topup.proof)
    await m.answer(tr(lg, "send_proof"))


@router.message(Topup.proof)
async def s_proof(m: Message, state: FSMContext, bot: Bot):
    data = await state.get_data()
    await state.clear()
    proof = m.text or (f"photo:{m.photo[-1].file_id}" if m.photo else "attachment")
    tid = await d.run("INSERT INTO topups(user_id,amount,method,proof) VALUES(?,?,?,?)",
                      m.from_user.id, data["amount"], data["method"], proof)
    await m.answer(tr(await user_lang(m.from_user.id), "req_sent"))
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
    lg = await user_lang(cb.from_user.id)
    await cb.answer(tr(lg, "cancelled"))
    try:
        await cb.message.edit_text(tr(lg, "inv_cancelled"))
    except Exception:
        pass
