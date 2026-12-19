"""Alpha 1 - self-contained add-on bot. The ONLY thing the old project does with it is call alpha1.start()
from run.py (a block marked '>>> alpha1'). If anything here fails, the old store bot keeps running."""
import asyncio
import logging
import os
import threading

log = logging.getLogger("alpha1")


def _run():
    try:
        from . import app
        asyncio.run(app.main())
    except Exception:
        log.exception("Alpha 1 stopped")


def start():
    """Call once from run.py (same pattern as cdk_bot.start())."""
    from . import config
    if not config.TOKEN:
        log.warning("A1_BOT_TOKEN not set - Alpha 1 is off")
        return
    if config.TOKEN == os.getenv("BOT_TOKEN", "").strip():
        log.error("A1_BOT_TOKEN must be a different bot than BOT_TOKEN - Alpha 1 is off")
        return
    threading.Thread(target=_run, daemon=True, name="alpha1").start()
