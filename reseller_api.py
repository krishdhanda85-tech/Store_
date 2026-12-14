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
    CREATE TABLE IF NOT EXISTS reseller_price_rules (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      reseller_id INTEGER NOT NULL DEFAULT 0,      -- 0 = all resellers
      product_id INTEGER NOT NULL,
      mode TEXT NOT NULL DEFAULT 'percent',        -- 'percent' (off shop price) or 'fixed' (exact unit price)
      value REAL NOT NULL,
      min_qty INTEGER NOT NULL DEFAULT 1,          -- rule applies when order quantity >= min_qty
      active INTEGER NOT NULL DEFAULT 1,
      note TEXT,
      created_at TEXT NOT NULL,
      UNIQUE(reseller_id, product_id, min_qty)
    );
    CREATE INDEX IF NOT EXISTS idx_rpr_product ON reseller_price_rules(product_id, active);
    CREATE TABLE IF NOT EXISTS reseller_hidden_products (
      reseller_id INTEGER NOT NULL DEFAULT 0,      -- 0 = hidden from all resellers
      product_id INTEGER NOT NULL,
      created_at TEXT NOT NULL,
      PRIMARY KEY(reseller_id, product_id)
    );
    """)
    rule_cols = [r[1] for r in c.execute("PRAGMA table_info(reseller_price_rules)").fetchall()]
    if "valid_until" not in rule_cols:   # optional last day (YYYY-MM-DD) of a discount rule
        c.execute("ALTER TABLE reseller_price_rules ADD COLUMN valid_until TEXT")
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



# ---------------------------------------------------------------------------
# Per-product reseller pricing
# Priority: rule for this reseller+product  >  rule for ALL resellers+product  >  reseller's global discount %.
# Several rules can exist for one product (different min_qty = bulk tiers); the highest min_qty that the
# order quantity reaches wins. 'percent' = % off the shop price, 'fixed' = exact unit price.
# ---------------------------------------------------------------------------
def _rule_price(base, mode, value):
    base = float(base)
    value = float(value)
    if mode == "fixed":
        return round(max(0.01, value), 2)
    return round(base * (1 - max(0.0, min(90.0, value)) / 100), 2)


def _rules_for(c, reseller_id, pid):
    try:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        return c.execute("SELECT reseller_id,mode,value,min_qty FROM reseller_price_rules "
                         "WHERE active=1 AND product_id=? AND reseller_id IN (?,0) "
                         "AND (valid_until IS NULL OR valid_until='' OR valid_until>=?) ORDER BY min_qty",
                         (int(pid), int(reseller_id), today)).fetchall()
    except sqlite3.OperationalError:      # table not created yet
        return []



def hidden_ids(c, reseller_id):
    """Product ids this reseller must not see or buy (hidden for them or for everybody)."""
    try:
        return {int(r[0]) for r in c.execute("SELECT product_id FROM reseller_hidden_products WHERE reseller_id IN (?,0)",
                                             (int(reseller_id),)).fetchall()}
    except sqlite3.OperationalError:
        return set()


def unit_price(c, reseller_id, pid, base, global_discount, qty=1):
    """Return the unit price this reseller pays for `qty` pieces of product `pid`."""
    base = float(base)
    rules = _rules_for(c, reseller_id, pid)
    for owner in (int(reseller_id), 0):                     # specific reseller first, then everybody
        best = None
        for r in rules:
            if int(r["reseller_id"]) == owner and int(r["min_qty"] or 1) <= int(qty):
                best = r                                     # rows are ordered by min_qty -> keep the highest reached
        if best is not None:
            return _rule_price(base, best["mode"], best["value"])
    gd = max(0.0, min(90.0, float(global_discount or 0)))
    return round(base * (1 - gd / 100), 2)


def price_tiers(c, reseller_id, pid, base, global_discount):
    """List of {min_qty, price} for the products API (min_qty 1 first)."""
    rules = _rules_for(c, reseller_id, pid)
    qtys = sorted({int(r["min_qty"] or 1) for r in rules} | {1})
    out, last = [], None
    for q in qtys:
        pr = unit_price(c, reseller_id, pid, base, global_discount, q)
        if pr != last:
            out.append({"min_qty": q, "price": pr}); last = pr
    return out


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


PUBLIC_PATHS = {"/api/v1/health", "/api/docs", "/api", "/api/"}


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
    return jsonify({"ok": True, "reseller_id": g.reseller["id"], "balance": round(bal, 2)})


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
    discount = max(0.0, min(90.0, float(g.reseller.get("price_discount") or 0)))
    rid = int(g.reseller["id"])
    hidden = hidden_ids(c, rid)
    out = []
    for r in rows:
        if int(r["id"]) in hidden:
            continue
        stock = int(r["local_stock"] or 0) + provider_stock.get(int(r["id"]), 0)
        is_auto = str(r["kind"] or "").lower() in ("auto", "automatic")
        oos_mto = OOS_MTO and is_auto and stock <= 0      # sold out -> you make it by hand
        is_manual = (not is_auto) or oos_mto
        unit = unit_price(c, rid, r["id"], r["price"], discount, 1)
        tiers = price_tiers(c, rid, r["id"], r["price"], discount)
        base_price = round(float(r["price"]), 2)
        off = round((1 - unit / base_price) * 100, 1) if base_price > 0 and unit < base_price else 0
        out.append({"id": r["id"], "name": r["name"], "description": r["description"],
                    "category": r["category"], "kind": r["kind"], "price": unit,
                    "original_price": base_price, "discount_percent": off,
                    "price_tiers": tiers,
                    # Many reseller bots/panels treat stock <= 0 (including -1) as OUT OF STOCK,
                    # so made-to-order products report a positive number. Change with env MTO_STOCK.
                    "stock": (MTO_STOCK if is_manual else stock), "available": (True if is_manual else bool(stock > 0)),
                    "made_to_order": is_manual,
                    "stock_note": ("made_to_order" if is_manual else None)})
    c.close()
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
    blocked = pid in hidden_ids(c, g.reseller["id"])
    c.close()
    if not product or blocked:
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
        unit = unit_price(c, reseller["id"], pid, product["price"], reseller["price_discount"], qty)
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
                        _pc = connect()
                        try:
                            unit_check = unit_price(_pc, g.reseller["id"], pid, p_row["price"], g.reseller.get("price_discount"), qty)
                        finally:
                            _pc.close()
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
    unit = unit_price(c, reseller["id"], pid, product["price"], reseller["price_discount"], qty)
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


@api.get("/api/docs")
@api.get("/api")
def docs():
    base = request.url_root.rstrip("/")
    html = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#101827"><title>Reseller API · Developer Portal</title>
<style>
:root{color-scheme:dark;--bg:#0b1020;--panel:#121a2d;--panel2:#172238;--line:#27344e;--ink:#edf3ff;--muted:#a4b2cb;--accent:#70e1c2;--blue:#8ab4ff;--danger:#ff9a9a}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(ellipse at 15% 0%,#183d4c 0,transparent 35%),var(--bg);color:var(--ink);font:15px/1.65 Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
a{color:var(--accent)}.wrap{max-width:1080px;margin:auto;padding:28px 18px 70px}.nav{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:36px}.brand{display:flex;align-items:center;gap:10px;font-weight:800;font-size:17px}.logo{display:grid;place-items:center;width:38px;height:38px;border-radius:12px;background:linear-gradient(135deg,#70e1c2,#6da7ff);color:#071521;font-weight:900}.pill{border:1px solid #31574f;background:#15372f;color:var(--accent);padding:5px 10px;border-radius:999px;font-size:12px;font-weight:800}.hero{padding:30px;border:1px solid var(--line);border-radius:24px;background:linear-gradient(135deg,#15283a,#121a2d 60%);box-shadow:0 18px 60px #0002}.eyebrow{color:var(--accent);font-size:12px;font-weight:900;letter-spacing:.14em;text-transform:uppercase}.hero h1{font-size:clamp(30px,5vw,48px);line-height:1.1;letter-spacing:-.04em;margin:10px 0}.hero p{max-width:690px;color:var(--muted);margin:0 0 22px}.url{display:flex;align-items:center;gap:10px;padding:12px 14px;border:1px solid var(--line);border-radius:12px;background:#090f1b;flex-wrap:wrap}.url code{flex:1;min-width:220px;overflow-wrap:anywhere;color:#c9f7eb}.btn{border:0;border-radius:10px;padding:10px 14px;background:var(--accent);color:#071521;font-weight:900;cursor:pointer}.btn.secondary{background:#273650;color:var(--ink);border:1px solid #3a4a65}.grid{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;margin-top:18px}.card{background:var(--panel);border:1px solid var(--line);border-radius:18px;padding:22px;min-width:0}.card h2{font-size:19px;margin:0 0 8px;letter-spacing:-.02em}.muted{color:var(--muted)}.method{display:inline-block;font-size:11px;font-weight:900;letter-spacing:.04em;padding:3px 7px;border-radius:6px;background:#183f38;color:var(--accent);margin-right:8px}.endpoint{padding:12px 0;border-bottom:1px solid var(--line)}.endpoint:last-child{border-bottom:0}.endpoint code{overflow-wrap:anywhere}.field{display:grid;gap:7px;margin:12px 0}.field label{font-size:13px;color:var(--muted);font-weight:700}.field input,.field select{width:100%;padding:12px;border-radius:10px;border:1px solid #34425b;background:#0a1120;color:var(--ink);font:inherit}.actions{display:flex;gap:9px;flex-wrap:wrap;margin-top:12px}.result{white-space:pre-wrap;overflow-wrap:anywhere;background:#080d18;border:1px solid var(--line);border-radius:12px;padding:13px;min-height:60px;margin-top:12px;font:13px/1.6 ui-monospace,SFMono-Regular,monospace;color:#c9f7eb}.warning{border-left:3px solid #e5bd6c;background:#282416;padding:12px 14px;border-radius:8px;color:#e9d9a7;font-size:13px;margin-top:14px}table{border-collapse:collapse;width:100%;font-size:13px}td,th{text-align:left;padding:10px 8px;border-bottom:1px solid var(--line);vertical-align:top}th{color:var(--muted)}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#080d18;padding:14px;border-radius:12px;border:1px solid var(--line);font-size:12px}footer{margin-top:28px;color:var(--muted);font-size:12px;text-align:center}@media(max-width:720px){.grid{grid-template-columns:1fr}.hero{padding:22px}.wrap{padding:18px 12px 45px}.nav{margin-bottom:20px}.url{align-items:stretch}.url .btn{width:100%}}
</style></head><body><div class="wrap">
<header class="nav"><div class="brand"><span class="logo">API</span><span>Reseller Developer Portal</span></div><span class="pill">v1 · JSON</span></header>
<section class="hero"><div class="eyebrow">Connect your store</div><h1>One API. Your reseller workflow.</h1><p>Check live products and stock, view your wallet balance, place orders, and retrieve delivery details from your own bot or website.</p>
<div class="url"><code id="baseUrl">BASE_URL/api/v1/index.php</code><button class="btn" onclick="copyBase()">Copy endpoint</button></div>
<div class="warning">Keep your API key private. Use only the <b>Authorization: Bearer</b> or <b>X-API-Key</b> header. URL and body keys are rejected.</div></section>
<div class="grid">
<section class="card"><h2>Quick connection test</h2><p class="muted">Paste your API key here. The test sends it in a header, not in the URL.</p>
<div class="field"><label for="apiKey">API key</label><input id="apiKey" type="password" autocomplete="off" placeholder="rs_live_…"></div>
<div class="field"><label for="action">Test action</label><select id="action"><option value="balance">Wallet balance</option><option value="products">Products & stock</option><option value="orders">Recent orders</option></select></div>
<div class="actions"><button class="btn" onclick="testApi()">Test API</button><button class="btn secondary" onclick="document.getElementById('apiKey').value='';document.getElementById('result').textContent='Result will appear here.'">Clear key</button></div><div id="result" class="result">Result will appear here.</div></section>
<section class="card"><h2>Authentication</h2><p class="muted">Use one of these methods. Send the key only in an Authorization or X-API-Key header; URL/body key authentication is disabled.</p>
<div class="endpoint"><span class="method">HEADER</span><code>Authorization: Bearer YOUR_KEY</code></div><div class="endpoint"><span class="method">HEADER</span><code>X-API-Key: YOUR_KEY</code></div>
<p class="muted">If you see <code>missing_api_key</code>, include the key in an Authorization or X-API-Key header. Query-string keys are not accepted.</p></section>
<section class="card"><h2>Endpoints</h2>
<div class="endpoint"><span class="method">GET</span><code>/api/v1/health</code><div class="muted">Public service check; no key needed.</div></div>
<div class="endpoint"><span class="method">GET</span><code>/api/v1/products</code><div class="muted">Product list, reseller prices, and available stock.</div></div>
<div class="endpoint"><span class="method">GET</span><code>/api/v1/balance</code><div class="muted">Your current wallet balance.</div></div>
<div class="endpoint"><span class="method">POST</span><code>/api/v1/orders</code><div class="muted">Create an order; send product_id and quantity as JSON.</div></div>
<div class="endpoint"><span class="method">GET</span><code>/api/v1/orders</code><div class="muted">Your latest orders.</div></div>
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
<tr><td><code>orders</code></td><td>history</td><td>none</td><td>Your last 100 orders</td></tr>
<tr><td><code>health</code></td><td></td><td>none</td><td>Server check (no key needed)</td></tr></table></section>
<section class="card"><h2>Products response</h2><pre>{
  "ok": true,
  "currency": "shop_balance_units",
  "products": [
    {"id": 1, "name": "Netflix", "description": "...", "category": "...",
     "kind": "auto", "price": 2.0, "stock": 3, "available": true}
  ]
}</pre><p class="muted"><code>price</code> is your price (your discount already applied). Instant-delivery (<code>auto</code>) products can be bought through the API.</p></section>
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
<section class="card"><h2>Errors</h2><p class="muted">Always <code>{"ok": false, "error": "code"}</code>.</p>
<table><tr><th>HTTP</th><th>error</th><th>Meaning</th></tr>
<tr><td>400</td><td>product_id_and_quantity_must_be_integers</td><td>Bad input</td></tr>
<tr><td>400</td><td>quantity_must_be_between_1_and_20</td><td>Quantity out of range</td></tr>
<tr><td>400</td><td>unknown_action</td><td>Wrong action</td></tr>
<tr><td>401</td><td>missing_api_key / invalid_api_key</td><td>No key or wrong key</td></tr>
<tr><td>402</td><td>insufficient_balance</td><td>Wallet too low (reply has required and balance)</td></tr>
<tr><td>403</td><td>reseller_disabled</td><td>Access disabled, contact support</td></tr>
<tr><td>404</td><td>product_not_found / order_not_found / not_found</td><td>Not found or wrong URL</td></tr>
<tr><td>405</td><td>method_not_allowed</td><td>Wrong HTTP method</td></tr>
<tr><td>409</td><td>insufficient_stock</td><td>Not enough stock</td></tr>
<tr><td>409</td><td>manual_products_not_supported_by_api</td><td>Product is not instant-delivery</td></tr>
<tr><td>500</td><td>server_error</td><td>Retry; contact support if it continues</td></tr></table></section>
<section class="card"><h2>Code examples</h2><p class="muted">curl</p><pre>curl "BASE_URL/api/v1/index.php?action=products" \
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
<section class="card"><h2>Tips</h2><ul class="muted"><li>Check <code>balance</code> before big orders.</li><li>Cache <code>products</code> only briefly; stock changes with every sale.</li><li>Always send an idempotency key on <code>buy</code>.</li><li>Use <code>https://</code> and the full path <code>/api/v1/index.php</code> in reseller panels (not only the domain).</li></ul></section>
</div><footer>Reseller API · Keep keys private · Use an idempotency key when creating orders to avoid duplicate charges.</footer></div>
<script>
const base = location.origin;
document.getElementById('baseUrl').textContent = base + '/api/v1/index.php';
document.getElementById('panelUrl').textContent = base + '/api/v1/index.php';
function copyText(t){if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(t).then(()=>{}).catch(()=>prompt('Copy this:',t));}else prompt('Copy this:',t)}
function copyBase(){copyText(base+'/api/v1/index.php')} function copyPanel(){copyText(base+'/api/v1/index.php')}
async function testApi(){const key=document.getElementById('apiKey').value.trim();const action=document.getElementById('action').value;const out=document.getElementById('result');if(!key){out.textContent='Enter your API key first.';return}out.textContent='Connecting…';try{const r=await fetch(base+'/api/v1/index.php?action='+encodeURIComponent(action),{headers:{'Authorization':'Bearer '+key,'Accept':'application/json'}});const body=await r.text();let pretty=body;try{pretty=JSON.stringify(JSON.parse(body),null,2)}catch(e){}out.textContent='HTTP '+r.status+'
'+pretty}catch(e){out.textContent='Could not connect. Check the deployed web service and endpoint. '+e.message}}
</script></body></html>"""
    html = html.replace("BASE_URL", base)
    return html, 200, {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}

