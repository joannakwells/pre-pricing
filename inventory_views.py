"""Flask routes and bulk replacement logic for POS inventory."""

import csv
import io
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from flask import Blueprint, Response, redirect, render_template, request, url_for
from werkzeug.utils import secure_filename

import config
import db
import inventory
import importer


inventory_blueprint = Blueprint("inventory", __name__)


def _inventory_vendor():
    """Return the reserved vendor id used to store inventory column mappings."""
    connection = db.get_db()
    row = connection.execute(
        "SELECT id FROM vendors WHERE name = ?", (config.INVENTORY_VENDOR_NAME,)
    ).fetchone()
    if row:
        return row["id"]
    cursor = connection.execute(
        """INSERT INTO vendors
           (name, discount_pct, freight_per_item, prefee_per_item, misc_per_item,
            notes, updated_at) VALUES (?, '0', '0', '0', '0', '', ?)""",
        (config.INVENTORY_VENDOR_NAME, datetime.now().isoformat(timespec="seconds")),
    )
    connection.commit()
    return cursor.lastrowid


def _saved_mapping(vendor_id):
    """Return the current inventory mapping rows."""
    return db.get_db().execute(
        "SELECT * FROM column_maps WHERE vendor_id = ? ORDER BY field", (vendor_id,)
    ).fetchall()


def _status():
    """Return the stored update time, row count, and bad-barcode count."""
    connection = db.get_db()
    value = connection.execute(
        "SELECT value FROM settings WHERE key = 'inventory_last_updated'"
    ).fetchone()["value"]
    updated = "Never"
    if value:
        updated = datetime.fromisoformat(value).strftime("%b %d, %Y at %I:%M:%S %p")
    count = connection.execute("SELECT COUNT(*) FROM inventory").fetchone()[0]
    bad_count = connection.execute(
        """SELECT COUNT(*) FROM inventory WHERE barcode IS NOT NULL AND barcode != ''
           AND (length(barcode) NOT BETWEEN 8 AND 14 OR barcode GLOB '*[^0-9]*')"""
    ).fetchone()[0]
    return updated, count, bad_count


def _search_results(query):
    """Return up to 100 inventory rows matching description or exact barcode text."""
    if not query:
        return []
    pattern = f"%{query}%"
    return db.get_db().execute(
        """SELECT * FROM inventory WHERE description LIKE ? COLLATE NOCASE OR barcode LIKE ?
           ORDER BY description COLLATE NOCASE LIMIT 100""",
        (pattern, pattern),
    ).fetchall()


def _mapping_state(vendor_id):
    """Return the current saved mapping and undo availability."""
    rows = _saved_mapping(vendor_id)
    mapping = {field: "" for field in config.INVENTORY_FIELDS}
    mapping.update({row["field"]: row["source_col"] for row in rows})
    can_undo = db.get_db().execute(
        "SELECT 1 FROM column_map_history WHERE vendor_id = ? LIMIT 1", (vendor_id,)
    ).fetchone()
    return {"rows": rows, "mapping": mapping, "can_undo": bool(can_undo)}


def _render(message="", error="", state=None, status_code=200):
    """Render inventory status, upload mapping, search, and saved mapping."""
    vendor_id = _inventory_vendor()
    updated, row_count, bad_count = _status()
    query = request.args.get("q", "").strip()
    return (
        render_template(
            "inventory.html",
            title="GGC Barcodes",
            updated=updated,
            row_count=row_count,
            bad_count=bad_count,
            query=query,
            results=_search_results(query),
            mapping_state=_mapping_state(vendor_id),
            message=message or request.args.get("message", ""),
            error=error,
            state=state,
            inventory_fields=config.INVENTORY_FIELDS,
            required_fields=config.REQUIRED_INVENTORY_FIELDS,
        ),
        status_code,
    )


def _build_state(upload_name, sheet=None, header_row=None, chosen=None):
    """Build inventory mapping suggestions and a ten-row preview."""
    vendor_id = _inventory_vendor()
    path = importer.saved_upload_path(upload_name)
    sheets = importer.list_sheets(path)
    saved_rows = _saved_mapping(vendor_id)
    saved_sheet = saved_rows[0]["sheet"] if saved_rows else ""
    if not sheet:
        sheet = saved_sheet if saved_sheet in sheets else sheets[0]
    frame, whole_numbers = importer.read_sheet(path, sheet)
    if not header_row:
        header_row = (
            saved_rows[0]["header_row"]
            if saved_rows and sheet == saved_sheet
            else importer.find_header_row(
                frame, config.INVENTORY_FIELDS, config.INVENTORY_COLUMN_SYNONYMS
            )
        )
    if header_row < 1 or header_row > len(frame):
        raise ValueError("Header row is outside the selected sheet.")
    saved = {}
    if saved_rows and sheet == saved_sheet and header_row == saved_rows[0]["header_row"]:
        saved = {row["field"]: row["source_col"] for row in saved_rows}
    suggestions = importer.suggest_mapping(
        frame, header_row, saved=saved, chosen=chosen, fields=config.INVENTORY_FIELDS,
        required_fields=config.REQUIRED_INVENTORY_FIELDS,
        synonyms=config.INVENTORY_COLUMN_SYNONYMS,
    )
    mapping = {field: suggestion["column"] for field, suggestion in suggestions.items()}
    rows = inventory.mapped_rows(frame, whole_numbers, header_row, mapping)
    return {
        "upload_name": upload_name,
        "sheets": sheets,
        "sheet": sheet,
        "header_row": header_row,
        "suggestions": suggestions,
        "options": importer.column_options(frame, header_row),
        "preview": [
            {"row": row, "bad_barcode": importer.is_bad_barcode(row[1])} for row in rows[:10]
        ],
        "row_count": len(rows),
        "saved_applied": any(item["saved"] for item in suggestions.values()),
    }


@inventory_blueprint.get("/inventory")
def inventory_page():
    """Show inventory status, upload controls, mapping, and search results."""
    return _render()


@inventory_blueprint.post("/inventory/upload")
def upload_inventory():
    """Save an inventory file and show its detected mapping and preview."""
    upload = request.files.get("file")
    try:
        if not upload or not upload.filename:
            raise ValueError("Choose an XLSX or CSV inventory file.")
        suffix = Path(upload.filename).suffix.lower()
        if suffix not in (".xlsx", ".csv"):
            raise ValueError("Inventory files must be XLSX or CSV.")
        upload_dir = config.DATA_DIR / "uploads"
        upload_dir.mkdir(parents=True, exist_ok=True)
        safe_name = secure_filename(upload.filename) or f"inventory{suffix}"
        upload_name = f"{uuid4().hex}-{safe_name}"
        upload.save(upload_dir / upload_name)
        state = _build_state(upload_name)
    except (IndexError, OSError, ValueError) as exc:
        return _render(error=str(exc), status_code=400)
    return _render(state=state)


@inventory_blueprint.post("/inventory/configure")
def configure_inventory():
    """Refresh the preview or replace inventory with the selected mapping."""
    upload_name = request.form.get("upload_name", "")
    sheet = request.form.get("sheet", "")
    header_row = request.form.get("header_row", type=int)
    chosen = {
        field: request.form.get(f"map_{field}", "").strip().upper()
        for field in config.INVENTORY_FIELDS
    }
    try:
        sheet_changed = sheet != request.form.get("original_sheet")
        layout_changed = sheet_changed or str(header_row) != request.form.get("original_header_row")
        if request.form.get("action") == "preview":
            state = _build_state(
                upload_name, sheet, None if sheet_changed else header_row,
                None if layout_changed else chosen,
            )
            return _render(state=state)
        path = importer.saved_upload_path(upload_name)
        frame, whole_numbers = importer.read_sheet(path, sheet)
        rows = inventory.mapped_rows(frame, whole_numbers, header_row, chosen)
        if not rows:
            raise ValueError("No inventory rows were found with this mapping.")
        connection = db.get_db()
        db.save_mapping(
            connection, _inventory_vendor(), sheet, header_row, chosen,
            fields=config.INVENTORY_FIELDS,
        )
        counts = inventory.replace_inventory(connection, rows)
    except (IndexError, OSError, ValueError) as exc:
        return _render(error=str(exc), status_code=400)
    message = (
        f"Inventory updated: {counts['added']} added, {counts['removed']} removed, "
        f"{counts['kept']} app rows kept."
    )
    return redirect(url_for("inventory.inventory_page", message=message))


@inventory_blueprint.post("/inventory/mapping")
def edit_inventory_mapping():
    """Edit and archive the reserved inventory mapping."""
    mapping = {
        field: request.form.get(f"map_{field}", "").strip().upper()
        for field in config.INVENTORY_FIELDS
    }
    try:
        if not mapping["description"]:
            raise ValueError("Description column is required.")
        db.save_mapping(
            db.get_db(), _inventory_vendor(), request.form.get("sheet", "").strip(),
            int(request.form.get("header_row", "")), mapping, fields=config.INVENTORY_FIELDS,
        )
    except ValueError as exc:
        return _render(error=str(exc), status_code=400)
    return redirect(url_for("inventory.inventory_page", message="Inventory mapping saved."))


@inventory_blueprint.post("/inventory/mapping/undo")
def undo_inventory_mapping():
    """Restore the previous inventory mapping version."""
    restored = db.undo_mapping(db.get_db(), _inventory_vendor())
    message = "Previous inventory mapping restored." if restored else "No previous mapping is available."
    return redirect(url_for("inventory.inventory_page", message=message))


@inventory_blueprint.get("/inventory/bad-barcodes.csv")
def download_bad_barcodes():
    """Download inventory rows whose nonblank barcodes violate the required format."""
    rows = db.get_db().execute(
        """SELECT plu, barcode, description, vendor, vendor_part, retail_price, archived, source
           FROM inventory WHERE barcode IS NOT NULL AND barcode != ''
           AND (length(barcode) NOT BETWEEN 8 AND 14 OR barcode GLOB '*[^0-9]*')
           ORDER BY description COLLATE NOCASE"""
    ).fetchall()
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["PLU", "Barcode", "Description", "Vendor", "Vendor Part #", "Retail Price", "Archived", "Source"])
    writer.writerows(tuple(row) for row in rows)
    return Response(
        output.getvalue(), mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=bad_inventory_barcodes.csv"},
    )
