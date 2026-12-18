# Garden center pre-pricing app: project brief

## What this app does
A garden center buys plants from wholesale growers. Growers print our retail price, barcode and SKU on plant tags before shipping. This app takes each vendor's catalog spreadsheet, calculates our retail price for every item, lets us enter order quantities, matches ordered items to our inventory, and exports two files per vendor:
1. The vendor's original file with our Qty and Each Price columns added (emailed back to the vendor).
2. A point-of-sale (POS) upload file.
Pre-pricing happens once a year. Two to three staff use it. There is no login yet.

## Code rules (most important)
- Simple and easy to edit. Someone who is not a developer will ask an AI chatbot to change this code later. Do not over-engineer.
- Python 3.11+, Flask, standard-library sqlite3 (no ORM), pandas + openpyxl + xlrd for spreadsheets, rapidfuzz for fuzzy matching, Jinja2 templates, and a little plain JavaScript. No React, no npm, no build step, no CSS framework (one small style.css).
- Maximum about 12 Python files. Keep each file under about 300 lines. Plain functions, not classes, unless a class is clearly simpler.
- All tunable constants and word lists live in config.py (column-name synonyms, fuzzy threshold, price colors, default target margin, etc.).
- Every function gets a one-line docstring saying what it does. Add a comment only to explain WHY.
- No unused code, no speculative features, no abstractions with one user.
- Money uses Python Decimal, never float. Round only at the end.

## Cloud-ready from day one
- All file paths come from one DATA_DIR environment variable (default ./data). The SQLite file and uploaded files live there.
- A tiny before_request hook in app.py: if the APP_PASSWORD environment variable is set, require HTTP basic auth; if it is not set, allow everyone. No other auth code.
- Run with gunicorn in production; include a Dockerfile and requirements.txt.

## Business rules
- Pricing base (landed cost) = vendor Each Cost + freight per item + pre-pricing fee per item + misc per item. The vendor's discount is NOT used for pricing.
- Target margin is 60%, so minimum price = landed cost / (1 - 0.60). Then round UP to the next price in the rubric's price-point list. The target margin and the list are editable in the app.
- Retail prices must end in .95 (up to 17.95) or be whole dollars (above that). Never use cents like .99.
- Each Cost = the vendor's original wholesale cost for ONE plant (a tray price divided by the tray count when the vendor sells by the tray).
- Unit Cost = Each Cost x (1 - vendor discount). If the vendor has no discount, Unit Cost is left blank.
- Quantities are always per plant unless otherwise noted.
- A barcode is the vendor's barcode. Treat barcodes as TEXT everywhere. NEVER strip zeros, symbols, spaces or anything else from a barcode, and never convert one to a number. Compare barcodes by exact string equality. If a barcode value is not 8 to 14 digits (for example scientific notation like 7.22722E+11, a leading #, or text like $110.00/ROLL), keep it exactly as is but flag it as "bad barcode" in the UI.
- Do NOT add a vendor's whole catalog to our inventory. Only items that are matched to our inventory, or new items we actually order (Qty > 0) that have a vendor barcode, get recorded.
- A new item (not in our inventory) without a vendor barcode cannot be pre-priced for the POS. It still gets a price in the vendor file, but is flagged red and excluded from the POS export.

## Sample files in ./samples (use them for testing)
- Cavano_pre_price2026_official.xls: old .xls, header on row 1: itemdesc, size, group, sku, upc, retail, wholesale, code, item, level, customer, itemgroup, New Item. wholesale is per plant. The vendor's retail column is ignored.
- Centerton_Product_Customer_SKUs: rows 1-13 are an address block. Header is on row 14: Product Code, Category, Product, Container Size, List Price, UPC, Retail Price, Customer UPC... List Price is per tray/pack. Container Size looks like "Qt (10/Tray)", "Pt (18/Tray)", "6\" (6/Tray)", "306 (3/Tray)", or "#1" or "3 Gal." (no pack count, so a pack of 1). Retail Price is 0 and ignored.
- Saunders_Brothers_Woody_Prebook_Form: a form, not a table. Sheet "WOODY PREBOOK", header on row 7. The description column has no real header (column C). Other columns are Item No, Sum, Size, "6+ Price*". Columns A and B are the vendor's own quantity columns. Section-title rows (for example GROUNDCOVER) have no Item No and must be skipped. This file has NO barcodes.
- barcodes_30records.csv: our inventory export. Columns: Department, Sub. Department, PLU, Description, Barcode, Primary, Retail Price, Added, Added By (ID), Added By (Name), Archived, Vendor, Vendor Part #. The real file has about 30,000 rows. Barcodes in it are messy (see barcode rule above).
- freight__discount_info_by_supplier_2026.xlsx: one row per supplier with discount, pre-pricing fee per item, freight charge, notes.
- Cavano_pre-price_export_2026_for_VMX.xlsx and Centerton_pre-price_export_2026_for_VMX.xlsx: last year's finished outputs, for reference only.
- Pricing_Tiers.pdf: the price-point list.

## Working style
Build only what the current prompt asks for. After each task, run the app and the tests, and tell me in 3 to 5 lines what changed and how to try it.
