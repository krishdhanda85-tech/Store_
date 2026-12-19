"""Quick offline self-check:  python alpha1/check.py   (does not contact Telegram)"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from alpha1 import config as c  # noqa: E402

ok = lambda b: "OK " if b else "MISSING"
print("A1_BOT_TOKEN   ", ok(bool(c.TOKEN)), "(must differ from BOT_TOKEN)" if c.TOKEN == os.getenv("BOT_TOKEN", "").strip() and c.TOKEN else "")
print("A1_OWNER_ID    ", ok(bool(c.OWNER_ID)))
print("Database file  ", c.DB_PATH)
print("Binance auto   ", "ON" if c.AUTO["binance"] else "off (manual)")
print("BEP20 auto     ", "ON" if c.AUTO["bep20"] else "off (manual)")
try:
    import aiogram, aiohttp, aiosqlite  # noqa: F401
    print("Libraries       OK (aiogram", aiogram.__version__ + ")")
except Exception as e:
    print("Libraries       MISSING:", e, "-> pip install -r requirements.txt")
