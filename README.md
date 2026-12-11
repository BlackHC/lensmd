# lensmd

**`*.lens.md`: folder-local files of falsifiable claims that live next to the code, checked by
agents on every pull request.**

```
examples/bookshop/
  pricing.py
  pricing.lens.md          ← "Discounts never stack: only the single largest applies."
```

Change `max(candidates)` to `sum(candidates)` and the presubmit fails (real Codex output):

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

**Why:** agents only know what's in the repository. Tests are checked but only capture
executable intent. Docs capture intent but rot. Lenses are the checked middle ground.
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

v0 prototype. The repo dogfoods itself: `src/lensmd/invariants.lens.md` and
`.github/workflows/presubmit.lens.md`. The first self-checks found real issues in the tool:
"read-only" `git diff` can write files via `--output=`, and `claude -p` would have loaded hooks
from the checked-out `.claude/settings.json`. Both are fixed, and each fix is now a claim in a lens.
(The trust boundary for CI is still push access; see [docs/ci.md](docs/ci.md).)
