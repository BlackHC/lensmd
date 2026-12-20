<!-- lensmd cache for examples/bookshop/inventory/stock.lens.md @ 30d441788fa8: agent-generated hints, rewritten by `lensmd check`. Not a source of claims; edit the lens instead. -->

# Cache for stock.lens.md

All code lives in examples/bookshop/inventory/stock.py (single file, 36 lines). The folder holds only stock.py and stock.lens.md.
Re-verified at HEAD 30d4417: stock.py was re-read in full and the line numbers and behaviour below match. The folder listing was re-checked too.

## Claim map
- Never negative / reserve raises OutOfStock, no clamping:
  - `Stock.reserve` (lines 27-32): rejects qty <= 0 with ValueError, then `if self.level(sku) < qty: raise OutOfStock(...)` (lines 30-31), then `_apply(sku, -qty, "reserve")` (line 32).
  - `Stock.receive` (lines 22-25) rejects qty <= 0 (ValueError), so it never produces a negative delta.
  - Tricky spot: `_apply` (line 34) has no non-negative check of its own. It relies on its callers, so a new caller passing a negative delta would break the invariant.
- All level changes go through `Stock._apply` and append to the log:
  - `_apply` (lines 34-36) does `self._levels[sku] = self.level(sku) + delta`, then `self._log.append((sku, delta, reason))`.
  - Quick check: grep `_levels`. The only writes should be the `__init__` initialisation (line 12) and `_apply` (line 35). `level()` (line 16) only reads.
- Audit log append-only:
  - `_log` is only touched by `__init__` (creation, line 13) and `_apply` (append, line 36).
  - The public `log` property (lines 18-20) returns `tuple(self._log)`, a copy of immutable tuples.
  - Quick check: grep `_log` for del, pop, remove, clear, index or slice assignment.

## Notes
- Scope is `*` in the lens folder, which currently covers only stock.py.
- When new methods or files are added, re-check for direct `_levels[...] =` writes, for new `_apply` callers with negative deltas, and for new `_log` mutations.
