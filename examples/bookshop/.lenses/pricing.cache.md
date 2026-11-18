# Notes for pricing.lens.md

In-scope file: `examples/bookshop/pricing.py` only. `test_pricing.py` is excluded, and `inventory/stock.py` is in a subfolder, so `*.py` does not match it. stock.py handles stock quantities only, with no money.

## Where each claim is implemented
- **Money is integer cents:** `Line.unit_price_cents: int` (frozen dataclass). `subtotal()` returns `sum(price*qty)`, which is int. `cart_total()` returns `(gross * (100 - pct)) // 100`, also int. Quick check: grep for `float`, a single `/`, `round(`, `Decimal` and `math.`. None were present as of 2026-11-18.
- **Member discount 10%:** `MEMBER_DISCOUNT_PCT = 10`, appended in `best_discount_pct` when `customer.is_member` is true.
- **Bulk discount 15% from 10 items, summing quantities:** `BULK_DISCOUNT_PCT = 15` and `BULK_THRESHOLD = 10`. The test in `best_discount_pct` (line ~33) is `sum(line.quantity for line in lines) >= BULK_THRESHOLD`. Watch for regressions to `len(lines)` or to `>`.
- **Exactly two discounts:** `candidates = [0]` plus at most two appends. Any new append breaks the claim.
- **No stacking:** `return max(candidates)`. A single percentage is applied once in `cart_total`.
- **Rounding down:** integer `//` in `cart_total`. Floor gives the lowest cent, so the customer always pays the smaller amount. This also holds for negative totals: a credit gets floored to a larger credit, which still favours the customer.
- **Purity:** `cart_total` calls `subtotal` and `best_discount_pct`. None of them write anything. `candidates` is a local list. The dataclasses are frozen. The module-level names used are int constants only. Watch for new module-level dicts, lists or caches, attribute assignment, or `object.__setattr__`.

## Tricky spots
- Type hints don't stop floats at runtime. The claim is about what the code does, so check the code, not the callers.
- Nothing validates non-negative prices or quantities. A negative quantity could lower the bulk-count sum. This is not a lens claim today.
- The lens says "this folder", but the scope is non-recursive. If money code is ever added under a subfolder, decide whether the lens should cover it.
