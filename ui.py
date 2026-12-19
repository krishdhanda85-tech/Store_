"""Buttons, premium emojis, shared filters/middlewares."""
import html
from aiogram import BaseMiddleware
from aiogram.filters import Filter
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup
from . import database as d

# slot name -> normal emoji (fallback). Admin can map each slot to a premium emoji from the bot.
EMO = {"wave": "👋", "stock": "📦", "money": "💲", "stats": "📊", "profile": "👤", "catalog": "🗂",
       "misc": "⚙️", "cart": "🛒", "key": "🔑", "back": "❌", "ok": "✅", "wallet": "💰",
       "tron": "🔴", "ton": "💎", "bep20": "🟡", "lang": "🌐"}
EM_IDS = {}


async def load_emojis():
    EM_IDS.clear()
    for r in await d.fetch("SELECT key, emoji_id FROM emojis"):
        EM_IDS[r[0]] = r[1]


def e(k):
    """Emoji for message text (premium if set by admin, else normal)."""
    i = EM_IDS.get(k)
    return f'<tg-emoji emoji-id="{i}">{EMO[k]}</tg-emoji>' if i else EMO[k]


def pe(i):
    """Premium emoji prefix for category/product names in text."""
    return f'<tg-emoji emoji-id="{i}">⭐</tg-emoji> ' if i else ""


def btn(text, cb=None, key=None, url=None, eid=None):
    kw = {}
    label = text
    can = "icon_custom_emoji_id" in InlineKeyboardButton.model_fields
    if eid:
        if can:
            kw["icon_custom_emoji_id"] = eid          # premium icon on the button
    elif key:
        if key in EM_IDS and can:
            kw["icon_custom_emoji_id"] = EM_IDS[key]
        else:
            label = f"{EMO[key]} {text}"
    if url:
        return InlineKeyboardButton(text=label, url=url, **kw)
    return InlineKeyboardButton(text=label, callback_data=cb, **kw)


def ikb(rows):
    return InlineKeyboardMarkup(inline_keyboard=rows)


class ClearState(BaseMiddleware):
    async def __call__(self, handler, event, data):
        await data["state"].clear()
        return await handler(event, data)


class IsAdmin(Filter):
    async def __call__(self, ev):
        return await d.is_admin(ev.from_user.id)


async def edit(cb: CallbackQuery, text, kb):
    try:
        if cb.message.photo:
            raise ValueError
        await cb.message.edit_text(text, reply_markup=kb)
    except Exception:
        try:
            await cb.message.delete()
        except Exception:
            pass
        await cb.message.answer(text, reply_markup=kb)
