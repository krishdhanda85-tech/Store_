"""Builds and runs the Alpha 1 bot (aiogram). Called from __init__.start() in its own thread."""
import asyncio
import logging

from aiogram import BaseMiddleware, Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import BotCommand

from . import admin, payments, user
from . import config as cfg
from . import database as d
from .i18n import from_code
from .ui import load_emojis

log = logging.getLogger("alpha1")


class RegisterUser(BaseMiddleware):
    """Saves every user who talks to the bot."""
    async def __call__(self, handler, event, data):
        u = data.get("event_from_user")
        if u:
            await d.run("INSERT OR IGNORE INTO users(id,username) VALUES(?,?)", u.id, u.username or "")
            await d.run("UPDATE users SET username=? WHERE id=?", u.username or "", u.id)
            await d.run("UPDATE users SET lang=? WHERE id=? AND (lang IS NULL OR lang='')",
                        from_code(u.language_code), u.id)
        return await handler(event, data)


async def main():
    await d.init()
    if not await d.get("owner_id") and cfg.OWNER_ID:
        await d.put("owner_id", str(cfg.OWNER_ID))
    await load_emojis()
    bot = Bot(cfg.TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    dp = Dispatcher(storage=MemoryStorage())
    dp.update.outer_middleware(RegisterUser())
    dp.include_routers(admin.router, user.router)        # admin first
    await bot.set_my_commands([BotCommand(command="start", description="Main menu"),
                               BotCommand(command="products", description="Catalog"),
                               BotCommand(command="profile", description="Profile"),
                               BotCommand(command="wallet", description="Wallet"),
                               BotCommand(command="deposit", description="Top up balance")])
    await bot.delete_webhook()
    poller = asyncio.create_task(payments.poller(bot))   # keep a reference
    log.info("Alpha 1 started")
    try:
        await dp.start_polling(bot, handle_signals=False)    # handle_signals=False: we run in a thread
    finally:
        poller.cancel()
