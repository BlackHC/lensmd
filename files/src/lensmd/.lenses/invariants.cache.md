<!-- lensmd cache for src/lensmd/invariants.lens.md @ 2677c2cd9506: agent-generated hints, rewritten by `lensmd check`. Not a source of claims; edit the lens instead. -->

# Lens cache: lensmd tool invariants

Where each claim lives (src/lensmd/). At the 1.3.0 version bump only `__init__.py` (`__version__`) changed; core, backends, git, check, cache and cli were re-read in full and the symbols below re-verified.

- **Stdlib only**: grep `^\s*(import|from)\s` over `*.py`; `__init__.py` has no imports. `check._REGEX_WORKER_CODE` also holds an import line (json, re, sys, time).
- **Scope confinement**: `core.validate_pattern` (called in `parse_lens`; also used for witness search globs), `Lens.relative`/`covers`, `symlink_escapes` (folder and scoped set), used by `cli.cmd_lint` and `cmd_check`. Inline lists are split by `core._split_inline_list` before validation.
- **Default scope / metadata excluded**: `core.DEFAULT_SCOPE`, `glob_to_regex`, `is_lens_metadata` in `covers`.
- **LENS_SUFFIX**: core.py; other literal hits are a docstring and a comment in core.py. Sibling suffixes, `META_DIR` and `meta_path` are there too.
- **Both directions**: `check.affected_lenses`, `git.changes`, `Change.paths`.
- **Fail closed**: `check.to_result`, `to_witness_result`, `_parse_findings`, `Finding.from_json`, `_run_verification`; `cli.cmd_check` return code. On non-zero exit `run_claude`/`run_agy` raise `AgentError`; `run_codex`/`run_command` return `None`, which `to_result` turns into `error`.
- **Read-only agents** (backends.py): `run_claude` + `READ_ONLY_TOOLS`, `run_codex`, `AGY_BASE_DENY`/`AgySettings`/`_agy_settings`, `run_command` docstring.
- **Witness mode**: `cli.Ctx.find_witness` (fingerprint, lazy `check.raw_diff`), `check.hydrate_witness`, `_read_scoped_file` (scoped set + symlink check, shared by citations and searches), `cache.sanitize_evidence`/`_sanitize_search`, `check.verify_witness` + `backends.TOOL_FREE_AGENTS`, `no_tools` in `run_claude`/`run_agy`, escalation in `cmd_check.work`.
- **Witness searches**: `check._prepare_search` (glob, candidates), `_diff_added_lines` (hunk parser, keeps only scoped paths), `_run_literal_search` (in-process), `_run_regex_batch` (isolated `sys.executable -I -c` child, argv list, empty env, timeout), `_format_search_block`. Limits are the `MAX_*` constants in check.py and cache.py.
- **Working-tree writes**: `cli._write_reports`, `Ctx.pass_cache_path`, `cmd_new`, `cmd_copilot` (`COPILOT_MARK`); other writes go to temp dirs.
- **Pass matching**: `cache.PassRecord.matches` -> `matches_config`, `Ctx.find_pass_hit`; effort resolution, `--force`, negative records and removals in `cmd_check`; `write_local(remove=...)`.
- **Hidden refs**: `cache.*_NS`, `make_snapshot` (`read-tree --empty`, no `-p`), `STORE_PREFIX`.
- **Read fallback / push / merge**: `cache.lookup`, `_lookup_json`, `_prefer`, `strictly_older`, `_snapshot_commit`; `_overlay_newer` is shared by `push_files` and `merge`.
- **Branch keying**: `cache.current_branch`, `base_branch`.
- **Fetch / non-interactive**: `cache._git_remote`, `_noninteractive_env`; `Ctx.fetch_caches`.
- **Freshness**: `cache.staleness`, `describe_staleness`; callers `check.build_prompt`, `cli.cmd_cache` show.
- **CAS / overlay**: `cache.update_remote`, `_push` (matches "stale info"), `_fetch_snapshot`.
- **Path validation**: `cache.valid_*_path`, `cli._caches_from_rows`, `_passes_from_rows`, `_witnesses_from_rows`, `_parse_report_pass_base` (`_SHA256_RE`).
- **Drop**: `cache.drop`; protected set in `cmd_cache`.
- **Banner**: `check.render_cache`, `strip_banner`, `cache.BANNER_RE`.
- **Finding kinds**: `FINDING_KINDS_GUIDE` (both prompts), `INSTR_*`.

Tricky spots:
- Out-of-scope files in a diff are dropped by `_diff_added_lines`; a malformed diff returns None. A `diff_added` search in a full audit (no diff) invalidates the witness.
- Non-UTF-8 files invalidate a citation but are only reported as `skipped_binary` in scope searches. A blank glob is treated as no glob.
- Evidence items may have citations, searches or both, but not neither.
- `git.diff` uses the merge base and forces a/ b/ prefixes and no external diff; `git.changes` uses the merge base by default, `staleness` passes `merge_base=False`.
- A cache commit ahead of HEAD is reported as `diverged`.
- `fail`/`uncertain` store a negative git-dir record; `error` only pops the entry. Local-ref removal needs `write_cache` and a known branch. There is one git-dir record per lens.
- `run_agy` checks status, then exit code, before parsing the verdict; only output with no result payload falls back to `extract_json`.
- `to_result` turns evidence that fails `sanitize_evidence` into `[]`: verdict kept, no witness written.
- Effort is only passed to `EFFORT_AGENTS`; the agy judge falls back to `--effort low`.
- `--head` must equal the checked-out HEAD with no dirty targeted files (`_resolve_targets`).
- `--summary` defaults to `$GITHUB_STEP_SUMMARY`.
- agy deny-rule and claude `--tools ""` semantics depend on the external CLIs.

Quick check: a version-only diff touches no claim. Otherwise grep imports, `lens\.md`, `shell\s*=`, `subprocess\.` and `write_text|open\(|unlink`; reread the four `run_*` backends, `to_result`, `hydrate_witness` and its search helpers, `matches_config`, `find_pass_hit`, `cmd_check`, `staleness`, `_overlay_newer`, `_*_from_rows`.
