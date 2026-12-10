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

OTP_COOLDOWN = 8            # seconds between two OTP tries of one key
DEFAULT_DAYS = 30
DEFAULT_SLOTS = 2
DEFAULT_OTP_LIMIT = 30      # OTP reads allowed per key (only successful reads count)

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

def _migrate(c):
    """Add the columns used for redeem tracking / one-device binding (safe to run every time)."""
    for col in ("redeem_ip TEXT", "device_hash TEXT", "tg_id INTEGER", "tg_name TEXT"):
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
            bot_u = (os.getenv("CDK_BOT_USERNAME") or "").strip().lstrip("@")
            where = f"@{bot_u}" if bot_u else "our Telegram redeem bot"
            x["link"] = (f"Netflix key ({days} days): {_fmt_key(code)}\n"
                         f"Redeem here: open {where} on Telegram and send this key.\n"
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
ADMIN = r"""{% extends 'base.html' %}{% block body %}
<h2>CDK keys</h2>
<p class="muted">Customers redeem in the Telegram bot &middot; one profile = up to its slot count of active buyers; a slot is free again only after the buyer's days end.</p>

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
                    c.execute("UPDATE cdk_keys SET device_hash=NULL, tg_id=NULL, tg_name=NULL WHERE id=?", (int(f["id"]),)); c.commit()
                    flash("Unbound. The next Telegram user who sends this key to the bot gets it.")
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
    app.register_blueprint(admin_bp)          # /cdk-admin only; customer website removed (use cdk_bot)
