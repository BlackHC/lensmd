# stock.lens.md verification notes

Scope: examples/bookshop/inventory/* — the only code file is stock.py (class `Stock`, exception `OutOfStock`). The `.lenses/stock.cache.md` file is a lens artifact, not code.

## Claim map
- **Non-negative; reserve raises OutOfStock and never clamps**
  - stock.py:`Stock.reserve` (L27-32): `qty <= 0` -> ValueError; `if self.level(sku) < qty: raise OutOfStock(...)`; then `_apply(sku, -qty, "reserve")`.
  - stock.py:`Stock.receive` (L22-25): rejects qty <= 0, so it can only add.
  - Quick check: grep for `min(`, `max(`, `max(0`, or any negative-delta `_apply` call that skips a `< qty` guard.
- **All level changes go through `_apply`, which logs; nothing else writes `_levels`**
  - stock.py:`Stock._apply` (L34-36): `_levels[sku] = level + delta`, then `_log.append((sku, delta, reason))`.
  - `__init__` sets `self._levels = {}`. That is initialisation, not a level change, so it is allowed.
  - Quick check: `grep -n "_levels" stock.py`. Expect matches only in `__init__`, `level()` (a read) and `_apply`.
- **Audit log append-only**
  - `_log` is touched only by `.append` in `_apply`. The public `log` property returns `tuple(self._log)` (a copy).
  - Quick check: `grep -n "_log" stock.py`. Look for `.pop`, `del`, `.remove`, `.clear`, `[i] =`, `.insert`, reassignment, or a property that returns the raw list.

## Tricky spots / risks
- `_apply` does not enforce non-negativity itself. Any new caller that passes a negative delta (e.g. release/adjust/ship) needs its own `level < qty` guard.
- If `log` ever returns `self._log` directly, callers could mutate the list. Flag that.
- `_apply` writes the level before appending to the log. Nothing can raise between the two today. If validation is added inside `_apply`, check the two writes stay consistent.
- qty has no type check, so floats are accepted. That is outside the lens's claims.
- Last full verification (2026-11-18) found the code identical to the initial commit's diff; line numbers above are exact.
