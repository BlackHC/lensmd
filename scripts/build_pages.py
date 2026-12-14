#!/usr/bin/env python3
"""Build a standalone static GitHub Pages site for docs/manifesto.md."""

from __future__ import annotations

import argparse
import html
import posixpath
import re
import shutil
import subprocess
from pathlib import Path

REPO_OWNER = "BlackHC"
REPO_NAME = "lensmd"
REPO_URL = f"https://github.com/{REPO_OWNER}/{REPO_NAME}"
REPO_BLOB_BASE = f"{REPO_URL}/blob/main"
PAGES_URL = f"https://{REPO_OWNER.lower()}.github.io/{REPO_NAME}/"

GITHUB_ICON_SVG = (
    '<svg class="chip-icon" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" fill="currentColor">'
    '<path d="M8 0C3.58 0 0 3.58 0 8c0 3.54 2.29 6.53 5.47 7.59.4.07.55-.17.55-.38 '
    '0-.19-.01-.82-.01-1.49-2.01.37-2.53-.49-2.69-.94-.09-.23-.48-.94-.82-1.13-.28-.15-.68-.52-.01-.53.63-.01 '
    '1.08.58 1.23.82.72 1.21 1.87.87 2.33.66.07-.52.28-.87.51-1.07-1.78-.2-3.64-.89-3.64-3.95 '
    '0-.87.31-1.59.82-2.15-.08-.2-.36-1.02.08-2.12 0 0 .67-.21 2.2.82.64-.18 1.32-.27 2-.27.68 0 '
    '1.36.09 2 .27 1.53-1.04 2.2-.82 2.2-.82.44 1.1.16 1.92.08 2.12.51.56.82 1.27.82 2.15 0 3.07-1.87 '
    '3.75-3.65 3.95.29.25.54.73.54 1.48 0 1.07-.01 1.93-.01 2.2 0 .21.15.46.55.38A8.013 8.013 0 0 0 16 '
    '8c0-4.42-3.58-8-8-8z"/></svg>'
)

STAR_ICON_SVG = (
    '<svg class="chip-icon" viewBox="0 0 16 16" width="15" height="15" aria-hidden="true" fill="currentColor">'
    '<path d="M8 .25a.75.75 0 0 1 .673.418l1.882 3.815 4.21.612a.75.75 0 0 1 .416 1.279l-3.046 2.97.719 '
    '4.192a.751.751 0 0 1-1.088.791L8 12.347l-3.766 1.98a.75.75 0 0 1-1.088-.79l.72-4.194L.818 '
    '6.374a.75.75 0 0 1 .416-1.28l4.21-.611L7.327.668A.75.75 0 0 1 8 .25Z"/></svg>'
)

CODE_ICON_SVG = (
    '<svg class="chip-icon" viewBox="0 0 16 16" width="15" height="15" aria-hidden="true" fill="currentColor">'
    '<path d="m11.28 3.22 4.25 4.25a.75.75 0 0 1 0 1.06l-4.25 4.25a.749.749 0 0 1-1.275-.326.749.749 '
    '0 0 1 .215-.734L13.94 8l-3.72-3.72a.749.749 0 0 1 .326-1.275.749.749 0 0 1 .734.215Zm-6.56 '
    '0a.751.751 0 0 1 1.042.018.751.751 0 0 1 .018 1.042L2.06 8l3.72 3.72a.749.749 0 0 1-.326 '
    '1.275.749.749 0 0 1-.734-.215L.47 8.53a.75.75 0 0 1 0-1.06Z"/></svg>'
)


def strip_html_comments_outside_fences(md: str) -> str:
    """Remove HTML comments from markdown without touching fenced code blocks."""
    out: list[str] = []
    in_fence = False
    fence_char = ""
    fence_len = 0
    buf: list[str] = []

    def flush_prose() -> None:
        if not buf:
            return
        chunk = "".join(buf)
        chunk = re.sub(r"<!--.*?-->", "", chunk, flags=re.S)
        # Clean up any double spaces created by removing an inline comment
        chunk = re.sub(r"([ \t]{2,})(?=\S)", " ", chunk)
        out.append(chunk)
        buf.clear()

    for line in md.splitlines(keepends=True):
        m = re.match(r"^[ \t]*(`{3,}|~{3,})", line)
        if not in_fence and m:
            flush_prose()
            in_fence = True
            fence_char = m.group(1)[0]
            fence_len = len(m.group(1))
            out.append(line)
        elif in_fence:
            out.append(line)
            if re.match(rf"^[ \t]*{re.escape(fence_char)}{{{fence_len},}}[ \t]*\r?\n?$", line):
                in_fence = False
        else:
            buf.append(line)

    flush_prose()
    return "".join(out)


def extract_front_header(md: str) -> tuple[str, str, str, str]:
    """Split H1 title, optional italic subtitle, optional italic byline, and body."""
    lines = md.splitlines()
    idx = 0

    def skip_blank(i: int) -> int:
        while i < len(lines) and not lines[i].strip():
            i += 1
        return i

    idx = skip_blank(idx)
    title = "Keep It in the Repo: Lenses and the Malleable Codebase"
    if idx < len(lines) and lines[idx].startswith("# "):
        title = lines[idx][2:].strip()
        idx += 1

    idx = skip_blank(idx)
    subtitle_md = ""
    if idx < len(lines) and lines[idx].startswith("*") and lines[idx].endswith("*") and not lines[idx].startswith("**"):
        subtitle_md = lines[idx].strip()[1:-1].strip()
        idx += 1

    idx = skip_blank(idx)
    byline_md = ""
    if idx < len(lines) and lines[idx].startswith("*Draft") or (
        idx < len(lines) and lines[idx].startswith("*") and "[" in lines[idx]
    ):
        byline_md = lines[idx].strip()
        idx += 1

    body = "\n".join(lines[idx:]).lstrip("\n")
    return title, subtitle_md, byline_md, body


def render_markdown(md: str) -> str:
    """Render Markdown to HTML using markdown-it-py, falling back to pandoc."""
    try:
        from markdown_it import MarkdownIt  # type: ignore

        renderer = MarkdownIt("commonmark", {"html": True, "typographer": False}).enable(
            ["table", "strikethrough"]
        )
        return renderer.render(md)
    except ImportError:
        pandoc = shutil.which("pandoc")
        if not pandoc:
            raise RuntimeError(
                "Neither 'markdown-it-py' nor 'pandoc' is available. "
                "Run with: uv run --with markdown-it-py python scripts/build_pages.py"
            )
        proc = subprocess.run(
            [pandoc, "-f", "gfm", "-t", "html5", "--wrap=none"],
            input=md,
            text=True,
            capture_output=True,
            check=True,
        )
        return proc.stdout


def rewrite_relative_links(rendered_html: str, source_rel_dir: str) -> str:
    """Rewrite repo-relative hrefs to live GitHub blob URLs."""

    def repl(match: re.Match[str]) -> str:
        prefix, href, suffix = match.group(1), match.group(2), match.group(3)
        if not href or href.startswith(("#", "http://", "https://", "mailto:")):
            return match.group(0)
        path_part, sep, frag = href.partition("#")
        joined = posixpath.normpath(posixpath.join(source_rel_dir, path_part))
        if joined.startswith(".."):
            return match.group(0)
        new_href = f"{REPO_BLOB_BASE}/{joined}{sep}{frag}"
        return f"{prefix}{new_href}{suffix}"

    return re.sub(r'(<a\b[^>]*\bhref=")([^"]+)(")', repl, rendered_html)


def slugify(text: str) -> str:
    plain = html.unescape(re.sub(r"<[^>]+>", "", text)).lower()
    plain = re.sub(r"[^a-z0-9\s-]", "", plain)
    plain = re.sub(r"[\s-]+", "-", plain).strip("-")
    return plain or "section"


def add_heading_anchors(rendered_html: str) -> str:
    """Ensure h2/h3 headings have clean IDs and subtle hover anchor links."""
    seen: dict[str, int] = {}

    def repl(match: re.Match[str]) -> str:
        tag = match.group(1)
        attrs = match.group(2) or ""
        inner = match.group(3)
        id_match = re.search(r'\bid="([^"]+)"', attrs)
        if id_match:
            slug = id_match.group(1)
        else:
            base = slugify(inner)
            count = seen.get(base, 0)
            seen[base] = count + 1
            slug = base if count == 0 else f"{base}-{count}"
            attrs = f'{attrs} id="{slug}"'
        anchor = f'<a class="heading-anchor" href="#{slug}" aria-label="Link to section">#</a>'
        return f"<{tag}{attrs}>{inner}{anchor}</{tag}>"

    return re.sub(r"<(h[23])(\b[^>]*)>(.*?)</\1>", repl, rendered_html, flags=re.S)


def render_chips_html(variant: str = "header") -> str:
    code_label = f"Code · {REPO_OWNER}/{REPO_NAME}" if variant == "header" else f"View {REPO_OWNER}/{REPO_NAME} on GitHub"
    return f"""<div class="chip-row chip-row--{variant}">
  <a class="chip chip--primary" href="{REPO_URL}" target="_blank" rel="noopener">
    {GITHUB_ICON_SVG}
    <span>{html.escape(code_label)}</span>
  </a>
  <a class="chip chip--star" href="{REPO_URL}" target="_blank" rel="noopener" title="Star {REPO_OWNER}/{REPO_NAME} on GitHub">
    {STAR_ICON_SVG}
    <span>Star on GitHub</span>
    <span class="star-count" data-star-count hidden></span>
  </a>
</div>"""


def build_html(source_path: Path, repo_root: Path) -> str:
    raw_md = source_path.read_text(encoding="utf-8")
    clean_md = strip_html_comments_outside_fences(raw_md)
    title, subtitle_md, byline_md, body_md = extract_front_header(clean_md)

    rel_dir = source_path.relative_to(repo_root).parent.as_posix()
    byline_html = render_markdown(byline_md).strip() if byline_md else ""
    body_html = render_markdown(body_md)

    byline_html = rewrite_relative_links(byline_html, rel_dir)
    body_html = rewrite_relative_links(body_html, rel_dir)
    body_html = add_heading_anchors(body_html)

    # Mark the first blockquote (TL;DR) for subtle callout styling
    body_html = re.sub(r"<blockquote>", '<blockquote class="tldr">', body_html, count=1)

    meta_desc = subtitle_md or "Why agentic coding increases the value of persisted intent, and how to keep prose rules and code from drifting apart."

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)} — {REPO_NAME}</title>
  <meta name="description" content="{html.escape(meta_desc)}">
  <meta property="og:title" content="{html.escape(title)}">
  <meta property="og:description" content="{html.escape(meta_desc)}">
  <meta property="og:type" content="article">
  <meta property="og:url" content="{PAGES_URL}">
  <meta name="twitter:card" content="summary">
  <meta name="twitter:title" content="{html.escape(title)}">
  <meta name="twitter:description" content="{html.escape(meta_desc)}">
  <link rel="canonical" href="{PAGES_URL}">
  <script>
    (function () {{
      var saved = localStorage.getItem("lensmd-theme");
      if (saved === "light" || saved === "dark") {{
        document.documentElement.setAttribute("data-theme", saved);
      }}
    }})();
  </script>
  <style>
    :root {{
      --bg: #ffffff;
      --bg-subtle: #f6f8fa;
      --bg-code: #f3f5f7;
      --text: #1b1f23;
      --text-muted: #57606a;
      --border: #d8dee4;
      --accent: #0969da;
      --accent-hover: #0550ae;
      --star: #d4a72c;
      --chip-bg: #ffffff;
      --chip-hover: #f3f4f6;
      --chip-primary-bg: #1b1f23;
      --chip-primary-text: #ffffff;
      --chip-primary-hover: #32383f;
      --tldr-bg: #f6f8fa;
      --tldr-border: #0969da;
    }}

    @media (prefers-color-scheme: dark) {{
      :root:not([data-theme="light"]) {{
        --bg: #0d1117;
        --bg-subtle: #161b22;
        --bg-code: #161b22;
        --text: #e6edf3;
        --text-muted: #8b949e;
        --border: #30363d;
        --accent: #58a6ff;
        --accent-hover: #79c0ff;
        --star: #e3b341;
        --chip-bg: #161b22;
        --chip-hover: #21262d;
        --chip-primary-bg: #f0f6fc;
        --chip-primary-text: #0d1117;
        --chip-primary-hover: #d0d7de;
        --tldr-bg: #161b22;
        --tldr-border: #58a6ff;
      }}
    }}

    :root[data-theme="dark"] {{
      --bg: #0d1117;
      --bg-subtle: #161b22;
      --bg-code: #161b22;
      --text: #e6edf3;
      --text-muted: #8b949e;
      --border: #30363d;
      --accent: #58a6ff;
      --accent-hover: #79c0ff;
      --star: #e3b341;
      --chip-bg: #161b22;
      --chip-hover: #21262d;
      --chip-primary-bg: #f0f6fc;
      --chip-primary-text: #0d1117;
      --chip-primary-hover: #d0d7de;
      --tldr-bg: #161b22;
      --tldr-border: #58a6ff;
    }}

    * {{
      box-sizing: border-box;
    }}

    html {{
      scroll-behavior: smooth;
    }}

    body {{
      margin: 0;
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
      font-size: 17px;
      line-height: 1.68;
      -webkit-font-smoothing: antialiased;
    }}

    .topbar {{
      border-bottom: 1px solid var(--border);
      background: var(--bg);
      position: sticky;
      top: 0;
      z-index: 10;
    }}

    .topbar-inner {{
      max-width: 760px;
      margin: 0 auto;
      padding: 0.7rem 1.25rem;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 0.75rem;
    }}

    .brand {{
      display: inline-flex;
      align-items: center;
      gap: 0.45rem;
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 0.95rem;
      font-weight: 600;
      color: var(--text);
      text-decoration: none;
    }}

    .brand:hover {{
      color: var(--accent);
    }}

    .topbar-actions {{
      display: flex;
      align-items: center;
      gap: 0.5rem;
      flex-wrap: wrap;
    }}

    .chip-row {{
      display: flex;
      flex-wrap: wrap;
      align-items: center;
      gap: 0.6rem;
    }}

    .chip-row--header {{
      margin-top: 1.15rem;
    }}

    .chip {{
      display: inline-flex;
      align-items: center;
      gap: 0.42rem;
      padding: 0.38rem 0.8rem;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--chip-bg);
      color: var(--text);
      font-size: 0.875rem;
      font-weight: 500;
      line-height: 1.2;
      text-decoration: none;
      transition: background 0.15s ease, border-color 0.15s ease;
    }}

    .chip:hover {{
      background: var(--chip-hover);
      text-decoration: none;
    }}

    .chip--compact {{
      padding: 0.28rem 0.65rem;
      font-size: 0.82rem;
    }}

    .chip--primary {{
      background: var(--chip-primary-bg);
      color: var(--chip-primary-text);
      border-color: var(--chip-primary-bg);
    }}

    .chip--primary:hover {{
      background: var(--chip-primary-hover);
      border-color: var(--chip-primary-hover);
      color: var(--chip-primary-text);
    }}

    .chip--star .chip-icon {{
      color: var(--star);
    }}

    .star-count {{
      padding-left: 0.42rem;
      margin-left: 0.12rem;
      border-left: 1px solid var(--border);
      color: var(--text-muted);
      font-variant-numeric: tabular-nums;
    }}

    .theme-toggle {{
      display: inline-flex;
      align-items: center;
      justify-content: center;
      width: 30px;
      height: 30px;
      border-radius: 999px;
      border: 1px solid var(--border);
      background: var(--chip-bg);
      color: var(--text-muted);
      cursor: pointer;
      font-size: 0.85rem;
      padding: 0;
    }}

    .theme-toggle:hover {{
      background: var(--chip-hover);
      color: var(--text);
    }}

    main {{
      max-width: 760px;
      margin: 0 auto;
      padding: 2.5rem 1.25rem 4.5rem;
    }}

    .article-header {{
      margin-bottom: 1.75rem;
    }}

    h1 {{
      margin: 0 0 0.65rem;
      font-size: clamp(1.85rem, 4vw, 2.35rem);
      line-height: 1.2;
      letter-spacing: -0.02em;
    }}

    .subtitle {{
      margin: 0 0 0.75rem;
      font-size: 1.12rem;
      line-height: 1.45;
      color: var(--text-muted);
      font-style: italic;
    }}

    .byline {{
      font-size: 0.92rem;
      color: var(--text-muted);
    }}

    .byline p {{
      margin: 0;
    }}

    h2 {{
      margin: 2.5rem 0 0.9rem;
      font-size: 1.45rem;
      line-height: 1.3;
      letter-spacing: -0.015em;
      padding-bottom: 0.35rem;
      border-bottom: 1px solid var(--border);
    }}

    h3 {{
      margin: 1.9rem 0 0.65rem;
      font-size: 1.15rem;
      line-height: 1.35;
    }}

    .heading-anchor {{
      margin-left: 0.45rem;
      color: var(--text-muted);
      opacity: 0;
      text-decoration: none;
      font-weight: 400;
      transition: opacity 0.15s ease;
    }}

    h2:hover .heading-anchor,
    h3:hover .heading-anchor,
    .heading-anchor:focus {{
      opacity: 0.75;
    }}

    p {{
      margin: 0 0 1.05rem;
    }}

    a {{
      color: var(--accent);
      text-decoration: none;
    }}

    a:hover {{
      color: var(--accent-hover);
      text-decoration: underline;
    }}

    hr {{
      border: 0;
      border-top: 1px solid var(--border);
      margin: 2rem 0;
    }}

    blockquote {{
      margin: 1.4rem 0;
      padding: 0.85rem 1.1rem;
      border-left: 3px solid var(--border);
      background: var(--bg-subtle);
      border-radius: 0 8px 8px 0;
    }}

    blockquote.tldr {{
      border-left-color: var(--tldr-border);
      background: var(--tldr-bg);
    }}

    blockquote p:last-child {{
      margin-bottom: 0;
    }}

    ul, ol {{
      margin: 0 0 1.15rem;
      padding-left: 1.5rem;
    }}

    li {{
      margin-bottom: 0.45rem;
    }}

    li > p:last-child {{
      margin-bottom: 0;
    }}

    code {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
      font-size: 0.87em;
      background: var(--bg-code);
      padding: 0.14em 0.36em;
      border-radius: 4px;
    }}

    pre {{
      margin: 1.1rem 0 1.35rem;
      padding: 0.95rem 1.1rem;
      overflow-x: auto;
      background: var(--bg-code);
      border: 1px solid var(--border);
      border-radius: 8px;
      line-height: 1.5;
    }}

    pre code {{
      background: transparent;
      padding: 0;
      font-size: 0.84rem;
    }}

    .footer-card {{
      margin-top: 3rem;
      padding: 1.25rem 1.35rem;
      border: 1px solid var(--border);
      border-radius: 10px;
      background: var(--bg-subtle);
      display: flex;
      flex-direction: column;
      gap: 0.85rem;
    }}

    .footer-card p {{
      margin: 0;
      font-size: 0.95rem;
      color: var(--text-muted);
    }}

    .footer-links {{
      margin-top: 1.5rem;
      font-size: 0.86rem;
      color: var(--text-muted);
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      gap: 0.75rem;
    }}

    @media (max-width: 560px) {{
      body {{
        font-size: 16px;
      }}
      main {{
        padding-top: 1.75rem;
      }}
      .topbar-code-text {{
        display: none;
      }}
    }}
  </style>
</head>
<body>
  <header class="topbar">
    <div class="topbar-inner">
      <a class="brand" href="{REPO_URL}" target="_blank" rel="noopener">
        {CODE_ICON_SVG}
        <span>{REPO_OWNER}/{REPO_NAME}</span>
      </a>
      <div class="topbar-actions">
        <a class="chip chip--compact" href="{REPO_URL}" target="_blank" rel="noopener">
          {GITHUB_ICON_SVG}
          <span class="topbar-code-text">Code</span>
        </a>
        <a class="chip chip--compact chip--star" href="{REPO_URL}" target="_blank" rel="noopener" title="Star {REPO_OWNER}/{REPO_NAME} on GitHub">
          {STAR_ICON_SVG}
          <span>Star</span>
          <span class="star-count" data-star-count hidden></span>
        </a>
        <button class="theme-toggle" id="theme-toggle" type="button" aria-label="Toggle color theme" title="Toggle color theme">◐</button>
      </div>
    </div>
  </header>

  <main>
    <article>
      <div class="article-header">
        <h1>{html.escape(title)}</h1>
        {f'<p class="subtitle">{html.escape(subtitle_md)}</p>' if subtitle_md else ''}
        {f'<div class="byline">{byline_html}</div>' if byline_html else ''}
        {render_chips_html("header")}
      </div>
      {body_html}
    </article>

    <aside class="footer-card" aria-label="Repository links">
      <p><strong>{REPO_NAME}</strong> is a small, zero-dependency Python CLI prototype for checking <code>*.lens.md</code> files locally and in CI.</p>
      {render_chips_html("footer")}
    </aside>

    <footer class="footer-links">
      <span>By <a href="https://www.blackhc.net/">Andreas Kirsch</a></span>
      <span><a href="{REPO_BLOB_BASE}/docs/manifesto.md" target="_blank" rel="noopener">View source (docs/manifesto.md)</a></span>
    </footer>
  </main>

  <script>
    (function () {{
      var btn = document.getElementById("theme-toggle");
      if (btn) {{
        btn.addEventListener("click", function () {{
          var root = document.documentElement;
          var current = root.getAttribute("data-theme");
          var prefersDark = window.matchMedia("(prefers-color-scheme: dark)").matches;
          var next = current ? (current === "dark" ? "light" : "dark") : (prefersDark ? "light" : "dark");
          root.setAttribute("data-theme", next);
          localStorage.setItem("lensmd-theme", next);
        }});
      }}

      fetch("https://api.github.com/repos/{REPO_OWNER}/{REPO_NAME}", {{
        headers: {{ Accept: "application/vnd.github+json" }}
      }})
        .then(function (r) {{ return r.ok ? r.json() : null; }})
        .then(function (data) {{
          if (!data || typeof data.stargazers_count !== "number") return;
          var text = data.stargazers_count.toLocaleString();
          document.querySelectorAll("[data-star-count]").forEach(function (el) {{
            el.textContent = text;
            el.hidden = false;
          }});
        }})
        .catch(function () {{}});
    }})();
  </script>
</body>
</html>
"""


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the GitHub Pages site from docs/manifesto.md.")
    parser.add_argument("--source", type=Path, default=Path("docs/manifesto.md"))
    parser.add_argument("--output", type=Path, default=Path("_site"))
    args = parser.parse_args()

    repo_root = Path(__file__).resolve().parent.parent
    source_path = (repo_root / args.source).resolve() if not args.source.is_absolute() else args.source.resolve()
    out_dir = (repo_root / args.output).resolve() if not args.output.is_absolute() else args.output.resolve()

    out_dir.mkdir(parents=True, exist_ok=True)
    rendered = build_html(source_path, repo_root)
    (out_dir / "index.html").write_text(rendered, encoding="utf-8")
    (out_dir / ".nojekyll").write_text("", encoding="utf-8")
    print(f"Built {out_dir / 'index.html'} ({len(rendered)} bytes)")


if __name__ == "__main__":
    main()
