# Notes for pricing.lens.md

In-scope file: `examples/bookshop/pricing.py` (test_pricing.py is excluded).

## Where each claim is implemented
- **Money is integer cents:** `Line.unit_price_cents: int` (frozen dataclass). `subtotal()` returns `sum(price*qty)`, which is all int. `cart_total()` returns `(gross * (100 - pct)) // 100`, also int. To re-check quickly, grep for `float`, a single `/` (true division), `round(`, `Decimal` and `math.`. The file had none of these in the 2026-11-18 audit.
- **Member discount 10%:** constant `MEMBER_DISCOUNT_PCT = 10`, applied in `best_discount_pct` when `customer.is_member` is true.
- **Bulk discount 15% from 10 items, summing quantities:** constants `BULK_DISCOUNT_PCT = 15` and `BULK_THRESHOLD = 10`. The test in `best_discount_pct` is `sum(line.quantity ...) >= BULK_THRESHOLD`. Watch for regressions to `len(lines)` (counting distinct lines) or to `>` instead of `>=`.
- **Exactly two discounts:** `candidates` starts as `[0]` and only these two discounts are ever appended. Any new append would break this claim.
- **No stacking:** `return max(candidates)`. A discount is a single percentage and is never summed or applied twice.
- **Rounding down:** done with integer `//` in `cart_total`. It floors, which favours the customer for non-negative totals.
- **Purity:** neither function writes to anything. The dataclasses are frozen, and the only module-level names used are the int constants, which can't be changed. Look out for new module-level dicts, lists or caches, or attribute assignments.

## Tricky spots
- Floor division of a negative total (from a negative price or quantity) rounds away from zero, which would not favour the customer. Nothing currently validates that inputs are non-negative. This is fine for now, but if refunds or credits are added, the rounding claim needs another look.
- Type hints don't prevent floats at runtime. The claim is about what the code itself does, so check the code, not what callers might pass in.
