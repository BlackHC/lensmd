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
  scope/exclude patterns with `..`, absolute paths, drive letters, backslashes or
  empty segments are rejected when the lens is parsed, `Lens.covers()` only
  matches paths under the lens's folder, and `lens lint` reports in-scope
  symlinks that resolve outside the folder.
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

- An agent answer that cannot be parsed, or that has an unknown verdict, is an
  `error`, never a pass. A `pass` that lists any `error`-severity finding is
  downgraded to `fail`. `lens check` exits non-zero unless every checked lens
  passed.

## Agents are read-only

- The Claude backend gives the agent only Read, Grep and Glob (no Bash: even
  "read-only" git subcommands accept `--output=<file>`), and never loads the
  checked-out repo's project/local settings (hooks, plugins) or MCP servers,
  since that code may come from an untrusted PR; the Codex backend runs
  in the `read-only` sandbox. The generic `cmd:` backend is the caller's
  responsibility and is documented as unsandboxed.
- `lensmd check` writes into the working tree only (a) lens caches, when
  `--write-cache` is passed, and (b) the files named by `--report`/`--summary`.
  Lens caches are written with a generated banner, and the banner is stripped
  before a cache is shown to an agent. Its pass cache lives in the git
  directory. `lensmd new` and `lensmd copilot` are
  the only other commands that write files. `lens copilot` only removes files it
  generated itself (recognised by its marker comment).
- Finding kinds stay neutral where the evidence is: a disagreement with an
  unchanged claim is `drift`, never attributed to one side; only a changed
  lens yields `code-violates-lens`.
