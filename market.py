"""Supplier offers (data layer + admin website page).

A supplier opens the bot menu "Supplier", registers once and SENDS offers: product name + his rate (+ stock, details).
Nothing is shown to customers. The offer goes to the shop owner/admins only:
  - the admins get a Telegram message at once
  - the website page  /market-admin  (menu: Supplier offers) lists every offer with the supplier's contact
  - the admin presses "Add to my shop" (sets his own selling price, supplier rate becomes the product COST)
    or "Reject". The supplier is told the result in the bot.

Tables are created automatically in the shop database (mk_suppliers, mk_offers). No new Railway variable.
Settings (shop settings table, editable on /market-admin):  mk_max_open = max waiting offers per supplier (default 20)
"""
import re
from datetime import datetime, timezone

from flask import Blueprint, flash, redirect, request, url_for

_ready = set()

MAX_NAME = 80
MAX_CAT = 40
MAX_DESC = 300
MAX_NOTE = 120


def _now():
    return datetime.now(timezone.utc).isoformat()


def ensure(db):
    key = db.path
    if key in _ready:
        return
    c = db.conn()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS mk_suppliers(
        user_id INTEGER PRIMARY KEY, username TEXT, name TEXT NOT NULL, contact TEXT,
        status TEXT DEFAULT 'active', created_at TEXT);
    CREATE TABLE IF NOT EXISTS mk_offers(
        id INTEGER PRIMARY KEY AUTOINCREMENT, supplier_id INTEGER NOT NULL, name TEXT NOT NULL,
        category TEXT, rate REAL NOT NULL, stock INTEGER, description TEXT,
        status TEXT DEFAULT 'pending', note TEXT, product_id INTEGER, created_at TEXT, updated_at TEXT);
    CREATE INDEX IF NOT EXISTS ix_mk_offers_sup ON mk_offers(supplier_id);
    CREATE INDEX IF NOT EXISTS ix_mk_offers_status ON mk_offers(status);
    """)
    c.commit()
    c.close()
    _ready.add(key)


# ------------------------------------------------------------------ helpers
def max_open(db):
    try:
        return max(1, int(db.get_setting("mk_max_open", 20)))
    except Exception:
        return 20


def fmt_rate(rate):
    s = f"{float(rate):.4f}".rstrip("0")          # 0.5000 -> 0.5 ; 12.0000 -> 12.
    whole, _, frac = s.partition(".")
    return f"${whole}.{frac.ljust(2, '0')}"


def parse_rate(text):
    """'0.5', '0,5', '$0.50' -> 0.5 ; None when it is not a sensible price."""
    t = re.sub(r"[^\d.,]", "", (text or "").replace(",", "."))
    if t.count(".") > 1:
        return None
    try:
        v = float(t)
    except ValueError:
        return None
    if v <= 0 or v > 1_000_000:
        return None
    return round(v, 4)


def stock_text(stock):
    if stock is None:
        return "not given"
    return "0" if int(stock) <= 0 else str(int(stock))


def contact_link(contact, username=""):
    """Only t.me and wa.me links are ever produced."""
    c = (contact or "").strip()
    m = re.fullmatch(r"@?([A-Za-z][A-Za-z0-9_]{3,31})", c)
    if m:
        return "https://t.me/" + m.group(1)
    m = re.fullmatch(r"(?:https?://)?(?:www\.)?t\.me/([A-Za-z][A-Za-z0-9_]{3,31})/?", c)
    if m:
        return "https://t.me/" + m.group(1)
    if re.fullmatch(r"\+?[\d\s\-()]{8,20}", c):
        digits = re.sub(r"\D", "", c)
        if 8 <= len(digits) <= 15:
            return "https://wa.me/" + digits
    u = (username or "").lstrip("@")
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{3,31}", u):
        return "https://t.me/" + u
    return ""


# ------------------------------------------------------------------ suppliers
def get_supplier(db, uid):
    ensure(db)
    c = db.conn()
    r = c.execute("SELECT * FROM mk_suppliers WHERE user_id=?", (uid,)).fetchone()
    c.close()
    return dict(r) if r else None


def save_supplier(db, uid, username, name, contact):
    ensure(db)
    c = db.conn()
    c.execute("""INSERT INTO mk_suppliers(user_id,username,name,contact,status,created_at) VALUES(?,?,?,?,'active',?)
                 ON CONFLICT(user_id) DO UPDATE SET username=excluded.username, name=excluded.name, contact=excluded.contact""",
              (uid, username or "", name, contact, _now()))
    c.commit()
    c.close()


def supplier_counts(db, uid):
    ensure(db)
    c = db.conn()
    r = c.execute("""SELECT COUNT(*) n,
        SUM(CASE WHEN status='pending' THEN 1 ELSE 0 END) pending,
        SUM(CASE WHEN status='added' THEN 1 ELSE 0 END) added,
        SUM(CASE WHEN status='rejected' THEN 1 ELSE 0 END) rejected
        FROM mk_offers WHERE supplier_id=?""", (uid,)).fetchone()
    c.close()
    return {k: int(r[k] or 0) for k in ("n", "pending", "added", "rejected")}


# ------------------------------------------------------------------ offers (supplier side)
def add_offer(db, uid, name, category, rate, stock, description):
    ensure(db)
    now = _now()
    c = db.conn()
    cur = c.execute("""INSERT INTO mk_offers(supplier_id,name,category,rate,stock,description,status,created_at,updated_at)
                       VALUES(?,?,?,?,?,?,'pending',?,?)""",
                    (uid, name[:MAX_NAME], (category or "")[:MAX_CAT], float(rate), stock, (description or "")[:MAX_DESC], now, now))
    oid = cur.lastrowid
    c.commit()
    c.close()
    return oid


def open_count(db, uid):
    return supplier_counts(db, uid)["pending"]


def my_offers(db, uid):
    ensure(db)
    c = db.conn()
    rows = c.execute("SELECT * FROM mk_offers WHERE supplier_id=? ORDER BY id DESC", (uid,)).fetchall()
    c.close()
    return [dict(r) for r in rows]


def get_my_offer(db, uid, oid):
    ensure(db)
    c = db.conn()
    r = c.execute("SELECT * FROM mk_offers WHERE id=? AND supplier_id=?", (oid, uid)).fetchone()
    c.close()
    return dict(r) if r else None


def update_my_offer(db, uid, oid, **fields):
    """Only a waiting offer can be changed by the supplier."""
    sets = [k for k in fields if k in ("rate", "stock")]
    if not sets:
        return
    ensure(db)
    c = db.conn()
    c.execute(f"UPDATE mk_offers SET {', '.join(k + '=?' for k in sets)}, updated_at=? "
              "WHERE id=? AND supplier_id=? AND status='pending'",
              [fields[k] for k in sets] + [_now(), oid, uid])
    c.commit()
    c.close()


def delete_my_offer(db, uid, oid):
    ensure(db)
    c = db.conn()
    c.execute("DELETE FROM mk_offers WHERE id=? AND supplier_id=? AND status='pending'", (oid, uid))
    c.commit()
    c.close()


# ------------------------------------------------------------------ admin website page
bp = Blueprint("market_admin", __name__)

ADMIN_PAGE = r"""{% extends 'base.html' %}{% block body %}
<div class="page-head"><h2>Supplier offers</h2></div>
<p class="muted">Suppliers send their product and rate from the bot (menu <b>Supplier</b>). Only you see this.
Press <b>Add to my shop</b> to put it in your bot with your own price (the supplier's rate is saved as your cost).</p>

<div class="card"><h3>Waiting offers ({{ pending|length }})</h3>
{% for o in pending %}
<div class="card" style="margin:0 0 12px">
<h3 style="margin:0 0 4px">{{ o.name }}</h3>
<p class="muted" style="margin:0 0 6px">{{ o.category or 'No category' }} · Stock: {{ o.stock_txt }} · {{ o.when }}</p>
<p style="margin:0 0 6px">Supplier rate: <b>{{ o.rate_txt }}</b></p>
{% if o.description %}<p style="margin:0 0 6px;white-space:pre-line">{{ o.description }}</p>{% endif %}
<p class="muted" style="margin:0 0 10px">From <b>{{ o.sname }}</b> · {{ o.scontact }}
{% if o.link %} · <a href="{{ o.link }}" target="_blank" rel="noopener nofollow">Open chat</a>{% endif %}
· Telegram ID {{ o.supplier_id }}</p>
<form method="post" style="display:flex;gap:8px;flex-wrap:wrap;align-items:end;margin-bottom:8px">
<input type="hidden" name="action" value="add"><input type="hidden" name="id" value="{{ o.id }}">
<div><label>My selling price ($)</label><input name="price" value="{{ o.rate }}" style="width:110px"></div>
<div><label>Delivery</label><select name="kind"><option value="auto">Auto (I add stock)</option><option value="manual">Made to order</option></select></div>
<button class="green sm" type="submit">Add to my shop</button></form>
<form method="post" style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
<input type="hidden" name="action" value="reject"><input type="hidden" name="id" value="{{ o.id }}">
<input name="note" maxlength="120" placeholder="Reason for the supplier (optional)" style="flex:1;min-width:160px">
<button class="red sm" type="submit">Reject</button></form>
</div>
{% else %}<p class="muted">No waiting offers.</p>{% endfor %}</div>

<div class="card"><h3>History ({{ done|length }})</h3>
<div style="overflow-x:auto"><table><tr><th>Offer</th><th>Supplier</th><th>Rate</th><th>Result</th><th></th></tr>
{% for o in done %}<tr><td><b>{{ o.name }}</b><br><span class="muted">{{ o.when }}</span></td><td>{{ o.sname }}</td><td>{{ o.rate_txt }}</td>
<td>{% if o.status == 'added' %}<span class="paid">Added to shop</span>{% else %}<span class="failed">Rejected</span>{% endif %}</td>
<td><form method="post" style="display:inline" onsubmit="return confirm('Delete this record?')"><input type="hidden" name="action" value="delete"><input type="hidden" name="id" value="{{ o.id }}"><button class="grey sm" type="submit">Delete</button></form></td></tr>
{% else %}<tr><td colspan="5" class="muted">Nothing yet.</td></tr>{% endfor %}</table></div></div>

<div class="card"><h3>Suppliers ({{ suppliers|length }})</h3>
<div style="overflow-x:auto"><table><tr><th>Name</th><th>Contact</th><th>Telegram ID</th><th>Offers</th><th>Status</th><th></th></tr>
{% for s in suppliers %}<tr><td><b>{{ s.name }}</b></td><td>{{ s.contact }}</td><td>{{ s.user_id }}{% if s.username %}<br><span class="muted">@{{ s.username }}</span>{% endif %}</td>
<td>{{ s.n }}</td><td>{% if s.status == 'active' %}<span class="paid">Active</span>{% else %}<span class="failed">Blocked</span>{% endif %}</td>
<td style="white-space:nowrap"><form method="post" style="display:inline"><input type="hidden" name="action" value="sblock"><input type="hidden" name="uid" value="{{ s.user_id }}"><button class="grey sm" type="submit">{{ 'Block' if s.status == 'active' else 'Unblock' }}</button></form>
<form method="post" style="display:inline" onsubmit="return confirm('Delete this supplier and all their offers?')"><input type="hidden" name="action" value="sdel"><input type="hidden" name="uid" value="{{ s.user_id }}"><button class="red sm" type="submit">Delete</button></form></td></tr>
{% else %}<tr><td colspan="6" class="muted">No suppliers yet. They join from the bot: Supplier menu.</td></tr>{% endfor %}</table></div></div>

<div class="card"><h3>Settings</h3>
<form method="post"><input type="hidden" name="action" value="settings">
<label>Max waiting offers per supplier (stops spam)</label><input name="maxopen" type="number" min="1" max="200" value="{{ maxopen }}">
<button type="submit">Save</button></form></div>
{% endblock %}"""


def _shape(db, rows):
    out = []
    for r in rows:
        o = dict(r)
        o["rate_txt"] = fmt_rate(o["rate"])
        o["stock_txt"] = stock_text(o["stock"])
        o["when"] = (o.get("created_at") or "")[:16].replace("T", " ")
        o["sname"] = o.get("sname") or "?"
        o["scontact"] = o.get("scontact") or "-"
        o["link"] = contact_link(o.get("scontact"), o.get("susername"))
        out.append(o)
    return out


def register(app):
    @bp.route("/market-admin", methods=["GET", "POST"], endpoint="home")
    def admin_home():
        import web          # lazy: web.py imports this module while it is loading
        db = web.db
        ensure(db)
        if request.method == "POST":
            f = request.form
            act = f.get("action", "")
            try:
                oid = int(f.get("id", "0") or 0)
                uid = int(f.get("uid", "0") or 0)
                if act == "settings":
                    db.set_setting("mk_max_open", max(1, min(200, int(f.get("maxopen") or 20))))
                    flash("Saved.")
                elif act in ("add", "reject"):
                    _decide(db, act, oid, f)
                elif act == "delete":
                    c = db.conn()
                    c.execute("DELETE FROM mk_offers WHERE id=? AND status!='pending'", (oid,))
                    c.commit()
                    c.close()
                    flash("Deleted.")
                elif act == "sblock":
                    c = db.conn()
                    c.execute("UPDATE mk_suppliers SET status=CASE WHEN status='active' THEN 'blocked' ELSE 'active' END WHERE user_id=?", (uid,))
                    c.commit()
                    c.close()
                    flash("Supplier updated.")
                elif act == "sdel":
                    c = db.conn()
                    c.execute("DELETE FROM mk_offers WHERE supplier_id=?", (uid,))
                    c.execute("DELETE FROM mk_suppliers WHERE user_id=?", (uid,))
                    c.commit()
                    c.close()
                    flash("Supplier deleted.")
            except Exception as e:
                flash(str(e)[:200], "err")
            return redirect(url_for("market_admin.home"))
        c = db.conn()
        base = """SELECT o.*, s.name sname, s.contact scontact, s.username susername
                  FROM mk_offers o LEFT JOIN mk_suppliers s ON s.user_id=o.supplier_id"""
        pending = _shape(db, c.execute(base + " WHERE o.status='pending' ORDER BY o.id DESC").fetchall())
        done = _shape(db, c.execute(base + " WHERE o.status!='pending' ORDER BY o.id DESC LIMIT 200").fetchall())
        sups = [dict(r) for r in c.execute(
            """SELECT s.*, (SELECT COUNT(*) FROM mk_offers o WHERE o.supplier_id=s.user_id) n
               FROM mk_suppliers s ORDER BY s.created_at DESC""").fetchall()]
        c.close()
        return web.render_str(ADMIN_PAGE, pending=pending, done=done, suppliers=sups, maxopen=max_open(db))

    app.register_blueprint(bp)


def _decide(db, act, oid, f):
    c = db.conn()
    o = c.execute("SELECT * FROM mk_offers WHERE id=? AND status='pending'", (oid,)).fetchone()
    c.close()
    if not o:
        flash("This offer was already handled.", "err")
        return
    o = dict(o)
    if act == "add":
        price = parse_rate(f.get("price"))
        if price is None:
            flash("Enter a valid selling price.", "err")
            return
        kind = "manual" if f.get("kind") == "manual" else "auto"
        existed = any(p["name"] == o["name"] for p in db.list_products())
        pid = db.add_product(o["name"], price, kind)
        if existed:
            flash(f"'{o['name']}' already exists in your shop, so it was not changed. Offer marked as added.")
        else:
            db.update_product(pid, cost=o["rate"], category=(o["category"] or None), description=(o["description"] or None))
            flash(f"'{o['name']}' added to your shop: price ${price:.2f}, cost ${o['rate']:.2f}. "
                  + ("Open Products and add stock." if kind == "auto" else "It is made to order."))
        c = db.conn()
        c.execute("UPDATE mk_offers SET status='added', product_id=?, updated_at=? WHERE id=?", (pid, _now(), oid))
        c.commit()
        c.close()
        _tell(db, o, f"✅ Your offer <b>{_esc(o['name'])}</b> was accepted and added to our shop.")
    else:
        note = (f.get("note") or "").strip()[:MAX_NOTE]
        c = db.conn()
        c.execute("UPDATE mk_offers SET status='rejected', note=?, updated_at=? WHERE id=?", (note, _now(), oid))
        c.commit()
        c.close()
        _tell(db, o, f"❌ Your offer <b>{_esc(o['name'])}</b> was not accepted." + (f"\nReason: {_esc(note)}" if note else ""))
        flash("Offer rejected.")


def _esc(x):
    import html
    return html.escape(str(x))


def _tell(db, o, text):
    """Tell the supplier through the bot (outbox is sent by the bot every few seconds)."""
    try:
        db.queue_message(int(o["supplier_id"]), text)
    except Exception:
        pass
