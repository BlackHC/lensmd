# lensmd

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

In the minimal toy example (`examples/bookshop/pricing.py`), changing `max(candidates)` to `sum(candidates)` leaves separate unit tests green while presubmit fails (real Codex output):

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

**Where lenses earn their keep (beyond toy arithmetic):** simple domain math belongs in types and
property tests too. Lenses pay off on semantic and negative invariants that are hard to anticipate
in unit tests. When this repo first dogfooded [`src/lensmd/invariants.lens.md`](src/lensmd/invariants.lens.md)
against itself, all unit tests were green, yet the "agents are read-only" claim immediately caught
two real sandboxing holes:
- Allowing a narrow `git diff` shell prefix still let an agent overwrite arbitrary files via `git diff --output=<file>`.
- Running `claude -p` in a checked-out PR branch would have loaded untrusted hooks and MCP servers from `.claude/settings.json`.

Similarly, [`.github/workflows/presubmit.lens.md`](.github/workflows/presubmit.lens.md) checks workflow
security properties (`pull_request_target` is forbidden, secrets never reach untrusted jobs, branch
names only enter shell scripts via env vars) directly against the YAML files.

**Why:** rules left in Slack or Jira are unversioned and noisy even when agents can search them,
while unchecked docs in the repo rot into misinformation. Deterministic checks belong in types,
linters, and tests first; lenses cover the semantic gap and force intent changes into small,
high-priority `*.lens.md` diffs for human review.
See [docs/manifesto.md](docs/manifesto.md), the draft Part II of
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
uv run lensmd check                   # verify affected lenses with claude or codex
uv run lensmd check --agent codex
uv run lensmd check --all --force     # full audit
uv run lensmd prompt <lens>           # the exact prompt, for any other agent
uv run lensmd cache setup             # once: `git fetch` also fetches lens caches
uv run lensmd cache show <lens>        # the cache an agent would see
uv run lensmd cache push               # publish the caches your local checks refreshed
uv run lensmd copilot                 # generate Copilot path-specific instructions
uv run lensmd new src/billing/rules   # scaffold a lens
```

`lens` is a short alias for `lensmd`. Elsewhere: `uvx --from git+https://github.com/BlackHC/lensmd lensmd check`
(`uvx lensmd check` once it's published to PyPI, where the name is free).
Requires Python ≥ 3.10 and nothing else. Agent backends: `claude` (Read/Grep/Glob only),
`codex` (read-only sandbox), or `cmd:<anything>`.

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

v0 prototype, dogfooded on this repository via [`src/lensmd/invariants.lens.md`](src/lensmd/invariants.lens.md)
and [`.github/workflows/presubmit.lens.md`](.github/workflows/presubmit.lens.md). Both sandboxing fixes
from the initial self-checks above are now explicit claims in `invariants.lens.md`.
(The trust boundary for CI is still push access; see [docs/ci.md](docs/ci.md).)
