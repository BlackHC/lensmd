"""Thin wrappers around git."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path


class GitError(Exception):
    pass


def run(root: Path, *args: str, check: bool = True, input: str | None = None,
        env: dict[str, str] | None = None, timeout: float | None = None) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=root, capture_output=True, text=True, encoding="utf-8",
        input=input, env=env, timeout=timeout,
    )
    if check and proc.returncode != 0:
        raise GitError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
    return proc.stdout


def run_ok(root: Path, *args: str) -> bool:
    return subprocess.run(["git", *args], cwd=root, capture_output=True).returncode == 0


def repo_root(start: Path) -> Path:
    return Path(run(start, "rev-parse", "--show-toplevel").strip())


def git_dir(root: Path) -> Path:
    return Path(run(root, "rev-parse", "--absolute-git-dir").strip())


def list_files(root: Path, ref: str | None = None) -> list[str]:
    """Tracked + untracked-but-not-ignored files (working tree), or files at ``ref``."""
    if ref:
        out = run(root, "ls-tree", "-r", "--name-only", "-z", ref)
    else:
        out = run(root, "ls-files", "-co", "--exclude-standard", "-z")
    return sorted({f for f in out.split("\0") if f})


def read_blob(root: Path, ref: str, path: str) -> str:
    return run(root, "cat-file", "-p", f"{ref}:{path}")


@dataclass(frozen=True)
class Change:
    status: str  # A, M, D, R, C, T
    path: str  # new path (or the deleted path)
    old_path: str | None = None  # for renames/copies

    @property
    def paths(self) -> tuple[str, ...]:
        return (self.path,) if not self.old_path else (self.old_path, self.path)


def _parse_name_status(out: str) -> list[Change]:
    tokens = [t for t in out.split("\0") if t]
    changes, i = [], 0
    while i < len(tokens):
        status = tokens[i][0]
        if status in "RC":
            changes.append(Change(status, tokens[i + 2], tokens[i + 1]))
            i += 3
        else:
            changes.append(Change(status, tokens[i + 1]))
            i += 2
    return changes


def default_base(root: Path) -> str:
    """Best-effort merge base with the upstream default branch."""
    for candidate in ("origin/HEAD", "origin/main", "origin/master", "main", "master"):
        if run(root, "rev-parse", "--verify", "--quiet", candidate, check=False).strip():
            mb = run(root, "merge-base", "HEAD", candidate, check=False).strip()
            if mb:
                return mb
    return "HEAD"


def _working_base(root: Path, base: str) -> str:
    mb = run(root, "merge-base", "HEAD", base, check=False).strip()
    return mb or base


def changes(root: Path, base: str, head: str | None, *, merge_base: bool = True) -> list[Change]:
    """Changes from ``base`` to ``head``; if ``head`` is None, to the working tree
    (including staged, unstaged and untracked files)."""
    if head:
        rng = [f"{base}...{head}"] if merge_base else [base, head]
        out = run(root, "diff", "--name-status", "-z", "-M", *rng)
        return _parse_name_status(out)
    target = _working_base(root, base) if merge_base else base
    out = run(root, "diff", "--name-status", "-z", "-M", target)
    result = _parse_name_status(out)
    untracked = run(root, "ls-files", "-o", "--exclude-standard", "-z")
    result += [Change("A", f) for f in untracked.split("\0") if f]
    return result


def diff(root: Path, base: str, head: str | None, paths: list[str]) -> str:
    if not paths:
        return ""
    rng = [f"{base}...{head}"] if head else [_working_base(root, base)]
    out = run(root, "diff", "-M", *rng, "--", *paths)
    if not head:  # untracked files don't show up in `git diff`
        tracked = set(run(root, "ls-files", "-z", "--", *paths).split("\0"))
        for p in paths:
            if p not in tracked and (root / p).is_file():
                out += run(root, "diff", "--no-index", "--", os.devnull, p, check=False)
    return out
