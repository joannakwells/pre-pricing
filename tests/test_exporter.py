"""Tests for vendor, POS, and year-boundary exports."""

import io
import sqlite3
from pathlib import Path

from openpyxl import Workbook, load_workbook
from openpyxl.styles import PatternFill

import app as app_module
import config
import db


def _setup_export_data(tmp_path, monkeypatch):
    """Create a styled source workbook and representative export rows."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    database_path = tmp_path / "prepricing.db"
    app_module.app.config.update(TESTING=True, DATABASE_PATH=database_path)
    upload_dir = tmp_path / "uploads"
    upload_dir.mkdir()
    source_path = upload_dir / "saved-source.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Items"
    sheet.append(["Description", "Size", "Barcode"])
    sheet["A1"].fill = PatternFill("solid", fgColor="00FF00")
    for row in range(2, 8):
        sheet.append([f"Plant {row}", "#1", f"00000000000{row}"])
    notes = workbook.create_sheet("Notes")
    notes["A1"] = "Keep this sheet"
    workbook.save(source_path)

    with app_module.app.app_context():
        db.create_tables()
        connection = db.get_db()
        vendor_id = connection.execute(
            """INSERT INTO vendors
               (name, discount_pct, freight_per_item, prefee_per_item, misc_per_item)
               VALUES ('A&B #Grower', '0', '0', '0', '0')"""
        ).lastrowid
        connection.execute(
            "INSERT INTO vendor_uploads (vendor_id, upload_name) VALUES (?, ?)",
            (vendor_id, source_path.name),
        )
        connection.executemany(
            """INSERT INTO column_maps
               (vendor_id, sheet, header_row, field, source_col, confirmed)
               VALUES (?, 'Items', 1, ?, ?, 1)""",
            (
                (vendor_id, "description", "A"),
                (vendor_id, "size", "B"),
                (vendor_id, "barcode", "C"),
                (vendor_id, "cost", "D"),
            ),
        )
        rows = (
            (2, "Plant 2", "000000000002", "2.99", 0, None, "matched"),
            (3, "Plant 3", "000000000003", "5.99", 2, "12.95", "linked"),
            (4, "Plant 4", "000000000004", "3.25", 2, None, "new"),
            (5, "Plant 5", "000000000005", "4.25", 3, None, "suggested"),
            (6, "Plant 6", "", "2.25", 4, None, "no_barcode"),
            (7, "Plant 7", "bad-code", "1.25", 1, None, "matched"),
        )
        connection.executemany(
            """INSERT INTO vendor_items
               (vendor_id, source_row, sheet, description, size, barcode, each_cost,
                pack_qty, order_qty, price_override, match_status)
               VALUES (?, ?, 'Items', ?, '#1', ?, ?, 1, ?, ?, ?)""",
            ((vendor_id, *row) for row in rows),
        )
        connection.execute(
            """INSERT INTO inventory
               (plu, barcode, description, archived, source)
               VALUES ('100', '000000000002', 'Plant 2', 0, 'upload')"""
        )
        connection.commit()
    return database_path, vendor_id


def test_vendor_and_pos_downloads(tmp_path, monkeypatch):
    """Preserve the source workbook and apply exact POS filters and formats."""
    database_path, vendor_id = _setup_export_data(tmp_path, monkeypatch)
    client = app_module.app.test_client()

    page = client.get("/export")
    assert page.status_code == 200
    assert b"1 ordered items with no barcode" in page.data
    assert b"1 unconfirmed suggested matches" in page.data
    assert b"1 bad barcodes" in page.data
    assert b"3 rows eligible for the VMX file" in page.data

    vendor_response = client.get(f"/export/vendor/{vendor_id}")
    assert vendor_response.status_code == 200
    assert "AB Grower_Pre-price_" in vendor_response.headers["Content-Disposition"]
    vendor_book = load_workbook(io.BytesIO(vendor_response.data))
    assert vendor_book.sheetnames == ["Items", "Notes"]
    assert vendor_book["Notes"]["A1"].value == "Keep this sheet"
    assert vendor_book["Items"]["A1"].fill.fgColor.rgb == "0000FF00"
    assert vendor_book["Items"]["D1"].value == "Qty"
    assert vendor_book["Items"]["E1"].value == "Each Price"
    assert vendor_book["Items"]["D2"].value is None
    assert vendor_book["Items"]["D3"].value == 2
    assert vendor_book["Items"]["E3"].value == 12.95
    assert vendor_book["Items"]["E3"].number_format == "0.00"
    assert vendor_book["Items"]["E6"].value is not None

    pos_response = client.get(f"/export/pos/{vendor_id}")
    assert pos_response.status_code == 200
    assert "AB Grower_Pre-price-Export-for-VMX_" in pos_response.headers["Content-Disposition"]
    pos_book = load_workbook(io.BytesIO(pos_response.data))
    sheet = pos_book.active
    assert tuple(cell.value for cell in sheet[1]) == (
        "Description", "Size", "Qty", "Barcode", "Unit Cost", "Each Cost", "Each Price",
    )
    assert sheet.max_row == 4
    assert [sheet.cell(row, 1).value for row in range(2, 5)] == ["Plant 2", "Plant 3", "Plant 4"]
    assert all(sheet.cell(row, 4).number_format == "@" for row in range(2, 5))
    assert all(sheet.cell(row, 5).value is None for row in range(2, 5))
    assert sheet["C2"].value is None
    assert sheet["C3"].value == 2

    connection = sqlite3.connect(database_path)
    connection.execute("UPDATE vendors SET discount_pct = '0.1' WHERE id = ?", (vendor_id,))
    connection.commit()
    connection.close()
    discounted = load_workbook(io.BytesIO(client.get(f"/export/pos/{vendor_id}").data)).active
    assert discounted["E2"].value == 2.691
    assert discounted["E2"].number_format == "0.0000"


def test_start_new_year_archives_and_keeps_reference_data(tmp_path, monkeypatch):
    """Archive once, clear catalogs, and preserve mappings, rubric, and inventory."""
    database_path, vendor_id = _setup_export_data(tmp_path, monkeypatch)
    client = app_module.app.test_client()
    response = client.post("/export/start-new-year", data={"confirmed": "yes"})
    assert response.status_code == 302

    connection = sqlite3.connect(database_path)
    old_year = config.DEFAULT_YEAR
    assert connection.execute("SELECT value FROM settings WHERE key = 'year'").fetchone()[0] == str(old_year + 1)
    assert connection.execute("SELECT COUNT(*) FROM vendor_items").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM vendor_uploads").fetchone()[0] == 0
    assert connection.execute("SELECT COUNT(*) FROM column_maps WHERE vendor_id = ?", (vendor_id,)).fetchone()[0] == 4
    assert connection.execute("SELECT COUNT(*) FROM inventory").fetchone()[0] == 1
    connection.close()

    archive_path = tmp_path / "archive" / f"{old_year}.db"
    assert archive_path.is_file()
    archived = sqlite3.connect(archive_path)
    assert archived.execute("SELECT COUNT(*) FROM vendor_items").fetchone()[0] == 6
    archived.close()

    connection = sqlite3.connect(database_path)
    connection.execute("UPDATE settings SET value = ? WHERE key = 'year'", (str(old_year),))
    connection.commit()
    connection.close()
    second = client.post("/export/start-new-year", data={"confirmed": "yes"})
    assert second.status_code == 302
    assert "already+exists" in second.headers["Location"]
