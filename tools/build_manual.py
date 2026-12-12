#!/usr/bin/env python3
"""Build an HTML guide from a Markdown file (default: docs/manual.md -> docs/manual.html).

Usage (from the repository root):
    uv run --no-project --with markdown==3.7 python tools/build_manual.py
    uv run --no-project --with markdown==3.7 python tools/build_manual.py \
        --src docs/stages.md --out docs/stages.html --title "Wan2.2-lora — 3 сценария"

The HTML keeps the same content as the Markdown, adds a sidebar table of contents,
copy buttons on commands, [ПК]/[ПОД] badges and renders the ```mermaid blocks.
"""
import argparse
import html
import re
from pathlib import Path

import markdown
from markdown.extensions.toc import slugify_unicode

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "docs" / "manual.md"
OUT = ROOT / "docs" / "manual.html"
MERMAID_JS = "https://cdn.jsdelivr.net/npm/mermaid@10.9.1/dist/mermaid.min.js"

TEMPLATE = """<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
/* Layout: sticky table of contents on the left, one reading column on the right */
:root {
  --bg: #f5f6f8; --surface: #ffffff; --fg: #1a2030; --muted: #5d6879; --line: #d5dbe4;
  --accent: #1f6feb; --code-bg: #eef1f5; --code-fg: #1a2030;
  --pc: #0e7c74; --pc-bg: #e3f4f1; --pod: #8a4b08; --pod-bg: #fff1dd;
  --font: system-ui, -apple-system, "Segoe UI", Roboto, "Noto Sans", sans-serif;
  --mono: "JetBrains Mono", "DejaVu Sans Mono", ui-monospace, Menlo, Consolas, monospace;
}
@media (prefers-color-scheme: dark) {
  :root:not([data-theme="light"]) {
    --bg: #12151b; --surface: #1a1f27; --fg: #e4e8ef; --muted: #9aa4b3; --line: #343c4a;
    --accent: #6ea8fe; --code-bg: #0f1318; --code-fg: #dfe5ee;
    --pc: #45c9b6; --pc-bg: #12302c; --pod: #f2a443; --pod-bg: #33240f;
    color-scheme: dark;
  }
}
:root[data-theme="dark"] {
  --bg: #12151b; --surface: #1a1f27; --fg: #e4e8ef; --muted: #9aa4b3; --line: #343c4a;
  --accent: #6ea8fe; --code-bg: #0f1318; --code-fg: #dfe5ee;
  --pc: #45c9b6; --pc-bg: #12302c; --pod: #f2a443; --pod-bg: #33240f;
  color-scheme: dark;
}
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg); font: 16px/1.6 var(--font); }
.layout { display: grid; grid-template-columns: 290px minmax(0, 1fr); max-width: 1320px; margin: 0 auto; }
nav.toc { position: sticky; top: 0; height: 100vh; overflow-y: auto; padding: 28px 18px 40px 24px;
  border-right: 1px solid var(--line); font-size: 14px; }
nav.toc .title { font-weight: 700; font-size: 15px; margin-bottom: 12px; }
nav.toc ul { list-style: none; margin: 0; padding-left: 12px; }
nav.toc > div > ul { padding-left: 0; }
nav.toc li { margin: 4px 0; }
nav.toc a { color: var(--muted); text-decoration: none; }
nav.toc a:hover, nav.toc a.active { color: var(--accent); }
main { padding: 28px max(20px, env(safe-area-inset-right, 0px)) 80px max(20px, env(safe-area-inset-left, 0px)); min-width: 0; }
article { max-width: 900px; }
h1 { font-size: 34px; line-height: 1.15; margin: 8px 0 18px; text-wrap: balance; }
h2 { font-size: 25px; margin: 52px 0 14px; padding-top: 14px; border-top: 1px solid var(--line); text-wrap: balance; }
h3 { font-size: 19px; margin: 30px 0 10px; }
a { color: var(--accent); }
hr { display: none; }
p, li { max-width: 78ch; }
code { font-family: var(--mono); font-size: .9em; background: var(--code-bg); padding: 1px 5px; border-radius: 4px; }
pre { position: relative; background: var(--code-bg); color: var(--code-fg); border: 1px solid var(--line);
  border-radius: 10px; padding: 14px 16px; overflow-x: auto; font: 13.5px/1.55 var(--mono); }
pre code { background: none; padding: 0; font-size: inherit; }
pre.mermaid { background: var(--surface); text-align: center; font-family: var(--font); }
.copy { position: absolute; top: 8px; right: 8px; font: 12px var(--font); padding: 3px 10px; border-radius: 6px;
  border: 1px solid var(--line); background: var(--surface); color: var(--muted); cursor: pointer; opacity: .85; }
.copy:hover, .copy:focus-visible { opacity: 1; color: var(--accent); outline: 2px solid var(--accent); }
.table-wrap { overflow-x: auto; margin: 14px 0; }
table { border-collapse: collapse; width: 100%; font-size: 14.5px; background: var(--surface); }
th, td { border: 1px solid var(--line); padding: 7px 10px; text-align: left; vertical-align: top; }
th { background: var(--code-bg); }
blockquote { margin: 14px 0; padding: 8px 16px; border-left: 4px solid var(--accent); background: var(--surface); }
.badge { display: inline-block; font: 700 12px/1 var(--font); padding: 4px 7px; border-radius: 6px; letter-spacing: .03em;
  vertical-align: 2px; }
.badge.pc { color: var(--pc); background: var(--pc-bg); }
.badge.pod { color: var(--pod); background: var(--pod-bg); }
li.task { list-style: none; margin-left: -1.2em; }
li.task::before { content: "☐"; margin-right: .5em; color: var(--muted); }
.theme { position: fixed; top: 12px; right: max(12px, env(safe-area-inset-right, 0px)); font: 13px var(--font);
  padding: 5px 10px; border-radius: 8px; border: 1px solid var(--line); background: var(--surface); color: var(--fg); cursor: pointer; }
@media (max-width: 900px) {
  .layout { grid-template-columns: 1fr; }
  nav.toc { position: static; height: auto; border-right: 0; border-bottom: 1px solid var(--line); padding: 20px 16px; }
  h1 { font-size: 27px; }
}
@media (prefers-reduced-motion: reduce) { * { scroll-behavior: auto !important; } }
html { scroll-behavior: smooth; }
</style>
</head>
<body>
<button class="theme" id="theme" type="button">Тема</button>
<div class="layout">
<nav class="toc"><div class="title">Содержание</div>__TOC__</nav>
<main><article>
__BODY__
</article></main>
</div>
<script src="__MERMAID__"></script>
<script>
(function () {
  // Theme toggle (remembered per browser, page works without storage too).
  var root = document.documentElement, btn = document.getElementById("theme");
  try { var t = localStorage.getItem("manual-theme"); if (t) root.dataset.theme = t; } catch (e) {}
  function isDark() {
    return root.dataset.theme ? root.dataset.theme === "dark" : matchMedia("(prefers-color-scheme: dark)").matches;
  }
  btn.onclick = function () {
    root.dataset.theme = isDark() ? "light" : "dark";
    try { localStorage.setItem("manual-theme", root.dataset.theme); } catch (e) {}
    location.reload();
  };
  // Copy buttons on command blocks.
  document.querySelectorAll("pre > code").forEach(function (code) {
    var b = document.createElement("button");
    b.className = "copy"; b.type = "button"; b.textContent = "Копировать";
    b.onclick = function () {
      var text = code.innerText;
      var done = function () { b.textContent = "Скопировано"; setTimeout(function () { b.textContent = "Копировать"; }, 1500); };
      if (navigator.clipboard) {
        navigator.clipboard.writeText(text).then(done, function () { select(code); });
      } else { select(code); }
    };
    code.parentNode.appendChild(b);
  });
  function select(el) { var r = document.createRange(); r.selectNodeContents(el); var s = getSelection(); s.removeAllRanges(); s.addRange(r); }
  // Highlight the current section in the table of contents.
  var links = Array.prototype.slice.call(document.querySelectorAll("nav.toc a"));
  var heads = links.map(function (a) { return document.getElementById(decodeURIComponent(a.hash.slice(1))); });
  addEventListener("scroll", function () {
    var i = heads.length - 1;
    while (i > 0 && heads[i] && heads[i].getBoundingClientRect().top > 120) i--;
    links.forEach(function (a, k) { a.classList.toggle("active", k === i); });
  }, { passive: true });
  // Diagrams (needs internet for the mermaid script; without it the diagram source stays visible).
  if (window.mermaid) {
    mermaid.initialize({ startOnLoad: false, theme: isDark() ? "dark" : "default", securityLevel: "strict",
                         flowchart: { htmlLabels: true, curve: "basis" } });
    mermaid.run({ querySelector: "pre.mermaid" });
  }
})();
</script>
</body>
</html>
"""


LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+\.)\s")


def github_like(text):
    """Python-Markdown needs a blank line before a list or a table; GitHub does not. Add it."""
    out, in_fence, prev = [], False, ""
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_fence = not in_fence
        elif not in_fence and prev.strip():
            starts_list = LIST_ITEM.match(line) and not LIST_ITEM.match(prev) and not prev.startswith((" ", "\t"))
            starts_table = line.startswith("|") and not prev.startswith("|")
            if starts_list or starts_table:
                out.append("")
        out.append(line)
        prev = line
    return "\n".join(out) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--src", type=Path, default=SRC, help="Markdown file (default: docs/manual.md)")
    parser.add_argument("--out", type=Path, default=OUT, help="HTML file (default: docs/manual.html)")
    parser.add_argument("--title", default="Wan2.2-lora — руководство", help="page title")
    args = parser.parse_args()
    src = args.src if args.src.is_absolute() else ROOT / args.src
    out = args.out if args.out.is_absolute() else ROOT / args.out

    md = markdown.Markdown(
        extensions=["tables", "fenced_code", "sane_lists", "toc"],
        extension_configs={"toc": {"slugify": slugify_unicode, "toc_depth": "2-3"}},
    )
    body = md.convert(github_like(src.read_text(encoding="utf-8")))

    # ```mermaid blocks -> <pre class="mermaid"> for mermaid.js
    body = re.sub(
        r'<pre><code class="language-mermaid">(.*?)</code></pre>',
        lambda m: f'<pre class="mermaid">{m.group(1)}</pre>',
        body,
        flags=re.DOTALL,
    )
    # [ПК] / [ПОД] markers -> badges (only where they are bold labels in the text)
    body = body.replace("<strong>[ПК]</strong>", '<span class="badge pc">ПК</span>')
    body = body.replace("<strong>[ПОД]</strong>", '<span class="badge pod">ПОД</span>')
    # "- [ ] item" checklists -> task items
    body = re.sub(r"<li>\[ \]\s*", '<li class="task">', body)
    # wide tables scroll inside their own box on phones
    body = body.replace("<table>", '<div class="table-wrap"><table>').replace("</table>", "</table></div>")

    page = (TEMPLATE.replace("__TITLE__", html.escape(args.title))
                    .replace("__TOC__", md.toc)
                    .replace("__BODY__", body)
                    .replace("__MERMAID__", html.escape(MERMAID_JS)))
    out.write_text(page, encoding="utf-8")
    print(f"written {out.relative_to(ROOT) if out.is_relative_to(ROOT) else out} ({len(page) // 1024} KB)")


if __name__ == "__main__":
    main()
