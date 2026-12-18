"""Vendor spreadsheet detection, mapping, and item import helpers."""

import json
import math
import numbers
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pandas as pd
from rapidfuzz.fuzz import ratio

import config
from imports import decimal_text

def saved_upload_path(upload_name):
    """Return a validated path inside the shared uploads directory."""
    path = config.DATA_DIR / "uploads" / Path(upload_name).name
    if path.name != upload_name or not path.is_file():
        raise ValueError("The saved upload could not be found. Upload the file again.")
    return path

def list_sheets(path):
    """Return selectable sheet names for a vendor upload."""
    if Path(path).suffix.lower() == ".csv":
        return ["CSV"]
    return pd.ExcelFile(path).sheet_names

def read_sheet(path, sheet):
    """Read every cell as text and record true whole-number Excel cells."""
    if Path(path).suffix.lower() == ".csv":
        frame = pd.read_csv(path, header=None, dtype=str, keep_default_na=False)
        return frame, {}
    frame = pd.read_excel(path, sheet_name=sheet, header=None, dtype=str, keep_default_na=False)
    raw = pd.read_excel(path, sheet_name=sheet, header=None, keep_default_na=False)
    whole_numbers = {}
    for row_index in range(raw.shape[0]):
        for column_index in range(raw.shape[1]):
            value = raw.iat[row_index, column_index]
            if isinstance(value, bool) or not isinstance(value, numbers.Real):
                continue
            if math.isfinite(float(value)) and float(value).is_integer():
                whole_numbers[(row_index, column_index)] = str(int(value))
    return frame, whole_numbers

def column_letter(index):
    """Convert a zero-based column index to an Excel-style letter."""
    letters = ""
    index += 1
    while index:
        index, remainder = divmod(index - 1, 26)
        letters = chr(65 + remainder) + letters
    return letters

def column_index(letter):
    """Convert an Excel-style column letter to a zero-based index."""
    index = 0
    for character in letter.upper():
        if not character.isalpha():
            raise ValueError(f"Invalid column: {letter}")
        index = index * 26 + ord(character) - 64
    return index - 1

def _normalize_header(value):
    """Normalize header text for case-insensitive synonym comparison."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(value).lower()).split())

def header_score(header, field, synonyms=None):
    """Score a header against one field's configured synonyms from zero to one."""
    normalized = _normalize_header(header)
    if not normalized:
        return 0.0
    best = 0.0
    synonyms = synonyms or config.COLUMN_SYNONYMS
    for synonym in synonyms[field]:
        synonym = _normalize_header(synonym)
        if normalized == synonym:
            score = 1.0
        elif synonym in normalized or normalized in synonym:
            score = 0.8
        else:
            score = ratio(normalized, synonym) / 100
        best = max(best, score)
    return best

def find_header_row(frame, fields=None, synonyms=None):
    """Return the one-based row with the strongest synonym matches."""
    fields = fields or config.IMPORT_FIELDS
    best_row = 0
    best_rank = (-1, -1.0)
    for row_index in range(min(config.HEADER_SCAN_ROWS, len(frame))):
        scores = []
        for value in frame.iloc[row_index].tolist():
            scores.append(max(header_score(value, field, synonyms) for field in fields))
        matched = [score for score in scores if score >= config.HEADER_MATCH_MIN_SCORE]
        rank = (len(matched), sum(matched))
        if rank > best_rank:
            best_row, best_rank = row_index, rank
    return best_row + 1

def _numeric(value):
    """Return a Decimal for ordinary price text or None when it is not numeric."""
    text = str(value).strip().replace("$", "").replace(",", "")
    if not text:
        return None
    try:
        value = Decimal(text)
        return value if value.is_finite() else None
    except InvalidOperation:
        return None

def _content_looks_right(frame, header_row, column, field):
    """Check barcode and cost samples against their expected content types."""
    values = [str(value) for value in frame.iloc[header_row:, column].tolist()]
    values = [value for value in values if value.strip()][:50]
    if not values:
        return field not in ("barcode", "cost")
    if field == "barcode":
        valid = sum(bool(re.fullmatch(config.VALID_BARCODE_REGEX, value)) for value in values)
        return valid / len(values) >= config.CONTENT_MATCH_RATIO
    if field in ("cost", "retail_price"):
        valid = sum(_numeric(value) is not None for value in values)
        return valid / len(values) >= config.CONTENT_MATCH_RATIO
    return True

def suggest_mapping(frame, header_row, saved=None, chosen=None, fields=None,
                    required_fields=None, synonyms=None):
    """Return selected columns, confidence scores, and confirmation flags."""
    saved = saved or {}
    chosen = chosen or {}
    fields = fields or config.IMPORT_FIELDS
    required_fields = required_fields or config.REQUIRED_IMPORT_FIELDS
    suggestions = {}
    for field in fields:
        scores = [
            header_score(frame.iat[header_row - 1, index], field, synonyms)
            for index in range(frame.shape[1])
        ]
        best_index = max(range(len(scores)), key=scores.__getitem__) if scores else 0
        selected = chosen.get(field) if field in chosen else None
        was_chosen = field in chosen
        was_saved = False
        if selected is None and field in saved:
            selected, was_saved = saved[field], True
            try:
                saved_index = column_index(selected)
                if saved_index < frame.shape[1]:
                    best_index = saved_index
                else:
                    selected, was_saved = None, False
            except ValueError:
                if selected:
                    selected, was_saved = None, False
        if selected is None and scores:
            best_score = scores[best_index]
            if field in required_fields or best_score >= config.HEADER_MATCH_MIN_SCORE:
                selected = column_letter(best_index)
            else:
                selected = ""
        selected_index = column_index(selected) if selected else best_index
        score = scores[selected_index] if selected and selected_index < len(scores) else 0.0
        content_ok = not selected or _content_looks_right(frame, header_row, selected_index, field)
        auto_selected = bool(selected) and score >= config.AUTO_MAP_SCORE and content_ok
        suggestions[field] = {
            "column": selected or "",
            "score": score,
            "content_ok": content_ok,
            "needs_confirm": not (was_saved or was_chosen or auto_selected),
            "saved": was_saved,
        }
    return suggestions

def column_options(frame, header_row):
    """Return labeled columns with three representative data values each."""
    options = []
    for index in range(frame.shape[1]):
        header = str(frame.iat[header_row - 1, index])
        samples = [str(value) for value in frame.iloc[header_row:, index] if str(value).strip()][:3]
        options.append({"column": column_letter(index), "header": header or "(blank)",
                        "samples": samples})
    return options

def is_bad_barcode(value):
    """Return whether a nonblank barcode violates the required digit format."""
    return bool(value) and not bool(re.fullmatch(config.VALID_BARCODE_REGEX, value))

def normalize_vendor_barcode(value):
    """Remove punctuation and spaces that vendors include inside barcodes."""
    return re.sub(config.VENDOR_BARCODE_IGNORED_REGEX, "", value)

def cell_text(frame, whole_numbers, row, column, barcode=False):
    """Return original cell text, normalizing only true whole-number barcodes."""
    if barcode and (row, column) in whole_numbers:
        return whole_numbers[(row, column)]
    return str(frame.iat[row, column])

def _pack_count(size, raw_pack, has_pack_column):
    """Return the explicit pack count or a tray count parsed from size text."""
    if has_pack_column:
        pack = _numeric(raw_pack)
        if pack and pack > 0 and pack == pack.to_integral_value():
            return int(pack)
        return 1
    match = re.search(config.PACK_COUNT_REGEX, size, re.IGNORECASE)
    return int(match.group(1)) if match else 1

def mapped_items(frame, whole_numbers, sheet, header_row, mapping):
    """Return valid item rows parsed with the selected field mapping."""
    if not all(mapping.get(field) for field in config.REQUIRED_IMPORT_FIELDS):
        raise ValueError("Description and cost columns are required.")
    indexes = {
        field: column_index(letter) for field, letter in mapping.items() if letter
    }
    items = []
    for row_index in range(header_row, len(frame)):
        description = cell_text(frame, whole_numbers, row_index, indexes["description"])
        cost = _numeric(cell_text(frame, whole_numbers, row_index, indexes["cost"]))
        if not description.strip() or cost is None:
            continue
        size = cell_text(frame, whole_numbers, row_index, indexes["size"]) if "size" in indexes else ""
        barcode = (
            cell_text(frame, whole_numbers, row_index, indexes["barcode"], barcode=True)
            if "barcode" in indexes else ""
        )
        barcode = normalize_vendor_barcode(barcode)
        vendor_sku = (
            cell_text(frame, whole_numbers, row_index, indexes["vendor_sku"])
            if "vendor_sku" in indexes else ""
        )
        raw_pack = (
            cell_text(frame, whole_numbers, row_index, indexes["pack_qty"])
            if "pack_qty" in indexes else ""
        )
        pack_qty = _pack_count(size, raw_pack, "pack_qty" in indexes)
        raw = {column_letter(index): str(frame.iat[row_index, index]) for index in range(frame.shape[1])}
        items.append(
            {
                "source_row": row_index + 1,
                "sheet": sheet,
                "description": description,
                "size": size,
                "vendor_sku": vendor_sku,
                "barcode": barcode,
                "each_cost": decimal_text(cost / pack_qty),
                "pack_qty": pack_qty,
                "bad_barcode": is_bad_barcode(barcode),
                "raw_json": json.dumps(raw, ensure_ascii=False),
            }
        )
    return items

def _existing_item(connection, vendor_id, item):
    """Find an existing item by barcode, SKU, then description and size."""
    checks = []
    if item["barcode"]:
        checks.append(("barcode = ?", (item["barcode"],)))
    if item["vendor_sku"]:
        checks.append(("vendor_sku = ?", (item["vendor_sku"],)))
    checks.append(("description = ? AND size = ?", (item["description"], item["size"])))
    for where, values in checks:
        row = connection.execute(
            f"SELECT id FROM vendor_items WHERE vendor_id = ? AND {where} LIMIT 1",
            (vendor_id, *values),
        ).fetchone()
        if row:
            return row["id"]
    return None

def upsert_items(connection, vendor_id, items):
    """Insert or update imported items while preserving order fields."""
    inserted = updated = 0
    for item in items:
        item_id = _existing_item(connection, vendor_id, item)
        values = (
            item["source_row"], item["sheet"], item["description"], item["size"],
            item["vendor_sku"], item["barcode"], item["each_cost"], item["pack_qty"],
            "unmatched", item["raw_json"],
        )
        if item_id:
            connection.execute(
                """UPDATE vendor_items SET source_row = ?, sheet = ?, description = ?,
                   size = ?, vendor_sku = ?, barcode = ?, each_cost = ?, pack_qty = ?,
                   raw_json = ? WHERE id = ?""",
                (*values[:8], values[9], item_id),
            )
            updated += 1
        else:
            connection.execute(
                """INSERT INTO vendor_items
                   (vendor_id, source_row, sheet, description, size, vendor_sku, barcode,
                    each_cost, pack_qty, order_qty, price_override, match_status, raw_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?)""",
                (vendor_id, *values),
            )
            inserted += 1
    connection.commit()
    return inserted, updated


