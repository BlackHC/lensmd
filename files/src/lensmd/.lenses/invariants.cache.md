<!-- lensmd cache for src/lensmd/invariants.lens.md @ 4cfc760616a5: agent-generated hints, rewritten by `lensmd check`. Not a source of claims; edit the lens instead. -->

# Lens cache: lensmd tool invariants

Where each claim lives (src/lensmd/). Re-verified at 4cfc760: check.py, cli.py, cache.py, core.py, git.py read in full; imports and `lens.md` literals grepped; pyproject.toml grepped (`lens` and `lensmd` scripts, `dependencies = []`, py>=3.10).

- **Stdlib only**: grep `^\s*(import|from)` over `*.py`.
- **Scope confinement**: `core.validate_pattern` (from `parse_lens`), `Lens.relative`/`covers`, `symlink_escapes` used by `cli.cmd_lint`.
- **Default scope / metadata excluded**: `core.DEFAULT_SCOPE`, `is_lens_metadata` in `covers`.
- **LENS_SUFFIX**: core.py; other literal hits are a docstring and a comment.
- **Both directions**: `check.affected_lenses`, `git.changes`, `Change.paths`.
- **Fail closed**: `check.to_result`, `to_witness_result`, `verify`, `cli.cmd_check` return code.
- **Read-only agents** (check.py): `run_claude` + `READ_ONLY_TOOLS`, `run_codex`, `AGY_BASE_DENY`/`_agy_settings`, `run_command` docstring.
- **Witness mode**: `cli.Ctx.find_witness` (fingerprint), `check.hydrate_witness` (files come from `git.list_files`, so ignored files are absent), `sanitize_evidence`, `verify_witness` + `TOOL_FREE_AGENTS`, `no_tools` in `run_claude`/`run_agy`, escalation in `cmd_check.work`.
- **Working-tree writes**: `cli._write_reports`, `Ctx.pass_cache_path`, `cmd_new`, `cmd_copilot` (`COPILOT_MARK`).
- **Pass matching**: `cli._pass_matches` (`require_ci`, `judge_model`), `_pass_record` (`origin`), `--force` in `cmd_check`.
- **Hidden refs**: `cache.*_NS`, `make_snapshot`, `STORE_PREFIX`.
- **Read fallback / push / merge**: `cache.lookup`, `_lookup_json`, `_prefer`, `strictly_older`, `_snapshot_commit`, `push_files`, `merge`.
- **Branch keying**: `cache.current_branch`, `base_branch`.
- **Fetch**: `cache.fetch`, `_fetch_one`, `_noninteractive_env`; `Ctx.fetch_caches`.
- **Freshness**: `cache.staleness`, `describe_staleness`; callers `check.build_prompt`, `cli.cmd_cache` show.
- **CAS / overlay**: `cache.update_remote`, `_push`.
- **Path validation**: `cache.valid_*_path`, `cli._caches_from_report`, `_passes_from_report`, `_witnesses_from_report`.
- **Drop**: `cache.drop`; protected set in `cmd_cache`.
- **Banner**: `check.render_cache`, `strip_banner` (used in `build_prompt` and `cache show`), `cache.BANNER_RE`.
- **Finding kinds**: `FINDING_KINDS_GUIDE` (both prompts), `INSTR_*`.

Tricky spots:
- `_passes_from_report` derives `origin` from the publisher's environment; the report carries none.
- `staleness` compares with HEAD + working tree, not `--head`.
- A non-`--verify-witness` run accepts witness-judged passes regardless of judge model.
- agy deny-rule and claude `--tools ""` semantics depend on the external CLIs.

Quick check: grep imports and `lens\.md`; reread `to_result`, `to_witness_result`, `hydrate_witness`, `verify_witness`, `_pass_matches`, `cmd_check.work`, `_*_from_report`, `fetch`/`_fetch_one`, `push_files`.
