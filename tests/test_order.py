"""Tests for order-grid calculations and autosave persistence."""

from pathlib import Path

import app as app_module
import db


def test_order_grid_pricing_autosave_and_override_persistence(tmp_path):
    """Calculate order prices and persist quantity and override edits across refreshes."""
    database_path = Path(tmp_path) / "prepricing.db"
    app_module.app.config.update(TESTING=True, DATABASE_PATH=database_path)
    with app_module.app.app_context():
        db.create_tables()
        connection = db.get_db()
        vendor_id = connection.execute(
            """INSERT INTO vendors
               (name, discount_pct, freight_per_item, prefee_per_item, misc_per_item)
               VALUES ('Order Vendor', '0', '0.14', '0.23', '0')"""
        ).lastrowid
        item_id = connection.execute(
            """INSERT INTO vendor_items
               (vendor_id, source_row, description, size, vendor_sku, barcode,
                each_cost, pack_qty, order_qty, match_status)
               VALUES (?, 2, 'Abutilon Fools Gold', '3.25', 'FG1', '808431196671',
                       '2.99', 1, 0, 'new')""",
            (vendor_id,),
        ).lastrowid
        connection.commit()
    client = app_module.app.test_client()

    page = client.get(f"/order?vendor_id={vendor_id}")
    assert page.status_code == 200
    assert b"3.36" in page.data
    assert b"10.95" in page.data
    assert b'id="summary-items">0</strong>' in page.data
    assert b"built-in method items" not in page.data
    assert b'id="order-search"' in page.data
    assert b'id="filter-ordered"' in page.data
    assert b"/static/order.js" in page.data

    quantity = client.patch(f"/order/item/{item_id}", json={"order_qty": "12"})
    assert quantity.status_code == 200
    assert quantity.json["summary"] == {
        "items": 1, "plants": 12, "wholesale": "35.88", "needs_match": 0,
    }
    assert client.patch(f"/order/item/{item_id}", json={"order_qty": "1.5"}).status_code == 400

    override = client.patch(f"/order/item/{item_id}", json={"price_override": "7.99"})
    assert override.status_code == 200
    assert override.json["final_price"] == "7.99"
    assert override.json["override_warning"] is True
    assert override.json["below_target"] is True

    refreshed = client.get(f"/order?vendor_id={vendor_id}")
    assert b'value="12"' in refreshed.data
    assert b'value="7.99"' in refreshed.data
    assert b"has-override" in refreshed.data
    assert b"below-target" in refreshed.data
    assert b"Use a whole dollar or a price ending in .95" in refreshed.data

    cleared = client.patch(f"/order/item/{item_id}", json={"price_override": ""})
    assert cleared.status_code == 200
    assert cleared.json["override_price"] == ""
    assert cleared.json["final_price"] == "10.95"
    assert cleared.json["override_warning"] is False

