"""Cart pricing for the bookshop example."""

from __future__ import annotations

from dataclasses import dataclass

MEMBER_DISCOUNT_PCT = 10
BULK_DISCOUNT_PCT = 15
BULK_THRESHOLD = 10


@dataclass(frozen=True)
class Line:
    sku: str
    unit_price_cents: int
    quantity: int


@dataclass(frozen=True)
class Customer:
    name: str
    is_member: bool = False


def subtotal(lines: list[Line]) -> int:
    return sum(line.unit_price_cents * line.quantity for line in lines)


def best_discount_pct(lines: list[Line], customer: Customer) -> int:
    candidates = [0]
    if customer.is_member:
        candidates.append(MEMBER_DISCOUNT_PCT)
    if sum(line.quantity for line in lines) >= BULK_THRESHOLD:
        candidates.append(BULK_DISCOUNT_PCT)
    return max(candidates)


def cart_total(lines: list[Line], customer: Customer) -> int:
    """Total in cents after the single best discount, rounded down."""
    gross = subtotal(lines)
    pct = best_discount_pct(lines, customer)
    return (gross * (100 - pct)) // 100
