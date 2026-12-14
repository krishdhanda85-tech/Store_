# Reseller discounts + extra features (new)

Files changed: reseller_api.py, reseller_admin.py, API_DOCS.md. Deploy both .py files together; keep your database
(new tables/columns are created automatically).

Admin site -> Resellers API:

1. Special product discounts
   - Reseller (or All resellers) + product + percent off / fixed price + min quantity (bulk tiers) + note.
   - NEW: "Valid until" date - the rule stops by itself after that day.
   - NEW: "Poori category pe discount" - one percent for every active product of a category.
   - Priority: that reseller+product rule > All resellers+product rule > reseller's normal Discount %.
2. NEW - Hide products from resellers (one reseller or all). Hidden products are missing from
   /api/v1/products and cannot be ordered (404 product_not_found).
3. NEW - Each reseller card shows orders count, total spent and last order date.
4. NEW - "Download CSV" of all reseller orders (/reseller-admin/orders.csv, admin login required).

API: /api/v1/products now returns original_price, discount_percent, price_tiers.
