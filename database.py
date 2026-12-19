"""Alpha 1 database (its own SQLite file, never touches shop.db)."""
import asyncio
import aiosqlite
from . import config as cfg

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, username TEXT DEFAULT '', balance REAL DEFAULT 0,
  topups REAL DEFAULT 0, orders INTEGER DEFAULT 0, items INTEGER DEFAULT 0, spent REAL DEFAULT 0, refunds REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS categories(id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, emoji_id TEXT);
CREATE TABLE IF NOT EXISTS products(id INTEGER PRIMARY KEY AUTOINCREMENT, cat_id INTEGER, name TEXT, price REAL, emoji_id TEXT);
CREATE TABLE IF NOT EXISTS stock(id INTEGER PRIMARY KEY AUTOINCREMENT, product_id INTEGER, data TEXT, sold INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS purchases(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, product_name TEXT, price REAL, data TEXT);
CREATE TABLE IF NOT EXISTS topups(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, amount REAL, method TEXT, proof TEXT, status TEXT DEFAULT 'pending');
CREATE TABLE IF NOT EXISTS admins(user_id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS emojis(key TEXT PRIMARY KEY, emoji_id TEXT);
CREATE TABLE IF NOT EXISTS invoices(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, method TEXT, base REAL,
  amount REAL, status TEXT DEFAULT 'pending', created REAL, txid TEXT);
CREATE TABLE IF NOT EXISTS processed_tx(txid TEXT PRIMARY KEY);
"""
db = None
LOCK = None


async def init():
    global db, LOCK
    LOCK = asyncio.Lock()
    db = await aiosqlite.connect(cfg.DB_PATH)
    db.row_factory = aiosqlite.Row
    await db.execute("PRAGMA journal_mode=WAL")
    await db.executescript(SCHEMA)
    cols = [r[1] for r in await (await db.execute("PRAGMA table_info(products)")).fetchall()]
    ucols = [r[1] for r in await (await db.execute("PRAGMA table_info(users)")).fetchall()]
    icols = [r[1] for r in await (await db.execute("PRAGMA table_info(invoices)")).fetchall()]
    if "qty" not in icols:
        await db.execute("ALTER TABLE invoices ADD COLUMN qty INTEGER DEFAULT 1")
    if "product_id" not in icols:
        await db.execute("ALTER TABLE invoices ADD COLUMN product_id INTEGER DEFAULT 0")
    if "lang" not in ucols:
        await db.execute("ALTER TABLE users ADD COLUMN lang TEXT DEFAULT ''")
    if "lang_ok" not in ucols:                       # 1 = user already picked a language
        await db.execute("ALTER TABLE users ADD COLUMN lang_ok INTEGER DEFAULT 0")
        await db.execute("UPDATE users SET lang_ok=1")      # existing users keep their language, no pop-up
    if "description" not in cols:
        await db.execute("ALTER TABLE products ADD COLUMN description TEXT DEFAULT ''")
    await db.commit()


async def fetch(sql, *a):
    async with db.execute(sql, a) as c:
        return await c.fetchall()


async def one(sql, *a):
    r = await fetch(sql, *a)
    return r[0] if r else None


async def run(sql, *a):
    c = await db.execute(sql, a)
    await db.commit()
    return c.lastrowid


async def get(key, default=""):
    r = await one("SELECT value FROM settings WHERE key=?", key)
    return r[0] if r else default


async def put(key, val):
    await run("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", key, val)


async def owner_id():
    return int(await get("owner_id", "0") or 0)


async def is_admin(uid):
    if uid == await owner_id():
        return True
    return bool(await one("SELECT 1 FROM admins WHERE user_id=?", uid))


async def all_admins():
    ids = {await owner_id()}
    for r in await fetch("SELECT user_id FROM admins"):
        ids.add(r[0])
    return ids


async def purchase(uid, pid, qty=1):
    """Buy qty items with the user's balance. Returns (status, product, [stock rows], user_row);
    status: ok | nop (no product) | nostock | nobal."""
    qty = max(1, int(qty))
    async with LOCK:
        p = await one("SELECT * FROM products WHERE id=?", pid)
        u = await one("SELECT * FROM users WHERE id=?", uid)
        if not p or not u:
            return "nop", p, [], u
        rows = await fetch("SELECT * FROM stock WHERE product_id=? AND sold=0 ORDER BY id LIMIT ?", pid, qty)
        if len(rows) < qty:
            return "nostock", p, rows, u
        total = p["price"] * qty
        if u["balance"] < total - 1e-9:
            return "nobal", p, rows, u
        for s in rows:
            await db.execute("UPDATE stock SET sold=1 WHERE id=?", (s["id"],))
            await db.execute("INSERT INTO purchases(user_id,product_name,price,data) VALUES(?,?,?,?)",
                             (uid, p["name"], p["price"], s["data"]))
        await db.execute("UPDATE users SET balance=balance-?, orders=orders+1, items=items+?, spent=spent+? WHERE id=?",
                         (total, qty, total, uid))
        await db.commit()
        return "ok", p, rows, u
