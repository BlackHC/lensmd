<!-- lensmd cache for .github/workflows/presubmit.lens.md @ 30d441788fa8: agent-generated hints, rewritten by `lensmd check`. Not a source of claims; edit the lens instead. -->

# Cache for presubmit workflow safety lens

Files: `.github/workflows/lenses.yml` (jobs lint, check, cache) and `.github/workflows/lensmd-cache.yml` (jobs closed, gc).

## Where each claim is implemented
- No `pull_request_target`: grep `pull_request_target` in `*.yml`. Triggers are `pull_request`, `workflow_dispatch`, and `schedule` (lensmd-cache only; its `pull_request` trigger is `types: [closed]`).
- Least privilege: top-level `permissions: contents: read` in both files. `contents: write` appears only in the per-job blocks of `lenses.yml` `cache`, `lensmd-cache.yml` `closed`, and `gc`.
- Cache jobs hold no agent secrets: only `check` has the `ANTHROPIC_API_KEY` and `CLAUDE_CODE_OAUTH_TOKEN` env. The cache jobs' env holds only HEAD_REF and BASE_REF.
- Fork gating: `cache` and `closed` check `head.repo.full_name == github.repository`. `gc` has `if: event_name != 'pull_request'` and no PR input.
- Trusted tool for cache jobs:
  - `lenses.yml` `cache` checks out base.sha. Its 'Bootstrap check' step greps `^name = "lensmd"` in pyproject.toml. If absent, it warns and checks out the PR head into `.lens-tool` with persist-credentials false.
  - `closed` checks out base.ref and runs `uv run lensmd` with no bootstrap fallback. On a bootstrap PR it fails rather than running PR code.
  - `gc` uses the default checkout.
- Non-fatal cache: `continue-on-error: true` on the `lenses.yml` `cache` job. Whether it is a required check is a repo setting, not checkable statically.
- No-secrets work: the `lint` job has no env or secrets. It runs pytest, `lensmd lint`, `copilot --check`, and `affected`.
- Branch names via env: `HEAD_REF` and `BASE_REF` env vars are used in `run:`. The only `${{ }}` in `run:` scripts are base/head SHAs and `steps.tool.outputs.dir`, so check these when editing.
- Credentials check: `check` job step 'Require agent credentials' does `exit 1` with an `::error` message.
- Affected-only: `lensmd check --base --head` in the `check` job. The selection logic lives in the Python tool, not the workflows.
- Base-commit lens tool: `check` checks out base.sha into `.lens-tool` and the 'Pick lens tool' step sets `LENS_TOOL`. It warns on bootstrap and falls back to `.`.

## Tricky spots
- The `check` job (lenses.yml ~line 37) is not gated against forks, so it fails on fork PRs instead of skipping. This has been flagged as a warning repeatedly, because the lens says fork PRs 'get no agent check'.
- The `cache` job's `if` uses `always()` and `needs.check.result != 'skipped'`.
- The `cache` job's base checkout keeps credentials, so on a bootstrap PR the PR's code runs with the write token. This is accepted by the lens.
- Cache write scope (`refs/lensmd/cache/*` only) lives in the Python `lensmd cache` commands and is not checkable here.
- The lens says the `lens` tool in one place and `lensmd` elsewhere. Treat these as the same tool.
- `gc` on `workflow_dispatch` uses the dispatched ref's checkout. This is fine under the trust model.

Re-verified at 30d4417 from the full diff text (both workflow files and the lens are shown as new files): all of the above.
