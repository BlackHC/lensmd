"""`lens` command-line interface."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath

from . import __version__, cache as lcache, git
from .check import (Affected, Result, affected_lenses, banner_commit, build_prompt,
                    build_witness_prompt, deleted_lenses, detect_agent, format_usage,
                    hydrate_witness, render_cache, sanitize_evidence, strip_banner, sum_usage,
                    uncovered_changes, verify, verify_witness)
from .core import (CACHE_SUFFIX, LENS_SUFFIX, META_DIR, PASS_SUFFIX, WITNESS_SUFFIX, Lens,
                   LensError, find_lens_paths, fingerprint, load_lens, symlink_escapes)

ICON = {"pass": "✅", "fail": "❌", "uncertain": "⚠️", "error": "💥", "cached": "♻️", "witness": "⚡"}
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _agent_label(agent: str, model: str | None, effort: str | None = None) -> str:
    base = f"{agent}/{model}" if model else agent
    return f"{base} ({effort})" if effort else base


def _pass_matches(hit: dict | None, fp: str, agent: str, model: str | None, *,
                  effort: str | None = None, require_ci: bool = False,
                  judge_model: str | None = None, judge_effort: str | None = None) -> bool:
    if not isinstance(hit, dict):
        return False
    if hit.get("verdict") != "pass" or hit.get("fingerprint") != fp:
        return False
    if hit.get("agent") != agent:
        return False
    if (hit.get("model") or None) != (model or None):
        return False
    if (hit.get("effort") or None) != (effort or None):
        return False
    if require_ci:
        if hit.get("origin") != "ci":
            return False
        if hit.get("verified_by") == "witness":
            if (hit.get("judge_model") or None) != (judge_model or None):
                return False
            if (hit.get("judge_effort") or None) != (judge_effort or None):
                return False
    return True


def _pass_record(lens_path: str, fp: str, agent: str, model: str | None,
                 commit: str, checked_at: int, *, effort: str | None = None,
                 origin: str = "local", verified_by: str = "",
                 judge_model: str | None = None, judge_effort: str | None = None) -> dict:
    rec: dict = {
        "lens": lens_path,
        "fingerprint": fp,
        "verdict": "pass",
        "agent": agent,
        "model": model or None,
        "effort": effort or None,
        "origin": origin,
        "checked_at": checked_at,
    }
    if commit:
        rec["commit"] = commit[:12]
    if verified_by:
        rec["verified_by"] = verified_by
    if verified_by == "witness":
        rec["judge_model"] = judge_model or None
        rec["judge_effort"] = judge_effort or None
    return rec


def _witness_record(lens_path: str, fp: str, agent: str, model: str | None,
                    commit: str, checked_at: int, summary: str, evidence: list[dict]) -> dict:
    rec: dict = {
        "lens": lens_path,
        "fingerprint": fp,
        "verdict": "pass",
        "agent": agent,
        "model": model or None,
        "summary": summary,
        "evidence": evidence,
        "checked_at": checked_at,
    }
    if commit:
        rec["commit"] = commit[:12]
    return rec


# --------------------------------------------------------------------------- #
# Shared helpers
# --------------------------------------------------------------------------- #


class Ctx:
    def __init__(self, args):
        self.root = git.repo_root(Path(args.C or "."))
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

    def select(self, names: list[str]) -> list[Lens]:
        if not names:
            return self.lenses
        out = []
        for n in names:
            n = n.rstrip("/")
            hits = [l for l in self.lenses if n in (l.path, l.name)
                    or str((Path.cwd() / n).resolve()) == str((self.root / l.path).resolve())]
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

    def cache_for(self, lens: Lens):
        return lcache.lookup(self.root, lens.cache_path, self.branch, self.base)

    def pass_entries_for(self, lens: Lens) -> list[tuple[dict, str]]:
        return lcache.lookup_passes(self.root, lens.pass_path, self.branch, self.base)

    def witness_entries_for(self, lens: Lens) -> list[tuple[dict, str]]:
        return lcache.lookup_witnesses(self.root, lens.witness_path, self.branch, self.base)

    def find_pass_hit(self, lens: Lens, local_cache: dict, fp: str,
                      agent: str, model: str | None, *,
                      effort: str | None = None,
                      require_ci: bool = False,
                      judge_model: str | None = None,
                      judge_effort: str | None = None) -> tuple[dict, str] | None:
        hit = local_cache.get(lens.path)
        if _pass_matches(hit, fp, agent, model, effort=effort,
                         require_ci=require_ci, judge_model=judge_model, judge_effort=judge_effort):
            return hit, "local"
        for data, ref in self.pass_entries_for(lens):
            if data.get("lens") and data.get("lens") != lens.path:
                continue
            if _pass_matches(data, fp, agent, model, effort=effort,
                             require_ci=require_ci, judge_model=judge_model, judge_effort=judge_effort):
                return data, ref
        return None

    def find_witness(self, lens: Lens, fp: str) -> tuple[dict, str, list[dict], str] | None:
        """Find a matching, repo-verified witness for ``lens`` at fingerprint ``fp``."""
        for data, ref in self.witness_entries_for(lens):
            if data.get("fingerprint") != fp:
                continue
            hydrated = hydrate_witness(self.root, lens, self.files, data)
            if hydrated is not None:
                excerpts, evidence = hydrated
                return data, excerpts, evidence, ref
        return None

    def pass_cache_path(self) -> Path:
        return git.git_dir(self.root) / "lensmd-pass-cache.json"

    def load_pass_cache(self) -> dict:
        try:
            return json.loads(self.pass_cache_path().read_text())
        except (OSError, json.JSONDecodeError):
            return {}

    def save_pass_cache(self, cache: dict) -> None:
        self.pass_cache_path().write_text(json.dumps(cache, indent=1, sort_keys=True))


def resolve_range(ctx: Ctx, args) -> tuple[str, str | None]:
    base = args.base or git.default_base(ctx.root)
    return base, args.head


def add_range_args(p):
    p.add_argument("--base", help="base ref (default: merge-base with origin's default branch)")
    p.add_argument("--head", help="head ref (default: the working tree, incl. uncommitted changes)")


def gh_escape(s: str) -> str:
    return s.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")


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
    for f in args.files:
        rel = os.path.relpath(Path(f).resolve(), ctx.root).replace(os.sep, "/")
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
            print(f"error: {l.path}: {f} is a symlink that resolves outside the lens folder")
            problems += 1
    if not problems:
        print(f"ok: {len(ctx.lenses)} lens(es)")
    return 1 if problems else 0


def cmd_affected(ctx: Ctx, args) -> int:
    base, head = resolve_range(ctx, args)
    changes = git.changes(ctx.root, base, head)
    aff = affected_lenses(ctx.lenses, changes)
    if args.json:
        print(json.dumps({
            "base": base, "head": head,
            "affected": [{"lens": a.lens.path, "lens_changed": a.lens_changed,
                          "changed_files": a.changed_files} for a in aff],
            "deleted_lenses": deleted_lenses(changes),
            "uncovered": uncovered_changes(ctx.lenses, changes),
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
        for f in uncovered_changes(ctx.lenses, changes):
            print(f"(no lens) {f}")
    return 0


def _targets(ctx: Ctx, args) -> tuple[list[tuple[Lens, Affected | None]], str | None, str | None]:
    if args.all or args.lens:
        return [(l, None) for l in ctx.select(args.lens)], None, None
    base, head = resolve_range(ctx, args)
    aff = affected_lenses(ctx.lenses, git.changes(ctx.root, base, head))
    return [(a.lens, a) for a in aff], base, head


def cmd_prompt(ctx: Ctx, args) -> int:
    targets, base, head = _targets(ctx, args)
    for i, (lens, a) in enumerate(targets):
        if i:
            print("\n" + "=" * 80 + "\n")
        print(build_prompt(ctx.root, a, lens, ctx.files, base, head, ctx.cache_for(lens)))
    return 0


def cmd_check(ctx: Ctx, args) -> int:
    if ctx.errors:
        for p, e in ctx.errors.items():
            print(f"error: {p}: {e}", file=sys.stderr)
        return 2
    targets, base, head = _targets(ctx, args)
    if base:
        for p in deleted_lenses(git.changes(ctx.root, base, head)):
            # Removing a lens always "passes"; make it impossible to miss.
            print(f"⚠️ {p}: lens DELETED in this change; its claims are no longer checked")
            if os.environ.get("GITHUB_ACTIONS") == "true":
                print(f"::warning title=lens deleted::{p} was deleted; its claims are no longer checked")
    if not targets:
        print("no lenses affected — nothing to check")
        _write_reports(args, [])
        return 0
    try:
        agent = args.agent or detect_agent()
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    model = args.model or os.environ.get("LENS_MODEL") or None
    effort = getattr(args, "effort", None) or os.environ.get("LENS_EFFORT") or None
    verify_w = bool(getattr(args, "verify_witness", False))
    judge_model = (getattr(args, "judge_model", None)
                   or os.environ.get("LENS_JUDGE_MODEL") or model)
    judge_effort = (getattr(args, "judge_effort", None)
                    or os.environ.get("LENS_JUDGE_EFFORT") or effort)

    if not args.offline:
        ctx.fetch_caches()

    cache = ctx.load_pass_cache()
    results: list[Result] = []
    todo = []
    for lens, a in targets:
        fp = fingerprint(ctx.root, lens, ctx.files)
        matched = None if args.force else ctx.find_pass_hit(
            lens, cache, fp, agent, model, effort=effort,
            require_ci=verify_w, judge_model=judge_model, judge_effort=judge_effort,
        )
        if matched:
            hit, source = matched
            label = _agent_label(hit.get("agent") or agent, hit.get("model"), hit.get("effort"))
            src_note = "" if source == "local" else f", {source}"
            results.append(Result(
                lens.path, "pass", f"cached pass ({label}{src_note}, unchanged since)",
                agent=agent, model=model, effort=effort, fingerprint=fp, cached=True, verified_by="cache",
            ))
            print(f"{ICON['cached']} {lens.path}: unchanged since last pass{src_note} (use --force to re-check)")
            if source != "local":
                cache[lens.path] = hit
            continue
        todo.append((lens, a, fp))

    if todo:
        head_commit = git.run(ctx.root, "rev-parse", head or "HEAD").strip()
        label = _agent_label(agent, model, effort)
        mode_note = f" (witness judge: {_agent_label(agent, judge_model, judge_effort)})" if verify_w else ""
        print(f"checking {len(todo)} lens(es) with {label}{mode_note}...", file=sys.stderr)

        def work(item):
            lens, a, fp = item
            t0 = time.monotonic()
            wr: Result | None = None
            if verify_w and not args.force:
                found = ctx.find_witness(lens, fp)
                if found is not None:
                    witness, excerpts, evidence, wref = found
                    wprompt = build_witness_prompt(
                        ctx.root, a, lens, ctx.files, base, head, witness, excerpts, evidence,
                    )
                    if judge_effort:
                        wr = verify_witness(ctx.root, lens, wprompt, agent, judge_model,
                                            args.timeout, effort=judge_effort)
                    else:
                        wr = verify_witness(ctx.root, lens, wprompt, agent, judge_model, args.timeout)
                    if wr.verdict in ("pass", "fail"):
                        # Keep the check's configured model/effort for pass-cache keying and
                        # attach judge_model/judge_effort for witness metadata.
                        wr.model = model
                        wr.effort = effort
                        wr.judge_model = judge_model
                        wr.judge_effort = judge_effort
                        return lens, fp, wr, time.monotonic() - t0
                    print(f"note: escalating {lens.path} from {wref} to full check ({wr.summary})",
                          file=sys.stderr)
            prompt = build_prompt(ctx.root, a, lens, ctx.files, base, head, ctx.cache_for(lens))
            if effort:
                r = verify(ctx.root, lens, prompt, agent, model, args.timeout, effort=effort)
            else:
                r = verify(ctx.root, lens, prompt, agent, model, args.timeout)
            if wr is not None:
                r.duration_s = round(r.duration_s + wr.duration_s, 2)
                r.usage = sum_usage([wr, r])
            return lens, fp, r, time.monotonic() - t0

        is_ci = os.environ.get("GITHUB_ACTIONS") == "true"
        with ThreadPoolExecutor(max_workers=max(1, args.jobs)) as pool:
            for lens, fp, r, dt in pool.map(work, todo):
                r.fingerprint = fp
                r.commit = head_commit[:12]
                results.append(r)
                _print_result(r, dt, args.verbose)
                snapshot_updates: dict[str, str] = {}
                if r.verdict == "pass":
                    now = int(time.time())
                    origin = "ci" if is_ci else "local"
                    rec = _pass_record(
                        lens.path, fp, agent, model, head_commit, now,
                        effort=effort, origin=origin, verified_by=r.verified_by,
                        judge_model=getattr(r, "judge_model", None),
                        judge_effort=getattr(r, "judge_effort", None),
                    )
                    cache[lens.path] = rec
                    snapshot_updates[lens.pass_path] = json.dumps(rec, indent=1, sort_keys=True) + "\n"
                    clean_ev = sanitize_evidence(r.evidence)
                    if clean_ev:
                        r.evidence = clean_ev
                        wrec = _witness_record(
                            lens.path, fp, agent, model, head_commit, now, r.summary, clean_ev,
                        )
                        snapshot_updates[lens.witness_path] = json.dumps(wrec, indent=1, sort_keys=True) + "\n"
                else:
                    cache.pop(lens.path, None)
                if r.cache.strip() and r.verdict in ("pass", "fail"):
                    r.cache = render_cache(lens, r.cache, head_commit)
                    r.cache_path = lens.cache_path
                    snapshot_updates[lens.cache_path] = r.cache
                if snapshot_updates and args.write_cache and ctx.branch:
                    lcache.write_local(ctx.root, ctx.branch, snapshot_updates)
                    if lens.cache_path in snapshot_updates:
                        print(f"   cache updated in {lcache.LOCAL_NS}{ctx.branch} "
                              "(publish: lensmd cache push)")
    ctx.save_pass_cache(cache)
    _write_reports(args, results)

    bad = [r for r in results if r.verdict != "pass"]
    n_cached = sum(1 for r in results if r.cached)
    n_witness = sum(1 for r in results if r.verified_by == "witness" and r.verdict == "pass")
    total_dt = sum(r.duration_s for r in results)
    usage_str = format_usage(sum_usage(results))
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
    print(f"\n{len(results) - len(bad)}/{len(results)} lens(es) pass{tail}")
    return 1 if bad else 0


def _print_result(r: Result, dt: float, verbose: bool) -> None:
    u = format_usage(r.usage)
    via = "witness, " if r.verified_by == "witness" else ""
    meta = f"{via}{dt:.0f}s; {u}" if u else f"{via}{dt:.0f}s"
    icon = ICON["witness"] if (r.verified_by == "witness" and r.verdict == "pass") else ICON.get(r.verdict, "?")
    print(f"{icon} {r.lens}: {r.verdict} ({meta}) — {r.summary}")
    for f in r.findings:
        loc = f"{f.get('file')}:{f.get('line')}" if f.get("line") else (f.get("file") or "")
        print(f"   [{f.get('severity')}/{f.get('kind')}] {loc}")
        print(f"     claim: {f.get('claim')}")
        print(f"     {f.get('explanation')}")
        if f.get("suggestion"):
            print(f"     suggestion: {f.get('suggestion')}")
        if os.environ.get("GITHUB_ACTIONS") == "true":
            level = "error" if f.get("severity") == "error" else "warning"
            where = f"file={f['file']}" if f.get("file") else f"file={r.lens}"
            if f.get("line"):
                where += f",line={f['line']}"
            msg = gh_escape(f"[{r.lens}] {f.get('claim')}: {f.get('explanation')}")
            print(f"::{level} {where},title=lens {f.get('kind')}::{msg}")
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
                if r.cached:
                    verdict_cell = f"{ICON['cached']} cached pass"
                    time_cell = "—"
                    usage_cell = "—"
                elif r.verified_by == "witness" and r.verdict == "pass":
                    verdict_cell = f"{ICON['witness']} witness pass"
                    time_cell = f"{r.duration_s:.0f}s" if r.duration_s else "—"
                    usage_cell = format_usage(r.usage) or "—"
                else:
                    verdict_cell = f"{ICON.get(r.verdict, '?')} {r.verdict}"
                    time_cell = f"{r.duration_s:.0f}s" if r.duration_s else "—"
                    usage_cell = format_usage(r.usage) or "—"
                fh.write(f"| `{r.lens}` | {verdict_cell} | {time_cell} | {usage_cell} |\n")
            passed = sum(1 for r in results if r.verdict == "pass")
            n_cached = sum(1 for r in results if r.cached)
            n_witness = sum(1 for r in results if r.verified_by == "witness" and r.verdict == "pass")
            total_dt = sum(r.duration_s for r in results)
            total_usage = format_usage(sum_usage(results)) or "—"
            notes = []
            if n_cached:
                notes.append(f"{n_cached} cached")
            if n_witness:
                notes.append(f"{n_witness} witness")
            note_str = f" ({', '.join(notes)})" if notes else ""
            total_time = f"{total_dt:.0f}s" if total_dt else "—"
            fh.write(f"| **Total** | **{passed}/{len(results)} pass{note_str}** "
                     f"| **{total_time}** | **{total_usage}** |\n\n")
            for r in results:
                if r.cached:
                    icon = ICON["cached"]
                elif r.verified_by == "witness" and r.verdict == "pass":
                    icon = ICON["witness"]
                else:
                    icon = ICON.get(r.verdict, "?")
                fh.write(f"### {icon} `{r.lens}` — {r.verdict}\n\n{r.summary}\n\n")
                for f in r.findings:
                    loc = f"`{f.get('file')}:{f.get('line')}`" if f.get("file") else ""
                    fh.write(f"- **{f.get('severity')} / {f.get('kind')}** {loc}\n"
                             f"  - claim: {f.get('claim')}\n  - {f.get('explanation')}\n")
                    if f.get("suggestion"):
                        fh.write(f"  - suggestion: {f.get('suggestion')}\n")
                if r.cache.strip():
                    fh.write("\n<details><summary>Proposed lens cache update</summary>\n\n"
                             f"```markdown\n{r.cache.strip()}\n```\n</details>\n\n")


def cmd_status(ctx: Ctx, args) -> int:
    cache = ctx.load_pass_cache()
    for l in ctx.select(args.lens):
        fp = fingerprint(ctx.root, l, ctx.files)
        candidates: list[tuple[dict, str]] = []
        if isinstance(cache.get(l.path), dict):
            candidates.append((cache[l.path], "local"))
        for data, ref in ctx.pass_entries_for(l):
            if data.get("lens") and data.get("lens") != l.path:
                continue
            candidates.append((data, ref))
        fresh = next(((d, src) for d, src in candidates
                      if d.get("verdict") == "pass" and d.get("fingerprint") == fp), None)
        if fresh:
            hit, src = fresh
            label = _agent_label(hit.get("agent") or "?", hit.get("model"), hit.get("effort"))
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(hit.get("checked_at", 0)))
            src_note = "" if src == "local" else f", {src}"
            state = f"fresh (passed with {label} {when}{src_note})"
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
    out = {}
    for l in ctx.lenses:
        globs = ",".join(f"{l.folder}/{p}" if l.folder else p for p in l.scope)
        excl = ", ".join(f"`{p}`" for p in l.exclude)
        name = l.path[: -len(LENS_SUFFIX)].replace("/", "--")
        out[f"{COPILOT_DIR}/lens--{name}.instructions.md"] = (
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
    want = copilot_files(ctx)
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


def _caches_from_report(path: str) -> dict[str, str]:
    files = {}
    for r in json.loads(Path(path).read_text()):
        cp, text = r.get("cache_path") or "", r.get("cache") or ""
        lens = r.get("lens") or ""
        if not text.strip() or r.get("verdict") not in ("pass", "fail"):
            continue
        name = PurePosixPath(lens).name[: -len(LENS_SUFFIX)] if lens.endswith(LENS_SUFFIX) else ""
        parent = str(PurePosixPath(lens).parent)
        expected = ("" if parent == "." else parent + "/") + f"{META_DIR}/{name}{CACHE_SUFFIX}"
        if not name or cp != expected or not lcache.valid_cache_path(cp):
            print(f"skipping suspicious cache entry {cp!r} for {lens!r}", file=sys.stderr)
            continue
        files[cp] = text
    return files


def _passes_from_report(path: str) -> dict[str, str]:
    files = {}
    now = int(time.time())
    for r in json.loads(Path(path).read_text()):
        if r.get("verdict") != "pass" or r.get("cached"):
            continue
        lens = r.get("lens") or ""
        fp = r.get("fingerprint") or ""
        agent = r.get("agent") or ""
        if not (lens.endswith(LENS_SUFFIX) and isinstance(fp, str) and _SHA256_RE.match(fp)
                and isinstance(agent, str) and agent):
            continue
        name = PurePosixPath(lens).name[: -len(LENS_SUFFIX)]
        parent = str(PurePosixPath(lens).parent)
        pp = ("" if parent == "." else parent + "/") + f"{META_DIR}/{name}{PASS_SUFFIX}"
        if not name or not lcache.valid_pass_path(pp):
            print(f"skipping suspicious pass entry {pp!r} for {lens!r}", file=sys.stderr)
            continue
        commit = r.get("commit") or banner_commit(r.get("cache")) or ""
        if not isinstance(commit, str) or not lcache.COMMIT_RE.match(commit):
            commit = ""
        checked_at = r.get("checked_at")
        if not isinstance(checked_at, int) or isinstance(checked_at, bool):
            checked_at = now
        model = r.get("model") if isinstance(r.get("model"), str) and r.get("model") else None
        effort = r.get("effort") if isinstance(r.get("effort"), str) and r.get("effort") else None
        verified_by = r.get("verified_by") if isinstance(r.get("verified_by"), str) else ""
        judge_model = r.get("judge_model") if isinstance(r.get("judge_model"), str) and r.get("judge_model") else None
        judge_effort = (r.get("judge_effort")
                        if isinstance(r.get("judge_effort"), str) and r.get("judge_effort") else None)
        origin = "ci" if os.environ.get("GITHUB_ACTIONS") == "true" else "local"
        rec = _pass_record(
            lens, fp, agent, model, commit, checked_at,
            effort=effort, origin=origin, verified_by=verified_by,
            judge_model=judge_model, judge_effort=judge_effort,
        )
        files[pp] = json.dumps(rec, indent=1, sort_keys=True) + "\n"
    return files


def _witnesses_from_report(path: str) -> dict[str, str]:
    files = {}
    now = int(time.time())
    for r in json.loads(Path(path).read_text()):
        if r.get("verdict") != "pass" or r.get("cached"):
            continue
        lens = r.get("lens") or ""
        fp = r.get("fingerprint") or ""
        agent = r.get("agent") or ""
        evidence = sanitize_evidence(r.get("evidence"))
        if not (lens.endswith(LENS_SUFFIX) and isinstance(fp, str) and _SHA256_RE.match(fp)
                and isinstance(agent, str) and agent and evidence):
            continue
        name = PurePosixPath(lens).name[: -len(LENS_SUFFIX)]
        parent = str(PurePosixPath(lens).parent)
        wp = ("" if parent == "." else parent + "/") + f"{META_DIR}/{name}{WITNESS_SUFFIX}"
        if not name or not lcache.valid_witness_path(wp):
            print(f"skipping suspicious witness entry {wp!r} for {lens!r}", file=sys.stderr)
            continue
        commit = r.get("commit") or banner_commit(r.get("cache")) or ""
        if not isinstance(commit, str) or not lcache.COMMIT_RE.match(commit):
            commit = ""
        checked_at = r.get("checked_at")
        if not isinstance(checked_at, int) or isinstance(checked_at, bool):
            checked_at = now
        model = r.get("model") if isinstance(r.get("model"), str) and r.get("model") else None
        summary = r.get("summary") if isinstance(r.get("summary"), str) else ""
        rec = _witness_record(lens, fp, agent, model, commit, checked_at, summary, evidence)
        files[wp] = json.dumps(rec, indent=1, sort_keys=True) + "\n"
    return files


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
                files = {
                    **_caches_from_report(args.from_report),
                    **_passes_from_report(args.from_report),
                    **_witnesses_from_report(args.from_report),
                }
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
    path = Path(args.path)
    if not path.name.endswith(LENS_SUFFIX):
        path = path.with_name(path.name + LENS_SUFFIX)
    if path.exists():
        sys.exit(f"lens: {path} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    title = args.title or path.name[: -len(LENS_SUFFIX)].replace("-", " ").capitalize()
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
        add_range_args(p)
        if name == "check":
            p.add_argument("--agent", help="claude | codex | agy | cmd:<command> (default: $LENS_AGENT or auto)")
            p.add_argument("--model", help="model override (default: $LENS_MODEL)")
            p.add_argument("--effort", help="reasoning effort override for claude/agy (default: $LENS_EFFORT)")
            p.add_argument("--verify-witness", action="store_true",
                           help="verify pushed witnesses with a single tool-free judge call (escalates on doubt)")
            p.add_argument("--judge-model",
                           help="model override for --verify-witness judge (default: $LENS_JUDGE_MODEL or --model)")
            p.add_argument("--judge-effort",
                           help="effort override for --verify-witness judge (default: $LENS_JUDGE_EFFORT or --effort)")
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
