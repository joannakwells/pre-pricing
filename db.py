"""SQLite connection and schema helpers."""

import sqlite3
from datetime import datetime

from flask import current_app, g

import config


SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS price_points (
    price TEXT PRIMARY KEY
);

CREATE TABLE IF NOT EXISTS vendors (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    discount_pct TEXT,
    freight_per_item TEXT,
    prefee_per_item TEXT,
    misc_per_item TEXT,
    notes TEXT,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS column_maps (
    vendor_id INTEGER,
    sheet TEXT,
    header_row INTEGER,
    field TEXT,
    source_col TEXT,
    confirmed INTEGER,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS column_map_history (
    vendor_id INTEGER,
    sheet TEXT,
    header_row INTEGER,
    field TEXT,
    source_col TEXT,
    confirmed INTEGER,
    updated_at TEXT,
    changed_at TEXT
);

CREATE TABLE IF NOT EXISTS vendor_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    vendor_id INTEGER,
    source_row INTEGER,
    sheet TEXT,
    description TEXT,
    size TEXT,
    vendor_sku TEXT,
    barcode TEXT,
    each_cost TEXT,
    pack_qty INTEGER,
    order_qty INTEGER,
    price_override TEXT,
    match_status TEXT,
    inventory_id INTEGER,
    raw_json TEXT
);

CREATE TABLE IF NOT EXISTS vendor_uploads (
    vendor_id INTEGER PRIMARY KEY,
    upload_name TEXT NOT NULL,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS inventory (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    plu TEXT,
    barcode TEXT,
    description TEXT,
    vendor TEXT,
    vendor_part TEXT,
    retail_price TEXT,
    archived INTEGER,
    source TEXT CHECK (source IN ('upload', 'app'))
);

CREATE INDEX IF NOT EXISTS idx_inventory_barcode ON inventory (barcode);
CREATE INDEX IF NOT EXISTS idx_inventory_vendor_part ON inventory (vendor_part);

CREATE TABLE IF NOT EXISTS match_candidates (
    vendor_item_id INTEGER,
    inventory_id INTEGER,
    score INTEGER,
    rank INTEGER,
    PRIMARY KEY (vendor_item_id, inventory_id)
);

CREATE INDEX IF NOT EXISTS idx_match_candidates_item ON match_candidates (vendor_item_id);
"""


def get_db():
    """Return the request-scoped SQLite connection."""
    if "db" not in g:
        database_path = current_app.config["DATABASE_PATH"]
        database_path.parent.mkdir(parents=True, exist_ok=True)
        g.db = sqlite3.connect(database_path)
        g.db.row_factory = sqlite3.Row
    return g.db


def close_db(_error=None):
    """Close the request-scoped SQLite connection if it exists."""
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def create_tables():
    """Create tables and seed required settings and rubric prices."""
    connection = get_db()
    connection.executescript(SCHEMA)
    connection.executemany(
        "INSERT OR IGNORE INTO settings (key, value) VALUES (?, ?)",
        (
            ("target_margin", str(config.DEFAULT_TARGET_MARGIN)),
            ("year", str(config.DEFAULT_YEAR)),
            ("inventory_last_updated", ""),
        ),
    )
    existing_prices = connection.execute("SELECT COUNT(*) FROM price_points").fetchone()[0]
    if existing_prices == 0:
        connection.executemany(
            "INSERT INTO price_points (price) VALUES (?)",
            ((str(price),) for price in config.DEFAULT_PRICE_POINTS),
        )
    connection.commit()


def init_app(app):
    """Register database cleanup and create tables at startup."""
    app.teardown_appcontext(close_db)
    with app.app_context():
        create_tables()


def save_mapping(connection, vendor_id, sheet, header_row, mapping, fields=None):
    """Save a vendor mapping and archive the prior version when it changes."""
    current = connection.execute(
        "SELECT * FROM column_maps WHERE vendor_id = ? ORDER BY field", (vendor_id,)
    ).fetchall()
    fields = fields or config.IMPORT_FIELDS
    desired = sorted((field, mapping.get(field, "")) for field in fields)
    existing = sorted((row["field"], row["source_col"]) for row in current)
    same_layout = current and all(
        row["sheet"] == sheet and row["header_row"] == header_row for row in current
    )
    if existing == desired and same_layout:
        return False
    changed_at = datetime.now().isoformat(timespec="microseconds")
    for row in current:
        connection.execute(
            """INSERT INTO column_map_history
               (vendor_id, sheet, header_row, field, source_col, confirmed, updated_at, changed_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (*tuple(row), changed_at),
        )
    connection.execute("DELETE FROM column_maps WHERE vendor_id = ?", (vendor_id,))
    updated_at = datetime.now().isoformat(timespec="seconds")
    connection.executemany(
        """INSERT INTO column_maps
           (vendor_id, sheet, header_row, field, source_col, confirmed, updated_at)
           VALUES (?, ?, ?, ?, ?, 1, ?)""",
        ((vendor_id, sheet, header_row, field, column, updated_at) for field, column in desired),
    )
    connection.commit()
    return True


def undo_mapping(connection, vendor_id):
    """Restore and consume the most recent archived mapping version."""
    latest = connection.execute(
        "SELECT MAX(changed_at) FROM column_map_history WHERE vendor_id = ?", (vendor_id,)
    ).fetchone()[0]
    if not latest:
        return False
    rows = connection.execute(
        """SELECT vendor_id, sheet, header_row, field, source_col, confirmed, updated_at
           FROM column_map_history WHERE vendor_id = ? AND changed_at = ?""",
        (vendor_id, latest),
    ).fetchall()
    connection.execute("DELETE FROM column_maps WHERE vendor_id = ?", (vendor_id,))
    connection.executemany(
        """INSERT INTO column_maps
           (vendor_id, sheet, header_row, field, source_col, confirmed, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (tuple(row) for row in rows),
    )
    connection.execute(
        "DELETE FROM column_map_history WHERE vendor_id = ? AND changed_at = ?",
        (vendor_id, latest),
    )
    connection.commit()
    return True

