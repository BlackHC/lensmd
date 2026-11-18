import json
import os
import subprocess
from pathlib import Path

import pytest

from lensmd import cli, git
from lensmd.check import affected_lenses, build_prompt, extract_json, to_result
from lensmd.core import (LensError, glob_to_regex, parse_frontmatter, parse_lens,
                         symlink_escapes, validate_pattern)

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
    (repo / "pkg/.lenses").mkdir()
    (repo / "pkg/.lenses/api.cache.md").write_text("NOTE-MARKER\n")
    (repo / "pkg/api.py").write_text("x = 'DIFF-MARKER'\n")
    [a] = affected(repo)
    p = build_prompt(repo, a, a.lens, git.list_files(repo), "HEAD", None)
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
                   "--summary", os.devnull, "--write-cache"])
    assert rc == 1
    assert json.loads(report.read_text())[0]["verdict"] == "fail"
    cache = (repo / "pkg/.lenses/api.cache.md").read_text()
    assert cache.startswith("<!-- lensmd cache for pkg/api.lens.md") and cache.endswith("n\n")
    # the banner is stripped before the cache is shown to the next agent
    [a] = affected(repo)
    p = build_prompt(repo, a, a.lens, git.list_files(repo), "HEAD", None)
    assert "<cache path=\"pkg/.lenses/api.cache.md\">\nn\n" in p and "lensmd cache for" not in p
