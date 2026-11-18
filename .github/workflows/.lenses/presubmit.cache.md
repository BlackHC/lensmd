<!-- lensmd cache for .github/workflows/presubmit.lens.md: agent-generated hints, rewritten by `lensmd check --write-cache`. Not a source of claims; edit the lens instead. -->

# presubmit.lens.md: where each claim lives

The only in-scope file is `.github/workflows/lenses.yml`. Glob `.github/workflows/*.y*ml` to confirm no other workflow files have been added.

- **Triggers** (`on:`, lines 3-5): `pull_request` and `workflow_dispatch`. Grep for `pull_request_target`; it should not appear.
- **Least-privilege token** (top-level `permissions:`, lines 7-8): `contents: read`. No job has its own `permissions:` block.
- **Secret-free work** is in job `lint` (lines 16-33). It runs pytest at the root and in `examples/bookshop`, `lensmd lint`, `lensmd copilot --check`, and `lensmd affected -v` (PR events only). It has no `env:` and no `secrets.` references. Secrets appear only in the job-level `env:` of `check` (lines 41-43).
- **Missing-credentials failure** is the `check` step "Require agent credentials" (lines 69-76). It tests both env vars, emits `::error title=lensmd::` with the `gh secret set` hint, and runs `exit 1`. It comes before `npm install` and `lensmd check`.
- **Affected-only check**: `check` has `needs: lint` and `if: github.event_name == 'pull_request'`. It calls `lensmd check --agent claude --base <pr.base.sha> --head <pr.head.sha> --report lens-report.json` (lines 78-83). The filtering to affected lenses happens in the CLI, which is out of scope.
- **Trusted tool from base**: a second `actions/checkout` puts the base SHA in `.lens-tool` (lines 52-55). The step "Pick lens tool" (lines 56-64) sets `LENS_TOOL=.lens-tool` when `.lens-tool/pyproject.toml` contains `^name = "lensmd"`. Otherwise it emits `::warning title=lensmd::` (bootstrap PR) and sets `LENS_TOOL=.`. Line 80 uses `uv run --project "$LENS_TOOL"`.

## Naming

- The lens says `lens lint`, `lens affected` and the "`lens` tool", while the workflow calls `lensmd`. Both names point to the same entry point (pyproject.toml `[project.scripts]` lines 10-11 define `lensmd` and the alias `lens`). This only becomes stale if the `lens` alias is removed.

## Tricky spots

- In the `check` job, the working directory is the PR head checkout (line 48). Only `lensmd` comes from base. `uv run --project .lens-tool` still runs with the PR head as its working directory. Any uv config or `.python-version` discovery from the working directory would be PR-controlled, which is a residual risk outside what the lens claims.
- `src/lensmd/check.py` `run_claude` (about lines 325-331) passes `--setting-sources user` and `--strict-mcp-config`, so the PR's `.claude/settings.json` hooks and `.mcp.json` are not loaded. Re-grep for `setting-sources` to confirm it is still there.
- On same-repo PRs, secrets are present in `check`. Fork PRs get no secrets, so the credentials step fails with a clear message.
- `workflow_dispatch` skips both `check` and the `affected` step.
- Secrets are in the job-level `env`, so every step in `check` sees them, including `npm install -g @anthropic-ai/claude-code`. This is not a lens violation, because the lens only constrains the `lint` job.
