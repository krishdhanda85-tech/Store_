"""Admin hardening helpers (used by web.py and cdk_portal.py).

* client_ip()        - real visitor IP that a visitor cannot fake with their own X-Forwarded-For header
* send_owner()       - Telegram message to the shop owner (alerts)
* 2FA                - after the correct ADMIN_PASSWORD the bot sends a 6-digit code to OWNER_ID;
                       the code is kept ONLY on the server (never inside the browser cookie)
* same_origin_ok()   - blocks cross-site POSTs (CSRF) without touching any template

Railway variables used: BOT_TOKEN, OWNER_ID (already set), optional ADMIN_2FA=0 (emergency switch off),
TRUSTED_PROXIES (default 1 = one proxy in front of the app).
"""
import hashlib
import hmac
import logging
import os
import secrets
import threading
import time
from datetime import datetime, timedelta
from urllib.parse import urlparse

log = logging.getLogger("adminsec")

TRUSTED_PROXIES = int(os.getenv("TRUSTED_PROXIES", "1") or 0)
CODE_TTL = 300            # seconds a login code stays valid
CODE_TRIES = 5            # wrong codes allowed per login code
ALERT_GAP = 30            # seconds between two "failed login" alerts

_lock = threading.Lock()
_chal = {}                # challenge id -> {tid, hash, salt, exp, tries}
_last_fail_alert = [0.0]


# ------------------------------------------------------------------ client ip
def client_ip(req):
    """The proxy in front of us APPENDS the real client address to X-Forwarded-For, so we count from the
    right.  Anything a visitor writes themselves sits further left and is ignored."""
    parts = [p.strip() for p in (req.headers.get("X-Forwarded-For") or "").split(",") if p.strip()]
    if parts and TRUSTED_PROXIES > 0:
        return parts[max(len(parts) - TRUSTED_PROXIES, 0)]
    return req.remote_addr or ""


# ------------------------------------------------------------------ telegram
def _owner_target():
    token = os.getenv("BOT_TOKEN", "")
    try:
        owner = int(os.getenv("OWNER_ID", "0") or 0)
    except ValueError:
        owner = 0
    if not (token and owner):
        try:
            import tenancy
            t = tenancy.get_tenant(tenancy.MAIN_ID)
            token = token or getattr(t, "bot_token", "") or ""
            owner = owner or int(getattr(t, "owner_id", 0) or 0)
        except Exception:
            pass
    return token, owner


def _post(token, owner, text):
    import requests
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": owner, "text": text}, timeout=8)
    return r.ok


def send_owner(text, wait=False):
    """Telegram message to the owner.  wait=False: fire and forget.  wait=True: returns True/False."""
    token, owner = _owner_target()
    if not (token and owner):
        return False
    if wait:
        try:
            return _post(token, owner, text)
        except Exception as e:
            log.warning("owner message failed: %s", type(e).__name__)
            return False

    def _go():
        try:
            _post(token, owner, text)
        except Exception:
            pass
    threading.Thread(target=_go, daemon=True).start()
    return True


def _ist_now():
    return (datetime.utcnow() + timedelta(hours=5, minutes=30)).strftime("%d %b %Y, %I:%M %p") + " IST"


def alert_login_ok(ip):
    send_owner(f"✅ Admin panel login\nTime: {_ist_now()}\nIP: {ip}\nNot you? Change ADMIN_PASSWORD and SECRET_KEY now.")


def alert_login_failed(ip, count):
    now = time.time()
    with _lock:
        if now - _last_fail_alert[0] < ALERT_GAP:
            return
        _last_fail_alert[0] = now
    send_owner(f"⚠️ Wrong admin password\nTime: {_ist_now()}\nIP: {ip}\nAttempts from this IP: {count}")


# ------------------------------------------------------------------ 2FA
def twofa_enabled():
    if os.getenv("ADMIN_2FA", "1").strip() == "0":
        return False
    token, owner = _owner_target()
    return bool(token and owner)


def _h(code, salt):
    return hashlib.sha256((salt + ":" + code).encode()).hexdigest()


def start_challenge(tid, ip):
    """Create a login code and send it.  Returns (challenge_id, sent_ok)."""
    code = f"{secrets.randbelow(10 ** 6):06d}"
    salt = secrets.token_hex(8)
    cid = secrets.token_urlsafe(24)
    now = time.time()
    with _lock:
        for k in [k for k, v in _chal.items() if v["exp"] < now]:
            _chal.pop(k, None)
        if len(_chal) > 200:                      # flood guard
            _chal.clear()
        _chal[cid] = {"tid": tid, "salt": salt, "hash": _h(code, salt), "exp": now + CODE_TTL, "tries": 0}
    ok = send_owner(f"🔐 Admin login code: {code}\nValid for 5 minutes.\nIP: {ip}\n"
                    "If this was not you, someone knows your password - change it now.", wait=True)
    if not ok:
        with _lock:
            _chal.pop(cid, None)
    return cid, ok


def check_challenge(cid, code):
    """-> (tid or None, error text, challenge_is_dead)"""
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    now = time.time()
    with _lock:
        c = _chal.get(cid)
        if not c or c["exp"] < now:
            _chal.pop(cid, None)
            return None, "The code expired. Sign in again.", True
        if c["tries"] >= CODE_TRIES:
            _chal.pop(cid, None)
            return None, "Too many wrong codes. Sign in again.", True
        c["tries"] += 1
        if len(code) == 6 and hmac.compare_digest(_h(code, c["salt"]), c["hash"]):
            _chal.pop(cid, None)                  # one-time
            return c["tid"], None, False
        left = CODE_TRIES - c["tries"]
        if left <= 0:
            _chal.pop(cid, None)
            return None, "Wrong code. Sign in again.", True
        return None, f"Wrong code. {left} tr{'y' if left == 1 else 'ies'} left.", False


# ------------------------------------------------------------------ csrf (same-origin)
def same_origin_ok(req):
    """Browsers always send Origin (or at least Referer) on a form POST.  If it points to another site, refuse."""
    if req.method in ("GET", "HEAD", "OPTIONS"):
        return True
    src = req.headers.get("Origin") or req.headers.get("Referer") or ""
    if not src:
        return False
    try:
        return urlparse(src).netloc.lower() == (req.host or "").lower()
    except Exception:
        return False
