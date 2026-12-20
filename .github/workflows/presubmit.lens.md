---
title: Presubmit workflow safety
scope: ["*.yml"]
---

# Presubmit workflow safety

- No workflow triggers on `pull_request_target`: PR code must never run with
  repository secrets from a privileged context. (`pull_request`, `push`,
  `release`, `schedule` and `workflow_dispatch` are fine.)
- The default token is least-privilege: `contents: read` at the workflow level.
  Only lens-cache jobs are granted `contents: write`, per job. They hold no
  agent credentials, run no agent, and are meant to write nothing but
  `refs/lensmd/cache/*` refs. Those triggered by a PR run only when the PR's
  head repository is this repository (a fork's branch could be named `main`);
  the scheduled/dispatched gc job takes no PR input at all.
- The GitHub Pages workflow (`pages.yml`) runs only on `push` to `main` or
  `workflow_dispatch` (never on PRs) and holds no secrets. Only its `deploy`
  job is granted `pages: write` and `id-token: write` (never `contents: write`).
- The PyPI publish workflow (`publish.yml`) runs only on `release` (`published`)
  or `workflow_dispatch` (never on PRs) and holds no secrets. Its `build` job
  uses only `contents: read`; only its `publish` job is granted `id-token: write`
  (never `contents: write`) for OIDC Trusted Publishing in the `pypi` environment.
- The live harness canary workflow (`canary.yml`) runs only on `schedule` or
  `workflow_dispatch` (never on PRs), uses `contents: read` only, passes inputs
  only via environment variables, and scopes each harness job to its own API
  key secret(s) only.
- Lens-cache jobs run the `lensmd` tool from a trusted commit (the base branch).
  The single exception is the bootstrap PR whose base has no tool: the PR's
  copy then runs with the write token, which the trust model (branch pushers
  are trusted) accepts, and a warning is logged.
- The cache-publishing job is non-fatal (`continue-on-error`) and is not a
  required check: a cache is a hint, so failing to store one must never block
  a merge.
- Work that needs no secrets (unit tests, `lensmd lint`, `lensmd affected`) runs
  in a job that has no access to agent credentials.
- Branch names reach shell scripts only through environment variables, never
  by expression interpolation into `run:` scripts.
- The agent job fails with a clear, actionable message when neither
  `ANTHROPIC_API_KEY` nor `CLAUDE_CODE_OAUTH_TOKEN` is configured, instead of
  passing silently.
- The agent check only runs for lenses affected by the PR's base...head diff.
- Trust model: anyone who can push a branch to this repository is trusted (on
  `pull_request` they control this workflow file anyway), and fork PRs never
  receive secrets, so they get no agent check. Within that model, defence in
  depth: the agent job runs the `lens` tool from the PR's base commit, not
  from the PR branch, except on a bootstrap PR whose base has no lens tool,
  which logs a warning.
