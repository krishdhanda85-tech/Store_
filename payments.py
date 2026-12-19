"""Auto top-ups: Binance Pay + USDT BEP20 (invoice with a unique amount, matched by a background poller)."""
import asyncio
import hashlib
import hmac
import html
import logging
import random
import time
from urllib.parse import urlencode

import aiohttp
from aiogram import Bot
from aiogram.types import Message

from . import config as cfg
from . import database as d
from .ui import e, btn, ikb

log = logging.getLogger("alpha1.pay")
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


async def create_invoice(m: Message, method, base):
    async with d.LOCK:
        taken = {round(r[0], 3) for r in await d.fetch("SELECT amount FROM invoices WHERE method=? AND status='pending'", method)}
        amt = None
        for _ in range(300):
            c = round(base + random.randint(1, 99) / 1000, 3)
            if c not in taken:
                amt = c
                break
        if amt is None:
            return await m.answer("Server busy, try again in a minute.")
        iid = await d.run("INSERT INTO invoices(user_id,method,base,amount,created) VALUES(?,?,?,?,?)",
                          m.from_user.id, method, base, amt, time.time())
    where = (f"Binance Pay ID: <code>{html.escape(cfg.BINANCE_PAY_ID)}</code>" if method == "binance"
             else f"USDT (BEP20 / BSC) address:\n<code>{html.escape(cfg.BEP20_WALLET)}</code>")
    await m.answer(f"{e('money')} <b>Invoice #{iid}</b>\n\n{where}\n\nSend EXACTLY: <code>{amt:.3f}</code> USDT\n\n"
                   f"Exact amount is required (it identifies your payment). Valid for {cfg.INVOICE_MINUTES} min. "
                   f"Balance is credited automatically after payment.",
                   reply_markup=ikb([[btn("Cancel invoice", f"inv_cancel:{iid}", "back")]]))


async def match_invoice(method, amount, ts_ms=None):
    for inv in await d.fetch("SELECT * FROM invoices WHERE method=? AND status='pending'", method):
        if abs(inv["amount"] - amount) < 1e-6:
            if ts_ms is None or ts_ms >= inv["created"] * 1000 - 120000:
                return inv
    return None


async def credit_invoice(bot: Bot, inv, txid):
    async with d.LOCK:
        cur = await d.one("SELECT status FROM invoices WHERE id=?", inv["id"])
        if not cur or cur["status"] != "pending" or await d.one("SELECT 1 FROM processed_tx WHERE txid=?", txid):
            return False
        await d.db.execute("INSERT INTO processed_tx(txid) VALUES(?)", (txid,))
        await d.db.execute("UPDATE invoices SET status='paid', txid=? WHERE id=?", (txid, inv["id"]))
        await d.db.execute("UPDATE users SET balance=balance+?, topups=topups+? WHERE id=?",
                           (inv["amount"], inv["amount"], inv["user_id"]))
        await d.db.commit()
    try:
        await bot.send_message(inv["user_id"], f"{e('ok')} Payment received: <b>{inv['amount']:.3f} USDT</b> added to your balance.")
    except Exception:
        pass
    for a in await d.all_admins():
        try:
            await bot.send_message(a, f"{e('ok')} Auto top-up #{inv['id']} · user <code>{inv['user_id']}</code> · "
                                      f"{inv['amount']:.3f} USDT · {inv['method']}\n<code>{html.escape(txid)}</code>")
        except Exception:
            pass
    return True


async def rpc(session, method, params):
    async with session.post(cfg.BSC_RPC_URL, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
                            timeout=aiohttp.ClientTimeout(total=25)) as r:
        j = await r.json(content_type=None)
    if "error" in j:
        raise RuntimeError(j["error"])
    return j["result"]


async def poll_bep20(bot, session):
    latest = int(await rpc(session, "eth_blockNumber", []), 16) - 2          # small confirmation delay
    pending = (await d.one("SELECT COUNT(*) FROM invoices WHERE method='bep20' AND status='pending'"))[0]
    if not pending:
        await d.put("bsc_last", str(latest))
        return
    last = int(await d.get("bsc_last", "0") or 0) or latest - 50
    topic_to = "0x" + cfg.BEP20_WALLET.lower().replace("0x", "").rjust(64, "0")
    while last < latest:
        frm, to = last + 1, min(latest, last + 2000)
        logs = await rpc(session, "eth_getLogs", [{"fromBlock": hex(frm), "toBlock": hex(to),
                                                   "address": cfg.USDT_CONTRACT, "topics": [TRANSFER, None, topic_to]}])
        for lg in logs:
            amt = int(lg["data"], 16) / 1e18
            inv = await match_invoice("bep20", amt)
            if inv:
                await credit_invoice(bot, inv, f"{lg['transactionHash']}:{lg['logIndex']}")
        last = to
        await d.put("bsc_last", str(last))


async def poll_binance(bot, session):
    pending = (await d.one("SELECT COUNT(*) FROM invoices WHERE method='binance' AND status='pending'"))[0]
    if not pending:
        return
    now = int(time.time() * 1000)
    qs = urlencode({"startTimestamp": now - 3600 * 1000, "endTimestamp": now, "limit": 100,
                    "timestamp": now, "recvWindow": 10000})
    sig = hmac.new(cfg.BINANCE_API_SECRET.encode(), qs.encode(), hashlib.sha256).hexdigest()
    async with session.get(f"{cfg.BINANCE_BASE_URL}/sapi/v1/pay/transactions?{qs}&signature={sig}",
                           headers={"X-MBX-APIKEY": cfg.BINANCE_API_KEY}, timeout=aiohttp.ClientTimeout(total=25)) as r:
        j = await r.json(content_type=None)
    if str(j.get("code")) != "000000":
        log.warning("Binance pay API error: %s", j)
        return
    for t in j.get("data") or []:
        try:
            amt = float(t["amount"])
            if amt <= 0 or t.get("currency") != "USDT":
                continue
            inv = await match_invoice("binance", amt, int(t.get("transactionTime", 0)))
            if inv:
                await credit_invoice(bot, inv, "binance:" + str(t["transactionId"]))
        except Exception:
            log.exception("binance row")


async def poller(bot: Bot):
    async with aiohttp.ClientSession() as session:
        while True:
            try:
                await d.run("UPDATE invoices SET status='expired' WHERE status='pending' AND created<?",
                            time.time() - cfg.INVOICE_MINUTES * 60)
                if cfg.AUTO["bep20"]:
                    await poll_bep20(bot, session)
                if cfg.AUTO["binance"]:
                    await poll_binance(bot, session)
            except Exception:
                log.exception("poller")
            await asyncio.sleep(cfg.POLL_SECONDS)
