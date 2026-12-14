# Supplier Offers (new)

Bot me naya button **🏭 Supplier**. Supplier apna product + rate bhejta hai -> offer SIRF ADMIN ko jata hai
(public nahi dikhta). Admin khud decide karke apne shop me add karta hai.

## Files
New:     market.py, market_bot.py
Changed: bot.py, web.py   (deploy all 4 together, shop.db wahi rakho - tables auto ban jati hain)

## Supplier ka flow (bot)
Supplier -> Become a supplier -> naam -> contact (@username / t.me / WhatsApp)
Send product & rate -> name -> category -> rate -> stock -> description
My offers -> status dekho (Waiting / Accepted / Rejected), waiting offer ka rate/stock badlo ya wapas lo

## Admin ka flow
1. Naya offer aate hi admins ko Telegram message aata hai.
2. Website -> Sales -> **Supplier offers** (naye offers ka badge bhi dikhta hai):
   - Offer details + supplier ka naam/contact (Open chat button)
   - **Add to my shop**: apni selling price likho (default = supplier rate), Auto/Made-to-order chuno.
     Product aapke shop me ban jata hai, supplier rate = aapka COST (profit centre me kaam aata hai).
     Auto ho to Products me jaake stock add karo.
   - **Reject**: reason optional
3. Supplier ko bot me apne-aap message jata hai: accepted ya rejected (+ reason).
History + Suppliers table (Block / Unblock / Delete) usi page par. Setting: max waiting offers per supplier (spam rok).

## Notes
- Ye button sirf MAIN shop bot me hai (sellers ke bots me nahi).
- Purane users ko naya button apne-aap aa jata hai (MENU_VERSION 3 -> 4) ya /start bhejo.
- Koi public page nahi hai, koi naya Railway variable nahi.
