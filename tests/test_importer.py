"""Tests for vendor spreadsheet detection, mapping, and re-imports."""

import io
import re
import sqlite3
from pathlib import Path

from openpyxl import Workbook

import app as app_module
import config
import db
import importer
import inventory


PROJECT_DIR = Path(__file__).parents[1]
CAVANO_FILE = PROJECT_DIR / "Samples" / "Cavano pre price2026 official.xls"


def _write_centerton(path):
    """Write a Centerton-shaped workbook with its header on row 14."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Products"
    for row in range(1, 14):
        sheet.cell(row, 1, f"Address line {row}")
    sheet.append(
        ["Product Code", "Category", "Product", "Container Size", "List Price", "UPC", "Retail Price"]
    )
    sheet.append(["P100", "Perennials", "Achillea", "Qt (10/Tray)", "32.75", 704890101358, 0])
    sheet.append(["P200", "Shrubs", "Abelia", "#1", "5.95", 704890101365, 0])
    workbook.save(path)


def _write_saunders(path):
    """Write a Saunders-shaped form with a blank description header."""
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "WOODY PREBOOK"
    for row in range(1, 7):
        sheet.cell(row, 1, f"Form line {row}")
    sheet.append(["Qty", "Qty", None, "Item No", "Sum", "Size", "6+ Price*"])
    sheet.append([None, None, "GROUNDCOVER", None, None, None, None])
    sheet.append([None, None, "Buxus Green Velvet", "BX100", None, "#3", "12.50"])
    workbook.save(path)


def _extract_upload_name(response):
    """Extract the generated saved-upload name from the mapping form."""
    match = re.search(rb'name="upload_name" value="([^"]+)"', response.data)
    assert match
    return match.group(1).decode()


def test_cavano_detection_and_import_rows():
    """Detect Cavano's first-row headers and preserve its barcode text."""
    sheet = importer.list_sheets(CAVANO_FILE)[0]
    frame, whole_numbers = importer.read_sheet(CAVANO_FILE, sheet)
    header_row = importer.find_header_row(frame)
    suggestions = importer.suggest_mapping(frame, header_row)
    mapping = {field: value["column"] for field, value in suggestions.items()}
    items = importer.mapped_items(frame, whole_numbers, sheet, header_row, mapping)
    assert header_row == 1
    assert mapping["description"] == "A"
    assert mapping["barcode"] == "E"
    assert mapping["cost"] == "G"
    assert mapping["pack_qty"] == ""
    assert len(items) == 2017
    assert items[0]["barcode"] == "808431196671"
    assert items[0]["each_cost"] == "2.99"


def test_centerton_header_and_tray_cost(tmp_path):
    """Detect Centerton row 14 and divide tray price without rounding."""
    path = tmp_path / "centerton.xlsx"
    _write_centerton(path)
    frame, whole_numbers = importer.read_sheet(path, "Products")
    header_row = importer.find_header_row(frame)
    suggestions = importer.suggest_mapping(frame, header_row)
    mapping = {field: value["column"] for field, value in suggestions.items()}
    items = importer.mapped_items(frame, whole_numbers, "Products", header_row, mapping)
    assert header_row == 14
    assert mapping["pack_qty"] == ""
    assert items[0]["source_row"] == 15
    assert items[0]["barcode"] == "704890101358"
    assert items[0]["pack_qty"] == 10
    assert items[0]["each_cost"] == "3.275"
    assert items[1]["pack_qty"] == 1


def test_saunders_blank_header_and_section_title(tmp_path):
    """Map Saunders' blank description header and skip section-title rows."""
    path = tmp_path / "saunders.xlsx"
    _write_saunders(path)
    frame, whole_numbers = importer.read_sheet(path, "WOODY PREBOOK")
    header_row = importer.find_header_row(frame)
    options = importer.column_options(frame, header_row)
    mapping = {
        "description": "C", "size": "F", "barcode": "", "vendor_sku": "D",
        "cost": "G", "pack_qty": "",
    }
    items = importer.mapped_items(frame, whole_numbers, "WOODY PREBOOK", header_row, mapping)
    assert header_row == 7
    assert options[2]["header"] == "(blank)"
    assert len(items) == 1
    assert items[0]["source_row"] == 9
    assert items[0]["description"] == "Buxus Green Velvet"
    assert items[0]["barcode"] == ""
    assert importer.is_bad_barcode("7.22722E+11")


def test_vendor_barcode_ignores_special_characters(tmp_path):
    """Remove vendor barcode punctuation while retaining the digit sequence."""
    path = tmp_path / "punctuated-barcode.xlsx"
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Items"
    sheet.append(["Description", "UPC", "Wholesale"])
    sheet.append(["Test plant", "657363-20914-6", "5.00"])
    workbook.save(path)
    frame, whole_numbers = importer.read_sheet(path, "Items")
    items = importer.mapped_items(
        frame, whole_numbers, "Items", 1,
        {"description": "A", "barcode": "B", "cost": "C"},
    )
    assert items[0]["barcode"] == "657363209146"
    assert items[0]["bad_barcode"] is False
    assert "657363-20914-6" in items[0]["raw_json"]
    inventory_rows = inventory.mapped_rows(
        frame, whole_numbers, 1, {"description": "A", "barcode": "B"}
    )
    assert inventory_rows[0][1] == "657363-20914-6"


def test_mapping_undo_restores_previous_columns(tmp_path):
    """Archive mapping changes and restore the previous version once."""
    connection = sqlite3.connect(tmp_path / "mapping.db")
    connection.row_factory = sqlite3.Row
    connection.executescript(db.SCHEMA)
    vendor_id = connection.execute(
        """INSERT INTO vendors
           (name, discount_pct, freight_per_item, prefee_per_item, misc_per_item)
           VALUES ('Undo Vendor', '0', '0', '0', '0')"""
    ).lastrowid
    first = {
        "description": "A", "size": "B", "barcode": "C", "vendor_sku": "D",
        "cost": "E", "pack_qty": "",
    }
    changed = {**first, "cost": "F"}
    assert db.save_mapping(connection, vendor_id, "Items", 1, first)
    assert db.save_mapping(connection, vendor_id, "Items", 1, changed)
    assert db.undo_mapping(connection, vendor_id)
    restored = connection.execute(
        "SELECT source_col FROM column_maps WHERE vendor_id = ? AND field = 'cost'", (vendor_id,)
    ).fetchone()[0]
    connection.close()
    assert restored == "E"


def test_second_upload_reuses_mapping_and_preserves_order_fields(tmp_path, monkeypatch):
    """Reuse a saved mapping and update items without losing order data."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    database_path = tmp_path / "prepricing.db"
    app_module.app.config.update(TESTING=True, DATABASE_PATH=database_path)
    with app_module.app.app_context():
        db.create_tables()
    client = app_module.app.test_client()

    with CAVANO_FILE.open("rb") as upload:
        first = client.post(
            "/import/upload",
            data={"new_vendor": "Cavano Import", "file": (upload, CAVANO_FILE.name)},
            content_type="multipart/form-data",
        )
    assert first.status_code == 200
    first_upload = _extract_upload_name(first)
    connection = sqlite3.connect(database_path)
    vendor_id = connection.execute(
        "SELECT id FROM vendors WHERE name = 'Cavano Import'"
    ).fetchone()[0]
    connection.close()
    mapping = {
        "map_description": "A", "map_size": "B", "map_barcode": "E",
        "map_vendor_sku": "D", "map_cost": "G", "map_pack_qty": "",
    }
    response = client.post(
        "/import/configure",
        data={
            "upload_name": first_upload, "vendor_id": vendor_id,
            "sheet": "GATEWA031026", "header_row": "1", "action": "import", **mapping,
        },
    )
    assert response.status_code == 302

    connection = sqlite3.connect(database_path)
    first_count = connection.execute(
        "SELECT COUNT(*) FROM vendor_items WHERE vendor_id = ?", (vendor_id,)
    ).fetchone()[0]
    item_id = connection.execute(
        "SELECT id FROM vendor_items WHERE vendor_id = ? ORDER BY source_row LIMIT 1", (vendor_id,)
    ).fetchone()[0]
    connection.execute(
        "UPDATE vendor_items SET order_qty = 7, price_override = '12.95' WHERE id = ?", (item_id,)
    )
    connection.commit()
    connection.close()

    with CAVANO_FILE.open("rb") as upload:
        second = client.post(
            "/import/upload",
            data={"vendor_id": vendor_id, "file": (upload, CAVANO_FILE.name)},
            content_type="multipart/form-data",
        )
    assert second.status_code == 200
    assert b"Saved mapping applied" in second.data
    assert b"Please confirm" not in second.data
    second_upload = _extract_upload_name(second)
    assert client.post(
        "/import/configure",
        data={
            "upload_name": second_upload, "vendor_id": vendor_id,
            "sheet": "GATEWA031026", "header_row": "1", "action": "import", **mapping,
        },
    ).status_code == 302

    reopened = sqlite3.connect(database_path)
    assert reopened.execute(
        "SELECT COUNT(*) FROM vendor_items WHERE vendor_id = ?", (vendor_id,)
    ).fetchone()[0] == first_count
    assert reopened.execute(
        "SELECT order_qty, price_override FROM vendor_items WHERE id = ?", (item_id,)
    ).fetchone() == (7, "12.95")
    reopened.close()
