"""Per-branch lens caches stored in hidden git refs, outside every branch's history.

Server:   refs/lensmd/cache/<branch>    one parentless snapshot commit per branch
Fetched:  refs/lensmd/origin/<branch>   local copy of the server refs (overwritten on fetch)
Local:    refs/lensmd/local/<branch>    unpushed local writes (never touched by fetch)

Each snapshot holds only the cache files that branch wrote (sparse); reads fall
back per file: local/<branch> → origin/<branch> → origin/<base>. A PR therefore
starts from its base's cache and never fights other branches. On merge, the
branch's files are copied over the base's ("PR cache wins") and the branch ref
is deleted. Replaced snapshots become unreachable and are garbage-collected.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import git
from .core import (CACHE_SUFFIX, JSON_BAD, META_DIR, NAME_PATTERN, PASS_SUFFIX, WITNESS_SUFFIX,
                   int_or, opt_str, str_or, validate_pattern)

REMOTE_NS = "refs/lensmd/cache/"
ORIGIN_NS = "refs/lensmd/origin/"
LOCAL_NS = "refs/lensmd/local/"
FETCH_REFSPEC = f"+{REMOTE_NS}*:{ORIGIN_NS}*"


def _meta_path_re(suffix: str) -> re.Pattern[str]:
    return re.compile(rf"^(?:[^/\r\n]+/)*{re.escape(META_DIR)}/{NAME_PATTERN}{re.escape(suffix)}\Z")


CACHE_PATH_RE = _meta_path_re(CACHE_SUFFIX)
PASS_PATH_RE = _meta_path_re(PASS_SUFFIX)
WITNESS_PATH_RE = _meta_path_re(WITNESS_SUFFIX)
COMMIT_RE = re.compile(r"^[0-9a-f]{7,64}\Z")
# Inside a snapshot every file lives under this prefix. GitHub refuses app tokens
# (incl. the Actions GITHUB_TOKEN) that push trees containing .github/workflows/*
# at the root, even to non-branch refs, and lenses can live in that folder.
STORE_PREFIX = "files/"


class CacheError(Exception):
    pass


class _RefMovedError(CacheError):
    pass


def valid_cache_path(path: str) -> bool:
    return bool(CACHE_PATH_RE.match(path)) and ".." not in path.split("/")


def valid_pass_path(path: str) -> bool:
    return bool(PASS_PATH_RE.match(path)) and ".." not in path.split("/")


def valid_witness_path(path: str) -> bool:
    return bool(WITNESS_PATH_RE.match(path)) and ".." not in path.split("/")


def valid_snapshot_path(path: str) -> bool:
    return valid_cache_path(path) or valid_pass_path(path) or valid_witness_path(path)


# --------------------------------------------------------------------------- #
# Branch context
# --------------------------------------------------------------------------- #


def current_branch(root: Path) -> str | None:
    if os.environ.get("GITHUB_ACTIONS") == "true":
        return os.environ.get("GITHUB_HEAD_REF") or os.environ.get("GITHUB_REF_NAME") or None
    # Prefer the upstream branch name: caches are keyed by the *remote* branch,
    # which is what CI sees (a local `wip` tracking `origin/feature` is `feature`).
    local = git.run(root, "symbolic-ref", "--short", "-q", "HEAD", check=False).strip() or None
    up = git.run(root, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}",
                 check=False).strip()
    upstream = up.split("/", 1)[1] if "/" in up else None
    # A feature branch created from origin/main tracks main; never key it as main.
    if upstream and local and upstream != local and upstream == base_branch(root):
        return local
    return upstream or local


def base_branch(root: Path, remote: str = "origin") -> str:
    if os.environ.get("GITHUB_BASE_REF"):
        return os.environ["GITHUB_BASE_REF"]
    out = git.run(root, "symbolic-ref", "--short", "-q", f"refs/remotes/{remote}/HEAD",
                  check=False).strip()
    return out.split("/", 1)[1] if "/" in out else "main"


# --------------------------------------------------------------------------- #
# Snapshots
# --------------------------------------------------------------------------- #


def ref_sha(root: Path, ref: str) -> str | None:
    out = git.run(root, "rev-parse", "--verify", "-q", ref + "^{commit}", check=False).strip()
    return out or None


def snapshot_files(root: Path, ref_or_sha: str | None) -> dict[str, str]:
    if not ref_or_sha or not ref_sha(root, ref_or_sha):
        return {}
    names = git.run(root, "ls-tree", "-r", "-z", "--name-only", ref_or_sha).split("\0")
    return {n[len(STORE_PREFIX):]: git.run(root, "cat-file", "-p", f"{ref_or_sha}:{n}")
            for n in names if n.startswith(STORE_PREFIX)}


def read_file(root: Path, ref: str, path: str) -> str | None:
    if not ref_sha(root, ref):
        return None
    out = git.run(root, "cat-file", "-p", f"{ref}:{STORE_PREFIX}{path}", check=False)
    return out if out else None


def make_snapshot(root: Path, files: dict[str, str], message: str) -> str:
    """Write a parentless commit containing exactly ``files``; return its sha."""
    for p in files:
        if not valid_snapshot_path(p):
            raise CacheError(
                f"refusing to store {p!r}: not a .lenses/<name>.cache.md, .pass.json or .witness.json path"
            )
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp, "index"))}
        git.run(root, "read-tree", "--empty", env=env)
        for path, text in sorted(files.items()):
            blob = git.run(root, "hash-object", "-w", "--stdin", input=text).strip()
            git.run(root, "update-index", "--add", "--cacheinfo", f"100644,{blob},{STORE_PREFIX}{path}", env=env)
        tree = git.run(root, "write-tree", env=env).strip()
    # Fixed identity: snapshots are machine-made, and CI runners have no git identity.
    ident = {"GIT_AUTHOR_NAME": "lensmd", "GIT_AUTHOR_EMAIL": "lensmd@users.noreply.github.com",
             "GIT_COMMITTER_NAME": "lensmd", "GIT_COMMITTER_EMAIL": "lensmd@users.noreply.github.com"}
    return git.run(root, "commit-tree", tree, "-m", message, env={**os.environ, **ident}).strip()


# --------------------------------------------------------------------------- #
# Freshness: newest wins, judged by the commit each cache was computed at
# --------------------------------------------------------------------------- #

BANNER_RE = re.compile(r"<!-- lensmd cache for [^\r\n]+? @ ([0-9a-f]{7,64}):")


def banner_commit(text: str | None) -> str | None:
    m = BANNER_RE.match(text or "")
    return m.group(1) if m else None


def _snapshot_commit(text: str | None) -> str | None:
    c = banner_commit(text)
    if c:
        return c
    if not text:
        return None
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        return None
    if isinstance(obj, dict):
        commit = obj.get("commit")
        if isinstance(commit, str) and COMMIT_RE.match(commit):
            return commit
    return None


def strictly_older(root: Path, text: str | None, than: str | None) -> bool:
    """True only if ``text`` was provably computed at an ancestor of ``than``'s
    commit. Unknown or diverged history is never "older" (callers keep their
    preferred copy)."""
    a, b = _snapshot_commit(text), _snapshot_commit(than)
    if not a or not b:
        return False
    ra = git.run(root, "rev-parse", "-q", "--verify", a + "^{commit}", check=False).strip()
    rb = git.run(root, "rev-parse", "-q", "--verify", b + "^{commit}", check=False).strip()
    if not ra or not rb or ra == rb:
        return False
    return git.run_ok(root, "merge-base", "--is-ancestor", ra, rb)


def _prefer(root: Path, first: tuple[str, str] | None, second: tuple[str, str] | None):
    """``first`` wins unless ``second`` is strictly newer."""
    if first and second and strictly_older(root, first[0], second[0]):
        return second
    return first or second


@dataclass(frozen=True)
class Staleness:
    commit: str | None
    status: str  # current | behind | diverged | unknown-commit | no-commit
    behind: int | None = None
    changed: tuple[str, ...] | None = None


MAX_SEARCH_PATTERN_CHARS = 1000
MAX_SEARCH_CONTEXT = 5
SEARCH_TARGETS = ("scope", "diff_added")


@dataclass(frozen=True)
class Citation:
    file: str
    start_line: int
    end_line: int

    def to_json(self) -> dict[str, str | int]:
        return {"file": self.file, "start_line": self.start_line, "end_line": self.end_line}


@dataclass(frozen=True)
class SearchQuery:
    pattern: str
    regex: bool = True
    case_sensitive: bool = True
    glob: str | None = None
    target: str = "scope"  # "scope" | "diff_added"
    context: int = 0

    def to_json(self) -> dict[str, Any]:
        return {
            "pattern": self.pattern,
            "regex": self.regex,
            "case_sensitive": self.case_sensitive,
            "glob": self.glob,
            "target": self.target,
            "context": self.context,
        }


@dataclass(frozen=True)
class EvidenceItem:
    claim: str
    citations: tuple[Citation, ...]
    reasoning: str
    searches: tuple[SearchQuery, ...] = ()

    def to_json(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "claim": self.claim,
            "citations": [c.to_json() for c in self.citations],
            "reasoning": self.reasoning,
        }
        if self.searches:
            out["searches"] = [s.to_json() for s in self.searches]
        return out


def _sanitize_search(raw: object) -> SearchQuery | None:
    if isinstance(raw, SearchQuery):
        pattern = raw.pattern
        regex = raw.regex
        case_sensitive = raw.case_sensitive
        glob = raw.glob
        target = raw.target
        context = raw.context
    elif isinstance(raw, dict):
        pattern = raw.get("pattern")
        regex = raw.get("regex", True)
        case_sensitive = raw.get("case_sensitive", True)
        glob = raw.get("glob")
        target = raw.get("target", "scope")
        context = raw.get("context", 0)
    else:
        return None
    if not isinstance(pattern, str) or not pattern or len(pattern) > MAX_SEARCH_PATTERN_CHARS:
        return None
    if not isinstance(regex, bool) or not isinstance(case_sensitive, bool):
        return None
    if glob is not None:
        if not isinstance(glob, str):
            return None
        glob = glob.strip() or None
        if glob is not None and validate_pattern(glob) is not None:
            return None
    if not isinstance(target, str) or target not in SEARCH_TARGETS:
        return None
    if not isinstance(context, int) or isinstance(context, bool) or context < 0 or context > MAX_SEARCH_CONTEXT:
        return None
    return SearchQuery(
        pattern=pattern,
        regex=regex,
        case_sensitive=case_sensitive,
        glob=glob,
        target=target,
        context=context,
    )


def sanitize_evidence(raw_evidence: object) -> list[EvidenceItem] | None:
    """Validate and normalize a prover's `evidence` list, or return None if invalid."""
    if not isinstance(raw_evidence, (list, tuple)) or not raw_evidence:
        return None
    cleaned: list[EvidenceItem] = []
    for item in raw_evidence:
        if isinstance(item, EvidenceItem):
            claim = item.claim
            reasoning = item.reasoning
            citations: object = item.citations
            searches: object = item.searches
        elif isinstance(item, dict):
            claim = item.get("claim")
            reasoning = item.get("reasoning")
            citations = item.get("citations", ())
            searches = item.get("searches", ())
        else:
            return None
        if not isinstance(claim, str) or not claim.strip():
            return None
        if not isinstance(reasoning, str) or not reasoning.strip():
            return None
        if citations is None:
            citations = ()
        if searches is None:
            searches = ()
        if not isinstance(citations, (list, tuple)) or not isinstance(searches, (list, tuple)):
            return None
        clean_cites: list[Citation] = []
        for c in citations:
            if isinstance(c, Citation):
                f, s, e = c.file, c.start_line, c.end_line
            elif isinstance(c, dict):
                f = c.get("file")
                s = c.get("start_line")
                e = c.get("end_line")
            else:
                return None
            if (not isinstance(f, str) or not f or f.startswith("/") or "\\" in f
                    or any(part in ("..", ".") for part in f.split("/"))):
                return None
            if (not isinstance(s, int) or isinstance(s, bool)
                    or not isinstance(e, int) or isinstance(e, bool)):
                return None
            if s < 1 or e < s:
                return None
            clean_cites.append(Citation(file=f, start_line=s, end_line=e))
        clean_searches: list[SearchQuery] = []
        for sq in searches:
            parsed = _sanitize_search(sq)
            if parsed is None:
                return None
            clean_searches.append(parsed)
        if not clean_cites and not clean_searches:
            return None
        cleaned.append(EvidenceItem(
            claim=claim.strip(),
            citations=tuple(clean_cites),
            reasoning=reasoning.strip(),
            searches=tuple(clean_searches),
        ))
    return cleaned


@dataclass(frozen=True)
class PassRecord:
    lens: str
    fingerprint: str
    verdict: str
    agent: str
    model: str | None = None
    effort: str | None = None
    origin: str = "local"
    checked_at: int = 0
    commit: str = ""
    verified_by: str = ""
    judge_model: str | None = None
    judge_effort: str | None = None
    strict: bool = False
    no_warnings: bool = False

    @classmethod
    def from_json(cls, data: object) -> PassRecord | None:
        if not isinstance(data, dict):
            return None
        fp, verdict, agent = data.get("fingerprint"), data.get("verdict"), data.get("agent")
        if not (isinstance(fp, str) and isinstance(verdict, str) and isinstance(agent, str)):
            return None
        lens = opt_str(data, "lens", "")
        model = opt_str(data, "model")
        effort = opt_str(data, "effort")
        origin = opt_str(data, "origin", "local")
        judge_model = opt_str(data, "judge_model")
        judge_effort = opt_str(data, "judge_effort")
        if JSON_BAD in (lens, model, effort, origin, judge_model, judge_effort):
            return None
        strict = data.get("strict", False)
        no_warnings = data.get("no_warnings", False)
        if not isinstance(strict, bool) or not isinstance(no_warnings, bool):
            return None
        return cls(
            lens=lens or "",
            fingerprint=fp,
            verdict=verdict,
            agent=agent,
            model=model or None,
            effort=effort or None,
            origin=origin,
            checked_at=int_or(data, "checked_at", 0),
            commit=str_or(data, "commit")[:12],
            verified_by=str_or(data, "verified_by"),
            judge_model=judge_model or None,
            judge_effort=judge_effort or None,
            strict=strict,
            no_warnings=no_warnings,
        )

    def to_json(self) -> dict[str, Any]:
        rec: dict[str, Any] = {
            "lens": self.lens,
            "fingerprint": self.fingerprint,
            "verdict": self.verdict,
            "agent": self.agent,
            "model": self.model or None,
            "effort": self.effort or None,
            "origin": self.origin,
            "checked_at": self.checked_at,
        }
        if self.commit:
            rec["commit"] = self.commit[:12]
        if self.verified_by:
            rec["verified_by"] = self.verified_by
        if self.verified_by == "witness":
            rec["judge_model"] = self.judge_model or None
            rec["judge_effort"] = self.judge_effort or None
        if self.strict:
            rec["strict"] = True
        if self.no_warnings:
            rec["no_warnings"] = True
        return rec

    def matches_config(self, fp: str, agent: str, model: str | None, *,
                       effort: str | None = None, require_ci: bool = False,
                       judge_model: str | None = None, judge_effort: str | None = None) -> bool:
        if self.fingerprint != fp or self.agent != agent:
            return False
        if (self.model or None) != (model or None) or (self.effort or None) != (effort or None):
            return False
        if require_ci and self.verified_by == "witness":
            if (self.judge_model or None) != (judge_model or None):
                return False
            if (self.judge_effort or None) != (judge_effort or None):
                return False
        return True

    def matches(self, fp: str, agent: str, model: str | None, *,
                effort: str | None = None, require_ci: bool = False,
                judge_model: str | None = None, judge_effort: str | None = None,
                require_strict: bool = False, require_no_warnings: bool = False,
                require_witness_audit: bool = False) -> bool:
        if self.verdict != "pass" or (require_ci and self.origin != "ci"):
            return False
        if require_strict and not self.strict:
            return False
        if require_no_warnings and not self.no_warnings:
            return False
        if require_witness_audit:
            if self.verified_by != "witness":
                return False
            if (self.judge_model or None) != (judge_model or None):
                return False
            if (self.judge_effort or None) != (judge_effort or None):
                return False
        return self.matches_config(
            fp, agent, model, effort=effort, require_ci=require_ci,
            judge_model=judge_model, judge_effort=judge_effort,
        )


@dataclass(frozen=True)
class WitnessRecord:
    lens: str
    fingerprint: str
    verdict: str
    agent: str
    model: str | None = None
    summary: str = ""
    evidence: tuple[EvidenceItem, ...] = ()
    checked_at: int = 0
    commit: str = ""

    @classmethod
    def from_json(cls, data: object) -> WitnessRecord | None:
        if not isinstance(data, dict):
            return None
        lens, fp = data.get("lens"), data.get("fingerprint")
        verdict, agent = data.get("verdict"), data.get("agent")
        if not (isinstance(lens, str) and isinstance(fp, str)
                and isinstance(verdict, str) and isinstance(agent, str)):
            return None
        model = opt_str(data, "model")
        summary = opt_str(data, "summary", "")
        evidence = sanitize_evidence(data.get("evidence"))
        if JSON_BAD in (model, summary) or not evidence:
            return None
        return cls(
            lens=lens,
            fingerprint=fp,
            verdict=verdict,
            agent=agent,
            model=model or None,
            summary=summary,
            evidence=tuple(evidence),
            checked_at=int_or(data, "checked_at", 0),
            commit=str_or(data, "commit")[:12],
        )

    def to_json(self) -> dict[str, Any]:
        rec: dict[str, Any] = {
            "lens": self.lens,
            "fingerprint": self.fingerprint,
            "verdict": self.verdict,
            "agent": self.agent,
            "model": self.model or None,
            "summary": self.summary,
            "evidence": [e.to_json() for e in self.evidence],
            "checked_at": self.checked_at,
        }
        if self.commit:
            rec["commit"] = self.commit[:12]
        return rec


def staleness(root: Path, text: str | None, scope, *, head: str | None = None) -> Staleness:
    """How does a cache relate to the code being checked (HEAD + working tree, or ``head``)?

    ``scope`` may be a ``Lens`` (matched by ``path`` or ``covers()``) or an
    iterable of repo-relative paths.
    status: current | behind | diverged | unknown-commit | no-commit
    changed: in-scope paths (and the lens) that differ between the cache's
    commit and now, including deletions, renames and untracked files.
    """
    commit = banner_commit(text)
    if not commit:
        return Staleness(commit=None, status="no-commit")
    full = git.run(root, "rev-parse", "-q", "--verify", commit + "^{commit}", check=False).strip()
    if not full:
        return Staleness(commit=commit, status="unknown-commit")
    target = git.run(root, "rev-parse", head or "HEAD").strip()
    if callable(getattr(scope, "covers", None)):
        def match(p: str) -> bool:
            return p == scope.path or scope.covers(p)
    else:
        wanted = set(scope)
        match = wanted.__contains__
    changed = tuple(sorted({
        p for ch in git.changes(root, full, head, merge_base=False) for p in ch.paths if match(p)
    }))
    if full == target:
        status, behind = "current", 0
    elif git.run_ok(root, "merge-base", "--is-ancestor", full, target):
        status = "behind"
        behind = int(git.run(root, "rev-list", "--count", f"{full}..{target}").strip())
    else:
        status, behind = "diverged", None
    return Staleness(commit=commit, status=status, behind=behind, changed=changed)


def describe_staleness(st: Staleness, max_files: int = 30) -> str:
    c = st.commit
    if st.status == "no-commit":
        return "The cache does not record which commit it describes; treat every detail as unverified."
    if st.status == "unknown-commit":
        return (f"The cache describes commit {c}, which is not available locally "
                "(unfetched or rewritten history); treat every detail as unverified.")
    if st.status == "current":
        head = f"The cache was computed at the current commit ({c})"
    elif st.status == "behind":
        head = f"The cache was computed at {c}, {st.behind} commit(s) behind HEAD"
    else:
        head = (f"The cache was computed at {c}, which is not an ancestor of HEAD "
                "(another branch, or history was rewritten)")
    changed = st.changed or ()
    if not changed:
        return head + "; no in-scope file or the lens has changed since."
    listing = ", ".join(f"`{p}`" for p in changed[:max_files])
    more = f" and {len(changed) - max_files} more" if len(changed) > max_files else ""
    return (head + f". Changed since then (lens and in-scope files, incl. uncommitted): "
            f"{listing}{more}. Locations in those files are the most likely to be stale.")


# --------------------------------------------------------------------------- #
# Reading (what an agent sees)
# --------------------------------------------------------------------------- #


def lookup(root: Path, path: str, branch: str | None, base: str) -> tuple[str, str] | None:
    """Return (text, source ref) for one cache file: the branch's cache (local
    writes vs. fetched, newest wins), else the base branch's (same rule)."""
    def get(ref):
        text = read_file(root, ref, path)
        return (text, ref) if text is not None else None

    for b in ([branch] if branch else []) + ([base] if base != branch else []):
        hit = _prefer(root, get(LOCAL_NS + b), get(ORIGIN_NS + b))
        if hit:
            return hit
    return None


def _lookup_json(root: Path, path: str, branch: str | None, base: str) -> list[tuple[dict[str, Any], str]]:
    """Return parsed JSON objects for ``path`` across branch and base refs
    (local and fetched, ordered by preference)."""
    out: list[tuple[dict[str, Any], str]] = []
    for b in ([branch] if branch else []) + ([base] if base != branch else []):
        items: list[tuple[str, dict[str, Any], str]] = []
        for ref in (LOCAL_NS + b, ORIGIN_NS + b):
            text = read_file(root, ref, path)
            if text is None:
                continue
            try:
                data = json.loads(text)
            except json.JSONDecodeError:
                continue
            if isinstance(data, dict):
                items.append((text, data, ref))
        if len(items) == 2 and strictly_older(root, items[0][0], items[1][0]):
            items.reverse()
        out.extend((data, ref) for _, data, ref in items)
    return out


def _lookup_records(root: Path, path: str, branch: str | None, base: str, parser) -> list[tuple[Any, str]]:
    out = []
    for data, ref in _lookup_json(root, path, branch, base):
        rec = parser(data)
        if rec is not None:
            out.append((rec, ref))
    return out


def lookup_passes(root: Path, path: str, branch: str | None, base: str) -> list[tuple[PassRecord, str]]:
    """Return parsed pass records for ``path`` across branch and base refs."""
    return _lookup_records(root, path, branch, base, PassRecord.from_json)


def lookup_witnesses(root: Path, path: str, branch: str | None, base: str) -> list[tuple[WitnessRecord, str]]:
    """Return parsed witness records for ``path`` across branch and base refs."""
    return _lookup_records(root, path, branch, base, WitnessRecord.from_json)


def write_local(root: Path, branch: str, files: dict[str, str], *,
                remove: set[str] | tuple[str, ...] = ()) -> str | None:
    """Record local (unpushed) cache writes for ``branch``."""
    ref = LOCAL_NS + branch
    old = ref_sha(root, ref)
    merged = snapshot_files(root, old)
    for k in remove:
        merged.pop(k, None)
    merged.update(files)
    if not merged:
        if old:
            git.run(root, "update-ref", "-d", ref)
        return None
    new = make_snapshot(root, merged, f"lensmd local cache for {branch}")
    git.run(root, "update-ref", ref, new, *([old] if old else []))
    return new


# --------------------------------------------------------------------------- #
# Remote operations
# --------------------------------------------------------------------------- #


NONINTERACTIVE = {
    "LC_ALL": "C",
    "GIT_TERMINAL_PROMPT": "0",
    "GCM_INTERACTIVE": "never",
    "GIT_ASKPASS": "",
    "SSH_ASKPASS_REQUIRE": "never",
    "GIT_SSH_COMMAND": "ssh -o BatchMode=yes",
}


def _noninteractive_env() -> dict[str, str]:
    env = {**os.environ, **NONINTERACTIVE}
    if "GIT_SSH_COMMAND" in os.environ:  # respect a user's own ssh command, still non-interactive
        user_ssh = os.environ["GIT_SSH_COMMAND"]
        env["GIT_SSH_COMMAND"] = user_ssh if "BatchMode=yes" in user_ssh else f"{user_ssh} -o BatchMode=yes"
    return env


def _git_remote(root: Path, op: str, *args: str, timeout: float | None = 60) -> str:
    """Run a non-interactive, time-limited remote git command, wrapping errors in CacheError."""
    try:
        return git.run(root, "-c", "core.askPass=", *args, env=_noninteractive_env(), timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise CacheError(f"{op} timed out after {timeout}s") from e
    except git.GitError as e:
        raise CacheError(f"{op} failed: {str(e).splitlines()[-1][:200]}") from e


def fetch(root: Path, remote: str = "origin", timeout: float | None = 60) -> None:
    """Refresh refs/lensmd/origin/* from the server. Never touches local writes,
    never prompts for credentials, and gives up after ``timeout`` seconds."""
    _git_remote(root, f"fetching lens caches from {remote!r}",
                "fetch", "-q", "--prune", "--no-tags", remote, FETCH_REFSPEC, timeout=timeout)


def is_setup(root: Path, remote: str = "origin") -> bool:
    return FETCH_REFSPEC in git.run(root, "config", "--get-all", f"remote.{remote}.fetch",
                                    check=False).split()


def setup(root: Path, remote: str = "origin") -> bool:
    """Make plain `git fetch` also fetch lens caches. Returns True if it changed config."""
    existing = git.run(root, "config", "--get-all", f"remote.{remote}.fetch", check=False).split()
    if FETCH_REFSPEC in existing:
        return False
    git.run(root, "config", "--add", f"remote.{remote}.fetch", FETCH_REFSPEC)
    return True


def remote_sha(root: Path, remote: str, branch: str, timeout: float | None = 60) -> str | None:
    out = _git_remote(root, f"ls-remote on {remote!r}",
                      "ls-remote", remote, REMOTE_NS + branch, timeout=timeout).split()
    return out[0] if out else None


def remote_branches(root: Path, remote: str, timeout: float | None = 60) -> set[str]:
    out = _git_remote(root, f"listing branches on {remote!r}",
                      "ls-remote", "--heads", remote, timeout=timeout)
    return {line.split("\t", 1)[1][len("refs/heads/"):] for line in out.splitlines() if "\t" in line}


def remote_cache_branches(root: Path, remote: str, timeout: float | None = 60) -> dict[str, str]:
    out = _git_remote(root, f"listing cache refs on {remote!r}",
                      "ls-remote", remote, REMOTE_NS + "*", timeout=timeout)
    refs = {}
    for line in out.splitlines():
        sha, ref = line.split("\t", 1)
        refs[ref[len(REMOTE_NS):]] = sha
    return refs


def _fetch_one(root: Path, remote: str, branch: str, sha: str, timeout: float | None = 60) -> None:
    _git_remote(root, f"fetching lens cache for {branch!r} from {remote!r}",
                "fetch", "-q", "--no-tags", remote, f"+{REMOTE_NS}{branch}:{ORIGIN_NS}{branch}",
                timeout=timeout)
    if ref_sha(root, ORIGIN_NS + branch) != sha:
        raise _RefMovedError("remote cache ref moved during fetch")


def update_remote(root: Path, remote: str, branch: str, apply, message: str,
                  retries: int = 6) -> str:
    """Compare-and-swap loop: ``apply(current_files) -> new_files`` against the
    server's snapshot for ``branch``. Returns 'unchanged', 'updated' or 'deleted'."""
    ref = REMOTE_NS + branch
    for attempt in range(retries):
        old = remote_sha(root, remote, branch)
        if old:
            try:
                _fetch_one(root, remote, branch, old)
            except _RefMovedError:
                time.sleep(min(2 ** attempt * 0.2, 5))
                continue  # moved between ls-remote and fetch: retry
        current = snapshot_files(root, old)
        new_files = apply(dict(current))
        if new_files == current:
            return "unchanged"
        lease = f"--force-with-lease={ref}:{old or ''}"
        if not new_files:
            proc_ok = _push(root, remote, lease, f":{ref}")
            outcome = "deleted"
        else:
            new = make_snapshot(root, new_files, message)
            proc_ok = _push(root, remote, lease, f"{new}:{ref}")
            outcome = "updated"
        if proc_ok:
            if outcome == "updated":
                git.run(root, "update-ref", ORIGIN_NS + branch, new)
            else:
                git.run(root, "update-ref", "-d", ORIGIN_NS + branch, check=False)
            return outcome
        time.sleep(min(2 ** attempt * 0.2, 5))  # lost a race: re-read and retry
    raise CacheError(f"could not update {ref} after {retries} attempts (concurrent writers?)")


def _push(root: Path, remote: str, lease: str, refspec: str, timeout: float | None = 60) -> bool:
    try:
        git.run(root, "-c", "core.askPass=", "push", "-q", "--no-verify", lease, remote, refspec,
                env=_noninteractive_env(), timeout=timeout)
        return True
    except subprocess.TimeoutExpired as e:
        raise CacheError(f"push to {refspec.split(':')[-1]} timed out after {timeout}s") from e
    except git.GitError as e:
        if "stale info" in str(e):  # lost a compare-and-swap race: retry
            return False
        raise CacheError(f"push to {refspec.split(':')[-1]} failed: {e}") from e


def _overlay_newer(root: Path, files: dict[str, str]):
    """Return an apply(cur) overlay that keeps every incoming file unless cur's copy is provably newer."""
    def apply(cur: dict[str, str]) -> dict[str, str]:
        keep = {k: v for k, v in files.items() if not strictly_older(root, v, cur.get(k))}
        return {**cur, **keep}
    return apply


def push_files(root: Path, remote: str, branch: str, files: dict[str, str]) -> str:
    """Overlay ``files`` onto the server snapshot for ``branch``. Ours wins,
    except where the server's copy is provably newer (never regress)."""
    for p in files:
        if not valid_snapshot_path(p):
            raise CacheError(f"refusing to push {p!r}")
    return update_remote(root, remote, branch, _overlay_newer(root, files), f"lensmd cache for {branch}")


def push_local(root: Path, remote: str, branch: str) -> str:
    """Publish local writes for ``branch``, then clear them if unchanged."""
    ref = LOCAL_NS + branch
    local_sha = ref_sha(root, ref)
    if not local_sha:
        return "nothing to push"
    files = snapshot_files(root, local_sha)
    if not files:
        return "nothing to push"
    result = push_files(root, remote, branch, files)
    git.run(root, "update-ref", "-d", ref, local_sha, check=False)
    return result


def _fetch_snapshot(root: Path, remote: str, branch: str, retries: int = 6) -> dict[str, str] | None:
    """Fetch the current remote snapshot for ``branch``, retrying if the ref moves mid-fetch."""
    for attempt in range(retries):
        sha = remote_sha(root, remote, branch)
        if not sha:
            return None
        try:
            _fetch_one(root, remote, branch, sha)
        except _RefMovedError:
            if attempt + 1 < retries:
                time.sleep(min(2 ** attempt * 0.2, 5))
            continue
        return snapshot_files(root, sha)
    raise CacheError(f"could not fetch {REMOTE_NS}{branch} after {retries} attempts (ref kept moving)")


def merge(root: Path, remote: str, src: str, dst: str) -> str:
    """PR merged: copy the PR branch's cache files over the base's (PR wins
    unless the base's copy is provably newer)."""
    if src == dst:
        raise CacheError("source and destination branch are the same")
    files = _fetch_snapshot(root, remote, src)
    if files is None:
        return "nothing to merge"
    return update_remote(root, remote, dst, _overlay_newer(root, files),
                         f"lensmd cache for {dst} (merged from {src})")


def drop(root: Path, remote: str, branch: str, protected: set[str], force: bool = False) -> str:
    """Delete a branch's cache ref. Refuses protected branches and live branches."""
    if branch in protected:
        raise CacheError(f"refusing to drop the cache of protected branch {branch!r}")
    if not force and branch in remote_branches(root, remote):
        return f"kept: branch {branch!r} still exists (gc removes it once the branch is gone)"
    return update_remote(root, remote, branch, lambda cur: {}, "")


def gc(root: Path, remote: str, base: str, live_cache_paths: set[str],
       dry_run: bool = False) -> list[str]:
    """Drop caches of branches that no longer exist; prune base entries for lenses
    that no longer exist."""
    actions = []
    branches = remote_branches(root, remote)
    for b in sorted(remote_cache_branches(root, remote)):
        if b != base and b not in branches:
            actions.append(f"drop cache of deleted branch {b}")
            if not dry_run:
                update_remote(root, remote, b, lambda cur: {}, "")

    pruned: list[str] = []

    def prune(cur):
        pruned[:] = sorted(set(cur) - live_cache_paths)  # reset on every retry
        return {k: v for k, v in cur.items() if k in live_cache_paths}

    if dry_run:
        cur = _fetch_snapshot(root, remote, base)
        if cur is not None:
            prune(cur)
    else:
        update_remote(root, remote, base, prune, f"lensmd cache for {base} (gc)")
    actions += [f"prune {base}: {p} (lens no longer exists)" for p in pruned]
    return actions
