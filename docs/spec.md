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
    billing.cache.md           # agent cache for billing.lens.md (committed, agent-owned)
    security.cache.md
```

- A lens is any file named `<name>.lens.md`. `<name>` matches
  `[a-z0-9][a-z0-9._-]*`.
- The cache for a lens lives in `.lenses/<name>.cache.md` **in the same folder**, so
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
  drive letters, backslashes or empty segments are rejected. `lensmd lint` also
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
| Lens file changed | the intent changed | **all** in-scope code satisfies the lens as it now reads; contradictions with edited claims are `code-violates-lens` |
| In-scope file added, modified, deleted, or renamed (old or new path) | the code changed | the change doesn't contradict a claim (`drift`) and the lens doesn't name things that no longer exist (`lens-stale`) |
| Only the cache changed | — | nothing |

## Verdict

The agent returns JSON:

```json
{
  "verdict": "pass | fail | uncertain",
  "summary": "…",
  "findings": [{"severity": "error|warning",
                "kind": "code-violates-lens|drift|lens-stale|lens-ambiguous|other",
                "claim": "…", "file": "path|null", "line": 12, "explanation": "…",
                "suggestion": "…"}],
  "cache": "full replacement cache markdown"
}
```

Finding kinds are deliberately neutral where the evidence is. With only a lens
and a code diff, a one-line bug and an intended rule change without a lens
update look identical. So a code-side disagreement is `drift`, and its
suggestion offers both resolutions: fix the code, or update the lens. Only when
the lens itself changed is the direction known (`code-violates-lens`).

The check fails closed. Unparseable output, an unknown verdict or malformed
findings count as `error`. A `pass` that contains an `error` finding is
downgraded to `fail`. Anything other than `pass` fails the check.

## Lens cache (agent-owned)

- `.lenses/<name>.cache.md` is written by `lensmd check --write-cache`, starts
  with a generated banner, and is rewritten wholesale on refresh. It belongs to
  the agents; put human-authored intent in the lens.
- It is **hints, not truth**. The check prompt strips the banner, presents the
  cache as possibly stale, and tells the agent to re-verify. It is never a
  source of claims. A stale cache costs time, not correctness.
- Typical contents: where each claim is implemented (file:symbol), tricky spots,
  and fast ways to check each claim.
- It is committed and reviewed like code. CI does not write it: the job summary
  shows the proposed cache, and `--write-cache` applies it locally.

## Local pass cache

`lensmd check` records `(lens text + in-scope file hashes) → pass` in
`.git/lensmd-pass-cache.json`. Unchanged lenses are skipped on re-runs
(`--force` re-checks them). This file is never committed, so it cannot be used
to skip the CI check.
