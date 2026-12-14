import hashlib
import json
import secrets
import reseller_api
from flask import Blueprint, request, redirect, url_for, flash, render_template_string

admin_api = Blueprint('reseller_admin', __name__)


def _clean_date(v):
    """'YYYY-MM-DD' or None."""
    from datetime import datetime
    try:
        return datetime.strptime((v or '').strip(), '%Y-%m-%d').strftime('%Y-%m-%d')
    except ValueError:
        return None

PAGE = r"""{% extends 'base.html' %}{% block body %}
<style>
.api-hero{display:flex;justify-content:space-between;align-items:flex-start;gap:18px;flex-wrap:wrap;padding:22px;border-radius:18px;background:linear-gradient(135deg,#102b35,#142034);color:#f5fbff;margin-bottom:18px;border:1px solid #294353}
.api-hero h2{margin:0 0 7px;color:#fff}.api-hero p{margin:0;color:#b6c7d5;max-width:640px}.api-chip{border:1px solid #386b62;color:#78e5c8;background:#13382f;padding:6px 10px;border-radius:99px;font-size:12px;font-weight:800;white-space:nowrap}
.api-grid{display:grid;grid-template-columns:minmax(0,1.15fr) minmax(280px,.85fr);gap:16px;margin-bottom:16px}.api-card{border:1px solid var(--line);border-radius:15px;padding:20px;background:var(--surface);min-width:0}.api-card h3{font-size:17px;margin-bottom:5px}.api-card .sub{color:var(--muted);font-size:13px;margin-bottom:16px}.api-form{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}.api-form .wide{grid-column:1/-1}.api-form label{display:block;font-size:13px;font-weight:700;margin-bottom:5px}.api-form input{width:100%;min-width:0}.api-form button{width:100%;padding:11px}.api-endpoints{display:grid;gap:9px}.api-endpoint{display:flex;align-items:center;gap:9px;flex-wrap:wrap;border:1px solid var(--line);border-radius:10px;padding:10px}.api-method{font-size:10px;font-weight:900;padding:3px 6px;border-radius:5px;background:var(--accent-soft);color:var(--link)}.api-endpoint code{overflow-wrap:anywhere}.api-note{font-size:12px;color:var(--muted);margin-top:12px}.api-table form{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin:4px 0}.api-table input{min-width:85px;width:100px}.api-table button{white-space:nowrap}.api-actions{display:grid;gap:6px}.api-empty{padding:20px;text-align:center;color:var(--muted)}@media(max-width:760px){.api-grid{grid-template-columns:1fr}.api-form{grid-template-columns:1fr}.api-form .wide{grid-column:auto}.api-hero{padding:18px}.api-card{padding:15px}.api-table table{min-width:760px}}
.rs-wrap{margin-bottom:18px}.rs-head h3{font-size:19px;margin:0 0 4px}.rs-head .sub{color:var(--muted);font-size:13px;margin:0 0 14px}
.rs-stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin-bottom:14px}.rs-stat{border:1px solid var(--line);background:var(--surface);border-radius:14px;padding:12px 14px}.rs-stat span{display:block;font-size:24px;font-weight:800;line-height:1.1}.rs-stat small{color:var(--muted);font-size:12px}.rs-stat.warn{border-color:#8a5a1f;background:rgba(240,165,60,.10)}

.rs-card{border:1px solid var(--line);background:var(--surface);border-radius:18px;padding:16px;display:flex;flex-direction:column;gap:12px;min-width:0}.rs-card.off{opacity:.62}
.rs-top{display:flex;align-items:center;gap:12px}.rs-avatar{width:42px;height:42px;border-radius:13px;background:linear-gradient(135deg,#1f8f7a,#2b6cb0);color:#fff;font-weight:800;font-size:18px;display:flex;align-items:center;justify-content:center;flex:none}
.rs-id{flex:1;min-width:0}.rs-id strong{display:block;overflow-wrap:anywhere;font-size:16px}.rs-tg{font-size:12px;color:var(--muted);margin-top:2px}.rs-tg code{font-size:13px;color:inherit;background:var(--accent-soft);padding:1px 6px;border-radius:6px;user-select:all}.rs-tg.unl{color:#e0a040;font-weight:700}
.rs-pill{font-size:11px;font-weight:800;padding:4px 10px;border-radius:99px;flex:none}.rs-pill.on{background:#d9f7e8;color:#126b45}.rs-pill.no{background:#fde2e2;color:#a12424}
.rs-bal{border-radius:14px;background:var(--accent-soft);padding:12px 14px}.rs-bal small{color:var(--muted);font-size:12px}.rs-amt{font-size:30px;font-weight:800;letter-spacing:-.5px;line-height:1.15}
.rs-warn{font-size:12.5px;line-height:1.45;border-radius:12px;padding:10px 12px;background:rgba(240,165,60,.13);border:1px solid #8a5a1f;color:#f0c27a}.rs-warn.soft{background:transparent;border-color:var(--line);color:var(--muted)}
.rs-acts{display:grid;gap:10px}.rs-acts form{margin:0}.rs-acts label{display:block;font-size:12px;font-weight:700;color:var(--muted);margin-bottom:4px}
.rs-foot{font-size:11px;color:var(--muted);margin-top:auto}
@media(max-width:760px){.rs-stats{grid-template-columns:repeat(2,minmax(0,1fr))}.rs-grid{grid-template-columns:1fr}}
.rs-bots{border:1px dashed var(--line);border-radius:14px;padding:10px 12px;display:grid;gap:8px}.rs-bots small{color:var(--muted);font-size:12px;font-weight:700}.rs-chips{display:flex;flex-wrap:wrap;gap:6px}.rs-chip{display:inline-flex;align-items:center;gap:4px;margin:0;border-radius:99px;background:var(--accent-soft);padding:3px 4px 3px 10px}.rs-chip code{font-size:13px;color:inherit;background:none;padding:0;user-select:all}.rs-chip button{border:0;background:transparent;color:var(--muted);padding:0 7px;min-width:0;font-size:16px;line-height:1;cursor:pointer}.rs-chip.dupe{outline:1px solid #8a5a1f}.rs-none{font-size:12px;color:var(--muted)}
.rs-wrap{min-width:0;max-width:100%}
.rs-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,340px),1fr));gap:14px}
.rs-card,.rs-acts,.rs-acts form,.rs-bots{min-width:0;max-width:100%;box-sizing:border-box}
.rs-card .rs-row{display:grid!important;grid-template-columns:minmax(0,1fr) auto;gap:8px;align-items:stretch;width:100%}
.rs-card .rs-row input{width:100%!important;min-width:0!important;max-width:none!important;height:46px;box-sizing:border-box;padding:0 12px;font-size:16px}
.rs-card .rs-row button{width:auto!important;min-width:84px;height:46px;padding:0 16px;margin:0;flex:none}
.rs-card .rs-toggle{display:block;width:100%!important;height:46px}

/* Premium reseller workspace refresh */
.api-hero{position:relative;overflow:hidden;isolation:isolate;min-height:150px;padding:28px 30px;border-radius:22px;background:radial-gradient(ellipse at 88% 8%,rgba(212,245,74,.19),transparent 34%),linear-gradient(120deg,#10150d 0%,#1c2816 58%,#26351a 100%);border:1px solid rgba(212,245,74,.20);box-shadow:0 18px 45px -30px #0009}
.api-hero:after{content:"";position:absolute;z-index:-1;width:230px;height:230px;border:1px solid rgba(212,245,74,.13);border-radius:50%;right:7%;top:-115px;box-shadow:0 0 0 24px rgba(212,245,74,.025),0 0 0 48px rgba(212,245,74,.02)}
.api-eyebrow{font-size:10px;letter-spacing:2px;font-weight:900;color:#d4f54a;margin-bottom:10px}.api-hero h2{font-size:clamp(24px,3vw,32px);letter-spacing:-.8px;margin-bottom:8px}.api-hero p{font-size:14px;line-height:1.6;color:#c0c9b4}.api-chip{padding:8px 13px;border-radius:99px;background:rgba(212,245,74,.10);border-color:rgba(212,245,74,.28);color:#e1f89a}.api-chip i{display:inline-block;width:7px;height:7px;border-radius:50%;background:#a9e85a;margin-right:7px;box-shadow:0 0 0 4px rgba(169,232,90,.12)}
.api-card{border-radius:19px;padding:21px;box-shadow:var(--shadow);transition:border-color .18s,transform .18s}.api-card h3,.rs-head h3{letter-spacing:-.35px}.api-card .sub{line-height:1.55}.api-grid{gap:18px}.api-form input,.rs-row input{border-radius:11px}.api-form button,.api-table button,.rs-row button,.rs-toggle{border-radius:11px;transition:transform .15s,filter .15s}.api-form button:hover,.api-table button:hover,.rs-row button:hover,.rs-toggle:hover{transform:translateY(-1px);filter:brightness(1.06)}
.api-endpoint{background:var(--bg);border-radius:12px;padding:11px 12px}.api-method{min-width:38px;text-align:center;letter-spacing:.4px}.api-endpoint code{font-size:12px}.api-table table{border-collapse:separate;border-spacing:0;width:100%}.api-table th{font-size:10px;letter-spacing:.7px;text-transform:uppercase}.api-table td{vertical-align:top;padding:13px 10px}.api-table tr td:first-child strong{font-variant-numeric:tabular-nums}.api-table form{padding:10px;border:1px solid var(--line);border-radius:12px;background:var(--bg)}
.rs-wrap{padding-top:4px}.rs-head{display:flex;align-items:end;justify-content:space-between;gap:12px;margin:8px 0 14px}.rs-head h3{font-size:21px}.rs-head .sub{line-height:1.5}.rs-stats{gap:12px;margin-bottom:18px}.rs-stat{position:relative;overflow:hidden;border-radius:16px;padding:16px 17px;box-shadow:var(--shadow)}.rs-stat:after{content:"";position:absolute;width:54px;height:54px;border:1px solid var(--line);border-radius:50%;right:-18px;top:-20px}.rs-stat span{font-size:27px;letter-spacing:-.8px;font-variant-numeric:tabular-nums}.rs-stat small{display:block;margin-top:5px;letter-spacing:.2px}.rs-stat.warn{border-color:rgba(240,165,60,.45)}
.rs-grid{gap:16px}.rs-card{border-radius:19px;padding:17px;gap:14px;box-shadow:var(--shadow);transition:transform .18s,border-color .18s,box-shadow .18s}.rs-card:hover{transform:translateY(-2px);border-color:var(--line2);box-shadow:0 14px 32px -24px #0008}.rs-card.off{filter:saturate(.55)}.rs-avatar{width:46px;height:46px;border-radius:15px;background:linear-gradient(145deg,#d4f54a,#729b2d);color:#18200e;box-shadow:0 5px 14px rgba(120,160,40,.2)}.rs-id strong{font-size:16px;letter-spacing:-.2px}.rs-pill{padding:5px 11px;letter-spacing:.25px}.rs-bal{border:1px solid var(--line);border-radius:15px;padding:13px 15px}.rs-amt{font-size:32px;letter-spacing:-1px;font-variant-numeric:tabular-nums}.rs-bots{border-radius:14px;background:var(--bg)}.rs-chip{border:1px solid var(--line)}.rs-acts{gap:11px}.rs-acts form{padding:11px;border:1px solid var(--line);border-radius:13px;background:var(--bg)}.rs-acts label{letter-spacing:.2px}.rs-card .rs-row input{height:43px}.rs-card .rs-row button{height:43px;min-width:76px}.rs-card .rs-toggle{height:44px}.rs-foot{padding-top:5px;border-top:1px solid var(--line)}
@media(max-width:760px){.api-hero{padding:21px;min-height:0}.api-hero:after{right:-80px}.api-card{padding:16px}.rs-stats{gap:8px}.rs-stat{padding:13px}.rs-stat span{font-size:23px}.rs-head{align-items:start}.api-table form{padding:8px}}
@media(prefers-reduced-motion:reduce){.rs-card,.api-form button,.api-table button,.rs-row button,.rs-toggle{transition:none}.rs-card:hover{transform:none}}
</style>
<div class="api-hero"><div><div class="api-eyebrow">PARTNER CONTROL CENTER</div><h2>Reseller management</h2><p>Manage partner access, pricing, wallet balances and order fulfilment from one place.</p></div><span class="api-chip"><i></i> API v1 · JSON</span></div>
<section class="api-card" style="margin-bottom:16px"><div class="page-head"><div><h3>Seller availability</h3><p class="sub" style="margin:4px 0 0">Reseller bots can check this status before showing a Request OTP button.</p></div><span class="badge" style="background:{{ '#d9f7e8' if online else '#fde2e2' }};color:{{ '#126b45' if online else '#a12424' }}">{{ 'ONLINE' if online else 'OFFLINE' }}</span></div><form method="post" class="inline"><input type="hidden" name="action" value="presence"><input type="hidden" name="online" value="{{ 0 if online else 1 }}"><button class="{{ 'red' if online else 'green' }}" style="max-width:220px">{{ 'Go Offline' if online else 'I’m Online — Accept OTP Requests' }}</button><span class="muted">{{ presence_updated or 'Not changed yet' }}</span></form></section>
<div class="api-grid"><section class="api-card"><h3>Create reseller</h3><p class="sub">Generate a private API key for a new reseller.</p>
<form method="post" class="api-form"><input type="hidden" name="action" value="create">
<div class="wide"><label>Reseller name</label><input name="name" required maxlength="80" placeholder="e.g. Partner Shop"></div>
<div class="wide"><label>Telegram user ID <span class="muted">(required; the reseller API uses this user's bot wallet)</span></label><input name="user_id" type="number" required placeholder="e.g. 7095639003"></div>
<div><label>Discount from base price (%)</label><input name="discount" type="number" min="0" max="90" step="0.1" value="0"></div>
<div style="display:flex;align-items:end"><button type="submit">Create API key</button></div></form>
<p class="api-note">The key is shown after creation. Copy it privately; never post it in a public channel.</p></section>
<section class="api-card"><h3>Connection details</h3><p class="sub">Use these endpoints in your reseller software.</p><div class="api-endpoints">
<div class="api-endpoint"><span class="api-method">GET</span><code>/api/v1/products</code></div><div class="api-endpoint"><span class="api-method">GET</span><code>/api/v1/balance</code></div><div class="api-endpoint"><span class="api-method">POST</span><code>/api/v1/orders</code></div><div class="api-endpoint"><span class="api-method">GET</span><code>/api/v1/orders</code></div><div class="api-endpoint"><span class="api-method">GET</span><code>/api/v1/seller-status</code></div><div class="api-endpoint"><span class="api-method">POST</span><code>/api/v1/orders/ORDER_ID/request-otp</code></div></div>
<p class="api-note">Authentication: <code>Authorization: Bearer YOUR_KEY</code> or <code>X-API-Key: YOUR_KEY</code>. Full setup guide: <a href="/api/docs" target="_blank" rel="noopener">open API documentation ↗</a>.</p></section></div>
<section class="api-card" style="margin-bottom:16px"><h3>Made-to-order queue</h3><p class="sub">Order aane par pending rahega. Pehle OTP bhej, phir profile aur PIN. OTP requests reseller bot se aayengi only when you are online.</p><div class="scroll api-table"><table>
<tr><th>Order</th><th>Product</th><th>Reseller</th><th>Qty</th><th>Customer reference</th><th>Contact</th><th>Status / Action</th></tr>
{% for o in mto_orders %}<tr><td><strong>{{o.id}}</strong><div class="muted">{{o.created_at}}</div></td><td>{{o.product_name}}</td><td>{{o.reseller_name}}</td><td>{{o.quantity}}</td><td>{{o.customer_ref or '-'}}</td><td>{{o.contact or '-'}}</td><td>
{% if o.status in ('processing','otp_requested','otp_ready') %}<form method="post" action="{{url_for('reseller_admin.resellers')}}"><input type="hidden" name="action" value="complete_simple"><input type="hidden" name="order_id" value="{{o.id}}"><label>Product ready? Delivery details (1 line per item)</label><textarea name="details" required maxlength="5000" rows="2" placeholder="email:password / link / code"></textarea><button class="green" type="submit" onclick="return confirm('Mark DONE and send to reseller customer?')">Done - send to reseller</button></form><hr>{% endif %}
{% if o.status in ('processing','otp_requested') %}<form method="post" action="{{url_for('reseller_admin.resellers')}}"><input type="hidden" name="action" value="send_otp"><input type="hidden" name="order_id" value="{{o.id}}"><label>OTP to send first</label><input name="otp" required maxlength="500" autocomplete="off" placeholder="Enter current OTP"><button class="green" type="submit" {% if not online %}disabled{% endif %}>Send OTP to reseller API</button></form>{% if not online %}<div class="muted">Set status online to accept/request OTP.</div>{% endif %}
{% elif o.status == 'otp_ready' %}<span class="badge">OTP sent</span><form method="post" action="{{url_for('reseller_admin.resellers')}}"><input type="hidden" name="action" value="complete_mto"><input type="hidden" name="order_id" value="{{o.id}}"><label>Profile / login details</label><textarea name="profile" required maxlength="5000" rows="2" placeholder="Profile details"></textarea><label>PIN</label><input name="pin" required maxlength="1000" autocomplete="off" placeholder="Enter PIN"><button class="green" type="submit" onclick="return confirm('Publish profile and PIN to this reseller order?')">Send Profile + PIN & Complete</button></form>
{% else %}<span class="badge">{{o.status}}</span><details><summary>Delivered details</summary><p><b>OTP:</b> <code>{{o.otp_text or '—'}}</code></p><p><b>Profile:</b> <pre style="white-space:pre-wrap;overflow-wrap:anywhere">{{o.profile_text or '—'}}</pre></p><p><b>PIN:</b> <code>{{o.pin_text or '—'}}</code></p></details>{% endif %}</td></tr>
{% else %}<tr><td colspan="7"><div class="api-empty">No made-to-order reseller orders yet.</div></td></tr>{% endfor %}
</table></div><p class="api-note">The reseller bot must poll <code>GET /api/v1/orders/ORDER_ID</code>: status <code>otp_ready</code> means send OTP; status <code>completed</code> means send profile and PIN. It can check <code>GET /api/v1/seller-status</code> for online/offline.</p></section>
<section class="api-card" style="margin-bottom:16px"><h3>🏷️ Special product discounts</h3>
<p class="sub">Sirf kuch products pe discount do — kisi ek reseller ko ya sab resellers ko. Yeh reseller ke normal “Discount %” se upar chalta hai. Bulk discount ke liye <b>Min qty</b> badhao (e.g. 1 pe 5%, 10 pe 15%).</p>
<form method="post" class="api-form"><input type="hidden" name="action" value="rule_add">
<div><label>Reseller</label><select name="rule_reseller"><option value="0">All resellers</option>{% for r in rows %}<option value="{{r.id}}">{{r.name}} (#{{r.id}})</option>{% endfor %}</select></div>
<div><label>Product</label><select name="rule_product" required>{% for p in rule_products %}<option value="{{p.id}}">{{p.name}} — ${{'%.2f'|format(p.price)}}{{ '' if p.active else ' (off)' }}</option>{% endfor %}</select></div>
<div><label>Discount type</label><select name="rule_mode"><option value="percent">Percent off (%)</option><option value="fixed">Fixed price per piece ($)</option></select></div>
<div><label>Value</label><input name="rule_value" type="number" step="0.01" min="0.01" required placeholder="e.g. 10 or 1.50"></div>
<div><label>Min quantity <span class="muted">(1 = always)</span></label><input name="rule_min_qty" type="number" min="1" max="1000" value="1"></div>
<div><label>Note <span class="muted">(optional)</span></label><input name="rule_note" maxlength="120" placeholder="e.g. Eid offer"></div>
<div><label>Valid until <span class="muted">(optional, last day)</span></label><input name="rule_until" type="date"></div>
<div style="display:flex;align-items:end"><button type="submit">Save discount rule</button></div></form>
<details style="margin-top:14px"><summary><b>Poori category pe discount ek saath</b></summary>
<form method="post" class="api-form" style="margin-top:10px"><input type="hidden" name="action" value="rule_add_category">
<div><label>Reseller</label><select name="rule_reseller"><option value="0">All resellers</option>{% for r in rows %}<option value="{{r.id}}">{{r.name}} (#{{r.id}})</option>{% endfor %}</select></div>
<div><label>Category</label><select name="rule_category" required>{% for cat in rule_categories %}<option value="{{cat}}">{{cat}}</option>{% endfor %}</select></div>
<div><label>Percent off (%)</label><input name="rule_value" type="number" step="0.1" min="0.1" max="90" required></div>
<div><label>Min quantity</label><input name="rule_min_qty" type="number" min="1" max="1000" value="1"></div>
<div><label>Note</label><input name="rule_note" maxlength="120"></div>
<div><label>Valid until</label><input name="rule_until" type="date"></div>
<div class="wide"><button type="submit" onclick="return confirm('Is category ke har active product pe rule lagega. Continue?')">Apply to whole category</button></div></form></details>
<div class="scroll api-table" style="margin-top:14px"><table>
<tr><th>Reseller</th><th>Product</th><th>Shop price</th><th>Rule</th><th>Min qty</th><th>Reseller pays</th><th>Valid until</th><th>Note</th><th></th></tr>
{% for x in rules %}<tr class="{{ '' if x.active else 'muted' }}"><td>{{ x.reseller_name }}</td><td>{{ x.product_name }}</td><td>${{'%.2f'|format(x.base)}}</td>
<td>{% if x.mode=='fixed' %}Fixed ${{'%.2f'|format(x.value)}}{% else %}{{ '%g'|format(x.value) }}% off{% endif %}</td><td>{{ x.min_qty }}+</td>
<td><b>${{'%.2f'|format(x.pays)}}</b>{% if x.pays > x.base %} <span class="badge" style="background:#fde2e2;color:#a12424">above shop price</span>{% endif %}</td><td>{% if x.valid_until %}{{ x.valid_until }}{% if x.expired %} <span class="badge" style="background:#fde2e2;color:#a12424">expired</span>{% endif %}{% else %}—{% endif %}</td><td>{{ x.note or '' }}</td>
<td style="white-space:nowrap"><form method="post" class="inline"><input type="hidden" name="action" value="rule_toggle"><input type="hidden" name="rule_id" value="{{x.id}}"><button class="{{ 'red' if x.active else 'green' }}">{{ 'Pause' if x.active else 'Resume' }}</button></form>
<form method="post" class="inline" onsubmit="return confirm('Delete this discount rule?')"><input type="hidden" name="action" value="rule_delete"><input type="hidden" name="rule_id" value="{{x.id}}"><button class="red">Delete</button></form></td></tr>
{% else %}<tr><td colspan="9"><div class="api-empty">No special discounts yet.</div></td></tr>{% endfor %}
</table></div>
<p class="api-note">Priority: <b>is reseller + product ka rule</b> → <b>All resellers + product ka rule</b> → reseller ka normal Discount %. Reseller ko API (<code>/api/v1/products</code>) me discounted <code>price</code>, <code>original_price</code>, <code>discount_percent</code> aur <code>price_tiers</code> dikhte hain.</p></section>
<section class="api-card" style="margin-bottom:16px"><h3>🙈 Hide products from resellers</h3>
<p class="sub">Jo product kisi reseller ko nahi dikhana, yahan chhupa do. Hidden product API list me nahi aata aur order bhi nahi ho sakta.</p>
<form method="post" class="api-form"><input type="hidden" name="action" value="hide_add">
<div><label>Reseller</label><select name="hide_reseller"><option value="0">All resellers</option>{% for r in rows %}<option value="{{r.id}}">{{r.name}} (#{{r.id}})</option>{% endfor %}</select></div>
<div><label>Product</label><select name="hide_product" required>{% for p in rule_products %}<option value="{{p.id}}">{{p.name}}</option>{% endfor %}</select></div>
<div class="wide"><button type="submit">Hide product</button></div></form>
<div class="rs-chips" style="margin-top:12px">{% for h in hidden %}<form method="post" class="rs-chip"><input type="hidden" name="action" value="hide_remove"><input type="hidden" name="hide_reseller" value="{{h.reseller_id}}"><input type="hidden" name="hide_product" value="{{h.product_id}}"><span>{{h.product_name}} → <b>{{h.reseller_name}}</b></span><button title="Show again" aria-label="Show again">×</button></form>{% else %}<span class="rs-none">Nothing hidden.</span>{% endfor %}</div></section>
<section class="api-card" style="margin-bottom:16px"><h3>📥 Reseller orders export</h3><p class="sub">Saare reseller orders (date, reseller, product, qty, price, amount, status) CSV me download karo.</p><a href="{{ url_for('reseller_admin.orders_csv') }}"><button type="button" style="max-width:240px">Download CSV</button></a></section>
<section class="rs-wrap">
<div class="rs-head"><div><h3>Reseller accounts</h3><p class="sub">Each reseller is matched by <b>API key → Telegram ID → bot wallet</b>. The name is only a label.</p></div></div>
<div class="rs-stats">
<div class="rs-stat"><span>{{ rows|length }}</span><small>Resellers</small></div>
<div class="rs-stat"><span>{{ rows|selectattr('active')|list|length }}</span><small>Active</small></div>
<div class="rs-stat"><span>{{ rows|selectattr('user_id')|list|length }}</span><small>Wallet linked</small></div>
<div class="rs-stat {{ 'warn' if rows|rejectattr('user_id')|list|length }}"><span>{{ rows|rejectattr('user_id')|list|length }}</span><small>Not linked</small></div>
</div>
<div class="rs-grid">
{% for r in rows %}
<article class="rs-card {{ '' if r.active else 'off' }}">
<div class="rs-top">
<div class="rs-avatar">{{ (r.name or '?')[:1]|upper }}</div>
<div class="rs-id"><strong>{{r.name}}</strong>
{% if r.user_id %}<div class="rs-tg">Telegram ID <code>{{r.user_id}}</code></div>{% else %}<div class="rs-tg unl">Not linked to a Telegram ID</div>{% endif %}</div>
<span class="rs-pill {{ 'on' if r.active else 'no' }}">{{'Active' if r.active else 'Disabled'}}</span>
</div>
<div class="rs-bots"><small>Bot IDs</small>
<div class="rs-chips">{% for b in r.bots %}<form method="post" class="rs-chip {{ 'dupe' if b in r.bot_warn else '' }}"><input type="hidden" name="action" value="remove_bot"><input type="hidden" name="reseller_id" value="{{r.id}}"><input type="hidden" name="bot_id" value="{{b}}"><code>{{b}}</code><button title="Remove" aria-label="Remove bot ID {{b}}" onclick="return confirm('Remove bot ID {{b}}?')">×</button></form>{% else %}<span class="rs-none">none added</span>{% endfor %}</div>
{% if r.bot_warn %}<div class="rs-warn">⚠️ {{ r.bot_warn|join(', ') }} also exists as its own reseller account. Disable that extra account to avoid confusion.</div>{% endif %}
<form method="post" class="rs-row"><input type="hidden" name="action" value="add_bot"><input type="hidden" name="reseller_id" value="{{r.id}}"><input name="bot_id" type="number" required placeholder="Add bot ID" aria-label="Add bot ID"><button>Add</button></form></div>
<div class="rs-bal"><small>{{ 'Bot wallet balance' if r.user_id else 'Separate API balance' }}</small><div class="rs-amt">${{'%.2f'|format(r.wallet if r.user_id else r.balance)}}</div></div>
{% if r.dup %}<div class="rs-warn">⚠️ Another linked account has this same name. Make sure the reseller's bot uses the key of the <b>linked</b> one, otherwise it will show no balance.</div>{% elif not r.user_id %}<div class="rs-warn soft">This account has its own balance. Link a Telegram ID to use the bot wallet automatically.</div>{% endif %}
<div class="rs-acts">
<form method="post"><label>Discount %</label><div class="rs-row"><input type="hidden" name="action" value="discount"><input type="hidden" name="reseller_id" value="{{r.id}}"><input name="discount" type="number" min="0" max="90" step="0.1" value="{{r.price_discount}}" aria-label="Discount percentage"><button>Save</button></div></form>
<form method="post"><label>Add balance</label><div class="rs-row"><input type="hidden" name="action" value="topup"><input type="hidden" name="reseller_id" value="{{r.id}}"><input name="amount" type="number" min="0.01" step="0.01" required placeholder="Amount" aria-label="Top-up amount"><button>Add</button></div></form>
{% if not r.user_id %}<form method="post"><label>Link bot wallet</label><div class="rs-row"><input type="hidden" name="action" value="link"><input type="hidden" name="reseller_id" value="{{r.id}}"><input name="user_id" type="number" required placeholder="Telegram ID" aria-label="Telegram ID"><button>Link</button></div></form>{% endif %}
<form method="post"><input type="hidden" name="action" value="toggle"><input type="hidden" name="reseller_id" value="{{r.id}}"><button class="rs-toggle {{ 'red' if r.active else 'green' }}">{{'Disable access' if r.active else 'Enable access'}}</button></form>
</div>
<div class="rs-foot">📦 {{ r.orders }} orders · 💸 spent ${{ '%.2f'|format(r.spent) }}{% if r.last_order %} · last order {{ r.last_order[:10] }}{% endif %}<br>ID #{{r.id}} · created {{ (r.created_at or '')[:10] }}</div>
</article>
{% else %}<div class="api-empty">No resellers yet. Create your first reseller above.</div>{% endfor %}
</div></section>
<script>
// While the reseller dashboard is open, refresh the seller-online heartbeat.
(function(){
  function beat(){fetch("/reseller-admin/presence-heartbeat",{method:"POST",credentials:"same-origin",headers:{"X-Requested-With":"fetch"}}).catch(function(){});}
  beat(); setInterval(beat,60000);
})();
</script>
{% endblock %}"""


def register(app, db):
    @admin_api.route('/resellers', methods=['GET', 'POST'])
    def resellers():
        if request.method == 'POST':
            action = request.form.get('action', 'create')
            if action == 'presence':
                online = 1 if request.form.get('online') == '1' else 0
                oc = reseller_api.connect()
                try:
                    oc.execute("INSERT INTO api_shop_presence(id,online,updated_at) VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET online=excluded.online,updated_at=excluded.updated_at", (online, reseller_api.now()))
                    oc.commit()
                    flash('Seller status set to ' + ('ONLINE. Reseller bots can now show Request OTP.' if online else 'OFFLINE. New OTP requests are blocked.'))
                finally:
                    oc.close()
                return redirect(url_for('reseller_admin.resellers'))
            c = db.conn()
            try:
                if action == 'create':
                    name = request.form.get('name', '').strip()[:80]
                    try: tg_check = int(request.form.get('user_id', '').strip() or 0)
                    except ValueError: tg_check = 0
                    if not name:
                        flash('Reseller name is required.', 'err')
                    elif tg_check <= 0:
                        flash('Telegram user ID is required, so the reseller always uses their bot wallet.', 'err')
                    else:
                        key = reseller_api._new_key()
                        try: discount = float(request.form.get('discount', '0') or 0)
                        except ValueError: discount = 0
                        discount = max(0.0, min(90.0, discount))
                        try: tg = int(request.form.get('user_id', '').strip() or 0) or None
                        except ValueError: tg = None
                        try:
                            reseller_api.init_schema()   # makes sure the key_enc column exists
                            c.execute('INSERT INTO api_resellers(name,key_hash,balance,active,price_discount,created_at,user_id,key_enc) VALUES(?,?,0,1,?,?,?,?)',
                                      (name, hashlib.sha256(key.encode()).hexdigest(), discount, db._now(), tg, reseller_api._encrypt_key(key)))
                            c.commit()
                            flash('NEW API KEY (copy now; it will not be shown again): ' + key)
                        except Exception:
                            flash('That Telegram ID already has a reseller account.', 'err')
                elif action == 'send_otp':
                    order_id = request.form.get('order_id', '').strip()[:80]
                    otp = request.form.get('otp', '').strip()[:500]
                    if not order_id or not otp:
                        flash('Order ID and OTP are required.', 'err')
                    else:
                        oc = reseller_api.connect()
                        try:
                            oc.execute('BEGIN IMMEDIATE')
                            order = oc.execute("SELECT * FROM api_reseller_orders WHERE id=? AND status IN ('processing','otp_requested')", (order_id,)).fetchone()
                            if not order:
                                oc.rollback(); flash('Order is not waiting for OTP.', 'err')
                            else:
                                oc.execute("UPDATE api_reseller_orders SET otp_text=?,status='otp_ready' WHERE id=?", (otp, order_id))
                                oc.commit()
                                flash('OTP saved for this order. The reseller bot can now fetch it and send it to its customer.')
                        except Exception:
                            oc.rollback(); flash('Could not save OTP. Check server logs.', 'err')
                        finally:
                            oc.close()
                elif action == 'complete_mto':
                    order_id = request.form.get('order_id', '').strip()[:80]
                    profile = request.form.get('profile', '').strip()[:5000]
                    pin = request.form.get('pin', '').strip()[:1000]
                    if not order_id or not profile or not pin:
                        flash('Order ID, profile details and PIN are required.', 'err')
                    else:
                        oc = reseller_api.connect()
                        try:
                            oc.execute('BEGIN IMMEDIATE')
                            order = oc.execute("SELECT * FROM api_reseller_orders WHERE id=? AND status='otp_ready'", (order_id,)).fetchone()
                            if not order:
                                oc.rollback(); flash('Order must have OTP sent before profile and PIN.', 'err')
                            else:
                                oc.execute("UPDATE api_reseller_orders SET profile_text=?,pin_text=?,status='completed' WHERE id=? AND status='otp_ready'", (profile, pin, order_id))
                                oc.commit()
                                flash('Profile and PIN are now available to the reseller API. Order completed.')
                        except Exception:
                            oc.rollback(); flash('Could not complete order. Check server logs.', 'err')
                        finally:
                            oc.close()
                elif action == 'complete_simple':
                    order_id = request.form.get('order_id', '').strip()[:80]
                    details = request.form.get('details', '').strip()[:5000]
                    if not order_id or not details:
                        flash('Order ID and delivery details are required.', 'err')
                    else:
                        items = [ln.strip() for ln in details.splitlines() if ln.strip()]
                        oc = reseller_api.connect()
                        try:
                            oc.execute('BEGIN IMMEDIATE')
                            order = oc.execute("SELECT * FROM api_reseller_orders WHERE id=? AND status IN ('processing','otp_requested','otp_ready')", (order_id,)).fetchone()
                            if not order:
                                oc.rollback(); flash('Order is not pending.', 'err')
                            else:
                                oc.execute("UPDATE api_reseller_orders SET items_json=?,status='completed' WHERE id=?", (json.dumps(items), order_id))
                                oc.commit()
                                flash('Order done. The reseller bot will receive the details and send them to its customer.')
                        except Exception:
                            oc.rollback(); flash('Could not complete order. Check server logs.', 'err')
                        finally:
                            oc.close()
                elif action == 'topup':
                    try: rid, amount = int(request.form.get('reseller_id', '0')), float(request.form.get('amount', '0'))
                    except ValueError: rid, amount = 0, 0
                    if amount <= 0 or amount > 1000000:
                        flash('Enter a positive top-up amount.', 'err')
                    else:
                        row = c.execute('SELECT user_id FROM api_resellers WHERE id=? AND active=1', (rid,)).fetchone()
                        if row and row['user_id']:
                            db.admin_topup(row['user_id'], amount)   # linked: top up the bot wallet
                            flash('Bot wallet topped up.')
                        else:
                            cur = c.execute('UPDATE api_resellers SET balance=ROUND(balance+?,2) WHERE id=? AND active=1', (amount, rid))
                            c.commit()
                            flash('Reseller balance topped up.' if cur.rowcount else 'Reseller not found or disabled.', '' if cur.rowcount else 'err')
                elif action == 'link':
                    try: rid, tg = int(request.form.get('reseller_id', '0')), int(request.form.get('user_id', '0'))
                    except ValueError: rid, tg = 0, 0
                    row = c.execute('SELECT user_id, balance FROM api_resellers WHERE id=?', (rid,)).fetchone()
                    if not row or tg <= 0:
                        flash('Reseller or Telegram ID is invalid.', 'err')
                    elif row['user_id']:
                        flash('This reseller is already linked.', 'err')
                    elif c.execute('SELECT 1 FROM api_resellers WHERE user_id=?', (tg,)).fetchone():
                        flash('That Telegram ID already has a reseller account.', 'err')
                    else:
                        old = float(row['balance'] or 0)
                        c.execute('UPDATE api_resellers SET user_id=?, balance=0 WHERE id=?', (tg, rid))
                        c.commit()
                        if old > 0:
                            db.admin_topup(tg, old)      # carry the old separate balance into the bot wallet
                        flash('Linked. This reseller API now uses the bot wallet balance automatically.')
                elif action in ('add_bot', 'remove_bot'):
                    try: rid, bid = int(request.form.get('reseller_id', '0')), int(request.form.get('bot_id', '0'))
                    except ValueError: rid, bid = 0, 0
                    reseller_api.init_schema()
                    row = c.execute('SELECT bot_ids FROM api_resellers WHERE id=?', (rid,)).fetchone()
                    if not row or bid <= 0:
                        flash('Reseller or bot ID is invalid.', 'err')
                    else:
                        mine = [x for x in str(row['bot_ids'] or '').split(',') if x.strip()]
                        if action == 'remove_bot':
                            mine = [x for x in mine if x != str(bid)]
                            c.execute('UPDATE api_resellers SET bot_ids=? WHERE id=?', (','.join(mine), rid))
                            c.commit(); flash('Bot ID removed.')
                        else:
                            taken = None
                            for o in c.execute('SELECT id,name,bot_ids FROM api_resellers WHERE id!=?', (rid,)).fetchall():
                                if str(bid) in [x.strip() for x in str(o['bot_ids'] or '').split(',')]:
                                    taken = o; break
                            if str(bid) in mine:
                                flash('That bot ID is already added here.', 'err')
                            elif taken:
                                flash('Bot ID %s is already added to reseller #%s (%s).' % (bid, taken['id'], taken['name']), 'err')
                            else:
                                mine.append(str(bid))
                                c.execute('UPDATE api_resellers SET bot_ids=? WHERE id=?', (','.join(mine), rid))
                                c.commit(); flash('Bot ID added.')
                elif action == 'discount':
                    try: rid, d = int(request.form.get('reseller_id', '0')), float(request.form.get('discount', '0') or 0)
                    except ValueError: rid, d = 0, 0
                    d = max(0.0, min(90.0, d))
                    c.execute('UPDATE api_resellers SET price_discount=? WHERE id=?', (d, rid))
                    c.commit(); flash('Discount updated.')
                elif action == 'rule_add':
                    reseller_api.init_schema()
                    try:
                        rr = int(request.form.get('rule_reseller', '0') or 0)
                        pid = int(request.form.get('rule_product', '0') or 0)
                        val = float(request.form.get('rule_value', '0') or 0)
                        mq = max(1, min(1000, int(request.form.get('rule_min_qty', '1') or 1)))
                    except ValueError:
                        rr, pid, val, mq = 0, 0, 0, 1
                    mode = 'fixed' if request.form.get('rule_mode') == 'fixed' else 'percent'
                    note = request.form.get('rule_note', '').strip()[:120] or None
                    until = _clean_date(request.form.get('rule_until'))
                    prod = c.execute('SELECT price FROM products WHERE id=?', (pid,)).fetchone()
                    if not prod or val <= 0:
                        flash('Product and a value above 0 are required.', 'err')
                    elif mode == 'percent' and val > 90:
                        flash('Percent discount can be 90% at most.', 'err')
                    elif rr and not c.execute('SELECT 1 FROM api_resellers WHERE id=?', (rr,)).fetchone():
                        flash('Reseller not found.', 'err')
                    else:
                        c.execute('INSERT INTO reseller_price_rules(reseller_id,product_id,mode,value,min_qty,active,note,created_at,valid_until) VALUES(?,?,?,?,?,1,?,?,?) '
                                  'ON CONFLICT(reseller_id,product_id,min_qty) DO UPDATE SET mode=excluded.mode,value=excluded.value,active=1,note=excluded.note,valid_until=excluded.valid_until',
                                  (rr, pid, mode, val, mq, note, db._now(), until))
                        c.commit()
                        if mode == 'fixed' and val >= float(prod['price'] or 0):
                            flash('Saved — but this fixed price is NOT lower than the shop price.', 'err')
                        else:
                            flash('Discount rule saved.')
                elif action == 'rule_add_category':
                    reseller_api.init_schema()
                    try:
                        rr = int(request.form.get('rule_reseller', '0') or 0)
                        val = float(request.form.get('rule_value', '0') or 0)
                        mq = max(1, min(1000, int(request.form.get('rule_min_qty', '1') or 1)))
                    except ValueError:
                        rr, val, mq = 0, 0, 1
                    cat = request.form.get('rule_category', '').strip()
                    note = request.form.get('rule_note', '').strip()[:120] or None
                    until = _clean_date(request.form.get('rule_until'))
                    prods = c.execute('SELECT id FROM products WHERE active=1 AND category=?', (cat,)).fetchall()
                    if not cat or not prods or val <= 0 or val > 90:
                        flash('Pick a category with products and a percent between 0.1 and 90.', 'err')
                    elif rr and not c.execute('SELECT 1 FROM api_resellers WHERE id=?', (rr,)).fetchone():
                        flash('Reseller not found.', 'err')
                    else:
                        for pr in prods:
                            c.execute('INSERT INTO reseller_price_rules(reseller_id,product_id,mode,value,min_qty,active,note,created_at,valid_until) VALUES(?,?,?,?,?,1,?,?,?) '
                                      'ON CONFLICT(reseller_id,product_id,min_qty) DO UPDATE SET mode=excluded.mode,value=excluded.value,active=1,note=excluded.note,valid_until=excluded.valid_until',
                                      (rr, pr['id'], 'percent', val, mq, note, db._now(), until))
                        c.commit()
                        flash('%g%% discount applied to %d products in "%s".' % (val, len(prods), cat))
                elif action in ('hide_add', 'hide_remove'):
                    reseller_api.init_schema()
                    try:
                        rr, pid = int(request.form.get('hide_reseller', '0') or 0), int(request.form.get('hide_product', '0') or 0)
                    except ValueError:
                        rr, pid = 0, 0
                    if pid <= 0:
                        flash('Pick a product.', 'err')
                    elif action == 'hide_add':
                        c.execute('INSERT OR IGNORE INTO reseller_hidden_products(reseller_id,product_id,created_at) VALUES(?,?,?)', (rr, pid, db._now()))
                        c.commit(); flash('Product hidden from resellers.')
                    else:
                        c.execute('DELETE FROM reseller_hidden_products WHERE reseller_id=? AND product_id=?', (rr, pid))
                        c.commit(); flash('Product is visible again.')
                elif action in ('rule_toggle', 'rule_delete'):
                    try: xid = int(request.form.get('rule_id', '0'))
                    except ValueError: xid = 0
                    try:
                        if action == 'rule_delete':
                            c.execute('DELETE FROM reseller_price_rules WHERE id=?', (xid,)); flash('Rule deleted.')
                        else:
                            c.execute('UPDATE reseller_price_rules SET active=CASE active WHEN 1 THEN 0 ELSE 1 END WHERE id=?', (xid,)); flash('Rule updated.')
                        c.commit()
                    except Exception:
                        flash('Could not update the rule.', 'err')
                elif action == 'toggle':
                    try: rid = int(request.form.get('reseller_id', '0'))
                    except ValueError: rid = 0
                    c.execute('UPDATE api_resellers SET active=CASE active WHEN 1 THEN 0 ELSE 1 END WHERE id=?', (rid,))
                    c.commit(); flash('Reseller status updated.')
            finally:
                c.close()
            return redirect(url_for('reseller_admin.resellers'))
        try: reseller_api.init_schema()   # makes sure the bot_ids column exists
        except Exception: pass
        c = db.conn()
        rows = c.execute('SELECT r.id,r.name,r.balance,r.active,r.price_discount,r.created_at,r.user_id,r.bot_ids,COALESCE(u.balance,0) AS wallet '
                         'FROM api_resellers r LEFT JOIN users u ON u.user_id=r.user_id ORDER BY r.id DESC').fetchall()
        rows = [dict(r) for r in rows]
        try:
            rule_products = [dict(r) for r in c.execute('SELECT id,name,price,active FROM products ORDER BY active DESC,id').fetchall()]
        except Exception:
            rule_products = []
        from datetime import datetime as _dt, timezone as _tz
        today_str = _dt.now(_tz.utc).strftime('%Y-%m-%d')
        rules = []
        rname_map = {r['id']: r['name'] for r in rows}
        try:
            rname = rname_map
            for x in c.execute('SELECT x.*,p.name AS product_name,p.price AS base FROM reseller_price_rules x JOIN products p ON p.id=x.product_id ORDER BY x.product_id,x.reseller_id,x.min_qty').fetchall():
                x = dict(x)
                x['reseller_name'] = 'All resellers' if not x['reseller_id'] else rname.get(x['reseller_id'], '#%s' % x['reseller_id'])
                x['base'] = float(x['base'] or 0)
                x['pays'] = reseller_api._rule_price(x['base'], x['mode'], x['value'])
                x['expired'] = bool(x.get('valid_until')) and x['valid_until'] < today_str
                rules.append(x)
        except Exception:
            rules = []
        rule_categories = []
        hidden = []
        try:
            rule_categories = [r[0] for r in c.execute("SELECT DISTINCT category FROM products WHERE active=1 AND COALESCE(category,'')!='' ORDER BY category").fetchall()]
        except Exception:
            pass
        try:
            for h in c.execute('SELECT h.reseller_id,h.product_id,p.name AS product_name FROM reseller_hidden_products h JOIN products p ON p.id=h.product_id ORDER BY h.product_id').fetchall():
                h = dict(h)
                h['reseller_name'] = 'All resellers' if not h['reseller_id'] else rname_map.get(h['reseller_id'], '#%s' % h['reseller_id'])
                hidden.append(h)
        except Exception:
            hidden = []
        stats = {}
        try:
            for st in c.execute('SELECT reseller_id,COUNT(*) n,COALESCE(SUM(amount),0) a,MAX(created_at) last FROM api_reseller_orders GROUP BY reseller_id').fetchall():
                stats[st['reseller_id']] = st
        except Exception:
            pass
        for r in rows:
            st = stats.get(r['id'])
            r['orders'] = int(st['n']) if st else 0
            r['spent'] = float(st['a']) if st else 0.0
            r['last_order'] = st['last'] if st else None
        c.close()
        linked_names = {(r['name'] or '').strip().lower() for r in rows if r['user_id']}
        wallet_ids = {str(r['user_id']) for r in rows if r['user_id']}
        for r in rows:
            r['bots'] = [x.strip() for x in str(r.get('bot_ids') or '').split(',') if x.strip()]
            r['bot_warn'] = [b for b in r['bots'] if b in wallet_ids and b != str(r['user_id'])]
        for r in rows:
            r['dup'] = (not r['user_id']) and (r['name'] or '').strip().lower() in linked_names
        oc = reseller_api.connect()
        try:
            mto_orders = oc.execute("""SELECT o.*,p.name AS product_name,r.name AS reseller_name
                FROM api_reseller_orders o JOIN products p ON p.id=o.product_id
                JOIN api_resellers r ON r.id=o.reseller_id
                WHERE o.status IN ('processing','otp_requested','otp_ready','completed')
                ORDER BY CASE WHEN o.status='otp_requested' THEN 0 WHEN o.status='processing' THEN 1 WHEN o.status='otp_ready' THEN 2 ELSE 3 END,o.created_at DESC LIMIT 100""").fetchall()
            presence = oc.execute("SELECT online,updated_at FROM api_shop_presence WHERE id=1").fetchone()
            online = bool(presence['online']) if presence else False
            presence_updated = presence['updated_at'] if presence else None
            if online and presence_updated:
                try:
                    from datetime import datetime, timezone
                    stamp = datetime.fromisoformat(str(presence_updated).replace('Z', '+00:00'))
                    if stamp.tzinfo is None: stamp = stamp.replace(tzinfo=timezone.utc)
                    online = (datetime.now(timezone.utc) - stamp).total_seconds() <= 180
                except (TypeError, ValueError):
                    online = False
        finally:
            oc.close()
        import web
        return web.render_str(PAGE, rows=rows, rules=rules, rule_products=rule_products, rule_categories=rule_categories, hidden=hidden, mto_orders=mto_orders, online=online, presence_updated=presence_updated)
    @admin_api.route('/reseller-admin/orders.csv')
    def orders_csv():
        import csv, io
        from flask import Response
        oc = reseller_api.connect()
        try:
            rows = oc.execute("""SELECT o.created_at,o.id,r.name AS reseller,p.name AS product,o.quantity,o.unit_price,o.amount,o.status,o.customer_ref
                FROM api_reseller_orders o LEFT JOIN api_resellers r ON r.id=o.reseller_id LEFT JOIN products p ON p.id=o.product_id
                ORDER BY o.created_at DESC""").fetchall()
        finally:
            oc.close()
        buf = io.StringIO(); w = csv.writer(buf)
        w.writerow(['date', 'order_id', 'reseller', 'product', 'quantity', 'unit_price', 'amount', 'status', 'customer_ref'])
        def safe(v):   # stop spreadsheet formula injection
            v = '' if v is None else str(v)
            return "'" + v if v[:1] in ('=', '+', '-', '@') else v
        for r in rows:
            w.writerow([safe(r[k]) for k in r.keys()])
        return Response(buf.getvalue(), mimetype='text/csv', headers={'Content-Disposition': 'attachment; filename=reseller_orders.csv'})

    @admin_api.route('/reseller-admin/presence-heartbeat', methods=['POST'])
    def presence_heartbeat():
        oc = reseller_api.connect()
        try:
            oc.execute("UPDATE api_shop_presence SET updated_at=? WHERE id=1 AND online=1", (reseller_api.now(),))
            oc.commit()
        finally:
            oc.close()
        return ('', 204)

    app.register_blueprint(admin_api)
