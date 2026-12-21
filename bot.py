import asyncio
import html
import logging
import io
import os
import re
import time
import zlib
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from telegram import (Update, InlineKeyboardButton as _Btn, InlineKeyboardMarkup as Markup,
                      KeyboardButton, ReplyKeyboardMarkup, ReplyKeyboardRemove, BotCommand)
from telegram.constants import ParseMode
from telegram.error import BadRequest, Forbidden, RetryAfter, NetworkError, TimedOut
from telegram.ext import (
    SimpleUpdateProcessor,
    Application, ApplicationHandlerStop, CommandHandler, CallbackQueryHandler, MessageHandler,
    ContextTypes, TypeHandler, filters
)

import agents
import binance_withdraw
import crypto_nets
import fampay_verify
import growth_bot
import market_bot
import netflix_otp
import orders_plus
import provider
import redis_workers
import textedit
import telethon_bot
import reseller_api
import tenancy
from binance_pay import public_url

DEPOSIT_TIMEOUT_MINUTES = int(os.getenv("DEPOSIT_TIMEOUT_MINUTES", os.getenv("PAYMENT_TIMEOUT_MINUTES", "15")))
UPI_TIMEOUT_MINUTES = int(os.getenv("UPI_TIMEOUT_MINUTES", "30"))   # time to pay + send the UTR
UTR_RE = re.compile(r"^\d{12}$")
MIN_DEPOSIT = float(os.getenv("MIN_DEPOSIT", "0.1"))
MAX_DEPOSIT = float(os.getenv("MAX_DEPOSIT", "100"))
# Public link of the admin/API website, shown in the bot's "🔑 API" screen.
API_BASE_URL = (os.getenv("API_BASE_URL") or os.getenv("PUBLIC_URL")
                or (("https://" + os.getenv("RAILWAY_PUBLIC_DOMAIN")) if os.getenv("RAILWAY_PUBLIC_DOMAIN") else "")).strip().rstrip("/")
# Optional mandatory channel join + order announcements. Bot must be admin in the channel.
MANUAL_ALERTS = os.getenv("MANUAL_ALERTS", "1") != "0"   # tell the owner about new made-to-order orders
TIERS_ENV = os.getenv("TIERS", "")                        # e.g. "10:Bronze,50:Silver,200:Gold"; empty = no tiers
HTML = ParseMode.HTML
QTY_PRESETS = (1, 5, 10, 20, 30, 50, 100)
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_BULK = 50                                              # emails in one made-to-order purchase

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("digital-shop")

# ---- the shop (seller) that is handling the current update. `db` and `binance` always point at it.
db = tenancy.db
binance = tenancy.binance


def owner_id():
    return tenancy.cur().owner_id


def shop_name():
    return tenancy.cur().name


def required_channel():
    return tenancy.cur().required_channel_id


def required_channel_url():
    return tenancy.cur().required_channel_url


def sales_channel():
    return tenancy.cur().sales_channel_id



# ---- values the admin can change on the website (Settings page); env vars are only the defaults
def min_deposit():
    return db.get_setting("min_deposit", MIN_DEPOSIT)


def max_deposit():
    return db.get_setting("max_deposit", MAX_DEPOSIT)


def deposit_timeout():
    return db.get_setting("deposit_timeout_minutes", DEPOSIT_TIMEOUT_MINUTES)


def upi_timeout():
    return db.get_setting("upi_timeout_minutes", UPI_TIMEOUT_MINUTES)


def manual_alerts():
    return bool(db.get_setting("manual_alerts", 1 if MANUAL_ALERTS else 0))


def welcome_text(language):
    """Greeting under the bottom menu: the admin's own text (Settings page) or the built-in one."""
    custom = (db.get_setting("welcome_text", "") or "").strip()
    if custom:
        return esc(custom).replace("{shop}", esc(shop_name()))
    return tt(language, "menu_ready", shop=esc(shop_name()))


def shop_closed_for(uid):
    """True when the admin closed the shop (Settings page). Owner and admins can still use the bot."""
    return (not db.get_setting("shop_open", 1)) and not is_admin(uid)


def closed_text():
    custom = (db.get_setting("closed_message", "") or "").strip()
    if custom:
        return esc(custom)
    return "🔧 <b>The shop is closed right now.</b>\n\nWe will be back soon. Please try again later."

# ---------------------------------------------------------------- texts
# Every key exists in English; the Chinese table only needs the keys it translates
# (anything missing falls back to English).
TEXT = {
    "en": {
        "welcome": "👋 <b>Welcome to {shop}!</b>\n\n✨ Premium digital products at great prices.\n⚡ Fast delivery • 🔒 Secure checkout • 🎧 Friendly support\n\n🌐 Choose your language / 请选择语言 👇",
        "menu_ready": "🏪 <b>{shop}</b>\n\nPay from your wallet — your order is delivered right here in this chat.\n\n👛 <b>Wallet</b> — top up with Crypto, Binance Pay or UPI\n🧾 <b>Orders</b> — your last purchases\n🎁 <b>Gift code</b> — credit or a free product\n🎧 <b>Support</b> — payments and missing items\n\n💡 Keep enough balance before you tap Buy.",
        "lang_set": "✅ Language saved.",
        "shop_head": "🛍️ <b>Welcome to the Shop</b>\n\n<blockquote>🟢 Available products: <b>{avail}</b>\n📦 Total products: <b>{total}</b>\n⚡ Fast digital delivery</blockquote>\n\n🔷 Choose a product below ⬇️",
        "no_products": "🛍 <b>{shop}</b>\n\nNo products available right now.",
        "cat_head": "📂 <b>{cat}</b>\n\n🟢 Select your product below ⬇️",
        "btn_search": "🔎 Search",
        "search_ask": "🔎 <b>Search</b>\n\nType the product name:",
        "search_head": "🔎 <b>Results for “{q}”</b>",
        "search_none": "🔎 Nothing found for “{q}”.",
        "sold_out": "Sold out",
        "in_stock": "In stock",
        "made_to_order": "Made to order",
        "card": "📦 <b>{name}</b>\n\n💰 Price: <b>${price}</b> (₹{inr}){disc}\n📦 Stock: <b>{stock}</b>{delivery}{warranty}{desc}",
        "card_delivery": "\n⏳ Delivery: <b>{delivery}</b>",
        "card_desc": "\n\n📝 <b>Description</b>\n<blockquote>{desc}</blockquote>",
        "default_manual_delivery": "by hand — within 24 hours",
        "none": "None",
        "btn_buy": "Buy — ${price}",
        "back": "‹ Back",
        "shop": "‹ Shop",
        "main_menu": "Main menu",
        "browse": "Browse the shop",
        "other_qty": "✏️ Other quantity",
        "qty_head": "🛒 <b>{name}</b>\n\n📦 Status: <b>{status}</b>\n🔢 Quantity: <b>1–{maxq}</b>\n💵 Price each: <b>${unit}</b> (₹{inr})\n👛 Wallet balance: <b>${bal}</b>\n\n<i>Select a quantity:</i>",
        "terms": "\n\n📋 <b>Terms of Service</b>\n<blockquote>{terms}</blockquote>\n\nTap <b>I Agree — Pay Now</b> to confirm.",
        "btn_agree": "✅ I Agree — Pay Now · ${total}",
        "warranty": "🛡 <b>Warranty</b>\n\n{text}",
        "warranty_default": "Every product has its own warranty, shown on the product page before you pay.\nIf something does not work, open Support and send your order number — we will replace or refund it.",
        "ask_qty": "✏️ Send the quantity you want (a number):",
        "calc": "🧮 <b>Order summary</b>\n\n📦 {name}\n🔢 Quantity: <b>{qty}</b>\n💵 Price each: ${unit}\n💰 Total: <b>${total}</b> (₹{inr})\n👛 Balance: ${bal}",
        "btn_pay": "💰 Pay ${total} from balance",
        "btn_addfunds": "💳 Add Funds",
        "need_more": "\n\n⚠️ Not enough balance — you need <b>${need}</b> more.",
        "bought": "🎉 <b>Order complete!</b>\n\n🧾 Order: <code>{order}</code>\n📦 {name} × {qty}\n\n🔑 <b>Your item(s):</b>\n{items}\n\n👛 Balance: ${bal}",
        "email_prompt_default": "Send the email for this order.",
        "email_ask": "✏️ <b>{prompt}</b>\n\n<i>Send it in one message. Need several? Send one email per line - each one becomes its own order (up to 50).</i>",
        "email_invalid": "That doesn't look like an email address. Please send it again.",
        "confirm": "🧾 <b>Confirm order</b>\n\n📦 {name}\n📧 {contact}\n💰 Price: <b>${price}</b>\n⏳ Delivery: {delivery}\n\nThe amount is held from your balance. If we can't complete the order it is refunded.",
        "btn_confirm": "✅ Confirm — ${price}",
        "btn_cancel": "❌ Cancel",
        "placed": "✅ <b>Order placed</b>\n\n🧾 Order: <code>{order}</code>\n📦 {name}\n📧 {contact}\n⏳ Delivery: {delivery}\n\nWe'll message you here as soon as it's done.",
        "cancelled": "❌ Cancelled.",
        "wallet": "💳 <b>Wallet</b>\n━━━━━━━━━━━━━━\n💰 Balance: <b>${bal}</b>  (₹{inr})\n💱 Rate: 1 USDT = ₹{rate}\n📥 Top-up: <b>${min} – ${max}</b>\n\nChoose how to add funds 👇",
        "btn_upi": "🏦 UPI (30 min)",
        "ask_amount_upi": "🏦 <b>UPI · INR</b>\n\nSend the amount to add in USDT (${min} — ${max}).\n💱 Rate: 1 USDT = ₹{rate}",
        "upi_created": "🏦 <b>Pay by UPI</b>\n\n🧾 ID: <code>{id}</code>\n💰 You'll receive: <b>${credit}</b>\n💵 Pay: <b>₹{inr}</b> (₹{rate} per USDT)\n\n📲 UPI ID:\n<code>{upi}</code>\n\n1️⃣ Pay exactly <b>₹{inr}</b>\n2️⃣ Tap <b>I've paid</b> and send the 12-digit <b>UTR</b>\n\n⏳ Usually approved within a minute. If it takes longer, an admin checks it — up to <b>30 min</b>. Send the UTR within {minutes} min.",
        "btn_upi_paid": "✅ I've paid — send UTR",
        "utr_ask": "🔢 Send the <b>12-digit UTR</b> (UPI reference number) of your payment of <b>₹{inr}</b>:",
        "utr_invalid": "UTR must be exactly 12 digits. Check your UPI app and send it again.",
        "utr_dup": "⚠️ This UTR was already submitted. If you think this is a mistake, open a Support ticket.",
        "utr_closed": "⌛ This UPI request is closed. Open Add Funds to start again.",
        "utr_sent": "✅ <b>UTR received</b>\n\n🧾 ID: <code>{id}</code>\n🔢 UTR: <code>{utr}</code>\n💵 ₹{inr} → ${credit}\n\n⏳ We're verifying it. Usually your balance is added within a minute (at most <b>30 min</b>) — we'll message you here.",
        "upi_rejected": "❌ <b>UPI payment not verified</b>\n\n🧾 <code>{id}</code>\n🔢 UTR: <code>{utr}</code>\n\nIf you did pay, open Support and send a screenshot.",
        "upi_none": "UPI is not available right now. Please use Crypto.",
        "btn_bpay": "🟡 Binance Pay",
        "btn_crypto": "⚡ Crypto · USDT BEP-20 (Instant)",
        "no_methods": "\n\n⚠️ Top-ups are not available right now.",
        "ask_amount": "💵 <b>{method}</b>\n\nSend the amount to add (${min} — ${max}):",
        "amount_invalid": "Send a number between ${min} and ${max}.",
        "dep_created": "✅ <b>Deposit created</b>\n\n🧾 ID: <code>{id}</code>\n💰 You'll receive: <b>${credit}</b>\n\nSend <b>exactly {amount} USDT</b>. No triple-decimal amount is needed.\n\n{details}\n\n⏳ Expires in <b>{minutes} min</b>. After paying, tap <b>Submit TXN Hash</b>. Once confirmed on-chain, your balance is added automatically.",
        "txhash_ask": "🧾 Send the transaction hash (TXID) for your USDT BEP-20 payment. It starts with <code>0x</code>. We'll verify it on-chain and add your balance after {confirmations} confirmations.",
        "txhash_invalid": "That doesn't look like a valid transaction hash. Send the full 66-character hash starting with 0x.",
        "txhash_dup": "This transaction hash has already been submitted for another deposit.",
        "txhash_wait": "⏳ TXN hash received. Verification is automatic; balance will be added after the transaction is confirmed.",
        "dep_paid": "🎉 <b>Deposit received</b>\n\n➕ ${amount}\n👛 Balance: <b>${bal}</b>",
        "dep_expired": "⌛ Deposit expired. Open Add Funds to try again.",
        "check": "🔄 Check Payment",
        "cancel_dep": "❌ Cancel deposit",
        "not_yet": "Payment not confirmed yet. Try again in a minute.",
        "check_down": "Payment check temporarily unavailable.",
        "pay_down": "Payment service is temporarily unavailable.",
        "bpay_down": "Binance Pay is temporarily unavailable. Please choose Crypto.",
        "not_configured": "This payment method is not configured yet.",
        "out": "❌ Not enough stock.",
        "unavailable": "This product is sold out.",
        "invalid": "Please send a valid number.",
        "profile": "👤 <b>My account</b>\n\n💰 <b>Balance</b>\n<b>${bal}</b>\n\n<blockquote>📦 Spent: <b>${spent}</b>\n🎁 Referral earnings: <b>${ref}</b>\n🏅 Tier: <b>{tier}</b></blockquote>\n<blockquote>👤 {name}{uname}\n🆔 <code>{id}</code>\n⏳ Member since {since}</blockquote>",
        "no_tier": "No tier yet",
        "btn_orders": "🧾 My Orders",
        "btn_tx": "🧾 Transactions",
        "btn_api": "🔑 API",
        "btn_api_docs": "📖 API Docs",
        "btn_docs_dl": "📄 Download docs",
        "api_docs_1": "📖 <b>API Docs · 1/3 · Quick start</b>\n\n1️⃣ Create your key: <b>🔑 Reseller API → Create API key</b>\n2️⃣ Top up your wallet with <b>Add Funds</b>\n3️⃣ Paste this in your panel or bot:\n\n<b>API URL</b>\n<code>{url}/api/v1/index.php</code>\n<b>API key</b>\n<code>{key}</code> (starts with rs_)\n\n4️⃣ Test it using a client that supports headers: <code>Authorization: Bearer {key}</code> or <code>X-API-Key: {key}</code>.\n\nFor security, API keys in URLs or request bodies are not accepted.\n\nUse https:// and the full path, not only the domain. Your client must support custom headers.",
        "api_docs_2": "📖 <b>API Docs · 2/3 · Actions</b>\n\nOne URL, choose with <code>action</code>:\n\n<code>action=products</code> products, price, stock\n<code>action=balance</code> wallet balance\n<code>action=buy</code> place an order\n<code>action=order</code> one order (<code>order_id</code>)\n<code>action=orders</code> last 100 orders\n\n<b>Buy example</b>\n<code>POST {url}/api/v1/index.php</code> with <code>Authorization: Bearer {key}</code> header and action/product_id/quantity/idempotency_key in the request body\n\nMax 20 per order. Always send a unique <code>idempotency_key</code>: if you retry after a timeout you get the same order back and are not charged twice.\n\nREST also works: <code>GET /api/v1/products</code>, <code>GET /api/v1/balance</code>, <code>POST /api/v1/orders</code>.",
        "api_docs_3": "📖 <b>API Docs · 3/3 · Replies and errors</b>\n\nEvery reply is JSON.\nSuccess: <code>{{\"ok\": true, ...}}</code>\nError: <code>{{\"ok\": false, \"error\": \"code\"}}</code>\n\nBuy reply has <code>order.items</code> = your delivered accounts and <code>balance</code> = wallet left.\n\n<b>Errors</b>\n401 <code>missing_api_key</code> / <code>invalid_api_key</code>\n402 <code>insufficient_balance</code> (top up)\n409 <code>insufficient_stock</code>\n404 <code>product_not_found</code> / <code>not_found</code>\n400 bad quantity or unknown action\n403 <code>reseller_disabled</code> (contact Support)\n\nPress <b>📄 Download docs</b> for the full guide with curl, Python and PHP examples.",
        "btn_api_new": "🔑 Create API key",
        "btn_api_regen": "🔄 Revoke & Regenerate",
        "btn_api_opendocs": "📖 Open Docs",
        "btn_api_quick": "⚡ Quick start",
        "btn_api_regen_ok": "Yes, replace my key",
        "api_intro": "🔑 <b>Reseller API</b>\n\nSell our products from your own website or bot. Orders are paid from your wallet balance at the normal shop price (your discount, if any, is set by the admin).\n\nTap below to create your API key.",
        "api_home": "🔑 <b>Reseller API</b>\nSell our products from your own bot or website.\n\n<blockquote>💰 Balance: <b>${bal}</b>\n🏷 Discount: <b>{disc}%</b></blockquote>\n\n🔐 <b>Your API key</b>\n<code>{key}</code>\n<i>Keep it on your server. Never put it in a URL or request body.</i>{keynote}\n\n🌐 <b>Base URL</b>\n<code>{url}</code>\n\n🔌 <b>API URL for panels</b>\n<code>{url}/api/v1/index.php</code>\n\n📖 <b>Full documentation</b>\n{docs}\n\n📌 <b>Endpoints</b>\n<blockquote expandable>GET /api/v1/products — List products\nGET /api/v1/balance — Wallet balance\nPOST /api/v1/orders — Place an order\nGET /api/v1/orders — Order history\nGET /api/v1/orders/{{id}} — One order</blockquote>\n\n🪪 <b>Auth header</b>\n<code>Authorization: Bearer YOUR_KEY</code>\n\n⚡ <b>Rate limit:</b> 90 requests / minute\n\nSend a unique <code>Idempotency-Key</code> header with every order. Only auto-delivery products are available.",
        "api_key_new": "✅ <b>Your API key</b>\n\n<code>{key}</code>\n\n⚠️ Never share it. You can see it again anytime in 🔑 Reseller API.",
        "api_regen_ask": "Replace your API key? The old key stops working immediately.",
        "api_disabled": "⛔ Your API access is disabled. Please open Support.",
        "api_key_sent": "✅ <b>API key created.</b>\nYour key is in the message below. Copy it now.",
        "api_key_replaced": "✅ <b>New API key created.</b>\nYour new key is in the message below. The old key no longer works.",
        "api_error": "⚠️ Something went wrong. Please try again, or open Support if it keeps happening.",
        "orders": "🧾 <b>My orders</b>\n\n{rows}",
        "no_orders": "📦 No orders yet.",
        "tx": "🧾 <b>Transactions</b>\n\n{rows}",
        "no_tx": "No transactions yet.",
        "tx_deposit": "➕ Deposit",
        "tx_purchase": "🛒 Purchase",
        "tx_refund": "↩️ Refund",
        "referral": "🎁 <b>Referrals</b>\n\n<blockquote>👥 Invited: <b>{n}</b>\n💰 Total earned: <b>${earned}</b>\n✅ Paid out: <b>${paid}</b></blockquote>\n\n⚡ You get <b>{pct}%</b> of everything they buy.\n\n🔗 <b>Your link</b>\n<code>{link}</code>\n\n<i>Code: {code}</i>",
        "btn_share": "🔗 Share link",
        "share_text": "Check out {shop}!",
        "support_none": "🛟 <b>Support</b>\n\nNo tickets yet. Open one if something is wrong.",
        "support_list": "🛟 <b>Support</b>\n\n{rows}",
        "btn_new_ticket": "➕ New ticket",
        "ticket_kind": "❓ <b>What kind of problem?</b>",
        "k_pay": "💳 Payment issue",
        "k_gen": "ℹ️ General question",
        "k_bug": "🤖 Bot bug",
        "ticket_describe": "✏️ <b>Describe the problem</b>\n\nBe specific. You can attach a photo.",
        "ticket_created": "✅ <b>Ticket #{id} created</b>\n\nWe'll reply here as soon as possible.",
        "ticket_reply": "💬 <b>Support reply</b> · ticket #{id}\n\n{text}",
        "settings": "⚙️ <b>Settings</b>\n\n🌐 Language: <b>{lang}</b>",
        "st_paid": "Done", "st_processing": "Processing", "st_pending": "Waiting for payment",
        "st_failed": "Cancelled", "st_refunded": "Refunded",
        "admin_only": "Admin access required.",
        "owner_only": "Owner access required.",
        "link_added": "✅ Item added to stock.",
        "help": "Use the menu below, or /start.",
    },
    "zh": {
        "welcome": "🛍 <b>{shop}</b>\n\n请选择语言 / Choose your language 👇",
        "menu_ready": "🛍 <b>{shop}</b>\n\n请选择下方按钮 👇",
        "lang_set": "✅ 语言已保存。",
        "shop_head": "📦 <b>全部商品</b>\n\n<blockquote>✅ 有货：<b>{avail}</b>\n📦 总数：<b>{total}</b>\n⚡ 自动即时发货</blockquote>\n\n请选择商品 ⬇️",
        "no_products": "🛍 <b>{shop}</b>\n\n暂无商品。",
        "cat_head": "📂 <b>{cat}</b>\n\n请选择套餐 ⬇️",
        "btn_search": "🔎 搜索",
        "search_ask": "🔎 <b>搜索</b>\n\n请输入商品名称：",
        "sold_out": "已售罄", "in_stock": "有货", "made_to_order": "按单定制",
        "none": "无",
        "btn_buy": "购买 — ${price}",
        "back": "‹ 返回", "shop": "‹ 商店", "main_menu": "主菜单", "browse": "浏览商店",
        "btn_pay": "💰 用余额支付 ${total}",
        "btn_addfunds": "💳 充值",
        "btn_cancel": "❌ 取消",
        "cancelled": "❌ 已取消。",
        "btn_bpay": "Binance Pay",
        "btn_crypto": "加密货币 · USDT BEP-20",
        "check": "🔄 检查付款",
        "btn_orders": "🧾 我的订单",
        "btn_tx": "🧾 交易记录",
        "no_orders": "📦 还没有订单。",
        "btn_share": "🔗 分享链接",
        "btn_new_ticket": "➕ 新工单",
        "k_pay": "💳 付款问题", "k_gen": "ℹ️ 一般问题", "k_bug": "🤖 机器人故障",
        "ticket_kind": "❓ <b>遇到什么问题？</b>",
        "ticket_describe": "✏️ <b>请描述问题</b>\n\n请尽量具体，可附上图片。",
        "support_none": "🛟 <b>客服</b>\n\n暂无工单。遇到问题请新建工单。",
        "settings": "⚙️ <b>设置</b>\n\n🌐 语言：<b>{lang}</b>",
        "st_paid": "已完成", "st_processing": "处理中", "st_pending": "等待付款",
        "st_failed": "已取消", "st_refunded": "已退款",
        "admin_only": "需要管理员权限。",
        "owner_only": "需要所有者权限。",
        "link_added": "✅ 商品已加入库存。",
        "help": "请使用下方菜单，或发送 /start。",
    },
    "es": {
        'welcome': '👋 <b>¡Bienvenido a {shop}!</b>\n\n✨ Productos digitales premium a excelentes precios.\n⚡ Entrega rápida • 🔒 Pago seguro • 🎧 Atención al cliente\n\n🌐 Elige tu idioma 👇',
        'menu_ready': '👋 <b>¡Bienvenido a {shop}!</b>\n\n✨ Tu tienda digital de suscripciones y servicios premium.\n⚡ Entrega rápida • 💳 Recargas fáciles • 🎧 Soporte cuando lo necesites.\n\n👇 <b>¡Elige una opción para comenzar!</b>',
        'lang_set': '✅ Idioma guardado.',
        'shop_head': '🛍️ <b>Bienvenido a la tienda</b>\n\n<blockquote>🟢 Productos disponibles: <b>{avail}</b>\n📦 Productos totales: <b>{total}</b>\n⚡ Entrega digital rápida</blockquote>\n\n🔷 Elige una categoría o explora los productos ⬇️',
        'no_products': '🛍 <b>{shop}</b>\n\nNo hay productos disponibles en este momento.',
        'cat_head': '📂 <b>{cat}</b>\n\n🟢 Selecciona un producto ⬇️',
        'btn_search': '🔎 Buscar',
        'search_ask': '🔎 <b>Buscar</b>\n\nEscribe el nombre del producto:',
        'search_head': '🔎 <b>Resultados para «{q}»</b>',
        'search_none': '🔎 No se encontraron resultados para «{q}».',
        'sold_out': 'Agotado',
        'in_stock': 'Disponible',
        'made_to_order': 'Bajo pedido',
        'settings': '⚙️ <b>Configuración</b>\n\n🌐 Idioma: <b>{lang}</b>',
        'admin_only': 'Se requieren permisos de administrador.',
        'owner_only': 'Se requieren permisos del propietario.',
        'help': 'Usa el menú de abajo o envía /start.',
        'shop_closed': '🔧 <b>La tienda está cerrada en este momento.</b>\n\nVolveremos pronto. Inténtalo de nuevo más tarde.',
    },
}
LANG_NAMES = {"en": "English", "zh": "中文", "es": "Español"}


_TXT_CACHE = {}          # tenant id -> (loaded_at, {"lang:key": custom text})


def _text_overrides() -> dict:
    """Custom texts the owner saved with /texts (cached 30 s; /texts clears the cache on every change)."""
    try:
        tid = tenancy.cur().id
        c = _TXT_CACHE.get(tid)
        now = time.time()
        if c is None or now - c[0] > 30:
            conn = db.conn()
            try:
                rows = conn.execute("SELECT key, value FROM settings WHERE key LIKE 'txt:%'").fetchall()
            finally:
                conn.close()
            c = (now, {r[0][4:]: r[1] for r in rows})
            _TXT_CACHE[tid] = c
        return c[1]
    except Exception:
        return {}


def tt(language: str, key: str, /, **kw) -> str:
    ov = _text_overrides()
    # order: custom text of this language, built-in of this language, custom English, built-in English
    for custom, s in ((True, ov.get(f"{language}:{key}")), (False, TEXT.get(language, {}).get(key)),
                      (True, ov.get(f"en:{key}")), (False, TEXT["en"].get(key))):
        if s is None:
            continue
        try:
            return s.format(**kw) if kw else s
        except Exception:
            if not custom:
                raise                     # a built-in text must format; a broken custom text is just skipped
    raise KeyError(key)


PLAIN_BUTTONS = os.getenv("PLAIN_BUTTONS", "0") == "1"        # 0 (default) = emoji on every button; 1 = text-only buttons
_LEAD_EMOJI_RE = re.compile(r"^[\s\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u2300-\u23FF\uFE0F\u200d]+")


def plain_label(text):
    """Button text without its leading emoji (the text keeps the theme colour, white on a dark theme)."""
    if not PLAIN_BUTTONS or not isinstance(text, str):
        return text
    out = _LEAD_EMOJI_RE.sub("", text).strip()
    return out or text


NEUTRAL_BUTTONS = os.getenv("NEUTRAL_BUTTONS", "0") == "1"   # 0 (default) = blue buttons everywhere; 1 = plain white/neutral buttons
BLUE_ONLY = os.getenv("BLUE_ONLY", "1") != "0"           # 1 = all buttons blue (set 0 to get green buttons back)
# Premium emoji (brand logos) in buttons and texts are ON by default; PREMIUM_EMOJI=0 turns them all off.
PREMIUM_EMOJI = os.getenv("PREMIUM_EMOJI", "1") != "0"
_TG_EMOJI_RE = re.compile(r'<tg-emoji emoji-id="\d+">(.*?)</tg-emoji>', re.S)


def noanim(text):
    """Replace premium (animated) emoji in an HTML text by their plain emoji."""
    if PREMIUM_EMOJI or not isinstance(text, str) or "<tg-emoji" not in text:
        return text
    return _TG_EMOJI_RE.sub(r"\1", text)


BUTTON_ICONS = PREMIUM_EMOJI and os.getenv("BUTTON_ICONS", "1") != "0"   # premium emoji inside buttons (needs Telegram Premium on the bot owner)


def Btn(text, callback_data=None, style=None, url=None, icon=None, keep=False):
    """Inline button with optional colour ('primary' blue, 'success' green, 'danger' red) and an
    optional premium custom emoji shown before the text (icon = custom emoji ID).
    Colours/icons need a Telegram app released after 9 Feb 2026; older apps show a normal button."""
    kwargs = {"callback_data": callback_data} if url is None else {"url": url}
    extra = {}
    if NEUTRAL_BUTTONS and style in ("primary", "success", "green"):
        style = None                         # plain (white/neutral) buttons; only red (sold out / cancel) stays coloured
    if style is None and BLUE_ONLY and not NEUTRAL_BUTTONS and callback_data != "noop":
        style = "primary"                    # buttons without a colour are blue too
    if style == "success" and BLUE_ONLY:     # every green button becomes blue (red = sold out stays red)
        style = "primary"
    elif style == "green":                   # a button that must stay green (Supply With Us)
        style = "success"
    plain = PLAIN_BUTTONS and not keep         # keep=True: product / folder buttons keep their logo emoji
    if plain:
        icon = None
    elif not icon and BUTTON_ICONS:
        try:
            text, icon = ui_button_icon(text)      # rules the admin set with /emoji
        except Exception:
            pass
    if icon and BUTTON_ICONS and str(icon).isdigit():
        extra["icon_custom_emoji_id"] = str(icon)
    if plain:
        text = plain_label(text)
    if style:
        try:
            return _Btn(text, style=style, api_kwargs=extra or None, **kwargs)
        except TypeError:  # older python-telegram-bot without the style field
            extra["style"] = style
    return _Btn(text, api_kwargs=extra or None, **kwargs)


# ---- main menu (ToolOraX-style): blue inline grid. Optional Railway variables:
#   SUPPLY_URL   - link for the green "Supply With Us" button (hidden when empty)
#   BOTTOM_MENU - 1 (default) = the menu is the blue bottom keyboard; 0 = inline buttons under the welcome text
#   EMOJI_BTN_<NAME>_ID - premium emoji shown inside a menu button (NAME = PRODUCTS, WALLET, ORDERS,
#                         GIFT, PROFILE, API, SUPPORT, LANG, WARRANTY, OTP, WEB, SUPPLY)
BOTTOM_MENU = os.getenv("BOTTOM_MENU", "1") != "0"
SUPPLY_URL = (os.getenv("SUPPLY_URL") or "").strip()


def mbtn(key, label, emoji, callback_data=None, url=None, style="primary"):
    """Menu button: premium icon inside the button when EMOJI_BTN_<key>_ID is set, else a normal emoji."""
    icon = os.getenv(f"EMOJI_BTN_{key}_ID", "").strip()
    if icon.isdigit() and BUTTON_ICONS:
        return Btn(label, callback_data=callback_data, url=url, style=style, icon=icon)
    return Btn(f"{emoji} {label}", callback_data=callback_data, url=url, style=style)


def strip_icons(markup):
    """Same keyboard without premium button icons (used when Telegram refuses them)."""
    if not isinstance(markup, Markup):
        return markup
    rows, changed = [], False
    for row in markup.inline_keyboard:
        new_row = []
        for b in row:
            d = b.to_dict()
            if d.pop("icon_custom_emoji_id", None):
                changed = True
                b = _Btn.de_json(d, None)
            new_row.append(b)
        rows.append(new_row)
    return Markup(rows) if changed else markup


# ---------------------------------------------------------------- small helpers
EMOJI_MENU = {
    "shop": "🛍 Products", "funds": "👛 Wallet", "orders": "🧾 Orders", "promo": "🎁 Gift code",
    "profile": "👤 Profile", "api": "🔑 API Key", "support": "🎧 Support", "settings": "🌐 Language",
    "warranty": "🛡 Warranty", "supplier": "🏭 Supplier",
}
MENU = dict(EMOJI_MENU)     # bottom keyboard menu keeps its emoji; only the inline buttons are text-only
# labels of the old bottom menu still open the right screen for customers who did not send /start yet
LEGACY_MENU = {
    "🛍 Shop": "shop", "💳 Add Funds": "funds", "👤 Profile": "profile", "🧾 My Orders": "orders",
    "🎁 Referral": "ref", "🎧 Support": "support", "⚙️ Settings": "settings", "🔑 Reseller API": "api",
    "🔑 API": "api",
}
MENU_BY_LABEL = {v: k for k, v in MENU.items()}
MENU_BY_LABEL.update({v: k for k, v in EMOJI_MENU.items()})    # keyboards customers already have keep working
MENU_BY_LABEL.update(LEGACY_MENU)
MENU_BY_LABEL.update({re.sub(r"^[^\w]+", "", v).strip(): k for k, v in EMOJI_MENU.items()})   # labels when a premium icon replaces the emoji
MENU_RE = "^(" + "|".join(re.escape(v) for v in MENU_BY_LABEL) + ")$"


def _kb(text, style="primary", icon=None):
    extra = {}
    if style and not NEUTRAL_BUTTONS:
        extra["style"] = style
    if icon and BUTTON_ICONS and str(icon).isdigit():
        extra["icon_custom_emoji_id"] = str(icon)      # premium emoji inside the bottom-menu button
    return KeyboardButton(text, api_kwargs=extra or None)


# Railway variable per bottom-menu button, e.g. EMOJI_BTN_PRODUCTS_ID=5368324170671202286
MENU_ENV_KEYS = {"shop": "PRODUCTS", "funds": "WALLET", "orders": "ORDERS", "promo": "GIFT",
                 "profile": "PROFILE", "api": "API", "support": "SUPPORT", "settings": "LANG",
                 "warranty": "WARRANTY", "supplier": "SUPPLIER"}


def _menu_btn(key, icons=True):
    """Bottom-menu button. Premium icon comes from the EMOJI_BTN_<NAME>_ID variable or from the
    admin's /emoji rules (e.g. '🛍 [premium emoji]' or 'Products [premium emoji]')."""
    label = MENU[key]
    if not (icons and BUTTON_ICONS):
        return _kb(label)
    icon = os.getenv(f"EMOJI_BTN_{MENU_ENV_KEYS[key]}_ID", "").strip()
    if not icon.isdigit():
        try:
            new_label, rule_icon = ui_button_icon(label)
            if rule_icon and str(rule_icon).isdigit():
                icon = str(rule_icon)
        except Exception:
            icon = ""
    if icon.isdigit():
        plain = re.sub(r"^[^\w]+", "", label).strip()
        return _kb(plain, icon=icon)
    return _kb(label)


def main_keyboard(icons=True):
    """Bottom keyboard = the main menu (blue, 2 columns). BOTTOM_MENU=0 removes it instead.
    icons=False builds it without premium icons (fallback when Telegram refuses them)."""
    if not BOTTOM_MENU:
        return ReplyKeyboardRemove()
    k = lambda key: _menu_btn(key, icons)
    rows = [[k("shop"), k("funds")], [k("orders"), k("promo")], [k("profile"), k("api")],
            [k("support"), k("settings")]]
    last = [k("warranty")]
    if netflix_otp.enabled():
        last.append(_kb(netflix_otp.BTN_LABEL))
    rows.append(last)
    if market_bot.enabled():
        rows.append([k("supplier")])
    return ReplyKeyboardMarkup(rows, resize_keyboard=True, is_persistent=True,
                               input_field_placeholder="Choose a menu button…")


START_EFFECT_ID = os.getenv("START_EFFECT_ID", "5044134455711629726")   # ❤️ hearts (🔥 5104841245755180586, 🎉 5046509860389126442, 👍 5107584321108051014)
SHOP_EFFECT_ID = os.getenv("SHOP_EFFECT_ID", "5044134455711629726")     # effect when Products is opened ("" = off)
START_BIG_EMOJI = os.getenv("START_BIG_EMOJI", "⚡")                      # shown big/animated before the welcome ("" = off)


async def show_home(message, uid, language, effect=False):
    """Send the main menu. Without the bottom keyboard, old keyboards are cleared with a message that is deleted at once."""
    if BOTTOM_MENU:
        try:
            if effect and START_EFFECT_ID:
                try:
                    await message.reply_text(welcome_text(language), reply_markup=main_keyboard(), parse_mode=HTML,
                                             message_effect_id=START_EFFECT_ID)
                    return
                except Exception:
                    log.info("message effect not accepted, sending the welcome without it")
            await message.reply_text(welcome_text(language), reply_markup=main_keyboard(), parse_mode=HTML)
        except Exception:      # Telegram refused the premium icons -> send the menu without them
            log.exception("bottom menu with premium icons failed, retrying plain")
            await message.reply_text(welcome_text(language), reply_markup=main_keyboard(icons=False), parse_mode=HTML)
        return
    else:
        try:
            tmp = await message.reply_text("⏳", reply_markup=ReplyKeyboardRemove())
            await tmp.delete()
        except Exception:
            pass
    text, markup = home_view(uid, language)
    if effect and START_EFFECT_ID:
        try:
            await message.reply_text(text, reply_markup=markup, parse_mode=HTML, message_effect_id=START_EFFECT_ID)
            return
        except Exception:
            log.info("message effect not accepted, sending the home screen without it")
    await message.reply_text(text, reply_markup=markup, parse_mode=HTML)


def lang(user_id: int) -> str:
    return db.get_user_language(user_id) or "en"


def is_owner(user_id: int) -> bool:
    return user_id == owner_id()


def is_admin(user_id: int) -> bool:
    return is_owner(user_id) or db.is_admin(user_id)


def admin_ids():
    c = db.conn()
    ids = {r["user_id"] for r in c.execute("SELECT user_id FROM admins").fetchall()}
    c.close()
    if owner_id():
        ids.add(owner_id())
    return ids


def support_ids():
    """Extra Telegram IDs that receive support tickets and can reply to them.
    Set SUPPORT_IDS=123456789,987654321 (Railway variable). Not full admins."""
    out = set()
    for part in os.getenv("SUPPORT_IDS", "").replace(";", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            out.add(int(part))
    return out


def support_username() -> str:
    """Optional public contact, e.g. SUPPORT_USERNAME=@yourname -> shows a 'Chat with support' button."""
    return os.getenv("SUPPORT_USERNAME", "").strip().lstrip("@").replace("https://t.me/", "")


SUPPORT_MAX_OPEN = int(os.getenv("SUPPORT_MAX_OPEN", "3") or 3)      # open tickets one customer may have at once
SUPPORT_HOURS = os.getenv("SUPPORT_HOURS", "").strip()                # e.g. "10am-10pm IST" -> shown after a ticket is created


def esc(x) -> str:
    return html.escape(str(x))


# Telegram custom-emoji IDs supplied by the shop owner. Railway variables can override them.
CUSTOM_EMOJI_IDS = {
    "netflix": os.getenv("EMOJI_NETFLIX_ID", "5069081919279334693").strip(),
    "crunchyroll": os.getenv("EMOJI_CRUNCHYROLL_ID", "5091632048066528487").strip(),
    "spotify": os.getenv("EMOJI_SPOTIFY_ID", "5068818526114939895").strip(),
    "apple_music": os.getenv("EMOJI_APPLE_MUSIC_ID", "5287380220578372452").strip(),
    "duolingo": os.getenv("EMOJI_DUOLINGO_ID", "5069087043175318384").strip(),
    "hbo_max": os.getenv("EMOJI_HBO_MAX_ID", "5298588152485651370").strip(),
    "adobe_express": os.getenv("EMOJI_ADOBE_EXPRESS_ID", "5278589573574703984").strip(),
    "muse_ai": os.getenv("EMOJI_MUSE_AI_ID", "5170554095060124363").strip(),
    "office_365": os.getenv("EMOJI_OFFICE_365_ID", "5267375637303145924").strip(),
    "ilovepdf": os.getenv("EMOJI_ILOVEPDF_ID", "5793968666794005095").strip(),
    "capcut": os.getenv("EMOJI_CAPCUT_ID", "6008121985349979345").strip(),
    "instagram": os.getenv("EMOJI_INSTAGRAM_ID", "5312476345849094587").strip(),
    "canva": os.getenv("EMOJI_CANVA_ID", "5076038705441932295").strip(),
    "nordvpn": os.getenv("EMOJI_NORDVPN_ID", "5460709303755221342").strip(),
    "linkedin": os.getenv("EMOJI_LINKEDIN_ID", "5866084676682125789").strip(),
    "amazon_prime": os.getenv("EMOJI_AMAZON_PRIME_ID", "4947457194304996489").strip(),
    "windows": os.getenv("EMOJI_WINDOWS_ID", "5933550168996581523").strip(),
    "coursera": os.getenv("EMOJI_COURSERA_ID", "5924826149820567437").strip(),
    "protonvpn": os.getenv("EMOJI_PROTONVPN_ID", "5848177124074066676").strip(),
    "steam": os.getenv("EMOJI_STEAM_ID", "5453902695419104908").strip(),
    "gemini": os.getenv("EMOJI_GEMINI_ID", "5262838511161076891").strip(),
    # HMA VPN ID not provided yet.
    "hma": os.getenv("EMOJI_HMA_ID", "").strip(),
}


EMOJI_ALIASES = (
    (("crunchyroll", "crunchy roll", "crunchy"), "crunchyroll"),
    (("netflix",), "netflix"),
    (("spotify",), "spotify"),
    (("apple music",), "apple_music"),
    (("duolingo",), "duolingo"),
    (("hbo max", "max subscription", "max account"), "hbo_max"),
    (("adobe express",), "adobe_express"),
    (("muse ai",), "muse_ai"),
    (("microsoft office", "office 365"), "office_365"),
    (("hma", "hidemyass"), "hma"),
    (("ilovepdf", "i love pdf"), "ilovepdf"),
    (("capcut",), "capcut"),
    (("instagram",), "instagram"),
    (("canva",), "canva"),
    (("nordvpn", "nord vpn"), "nordvpn"),
    (("linkedin",), "linkedin"),
    (("amazon prime", "prime video", "prime"), "amazon_prime"),
    (("windows 11",), "windows"),
    (("coursera",), "coursera"),
    (("proton vpn", "protonvpn"), "protonvpn"),
    (("steam",), "steam"),
    (("gemini",), "gemini"),
)


def product_icon_id(name) -> str:
    """Telegram custom-emoji ID for a product name ('' when none is configured)."""
    key = str(name or "").lower().replace("+", " plus ").replace("&", " and ")
    try:                                   # rules the admin added on the website (Premium emojis page)
        import json
        for r in json.loads(db.get_setting("custom_emojis", "[]") or "[]"):
            if r.get("k") and r["k"] in key and str(r.get("id", "")).isdigit():
                return str(r["id"])
    except Exception:
        pass
    for terms, emoji_key in EMOJI_ALIASES:
        if any(term in key for term in terms):
            emoji_id = CUSTOM_EMOJI_IDS.get(emoji_key, "")
            return emoji_id if emoji_id.isdigit() else ""
    return ""


def product_name_html(name) -> str:
    """Return a safely escaped product name prefixed with its configured Telegram custom emoji."""
    raw = str(name or "")
    emoji_id = product_icon_id(raw)
    if emoji_id and PREMIUM_EMOJI:
        return f'<tg-emoji emoji-id="{emoji_id}">🔹</tg-emoji> {esc(raw)}'
    return esc(raw)


# ---------------------------------------------------------------- in-bot editing (owner/admin)
# Premium emojis typed by an admin are kept as HTML next to the plain text (plain text stays in the
# products table, so buttons, the website and old orders keep working).
import json as _json


def _jload(key, default):
    try:
        data = _json.loads(db.get_setting(key, "") or "")
        return data if isinstance(data, type(default)) else default
    except Exception:
        return default


def fmt_get(pid, field, plain):
    """HTML version of a product text (with premium emojis / formatting) or None when it is stale."""
    e = _jload("fmt_text", {}).get(f"{pid}:{field}")
    if isinstance(e, dict) and e.get("p") == (plain or "").strip() and e.get("h"):
        return noanim(e["h"])
    return None


def fmt_set(pid, field, plain, html_text):
    data = _jload("fmt_text", {})
    if html_text and html_text != html.escape(plain, quote=False):
        data[f"{pid}:{field}"] = {"p": plain, "h": html_text}
    else:
        data.pop(f"{pid}:{field}", None)
    db.set_setting("fmt_text", _json.dumps(data))


def field_html(p, field, plain=None):
    plain = (p[field] if plain is None else plain) or ""
    return fmt_get(p["id"], field, plain) or esc(plain.strip())


def product_icon_for(p) -> str:
    """Button emoji of a product: the one set from the bot first, then the keyword rules."""
    own = str(_jload("prod_icons", {}).get(str(p["id"]), ""))
    return own if own.isdigit() else product_icon_id(p["name"])


def card_name_html(p) -> str:
    """Product name for messages: admin-edited HTML (premium emojis inside) or the icon + plain name."""
    h = fmt_get(p["id"], "name", p["name"])
    if h:
        return noanim(h)
    icon = product_icon_for(p) if PREMIUM_EMOJI else None
    raw = str(p["name"] or "")
    if icon:
        return f'<tg-emoji emoji-id="{icon}">🔹</tg-emoji> {esc(raw)}'
    return esc(raw)


def entities_to_html(text, entities):
    """Telegram message text + entities -> Telegram HTML (keeps premium emojis, bold, italic, links...)."""
    opens, closes = {}, {}
    simple = {"bold": "b", "italic": "i", "underline": "u", "strikethrough": "s", "code": "code",
              "pre": "pre", "spoiler": "tg-spoiler", "blockquote": "blockquote"}
    for e in sorted(entities or [], key=lambda e: (e.offset, -e.length)):
        t = e.type
        if t == "custom_emoji" and e.custom_emoji_id:
            if not PREMIUM_EMOJI:
                continue                      # keep the plain emoji character, drop the animated one
            o, c = f'<tg-emoji emoji-id="{e.custom_emoji_id}">', "</tg-emoji>"
        elif t == "text_link" and e.url:
            o, c = f'<a href="{html.escape(e.url, quote=True)}">', "</a>"
        elif t == "expandable_blockquote":
            o, c = "<blockquote expandable>", "</blockquote>"
        elif t in simple:
            o, c = f"<{simple[t]}>", f"</{simple[t]}>"
        else:
            continue
        opens.setdefault(e.offset, []).append(o)
        closes.setdefault(e.offset + e.length, []).insert(0, c)
    out, pos = [], 0
    for ch in text:
        out.extend(closes.get(pos, []))
        out.extend(opens.get(pos, []))
        out.append(html.escape(ch, quote=False))
        pos += 2 if ord(ch) > 0xFFFF else 1
    out.extend(closes.get(pos, []))
    return "".join(out).strip()


def first_custom_emoji_id(msg) -> str:
    for e in (msg.entities or []):
        if e.type == "custom_emoji" and e.custom_emoji_id:
            return str(e.custom_emoji_id)
    t = (msg.text or "").strip()
    return t if t.isdigit() and 5 <= len(t) <= 30 else ""


CAT_SEP = " / "          # "OTT / Netflix" = brand Netflix inside the type OTT


def norm_cat(c) -> str:
    return CAT_SEP.join(x.strip() for x in (c or "").split(CAT_SEP) if x.strip())


def custom_folders():
    """Folders the admin made with /folders (stored in settings, no code edit needed)."""
    return [x for x in _jload("shop_folders", []) if isinstance(x, str) and x.strip()]


def _sq(t):
    return re.sub(r"[^a-z0-9]", "", (t or "").casefold())


_FI_CACHE = {"t": 0.0, "map": {}}


def explicit_folder_map():
    """{product id: folder name} for products ticked inside a folder on the admin site (cached 2 s)."""
    import time as _t
    if _t.time() - _FI_CACHE["t"] < 2:
        return _FI_CACHE["map"]
    names = set(custom_folders())
    m = {}
    for f, ids in _jload("shop_folder_items", {}).items():
        if f in names and isinstance(ids, list):
            for i in ids:
                try:
                    m.setdefault(int(i), f)
                except (TypeError, ValueError):
                    pass
    _FI_CACHE["t"], _FI_CACHE["map"] = _t.time(), m
    return m


def explicit_folder_of(p):
    return explicit_folder_map().get(p["id"])


def custom_folder_of(p):
    """Name of the admin-made folder this product belongs to: ticked on the site first,
    else (old name-only folders) its name or category contains the folder name."""
    ef = explicit_folder_of(p)
    if ef:
        return ef
    if folder_of(p) is not None:
        return None
    hay = _sq((p["name"] or "") + " " + (p["category"] or ""))
    for f in custom_folders():
        k = _sq(f)
        if k and k in hay:
            return f
    return None


def cat_paths():
    """Every category path incl. parents: 'OTT / Netflix' also gives 'OTT'."""
    seen = []
    for c in db.list_categories():
        parts = [x.strip() for x in c.split(CAT_SEP) if x.strip()]
        for i in range(1, len(parts) + 1):
            pth = CAT_SEP.join(parts[:i])
            if pth not in seen:
                seen.append(pth)
    for f in FOLDER_NAMES + custom_folders():
        if f not in seen:
            seen.append(f)
    return seen


def cat_children(parent=None):
    out = []
    for pth in cat_paths():
        if parent is None:
            if CAT_SEP not in pth:
                out.append(pth)
        elif pth.startswith(parent + CAT_SEP) and CAT_SEP not in pth[len(parent) + len(CAT_SEP):]:
            out.append(pth)
    return out


def _cat_rule_key(category: str) -> str:
    category = category.split(CAT_SEP)[-1]          # emoji rules use the brand / type name only
    k = category.lower().replace("+", " plus ").replace("&", " and ")
    return " ".join(k.split())[:40]


def set_category_icon(category: str, emoji_id: str):
    k = _cat_rule_key(category)
    rules = [r for r in _jload("custom_emojis", []) if isinstance(r, dict) and r.get("k") != k]
    if emoji_id:
        rules.append({"k": k, "id": emoji_id})
    db.set_setting("custom_emojis", _json.dumps(rules))



# ---------------------------------------------------------------- global emoji rules (/emoji)
# emoji_map : {"👤": id}        every 👤 in messages becomes the premium emoji; a button that starts
#                                with 👤 gets it as its icon
# btn_icons : {"binance pay": id}  the button with this text gets the premium emoji as icon
def _norm_emoji(s: str) -> str:
    return s.replace("\ufe0f", "").strip()


def _good_emoji_key(k) -> bool:
    """A rule key can be wrapped in <tg-emoji> only when it is ONE emoji (no spaces, no letters).
    A key like '📉 📦' makes Telegram answer Entity_text_invalid and breaks /emoji."""
    k = str(k or "")
    return bool(k) and not re.search(r"[\s\w]", k) and len(k) <= 12


def ui_button_icon(label: str):
    """(new_label, icon_id) for a button label, applying the admin's /emoji rules."""
    bmap = _jload("btn_icons", {})
    emap = _jload("emoji_map", {})
    if not bmap and not emap or not label:
        return label, None
    plain = re.sub(r"^[^\w]+", "", label).strip()
    squash = lambda t: re.sub(r"[\W_]+", "", t.lower())      # ignore spaces, dots, dashes, brackets ...
    lab = squash(plain)
    items = [(k, str(v)) for k, v in bmap.items() if str(v).isdigit() and squash(k)]
    for k, v in items:                                            # 1) same text
        if squash(k) == lab:
            return plain or label, v
    low = plain.lower()
    for k, v in sorted(items, key=lambda kv: -len(kv[0])):        # 2) label starts with the rule's words
        kk = squash(k)
        if (len(kk) >= 8 and lab.startswith(kk)) or re.match(re.escape(k.lower()) + r"(\W|$)", low):
            return plain or label, v
    norm = _norm_emoji(label)
    for k in sorted(emap, key=len, reverse=True):
        if k and norm.startswith(k) and str(emap[k]).isdigit():
            rest = norm[len(k):].strip()
            return rest or label, str(emap[k])
    return label, None


_PROTECTED = re.compile(r"(<tg-emoji.*?</tg-emoji>|<code>.*?</code>|<pre>.*?</pre>)", re.S)


def _hook_html(hook):
    """Gemini copy -> HTML: first line bold (headline), second line italic. '' when there is none."""
    if not hook:
        return ""
    parts = hook.split("\n", 1)
    out = f"<b>{esc(parts[0])}</b>"
    if len(parts) > 1 and parts[1].strip():
        out += f"\n<i>{esc(parts[1].strip())}</i>"
    return out


def _promo_extra_lines(p):
    """Real delivery / warranty info from the product (only when the admin filled it in)."""
    lines = []
    for icon, label, key in (("⚡", "Delivery", "delivery"), ("🛡", "Warranty", "warranty")):
        if key == "warranty" and not is_manual(p):
            continue
        v = " ".join(str(p[key] or "").split())[:60]
        if v:
            lines.append(f"{icon} {label}: {esc(v)}")
    return lines


def allowed_hook_emojis():
    """Emoji characters that already have a premium/custom emoji rule (so Gemini can use them)."""
    return [k for k, v in _jload("emoji_map", {}).items() if _good_emoji_key(k) and str(v).isdigit() and len(k) <= 4][:30]


def apply_emoji_map(text: str) -> str:
    emap = {k: str(v) for k, v in _jload("emoji_map", {}).items() if _good_emoji_key(k) and str(v).isdigit()}
    if not emap or not PREMIUM_EMOJI:
        return noanim(text)
    pat = re.compile("(" + "|".join(re.escape(k) for k in sorted(emap, key=len, reverse=True)) + ")\ufe0f?")
    parts = _PROTECTED.split(text)
    for i in range(0, len(parts), 2):          # odd parts are protected (code / existing premium emoji)
        parts[i] = pat.sub(lambda m: f'<tg-emoji emoji-id="{emap[m.group(1)]}">{m.group(1)}</tg-emoji>', parts[i])
    return "".join(parts)


ALL_BUTTONS = [
    "Binance Pay", "Crypto · USDT BEP-20 (Instant)", "UPI (30 min)", "Profile", "My Orders", "Referral",
    "Settings", "Support", "API", "Main menu", "Back", "Search", "Add Funds", "Buy", "Other quantity",
    "I Agree — Pay Now", "Confirm", "Cancel", "Check Payment", "Cancel deposit", "Transactions",
    "API Docs", "Create API key", "New API key", "Download docs", "New ticket", "Payment issue",
    "General question", "Bot bug", "Share link", "Submit TXN Hash", "I've paid — send UTR",
    "Browse the shop", "Join channel", "I've joined — Check",
]


async def emojiall_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_admin(uid):
        await update.message.reply_text(tt(lang(uid), "admin_only"))
        return
    context.user_data["await"] = {"type": "emojiall"}
    lst = "\n".join(f"{i}. {esc(n)}" for i, n in enumerate(ALL_BUTTONS, 1))
    await update.message.reply_text(
        "🎨 <b>Emoji for ALL buttons</b>\n\n" + lst +
        "\n\nSend <b>ONE message</b> with premium emojis <b>in this order</b> (1st emoji = button 1, 2nd = button 2 …).\n"
        "• To skip a button put <code>-</code> in its place.\n"
        "• To start from another number begin with it: <code>10: [emoji][emoji]…</code>\n"
        "• Fewer emojis than buttons is fine — the rest stay as they are.\n\n"
        "Works for every button with that text (Back, Cancel, Buy … everywhere). "
        "Product buttons use ✏️ Edit this product, other emojis use /emoji.",
        parse_mode=HTML, reply_markup=Markup([[Btn("✅ Done", callback_data="adm:ed", style="success")]]))


async def emojiall_text(update, context, st):
    msg = update.message
    if not is_admin(update.effective_user.id):
        clear_await(context)
        return
    text = msg.text or ""
    ids = {e.offset: str(e.custom_emoji_id) for e in (msg.entities or [])
           if e.type == "custom_emoji" and e.custom_emoji_id}
    if not ids:
        await msg.reply_text("❌ Send premium emojis in one message (or press Done).")
        return
    start = 1
    m = re.match(r"^\s*(\d{1,3})\s*[:.)]", text)
    seq, pos, skip_to = [], 0, 0
    if m:
        start = max(1, int(m.group(1)))
        skip_to = len(m.group(0))
    chars = list(text)
    ci = 0
    pos = 0
    covered = set()
    for e in (msg.entities or []):
        if e.type == "custom_emoji":
            covered.update(range(e.offset, e.offset + e.length))
    while ci < len(chars):
        ch = chars[ci]
        if ci >= skip_to:
            if pos in ids:
                seq.append(ids[pos])
            elif ch == "-" and pos not in covered:
                seq.append(None)
        pos += 2 if ord(ch) > 0xFFFF else 1
        ci += 1
    bmap = _jload("btn_icons", {})
    n = 0
    for i, eid in enumerate(seq):
        idx = start - 1 + i
        if idx >= len(ALL_BUTTONS):
            break
        if eid:
            bmap[ALL_BUTTONS[idx].lower()] = eid
            n += 1
    db.set_setting("btn_icons", _json.dumps(bmap))
    await msg.reply_text(f"✅ {n} button emoji(s) saved. Open the bot and check. "
                         "Send another message to change more, or press Done.",
                         reply_markup=Markup([[Btn("✅ Done", callback_data="adm:ed", style="success")]]))


def _install_emoji_hook():
    """Every HTML message the bot sends/edits gets the admin's emoji rules applied (safe fallback)."""
    from telegram import Bot
    for name in ("send_message", "edit_message_text"):
        orig = getattr(Bot, name)

        def make(orig):
            async def wrapper(self, *a, **kw):
                text = kw.get("text")
                if isinstance(text, str) and kw.get("parse_mode") == "HTML":
                    try:
                        new = apply_emoji_map(text)
                    except Exception:
                        new = text
                    if new != text:
                        try:
                            return await orig(self, *a, **{**kw, "text": new})
                        except BadRequest as e:
                            if "not modified" in str(e).lower():
                                raise
                return await orig(self, *a, **kw)
            wrapper.__name__ = orig.__name__
            wrapper.__doc__ = orig.__doc__
            return wrapper
        setattr(Bot, name, make(orig))


def emoji_rules_text() -> str:
    emap, bmap = _jload("emoji_map", {}), _jload("btn_icons", {})
    lines = []
    for k, v in list(emap.items())[:40]:
        if _good_emoji_key(k):
            lines.append(f'{k} → <tg-emoji emoji-id="{v}">{k}</tg-emoji>')
        else:                                   # broken rule: show it as text so it can be deleted ("<rule> -")
            lines.append(f'⚠️ {esc(k)} → (invalid rule, delete it: send  {esc(k)} -)')
    for k, v in list(bmap.items())[:40]:
        lines.append(f'button “{esc(k)}” → <tg-emoji emoji-id="{v}">🔹</tg-emoji>')
    return "\n".join(lines) or "— no rules yet —"


EMOJI_HELP = (
    "🎨 <b>Emoji rules</b>\n\n"
    "Send a message with <b>what to change</b>, then the <b>premium emoji</b>:\n"
    "• <code>👤</code> then the premium emoji → every 👤 in the bot (messages + buttons) becomes it\n"
    "• <code>Binance Pay</code> then the premium emoji → that button gets the emoji\n"
    "• Several in one message is fine: <code>👤 [emoji] 💰 [emoji]</code>\n"
    "• Just type the words, no \"+\" needed\n"
    "• To delete a rule send: <code>👤 -</code> or <code>Binance Pay -</code>\n\n"
    "Premium emojis in buttons show only when the bot owner has Telegram Premium.\n\n"
    "<b>Current rules</b>\n{rules}")


async def folders_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/folders  |  /folders add Gemini  |  /folders del Gemini"""
    uid = update.effective_user.id
    if not is_admin(uid):
        await update.message.reply_text(tt(lang(uid), "admin_only"))
        return
    args = context.args or []
    cur = custom_folders()
    if len(args) >= 2 and args[0].lower() in ("add", "del", "remove"):
        name = " ".join(args[1:]).strip()[:30]
        if args[0].lower() == "add":
            if name.casefold() in [c.casefold() for c in cur] or name.casefold() in [f.casefold() for f in FOLDER_NAMES]:
                await update.message.reply_text("That folder already exists.")
                return
            cur.append(name)
        else:
            left = [c for c in cur if c.casefold() != name.casefold()]
            if len(left) == len(cur):
                await update.message.reply_text("No such folder. Send /folders to see the list.")
                return
            cur = left
        db.set_setting("shop_folders", _json.dumps(cur))
        await update.message.reply_text(("✅ Folder added: " if args[0].lower() == "add" else "🗑 Folder removed: ") + name)
        return
    products = db.list_products()
    lines = []
    for f in cur:
        n = sum(1 for p in products if folder_of(p) is None and custom_folder_of(p) == f)
        lines.append(f"📂 {f} — {n} products")
    await update.message.reply_text(
        "Your folders:\n" + ("\n".join(lines) if lines else "(none yet)") +
        "\n\nAdd: /folders add Gemini\nRemove: /folders del Gemini\n\n"
        "Every product whose name or category contains the folder name goes inside it automatically.")


async def emoji_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    if not is_admin(uid):
        await update.message.reply_text(tt(lang(uid), "admin_only"))
        return
    context.user_data["await"] = {"type": "emojirule"}
    await update.message.reply_text(EMOJI_HELP.format(rules=emoji_rules_text()), parse_mode=HTML,
                                    reply_markup=Markup([[Btn("✅ Done", callback_data="adm:ed", style="success")]]))


async def emoji_rule_text(update, context, st):
    msg = update.message
    if not is_admin(update.effective_user.id):
        clear_await(context)
        return
    text = msg.text or ""
    u16 = text.encode("utf-16-le")
    sl = lambda a, b: u16[a * 2:b * 2].decode("utf-16-le", "ignore")
    emap, bmap = _jload("emoji_map", {}), _jload("btn_icons", {})
    done, prev = [], 0
    for e in sorted([e for e in (msg.entities or []) if e.type == "custom_emoji" and e.custom_emoji_id],
                    key=lambda e: e.offset):
        left = re.sub(r"[\s+=:>→\-–]+$", "", sl(prev, e.offset).strip())   # ignore a typed "+", "=", "->" ...
        prev = e.offset + e.length
        if not left:
            continue
        if not re.search(r"\w", left) and len(left) <= 12:
            key = _norm_emoji(left.split()[-1] if left.split() else left)   # '📉 📦' + premium -> only 📦
            if _good_emoji_key(key):
                emap[key] = str(e.custom_emoji_id)
            else:
                continue
        else:
            bmap[" ".join(left.lower().split())[:60]] = str(e.custom_emoji_id)
        done.append(left)
    if not done:
        m = re.match(r"^(.+?)\s+-$", text.strip(), re.S)
        if m:
            t = m.group(1).strip()
            hit = emap.pop(_norm_emoji(t), None) is not None
            hit = (bmap.pop(" ".join(t.lower().split()), None) is not None) or hit
            if hit:
                done.append(t)
                head = "🗑 Removed"
            else:
                await msg.reply_text("❌ No rule found for that.")
                return
        else:
            await msg.reply_text("❌ Send: what to change + a premium emoji (e.g. 👤 then the emoji). Or press Done.")
            return
    else:
        head = "✅ Saved"
    db.set_setting("emoji_map", _json.dumps(emap))
    db.set_setting("btn_icons", _json.dumps(bmap))
    await msg.reply_text(f"{head}: {esc(', '.join(done))}\n\n<b>Current rules</b>\n{emoji_rules_text()}\n\n"
                         "Send more, or press Done.", parse_mode=HTML,
                         reply_markup=Markup([[Btn("✅ Done", callback_data="adm:ed", style="success")]]))


def money(x) -> str:
    return f"{float(x):.2f}"


def inr_fmt(v) -> str:
    """Rupee amount as text: no decimals when it is a whole number, else 2 decimals."""
    v = round(float(v), 2)
    return f"{v:,.0f}" if abs(v - round(v)) < 0.005 else f"{v:,.2f}"


def inr(x) -> str:
    """USDT -> INR text at the admin's current rate."""
    return inr_fmt(float(x) * db.inr_rate())


def rate_text() -> str:
    r = db.inr_rate()
    return f"{r:g}"


def is_manual(p) -> bool:
    return (p["kind"] or "auto") == "manual"


def is_available(p) -> bool:
    return is_manual(p) or p["stock"] > 0


def cat_key(name: str) -> str:
    return f"{zlib.crc32(name.encode()):08x}"


def discount_pct(old, price):
    """Percent off when the product has a higher "old price" set (0 = no discount)."""
    try:
        if old and old > 0 and old > price:
            return int(round((old - price) / old * 100))
    except TypeError:
        pass
    return 0


def status_label(language: str, status: str) -> str:
    key = "st_" + str(status)
    return tt(language, key) if key in TEXT["en"] else str(status)


def parse_tiers():
    tiers = []
    for part in TIERS_ENV.split(","):
        if ":" in part:
            amount, name = part.split(":", 1)
            try:
                tiers.append((float(amount), name.strip()))
            except ValueError:
                pass
    return sorted(tiers, reverse=True)


def tier_for(spent: float, language: str) -> str:
    vip_name, vip_pct = db.vip_level(spent)          # levels set on the admin site (Growth > Settings)
    if vip_name:
        return f"{vip_name} (−{vip_pct:g}%)" if vip_pct else vip_name
    for amount, name in parse_tiers():
        if spent >= amount:
            return name
    return tt(language, "no_tier")


async def drop_bad_icons(bot, markup):
    """One dead emoji ID makes Telegram refuse the whole keyboard. Remove only the dead ones;
    if they cannot be identified, remove all icons."""
    ids = list({d["icon_custom_emoji_id"] for row in markup.inline_keyboard for b in row
                for d in [b.to_dict()] if d.get("icon_custom_emoji_id")})
    try:
        good = set()
        for i in range(0, len(ids), 200):
            good.update(s.custom_emoji_id for s in await bot.get_custom_emoji_stickers(ids[i:i + 200]))
    except Exception as e:
        log.warning("could not check the button emoji IDs: %s", e)
        return strip_icons(markup)
    bad = set(ids) - good
    if not bad:
        return strip_icons(markup)
    log.warning("invalid button emoji IDs, replace these: %s", ", ".join(sorted(bad)))
    rows = []
    for row in markup.inline_keyboard:
        new_row = []
        for b in row:
            d = b.to_dict()
            if d.get("icon_custom_emoji_id") in bad:
                d.pop("icon_custom_emoji_id")
                b = _Btn.de_json(d, None)
            new_row.append(b)
        rows.append(new_row)
    return Markup(rows)


async def edit(q, text, markup=None):
    """Edit the message in place; ignore Telegram's 'message is not modified'."""
    text = noanim(text)
    try:
        await q.edit_message_text(text, reply_markup=markup, parse_mode=HTML, disable_web_page_preview=True)
    except BadRequest as e:
        err = str(e).lower()
        if "not modified" in err:
            return
        if markup is not None and strip_icons(markup) is not markup:
            log.warning("Telegram refused button icons (%s) - sending without them", e)
            await edit(q, text, await drop_bad_icons(q.get_bot(), markup))
            return
        if "no text in the message" in err:   # the UPI screen is a photo (QR): replace it with a new message
            chat = q.message.chat
            try:
                await q.message.delete()
            except Exception:
                pass
            await chat.send_message(text, reply_markup=markup, parse_mode=HTML, disable_web_page_preview=True)
            return
        raise


async def respond(update, text, markup=None):
    """Edit the tapped message (inline button) or send a new one (menu button / typed text)."""
    q = update.callback_query
    text = noanim(text)
    if q:
        await edit(q, text, markup)
    else:
        try:
            await update.effective_message.reply_text(text, reply_markup=markup, parse_mode=HTML,
                                                      disable_web_page_preview=True)
        except BadRequest as e:
            if markup is None or strip_icons(markup) is markup:
                raise
            log.warning("Telegram refused button icons (%s) - sending without them", e)
            try:
                await update.effective_message.reply_text(
                    text, reply_markup=await drop_bad_icons(update.get_bot(), markup), parse_mode=HTML,
                    disable_web_page_preview=True)
            except BadRequest:
                await update.effective_message.reply_text(text, reply_markup=strip_icons(markup), parse_mode=HTML,
                                                          disable_web_page_preview=True)


def clear_await(context):
    context.user_data.pop("await", None)
    context.user_data.pop("manual", None)


def main_menu_row(language):
    return [Btn(tt(language, "main_menu"), callback_data="home", style="primary")]


# ---------------------------------------------------------------- views
def product_button(uid: int, p):
    price = db.get_effective_price(uid, p["id"], p["price"])
    label = f"🟢 {p['name']} | ${money(price)}"
    pct = discount_pct(p["old_price"], price)
    if pct:
        label += f" · 🔻{pct}% OFF"
    if is_available(p):
        if not is_manual(p):
            label += f" · {p['stock']} left"
        return Btn(label, callback_data=f"prod:{p['id']}", style="success")
    return Btn("🔴 " + label.removeprefix("🟢 ") + " · SOLD OUT", callback_data=f"prod:{p['id']}", style="danger")


# Brand folders shown at the top of the grid (everything else stays in the plain 3-column grid).
# (folder name, words that must appear in the product name or category, no spaces)
FOLDERS = [("Netflix", ("netflix",)), ("Spotify", ("spotify",)), ("Crunchyroll", ("crunchyroll", "crunchy")),
           ("Amazon Prime", ("amazonprime", "primevideo", "primevedio")), ("YouTube", ("youtube",)), ("Claude", ("claude",))]
FOLDER_NAMES = [f[0] for f in FOLDERS]


def folder_of(p):
    if explicit_folder_of(p):
        return None            # ticked into an admin-made folder -> not in a brand folder
    sq = re.sub(r"[^a-z0-9]", "", ((p["name"] or "") + " " + (p["category"] or "")).casefold())
    for name, words in FOLDERS:
        if any(w in sq for w in words):
            return name
    return None


FLAT_GRID = os.getenv("FLAT_GRID", "1").strip() != "0"     # 1 = only the 3-column product grid (no category folders)
GRID_COLS = 2
GRID_PAGE_SIZE = 90            # 45 rows x 2 columns = one long page (Telegram max 100 buttons per message)
SHORT_NAME = 20
CAPS_LABELS = os.getenv("CAPS_LABELS", "1").strip() != "0"           # 1 = product / folder button names in CAPITAL LETTERS
FOLDERS_FIRST = os.getenv("FOLDERS_FIRST", "0").strip() == "1"       # 0 = folders and products mixed in one A-Z list; 1 = folders on top


SHORT_TITLES = os.getenv("SHORT_TITLES", "1").strip() != "0"         # 1 = home grid shows only the name: "Avira VPN 3 Month" -> "AVIRA VPN"
SHOW_STOCK = os.getenv("SHOW_STOCK", "0").strip() == "1"             # 1 = show "· 7" (stock left) after the name on the home grid


def _short_title(name: str) -> str:
    """Name up to the first word that has a digit (plan length / quantity): 'Avira VPN 3 Month' -> 'Avira VPN'."""
    if not SHORT_TITLES:
        return name
    out = []
    for w in name.split():
        if re.search(r"\d", w):
            break
        out.append(w)
    t = " ".join(out).rstrip(" -|–—(:,/").strip()
    return t or name


def _caps(t: str) -> str:
    return t.upper() if CAPS_LABELS else t


# Best sellers: shown first (in this order) with a star. Railway: BEST_SELLERS="Netflix,Spotify,Amazon Prime|Prime Video"
# (comma = next item, | = other names for the same item). Empty = no best sellers.
BEST_SELLERS = [[re.sub(r"[^a-z0-9]", "", a.casefold()) for a in g.split("|") if a.strip()]
                for g in os.getenv("BEST_SELLERS", "Netflix,Spotify,Amazon Prime|Prime Video").split(",") if g.strip()]
STAR = os.getenv("BEST_SELLER_STAR", "⭐")


def _pin_rank(name: str):
    """0, 1, 2 ... = position in BEST_SELLERS, None = not a best seller."""
    sq = re.sub(r"[^a-z0-9]", "", (name or "").split(CAT_SEP)[-1].casefold())
    for i, group in enumerate(BEST_SELLERS):
        if any(a and a in sq for a in group):
            return i
    return None


def _star(name: str) -> str:
    return (STAR + " ") if STAR and _pin_rank(name) is not None else ""


def _sort_key(x):
    """Best sellers first, then A-Z (ignores leading emoji / symbols)."""
    name = x if isinstance(x, str) else (x["name"] or "")
    rank = _pin_rank(name)
    name = name.split(CAT_SEP)[-1]
    return (rank if rank is not None else 999, re.sub(r"^[^0-9A-Za-z]+", "", name).casefold())


def _cell(uid: int, x, full: bool = False):
    return category_button(x) if isinstance(x, str) else grid_button(uid, x, full=full)


CAT_PAGE_SIZE = 15             # inside a category: one full-width button per row


def grid_button(uid: int, p, full: bool = False):
    """Product button: premium icon + name (red = sold out). full=True keeps the whole name
    (used inside a category, one button per row, so the plan length e.g. '1 Month' stays visible)."""
    name = _caps((p["name"] or "").strip())
    if full:
        try:                                    # inside a category: show the price after the name
            tail = f" | ${money(db.get_effective_price(uid, p['id'], p['price']))}"
        except Exception:
            tail = ""
        room = 60 - len(tail)
        label = (name if len(name) <= room else name[:room - 1].rstrip() + "…") + tail
    else:
        name = _short_title(name)
        label = name if len(name) <= SHORT_NAME else name[:SHORT_NAME - 1].rstrip() + "…"
        label = _star(name) + label
        if SHOW_STOCK and is_available(p) and not is_manual(p):
            label += f" · {p['stock']}"          # how many are left
    icon = product_icon_for(p)
    if p["id"] in growth_bot.live_flash_ids():
        label = "⚡" + label
    if is_available(p):
        return Btn(label, callback_data=f"prod:{p['id']}", icon=icon, keep=True)
    return Btn(label, callback_data=f"prod:{p['id']}", style="danger", icon=icon, keep=True)


def category_button(c: str):
    """Category button styled exactly like the product grid buttons (dark, premium icon + name)."""
    name = (c or "").split(CAT_SEP)[-1].strip()     # button shows the last part: "OTT / Netflix" -> "Netflix"
    icon = product_icon_id(name)                    # icon lookup uses the original spelling
    name = _caps(name)
    label = name if len(name) <= SHORT_NAME else name[:SHORT_NAME - 1].rstrip() + "…"
    label = _star(name) + label
    if not icon:
        label = "📂 " + label          # no premium icon configured for this name -> plain folder emoji
    return Btn(label, callback_data=f"cat:{cat_key(c)}", icon=icon, keep=True)


def shop_view(uid: int, language: str, category: str = None, page: int = 0):
    products = db.list_products()
    if not products:
        return tt(language, "no_products", shop=esc(shop_name())), Markup([[Btn(tt(language, "btn_search"), callback_data="search", style="primary")]])
    rows = []
    if category is None:
        avail = sum(1 for p in products if is_available(p))
        text = tt(language, "shop_head", avail=avail, total=len(products))
        shown = list(products)
        nav_key = "shop"
        if FLAT_GRID:
            # only the brand folders (Netflix, Spotify ...) + a plain grid of every other product
            have = [f for f in FOLDER_NAMES if any(folder_of(p) == f for p in products)]
            have += [f for f in custom_folders() if f not in have]       # folders made with /folders
            shown = [p for p in products if folder_of(p) is None and custom_folder_of(p) is None]
            if FOLDERS_FIRST:
                if page == 0:
                    for i in range(0, len(have), GRID_COLS):
                        rows.append([category_button(c) for c in have[i:i + GRID_COLS]])
            else:
                shown = shown + have          # folders and products share one A-Z list
        else:
            cats = cat_children(None)
            if cats and page == 0:        # categories (if the admin uses them) are one row of buttons above the grid
                for i in range(0, len(cats), GRID_COLS):
                    rows.append([category_button(c) for c in cats[i:i + GRID_COLS]])
                shown = [p for p in products if not (p["category"] or "").strip()] or []
                # products that belong to a category are opened through that category
    else:
        text = tt(language, "cat_head", cat=esc(category.replace(CAT_SEP, " › ")))
        if category in FOLDER_NAMES:
            shown = [p for p in products if folder_of(p) == category]
        elif category in custom_folders():
            shown = [p for p in products if folder_of(p) is None and custom_folder_of(p) == category]
        else:
            shown = [p for p in products if norm_cat(p["category"]) == category]
        nav_key = f"cat:{cat_key(category)}~"
        kids = [] if (category in FOLDER_NAMES or category in custom_folders()) else cat_children(category)
        if kids and page == 0:         # brands inside this type: one row of buttons above the products
            for i in range(0, len(kids), GRID_COLS):
                rows.append([category_button(c) for c in kids[i:i + GRID_COLS]])
    shown.sort(key=_sort_key)
    in_cat = category is not None
    cols = 1 if in_cat else GRID_COLS
    per_page = CAT_PAGE_SIZE if in_cat else GRID_PAGE_SIZE
    pages = max(1, (len(shown) + per_page - 1) // per_page)
    page = min(max(page, 0), pages - 1)
    chunk = shown[page * per_page:(page + 1) * per_page]
    for i in range(0, len(chunk), cols):
        rows.append([_cell(uid, p, in_cat) for p in chunk[i:i + cols]])
    if pages > 1:
        def target(n):
            return f"shop:{n}" if category is None else f"cat:{cat_key(category)}~{n}"
        rows.append([Btn("‹", callback_data=target(max(page - 1, 0)), style="primary"),
                     Btn(f"{page + 1}/{pages}", callback_data="noop"),
                     Btn("›", callback_data=target(min(page + 1, pages - 1)), style="primary")])
    if category is None:
        rows.append([Btn(tt(language, "btn_search"), callback_data="search", style="primary")])
    else:
        if is_admin(uid):
            rows.append([Btn("✏️ Category emoji", callback_data=f"adm:ce:{cat_key(category)}")])
        up = category.rsplit(CAT_SEP, 1)[0] if CAT_SEP in category else None
        rows.append([Btn(tt(language, "back"), callback_data=(f"cat:{cat_key(up)}" if up else "shop"), style="primary")])
    return text, Markup(rows)


def card_view(uid: int, p, language: str):
    price = db.get_effective_price(uid, p["id"], p["price"])
    pct = discount_pct(p["old_price"], price)
    disc = f"  <s>${money(p['old_price'])}</s> (−{pct}%)" if pct else ""
    if is_manual(p):
        stock = tt(language, "made_to_order")
    else:
        stock = (tt(language, "in_stock") + f" · {p['stock']}") if p["stock"] > 0 else tt(language, "sold_out")
    delivery_value = (p["delivery"] or "").strip() or (tt(language, "default_manual_delivery") if is_manual(p) else "Instant")
    delivery_html = fmt_get(p["id"], "delivery", p["delivery"]) or esc(delivery_value)
    delivery = tt(language, "card_delivery", delivery=delivery_html) if delivery_value else ""
    # warranty is shown only for made-to-order products; for automatic ones it lives in the description
    warranty = ""
    if is_manual(p):
        w_html = fmt_get(p["id"], "warranty", p["warranty"]) or esc((p["warranty"] or "").strip() or tt(language, "none"))
        warranty = "\n🛡 Warranty: <b>" + w_html + "</b>"
    desc_fmt = fmt_get(p["id"], "description", p["description"])
    lines = [l.strip() for l in (p["description"] or "").splitlines() if l.strip()]
    lines = [("✅ " + l) if l[0].isalnum() else l for l in lines]   # one ✅ per point unless it already has an icon
    if desc_fmt:                                   # edited in the bot: keep exactly what the admin wrote
        desc_fmt = re.sub(r"</?blockquote[^>]*>", "", desc_fmt)
        desc_block = tt(language, "card_desc", desc=desc_fmt)
    else:
        desc_block = tt(language, "card_desc", desc=esc("\n".join(lines))) if lines else ""
    text = tt(language, "card", name=card_name_html(p), price=money(price), inr=inr(price), disc=disc, stock=stock,
              delivery=delivery, warranty=warranty, desc=desc_block)
    text += growth_bot.card_extras(uid, p)
    cat = norm_cat(p["category"])
    back = f"cat:{cat_key(cat)}" if cat else "shop"
    rows = []
    if is_available(p):
        rows.append([Btn(tt(language, "btn_buy", price=money(price)), callback_data=f"buy:{p['id']}", style="success")])
    rows.extend(growth_bot.card_rows(uid, p))
    if is_admin(uid):
        rows.append([Btn("✏️ Edit this product", callback_data=f"adm:e:{p['id']}")])
    rows.append([Btn(tt(language, "back"), callback_data=back, style="primary")])
    return text, Markup(rows)


def qty_view(uid: int, p, language: str):
    unit = db.get_effective_price(uid, p["id"], p["price"])
    acct = db.get_account(uid)
    status = tt(language, "in_stock") + f" · {p['stock']}" if p["stock"] > 0 else tt(language, "sold_out")
    text = tt(language, "qty_head", name=card_name_html(p), unit=money(unit), inr=inr(unit),
              bal=money(acct["balance"] or 0), status=status, maxq=p["stock"])
    text += growth_bot.qty_extras(uid, p)
    sizes = [n for n in QTY_PRESETS if n <= p["stock"]]
    rows = []
    for chunk in (sizes[:4], sizes[4:]):
        if chunk:
            rows.append([Btn(str(n), callback_data=f"qty:{p['id']}:{n}", style="primary") for n in chunk])
    rows.extend(growth_bot.qty_rows(p))
    rows.append([Btn(tt(language, "other_qty"), callback_data=f"qtyo:{p['id']}", style="success")])
    rows.append([Btn(tt(language, "back"), callback_data=f"prod:{p['id']}", style="primary")])
    return text, Markup(rows)


def terms_block(p, language: str) -> str:
    """Short 'Terms of Service' box under the order summary (taken from the product's own fields)."""
    lines = []
    delivery = (p["delivery"] or "").strip()
    warranty = (p["warranty"] or "").strip()
    lines.append("🚀 Delivery: " + (esc(delivery) if delivery else ("Instant" if not is_manual(p) else "After you order")))
    if is_manual(p):
        lines.append("🛡 Warranty: " + (esc(warranty) if warranty else tt(language, "none")))
    for l in [x.strip() for x in (p["description"] or "").splitlines() if x.strip()][:6]:
        lines.append(("✅ " + esc(l)) if l[0].isalnum() else esc(l))
    return tt(language, "terms", terms="\n".join(lines))


def calc_view(uid: int, pid: int, qty: int, language: str):
    """Order summary, or None if the product/stock is not available."""
    p = db.get_product(pid)
    if not p or is_manual(p) or qty <= 0 or p["stock"] < qty:
        return None
    info = db.price_info(uid, pid, p["price"], qty, True)
    unit = info["unit"]
    total = round(unit * qty, 2)
    bal = float(db.get_account(uid)["balance"] or 0)
    text = tt(language, "calc", name=card_name_html(p), qty=qty, unit=money(unit), total=money(total), inr=inr(total), bal=money(bal))
    text += growth_bot.calc_extras(uid, p, qty, info, total)
    rows = []
    text += terms_block(p, language)
    if bal + 1e-9 >= total:
        rows.append([Btn(f"💰 Pay via Wallet · ${money(total)}", callback_data=f"bal:{pid}:{qty}", style="success")])
    else:
        text += tt(language, "need_more", need=money(total - bal))
        rows.append([Btn(f"💰 Pay via Wallet · ${money(total)}", callback_data=f"bal:{pid}:{qty}", style="success")])
    rows.append([Btn(f"₮ Pay via USDT · ${money(total)}", callback_data=f"pc:{pid}:{qty}", style="primary")])
    if binance.binance_enabled:
        rows.append([Btn(f"🟡 Pay via Binance Pay · ${money(total)}", callback_data=f"pm:{pid}:{qty}:bpay", style="primary")])
    rows.append([Btn(tt(language, "back"), callback_data=f"buy:{pid}", style="primary")])
    return text, Markup(rows)


def wallet_view(uid: int, language: str):
    bal = db.get_account(uid)["balance"] or 0
    text = tt(language, "wallet", bal=money(bal), inr=inr(bal), rate=rate_text(),
              min=f"{min_deposit():g}", max=f"{max_deposit():g}") + growth_bot.wallet_extra_text()
    rows = []
    if binance.binance_enabled:
        rows.append([Btn(tt(language, "btn_bpay"), callback_data="fm:bpay", style="primary")])
    if binance.bsc_enabled:
        rows.append([Btn(tt(language, "btn_crypto"), callback_data="fm:bsc", style="success")])
    try:
        for net in crypto_nets.active_nets(db):
            if net.get("auto_verify"):
                rows.append([Btn(f"⚡ {net['coin']} · {net['network']} (Auto)", callback_data=f"fm:net:{net['key']}", style="success")])
    except Exception:
        log.exception("could not load configured crypto networks")
    if db.upi_active_count() > 0:
        rows.append([Btn(tt(language, "btn_upi"), callback_data="fm:upi", style="primary")])
    if not rows:
        text += tt(language, "no_methods")
    rows.append([Btn("🎟 Promo code", callback_data="g:promo", style="primary"),
                 Btn("📜 Transactions", callback_data="menu:tx", style="primary")])
    rows.append([Btn("👤 Profile", callback_data="menu:profile", style="primary"),
                 Btn("🧾 My Orders", callback_data="menu:orders", style="primary")])
    rows.append([Btn("🎁 Referral", callback_data="menu:ref", style="primary"),
                 Btn("⚙️ Settings", callback_data="menu:settings", style="primary")])
    rows.append(main_menu_row(language))
    return text, Markup(rows)


def warranty_view(uid: int, language: str):
    custom = (db.get_setting("warranty_text", "") or "").strip()
    body = esc(custom) if custom else tt(language, "warranty_default")
    return tt(language, "warranty", text=body), Markup(growth_bot.warranty_rows() + [
        [Btn("🎧 " + MENU["support"].split(" ", 1)[-1], callback_data="menu:support", style="primary")],
        main_menu_row(language)])


def profile_view(user, language: str):
    acct = db.get_account(user.id)
    uname = f" · @{esc(user.username)}" if user.username else ""
    text = tt(language, "profile", bal=money(acct["balance"] or 0), spent=money(acct["spent"] or 0),
              ref=money(acct["ref_earned"] or 0), tier=esc(tier_for(acct["spent"] or 0, language)),
              name=esc(user.full_name), uname=uname, id=user.id, since=(acct["created_at"] or "")[:10] or "—")
    extra_text, extra_rows = growth_bot.profile_extra(user.id)
    return text + extra_text, Markup([[Btn(tt(language, "btn_orders"), callback_data="menu:orders"),
                                       Btn(tt(language, "btn_tx"), callback_data="menu:tx")],
                                      [Btn(tt(language, "btn_api"), callback_data="api:home")]] + extra_rows)


STATUS_ICON = {"paid": "✅", "processing": "⏳", "pending": "⏳", "failed": "❌", "refunded": "↩️"}


def home_view(uid: int, language: str):
    """Main menu (ToolOraX style): blue two-column grid, full-width website button, green supply button."""
    text = welcome_text(language)
    rows = [
        [mbtn("PRODUCTS", "Products", "🛍", "shop"), mbtn("WALLET", "Wallet", "👛", "menu:funds")],
        [mbtn("ORDERS", "Orders", "🧾", "menu:orders"), mbtn("GIFT", "Gift code", "🎁", "g:promo")],
        [mbtn("PROFILE", "Profile", "👤", "menu:profile"), mbtn("API", "API Key", "🔑", "menu:api")],
        [mbtn("SUPPORT", "Support", "🎧", "menu:support"), mbtn("LANG", "Language", "🌐", "menu:settings")],
    ]
    extra = [mbtn("WARRANTY", "Warranty", "🛡", "menu:warranty")]
    if netflix_otp.enabled():
        extra.append(mbtn("OTP", "Get OTP", "🔑", "otp"))
    rows.append(extra)
    if SUPPLY_URL.startswith("http"):
        rows.append([mbtn("SUPPLY", "Supply With Us", "📦", url=SUPPLY_URL, style="green")])
    return text, Markup(rows)


ORDERS_PAGE = 8


def orders_view(uid: int, language: str, page: int = 0):
    """My Orders: one button per purchase (a bulk purchase is one line), newest first, with paging."""
    page = max(int(page or 0), 0)
    groups, total = db.user_order_groups(uid, ORDERS_PAGE, page * ORDERS_PAGE)
    if not groups and page == 0:
        return (tt(language, "no_orders"),
                Markup([[Btn("🛍 " + tt(language, "browse"), callback_data="shop", style="success")]]))
    pages = max(1, (total + ORDERS_PAGE - 1) // ORDERS_PAGE)
    rows = []
    for g in groups:
        short = str(g["gid"]).replace("ORD-", "")
        nm = (g["name"] or "Product")
        nm = nm if len(nm) <= 16 else nm[:15].rstrip() + "…"
        qty = f" ×{int(g['qty'])}" if int(g["qty"] or 1) > 1 else ""
        label = f"{orders_plus.group_icon(g)} {short} · {nm}{qty} · {orders_plus.group_summary(g)}"
        style = "primary" if int(g["pend"] or 0) else "success"
        rows.append([Btn(label[:60], callback_data=f"ord:{g['gid']}", style=style)])
    if pages > 1:
        rows.append([Btn("‹", callback_data=f"omy:{max(page - 1, 0)}", style="primary"),
                     Btn(f"{page + 1}/{pages}", callback_data="noop"),
                     Btn("›", callback_data=f"omy:{min(page + 1, pages - 1)}", style="primary")])
    try:
        for o in db.unreviewed_orders(uid, 1):
            rows.append([Btn(f"⭐ Rate: {(o['name'] or 'Product')[:28]}", callback_data=f"g:rv:{o['id']}:0")])
    except Exception:
        pass
    rows.append(main_menu_row(language))
    return (f"🧾 <b>My orders</b>\n<i>{total} order(s) · page {page + 1}/{pages}</i>\n"
            "Tap an order to see it or download the file."), Markup(rows)


def order_detail_view(uid: int, gid: str, language: str):
    rows = db.group_orders(uid, gid)
    if not rows:
        return None
    name = rows[0]["pname"] or "Product"
    qty = sum(int(r["quantity"] or 0) for r in rows)
    total = sum(float(r["amount"] or 0) for r in rows)
    done = sum(1 for r in rows if r["status"] == "paid")
    pend = sum(1 for r in rows if r["status"] in ("processing", "pending"))
    bad = sum(1 for r in rows if r["status"] in ("refunded", "failed"))
    summ = ", ".join(x for x in (f"{done} done" if done else "", f"{pend} pending" if pend else "",
                                 f"{bad} refunded" if bad else "") if x) or "-"
    items = db.items_of([r["id"] for r in rows])
    lines = [f"🧾 <b>Order</b> <code>{esc(gid)}</code>",
             f"📦 {esc(name)}" + (f" × {qty}" if qty > 1 else "") + f" · ${money(total)}",
             f"🕒 {esc(orders_plus._date(rows[0]['created_at']))}", f"📊 {esc(summ)}", ""]
    delivered = [it for r in rows for it in items.get(r["id"], [])]
    if delivered:
        if len(delivered) <= 3:
            lines += [f"<code>{esc(it)}</code>" for it in delivered]
        else:
            lines.append(f"📄 {len(delivered)} items delivered - they are in the file.")
    else:
        for r in rows[:40]:
            note = f" - {esc(r['admin_note'])}" if r["admin_note"] else ""
            lines.append(f"{orders_plus.ICON.get(r['status'], '•')} <code>{esc(r['id'])}</code> {esc(r['contact'] or '')}"
                         f" · {orders_plus.word(r['status'])}{note}")
        if len(rows) > 40:
            lines.append(f"… and {len(rows) - 40} more (see the file)")
    markup = Markup([
        [Btn("📄 Download file (TXT)", callback_data=f"otxt:{gid}", style="success")],
        [Btn("🔁 Reorder", callback_data=f"prod:{rows[0]['product_id']}", style="primary"),
         Btn("🛡 Warranty", callback_data="menu:warranty", style="primary")],
        [Btn(tt(language, "back"), callback_data="omy:0", style="primary")]])
    return "\n".join(lines), markup


def _old_orders_view_unused(uid: int, language: str):
    orders = db.user_orders(uid)
    if not orders:
        return (tt(language, "no_orders"),
                Markup([[Btn("🛍 " + tt(language, "browse"), callback_data="shop", style="success")]]))
    rows = "\n".join(
        f"{STATUS_ICON.get(o['status'], '•')} <code>{esc(o['id'])}</code> · {o['quantity']} × {esc(o['name'] or 'Product')} · "
        f"${money(o['amount'])} · {status_label(language, o['status'])}"
        for o in orders)
    return tt(language, "orders", rows=rows), Markup(growth_bot.orders_rows(uid) +
                                                     [[Btn(tt(language, "shop"), callback_data="shop", style="primary")]])


def tx_view(uid: int, language: str):
    txs = db.user_transactions(uid)
    if not txs:
        return tt(language, "no_tx"), Markup([main_menu_row(language)])
    sign = {"deposit": "+", "purchase": "−", "refund": "+"}
    rows = "\n".join(
        f"{tt(language, 'tx_' + t['kind'])} · {sign[t['kind']]}${money(t['amount'])} · {(t['ts'] or '')[:10]}"
        for t in txs)
    return tt(language, "tx", rows=rows), Markup([main_menu_row(language)])


def referral_view(uid: int, bot_username: str, language: str):
    code = db.get_ref_code(uid)
    link = f"https://t.me/{bot_username}?start=ref_{code}"
    acct = db.get_account(uid)
    text = tt(language, "referral", n=db.referral_count(uid), earned=money(acct["ref_earned"] or 0), paid="0.00",
              pct=f"{db.referral_percent():g}", link=esc(link), code=code)
    share = f"https://t.me/share/url?url={quote(link)}&text={quote(tt(language, 'share_text', shop=shop_name()))}"
    return text, Markup([[Btn(tt(language, "btn_share"), url=share, style="success")]] + growth_bot.referral_rows())


def support_view(uid: int, language: str):
    tickets = db.user_tickets(uid)
    if tickets:
        rows = "\n".join(f"🎫 #{t['id']} · {esc(t['kind'] or '')} · {'🟢' if t['status'] == 'open' else '⚪'} {esc(t['status'])}"
                         for t in tickets)
        text = tt(language, "support_list", rows=rows)
    else:
        text = tt(language, "support_none")
    contact = [[Btn("💬 Chat with support", url=f"https://t.me/{support_username()}")]] if support_username() else []
    my = [[Btn(f"🎫 #{t['id']} · {'🟢' if t['status'] == 'open' else '⚪'} {t['kind'] or ''}", callback_data=f"sup:v:{t['id']}")]
          for t in tickets]
    return text, Markup([[Btn(tt(language, "btn_new_ticket"), callback_data="sup:new", style="success")]]
                        + my + contact + growth_bot.support_rows() + [main_menu_row(language)])


def settings_view(uid: int, language: str):
    text = tt(language, "settings", lang=LANG_NAMES.get(language, language))
    return text, Markup([[Btn("🇬🇧 English", callback_data="setlang:en", style="primary"),
                          Btn("🇨🇳 中文", callback_data="setlang:zh", style="primary"),
                          Btn("🇪🇸 Español", callback_data="setlang:es", style="success")],
                         main_menu_row(language)])


def kb_lang():
    return Markup([[Btn("🇬🇧 English", callback_data="lang:en", style="primary"),
                    Btn("🇨🇳 中文", callback_data="lang:zh", style="primary")]])


def delivery_text(language: str, order, items) -> str:
    p = db.get_product_any(order["product_id"])
    name = esc(p["name"]) if p else "Product"
    bal = db.get_account(order["user_id"])["balance"] or 0
    return tt(language, "bought", order=esc(order["id"]), name=name, qty=order["quantity"],
              items="\n".join(f"<code>{esc(i)}</code>" for i in items), bal=money(bal))


def payment_details(method: str, dep_id: str = None) -> str:
    if method.startswith("net:"):
        cfg = binance.network_config(method.split(":", 1)[1]) or {}
        memo = f"\nMemo / tag: <code>{esc(cfg.get('memo'))}</code>" if cfg.get("memo") else ""
        return f"💳 {esc(cfg.get('coin', 'Token'))} ({esc(cfg.get('network', 'Network'))}) address:\n<code>{esc(cfg.get('address', ''))}</code>{memo}\n\nAfter payment, submit the transaction ID for automatic on-chain verification."
    if method == "bpay":
        return f"🟡 Binance Pay ID / UID:\n<code>{esc(binance.pay_id)}</code>\n\nBinance app → Pay → Send → Pay ID, then send the exact amount in USDT."
    net = f" ({esc(binance.deposit_network)})" if binance.deposit_network else ""
    return f"💳 USDT{net} address:\n<code>{esc(binance.order_address(dep_id) if dep_id else binance.deposit_address)}</code>"


def admin_ticket_markup(tid):
    return Markup([[Btn("📜 History", callback_data=f"tkx:h:{tid}"),
                    Btn("✅ Close", callback_data=f"tkx:c:{tid}", style="success")]])


async def notify_admins(context, text, ticket_id=None, photo_id=None):
    markup = admin_ticket_markup(ticket_id) if ticket_id else None
    for cid in (admin_ids() | support_ids()):
        try:
            if photo_id:
                m = await context.bot.send_photo(cid, photo_id, caption=text[:1000], parse_mode=HTML, reply_markup=markup)
            else:
                m = await context.bot.send_message(cid, text, parse_mode=HTML, disable_web_page_preview=True, reply_markup=markup)
            if ticket_id:
                db.link_ticket_msg(cid, m.message_id, ticket_id)
        except Exception:
            log.exception("could not notify admin %s", cid)


# ---------------------------------------------------------------- channel join gate + sales announcements
_channel_cfg_error = {"msg": ""}


def _normalized_channel():
    """Accept @name, -100id, or a pasted https://t.me/name link."""
    ch = (required_channel() or "").strip()
    m = re.match(r"^(?:https?://)?t\.me/([A-Za-z0-9_]{4,})/?$", ch)
    if m:
        return "@" + m.group(1)
    if re.fullmatch(r"[A-Za-z0-9_]{4,}", ch) and not ch.isdigit():
        return "@" + ch
    return ch


async def is_required_channel_member(bot, user_id: int) -> bool:
    """True if joined. False if not joined OR if the check itself failed
    (in that case _channel_cfg_error['msg'] is set so users get a clear message)."""
    _channel_cfg_error["msg"] = ""
    if not required_channel():
        return True
    try:
        import joinexempt_admin
        if joinexempt_admin.is_exempt(db, user_id):
            return True  # admin gave this user a free pass (Join-check exemptions)
    except Exception:
        log.exception("join exemption lookup failed")
    try:
        member = await bot.get_chat_member(_normalized_channel(), user_id)
        if member.status in ("member", "administrator", "creator"):
            return True
        if member.status == "restricted" and getattr(member, "is_member", False):
            return True
        return False  # left / kicked / never joined
    except Exception as exc:
        err = str(exc)
        low = err.lower()
        if "user not found" in low or "participant_id_invalid" in low:
            return False
        log.error("Required channel membership check FAILED for channel %r: %s. "
                  "Fix: make the bot an ADMIN of the channel and use @username or -100... ID.",
                  _normalized_channel(), err)
        _channel_cfg_error["msg"] = err
        return False


def join_channel_markup():
    rows = []
    if required_channel_url():
        rows.append([Btn("📢 Join channel", url=required_channel_url())])
    rows.append([Btn("✅ I've joined — Check", callback_data="joincheck", style="success")])
    return Markup(rows)


async def announce_sale(bot, product_name: str, quantity: int, order_id: str, source: str = "Shop", pid=None):
    """Post the sale announcement to the sales GROUP (SALES_GROUP_ID). Bot must be a member of the group
    and allowed to send messages there."""
    if not sales_channel():
        return
    try:
        markup = None
        uname = (getattr(tenancy.cur(), "bot_username", "") or "").lstrip("@")
        if not uname:
            try:
                uname = (await bot.get_me()).username or ""
            except Exception:
                uname = ""
        p_row, name_html, icon = None, esc(product_name), None
        if pid:                              # premium product logo in the text and on the Buy Now button
            try:
                p_row = db.get_product_any(pid)
                if p_row:
                    name_html = card_name_html(p_row)
                    icon = product_icon_for(p_row) if BUTTON_ICONS else None
            except Exception:
                p_row = None
        if uname:
            markup = Markup([[Btn("Buy Now" if icon else "🛒 Buy Now", url=f"https://t.me/{uname}",
                                  style="green", icon=icon, keep=True)]])
        await bot.send_message(
            chat_id=sales_channel(),
            text=(f"🚀 <b>New Purchase!</b>\n\n"
                  f"📦 Product: <b>{name_html}</b>\n"
                  f"🔢 QTY: <b>{int(quantity)}</b>\n"
                  f"🧾 Order: <code>{esc(order_id)}</code>\n"
                  f"🔗 Source: {esc(source)}\n\n"
                  f"⚡ Auto-delivered instantly!"),
            parse_mode=HTML,
            reply_markup=markup,
            disable_web_page_preview=True,
        )
    except Exception:
        log.exception("Could not post sale update to group %s (is the bot a member of the group "
                      "and allowed to send messages? check SALES_GROUP_ID)", sales_channel())


async def announce_topup(bot, user_id, amount, method="Crypto"):
    """Post 'Wallet Topped Up!' to the sales group (customer id is masked). Never breaks a deposit."""
    try:
        if not sales_channel() or str(db.get_setting("announce_topup", "1")) != "1":
            return
        u = str(user_id)
        masked = f"{u[:2]}***{u[-3:]}" if len(u) > 5 else "***"
        await bot.send_message(
            chat_id=sales_channel(),
            text=(f"💎 <b>Wallet Topped Up!</b>\n\n"
                  f"✅ {masked} added <b>${money(amount)}</b>\n"
                  f"🏦 via <b>{esc(method)}</b>\n\n"
                  f"🚀 <b>Instant credit!</b>"),
            parse_mode=HTML, disable_web_page_preview=True)
    except Exception:
        log.exception("Could not post wallet top-up to the sales group")


async def send_start_screen(message, user, context):
    created = db.ensure_user(user.id, user.username)
    db.set_first_name(user.id, user.first_name)
    language = db.get_user_language(user.id)
    if not language:
        await message.reply_text(tt("en", "welcome", shop=esc(shop_name())), reply_markup=kb_lang(), parse_mode=HTML)
        return
    if START_BIG_EMOJI:                      # lone emoji = big animated emoji in Telegram
        try:
            await message.reply_text(START_BIG_EMOJI)
        except Exception:
            pass
    await show_home(message, user.id, language, effect=True)


# ---------------------------------------------------------------- commands + menu buttons
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    u = update.effective_user
    clear_await(context)
    if shop_closed_for(u.id):
        await update.effective_message.reply_text(closed_text(), parse_mode=HTML)
        return
    if required_channel() and not await is_required_channel_member(context.bot, u.id):
        prompt = "📢 <b>Join our channel first</b>\n\nPlease join the channel and then tap <b>I've joined — Check</b> to use the bot."
        if _channel_cfg_error["msg"]:
            prompt += "\n\n⚠️ <i>Channel check is not set up correctly yet. Please tell the shop admin.</i>"
        await update.effective_message.reply_text(prompt, reply_markup=join_channel_markup(), parse_mode=HTML)
        return
    created = db.ensure_user(u.id, u.username)
    db.set_first_name(u.id, u.first_name)
    if created and context.args and context.args[0].startswith("ref_"):
        referrer = db.user_by_ref_code(context.args[0][4:])
        if referrer:
            db.set_referrer(u.id, referrer)
    await send_start_screen(update.effective_message, u, context)


async def show_menu(update, context, key):
    """Open one of the main screens (works from the bottom menu and from inline buttons)."""
    user = update.effective_user
    uid = user.id
    language = lang(uid)
    clear_await(context)
    if key == "shop":
        text, markup = shop_view(uid, language)
        if SHOP_EFFECT_ID:                  # effects only work on a NEW message, so Products opens as a new message
            try:
                await update.effective_message.reply_text(text, reply_markup=markup, parse_mode=HTML,
                                                          disable_web_page_preview=True,
                                                          message_effect_id=SHOP_EFFECT_ID)
                if update.callback_query is None:
                    return
                return
            except Exception:
                log.info("shop effect not accepted, opening Products normally")
    elif key == "funds":
        text, markup = wallet_view(uid, language)
    elif key == "profile":
        text, markup = profile_view(user, language)
    elif key == "orders":
        text, markup = orders_view(uid, language)
    elif key == "tx":
        text, markup = tx_view(uid, language)
    elif key == "ref":
        text, markup = referral_view(uid, context.bot.username, language)
    elif key == "support":
        text, markup = support_view(uid, language)
    elif key == "settings":
        text, markup = settings_view(uid, language)
    elif key == "warranty":
        text, markup = warranty_view(uid, language)
    elif key == "supplier":
        text, markup = market_bot.home_view(user)
    elif key == "promo":
        context.user_data["await"] = {"type": "promo"}
        await update.effective_message.reply_text(
            "🎁 <b>Gift code</b>\n\nSend your code now.", parse_mode=HTML,
            reply_markup=Markup([[Btn("✖️ Cancel", callback_data="cx", style="danger")]]))
        return
    elif key == "api":
        try:
            text, markup = api_view(uid, language)
            await send_api_screen(update.effective_chat, text, markup)
            return
        except Exception as e:   # never stay silent: log it and tell the owner the real reason
            log.exception("Reseller API menu failed for user %s", uid)
            text = tt(language, "api_error")
            if is_owner(uid):
                text += "\n\nDebug (owner only): " + esc(f"{type(e).__name__}: {str(e)[:300]}")
            markup = Markup([main_menu_row(language)])
    else:
        return
    await respond(update, text, markup)


async def menu_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if shop_closed_for(update.effective_user.id):
        await update.message.reply_text(closed_text(), parse_mode=HTML)
        return
    db.touch_username(update.effective_user.id, update.effective_user.username)
    db.set_first_name(update.effective_user.id, update.effective_user.first_name)
    msg = update.message
    await show_menu(update, context, MENU_BY_LABEL[msg.text])
    try:                                   # remove the tapped label ("Products", "Wallet"...) so the chat does not fill up and jump
        await msg.delete()
    except Exception:
        pass


# ---------------------------------------------------------------- callbacks
async def cb_lang(update, context, arg):
    q = update.callback_query
    db.set_user_language(q.from_user.id, arg, q.from_user.username)
    await q.answer()
    await edit(q, tt(arg, "lang_set"))
    await show_home(q.message, q.from_user.id, arg, effect=True)


async def cb_setlang(update, context, arg):
    q = update.callback_query
    db.set_user_language(q.from_user.id, arg, q.from_user.username)
    await q.answer()
    text, markup = settings_view(q.from_user.id, arg)
    await edit(q, text, markup)
    await q.message.reply_text(tt(arg, "lang_set"), reply_markup=main_keyboard())


async def cb_menu(update, context, arg):
    await update.callback_query.answer()
    await show_menu(update, context, arg)


async def cb_shop(update, context, arg):
    q = update.callback_query
    await q.answer()
    if arg.isdigit():                       # page buttons of the product grid
        text, markup = shop_view(q.from_user.id, lang(q.from_user.id), None, int(arg))
        await edit(q, text, markup)
        return
    await show_menu(update, context, "shop")


async def cb_home(update, context, arg):
    q = update.callback_query
    await q.answer()
    clear_await(context)
    await edit(q, *home_view(q.from_user.id, lang(q.from_user.id)))


async def cb_omy(update, context, arg):
    q = update.callback_query
    await q.answer()
    await edit(q, *orders_view(q.from_user.id, lang(q.from_user.id), int(arg) if arg.isdigit() else 0))


async def cb_ord(update, context, arg):
    q = update.callback_query
    view = order_detail_view(q.from_user.id, arg, lang(q.from_user.id))
    if not view:
        await q.answer("Order not found.", show_alert=True)
        return
    await q.answer()
    await edit(q, *view)


async def cb_otxt(update, context, arg):
    """Send the order file again (.txt): delivered items, or the status of every email."""
    q = update.callback_query
    rows = db.group_orders(q.from_user.id, arg)
    if not rows:
        await q.answer("Order not found.", show_alert=True)
        return
    await q.answer()
    items = db.items_of([r["id"] for r in rows])
    fname, data = orders_plus.build_txt(arg, rows, items, rows[0]["pname"] or "Product")
    await q.message.reply_document(document=io.BytesIO(data), filename=fname, caption=f"📄 Order {arg}")


async def cb_noop(update, context, arg):
    await update.callback_query.answer()


async def cb_fund(update, context, arg):
    await update.callback_query.answer()
    await show_menu(update, context, "funds")


async def cb_cat(update, context, arg):
    q = update.callback_query
    await q.answer()
    language = lang(q.from_user.id)
    key, _, pg = arg.partition("~")
    category = next((c for c in cat_paths() if cat_key(c) == key), None)
    if category is None:
        await show_menu(update, context, "shop")
        return
    text, markup = shop_view(q.from_user.id, language, category, int(pg) if pg.isdigit() else 0)
    await edit(q, text, markup)


async def cb_prod(update, context, arg):
    q = update.callback_query
    language = lang(q.from_user.id)
    await q.answer()           # stop the button spinner right away, build the card after
    p = db.get_product(int(arg))
    if not p:
        return
    clear_await(context)
    text, markup = card_view(q.from_user.id, p, language)
    await edit(q, text, markup)


async def cb_buy(update, context, arg):
    q = update.callback_query
    uid = q.from_user.id
    language = lang(uid)
    p = db.get_product(int(arg))
    if not p or not is_available(p):
        await q.answer(tt(language, "unavailable"), show_alert=True)
        return
    await q.answer()
    if is_manual(p):
        prompt = (p["prompt"] or "").strip() or tt(language, "email_prompt_default")
        context.user_data["await"] = {"type": "email", "pid": p["id"]}
        markup = Markup([[Btn(tt(language, "btn_cancel"), callback_data="cx", style="danger")]])
        await edit(q, tt(language, "email_ask", prompt=esc(prompt)), markup)
    else:
        text, markup = qty_view(uid, p, language)
        await edit(q, text, markup)


async def cb_qty(update, context, arg):
    q = update.callback_query
    pid, qty = arg.split(":")
    language = lang(q.from_user.id)
    view = calc_view(q.from_user.id, int(pid), int(qty), language)
    if not view:
        await q.answer(tt(language, "out"), show_alert=True)
        return
    await q.answer()
    await edit(q, *view)


async def cb_qty_other(update, context, arg):
    q = update.callback_query
    await q.answer()
    context.user_data["await"] = {"type": "qty", "pid": int(arg)}
    await q.message.reply_text(tt(lang(q.from_user.id), "ask_qty"))


def _checkout_intent_table():
    c = db.conn()
    c.execute("CREATE TABLE IF NOT EXISTS checkout_payment_intents (deposit_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, product_id INTEGER NOT NULL, quantity INTEGER NOT NULL, unit_price REAL NOT NULL, created_at TEXT NOT NULL)")
    c.commit(); c.close()


def _checkout_intent(dep_id):
    _checkout_intent_table()
    c = db.conn(); row = c.execute("SELECT * FROM checkout_payment_intents WHERE deposit_id=?", (dep_id,)).fetchone(); c.close()
    return row


async def cb_checkout_networks(update, context, arg):
    q = update.callback_query
    try: pid, qty = (int(x) for x in arg.split(":"))
    except Exception:
        await q.answer("Invalid checkout", show_alert=True); return
    p = db.get_product(pid)
    if not p or is_manual(p) or not is_available(p) or p["stock"] < qty:
        await q.answer(tt(lang(q.from_user.id), "out"), show_alert=True); return
    info = db.price_info(q.from_user.id, pid, p["price"], qty, True)
    total = round(info["unit"] * qty, 2)
    rows = []
    if binance.bsc_enabled:
        rows.append([Btn(f"USDT · {binance.deposit_network or 'BEP-20'}", callback_data=f"pm:{pid}:{qty}:bsc", style="success")])
    for net in crypto_nets.active_nets(db):
        if net.get("auto_verify"):
            rows.append([Btn(f"USDT · {net['network']}", callback_data=f"pm:{pid}:{qty}:net:{net['key']}", style="success")])
    if not rows:
        await q.answer("No auto-verified USDT networks are configured.", show_alert=True); return
    rows.append([Btn("‹ Back", callback_data=f"qty:{pid}:{qty}", style="primary")])
    await q.answer()
    await edit(q, f"₮ <b>Pay via USDT</b>\n\nProduct total: <b>${money(total)}</b>\nChoose your network:", Markup(rows))


async def cb_checkout_method(update, context, arg):
    q = update.callback_query
    parts = arg.split(":")
    try: pid, qty = int(parts[0]), int(parts[1])
    except Exception:
        await q.answer("Invalid checkout", show_alert=True); return
    method = ":".join(parts[2:])
    uid = q.from_user.id; language = lang(uid)
    p = db.get_product(pid)
    if not p or is_manual(p) or not is_available(p) or qty < 1 or p["stock"] < qty:
        await q.answer(tt(language, "out"), show_alert=True); return
    if method == "bpay" and not binance.binance_enabled:
        await q.answer(tt(language, "not_configured"), show_alert=True); return
    if method == "bsc" and not binance.bsc_enabled:
        await q.answer(tt(language, "not_configured"), show_alert=True); return
    if method.startswith("net:"):
        cfg = binance.network_config(method.split(":", 1)[1])
        if not cfg or not cfg.get("auto_verify"):
            await q.answer(tt(language, "not_configured"), show_alert=True); return
    info = db.price_info(uid, pid, p["price"], qty, True)
    total = round(info["unit"] * qty, 2)
    if not (min_deposit() <= total <= max_deposit()):
        await q.answer(f"Direct payment supports ${min_deposit():g}–${max_deposit():g}.", show_alert=True); return
    await q.answer()
    expires = datetime.now(timezone.utc) + timedelta(minutes=deposit_timeout())
    dep_id = db.create_deposit(uid, total, method, expires)
    _checkout_intent_table()
    c = db.conn(); c.execute("INSERT INTO checkout_payment_intents(deposit_id,user_id,product_id,quantity,unit_price,created_at) VALUES(?,?,?,?,?,?)", (dep_id,uid,pid,qty,info["unit"],datetime.now(timezone.utc).isoformat())); c.commit(); c.close()
    try:
        pay = await asyncio.to_thread(binance.create_order, dep_id, total, f"{shop_name()} product {pid} {dep_id}", method)
    except Exception:
        log.exception("Product checkout payment creation failed (%s)", method)
        db.fail_deposit(dep_id)
        c=db.conn(); c.execute("DELETE FROM checkout_payment_intents WHERE deposit_id=?",(dep_id,)); c.commit(); c.close()
        await q.message.reply_text(tt(language, "pay_down")); return
    label = "Binance Pay" if method == "bpay" else (method.split(":",1)[1] if method.startswith("net:") else (binance.deposit_network or "USDT BEP-20"))
    submit = "Submit Order ID" if method == "bpay" else "Submit TXN Hash"
    markup = Markup([[Btn(f"🧾 {submit}", callback_data=f"ftx:{dep_id}", style="success")],
                     [Btn(tt(language, "check"), callback_data=f"fc:{dep_id}")],
                     [Btn(tt(language, "cancel_dep"), callback_data=f"fx:{dep_id}", style="danger")]])
    await q.message.reply_text(f"🛒 <b>Product payment created</b>\n\n📦 {esc(p['name'])} × {qty}\n💰 Pay exactly <b>${money(total)} USDT</b>\n🧾 ID: <code>{esc(dep_id)}</code>\n🌐 Method: <b>{esc(label)}</b>\n\n{payment_details(method, dep_id)}\n\n{f'Payment amount: {esc(pay.get("amount_text", money(total)))}\n' if pay else ''}After payment, submit the reference. Product is delivered only after verification.", parse_mode=HTML, reply_markup=markup)


async def _complete_checkout_intent(bot, dep_id):
    intent = _checkout_intent(dep_id)
    if not intent: return False
    uid, pid, qty, unit = intent["user_id"], intent["product_id"], intent["quantity"], intent["unit_price"]
    result = await asyncio.to_thread(db.buy_with_balance, uid, pid, qty, unit)
    if not isinstance(result, tuple):
        # Payment is verified and credited; if stock changed, funds remain safely in the wallet.
        try: await bot.send_message(uid, "Payment verified, but stock changed before fulfillment. The paid amount is in your wallet; contact support if needed.")
        except Exception: pass
        c=db.conn(); c.execute("DELETE FROM checkout_payment_intents WHERE deposit_id=?",(dep_id,)); c.commit(); c.close(); return False
    order_id, items = result
    c=db.conn(); c.execute("DELETE FROM checkout_payment_intents WHERE deposit_id=?",(dep_id,)); c.commit(); c.close()
    order=db.get_order(order_id); product=db.get_product_any(pid)
    await announce_sale(bot, product["name"] if product else "Product", qty, order_id, "Telegram bot · direct payment", pid=pid)
    language=lang(uid)
    try:
        await bot.send_message(uid, delivery_text(language, order, items), parse_mode=HTML)
    except Exception:
        log.exception("Could not send direct checkout delivery for %s", order_id)
    return True


async def cb_bal(update, context, arg):
    """Pay an auto-delivery order from the wallet."""
    q = update.callback_query
    pid, qty = (int(x) for x in arg.split(":"))
    uid = q.from_user.id
    language = lang(uid)
    p = db.get_product(pid)
    if not p or is_manual(p) or qty <= 0:
        await q.answer(tt(language, "out"), show_alert=True)
        return
    info = db.price_info(uid, pid, p["price"], qty, True)
    unit = info["unit"]
    result = await asyncio.to_thread(db.buy_with_balance, uid, pid, qty, unit)
    if result == "balance":
        await q.answer()
        view = calc_view(uid, pid, qty, language)
        if view:
            await edit(q, *view)
        return
    if result == "stock":
        await q.answer(tt(language, "out"), show_alert=True)
        return
    await q.answer()
    order_id, items = result
    if info["promo_code"]:
        await asyncio.to_thread(db.promo_consume, uid)
    order = db.get_order(order_id)
    p_sold = db.get_product_any(pid)
    await announce_sale(context.bot, p_sold["name"] if p_sold else "Product", qty, order_id, "Telegram bot", pid=pid)
    rows = []
    cdk_btn = None
    try:       # Netflix key (CDK): one tap opens the CDK bot and redeems the key
        import cdk_portal
        _lnk = cdk_portal.redeem_link(items)
        if _lnk:
            cdk_btn = Btn("🎬 Redeem key", url=_lnk, style="success")
            rows.append([cdk_btn])
    except Exception:
        log.exception("could not add the Redeem key button")
    try:       # Netflix profile (or any order with a registered OTP mail): "Get OTP" button under the delivery
        c = db.conn()
        has_grant = c.execute("SELECT 1 FROM sqlite_master WHERE name='otp_grants'").fetchone() and \
            c.execute("SELECT 1 FROM otp_grants WHERE order_id=? LIMIT 1", (order_id,)).fetchone()
        c.close()
        if (has_grant or "netflix" in ((p_sold["name"] if p_sold else "") or "").casefold()) and not cdk_btn:
            rows.append([Btn("🔑 Get OTP", callback_data="otp", style="primary")])
    except Exception:
        log.exception("could not add the Get OTP button")
    rows.append([Btn("🛍 " + tt(language, "browse"), callback_data="shop", style="success")])
    markup = Markup(rows)
    if len(items) > 3:        # long orders: items go in the file, the chat message stays short
        await edit(q, delivery_text(language, order, ["file below ⬇️"]), markup)
    else:
        await edit(q, delivery_text(language, order, items), markup)
    try:
        fname, data = orders_plus.build_txt(order_id, db.group_orders(uid, order_id), db.items_of([order_id]),
                                            p_sold["name"] if p_sold else "Product")
        await q.message.reply_document(document=io.BytesIO(data), filename=fname, caption=f"📄 Order {order_id}")
    except Exception:
        log.exception("could not send the order file")


async def cb_cancel_flow(update, context, arg):
    q = update.callback_query
    await q.answer()
    clear_await(context)
    await edit(q, tt(lang(q.from_user.id), "cancelled"))


async def cb_manual_ok(update, context, arg):
    """Confirm a made-to-order purchase: hold the money and queue the order."""
    q = update.callback_query
    uid = q.from_user.id
    language = lang(uid)
    pending = context.user_data.get("manual")
    if not pending:
        await q.answer()
        return
    p = db.get_product(pending["pid"])
    if not p or not is_manual(p):
        await q.answer(tt(language, "unavailable"), show_alert=True)
        return
    info = db.price_info(uid, p["id"], p["price"], 1, True)
    unit = info["unit"]
    contacts = pending.get("contacts") or [pending["contact"]]
    result = db.buy_manual_bulk(uid, p["id"], unit, contacts)
    if result == "balance":
        await q.answer()
        need = unit * len(contacts) - float(db.get_account(uid)["balance"] or 0)
        markup = Markup([[Btn(tt(language, "btn_addfunds"), callback_data="fund", style="success")], main_menu_row(language)])
        await edit(q, tt(language, "need_more", need=money(max(need, 0))).strip(), markup)
        return
    await q.answer()
    context.user_data.pop("manual", None)
    if info["promo_code"]:
        db.promo_consume(uid)
    gid, sub_ids = result
    n = len(contacts)
    delivery = (p["delivery"] or "").strip() or tt(language, "default_manual_delivery")
    placed_contact = "\n".join(f"{sid} · {c}" for sid, c in zip(sub_ids, contacts)) if n > 1 else contacts[0]
    await edit(q, tt(language, "placed", order=esc(gid), name=card_name_html(p) + (f" × {n}" if n > 1 else ""),
                     contact=esc(placed_contact), delivery=esc(delivery)),
               Markup([[Btn("📦 My orders", callback_data="menu:orders", style="success")], main_menu_row(language)]))
    if manual_alerts():
        u = q.from_user
        site = public_url()
        who = f"@{esc(u.username)}" if u.username else esc(u.full_name)
        await notify_admins(context,
                            f"🆕 <b>New order to deliver</b>\n\n🧾 <code>{esc(gid)}</code>{f' ({n} orders)' if n > 1 else ''}\n📦 {esc(p['name'])} · ${money(unit)}{' each' if n > 1 else ''}\n"
                            f"📧 <code>{esc(chr(10).join(contacts))}</code>\n👤 {who} ({u.id})\n\n"
                            + (f"Open: {esc(site)}/manual" if site else "Open the admin site → Pending orders."))


async def cb_search(update, context, arg):
    q = update.callback_query
    await q.answer()
    language = lang(q.from_user.id)
    context.user_data["await"] = {"type": "search"}
    await edit(q, tt(language, "search_ask"), Markup([[Btn(tt(language, "back"), callback_data="shop", style="primary")]]))


async def cb_fund_method(update, context, arg):
    q = update.callback_query
    language = lang(q.from_user.id)
    if arg == "upi":
        if db.upi_active_count() == 0:
            await q.answer(tt(language, "upi_none"), show_alert=True)
            return
        await q.answer()
        context.user_data["await"] = {"type": "amount", "method": "upi"}
        await edit(q, tt(language, "ask_amount_upi", rate=rate_text(), min=f"{min_deposit():g}", max=f"{max_deposit():g}"),
                   Markup([[Btn(tt(language, "back"), callback_data="fund", style="primary")]]))
        return
    valid = arg in ("bsc", "bpay")
    if arg == "bsc" and not binance.bsc_enabled: valid = False
    if arg == "bpay" and not binance.binance_enabled: valid = False
    if arg.startswith("net:"):
        cfg = binance.network_config(arg.split(":", 1)[1])
        valid = bool(cfg and cfg.get("auto_verify"))
    if not valid:
        await q.answer(tt(language, "not_configured"), show_alert=True)
        return
    await q.answer()
    context.user_data["await"] = {"type": "amount", "method": arg}
    name = tt(language, "btn_bpay" if arg == "bpay" else "btn_crypto")
    await edit(q, tt(language, "ask_amount", method=esc(name), min=f"{min_deposit():g}", max=f"{max_deposit():g}"),
               Markup([[Btn(tt(language, "back"), callback_data="fund", style="primary")]]))


async def cb_dep_check(update, context, arg):
    q = update.callback_query
    uid = q.from_user.id
    language = lang(uid)
    dep = db.get_deposit(arg)
    if not dep or dep["user_id"] != uid:
        await q.answer()
        return
    if dep["status"] == "paid":
        await q.answer()
        return
    if dep["status"] == "failed":
        await q.answer()
        await q.message.reply_text(tt(language, "dep_expired"))
        return
    if datetime.now(timezone.utc) >= datetime.fromisoformat(dep["expires_at"]):
        db.fail_deposit(arg)
        binance.release(arg)
        await q.answer()
        await edit(q, tt(language, "dep_expired"))
        return
    try:
        status = await asyncio.to_thread(binance.query_order, arg)
    except Exception:
        await q.answer(tt(language, "check_down"), show_alert=True)
        return
    if status != "PAID":
        await q.answer(tt(language, "not_yet"), show_alert=True)
        return
    amount = db.credit_deposit(arg)
    if amount is not None:
        await _complete_checkout_intent(context.bot, arg)
    await q.answer()
    if amount is None:
        return
    await announce_topup(context.bot, uid, amount, "Crypto")
    bal = db.get_account(uid)["balance"] or 0
    await edit(q, tt(language, "dep_paid", amount=money(amount), bal=money(bal)),
               Markup([[Btn("🛍 " + tt(language, "browse"), callback_data="shop", style="success")]]))


async def cb_dep_txhash(update, context, arg):
    q = update.callback_query
    uid = q.from_user.id
    language = lang(uid)
    dep = db.get_deposit(arg)
    if not dep or dep["user_id"] != uid or not (dep["method"] in ("bsc", "bpay") or str(dep["method"]).startswith("net:")) or dep["status"] != "pending":
        await q.answer()
        return
    await q.answer()
    context.user_data["await"] = {"type": "txhash", "dep": arg}
    if dep["method"] == "bpay":
        ask = "Send your <b>Binance Order ID</b> (the number shown in the Binance Pay payment details)."
    elif str(dep["method"]).startswith("net:"):
        _key = str(dep["method"]).split(":", 1)[1]
        _cfg = binance.network_config(_key) or {}
        _is_tron = "trc" in str(_cfg.get("network", "")).lower() or "tron" in str(_cfg.get("network", "")).lower()
        ask = ("Send your <b>TRON transaction ID (TXID)</b> — exactly 64 hexadecimal characters, without 0x."
               if _is_tron else tt(language, "txhash_ask", confirmations=3))
    else:
        ask = tt(language, "txhash_ask", confirmations=3)
    await q.message.reply_text(ask, parse_mode=HTML,
        reply_markup=Markup([[Btn(tt(language, "btn_cancel"), callback_data="cx", style="danger")]]))


async def cb_dep_cancel(update, context, arg):
    q = update.callback_query
    await q.answer()
    dep = db.get_deposit(arg)
    if not dep or dep["user_id"] != q.from_user.id:
        return
    if dep["status"] in ("pending", "upi_open"):
        db.fail_deposit(arg)
        binance.release(arg)
    await edit(q, tt(lang(q.from_user.id), "cancelled"), Markup([main_menu_row(lang(q.from_user.id))]))


async def cb_upi_paid(update, context, arg):
    """Customer tapped 'I've paid' -> ask for the UTR."""
    q = update.callback_query
    uid = q.from_user.id
    language = lang(uid)
    dep = db.get_deposit(arg)
    if not dep or dep["user_id"] != uid:
        await q.answer()
        return
    if dep["status"] != "upi_open":
        await q.answer(tt(language, "utr_closed"), show_alert=True)
        return
    await q.answer()
    context.user_data["await"] = {"type": "utr", "dep": arg}
    await q.message.reply_text(tt(language, "utr_ask", inr=inr_fmt(dep["inr_amount"])),
                               parse_mode=HTML,
                               reply_markup=Markup([[Btn(tt(language, "btn_cancel"), callback_data="cx", style="danger")]]))


def upi_site_hint() -> str:
    url = public_url()
    link = f'<a href="{url}/upipay">admin site → UPI payments</a>' if url else "admin site → UPI payments"
    return f"\n\n👉 Verify and approve on the {link} (not in the bot)."


def upi_admin_text(d, extra: str = "") -> str:
    user = db.find_users(str(d["user_id"]))
    uname = f"@{esc(user[0]['username'])} · " if user and user[0]["username"] else ""
    return (f"🏦 <b>New UPI payment waiting</b>\n\n🧾 <code>{esc(d['id'])}</code>\n"
            f"👤 {uname}<code>{d['user_id']}</code>\n"
            f"💵 <b>₹{inr_fmt(d['inr_amount'])}</b> → <b>${money(d['amount'])}</b> (₹{d['rate']:g}/USDT)\n"
            f"🔢 UTR: <code>{esc(d['utr'] or '-')}</code>\n📲 UPI: <code>{esc(d['upi_id'] or '-')}</code>{extra}")


async def cb_support(update, context, arg):
    q = update.callback_query
    await q.answer()
    language = lang(q.from_user.id)
    if arg == "new":
        markup = Markup([[Btn(tt(language, "k_pay"), callback_data="sup:k:pay")],
                         [Btn(tt(language, "k_gen"), callback_data="sup:k:gen")],
                         [Btn(tt(language, "k_bug"), callback_data="sup:k:bug")],
                         [Btn(tt(language, "btn_cancel"), callback_data="cx", style="danger")]])
        await edit(q, tt(language, "ticket_kind"), markup)
    elif arg.startswith("k:"):
        kind = arg[2:]
        if kind not in ("pay", "gen", "bug"):
            return
        if db.count_open_tickets(q.from_user.id) >= SUPPORT_MAX_OPEN:
            await edit(q, f"⚠️ You already have {SUPPORT_MAX_OPEN} open tickets. Please open one of them and reply there, "
                          "or close the ones that are solved.",
                       Markup([[Btn("🎧 My tickets", callback_data="menu:support")], main_menu_row(language)]))
            return
        context.user_data["await"] = {"type": "ticket", "kind": kind}
        await edit(q, tt(language, "ticket_describe"),
                   Markup([[Btn(tt(language, "btn_cancel"), callback_data="cx", style="danger")]]))
    elif arg.startswith(("v:", "r:", "c:", "rate:")):
        await _ticket_user_action(q, context, language, arg)


def _ticket_thread_text(tid, limit=6):
    t = db.get_ticket(tid)
    msgs = db.ticket_msgs(tid)[-limit:]
    lines = []
    for m in msgs:
        who = "🧑 You" if m["sender"] == "user" else "🎧 Support"
        body = esc((m["text"] or "")[:500]) + (" 📷" if m["photo_id"] else "")
        lines.append(f"<b>{who}</b>\n{body}")
    state = "🟢 open" if t["status"] == "open" else "⚪ closed"
    return f"🎫 <b>Ticket #{tid}</b> · {esc(t['kind'] or '')} · {state}\n\n" + "\n\n".join(lines)


def rating_markup(tid):
    return Markup([[Btn("⭐" * n, callback_data=f"sup:rate:{tid}:{n}") for n in (1, 2, 3)],
                   [Btn("⭐" * n, callback_data=f"sup:rate:{tid}:{n}") for n in (4, 5)]])


async def close_ticket_flow(context, tid, by="admin"):
    """Close a ticket and ask the customer for a rating (only if it was open)."""
    t = db.get_ticket(tid)
    if not t or t["status"] != "open":
        return False
    db.set_ticket_status(tid, "closed", by)
    try:
        await context.bot.send_message(
            t["user_id"], f"✅ <b>Ticket #{tid} closed</b>\n\nHow was our support? Tap a rating below.\n"
                          "<i>Need more help? Just open a new ticket from Support.</i>",
            parse_mode=HTML, reply_markup=rating_markup(tid))
    except Exception:
        log.warning("could not send the rating request for ticket %s", tid)
    return True


async def _ticket_user_action(q, context, language, arg):
    uid = q.from_user.id
    kind, _, rest = arg.partition(":")
    if kind == "rate":
        tid_s, _, n_s = rest.partition(":")
        t = db.get_ticket(int(tid_s)) if tid_s.isdigit() else None
        if t and t["user_id"] == uid and n_s.isdigit() and 1 <= int(n_s) <= 5 and db.set_ticket_rating(t["id"], uid, n_s):
            await edit(q, f"🙏 Thanks for rating ticket #{t['id']}: {'⭐' * int(n_s)}")
        else:
            await edit(q, "🙏 Thanks, your rating was already saved.")
        return
    t = db.get_ticket(int(rest)) if rest.isdigit() else None
    if not t or t["user_id"] != uid:
        await edit(q, "Ticket not found.", Markup([main_menu_row(language)]))
        return
    tid = t["id"]
    back = [Btn("🎧 My tickets", callback_data="menu:support")]
    if kind == "v":
        rows = []
        if t["status"] == "open":
            rows.append([Btn("✍️ Reply", callback_data=f"sup:r:{tid}", style="primary"),
                         Btn("✅ Mark solved", callback_data=f"sup:c:{tid}", style="success")])
        rows.append(back)
        await edit(q, _ticket_thread_text(tid), Markup(rows))
    elif kind == "r":
        if t["status"] != "open":
            db.set_ticket_status(tid, "open")           # replying to a closed ticket re-opens it
        context.user_data["await"] = {"type": "tkreply", "tid": tid}
        await edit(q, f"✍️ <b>Reply to ticket #{tid}</b>\n\nSend your message now. You can attach a photo.",
                   Markup([[Btn(tt(language, "btn_cancel"), callback_data="cx", style="danger")]]))
    elif kind == "c":
        await close_ticket_flow(context, tid, "user")
        await edit(q, f"✅ Ticket #{tid} marked as solved.", Markup([back]))
        who = f"@{esc(q.from_user.username)}" if q.from_user.username else esc(q.from_user.full_name)
        await notify_admins(context, f"✅ Ticket #{tid} was marked solved by the customer ({who}).")


async def cb_ticket_admin(update, context, arg):
    """Buttons under a ticket notification (owner / admins / support IDs)."""
    q = update.callback_query
    uid = q.from_user.id
    if not (is_admin(uid) or uid in support_ids()):
        await q.answer("Not allowed.", show_alert=True)
        return
    kind, _, tid_s = arg.partition(":")
    if not tid_s.isdigit() or not db.get_ticket(int(tid_s)):
        await q.answer("Ticket not found.", show_alert=True)
        return
    tid = int(tid_s)
    if kind == "h":
        await q.answer()
        await q.message.reply_text(_ticket_thread_text(tid, limit=10), parse_mode=HTML)
    elif kind == "c":
        done = await close_ticket_flow(context, tid, "admin")
        await q.answer("Ticket closed." if done else "Already closed.")
        if done:
            try:
                await q.edit_message_reply_markup(reply_markup=Markup([[Btn(f"✅ Closed by {esc(q.from_user.first_name)}", callback_data=f"tkx:h:{tid}")]]))
            except Exception:
                pass


def _api_key_info(uid: int):
    """(html-safe key to show, note). Old keys made before key storage cannot be shown."""
    try:
        k = reseller_api.get_key_for_user(uid)
    except Exception:
        k = None
    note = "" if k else ("\n\nℹ️ Your key is hidden because it was created before this update. "
                         "Tap 🔄 New API key once and it will show here from then on.")
    return esc(k or "YOUR_API_KEY"), note


async def send_api_screen(chat, text: str, markup=None, old_message=None):
    """Send a branded API banner followed by the working API details and buttons."""
    if old_message is not None:
        try:
            await old_message.delete()
        except Exception:
            pass
    banner = os.path.join(os.path.dirname(os.path.abspath(__file__)), "api_banner.png")
    try:
        if os.path.isfile(banner):
            with open(banner, "rb") as photo:
                await chat.send_photo(
                    photo=photo,
                    caption="🔷 <b>DigiTaStore · Reseller API</b>\nConnect your own website, app or Telegram bot.",
                    parse_mode=HTML,
                )
    except Exception:
        log.exception("Could not send reseller API banner")
    await chat.send_message(text, reply_markup=markup, parse_mode=HTML,
                            disable_web_page_preview=True)


def api_view(uid: int, language: str):
    reseller_api.init_schema()   # safe to repeat
    r = reseller_api.get_reseller_by_user(uid)
    if not r:
        return tt(language, "api_intro"), Markup([[Btn(tt(language, "btn_api_new"), callback_data="api:new", style="success")],
                                                  [Btn(tt(language, "btn_api_docs"), callback_data="api:docs1")],
                                                  main_menu_row(language)])
    if not r["active"]:
        return tt(language, "api_disabled"), Markup([main_menu_row(language)])
    key_html, keynote = _api_key_info(uid)
    base = API_BASE_URL or ""
    docs_html = (f'<a href="{esc(base)}/api/docs">{esc(base)}/api/docs</a>' if base
                 else "(ask the admin for the site link)")
    text = tt(language, "api_home", bal=money(reseller_api.wallet_balance(uid)), disc=f"{float(r['price_discount'] or 0):g}",
              url=esc(base or "(ask the admin for the site link)"), key=key_html, keynote=keynote, docs=docs_html)
    docs_row = []
    if base:
        docs_row.append(Btn(tt(language, "btn_api_opendocs"), url=base + "/api/docs"))
    docs_row.append(Btn(tt(language, "btn_api_quick"), callback_data="api:docs1"))
    return text, Markup([[Btn(tt(language, "btn_api_regen"), callback_data="api:regen", style="danger")],
                         docs_row,
                         [Btn(MENU["funds"], callback_data="menu:funds", style="success")],
                         main_menu_row(language)])


async def cb_api(update, context, arg):
    q = update.callback_query
    uid = q.from_user.id
    language = lang(uid)
    await q.answer()
    chat = q.message.chat
    try:
        reseller_api.init_schema()
        if arg == "home":
            text, markup = api_view(uid, language)
            await send_api_screen(chat, text, markup, old_message=q.message)
        elif arg in ("docs1", "docs2", "docs3"):
            n = int(arg[-1])
            nav = []
            if n > 1:
                nav.append(Btn("◀️", callback_data=f"api:docs{n - 1}"))
            if n < 3:
                nav.append(Btn("▶️", callback_data=f"api:docs{n + 1}"))
            await edit(q, tt(language, f"api_docs_{n}", url=esc(API_BASE_URL or "https://YOUR-DOMAIN"), key=_api_key_info(uid)[0]),
                       Markup([nav, [Btn(tt(language, "btn_docs_dl"), callback_data="api:dl")],
                               [Btn(tt(language, "btn_api"), callback_data="api:home")]]))
        elif arg == "dl":
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "API_DOCS.md")
            with open(path, "r", encoding="utf-8") as fh:
                body = fh.read().replace("https://YOUR-DOMAIN", API_BASE_URL or "https://YOUR-DOMAIN")
            my_key = await asyncio.to_thread(reseller_api.get_key_for_user, uid)
            if my_key:
                body = body.replace("YOUR_KEY", my_key)
            bio = io.BytesIO(body.encode("utf-8"))
            bio.name = "API_DOCS.md"
            await chat.send_document(bio, caption="📄 Reseller API docs")
        elif arg == "new":
            key = await asyncio.to_thread(reseller_api.create_for_user, uid, q.from_user.full_name)
            if not key:   # already has an account
                text, markup = api_view(uid, language)
                await edit(q, text, markup)
                return
            # The key goes in its OWN message (no buttons), so nothing can edit it away.
            await chat.send_message(tt(language, "api_key_new", key=key), parse_mode=HTML)
            await edit(q, tt(language, "api_key_sent"), Markup([[Btn(tt(language, "btn_api"), callback_data="api:home", style="primary")]]))
        elif arg == "regen":
            await edit(q, tt(language, "api_regen_ask"),
                       Markup([[Btn(tt(language, "btn_api_regen_ok"), callback_data="api:regok", style="danger"),
                                Btn(tt(language, "btn_cancel"), callback_data="api:home")]]))
        elif arg == "regok":
            key = await asyncio.to_thread(reseller_api.regenerate_key, uid)
            if not key:
                text, markup = api_view(uid, language)
                await edit(q, text, markup)
                return
            await chat.send_message(tt(language, "api_key_new", key=key), parse_mode=HTML)
            await edit(q, tt(language, "api_key_replaced"), Markup([[Btn(tt(language, "btn_api"), callback_data="api:home", style="primary")]]))
    except Exception as e:
        log.exception("API screen failed (arg=%s, user=%s)", arg, uid)
        try:
            await chat.send_message(tt(language, "api_error"))
            if is_owner(uid):   # owner sees the real reason so it can be fixed quickly
                await chat.send_message(f"Debug (owner only): action={arg} {type(e).__name__}: {str(e)[:300]}")
        except Exception:
            pass


_install_emoji_hook()

ADM_FIELDS = {"name": "Name", "description": "Description", "delivery": "Delivery", "warranty": "Warranty"}
ADM_LIMITS = {"name": 80, "description": 1000, "delivery": 200, "warranty": 200}


def adm_menu(p):
    icon = str(_jload("prod_icons", {}).get(str(p["id"]), ""))
    shown = product_icon_for(p)
    if shown:
        emoji_line = f'<tg-emoji emoji-id="{shown}">🔹</tg-emoji> <code>{shown}</code>' + ("" if icon else " (automatic)")
    else:
        emoji_line = "none"
    text = (f"✏️ <b>Edit product</b>\n\n📦 {card_name_html(p)}\n🎨 Button emoji: {emoji_line}\n\n"
            "Pick what to change. Premium emojis and Telegram formatting (bold, italic, quote…) "
            "work in Name, Description, Delivery and Warranty.")
    pid = p["id"]
    rows = [[Btn("📝 Name", callback_data=f"adm:f:{pid}:name"), Btn("📄 Description", callback_data=f"adm:f:{pid}:description")],
            [Btn("🚚 Delivery", callback_data=f"adm:f:{pid}:delivery")] + ([Btn("🛡 Warranty", callback_data=f"adm:f:{pid}:warranty")] if is_manual(p) else []),
            [Btn("🎨 Button emoji", callback_data=f"adm:i:{pid}", style="primary")]]
    if icon:
        rows.append([Btn("🗑 Remove button emoji", callback_data=f"adm:ix:{pid}", style="danger")])
    rows.append([Btn("‹ Back to product", callback_data=f"prod:{pid}", style="primary")])
    return text, Markup(rows)


async def cb_admin(update, context, arg):
    q = update.callback_query
    uid = q.from_user.id
    if not is_admin(uid):
        await q.answer("Admins only.", show_alert=True)
        return
    op, _, rest = arg.partition(":")
    await q.answer()
    if op == "ed":
        clear_await(context)
        await edit(q, "✅ Done. Emoji rules are live.")
        return
    if op in ("e", "f", "i", "ix"):
        pid_s, _, field = rest.partition(":")
        p = db.get_product(int(pid_s)) if pid_s.isdigit() else None
        if not p:
            await edit(q, "Product not found.")
            return
        pid = p["id"]
        if op == "e":
            clear_await(context)
            text, markup = adm_menu(p)
            await edit(q, text, markup)
        elif op == "f" and field in ADM_FIELDS:
            context.user_data["await"] = {"type": "admedit", "pid": pid, "field": field}
            cur = (p[field] or "").strip()
            hint = "" if field == "name" else "\nSend <code>-</code> to clear it."
            await edit(q, f"✏️ <b>{ADM_FIELDS[field]}</b>\n\nCurrent:\n<code>{esc(cur) or '—'}</code>\n\n"
                          f"Send the new text as a normal message. Paste premium emojis straight into it "
                          f"(sending them needs Telegram Premium).{hint}",
                       Markup([[Btn("✖ Cancel", callback_data=f"adm:e:{pid}", style="danger")]]))
        elif op == "i":
            context.user_data["await"] = {"type": "admicon", "pid": pid}
            await edit(q, "🎨 <b>Button emoji</b>\n\nSend <b>one premium emoji</b> (or its numeric ID). "
                          "It will show in front of this product's button in the shop.\n\n"
                          "<i>Telegram only shows it if the bot owner has Telegram Premium; "
                          "otherwise the button stays normal.</i>",
                       Markup([[Btn("✖ Cancel", callback_data=f"adm:e:{pid}", style="danger")]]))
        elif op == "ix":
            clear_await(context)
            icons = _jload("prod_icons", {})
            icons.pop(str(pid), None)
            db.set_setting("prod_icons", _json.dumps(icons))
            text, markup = adm_menu(p)
            await edit(q, text, markup)
        return
    if op in ("ce", "cx"):
        category = next((c for c in cat_paths() if cat_key(c) == rest), None)
        if category is None:
            await edit(q, "Category not found.")
            return
        if op == "cx":
            set_category_icon(category, "")
            text, markup = shop_view(uid, lang(uid), category)
            await edit(q, text, markup)
            return
        context.user_data["await"] = {"type": "admcat", "cat": category}
        await edit(q, f"🎨 <b>Category emoji</b> — {esc(category)}\n\nSend <b>one premium emoji</b> (or its numeric ID) "
                      "for this category's button.",
                   Markup([[Btn("🗑 Remove emoji", callback_data=f"adm:cx:{rest}", style="danger")],
                           [Btn("✖ Cancel", callback_data=f"cat:{rest}", style="primary")]]))


async def admin_text(update, context, st):
    """Typed answer of an admin during an edit flow (kept separate so entities/premium emojis survive)."""
    msg = update.message
    uid = update.effective_user.id
    if not is_admin(uid):
        clear_await(context)
        return
    kind = st["type"]
    language = lang(uid)
    raw = msg.text or ""
    plain = raw.strip()
    try:
        if kind == "admedit":
            pid, field = st["pid"], st["field"]
            if not db.get_product(pid):
                clear_await(context)
                await msg.reply_text("Product not found.")
                return
            if plain == "-" and field != "name":
                plain, html_text = "", ""
            else:
                if not plain or len(plain) > ADM_LIMITS[field] or (field != "description" and "\n" in plain):
                    limit = ADM_LIMITS[field]
                    one = "" if field == "description" else " (one line)"
                    await msg.reply_text(f"❌ Send the text up to {limit} characters{one}, or press Cancel.")
                    return
                html_text = entities_to_html(raw, msg.entities)
            if not db.update_product(pid, **{field: plain}):
                await msg.reply_text("❌ Could not save.")
                return
            fmt_set(pid, field, plain, html_text)
            clear_await(context)
            p = db.get_product(pid)
            text, markup = card_view(uid, p, language)
            await msg.reply_text("✅ Saved. Preview:", parse_mode=HTML)
            await msg.reply_text(text, reply_markup=markup, parse_mode=HTML, disable_web_page_preview=True)
        elif kind == "admicon":
            eid = first_custom_emoji_id(msg)
            if not eid:
                await msg.reply_text("❌ Send one premium emoji (or its numeric ID), or press Cancel.")
                return
            icons = _jload("prod_icons", {})
            icons[str(st["pid"])] = eid
            db.set_setting("prod_icons", _json.dumps(icons))
            clear_await(context)
            p = db.get_product(st["pid"])
            text, markup = adm_menu(p)
            await msg.reply_text("✅ Button emoji saved.\n\n" + text, reply_markup=markup, parse_mode=HTML)
        elif kind == "admcat":
            eid = first_custom_emoji_id(msg)
            if not eid:
                await msg.reply_text("❌ Send one premium emoji (or its numeric ID), or press Cancel.")
                return
            set_category_icon(st["cat"], eid)
            clear_await(context)
            text, markup = shop_view(uid, language, st["cat"])
            await msg.reply_text("✅ Category emoji saved.", parse_mode=HTML)
            await msg.reply_text(text, reply_markup=markup, parse_mode=HTML)
    except BadRequest as e:
        log.warning("Admin edit preview failed: %s", e)
        await msg.reply_text("✅ Saved, but Telegram could not render the preview. Open the product to check it.")


CALLBACKS = {
    "lang": cb_lang, "setlang": cb_setlang, "menu": cb_menu, "shop": cb_shop, "fund": cb_fund,
    "cat": cb_cat, "prod": cb_prod, "buy": cb_buy, "qty": cb_qty, "qtyo": cb_qty_other, "bal": cb_bal,
    "cx": cb_cancel_flow, "mok": cb_manual_ok, "search": cb_search, "fm": cb_fund_method,
    "fc": cb_dep_check, "ftx": cb_dep_txhash, "fx": cb_dep_cancel, "sup": cb_support,
    "fu": cb_upi_paid, "api": cb_api, "noop": cb_noop, "home": cb_home, "omy": cb_omy, "ord": cb_ord, "otxt": cb_otxt, "adm": cb_admin,
    "pc": cb_checkout_networks, "pm": cb_checkout_method, "g": growth_bot.cb_growth, "mk": market_bot.cb,
}


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    action, _, arg = (q.data or "").partition(":")
    if shop_closed_for(q.from_user.id):
        await q.answer()
        try:
            await q.message.reply_text(closed_text(), parse_mode=HTML)
        except Exception:
            log.exception("Could not send the shop-closed message")
        return
    if action == "joincheck":
        if required_channel() and not await is_required_channel_member(context.bot, q.from_user.id):
            if _channel_cfg_error["msg"]:
                await q.answer("⚠️ Bot setup problem: the shop's bot cannot check the channel "
                               "(it must be an admin there). Please tell the shop admin.", show_alert=True)
            else:
                await q.answer("I can't see your channel membership yet. Join the channel first.", show_alert=True)
            return
        await q.answer("Membership verified!")
        await send_start_screen(q.message, q.from_user, context)
        return
    handler = CALLBACKS.get(action)
    if not handler:
        await q.answer()
        return
    db.touch_username(q.from_user.id, q.from_user.username)
    db.set_first_name(q.from_user.id, q.from_user.first_name)
    await handler(update, context, arg)


# ---------------------------------------------------------------- typed text / photos
async def create_deposit_flow(update, context, method: str, amount: float):
    uid = update.effective_user.id
    language = lang(uid)
    expires = datetime.now(timezone.utc) + timedelta(minutes=deposit_timeout())
    try:                                    # max 3 open deposits per user (stops amount-slot flooding)
        _c = db.conn()
        _open = _c.execute("SELECT COUNT(*) n FROM deposits WHERE user_id=? AND status='pending' AND expires_at>?",
                           (uid, datetime.now(timezone.utc).isoformat())).fetchone()["n"]
        _c.close()
    except Exception:
        _open = 0
    if _open >= 3:
        await update.effective_message.reply_text("You already have 3 open deposits. Finish or wait for them to expire, then try again.")
        return
    dep_id = db.create_deposit(uid, amount, method, expires)
    try:
        pay = await asyncio.to_thread(binance.create_order, dep_id, amount, f"{shop_name()} deposit {dep_id}", method)
    except Exception:
        log.exception("Deposit creation failed (%s)", method)
        db.fail_deposit(dep_id)
        await update.message.reply_text(tt(language, "bpay_down" if (method == "bpay" and binance.bsc_enabled) else "pay_down"))
        return
    if method == "bsc" or method.startswith("net:"):
        markup = Markup([[Btn("🧾 Submit TXN Hash", callback_data=f"ftx:{dep_id}", style="success")],
                         [Btn(tt(language, "check"), callback_data=f"fc:{dep_id}")],
                         [Btn(tt(language, "cancel_dep"), callback_data=f"fx:{dep_id}", style="danger")]])
    else:
        markup = Markup([[Btn("🧾 Submit Order ID", callback_data=f"ftx:{dep_id}", style="success")],
                         [Btn(tt(language, "check"), callback_data=f"fc:{dep_id}")],
                         [Btn(tt(language, "cancel_dep"), callback_data=f"fx:{dep_id}", style="danger")]])
    await update.message.reply_text(
        tt(language, "dep_created", id=esc(dep_id), credit=money(amount), amount=pay.get("amount_text", money(amount)),
           details=payment_details(method, dep_id), minutes=deposit_timeout()),
        reply_markup=markup, parse_mode=HTML)


async def create_upi_flow(update, context, amount: float):
    uid = update.effective_user.id
    language = lang(uid)
    acct = db.upi_pick()
    if not acct:
        await update.message.reply_text(tt(language, "upi_none"))
        return
    rate = db.inr_rate()
    inr_amount = round(amount * rate, 2)
    expires = datetime.now(timezone.utc) + timedelta(minutes=upi_timeout())
    dep_id = db.create_upi_deposit(uid, amount, inr_amount, rate, acct["upi_id"], expires)
    inr_txt = inr_fmt(inr_amount)
    text = tt(language, "upi_created", id=esc(dep_id), credit=money(amount), inr=inr_txt, rate=f"{rate:g}",
              upi=esc(acct["upi_id"]), minutes=upi_timeout())
    markup = Markup([[Btn(tt(language, "btn_upi_paid"), callback_data=f"fu:{dep_id}", style="success")],
                     [Btn(tt(language, "cancel_dep"), callback_data=f"fx:{dep_id}", style="danger")]])
    if acct["qr"]:
        try:
            await update.message.reply_photo(bytes(acct["qr"]), caption=text, reply_markup=markup, parse_mode=HTML)
            return
        except Exception:
            log.exception("could not send the UPI QR image")
    await update.message.reply_text(text, reply_markup=markup, parse_mode=HTML)


async def admin_ticket_reply(update, context, tid):
    ticket = db.get_ticket(tid)
    msg = update.message
    text = (msg.text or msg.caption or "").strip()
    if not ticket or not text:
        return
    db.add_ticket_msg(tid, "admin", text)
    try:
        await context.bot.send_message(ticket["user_id"],
                                       tt(lang(ticket["user_id"]), "ticket_reply", id=tid, text=esc(text)), parse_mode=HTML,
                                       reply_markup=Markup([[Btn("✍️ Reply", callback_data=f"sup:r:{tid}", style="primary"),
                                                             Btn("🎫 View", callback_data=f"sup:v:{tid}")]]))
        await msg.reply_text(f"✅ Sent to the customer (ticket #{tid}).")
    except Exception:
        log.exception("ticket reply failed")
        await msg.reply_text("⚠️ Could not deliver (the customer may have blocked the bot).")


async def text_msg(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    uid = update.effective_user.id
    # an admin replying to a ticket notification answers the customer
    if msg.reply_to_message and (is_admin(uid) or uid in support_ids()):
        tid = db.ticket_from_link(msg.chat_id, msg.reply_to_message.message_id)
        if tid:
            await admin_ticket_reply(update, context, tid)
            return
    st = context.user_data.get("await")
    if not st:
        return
    if shop_closed_for(uid):
        clear_await(context)
        await msg.reply_text(closed_text(), parse_mode=HTML)
        return
    language = lang(uid)
    text = (msg.text or "").strip()
    kind = st["type"]

    if kind.startswith("mk_"):
        await market_bot.text(update, context, st)
        return
    if kind in ("admedit", "admicon", "admcat"):
        await admin_text(update, context, st)
        return
    if kind in ("tmad", "tmint", "tmgap", "tmlim", "tmhrs"):
        await telethon_bot.ad_text(update, context, st)
        return
    if kind == "emojirule":
        await emoji_rule_text(update, context, st)
        return
    if kind == "emojiall":
        await emojiall_text(update, context, st)
        return
    if kind == "txtedit":
        await texts_edit_input(update, context, st)
        return
    if kind in ("promo", "rvcomment", "wclaim"):
        await growth_bot.growth_text(update, context, st)
        return

    if kind == "qty":
        try:
            qty = int(text)
            if qty <= 0:
                raise ValueError
        except ValueError:
            await msg.reply_text(tt(language, "invalid"))
            return
        view = calc_view(uid, st["pid"], qty, language)
        if not view:
            await msg.reply_text(tt(language, "out"))
            return
        clear_await(context)
        await msg.reply_text(view[0], reply_markup=view[1], parse_mode=HTML)

    elif kind == "email":
        contacts = [x for x in re.split(r"[\s,;]+", text) if x]      # one email per line (or space / comma)
        bad = [x for x in contacts if not EMAIL_RE.match(x)]
        if not contacts or bad:
            await msg.reply_text(tt(language, "email_invalid") + (("\n\n" + "\n".join(bad[:10])) if bad else ""))
            return
        if len(contacts) > MAX_BULK:
            await msg.reply_text(f"Maximum {MAX_BULK} emails per order. You sent {len(contacts)}.")
            return
        p = db.get_product(st["pid"])
        if not p or not is_manual(p):
            clear_await(context)
            return
        unit = db.get_effective_price(uid, p["id"], p["price"], 1, True)
        n = len(contacts)
        total = round(unit * n, 2)
        delivery = (p["delivery"] or "").strip() or tt(language, "default_manual_delivery")
        context.user_data["manual"] = {"pid": p["id"], "contacts": contacts, "contact": "\n".join(contacts)}
        context.user_data.pop("await", None)
        markup = Markup([[Btn(tt(language, "btn_confirm", price=money(total)), callback_data="mok", style="success")],
                         [Btn(tt(language, "btn_cancel"), callback_data="cx", style="danger")]])
        shown = "\n".join(contacts[:15]) + (f"\n… +{n - 15} more" if n > 15 else "")
        await msg.reply_text(tt(language, "confirm", name=card_name_html(p) + (f" × {n}" if n > 1 else ""),
                                contact=esc(shown), price=money(total), delivery=esc(delivery)),
                             reply_markup=markup, parse_mode=HTML)

    elif kind == "amount":
        try:
            # Normalize user input to cents: .4 and .40 are the same amount.
            amount_decimal = Decimal(text.replace(",", ".").strip()).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
            amount = float(amount_decimal)
            if not amount_decimal.is_finite() or not (Decimal(str(min_deposit())) <= amount_decimal <= Decimal(str(max_deposit()))):
                raise ValueError
        except (ValueError, InvalidOperation):
            await msg.reply_text(tt(language, "amount_invalid", min=f"{min_deposit():g}", max=f"{max_deposit():g}"))
            return
        clear_await(context)
        if st["method"] == "upi":
            await create_upi_flow(update, context, amount)
        else:
            await create_deposit_flow(update, context, st["method"], amount)

    elif kind == "txhash":
        tx_hash = re.sub(r"\s+", "", text).lower()
        _dep = db.get_deposit(st["dep"])
        if _dep and _dep["method"] == "bpay":
            result = await asyncio.to_thread(binance.submit_order_id, st["dep"], tx_hash)
        else:
            result = await asyncio.to_thread(binance.submit_tx_hash, st["dep"], tx_hash)
        if result == "invalid":
            _cfg = None
            if _dep and str(_dep["method"]).startswith("net:"):
                _cfg = binance.network_config(str(_dep["method"]).split(":", 1)[1]) or {}
            _is_tron = _cfg and ("trc" in str(_cfg.get("network", "")).lower() or "tron" in str(_cfg.get("network", "")).lower())
            await msg.reply_text("Invalid TRON TXID. Send exactly 64 hexadecimal characters without 0x." if _is_tron else tt(language, "txhash_invalid"))
            return
        if result == "duplicate":
            await msg.reply_text(tt(language, "txhash_dup"))
            return
        clear_await(context)
        if result == "paid":
            await msg.reply_text("This deposit is already paid.")
            return
        if result != "ok":
            await msg.reply_text(tt(language, "dep_expired"))
            return
        await msg.reply_text(tt(language, "txhash_wait"))
        # Check immediately once, then background polling continues automatically.
        try:
            status = await asyncio.to_thread(binance.query_order, st["dep"])
            if status == "PAID":
                amount = db.credit_deposit(st["dep"])
                if amount is not None:
                    await _complete_checkout_intent(context.bot, st["dep"])
                    await announce_topup(context.bot, uid, amount, "Crypto")
                    bal = db.get_account(uid)["balance"] or 0
                    await msg.reply_text(tt(language, "dep_paid", amount=money(amount), bal=money(bal)), parse_mode=HTML)
        except Exception:
            log.exception("TX hash verification failed for deposit %s", st["dep"])

    elif kind == "utr":
        utr = re.sub(r"\s+", "", text)
        if not UTR_RE.match(utr):
            await msg.reply_text(tt(language, "utr_invalid"))
            return
        result = db.submit_utr(st["dep"], uid, utr)
        if result == "dup":
            await msg.reply_text(tt(language, "utr_dup"))
            return
        clear_await(context)
        if result != "ok":
            await msg.reply_text(tt(language, "utr_closed"))
            return
        d = db.get_deposit(st["dep"])
        await msg.reply_text(tt(language, "utr_sent", id=esc(d["id"]), utr=esc(utr), credit=money(d["amount"]),
                                inr=inr_fmt(d["inr_amount"])), parse_mode=HTML)
        await notify_admins(context, upi_admin_text(d, upi_site_hint()))

    elif kind == "search":
        clear_await(context)
        found = db.search_products(text)
        if not found:
            await msg.reply_text(tt(language, "search_none", q=esc(text)), parse_mode=HTML)
            return
        rows = [[product_button(uid, p)] for p in found]
        rows.append([Btn(tt(language, "back"), callback_data="shop", style="primary")])
        await msg.reply_text(tt(language, "search_head", q=esc(text)), reply_markup=Markup(rows), parse_mode=HTML)

    elif kind == "ticket":
        if _ai_cfg()["on"] and st.get("kind") == "gen" and text and await ai_support_try(update, context, text):
            return
        await open_ticket(update, context, st["kind"], text, None)

    elif kind == "tkreply":
        await customer_ticket_reply(update, context, st["tid"], text, None)


async def photo_msg(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if shop_closed_for(update.effective_user.id):
        return
    st = context.user_data.get("await")
    if st and st["type"] == "tkreply":
        msg = update.message
        await customer_ticket_reply(update, context, st["tid"], (msg.caption or "").strip(), msg.photo[-1].file_id)
    elif st and st["type"] == "ticket":
        msg = update.message
        await open_ticket(update, context, st["kind"], (msg.caption or "").strip(), msg.photo[-1].file_id)
    elif st and st["type"] == "wclaim":
        await growth_bot.growth_photo(update, context, st)


SUPPORT_AI = os.getenv("SUPPORT_AI", "1") != "0"      # AI answers GENERAL questions first; people can still reach a human


def _ai_cfg():
    import assistant_store
    return assistant_store.cfg(db, env_on=SUPPORT_AI, env_max=agents.SUPPORT_DAILY_MAX)


def _support_shop_info() -> str:
    """Public shop facts the support assistant may use (no user data) + the owner's extra knowledge."""
    import assistant_store
    return assistant_store.shop_info(db, tt("en", "warranty_default").replace("\n", " "), _ai_cfg()["extra"])


async def ai_support_try(update, context, text: str) -> bool:
    """Answer a general question with the AI assistant. True = answered (no ticket yet)."""
    import assistant_store
    msg = update.message
    language = lang(update.effective_user.id)
    c = _ai_cfg()
    if assistant_store.wants_human(c["words"], text):
        return False                                   # owner's keywords -> straight to a human
    try:
        await msg.chat.send_action("typing")
        agents.SUPPORT_DAILY_MAX = c["max"]            # limit set on the website
        info = await asyncio.to_thread(_support_shop_info)
        ans = await asyncio.to_thread(agents.answer_support, text, info)
    except Exception:
        log.exception("AI support failed")
        return False
    if not ans:
        assistant_store.log_answer(db, update.effective_user.id, text, "", "escalated")
        return False
    clear_await(context)
    context.user_data["ai_q"] = text[:1000]
    context.user_data["ai_log"] = assistant_store.log_answer(db, update.effective_user.id, text, ans, "answered")
    markup = Markup([[Btn("✅ Solved", callback_data="aisup:ok", style="success"),
                      Btn("🙋 Talk to a human", callback_data="aisup:human", style="primary")]])
    await msg.reply_text(f"🤖 <b>{esc(c['name'])}</b>\n\n{esc(ans)}\n\n<i>Did this solve it?</i>",
                         parse_mode=HTML, reply_markup=markup)
    return True


async def cb_aisup(update, context, arg):
    q = update.callback_query
    await q.answer()
    user = q.from_user
    language = lang(user.id)
    try:
        await q.edit_message_reply_markup(reply_markup=None)
    except Exception:
        pass
    question = context.user_data.pop("ai_q", "")
    import assistant_store
    assistant_store.set_outcome(db, context.user_data.pop("ai_log", None), "solved" if arg == "ok" else "human")
    if arg == "ok":
        await q.message.reply_text("👍 Glad it helped! Open Support any time you need us.")
        return
    if not question:
        await q.message.reply_text("Please open Support and tap New ticket.")
        return
    label = tt("en", "k_gen")
    body = question + "\n\n(The AI assistant answered but the customer still wants a human.)"
    tid = db.create_ticket(user.id, label, body, None)
    await q.message.reply_text(tt(language, "ticket_created", id=tid), parse_mode=HTML)
    who = f"@{esc(user.username)}" if user.username else esc(user.full_name)
    await notify_admins(
        context,
        f"🎫 <b>Ticket #{tid}</b> · {esc(label)}\n👤 {who} ({user.id})\n\n{esc(body)}\n\n"
        "<i>Reply to this message to answer the customer.</i>", ticket_id=tid)



CALLBACKS["aisup"] = cb_aisup

async def open_ticket(update, context, kind: str, text: str, photo_id):
    user = update.effective_user
    language = lang(user.id)
    if not text and not photo_id:
        return
    clear_await(context)
    if db.count_open_tickets(user.id) >= SUPPORT_MAX_OPEN:
        await update.message.reply_text(f"⚠️ You already have {SUPPORT_MAX_OPEN} open tickets. Open Support and reply "
                                        "to one of them, or mark the solved ones as closed.")
        return
    label = tt("en", {"pay": "k_pay", "gen": "k_gen", "bug": "k_bug"}[kind])
    tid = db.create_ticket(user.id, label, text or "(photo)", photo_id)
    hours = f"\n🕒 Support hours: {esc(SUPPORT_HOURS)}" if SUPPORT_HOURS else ""
    await update.message.reply_text(tt(language, "ticket_created", id=tid) + hours, parse_mode=HTML,
                                    reply_markup=Markup([[Btn(f"🎫 View ticket #{tid}", callback_data=f"sup:v:{tid}")]]))
    who = f"@{esc(user.username)}" if user.username else esc(user.full_name)
    await notify_admins(
        context,
        f"🎫 <b>Ticket #{tid}</b> · {esc(label)}\n👤 {who} ({user.id})\n\n{esc(text or '(photo)')}\n\n<i>Reply to this message to answer the customer.</i>",
        ticket_id=tid, photo_id=photo_id)


async def customer_ticket_reply(update, context, tid, text, photo_id):
    """A customer adds a message to one of their own tickets (re-opens it if it was closed)."""
    user = update.effective_user
    t = db.get_ticket(tid)
    if not t or t["user_id"] != user.id:
        clear_await(context)
        return
    if not text and not photo_id:
        return
    clear_await(context)
    db.add_ticket_msg(tid, "user", text or "(photo)")
    if photo_id:
        c = db.conn()
        c.execute("UPDATE ticket_msgs SET photo_id=? WHERE id=(SELECT MAX(id) FROM ticket_msgs WHERE ticket_id=?)", (photo_id, tid))
        c.commit(); c.close()
    if t["status"] != "open":
        db.set_ticket_status(tid, "open")
    await update.message.reply_text(f"✅ Sent to support (ticket #{tid}). We'll reply here.", parse_mode=HTML,
                                    reply_markup=Markup([[Btn(f"🎫 View ticket #{tid}", callback_data=f"sup:v:{tid}")]]))
    who = f"@{esc(user.username)}" if user.username else esc(user.full_name)
    await notify_admins(
        context,
        f"💬 <b>New reply on ticket #{tid}</b> · {esc(t['kind'] or '')}\n👤 {who} ({user.id})\n\n{esc(text or '(photo)')}\n\n"
        "<i>Reply to this message to answer the customer.</i>", ticket_id=tid, photo_id=photo_id)


async def tickets_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner / admins / support IDs: /tickets = quick overview of tickets waiting for an answer."""
    uid = update.effective_user.id
    if not (is_admin(uid) or uid in support_ids()):
        return
    cnt = db.ticket_counts()
    st = db.ticket_stats()
    avg = f"{st['avg']:.1f}/5 ⭐ ({st['n']} ratings)" if st["n"] else "no ratings yet"
    lines = [f"🎫 #{r['id']} · {('@' + esc(r['username'])) if r['username'] else r['user_id']} · {esc((r['last_text'] or '')[:60])}"
             for r in st["waiting"]]
    body = "\n".join(lines) if lines else "Nothing waiting. All caught up! 🎉"
    await update.message.reply_text(
        f"🛟 <b>Support overview</b>\n\n🟢 Open: <b>{cnt['open']}</b> · ⏳ Waiting for you: <b>{cnt['waiting']}</b> · "
        f"⚪ Closed: {cnt['closed']}\n⭐ Average rating: {avg}\n\n<b>Waiting for a reply</b>\n{body}\n\n"
        "<i>Reply to a ticket message to answer. Use /tickets any time.</i>", parse_mode=HTML)


CALLBACKS["tkx"] = cb_ticket_admin


# ---------------------------------------------------------------- background jobs
async def poll_deposits(context: ContextTypes.DEFAULT_TYPE):
    """Auto-verify pending deposits so the customer does not have to press Check Payment.
    All pending deposits are checked at the same time (a few at once), not one after the other."""
    now = datetime.now(timezone.utc)
    pending = []
    for d in db.pending_deposits():
        try:
            if now >= datetime.fromisoformat(d["expires_at"]):
                continue
        except Exception:
            log.exception("auto deposit check failed for %s", d["id"])
            continue
        pending.append(d)
    if not pending:
        return
    sem = asyncio.Semaphore(6)

    async def check(d):
        async with sem:
            try:
                return d, await asyncio.to_thread(binance.query_order, d["id"])
            except Exception:
                log.exception("auto deposit check failed for %s", d["id"])
                return d, None

    for d, status in await asyncio.gather(*(check(d) for d in pending)):
        if status != "PAID":
            continue
        amount = db.credit_deposit(d["id"])
        if amount is None:
            continue
        await _complete_checkout_intent(context.bot, d["id"])
        await announce_topup(context.bot, d["user_id"], amount, "Crypto")
        language = lang(d["user_id"])
        bal = db.get_account(d["user_id"])["balance"] or 0
        try:
            await context.bot.send_message(d["user_id"], tt(language, "dep_paid", amount=money(amount), bal=money(bal)),
                                           parse_mode=HTML)
        except Exception:
            log.exception("could not tell %s about deposit %s", d["user_id"], d["id"])


async def expiry_job(context: ContextTypes.DEFAULT_TYPE):
    await poll_deposits(context)
    for d in db.expire_upi_open(datetime.now(timezone.utc)):
        try:
            await context.bot.send_message(d["user_id"], tt(lang(d["user_id"]), "utr_closed"))
        except Exception:
            pass
    for d in db.expire_deposits(datetime.now(timezone.utc)):
        binance.release(d["id"])
        try:
            await context.bot.send_message(d["user_id"], tt(lang(d["user_id"]), "dep_expired"))
        except Exception:
            pass


async def _outbox_send(bot, m):
    """Send one queued message (m is a row or a dict)."""
    ks = m.keys()
    pid = m["product_id"] if "product_id" in ks else None
    pcode = m["promo_code"] if "promo_code" in ks else None
    lg = _pick_lang(m["lang"] if "lang" in ks else "en")
    rows = []
    if pcode:
        rows.append([Btn(_t("btn_claim", lg), callback_data=f"pmx:{pcode}", style="primary")])
    text = m["text"]
    if pid:
        blabel = (m["btn_label"] if "btn_label" in ks else None) or _t("btn_buy", lg)
        p = db.get_product_any(pid) if "{product}" in text else None
        if p:                                       # stock / new product alert
            name = card_name_html(p)
            if "<tg-emoji" not in name and name[:1].isalnum():
                name = "🛍 " + name
            text = text.replace("{product}", name)
            icon = product_icon_for(p) if BUTTON_ICONS else None
            rows.append([Btn(blabel if icon else "🛒 " + blabel, callback_data=f"prod:{pid}",
                             style="green", icon=icon, keep=True)])
        else:
            rows.append([Btn(blabel, callback_data=f"prod:{pid}", style="success")])
    tk_id = m["ticket_id"] if "ticket_id" in ks else None
    tk_rate = m["ticket_rate"] if "ticket_rate" in ks else None
    if tk_id:
        rows.append([Btn("✍️ Reply", callback_data=f"sup:r:{tk_id}", style="primary"),
                     Btn("🎫 View", callback_data=f"sup:v:{tk_id}")])
    if tk_rate:
        rows += list(rating_markup(tk_rate).inline_keyboard)
    markup = Markup(rows) if rows else None
    await bot.send_message(m["user_id"], text, parse_mode=HTML,
                       disable_web_page_preview=True, reply_markup=markup)


async def _outbox_deliver(app, m):
    """Used by the Redis workers: send inside the right shop; a failed message goes back for a retry."""
    t = tenancy.get_tenant(app.bot_data["tenant_id"])
    if t is None:
        return
    with tenancy.use(t):
        try:
            await _outbox_send(app.bot, m)
        except Exception as e:
            if type(e).__name__ == "RetryAfter":
                raise                      # the worker pauses and re-queues it
            log.exception("outbox message %s could not be sent", m["id"])
            db.outbox_failed(m["id"])


async def outbox_job(context: ContextTypes.DEFAULT_TYPE):
    """Deliver messages queued by the admin site. Each message is claimed first, so it is sent only once.
    With Redis workers running the rows are only handed to the Redis queue; otherwise sent right here."""
    use_redis = bool(context.application.bot_data.get("redis_ok"))
    rows = db.outbox_claim(500 if use_redis else 25)
    if use_redis and rows:
        if await redis_workers.enqueue(context.application.bot_data["tenant_id"], [dict(r) for r in rows]):
            return
    for m in rows:
        try:
            await _outbox_send(context.bot, m)
        except Exception:
            log.exception("outbox message %s could not be sent", m["id"])
            db.outbox_failed(m["id"])


# ---------------------------------------------------------------- admin commands
async def admin_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text(tt(lang(update.effective_user.id), "admin_only"))
        return
    await update.message.reply_text(
        "ADMIN\n\n"
        "/addlink <product> <price> <item_link_or_code>\n"
        "/products\n"
        "/emojiall - set premium emojis for ALL buttons in one message\n"
        "/emoji - single rules (one button or one emoji everywhere)\n"
        "Admins can only add/manage stock items.\n"
        "Descriptions, warranty, delivery time and made-to-order orders are managed on the admin site.\n\n"
        "OWNER ONLY\n"
        "/exempt <telegram_id> [note] - user can use bot without joining channel/group\n"
        "/unexempt <telegram_id>\n"
        "/addadmin <telegram_id>\n"
        "/removeadmin <telegram_id>\n"
        "/setprice <product_id> <price>\n"
        "/setuserprice <username> <product_id> <price>\n"
        "/setref <percent>\n"
        "/setrate <inr per USDT>\n"
        "/paymentcenter\n"
        "/texts [word] - edit ANY bot message (deposit, welcome, warranty...)\n"
        "/maintenance on|off, /fampay\n"
        "/apiproducts [supplier_id] - supplier catalogs (keys, cost, stock)\n"
        "/linkapi <product_id> <supplier_id> <provider_key>\n"
        "/unlinkapi <product_id> [supplier_id]\n"
        "/apibalance - supplier wallets\n\n"
        "UPI accounts, QR codes, UPI verification and support replies are done on the admin site."
    )

async def exempt_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/exempt <telegram_id> [note]  -> that user can use the bot without joining the channel/group."""
    if not is_owner(update.effective_user.id):
        await update.message.reply_text("Owner only.")
        return
    import joinexempt_admin
    if not context.args or not context.args[0].isdigit():
        data = joinexempt_admin.load(db)
        lst = "\n".join(f"{k} {v}".strip() for k, v in data.items()) or "nobody yet"
        await update.message.reply_text("Usage: /exempt <telegram_id> [note]\n/unexempt <telegram_id>\n\nExempt users:\n" + lst)
        return
    joinexempt_admin.add(db, int(context.args[0]), " ".join(context.args[1:]))
    await update.message.reply_text(f"✅ {context.args[0]} can now use the bot without joining the channel/group.")


async def unexempt_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id):
        await update.message.reply_text("Owner only.")
        return
    import joinexempt_admin
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: /unexempt <telegram_id>")
        return
    ok = joinexempt_admin.remove(db, int(context.args[0]))
    await update.message.reply_text("Removed. They must join again." if ok else "That ID was not in the list.")


async def addlink(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        await update.message.reply_text(tt(lang(update.effective_user.id), "admin_only"))
        return
    if len(context.args) < 3:
        await update.message.reply_text("Usage: /addlink <product> <price> <item_link_or_code>")
        return
    try:
        price = float(context.args[1])
    except ValueError:
        await update.message.reply_text("Invalid price.")
        return
    name = context.args[0]
    link = context.args[2]
    db.add_product_link(name, price, link, update.effective_user.id)
    await update.message.reply_text(tt(lang(update.effective_user.id), "link_added"))

async def products_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_admin(update.effective_user.id):
        return
    products = db.list_products()
    await update.message.reply_text("\n".join(
        f"#{p['id']} {p['name']} | {p['price']:.2f} USDT | stock {p['stock']}"
        for p in products
    ) or "No products.")

async def owner_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id):
        await update.message.reply_text(tt("en", "owner_only"))
        return
    await update.message.reply_text(
        "OWNER COMMANDS\n\n"
        "/addadmin <telegram_id>\n/removeadmin <telegram_id>\n"
        "/setprice <product_id> <price>\n"
        "/setuserprice <username> <product_id> <price>\n"
        "/setref <percent>\n"
        "/paymentcenter"
    )

async def addadmin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id) or not context.args:
        return
    db.add_admin(int(context.args[0]), update.effective_user.id)
    await update.message.reply_text("✅ Admin added.")

async def removeadmin(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id) or not context.args:
        return
    db.remove_admin(int(context.args[0]))
    await update.message.reply_text("✅ Admin removed.")

async def setprice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id) or len(context.args) != 2:
        return
    db.set_product_price(int(context.args[0]), float(context.args[1]))
    await update.message.reply_text("✅ Price changed.")

async def setuserprice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id) or len(context.args) != 3:
        return
    db.set_user_price(context.args[0].lstrip("@"), int(context.args[1]), float(context.args[2]))
    await update.message.reply_text("✅ User-specific price set.")

async def paymentcenter(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id):
        return
    stats = db.payment_stats()
    await update.message.reply_text(
        f"💳 PAYMENT CENTRE\n\n"
        f"Total orders: {stats['total']}\n"
        f"Paid: {stats['paid']}\n"
        f"Pending: {stats['pending']}\n"
        f"Failed: {stats['failed']}\n"
        f"Revenue: {stats['revenue']:.2f} USDT"
    )

async def reopen(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner only: /reopen <order_id> - re-activate an expired order whose payment arrived late."""
    if not is_owner(update.effective_user.id) or not context.args:
        return
    order_id = context.args[0].strip()
    order = db.get_order(order_id)
    if not order:
        await update.message.reply_text("Order not found.")
        return
    if order["status"] == "paid":
        await update.message.reply_text("Order is already paid.")
        return
    new_exp = datetime.now(timezone.utc) + timedelta(minutes=15)
    c = db.conn()
    c.execute(
        "UPDATE orders SET status='pending', failure_reason=NULL, expires_at=? WHERE id=?",
        (new_exp.isoformat(), order_id),
    )
    c.commit(); c.close()
    await update.message.reply_text(
        f"✅ {order_id} reopened for 15 minutes. The bot will verify the payment automatically."
    )


# ---------------------------------------------------------------- backup / restore (owner only)
_BACKUP_PART = 45 * 1024 * 1024      # Telegram bots can upload max 50 MB per file; stay below it


def _make_backup_files() -> list:
    """Safe copy of the database, gzip-compressed and split in <=45 MB parts. Returns the file paths."""
    import sqlite3, tempfile, gzip, shutil, glob
    d = tempfile.gettempdir()
    tmp = os.path.join(d, "shop_backup.db")
    gz = tmp + ".gz"
    for old in [tmp, gz] + glob.glob(gz + ".part*"):
        if os.path.exists(old):
            os.remove(old)
    src = sqlite3.connect(db.path)
    dst = sqlite3.connect(tmp)
    with dst:
        src.backup(dst)
    dst.close(); src.close()
    with open(tmp, "rb") as fi, gzip.open(gz, "wb", compresslevel=9) as fo:
        shutil.copyfileobj(fi, fo, 1024 * 1024)
    os.remove(tmp)
    if os.path.getsize(gz) <= _BACKUP_PART:
        return [gz]
    parts = []
    with open(gz, "rb") as fi:
        n = 1
        while True:
            chunk = fi.read(_BACKUP_PART)
            if not chunk:
                break
            p = f"{gz}.part{n:02d}"
            with open(p, "wb") as fo:
                fo.write(chunk)
            parts.append(p)
            n += 1
    os.remove(gz)
    return parts


async def _send_backup(send_document, caption_ok: str):
    paths = await asyncio.to_thread(_make_backup_files)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M")
    total = len(paths)
    for i, path in enumerate(paths, 1):
        name = f"shop_{stamp}.db.gz" if total == 1 else f"shop_{stamp}.db.gz.part{i:02d}"
        cap = caption_ok if total == 1 else f"{caption_ok} (part {i}/{total})"
        with open(path, "rb") as fh:
            await send_document(fh, filename=name, caption=cap, read_timeout=300, write_timeout=300)
        os.remove(path)
    if total > 1:
        return (f"Backup is big, so it was sent in {total} parts. To restore: download all parts, join them in order "
                f"(Linux/Termux: cat shop_{stamp}.db.gz.part* > shop.db.gz), then gunzip shop.db.gz.")
    return None


async def backup_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner only: /backup - send a safe, compressed copy of the database to this chat."""
    if not is_owner(update.effective_user.id):
        return
    try:
        note = await _send_backup(update.message.reply_document,
                                  "✅ Backup. Keep this file safe (it contains user data and API key hashes).")
        if note:
            await update.message.reply_text(note)
    except Exception as e:
        log.exception("backup failed")
        await update.message.reply_text(f"Backup failed: {str(e)[:300]}")


async def backup_job(context: ContextTypes.DEFAULT_TYPE):
    try:
        async def _send(fh, **kw):
            return await context.bot.send_document(owner_id(), fh, **kw)
        await _send_backup(_send, "🗂 Daily backup")
    except Exception:
        log.exception("daily backup failed")


async def restore_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner only: /restore - then send the backup .db file."""
    if not is_owner(update.effective_user.id):
        return
    if not tenancy.cur().is_main:
        await update.message.reply_text("♻️ Restore is only available on the main shop. "
                                        "Your /backup file is safe - ask the platform owner to restore it.")
        return
    context.bot_data["await_restore"] = True
    await update.message.reply_text("♻️ Restore mode ON.\nNow send your backup file (.db) as a document.\n"
                                    "⚠️ It will REPLACE the current database. A copy of the current one is kept as .pre_restore.\n"
                                    "Send /cancelrestore to cancel.")


async def cancel_restore(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id):
        return
    context.bot_data.pop("await_restore", None)
    await update.message.reply_text("Restore cancelled.")


async def restore_doc(update: Update, context: ContextTypes.DEFAULT_TYPE):
    import sqlite3, shutil, tempfile
    if not is_owner(update.effective_user.id) or not context.bot_data.get("await_restore"):
        return
    if not tenancy.cur().is_main:
        return
    doc = update.message.document
    tmp = os.path.join(tempfile.gettempdir(), "restore_in.db")
    try:
        f = await context.bot.get_file(doc.file_id)
        await f.download_to_drive(tmp)
        if (doc.file_name or "").lower().endswith(".gz"):
            import gzip
            with gzip.open(tmp, "rb") as gi, open(tmp + ".raw", "wb") as go:
                shutil.copyfileobj(gi, go, 1024 * 1024)
            os.replace(tmp + ".raw", tmp)
        chk = sqlite3.connect(tmp)
        ok = chk.execute("PRAGMA integrity_check").fetchone()[0]
        tables = {r[0] for r in chk.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        chk.close()
        if ok != "ok" or not {"users", "products", "stock"} <= tables:
            await update.message.reply_text("❌ This file is not a valid shop database. Nothing changed.")
            return
        d = os.path.dirname(os.path.abspath(db.path))
        os.makedirs(d, exist_ok=True)
        if os.path.exists(db.path):
            shutil.copy2(db.path, db.path + ".pre_restore")
        for ext in ("-wal", "-shm"):
            if os.path.exists(db.path + ext):
                os.remove(db.path + ext)
        shutil.copy2(tmp, db.path + ".new")
        os.replace(db.path + ".new", db.path)
        context.bot_data.pop("await_restore", None)
        await update.message.reply_text("✅ Database restored. Restarting the bot now (if it does not come back in a minute, press Restart in Railway).")
        await asyncio.sleep(1)
        os._exit(1)   # non-zero exit so Railway restarts the service with the restored data
    except Exception as e:
        log.exception("restore failed")
        await update.message.reply_text(f"❌ Restore failed: {str(e)[:300]}")

async def apitest(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner only: /apitest - check Binance Pay API and BSC RPC connectivity."""
    if not is_owner(update.effective_user.id):
        return
    out = [f"Binance Pay set up: {binance.binance_enabled}   BEP20 set up: {binance.bsc_enabled}"]
    if binance.binance_enabled:
        try:
            rows = await asyncio.to_thread(binance._bpay_history, True)
            out.append(f"Binance Pay history OK: {len(rows)} rows (last 1h)")
            for t in rows[:5]:
                out.append(f"  {t.get('orderType')} {t.get('currency')} {t.get('amount')} @ {t.get('transactionTime')}")
        except Exception as e:
            out.append(f"Binance Pay ERROR: {str(e)[:300]}")
    if binance.bsc_enabled:
        try:
            n = int(await asyncio.to_thread(binance._rpc, "eth_blockNumber", []), 16)
            out.append(f"BSC RPC OK, latest block {n}")
        except Exception as e:
            out.append(f"BSC RPC ERROR: {str(e)[:300]}")
    await update.message.reply_text("\n".join(out))

async def setrate(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner only: /setrate <inr> - how many INR one USDT costs (shown next to every USDT price)."""
    if not is_owner(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text(f"1 USDT = ₹{db.inr_rate():g}. Change it with /setrate <inr>, e.g. /setrate 95")
        return
    try:
        rate = float(context.args[0].replace(",", "."))
        if not (1 <= rate <= 100000):
            raise ValueError
    except ValueError:
        await update.message.reply_text("Send a number, e.g. /setrate 95")
        return
    db.set_inr_rate(rate)
    await update.message.reply_text(f"✅ Rate set: 1 USDT = ₹{rate:g}. Requests already open keep their old rate.")


async def setref(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner only: /setref <percent> - referral commission paid on everything a referred user buys."""
    if not is_owner(update.effective_user.id):
        return
    if not context.args:
        await update.message.reply_text(f"Referral commission is {db.referral_percent():g}%. Change it with /setref <percent>.")
        return
    try:
        pct = float(context.args[0].replace("%", "").replace(",", "."))
        if not (0 <= pct <= 100):
            raise ValueError
    except ValueError:
        await update.message.reply_text("Send a percentage between 0 and 100, e.g. /setref 3")
        return
    db.set_setting("referral_percent", pct)
    await update.message.reply_text(f"✅ Referral commission set to {pct:g}%.")

async def apiproducts(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner only: list every supplier's products with keys, cost and stock."""
    if not is_owner(update.effective_user.id):
        return
    sups = [s for s in await asyncio.to_thread(db.list_suppliers, True) if s["key"]]
    if not sups:
        await update.message.reply_text("No supplier yet. Add one on the admin site -> Suppliers API.")
        return
    if context.args and context.args[0].isdigit():
        sups = [s for s in sups if s["id"] == int(context.args[0])]
    linked = {}
    for pid, d in (await asyncio.to_thread(db.sources_by_product)).items():
        for o in d["offers"]:
            linked[(o["supplier_id"], o["provider_key"])] = pid
    lines = []
    for s in sups:
        try:
            items = await asyncio.to_thread(provider.catalog_for, s)
        except Exception as e:
            lines.append(f"== {s['name']} (#{s['id']}): error {str(e)[:120]}")
            continue
        lines.append(f"== {s['name']} (#{s['id']})")
        for p in items:
            tag = f" -> #{linked[(s['id'], p['key'])]}" if (s["id"], p["key"]) in linked else ""
            lines.append(f"{p['key']} | {p['name']} | cost ${p['cost']:.2f} | stock {p['stock']}{tag}")
    text = "\n".join(lines)
    for i in range(0, len(text), 3800):
        await update.message.reply_text(text[i:i + 3800])


async def linkapi(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner only: /linkapi <product_id> <supplier_id> <provider_key>   (old form without supplier_id still works)"""
    if not is_owner(update.effective_user.id):
        return
    a = context.args
    if len(a) not in (2, 3) or not a[0].isdigit() or (len(a) == 3 and not a[1].isdigit()):
        await update.message.reply_text("Usage: /linkapi <product_id> <supplier_id> <provider_key>   (see /apiproducts)")
        return
    try:
        if len(a) == 3:
            await asyncio.to_thread(db.link_api, int(a[0]), a[2], int(a[1]))
        else:
            await asyncio.to_thread(db.link_api, int(a[0]), a[1])
    except Exception as e:
        await update.message.reply_text(f"❌ {str(e)[:300]}")
        return
    await update.message.reply_text("✅ Linked. Choose which supplier is used first on the admin site -> Products. "
                                    "Your price stays as set on the site.")


async def unlinkapi(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner only: /unlinkapi <product_id> [supplier_id]  (no supplier_id = remove all suppliers)"""
    a = context.args
    if not is_owner(update.effective_user.id) or not a or not a[0].isdigit():
        return
    await asyncio.to_thread(db.unlink_api, int(a[0]), int(a[1]) if len(a) > 1 and a[1].isdigit() else None)
    await update.message.reply_text("✅ Unlinked.")


async def withdraw_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner only: /withdraw <amount> [yes]  - sends USDT to the fixed supplier wallet address."""
    if not is_owner(update.effective_user.id):
        return
    if not binance_withdraw.configured():
        await update.message.reply_text("Fill BINANCE_WD_KEY, BINANCE_WD_SECRET and WD_ADDRESS in binance_withdraw.py first.")
        return
    args = context.args or []
    if not args:
        try:
            bal = await asyncio.to_thread(binance_withdraw.spot_balance)
            await update.message.reply_text(f"Withdraw balance: {bal} {binance_withdraw.cfg('WD_COIN')}\n"
                                            "Usage: /withdraw <amount> yes")
        except Exception as e:
            await update.message.reply_text(f"Error: {str(e)[:300]}")
        return
    try:
        amt = binance_withdraw.parse_amount(args[0])
    except ValueError as e:
        await update.message.reply_text(str(e))
        return
    addr = binance_withdraw.cfg("WD_ADDRESS")
    if len(args) < 2 or args[1].lower() != "yes":
        await update.message.reply_text(f"Send {amt} {binance_withdraw.cfg('WD_COIN')} ({binance_withdraw.cfg('WD_NETWORK')}) "
                                        f"to {addr[:6]}...{addr[-6:]}?\nConfirm: /withdraw {amt} yes")
        return
    try:
        wid = await asyncio.to_thread(binance_withdraw.withdraw, amt)
        await update.message.reply_text(f"✅ Withdrawal sent. Binance id: {wid}\nHash (TXID) ka wait kar raha hoon...")
        txid = await asyncio.to_thread(binance_withdraw.wait_txid, wid)
        if txid:
            context.bot_data["last_wd_txid"] = txid
            await update.message.reply_text(f"TXID:\n<code>{html.escape(txid)}</code>", parse_mode=ParseMode.HTML)
        else:
            await update.message.reply_text("TXID abhi nahi aaya. Thodi der baad Binance history mein dekho.")
    except Exception as e:
        await update.message.reply_text(f"❌ Withdrawal failed: {str(e)[:300]}")


async def apibalance(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not is_owner(update.effective_user.id):
        return
    sups = [s for s in await asyncio.to_thread(db.list_suppliers, True) if s["key"]]
    if not sups:
        await update.message.reply_text("No supplier yet. Add one on the admin site -> Suppliers API.")
        return
    lines = []
    for s in sups:
        try:
            bal = await asyncio.to_thread(provider.balance_for, s)
            lines.append(f"{s['name']} (#{s['id']}): {bal:.4f}")
        except Exception as e:
            lines.append(f"{s['name']} (#{s['id']}): error {str(e)[:120]}")
    await update.message.reply_text("Supplier wallets:\n" + "\n".join(lines))


async def provider_job(context: ContextTypes.DEFAULT_TYPE):
    """Every minute: refresh provider stock/cost, warn admins once per new problem."""
    if not provider.ENABLED:
        return
    seen = context.bot_data.setdefault("provider_alerts", set())
    try:
        alerts = await asyncio.to_thread(db.sync)
        stuck = await asyncio.to_thread(db.stuck_provider_orders)
        alerts += [f"⚠️ Supplier order {r['idem']} ({r['status']}): {r['qty']} item(s) may be paid but are not fully "
                   f"in stock. Check table provider_orders (items are saved there)." for r in stuck]
    except Exception as e:
        log.warning("provider sync failed: %s", e)
        return
    for a in alerts:
        if a not in seen:
            seen.add(a)
            await notify_admins(context, a)
    seen.intersection_update(alerts)     # a fixed problem can alert again if it returns


async def compare_job(context: ContextTypes.DEFAULT_TYPE):
    """Every 5 min: Auto mode (adds new supplier products) + price watch (cost changes, stock, losses)."""
    try:
        import compare_admin
        msgs = await asyncio.to_thread(compare_admin.scheduled, db)
    except Exception as e:
        log.warning("compare job failed: %s", e)
        return
    if msgs:
        await notify_admins(context, "\n".join(msgs[:12]) + (f"\n+{len(msgs) - 12} more (see Activity log)" if len(msgs) > 12 else ""))


# ---------------------------------------------------------------- one bot per seller
async def _bind(update, context):
    """Runs first for every update: point `db`, `binance`, owner id... at THIS bot's shop."""
    t = tenancy.get_tenant(context.application.bot_data["tenant_id"])
    if t is None or t.status != "active":
        raise ApplicationHandlerStop
    tenancy.set_current(t)          # same task as the real handler, so it stays set until it ends
    # Maintenance mode: owner/admins keep working, everyone else gets a short notice.
    # (Payment checking and delivery run as background jobs, so they are NOT affected.)
    try:
        if db.get_setting("maintenance", "0") == "1":
            uid = update.effective_user.id if update.effective_user else 0
            if not (is_owner(uid) or is_admin(uid)):
                note = "🛠 The shop is under maintenance for a few minutes. Please try again shortly."
                try:
                    if update.callback_query:
                        await update.callback_query.answer(note, show_alert=True)
                    elif update.effective_message:
                        await update.effective_message.reply_text(note)
                except Exception:
                    pass
                raise ApplicationHandlerStop
    except ApplicationHandlerStop:
        raise
    except Exception:
        log.exception("maintenance check failed")
    try:
        await _push_new_menu(update, context)
    except Exception:
        log.exception("menu refresh failed")


# Customers who still have the old bottom keyboard get the new one automatically the first time they
# use the bot after an update. Change MENU_VERSION (Railway variable) to push the keyboard to everyone again.
MENU_VERSION = os.getenv("MENU_VERSION", "4").strip() or "4"
MENU_REFRESH = os.getenv("MENU_REFRESH", "1").strip() != "0"


async def _push_new_menu(update, context):
    if not (MENU_REFRESH and BOTTOM_MENU):
        return
    chat, user, msg = update.effective_chat, update.effective_user, update.effective_message
    if not (chat and user and msg) or chat.type != "private" or user.is_bot:
        return
    if update.message and (update.message.text or "").startswith("/start"):
        db.set_setting(f"menu_v:{user.id}", MENU_VERSION)     # /start sends the new menu by itself
        return
    seen = context.application.bot_data.setdefault("menu_seen", {})
    key = (context.application.bot_data.get("tenant_id"), user.id)
    if seen.get(key) == MENU_VERSION:
        return
    if db.get_setting(f"menu_v:{user.id}", "") == MENU_VERSION:
        seen[key] = MENU_VERSION
        return
    seen[key] = MENU_VERSION
    db.set_setting(f"menu_v:{user.id}", MENU_VERSION)
    try:
        await _send_menu(context.bot, chat.id)
    except Exception:
        pass

PUSH_MENU_TEXT = "✨ <b>Menu updated!</b> Tap <b>Products</b> to see the new list."
PUSH_MENU_VISIBLE = os.getenv("PUSH_MENU_VISIBLE", "0").strip() == "1"   # 0 (default) = silent + deleted at once, the customer sees nothing


async def _send_menu(bot, chat_id):
    """Gives a customer the new bottom keyboard. Default: silent message that is deleted at once,
    so there is no notification and no text in the chat - only the menu changes."""
    kw = {"parse_mode": HTML, "disable_notification": not PUSH_MENU_VISIBLE}
    text = PUSH_MENU_TEXT if PUSH_MENU_VISIBLE else "✨"
    try:
        m = await bot.send_message(chat_id, text, reply_markup=main_keyboard(), **kw)
    except BadRequest:                 # Telegram refused the premium icons -> plain menu
        m = await bot.send_message(chat_id, text, reply_markup=main_keyboard(icons=False), **kw)
    if not PUSH_MENU_VISIBLE:
        try:
            await m.delete()
        except Exception:
            pass


def _mark_menu_sent(ids):
    """Remember that these customers already got this MENU_VERSION (they will not be notified again)."""
    c = db.conn()
    c.executemany("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  [(f"menu_v:{i}", MENU_VERSION) for i in ids])
    c.commit()
    c.close()


async def _push_menu_all(bot, ids, report_chat=None):
    """Sends the new bottom menu to every customer id, paced, then reports to report_chat."""
    ok = blocked = failed = 0
    for i in ids:
        for attempt in range(3):
            try:
                await _send_menu(bot, i)
                ok += 1
                break
            except RetryAfter as e:
                await asyncio.sleep(float(e.retry_after) + 1)
            except Forbidden:
                blocked += 1                 # the customer blocked the bot
                break
            except Exception:
                failed += 1
                break
        await asyncio.sleep(0.06)            # stays under Telegram's sending limit
    log.info("new menu pushed: ok=%s blocked=%s failed=%s", ok, blocked, failed)
    if report_chat:
        try:
            await bot.send_message(report_chat, f"✅ New menu sent to all customers.\nDelivered: <b>{ok}</b>\n"
                                                f"Blocked the bot: {blocked}\nFailed: {failed}", parse_mode=HTML)
        except Exception:
            pass


async def pushmenu_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/pushmenu (owner + admins): sends the new bottom menu to EVERY customer right now."""
    if not is_admin(update.effective_user.id):
        return
    c = db.conn()
    ids = [r["user_id"] for r in c.execute("SELECT user_id FROM users").fetchall()]
    c.close()
    _mark_menu_sent(ids)
    await update.message.reply_text(f"📤 Sending the new menu to <b>{len(ids)}</b> customer(s). I will tell you when it is done.",
                                    parse_mode=HTML)
    context.application.create_task(_push_menu_all(context.bot, ids, update.effective_chat.id))


AUTO_PUSH_MENU = os.getenv("AUTO_PUSH_MENU", "1").strip() != "0"


async def menu_autopush_job(context):
    """Runs once ~30 s after the bot starts: when MENU_VERSION is new, every customer gets the new menu
    automatically (no command, no /start). Restarts with the same MENU_VERSION do nothing."""
    if not (AUTO_PUSH_MENU and BOTTOM_MENU):
        return
    if db.get_setting("menu_pushed", "") == MENU_VERSION:
        return
    db.set_setting("menu_pushed", MENU_VERSION)          # set first, so a restart never sends it twice
    c = db.conn()
    ids = [r["user_id"] for r in c.execute("SELECT user_id FROM users").fetchall()]
    c.close()
    _mark_menu_sent(ids)
    log.info("auto-pushing menu version %s to %s customers", MENU_VERSION, len(ids))
    owner = owner_id()
    await _push_menu_all(context.bot, ids, owner if owner else None)


async def _set_commands(app):
    """The blue 'Menu' button next to the text field lists /start for every customer."""
    try:
        await app.bot.set_my_commands([BotCommand("start", "🔄 Start / refresh menu")])
    except Exception:
        log.exception("could not set bot commands")



async def chatid_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/chatid -> tells the ID of the chat it is used in (use it inside your group to get SALES_GROUP_ID)."""
    chat = update.effective_chat
    if chat is None or update.effective_message is None:
        return
    await update.effective_message.reply_text(
        f"Chat ID: <code>{chat.id}</code>\nType: {esc(chat.type)}", parse_mode=HTML)


PROMO_ADS = os.getenv("PROMO_ADS", "1") != "0"
PROMO_INTERVAL_MIN = max(1, int(os.getenv("PROMO_INTERVAL_MIN", "5") or 5))
PROMO_TAGLINES = (
    "🔥 <b>Deal alert!</b>",
    "💎 <b>Featured product</b>",
    "🛍 <b>Check this out</b>",
    "🎯 <b>Today's pick</b>",
    "⭐ <b>Customer favourite</b>",
)
# Used for personal messages when Gemini is unavailable. Never claims anything about delivery/stock/price.
_SMART_TAGLINES = {
    "renew": "<b>Keep your subscription going</b>\n<i>Renew in a few taps and stay covered.</i>",
    "pricedrop": "<b>Good news: the price just dropped</b>\n<i>A product you already know is cheaper right now.</i>",
    "crosssell": "<b>You might like this one</b>\n<i>A popular pick among customers with similar taste.</i>",
    "loyal": "<b>Thank you for being with us</b>\n<i>Here is your favourite again, whenever you need it.</i>",
    "winback": "<b>We missed you</b>\n<i>Your favourite is still here whenever you are ready.</i>",
    "newcomer": "<b>Today's pick for you</b>",
}


def _clean_name(name, limit=38):
    """Short, readable product name for sentences: drops a leading 'Buy', bracketed extras, long tails."""
    n = re.sub(r"\([^)]*\)|\[[^\]]*\]", "", str(name or ""))
    n = re.sub(r"^\s*buy\s+", "", n, flags=re.I)
    n = " ".join(n.split()).strip(" -:·,")
    if len(n) > limit:
        n = n[:limit].rsplit(" ", 1)[0].rstrip(" -:·,") + "…"
    return n or "this product"


async def promo_job(context: ContextTypes.DEFAULT_TYPE):
    """Every PROMO_INTERVAL_MIN minutes post ONE random in-stock product (real name, price, stock)
    to the sales group. Content is always true: nothing here pretends a sale happened."""
    import random
    target = sales_channel()
    if not PROMO_ADS or not target:
        return
    try:
        products = [p for p in db.list_products() if is_available(p)]
        if not products:
            return
        last = context.application.bot_data.get("last_promo_pid")
        # Manager agent (plain Python) decides WHAT to promote
        p, reason = agents.manager_pick(
            products, last, LOW_STOCK_THRESHOLD,
            lambda x: discount_pct(x["old_price"], float(x["price"])) or 0, is_manual)
        context.application.bot_data["last_promo_pid"] = p["id"]
        price = float(p["price"])
        pct = discount_pct(p["old_price"], price)
        # Marketing agent (Gemini) writes the hook; falls back to the fixed taglines
        hook = await asyncio.to_thread(agents.write_hook, p["name"], reason, allowed_hook_emojis(),
                                       p["description"] or "")
        head = _hook_html(hook) or random.choice(PROMO_TAGLINES)
        lines = [head, "", card_name_html(p)]
        if pct:
            lines.append(f"💰 <s>${money(p['old_price'])}</s> → <b>${money(price)}</b>  (🔻{pct}% OFF)")
        else:
            lines.append(f"💰 Price: <b>${money(price)}</b>")
        if not is_manual(p):
            lines.append(f"📦 In stock: <b>{p['stock']}</b>")
        lines += _promo_extra_lines(p)
        lines.append("")
        lines.append("👇 Tap <b>Buy Now</b> to order")
        uname = (getattr(tenancy.cur(), "bot_username", "") or "").lstrip("@")
        if not uname:
            uname = (await context.bot.get_me()).username or ""
        markup = Markup([[Btn("🛒 Buy Now", url=f"https://t.me/{uname}", style="success")]]) if uname else None
        await context.bot.send_message(chat_id=target, text="\n".join(lines), parse_mode=HTML,
                                       reply_markup=markup, disable_web_page_preview=True)
    except Exception:
        log.exception("Promo post to group %s failed (bot must be in the group and allowed to send)", target)


PROMO_DM = os.getenv("PROMO_DM", "0") == "1"                       # send the promo to users inside the bot chat
PROMO_DM_AUDIENCE = os.getenv("PROMO_DM_AUDIENCE", "all")           # all | buyers | nobuy | balance | inactive
PROMO_DM_EVERY_HOURS = max(6, int(os.getenv("PROMO_DM_EVERY_HOURS", "24") or 24))
PROMO_DM_SMART = os.getenv("PROMO_DM_SMART", "1") != "0"           # analyse purchase history per customer
PROMO_DM_PERSONAL = os.getenv("PROMO_DM_PERSONAL", "1") != "0"      # each buyer gets a message about what THEY bought


def _dm_body(p, head, top="", fact="", balance=0.0, cta=True):
    """Message layout with REAL data only: top line, AI hook, one fact line, card, wallet, call to action."""
    price = float(p["price"])
    pct = discount_pct(p["old_price"], price)
    lines = ([top] if top else []) + [head]
    if fact:
        lines += ["", fact]
    lines += ["", "┈┈┈┈┈┈┈┈┈┈┈┈", card_name_html(p)]
    if pct:
        lines.append(f"💰 <s>${money(p['old_price'])}</s> → <b>${money(price)}</b>  (🔻{pct}% OFF)")
    else:
        lines.append(f"💰 Price: <b>${money(price)}</b>")
    if not is_manual(p):
        lines.append(f"📦 In stock: <b>{p['stock']}</b>")
    lines += _promo_extra_lines(p)
    lines.append("┈┈┈┈┈┈┈┈┈┈┈┈")
    if balance and balance >= 0.5:
        lines.append(f"💳 You have <b>${money(balance)}</b> in your wallet")
    if cta:
        lines += ["", "👇 Open the menu and tap <b>Products</b> to order"]
    return "\n".join(lines)


def _promo_dm_text(p, reason, welcome=False):
    """One promo message with real name / price / stock. Gemini only writes the hook line."""
    import random
    hook = agents.write_hook(p["name"], reason, allowed_hook_emojis(), p["description"] or "")
    head = _hook_html(hook) or random.choice(PROMO_TAGLINES)
    return _dm_body(p, head, top="👋 <b>Welcome back!</b>" if welcome else "")


# ---------------------------------------------------------------- smart personal messages (3 languages)
_SMART_ANGLE = {"renew": "renew_due", "pricedrop": "pricedrop", "crosssell": "crosssell",
                "loyal": "loyal", "winback": "winback"}
_DIV = "┈┈┈┈┈┈┈┈┈┈┈┈"
_SM = {
    # headline without / with the customer's first name ({n})
    "top_renew": {"en": ("⏰ <b>Time to renew?</b>", "⏰ <b>{n}, time to renew?</b>"),
                  "zh": ("⏰ <b>该续费了吗？</b>", "⏰ <b>{n}，该续费了吗？</b>"),
                  "es": ("⏰ <b>¿Hora de renovar?</b>", "⏰ <b>{n}, ¿hora de renovar?</b>")},
    "top_pricedrop": {"en": ("📉 <b>Price drop!</b>", "📉 <b>{n}, price drop!</b>"),
                      "zh": ("📉 <b>降价啦！</b>", "📉 <b>{n}，降价啦！</b>"),
                      "es": ("📉 <b>¡Bajó el precio!</b>", "📉 <b>{n}, ¡bajó el precio!</b>")},
    "top_crosssell": {"en": ("🤝 <b>Picked for you</b>", "🤝 <b>{n}, picked for you</b>"),
                      "zh": ("🤝 <b>为你精选</b>", "🤝 <b>{n}，为你精选</b>"),
                      "es": ("🤝 <b>Elegido para ti</b>", "🤝 <b>{n}, elegido para ti</b>")},
    "top_loyal": {"en": ("🏆 <b>Thank you for being a loyal customer</b>", "🏆 <b>{n}, thank you for being a loyal customer</b>"),
                  "zh": ("🏆 <b>感谢您一直以来的支持</b>", "🏆 <b>{n}，感谢您一直以来的支持</b>"),
                  "es": ("🏆 <b>Gracias por ser un cliente fiel</b>", "🏆 <b>{n}, gracias por ser un cliente fiel</b>")},
    "top_winback": {"en": ("💌 <b>We missed you!</b>", "💌 <b>{n}, we missed you!</b>"),
                    "zh": ("💌 <b>好久不见，我们想你了！</b>", "💌 <b>{n}，好久不见，我们想你了！</b>"),
                    "es": ("💌 <b>¡Te extrañamos!</b>", "💌 <b>{n}, ¡te extrañamos!</b>")},
    "top_newcomer": {"en": ("", "👋 <b>Hi {n}!</b>"), "zh": ("", "👋 <b>你好，{n}！</b>"), "es": ("", "👋 <b>¡Hola, {n}!</b>")},
    # one factual line from the customer's real history
    "f_renew": {"en": "🧾 Your last order was <b>{d} days ago</b>", "zh": "🧾 您上次下单是在 <b>{d} 天前</b>",
                "es": "🧾 Tu último pedido fue hace <b>{d} días</b>"},
    "f_renew_t": {"en": " · you've ordered this <b>{t}×</b>", "zh": " · 您已购买 <b>{t} 次</b>", "es": " · lo has pedido <b>{t}×</b>"},
    "f_pricedrop": {"en": "📉 You bought this before, and it is cheaper right now", "zh": "📉 您以前买过它，现在更便宜了",
                    "es": "📉 Ya lo compraste antes y ahora está más barato"},
    "f_cross_n": {"en": "🤝 <b>{n}</b> customers who bought {p} also picked this", "zh": "🤝 购买过 {p} 的 <b>{n}</b> 位客户也选了它",
                  "es": "🤝 <b>{n}</b> clientes que compraron {p} también eligieron esto"},
    "f_cross": {"en": "🤝 A popular pick among {p} buyers", "zh": "🤝 {p} 的买家都很喜欢", "es": "🤝 Muy elegido entre quienes compraron {p}"},
    "f_loyal": {"en": "🧾 You've placed <b>{o}</b> orders with us. Thank you!", "zh": "🧾 您已在我们这里下了 <b>{o}</b> 单，谢谢！",
                "es": "🧾 Has hecho <b>{o}</b> pedidos con nosotros, ¡gracias!"},
    "f_winback": {"en": "🧾 It's been <b>{d} days</b> since your last order", "zh": "🧾 距离您上次下单已过去 <b>{d} 天</b>",
                  "es": "🧾 Han pasado <b>{d} días</b> desde tu último pedido"},
    # product card labels
    "price": {"en": "Price", "zh": "价格", "es": "Precio"}, "stock": {"en": "In stock", "zh": "库存", "es": "En stock"},
    "delivery": {"en": "Delivery", "zh": "发货", "es": "Entrega"}, "warranty": {"en": "Warranty", "zh": "质保", "es": "Garantía"},
    "wallet": {"en": "💳 You have <b>${a}</b> in your wallet", "zh": "💳 您的钱包余额：<b>${a}</b>", "es": "💳 Tienes <b>${a}</b> en tu billetera"},
    "flash": {"en": "⏳ Flash deal ends in <b>{t}</b>", "zh": "⏳ 限时特价还剩 <b>{t}</b>", "es": "⏳ La oferta termina en <b>{t}</b>"},
    "low": {"en": "🔥 Only <b>{n}</b> left", "zh": "🔥 仅剩 <b>{n}</b> 件", "es": "🔥 Solo quedan <b>{n}</b>"},
    "rating": {"en": "⭐ <b>{a}</b> · {n} reviews", "zh": "⭐ <b>{a}</b> · {n} 条评价", "es": "⭐ <b>{a}</b> · {n} reseñas"},
    "code": {"en": "🎟 Your personal code: <b>{c}</b> · <b>{p}% off</b>, valid {d} days",
             "zh": "🎟 您的专属优惠码：<b>{c}</b> · 立减 <b>{p}%</b>，{d} 天内有效",
             "es": "🎟 Tu código personal: <b>{c}</b> · <b>{p}% de descuento</b>, válido {d} días"},
    "btn_buy": {"en": "🛒 Buy now", "zh": "🛒 立即购买", "es": "🛒 Comprar ahora"},
    "btn_claim": {"en": "🎟 Claim my discount", "zh": "🎟 领取我的优惠", "es": "🎟 Obtener mi descuento"},
    "test": {"en": "🧪 <b>TEST preview</b> (only you got this)", "zh": "🧪 <b>测试预览</b>（只有你收到）", "es": "🧪 <b>Vista previa de prueba</b> (solo tú la recibes)"},
    # fallback hook when Gemini is unavailable (never claims delivery / stock / price)
    "tag_renew": {"en": "<b>Keep your subscription going</b>\n<i>Renew in a few taps and stay covered.</i>",
                  "zh": "<b>让您的订阅继续有效</b>\n<i>几步即可续费，保持无忧。</i>",
                  "es": "<b>Mantén tu suscripción activa</b>\n<i>Renueva en unos toques y sigue cubierto.</i>"},
    "tag_pricedrop": {"en": "<b>Good news: the price just dropped</b>\n<i>A product you already know is cheaper right now.</i>",
                      "zh": "<b>好消息：价格下调了</b>\n<i>您熟悉的商品现在更便宜。</i>",
                      "es": "<b>Buenas noticias: bajó el precio</b>\n<i>Un producto que ya conoces está más barato.</i>"},
    "tag_crosssell": {"en": "<b>You might like this one</b>\n<i>A popular pick among customers with similar taste.</i>",
                      "zh": "<b>您可能会喜欢</b>\n<i>口味相近的客户都喜欢这款。</i>",
                      "es": "<b>Quizás te guste este</b>\n<i>Una opción popular entre clientes con gustos similares.</i>"},
    "tag_loyal": {"en": "<b>Thank you for being with us</b>\n<i>Here is your favourite again, whenever you need it.</i>",
                  "zh": "<b>感谢您一直陪伴我们</b>\n<i>您喜欢的商品，随时可再次购买。</i>",
                  "es": "<b>Gracias por estar con nosotros</b>\n<i>Aquí tienes tu favorito cuando lo necesites.</i>"},
    "tag_winback": {"en": "<b>We missed you</b>\n<i>Your favourite is still here whenever you are ready.</i>",
                    "zh": "<b>我们想念您</b>\n<i>您喜欢的商品一直都在。</i>",
                    "es": "<b>Te extrañamos</b>\n<i>Tu favorito sigue aquí cuando quieras.</i>"},
    "tag_newcomer": {"en": "<b>Today's pick for you</b>", "zh": "<b>今日为您推荐</b>", "es": "<b>La selección de hoy para ti</b>"},
}


def _t(key, language, **kw):
    d = _SM[key]
    s = d.get(language) or d["en"]
    return s.format(**kw) if kw else s


def _pick_lang(language, use_language=True):
    return language if use_language and language in ("en", "zh", "es") else "en"


def _first_name(name):
    n = " ".join(str(name or "").split())
    return n.split(" ")[0][:20] if n else ""


def _left(delta):
    s = max(0, int(delta.total_seconds()))
    d, h, m = s // 86400, (s % 86400) // 3600, (s % 3600) // 60
    return f"{d}d {h}h" if d else (f"{h}h {m}m" if h else f"{max(m, 1)}m")


def _smart_fact(it, by_id, language):
    r, f = it["reason"], it["facts"]
    if r == "renew":
        t = _t("f_renew", language, d=f["days_ago"])
        return t + (_t("f_renew_t", language, t=f["times"]) if f.get("times", 1) > 1 else "")
    if r == "pricedrop":
        return _t("f_pricedrop", language)
    if r == "crosssell":
        src = by_id.get(f.get("from_pid"))
        if src is None:
            return ""
        who = f"<b>{esc(_clean_name(src['name']))}</b>"
        return _t("f_cross_n", language, n=f["people"], p=who) if f["people"] >= 5 else _t("f_cross", language, p=who)
    if r == "loyal":
        return _t("f_loyal", language, o=it["orders"])
    if r == "winback":
        return _t("f_winback", language, d=f["days_ago"])
    return ""


def _smart_text(it, p, by_id, cfg, head, language, code=None, test=False):
    """The whole personal message. Every number comes from the database."""
    reason = it["reason"]
    name = esc(_first_name(it.get("name"))) if cfg["names"] else ""
    plain, named = _SM["top_" + reason].get(language, _SM["top_" + reason]["en"])
    top = named.format(n=name) if name else plain
    lines = ([_t("test", language)] if test else []) + ([top] if top else []) + [head]
    fact = _smart_fact(it, by_id, language)
    if fact:
        lines += ["", fact]
    lines += ["", _DIV, card_name_html(p)]

    price, old = float(p["price"]), p["old_price"]
    fl = db.flash_for(p["id"]) if cfg["urgency"] else None
    if fl and float(fl["price"]) < price:
        old, price = price, float(fl["price"])
    pct = discount_pct(old, price)
    lbl = _t("price", language)
    lines.append(f"💰 <s>${money(old)}</s> → <b>${money(price)}</b>  (🔻{pct}% OFF)" if pct
                 else f"💰 {lbl}: <b>${money(price)}</b>")
    if cfg["reviews"]:
        avg, n = db.product_rating(p["id"])
        if n >= 3:
            lines.append(_t("rating", language, a=f"{avg:g}", n=n))
    if not is_manual(p):
        if cfg["urgency"] and 0 < int(p["stock"]) <= LOW_STOCK_THRESHOLD:
            lines.append(_t("low", language, n=p["stock"]))
        else:
            lines.append(f"📦 {_t('stock', language)}: <b>{p['stock']}</b>")
    if fl and cfg["urgency"]:
        lines.append(_t("flash", language, t=_left(fl["end"] - datetime.now(timezone.utc))))
    for icon, key in (("⚡", "delivery"), ("🛡", "warranty")):
        if key == "warranty" and not B.is_manual(p):
            continue
        v = " ".join(str(p[key] or "").split())[:60]
        if v:
            lines.append(f"{icon} {_t(key, language)}: {esc(v)}")
    lines.append(_DIV)
    if code:
        lines.append(_t("code", language, c=code[0], p=code[1], d=code[2]))
    if it.get("balance", 0) >= 0.5:
        lines.append(_t("wallet", language, a=money(it["balance"])))
    return "\n".join(lines)


def _make_winback_code(cfg):
    """One-time personal code for a returning customer: (code, percent, days) or None."""
    import secrets
    pct = cfg.get("winback_pct", 0)
    if pct <= 0:
        return None
    for _ in range(4):
        code = "WB" + secrets.token_hex(3).upper()
        try:
            db.promo_add(code, "percent", pct, max_uses=1, days=cfg["winback_code_days"])
            return code, pct, cfg["winback_code_days"]
        except ValueError:
            continue
    return None


def _smart_one(it, p, by_id, cfg, hooks, test=False):
    """-> (text, product_id, promo_code, language). One Gemini call per (angle, product, language)."""
    language = _pick_lang(it.get("lang"), cfg["language"])
    reason = it["reason"]
    angle = _SMART_ANGLE.get(reason, "normal")
    key = (angle, p["id"], language)
    if key not in hooks:
        hooks[key] = agents.write_hook(p["name"], angle, allowed_hook_emojis(), p["description"] or "", language)
    head = _hook_html(hooks[key]) or _t("tag_" + reason, language)
    code = _make_winback_code(cfg) if reason == "winback" else None
    return _smart_text(it, p, by_id, cfg, head, language, code, test), p["id"], (code[0] if code else None), language


def _build_promo_dm_smart(products, by_id):
    """Per-customer analysis of paid-order history. Returns (items, label, log_rows) or None."""
    import smart_promo
    from collections import Counter
    cfg = smart_promo.get_cfg(db)
    audience = db.get_setting("promo_dm_audience", PROMO_DM_AUDIENCE) or PROMO_DM_AUDIENCE
    ids = db.audience_ids(audience)
    if not ids:
        return None
    disc = lambda x: discount_pct(x["old_price"], float(x["price"])) or 0
    picks = smart_promo.analyze(db, ids, products, disc, is_available, cfg=cfg)
    if not picks:
        return None
    gp, greason = agents.manager_pick(products, db.get_setting("promo_dm_pid", ""),
                                      LOW_STOCK_THRESHOLD, disc, is_manual)
    hooks, items, rows, count = {}, [], [], Counter()
    for it in picks:
        p = gp if it["reason"] == "newcomer" else by_id[it["pid"]]
        text, pid, code, language = _smart_one(it, p, by_id, cfg, hooks)
        items.append((it["uid"], text, pid, code, language))
        rows.append((it["uid"], p["id"], it["reason"]))
        count[it["reason"]] += 1
    db.set_setting("promo_dm_pid", str(gp["id"]))
    label = "[smart] " + " ".join(f"{k}:{v}" for k, v in count.most_common())
    return items, label, rows


async def cb_promo_claim(update, context, arg):
    """'Claim my discount' button of a personal message: saves the one-time code for this customer."""
    q = update.callback_query
    ok, msg, _kind = db.promo_redeem(q.from_user.id, arg)
    await q.answer()
    await q.message.reply_text(msg, parse_mode=HTML)


CALLBACKS["pmx"] = cb_promo_claim


def _build_smart_test(uid, reason):
    """Preview of one reason for ONE user (admin's test button). Uses a real product; nothing is logged."""
    import smart_promo
    cfg = smart_promo.get_cfg(db)
    products = [p for p in db.list_products() if is_available(p)]
    if not products:
        return None
    by_id = {p["id"]: p for p in db.list_products()}
    c = db.conn()
    u = c.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone()
    c.close()
    keys = u.keys() if u is not None else []
    p = products[0]
    other = products[1] if len(products) > 1 else products[0]
    facts = {"renew": {"days_ago": 29, "times": 2}, "pricedrop": {"days_ago": 12, "times": 1},
             "crosssell": {"from_pid": other["id"], "people": 7}, "loyal": {"days_ago": 5, "times": 3},
             "winback": {"days_ago": 60, "times": 2}, "newcomer": {}}[reason]
    it = {"uid": uid, "reason": reason, "pid": p["id"], "facts": facts,
          "balance": float(u["balance"] or 0) if u is not None and "balance" in keys else 0.0,
          "orders": 3, "name": (u["first_name"] if u is not None and "first_name" in keys else "") or "",
          "lang": (u["language"] if u is not None and "language" in keys else "") or "en"}
    text, pid, code, language = _smart_one(it, p, by_id, cfg, {}, test=True)
    return [(uid, text, pid, code, language)]


async def smart_test_job(context: ContextTypes.DEFAULT_TYPE):
    """Picks up a 'send me a test' request made on the admin website and queues it for that Telegram user."""
    try:
        raw = db.get_setting("sp_test_req", "")
        if not raw:
            return
        db.set_setting("sp_test_req", "")
        import json as _json
        req = _json.loads(raw)
        uid, reason = int(req["uid"]), str(req["reason"])
        if reason not in _SMART_ANGLE and reason != "newcomer":
            return
        items = await asyncio.to_thread(_build_smart_test, uid, reason)
        if not items:
            db.set_setting("sp_test_res", "No product in stock to build a test message.")
            return
        await asyncio.to_thread(db.queue_personal, items, "test", f"[smart-test] {reason} -> {uid}")
        db.set_setting("sp_test_res", f"Test '{reason}' queued for {uid}. It arrives within a few seconds.")
    except Exception as e:
        log.exception("smart test failed")
        db.set_setting("sp_test_res", "Test failed: " + str(e)[:150])


def _build_promo_dm():
    """Runs in a thread. Returns (items [(user_id, text)], label, log_rows) or None."""
    import random
    products = [p for p in db.list_products() if is_available(p)]
    if not products:
        return None
    by_id = {p["id"]: p for p in products}
    if PROMO_DM_SMART:
        try:
            allp = db.list_products()
            return _build_promo_dm_smart(allp, {p["id"]: p for p in allp})
        except Exception:
            log.exception("smart promo failed, using the simple promo")
    ids = db.audience_ids(PROMO_DM_AUDIENCE)
    if not ids:
        return None
    # Manager picks the general product (for people with no purchase yet / sold-out favourite)
    gp, greason = agents.manager_pick(
        products, db.get_setting("promo_dm_pid", ""), LOW_STOCK_THRESHOLD,
        lambda x: discount_pct(x["old_price"], float(x["price"])) or 0, is_manual)
    if str(gp["id"]) == str(db.get_setting("promo_dm_pid", "")) and len(products) > 1:
        gp = random.choice([x for x in products if str(x["id"]) != str(gp["id"])])
    general = _promo_dm_text(gp, greason)
    items, texts = [], {}
    last = _last_purchases() if PROMO_DM_PERSONAL else {}
    for uid in ids:
        fav = by_id.get(last.get(uid))
        if fav is None:
            items.append((uid, general))
            continue
        if fav["id"] not in texts:                 # ONE AI call per product, not per user
            texts[fav["id"]] = _promo_dm_text(fav, "renew", welcome=True)
        items.append((uid, texts[fav["id"]]))
    db.set_setting("promo_dm_pid", str(gp["id"]))
    return items, f"[promo] {gp['name']} + {len(texts)} personal", []


def _promo_dm_on():
    """Website switch (Smart Promo page) wins over the PROMO_DM variable."""
    v = str(db.get_setting("promo_dm_on", "") or "")
    return (v == "1") if v != "" else PROMO_DM


async def promo_dm_job(context: ContextTypes.DEFAULT_TYPE):
    """Smart mode: every hour, message only the customers who are due AND are at their usual time of day.
    Simple mode: every PROMO_DM_EVERY_HOURS (min 6). Uses the same outbox as /broadcast, so sending is paced
    and blocked users are skipped."""
    if not _promo_dm_on():
        return
    try:
        last = float(db.get_setting("promo_dm_last", "0") or 0)
        gap = 3300 if PROMO_DM_SMART else PROMO_DM_EVERY_HOURS * 3600
        if time.time() - last < gap:
            return
        built = await asyncio.to_thread(_build_promo_dm)
        db.set_setting("promo_dm_last", str(time.time()))
        if not built:
            return
        items, label, log_rows = built
        n = await asyncio.to_thread(db.queue_personal, items, db.get_setting("promo_dm_audience", PROMO_DM_AUDIENCE), label)
        if log_rows:
            import smart_promo
            await asyncio.to_thread(smart_promo.mark_sent, db, log_rows)
        log.info("Promo DM queued for %s user(s)", n)
    except Exception:
        log.exception("promo DM failed")


# ---------------------------------------------------------------- owner safety net (new)
LOW_STOCK_THRESHOLD = int(os.getenv("LOW_STOCK_THRESHOLD", "3") or 3)
_last_error_alert = {}          # (tenant id, error type) -> unix time of the last alert


async def on_error(update, context):
    """Logs every unhandled error and tells the owner (max 1 alert / 10 min per error type)."""
    err = context.error
    log.error("Unhandled error", exc_info=err)
    try:
        import time
        tid = context.application.bot_data.get("tenant_id")
        key = (tid, type(err).__name__)
        now = time.time()
        if now - _last_error_alert.get(key, 0) < 600:
            return
        _last_error_alert[key] = now
        t = tenancy.get_tenant(tid)
        if t is None or not t.owner_id:
            return
        where = ""
        if isinstance(update, Update) and update.effective_user:
            where = f"\nUser: <code>{update.effective_user.id}</code>"
        await context.bot.send_message(
            t.owner_id,
            f"⚠️ <b>Bot error</b>: <code>{esc(type(err).__name__)}</code>\n"
            f"<code>{esc(str(err)[:300])}</code>{where}\n"
            f"Check the Railway logs if it keeps repeating.",
            parse_mode=HTML)
    except Exception:
        log.exception("could not send the error alert")


async def lowstock_job(context: ContextTypes.DEFAULT_TYPE):
    """No more one Telegram message per product. Out-of-stock / low-stock products are listed on the
    admin website (Stock alerts page). Optional, OFF by default: ONE short summary per day."""
    import time as _t
    import alerts_admin
    if db.get_setting("lowstock_digest", "0") != "1":
        return
    try:
        last = float(db.get_setting("lowstock_digest_ts", "0") or 0)
    except ValueError:
        last = 0
    if _t.time() - last < 86400:
        return
    out, low, _m = alerts_admin.summary(db)
    if not out and not low:
        return
    try:
        await context.bot.send_message(
            owner_id(), f"📦 Stock summary: <b>{len(out)}</b> out of stock, <b>{len(low)}</b> running low.\n"
                        "Open the admin website → Stock alerts to see them.", parse_mode=HTML)
        db.set_setting("lowstock_digest_ts", str(_t.time()))
    except Exception:
        log.exception("stock summary failed")


async def maintenance_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner only: /maintenance on | off | (no argument = show status)."""
    if not is_owner(update.effective_user.id):
        return
    arg = (context.args[0].lower() if context.args else "")
    if arg in ("on", "off"):
        db.set_setting("maintenance", "1" if arg == "on" else "0")
    state = "ON 🛠" if db.get_setting("maintenance", "0") == "1" else "OFF ✅"
    await update.message.reply_text(
        f"Maintenance mode: <b>{state}</b>\nUse /maintenance on or /maintenance off.\n"
        f"Owner and admins can still use the bot; payments keep being checked.", parse_mode=HTML)


_fampay_logged = {}


# ---------------------------------------------------------------- /texts : edit every message from the bot
_TX_KEYS = sorted(TEXT["en"])
_TX_LANGS = (("en", "🇬🇧 EN"), ("zh", "🇨🇳 中文"), ("es", "🇪🇸 ES"))


def _tx_default(lg: str, key: str) -> str:
    return TEXT.get(lg, {}).get(key) or TEXT["en"][key]


def _tx_current(lg: str, key: str):
    """(text, is_custom)"""
    custom = _text_overrides().get(f"{lg}:{key}")
    return (custom, True) if custom is not None else (_tx_default(lg, key), False)


def _tx_list_view(lg: str, page: int, q: str):
    keys = [k for k in _TX_KEYS if textedit.match(k, TEXT["en"][k], q)]
    pages = max(1, -(-len(keys) // textedit.PAGE_SIZE))
    page = min(max(page, 0), pages - 1)
    chunk = keys[page * textedit.PAGE_SIZE:(page + 1) * textedit.PAGE_SIZE]
    ov = _text_overrides()
    rows = [[_Btn(("✏️ " if f"{lg}:{k}" in ov else "") + textedit.label(k)[:48],
                  callback_data=f"tx:K:{lg}:{_TX_KEYS.index(k)}")] for k in chunk]
    nav = []
    if page > 0:
        nav.append(_Btn("⬅️", callback_data=f"tx:L:{lg}:{page - 1}"))
    nav.append(_Btn(f"{page + 1}/{pages}", callback_data=f"tx:L:{lg}:{page}"))
    if page < pages - 1:
        nav.append(_Btn("➡️", callback_data=f"tx:L:{lg}:{page + 1}"))
    rows.append(nav)
    rows.append([_Btn(("• " if c == lg else "") + n, callback_data=f"tx:L:{c}:0") for c, n in _TX_LANGS])
    rows.append([_Btn("✖️ Close", callback_data="tx:X")])
    head = (f"✏️ <b>Edit bot messages</b> — language: <b>{lg.upper()}</b>\n"
            f"{len(keys)} messages" + (f" matching “{esc(q)}”" if q else "") + ". ✏️ = you changed it.\n"
            "Tip: <code>/texts deposit</code> searches.")
    return head, Markup(rows)


def _tx_key_view(lg: str, idx: int):
    key = _TX_KEYS[idx]
    cur, custom = _tx_current(lg, key)
    fields = textedit.fields_of(_tx_default("en", key))
    shown = cur if len(cur) <= 2500 else cur[:2500] + "\n… (shortened here, the full text is used)"
    text = (f"✏️ <b>{esc(textedit.label(key))}</b> · <code>{esc(key)}</code> · {lg.upper()}"
            f"{' · <b>custom</b>' if custom else ' · built-in'}\n\n"
            f"<pre>{esc(shown)}</pre>\n"
            + ("Placeholders (keep them, the bot fills them in): " + " ".join(f"<code>{{{esc(f)}}}</code>" for f in fields)
               if fields else "No placeholders in this message.") +
            ("\nThis is a button caption: plain text only." if textedit.is_plain(key) else ""))
    rows = [[_Btn("✏️ Edit", callback_data=f"tx:E:{lg}:{idx}"), _Btn("👁 Preview", callback_data=f"tx:P:{lg}:{idx}")]]
    if custom:
        rows.append([_Btn("♻️ Reset to built-in", callback_data=f"tx:R:{lg}:{idx}")])
    rows.append([_Btn("⬅️ Back to list", callback_data=f"tx:L:{lg}:0")])
    return text, Markup(rows)


async def texts_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner only: /texts [search word] - edit any message the bot sends."""
    if not is_owner(update.effective_user.id):
        return
    q = " ".join(context.args or []).strip()
    context.user_data["tx_q"] = q
    text, kb = _tx_list_view("en", 0, q)
    await update.message.reply_text(text, reply_markup=kb, parse_mode=HTML)


async def texts_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not is_owner(q.from_user.id):
        await q.answer("Owner only.", show_alert=True)
        return
    parts = (q.data or "").split(":")
    act = parts[1] if len(parts) > 1 else ""
    try:
        if act == "X":
            clear_await(context)
            await q.answer()
            await q.message.delete()
            return
        lg = parts[2] if len(parts) > 2 and parts[2] in dict(_TX_LANGS) else "en"
        if act == "L":
            page = int(parts[3]) if len(parts) > 3 else 0
            text, kb = _tx_list_view(lg, page, context.user_data.get("tx_q", ""))
        else:
            idx = int(parts[3])
            key = _TX_KEYS[idx]
            if act == "K":
                clear_await(context)
                text, kb = _tx_key_view(lg, idx)
            elif act == "R":
                db.del_settings([f"txt:{lg}:{key}"])
                _TXT_CACHE.pop(tenancy.cur().id, None)
                await q.answer("Reset to the built-in text.")
                text, kb = _tx_key_view(lg, idx)
            elif act == "P":
                cur, _ = _tx_current(lg, key)
                shown = textedit.render(cur, _tx_default("en", key))
                await q.answer()
                try:
                    await q.message.reply_text("👁 <b>Preview</b>\n\n" + shown if not textedit.is_plain(key)
                                               else "👁 Preview:\n\n" + shown,
                                               parse_mode=None if textedit.is_plain(key) else HTML)
                except Exception as e:
                    await q.message.reply_text(f"❌ Telegram cannot show this text: {e}")
                return
            elif act == "E":
                context.user_data["await"] = {"type": "txtedit", "lang": lg, "key": key}
                fields = textedit.fields_of(_tx_default("en", key))
                await q.answer()
                await q.message.reply_text(
                    f"✏️ Send the <b>new text</b> for <b>{esc(textedit.label(key))}</b> ({lg.upper()}).\n\n"
                    + ("Keep these placeholders where the bot should fill values: "
                       + " ".join(f"<code>{{{esc(f)}}}</code>" for f in fields) + "\n\n" if fields else "")
                    + ("Plain text only (it is a button caption).\n\n" if textedit.is_plain(key) else
                       "You can use Telegram bold/italic, or tags like <code>&lt;b&gt;bold&lt;/b&gt;</code>, "
                       "<code>&lt;i&gt;</code>, <code>&lt;code&gt;</code>.\n\n")
                    + "Send <code>cancel</code> to stop.", parse_mode=HTML,
                    reply_markup=Markup([[_Btn("❌ Cancel", callback_data=f"tx:K:{lg}:{idx}")]]))
                return
            else:
                await q.answer()
                return
        await q.answer()
        await q.edit_message_text(text, reply_markup=kb, parse_mode=HTML)
    except BadRequest as e:
        if "not modified" not in str(e).lower():
            log.exception("texts_callback")
        await q.answer()
    except Exception:
        log.exception("texts_callback")
        await q.answer("Something went wrong.", show_alert=True)


async def texts_edit_input(update: Update, context: ContextTypes.DEFAULT_TYPE, st):
    """The owner sent the new text for a message (called from text_msg)."""
    msg = update.message
    if not is_owner(update.effective_user.id):
        clear_await(context)
        return
    raw = msg.text or ""
    if raw.strip().lower() in ("cancel", "stop"):
        clear_await(context)
        await msg.reply_text("Cancelled. Nothing was changed.")
        return
    lg, key = st["lang"], st["key"]
    styled = {"bold", "italic", "underline", "strikethrough", "code", "pre", "text_link", "spoiler",
              "blockquote", "custom_emoji"}
    has_style = any(e.type in styled for e in (msg.entities or []))
    new = (msg.text_html if has_style and not textedit.is_plain(key) else raw).strip()
    err = textedit.validate(key, new, _tx_default("en", key))
    if err:
        await msg.reply_text(f"❌ Not saved: {err}\n\nSend the corrected text, or send cancel.")
        return
    shown = textedit.render(new, _tx_default("en", key))
    try:                                   # Telegram itself must accept it before we save
        await msg.reply_text(("👁 <b>Preview</b>\n\n" + shown) if not textedit.is_plain(key)
                             else "👁 Preview:\n\n" + shown,
                             parse_mode=None if textedit.is_plain(key) else HTML)
    except Exception as e:
        await msg.reply_text(f"❌ Telegram rejected this text, so it was not saved:\n{e}\n\n"
                             "Send the corrected text, or send cancel.")
        return
    db.set_setting(f"txt:{lg}:{key}", new)
    _TXT_CACHE.pop(tenancy.cur().id, None)
    clear_await(context)
    idx = _TX_KEYS.index(key)
    await msg.reply_text("✅ Saved. Customers see it from now on.",
                         reply_markup=Markup([[_Btn("♻️ Reset", callback_data=f"tx:R:{lg}:{idx}"),
                                               _Btn("⬅️ Messages", callback_data=f"tx:L:{lg}:0")]]))


async def fampay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Owner only: /fampay - checks the FamPay setup and says why a waiting UPI deposit is not auto-approved."""
    if not is_owner(update.effective_user.id):
        return
    try:
        if not tenancy.cur().is_main:
            await update.message.reply_text("FamPay auto-approve works on the main shop only.")
            return
        await update.message.reply_text("🔎 Checking FamPay setup, please wait...")
        rows = [d for d in db.upi_payments(status="upi_review", limit=10) if d["utr"]]
        lines = await asyncio.to_thread(fampay_verify.status_lines, rows)
        await update.message.reply_text("🔎 <b>FamPay check</b>\n\n" + "\n".join(esc(x) for x in lines)[:3800],
                                        parse_mode=HTML)
    except Exception as e:
        log.exception("/fampay failed")
        await update.message.reply_text(f"❌ /fampay error: {esc(str(e))[:300]}", parse_mode=HTML)


async def fampay_job(context: ContextTypes.DEFAULT_TYPE):
    """Every 45 s: UPI top-ups that already have a UTR are checked against the FamPay e-mails in Gmail.
    A strong match is approved automatically; everything else stays for manual review on the admin site."""
    if not fampay_verify.enabled() or not tenancy.cur().is_main:      # main shop only (uses YOUR Gmail)
        return
    rows = [d for d in db.upi_payments(status="upi_review", limit=20) if d["utr"]]
    if not rows:
        return
    results = await asyncio.to_thread(fampay_verify.verify_pending, rows)
    for dep_id, ok, why in results:
        if not ok:
            if _fampay_logged.get(dep_id) != why:          # log each reason once, not every 45 s
                _fampay_logged[dep_id] = why
                log.info("FamPay %s not auto-approved: %s", dep_id, why)
            continue
        d = db.approve_upi(dep_id, "fampay-auto")
        if not d:
            continue                      # an admin handled it first
        await announce_topup(context.bot, d["user_id"], d["amount"], "UPI")
        try:
            bal = db.get_account(d["user_id"])["balance"] or 0
            await context.bot.send_message(
                d["user_id"], tt(lang(d["user_id"]), "dep_paid", amount=money(d["amount"]), bal=money(bal)),
                parse_mode=HTML)
        except Exception:
            log.exception("could not tell the customer about the auto-approved deposit %s", dep_id)
        try:
            await notify_admins(context, f"✅ <b>UPI auto-approved</b> (FamPay email matched)\n"
                                         f"🧾 <code>{esc(dep_id)}</code> · ₹{inr_fmt(d['inr_amount'])} → ${money(d['amount'])}\n"
                                         f"🔢 UTR: <code>{esc(d['utr'])}</code>")
        except Exception:
            log.exception("admin notice for auto-approval failed")


def _in_shop(fn):
    """Wrap a repeating job so it also runs inside its own shop."""
    async def run(context):
        t = tenancy.get_tenant(context.application.bot_data["tenant_id"])
        if t is None or t.status != "active":
            return
        with tenancy.use(t):
            await fn(context)
    run.__name__ = getattr(fn, "__name__", "job")
    return run


class PerUserUpdateProcessor(SimpleUpdateProcessor):
    """Handle updates of DIFFERENT users at the same time, but one user's updates strictly in order.
    (Default python-telegram-bot handles ONE update at a time for everybody: a single slow tap made every
    other customer wait.) Same-user ordering keeps payment/quantity steps (user_data) safe."""
    def __init__(self, max_concurrent_updates=32):
        super().__init__(max_concurrent_updates)
        self._locks = {}                       # user id -> [lock, users waiting or running]

    async def do_process_update(self, update, coroutine):
        uid = update.effective_user.id if getattr(update, "effective_user", None) else 0
        slot = self._locks.get(uid)
        if slot is None:
            slot = self._locks[uid] = [asyncio.Lock(), 0]
        slot[1] += 1
        try:
            async with slot[0]:
                await coroutine
        finally:
            slot[1] -= 1
            if slot[1] <= 0 and self._locks.get(uid) is slot:
                del self._locks[uid]


def build_application(tenant):
    app = (Application.builder().token(tenant.bot_token).post_init(_set_commands)
           .concurrent_updates(PerUserUpdateProcessor(int(os.getenv("CONCURRENT_UPDATES", "32") or 32))).build())
    app.bot_data["tenant_id"] = tenant.id
    app.add_handler(TypeHandler(Update, _bind), group=-1)
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("chatid", chatid_cmd))
    app.add_handler(CommandHandler("admin", admin_cmd))
    app.add_handler(CommandHandler("emoji", emoji_cmd))
    app.add_handler(CommandHandler("ad", telethon_bot.ad_cmd))
    app.add_handler(CallbackQueryHandler(telethon_bot.ad_callback, pattern=r"^tm:"))
    app.add_handler(CommandHandler("folders", folders_cmd))
    app.add_handler(CommandHandler("emojiall", emojiall_cmd))
    app.add_handler(CommandHandler("owner", owner_cmd))
    app.add_handler(CommandHandler("exempt", exempt_cmd))
    app.add_handler(CommandHandler("unexempt", unexempt_cmd))
    app.add_handler(CommandHandler("addlink", addlink))
    app.add_handler(CommandHandler("products", products_cmd))
    app.add_handler(CommandHandler("addadmin", addadmin))
    app.add_handler(CommandHandler("removeadmin", removeadmin))
    app.add_handler(CommandHandler("setprice", setprice))
    app.add_handler(CommandHandler("setuserprice", setuserprice))
    app.add_handler(CommandHandler("setref", setref))
    app.add_handler(CommandHandler("setrate", setrate))
    app.add_handler(CommandHandler("paymentcenter", paymentcenter))
    app.add_handler(CommandHandler("reopen", reopen))
    app.add_handler(CommandHandler("tickets", tickets_cmd))
    app.add_handler(CommandHandler("apitest", apitest))
    app.add_handler(CommandHandler("backup", backup_cmd))
    app.add_handler(CommandHandler("maintenance", maintenance_cmd))
    app.add_handler(CommandHandler("fampay", fampay_cmd))
    app.add_handler(CommandHandler("texts", texts_cmd))
    app.add_handler(CommandHandler("restore", restore_cmd))
    app.add_handler(CommandHandler("cancelrestore", cancel_restore))
    app.add_handler(MessageHandler(filters.Document.ALL, restore_doc))
    app.add_handler(CommandHandler("promo", growth_bot.promo_cmd))
    app.add_handler(CommandHandler("faq", growth_bot.faq_cmd))
    app.add_handler(CommandHandler("broadcast", growth_bot.broadcast_cmd))
    app.add_handler(CommandHandler("pushmenu", pushmenu_cmd))
    app.add_handler(CommandHandler("apiproducts", apiproducts))
    app.add_handler(CommandHandler("linkapi", linkapi))
    app.add_handler(CommandHandler("unlinkapi", unlinkapi))
    app.add_handler(CommandHandler("apibalance", apibalance))
    app.add_handler(CommandHandler("withdraw", withdraw_cmd))
    app.add_handler(CallbackQueryHandler(texts_callback, pattern=r"^tx:"))
    netflix_otp.register_bot(app)
    app.add_handler(CallbackQueryHandler(on_callback))
    app.add_handler(MessageHandler(filters.Regex(MENU_RE), menu_text))
    app.add_handler(MessageHandler(filters.Regex("^" + re.escape(plain_label(netflix_otp.BTN_LABEL)) + "$"), netflix_otp.otp_msg))
    app.add_handler(MessageHandler(filters.PHOTO, photo_msg))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, text_msg))
    app.job_queue.run_once(_in_shop(menu_autopush_job), when=30)
    app.job_queue.run_repeating(_in_shop(expiry_job), interval=10, first=10)
    app.job_queue.run_repeating(_in_shop(outbox_job), interval=2, first=3)
    app.job_queue.run_repeating(_in_shop(growth_bot.growth_job), interval=120, first=45)
    app.job_queue.run_repeating(_in_shop(provider_job), interval=60, first=15)
    app.job_queue.run_repeating(_in_shop(compare_job), interval=300, first=90)
    app.job_queue.run_repeating(_in_shop(backup_job), interval=86400, first=600)
    app.job_queue.run_repeating(_in_shop(lowstock_job), interval=1800, first=120)
    app.job_queue.run_repeating(_in_shop(fampay_job), interval=45, first=30)
    app.add_error_handler(on_error)
    app.job_queue.run_repeating(_in_shop(promo_dm_job), interval=1800, first=300)
    app.job_queue.run_repeating(_in_shop(smart_test_job), interval=10, first=20)
    if PROMO_ADS:
        app.job_queue.run_repeating(_in_shop(promo_job), interval=PROMO_INTERVAL_MIN * 60, first=60)
    return app


async def _start_bot(tenant):
    app = build_application(tenant)
    await app.initialize()
    await app.start()
    await app.updater.start_polling()
    await redis_workers.start(app, tenant.id, _outbox_deliver)
    return app


async def _stop_bot(app):
    try:
        await redis_workers.stop(app)
    except Exception:
        log.exception("error while stopping the outbox workers")
    for step in (app.updater.stop, app.stop, app.shutdown):
        try:
            await step()
        except Exception:
            log.exception("error while stopping a bot")


MANAGER_INTERVAL = 10      # seconds between checks for new / changed / suspended shops


async def run_all():
    """Keeps one running bot per active seller. Checks every 10 s, so a seller who just saved
    their bot token on the website (or was approved/suspended) goes live without a restart."""
    import signal
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass
    running = {}      # tenant id -> (application, token hash)
    failed = {}       # tenant id -> (token hash, time, retryable) of a failed start
    RETRY_AFTER = 30  # seconds before a start that failed on a network problem is tried again
    log.info("bot manager started")
    while not stop.is_set():
        try:
            wanted = {t.id: t for t in await asyncio.to_thread(tenancy.runnable_tenants)}
        except Exception:
            log.exception("could not read the shop list")
            wanted = None
        if wanted is not None:
            for tid in list(running):
                app, tok = running[tid]
                t = wanted.get(tid)
                if t is None or tenancy._hash(t.bot_token) != tok:
                    log.info("stopping bot of shop %s", tid)
                    await _stop_bot(app)
                    del running[tid]
                    tenancy.set_bot_state(tid, "stopped")
            for tid, t in wanted.items():
                tok = tenancy._hash(t.bot_token)
                f = failed.get(tid)
                if tid in running:
                    continue
                if f and f[0] == tok and not (f[2] and time.time() - f[1] >= RETRY_AFTER):
                    continue
                try:
                    running[tid] = (await _start_bot(t), tok)
                    failed.pop(tid, None)
                    tenancy.set_bot_state(tid, "running")
                    log.info("bot of shop %s started", tid)
                except Exception as e:
                    failed[tid] = (tok, time.time(), isinstance(e, (NetworkError, TimedOut, OSError)))
                    log.exception("bot of shop %s could not start", tid)
                    tenancy.set_bot_state(tid, "error", str(e))
        try:
            await asyncio.wait_for(stop.wait(), timeout=MANAGER_INTERVAL)
        except asyncio.TimeoutError:
            pass
    for tid, (app, _) in list(running.items()):
        await _stop_bot(app)


def main():
    tenancy.init_all()
    if not tenancy.get_tenant(tenancy.MAIN_ID).can_run_bot:
        log.warning("Main shop: BOT_TOKEN / OWNER_ID not set - only seller bots will run.")
    return run_all()
