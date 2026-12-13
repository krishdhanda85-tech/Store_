"""Public storefront: /shop shows the MAIN shop's products (same database as the Telegram bot).

Read-only. Nothing secret is shown (no cost, no stock lines, no prompts). Buying happens in the bot.
Env (optional): BOT_USERNAME=yourbot  (fallback if the main shop has no bot username saved)
"""
import os

from flask import render_template_string, jsonify

import tenancy

PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{ shop }} - Products</title>
<style>
:root{color-scheme:dark;--bg:#080e13;--panel:#111c25;--line:#263c43;--ink:#edf7f3;--muted:#9bb1ac;--accent:#36d6a4;--accent2:#8af0c8;--red:#ff8b8b}
*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;background:radial-gradient(ellipse at 12% 0%,rgba(24,130,95,.22),transparent 35%),radial-gradient(ellipse at 100% 15%,rgba(38,90,104,.18),transparent 34%),var(--bg);color:var(--ink);font:15px/1.65 'Plus Jakarta Sans',system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
.wrap{max-width:1160px;margin:auto;padding:30px 18px 70px}
header{display:flex;align-items:center;justify-content:space-between;gap:14px;padding:10px 0 26px;border-bottom:1px solid rgba(150,190,180,.14)}
h1{margin:0;font-size:clamp(25px,4vw,38px);line-height:1.15;letter-spacing:-.045em;font-weight:850}.muted{color:var(--muted)}
.hero{padding:34px 0 22px}.hero p{margin:8px 0 0;color:var(--muted);font-size:15px}
.bar{display:flex;gap:10px;flex-wrap:wrap;margin:22px 0 18px;align-items:center}
.bar input,.bar select{flex:1;min-width:180px;padding:12px 14px;border-radius:13px;border:1px solid var(--line);background:#0d171e;color:var(--ink);font:inherit;outline:none}
.bar input:focus,.bar select:focus{border-color:var(--accent);box-shadow:0 0 0 3px rgba(54,214,164,.13)}
.btn{display:inline-flex;align-items:center;justify-content:center;gap:8px;padding:11px 16px;border-radius:12px;background:linear-gradient(120deg,#159b74,#36d6a4);color:#041b13;font-weight:800;text-decoration:none;border:1px solid transparent;white-space:nowrap;transition:transform .15s,filter .15s}
.btn:hover{filter:brightness(1.08);transform:translateY(-1px);text-decoration:none}
.count{color:var(--muted);font-size:13px;margin:8px 0 12px}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,245px),1fr));gap:15px}
.card{position:relative;overflow:hidden;background:linear-gradient(145deg,rgba(18,31,40,.98),rgba(13,23,30,.98));border:1px solid var(--line);border-radius:19px;padding:18px;display:flex;flex-direction:column;gap:10px;min-height:220px;box-shadow:0 12px 34px rgba(0,0,0,.14);transition:transform .18s,border-color .18s,box-shadow .18s}
.card:hover{transform:translateY(-3px);border-color:#367565;box-shadow:0 18px 42px rgba(0,0,0,.24)}
.card h3{margin:0;font-size:17px;line-height:1.35;letter-spacing:-.02em}.cat{font-size:11px;color:var(--accent2);font-weight:800;letter-spacing:.09em;text-transform:uppercase}
.price{font-size:23px;font-weight:850;letter-spacing:-.035em;font-variant-numeric:tabular-nums}.old{color:#82958f;text-decoration:line-through;font-size:14px;margin-left:7px}
.tag{font-size:11px;font-weight:800;padding:4px 9px;border-radius:999px;align-self:flex-start;letter-spacing:.02em}
.in{background:rgba(42,190,137,.15);color:#77edbd}.out{background:rgba(255,100,100,.14);color:#ff9c9c}.mto{background:rgba(242,190,87,.14);color:#f3d18a}
.desc{color:var(--muted);font-size:13px;white-space:pre-line;line-height:1.55;flex:1}.card .btn{width:100%;margin-top:4px}
.empty{grid-column:1/-1;padding:38px 20px;text-align:center;border:1px dashed #34504c;border-radius:18px;color:var(--muted)}
footer{margin-top:42px;padding-top:18px;border-top:1px solid rgba(150,190,180,.14);display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;color:var(--muted);font-size:12px}footer a{color:var(--accent2)}
@media(max-width:600px){.wrap{padding:18px 13px 48px}.hero{padding:26px 0 12px}.bar{gap:8px}.bar input,.bar select{min-width:100%;width:100%}.bar .btn{width:100%}.grid{grid-template-columns:1fr 1fr;gap:10px}.card{padding:13px;border-radius:15px;min-height:210px}.card h3{font-size:15px}.price{font-size:20px}.desc{font-size:12px}}
@media(max-width:380px){.grid{grid-template-columns:1fr}}
@media(prefers-reduced-motion:reduce){*{transition:none!important;scroll-behavior:auto!important}}
</style></head><body><div class="wrap">
<header><h1>{{ shop }}</h1>{% if bot %}<a class="btn" href="https://t.me/{{ bot }}">Open Telegram bot</a>{% endif %}</header><section class="hero"><h2 style="font-size:clamp(22px,3vw,30px);margin:0;letter-spacing:-.035em">Discover our products</h2><p>Live products and prices. Secure checkout is available through our Telegram shop.</p></section>
<div class="bar"><input id="q" placeholder="Search products..." oninput="f()">
<select id="c" onchange="f()"><option value="">All categories</option>{% for c in cats %}<option>{{ c }}</option>{% endfor %}</select>
</div><div class="count">{{ products|length }} products available</div>
<div class="grid" id="g">
{% for p in products %}<div class="card" data-n="{{ (p.name ~ ' ' ~ p.category)|lower }}" data-c="{{ p.category }}">
<div class="cat">{{ p.category or 'General' }}</div><h3>{{ p.name }}</h3>
<div><span class="price">{{ p.price }}</span>{% if p.old_price %}<span class="old">{{ p.old_price }}</span>{% endif %}</div>
{% if p.state == 'in' %}<span class="tag in">In stock</span>{% elif p.state == 'mto' %}<span class="tag mto">Made to order</span>{% else %}<span class="tag out">Out of stock</span>{% endif %}
{% if p.description %}<div class="desc">{{ p.description }}</div>{% endif %}
{% if bot %}<a class="btn" href="https://t.me/{{ bot }}">Buy on Telegram</a>{% endif %}</div>
{% else %}<div class="empty">No products available right now. Please check back soon.</div>{% endfor %}</div>
<footer><span>© {{ shop }} · Product catalogue</span><a href="/api/docs">Seller API documentation</a></footer></div>
<script>function f(){var q=document.getElementById('q').value.toLowerCase(),c=document.getElementById('c').value;
document.querySelectorAll('#g .card').forEach(function(e){e.style.display=(e.dataset.n.indexOf(q)>-1&&(!c||e.dataset.c===c))?'':'none'})}</script>
</body></html>"""


def _products():
    t = tenancy.get_tenant(tenancy.MAIN_ID)
    if t is None:
        return "Shop", "", []
    with tenancy.use(t):
        db = tenancy.db
        rows = db.list_products()
        extra = {}
        try:                                    # linked supplier stock counts as stock, like in the API
            c = db.conn()
            extra = {int(r["product_id"]): int(r["provider_stock"] or 0)
                     for r in c.execute("SELECT product_id, provider_stock FROM provider_map").fetchall()}
            c.close()
        except Exception:
            extra = {}
        out = []
        for r in rows:
            stock = int(r["stock"] or 0) + extra.get(int(r["id"]), 0)
            manual = (r["kind"] or "auto") != "auto"
            state = "mto" if manual else ("in" if stock > 0 else "out")
            out.append({"id": r["id"], "name": r["name"], "category": r["category"] or "",
                        "price": r["price"], "old_price": r["old_price"] or None,
                        "description": r["description"] or "", "state": state})
        bot = (getattr(t, "bot_username", "") or os.getenv("BOT_USERNAME", "")).lstrip("@")
        return t.name, bot, out


def register(app):
    @app.route("/shop")
    def storefront():
        shop, bot, products = _products()
        cats = sorted({p["category"] for p in products if p["category"]})
        return render_template_string(PAGE, shop=shop, bot=bot, products=products, cats=cats)

    @app.route("/shop/products.json")
    def storefront_json():
        shop, bot, products = _products()
        return jsonify({"ok": True, "shop": shop, "products": products})
