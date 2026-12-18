"""Inventory row parsing and bulk replacement helpers."""

from datetime import datetime

import config
import importer


def archived_value(value):
    """Convert common archived markers to SQLite zero or one."""
    return 1 if str(value).strip().lower() in {"1", "true", "yes", "y"} else 0


def mapped_rows(frame, whole_numbers, header_row, mapping):
    """Return inventory tuples from mapped nonblank source rows."""
    if not mapping.get("description"):
        raise ValueError("Description column is required.")
    indexes = {
        field: importer.column_index(column)
        for field, column in mapping.items() if column
    }
    rows = []
    for row_index in range(header_row, len(frame)):
        values = {}
        for field in config.INVENTORY_FIELDS:
            if field not in indexes:
                values[field] = ""
                continue
            values[field] = importer.cell_text(
                frame, whole_numbers, row_index, indexes[field], barcode=field == "barcode"
            )
        if not any(str(value).strip() for value in values.values()):
            continue
        rows.append(
            (
                values["plu"], values["barcode"], values["description"], values["vendor"],
                values["vendor_part"], values["retail_price"],
                archived_value(values["archived"]), "upload",
            )
        )
    return rows


def replace_inventory(connection, rows):
    """Replace uploaded inventory in one transaction while retaining unmatched app rows."""
    old_uploads = connection.execute(
        "SELECT COUNT(*) FROM inventory WHERE source = 'upload'"
    ).fetchone()[0]
    app_before = connection.execute(
        "SELECT COUNT(*) FROM inventory WHERE source = 'app'"
    ).fetchone()[0]
    barcodes = {(row[1],) for row in rows if row[1]}
    connection.execute("DROP TABLE IF EXISTS temp.incoming_inventory_barcodes")
    connection.execute(
        "CREATE TEMP TABLE incoming_inventory_barcodes (barcode TEXT PRIMARY KEY)"
    )
    connection.executemany(
        "INSERT INTO incoming_inventory_barcodes (barcode) VALUES (?)", barcodes
    )
    connection.execute(
        """DELETE FROM inventory WHERE source = 'app' AND barcode IN
           (SELECT barcode FROM incoming_inventory_barcodes)"""
    )
    app_kept = connection.execute(
        "SELECT COUNT(*) FROM inventory WHERE source = 'app'"
    ).fetchone()[0]
    connection.execute("DELETE FROM inventory WHERE source = 'upload'")
    connection.executemany(
        """INSERT INTO inventory
           (plu, barcode, description, vendor, vendor_part, retail_price, archived, source)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        rows,
    )
    updated_at = datetime.now().astimezone().isoformat(timespec="microseconds")
    connection.execute(
        "UPDATE settings SET value = ? WHERE key = 'inventory_last_updated'", (updated_at,)
    )
    connection.commit()
    return {"added": len(rows), "removed": old_uploads + app_before - app_kept, "kept": app_kept}

