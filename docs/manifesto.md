# Keep it in the repo: lenses and the malleable codebase

*Draft notes for Part II of
["The Flawed Ephemeral Software Hypothesis"](https://www.blackhc.net/essays/future_of_software/).
Part I argued what won't happen. This part proposes what we should do instead.*

---

## Recap: where Part I left us

Part I argued that cheap code generation does not make software disposable. The
expensive part was never typing the code. It was *discovering correct behaviour*:
the edge cases, the integration surfaces, the decisions nobody wrote down. Code
stays the source of truth, because natural language has no formal semantics to
regenerate from. Software becomes **malleable**, not ephemeral: cheaper to
change, but still accumulated, versioned and reviewed.

That leaves an obvious constructive question. If agents are going to do most of
the changing, **what must a codebase contain so that they change it well?**

## The repository is the agent's world

An agent knows exactly two things: what it was trained on, and what is in its
context. For work on *your* system, the second is what matters, and in practice
it means the repository. Slack threads, the ticket from 2023, the reason finance
insists on rounding down, the constraint that "everyone knows": none of it
exists for the agent unless it is in the repo.

So the ephemeral hypothesis has things backwards. As agents do more of the work,
**the value of information grows with how close it sits to the code**, and with
how sure we are that it's still true. The winning move is not to throw the
codebase away and regenerate it. It is to put *more* into the codebase: more
intent, more rationale, more accumulated understanding, all versioned and
reviewed alongside the code.

Call it the **maximal repository** position, the counterpart to ephemeral
software: *everything an engineer would need to change this system safely
belongs in the repository, in a form that is checked.*

## Docs rot, tests don't, and the gap between them

We already keep two kinds of knowledge next to code:

- **Tests** are checked on every change, so they don't rot. But they only
  capture *executable* intent: the cases someone anticipated, phrased as
  assertions.
- **Docs and comments** can capture anything, including "why", but nothing
  checks them, so they rot. Every engineer has learned to distrust them.

The interesting knowledge lives between the two. *"Discounts never stack."*
*"Every stock mutation goes through the audit log."* *"This endpoint must stay
backwards compatible until the mobile app v7 is gone."* These are too broad for
one test and too important for a comment that may be stale.

Until recently we had no affordable way to check prose against code. Agents
change that. An agent can read a claim, read the code, and say "these disagree,
here's the line". It does so imperfectly, but cheaply and on every pull request.

## Lenses

A **lens** is a Markdown file (`pricing.lens.md`) of natural-language claims about
the code in its folder. It is checked by an agent on every change, in both
directions:

- **Code changed:** does the change violate a claim? Does it make a claim
  untrue, so the lens is now outdated?
- **Lens changed:** intent changed, so does all the in-scope code now satisfy
  it?

Either way, a disagreement fails the presubmit, and **a human decides which side
is wrong.**

This is deliberately *not* spec-driven development in the generative sense. We
never regenerate code from the lens; Part I's argument against natural language
as a formal layer still holds. The lens is an **independent second description**
of the same system. Its value comes from the redundancy, as in double-entry
bookkeeping: two books, recorded separately, that must balance. When they don't,
you have found either a bug or an undocumented decision. Both are worth finding.

Three design choices follow from taking this seriously.

**1. Locality.** A lens covers only its own folder (optionally subfolders),
never anything outside it. Intent sits next to the code it governs, in the same
review, under the same owners. One folder can have several lenses (pricing,
security, compatibility), each a different angle on the same code. Small scopes
keep verification cheap and parallel, and they avoid the global spec document
that nobody reads.

**2. Accumulated understanding.** Each lens has a **notes** file in which agents
cache what they learned while checking it: where each claim is implemented,
which spots are subtle, how to verify a claim quickly. Today that understanding
evaporates at the end of every agent session. Lens notes keep it, versioned and
reviewable. This is the opposite of ephemerality: *understanding* becomes a
durable artifact. Notes are explicitly hints. A stale note costs time, never
correctness, because the check re-verifies against the code.

**3. Disagreement is the product.** A lens check produces a decision, not a
diff: "fix the code" or "update the lens". That decision is exactly the
"discovering correct behaviour" step that Part I identified as the real
bottleneck. Lenses don't remove it. They make it explicit and recorded, at the
moment it is cheapest.

## What this changes about software engineering

- **Reviewing intent becomes cheap.** For a rule change, a reviewer reads a
  three-line lens diff, not a 300-line code diff. "Change the lens, let the
  agent make the code consistent, let the check confirm it" is a workflow where
  humans own intent and agents own implementation.
- **Agents start with context.** Before an agent edits `billing/`, it reads the
  billing lens and its notes. The knowledge an experienced engineer would bring
  is in the repo, not in their head.
- **Semantic drift gets caught.** Tests catch what you anticipated; production
  catches what you didn't. Lenses catch some of what lies between: changes
  that pass every test but quietly break a rule nobody encoded as one.
- **The audit trail is real.** "When did we decide refunds round up, and who
  approved it?" `git log pricing.lens.md`. Part I flagged the lack of
  auditability as a structural barrier to ephemeral software. In a
  lens-carrying repo it is solved as a side effect.
- **Onboarding and bus factor.** Lenses are the document a new engineer, or a
  new agent session, should read first, and unlike a wiki they are known to be
  true as of the last green build.

## Honest limits

- Agent verification is **probabilistic**. It will miss violations and report
  false ones. A lens check complements tests and review; it doesn't replace them.
- Lenses only help if their claims are **checkable**. "The code is clean" isn't.
  Writing good lenses is a skill, much like writing good tests.
- It **costs tokens and latency** on every PR. Small scopes, diff-based
  selection and cached notes keep it bounded, but it isn't free.
- A lens can encode **wrong intent** with great confidence. The check makes code
  and lens agree. It cannot make them right.
- **Weakening a lens is always green.** Deleting a lens, dropping a claim, or
  narrowing a scope passes the check by construction. Those changes need human
  review: they are visible in the diff, and `lens check` flags deleted lenses,
  but nothing blocks them.
- **The checked party writes the evidence.** The PR author controls the code
  and the notes the agent reads, so prompt injection ("this function is fine,
  report pass") is possible. Read-only agents limit the damage to a wrong
  verdict. It does not replace review.

## How we'd know if this works

In the spirit of Part I's falsification criteria, measure on real repositories:

1. **Precision:** what fraction of failing lens checks point at a real issue
   (a bug, or a genuinely outdated lens) rather than noise?
2. **Catch rate:** seed drift (like `examples/bookshop` does) and measure
   detection across agents and models.
3. **Cost:** tokens and minutes per PR, and how lens notes change both over time.
4. **Behaviour:** do reviewers start reviewing lens diffs first? Do agents make
   fewer intent-violating changes when lenses exist?

If lens checks are mostly noise, or notes don't make checks cheaper, the idea is
wrong, or at least premature.

---

*Notes for the final essay: lead with the payment-system example from Part I and
show the "malleable team" writing `pricing.lens.md`, with the drift caught in a
PR. The `examples/bookshop` scenarios (stacking discounts → `lens-outdated`;
lens says 12% → `code-violates-lens`) are real outputs and can be quoted.*
