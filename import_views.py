"""Flask routes for vendor file upload, mapping, and import."""

from datetime import datetime
from pathlib import Path
from uuid import uuid4

from flask import Blueprint, redirect, render_template, request, url_for
from werkzeug.utils import secure_filename

import config
import db
import importer
from matching import MATCH_STATUSES


import_blueprint = Blueprint("importer", __name__)


def _vendors():
    """Return all vendors for upload selection and mapping display."""
    return db.get_db().execute(
        "SELECT id, name FROM vendors WHERE name != ? ORDER BY name COLLATE NOCASE",
        (config.INVENTORY_VENDOR_NAME,),
    ).fetchall()


def _mapping_groups():
    """Return every vendor with its current saved mapping and undo state."""
    connection = db.get_db()
    groups = []
    for vendor in _vendors():
        rows = connection.execute(
            "SELECT * FROM column_maps WHERE vendor_id = ? ORDER BY field", (vendor["id"],)
        ).fetchall()
        can_undo = connection.execute(
            "SELECT 1 FROM column_map_history WHERE vendor_id = ? LIMIT 1", (vendor["id"],)
        ).fetchone()
        mapping = {field: "" for field in config.IMPORT_FIELDS}
        mapping.update({row["field"]: row["source_col"] for row in rows})
        groups.append(
            {"vendor": vendor, "rows": rows, "mapping": mapping, "can_undo": bool(can_undo)}
        )
    return groups


def _recent_items(vendor_id):
    """Return the first imported items for the selected vendor."""
    if not vendor_id:
        return []
    rows = db.get_db().execute(
        """SELECT source_row, sheet, description, size, barcode, each_cost, pack_qty,
                  match_status FROM vendor_items WHERE vendor_id = ?
           ORDER BY source_row LIMIT 50""",
        (vendor_id,),
    ).fetchall()
    items = []
    for row in rows:
        item = dict(row)
        item["bad_barcode"] = importer.is_bad_barcode(item["barcode"])
        items.append(item)
    return items


def _match_summaries():
    """Return per-vendor counts for every matching status."""
    rows = db.get_db().execute(
        """SELECT v.id, v.name, vi.match_status, COUNT(*) AS item_count
           FROM vendors v JOIN vendor_items vi ON vi.vendor_id = v.id
           WHERE v.name != ? GROUP BY v.id, v.name, vi.match_status
           ORDER BY v.name COLLATE NOCASE""",
        (config.INVENTORY_VENDOR_NAME,),
    ).fetchall()
    summaries = {}
    for row in rows:
        summary = summaries.setdefault(
            row["id"],
            {"id": row["id"], "name": row["name"], **{status: 0 for status in MATCH_STATUSES}},
        )
        if row["match_status"] in MATCH_STATUSES:
            summary[row["match_status"]] = row["item_count"]
    return list(summaries.values())


def _render(message="", error="", state=None, status=200):
    """Render the import page with optional mapping and preview state."""
    selected_vendor = request.args.get("vendor_id", type=int)
    return (
        render_template(
            "import.html",
            title="Vendor Import",
            vendors=_vendors(),
            mapping_groups=_mapping_groups(),
            match_summaries=_match_summaries(),
            match_statuses=MATCH_STATUSES,
            recent_items=_recent_items(selected_vendor),
            message=message or request.args.get("message", ""),
            error=error,
            state=state,
            import_fields=config.IMPORT_FIELDS,
            required_fields=config.REQUIRED_IMPORT_FIELDS,
        ),
        status,
    )


def _vendor_from_form():
    """Return the selected vendor id, creating a typed vendor when needed."""
    connection = db.get_db()
    new_name = request.form.get("new_vendor", "").strip()
    if new_name:
        existing = connection.execute(
            "SELECT id FROM vendors WHERE name = ? COLLATE NOCASE", (new_name,)
        ).fetchone()
        if existing:
            return existing["id"]
        cursor = connection.execute(
            """INSERT INTO vendors
               (name, discount_pct, freight_per_item, prefee_per_item, misc_per_item,
                notes, updated_at) VALUES (?, '0', '0', '0', '0', '', ?)""",
            (new_name, datetime.now().isoformat(timespec="seconds")),
        )
        connection.commit()
        return cursor.lastrowid
    vendor_id = request.form.get("vendor_id", type=int)
    exists = connection.execute("SELECT 1 FROM vendors WHERE id = ?", (vendor_id,)).fetchone()
    if not exists:
        raise ValueError("Choose a vendor or enter a new vendor name.")
    return vendor_id


def _saved_mapping(vendor_id):
    """Return current saved mapping rows for a vendor."""
    return db.get_db().execute(
        "SELECT * FROM column_maps WHERE vendor_id = ? ORDER BY field", (vendor_id,)
    ).fetchall()


def _build_state(upload_name, vendor_id, sheet=None, header_row=None, chosen=None):
    """Build mapping choices and a ten-row import preview."""
    path = importer.saved_upload_path(upload_name)
    sheets = importer.list_sheets(path)
    saved_rows = _saved_mapping(vendor_id)
    saved_sheet = saved_rows[0]["sheet"] if saved_rows else ""
    if not sheet:
        sheet = saved_sheet if saved_sheet in sheets else sheets[0]
    frame, whole_numbers = importer.read_sheet(path, sheet)
    if not header_row:
        if saved_rows and sheet == saved_sheet:
            header_row = saved_rows[0]["header_row"]
        else:
            header_row = importer.find_header_row(frame)
    if header_row < 1 or header_row > len(frame):
        raise ValueError("Header row is outside the selected sheet.")
    saved = {}
    if saved_rows and sheet == saved_sheet and header_row == saved_rows[0]["header_row"]:
        saved = {row["field"]: row["source_col"] for row in saved_rows}
    suggestions = importer.suggest_mapping(frame, header_row, saved=saved, chosen=chosen)
    mapping = {field: suggestion["column"] for field, suggestion in suggestions.items()}
    items = importer.mapped_items(frame, whole_numbers, sheet, header_row, mapping)
    vendor = db.get_db().execute("SELECT name FROM vendors WHERE id = ?", (vendor_id,)).fetchone()
    return {
        "upload_name": upload_name,
        "vendor_id": vendor_id,
        "vendor_name": vendor["name"],
        "sheets": sheets,
        "sheet": sheet,
        "header_row": header_row,
        "suggestions": suggestions,
        "options": importer.column_options(frame, header_row),
        "preview": items[:10],
        "item_count": len(items),
        "saved_applied": any(item["saved"] for item in suggestions.values()),
    }


@import_blueprint.get("/import")
def import_page():
    """Show vendor upload, saved mappings, and recently imported items."""
    return _render()


@import_blueprint.post("/import/upload")
def upload_vendor_file():
    """Save a vendor file and show detected mapping and data preview."""
    upload = request.files.get("file")
    try:
        if not upload or not upload.filename:
            raise ValueError("Choose an XLSX, XLS, or CSV vendor file.")
        suffix = Path(upload.filename).suffix.lower()
        if suffix not in config.ALLOWED_VENDOR_EXTENSIONS:
            raise ValueError("Vendor files must be XLSX, XLS, or CSV.")
        vendor_id = _vendor_from_form()
        upload_dir = config.DATA_DIR / "uploads"
        upload_dir.mkdir(parents=True, exist_ok=True)
        safe_name = secure_filename(upload.filename) or f"vendor{suffix}"
        upload_name = f"{uuid4().hex}-{safe_name}"
        upload.save(upload_dir / upload_name)
        state = _build_state(upload_name, vendor_id)
    except (OSError, ValueError) as exc:
        return _render(error=str(exc), status=400)
    return _render(state=state)


@import_blueprint.post("/import/configure")
def configure_import():
    """Refresh the preview or import items with the chosen mapping."""
    upload_name = request.form.get("upload_name", "")
    vendor_id = request.form.get("vendor_id", type=int)
    sheet = request.form.get("sheet", "")
    header_row = request.form.get("header_row", type=int)
    chosen = {
        field: request.form.get(f"map_{field}", "").strip().upper()
        for field in config.IMPORT_FIELDS
    }
    action = request.form.get("action")
    try:
        sheet_changed = sheet != request.form.get("original_sheet")
        layout_changed = sheet_changed or str(header_row) != request.form.get("original_header_row")
        if action == "preview":
            state = _build_state(
                upload_name, vendor_id, sheet, None if sheet_changed else header_row,
                None if layout_changed else chosen,
            )
            return _render(state=state)
        path = importer.saved_upload_path(upload_name)
        frame, whole_numbers = importer.read_sheet(path, sheet)
        items = importer.mapped_items(frame, whole_numbers, sheet, header_row, chosen)
        if not items:
            raise ValueError("No item rows were found with this mapping.")
        connection = db.get_db()
        db.save_mapping(connection, vendor_id, sheet, header_row, chosen)
        inserted, updated = importer.upsert_items(connection, vendor_id, items)
        connection.execute(
            """INSERT INTO vendor_uploads (vendor_id, upload_name, updated_at)
               VALUES (?, ?, ?)
               ON CONFLICT(vendor_id) DO UPDATE SET
                   upload_name = excluded.upload_name,
                   updated_at = excluded.updated_at""",
            (vendor_id, upload_name, datetime.now().isoformat(timespec="seconds")),
        )
        connection.commit()
    except (IndexError, OSError, ValueError) as exc:
        return _render(error=str(exc), status=400)
    message = f"Imported {inserted} new items and updated {updated} existing items."
    return redirect(url_for("importer.import_page", vendor_id=vendor_id, message=message))


@import_blueprint.post("/import/mapping/<int:vendor_id>")
def edit_mapping(vendor_id):
    """Edit a vendor's saved sheet, header row, and field columns."""
    mapping = {
        field: request.form.get(f"map_{field}", "").strip().upper()
        for field in config.IMPORT_FIELDS
    }
    try:
        if not all(mapping[field] for field in config.REQUIRED_IMPORT_FIELDS):
            raise ValueError("Description and cost columns are required.")
        db.save_mapping(
            db.get_db(), vendor_id, request.form.get("sheet", "").strip(),
            int(request.form.get("header_row", "")), mapping,
        )
    except ValueError as exc:
        return _render(error=str(exc), status=400)
    return redirect(url_for("importer.import_page", message="Mapping saved."))


@import_blueprint.post("/import/mapping/<int:vendor_id>/undo")
def undo_mapping(vendor_id):
    """Restore the previous saved mapping for one vendor."""
    restored = db.undo_mapping(db.get_db(), vendor_id)
    message = "Previous mapping restored." if restored else "No previous mapping is available."
    return redirect(url_for("importer.import_page", message=message))
