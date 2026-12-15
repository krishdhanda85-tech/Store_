"""First-party reseller API for the existing digital shop.

Authentication: Authorization: Bearer <API key> (or X-API-Key).
Lookup uses a SHA-256 hash of the key. An encrypted copy (key_enc) is also kept so the
owner can see their own key again inside the bot (Reseller API screen / docs).
"""
import base64
import hashlib
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
import smtplib
from email.message import EmailMessage
from datetime import datetime, timezone
from flask import Blueprint, jsonify, request, g

import tenancy
try:
    from cryptography.fernet import Fernet
except Exception:   # library missing -> keys are simply not stored for re-display
    Fernet = None

api = Blueprint("reseller_api", __name__)
log = logging.getLogger("reseller_api")
MAX_QTY = 20
MTO_STOCK = int(os.getenv("MTO_STOCK", "999") or 999)   # stock shown for made-to-order products
# Auto-delivery products that run out of stock become made-to-order for resellers (set OOS_MTO=0 to turn off).
OOS_MTO = os.getenv("OOS_MTO", "1") != "0"


def connect():
    """Database of the shop that is handling this call (each seller has their own)."""
    c = sqlite3.connect(tenancy.cur().db_path, timeout=30)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA busy_timeout=30000")
    c.execute("PRAGMA journal_mode=WAL")
    return c


def now():
    return datetime.now(timezone.utc).isoformat()


def init_schema():
    c = connect()
    c.executescript("""
    CREATE TABLE IF NOT EXISTS api_resellers (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      name TEXT NOT NULL,
      key_hash TEXT NOT NULL UNIQUE,
      balance REAL NOT NULL DEFAULT 0,
      active INTEGER NOT NULL DEFAULT 1,
      price_discount REAL NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL
    );
    CREATE TABLE IF NOT EXISTS api_reseller_orders (
      id TEXT PRIMARY KEY,
      reseller_id INTEGER NOT NULL,
      product_id INTEGER NOT NULL,
      quantity INTEGER NOT NULL,
      unit_price REAL NOT NULL,
      amount REAL NOT NULL,
      status TEXT NOT NULL,
      items_json TEXT NOT NULL DEFAULT '[]',
      customer_ref TEXT,
      contact TEXT,
      otp_text TEXT,
      profile_text TEXT,
      pin_text TEXT,
      idempotency_key TEXT,
      created_at TEXT NOT NULL,
      UNIQUE(reseller_id, idempotency_key),
      FOREIGN KEY(reseller_id) REFERENCES api_resellers(id)
    );
    CREATE INDEX IF NOT EXISTS idx_api_orders_reseller ON api_reseller_orders(reseller_id, created_at);
    CREATE TABLE IF NOT EXISTS api_shop_presence (
      id INTEGER PRIMARY KEY CHECK(id=1), online INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL
    );
    INSERT OR IGNORE INTO api_shop_presence(id,online,updated_at) VALUES(1,0,CURRENT_TIMESTAMP);
    """)
    order_cols = [r[1] for r in c.execute("PRAGMA table_info(api_reseller_orders)").fetchall()]
    if "contact" not in order_cols:
        c.execute("ALTER TABLE api_reseller_orders ADD COLUMN contact TEXT")
    for col in ("otp_text", "profile_text", "pin_text"):
        if col not in order_cols:
            c.execute(f"ALTER TABLE api_reseller_orders ADD COLUMN {col} TEXT")
    cols = [r[1] for r in c.execute("PRAGMA table_info(api_resellers)").fetchall()]
    if "user_id" not in cols:   # Telegram user id -> API orders are paid from that user's bot wallet
        c.execute("ALTER TABLE api_resellers ADD COLUMN user_id INTEGER")
    if "key_enc" not in cols:   # encrypted copy of the key so the bot can show it again
        c.execute("ALTER TABLE api_resellers ADD COLUMN key_enc TEXT")
    if "bot_ids" not in cols:   # reseller's bot IDs, added by hand by the admin (labels only; money always follows user_id)
        c.execute("ALTER TABLE api_resellers ADD COLUMN bot_ids TEXT")
    if "request_fingerprint" not in order_cols:
        c.execute("ALTER TABLE api_reseller_orders ADD COLUMN request_fingerprint TEXT")
    c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_api_resellers_user ON api_resellers(user_id) WHERE user_id IS NOT NULL")
    c.commit()
    try:
        import profit
        profit.ensure_profit_tracking(c)
    except Exception:
        log.exception("profit tracking setup failed")
    c.close()


def _fernet():
    if Fernet is None:
        return None
    # Dedicated, stable encryption secret; never derive encryption keys from BOT_TOKEN.
    secret = os.getenv("API_KEY_SECRET", "")
    if not secret:
        return None
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))


def _encrypt_key(key):
    f = _fernet()
    return f.encrypt(key.encode()).decode() if f else None


def get_key_for_user(user_id):
    """The user's own raw API key (decrypted), or None if it was created before this feature."""
    c = connect()
    row = c.execute("SELECT key_hash,key_enc FROM api_resellers WHERE user_id=? AND active=1", (user_id,)).fetchone()
    c.close()
    f = _fernet()
    if not row or not row["key_enc"] or not f:
        return None
    try:
        key = f.decrypt(row["key_enc"].encode()).decode()
    except Exception:
        return None
    if hashlib.sha256(key.encode()).hexdigest() != row["key_hash"]:
        return None
    return key


def _new_key():
    # The key says which shop it belongs to, so one API URL can serve every seller.
    tid = tenancy.cur().id
    prefix = "rs_live_" if tid == tenancy.MAIN_ID else f"rs_t{tid}_"
    return prefix + secrets.token_urlsafe(32)


_KEY_SHOP = re.compile(r"^rs_t(\d+)_")


def _shop_for_key(key):
    """The active shop a key belongs to (old rs_live_ keys belong to the main shop), or None."""
    m = _KEY_SHOP.match(key or "")
    t = tenancy.get_tenant(int(m.group(1)) if m else tenancy.MAIN_ID)
    return t if t and t.status == "active" else None


def get_reseller_by_user(user_id):
    """Used by the bot: the reseller row linked to this Telegram user, or None."""
    c = connect()
    row = c.execute("SELECT * FROM api_resellers WHERE user_id=?", (user_id,)).fetchone()
    c.close()
    return dict(row) if row else None


def create_for_user(user_id, name):
    """Used by the bot: create (once) a reseller linked to this user and return the raw key (shown only once).
    Starts with 0% discount, so the user pays the normal shop price from their wallet."""
    key = _new_key()
    c = connect()
    try:
        c.execute("INSERT INTO api_resellers(name,key_hash,balance,active,price_discount,created_at,user_id,key_enc) VALUES(?,?,0,1,0,?,?,?)",
                  ((name or str(user_id))[:80], hashlib.sha256(key.encode()).hexdigest(), now(), user_id, _encrypt_key(key)))
        c.commit()
    except sqlite3.IntegrityError:
        c.close()
        return None
    c.close()
    return key


def regenerate_key(user_id):
    """Used by the bot: replace the user's key (old one stops working). Returns the new raw key or None."""
    key = _new_key()
    c = connect()
    cur = c.execute("UPDATE api_resellers SET key_hash=?, key_enc=? WHERE user_id=?",
                    (hashlib.sha256(key.encode()).hexdigest(), _encrypt_key(key), user_id))
    c.commit(); c.close()
    return key if cur.rowcount else None


def wallet_balance(user_id):
    c = connect()
    r = c.execute("SELECT COALESCE(balance,0) b FROM users WHERE user_id=?", (user_id,)).fetchone()
    c.close()
    return float(r["b"]) if r else 0.0


def _error(message, status):
    return jsonify({"ok": False, "error": message}), status


def _params():
    """Merge query string, form fields and JSON body, so any client style works."""
    data = {}
    data.update(request.args.to_dict())
    data.update(request.form.to_dict())
    body = request.get_json(silent=True)
    if isinstance(body, dict):
        data.update(body)
    return data


def _extract_key():
    """Accept credentials only in headers; query/body keys can leak into logs and history."""
    raw = request.headers.get("Authorization", "").strip()
    if raw.lower().startswith("bearer "):
        return raw[7:].strip()
    if raw:
        return raw
    for h in ("X-API-Key", "Api-Key"):
        value = request.headers.get(h, "").strip()
        if value:
            return value
    return ""


_rate_lock = threading.Lock()
_rate_hits = {}
_RATE_WINDOW = 60
_RATE_LIMIT = 120          # per source IP, all API requests
_SELLER_RATE_LIMIT = 90    # per authenticated reseller, per minute

def _rate_limited(bucket, limit=_RATE_LIMIT):
    """In-process throttle. Use a shared proxy/WAF limiter for multi-worker deployments."""
    now_ts = time.monotonic()
    with _rate_lock:
        hits = [t for t in _rate_hits.get(bucket, []) if now_ts - t < _RATE_WINDOW]
        if len(hits) >= limit:
            _rate_hits[bucket] = hits
            return True
        hits.append(now_ts)
        _rate_hits[bucket] = hits
        if len(_rate_hits) > 10000:
            cutoff = now_ts - _RATE_WINDOW
            for addr in list(_rate_hits):
                fresh = [t for t in _rate_hits[addr] if t > cutoff]
                if fresh:
                    _rate_hits[addr] = fresh
                else:
                    _rate_hits.pop(addr, None)
        return False


def _order_fingerprint(product_id, quantity, customer_ref, contact):
    payload = {"product_id": int(product_id), "quantity": int(quantity),
               "customer_ref": customer_ref or "", "contact": contact or ""}
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _idempotent_response(prior, fingerprint):
    """Replay an earlier order, but reject reusing its key for different order data."""
    saved = prior["request_fingerprint"] if "request_fingerprint" in prior.keys() else None
    if saved and not secrets.compare_digest(str(saved), str(fingerprint)):
        return _error("idempotency_key_reused", 409)
    return jsonify({"ok": True, "order": _order_json(dict(prior)), "replayed": True})


def _encode_orders_cursor(created_at, order_id):
    raw = (str(created_at) + "\n" + str(order_id)).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_orders_cursor(value):
    try:
        raw = base64.urlsafe_b64decode(str(value) + "=" * (-len(str(value)) % 4)).decode()
        created_at, order_id = raw.split("\n", 1)
        if not created_at or not order_id or len(created_at) > 80 or len(order_id) > 80:
            return None
        return created_at, order_id
    except Exception:
        return None


PUBLIC_PATHS = {"/api/v1/health", "/api/docs", "/api/logo", "/api", "/api/"}


@api.before_app_request
def auth_reseller():
    if not request.path.startswith("/api"):
        return None
    if request.method == "OPTIONS":
        return ("", 204)
    if _rate_limited(request.remote_addr or "unknown"):
        return _error("rate_limit_exceeded", 429)
    if request.path in PUBLIC_PATHS:
        return None
    key = _extract_key()
    if not key:
        return _error("missing_api_key", 401)
    shop = _shop_for_key(key)
    if not shop:
        return _error("invalid_api_key", 401)
    g._tenant_tok = tenancy.set_current(shop)      # reset by web.py's teardown_request
    digest = hashlib.sha256(key.encode()).hexdigest()
    c = connect()
    row = c.execute("SELECT * FROM api_resellers WHERE key_hash=? AND active=1", (digest,)).fetchone()
    c.close()
    if not row:
        return _error("invalid_api_key", 401)
    if _rate_limited("seller:" + str(row["id"]), _SELLER_RATE_LIMIT):
        return _error("rate_limit_exceeded", 429)
    g.reseller = dict(row)
    return None


@api.after_app_request
def cors(resp):
    if request.path.startswith("/api"):
        allowed = {x.strip().rstrip("/") for x in os.getenv("API_CORS_ORIGINS", "").split(",") if x.strip()}
        origin = request.headers.get("Origin", "").rstrip("/")
        if origin and origin in allowed:
            resp.headers["Access-Control-Allow-Origin"] = origin
            resp.headers["Vary"] = "Origin"
            resp.headers["Access-Control-Allow-Headers"] = "Authorization, X-API-Key, Content-Type, Idempotency-Key"
            resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


@api.app_errorhandler(404)
def _nf(e):
    if request.path.startswith("/api"):
        return _error("not_found", 404)
    return e


@api.app_errorhandler(405)
def _mna(e):
    if request.path.startswith("/api"):
        return _error("method_not_allowed", 405)
    return e


@api.after_app_request
def _api_compat_and_log(resp):
    """Log what panels (e.g. Goatsell) call, and add common success/status/message fields
    next to "ok" so panels that look for those keys also understand the reply."""
    if not request.path.startswith("/api"):
        return resp
    try:
        p = _params()
        # Never write customer PII, OTPs, PINs, profile credentials, API keys,
        # idempotency tokens or arbitrary request payloads into application logs.
        safe_fields = {"action", "cmd", "method", "product_id", "quantity", "order_id", "id"}
        shown = {k: (str(v)[:40] if k.lower() in safe_fields else "[redacted]") for k, v in p.items()}
        log.info("API %s %s -> %s params=%s", request.method, request.path, resp.status_code, shown)
        if resp.is_json:
            data = resp.get_json(silent=True)
            if isinstance(data, dict) and "ok" in data:
                data.setdefault("success", bool(data["ok"]))
                data.setdefault("status", "success" if data["ok"] else "error")
                if not data["ok"]:
                    data.setdefault("message", data.get("error"))
                resp.set_data(json.dumps(data))
    except Exception:
        pass
    return resp


@api.app_errorhandler(500)
def _ise(e):
    if request.path.startswith("/api"):
        return _error("server_error", 500)
    return e


@api.get("/api/v1/health")
def health():
    return jsonify({"ok": True, "service": "reseller-api", "version": "1"})


@api.get("/api/v1/balance")
def balance():
    uid = g.reseller.get("user_id")
    bal = wallet_balance(uid) if uid else float(g.reseller["balance"])
    return jsonify({"ok": True, "reseller_id": g.reseller["id"], "name": g.reseller.get("name"), "balance": round(bal, 2)})


def _notify_owner_mto(order_id, product_name, qty, amount, reseller_name, contact, customer_ref):
    """Best-effort owner alert. Telegram is primary; SMTP email is optional via env vars."""
    lines = ["🛠 NEW MADE-TO-ORDER RESELLER ORDER", f"Order: {order_id}",
             f"Product: {product_name}", f"Quantity: {qty}", f"Amount: {amount:.2f}",
             f"Reseller: {reseller_name}", f"Customer email/contact: {contact or 'Not provided'}",
             f"Customer reference: {customer_ref or 'Not provided'}",
             "Action: prepare the product, then fulfill/mark this order manually."]
    message = "\n".join(lines)
    try:
        tenant = tenancy.cur()
        token = getattr(tenant, "bot_token", "") or os.getenv("BOT_TOKEN", "")
        owner = getattr(tenant, "owner_id", 0) or int(os.getenv("OWNER_ID", "0") or 0)
        if token and owner:
            import requests
            requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": owner, "text": message}, timeout=8).raise_for_status()
    except Exception:
        log.exception("Could not send made-to-order Telegram alert")
    try:
        host = os.getenv("SMTP_HOST", "").strip()
        to_addr = os.getenv("MTO_NOTIFY_EMAIL", "").strip()
        from_addr = os.getenv("SMTP_FROM", "").strip() or os.getenv("SMTP_USER", "").strip()
        if host and to_addr and from_addr:
            msg = EmailMessage()
            msg["Subject"] = f"Made-to-order reseller order {order_id}"
            msg["From"] = from_addr
            msg["To"] = to_addr
            msg.set_content(message)
            with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "587")), timeout=10) as server:
                server.starttls()
                user = os.getenv("SMTP_USER", "").strip()
                password = os.getenv("SMTP_PASSWORD", "")
                if user and password:
                    server.login(user, password)
                server.send_message(msg)
    except Exception:
        log.exception("Could not send made-to-order email alert")


@api.get("/api/v1/seller-status")
def seller_status():
    """Online presence visible to authenticated reseller integrations."""
    c = connect()
    row = c.execute("SELECT online,updated_at FROM api_shop_presence WHERE id=1").fetchone()
    c.close()
    online = bool(row["online"]) if row else False
    if online and row and row["updated_at"]:
        try:
            stamp = datetime.fromisoformat(str(row["updated_at"]).replace("Z", "+00:00"))
            if stamp.tzinfo is None: stamp = stamp.replace(tzinfo=timezone.utc)
            online = (datetime.now(timezone.utc) - stamp).total_seconds() <= 180
        except (TypeError, ValueError):
            online = False
    return jsonify({"ok": True, "online": online, "status": "online" if online else "offline",
                    "updated_at": row["updated_at"] if row else None,
                    "message": "Seller online — OTP requests may be submitted" if online else "Seller offline — order will remain pending"})


@api.post("/api/v1/orders/<order_id>/request-otp")
def request_order_otp():
    """Called by a reseller bot when its customer taps Request OTP."""
    c = connect()
    presence = c.execute("SELECT online,updated_at FROM api_shop_presence WHERE id=1").fetchone()
    online = bool(presence["online"]) if presence else False
    if online and presence and presence["updated_at"]:
        try:
            stamp = datetime.fromisoformat(str(presence["updated_at"]).replace("Z", "+00:00"))
            if stamp.tzinfo is None: stamp = stamp.replace(tzinfo=timezone.utc)
            online = (datetime.now(timezone.utc) - stamp).total_seconds() <= 180
        except (TypeError, ValueError):
            online = False
    if not online:
        c.close()
        return _error("seller_offline", 409)
    c.execute("BEGIN IMMEDIATE")
    row = c.execute("SELECT * FROM api_reseller_orders WHERE id=? AND reseller_id=?", (request.view_args.get("order_id"), g.reseller["id"])).fetchone()
    if not row:
        c.rollback(); c.close(); return _error("order_not_found", 404)
    if row["status"] not in ("processing", "otp_requested"):
        c.rollback(); c.close(); return _error("order_not_waiting_for_otp", 409)
    c.execute("UPDATE api_reseller_orders SET status='otp_requested' WHERE id=? AND reseller_id=?", (row["id"], g.reseller["id"]))
    c.commit()
    fresh = c.execute("SELECT * FROM api_reseller_orders WHERE id=?", (row["id"],)).fetchone()
    c.close()
    return jsonify({"ok": True, "order": _order_json(dict(fresh)), "message": "OTP request sent to seller queue"})


@api.get("/api/v1/products")
def products():
    # Show live stock: local ready stock + linked upstream provider stock.
    c = connect()
    rows = c.execute("""SELECT p.id,p.name,p.description,p.category,p.kind,p.price,
      (SELECT COUNT(*) FROM stock s WHERE s.product_id=p.id AND s.sold=0) AS local_stock
      FROM products p WHERE p.active=1 ORDER BY p.id""").fetchall()
    try:
        provider_rows = c.execute("SELECT product_id, provider_stock FROM provider_map").fetchall()
        provider_stock = {int(r["product_id"]): int(r["provider_stock"] or 0) for r in provider_rows}
    except sqlite3.OperationalError:
        provider_stock = {}
    c.close()
    discount = max(0.0, min(90.0, float(g.reseller.get("price_discount") or 0)))
    out = []
    for r in rows:
        stock = int(r["local_stock"] or 0) + provider_stock.get(int(r["id"]), 0)
        is_auto = str(r["kind"] or "").lower() in ("auto", "automatic")
        oos_mto = OOS_MTO and is_auto and stock <= 0      # sold out -> you make it by hand
        is_manual = (not is_auto) or oos_mto
        unit = round(float(r["price"]) * (1 - discount / 100), 2)
        out.append({"id": r["id"], "name": r["name"], "description": r["description"],
                    "category": r["category"], "kind": r["kind"], "price": unit,
                    "list_price": round(float(r["price"]), 4),
                    # Many reseller bots/panels treat stock <= 0 (including -1) as OUT OF STOCK,
                    # so made-to-order products report a positive number. Change with env MTO_STOCK.
                    "stock": (MTO_STOCK if is_manual else stock), "available": (True if is_manual else bool(stock > 0)),
                    "made_to_order": is_manual,
                    "stock_note": ("made_to_order" if is_manual else None)})
    return jsonify({"ok": True, "currency": "shop_balance_units", "products": out})

@api.post("/api/v1/orders")
def create_order():
    body = _params()
    try:
        pid = int(body.get("product_id") or body.get("id") or body.get("product"))
        qty = int(body.get("quantity") or body.get("qty") or 1)
    except (TypeError, ValueError):
        return _error("product_id_and_quantity_must_be_integers", 400)
    if pid < 1 or qty < 1 or qty > MAX_QTY:
        return _error(f"quantity_must_be_between_1_and_{MAX_QTY}", 400)
    customer_ref = str(body.get("customer_ref", ""))[:100] or None
    contact = str(body.get("contact") or body.get("email") or body.get("customer_email") or "").strip()[:200] or None
    fingerprint = _order_fingerprint(pid, qty, customer_ref, contact)
    idem = request.headers.get("Idempotency-Key", "").strip()[:128] or str(body.get("idempotency_key", "")).strip()[:128] or None
    # Return an existing idempotent order before doing any upstream purchase.
    if idem:
        check = connect()
        prior = check.execute(
            "SELECT * FROM api_reseller_orders WHERE reseller_id=? AND idempotency_key=?",
            (g.reseller["id"], idem)
        ).fetchone()
        check.close()
        if prior:
            return _idempotent_response(prior, fingerprint)

    # Made-to-order products are queued for the owner instead of being rejected for zero stock.
    # API callers can send email/contact as `contact`, `email`, or `customer_email`.
    c = connect()
    product = c.execute("SELECT id,name,price,active,kind FROM products WHERE id=? AND active=1", (pid,)).fetchone()
    c.close()
    if not product:
        return _error("product_not_found", 404)
    is_manual = str(product["kind"] or "").lower() not in ("auto", "automatic")
    if not is_manual and OOS_MTO:
        # Not enough ready stock (local + supplier) -> take the order as made-to-order instead of failing.
        c = connect()
        have = int(c.execute("SELECT COUNT(*) n FROM stock WHERE product_id=? AND sold=0", (pid,)).fetchone()["n"] or 0)
        try:
            have += int((c.execute("SELECT provider_stock FROM provider_map WHERE product_id=?", (pid,)).fetchone() or {"provider_stock": 0})["provider_stock"] or 0)
        except sqlite3.OperationalError:
            pass
        c.close()
        if have < qty:
            is_manual = True
    if is_manual:
        if not contact and not customer_ref:
            return _error("contact_or_customer_ref_required_for_made_to_order", 400)
        c = connect()
        c.execute("BEGIN IMMEDIATE")
        if idem:
            prior = c.execute("SELECT * FROM api_reseller_orders WHERE reseller_id=? AND idempotency_key=?", (g.reseller["id"], idem)).fetchone()
            if prior:
                c.commit(); c.close()
                return _idempotent_response(prior, fingerprint)
        reseller = c.execute("SELECT * FROM api_resellers WHERE id=? AND active=1", (g.reseller["id"],)).fetchone()
        if not reseller:
            c.rollback(); c.close(); return _error("reseller_disabled", 403)
        discount = max(0.0, min(90.0, float(reseller["price_discount"] or 0)))
        unit = round(float(product["price"]) * (1 - discount / 100), 2)
        amount = round(unit * qty, 2)
        linked = reseller["user_id"]
        if linked:
            w = c.execute("SELECT COALESCE(balance,0) b FROM users WHERE user_id=?", (linked,)).fetchone()
            available = float(w["b"]) if w else 0.0
        else:
            available = float(reseller["balance"])
        if available + 1e-9 < amount:
            c.rollback(); c.close()
            return jsonify({"ok": False, "error": "insufficient_balance", "required": amount, "balance": round(available, 2)}), 402
        order_id = "RSL-" + secrets.token_hex(6).upper()
        timestamp = now()
        if linked:
            c.execute("UPDATE users SET balance=ROUND(COALESCE(balance,0)-?,2) WHERE user_id=?", (amount, linked))
        else:
            c.execute("UPDATE api_resellers SET balance=ROUND(balance-?,2) WHERE id=?", (amount, reseller["id"]))
        c.execute("INSERT INTO api_reseller_orders(id,reseller_id,product_id,quantity,unit_price,amount,status,items_json,customer_ref,contact,idempotency_key,created_at,request_fingerprint) VALUES(?,?,?,?,?,?,'processing','[]',?,?,?,?,?)",
                  (order_id, reseller["id"], pid, qty, unit, amount, customer_ref, contact, idem, timestamp, fingerprint))
        c.commit(); c.close()
        _notify_owner_mto(order_id, product["name"], qty, amount, reseller["name"], contact, customer_ref)
        return jsonify({"ok": True, "order": {"id": order_id, "product_id": pid, "product_name": product["name"],
                      "quantity": qty, "unit_price": unit, "amount": amount, "status": "processing",
                      "items": [], "customer_ref": customer_ref, "contact": contact, "created_at": timestamp},
                      "balance": round(available - amount, 2), "message": "Made-to-order request queued; shop owner notified."}), 201

    # If a linked product needs more than the local stock, fetch the missing
    # quantity from the configured upstream provider before fulfilling the API order.
    try:
        from provider import ShopDB
        if True:
            shop = tenancy.cur().db
            link = shop._link(pid)
            if link:
                local = connect()
                p_row = local.execute(
                    "SELECT id,name,price,active,kind FROM products WHERE id=? AND active=1", (pid,)
                ).fetchone()
                local_count = local.execute(
                    "SELECT COUNT(*) n FROM stock WHERE product_id=? AND sold=0", (pid,)
                ).fetchone()["n"]
                local.close()
                if p_row and p_row["kind"] == "auto":
                    need = max(0, qty - int(local_count or 0))
                    if need:
                        # Do not spend upstream funds if this reseller cannot pay.
                        discount_check = max(0.0, min(90.0, float(g.reseller.get("price_discount") or 0)))
                        unit_check = round(float(p_row["price"]) * (1 - discount_check / 100), 2)
                        amount_check = round(unit_check * qty, 2)
                        linked_user = g.reseller.get("user_id")
                        available_check = wallet_balance(linked_user) if linked_user else float(g.reseller["balance"])
                        if available_check + 1e-9 < amount_check:
                            return jsonify({"ok": False, "error": "insufficient_balance",
                                            "required": amount_check, "balance": round(available_check, 2)}), 402
                        got = shop.fetch_stock(pid, need)      # picks the supplier you chose, with fallback
                        if got == "stock":
                            return _error("insufficient_stock", 409)
                        if got != "ok":
                            return _error("upstream_provider_unavailable", 502)
    except Exception:
        log.exception("Upstream provider fulfillment failed for reseller API order")
        return _error("upstream_provider_unavailable", 502)

    c = connect()
    c.execute("BEGIN IMMEDIATE")
    if idem:
        prior = c.execute("SELECT * FROM api_reseller_orders WHERE reseller_id=? AND idempotency_key=?", (g.reseller["id"], idem)).fetchone()
        if prior:
            c.commit(); c.close()
            return _idempotent_response(prior, fingerprint)
    reseller = c.execute("SELECT * FROM api_resellers WHERE id=? AND active=1", (g.reseller["id"],)).fetchone()
    product = c.execute("SELECT id,name,price,active,kind FROM products WHERE id=? AND active=1", (pid,)).fetchone()
    if not reseller:
        c.rollback(); c.close(); return _error("reseller_disabled", 403)
    if not product:
        c.rollback(); c.close(); return _error("product_not_found", 404)
    if product["kind"] != "auto":
        c.rollback(); c.close(); return _error("manual_products_not_supported_by_api", 409)
    stock = c.execute("SELECT id,link FROM stock WHERE product_id=? AND sold=0 ORDER BY id LIMIT ?", (pid, qty)).fetchall()
    if len(stock) != qty:
        c.rollback(); c.close(); return _error("insufficient_stock", 409)
    import cdk_portal; stock = cdk_portal.expand_rows(c, stock, "reseller " + str(g.reseller["id"]))   # CDK:<days> stock -> fresh key
    discount = max(0.0, min(90.0, float(reseller["price_discount"] or 0)))
    unit = round(float(product["price"]) * (1 - discount / 100), 2)
    amount = round(unit * qty, 2)
    linked = reseller["user_id"]
    if linked:   # wallet topped up through the bot's Add Funds
        w = c.execute("SELECT COALESCE(balance,0) b FROM users WHERE user_id=?", (linked,)).fetchone()
        available = float(w["b"]) if w else 0.0
    else:        # legacy: balance added by the admin
        available = float(reseller["balance"])
    if available + 1e-9 < amount:
        c.rollback(); c.close(); return jsonify({"ok": False, "error": "insufficient_balance", "required": amount, "balance": round(available, 2)}), 402
    order_id = "RSL-" + secrets.token_hex(6).upper()
    timestamp = now()
    for item in stock:
        c.execute("UPDATE stock SET sold=1 WHERE id=? AND sold=0", (item["id"],))
    if linked:
        c.execute("UPDATE users SET balance=ROUND(COALESCE(balance,0)-?,2) WHERE user_id=?", (amount, linked))
    else:
        c.execute("UPDATE api_resellers SET balance=ROUND(balance-?,2) WHERE id=?", (amount, reseller["id"]))
    c.execute("INSERT INTO api_reseller_orders(id,reseller_id,product_id,quantity,unit_price,amount,status,items_json,customer_ref,idempotency_key,created_at,request_fingerprint) VALUES(?,?,?,?,?,?,'paid',?,?,?,?,?)",
              (order_id, reseller["id"], pid, qty, unit, amount, json.dumps([x["link"] for x in stock]), customer_ref, idem, timestamp, fingerprint))
    c.commit(); c.close()
    return jsonify({"ok": True, "order": {"id": order_id, "product_id": pid, "product_name": product["name"], "quantity": qty,
                  "unit_price": unit, "amount": amount, "status": "paid", "items": [x["link"] for x in stock], "customer_ref": customer_ref, "created_at": timestamp}, "balance": round(available - amount, 2)}), 201


def _order_json(o):
    try: items = json.loads(o.get("items_json") or "[]")
    except (ValueError, TypeError): items = []
    return {"id": o["id"], "product_id": o["product_id"], "quantity": o["quantity"], "unit_price": o["unit_price"],
            "amount": o["amount"], "status": o["status"], "items": items, "customer_ref": o.get("customer_ref"),
            "contact": o.get("contact"), "otp": o.get("otp_text") if o.get("status") == "otp_ready" else None,
            "profile": o.get("profile_text") if o.get("status") == "completed" else None,
            "pin": o.get("pin_text") if o.get("status") == "completed" else None, "created_at": o["created_at"]}


@api.get("/api/v1/orders")
def list_orders():
    try:
        limit = max(1, min(100, int(request.args.get("limit", "50"))))
    except (TypeError, ValueError):
        return _error("invalid_limit", 400)
    cursor_value = request.args.get("cursor", "").strip()
    c = connect()
    if cursor_value:
        cursor = _decode_orders_cursor(cursor_value)
        if not cursor:
            c.close()
            return _error("invalid_cursor", 400)
        rows = c.execute("""SELECT * FROM api_reseller_orders
            WHERE reseller_id=? AND (created_at < ? OR (created_at = ? AND id < ?))
            ORDER BY created_at DESC, id DESC LIMIT ?""",
            (g.reseller["id"], cursor[0], cursor[0], cursor[1], limit + 1)).fetchall()
    else:
        rows = c.execute("""SELECT * FROM api_reseller_orders WHERE reseller_id=?
            ORDER BY created_at DESC, id DESC LIMIT ?""", (g.reseller["id"], limit + 1)).fetchall()
    c.close()
    has_more = len(rows) > limit
    rows = rows[:limit]
    next_cursor = _encode_orders_cursor(rows[-1]["created_at"], rows[-1]["id"]) if has_more and rows else None
    return jsonify({"ok": True, "orders": [_order_json(dict(r)) for r in rows],
                    "next_cursor": next_cursor, "has_more": has_more})


@api.get("/api/v1/orders/<order_id>")
def get_order(order_id):
    c = connect()
    row = c.execute("SELECT * FROM api_reseller_orders WHERE id=? AND reseller_id=?", (order_id, g.reseller["id"])).fetchone()
    c.close()
    if not row: return _error("order_not_found", 404)
    return jsonify({"ok": True, "order": _order_json(dict(row))})


# ---------- Easy mode: ONE URL for panels like Goatsell ----------
# URL:  https://YOUR-DOMAIN/api/v1/index.php   (also /api/v1 and /api/v1/)
# Key: Authorization: Bearer ... or X-API-Key header only
# action = balance | products | buy | order | orders | health
@api.route("/api/v1/index.php", methods=["GET", "POST"])
@api.route("/api/v1", methods=["GET", "POST"])
@api.route("/api/v1/", methods=["GET", "POST"])
def single_endpoint():
    p = _params()
    action = str(p.get("action") or p.get("cmd") or p.get("method") or "products").lower()
    if action in ("balance", "profile", "me"):
        return balance()
    if action in ("products", "services", "list", "stock", "items"):
        return products()
    if action in ("buy", "order_create", "create_order", "add", "purchase", "neworder"):
        return create_order()
    if action in ("orders", "history"):
        return list_orders()
    if action in ("order", "status", "get_order", "check"):
        oid = str(p.get("order_id") or p.get("id") or "")
        return get_order(oid)
    if action == "health":
        return health()
    return _error("unknown_action", 400)


@api.get("/api/logo")
def docs_logo():
    """Store logo for the docs page: put logo.png (or .jpg/.webp/.svg) next to this file."""
    import mimetypes
    from flask import send_file
    base_dir = os.path.dirname(os.path.abspath(__file__))
    for name in ("logo.png", "logo.jpg", "logo.jpeg", "logo.webp", "logo.svg"):
        f = os.path.join(base_dir, name)
        if os.path.isfile(f):
            return send_file(f, mimetype=mimetypes.guess_type(f)[0] or "image/png", max_age=3600)
    return ("", 404)


@api.get("/api/docs")
@api.get("/api")
def docs():
    base = request.url_root.rstrip("/")
    html = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#101827"><title>Digital Store · API Docs</title>
<style>
:root{color-scheme:dark;--bg:#05060d;--panel:#0d1020;--panel2:#12162b;--line:#232a47;--ink:#f1f4ff;--muted:#9aa5c4;--c1:#22d3ee;--c2:#a855f7;--grad:linear-gradient(90deg,#22d3ee,#a855f7)}
*{box-sizing:border-box}html{scroll-behavior:smooth}
body{margin:0;background:radial-gradient(ellipse 60% 40% at 0% 0%,#22d3ee22,transparent),radial-gradient(ellipse 60% 40% at 100% 0%,#a855f722,transparent),var(--bg);color:var(--ink);font:15px/1.65 Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
a{color:var(--c1)}code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
.nav{position:sticky;top:0;z-index:20;background:#05060dd9;backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);border-bottom:1px solid var(--line)}
.nav .in{max-width:1080px;margin:auto;padding:10px 18px;display:flex;align-items:center;gap:14px;flex-wrap:wrap}
.brand{display:flex;align-items:center;gap:11px;font-weight:800;font-size:17px;line-height:1.15;color:var(--ink);text-decoration:none}.brand small{display:block;font-size:11px;font-weight:700;letter-spacing:.12em;text-transform:uppercase;color:var(--muted)}
.logo{display:grid;place-items:center;width:46px;height:46px;border-radius:50%;background:var(--grad);color:#05060d;font-weight:900;flex:none}
.logo:has(img){background:none;overflow:hidden;box-shadow:0 0 0 1px #ffffff22,0 0 22px #a855f755}.logo img{width:100%;height:100%;object-fit:cover;display:block}
.links{display:flex;gap:4px;margin-left:auto;overflow-x:auto}.links a{color:var(--muted);text-decoration:none;font-weight:700;font-size:13px;padding:7px 12px;border-radius:999px;white-space:nowrap}.links a:hover{color:var(--ink);background:#ffffff12}
.pill{border:1px solid #3b2d63;background:#1b1433;color:#d8b4fe;padding:5px 10px;border-radius:999px;font-size:12px;font-weight:800;white-space:nowrap}
.wrap{max-width:1080px;margin:auto;padding:26px 18px 70px}
.hero{position:relative;overflow:hidden;padding:34px;border:1px solid var(--line);border-radius:26px;background:linear-gradient(135deg,#0f1c33,#0d1020 55%,#1a1030)}
.hero:before{content:"";position:absolute;inset:-40% -10% auto auto;width:420px;height:420px;background:radial-gradient(circle,#a855f733,transparent 65%);pointer-events:none}
.eyebrow{color:var(--c1);font-size:12px;font-weight:900;letter-spacing:.16em;text-transform:uppercase}
.hero h1{font-size:clamp(32px,6vw,54px);line-height:1.08;letter-spacing:-.04em;margin:10px 0 12px}.g{background:var(--grad);-webkit-background-clip:text;background-clip:text;color:transparent}
.hero p{max-width:640px;color:var(--muted);margin:0 0 18px}
.chips{display:flex;gap:8px;flex-wrap:wrap;margin:0 0 20px}.chips span{border:1px solid var(--line);background:#ffffff08;padding:6px 12px;border-radius:999px;font-size:12.5px;font-weight:700}
.url{display:flex;align-items:center;gap:10px;padding:12px 14px;border:1px solid #2c3558;border-radius:14px;background:#070914;flex-wrap:wrap;position:relative}.url code{flex:1;min-width:220px;overflow-wrap:anywhere;color:#a5f3fc}
.btn{border:0;border-radius:10px;padding:10px 16px;background:var(--grad);color:#05060d;font-weight:900;cursor:pointer;font-size:14px}.btn:hover{filter:brightness(1.1)}
.btn.secondary{background:#1a2040;color:var(--ink);border:1px solid #333c66}
.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;margin-top:18px}
.card{background:var(--panel);border:1px solid var(--line);border-radius:20px;padding:22px;min-width:0;transition:border-color .2s}.card:hover{border-color:#3b4575}
.card h2{font-size:19px;margin:0 0 10px;letter-spacing:-.02em;scroll-margin-top:90px}
.card h2:before{content:"";display:inline-block;width:4px;height:16px;border-radius:2px;background:var(--grad);margin-right:9px;vertical-align:-2px}
.muted{color:var(--muted)}
.method{display:inline-block;font-size:11px;font-weight:900;letter-spacing:.04em;padding:3px 8px;border-radius:6px;background:#0e3a46;color:#67e8f9;margin-right:8px}.method.post{background:#35194f;color:#d8b4fe}
.endpoint{padding:12px 0;border-bottom:1px solid var(--line)}.endpoint:last-child{border-bottom:0}.endpoint code{overflow-wrap:anywhere}
.field{display:grid;gap:7px;margin:12px 0}.field label{font-size:13px;color:var(--muted);font-weight:700}
.field input,.field select{width:100%;padding:12px;border-radius:10px;border:1px solid #333c66;background:#070914;color:var(--ink);font:inherit}.field input:focus,.field select:focus{outline:2px solid #22d3ee66;border-color:var(--c1)}
.actions{display:flex;gap:9px;flex-wrap:wrap;margin-top:12px}
.result{white-space:pre-wrap;overflow-wrap:anywhere;background:#070914;border:1px solid var(--line);border-radius:12px;padding:13px;min-height:60px;margin-top:12px;font:13px/1.6 ui-monospace,SFMono-Regular,monospace;color:#a5f3fc}
.warning{border-left:3px solid #fbbf24;background:#231d0c;padding:12px 14px;border-radius:8px;color:#fde68a;font-size:13px;margin-top:14px}
.tw{overflow-x:auto;margin:6px -4px}table{border-collapse:collapse;width:100%;font-size:13px;min-width:480px}td,th{text-align:left;padding:10px 8px;border-bottom:1px solid var(--line);vertical-align:top}th{color:var(--muted);font-size:12px;text-transform:uppercase;letter-spacing:.06em}
.cw{position:relative}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#070914;padding:14px;border-radius:12px;border:1px solid var(--line);font-size:12px;margin:8px 0}
.cp{position:absolute;top:14px;right:8px;border:1px solid #333c66;background:#1a2040;color:var(--ink);border-radius:8px;padding:3px 9px;font-size:11px;font-weight:800;cursor:pointer;opacity:.85}
ol,ul{padding-left:20px}li{margin:4px 0}
footer{margin-top:32px;color:var(--muted);font-size:12.5px;text-align:center;line-height:1.8}
@media(max-width:720px){.grid{grid-template-columns:1fr}.hero{padding:22px;border-radius:20px}.wrap{padding:16px 12px 45px}.url{align-items:stretch}.url .btn{width:100%}.links{order:3;width:100%;margin-left:-6px}.pill{margin-left:auto}.card{padding:18px}}
</style></head><body><header class="nav"><div class="in"><a class="brand" href="/api/docs"><span class="logo"><img src="/api/logo" alt="Digital Store" onerror="this.replaceWith('DS')"></span><span>Digital Store<small>API Docs</small></span></a><span class="pill">v1 · JSON</span><nav class="links"><a href="#test">Test</a><a href="#endpoints">Endpoints</a><a href="#errors">Errors</a><a href="#examples">Examples</a></nav></div></header><div class="wrap">
<section class="hero"><div class="eyebrow">Reseller API</div><h1>Get Digital.<br><span class="g">Get Better.</span></h1><p>Check live products and stock, view your wallet balance, place orders, and retrieve delivery details from your own bot or website.</p>
<div class="chips"><span>⚡ Instant delivery</span><span>🔒 100% secure</span><span>🏷️ Best prices</span><span>🎧 24/7 support</span></div>
<div class="url"><code id="baseUrl">BASE_URL/api/v1/index.php</code><button class="btn" onclick="copyBase()">Copy endpoint</button></div>
<div class="warning">Keep your API key private. Use only the <b>Authorization: Bearer</b> or <b>X-API-Key</b> header. URL and body keys are rejected.</div></section>
<div class="grid">
<section class="card"><h2 id="test">Quick connection test</h2><p class="muted">Paste your API key here. The test sends it in a header, not in the URL.</p>
<div class="field"><label for="apiKey">API key</label><input id="apiKey" type="password" autocomplete="off" placeholder="rs_live_…"></div>
<div class="field"><label for="action">Test action</label><select id="action"><option value="balance">Wallet balance</option><option value="products">Products & stock</option><option value="orders">Recent orders</option></select></div>
<div class="actions"><button class="btn" onclick="testApi()">Test API</button><button class="btn secondary" onclick="document.getElementById('apiKey').value='';document.getElementById('result').textContent='Result will appear here.'">Clear key</button></div><div id="result" class="result">Result will appear here.</div></section>
<section class="card"><h2>Authentication</h2><p class="muted">Use one of these methods. Send the key only in an Authorization or X-API-Key header; URL/body key authentication is disabled.</p>
<div class="endpoint"><span class="method">HEADER</span><code>Authorization: Bearer YOUR_KEY</code></div><div class="endpoint"><span class="method">HEADER</span><code>X-API-Key: YOUR_KEY</code></div>
<p class="muted">If you see <code>missing_api_key</code>, include the key in an Authorization or X-API-Key header. Query-string keys are not accepted.</p></section>
<section class="card"><h2 id="endpoints">Endpoints</h2>
<div class="endpoint"><span class="method">GET</span><code>/api/v1/health</code><div class="muted">Public service check; no key needed.</div></div>
<div class="endpoint"><span class="method">GET</span><code>/api/v1/products</code><div class="muted">Product list, reseller prices, and available stock.</div></div>
<div class="endpoint"><span class="method">GET</span><code>/api/v1/balance</code><div class="muted">Your current wallet balance.</div></div>
<div class="endpoint"><span class="method">POST</span><code>/api/v1/orders</code><div class="muted">Create an order; send product_id and quantity as JSON.</div></div>
<div class="endpoint"><span class="method">GET</span><code>/api/v1/orders?limit=50</code><div class="muted">Paginated order history (default 50, max 100). While <code>has_more</code> is true, pass the returned <code>next_cursor</code> as <code>cursor</code> to get the next page.</div></div>
<div class="endpoint"><span class="method">GET</span><code>/api/v1/orders/ORDER_ID</code><div class="muted">Check a single order and its delivery items.</div></div></section>
<section class="card"><h2>Easy mode for reseller panels</h2><p class="muted">For panels that expect a single endpoint plus a separate key field:</p><pre id="panelUrl">BASE_URL/api/v1/index.php</pre><button class="btn secondary" onclick="copyPanel()">Copy panel URL</button><div class="warning">In your panel, put this endpoint in the URL field and your <code>rs_live_…</code> key in the separate API Key field. Your panel must support a custom Authorization or X-API-Key header.</div></section>
<section class="card" style="grid-column:1/-1"><h2>Getting started</h2>
<ol class="muted"><li>Open our Telegram bot, go to <b>Reseller API</b> and create your key (shown once, copy it). Keys look like <code>rs_live_...</code>.</li>
<li>Top up your wallet with <b>Add Funds</b> in the bot. Orders are paid from this wallet.</li>
<li>Test with the box above, then call the endpoints below.</li></ol>
<p class="muted">If your key leaks, regenerate it in the bot; the old key stops working immediately. Every reply is JSON.</p></section>
<section class="card" style="grid-column:1/-1"><h2>Easy mode (one URL)</h2>
<p class="muted"><code>GET</code> or <code>POST</code> to <code>BASE_URL/api/v1/index.php</code> with an <code>action</code> parameter.</p>
<table><tr><th>action</th><th>Aliases</th><th>Parameters</th><th>Does</th></tr>
<tr><td><code>products</code></td><td>services, list, stock, items</td><td>none</td><td>Products, price, stock</td></tr>
<tr><td><code>balance</code></td><td>profile, me</td><td>none</td><td>Wallet balance</td></tr>
<tr><td><code>buy</code></td><td>create_order, purchase, add</td><td>product_id, quantity, optional customer_ref, idempotency_key</td><td>Place an order</td></tr>
<tr><td><code>order</code></td><td>status, get_order, check</td><td>order_id</td><td>One order and its items</td></tr>
<tr><td><code>orders</code></td><td>history</td><td>optional <code>limit</code> (1–100), <code>cursor</code></td><td>Paginated order history</td></tr>
<tr><td><code>health</code></td><td></td><td>none</td><td>Server check (no key needed)</td></tr></table></section>
<section class="card"><h2>Products response</h2><pre>{
  "ok": true,
  "currency": "shop_balance_units",
  "products": [
    {"id": 1, "name": "Netflix", "description": "...", "category": "...",
     "kind": "auto", "price": 2.0, "stock": 3, "available": true}
  ]
}</pre><p class="muted"><code>price</code> is your price (your discount already applied). <code>original_price</code> is the normal shop price and <code>discount_percent</code> is your saving. When the shop gave you quantity discounts, <code>price_tiers</code> lists bulk prices (<code>min_qty</code> → <code>price</code>); the final unit price follows the quantity you order. Only instant-delivery (<code>auto</code>) products can be bought through the API.</p></section>
<section class="card"><h2>Create order</h2><pre>POST BASE_URL/api/v1/orders
Authorization: Bearer YOUR_KEY
Idempotency-Key: order-1001
Content-Type: application/json

{"product_id": 1, "quantity": 2, "customer_ref": "buyer-55"}</pre>
<p class="muted">Max quantity per order: <b>20</b>. Reply <code>201</code>:</p><pre>{
  "ok": true,
  "order": {"id": "RSL-1A2B3C4D5E6F", "product_id": 1, "product_name": "Netflix",
    "quantity": 2, "unit_price": 2.0, "amount": 4.0, "status": "paid",
    "items": ["a@x:1", "b@x:2"], "customer_ref": "buyer-55",
    "created_at": "2026-10-18T12:27:20+00:00"},
  "balance": 6.0
}</pre></section>
<section class="card"><h2>Idempotency (important)</h2><p class="muted">Send a unique <code>Idempotency-Key</code> header (or <code>idempotency_key</code> field) with every order. If your request times out and you retry with the same key, you get the original order back with <code>"replayed": true</code> and you are <b>not charged twice</b>.</p>
<h2 style="margin-top:18px">Order status</h2><p class="muted"><code>GET /api/v1/orders/ORDER_ID</code> returns the order and its delivered <code>items</code>.</p></section>
<section class="card"><h2 id="errors">Errors</h2><p class="muted">Always <code>{"ok": false, "error": "code"}</code>.</p>
<table><tr><th>HTTP</th><th>error</th><th>Meaning</th></tr>
<tr><td>400</td><td>product_id_and_quantity_must_be_integers</td><td>Bad input</td></tr>
<tr><td>400</td><td>quantity_must_be_between_1_and_20</td><td>Quantity out of range</td></tr>
<tr><td>400</td><td>unknown_action</td><td>Wrong action</td></tr>
<tr><td>400</td><td>invalid_cursor / invalid_limit</td><td>Bad order-history pagination values</td></tr>
<tr><td>401</td><td>missing_api_key / invalid_api_key</td><td>No key in a header, or wrong/inactive key</td></tr>
<tr><td>402</td><td>insufficient_balance</td><td>Wallet too low (reply has required and balance)</td></tr>
<tr><td>403</td><td>reseller_disabled</td><td>Access disabled, contact support</td></tr>
<tr><td>404</td><td>product_not_found / order_not_found / not_found</td><td>Not found or wrong URL</td></tr>
<tr><td>429</td><td>rate_limit_exceeded</td><td>Per-IP or per-reseller limit reached; wait a moment and retry</td></tr>
<tr><td>405</td><td>method_not_allowed</td><td>Wrong HTTP method</td></tr>
<tr><td>409</td><td>idempotency_key_reused</td><td>Same idempotency key used with different order details</td></tr>
<tr><td>409</td><td>insufficient_stock</td><td>Not enough stock</td></tr>
<tr><td>409</td><td>manual_products_not_supported_by_api</td><td>Product is not instant-delivery</td></tr>
<tr><td>500</td><td>server_error</td><td>Retry; contact support if it continues</td></tr></table></section>
<section class="card"><h2 id="examples">Code examples</h2><p class="muted">curl</p><pre>curl "BASE_URL/api/v1/index.php?action=products" \
  -H "Authorization: Bearer YOUR_KEY"

curl -X POST "BASE_URL/api/v1/orders" \
  -H "Authorization: Bearer YOUR_KEY" \
  -H "Idempotency-Key: order-1001" \
  -H "Content-Type: application/json" \
  -d '{"product_id":1,"quantity":2}'</pre><p class="muted">Python</p><pre>import requests
BASE = "BASE_URL/api/v1/index.php"
H = {"Authorization": "Bearer YOUR_KEY"}
print(requests.get(BASE, params={"action": "products"}, headers=H).json())
r = requests.post(BASE, headers=H, data={"action": "buy", "product_id": 1,
                  "quantity": 2, "idempotency_key": "order-1001"})
print(r.status_code, r.json())</pre><p class="muted">PHP</p><pre>$ch = curl_init("BASE_URL/api/v1/index.php");
curl_setopt_array($ch, [
  CURLOPT_POST => true, CURLOPT_RETURNTRANSFER => true,
  CURLOPT_HTTPHEADER => ["Authorization: Bearer YOUR_KEY"],
  CURLOPT_POSTFIELDS => http_build_query(["action" => "buy", "product_id" => 1,
    "quantity" => 2, "idempotency_key" => "order-1001"]),
]);
$res = json_decode(curl_exec($ch), true);</pre></section>
<section class="card"><h2>Made-to-order OTP flow</h2><ol class="muted">
<li>The seller opens the admin panel, <b>Resellers API</b>, and taps <b>I'm Online</b>. If the page stops heartbeating for 3 minutes, the API reports the seller offline.</li>
<li>Your bot calls <code>GET /api/v1/seller-status</code>. Show "Request OTP" only when online.</li>
<li>On customer request, call <code>POST /api/v1/orders/ORDER_ID/request-otp</code>. Offline seller returns <code>409 seller_offline</code>.</li>
<li>Poll <code>GET /api/v1/orders/ORDER_ID</code>. When status is <code>otp_ready</code>, send the <code>otp</code> field to the matching customer.</li>
<li>When status is <code>completed</code>, send <code>profile</code> and <code>pin</code> to that same customer.</li></ol>
<p class="muted">Statuses: processing, otp_requested, otp_ready, completed. Keep OTP/PIN private and never log them.</p></section>
<section class="card"><h2>Tips</h2><ul class="muted"><li>Check <code>balance</code> before big orders.</li><li>Cache <code>products</code> only briefly; stock changes with every sale.</li><li>Always send an idempotency key on <code>buy</code>. When retrying, reuse the same key with exactly the same product, quantity and customer reference.</li><li>Order history returns 50 records by default; use <code>limit=1..100</code> and <code>next_cursor</code> to page.</li><li>Use <code>https://</code> and the full path <code>/api/v1/index.php</code> in reseller panels (not only the domain).</li></ul></section>
</div><footer>© Digital Store · Get Digital. Get Better!<br>Keep keys private · Use an idempotency key when creating orders to avoid duplicate charges.</footer></div>
<script>
const base = location.origin;
document.getElementById('baseUrl').textContent = base + '/api/v1/index.php';
document.getElementById('panelUrl').textContent = base + '/api/v1/index.php';
function copyText(t){if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(t).then(()=>{}).catch(()=>prompt('Copy this:',t));}else prompt('Copy this:',t)}
function copyBase(){copyText(base+'/api/v1/index.php')} function copyPanel(){copyText(base+'/api/v1/index.php')}
async function testApi(){const key=document.getElementById('apiKey').value.trim();const action=document.getElementById('action').value;const out=document.getElementById('result');if(!key){out.textContent='Enter your API key first.';return}out.textContent='Connecting…';try{const r=await fetch(base+'/api/v1/index.php?action='+encodeURIComponent(action),{headers:{'Authorization':'Bearer '+key,'Accept':'application/json'}});const body=await r.text();let pretty=body;try{pretty=JSON.stringify(JSON.parse(body),null,2)}catch(e){}out.textContent='HTTP '+r.status+'
'+pretty}catch(e){out.textContent='Could not connect. Check the deployed web service and endpoint. '+e.message}}

document.querySelectorAll('.method').forEach(m=>{if(m.textContent.trim()==='POST')m.classList.add('post')});
document.querySelectorAll('table').forEach(t=>{const w=document.createElement('div');w.className='tw';t.parentNode.insertBefore(w,t);w.appendChild(t)});
document.querySelectorAll('pre').forEach(pr=>{if(pr.id==='panelUrl')return;const w=document.createElement('div');w.className='cw';pr.parentNode.insertBefore(w,pr);w.appendChild(pr);const b=document.createElement('button');b.className='cp';b.textContent='Copy';b.onclick=()=>{copyText(pr.textContent);b.textContent='Copied';setTimeout(()=>b.textContent='Copy',1400)};w.appendChild(b)});
</script></body></html>"""
    html = html.replace("BASE_URL", base)
    return html, 200, {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}

