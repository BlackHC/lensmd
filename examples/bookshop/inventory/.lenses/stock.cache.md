<!-- lensmd cache for examples/bookshop/inventory/stock.lens.md: agent-generated hints, rewritten by `lensmd check --write-cache`. Not a source of claims; edit the lens instead. -->

# stock.lens.md verification notes

Scope: examples/bookshop/inventory/*. The only code file is stock.py (class `Stock`, exception `OutOfStock`). `.lenses/stock.cache.md` is a lens artifact, not code.

## Claim map
- **Non-negative; reserve raises OutOfStock and never clamps**
  - stock.py:`Stock.reserve` (L27-32): `qty <= 0` -> ValueError; `if self.level(sku) < qty: raise OutOfStock(...)`; then `_apply(sku, -qty, "reserve")`.
  - stock.py:`Stock.receive` (L22-25): rejects qty <= 0, so it can only add.
  - Quick check: grep for `min(`, `max(`, `max(0`, or any `_apply` call with a negative delta that has no `< qty` guard.
- **All level changes go through `_apply`, which logs; nothing else writes `_levels`**
  - stock.py:`Stock._apply` (L34-36): `_levels[sku] = level + delta`, then `_log.append((sku, delta, reason))`.
  - `__init__` (L12) sets `self._levels = {}`. That is initialisation, not a level change, so it is allowed.
  - Quick check: `grep -n "_levels" stock.py`. Matches should appear only in `__init__`, `level()` (a read, L16) and `_apply`.
- **Audit log append-only**
  - `_log` is changed only by `.append` in `_apply` (L36). The public `log` property (L18-20) returns `tuple(self._log)`, a copy.
  - Quick check: `grep -n "_log" stock.py`. Look for `.pop`, `del`, `.remove`, `.clear`, `[i] =`, `.insert`, reassignment, or a property that returns the raw list.

## Tricky spots / risks
- `_apply` does not enforce non-negativity itself. Any new caller that passes a negative delta (e.g. release/adjust/ship) needs its own `level < qty` guard.
- If `log` ever returns `self._log` directly, callers could change the list. Flag that.
- `_apply` writes the level before it appends to the log. Nothing can raise between the two today. If validation is added inside `_apply`, check that the level write and the log append stay consistent.
- qty has no type check, so floats are accepted. That is outside the lens's claims.
- Last full verification (2026-11-18): code unchanged since the previous cache. The line numbers above are exact.
