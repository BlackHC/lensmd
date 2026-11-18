---
title: Presubmit workflow safety
scope: ["*.yml"]
---

# Presubmit workflow safety

- Workflows trigger on `pull_request` (and optionally `push`/`workflow_dispatch`),
  never on `pull_request_target`: PR code must never run with repository
  secrets from a privileged context.
- The default token is least-privilege: `contents: read` at the workflow level.
- Work that needs no secrets (unit tests, `lens lint`, `lens affected`) runs in a
  job that has no access to agent credentials.
- The agent job fails with a clear, actionable message when neither
  `ANTHROPIC_API_KEY` nor `CLAUDE_CODE_OAUTH_TOKEN` is configured, instead of
  passing silently.
- The agent check only runs for lenses affected by the PR's base...head diff.
- The agent job runs the `lens` tool from the PR's base commit, not from the PR
  branch, so PR code never executes in a job that holds agent credentials. The
  only exception is a bootstrap PR whose base has no lens tool, which logs a
  warning.
