<!-- lensmd cache for src/lensmd/invariants.lens.md @ 19e4c7563e1f: agent-generated hints, rewritten by `lensmd check`. Not a source of claims; edit the lens instead. -->

# Lens cache: lensmd tool invariants

Where each claim lives (src/lensmd/). Re-verified at the current checkout: cache.py, check.py, cli.py, core.py, git.py read in full; backends.py from "Agent backends" to the end, the rest via the diff; imports and `lens.md` literals grepped over all files.

- **Stdlib only**: grep `^\s*(import|from)` over `*.py`; pyproject `dependencies = []`.
- **Scope confinement**: `core.validate_pattern` (called in `parse_lens`), `Lens.relative`/`covers`, `symlink_escapes` (folder and scoped set), used by `cli.cmd_lint` and `cmd_check`.
- **Default scope / metadata excluded**: `core.DEFAULT_SCOPE`, `glob_to_regex`, `is_lens_metadata` in `covers`.
- **LENS_SUFFIX**: core.py; other literal hits are a docstring and a comment in core.py. Sibling suffixes, `META_DIR` and `meta_path` are there too.
- **Both directions**: `check.affected_lenses`, `git.changes`, `Change.paths`.
- **Fail closed**: `check.to_result`, `to_witness_result`, `_parse_findings`, `Finding.from_json`, `_run_verification`; `backends.run_claude` (`is_error`, returncode -> `AgentError`); `cli.cmd_check` return code.
- **Read-only agents** (backends.py): `run_claude` + `READ_ONLY_TOOLS`, `run_codex`, `AGY_BASE_DENY`/`AgySettings`/`_agy_settings`, `run_command` docstring.
- **Witness mode**: `cli.Ctx.find_witness` (fingerprint), `check.hydrate_witness`, `cache.sanitize_evidence`, `check.verify_witness` + `backends.TOOL_FREE_AGENTS`, `no_tools` in `run_claude`/`run_agy`, escalation in `cmd_check.work`.
- **Working-tree writes**: `cli._write_reports`, `Ctx.pass_cache_path`, `cmd_new`, `cmd_copilot` (`COPILOT_MARK`).
- **Pass matching**: `cache.PassRecord.matches` -> `matches_config`, `Ctx.find_pass_hit`; effort resolution, `--force` and negative records/removals in `cmd_check`; `write_local(remove=...)`.
- **Hidden refs**: `cache.*_NS`, `make_snapshot`, `STORE_PREFIX`.
- **Read fallback / push / merge**: `cache.lookup`, `_lookup_json`, `_lookup_records`, `_prefer`, `strictly_older`, `_snapshot_commit`; `_overlay_newer` is shared by `push_files` and `merge`.
- **Branch keying**: `cache.current_branch`, `base_branch`.
- **Fetch / non-interactive**: `cache._git_remote` (used by `fetch`, `_fetch_one`, `remote_*`), `_noninteractive_env`; `Ctx.fetch_caches`.
- **Freshness**: `cache.staleness` (takes `head`), `describe_staleness`; callers `check.build_prompt`, `cli.cmd_cache` show.
- **CAS / overlay**: `cache.update_remote` (retries on `_RefMovedError` and lost lease), `_push`.
- **Path validation**: `cache.valid_*_path`, `cli._caches_from_rows`, `_passes_from_rows`, `_witnesses_from_rows`, `_parse_report_pass_base` (`_SHA256_RE`).
- **Drop**: `cache.drop`; protected set in `cmd_cache`.
- **Banner**: `check.render_cache`, `strip_banner`, `cache.BANNER_RE`.
- **Finding kinds**: `FINDING_KINDS_GUIDE` (both prompts), `INSTR_*`.

Tricky spots:
- `git.changes` diffs from the merge base by default; `staleness` passes `merge_base=False` for a direct comparison with the cache commit. `git.diff` always uses the merge base.
- A cache commit ahead of HEAD is reported as `diverged`.
- `fail`/`uncertain` store a negative record in the git-dir pass cache; `error` only pops the entry. The local-ref pass/witness is removed only with `write_cache` and a known branch.
- The negative record blocks only the same configuration (`matches_config`), and there is one git-dir record per lens, so a later pass under another configuration replaces it.
- Records with wrongly typed key fields are dropped (`JSON_BAD`); a missing `lens` becomes "" and is tolerated by `find_pass_hit`; a missing `origin` becomes "local".
- `to_result` turns evidence that fails `sanitize_evidence` into `[]`: verdict kept, no witness written.
- Pass and witness paths are derived from the report's lens path; cache paths are compared with the expected path.
- Effort is only passed to `EFFORT_AGENTS` (claude, agy) and is None otherwise.
- The agy judge falls back to `--effort low` when no judge effort is set; the record stores None.
- `--head` must equal the checked-out HEAD, with no dirty targeted files (`_resolve_targets`).
- `cmd_status` is display only. A non-`--verify-witness` run accepts witness-judged passes regardless of judge config.
- The changed-file listing is capped at 30 plus a count.
- `--summary` defaults to `$GITHUB_STEP_SUMMARY`.
- agy deny-rule and claude `--tools ""` semantics depend on the external CLIs.

Quick check: grep imports and `lens\.md`; reread `run_claude`, `to_result`, `hydrate_witness`, `matches_config`, `find_pass_hit`, `cmd_check`, `staleness` + `git.changes`, `_overlay_newer`, `_*_from_rows`.
