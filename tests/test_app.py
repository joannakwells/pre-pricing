"""Workflow tests for persisted rubric and vendor changes."""

import io
import json
import re
import sqlite3
from decimal import Decimal
from pathlib import Path

import app as app_module
import config
import db
import matching
from imports import decimal_text, parse_freight_workbook


PROJECT_DIR = Path(__file__).parents[1]
FREIGHT_WORKBOOK = PROJECT_DIR / "Samples" / "freight & discount info by supplier 2026.xlsx"
INVENTORY_CSV = PROJECT_DIR / "Samples" / "Exampel_Barcode File.csv"


def _saved_upload_name(response):
    """Extract a generated upload filename from a mapping form response."""
    match = re.search(rb'name="upload_name" value="([^"]+)"', response.data)
    assert match
    return match.group(1).decode()


def test_decimal_text_keeps_integer_zeroes():
    """Keep whole-dollar and other integer values intact when formatting Decimals."""
    assert decimal_text(Decimal("10")) == "10"
    assert decimal_text(Decimal("10.500")) == "10.5"


def test_health_is_available_when_password_protection_is_enabled(monkeypatch):
    """Keep cloud health checks open while protecting application pages."""
    monkeypatch.setenv("APP_PASSWORD", "secret")
    client = app_module.app.test_client()
    assert client.get("/health").data == b"ok"
    assert client.get("/vendors").status_code == 401


def test_rubric_and_vendor_workflows_persist(tmp_path):
    """Persist rubric replacement, freight import, and a vendor edit across connections."""
    database_path = tmp_path / "prepricing.db"
    app_module.app.config.update(TESTING=True, DATABASE_PATH=database_path)
    with app_module.app.app_context():
        db.create_tables()
    client = app_module.app.test_client()

    rubric_preview = client.post(
        "/rubric/upload",
        data={"file": (io.BytesIO(b"price\n3.95\n8.95\n13.95\n"), "rubric.csv")},
        content_type="multipart/form-data",
    )
    assert rubric_preview.status_code == 200
    assert b"Current count" in rubric_preview.data
    assert b"New count" in rubric_preview.data
    assert client.post(
        "/rubric/upload",
        data={"confirm": "1", "prices_json": json.dumps(["3.95", "8.95", "13.95"])},
    ).status_code == 302

    with FREIGHT_WORKBOOK.open("rb") as workbook:
        preview = client.post(
            "/vendors/import",
            data={"file": (workbook, FREIGHT_WORKBOOK.name)},
            content_type="multipart/form-data",
        )
    assert preview.status_code == 200
    assert b"flat fee: enter a per-item estimate" in preview.data
    with FREIGHT_WORKBOOK.open("rb") as workbook:
        rows = parse_freight_workbook(workbook)
    assert client.post(
        "/vendors/import", data={"confirm": "1", "rows_json": json.dumps(rows)}
    ).status_code == 302

    connection = sqlite3.connect(database_path)
    cavano_id = connection.execute("SELECT id FROM vendors WHERE name = 'Cavano'").fetchone()[0]
    connection.close()
    assert client.post(
        f"/vendors/{cavano_id}/save",
        data={
            "name": "Cavano",
            "discount_percent": "12",
            "freight_per_item": "0.20",
            "prefee_per_item": "0.25",
            "misc_per_item": "0.05",
            "notes": "Adjusted estimate",
        },
    ).status_code == 302

    reopened = sqlite3.connect(database_path)
    assert reopened.execute("SELECT COUNT(*) FROM price_points").fetchone()[0] == 3
    saved = reopened.execute(
        """SELECT discount_pct, freight_per_item, prefee_per_item, misc_per_item, notes
           FROM vendors WHERE name = 'Cavano'"""
    ).fetchone()
    reopened.close()
    assert saved == ("0.12", "0.2", "0.25", "0.05", "Adjusted estimate")


def test_inventory_replacement_mapping_search_and_download(tmp_path, monkeypatch):
    """Replace uploaded inventory while keeping only unmatched app-added rows."""
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    database_path = tmp_path / "prepricing.db"
    app_module.app.config.update(TESTING=True, DATABASE_PATH=database_path)
    with app_module.app.app_context():
        db.create_tables()
        connection = db.get_db()
        connection.executemany(
            """INSERT INTO inventory
               (plu, barcode, description, vendor, vendor_part, retail_price, archived, source)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'app')""",
            (
                ("APP1", "44611002394", "Now in POS", "Cavano", "A1", "27", 0),
                ("APP2", "999999999999", "Keep this app row", "Local", "A2", "12.95", 0),
            ),
        )
        connection.commit()
    client = app_module.app.test_client()

    with INVENTORY_CSV.open("rb") as upload:
        preview = client.post(
            "/inventory/upload",
            data={"file": (upload, INVENTORY_CSV.name)},
            content_type="multipart/form-data",
        )
    assert preview.status_code == 200
    assert b"29 rows found" in preview.data
    upload_name = _saved_upload_name(preview)
    mapping = {
        "map_barcode": "E", "map_plu": "C", "map_description": "D",
        "map_vendor": "L", "map_vendor_part": "M", "map_retail_price": "G",
        "map_archived": "K",
    }
    response = client.post(
        "/inventory/configure",
        data={
            "upload_name": upload_name, "sheet": "CSV", "header_row": "1",
            "action": "import", **mapping,
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert b"29 added, 1 removed, 1 app rows kept" in response.data

    connection = sqlite3.connect(database_path)
    first_updated = connection.execute(
        "SELECT value FROM settings WHERE key = 'inventory_last_updated'"
    ).fetchone()[0]
    assert connection.execute("SELECT COUNT(*) FROM inventory").fetchone()[0] == 30
    assert connection.execute(
        "SELECT COUNT(*) FROM inventory WHERE source = 'upload'"
    ).fetchone()[0] == 29
    assert connection.execute(
        "SELECT COUNT(*) FROM inventory WHERE barcode = '44611002394' AND source = 'app'"
    ).fetchone()[0] == 0
    assert connection.execute(
        "SELECT COUNT(*) FROM inventory WHERE barcode = '999999999999' AND source = 'app'"
    ).fetchone()[0] == 1
    indexes = {row[1] for row in connection.execute("PRAGMA index_list('inventory')")}
    connection.close()
    assert {"idx_inventory_barcode", "idx_inventory_vendor_part"} <= indexes

    with INVENTORY_CSV.open("rb") as upload:
        second = client.post(
            "/inventory/upload",
            data={"file": (upload, INVENTORY_CSV.name)},
            content_type="multipart/form-data",
        )
    assert second.status_code == 200
    assert b"Saved mapping applied" in second.data
    assert b"Please confirm" not in second.data
    second_name = _saved_upload_name(second)
    assert client.post(
        "/inventory/configure",
        data={
            "upload_name": second_name, "sheet": "CSV", "header_row": "1",
            "action": "import", **mapping,
        },
    ).status_code == 302

    reopened = sqlite3.connect(database_path)
    second_updated = reopened.execute(
        "SELECT value FROM settings WHERE key = 'inventory_last_updated'"
    ).fetchone()[0]
    assert reopened.execute("SELECT COUNT(*) FROM inventory").fetchone()[0] == 30
    reopened.close()
    assert second_updated != first_updated

    search = client.get("/inventory?q=Asclepias")
    assert search.status_code == 200
    assert b"Gay Butterflies" in search.data
    assert b"5 bad barcodes" in search.data
    download = client.get("/inventory/bad-barcodes.csv")
    assert download.status_code == 200
    assert b"$110.00/ROLL" in download.data
    assert config.INVENTORY_VENDOR_NAME.encode() not in client.get("/vendors").data


def test_matching_confirmation_undo_and_zero_quantity_safety(tmp_path):
    """Match exact and fuzzy items while keeping zero-quantity rows out of inventory."""
    database_path = tmp_path / "prepricing.db"
    app_module.app.config.update(TESTING=True, DATABASE_PATH=database_path)
    with app_module.app.app_context():
        db.create_tables()
        connection = db.get_db()
        vendor_id = connection.execute(
            """INSERT INTO vendors
               (name, discount_pct, freight_per_item, prefee_per_item, misc_per_item)
               VALUES ('Match Vendor', '0', '0', '0', '0')"""
        ).lastrowid
        inventory_ids = []
        for row in (
            ("100", "11111111", "Acer rubrum Red Sunset #1", "X1", "22", 0),
            ("200", "22222222", "Buxus Green Velvet #3", "SKU2", "37", 0),
            ("300", "33333333", "Acer palmatum Bloodgood #1", "INV3", "57", 0),
            ("900", "99999999", "Archived Plant #1", "OLD", "10", 1),
        ):
            inventory_ids.append(
                connection.execute(
                    """INSERT INTO inventory
                       (plu, barcode, description, vendor_part, retail_price, archived, source)
                       VALUES (?, ?, ?, ?, ?, ?, 'upload')""",
                    row,
                ).lastrowid
            )
        item_rows = (
            (1, "Exact Barcode", "#1", "", "11111111", 0),
            (2, "Exact Vendor Part", "#3", "SKU2", "88888888", 0),
            (3, "Acer palmatum 'Bloodgood'® PP12345", "1G", "NEW3", "44444444", 2),
            (4, "Acer palmatum 'Bloodgood'", "1G", "NEW4", "55555555", 0),
            (5, "Zinnia Bright Mix", "1Q", "NEW5", "", 3),
            (6, "Archived Plant", "#1", "OLD", "99999999", 0),
        )
        item_ids = []
        for source_row, description, size, sku, barcode, qty in item_rows:
            item_ids.append(
                connection.execute(
                    """INSERT INTO vendor_items
                       (vendor_id, source_row, description, size, vendor_sku, barcode,
                        each_cost, pack_qty, order_qty, match_status)
                       VALUES (?, ?, ?, ?, ?, ?, '1', 1, ?, 'unmatched')""",
                    (vendor_id, source_row, description, size, sku, barcode, qty),
                ).lastrowid
            )
        connection.commit()

        counts = matching.run_vendor_matching(connection, vendor_id)
        assert counts == {
            "matched": 2, "suggested": 1, "linked": 0, "new": 2, "no_barcode": 1,
        }
        assert connection.execute(
            "SELECT COUNT(*) FROM inventory WHERE source = 'app'"
        ).fetchone()[0] == 0
        fuzzy_id = item_ids[2]
        candidate = connection.execute(
            """SELECT inventory_id, score FROM match_candidates
               WHERE vendor_item_id = ? ORDER BY rank LIMIT 1""",
            (fuzzy_id,),
        ).fetchone()
        assert candidate["inventory_id"] == inventory_ids[2]
        assert candidate["score"] >= config.FUZZY_THRESHOLD

        matching.confirm_candidate(connection, fuzzy_id, candidate["inventory_id"])
        linked = connection.execute(
            """SELECT vi.match_status, i.plu, i.barcode, i.source
               FROM vendor_items vi JOIN inventory i ON i.id = vi.inventory_id
               WHERE vi.id = ?""",
            (fuzzy_id,),
        ).fetchone()
        assert tuple(linked) == ("linked", "300", "44444444", "app")
        matching.run_vendor_matching(connection, vendor_id)
        assert connection.execute(
            "SELECT match_status FROM vendor_items WHERE id = ?", (fuzzy_id,)
        ).fetchone()[0] == "linked"
        matching.undo_confirmation(connection, fuzzy_id)
        assert connection.execute(
            "SELECT match_status FROM vendor_items WHERE id = ?", (fuzzy_id,)
        ).fetchone()[0] == "suggested"
        assert connection.execute(
            "SELECT COUNT(*) FROM inventory WHERE source = 'app'"
        ).fetchone()[0] == 0

        matching.confirm_new(connection, fuzzy_id)
        confirmed_new = connection.execute(
            """SELECT vi.match_status, i.plu, i.barcode
               FROM vendor_items vi JOIN inventory i ON i.id = vi.inventory_id
               WHERE vi.id = ?""",
            (fuzzy_id,),
        ).fetchone()
        assert tuple(confirmed_new) == ("new", "", "44444444")
        matching.undo_confirmation(connection, fuzzy_id)

    client = app_module.app.test_client()
    order_page = client.get("/order")
    assert order_page.status_code == 200
    assert b"Confirm match" in order_page.data
    assert b"candidate-data" in order_page.data

