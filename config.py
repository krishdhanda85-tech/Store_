"""All Alpha 1 settings. Every environment variable starts with A1_ (so nothing clashes with the old bot).
Edit values in Railway -> Variables, not in this file."""
import os


def _f(name, default=""):
    return os.getenv(name, default).strip()


# ---- required ----
TOKEN = _f("A1_BOT_TOKEN")                      # a NEW bot from BotFather (must differ from BOT_TOKEN)
OWNER_ID = int(_f("A1_OWNER_ID", "0") or 0)     # first owner only; later change from the bot itself
BRAND = _f("A1_BRAND", "Alpha 1")               # name used in the default welcome text

# ---- database: its own file, next to the main DB (same Railway volume) ----
_main = os.getenv("DB_PATH", "shop.db")
DB_PATH = _f("A1_DB_PATH") or os.path.join(os.path.dirname(os.path.abspath(_main)), "alpha1.db")

# ---- auto payments (optional; missing -> that method uses manual admin approval) ----
BEP20_WALLET = _f("A1_BEP20_WALLET")
BSC_RPC_URL = _f("A1_BSC_RPC_URL", "https://bsc-dataseed.binance.org")
USDT_CONTRACT = _f("A1_USDT_CONTRACT", "0x55d398326f99059fF775485246999027B3197955").lower()
TRON_WALLET = _f("A1_TRON_WALLET")
TRON_API_URL = _f("A1_TRON_API_URL", "https://api.trongrid.io")
TRON_API_KEY = _f("A1_TRON_API_KEY")                 # optional TronGrid key (higher rate limit)
TRON_USDT = _f("A1_TRON_USDT", "TR7NHqjeKQxGTCi8q8ZY4pL8otSzgjLj6t")
INVOICE_MINUTES = int(_f("A1_INVOICE_MINUTES", "30") or 30)
POLL_SECONDS = int(_f("A1_POLL_SECONDS", "30") or 30)
MIN_TOPUP = float(_f("A1_MIN_TOPUP", "1") or 1)

AUTO = {"bep20": bool(BEP20_WALLET), "tron": bool(TRON_WALLET)}      # TON is always manual (admin approval)

ENV_NAMES = ["A1_BOT_TOKEN", "A1_OWNER_ID", "A1_BRAND", "A1_DB_PATH", "A1_BEP20_WALLET", "A1_BSC_RPC_URL",
             "A1_USDT_CONTRACT", "A1_TRON_WALLET", "A1_TRON_API_URL", "A1_TRON_API_KEY", "A1_TRON_USDT",
             "A1_INVOICE_MINUTES", "A1_POLL_SECONDS", "A1_MIN_TOPUP"]
