"""Core model: discovering lenses, parsing them, and resolving their scope.

A lens is a Markdown file named ``<name>.lens.md``. It makes natural-language
claims about the code in its own folder. Its scope is a list of glob patterns
resolved *relative to the lens's folder*; a scope can never reach outside that
folder (no ``..``, no absolute paths, no symlink escapes).
"""

from __future__ import annotations

import functools
import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

# Single source of truth for the naming convention (see docs/naming.md).
LENS_SUFFIX = ".lens.md"
META_DIR = ".lenses"
CACHE_SUFFIX = ".cache.md"
PASS_SUFFIX = ".pass.json"
WITNESS_SUFFIX = ".witness.json"

DEFAULT_SCOPE = ("*",)  # files directly in the lens's folder
KNOWN_KEYS = {"title", "scope", "exclude"}
NAME_PATTERN = r"[a-z0-9][a-z0-9._-]*"
NAME_RE = re.compile(rf"^{NAME_PATTERN}\Z")


class LensError(Exception):
    """A lens file is malformed."""


# --------------------------------------------------------------------------- #
# Frontmatter (tiny YAML subset, so the tool stays dependency-free)
# --------------------------------------------------------------------------- #


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def _strip_comment(line: str) -> str:
    # Only strip comments that start a token (" #" or leading "#"), and not
    # inside quotes. Good enough for the frontmatter subset we accept.
    in_quote = None
    for i, ch in enumerate(line):
        if ch in "\"'":
            in_quote = None if in_quote == ch else (in_quote or ch)
        elif ch == "#" and in_quote is None and (i == 0 or line[i - 1].isspace()):
            return line[:i].rstrip()
    return line.rstrip()


def _split_inline_list(inner: str) -> list[str]:
    """Split a bracketed frontmatter list on commas outside quotes."""
    items: list[str] = []
    cur: list[str] = []
    in_quote: str | None = None
    closed_quote = False
    for ch in inner:
        if ch in "\"'" and in_quote is None and not closed_quote and not "".join(cur).strip():
            in_quote = ch
            cur.append(ch)
        elif ch == in_quote:
            in_quote = None
            closed_quote = True
            cur.append(ch)
        elif ch == "," and in_quote is None:
            items.append(_unquote("".join(cur)))
            cur = []
            closed_quote = False
        else:
            if closed_quote and not ch.isspace():
                raise LensError(f"unexpected character {ch!r} after closing quote in frontmatter list")
            cur.append(ch)
    if in_quote is not None:
        raise LensError("unclosed quote in frontmatter list")
    tail = "".join(cur).strip()
    if tail:
        items.append(_unquote(tail))
    return items


def parse_frontmatter(text: str) -> tuple[dict[str, str | list[str]], str]:
    """Split ``text`` into (frontmatter dict, body).

    Supported subset: ``key: value``, ``key: [a, b]`` and block lists::

        scope:
          - "*"
          - "sub/**"
    """
    if not text.startswith("---"):
        return {}, text
    lines = text.splitlines(keepends=True)
    if lines[0].strip() != "---":
        return {}, text
    end = next((i for i in range(1, len(lines)) if lines[i].strip() == "---"), None)
    if end is None:
        raise LensError("frontmatter starts with '---' but is never closed")

    data: dict[str, str | list[str]] = {}
    current_list_key: str | None = None
    for lineno, raw in enumerate(lines[1:end], start=2):
        line = _strip_comment(raw.rstrip("\n"))
        if not line.strip():
            continue
        stripped = line.strip()
        if stripped.startswith("- "):
            if current_list_key is None:
                raise LensError(f"line {lineno}: list item without a key")
            data[current_list_key].append(_unquote(stripped[2:]))
            continue
        if ":" not in line or line[0].isspace():
            raise LensError(f"line {lineno}: expected 'key: value', got {stripped!r}")
        key, _, value = line.partition(":")
        key, value = key.strip(), value.strip()
        current_list_key = None
        if value == "":
            data[key] = []
            current_list_key = key
        elif value.startswith("[") and value.endswith("]"):
            inner = value[1:-1].strip()
            data[key] = _split_inline_list(inner) if inner else []
        else:
            data[key] = _unquote(value)
    body = "".join(lines[end + 1 :])
    return data, body


# --------------------------------------------------------------------------- #
# Globs confined to a folder
# --------------------------------------------------------------------------- #


def validate_pattern(pattern: str) -> str | None:
    """Return an error message if ``pattern`` could escape the lens folder."""
    if not pattern:
        return "empty pattern"
    if "\\" in pattern:
        return f"{pattern!r}: use '/' as separator"
    if pattern.startswith("/") or re.match(r"^[A-Za-z]:", pattern):
        return f"{pattern!r}: absolute paths are not allowed (scope is relative to the lens folder)"
    parts = pattern.split("/")
    if any(p == ".." for p in parts):
        return f"{pattern!r}: '..' is not allowed (a lens can never look outside its folder)"
    if any(p == "." for p in parts):
        return f"{pattern!r}: '.' path segments are not allowed (patterns are already relative to the lens folder)"
    if any(p == "" for p in parts[:-1]) or pattern.endswith("/"):
        return f"{pattern!r}: empty path segment"
    return None


@functools.lru_cache(maxsize=None)
def glob_to_regex(pattern: str) -> re.Pattern:
    """Translate a folder-relative glob to a regex.

    ``*`` and ``?`` never cross ``/``; ``**`` as a whole segment matches zero or
    more segments. ``dir/`` style shorthands are expressed as ``dir/**``.
    """
    parts = pattern.split("/")
    out = []
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        if part == "**":
            out.append(".*" if last else "(?:[^/]+/)*")
            continue
        seg = ""
        for ch in part:
            if ch == "*":
                seg += "[^/]*"
            elif ch == "?":
                seg += "[^/]"
            else:
                seg += re.escape(ch)
        out.append(seg if last else seg + "/")
    return re.compile("^" + "".join(out) + r"\Z")


# --------------------------------------------------------------------------- #
# Lens
# --------------------------------------------------------------------------- #


@dataclass
class Lens:
    path: str  # repo-relative posix path of the .lens.md file
    title: str
    scope: tuple[str, ...]
    exclude: tuple[str, ...]
    body: str
    text: str
    warnings: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return PurePosixPath(self.path).name[: -len(LENS_SUFFIX)]

    @property
    def folder(self) -> str:
        parent = str(PurePosixPath(self.path).parent)
        return "" if parent == "." else parent

    @property
    def cache_path(self) -> str:
        return _join(self.folder, META_DIR, self.name + CACHE_SUFFIX)

    @property
    def pass_path(self) -> str:
        return _join(self.folder, META_DIR, self.name + PASS_SUFFIX)

    @property
    def witness_path(self) -> str:
        return _join(self.folder, META_DIR, self.name + WITNESS_SUFFIX)

    def relative(self, repo_path: str) -> str | None:
        """Path relative to the lens folder, or None if outside it."""
        if not repo_path or repo_path.startswith("/") or "\\" in repo_path:
            return None
        if any(p in ("", ".", "..") for p in repo_path.split("/")):
            return None
        if not self.folder:
            return repo_path
        prefix = self.folder + "/"
        return repo_path[len(prefix) :] if repo_path.startswith(prefix) else None

    def covers(self, repo_path: str) -> bool:
        """Is ``repo_path`` in this lens's scope? Works for deleted files too."""
        rel = self.relative(repo_path)
        if rel is None or is_lens_metadata(repo_path):
            return False
        if not any(glob_to_regex(p).match(rel) for p in self.scope):
            return False
        return not any(glob_to_regex(p).match(rel) for p in self.exclude)

    def scope_files(self, files: list[str]) -> list[str]:
        return [f for f in files if self.covers(f)]


def _join(*parts: str) -> str:
    return "/".join(p for p in parts if p)


def meta_path(lens_path: str, suffix: str) -> str | None:
    """Derive ``<folder>/.lenses/<name><suffix>`` from a lens path, or None if invalid."""
    if not lens_path.endswith(LENS_SUFFIX):
        return None
    p = PurePosixPath(lens_path)
    name = p.name[: -len(LENS_SUFFIX)]
    if not NAME_RE.match(name):
        return None
    parent = str(p.parent)
    return _join("" if parent == "." else parent, META_DIR, name + suffix)


JSON_BAD: Any = object()


def opt_str(data: dict[str, Any], key: str, default: str | None = None) -> Any:
    """Return string field or default if absent/None, else JSON_BAD."""
    v = data.get(key)
    if v is None:
        return default
    return v if isinstance(v, str) else JSON_BAD


def opt_int(data: dict[str, Any], key: str) -> Any:
    """Return int (non-bool) field or None if absent/None, else JSON_BAD."""
    v = data.get(key)
    if v is None:
        return None
    return v if isinstance(v, int) and not isinstance(v, bool) else JSON_BAD


def int_or(data: dict[str, Any], key: str, default: int = 0) -> int:
    v = data.get(key)
    return v if isinstance(v, int) and not isinstance(v, bool) else default


def str_or(data: dict[str, Any], key: str, default: str = "") -> str:
    v = data.get(key)
    return v if isinstance(v, str) else default


def is_lens_metadata(repo_path: str) -> bool:
    """Lens files and lens cache are never part of any lens's scope."""
    p = PurePosixPath(repo_path)
    return p.name.endswith(LENS_SUFFIX) or META_DIR in p.parts


def _as_tuple(value, key: str) -> tuple[str, ...]:
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise LensError(f"'{key}' must be a string or a list of strings")
    return tuple(value)


def parse_lens(repo_path: str, text: str) -> Lens:
    meta, body = parse_frontmatter(text)
    warnings = [f"unknown frontmatter key '{k}'" for k in meta if k not in KNOWN_KEYS]

    scope = meta.get("scope", list(DEFAULT_SCOPE))
    if scope == "recursive":  # convenience shorthand
        scope = ["**"]
    scope = _as_tuple(scope, "scope")
    exclude = _as_tuple(meta.get("exclude", []), "exclude")
    if not scope:
        raise LensError("'scope' is empty")
    for pattern in scope + exclude:
        err = validate_pattern(pattern)
        if err:
            raise LensError(err)

    name = PurePosixPath(repo_path).name[: -len(LENS_SUFFIX)]
    if not NAME_RE.match(name):
        raise LensError(f"lens name {name!r} must match {NAME_RE.pattern}")
    if not body.strip():
        raise LensError("lens has no body; a lens must make at least one claim")

    title = meta.get("title") or _first_heading(body) or name
    return Lens(repo_path, str(title), scope, exclude, body, text, warnings)


def _first_heading(body: str) -> str | None:
    for line in body.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return None


def load_lens(root: Path, repo_path: str) -> Lens:
    return parse_lens(repo_path, (root / repo_path).read_text(encoding="utf-8"))


def find_lens_paths(files: list[str]) -> list[str]:
    return sorted(f for f in files if f.endswith(LENS_SUFFIX))


def symlink_escapes(root: Path, lens: Lens, files: list[str]) -> list[str]:
    """Scoped files whose real location is outside the lens folder or scoped file set."""
    root_real = root.resolve()
    folder = (root / lens.folder).resolve()
    scoped = set(lens.scope_files(files))
    bad = []
    for f in sorted(scoped):
        real = (root / f).resolve()
        if folder != real and folder not in real.parents:
            bad.append(f)
            continue
        try:
            real_rel = real.relative_to(root_real).as_posix()
        except ValueError:
            bad.append(f)
            continue
        if real_rel not in scoped:
            bad.append(f)
    return bad


def fingerprint(root: Path, lens: Lens, files: list[str]) -> str:
    """Hash of the lens text plus every in-scope file (used for the local cache)."""
    h = hashlib.sha256()
    h.update(lens.text.encode())
    for f in sorted(lens.scope_files(files)):
        p = root / f
        h.update(b"\0" + f.encode() + b"\0")
        if p.is_file():
            h.update(hashlib.sha256(p.read_bytes()).digest())
    return h.hexdigest()
