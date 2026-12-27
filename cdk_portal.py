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

<div class="card"><h3>+ Add profile</h3>
{% if not mails %}<p class="muted">First add a mail in <b>Netflix OTP</b> page.</p>{% else %}
<form method="post" id="af"><input type="hidden" name="action" value="add_many">
<label>1. Mail</label><select name="mail_id" id="am">{% for m in mails %}<option value="{{ m.id }}">{{ m.email }}</option>{% endfor %}</select>
<label>2. Tick profiles and type PIN</label>
{% for i in range(1,6) %}<div class="ar" data-n="{{ i }}" style="display:flex;gap:10px;align-items:center">
<label style="display:flex;gap:8px;align-items:center;min-width:110px"><input type="checkbox" name="p{{ i }}" value="1" style="width:24px;height:24px"> P{{ i }} <small></small></label>
<input name="pin{{ i }}" placeholder="PIN" inputmode="numeric"></div>{% endfor %}
<button type="submit" class="green">Add selected</button></form>{% endif %}</div>
<script>
(function(){var m=document.getElementById('am');if(!m)return;
var have=[{% for p in profiles %}"{{ p.mail_id }}|{{ p.profile|lower|replace(' ','') }}",{% endfor %}];
function run(){document.querySelectorAll('.ar').forEach(function(r){var used=have.indexOf(m.value+'|profile'+r.dataset.n)>-1;
r.querySelectorAll('input').forEach(function(x){x.disabled=used;if(used)x.checked=false;});r.querySelector('small').textContent=used?'(added)':'';});}
m.addEventListener('change',run);run();
document.querySelectorAll('.ar').forEach(function(r){var i=r.querySelector('input[name^=pin]'),c=r.querySelector('input[type=checkbox]');i.addEventListener('input',function(){c.checked=!!i.value;});});})();
</script>

<style>
.pm summary{cursor:pointer;list-style:none;padding:10px 0}.pm>summary{display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;overflow-wrap:anywhere}
.grid5{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:6px;margin:8px 0}
.grid5 .box{margin:0;padding:10px 2px;min-height:58px;font-weight:700;overflow:hidden}.box small{display:block;font-size:10px}
.grid5 .box.free{background:var(--accent);border-color:var(--accent);color:var(--surface)}.grid5 .box.full{background:var(--grey);border-color:var(--line2);color:var(--greyink)}
.grid5 .box.off{background:transparent;border:1px dashed var(--line2);color:var(--muted)}.grid5 .box.sel{outline:3px solid var(--ink)}
.pm,.seat summary{font-size:17px}.pm button,#pq,#pv,#af input,#af select{font-size:17px;min-height:46px}
.seat{border:1px solid var(--line2);border-radius:12px;padding:0 12px;margin:6px 0}.seat.free{border:2px solid var(--accent);background:var(--accent-soft)}
.seat form{display:flex;gap:6px;align-items:center;margin:4px 0}.seat form.in{display:inline-flex}.seat form button{width:auto}
</style>
<div class="card"><h3>Profiles</h3>
<label>View</label><select id="pv"><option value="1">1. Mail folders</option><option value="2">2. Bade cards</option><option value="3">3. Choti list</option><option value="4" selected>4. Seat map</option><option value="5">5. Mail tabs</option><option value="6">6. Expiry wise</option><option value="7">7. Search pehle</option><option value="8">8. Aasan home</option><option value="9">9. Light clean</option><option value="10">10. Teen columns</option><option value="11">11. Progress bars</option><option value="12">12. Chat style</option><option value="13">13. App bottom bar</option><option value="14">14. Neon slots</option></select>
<input id="pq" type="search" placeholder="Search: buyer, mail, profile, PIN" autocomplete="off">
<p><label style="display:flex;gap:8px;align-items:center"><input id="pf" type="checkbox" style="width:auto"> Show only free profiles</label></p>
<div hidden>
{% for mail, list in profiles|groupby('email') %}
<div class="pm"><div style="overflow-wrap:anywhere;margin-top:14px"><b>{{ mail or '(mail removed)' }}</b></div>
{% if list[0].inbox and list[0].inbox != mail %}<div class="muted">inbox: {{ list[0].inbox }}</div>{% endif %}
<div class="grid5">{% for p in list %}<button type="button" class="box {{ 'off' if not p.active else ('full' if p.used >= p.cap else 'free') }}" data-id="{{ p.id }}">{{ p.profile|replace('Profile ','P') }}<small>{{ 'OFF' if not p.active else ('BUSY' if p.used >= p.cap else 'FREE') }}</small></button>{% endfor %}</div>
{% for p in list %}
<details id="s{{ p.id }}" hidden class="seat {{ 'free' if p.active and p.used < p.cap }}" data-mail="{{ mail }}" data-name="{{ p.profile }}" data-pin="{{ p.passcode or '-' }}" data-state="{{ 'off' if not p.active else ('full' if p.used >= p.cap else 'free') }}" data-buyers="{{ p.buyers|join(', ') }}" data-till="{{ p.next_free }}" data-q="{{ (mail ~ ' ' ~ p.profile ~ ' ' ~ p.passcode ~ ' ' ~ p.buyers|join(' '))|lower }}">
<summary><b>{{ p.profile }}</b> &middot; PIN {{ p.passcode or '-' }} &middot; <b>{{ 'OFF' if not p.active else ('FULL' if p.used >= p.cap else 'FREE') }}</b> {{ p.used }}/{{ p.cap }}
{% for x in p.buyers %}<div class="muted">{{ x }}</div>{% endfor %}</summary>
{% if p.next_free %}<div class="muted">Next free: {{ p.next_free }}</div>{% endif %}
<p><button type="button" class="sm" onclick="navigator.clipboard&&navigator.clipboard.writeText('CDK:30@{{ p.id }}');this.textContent='Copied'">Copy stock line CDK:30@{{ p.id }}</button></p>
<label>Max buyers</label><form method="post"><input type="hidden" name="action" value="set_slots"><input type="hidden" name="id" value="{{ p.id }}"><input name="slots" type="number" min="1" value="{{ p.slots }}"><button class="sm">Save</button></form>
<label>Don't give to (Telegram IDs)</label><form method="post"><input type="hidden" name="action" value="set_blocked"><input type="hidden" name="id" value="{{ p.id }}"><input name="blocked_ids" value="{{ p.blocked_ids or '' }}" placeholder="e.g. 12345, 67890"><button class="sm">Save</button></form>
<p><form class="in" method="post"><input type="hidden" name="action" value="toggle"><input type="hidden" name="id" value="{{ p.id }}"><button class="sm">{{ 'Turn off' if p.active else 'Turn on' }}</button></form>
<form class="in" method="post" onsubmit="return confirm('Delete profile? Its keys stay but lose the profile.')"><input type="hidden" name="action" value="del_profile"><input type="hidden" name="id" value="{{ p.id }}"><button class="sm red">Delete</button></form></p>
</details>{% endfor %}</div>
{% else %}<p class="muted">No profile yet.</p>{% endfor %}
</div>
<div id="pb"></div>
<div id="sh" hidden style="position:fixed;inset:0;background:#000a;z-index:50;overflow:auto;padding:16px"><div class="card"><button type="button" id="sx">Close</button><div id="sc"></div></div></div>
<script>
(function(){var q=document.getElementById('pq'),f=document.getElementById('pf'),v=document.getElementById('pv'),out=document.getElementById('pb'),sh=document.getElementById('sh'),sc=document.getElementById('sc'),cur=null,home=null,tab=0;
var all=[].slice.call(document.querySelectorAll('.seat')).map(function(e){var d=e.dataset;return{e:e,q:d.q,m:d.mail,n:d.name,pin:d.pin,s:d.state,b:d.buyers,till:d.till}});
var C={free:'#0f766e',full:'#475569',off:'#7f1d1d'},W={free:'FREE',full:'BUSY',off:'OFF'};
function el(t,txt,css,into){var x=document.createElement(t);if(txt)x.textContent=txt;if(css)x.style.cssText=css;(into||out).appendChild(x);return x}
function close(){if(cur){home.appendChild(cur);cur=null}sh.hidden=true}
function open(p){close();home=p.e.parentNode;cur=p.e;cur.hidden=false;cur.open=true;sc.appendChild(cur);sh.hidden=false}
function item(p,txt,into,css,bg){var b=el('button',txt,'display:block;width:100%;text-align:left;white-space:pre-line;overflow-wrap:anywhere;font-size:17px;min-height:48px;background:'+(bg||C[p.s])+';color:#fff;'+(css||''),into);b.type='button';b.onclick=function(){open(p)};return b}
function full(p){return p.n+' · PIN '+p.pin+' · '+W[p.s]+(p.b?'\n'+p.b:'')}
function short(p){return p.n.replace('Profile ','P')+'\n'+W[p.s]}
function head(t,into){return el('h4',t,'margin:14px 0 6px;overflow-wrap:anywhere',into)}
function jump(t,sel){var b=el('button',t,'display:block;width:100%;min-height:80px;font-size:19px');b.type='button';b.onclick=function(){var x=document.querySelector(sel);if(x)x.scrollIntoView()}}
function groups(L){var g={};L.forEach(function(p){(g[p.m]=g[p.m]||[]).push(p)});return g}
function grid(n,into){return el('div','','display:grid;grid-template-columns:repeat('+n+',minmax(0,1fr));gap:6px',into)}
function box(t){return el('div','','border-radius:16px;padding:10px;'+t)}
function draw(){close();var k=+v.value,t=q.value.trim().toLowerCase(),L=all.filter(function(p){return p.q.indexOf(t)>-1&&(!f.checked||p.s==='free')});
out.textContent='';out.style.cssText='';var g=groups(L),M=Object.keys(g);
function byMail(fn){M.forEach(function(m){fn(m,g[m])})}
function free(a){return a.filter(function(p){return p.s==='free'}).length}
if(k===1)byMail(function(m,a){var d=el('details');d.open=!!t;el('summary',m+' ('+free(a)+' free)','padding:12px 0;font-size:17px',d);a.forEach(function(p){item(p,full(p),d)})});
else if(k===2)L.forEach(function(p){item(p,p.m+'\n'+full(p),out,'padding:18px;margin:10px 0;border-radius:18px')});
else if(k===3)byMail(function(m,a){head(m);a.forEach(function(p){item(p,p.n+' · '+(p.b||W[p.s]),out,'margin:2px 0;font-size:14px;min-height:40px')})});
else if(k===4)byMail(function(m,a){head(m);var r=grid(5);a.forEach(function(p){item(p,short(p),r,'text-align:center;padding:8px 2px;font-size:14px')})});
else if(k===5){if(tab>=M.length)tab=0;var r=el('div','','display:flex;gap:6px;overflow-x:auto');M.forEach(function(m,i){var b=el('button',m.split('@')[0],'width:auto;white-space:nowrap;opacity:'+(i===tab?1:.5),r);b.type='button';b.onclick=function(){tab=i;draw()}});if(M.length){head(M[tab]);g[M[tab]].forEach(function(p){item(p,full(p))})}}
else if(k===6){head('Busy (jo pehle khatam, wo upar)');L.filter(function(p){return p.till}).sort(function(a,b){return a.till<b.till?-1:1}).forEach(function(p){item(p,p.till+' · '+p.n+'\n'+p.m+'\n'+p.b)});head('Free');L.filter(function(p){return p.s==='free'}).forEach(function(p){item(p,p.n+' · '+p.m)})}
else if(k===7){if(!t){el('p','Upar search mein buyer, mail ya PIN likho.','font-size:19px');return}L.forEach(function(p){item(p,p.m+'\n'+full(p))})}
else if(k===8){jump('Free profiles: '+free(L),'#pb');out.lastChild.onclick=function(){f.checked=true;v.value=4;save();draw()};jump('Key banao','input[name=count]');jump('Profile jodo','#af');jump('Settings','input[name=otp_limit]')}
else if(k===9){out.style.cssText='background:#f6f8fb;color:#172033;padding:10px;border-radius:16px';byMail(function(m,a){head(m);a.forEach(function(p){item(p,full(p),out,'margin:8px 0;color:#172033;border:1px solid #cbd5e1;border-left:8px solid '+C[p.s],'#fff')})})}
else if(k===10){var r=grid(3);['free','full','off'].forEach(function(s){var c=el('div','','',r);head(W[s],c);L.filter(function(p){return p.s===s}).forEach(function(p){item(p,p.n.replace('Profile ','P')+'\n'+p.m.split('@')[0],c,'margin:4px 0;padding:8px 4px;font-size:13px')})})}
else if(k===11)byMail(function(m,a){var used=a.length-free(a),c=box('border:1px solid #8886;margin:10px 0');el('b',m+' · '+free(a)+' free','overflow-wrap:anywhere',c);var bar=el('div','','height:14px;background:#8884;border-radius:8px;margin:8px 0',c);el('div','','height:14px;border-radius:8px;background:#0f766e;width:'+used/a.length*100+'%',bar);var r=grid(5,c);a.forEach(function(p){item(p,p.n.replace('Profile ','P'),r,'text-align:center;padding:6px 2px')})});
else if(k===12){out.style.cssText='background:#0b141a;color:#e9edef;padding:10px;border-radius:16px';L.forEach(function(p){item(p,p.m+'\n'+full(p),out,'width:85%;margin:8px 0;border-radius:16px 16px 16px 2px;border-left:6px solid '+C[p.s],'#1f2c34')})}
else if(k===13){var c=box('background:#4338ca;color:#fff;font-size:24px');c.textContent=free(L)+' profiles free';L.forEach(function(p){item(p,p.m+'\n'+full(p),out,'margin:8px 0')});var n=el('div','','position:sticky;bottom:0;display:flex;gap:4px;background:var(--surface);padding:6px');[['Top','#pq'],['Add','#af'],['Keys','input[name=count]']].forEach(function(x){var b=el('button',x[0],'',n);b.type='button';b.onclick=function(){var e=document.querySelector(x[1]);if(e)e.scrollIntoView()}})}
else{out.style.cssText='background:#000;color:#d4f54a;padding:10px;border-radius:16px';var r=grid(2);L.forEach(function(p){item(p,p.n+'\n'+W[p.s]+'\n'+p.m.split('@')[0],r,'min-height:100px;border:1px solid #323724;color:'+(p.s==='free'?'#111':'#eee'),p.s==='free'?'#d4f54a':'#181b12')})}
if(!L.length)el('p','Kuch nahi mila.')}
function save(){try{localStorage.setItem('cdkview2',v.value)}catch(e){}}
try{v.value=localStorage.getItem('cdkview2')||'4'}catch(e){}
if(!v.value)v.value='4';
document.getElementById('sx').onclick=close;v.onchange=function(){save();draw()};q.oninput=draw;f.onchange=draw;draw()})();
</script>
</div>


<div class="card"><h3>Settings</h3>
<form method="post"><input type="hidden" name="action" value="save_settings">
<label style="display:flex;gap:8px;align-items:center"><input type="checkbox" name="one" value="1" style="width:auto" {{ 'checked' if cfg.one }}> One buyer per profile (hard rule - a profile never gets a 2nd active buyer)</label>
<label>OTPs one new key can get <span class="hint">only for keys made from now</span></label><input name="otp_limit" type="number" min="1" value="{{ cfg.otp_limit }}">
<label>Test user IDs <span class="hint">Telegram IDs, comma separated - their orders do not count in profit / revenue</span></label><input name="test_ids" value="{{ cfg.test_ids }}" placeholder="e.g. 123456789">
<button type="submit" class="green">Save settings</button></form></div>

<div class="card"><h3>Mail-wise "Don't give to" <span class="hint">all profiles of that mail</span></h3>
<p class="muted">Telegram IDs added here will never get ANY profile of that mail (redeemer or purchaser). Already redeemed keys are not changed.</p>
{% for m in mails %}<form method="post" style="display:flex;gap:6px;align-items:center;margin:6px 0;flex-wrap:wrap"><input type="hidden" name="action" value="set_mail_blocked"><input type="hidden" name="mail_id" value="{{ m.id }}"><span style="min-width:180px">{{ m.email }}</span><input name="blocked_ids" value="{{ m.blocked or '' }}" placeholder="e.g. 12345, 67890" style="min-width:160px;flex:1"><button class="sm">Save</button></form>{% else %}<p class="muted">No mails yet.</p>{% endfor %}</div>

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
                if act == "add_many":
                    mid = int(f["mail_id"]); n = 0
                    for i in range(1, 6):
                        name = f"Profile {i}"
                        if f.get(f"p{i}") and not c.execute("SELECT 1 FROM cdk_profiles WHERE mail_id=? AND profile=?", (mid, name)).fetchone():
                            c.execute("INSERT INTO cdk_profiles(mail_id,profile,passcode,slots,created_at) VALUES(?,?,?,?,?)",
                                      (mid, name, f.get(f"pin{i}", "").strip()[:40], DEFAULT_SLOTS, _now()))
                            n += 1
                    c.commit(); flash(f"{n} profile(s) added." if n else "Tick at least one new profile.")
                elif act == "add_profile":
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
        for p in c.execute("""SELECT p.*, COALESCE(NULLIF(m.login_email,''), m.email) AS email, m.email AS inbox FROM cdk_profiles p LEFT JOIN otp_mails m ON m.id=p.mail_id
                              ORDER BY COALESCE(NULLIF(m.login_email,''), m.email), p.profile, p.id""").fetchall():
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
        rows = c.execute("""SELECT k.*, p.profile, COALESCE(NULLIF(m.login_email,''), m.email) AS email, pp.profile AS pin_name FROM cdk_keys k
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
        for r in c.execute("""SELECT k.*, p.profile, COALESCE(NULLIF(m.login_email,''), m.email) AS email FROM cdk_keys k
                              LEFT JOIN cdk_profiles p ON p.id=k.profile_id LEFT JOIN otp_mails m ON m.id=p.mail_id
                              WHERE k.redeemed_at IS NOT NULL ORDER BY k.redeemed_at DESC LIMIT 30""").fetchall():
            d = dict(r)
            d["code"] = _fmt_key(r["code"]); d["when"] = _ist(r["redeemed_at"]); d["till"] = _ist(r["expires_at"])
            redeems.append(d)
        n_new = c.execute("SELECT COUNT(*) FROM cdk_keys WHERE status='new'").fetchone()[0]
        n_act = c.execute("SELECT COUNT(*) FROM cdk_keys WHERE status='used' AND expires_at>?", (now,)).fetchone()[0]
        mails = [dict(m, blocked=get_setting(c, f"cdk_mail_blocked_{m['id']}", ""))
                 for m in c.execute("SELECT id, CASE WHEN COALESCE(login_email,'') NOT IN ('', email) THEN login_email || ' (inbox: ' || email || ')' ELSE email END AS email FROM otp_mails ORDER BY COALESCE(NULLIF(login_email,''), email)").fetchall()]
        return web.render_str(ADMIN, profiles=profiles, keys=keys, redeems=redeems, f=flt, new_keys=new_keys, mails=mails,
                              n_new=n_new, n_act=n_act, free_slots=free_slots,
                              slots=DEFAULT_SLOTS, days=DEFAULT_DAYS, otp_limit=otp_limit(c), cfg=cfg)
    finally:
        c.close()


def register(app):
    app.register_blueprint(admin_bp)          # /cdk-admin only; customer website removed (use cdk_bot)
