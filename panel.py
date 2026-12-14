"""Reseller panel: a mobile web page at /panel that uses the existing reseller API.

The reseller pastes their API key (rs_live_... / rs_t<id>_...). The key is kept only in
sessionStorage (gone when the tab closes) and is sent as an Authorization header to
/api/v1/*, exactly like the /api/docs test box. Nothing else on the server changes:
balances, prices, stock and orders all come from reseller_api.py.
"""
from flask import Blueprint

panel = Blueprint("reseller_panel", __name__)

PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#0d0d0d"><title>Reseller panel</title>
<style>
:root{--bg:#0d0d0d;--card:#181818;--card2:#202020;--line:#2b2b2b;--txt:#f3f3f3;--mut:#8b8b8b;--lime:#d4f54a;--ink:#10140a;--ok:#6fdc8c;--warn:#f0b34a;--bad:#ff6b6b;color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--txt);font:14px/1.4 Inter,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;-webkit-font-smoothing:antialiased;padding-top:env(safe-area-inset-top,0px)}
button,input{font:inherit;color:inherit}button{cursor:pointer;border:0;background:none}
:focus-visible{outline:2px solid var(--lime);outline-offset:2px}
#app{max-width:430px;margin:0 auto;padding:16px 16px 160px}
.top{display:flex;justify-content:space-between;align-items:flex-start;margin-bottom:16px}
.top small,.lbl,.sub{color:var(--mut);font-size:12px}.top h1{margin:2px 0 0;font-size:22px;font-weight:700;letter-spacing:-.01em}
.pill{display:inline-block;font-size:12px;padding:4px 10px;border-radius:99px}.pill.on{background:#16301f;color:var(--ok)}.pill.off{background:#2a2a2a;color:var(--mut)}
.link{color:var(--lime);font-size:13px;font-weight:600;padding:6px 0 0;display:block;text-align:right}
.wallet{background:var(--lime);color:var(--ink);border-radius:20px;padding:18px;margin-bottom:12px}
.wallet .big{font-size:38px;font-weight:700;letter-spacing:-.02em;margin:2px 0 12px}
.wallet button{background:var(--ink);color:var(--lime);padding:9px 16px;border-radius:10px;font-weight:600}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-bottom:22px}.stat{background:var(--card);border-radius:14px;padding:12px}.stat b{display:block;font-size:17px}
h2{font-size:14px;margin:0 0 10px;font-weight:600}
.row{display:flex;align-items:center;gap:12px;background:var(--card);border-radius:14px;padding:12px;margin-bottom:8px;width:100%;text-align:left}
.grow{flex:1;min-width:0}.t{font-weight:600;overflow-wrap:anywhere}
.badge{min-width:44px;text-align:center;padding:7px 8px;border-radius:9px;background:var(--lime);color:var(--ink);font-weight:700;font-size:13px}
.amt{text-align:right;font-weight:600}.ok{color:var(--ok);font-size:12px;font-weight:500}.pend{color:var(--warn);font-size:12px;font-weight:500}
.search,.inp{width:100%;background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px;margin:10px 0}
.chips{display:flex;gap:8px;overflow-x:auto;padding-bottom:6px;margin-bottom:12px}
.chip{flex:none;padding:7px 14px;border-radius:99px;background:var(--card);border:1px solid var(--line);font-size:13px}
.chip[aria-pressed=true]{background:var(--lime);color:var(--ink);border-color:var(--lime);font-weight:600}
.price{font-weight:700;font-size:15px}.old{color:var(--mut);text-decoration:line-through;font-size:12px}
.off{display:inline-block;background:var(--lime);color:var(--ink);font-size:11px;font-weight:700;padding:2px 6px;border-radius:6px;margin-top:2px}
.tag{display:inline-block;font-size:11px;border:1px solid var(--warn);color:var(--warn);border-radius:6px;padding:1px 6px;margin-top:4px}
.add{width:36px;height:36px;border:1.5px solid var(--lime);border-radius:10px;color:var(--lime);font-size:20px;line-height:1;flex:none}
.add.on{background:var(--lime);color:var(--ink);font-size:13px;font-weight:700}.add[disabled]{opacity:.35;border-color:var(--line);color:var(--mut)}
.cta{width:100%;background:var(--lime);color:var(--ink);font-weight:700;padding:14px;border-radius:12px}.cta[disabled]{opacity:.5}
.key{font-family:ui-monospace,Menlo,monospace;background:var(--card);border-radius:12px;padding:12px;overflow-wrap:anywhere;margin:8px 0}
pre{background:var(--card);border-radius:12px;padding:12px;overflow-x:auto;font-size:12px;margin:8px 0}
.mini{display:inline-block;padding:8px 12px;border-radius:9px;background:var(--card2);margin-right:8px;font-weight:600;font-size:13px}
.keybox{background:#0a0a0a;border-radius:8px;padding:8px 10px;margin-top:10px;font-family:ui-monospace,Menlo,monospace;font-size:12px;overflow-wrap:anywhere;white-space:pre-wrap}
.bar{position:fixed;left:0;right:0;margin:0 auto;max-width:430px;bottom:calc(64px + env(safe-area-inset-bottom,0px));padding:0 16px}
.bar .box{background:var(--card2);border:1px solid var(--line);border-radius:14px;padding:10px;box-shadow:0 6px 24px #000a}
.bar button.cta{display:flex;justify-content:space-between}
nav{position:fixed;left:0;right:0;bottom:0;margin:0 auto;max-width:430px;display:grid;grid-template-columns:repeat(4,1fr);background:#121212;border-top:1px solid var(--line);padding:6px 0 calc(6px + env(safe-area-inset-bottom,0px))}
nav button{padding:12px 0;color:var(--mut);font-size:12px}nav button[aria-current=page]{color:var(--lime);font-weight:700}
.toast{position:fixed;left:50%;top:calc(14px + env(safe-area-inset-top,0px));transform:translateX(-50%);background:var(--card2);border:1px solid var(--line);padding:10px 16px;border-radius:12px;z-index:9;max-width:90%}
.empty{color:var(--mut);text-align:center;padding:28px 0}.err{color:var(--bad);font-size:13px;margin:8px 0}
</style></head><body>
<div id="app"></div><div id="bar" class="bar" hidden></div><nav id="nav" hidden></nav><div id="toast" class="toast" hidden role="status"></div>
<script>
"use strict";
var KEYN="reseller_panel_key";
var S={key:sessionStorage.getItem(KEYN)||"",tab:"home",q:"",cat:"All",of:"All",open:null,basket:{},contact:"",revealed:false,busy:false,err:"",
  bal:0,name:"",rid:null,online:null,prods:[],orders:[],loaded:false};
function esc(v){return String(v==null?"":v).replace(/[&<>"']/g,function(c){return {"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]})}
function m(n){return "$"+(Math.round((+n||0)*100)/100).toFixed(2)}
function m3(n){n=+n||0;return "$"+(n<0.1?n.toFixed(3):n.toFixed(2))}
function $(i){return document.getElementById(i)}
function toast(t){var e=$("toast");e.textContent=t;e.hidden=false;clearTimeout(toast.h);toast.h=setTimeout(function(){e.hidden=true},2600)}
var ERR={insufficient_balance:"Not enough balance. Add funds in the bot, then try again.",insufficient_stock:"Not enough stock for that quantity.",contact_or_customer_ref_required_for_made_to_order:"Enter the customer email or reference for made-to-order items.",product_not_found:"This product is no longer available.",rate_limit_exceeded:"Too many requests. Wait a minute and try again.",reseller_disabled:"Your reseller access is disabled. Contact support.",invalid_api_key:"That API key is not active.",missing_api_key:"Enter your API key."};
function api(path,opt){opt=opt||{};var h={"Authorization":"Bearer "+S.key,"Accept":"application/json"};
  if(opt.body){h["Content-Type"]="application/json";if(opt.idem)h["Idempotency-Key"]=opt.idem}
  return fetch(path,{method:opt.body?"POST":"GET",headers:h,body:opt.body?JSON.stringify(opt.body):undefined}).then(function(r){return r.json().catch(function(){return {ok:false,error:"server_error"}}).then(function(j){j._s=r.status;return j})})}
function load(){return Promise.all([api("/api/v1/balance"),api("/api/v1/products"),api("/api/v1/orders?limit=100"),api("/api/v1/seller-status")]).then(function(r){
  if(r[0]._s==401){logout(ERR[r[0].error]||"Key not accepted.");return false}
  if(!r[0].ok){S.err=ERR[r[0].error]||"Could not load. Try again.";render();return false}
  S.bal=r[0].balance;S.rid=r[0].reseller_id;S.name=r[0].name||"";
  S.prods=(r[1].products||[]);S.orders=(r[2].orders||[]);S.online=r[3].ok?!!r[3].online:null;S.loaded=true;S.err="";render();return true})
  .catch(function(){S.err="Could not connect. Check your internet and try again.";render();return false})}
function logout(msg){sessionStorage.removeItem(KEYN);S.key="";S.loaded=false;S.err=msg||"";render()}
function pmap(){var o={};S.prods.forEach(function(p){o[p.id]=p});return o}
function status(o){var s=o.status;return s=="paid"||s=="completed"?"Delivered":s=="otp_ready"?"OTP ready":"Pending"}
function ago(iso){var t=Date.parse(iso);if(!t)return "";var d=(Date.now()-t)/1000;if(d<60)return "Just now";if(d<3600)return Math.floor(d/60)+" min ago";if(d<86400)return Math.floor(d/3600)+" hr ago";if(d<172800)return "Yesterday";return new Date(t).toLocaleDateString(undefined,{day:"numeric",month:"short"})}
function isToday(iso){var t=new Date(iso),n=new Date();return t.toDateString()==n.toDateString()}
function oname(o,P){var p=P[o.product_id];return (p?p.name:"Product #"+o.product_id)+(o.quantity>1?" x"+o.quantity:"")}
function orderRow(o,P,full){var open=S.open==o.id,st=status(o),det="";
  if(full&&open){var parts=[];if(o.items&&o.items.length)parts.push(o.items.join("\n"));if(o.otp)parts.push("OTP: "+o.otp);if(o.profile)parts.push("Profile: "+o.profile);if(o.pin)parts.push("PIN: "+o.pin);
    var txt=parts.join("\n");det=txt?"<div class='keybox'>"+esc(txt)+"</div><div style='margin-top:8px'><span class='mini' data-copy='"+esc(txt)+"'>Copy</span></div>":"<div class='sub' style='margin-top:8px'>Nothing to show yet. Delivery details appear here when the order is ready.</div>"}
  return "<button class='row' style='display:block' data-open='"+esc(o.id)+"'><div style='display:flex;gap:12px;align-items:center'><div class='grow'><div class='t'>"+esc(oname(o,P))+"</div><div class='sub'>"+esc(o.id)+" · "+esc(ago(o.created_at))+"</div></div><div class='amt'>"+m(o.amount)+"<div class='"+(st=="Delivered"?"ok":"pend")+"'>"+st+"</div></div></div>"+det+"</button>"}
function login(){return "<div class='top'><div><small>Reseller panel</small><h1>Sign in</h1></div></div><p class='sub'>Paste your API key. You can get it in the bot under Reseller API. It stays in this tab only and is sent to this shop as a header.</p><input class='inp' id='key' type='password' autocomplete='off' placeholder='rs_live_…' aria-label='API key'>"+(S.err?"<div class='err'>"+esc(S.err)+"</div>":"")+"<button class='cta' data-login"+(S.busy?" disabled":"")+">"+(S.busy?"Checking…":"Open panel")+"</button>"}
function home(){var P=pmap(),today=S.orders.filter(function(o){return isToday(o.created_at)}),spent=0,saved=0;
  today.forEach(function(o){spent+=+o.amount||0;var p=P[o.product_id];if(p&&p.list_price>o.unit_price)saved+=(p.list_price-o.unit_price)*o.quantity});
  var best=0;S.prods.forEach(function(p){if(p.list_price>p.price)best=Math.max(best,Math.round((1-p.price/p.list_price)*100))});
  var offers=best?"<h2>Offers for you</h2><div class='row'><span class='badge'>-"+best+"%</span><div class='grow'><div class='t'>Your reseller price</div><div class='sub'>Already applied to every product in the price list</div></div></div>":"";
  return "<div class='top'><div><small>Reseller #"+esc(S.rid)+"</small><h1>"+esc(S.name||"Your account")+"</h1></div><div>"+(S.online==null?"":"<span class='pill "+(S.online?"on'>Seller online":"off'>Seller offline")+"</span>")+"<button class='link' data-logout>Sign out</button></div></div>"+
  "<div class='wallet'><div class='sub' style='color:#3a4310'>Wallet balance</div><div class='big'>"+m(S.bal)+"</div><div style='font-size:12px'>Add funds in the bot with Add Funds</div></div>"+
  "<div class='stats'><div class='stat'><b>"+today.length+"</b><span class='sub'>Orders today</span></div><div class='stat'><b>"+m(spent)+"</b><span class='sub'>Spent today</span></div><div class='stat'><b>"+m(saved)+"</b><span class='sub'>You saved</span></div></div>"+offers+
  "<h2 style='margin-top:20px'>Recent orders</h2>"+(S.orders.length?S.orders.slice(0,3).map(function(o){return orderRow(o,P,false)}).join(""):"<div class='empty'>No orders yet. Pick a product in Products to place your first one.</div>")}
function cats(){var s={};S.prods.forEach(function(p){if(p.category)s[p.category]=1});return ["All"].concat(Object.keys(s).sort())}
function list(){var q=S.q.toLowerCase(),L=S.prods.filter(function(p){return (S.cat=="All"||p.category==S.cat)&&((p.name||"").toLowerCase().indexOf(q)>-1||(p.category||"").toLowerCase().indexOf(q)>-1)});
  return "<div class='top'><div><small>"+S.prods.length+" products</small><h1>Price list</h1></div></div><input class='search' id='q' placeholder='Search products' value='"+esc(S.q)+"' aria-label='Search products'><div class='chips'>"+cats().map(function(c){return "<button class='chip' aria-pressed='"+(S.cat==c)+"' data-cat='"+esc(c)+"'>"+esc(c)+"</button>"}).join("")+"</div>"+
  (L.length?L.map(function(p){var n=S.basket[p.id]||0,dis=!p.available&&!p.made_to_order,disc=p.list_price>p.price?Math.round((1-p.price/p.list_price)*100):0;
    return "<div class='row'><div class='grow'><div class='t'>"+esc(p.name)+"</div><div class='sub'>"+esc(p.category||"Other")+(p.made_to_order?"":" · stock "+esc(p.stock))+"</div>"+(p.made_to_order?"<span class='tag'>Made to order</span>":"")+"</div><div class='amt'><div class='price'>"+m3(p.price)+"</div>"+(disc?"<div class='old'>"+m3(p.list_price)+"</div><span class='off'>-"+disc+"%</span>":"")+"</div><button class='add"+(n?" on":"")+"' data-add='"+esc(p.id)+"' "+(dis?"disabled ":"")+"aria-label='Add "+esc(p.name)+"'>"+(dis?"–":n?n:"+")+"</button></div>"}).join(""):"<div class='empty'>No products match. Try another name or clear the filter.</div>")}
function orders(){var P=pmap(),f=["All","Delivered","Pending"],L=S.orders.filter(function(o){return S.of=="All"||status(o)==S.of||(S.of=="Pending"&&status(o)=="OTP ready")});
  return "<div class='top'><div><small>"+S.orders.length+" orders</small><h1>Orders</h1></div></div><div class='chips'>"+f.map(function(c){return "<button class='chip' aria-pressed='"+(S.of==c)+"' data-of='"+c+"'>"+c+"</button>"}).join("")+"</div>"+(L.length?L.map(function(o){return orderRow(o,P,true)}).join(""):"<div class='empty'>No "+(S.of=="All"?"":S.of.toLowerCase()+" ")+"orders yet.</div>")}
function apiTab(){var host=location.origin+"/api/v1/index.php";return "<div class='top'><div><small>For your own bot or site</small><h1>API</h1></div></div><h2>Your API key</h2><div class='key'>"+(S.revealed?esc(S.key):"••••••••••••••••••••")+"</div><span class='mini' data-reveal>"+(S.revealed?"Hide":"Reveal")+"</span><span class='mini' data-copy='"+esc(S.key)+"'>Copy</span><h2 style='margin-top:22px'>API URL</h2><div class='key'>"+esc(host)+"</div><h2 style='margin-top:22px'>Check your balance</h2><pre>curl \""+esc(host)+"?action=balance\" \\\n  -H \"Authorization: Bearer YOUR_KEY\"</pre><p class='sub'>Send the key in a request header. It is never accepted in the URL. Full guide: <a href='/api/docs' style='color:var(--lime)'>/api/docs</a></p>"}
function basketInfo(){var P=pmap(),n=0,tot=0,mto=false;for(var id in S.basket){var p=P[id];if(!p)continue;n+=S.basket[id];tot+=S.basket[id]*p.price;if(p.made_to_order)mto=true}return {n:n,tot:tot,mto:mto}}
function render(){var a=$("app"),nav=$("nav"),bar=$("bar");
  if(!S.key||!S.loaded){nav.hidden=true;bar.hidden=true;if(S.key&&!S.err){a.innerHTML="<div class='empty'>Loading…</div>"}else a.innerHTML=login();return}
  var t=S.tab;a.innerHTML=t=="home"?home():t=="products"?list():t=="orders"?orders():apiTab();
  nav.hidden=false;nav.innerHTML=[["home","Home"],["products","Products"],["orders","Orders"],["api","API"]].map(function(x){return "<button data-nav='"+x[0]+"'"+(t==x[0]?" aria-current='page'":"")+">"+x[1]+"</button>"}).join("");
  var b=basketInfo();bar.hidden=!(b.n&&t=="products");
  bar.innerHTML="<div class='box'>"+(b.mto?"<input class='inp' style='margin:0 0 8px' id='contact' placeholder='Customer email or reference' value='"+esc(S.contact)+"' aria-label='Customer email or reference'>":"")+"<button class='cta' data-buy"+(S.busy?" disabled":"")+"><span>"+b.n+" item"+(b.n>1?"s":"")+"</span><span>"+(S.busy?"Placing…":"Buy now · "+m(b.tot))+"</span></button></div>"}
function buy(){var b=basketInfo();if(!b.n||S.busy)return;if(b.tot>S.bal+1e-9){toast(ERR.insufficient_balance);return}
  if(b.mto&&!S.contact.trim()){toast(ERR.contact_or_customer_ref_required_for_made_to_order);return}
  S.busy=true;render();var P=pmap(),ids=Object.keys(S.basket),done=0,fail="";
  (function next(i){if(i>=ids.length||fail){S.busy=false;if(!fail)S.basket={};load().then(function(){if(!fail){S.tab="orders";render()}toast(fail||(done+" order"+(done>1?"s":"")+" placed. Details are in Orders."));});return}
    var id=ids[i],p=P[id],body={product_id:+id,quantity:Math.min(S.basket[id],20)};if(p&&p.made_to_order)body.contact=S.contact.trim();
    var idem="panel-"+Date.now().toString(36)+Math.random().toString(36).slice(2,10);
    api("/api/v1/orders",{body:body,idem:idem}).then(function(j){if(j.ok){done++;delete S.basket[id]}else fail=(p?p.name+": ":"")+(ERR[j.error]||"Order failed. Try again.");next(i+1)}).catch(function(){fail="Could not connect. Check Orders before retrying.";next(i+1)})})(0)}
document.addEventListener("click",function(e){var el=e.target.closest("[data-nav],[data-cat],[data-of],[data-add],[data-open],[data-copy],[data-reveal],[data-buy],[data-login],[data-logout]");if(!el)return;var d=el.dataset;
  if("copy" in d){e.stopPropagation();if(navigator.clipboard)navigator.clipboard.writeText(d.copy).then(function(){toast("Copied")},function(){toast("Copy failed. Select the text instead.")});return}
  if("login" in d){var k=($("key").value||"").trim();if(!k){S.err=ERR.missing_api_key;render();return}S.key=k;S.busy=true;S.err="";render();load().then(function(ok){S.busy=false;if(ok){sessionStorage.setItem(KEYN,k)}else if(!S.err){S.err="Could not sign in."}if(!ok){S.loaded=false;S.key=S.err?"":S.key}render()});return}
  if("logout" in d){logout("");return}
  if("buy" in d){buy();return}
  if("nav" in d){S.tab=d.nav;S.open=null}else if("cat" in d)S.cat=d.cat;else if("of" in d)S.of=d.of;
  else if("add" in d){var P=pmap(),p=P[d.add];S.basket[d.add]=Math.min((S.basket[d.add]||0)+1,20)}
  else if("open" in d)S.open=S.open==d.open?null:d.open;else if("reveal" in d)S.revealed=!S.revealed;
  render()});
document.addEventListener("input",function(e){var i=e.target;
  if(i.id=="q"){S.q=i.value;var p=i.selectionStart;render();var q=$("q");q.focus();q.setSelectionRange(p,p)}
  else if(i.id=="contact")S.contact=i.value});
if(S.key){load().then(function(ok){if(!ok&&S.key&&!S.loaded){render()}})}else render();
setInterval(function(){if(S.key&&S.loaded&&!S.busy&&document.visibilityState=="visible"){api("/api/v1/balance").then(function(j){if(j.ok&&j.balance!=S.bal){S.bal=j.balance;if(S.tab=="home")render()}})}},30000);
</script></body></html>"""


@panel.get("/panel")
def reseller_panel():
    return PAGE, 200, {"Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store"}
