"""Inventory matching logic and minimal Order confirmation routes."""

import re

from flask import Blueprint, redirect, url_for
from rapidfuzz.fuzz import ratio

import config
import db


matching_blueprint = Blueprint("matching", __name__)
MATCH_STATUSES = ("matched", "suggested", "linked", "new", "no_barcode")


def normalize_plant(description, size=""):
    """Normalize plant, cultivar, and size text for fuzzy comparison."""
    text = f"{description} {size}".lower().replace("®", " ").replace("™", " ").replace("©", " ")
    for pattern in config.PLANT_FILLER_REGEXES:
        text = re.sub(pattern, " ", text, flags=re.IGNORECASE)
    for synonym, replacement in sorted(
        config.SIZE_SYNONYMS.items(), key=lambda item: len(item[0]), reverse=True
    ):
        text = re.sub(
            rf"(?<![a-z0-9]){re.escape(synonym)}(?![a-z0-9])", replacement, text,
            flags=re.IGNORECASE,
        )
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return " ".join(text.split())


def extract_size(description):
    """Return recognizable size text embedded in an inventory description."""
    match = re.search(config.MATCH_SIZE_REGEX, description or "", re.IGNORECASE)
    return match.group(0) if match else ""


def build_inventory_index(connection):
    """Load active inventory once into exact-match dictionaries and genus buckets."""
    rows = connection.execute(
        """SELECT id, plu, barcode, description, vendor_part, retail_price
           FROM inventory WHERE archived = 0"""
    ).fetchall()
    barcode_map = {}
    vendor_part_map = {}
    genus_buckets = {}
    by_id = {}
    for row in rows:
        item = dict(row)
        item["normalized"] = normalize_plant(item["description"] or "")
        by_id[item["id"]] = item
        if item["barcode"]:
            barcode_map.setdefault(item["barcode"], item)
        if item["vendor_part"]:
            vendor_part_map.setdefault(item["vendor_part"], item)
        genus = item["normalized"].split(" ", 1)[0] if item["normalized"] else ""
        if genus:
            genus_buckets.setdefault(genus, []).append(item)
    return {
        "barcode": barcode_map,
        "vendor_part": vendor_part_map,
        "genus": genus_buckets,
        "by_id": by_id,
    }


def fuzzy_candidates(item, inventory_index):
    """Return the top three same-genus inventory candidates above the threshold."""
    query = normalize_plant(item["description"] or "", item["size"] or "")
    genus = query.split(" ", 1)[0] if query else ""
    scored = []
    for candidate in inventory_index["genus"].get(genus, []):
        score = round(ratio(query, candidate["normalized"]))
        if score >= config.FUZZY_THRESHOLD:
            scored.append((score, candidate))
    scored.sort(key=lambda result: (-result[0], result[1]["description"] or ""))
    return scored[:3]


def _default_status(item):
    """Return the unmatched status based on whether a vendor barcode exists."""
    return "new" if item["barcode"] else "no_barcode"


def run_vendor_matching(connection, vendor_id):
    """Match one vendor's items using cached active inventory indexes."""
    inventory_index = build_inventory_index(connection)
    items = connection.execute(
        "SELECT * FROM vendor_items WHERE vendor_id = ? ORDER BY source_row", (vendor_id,)
    ).fetchall()
    for row in items:
        item = dict(row)
        if (
            item["match_status"] in ("linked", "new")
            and item["inventory_id"] in inventory_index["by_id"]
        ):
            continue
        connection.execute(
            "DELETE FROM match_candidates WHERE vendor_item_id = ?", (item["id"],)
        )
        match = None
        if item["barcode"]:
            match = inventory_index["barcode"].get(item["barcode"])
        if not match and item["vendor_sku"]:
            match = inventory_index["vendor_part"].get(item["vendor_sku"])
        if match:
            connection.execute(
                "UPDATE vendor_items SET match_status = 'matched', inventory_id = ? WHERE id = ?",
                (match["id"], item["id"]),
            )
            continue
        candidates = fuzzy_candidates(item, inventory_index) if (item["order_qty"] or 0) > 0 else []
        if candidates:
            connection.execute(
                "UPDATE vendor_items SET match_status = 'suggested', inventory_id = NULL WHERE id = ?",
                (item["id"],),
            )
            connection.executemany(
                """INSERT INTO match_candidates (vendor_item_id, inventory_id, score, rank)
                   VALUES (?, ?, ?, ?)""",
                (
                    (item["id"], candidate["id"], score, rank)
                    for rank, (score, candidate) in enumerate(candidates, start=1)
                ),
            )
        else:
            connection.execute(
                "UPDATE vendor_items SET match_status = ?, inventory_id = NULL WHERE id = ?",
                (_default_status(item), item["id"]),
            )
    connection.commit()
    return status_counts(connection, vendor_id)


def status_counts(connection, vendor_id=None):
    """Return counts for each user-facing match status."""
    counts = {status: 0 for status in MATCH_STATUSES}
    sql = "SELECT match_status, COUNT(*) FROM vendor_items"
    params = ()
    if vendor_id is not None:
        sql += " WHERE vendor_id = ?"
        params = (vendor_id,)
    sql += " GROUP BY match_status"
    for status, count in connection.execute(sql, params).fetchall():
        if status in counts:
            counts[status] = count
    return counts


def _insert_app_inventory(connection, item, plu):
    """Insert one confirmed vendor barcode as app-created inventory."""
    cursor = connection.execute(
        """INSERT INTO inventory
           (plu, barcode, description, vendor, vendor_part, retail_price, archived, source)
           VALUES (?, ?, ?, ?, ?, '', 0, 'app')""",
        (plu, item["barcode"], item["description"], item["vendor_name"], item["vendor_sku"]),
    )
    return cursor.lastrowid


def confirm_candidate(connection, vendor_item_id, inventory_id):
    """Confirm a fuzzy candidate and link the vendor barcode to its PLU."""
    item = connection.execute(
        """SELECT vi.*, v.name AS vendor_name FROM vendor_items vi
           JOIN vendors v ON v.id = vi.vendor_id WHERE vi.id = ?""",
        (vendor_item_id,),
    ).fetchone()
    candidate = connection.execute(
        """SELECT i.* FROM match_candidates mc JOIN inventory i ON i.id = mc.inventory_id
           WHERE mc.vendor_item_id = ? AND mc.inventory_id = ? AND i.archived = 0""",
        (vendor_item_id, inventory_id),
    ).fetchone()
    if not item or not candidate or item["match_status"] != "suggested":
        raise ValueError("That match suggestion is no longer available.")
    app_inventory_id = (
        _insert_app_inventory(connection, dict(item), candidate["plu"])
        if item["barcode"] else candidate["id"]
    )
    connection.execute(
        "UPDATE vendor_items SET match_status = 'linked', inventory_id = ? WHERE id = ?",
        (app_inventory_id, vendor_item_id),
    )
    connection.commit()


def confirm_new(connection, vendor_item_id):
    """Confirm no fuzzy candidate and add ordered barcoded items to inventory."""
    item = connection.execute(
        """SELECT vi.*, v.name AS vendor_name FROM vendor_items vi
           JOIN vendors v ON v.id = vi.vendor_id WHERE vi.id = ?""",
        (vendor_item_id,),
    ).fetchone()
    if not item or item["match_status"] != "suggested":
        raise ValueError("That item is no longer waiting for confirmation.")
    status = "new" if item["barcode"] else "no_barcode"
    inventory_id = None
    if (item["order_qty"] or 0) > 0 and item["barcode"]:
        inventory_id = _insert_app_inventory(connection, dict(item), "")
    connection.execute(
        "UPDATE vendor_items SET match_status = ?, inventory_id = ? WHERE id = ?",
        (status, inventory_id, vendor_item_id),
    )
    connection.commit()


def undo_confirmation(connection, vendor_item_id):
    """Remove an app inventory row and restore the item's prior unresolved status."""
    item = connection.execute("SELECT * FROM vendor_items WHERE id = ?", (vendor_item_id,)).fetchone()
    if not item or item["match_status"] not in ("linked", "new"):
        raise ValueError("That confirmation cannot be undone.")
    if item["inventory_id"]:
        connection.execute(
            "DELETE FROM inventory WHERE id = ? AND source = 'app'", (item["inventory_id"],)
        )
    has_candidates = connection.execute(
        "SELECT 1 FROM match_candidates WHERE vendor_item_id = ? LIMIT 1", (vendor_item_id,)
    ).fetchone()
    status = "suggested" if has_candidates and (item["order_qty"] or 0) > 0 else _default_status(item)
    connection.execute(
        "UPDATE vendor_items SET match_status = ?, inventory_id = NULL WHERE id = ?",
        (status, vendor_item_id),
    )
    connection.commit()


def candidates_for_vendor(connection, vendor_id):
    """Return saved fuzzy candidates keyed by suggested vendor item id."""
    rows = connection.execute(
        """SELECT vi.id AS item_id, i.id AS inventory_id, i.description,
                  i.retail_price, i.barcode, i.plu,
                  mc.score, mc.rank
           FROM vendor_items vi JOIN match_candidates mc ON mc.vendor_item_id = vi.id
           JOIN inventory i ON i.id = mc.inventory_id
           WHERE vi.vendor_id = ? AND vi.match_status = 'suggested'
           ORDER BY vi.source_row, mc.rank""",
        (vendor_id,),
    ).fetchall()
    candidates = {}
    for row in rows:
        candidate = dict(row)
        candidate["size"] = extract_size(candidate["description"] or "")
        candidates.setdefault(str(row["item_id"]), []).append(candidate)
    return candidates


@matching_blueprint.post("/matching/run/<int:vendor_id>")
def run_matching_route(vendor_id):
    """Run matching for one imported vendor and return to Import."""
    counts = run_vendor_matching(db.get_db(), vendor_id)
    message = ", ".join(f"{status}: {counts[status]}" for status in MATCH_STATUSES)
    return redirect(url_for("importer.import_page", message=f"Matching complete. {message}"))


