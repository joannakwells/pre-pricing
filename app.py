"""Flask application routes and optional password protection."""

import hmac
import json
import os
import sqlite3
from datetime import datetime
from decimal import Decimal, InvalidOperation

from flask import Flask, Response, redirect, render_template, request, url_for

import config
import db
from import_views import import_blueprint
from imports import decimal_text, parse_freight_workbook, parse_price_upload
from inventory_views import inventory_blueprint
from matching import matching_blueprint
from order import order_blueprint
from exporter import export_blueprint
from pricing import calc_price


app = Flask(__name__)
app.config["DATABASE_PATH"] = config.DATABASE_PATH
db.init_app(app)
app.register_blueprint(import_blueprint)
app.register_blueprint(inventory_blueprint)
app.register_blueprint(matching_blueprint)
app.register_blueprint(order_blueprint)
app.register_blueprint(export_blueprint)

@app.before_request
def require_password():
    """Require HTTP Basic authentication when APP_PASSWORD is configured."""
    if request.path == "/health":
        return None
    expected_password = os.environ.get("APP_PASSWORD")
    if not expected_password:
        return None
    supplied_password = (request.authorization.password if request.authorization else "") or ""
    if hmac.compare_digest(supplied_password, expected_password):
        return None
    return Response(
        "Password required",
        401,
        {"WWW-Authenticate": 'Basic realm="Prepricing"'},
    )

@app.get("/health")
def health():
    """Return a minimal unauthenticated cloud health response."""
    return "ok"

@app.route("/")
def index():
    """Redirect the home page to the vendor list."""
    return redirect(url_for("vendors"))

def get_price_points():
    """Return stored rubric prices in numeric order."""
    rows = db.get_db().execute("SELECT price FROM price_points").fetchall()
    return sorted(Decimal(row["price"]) for row in rows)

def get_setting(key):
    """Return one stored application setting."""
    row = db.get_db().execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"]

def render_rubric(message="", error="", preview=None):
    """Render the rubric editor with its current saved values."""
    margin = Decimal(get_setting("target_margin"))
    landed = request.args.get("landed", "").strip()
    result = ""
    if landed:
        try:
            result = decimal_text(calc_price(Decimal(landed), margin, get_price_points()))
        except (InvalidOperation, ValueError) as exc:
            error = str(exc) or "Enter a valid landed cost."
    return render_template(
        "rubric.html",
        title="Pricing Guide",
        margin_percent=decimal_text(margin * 100),
        price_points=[decimal_text(price) for price in get_price_points()],
        landed=landed,
        result=result,
        message=message or request.args.get("message", ""),
        error=error,
        preview=preview,
    )

def vendor_rows():
    """Return vendors with discounts formatted as percentages for editing."""
    rows = db.get_db().execute(
        "SELECT * FROM vendors WHERE name != ? ORDER BY name COLLATE NOCASE",
        (config.INVENTORY_VENDOR_NAME,),
    ).fetchall()
    vendors = []
    for row in rows:
        vendor = dict(row)
        discount = Decimal(vendor["discount_pct"] or "0")
        vendor["discount_percent"] = decimal_text(discount * 100) if discount else ""
        vendors.append(vendor)
    return vendors

def render_vendors(message="", error="", preview=None):
    """Render the vendor editor and optional import preview."""
    return render_template(
        "vendors.html",
        title="Freight",
        vendors=vendor_rows(),
        message=message or request.args.get("message", ""),
        error=error,
        preview=preview,
    )

def vendor_values(form):
    """Normalize editable vendor form fields for SQLite storage."""
    name = form.get("name", "").strip()
    if not name:
        raise ValueError("Vendor name is required.")
    discount_text = form.get("discount_percent", "").strip()
    discount = Decimal(discount_text) / 100 if discount_text else Decimal("0")
    if discount < 0 or discount > 1:
        raise ValueError("Discount must be between 0 and 100 percent.")
    fees = []
    for field in ("freight_per_item", "prefee_per_item", "misc_per_item"):
        value = Decimal(form.get(field, "0").strip() or "0")
        if value < 0:
            raise ValueError("Per-item estimates cannot be negative.")
        fees.append(decimal_text(value))
    return (name, decimal_text(discount), *fees, form.get("notes", "").strip())

@app.route("/vendors")
def vendors():
    """Show editable vendor shipping and pre-pricing estimates."""
    return render_vendors()

@app.post("/vendors/add")
def add_vendor():
    """Add a vendor from the inline editor."""
    try:
        values = vendor_values(request.form)
        db.get_db().execute(
            """INSERT INTO vendors
               (name, discount_pct, freight_per_item, prefee_per_item,
                misc_per_item, notes, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (*values, datetime.now().isoformat(timespec="seconds")),
        )
        db.get_db().commit()
    except (InvalidOperation, ValueError, sqlite3.IntegrityError) as exc:
        return render_vendors(error=str(exc)), 400
    return redirect(url_for("vendors", message="Vendor added."))

@app.post("/vendors/<int:vendor_id>/save")
def save_vendor(vendor_id):
    """Save one edited vendor row."""
    try:
        values = vendor_values(request.form)
        db.get_db().execute(
            """UPDATE vendors SET name = ?, discount_pct = ?, freight_per_item = ?,
               prefee_per_item = ?, misc_per_item = ?, notes = ?, updated_at = ?
               WHERE id = ?""",
            (*values, datetime.now().isoformat(timespec="seconds"), vendor_id),
        )
        db.get_db().commit()
    except (InvalidOperation, ValueError, sqlite3.IntegrityError) as exc:
        return render_vendors(error=str(exc)), 400
    return redirect(url_for("vendors", message="Vendor saved."))

@app.post("/vendors/<int:vendor_id>/delete")
def delete_vendor(vendor_id):
    """Delete one vendor after browser confirmation."""
    db.get_db().execute("DELETE FROM vendors WHERE id = ?", (vendor_id,))
    db.get_db().commit()
    return redirect(url_for("vendors", message="Vendor deleted."))

@app.post("/vendors/import")
def import_vendors():
    """Preview or confirm an import from the freight workbook."""
    if request.form.get("confirm"):
        rows = json.loads(request.form.get("rows_json", "[]"))
        connection = db.get_db()
        for row in rows:
            existing = connection.execute(
                "SELECT id FROM vendors WHERE name = ? COLLATE NOCASE", (row["name"],)
            ).fetchone()
            values = (
                row["discount_pct"], row["freight_per_item"], row["prefee_per_item"],
                row["notes"], datetime.now().isoformat(timespec="seconds"),
            )
            if existing:
                connection.execute(
                    """UPDATE vendors SET discount_pct = ?, freight_per_item = ?,
                       prefee_per_item = ?, notes = ?, updated_at = ? WHERE id = ?""",
                    (*values, existing["id"]),
                )
            else:
                connection.execute(
                    """INSERT INTO vendors
                       (name, discount_pct, freight_per_item, prefee_per_item,
                        misc_per_item, notes, updated_at)
                       VALUES (?, ?, ?, ?, '0', ?, ?)""",
                    (row["name"], *values),
                )
        connection.commit()
        return redirect(url_for("vendors", message=f"Imported {len(rows)} vendors."))
    upload = request.files.get("file")
    if not upload or not upload.filename:
        return render_vendors(error="Choose an XLSX freight workbook."), 400
    try:
        rows = parse_freight_workbook(upload)
    except (ValueError, OSError) as exc:
        return render_vendors(error=str(exc)), 400
    existing_names = {vendor["name"].lower() for vendor in vendor_rows()}
    for row in rows:
        row["action"] = "Update" if row["name"].lower() in existing_names else "Add"
    return render_vendors(preview={"rows": rows, "rows_json": json.dumps(rows)})

@app.route("/rubric")
def rubric():
    """Show the target margin, rubric editor, and cost tester."""
    return render_rubric()

@app.post("/rubric/margin")
def save_margin():
    """Save the target margin entered as a percentage."""
    try:
        margin = Decimal(request.form.get("margin_percent", "")) / 100
        if margin < 0 or margin >= 1:
            raise ValueError("Target margin must be at least 0 and below 100 percent.")
    except (InvalidOperation, ValueError) as exc:
        return render_rubric(error=str(exc) or "Enter a valid target margin."), 400
    db.get_db().execute("UPDATE settings SET value = ? WHERE key = 'target_margin'", (str(margin),))
    db.get_db().commit()
    return redirect(url_for("rubric", message="Target margin saved."))

@app.post("/rubric/price")
def save_price_point():
    """Add, edit, or delete one rubric price point."""
    action = request.form.get("action")
    old_price = request.form.get("old_price", "")
    connection = db.get_db()
    try:
        if action == "delete":
            if len(get_price_points()) == 1:
                raise ValueError("The rubric must keep at least one price.")
            connection.execute("DELETE FROM price_points WHERE price = ?", (old_price,))
        else:
            new_price = Decimal(request.form.get("price", ""))
            if new_price < 0:
                raise ValueError("Prices cannot be negative.")
            if old_price:
                connection.execute("DELETE FROM price_points WHERE price = ?", (old_price,))
            connection.execute(
                "INSERT OR IGNORE INTO price_points (price) VALUES (?)", (decimal_text(new_price),)
            )
        connection.commit()
    except (InvalidOperation, ValueError) as exc:
        return render_rubric(error=str(exc) or "Enter a valid price."), 400
    return redirect(url_for("rubric", message="Price rubric saved."))

@app.post("/rubric/upload")
def upload_rubric():
    """Preview or confirm replacing the rubric from a one-column file."""
    if request.form.get("confirm"):
        prices = [Decimal(value) for value in json.loads(request.form.get("prices_json", "[]"))]
        if not prices:
            return render_rubric(error="The replacement rubric is empty."), 400
        connection = db.get_db()
        connection.execute("DELETE FROM price_points")
        connection.executemany(
            "INSERT INTO price_points (price) VALUES (?)",
            ((decimal_text(price),) for price in sorted(set(prices))),
        )
        connection.commit()
        return redirect(url_for("rubric", message=f"Rubric replaced with {len(prices)} prices."))
    upload = request.files.get("file")
    if not upload or not upload.filename:
        return render_rubric(error="Choose a CSV or XLSX rubric file."), 400
    try:
        prices = parse_price_upload(upload)
    except (ValueError, OSError) as exc:
        return render_rubric(error=str(exc)), 400
    preview = {
        "before": len(get_price_points()),
        "after": len(prices),
        "prices": [decimal_text(price) for price in prices],
        "prices_json": json.dumps([decimal_text(price) for price in prices]),
    }
    return render_rubric(preview=preview)


if __name__ == "__main__":
    app.run()

