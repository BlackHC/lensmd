<!-- lensmd cache for src/lensmd/invariants.lens.md @ 7ea6ab232116: agent-generated hints, rewritten by `lensmd check`. Not a source of claims; edit the lens instead. -->

# Lens cache: lensmd tool invariants

Where each claim lives (src/lensmd/). Re-verified against the checked-out code (diff head 7ea6ab2): cache.py, check.py, cli.py, core.py and git.py read in full; imports and `lens.md` literals grepped. `__init__.py` not opened (no imports per grep). pyproject.toml never read.

- **Stdlib only**: grep `^\s*(import|from)` shows only stdlib or relative imports.
- **Scope confinement**: `core.validate_pattern`, called by `parse_lens`; `Lens.relative`/`covers`; `core.symlink_escapes` used by `cli.cmd_lint`.
- **Default scope**: `core.DEFAULT_SCOPE`; `glob_to_regex`.
- **Metadata excluded**: `core.is_lens_metadata` inside `covers`.
- **LENS_SUFFIX**: `core.LENS_SUFFIX`; other hits are a docstring and a comment.
- **Both directions**: `check.affected_lenses`, `git.changes`, `Change.paths`.
- **Fail closed**: `check.to_result`, `check.verify`, `run_agy` errors, `cli.cmd_check` return code.
- **Read-only agents** (check.py): `run_claude` + `READ_ONLY_TOOLS`; `run_codex`; `AGY_BASE_DENY`, `_agy_settings`, `run_agy`; `run_command` docstring says unsandboxed.
- **Working-tree writes**: `cli._write_reports`, `Ctx.pass_cache_path` (git dir), `cmd_new`, `cmd_copilot` (`COPILOT_MARK`).
- **Pass cache**: `cli._pass_matches`, `_pass_record`, `Ctx.find_pass_hit`, `args.force` branch in `cmd_check`; `cache.lookup_passes`; `core.Lens.pass_path`; `cmd_status` ignores agent/model (display only).
- **Hidden refs**: `cache.REMOTE_NS`/`ORIGIN_NS`/`LOCAL_NS`, `make_snapshot` (parentless), `STORE_PREFIX`.
- **Read fallback / no regress**: `cache.lookup`, `_prefer`, `lookup_passes`, `_snapshot_commit` (banner or JSON `commit`), `strictly_older`, `push_files.apply`, `merge`.
- **Branch keying**: `cache.current_branch`, `base_branch`.
- **Fetch safety**: `cache.fetch` (`NONINTERACTIVE`, timeout); `Ctx.fetch_caches` catches errors; called in `cmd_check` before pass lookup unless `--offline`.
- **Freshness display**: `cache.staleness`/`describe_staleness`; callers `check.build_prompt`, `cli.cmd_cache show`.
- **CAS / overlay**: `cache.update_remote`, `_push`.
- **Path validation**: `cache.valid_cache_path`/`valid_pass_path`/`valid_snapshot_path`; `cli._caches_from_report`, `_passes_from_report` (`_SHA256_RE`).
- **Drop / gc**: `cache.drop`; protected set and live paths (cache + pass) in `cli.cmd_cache`.
- **Banner**: `check.render_cache`, `strip_banner`, `cache.BANNER_RE`. Pass records use a JSON `commit` field.
- **Finding kinds**: `check.PROMPT_TEMPLATE` and `INSTR_*`.

Tricky spots:
- Non-pass results pop only the git-dir entry; ref `.pass.json` records survive and are read by `find_pass_hit`.
- `find_pass_hit` scans all branch and base records, not only the preferred one, and copies remote hits to the git dir.
- `Result` has no `checked_at`, so report publishing stamps the publish time.
- `cache.merge` overlays without a freshness check.
- `_fetch_one` has no timeout or noninteractive env (not on the `check` path).
- agy deny-rule semantics and workspace hooks depend on the external CLI.

Quick check: grep imports and `lens\.md`; reread `find_pass_hit`, the result loop in `cmd_check`, `_passes_from_report`, `lookup_passes`, `make_snapshot`/`push_files`, `to_result`, `_agy_settings`.
