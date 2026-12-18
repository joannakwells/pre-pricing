"""Application configuration values."""

import os
from datetime import datetime
from decimal import Decimal
from pathlib import Path


DATA_DIR = Path(os.environ.get("DATA_DIR", "./data"))
DATABASE_PATH = DATA_DIR / "prepricing.db"
DEFAULT_TARGET_MARGIN = Decimal("0.60")
DEFAULT_YEAR = datetime.now().year


def build_default_price_points():
    """Build the editable retail-price rubric used on first run."""
    points = [
        "2.95", "3.95", "5.95", "7.95", "10.95", "12.95", "15.95", "17.95",
        "22", "27", "32", "37", "42", "57", "62", "67", "72", "77", "82",
        "87", "112", "117", "122", "127", "132", "137", "142", "157", "162",
        "177", "182", "187", "212", "217", "227", "232", "237",
    ]
    points.extend(str(price) for price in range(242, 2001, 5))
    return tuple(Decimal(price) for price in points)


DEFAULT_PRICE_POINTS = build_default_price_points()

IMPORT_FIELDS = ("description", "size", "barcode", "vendor_sku", "cost", "pack_qty")
REQUIRED_IMPORT_FIELDS = ("description", "cost")
COLUMN_SYNONYMS = {
    "description": ("itemdesc", "description", "product", "product name", "name"),
    "size": ("size", "container size", "pot size"),
    "barcode": ("upc", "barcode", "gtin"),
    "vendor_sku": ("sku", "item no", "item number", "product code", "item #"),
    "cost": ("wholesale", "cost", "list price", "price", "6+ price", "each cost"),
    "pack_qty": ("pack qty", "pack quantity", "tray count", "pack count"),
}
HEADER_SCAN_ROWS = 30
HEADER_MATCH_MIN_SCORE = 0.60
AUTO_MAP_SCORE = 0.90
CONTENT_MATCH_RATIO = 0.60
PACK_COUNT_REGEX = r"\((\d+)\s*/\s*tray\)"
VALID_BARCODE_REGEX = r"\d{8,14}"
VENDOR_BARCODE_IGNORED_REGEX = r"[^0-9A-Za-z]"
ALLOWED_VENDOR_EXTENSIONS = (".xlsx", ".xls", ".csv")
INVENTORY_VENDOR_NAME = "__inventory__"
INVENTORY_FIELDS = (
    "barcode", "plu", "description", "vendor", "vendor_part", "retail_price", "archived",
)
REQUIRED_INVENTORY_FIELDS = ("description",)
INVENTORY_COLUMN_SYNONYMS = {
    "barcode": ("barcode", "upc", "gtin"),
    "plu": ("plu", "item number", "item no", "item #"),
    "description": ("description", "item description", "product", "name"),
    "vendor": ("vendor", "supplier"),
    "vendor_part": ("vendor part #", "vendor part", "vendor sku", "supplier part", "sku"),
    "retail_price": ("retail price", "retail", "price"),
    "archived": ("archived", "archive", "inactive"),
}
FUZZY_THRESHOLD = 85
SIZE_SYNONYMS = {
    "1 gallon": "size1", "1 gal": "size1", "1g": "size1", "#1": "size1",
    "1 quart": "sizeqt", "1 qt": "sizeqt", "1q": "sizeqt", "qt": "sizeqt",
    "3 gallon": "size3", "3 gal": "size3", "3g": "size3", "#3": "size3",
}
PLANT_FILLER_REGEXES = (r"\bpp\s*\d+\b", r"\bppaf\b")
MATCH_SIZE_REGEX = r"(?:#\s*\d+|\d+\s*(?:g|gal|gallon|q|qt|quart)\b)"
MATCH_STATUS_COLORS = {
    "linked": "#fff3cd",
    "new": "#d9edf7",
    "no_barcode": "#f8d7da",
}


