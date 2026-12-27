<!-- lensmd cache for src/lensmd/invariants.lens.md @ 48d84d2d5b75: agent-generated hints, rewritten by `lensmd check`. Not a source of claims; edit the lens instead. -->

# Lens cache: lensmd tool invariants

Where each claim lives (src/lensmd/). Re-verified at 48d84d2 (dataclass refactor): cache.py, check.py, cli.py, core.py, git.py read in full; imports and `lens.md` literals grepped over all files.

- **Stdlib only**: grep `^\s*(import|from)` over `*.py`.
- **Scope confinement**: `core.validate_pattern` (called in `parse_lens`), `Lens.relative`/`covers`, `symlink_escapes` used by `cli.cmd_lint`.
- **Default scope / metadata excluded**: `core.DEFAULT_SCOPE`, `glob_to_regex`, `is_lens_metadata` in `covers`.
- **LENS_SUFFIX**: core.py; other literal hits are a docstring and a comment in core.py.
- **Both directions**: `check.affected_lenses`, `git.changes`, `Change.paths`.
- **Fail closed**: `check.to_result`, `to_witness_result`, `_parse_findings`, `Finding.from_json`, `verify`, `cli.cmd_check` return code.
- **Read-only agents** (check.py): `run_claude` + `READ_ONLY_TOOLS`, `run_codex`, `AGY_BASE_DENY`/`AgySettings`/`_agy_settings` (serialized with `to_json` in `run_agy`), `run_command` docstring.
- **Witness mode**: `cli.Ctx.find_witness` (fingerprint), `cache.WitnessRecord.from_json`, `check.hydrate_witness` -> `HydratedWitness` (files from `git.list_files`), `cache.sanitize_evidence`, `check.verify_witness` + `TOOL_FREE_AGENTS`, `no_tools` in `run_claude`/`run_agy`, escalation in `cmd_check.work`.
- **Working-tree writes**: `cli._write_reports`, `Ctx.pass_cache_path`, `cmd_new`, `cmd_copilot` (`COPILOT_MARK`).
- **Pass matching (incl. effort / judge effort)**: `cache.PassRecord.matches`/`from_json`/`to_json`, `Ctx.find_pass_hit`, `_passes_from_report`; effort resolution and `--force` in `cmd_check`.
- **Hidden refs**: `cache.*_NS`, `make_snapshot`, `STORE_PREFIX`.
- **Read fallback / push / merge**: `cache.lookup`, `_lookup_json` (wrapped by `lookup_passes`/`lookup_witnesses`), `_prefer`, `strictly_older`, `_snapshot_commit`, `push_files`, `merge`.
- **Branch keying**: `cache.current_branch`, `base_branch`.
- **Fetch**: `cache.fetch`, `_fetch_one`, `_noninteractive_env`; `Ctx.fetch_caches`.
- **Freshness**: `cache.staleness` -> `Staleness`, `describe_staleness`; callers `check.build_prompt`, `cli.cmd_cache` show.
- **CAS / overlay**: `cache.update_remote`, `_push`.
- **Path validation**: `cache.valid_*_path`, `cli._caches_from_report`, `_passes_from_report`, `_witnesses_from_report`.
- **Drop**: `cache.drop`; protected set in `cmd_cache`.
- **Banner**: `check.render_cache`, `strip_banner`, `cache.BANNER_RE`.
- **Finding kinds**: `FINDING_KINDS_GUIDE` (both prompts), `INSTR_*`.

Tricky spots:
- Records with wrongly typed key fields are dropped by `from_json` (treated as no hit); a missing `lens` in a pass record becomes "" and is tolerated by `find_pass_hit`; a missing `origin` becomes "local".
- `to_result` turns evidence that is a list of dicts but fails `sanitize_evidence` into `[]`: verdict kept, no witness written.
- Pass and witness paths are derived from the report's lens path (not read from the report); cache paths are compared with the expected path.
- Effort is only passed to backends in `EFFORT_AGENTS` (claude, agy), but is recorded and matched for every agent.
- The agy judge falls back to `--effort low` when no judge effort is set; the record then stores None, not "low".
- Judge effort defaults: flag, `LENS_JUDGE_EFFORT`, then the check's effort. Old records without `effort` match only runs with no effort.
- `cmd_status` reports freshness by fingerprint only; it does not skip checks.
- `_passes_from_report` derives `origin` from the publisher's environment.
- `staleness` compares with HEAD + working tree, not `--head`; the changed-file listing is capped at 30 plus a count.
- A non-`--verify-witness` run accepts witness-judged passes regardless of judge model/effort.
- `--summary` defaults to `$GITHUB_STEP_SUMMARY`.
- agy deny-rule and claude `--tools ""` semantics depend on the external CLIs.

Quick check: grep imports and `lens\.md`; reread `to_result`, `to_witness_result`, `hydrate_witness`, `verify_witness`, `PassRecord.matches`, `cmd_check.work`, `_*_from_report`, `fetch`/`_fetch_one`, `push_files`.
