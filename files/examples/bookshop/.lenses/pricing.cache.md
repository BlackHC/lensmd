<!-- lensmd cache for examples/bookshop/pricing.lens.md @ 30d441788fa8: agent-generated hints, rewritten by `lensmd check`. Not a source of claims; edit the lens instead. -->

# Cache for pricing.lens.md

All in-scope code is in examples/bookshop/pricing.py (42 lines). test_pricing.py is excluded by the `test_*.py` pattern. The folder also has a subfolder, inventory/ (stock.py and stock.lens.md), which has its own lens. The harness lists only pricing.py as in scope.

## Claim map
- Money is integer cents:
  - `Line.unit_price_cents: int` and `Line.quantity: int`.
  - `subtotal` (line 25), `best_discount_pct` (line 29) and `cart_total` (line 38) all use int arithmetic.
  - Check by grepping for `float`, `/` (true division), `round(` and float literals. There were none.
- Discounts:
  - `MEMBER_DISCOUNT_PCT = 10`, `BULK_DISCOUNT_PCT = 15` and `BULK_THRESHOLD = 10` are module constants (lines 7-9).
  - `best_discount_pct` builds the candidates `[0]`, adds 10 if `customer.is_member`, and adds 15 if `sum(line.quantity for line in lines) >= BULK_THRESHOLD`.
  - It returns `max(candidates)`, so discounts never stack.
  - The bulk check sums quantities, not distinct lines.
- Rounding down:
  - `cart_total` returns `(gross * (100 - pct)) // 100` (line 42).
  - Floor division on non-negative ints rounds down.
- Purity:
  - `cart_total` calls `subtotal` and `best_discount_pct`, and neither mutates anything.
  - `Line` and `Customer` are `@dataclass(frozen=True)`.
  - The only globals read are the constants above, which are immutable ints.

## Tricky spots to re-check on future changes
- A new discount, or a change to the percentages or threshold, must also be reflected in the lens ("exactly two discounts").
- Any switch to `/`, `round()` or `Decimal` would break the integer and round-down claims.
- Any new module-level mutable state, such as a cache or dict, read by `cart_total` or its helpers would break purity.
- Any in-place edit of `lines`, such as sort or append, would break purity.
- Any new function in the folder that takes or returns a float money value would break the money claim.
- A new .py file directly in examples/bookshop falls in scope (the glob is `*.py`), so check it for floats.
- Check whether the harness puts the inventory/ subfolder in scope. It did not this time.

## Quick check
Read pricing.py in full. It is small. List the folder to see whether new in-scope .py files have appeared.

## Re-verified at HEAD 30d4417
Read pricing.py in full and globbed the folder. All of the line numbers and behaviours above were confirmed. The lens was newly added in this diff range, and the code satisfies it.
