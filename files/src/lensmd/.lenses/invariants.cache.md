<!-- lensmd cache for src/lensmd/invariants.lens.md @ c3047367e9f8: agent-generated hints, rewritten by `lensmd check`. Not a source of claims; edit the lens instead. -->

# Lens cache: lensmd tool invariants

Where each claim lives (src/lensmd/). core, backends, git, cache, check and cli were re-read in full at the 1.4.0 version bump, and the symbols below re-verified.

- **Stdlib only**: grep `^\s*(import|from)\s` over `*.py`; `__init__.py` has no imports. `check._REGEX_WORKER_CODE` also holds an import line (json, re, sys, time).
- **Scope confinement**: `core.validate_pattern` (called in `parse_lens`; also for witness search globs), `Lens.relative` (rejects absolute, backslash, `.`/`..`/empty segments) / `covers`, `symlink_escapes`, used by `cli.cmd_lint` and `cmd_check`.
- **Default scope / metadata excluded**: `core.DEFAULT_SCOPE`, `glob_to_regex`, `is_lens_metadata` in `covers`.
- **LENS_SUFFIX**: core.py; other literal hits are a docstring and a comment in core.py.
- **Both directions**: `check.affected_lenses`, `git.changes`, `Change.paths`.
- **Fail closed**: `check.to_result`, `to_witness_result`, `_parse_findings`, `Finding.from_json` (severity must be error/warning), `_run_verification`; `cmd_check` return code. On non-zero exit `run_claude`/`run_agy` raise `AgentError`; `run_codex`/`run_command` return `None`, which becomes `error`.
- **Read-only agents** (backends.py): `run_claude` + `READ_ONLY_TOOLS`, `run_codex`, `AGY_BASE_DENY`/`AgySettings`/`_agy_settings`, `run_command` docstring.
- **Witness mode**: `cli.Ctx.find_witness`, `check.hydrate_witness`, `_read_scoped_file`, `cache.sanitize_evidence`/`_sanitize_search`, `check.verify_witness` + `backends.TOOL_FREE_AGENTS`, `no_tools` in `run_claude`/`run_agy`, escalation in `cmd_check.work`.
- **Witness searches**: `check._prepare_search`, `_diff_added_lines`, `_run_literal_search`, `_run_regex_batch` (isolated child, argv list, empty env, timeout), `_format_search_block`.
- **Working-tree writes**: `cli._write_reports`, `cmd_new`, `cmd_copilot` (`COPILOT_MARK`); `Ctx.save_pass_cache` writes in the git dir; backends write only to temp dirs.
- **Pass matching**: `cache.PassRecord.matches` (`require_strict`, `require_no_warnings`, `require_witness_audit`) -> `matches_config`; `Ctx.find_pass_hit` uses `match_kw` for passes and the looser `cfg_kw` for negative records.
- **Strict / fail-on-warning / audit / clean**: flag resolution at the top of `cmd_check`; `_apply_fail_on_warning`; audit and retry loop in `cmd_check.work`; `--clean` uses `git.dirty_paths`; prompts `INSTR_STRICT`, `retry_feedback`.
- **Dirty protection**: `lens_dirty` in `cmd_check` (HEAD vs start, fingerprint re-computed, dirty paths before and after) gates snapshot updates and removals; `Result.dirty`; `_parse_report_pass_base` and `_caches_from_rows` skip dirty rows.
- **Hidden refs**: `cache.*_NS`, `make_snapshot` (`read-tree --empty`, no `-p`), `STORE_PREFIX`.
- **Read fallback / push / merge**: `cache.lookup`, `_lookup_json`, `_prefer`, `strictly_older`, `_snapshot_commit`; `_overlay_newer` shared by `push_files` and `merge`. `push_local` deletes the local ref only if its sha is unchanged.
- **Branch keying**: `cache.current_branch`, `base_branch`.
- **Fetch / non-interactive**: `cache._git_remote`, `_noninteractive_env`; `Ctx.fetch_caches`.
- **Freshness**: `cache.staleness`, `describe_staleness`; callers `check.build_prompt`, `cli.cmd_cache` show.
- **CAS / overlay**: `cache.update_remote`, `_push` (matches "stale info"), `_fetch_snapshot`.
- **Path validation**: `cache.valid_*_path` (`\Z` anchored), `cli._caches_from_rows`, `_passes_from_rows`, `_witnesses_from_rows`, `_SHA256_RE`.
- **Drop**: `cache.drop`; protected set in `cmd_cache`.
- **Banner**: `check.render_cache`, `strip_banner`, `cache.BANNER_RE` (lens paths may contain spaces).
- **Finding kinds**: `FINDING_KINDS_GUIDE` (both prompts), `INSTR_*`.

Tricky spots:
- `--strict` implies fail-on-warning and audit-witness, with 1 retry by default. A judge `fail` in the audit is not retried; missing evidence, failed hydration and escalation are.
- A pass from an existing witness under `--verify-witness` returns before the audit loop (it is not newly produced).
- Published report passes carry `no_warnings` but not `strict`, so they do not satisfy `--strict`.
- `fail`/`uncertain` store a negative git-dir record even when dirty; `error` pops only a `pass`. Ref removal needs not dirty, `write_cache` and a known branch.
- `dirty_paths` honours gitignore and checks both the worktree and the index against HEAD.
- A `diff_added` search in a full audit (no diff) invalidates the witness; a malformed diff does too.
- Non-UTF-8 files invalidate a citation but are only `skipped_binary` in scope searches.
- `git.diff` uses the merge base; `staleness` and `dirty_paths` pass `merge_base=False`.
- A cache commit ahead of HEAD is reported as `diverged`.
- The agy judge falls back to `--effort low`. `--summary` defaults to `$GITHUB_STEP_SUMMARY`.
- agy deny-rule and claude `--tools ""` semantics depend on the external CLIs.

Quick check: for a diff touching only `__init__.py` `__version__`, no claim depends on the value. Otherwise grep imports, `lens\.md`, `shell\s*=`, `subprocess\.`, `write_text|open\(|unlink`, `write_local\(`, `dirty`; reread the four `run_*` backends, `to_result`, `hydrate_witness` and helpers, `matches`, `find_pass_hit`, `cmd_check`, `staleness`, `_overlay_newer`, `_*_from_rows`.
