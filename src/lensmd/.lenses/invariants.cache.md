<!-- lensmd cache for src/lensmd/invariants.lens.md: agent-generated hints, rewritten by `lensmd check --write-cache`. Not a source of claims; edit the lens instead. -->

# Notes: src/lensmd/invariants.lens.md

## Claim map
- **Stdlib only**: grep `^\s*(import|from) ` in src/lensmd/*.py. Imports are stdlib (json, os, re, shlex, shutil, subprocess, tempfile, dataclasses, pathlib, argparse, sys, time, concurrent.futures, hashlib) plus relative imports. `__init__.py` has no imports. pyproject (out of scope) has requires-python >=3.10, dependencies = [] and scripts `lensmd` and `lens` (alias, so "lens lint" etc. are valid names).
- **Pattern validation**: core.py:validate_pattern, called in parse_lens on scope+exclude. It rejects empty patterns, `\\`, a leading `/`, `^[A-Za-z]:`, `..` segments, empty segments and a trailing `/`.
- **covers() confined**: core.py:Lens.relative uses the prefix folder+"/" and returns None outside the folder. A root lens (folder "") covers the whole repo, which is intended.
- **Symlink lint**: core.py:symlink_escapes. cli.py:cmd_lint reports it as an error (exit 1).
- **Default scope**: core.py:DEFAULT_SCOPE = ("*",). glob_to_regex turns `*` into `[^/]*`.
- **Metadata excluded**: core.py:is_lens_metadata (name endswith LENS_SUFFIX, or META_DIR ".lenses" in the path parts), checked in Lens.covers.
- **LENS_SUFFIX**: core.py:17. check.py and cli.py import it. The only other "lens.md" hits are core.py:3 (docstring) and :154 (comment). Check with `grep -n "lens.md" src/lensmd/*.py`.
- **Both directions**: check.py:affected_lenses (`lens.path in ch.paths`, plus covers() for every path). git.py:Change.paths returns (old, new) for R/C. git.changes uses -M and appends untracked files when head is None. deleted_lenses is used by `affected` and produces a warning in cmd_check.
- **Fail closed**: check.py:to_result returns error for obj None, an unknown verdict or non-list/non-dict findings, and turns a pass with error findings into fail. check.py:verify maps TimeoutExpired/OSError/ValueError to error. cli.py:cmd_check returns 1 if any verdict != pass (cached passes count as pass) and 0 if there are no targets. It returns 2 on lens parse errors or when no agent is found.
- **Read-only agents**: check.py:READ_ONLY_TOOLS = [Read, Grep, Glob]. run_claude passes `--tools`, `--allowedTools`, `--permission-mode dontAsk`, `--setting-sources user` and `--strict-mcp-config`. run_codex uses `--sandbox read-only`. The run_command docstring says "UNSANDBOXED".
- **Tool writes**: grep `write_text|open\(|unlink|mkdir`. cmd_check writes caches only when args.write_cache is set and the verdict is pass/fail, through check.py:render_cache (CACHE_BANNER). build_prompt calls strip_banner before showing a cache. _write_reports writes --report and appends to --summary (or $GITHUB_STEP_SUMMARY). Ctx.save_pass_cache writes git.git_dir() (`rev-parse --absolute-git-dir`)/lensmd-pass-cache.json. The other writers are cmd_new and cmd_copilot (cmd_copilot unlinks orphans only if they contain COPILOT_MARK). run_codex writes only into a TemporaryDirectory.
- **Neutral kinds**: check.py PROMPT_TEMPLATE plus INSTR_LENS_CHANGED (added/edited claims -> code-violates-lens, others -> drift) and INSTR_CODE_CHANGED (drift / lens-stale). cli.py:copilot_files text also says drift. Not enforced in to_result.

## Tricky spots
- Prefix allow-rules like `Bash(git diff:*)` still permit `--output=<file>`, which is why Bash is excluded entirely.
- Ctx always loads lenses from the working tree, even when --head is given.
- cmd_copilot overwrites any file at a generated path (lens--*.instructions.md) whether or not it has the marker. Only *removal* is marker-gated, and that is all the claim covers.
- validate_pattern allows `.` segments. They match only a literal "." and are harmless.
- git.diff --no-index for untracked files writes to stdout only.
- to_result: `findings or []` means a falsy non-list (e.g. "") becomes []. A truthy non-list is an error. The severity match is case-sensitive ("error").
- An exception that escapes pool.map crashes with a non-zero exit, which is still fail-closed.
