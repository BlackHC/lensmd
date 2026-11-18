# stock.lens.md verification notes

Scope: examples/bookshop/inventory/* — only code file is stock.py (single class `Stock`, exception `OutOfStock`).

## Claim map
- **Non-negative / reserve raises OutOfStock, no clamping**
  - stock.py:`Stock.reserve` (~L27-32): guard `qty <= 0` -> ValueError; `if self.level(sku) < qty: raise OutOfStock(...)`; then `_apply(sku, -qty, "reserve")`.
  - stock.py:`Stock.receive` (~L22-25): rejects qty <= 0, so it can only add.
  - Quick check: grep for `min(`, `max(`, `max(0` or any `-qty` path that skips the `< qty` guard.
- **All level changes go through `_apply`, which logs; nothing else writes `_levels`**
  - stock.py:`Stock._apply` (~L34-36): `_levels[sku] = level + delta` then `_log.append((sku, delta, reason))`.
  - `__init__` sets `self._levels = {}`. That is initialization, not a stock-level change; treat it as allowed.
  - Quick check: `grep -n "_levels" stock.py`. Expect only `__init__`, `level()` (read), and `_apply`.
- **Audit log append-only**
  - `_log` is only touched by `.append` in `_apply`. Public `log` property returns `tuple(self._log)` (a copy).
  - Quick check: `grep -n "_log" stock.py`. Look for `.pop`, `del`, `.remove`, `.clear`, `[i] =`, `.insert`, reassignment, or a property that returns the raw list.

## Tricky spots / risks
- `_apply` itself does not enforce non-negativity. Any new method that calls `_apply` with a negative delta must do its own `level < qty` guard (e.g. a future `release`/`adjust`/`ship`). Check new callers of `_apply`.
- If the `log` property ever returns `self._log` directly (a list), external mutation becomes possible. Flag it.
- Ordering in `_apply`: the level is written before the log append. No exception can occur between them today. If validation is added inside `_apply`, check that the two writes stay consistent.
- No type check on qty (floats are accepted). This is outside the lens's claims.
