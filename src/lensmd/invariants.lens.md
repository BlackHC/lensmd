---
title: lensmd tool invariants
scope: ["*.py"]
---

# lensmd tool invariants

lensmd is the thing that enforces lenses, so it gets one too.

## Dependencies

- The package uses only the Python standard library (Python ≥ 3.10). No
  third-party imports, so `uvx`/`pipx` installs are instant and CI needs nothing
  beyond Python and an agent CLI.

## Scope is folder-confined

- A lens's scope can never reach outside the folder that contains the lens:
  scope/exclude patterns with `.`, `..`, absolute paths, drive letters,
  backslashes or empty segments are rejected when the lens is parsed,
  `Lens.covers()` only matches paths under the lens's folder, and both
  `lens lint` and `lens check` reject in-scope symlinks that resolve outside
  the lens folder or outside the lens's scoped file set.
- Default scope (no `scope:` key) is the files directly in the lens's folder,
  not its subfolders.
- Lens files (`*.lens.md`) and lens caches (anything under a `.lenses/` directory) are
  never part of any lens's scope.
- The `.lens.md` suffix is defined once (`LENS_SUFFIX`); no other module
  hard-codes it.

## Both directions

- A lens is selected for checking when the lens file itself changed, or when
  any in-scope path changed. Renames count both the old and new path; deleted
  files count too.

## Fail closed

- A full-check agent answer that cannot be parsed, or that has an unknown
  verdict, is an `error`, never a pass (a witness judge's unparseable or
  unknown-verdict answer escalates to a full check). All agent backends
  (`run_claude`, `run_codex`, `run_agy`, and `run_command`) fail closed on
  non-zero exit status, `run_claude` also fails closed on `is_error: true`,
  and `run_agy` also fails closed on non-`SUCCESS` result status. A `pass`
  that lists any `error`-severity finding is downgraded to `fail`. `lens check`
  exits non-zero unless every checked lens passed.

## Agents are read-only

- The Claude backend gives the agent only Read, Grep and Glob (no Bash: even
  "read-only" git subcommands accept `--output=<file>`), and never loads the
  checked-out repo's project/local settings (hooks, plugins) or MCP servers,
  since that code may come from an untrusted PR; the Codex backend runs
  in the `read-only` sandbox; the Antigravity (`agy`) backend passes session
  `--settings` that deny `write_file(*)`, `command(*)`, `mcp(*)`, `read_url(*)`,
  `execute_url(*)`, and `read_file` on `.git` (both relative and resolved
  absolute git directory paths) and disable non-workspace access (note: `agy`
  has no CLI flag to suppress workspace hooks in already-trusted repos). The
  generic `cmd:` backend is the caller's responsibility and is documented as
  unsandboxed.
- In witness-verification mode (`--verify-witness`), the harness first checks
  that the witness matches the lens's content fingerprint, re-reads every cited
  line range strictly from the lens's fingerprinted in-scope file list, and
  executes any declared read-only witness searches (`scope` or `diff_added`) in
  Python with no shell over that same fingerprinted in-scope file list
  (rejecting out-of-scope paths, the lens file itself, gitignored files,
  `.git/*`, `.`, `..`, invalid globs/regexes, timeouts, and symlink escapes)
  before calling the judge without tools (`--tools ""` for Claude;
  `read_file(*)` also denied and `--disable-slash-commands` for `agy`).
  Backends without a tool-free mode (`codex`, `cmd:`), unparseable or
  unknown-verdict judge output, invalid witnesses, or an `escalate` verdict
  fail closed by escalating to a full agentic check.
- `lensmd check` writes into the working tree only the files named by
  `--report`/`--summary`. Its pass cache lives in the git directory and, per
  branch, in the hidden cache refs (never in any branch's tree); cached passes
  only match when the content fingerprint, agent, model, and effort all match
  (backends without effort support normalize ignored `effort` to `None`, under
  `--verify-witness` only CI-origin passes skip the judge and witness-judged
  ones must also match judge model/effort, `--strict` requires a `strict`
  pass, `--fail-on-warning` requires a warning-free pass, and `--audit-witness`
  on tool-free backends requires a witness-judged pass matching judge
  model/effort), a re-check ending in `fail` or `uncertain` records a negative
  git-dir entry that blocks prior passes for that fingerprint and configuration
  (until that lens's single git-dir record is replaced) and, unless
  `--no-write-cache`, dirty in-scope files (or `HEAD` or in-scope content
  differing between the start and end of the check), or no branch name is known (e.g.
  detached HEAD outside GitHub Actions), removes any local ref pass/witness
  (while transient `error` verdicts clear any git-dir `pass` entry—preserving
  negative tombstones—and, under the same conditions, remove any local ref
  pass/witness without tombstoning a valid remote pass), and `--force` bypasses
  cached passes and witnesses.
  `--fail-on-warning` (also implied by `--strict`) downgrades any `pass` with
  warning-severity findings to `fail`; `--clean` fails before checking if the
  working tree or index has any uncommitted or untracked changes;
  `--audit-witness` (also implied by `--strict`) hydrates newly produced
  passing witnesses locally and, on tool-free backends, runs the tool-free
  judge on them (other backends are audited by hydration only; retrying the
  prover up to `--witness-retries` times on hydration failure or escalation,
  and failing if still rejected).
  `lensmd new` and `lensmd copilot` are the only other commands that write
  working-tree files. `lensmd copilot` only removes files it generated itself
  (recognised by its marker comment).

## Lens caches live in hidden git refs

- Lens caches are never stored in any branch's tree. Each branch's cache is a
  sparse, parentless snapshot commit at `refs/lensmd/cache/<branch>` on the
  remote. Fetched copies live under `refs/lensmd/origin/`, and unpushed local
  writes under `refs/lensmd/local/`.
- `lensmd check` never writes cache, pass, or witness entries into
  `refs/lensmd/local/<branch>` (and marks report rows `dirty: true` so
  `cache push --from-report` skips them) for a lens whose file or in-scope
  files have uncommitted or untracked changes, or when `HEAD` or the lens's
  in-scope content differs between the start and end of the check (those runs
  only update the clone-local git-dir pass cache), so branch cache refs only
  ever hold committed snapshots.
- Reads fall back per file: the branch's cache, then the base branch's. Within
  a branch, local writes are preferred over fetched ones unless the fetched copy
  is provably newer (computed at a descendant commit, per its banner or JSON
  `commit` field). `cache push` never replaces a provably newer server copy;
  `cache merge` lets the merged PR branch win except where the base branch's
  copy is provably newer (computed at a descendant commit).
- Caches are keyed by the remote branch name (the upstream of the local
  branch), except that a branch tracking the base branch under a different
  local name is keyed by its local name, so unmerged work is never written to
  the base branch's cache.
- Inside a snapshot, files are stored under `files/` (GitHub rejects
  workflow-token pushes of trees with `.github/workflows/*` at the root).
- Fetching never modifies `refs/lensmd/local/*`, so it can't discard unpushed
  writes. It never prompts for credentials and is time-limited. During
  `lensmd check` a failed fetch is only a warning; caches are hints, so an
  unreachable remote never fails or blocks a check.
- Whenever a cache is shown (prompt or `cache show`), it comes with its
  freshness relative to the code being checked: current, N commits behind,
  diverged, or commit unknown. It also lists the lens and in-scope files that
  changed since the cache's commit.
- Remote updates are compare-and-swap (`--force-with-lease`) with retries, and
  overlay files rather than replacing the snapshot, so concurrent writers never
  lose each other's files.
- Only paths matching `<folder>/.lenses/<name>.cache.md`,
  `<folder>/.lenses/<name>.pass.json`, or
  `<folder>/.lenses/<name>.witness.json` (no `..`) are ever stored. Publishing
  from a report also requires each cache, pass, or witness path to match the
  lens it claims to belong to; pass and witness records require a `pass`
  verdict and a valid SHA-256 fingerprint (and witnesses require valid
  non-empty evidence).
- `cache drop` refuses protected branches (the base, `main`, `master`) and
  keeps the cache of a branch that still exists unless forced.
- Caches are written with a generated banner recording the commit they were
  computed at. The banner is stripped before a cache is shown to an agent.
- Finding kinds stay neutral where the evidence is: a disagreement with an
  unchanged claim is `drift`, never attributed to one side; only a changed
  lens yields `code-violates-lens`.
