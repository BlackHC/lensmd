---
name: lenses
description: Work with lenses (*.lens.md files), the natural-language claims about code in their folder that CI verifies with agents. Use when editing code in a folder that contains a *.lens.md file, when creating or editing a lens, when a "lens check" fails, or when the user mentions lenses, lens notes, or lens drift.
---

# Working with lenses

A **lens** is a `<name>.lens.md` file of claims about the code in its own folder:
rules, invariants, intent and the reasons behind them. CI fails a pull request
when code and lens disagree, in either direction. Code is the source of truth
for *behaviour*; the lens is the source of truth for *intent*. When they
disagree, someone has to decide which one is wrong. Never paper over it.

Spec: `docs/spec.md`. CLI: `lens --help`. If `lens` is not installed, use
`uv run lens` inside this repo, or
`uvx --from git+https://github.com/BlackHC/lenses-for-github lens` elsewhere.

## Before you edit code

1. Run `lens which <files you will touch>` to find the lenses that cover them.
2. Read each covering lens **and** its notes (`<folder>/.lenses/<name>.notes.md`).
   Notes are a previous agent's map of where each claim lives. Use them to
   orient yourself, but they may be stale.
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
every claim holds, then run `lens check <lens>`.

## Writing a good lens

- Use `lens new path/to/name` to scaffold one. A folder may have several lenses
  (e.g. `pricing.lens.md`, `security.lens.md`).
- Default scope is the lens's own folder only. Add `scope: ["**"]` or
  `["sub/**"]` to include subfolders. A scope can never leave the folder.
- Each claim should be checkable by reading the code. "All money is integer
  cents" is good; "pricing is robust" is not.
- Record *why*. A one-line reason helps the next person decide whether drift is
  a bug or a lens that needs updating.
- Keep it short (under ~80 lines). Split by concern rather than growing one lens.
- Don't restate what the code or tests already make obvious. Lenses are for
  intent that would otherwise live only in someone's head, a ticket or Slack.

## Verify before you finish

```bash
lens lint                 # lens files parse, scopes are valid (no agent)
lens affected -v          # which lenses your working-tree changes touch
lens check                # verify affected lenses with an agent (claude/codex)
lens check --write-notes  # same, and refresh the lens notes cache
lens copilot              # regenerate .github/instructions/ after editing a lens
```

`lens check` compares against the merge-base with origin's default branch and
includes uncommitted files. Use `--base <ref>` to compare against something else.
A lens that passed and hasn't changed since is skipped (`--force` re-checks it).

If a check fails, read each finding:

- `code-violates-lens`: fix the code, unless the user intends the new
  behaviour; then update the lens.
- `lens-outdated`: the code changed on purpose, so update the lens text.
- `lens-ambiguous`: sharpen the claim's wording.

## Lens notes (agent cache)

`.lenses/<name>.notes.md` is your cache of insights for one lens: a claim →
file:symbol map, tricky spots, quick ways to check. Refresh it with
`lens check --write-notes` and commit it alongside the change. It is fine to
hand-edit it when you've learned something useful. Treat everything in it as a
hint and re-verify before relying on it.

## Do not

- Do not widen a lens's scope, or delete a claim, just to make a check pass.
- Do not edit generated files in `.github/instructions/lens--*.instructions.md`.
  Run `lens copilot` instead.
