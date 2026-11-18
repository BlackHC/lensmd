# Agent instructions

This repository uses **lenses**: `*.lens.md` files that make claims about the code
in their folder. CI verifies them with an agent on every pull request. Read
`.agents/skills/lenses/SKILL.md` before changing code in a folder that has a lens
(`uv run lens which <file>` tells you).

## This repo

- `src/lenses/`: the `lens` CLI. Python ≥ 3.10, standard library only. Its own
  invariants are in `src/lenses/invariants.lens.md`.
- `examples/bookshop/`: a small demo project with two lenses.
- `docs/`: spec, naming, CI setup, and the motivation essay draft.
- `.github/workflows/lenses.yml`: the presubmit. Its safety rules live in
  `.github/workflows/presubmit.lens.md`.

## Commands

```bash
uv run pytest -q                 # unit tests
uv run lens lint                 # validate lenses
uv run lens copilot --check      # generated Copilot instructions are in sync
uv run lens check                # agent-verify lenses affected by your changes
```
