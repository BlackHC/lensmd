# Lens file format (v0)

## Files

```
billing/
  invoices.py
  tax.py
  handlers/refunds.py
  billing.lens.md              # the lens (committed, human-owned)
  security.lens.md             # a folder can have several lenses
  .lenses/
    billing.notes.md           # agent notes for billing.lens.md (committed, agent-owned)
    security.notes.md
```

- A lens is any file named `<name>.lens.md`. `<name>` matches
  `[a-z0-9][a-z0-9._-]*`.
- Notes for a lens live in `.lenses/<name>.notes.md` **in the same folder**, so
  two folders can both have an `api.lens.md` without colliding.

## Frontmatter (optional)

```yaml
---
title: Billing rules            # default: first "# " heading, then the file name
scope: ["*", "handlers/**"]     # default: ["*"]; "recursive" means ["**"]
exclude: ["**/*_test.py"]       # default: []
---
```

Only this YAML subset is accepted: `key: value`, `key: [a, b]`, and block lists
(`- item`). Unknown keys produce a lint warning.

## Scope rules

- Patterns are globs **relative to the lens's folder**. `*` and `?` never cross
  `/`; `**` (as a whole segment) matches any number of folders.
- **Default scope is the lens's own folder only** (`*`), not its subfolders.
  Opt in with `"**"`, `recursive`, or specific subfolders like `"handlers/**"`.
- A lens can never see outside its folder. Patterns with `..`, absolute paths,
  drive letters, backslashes or empty segments are rejected. `lens lint` also
  rejects in-scope symlinks that resolve outside the folder.
- Lens files and anything under a `.lenses/` folder are never in any lens's
  scope.
- Scopes may overlap, both between lenses in one folder and with lenses in
  parent folders. A file can be covered by several lenses.

## Body

Free Markdown. It must contain at least one claim. Good claims are:

- **Checkable by reading code.** "All money is integer cents", not "pricing is
  robust".
- **About intent the code can't state.** Rules, constraints, invariants, and the
  reason they exist.
- **Short.** A lens over ~80 lines is usually two lenses.

## When a lens is checked

For a diff `base...head` (or the working tree):

| Change | Lens is checked because | Agent verifies |
|--------|------------------------|----------------|
| Lens file changed | the intent changed | **all** in-scope code satisfies the lens as it now reads (code must catch up) |
| In-scope file added, modified, deleted, or renamed (old or new path) | the code changed | the change doesn't violate the lens, and the lens isn't now outdated |
| Only notes changed | — | nothing |

## Verdict

The agent returns JSON:

```json
{
  "verdict": "pass | fail | uncertain",
  "summary": "…",
  "findings": [{"severity": "error|warning",
                "kind": "code-violates-lens|lens-outdated|lens-ambiguous|other",
                "claim": "…", "file": "path|null", "line": 12, "explanation": "…",
                "suggestion": "…"}],
  "notes": "full replacement notes markdown"
}
```

The check fails closed. Unparseable output, an unknown verdict or malformed
findings count as `error`. A `pass` that contains an `error` finding is
downgraded to `fail`. Anything other than `pass` fails the check.

## Notes (the agent's cache)

- Notes are written by agents (`lens check --write-notes`) and committed with
  the PR, so they get reviewed like everything else.
- Notes are **hints, not truth**. The check prompt tells the agent to re-verify
  anything it takes from them. A stale note costs time, not correctness.
- Typical contents: where each claim is implemented, tricky spots, and fast
  ways to check each claim.
- CI never pushes notes. It puts proposed notes in the job summary.

## Local pass cache

`lens check` records `(lens text + in-scope file hashes) → pass` in
`.git/lenses-cache.json`. Unchanged lenses are skipped on re-runs (`--force`
re-checks them). This cache is never committed, so it cannot be used to skip the
CI check.
