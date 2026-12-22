"""CDK (redeem key) portal for Netflix profiles.

Flow
----
1. Admin panel (/cdk-admin): add profiles (mail from "Netflix OTP" mails + profile name + passcode + slots)
   and generate 12-character keys (letters + digits) (each key = N days, default 30).
2. Customer opens /cdk, sends the 12-character key to the Telegram redeem bot.  The key is bound to a free profile:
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
DEFAULT_SLOTS = 1
try:
    DEFAULT_OTP_LIMIT = max(1, int(os.getenv("CDK_OTP_LIMIT", "1") or 1))   # OTPs one key may get (default 1)
except ValueError:
    DEFAULT_OTP_LIMIT = 1       # only successful reads count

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
    """Add columns used for redeem tracking / telegram lock / purchase tracking (safe to run every time)."""
    for table, cols in (
        ("cdk_keys", ("redeem_ip TEXT", "device_hash TEXT", "tg_id INTEGER", "tg_name TEXT",
                      "buyer_id INTEGER", "bought_at TEXT", "order_ref TEXT", "pin_profile_id INTEGER")),
        ("cdk_profiles", ("blocked_ids TEXT",)),
    ):
        for col in cols:
            try:
                c.execute(f"ALTER TABLE {table} ADD COLUMN " + col)
            except Exception:
                pass


def _conn():
    c = netflix_otp._conn()            # same shop DB as the OTP mails
    c.executescript(SCHEMA)
    _migrate(c)
    return c


# ---- settings kept in the shop DB (editable in /cdk-admin -> Settings, no Railway needed) -------------
def get_setting(c, key, default=""):
    try:
        r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return r[0] if r and r[0] is not None else default
    except Exception:
        return default


def set_setting(c, key, value):
    c.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
              (key, str(value)))
    c.commit()


def otp_limit(c):
    """OTPs one NEW key may get: web setting, else CDK_OTP_LIMIT variable, else 1."""
    try:
        return max(1, int(get_setting(c, "cdk_otp_limit", "") or DEFAULT_OTP_LIMIT))
    except ValueError:
        return DEFAULT_OTP_LIMIT


def one_per_profile(c):
    """Hard rule (default ON): a profile never has more than ONE active buyer, whatever its 'max buyers' says."""
    return str(get_setting(c, "cdk_one_per_profile", "1")) != "0"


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


def _admin_ids():
    """Telegram IDs of every store admin (read in the caller's shop context)."""
    try:
        import tenancy
        c = tenancy.db.conn()
        try:
            return {int(r[0]) for r in c.execute("SELECT user_id FROM admins").fetchall()}
        finally:
            c.close()
    except Exception:
        return set()


def _notify_admin(text):
    """Best-effort Telegram message to the owner AND all store admins; never blocks or breaks a redeem."""
    token, owner = _owner_target()
    if not token:
        return
    targets = ({owner} if owner else set()) | _admin_ids()      # read here, in the request thread
    if not targets:
        return

    def _send():
        try:
            import requests
            for chat in targets:
                try:
                    requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                                  json={"chat_id": chat, "text": text}, timeout=8)
                except Exception:
                    pass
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
        todo = [x for x in out if re.match(r"^\s*CDK\s*:\s*\d+\s*(?:@\s*\d+\s*)?$", x["link"] or "", re.I)]
        if not todo:
            return out
        for stmt in SCHEMA.split(";"):
            if stmt.strip():
                c.execute(stmt)
        _migrate(c)
        m_uid = re.search(r"\buid\s+(\d+)", note or "")
        m_ord = re.search(r"\b(ORD-[A-Za-z0-9]+)", note or "")
        buyer_id = int(m_uid.group(1)) if m_uid else None
        order_ref = m_ord.group(1) if m_ord else None
        for x in todo:
            nums = re.findall(r"\d+", x["link"])
            days = max(1, int(nums[0]))
            pin = int(nums[1]) if len(nums) > 1 else None          # CDK:30@5 -> this key is fixed to profile 5
            if pin and not c.execute("SELECT 1 FROM cdk_profiles WHERE id=?", (pin,)).fetchone():
                pin = None
            code = _new_code(c)
            c.execute("INSERT INTO cdk_keys(code,days,otp_limit,note,created_at,bought_at,buyer_id,order_ref,pin_profile_id) "
                      "VALUES(?,?,?,?,?,?,?,?,?)",
                      (code, days, otp_limit(c), note[:80], _now(), _now(), buyer_id, order_ref, pin))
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


ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"     # letters + digits, without 0/O/1/I (easy to read and type)


def _norm(raw):
    """User input -> canonical key: only letters/digits, upper case ('k7mq-x2wd-9pht' -> 'K7MQX2WD9PHT')."""
    return re.sub(r"[^A-Za-z0-9]", "", raw or "").upper()


def _new_code(c):
    while True:
        code = "".join(secrets.choice(ALPHABET) for _ in range(12))
        if not c.execute("SELECT 1 FROM cdk_keys WHERE code=?", (code,)).fetchone():
            return code


def generate_keys(c, n, days=DEFAULT_DAYS, note="bot"):
    """n fresh one-time keys (days count from redeem). Returns ['XXXX-XXXX-XXXX', ...]."""
    out = []
    for _ in range(max(1, int(n))):
        code = _new_code(c)
        c.execute("INSERT INTO cdk_keys(code,days,otp_limit,note,created_at) VALUES(?,?,?,?,?)",
                  (code, days, otp_limit(c), note[:80], _now()))
        out.append(_fmt_key(code))
    c.commit()
    return out


def _left_days(expires_at):
    try:
        d = datetime.strptime(expires_at, "%Y-%m-%d %H:%M:%S") - datetime.utcnow()
    except Exception:
        return -1
    return d.days + (1 if d.seconds else 0) if d.total_seconds() > 0 else -1


def _blocked_set(txt):
    return {int(x) for x in re.findall(r"\d+", txt or "")}


def _free_profile(c, uid=None, buyer_id=None, pin=None):
    """Active profile with the fewest ACTIVE buyers that still has a free slot (ties -> oldest).

    * pin      - key is fixed to this profile id (only that profile is considered)
    * blocked  - profiles whose "don't give to" list contains the redeemer (uid) or the purchaser (buyer_id)
    """
    now = _now()
    best = None
    one = one_per_profile(c)
    for p in c.execute("SELECT * FROM cdk_profiles WHERE active=1 ORDER BY id").fetchall():
        if pin and p["id"] != pin:
            continue
        bl = _blocked_set(p["blocked_ids"]) | _blocked_set(get_setting(c, f"cdk_mail_blocked_{p['mail_id']}", ""))
        if (uid and uid in bl) or (buyer_id and buyer_id in bl):
            continue
        used = c.execute("SELECT COUNT(*) FROM cdk_keys WHERE profile_id=? AND status='used' AND expires_at>?",
                         (p["id"], now)).fetchone()[0]
        cap = 1 if one else p["slots"]
        if used < cap and (best is None or used < best[1]):
            best = (p, used)
    return best[0] if best else None


# ====================================================================== admin panel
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

<div class="card"><h3>Settings</h3>
<form method="post"><input type="hidden" name="action" value="save_settings">
<label style="display:flex;gap:8px;align-items:center"><input type="checkbox" name="one" value="1" style="width:auto" {{ 'checked' if cfg.one }}> One buyer per profile (hard rule - a profile never gets a 2nd active buyer)</label>
<label>OTPs one new key can get <span class="hint">only for keys made from now</span></label><input name="otp_limit" type="number" min="1" value="{{ cfg.otp_limit }}">
<label>Test user IDs <span class="hint">Telegram IDs, comma separated - their orders do not count in profit / revenue</span></label><input name="test_ids" value="{{ cfg.test_ids }}" placeholder="e.g. 123456789">
<button type="submit" class="green">Save settings</button></form></div>

<div class="card"><h3>Profiles</h3><div class="scroll"><table>
<tr><th>Mail</th><th>Profile</th><th>PIN</th><th>Buyers now</th><th>Max buyers</th><th>Don't give to <span class="hint">Telegram IDs</span></th><th>Next free</th><th>Stock line <span class="hint">1 key for this profile</span></th><th></th></tr>
{% for p in profiles %}<tr>
<td>{{ p.email }}</td><td>{{ p.profile }}{% if not p.active %} <span class="muted">(off)</span>{% endif %}</td><td>{{ p.passcode or '-' }}</td>
<td><b>{{ p.used }}/{{ p.cap }}</b>{% for b in p.buyers %}<div class="muted" style="font-size:12px">{{ b }}</div>{% endfor %}</td>
<td><form method="post" style="display:flex;gap:4px"><input type="hidden" name="action" value="set_slots"><input type="hidden" name="id" value="{{ p.id }}"><input name="slots" type="number" min="1" value="{{ p.slots }}" style="width:70px"><button class="sm">Save</button></form></td>
<td><form method="post" style="display:flex;gap:4px"><input type="hidden" name="action" value="set_blocked"><input type="hidden" name="id" value="{{ p.id }}"><input name="blocked_ids" value="{{ p.blocked_ids or '' }}" placeholder="e.g. 12345, 67890" style="min-width:150px"><button class="sm">Save</button></form></td>
<td>{{ p.next_free or '-' }}</td>
<td><code onclick="navigator.clipboard&&navigator.clipboard.writeText(this.textContent)" title="tap to copy">CDK:30@{{ p.id }}</code></td>
<td style="white-space:nowrap">
<form method="post" style="display:inline"><input type="hidden" name="action" value="toggle"><input type="hidden" name="id" value="{{ p.id }}"><button class="sm">{{ 'Off' if p.active else 'On' }}</button></form>
<form method="post" style="display:inline" onsubmit="return confirm('Delete profile? Its keys stay but lose the profile.')"><input type="hidden" name="action" value="del_profile"><input type="hidden" name="id" value="{{ p.id }}"><button class="sm red">Delete</button></form>
</td></tr>{% else %}<tr><td colspan="9">No profile yet.</td></tr>{% endfor %}
</table></div></div>

<div class="card"><h3>Mail-wise "Don't give to" <span class="hint">all profiles of that mail</span></h3>
<p class="muted">Telegram IDs added here will never get ANY profile of that mail (redeemer or purchaser). Already redeemed keys are not changed.</p>
{% for m in mails %}<form method="post" style="display:flex;gap:6px;align-items:center;margin:6px 0;flex-wrap:wrap"><input type="hidden" name="action" value="set_mail_blocked"><input type="hidden" name="mail_id" value="{{ m.id }}"><span style="min-width:180px">{{ m.email }}</span><input name="blocked_ids" value="{{ m.blocked or '' }}" placeholder="e.g. 12345, 67890" style="min-width:160px;flex:1"><button class="sm">Save</button></form>{% else %}<p class="muted">No mails yet.</p>{% endfor %}</div>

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
<label>Fixed profile <span class="hint">optional</span></label><select name="pin_profile"><option value="">Auto (any free profile)</option>{% for p in profiles %}<option value="{{ p.id }}">{{ p.email }} - {{ p.profile }}</option>{% endfor %}</select>
<label><input type="checkbox" name="start_now" value="1" style="width:auto"> Count the days from now (like a sale), not from redeem</label>
<label>Note <span class="hint">optional (buyer / batch)</span></label><input name="note">
<button type="submit" class="green">Generate</button></form></div>

<div class="card"><h3>Redeem log <span class="muted">(latest 30)</span></h3><div class="scroll"><table>
<tr><th>Redeemed</th><th>Key</th><th>Profile</th><th>Telegram user</th><th>Active till</th></tr>
{% for r in redeems %}<tr><td>{{ r.when }}</td><td>{{ r.code }}<div class="muted" style="font-size:12px">{{ r.note or '' }}</div></td>
<td>{{ r.profile or '-' }}<div class="muted" style="font-size:12px">{{ r.email or '' }}</div></td><td>{{ r.tg_name or '-' }}<div class="muted" style="font-size:12px">{{ r.tg_id or '' }}</div></td><td>{{ r.till }}</td></tr>
{% else %}<tr><td colspan="5">No key redeemed yet.</td></tr>{% endfor %}
</table></div></div>

<div class="card"><h3>Keys <span class="muted">({{ f }})</span></h3>
<p><a href="?f=all">all</a> &middot; <a href="?f=new">unused</a> &middot; <a href="?f=used">active</a> &middot; <a href="?f=expired">expired</a> &middot; <a href="?f=revoked">revoked</a></p>
<div class="scroll"><table>
<tr><th>Key</th><th>Status</th><th>Bought</th><th>Profile</th><th>Redeemed by</th><th>Ends</th><th>OTP</th><th></th></tr>
{% for k in keys %}<tr>
<td>{{ k.code }}<div class="muted" style="font-size:12px">{{ k.note or '' }}</div></td><td>{{ k.state }}</td>
<td>{{ k.bought_ist or '-' }}<div class="muted" style="font-size:12px">{% if k.buyer_id %}buyer {{ k.buyer_id }}{% endif %}{% if k.order_ref %} {{ k.order_ref }}{% endif %}</div></td>
<td>{{ k.profile or '-' }}<div class="muted" style="font-size:12px">{{ k.email or '' }}{% if k.status == 'new' and k.pin_name %}pinned: {{ k.pin_name }}{% endif %}</div></td>
<td>{{ k.tg_name or '-' }}<div class="muted" style="font-size:12px">{{ k.redeemed_ist or '' }}</div></td><td>{{ (k.expires_at or '')[:10] or '-' }}</td><td>{{ k.otp_used }}/{{ k.otp_limit }}</td>
<td style="white-space:nowrap">
{% if k.status == 'new' %}<form method="post" style="display:inline"><input type="hidden" name="action" value="pin_key"><input type="hidden" name="id" value="{{ k.id }}"><select name="pin_profile" style="width:auto"><option value="">Auto</option>{% for p in profiles %}<option value="{{ p.id }}">{{ p.email }} - {{ p.profile }}</option>{% endfor %}</select><button class="sm">Set</button></form>{% endif %}
{% if k.status != 'revoked' %}<form method="post" style="display:inline" onsubmit="return confirm('Revoke this key and free its slot?')"><input type="hidden" name="action" value="revoke"><input type="hidden" name="id" value="{{ k.id }}"><button class="sm red">Revoke</button></form>{% endif %}
{% if k.status == 'used' %}<form method="post" style="display:inline"><input type="hidden" name="action" value="reset_otp"><input type="hidden" name="id" value="{{ k.id }}"><button class="sm">Reset OTP</button></form>
<form method="post" style="display:inline" onsubmit="return confirm('Remove the Telegram lock so another account can use this key?')"><input type="hidden" name="action" value="unbind"><input type="hidden" name="id" value="{{ k.id }}"><button class="sm">Unbind</button></form>
<form method="post" style="display:inline"><input type="hidden" name="action" value="extend"><input type="hidden" name="id" value="{{ k.id }}"><button class="sm green">+30d</button></form>{% endif %}
</td></tr>{% else %}<tr><td colspan="8">No keys.</td></tr>{% endfor %}
</table></div></div>

<div class="card" style="border-color:#6b1f28"><h3>Danger zone</h3>
<p class="muted">Deletes <b>every key and the whole redeem record</b> in one go (unused, active, expired, revoked). Profiles and mails stay.
Customers with an active key lose access and their slots become free. This cannot be undone.</p>
<form method="post" onsubmit="return confirm('Delete ALL keys and records? This cannot be undone.')">
<input type="hidden" name="action" value="wipe_keys">
<label>Type <b>DELETE</b> to confirm</label><input name="confirm" autocomplete="off" placeholder="DELETE">
<button type="submit" class="red">Delete all keys &amp; records</button></form></div>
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
                elif act == "set_slots":
                    c.execute("UPDATE cdk_profiles SET slots=? WHERE id=?", (max(1, int(f["slots"])), int(f["id"]))); c.commit()
                    flash("Max buyers updated.")
                elif act == "set_blocked":
                    ids = ",".join(str(i) for i in sorted(_blocked_set(f.get("blocked_ids", ""))))
                    c.execute("UPDATE cdk_profiles SET blocked_ids=? WHERE id=?", (ids, int(f["id"]))); c.commit()
                    flash("Blocked list saved." if ids else "Blocked list cleared.")
                elif act == "set_mail_blocked":
                    ids = ",".join(str(i) for i in sorted(_blocked_set(f.get("blocked_ids", ""))))
                    set_setting(c, f"cdk_mail_blocked_{int(f['mail_id'])}", ids)
                    flash("Mail blocked list saved." if ids else "Mail blocked list cleared.")
                elif act == "pin_key":
                    pin = int(f["pin_profile"]) if f.get("pin_profile") else None
                    c.execute("UPDATE cdk_keys SET pin_profile_id=? WHERE id=? AND status='new'", (pin, int(f["id"]))); c.commit()
                    flash("Key will use that profile." if pin else "Key set to auto profile.")
                elif act == "toggle":
                    c.execute("UPDATE cdk_profiles SET active=1-active WHERE id=?", (int(f["id"]),)); c.commit()
                elif act == "del_profile":
                    c.execute("DELETE FROM cdk_profiles WHERE id=?", (int(f["id"]),)); c.commit(); flash("Profile deleted.")
                elif act == "gen":
                    n = max(1, min(500, int(f.get("count") or 1)))
                    days = max(1, int(f.get("days") or DEFAULT_DAYS))
                    lim = max(1, int(f.get("otp_limit") or otp_limit(c)))
                    note = f.get("note", "").strip()[:80]
                    pin = int(f["pin_profile"]) if f.get("pin_profile") else None
                    bought = _now() if f.get("start_now") else None
                    for _ in range(n):
                        code = _new_code(c)
                        c.execute("INSERT INTO cdk_keys(code,days,otp_limit,note,created_at,pin_profile_id,bought_at) "
                                  "VALUES(?,?,?,?,?,?,?)", (code, days, lim, note, _now(), pin, bought))
                        new_keys.append(_fmt_key(code))
                    c.commit()
                elif act == "save_settings":
                    ids = ", ".join(str(i) for i in sorted({int(x) for x in re.findall(r"\d+", f.get("test_ids", ""))}))
                    set_setting(c, "test_user_ids", ids)
                    set_setting(c, "cdk_otp_limit", max(1, int(f.get("otp_limit") or 1)))
                    set_setting(c, "cdk_one_per_profile", "1" if f.get("one") else "0")
                    flash("Settings saved.")
                elif act == "wipe_keys":
                    if f.get("confirm", "").strip() != "DELETE":
                        flash("Nothing deleted - type DELETE in the box to confirm.", "err")
                    else:
                        n = c.execute("DELETE FROM cdk_keys").rowcount
                        c.commit()
                        flash(f"Deleted {n} keys and all redeem records.")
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
            act = c.execute("""SELECT expires_at, tg_name, tg_id FROM cdk_keys WHERE profile_id=? AND status='used'
                               AND expires_at>? ORDER BY expires_at""", (p["id"], now)).fetchall()
            d["used"] = len(act)
            d["buyers"] = [f"{a['tg_name'] or (a['tg_id'] or 'old key')} - till {a['expires_at'][:10]}" for a in act]
            d["cap"] = 1 if one_per_profile(c) else p["slots"]
            d["next_free"] = act[0]["expires_at"][:10] if act and len(act) >= d["cap"] else ""
            profiles.append(d)
        free_slots = sum(max(0, p["cap"] - p["used"]) for p in profiles if p["active"])
        cfg = {"test_ids": get_setting(c, "test_user_ids", ""), "otp_limit": otp_limit(c),
               "one": one_per_profile(c)}

        flt = request.args.get("f", "all")
        rows = c.execute("""SELECT k.*, p.profile, m.email, pp.profile AS pin_name FROM cdk_keys k
                            LEFT JOIN cdk_profiles p ON p.id=k.profile_id LEFT JOIN otp_mails m ON m.id=p.mail_id
                            LEFT JOIN cdk_profiles pp ON pp.id=k.pin_profile_id
                            ORDER BY k.id DESC LIMIT 400""").fetchall()
        keys = []
        for r in rows:
            d = dict(r)
            d["state"] = ("revoked" if r["status"] == "revoked" else "unused" if r["status"] == "new"
                          else "active" if (r["expires_at"] or "") > now else "expired")
            d["code"] = _fmt_key(r["code"])
            d["redeemed_ist"] = _ist(r["redeemed_at"]) if r["redeemed_at"] else ""
            d["bought_ist"] = _ist(r["bought_at"]) if r["bought_at"] else ""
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
        mails = [dict(m, blocked=get_setting(c, f"cdk_mail_blocked_{m['id']}", ""))
                 for m in c.execute("SELECT id, CASE WHEN COALESCE(login_email,'')<>'' THEN email || ' (login: ' || login_email || ')' ELSE email END AS email FROM otp_mails ORDER BY email").fetchall()]
        return web.render_str(ADMIN, profiles=profiles, keys=keys, redeems=redeems, f=flt, new_keys=new_keys, mails=mails,
                              n_new=n_new, n_act=n_act, free_slots=free_slots,
                              slots=DEFAULT_SLOTS, days=DEFAULT_DAYS, otp_limit=otp_limit(c), cfg=cfg)
    finally:
        c.close()


def register(app):
    app.register_blueprint(admin_bp)          # /cdk-admin only; customer website removed (use cdk_bot)
