<!-- lensmd cache for src/lensmd/invariants.lens.md @ 78351076fc0b: agent-generated hints, rewritten by `lensmd check`. Not a source of claims; edit the lens instead. -->

# Lens cache: lensmd tool invariants

Where each claim lives (src/lensmd/). Re-verified on the 1.2.0 version-bump tree: check.py, cli.py, cache.py, core.py, git.py read in full; imports, `lens.md` literals and `__version__` grepped.

- **Stdlib only**: grep `^\s*(import|from)` over `*.py`.
- **Scope confinement**: `core.validate_pattern` (called in `parse_lens`), `Lens.relative`/`covers`, `symlink_escapes` used by `cli.cmd_lint`.
- **Default scope / metadata excluded**: `core.DEFAULT_SCOPE`, `is_lens_metadata` in `covers`.
- **LENS_SUFFIX**: core.py; other literal hits are a docstring and a comment.
- **Both directions**: `check.affected_lenses`, `git.changes`, `Change.paths`.
- **Fail closed**: `check.to_result`, `to_witness_result`, `verify`, `cli.cmd_check` return code.
- **Read-only agents** (check.py): `run_claude` + `READ_ONLY_TOOLS`, `run_codex`, `AGY_BASE_DENY`/`_agy_settings`, `run_command` docstring.
- **Witness mode**: `cli.Ctx.find_witness` (fingerprint), `check.hydrate_witness` (files from `git.list_files`), `sanitize_evidence`, `verify_witness` + `TOOL_FREE_AGENTS`, `no_tools` in `run_claude`/`run_agy`, escalation in `cmd_check.work`.
- **Working-tree writes**: `cli._write_reports`, `Ctx.pass_cache_path`, `cmd_new`, `cmd_copilot` (`COPILOT_MARK`).
- **Pass matching**: `cli._pass_matches`, `_pass_record`, `--force` in `cmd_check`.
- **Hidden refs**: `cache.*_NS`, `make_snapshot`, `STORE_PREFIX`.
- **Read fallback / push / merge**: `cache.lookup`, `_lookup_json`, `_prefer`, `strictly_older`, `_snapshot_commit`, `push_files`, `merge`.
- **Branch keying**: `cache.current_branch`, `base_branch`.
- **Fetch**: `cache.fetch`, `_fetch_one`, `_noninteractive_env`; `Ctx.fetch_caches`.
- **Freshness**: `cache.staleness`, `describe_staleness`; callers `check.build_prompt`, `cli.cmd_cache` show.
- **CAS / overlay**: `cache.update_remote`, `_push`.
- **Path validation**: `cache.valid_*_path`, `cli._caches_from_report`, `_passes_from_report`, `_witnesses_from_report`.
- **Drop**: `cache.drop`; protected set in `cmd_cache`.
- **Banner**: `check.render_cache`, `strip_banner`, `cache.BANNER_RE`.
- **Finding kinds**: `FINDING_KINDS_GUIDE` (both prompts), `INSTR_*`.

Tricky spots:
- `_passes_from_report` derives `origin` from the publisher's environment.
- `staleness` compares with HEAD + working tree, not `--head`; the changed-file listing is capped at 30 plus a count.
- A non-`--verify-witness` run accepts witness-judged passes regardless of judge model.
- agy deny-rule and claude `--tools ""` semantics depend on the external CLIs.

Quick check: grep imports and `lens\.md`; reread `to_result`, `to_witness_result`, `hydrate_witness`, `verify_witness`, `_pass_matches`, `cmd_check.work`, `_*_from_report`, `fetch`/`_fetch_one`, `push_files`.
