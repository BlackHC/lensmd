"""Realistic end-to-end workflow, subprocess CLI, and messy-git integration tests."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from lensmd import cache as lcache
from lensmd import check as lcheck
from lensmd import git
from lensmd.core import fingerprint, parse_lens


def _sh(cwd: Path, *args: str, check: bool = True, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, check=check, capture_output=True, text=True, env=env)


def _clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        k: v for k, v in os.environ.items()
        if not k.startswith(("GITHUB_", "LENS_"))
    }
    if extra:
        env.update(extra)
    return env


def _lens(cwd: Path, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    return _sh(cwd, sys.executable, "-m", "lensmd", *args, check=False, env=_clean_env(env))


def _make_fake_agent(tmp_path: Path, name: str, script_body: str) -> Path:
    script = tmp_path / name
    script.write_text(f"#!{sys.executable}\n{script_body}", encoding="utf-8")
    script.chmod(0o755)
    return script


def _init_repo(path: Path, files: dict[str, str]) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _sh(path, "git", "init", "-q", "-b", "main")
    _sh(path, "git", "config", "user.email", "wf@example.com")
    _sh(path, "git", "config", "user.name", "wf")
    for rel, content in files.items():
        p = path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    _sh(path, "git", "add", "-A")
    _sh(path, "git", "commit", "-qm", "init")
    return path


def _seed_two_lens_remote(tmp_path: Path) -> tuple[Path, Path]:
    origin = tmp_path / "origin.git"
    _sh(tmp_path, "git", "init", "-q", "--bare", "-b", "main", str(origin))
    work = _init_repo(tmp_path / "work", {
        "pkg/api.lens.md": "---\nscope: ['*']\n---\n# API\n\n- x is positive.\n",
        "pkg/api.py": "x = 1\n",
        "other/other.lens.md": "---\nscope: ['*']\n---\n# Other\n\n- o is positive.\n",
        "other/o.py": "o = 1\n",
    })
    _sh(work, "git", "remote", "add", "origin", origin.as_uri())
    _sh(work, "git", "push", "-q", "-u", "origin", "main")
    return work, origin


def test_two_pr_shallow_clone_cache_lifecycle(tmp_path: Path):
    """Two concurrent PRs forked from the same commit: PR B merges first via a shallow
    clone (matching lensmd-cache.yml), PR A sees a diverged base cache with changed files,
    then PR A merges, drops, and runs gc (--dry-run and real)."""
    work, origin = _seed_two_lens_remote(tmp_path)
    fake = _make_fake_agent(
        tmp_path,
        "pass_with_evidence.py",
        """\
import json, re, sys
prompt = sys.stdin.read()
m = re.search(r"Path: `([^`]+)`", prompt)
lens = m.group(1) if m else "pkg/api.lens.md"
target = "pkg/api.py" if lens.startswith("pkg/") else "other/o.py"
print(json.dumps({
    "verdict": "pass",
    "summary": f"ok for {lens}",
    "findings": [],
    "cache": f"map for {lens} -> {target}:1",
    "evidence": [{
        "claim": "value is positive",
        "citations": [{"file": target, "start_line": 1, "end_line": 1}],
        "reasoning": f"{target}:1 assigns a positive integer",
    }],
}))
""",
    )

    # Fork feat-a and feat-b from the same C0
    _sh(work, "git", "branch", "feat-a", "main")
    _sh(work, "git", "checkout", "-q", "-b", "feat-b", "main")

    # PR B modifies pkg/api.py, checks, publishes from report (cache + pass + witness), merges to main
    (work / "pkg/api.py").write_text("x = 2\n")
    _sh(work, "git", "commit", "-qam", "feat-b updates pkg/api.py")
    _sh(work, "git", "push", "-q", "-u", "origin", "feat-b")
    rep_b = tmp_path / "report-b.json"
    res = _lens(work, "check", "--agent", f"cmd:{fake}", "--base", "origin/main",
                "--report", str(rep_b), "--summary", os.devnull)
    assert res.returncode == 0, res.stderr + res.stdout
    res = _lens(work, "cache", "push", "--branch", "feat-b", "--from-report", str(rep_b))
    assert res.returncode == 0, res.stderr + res.stdout

    # Merge feat-b into main and delete feat-b on origin
    _sh(work, "git", "checkout", "-q", "main")
    _sh(work, "git", "merge", "-q", "--no-ff", "feat-b", "-m", "Merge feat-b")
    _sh(work, "git", "push", "-q", "origin", "main")
    _sh(work, "git", "push", "-q", "origin", ":feat-b")

    # Shallow clone (--depth=1 --no-local) runs cache merge + drop just like lensmd-cache.yml
    shallow = tmp_path / "shallow"
    _sh(tmp_path, "git", "clone", "-q", "--no-local", "--depth=1", str(origin), str(shallow))
    assert _sh(shallow, "git", "rev-parse", "--is-shallow-repository").stdout.strip() == "true"
    res = _lens(shallow, "cache", "merge", "--from", "feat-b", "--into", "main")
    assert res.returncode == 0 and "updated" in res.stdout, res.stderr + res.stdout
    res = _lens(shallow, "cache", "drop", "feat-b")
    assert res.returncode == 0 and "deleted" in res.stdout, res.stderr + res.stdout

    # PR A (still forked from C0) modifies other/o.py and fetches caches
    _sh(work, "git", "checkout", "-q", "feat-a")
    (work / "other/o.py").write_text("o = 2\n")
    _sh(work, "git", "commit", "-qam", "feat-a updates other/o.py")
    _sh(work, "git", "push", "-q", "-u", "origin", "feat-a")
    res = _lens(work, "cache", "pull")
    assert res.returncode == 0, res.stderr + res.stdout

    # Main's cache for pkg/api.lens.md is at feat-b's commit (diverged from feat-a) and changed pkg/api.py
    pkg_lens = parse_lens("pkg/api.lens.md", (work / "pkg/api.lens.md").read_text())
    hit = lcache.lookup(work, pkg_lens.cache_path, "feat-a", "main")
    assert hit is not None and hit[1] == "refs/lensmd/origin/main"
    st = lcache.staleness(work, hit[0], pkg_lens)
    assert st.status == "diverged"
    assert st.changed == ("pkg/api.py",)

    # PR A checks and publishes from report, merges into main, and leaves an orphan branch cache for gc
    rep_a = tmp_path / "report-a.json"
    res = _lens(work, "check", "--agent", f"cmd:{fake}", "--base", "origin/main",
                "--report", str(rep_a), "--summary", os.devnull)
    assert res.returncode == 0, res.stderr + res.stdout
    res = _lens(work, "cache", "push", "--branch", "feat-a", "--from-report", str(rep_a))
    assert res.returncode == 0, res.stderr + res.stdout

    _sh(work, "git", "checkout", "-q", "main")
    _sh(work, "git", "merge", "-q", "--no-ff", "feat-a", "-m", "Merge feat-a")
    _sh(work, "git", "push", "-q", "origin", "main")
    _sh(work, "git", "push", "-q", "origin", ":feat-a")

    res = _lens(work, "cache", "merge", "--from", "feat-a", "--into", "main")
    assert res.returncode == 0 and "updated" in res.stdout, res.stderr + res.stdout

    # Verify main's cache has BOTH pkg/* (preserved) and other/* (cache + pass + witness)
    lcache.fetch(work)
    main_files = lcache.snapshot_files(work, "refs/lensmd/origin/main")
    assert "pkg/.lenses/api.cache.md" in main_files
    assert "pkg/.lenses/api.witness.json" in main_files
    assert "other/.lenses/other.cache.md" in main_files
    assert "other/.lenses/other.pass.json" in main_files
    assert "other/.lenses/other.witness.json" in main_files

    # gc --dry-run reports deleted feat-a without deleting it; real gc deletes feat-a
    res = _lens(work, "cache", "gc", "--dry-run")
    assert res.returncode == 0 and "drop cache of deleted branch feat-a" in res.stdout
    assert lcache.remote_sha(work, "origin", "feat-a") is not None

    res = _lens(work, "cache", "gc")
    assert res.returncode == 0 and "drop cache of deleted branch feat-a" in res.stdout
    assert lcache.remote_sha(work, "origin", "feat-a") is None


def test_subprocess_cli_from_subdirectory(tmp_path: Path):
    """Running `lensmd` from a subdirectory without `-C` works across all subcommands."""
    work, _ = _seed_two_lens_remote(tmp_path)
    sub = work / "pkg"

    # list (text and --json)
    r_list = _lens(sub, "list")
    assert r_list.returncode == 0 and "pkg/api.lens.md" in r_list.stdout and "other/other.lens.md" in r_list.stdout
    r_json = _lens(sub, "list", "--json")
    assert r_json.returncode == 0 and len(json.loads(r_json.stdout)) == 2

    # scope (single lens and all lenses)
    r_scope1 = _lens(sub, "scope", "api")
    assert r_scope1.returncode == 0 and r_scope1.stdout.strip() == "pkg/api.py"
    r_scope_all = _lens(sub, "scope")
    assert r_scope_all.returncode == 0 and "# pkg/api.lens.md" in r_scope_all.stdout

    # which with relative paths from subdirectory
    r_which = _lens(sub, "which", "api.py", "../other/o.py")
    assert r_which.returncode == 0
    assert "pkg/api.py: pkg/api.lens.md" in r_which.stdout
    assert "other/o.py: other/other.lens.md" in r_which.stdout

    # new creates lens relative to subdirectory
    r_new = _lens(sub, "new", "sub_rules")
    assert r_new.returncode == 0 and (sub / "sub_rules.lens.md").is_file()

    # lint
    r_lint = _lens(sub, "lint")
    assert r_lint.returncode == 0 and "ok: 3 lens(es)" in r_lint.stdout

    # affected (text + -v) and prompt
    (work / "README.txt").write_text("uncovered\n")
    r_aff = _lens(sub, "affected", "-v")
    assert r_aff.returncode == 0
    assert "pkg/sub_rules.lens.md" in r_aff.stdout
    assert "(no lens) README.txt" in r_aff.stdout

    r_prompt = _lens(sub, "prompt")
    assert r_prompt.returncode == 0 and "pkg/sub_rules.lens.md" in r_prompt.stdout

    # status with filters
    r_status = _lens(sub, "status", "--agent", "claude", "--model", "opus", "--effort", "medium")
    assert r_status.returncode == 0 and "never checked" in r_status.stdout

    # cache setup configures plain `git fetch` to populate refs/lensmd/origin/*
    lcache.push_files(work, "origin", "main", {"pkg/.lenses/api.cache.md": "hello\n"})
    _sh(work, "git", "update-ref", "-d", "refs/lensmd/origin/main", check=False)
    r_setup = _lens(sub, "cache", "setup")
    assert r_setup.returncode == 0 and "added fetch refspec" in r_setup.stdout
    _sh(work, "git", "update-ref", "-d", "refs/lensmd/origin/main")
    _sh(work, "git", "fetch", "-q", "origin")
    assert lcache.read_file(work, "refs/lensmd/origin/main", "pkg/.lenses/api.cache.md") == "hello\n"


def test_messy_git_states_worktree_detached_binary_and_special_names(tmp_path: Path):
    """Exercise linked git worktrees, detached HEAD, binary files, special filenames,
    and mixed staged/unstaged/deleted/untracked states."""
    work, _ = _seed_two_lens_remote(tmp_path)
    fake = _make_fake_agent(
        tmp_path,
        "ok_agent.py",
        """\
import json, sys
sys.stdin.read()
print(json.dumps({"verdict": "pass", "summary": "ok", "findings": [], "cache": "ok map", "evidence": []}))
""",
    )

    # 1. Linked git worktree
    wt = tmp_path / "wt"
    _sh(work, "git", "worktree", "add", "-q", "-b", "wt-branch", str(wt), "main")
    (wt / "pkg/api.py").write_text("x = 10\n")
    _sh(wt, "git", "commit", "-qam", "worktree update")
    assert _lens(wt, "lint").returncode == 0
    r_wt = _lens(wt, "check", "--base", "main", "--agent", f"cmd:{fake}", "--offline", "--summary", os.devnull)
    assert r_wt.returncode == 0, r_wt.stderr + r_wt.stdout
    assert (git.git_dir(wt) / "lensmd-pass-cache.json").is_file()
    r_show = _lens(wt, "cache", "show", "pkg/api.lens.md")
    assert r_show.returncode == 0 and "ok map" in r_show.stdout

    # 2. Detached HEAD: check succeeds, cache push without --branch fails cleanly
    head_sha = _sh(work, "git", "rev-parse", "HEAD").stdout.strip()
    _sh(work, "git", "checkout", "-q", "--detach", head_sha)
    (work / "pkg/api.py").write_text("x = 11\n")
    assert _lens(work, "check", "--agent", f"cmd:{fake}", "--offline", "--summary", os.devnull).returncode == 0
    r_push = _lens(work, "cache", "push")
    assert r_push.returncode != 0 and "no branch" in r_push.stderr

    # 3. Binary / non-UTF-8 file in scope
    _sh(work, "git", "checkout", "-q", "main")
    (work / "pkg/data.bin").write_bytes(b"\x80\xff\x00\x01\xfe")
    files = git.list_files(work)
    lens = parse_lens("pkg/api.lens.md", (work / "pkg/api.lens.md").read_text())
    assert len(fingerprint(work, lens, files)) == 64
    assert _lens(work, "lint").returncode == 0
    assert _lens(work, "affected").returncode == 0
    assert _lens(work, "check", "--agent", f"cmd:{fake}", "--offline", "--summary", os.devnull).returncode == 0
    bad_w = lcache.WitnessRecord(
        lens="pkg/api.lens.md",
        fingerprint="0" * 64,
        verdict="pass",
        agent="claude",
        evidence=(lcache.EvidenceItem("c", (lcache.Citation("pkg/data.bin", 1, 1),), "r"),),
    )
    assert lcheck.hydrate_witness(work, lens, files, bad_w) is None
    (work / "pkg/data.bin").unlink()

    # 4. Special filenames (spaces, leading dash) + mixed staged/unstaged/deleted/untracked
    (work / "pkg/my file.py").write_text("a = 1\n")
    (work / "pkg/-leading-dash.py").write_text("b = 1\n")
    _sh(work, "git", "add", "pkg/my file.py", "pkg/-leading-dash.py")
    _sh(work, "git", "commit", "-qm", "add special filenames")

    (work / "pkg/my file.py").write_text("a = 2\n")
    _sh(work, "git", "add", "pkg/my file.py")  # staged
    (work / "pkg/-leading-dash.py").write_text("b = 2\n")  # unstaged
    (work / "pkg/api.py").unlink()  # deleted on disk
    (work / "pkg/untracked new.py").write_text("u = 1\n")  # untracked

    chs = git.changes(work, "HEAD", None)
    changed_paths = {c.path for c in chs}
    assert {"pkg/my file.py", "pkg/-leading-dash.py", "pkg/api.py", "pkg/untracked new.py"} <= changed_paths
    diff_text = git.diff(work, "HEAD", None, sorted(changed_paths))
    assert "a = 2" in diff_text and "b = 2" in diff_text and "u = 1" in diff_text
    r_check = _lens(work, "check", "--agent", f"cmd:{fake}", "--base", "HEAD",
                    "--offline", "--summary", os.devnull)
    assert r_check.returncode == 0, r_check.stderr + r_check.stdout


def test_parallel_check_all_and_github_annotations(tmp_path: Path):
    """Run `check --all -j 4` with GITHUB_ACTIONS=true across pass, fail, and uncertain lenses."""
    work = _init_repo(tmp_path / "repo", {
        "a/a.lens.md": "# A\n\n- claim a\n",
        "a/a.py": "a = 1\n",
        "b/b.lens.md": "# B\n\n- claim b\n",
        "b/b.py": "b = 1\n",
        "c/c.lens.md": "# C\n\n- claim c\n",
        "c/c.py": "c = 1\n",
        "d/d.lens.md": "# D\n\n- claim d\n",
        "d/d.py": "d = 1\n",
    })
    fake = _make_fake_agent(
        tmp_path,
        "multi_agent.py",
        """\
import json, re, sys
prompt = sys.stdin.read()
lens = re.search(r"Path: `([^`]+)`", prompt).group(1)
if lens.startswith(("a/", "b/")):
    f = lens.replace(".lens.md", ".py")
    print(json.dumps({
        "verdict": "pass", "summary": "all good", "findings": [], "cache": f"map {lens}",
        "evidence": [{"claim": "c", "citations": [{"file": f, "start_line": 1, "end_line": 1}], "reasoning": "ok"}],
    }))
elif lens.startswith("c/"):
    print(json.dumps({
        "verdict": "fail", "summary": "broken c", "cache": "map c", "evidence": [],
        "findings": [
            {"severity": "error", "kind": "drift", "claim": "claim c", "file": "c/c.py", "line": 1,
             "explanation": "line 1 violates c", "suggestion": "fix c or lens"},
            {"severity": "warning", "kind": "lens-ambiguous", "claim": "claim c", "file": None, "line": None,
             "explanation": "vague wording", "suggestion": "be specific"},
        ],
    }))
else:
    print(json.dumps({
        "verdict": "uncertain", "summary": "could not tell", "findings": [], "cache": "", "evidence": [],
    }))
""",
    )
    report = tmp_path / "report.json"
    summary = tmp_path / "summary.md"
    res = _lens(
        work,
        "check", "--all", "-j", "4",
        "--agent", f"cmd:{fake}",
        "--offline",
        "--report", str(report),
        "--summary", str(summary),
        env={"GITHUB_ACTIONS": "true"},
    )
    assert res.returncode == 1
    assert "::error file=c/c.py,line=1,title=lens drift::" in res.stdout
    assert "::warning file=c/c.lens.md,title=lens lens-ambiguous::" in res.stdout
    assert "2/4 lens(es) pass" in res.stdout

    rows = {r["lens"]: r for r in json.loads(report.read_text())}
    assert set(rows) == {"a/a.lens.md", "b/b.lens.md", "c/c.lens.md", "d/d.lens.md"}
    assert rows["a/a.lens.md"]["verdict"] == "pass" and len(rows["a/a.lens.md"]["evidence"]) == 1
    assert rows["c/c.lens.md"]["verdict"] == "fail"
    assert rows["d/d.lens.md"]["verdict"] == "uncertain"

    md = summary.read_text()
    assert "| **Total** | **2/4 pass** |" in md
    assert "### ❌ `c/c.lens.md` — fail" in md
    assert "### ⚠️ `d/d.lens.md` — uncertain" in md
    assert "suggestion: fix c or lens" in md
