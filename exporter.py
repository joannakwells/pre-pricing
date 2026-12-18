"""Vendor and point-of-sale workbook exports."""

import csv
import io
import re
import sqlite3
from decimal import Decimal
from pathlib import Path

import xlrd
from flask import Blueprint, redirect, render_template, request, send_file, url_for
from openpyxl import Workbook, load_workbook

import config
import db
import importer
from pricing import calc_price, final_price, landed_cost, unit_cost


export_blueprint = Blueprint("exporter", __name__)
POS_HEADERS = (
    "Description", "Size", "Qty", "Barcode", "Unit Cost", "Each Cost", "Each Price",
)

def sanitize_filename_part(value):
    """Drop characters outside the filename set allowed by the export specification."""
    cleaned = re.sub(r"[^A-Za-z0-9 ._-]", "", value or "").strip()
    return cleaned or "Vendor"

def _vendor(vendor_id):
    """Return one exportable vendor or raise a user-facing error."""
    row = db.get_db().execute(
        "SELECT * FROM vendors WHERE id = ? AND name != ?",
        (vendor_id, config.INVENTORY_VENDOR_NAME),
    ).fetchone()
    if not row:
        raise ValueError("Vendor not found.")
    return row

def _items(vendor_id):
    """Return all imported items for a vendor in source order."""
    return db.get_db().execute(
        """SELECT * FROM vendor_items WHERE vendor_id = ?
           ORDER BY sheet COLLATE NOCASE, source_row, id""",
        (vendor_id,),
    ).fetchall()

def _pricing_context(vendor):
    """Return the current margin, rubric, and per-item fee inputs."""
    connection = db.get_db()
    margin = Decimal(
        connection.execute("SELECT value FROM settings WHERE key = 'target_margin'").fetchone()[0]
    )
    points = sorted(Decimal(row[0]) for row in connection.execute("SELECT price FROM price_points"))
    fees = (
        Decimal(vendor["freight_per_item"] or "0"),
        Decimal(vendor["prefee_per_item"] or "0"),
        Decimal(vendor["misc_per_item"] or "0"),
    )
    return margin, points, fees

def _item_price(item, pricing_context):
    """Calculate one item's current final price from live vendor and rubric settings."""
    margin, points, fees = pricing_context
    landed = landed_cost(item["each_cost"], *fees)
    calculated = calc_price(landed, margin, points)
    return final_price(calculated, item["price_override"])

def _upload_path(vendor_id):
    """Return the vendor's latest saved source workbook path."""
    row = db.get_db().execute(
        "SELECT upload_name FROM vendor_uploads WHERE vendor_id = ?", (vendor_id,)
    ).fetchone()
    if not row:
        raise ValueError("No original upload is recorded for this vendor. Import its file again.")
    return importer.saved_upload_path(row["upload_name"])

def _workbook_from_source(path):
    """Open XLSX intact or convert legacy XLS/CSV values to a new workbook."""
    suffix = path.suffix.lower()
    if suffix == ".xlsx":
        return load_workbook(path)
    workbook = Workbook()
    workbook.remove(workbook.active)
    if suffix == ".xls":
        source = xlrd.open_workbook(path)
        for source_sheet in source.sheets():
            sheet = workbook.create_sheet(source_sheet.name)
            for row_index in range(source_sheet.nrows):
                for column_index in range(source_sheet.ncols):
                    sheet.cell(row_index + 1, column_index + 1, source_sheet.cell_value(row_index, column_index))
        return workbook
    sheet = workbook.create_sheet("CSV")
    with path.open(newline="", encoding="utf-8-sig") as handle:
        for row_index, row in enumerate(csv.reader(handle), start=1):
            for column_index, value in enumerate(row, start=1):
                sheet.cell(row_index, column_index, value)
    return workbook

def _header_rows(vendor_id):
    """Return the saved one-based header row for each mapped sheet."""
    rows = db.get_db().execute(
        "SELECT sheet, MIN(header_row) AS header_row FROM column_maps WHERE vendor_id = ? GROUP BY sheet",
        (vendor_id,),
    ).fetchall()
    return {row["sheet"]: row["header_row"] for row in rows}

def build_vendor_workbook(vendor_id):
    """Build the vendor-order workbook from the latest untouched source upload."""
    vendor = _vendor(vendor_id)
    items = _items(vendor_id)
    workbook = _workbook_from_source(_upload_path(vendor_id))
    pricing_context = _pricing_context(vendor)
    header_rows = _header_rows(vendor_id)
    items_by_sheet = {}
    for item in items:
        items_by_sheet.setdefault(item["sheet"], []).append(item)
    for sheet_name, sheet_items in items_by_sheet.items():
        if sheet_name not in workbook.sheetnames:
            raise ValueError(f"Sheet '{sheet_name}' is missing from the original upload.")
        sheet = workbook[sheet_name]
        qty_column = sheet.max_column + 1
        price_column = qty_column + 1
        header_row = header_rows.get(sheet_name, max(1, min(item["source_row"] for item in sheet_items) - 1))
        sheet.cell(header_row, qty_column, "Qty")
        sheet.cell(header_row, price_column, "Each Price")
        for item in sheet_items:
            quantity = int(item["order_qty"] or 0)
            if quantity > 0:
                sheet.cell(item["source_row"], qty_column, quantity)
            price_cell = sheet.cell(item["source_row"], price_column, _item_price(item, pricing_context))
            price_cell.number_format = "0.00"
    return workbook, vendor

def _include_in_pos(item):
    """Return whether an item satisfies the POS export eligibility rules."""
    quantity = int(item["order_qty"] or 0)
    status = item["match_status"] or "unmatched"
    barcode = item["barcode"] or ""
    if status in ("no_barcode", "suggested") or not barcode or importer.is_bad_barcode(barcode):
        return False
    if status == "new":
        return quantity > 0
    return quantity > 0 or status in ("matched", "linked")

def build_pos_workbook(vendor_id):
    """Build a VMX-ready workbook using exact required columns and filtering."""
    vendor = _vendor(vendor_id)
    pricing_context = _pricing_context(vendor)
    discount = vendor["discount_pct"]
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "POS Export"
    sheet.append(POS_HEADERS)
    for item in _items(vendor_id):
        if not _include_in_pos(item):
            continue
        quantity = int(item["order_qty"] or 0)
        each_cost = Decimal(item["each_cost"])
        discounted = unit_cost(each_cost, discount)
        if discounted is not None:
            discounted = discounted.quantize(Decimal("0.0001"))
        sheet.append(
            (
                item["description"], item["size"], quantity or None, item["barcode"],
                discounted, each_cost, _item_price(item, pricing_context),
            )
        )
        row = sheet.max_row
        sheet.cell(row, 4).number_format = "@"
        if discounted is not None:
            sheet.cell(row, 5).number_format = "0.0000"
        sheet.cell(row, 6).number_format = "0.####"
        sheet.cell(row, 7).number_format = "0.00"
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    widths = (36, 16, 10, 18, 14, 14, 14)
    for column, width in enumerate(widths, start=1):
        sheet.column_dimensions[chr(64 + column)].width = width
    return workbook, vendor

def _workbook_response(workbook, filename):
    """Serialize an openpyxl workbook as a browser download."""
    stream = io.BytesIO()
    workbook.save(stream)
    stream.seek(0)
    return send_file(stream, as_attachment=True, download_name=filename,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

def _export_rows():
    """Return per-vendor pre-export counts, upload state, and conversion notes."""
    connection = db.get_db()
    vendors = connection.execute(
        """SELECT v.*, u.upload_name FROM vendors v
           LEFT JOIN vendor_uploads u ON u.vendor_id = v.id
           WHERE v.name != ? AND EXISTS
               (SELECT 1 FROM vendor_items vi WHERE vi.vendor_id = v.id)
           ORDER BY v.name COLLATE NOCASE""",
        (config.INVENTORY_VENDOR_NAME,),
    ).fetchall()
    rows = []
    for vendor in vendors:
        items = _items(vendor["id"])
        counts = {
            "total": len(items),
            "ordered": sum(int(item["order_qty"] or 0) > 0 for item in items),
            "ordered_no_barcode": sum(
                int(item["order_qty"] or 0) > 0 and not item["barcode"] for item in items
            ),
            "suggested": sum((item["match_status"] or "") == "suggested" for item in items),
            "bad_barcodes": sum(importer.is_bad_barcode(item["barcode"] or "") for item in items),
            "pos_rows": sum(_include_in_pos(item) for item in items),
        }
        rows.append(
            {
                "vendor": vendor,
                "counts": counts,
                "has_upload": bool(vendor["upload_name"]),
                "conversion_note": (
                    "Legacy XLS will be converted to XLSX (values only)."
                    if vendor["upload_name"] and Path(vendor["upload_name"]).suffix.lower() == ".xls"
                    else ""
                ),
            }
        )
    return rows

def _year():
    """Return the configured export year."""
    return db.get_db().execute("SELECT value FROM settings WHERE key = 'year'").fetchone()[0]

@export_blueprint.get("/export")
def export_page():
    """Show independent vendor/POS downloads with non-blocking preflight warnings."""
    return render_template("export.html", title="Export", rows=_export_rows(), year=_year(),
                           message=request.args.get("message", ""),
                           error=request.args.get("error", ""))

@export_blueprint.get("/export/vendor/<int:vendor_id>")
def download_vendor_file(vendor_id):
    """Download a vendor workbook based on its original uploaded file."""
    try:
        workbook, vendor = build_vendor_workbook(vendor_id)
    except (OSError, ValueError, xlrd.XLRDError) as exc:
        return redirect(url_for("exporter.export_page", error=str(exc)))
    filename = f"{sanitize_filename_part(vendor['name'])}_Pre-price_{_year()}.xlsx"
    return _workbook_response(workbook, filename)

@export_blueprint.get("/export/pos/<int:vendor_id>")
def download_pos_file(vendor_id):
    """Download an independently generated VMX point-of-sale workbook."""
    try:
        workbook, vendor = build_pos_workbook(vendor_id)
    except (OSError, ValueError) as exc:
        return redirect(url_for("exporter.export_page", error=str(exc)))
    filename = f"{sanitize_filename_part(vendor['name'])}_Pre-price-Export-for-VMX_{_year()}.xlsx"
    return _workbook_response(workbook, filename)

@export_blueprint.post("/export/start-new-year")
def start_new_year():
    """Archive the current database, clear catalog items, and increment the year."""
    if request.form.get("confirmed") != "yes":
        return redirect(url_for("exporter.export_page", error="New year confirmation was missing."))
    connection = db.get_db()
    current_year = int(_year())
    archive_dir = config.DATA_DIR / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)
    archive_path = archive_dir / f"{current_year}.db"
    if archive_path.exists():
        return redirect(
            url_for("exporter.export_page", error=f"Archive {current_year}.db already exists; no data was cleared.")
        )
    archive_connection = sqlite3.connect(archive_path)
    try:
        connection.backup(archive_connection)
    finally:
        archive_connection.close()
    try:
        connection.execute("BEGIN")
        connection.execute("DELETE FROM match_candidates")
        connection.execute("DELETE FROM vendor_items")
        connection.execute("DELETE FROM vendor_uploads")
        connection.execute(
            "UPDATE settings SET value = ? WHERE key = 'year'", (str(current_year + 1),)
        )
        connection.commit()
    except Exception:
        connection.rollback()
        archive_path.unlink(missing_ok=True)
        raise
    return redirect(
        url_for(
            "exporter.export_page",
            message=f"Archived {current_year} and started {current_year + 1}. Vendor mappings and inventory were kept.",
        )
    )
