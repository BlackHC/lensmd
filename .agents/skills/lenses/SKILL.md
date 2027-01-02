---
name: lenses
description: Work with lenses (*.lens.md files), the folder-local files of falsifiable claims about code that CI verifies with agents (tool - lensmd). Use when editing code in a folder that contains a *.lens.md file, when creating or editing a lens, when a lens check fails, or when the user mentions lenses, lensmd, lens cache, or drift.
---

# Working with lenses

A **lens** is a `<name>.lens.md` file of **falsifiable claims** about the code
in its own folder, grouped by one concern, with the reasons behind them. It is
not a reviewer persona or a generic checklist. CI fails a pull request when
code and lens disagree. Code is the source of truth for *behaviour*; the lens
is the source of truth for *intent*. When they disagree, a human decides which
one is wrong. Never paper over it.

Spec: `docs/spec.md`. CLI: `lensmd --help` (`lens` is an alias). Inside this
repo use `uv run lensmd`; elsewhere use `uvx lensmd` (from PyPI)
or `uvx --from git+https://github.com/BlackHC/lensmd lensmd`.

## Before you edit code

1. Run `lensmd which <files you will touch>` to find the lenses that cover them.
2. Read each covering lens **and** its cache: `lensmd cache show <lens>`. It
   says which commit the cache describes and which files changed since; trust
   details about those files least. If it warns that caches are not set up, run
   `lensmd cache setup` once.
   The cache is a previous agent's map of where each claim is implemented. Use
   it to orient yourself, but it may be stale and is never a source of claims.
3. Keep the claims in mind while you change the code.

## While you change code

- If your change keeps every claim true, leave the lens alone.
- If your change *intentionally* alters something a lens claims, update the
  lens **in the same change** and say so in your summary to the user. Only do
  this if the user asked for the behaviour change; otherwise ask first.
  Silently editing a lens to make a check pass defeats the point.
- If you notice code that already contradicts a lens, report it. Don't
  "fix" either side unasked.

## When the user changes a lens

A lens edit is a change of intent. Update the in-scope code (and tests) so that
every claim holds, then run `lensmd check <lens>`.

## Writing a good lens

- Use `lensmd new path/to/name` to scaffold one. A folder may have several
  lenses (e.g. `pricing.lens.md`, `security.lens.md`).
- Default scope is the lens's own folder only. Add `scope: ["**"]` or
  `["sub/**"]` to include subfolders. A scope can never leave the folder.
- Each claim must be checkable by reading this folder's code. "Card numbers
  never enter this folder; only Stripe `pm_*` tokens do" is a claim. "Check for
  SQL injection" is a review prompt and does not belong in a lens.
- Record *why*. A one-line reason helps the next person decide whether drift is
  a bug or a lens that needs updating.
- Keep it short (under ~80 lines). Split by concern rather than growing one lens.
- Don't restate what the code or tests already make obvious. Lenses are for
  intent that would otherwise live only in someone's head, a ticket or Slack.

## Verify before you finish

```bash
lensmd lint                 # lens files parse, scopes are valid (no agent)
lensmd affected -v          # which lenses your working-tree changes touch
lensmd check                # verify affected lenses with an agent (claude/codex/agy)
lensmd check --strict --clean  # stringent pre-push check (fail on warnings + audit witness locally)
lensmd cache push           # publish caches/witnesses refreshed from committed changes
lensmd copilot              # regenerate .github/instructions/ after editing a lens
```

`lensmd check` compares against the merge-base with origin's default branch and
includes uncommitted files. Dirty in-scope working-tree checks only update the
clone-local pass cache and never write to `refs/lensmd/local/<branch>`; commit
first before pushing caches/witnesses. Use `--base <ref>` to compare against
something else. A lens that passed and hasn't changed since is skipped
(`--force` re-checks it).

If a check fails, read each finding:

- `code-violates-lens`: the lens was just changed, so make the code catch up.
- `drift`: code and an unchanged claim disagree. If the user asked for this
  behaviour change, update the lens. If not, it's probably a bug in the code.
  If you can't tell, ask.
- `lens-stale`: the lens names something that was renamed or removed. Update
  the reference.
- `lens-ambiguous`: sharpen the claim's wording.

## Lens cache

Caches are agent-owned: a claim → file:symbol map, tricky spots, and quick
ways to check. They live in hidden git refs, not in files: one cache per branch,
falling back to the base branch's. `lensmd check` refreshes them locally
(`refs/lensmd/local/<branch>`), and `lensmd cache push` publishes them. CI also
publishes them for PRs, so run `lensmd cache pull` to get CI's latest. Never
put human intent in a cache; intent belongs in the lens. Treat everything in a
cache as a hint and re-verify before relying on it.

## Do not

- Do not widen a lens's scope, or delete a claim, just to make a check pass.
- Do not edit generated files in `.github/instructions/lens--*.instructions.md`.
  Run `lensmd copilot` instead.
