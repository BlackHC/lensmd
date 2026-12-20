<!-- lensmd cache for .github/workflows/presubmit.lens.md @ 0c528b5ef962: agent-generated hints, rewritten by `lensmd check`. Not a source of claims; edit the lens instead. -->

# Cache for presubmit workflow safety lens

Files: `.github/workflows/{lenses,lensmd-cache,pages,publish,canary}.yml`. The lens is `presubmit.lens.md`.

## Where each claim is implemented
- No `pull_request_target`: grep `pull_request_target` in `*.yml`. Expect zero hits.
- Triggers:
  - lenses.yml: `pull_request`, `workflow_dispatch`.
  - lensmd-cache.yml: `pull_request` with `types: [closed]`, `schedule`, `workflow_dispatch`.
  - pages.yml: `push` to main (with paths) and `workflow_dispatch`.
  - publish.yml: `release` with `types: [published]`, and `workflow_dispatch`.
  - canary.yml: `workflow_dispatch` and `schedule` (cron `17 4 * * 1`).
- Least privilege: every file has top-level `permissions: contents: read`.
  - `contents: write` appears only in per-job blocks: lenses.yml `cache`, and lensmd-cache.yml `closed` and `gc`.
  - pages.yml `deploy` has `pages: write` and `id-token: write`.
  - publish.yml `publish` has `id-token: write` only, with `environment: pypi`.
  - publish.yml `build` has no extra permissions.
- Cache jobs hold no agent secrets: only the lenses.yml `check` job has `ANTHROPIC_API_KEY` and `CLAUDE_CODE_OAUTH_TOKEN`. The `cache` env holds only HEAD_REF. The lensmd-cache.yml jobs hold no secrets.
- Fork gating: the `cache` and `closed` jobs check `head.repo.full_name == github.repository`. `gc` has `if: event_name != 'pull_request'` and takes no PR input.
- Trusted tool for cache jobs:
  - lenses.yml `cache` checks out base.sha. Its 'Bootstrap check' step greps `^name = "lensmd"` in pyproject.toml. If absent, it warns and checks out the PR head into `.lens-tool` with persist-credentials false.
  - `closed` checks out base.ref with no bootstrap fallback. On a bootstrap PR it fails rather than running PR code.
  - `gc` uses the default checkout.
- Non-fatal cache: `continue-on-error: true` on the lenses.yml `cache` job. Whether it is a required check is a repo setting, so it is not checkable statically.
- No-secrets work: the lenses.yml `lint` job has no env or secrets. It runs pytest, `lensmd lint`, `copilot --check`, and `affected`.
- Branch names via env: `HEAD_REF` and `BASE_REF` are used in `run:` scripts. The only `${{ }}` in `run:` scripts are base/head SHAs and `steps.tool.outputs.dir`.
- Credentials check: the lenses.yml `check` job step 'Require agent credentials' does `exit 1` with an `::error` message.
- Affected-only: `lensmd check --base --head` in `check`. The selection logic is in the Python tool.
- Base-commit lens tool: `check` checks out base.sha into `.lens-tool`. The 'Pick lens tool' step sets `LENS_TOOL` and warns on bootstrap.
- canary.yml:
  - Inputs reach scripts only via `env`: `REQUESTED_AGENT` and `LENS_CANARY_MODEL`. `run:` scripts use `$VAR`.
  - Secrets are per job: claude has the Anthropic key and the OAuth token. codex has `OPENAI_API_KEY`, also mapped to `CODEX_API_KEY`. agy has `GEMINI_API_KEY`.
  - Each job has a 'Check credentials' step. It fails if the agent was explicitly requested, and otherwise skips with a notice.
- pages.yml and publish.yml say "no secrets" in their comments, and neither references `secrets.*`. Check with grep.

## Tricky spots
- The lenses.yml `check` job (~line 38) is not gated against forks, so it fails on fork PRs instead of skipping. This is flagged as a warning because the lens says fork PRs 'get no agent check'.
- The `cache` job's `if` uses `always()` and `needs.check.result != 'skipped'`.
- The `cache` job's base checkout keeps credentials. On a bootstrap PR the PR's code runs with the write token, which the lens accepts.
- Cache write scope (`refs/lensmd/cache/*` only) lives in the Python `lensmd cache` commands and is not checkable here.
- The lens says `lens` in one place and `lensmd` elsewhere. Treat them as the same tool.
- `gc` on `workflow_dispatch` uses the dispatched ref's checkout. This is fine under the trust model.
- canary.yml's agy job pipes `curl | bash` from antigravity.google. It uses only `GEMINI_API_KEY`, and the lens does not forbid it.

Re-verified at HEAD 0c528b5 by reading all five workflow files in full.
