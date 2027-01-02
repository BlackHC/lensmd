<!-- lensmd cache for .github/workflows/presubmit.lens.md @ 7d66fd927871: agent-generated hints, rewritten by `lensmd check`. Not a source of claims; edit the lens instead. -->

# Cache for presubmit workflow safety lens

Files: `.github/workflows/{lenses,lensmd-cache,pages,publish,canary}.yml`. The lens is `presubmit.lens.md`.

## Where each claim is implemented
- No `pull_request_target`: grep it in `*.yml`. Expect zero hits (only the lens itself mentions it).
- Triggers (top-level `on:`):
  - lenses.yml: `pull_request`, `workflow_dispatch`.
  - lensmd-cache.yml: `pull_request` with `types: [closed]`, `schedule`, `workflow_dispatch`.
  - pages.yml: `push` to main (with paths), `workflow_dispatch`.
  - publish.yml: `release` with `types: [published]`, `workflow_dispatch`.
  - canary.yml: `workflow_dispatch`, `schedule`.
- Least privilege: every file has top-level `permissions: contents: read`.
  - `contents: write` appears only per job: lenses.yml `cache`, lensmd-cache.yml `closed` and `gc`.
  - pages.yml `deploy`: `pages: write`, `id-token: write`.
  - publish.yml `publish`: `id-token: write` only, `environment: pypi`. `build` inherits the top-level read.
- Agent secrets: grep `secrets\.`. Real uses are only in lenses.yml `check` env and the canary.yml job envs.
- lenses.yml `check` env also has non-secret settings: `LENS_MODEL`, `LENS_EFFORT`, `LENS_JUDGE_MODEL`, `LENS_JUDGE_EFFORT`.
- Fork gating: `cache` and `closed` check `head.repo.full_name == github.repository`. `gc` has `if: event_name != 'pull_request'` and takes no PR input.
- Trusted tool for cache jobs:
  - lenses.yml `cache` checks out base.sha. 'Bootstrap check' greps `^name = "lensmd"` in pyproject.toml. If absent, it warns and checks out the PR head into `.lens-tool` with persist-credentials false.
  - `closed` checks out base.ref, with no bootstrap fallback.
  - `gc` uses the default checkout.
- Non-fatal cache: `continue-on-error: true` on lenses.yml `cache`.
- No-secrets work: lenses.yml `lint` has no env. It runs pytest, `lensmd lint`, `copilot --check`, `affected`.
- Branch names: `HEAD_REF` / `BASE_REF` env. The only `${{ }}` inside `run:` are base/head SHAs and `steps.tool.outputs.dir`. `ref:` inputs under `with:` are not shell.
- Credentials check: lenses.yml `check`, step 'Require agent credentials' (`::error`, `exit 1`).
- Affected-only: `lensmd check --verify-witness --base --head` in the 'lens check' step. Selection logic is in the Python tool.
- Base-commit tool: `check` checks out base.sha into `.lens-tool`. 'Pick lens tool' sets `LENS_TOOL` and warns on bootstrap.
- canary.yml:
  - Inputs go through env `REQUESTED_AGENT` and `LENS_CANARY_MODEL`. Other uses are in job-level `if:`, not in scripts.
  - Secrets per job: claude has the Anthropic key and OAuth token; codex has `OPENAI_API_KEY` (also mapped to `CODEX_API_KEY`); agy has `GEMINI_API_KEY`.

## Tricky spots
- lenses.yml `check` is not gated against forks: on a fork PR it fails at the credentials step before running an agent.
- `cache` uses `always()` and `needs.check.result != 'skipped'`, so it runs even after a failed check.
- The `cache` base checkout keeps credentials. On a bootstrap PR the PR's code runs with the write token, which the lens accepts.
- Not checkable here: required-check status (repo setting), and cache ref scope (Python `lensmd cache` commands).
- New flags or env vars in `check` are interpreted by the base commit's tool, not the PR's.
- The lens says `lens` in places and `lensmd` elsewhere. Same tool.
- `gc` on `workflow_dispatch` uses the dispatched ref's checkout.
- The canary.yml agy job pipes `curl | bash` from antigravity.google. The lens has no claim about it.

Re-verified by reading all five workflow files in full on branch feat/effort-flags-and-opus-ci (HEAD 7d66fd9), including canary.yml and lenses.yml, which had changed since the previous cache.
