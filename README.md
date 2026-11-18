# Lenses

**Natural-language claims that live next to the code, checked by agents on every pull request.**

```
examples/bookshop/
  pricing.py
  pricing.lens.md          ← "Discounts never stack: only the single largest applies."
  .lenses/pricing.notes.md ← what the last agent learned while checking it
```

Change `max(candidates)` to `sum(candidates)` and the presubmit fails (Codex output, abridged):

```
❌ examples/bookshop/pricing.lens.md: fail — The changed code now stacks member and bulk discounts…
   [error/lens-outdated] examples/bookshop/pricing.py:35
     claim: "Discounts never stack: when several apply, only the single largest one is used."
     suggestion: If stacking is the intended new rule, update the lens… otherwise restore max(candidates).
```

Edit the lens to say the member discount is 12% while the code says 10%, and it fails the
other way (`code-violates-lens` at `pricing.py:7`). Either way a human decides which side
is right. These are real outputs from Codex and Claude on this repo.

**Why:** agents only know what's in the repository. Tests are checked but only capture
executable intent. Docs capture intent but rot. Lenses are the checked middle ground.
See [docs/manifesto.md](docs/manifesto.md), the draft Part II of
[The Flawed Ephemeral Software Hypothesis](https://www.blackhc.net/essays/future_of_software/).

## Concepts

- **Lens:** `<name>.lens.md`, Markdown claims about code in its folder. A folder can have
  several lenses (pricing, security, compatibility).
- **Scope:** which files a lens covers. By default this is the lens's own folder only. Lenses
  can opt into subfolders (`"**"`, `"handlers/**"`) but can **never** reach outside their
  folder.
- **Both directions:** a code change in scope triggers a check that the lens still holds. A
  lens change triggers a check that all in-scope code satisfies the new intent.
- **Notes:** `.lenses/<name>.notes.md`, an agent's cached map of where each claim lives
  and how to check it. These are hints, always re-verified, and committed and reviewed like code.

Full format: [docs/spec.md](docs/spec.md). Naming rationale (lens vs aspect vs …):
[docs/naming.md](docs/naming.md).

## CLI

```bash
uv run lens list                    # lenses and their scopes
uv run lens which src/foo.py        # which lenses cover this file?
uv run lens lint                    # validate lenses/scopes (no agent)
uv run lens affected -v             # lenses touched by your changes (no agent)
uv run lens check                   # verify affected lenses with claude or codex
uv run lens check --agent codex --write-notes
uv run lens check --all --force     # full audit
uv run lens prompt <lens>           # the exact prompt, for any other agent
uv run lens copilot                 # generate Copilot path-specific instructions
uv run lens new src/billing/rules   # scaffold a lens
```

Install elsewhere: `uv tool install git+https://github.com/BlackHC/lenses-for-github`.
Requires Python ≥ 3.10 and nothing else. Agent backends: `claude` (Read/Grep/Glob only),
`codex` (read-only sandbox), or `cmd:<anything>`.

## Presubmit

`.github/workflows/lenses.yml` runs unit tests and lint without secrets, then `lens check` on
the PR's affected lenses with Claude Code. Set `ANTHROPIC_API_KEY` or `CLAUDE_CODE_OAUTH_TOKEN`
and make `lenses / check` a required check. Details, safety model and Copilot integration:
[docs/ci.md](docs/ci.md).

## Agent skills

`.agents/skills/lenses/SKILL.md` (Codex) is the same file as `.claude/skills/lenses/` (a
symlink, for Claude Code). It tells agents to read covering lenses and notes before editing,
to update lenses only for intended behaviour changes, and to run `lens check` before finishing.

## Status

v0 prototype. The repo dogfoods itself: `src/lenses/invariants.lens.md` and
`.github/workflows/presubmit.lens.md`. The first self-checks found real issues in the tool:
"read-only" `git diff` can write files via `--output=`, and `claude -p` would have loaded hooks
from the checked-out `.claude/settings.json`. Both are fixed, and each fix is now a claim in a lens.
(The trust boundary for CI is still push access; see [docs/ci.md](docs/ci.md).)
