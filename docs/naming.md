# Naming

There are three separate naming layers, and they don't have to share a name:

| Layer | Decision |
|-------|----------|
| File primitive | **lens**, `<name>.lens.md`, a file of **claims** |
| Tool, package and repo | **lensmd** (`pip install lensmd`, `uvx lensmd check`, `import lensmd`) |
| CLI | `lensmd`, plus the alias `lens` once installed |

This is how `pytest` runs `test_*.py` and `vale` checks prose: the tool name is
distinctive, and the file convention is short. The suffix is defined once
(`LENS_SUFFIX` in `src/lensmd/core.py`).

## Why "lens" for the file

A clean two-level hierarchy is needed: a noun for the **file**, which groups
statements by concern, and a noun for the **statements** inside it.

- Words like *claims, tenets, invariants, rules* name the items, which leaves
  no natural singular noun for the file. `pricing.claims.md` becomes "one
  claims file".
- Words like *spec, charter, contract, canon* name the container, but imply one
  complete document per folder ("the charter of `billing/`"). That works
  against a key design choice: several short, separate files in one folder
  (`pricing`, `security`, `compat`).
- **"A lens of claims"** covers both levels. A folder can have several lenses,
  each a different concern, and the check reads naturally: "look at this
  change through the pricing lens".

## The hazard: lenses as reviewer personas

The main risk with "lens" is what newcomers assume goes inside one. "Add a
security lens to `billing/`" invites a generic, portable review prompt ("check
for SQLi, auth bypass, secret logging"). Several agent repos already use
`LENS.md` or "review lens" to mean exactly that. A lensmd lens is the opposite:
**folder-local, falsifiable claims plus their rationale** ("Card PANs never enter
this folder; only Stripe `pm_*` tokens do").

Mitigation:
- Never introduce a lens as just "a perspective on code". Always say *a
  folder-local file of falsifiable claims about one concern*.
- `lensmd new` scaffolds a local-claim example and warns against reviewer
  prompts.

## Collisions considered

| Name | Collision | Consequence |
|------|-----------|-------------|
| `lens` / `lenses` | PyPI `lenses` (functional optics, which also owns `import lenses`), PyPI `lens`, PyPI `lens-cli` (ships a `lens` binary); Haskell optics; **LSP/VS Code CodeLens**; GitLens; Kubernetes Lens; Google Lens | Fine as a *file noun*, unusable as a package name. `uvx lens` can never work from PyPI. Avoid `codelens` as a project name. |
| `lenses-for-github` | Close to GitLens, which markets GitHub PR features. Undersells the tool, since nothing in the core is GitHub-specific | Repo renamed to `lensmd`. |
| `lenscheck` | An existing 2026 zero-dependency Python PR reviewer with a `lenscheck` CLI | Avoid. |
| `lensmd` | None found; free on PyPI as of 2026-11 | **Chosen.** It echoes `*.lens.md`. |

## Alternatives for the concept

| Term | Verdict |
|------|---------|
| **aspect** | Aspect-oriented programming (AspectJ, Spring AOP: *code woven into code*) and Bazel aspects. A double collision that also suggests the wrong idea. |
| **charter** | The best fallback; `charter` and `charters` are free on PyPI. Too heavy for a 12-line file about `_apply()`, and it implies one per folder. |
| **pact** | Short, two-sided and binding, but taken by Pact contract testing. |
| **gauge** | A good metaphor (several go/no-go gauges on one part), but taken by Thoughtworks Gauge, which is itself a Markdown spec tool. |
| **brief** | Handles short, multiple and rationale, but sounds like a kickoff input, not a standing rule enforced years later. |
| **rubric** | Invites fuzzy 1–5 LLM-judge scoring instead of crisp falsifiable claims. |
| **facet** | Sounds like faceted search; says nothing about checking. |

## Vocabulary

- **lens**: a `*.lens.md` file of claims about code in its folder, on one concern.
- **claim**: one falsifiable statement in a lens.
- **scope**: the files a lens covers, always inside the lens's folder. A file
  is **covered** or **uncovered**, and **lens coverage** works like test
  coverage. (Not "lensed", which sounds like gravitational lensing.)
- **lens check**: an agent verifying a lens against code.
- **lens cache**: `.lenses/<name>.cache.md`, agent-generated hints (a claim →
  code map and shortcuts). It has a generated banner and is never a source of
  claims.
- **Finding kinds:**
  - `code-violates-lens`: the lens was changed, so the direction is known and
    the code must catch up.
  - `drift`: code and an unchanged claim disagree. The agent can't know whether
    it's a bug or an intended rule change, so a human decides.
  - `lens-stale`: the lens names something that was renamed or removed.
  - `lens-ambiguous`: a claim can't be checked as written.
