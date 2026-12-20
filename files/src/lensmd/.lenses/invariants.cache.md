<!-- lensmd cache for src/lensmd/invariants.lens.md @ 0c528b5ef962: agent-generated hints, rewritten by `lensmd check`. Not a source of claims; edit the lens instead. -->

# Lens cache: lensmd tool invariants

Where each claim lives (src/lensmd/). Re-verified at 0c528b5: the grep of imports and `lens.md` literals, and the agy additions in check.py (AGY_SETTINGS, run_agy, _parse_agy_stream, get_backend, detect_agent). Older facts are carried over from 30d4417, when core.py, git.py and most of cache.py/check.py were read in full. pyproject.toml has NOT been re-read in several runs. The cli.py `main` wiring was only partly read (the `--agent` help text and the `drop`/`gc` subparsers at ~cli.py:563).

- **Stdlib only**: `^import|^from` across `*.py` shows only stdlib or relative imports (re-verified at 0c528b5). pyproject.toml (`requires-python >=3.10`, `dependencies = []`) was not re-read.
- **Scope confinement**: `core.validate_pattern` (core.py:106) rejects empty, `\`, leading `/`, drive letter, `..`, empty segments and trailing `/`. `core.parse_lens` calls it for scope and exclude. `Lens.relative()` returns None outside the folder, and `Lens.covers()` (core.py:182) uses it. `core.symlink_escapes` is used by `cli.cmd_lint`, which reports an error.
- **Default scope**: `DEFAULT_SCOPE = ("*",)`. `*` and `?` do not cross `/` in `glob_to_regex`.
- **Lens metadata excluded**: `core.is_lens_metadata` (`*.lens.md` suffix, or `.lenses` in the path parts), checked in `Lens.covers()`.
- **`LENS_SUFFIX` defined once**: `core.py:17`. A grep for `lens\.md` in `*.py` finds only that definition, a docstring (core.py:3) and a comment (core.py:154). check.py and cli.py import it (re-verified).
- **Both directions**: `check.affected_lenses` iterates `Change.paths` (old and new for R/C). `git.changes` uses `diff --name-status -z -M`, keeps `D` entries and adds untracked files when there is no head. `Lens.covers()` is purely lexical, so deleted files count.
- **Fail closed**: `check.to_result` (no JSON → error, bad verdict → error, malformed findings → error, pass with an error finding → fail). `cli.cmd_check` returns 1 unless every result is pass. It returns 2 for lens parse errors or agent detection failure. `check.verify` turns timeouts, OSError and ValueError into error results. `_parse_agy_stream` returns None on non-SUCCESS status, and None goes through that same path.
- **Read-only agents** (check.py):
  - Claude: `READ_ONLY_TOOLS` (:328) = Read, Grep, Glob. `run_claude` (:331) passes `--tools`, `--allowedTools`, `--permission-mode dontAsk`, `--setting-sources user` and `--strict-mcp-config`.
  - Codex: `run_codex` (:361) uses `--sandbox read-only`.
  - agy: `AGY_SETTINGS` (:381) denies `write_file(*)`, `command(*)`, `mcp(*)`, `read_url(*)`, `execute_url(*)` and sets `allowNonWorkspaceAccess` False. `run_agy` (:427) writes it to a temp file and passes `--settings`.
  - cmd: `run_command` is documented UNSANDBOXED.
  - Backend registry: `get_backend` and `detect_agent` list claude, codex and agy.
- **Working-tree writes**: `cli._write_reports` (`--report`/`--summary`, with a `$GITHUB_STEP_SUMMARY` fallback). The pass cache is `Ctx.pass_cache_path` under `git.git_dir`. `cmd_new` and `cmd_copilot` write files. `cmd_copilot` unlinks only orphans whose text contains `COPILOT_MARK`. `cache setup` writes git config only.
- **Hidden refs**: `cache.py` constants `REMOTE_NS`, `ORIGIN_NS`, `LOCAL_NS`. `make_snapshot` builds parentless commits via `commit-tree` with a fixed lensmd identity. Files are stored under `STORE_PREFIX` ("files/") in `snapshot_files`, `read_file` and `make_snapshot`.
- **Read fallback and freshness**: `cache.lookup` tries the branch, then the base. Within each it uses `_prefer(local, origin)`, which relies on `strictly_older` (banner commit, `merge-base --is-ancestor`). `push_files.apply` skips files strictly older than the server copy.
- **Branch keying**: `cache.current_branch`. On GitHub Actions it uses `GITHUB_HEAD_REF` or `GITHUB_REF_NAME`. Otherwise it uses the upstream name, unless the upstream differs from the local name and equals `base_branch`, in which case it uses the local name.
- **Fetch safe**: `cache.fetch` uses `FETCH_REFSPEC`, the `NONINTERACTIVE` env and a timeout, and never touches `LOCAL_NS`. `Ctx.fetch_caches` catches every Exception and prints a "note:" to stderr (timeout=30). `cmd_check` skips fetching with `--offline`.
- **Freshness display**: `cache.staleness` and `describe_staleness`. They are used by `check.build_prompt` and `cli.cmd_cache show`. The statuses are current, behind, diverged, unknown-commit and no-commit. The changed list is `git diff --name-only <commit> -- lens+scoped`, so it includes uncommitted changes.
- **CAS and overlay**: `cache.update_remote` (`--force-with-lease=ref:old`, 6 retries). `_push` retries only on "stale info" and raises `CacheError` otherwise. `push_files` overlays with `{**cur, **keep}`. `merge` overlays with `{**cur, **files}` and has no freshness check.
- **Path validation**: `cache.valid_cache_path` (`CACHE_PATH_RE` plus no `..`), enforced in `make_snapshot` and `push_files`. `cli._caches_from_report` also requires the path to equal the one derived from the lens path.
- **Drop**: `cache.drop` refuses protected branches (`{ctx.base, main, master}` from `cmd_cache`, ~cli.py:448). It keeps branches that still exist (via `remote_branches`) unless `force`.
- **Banner**: `check.render_cache` adds it (commit truncated to 12 characters). `check.strip_banner` removes it in `build_prompt`. `cache.banner_commit` and `BANNER_RE` define the format. `cache show` prints `hit[0]` unstripped, so the banner is shown there (the agent prompt strips it).
- **Finding kinds**: `PROMPT_TEMPLATE` and the `INSTR_LENS_CHANGED`/`INSTR_CODE_CHANGED`/`INSTR_FULL` constants in `check.py`.

Tricky spots:
- The diff in the prompt is truncated at `MAX_DIFF_CHARS`.
- `read_file` treats empty content as missing.
- `strip_banner` assumes `-->` exists after a `<!-- lensmd cache` prefix.
- `check.py` imports from `cache` at mid-module (`# noqa: E402`, :220).
- `Ctx.has_remote` is evaluated before fetching or showing.
- `_fetch_one` (used by update_remote/merge/gc) has no timeout or NONINTERACTIVE env. Only `cache.fetch` does.
- `$GITHUB_STEP_SUMMARY` is an implicit write target of `_write_reports`.
- `cmd_check` writes local cache refs (`lcache.write_local`) and the pass-cache file, both inside the git dir, not the working tree.
- agy: the settings use `toolPermission: request-review`. Whether agy prompts in headless mode is unverified. The lens's claim that agy has no flag to suppress workspace hooks is about the external CLI and can't be checked statically.

Quick check next time: grep for `lens\.md` literals and for `^import|^from`. Then reread `to_result`, `lookup`, `current_branch`, `update_remote`, `drop`, `Ctx.fetch_caches` and `Lens.covers`, plus the `run_*` backends and `AGY_SETTINGS`. Not re-read: pyproject.toml.
