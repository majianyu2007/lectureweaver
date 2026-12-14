"""Markdown -> HTML -> PDF rendering engine for ``lw export``.

Features:
* ``markdown-it-py`` (CommonMark + GFM tables & strikethrough)
* Math protector for ``$...$`` and ``$$...$$`` BEFORE Markdown parsing so
  underscores, asterisks, and backslashes inside LaTeX (``aligned``,
  ``bmatrix``, ``cases``, ``\\bowtie``, ``\\boxed``, ...) are never mangled
* 100% offline KaTeX rendering using minimal vendored assets under
  ``src/lectureweaver/assets/katex/`` (zero CDN requests)
* Full Obsidian callout rendering (``tip``, ``warning``, ``quote``, ``info``,
  ``note``, ``question``, folded ``-`` and expanded ``+``)
* Pygments syntax highlighting with line wrapping (never clips PDF edges)
* Four publication-grade CSS themes: ``clean``, ``academic``, ``warm``, ``compact``
* Playwright Chromium PDF generation with native outline bookmarks
  (``outline=True``), headers/footers, page numbers, and ``pypdf`` metadata
"""

from __future__ import annotations

import base64
import html
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from markdown_it import MarkdownIt
from pygments import highlight as pygments_highlight
from pygments.formatters import HtmlFormatter
from pygments.lexers import TextLexer, get_lexer_by_name
from pygments.util import ClassNotFound

KATEX_DIR = Path(__file__).resolve().parent / "assets" / "katex"

THEMES = ("clean", "academic", "warm", "compact")
PAGE_SIZES = ("A4", "Letter", "B5", "A5")
MARGIN_PRESETS: dict[str, str] = {
    "compact": "12mm",
    "normal": "18mm",
    "wide": "24mm",
}


class ExportRenderError(Exception):
    """Raised when HTML/PDF rendering fails."""


@dataclass
class RenderOptions:
    theme: str = "clean"
    page_size: str = "A4"
    margin: str = "18mm"
    font_size: str = "10.5pt"
    line_height: float = 1.68
    cover: bool = True
    toc: bool = True
    page_break: str = "lecture"  # lecture | none
    header_footer: bool = True
    page_numbers: bool = True
    math_mode: str = "katex"  # katex | plain
    expand_callouts: bool = True
    title: str = ""
    subtitle: str = ""
    author: str = ""
    course_name: str = ""
    term: str = ""
    meta_items: list[tuple[str, str]] = field(default_factory=list)
    browser: str | None = None


@dataclass
class NoteSection:
    anchor: str
    title: str
    eyebrow: str  # e.g. "2026-12-09 · 第 14 周" or "专题笔记"
    markdown: str
    kind: str = "lecture"  # guide | lecture | review | topic | cards | explain
    headings: list[tuple[int, str, str]] = field(default_factory=list)  # (level, id, text)


@dataclass
class HtmlBuildResult:
    html: str
    has_math: bool
    toc_entries: list[dict[str, Any]]
    outline_titles: list[str] = field(default_factory=list)


@dataclass
class PdfRenderResult:
    path: Path
    pages: int
    math_errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


# ------------------------------------------------------------------ KaTeX assets
def katex_available() -> bool:
    return (KATEX_DIR / "katex.min.js").is_file() and (KATEX_DIR / "katex.min.css").is_file()


_KATEX_INLINE_CSS_CACHE: str | None = None
_KATEX_JS_CACHE: str | None = None


def _katex_js() -> str:
    global _KATEX_JS_CACHE
    if _KATEX_JS_CACHE is None:
        _KATEX_JS_CACHE = (KATEX_DIR / "katex.min.js").read_text("utf-8")
    return _KATEX_JS_CACHE


def _katex_inline_css() -> str:
    """Return katex.min.css with all woff2 fonts embedded as base64 data URIs."""
    global _KATEX_INLINE_CSS_CACHE
    if _KATEX_INLINE_CSS_CACHE is not None:
        return _KATEX_INLINE_CSS_CACHE
    raw = (KATEX_DIR / "katex.min.css").read_text("utf-8")

    def _embed_font(m: re.Match[str]) -> str:
        rel = m.group(1)
        fp = KATEX_DIR / rel
        if not fp.is_file():
            return m.group(0)
        b64 = base64.b64encode(fp.read_bytes()).decode("ascii")
        return f"url(data:font/woff2;base64,{b64})"

    _KATEX_INLINE_CSS_CACHE = re.sub(r"url\((fonts/[^)]+\.woff2)\)", _embed_font, raw)
    return _KATEX_INLINE_CSS_CACHE


# ------------------------------------------------------------------ Callout metadata
_CALLOUT_META: dict[str, tuple[str, str, str]] = {
    # canonical -> (css_class, default_title, svg_icon)
    "tip": (
        "tip",
        "AI 补充",
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18h6"/><path d="M10 22h4"/><path d="M12 2a7 7 0 0 0-4 12.7V17h8v-2.3A7 7 0 0 0 12 2z"/></svg>',
    ),
    "warning": (
        "warning",
        "注意",
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>',
    ),
    "quote": (
        "quote",
        "资料引用",
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 21c3 0 7-1 7-8V5c0-1.25-.756-2.017-2-2H4c-1.25 0-2 .75-2 1.972V11c0 1.25.75 2 2 2 1 0 1 0 1 1v1c0 1-1 2-2 2s-1 .008-1 1.031V21z"/><path d="M15 21c3 0 7-1 7-8V5c0-1.25-.757-2.017-2-2h-4c-1.25 0-2 .75-2 1.972V11c0 1.25.75 2 2 2h.75c0 2.25.25 4-2.75 4v3z"/></svg>',
    ),
    "info": (
        "info",
        "来源与说明",
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12"/><line x1="12" y1="8" x2="12.01" y2="8"/></svg>',
    ),
    "question": (
        "question",
        "自测思考",
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3"/><line x1="12" y1="17" x2="12.01" y2="17"/></svg>',
    ),
    "note": (
        "note",
        "备注",
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>',
    ),
}

_CALLOUT_ALIASES: dict[str, str] = {
    "tip": "tip",
    "hint": "tip",
    "important": "tip",
    "success": "tip",
    "check": "tip",
    "warning": "warning",
    "caution": "warning",
    "attention": "warning",
    "danger": "warning",
    "error": "warning",
    "bug": "warning",
    "quote": "quote",
    "cite": "quote",
    "info": "info",
    "abstract": "info",
    "summary": "info",
    "tldr": "info",
    "question": "question",
    "faq": "question",
    "help": "question",
    "note": "note",
    "example": "note",
    "todo": "note",
}


# ------------------------------------------------------------------ Math & Markdown parsing
_FENCE_RE = re.compile(r"(^[ \t]*```[^\n]*\n.*?^[ \t]*```[ \t]*$|^[ \t]*~~~[^\n]*\n.*?^[ \t]*~~~[ \t]*$)", re.M | re.S)
_INLINE_CODE_RE = re.compile(r"(`+)(?:(?!\1).)+?\1")
_DISPLAY_MATH_RE = re.compile(r"(?<!\\)\$\$([\s\S]+?)(?<!\\)\$\$")
# Inline math: $...$ without leading/trailing whitespace inside, single line, not $$
_INLINE_MATH_RE = re.compile(r"(?<!\\)(?<!\$)\$(?!\$)(?!\s)([^\n$]+?)(?<!\s)(?<!\\)\$(?!\$)(?!\d)")
_CALLOUT_START_RE = re.compile(r"^>[ \t]*\[!([A-Za-z0-9_-]+)\]([+-])?(?:[ \t]+(.*))?$")


def _clean_latex(tex: str, display: bool) -> str:
    """Normalize LaTeX extracted from Markdown (e.g. strip stray blockquote markers)."""
    if display:
        lines = [re.sub(r"^[ \t]*>[ \t]?", "", ln) for ln in tex.splitlines()]
        return "\n".join(lines).strip()
    return tex.strip()


def _protect_math(md_text: str, math_store: list[tuple[bool, str]]) -> str:
    """Protect LaTeX math spans before Markdown parsing while ignoring code spans/blocks."""
    code_stash: list[str] = []

    def _stash_code(m: re.Match[str]) -> str:
        idx = len(code_stash)
        code_stash.append(m.group(0))
        return f"LWCODESTASH{idx}Z"

    text = _FENCE_RE.sub(_stash_code, md_text)
    text = _INLINE_CODE_RE.sub(_stash_code, text)

    def _stash_display(m: re.Match[str]) -> str:
        idx = len(math_store)
        math_store.append((True, _clean_latex(m.group(1), display=True)))
        return f"LWMATHBLOCK{idx}Z"

    def _stash_inline(m: re.Match[str]) -> str:
        inner = m.group(1)
        # Guard against obvious plain currency like "$100" matched across line (already guarded by no \n)
        idx = len(math_store)
        math_store.append((False, _clean_latex(inner, display=False)))
        return f"LWMATHINLINE{idx}Z"

    text = _DISPLAY_MATH_RE.sub(_stash_display, text)
    text = _INLINE_MATH_RE.sub(_stash_inline, text)

    # Restore code blocks/spans so markdown-it renders & highlights them normally
    for idx in range(len(code_stash) - 1, -1, -1):
        text = text.replace(f"LWCODESTASH{idx}Z", code_stash[idx])
    return text


def _restore_math_html(rendered_html: str, math_store: list[tuple[bool, str]], math_mode: str) -> str:
    """Restore math placeholders into KaTeX-ready DOM nodes or plain fallback spans."""
    out = rendered_html
    for idx, (is_display, tex) in enumerate(math_store):
        esc = html.escape(tex, quote=True)
        if is_display:
            token = f"LWMATHBLOCK{idx}Z"
            if math_mode == "plain":
                block_el = f'<div class="lw-math-plain-block"><code>{esc}</code></div>'
                inline_block_el = f'<span class="lw-math-plain-block"><code>{esc}</code></span>'
            else:
                block_el = f'<div class="lw-math-block" data-tex="{esc}"></div>'
                inline_block_el = f'<span class="lw-math-display" data-tex="{esc}"></span>'
            # Unwrap <p>TOKEN</p> into clean block div; keep inline-safe span inside lists/paragraphs
            out = re.sub(rf"<p>\s*{token}\s*</p>", lambda _m: block_el, out)
            out = out.replace(token, inline_block_el)
        else:
            token = f"LWMATHINLINE{idx}Z"
            if math_mode == "plain":
                el = f'<code class="lw-math-plain-inline">{esc}</code>'
            else:
                el = f'<span class="lw-math-inline" data-tex="{esc}"></span>'
            out = out.replace(token, el)
    return out


def _highlight_code(code: str, lang: str, _attrs: str) -> str:
    lang_clean = (lang or "").strip().split()[0] if lang else ""
    try:
        lexer = get_lexer_by_name(lang_clean, stripall=False) if lang_clean else TextLexer()
    except ClassNotFound:
        lexer = TextLexer()
    formatter = HtmlFormatter(nowrap=True)
    highlighted = pygments_highlight(code, lexer, formatter)
    n_lines = len(code.rstrip("\n").splitlines()) if code.strip() else 0
    cls = "code-block code-block-short" if n_lines <= 12 else "code-block"
    header = f'<div class="code-header"><span class="code-lang">{html.escape(lang_clean)}</span></div>' if lang_clean else ""
    return f'<div class="{cls}">{header}<pre class="highlight"><code>{highlighted}</code></pre></div>'


def _make_md() -> MarkdownIt:
    md = MarkdownIt(
        "commonmark",
        {
            "html": True,
            "linkify": False,
            "typographer": False,
            "highlight": _highlight_code,
        },
    ).enable(["table", "strikethrough"])
    md.validateLink = lambda _url: True
    return md


_CJK_PUNCT_BOLD_RE = re.compile(r"(?<!\*)\*\*(?!\s)([^*\n]+?)(?<!\s)\*\*(?!\*)")
_CJK_PUNCT_CHARS = set("（）()《》【】「」『』“”‘’：；，。！？、·—…")


def _fix_cjk_bold(md_text: str) -> str:
    """Fix CommonMark's refusal to close ``**...**`` when inner punctuation meets CJK text.

    In strict CommonMark, ``**广度优先搜索（BFS）**借助`` fails to parse because
    ``）`` is Unicode punctuation followed by ``**`` followed by a CJK letter.
    Convert bold spans that start or end with punctuation (outside code spans/blocks)
    directly into ``<strong>...</strong>``.
    """
    code_stash: list[str] = []

    def _stash(m: re.Match[str]) -> str:
        idx = len(code_stash)
        code_stash.append(m.group(0))
        return f"LWBOLDCODE{idx}Z"

    text = _FENCE_RE.sub(_stash, md_text)
    text = _INLINE_CODE_RE.sub(_stash, text)

    def _repl(m: re.Match[str]) -> str:
        inner = m.group(1)
        if inner and (inner[0] in _CJK_PUNCT_CHARS or inner[-1] in _CJK_PUNCT_CHARS):
            return f"<strong>{inner}</strong>"
        return m.group(0)

    text = _CJK_PUNCT_BOLD_RE.sub(_repl, text)
    for idx in range(len(code_stash) - 1, -1, -1):
        text = text.replace(f"LWBOLDCODE{idx}Z", code_stash[idx])
    return text


def _extract_callouts(
    md_text: str,
    md_parser: MarkdownIt,
    math_store: list[tuple[bool, str]],
    *,
    expand_callouts: bool,
) -> tuple[str, list[str]]:
    """Pre-parse Obsidian callout blocks outside fenced code blocks into HTML placeholders."""
    lines = md_text.splitlines()
    out_lines: list[str] = []
    callout_htmls: list[str] = []
    in_fence = False
    fence_char = ""
    i = 0
    n = len(lines)

    while i < n:
        ln = lines[i]
        stripped = ln.lstrip()
        if not in_fence and (stripped.startswith("```") or stripped.startswith("~~~")):
            in_fence = True
            fence_char = stripped[:3]
            out_lines.append(ln)
            i += 1
            continue
        if in_fence:
            if stripped.startswith(fence_char):
                in_fence = False
            out_lines.append(ln)
            i += 1
            continue

        m = _CALLOUT_START_RE.match(ln)
        if not m:
            out_lines.append(ln)
            i += 1
            continue

        raw_type = m.group(1).lower()
        fold_mark = m.group(2)  # '-' | '+' | None
        custom_title = (m.group(3) or "").strip()

        body_lines: list[str] = []
        i += 1
        while i < n and lines[i].startswith(">"):
            # Strip one leading '>' and optional single space
            sub = lines[i][1:]
            if sub.startswith(" "):
                sub = sub[1:]
            body_lines.append(sub)
            i += 1

        canonical = _CALLOUT_ALIASES.get(raw_type, "note")
        css_cls, default_title, icon_svg = _CALLOUT_META[canonical]
        title_md = custom_title or default_title
        title_protected = _protect_math(title_md, math_store)
        title_html = md_parser.renderInline(title_protected)

        body_md = "\n".join(body_lines).strip()
        body_protected = _fix_cjk_bold(_protect_math(body_md, math_store)) if body_md else ""
        body_html = md_parser.render(body_protected) if body_protected else ""

        if fold_mark and not expand_callouts:
            open_attr = " open" if fold_mark == "+" else ""
            block = (
                f'<details class="callout callout-{css_cls}"{open_attr}>'
                f'<summary class="callout-title"><span class="callout-icon">{icon_svg}</span>'
                f'<span class="callout-title-text">{title_html}</span></summary>'
                f'<div class="callout-body">{body_html}</div>'
                f"</details>"
            )
        else:
            block = (
                f'<div class="callout callout-{css_cls}">'
                f'<div class="callout-title"><span class="callout-icon">{icon_svg}</span>'
                f'<span class="callout-title-text">{title_html}</span></div>'
                f'<div class="callout-body">{body_html}</div>'
                f"</div>"
            )

        idx = len(callout_htmls)
        callout_htmls.append(block)
        out_lines.append("")
        out_lines.append(f"LWCALLOUTBLOCK{idx}Z")
        out_lines.append("")

    return "\n".join(out_lines), callout_htmls


_STANDALONE_IMG_RE = re.compile(r"<p>\s*(<img\s+[^>]+>)\s*</p>", re.I)
_ALT_ATTR_RE = re.compile(r'alt="([^"]*)"')
_HEADING_RE = re.compile(r"<h([1-4])>(.*?)</h\1>", re.S)
_PLAIN_TIME_RE = re.compile(r"(?<!\w)\[((?:\d{4}-\d{2}-\d{2}\s+)?\d{1,2}:\d{2}(?::\d{2})?)\](?!\()")


_LATEX_SYMBOL_MAP: dict[str, str] = {
    r"\alpha": "α", r"\beta": "β", r"\gamma": "γ", r"\delta": "δ", r"\epsilon": "ε",
    r"\varepsilon": "ε", r"\zeta": "ζ", r"\eta": "η", r"\theta": "θ", r"\lambda": "λ",
    r"\mu": "μ", r"\nu": "ν", r"\xi": "ξ", r"\pi": "π", r"\rho": "ρ", r"\sigma": "σ",
    r"\tau": "τ", r"\phi": "φ", r"\varphi": "φ", r"\chi": "χ", r"\psi": "ψ", r"\omega": "ω",
    r"\Delta": "Δ", r"\Sigma": "Σ", r"\Omega": "Ω", r"\Phi": "Φ", r"\Pi": "Π", r"\Theta": "Θ",
    r"\le": "≤", r"\leq": "≤", r"\ge": "≥", r"\geq": "≥", r"\ne": "≠", r"\neq": "≠",
    r"\approx": "≈", r"\sim": "~", r"\times": "×", r"\cdot": "·", r"\pm": "±", r"\infty": "∞",
    r"\to": "→", r"\rightarrow": "→", r"\Rightarrow": "⇒", r"\Leftrightarrow": "⇔",
    r"\bowtie": "⋈", r"\sum": "Σ", r"\prod": "Π", r"\in": "∈", r"\notin": "∉",
    r"\subset": "⊂", r"\subseteq": "⊆", r"\cup": "∪", r"\cap": "∩",
}


def _latex_to_plain(tex: str) -> str:
    """Convert inline LaTeX in headings into readable plain text for PDF outline bookmarks."""
    s = tex.strip()
    s = re.sub(r"\\(?:text|mathrm|mathbf|mathit|boldsymbol|operatorname|boxed)\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\(?:bar|hat|tilde|vec|overline)\{([^{}]*)\}", r"\1", s)
    s = re.sub(r"\\(?:dfrac|frac)\{([^{}]*)\}\{([^{}]*)\}", r"\1/\2", s)
    s = re.sub(r"\\(?:quad|qquad|[,;:! ])", " ", s)
    for cmd, sym in _LATEX_SYMBOL_MAP.items():
        s = re.sub(re.escape(cmd) + r"(?![A-Za-z])", sym, s)
    s = re.sub(r"\\[A-Za-z]+", "", s)
    s = s.replace("{", "").replace("}", "")
    return re.sub(r"\s+", " ", s).strip()


def _heading_plain_text(inner_html: str) -> str:
    """Extract readable plain text from heading HTML, expanding KaTeX ``data-tex`` spans."""
    def _math_sub(m: re.Match[str]) -> str:
        tex = html.unescape(m.group(1))
        return _latex_to_plain(tex)

    s = re.sub(r'<span[^>]*\bdata-tex="([^"]*)"[^>]*>.*?</span>', _math_sub, inner_html, flags=re.S)
    s = re.sub(r"<[^>]+>", "", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def _toc_label_html(inner_html: str) -> str:
    """Keep inline math/code formatting inside TOC links while stripping nested anchors."""
    return re.sub(r"</?a\b[^>]*>", "", inner_html).strip()


def _enhance_figures(rendered_html: str) -> str:
    def _wrap(m: re.Match[str]) -> str:
        img_tag = m.group(1)
        am = _ALT_ATTR_RE.search(img_tag)
        alt = html.unescape(am.group(1)).strip() if am else ""
        # Add loading="eager" so Playwright never lazy-skips offscreen images
        if "loading=" not in img_tag:
            img_tag = img_tag.replace("<img ", '<img loading="eager" ', 1)
        cap = f"<figcaption>{html.escape(alt)}</figcaption>" if alt else ""
        return f'<figure class="lw-figure">{img_tag}{cap}</figure>'

    return _STANDALONE_IMG_RE.sub(_wrap, rendered_html)


def _style_plain_timestamps(rendered_html: str) -> str:
    """Style plain [14:08] or [2026-12-09 14:08] timestamps subtly outside code/tags."""
    parts = re.split(r"(<pre\b[\s\S]*?</pre>|<code\b[\s\S]*?</code>|<[^>]+>)", rendered_html)
    for i in range(0, len(parts), 2):
        parts[i] = _PLAIN_TIME_RE.sub(r'<span class="lw-time">\1</span>', parts[i])
    return "".join(parts)


def render_markdown_fragment(
    md_text: str,
    *,
    section_prefix: str = "sec",
    math_mode: str = "katex",
    expand_callouts: bool = True,
    demote_h1: bool = False,
) -> tuple[str, bool, list[tuple[int, str, str]]]:
    """Render one Markdown document fragment into HTML.

    Returns ``(html_fragment, has_math, headings)`` where ``headings`` is a list
    of ``(level, anchor_id, plain_text_or_html)`` for TOC generation.
    """
    md_parser = _make_md()
    math_store: list[tuple[bool, str]] = []

    without_callouts, callout_htmls = _extract_callouts(
        md_text,
        md_parser,
        math_store,
        expand_callouts=expand_callouts,
    )
    protected = _fix_cjk_bold(_protect_math(without_callouts, math_store))
    raw_html = md_parser.render(protected)

    for idx, ch in enumerate(callout_htmls):
        token = f"LWCALLOUTBLOCK{idx}Z"
        raw_html = re.sub(rf"<p>\s*{token}\s*</p>", lambda _m, _ch=ch: _ch, raw_html)
        raw_html = raw_html.replace(token, ch)

    # markdown-it wraps custom highlight output in <pre><code>...</code></pre> if it doesn't start with <pre
    # Our _highlight_code starts with <div class="code-block">, so markdown-it wraps it in <pre><code class="language-...">.
    # Unwrap that outer <pre><code...> around <div class="code-block"> cleanly.
    raw_html = re.sub(
        r'<pre><code(?:\s+class="[^"]*")?>\s*(<div class="code-block[^"]*">[\s\S]*?</div>)\s*</code></pre>',
        r"\1",
        raw_html,
    )

    # Restore math placeholders AFTER unwrapping code blocks so code stays untouched
    rendered = _restore_math_html(raw_html, math_store, math_mode)
    rendered = _enhance_figures(rendered)
    rendered = _style_plain_timestamps(rendered)

    headings: list[tuple[int, str, str]] = []
    h_idx = 0

    def _add_heading_id(m: re.Match[str]) -> str:
        nonlocal h_idx
        lvl = int(m.group(1))
        inner = m.group(2)
        if demote_h1 and lvl == 1:
            lvl = 2
        h_idx += 1
        hid = f"{section_prefix}-h{h_idx}"
        headings.append((lvl, hid, inner))
        return f'<h{lvl} id="{hid}">{inner}</h{lvl}>'

    rendered = _HEADING_RE.sub(_add_heading_id, rendered)
    return rendered, bool(math_store), headings


# ------------------------------------------------------------------ CSS Themes
def _pygments_css() -> str:
    return HtmlFormatter(style="friendly").get_style_defs(".highlight")


def _theme_vars(theme: str, opts: RenderOptions) -> str:
    font_size = opts.font_size
    line_height = opts.line_height
    if theme == "compact" and font_size == "10.5pt":
        font_size = "9.5pt"
    if theme == "compact" and abs(line_height - 1.68) < 1e-6:
        line_height = 1.48

    sans_stack = '"PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", "Source Han Sans SC", "WenQuanYi Zen Hei", "WenQuanYi Micro Hei", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif'
    serif_stack = '"Songti SC", "STSong", "Noto Serif CJK SC", "Source Han Serif SC", "AR PL UMing CN", "SimSun", Georgia, serif'
    mono_stack = '"JetBrains Mono", "SF Mono", "Menlo", "Consolas", "Cascadia Code", "Noto Sans Mono CJK SC", "PingFang SC", "Noto Sans CJK SC", "Microsoft YaHei", monospace'

    palettes = {
        "clean": {
            "body_font": sans_stack,
            "heading_font": sans_stack,
            "mono_font": mono_stack,
            "text": "#1e293b",
            "muted": "#64748b",
            "accent": "#2563eb",
            "accent_soft": "#eff6ff",
            "border": "#e2e8f0",
            "surface": "#f8fafc",
            "code_bg": "#f8fafc",
            "table_head_bg": "#f1f5f9",
            "table_zebra": "#fafbfd",
            "page_bg": "#f1f5f9",
            "img_max_h": "106mm",
            "block_gap": "0.78em",
            "table_style": "clean",
        },
        "academic": {
            "body_font": serif_stack,
            "heading_font": sans_stack,
            "mono_font": mono_stack,
            "text": "#111827",
            "muted": "#4b5563",
            "accent": "#1e3a5f",
            "accent_soft": "#f0f4f8",
            "border": "#cbd5e1",
            "surface": "#f9fafb",
            "code_bg": "#f7f8fa",
            "table_head_bg": "#f3f4f6",
            "table_zebra": "#ffffff",
            "page_bg": "#eef0f4",
            "img_max_h": "104mm",
            "block_gap": "0.76em",
            "table_style": "threeline",
        },
        "warm": {
            "body_font": sans_stack,
            "heading_font": sans_stack,
            "mono_font": mono_stack,
            "text": "#292524",
            "muted": "#78716c",
            "accent": "#b45309",
            "accent_soft": "#fffbeb",
            "border": "#e7e5e4",
            "surface": "#faf8f5",
            "code_bg": "#faf7f2",
            "table_head_bg": "#f5f0e8",
            "table_zebra": "#fdfbf8",
            "page_bg": "#f5f2ec",
            "img_max_h": "106mm",
            "block_gap": "0.80em",
            "table_style": "clean",
        },
        "compact": {
            "body_font": sans_stack,
            "heading_font": sans_stack,
            "mono_font": mono_stack,
            "text": "#1f2937",
            "muted": "#6b7280",
            "accent": "#0f766e",
            "accent_soft": "#f0fdfa",
            "border": "#d1d5db",
            "surface": "#f9fafb",
            "code_bg": "#f8fafc",
            "table_head_bg": "#f3f4f6",
            "table_zebra": "#fafafa",
            "page_bg": "#f3f4f6",
            "img_max_h": "84mm",
            "block_gap": "0.52em",
            "table_style": "clean",
        },
    }
    p = palettes.get(theme, palettes["clean"])
    extra = ""
    if p["table_style"] == "threeline":
        extra = """
table {
  border-top: 1.6pt solid #111827;
  border-bottom: 1.6pt solid #111827;
  border-left: none;
  border-right: none;
}
table thead tr {
  border-bottom: 0.9pt solid #111827;
  background: transparent;
}
table th, table td {
  border-left: none;
  border-right: none;
  border-bottom: 0.4pt solid #e5e7eb;
}
table tbody tr:last-child td { border-bottom: none; }
"""
    return f"""
:root {{
  --font-body: {p['body_font']};
  --font-heading: {p['heading_font']};
  --font-mono: {p['mono_font']};
  --font-size: {font_size};
  --line-height: {line_height};
  --text: {p['text']};
  --muted: {p['muted']};
  --accent: {p['accent']};
  --accent-soft: {p['accent_soft']};
  --border: {p['border']};
  --surface: {p['surface']};
  --code-bg: {p['code_bg']};
  --table-head-bg: {p['table_head_bg']};
  --table-zebra: {p['table_zebra']};
  --page-bg: {p['page_bg']};
  --img-max-h: {p['img_max_h']};
  --block-gap: {p['block_gap']};
}}
{extra}
"""


_BASE_CSS = """
*, *::before, *::after { box-sizing: border-box; }

html {
  font-size: var(--font-size);
  -webkit-print-color-adjust: exact;
  print-color-adjust: exact;
}

body {
  margin: 0;
  padding: 0;
  font-family: var(--font-body);
  line-height: var(--line-height);
  color: var(--text);
  background: var(--page-bg);
  font-feature-settings: "kern" 1;
  text-rendering: optimizeLegibility;
}

.lw-shell {
  max-width: 860px;
  margin: 28px auto;
  padding: 44px 52px;
  background: #ffffff;
  border-radius: 10px;
  box-shadow: 0 2px 18px rgba(15, 23, 42, 0.06);
}

/* Cover page */
.lw-cover {
  padding: 28mm 4mm 16mm;
  display: flex;
  flex-direction: column;
  justify-content: space-between;
  min-height: 220mm;
  page-break-after: always;
  break-after: page;
}
.lw-cover-bar {
  width: 64px;
  height: 5px;
  border-radius: 3px;
  background: var(--accent);
  margin-bottom: 18px;
}
.lw-cover-kicker {
  font-family: var(--font-heading);
  font-size: 0.92rem;
  font-weight: 600;
  letter-spacing: 0.08em;
  color: var(--accent);
  text-transform: uppercase;
  margin-bottom: 12px;
}
.lw-cover-title {
  font-family: var(--font-heading);
  font-size: 2.35rem;
  font-weight: 700;
  line-height: 1.22;
  color: var(--text);
  margin: 0 0 14px;
}
.lw-cover-subtitle {
  font-size: 1.08rem;
  color: var(--muted);
  margin: 0 0 28px;
}
.lw-cover-meta {
  margin-top: 32px;
  border-top: 1px solid var(--border);
  padding-top: 18px;
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px 24px;
}
.lw-cover-meta-item {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.lw-cover-meta-label {
  font-family: var(--font-heading);
  font-size: 0.78rem;
  color: var(--muted);
  letter-spacing: 0.04em;
}
.lw-cover-meta-value {
  font-size: 0.96rem;
  font-weight: 500;
  color: var(--text);
}
.lw-cover-footer {
  margin-top: auto;
  padding-top: 18px;
  border-top: 1px solid var(--border);
  font-size: 0.82rem;
  color: var(--muted);
  display: flex;
  justify-content: space-between;
}

/* Table of contents */
.lw-toc {
  margin: 0 0 24px;
  padding: 18px 22px;
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 8px;
  page-break-after: always;
  break-after: page;
}
.lw-toc-title {
  font-family: var(--font-heading);
  font-size: 1.3rem;
  font-weight: 700;
  color: var(--text);
  margin: 0 0 14px;
  padding-bottom: 8px;
  border-bottom: 1.5px solid var(--accent);
}
.lw-toc-list {
  list-style: none;
  margin: 0;
  padding: 0;
}
.lw-toc-item {
  margin: 6px 0;
  break-inside: avoid;
}
.lw-toc-chapter {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  gap: 12px;
  font-family: var(--font-heading);
  font-weight: 600;
  font-size: 0.98rem;
  padding: 4px 0 2px;
}
.lw-toc-chapter a {
  color: var(--text);
  text-decoration: none;
}
.lw-toc-chapter a:hover { color: var(--accent); text-decoration: underline; }
.lw-toc-eyebrow {
  font-size: 0.8rem;
  font-weight: 400;
  color: var(--muted);
  white-space: nowrap;
}
.lw-toc-sublist {
  list-style: none;
  margin: 2px 0 6px 16px;
  padding: 0 0 0 10px;
  border-left: 1.5px solid var(--border);
}
.lw-toc-sublist li {
  margin: 2px 0;
  font-size: 0.88rem;
}
.lw-toc-sublist a {
  color: var(--muted);
  text-decoration: none;
}
.lw-toc-sublist a:hover { color: var(--accent); }

/* Note sections */
.lw-note {
  margin-bottom: 2.2em;
}
.lw-note.lw-page-break {
  page-break-before: always;
  break-before: page;
}
.lw-note-divider {
  border: none;
  border-top: 1.5px solid var(--border);
  margin: 2em 0 1.6em;
}
.lw-note-header {
  margin-bottom: 1.1em;
  padding-bottom: 0.65em;
  border-bottom: 2px solid var(--accent);
  break-after: avoid;
  page-break-after: avoid;
}
.lw-note-eyebrow {
  font-family: var(--font-heading);
  font-size: 0.82rem;
  font-weight: 600;
  color: var(--accent);
  letter-spacing: 0.03em;
  margin-bottom: 4px;
}

/* Headings */
h1, h2, h3, h4 {
  font-family: var(--font-heading);
  color: var(--text);
  line-height: 1.35;
  break-after: avoid;
  page-break-after: avoid;
}
h1.lw-note-title {
  font-size: 1.65rem;
  font-weight: 700;
  margin: 0;
}
h1:not(.lw-note-title) {
  font-size: 1.55rem;
  font-weight: 700;
  margin: 1.2em 0 0.55em;
}
h2 {
  font-size: 1.26rem;
  font-weight: 700;
  margin: 1.35em 0 0.5em;
  padding-bottom: 0.22em;
  border-bottom: 1px solid var(--border);
}
h3 {
  font-size: 1.08rem;
  font-weight: 600;
  margin: 1.1em 0 0.42em;
}
h4 {
  font-size: 1.0rem;
  font-weight: 600;
  margin: 0.9em 0 0.35em;
}

p {
  margin: 0 0 var(--block-gap);
  orphans: 3;
  widows: 3;
}
ul, ol {
  margin: 0 0 var(--block-gap);
  padding-left: 1.6em;
}
li {
  margin: 0.25em 0;
}
li > p { margin-bottom: 0.38em; }
li > ul, li > ol { margin: 0.25em 0; }

strong { font-weight: 650; }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }

hr {
  border: none;
  border-top: 1px solid var(--border);
  margin: 1.4em 0;
}

/* Timestamps */
.lw-time {
  display: inline-block;
  font-family: var(--font-mono);
  font-size: 0.76em;
  line-height: 1.35;
  color: var(--muted);
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 4px;
  padding: 0 4px;
  margin: 0 2px;
  vertical-align: 0.05em;
}

/* Inline code & code blocks */
code {
  font-family: var(--font-mono);
  font-size: 0.87em;
  background: var(--code-bg);
  border: 1px solid var(--border);
  border-radius: 4px;
  padding: 0.08em 0.34em;
  word-break: break-word;
}

.code-block {
  position: relative;
  margin: 0.85em 0;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--code-bg);
  overflow: hidden;
  break-inside: auto;
}
.code-block-short {
  break-inside: avoid;
  page-break-inside: avoid;
}
.code-header {
  display: flex;
  justify-content: flex-end;
  padding: 3px 12px;
  background: var(--table-head-bg);
  border-bottom: 1px solid var(--border);
  break-after: avoid;
  page-break-after: avoid;
}
.code-lang {
  font-family: var(--font-mono);
  font-size: 0.72rem;
  font-weight: 600;
  color: var(--muted);
  text-transform: lowercase;
  user-select: none;
}
.code-block pre.highlight {
  margin: 0;
  padding: 11px 14px;
  font-family: var(--font-mono);
  font-size: 0.84rem;
  line-height: 1.5;
  background: transparent;
  white-space: pre-wrap;
  word-break: break-word;
  overflow-wrap: anywhere;
  orphans: 3;
  widows: 3;
}
.code-block pre.highlight code {
  border: none;
  background: transparent;
  padding: 0;
  font-size: inherit;
  word-break: inherit;
}

/* Tables */
table {
  width: 100%;
  border-collapse: collapse;
  margin: 0.9em 0;
  font-size: 0.92rem;
  table-layout: auto;
}
thead { display: table-header-group; }
tr { break-inside: avoid; page-break-inside: avoid; }
th, td {
  border: 1px solid var(--border);
  padding: 6px 10px;
  text-align: left;
  vertical-align: top;
}
th {
  font-family: var(--font-heading);
  font-weight: 600;
  background: var(--table-head-bg);
  word-break: keep-all;
  overflow-wrap: break-word;
}
td {
  overflow-wrap: break-word;
  word-break: break-word;
}
tbody tr:nth-child(even) td {
  background: var(--table-zebra);
}

/* Blockquotes (plain) */
blockquote {
  margin: 0.8em 0;
  padding: 0.55em 1em;
  border-left: 3.5px solid var(--border);
  background: var(--surface);
  color: var(--muted);
  border-radius: 0 6px 6px 0;
}
blockquote > :last-child { margin-bottom: 0; }

/* Obsidian Callouts */
.callout {
  margin: 0.95em 0;
  border-radius: 7px;
  border: 1px solid var(--c-border, var(--border));
  border-left: 4px solid var(--c-accent, var(--accent));
  background: var(--c-bg, var(--surface));
  overflow: hidden;
  break-inside: avoid;
  page-break-inside: avoid;
}
.callout-title {
  display: flex;
  align-items: center;
  gap: 7px;
  padding: 7px 12px;
  font-family: var(--font-heading);
  font-size: 0.92rem;
  font-weight: 650;
  color: var(--c-title, var(--text));
  background: var(--c-head-bg, transparent);
}
details.callout > summary.callout-title {
  cursor: pointer;
  list-style: none;
}
details.callout > summary.callout-title::-webkit-details-marker { display: none; }
details.callout > summary.callout-title::after {
  content: "▸";
  margin-left: auto;
  font-size: 0.85em;
  color: var(--muted);
}
details.callout[open] > summary.callout-title::after { content: "▾"; }
.callout-icon {
  display: inline-flex;
  width: 15px;
  height: 15px;
  flex-shrink: 0;
  color: var(--c-accent, var(--accent));
}
.callout-icon svg { width: 15px; height: 15px; }
.callout-body {
  padding: 4px 14px 10px;
  font-size: 0.94rem;
}
.callout-body > :last-child { margin-bottom: 0; }

.callout-tip {
  --c-accent: #0d9488;
  --c-border: #ccfbf1;
  --c-bg: #f0fdfa;
  --c-head-bg: rgba(13, 148, 136, 0.07);
  --c-title: #115e59;
}
.callout-warning {
  --c-accent: #d97706;
  --c-border: #fde68a;
  --c-bg: #fffbeb;
  --c-head-bg: rgba(217, 119, 6, 0.08);
  --c-title: #92400e;
}
.callout-quote {
  --c-accent: #4f46e5;
  --c-border: #e0e7ff;
  --c-bg: #f5f7ff;
  --c-head-bg: rgba(79, 70, 229, 0.07);
  --c-title: #3730a3;
}
.callout-info {
  --c-accent: #0284c7;
  --c-border: #bae6fd;
  --c-bg: #f0f9ff;
  --c-head-bg: rgba(2, 132, 199, 0.07);
  --c-title: #075985;
}
.callout-question {
  --c-accent: #7c3aed;
  --c-border: #ddd6fe;
  --c-bg: #f5f3ff;
  --c-head-bg: rgba(124, 58, 237, 0.07);
  --c-title: #5b21b6;
}
.callout-note {
  --c-accent: #475569;
  --c-border: #e2e8f0;
  --c-bg: #f8fafc;
  --c-head-bg: rgba(71, 85, 105, 0.06);
  --c-title: #334155;
}

/* Figures & screenshots */
figure.lw-figure {
  margin: 0.9em auto;
  text-align: center;
  break-inside: avoid;
  page-break-inside: avoid;
}
figure.lw-figure img {
  display: block;
  margin: 0 auto;
  max-width: 100%;
  max-height: var(--img-max-h);
  width: auto;
  height: auto;
  object-fit: contain;
  border-radius: 6px;
  border: 1px solid var(--border);
  box-shadow: 0 1px 4px rgba(15, 23, 42, 0.07);
}
figure.lw-figure figcaption {
  margin-top: 5px;
  font-family: var(--font-heading);
  font-size: 0.8rem;
  color: var(--muted);
}

/* Math */
.lw-math-block, .lw-math-display {
  display: block;
  text-align: center;
  margin: 0.72em 0;
  overflow-x: auto;
  overflow-y: hidden;
  max-width: 100%;
}
.lw-math-block .katex-display, .lw-math-display .katex-display {
  margin: 0.25em 0 !important;
}
.lw-math-inline .katex { font-size: 1.04em; }
.lw-math-plain-block {
  display: block;
  margin: 0.65em 0;
  padding: 8px 12px;
  background: var(--code-bg);
  border: 1px solid var(--border);
  border-radius: 6px;
  text-align: center;
}
.katex-error {
  color: #b91c1c !important;
  background: #fef2f2;
  padding: 1px 4px;
  border-radius: 3px;
}

/* Print refinements */
@media print {
  body { background: #ffffff; }
  .lw-shell {
    max-width: none;
    margin: 0;
    padding: 0;
    box-shadow: none;
    border-radius: 0;
  }
  .lw-toc {
    background: #ffffff;
    border: none;
    padding: 4mm 0;
  }
  a { color: var(--text); }
  .lw-math-block, .lw-math-display { overflow: visible; }
  /* Avoid clipping long callouts across page boundary */
  .callout { break-inside: auto; page-break-inside: auto; }
  .callout-title { break-after: avoid; page-break-after: avoid; }
  figure.lw-figure img { box-shadow: none; }
}
"""


_KATEX_RUNNER_JS = """
(function () {
  window.__LW_MATH_ERRORS = [];
  if (typeof window.katex === "undefined") {
    window.__LW_KATEX_DONE = true;
    return;
  }
  var nodes = document.querySelectorAll(".lw-math-block, .lw-math-display, .lw-math-inline");
  for (var i = 0; i < nodes.length; i++) {
    var el = nodes[i];
    var tex = el.getAttribute("data-tex") || "";
    var displayMode = el.classList.contains("lw-math-block") || el.classList.contains("lw-math-display");
    try {
      window.katex.render(tex, el, {
        displayMode: displayMode,
        throwOnError: true,
        strict: "ignore",
        trust: false
      });
    } catch (err) {
      window.__LW_MATH_ERRORS.push(String(err && err.message ? err.message : err) + " :: " + tex.slice(0, 80));
      try {
        window.katex.render(tex, el, {
          displayMode: displayMode,
          throwOnError: false,
          strict: "ignore"
        });
      } catch (_e2) {
        el.textContent = tex;
      }
    }
  }
  window.__LW_KATEX_DONE = true;
})();
"""


def build_html_document(
    sections: list[NoteSection],
    opts: RenderOptions,
    *,
    inline_katex: bool = True,
) -> HtmlBuildResult:
    """Assemble a complete HTML5 document from one or more ``NoteSection`` objects."""
    rendered_parts: list[tuple[NoteSection, str, list[tuple[int, str, str]]]] = []
    any_math = False
    toc_entries: list[dict[str, Any]] = []
    outline_titles: list[str] = []

    for idx, sec in enumerate(sections):
        # Strip leading H1 matching the section title so we don't duplicate the header banner
        md_body = sec.markdown
        m_h1 = re.match(r"^\s*#\s+([^\n]+)\n?", md_body)
        if m_h1:
            md_body = md_body[m_h1.end() :]
        frag, has_math, headings = render_markdown_fragment(
            md_body,
            section_prefix=sec.anchor,
            math_mode=opts.math_mode,
            expand_callouts=opts.expand_callouts,
            demote_h1=True,
        )
        any_math = any_math or has_math
        rendered_parts.append((sec, frag, headings))
        outline_titles.append(_heading_plain_text(sec.title))
        for _lvl, _hid, inner in headings:
            outline_titles.append(_heading_plain_text(inner))
        sub_h2 = [(hid, _toc_label_html(inner)) for (lvl, hid, inner) in headings if lvl == 2]
        toc_entries.append(
            {
                "anchor": sec.anchor,
                "title": sec.title,
                "eyebrow": sec.eyebrow,
                "kind": sec.kind,
                "subs": sub_h2,
            }
        )

    doc_title = opts.title or opts.course_name or (sections[0].title if sections else "LectureWeaver 导出笔记")

    # Cover HTML
    cover_html = ""
    if opts.cover:
        kicker = html.escape(opts.term or "LectureWeaver 课堂笔记")
        sub_html = f'<div class="lw-cover-subtitle">{html.escape(opts.subtitle)}</div>' if opts.subtitle else ""
        meta_cells = []
        for k, v in opts.meta_items:
            if v:
                meta_cells.append(
                    f'<div class="lw-cover-meta-item">'
                    f'<span class="lw-cover-meta-label">{html.escape(k)}</span>'
                    f'<span class="lw-cover-meta-value">{html.escape(v)}</span>'
                    f"</div>"
                )
        if opts.author:
            meta_cells.append(
                f'<div class="lw-cover-meta-item">'
                f'<span class="lw-cover-meta-label">整理 / 作者</span>'
                f'<span class="lw-cover-meta-value">{html.escape(opts.author)}</span>'
                f"</div>"
            )
        meta_grid = f'<div class="lw-cover-meta">{"".join(meta_cells)}</div>' if meta_cells else ""
        cover_html = (
            f'<section class="lw-cover">'
            f'<div>'
            f'<div class="lw-cover-bar"></div>'
            f'<div class="lw-cover-kicker">{kicker}</div>'
            f'<div class="lw-cover-title">{html.escape(doc_title)}</div>'
            f"{sub_html}"
            f"{meta_grid}"
            f"</div>"
            f'<div class="lw-cover-footer">'
            f'<span>Generated by LectureWeaver</span>'
            f'<span>{html.escape(opts.course_name or doc_title)}</span>'
            f"</div>"
            f"</section>"
        )

    # TOC HTML
    toc_html = ""
    if opts.toc and len(toc_entries) >= 1:
        items_html: list[str] = []
        for entry in toc_entries:
            eyebrow = f'<span class="lw-toc-eyebrow">{html.escape(entry["eyebrow"])}</span>' if entry["eyebrow"] else ""
            subs_html = ""
            if entry["subs"]:
                sub_lis = "".join(
                    f'<li><a href="#{html.escape(hid)}">{hhtml}</a></li>'
                    for hid, hhtml in entry["subs"]
                )
                subs_html = f'<ul class="lw-toc-sublist">{sub_lis}</ul>'
            items_html.append(
                f'<li class="lw-toc-item">'
                f'<div class="lw-toc-chapter">'
                f'<a href="#{html.escape(entry["anchor"])}">{html.escape(entry["title"])}</a>'
                f"{eyebrow}"
                f"</div>"
                f"{subs_html}"
                f"</li>"
            )
        toc_html = (
            f'<nav class="lw-toc" aria-label="目录">'
            f'<div class="lw-toc-title">目录</div>'
            f'<ul class="lw-toc-list">{"".join(items_html)}</ul>'
            f"</nav>"
        )

    # Sections HTML
    body_chunks: list[str] = []
    for idx, (sec, frag, _headings) in enumerate(rendered_parts):
        use_break = opts.page_break == "lecture" and idx > 0
        art_cls = "lw-note lw-page-break" if use_break else "lw-note"
        divider = '<hr class="lw-note-divider">' if (idx > 0 and not use_break) else ""
        eyebrow_html = f'<div class="lw-note-eyebrow">{html.escape(sec.eyebrow)}</div>' if sec.eyebrow else ""
        body_chunks.append(
            f"{divider}"
            f'<article class="{art_cls}" id="{html.escape(sec.anchor)}">'
            f'<header class="lw-note-header">'
            f"{eyebrow_html}"
            f'<h1 class="lw-note-title">{html.escape(sec.title)}</h1>'
            f"</header>"
            f"{frag}"
            f"</article>"
        )

    # KaTeX assets (only loaded when math exists and math_mode == 'katex')
    katex_head = ""
    katex_script = ""
    if any_math and opts.math_mode == "katex" and katex_available():
        if inline_katex:
            katex_head = f"<style>\n{_katex_inline_css()}\n</style>"
            katex_script = f"<script>\n{_katex_js()}\n</script>\n<script>\n{_KATEX_RUNNER_JS}\n</script>"
        else:
            css_uri = (KATEX_DIR / "katex.min.css").as_uri()
            js_uri = (KATEX_DIR / "katex.min.js").as_uri()
            katex_head = f'<link rel="stylesheet" href="{css_uri}">'
            katex_script = f'<script src="{js_uri}"></script>\n<script>\n{_KATEX_RUNNER_JS}\n</script>'
    else:
        katex_script = "<script>window.__LW_MATH_ERRORS = []; window.__LW_KATEX_DONE = true;</script>"

    full_css = "\n".join([_theme_vars(opts.theme, opts), _BASE_CSS, _pygments_css()])

    doc = (
        "<!DOCTYPE html>\n"
        '<html lang="zh-CN">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        f"<title>{html.escape(doc_title)}</title>\n"
        f"{katex_head}\n"
        f"<style>\n{full_css}\n</style>\n"
        "</head>\n"
        "<body>\n"
        '<main class="lw-shell">\n'
        f"{cover_html}\n"
        f"{toc_html}\n"
        f'{"".join(body_chunks)}\n'
        "</main>\n"
        f"{katex_script}\n"
        "</body>\n"
        "</html>\n"
    )
    return HtmlBuildResult(html=doc, has_math=any_math, toc_entries=toc_entries, outline_titles=outline_titles)


# ------------------------------------------------------------------ Browser & PDF rendering
def detect_pdf_browser(preferred: str | None = None) -> tuple[str | None, str | None]:
    """Return ``(channel, executable_path)`` for launching Chromium/Chrome/Edge.

    If ``preferred`` is an existing file path, returns ``(None, preferred)``.
    Otherwise returns ``(channel, None)`` where ``channel`` is ``chrome`` /
    ``msedge`` / ``None`` (meaning Playwright's bundled chromium).
    """
    if preferred:
        p = Path(preferred).expanduser()
        if p.is_file():
            return None, str(p)
        low = preferred.strip().lower()
        if low in ("chrome", "msedge"):
            return low, None
        if low == "chromium":
            return None, None
        raise ExportRenderError(f"无法识别的浏览器选项：{preferred}（可填 chrome / msedge / chromium 或可执行文件路径）")

    if sys.platform == "darwin":
        if Path("/Applications/Google Chrome.app").exists():
            return "chrome", None
        if Path("/Applications/Microsoft Edge.app").exists():
            return "msedge", None
    elif os.name == "nt":
        for env_k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(env_k)
            if not base:
                continue
            if (Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe").is_file():
                return "chrome", None
            if (Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe").is_file():
                return "msedge", None
    else:
        for b in ("google-chrome", "google-chrome-stable"):
            if shutil.which(b):
                return "chrome", None
        if shutil.which("microsoft-edge") or shutil.which("microsoft-edge-stable"):
            return "msedge", None
    return None, None


def _system_chrome_binary(preferred: str | None = None) -> str | None:
    if preferred and Path(preferred).expanduser().is_file():
        return str(Path(preferred).expanduser())
    if sys.platform == "darwin":
        for app in (
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
        ):
            if Path(app).is_file():
                return app
    elif os.name == "nt":
        for env_k in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(env_k)
            if not base:
                continue
            for rel in (
                "Google/Chrome/Application/chrome.exe",
                "Microsoft/Edge/Application/msedge.exe",
            ):
                cand = Path(base) / rel
                if cand.is_file():
                    return str(cand)
    else:
        for b in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge"):
            found = shutil.which(b)
            if found:
                return found
    return None


def normalize_margin(margin: str) -> str:
    m = margin.strip().lower()
    if m in MARGIN_PRESETS:
        return MARGIN_PRESETS[m]
    if re.fullmatch(r"\d+(?:\.\d+)?", m):
        return f"{m}mm"
    if re.fullmatch(r"\d+(?:\.\d+)?(?:mm|cm|in|px|pt)", m):
        return m
    raise ExportRenderError(f"页边距格式不正确：{margin}（示例：18mm、compact、normal、wide）")


def _pdf_margin_dict(margin_str: str, header_footer: bool) -> dict[str, str]:
    m = normalize_margin(margin_str)
    # Ensure top/bottom margins leave room for header/footer when enabled
    top = m
    bottom = m
    if header_footer and m.endswith("mm"):
        val = float(m[:-2])
        if val < 16.0:
            top = "16mm"
            bottom = "16mm"
    return {"top": top, "bottom": bottom, "left": m, "right": m}


def _header_footer_templates(opts: RenderOptions) -> tuple[str, str]:
    left_label = html.escape(opts.title or opts.course_name or "LectureWeaver")
    right_label = html.escape(opts.term or "")
    hf_font = "'PingFang SC','Microsoft YaHei','Noto Sans CJK SC','Source Han Sans SC','WenQuanYi Zen Hei',sans-serif"
    header = (
        '<div style="width:100%;font-size:8px;color:#64748b;'
        f"font-family:{hf_font};"
        'padding:0 14mm;display:flex;justify-content:space-between;align-items:center;'
        'border-bottom:0.5px solid #e2e8f0;padding-bottom:3px;margin-bottom:4px;">'
        f"<span>{left_label}</span><span>{right_label}</span>"
        "</div>"
    )
    if opts.page_numbers:
        footer = (
            '<div style="width:100%;font-size:8px;color:#64748b;'
            f"font-family:{hf_font};"
            'padding:0 14mm;display:flex;justify-content:center;align-items:center;">'
            '<span>第 <span class="pageNumber"></span> / <span class="totalPages"></span> 页</span>'
            "</div>"
        )
    else:
        footer = "<div></div>"
    return header, footer


_CJK_CHAR_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")


def has_linux_cjk_font() -> bool | None:
    """Return whether fontconfig on Linux knows at least one Chinese font.

    Returns ``None`` on non-Linux systems or if ``fc-list`` is unavailable/fails.
    """
    if not sys.platform.startswith("linux"):
        return None
    fc_list = shutil.which("fc-list")
    if not fc_list:
        return None
    try:
        r = subprocess.run(
            [fc_list, ":lang=zh", "family"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    return bool(r.stdout.strip())


def check_pdf_cjk_font_warning(html_text: str) -> str | None:
    """Return an actionable warning if rendering CJK HTML on Linux without CJK fonts."""
    if _CJK_CHAR_RE.search(html_text) and has_linux_cjk_font() is False:
        return (
            "当前 Linux 环境未检测到中文字体（fc-list :lang=zh 为空），PDF 中的中文可能显示为空白/方框；"
            "建议安装中文字体（如 Ubuntu/Debian: sudo apt install fonts-noto-cjk）"
        )
    return None


def _collect_outline_nodes(root_outline: Any) -> list[Any]:
    """Depth-first walk of a pypdf ``/Outlines`` dictionary returning all bookmark nodes."""
    nodes: list[Any] = []

    def _walk(item: Any) -> None:
        cur = item
        seen: set[int] = set()
        while cur is not None:
            obj = cur.get_object() if hasattr(cur, "get_object") else cur
            oid = id(obj)
            if oid in seen:
                break
            seen.add(oid)
            nodes.append(obj)
            if "/First" in obj:
                _walk(obj["/First"])
            cur = obj.get("/Next")

    if root_outline is not None:
        root_obj = root_outline.get_object() if hasattr(root_outline, "get_object") else root_outline
        if "/First" in root_obj:
            _walk(root_obj["/First"])
    return nodes


def _apply_pdf_metadata(pdf_path: Path, opts: RenderOptions, outline_titles: list[str] | None = None) -> int:
    """Attach PDF title/author/subject metadata via pypdf and restore math text in outline bookmarks."""
    import logging
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import NameObject, TextStringObject

    pypdf_log = logging.getLogger("pypdf")
    prev_level = pypdf_log.level
    pypdf_log.setLevel(logging.ERROR)
    try:
        reader = PdfReader(str(pdf_path))
        n_pages = len(reader.pages)
        writer = PdfWriter(clone_from=reader)
        meta: dict[str, str] = {
            "/Creator": "LectureWeaver",
            "/Producer": "LectureWeaver (Chromium PDF)",
        }
        title = opts.title or opts.course_name
        if title:
            meta["/Title"] = title
        if opts.author:
            meta["/Author"] = opts.author
        if opts.course_name:
            meta["/Subject"] = f"{opts.course_name} {opts.term}".strip()
        writer.add_metadata(meta)

        # Chromium drops KaTeX text from PDF outline titles (aria-hidden on .katex-html).
        # Patch outline node titles in DFS order when the node list aligns with our headings.
        if outline_titles and "/Outlines" in writer.root_object:
            nodes = _collect_outline_nodes(writer.root_object["/Outlines"])
            if len(nodes) == len(outline_titles):
                for node, expected in zip(nodes, outline_titles):
                    if expected:
                        node[NameObject("/Title")] = TextStringObject(expected)
            else:
                # Best-effort match by non-space skeleton when counts differ
                remaining = list(outline_titles)
                for node in nodes:
                    cur_t = str(node.get("/Title") or "")
                    cur_tokens = [tok for tok in re.split(r"\s+", cur_t.strip()) if tok]
                    if not cur_tokens:
                        continue
                    for idx, cand in enumerate(remaining):
                        if all(tok in cand for tok in cur_tokens) and len(cand) >= len(cur_t):
                            node[NameObject("/Title")] = TextStringObject(cand)
                            remaining.pop(idx)
                            break

        tmp = pdf_path.with_suffix(".pdf.lw-tmp")
        with tmp.open("wb") as f:
            writer.write(f)
        os.replace(tmp, pdf_path)
        return n_pages
    finally:
        pypdf_log.setLevel(prev_level)


class PdfBrowserSession:
    """Reusable Playwright Chromium browser for rendering multiple PDFs in one export run."""

    def __init__(self, preferred_browser: str | None = None) -> None:
        self.preferred_browser = preferred_browser
        self._pw_cm: Any = None
        self._pw: Any = None
        self._browser: Any = None
        self.failed: bool = False
        self.error: Exception | None = None

    def __enter__(self) -> PdfBrowserSession:
        try:
            from playwright.sync_api import sync_playwright

            channel, exe = detect_pdf_browser(self.preferred_browser)
            launch_kwargs: dict[str, Any] = {"headless": True}
            if exe:
                launch_kwargs["executable_path"] = exe
            elif channel:
                launch_kwargs["channel"] = channel

            self._pw_cm = sync_playwright()
            self._pw = self._pw_cm.__enter__()
            try:
                self._browser = self._pw.chromium.launch(**launch_kwargs)
            except Exception:
                if channel and not exe:
                    self._browser = self._pw.chromium.launch(headless=True)
                else:
                    raise
        except Exception as e:  # noqa: BLE001
            self.failed = True
            self.error = e
            self.close()
        return self

    @property
    def browser(self) -> Any:
        return self._browser

    def close(self) -> None:
        if self._browser is not None:
            try:
                self._browser.close()
            except Exception:  # noqa: BLE001
                pass
            self._browser = None
        if self._pw_cm is not None:
            try:
                self._pw_cm.__exit__(None, None, None)
            except Exception:  # noqa: BLE001
                pass
            self._pw_cm = None
            self._pw = None

    def __exit__(self, *_exc: Any) -> None:
        self.close()


def _render_page_to_pdf(
    browser: Any,
    html_file: Path,
    out_pdf: Path,
    opts: RenderOptions,
    math_errors: list[str],
    warnings: list[str],
) -> None:
    page = browser.new_page()
    try:
        page.goto(html_file.as_uri(), wait_until="load", timeout=60_000)
        page.wait_for_function("() => window.__LW_KATEX_DONE === true", timeout=30_000)
        # Wait for webfonts and images to finish loading
        page.evaluate(
            """async () => {
                if (document.fonts && document.fonts.ready) {
                    await document.fonts.ready;
                }
                const imgs = Array.from(document.images || []);
                await Promise.all(imgs.map(img => img.complete ? Promise.resolve() : new Promise(r => {
                    img.addEventListener('load', r, { once: true });
                    img.addEventListener('error', r, { once: true });
                })));
            }"""
        )
        errs = page.evaluate("() => window.__LW_MATH_ERRORS || []")
        if isinstance(errs, list):
            math_errors.extend(str(e) for e in errs)
            if math_errors:
                warnings.append(f"有 {len(math_errors)} 处公式 KaTeX 解析告警：{math_errors[0]}")

        margins = _pdf_margin_dict(opts.margin, opts.header_footer)
        pdf_kwargs: dict[str, Any] = {
            "path": str(out_pdf),
            "format": opts.page_size,
            "margin": margins,
            "print_background": True,
            "prefer_css_page_size": False,
            "outline": True,
            "tagged": True,
        }
        if opts.header_footer:
            h_tpl, f_tpl = _header_footer_templates(opts)
            pdf_kwargs["display_header_footer"] = True
            pdf_kwargs["header_template"] = h_tpl
            pdf_kwargs["footer_template"] = f_tpl
        else:
            pdf_kwargs["display_header_footer"] = False

        page.pdf(**pdf_kwargs)
    finally:
        page.close()


def render_html_to_pdf(
    html_text: str,
    out_pdf: Path,
    opts: RenderOptions,
    *,
    work_dir: Path | None = None,
    outline_titles: list[str] | None = None,
    browser_session: PdfBrowserSession | None = None,
) -> PdfRenderResult:
    """Render an HTML document to PDF using Playwright Chromium (with Chrome CLI fallback)."""
    out_pdf = out_pdf.resolve()
    out_pdf.parent.mkdir(parents=True, exist_ok=True)
    warnings: list[str] = []
    math_errors: list[str] = []
    cjk_warn = check_pdf_cjk_font_warning(html_text)
    if cjk_warn:
        warnings.append(cjk_warn)

    # Write document.html directly inside work_dir (if given) so relative asset paths resolve cleanly
    if work_dir is not None:
        html_file = work_dir / f"document-{os.getpid()}-{id(html_text)}.html"
        html_file.write_text(html_text, "utf-8")
        cleanup_html: Path | None = html_file
        tmp_ctx = None
    else:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="lw-pdf-")
        html_file = Path(tmp_ctx.name) / "document.html"
        html_file.write_text(html_text, "utf-8")
        cleanup_html = None

    try:
        rendered = False
        pw_error: Exception | None = None
        if browser_session is not None and browser_session.browser is not None:
            try:
                _render_page_to_pdf(browser_session.browser, html_file, out_pdf, opts, math_errors, warnings)
                rendered = True
            except Exception as e:  # noqa: BLE001
                pw_error = e
        elif browser_session is not None and browser_session.failed:
            pw_error = browser_session.error
        else:
            try:
                with PdfBrowserSession(opts.browser) as sess:
                    if sess.browser is not None:
                        _render_page_to_pdf(sess.browser, html_file, out_pdf, opts, math_errors, warnings)
                        rendered = True
                    else:
                        pw_error = sess.error
            except Exception as e:  # noqa: BLE001
                pw_error = e

        if not rendered:
            # Fallback: direct system Chrome/Edge headless --print-to-pdf
            chrome_bin = _system_chrome_binary(opts.browser)
            if chrome_bin:
                cmd = [
                    chrome_bin,
                    "--headless=new",
                    "--disable-gpu",
                    "--no-sandbox",
                    "--allow-file-access-from-files",
                    f"--print-to-pdf={out_pdf}",
                    "--print-to-pdf-no-header" if not opts.header_footer else "--no-pdf-header-footer",
                    html_file.as_uri(),
                ]
                r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=90)
                if r.returncode == 0 and out_pdf.is_file() and out_pdf.stat().st_size > 0:
                    rendered = True
                    warnings.append("使用系统浏览器 CLI 回退模式生成 PDF（页眉/目录书签可能简化）")

        if not rendered:
            detail = str(pw_error).strip() if pw_error else "未知错误"
            raise ExportRenderError(
                f"无法启动浏览器生成 PDF：{detail}\n"
                "解决办法：安装 Google Chrome / Microsoft Edge，或在当前环境运行 `playwright install chromium`。"
            )
    finally:
        if cleanup_html is not None and cleanup_html.exists():
            cleanup_html.unlink(missing_ok=True)
        if tmp_ctx is not None:
            tmp_ctx.cleanup()

    pages = _apply_pdf_metadata(out_pdf, opts, outline_titles=outline_titles)
    return PdfRenderResult(path=out_pdf, pages=pages, math_errors=math_errors, warnings=warnings)
