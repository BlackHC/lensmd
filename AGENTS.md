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

## Engineering guidelines

- **Data structures:** prefer `@dataclass` (use `frozen=True` for value types) over
  `TypedDict`, and `TypedDict` over untyped `dict` for structured records.
  Reserve plain `dict[K, V]` for genuinely dynamic or homogeneous key-value maps
  (e.g. path → contents, environment variables) and external JSON/wire boundaries,
  parsing raw dicts into dataclasses at the boundary.

## Commands

```bash
uv run pytest -q                 # unit tests
uv run lensmd lint                 # validate lenses
uv run lensmd copilot --check      # generated Copilot instructions are in sync
uv run lensmd check --agent claude --model claude-opus-5-6 --effort medium  # preferred check model (over agy)
```
