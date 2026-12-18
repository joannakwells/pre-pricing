"""Pure Decimal-based pricing calculations."""

from decimal import Decimal


def _decimal(value, blank="0"):
    """Convert a value to Decimal without passing through float arithmetic."""
    if value is None or str(value).strip() == "":
        value = blank
    return value if isinstance(value, Decimal) else Decimal(str(value).strip())


def landed_cost(each_cost, freight, prefee, misc):
    """Return wholesale cost plus all per-item estimated fees."""
    return sum((_decimal(value) for value in (each_cost, freight, prefee, misc)), Decimal("0"))


def calc_price(landed, target_margin, price_points):
    """Return the smallest rubric price that meets the target margin."""
    landed = _decimal(landed)
    target_margin = _decimal(target_margin)
    if target_margin < 0 or target_margin >= 1:
        raise ValueError("Target margin must be at least 0 and less than 1.")
    minimum_price = landed / (Decimal("1") - target_margin)
    for price in price_points:
        price = _decimal(price)
        if price >= minimum_price:
            return price
    raise ValueError("The minimum price is above the highest rubric price.")


def unit_cost(each_cost, discount_pct):
    """Return discounted unit cost, or None when no discount applies."""
    if discount_pct is None or str(discount_pct).strip() == "":
        return None
    discount = _decimal(discount_pct)
    if discount == 0:
        return None
    return _decimal(each_cost) * (Decimal("1") - discount)


def final_price(calculated, override):
    """Return the override when supplied, otherwise the calculated price."""
    if override is not None and str(override).strip() != "":
        return _decimal(override)
    return _decimal(calculated)

