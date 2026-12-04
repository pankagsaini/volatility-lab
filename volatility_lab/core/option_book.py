"""Shared top-of-book checks for pricing, simulated fills and archive verification."""
import math


def book_issue(bid, ask, bid_qty, ask_qty):
    def positive(value):
        try:
            return not isinstance(value, bool) and math.isfinite(float(value)) and float(value) > 0
        except (ValueError, TypeError, OverflowError):
            return False

    if not positive(bid) or not positive(ask):
        return "missing_or_empty_depth"
    if float(bid) > float(ask):
        return "crossed_book"
    if float(bid) == float(ask):
        return "locked_book"
    if not positive(bid_qty) or not positive(ask_qty):
        return "zero_depth_quantity"
    return None
