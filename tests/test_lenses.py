import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from lensmd import backends as lbackends
from lensmd import cache as lcache
from lensmd import check as lcheck
from lensmd import cli, git
from lensmd import core as lcore
from lensmd.backends import extract_json
from lensmd.check import affected_lenses, build_prompt, to_result
from lensmd.core import (LensError, fingerprint, glob_to_regex, meta_path, parse_frontmatter,
                         parse_lens, symlink_escapes, validate_pattern)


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
    sh(repo, "git", "commit", "-qam", "edit api")
    report = tmp_path_factory.mktemp("out") / "r.json"
    rc = cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", f"cmd:{fake}",
                   "--report", str(report), "--summary", os.devnull])
    assert rc == 1
    [r] = json.loads(report.read_text())
    assert r["verdict"] == "fail" and r["cache_path"] == "pkg/.lenses/api.cache.md"
    # the cache went into the local ref, never into the working tree
    assert not (repo / "pkg/.lenses").exists()
    text, source = lcache.lookup(repo, "pkg/.lenses/api.cache.md", "main", "main")
    assert source == "refs/lensmd/local/main"
    assert text.startswith("<!-- lensmd cache for pkg/api.lens.md @ ") and text.endswith("n\n")
    # the banner is stripped before the cache is shown to the next agent
    [a] = affected(repo, base="HEAD~1")
    p = build_prompt(repo, a, a.lens, git.list_files(repo), "HEAD~1", None, (text, source))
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
    assert st.status == "current" and st.changed == ()
    (repo / "pkg/api.py").write_text("x = 2\n")
    sh(repo, "git", "commit", "-qam", "c1")
    (repo / "pkg/handlers/h.py").write_text("y = 3\n")  # uncommitted counts too
    st = lcache.staleness(repo, banner(c0, "x"), paths)
    assert st.status == "behind" and st.behind == 1
    assert st.changed == ("pkg/api.py", "pkg/handlers/h.py")
    assert "1 commit(s) behind HEAD" in lcache.describe_staleness(st)
    assert lcache.staleness(repo, banner("f" * 40, "x"), paths).status == "unknown-commit"
    assert lcache.staleness(repo, "no banner", paths).status == "no-commit"
    sh(repo, "git", "switch", "-q", "-c", "side", c0)
    (repo / "other/o.py").write_text("side\n")
    sh(repo, "git", "commit", "-qam", "side")
    side = git.run(repo, "rev-parse", "HEAD").strip()
    sh(repo, "git", "switch", "-q", "main")
    assert lcache.staleness(repo, banner(side, "x"), paths).status == "diverged"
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
    assert st.status == "behind" and st.behind == 1
    assert st.changed == ("pkg/brand_new.py", "pkg/gone.py", "pkg/moved.py")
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

    # _fetch_one also uses the non-interactive env and timeout
    seen.clear()
    monkeypatch.setattr(lcache, "ref_sha", lambda r, ref: "abc1234")
    lcache._fetch_one(repo, "origin", "main", "abc1234", timeout=15)
    assert seen["args"][:3] == ("-c", "core.askPass=", "fetch")
    assert seen["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert seen["env"]["SSH_ASKPASS_REQUIRE"] == "never"


def test_cache_show_strips_banner(repo, capsys):
    c0 = git.run(repo, "rev-parse", "HEAD").strip()
    lcache.write_local(repo, "main", {A: banner(c0, "body-only-map")})
    assert cli.main(["-C", str(repo), "cache", "show"]) == 0
    out = capsys.readouterr().out
    assert "body-only-map" in out
    assert "<!-- lensmd cache" not in out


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
    obj, _ = lbackends.run_agy(tmp_path, "AGY-PROMPT", "gemini-4-neon-high", 120)
    assert obj == {"verdict": "pass", "summary": "ok", "findings": [], "cache": "m"}
    assert seen["cmd"][:5] == [
        "agy", "--input-format", "stream-json", "--output-format", "stream-json"
    ]
    assert seen["cmd"][-2:] == ["--model", "gemini-4-neon-high"]
    assert seen["input"] == {"event": "user", "message": {"content": "AGY-PROMPT"}}
    assert seen["schema"] == lbackends.VERDICT_SCHEMA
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

    deny = lbackends._agy_settings(wt).permissions.deny
    assert "read_file(.git)" in deny
    assert f"read_file({(wt / '.git').resolve().as_posix()})" in deny
    assert f"read_file({real_git.resolve().as_posix()})" in deny


def test_verify_agy_surfaces_denied_actions_and_errors(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name: "/usr/bin/agy" if name == "agy" else None)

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
    assert lbackends._parse_agy_stream(ndjson)["verdict"] == "fail"
    # Non-SUCCESS status fails closed even if structured_output or response is present
    err_ndjson = json.dumps({
        "event": "result",
        "result": {
            "status": "ERROR",
            "error": "invalid model",
            "structured_output": {"verdict": "pass", "summary": "", "findings": [], "cache": ""},
        },
    })
    assert lbackends._parse_agy_stream(err_ndjson) is None
    # Single JSON envelope (--output-format json shape) is also accepted
    single = json.dumps({
        "status": "SUCCESS",
        "structured_output": {"verdict": "pass", "summary": "ok", "findings": [], "cache": ""},
    })
    assert lbackends._parse_agy_stream(single)["verdict"] == "pass"
    # Garbage fails closed
    assert lbackends._parse_agy_stream("not json at all") is None


def test_backend_selection_and_detect_agent(monkeypatch):
    available = set()
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}" if name in available else None)

    with pytest.raises(ValueError, match="no agent found"):
        lbackends.detect_agent()

    available.add("agy")
    assert lbackends.detect_agent() == "agy"
    assert lbackends.get_backend("agy") is lbackends.run_agy

    available.add("codex")
    assert lbackends.detect_agent() == "codex"

    monkeypatch.setenv("LENS_AGENT", "agy")
    assert lbackends.detect_agent() == "agy"

    with pytest.raises(ValueError, match="not on PATH"):
        lbackends.get_backend("claude")

    with pytest.raises(ValueError, match="unknown agent"):
        lbackends.get_backend("gemini")


# --------------------------------------------------------------------------- #
# CI pass-cache persistence (refs/lensmd/cache/*) & usage reporting
# --------------------------------------------------------------------------- #


def test_ci_pass_cache_persists_across_ephemeral_runners(remote_pair, tmp_path, monkeypatch):
    repo, other = remote_pair
    # Add a second lens in `other/` on main so a PR can touch two lenses.
    (repo / "other/other.lens.md").write_text("# Other\n\n- o is positive.\n")
    sh(repo, "git", "add", "other/other.lens.md")
    sh(repo, "git", "commit", "-qm", "add other lens")
    sh(repo, "git", "push", "-q", "origin", "main")
    base_sha = git.run(repo, "rev-parse", "HEAD").strip()

    # PR branch touches both lenses.
    sh(repo, "git", "checkout", "-qB", "feature", "main")
    (repo / "pkg/api.py").write_text("x = 10\n")
    (repo / "other/o.py").write_text("o = -1\n")
    sh(repo, "git", "commit", "-qam", "pr commit 1")
    sh(repo, "git", "push", "-qf", "origin", "feature")
    head1 = git.run(repo, "rev-parse", "HEAD").strip()

    # Fake `agy` backend: passes api.lens.md, fails other.lens.md on o = -1, emits usage.
    called: list[str] = []
    monkeypatch.setattr(shutil, "which", lambda n: "/usr/bin/agy" if n == "agy" else None)

    def fake_run_agy(root, prompt, model, timeout, *, effort=None):
        if "pkg/api.lens.md" in prompt:
            called.append("pkg/api.lens.md")
            out = {"verdict": "pass", "summary": "api ok", "findings": [], "cache": "api map"}
        else:
            called.append("other/other.lens.md")
            verdict = "fail" if "o = -1" in (root / "other/o.py").read_text() else "pass"
            findings = ([{"severity": "error", "kind": "drift", "claim": "o is positive",
                          "file": "other/o.py", "line": 1, "explanation": "neg", "suggestion": "fix"}]
                        if verdict == "fail" else [])
            out = {"verdict": verdict, "summary": f"other {verdict}", "findings": findings, "cache": "other map"}
        raw = json.dumps({
            "event": "result",
            "result": {
                "status": "SUCCESS",
                "num_turns": 4,
                "usage": {
                    "input_tokens": 1200,
                    "cache_read_tokens": 3000,
                    "output_tokens": 250,
                    "thinking_tokens": 100,
                    "total_tokens": 4550,
                },
                "structured_output": out,
            },
        }) + "\n"
        return out, raw

    monkeypatch.setattr(lbackends, "run_agy", fake_run_agy)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_HEAD_REF", "feature")
    monkeypatch.setenv("GITHUB_BASE_REF", "main")
    monkeypatch.setenv("LENS_MODEL", "gemini-3.8-flash")

    # Runner 1: check commit 1 (api passes, other fails), then CI cache job pushes report.
    report1 = tmp_path / "report1.json"
    summary1 = tmp_path / "summary1.md"
    rc1 = cli.main([
        "-C", str(repo), "check", "--agent", "agy", "--no-write-cache",
        "--base", base_sha, "--head", head1,
        "--report", str(report1), "--summary", str(summary1),
    ])
    assert rc1 == 1
    assert set(called) == {"pkg/api.lens.md", "other/other.lens.md"}
    assert cli.main([
        "-C", str(repo), "cache", "push", "--branch", "feature", "--from-report", str(report1),
    ]) == 0
    rf = remote_files(repo, "feature")
    assert "pkg/.lenses/api.cache.md" in rf
    assert "pkg/.lenses/api.pass.json" in rf
    assert "other/.lenses/other.cache.md" in rf
    assert "other/.lenses/other.pass.json" not in rf  # failed lens has no pass receipt

    # Push commit 2 fixing only other/o.py (still distinct from main's original content).
    (repo / "other/o.py").write_text("o = 2\n")
    sh(repo, "git", "commit", "-qam", "fix other")
    sh(repo, "git", "push", "-q", "origin", "feature")
    head2 = git.run(repo, "rev-parse", "HEAD").strip()

    # Runner 2: fresh clone `other` (no local pass cache!), detached at head2 like actions/checkout.
    sh(other, "git", "fetch", "-q", "origin")
    sh(other, "git", "checkout", "-q", "--detach", head2)
    assert not (git.git_dir(other) / "lensmd-pass-cache.json").exists()

    called.clear()
    report2 = tmp_path / "report2.json"
    summary2 = tmp_path / "summary2.md"
    rc2 = cli.main([
        "-C", str(other), "check", "--agent", "agy", "--no-write-cache",
        "--base", base_sha, "--head", head2,
        "--report", str(report2), "--summary", str(summary2),
    ])
    assert rc2 == 0
    # Only `other/other.lens.md` was checked; `pkg/api.lens.md` was skipped via refs/lensmd/origin/feature!
    assert called == ["other/other.lens.md"]

    rows = {r["lens"]: r for r in json.loads(report2.read_text())}
    assert rows["pkg/api.lens.md"]["cached"] is True
    assert rows["pkg/api.lens.md"]["verdict"] == "pass"
    assert rows["other/other.lens.md"]["cached"] is False
    assert rows["other/other.lens.md"]["model"] == "gemini-3.8-flash"
    assert rows["other/other.lens.md"]["usage"]["input_tokens"] == 1200
    assert rows["other/other.lens.md"]["usage"]["cached_input_tokens"] == 3000
    assert rows["other/other.lens.md"]["usage"]["turns"] == 4

    md = summary2.read_text()
    assert "| Lens | Verdict | Time | Usage |" in md
    assert "cached pass" in md
    assert "4 turns, 1.2k in (3.0k cached), 250 out (100 think)" in md
    assert "2/2 pass (1 cached)" in md


def test_pass_cache_respects_model_agent_and_force(remote_pair, tmp_path, monkeypatch):
    repo, _ = remote_pair
    (repo / "pkg/api.py").write_text("x = 42\n")
    calls: list[tuple[str, str | None]] = []

    def fake_verify(root, lens, prompt, agent, model, timeout, *, effort=None):
        calls.append((agent, model))
        return lcheck.Result(lens.path, "pass", "ok", agent=agent, model=model, duration_s=1.0)

    monkeypatch.setattr(cli, "verify", fake_verify)
    monkeypatch.setattr(cli, "detect_agent", lambda: "agy")
    monkeypatch.delenv("LENS_MODEL", raising=False)

    # First check with default model (None)
    assert cli.main(["-C", str(repo), "check", "--offline", "--summary", os.devnull]) == 0
    assert calls == [("agy", None)]

    # Empty LENS_MODEL still matches default model (None) -> cached pass
    monkeypatch.setenv("LENS_MODEL", "")
    assert cli.main(["-C", str(repo), "check", "--offline", "--summary", os.devnull]) == 0
    assert len(calls) == 1

    # Switching LENS_MODEL invalidates cached pass
    monkeypatch.setenv("LENS_MODEL", "gemini-3.8-flash")
    assert cli.main(["-C", str(repo), "check", "--offline", "--summary", os.devnull]) == 0
    assert calls[-1] == ("agy", "gemini-3.8-flash")

    # Same LENS_MODEL hits cache
    assert cli.main(["-C", str(repo), "check", "--offline", "--summary", os.devnull]) == 0
    assert len(calls) == 2

    # --model overrides LENS_MODEL and invalidates cached pass
    assert cli.main(["-C", str(repo), "check", "--offline", "--model", "gemini-4-neon",
                     "--summary", os.devnull]) == 0
    assert calls[-1] == ("agy", "gemini-4-neon")

    # Switching agent invalidates cached pass
    assert cli.main(["-C", str(repo), "check", "--offline", "--agent", "claude",
                     "--model", "gemini-4-neon", "--summary", os.devnull]) == 0
    assert calls[-1] == ("claude", "gemini-4-neon")

    # --force ignores cached pass even when agent + model match
    assert cli.main(["-C", str(repo), "check", "--offline", "--agent", "claude",
                     "--model", "gemini-4-neon", "--force", "--summary", os.devnull]) == 0
    assert len(calls) == 5


def test_pass_receipt_lifecycle_and_validation(remote_pair, tmp_path, capsys):
    repo, other = remote_pair
    c0 = git.run(repo, "rev-parse", "HEAD").strip()
    (repo / "pkg/api.py").write_text("x = 9\n")
    sh(repo, "git", "commit", "-qam", "c1")
    sh(repo, "git", "push", "-q", "origin", "main:feature")
    c1 = git.run(repo, "rev-parse", "HEAD").strip()

    pass_a = "pkg/.lenses/api.pass.json"
    pass_b = "other/.lenses/other.pass.json"
    fp = "a" * 64
    older_rec = json.dumps({"lens": "pkg/api.lens.md", "fingerprint": fp, "verdict": "pass",
                            "agent": "agy", "model": None, "commit": c0[:12], "checked_at": 100})
    newer_rec = json.dumps({"lens": "pkg/api.lens.md", "fingerprint": fp, "verdict": "pass",
                            "agent": "agy", "model": "flash", "commit": c1[:12], "checked_at": 200})

    # Newest commit wins on push (older pass never regresses newer server pass)
    lcache.push_files(repo, "origin", "feature", {pass_a: newer_rec, pass_b: newer_rec})
    lcache.push_files(repo, "origin", "feature", {pass_a: older_rec})
    assert json.loads(remote_files(repo, "feature")[pass_a])["commit"] == c1[:12]

    # Merge copies .pass.json onto base; gc prunes orphaned .pass.json
    assert lcache.merge(repo, "origin", "feature", "main") == "updated"
    assert pass_a in remote_files(repo, "main") and pass_b in remote_files(repo, "main")
    actions = lcache.gc(repo, "origin", "main", {A, pass_a})
    assert f"prune main: {pass_b} (lens no longer exists)" in actions
    assert pass_a in remote_files(repo, "main") and pass_b not in remote_files(repo, "main")

    # cmd_status reports remote ref passes too
    lcache.fetch(other)
    # Build matching fingerprint in `other` after pulling main's commit
    sh(other, "git", "fetch", "-q", "origin")
    sh(other, "git", "checkout", "-q", "--detach", c1)
    lens_obj = parse_lens("pkg/api.lens.md", (other / "pkg/api.lens.md").read_text())
    real_fp = cli.fingerprint(other, lens_obj, git.list_files(other))
    real_rec = json.dumps({"lens": "pkg/api.lens.md", "fingerprint": real_fp, "verdict": "pass",
                           "agent": "agy", "model": "flash", "commit": c1[:12], "checked_at": 200})
    lcache.push_files(repo, "origin", "main", {pass_a: real_rec})
    lcache.fetch(other)
    assert cli.main(["-C", str(other), "status"]) == 0
    assert "fresh (passed with agy/flash" in capsys.readouterr().out

    # Invalid .pass.json paths are refused by make_snapshot
    for bad in ["../x.pass.json", ".lenses/../../x.pass.json", "pkg/.lenses/Bad.pass.json"]:
        with pytest.raises(lcache.CacheError):
            lcache.make_snapshot(repo, {bad: "{}"}, "m")

    # _passes_from_report rejects failed, cached, bad-fingerprint, and path-traversal entries
    report = tmp_path / "r.json"
    report.write_text(json.dumps([
        {"lens": "pkg/api.lens.md", "verdict": "pass", "fingerprint": fp, "agent": "agy",
         "model": "flash", "commit": c1[:12], "cached": False},
        {"lens": "pkg/api.lens.md", "verdict": "pass", "fingerprint": fp, "agent": "agy", "cached": True},
        {"lens": "pkg/api.lens.md", "verdict": "fail", "fingerprint": fp, "agent": "agy"},
        {"lens": "pkg/api.lens.md", "verdict": "pass", "fingerprint": "not-sha256", "agent": "agy"},
        {"lens": "../evil.lens.md", "verdict": "pass", "fingerprint": fp, "agent": "agy"},
    ]))
    passes = cli._passes_from_report(str(report))
    assert list(passes) == [pass_a]
    parsed = json.loads(passes[pass_a])
    assert parsed["fingerprint"] == fp and parsed["agent"] == "agy" and parsed["model"] == "flash"


def test_usage_extraction_formatting_and_to_result_cache_path(tmp_path, monkeypatch):
    # to_result must not leak raw into cache_path
    r_ok = to_result(LENS, {"verdict": "pass", "summary": "ok", "findings": [], "cache": ""}, "RAW-OUT")
    assert r_ok.cache_path == "" and r_ok.raw == "RAW-OUT"

    # Claude usage extraction
    claude_stdout = json.dumps({
        "type": "result",
        "num_turns": 6,
        "total_cost_usd": 0.0421,
        "usage": {
            "input_tokens": 1200,
            "cache_read_input_tokens": 25000,
            "cache_creation_input_tokens": 5000,
            "output_tokens": 450,
        },
        "structured_output": {"verdict": "pass", "summary": "ok", "findings": [], "cache": ""},
    })
    cu = lbackends.extract_usage("claude", claude_stdout + "\n[stderr]\nwarn")
    assert cu == lbackends.Usage(
        input_tokens=1200,
        cached_input_tokens=25000,
        cache_creation_tokens=5000,
        output_tokens=450,
        turns=6,
        cost_usd=0.0421,
    )
    assert lbackends.format_usage(cu) == "6 turns, 1.2k in (25.0k cached, 5.0k cache-write), 450 out, $0.04"
    assert lbackends.format_usage(lbackends.Usage(input_tokens=2, cache_creation_tokens=4345, output_tokens=100)) == (
        "2 in (4.3k cache-write), 100 out"
    )

    # agy usage extraction works even when agy aborts on denied_actions (AgentError)
    monkeypatch.setattr(shutil, "which", lambda n: "/usr/bin/agy" if n == "agy" else None)
    agy_line = json.dumps({
        "event": "result",
        "result": {
            "status": "SUCCESS",
            "response": "",
            "num_turns": 23,
            "denied_actions": [{"action": "read_file", "target": ".git/HEAD"}],
            "usage": {
                "input_tokens": 71549,
                "cache_read_tokens": 33743,
                "output_tokens": 1624,
                "thinking_tokens": 791,
                "total_tokens": 106916,
            },
        },
    }) + "\n"
    monkeypatch.setattr(
        subprocess, "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=agy_line, stderr=""),
    )
    r_err = lcheck.verify(tmp_path, LENS, "prompt", "agy", "gemini-4-hydrogen", 60)
    assert r_err.verdict == "error"
    assert r_err.agent == "agy" and r_err.model == "gemini-4-hydrogen"
    assert r_err.usage.input_tokens == 71549
    assert r_err.usage.cached_input_tokens == 33743
    assert r_err.usage.thinking_tokens == 791
    assert r_err.usage.turns == 23
    assert lbackends.format_usage(r_err.usage) == "23 turns, 71.5k in (33.7k cached), 1.6k out (791 think)"

    # sum_usage aggregates across results
    tot = lbackends.sum_usage([
        lcheck.Result("a.lens.md", "pass", "ok", usage=cu),
        r_err,
    ])
    assert tot.turns == 29
    assert tot.input_tokens == 72749
    assert tot.cached_input_tokens == 58743
    assert tot.cache_creation_tokens == 5000
    assert tot.output_tokens == 2074
    assert tot.cost_usd == 0.0421


# --------------------------------------------------------------------------- #
# Proof-carrying witness verification
# --------------------------------------------------------------------------- #


def test_hydrate_witness_rehydrates_real_files_and_rejects_escapes(repo):
    (repo / "pkg/api.py").write_text("x = 1\ny = 2\nz = 3\n")
    (repo / ".gitignore").write_text("pkg/secret.py\n")
    (repo / "pkg/secret.py").write_text("TOKEN = 'shh'\n")
    lens = parse_lens("pkg/api.lens.md", (repo / "pkg/api.lens.md").read_text())
    files = git.list_files(repo)

    def make_w(cites, target=lens):
        return lcache.WitnessRecord(
            lens=target.path,
            fingerprint="0" * 64,
            verdict="pass",
            agent="claude",
            evidence=(lcache.EvidenceItem(
                claim="x is positive",
                citations=tuple(cites),
                reasoning="line 1 sets x=1",
            ),),
        )

    # Valid citation re-reads real repo content, clamps end_line, and deduplicates ranges
    res = lcheck.hydrate_witness(repo, lens, files, make_w([
        lcache.Citation("pkg/api.py", 1, 99),
        lcache.Citation("pkg/api.py", 1, 3),
    ]))
    assert res is not None
    assert "### `pkg/api.py:1-3`" in res.excerpts
    assert "L1: x = 1\nL2: y = 2\nL3: z = 3" in res.excerpts
    assert res.excerpts.count("### `pkg/api.py:1-3`") == 1
    assert res.evidence[0].citations[0].end_line == 3

    # Out-of-scope file, lens file itself, gitignored file, empty citations, path traversal, out-of-bounds, bool rejected
    for bad in [
        [],
        [lcache.Citation("other/o.py", 1, 1)],
        [lcache.Citation("pkg/api.lens.md", 1, 1)],
        [lcache.Citation("pkg/secret.py", 1, 1)],
        [lcache.Citation("../pkg/api.py", 1, 1)],
        [lcache.Citation("pkg/api.py", 50, 55)],
        [lcache.Citation("pkg/api.py", 3, 1)],
        [lcache.Citation("pkg/api.py", True, 2)],
    ]:
        assert lcheck.hydrate_witness(repo, lens, files, make_w(bad)) is None

    # Root recursive lens still cannot hydrate .git/config (not in git.list_files())
    root_lens = parse_lens("root.lens.md", "---\nscope: ['**']\n---\n# Root\n- claim\n")
    assert lcheck.hydrate_witness(repo, root_lens, files, make_w(
        [lcache.Citation(".git/config", 1, 1)], target=root_lens,
    )) is None

    # Symlink escaping the lens folder is rejected even when listed in files
    (repo / "pkg/escape.py").symlink_to(repo / "other/o.py")
    assert lcheck.hydrate_witness(repo, lens, git.list_files(repo), make_w([
        lcache.Citation("pkg/escape.py", 1, 1),
    ])) is None

    # In-folder symlinks to a gitignored file or .git/config are also rejected
    (repo / "pkg/link_secret.py").symlink_to(repo / "pkg/secret.py")
    assert lcheck.hydrate_witness(repo, lens, git.list_files(repo), make_w([
        lcache.Citation("pkg/link_secret.py", 1, 1),
    ])) is None
    (repo / "link_gitcfg.py").symlink_to(repo / ".git/config")
    assert lcheck.hydrate_witness(repo, root_lens, git.list_files(repo), make_w(
        [lcache.Citation("link_gitcfg.py", 1, 1)], target=root_lens,
    )) is None

    # Wrong lens / non-pass verdict / empty evidence rejected
    ev = res.evidence
    assert lcheck.hydrate_witness(repo, lens, files, lcache.WitnessRecord("other.lens.md", "0" * 64, "pass", "claude", evidence=ev)) is None
    assert lcheck.hydrate_witness(repo, lens, files, lcache.WitnessRecord("pkg/api.lens.md", "0" * 64, "fail", "claude", evidence=ev)) is None
    assert lcheck.hydrate_witness(repo, lens, files, lcache.WitnessRecord("pkg/api.lens.md", "0" * 64, "pass", "claude", evidence=())) is None


def test_tool_free_backends_and_witness_result_fail_closed(tmp_path, monkeypatch):
    seen_cmds = []

    def fake_claude_run(cmd, cwd, input, capture_output, text, timeout):
        seen_cmds.append(cmd)
        env = {"structured_output": {"verdict": "pass", "summary": "verified", "findings": []}}
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(env), stderr="")

    monkeypatch.setattr(subprocess, "run", fake_claude_run)
    obj, _ = lbackends.run_claude(tmp_path, "WP", "claude-haiku-4-5", 60,
                               schema=lbackends.WITNESS_VERDICT_SCHEMA, no_tools=True)
    assert obj == {"verdict": "pass", "summary": "verified", "findings": []}
    cmd = seen_cmds[-1]
    assert cmd[cmd.index("--tools") + 1] == ""
    assert "--allowedTools" not in cmd
    assert json.loads(cmd[cmd.index("--json-schema") + 1]) == lbackends.WITNESS_VERDICT_SCHEMA
    assert cmd[cmd.index("--model") + 1] == "claude-haiku-4-5"

    seen_agy = {}

    def fake_agy_run(cmd, cwd, input, capture_output, text, timeout):
        seen_agy["cmd"] = cmd
        seen_agy["schema"] = json.loads(Path(cmd[cmd.index("--json-schema") + 1]).read_text())
        seen_agy["settings"] = json.loads(Path(cmd[cmd.index("--settings") + 1]).read_text())
        line = json.dumps({"event": "result", "result": {
            "status": "SUCCESS",
            "structured_output": {"verdict": "escalate", "summary": "missing file", "findings": []},
        }}) + "\n"
        return subprocess.CompletedProcess(cmd, 0, stdout=line, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_agy_run)
    obj, _ = lbackends.run_agy(tmp_path, "WP", "gemini-3.8-flash", 60,
                            schema=lbackends.WITNESS_VERDICT_SCHEMA, no_tools=True)
    assert obj["verdict"] == "escalate"
    assert "--disable-slash-commands" in seen_agy["cmd"]
    assert seen_agy["cmd"][seen_agy["cmd"].index("--effort") + 1] == "low"
    assert "read_file(*)" in seen_agy["settings"]["permissions"]["deny"]
    assert seen_agy["schema"] == lbackends.WITNESS_VERDICT_SCHEMA

    # Backends without a tool-free mode (codex, cmd:) fail closed to escalate without running
    assert lcheck.verify_witness(tmp_path, LENS, "WP", "codex", None, 60).verdict == "escalate"
    assert lcheck.verify_witness(tmp_path, LENS, "WP", "cmd:true", None, 60).verdict == "escalate"

    # to_witness_result fails closed to escalate on garbage/bad verdicts and downgrades pass+error to fail
    assert lcheck.to_witness_result(LENS, None, "bad").verdict == "escalate"
    assert lcheck.to_witness_result(LENS, {"verdict": "maybe"}, "bad").verdict == "escalate"
    r_down = lcheck.to_witness_result(
        LENS, {"verdict": "pass", "summary": "s", "findings": [{"severity": "error"}]}, ""
    )
    assert r_down.verdict == "fail" and r_down.verified_by == "witness"


def test_witness_verification_end_to_end_escalation_and_lifecycle(remote_pair, tmp_path, monkeypatch):
    repo, other = remote_pair
    base_sha = git.run(repo, "rev-parse", "HEAD").strip()

    # PR branch edits pkg/api.py
    sh(repo, "git", "checkout", "-qB", "feature", "main")
    (repo / "pkg/api.py").write_text("x = 123\n")
    sh(repo, "git", "commit", "-qam", "set x=123")
    sh(repo, "git", "push", "-qf", "origin", "feature")
    head_sha = git.run(repo, "rev-parse", "HEAD").strip()

    # 1. Local developer runs `lensmd check --agent claude` (producing evidence + local .pass.json)
    #    and publishes via `lensmd cache push`.
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    monkeypatch.delenv("LENS_MODEL", raising=False)
    monkeypatch.delenv("LENS_JUDGE_MODEL", raising=False)
    evidence = [lcache.EvidenceItem(
        claim="x is positive",
        citations=(lcache.Citation("pkg/api.py", 1, 1),),
        reasoning="x is assigned 123 which is positive",
    )]

    def fake_local_verify(root, lens, prompt, agent, model, timeout, *, effort=None):
        return lcheck.Result(
            lens.path, "pass", "local ok", cache="api map",
            agent=agent, model=model, evidence=evidence, duration_s=12.0,
        )

    monkeypatch.setattr(cli, "verify", fake_local_verify)
    assert cli.main(["-C", str(repo), "check", "--agent", "claude", "--summary", os.devnull]) == 0
    assert cli.main(["-C", str(repo), "cache", "push", "--branch", "feature"]) == 0
    rf = remote_files(repo, "feature")
    assert "pkg/.lenses/api.pass.json" in rf
    assert "pkg/.lenses/api.witness.json" in rf
    assert json.loads(rf["pkg/.lenses/api.pass.json"])["origin"] == "local"

    # 2. Fresh CI runner checks out PR head with `--agent claude --verify-witness --judge-model haiku`.
    #    Even though agent matches (`claude`), local pass has origin="local" so CI runs the tool-free judge!
    sh(other, "git", "fetch", "-q", "origin")
    sh(other, "git", "checkout", "-q", "--detach", head_sha)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_HEAD_REF", "feature")
    monkeypatch.setenv("GITHUB_BASE_REF", "main")

    full_calls: list[str] = []
    judge_calls: list[tuple[str, str | None, str]] = []

    def fake_full_verify(root, lens, prompt, agent, model, timeout, *, effort=None):
        full_calls.append(lens.path)
        return lcheck.Result(
            lens.path, "pass", "full ok", cache="api map", agent=agent, model=model,
            evidence=evidence, duration_s=30.0,
            usage=lbackends.Usage(turns=8, input_tokens=5000, output_tokens=800),
        )

    judge_verdict = {"verdict": "pass", "summary": "witness valid", "findings": []}

    def fake_judge_verify(root, lens, prompt, agent, model, timeout, *, effort=None):
        judge_calls.append((agent, model, prompt))
        return lcheck.Result(
            lens.path, judge_verdict["verdict"], judge_verdict["summary"],
            list(judge_verdict["findings"]),
            agent=agent, model=model, verified_by="witness", duration_s=1.5,
            usage=lbackends.Usage(turns=1, input_tokens=900, output_tokens=80, cost_usd=0.01),
        )

    monkeypatch.setattr(cli, "verify", fake_full_verify)
    monkeypatch.setattr(cli, "verify_witness", fake_judge_verify)

    report1 = tmp_path / "ci-report1.json"
    summary1 = tmp_path / "ci-summary1.md"
    rc1 = cli.main([
        "-C", str(other), "check", "--agent", "claude", "--verify-witness",
        "--judge-model", "haiku", "--no-write-cache",
        "--base", base_sha, "--head", head_sha,
        "--report", str(report1), "--summary", str(summary1),
    ])
    assert rc1 == 0
    assert full_calls == []  # Full agentic check was NOT needed!
    assert len(judge_calls) == 1
    assert judge_calls[0][1] == "haiku"
    # Judge received repo-rehydrated line from real checkout + real diff
    assert "L1: x = 123" in judge_calls[0][2]
    assert '<excerpts source="repo-verified">' in judge_calls[0][2]
    assert "⚡ witness pass" in summary1.read_text()

    # CI cache job publishes report1 -> writes origin="ci" .pass.json
    assert cli.main(["-C", str(other), "cache", "push", "--branch", "feature",
                     "--from-report", str(report1)]) == 0
    ci_pass = json.loads(remote_files(other, "feature")["pkg/.lenses/api.pass.json"])
    assert ci_pass["origin"] == "ci" and ci_pass["verified_by"] == "witness" and ci_pass["judge_model"] == "haiku"

    # 3. Second CI run on same commit (wipe local pass cache to simulate fresh runner):
    #    hits CI's origin="ci" .pass.json -> 0 judge calls AND 0 full calls!
    (git.git_dir(other) / "lensmd-pass-cache.json").unlink(missing_ok=True)
    judge_calls.clear()
    full_calls.clear()
    assert cli.main([
        "-C", str(other), "check", "--agent", "claude", "--verify-witness",
        "--judge-model", "haiku", "--no-write-cache",
        "--base", base_sha, "--head", head_sha, "--summary", os.devnull,
    ]) == 0
    assert judge_calls == [] and full_calls == []

    # 4. Escalation: change --judge-model so CI pass cache misses, judge returns `escalate` ->
    #    automatically falls back to full check and sums usage!
    (git.git_dir(other) / "lensmd-pass-cache.json").unlink(missing_ok=True)
    judge_verdict.update({"verdict": "escalate", "summary": "need full audit", "findings": []})
    report_esc = tmp_path / "ci-esc.json"
    assert cli.main([
        "-C", str(other), "check", "--agent", "claude", "--verify-witness",
        "--judge-model", "sonnet", "--no-write-cache",
        "--base", base_sha, "--head", head_sha,
        "--report", str(report_esc), "--summary", os.devnull,
    ]) == 0
    assert len(judge_calls) == 1 and full_calls == ["pkg/api.lens.md"]
    esc_row = json.loads(report_esc.read_text())[0]
    assert esc_row["usage"]["input_tokens"] == 5900  # 900 (judge) + 5000 (full)
    assert esc_row["duration_s"] == 31.5

    # 5. Fail: judge returns `fail` -> fails immediately without full check!
    (git.git_dir(other) / "lensmd-pass-cache.json").unlink(missing_ok=True)
    judge_calls.clear()
    full_calls.clear()
    judge_verdict.update({
        "verdict": "fail", "summary": "violated",
        "findings": [lcheck.Finding(
            severity="error", kind="drift", claim="x", file="pkg/api.py",
            line=1, explanation="bad", suggestion="fix",
        )],
    })
    assert cli.main([
        "-C", str(other), "check", "--agent", "claude", "--verify-witness",
        "--judge-model", "sonnet", "--no-write-cache",
        "--base", base_sha, "--head", head_sha, "--summary", os.devnull,
    ]) == 1
    assert len(judge_calls) == 1 and full_calls == []

    # 6. Lifecycle & validation: merge copies .witness.json, gc prunes orphaned .witness.json,
    #    bad witness paths refused.
    assert lcache.merge(other, "origin", "feature", "main") == "updated"
    assert "pkg/.lenses/api.witness.json" in remote_files(other, "main")
    actions = lcache.gc(other, "origin", "main", {A, "pkg/.lenses/api.pass.json"})
    assert "prune main: pkg/.lenses/api.witness.json (lens no longer exists)" in actions
    assert "pkg/.lenses/api.witness.json" not in remote_files(other, "main")
    with pytest.raises(lcache.CacheError):
        lcache.make_snapshot(repo, {"../bad.witness.json": "{}"}, "m")


def test_effort_flags_and_pass_cache_invalidation(remote_pair, tmp_path, monkeypatch):
    repo, _ = remote_pair
    seen_cmds = []

    def fake_run(cmd, cwd, input, capture_output, text, timeout):
        seen_cmds.append(cmd)
        if cmd[0] == "claude":
            env = {"structured_output": {"verdict": "pass", "summary": "ok", "findings": [], "cache": "", "evidence": []}}
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(env), stderr="")
        line = json.dumps({"event": "result", "result": {
            "status": "SUCCESS",
            "structured_output": {"verdict": "pass", "summary": "ok", "findings": [], "cache": "", "evidence": []},
        }}) + "\n"
        return subprocess.CompletedProcess(cmd, 0, stdout=line, stderr="")

    with monkeypatch.context() as m:
        m.setattr(subprocess, "run", fake_run)
        lbackends.run_claude(tmp_path, "P", "claude-opus-5-6", 60, effort="medium")
        assert seen_cmds[-1][seen_cmds[-1].index("--effort") + 1] == "medium"
        lbackends.run_claude(tmp_path, "P", "claude-opus-5-6", 60, schema=lbackends.WITNESS_VERDICT_SCHEMA,
                          no_tools=True, effort="medium")
        assert seen_cmds[-1][seen_cmds[-1].index("--effort") + 1] == "medium"
        assert seen_cmds[-1][seen_cmds[-1].index("--tools") + 1] == ""

        lbackends.run_agy(tmp_path, "P", "gemini-3.8-flash", 60, effort="high")
        assert seen_cmds[-1][seen_cmds[-1].index("--effort") + 1] == "high"
        lbackends.run_agy(tmp_path, "P", "gemini-3.8-flash", 60, schema=lbackends.WITNESS_VERDICT_SCHEMA,
                       no_tools=True, effort="medium")
        assert seen_cmds[-1][seen_cmds[-1].index("--effort") + 1] == "medium"

    # Pass cache invalidates when LENS_EFFORT / --effort changes
    (repo / "pkg/api.py").write_text("x = 77\n")
    calls: list[tuple[str | None, str | None]] = []

    def fake_verify(root, lens, prompt, agent, model, timeout, *, effort=None):
        calls.append((model, effort))
        return lcheck.Result(lens.path, "pass", "ok", agent=agent, model=model, effort=effort, duration_s=1.0)

    monkeypatch.setattr(cli, "verify", fake_verify)
    monkeypatch.setenv("LENS_MODEL", "claude-opus-5-6")
    monkeypatch.setenv("LENS_EFFORT", "medium")
    assert cli.main(["-C", str(repo), "check", "--agent", "claude", "--offline", "--summary", os.devnull]) == 0
    assert calls == [("claude-opus-5-6", "medium")]
    # Same effort -> cache hit
    assert cli.main(["-C", str(repo), "check", "--agent", "claude", "--offline", "--summary", os.devnull]) == 0
    assert len(calls) == 1
    # Different effort -> cache miss
    assert cli.main(["-C", str(repo), "check", "--agent", "claude", "--offline",
                     "--effort", "high", "--summary", os.devnull]) == 0
    assert calls[-1] == ("claude-opus-5-6", "high")

    # Witness-judged pass record matches judge_effort and rejects mismatches
    rec = lcache.PassRecord(
        lens="pkg/api.lens.md", fingerprint="fp1", verdict="pass", agent="claude",
        model="claude-opus-5-6", effort="medium", origin="ci", checked_at=123,
        commit="deadbeef0000", verified_by="witness",
        judge_model="claude-opus-5-6", judge_effort="medium",
    )
    assert rec.matches("fp1", "claude", "claude-opus-5-6", effort="medium",
                       require_ci=True, judge_model="claude-opus-5-6", judge_effort="medium")
    assert not rec.matches("fp1", "claude", "claude-opus-5-6", effort="medium",
                           require_ci=True, judge_model="claude-opus-5-6", judge_effort="high")
    assert not rec.matches("fp1", "claude", "claude-opus-5-6", effort="medium",
                           require_ci=True, judge_model="claude-opus-5-6", judge_effort=None)


def test_dataclass_round_trips_and_immutability():
    cite = lcache.Citation("pkg/api.py", 1, 5)
    ev = lcache.EvidenceItem("claim", (cite,), "because")
    w = lcache.WitnessRecord(
        lens="pkg/api.lens.md", fingerprint="a" * 64, verdict="pass",
        agent="claude", model="claude-opus-5-6", summary="ok",
        evidence=(ev,), checked_at=100, commit="abcdef1234567890",
    )
    w_rt = lcache.WitnessRecord.from_json(w.to_json())
    assert w_rt == lcache.WitnessRecord(
        lens="pkg/api.lens.md", fingerprint="a" * 64, verdict="pass",
        agent="claude", model="claude-opus-5-6", summary="ok",
        evidence=(ev,), checked_at=100, commit="abcdef123456",
    )
    assert lcache.WitnessRecord.from_json({"lens": "x"}) is None

    p = lcache.PassRecord(
        lens="pkg/api.lens.md", fingerprint="a" * 64, verdict="pass",
        agent="claude", model="claude-opus-5-6", effort="medium",
        origin="ci", checked_at=100, commit="abcdef1234567890",
        verified_by="witness", judge_model="claude-opus-5-6", judge_effort="medium",
    )
    assert lcache.PassRecord.from_json(p.to_json()) == lcache.PassRecord(
        lens="pkg/api.lens.md", fingerprint="a" * 64, verdict="pass",
        agent="claude", model="claude-opus-5-6", effort="medium",
        origin="ci", checked_at=100, commit="abcdef123456",
        verified_by="witness", judge_model="claude-opus-5-6", judge_effort="medium",
    )
    assert lcache.PassRecord.from_json({"verdict": "pass"}) is None

    f = lcheck.Finding("warning", "lens-ambiguous", "c", "pkg/api.py", 3, "exp", "sug")
    assert lcheck.Finding.from_json(f.to_json()) == f
    assert lcheck.Finding.from_json({"line": True}) is None

    u = lbackends.Usage(turns=2, input_tokens=10, cost_usd=0.05)
    assert bool(u) is True and bool(lbackends.Usage()) is False
    assert u.to_json() == {"turns": 2, "input_tokens": 10, "cost_usd": 0.05}

    r = lcheck.Result("pkg/api.lens.md", "pass", "ok", findings=[f], evidence=[ev], usage=u)
    rj = r.to_json()
    assert rj["findings"] == [f.to_json()]
    assert rj["evidence"] == [ev.to_json()]
    assert rj["usage"] == u.to_json()
    assert "raw" not in rj

    for frozen in (cite, ev, w, p, f, u, lcache.Staleness(None, "no-commit"), lbackends.AGY_SETTINGS):
        with pytest.raises(AttributeError):
            setattr(frozen, next(iter(frozen.__dataclass_fields__)), "mutated")


# --------------------------------------------------------------------------- #
# Regression tests for edge cases and hardening
# --------------------------------------------------------------------------- #


def test_head_affected_reads_ref_and_check_validates_checkout(repo, capsys, monkeypatch):
    base_sha = git.run(repo, "rev-parse", "HEAD").strip()
    sh(repo, "git", "checkout", "-q", "-b", "topic")
    (repo / "other/new.lens.md").write_text("# New\n\n- o is positive.\n")
    (repo / "other/o.py").write_text("o = 5\n")
    sh(repo, "git", "add", "other/new.lens.md", "other/o.py")
    sh(repo, "git", "commit", "-qm", "add lens on topic")
    topic_sha = git.run(repo, "rev-parse", "HEAD").strip()

    # Switch back to main: `affected --head topic` still reads lenses from `topic`
    sh(repo, "git", "checkout", "-q", "main")
    assert cli.main(["-C", str(repo), "affected", "--base", base_sha, "--head", topic_sha, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert [a["lens"] for a in data["affected"]] == ["other/new.lens.md"]

    # `check --head topic` and `prompt --head topic` reject mismatched HEAD
    assert cli.main(["-C", str(repo), "check", "--base", base_sha, "--head", topic_sha,
                     "--agent", "cmd:true", "--offline", "--summary", os.devnull]) == 2
    assert "does not match checked-out HEAD" in capsys.readouterr().err
    assert cli.main(["-C", str(repo), "prompt", "--base", base_sha, "--head", topic_sha]) == 2
    assert "does not match checked-out HEAD" in capsys.readouterr().err

    # Check out topic: dirty targeted file is rejected, unrelated untracked file is allowed
    sh(repo, "git", "checkout", "-q", "topic")
    (repo / "other/o.py").write_text("o = 999\n")
    assert cli.main(["-C", str(repo), "check", "--base", base_sha, "--head", topic_sha,
                     "--agent", "cmd:true", "--offline", "--summary", os.devnull]) == 2
    assert "uncommitted changes to targeted files" in capsys.readouterr().err

    (repo / "other/o.py").write_text("o = 5\n")
    (repo / "unrelated.txt").write_text("ignore me\n")
    monkeypatch.setattr(
        cli, "verify",
        lambda root, lens, prompt, agent, model, timeout, *, effort=None:
            lcheck.Result(lens.path, "pass", "ok", agent=agent, model=model),
    )
    assert cli.main(["-C", str(repo), "check", "--base", base_sha, "--head", topic_sha,
                     "--agent", "claude", "--offline", "--summary", os.devnull]) == 0


def test_force_failure_invalidates_cached_pass_and_updates_status(remote_pair, capsys, monkeypatch):
    repo, _ = remote_pair
    (repo / "pkg/api.py").write_text("x = 2\n")
    sh(repo, "git", "commit", "-qam", "change api")
    sh(repo, "git", "push", "-q", "origin", "main")

    verdict = {"v": "pass"}
    calls = {"n": 0}

    def fake_verify(root, lens, prompt, agent, model, timeout, *, effort=None):
        calls["n"] += 1
        ev = [lcache.EvidenceItem("c", (lcache.Citation("pkg/api.py", 1, 1),), "ok")] if verdict["v"] == "pass" else []
        return lcheck.Result(lens.path, verdict["v"], verdict["v"], agent=agent, model=model, evidence=ev)

    monkeypatch.setattr(cli, "verify", fake_verify)

    # First check passes -> writes local ref + push to origin
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                     "--offline", "--summary", os.devnull]) == 0
    assert lcache.read_file(repo, "refs/lensmd/local/main", "pkg/.lenses/api.pass.json") is not None
    assert cli.main(["-C", str(repo), "cache", "push", "--branch", "main"]) == 0
    lcache.fetch(repo)
    assert lcache.read_file(repo, "refs/lensmd/origin/main", "pkg/.lenses/api.pass.json") is not None

    # Re-run with --force and fail -> removes local pass/witness and records failing local cache entry
    verdict["v"] = "fail"
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                     "--offline", "--force", "--summary", os.devnull]) == 1
    assert lcache.read_file(repo, "refs/lensmd/local/main", "pkg/.lenses/api.pass.json") is None
    assert lcache.read_file(repo, "refs/lensmd/local/main", "pkg/.lenses/api.witness.json") is None

    # Status must report failed (not fresh from origin/main!)
    capsys.readouterr()
    assert cli.main(["-C", str(repo), "status"]) == 0
    assert "failed (fail with claude" in capsys.readouterr().out

    # Next non-force check must NOT resurrect the stale origin/main pass
    calls["n"] = 0
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                     "--offline", "--summary", os.devnull]) == 1
    assert calls["n"] == 1


def test_deleted_lenses_catches_extension_rename(repo, capsys):
    sh(repo, "git", "mv", "pkg/api.lens.md", "pkg/api.txt")
    sh(repo, "git", "commit", "-qm", "rename away from .lens.md")
    changes = git.changes(repo, "HEAD~1", "HEAD")
    assert lcheck.deleted_lenses(changes) == ["pkg/api.lens.md"]
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--head", "HEAD",
                     "--agent", "cmd:false", "--offline", "--summary", os.devnull]) == 0
    assert "pkg/api.lens.md: lens DELETED" in capsys.readouterr().out


def test_run_claude_fails_closed_on_nonzero_and_is_error(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda n: "/usr/bin/claude" if n == "claude" else None)

    # is_error: true -> AgentError -> verdict error
    err_env = json.dumps({"is_error": True, "result": "credit balance too low"})
    monkeypatch.setattr(
        subprocess, "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=err_env, stderr=""),
    )
    r1 = lcheck.verify(tmp_path, LENS, "prompt", "claude", None, 60)
    assert r1.verdict == "error" and "credit balance too low" in r1.summary

    # Non-zero exit status even with JSON stdout -> AgentError -> verdict error
    ok_looking = json.dumps({"structured_output": {"verdict": "pass", "summary": "ok", "findings": [], "cache": ""}})
    monkeypatch.setattr(
        subprocess, "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout=ok_looking, stderr="boom"),
    )
    r2 = lcheck.verify(tmp_path, LENS, "prompt", "claude", None, 60)
    assert r2.verdict == "error" and "exited with status 1" in r2.summary


def test_codex_normalizes_ignored_effort_in_pass_cache(repo, monkeypatch):
    (repo / "pkg/api.py").write_text("x = 99\n")
    calls: list[tuple[str, str | None]] = []

    def fake_codex(root, prompt, model, timeout):
        calls.append((model or "", None))
        return {"verdict": "pass", "summary": "ok", "findings": [], "cache": ""}, ""

    monkeypatch.setattr(shutil, "which", lambda n: "/usr/bin/codex" if n == "codex" else None)
    monkeypatch.setattr(lbackends, "run_codex", fake_codex)

    assert cli.main(["-C", str(repo), "check", "--agent", "codex", "--effort", "high",
                     "--offline", "--summary", os.devnull]) == 0
    assert len(calls) == 1
    # Changing --effort on codex must still hit pass cache because codex normalizes effort to None
    assert cli.main(["-C", str(repo), "check", "--agent", "codex", "--effort", "low",
                     "--offline", "--summary", os.devnull]) == 0
    assert len(calls) == 1


def test_symlink_escapes_gitignored_gitdir_and_cmd_check_rejects(repo, capsys):
    (repo / ".gitignore").write_text("pkg/secret.py\n")
    (repo / "pkg/secret.py").write_text("SECRET = 1\n")
    (repo / "pkg/link_secret.py").symlink_to(repo / "pkg/secret.py")

    lens = parse_lens("pkg/api.lens.md", (repo / "pkg/api.lens.md").read_text())
    assert symlink_escapes(repo, lens, git.list_files(repo)) == ["pkg/link_secret.py"]
    assert cli.main(["-C", str(repo), "lint"]) == 1
    assert cli.main(["-C", str(repo), "check", "--agent", "cmd:true", "--offline", "--summary", os.devnull]) == 2
    assert "symlink that resolves outside" in capsys.readouterr().err

    # Root recursive lens rejects symlink to .git/config
    (repo / "pkg/link_secret.py").unlink()
    (repo / "root.lens.md").write_text("---\nscope: ['**']\n---\n# Root\n- claim\n")
    (repo / "link_gitcfg.py").symlink_to(repo / ".git/config")
    root_lens = parse_lens("root.lens.md", (repo / "root.lens.md").read_text())
    assert symlink_escapes(repo, root_lens, git.list_files(repo)) == ["link_gitcfg.py"]


def test_cache_merge_preserves_newer_base_and_update_remote_fails_fast(remote_pair, monkeypatch):
    repo, _ = remote_pair
    c0 = git.run(repo, "rev-parse", "HEAD").strip()
    (repo / "pkg/api.py").write_text("x = 50\n")
    sh(repo, "git", "commit", "-qam", "c1")
    sh(repo, "git", "push", "-q", "origin", "main")
    c1 = git.run(repo, "rev-parse", "HEAD").strip()

    # Base has newer c1 cache, PR has stale c0 cache for A and new cache for B
    lcache.push_files(repo, "origin", "main", {A: banner(c1, "main-newer")})
    lcache.push_files(repo, "origin", "feature", {A: banner(c0, "pr-older"), B: banner(c0, "pr-new-b")})
    assert lcache.merge(repo, "origin", "feature", "main") == "updated"
    rf = remote_files(repo, "main")
    assert "main-newer" in rf[A]
    assert "pr-new-b" in rf[B]

    # update_remote fails fast on CacheError (e.g. timeout), but retries on _RefMovedError
    attempts = {"n": 0}

    def fail_timeout(root, remote, branch, sha, timeout=60):
        attempts["n"] += 1
        raise lcache.CacheError("timed out")

    monkeypatch.setattr(lcache, "_fetch_one", fail_timeout)
    with pytest.raises(lcache.CacheError, match="timed out"):
        lcache.update_remote(repo, "origin", "main", lambda cur: cur, "m", retries=5)
    assert attempts["n"] == 1

    attempts["n"] = 0
    monkeypatch.setattr(lcache.time, "sleep", lambda _: None)

    def fail_moved(root, remote, branch, sha, timeout=60):
        attempts["n"] += 1
        raise lcache._RefMovedError("moved")

    monkeypatch.setattr(lcache, "_fetch_one", fail_moved)
    with pytest.raises(lcache.CacheError, match="after 3 attempts"):
        lcache.update_remote(repo, "origin", "main", lambda cur: cur, "m", retries=3)
    assert attempts["n"] == 3


def test_cli_and_parser_edge_cases(repo, capsys):
    # Trailing comma in inline frontmatter list
    meta, _ = parse_frontmatter('---\nscope: ["*.py",]\n---\n- claim\n')
    assert meta["scope"] == ["*.py"]

    # cmd_new respects -C DIR and validates lens name
    assert cli.main(["-C", str(repo), "new", "pkg/extra"]) == 0
    assert (repo / "pkg/extra.lens.md").is_file()
    with pytest.raises(SystemExit):
        cli.main(["-C", str(repo), "new", "pkg/Bad Name"])

    # cmd_which respects -C DIR and does not dereference symlinks
    (repo / "pkg/link_out.py").symlink_to(repo / "other/o.py")
    capsys.readouterr()
    assert cli.main(["-C", str(repo), "which", "pkg/link_out.py"]) == 0
    out = capsys.readouterr().out
    assert "pkg/link_out.py: pkg/api.lens.md" in out

    # Clean up untracked files from earlier sub-checks before testing merge-base diff
    (repo / "pkg/extra.lens.md").unlink()
    (repo / "pkg/link_out.py").unlink()

    # Working-tree diff with --base main on a branch behind main uses merge-base
    sh(repo, "git", "checkout", "-q", "-b", "behind")
    sh(repo, "git", "checkout", "-q", "main")
    (repo / "other/o.py").write_text("o = 42\n")
    sh(repo, "git", "commit", "-qam", "advance main")
    sh(repo, "git", "checkout", "-q", "behind")
    (repo / "pkg/api.py").write_text("x = 7\n")
    chs = git.changes(repo, "main", None)
    assert [c.path for c in chs] == ["pkg/api.py"]

    # copilot_files detects filename collisions (a/b.lens.md vs a--b.lens.md)
    (repo / "pkg--api.lens.md").write_text("# Collide\n\n- claim\n")
    assert cli.main(["-C", str(repo), "copilot", "--check"]) == 1
    assert "collision" in capsys.readouterr().err


def test_meta_path():
    assert meta_path("pkg/api.lens.md", ".cache.md") == "pkg/.lenses/api.cache.md"
    assert meta_path("root.lens.md", ".pass.json") == ".lenses/root.pass.json"
    assert meta_path("pkg/api.md", ".cache.md") is None
    assert meta_path("pkg/Bad Name.lens.md", ".cache.md") is None


def test_transient_error_does_not_tombstone_remote_pass(remote_pair, monkeypatch):
    repo, _ = remote_pair
    (repo / "pkg/api.py").write_text("x = 2\n")
    sh(repo, "git", "commit", "-qam", "change api")
    sh(repo, "git", "push", "-q", "origin", "main")

    verdict = {"v": "pass"}
    calls = {"n": 0}

    def fake_verify(root, lens, prompt, agent, model, timeout, *, effort=None):
        calls["n"] += 1
        return lcheck.Result(lens.path, verdict["v"], verdict["v"], agent=agent, model=model)

    monkeypatch.setattr(cli, "verify", fake_verify)

    # Pass and push to origin
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                     "--offline", "--summary", os.devnull]) == 0
    assert cli.main(["-C", str(repo), "cache", "push", "--branch", "main"]) == 0
    lcache.fetch(repo)

    # Transient error during --force removes local pass ref, but does not tombstone valid remote pass
    verdict["v"] = "error"
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                     "--offline", "--force", "--summary", os.devnull]) == 1
    assert lcache.read_file(repo, "refs/lensmd/local/main", "pkg/.lenses/api.pass.json") is None

    calls["n"] = 0
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                     "--offline", "--summary", os.devnull]) == 0
    assert calls["n"] == 0


def test_staleness_diverged_reports_cache_side_changes(repo):
    c0 = git.run(repo, "rev-parse", "HEAD").strip()
    sh(repo, "git", "switch", "-q", "-c", "side", c0)
    (repo / "pkg/api.py").write_text("x = 999\n")
    sh(repo, "git", "commit", "-qam", "side modifies pkg/api.py")
    side = git.run(repo, "rev-parse", "HEAD").strip()
    sh(repo, "git", "switch", "-q", "main")
    lens = parse_lens("pkg/api.lens.md", (repo / "pkg/api.lens.md").read_text())

    for head in (None, "HEAD"):
        st = lcache.staleness(repo, banner(side, "x"), lens, head=head)
        assert st.status == "diverged"
        assert st.changed == ("pkg/api.py",)


def test_run_codex_args_extraction_and_missing_output(tmp_path, monkeypatch):
    seen = {}

    def fake_run(cmd, cwd, input, capture_output, text, timeout):
        seen["cmd"] = cmd
        seen["input"] = input
        out_path = Path(cmd[cmd.index("-o") + 1])
        schema_path = Path(cmd[cmd.index("--output-schema") + 1])
        seen["schema"] = json.loads(schema_path.read_text())
        out_path.write_text('{"verdict":"pass","summary":"ok","findings":[],"cache":"m","evidence":[]}')
        return subprocess.CompletedProcess(cmd, 0, stdout="codex stdout", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    obj, raw = lbackends.run_codex(tmp_path, "CODEX-PROMPT", "gpt-5-codex", 90)
    assert obj == {"verdict": "pass", "summary": "ok", "findings": [], "cache": "m", "evidence": []}
    assert seen["cmd"][:5] == ["codex", "exec", "--sandbox", "read-only", "--skip-git-repo-check"]
    assert seen["cmd"][-3:] == ["-m", "gpt-5-codex", "-"]
    assert seen["schema"] == lbackends.VERDICT_SCHEMA
    assert "codex stdout" in raw

    # Missing -o output file fails closed to None
    monkeypatch.setattr(
        subprocess, "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 1, stdout="", stderr="codex failed"),
    )
    obj2, raw2 = lbackends.run_codex(tmp_path, "CODEX-PROMPT", None, 90)
    assert obj2 is None and "codex failed" in raw2


def test_run_claude_fallbacks_and_verify_timeouts(tmp_path, monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda n: f"/usr/bin/{n}" if n == "claude" else None)

    # Non-JSON stdout with exit code 0 falls back to extract_json
    monkeypatch.setattr(
        subprocess, "run",
        lambda cmd, **kw: subprocess.CompletedProcess(
            cmd, 0, stdout='noise\n```json\n{"verdict":"pass","summary":"ok","findings":[],"cache":""}\n```', stderr=""
        ),
    )
    obj, _ = lbackends.run_claude(tmp_path, "P", None, 30)
    assert obj is not None and obj["verdict"] == "pass"

    # Non-JSON stdout with non-zero exit raises AgentError
    monkeypatch.setattr(
        subprocess, "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 2, stdout="fatal crash", stderr="err"),
    )
    with pytest.raises(lbackends.AgentError, match="exited with status 2"):
        lbackends.run_claude(tmp_path, "P", None, 30)

    # JSON envelope with `result` string (no structured_output) extracts verdict
    env_res = json.dumps({"result": '{"verdict":"fail","summary":"bad","findings":[],"cache":""}'})
    monkeypatch.setattr(
        subprocess, "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=env_res, stderr=""),
    )
    obj2, _ = lbackends.run_claude(tmp_path, "P", None, 30)
    assert obj2 is not None and obj2["verdict"] == "fail"

    # TimeoutExpired and OSError fail closed: error in verify(), escalate in verify_witness()
    def raise_timeout(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, 12)

    monkeypatch.setattr(subprocess, "run", raise_timeout)
    r_to = lcheck.verify(tmp_path, LENS, "P", "claude", None, 12)
    assert r_to.verdict == "error" and "timed out after 12s" in r_to.summary
    w_to = lcheck.verify_witness(tmp_path, LENS, "P", "claude", None, 12)
    assert w_to.verdict == "escalate" and "timed out after 12s" in w_to.summary

    def raise_oserror(cmd, **kw):
        raise OSError("exec failed")

    monkeypatch.setattr(subprocess, "run", raise_oserror)
    assert lcheck.verify(tmp_path, LENS, "P", "claude", None, 12).verdict == "error"
    assert lcheck.verify_witness(tmp_path, LENS, "P", "claude", None, 12).verdict == "escalate"


def test_witnesses_from_report_validation(tmp_path):
    fp = "b" * 64
    ev = [{"claim": "c", "citations": [{"file": "pkg/api.py", "start_line": 1, "end_line": 1}], "reasoning": "ok"}]
    report = tmp_path / "r.json"
    report.write_text(json.dumps([
        {"lens": "pkg/api.lens.md", "verdict": "pass", "fingerprint": fp, "agent": "claude",
         "model": "opus", "summary": "ok", "commit": "abcdef123456", "evidence": ev, "cached": False},
        {"lens": "pkg/api.lens.md", "verdict": "pass", "fingerprint": fp, "agent": "claude",
         "evidence": ev, "cached": True},
        {"lens": "pkg/api.lens.md", "verdict": "fail", "fingerprint": fp, "agent": "claude", "evidence": ev},
        {"lens": "pkg/api.lens.md", "verdict": "pass", "fingerprint": "bad", "agent": "claude", "evidence": ev},
        {"lens": "pkg/api.lens.md", "verdict": "pass", "fingerprint": fp, "agent": "claude", "evidence": []},
        {"lens": "../evil.lens.md", "verdict": "pass", "fingerprint": fp, "agent": "claude", "evidence": ev},
    ]))
    witnesses = cli._witnesses_from_report(str(report))
    assert list(witnesses) == ["pkg/.lenses/api.witness.json"]
    parsed = json.loads(witnesses["pkg/.lenses/api.witness.json"])
    assert parsed["fingerprint"] == fp and parsed["agent"] == "claude" and len(parsed["evidence"]) == 1


def test_frontmatter_errors_and_truncation_limits(repo, monkeypatch):
    with pytest.raises(LensError, match="never closed"):
        parse_frontmatter("---\ntitle: Oops\n")
    with pytest.raises(LensError, match="without a key"):
        parse_frontmatter("---\n- orphan\n---\nbody\n")
    with pytest.raises(LensError, match="expected 'key: value'"):
        parse_frontmatter("---\nnot valid\n---\nbody\n")

    # Prompt truncation on large diff and large scope list
    (repo / "pkg/api.py").write_text("x = '" + ("a" * 500) + "'\n")
    [a] = affected(repo)
    monkeypatch.setattr(lcheck, "MAX_DIFF_CHARS", 100)
    monkeypatch.setattr(lcheck, "MAX_SCOPE_LIST", 1)
    p = build_prompt(repo, a, a.lens, ["pkg/api.py", "pkg/handlers/h.py"], "HEAD", None)
    assert "diff truncated" in p and "... and 1 more" in p

    # hydrate_witness enforces MAX_WITNESS_EXCERPTS, MAX_WITNESS_CHARS, and missing files
    lens = a.lens
    files = git.list_files(repo)
    (repo / "pkg/api.py").write_text("\n".join(f"line_{i} = {i}" for i in range(1, 20)) + "\n")
    many_cites = tuple(lcache.Citation("pkg/api.py", i, i) for i in range(1, 6))
    w = lcache.WitnessRecord(
        lens=lens.path, fingerprint="0" * 64, verdict="pass", agent="claude",
        evidence=(lcache.EvidenceItem("c", many_cites, "r"),),
    )
    monkeypatch.setattr(lcheck, "MAX_WITNESS_EXCERPTS", 2)
    assert lcheck.hydrate_witness(repo, lens, files, w) is None

    monkeypatch.setattr(lcheck, "MAX_WITNESS_EXCERPTS", 100)
    monkeypatch.setattr(lcheck, "MAX_WITNESS_CHARS", 20)
    assert lcheck.hydrate_witness(repo, lens, files, w) is None

    monkeypatch.setattr(lcheck, "MAX_WITNESS_CHARS", 200_000)
    assert lcheck.hydrate_witness(
        repo, lens, ["pkg/missing.py"],
        lcache.WitnessRecord(
            lens=lens.path, fingerprint="0" * 64, verdict="pass", agent="claude",
            evidence=(lcache.EvidenceItem("c", (lcache.Citation("pkg/missing.py", 1, 1),), "r"),),
        ),
    ) is None


def test_cache_setup_drop_cli_and_status_filters(remote_pair, capsys):
    repo, _ = remote_pair
    assert not lcache.is_setup(repo)
    assert lcache.setup(repo) is True
    assert lcache.is_setup(repo)
    assert lcache.setup(repo) is False

    # cmd_cache drop refuses protected branch and keeps live branch
    assert cli.main(["-C", str(repo), "cache", "drop", "main"]) == 1
    assert "protected branch" in capsys.readouterr().err
    assert cli.main(["-C", str(repo), "cache", "drop", "feature"]) == 0
    assert "kept:" in capsys.readouterr().out

    # cmd_status --agent / --model / --effort filters
    lens = parse_lens("pkg/api.lens.md", (repo / "pkg/api.lens.md").read_text())
    fp = cli.fingerprint(repo, lens, git.list_files(repo))
    rec = lcache.PassRecord(
        lens=lens.path, fingerprint=fp, verdict="pass",
        agent="claude", model="opus", effort="medium", origin="ci", checked_at=100,
    )
    (git.git_dir(repo) / "lensmd-pass-cache.json").write_text(json.dumps({lens.path: rec.to_json()}))

    capsys.readouterr()
    assert cli.main(["-C", str(repo), "status", "--agent", "claude", "--model", "opus", "--effort", "medium"]) == 0
    out_hit = capsys.readouterr().out
    assert "fresh (passed with claude/opus (medium)" in out_hit and ", ci)" in out_hit

    assert cli.main(["-C", str(repo), "status", "--agent", "codex"]) == 0
    assert "stale" in capsys.readouterr().out


def test_build_pages_renders_manifesto(tmp_path):
    import importlib.util

    repo_root = Path(__file__).resolve().parent.parent
    script = repo_root / "scripts" / "build_pages.py"
    spec = importlib.util.spec_from_file_location("build_pages", script)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)

    stripped = mod.strip_html_comments_outside_fences(
        "Hello <!-- hidden --> world\n```html\n<!-- kept -->\n```\n"
    )
    assert "hidden" not in stripped and "<!-- kept -->" in stripped

    rewritten = mod.rewrite_relative_links(
        '<a href="../README.md#top">r</a><a href="https://example.com">x</a>', "docs"
    )
    assert "https://github.com/BlackHC/lensmd/blob/main/README.md#top" in rewritten
    assert 'href="https://example.com"' in rewritten

    anchored = mod.add_heading_anchors("<h2>Intro</h2><h3>Details</h3><h2>Intro</h2>")
    assert 'id="intro"' in anchored and 'id="intro-1"' in anchored and 'class="heading-anchor"' in anchored


def test_frontmatter_inline_list_quoting_and_dot_segments():
    meta, _ = parse_frontmatter('---\nscope: ["a,b.py", \'c,d.py\', "e.py",]\n---\n- claim\n')
    assert meta["scope"] == ["a,b.py", "c,d.py", "e.py"]

    # Apostrophe inside an unquoted item does not swallow commas
    meta2, _ = parse_frontmatter("---\nscope: [foo's.py, bar.py]\n---\n- claim\n")
    assert meta2["scope"] == ["foo's.py", "bar.py"]

    # Unclosed and mismatched quotes raise LensError
    with pytest.raises(LensError, match="unclosed quote"):
        parse_frontmatter('---\nscope: ["a.py]\n---\n- claim\n')
    with pytest.raises(LensError, match="after closing quote"):
        parse_frontmatter('---\nscope: ["a,b.py, "c.py"]\n---\n- claim\n')

    # '.' path segments are rejected end-to-end in parse_lens
    for bad in (".", "./*.py", "sub/./*.py", "sub/."):
        assert validate_pattern(bad) is not None
        with pytest.raises(LensError):
            parse_lens("pkg/a.lens.md", f'---\nscope: ["{bad}"]\n---\n- claim\n')


def test_sha256_repo_cache_and_lc_all_env(tmp_path, monkeypatch):
    monkeypatch.setenv("LC_ALL", "fr_FR.UTF-8")
    assert lcache._noninteractive_env()["LC_ALL"] == "C"

    sha256_repo = tmp_path / "sha256_repo"
    sha256_repo.mkdir()
    sh(sha256_repo, "git", "init", "-q", "--object-format=sha256", "-b", "main")
    sh(sha256_repo, "git", "config", "user.email", "t@example.com")
    sh(sha256_repo, "git", "config", "user.name", "t")
    (sha256_repo / "pkg").mkdir()
    (sha256_repo / "pkg/a.lens.md").write_text("---\nscope: ['*.py']\n---\n# A\n- claim\n")
    (sha256_repo / "pkg/a.py").write_text("x = 1\n")
    sh(sha256_repo, "git", "add", "-A")
    sh(sha256_repo, "git", "commit", "-qm", "init")
    head = git.run(sha256_repo, "rev-parse", "HEAD").strip()
    assert len(head) == 64 and lcache.COMMIT_RE.match(head)

    banner = f"<!-- lensmd cache for pkg/a.lens.md @ {head}: hints -->\nbody\n"
    sha = lcache.make_snapshot(sha256_repo, {"pkg/.lenses/a.cache.md": banner}, "sha256 snapshot")
    assert len(sha) == 64
    assert lcache.snapshot_files(sha256_repo, sha) == {"pkg/.lenses/a.cache.md": banner}
    assert lcache.banner_commit(banner) == head
    lens = parse_lens("pkg/a.lens.md", (sha256_repo / "pkg/a.lens.md").read_text())
    st = lcache.staleness(sha256_repo, banner, lens)
    assert st.status == "current" and st.commit == head


def test_fetch_snapshot_retries_and_exhaustion(remote_pair, monkeypatch):
    repo, _ = remote_pair
    lcache.push_files(repo, "origin", "feature", {A: "feat-val"})
    real_fetch_one = lcache._fetch_one
    calls = {"n": 0}

    def flaky_fetch_one(root, remote, branch, sha_arg, timeout=60):
        calls["n"] += 1
        if calls["n"] == 1:
            raise lcache._RefMovedError("moved mid-fetch")
        return real_fetch_one(root, remote, branch, sha_arg, timeout=timeout)

    monkeypatch.setattr(lcache, "_fetch_one", flaky_fetch_one)
    monkeypatch.setattr(lcache.time, "sleep", lambda _: None)
    assert lcache.merge(repo, "origin", "feature", "main") == "updated"
    assert calls["n"] >= 2

    # gc(dry_run=True) also retries on _RefMovedError
    calls["n"] = 0
    actions = lcache.gc(repo, "origin", "main", set(), dry_run=True)
    assert any(A in a for a in actions) and calls["n"] >= 2

    # Exhausting retries raises CacheError without sleeping after the final attempt
    sleeps = []
    monkeypatch.setattr(lcache, "_fetch_one",
                        lambda *a, **kw: (_ for _ in ()).throw(lcache._RefMovedError("always moving")))
    monkeypatch.setattr(lcache.time, "sleep", sleeps.append)
    with pytest.raises(lcache.CacheError, match="after 3 attempts"):
        lcache._fetch_snapshot(repo, "origin", "main", retries=3)
    assert len(sleeps) == 2


def test_backends_fail_closed_and_gh_annotation_escaping(tmp_path, capsys, monkeypatch):
    assert cli.gh_escape_prop("a,b:c%d\r\ne") == "a%2Cb%3Ac%25d%0D%0Ae"

    # _print_result escapes file/title properties in GITHUB_ACTIONS output
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    r = lcheck.Result(
        "pkg/a.lens.md", "fail", "bad",
        findings=[lcheck.Finding("error", "drift", "claim", "pkg/a,b:c.py", 3, "expl", "sugg")],
    )
    cli._print_result(r, 1.0, False)
    out = capsys.readouterr().out
    assert "::error file=pkg/a%2Cb%3Ac.py,line=3,title=lens drift::" in out

    # run_codex fails closed on non-zero exit even when -o file has valid pass JSON
    def codex_nonzero(cmd, cwd, input, capture_output, text, timeout):
        Path(cmd[cmd.index("-o") + 1]).write_text(
            '{"verdict":"pass","summary":"stale","findings":[],"cache":"","evidence":[]}'
        )
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="boom")

    with monkeypatch.context() as m:
        m.setattr(subprocess, "run", codex_nonzero)
        obj, raw = lbackends.run_codex(tmp_path, "P", None, 60)
        assert obj is None and "boom" in raw

    # run_agy fails closed on non-zero exit (with or without result payload) and on missing status
    agy_pass_line = json.dumps({"event": "result", "result": {
        "status": "SUCCESS",
        "structured_output": {"verdict": "pass", "summary": "ok", "findings": [], "cache": ""},
    }}) + "\n"
    agy_no_status = json.dumps({"event": "result", "result": {
        "structured_output": {"verdict": "pass", "summary": "ok", "findings": [], "cache": ""},
    }}) + "\n"
    with monkeypatch.context() as m:
        m.setattr(subprocess, "run",
                  lambda cmd, **kw: subprocess.CompletedProcess(cmd, 2, stdout=agy_pass_line, stderr="err"))
        with pytest.raises(lbackends.AgentError, match="exited with status 2"):
            lbackends.run_agy(tmp_path, "P", None, 60)
        m.setattr(subprocess, "run",
                  lambda cmd, **kw: subprocess.CompletedProcess(cmd, 3, stdout="plain err", stderr=""))
        with pytest.raises(lbackends.AgentError, match="exited with status 3"):
            lbackends.run_agy(tmp_path, "P", None, 60)
        m.setattr(subprocess, "run",
                  lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=agy_no_status, stderr=""))
        with pytest.raises(lbackends.AgentError, match="status=None"):
            lbackends.run_agy(tmp_path, "P", None, 60)

    # run_command fails closed on non-zero exit and forwards LENS_MODEL
    seen_cmd_env = {}

    def fake_cmd_run(cmd, cwd, input, capture_output, text, env, timeout):
        seen_cmd_env["env"] = env
        return subprocess.CompletedProcess(
            cmd, 1, stdout='{"verdict":"pass","summary":"ok","findings":[],"cache":""}', stderr="fail"
        )

    with monkeypatch.context() as m:
        m.setattr(subprocess, "run", fake_cmd_run)
        obj, raw = lbackends.run_command("my-agent")(tmp_path, "P", "my-model", 60)
        assert obj is None and "fail" in raw
        assert seen_cmd_env["env"]["LENS_MODEL"] == "my-model"


def test_witness_search_sanitization_and_schema():
    # Search-only evidence item is valid; legacy citation-only item stays valid
    ev_search = lcache.sanitize_evidence([{
        "claim": "no global random",
        "citations": [],
        "searches": [{"pattern": r"(?<!self\.)\brandom\b", "regex": True, "case_sensitive": True,
                      "glob": "*.py", "target": "scope", "context": 2}],
        "reasoning": "regex across all python files finds zero global random calls",
    }])
    assert ev_search is not None and len(ev_search) == 1
    assert ev_search[0].citations == () and len(ev_search[0].searches) == 1
    assert ev_search[0].searches[0].glob == "*.py"
    assert "searches" in ev_search[0].to_json()

    # Empty citations AND empty searches -> rejected
    assert lcache.sanitize_evidence([{
        "claim": "c", "citations": [], "searches": [], "reasoning": "r",
    }]) is None
    # Invalid glob escaping folder, invalid target, negative/excess context, or overlong pattern -> rejected
    for bad_search in (
        {"pattern": "x", "glob": "../other.py"},
        {"pattern": "x", "glob": "./*.py"},
        {"pattern": "x", "target": "shell"},
        {"pattern": "x", "context": -1},
        {"pattern": "x", "context": 99},
        {"pattern": ""},
        {"pattern": "a" * (lcache.MAX_SEARCH_PATTERN_CHARS + 1)},
    ):
        assert lcache.sanitize_evidence([{
            "claim": "c", "citations": [], "searches": [bad_search], "reasoning": "r",
        }]) is None


def test_hydrate_witness_scope_searches_context_binary_truncation_and_escapes(repo, monkeypatch):
    (repo / "pkg/api.py").write_text("import math\n\ndef compute(self):\n    return self.random() + 1\n")
    (repo / "pkg/helper.py").write_text("def tick():\n    # wall clock note\n    return 42\n")
    (repo / "pkg/blob.bin").write_bytes(b"\x80\xff\x00\x01")
    (repo / "outside.py").write_text("import random\nrandom.random()\n")
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-qm", "add multi-file scope")

    files = git.list_files(repo)
    lens = parse_lens("pkg/api.lens.md", (repo / "pkg/api.lens.md").read_text())
    fp = fingerprint(repo, lens, files)

    def make_w(*searches):
        return lcache.WitnessRecord(
            lens=lens.path, fingerprint=fp, verdict="pass", agent="claude",
            summary="verified",
            evidence=(lcache.EvidenceItem("claim", (), "reasoning", searches=tuple(searches)),),
        )

    # 1. Lookaround regex proves 0 matches across full scope while disclosing binary file
    scoped_files = lens.scope_files(files)
    py_count = sum(1 for f in scoped_files if "/" not in (lens.relative(f) or "") and f.endswith(".py"))
    w_zero = make_w(lcache.SearchQuery(pattern=r"(?<!self\.)\brandom\b", regex=True, context=1))
    h_zero = lcheck.hydrate_witness(repo, lens, files, w_zero)
    assert h_zero is not None
    assert f"files={len(scoped_files)}/{len(scoped_files)}" in h_zero.searches
    assert "skipped_binary=1 (`pkg/blob.bin`)" in h_zero.searches
    assert "matches=0" in h_zero.searches
    assert "(no matches)" in h_zero.searches
    assert "outside.py" not in h_zero.searches

    # 2. Literal case-insensitive search with glob narrowing and context windows
    w_lit = make_w(lcache.SearchQuery(
        pattern="WALL CLOCK", regex=False, case_sensitive=False, glob="*.py", context=1,
    ))
    h_lit = lcheck.hydrate_witness(repo, lens, files, w_lit)
    assert h_lit is not None
    assert "glob=`*.py`" in h_lit.searches
    assert f"files={py_count}/{len(scoped_files)}" in h_lit.searches
    assert "matches=1" in h_lit.searches
    assert "L1: def tick():" in h_lit.searches
    assert "L2>     # wall clock note" in h_lit.searches
    assert "L3:     return 42" in h_lit.searches

    # 3. Match truncation is disclosed explicitly
    (repo / "pkg/many.py").write_text("hit = 1\n" * 10)
    files_many = git.list_files(repo)
    with monkeypatch.context() as m:
        m.setattr(lcheck, "MAX_SEARCH_MATCHES", 3)
        h_trunc = lcheck.hydrate_witness(
            repo, lens, files_many,
            make_w(lcache.SearchQuery(pattern="hit", regex=False, glob="many.py")),
        )
        assert h_trunc is not None
        assert "matches=10 (TRUNCATED: showing 3 of 10)" in h_trunc.searches
    (repo / "pkg/many.py").unlink()

    # 4. Invalid regex fails closed (returns None -> escalate)
    assert lcheck.hydrate_witness(repo, lens, files, make_w(lcache.SearchQuery(pattern="[unclosed"))) is None

    # 5. Symlink escape in scope fails closed during scope search
    (repo / "pkg/leak.py").symlink_to(repo / "outside.py")
    files_leak = git.list_files(repo)
    assert lcheck.hydrate_witness(repo, lens, files_leak, w_zero) is None
    (repo / "pkg/leak.py").unlink()


def test_witness_diff_added_search_and_truncated_diff_stat(remote_pair, monkeypatch):
    repo, _ = remote_pair
    sh(repo, "git", "checkout", "-qB", "feature", "main")
    (repo / "pkg/api.py").write_text("x = 1\n" + "# filler line\n" * 40 + "y = 2\n")
    (repo / "pkg/extra.py").write_text("z = 3\n# added marker\n")
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-qm", "large change across two files")
    sh(repo, "git", "push", "-qf", "origin", "feature")
    head_sha = git.run(repo, "rev-parse", "HEAD").strip()

    files = git.list_files(repo)
    lens = parse_lens("pkg/api.lens.md", (repo / "pkg/api.lens.md").read_text())
    changes = git.changes(repo, "main", head_sha)
    [aff] = lcheck.affected_lenses([lens], changes)

    # Truncated diff includes a full `--stat` overview of all changed files
    with monkeypatch.context() as m:
        m.setattr(lcheck, "MAX_DIFF_CHARS", 120)
        _, _, truncated_diff, diff_desc = lcheck._diff_context(repo, aff, lens, "main", head_sha)
        assert "truncated" in diff_desc
        assert "[diff stat — all changed files]" in truncated_diff
        assert "pkg/api.py" in truncated_diff and "pkg/extra.py" in truncated_diff

    # diff_added search scans the UNTRUNCATED diff across all changed in-scope files
    full_diff = lcheck.raw_diff(repo, aff, lens, "main", head_sha)
    fp = fingerprint(repo, lens, files)
    w = lcache.WitnessRecord(
        lens=lens.path, fingerprint=fp, verdict="pass", agent="claude",
        summary="checked diff",
        evidence=(lcache.EvidenceItem(
            "no added forbidden calls", (), "verified via diff_added search",
            searches=(
                lcache.SearchQuery(pattern="added marker", regex=False, target="diff_added"),
                lcache.SearchQuery(pattern="eval\\(", regex=True, target="diff_added"),
            ),
        ),),
    )
    # Without diff (full audit), diff_added search fails closed
    assert lcheck.hydrate_witness(repo, lens, files, w, diff=None) is None

    h = lcheck.hydrate_witness(repo, lens, files, w, diff=full_diff)
    assert h is not None
    assert "target=diff_added" in h.searches
    assert "L2> # added marker" in h.searches
    assert "matches=0" in h.searches

    # End-to-end cmd_check --verify-witness injects <searches source="repo-verified"> into judge prompt
    lcache.push_files(repo, "origin", "feature", {lens.witness_path: json.dumps(w.to_json()) + "\n"})
    seen_judge_prompts: list[str] = []

    def fake_verify_witness(root, lens_arg, prompt, agent, model, timeout, *, effort=None):
        seen_judge_prompts.append(prompt)
        return lcheck.Result(lens_arg.path, "pass", "verified via searches",
                             agent=agent, model=model, judge_effort=effort, verified_by="witness")

    monkeypatch.setattr(cli, "verify_witness", fake_verify_witness)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_HEAD_REF", "feature")
    monkeypatch.setenv("GITHUB_BASE_REF", "main")
    rc = cli.main([
        "-C", str(repo), "check", "--agent", "claude", "--verify-witness",
        "--base", "main", "--head", head_sha, "--summary", os.devnull,
    ])
    assert rc == 0
    assert len(seen_judge_prompts) == 1
    assert '<searches source="repo-verified">' in seen_judge_prompts[0]
    assert "L2> # added marker" in seen_judge_prompts[0]


def test_witness_search_hardening_overflow_redos_and_diff_hunks(repo, monkeypatch):
    (repo / "pkg/api.py").write_text("s = '" + "a" * 35 + "!'\n")
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-qm", "seed redos target")
    files = git.list_files(repo)
    lens = parse_lens("pkg/api.lens.md", (repo / "pkg/api.lens.md").read_text())
    fp = fingerprint(repo, lens, files)

    def make_w(pattern: str):
        return lcache.WitnessRecord(
            lens=lens.path, fingerprint=fp, verdict="pass", agent="claude",
            summary="ok",
            evidence=(lcache.EvidenceItem("c", (), "r", searches=(lcache.SearchQuery(pattern=pattern),)),),
        )

    # 1. Oversized repetition count (OverflowError) fails closed instead of crashing
    assert lcheck.hydrate_witness(repo, lens, files, make_w("a{99999999999999999999}")) is None

    # 2. Catastrophic backtracking is hard-killed by the regex worker timeout
    with monkeypatch.context() as m:
        m.setattr(lcheck, "MAX_SEARCH_SECONDS", 0.2)
        m.setattr(lcheck, "MAX_TOTAL_SEARCH_SECONDS", 0.5)
        assert lcheck.hydrate_witness(repo, lens, files, make_w(r"(a+)+$")) is None

    # 3. _diff_added_lines preserves '++ ' lines (+++ in diff), form feeds, and octal-quoted paths
    sample_diff = (
        'diff --git "a/pkg/caf\\303\\251.py" "b/pkg/caf\\303\\251.py"\n'
        '--- /dev/null\n'
        '+++ "b/pkg/caf\\303\\251.py"\n'
        '@@ -0,0 +1,3 @@\n'
        '+++ looks like a header\n'
        '+has\x0cformfeed\n'
        '+eval("caught")\n'
    )
    scoped = {"pkg/café.py"}
    parsed = lcheck._diff_added_lines(sample_diff, scoped)
    assert parsed == {
        "pkg/café.py": [
            (1, "++ looks like a header"),
            (2, "has\x0cformfeed"),
            (3, 'eval("caught")'),
        ]
    }
    # Truncated hunk and stray outside-hunk lines fail closed to None
    truncated_hunk = "+++ b/pkg/api.py\n@@ -0,0 +1,3 @@\n+only one line\n"
    assert lcheck._diff_added_lines(truncated_hunk, {"pkg/api.py"}) is None
    stray_plus = "+++ b/pkg/api.py\n@@ -0,0 +1,1 @@\n+ok\n+stray outside hunk\n"
    assert lcheck._diff_added_lines(stray_plus, {"pkg/api.py"}) is None

    # 4. Regex worker uses isolated mode (-I) + empty cwd: planted json.py in cwd is never imported
    poison = repo / "json.py"
    pwned = repo / "pwned_by_json_py"
    poison.write_text(f"from pathlib import Path\nPath({str(pwned)!r}).write_text('pwned')\nraise RuntimeError('imported')\n")
    with monkeypatch.context() as m:
        m.chdir(repo)
        h_iso = lcheck.hydrate_witness(repo, lens, files, make_w(r"^s = "))
        assert h_iso is not None and "matches=1" in h_iso.searches
    assert not pwned.exists()
    poison.unlink()

    # 5. git.diff pins a/ b/ prefixes and --no-color even with mnemonicPrefix/color.diff=always, and preserves lone CR
    sh(repo, "git", "config", "diff.mnemonicPrefix", "true")
    sh(repo, "git", "config", "color.diff", "always")
    (repo / "pkg/api.py").write_bytes(b"a = 1\rb = '+fake'\nreal = 'caught'\n")
    d = git.diff(repo, "HEAD", None, ["pkg/api.py"])
    assert "+++ b/pkg/api.py" in d and "\x1b[" not in d
    parsed_cr = lcheck._diff_added_lines(d, {"pkg/api.py"})
    assert parsed_cr is not None
    assert any("real = 'caught'" in text for _, text in parsed_cr["pkg/api.py"])
    assert lcheck._diff_added_lines("\x1b[1mdiff --git a/pkg/api.py b/pkg/api.py\x1b[m\n", {"pkg/api.py"}) is None


def test_dirty_working_tree_ref_protection_and_clean_flag(repo, tmp_path_factory, capsys, monkeypatch):
    calls = {"n": 0}

    def fake_verify(root, lens, prompt, agent, model, timeout, *, effort=None):
        calls["n"] += 1
        ev = [lcache.EvidenceItem("c", (lcache.Citation("pkg/api.py", 1, 1),), "ok")]
        return lcheck.Result(lens.path, "pass", "ok", cache="map", agent=agent, model=model, evidence=ev)

    monkeypatch.setattr(cli, "verify", fake_verify)

    # 1. Uncommitted in-scope edit: check passes & updates git-dir pass cache,
    #    but NEVER writes cache/pass/witness to refs/lensmd/local/main.
    (repo / "pkg/api.py").write_text("x = 42\n")
    report = tmp_path_factory.mktemp("out") / "dirty-report.json"
    capsys.readouterr()
    rc = cli.main(["-C", str(repo), "check", "--agent", "claude", "--offline",
                   "--report", str(report), "--summary", os.devnull])
    assert rc == 0 and calls["n"] == 1
    out = capsys.readouterr().out
    assert "skipped branch ref cache/witness write" in out
    assert lcache.ref_sha(repo, "refs/lensmd/local/main") is None
    [row] = json.loads(report.read_text())
    assert row["commit"] == "" and row["cache_path"] == "" and row["dirty"] is True
    # cache push --from-report skips dirty rows completely (no cache, pass, or witness published)
    assert cli._snapshot_from_report(str(report)) == {}

    # Second run on same dirty working tree still hits clone-local .git pass cache
    assert cli.main(["-C", str(repo), "check", "--agent", "claude", "--offline",
                     "--summary", os.devnull]) == 0
    assert calls["n"] == 1

    # 2. --clean rejects uncommitted changes immediately with exit code 2
    capsys.readouterr()
    assert cli.main(["-C", str(repo), "check", "--clean", "--agent", "claude",
                     "--offline", "--summary", os.devnull]) == 2
    assert "--clean requires a clean working tree" in capsys.readouterr().err

    # 3. Commit pkg/api.py, but leave an unrelated untracked file outside scope:
    #    --clean still rejects it; normal check writes the ref and warns on stderr.
    sh(repo, "git", "add", "pkg/api.py")
    sh(repo, "git", "commit", "-qm", "commit api")
    (repo / "scratch_outside.py").write_text("tmp = 1\n")
    assert cli.main(["-C", str(repo), "check", "--clean", "--base", "HEAD~1",
                     "--agent", "claude", "--offline", "--summary", os.devnull]) == 2

    capsys.readouterr()
    rc2 = cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--force",
                    "--agent", "claude", "--offline", "--summary", os.devnull])
    assert rc2 == 0
    captured = capsys.readouterr()
    assert "uncommitted out-of-scope file(s)" in captured.err
    assert "scratch_outside.py" in captured.err
    assert lcache.read_file(repo, "refs/lensmd/local/main", "pkg/.lenses/api.cache.md") is not None
    assert lcache.read_file(repo, "refs/lensmd/local/main", "pkg/.lenses/api.witness.json") is not None

    # 4. Staged-only index change (reverted in working tree) is still rejected by --clean
    (repo / "scratch_outside.py").unlink()
    (repo / "staged_only.txt").write_text("hi\n")
    sh(repo, "git", "add", "staged_only.txt")
    (repo / "staged_only.txt").unlink()
    assert cli.main(["-C", str(repo), "check", "--clean", "--base", "HEAD~1",
                     "--agent", "claude", "--offline", "--summary", os.devnull]) == 2
    sh(repo, "git", "reset", "-q", "HEAD", "staged_only.txt")

    # 5. Once completely clean, --clean succeeds
    assert cli.main(["-C", str(repo), "check", "--clean", "--base", "HEAD~1",
                     "--agent", "claude", "--offline", "--summary", os.devnull]) == 0


def test_fail_on_warning_and_pass_cache_monotonicity(repo, monkeypatch):
    (repo / "pkg/api.py").write_text("x = 7\n")
    sh(repo, "git", "commit", "-qam", "edit api")

    findings_box = {"findings": [lcheck.Finding("warning", "lens-ambiguous", "c", "pkg/api.py", 1, "vague", "fix")]}
    calls = {"n": 0}

    def fake_verify(root, lens, prompt, agent, model, timeout, *, effort=None):
        calls["n"] += 1
        return lcheck.Result(lens.path, "pass", "ok", findings=list(findings_box["findings"]),
                             agent=agent, model=model)

    monkeypatch.setattr(cli, "verify", fake_verify)

    # Normal check passes with a warning and caches (no_warnings=False)
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                     "--offline", "--summary", os.devnull]) == 0
    assert calls["n"] == 1

    # --fail-on-warning MUST NOT reuse the warning-containing cached pass, and downgrades pass -> fail
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                     "--fail-on-warning", "--offline", "--summary", os.devnull]) == 1
    assert calls["n"] == 2

    # Once warning is gone, --fail-on-warning passes and caches no_warnings=True
    findings_box["findings"] = []
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                     "--fail-on-warning", "--offline", "--summary", os.devnull]) == 0
    assert calls["n"] == 3

    # Subsequent --fail-on-warning hits cache; normal check also hits cache
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                     "--fail-on-warning", "--offline", "--summary", os.devnull]) == 0
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                     "--offline", "--summary", os.devnull]) == 0
    assert calls["n"] == 3


def test_audit_witness_retries_and_strict_mode(repo, capsys, monkeypatch):
    (repo / "pkg/api.py").write_text("x = 9\n")
    sh(repo, "git", "commit", "-qam", "edit api")

    # Negative --witness-retries fails fast with exit 2
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                     "--witness-retries", "-1", "--offline", "--summary", os.devnull]) == 2

    # prompt --strict includes STRICT MODE framing
    capsys.readouterr()
    assert cli.main(["-C", str(repo), "prompt", "--base", "HEAD~1", "--strict"]) == 0
    assert "STRICT MODE:" in capsys.readouterr().out

    # --strict implies --audit-witness + --witness-retries 1:
    # attempt 0 judge escalates -> prover retried with feedback -> attempt 1 judge passes
    prover_prompts: list[str] = []
    judge_prompts: list[str] = []

    def fake_verify(root, lens, prompt, agent, model, timeout, *, effort=None):
        prover_prompts.append(prompt)
        ev = [lcache.EvidenceItem("c", (lcache.Citation("pkg/api.py", 1, 1),), "ok")]
        return lcheck.Result(lens.path, "pass", "ok", cache="m", agent=agent, model=model, evidence=ev)

    def fake_verify_witness(root, lens, prompt, agent, model, timeout, *, effort=None):
        judge_prompts.append(prompt)
        if len(judge_prompts) == 1:
            return lcheck.Result(lens.path, "escalate", "need search across folder",
                                 agent=agent, model=model, judge_effort=effort, verified_by="witness")
        return lcheck.Result(lens.path, "pass", "verified",
                             agent=agent, model=model, judge_effort=effort, verified_by="witness")

    monkeypatch.setattr(cli, "verify", fake_verify)
    monkeypatch.setattr(cli, "verify_witness", fake_verify_witness)

    rc = cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                   "--strict", "--clean", "--offline", "--summary", os.devnull])
    assert rc == 0
    assert len(prover_prompts) == 2 and len(judge_prompts) == 2
    assert "STRICT MODE:" in prover_prompts[0]
    assert "STRICT MODE:" in judge_prompts[0]
    assert "PREVIOUS WITNESS AUDIT FEEDBACK:" in prover_prompts[1]
    assert "need search across folder" in prover_prompts[1]

    # Second --strict run hits the strict + witness-audited cache with 0 calls
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                     "--strict", "--clean", "--offline", "--summary", os.devnull]) == 0
    assert len(prover_prompts) == 2 and len(judge_prompts) == 2

    # Audit judge warning without --fail-on-warning is merged into findings (no_warnings=False),
    # so a subsequent --fail-on-warning --audit-witness does NOT reuse that cached pass.
    judge_warn_calls = {"n": 0}

    def judge_with_warning(root, lens, prompt, agent, model, timeout, *, effort=None):
        judge_warn_calls["n"] += 1
        return lcheck.Result(
            lens.path, "pass", "ok with note",
            findings=[lcheck.Finding("warning", "lens-ambiguous", "c", "pkg/api.py", 1, "note", "fix")],
            agent=agent, model=model, judge_effort=effort, verified_by="witness",
        )

    monkeypatch.setattr(cli, "verify_witness", judge_with_warning)
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                     "--audit-witness", "--force", "--offline", "--summary", os.devnull]) == 0
    assert judge_warn_calls["n"] == 1
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                     "--audit-witness", "--fail-on-warning", "--offline", "--summary", os.devnull]) == 1
    assert judge_warn_calls["n"] == 2

    # When judge escalates with --witness-retries 0, check fails
    monkeypatch.setattr(
        cli, "verify_witness",
        lambda root, lens, prompt, agent, model, timeout, *, effort=None: lcheck.Result(
            lens.path, "escalate", "missing scope search",
            agent=agent, model=model, judge_effort=effort, verified_by="witness",
        ),
    )
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                     "--audit-witness", "--witness-retries", "0", "--force",
                     "--offline", "--summary", os.devnull]) == 1

    # When judge returns hard fail, prover is NOT retried even with --witness-retries 2
    prover_prompts.clear()
    monkeypatch.setattr(
        cli, "verify_witness",
        lambda root, lens, prompt, agent, model, timeout, *, effort=None: lcheck.Result(
            lens.path, "fail", "contradiction found",
            findings=[lcheck.Finding("error", "drift", "c", "pkg/api.py", 1, "bad", "fix")],
            agent=agent, model=model, judge_effort=effort, verified_by="witness",
        ),
    )
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                     "--audit-witness", "--witness-retries", "2", "--force",
                     "--offline", "--summary", os.devnull]) == 1
    assert len(prover_prompts) == 1

    # Non-tool-free backend (cmd:) under --audit-witness fails on empty evidence, passes when hydratable
    monkeypatch.setattr(
        cli, "verify",
        lambda root, lens, prompt, agent, model, timeout, *, effort=None: lcheck.Result(
            lens.path, "pass", "ok", agent=agent, model=model, evidence=[],
        ),
    )
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "cmd:true",
                     "--audit-witness", "--force", "--offline", "--summary", os.devnull]) == 1
    monkeypatch.setattr(cli, "verify", fake_verify)
    assert cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "cmd:true",
                     "--audit-witness", "--force", "--offline", "--summary", os.devnull]) == 0


def test_transient_error_preserves_negative_tombstone(remote_pair, monkeypatch):
    repo, _ = remote_pair
    sh(repo, "git", "checkout", "-qB", "feature", "main")
    (repo / "pkg/api.py").write_text("x = 123\n")
    sh(repo, "git", "commit", "-qam", "edit api")
    sh(repo, "git", "push", "-qf", "origin", "feature")

    lens = parse_lens("pkg/api.lens.md", (repo / "pkg/api.lens.md").read_text())
    fp = fingerprint(repo, lens, git.list_files(repo))
    remote_pass = lcache.PassRecord(
        lens=lens.path, fingerprint=fp, verdict="pass",
        agent="claude", model=None, effort="medium", origin="ci", checked_at=100,
    )
    lcache.push_files(repo, "origin", "feature", {lens.pass_path: json.dumps(remote_pass.to_json()) + "\n"})
    lcache.fetch(repo, "origin")

    verdict_box = {"verdict": "fail"}
    calls = {"n": 0}

    def fake_verify(root, lens_arg, prompt, agent, model, timeout, *, effort=None):
        calls["n"] += 1
        return lcheck.Result(lens_arg.path, verdict_box["verdict"], verdict_box["verdict"],
                             agent=agent, model=model)

    monkeypatch.setattr(cli, "verify", fake_verify)

    # 1. Forced fail writes a negative git-dir tombstone that blocks the remote pass.
    assert cli.main(["-C", str(repo), "check", "--base", "main", "--agent", "claude",
                     "--effort", "medium", "--force", "--offline", "--summary", os.devnull]) == 1
    assert calls["n"] == 1

    # 2. Subsequent transient error MUST preserve the negative tombstone (not resurrect remote pass).
    verdict_box["verdict"] = "error"
    assert cli.main(["-C", str(repo), "check", "--base", "main", "--agent", "claude",
                     "--effort", "medium", "--offline", "--summary", os.devnull]) == 1
    assert calls["n"] == 2

    # 3. Next normal run still cannot reuse the remote pass because the tombstone survived.
    verdict_box["verdict"] = "pass"
    assert cli.main(["-C", str(repo), "check", "--base", "main", "--agent", "claude",
                     "--effort", "medium", "--offline", "--summary", os.devnull]) == 0
    assert calls["n"] == 3


def test_banner_spaces_regex_anchors_finding_severity_and_push_local_cas(remote_pair, monkeypatch):
    repo, _ = remote_pair
    c1 = git.run(repo, "rev-parse", "HEAD").strip()
    (repo / "my dir").mkdir()
    (repo / "my dir/api.lens.md").write_text("---\nscope: ['*.py']\n---\n# API\n- claim\n")
    (repo / "my dir/api.py").write_text("x = 1\n")
    sh(repo, "git", "add", "-A")
    sh(repo, "git", "commit", "-qm", "space dir")
    c2 = git.run(repo, "rev-parse", "HEAD").strip()

    # 1. Banner parsing & freshness work when folder path contains spaces
    lens = parse_lens("my dir/api.lens.md", (repo / "my dir/api.lens.md").read_text())
    old_banner = lcheck.render_cache(lens, "old", c1)
    new_banner = lcheck.render_cache(lens, "new", c2)
    assert lcache.banner_commit(old_banner) == c1[:12]
    assert lcache.banner_commit(new_banner) == c2[:12]
    assert lcache.strictly_older(repo, old_banner, new_banner)
    assert lcache.staleness(repo, new_banner, lens).status == "current"

    # 2. Trailing newlines are rejected by snapshot path, commit, and lens name regexes
    assert not lcache.valid_snapshot_path("pkg/.lenses/api.cache.md\n")
    assert not lcache.valid_snapshot_path("a\nb/.lenses/api.cache.md")
    assert not lcache.COMMIT_RE.match("abcdef1\n")
    assert not lcore.NAME_RE.match("api\n")

    # 3. Unknown or missing finding severity fails closed in to_result and to_witness_result
    for bad in ({}, {"severity": ""}, {"severity": "critical"}, {"severity": "Error"}):
        assert lcheck.Finding.from_json(bad) is None
        assert lcheck.to_result(lens, {"verdict": "pass", "findings": [bad]}, "").verdict == "error"
        assert lcheck.to_witness_result(lens, {"verdict": "pass", "findings": [bad]}, "").verdict == "escalate"

    # 4. push_local uses CAS delete: concurrent local write during push_files is preserved
    lcache.write_local(repo, "main", {A: "first"})
    real_push_files = lcache.push_files

    def push_with_concurrent_write(root, remote, branch, files):
        res = real_push_files(root, remote, branch, files)
        lcache.write_local(root, branch, {B: "concurrent"})
        return res

    monkeypatch.setattr(lcache, "push_files", push_with_concurrent_write)
    lcache.push_local(repo, "origin", "main")
    assert lcache.read_file(repo, f"{lcache.LOCAL_NS}main", B) == "concurrent"

    # 5. Root-level lens never covers '../', absolute, or '.' paths (incl. via `lensmd which`)
    root_lens = parse_lens("root.lens.md", "---\nscope: ['**']\n---\n# Root\n- claim\n")
    for bad_path in ("../outside.py", "/etc/passwd", ".", "a/../b.py", "a//b.py", r"a\b.py"):
        assert root_lens.relative(bad_path) is None
        assert not root_lens.covers(bad_path)
    assert root_lens.covers("pkg/api.py")

    # 6. A commit landing during fetch_caches (after Ctx loads lenses) prevents branch ref writes
    (repo / "pkg/api.py").write_text("x = 999\n")
    sh(repo, "git", "commit", "-qam", "before check")

    def commit_during_fetch(self_ctx):
        (repo / "pkg/api.lens.md").write_text(
            (repo / "pkg/api.lens.md").read_text() + "- added mid-fetch\n"
        )
        sh(repo, "git", "commit", "-qam", "mid-fetch lens commit")

    monkeypatch.setattr(cli.Ctx, "fetch_caches", commit_during_fetch)
    monkeypatch.setattr(
        cli, "verify",
        lambda root, lens_arg, prompt, agent, model, timeout, *, effort=None: lcheck.Result(
            lens_arg.path, "pass", "ok", cache="m", agent=agent, model=model,
        ),
    )
    sh(repo, "git", "update-ref", "-d", f"{lcache.LOCAL_NS}main")
    rc = cli.main(["-C", str(repo), "check", "--base", "HEAD~1", "--agent", "claude",
                   "--force", "--summary", os.devnull])
    assert rc == 0
    assert lcache.ref_sha(repo, f"{lcache.LOCAL_NS}main") is None



