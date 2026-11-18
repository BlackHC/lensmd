# Notes: src/lenses/invariants.lens.md

## Claim map
- **Stdlib only**: grep `^\s*(import|from) ` in src/lenses/*.py. Imports are stdlib only (json, os, re, shlex, shutil, subprocess, tempfile, dataclasses, pathlib, argparse, sys, time, concurrent.futures, hashlib) plus relative imports. __init__.py has no imports (it defines __version__). requires-python lives in pyproject.toml (out of scope).
- **Pattern validation**: core.py:validate_pattern, called in parse_lens on scope+exclude. It rejects empty patterns, `\\`, a leading `/`, drive letters `X:`, `..` segments, empty segments and a trailing `/`.
- **covers() confined**: core.py:Lens.relative uses a folder+"/" prefix and returns None outside the folder. A root lens (folder "") covers the whole repo, which is intended.
- **Symlink lint**: core.py:symlink_escapes, reported as an error (exit 1) in cli.py:cmd_lint.
- **Default scope**: core.py:DEFAULT_SCOPE = ("*",). glob_to_regex turns `*` into `[^/]*`.
- **Metadata excluded**: core.py:is_lens_metadata (name endswith LENS_SUFFIX, or ".lenses" in the path parts), checked in Lens.covers.
- **LENS_SUFFIX**: defined in core.py:17. check.py and cli.py import it. The other "lens.md" hits are core.py:3 (docstring) and :154 (comment). Re-check: `grep -n "lens.md" src/lenses/*.py`.
- **Both directions**: check.py:affected_lenses (`lens.path in ch.paths`, plus covers() for every path). git.py:Change.paths returns (old, new) for R/C. git.changes uses -M and appends untracked files when head is None. deleted_lenses is used only by `lens affected`.
- **Fail closed**: check.py:to_result returns error for obj None, an unknown verdict or non-dict findings, and turns a pass with error findings into fail. check.py:verify maps TimeoutExpired/OSError/ValueError to error. cli.py:cmd_check returns 1 if any verdict != pass (cached passes count as pass), and returns 2 on lens parse errors or when no agent is found.
- **Read-only agents**: check.py:READ_ONLY_TOOLS = [Read, Grep, Glob]. run_claude passes `--tools`, `--allowedTools`, `--permission-mode dontAsk`, `--setting-sources user` and `--strict-mcp-config`. run_codex uses `--sandbox read-only`. The run_command docstring says "UNSANDBOXED".
- **Tool writes**: cmd_check writes notes only if args.write_notes is set and the verdict is pass/fail. _write_reports writes --report and appends to --summary (or $GITHUB_STEP_SUMMARY), even when no lenses are affected. The cache is Ctx.cache_path = git.git_dir() (`rev-parse --absolute-git-dir`) / lenses-cache.json. Other writers: cmd_new (the lens file) and cmd_copilot (writes stale files, unlinks orphans only if they contain COPILOT_MARK). run_codex uses a TemporaryDirectory. Re-check: grep `write_text|open\(|unlink|mkdir`.

## Tricky spots
- Prefix allow-rules like `Bash(git diff:*)` still permit `--output=<file>`, which is why Bash is excluded entirely.
- Ctx always loads lenses from the working tree, even when --head is given.
- `lens check` does not report deleted lenses; only `lens affected` does (not a violation).
- cmd_copilot overwrites any file at a generated path (lens--*.instructions.md) whether or not it has the marker. Only *removal* is marker-gated, and that is all the claim covers.
- validate_pattern allows `.` segments; they match only a literal "." and are harmless.
- git.diff --no-index for untracked files writes to stdout only.
