# lensmd

[![Essay: Keep It in the Repo](https://img.shields.io/badge/Essay-Keep%20It%20in%20the%20Repo-0969da)](https://blackhc.github.io/lensmd/)
[![PyPI](https://img.shields.io/pypi/v/lensmd)](https://pypi.org/project/lensmd/)
[![lenses CI](https://github.com/BlackHC/lensmd/actions/workflows/lenses.yml/badge.svg)](https://github.com/BlackHC/lensmd/actions/workflows/lenses.yml)
[![Python 3.10+](https://img.shields.io/badge/python-%E2%89%A53.10-blue)](pyproject.toml)

**`*.lens.md`: folder-local files of falsifiable claims that live next to the code, checked by
agents on every pull request.**

```
src/lensmd/
  check.py
  invariants.lens.md       ← "Verification agents are strictly read-only (no shell, no repo hooks)."

.github/workflows/
  lenses.yml
  presubmit.lens.md        ← "No pull_request_target; branch names reach shell only via env vars."

examples/bookshop/
  pricing.py
  pricing.lens.md          ← "Discounts never stack: only the single largest applies."
```

In the toy example (`examples/bookshop/pricing.py`), changing `max(candidates)` to `sum(candidates)`
leaves separate unit tests green while presubmit fails (real Codex output):

```
❌ examples/bookshop/pricing.lens.md: fail (27s) — The changed discount selection now adds all applicable
   discount percentages, so member and bulk discounts stack. …
   [error/drift] examples/bookshop/pricing.py:35
     claim: Discounts never stack: when several apply, only the single largest one is used.
     When both conditions apply, `candidates` contains 0, 10, and 15, and `sum(candidates)` returns 25. …
     suggestion: Either restore selection of the largest candidate, such as `return max(candidates)`, to
     match the lens, or deliberately update the lens to state that discounts stack …
```

The agent can't know whether that's a bug or an unrecorded rule change, so it reports `drift`
and offers both fixes. Edit the lens to say the member discount is 12% while the code says 10%, and the
direction is known: `code-violates-lens` at `pricing.py:7`, so the code must catch up.

**Beyond toy examples:** simple math rules belong in types and property tests too. Lenses are most
useful for semantic and negative invariants that are hard to anticipate in unit tests. On the first
self-checks of [`src/lensmd/invariants.lens.md`](src/lensmd/invariants.lens.md), all unit tests were
green, yet the "agents are read-only" claim caught two real sandboxing holes:

- Allowing a narrow `git diff` shell prefix still let an agent overwrite files via `git diff --output=<file>`.
- Running `claude -p` in a checked-out PR branch would have loaded hooks and MCP servers from `.claude/settings.json`.

Similarly, [`.github/workflows/presubmit.lens.md`](.github/workflows/presubmit.lens.md) checks workflow
safety rules (no `pull_request_target`, secrets kept out of untrusted jobs, branch names passed only
via env vars) directly against the YAML files.

**Why:** context left in Slack or Jira is unversioned and noisy even when agents can search it,
while unchecked docs in the repo rot. Put deterministic checks in types, linters, and tests first;
use lenses for the semantic gap and to surface intent changes as small `*.lens.md` diffs for human
review. See [Keep It in the Repo](https://blackhc.github.io/lensmd/) ([`docs/manifesto.md`](docs/manifesto.md)), Part II of
[The Flawed Ephemeral Software Hypothesis](https://www.blackhc.net/essays/future_of_software/).

## Concepts

- **Lens:** `<name>.lens.md`, falsifiable claims (and their *why*) about the code in its
  folder, one concern per lens. A folder can have several (pricing, security, compatibility).
  A lens is not a reviewer persona: "only Stripe `pm_*` tokens enter this folder", not
  "check for SQL injection".
- **Scope:** which files a lens covers. By default this is the lens's own folder only. Lenses
  can opt into subfolders (`"**"`, `"handlers/**"`) but can **never** reach outside their
  folder.
- **Both directions:** a code change in scope triggers a check that the lens still holds. A
  lens change triggers a check that all in-scope code satisfies the new intent.
- **Lens cache:** an agent-owned map of where each claim lives and how to check it. It's stored
  **per branch in hidden git refs** (`refs/lensmd/cache/<branch>`), outside every branch's history.
  A PR inherits its base's cache and builds its own as you keep pushing. On merge, the PR's cache
  wins, and caches of deleted branches are garbage-collected. Caches are always re-verified and
  never a source of claims. Run `lensmd cache setup` once so plain `git fetch` gets them.
- **Findings:** `code-violates-lens` (lens changed, code must catch up), `drift` (code and an
  unchanged claim disagree, so a human decides which side is right), `lens-stale` (lens names
  something that no longer exists), `lens-ambiguous`.

Full format: [docs/spec.md](docs/spec.md). Naming rationale (lens vs aspect vs …):
[docs/naming.md](docs/naming.md).

## CLI

```bash
uv run lensmd list                    # lenses and their scopes
uv run lensmd which src/foo.py        # which lenses cover this file?
uv run lensmd lint                    # validate lenses/scopes (no agent)
uv run lensmd affected -v             # lenses touched by your changes (no agent)
uv run lensmd check                   # verify affected lenses (claude, codex or agy)
uv run lensmd check --agent agy
uv run lensmd check --all --force     # full audit
uv run lensmd prompt <lens>           # the exact prompt, for any other agent
uv run lensmd cache setup             # once: `git fetch` also fetches lens caches
uv run lensmd cache show <lens>        # the cache an agent would see
uv run lensmd cache push               # publish the caches your local checks refreshed
uv run lensmd copilot                 # generate Copilot path-specific instructions
uv run lensmd new src/billing/rules   # scaffold a lens
```

`lens` is a short alias for `lensmd`. Outside this repo, run `uvx lensmd check` directly from
[PyPI](https://pypi.org/project/lensmd/) (or install with `uv tool install lensmd` / `pip install lensmd`).
Requires Python ≥ 3.10 and nothing else. Agent backends: `claude` (Read/Grep/Glob only),
`codex` (read-only sandbox), `agy` (Antigravity CLI, read-only permission deny rules),
or `cmd:<anything>`.

## Presubmit

`.github/workflows/lenses.yml` runs unit tests and lint without secrets, then `lensmd check` on
the PR's affected lenses with Claude Code. Set `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN`
and make `lint` and `check` required checks (both are required on `main` here). Details, safety model and Copilot integration:
[docs/ci.md](docs/ci.md).

## Agent skills

`.agents/skills/lenses/SKILL.md` (Codex) is the same file as `.claude/skills/lenses/` (a
symlink, for Claude Code). It tells agents to read covering lenses and caches before editing,
to update lenses only for intended behaviour changes, and to run `lensmd check` before finishing.

## Status

Published on [PyPI](https://pypi.org/project/lensmd/) (v1.x, MIT licensed) and dogfooded on this
repository via [`src/lensmd/invariants.lens.md`](src/lensmd/invariants.lens.md) and
[`.github/workflows/presubmit.lens.md`](.github/workflows/presubmit.lens.md), backed by a live
canary test suite ([`.github/workflows/canary.yml`](.github/workflows/canary.yml)) against the
`claude`, `codex`, and `agy` backends. Both sandboxing fixes from the initial self-checks above are
now explicit claims in `invariants.lens.md`. (The trust boundary for CI is still push access; see
[docs/ci.md](docs/ci.md).)
