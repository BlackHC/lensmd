# Naming: lens, aspect, or something else?

**Recommendation: `lens` / `*.lens.md`.** Keep the suffix in one constant
(`LENS_SUFFIX` in `src/lenses/core.py`) so a rename stays cheap until the
concept is public.

## What the name has to carry

1. **Several per folder.** One folder can have a security lens, a pricing lens
   and an API-compatibility lens, each looking at the same code for a different
   reason.
2. **Partial by design.** A lens is not the full spec. It is the part of the
   intent someone cared enough to write down.
3. **Checking is the point.** You *look at* the code through it, and you *check*
   the code against it.
4. **Short, and usable as a noun, adjective and file suffix.** "Lensed code",
   "lens check", "this folder has no lens", `pricing.lens.md`.

## Candidates

| Term | Fit | Collisions / problems |
|------|-----|------------------------|
| **lens** | Strong on 1–4. "Looking at code through the pricing lens" reads naturally. Several lenses on one object is the native metaphor. | FP optics (Haskell `lens`), mostly a different audience. **GitLens** (VS Code). "Lenses for GitHub" sits very close to it, so pick a different product name if this goes public. Kubernetes "Lens" IDE. Google Lens. |
| **aspect** | Good on 1 ("aspects of the system"). | **Aspect-oriented programming** owns this word in software: AspectJ and Spring AOP aspects are *code woven into code*, which is the opposite idea. **Bazel aspects** also exist. Double collision, poor searchability. Not recommended. |
| facet | Like lens, fewer collisions. | Weak: sounds like UI filtering (faceted search). Says nothing about checking. |
| charter | Conveys authority and a folder-local mandate ("the charter of `billing/`"). | Implies one per folder. Heavier, more bureaucratic. Best alternative if collisions with "lens" become a problem. |
| tenets / invariants | Precise for hard rules. | Too narrow. Lenses also hold rationale, intent and "why". "Invariant" suggests something formally checked. |
| claims | Honest about epistemics. | Generic; awkward as a file suffix (`.claims.md`). |

## A real tension with "lens"

A lens is a passive thing you look through, but these files are **normative**:
CI fails when the code disagrees with them. That is acceptable, because the
check is literally "look at the change through this lens". Still, the docs should
say clearly that a lens is *binding* until someone edits it.

## Suggested vocabulary

- **lens**: a `*.lens.md` file with claims about code in its folder.
- **scope**: the files a lens covers; always inside the lens's own folder.
- **lens check**: an agent verifying a lens against code, in either direction.
- **lens notes**: an agent's cached insights for one lens
  (`.lenses/<name>.notes.md`), always treated as hints.
- **drift**: code and lens disagree. It is resolved by a human choosing which
  side is right.
