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
<meta name="theme-color" content="#05060d"><title>Digital Store · Reseller API Docs</title>
<style>
:root{color-scheme:dark;--bg:#05060d;--p:#0c0f1f;--p2:#121631;--line:#222947;--ink:#eef2ff;--mu:#9aa5c4;--c1:#22d3ee;--c2:#a855f7;--g:linear-gradient(135deg,#22d3ee,#a855f7)}
*{box-sizing:border-box}html{scroll-behavior:smooth}
body{margin:0;background:radial-gradient(ellipse 60% 35% at 0 0,#22d3ee1f,transparent),radial-gradient(ellipse 60% 35% at 100% 0,#a855f71f,transparent),var(--bg);color:var(--ink);font:15px/1.65 Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
a{color:var(--c1)}code,pre,.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace}
code{background:#ffffff0f;border:1px solid #ffffff14;border-radius:6px;padding:1px 6px;font-size:.88em;color:#a5f3fc}
.top{position:sticky;top:0;z-index:30;background:#05060de6;backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);border-bottom:1px solid var(--line)}
.in{max-width:1120px;margin:auto;padding:9px 18px;display:flex;align-items:center;gap:12px}
.brand{display:flex;align-items:center;gap:11px;font-weight:800;font-size:17px;line-height:1.15;color:var(--ink);text-decoration:none}.brand small{display:block;font-size:11px;letter-spacing:.13em;text-transform:uppercase;color:var(--mu);font-weight:700}
.logo{width:46px;height:46px;border-radius:50%;display:grid;place-items:center;background:var(--g);color:#05060d;font-weight:900;overflow:hidden;flex:none;box-shadow:0 0 0 1px #ffffff22,0 0 22px #a855f755}.logo img{width:100%;height:100%;object-fit:cover;display:block}
.pill{margin-left:auto;border:1px solid #3b2d63;background:#1b1433;color:#d8b4fe;padding:4px 10px;border-radius:99px;font-size:12px;font-weight:800}
.wrap{max-width:1120px;margin:auto;padding:22px 18px 60px}
.hero{position:relative;overflow:hidden;border:1px solid var(--line);border-radius:26px;padding:32px;background:linear-gradient(135deg,#0f1c33,#0c0f1f 55%,#1a1030)}
.hero:before{content:"";position:absolute;right:-80px;top:-120px;width:420px;height:420px;background:radial-gradient(circle,#a855f738,transparent 65%)}
.eb{color:var(--c1);font-size:12px;font-weight:900;letter-spacing:.16em;text-transform:uppercase}
h1{font-size:clamp(32px,6vw,52px);line-height:1.08;letter-spacing:-.04em;margin:10px 0 12px;position:relative}.gt{background:var(--g);-webkit-background-clip:text;background-clip:text;color:transparent}
.hero p{color:var(--mu);max-width:620px;margin:0 0 18px;position:relative}
.url{display:flex;gap:10px;align-items:center;flex-wrap:wrap;border:1px solid #2c3558;background:#070914;border-radius:14px;padding:11px 14px;position:relative}.url code{flex:1;min-width:200px;background:none;border:0;font-size:14px;overflow-wrap:anywhere}
.btn{border:0;border-radius:10px;padding:9px 16px;background:var(--g);color:#05060d;font-weight:900;font-size:14px;cursor:pointer}.btn.s{background:#1a2040;color:var(--ink);border:1px solid #333c66}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-top:16px}.st{border:1px solid var(--line);background:#ffffff06;border-radius:16px;padding:16px 10px;text-align:center}.st b{display:block;font-size:26px;letter-spacing:-.02em}.st span{color:var(--mu);font-size:12.5px}
.layout{display:grid;grid-template-columns:230px minmax(0,1fr);gap:34px;margin-top:26px}
.side{position:sticky;top:76px;align-self:start;max-height:calc(100vh - 90px);overflow:auto}.side h6{margin:18px 0 6px;font-size:11px;letter-spacing:.14em;color:var(--mu);font-weight:800}.side h6:first-child{margin-top:0}
.side a{display:block;color:var(--mu);text-decoration:none;font-weight:600;padding:8px 12px;border-radius:10px;font-size:14px}.side a:hover{color:var(--ink)}.side a.on{background:#151a36;color:#fff;box-shadow:inset 0 0 0 1px #2c3558}
section{margin-bottom:46px;scroll-margin-top:84px}
.sh{display:flex;align-items:center;gap:12px;font-size:28px;letter-spacing:-.03em;margin:0 0 6px}.sh b{width:34px;height:34px;border-radius:10px;background:var(--g);color:#05060d;display:grid;place-items:center;font-size:15px;flex:none}
.sub{color:var(--mu);margin:0 0 16px}
.card{background:var(--p);border:1px solid var(--line);border-radius:20px;padding:22px;margin-bottom:14px;min-width:0}
.steps{display:grid;grid-template-columns:repeat(2,1fr);gap:14px}.step{background:var(--p);border:1px solid var(--line);border-radius:18px;padding:20px;position:relative}.step i{font-style:normal;display:grid;place-items:center;width:44px;height:44px;border-radius:12px;background:#151a36;border:1px solid #2c3558;font-size:22px;margin-bottom:10px}.step h3{margin:0 0 6px;font-size:17px}.step p{margin:0;color:var(--mu);font-size:14px}.step em{position:absolute;right:16px;top:14px;font-style:normal;font-size:11px;font-weight:800;color:var(--mu);letter-spacing:.1em}
.flow{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:14px}.flow span{border:1px solid var(--line);background:var(--p);border-radius:12px;padding:8px 13px;font-size:13px}.flow u{width:22px;height:2px;background:var(--g);text-decoration:none}
.note{display:flex;gap:12px;border:1px solid #1d4b55;background:#0a1d24;border-radius:14px;padding:13px 15px;margin-top:14px;font-size:14px}.note.w{border-color:#5a4513;background:#211a09;color:#fde68a}.note>span{font-size:18px}
pre{margin:0;background:#070914;border:1px solid var(--line);border-radius:14px;padding:14px;font-size:12.5px;line-height:1.6;white-space:pre-wrap;overflow-wrap:anywhere;color:#d6e2ff}
pre .k{color:#7dd3fc;font-style:normal}pre .s{color:#86efac;font-style:normal}pre .n{color:#fcd34d;font-style:normal}pre .b{color:#f0abfc;font-style:normal}
.tabs{display:flex;gap:6px;overflow-x:auto;padding:8px;border:1px solid var(--line);border-radius:14px;background:var(--p);margin-bottom:10px}.tabs button,.lt button{border:0;background:none;color:var(--mu);font:inherit;font-size:13.5px;font-weight:600;padding:7px 13px;border-radius:9px;cursor:pointer;white-space:nowrap}.tabs button.on{background:#5b5cf0;background:linear-gradient(135deg,#6366f1,#8b5cf6);color:#fff}
.win{border:1px solid var(--line);border-radius:16px;background:var(--p);overflow:hidden}.bar{display:flex;align-items:center;gap:6px;padding:8px 10px;border-bottom:1px solid var(--line)}.dot{width:11px;height:11px;border-radius:50%;margin-right:2px}.lt{display:flex;gap:2px;flex:1;overflow-x:auto}.lt button.on{color:#fff;box-shadow:inset 0 -2px 0 var(--c1)}.win pre{border:0;border-radius:0;background:none}
.ep{border:1px solid var(--line);border-radius:16px;background:var(--p);margin-bottom:10px;overflow:hidden}.eh{display:flex;align-items:center;gap:12px;width:100%;border:0;background:none;color:var(--ink);padding:14px 16px;font:inherit;cursor:pointer;text-align:left}.eh .pth{font-family:ui-monospace,Menlo,monospace;font-size:14px;overflow-wrap:anywhere}.eh .ds{margin-left:auto;color:var(--mu);font-size:13px;text-align:right}.eh .ch{color:var(--mu);transition:transform .2s}.ep.open .ch{transform:rotate(180deg)}
.m{font-size:11px;font-weight:900;padding:4px 9px;border-radius:7px;letter-spacing:.04em;background:#0e3a46;color:#67e8f9;flex:none}.m.POST{background:#1c2b5a;color:#93b4ff}.m.PUT{background:#4a3410;color:#fbbf24}.m.DELETE{background:#4a1530;color:#fb7185}
.eb2{display:none;padding:0 16px 16px;border-top:1px solid var(--line)}.ep.open .eb2{display:block}.eb2 h5{margin:16px 0 8px;font-size:11px;letter-spacing:.13em;color:var(--mu)}.eb2 p{color:var(--mu);margin:14px 0 0;font-size:14.5px}
.try{border:1px solid var(--line);border-radius:14px;padding:12px;background:#070914}.try input,.try textarea,.cal input,.key input{width:100%;background:#0a0d1c;border:1px solid #333c66;border-radius:10px;color:var(--ink);font:inherit;padding:10px 12px;margin-bottom:8px}.try textarea{font:12.5px ui-monospace,Menlo,monospace;min-height:110px}.try .out{white-space:pre-wrap;overflow-wrap:anywhere;font:12.5px/1.6 ui-monospace,Menlo,monospace;color:#a5f3fc;margin-top:10px}
.key{display:flex;gap:8px;flex-wrap:wrap;margin-top:6px}.key input{flex:1;min-width:180px;margin:0}
.tw{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:13.5px;min-width:480px}td,th{text-align:left;padding:11px 8px;border-bottom:1px solid var(--line);vertical-align:top}th{color:var(--mu);font-size:11.5px;letter-spacing:.09em;text-transform:uppercase}td:nth-child(2){font-family:ui-monospace,Menlo,monospace;color:#c4b5fd}
.h{display:inline-block;min-width:44px;text-align:center;border:1px solid #333c66;border-radius:8px;padding:1px 8px;font-size:12.5px;font-weight:700}.h.e4{color:#fbbf24}.h.e5{color:#fb7185}
.cal{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}.cal label{font-size:12.5px;color:var(--mu);display:block;margin-bottom:5px}.res{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin-top:6px}.res div{border:1px solid var(--line);background:#ffffff06;border-radius:14px;text-align:center;padding:16px 6px}.res b{display:block;font-size:24px;color:#4ade80}.res span{font-size:12.5px;color:var(--mu)}
.gp{display:grid;grid-template-columns:repeat(3,1fr);gap:14px}.gp .step{padding:18px}
.chips{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}.chips code{padding:3px 10px}
ol.o{padding-left:20px;margin:0}ol.o li{margin:8px 0}
footer{border-top:1px solid var(--line);padding:22px 18px;text-align:center;color:var(--mu);font-size:13px;line-height:1.8}
@media(max-width:900px){.layout{grid-template-columns:1fr;gap:0}.side{position:sticky;top:64px;z-index:20;display:flex;gap:4px;overflow-x:auto;max-height:none;background:#05060df2;padding:8px 0;margin:0 -18px 14px;padding-left:18px;border-bottom:1px solid var(--line)}.side h6{display:none}.side a{white-space:nowrap;padding:7px 13px;font-size:13px;border:1px solid var(--line);border-radius:99px}.stats{grid-template-columns:repeat(2,1fr)}.gp{grid-template-columns:1fr 1fr}}
@media(max-width:600px){.hero{padding:22px;border-radius:20px}.steps,.gp{grid-template-columns:1fr}.cal,.res{grid-template-columns:1fr}.sh{font-size:24px}.card{padding:16px}.eh .ds{display:none}.url .btn{width:100%}.wrap{padding:14px 12px 40px}}
</style></head><body>
<header class="top"><div class="in"><a class="brand" href="#top"><span class="logo"><img src="/api/logo" alt="Digital Store" onerror="this.replaceWith('DS')"></span><span>Digital Store<small>Reseller API</small></span></a><span class="pill">v1 · JSON</span></div></header>
<div class="wrap" id="top">
<div class="hero"><div class="eb">Reseller API · v1</div><h1>Sell Digital.<br><span class="gt">Get Better.</span></h1>
<p>Check live products and stock, read your wallet balance, place orders and get the delivered codes straight in the response, from your own bot or website.</p>
<div class="url"><code id="base"></code><button class="btn" onclick="cp(base.textContent,this)">Copy endpoint</button></div></div>
<div class="stats"><div class="st"><b>20</b><span>max quantity / order</span></div><div class="st"><b>90</b><span>requests / minute / key</span></div><div class="st"><b>0</b><span>double charges (idempotent)</span></div><div class="st"><b>Instant</b><span>codes in the response</span></div></div>
<div class="layout"><nav class="side" id="side"></nav><main>
<section id="start"><h2 class="sh"><b>1</b>Quick start</h2><p class="sub">Four steps from zero to your first sale.</p>
<div class="steps"><div class="step"><i>🔑</i><h3>Get your key</h3><p>In the Digital Store bot open <b>Reseller API</b> and create your API key. It is shown once, so save it.</p></div>
<div class="step"><i>💰</i><h3>Top up your wallet</h3><p>Orders are paid from your wallet. Use <b>Add Funds</b> in the bot and check it any time with <code>GET /balance</code>.</p></div>
<div class="step"><i>📦</i><h3>List the products</h3><p><code>GET /products</code> gives your prices and live stock. Show them in your own bot with your own margin.</p></div>
<div class="step"><i>🚀</i><h3>Place orders</h3><p>When your customer pays you, call <code>POST /orders</code> and send them the <code>items</code> from the reply.</p></div></div>
<div class="flow"><span>Customer pays you</span><u></u><span>Your server calls POST /orders</span><u></u><span>Wallet is charged</span><u></u><span>Codes in response → customer</span></div></section>
<section id="auth"><h2 class="sh"><b>2</b>Authentication</h2><p class="sub">Send your key in a header with every request. Either form works:</p>
<div class="card"><pre>Authorization: Bearer rs_live_xxxxxxxxxxxxxxxx

<i class="n"># or</i>
X-API-Key: rs_live_xxxxxxxxxxxxxxxx</pre>
<div class="note w"><span>⚠️</span><div><b>Keep the key on your server.</b> Keys in a URL, form field or JSON body are rejected. Anyone with the key can spend your wallet. Leaked? Regenerate it in the bot and the old key stops working.</div></div>
<p style="margin:16px 0 4px;font-weight:700;font-size:14px">Your key for the “Try it” buttons below</p>
<div class="key"><input id="k" type="password" autocomplete="off" placeholder="rs_live_…"><button class="btn s" onclick="k.type=k.type=='password'?'text':'password'">Show</button><button class="btn" onclick="sessionStorage.setItem('dskey',k.value.trim());this.textContent='Saved ✓';setTimeout(()=>this.textContent='Use key',1400)">Use key</button></div>
<p class="sub" style="margin:8px 0 0;font-size:12.5px">🔒 Stays in this browser tab only and is sent only to this server.</p></div></section>
<section id="code"><h2 class="sh"><b>3</b>Code examples</h2><p class="sub">Pick an action and a language, copy, replace <code>YOUR_API_KEY</code>, done.</p>
<div class="tabs" id="at"></div><div class="win"><div class="bar"><i class="dot" style="background:#ff5f57"></i><i class="dot" style="background:#febc2e"></i><i class="dot" style="background:#28c840"></i><div class="lt" id="lt"></div><button class="btn s" style="padding:4px 12px;font-size:12px" id="cc">Copy</button></div><pre id="cb"></pre></div></section>
<section id="eps"><h2 class="sh"><b>4</b>Endpoints</h2><p class="sub">Tap an endpoint to open it. Each one has a live <b>Try it</b> box that uses your key.</p><div id="el"></div>
<div class="card"><h3 style="margin:0 0 6px">Easy mode for reseller panels</h3><p class="sub" style="margin-bottom:10px">Panels that want one URL plus a key field (for example Goatsell): put <code id="b2"></code> in the URL field and your key in the API Key field. The panel must send the key as a header. <code>GET</code> or <code>POST</code> with an <code>action</code> parameter:</p>
<div class="tw"><table><tr><th>action</th><th>Aliases</th><th>Parameters</th></tr><tr><td>products</td><td>services, list, stock, items</td><td>none</td></tr><tr><td>balance</td><td>profile, me</td><td>none</td></tr><tr><td>buy</td><td>create_order, purchase, add</td><td>product_id, quantity, customer_ref, idempotency_key</td></tr><tr><td>order</td><td>status, get_order, check</td><td>order_id</td></tr><tr><td>orders</td><td>history</td><td>limit, cursor</td></tr><tr><td>health</td><td></td><td>none (no key)</td></tr></table></div></div></section>
<section id="errors"><h2 class="sh"><b>5</b>Errors</h2><p class="sub">Always the same shape. Branch on <code>error</code>, it never changes.</p>
<div class="card"><pre id="ej"></pre><div class="tw" style="margin-top:14px"><table id="et"><tr><th>HTTP</th><th>Code</th><th>What it means</th></tr></table></div></div></section>
<section id="safe"><h2 class="sh"><b>6</b>Safe ordering &amp; retries</h2><p class="sub">Networks fail. Make sure a retry can never buy twice.</p>
<div class="card"><p style="margin-top:0">Send a unique <code>Idempotency-Key</code> header (or <code>idempotency_key</code> field) with every order. Retry with the same key and you get the original order back with <code>"replayed": true</code>. You are <b>not charged twice</b>.</p>
<pre><i class="n"># First call → 201 Created, wallet charged</i>
curl -X POST "<span class="u"></span>/orders" -H "Authorization: Bearer YOUR_API_KEY" \
  -H "Idempotency-Key: order-1001" -H "Content-Type: application/json" \
  -d '{"product_id":1,"quantity":1}'

<i class="n"># Same call again (timeout, retry, double click) → same order, NOT charged</i></pre>
<div class="note"><span>♻️</span><div>Reuse the key only with exactly the same product, quantity and customer ref. Different details give <code>409 idempotency_key_reused</code>.</div></div>
<div class="note"><span>⏱️</span><div><b>Rate limit:</b> 90 requests per minute per key (120 per IP). Over the limit you get <code>429 rate_limit_exceeded</code>, so wait a moment and retry.</div></div>
<div class="note"><span>📄</span><div><b>Order history</b> returns 50 orders by default (<code>limit</code> 1–100). While <code>has_more</code> is true, pass <code>next_cursor</code> back as <code>cursor</code>.</div></div></div></section>
<section id="otp"><h2 class="sh"><b>7</b>Made-to-order OTP flow</h2><p class="sub">For products where the seller delivers the OTP by hand.</p>
<div class="card"><ol class="o"><li>The seller taps <b>I’m Online</b> in the admin panel (Resellers API). If the page stops heartbeating for 3 minutes, the seller counts as offline.</li><li>Your bot calls <code>GET /seller-status</code> and shows “Request OTP” only when <code>online</code> is true.</li><li>When the customer taps it, call <code>POST /orders/{id}/request-otp</code>. Offline gives <code>409 seller_offline</code>.</li><li>Poll <code>GET /orders/{id}</code>. At <code>otp_ready</code>, send the <code>otp</code> field to that customer.</li><li>At <code>completed</code>, send <code>profile</code> and <code>pin</code> to the same customer.</li></ol>
<div class="chips"><code>processing</code><code>otp_requested</code><code>otp_ready</code><code>completed</code></div>
<div class="note w"><span>🔐</span><div>OTP and PIN are sensitive. Match them to your own customer mapping, never log them or post them in public channels.</div></div></div></section>
<section id="calc"><h2 class="sh"><b>8</b>Profit calculator</h2><p class="sub">You pay the Digital Store price, you sell at your own price. Play with the numbers.</p>
<div class="card cal-w"><div class="cal"><div><label>Your cost (store price)</label><input id="c1" type="number" step="0.01" value="1.00"></div><div><label>Your selling price</label><input id="c2" type="number" step="0.01" value="1.50"></div><div><label>Orders / month</label><input id="c3" type="number" value="200"></div></div>
<div class="res"><div><b id="r1">$0.50</b><span>profit per sale</span></div><div><b id="r2">33.3%</b><span>margin</span></div><div><b id="r3">$100.00</b><span>profit per month</span></div></div>
<p class="sub" style="margin:12px 0 0;font-size:12.5px">Payment-gateway or marketplace fees on your side are not included.</p></div></section>
<section id="good"><h2 class="sh"><b>9</b>Good practice</h2><p class="sub" style="margin-bottom:14px"> </p>
<div class="gp"><div class="step"><i>🛡️</i><h3>Check before you sell</h3><p>Call <code>GET /products</code> or <code>GET /balance</code> before taking your customer’s money. Stock is shared and can drop at any time.</p></div>
<div class="step"><i>♻️</i><h3>Always send an idempotency key</h3><p>One per customer order. Retries become safe and a timeout never double charges.</p></div>
<div class="step"><i>🐢</i><h3>Back off on 429</h3><p>Wait a moment and try again. Don’t hammer the API.</p></div>
<div class="step"><i>💾</i><h3>Store the codes</h3><p>Save <code>items</code> on your side right away, then deliver. You can re-read any order later.</p></div>
<div class="step"><i>⚡</i><h3>Cache products briefly</h3><p>Stock changes with every sale, so cache <code>products</code> for a few seconds only.</p></div>
<div class="step"><i>🔒</i><h3>Keep the key on your server</h3><p>Never in a website, app or public repo. Use https:// and the full path in panels.</p></div></div></section>
</main></div></div>
<footer>© Digital Store · Get Digital. Get Better!<br>Reseller API v1 · Keep your key private</footer>
<script>
const O=location.origin,B=O+'/api/v1',$=id=>document.getElementById(id);
function cp(t,b){const d=()=>{if(b){const o=b.textContent;b.textContent='Copied ✓';setTimeout(()=>b.textContent=o,1300)}};if(navigator.clipboard&&navigator.clipboard.writeText)navigator.clipboard.writeText(t).then(d,()=>prompt('Copy this:',t));else prompt('Copy this:',t)}
$('base').textContent=B+'/index.php';$('b2').textContent=B+'/index.php';$('k').value=sessionStorage.getItem('dskey')||'';
document.querySelectorAll('.u').forEach(e=>e.textContent=B);
const hl=s=>s.replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/("(?:[^"\\]|\\.)*")(\s*:)?|\b(true|false|null)\b|(-?\d+\.?\d*)/g,(m,a,c,b,n)=>a?(c?`<i class=k>${a}</i>${c}`:`<i class=s>${a}</i>`):b?`<i class=b>${b}</i>`:`<i class=n>${n}</i>`);
const J=o=>JSON.stringify(o,null,2);
const ord={id:'RSL-1A2B3C4D5E6F',product_id:1,product_name:'Netflix',quantity:2,unit_price:2.0,amount:4.0,status:'paid',items:['a@x:1','b@x:2'],customer_ref:'buyer-55',created_at:'2026-12-15T12:27:20+00:00'};
const E=[
{m:'GET',p:'/health',t:'Server check',a:0,d:'Public service check. No key needed.',r:{ok:true}},
{m:'GET',p:'/balance',t:'Wallet balance',d:'Checks that your key works and returns your wallet balance. A good first call.',r:{ok:true,reseller_id:1,balance:10.0}},
{m:'GET',p:'/products',t:'List products',d:'Active products with your price (discount already applied) and live stock. Only auto (instant delivery) products can be bought through the API. Cache for a few seconds.',r:{ok:true,currency:'shop_balance_units',products:[{id:1,name:'Netflix',category:'Streaming',kind:'auto',price:2.0,original_price:2.5,discount_percent:20,stock:3,available:true,price_tiers:[{min_qty:10,price:1.8}]}]}},
{m:'POST',p:'/orders',t:'Place an order',b:{product_id:1,quantity:1,customer_ref:'buyer-55'},d:'Buys from your wallet and returns the codes in items. Max quantity 20. Send an Idempotency-Key header. Careful: Try it places a real order and charges your wallet.',r:{ok:true,order:ord,balance:6.0}},
{m:'GET',p:'/orders',q:'?limit=5',t:'Order history',d:'Newest first. Pass next_cursor as cursor while has_more is true.',r:{ok:true,orders:[ord],next_cursor:null,has_more:false}},
{m:'GET',p:'/orders/{id}',t:'Read one order',d:'One order with its delivered items. For made-to-order products it also shows otp, profile and pin when ready.',r:{ok:true,order:ord}},
{m:'GET',p:'/seller-status',t:'Seller online?',d:'Shows whether the seller is online for made-to-order OTP requests.',r:{ok:true,online:true,status:'online',message:'Seller online — OTP requests may be submitted'}},
{m:'POST',p:'/orders/{id}/request-otp',t:'Request OTP',d:'Asks the seller for the OTP of a made-to-order. 409 seller_offline if the seller is offline.',r:{ok:true,order:{id:'RSL-1A2B3C4D5E6F',status:'otp_requested'},message:'OTP request sent to seller queue'}}];
$('el').innerHTML=E.map((e,i)=>`<div class="ep" id="e${i}"><button class="eh" onclick="this.parentNode.classList.toggle('open')"><span class="m ${e.m}">${e.m}</span><span class="pth">/api/v1${e.p}</span><span class="ds">${e.t}</span><span class="ch">⌄</span></button><div class="eb2"><p>${e.d}</p><h5>EXAMPLE RESPONSE</h5><pre>${hl(J(e.r))}</pre><h5>TRY IT</h5><div class="try">${e.p.includes('{id}')?`<input id="i${i}" placeholder="Order id, e.g. RSL-1A2B3C4D5E6F">`:''}${e.b?`<textarea id="b${i}">${J(e.b)}</textarea>`:''}<button class="btn" onclick="send(${i})">Send request</button><div class="out" id="o${i}"></div></div></div></div>`).join('');
async function send(i){const e=E[i],o=$('o'+i);let p=e.p;if(p.includes('{id}')){const v=$('i'+i).value.trim();if(!v){o.textContent='Enter the order id first.';return}p=p.replace('{id}',encodeURIComponent(v))}
const key=sessionStorage.getItem('dskey')||'';if(e.a!==0&&!key){o.textContent='Add your API key in section 2 first.';return}
const h={Accept:'application/json'},init={method:e.m,headers:h};if(e.a!==0)h.Authorization='Bearer '+key;if(e.b){h['Content-Type']='application/json';h['Idempotency-Key']='try-'+Date.now();init.body=$('b'+i).value}
o.textContent='Sending…';try{const r=await fetch(B+p+(e.q||''),init),t=await r.text();let x=t;try{x=J(JSON.parse(t))}catch(_){}o.textContent='HTTP '+r.status+'\n'+x}catch(err){o.textContent='Could not connect: '+err.message}}
const A={products:{t:'List products',m:'GET',p:'/products'},balance:{t:'Check balance',m:'GET',p:'/balance'},buy:{t:'Buy (place order)',m:'POST',p:'/orders',b:{product_id:1,quantity:1,customer_ref:'buyer-55'}},order:{t:'Order status',m:'GET',p:'/orders/ORDER_ID'},orders:{t:'Order history',m:'GET',p:'/orders?limit=50'}};
const L={curl:'cURL',py:'Python',js:'Node.js',php:'PHP'};let ca='buy',cl='curl';
function gen(a,l){const x=A[a],u=B+x.p,bj=x.b?J(x.b):'',post=!!x.b;
if(l=='curl')return `curl ${post?'-X POST ':''}"${u}" \\\n  -H "Authorization: Bearer YOUR_API_KEY"`+(post?` \\\n  -H "Idempotency-Key: order-1001" \\\n  -H "Content-Type: application/json" \\\n  -d '${bj}'`:'');
if(l=='py')return `import requests\n\nH = {"Authorization": "Bearer YOUR_API_KEY"${post?', "Idempotency-Key": "order-1001"':''}}\nr = requests.${post?'post':'get'}("${u}", headers=H${post?', json='+JSON.stringify(x.b):''})\nprint(r.status_code, r.json())`;
if(l=='js')return `const r = await fetch("${u}", {\n  method: "${x.m}",\n  headers: {\n    "Authorization": "Bearer YOUR_API_KEY"${post?',\n    "Idempotency-Key": "order-1001",\n    "Content-Type": "application/json"':''}\n  }${post?',\n  body: JSON.stringify('+JSON.stringify(x.b)+')':''}\n});\nconsole.log(r.status, await r.json());`;
return `<?php\n$ch = curl_init("${u}");\ncurl_setopt_array($ch, [\n  CURLOPT_RETURNTRANSFER => true,${post?'\n  CURLOPT_POST => true,\n  CURLOPT_POSTFIELDS => json_encode('+JSON.stringify(x.b)+'),':''}\n  CURLOPT_HTTPHEADER => [\n    "Authorization: Bearer YOUR_API_KEY"${post?',\n    "Idempotency-Key: order-1001",\n    "Content-Type: application/json"':''}\n  ],\n]);\necho curl_exec($ch);`}
function drawC(){$('at').innerHTML=Object.keys(A).map(k=>`<button class="${k==ca?'on':''}" onclick="ca='${k}';drawC()">${A[k].t}</button>`).join('');$('lt').innerHTML=Object.keys(L).map(k=>`<button class="${k==cl?'on':''}" onclick="cl='${k}';drawC()">${L[k]}</button>`).join('');$('cb').textContent=gen(ca,cl)}
$('cc').onclick=function(){cp($('cb').textContent,this)};drawC();
$('ej').innerHTML=hl(J({ok:false,error:'insufficient_balance',required:4.0,balance:1.5}));
const ER=[[400,'product_id_and_quantity_must_be_integers','Bad input.'],[400,'quantity_must_be_between_1_and_20','Quantity out of range.'],[400,'unknown_action','Wrong action in easy mode.'],[400,'invalid_cursor / invalid_limit','Bad order-history pagination values.'],[401,'missing_api_key','No key in an Authorization or X-API-Key header.'],[401,'invalid_api_key','Wrong or inactive key.'],[402,'insufficient_balance','Wallet too low. Reply has required and balance.'],[403,'reseller_disabled','Your access is disabled. Contact support.'],[404,'product_not_found / order_not_found','No such product or order (or it is not yours).'],[405,'method_not_allowed','Wrong HTTP method.'],[409,'insufficient_stock','Not enough stock.'],[409,'manual_products_not_supported_by_api','Product is not instant delivery.'],[409,'idempotency_key_reused','Same key used with different order details.'],[409,'seller_offline','Seller is offline, OTP cannot be requested.'],[409,'order_not_waiting_for_otp','Order is not in a state that accepts an OTP request.'],[429,'rate_limit_exceeded','Too many requests. Wait a moment and retry.'],[500,'server_error','Try again. Contact support if it continues.']];
$('et').insertAdjacentHTML('beforeend',ER.map(r=>`<tr><td><span class="h ${r[0]>=500?'e5':r[0]>=400?'e4':''}">${r[0]}</span></td><td>${r[1]}</td><td>${r[2]}</td></tr>`).join(''));
function calc(){const c=+$('c1').value||0,s=+$('c2').value||0,n=+$('c3').value||0,p=s-c;$('r1').textContent='$'+p.toFixed(2);$('r2').textContent=(s>0?p/s*100:0).toFixed(1)+'%';$('r3').textContent='$'+(p*n).toFixed(2)}
['c1','c2','c3'].forEach(i=>$(i).oninput=calc);
const S=[['START',[['start','Quick start'],['auth','Authentication'],['code','Code examples']]],['REFERENCE',[['eps','Endpoints'],['errors','Errors'],['safe','Safe ordering'],['otp','OTP flow']]],['EXTRAS',[['calc','Profit calculator'],['good','Good practice']]]];
$('side').innerHTML=S.map(g=>`<h6>${g[0]}</h6>`+g[1].map(l=>`<a href="#${l[0]}" data-s="${l[0]}">${l[1]}</a>`).join('')).join('');
const io=new IntersectionObserver(es=>es.forEach(e=>{if(e.isIntersecting){document.querySelectorAll('.side a').forEach(a=>a.classList.toggle('on',a.dataset.s==e.target.id))}}),{rootMargin:'-20% 0px -70% 0px'});
document.querySelectorAll('main section').forEach(s=>io.observe(s));
</script></body></html>
"""
    html = html.replace("BASE_URL", base)
    return html, 200, {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}

