<!-- lensmd cache for examples/bookshop/pricing.lens.md: agent-generated hints, rewritten by `lensmd check --write-cache`. Not a source of claims; edit the lens instead. -->

# Notes for pricing.lens.md

In-scope file: `examples/bookshop/pricing.py` only (43 lines). `test_pricing.py` is excluded, and `inventory/stock.py` is in a subfolder, so `*.py` does not match it. stock.py handles stock quantities only, with no money.

## Where each claim is implemented
- **Money is integer cents:** `Line.unit_price_cents: int` (frozen dataclass). `subtotal()` (line 25) returns `sum(price*qty)`, which is int. `cart_total()` (line 38) returns `(gross * (100 - pct)) // 100`, also int. Quick check: grep for `float`, a single `/`, `round(`, `Decimal` and `math.`. None were present as of 2026-11-18.
- **Member discount 10%:** `MEMBER_DISCOUNT_PCT = 10` (line 7), appended in `best_discount_pct` (lines 31-32) when `customer.is_member` is true.
- **Bulk discount 15% from 10 items, summing quantities:** `BULK_DISCOUNT_PCT = 15` and `BULK_THRESHOLD = 10` (lines 8-9). The test at line 33 is `sum(line.quantity for line in lines) >= BULK_THRESHOLD`. Watch for regressions to `len(lines)` or to `>`.
- **Exactly two discounts:** `candidates = [0]` plus at most two appends (lines 30-34). Any new append breaks the claim.
- **No stacking:** `return max(candidates)` (line 35). A single percentage is applied once in `cart_total` (line 42).
- **Rounding down:** integer `//` at line 42. Floor gives the lowest cent, so the customer always pays the smaller amount. For negative totals, floor makes the credit larger, which still favours the customer.
- **Purity:** `cart_total` calls `subtotal` and `best_discount_pct`. None of them write anything. `candidates` is a local list. `Line` and `Customer` are `frozen=True`. The only module-level names used are int constants. Watch for new module-level dicts, lists or caches, attribute assignment, or `object.__setattr__`.

## Tricky spots
- Type hints don't stop floats at runtime. The claim is about what the code does, so check the code, not the callers.
- Nothing validates non-negative prices or quantities. A negative quantity could lower the bulk-count sum. This is not a lens claim today.
- The lens says "this folder", but the scope is non-recursive. If money code is ever added under a subfolder (e.g. `inventory/`), decide whether the lens should cover it.
