---
scope: ["*"]
---

# Stock invariants

- A stock level can never become negative. `reserve()` raises `OutOfStock`
  instead of over-reserving; it never clamps silently.
- Every change to a stock level goes through `Stock._apply()`, which appends an
  entry to the audit log. No other method writes to `_levels` directly.
- The audit log is append-only: entries are never edited or removed.
