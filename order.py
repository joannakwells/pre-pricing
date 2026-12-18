"""Order grid calculations, autosave routes, and match confirmation actions."""

from decimal import Decimal, InvalidOperation

from flask import Blueprint, jsonify, redirect, render_template, request, url_for

import config
import db
import matching
import pricing
from imports import decimal_text


order_blueprint = Blueprint("order", __name__)


def _vendors(connection):
    """Return vendors that currently have imported catalog items."""
    return connection.execute(
        """SELECT DISTINCT v.id, v.name FROM vendors v
           JOIN vendor_items vi ON vi.vendor_id = v.id
           WHERE v.name != ? ORDER BY v.name COLLATE NOCASE""",
        (config.INVENTORY_VENDOR_NAME,),
    ).fetchall()


def _vendor(connection, vendor_id):
    """Return one vendor and its current per-item pricing estimates."""
    return connection.execute("SELECT * FROM vendors WHERE id = ?", (vendor_id,)).fetchone()


def _price_settings(connection):
    """Return the target margin and numerically sorted rubric prices."""
    margin = Decimal(
        connection.execute(
            "SELECT value FROM settings WHERE key = 'target_margin'"
        ).fetchone()[0]
    )
    points = sorted(
        Decimal(row[0]) for row in connection.execute("SELECT price FROM price_points").fetchall()
    )
    return margin, points


def _override_warning(value):
    """Return whether an override is neither a whole dollar nor a .95 price."""
    if value is None:
        return False
    whole_dollar = value == value.to_integral_value()
    cents = value * 100
    ends_in_95 = cents == cents.to_integral_value() and int(cents) % 100 == 95
    return not (whole_dollar or ends_in_95)


def _calculate_item(item, vendor, target_margin, price_points):
    """Calculate all derived pricing fields for one vendor item."""
    each_cost = Decimal(item["each_cost"] or "0")
    landed = pricing.landed_cost(
        each_cost,
        vendor["freight_per_item"] or "0",
        vendor["prefee_per_item"] or "0",
        vendor["misc_per_item"] or "0",
    )
    try:
        calculated = pricing.calc_price(landed, target_margin, price_points)
        pricing_error = ""
    except ValueError as exc:
        calculated = None
        pricing_error = str(exc)
    override = Decimal(item["price_override"]) if item["price_override"] not in (None, "") else None
    final = pricing.final_price(calculated, override) if calculated is not None or override is not None else None
    margin = (final - landed) / final if final and final != 0 else None
    result = dict(item)
    result.update(
        {
            "each_cost_display": decimal_text(each_cost),
            "landed_cost": decimal_text(landed),
            "calculated_price": decimal_text(calculated) if calculated is not None else "",
            "override_price": decimal_text(override) if override is not None else "",
            "final_price": decimal_text(final) if final is not None else "",
            "margin_percent": format((margin * 100).quantize(Decimal("0.1")), "f") if margin is not None else "",
            "below_target": margin is not None and margin < target_margin,
            "override_warning": _override_warning(override),
            "pricing_error": pricing_error,
        }
    )
    return result


def _order_rows(connection, vendor_id):
    """Return every vendor item with freshly calculated pricing fields."""
    vendor = _vendor(connection, vendor_id)
    if not vendor:
        return None, []
    target_margin, price_points = _price_settings(connection)
    items = connection.execute(
        "SELECT * FROM vendor_items WHERE vendor_id = ? ORDER BY source_row", (vendor_id,)
    ).fetchall()
    return vendor, [
        _calculate_item(item, vendor, target_margin, price_points) for item in items
    ]


def _summary(rows):
    """Return order counts and Decimal wholesale total for the summary bar."""
    ordered = [row for row in rows if (row["order_qty"] or 0) > 0]
    wholesale = sum(
        (Decimal(row["each_cost"] or "0") * int(row["order_qty"] or 0) for row in rows),
        Decimal("0"),
    )
    return {
        "items": len(ordered),
        "plants": sum(int(row["order_qty"] or 0) for row in rows),
        "wholesale": format(wholesale.quantize(Decimal("0.01")), "f"),
        "needs_match": sum(row["match_status"] == "suggested" for row in rows),
    }


def _selected_vendor(vendors):
    """Return a valid selected vendor id from the query string or first option."""
    requested = request.args.get("vendor_id", type=int)
    ids = {vendor["id"] for vendor in vendors}
    if requested in ids:
        return requested
    return vendors[0]["id"] if vendors else None


@order_blueprint.get("/order")
def order_page():
    """Show one vendor's complete, scrollable order grid."""
    connection = db.get_db()
    vendors = _vendors(connection)
    vendor_id = _selected_vendor(vendors)
    vendor, rows = _order_rows(connection, vendor_id) if vendor_id else (None, [])
    return render_template(
        "order.html",
        title="Order",
        vendors=vendors,
        selected_vendor=vendor,
        rows=rows,
        summary=_summary(rows),
        candidates=matching.candidates_for_vendor(connection, vendor_id) if vendor_id else {},
        statuses=matching.MATCH_STATUSES,
        status_colors=config.MATCH_STATUS_COLORS,
    )


@order_blueprint.patch("/order/item/<int:item_id>")
def save_item(item_id):
    """Autosave order quantity or override price and return refreshed derived values."""
    payload = request.get_json(silent=True) or {}
    connection = db.get_db()
    item = connection.execute("SELECT * FROM vendor_items WHERE id = ?", (item_id,)).fetchone()
    if not item:
        return jsonify(error="Item not found."), 404
    try:
        if "order_qty" in payload:
            quantity = Decimal(str(payload["order_qty"] or "0"))
            if not quantity.is_finite() or quantity < 0 or quantity != quantity.to_integral_value():
                raise ValueError("Order quantity must be a non-negative whole number.")
            connection.execute(
                "UPDATE vendor_items SET order_qty = ? WHERE id = ?", (int(quantity), item_id)
            )
        if "price_override" in payload:
            raw_override = str(payload["price_override"] or "").strip()
            override = None if not raw_override else Decimal(raw_override)
            if override is not None and (not override.is_finite() or override <= 0):
                raise ValueError("Override price must be greater than zero.")
            connection.execute(
                "UPDATE vendor_items SET price_override = ? WHERE id = ?",
                (decimal_text(override) if override is not None else None, item_id),
            )
        connection.commit()
    except (InvalidOperation, ValueError) as exc:
        connection.rollback()
        return jsonify(error=str(exc) or "Enter a valid number."), 400
    item = connection.execute("SELECT * FROM vendor_items WHERE id = ?", (item_id,)).fetchone()
    vendor = _vendor(connection, item["vendor_id"])
    target_margin, price_points = _price_settings(connection)
    calculated = _calculate_item(item, vendor, target_margin, price_points)
    _, all_rows = _order_rows(connection, item["vendor_id"])
    return jsonify(
        saved=True,
        order_qty=item["order_qty"] or 0,
        override_price=calculated["override_price"],
        final_price=calculated["final_price"],
        margin_percent=calculated["margin_percent"],
        below_target=calculated["below_target"],
        override_warning=calculated["override_warning"],
        summary=_summary(all_rows),
    )


def _item_vendor(connection, item_id):
    """Return the owning vendor id for redirecting after a match action."""
    row = connection.execute("SELECT vendor_id FROM vendor_items WHERE id = ?", (item_id,)).fetchone()
    return row["vendor_id"] if row else None


@order_blueprint.post("/order/vendor/<int:vendor_id>/match")
def run_matching(vendor_id):
    """Run matching for the selected vendor and return to its grid."""
    matching.run_vendor_matching(db.get_db(), vendor_id)
    return redirect(url_for("order.order_page", vendor_id=vendor_id))


@order_blueprint.post("/order/<int:item_id>/candidate/<int:inventory_id>")
def choose_candidate(item_id, inventory_id):
    """Confirm one fuzzy inventory candidate from the grid picker."""
    connection = db.get_db()
    vendor_id = _item_vendor(connection, item_id)
    matching.confirm_candidate(connection, item_id, inventory_id)
    return redirect(url_for("order.order_page", vendor_id=vendor_id))


@order_blueprint.post("/order/<int:item_id>/new")
def choose_new(item_id):
    """Confirm that no fuzzy candidate is the ordered item."""
    connection = db.get_db()
    vendor_id = _item_vendor(connection, item_id)
    matching.confirm_new(connection, item_id)
    return redirect(url_for("order.order_page", vendor_id=vendor_id))


@order_blueprint.post("/order/<int:item_id>/undo")
def undo_item(item_id):
    """Undo a linked or confirmed-new choice from the order grid."""
    connection = db.get_db()
    vendor_id = _item_vendor(connection, item_id)
    matching.undo_confirmation(connection, item_id)
    return redirect(url_for("order.order_page", vendor_id=vendor_id))
