import json
import os
import subprocess
from pathlib import Path

import pytest

from lensmd import cache as lcache
from lensmd import check as lcheck
from lensmd import cli, git
from lensmd.check import affected_lenses, build_prompt, extract_json, to_result
from lensmd.core import (LensError, glob_to_regex, parse_frontmatter, parse_lens,
                         symlink_escapes, validate_pattern)


@pytest.fixture(autouse=True)
def no_ci_env(monkeypatch):
    """Tests build their own repos; don't let a CI runner's branch env leak in."""
    for var in ("GITHUB_ACTIONS", "GITHUB_HEAD_REF", "GITHUB_BASE_REF", "GITHUB_REF_NAME",
                "GITHUB_STEP_SUMMARY", "LENS_AGENT"):
        monkeypatch.delenv(var, raising=False)

# --------------------------------------------------------------------------- #
# Frontmatter and patterns
# --------------------------------------------------------------------------- #


def test_frontmatter_forms():
    meta, body = parse_frontmatter(
        '---\ntitle: "Hello"  # comment\nscope:\n  - "*"\n  - sub/**\nexclude: [a.py, "b.py"]\n---\nBody\n'
    )
    assert meta == {"title": "Hello", "scope": ["*", "sub/**"], "exclude": ["a.py", "b.py"]}
    assert body == "Body\n"


def test_no_frontmatter_defaults_to_own_folder():
    lens = parse_lens("pkg/api.lens.md", "# API\n\n- claim\n")
    assert lens.scope == ("*",) and lens.title == "API" and lens.name == "api"
    assert lens.covers("pkg/a.py")
    assert not lens.covers("pkg/sub/b.py")  # subfolders are opt-in
    assert not lens.covers("other/a.py")
    assert not lens.covers("pkga.py")


@pytest.mark.parametrize("pattern", ["../x", "/abs", "a/../b", "C:/x", "a\\b", "a//b", "dir/"])
def test_patterns_cannot_escape(pattern):
    assert validate_pattern(pattern) is not None
    with pytest.raises(LensError):
        parse_lens("pkg/x.lens.md", f'---\nscope: ["{pattern}"]\n---\n- claim\n')


@pytest.mark.parametrize("pattern,path,ok", [
    ("*", "a.py", True), ("*", "d/a.py", False),
    ("**", "d/e/a.py", True), ("**/*.py", "a.py", True), ("**/*.py", "d/e/a.py", True),
    ("sub/**", "sub/a.py", True), ("sub/**", "sub/x/a.py", True), ("sub/**", "subx/a.py", False),
    ("*.py", "a.pyc", False), ("?.py", "a.py", True),
])
def test_glob(pattern, path, ok):
    assert bool(glob_to_regex(pattern).match(path)) is ok


def test_recursive_shorthand_and_exclude():
    lens = parse_lens("p/l.lens.md", "---\nscope: recursive\nexclude: ['**/*_test.py']\n---\n- c\n")
    assert lens.covers("p/x/y.py") and not lens.covers("p/x/y_test.py")


def test_lens_metadata_never_in_scope():
    lens = parse_lens("l.lens.md", "---\nscope: recursive\n---\n- c\n")
    assert not lens.covers("other.lens.md")
    assert not lens.covers("sub/.lenses/x.cache.md")
    assert lens.covers("sub/code.py")


def test_body_required_and_name_checked():
    with pytest.raises(LensError):
        parse_lens("x.lens.md", "---\nscope: '*'\n---\n\n")
    with pytest.raises(LensError):
        parse_lens("Bad Name.lens.md", "- c\n")


def test_unknown_key_warns():
    assert parse_lens("x.lens.md", "---\nscop: '*'\n---\n- c\n").warnings


# --------------------------------------------------------------------------- #
# Verdict parsing fails closed
# --------------------------------------------------------------------------- #

LENS = parse_lens("x.lens.md", "- c\n")


def test_unparseable_output_is_error():
    assert to_result(LENS, extract_json("I think it's fine!"), "").verdict == "error"
    assert to_result(LENS, {"verdict": "maybe"}, "").verdict == "error"


def test_pass_with_error_findings_becomes_fail():
    r = to_result(LENS, {"verdict": "pass", "summary": "", "cache": "",
                         "findings": [{"severity": "error"}]}, "")
    assert r.verdict == "fail"


def test_malformed_findings_is_error():
    assert to_result(LENS, {"verdict": "pass", "findings": ["oops"]}, "").verdict == "error"


def test_copilot_sync(repo):
    assert cli.main(["-C", str(repo), "copilot", "--check"]) == 1
    assert cli.main(["-C", str(repo), "copilot"]) == 0
    out = repo / ".github/instructions/lens--pkg--api.instructions.md"
    assert 'applyTo: "pkg/*,pkg/handlers/**"' in out.read_text()
    assert cli.main(["-C", str(repo), "copilot", "--check"]) == 0
    (repo / "pkg/api.lens.md").unlink()
    assert cli.main(["-C", str(repo), "copilot"]) == 0 and not out.exists()


def test_extract_json_from_fence():
    assert extract_json('blah\n```json\n{"verdict": "pass"}\n```\n')["verdict"] == "pass"


# --------------------------------------------------------------------------- #
# Git integration: affected lenses in both directions
# --------------------------------------------------------------------------- #


def sh(root, *args):
    subprocess.run(args, cwd=root, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    sh(tmp_path, "git", "init", "-q", "-b", "main")
    sh(tmp_path, "git", "config", "user.email", "t@example.com")
    sh(tmp_path, "git", "config", "user.name", "t")
    files = {
        "pkg/api.lens.md": "---\nscope: ['*', 'handlers/**']\n---\n# API\n- claim\n",
        "pkg/api.py": "x = 1\n",
        "pkg/handlers/h.py": "y = 1\n",
        "pkg/internal/i.py": "z = 1\n",
        "other/o.py": "o = 1\n",
    }
    for p, t in files.items():
        (tmp_path / p).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / p).write_text(t)
    sh(tmp_path, "git", "add", "-A")
    sh(tmp_path, "git", "commit", "-qm", "init")
    return tmp_path


def affected(root, base="HEAD", head=None):
    files = git.list_files(root)
    lenses = [parse_lens(p, (root / p).read_text()) for p in files if p.endswith(".lens.md")]
    return affected_lenses(lenses, git.changes(root, base, head))


def test_code_change_in_scope(repo):
    (repo / "pkg/handlers/h.py").write_text("y = 2\n")
    (repo / "pkg/internal/i.py").write_text("z = 2\n")  # not in scope
    (repo / "other/o.py").write_text("o = 2\n")  # outside folder
    [a] = affected(repo)
    assert not a.lens_changed and a.changed_files == ["pkg/handlers/h.py"]


def test_lens_change_and_untracked(repo):
    (repo / "pkg/api.lens.md").write_text("---\nscope: ['*']\n---\n# API\n- new claim\n")
    (repo / "pkg/new.py").write_text("n = 1\n")
    [a] = affected(repo)
    assert a.lens_changed and a.changed_files == ["pkg/new.py"]


def test_rename_and_delete_count(repo):
    sh(repo, "git", "mv", "pkg/handlers/h.py", "pkg/internal/h.py")  # moves out of scope
    sh(repo, "git", "rm", "-q", "pkg/api.py")
    sh(repo, "git", "commit", "-qm", "mv")
    [a] = affected(repo, "HEAD~1", "HEAD")
    assert set(a.changed_files) == {"pkg/handlers/h.py", "pkg/api.py"}


def test_unrelated_change_affects_nothing(repo):
    (repo / "other/o.py").write_text("o = 3\n")
    assert affected(repo) == []


def test_symlink_escape_detected(repo):
    os.symlink("../../other/o.py", repo / "pkg/escape.py")
    lens = parse_lens("pkg/api.lens.md", (repo / "pkg/api.lens.md").read_text())
    assert symlink_escapes(repo, lens, git.list_files(repo)) == ["pkg/escape.py"]
    assert cli.main(["-C", str(repo), "lint"]) == 1


def test_prompt_contains_lens_cache_and_diff(repo):
    (repo / "pkg/api.py").write_text("x = 'DIFF-MARKER'\n")
    [a] = affected(repo)
    p = build_prompt(repo, a, a.lens, git.list_files(repo), "HEAD", None,
                     ("NOTE-MARKER\n", "refs/lensmd/local/main"))
    assert "NOTE-MARKER" in p and "DIFF-MARKER" in p and "- claim" in p


def test_check_reports_deleted_lens(repo, capsys):
    sh(repo, "git", "rm", "-q", "pkg/api.lens.md")
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD", "--agent", "cmd:false"]) == 0
    assert "pkg/api.lens.md: lens DELETED" in capsys.readouterr().out


def test_check_with_fake_agent(repo, tmp_path_factory, capsys):
    fake = tmp_path_factory.mktemp("bin") / "fake.sh"
    fake.write_text('#!/bin/sh\ncat >/dev/null\necho \'{"verdict":"fail","summary":"s",'
                    '"cache":"n","findings":[{"severity":"error","kind":"code-violates-lens",'
                    '"claim":"c","file":"pkg/api.py","line":1,"explanation":"e","suggestion":""}]}\'\n')
    fake.chmod(0o755)
    (repo / "pkg/api.py").write_text("x = 3\n")
    report = tmp_path_factory.mktemp("out") / "r.json"
    rc = cli.main(["-C", str(repo), "check", "--agent", f"cmd:{fake}", "--report", str(report),
                   "--summary", os.devnull])
    assert rc == 1
    [r] = json.loads(report.read_text())
    assert r["verdict"] == "fail" and r["cache_path"] == "pkg/.lenses/api.cache.md"
    # the cache went into the local ref, never into the working tree
    assert not (repo / "pkg/.lenses").exists()
    text, source = lcache.lookup(repo, "pkg/.lenses/api.cache.md", "main", "main")
    assert source == "refs/lensmd/local/main"
    assert text.startswith("<!-- lensmd cache for pkg/api.lens.md @ ") and text.endswith("n\n")
    # the banner is stripped before the cache is shown to the next agent
    [a] = affected(repo)
    p = build_prompt(repo, a, a.lens, git.list_files(repo), "HEAD", None, (text, source))
    assert 'source="refs/lensmd/local/main"' in p and "\nn\n</cache>" in p
    assert "lensmd cache for" not in p


# --------------------------------------------------------------------------- #
# Per-branch caches against a bare "GitHub" remote
# --------------------------------------------------------------------------- #

A = "pkg/.lenses/api.cache.md"
B = "pkg/.lenses/other.cache.md"


@pytest.fixture
def remote_pair(repo, tmp_path_factory):
    """`repo` with a bare origin, plus a second clone (another machine / CI)."""
    bare = tmp_path_factory.mktemp("remote") / "origin.git"
    sh(repo, "git", "init", "-q", "--bare", str(bare))
    sh(repo, "git", "remote", "add", "origin", str(bare))
    sh(repo, "git", "push", "-q", "origin", "main")
    sh(repo, "git", "push", "-q", "origin", "main:feature")
    other = tmp_path_factory.mktemp("clone") / "other"
    sh(tmp_path_factory.getbasetemp(), "git", "clone", "-q", str(bare), str(other))
    return repo, other


def remote_files(root, branch):
    sha = lcache.remote_sha(root, "origin", branch)
    lcache.fetch(root)
    return lcache.snapshot_files(root, sha)


def test_cache_create_overlay_and_branch_isolation(remote_pair):
    repo, other = remote_pair
    assert lcache.push_files(repo, "origin", "main", {A: "main-a"}) == "updated"
    assert lcache.push_files(other, "origin", "main", {B: "main-b"}) == "updated"  # overlay
    assert remote_files(repo, "main") == {A: "main-a", B: "main-b"}
    assert lcache.push_files(repo, "origin", "main", {A: "main-a"}) == "unchanged"
    # a feature branch writes sparsely and never touches main's cache
    lcache.push_files(repo, "origin", "feature", {A: "feat-a"})
    lcache.fetch(other)
    assert lcache.lookup(other, A, "feature", "main") == ("feat-a", "refs/lensmd/origin/feature")
    assert lcache.lookup(other, B, "feature", "main") == ("main-b", "refs/lensmd/origin/main")
    assert lcache.lookup(other, A, "main", "main") == ("main-a", "refs/lensmd/origin/main")


def test_cache_lost_race_retries(remote_pair, monkeypatch):
    repo, other = remote_pair
    lcache.push_files(repo, "origin", "main", {A: "v1"})
    real = lcache.remote_sha
    calls = {"n": 0}

    def racing_remote_sha(root, remote, branch):
        sha = real(root, remote, branch)
        if calls["n"] == 0:  # someone else writes right after we read
            calls["n"] += 1
            lcache.push_files(other, "origin", "main", {B: "theirs"})
        return sha

    monkeypatch.setattr(lcache, "remote_sha", racing_remote_sha)
    assert lcache.push_files(repo, "origin", "main", {A: "v2"}) == "updated"
    monkeypatch.setattr(lcache, "remote_sha", real)
    assert remote_files(repo, "main") == {A: "v2", B: "theirs"}  # neither write lost


def test_pull_never_discards_local_writes(remote_pair):
    repo, other = remote_pair
    lcache.write_local(repo, "feature", {A: "local"})
    lcache.push_files(other, "origin", "feature", {A: "remote"})
    lcache.fetch(repo)
    assert lcache.lookup(repo, A, "feature", "main") == ("local", "refs/lensmd/local/feature")
    assert lcache.push_local(repo, "origin", "feature") == "updated"  # local wins, then cleared
    assert lcache.ref_sha(repo, "refs/lensmd/local/feature") is None
    assert remote_files(repo, "feature") == {A: "local"}


def test_merge_pr_cache_wins_and_drop_guard(remote_pair):
    repo, other = remote_pair
    lcache.push_files(repo, "origin", "main", {A: "main-a", B: "main-b"})
    lcache.push_files(repo, "origin", "feature", {A: "feat-a"})
    assert lcache.merge(repo, "origin", "feature", "main") == "updated"
    assert remote_files(repo, "main") == {A: "feat-a", B: "main-b"}
    # the branch still exists: its cache is kept; protected branches are never dropped
    assert lcache.drop(repo, "origin", "feature", {"main"}).startswith("kept")
    with pytest.raises(lcache.CacheError):
        lcache.drop(repo, "origin", "main", {"main"})
    sh(repo, "git", "push", "-q", "origin", ":feature")
    assert lcache.drop(repo, "origin", "feature", {"main"}) == "deleted"
    assert lcache.remote_sha(repo, "origin", "feature") is None


def test_gc_drops_dead_branches_and_prunes_dead_lenses(remote_pair):
    repo, _ = remote_pair
    lcache.push_files(repo, "origin", "main", {A: "a", B: "orphan"})
    lcache.push_files(repo, "origin", "gone", {A: "x"})  # no such branch
    lcache.push_files(repo, "origin", "feature", {A: "y"})
    actions = lcache.gc(repo, "origin", "main", {A})
    assert "drop cache of deleted branch gone" in actions
    assert f"prune main: {B} (lens no longer exists)" in actions
    assert set(lcache.remote_cache_branches(repo, "origin")) == {"main", "feature"}
    assert remote_files(repo, "main") == {A: "a"}


def test_current_branch_keys(remote_pair):
    repo, _ = remote_pair
    sh(repo, "git", "fetch", "-q", "origin")
    sh(repo, "git", "branch", "-q", "--set-upstream-to=origin/main", "main")
    assert lcache.current_branch(repo) == "main"                  # same-name tracking
    sh(repo, "git", "switch", "-q", "-c", "wip", "--track", "origin/feature")
    assert lcache.current_branch(repo) == "feature"               # wip tracks feature
    sh(repo, "git", "switch", "-q", "-c", "topic", "--track", "origin/main")
    assert lcache.current_branch(repo) == "topic"                 # never keyed as main
    sh(repo, "git", "switch", "-q", "-c", "loose", "--no-track", "main")
    assert lcache.current_branch(repo) == "loose"                 # no upstream


def banner(commit, body):
    return f"<!-- lensmd cache for pkg/api.lens.md @ {commit[:12]}: x -->\n\n{body}\n"


def test_newest_cache_wins_both_ways(remote_pair):
    repo, other = remote_pair
    old = git.run(repo, "rev-parse", "HEAD").strip()
    (repo / "pkg/api.py").write_text("x = 9\n")
    sh(repo, "git", "commit", "-qam", "newer")
    sh(repo, "git", "push", "-q", "origin", "main:feature")
    new = git.run(repo, "rev-parse", "HEAD").strip()

    # older local write vs newer CI cache: CI's wins on read, and push doesn't regress it
    lcache.write_local(repo, "feature", {A: banner(old, "local-old")})
    lcache.push_files(other, "origin", "feature", {A: banner(new, "ci-new")})
    lcache.fetch(repo)
    text, src = lcache.lookup(repo, A, "feature", "main")
    assert "ci-new" in text and src == "refs/lensmd/origin/feature"
    lcache.push_local(repo, "origin", "feature")
    assert "ci-new" in remote_files(repo, "feature")[A]

    # newer local write vs older CI cache: local wins on read and on push
    # (`other` has never fetched `new`, so it cannot prove ci-new is newer and overwrites it)
    lcache.push_files(other, "origin", "feature", {A: banner(old, "ci-old")})
    lcache.write_local(repo, "feature", {A: banner(new, "local-new")})
    lcache.fetch(repo)
    assert "local-new" in lcache.lookup(repo, A, "feature", "main")[0]
    lcache.push_local(repo, "origin", "feature")
    assert "local-new" in remote_files(repo, "feature")[A]


def test_staleness_tells_the_agent_what_changed(repo):
    c0 = git.run(repo, "rev-parse", "HEAD").strip()
    paths = ["pkg/api.lens.md", "pkg/api.py", "pkg/handlers/h.py"]
    st = lcache.staleness(repo, banner(c0, "x"), paths)
    assert st["status"] == "current" and st["changed"] == []
    (repo / "pkg/api.py").write_text("x = 2\n")
    sh(repo, "git", "commit", "-qam", "c1")
    (repo / "pkg/handlers/h.py").write_text("y = 3\n")  # uncommitted counts too
    st = lcache.staleness(repo, banner(c0, "x"), paths)
    assert st["status"] == "behind" and st["behind"] == 1
    assert st["changed"] == ["pkg/api.py", "pkg/handlers/h.py"]
    assert "1 commit(s) behind HEAD" in lcache.describe_staleness(st)
    assert lcache.staleness(repo, banner("f" * 40, "x"), paths)["status"] == "unknown-commit"
    assert lcache.staleness(repo, "no banner", paths)["status"] == "no-commit"
    sh(repo, "git", "switch", "-q", "-c", "side", c0)
    (repo / "other/o.py").write_text("side\n")
    sh(repo, "git", "commit", "-qam", "side")
    side = git.run(repo, "rev-parse", "HEAD").strip()
    sh(repo, "git", "switch", "-q", "main")
    assert lcache.staleness(repo, banner(side, "x"), paths)["status"] == "diverged"
    # the prompt carries the staleness sentence
    lens = parse_lens("pkg/api.lens.md", (repo / "pkg/api.lens.md").read_text())
    p = build_prompt(repo, None, lens, git.list_files(repo), None, None, (banner(c0, "x"), "r"))
    assert 'freshness="behind"' in p and "`pkg/api.py`" in p


def test_staleness_catches_deleted_renamed_and_untracked_files(repo):
    # Create two in-scope files and commit a baseline where the cache was computed.
    (repo / "pkg/gone.py").write_text("gone = 1\n")
    (repo / "pkg/moved.py").write_text("moved = 1\n")
    sh(repo, "git", "add", "pkg/gone.py", "pkg/moved.py")
    sh(repo, "git", "commit", "-qm", "baseline")
    c0 = git.run(repo, "rev-parse", "HEAD").strip()

    # Commit a deletion and a rename *out of* the lens folder.
    sh(repo, "git", "rm", "-q", "pkg/gone.py")
    sh(repo, "git", "mv", "pkg/moved.py", "other/moved.py")
    sh(repo, "git", "commit", "-qm", "delete and rename away")
    # Also add an untracked in-scope file and an unrelated untracked file outside scope.
    (repo / "pkg/brand_new.py").write_text("new = 1\n")
    (repo / "other/outside.py").write_text("out = 1\n")

    lens = parse_lens("pkg/api.lens.md", (repo / "pkg/api.lens.md").read_text())
    st = lcache.staleness(repo, banner(c0, "x"), lens)
    assert st["status"] == "behind" and st["behind"] == 1
    assert st["changed"] == ["pkg/brand_new.py", "pkg/gone.py", "pkg/moved.py"]
    p = build_prompt(repo, None, lens, git.list_files(repo), None, None, (banner(c0, "x"), "r"))
    for path in ("pkg/brand_new.py", "pkg/gone.py", "pkg/moved.py"):
        assert f"`{path}`" in p


def test_fetch_forces_noninteractive_ssh_and_askpass(repo, monkeypatch):
    seen = {}

    def fake_git_run(root, *args, **kwargs):
        seen["args"] = args
        seen["env"] = kwargs.get("env") or {}
        return ""

    monkeypatch.setattr(lcache.git, "run", fake_git_run)
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -i /tmp/key")
    lcache.fetch(repo, timeout=15)
    assert seen["args"][:3] == ("-c", "core.askPass=", "fetch")
    assert seen["env"]["GIT_SSH_COMMAND"] == "ssh -i /tmp/key -o BatchMode=yes"
    assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert seen["env"]["GIT_ASKPASS"] == ""
    assert seen["env"]["SSH_ASKPASS_REQUIRE"] == "never"

    # Don't duplicate BatchMode when user already set it
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -o BatchMode=yes -i /tmp/key")
    lcache.fetch(repo, timeout=15)
    assert seen["env"]["GIT_SSH_COMMAND"] == "ssh -o BatchMode=yes -i /tmp/key"


def test_offline_remote_degrades_gracefully(repo, tmp_path, capsys):
    sh(repo, "git", "remote", "add", "origin", str(tmp_path / "does-not-exist.git"))
    with pytest.raises(lcache.CacheError):
        lcache.fetch(repo, timeout=10)
    assert cli.main(["-C", str(repo), "cache", "pull"]) == 1   # clean error, no traceback
    assert cli.main(["-C", str(repo), "cache", "show"]) == 0
    assert "not set up in this clone" in capsys.readouterr().err
    (repo / "pkg/api.py").write_text("x = 4\n")
    fake = tmp_path / "fake.sh"
    fake.write_text('#!/bin/sh\ncat >/dev/null\necho \'{"verdict":"pass","summary":"s",'
                    '"cache":"c","findings":[]}\'\n')
    fake.chmod(0o755)
    assert cli.main(["-C", str(repo), "check", "--agent", f"cmd:{fake}", "--summary", os.devnull]) == 0
    assert "could not fetch lens caches" in capsys.readouterr().err


def test_snapshot_never_stores_paths_under_dot_github_at_root(repo):
    # GitHub rejects app-token pushes of trees with .github/workflows/* files.
    sha = lcache.make_snapshot(repo, {".github/workflows/.lenses/ci.cache.md": "x"}, "m")
    names = git.run(repo, "ls-tree", "-r", "--name-only", sha).split()
    assert names == ["files/.github/workflows/.lenses/ci.cache.md"]
    assert lcache.snapshot_files(repo, sha) == {".github/workflows/.lenses/ci.cache.md": "x"}


def test_bad_cache_paths_are_refused(repo, tmp_path):
    for bad in ["../x.cache.md", ".lenses/../../x.cache.md", "pkg/api.py", "pkg/.lenses/Bad.cache.md"]:
        with pytest.raises(lcache.CacheError):
            lcache.make_snapshot(repo, {bad: "x"}, "m")
    report = tmp_path / "r.json"
    report.write_text(json.dumps([
        {"lens": "pkg/api.lens.md", "verdict": "pass", "cache": "ok", "cache_path": A},
        {"lens": "pkg/api.lens.md", "verdict": "pass", "cache": "evil", "cache_path": "pkg/.lenses/x.cache.md"},
        {"lens": "pkg/api.lens.md", "verdict": "error", "cache": "nope", "cache_path": A},
    ]))
    assert cli._caches_from_report(str(report)) == {A: "ok"}


# --------------------------------------------------------------------------- #
# Antigravity (agy) backend
# --------------------------------------------------------------------------- #


def test_run_agy_settings_schema_and_stream_parsing(tmp_path, monkeypatch):
    seen = {}

    def fake_run(cmd, cwd, input, capture_output, text, timeout):
        seen["cmd"] = cmd
        seen["input"] = json.loads(input)
        schema_path = cmd[cmd.index("--json-schema") + 1]
        settings_path = cmd[cmd.index("--settings") + 1]
        seen["schema"] = json.loads(Path(schema_path).read_text())
        seen["settings"] = json.loads(Path(settings_path).read_text())
        lines = [
            json.dumps({"event": "init", "conversation_id": "id-1", "init": {"cwd": str(cwd)}}),
            json.dumps({"event": "step_update", "step_update": {"step_type": "agent_response"}}),
            json.dumps({
                "event": "result",
                "result": {
                    "status": "SUCCESS",
                    "response": '{"verdict":"pass","summary":"ok","findings":[],"cache":"m"}',
                    "structured_output": {"verdict": "pass", "summary": "ok", "findings": [], "cache": "m"},
                },
            }),
        ]
        return subprocess.CompletedProcess(cmd, 0, stdout="\n".join(lines) + "\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    obj, _ = lcheck.run_agy(tmp_path, "AGY-PROMPT", "gemini-4-neon-high", 120)
    assert obj == {"verdict": "pass", "summary": "ok", "findings": [], "cache": "m"}
    assert seen["cmd"][:5] == [
        "agy", "--input-format", "stream-json", "--output-format", "stream-json"
    ]
    assert seen["cmd"][-2:] == ["--model", "gemini-4-neon-high"]
    assert seen["input"] == {"event": "user", "message": {"content": "AGY-PROMPT"}}
    assert seen["schema"] == lcheck.VERDICT_SCHEMA
    s = seen["settings"]
    assert s["agentMode"] == "" and s["toolPermission"] == "request-review"
    assert s["allowNonWorkspaceAccess"] is False
    assert set(s["permissions"]["deny"]) == {
        "write_file(*)",
        "command(*)",
        "mcp(*)",
        "read_url(*)",
        "execute_url(*)",
        "read_file(.git)",
        f"read_file({(tmp_path / '.git').resolve().as_posix()})",
    }
    assert s["permissions"]["allow"] == [] and s["permissions"]["ask"] == []


def test_agy_settings_denies_worktree_gitdir(tmp_path):
    real_git = tmp_path / "main.git" / "worktrees" / "wt"
    real_git.mkdir(parents=True)
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".git").write_text("gitdir: ../main.git/worktrees/wt\n")

    deny = lcheck._agy_settings(wt)["permissions"]["deny"]
    assert "read_file(.git)" in deny
    assert f"read_file({(wt / '.git').resolve().as_posix()})" in deny
    assert f"read_file({real_git.resolve().as_posix()})" in deny


def test_verify_agy_surfaces_denied_actions_and_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(lcheck.shutil, "which", lambda name: "/usr/bin/agy" if name == "agy" else None)

    def mock_agy_output(result_obj, stderr=""):
        line = json.dumps({"event": "result", "result": result_obj}) + "\n"
        monkeypatch.setattr(
            subprocess,
            "run",
            lambda cmd, **kwargs: subprocess.CompletedProcess(cmd, 0, stdout=line, stderr=stderr),
        )

    # Reproduces agy's headless ask-denial empty-response quirk: status=SUCCESS, response="", denied_actions=[...]
    mock_agy_output(
        {
            "status": "SUCCESS",
            "response": "",
            "denied_actions": [{"action": "read_file", "target": ".git/modules/tinker/HEAD"}],
        },
        stderr='agy: no output produced — a tool required the "read_file" permission',
    )
    r = lcheck.verify(tmp_path, LENS, "prompt", "agy", None, 60)
    assert r.verdict == "error"
    assert "permission denial" in r.summary
    assert "read_file(.git/modules/tinker/HEAD)" in r.summary
    assert "no output produced" in r.raw

    # Non-SUCCESS status surfaces agy's error message instead of generic parse error
    mock_agy_output({"status": "ERROR", "response": "", "error": "invalid model"})
    r = lcheck.verify(tmp_path, LENS, "prompt", "agy", None, 60)
    assert r.verdict == "error"
    assert "status=ERROR" in r.summary and "invalid model" in r.summary
    assert "invalid model" in r.raw

    # If agy recovers and still returns a valid structured_output alongside denied_actions, keep the verdict
    mock_agy_output(
        {
            "status": "SUCCESS",
            "response": "",
            "structured_output": {"verdict": "pass", "summary": "ok", "findings": [], "cache": "c"},
            "denied_actions": [{"action": "read_file", "target": ".git/HEAD"}],
        }
    )
    r = lcheck.verify(tmp_path, LENS, "prompt", "agy", None, 60)
    assert r.verdict == "pass" and r.summary == "ok"


def test_parse_agy_stream_edge_cases():
    # Falls back to parsing response string when structured_output is absent
    ndjson = json.dumps({
        "event": "result",
        "result": {"status": "SUCCESS", "response": '{"verdict":"fail","summary":"s","findings":[],"cache":""}'},
    })
    assert lcheck._parse_agy_stream(ndjson)["verdict"] == "fail"
    # Non-SUCCESS status fails closed even if structured_output or response is present
    err_ndjson = json.dumps({
        "event": "result",
        "result": {
            "status": "ERROR",
            "error": "invalid model",
            "structured_output": {"verdict": "pass", "summary": "", "findings": [], "cache": ""},
        },
    })
    assert lcheck._parse_agy_stream(err_ndjson) is None
    # Single JSON envelope (--output-format json shape) is also accepted
    single = json.dumps({
        "status": "SUCCESS",
        "structured_output": {"verdict": "pass", "summary": "ok", "findings": [], "cache": ""},
    })
    assert lcheck._parse_agy_stream(single)["verdict"] == "pass"
    # Garbage fails closed
    assert lcheck._parse_agy_stream("not json at all") is None


def test_backend_selection_and_detect_agent(monkeypatch):
    available = set()
    monkeypatch.setattr(lcheck.shutil, "which", lambda name: f"/usr/bin/{name}" if name in available else None)

    with pytest.raises(ValueError, match="no agent found"):
        lcheck.detect_agent()

    available.add("agy")
    assert lcheck.detect_agent() == "agy"
    assert lcheck.get_backend("agy") is lcheck.run_agy

    available.add("codex")
    assert lcheck.detect_agent() == "codex"

    monkeypatch.setenv("LENS_AGENT", "agy")
    assert lcheck.detect_agent() == "agy"

    with pytest.raises(ValueError, match="not on PATH"):
        lcheck.get_backend("claude")

    with pytest.raises(ValueError, match="unknown agent"):
        lcheck.get_backend("gemini")

