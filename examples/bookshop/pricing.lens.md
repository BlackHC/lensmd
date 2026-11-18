---
title: Pricing rules
scope: ["*.py"]
exclude: ["test_*.py"]
---

# Pricing rules

Why this lens exists: pricing bugs are silent and expensive. These are the
rules finance signed off on (2026-10). Change the rules here first, then the
code.

## Money

- All money is represented as integer cents (`int`). No function in this folder
  accepts, stores or returns money as `float`, and no float arithmetic is used on
  money values.

## Discounts

- There are exactly two discounts:
  - **Member discount:** 10% for customers with `is_member=True`.
  - **Bulk discount:** 15% when the cart contains 10 or more items in total
    (summing quantities, not distinct lines).
- Discounts never stack: when several apply, only the single largest one is used.
- The discounted total is rounded **down** to a whole cent, so rounding always
  favours the customer.

## Purity

- `cart_total` is a pure function: it does not mutate the cart, its lines or the
  customer, and it does not read global or module-level mutable state.
