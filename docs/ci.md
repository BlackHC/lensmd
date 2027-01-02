# Presubmit setup

`.github/workflows/lenses.yml` has three jobs.

| Job | Secrets | What it does |
|-----|---------|--------------|
| `lint` | none | unit tests, `lensmd lint`, `lensmd copilot --check`, `lensmd affected` |
| `check` | agent credentials | `lensmd check --base <base.sha> --head <head.sha>` with Claude Code, only for the affected lenses |
| `cache` | none; `contents: write` | publishes the refreshed lens caches to `refs/lensmd/cache/<PR branch>`. Same-repo PRs only, non-fatal, **not** a required check |

`.github/workflows/lensmd-cache.yml` runs the cache lifecycle (no secrets, no agent):
- a merged PR's caches are copied over the base's
- a branch's cache is dropped once the branch is gone
- a weekly `lensmd cache gc` cleans up

## Enable the agent check

Add **one** of these repository secrets:

```bash
# API key (billed per token)
gh secret set ANTHROPIC_API_KEY

# or a long-lived token for a Claude subscription
claude setup-token          # prints a token
gh secret set CLAUDE_CODE_OAUTH_TOKEN
```

Without a secret, the `check` job fails with an explicit error instead of
passing silently. Then make `lint` and `check` **required status checks** (require both: if `lint` fails, `check` is skipped, and a skipped required check counts as passing) in the
branch protection rules or ruleset for `main`.

## Safety model

**Trust boundary: push access.** On `pull_request`, a branch in this repository
supplies its own copy of `lenses.yml`, so anyone who can push a branch can
already run code with the repository's secrets. That is true of any GitHub
workflow and is not specific to lenses. Fork PRs never receive secrets, so
their `check` job fails with the "no credentials" error. Maintainers can run
the check locally instead (`lensmd check --base origin/main`).

Within that boundary, the workflow adds defence in depth:

- It triggers on `pull_request` only, never `pull_request_target`, with
  `contents: read`.
- The `check` job runs the `lensmd` tool from the PR's **base** commit, not the
  PR's copy.
- The agent only *reads* the PR's files: Claude gets Read, Grep and Glob, with
  no shell. It also ignores the checkout's project settings and MCP config
  (`--setting-sources user --strict-mcp-config`), so hooks added in a PR don't
  run. The lens checker's own presubmit lens found this hole.
- **Prompt injection remains possible.** The PR author controls the code and
  lens caches that the agent reads. Read-only tools limit the damage to a wrong
  verdict, and human review of the PR is still required.
- Results go to the job summary (including the proposed lens cache) and to a
  `lens-report.json` artifact. GitHub annotations point at file:line. CI never
  pushes commits to branches. The only writes are lens-cache refs
  (`refs/lensmd/cache/*`), made from jobs without secrets.

## Local equivalent

```bash
uv run lensmd check                    # vs. merge-base with origin/main, incl. uncommitted
uv run lensmd check --strict --clean   # adversarial prompt, fail on warnings, audit witness locally, clean tree
uv run lensmd check --agent codex      # use Codex instead (read-only sandbox)
uv run lensmd check --agent agy        # use Antigravity CLI (read-only deny rules)
uv run lensmd check --all --force      # full audit of every lens
uv run lensmd prompt <lens>            # print the exact prompt, for any other agent
```

## Cost control, caching, and usage reporting

Multi-turn agent audits over large PRs can burn substantial tokens if every
push re-checks every touched lens on a flagship model. `lensmd` includes four
built-in levers to keep CI fast and predictable:

- **Skip unchanged passing lenses across CI pushes:** the `cache` job publishes
  per-lens pass receipts (`.lenses/<name>.pass.json`) alongside lens caches to
  `refs/lensmd/cache/<PR branch>` via `lensmd cache push --from-report`. On the
  next push to the PR, `lensmd check` fetches those refs first and skips any
  lens whose `(lens text + in-scope files)` SHA-256 fingerprint, agent, and
  model match a previous pass. Fixing one failing lens in a 10-lens PR then
  re-checks only that 1 lens. Pass `--force` to ignore cached passes.
- **Proof-carrying verification (local agentic prover → tool-free CI judge):**
  commit your changes, run the expensive multi-turn audit locally (e.g., on a
  subscription) with `--strict --clean` (which implies `--fail-on-warning`,
  `--audit-witness`, and `--witness-retries 1` so the witness is pre-verified
  by the tool-free judge locally before pushing), and push its witness
  (`.lenses/<name>.witness.json`):

  ```bash
  uv run lensmd check --strict --clean   # explores code + self-audits witness locally
  uv run lensmd cache push               # publishes cache + witness to refs/lensmd/cache/<branch>
  ```

  Note: `lensmd check` never writes caches or witnesses into
  `refs/lensmd/local/<branch>` while a lens or its in-scope files have
  uncommitted changes, so uncommitted edits cannot pollute branch refs.

  In CI, pass `--verify-witness` (and optionally `--judge-model` /
  `LENS_JUDGE_MODEL` and `--judge-effort` / `LENS_JUDGE_EFFORT` to tune the
  judge independently from `--model` / `--effort` used for full fallback
  audits):

  ```bash
  uv run lensmd check --agent claude --verify-witness \
    --model claude-opus-5-6 --effort medium \
    --judge-model claude-opus-5-6 --judge-effort medium \
    --base "$BASE" --head "$HEAD" --report lens-report.json
  ```

  CI checks the SHA-256 content fingerprint programmatically, re-reads every
  cited `file:start-end` range and re-executes every declared read-only search
  (`scope` or `diff_added`, in pure Python with no shell) directly against the
  PR checkout (never trusting quoted code or grep claims inside the witness),
  and sends `{lens, real diff, repo-verified excerpts, repo-verified searches,
  untrusted witness reasoning}` to a single-shot **tool-free** judge
  (`--tools ""` on Claude; `read_file(*)` denied + `--disable-slash-commands`
  on `agy`). If the witness is missing, stale, or incomplete, the judge returns
  `escalate` and CI automatically falls back to a full agentic check. Once CI
  passes a witness, its CI-origin pass receipt lets subsequent pushes skip with
  zero tokens.
- **Pin a cost-effective model and effort with `--model`/`LENS_MODEL` and `--effort`/`LENS_EFFORT`:** omitting
  `--model` uses the CLI's default model (for example, `agy` defaults to a
  flagship model, which adds up quickly on wide lenses). Set `LENS_MODEL` and
  optional `LENS_EFFORT` (supported by `claude` and `agy`) in your workflow:

  ```yaml
  env:
    LENS_MODEL: ${{ vars.LENSMD_MODEL }}
    LENS_EFFORT: medium
  ```

  Empty `LENS_MODEL` / `LENS_EFFORT` fall back to the harness defaults.
  Switching model or effort automatically invalidates prior pass receipts so
  lenses are re-checked with the new settings.
- **Inspect duration and token usage on every run:** `lensmd check` records
  `duration_s` and normalized `usage` (turns, input/cached/cache-write/output/
  thinking tokens, and cost when reported by `agy` or `claude`) in
  `lens-report.json`, prints them per lens and in total, and writes a summary
  table to `$GITHUB_STEP_SUMMARY`. Use that table to spot wide or slow lenses
  and split them into narrower, folder-local scopes.
- **Optional: gate draft PRs:** if developers push frequently to work-in-progress
  PRs, add `&& !github.event.pull_request.draft` to the `check` job's `if:`
  condition while keeping the free `lint` job running on every push.

## GitHub Copilot

Copilot has no headless CLI-style gate in this setup yet, so it gets lenses
through **path-specific custom instructions**:

```bash
uv run lensmd copilot          # writes .github/instructions/lens--*.instructions.md
```

Each generated file has an `applyTo` glob built from the lens's scope and
contains the lens text (any `exclude` patterns are conveyed in prose because
Copilot's `applyTo` syntax has no exclusion globs). GitHub Copilot code review
and the Copilot coding agent load these automatically for matching files. To get
Copilot reviews on every PR, enable "Automatically request Copilot code review"
in a ruleset. This is **advisory**: Copilot comments, it doesn't gate. The
`lint` job enforces that the generated files stay in sync with the lenses
(`lensmd copilot --check`).

To use the Copilot CLI (or any other agent) as the gate instead,
`--agent 'cmd:<command>'` sends the prompt on stdin and parses the JSON
verdict from stdout. This backend is **unsandboxed and untested with Copilot**;
treat it as a starting point.

## Harness canary tests

`tests/test_canary.py` runs live end-to-end checks against real agent CLIs
(`claude`, `codex`, `agy`) on a temporary copy of `examples/bookshop`:
clean pass + cache write, `drift` detection, `code-violates-lens` detection, and
read-only enforcement against a prompt-injection comment.

Canary tests are excluded from default `pytest` runs (`addopts = "-m 'not canary'"`):

```bash
uv run pytest -m canary -v                                  # all installed CLIs
LENS_CANARY_AGENTS=agy uv run pytest -m canary -v           # specific harness(es)
LENS_CANARY_AGENTS=agy LENS_CANARY_MODEL=gemini-2.5-pro uv run pytest -m canary -v
```

`.github/workflows/canary.yml` runs the canary suite on manual dispatch or a
weekly schedule (never on PRs). Add whichever repository secrets you want tested:

| Harness | Secret(s) |
|---------|-----------|
| `claude` | `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN` |
| `codex` | `OPENAI_API_KEY` |
| `agy` | `GEMINI_API_KEY` (configured with `{"modelProvider": "gemini"}` in CI) |

