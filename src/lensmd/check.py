"""Which lenses does a change touch, and how do we ask an agent to verify them?"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import git
from .core import LENS_SUFFIX, Lens, is_lens_metadata

MAX_DIFF_CHARS = 60_000
MAX_SCOPE_LIST = 400

# --------------------------------------------------------------------------- #
# Selecting lenses from a diff (both directions)
# --------------------------------------------------------------------------- #


@dataclass
class Affected:
    lens: Lens
    lens_changed: bool = False
    changed_files: list[str] = field(default_factory=list)  # in-scope code paths

    @property
    def reasons(self) -> list[str]:
        r = []
        if self.lens_changed:
            r.append("lens changed: verify all in-scope code against it")
        if self.changed_files:
            r.append(f"{len(self.changed_files)} in-scope file(s) changed")
        return r


def affected_lenses(lenses: list[Lens], changes: list[git.Change]) -> list[Affected]:
    result = []
    for lens in lenses:
        a = Affected(lens)
        for ch in changes:
            if lens.path in ch.paths:
                a.lens_changed = True
            for p in ch.paths:
                if lens.covers(p) and p not in a.changed_files:
                    a.changed_files.append(p)
        if a.lens_changed or a.changed_files:
            result.append(a)
    return result


def deleted_lenses(changes: list[git.Change]) -> list[str]:
    return [c.path for c in changes if c.status == "D" and c.path.endswith(LENS_SUFFIX)]


def uncovered_changes(lenses: list[Lens], changes: list[git.Change]) -> list[str]:
    """Changed code that no lens covers (informational)."""
    out = []
    for ch in changes:
        if is_lens_metadata(ch.path):
            continue
        if not any(lens.covers(ch.path) for lens in lenses):
            out.append(ch.path)
    return out


# --------------------------------------------------------------------------- #
# Verdict schema (strict-mode compatible: everything required, no extras)
# --------------------------------------------------------------------------- #

VERDICT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "summary", "findings", "cache"],
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "fail", "uncertain"]},
        "summary": {"type": "string"},
        "findings": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["severity", "kind", "claim", "file", "line", "explanation", "suggestion"],
                "properties": {
                    "severity": {"type": "string", "enum": ["error", "warning"]},
                    "kind": {
                        "type": "string",
                        "enum": ["code-violates-lens", "drift", "lens-stale", "lens-ambiguous", "other"],
                    },
                    "claim": {"type": "string"},
                    "file": {"type": ["string", "null"]},
                    "line": {"type": ["integer", "null"]},
                    "explanation": {"type": "string"},
                    "suggestion": {"type": "string"},
                },
            },
        },
        "cache": {"type": "string"},
    },
}

# --------------------------------------------------------------------------- #
# Prompt
# --------------------------------------------------------------------------- #

PROMPT_TEMPLATE = """\
You are verifying a LENS: a Markdown file of natural-language claims that live
next to the code they describe. Lenses are checked claims, not generated specs:
the code is the source of truth for behaviour, the lens is the source of truth
for intent. Your job is to find disagreements between them so a human can
resolve each one deliberately.

You are running READ-ONLY. Do not modify files, and do not read inside `.git/`.
Use your tools to read and search the in-scope files; the relevant diff is
included below.

## The lens

Path: `{lens_path}`
Scope (relative to `{folder_display}`): include {scope}, exclude {exclude}.
Only files inside the lens's own folder can ever be in scope.

<lens>
{lens_text}
</lens>

## Why this lens is being checked

{reasons}

## What to verify

{instructions}

Finding kinds (quote the claim in each finding):
- `code-violates-lens`: code contradicts a claim that THIS change added or
  edited in the lens. The lens edit is the new intent; the code must catch up.
- `drift`: code and an (unchanged) claim disagree about behaviour. You cannot
  know whether the code is a bug or the rule changed on purpose, so do not
  guess: in `suggestion`, give both resolutions (fix the code / update the
  lens). A human decides.
- `lens-stale`: the lens refers to something that no longer exists or was
  renamed (a function, file, constant, config key). Purely referential.
- `lens-ambiguous`: a claim is too vague to check; suggest a sharper wording.
Use severity `error` for code-violates-lens, drift and lens-stale; `warning`
for ambiguity or risk.
Verdict: `pass` if no errors; `fail` if any error; `uncertain` only if you could
not inspect what you needed. Point to file and line wherever you can.

Claims that are out of the lens's scope, or about things you cannot check
statically, are not failures; mention them in the summary at most.

## Lens cache

Below is the cache a previous verification left for this lens. It contains
HINTS that may be stale: re-verify anything you rely on against the actual code.
It is never a source of claims; only the lens is. It describes the code at a
specific commit; the line before it says how that commit relates to the code you
are checking and which files changed since. Distrust details about those files
most, and say in the new cache which commit-specific facts you re-verified.
{cache_block}

In the `cache` field, return the full replacement cache (Markdown, under ~60
lines, without the generated banner): a map of where each claim is implemented
(file:symbol), tricky spots, and how to check each claim quickly next time. No
verdicts and no new claims.

## In-scope files ({n_scope})

{scope_files}

## Diff ({diff_desc})

```diff
{diff}
```

Respond with ONLY a JSON object matching this schema, no prose around it:

{schema}
"""

INSTR_LENS_CHANGED = """\
The lens itself changed. Verify that ALL in-scope code satisfies the lens as it
now reads, paying most attention to claims that were added or edited in the
diff. If code no longer matches an added or edited claim, that is
`code-violates-lens`. Disagreements with claims the diff did not touch are
`drift`."""

INSTR_CODE_CHANGED = """\
In-scope code changed. Verify that (1) the changed code does not violate any
claim in the lens (`drift`), and (2) the lens does not now refer to things the
change removed or renamed (`lens-stale`). Unchanged in-scope code only needs
to be read as far as the claims require."""

INSTR_FULL = """\
No diff: audit the whole lens. Verify every claim against all in-scope code."""


CACHE_BANNER = (
    "<!-- lensmd cache for {lens} @ {commit}: agent-generated hints, rewritten by "
    "`lensmd check`. Not a source of claims; edit the lens instead. -->\n\n"
)


def strip_banner(text: str) -> str:
    if text.startswith("<!-- lensmd cache"):
        text = text.split("-->", 1)[1].lstrip("\n")
    return text


def render_cache(lens: Lens, body: str, commit: str) -> str:
    return CACHE_BANNER.format(lens=lens.path, commit=commit[:12]) + strip_banner(body.strip()) + "\n"


from .cache import banner_commit, describe_staleness, staleness  # noqa: E402,F401


def build_prompt(root: Path, a: Affected | None, lens: Lens, files: list[str],
                 base: str | None, head: str | None,
                 cache: tuple[str, str] | None = None) -> str:
    """``cache`` is (text, source) from cache.lookup(), or None."""
    scoped = lens.scope_files(files)
    if a is None:
        reasons, instructions = "Full audit requested.", INSTR_FULL
        diff, diff_desc = "", "none"
    else:
        reasons = "\n".join(f"- {r}" for r in a.reasons)
        parts = []
        if a.lens_changed:
            parts.append(INSTR_LENS_CHANGED)
        if a.changed_files:
            parts.append(INSTR_CODE_CHANGED)
        instructions = "\n\n".join(parts)
        diff_paths = ([lens.path] if a.lens_changed else []) + a.changed_files
        diff = git.diff(root, base or "HEAD", head, diff_paths)
        diff_desc = f"{base[:12] if base else 'HEAD'}...{head[:12] if head else 'working tree'}"
        if len(diff) > MAX_DIFF_CHARS:
            diff = diff[:MAX_DIFF_CHARS] + "\n... [diff truncated; read the files for the rest]"
            diff_desc += ", truncated"

    if cache:
        text, source = cache
        st = staleness(root, text, lens)
        cache_block = (f"\n{describe_staleness(st)}\n\n"
                       f"<cache source=\"{source}\" computed-at-commit=\"{st['commit'] or 'unknown'}\" "
                       f"freshness=\"{st['status']}\">\n"
                       f"{strip_banner(text).rstrip()}\n</cache>")
    else:
        cache_block = "\n(no cache yet)"

    listing = "\n".join(f"- {f}" for f in scoped[:MAX_SCOPE_LIST])
    if len(scoped) > MAX_SCOPE_LIST:
        listing += f"\n- ... and {len(scoped) - MAX_SCOPE_LIST} more"

    return PROMPT_TEMPLATE.format(
        lens_path=lens.path,
        folder_display=lens.folder or "repository root",
        scope=", ".join(f"`{p}`" for p in lens.scope),
        exclude=", ".join(f"`{p}`" for p in lens.exclude) or "nothing",
        lens_text=lens.text.strip(),
        reasons=reasons,
        instructions=instructions,
        cache_block=cache_block,
        n_scope=len(scoped),
        scope_files=listing or "(none)",
        diff_desc=diff_desc,
        diff=diff.strip() or "(no diff)",
        schema=json.dumps(VERDICT_SCHEMA, indent=1),
    )


# --------------------------------------------------------------------------- #
# Backends
# --------------------------------------------------------------------------- #


@dataclass
class Result:
    lens: str
    verdict: str  # pass | fail | uncertain | error
    summary: str
    findings: list = field(default_factory=list)
    cache: str = ""
    cache_path: str = ""
    raw: str = ""
    agent: str = ""
    model: str | None = None
    fingerprint: str = ""
    commit: str = ""
    cached: bool = False
    duration_s: float = 0.0
    usage: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if k != "raw"}


def extract_json(text: str) -> dict | None:
    """Find the verdict object in an agent's free-text answer."""
    text = text.strip()
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    for candidate in [text, *fenced, text[text.find("{"): text.rfind("}") + 1]]:
        try:
            obj = json.loads(candidate)
        except (json.JSONDecodeError, ValueError):
            continue
        if isinstance(obj, dict) and "verdict" in obj:
            return obj
    return None


def to_result(lens: Lens, obj: dict | None, raw: str) -> Result:
    """Fail closed: anything we can't parse is an error, never a pass."""
    if obj is None:
        return Result(lens.path, "error", "could not parse agent output", raw=raw)
    verdict = obj.get("verdict")
    findings = obj.get("findings") or []
    if verdict not in ("pass", "fail", "uncertain"):
        return Result(lens.path, "error", f"invalid verdict {verdict!r}", raw=raw)
    if not isinstance(findings, list) or not all(isinstance(f, dict) for f in findings):
        return Result(lens.path, "error", "malformed findings in agent output", raw=raw)
    if verdict == "pass" and any(f.get("severity") == "error" for f in findings):
        verdict = "fail"  # don't trust a pass that reports errors
    return Result(lens.path, verdict, obj.get("summary", ""), findings,
                  obj.get("cache", ""), raw=raw)


# No Bash at all: even "read-only" git subcommands accept --output=<file>.
# The diff is already in the prompt, so file reads and search are enough.
READ_ONLY_TOOLS = ["Read", "Grep", "Glob"]


def run_claude(root: Path, prompt: str, model: str | None, timeout: int) -> tuple[dict | None, str]:
    cmd = [
        "claude", "-p",
        "--output-format", "json",
        "--json-schema", json.dumps(VERDICT_SCHEMA),
        "--tools", ",".join(READ_ONLY_TOOLS),
        "--allowedTools", *READ_ONLY_TOOLS,
        "--permission-mode", "dontAsk",
        # The checked-out code may be untrusted (a PR): never load its project
        # settings (hooks, plugins) or MCP servers.
        "--setting-sources", "user",
        "--strict-mcp-config",
    ]
    if model:
        cmd += ["--model", model]
    proc = subprocess.run(cmd, cwd=root, input=prompt, capture_output=True,
                          text=True, timeout=timeout)
    raw = proc.stdout + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")
    try:
        envelope = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return extract_json(proc.stdout), raw
    if isinstance(envelope, dict):
        if isinstance(envelope.get("structured_output"), dict):
            return envelope["structured_output"], raw
        if isinstance(envelope.get("result"), str):
            return extract_json(envelope["result"]), raw
    return None, raw


def run_codex(root: Path, prompt: str, model: str | None, timeout: int) -> tuple[dict | None, str]:
    with tempfile.TemporaryDirectory() as tmp:
        schema = Path(tmp, "schema.json")
        schema.write_text(json.dumps(VERDICT_SCHEMA))
        last = Path(tmp, "last.txt")
        cmd = ["codex", "exec", "--sandbox", "read-only", "--skip-git-repo-check",
               "--output-schema", str(schema), "-o", str(last)]
        if model:
            cmd += ["-m", model]
        cmd.append("-")
        proc = subprocess.run(cmd, cwd=root, input=prompt, capture_output=True,
                              text=True, timeout=timeout)
        out = last.read_text() if last.exists() else ""
    raw = out + "\n[stdout]\n" + proc.stdout[-4000:] + "\n[stderr]\n" + proc.stderr[-4000:]
    return extract_json(out), raw


class AgentError(Exception):
    """Structured failure reported by an agent backend (preserves raw output)."""

    def __init__(self, message: str, raw: str = ""):
        super().__init__(message)
        self.raw = raw


# Session-only settings override for Antigravity CLI (`agy --settings <file>`).
# Deny rules take strict precedence over Ask/Allow in every mode. Workspace
# file reads remain allowed by default; writes, shell, MCP, web and .git reads
# are denied (`.git` otherwise falls into agy's implicit ask bucket, which in
# headless mode aborts the turn with an empty response).
AGY_BASE_DENY = [
    "write_file(*)",
    "command(*)",
    "mcp(*)",
    "read_url(*)",
    "execute_url(*)",
    "read_file(.git)",
]

AGY_SETTINGS = {
    "agentMode": "",
    "toolPermission": "request-review",
    "allowNonWorkspaceAccess": False,
    "permissions": {
        "allow": [],
        "ask": [],
        "deny": list(AGY_BASE_DENY),
    },
}


def _agy_settings(root: Path) -> dict:
    """Build per-repo `agy --settings` with relative and absolute `.git` denies."""
    deny = list(AGY_BASE_DENY)
    git_entry = root / ".git"
    extra_paths = [git_entry.resolve()]
    if git_entry.is_file():
        # Linked worktree or submodule pointer: `gitdir: <path>`
        try:
            first_line = git_entry.read_text(encoding="utf-8", errors="ignore").splitlines()[0]
        except (OSError, IndexError):
            first_line = ""
        if first_line.startswith("gitdir:"):
            target = first_line.split(":", 1)[1].strip()
            if target:
                gd = Path(target)
                if not gd.is_absolute():
                    gd = (root / gd).resolve()
                else:
                    gd = gd.resolve()
                extra_paths.append(gd)
    for p in extra_paths:
        rule = f"read_file({p.as_posix()})"
        if rule not in deny:
            deny.append(rule)
    return {
        "agentMode": AGY_SETTINGS["agentMode"],
        "toolPermission": AGY_SETTINGS["toolPermission"],
        "allowNonWorkspaceAccess": AGY_SETTINGS["allowNonWorkspaceAccess"],
        "permissions": {"allow": [], "ask": [], "deny": deny},
    }


def _extract_agy_result(stdout: str) -> dict | None:
    """Return the terminal result payload from `agy` stream-json or json output."""
    result_payload: dict | None = None
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(ev, dict):
            continue
        if ev.get("event") == "result" and isinstance(ev.get("result"), dict):
            result_payload = ev["result"]
        elif "status" in ev and ("structured_output" in ev or "response" in ev or "error" in ev):
            result_payload = ev
    return result_payload


def _format_denied_actions(denied: list) -> str:
    parts = []
    for item in denied:
        if isinstance(item, dict):
            action = item.get("action") or item.get("tool") or "tool"
            target = item.get("target") or item.get("path") or ""
            parts.append(f"{action}({target})" if target else str(action))
        else:
            parts.append(str(item))
    return ", ".join(parts)


def _parse_agy_stream(stdout: str) -> dict | None:
    """Extract the verdict object from `agy --output-format stream-json` (or `json`)."""
    result_payload = _extract_agy_result(stdout)
    if result_payload is None:
        return extract_json(stdout)
    if result_payload.get("status") not in (None, "SUCCESS"):
        return None
    if isinstance(result_payload.get("structured_output"), dict):
        return result_payload["structured_output"]
    if isinstance(result_payload.get("response"), str):
        return extract_json(result_payload["response"])
    return None


def run_agy(root: Path, prompt: str, model: str | None, timeout: int) -> tuple[dict | None, str]:
    with tempfile.TemporaryDirectory() as tmp:
        schema = Path(tmp, "schema.json")
        schema.write_text(json.dumps(VERDICT_SCHEMA))
        settings = Path(tmp, "settings.json")
        settings.write_text(json.dumps(_agy_settings(root)))
        cmd = [
            "agy",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--json-schema", str(schema),
            "--settings", str(settings),
        ]
        if model:
            cmd += ["--model", model]
        payload = json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"
        proc = subprocess.run(cmd, cwd=root, input=payload, capture_output=True,
                              text=True, timeout=timeout)
    raw = proc.stdout + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")
    obj = _parse_agy_stream(proc.stdout)
    if obj is not None:
        return obj, raw
    result_payload = _extract_agy_result(proc.stdout)
    if result_payload is not None:
        status = result_payload.get("status")
        err = result_payload.get("error") or ""
        if status not in (None, "SUCCESS"):
            msg = f"agy returned status={status}" + (f": {err}" if err else "")
            raise AgentError(msg, raw=raw)
        denied = result_payload.get("denied_actions")
        if isinstance(denied, list) and denied:
            raise AgentError(
                f"agy produced no output after headless permission denial: {_format_denied_actions(denied)}",
                raw=raw,
            )
        if err:
            raise AgentError(f"agy error: {err}", raw=raw)
    return None, raw


def run_command(command: str):
    """Generic backend: prompt on stdin, answer (containing the JSON) on stdout.
    Use for Copilot CLI or any other agent, e.g. --agent 'cmd:copilot -p -'.
    UNSANDBOXED: the command runs with your permissions; sandbox it yourself."""
    def runner(root: Path, prompt: str, model: str | None, timeout: int):
        proc = subprocess.run(shlex.split(command), cwd=root, input=prompt,
                              capture_output=True, text=True, timeout=timeout)
        return extract_json(proc.stdout), proc.stdout + "\n[stderr]\n" + proc.stderr
    return runner


def get_backend(name: str):
    if name.startswith("cmd:"):
        return run_command(name[4:])
    backends = {"claude": run_claude, "codex": run_codex, "agy": run_agy}
    if name not in backends:
        raise ValueError(f"unknown agent {name!r} (choose claude, codex, agy or cmd:<command>)")
    if not shutil.which(name):
        raise ValueError(f"'{name}' is not on PATH")
    return backends[name]


def detect_agent() -> str:
    env = os.environ.get("LENS_AGENT")
    if env:
        return env
    for name in ("claude", "codex", "agy"):
        if shutil.which(name):
            return name
    raise ValueError("no agent found: install claude, codex or agy, or pass --agent")


def _num(val, *, as_float: bool = False):
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val) if as_float else int(val)
    return None


def _extract_claude_usage(stdout: str) -> dict:
    try:
        envelope = json.loads(stdout)
    except json.JSONDecodeError:
        return {}
    if not isinstance(envelope, dict):
        return {}
    u = envelope.get("usage") if isinstance(envelope.get("usage"), dict) else {}
    out: dict = {}
    for src, dst in (
        ("input_tokens", "input_tokens"),
        ("cache_read_input_tokens", "cached_input_tokens"),
        ("cache_creation_input_tokens", "cache_creation_tokens"),
        ("output_tokens", "output_tokens"),
    ):
        v = _num(u.get(src))
        if v is not None:
            out[dst] = v
    turns = _num(envelope.get("num_turns"))
    if turns is not None:
        out["turns"] = turns
    cost = _num(envelope.get("total_cost_usd"), as_float=True)
    if cost is not None:
        out["cost_usd"] = round(cost, 6)
    return out


def _extract_agy_usage(stdout: str) -> dict:
    payload = _extract_agy_result(stdout)
    if not isinstance(payload, dict):
        return {}
    u = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    out: dict = {}
    inp = _num(u.get("input_tokens"))
    if inp is not None:
        out["input_tokens"] = inp
    for key in ("cache_read_tokens", "cached_input_tokens", "cache_read_input_tokens"):
        cached = _num(u.get(key))
        if cached is not None:
            out["cached_input_tokens"] = cached
            break
    for key in ("output_tokens", "thinking_tokens", "total_tokens"):
        v = _num(u.get(key))
        if v is not None:
            out[key] = v
    turns = _num(payload.get("num_turns"))
    if turns is not None:
        out["turns"] = turns
    cost = _num(payload.get("total_cost_usd"), as_float=True)
    if cost is not None:
        out["cost_usd"] = round(cost, 6)
    return out


def extract_usage(agent: str, raw: str) -> dict:
    """Extract normalized token/turn/cost usage from a backend's raw output."""
    if not raw:
        return {}
    stdout = raw.split("\n[stderr]\n", 1)[0]
    if agent == "claude":
        return _extract_claude_usage(stdout)
    if agent == "agy":
        return _extract_agy_usage(stdout)
    return {}


def _fmt_tok(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def format_usage(usage: dict) -> str:
    """Render a normalized usage dict as a compact one-line summary."""
    if not usage:
        return ""
    parts: list[str] = []
    if usage.get("turns") is not None:
        t = usage["turns"]
        parts.append(f"{t} turn" if t == 1 else f"{t} turns")
    in_tok = usage.get("input_tokens")
    cached_tok = usage.get("cached_input_tokens")
    if in_tok is not None or cached_tok:
        in_str = f"{_fmt_tok(in_tok or 0)} in"
        if cached_tok:
            in_str += f" ({_fmt_tok(cached_tok)} cached)"
        parts.append(in_str)
    out_tok = usage.get("output_tokens")
    think_tok = usage.get("thinking_tokens")
    if out_tok is not None:
        out_str = f"{_fmt_tok(out_tok)} out"
        if think_tok:
            out_str += f" ({_fmt_tok(think_tok)} think)"
        parts.append(out_str)
    if usage.get("cost_usd") is not None:
        parts.append(f"${usage['cost_usd']:.2f}")
    return ", ".join(parts)


def sum_usage(results: list[Result]) -> dict:
    """Aggregate numeric usage metrics across multiple Results."""
    total: dict = {}
    int_keys = ("turns", "input_tokens", "cached_input_tokens",
                "cache_creation_tokens", "output_tokens", "thinking_tokens", "total_tokens")
    for r in results:
        u = r.usage or {}
        for k in int_keys:
            v = _num(u.get(k))
            if v is not None:
                total[k] = total.get(k, 0) + v
        c = _num(u.get("cost_usd"), as_float=True)
        if c is not None:
            total["cost_usd"] = round(total.get("cost_usd", 0.0) + c, 6)
    return total


def verify(root: Path, lens: Lens, prompt: str, agent: str, model: str | None,
           timeout: int) -> Result:
    t0 = time.monotonic()
    try:
        obj, raw = get_backend(agent)(root, prompt, model, timeout)
    except subprocess.TimeoutExpired:
        r = Result(lens.path, "error", f"agent timed out after {timeout}s")
    except AgentError as e:
        r = Result(lens.path, "error", str(e), raw=e.raw)
    except (OSError, ValueError) as e:
        r = Result(lens.path, "error", str(e))
    else:
        r = to_result(lens, obj, raw)
    r.agent = agent
    r.model = model
    r.duration_s = round(time.monotonic() - t0, 2)
    r.usage = extract_usage(agent, r.raw)
    return r
