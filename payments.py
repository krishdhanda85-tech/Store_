"""Auto top-ups: USDT TRON (TRC20) + USDT BEP20 (invoice with a unique amount, matched by a background poller)."""
import asyncio
import html
import logging
import random
import time

import aiohttp
from aiogram import Bot
from aiogram.types import Message

from . import config as cfg
from . import database as d
from .i18n import lang as user_lang, tr
from .ui import e, btn, ikb

log = logging.getLogger("alpha1.pay")
TRANSFER = "0xddf252ad1be2c89b69c2b068fc378daa952ba7f163c4a11628f55a4df523b3ef"


async def create_invoice(m: Message, method, base, lg="en", uid=None, pid=0, qty=1):
    uid = uid or m.from_user.id
    async with d.LOCK:
        taken = {round(r[0], 3) for r in await d.fetch("SELECT amount FROM invoices WHERE method=? AND status='pending'", method)}
        amt = None
        for _ in range(300):
            c = round(base + random.randint(1, 99) / 1000, 3)
            if c not in taken:
                amt = c
                break
        if amt is None:
            return await m.answer(tr(lg, "busy"))
        iid = await d.run("INSERT INTO invoices(user_id,method,base,amount,created,product_id,qty) VALUES(?,?,?,?,?,?,?)",
                          uid, method, base, amt, time.time(), pid, qty)
    addr = cfg.TRON_WALLET if method == "tron" else cfg.BEP20_WALLET
    where = f"{tr(lg, 'addr_tron' if method == 'tron' else 'addr_bep20')}\n<code>{html.escape(addr)}</code>"
    extra = ""
    if pid:
        pr = await d.one("SELECT name FROM products WHERE id=?", pid)
        extra = tr(lg, "inv_product", name=html.escape(pr["name"]), qty=qty) if pr else ""
    await m.answer(f"{e('money')} " + tr(lg, "inv_text", id=iid, where=where, amt=f"{amt:.3f}", min=cfg.INVOICE_MINUTES) + extra,
                   reply_markup=ikb([[btn(tr(lg, "b_cancel_inv"), f"inv_cancel:{iid}", "back")]]))


async def match_invoice(method, amount, ts_ms=None):
    for inv in await d.fetch("SELECT * FROM invoices WHERE method=? AND status='pending'", method):
        if abs(inv["amount"] - amount) < 1e-6:
            if ts_ms is None or ts_ms >= inv["created"] * 1000 - 120000:
                return inv
    return None


async def send_purchase(bot: Bot, uid, lg, p, rows):
    head = f"{e('ok')} <b>{tr(lg, 'buy_ok')}</b>\n{html.escape(p['name'])}" + (f" × {len(rows)}" if len(rows) > 1 else "")
    body = "\n".join(f"<code>{html.escape(s['data'])}</code>" for s in rows)
    if len(head) + len(body) < 3800:
        return await bot.send_message(uid, f"{head}\n\n{body}")
    from aiogram.types import BufferedInputFile             # big order: send the items as a text file
    txt = "\n".join(s["data"] for s in rows).encode()
    await bot.send_message(uid, head)
    await bot.send_document(uid, BufferedInputFile(txt, filename="order.txt"))


async def deliver(bot: Bot, uid, pid, qty=1):
    """Direct payment: after the invoice is credited, buy the product for the customer."""
    try:
        lg = await user_lang(uid)
        st, p, rows, _u = await d.purchase(uid, pid, qty)
        if st == "ok":
            await send_purchase(bot, uid, lg, p, rows)
        elif st == "nostock":
            await bot.send_message(uid, tr(lg, "pay_no_stock"))
    except Exception:
        log.exception("direct payment delivery")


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
        lg = await user_lang(inv["user_id"])
        await bot.send_message(inv["user_id"], f"{e('ok')} " + tr(lg, "paid", amt=f"{inv['amount']:.3f}"))
    except Exception:
        pass
    if inv["product_id"]:
        await deliver(bot, inv["user_id"], inv["product_id"], inv["qty"] or 1)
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


async def poll_tron(bot, session):
    rows = await d.fetch("SELECT created FROM invoices WHERE method='tron' AND status='pending'")
    if not rows:
        return
    since = int(min(r[0] for r in rows) * 1000) - 120000
    headers = {"TRON-PRO-API-KEY": cfg.TRON_API_KEY} if cfg.TRON_API_KEY else {}
    url = f"{cfg.TRON_API_URL}/v1/accounts/{cfg.TRON_WALLET}/transactions/trc20"
    params = {"only_to": "true", "limit": 100, "contract_address": cfg.TRON_USDT,
              "min_timestamp": since, "order_by": "block_timestamp,desc"}
    async with session.get(url, params=params, headers=headers, timeout=aiohttp.ClientTimeout(total=25)) as r:
        j = await r.json(content_type=None)
    if not j.get("success", True) and not j.get("data"):
        log.warning("TronGrid error: %s", j)
        return
    for t in j.get("data") or []:
        try:
            if t.get("to") != cfg.TRON_WALLET:
                continue
            dec = int((t.get("token_info") or {}).get("decimals", 6))
            amt = int(t["value"]) / 10 ** dec
            inv = await match_invoice("tron", amt, int(t.get("block_timestamp", 0)))
            if inv:
                await credit_invoice(bot, inv, "tron:" + str(t["transaction_id"]))
        except Exception:
            log.exception("tron row")


async def poller(bot: Bot):
    async with aiohttp.ClientSession() as session:
        while True:
            try:
                await d.run("UPDATE invoices SET status='expired' WHERE status='pending' AND created<?",
                            time.time() - cfg.INVOICE_MINUTES * 60)
            except Exception:
                log.exception("poller")
            for name, fn in (("bep20", poll_bep20), ("tron", poll_tron)):     # each method fails on its own
                if cfg.AUTO[name]:
                    try:
                        await fn(bot, session)
                    except Exception:
                        log.exception("poller %s", name)
            await asyncio.sleep(cfg.POLL_SECONDS)
