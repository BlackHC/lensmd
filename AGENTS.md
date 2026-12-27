# Agent instructions

This repository uses **lenses**: `*.lens.md` files that make claims about the code
in their folder. CI verifies them with an agent on every pull request. Read
`.agents/skills/lenses/SKILL.md` before changing code in a folder that has a lens
(`uv run lensmd which <file>` tells you).

## This repo

- `src/lensmd/`: the `lensmd` CLI (alias `lens`). Python ≥ 3.10, standard library only. Its own
  invariants are in `src/lensmd/invariants.lens.md`.
- `examples/bookshop/`: a small demo project with two lenses.
- `docs/`: spec, naming, CI setup, and the motivation essay (`manifesto.md`).
- `.github/workflows/lenses.yml`: the presubmit. Its safety rules live in
  `.github/workflows/presubmit.lens.md`.

## Commands

```bash
uv run pytest -q                 # unit tests
uv run lensmd lint                 # validate lenses
uv run lensmd copilot --check      # generated Copilot instructions are in sync
uv run lensmd check --agent claude --model claude-opus-5-6 --effort medium  # preferred check model (over agy)
```
