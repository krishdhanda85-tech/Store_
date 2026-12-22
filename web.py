import re
import html as htmllib
import logging
import os
import hmac
import hashlib
import time
import secrets
import csv
import io
from datetime import datetime, timedelta, timezone

import requests

from flask import Flask, request, session, redirect, url_for, render_template, render_template_string, flash, Response
from jinja2 import DictLoader

import provider
import tenancy
import sellers_web
from flask import g
from telethon_admin import register as register_telethon_admin

ADMIN_PASSWORD = os.getenv("ADMIN_PASSWORD", "")

tenancy.init_all()
db = tenancy.db                  # always the shop of the logged-in person (see guard() below)

app = Flask(__name__)
from reseller_api import api as reseller_api_blueprint
from reseller_admin import register as register_reseller_admin
app.register_blueprint(reseller_api_blueprint)
from panel import panel as reseller_panel_blueprint
app.register_blueprint(reseller_panel_blueprint)
register_reseller_admin(app, db)
from suppliers_admin import register as register_suppliers_admin
register_suppliers_admin(app, db)
from topup_admin import register as register_topup_admin
register_topup_admin(app, db)
from growth_admin import register as register_growth_admin
register_growth_admin(app)
from assistant_admin import register as register_assistant_admin
register_assistant_admin(app)
from smart_admin import register as register_smart_admin
register_smart_admin(app)
from catalog_admin import register as register_catalog_admin
register_catalog_admin(app)
from compare_admin import register as register_compare_admin
register_compare_admin(app)
from alerts_admin import register as register_alerts_admin
register_alerts_admin(app)
from joinexempt_admin import register as register_joinexempt_admin
register_joinexempt_admin(app)
from folders_admin import register as register_folders_admin
register_folders_admin(app)
from nets_admin import register as register_nets_admin
register_nets_admin(app)
from netflix_otp import register_admin as register_otp_admin
register_otp_admin(app)
from netflix_admin import register_admin as register_netflix_admin
register_netflix_admin(app)
from cdk_portal import register as register_cdk
register_cdk(app)
app.config["MAX_CONTENT_LENGTH"] = 3 * 1024 * 1024   # QR uploads
import adminsec
from urllib.parse import urlparse


def _make_secret_key():
    """Session signing key.  Best: SECRET_KEY in Railway Variables.  If it is missing we derive a key from a
    server secret (NOT from the admin password - a password-based key can be guessed offline from a cookie)."""
    k = os.getenv("SECRET_KEY")
    if k:
        return k
    base = os.getenv("API_KEY_SECRET") or os.getenv("BOT_TOKEN") or ""
    logging.getLogger("web").warning("SECRET_KEY is not set - set a long random SECRET_KEY in Railway Variables.")
    if base:
        return hmac.new(base.encode(), b"flask-session-v1", hashlib.sha256).hexdigest()
    # Last-resort ephemeral key: safe from password guessing, but sessions reset on restart.
    return secrets.token_hex(32)


app.secret_key = _make_secret_key()
if ADMIN_PASSWORD and len(ADMIN_PASSWORD) < 12:
    logging.getLogger("web").warning("ADMIN_PASSWORD is shorter than 12 characters - use a long unique one.")
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=bool(os.getenv("RAILWAY_ENVIRONMENT")),
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),      # admin must sign in again after 12 hours
)

# ---------------------------------------------------------------- templates
TEMPLATES = {
    "base.html": """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#2a1a6e">
<title>{{ shop }} Admin</title>
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700;800&display=swap" rel="stylesheet">
<script>try{var t=localStorage.getItem("theme");if(t)document.documentElement.setAttribute("data-theme",t);}catch(e){}</script>
<style>
:root{--bg:#f2eee6;--surface:#fffdf8;--ink:#1b1a16;--muted:#6d6a5f;--line:#e4dfd2;--line2:#d2ccbb;--field:#fffdf8;--accent:#0d6b57;--accent2:#095544;--accent-soft:#e1efe8;--link:#0d6b57;--paid:#0d7a56;--pend:#a45f00;--fail:#c2361f;--errbg:#fbe9e4;--grey:#ebe6d9;--greyink:#2b2a24;--side:#14170f;--sidetxt:#a9ad9b;--sideon:#232818;--bar:#cfe3d9;--hero:#14170f;--lime:#d4f54a;--shadow:0 1px 0 #00000008,0 8px 24px -16px #3a35201f}
@media(prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#0d0f0a;--surface:#151810;--ink:#eceee3;--muted:#8f9484;--line:#242819;--line2:#323724;--field:#0f120b;--accent:#d4f54a;--accent2:#c1e43a;--accent-soft:#232b10;--link:#d4f54a;--paid:#79e0a6;--pend:#f0bb4c;--fail:#ff8270;--errbg:#3a1f1a;--grey:#22261a;--greyink:#e2e5d6;--side:#0a0c07;--sidetxt:#8f9484;--sideon:#1c2112;--bar:#2c3517;--hero:#1b2012;--shadow:none}}
:root[data-theme=dark]{--bg:#0d0f0a;--surface:#151810;--ink:#eceee3;--muted:#8f9484;--line:#242819;--line2:#323724;--field:#0f120b;--accent:#d4f54a;--accent2:#c1e43a;--accent-soft:#232b10;--link:#d4f54a;--paid:#79e0a6;--pend:#f0bb4c;--fail:#ff8270;--errbg:#3a1f1a;--grey:#22261a;--greyink:#e2e5d6;--side:#0a0c07;--sidetxt:#8f9484;--sideon:#1c2112;--bar:#2c3517;--hero:#1b2012;--shadow:none}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%}
body{margin:0;font-family:'Instrument Sans',ui-sans-serif,system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;background:var(--bg);color:var(--ink);line-height:1.55;font-size:15px}
a{color:var(--link);text-decoration:none}a:hover{text-decoration:underline}
:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
h2,h3,.brand,.big,.stat span,.stat.lead span{font-family:'Bricolage Grotesque','Instrument Sans',system-ui,sans-serif}
h2{font-size:32px;letter-spacing:-.035em;font-weight:700;margin:0 0 18px;line-height:1.1}
h3{font-size:17px;font-weight:650;margin:0 0 10px;letter-spacing:-.015em}
p{margin:0 0 10px}
code{background:var(--accent-soft);color:var(--ink);padding:2px 7px;border-radius:6px;font-size:13px;overflow-wrap:anywhere}
body.app{display:grid;grid-template-columns:258px minmax(0,1fr);min-height:100vh}
body.bare{display:grid;place-items:center;min-height:100vh;padding:20px;background:var(--hero)}
main{width:100%;max-width:1160px;margin:0 auto;padding:34px 32px 80px}
body.bare main{max-width:420px;padding:0}
.side{position:sticky;top:0;height:100vh;overflow-y:auto;background:var(--side);padding:20px 14px 16px;display:flex;flex-direction:column;scrollbar-width:thin}
.brand{display:flex;align-items:center;gap:11px;padding:2px 8px 16px;color:#f4f6ea;font-weight:700;font-size:19px;letter-spacing:-.03em}
.mark{width:34px;height:34px;border-radius:10px;background:var(--lime);color:#14170f;display:grid;place-items:center;font-weight:800;flex:none;font-family:'Bricolage Grotesque',sans-serif}
.grp{margin:20px 10px 6px;font-size:11px;font-weight:700;color:#6f7560;letter-spacing:.12em;text-transform:uppercase}
.side a.nl,.themebtn{display:flex;align-items:center;gap:11px;padding:9px 11px;border-radius:10px;color:var(--sidetxt);font-weight:550;font-size:14.5px;text-decoration:none}
.side a.nl:hover,.themebtn:hover{background:var(--sideon);color:#f4f6ea;text-decoration:none}
.side a.nl.on{background:var(--lime);color:#14170f;font-weight:700}
.side svg,.topbar svg{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round;flex:none}
.side .badge{margin-left:auto}
.side .out{margin-top:auto;padding-top:16px;border-top:1px solid #ffffff12}
.topbar,.scrim{display:none}
.card{background:var(--surface);border:1px solid var(--line);border-radius:18px;padding:24px;margin-bottom:18px;box-shadow:var(--shadow)}
.stats,.grid{display:grid;grid-template-columns:repeat(2,1fr);gap:12px;margin-bottom:18px}
@media(min-width:760px){.stats,.grid{grid-template-columns:repeat(5,1fr)}}
.stat{background:var(--surface);border:1px solid var(--line);border-radius:16px;padding:16px 18px;box-shadow:var(--shadow)}
.stat small{display:block;color:var(--muted);font-weight:600;font-size:12.5px}
.stat span{display:block;margin-top:6px;font-size:28px;font-weight:700;letter-spacing:-.03em;font-variant-numeric:tabular-nums}
.stat.lead{grid-column:1/-1;background:var(--hero);border-color:var(--hero);padding:26px 28px;border-radius:20px}
.stat.lead small{color:#a4aa94}.stat.lead span{font-size:46px;color:var(--lime)}
.scroll{overflow-x:auto;-webkit-overflow-scrolling:touch}
table{width:100%;border-collapse:collapse;font-size:14px}
th,td{text-align:left;padding:13px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{color:var(--muted);font-weight:650;font-size:12px;letter-spacing:.04em;text-transform:uppercase;white-space:nowrap;border-bottom:1px solid var(--line2)}
td{font-variant-numeric:tabular-nums}
tr:last-child td{border-bottom:0}
tr:hover td{background:var(--accent-soft)}
td form{margin:0 0 6px}td input{min-width:92px;margin:0 0 6px}td button{width:auto;padding:8px 14px;margin:0}
.paid{color:var(--paid)}.pending,.processing{color:var(--pend)}.failed,.refunded{color:var(--fail)}
td.paid,td.pending,td.processing,td.failed,td.refunded{font-weight:700}
td.paid::before,td.pending::before,td.processing::before,td.failed::before,td.refunded::before{content:'';display:inline-block;width:8px;height:8px;border-radius:3px;background:currentColor;margin-right:8px;vertical-align:1px}
input,textarea,select,button{width:100%;padding:11px 13px;margin:6px 0;border-radius:11px;border:1px solid var(--line2);background:var(--field);color:var(--ink);font:inherit;font-size:15px}
input:focus,textarea:focus,select:focus{border-color:var(--accent);box-shadow:0 0 0 4px var(--accent-soft);outline:0}
input::placeholder,textarea::placeholder{color:var(--muted);opacity:.75}
label{display:block;color:var(--muted);font-size:13px;font-weight:600;margin-top:12px}
button{background:var(--ink);border-color:var(--ink);color:var(--surface);font-weight:650;cursor:pointer;transition:transform .12s,background .15s}
button:hover{background:var(--accent);border-color:var(--accent);color:#fff}
button:active{transform:scale(.98)}
.red{background:var(--fail);border-color:var(--fail);color:#fff}.red:hover{background:var(--fail);border-color:var(--fail);filter:brightness(.9);color:#fff}
.green{background:#13805a;border-color:#13805a;color:#fff}.green:hover{background:#0e6a4a;border-color:#0e6a4a;color:#fff}
.grey{background:var(--grey);border-color:var(--grey);color:var(--greyink)}.grey:hover{background:var(--line2);border-color:var(--line2);color:var(--ink)}
.sm{width:auto;padding:7px 13px;font-size:13px;margin:0}
.inline{display:flex;gap:8px;align-items:center}.inline input{margin:0}.inline button{width:auto;margin:0;white-space:nowrap}
.two{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.row{display:flex;gap:8px;flex-wrap:wrap}.row button{flex:1;min-width:110px}
.msg{padding:13px 16px;border-radius:14px;background:var(--accent-soft);border:1px solid var(--line2);margin-bottom:16px;overflow-wrap:anywhere}
.msg.err,.err{background:var(--errbg);border-color:var(--fail)}
.msg b{font-weight:700}
.muted{color:var(--muted);font-size:13px}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;word-break:break-all;font-size:13.5px}
.badge{display:inline-block;background:var(--ink);color:var(--surface);border-radius:99px;padding:1px 9px;font-size:12px;font-weight:800;line-height:1.55}
.side .badge{background:#f0b84a;color:#1b1405}
.side a.nl.on .badge{background:#14170f;color:var(--lime)}
.login{padding:34px 28px}
.login .mark{width:48px;height:48px;border-radius:14px;font-size:22px;margin-bottom:16px}
.login h2{font-size:30px;margin-bottom:4px}
.login button{margin-top:16px;padding:13px}
body.bare .card{border-color:transparent;border-radius:24px}
.page-head{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:20px}
.page-head h2{margin:0}
.seg{display:inline-flex;background:var(--surface);border:1px solid var(--line);border-radius:99px;padding:4px}
.seg a,.tabs a{padding:6px 14px;border-radius:99px;font-size:13px;font-weight:650;color:var(--muted);text-decoration:none}
.seg a:hover{color:var(--ink);text-decoration:none}
.seg a.on,.tabs a.on{background:var(--ink);color:var(--surface)}
.lead2{background:var(--hero);color:#f1f3e6;border-radius:24px;padding:30px 32px;margin-bottom:14px;display:grid;grid-template-columns:1.2fr 1.2fr 1fr;gap:28px;align-items:start}
.lead2 small{color:#a4aa94;font-weight:600;font-size:12.5px;display:block;letter-spacing:.04em;text-transform:uppercase}
.lead2 .big{font-size:54px;font-weight:700;letter-spacing:-.045em;font-variant-numeric:tabular-nums;line-height:1.05;margin-top:6px}
.lead2 .big.profit{color:var(--lime)}.lead2 .big.loss{color:#ff8a7a}
.lead2 .sub{color:#a4aa94;font-size:13px;margin-top:6px}
.lead2 .mini{display:grid;gap:10px;font-size:14px}
.lead2 .mini div{display:flex;justify-content:space-between;gap:12px;border-bottom:1px solid #ffffff1a;padding-bottom:10px}
.lead2 .mini div:last-child{border-bottom:0;padding-bottom:0}
.lead2 .mini span{color:#a4aa94}.lead2 .mini b{font-variant-numeric:tabular-nums}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:18px}
.chart{display:flex;align-items:flex-end;gap:5px;height:180px;margin-top:18px}
.chart .col{flex:1;min-width:0;height:100%;display:flex;flex-direction:column;justify-content:flex-end}
.chart .bar{background:var(--bar);border-radius:6px 6px 2px 2px;display:flex;align-items:flex-end;min-height:3px}
.chart .bar i{display:block;width:100%;background:var(--accent);border-radius:6px 6px 2px 2px}
.xl{display:flex;justify-content:space-between;font-size:12px;color:var(--muted);margin-top:8px}
.dot{display:inline-block;width:9px;height:9px;border-radius:3px;margin:0 5px 0 12px}
.dot.rev{background:var(--bar)}.dot.prof{background:var(--accent)}
.hint{font-weight:500;color:var(--muted);font-size:12.5px}
.tools{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:0 0 12px}
.tools input.tf{margin:0;max-width:300px;padding:9px 12px 9px 36px;border-radius:99px;background:var(--field) url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='16' height='16' viewBox='0 0 24 24' fill='none' stroke='%23889' stroke-width='2' stroke-linecap='round'%3E%3Ccircle cx='11' cy='11' r='7'/%3E%3Cpath d='M20 20l-4-4'/%3E%3C/svg%3E") no-repeat 13px 50%}
.chips{display:inline-flex;gap:6px;flex-wrap:wrap}
.chip{width:auto;margin:0;padding:6px 13px;border-radius:99px;font-size:13px;font-weight:650;background:var(--surface);color:var(--muted);border:1px solid var(--line2)}
.chip:hover{background:var(--surface);border-color:var(--ink);color:var(--ink)}
.chip.on{background:var(--ink);border-color:var(--ink);color:var(--surface)}
.btnlink{display:inline-flex;align-items:center;gap:6px;padding:9px 16px;border-radius:99px;background:var(--grey);color:var(--greyink);font-weight:650;font-size:13px;text-decoration:none}
.btnlink:hover{background:var(--line2);text-decoration:none}
.count{margin-left:auto;font-size:13px;color:var(--muted)}
th[data-sort]{cursor:pointer;user-select:none}th[data-sort]:hover{color:var(--ink)}
th[data-dir=asc]::after{content:' ↑'}th[data-dir=desc]::after{content:' ↓'}
.scroll table thead th,.scroll table tr:first-child th{position:sticky;top:0;background:var(--surface);z-index:1}
.empty{padding:30px 10px;text-align:center;color:var(--muted)}
.msg.toast{transition:opacity .4s,transform .4s}.msg.toast.gone{opacity:0;transform:translateY(-6px)}
.copyable{cursor:copy}.copyable.copied{outline:2px solid var(--paid)}
.themebtn{width:100%;margin:6px 0 0;border:0;background:transparent;text-align:left}
.kbd{font-size:11px;border:1px solid #ffffff2a;border-radius:5px;padding:0 5px;color:var(--sidetxt)}
#pal{position:fixed;inset:0;background:#000a;z-index:10000;display:none;align-items:flex-start;justify-content:center;padding:12vh 14px 0}
#pal.open{display:flex}
#pal .box{width:100%;max-width:480px;background:var(--surface);border:1px solid var(--line2);border-radius:18px;padding:10px;box-shadow:0 24px 70px #0007}
#pal input{margin:0 0 6px}
#pal a{display:block;padding:10px 12px;border-radius:10px;color:var(--ink);font-weight:600;text-decoration:none}
#pal a.sel,#pal a:hover{background:var(--accent-soft);text-decoration:none}
.tr-widget{position:fixed;left:14px;bottom:14px;z-index:900}
.tr-widget>button{width:auto;margin:0;padding:8px 13px;border-radius:99px;font-size:13px;background:var(--surface);color:var(--ink);border:1px solid var(--line2);box-shadow:var(--shadow)}
.tr-widget .tr-body{display:none;margin-top:8px;background:var(--surface);border:1px solid var(--line2);padding:8px 10px;border-radius:14px}
.tr-widget.open .tr-body{display:block}
@media(max-width:900px){
body.app{display:block}
.side{position:fixed;top:0;bottom:0;left:0;width:278px;height:auto;transform:translateX(-102%);transition:transform .22s ease;z-index:40}
body.nav-open .side{transform:none}
.scrim{position:fixed;inset:0;background:#0009;z-index:30}body.nav-open .scrim{display:block}
.topbar{display:flex;align-items:center;gap:12px;position:sticky;top:0;z-index:20;background:var(--side);color:#f4f6ea;padding:10px 14px;font-weight:700;font-family:'Bricolage Grotesque',sans-serif}
.topbar button{width:auto;margin:0;padding:7px 9px;background:transparent;border-color:#ffffff30;color:#f4f6ea;line-height:0}
.topbar .mark{width:30px;height:30px;border-radius:9px;font-size:14px}
main{padding:22px 14px 70px}
h2{font-size:26px}
.card{padding:18px;border-radius:16px}
.stat.lead span{font-size:36px}
.lead2{grid-template-columns:1fr;padding:22px;gap:20px;border-radius:20px}.lead2 .big{font-size:40px}
.cols,.two{grid-template-columns:1fr}
.chart{height:140px}.stat span{font-size:23px}
.stats .stat:last-child:nth-child(odd){grid-column:1/-1}
button,input,select,textarea{min-height:44px}.sm,.chip,.btnlink{min-height:40px}.tr-widget{bottom:76px}
}
@media(prefers-reduced-motion:reduce){*{transition:none!important}}

/* theme v2: light dashboard like the reference */
:root{--bg:#eef0f8;--surface:#fff;--ink:#1f2440;--muted:#7a809b;--line:#e8eaf3;--line2:#d9dcea;--field:#fff;--accent:#5b6cf0;--accent2:#4a5ae0;--accent-soft:#eceefe;--link:#4a5ae0;--grey:#eef0f8;--greyink:#2b3050;--side:#fff;--sidetxt:#5d6482;--sideon:#f3f4fb;--bar:#c9cffa;--hero:#1f2440;--shadow:0 2px 14px #5b6cf014}
@media(prefers-color-scheme:dark){:root:not([data-theme=light]){--bg:#11132a;--surface:#1a1d3a;--ink:#eceefb;--muted:#8d93b5;--line:#2a2e52;--line2:#363b66;--field:#14172f;--accent:#7a88ff;--accent2:#6676f0;--accent-soft:#262b57;--link:#9aa5ff;--grey:#252950;--greyink:#e4e7fb;--side:#161933;--sidetxt:#9ba1c4;--sideon:#22264a;--bar:#343a78;--hero:#1a1d3a;--shadow:none}}
:root[data-theme=dark]{--bg:#11132a;--surface:#1a1d3a;--ink:#eceefb;--muted:#8d93b5;--line:#2a2e52;--line2:#363b66;--field:#14172f;--accent:#7a88ff;--accent2:#6676f0;--accent-soft:#262b57;--link:#9aa5ff;--grey:#252950;--greyink:#e4e7fb;--side:#161933;--sidetxt:#9ba1c4;--sideon:#22264a;--bar:#343a78;--hero:#1a1d3a;--shadow:none}
body,h2,h3,.brand,.big,.stat span,.mark,.topbar{font-family:'Plus Jakarta Sans',ui-sans-serif,system-ui,sans-serif}
.card,.stat{border:0;border-radius:14px}
.side{border-right:1px solid var(--line)}
.brand{color:var(--ink)}
.mark{background:linear-gradient(135deg,#f0457a,#e8305f);color:#fff}
.grp{color:var(--muted)}
.side a.nl:hover,.themebtn:hover{background:var(--sideon);color:var(--ink)}
.side a.nl.on{background:linear-gradient(90deg,#e8305f,#f0457a);color:#fff;box-shadow:0 6px 14px -6px #e8305f99}
.side .out{border-top:1px solid var(--line)}
.kbd{border-color:var(--line2)}
.side a.nl.on .badge{background:#fff;color:#e8305f}
button{background:var(--accent);border-color:var(--accent);color:#fff}
button:hover{background:var(--accent2);border-color:var(--accent2);color:#fff}
.themebtn{background:transparent;color:var(--sidetxt)}.themebtn:hover{background:var(--sideon);color:var(--ink)}
.seg a.on,.tabs a.on,.chip.on{background:var(--accent);border-color:var(--accent);color:#fff}
.chip:hover{border-color:var(--accent);color:var(--accent)}
.badge{background:#e8305f;color:#fff}
.topbar{background:var(--side);color:var(--ink);border-bottom:1px solid var(--line)}
.topbar button{color:var(--ink);border-color:var(--line2)}
body.bare{background:linear-gradient(135deg,#5b6cf0,#8a63f0)}
th{text-transform:none;letter-spacing:0;font-size:12.5px}
tr:hover td{background:var(--bg)}

/* theme v3: glass (purple-pink gradient) for the whole admin site */
:root:root:root:root{--bg:rgba(45,28,115,.9);--surface:rgba(255,255,255,.10);--ink:#fff;--muted:rgba(255,255,255,.72);--line:rgba(255,255,255,.18);--line2:rgba(255,255,255,.28);--field:rgba(255,255,255,.12);--accent:#fff;--accent2:#ece7ff;--accent-soft:rgba(255,255,255,.14);--link:#fff;--paid:#8ff0c8;--pend:#ffd08a;--fail:#ffb0b6;--errbg:rgba(240,80,90,.32);--grey:rgba(255,255,255,.16);--greyink:#fff;--side:rgba(30,16,85,.62);--sidetxt:rgba(255,255,255,.78);--sideon:rgba(255,255,255,.14);--hero:rgba(255,255,255,.12);--bar:rgba(255,255,255,.28);--shadow:none;color-scheme:dark}
html{background:#1a1250}
body,body.bare{background:linear-gradient(165deg,#5a2bc0 0%,#2a6fd6 26%,#1a1250 55%,#d9509a 100%) fixed;color:#fff}
.card,.stat,.kpi,.todo a,.seg,.sub,.facts div,.tr-widget>button,.tr-widget .tr-body{background:rgba(255,255,255,.10);border:1px solid rgba(255,255,255,.22);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px)}
.card,.stat.lead{border-radius:26px}.kpi,.stat{border-radius:22px}
.side{background:var(--side);backdrop-filter:blur(18px);-webkit-backdrop-filter:blur(18px);border-right:1px solid rgba(255,255,255,.18)}
.topbar{background:rgba(30,16,85,.78);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);border-bottom:1px solid rgba(255,255,255,.18)}
.mark{background:linear-gradient(135deg,#f0457a,#8a63f0);color:#fff}
.scroll table thead th,.scroll table tr:first-child th{background:rgba(58,36,140,.95);color:#fff}
tr:hover td{background:rgba(255,255,255,.08)}
th,td{border-bottom-color:rgba(255,255,255,.16)}
input,textarea,select{background:rgba(255,255,255,.12);border:1px solid rgba(255,255,255,.28);color:#fff;border-radius:14px}
input:focus,textarea:focus,select:focus{border-color:#fff;box-shadow:0 0 0 3px rgba(255,255,255,.22)}
input::placeholder,textarea::placeholder{color:rgba(255,255,255,.6)}
option{color:#1b1a30;background:#fff}
button{background:#fff;border-color:#fff;color:#2a1a6e;border-radius:99px}
button:hover{background:#ece7ff;border-color:#ece7ff;color:#2a1a6e}
.red{background:rgba(240,80,90,.85);border-color:transparent;color:#fff}.red:hover{background:#f0505a;color:#fff}
.green{background:rgba(40,190,140,.85);border-color:transparent;color:#fff}.green:hover{background:#28be8c;color:#fff}
.grey{background:rgba(255,255,255,.16);border-color:rgba(255,255,255,.28);color:#fff}.grey:hover{background:rgba(255,255,255,.26);color:#fff}
.topbar button,.themebtn,.tools input.tf{background:transparent;color:#fff}
.themebtn{display:none}
.chip,.btnlink,.seg a{background:rgba(255,255,255,.12);border:1px solid rgba(255,255,255,.25);color:#fff}
.seg{border-radius:99px}.seg a{border-color:transparent;background:transparent}
.chip:hover{border-color:#fff;color:#fff}
.seg a.on,.tabs a.on,.chip.on{background:#fff;border-color:#fff;color:#2a1a6e}
.btnlink:hover{background:rgba(255,255,255,.24);color:#fff}
.badge{background:#fff;color:#c2306e}
.side a.nl.on{background:linear-gradient(90deg,#e8305f,#f0457a);color:#fff}
.msg{background:rgba(255,255,255,.14);border-color:rgba(255,255,255,.3)}
.donut::after{background:#2a1a6e}
#pal .box{background:rgba(40,24,110,.95)}#pal a{color:#fff}
code{background:rgba(255,255,255,.16);color:#fff}
a:hover{text-decoration:underline}
@media(max-width:900px){.card{border-radius:22px}}

/* 2026 visual refresh: premium graphite + emerald, consistent across admin pages */
:root:root:root:root{--bg:#090d12;--surface:#111923;--ink:#edf5f3;--muted:#9aaead;--line:#26363a;--line2:#34484a;--field:#0c141b;--accent:#20c997;--accent2:#16a77e;--accent-soft:rgba(32,201,151,.13);--link:#65e6bd;--paid:#65e6bd;--pend:#ffd078;--fail:#ff8585;--errbg:rgba(255,90,90,.13);--grey:#202d34;--greyink:#eaf4f2;--side:#080e13;--sidetxt:#9fb3b0;--sideon:#142720;--hero:#101d20;--bar:#234c43;--lime:#7cf0c5;--shadow:0 18px 50px rgba(0,0,0,.20);color-scheme:dark}
html{background:#080d12}
body,body.bare{background:radial-gradient(ellipse at 15% 0%,rgba(23,116,91,.20),transparent 34%),radial-gradient(ellipse at 100% 18%,rgba(35,79,91,.18),transparent 32%),#090d12;color:var(--ink)}
body.app{grid-template-columns:250px minmax(0,1fr)}
main{max-width:1320px;padding:34px clamp(16px,3vw,42px) 90px}
.side{background:rgba(7,13,18,.92);border-right:1px solid #203239;backdrop-filter:blur(18px);padding:22px 13px}
.brand{font-size:18px;padding-bottom:22px}
.mark{background:linear-gradient(135deg,#24d6a0,#8af0c8);color:#062019;box-shadow:0 5px 18px rgba(32,201,151,.18)}
.side a.nl{border:1px solid transparent;transition:background .18s,border-color .18s,transform .18s}
.side a.nl:hover{background:#13221f;border-color:#24483d;transform:translateX(2px)}
.side a.nl.on{background:linear-gradient(100deg,#1c9e78,#27c997);color:#041a13;box-shadow:0 7px 22px rgba(32,201,151,.16)}
.grp{color:#66847c;margin-top:22px}
.card,.stat,.kpi,.todo a,.seg,.sub,.facts div,.tr-widget>button,.tr-widget .tr-body{background:linear-gradient(145deg,rgba(19,31,40,.96),rgba(14,24,31,.96));border:1px solid #263b40;box-shadow:0 12px 36px rgba(0,0,0,.16);backdrop-filter:blur(12px)}
.card{border-radius:20px;padding:clamp(17px,2vw,25px)}
.stat,.kpi{border-radius:18px}
.stat.lead,.lead2{background:linear-gradient(125deg,#102b27,#10212a 72%,#142a30);border:1px solid #28534a}
.stat.lead span,.lead2 .big.profit{color:#7cf0c5}
button{background:linear-gradient(120deg,#159c75,#20c997);border-color:#20c997;color:#031b13;border-radius:12px;box-shadow:0 5px 16px rgba(32,201,151,.12)}
button:hover{background:#32d9a8;border-color:#32d9a8;color:#031b13;filter:brightness(1.03)}
button.red,.red{background:#b83e48;border-color:#b83e48;color:white;box-shadow:none}
button.green,.green{background:#138a68;border-color:#138a68;color:white}
button.grey,.grey{background:#202e35;border-color:#34484a;color:#e5f0ee;box-shadow:none}
input,textarea,select{background:#0c151c;border:1px solid #30464a;border-radius:12px;color:#edf5f3}
input:focus,textarea:focus,select:focus{border-color:#20c997;box-shadow:0 0 0 3px rgba(32,201,151,.15)}
input::placeholder,textarea::placeholder{color:#718985}
th{background:#101c23;color:#a9c0bb;border-bottom-color:#34484a}
th,td{border-bottom-color:#26383d}
tr:hover td{background:rgba(32,201,151,.055)}
.badge{background:#1d9b77;color:#041a13}
.side .badge{background:#ffd078;color:#241b08}
.side a.nl.on .badge{background:#071d16;color:#8cf3c9}
.seg a.on,.tabs a.on,.chip.on{background:#20b889;border-color:#20b889;color:#041a13}
.chip,.btnlink,.seg a{background:#15242a;border:1px solid #30464a;color:#d8e9e5}
.msg{background:rgba(32,201,151,.10);border-color:#28584b}
.msg.err,.err{background:rgba(255,95,95,.12);border-color:#8c4147}
.topbar{background:rgba(7,13,18,.94);border-bottom:1px solid #263b40}
body.bare{background:radial-gradient(ellipse at 20% 0%,#174a3d,transparent 50%),#090d12}
body.bare .card{border-color:#263b40}
#pal .box{background:#101c23;border:1px solid #34504c}
#pal a{color:#edf5f3}
.gl{color:#edf5f3}
.gl .gc{background:linear-gradient(145deg,rgba(18,32,39,.97),rgba(13,25,31,.97));border-color:#2a4145;box-shadow:0 12px 34px rgba(0,0,0,.14)}
.gl h2,.gl h3{color:#f1faf7}
.gl .chips2 a{background:#15262b;border-color:#30464a;color:#cfe1dc}
.gl .chips2 a.on{background:#20c997;border-color:#20c997;color:#041a13}
.gl form.df input{background:#0b151b;border-color:#34504c;color:#edf5f3}
.gl form.df button{background:#20c997;color:#041a13}
.gl .todo2 a{background:#142a27;border-color:#2d5548}
.gl .todo2 a b{background:#ff8585;color:#241013}
.gl .gnav{background:rgba(8,17,22,.94);border-color:#34504c}
@media(max-width:900px){body.app{display:block}main{padding:22px 14px calc(100px + env(safe-area-inset-bottom,0px))}.side{box-shadow:18px 0 50px #0008}.topbar{padding:10px 14px}.gnav{background:rgba(8,17,22,.94)!important;border-color:#34504c!important}.gl .g2c{grid-template-columns:1fr}}
@media(max-width:560px){h2{font-size:27px}.card{padding:16px;border-radius:17px}.stat{padding:13px}.stat span{font-size:24px}.two{grid-template-columns:1fr}.gl .hero b{font-size:34px}.gl .tiles b{font-size:21px}}
@media(prefers-reduced-motion:reduce){*,*::before,*::after{scroll-behavior:auto!important;transition:none!important;animation:none!important}}

</style></head><body class="{{ 'app' if session.get('ok') else 'bare' }}">
{% macro ico(n) %}<svg viewBox="0 0 24 24" aria-hidden="true">{% if n=='home' %}<path d="M3 11l9-8 9 8"/><path d="M5 10v10h14V10"/>{% elif n=='box' %}<path d="M21 8l-9-5-9 5 9 5 9-5z"/><path d="M3 8v8l9 5 9-5V8"/><path d="M12 13v8"/>{% elif n=='list' %}<path d="M8 6h13M8 12h13M8 18h13"/><path d="M3 6h.01M3 12h.01M3 18h.01"/>{% elif n=='clock' %}<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>{% elif n=='card' %}<rect x="3" y="5" width="18" height="14" rx="2"/><path d="M3 10h18"/>{% elif n=='qr' %}<rect x="3" y="3" width="7" height="7" rx="1"/><rect x="14" y="3" width="7" height="7" rx="1"/><rect x="3" y="14" width="7" height="7" rx="1"/><path d="M14 14h3v3h-3zM20 14v.01M20 20v.01M17 20h-3"/>{% elif n=='users' %}<circle cx="9" cy="8" r="4"/><path d="M2 21c0-4 3-7 7-7s7 3 7 7"/><path d="M17 4a4 4 0 010 8M22 21c0-3-2-5.5-5-6.5"/>{% elif n=='help' %}<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="3.5"/><path d="M5.6 5.6l3.9 3.9M14.5 14.5l3.9 3.9M18.4 5.6l-3.9 3.9M9.5 14.5l-3.9 3.9"/>{% elif n=='tag' %}<path d="M3 12V3h9l9 9-9 9-9-9z"/><circle cx="7.5" cy="7.5" r="1.2"/>{% elif n=='key' %}<circle cx="8" cy="15" r="4"/><path d="M11 12l9-9M16 7l3 3"/>{% elif n=='shield' %}<path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z"/>{% elif n=='sliders' %}<path d="M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0"/><circle cx="16" cy="6" r="2"/><circle cx="10" cy="12" r="2"/><circle cx="18" cy="18" r="2"/>{% elif n=='out' %}<path d="M9 21H5V3h4"/><path d="M16 17l5-5-5-5M21 12H9"/>{% elif n=='link' %}<path d="M10 14a5 5 0 007 0l3-3a5 5 0 00-7-7l-1 1"/><path d="M14 10a5 5 0 00-7 0l-3 3a5 5 0 007 7l1-1"/>{% elif n=='menu' %}<path d="M4 6h16M4 12h16M4 18h16"/>{% endif %}</svg>{% endmacro %}
{% macro nl(ep, label, icon, count=0, alt='') %}<a class="nl {{ 'on' if request.endpoint == ep or request.endpoint == alt }}" href="{{ url_for(ep) }}">{{ ico(icon) }}<span>{{ label }}</span>{% if count %}<span class="badge">{{ count }}</span>{% endif %}</a>{% endmacro %}
{% if session.get('ok') %}
<div class="topbar"><button type="button" onclick="document.body.classList.toggle('nav-open')" aria-label="Open menu">{{ ico('menu') }}</button><span class="mark">{{ shop[:1]|upper }}</span><span>{{ shop }}</span></div>
<div class="scrim" onclick="document.body.classList.remove('nav-open')"></div>
<aside class="side">
<div class="brand"><span class="mark">{{ shop[:1]|upper }}</span><span>{{ shop }}</span></div>
{{ nl('dashboard','Dashboard','home') }}
<div class="grp">Sales</div>
{{ nl('orders','Orders','list') }}
{{ nl('manual','Pending orders','clock',pending_count) }}
{{ nl('products','Products','box') }}
{% if is_main %}{{ nl('market_admin.home','Supplier offers','users',market_pending) }}{% endif %}
{{ nl('catalog_admin.home','Supplier catalog','link') }}
{{ nl('compare_admin.pick','Compare prices','sliders',0,'compare_admin.view') }}
{{ nl('alerts_admin.home','Stock alerts','clock') }}
{{ nl('folders_admin.home','Folders','box') }}
{{ nl('profit_centre','Profit centre','card') }}
{{ nl('replace_page','Replace product','sliders') }}
<div class="grp">Payments</div>
{{ nl('upipay','UPI payments','card',upi_pending) }}
{{ nl('upi','UPI setup','qr') }}
{{ nl('nets_admin.home','Crypto coins','card') }}
<div class="grp">Customers</div>
{{ nl('users','Users','users') }}
{{ nl('tickets','Support','help',open_tickets,'ticket') }}
{{ nl('assistant_admin.home','AI Assistant','help') }}
{{ nl('smart_admin.home','Smart Promo','sliders') }}
{{ nl('netflix_admin.home','Netflix customers','users') }}
{{ nl('otp_admin.home','Netflix OTP','key') }}
{{ nl('cdk_admin.home','CDK keys','key') }}
{{ nl('userprices','User prices','tag') }}
<div class="grp">Growth</div>
{{ nl('growth_admin.home','Growth settings','sliders') }}
{{ nl('growth_admin.promos','Promo codes','tag') }}
{{ nl('growth_admin.deals','Flash deals','clock') }}
{{ nl('growth_admin.bulk','Bulk prices','box') }}
{{ nl('growth_admin.broadcast','Broadcast','link') }}
{{ nl('growth_admin.reviews','Reviews','help') }}
{{ nl('growth_admin.leaderboard','Leaderboard','users') }}
<div class="grp">System</div>
{% if is_main %}{{ nl('sellers_admin.sellers','Sellers','users',pending_sellers) }}{% else %}{{ nl('connect','Bot & payments','link') }}{% endif %}
{{ nl('suppliers_admin.suppliers','Suppliers API','link') }}
{% if is_main %}{{ nl('topup_admin.topup','Supplier top-up','key') }}{% endif %}
{{ nl('reseller_admin.resellers','Resellers API','key') }}
{{ nl('admins','Admins','shield') }}
{{ nl('joinexempt_admin.home','Join exemptions','shield') }}
{{ nl('emojis','Premium emojis','tag') }}
{{ nl('settings','Settings','sliders') }}
{% if is_main %}{{ nl('telethon_admin_home','Telethon Marketing','link') }}{% endif %}
<div class="out"><button type="button" class="themebtn" id="themebtn">{{ ico('sliders') }}<span>Switch theme</span></button><button type="button" class="themebtn" id="palbtn">{{ ico('list') }}<span>Quick jump</span><span class="kbd" style="margin-left:auto">Ctrl K</span></button>{{ nl('logout','Log out','out') }}</div>
</aside>
{% endif %}
<div class="content"><main>
{% with m = get_flashed_messages(with_categories=true) %}
{% for cat, text in m %}<div class="msg {{ 'err' if cat == 'err' else '' }}">{{ text }}</div>{% endfor %}
{% endwith %}
{% if session.get('ok') and not is_main and tstatus == 'pending' %}<div class="msg err"><b>Waiting for approval.</b> The platform owner has to approve your shop before your bot goes live. You can already fill in <a href="{{ url_for('connect') }}">Bot &amp; payments</a>.</div>{% endif %}
{% if session.get('ok') and not is_main and tstatus == 'active' and not bot_ready %}<div class="msg err"><b>Your bot is not connected yet.</b> Open <a href="{{ url_for('connect') }}">Bot &amp; payments</a> and add your bot token and Telegram ID.</div>{% endif %}
{% if session.get('ok') and shop_closed %}<div class="msg err"><b>The shop is CLOSED.</b> Customers cannot use the bot.
<form method="post" action="{{ url_for('shop_toggle') }}" style="margin:8px 0 0"><input type="hidden" name="state" value="open"><input type="hidden" name="back" value="{{ request.path }}"><button type="submit" class="green sm">Open the shop</button></form></div>{% endif %}
{% block body %}{% endblock %}
</main></div><div class="tr-widget" id="google_translate_element"><button type="button" id="trbtn" aria-expanded="false">🌐 Language</button><div class="tr-body"><div id="google_translate_inner"></div></div></div>
<script>
function googleTranslateElementInit(){new google.translate.TranslateElement({pageLanguage:'en',includedLanguages:'en,es',autoDisplay:false},'google_translate_inner');}
</script><script src="https://translate.google.com/translate_a/element.js?cb=googleTranslateElementInit"></script>
<div id="pal" role="dialog" aria-label="Quick jump"><div class="box"><input id="palin" placeholder="Jump to a page..." autocomplete="off"><div id="pallist"></div></div></div>
<script>
(function(){
var d=document,$=function(q,r){return (r||d).querySelector(q)},$$=function(q,r){return Array.prototype.slice.call((r||d).querySelectorAll(q))};
/* theme */
var tb=$('#themebtn');if(tb)tb.addEventListener('click',function(){var cur=d.documentElement.getAttribute('data-theme');if(!cur)cur=matchMedia('(prefers-color-scheme:dark)').matches?'dark':'light';var n=cur==='dark'?'light':'dark';d.documentElement.setAttribute('data-theme',n);try{localStorage.setItem('theme',n)}catch(e){}});
/* translate widget toggle */
var trb=$('#trbtn');if(trb)trb.addEventListener('click',function(){var w=$('#google_translate_element');w.classList.toggle('open');trb.setAttribute('aria-expanded',w.classList.contains('open'))});
/* toasts */
$$('.msg').forEach(function(m){if(m.classList.contains('err')||m.querySelector('form,a'))return;m.classList.add('toast');setTimeout(function(){m.classList.add('gone');setTimeout(function(){m.remove()},450)},5000)});
/* copy on click */
$$('code,.mono').forEach(function(el){el.classList.add('copyable');el.title='Click to copy';el.addEventListener('click',function(){var t=el.textContent.trim();if(navigator.clipboard)navigator.clipboard.writeText(t).then(function(){el.classList.add('copied');setTimeout(function(){el.classList.remove('copied')},700)})})});
/* table tools: search, status chips, sort, row count */
$$('.scroll > table').forEach(function(t){
 var rows=$$('tr',t).filter(function(r){return !r.querySelector('th')&&r.children.length>1});
 if(rows.length<6||t.hasAttribute('data-nofilter')||t.querySelector('input,textarea,select'))return;
 var wrap=t.parentNode,tools=d.createElement('div');tools.className='tools';
 var inp=d.createElement('input');inp.className='tf';inp.type='search';inp.placeholder='Filter rows (press / )';inp.setAttribute('aria-label','Filter rows');
 var cnt=d.createElement('span');cnt.className='count';
 tools.appendChild(inp);
 var statuses={};rows.forEach(function(r){var c=r.querySelector('td.paid,td.pending,td.processing,td.failed,td.refunded');if(c){var k=c.className.split(' ')[0];r.setAttribute('data-st',k);statuses[k]=1}});
 var active='';
 var keys=Object.keys(statuses);
 if(keys.length>1){var ch=d.createElement('span');ch.className='chips';['all'].concat(keys).forEach(function(k){var b=d.createElement('button');b.type='button';b.className='chip'+(k==='all'?' on':'');b.textContent=k==='all'?'All':k.charAt(0).toUpperCase()+k.slice(1);b.addEventListener('click',function(){active=k==='all'?'':k;$$('.chip',ch).forEach(function(x){x.classList.remove('on')});b.classList.add('on');apply()});ch.appendChild(b)});tools.appendChild(ch)}
 tools.appendChild(cnt);wrap.parentNode.insertBefore(tools,wrap);
 function apply(){var q=inp.value.toLowerCase().trim(),n=0;rows.forEach(function(r){var ok=(!q||r.textContent.toLowerCase().indexOf(q)>-1)&&(!active||r.getAttribute('data-st')===active);r.style.display=ok?'':'none';if(ok)n++});cnt.textContent=n+' of '+rows.length}
 inp.addEventListener('input',apply);apply();
 var ths=$$('th',t);ths.forEach(function(th,i){th.setAttribute('data-sort','');th.addEventListener('click',function(){var dir=th.getAttribute('data-dir')==='asc'?'desc':'asc';ths.forEach(function(x){x.removeAttribute('data-dir')});th.setAttribute('data-dir',dir);var body=rows[0].parentNode;rows.slice().sort(function(a,b){var x=(a.children[i]||{}).textContent||'',y=(b.children[i]||{}).textContent||'';var nx=parseFloat(x.replace(/[^0-9.-]/g,'')),ny=parseFloat(y.replace(/[^0-9.-]/g,''));var c=(!isNaN(nx)&&!isNaN(ny)&&/^[ @0-9.,-]*$/.test(x.trim().slice(0,1)+'0'))?nx-ny:x.localeCompare(y);return dir==='asc'?c:-c}).forEach(function(r){body.appendChild(r)})})});
});
/* quick jump palette */
var pal=$('#pal'),pin=$('#palin'),pl=$('#pallist'),links=$$('.side a.nl').map(function(a){return {t:a.textContent.replace(/[0-9]+$/,'').trim(),h:a.href}});
function draw(){var q=pin.value.toLowerCase();pl.innerHTML='';links.filter(function(l){return l.t.toLowerCase().indexOf(q)>-1}).forEach(function(l,i){var a=d.createElement('a');a.href=l.h;a.textContent=l.t;if(i===0)a.className='sel';pl.appendChild(a)})}
function openPal(){if(!pal)return;pal.classList.add('open');pin.value='';draw();pin.focus()}
function closePal(){pal.classList.remove('open')}
if(pal){pin.addEventListener('input',draw);pin.addEventListener('keydown',function(e){if(e.key==='Enter'){var a=$('a',pl);if(a)location.href=a.href}});pal.addEventListener('click',function(e){if(e.target===pal)closePal()});var pb=$('#palbtn');if(pb)pb.addEventListener('click',function(){d.body.classList.remove('nav-open');openPal()})}
d.addEventListener('keydown',function(e){
 if((e.ctrlKey||e.metaKey)&&e.key.toLowerCase()==='k'){e.preventDefault();openPal();return}
 if(e.key==='Escape'&&pal)closePal();
 var tag=(e.target.tagName||'').toLowerCase();
 if(e.key==='/'&&tag!=='input'&&tag!=='textarea'&&tag!=='select'){var f=$('input.tf');if(f){e.preventDefault();f.focus()}}
});
})();
</script>
</body></html>""",
    "login.html": """{% extends 'base.html' %}{% block body %}
<div class="card login">
<div class="mark">{{ shop[:1]|upper }}</div>
<h2>{{ shop }}</h2>
<p class="muted">Sign in to manage your store.</p>
<form method="post">
<label for="em">E-mail <span class="muted">(sellers; leave empty if you are the platform owner)</span></label>
<input id="em" type="email" name="email" placeholder="you@example.com" autofocus>
<label for="pw">Password</label>
<input id="pw" type="password" name="password" placeholder="Password" required>
<button type="submit">Sign in</button>
</form>
{% if signup != 'closed' %}<p class="muted" style="margin:14px 0 0"><a href="{{ url_for('register_seller') }}">Want your own shop? Create a seller account</a></p>{% endif %}</div>{% endblock %}""",
    "verify.html": """{% extends 'base.html' %}{% block body %}
<div class="card login">
<div class="mark">&#128272;</div>
<h2>Verification code</h2>
<p class="muted">A 6-digit code was sent to your Telegram. It is valid for 5 minutes.</p>
<form method="post">
<input name="code" inputmode="numeric" autocomplete="one-time-code" maxlength="6" pattern="[0-9]{6}" placeholder="000000" required autofocus>
<button type="submit">Verify</button>
</form>
<p class="muted" style="margin:14px 0 0"><a href="{{ url_for('login') }}">Back to sign in</a></p></div>{% endblock %}""",
    "dashboard.html": """{% extends 'base.html' %}{% block body %}
<style>
.gl{--g:rgba(255,255,255,.10);--gb:rgba(255,255,255,.22);color:#fff;margin-bottom:84px}
.gl a{color:#fff}.gl .m{opacity:.78}
.gl .gc{background:var(--g);border:1px solid var(--gb);border-radius:26px;padding:16px 18px;margin-bottom:12px}
.gl h2{color:#fff;font-size:24px;margin:0 0 12px}.gl h3{color:#fff;font-size:16px;margin:0 0 8px}
.gl .chips2{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:12px}
.gl .chips2 a{padding:7px 14px;border-radius:99px;font-size:13px;font-weight:650;background:var(--g);border:1px solid var(--gb);text-decoration:none;min-height:36px;display:inline-flex;align-items:center}
.gl .chips2 a.on{background:#fff;color:#2a1a6e}
.gl form.df{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.gl form.df input{width:auto;flex:1;min-width:130px;margin:0;background:rgba(255,255,255,.12);border:1px solid rgba(255,255,255,.28);color:#fff;color-scheme:dark;border-radius:14px}
.gl form.df button{background:#fff;color:#2a1a6e;border:0;border-radius:99px;padding:0 20px;font-weight:700;min-height:40px;width:auto;margin:0}
.gl .hero b{display:block;font-size:38px;font-weight:800;letter-spacing:-.02em;line-height:1.15;font-variant-numeric:tabular-nums}
.gl .hero svg{width:100%;height:70px;display:block;margin-top:8px}
.gl .tiles{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin-bottom:12px}
.gl .tiles .gc{margin:0;padding:14px 16px;border-radius:22px}
.gl .tiles small{display:block;opacity:.8;font-size:13px}.gl .tiles b{font-size:24px;font-weight:800;font-variant-numeric:tabular-nums}
.gl .tiles em{display:block;font-style:normal;font-size:12px;opacity:.7}
.gl .row{display:flex;justify-content:space-between;align-items:center;gap:10px;padding:10px 0;border-top:1px solid rgba(255,255,255,.18)}
.gl .row:first-of-type{border-top:0}.gl .row small{display:block;opacity:.7;font-size:12px}
.gl .pill{border-radius:99px;padding:3px 13px;font-size:12px;font-weight:650;white-space:nowrap}
.gl .p-paid{background:rgba(60,200,150,.35);color:#d9fff0}.gl .p-pend{background:rgba(255,170,80,.42);color:#fff0dc}.gl .p-fail{background:rgba(240,80,90,.45);color:#ffe3e5}
.gl .g2c{display:grid;grid-template-columns:1fr 1fr;gap:12px}
.gl .bar{height:9px;border-radius:9px;background:rgba(255,255,255,.18);margin-top:5px;overflow:hidden}.gl .bar i{display:block;height:100%;background:#fff;border-radius:9px}
.gl .cb{display:flex;align-items:flex-end;gap:3px;height:110px;margin-top:8px}.gl .cb div{flex:1;height:100%;display:flex;align-items:flex-end}.gl .cb i{display:block;width:100%;min-height:3px;border-radius:4px 4px 0 0;background:rgba(255,255,255,.85)}
.gl .todo2{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}
.gl .todo2 a{padding:8px 14px;border-radius:99px;background:var(--g);border:1px solid var(--gb);font-weight:650;font-size:13px;text-decoration:none}.gl .todo2 a b{background:#fff;color:#c2361f;border-radius:99px;padding:1px 8px;margin-right:6px}
.gl .note{background:rgba(255,170,80,.25);border:1px solid rgba(255,200,120,.5);border-radius:18px;padding:10px 14px;margin-bottom:12px;font-size:13px}
.gl .xl2{display:flex;justify-content:space-between;font-size:11px;opacity:.7;margin-top:4px}
.gnav{display:none}
@media(max-width:900px){.gl .g2c{grid-template-columns:1fr}
.gnav{display:flex;position:fixed;left:12px;right:12px;bottom:calc(10px + env(safe-area-inset-bottom,0px));z-index:30;justify-content:space-around;background:rgba(40,24,100,.88);backdrop-filter:blur(14px);-webkit-backdrop-filter:blur(14px);border:1px solid rgba(255,255,255,.25);border-radius:26px;padding:8px 4px}
.gnav a,.gnav button{background:none;border:0;color:#fff;font:inherit;font-size:12px;text-align:center;text-decoration:none;opacity:.8;min-height:44px;width:auto;margin:0;padding:2px 10px}.gnav .on{opacity:1;font-weight:700}
.gnav svg{width:22px;height:22px;display:block;margin:0 auto 2px;fill:none;stroke:currentColor;stroke-width:1.8;stroke-linecap:round;stroke-linejoin:round}}
</style>
<div class="gl">
<h2>Dashboard</h2>
<div class="chips2">{% for k, lbl in ranges %}<a href="{{ url_for('dashboard', range=k) }}" class="{{ 'on' if k == rng }}">{{ lbl }}</a>{% endfor %}</div>
<div class="gc"><form method="get" action="{{ url_for('dashboard') }}" class="df">
<input type="date" name="from" value="{{ dfrom }}" max="{{ d.today }}" aria-label="From date"><span class="m">to</span>
<input type="date" name="to" value="{{ dto }}" max="{{ d.today }}" aria-label="To date"><button>Show</button></form></div>
{% set low_n = d.low|length %}
<div class="todo2">
{% if pending_count %}<a href="{{ url_for('manual') }}"><b>{{ pending_count }}</b>Orders to deliver</a>{% endif %}
{% if upi_pending %}<a href="{{ url_for('upipay') }}"><b>{{ upi_pending }}</b>UPI payments to check</a>{% endif %}
{% if open_tickets %}<a href="{{ url_for('tickets') }}"><b>{{ open_tickets }}</b>Open support tickets</a>{% endif %}
{% if low_n %}<a href="{{ url_for('products') }}"><b>{{ low_n }}</b>Products low on stock</a>{% endif %}
</div>
{% if d.nocost %}<div class="note">{{ d.nocost }} sale{{ '' if d.nocost == 1 else 's' }} in this period {{ 'has' if d.nocost == 1 else 'have' }} no cost price, so profit looks too high. <a href="{{ url_for('products') }}"><u>Set the cost price</u></a></div>{% endif %}
<div class="gc hero"><span class="m" style="font-size:13px">Profit (USDT) &middot; {{ d.period }}</span>
<b>${{ '%.2f'|format(d.profit) }}</b><span class="m" style="font-size:13px">{{ '%.1f'|format(d.margin) }}% margin</span>
<svg viewBox="0 0 600 190" preserveAspectRatio="none" aria-hidden="true"><path d="{{ d.rev_line }}" fill="none" stroke="rgba(255,255,255,.45)" stroke-width="2" vector-effect="non-scaling-stroke" stroke-linejoin="round"/><path d="{{ d.prof_line }}" fill="none" stroke="#fff" stroke-width="3.5" stroke-linecap="round" vector-effect="non-scaling-stroke" stroke-linejoin="round"/></svg>
<div class="xl2"><span>{{ d.days[0].label }}</span><span>{{ d.days[-1].label }}</span></div></div>
<div class="tiles">
<div class="gc"><small>Revenue</small><b>${{ '%.2f'|format(d.rev) }}</b><em>Cost ${{ '%.2f'|format(d.cost) }}</em></div>
<div class="gc"><small>Orders</small><b>{{ d.n }}</b><em>{{ d.units }} items</em></div>
<div class="gc"><small>New users</small><b>{{ d.new_users }}</b><em>{{ d.users }} total</em></div>
<div class="gc"><small>Pending</small><b>{{ d.pending + d.processing }}</b><em>{{ d.failed }} failed</em></div>
</div>
<div class="gc"><h3>Recent orders</h3>
{% for o in rows %}<div class="row"><div>{{ o.product or o.product_id }}<small>#{{ o.id }} &middot; {{ ('@' ~ o.username) if o.username else o.user_id }} &middot; {{ o.quantity }} &times; &middot; {{ '%.2f'|format(o.amount) }}</small></div>
<span class="pill {{ 'p-paid' if o.status == 'paid' else ('p-fail' if o.status == 'failed' else 'p-pend') }}">{{ o.status|capitalize }}</span></div>
{% else %}<div class="m" style="padding-top:6px">No orders in this period.</div>{% endfor %}
<p style="margin:10px 0 0"><a href="{{ url_for('orders') }}"><u>See all orders</u></a></p></div>
<div class="g2c">
<div class="gc"><h3>Best sellers</h3>
{% for t in d.top %}<div class="row"><div>{{ t.name }}<small>{{ t.units }} sold &middot; ${{ '%.2f'|format(t.rev) }}</small></div><b>{{ '%.2f'|format(t.profit) }}</b></div>
{% else %}<div class="m">No sales in this period.</div>{% endfor %}</div>
<div class="gc"><h3>Products bought</h3>
{% for x in d.prod %}<div style="margin-top:8px"><div style="display:flex;justify-content:space-between;font-size:13.5px;gap:8px"><span>{{ x.name }}</span><span>{{ x.units }}</span></div><div class="bar"><i style="width:{{ (x.units / d.prod_max * 100)|round(1) }}%"></i></div></div>
{% else %}<div class="m">No sales in this period.</div>{% endfor %}</div>
</div>
<div class="g2c">
<div class="gc"><h3>New customers per day</h3><span class="m" style="font-size:13px">{{ d.cust_total }} joined</span>
<div class="cb">{% for x in d.cust_days %}<div title="{{ x.label }}: {{ x.n }}"><i style="height:{{ x.h }}%"></i></div>{% endfor %}</div>
<div class="xl2"><span>{{ d.cust_days[0].label }}</span><span>{{ d.cust_days[-1].label }}</span></div></div>
<div class="gc"><h3>Running low on stock</h3>
{% for p in d.low %}<div class="row"><span>{{ p.name }}</span><span class="pill {{ 'p-fail' if p.stock == 0 else 'p-pend' }}">{{ 'Out' if p.stock == 0 else (p.stock ~ ' left') }}</span></div>
{% else %}<div class="m">All products have enough stock.</div>{% endfor %}
<p style="margin:10px 0 0"><a href="{{ url_for('products') }}"><u>Add stock</u></a></p></div>
</div>
<div class="m" style="font-size:12.5px;display:flex;gap:16px;flex-wrap:wrap;padding:2px 6px">
<span>Bot sales ${{ '%.2f'|format(d.bot.rev) }}</span><span>Reseller API ${{ '%.2f'|format(d.api.rev) }}</span><span>Deposits ${{ '%.2f'|format(d.dep_amt) }}</span></div>
</div>
<nav class="gnav" aria-label="Quick menu">
<a href="{{ url_for('dashboard') }}" class="on"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 11l9-8 9 8"/><path d="M5 10v10h14V10"/></svg>Home</a>
<a href="{{ url_for('orders') }}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 6h13M8 12h13M8 18h13"/><path d="M3 6h.01M3 12h.01M3 18h.01"/></svg>Orders</a>
<a href="{{ url_for('products') }}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M21 8l-9-5-9 5 9 5 9-5z"/><path d="M3 8v8l9 5 9-5V8"/><path d="M12 13v8"/></svg>Products</a>
<button type="button" onclick="document.body.classList.toggle('nav-open')"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 6h.01M12 6h.01M19 6h.01M5 12h.01M12 12h.01M19 12h.01M5 18h.01M12 18h.01M19 18h.01"/></svg>More</button>
</nav>{% endblock %}""",
    "profit.html": """{% extends 'base.html' %}{% block body %}
<div class="page-head"><h2>Profit centre</h2><a class="btnlink" href="{{ url_for('profit_export', range=rng, product=pid, **{'from': dfrom, 'to': dto}) }}">Download CSV</a></div>
<div class="card"><form method="get" style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
<input type="date" name="from" value="{{ dfrom }}" style="width:auto;margin:0" aria-label="From date"><span class="muted">to</span>
<input type="date" name="to" value="{{ dto }}" style="width:auto;margin:0" aria-label="To date"><button class="chip on" style="min-height:40px">Show dates</button>
{% for k, label in ranges %}<a href="{{ url_for('profit_centre', range=k, product=pid) }}" class="chip {{ 'on' if k == rng }}" style="text-decoration:none;display:inline-flex;align-items:center">{{ label }}</a>{% endfor %}
<select name="product" onchange="this.form.submit()"><option value="">All products</option>{% for p in prods %}<option value="{{ p.id }}" {{ 'selected' if p.id == pid }}>{{ p.name }}</option>{% endfor %}</select>
{% if rng != 'custom' %}<input type="hidden" name="range" value="{{ rng }}">{% endif %}</form>
<p style="margin:8px 0 0">Showing: <b>{{ period }}</b></p>
<p class="muted" style="margin:8px 0 0">Each sale keeps the cost it was sold at. Changing a price or cost later does <b>not</b> change old profit.</p></div>
{% if d.nocost %}<div class="msg">{{ d.nocost }} sale{{ '' if d.nocost == 1 else 's' }} in this view {{ 'has' if d.nocost == 1 else 'have' }} no cost, so profit looks too high.
<form method="post" action="{{ url_for('profit_fill') }}" style="display:inline"><button class="chip">Fill with current cost</button></form></div>{% endif %}
<div class="card"><div class="kpis">
<div class="kpi"><div><small>Revenue (USDT)</small><b>{{ '%.2f'|format(d.rev) }}</b><em>{{ d.n }} orders, {{ d.units }} items</em></div></div>
<div class="kpi"><div><small>Cost paid</small><b>{{ '%.2f'|format(d.cost) }}</b></div></div>
<div class="kpi"><div><small>Profit</small><b class="{{ 'paid' if d.profit >= 0 else 'failed' }}">{{ '%.2f'|format(d.profit) }}</b><em>{{ '%.1f'|format(d.margin) }}% margin, {{ '%.3f'|format(d.per_item) }} per item</em></div></div>
</div></div>
<div class="card"><h3 style="margin-top:0">By product</h3><div class="scroll"><table>
<tr><th>Product</th><th>Sold</th><th>Revenue</th><th>Cost</th><th>Profit</th></tr>
{% for r in d.by_product %}<tr><td>{{ r.name }}</td><td>{{ r.units }}</td><td>{{ '%.2f'|format(r.rev) }}</td><td>{{ '%.2f'|format(r.cost) }}</td><td><span class="{{ 'paid' if r.profit >= 0 else 'failed' }}">{{ '%.2f'|format(r.profit) }}</span></td></tr>
{% else %}<tr><td colspan="5" class="empty">No paid sales in this period.</td></tr>{% endfor %}
</table></div></div>
<div class="card"><h3 style="margin-top:0">Every sale</h3><div class="scroll"><table>
<tr><th>Date</th><th>Product</th><th>Qty</th><th>Price each</th><th>Cost each</th><th>Profit</th></tr>
{% for r in d.ledger %}<tr><td>{{ (r.ts or '')[:16].replace('T',' ') }}{% if r.src == 'api' %} <small class="muted">API</small>{% endif %}</td><td>{{ r.name }}</td><td>{{ r.q }}</td>
<td>{{ '%.3f'|format(r.unit_price or 0) }}</td><td>{{ '%.3f'|format(r.uc) if r.uc is not none else '-' }}</td>
<td><span class="{{ 'paid' if r.profit >= 0 else 'failed' }}">{{ '%.2f'|format(r.profit) }}</span></td></tr>
{% else %}<tr><td colspan="6" class="empty">No sales yet.</td></tr>{% endfor %}
</table></div></div>
<div class="card"><h3 style="margin-top:0">Price &amp; cost changes</h3><div class="scroll"><table>
<tr><th>When (UTC)</th><th>Product</th><th>What</th><th>Old</th><th>New</th></tr>
{% for r in d.changes %}<tr><td>{{ (r.ts or '')[:16] }}</td><td>{{ r.name }}</td><td>{{ r.field }}</td><td>{{ '%.3f'|format(r.old_value) if r.old_value is not none else '-' }}</td><td>{{ '%.3f'|format(r.new_value) if r.new_value is not none else '-' }}</td></tr>
{% else %}<tr><td colspan="5" class="empty">Changes are recorded from now on.</td></tr>{% endfor %}
</table></div></div>{% endblock %}""",
    "orders.html": """{% extends 'base.html' %}{% block body %}
<div class="page-head"><h2>Orders</h2><a class="btnlink" href="{{ url_for('orders_export') }}">Download CSV</a></div>
<div class="card">{% include 'orders_table.html' %}</div>{% endblock %}""",
    "orders_table.html": """<div class="scroll"><table>
<tr><th>Order</th><th>User</th><th>Product</th><th>Qty</th><th>Amount</th><th>Status</th><th>Created</th></tr>
{% for o in rows %}<tr>
<td>{{ o.id }}</td>
<td>{{ ('@' ~ o.username) if o.username else o.user_id }}</td>
<td>{{ o.product or o.product_id }}</td>
<td>{{ o.quantity }}</td>
<td>{{ '%.2f'|format(o.amount) }}</td>
<td class="{{ o.status }}">{{ o.status }}{% if o.failure_reason %} ({{ o.failure_reason }}){% endif %}</td>
<td>{{ (o.created_at or '')[:16].replace('T',' ') }}</td>
</tr>{% else %}<tr><td colspan="7" class="empty">No orders yet. They appear here as soon as a customer buys.</td></tr>{% endfor %}
</table></div>""",
    "admins.html": """{% extends 'base.html' %}{% block body %}
<h2>Bot admins</h2>
<div class="card"><div class="scroll"><table>
<tr><th>Telegram ID</th><th>Added</th><th></th></tr>
{% for a in rows %}<tr><td>{{ a.user_id }}</td>
<td>{{ (a.added_at or '')[:16].replace('T',' ') }}</td>
<td><form method="post" action="{{ url_for('remove_admin', uid=a.user_id) }}" onsubmit="return confirm('Remove this admin?')">
<button type="submit" class="red sm">Remove</button></form></td></tr>
{% else %}<tr><td colspan="3">No extra admins. (The owner always has access.)</td></tr>{% endfor %}
</table></div></div>
<div class="card"><h3>Add admin</h3>
<form method="post" action="{{ url_for('add_admin') }}">
<input name="uid" type="number" placeholder="Telegram numeric ID" required>
<button type="submit">Add admin</button></form></div>{% endblock %}""",
    "userprices.html": """{% extends 'base.html' %}{% block body %}
<h2>User-specific prices</h2>
<div class="card"><div class="scroll"><table>
<tr><th>Username</th><th>Product</th><th>Price</th><th></th></tr>
{% for r in rows %}<tr><td>@{{ r.username }}</td><td>{{ r.product or r.product_id }}</td>
<td>{{ '%.2f'|format(r.price) }}</td>
<td><form method="post" action="{{ url_for('delete_user_price') }}">
<input type="hidden" name="username" value="{{ r.username }}">
<input type="hidden" name="pid" value="{{ r.product_id }}">
<button type="submit" class="red sm">Delete</button></form></td></tr>
{% else %}<tr><td colspan="4">No user-specific prices set.</td></tr>{% endfor %}
</table></div></div>
<div class="card"><h3>Set user price</h3>
<form method="post" action="{{ url_for('set_user_price') }}">
<input name="username" placeholder="Telegram username (without @)" required>
<select name="pid" required>
{% for p in products %}<option value="{{ p.id }}">{{ p.id }} - {{ p.name }} (default {{ p.price }})</option>{% endfor %}
</select>
<input name="price" type="number" step="0.01" min="0" placeholder="Price (USDT)" required>
<button type="submit">Save</button></form></div>{% endblock %}""",
    "products.html": """{% extends 'base.html' %}{% block body %}
<style>
[hidden]{display:none!important}
.pbar{display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-bottom:14px}
.pbar input{margin:0;flex:1;min-width:160px}
.sumline{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px}
.sumline span{background:var(--surface);border:1px solid var(--line);border-radius:99px;padding:5px 12px;font-size:13px;font-weight:700;color:var(--muted)}
.sumline span.w{color:var(--pend);border-color:var(--pend)}
.sumline span.b{color:var(--fail);border-color:var(--fail)}
.prod{background:var(--surface);border:1px solid var(--line);border-radius:14px;margin-bottom:10px;box-shadow:var(--shadow)}
.prod>summary{list-style:none;cursor:pointer;display:flex;justify-content:space-between;align-items:center;gap:12px;padding:14px 16px;flex-wrap:wrap}
.prod>summary::-webkit-details-marker{display:none}
.prod[open]>summary{border-bottom:1px solid var(--line)}
.pn{min-width:0;flex:1 1 200px}
.pn b{display:block;font-size:15.5px;overflow-wrap:anywhere}
.pn small{color:var(--muted);font-size:12.5px}
.pm{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.pill{border-radius:99px;padding:3px 10px;font-size:12.5px;font-weight:700;background:var(--grey);color:var(--greyink)}
.pill.ok{background:var(--accent-soft);color:var(--paid)}
.pill.low{background:#f0b84a33;color:var(--pend)}
.pill.out{background:var(--errbg);color:var(--fail)}
.pr{font-weight:800;font-variant-numeric:tabular-nums}
.pf{font-weight:800;font-size:13px;border-radius:8px;padding:3px 9px}
.pf.good{background:var(--accent-soft);color:var(--paid)}
.pf.bad{background:var(--errbg);color:var(--fail)}
.pf.warn{background:#f0b84a33;color:var(--pend)}
.pbody{padding:6px 16px 16px}
.sec{margin-top:16px;padding-top:14px;border-top:1px dashed var(--line2)}
.sec:first-child{margin-top:8px;padding-top:0;border-top:0}
.sec h4{margin:0 0 4px;font-size:14px;font-weight:800}
.profit{margin:10px 0 4px;padding:10px 12px;border-radius:10px;background:var(--grey);color:var(--greyink);font-weight:800;font-size:14px}
.profit.good{background:var(--accent-soft);color:var(--paid)}
.profit.bad{background:var(--errbg);color:var(--fail)}
.chips{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin:6px 0 2px}
.chips small{color:var(--muted);font-weight:600;font-size:12.5px}
.chip{width:auto;margin:0;padding:5px 11px;font-size:13px;border-radius:99px;background:var(--grey);border-color:var(--grey);color:var(--greyink)}
.chip:hover{background:var(--line2);border-color:var(--line2)}
.seg2{display:flex;gap:8px;margin:6px 0}
.seg2 label{flex:1;margin:0;display:flex;align-items:center;gap:8px;padding:10px 12px;border:1px solid var(--line2);border-radius:10px;cursor:pointer;color:var(--ink);font-size:14px}
.seg2 input{width:auto;margin:0}
.sub{margin-top:12px;border:1px solid var(--line);border-radius:10px;background:var(--bg)}
.sub>summary{cursor:pointer;padding:10px 12px;font-weight:700;font-size:13.5px;color:var(--muted)}
.sub>div{padding:0 12px 12px}
.srow{display:flex;gap:8px;align-items:center;justify-content:space-between;border-bottom:1px solid var(--line);padding:6px 0}
.srow .mono{font-size:12.5px;min-width:0;flex:1}
.srow form{margin:0}
.srow button{margin:0}
.note{background:#f0b84a22;border:1px solid #f0b84a77;border-radius:10px;padding:10px 12px;margin-bottom:14px;font-size:14px}
/* Digital Store neon products workspace */
.prod{background:linear-gradient(145deg,#121b15,#0b110d);border:1px solid #294b32;border-radius:16px;box-shadow:0 10px 26px #0005}
.prod>summary{padding:16px}.prod[open]>summary{border-color:#294b32}
.pn b{color:#f1fff1}.pn small{color:#9bb39e}.pm .pr{color:#b9ff9b}
.pill.ok,.pf.good{background:#173b20;color:#aaff91}.pill.low,.pf.warn{background:#42351a;color:#ffd27a}.pill.out,.pf.bad{background:#40201d;color:#ff9b8d}
.pbody{color:#eaf5eb}.sec{border-color:#2b4230}.sec h4{color:#c9f4c5}
.prod input,.prod select,.prod textarea,.pbar input{background:#0b140e;color:#efffef;border:1px solid #2a4b32;border-radius:10px}
.prod input:focus,.prod select:focus,.prod textarea:focus,.pbar input:focus{outline:0;border-color:#79ef4b;box-shadow:0 0 0 3px #79ef4b22}
.prod button:not(.chip):not(.cpc){background:linear-gradient(110deg,#55d936,#a0f34d);color:#071008;border:0;border-radius:10px;font-weight:800}
.prod button.red{background:#6a2925;color:#fff}.chip,.cpc{background:#18291c;color:#d8f6d6;border:1px solid #315438}.cpc.on{background:#79ef4b;color:#071008}
.sub{background:#0d1710;border-color:#294b32}.sub>summary{color:#c8e8c9}.sub>div{color:#eaf5eb}
.srow{border-color:#294b32}.profit{background:#17271b;color:#d9f7d8}.profit.good{background:#173b20;color:#aaff91}.profit.bad{background:#40201d;color:#ff9b8d}
.sumline span{background:#111c14;border-color:#294b32;color:#c7e6c8}.sumline span.w{color:#ffd27a}.sumline span.b{color:#ff9b8d}
.note{background:#3c3219;border-color:#75602b;color:#ffe1a1}
</style>
{% set ns = namespace(out=0, nc=0) %}
{% for p in products %}{% set u0 = p.cost if p.cost is not none else p.api_cost %}{% if u0 is not number %}{% set ns.nc = ns.nc + 1 %}{% endif %}{% if p.kind != 'manual' and p.stock == 0 %}{% set ns.out = ns.out + 1 %}{% endif %}{% endfor %}
{% set cats = products|map(attribute='category')|select|unique|list %}
<datalist id="cats">{% for c in cats %}<option value="{{ c }}">{% endfor %}</datalist>
{% macro catpick(value, cats) %}<div class="catpick" data-cp><input type="hidden" name="category" value="{{ value or '' }}">
<div class="cpchips"><button type="button" class="cpc{{ ' on' if not value }}" data-v="">No category</button>{% for c in cats %}<button type="button" class="cpc{{ ' on' if c == value }}" data-v="{{ c }}">{{ c }}</button>{% endfor %}{% if value and value not in cats %}<button type="button" class="cpc on" data-v="{{ value }}">{{ value }}</button>{% endif %}<button type="button" class="cpc new" data-new="1">+ New</button></div>
<div class="cpnew" hidden><input type="text" maxlength="60" placeholder="Type new category name" autocomplete="off"><button type="button" class="sm" data-addnew="1">Add</button></div></div>{% endmacro %}
<style>
.catpick{margin:4px 0 12px}
.cpchips{display:flex;gap:7px;flex-wrap:wrap}
.cpc{width:auto;margin:0;min-height:0;padding:8px 14px;border-radius:99px;font-size:13px;font-weight:650;background:var(--surface);color:var(--muted);border:1px solid var(--line2);cursor:pointer}
.cpc.on{background:var(--ink,#111);color:#fff;border-color:var(--ink,#111)}
.cpc.new{border-style:dashed}
.cpnew{display:flex;gap:8px;margin-top:8px}.cpnew input{margin:0;flex:1}.cpnew button{margin:0;width:auto}
</style>
<script>
document.addEventListener('click',function(e){
  var b=e.target.closest('.cpc,[data-addnew]');if(!b)return;
  var box=b.closest('[data-cp]');if(!box)return;
  var hid=box.querySelector('input[name=category]'),nw=box.querySelector('.cpnew');
  if(b.dataset.new){nw.hidden=!nw.hidden;if(!nw.hidden)nw.querySelector('input').focus();return;}
  if(b.dataset.addnew){
    var inp=nw.querySelector('input'),v=inp.value.replace(/\\s+/g,' ').trim();if(!v)return;
    var ex=[].slice.call(box.querySelectorAll('.cpc[data-v]')).filter(function(x){return x.dataset.v.toLowerCase()===v.toLowerCase();})[0];
    if(!ex){ex=document.createElement('button');ex.type='button';ex.className='cpc';ex.dataset.v=v;ex.textContent=v;box.querySelector('.cpchips').insertBefore(ex,box.querySelector('.cpc.new'));}
    inp.value='';nw.hidden=true;b=ex;
  }
  hid.value=b.dataset.v;
  [].forEach.call(box.querySelectorAll('.cpc[data-v]'),function(x){x.classList.toggle('on',x===b);});
});
document.addEventListener('keydown',function(e){if(e.key==='Enter'&&e.target.closest('.cpnew')){e.preventDefault();e.target.closest('.cpnew').querySelector('[data-addnew]').click();}});
</script>

<div class="page-head"><h2>Products</h2>
<div style="display:flex;gap:8px;flex-wrap:wrap"><button class="sm" type="button" onclick="var b=document.getElementById('addbox');b.hidden=!b.hidden;if(!b.hidden){b.scrollIntoView({behavior:'smooth'});}">+ Add product</button>
{% if suppliers_cat %}<button class="sm green" type="button" onclick="location='{{ url_for('catalog_admin.home') }}'">Supplier catalog</button>{% endif %}</div></div>

<div class="sumline"><span>{{ products|length }} products</span>
{% if ns.out %}<span class="b">{{ ns.out }} out of stock</span>{% endif %}
{% if ns.nc %}<span class="w">{{ ns.nc }} without cost</span>{% endif %}</div>

{% if ns.nc %}<div class="note"><b>{{ ns.nc }} product{{ '' if ns.nc == 1 else 's' }} without a cost price.</b> Their sales are counted as 100% profit on the dashboard. Open the product marked <b>Set cost</b> and enter what you paid.</div>{% endif %}

<div class="card" id="addbox" {% if products %}hidden{% endif %}>
<h3>Add new product</h3>
<form method="post" action="{{ url_for('create_product') }}" enctype="multipart/form-data" data-pf oninput="calc(this)">
<label>Product name</label>
<input name="name" placeholder="e.g. Netflix 1 month" required>
<div class="two">
<div><label>Cost - what you paid (USDT)</label><input name="cost" type="number" step="0.01" min="0" inputmode="decimal" placeholder="0.90" required></div>
<div><label>Selling price (USDT)</label><input name="price" type="number" step="0.01" min="0" inputmode="decimal" placeholder="1.10" required></div>
</div>
<div class="chips"><small>Profit:</small>{% for x in ['0.10','0.20','0.50','1.00'] %}<button type="button" class="chip" data-add="{{ x }}" onclick="chip(this)">+{{ x }}</button>{% endfor %}</div>
<div class="profit">Profit per item: enter cost and price</div>
<label>Type</label>
<div class="seg2">
<label><input type="radio" name="kind" value="auto" checked onchange="document.getElementById('newstock').hidden=false"> Auto delivery</label>
<label><input type="radio" name="kind" value="manual" onchange="document.getElementById('newstock').hidden=true"> Made to order</label>
</div>
<div id="newstock"><label>Stock - one item per line (login / key / link) <span class="hint">optional now, you can add later</span></label>
<textarea name="links" rows="5" placeholder="email:password&#10;email:password"></textarea>
<label>Or upload a .txt file <span class="hint">one item per line</span></label>
<input type="file" name="stockfile" accept=".txt,text/plain" multiple></div>
<label>Category <span class="hint">tap one, or + New. Same category = one button group in the bot</span></label>
{{ catpick('', cats) }}
<button type="submit">Add product</button>
</form></div>

{% if products %}<details class="card" style="margin-bottom:14px"><summary style="cursor:pointer;font-weight:800">How customers see your products in the bot</summary>
<style>.pv{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px;margin-top:12px;max-width:520px}
.pv span{background:var(--grey);color:var(--greyink);border-radius:9px;padding:9px 8px;font-size:13px;font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.pv span.x{background:var(--errbg);color:var(--fail)}</style>
<div class="pv">{% for p in products|sort(attribute='name', case_sensitive=false) %}<span class="{{ 'x' if p['kind'] != 'manual' and p['stock'] <= 0 }}" title="{{ p['name'] }}">{{ p['name'] }}</span>{% endfor %}</div>
<p class="muted" style="margin:10px 0 0">A to Z, 3 per row. Red = out of stock. Names that are too long get cut in the bot, so keep them short.</p></details>{% endif %}

{% if products|length > 6 %}<div class="pbar"><input type="search" placeholder="Search products..." oninput="filt(this.value)"></div>{% endif %}

{% for p in products %}
{% set u = p.cost if p.cost is not none else p.api_cost %}
{% set its = items.get(p.id, []) %}
<details class="prod" id="p{{ p.id }}" data-name="{{ (p.name ~ ' ' ~ (p.category or ''))|lower }}" {% if open_id == p.id %}open{% endif %}>
<summary>
<div class="pn"><b>{{ p.name }}</b><small>{{ p.category or 'No category' }} · {{ 'Made to order' if p.kind == 'manual' else 'Auto delivery' }}</small></div>
<div class="pm">
{% if p.kind != 'manual' %}<span class="pill {{ 'out' if p.stock == 0 else ('low' if p.stock <= 3 else 'ok') }}">{{ 'Out of stock' if p.stock == 0 else (p.stock ~ ' in stock') }}</span>{% endif %}
<span class="pr">${{ '%.2f'|format(p.price) }}</span>
{% if u is number %}<span class="pf {{ 'good' if p.price - u > 0 else 'bad' }}">{{ '+' if p.price - u >= 0 else '-' }}${{ '%.2f'|format((p.price - u)|abs) }}</span>{% else %}<span class="pf warn">Set cost</span>{% endif %}
</div>
</summary>
<div class="pbody">

<div class="sec">
<h4>Price and cost</h4>
<form method="post" action="{{ url_for('quick_product', pid=p.id) }}" data-pf oninput="calc(this)">
<div class="two">
<div><label>Cost - what you paid (USDT)</label><input name="cost" type="number" step="0.01" min="0" inputmode="decimal" value="{{ p.cost if p.cost is not none else '' }}" placeholder="{{ ('%.2f' % p.api_cost) if p.api_key else '0.90' }}" {{ '' if p.api_key else 'required' }}></div>
<div><label>Selling price (USDT)</label><input name="price" type="number" step="0.01" min="0" inputmode="decimal" value="{{ p.price }}" required></div>
</div>
<div class="chips"><small>Profit:</small>{% for x in ['0.10','0.20','0.50','1.00'] %}<button type="button" class="chip" data-add="{{ x }}" onclick="chip(this)">+{{ x }}</button>{% endfor %}</div>
<div class="profit">Profit per item</div>
<button type="submit">Save price</button>
</form>
</div>

{% if p.kind != 'manual' %}
<div class="sec">
<h4>Add stock</h4>
<form method="post" action="{{ url_for('stock_add', pid=p.id) }}" enctype="multipart/form-data">
<textarea name="links" rows="4" placeholder="One item per line (login / key / link)"></textarea>
<label>Or upload a .txt file <span class="hint">one item per line</span></label>
<input type="file" name="stockfile" accept=".txt,text/plain" multiple>
<button type="submit">Add stock</button>
</form>
{% if its %}
<details class="sub"><summary>View or remove stock ({{ p.stock if not p.api_key else (p.stock - p.api_stock) }} own items)</summary><div>
{% for it in its %}<div class="srow" style="display:block;margin:10px 0;padding:10px;border:1px solid var(--line);border-radius:10px">
<form method="post" action="{{ url_for('stock_edit', pid=p.id, sid=it.id) }}">
<textarea name="link" rows="2" required style="width:100%;box-sizing:border-box">{{ it.link }}</textarea>
<div style="display:flex;gap:8px;margin-top:6px"><button class="sm" type="submit">Save item</button>
</form><form method="post" action="{{ url_for('stock_delete', pid=p.id, sid=it.id) }}" onsubmit="return confirm('Remove this unsold item?')"><button class="red sm" type="submit">Remove</button></form></div></div>{% endfor %}
<form method="post" action="{{ url_for('stock_clear', pid=p.id) }}" onsubmit="return confirm('Remove ALL unsold stock of this product? Sold items stay in order history.')" style="margin-top:12px">
<button class="red" type="submit">Remove all unsold stock</button></form>
</div></details>
{% endif %}
</div>
{% endif %}

<details class="sub"><summary>More settings (name, category, description, delivery...)</summary><div>
<form method="post" action="{{ url_for('edit_product', pid=p.id) }}">
<input type="hidden" name="price" value="{{ p.price }}"><input type="hidden" name="cost" value="{{ p.cost if p.cost is not none else '' }}">
<label>Name</label><input name="name" value="{{ p.name }}" required>
<label>Old price <span class="hint">optional, shows a % discount in the bot</span></label>
<input name="old_price" type="number" step="0.01" min="0" value="{{ p.old_price or '' }}">
<label>Category <span class="hint">same category = grouped under one button, none = listed directly</span></label>
{{ catpick(p.category or '', cats) }}
<label>Type</label>
<select name="kind">
<option value="auto" {{ 'selected' if p.kind != 'manual' }}>Automatic delivery (from stock)</option>
<option value="manual" {{ 'selected' if p.kind == 'manual' }}>Made to order (customer sends an email, you deliver by hand)</option>
</select>
<label>Delivery time <span class="hint">empty = Instant</span></label>
<input name="delivery" value="{{ p.delivery or '' }}">
<label>Warranty <span class="hint">made-to-order only, e.g. 30 days. Automatic products: write it in the description</span></label>
<input name="warranty" value="{{ p.warranty or '' }}">
<label>Question asked before buying <span class="hint">made-to-order only</span></label>
<input name="prompt" value="{{ p.prompt or '' }}" placeholder="Send an email that you haven't linked to Spotify before.">
<label>Description <span class="hint">one point per line, write the warranty here</span></label>
<textarea name="description" rows="4">{{ p.description or '' }}</textarea>
<button type="submit">Save changes</button>
</form>
{% set src = sources.get(p.id) %}
<div style="margin-top:14px">
<label>Suppliers (API) {% if p.api_key %}<span class="muted">· active cost ${{ '%.2f' % p.api_cost }} · profit ${{ '%.2f' % (p.price - p.api_cost) }}/item</span>{% endif %}</label>
{% if src %}
<div class="scroll"><table>
<tr><th>Supplier</th><th>Product key</th><th>Cost</th><th>Stock</th><th>Profit</th><th></th></tr>
{% for o in src.offers %}<tr>
<td>{{ o.sname }}{% if src.mode == 'manual' and src.chosen == o.supplier_id %} <span class="muted">(first choice)</span>{% endif %}</td>
<td><code>{{ o.provider_key }}</code></td><td>${{ '%.2f' % o.cost }}</td><td>{{ o.stock }}</td>
<td class="{{ 'paid' if p.price > o.cost else 'failed' }}">${{ '%.2f' % (p.price - o.cost) }}</td>
<td><form method="post" action="{{ url_for('source_edit', pid=p.id) }}"><input type="hidden" name="action" value="remove"><input type="hidden" name="source_id" value="{{ o.id }}"><button class="red sm" type="submit">Remove</button></form></td>
</tr>{% endfor %}
</table></div>
<form method="post" action="{{ url_for('source_edit', pid=p.id) }}" style="margin-top:10px">
<input type="hidden" name="action" value="mode">
<label>Which supplier to buy from</label>
<select name="mode">
<option value="manual" {{ 'selected' if src.mode == 'manual' }}>I choose the supplier</option>
<option value="cheapest" {{ 'selected' if src.mode == 'cheapest' }}>Automatically the cheapest one that has stock</option>
</select>
<label>My choice <span class="hint">used first when "I choose"</span></label>
<select name="chosen">{% for o in src.offers %}<option value="{{ o.supplier_id }}" {{ 'selected' if src.chosen == o.supplier_id }}>{{ o.sname }} · ${{ '%.2f' % o.cost }} · stock {{ o.stock }}</option>{% endfor %}</select>
<label style="display:flex;gap:8px;align-items:center"><input type="checkbox" name="fallback" value="1" style="width:auto" {{ 'checked' if src.fallback }}> If it fails or is out of stock, try the other suppliers</label>
<button type="submit">Save</button></form>
{% endif %}
{% if suppliers_cat %}
<form method="post" action="{{ url_for('source_edit', pid=p.id) }}" style="margin-top:10px" onsubmit="return chkOffer(this)">
<input type="hidden" name="action" value="add">
<label>Add a supplier product <span class="hint">type a few letters to search</span></label>
<input list="offers" placeholder="Search supplier products..." autocomplete="off" oninput="pickOffer(this)">
<input type="hidden" name="offer" value="">
<button type="submit">Add</button></form>
{% else %}<p class="muted" style="margin-top:8px">No supplier connected yet. <a href="{{ url_for('suppliers_admin.suppliers') }}">Add a supplier</a>.</p>{% endif %}
</div>
</div></details>

<form method="post" action="{{ url_for('delete_product', pid=p.id) }}" onsubmit="return confirm('Delete this product? It disappears from the shop. Old orders keep their history.')" style="margin-top:14px">
<button class="red" type="submit">Delete product</button></form>
</div>
</details>
{% else %}<div class="card">No products yet. Use the form above to add your first one.</div>{% endfor %}

{% if suppliers_cat %}<datalist id="offers">{% for sp in suppliers_cat %}{% for a in sp['items'] %}<option value="{{ a.name }} · ${{ '%.2f' % a.cost }} · stock {{ a.stock }} · {{ sp.name }}" data-v="{{ sp.id }}|{{ a.key }}"></option>{% endfor %}{% endfor %}</datalist>{% endif %}
<script>
var OM=null;
function pickOffer(i){
  if(!OM){OM={};document.querySelectorAll('#offers option').forEach(function(o){OM[o.value]=o.dataset.v;});}
  i.nextElementSibling.value=OM[i.value]||'';
}
function chkOffer(f){
  if(!f.offer.value){alert('Pick a product from the suggestions list first.');return false;}
  return true;
}
function calc(f){
  var o=f.querySelector('.profit');if(!o)return;
  var c=parseFloat(f.cost.value),p=parseFloat(f.price.value);
  if(isNaN(p)){o.textContent='Profit per item: enter the price';o.className='profit';return;}
  if(isNaN(c)){o.textContent='Profit per item: enter the cost to see it';o.className='profit';return;}
  var d=p-c,m=p>0?Math.round(d/p*100):0;
  o.textContent='Profit per item: '+(d<0?'-':'')+'$'+Math.abs(d).toFixed(2)+' ('+m+'% margin)';
  o.className='profit '+(d>0?'good':(d<0?'bad':''));
}
function chip(b){
  var f=b.form,c=parseFloat(f.cost.value);
  if(isNaN(c)){f.cost.focus();return;}
  f.price.value=(c+parseFloat(b.dataset.add)).toFixed(2);calc(f);
}
function filt(q){
  q=q.toLowerCase();
  document.querySelectorAll('details.prod').forEach(function(d){d.hidden=q&&d.dataset.name.indexOf(q)<0;});
}
document.querySelectorAll('form[data-pf]').forEach(calc);
if(location.hash){var t=document.querySelector(location.hash);if(t&&t.tagName==='DETAILS'){t.open=true;t.scrollIntoView();}}
</script>
{% endblock %}""",
    "manual.html": """{% extends 'base.html' %}{% block body %}
<h2>Pending orders</h2>
<p class="muted">Made-to-order items to deliver by hand. Marking an order done (or refunding it) tells the customer in the bot - once.</p>
{% for o in rows %}
<div class="card">
<b>{{ o.product or o.product_id }}</b> <span class="muted">· ${{ '%.2f'|format(o.amount) }} · {{ o.id }} · {{ (o.created_at or '')[:16].replace('T',' ') }}</span><br>
<span class="muted">Customer: {{ ('@' ~ o.username) if o.username else o.user_id }} ({{ o.user_id }})</span>
<div class="row" style="margin-top:8px;align-items:center">
<span class="mono" id="c{{ loop.index }}" style="flex:1">{{ o.contact }}</span>
<button type="button" class="grey" style="flex:0 0 auto;min-width:80px" onclick="navigator.clipboard.writeText(document.getElementById('c{{ loop.index }}').innerText);this.innerText='Copied'">Copy</button>
</div>
<form method="post">
<input name="note" placeholder="Message to the customer (optional)">
<div class="row">
<button class="green" formaction="{{ url_for('manual_done', oid=o.id) }}">Mark done</button>
<button class="grey" formaction="{{ url_for('manual_note', oid=o.id) }}">Send note only</button>
<button class="red" formaction="{{ url_for('manual_reject', oid=o.id) }}" onclick="return confirm('Refund this order to the customer wallet?')">Refund</button>
</div></form></div>
{% else %}{% if not rrows %}<div class="card">Nothing to deliver right now.</div>{% endif %}{% endfor %}
{% if rrows %}<h3 style="margin-top:18px">Reseller API orders</h3>
<p class="muted">Orders placed by your resellers' bots. Mark done = the details go to the reseller API automatically and their bot sends them to its customer. Refund returns the money to the reseller.</p>{% endif %}
{% for o in rrows %}
<div class="card">
<b>{{ o.product or o.product_id }}</b> <span class="muted">· x{{ o.quantity }} · ${{ '%.2f'|format(o.amount) }} · {{ o.id }} · {{ (o.created_at or '')[:16].replace('T',' ') }}</span><br>
<span class="muted">Reseller: {{ o.reseller_name }} · Customer ref: {{ o.customer_ref or '-' }} · Contact: {{ o.contact or '-' }}</span>
<form method="post" style="margin-top:8px">
<textarea name="details" rows="2" placeholder="Delivery details for the customer (1 line per item, e.g. email:password / link)"></textarea>
<div class="row">
<button class="green" formaction="{{ url_for('manual_reseller_done', oid=o.id) }}" onclick="return confirm('Mark DONE and send to the reseller customer?')">Mark done</button>
<button class="red" formaction="{{ url_for('manual_reseller_reject', oid=o.id) }}" onclick="return confirm('Refund this order to the reseller?')">Refund</button>
</div></form></div>
{% endfor %}{% endblock %}""",
    "users.html": """{% extends 'base.html' %}{% block body %}
<style>
[hidden]{display:none!important}
.pbar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:14px}
.pbar input{margin:0;flex:1;min-width:160px}
.pbar select{width:auto;margin:0}
.sumline{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:14px}
.sumline span{background:var(--surface);border:1px solid var(--line);border-radius:99px;padding:5px 12px;font-size:13px;font-weight:700;color:var(--muted)}
.prod{background:var(--surface);border:1px solid var(--line);border-radius:14px;margin-bottom:10px;box-shadow:var(--shadow)}
.prod>summary{list-style:none;cursor:pointer;display:flex;justify-content:space-between;align-items:center;gap:12px;padding:14px 16px;flex-wrap:wrap}
.prod>summary::-webkit-details-marker{display:none}
.prod[open]>summary{border-bottom:1px solid var(--line)}
.pn{min-width:0;flex:1 1 200px}
.pn b{display:block;font-size:15.5px;overflow-wrap:anywhere}
.pn small{color:var(--muted);font-size:12.5px}
.pm{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.pill{border-radius:99px;padding:3px 10px;font-size:12.5px;font-weight:700;background:var(--grey);color:var(--greyink)}
.pill.ok{background:var(--accent-soft);color:var(--paid)}
.pill.zero{background:var(--grey);color:var(--muted)}
.pr{font-weight:800;font-size:13px;color:var(--muted);font-variant-numeric:tabular-nums}
.pbody{padding:6px 16px 16px}
.facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:8px;margin:10px 0 4px}
.facts div{background:var(--bg);border-radius:10px;padding:9px 12px}
.facts small{display:block;color:var(--muted);font-weight:600;font-size:12px}
.facts b{font-size:16px;font-variant-numeric:tabular-nums}
.sec{margin-top:14px;padding-top:12px;border-top:1px dashed var(--line2)}
.sec h4{margin:0 0 4px;font-size:14px;font-weight:800}
.chips{display:flex;gap:6px;flex-wrap:wrap;align-items:center;margin:6px 0 2px}
.chip{width:auto;margin:0;padding:5px 11px;font-size:13px;border-radius:99px;background:var(--grey);border-color:var(--grey);color:var(--greyink)}
.chip:hover{background:var(--line2);border-color:var(--line2)}
.btns{display:flex;gap:8px}.btns button{flex:1}
</style>
<div class="page-head"><h2>Users</h2></div>
<div class="sumline"><span>{{ tot.n }} users</span><span>Wallets hold ${{ '%.2f'|format(tot.bal or 0) }}</span><span>Total spent ${{ '%.2f'|format(tot.spent or 0) }}</span></div>
<form method="get" class="pbar">
<input name="q" value="{{ q }}" placeholder="Search @username or Telegram ID" type="search">
<select name="sort" onchange="this.form.submit()">
{% for k, lbl in [('new','Newest'),('spent','Top spenders'),('balance','Highest balance')] %}<option value="{{ k }}" {{ 'selected' if sort == k }}>{{ lbl }}</option>{% endfor %}
</select>
<button type="submit" class="sm">Search</button>
</form>
{% for u in rows %}
<details class="prod" {% if rows|length == 1 %}open{% endif %}>
<summary>
<div class="pn"><b>{{ ('@' ~ u.username) if u.username else 'No username' }}</b><small>ID {{ u.user_id }} · joined {{ (u.created_at or '')[:10] }}</small></div>
<div class="pm"><span class="pill {{ 'ok' if (u.balance or 0) > 0 else 'zero' }}">Balance ${{ '%.2f'|format(u.balance or 0) }}</span><span class="pr">Spent ${{ '%.2f'|format(u.spent or 0) }}</span></div>
</summary>
<div class="pbody">
<div class="facts">
<div><small>Balance</small><b>${{ '%.2f'|format(u.balance or 0) }}</b></div>
<div><small>Total spent</small><b>${{ '%.2f'|format(u.spent or 0) }}</b></div>
<div><small>Paid orders</small><b>{{ u.n_orders }}</b></div>
<div><small>Referral earned</small><b>${{ '%.2f'|format(u.ref_earned or 0) }}</b></div>
</div>
<div class="sec">
<h4>Add or remove wallet money</h4>
<form method="post" action="{{ url_for('topup', uid=u.user_id) }}">
<input name="amount" type="number" step="0.01" min="0.01" inputmode="decimal" placeholder="Amount (USDT)" required>
<div class="chips">{% for x in ['1','5','10','20','50'] %}<button type="button" class="chip" onclick="this.form.amount.value='{{ x }}'">${{ x }}</button>{% endfor %}</div>
<input name="note" placeholder="Note to the customer (optional)">
<div class="btns"><button type="submit" name="dir" value="add" class="green">Add money</button>
<button type="submit" name="dir" value="remove" class="red">Remove money</button></div>
</form>
</div>
<div class="sec"><button type="button" class="chip" onclick="navigator.clipboard&&navigator.clipboard.writeText('{{ u.user_id }}');this.textContent='Copied'">Copy Telegram ID</button></div>
</div>
</details>
{% else %}<div class="card">No users found.</div>{% endfor %}
{% if rows|length >= 50 %}<p class="muted">Showing the first 50. Use search to find someone specific.</p>{% endif %}
{% endblock %}""",
    "tickets.html": """{% extends 'base.html' %}{% block body %}
<style>
.pbar{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin-bottom:14px}
.pbar input{margin:0;flex:1;min-width:160px}
.tabs{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:14px}
.tabs a{padding:7px 14px;border-radius:99px;font-size:13.5px;font-weight:700;color:var(--muted);background:var(--surface);border:1px solid var(--line);text-decoration:none}
.tabs a.on{background:var(--side);border-color:var(--side);color:#fff}
.tabs a b{margin-left:5px;font-variant-numeric:tabular-nums}
.tk{display:block;background:var(--surface);border:1px solid var(--line);border-radius:14px;padding:14px 16px;margin-bottom:10px;box-shadow:var(--shadow);color:var(--ink);text-decoration:none}
.tk:hover{border-color:var(--accent);text-decoration:none}
.tk.wait{border-left:4px solid var(--pend)}
.tk .top{display:flex;justify-content:space-between;gap:10px;align-items:center;flex-wrap:wrap}
.tk .who{font-weight:800;overflow-wrap:anywhere}
.tk .who span{color:var(--muted);font-weight:600;font-size:12.5px;margin-left:6px}
.tk .prev{color:var(--muted);font-size:14px;margin-top:6px;overflow:hidden;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow-wrap:anywhere}
.tk .meta{display:flex;gap:6px;flex-wrap:wrap;margin-top:8px;align-items:center}
.pill{border-radius:99px;padding:3px 10px;font-size:12px;font-weight:700;background:var(--grey);color:var(--greyink)}
.pill.wait{background:#f0b84a33;color:var(--pend)}
.pill.ok{background:var(--accent-soft);color:var(--paid)}
.pill.done{background:var(--grey);color:var(--muted)}
</style>
<div class="page-head"><h2>Support</h2></div>
{% if cnt.open %}<form method="post" action="{{ url_for('tickets_close_all') }}" class="pbar" onsubmit="return confirm('Close ALL {{ cnt.open }} open tickets?')">
<button type="submit" class="red sm">Close all ({{ cnt.open }})</button>
<label><input type="checkbox" name="notify" value="1" checked style="width:auto;flex:none;min-width:0"> Send closed + rating message to customers</label></form>{% endif %}
<div class="tabs">
{% for k, lbl, n in [('open','Open',cnt.open),('closed','Closed',cnt.closed),('all','All',cnt.all)] %}<a href="{{ url_for('tickets', status=k) }}" class="{{ 'on' if st == k }}">{{ lbl }}<b>{{ n }}</b></a>{% endfor %}
</div>
{% if cnt.waiting %}<div class="msg"><b>{{ cnt.waiting }}</b> customer{{ ' is' if cnt.waiting == 1 else 's are' }} waiting for your reply. They are listed first.</div>{% endif %}
<form method="get" class="pbar"><input type="hidden" name="status" value="{{ st }}">
<input name="q" value="{{ q }}" type="search" placeholder="Search @username, Telegram ID or ticket number">
<button type="submit" class="sm">Search</button></form>
{% for t in rows %}
<a class="tk {{ 'wait' if t.status == 'open' and t.last_sender == 'user' }}" href="{{ url_for('ticket', tid=t.id) }}">
<div class="top"><div class="who">{{ ('@' ~ t.username) if t.username else t.user_id }}<span>#{{ t.id }} · {{ t.kind or 'Question' }}</span></div>
<span class="muted">{{ (t.last_at or t.created_at or '')[5:16].replace('T',' ') }}</span></div>
<div class="prev">{{ 'You: ' if t.last_sender == 'admin' else '' }}{{ t.last_text or ('Photo' if t.n_photos else '') }}</div>
<div class="meta">
{% if t.status == 'closed' %}<span class="pill done">Closed</span>{% elif t.last_sender == 'user' %}<span class="pill wait">Needs reply</span>{% else %}<span class="pill ok">You replied</span>{% endif %}
<span class="pill">{{ t.n_msgs }} message{{ '' if t.n_msgs == 1 else 's' }}</span>
{% if t.n_photos %}<span class="pill">{{ t.n_photos }} photo{{ '' if t.n_photos == 1 else 's' }}</span>{% endif %}
</div></a>
{% else %}<div class="card">{{ 'No tickets found.' if q else 'No tickets here. All caught up!' }}</div>{% endfor %}
{% endblock %}""",
    "ticket.html": """{% extends 'base.html' %}{% block body %}
<style>
.thead{display:flex;justify-content:space-between;gap:12px;align-items:center;flex-wrap:wrap;margin-bottom:14px}
.thead h2{margin:0}
.thead .sub{color:var(--muted);font-size:13.5px;margin-top:2px}
.pill{border-radius:99px;padding:3px 10px;font-size:12px;font-weight:700;background:var(--grey);color:var(--greyink);vertical-align:2px;margin-left:6px}
.pill.ok{background:var(--accent-soft);color:var(--paid)}
.chat{display:flex;flex-direction:column;gap:10px;margin-bottom:16px}
.bub{max-width:min(560px,88%);padding:10px 14px;border-radius:16px;overflow-wrap:anywhere;white-space:pre-wrap;line-height:1.5}
.bub small{display:block;font-size:11.5px;font-weight:600;opacity:.7;margin-bottom:3px;white-space:normal}
.bub.u{align-self:flex-start;background:var(--surface);border:1px solid var(--line);border-bottom-left-radius:4px}
.bub.a{align-self:flex-end;background:var(--accent);color:#fff;border-bottom-right-radius:4px}
.bub img{max-width:100%;max-height:360px;border-radius:10px;margin-top:8px;display:block}
.qr{display:flex;gap:6px;flex-wrap:wrap;margin:2px 0 8px}
.chip{width:auto;margin:0;padding:6px 12px;font-size:13px;border-radius:99px;background:var(--grey);border-color:var(--grey);color:var(--greyink);text-align:left}
.chip:hover{background:var(--line2);border-color:var(--line2)}
.btns{display:flex;gap:8px;flex-wrap:wrap}.btns button{flex:1;min-width:130px;margin:0}
</style>
<p style="margin:0 0 10px"><a href="{{ url_for('tickets') }}">&larr; All tickets</a></p>
<div class="thead"><div>
<h2>{{ ('@' ~ t.username) if t.username else t.user_id }} <span class="pill {{ 'ok' if t.status == 'open' else '' }}">{{ 'Open' if t.status == 'open' else 'Closed' }}</span></h2>
<div class="sub">Ticket #{{ t.id }} · {{ t.kind or 'Question' }} · ID {{ t.user_id }} · <a href="{{ url_for('users', q=t.user_id) }}">Open customer</a></div></div>
<form method="post" action="{{ url_for('ticket_status', tid=t.id) }}" style="margin:0">
<input type="hidden" name="status" value="{{ 'closed' if t.status == 'open' else 'open' }}">
<button class="grey sm" type="submit">{{ 'Close ticket' if t.status == 'open' else 'Reopen ticket' }}</button></form></div>
<div class="chat">
{% for m in msgs %}<div class="bub {{ 'a' if m.sender == 'admin' else 'u' }}"><small>{{ 'You' if m.sender == 'admin' else 'Customer' }} · {{ (m.created_at or '')[5:16].replace('T',' ') }}</small>{{ m.text or '' }}{% if m.photo_id %}<a href="{{ url_for('ticket_photo', mid=m.id) }}" target="_blank"><img src="{{ url_for('ticket_photo', mid=m.id) }}" alt="photo" loading="lazy"></a>{% endif %}</div>{% endfor %}
</div>
<div class="card" id="reply">
<form method="post" action="{{ url_for('ticket_reply', tid=t.id) }}">
{% if quick %}<div class="qr">{% for r in quick %}<button type="button" class="chip" data-r="{{ r }}" onclick="var a=document.getElementById('rt');a.value=this.dataset.r;a.focus();">{{ r[:38] }}{{ '…' if r|length > 38 }}</button>{% endfor %}</div>{% endif %}
<textarea id="rt" name="text" rows="4" placeholder="Your reply (the customer gets it in the bot)" required></textarea>
<div class="btns"><button type="submit">Send reply</button>
{% if t.status == 'open' %}<button type="submit" name="close" value="1" class="green">Send and close</button>{% endif %}</div>
</form></div>
<script>var c=document.querySelector('.chat');if(c&&c.lastElementChild){c.lastElementChild.scrollIntoView({block:'nearest'});}</script>
{% endblock %}""",
    "settings.html": """{% extends 'base.html' %}{% block body %}
<style>
.sg{margin-bottom:16px}
.sg h3{margin:0 0 2px}
.sg>p{margin:0 0 6px}
.def{color:var(--muted);font-size:12.5px;font-weight:500}
.sw{display:flex;align-items:center;gap:12px;padding:12px 14px;border:1px solid var(--line2);border-radius:10px;cursor:pointer;margin-top:8px;color:var(--ink);font-size:14.5px;font-weight:600}
.sw input{width:20px;height:20px;margin:0;accent-color:var(--accent);flex:none}
.themes{display:flex;gap:8px;margin-top:8px}
.themes button{flex:1;background:var(--grey);border-color:var(--grey);color:var(--greyink);margin:0}
.themes button.on{background:var(--accent);border-color:var(--accent);color:#fff}
.savebar{position:sticky;bottom:0;background:var(--bg);padding:12px 0;display:flex;gap:8px;border-top:1px solid var(--line)}
.savebar button{margin:0}
</style>
<h2>Settings</h2>
<div class="card sg"><h3>Appearance</h3><p class="muted">Only for this admin site, on this device.</p>
<div class="themes"><button type="button" data-t="auto" onclick="setTheme('auto')">Auto</button><button type="button" data-t="light" onclick="setTheme('light')">Light</button><button type="button" data-t="dark" onclick="setTheme('dark')">Dark</button></div></div>

<div class="card sg"><h3>Shop status</h3>
<p class="muted">{% if s.shop_open %}The shop is <b>OPEN</b>.{% else %}The shop is <b>CLOSED</b>. Customers only see your closed message.{% endif %} You and your bot admins can still use the bot while it is closed. Money already being paid is still received.</p>
<form method="post" action="{{ url_for('shop_toggle') }}" style="margin:0"><input type="hidden" name="state" value="{{ 'close' if s.shop_open else 'open' }}">
<button type="submit" class="{{ 'red' if s.shop_open else 'green' }}">{{ 'Close the shop' if s.shop_open else 'Open the shop' }}</button></form></div>

<form method="post" action="{{ url_for('save_settings') }}">
<div class="card sg"><h3>Messages</h3>
<p class="muted">Plain text. Use {shop} for your shop name. Leave empty to use the built-in message.</p>
<label>Welcome message <span class="def">shown after /start, under the bottom menu</span></label>
<textarea name="welcome_text" rows="5" maxlength="1500" placeholder="Welcome to {shop}! Premium subscriptions at the best price.">{{ s.welcome_text }}</textarea>
<label>Warranty text <span class="def">shown when a customer taps Warranty in the bot</span></label>
<textarea name="warranty_text" rows="4" maxlength="1500" placeholder="Replacement within 7 days if the account stops working. Send your order number to Support.">{{ s.warranty_text }}</textarea>
<label>Shop closed message <span class="def">shown to customers while the shop is closed</span></label>
<textarea name="closed_message" rows="3" maxlength="600" placeholder="We are closed for maintenance. Back in 1 hour.">{{ s.closed_message }}</textarea></div>

<div class="card sg"><h3>Wallet top-ups</h3>
<p class="muted">Limits and time windows for customers adding funds. Changes apply to the next top-up, no restart needed.</p>
<div class="two">
<div><label>Smallest top-up (USDT) <span class="def">default {{ '%g' % d.min_deposit }}</span></label><input name="min_deposit" type="number" step="0.01" min="0.01" value="{{ '%g' % s.min_deposit }}" required></div>
<div><label>Largest top-up (USDT) <span class="def">default {{ '%g' % d.max_deposit }}</span></label><input name="max_deposit" type="number" step="0.01" min="0.01" value="{{ '%g' % s.max_deposit }}" required></div>
</div>
<div class="two">
<div><label>Crypto / Binance payment window (minutes) <span class="def">default {{ d.deposit_timeout_minutes }}</span></label><input name="deposit_timeout_minutes" type="number" step="1" min="1" max="1440" value="{{ s.deposit_timeout_minutes }}" required></div>
<div><label>UPI payment window (minutes) <span class="def">default {{ d.upi_timeout_minutes }}</span></label><input name="upi_timeout_minutes" type="number" step="1" min="1" max="1440" value="{{ s.upi_timeout_minutes }}" required></div>
</div></div>

<div class="card sg"><h3>Referral commission</h3>
<p class="muted">Percent of everything a referred customer buys that the person who invited them earns (added to their wallet). Applies to purchases from now on.</p>
<label>Commission (%) <span class="def">default {{ '%g' % d.referral_percent }}</span></label>
<input name="referral_percent" type="number" step="0.1" min="0" max="100" value="{{ '%g' % s.referral_percent }}" required></div>

<div class="card sg"><h3>Alerts</h3>
<label class="sw"><input type="checkbox" name="manual_alerts" value="1" {{ 'checked' if s.manual_alerts }}> Message me in Telegram about new made-to-order orders</label></div>

<div class="card sg"><h3>Quick replies for support</h3>
<p class="muted">One reply per line. They show as buttons on every ticket, tap one and edit it before sending.</p>
<textarea name="quick_replies" rows="5">{{ s.quick_replies }}</textarea></div>

<div class="savebar"><button type="submit">Save settings</button></div>
</form>
<form method="post" action="{{ url_for('reset_settings') }}" onsubmit="return confirm('Put every setting back to its default value?')">
<button type="submit" class="grey">Reset all to defaults</button></form>
<script>
function setTheme(t){
  try{if(t==='auto'){localStorage.removeItem('theme');}else{localStorage.setItem('theme',t);}}catch(e){}
  if(t==='auto'){document.documentElement.removeAttribute('data-theme');}else{document.documentElement.setAttribute('data-theme',t);}
  mark();
}
function mark(){
  var t='auto';try{t=localStorage.getItem('theme')||'auto';}catch(e){}
  document.querySelectorAll('.themes button').forEach(function(b){b.classList.toggle('on',b.dataset.t===t);});
}
mark();
</script>
{% endblock %}""",
    "emojis.html": """{% extends 'base.html' %}{% block body %}
<h2>Premium emojis</h2>
<div class="card"><h3>How it works</h3>
<p class="muted">When a product or category <b>name contains the keyword</b>, the bot shows that premium emoji in front of it (buttons, product cards, promo posts). Your rules are checked first, then the built-in ones. Changes are live in the bot immediately, no restart.</p>
<p class="muted"><b>Get an emoji ID:</b> in Telegram send the premium emoji to <b>@RawDataBot</b> (or @getidsbot). Copy the number called <code>custom_emoji_id</code>.</p>
<p class="muted">Buttons only show premium icons when the bot owner has Telegram Premium. If Telegram refuses an emoji, the bot falls back to a normal button.</p></div>

<div class="card"><h3>Add / update a rule</h3>
<form method="post" action="{{ url_for('emoji_add') }}">
<div class="two">
<div><label>Keyword <span class="muted">(part of the product / category name)</span></label><input name="keyword" maxlength="40" placeholder="disney" required></div>
<div><label>Emoji ID</label><input name="emoji_id" inputmode="numeric" pattern="[0-9]{5,30}" maxlength="30" placeholder="5069081919279334693" required></div>
</div>
<button type="submit">Save rule</button></form></div>

<div class="card"><h3>Your rules ({{ rules|length }})</h3>
{% if rules %}<div class="scroll"><table><tr><th>Keyword</th><th>Emoji ID</th><th></th></tr>
{% for r in rules %}<tr><td><b>{{ r.k }}</b></td><td><code>{{ r.id }}</code></td>
<td><form method="post" action="{{ url_for('emoji_delete') }}" style="margin:0" onsubmit="return confirm('Delete this rule?')"><input type="hidden" name="keyword" value="{{ r.k }}"><button type="submit" class="red sm">Delete</button></form></td></tr>{% endfor %}
</table></div>{% else %}<p class="muted">No rules yet. Add one above.</p>{% endif %}</div>

<div class="card"><h3>Built-in emojis</h3>
<p class="muted">Already configured in the bot. To override one, add a rule with the same keyword.</p>
<div class="scroll"><table><tr><th>Keywords</th><th>Emoji ID</th></tr>
{% for terms, eid in builtin %}<tr><td>{{ terms }}</td><td>{% if eid %}<code>{{ eid }}</code>{% else %}<span class="muted">not set</span>{% endif %}</td></tr>{% endfor %}
</table></div></div>
{% endblock %}""",
    "upi.html": """{% extends 'base.html' %}{% block body %}
<h2>UPI setup</h2>
<div class="card"><h3>Rate (INR per 1 USDT)</h3>
<p class="muted">Shown next to every USDT price in the bot. Applies to new requests; open ones keep the rate they were created with.</p>
<form method="post" action="{{ url_for('upi_rate') }}"><div class="inline">
<input name="rate" type="number" step="0.01" min="1" value="{{ rate }}" required>
<button type="submit">Save</button></div></form></div>
<div class="card"><h3>Add a UPI account</h3>
<p class="muted">The bot uses your active accounts one after another (rotation). The QR image is optional (PNG or JPG, up to 2 MB).</p>
<form method="post" action="{{ url_for('upi_add') }}" enctype="multipart/form-data">
<label>Name / label (only you see it)</label><input name="label" placeholder="e.g. PhonePe - Rahul">
<label>UPI ID</label><input name="upi_id" placeholder="name@bank" required>
<label>QR image</label><input name="qr" type="file" accept="image/png,image/jpeg">
<button type="submit">Add UPI</button></form></div>
{% for a in rows %}
<div class="card">
<b>{{ a.label or 'UPI' }}</b> <span class="{{ 'paid' if a.active else 'failed' }}">· {{ 'ON' if a.active else 'OFF' }}</span><br>
<span class="mono">{{ a.upi_id }}</span>
{% if a.has_qr %}<div style="margin:10px 0"><img src="{{ url_for('upi_qr', aid=a.id) }}" alt="QR" style="max-width:180px;border-radius:8px;background:#fff"></div>{% endif %}
<form method="post" enctype="multipart/form-data" action="{{ url_for('upi_qr_set', aid=a.id) }}">
<input name="qr" type="file" accept="image/png,image/jpeg" required>
<div class="row"><button class="grey" type="submit">{{ 'Replace QR' if a.has_qr else 'Upload QR' }}</button>
<button class="grey" formaction="{{ url_for('upi_toggle', aid=a.id) }}" formnovalidate>{{ 'Turn OFF' if a.active else 'Turn ON' }}</button>
<button class="red" formaction="{{ url_for('upi_delete', aid=a.id) }}" formnovalidate onclick="return confirm('Delete this UPI account?')">Delete</button></div>
</form></div>
{% else %}<div class="card">No UPI account yet. Add one above - the UPI button appears in the bot as soon as one is ON.</div>{% endfor %}{% endblock %}""",
    "upipay.html": """{% extends 'base.html' %}{% block body %}
<h2>UPI payments</h2>
<div class="card"><form method="get"><div class="inline">
<input name="q" value="{{ q }}" placeholder="Find by UTR, request ID, user ID or @username">
<button type="submit">Find</button></div></form>
<p class="muted">The bot only alerts you about new payments. Check the UTR in your bank app, then approve or reject here.</p>
<p class="muted" style="margin-bottom:0">{% if q %}Search results (all statuses). <a href="{{ url_for('upipay') }}">Back to waiting</a>{% elif view == 'all' %}Latest 100. <a href="{{ url_for('upipay') }}">Only waiting</a>{% else %}Waiting for you to verify. <a href="{{ url_for('upipay', view='all') }}">Show all</a>{% endif %}</p></div>
{% for d in rows %}
<div class="card">
<b>₹{{ '%.2f'|format(d.inr_amount or 0) }}</b> → <b>${{ '%.2f'|format(d.amount) }}</b>
<span class="{{ 'paid' if d.status == 'paid' else ('failed' if d.status in ('rejected','failed') else 'pending') }}">· {{ {'upi_review':'waiting for you','upi_open':'no UTR yet','paid':'approved','rejected':'rejected','failed':'expired/cancelled'}.get(d.status, d.status) }}</span><br>
<span class="muted">{{ d.id }} · {{ (d.created_at or '')[:16].replace('T',' ') }} UTC · rate ₹{{ d.rate }} · UPI {{ d.upi_id }}</span><br>
<span class="muted">Customer: {{ ('@' ~ d.username) if d.username else d.user_id }} ({{ d.user_id }})</span>
<div class="row" style="margin-top:8px;align-items:center"><span class="mono" style="flex:1">UTR: {{ d.utr or '-' }}</span></div>
{% if d.status != 'paid' %}
<form method="post">
<div class="row">
<button class="green" formaction="{{ url_for('upipay_approve', did=d.id) }}" onclick="return confirm('Add ${{ '%.2f'|format(d.amount) }} to the customer wallet?')">Approve & add ${{ '%.2f'|format(d.amount) }}</button>
{% if d.status in ('upi_review','upi_open') %}<button class="red" formaction="{{ url_for('upipay_reject', did=d.id) }}" onclick="return confirm('Reject this payment?')">Reject</button>{% endif %}
</div></form>{% endif %}</div>
{% else %}<div class="card">Nothing here.</div>{% endfor %}{% endblock %}""",
}
TEMPLATES.update(sellers_web.TEMPLATES)
import profit_templates
TEMPLATES.update(profit_templates.TEMPLATES)   # new Profit centre + Replace product pages
app.jinja_loader = DictLoader(TEMPLATES)


def _ctx(kw):
    """Values every page needs: the shop name and, for a logged-in person, the menu counters."""
    t = tenancy.current_or_none()
    kw.setdefault("shop", t.name if t else tenancy.PLATFORM_NAME)
    kw.setdefault("signup", tenancy.signup_mode())
    if t and session.get("ok"):
        kw.setdefault("pending_count", len(db.pending_manual()) + len(_reseller_pending() or []))
        kw.setdefault("open_tickets", len(db.all_tickets("open")))
        kw.setdefault("upi_pending", db.upi_review_count())
        kw.setdefault("shop_closed", not db.get_setting("shop_open", 1))
        kw.setdefault("is_main", t.is_main)
        kw.setdefault("market_pending", _market_pending() if t.is_main else 0)
        kw.setdefault("tstatus", t.status)
        kw.setdefault("bot_ready", t.can_run_bot or t.is_main)
        if t.is_main:
            kw.setdefault("pending_sellers", sum(1 for r in tenancy.all_rows() if r["status"] == "pending"))
    return kw


def _market_pending():
    try:
        import market
        market.ensure(db)
        c = db.conn()
        n = c.execute("SELECT COUNT(*) FROM mk_offers WHERE status='pending'").fetchone()[0]
        c.close()
        return int(n or 0)
    except Exception:
        return 0


def render_str(source, **kw):
    return render_template_string(source, **_ctx(kw))


def render(name, **kw):
    return render_template(name, **_ctx(kw))


register_telethon_admin(app, render_str, db)


# ------------------------------------------------------------------- auth
_attempts = {}


def _blocked(ip):
    now = time.time()
    _attempts[ip] = [t for t in _attempts.get(ip, []) if now - t < 300]
    return len(_attempts[ip]) >= 5


PUBLIC_ENDPOINTS = ("login", "login_verify", "static", "register_seller", "storefront", "storefront_json", "netflix_portal", "netflix_portal_auth", "netflix_portal_otp", "cdk_portal.home", "cdk_portal.redeem", "cdk_portal.otp", "reseller_panel.reseller_panel")


# Separate customer site for Netflix keys.  Point a second domain (CDK_URL) at this same Railway service:
# on that domain ONLY the /cdk pages exist - admin panel, login, API and everything else answer 404.
CDK_URL = (os.getenv("CDK_URL") or "").strip().rstrip("/")
CDK_HOST = (urlparse(CDK_URL).hostname or "").lower() if CDK_URL else ""
CDK_ENDPOINTS = ("cdk_portal.home", "cdk_portal.redeem", "cdk_portal.otp")


def _on_cdk_site():
    return bool(CDK_HOST) and (request.host or "").split(":")[0].strip().lower() == CDK_HOST


def cdk_site_only():
    if _on_cdk_site() and request.endpoint not in CDK_ENDPOINTS:
        if request.path in ("", "/"):
            return redirect("/cdk")
        return Response("Not found", 404)
    return None


# must run before every other hook (the reseller API registers its own hook earlier)
app.before_request_funcs.setdefault(None, []).insert(0, cdk_site_only)


@app.before_request
def guard():
    """Decides who is logged in and points `db` / `binance` at THEIR shop for this request."""
    if request.path.startswith("/api"):
        return None                       # API blueprint performs its own API-key authentication
    if request.endpoint in PUBLIC_ENDPOINTS:
        if (request.endpoint or "").startswith("cdk_portal."):
            # public key portal still needs a shop selected, otherwise every DB call raises NoTenant (HTTP 500)
            t = tenancy.get_tenant(tenancy.MAIN_ID)
            if t is not None:
                g._tenant_tok = tenancy.set_current(t)
        return None
    tid = session.get("tid")
    if not session.get("ok") or not tid:
        session.clear()
        return redirect(url_for("login"))
    t = tenancy.get_tenant(tid)
    if t is None or t.status == "suspended":
        session.clear()
        flash("This account is not available. Contact the platform owner.", "err")
        return redirect(url_for("login"))
    if not adminsec.same_origin_ok(request):
        session.clear()
        return Response("Blocked: request did not come from this site.", 403)
    ep = request.endpoint or ""
    if not t.is_main and ep.startswith("sellers_admin."):
        return redirect(url_for("dashboard"))
    g._tenant_tok = tenancy.set_current(t)
    return None


@app.after_request
def security_headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("Referrer-Policy", "same-origin")
    if request.headers.get("X-Forwarded-Proto", request.scheme) == "https":
        resp.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    ep = request.endpoint or ""
    if ep not in ("storefront", "storefront_json", "static"):
        resp.headers.setdefault("X-Frame-Options", "DENY")
    if ep not in PUBLIC_ENDPOINTS or ep.startswith("login"):
        resp.headers["Cache-Control"] = "no-store"
        resp.headers["X-Robots-Tag"] = "noindex, nofollow"
    return resp


@app.teardown_request
def release_shop(exc):
    tok = g.pop("_tenant_tok", None)
    if tok is not None:
        try:
            tenancy.reset_current(tok)
        except ValueError:
            pass


def _finish_login(tid, t, ip):
    session.clear()
    session["ok"] = True
    session["tid"] = tid
    session.permanent = True
    if tid == tenancy.MAIN_ID:
        adminsec.alert_login_ok(ip)
    ready = tid == tenancy.MAIN_ID or t.can_run_bot
    return redirect(url_for("dashboard") if ready else url_for("connect"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        ip = adminsec.client_ip(request)
        email = (request.form.get("email") or "").strip()
        password = request.form.get("password", "")
        if _blocked(ip):
            flash("Too many attempts. Try again in 5 minutes.", "err")
            return render("login.html")
        tid, err = None, None
        if email:                                   # a seller
            tid = tenancy.authenticate(email, password)
        elif not ADMIN_PASSWORD:                    # the platform owner
            err = "ADMIN_PASSWORD is not set on the server."
        elif hmac.compare_digest(password.encode(), ADMIN_PASSWORD.encode()):
            tid = tenancy.MAIN_ID
        if tid:
            t = tenancy.get_tenant(tid)
            if t and t.status == "suspended":
                err = "This account is suspended. Contact the platform owner."
            elif t:
                if tid == tenancy.MAIN_ID and adminsec.twofa_enabled():
                    cid, sent = adminsec.start_challenge(tid, ip)
                    if sent:
                        session.clear()
                        session["2fa_id"] = cid
                        return redirect(url_for("login_verify"))
                    err = "Could not send the Telegram code. Check BOT_TOKEN / OWNER_ID (or set ADMIN_2FA=0 to turn 2FA off)."
                else:
                    return _finish_login(tid, t, ip)
        elif err is None:
            _attempts.setdefault(ip, []).append(time.time())
            err = "Wrong e-mail or password."
            if not email:
                adminsec.alert_login_failed(ip, len(_attempts[ip]))
        flash(err or "Could not log in.", "err")
    return render("login.html")


@app.route("/login/verify", methods=["GET", "POST"])
def login_verify():
    cid = session.get("2fa_id")
    if not cid:
        return redirect(url_for("login"))
    if request.method == "POST":
        ip = adminsec.client_ip(request)
        if _blocked(ip):
            flash("Too many attempts. Try again in 5 minutes.", "err")
            return render("verify.html")
        tid, err, dead = adminsec.check_challenge(cid, request.form.get("code", ""))
        if tid:
            t = tenancy.get_tenant(tid)
            if t and t.status != "suspended":
                return _finish_login(tid, t, ip)
            err, dead = "This account is not available.", True
        _attempts.setdefault(ip, []).append(time.time())
        flash(err or "Wrong code.", "err")
        if dead:
            session.pop("2fa_id", None)
            return redirect(url_for("login"))
    return render("verify.html")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("login"))


# ---------------------------------------------------------------- Netflix customer portal
# Customer authentication is verified with Telegram's signed Login Widget payload.
# A Telegram numeric user ID supplied by a browser form is NEVER trusted by itself.
import secrets as _secrets
from datetime import datetime as _dt, timezone as _tz

_NETFLIX_PORTAL_PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="theme-color" content="#09090b"><title>Netflix Access</title>
<style>
*{box-sizing:border-box}body{margin:0;background:radial-gradient(ellipse at 50% -20%,#401018 0%,#151014 45%,#09090b 80%);color:#f7f4f4;font:15px/1.5 system-ui,-apple-system,Segoe UI,sans-serif;min-height:100vh;display:grid;place-items:center;padding:22px}
.wrap{width:min(100%,520px)}.brand{font-size:25px;font-weight:900;letter-spacing:-1px;color:#e50914;margin-bottom:26px}.card{background:#171417;border:1px solid #34272b;border-radius:22px;padding:28px;box-shadow:0 24px 80px #0008}.eyebrow{color:#ff6970;font-size:11px;font-weight:800;letter-spacing:2px;text-transform:uppercase}h1{font-size:29px;line-height:1.15;margin:9px 0 10px}p{color:#bdb4b7;margin:0 0 20px}.login{display:flex;justify-content:center;padding:15px 0}.status{padding:13px 15px;border-radius:12px;background:#251c20;color:#d7cdd0;margin:14px 0}.grant{border:1px solid #413136;border-radius:14px;padding:15px;margin:12px 0;display:flex;align-items:center;justify-content:space-between;gap:12px}.grant small{display:block;color:#a99da1}.btn{border:0;border-radius:10px;background:#e50914;color:#fff;padding:11px 15px;font-weight:800;cursor:pointer}.btn:disabled{opacity:.45}.code{font-size:27px;font-weight:900;letter-spacing:5px;color:#fff;background:#09090b;border:1px dashed #75434a;border-radius:12px;padding:15px;text-align:center;margin:12px 0}.lang{float:right;background:#282126;color:#fff;border:1px solid #4b3a40;border-radius:9px;padding:7px}.foot{font-size:12px;color:#8f8589;text-align:center;margin:17px 0}.hidden{display:none}
[dir=rtl] .brand{text-align:right}[dir=rtl] .grant{flex-direction:row-reverse}
</style></head><body><main class="wrap"><select class="lang" id="lang" aria-label="Language"><option value="en">English</option><option value="es">Español</option><option value="ar">العربية</option><option value="fa">فارسی</option></select>
<div class="brand">NETFLIX ACCESS</div><section class="card"><div class="eyebrow" data-i="eyebrow">SECURE CUSTOMER PORTAL</div><h1 data-i="title">Your Netflix access</h1><p data-i="desc">Sign in with the Telegram account used for your purchase. Your access is checked securely.</p>
{% if not user %}<div class="status" data-i="loginhint">Sign in to view the Netflix profiles assigned to your account.</div><div class="login"><script async src="https://telegram.org/js/telegram-widget.js?22" data-telegram-login="{{ bot_username }}" data-size="large" data-radius="10" data-onauth="onTelegramAuth(user)" data-request-access="write"></script></div>
{% else %}<div class="status"><span data-i="signed">Signed in as</span> <b>{{ user }}</b> · <a href="/netflix?logout=1" style="color:#ff747a" data-i="signout">Sign out</a></div>
{% if message %}<div class="status">{{ message }}</div>{% endif %}
{% for g in grants %}<div class="grant"><div><b>{{ g.email }}</b><small>{{ g.profile or 'Netflix profile' }} · {{ g.remaining }} access use(s) remaining</small></div><form method="post" action="/netflix/otp"><input type="hidden" name="grant_id" value="{{ g.id }}"><input type="hidden" name="csrf" value="{{ csrf }}"><button class="btn" type="submit" data-i="get">Get code</button></form></div>{% else %}<div class="status" data-i="nogrants">No active Netflix access was found for this Telegram account. Contact support if you recently purchased.</div>{% endfor %}
{% if result %}<div class="status" data-i="result">Your result</div>{% if result.code %}<div class="code">{{ result.code }}</div>{% endif %}{% if result.link %}<p><a href="{{ result.link }}" rel="noopener noreferrer" target="_blank" style="color:#ff747a" data-i="openlink">Open Netflix sign-in link</a></p>{% endif %}<p>{{ result.message }}</p>{% endif %}{% endif %}</section><div class="foot">Only profiles assigned to your verified Telegram account are shown.</div></main>
<script>
function onTelegramAuth(user){const f=document.createElement('form');f.method='POST';f.action='/netflix/auth';for(const [k,v] of Object.entries(user)){const i=document.createElement('input');i.type='hidden';i.name=k;i.value=v;f.appendChild(i)}document.body.appendChild(f);f.submit()}
const dict={en:{eyebrow:'SECURE CUSTOMER PORTAL',title:'Your Netflix access',desc:'Sign in with the Telegram account used for your purchase. Your access is checked securely.',loginhint:'Sign in to view the Netflix profiles assigned to your account.',signed:'Signed in as',signout:'Sign out',get:'Get code',nogrants:'No active Netflix access was found for this Telegram account. Contact support if you recently purchased.',result:'Your result',openlink:'Open Netflix sign-in link'},es:{eyebrow:'PORTAL SEGURO',title:'Tu acceso a Netflix',desc:'Inicia sesión con la cuenta de Telegram utilizada para tu compra.',loginhint:'Inicia sesión para ver los perfiles asignados.',signed:'Sesión iniciada:',signout:'Cerrar sesión',get:'Obtener código',nogrants:'No hay acceso activo para esta cuenta de Telegram. Contacta con soporte.',result:'Tu resultado',openlink:'Abrir enlace de Netflix'},ar:{eyebrow:'بوابة العملاء الآمنة',title:'دخولك إلى نتفلكس',desc:'سجّل الدخول بحساب تيليجرام المستخدم عند الشراء.',loginhint:'سجّل الدخول لعرض الملفات المخصصة لحسابك.',signed:'تم تسجيل الدخول باسم',signout:'تسجيل الخروج',get:'الحصول على الرمز',nogrants:'لا يوجد وصول نشط لهذا الحساب. تواصل مع الدعم.',result:'النتيجة',openlink:'فتح رابط تسجيل الدخول'},fa:{eyebrow:'درگاه امن مشتری',title:'دسترسی نتفلیکس شما',desc:'با حساب تلگرامی که هنگام خرید استفاده کردید وارد شوید.',loginhint:'برای دیدن پروفایل‌های اختصاص‌یافته وارد شوید.',signed:'وارد شده با',signout:'خروج',get:'دریافت کد',nogrants:'برای این حساب دسترسی فعالی پیدا نشد. با پشتیبانی تماس بگیرید.',result:'نتیجه',openlink:'باز کردن لینک ورود نتفلیکس'}};
document.getElementById('lang').addEventListener('change',e=>{const l=e.target.value;document.documentElement.lang=l;document.documentElement.dir=['ar','fa'].includes(l)?'rtl':'ltr';document.querySelectorAll('[data-i]').forEach(n=>{const v=dict[l][n.dataset.i];if(v)n.textContent=v})});
</script></body></html>"""


def _telegram_login_valid(data):
    token = os.getenv("BOT_TOKEN", "").strip()
    if not token:
        return False
    try:
        auth_date = int(data.get("auth_date", "0"))
        if abs(time.time() - auth_date) > 86400:
            return False
        check = "\n".join(f"{k}={v}" for k, v in sorted(data.items()) if k != "hash")
        secret = hashlib.sha256(token.encode()).digest()
        expected = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected, str(data.get("hash", "")))
    except Exception:
        return False


def _netflix_portal_data(uid):
    import netflix_otp
    c = netflix_otp._conn()
    try:
        rows = c.execute("""SELECT g.id,g.otp_limit,g.used,g.line,COALESCE(NULLIF(m.login_email,''),m.email) AS email
                           FROM otp_grants g JOIN otp_mails m ON m.id=g.mail_id
                           WHERE g.user_id=? AND g.used<g.otp_limit ORDER BY g.id""", (uid,)).fetchall()
        out=[]
        for r in rows:
            out.append({"id":r["id"],"email":r["email"],"profile":netflix_otp._profile_hint(r["line"]),"remaining":r["otp_limit"]-r["used"]})
        return out
    finally:
        c.close()


@app.route("/netflix", methods=["GET"])
def netflix_portal():
    # Telegram login removed: customers now use the key portal (/cdk)
    return redirect("/cdk")
    if request.args.get("logout"):
        session.pop("nf_uid", None); session.pop("nf_name", None); session.pop("nf_csrf", None); session.pop("nf_auth_at", None)
        return redirect("/netflix")
    uid=session.get("nf_uid")
    if uid and time.time() - float(session.get("nf_auth_at", 0)) > 1800:
        session.pop("nf_uid", None); session.pop("nf_name", None); session.pop("nf_csrf", None); session.pop("nf_auth_at", None); uid=None
    if uid:
        try: grants=_netflix_portal_data(int(uid))
        except Exception: grants=[]
        return render_template_string(_NETFLIX_PORTAL_PAGE, user=session.get("nf_name", str(uid)),
                                      bot_username=os.getenv("BOT_USERNAME", ""), grants=grants,
                                      csrf=session.setdefault("nf_csrf", _secrets.token_urlsafe(24)),
                                      message=session.pop("nf_message", None), result=session.pop("nf_result", None))
    botname=os.getenv("BOT_USERNAME", "").lstrip("@")
    if not botname:
        return "Netflix portal setup required: set BOT_USERNAME to your Telegram bot username.", 503
    return render_template_string(_NETFLIX_PORTAL_PAGE, user=None, bot_username=botname, grants=[], csrf="", message=None, result=None)


@app.route("/netflix/auth", methods=["POST"])
def netflix_portal_auth():
    return redirect("/cdk")
    if not _telegram_login_valid(request.form):
        return "Telegram authentication failed. Please sign in again.", 403
    session.pop("nf_uid", None)
    session["nf_uid"] = int(request.form["id"])
    session["nf_auth_at"] = time.time()
    session["nf_name"] = (request.form.get("first_name", "Customer") + " " + request.form.get("last_name", "")).strip()[:80]
    session["nf_csrf"] = _secrets.token_urlsafe(24)
    return redirect("/netflix")


@app.route("/netflix/otp", methods=["POST"])
def netflix_portal_otp():
    return redirect("/cdk")
    uid=session.get("nf_uid")
    if not uid or not hmac.compare_digest(str(session.get("nf_csrf", "")), str(request.form.get("csrf", ""))):
        return "Session expired. Sign in again.", 403
    try:
        gid=int(request.form.get("grant_id", ""))
        import asyncio
        import netflix_otp
        result=asyncio.run(netflix_otp.do_grant(int(uid), gid))
        # Parse only the code and Netflix URL from the existing authorized grant response.
        code_match=re.search(r"(?:Code:\s*)([0-9]{4,8})", result)
        link_match=re.search(r"https://www\.netflix\.com/[^\s]+", result)
        session["nf_result"]={"code":code_match.group(1) if code_match else None,
                              "link":link_match.group(0) if link_match else None,
                              "message":"Access checked for your verified account."}
    except Exception:
        session["nf_message"]="Could not retrieve the code right now. Please try again shortly."
    return redirect("/netflix")


sellers_web.register(app, render, render_str)
import storefront
storefront.register(app)
import market
market.register(app)


# ------------------------------------------------------------------ pages
ORDER_SQL = """SELECT o.*, p.name AS product, u.username AS username
FROM orders o
LEFT JOIN products p ON p.id = o.product_id
LEFT JOIN users u ON u.user_id = o.user_id
ORDER BY o.created_at DESC"""


def fetch_orders(limit, start=None, end=None):
    sql, args = ORDER_SQL, ()
    if start or end:
        import profit
        cond, args = profit.where_ts("o.created_at", start, end)
        sql = ORDER_SQL.replace("ORDER BY", "WHERE " + cond + " ORDER BY", 1)
    c = db.conn()
    rows = c.execute(sql + " LIMIT ?", args + (limit,)).fetchall()
    c.close()
    return rows


RANGES = [("today", "Today"), ("yesterday", "Yesterday"), ("day_before", "2 days ago"),
          ("7d", "7 days"), ("30d", "30 days"), ("all", "All time")]

# paid sales from the bot and from the reseller API, with the cost per item
# (product cost price, else the provider cost for API-linked products)
_SALES = """WITH s AS (
SELECT product_id, quantity q, amount a, COALESCE(paid_at, created_at) ts, 'bot' src, unit_cost uc FROM orders WHERE status='paid'{TEST_EXCL}
UNION ALL
SELECT product_id, quantity, amount, created_at, 'api', unit_cost FROM api_reseller_orders WHERE status='paid'
), x AS (
SELECT s.*, p.name pname, s.uc ucost FROM s
LEFT JOIN products p ON p.id = s.product_id
) """
import testmode as _testmode


def _sales_sql(c):
    """_SALES for this connection: orders of the test user IDs (web admin / TEST_USER_IDS) stay out of profit."""
    return _SALES.replace("{TEST_EXCL}", _testmode.not_in("user_id", c))


def _since(rng):
    now = datetime.now(timezone.utc)
    if rng == "today":
        return now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
    if rng == "7d":
        return (now - timedelta(days=7)).isoformat()
    if rng == "30d":
        return (now - timedelta(days=30)).isoformat()
    return None


def dashboard_data(rng, dfrom=None, dto=None):
    import profit
    start, end, period, rng = profit.window(rng, dfrom, dto)
    since = bool(start or end)
    cc, a = profit.where_ts("ts", start, end)
    w = (" WHERE " + cc) if cc else ""
    now = datetime.now(timezone.utc)
    c = db.conn()
    try:
        d = {}
        src = {r["src"]: dict(r) for r in c.execute(
            _sales_sql(c) + "SELECT src, COUNT(*) n, COALESCE(SUM(q),0) units, COALESCE(SUM(a),0) rev, "
            "COALESCE(SUM(q*COALESCE(ucost,0)),0) cost, "
            "COALESCE(SUM(CASE WHEN ucost IS NULL THEN 1 ELSE 0 END),0) nocost FROM x" + w + " GROUP BY src", a)}
        for k in ("bot", "api"):
            r = src.get(k) or dict(n=0, units=0, rev=0.0, cost=0.0, nocost=0)
            r["profit"] = r["rev"] - r["cost"]
            d[k] = r
        d["n"] = d["bot"]["n"] + d["api"]["n"]
        d["units"] = d["bot"]["units"] + d["api"]["units"]
        d["rev"] = d["bot"]["rev"] + d["api"]["rev"]
        d["cost"] = d["bot"]["cost"] + d["api"]["cost"]
        d["nocost"] = d["bot"]["nocost"] + d["api"]["nocost"]
        d["profit"] = d["rev"] - d["cost"]
        try:                       # DM sales, replacements and manual profit +/- count too
            import profit_plus as _pp
            _sm = _pp.summary(c, start, end)
            d["extra"] = sum(v["profit"] for v in _sm.values())
            d["rev"] += _sm["dm_sale"]["rev"]
            d["cost"] += _sm["dm_sale"]["cost"] + _sm["replacement"]["cost"]
            d["profit"] += d["extra"]
        except Exception:
            d["extra"] = 0.0
        d["margin"] = (d["profit"] / d["rev"] * 100) if d["rev"] else 0.0

        d["top"] = [dict(r) for r in c.execute(
            _sales_sql(c) + "SELECT product_id, COALESCE(MAX(pname), 'Deleted product') name, COALESCE(SUM(q),0) units, "
            "SUM(a) rev, SUM(a - q*COALESCE(ucost,0)) profit FROM x" + w +
            " GROUP BY product_id ORDER BY rev DESC LIMIT 5", a)]

        # chart window: ends on the last day of the chosen period (today for the quick ranges)
        if rng in ("yesterday", "day_before", "custom"):
            last = datetime.fromisoformat(end) - timedelta(days=1)
            span = (last - datetime.fromisoformat(start)).days + 1
            ndays = max(7, min(span, 90))
        else:
            last = now
            ndays = 7 if rng in ("today", "7d") else 30
        cstart = (last - timedelta(days=ndays - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
        cend = (cstart + timedelta(days=ndays)).isoformat()
        start_c = cstart.isoformat()
        got = {r["d"]: r for r in c.execute(
            _sales_sql(c) + "SELECT substr(ts,1,10) d, SUM(a) rev, SUM(a - q*COALESCE(ucost,0)) profit FROM x "
            "WHERE ts >= ? AND ts < ? GROUP BY d", (start_c, cend))}
        try:
            import profit_plus as _pp2
            exday = _pp2.by_day(c, start_c, cend)
        except Exception:
            exday = {}
        days = []
        for i in range(ndays):
            day = cstart + timedelta(days=i)
            r = got.get(day.strftime("%Y-%m-%d"))
            days.append(dict(label=day.strftime("%d %b"), rev=(r["rev"] if r else 0.0),
                             profit=(r["profit"] if r else 0.0) + (exday.get(day.strftime("%Y-%m-%d")) or 0.0)))
        mx = max([x["rev"] for x in days] + [0.01])
        for x in days:
            x["h"] = round(x["rev"] / mx * 100, 1)
            x["ph"] = round(max(0.0, min(100.0, x["profit"] / x["rev"] * 100)), 1) if x["rev"] > 0 else 0
        d["days"] = days

        o = c.execute("SELECT COALESCE(SUM(status='pending'),0) pending, COALESCE(SUM(status='processing'),0) processing FROM orders").fetchone()
        d["pending"], d["processing"] = o["pending"], o["processing"]
        fc, fa = profit.where_ts("created_at", start, end)
        f = "SELECT COUNT(*) n FROM orders WHERE status='failed'" + (" AND " + fc if fc else "")
        d["failed"] = c.execute(f, fa).fetchone()["n"]

        u = c.execute("SELECT COUNT(*) n, COALESCE(SUM(balance),0) bal, COALESCE(SUM(ref_earned),0) ref FROM users").fetchone()
        d["users"], d["wallets"], d["ref"] = u["n"], u["bal"], u["ref"]
        nu = "SELECT COUNT(*) n FROM users" + (" WHERE " + fc if fc else "")
        d["new_users"] = c.execute(nu, fa).fetchone()["n"]

        cu = {r["d"]: r["n"] for r in c.execute(
            "SELECT substr(created_at,1,10) d, COUNT(*) n FROM users WHERE created_at >= ? AND created_at < ? GROUP BY d", (start_c, cend))}
        mxc = max(list(cu.values()) + [1])
        d["cust_days"] = [dict(label=x["label"], n=cu.get((cstart + timedelta(days=i)).strftime("%Y-%m-%d"), 0)) for i, x in enumerate(days)]
        for x in d["cust_days"]:
            x["h"] = round(x["n"] / mxc * 100, 1)
        d["cust_total"] = sum(x["n"] for x in d["cust_days"])
        cols = ["#5b6cf0", "#f0457a", "#2fc9b0", "#f7a928", "#8a63f0", "#3aa0f0"]
        pr_ = [dict(r) for r in c.execute(_sales_sql(c) + "SELECT COALESCE(MAX(pname), 'Deleted product') name, COALESCE(SUM(q),0) units FROM x" + w + " GROUP BY product_id ORDER BY units DESC LIMIT 6", a)]
        tot = sum(x["units"] for x in pr_) or 1
        acc, parts = 0.0, []
        for i, x in enumerate(pr_):
            x["color"] = cols[i]; x["pct"] = round(x["units"] / tot * 100, 1)
            parts.append("%s %s%% %s%%" % (cols[i], round(acc, 2), round(acc + x["pct"], 2))); acc += x["pct"]
        d["prod"] = pr_
        d["prod_max"] = max([x["units"] for x in pr_] + [1])
        d["prod_grad"] = ", ".join(parts) if parts else "var(--line) 0% 100%"

        dc, da = profit.where_ts("COALESCE(paid_at, created_at)", start, end)
        dep = ("SELECT COALESCE(SUM(amount),0) amt FROM deposits WHERE status='paid' AND COALESCE(method,'') != 'admin'"
               + (" AND " + dc if dc else ""))
        d["dep_amt"] = c.execute(dep, da).fetchone()["amt"]
    finally:
        c.close()
    W, H = 600, 190
    def _pts(vals, mx):
        n = max(len(vals) - 1, 1)
        return " L".join("%s,%s" % (round(i * W / n, 1), round(H - 10 - max(v, 0) / mx * (H - 30), 1)) for i, v in enumerate(vals))
    mxr = max([x["rev"] for x in d["days"]] + [0.01])
    d["rev_line"] = "M" + _pts([x["rev"] for x in d["days"]], mxr)
    d["rev_area"] = d["rev_line"] + " L%s,%s L0,%s Z" % (W, H, H)
    d["prof_line"] = "M" + _pts([x["profit"] for x in d["days"]], mxr)
    d["net"] = (d["profit"] - d["ref"]) if rng == "all" else None
    d["period"], d["rng"], d["start"], d["end"] = period, rng, start, end
    d["today"] = now.strftime("%Y-%m-%d")
    d["low"] = [dict(name=p["name"], stock=int(p["stock"] or 0)) for p in db.list_products()
                if p["kind"] != "manual" and int(p["stock"] or 0) <= 3][:8]
    return d


@app.route("/")
def dashboard():
    rng = request.args.get("range", "30d")
    if rng not in dict(RANGES):
        rng = "30d"
    dfrom = request.args.get("from", "").strip()
    dto = request.args.get("to", "").strip()
    d = dashboard_data(rng, dfrom, dto)
    rng = d["rng"]
    rows = fetch_orders(10, d["start"], d["end"])
    return render("dashboard.html", d=d, rng=rng, ranges=RANGES, rows=rows,
                  dfrom=dfrom if rng == "custom" else "", dto=dto if rng == "custom" else "")


@app.route("/orders")
def orders():
    return render("orders.html", rows=fetch_orders(200))


def _csv_safe(v):
    v = "" if v is None else str(v)
    return "'" + v if v[:1] in ("=", "+", "-", "@", "\t", "\r") else v


@app.route("/orders/export.csv")
def orders_export():
    rows = fetch_orders(100000)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["order", "user", "product", "quantity", "amount", "status", "reason", "created"])
    for o in rows:
        w.writerow([_csv_safe(x) for x in (
            o["id"], ("@" + o["username"]) if o["username"] else o["user_id"],
            o["product"] or o["product_id"], o["quantity"], "%.2f" % (o["amount"] or 0),
            o["status"], o["failure_reason"] if "failure_reason" in o.keys() else "",
            (o["created_at"] or "")[:19].replace("T", " "))])
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=orders-%s.csv" % stamp})

@app.route("/profit")
def profit_centre():
    import profit
    rng = request.args.get("range", "30d")
    if rng not in dict(RANGES):
        rng = "30d"
    pid = request.args.get("product", type=int)
    dfrom = request.args.get("from", "").strip()
    dto = request.args.get("to", "").strip()
    c = db.conn()
    try:
        profit.ensure_profit_tracking(c)
        d = profit.profit_data(c, rng, pid, dfrom=dfrom, dto=dto)
        prods = _profit_products(c)
    finally:
        c.close()
    _s, _e, period, rng = profit.window(rng, dfrom, dto)
    return render("profit.html", d=d, rng=rng, ranges=RANGES, pid=pid, prods=prods, period=period,
                  dfrom=dfrom if rng == "custom" else "", dto=dto if rng == "custom" else "")


def _profit_products(c):
    """Products for the Profit centre pickers: price, current cost and unsold stock."""
    import profit_plus as pp
    out = []
    for r in c.execute("SELECT id, name, price, "
                       "(SELECT COUNT(*) FROM stock s WHERE s.product_id=products.id AND s.sold=0) stock "
                       "FROM products ORDER BY name"):
        d = dict(r)
        d["cost_now"] = pp.current_cost(c, r["id"])
        out.append(d)
    return out


@app.route("/profit/dm", methods=["POST"])
def profit_dm():
    import profit_plus as pp
    f = request.form
    c = db.conn()
    try:
        pp.ensure(c)
        _eid, items = pp.add_dm_sale(c, f.get("product"), f.get("title"), f.get("qty") or 1, f.get("price", ""),
                                     f.get("cost", ""), f.get("day"), f.get("note"), bool(f.get("take_stock")))
        flash("DM sale saved." + ((" Send this to the customer:  " + "   |   ".join(items)) if items else ""))
    except ValueError as e:
        flash(str(e), "err")
    finally:
        c.close()
    return redirect(url_for("profit_centre"))


@app.route("/profit/adjust", methods=["POST"])
def profit_adjust():
    import profit_plus as pp
    f = request.form
    c = db.conn()
    try:
        pp.ensure(c)
        kind = "minus" if f.get("kind") == "minus" else "add"
        pp.add_adjustment(c, kind, f.get("amount"), f.get("note"), f.get("product"), f.get("day"))
        flash("Profit %s." % ("removed" if kind == "minus" else "added"))
    except ValueError as e:
        flash(str(e), "err")
    finally:
        c.close()
    return redirect(url_for("profit_centre"))


@app.route("/profit/entry/<int:eid>/delete", methods=["POST"])
def profit_entry_delete(eid):
    import profit_plus as pp
    c = db.conn()
    try:
        pp.ensure(c)
        flash("Entry removed." if pp.delete_entry(c, eid) else "That entry was not found.")
    finally:
        c.close()
    return redirect(url_for("profit_centre"))


@app.route("/replace")
def replace_page():
    import profit, profit_plus as pp
    q = request.args.get("q", "").strip()
    c = db.conn()
    try:
        pp.ensure(c)
        found = pp.find_orders(c, q) if q else []
        recent = pp.recent_replacements(c, 30)
        s, e, _lbl, _r = profit.window("30d")
        st = pp.summary(c, s, e)["replacement"]
    finally:
        c.close()
    return render("replace.html", q=q, found=found, recent=recent, st=st)


@app.route("/replace/do", methods=["POST"])
def replace_do():
    import profit_plus as pp
    f = request.form
    c = db.conn()
    try:
        pp.ensure(c)
        r = pp.replace_item(c, f.get("item_row", type=int), f.get("manual"), f.get("cost", ""), f.get("reason"),
                            bool(f.get("notify")))
        flash("Replaced. New item: %s. Loss booked: $%.2f.%s" % (
            r["new"], r["cost"], " The customer is being notified on Telegram." if f.get("notify") else ""))
    except ValueError as e:
        flash(str(e), "err")
    finally:
        c.close()
    return redirect(url_for("replace_page", q=f.get("q", "")))


@app.route("/profit/fill", methods=["POST"])
def profit_fill():
    import profit
    c = db.conn()
    try:
        n = profit.fill_missing_costs(c)
    finally:
        c.close()
    flash(f"Cost filled on {n} sale{'' if n == 1 else 's'} (using each product's current cost)." if n
          else "Nothing to fill. Set a cost price on the product first.")
    return redirect(url_for("profit_centre"))


@app.route("/profit/export.csv")
def profit_export():
    import profit
    rng = request.args.get("range", "30d")
    if rng not in dict(RANGES):
        rng = "30d"
    pid = request.args.get("product", type=int)
    c = db.conn()
    try:
        d = profit.profit_data(c, rng, pid, ledger_limit=100000,
                               dfrom=request.args.get("from", ""), dto=request.args.get("to", ""))
    finally:
        c.close()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["date", "type", "order", "product", "qty", "revenue", "cost", "profit", "note"])
    for r in d["activity"]:
        w.writerow([_csv_safe(x) for x in (
            (r["ts"] or "")[:16].replace("T", " "), r["kind"], r["ref"], r["title"])] + [
            r["qty"], "%.2f" % (r["rev"] or 0), "%.2f" % (r["cost"] or 0), "%.2f" % (r["profit"] or 0)] + [
            _csv_safe(r["note"])])
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=profit-%s.csv" % stamp})


@app.route("/products")
def products():
    cat, errs = db.catalog_options(max_age=60)
    for e in errs:
        flash(e, "err")
    prods = db.list_products()
    items = {p["id"]: db.stock_items(p["id"], 50) for p in prods if p["kind"] != "manual"}
    return render("products.html", products=prods, items=items, suppliers_cat=cat,
                  sources=db.sources_by_product(), open_id=request.args.get("open", type=int))


@app.route("/products/<int:pid>/sources", methods=["POST"])
def source_edit(pid):
    act = request.form.get("action", "")
    try:
        if act == "add":
            sid, _, key = request.form.get("offer", "").partition("|")
            db.add_source(pid, int(sid), key)
            flash("Supplier product added.")
        elif act == "remove":
            db.remove_source(pid, int(request.form.get("source_id", "0")))
            flash("Supplier product removed.")
        elif act == "mode":
            ch = request.form.get("chosen", "")
            db.set_source_mode(pid, request.form.get("mode", "manual"), int(ch) if ch.isdigit() else None,
                               bool(request.form.get("fallback")))
            flash("Supplier choice saved.")
    except Exception as e:
        flash(str(e)[:200], "err")
    return redirect(url_for("products", open=pid))


@app.route("/products/add", methods=["POST"])
def add_stock():
    name = request.form.get("name", "").strip()
    links = [x.strip() for x in request.form.get("links", "").splitlines() if x.strip()]
    try:
        price = float(request.form.get("price", ""))
    except ValueError:
        price = -1
    if not name or not links or price < 0:
        flash("Name, valid price and at least one item are required.", "err")
        return redirect(url_for("products"))
    for link in links:
        db.add_product_link(name, price, link, 0)
    flash(f"Added {len(links)} item(s) to {name}.")
    return redirect(url_for("products"))


@app.route("/products/<int:pid>/price", methods=["POST"])
def set_price(pid):
    try:
        price = float(request.form.get("price", ""))
        if price < 0:
            raise ValueError
    except ValueError:
        flash("Invalid price.", "err")
        return redirect(url_for("products"))
    db.set_product_price(pid, price)
    flash("Price updated.")
    return redirect(url_for("products"))


@app.route("/admins")
def admins():
    c = db.conn()
    rows = c.execute("SELECT * FROM admins ORDER BY added_at DESC").fetchall()
    c.close()
    return render("admins.html", rows=rows)


@app.route("/admins/add", methods=["POST"])
def add_admin():
    try:
        uid = int(request.form.get("uid", ""))
    except ValueError:
        flash("Invalid Telegram ID.", "err")
        return redirect(url_for("admins"))
    db.add_admin(uid, 0)
    flash(f"Admin {uid} added.")
    return redirect(url_for("admins"))


@app.route("/admins/<int:uid>/remove", methods=["POST"])
def remove_admin(uid):
    db.remove_admin(uid)
    flash(f"Admin {uid} removed.")
    return redirect(url_for("admins"))


@app.route("/userprices")
def userprices():
    c = db.conn()
    rows = c.execute(
        """SELECT up.username, up.product_id, up.price, p.name AS product
        FROM user_prices up LEFT JOIN products p ON p.id = up.product_id
        ORDER BY up.username"""
    ).fetchall()
    c.close()
    return render("userprices.html", rows=rows, products=db.list_products())


@app.route("/userprices/set", methods=["POST"])
def set_user_price():
    username = request.form.get("username", "").strip().lstrip("@")
    try:
        pid = int(request.form.get("pid", ""))
        price = float(request.form.get("price", ""))
        if price < 0 or not username:
            raise ValueError
    except ValueError:
        flash("Valid username, product and price required.", "err")
        return redirect(url_for("userprices"))
    db.set_user_price(username, pid, price)
    flash(f"Price set for @{username}.")
    return redirect(url_for("userprices"))


@app.route("/userprices/delete", methods=["POST"])
def delete_user_price():
    c = db.conn()
    c.execute(
        "DELETE FROM user_prices WHERE username=? AND product_id=?",
        (request.form.get("username", ""), request.form.get("pid", 0)),
    )
    c.commit()
    c.close()
    flash("User price deleted.")
    return redirect(url_for("userprices"))


# ------------------------------------------------- product editing
def _num(value, allow_empty=False):
    value = (value or "").strip()
    if not value and allow_empty:
        return None
    number = float(value)
    if number < 0:
        raise ValueError
    return number


@app.route("/products/new", methods=["POST"])
def add_product():
    name = request.form.get("name", "").strip()
    kind = request.form.get("kind", "auto")
    try:
        price = _num(request.form.get("price"))
    except ValueError:
        price = None
    if not name or price is None or kind not in ("auto", "manual"):
        flash("Name and a valid price are required.", "err")
        return redirect(url_for("products"))
    db.add_product(name, price, kind)
    flash(f"Product '{name}' added." + (" Now add stock below." if kind == "auto" else ""))
    return redirect(url_for("products"))


@app.route("/products/<int:pid>/edit", methods=["POST"])
def edit_product(pid):
    f = request.form
    try:
        fields = dict(
            name=f.get("name", "").strip(),
            price=_num(f.get("price")),
            old_price=_num(f.get("old_price"), allow_empty=True),
            cost=_num(f.get("cost"), allow_empty=True),
            category=(f.get("category", "").strip() or None),
            kind=f.get("kind", "auto"),
            delivery=(f.get("delivery", "").strip() or None),
            warranty=(f.get("warranty", "").strip() or None),
            prompt=(f.get("prompt", "").strip() or None),
            description=(f.get("description", "").strip() or None),
        )
        if not fields["name"] or fields["kind"] not in ("auto", "manual"):
            raise ValueError
    except ValueError:
        flash("Check the name, price and old price.", "err")
        return redirect(url_for("products"))
    db.update_product(pid, **fields)
    flash("Product saved.")
    return redirect(url_for("products"))


def _profit_text(price, cost):
    d = price - cost
    if d < -0.004:
        return f"LOSS of ${-d:.2f} per item (selling below cost!)"
    return f"profit ${d:.2f} per item"


def _back(pid=None):
    if pid:
        return redirect(url_for("products", open=pid) + f"#p{pid}")
    return redirect(url_for("products"))


def _lines(text):
    return [x.strip() for x in (text or "").splitlines() if x.strip()]


_ACC_HDR = re.compile(r"^\s*(?:account|acc)\s*#?\s*\d+\b(.*)$", re.I)
_SEP = re.compile(r"^[\s=\-_*#~+.]{3,}$")


def _items(text):
    """Split pasted/uploaded text into stock items.
    A line starting with 'Account 1', 'ACCOUNT 2: mail@x.com (US)' ... starts ONE new item; everything
    up to the next such line belongs to it. Blank lines and ==== / ---- separator lines are ignored.
    If the header line carries data after the number (e.g. the e-mail) it is kept as the item's first
    line; a bare 'Account 1' header is dropped. Text before the first header is ignored.
    Without any such headers: one item per line, as before."""
    raw = (text or "").splitlines()
    if not any(_ACC_HDR.match(x) for x in raw):
        return _lines(text)
    items, cur = [], None
    for x in raw:
        m = _ACC_HDR.match(x)
        if m:
            if cur:
                items.append("\n".join(cur))
            cur = []
            if re.sub(r"[\s:.\-)(]", "", m.group(1)):
                cur.append(x.strip())
        elif cur is not None and x.strip() and not _SEP.match(x):
            cur.append(x.strip())
    if cur:
        items.append("\n".join(cur))
    return items


def _file_lines(field="stockfile"):
    """Lines from uploaded .txt file(s) (one stock item per line). Returns [] if no file."""
    out = []
    for fl in request.files.getlist(field):
        if not fl or not fl.filename:
            continue
        raw = fl.read(5 * 1024 * 1024 + 1)[:5 * 1024 * 1024]
        txt = None
        for enc in ("utf-8-sig", "utf-16", "cp1252", "latin-1"):
            try:
                txt = raw.decode(enc)
                break
            except (UnicodeDecodeError, UnicodeError):
                continue
        out += _items(txt or "")
    return out


def _all_lines(text):
    """Pasted text + uploaded txt file(s) together."""
    return _items(text) + _file_lines()


@app.route("/products/create", methods=["POST"])
def create_product():
    """One step: product + cost + price + (optional) stock."""
    f = request.form
    name = f.get("name", "").strip()
    kind = f.get("kind", "auto")
    try:
        price = _num(f.get("price"))
        cost = _num(f.get("cost"))
    except ValueError:
        flash("Enter a valid cost and selling price.", "err")
        return _back()
    if not name or kind not in ("auto", "manual"):
        flash("Product name is required.", "err")
        return _back()
    existed = any(p["name"] == name for p in db.list_products())
    pid = db.add_product(name, price, kind)
    if existed:
        msg = f"'{name}' already exists, so its price and cost were not changed."
    else:
        db.update_product(pid, cost=cost, category=(f.get("category", "").strip() or None))
        msg = f"'{name}' added. Cost ${cost:.2f}, price ${price:.2f}, {_profit_text(price, cost)}."
    lines = _all_lines(f.get("links")) if kind == "auto" else []
    if lines:
        n_added = db.add_stock_lines(pid, lines)
        msg += f" {n_added} stock item(s) added."
        if getattr(db, "last_stock_skipped", 0):
            msg += f" {db.last_stock_skipped} duplicate profile(s) skipped."
    elif kind == "auto":
        msg += " No stock yet - open the product and use Add stock."
    flash(msg)
    if f.get("next") == "catalog":
        return redirect(url_for("catalog_admin.home"))
    return _back(pid)


@app.route("/products/<int:pid>/quick", methods=["POST"])
def quick_product(pid):
    f = request.form
    try:
        price = _num(f.get("price"))
        cost = _num(f.get("cost"), allow_empty=True)
    except ValueError:
        flash("Enter a valid cost and selling price.", "err")
        return _back(pid)
    db.update_product(pid, price=price, cost=cost)
    if cost is None:
        flash(f"Price saved: ${price:.2f}. No cost set, so profit is not tracked for this product.")
    else:
        flash(f"Saved. Price ${price:.2f}, cost ${cost:.2f}, {_profit_text(price, cost)}.")
    return _back(pid)


@app.route("/products/<int:pid>/stock/add", methods=["POST"])
def stock_add(pid):
    lines = _all_lines(request.form.get("links"))
    if not lines:
        flash("Paste at least one item or upload a .txt file.", "err")
    else:
        n_added = db.add_stock_lines(pid, lines)
        flash(f"{n_added} item(s) added to stock." + (f" {db.last_stock_skipped} duplicate profile(s) skipped." if getattr(db, "last_stock_skipped", 0) else ""))
    return _back(pid)


@app.route("/products/<int:pid>/stock/<int:sid>/edit", methods=["POST"])
def stock_edit(pid, sid):
    link = (request.form.get("link") or "").strip()
    if not link:
        flash("Stock item cannot be empty.", "err")
    else:
        flash("Stock item updated." if db.edit_stock_item(pid, sid, link) else "That item was already sold or removed.", "")
    return _back(pid)


@app.route("/products/<int:pid>/stock/<int:sid>/delete", methods=["POST"])
def stock_delete(pid, sid):
    flash("Stock item removed." if db.delete_stock_item(pid, sid) else "That item was already sold or removed.", "")
    return _back(pid)


@app.route("/products/<int:pid>/stock/clear", methods=["POST"])
def stock_clear(pid):
    n = db.clear_stock(pid)
    flash(f"Removed {n} unsold item(s).")
    return _back(pid)


@app.route("/products/<int:pid>/delete", methods=["POST"])
def delete_product(pid):
    result = db.delete_product(pid)
    if result == "ok":
        flash("Product deleted (hidden from the shop).")
    elif result == "waiting":
        flash("This product still has made-to-order orders waiting. Finish or refund them on the Pending orders page first.", "err")
    else:
        flash("Product not found.", "err")
    return redirect(url_for("products"))


# ------------------------------------------------- messages to customers (sent once by the bot)
def _note(note):
    return f"\n\n💬 {htmllib.escape(note)}" if note else ""


def _msg(uid, en, zh, ticket_id=None, ticket_rate=None):
    db.queue_message(uid, zh if db.get_user_language(uid) == "zh" else en, ticket_id, ticket_rate)


def _msg_rating(uid, tid):
    """Ticket closed from the site: tell the customer and ask for a 1-5 star rating."""
    _msg(uid, f"✅ <b>Ticket #{tid} closed</b>\n\nHow was our support? Tap a rating below.",
         f"✅ <b>工单 #{tid} 已关闭</b>\n\n请为本次服务评分。", ticket_rate=tid)


# ------------------------------------------------- made-to-order orders
def _reseller_pending():
    """Made-to-order orders placed through the reseller API that still have to be delivered."""
    try:
        import reseller_api
        c = reseller_api.connect()
        try:
            return c.execute("""SELECT o.*, p.name AS product, r.name AS reseller_name FROM api_reseller_orders o
                LEFT JOIN products p ON p.id=o.product_id LEFT JOIN api_resellers r ON r.id=o.reseller_id
                WHERE o.status IN ('processing','otp_requested','otp_ready') ORDER BY o.created_at""").fetchall()
        finally:
            c.close()
    except Exception:
        logging.getLogger("web").exception("could not load reseller API orders")
        return None          # None = the query FAILED (an empty list means "no orders")


@app.route("/manual")
def manual():
    rr = _reseller_pending()
    if rr is None:
        flash("Reseller API orders could not be loaded - check the server logs.", "err")
        rr = []
    return render("manual.html", rows=db.pending_manual(), rrows=rr)


@app.route("/manual/reseller/<oid>/done", methods=["POST"])
def manual_reseller_done(oid):
    import json, reseller_api
    items = [ln.strip() for ln in request.form.get("details", "").strip()[:5000].splitlines() if ln.strip()]
    if not items:
        flash("Write the delivery details first.", "err")
        return redirect(url_for("manual"))
    c = reseller_api.connect()
    try:
        c.execute("BEGIN IMMEDIATE")
        cur = c.execute("UPDATE api_reseller_orders SET items_json=?, status='completed' "
                        "WHERE id=? AND status IN ('processing','otp_requested','otp_ready')", (json.dumps(items), oid))
        c.commit()
    finally:
        c.close()
    if cur.rowcount:
        flash(f"Order {oid} done - the reseller bot will pick it up and send it to its customer.")
    else:
        flash("That order is not waiting any more.", "err")
    return redirect(url_for("manual"))


@app.route("/manual/reseller/<oid>/reject", methods=["POST"])
def manual_reseller_reject(oid):
    import reseller_api
    c = reseller_api.connect()
    try:
        c.execute("BEGIN IMMEDIATE")
        o = c.execute("SELECT * FROM api_reseller_orders WHERE id=? AND status IN ('processing','otp_requested','otp_ready')", (oid,)).fetchone()
        if not o:
            c.rollback()
            flash("That order is not waiting any more.", "err")
            return redirect(url_for("manual"))
        r = c.execute("SELECT user_id FROM api_resellers WHERE id=?", (o["reseller_id"],)).fetchone()
        if r and r["user_id"]:
            c.execute("UPDATE users SET balance=ROUND(COALESCE(balance,0)+?,2) WHERE user_id=?", (o["amount"], r["user_id"]))
        else:
            c.execute("UPDATE api_resellers SET balance=ROUND(balance+?,2) WHERE id=?", (o["amount"], o["reseller_id"]))
        c.execute("UPDATE api_reseller_orders SET status='refunded' WHERE id=?", (oid,))
        c.commit()
    finally:
        c.close()
    flash(f"Order {oid} refunded to the reseller.")
    return redirect(url_for("manual"))


@app.route("/manual/<oid>/done", methods=["POST"])
def manual_done(oid):
    note = request.form.get("note", "").strip()
    o = db.complete_manual(oid, note or None)
    if not o:
        flash("That order is not waiting any more.", "err")
        return redirect(url_for("manual"))
    p = db.get_product_any(o["product_id"])
    name = htmllib.escape(p["name"]) if p else "your product"
    _msg(o["user_id"],
         f"✅ <b>Your order is done</b>\n\n🧾 <code>{o['id']}</code>\n📦 {name}{_note(note)}",
         f"✅ <b>您的订单已完成</b>\n\n🧾 <code>{o['id']}</code>\n📦 {name}{_note(note)}")
    flash(f"Order {oid} marked done - the customer is being notified.")
    return redirect(url_for("manual"))


@app.route("/manual/<oid>/reject", methods=["POST"])
def manual_reject(oid):
    note = request.form.get("note", "").strip()
    o = db.reject_manual(oid, note or None)
    if not o:
        flash("That order is not waiting any more.", "err")
        return redirect(url_for("manual"))
    p = db.get_product_any(o["product_id"])
    name = htmllib.escape(p["name"]) if p else "your product"
    _msg(o["user_id"],
         f"↩️ <b>Order refunded</b>\n\n🧾 <code>{o['id']}</code>\n📦 {name}\n💰 ${o['amount']:.2f} was returned to your balance.{_note(note)}",
         f"↩️ <b>订单已退款</b>\n\n🧾 <code>{o['id']}</code>\n📦 {name}\n💰 ${o['amount']:.2f} 已退回您的余额。{_note(note)}")
    flash(f"Order {oid} refunded to the customer's wallet.")
    return redirect(url_for("manual"))


@app.route("/manual/<oid>/note", methods=["POST"])
def manual_note(oid):
    note = request.form.get("note", "").strip()
    o = db.get_order(oid)
    if not o or not note:
        flash("Write a note first.", "err")
        return redirect(url_for("manual"))
    _msg(o["user_id"],
         f"💬 <b>Update on your order</b> <code>{o['id']}</code>\n\n{htmllib.escape(note)}",
         f"💬 <b>订单更新</b> <code>{o['id']}</code>\n\n{htmllib.escape(note)}")
    flash("Note sent to the customer.")
    return redirect(url_for("manual"))


# ------------------------------------------------- users / wallet
@app.route("/users")
def users():
    q = request.args.get("q", "")
    sort = request.args.get("sort", "new")
    return render("users.html", rows=db.users_list(q, sort), q=q, sort=sort, tot=db.user_totals())


@app.route("/users/<int:uid>/topup", methods=["POST"])
def topup(uid):
    try:
        amount = round(float(request.form.get("amount", "")), 2)
        if request.form.get("dir") == "remove":
            amount = -abs(amount)
        elif request.form.get("dir") == "add":
            amount = abs(amount)
        if amount == 0 or abs(amount) > 100000:
            raise ValueError
    except ValueError:
        flash("Enter a non-zero amount.", "err")
        return redirect(url_for("users", q=str(uid)))
    note = request.form.get("note", "").strip()
    db.admin_topup(uid, amount)
    if amount > 0:
        _msg(uid, f"➕ <b>${amount:.2f} added to your balance.</b>{_note(note)}",
             f"➕ <b>${amount:.2f} 已充值到您的余额。</b>{_note(note)}")
    else:
        _msg(uid, f"➖ <b>${-amount:.2f} was removed from your balance.</b>{_note(note)}",
             f"➖ <b>已从您的余额扣除 ${-amount:.2f}。</b>{_note(note)}")
    flash(f"Balance changed by {amount:+.2f} for {uid}.")
    return redirect(url_for("users", q=str(uid)))


# ------------------------------------------------- support
@app.route("/tickets")
def tickets():
    st = request.args.get("status", "open")
    if st not in ("open", "closed", "all"):
        st = "open"
    q = request.args.get("q", "").strip()
    return render("tickets.html", rows=db.tickets_overview(st, q), st=st, q=q, cnt=db.ticket_counts())


@app.route("/tickets/close-all", methods=["POST"])
def tickets_close_all():
    closed = db.close_all_tickets("admin")
    if request.form.get("notify"):
        for tid, uid in closed:
            _msg_rating(uid, tid)
    flash(f"{len(closed)} ticket(s) closed.")
    return redirect(url_for("tickets"))


@app.route("/tickets/<int:tid>")
def ticket(tid):
    t = db.get_ticket(tid)
    if not t:
        return redirect(url_for("tickets"))
    c = db.conn()
    u = c.execute("SELECT username FROM users WHERE user_id=?", (t["user_id"],)).fetchone()
    c.close()
    info = dict(t)
    info["username"] = u["username"] if u else None
    return render("ticket.html", t=info, msgs=db.ticket_msgs(tid), quick=_quick_replies())


@app.route("/tickets/photo/<int:mid>")
def ticket_photo(mid):
    """Show a photo the customer attached to a ticket (fetched from Telegram with the bot token)."""
    c = db.conn()
    row = c.execute("SELECT photo_id FROM ticket_msgs WHERE id=?", (mid,)).fetchone()
    c.close()
    BOT_TOKEN = tenancy.cur().bot_token
    if not row or not row["photo_id"] or not BOT_TOKEN:
        return ("", 404)
    try:
        info = requests.get(f"https://api.telegram.org/bot{BOT_TOKEN}/getFile",
                            params={"file_id": row["photo_id"]}, timeout=10).json()
        path = info["result"]["file_path"]
        data = requests.get(f"https://api.telegram.org/file/bot{BOT_TOKEN}/{path}", timeout=20).content
    except Exception:
        return ("Could not load the photo from Telegram.", 502)
    mime = _image_mime(data) or "application/octet-stream"
    resp = app.response_class(data, mimetype=mime)
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, max-age=3600"
    return resp


@app.route("/tickets/<int:tid>/reply", methods=["POST"])
def ticket_reply(tid):
    t = db.get_ticket(tid)
    text = request.form.get("text", "").strip()
    if not t or not text:
        flash("Write a reply first.", "err")
        return redirect(url_for("ticket", tid=tid) if t else url_for("tickets"))
    db.add_ticket_msg(tid, "admin", text)
    _msg(t["user_id"],
         f"💬 <b>Support reply</b> · ticket #{tid}\n\n{htmllib.escape(text)}",
         f"💬 <b>客服回复</b> · 工单 #{tid}\n\n{htmllib.escape(text)}", ticket_id=tid)
    if request.form.get("close"):
        db.set_ticket_status(tid, "closed", "admin")
        _msg_rating(t["user_id"], tid)
        flash("Reply sent and ticket closed.")
        return redirect(url_for("tickets"))
    flash("Reply sent to the customer.")
    return redirect(url_for("ticket", tid=tid) + "#reply")


@app.route("/tickets/<int:tid>/status", methods=["POST"])
def ticket_status(tid):
    status = request.form.get("status", "closed")
    t = db.get_ticket(tid)
    db.set_ticket_status(tid, "open" if status == "open" else "closed", "admin")
    if t and status != "open" and t["status"] == "open":
        _msg_rating(t["user_id"], tid)
    return redirect(url_for("ticket", tid=tid))


# ------------------------------------------------- settings
DEFAULT_QUICK_REPLIES = """Done ✅ Please check your order and tell me if anything is wrong.
Please send a screenshot of the problem.
We are checking this now, please wait a little.
Your money was refunded to your wallet."""


def _quick_replies():
    raw = db.get_setting("quick_replies", DEFAULT_QUICK_REPLIES)
    return [x.strip() for x in str(raw).splitlines() if x.strip()][:12]


SETTING_DEFAULTS = dict(
    min_deposit=float(os.getenv("MIN_DEPOSIT", "0.1")),
    max_deposit=float(os.getenv("MAX_DEPOSIT", "100")),
    deposit_timeout_minutes=int(os.getenv("DEPOSIT_TIMEOUT_MINUTES", os.getenv("PAYMENT_TIMEOUT_MINUTES", "15"))),
    upi_timeout_minutes=int(os.getenv("UPI_TIMEOUT_MINUTES", "30")),
    manual_alerts=0 if os.getenv("MANUAL_ALERTS", "1") == "0" else 1,
)


@app.route("/settings")
def settings():
    d = dict(SETTING_DEFAULTS, referral_percent=float(os.getenv("REFERRAL_PERCENT", "3")))
    s = {k: db.get_setting(k, v) for k, v in SETTING_DEFAULTS.items()}
    s["referral_percent"] = db.referral_percent()
    s["shop_open"] = db.get_setting("shop_open", 1)
    s["welcome_text"] = db.get_setting("welcome_text", "")
    s["closed_message"] = db.get_setting("closed_message", "")
    s["warranty_text"] = db.get_setting("warranty_text", "")
    s["quick_replies"] = "\n".join(_quick_replies())
    return render("settings.html", s=s, d=d)


@app.route("/settings/shop", methods=["POST"])
def shop_toggle():
    opening = request.form.get("state") == "open"
    db.set_setting("shop_open", 1 if opening else 0)
    flash("Shop is OPEN. Customers can use the bot." if opening else
          "Shop is CLOSED. Customers see your closed message; you and your admins can still test it.")
    back = request.form.get("back", "")
    if not back.startswith("/") or back.startswith("//"):
        back = url_for("settings")
    return redirect(back)


@app.route("/settings/save", methods=["POST"])
def save_settings():
    f = request.form
    try:
        vals = dict(
            min_deposit=float(f.get("min_deposit", SETTING_DEFAULTS["min_deposit"])),
            max_deposit=float(f.get("max_deposit", SETTING_DEFAULTS["max_deposit"])),
            deposit_timeout_minutes=int(f.get("deposit_timeout_minutes", SETTING_DEFAULTS["deposit_timeout_minutes"])),
            upi_timeout_minutes=int(f.get("upi_timeout_minutes", SETTING_DEFAULTS["upi_timeout_minutes"])),
            referral_percent=float(f.get("referral_percent", db.referral_percent())),
        )
    except ValueError:
        flash("Please enter valid numbers.", "err")
        return redirect(url_for("settings"))
    if not (0 < vals["min_deposit"] <= vals["max_deposit"]):
        flash("Smallest top-up must be above 0 and not bigger than the largest top-up.", "err")
        return redirect(url_for("settings"))
    if not (1 <= vals["deposit_timeout_minutes"] <= 1440 and 1 <= vals["upi_timeout_minutes"] <= 1440):
        flash("Payment windows must be between 1 and 1440 minutes.", "err")
        return redirect(url_for("settings"))
    if not (0 <= vals["referral_percent"] <= 100):
        flash("Enter a referral percentage between 0 and 100.", "err")
        return redirect(url_for("settings"))
    for k, v in vals.items():
        db.set_setting(k, v)
    db.set_setting("manual_alerts", 1 if f.get("manual_alerts") else 0)
    if "welcome_text" in f:
        db.set_setting("welcome_text", f.get("welcome_text", "").strip()[:1500])
        db.set_setting("closed_message", f.get("closed_message", "").strip()[:600])
        db.set_setting("warranty_text", f.get("warranty_text", "").strip()[:1500])
        replies = "\n".join(x.strip() for x in f.get("quick_replies", "").splitlines() if x.strip())
        db.set_setting("quick_replies", replies[:3000] if replies else DEFAULT_QUICK_REPLIES)
    flash("Settings saved. They are live in the bot now.")
    return redirect(url_for("settings"))


@app.route("/settings/reset", methods=["POST"])
def reset_settings():
    db.del_settings(list(SETTING_DEFAULTS) + ["referral_percent", "welcome_text", "closed_message", "warranty_text", "quick_replies"])
    flash("All settings are back to their defaults.")
    return redirect(url_for("settings"))


# ------------------------------------------------- premium emojis (keyword -> custom emoji id)
EMOJI_SETTING = "custom_emojis"


def _emoji_rules():
    import json
    try:
        data = json.loads(db.get_setting(EMOJI_SETTING, "[]") or "[]")
    except Exception:
        data = []
    return [r for r in data if isinstance(r, dict) and r.get("k") and str(r.get("id", "")).isdigit()]


@app.route("/emojis")
def emojis():
    import bot as _bot
    builtin = [(", ".join(terms), _bot.CUSTOM_EMOJI_IDS.get(key, "")) for terms, key in _bot.EMOJI_ALIASES]
    return render("emojis.html", rules=_emoji_rules(), builtin=builtin)


@app.route("/emojis/add", methods=["POST"])
def emoji_add():
    import json
    k = " ".join((request.form.get("keyword") or "").lower().split())[:40]
    eid = (request.form.get("emoji_id") or "").strip()
    if len(k) < 2:
        flash("Keyword must be at least 2 characters.", "err")
        return redirect(url_for("emojis"))
    if not (eid.isdigit() and 5 <= len(eid) <= 30):
        flash("Emoji ID must be a number (copy custom_emoji_id from @RawDataBot).", "err")
        return redirect(url_for("emojis"))
    rules = [r for r in _emoji_rules() if r["k"] != k]
    if len(rules) >= 100:
        flash("Maximum 100 rules.", "err")
        return redirect(url_for("emojis"))
    rules.append({"k": k, "id": eid})
    db.set_setting(EMOJI_SETTING, json.dumps(rules))
    flash(f"Saved: \u201c{k}\u201d now uses emoji {eid}.")
    return redirect(url_for("emojis"))


@app.route("/emojis/delete", methods=["POST"])
def emoji_delete():
    import json
    k = " ".join((request.form.get("keyword") or "").lower().split())
    db.set_setting(EMOJI_SETTING, json.dumps([r for r in _emoji_rules() if r["k"] != k]))
    flash("Rule deleted.")
    return redirect(url_for("emojis"))


# ------------------------------------------------- UPI (accounts, QR, rate, payments to verify)
MAX_QR_BYTES = 2 * 1024 * 1024


def _image_mime(data: bytes):
    """Detect PNG / JPEG from the file itself (never trust the browser's content type)."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    return None


def _read_qr(field="qr"):
    """Returns (bytes, mime) of an uploaded QR, (None, None) if nothing was chosen, or raises ValueError."""
    f = request.files.get(field)
    if not f or not f.filename:
        return None, None
    data = f.read(MAX_QR_BYTES + 1)
    if len(data) > MAX_QR_BYTES:
        raise ValueError("The QR image is too big (max 2 MB).")
    mime = _image_mime(data)
    if not mime:
        raise ValueError("The QR must be a PNG or JPG image.")
    return data, mime


@app.route("/upi")
def upi():
    return render("upi.html", rows=db.upi_list(), rate=f"{db.inr_rate():g}")


@app.route("/upi/rate", methods=["POST"])
def upi_rate():
    try:
        rate = float(request.form.get("rate", "").replace(",", "."))
        if not (1 <= rate <= 100000):
            raise ValueError
    except ValueError:
        flash("Enter a rate between 1 and 100000.", "err")
        return redirect(url_for("upi"))
    db.set_inr_rate(rate)
    flash(f"Rate saved: 1 USDT = ₹{rate:g}.")
    return redirect(url_for("upi"))


@app.route("/upi/add", methods=["POST"])
def upi_add():
    upi_id = request.form.get("upi_id", "").strip()
    label = request.form.get("label", "").strip()[:60]
    if not upi_id or len(upi_id) > 100 or " " in upi_id:
        flash("Enter a valid UPI ID (like name@bank).", "err")
        return redirect(url_for("upi"))
    try:
        qr, mime = _read_qr()
    except ValueError as e:
        flash(str(e), "err")
        return redirect(url_for("upi"))
    db.upi_add(label or upi_id, upi_id, qr, mime)
    flash("UPI account added. It is ON now.")
    return redirect(url_for("upi"))


@app.route("/upi/<int:aid>/qr", methods=["GET"])
def upi_qr(aid):
    a = db.upi_get(aid)
    if not a or not a["qr"]:
        return ("", 404)
    resp = app.response_class(bytes(a["qr"]), mimetype=a["qr_mime"] or "image/png")
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Cache-Control"] = "private, max-age=300"
    return resp


@app.route("/upi/<int:aid>/qr", methods=["POST"])
def upi_qr_set(aid):
    try:
        qr, mime = _read_qr()
    except ValueError as e:
        flash(str(e), "err")
        return redirect(url_for("upi"))
    if not qr or not db.upi_get(aid):
        flash("Choose a QR image first.", "err")
        return redirect(url_for("upi"))
    db.upi_set_qr(aid, qr, mime)
    flash("QR saved.")
    return redirect(url_for("upi"))


@app.route("/upi/<int:aid>/toggle", methods=["POST"])
def upi_toggle(aid):
    db.upi_toggle(aid)
    return redirect(url_for("upi"))


@app.route("/upi/<int:aid>/delete", methods=["POST"])
def upi_delete(aid):
    db.upi_delete(aid)
    flash("UPI account deleted.")
    return redirect(url_for("upi"))


@app.route("/upipay")
def upipay():
    q = request.args.get("q", "").strip()
    view = request.args.get("view", "review")
    if q:
        rows = db.upi_payments(q)
    elif view == "all":
        rows = db.upi_payments()
    else:
        rows = db.upi_payments(status="upi_review")
    return render("upipay.html", rows=rows, q=q, view=view)


@app.route("/upipay/<did>/approve", methods=["POST"])
def upipay_approve(did):
    d = db.approve_upi(did, "web")
    if not d:
        flash("That payment was already handled.", "err")
        return redirect(url_for("upipay"))
    bal = db.get_account(d["user_id"])["balance"] or 0
    _msg(d["user_id"],
         f"🎉 <b>Deposit received</b>\n\n➕ ${d['amount']:.2f}\n👛 Balance: <b>${bal:.2f}</b>",
         f"🎉 <b>充值已到账</b>\n\n➕ ${d['amount']:.2f}\n👛 余额：<b>${bal:.2f}</b>")
    flash(f"Approved - ${d['amount']:.2f} added to {d['user_id']}'s wallet and the customer is being told.")
    return redirect(request.referrer or url_for("upipay"))


@app.route("/upipay/<did>/reject", methods=["POST"])
def upipay_reject(did):
    d = db.reject_upi(did, "web")
    if not d:
        flash("That payment was already handled.", "err")
        return redirect(url_for("upipay"))
    utr = htmllib.escape(d["utr"] or "-")
    _msg(d["user_id"],
         f"❌ <b>UPI payment not verified</b>\n\n🧾 <code>{d['id']}</code>\n🔢 UTR: <code>{utr}</code>\n\nIf you did pay, open Support and send a screenshot.",
         f"❌ <b>UPI 付款未核实</b>\n\n🧾 <code>{d['id']}</code>\n🔢 UTR: <code>{utr}</code>\n\n如果您已付款，请联系客服并发送截图。")
    flash("Payment rejected and the customer was told.")
    return redirect(request.referrer or url_for("upipay"))
