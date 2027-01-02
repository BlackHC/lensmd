# Lens file format (v0)

## Files

```
billing/
  invoices.py
  tax.py
  handlers/refunds.py
  billing.lens.md              # the lens (committed, human-owned)
  security.lens.md             # a folder can have several lenses
```

- A lens is any file named `<name>.lens.md`. `<name>` matches
  `[a-z0-9][a-z0-9._-]*`.
- Each lens has an agent-owned cache, stored outside the tree (see *Lens
  cache* below).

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
- A lens can never see outside its folder. Patterns with `.`, `..`, absolute
  paths, drive letters, backslashes or empty segments are rejected. `lensmd lint`
  and `lensmd check` also reject in-scope symlinks that resolve outside the
  folder or scope.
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

## Lens cache (agent-owned, per branch, outside the tree)

Lens caches never live in any branch's history. They live in hidden git refs:

| Ref | What |
|-----|------|
| `refs/lensmd/cache/<branch>` (on GitHub) | one parentless snapshot commit per branch, holding only the cache files that branch wrote |
| `refs/lensmd/origin/<branch>` (local) | fetched copies (`lensmd cache pull`, or plain `git fetch` after `lensmd cache setup`) |
| `refs/lensmd/local/<branch>` (local) | your unpushed writes; fetching never touches them |

Inside a snapshot, the cache for `billing/billing.lens.md` is stored at
`files/billing/.lenses/billing.cache.md`, its pass receipt (when passing)
at `files/billing/.lenses/billing.pass.json`, and its proof-carrying witness
at `files/billing/.lenses/billing.witness.json`. The `files/` prefix is needed
because GitHub refuses workflow-token pushes of any tree with
`.github/workflows/*` at its root, even to non-branch refs.

- **Reading** falls back per file: local writes for this branch, then the
  branch's remote cache, then the base branch's cache. A PR starts from its
  base's understanding, accumulates its own while you keep pushing, and never
  fights other branches.
- **Writing:**
  - `lensmd check` records refreshed caches, pass receipts, and witnesses in
    `refs/lensmd/local/<branch>` once the lens and its in-scope files are
    committed (dirty in-scope working-tree checks only update the clone-local
    pass cache in `.git/lensmd-pass-cache.json` and never stamp uncommitted
    state into branch refs).
  - `lensmd cache push` publishes them.
  - In CI, a separate job publishes caches, pass receipts, and witnesses from
    the check report to `refs/lensmd/cache/<PR branch>`. That job has no
    secrets and is non-fatal.
  - Updates are compare-and-swap with retries, and overlay files: concurrent
    writers never lose each other's files.
- **Lifecycle** (`.github/workflows/lensmd-cache.yml`):
  - When a PR merges, its cache files are copied over the base's ("PR cache
    wins").
  - Its ref is deleted once the branch is gone.
  - A weekly `lensmd cache gc` drops caches of deleted branches and prunes
    base entries whose lens no longer exists.
  - Replaced snapshots become unreachable and are garbage-collected by git.
- **Freshness:** the tool compares the cache's commit with the code being
  checked, both in the prompt and in `lensmd cache show`. It reports one of:
  `current`, *N commits behind*, `diverged` (another branch or rewritten
  history), or *commit not available locally*. It also lists which in-scope
  files and the lens have changed since that commit, including uncommitted
  changes, so the agent knows which details to distrust most.
- **Offline-safe:** fetches never prompt for credentials and time out. A failed
  fetch is a warning, never an error: checks run with whatever cache is
  available locally, labelled with its staleness. `lensmd cache show` warns
  when this clone was never set up (`lensmd cache setup`).
- **Content:** each cache file starts with a banner naming its lens and the
  commit it was computed at. The check prompt strips the banner, shows the
  source and commit, presents the cache as possibly stale, and tells the agent
  to re-verify. It is never a source of claims. A stale cache costs time, not
  correctness.
- **Not reviewed:** caches are hints, so they skip PR review on purpose. Intent
  that should be reviewed belongs in the lens.
- **Branch naming:** caches are keyed by the *remote* branch name (the
  upstream of your local branch), which is what CI sees.

## Pass cache & proof-carrying witnesses

`lensmd check` records `(lens text + in-scope file hashes, agent, model) → pass`
locally in `.git/lensmd-pass-cache.json` and, per branch, as
`<folder>/.lenses/<name>.pass.json` in `refs/lensmd/cache/<branch>` (published
by `lensmd cache push`, including CI's `--from-report` job). On subsequent
runs—including subsequent pushes to the same PR on ephemeral CI runners—lenses
whose content fingerprint, agent, and model all match a recorded pass are
skipped (`--force` re-checks them). Neither file is ever committed to any
branch's tree, so a PR cannot forge a pass by editing files in the repository.

When a passing check also returns structured `evidence` (claim → cited
in-scope `file:start_line-end_line` ranges and/or declarative read-only
`searches` over `scope` or `diff_added` + reasoning), `lensmd check` saves
`<folder>/.lenses/<name>.witness.json` alongside `.pass.json`. With
`--verify-witness`, CI does not skip on locally pushed pass receipts; instead
it checks the SHA-256 fingerprint, re-reads every cited line range and runs
every declared search directly in Python (no shell) over the PR checkout's
fingerprinted in-scope file set (rejecting out-of-scope paths, invalid
globs/regexes, and symlink escapes, and disclosing any skipped binary files or
match truncation), and runs a single-shot, tool-free judge (`--judge-model` /
`$LENS_JUDGE_MODEL`) returning `pass`, `fail`, or `escalate` (which
automatically falls back to a full agentic check). Once CI verifies a witness,
its CI-origin pass receipt lets subsequent pushes on unchanged lenses skip
with zero tokens.
