"""Tests for pure pricing calculations."""

from decimal import Decimal

import config
from pricing import calc_price, final_price, landed_cost, unit_cost


POINTS = config.DEFAULT_PRICE_POINTS
MARGIN = Decimal("0.60")


def test_small_plant_price():
    """Price a low-cost plant at the next rubric point."""
    landed = landed_cost("2.99", "0.14", "0.23", "0")
    assert landed == Decimal("3.36")
    assert calc_price(landed, MARGIN, POINTS) == Decimal("10.95")


def test_midrange_plant_price():
    """Price a midrange plant at a whole-dollar rubric point."""
    landed = landed_cost("10.35", "0.13", "0.19", "0")
    assert landed == Decimal("10.67")
    assert calc_price(landed, MARGIN, POINTS) == Decimal("27")


def test_high_cost_plant_price():
    """Price a high-cost plant at the next available rubric point."""
    landed = landed_cost("20.95", "0.13", "0.19", "0")
    assert landed == Decimal("21.27")
    assert calc_price(landed, MARGIN, POINTS) == Decimal("57")


def test_price_below_lowest_point():
    """Use the lowest rubric point when the minimum price is lower."""
    landed = landed_cost("0.50", "0", "0", "0")
    assert calc_price(landed, MARGIN, POINTS) == Decimal("2.95")


def test_discounted_unit_cost():
    """Apply a decimal discount to the original each cost."""
    assert unit_cost("5.99", "0.10") == Decimal("5.391")


def test_blank_discount_and_override():
    """Handle blank discounts and explicit price overrides."""
    assert unit_cost("5.99", "") is None
    assert final_price("10.95", "12.95") == Decimal("12.95")
    assert final_price("10.95", "") == Decimal("10.95")

