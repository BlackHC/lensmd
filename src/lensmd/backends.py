"""Agent CLI backends (claude, codex, agy, cmd:), verdict JSON schemas, and usage accounting."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# --------------------------------------------------------------------------- #
# Verdict schemas (strict-mode compatible: everything required, no extras)
# --------------------------------------------------------------------------- #

FINDING_ITEM_SCHEMA = {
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
}

SEARCH_QUERY_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["pattern", "regex", "case_sensitive", "glob", "target", "context"],
    "properties": {
        "pattern": {"type": "string"},
        "regex": {"type": "boolean"},
        "case_sensitive": {"type": "boolean"},
        "glob": {"type": ["string", "null"]},
        "target": {"type": "string", "enum": ["scope", "diff_added"]},
        "context": {"type": "integer"},
    },
}

EVIDENCE_ITEM_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["claim", "citations", "searches", "reasoning"],
    "properties": {
        "claim": {"type": "string"},
        "citations": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["file", "start_line", "end_line"],
                "properties": {
                    "file": {"type": "string"},
                    "start_line": {"type": "integer"},
                    "end_line": {"type": "integer"},
                },
            },
        },
        "searches": {"type": "array", "items": SEARCH_QUERY_SCHEMA},
        "reasoning": {"type": "string"},
    },
}

VERDICT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "summary", "findings", "cache", "evidence"],
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "fail", "uncertain"]},
        "summary": {"type": "string"},
        "findings": {"type": "array", "items": FINDING_ITEM_SCHEMA},
        "cache": {"type": "string"},
        "evidence": {"type": "array", "items": EVIDENCE_ITEM_SCHEMA},
    },
}

WITNESS_VERDICT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "summary", "findings"],
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "fail", "escalate"]},
        "summary": {"type": "string"},
        "findings": {"type": "array", "items": FINDING_ITEM_SCHEMA},
    },
}


# --------------------------------------------------------------------------- #
# JSON extraction & usage accounting
# --------------------------------------------------------------------------- #


def extract_json(text: str) -> dict[str, Any] | None:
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


@dataclass(frozen=True)
class Usage:
    turns: int | None = None
    input_tokens: int | None = None
    cached_input_tokens: int | None = None
    cache_creation_tokens: int | None = None
    output_tokens: int | None = None
    thinking_tokens: int | None = None
    total_tokens: int | None = None
    cost_usd: float | None = None

    def __bool__(self) -> bool:
        return any(v is not None for v in (
            self.turns, self.input_tokens, self.cached_input_tokens,
            self.cache_creation_tokens, self.output_tokens,
            self.thinking_tokens, self.total_tokens, self.cost_usd,
        ))

    def to_json(self) -> dict[str, int | float]:
        out: dict[str, int | float] = {}
        for k in (
            "turns", "input_tokens", "cached_input_tokens",
            "cache_creation_tokens", "output_tokens",
            "thinking_tokens", "total_tokens", "cost_usd",
        ):
            v = getattr(self, k)
            if v is not None:
                out[k] = v
        return out


def _int(val: object) -> int | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    return int(val)


def _float(val: object) -> float | None:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return None
    return float(val)


def _extract_claude_usage(stdout: str) -> Usage:
    try:
        envelope = json.loads(stdout)
    except json.JSONDecodeError:
        return Usage()
    if not isinstance(envelope, dict):
        return Usage()
    u = envelope.get("usage") if isinstance(envelope.get("usage"), dict) else {}
    cost = _float(envelope.get("total_cost_usd"))
    return Usage(
        turns=_int(envelope.get("num_turns")),
        input_tokens=_int(u.get("input_tokens")),
        cached_input_tokens=_int(u.get("cache_read_input_tokens")),
        cache_creation_tokens=_int(u.get("cache_creation_input_tokens")),
        output_tokens=_int(u.get("output_tokens")),
        cost_usd=round(cost, 6) if cost is not None else None,
    )


def _extract_agy_usage(stdout: str) -> Usage:
    payload = _extract_agy_result(stdout)
    if not isinstance(payload, dict):
        return Usage()
    u = payload.get("usage") if isinstance(payload.get("usage"), dict) else {}
    cached: int | None = None
    for key in ("cache_read_tokens", "cached_input_tokens", "cache_read_input_tokens"):
        cached = _int(u.get(key))
        if cached is not None:
            break
    cost = _float(payload.get("total_cost_usd"))
    return Usage(
        turns=_int(payload.get("num_turns")),
        input_tokens=_int(u.get("input_tokens")),
        cached_input_tokens=cached,
        output_tokens=_int(u.get("output_tokens")),
        thinking_tokens=_int(u.get("thinking_tokens")),
        total_tokens=_int(u.get("total_tokens")),
        cost_usd=round(cost, 6) if cost is not None else None,
    )


def extract_usage(agent: str, raw: str) -> Usage:
    """Extract normalized token/turn/cost usage from a backend's raw output."""
    if not raw:
        return Usage()
    stdout = raw.split("\n[stderr]\n", 1)[0]
    if agent == "claude":
        return _extract_claude_usage(stdout)
    if agent == "agy":
        return _extract_agy_usage(stdout)
    return Usage()


def _fmt_tok(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.2f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def format_usage(usage: Usage) -> str:
    """Render a normalized Usage record as a compact one-line summary."""
    if not usage:
        return ""
    parts: list[str] = []
    if usage.turns is not None:
        t = usage.turns
        parts.append(f"{t} turn" if t == 1 else f"{t} turns")
    in_tok = usage.input_tokens
    cached_tok = usage.cached_input_tokens
    cache_write = usage.cache_creation_tokens
    if in_tok is not None or cached_tok or cache_write:
        in_str = f"{_fmt_tok(in_tok or 0)} in"
        cache_bits: list[str] = []
        if cached_tok:
            cache_bits.append(f"{_fmt_tok(cached_tok)} cached")
        if cache_write:
            cache_bits.append(f"{_fmt_tok(cache_write)} cache-write")
        if cache_bits:
            in_str += f" ({', '.join(cache_bits)})"
        parts.append(in_str)
    out_tok = usage.output_tokens
    think_tok = usage.thinking_tokens
    if out_tok is not None:
        out_str = f"{_fmt_tok(out_tok)} out"
        if think_tok:
            out_str += f" ({_fmt_tok(think_tok)} think)"
        parts.append(out_str)
    if usage.cost_usd is not None:
        parts.append(f"${usage.cost_usd:.2f}")
    return ", ".join(parts)


def sum_usage(results: Sequence[Any]) -> Usage:
    """Aggregate numeric usage metrics across multiple Results (or Usage objects)."""
    usages = [r if isinstance(r, Usage) else r.usage for r in results]

    def add_int(attr: str) -> int | None:
        vals = [getattr(u, attr) for u in usages if getattr(u, attr) is not None]
        return sum(vals) if vals else None

    costs = [u.cost_usd for u in usages if u.cost_usd is not None]
    return Usage(
        turns=add_int("turns"),
        input_tokens=add_int("input_tokens"),
        cached_input_tokens=add_int("cached_input_tokens"),
        cache_creation_tokens=add_int("cache_creation_tokens"),
        output_tokens=add_int("output_tokens"),
        thinking_tokens=add_int("thinking_tokens"),
        total_tokens=add_int("total_tokens"),
        cost_usd=round(sum(costs), 6) if costs else None,
    )


# --------------------------------------------------------------------------- #
# Agent backends
# --------------------------------------------------------------------------- #


class AgentError(Exception):
    """Structured failure reported by an agent backend (preserves raw output)."""

    def __init__(self, message: str, raw: str = ""):
        super().__init__(message)
        self.raw = raw


# No Bash at all: even "read-only" git subcommands accept --output=<file>.
# The diff is already in the prompt, so file reads and search are enough.
READ_ONLY_TOOLS = ["Read", "Grep", "Glob"]
EFFORT_AGENTS = {"claude", "agy"}
TOOL_FREE_AGENTS = {"claude", "agy"}


def run_claude(root: Path, prompt: str, model: str | None, timeout: int, *,
               schema: dict[str, Any] = VERDICT_SCHEMA, no_tools: bool = False,
               effort: str | None = None) -> tuple[dict[str, Any] | None, str]:
    cmd = [
        "claude", "-p",
        "--output-format", "json",
        "--json-schema", json.dumps(schema),
    ]
    if no_tools:
        cmd += ["--tools", ""]
    else:
        cmd += ["--tools", ",".join(READ_ONLY_TOOLS), "--allowedTools", *READ_ONLY_TOOLS]
    cmd += [
        "--permission-mode", "dontAsk",
        # The checked-out code may be untrusted (a PR): never load its project
        # settings (hooks, plugins) or MCP servers.
        "--setting-sources", "user",
        "--strict-mcp-config",
    ]
    if model:
        cmd += ["--model", model]
    if effort:
        cmd += ["--effort", effort]
    proc = subprocess.run(cmd, cwd=root, input=prompt, capture_output=True,
                          text=True, timeout=timeout)
    raw = proc.stdout + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")
    try:
        envelope = json.loads(proc.stdout)
    except json.JSONDecodeError:
        if proc.returncode != 0:
            raise AgentError(f"claude exited with status {proc.returncode}", raw=raw)
        return extract_json(proc.stdout), raw
    if isinstance(envelope, dict):
        if envelope.get("is_error"):
            raise AgentError(f"claude error: {envelope.get('result') or 'unknown error'}", raw=raw)
        if proc.returncode != 0:
            raise AgentError(f"claude exited with status {proc.returncode}", raw=raw)
        if isinstance(envelope.get("structured_output"), dict):
            return envelope["structured_output"], raw
        if isinstance(envelope.get("result"), str):
            return extract_json(envelope["result"]), raw
    elif proc.returncode != 0:
        raise AgentError(f"claude exited with status {proc.returncode}", raw=raw)
    return None, raw


def run_codex(root: Path, prompt: str, model: str | None, timeout: int, *,
              schema: dict[str, Any] = VERDICT_SCHEMA) -> tuple[dict[str, Any] | None, str]:
    with tempfile.TemporaryDirectory() as tmp:
        schema_path = Path(tmp, "schema.json")
        schema_path.write_text(json.dumps(schema))
        last = Path(tmp, "last.txt")
        cmd = ["codex", "exec", "--sandbox", "read-only", "--skip-git-repo-check",
               "--output-schema", str(schema_path), "-o", str(last)]
        if model:
            cmd += ["-m", model]
        cmd.append("-")
        proc = subprocess.run(cmd, cwd=root, input=prompt, capture_output=True,
                              text=True, timeout=timeout)
        out = last.read_text() if last.exists() else ""
    raw = out + "\n[stdout]\n" + proc.stdout[-4000:] + "\n[stderr]\n" + proc.stderr[-4000:]
    if proc.returncode != 0:
        return None, raw
    return extract_json(out), raw


# Session-only settings override for Antigravity CLI (`agy --settings <file>`).
# Deny rules take strict precedence over Ask/Allow in every mode. Workspace
# file reads remain allowed by default; writes, shell, MCP, web and .git reads
# are denied (`.git` otherwise falls into agy's implicit ask bucket, which in
# headless mode aborts the turn with an empty response).
AGY_BASE_DENY: tuple[str, ...] = (
    "write_file(*)",
    "command(*)",
    "mcp(*)",
    "read_url(*)",
    "execute_url(*)",
    "read_file(.git)",
)


@dataclass(frozen=True)
class AgyPermissions:
    allow: tuple[str, ...] = ()
    ask: tuple[str, ...] = ()
    deny: tuple[str, ...] = AGY_BASE_DENY

    def to_json(self) -> dict[str, list[str]]:
        return {"allow": list(self.allow), "ask": list(self.ask), "deny": list(self.deny)}


@dataclass(frozen=True)
class AgySettings:
    agent_mode: str = ""
    tool_permission: str = "request-review"
    allow_non_workspace_access: bool = False
    permissions: AgyPermissions = field(default_factory=AgyPermissions)

    def to_json(self) -> dict[str, Any]:
        return {
            "agentMode": self.agent_mode,
            "toolPermission": self.tool_permission,
            "allowNonWorkspaceAccess": self.allow_non_workspace_access,
            "permissions": self.permissions.to_json(),
        }


AGY_SETTINGS = AgySettings()


def _agy_settings(root: Path, *, no_tools: bool = False) -> AgySettings:
    """Build per-repo `agy --settings` with relative and absolute `.git` denies
    (and deny `read_file(*)` as well when ``no_tools=True``)."""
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
                gd = (root / gd).resolve() if not gd.is_absolute() else gd.resolve()
                extra_paths.append(gd)
    for p in extra_paths:
        rule = f"read_file({p.as_posix()})"
        if rule not in deny:
            deny.append(rule)
    if no_tools:
        deny.append("read_file(*)")
    return AgySettings(
        agent_mode=AGY_SETTINGS.agent_mode,
        tool_permission=AGY_SETTINGS.tool_permission,
        allow_non_workspace_access=AGY_SETTINGS.allow_non_workspace_access,
        permissions=AgyPermissions(deny=tuple(deny)),
    )


def _extract_agy_result(stdout: str) -> dict[str, Any] | None:
    """Return the terminal result payload from `agy` stream-json or json output."""
    result_payload: dict[str, Any] | None = None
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


def _format_denied_actions(denied: list[Any]) -> str:
    parts = []
    for item in denied:
        if isinstance(item, dict):
            action = item.get("action") or item.get("tool") or "tool"
            target = item.get("target") or item.get("path") or ""
            parts.append(f"{action}({target})" if target else str(action))
        else:
            parts.append(str(item))
    return ", ".join(parts)


def _verdict_from_agy_result(result_payload: dict[str, Any]) -> dict[str, Any] | None:
    if result_payload.get("status") != "SUCCESS":
        return None
    if isinstance(result_payload.get("structured_output"), dict):
        return result_payload["structured_output"]
    if isinstance(result_payload.get("response"), str):
        return extract_json(result_payload["response"])
    return None


def _parse_agy_stream(stdout: str) -> dict[str, Any] | None:
    """Extract the verdict object from `agy --output-format stream-json` (or `json`)."""
    result_payload = _extract_agy_result(stdout)
    if result_payload is None:
        return extract_json(stdout)
    return _verdict_from_agy_result(result_payload)


def run_agy(root: Path, prompt: str, model: str | None, timeout: int, *,
            schema: dict[str, Any] = VERDICT_SCHEMA, no_tools: bool = False,
            effort: str | None = None) -> tuple[dict[str, Any] | None, str]:
    with tempfile.TemporaryDirectory() as tmp:
        schema_path = Path(tmp, "schema.json")
        schema_path.write_text(json.dumps(schema))
        settings = Path(tmp, "settings.json")
        settings.write_text(json.dumps(_agy_settings(root, no_tools=no_tools).to_json()))
        cmd = [
            "agy",
            "--input-format", "stream-json",
            "--output-format", "stream-json",
            "--json-schema", str(schema_path),
            "--settings", str(settings),
        ]
        if no_tools:
            cmd += ["--disable-slash-commands"]
        eff = effort or ("low" if no_tools else None)
        if eff:
            cmd += ["--effort", eff]
        if model:
            cmd += ["--model", model]
        payload = json.dumps({"event": "user", "message": {"content": prompt}}) + "\n"
        proc = subprocess.run(cmd, cwd=root, input=payload, capture_output=True,
                              text=True, timeout=timeout)
    raw = proc.stdout + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")
    result_payload = _extract_agy_result(proc.stdout)
    if result_payload is not None:
        status = result_payload.get("status")
        err = result_payload.get("error") or ""
        if status != "SUCCESS":
            msg = f"agy returned status={status}" + (f": {err}" if err else "")
            raise AgentError(msg, raw=raw)
        if proc.returncode != 0:
            msg = f"agy exited with status {proc.returncode}" + (f": {err}" if err else "")
            raise AgentError(msg, raw=raw)
        obj = _verdict_from_agy_result(result_payload)
        if obj is not None:
            return obj, raw
        denied = result_payload.get("denied_actions")
        if isinstance(denied, list) and denied:
            raise AgentError(
                f"agy produced no output after headless permission denial: {_format_denied_actions(denied)}",
                raw=raw,
            )
        if err:
            raise AgentError(f"agy error: {err}", raw=raw)
        return None, raw
    if proc.returncode != 0:
        raise AgentError(f"agy exited with status {proc.returncode}", raw=raw)
    return extract_json(proc.stdout), raw


def run_command(command: str):
    """Generic backend: prompt on stdin, answer (containing the JSON) on stdout.
    Use for Copilot CLI or any other agent, e.g. --agent 'cmd:copilot -p -'.
    When ``model`` is specified, it is forwarded via ``LENS_MODEL`` in the environment.
    UNSANDBOXED: the command runs with your permissions; sandbox it yourself."""
    def runner(root: Path, prompt: str, model: str | None, timeout: int):
        env = {**os.environ, "LENS_MODEL": model} if model else None
        proc = subprocess.run(shlex.split(command), cwd=root, input=prompt,
                              capture_output=True, text=True, env=env, timeout=timeout)
        raw = proc.stdout + "\n[stderr]\n" + proc.stderr
        if proc.returncode != 0:
            return None, raw
        return extract_json(proc.stdout), raw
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
