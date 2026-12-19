# Alpha 1 - add-on Telegram shop bot (for the "Digital Store" project)

Alpha 1 is a **separate bot** (own token, own database file) that runs inside the same Railway service as the
old store bot. Everything lives in this folder. Nothing else in the project depends on it.

## Rules for anyone editing (human or AI)
1. Change files **only inside `alpha1/`**. The old project is touched in exactly two places, both marked
   `>>> alpha1 ... <<< alpha1`: `run.py` (3 lines that call `alpha1.start()`) and `requirements.txt` (3 lines).
2. Never import old-project modules (`bot`, `db`, `web`, ...) from here, and never write to `shop.db`.
   Alpha 1 uses its own `alpha1.db`.
3. New environment variables must start with `A1_` and be added to `config.py` (`ENV_NAMES` list too, so
   uninstall can list them).
4. Keep every failure inside Alpha 1: it runs in its own thread and must never stop the old bot.

## Where to change what
| I want to change...                          | Edit this file       |
|----------------------------------------------|----------------------|
| Customer screens, buying, profile, top-up    | `user.py`            |
| Admin panel buttons and actions              | `admin.py`           |
| Binance Pay / BEP20 auto payments            | `payments.py`        |
| Premium emoji slots, button look             | `ui.py` (`EMO` dict) |
| Tables / DB helpers                          | `database.py`        |
| Env variables, defaults                      | `config.py`          |
| Bot start, commands, middleware              | `app.py`             |
| Thread start / safety checks                 | `__init__.py`        |

## Install (adds the two marked blocks)
    python alpha1/install.py
Then in Railway -> Variables add:
- `A1_BOT_TOKEN` - NEW bot from @BotFather (must differ from `BOT_TOKEN`)
- `A1_OWNER_ID`  - your numeric Telegram ID (first owner; can be transferred from the bot later)
- Optional auto payments: `A1_BINANCE_API_KEY`, `A1_BINANCE_API_SECRET`, `A1_BINANCE_PAY_ID`, `A1_BEP20_WALLET`,
  `A1_BSC_RPC_URL`, `A1_INVOICE_MINUTES`, `A1_POLL_SECONDS`, `A1_MIN_TOPUP`, `A1_BRAND`, `A1_DB_PATH`
Redeploy. `python alpha1/check.py` shows what is configured. Database: `alpha1.db` next to `shop.db`
(same Railway volume), or set `A1_DB_PATH`.

## Remove completely
    python alpha1/uninstall.py
Deletes `alpha1.db`, the two marked blocks, and this folder, then prints the `A1_*` variables to delete in Railway.
Manual leftovers (code can't do these): delete the bot in @BotFather, clean old Git history/Railway logs.
Option `--keep-data` keeps `alpha1.db`. Without the script, removal by hand = the same 4 steps.

## Notes
- Binance API key: Reading permission only. Railway region may be blocked by Binance (check Admin -> Payment status).
- Premium emojis need the bot owner to have Telegram Premium; admins pick them in Admin Panel -> Premium emojis.
- Later "full shift": a one-time script can copy users/balances/products from `shop.db` into `alpha1.db`
  (not included yet).
