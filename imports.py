"""Spreadsheet parsing helpers for rubric and vendor imports."""

import re
from decimal import Decimal, InvalidOperation
from pathlib import Path

import pandas as pd


BLANK_VALUES = {"", "n/a", "na", "none", "nan"}


def decimal_text(value):
    """Return a plain, normalized string for a Decimal-compatible value."""
    decimal = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    text = format(decimal, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _read_upload(upload):
    """Read a CSV or XLSX upload as text without treating the first row as headers."""
    suffix = Path(upload.filename or "").suffix.lower()
    if suffix == ".csv":
        return pd.read_csv(upload, header=None, dtype=str, keep_default_na=False)
    if suffix == ".xlsx":
        return pd.read_excel(upload, header=None, dtype=str, keep_default_na=False)
    raise ValueError("Upload a CSV or XLSX file.")


def parse_price_upload(upload):
    """Return sorted, unique Decimal prices from a one-column upload."""
    frame = _read_upload(upload)
    if frame.shape[1] != 1:
        raise ValueError("The rubric file must contain exactly one column.")
    prices = []
    for index, raw_value in enumerate(frame.iloc[:, 0].tolist()):
        value = str(raw_value).strip().replace("$", "").replace(",", "")
        if not value:
            continue
        try:
            price = Decimal(value)
        except InvalidOperation:
            if index == 0:
                continue
            raise ValueError(f"Invalid price: {raw_value}") from None
        if price < 0:
            raise ValueError("Prices cannot be negative.")
        prices.append(price)
    if not prices:
        raise ValueError("The rubric file did not contain any prices.")
    return sorted(set(prices))


def _blank_or_zero(value):
    """Return zero for blank markers or a cleaned Decimal otherwise."""
    text = str(value).strip()
    if text.lower() in BLANK_VALUES:
        return Decimal("0")
    cleaned = text.replace("$", "").replace(",", "")
    try:
        return Decimal(cleaned)
    except InvalidOperation:
        match = re.search(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)", cleaned)
        if not match:
            return Decimal("0")
        return Decimal(match.group())


def _discount(value):
    """Convert decimal or written-percent discounts to a decimal fraction."""
    text = str(value).strip()
    if text.lower() in BLANK_VALUES:
        return Decimal("0")
    amount = _blank_or_zero(text)
    if "%" in text or amount > 1:
        amount /= Decimal("100")
    return amount


def _column(frame, wanted):
    """Return the actual column name matching a case-insensitive requested name."""
    columns = {str(column).strip().lower(): column for column in frame.columns}
    if wanted.lower() not in columns:
        raise ValueError(f"Missing column: {wanted}")
    return columns[wanted.lower()]


def parse_freight_workbook(upload):
    """Return normalized vendor rows and warnings from a freight workbook."""
    frame = pd.read_excel(upload, dtype=str, keep_default_na=False)
    supplier_col = _column(frame, "Supplier")
    discount_col = _column(frame, "discount")
    prefee_col = _column(frame, "Pre-pricing fee per Item")
    freight_col = _column(frame, "freight charge")
    freight_note_col = _column(frame, "Freight Charge Note")
    comments_col = _column(frame, "comments")
    rows = []
    for _, source in frame.iterrows():
        name = str(source[supplier_col]).strip()
        if not name:
            continue
        freight = _blank_or_zero(source[freight_col])
        warning = ""
        if freight >= 50:
            freight = Decimal("0")
            warning = "flat fee: enter a per-item estimate"
        notes = [str(source[column]).strip() for column in (freight_note_col, comments_col)]
        notes = [note for note in notes if note and note.lower() not in BLANK_VALUES]
        if warning:
            notes.append(warning)
        discount = _discount(source[discount_col])
        rows.append(
            {
                "name": name,
                "discount_pct": decimal_text(discount),
                "discount_percent": decimal_text(discount * 100),
                "freight_per_item": decimal_text(freight),
                "prefee_per_item": decimal_text(_blank_or_zero(source[prefee_col])),
                "notes": "; ".join(dict.fromkeys(notes)),
                "warning": warning,
            }
        )
    return rows

