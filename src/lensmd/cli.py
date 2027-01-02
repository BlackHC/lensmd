"""`lens` command-line interface."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import __version__, cache as lcache, git
from .backends import EFFORT_AGENTS, TOOL_FREE_AGENTS, detect_agent, format_usage, sum_usage
from .cache import PassRecord, WitnessRecord, banner_commit, sanitize_evidence
from .check import (Affected, HydratedWitness, Result, affected_lenses, build_prompt,
                    build_witness_prompt, deleted_lenses, hydrate_witness, raw_diff, render_cache,
                    strip_banner, uncovered_changes, verify, verify_witness)
from .core import (CACHE_SUFFIX, LENS_SUFFIX, NAME_RE, PASS_SUFFIX, WITNESS_SUFFIX, Lens,
                   LensError, find_lens_paths, fingerprint, int_or, load_lens, meta_path,
                   parse_lens, str_or, symlink_escapes)

ICON = {"pass": "✅", "fail": "❌", "uncertain": "⚠️", "error": "💥", "cached": "♻️", "witness": "⚡"}
_SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")


def _agent_label(agent: str, model: str | None, effort: str | None = None) -> str:
    base = f"{agent}/{model}" if model else agent
    return f"{base} ({effort})" if effort else base


@dataclass(frozen=True)
class CheckConfig:
    agent: str
    model: str | None
    effort: str | None
    verify_witness: bool
    judge_model: str | None
    judge_effort: str | None
    strict: bool = False
    fail_on_warning: bool = False
    audit_witness: bool = False
    witness_retries: int = 0


@dataclass(frozen=True)
class ResolvedTargets:
    items: tuple[tuple[Lens, Affected | None], ...]
    base: str | None
    head: str | None
    files: list[str]
    deleted: tuple[str, ...]


@dataclass(frozen=True)
class PassHit:
    record: PassRecord
    source: str


@dataclass(frozen=True)
class WitnessHit:
    witness: WitnessRecord
    hydrated: HydratedWitness
    ref: str


# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #


class Ctx:
    def __init__(self, args):
        self.cwd = Path(args.C).resolve() if args.C else Path.cwd().resolve()
        self.root = git.repo_root(Path(args.C or "."))
        self.start_head = git.run(self.root, "rev-parse", "--verify", "-q", "HEAD", check=False).strip()
        self.files = git.list_files(self.root)
        self.errors: dict[str, str] = {}
        self.lenses: list[Lens] = []
        for p in find_lens_paths(self.files):
            if not (self.root / p).is_file():
                continue
            try:
                self.lenses.append(load_lens(self.root, p))
            except (LensError, UnicodeDecodeError) as e:
                self.errors[p] = str(e)

    def files_and_lenses_at(self, ref: str | None) -> tuple[list[str], list[Lens], dict[str, str]]:
        if ref is None:
            return self.files, self.lenses, self.errors
        files = git.list_files(self.root, ref=ref)
        errors: dict[str, str] = {}
        lenses: list[Lens] = []
        for p in find_lens_paths(files):
            try:
                lenses.append(parse_lens(p, git.read_blob(self.root, ref, p)))
            except (LensError, UnicodeDecodeError, git.GitError) as e:
                errors[p] = str(e)
        return files, lenses, errors

    def select(self, names: list[str]) -> list[Lens]:
        if not names:
            return self.lenses
        out = []
        for n in names:
            n = n.rstrip("/")
            hits = [l for l in self.lenses if n in (l.path, l.name)
                    or str((self.cwd / n).resolve()) == str((self.root / l.path).resolve())]
            if not hits:
                sys.exit(f"lens: no lens matches {n!r}")
            out += hits
        return out

    @property
    def branch(self) -> str | None:
        return lcache.current_branch(self.root)

    @property
    def base(self) -> str:
        return lcache.base_branch(self.root, self.remote)

    remote = "origin"

    def has_remote(self) -> bool:
        return bool(git.run(self.root, "remote", check=False).split()) and \
            self.remote in git.run(self.root, "remote").split()

    def fetch_caches(self) -> None:
        """Best effort: refresh remote caches without touching local writes."""
        if not self.has_remote():
            return
        try:
            lcache.fetch(self.root, self.remote, timeout=30)
        except Exception as e:  # offline, no auth, ...: caches are only hints
            print(f"note: could not fetch lens caches ({str(e).splitlines()[0][:120]})",
                  file=sys.stderr)

    def cache_for(self, lens: Lens) -> tuple[str, str] | None:
        return lcache.lookup(self.root, lens.cache_path, self.branch, self.base)

    def pass_entries_for(self, lens: Lens) -> list[tuple[PassRecord, str]]:
        return lcache.lookup_passes(self.root, lens.pass_path, self.branch, self.base)

    def witness_entries_for(self, lens: Lens) -> list[tuple[WitnessRecord, str]]:
        return lcache.lookup_witnesses(self.root, lens.witness_path, self.branch, self.base)

    def find_pass_hit(self, lens: Lens, local_cache: dict[str, PassRecord], fp: str,
                      cfg: CheckConfig) -> PassHit | None:
        cfg_kw = dict(
            effort=cfg.effort, require_ci=cfg.verify_witness,
            judge_model=cfg.judge_model, judge_effort=cfg.judge_effort,
        )
        match_kw = dict(
            **cfg_kw,
            require_strict=cfg.strict,
            require_no_warnings=cfg.fail_on_warning,
            require_witness_audit=(cfg.audit_witness and cfg.agent in TOOL_FREE_AGENTS),
        )
        hit = local_cache.get(lens.path)
        if hit is not None:
            if hit.matches(fp, cfg.agent, cfg.model, **match_kw):
                return PassHit(record=hit, source="local")
            if hit.verdict != "pass" and hit.matches_config(fp, cfg.agent, cfg.model, **cfg_kw):
                return None
        for rec, ref in self.pass_entries_for(lens):
            if rec.lens and rec.lens != lens.path:
                continue
            if rec.matches(fp, cfg.agent, cfg.model, **match_kw):
                return PassHit(record=rec, source=ref)
        return None

    def find_witness(self, lens: Lens, fp: str, files: list[str] | None = None, *,
                     a: Affected | None = None, base: str | None = None,
                     head: str | None = None, diff: str | None = None) -> WitnessHit | None:
        """Find a matching, repo-verified witness for ``lens`` at fingerprint ``fp``."""
        active_files = self.files if files is None else files
        loaded_diff = diff
        diff_computed = diff is not None
        for rec, ref in self.witness_entries_for(lens):
            if rec.fingerprint != fp:
                continue
            needs_diff = any(sq.target == "diff_added" for ev in rec.evidence for sq in ev.searches)
            if needs_diff and not diff_computed:
                loaded_diff = raw_diff(self.root, a, lens, base, head)
                diff_computed = True
            hydrated = hydrate_witness(self.root, lens, active_files, rec, diff=loaded_diff)
            if hydrated is not None:
                return WitnessHit(witness=rec, hydrated=hydrated, ref=ref)
        return None

    def pass_cache_path(self) -> Path:
        return git.git_dir(self.root) / "lensmd-pass-cache.json"

    def load_pass_cache(self) -> dict[str, PassRecord]:
        try:
            raw = json.loads(self.pass_cache_path().read_text())
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(raw, dict):
            return {}
        out: dict[str, PassRecord] = {}
        for k, v in raw.items():
            if not isinstance(k, str):
                continue
            rec = PassRecord.from_json(v)
            if rec is not None:
                out[k] = rec
        return out

    def save_pass_cache(self, cache: dict[str, PassRecord]) -> None:
        payload = {k: v.to_json() for k, v in cache.items()}
        self.pass_cache_path().write_text(json.dumps(payload, indent=1, sort_keys=True))


def resolve_range(ctx: Ctx, args) -> tuple[str, str | None]:
    base = args.base or git.default_base(ctx.root)
    return base, args.head


def add_range_args(p):
    p.add_argument("--base", help="base ref (default: merge-base with origin's default branch)")
    p.add_argument("--head", help="head ref (default: the working tree, incl. uncommitted changes)")


def gh_escape(s: str) -> str:
    return s.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


def gh_escape_prop(s: str) -> str:
    return gh_escape(s).replace(":", "%3A").replace(",", "%2C")


# --------------------------------------------------------------------------- #
# Commands
# --------------------------------------------------------------------------- #


def cmd_list(ctx: Ctx, args) -> int:
    if args.json:
        print(json.dumps([{
            "path": l.path, "name": l.name, "title": l.title, "scope": l.scope,
            "exclude": l.exclude, "cache": l.cache_path,
            "files": len(l.scope_files(ctx.files)),
        } for l in ctx.lenses], indent=1))
        return 0
    for l in ctx.lenses:
        n = len(l.scope_files(ctx.files))
        print(f"{l.path}  [{', '.join(l.scope)}]  {n} file(s)  — {l.title}")
    for p, e in ctx.errors.items():
        print(f"{p}  INVALID: {e}")
    if not ctx.lenses and not ctx.errors:
        print(f"no *{LENS_SUFFIX} files found")
    return 1 if ctx.errors else 0


def cmd_scope(ctx: Ctx, args) -> int:
    for l in ctx.select(args.lens):
        if len(args.lens) != 1:
            print(f"# {l.path}")
        for f in l.scope_files(ctx.files):
            print(f)
    return 0


def cmd_which(ctx: Ctx, args) -> int:
    """Which lenses cover a given file? (Useful for agents before editing.)"""
    root_real = ctx.root.resolve()
    for f in args.files:
        p = Path(f)
        full = p if p.is_absolute() else ctx.cwd / p
        norm = os.path.normpath(str(full))
        rel = os.path.relpath(norm, str(root_real)).replace(os.sep, "/")
        hits = [l.path for l in ctx.lenses if l.covers(rel)]
        print(f"{rel}: {', '.join(hits) if hits else '(no lens)'}")
    return 0


def cmd_lint(ctx: Ctx, args) -> int:
    problems = 0
    for p, e in ctx.errors.items():
        print(f"error: {p}: {e}")
        problems += 1
    for l in ctx.lenses:
        for w in l.warnings:
            print(f"warning: {l.path}: {w}")
        if not l.scope_files(ctx.files):
            print(f"warning: {l.path}: scope matches no files")
        for f in symlink_escapes(ctx.root, l, ctx.files):
            print(f"error: {l.path}: {f} is a symlink that resolves outside the lens folder or scope")
            problems += 1
    if not problems:
        print(f"ok: {len(ctx.lenses)} lens(es)")
    return 1 if problems else 0


def cmd_affected(ctx: Ctx, args) -> int:
    base, head = resolve_range(ctx, args)
    _, lenses, errors = ctx.files_and_lenses_at(head)
    if errors:
        for p, e in errors.items():
            print(f"error: {p}: {e}", file=sys.stderr)
        return 2
    changes = git.changes(ctx.root, base, head)
    aff = affected_lenses(lenses, changes)
    if args.json:
        print(json.dumps({
            "base": base, "head": head,
            "affected": [{"lens": a.lens.path, "lens_changed": a.lens_changed,
                          "changed_files": a.changed_files} for a in aff],
            "deleted_lenses": deleted_lenses(changes),
            "uncovered": uncovered_changes(lenses, changes),
        }, indent=1))
        return 0
    if not aff:
        print("no lenses affected")
    for a in aff:
        print(f"{a.lens.path}: {'; '.join(a.reasons)}")
        for f in a.changed_files:
            print(f"    {f}")
    for p in deleted_lenses(changes):
        print(f"{p}: deleted")
    if args.verbose:
        for f in uncovered_changes(lenses, changes):
            print(f"(no lens) {f}")
    return 0


def _resolve_targets(ctx: Ctx, args) -> ResolvedTargets | int:
    if args.all or args.lens:
        if ctx.errors:
            for p, e in ctx.errors.items():
                print(f"error: {p}: {e}", file=sys.stderr)
            return 2
        return ResolvedTargets(tuple((l, None) for l in ctx.select(args.lens)), None, None, ctx.files, ())
    base, head = resolve_range(ctx, args)
    head_sha: str | None = None
    if head:
        head_sha = git.run(ctx.root, "rev-parse", "--verify", f"{head}^{{commit}}").strip()
        cur_head = git.run(ctx.root, "rev-parse", "HEAD").strip()
        if head_sha != cur_head:
            print(f"error: --head {head!r} ({head_sha[:12]}) does not match checked-out HEAD "
                  f"({cur_head[:12]}); check out {head!r} first", file=sys.stderr)
            return 2
    files, lenses, errors = ctx.files_and_lenses_at(head)
    if errors:
        for p, e in errors.items():
            print(f"error: {p}: {e}", file=sys.stderr)
        return 2
    changes = git.changes(ctx.root, base, head)
    items = tuple((a.lens, a) for a in affected_lenses(lenses, changes))
    if head_sha and items:
        target_lenses = [l for l, _ in items]
        dirty_paths = [
            p for p in git.dirty_paths(ctx.root)
            if any(p == l.path or l.covers(p) for l in target_lenses)
        ]
        if dirty_paths:
            print(f"error: --head {head!r} was specified, but the working tree has uncommitted "
                  f"changes to targeted files: {_format_path_sample(dirty_paths)}", file=sys.stderr)
            return 2
    return ResolvedTargets(items, base, head, files, tuple(deleted_lenses(changes)))


def cmd_prompt(ctx: Ctx, args) -> int:
    resolved = _resolve_targets(ctx, args)
    if isinstance(resolved, int):
        return resolved
    strict = bool(getattr(args, "strict", False))
    for i, (lens, a) in enumerate(resolved.items):
        if i:
            print("\n" + "=" * 80 + "\n")
        print(build_prompt(ctx.root, a, lens, resolved.files, resolved.base, resolved.head,
                           ctx.cache_for(lens), strict=strict))
    return 0


def _result_icon(r: Result) -> str:
    if r.cached:
        return ICON["cached"]
    if r.verified_by == "witness" and r.verdict == "pass":
        return ICON["witness"]
    return ICON.get(r.verdict, "?")


def _summary_counts(results: list[Result]) -> tuple[int, int, int, float, str]:
    passed = sum(1 for r in results if r.verdict == "pass")
    n_cached = sum(1 for r in results if r.cached)
    n_witness = sum(1 for r in results if r.verified_by == "witness" and r.verdict == "pass")
    total_dt = sum(r.duration_s for r in results)
    usage_str = format_usage(sum_usage(results))
    return passed, n_cached, n_witness, total_dt, usage_str


def _apply_fail_on_warning(r: Result, cfg: CheckConfig) -> None:
    if cfg.fail_on_warning and r.verdict == "pass" and any(f.severity == "warning" for f in r.findings):
        r.verdict = "fail"
        r.summary = (r.summary + " " if r.summary else "") + "(failed due to --fail-on-warning)"


def _format_path_sample(paths: list[str], limit: int = 5) -> str:
    sample = ", ".join(paths[:limit])
    return f"{sample} (+{len(paths) - limit} more)" if len(paths) > limit else sample


def cmd_check(ctx: Ctx, args) -> int:
    resolved = _resolve_targets(ctx, args)
    if isinstance(resolved, int):
        return resolved
    dirty_paths = git.dirty_paths(ctx.root)
    if getattr(args, "clean", False) and dirty_paths:
        print(f"error: --clean requires a clean working tree, but found uncommitted/untracked changes: "
              f"{_format_path_sample(dirty_paths)}", file=sys.stderr)
        return 2
    for p in resolved.deleted:
        # Removing a lens always "passes"; make it impossible to miss.
        print(f"⚠️ {p}: lens DELETED in this change; its claims are no longer checked")
        if os.environ.get("GITHUB_ACTIONS") == "true":
            msg = gh_escape(f"{p} was deleted; its claims are no longer checked")
            print(f"::warning title=lens deleted::{msg}")
    if not resolved.items:
        print("no lenses affected — nothing to check")
        _write_reports(args, [])
        return 0
    bad_symlinks = False
    for lens, _ in resolved.items:
        for f in symlink_escapes(ctx.root, lens, resolved.files):
            print(f"error: {lens.path}: {f} is a symlink that resolves outside the lens folder or scope",
                  file=sys.stderr)
            bad_symlinks = True
    if bad_symlinks:
        return 2
    try:
        agent = args.agent or detect_agent()
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    model = args.model or os.environ.get("LENS_MODEL") or None
    effort = getattr(args, "effort", None) or os.environ.get("LENS_EFFORT") or None
    if effort and agent not in EFFORT_AGENTS:
        print(f"note: ignoring --effort={effort!r} (unsupported by agent {agent!r})", file=sys.stderr)
        effort = None
    verify_w = bool(getattr(args, "verify_witness", False))
    strict = bool(getattr(args, "strict", False))
    fail_on_warning = bool(getattr(args, "fail_on_warning", False)) or strict
    audit_witness = bool(getattr(args, "audit_witness", False)) or strict
    raw_retries = getattr(args, "witness_retries", None)
    if raw_retries is None:
        witness_retries = 1 if strict else 0
    else:
        if raw_retries < 0:
            print("error: --witness-retries must be >= 0", file=sys.stderr)
            return 2
        witness_retries = raw_retries
    judge_model = getattr(args, "judge_model", None) or os.environ.get("LENS_JUDGE_MODEL") or model
    judge_effort = getattr(args, "judge_effort", None) or os.environ.get("LENS_JUDGE_EFFORT") or effort
    if (verify_w or audit_witness) and judge_effort and agent not in TOOL_FREE_AGENTS:
        judge_effort = None
    cfg = CheckConfig(
        agent, model, effort, verify_w, judge_model, judge_effort,
        strict=strict, fail_on_warning=fail_on_warning,
        audit_witness=audit_witness, witness_retries=witness_retries,
    )

    if not args.offline:
        ctx.fetch_caches()

    cache = ctx.load_pass_cache()
    results: list[Result] = []
    todo = []
    for lens, a in resolved.items:
        fp = fingerprint(ctx.root, lens, resolved.files)
        matched = None if args.force else ctx.find_pass_hit(lens, cache, fp, cfg)
        if matched:
            hit, source = matched.record, matched.source
            label = _agent_label(hit.agent or cfg.agent, hit.model, hit.effort)
            src_note = "" if source == "local" else f", {source}"
            cur_head_now = git.run(ctx.root, "rev-parse", "--verify", "-q", "HEAD", check=False).strip()
            cached_dirty = (
                (bool(ctx.start_head) and cur_head_now != ctx.start_head)
                or any(p == lens.path or lens.covers(p) for p in dirty_paths)
            )
            results.append(Result(
                lens.path, "pass", f"cached pass ({label}{src_note}, unchanged since)",
                agent=cfg.agent, model=cfg.model, effort=cfg.effort, fingerprint=fp,
                cached=True, verified_by="cache", dirty=cached_dirty,
            ))
            print(f"{ICON['cached']} {lens.path}: unchanged since last pass{src_note} (use --force to re-check)")
            if source != "local":
                cache[lens.path] = hit
            continue
        todo.append((lens, a, fp))

    if todo:
        head_commit = (
            git.run(ctx.root, "rev-parse", resolved.head).strip()
            if resolved.head else (ctx.start_head or git.run(ctx.root, "rev-parse", "HEAD").strip())
        )
        label = _agent_label(cfg.agent, cfg.model, cfg.effort)
        mode_bits = []
        if cfg.strict:
            mode_bits.append("strict")
        elif cfg.fail_on_warning:
            mode_bits.append("fail-on-warning")
        if cfg.verify_witness:
            mode_bits.append(f"witness judge: {_agent_label(cfg.agent, cfg.judge_model, cfg.judge_effort)}")
        elif cfg.audit_witness:
            if cfg.agent in TOOL_FREE_AGENTS:
                mode_bits.append(f"audit witness: {_agent_label(cfg.agent, cfg.judge_model, cfg.judge_effort)}")
            else:
                mode_bits.append("audit witness: hydration only")
        mode_note = f" ({'; '.join(mode_bits)})" if mode_bits else ""
        print(f"checking {len(todo)} lens(es) with {label}{mode_note}...", file=sys.stderr)

        def work(item):
            lens, a, fp = item
            t0 = time.monotonic()
            wr: Result | None = None
            if cfg.verify_witness and not args.force:
                found = ctx.find_witness(lens, fp, resolved.files,
                                         a=a, base=resolved.base, head=resolved.head)
                if found is not None:
                    wprompt = build_witness_prompt(
                        ctx.root, a, lens, resolved.files, resolved.base, resolved.head,
                        found.witness, found.hydrated, strict=cfg.strict,
                    )
                    wr = verify_witness(ctx.root, lens, wprompt, cfg.agent, cfg.judge_model,
                                        args.timeout, effort=cfg.judge_effort)
                    if wr.verdict in ("pass", "fail"):
                        _apply_fail_on_warning(wr, cfg)
                        # Keep the check's configured model/effort for pass-cache keying and
                        # attach judge_model/judge_effort for witness metadata.
                        wr.model = cfg.model
                        wr.effort = cfg.effort
                        wr.judge_model = cfg.judge_model
                        wr.judge_effort = cfg.judge_effort
                        return lens, fp, wr, time.monotonic() - t0
                    print(f"note: escalating {lens.path} from {found.ref} to full check ({wr.summary})",
                          file=sys.stderr)

            lens_cache = ctx.cache_for(lens)
            prompt = build_prompt(ctx.root, a, lens, resolved.files, resolved.base, resolved.head,
                                  lens_cache, strict=cfg.strict)
            r = verify(ctx.root, lens, prompt, cfg.agent, cfg.model, args.timeout, effort=cfg.effort)
            if wr is not None:
                r.duration_s = round(r.duration_s + wr.duration_s, 2)
                r.usage = sum_usage([wr, r])
            _apply_fail_on_warning(r, cfg)

            if cfg.audit_witness and r.verdict == "pass":
                loaded_diff: str | None = None
                diff_computed = False
                for attempt in range(cfg.witness_retries + 1):
                    clean_ev = sanitize_evidence(r.evidence)
                    feedback: str | None = None
                    if not clean_ev:
                        feedback = "prover returned no valid witness evidence (must include citations and/or searches)"
                    else:
                        wrec = WitnessRecord(
                            lens=lens.path,
                            fingerprint=fp,
                            verdict="pass",
                            agent=cfg.agent,
                            model=cfg.model or None,
                            summary=r.summary,
                            evidence=tuple(clean_ev),
                        )
                        needs_diff = any(sq.target == "diff_added" for ev in clean_ev for sq in ev.searches)
                        if needs_diff and not diff_computed:
                            loaded_diff = raw_diff(ctx.root, a, lens, resolved.base, resolved.head)
                            diff_computed = True
                        hydrated = hydrate_witness(ctx.root, lens, resolved.files, wrec, diff=loaded_diff)
                        if hydrated is None:
                            feedback = (
                                "witness failed deterministic hydration "
                                "(invalid citation, search, glob, regex, timeout, or size cap)"
                            )
                        elif cfg.agent in TOOL_FREE_AGENTS:
                            wprompt = build_witness_prompt(
                                ctx.root, a, lens, resolved.files, resolved.base, resolved.head,
                                wrec, hydrated, strict=cfg.strict,
                            )
                            awr = verify_witness(ctx.root, lens, wprompt, cfg.agent, cfg.judge_model,
                                                 args.timeout, effort=cfg.judge_effort)
                            r.duration_s = round(r.duration_s + awr.duration_s, 2)
                            r.usage = sum_usage([r, awr])
                            if awr.verdict == "pass":
                                if awr.findings:
                                    r.findings = list(r.findings) + list(awr.findings)
                                if cfg.fail_on_warning and any(f.severity == "warning" for f in awr.findings):
                                    r.verdict = "fail"
                                    r.summary = f"witness judge reported warnings under --fail-on-warning: {awr.summary}"
                                    break
                                r.verified_by = "witness"
                                r.judge_model = cfg.judge_model
                                r.judge_effort = cfg.judge_effort
                                break
                            if awr.verdict == "fail":
                                r.verdict = "fail"
                                r.findings = list(awr.findings)
                                r.summary = f"witness judge failed: {awr.summary}"
                                break
                            feedback = f"tool-free witness judge escalated: {awr.summary}"
                        else:
                            # Backend has no tool-free judge; deterministic hydration succeeded.
                            break

                    if feedback is None:
                        break
                    if attempt < cfg.witness_retries:
                        print(f"note: local witness audit needs stronger evidence for {lens.path} "
                              f"({feedback}); retrying prover ({attempt + 1}/{cfg.witness_retries})...",
                              file=sys.stderr)
                        retry_prompt = build_prompt(
                            ctx.root, a, lens, resolved.files, resolved.base, resolved.head,
                            lens_cache, strict=cfg.strict, retry_feedback=feedback,
                        )
                        prev_dt, prev_usage = r.duration_s, r.usage
                        r = verify(ctx.root, lens, retry_prompt, cfg.agent, cfg.model,
                                   args.timeout, effort=cfg.effort)
                        r.duration_s = round(prev_dt + r.duration_s, 2)
                        r.usage = sum_usage([prev_usage, r.usage])
                        _apply_fail_on_warning(r, cfg)
                        if r.verdict != "pass":
                            break
                    else:
                        r.verdict = "fail"
                        r.summary = f"witness audit failed: {feedback}"
                        break

            return lens, fp, r, time.monotonic() - t0

        is_ci = os.environ.get("GITHUB_ACTIONS") == "true"
        warned_out_of_scope_dirty = False
        with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
            for lens, fp, r, dt in pool.map(work, todo):
                post_dirty = git.dirty_paths(ctx.root)
                all_dirty = sorted({*dirty_paths, *post_dirty})
                cur_head = git.run(ctx.root, "rev-parse", "HEAD").strip()
                try:
                    cur_lens = load_lens(ctx.root, lens.path)
                    cur_fp = fingerprint(ctx.root, cur_lens, git.list_files(ctx.root))
                except (LensError, OSError, UnicodeDecodeError):
                    cur_fp = ""
                lens_dirty = (
                    cur_head != head_commit
                    or (bool(ctx.start_head) and cur_head != ctx.start_head)
                    or cur_fp != fp
                    or any(p == lens.path or lens.covers(p) for p in all_dirty)
                )
                r.fingerprint = fp
                r.commit = "" if lens_dirty else head_commit[:12]
                r.dirty = lens_dirty
                results.append(r)
                _print_result(r, dt, args.verbose)
                snapshot_updates: dict[str, str] = {}
                snapshot_removals: set[str] = set()
                now = int(time.time())
                no_warnings = (
                    r.verdict == "pass"
                    and not any(f.severity == "warning" for f in r.findings)
                )
                rec = PassRecord(
                    lens=lens.path,
                    fingerprint=fp,
                    verdict=r.verdict,
                    agent=cfg.agent,
                    model=cfg.model or None,
                    effort=cfg.effort or None,
                    origin="ci" if is_ci else "local",
                    checked_at=now,
                    commit="" if lens_dirty else head_commit[:12],
                    verified_by=r.verified_by,
                    judge_model=r.judge_model if r.verified_by == "witness" else None,
                    judge_effort=r.judge_effort if r.verified_by == "witness" else None,
                    strict=cfg.strict,
                    no_warnings=no_warnings,
                )
                if r.verdict == "pass":
                    cache[lens.path] = rec
                    clean_ev = sanitize_evidence(r.evidence)
                    if clean_ev:
                        r.evidence = clean_ev
                    if not lens_dirty:
                        snapshot_updates[lens.pass_path] = json.dumps(rec.to_json(), indent=1, sort_keys=True) + "\n"
                        if clean_ev:
                            wrec = WitnessRecord(
                                lens=lens.path,
                                fingerprint=fp,
                                verdict="pass",
                                agent=cfg.agent,
                                model=cfg.model or None,
                                summary=r.summary,
                                evidence=tuple(clean_ev),
                                checked_at=now,
                                commit=head_commit[:12],
                            )
                            snapshot_updates[lens.witness_path] = (
                                json.dumps(wrec.to_json(), indent=1, sort_keys=True) + "\n"
                            )
                elif r.verdict in ("fail", "uncertain"):
                    cache[lens.path] = rec
                    if not lens_dirty:
                        snapshot_removals.update({lens.pass_path, lens.witness_path})
                else:
                    existing = cache.get(lens.path)
                    if existing is not None and existing.verdict == "pass":
                        cache.pop(lens.path, None)
                    if not lens_dirty:
                        snapshot_removals.update({lens.pass_path, lens.witness_path})
                if r.cache.strip() and r.verdict in ("pass", "fail") and not lens_dirty:
                    r.cache = render_cache(lens, r.cache, head_commit)
                    r.cache_path = lens.cache_path
                    snapshot_updates[lens.cache_path] = r.cache
                if lens_dirty and args.write_cache and ctx.branch and r.verdict in ("pass", "fail"):
                    print("   note: uncommitted changes in scope; skipped branch ref cache/witness write "
                          "(commit first to publish)")
                elif (snapshot_updates or snapshot_removals) and args.write_cache and ctx.branch:
                    if all_dirty and not warned_out_of_scope_dirty and snapshot_updates:
                        print(f"warning: working tree has uncommitted out-of-scope file(s) "
                              f"({_format_path_sample(all_dirty)}); commit or pass --clean so witnesses "
                              "don't mention uncommitted files", file=sys.stderr)
                        warned_out_of_scope_dirty = True
                    lcache.write_local(ctx.root, ctx.branch, snapshot_updates, remove=snapshot_removals)
                    if lens.cache_path in snapshot_updates:
                        print(f"   cache updated in {lcache.LOCAL_NS}{ctx.branch} "
                              "(publish: lensmd cache push)")
    ctx.save_pass_cache(cache)
    _write_reports(args, results)

    passed, n_cached, n_witness, total_dt, usage_str = _summary_counts(results)
    tail_parts = []
    if n_cached:
        tail_parts.append(f"{n_cached} cached")
    if n_witness:
        tail_parts.append(f"{n_witness} witness")
    if todo:
        tail_parts.append(f"{len(todo)} checked in {total_dt:.0f}s")
    if usage_str:
        tail_parts.append(usage_str)
    tail = f" ({'; '.join(tail_parts)})" if tail_parts else ""
    print(f"\n{passed}/{len(results)} lens(es) pass{tail}")
    return 1 if passed < len(results) else 0


def _print_result(r: Result, dt: float, verbose: bool) -> None:
    u = format_usage(r.usage)
    via = "witness, " if r.verified_by == "witness" else ""
    meta = f"{via}{dt:.0f}s; {u}" if u else f"{via}{dt:.0f}s"
    print(f"{_result_icon(r)} {r.lens}: {r.verdict} ({meta}) — {r.summary}")
    for f in r.findings:
        loc = f"{f.file}:{f.line}" if f.line else (f.file or "")
        print(f"   [{f.severity}/{f.kind}] {loc}")
        print(f"     claim: {f.claim}")
        print(f"     {f.explanation}")
        if f.suggestion:
            print(f"     suggestion: {f.suggestion}")
        if os.environ.get("GITHUB_ACTIONS") == "true":
            level = "error" if f.severity == "error" else "warning"
            where = f"file={gh_escape_prop(f.file)}" if f.file else f"file={gh_escape_prop(r.lens)}"
            if f.line:
                where += f",line={f.line}"
            title = gh_escape_prop(f"lens {f.kind}")
            msg = gh_escape(f"[{r.lens}] {f.claim}: {f.explanation}")
            print(f"::{level} {where},title={title}::{msg}")
    if r.verdict == "error" and (verbose or os.environ.get("GITHUB_ACTIONS") == "true"):
        print("   raw agent output (tail):\n" + r.raw[-3000:])


def _write_reports(args, results: list[Result]) -> None:
    if args.report:
        Path(args.report).write_text(json.dumps([r.to_json() for r in results], indent=1))
    summary = args.summary or os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as fh:
            fh.write("## Lens check\n\n")
            if not results:
                fh.write("No lenses affected by this change.\n")
                return
            fh.write("| Lens | Verdict | Time | Usage |\n")
            fh.write("|------|---------|------|-------|\n")
            for r in results:
                icon = _result_icon(r)
                if r.cached:
                    verdict_cell, time_cell, usage_cell = f"{icon} cached pass", "—", "—"
                else:
                    label = "witness pass" if (r.verified_by == "witness" and r.verdict == "pass") else r.verdict
                    verdict_cell = f"{icon} {label}"
                    time_cell = f"{r.duration_s:.0f}s" if r.duration_s else "—"
                    usage_cell = format_usage(r.usage) or "—"
                fh.write(f"| `{r.lens}` | {verdict_cell} | {time_cell} | {usage_cell} |\n")
            passed, n_cached, n_witness, total_dt, usage_str = _summary_counts(results)
            notes = ([f"{n_cached} cached"] if n_cached else []) + ([f"{n_witness} witness"] if n_witness else [])
            note_str = f" ({', '.join(notes)})" if notes else ""
            total_time = f"{total_dt:.0f}s" if total_dt else "—"
            fh.write(f"| **Total** | **{passed}/{len(results)} pass{note_str}** "
                     f"| **{total_time}** | **{usage_str or '—'}** |\n\n")
            for r in results:
                fh.write(f"### {_result_icon(r)} `{r.lens}` — {r.verdict}\n\n{r.summary}\n\n")
                for f in r.findings:
                    loc = f"`{f.file}:{f.line}`" if f.file else ""
                    fh.write(f"- **{f.severity} / {f.kind}** {loc}\n"
                             f"  - claim: {f.claim}\n  - {f.explanation}\n")
                    if f.suggestion:
                        fh.write(f"  - suggestion: {f.suggestion}\n")
                if r.cache.strip():
                    fh.write("\n<details><summary>Proposed lens cache update</summary>\n\n"
                             f"```markdown\n{r.cache.strip()}\n```\n</details>\n\n")


def cmd_status(ctx: Ctx, args) -> int:
    cache = ctx.load_pass_cache()
    f_agent = getattr(args, "agent", None)
    f_model = getattr(args, "model", None)
    f_effort = getattr(args, "effort", None)

    def matches_filters(rec: PassRecord) -> bool:
        if f_agent and rec.agent != f_agent:
            return False
        if f_model is not None and (rec.model or None) != (f_model or None):
            return False
        if f_effort is not None and (rec.effort or None) != (f_effort or None):
            return False
        return True

    for l in ctx.select(args.lens):
        fp = fingerprint(ctx.root, l, ctx.files)
        local_rec = cache.get(l.path)
        if (local_rec is not None and local_rec.verdict != "pass"
                and local_rec.fingerprint == fp and matches_filters(local_rec)):
            label = _agent_label(local_rec.agent or "?", local_rec.model, local_rec.effort)
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(local_rec.checked_at))
            print(f"{l.path}: failed ({local_rec.verdict} with {label} {when})")
            continue
        candidates: list[PassHit] = []
        if local_rec is not None:
            candidates.append(PassHit(record=local_rec, source="local"))
        for rec, ref in ctx.pass_entries_for(l):
            if rec.lens and rec.lens != l.path:
                continue
            candidates.append(PassHit(record=rec, source=ref))
        fresh = next((c for c in candidates
                      if c.record.verdict == "pass" and c.record.fingerprint == fp
                      and matches_filters(c.record)), None)
        if fresh:
            hit, src = fresh.record, fresh.source
            label = _agent_label(hit.agent or "?", hit.model, hit.effort)
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(hit.checked_at))
            src_note = "" if src == "local" else f", {src}"
            origin_note = f", {hit.origin}" if hit.origin == "ci" else ""
            state = f"fresh (passed with {label} {when}{origin_note}{src_note})"
        elif candidates:
            state = "stale (lens or in-scope code changed since last pass)"
        else:
            state = "never checked"
        print(f"{l.path}: {state}")
    return 0


COPILOT_DIR = ".github/instructions"
COPILOT_MARK = "<!-- generated by `lensmd copilot`"


def copilot_files(ctx: Ctx) -> dict[str, str]:
    """Path-specific Copilot instructions, one per lens (read by Copilot code
    review and the Copilot coding agent)."""
    out: dict[str, str] = {}
    sources: dict[str, str] = {}
    for l in ctx.lenses:
        globs = ",".join(f"{l.folder}/{p}" if l.folder else p for p in l.scope)
        excl = ", ".join(f"`{p}`" for p in l.exclude)
        name = l.path[: -len(LENS_SUFFIX)].replace("/", "--")
        target = f"{COPILOT_DIR}/lens--{name}.instructions.md"
        if target in sources:
            raise LensError(f"Copilot instruction filename collision: {sources[target]} and {l.path} both map to {target}")
        sources[target] = l.path
        out[target] = (
            f'---\napplyTo: "{globs}"\n---\n\n'
            f"{COPILOT_MARK} from {l.path}; do not edit, run `lensmd copilot` -->\n\n"
            f"These files are governed by the lens `{l.path}`"
            + (f" (except {excl}, relative to `{l.folder or '.'}`)" if excl else "")
            + ". When reviewing or changing them, check the change against the lens"
            " below. Flag any contradiction between the code and a claim as drift and"
            " offer both resolutions (fix the code, or update the lens); a human decides."
            " Flag claims that refer to renamed or removed things as lens-stale. If"
            " intent changes, the lens must be updated in the same pull request.\n\n"
            f"<lens path=\"{l.path}\">\n{l.text.strip()}\n</lens>\n"
        )
    return out


def cmd_copilot(ctx: Ctx, args) -> int:
    try:
        want = copilot_files(ctx)
    except LensError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    existing = {
        f for f in ctx.files
        if f.startswith(COPILOT_DIR + "/lens--") and (ctx.root / f).is_file()
        and (ctx.root / f).read_text().find(COPILOT_MARK) != -1
    }
    stale = [p for p in want if not (ctx.root / p).is_file()
             or (ctx.root / p).read_text() != want[p]]
    orphans = sorted(existing - set(want))
    if args.check:
        for p in stale:
            print(f"out of date: {p}")
        for p in orphans:
            print(f"orphaned: {p}")
        if stale or orphans:
            print("run `lens copilot` and commit the result")
            return 1
        print(f"ok: {len(want)} Copilot instruction file(s) in sync")
        return 0
    for p in stale:
        (ctx.root / p).parent.mkdir(parents=True, exist_ok=True)
        (ctx.root / p).write_text(want[p])
        print(f"wrote {p}")
    for p in orphans:
        (ctx.root / p).unlink()
        print(f"removed {p}")
    return 0


def _parse_report_pass_base(r: dict[str, Any], now: int) -> tuple[str, str, str, str | None, str, int] | None:
    if r.get("verdict") != "pass" or r.get("cached") or r.get("dirty"):
        return None
    lens, fp, agent = r.get("lens") or "", r.get("fingerprint") or "", r.get("agent") or ""
    if not (isinstance(lens, str) and lens.endswith(LENS_SUFFIX)
            and isinstance(fp, str) and _SHA256_RE.match(fp)
            and isinstance(agent, str) and agent):
        return None
    commit = r.get("commit") or banner_commit(r.get("cache")) or ""
    if not isinstance(commit, str) or not lcache.COMMIT_RE.match(commit):
        commit = ""
    model = str_or(r, "model") or None
    return lens, fp, agent, model, commit[:12], int_or(r, "checked_at", now)


def _caches_from_rows(rows: list[dict[str, Any]]) -> dict[str, str]:
    files: dict[str, str] = {}
    for r in rows:
        if r.get("dirty"):
            continue
        cp, text, lens = r.get("cache_path") or "", r.get("cache") or "", r.get("lens") or ""
        if not text.strip() or r.get("verdict") not in ("pass", "fail"):
            continue
        expected = meta_path(lens, CACHE_SUFFIX) if isinstance(lens, str) else None
        if not expected or cp != expected or not lcache.valid_cache_path(cp):
            print(f"skipping suspicious cache entry {cp!r} for {lens!r}", file=sys.stderr)
            continue
        files[cp] = text
    return files


def _passes_from_rows(rows: list[dict[str, Any]]) -> dict[str, str]:
    files: dict[str, str] = {}
    now = int(time.time())
    origin = "ci" if os.environ.get("GITHUB_ACTIONS") == "true" else "local"
    for r in rows:
        base = _parse_report_pass_base(r, now)
        if base is None:
            continue
        lens, fp, agent, model, commit, checked_at = base
        pp = meta_path(lens, PASS_SUFFIX)
        if not pp or not lcache.valid_pass_path(pp):
            print(f"skipping suspicious pass entry {pp!r} for {lens!r}", file=sys.stderr)
            continue
        verified_by = str_or(r, "verified_by")
        raw_findings = r.get("findings")
        no_warnings = (
            isinstance(raw_findings, list)
            and not any(isinstance(f, dict) and f.get("severity") == "warning" for f in raw_findings)
        )
        rec = PassRecord(
            lens=lens,
            fingerprint=fp,
            verdict="pass",
            agent=agent,
            model=model,
            effort=str_or(r, "effort") or None,
            origin=origin,
            checked_at=checked_at,
            commit=commit,
            verified_by=verified_by,
            judge_model=(str_or(r, "judge_model") or None) if verified_by == "witness" else None,
            judge_effort=(str_or(r, "judge_effort") or None) if verified_by == "witness" else None,
            no_warnings=no_warnings,
        )
        files[pp] = json.dumps(rec.to_json(), indent=1, sort_keys=True) + "\n"
    return files


def _witnesses_from_rows(rows: list[dict[str, Any]]) -> dict[str, str]:
    files: dict[str, str] = {}
    now = int(time.time())
    for r in rows:
        base = _parse_report_pass_base(r, now)
        evidence = sanitize_evidence(r.get("evidence"))
        if base is None or not evidence:
            continue
        lens, fp, agent, model, commit, checked_at = base
        wp = meta_path(lens, WITNESS_SUFFIX)
        if not wp or not lcache.valid_witness_path(wp):
            print(f"skipping suspicious witness entry {wp!r} for {lens!r}", file=sys.stderr)
            continue
        rec = WitnessRecord(
            lens=lens,
            fingerprint=fp,
            verdict="pass",
            agent=agent,
            model=model,
            summary=str_or(r, "summary"),
            evidence=tuple(evidence),
            checked_at=checked_at,
            commit=commit,
        )
        files[wp] = json.dumps(rec.to_json(), indent=1, sort_keys=True) + "\n"
    return files


def _caches_from_report(path: str) -> dict[str, str]:
    return _caches_from_rows(json.loads(Path(path).read_text()))


def _passes_from_report(path: str) -> dict[str, str]:
    return _passes_from_rows(json.loads(Path(path).read_text()))


def _witnesses_from_report(path: str) -> dict[str, str]:
    return _witnesses_from_rows(json.loads(Path(path).read_text()))


def _snapshot_from_report(path: str) -> dict[str, str]:
    rows = json.loads(Path(path).read_text())
    return {**_caches_from_rows(rows), **_passes_from_rows(rows), **_witnesses_from_rows(rows)}


def cmd_cache(ctx: Ctx, args) -> int:
    c, root, remote = args.cache_cmd, ctx.root, ctx.remote
    try:
        if c == "show":
            if ctx.has_remote() and not lcache.is_setup(root, remote):
                print("warning: lens caches are not set up in this clone; you may be seeing\n"
                      "  stale or missing caches. Run `lensmd cache setup` once (then plain\n"
                      "  `git fetch` keeps them current), or `lensmd cache pull` now.",
                      file=sys.stderr)
            for l in ctx.select(args.lens):
                hit = ctx.cache_for(l)
                print(f"# {l.path}: " + (f"from {hit[1]}" if hit else "no cache"))
                if hit:
                    st = lcache.staleness(root, hit[0], l)
                    print(f"# {lcache.describe_staleness(st)}")
                    print(strip_banner(hit[0]))
        elif c == "pull":
            lcache.fetch(root, remote)
            print("fetched lens caches")
        elif c == "setup":
            changed = lcache.setup(root, remote)
            print("added fetch refspec" if changed else "already set up")
            lcache.fetch(root, remote)
        elif c == "push":
            branch = args.branch or ctx.branch
            if not branch:
                sys.exit("lensmd: no branch (detached HEAD?); pass --branch")
            if args.from_report:
                files = _snapshot_from_report(args.from_report)
                result = lcache.push_files(root, remote, branch, files) if files else "nothing to push"
            else:
                result = lcache.push_local(root, remote, branch)
            print(f"{branch}: {result}")
        elif c == "merge":
            print(f"{args.src} -> {args.dst}: {lcache.merge(root, remote, args.src, args.dst)}")
        elif c == "drop":
            protected = {ctx.base, "main", "master"}
            print(f"{args.branch}: {lcache.drop(root, remote, args.branch, protected, args.force)}")
        elif c == "gc":
            live = (
                {l.cache_path for l in ctx.lenses}
                | {l.pass_path for l in ctx.lenses}
                | {l.witness_path for l in ctx.lenses}
            )
            for line in lcache.gc(root, remote, ctx.base, live, args.dry_run) or ["nothing to do"]:
                print(line)
    except lcache.CacheError as e:
        print(f"lensmd: {e}", file=sys.stderr)
        return 1
    return 0


LENS_TEMPLATE = """\
---
scope: ["*"]          # files directly in this folder; use "**" for all subfolders
# exclude: ["*_test.py"]
---

# {title}

<!-- A lens holds falsifiable claims about the code in THIS folder, grouped by
     one concern, plus why they matter. It is not a reviewer persona: write
     "Card numbers never enter this folder; only Stripe pm_* tokens do", not
     "Check for SQL injection and secret logging". -->

- Claim one (and why it matters).
- Claim two.
"""


def cmd_new(ctx: Ctx, args) -> int:
    raw_path = Path(args.path)
    path = raw_path if raw_path.is_absolute() else ctx.cwd / raw_path
    if not path.name.endswith(LENS_SUFFIX):
        path = path.with_name(path.name + LENS_SUFFIX)
    name = path.name[: -len(LENS_SUFFIX)]
    if not NAME_RE.match(name):
        sys.exit(f"lens: invalid lens name {name!r} (must match {NAME_RE.pattern})")
    if path.exists():
        sys.exit(f"lens: {path} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    title = args.title or name.replace("-", " ").capitalize()
    path.write_text(LENS_TEMPLATE.format(title=title))
    print(f"created {path}")
    return 0


# --------------------------------------------------------------------------- #


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="lensmd", description=(
        f"Lenses: natural-language claims (*{LENS_SUFFIX}) kept next to code and "
        "verified by agents."))
    ap.add_argument("--version", action="version", version=__version__)
    ap.add_argument("-C", metavar="DIR", help="run as if started in DIR")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("list", help="list lenses and their scopes")
    p.add_argument("--json", action="store_true")
    p.set_defaults(fn=cmd_list)

    p = sub.add_parser("scope", help="print files in a lens's scope")
    p.add_argument("lens", nargs="*")
    p.set_defaults(fn=cmd_scope)

    p = sub.add_parser("which", help="which lenses cover these files?")
    p.add_argument("files", nargs="+")
    p.set_defaults(fn=cmd_which)

    p = sub.add_parser("lint", help="validate lens files and scopes (no agent)")
    p.set_defaults(fn=cmd_lint)

    p = sub.add_parser("affected", help="lenses affected by a diff (no agent)")
    add_range_args(p)
    p.add_argument("--json", action="store_true")
    p.add_argument("-v", "--verbose", action="store_true", help="also list uncovered changes")
    p.set_defaults(fn=cmd_affected)

    for name, fn, hlp in [("prompt", cmd_prompt, "print the verification prompt(s)"),
                          ("check", cmd_check, "verify lenses with an agent")]:
        p = sub.add_parser(name, help=hlp)
        p.add_argument("lens", nargs="*", help="specific lenses (full audit, ignores diff)")
        p.add_argument("--all", action="store_true", help="full audit of every lens")
        p.add_argument("--strict", action="store_true",
                       help="adversarial strict mode (for check: implies --fail-on-warning, --audit-witness, --witness-retries 1)")
        add_range_args(p)
        if name == "check":
            p.add_argument("--agent", help="claude | codex | agy | cmd:<command> (default: $LENS_AGENT or auto)")
            p.add_argument("--model", help="model override (default: $LENS_MODEL)")
            p.add_argument("--effort", help="reasoning effort override for claude/agy (default: $LENS_EFFORT)")
            p.add_argument("--fail-on-warning", action="store_true",
                           help="treat any warning-severity finding as a failure")
            p.add_argument("--clean", action="store_true",
                           help="fail immediately if the working tree has any uncommitted or untracked changes")
            p.add_argument("--verify-witness", action="store_true",
                           help="verify pushed witnesses with a single tool-free judge call (escalates on doubt)")
            p.add_argument("--audit-witness", action="store_true",
                           help="after a local pass, hydrate and audit the produced witness with the tool-free judge")
            p.add_argument("--witness-retries", type=int, default=None,
                           help="retries with judge feedback when --audit-witness escalates (default: 1 under --strict, else 0)")
            p.add_argument("--judge-model",
                           help="model override for witness judge (default: $LENS_JUDGE_MODEL or --model)")
            p.add_argument("--judge-effort",
                           help="effort override for witness judge (default: $LENS_JUDGE_EFFORT or --effort)")
            p.add_argument("-j", "--jobs", type=int, default=4)
            p.add_argument("--timeout", type=int, default=900, help="seconds per lens")
            p.add_argument("--force", action="store_true", help="ignore cached passes and witnesses")
            p.add_argument("--no-write-cache", dest="write_cache", action="store_false",
                           help="don't record the agent's refreshed cache in the local cache ref")
            p.add_argument("--offline", action="store_true", help="don't fetch remote lens caches")
            p.add_argument("--report", help="write JSON results here")
            p.add_argument("--summary", help="append a Markdown summary here (default: $GITHUB_STEP_SUMMARY)")
            p.add_argument("-v", "--verbose", action="store_true")
        p.set_defaults(fn=fn)

    p = sub.add_parser("status", help="local cache: which lenses passed since their last change")
    p.add_argument("lens", nargs="*")
    p.add_argument("--agent", help="filter status by agent")
    p.add_argument("--model", help="filter status by model")
    p.add_argument("--effort", help="filter status by effort")
    p.set_defaults(fn=cmd_status)

    p = sub.add_parser("copilot", help="generate .github/instructions/ from lenses for GitHub Copilot")
    p.add_argument("--check", action="store_true", help="fail if generated files are out of date")
    p.set_defaults(fn=cmd_copilot)

    p = sub.add_parser("cache", help="per-branch lens caches (hidden git refs)")
    csub = p.add_subparsers(dest="cache_cmd", required=True)
    c = csub.add_parser("show", help="print the cache an agent would see for a lens")
    c.add_argument("lens", nargs="*")
    c = csub.add_parser("pull", help="fetch remote caches (never discards local writes)")
    c = csub.add_parser("setup", help="make plain `git fetch` also fetch lens caches")
    c = csub.add_parser("push", help="publish local cache writes for this branch")
    c.add_argument("--branch", help="default: current branch")
    c.add_argument("--from-report", metavar="JSON", help="publish caches from a `check --report` file (CI)")
    c = csub.add_parser("merge", help="copy a merged branch's caches over its base's (CI)")
    c.add_argument("--from", dest="src", required=True)
    c.add_argument("--into", dest="dst", required=True)
    c = csub.add_parser("drop", help="delete a branch's cache (refused while the branch exists)")
    c.add_argument("branch")
    c.add_argument("--force", action="store_true")
    c = csub.add_parser("gc", help="drop caches of deleted branches; prune caches of deleted lenses")
    c.add_argument("--dry-run", action="store_true")
    p.set_defaults(fn=cmd_cache)

    p = sub.add_parser("new", help="scaffold a new lens file")
    p.add_argument("path", help="e.g. src/billing/invariants (suffix added)")
    p.add_argument("--title")
    p.set_defaults(fn=cmd_new)

    args = ap.parse_args(argv)
    try:
        ctx = Ctx(args)
        return args.fn(ctx, args)
    except git.GitError as e:
        print(f"lens: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
