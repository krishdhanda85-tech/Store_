import os
import re
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

DEFAULT_REFERRAL_PERCENT = float(os.getenv("REFERRAL_PERCENT", "3"))  # used until the admin sets one
DEFAULT_INR_RATE = float(os.getenv("INR_RATE", "100"))  # INR per 1 USDT until the admin changes it

from growth import GrowthMixin, USER_COLUMNS as _GROWTH_USER_COLUMNS, ORDER_COLUMNS as _GROWTH_ORDER_COLUMNS


NF_DDL = ("CREATE TABLE IF NOT EXISTS nf_subs(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER, name TEXT, mail TEXT,"
          " profile TEXT, start_date TEXT, expires_at TEXT, order_id TEXT, source TEXT DEFAULT 'bot', notified_at TEXT,"
          " created_at TEXT DEFAULT CURRENT_TIMESTAMP)")


def nf_days(name):
    """'Netflix 3 months' -> 90, '1 year' -> 365, '2 weeks' -> 14 (default 30)."""
    m = re.search(r"(\d+)\s*(year|yr|month|mo\b|week|day)", (name or "").casefold())
    if not m:
        return 30
    n, u = int(m.group(1)), m.group(2)
    return max(1, n * (365 if u in ("year", "yr") else 30 if u.startswith("mo") else 7 if u == "week" else 1))


class Database(GrowthMixin):
    def __init__(self, path):
        self.path = path

    def conn(self):
        c = sqlite3.connect(self.path, timeout=30)
        c.row_factory = sqlite3.Row
        c.execute("PRAGMA busy_timeout=30000")
        c.execute("PRAGMA journal_mode=WAL")
        c.execute("PRAGMA synchronous=NORMAL")
        return c

    def init(self):
        c = self.conn()
        c.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            user_id INTEGER PRIMARY KEY,
            username TEXT,
            language TEXT DEFAULT 'en'
        );
        CREATE TABLE IF NOT EXISTS admins (
            user_id INTEGER PRIMARY KEY,
            added_by INTEGER,
            added_at TEXT
        );
        CREATE TABLE IF NOT EXISTS products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            price REAL NOT NULL,
            active INTEGER DEFAULT 1
        );
        CREATE TABLE IF NOT EXISTS stock (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL,
            link TEXT NOT NULL,
            sold INTEGER DEFAULT 0,
            added_by INTEGER,
            added_at TEXT
        );
        CREATE TABLE IF NOT EXISTS user_prices (
            username TEXT NOT NULL,
            product_id INTEGER NOT NULL,
            price REAL NOT NULL,
            PRIMARY KEY(username, product_id)
        );
        CREATE TABLE IF NOT EXISTS orders (
            id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            product_id INTEGER NOT NULL,
            quantity INTEGER NOT NULL,
            unit_price REAL NOT NULL,
            amount REAL NOT NULL,
            status TEXT DEFAULT 'pending',
            binance_order_id TEXT,
            checkout_url TEXT,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            paid_at TEXT,
            failure_reason TEXT
        );
        CREATE TABLE IF NOT EXISTS deposits (
            id TEXT PRIMARY KEY,
            user_id INTEGER NOT NULL,
            amount REAL NOT NULL,
            method TEXT,
            status TEXT DEFAULT 'pending',
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            paid_at TEXT
        );
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT
        );
        CREATE TABLE IF NOT EXISTS upi_accounts (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            label TEXT,
            upi_id TEXT NOT NULL,
            qr BLOB,
            qr_mime TEXT,
            active INTEGER DEFAULT 1,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS outbox (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            text TEXT NOT NULL,
            status INTEGER DEFAULT 0,   -- 0 waiting, 1 sent, 2 gave up
            tries INTEGER DEFAULT 0,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS tickets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            kind TEXT,
            status TEXT DEFAULT 'open',
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS ticket_msgs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ticket_id INTEGER NOT NULL,
            sender TEXT NOT NULL,       -- 'user' or 'admin'
            text TEXT,
            photo_id TEXT,
            created_at TEXT
        );
        CREATE TABLE IF NOT EXISTS ticket_links (
            chat_id INTEGER NOT NULL,
            msg_id INTEGER NOT NULL,
            ticket_id INTEGER NOT NULL,
            PRIMARY KEY (chat_id, msg_id)
        );
        """)
        self._growth_init(c)
        self._migrate(c)
        c.commit(); c.close()

    def _migrate(self, c):
        def cols(table):
            return {r["name"] for r in c.execute(f"PRAGMA table_info({table})")}
        add = {
            "users": [("balance", "REAL DEFAULT 0"), ("spent", "REAL DEFAULT 0"),
                      ("ref_earned", "REAL DEFAULT 0"), ("referred_by", "INTEGER"),
                      ("created_at", "TEXT"), ("ref_code", "TEXT")] + _GROWTH_USER_COLUMNS,
            "products": [("description", "TEXT"), ("delivery", "TEXT"), ("warranty", "TEXT"),
                         ("category", "TEXT"), ("old_price", "REAL"), ("kind", "TEXT DEFAULT 'auto'"),
                         ("prompt", "TEXT"), ("cost", "REAL")],
            "orders": [("paid_with", "TEXT DEFAULT 'crypto'"), ("contact", "TEXT"), ("admin_note", "TEXT"), ("group_id", "TEXT")] + _GROWTH_ORDER_COLUMNS,
            "outbox": [("ticket_id", "INTEGER"), ("ticket_rate", "INTEGER")],
            "tickets": [("rating", "INTEGER"), ("closed_at", "TEXT"), ("closed_by", "TEXT")],
            "deposits": [("inr_amount", "REAL"), ("rate", "REAL"), ("upi_id", "TEXT"), ("utr", "TEXT"),
                         ("utr_at", "TEXT"), ("reviewed_by", "TEXT")],
        }
        for table, columns in add.items():
            have = cols(table)
            for name, ddl in columns:
                if name not in have:
                    c.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}")
        if "announced" not in cols("products"):
            c.execute("ALTER TABLE products ADD COLUMN announced INTEGER DEFAULT 0")
            c.execute("UPDATE products SET announced=1")      # old products are not "new"
        c.execute("CREATE TABLE IF NOT EXISTS order_items(id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL, "
                  "idx INTEGER, item TEXT NOT NULL, created_at TEXT)")
        c.execute("CREATE INDEX IF NOT EXISTS ix_order_items_order ON order_items(order_id)")
        c.execute("CREATE INDEX IF NOT EXISTS ix_orders_group ON orders(group_id)")
        # speed: the product list counts unsold stock per product - without this index every menu open scanned the whole stock table
        for _ix in ("CREATE INDEX IF NOT EXISTS ix_stock_product_sold ON stock(product_id, sold)",
                    "CREATE INDEX IF NOT EXISTS ix_orders_user ON orders(user_id)",
                    "CREATE INDEX IF NOT EXISTS ix_deposits_user ON deposits(user_id, status)"):
            try:
                c.execute(_ix)
            except Exception:
                pass
        c.execute("UPDATE users SET created_at=? WHERE created_at IS NULL", (self._now(),))
        try:
            import profit
            profit.ensure_profit_tracking(c)
        except Exception:
            import logging; logging.getLogger(__name__).exception("profit tracking setup failed")

    @staticmethod
    def _now():
        return datetime.now(timezone.utc).isoformat()

    def ensure_user(self, user_id, username=None):
        """Create the user row if missing. Returns True when the user is new."""
        c=self.conn()
        cur=c.execute("INSERT OR IGNORE INTO users(user_id,username,language,created_at) VALUES(?,?,NULL,?)",
                      (user_id,username,self._now()))
        created = cur.rowcount == 1
        if username:
            c.execute("UPDATE users SET username=? WHERE user_id=?", (username,user_id))
        c.commit(); c.close()
        return created

    def set_user_language(self, user_id, language, username=None):
        self.ensure_user(user_id, username)
        c=self.conn()
        c.execute("UPDATE users SET language=? WHERE user_id=?", (language,user_id))
        c.commit(); c.close()

    def touch_username(self, user_id, username):
        self.ensure_user(user_id, username)

    def get_user_language(self, user_id):
        c=self.conn(); r=c.execute("SELECT language FROM users WHERE user_id=?",(user_id,)).fetchone(); c.close()
        return r["language"] if r else None

    def is_admin(self, uid):
        c=self.conn(); r=c.execute("SELECT 1 FROM admins WHERE user_id=?",(uid,)).fetchone(); c.close(); return bool(r)

    def add_admin(self, uid, added_by):
        c=self.conn(); c.execute("INSERT OR REPLACE INTO admins VALUES(?,?,?)",(uid,added_by,datetime.now(timezone.utc).isoformat())); c.commit(); c.close()

    def remove_admin(self, uid):
        c=self.conn(); c.execute("DELETE FROM admins WHERE user_id=?",(uid,)); c.commit(); c.close()

    def add_product_link(self, name, price, link, added_by):
        c=self.conn()
        r=c.execute("SELECT id FROM products WHERE name=? AND active=1",(name,)).fetchone()
        if r: pid=r["id"]
        else:
            pid=c.execute("INSERT INTO products(name,price) VALUES(?,?)",(name,price)).lastrowid
        before=c.execute("SELECT COUNT(*) n FROM stock WHERE product_id=? AND sold=0",(pid,)).fetchone()["n"]
        c.execute("INSERT INTO stock(product_id,link,added_by,added_at) VALUES(?,?,?,?)",(pid,link,added_by,datetime.now(timezone.utc).isoformat()))
        c.commit(); c.close()
        try:
            self.alert_new_stock(pid, 1, before)
        except Exception:
            pass

    def list_products(self):
        c=self.conn()
        rows=c.execute(f"""SELECT p.id,p.name,p.price,p.description,p.delivery,p.warranty,p.category,p.old_price,p.kind,p.prompt,p.cost,
        (SELECT COUNT(*) FROM stock s WHERE s.product_id=p.id AND s.sold=0) stock
        FROM products p WHERE p.active=1 ORDER BY p.id""").fetchall()
        c.close(); return rows

    # ---- stock management for the admin site
    def stock_items(self, pid, limit=500):
        """Unsold stock lines of a product (oldest first)."""
        c=self.conn()
        rows=c.execute("SELECT id,link FROM stock WHERE product_id=? AND sold=0 ORDER BY id LIMIT ?",(pid,limit)).fetchall()
        c.close(); return rows

    def add_stock_lines(self, pid, lines, added_by=0):
        now=datetime.now(timezone.utc).isoformat()
        norm=lambda t: re.sub(r"\s+", " ", t or "").strip().casefold()
        c=self.conn()
        try:
            before=c.execute("SELECT COUNT(*) n FROM stock WHERE product_id=? AND sold=0",(pid,)).fetchone()["n"]
        except Exception:
            before=0
        # account/profile lines (they contain an e-mail) are never added twice: not if the same line is already in
        # stock (sold or not), and not twice in the same paste -> one profile can never be sold to two customers
        have={norm(r["link"]) for r in c.execute("SELECT link FROM stock WHERE link LIKE '%@%'")}
        added=0; self.last_stock_skipped=0
        for line in lines:
            k=norm(line)
            if "@" in k:
                if k in have:
                    self.last_stock_skipped+=1; continue
                have.add(k)
            c.execute("INSERT INTO stock(product_id,link,added_by,added_at) VALUES(?,?,?,?)",(pid,line,added_by,now))
            added+=1
        c.commit(); c.close()
        if added:
            try:
                self.alert_new_stock(pid, added, before)
            except Exception:
                pass                       # alert problems never block adding stock
        return added

    def delete_stock_item(self, pid, sid):
        """Remove one UNSOLD stock line. Sold lines are never touched."""
        c=self.conn()
        cur=c.execute("DELETE FROM stock WHERE id=? AND product_id=? AND sold=0",(sid,pid))
        c.commit(); c.close(); return cur.rowcount

    def edit_stock_item(self, pid, sid, link):
        """Edit one UNSOLD stock line. Sold lines are never changed."""
        c=self.conn()
        cur=c.execute("UPDATE stock SET link=? WHERE id=? AND product_id=? AND sold=0",(link,sid,pid))
        c.commit(); c.close(); return cur.rowcount

    def clear_stock(self, pid):
        """Remove all UNSOLD stock lines of a product."""
        c=self.conn()
        cur=c.execute("DELETE FROM stock WHERE product_id=? AND sold=0",(pid,))
        c.commit(); c.close(); return cur.rowcount

    def get_product(self,pid):
        c=self.conn(); r=c.execute("""SELECT p.id,p.name,p.price,p.description,p.delivery,p.warranty,p.category,p.old_price,p.kind,p.prompt,
        (SELECT COUNT(*) FROM stock s WHERE s.product_id=p.id AND s.sold=0) stock
        FROM products p WHERE p.id=? AND p.active=1""",(pid,)).fetchone(); c.close(); return r

    def get_product_any(self, pid):
        """Like get_product but also finds deleted (hidden) products - for old orders."""
        c=self.conn(); r=c.execute("SELECT id,name,kind FROM products WHERE id=?",(pid,)).fetchone(); c.close(); return r

    def delete_product(self, pid):
        """Hide a product from the shop (history stays). Refused while made-to-order orders for it are still waiting."""
        c=self.conn()
        waiting=c.execute("SELECT COUNT(*) n FROM orders WHERE product_id=? AND status='processing'",(pid,)).fetchone()["n"]
        if waiting:
            c.close(); return "waiting"
        cur=c.execute("UPDATE products SET active=0 WHERE id=? AND active=1",(pid,))
        c.commit(); c.close()
        return "ok" if cur.rowcount == 1 else "missing"

    def get_effective_price(self, uid, pid, default, qty=1, checkout=False):
        """Unit price for this customer: custom user price, else flash deal / bulk price / VIP discount
        (and the saved promo code when checkout=True). See growth.GrowthMixin.price_info."""
        return self.final_price(uid, pid, default, qty, checkout)

    def set_product_price(self,pid,price):
        c=self.conn()
        r=c.execute("SELECT price FROM products WHERE id=?",(pid,)).fetchone()
        try: old=float(r["price"]) if r and r["price"] is not None else None
        except (TypeError, ValueError): old=None
        c.execute("UPDATE products SET price=? WHERE id=?",(price,pid)); c.commit(); c.close()
        if old is not None:                # same Price Drop alert as when the price is edited on the product page
            try:
                self.alert_price_drop(pid, old, float(price))
            except Exception:
                pass

    def set_user_price(self,username,pid,price):
        c=self.conn(); c.execute("INSERT OR REPLACE INTO user_prices VALUES(?,?,?)",(username,pid,price)); c.commit(); c.close()

    def create_order(self,uid,pid,qty,unit,amount,expires):
        import secrets
        oid="ORD-"+secrets.token_hex(5).upper()
        c=self.conn(); c.execute("INSERT INTO orders(id,user_id,product_id,quantity,unit_price,amount,status,binance_order_id,checkout_url,expires_at,created_at,paid_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (oid,uid,pid,qty,unit,amount,"pending",None,None,expires.isoformat(),datetime.now(timezone.utc).isoformat(),None))
        c.commit(); c.close(); return oid

    def attach_binance_order(self,oid,bid,url):
        c=self.conn(); c.execute("UPDATE orders SET binance_order_id=?,checkout_url=? WHERE id=?",(bid,url,oid)); c.commit(); c.close()

    def get_order(self,oid):
        c=self.conn(); r=c.execute("SELECT * FROM orders WHERE id=?",(oid,)).fetchone(); c.close(); return r

    def mark_order_failed(self,oid,reason):
        c=self.conn(); c.execute("UPDATE orders SET status='failed',failure_reason=? WHERE id=? AND status='pending'",(reason,oid)); c.commit(); c.close()

    def _otp_grant(self, c, uid, oid, lines):
        """Delivered stock lines that contain a mail registered in Netflix OTP -> this buyer may get
        OTP_PER_PROFILE (default 1) login code(s) for that profile. Same connection/transaction as the sale."""
        try:
            per = max(1, int(os.getenv("OTP_PER_PROFILE", "1")))
            c.execute("CREATE TABLE IF NOT EXISTS otp_grants(id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL,"
                      " mail_id INTEGER NOT NULL, order_id TEXT, line TEXT, otp_limit INTEGER NOT NULL DEFAULT 1,"
                      " used INTEGER NOT NULL DEFAULT 0, created_at TEXT DEFAULT CURRENT_TIMESTAMP)")
            import netflix_otp
            netflix_otp.ensure_login_col(c)
            for ln in lines:
                m = re.search(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", ln or "")
                if not m:
                    continue
                addr = m.group(0).lower()
                r = c.execute("SELECT id FROM otp_mails WHERE lower(email)=? OR lower(login_email)=? "
                              "ORDER BY lower(COALESCE(NULLIF(login_email,''),email))=? DESC, id LIMIT 1", (addr, addr, addr)).fetchone()
                if r:
                    c.execute("INSERT INTO otp_grants(user_id,mail_id,order_id,line,otp_limit) VALUES(?,?,?,?,?)",
                              (uid, r["id"], oid, (ln or "")[:300], per))
        except Exception:
            pass        # never block a sale because of the OTP helper

    def _nf_record(self, c, uid, oid, pid, lines):
        """Netflix profile sold -> one row in the Netflix customers list (same transaction as the sale)."""
        try:
            pr = c.execute("SELECT name FROM products WHERE id=?", (pid,)).fetchone()
            if not pr or "netflix" not in (pr["name"] or "").casefold():
                return
            c.execute(NF_DDL)
            days = nf_days(pr["name"])
            today = datetime.now(timezone.utc).date()
            for ln in lines:
                m = re.search(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}", ln or "")
                parts = [x.strip() for x in re.split(r"[|\n]", ln or "") if x.strip()]
                c.execute("INSERT INTO nf_subs(user_id,mail,profile,start_date,expires_at,order_id,source) VALUES(?,?,?,?,?,?,'bot')",
                          (uid, m.group(0).lower() if m else "", parts[1][:60] if len(parts) > 1 else "",
                           today.isoformat(), (today + timedelta(days=days)).isoformat(), oid))
        except Exception:
            pass        # never block a sale because of the Netflix list

    def _record_items(self, c, oid, items):
        """Keep what was delivered, so My Orders can show / re-send it later."""
        now = self._now()
        for i, it in enumerate(items, 1):
            c.execute("INSERT INTO order_items(order_id,idx,item,created_at) VALUES(?,?,?,?)", (oid, i, it, now))

    def items_of(self, order_ids):
        """{order_id: [delivered items]} for the given order ids."""
        ids = list(order_ids)
        if not ids:
            return {}
        c = self.conn()
        q = ",".join("?" * len(ids))
        rows = c.execute(f"SELECT order_id,item FROM order_items WHERE order_id IN ({q}) ORDER BY id", ids).fetchall()
        c.close()
        out = {}
        for r in rows:
            out.setdefault(r["order_id"], []).append(r["item"])
        return out

    def buy_manual_bulk(self, uid, pid, unit, contacts):
        """Made-to-order purchase with several emails: ONE payment, one separate order per email
        (ORD-X-1, ORD-X-2 ...). Same email may repeat. Returns (group_id, [order ids]) or 'balance'."""
        n = len(contacts)
        amount = round(unit * n, 2)
        c = self.conn()
        c.execute("BEGIN IMMEDIATE")
        u = c.execute("SELECT COALESCE(balance,0) b FROM users WHERE user_id=?", (uid,)).fetchone()
        if not u or u["b"] + 1e-9 < amount:
            c.rollback(); c.close(); return "balance"
        gid = "ORD-" + secrets.token_hex(5).upper()
        now = self._now()
        ids = []
        for i, contact in enumerate(contacts, 1):
            oid = gid if n == 1 else f"{gid}-{i}"
            ids.append(oid)
            c.execute("INSERT INTO orders(id,user_id,product_id,quantity,unit_price,amount,status,expires_at,created_at,paid_with,contact,group_id) "
                      "VALUES(?,?,?,?,?,?,'processing',?,?,'balance',?,?)", (oid, uid, pid, 1, unit, unit, now, now, contact, gid))
        c.execute("UPDATE users SET balance=ROUND(COALESCE(balance,0)-?,2) WHERE user_id=?", (amount, uid))
        c.commit(); c.close()
        return gid, ids

    def user_order_groups(self, uid, limit=8, offset=0):
        """My Orders list: one row per purchase (a bulk purchase is ONE row). -> (rows, total)."""
        c = self.conn()
        where = "o.user_id=? AND (o.status!='failed' OR o.failure_reason='timeout')"
        total = c.execute(f"SELECT COUNT(DISTINCT COALESCE(o.group_id,o.id)) FROM orders o WHERE {where}", (uid,)).fetchone()[0]
        rows = c.execute(f"""SELECT COALESCE(o.group_id,o.id) AS gid, MIN(o.created_at) AS created_at, MIN(o.product_id) AS product_id,
            MAX(p.name) AS name, SUM(o.quantity) AS qty, SUM(o.amount) AS amount, COUNT(*) AS n,
            SUM(CASE WHEN o.status='paid' THEN 1 ELSE 0 END) AS done,
            SUM(CASE WHEN o.status IN ('processing','pending') THEN 1 ELSE 0 END) AS pend,
            SUM(CASE WHEN o.status IN ('refunded','failed') THEN 1 ELSE 0 END) AS bad
            FROM orders o LEFT JOIN products p ON p.id=o.product_id WHERE {where}
            GROUP BY gid ORDER BY MIN(o.created_at) DESC LIMIT ? OFFSET ?""", (uid, limit, offset)).fetchall()
        c.close()
        return rows, total

    def group_orders(self, uid, gid):
        """Every order row of one purchase (only if it belongs to this user)."""
        c = self.conn()
        rows = c.execute("""SELECT o.*, p.name AS pname FROM orders o LEFT JOIN products p ON p.id=o.product_id
            WHERE o.user_id=? AND COALESCE(o.group_id,o.id)=? ORDER BY o.rowid""", (uid, gid)).fetchall()
        c.close()
        return rows

    def fulfill_order(self,oid):
        c=self.conn()
        c.execute("BEGIN IMMEDIATE")
        o=c.execute("SELECT * FROM orders WHERE id=? AND status='pending'",(oid,)).fetchone()
        if not o:
            c.rollback(); c.close(); return None
        links=c.execute("SELECT id,link FROM stock WHERE product_id=? AND sold=0 ORDER BY id LIMIT ?",(o["product_id"],o["quantity"])).fetchall()
        if len(links) != o["quantity"]:
            c.rollback(); c.close(); return None
        import cdk_portal; links = cdk_portal.expand_rows(c, links, f"bot order {oid} uid {o['user_id']}")   # CDK:<days> stock -> fresh key
        for x in links:
            c.execute("UPDATE stock SET sold=1 WHERE id=?",(x["id"],))
        c.execute("UPDATE orders SET status='paid',paid_at=?,paid_with='crypto' WHERE id=?",(datetime.now(timezone.utc).isoformat(),oid))
        self._record_items(c, oid, [x["link"] for x in links])
        self._otp_grant(c, o["user_id"], oid, [x["link"] for x in links])
        self._nf_record(c, o["user_id"], oid, o["product_id"], [x["link"] for x in links])
        self._credit_spend(c, o["user_id"], o["amount"])
        c.commit(); c.close()
        return [x["link"] for x in links]

    def expire_orders(self, now):
        c=self.conn()
        rows=c.execute("SELECT o.*,u.language FROM orders o LEFT JOIN users u ON u.user_id=o.user_id WHERE o.status='pending' AND o.expires_at<=?",(now.isoformat(),)).fetchall()
        c.execute("UPDATE orders SET status='failed',failure_reason='timeout' WHERE status='pending' AND expires_at<=?",(now.isoformat(),))
        c.commit(); c.close(); return rows

    def payment_stats(self):
        import testmode
        c=self.conn()
        ex=testmode.not_in("user_id", c)       # test user IDs (web admin / TEST_USER_IDS) stay out of paid / revenue
        r=c.execute(f"""SELECT COUNT(*) total,
        SUM(status='paid'{ex}) paid,SUM(status='pending') pending,SUM(status='failed') failed,
        COALESCE(SUM(CASE WHEN status='paid'{ex} THEN amount ELSE 0 END),0) revenue FROM orders""").fetchone()
        c.close()
        return {k: (r[k] or 0) for k in r.keys()}

    def user_orders(self, uid, limit=8):
        c=self.conn()
        rows=c.execute("""SELECT o.id,o.product_id,o.quantity,o.amount,o.status,p.name FROM orders o
        LEFT JOIN products p ON p.id=o.product_id WHERE o.user_id=? AND (o.status!='failed' OR o.failure_reason='timeout')
        ORDER BY o.created_at DESC LIMIT ?""",(uid,limit)).fetchall()
        c.close(); return rows

    # ------------------------------------------------------------ wallet
    def _credit_spend(self, c, uid, amount):
        """Add to the user's lifetime spend and pay the referral commission (same transaction)."""
        c.execute("UPDATE users SET spent=ROUND(COALESCE(spent,0)+?,2) WHERE user_id=?", (amount, uid))
        r = c.execute("SELECT referred_by FROM users WHERE user_id=?", (uid,)).fetchone()
        pct = self._setting(c, "referral_percent", DEFAULT_REFERRAL_PERCENT)
        if r and r["referred_by"] and pct > 0:
            bonus = round(amount * pct / 100, 2)
            if bonus > 0:
                c.execute("UPDATE users SET balance=ROUND(COALESCE(balance,0)+?,2), ref_earned=ROUND(COALESCE(ref_earned,0)+?,2) "
                          "WHERE user_id=?", (bonus, bonus, r["referred_by"]))
        self._apply_cashback(c, uid, amount)

    def get_account(self, uid):
        c=self.conn(); r=c.execute("SELECT * FROM users WHERE user_id=?", (uid,)).fetchone(); c.close()
        return r

    def set_referrer(self, uid, referrer_id):
        """Only for brand-new users; never self-referral; referrer must exist."""
        if uid == referrer_id:
            return False
        c=self.conn()
        ok = c.execute("SELECT 1 FROM users WHERE user_id=?", (referrer_id,)).fetchone()
        changed = False
        if ok:
            changed = c.execute("UPDATE users SET referred_by=? WHERE user_id=? AND referred_by IS NULL",
                                (referrer_id, uid)).rowcount == 1
            c.commit()
        c.close()
        return changed

    def referral_count(self, uid):
        c=self.conn(); n=c.execute("SELECT COUNT(*) n FROM users WHERE referred_by=?", (uid,)).fetchone()["n"]; c.close()
        return n

    def add_balance(self, uid, amount):
        self.ensure_user(uid)
        c=self.conn()
        c.execute("UPDATE users SET balance=ROUND(COALESCE(balance,0)+?,2) WHERE user_id=?", (amount, uid))
        c.commit(); c.close()

    def buy_with_balance(self, uid, pid, qty, unit):
        """Pay an order from the wallet. Returns (order_id, items) or an error string:
        'balance' (not enough funds) / 'stock' (not enough stock)."""
        amount = round(unit * qty, 2)
        c=self.conn()
        c.execute("BEGIN IMMEDIATE")
        u=c.execute("SELECT COALESCE(balance,0) b FROM users WHERE user_id=?", (uid,)).fetchone()
        if not u or u["b"] + 1e-9 < amount:
            c.rollback(); c.close(); return "balance"
        links=c.execute("SELECT id,link FROM stock WHERE product_id=? AND sold=0 ORDER BY id LIMIT ?",(pid,qty)).fetchall()
        if len(links) != qty:
            c.rollback(); c.close(); return "stock"
        oid="ORD-"+secrets.token_hex(5).upper()
        import cdk_portal; links = cdk_portal.expand_rows(c, links, f"bot order {oid} uid {uid}")   # CDK:<days> stock -> fresh key
        for x in links:
            c.execute("UPDATE stock SET sold=1 WHERE id=?", (x["id"],))
        now=self._now()
        c.execute("INSERT INTO orders(id,user_id,product_id,quantity,unit_price,amount,status,expires_at,created_at,paid_at,paid_with) "
                  "VALUES(?,?,?,?,?,?,'paid',?,?,?,'balance')", (oid,uid,pid,qty,unit,amount,now,now,now))
        c.execute("UPDATE users SET balance=ROUND(COALESCE(balance,0)-?,2) WHERE user_id=?", (amount, uid))
        self._record_items(c, oid, [x["link"] for x in links])
        self._otp_grant(c, uid, oid, [x["link"] for x in links])
        self._nf_record(c, uid, oid, pid, [x["link"] for x in links])
        self._credit_spend(c, uid, amount)
        c.commit(); c.close()
        return oid, [x["link"] for x in links]

    def create_deposit(self, uid, amount, method, expires):
        did="DEP-"+secrets.token_hex(5).upper()
        c=self.conn()
        c.execute("INSERT INTO deposits(id,user_id,amount,method,status,expires_at,created_at) VALUES(?,?,?,?,'pending',?,?)",
                  (did,uid,amount,method,expires.isoformat(),self._now()))
        c.commit(); c.close(); return did

    def get_deposit(self, did):
        c=self.conn(); r=c.execute("SELECT * FROM deposits WHERE id=?", (did,)).fetchone(); c.close(); return r

    def pending_deposits(self):
        c=self.conn(); rows=c.execute("SELECT * FROM deposits WHERE status='pending'").fetchall(); c.close(); return rows

    def fail_deposit(self, did):
        c=self.conn()
        c.execute("UPDATE deposits SET status='failed' WHERE id=? AND status IN ('pending','upi_open')", (did,))
        c.commit(); c.close()

    def credit_deposit(self, did):
        """Mark a verified deposit paid and credit the wallet once. Returns the amount or None."""
        c=self.conn()
        c.execute("BEGIN IMMEDIATE")
        d=c.execute("SELECT * FROM deposits WHERE id=? AND status='pending'", (did,)).fetchone()
        if not d:
            c.rollback(); c.close(); return None
        c.execute("UPDATE deposits SET status='paid',paid_at=? WHERE id=?", (self._now(), did))
        c.execute("UPDATE users SET balance=ROUND(COALESCE(balance,0)+?,2) WHERE user_id=?", (d["amount"], d["user_id"]))
        # Direct product checkout is a pass-through payment, not a wallet top-up;
        # do not apply wallet deposit bonuses to these temporary credits.
        has_checkout_intent = c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='checkout_payment_intents'").fetchone()
        is_product_checkout = bool(has_checkout_intent and c.execute("SELECT 1 FROM checkout_payment_intents WHERE deposit_id=?", (did,)).fetchone())
        if not is_product_checkout:
            self._apply_deposit_bonus(c, d["user_id"], d["amount"])
        c.commit(); c.close()
        return d["amount"]

    def expire_deposits(self, now):
        c=self.conn()
        rows=c.execute("SELECT * FROM deposits WHERE status='pending' AND expires_at<=?", (now.isoformat(),)).fetchall()
        c.execute("UPDATE deposits SET status='failed' WHERE status='pending' AND expires_at<=?", (now.isoformat(),))
        c.commit(); c.close(); return rows

    def user_transactions(self, uid, limit=10):
        c=self.conn()
        rows=c.execute("""
        SELECT 'deposit' kind, amount, paid_at ts, id FROM deposits WHERE user_id=? AND status='paid'
        UNION ALL
        SELECT CASE status WHEN 'refunded' THEN 'refund' ELSE 'purchase' END kind, amount,
               COALESCE(paid_at, created_at) ts, id
        FROM orders WHERE user_id=? AND status IN ('paid','processing','refunded')
        ORDER BY ts DESC LIMIT ?""", (uid,uid,limit)).fetchall()
        c.close(); return rows

    # ------------------------------------------------------------ INR rate + UPI (manual, admin approves by UTR)
    def inr_rate(self):
        rate = self.get_setting("inr_rate", DEFAULT_INR_RATE)
        return rate if rate > 0 else DEFAULT_INR_RATE

    def set_inr_rate(self, rate):
        self.set_setting("inr_rate", float(rate))

    def upi_list(self, only_active=False):
        c=self.conn()
        sql="SELECT id,label,upi_id,qr_mime,active,created_at, (qr IS NOT NULL) AS has_qr FROM upi_accounts"
        if only_active: sql+=" WHERE active=1"
        rows=c.execute(sql+" ORDER BY id").fetchall(); c.close(); return rows

    def upi_active_count(self):
        c=self.conn(); n=c.execute("SELECT COUNT(*) n FROM upi_accounts WHERE active=1").fetchone()["n"]; c.close(); return n

    def upi_get(self, aid):
        c=self.conn(); r=c.execute("SELECT * FROM upi_accounts WHERE id=?", (aid,)).fetchone(); c.close(); return r

    def upi_add(self, label, upi_id, qr=None, qr_mime=None):
        c=self.conn()
        c.execute("INSERT INTO upi_accounts(label,upi_id,qr,qr_mime,active,created_at) VALUES(?,?,?,?,1,?)",
                  (label, upi_id, qr, qr_mime, self._now()))
        c.commit(); c.close()

    def upi_set_qr(self, aid, qr, qr_mime):
        c=self.conn(); c.execute("UPDATE upi_accounts SET qr=?, qr_mime=? WHERE id=?", (qr, qr_mime, aid)); c.commit(); c.close()

    def upi_toggle(self, aid):
        c=self.conn(); c.execute("UPDATE upi_accounts SET active=1-COALESCE(active,0) WHERE id=?", (aid,)); c.commit(); c.close()

    def upi_delete(self, aid):
        c=self.conn(); c.execute("DELETE FROM upi_accounts WHERE id=?", (aid,)); c.commit(); c.close()

    def upi_pick(self):
        """Next active UPI account, taking turns (round robin). None if there is none."""
        rows=self.upi_list(only_active=True)
        if not rows: return None
        last=self.get_setting("upi_last_id", 0)
        nxt=next((r for r in rows if r["id"] > last), rows[0])
        self.set_setting("upi_last_id", nxt["id"])
        return self.upi_get(nxt["id"])

    def create_upi_deposit(self, uid, amount, inr_amount, rate, upi_id, expires):
        """A top-up request paid by UPI. Status 'upi_open' (waiting for UTR) is ignored by the crypto poller."""
        self.ensure_user(uid)
        did="UPI-"+secrets.token_hex(5).upper()
        c=self.conn()
        c.execute("INSERT INTO deposits(id,user_id,amount,method,status,expires_at,created_at,inr_amount,rate,upi_id) "
                  "VALUES(?,?,?,?,'upi_open',?,?,?,?,?)",
                  (did,uid,amount,"upi",expires.isoformat(),self._now(),inr_amount,rate,upi_id))
        c.commit(); c.close(); return did

    def submit_utr(self, did, uid, utr):
        """Returns 'ok', 'dup' (UTR already used) or 'closed' (request not open any more)."""
        c=self.conn()
        c.execute("BEGIN IMMEDIATE")
        d=c.execute("SELECT * FROM deposits WHERE id=? AND user_id=? AND method='upi'", (did,uid)).fetchone()
        if not d or d["status"]!="upi_open":
            c.rollback(); c.close(); return "closed"
        if c.execute("SELECT 1 FROM deposits WHERE utr=?", (utr,)).fetchone():
            c.rollback(); c.close(); return "dup"
        c.execute("UPDATE deposits SET status='upi_review', utr=?, utr_at=? WHERE id=?", (utr, self._now(), did))
        c.commit(); c.close(); return "ok"

    def approve_upi(self, did, by):
        """Credit the wallet once. Returns the deposit row, or None if it was already handled."""
        c=self.conn()
        c.execute("BEGIN IMMEDIATE")
        d=c.execute("SELECT * FROM deposits WHERE id=? AND method='upi' AND status IN ('upi_review','upi_open','rejected','failed')", (did,)).fetchone()
        if not d:
            c.rollback(); c.close(); return None
        c.execute("UPDATE deposits SET status='paid', paid_at=?, reviewed_by=? WHERE id=?", (self._now(), str(by), did))
        c.execute("UPDATE users SET balance=ROUND(COALESCE(balance,0)+?,2) WHERE user_id=?", (d["amount"], d["user_id"]))
        self._apply_deposit_bonus(c, d["user_id"], d["amount"])
        c.commit(); c.close(); return d

    def reject_upi(self, did, by):
        c=self.conn()
        c.execute("BEGIN IMMEDIATE")
        d=c.execute("SELECT * FROM deposits WHERE id=? AND method='upi' AND status IN ('upi_review','upi_open')", (did,)).fetchone()
        if not d:
            c.rollback(); c.close(); return None
        c.execute("UPDATE deposits SET status='rejected', reviewed_by=? WHERE id=?", (str(by), did))
        c.commit(); c.close(); return d

    def expire_upi_open(self, now):
        """Requests where nobody sent a UTR in time (those with a UTR keep waiting for the admin)."""
        c=self.conn()
        rows=c.execute("SELECT * FROM deposits WHERE method='upi' AND status='upi_open' AND expires_at<=?", (now.isoformat(),)).fetchall()
        c.execute("UPDATE deposits SET status='failed' WHERE method='upi' AND status='upi_open' AND expires_at<=?", (now.isoformat(),))
        c.commit(); c.close(); return rows

    def upi_payments(self, q="", status=None, limit=100):
        """UPI top-ups for the admin site. q matches UTR, request id, user id or @username."""
        c=self.conn()
        sql=("SELECT d.*, u.username FROM deposits d LEFT JOIN users u ON u.user_id=d.user_id "
             "WHERE d.method='upi'")
        args=[]
        q=(q or "").strip().lstrip("@")
        if q:
            sql+=" AND (d.utr LIKE ? OR d.id LIKE ? OR CAST(d.user_id AS TEXT)=? OR u.username LIKE ?)"
            args+=["%"+q+"%", "%"+q+"%", q, "%"+q+"%"]
        if status:
            sql+=" AND d.status=?"; args.append(status)
        rows=c.execute(sql+" ORDER BY d.created_at DESC LIMIT ?", args+[limit]).fetchall(); c.close(); return rows

    def upi_review_count(self):
        c=self.conn(); n=c.execute("SELECT COUNT(*) n FROM deposits WHERE method='upi' AND status='upi_review'").fetchone()["n"]; c.close(); return n

    # ------------------------------------------------------------ settings
    def _setting(self, c, key, default):
        r=c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        if not r or r["value"] is None:
            return default
        try:
            return type(default)(r["value"])
        except (TypeError, ValueError):
            return default

    def get_setting(self, key, default):
        c=self.conn(); v=self._setting(c, key, default); c.close(); return v

    def set_setting(self, key, value):
        c=self.conn()
        c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                  (key, str(value)))
        c.commit(); c.close()

    def del_settings(self, keys):
        c=self.conn()
        for k in keys:
            c.execute("DELETE FROM settings WHERE key=?", (k,))
        c.commit(); c.close()

    # ---- users page
    def users_list(self, q="", sort="new", limit=50):
        order={"new":"u.created_at DESC","spent":"COALESCE(u.spent,0) DESC","balance":"COALESCE(u.balance,0) DESC"}.get(sort,"u.created_at DESC")
        q=(q or "").strip().lstrip("@")
        sql=("SELECT u.*, (SELECT COUNT(*) FROM orders o WHERE o.user_id=u.user_id AND o.status='paid') n_orders FROM users u")
        args=[]
        if q.isdigit():
            sql+=" WHERE u.user_id=?"; args.append(int(q))
        elif q:
            sql+=" WHERE u.username LIKE ?"; args.append("%"+q+"%")
        c=self.conn()
        rows=c.execute(sql+" ORDER BY "+order+" LIMIT ?", args+[limit]).fetchall()
        c.close(); return rows

    def user_totals(self):
        c=self.conn()
        r=c.execute("SELECT COUNT(*) n, COALESCE(SUM(balance),0) bal, COALESCE(SUM(spent),0) spent FROM users").fetchone()
        c.close(); return r

    def referral_percent(self):
        return self.get_setting("referral_percent", DEFAULT_REFERRAL_PERCENT)

    # ------------------------------------------------------------ referral codes
    def get_ref_code(self, uid):
        self.ensure_user(uid)
        c=self.conn()
        r=c.execute("SELECT ref_code FROM users WHERE user_id=?", (uid,)).fetchone()
        code=r["ref_code"] if r else None
        while not code:
            cand="".join(secrets.choice("ABCDEFGHJKLMNPQRSTUVWXYZ23456789") for _ in range(8))
            if not c.execute("SELECT 1 FROM users WHERE ref_code=?", (cand,)).fetchone():
                c.execute("UPDATE users SET ref_code=? WHERE user_id=?", (cand, uid)); c.commit(); code=cand
        c.close(); return code

    def user_by_ref_code(self, code):
        c=self.conn(); r=c.execute("SELECT user_id FROM users WHERE ref_code=?", (code.upper(),)).fetchone(); c.close()
        return r["user_id"] if r else None

    # ------------------------------------------------------------ products (admin)
    PRODUCT_FIELDS = ("name", "price", "old_price", "category", "description", "delivery", "warranty", "kind", "prompt", "cost")

    def add_product(self, name, price, kind="auto"):
        c=self.conn()
        r=c.execute("SELECT id FROM products WHERE name=? AND active=1", (name,)).fetchone()
        if r:
            c.close(); return r["id"]
        pid=c.execute("INSERT INTO products(name,price,kind) VALUES(?,?,?)", (name, price, kind)).lastrowid
        c.commit(); c.close(); return pid

    def update_product(self, pid, **fields):
        fields={k:v for k,v in fields.items() if k in self.PRODUCT_FIELDS}
        if not fields:
            return False
        old_price=None
        if "price" in fields:
            try:
                c0=self.conn()
                r0=c0.execute("SELECT price FROM products WHERE id=?", (pid,)).fetchone()
                c0.close()
                old_price=float(r0["price"]) if r0 and r0["price"] is not None else None
            except Exception:
                old_price=None
        sets=", ".join(f"{k}=?" for k in fields)
        c=self.conn()
        cur=c.execute(f"UPDATE products SET {sets} WHERE id=?", (*fields.values(), pid))
        c.commit(); c.close()
        ok = cur.rowcount == 1
        if ok and old_price is not None:
            try:
                self.alert_price_drop(pid, old_price, float(fields["price"]))
            except Exception:
                pass                       # an alert problem must never break a price edit
        return ok

    # ------------------------------------------------------------ price-drop / new-stock alerts (sent to all users)
    def _alert_cooldown_ok(self, key, hours):
        """True (and remembers the time) when this alert was not sent in the last `hours` hours."""
        import time as _t
        try:
            last=float(self.get_setting(key, "0") or 0)
        except (TypeError, ValueError):
            last=0
        if _t.time()-last < hours*3600:
            return False
        self.set_setting(key, str(_t.time()))
        return True

    def _queue_alert(self, pid, text, btn_label, label):
        """Put one message (with a green Buy button for product pid) in the outbox for every user."""
        ids=self.audience_ids("all")
        if not ids:
            return 0
        now=self._now()
        c=self.conn()
        for col, typ in (("product_id","INTEGER"),("promo_code","TEXT"),("lang","TEXT"),("btn_label","TEXT")):
            try: c.execute(f"ALTER TABLE outbox ADD COLUMN {col} {typ}")
            except Exception: pass
        c.executemany("INSERT INTO outbox(user_id,text,created_at,product_id,btn_label) VALUES(?,?,?,?,?)",
                      [(i,text,now,pid,btn_label) for i in ids])
        c.execute("INSERT INTO broadcasts(text,audience,n,created_at) VALUES(?,?,?,?)", (label,"all",len(ids),now))
        c.commit(); c.close()
        return len(ids)

    @staticmethod
    def _h(t):
        return str(t or "").replace("&","&amp;").replace("<","&lt;").replace(">","&gt;")

    def alert_price_drop(self, pid, old, new):
        if str(self.get_setting("alert_pricedrop", "1")) != "1":
            return 0
        if new >= old - 0.005 or new <= 0:
            return 0
        c=self.conn()
        p=c.execute("SELECT name,active FROM products WHERE id=?", (pid,)).fetchone()
        c.close()
        if not p or not p["active"]:
            return 0
        # "{product}" is replaced by bot.py (premium product emoji + name), same as the Stock Alert
        text=(f"📉 <b>Price Drop!</b>\n\n📦 Product: <b>{{product}}</b>\n"
              f"💰 Was: <s>${old:.2f} USDT</s>\n✅ Now: <b>${new:.2f} USDT</b>\n\n"
              f"⚡ <i>Limited time offer</i> — tap below to buy now.")
        return self._queue_alert(pid, text, self._buy_label(p["name"]), f"Price drop: {p['name']}")

    # "{product}" is replaced by bot.py (product icon + name) when the message is sent
    def _stock_text(self, head, price, lines):
        return (f"{head}\n\n📦 Product: <b>{{product}}</b>\n{lines}"
                f"💵 Price: <b>${float(price or 0):.2f} USDT</b>\n\n🛒 Tap below to buy now.")

    @staticmethod
    def _buy_label(name):
        name = str(name or "").strip()
        if name.lower().startswith("buy "):
            name = name[4:].strip()           # no more "Buy Buy ..."
        return f"Buy {name}"[:60]

    def alert_new_stock(self, pid, added, before):
        if added<=0 or str(self.get_setting("alert_newstock", "1")) != "1":
            return 0
        c=self.conn()
        p=c.execute("SELECT name,price,active,announced FROM products WHERE id=?", (pid,)).fetchone()
        c.close()
        if not p or not p["active"] or not p["announced"]:
            return 0                          # brand-new product: announce_new_products() sends it instead
        text=self._stock_text("🚨 <b>Stock Alert!</b>", p["price"],
                              f"➕ New stock added: <b>+{added}</b>\n📊 Total available: <b>{before+added}</b>\n")
        return self._queue_alert(pid, text, self._buy_label(p["name"]), f"New stock: {p['name']}")

    def announce_new_products(self, limit=3):
        """Alert everyone about products not announced yet (once each). Waits until the product can be bought."""
        c=self.conn()
        new={r["id"] for r in c.execute("SELECT id FROM products WHERE active=1 AND COALESCE(announced,0)=0")}
        c.close()
        if not new:
            return 0
        done=0
        for p in self.list_products():
            manual=(p["kind"] or "auto") == "manual"
            if p["id"] not in new or float(p["price"] or 0)<=0 or not (manual or p["stock"]>0):
                continue
            c=self.conn()
            claimed=c.execute("UPDATE products SET announced=1 WHERE id=? AND COALESCE(announced,0)=0", (p["id"],)).rowcount
            c.commit(); c.close()
            if not claimed or str(self.get_setting("alert_newproduct", "1")) != "1":
                continue
            lines="" if manual else f"📊 Total available: <b>{p['stock']}</b>\n"
            self._queue_alert(p["id"], self._stock_text("🆕 <b>New Product Added!</b>", p["price"], lines),
                              self._buy_label(p["name"]), f"New product: {p['name']}")
            done+=1
            if done>=limit:
                break                         # the rest go out in the next run
        return done

    def set_product_info(self, pid, field, value):
        if field not in ("description", "delivery", "warranty"):
            return False
        return self.update_product(pid, **{field: value})

    def list_categories(self):
        c=self.conn()
        rows=c.execute("SELECT DISTINCT category FROM products WHERE active=1 AND category IS NOT NULL AND TRIM(category)!='' ORDER BY category").fetchall()
        c.close(); return [r["category"] for r in rows]

    def search_products(self, q, limit=10):
        c=self.conn()
        like="%"+q.replace("%","").replace("_","")+"%"
        rows=c.execute(f"""SELECT {self._PCOLS},
        (SELECT COUNT(*) FROM stock s WHERE s.product_id=p.id AND s.sold=0) stock
        FROM products p WHERE p.active=1 AND (p.name LIKE ? OR p.category LIKE ?) ORDER BY p.id LIMIT ?""",
        (like, like, limit)).fetchall()
        c.close(); return rows

    _PCOLS = "p.id,p.name,p.price,p.description,p.delivery,p.warranty,p.category,p.old_price,p.kind,p.prompt"

    # ------------------------------------------------------------ made-to-order (manual) orders
    def buy_manual(self, uid, pid, unit, contact):
        """Hold the money and queue a manual order. Returns the order id, or 'balance'."""
        c=self.conn()
        c.execute("BEGIN IMMEDIATE")
        u=c.execute("SELECT COALESCE(balance,0) b FROM users WHERE user_id=?", (uid,)).fetchone()
        if not u or u["b"] + 1e-9 < unit:
            c.rollback(); c.close(); return "balance"
        oid="ORD-"+secrets.token_hex(5).upper()
        now=self._now()
        c.execute("INSERT INTO orders(id,user_id,product_id,quantity,unit_price,amount,status,expires_at,created_at,paid_with,contact) "
                  "VALUES(?,?,?,?,?,?,'processing',?,?,'balance',?)", (oid,uid,pid,1,unit,unit,now,now,contact))
        c.execute("UPDATE users SET balance=ROUND(COALESCE(balance,0)-?,2) WHERE user_id=?", (unit, uid))
        c.commit(); c.close(); return oid

    def pending_manual(self):
        c=self.conn()
        rows=c.execute("""SELECT o.*, p.name AS product, u.username AS username FROM orders o
        LEFT JOIN products p ON p.id=o.product_id LEFT JOIN users u ON u.user_id=o.user_id
        WHERE o.status='processing' ORDER BY o.created_at""").fetchall()
        c.close(); return rows

    def complete_manual(self, oid, note=None):
        """Mark a processing order done (once). Returns the order row or None."""
        c=self.conn()
        c.execute("BEGIN IMMEDIATE")
        o=c.execute("SELECT * FROM orders WHERE id=? AND status='processing'", (oid,)).fetchone()
        if not o:
            c.rollback(); c.close(); return None
        c.execute("UPDATE orders SET status='paid',paid_at=?,admin_note=? WHERE id=?", (self._now(), note, oid))
        self._credit_spend(c, o["user_id"], o["amount"])
        c.commit(); c.close(); return o

    def reject_manual(self, oid, note=None):
        """Refund a processing order to the wallet (once). Returns the order row or None."""
        c=self.conn()
        c.execute("BEGIN IMMEDIATE")
        o=c.execute("SELECT * FROM orders WHERE id=? AND status='processing'", (oid,)).fetchone()
        if not o:
            c.rollback(); c.close(); return None
        c.execute("UPDATE orders SET status='refunded',paid_at=?,admin_note=? WHERE id=?", (self._now(), note, oid))
        c.execute("UPDATE users SET balance=ROUND(COALESCE(balance,0)+?,2) WHERE user_id=?", (o["amount"], o["user_id"]))
        c.commit(); c.close(); return o

    # ------------------------------------------------------------ outbox (site -> customer, sent once)
    def queue_message(self, uid, text, ticket_id=None, ticket_rate=None):
        c=self.conn()
        c.execute("INSERT INTO outbox(user_id,text,created_at,ticket_id,ticket_rate) VALUES(?,?,?,?,?)",
                  (uid, text, self._now(), ticket_id, ticket_rate))
        c.commit(); c.close()

    def outbox_claim(self, limit=25):
        """Atomically claim waiting messages; each message is handed out exactly once."""
        c=self.conn()
        c.execute("BEGIN IMMEDIATE")
        rows=c.execute("SELECT * FROM outbox WHERE status=0 ORDER BY id LIMIT ?", (limit,)).fetchall()
        for r in rows:
            c.execute("UPDATE outbox SET status=1 WHERE id=?", (r["id"],))
        c.commit(); c.close(); return rows

    def outbox_failed(self, oid, max_tries=3):
        """Sending failed: put it back for another try, or give up after max_tries."""
        c=self.conn()
        c.execute("UPDATE outbox SET tries=tries+1, status=CASE WHEN tries+1>=? THEN 2 ELSE 0 END WHERE id=?",
                  (max_tries, oid))
        c.commit(); c.close()

    # ------------------------------------------------------------ users (admin)
    def find_users(self, q, limit=20):
        c=self.conn()
        q=(q or "").strip().lstrip("@")
        if q.isdigit():
            rows=c.execute("SELECT * FROM users WHERE user_id=?", (int(q),)).fetchall()
        elif q:
            rows=c.execute("SELECT * FROM users WHERE username LIKE ? ORDER BY created_at DESC LIMIT ?", ("%"+q+"%", limit)).fetchall()
        else:
            rows=c.execute("SELECT * FROM users ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        c.close(); return rows

    def admin_topup(self, uid, amount):
        """Add (or, if negative, remove) wallet money by hand; shows up in the user's transactions."""
        self.ensure_user(uid)
        c=self.conn()
        now=self._now()
        c.execute("BEGIN IMMEDIATE")
        c.execute("UPDATE users SET balance=ROUND(COALESCE(balance,0)+?,2) WHERE user_id=?", (amount, uid))
        if amount > 0:
            c.execute("INSERT INTO deposits(id,user_id,amount,method,status,expires_at,created_at,paid_at) VALUES(?,?,?,?,'paid',?,?,?)",
                      ("ADM-"+secrets.token_hex(4).upper(), uid, amount, "admin", now, now, now))
        c.commit(); c.close()

    # ------------------------------------------------------------ support tickets
    def create_ticket(self, uid, kind, text, photo_id=None):
        c=self.conn(); now=self._now()
        tid=c.execute("INSERT INTO tickets(user_id,kind,created_at) VALUES(?,?,?)", (uid, kind, now)).lastrowid
        c.execute("INSERT INTO ticket_msgs(ticket_id,sender,text,photo_id,created_at) VALUES(?,?,?,?,?)",
                  (tid, "user", text, photo_id, now))
        c.commit(); c.close(); return tid

    def add_ticket_msg(self, tid, sender, text):
        c=self.conn()
        c.execute("INSERT INTO ticket_msgs(ticket_id,sender,text,created_at) VALUES(?,?,?,?)", (tid, sender, text, self._now()))
        c.commit(); c.close()

    def link_ticket_msg(self, chat_id, msg_id, tid):
        c=self.conn()
        c.execute("INSERT OR REPLACE INTO ticket_links(chat_id,msg_id,ticket_id) VALUES(?,?,?)", (chat_id, msg_id, tid))
        c.commit(); c.close()

    def ticket_from_link(self, chat_id, msg_id):
        c=self.conn(); r=c.execute("SELECT ticket_id FROM ticket_links WHERE chat_id=? AND msg_id=?", (chat_id, msg_id)).fetchone(); c.close()
        return r["ticket_id"] if r else None

    def get_ticket(self, tid):
        c=self.conn(); r=c.execute("SELECT * FROM tickets WHERE id=?", (tid,)).fetchone(); c.close(); return r

    def ticket_msgs(self, tid):
        c=self.conn(); rows=c.execute("SELECT * FROM ticket_msgs WHERE ticket_id=? ORDER BY id", (tid,)).fetchall(); c.close(); return rows

    def user_tickets(self, uid, limit=5):
        c=self.conn(); rows=c.execute("SELECT * FROM tickets WHERE user_id=? ORDER BY id DESC LIMIT ?", (uid, limit)).fetchall(); c.close(); return rows

    def all_tickets(self, status=None, limit=100):
        c=self.conn()
        sql="""SELECT t.*, u.username FROM tickets t LEFT JOIN users u ON u.user_id=t.user_id"""
        args=()
        if status:
            sql+=" WHERE t.status=?"; args=(status,)
        rows=c.execute(sql+" ORDER BY t.id DESC LIMIT ?", (*args, limit)).fetchall()
        c.close(); return rows

    def tickets_overview(self, status="open", q="", limit=100):
        """Ticket list for the admin site: last message, who wrote it, message count."""
        last = "(SELECT {f} FROM ticket_msgs m WHERE m.ticket_id=t.id ORDER BY m.id DESC LIMIT 1)"
        sql=("SELECT t.*, u.username, "+last.format(f="text")+" last_text, "+last.format(f="sender")+" last_sender, "
             +last.format(f="created_at")+" last_at, "
             "(SELECT COUNT(*) FROM ticket_msgs m WHERE m.ticket_id=t.id) n_msgs, "
             "(SELECT COUNT(*) FROM ticket_msgs m WHERE m.ticket_id=t.id AND m.photo_id IS NOT NULL) n_photos "
             "FROM tickets t LEFT JOIN users u ON u.user_id=t.user_id WHERE 1=1")
        args=[]
        if status in ("open","closed"):
            sql+=" AND t.status=?"; args.append(status)
        q=(q or "").strip().lstrip("@").lstrip("#")
        if q.isdigit():
            sql+=" AND (t.id=? OR t.user_id=?)"; args+= [int(q), int(q)]
        elif q:
            sql+=" AND u.username LIKE ?"; args.append("%"+q+"%")
        c=self.conn()
        rows=c.execute(sql+" ORDER BY (last_sender='user' AND t.status='open') DESC, last_at DESC LIMIT ?", args+[limit]).fetchall()
        c.close(); return rows

    def ticket_counts(self):
        c=self.conn()
        r=c.execute("""SELECT COALESCE(SUM(status='open'),0) open_n, COALESCE(SUM(status='closed'),0) closed_n, COUNT(*) all_n FROM tickets""").fetchone()
        waiting=c.execute("""SELECT COUNT(*) n FROM tickets t WHERE t.status='open' AND
            (SELECT sender FROM ticket_msgs m WHERE m.ticket_id=t.id ORDER BY m.id DESC LIMIT 1)='user'""").fetchone()["n"]
        c.close(); return dict(open=r["open_n"], closed=r["closed_n"], all=r["all_n"], waiting=waiting)

    def set_ticket_status(self, tid, status, by=None):
        c=self.conn()
        if status == "closed":
            c.execute("UPDATE tickets SET status='closed', closed_at=?, closed_by=? WHERE id=?", (self._now(), by or "admin", tid))
        else:
            c.execute("UPDATE tickets SET status='open', closed_at=NULL, closed_by=NULL WHERE id=?", (tid,))
        c.commit(); c.close()

    def close_all_tickets(self, by="admin"):
        """Close every open ticket. Returns the (id, user_id) rows that were closed."""
        c=self.conn(); closed=[]
        for r in c.execute("SELECT id, user_id FROM tickets WHERE status='open'").fetchall():
            cur=c.execute("UPDATE tickets SET status='closed', closed_at=?, closed_by=? WHERE id=? AND status='open'",
                          (self._now(), by, r["id"]))
            if cur.rowcount:
                closed.append((r["id"], r["user_id"]))
        c.commit(); c.close()
        return closed

    def count_open_tickets(self, uid):
        c=self.conn(); n=c.execute("SELECT COUNT(*) n FROM tickets WHERE user_id=? AND status='open'", (uid,)).fetchone()["n"]; c.close(); return n

    def set_ticket_rating(self, tid, uid, rating):
        c=self.conn()
        cur=c.execute("UPDATE tickets SET rating=? WHERE id=? AND user_id=? AND rating IS NULL", (int(rating), tid, uid))
        c.commit(); ok=cur.rowcount>0; c.close(); return ok

    def ticket_stats(self):
        c=self.conn()
        r=c.execute("SELECT AVG(rating) avg_r, COUNT(rating) n_r FROM tickets WHERE rating IS NOT NULL").fetchone()
        waiting=c.execute("""SELECT t.id, t.kind, t.user_id, u.username,
            (SELECT text FROM ticket_msgs m WHERE m.ticket_id=t.id ORDER BY m.id DESC LIMIT 1) last_text
            FROM tickets t LEFT JOIN users u ON u.user_id=t.user_id
            WHERE t.status='open' AND (SELECT sender FROM ticket_msgs m WHERE m.ticket_id=t.id ORDER BY m.id DESC LIMIT 1)='user'
            ORDER BY t.id LIMIT 15""").fetchall()
        c.close(); return dict(avg=r["avg_r"], n=r["n_r"], waiting=waiting)
