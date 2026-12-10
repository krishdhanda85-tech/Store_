"""CDK (redeem key) portal for Netflix profiles.

Flow
----
1. Admin panel (/cdk-admin): add profiles (mail from "Netflix OTP" mails + profile name + passcode + slots)
   and generate 12-digit keys (each key = N days, default 30).
2. Customer opens /cdk, enters the 12-digit key.  The key is bound to a free profile:
   a profile can hold at most `slots` (default 2) ACTIVE buyers.  A slot is free again only when that buyer's
   days are over (or the admin revokes the key), so a profile is never handed to a 3rd buyer inside the window.
3. Customer sees mail + profile + passcode and a "Send OTP" button -> the assigned mailbox is read over IMAP
   (netflix_otp.fetch_netflix_mail) and the newest Netflix code/link is shown.  Only works while the key is active.

Uses the same mail list / encrypted passwords as the existing "Netflix OTP" admin page.
"""
import hashlib
import hmac
import html as _html
import os
import re
import secrets
import threading
import time
from datetime import datetime, timedelta

from flask import Blueprint, request, redirect, session, flash, url_for, render_template_string

import netflix_otp
from provider import decrypt

admin_bp = Blueprint("cdk_admin", __name__)
pub_bp = Blueprint("cdk_portal", __name__)

OTP_COOLDOWN = 8            # seconds between two OTP tries of one key
DEFAULT_DAYS = 30
DEFAULT_SLOTS = 2
DEFAULT_OTP_LIMIT = 30      # OTP reads allowed per key (only successful reads count)
SESSION_MIN = 60            # customer session length (minutes)

SCHEMA = """
CREATE TABLE IF NOT EXISTS cdk_profiles(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    mail_id INTEGER NOT NULL,
    profile TEXT NOT NULL,
    passcode TEXT NOT NULL DEFAULT '',
    slots INTEGER NOT NULL DEFAULT 2,
    active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT);
CREATE TABLE IF NOT EXISTS cdk_keys(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    code TEXT UNIQUE NOT NULL,
    days INTEGER NOT NULL DEFAULT 30,
    otp_limit INTEGER NOT NULL DEFAULT 30,
    otp_used INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'new',          -- new | used | revoked
    profile_id INTEGER,
    note TEXT,
    created_at TEXT,
    redeemed_at TEXT,
    expires_at TEXT,
    last_otp_at REAL NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS cdk_keys_profile ON cdk_keys(profile_id, status, expires_at);
"""

_fails = {}                 # ip -> [timestamps] wrong-key attempts


def _migrate(c):
    """Add the columns used for redeem tracking / one-device binding (safe to run every time)."""
    for col in ("redeem_ip TEXT", "device_hash TEXT"):
        try:
            c.execute("ALTER TABLE cdk_keys ADD COLUMN " + col)
        except Exception:
            pass


def _conn():
    c = netflix_otp._conn()            # same shop DB as the OTP mails
    c.executescript(SCHEMA)
    _migrate(c)
    return c


def _ist(utc_str):
    """'2026-12-10 16:34:00' (UTC) -> '10 Dec 2026, 10:04 PM IST'."""
    try:
        d = datetime.strptime(utc_str, "%Y-%m-%d %H:%M:%S") + timedelta(hours=5, minutes=30)
        return d.strftime("%d %b %Y, %I:%M %p") + " IST"
    except Exception:
        return utc_str or "-"


def _owner_target():
    """(bot_token, owner_chat_id) of the current shop - read in the request thread."""
    try:
        import tenancy
        t = tenancy.cur()
        token = getattr(t, "bot_token", "") or os.getenv("BOT_TOKEN", "")
        owner = getattr(t, "owner_id", 0) or int(os.getenv("OWNER_ID", "0") or 0)
    except Exception:
        token, owner = os.getenv("BOT_TOKEN", ""), int(os.getenv("OWNER_ID", "0") or 0)
    return token, owner


def _notify_admin(text):
    """Best-effort Telegram message to the shop owner; never blocks or breaks a redeem."""
    token, owner = _owner_target()
    if not (token and owner):
        return

    def _send():
        try:
            import requests
            requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                          json={"chat_id": owner, "text": text}, timeout=8)
        except Exception:
            pass
    threading.Thread(target=_send, daemon=True).start()


def _site_url():
    # CDK_URL = separate customer site for keys (e.g. https://cdk.example.com); falls back to the main site
    return (os.getenv("CDK_URL") or os.getenv("PUBLIC_URL") or os.getenv("API_BASE_URL") or "").strip().rstrip("/")


def expand_rows(c, rows, note="auto"):
    """Used at delivery time (bot buy, crypto buy, reseller API).

    Stock lines written as  CDK:30  (30 = days) are replaced by a freshly generated one-time key.
    Normal stock lines are returned unchanged.  Runs inside the caller's transaction (connection `c`)
    and never raises - on any problem the original rows are returned so a sale is never blocked.
    Returns a list of dicts {"id":..., "link":...}.
    """
    out = [{"id": r["id"], "link": r["link"]} for r in rows]
    try:
        todo = [x for x in out if re.match(r"^\s*CDK\s*:\s*\d+\s*$", x["link"] or "", re.I)]
        if not todo:
            return out
        for stmt in SCHEMA.split(";"):
            if stmt.strip():
                c.execute(stmt)
        _migrate(c)
        base = _site_url()
        for x in todo:
            days = max(1, int(re.search(r"\d+", x["link"]).group(0)))
            code = _new_code(c)
            c.execute("INSERT INTO cdk_keys(code,days,otp_limit,note,created_at) VALUES(?,?,?,?,?)",
                      (code, days, DEFAULT_OTP_LIMIT, note[:80], _now()))
            x["link"] = (f"Netflix key ({days} days): {_fmt_key(code)}\n"
                         f"Redeem here: {base + '/cdk' if base else '/cdk on our website'}\n"
                         "Key works only once - keep it private.")
    except Exception:
        return [{"id": r["id"], "link": r["link"]} for r in rows]
    return out


def _now():
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")


def _fmt_key(code):
    return f"{code[:4]}-{code[4:8]}-{code[8:]}"


def _new_code(c):
    while True:
        code = f"{secrets.randbelow(10 ** 12):012d}"
        if not c.execute("SELECT 1 FROM cdk_keys WHERE code=?", (code,)).fetchone():
            return code


def _ip():
    import adminsec
    return adminsec.client_ip(request)


def _blocked(ip):
    t = time.time()
    _fails[ip] = [x for x in _fails.get(ip, []) if t - x < 600]
    return len(_fails[ip]) >= 8


def _left_days(expires_at):
    try:
        d = datetime.strptime(expires_at, "%Y-%m-%d %H:%M:%S") - datetime.utcnow()
    except Exception:
        return -1
    return d.days + (1 if d.seconds else 0) if d.total_seconds() > 0 else -1


def _free_profile(c):
    """Active profile with the fewest ACTIVE buyers that still has a free slot (ties -> oldest)."""
    now = _now()
    best = None
    for p in c.execute("SELECT * FROM cdk_profiles WHERE active=1 ORDER BY id").fetchall():
        used = c.execute("SELECT COUNT(*) FROM cdk_keys WHERE profile_id=? AND status='used' AND expires_at>?",
                         (p["id"], now)).fetchone()[0]
        if used < p["slots"] and (best is None or used < best[1]):
            best = (p, used)
    return best[0] if best else None


# ====================================================================== customer portal
PORTAL = r"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Redeem your Netflix key</title>
<style>
:root{color-scheme:dark}*{box-sizing:border-box}
body{margin:0;background:#0b0b0f;color:#f2f2f5;font:16px/1.5 system-ui,sans-serif;display:flex;justify-content:center;padding:24px 14px}
.box{width:100%;max-width:440px}h1{font-size:22px;margin:8px 0 4px}p.m{color:#9a9aa6;margin:0 0 16px;font-size:14px}
.card{background:#16161d;border:1px solid #262633;border-radius:14px;padding:16px;margin:0 0 14px}
input{width:100%;padding:13px;border-radius:10px;border:1px solid #333344;background:#0f0f15;color:#fff;font-size:18px;letter-spacing:2px;text-align:center}
button{width:100%;margin-top:10px;padding:13px;border:0;border-radius:10px;background:#e50914;color:#fff;font-size:16px;font-weight:600}
.row{display:flex;justify-content:space-between;gap:10px;padding:9px 0;border-bottom:1px solid #22222e}.row:last-child{border:0}
.row span{color:#9a9aa6}.row b{word-break:break-all;text-align:right}
.err{background:#3a1217;border:1px solid #6b1f28;color:#ffb3ba;padding:10px 12px;border-radius:10px;margin:0 0 12px}
.ok{background:#12301d;border:1px solid #1f6b3a;color:#b6f0c7;padding:10px 12px;border-radius:10px;margin:0 0 12px}
.code{font-size:34px;letter-spacing:6px;text-align:center;font-weight:700;margin:6px 0}
a{color:#8ab4ff}small{color:#8a8a98}
</style></head><body><div class="box">
<h1>Netflix profile</h1><p class="m">Enter your 12-digit key to get your profile.</p>
{% for m, t in msgs %}<div class="{{ 'ok' if m == 'ok' else 'err' }}">{{ t }}</div>{% endfor %}
{% if not info %}
<div class="card"><form method="post" action="{{ url_for('cdk_portal.redeem') }}" autocomplete="off">
<input type="hidden" name="csrf" value="{{ csrf }}">
<input name="key" inputmode="numeric" maxlength="18" placeholder="0000-0000-0000" required autofocus>
<button type="submit">Redeem key</button></form></div>
{% else %}
<div class="card">
<div class="row"><span>Email</span><b>{{ info.email }}</b></div>
<div class="row"><span>Profile</span><b>{{ info.profile }}</b></div>
<div class="row"><span>Passcode / PIN</span><b>{{ info.passcode or '-' }}</b></div>
<div class="row"><span>Valid till</span><b>{{ info.expires }} ({{ info.left }} day{{ '' if info.left == 1 else 's' }} left)</b></div>
</div>
<div class="card">
{% if result and result.code %}<div class="code">{{ result.code }}</div><small>Enter this code in Netflix.</small>{% endif %}
{% if result and result.link %}<p><a href="{{ result.link }}" target="_blank" rel="noopener">Open Netflix verification link</a></p>{% endif %}
<form method="post" action="{{ url_for('cdk_portal.otp') }}"><input type="hidden" name="csrf" value="{{ csrf }}">
<button type="submit">Send OTP</button></form>
<p><small>First sign in on Netflix and ask for the code, then press the button. OTP used: {{ info.otp_used }}/{{ info.otp_limit }}</small></p>
</div>
<p style="text-align:center"><a href="{{ url_for('cdk_portal.home') }}?logout=1">Use another key</a></p>
{% endif %}
</div></body></html>"""


def _info(c, kid):
    r = c.execute("""SELECT k.*, p.profile, p.passcode, m.email FROM cdk_keys k
                     JOIN cdk_profiles p ON p.id=k.profile_id JOIN otp_mails m ON m.id=p.mail_id
                     WHERE k.id=?""", (kid,)).fetchone()
    if not r or r["status"] != "used":
        return None
    left = _left_days(r["expires_at"])
    if left < 0:
        return None
    return dict(email=r["email"], profile=r["profile"], passcode=r["passcode"], left=left,
                expires=r["expires_at"][:10], otp_used=r["otp_used"], otp_limit=r["otp_limit"])


def _logged_in():
    kid = session.get("cdk_id")
    if kid and time.time() - float(session.get("cdk_at", 0)) > SESSION_MIN * 60:
        for k in ("cdk_id", "cdk_at"):
            session.pop(k, None)
        return None
    return kid


def _csrf():
    return session.setdefault("cdk_csrf", secrets.token_urlsafe(24))


def _csrf_ok():
    return hmac.compare_digest(str(session.get("cdk_csrf", "")), str(request.form.get("csrf", "")))


@pub_bp.route("/cdk", methods=["GET"])
def home():
    if request.args.get("logout"):
        for k in ("cdk_id", "cdk_at", "cdk_result"):
            session.pop(k, None)
        return redirect(url_for("cdk_portal.home"))
    info = None
    kid = _logged_in()
    if kid:
        c = _conn()
        try:
            info = _info(c, kid)
        finally:
            c.close()
        if not info:
            session.pop("cdk_id", None)
    msgs = [(cat, m) for cat, m in _flashes()]
    return render_template_string(PORTAL, info=info, csrf=_csrf(), msgs=msgs, result=session.pop("cdk_result", None))


def _flashes():
    out = session.pop("cdk_msgs", []) or []
    return [tuple(x) for x in out]


def _say(kind, text):
    session["cdk_msgs"] = (session.get("cdk_msgs") or []) + [[kind, text]]


@pub_bp.route("/cdk/redeem", methods=["POST"])
def redeem():
    if not _csrf_ok():
        _say("err", "Session expired. Please try again.")
        return redirect(url_for("cdk_portal.home"))
    ip = _ip()
    if _blocked(ip):
        _say("err", "Too many wrong attempts. Try again in 10 minutes.")
        return redirect(url_for("cdk_portal.home"))
    code = "".join(ch for ch in request.form.get("key", "") if ch.isdigit())
    if len(code) != 12:
        _fails.setdefault(ip, []).append(time.time())
        _say("err", "Key must be 12 digits.")
        return redirect(url_for("cdk_portal.home"))
    c = _conn()
    resp = redirect(url_for("cdk_portal.home"))
    alert = None
    try:
        c.execute("BEGIN IMMEDIATE")                 # two people redeeming at once can never take the same slot
        k = c.execute("SELECT * FROM cdk_keys WHERE code=?", (code,)).fetchone()
        if not k or k["status"] == "revoked":
            c.rollback()
            _fails.setdefault(ip, []).append(time.time())
            _say("err", "Invalid key.")
            return redirect(url_for("cdk_portal.home"))
        cookie_name = f"cdk_d{k['id']}"
        if k["status"] == "new":
            p = _free_profile(c)
            if not p:
                c.rollback()
                _say("err", "No profile is free right now. Please try again later or contact support.")
                return redirect(url_for("cdk_portal.home"))
            exp = (datetime.utcnow() + timedelta(days=k["days"])).strftime("%Y-%m-%d %H:%M:%S")
            token = secrets.token_urlsafe(24)
            c.execute("UPDATE cdk_keys SET status='used', profile_id=?, redeemed_at=?, expires_at=?, "
                      "redeem_ip=?, device_hash=? WHERE id=?",
                      (p["id"], _now(), exp, ip, hashlib.sha256(token.encode()).hexdigest(), k["id"]))
            mail = c.execute("SELECT email FROM otp_mails WHERE id=?", (p["mail_id"],)).fetchone()
            c.commit()
            resp.set_cookie(cookie_name, token, max_age=int(k["days"]) * 86400 + 86400, httponly=True,
                            secure=request.is_secure, samesite="Lax")
            alert = (f"\U0001F511 Netflix key REDEEMED\n"
                     f"Key: {_fmt_key(code)}\n"
                     f"Time: {_ist(_now())}\n"
                     f"Profile: {p['profile']} ({mail['email'] if mail else '-'})\n"
                     f"Plan: {k['days']} days - active till {_ist(exp)}\n"
                     f"Note: {k['note'] or '-'}\nIP: {ip}")
            _say("ok", "Key redeemed. Your profile is ready.")
        else:
            if _left_days(k["expires_at"]) < 0:
                c.rollback()
                _say("err", "This key has expired.")
                return redirect(url_for("cdk_portal.home"))
            # one key = one buyer: only the browser that redeemed it may open it again
            mine = request.cookies.get(cookie_name, "")
            if k["device_hash"]:
                ok = bool(mine) and hmac.compare_digest(hashlib.sha256(mine.encode()).hexdigest(), k["device_hash"])
                if not ok:
                    c.rollback()
                    _fails.setdefault(ip, []).append(time.time())
                    _say("err", "This key is already redeemed. A key works for one buyer only. "
                                "If it is yours, contact support.")
                    return redirect(url_for("cdk_portal.home"))
                c.rollback()
            else:                                    # old key from before binding existed / admin unbound it
                token = secrets.token_urlsafe(24)
                c.execute("UPDATE cdk_keys SET device_hash=? WHERE id=?",
                          (hashlib.sha256(token.encode()).hexdigest(), k["id"]))
                c.commit()
                resp.set_cookie(cookie_name, token, max_age=int(k["days"]) * 86400 + 86400, httponly=True,
                                secure=request.is_secure, samesite="Lax")
        session["cdk_id"] = k["id"]
        session["cdk_at"] = time.time()
    finally:
        c.close()
    if alert:
        _notify_admin(alert)
    return resp


@pub_bp.route("/cdk/otp", methods=["POST"])
def otp():
    kid = _logged_in()
    if not kid or not _csrf_ok():
        _say("err", "Session expired. Enter your key again.")
        return redirect(url_for("cdk_portal.home"))
    c = _conn()
    try:
        r = c.execute("""SELECT k.*, m.id mid, m.email, m.pwd_enc, m.imap_host FROM cdk_keys k
                         JOIN cdk_profiles p ON p.id=k.profile_id JOIN otp_mails m ON m.id=p.mail_id
                         WHERE k.id=? AND k.status='used'""", (kid,)).fetchone()
        if not r or _left_days(r["expires_at"]) < 0:
            _say("err", "This key is not active.")
            return redirect(url_for("cdk_portal.home"))
        if r["otp_used"] >= r["otp_limit"]:
            _say("err", "OTP limit finished for this key. Please contact support.")
            return redirect(url_for("cdk_portal.home"))
        wait = OTP_COOLDOWN - (time.time() - r["last_otp_at"])
        if wait > 0:
            _say("err", f"Please wait {int(wait) + 1} seconds and press again.")
            return redirect(url_for("cdk_portal.home"))
        c.execute("UPDATE cdk_keys SET last_otp_at=? WHERE id=?", (time.time(), kid))
        c.commit()
        pwd = decrypt(r["pwd_enc"])
        if not pwd:
            _say("err", "Mail is not set up correctly. Contact support.")
            return redirect(url_for("cdk_portal.home"))
        try:
            res = netflix_otp.fetch_netflix_mail(r["email"], pwd, r["imap_host"])
        except Exception as e:
            netflix_otp.log.warning("CDK OTP check failed for %s: %s", r["email"], type(e).__name__)
            _say("err", "Could not check the mail right now. Try again in a minute.")
            return redirect(url_for("cdk_portal.home"))
        if not res:
            _say("err", f"No new Netflix mail in the last {netflix_otp.MAX_AGE_MIN} min. "
                        "Ask Netflix for the code first, then press again. (This try was not counted.)")
            return redirect(url_for("cdk_portal.home"))
        c.execute("UPDATE cdk_keys SET otp_used=otp_used+1 WHERE id=?", (kid,))
        c.commit()
        session["cdk_result"] = {"code": res["code"], "link": res["link"]}
    finally:
        c.close()
    return redirect(url_for("cdk_portal.home"))


# ====================================================================== admin panel
ADMIN = r"""{% extends 'base.html' %}{% block body %}
<h2>CDK keys</h2>
<p class="muted">Customer page: <b>/cdk</b> &middot; one profile = up to its slot count of active buyers; a slot is free again only after the buyer's days end.</p>

{% if new_keys %}<div class="card"><h3>New keys ({{ new_keys|length }})</h3>
<textarea rows="{{ [new_keys|length + 1, 12]|min }}" readonly onclick="this.select()">{% for k in new_keys %}{{ k }}
{% endfor %}</textarea></div>{% endif %}

<div style="display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:8px;margin:0 0 12px">
<div class="card" style="text-align:center;padding:10px"><div class="muted">Unused keys</div><b style="font-size:20px">{{ n_new }}</b></div>
<div class="card" style="text-align:center;padding:10px"><div class="muted">Active</div><b style="font-size:20px">{{ n_act }}</b></div>
<div class="card" style="text-align:center;padding:10px"><div class="muted">Free slots</div><b style="font-size:20px">{{ free_slots }}</b></div>
</div>

<div class="card"><h3>Profiles</h3><div class="scroll"><table>
<tr><th>Mail</th><th>Profile</th><th>PIN</th><th>Buyers</th><th>Next free</th><th></th></tr>
{% for p in profiles %}<tr>
<td>{{ p.email }}</td><td>{{ p.profile }}{% if not p.active %} <span class="muted">(off)</span>{% endif %}</td><td>{{ p.passcode or '-' }}</td>
<td><b>{{ p.used }}/{{ p.slots }}</b></td><td>{{ p.next_free or '-' }}</td>
<td style="white-space:nowrap">
<form method="post" style="display:inline"><input type="hidden" name="action" value="toggle"><input type="hidden" name="id" value="{{ p.id }}"><button class="sm">{{ 'Off' if p.active else 'On' }}</button></form>
<form method="post" style="display:inline" onsubmit="return confirm('Delete profile? Its keys stay but lose the profile.')"><input type="hidden" name="action" value="del_profile"><input type="hidden" name="id" value="{{ p.id }}"><button class="sm red">Delete</button></form>
</td></tr>{% else %}<tr><td colspan="6">No profile yet.</td></tr>{% endfor %}
</table></div></div>

<div class="card"><h3>Add profile</h3>
{% if not mails %}<p class="muted">First add a mail in <b>Netflix OTP</b> page.</p>{% else %}
<form method="post"><input type="hidden" name="action" value="add_profile">
<label>Mail</label><select name="mail_id">{% for m in mails %}<option value="{{ m.id }}">{{ m.email }}</option>{% endfor %}</select>
<label>Profile name</label><input name="profile" placeholder="Profile 3" required>
<label>Passcode / PIN <span class="hint">optional</span></label><input name="passcode">
<label>Buyers at one time</label><input name="slots" type="number" min="1" value="{{ slots }}">
<button type="submit" class="green">Add</button></form>{% endif %}</div>

<div class="card"><h3>Generate keys</h3>
<form method="post"><input type="hidden" name="action" value="gen">
<label>How many</label><input name="count" type="number" min="1" max="500" value="10">
<label>Days per key</label><input name="days" type="number" min="1" value="{{ days }}">
<label>OTP limit per key</label><input name="otp_limit" type="number" min="1" value="{{ otp_limit }}">
<label>Note <span class="hint">optional (buyer / batch)</span></label><input name="note">
<button type="submit" class="green">Generate</button></form></div>

<div class="card"><h3>Redeem log <span class="muted">(latest 30)</span></h3><div class="scroll"><table>
<tr><th>When</th><th>Key</th><th>Profile</th><th>Active till</th><th>IP</th></tr>
{% for r in redeems %}<tr><td>{{ r.when }}</td><td>{{ r.code }}<div class="muted" style="font-size:12px">{{ r.note or '' }}</div></td>
<td>{{ r.profile or '-' }}<div class="muted" style="font-size:12px">{{ r.email or '' }}</div></td><td>{{ r.till }}</td><td>{{ r.redeem_ip or '-' }}</td></tr>
{% else %}<tr><td colspan="5">No key redeemed yet.</td></tr>{% endfor %}
</table></div></div>

<div class="card"><h3>Keys <span class="muted">({{ f }})</span></h3>
<p><a href="?f=all">all</a> &middot; <a href="?f=new">unused</a> &middot; <a href="?f=used">active</a> &middot; <a href="?f=expired">expired</a> &middot; <a href="?f=revoked">revoked</a></p>
<div class="scroll"><table>
<tr><th>Key</th><th>Status</th><th>Profile</th><th>Redeemed</th><th>Ends</th><th>OTP</th><th></th></tr>
{% for k in keys %}<tr>
<td>{{ k.code }}<div class="muted" style="font-size:12px">{{ k.note or '' }}</div></td><td>{{ k.state }}</td>
<td>{{ k.profile or '-' }}<div class="muted" style="font-size:12px">{{ k.email or '' }}</div></td>
<td>{{ k.redeemed_ist or '-' }}</td><td>{{ (k.expires_at or '')[:10] or '-' }}</td><td>{{ k.otp_used }}/{{ k.otp_limit }}</td>
<td style="white-space:nowrap">
{% if k.status != 'revoked' %}<form method="post" style="display:inline" onsubmit="return confirm('Revoke this key and free its slot?')"><input type="hidden" name="action" value="revoke"><input type="hidden" name="id" value="{{ k.id }}"><button class="sm red">Revoke</button></form>{% endif %}
{% if k.status == 'used' %}<form method="post" style="display:inline"><input type="hidden" name="action" value="reset_otp"><input type="hidden" name="id" value="{{ k.id }}"><button class="sm">Reset OTP</button></form>
<form method="post" style="display:inline" onsubmit="return confirm('Let the buyer open this key from a new browser/phone?')"><input type="hidden" name="action" value="unbind"><input type="hidden" name="id" value="{{ k.id }}"><button class="sm">Unbind device</button></form>
<form method="post" style="display:inline"><input type="hidden" name="action" value="extend"><input type="hidden" name="id" value="{{ k.id }}"><button class="sm green">+30d</button></form>{% endif %}
</td></tr>{% else %}<tr><td colspan="7">No keys.</td></tr>{% endfor %}
</table></div></div>
{% endblock %}"""


@admin_bp.route("/cdk-admin", methods=["GET", "POST"])
def home():
    import web
    c = _conn()
    new_keys = []
    try:
        if request.method == "POST":
            f = request.form
            act = f.get("action")
            try:
                if act == "add_profile":
                    c.execute("INSERT INTO cdk_profiles(mail_id,profile,passcode,slots,created_at) VALUES(?,?,?,?,?)",
                              (int(f["mail_id"]), f.get("profile", "").strip()[:60], f.get("passcode", "").strip()[:40],
                               max(1, int(f.get("slots") or DEFAULT_SLOTS)), _now()))
                    c.commit(); flash("Profile added.")
                elif act == "toggle":
                    c.execute("UPDATE cdk_profiles SET active=1-active WHERE id=?", (int(f["id"]),)); c.commit()
                elif act == "del_profile":
                    c.execute("DELETE FROM cdk_profiles WHERE id=?", (int(f["id"]),)); c.commit(); flash("Profile deleted.")
                elif act == "gen":
                    n = max(1, min(500, int(f.get("count") or 1)))
                    days = max(1, int(f.get("days") or DEFAULT_DAYS))
                    lim = max(1, int(f.get("otp_limit") or DEFAULT_OTP_LIMIT))
                    note = f.get("note", "").strip()[:80]
                    for _ in range(n):
                        code = _new_code(c)
                        c.execute("INSERT INTO cdk_keys(code,days,otp_limit,note,created_at) VALUES(?,?,?,?,?)",
                                  (code, days, lim, note, _now()))
                        new_keys.append(_fmt_key(code))
                    c.commit()
                elif act == "revoke":
                    c.execute("UPDATE cdk_keys SET status='revoked' WHERE id=?", (int(f["id"]),)); c.commit()
                    flash("Key revoked.")
                elif act == "unbind":
                    c.execute("UPDATE cdk_keys SET device_hash=NULL WHERE id=?", (int(f["id"]),)); c.commit()
                    flash("Device unbound. The next person who enters this key gets it.")
                elif act == "reset_otp":
                    c.execute("UPDATE cdk_keys SET otp_used=0 WHERE id=?", (int(f["id"]),)); c.commit()
                    flash("OTP count reset.")
                elif act == "extend":
                    k = c.execute("SELECT expires_at FROM cdk_keys WHERE id=? AND status='used'", (int(f["id"]),)).fetchone()
                    if k:
                        base = max(datetime.strptime(k["expires_at"], "%Y-%m-%d %H:%M:%S"), datetime.utcnow())
                        c.execute("UPDATE cdk_keys SET expires_at=? WHERE id=?",
                                  ((base + timedelta(days=30)).strftime("%Y-%m-%d %H:%M:%S"), int(f["id"])))
                        c.commit(); flash("30 days added.")
            except (ValueError, KeyError):
                flash("Please check the numbers you entered.", "err")
            if not new_keys:
                return redirect(url_for("cdk_admin.home"))

        now = _now()
        profiles = []
        for p in c.execute("""SELECT p.*, m.email FROM cdk_profiles p LEFT JOIN otp_mails m ON m.id=p.mail_id
                              ORDER BY p.id""").fetchall():
            d = dict(p)
            act = c.execute("""SELECT expires_at FROM cdk_keys WHERE profile_id=? AND status='used' AND expires_at>?
                               ORDER BY expires_at""", (p["id"], now)).fetchall()
            d["used"] = len(act)
            d["next_free"] = act[0]["expires_at"][:10] if act and len(act) >= p["slots"] else ""
            profiles.append(d)
        free_slots = sum(max(0, p["slots"] - p["used"]) for p in profiles if p["active"])

        flt = request.args.get("f", "all")
        rows = c.execute("""SELECT k.*, p.profile, m.email FROM cdk_keys k
                            LEFT JOIN cdk_profiles p ON p.id=k.profile_id LEFT JOIN otp_mails m ON m.id=p.mail_id
                            ORDER BY k.id DESC LIMIT 400""").fetchall()
        keys = []
        for r in rows:
            d = dict(r)
            d["state"] = ("revoked" if r["status"] == "revoked" else "unused" if r["status"] == "new"
                          else "active" if (r["expires_at"] or "") > now else "expired")
            d["code"] = _fmt_key(r["code"])
            d["redeemed_ist"] = _ist(r["redeemed_at"]) if r["redeemed_at"] else ""
            if flt == "all" or (flt == "new" and d["state"] == "unused") or flt == d["state"] or \
                    (flt == "used" and d["state"] == "active"):
                keys.append(d)
        redeems = []
        for r in c.execute("""SELECT k.*, p.profile, m.email FROM cdk_keys k
                              LEFT JOIN cdk_profiles p ON p.id=k.profile_id LEFT JOIN otp_mails m ON m.id=p.mail_id
                              WHERE k.redeemed_at IS NOT NULL ORDER BY k.redeemed_at DESC LIMIT 30""").fetchall():
            d = dict(r)
            d["code"] = _fmt_key(r["code"]); d["when"] = _ist(r["redeemed_at"]); d["till"] = _ist(r["expires_at"])
            redeems.append(d)
        n_new = c.execute("SELECT COUNT(*) FROM cdk_keys WHERE status='new'").fetchone()[0]
        n_act = c.execute("SELECT COUNT(*) FROM cdk_keys WHERE status='used' AND expires_at>?", (now,)).fetchone()[0]
        mails = c.execute("SELECT id,email FROM otp_mails ORDER BY email").fetchall()
        return web.render_str(ADMIN, profiles=profiles, keys=keys, redeems=redeems, f=flt, new_keys=new_keys, mails=mails,
                              n_new=n_new, n_act=n_act, free_slots=free_slots,
                              slots=DEFAULT_SLOTS, days=DEFAULT_DAYS, otp_limit=DEFAULT_OTP_LIMIT)
    finally:
        c.close()


def register(app):
    app.register_blueprint(admin_bp)
    app.register_blueprint(pub_bp)
