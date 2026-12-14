"""Configurable shareable course export engine (``lw export``).

Exports one or more courses' saved notes, screenshots, optional course guide,
and optional linked materials into any combination of:
* ``dir`` (alias ``md``) — clean portable Markdown folder with ``assets/``
* ``zip`` — self-contained shareable ZIP archive
* ``html`` — single-file offline HTML with embedded images and offline KaTeX
* ``pdf`` — publication-grade PDF (``merged``, ``per-lecture``, or ``both``)

Privacy & shareability are first-class: the default ``share`` preset strips
local ``file://`` URIs, converts campus-only playback URLs to plain timestamps,
omits personal YAML frontmatter / provenance / learning weak spots, and copies
only images actually referenced by the exported notes.
"""

from __future__ import annotations

import base64
import io
import os
import re
import shutil
import tempfile
import urllib.parse
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from PIL import Image

from .export_render import (
    PAGE_SIZES,
    THEMES,
    ExportRenderError,
    NoteSection,
    RenderOptions,
    build_html_document,
    normalize_margin,
    render_html_to_pdf,
)
from .kb import KB, loads
from .learning import overview as learning_overview
from .notes import NoteError, PROV_END, PROV_START, notes_root, safe_name, strip_frontmatter, sync_in, version_text
from .select import SelectError, _norm_date, current_term, find_courses

PRESETS = ("share", "print", "study", "archive")
FORMATS = ("dir", "zip", "pdf", "html")
FORMAT_ALIASES = {"md": "dir", "folder": "dir", "markdown": "dir"}
PDF_MODES = ("merged", "per-lecture", "both")
TIME_LINK_MODES = ("plain", "keep", "strip")
MATERIAL_LINK_MODES = ("text", "bundle", "strip", "keep")
IMAGE_MODES = ("copy", "embed", "omit")
IMAGE_FORMATS = ("keep", "webp", "png", "jpg")
PAGE_BREAK_MODES = ("lecture", "none")
MATH_MODES = ("katex", "plain")
KIND_ALIASES = {"summary": "review"}
VALID_KINDS = ("lecture", "review", "topic", "cards", "explain")


class ExportError(Exception):
    """User-facing error raised by export operations."""


@dataclass
class ExportConfig:
    # Selection
    courses: list[str] = field(default_factory=list)
    all_courses: bool = False
    term: str | None = None
    week: str | None = None
    since: str | None = None
    until: str | None = None
    lectures: list[str] = field(default_factory=list)
    kinds: list[str] = field(default_factory=list)  # empty = all

    # Formats & output
    formats: list[str] = field(default_factory=lambda: ["zip"])
    output: Path | None = None
    pdf_mode: str = "merged"
    merge_md: bool = False

    # Preset & content toggles
    preset: str = "share"
    time_links: str = "plain"  # plain | keep | strip
    material_links: str = "text"  # text | bundle | strip | keep
    include_frontmatter: bool = False
    include_provenance: bool = False
    include_ai_tips: bool = True
    include_index: bool = True
    include_guide: bool = False
    include_learning: bool = False
    include_materials: bool = False
    expand_callouts: bool = False
    expand_callouts_explicit: bool = False

    # Images
    images: str = "copy"  # copy | embed | omit
    image_format: str = "keep"  # keep | webp | png | jpg
    image_max_width: int = 1600  # 0 = original
    image_quality: int = 85

    # Typography & layout (HTML / PDF)
    theme: str = "clean"
    page_size: str = "A4"
    margin: str = "18mm"
    font_size: str = "10.5pt"
    line_height: float = 1.68
    cover: bool = True
    toc: bool = True
    page_break: str = "lecture"
    header_footer: bool = True
    page_numbers: bool = True
    math_mode: str = "katex"
    title: str | None = None
    author: str | None = None
    browser: str | None = None

    # Operational
    dry_run: bool = False
    sync_vault: bool = True


PRESET_DEFAULTS: dict[str, dict[str, Any]] = {
    "share": {
        "time_links": "plain",
        "material_links": "text",
        "include_frontmatter": False,
        "include_provenance": False,
        "include_ai_tips": True,
        "include_index": True,
        "include_guide": False,
        "include_learning": False,
        "include_materials": False,
        "expand_callouts": False,
        "images": "copy",
        "image_format": "keep",
        "image_max_width": 1600,
        "image_quality": 85,
        "theme": "clean",
        "page_size": "A4",
        "margin": "18mm",
        "cover": True,
        "toc": True,
        "page_break": "lecture",
        "header_footer": True,
        "page_numbers": True,
    },
    "print": {
        "time_links": "plain",
        "material_links": "text",
        "include_frontmatter": False,
        "include_provenance": False,
        "include_ai_tips": True,
        "include_index": True,
        "include_guide": False,
        "include_learning": False,
        "include_materials": False,
        "expand_callouts": True,
        "images": "copy",
        "image_format": "keep",
        "image_max_width": 1600,
        "image_quality": 88,
        "theme": "academic",
        "page_size": "A4",
        "margin": "18mm",
        "cover": True,
        "toc": True,
        "page_break": "lecture",
        "header_footer": True,
        "page_numbers": True,
    },
    "study": {
        "time_links": "plain",
        "material_links": "text",
        "include_frontmatter": False,
        "include_provenance": False,
        "include_ai_tips": True,
        "include_index": True,
        "include_guide": True,
        "include_learning": True,
        "include_materials": False,
        "expand_callouts": True,
        "images": "copy",
        "image_format": "keep",
        "image_max_width": 1600,
        "image_quality": 85,
        "theme": "warm",
        "page_size": "A4",
        "margin": "18mm",
        "cover": True,
        "toc": True,
        "page_break": "lecture",
        "header_footer": True,
        "page_numbers": True,
    },
    "archive": {
        "time_links": "keep",
        "material_links": "bundle",
        "include_frontmatter": True,
        "include_provenance": True,
        "include_ai_tips": True,
        "include_index": True,
        "include_guide": True,
        "include_learning": True,
        "include_materials": True,
        "expand_callouts": False,
        "images": "copy",
        "image_format": "keep",
        "image_max_width": 0,
        "image_quality": 92,
        "theme": "clean",
        "page_size": "A4",
        "margin": "18mm",
        "cover": True,
        "toc": True,
        "page_break": "lecture",
        "header_footer": True,
        "page_numbers": True,
    },
}


def make_config(preset: str = "share", **overrides: Any) -> ExportConfig:
    """Build an ``ExportConfig`` starting from ``preset`` with explicit overrides."""
    if preset not in PRESET_DEFAULTS:
        raise ExportError(f"不支持的预设：{preset}（可选：{' / '.join(PRESETS)}）")
    base = dict(PRESET_DEFAULTS[preset])
    base["preset"] = preset
    for k, v in overrides.items():
        if v is not None:
            base[k] = v
    cfg = ExportConfig(**base)
    validate_config(cfg)
    return cfg


def parse_formats(raw: list[str] | str | None) -> list[str]:
    if not raw:
        return ["zip"]
    items = [raw] if isinstance(raw, str) else raw
    out: list[str] = []
    for chunk in items:
        for tok in chunk.split(","):
            t = tok.strip().lower()
            if not t:
                continue
            if t == "all":
                for f in FORMATS:
                    if f not in out:
                        out.append(f)
                continue
            t = FORMAT_ALIASES.get(t, t)
            if t not in FORMATS:
                raise ExportError(f"不支持的导出格式：{tok}（可选：dir/md, zip, pdf, html, all）")
            if t not in out:
                out.append(t)
    return out or ["zip"]


def parse_kinds(raw: list[str] | str | None) -> list[str]:
    if not raw:
        return []
    items = [raw] if isinstance(raw, str) else raw
    out: list[str] = []
    for chunk in items:
        for tok in chunk.split(","):
            t = tok.strip().lower()
            if not t or t == "all":
                return []
            t = KIND_ALIASES.get(t, t)
            if t not in VALID_KINDS:
                raise ExportError(f"不支持的笔记类型：{tok}（可选：all, lecture, topic, summary/review, cards, explain）")
            if t not in out:
                out.append(t)
    return out


def validate_config(cfg: ExportConfig) -> None:
    cfg.formats = parse_formats(cfg.formats)
    cfg.kinds = parse_kinds(cfg.kinds)
    if cfg.pdf_mode not in PDF_MODES:
        raise ExportError(f"不支持的 PDF 模式：{cfg.pdf_mode}（可选：{' / '.join(PDF_MODES)}）")
    if cfg.time_links not in TIME_LINK_MODES:
        raise ExportError(f"不支持的时间链接模式：{cfg.time_links}")
    if cfg.material_links not in MATERIAL_LINK_MODES:
        raise ExportError(f"不支持的资料链接模式：{cfg.material_links}")
    if cfg.images not in IMAGE_MODES:
        raise ExportError(f"不支持的图片模式：{cfg.images}")
    if cfg.image_format not in IMAGE_FORMATS:
        raise ExportError(f"不支持的图片格式：{cfg.image_format}")
    if cfg.image_max_width < 0:
        raise ExportError("--image-max-width 不能为负数")
    if not (1 <= cfg.image_quality <= 100):
        raise ExportError("--image-quality 须在 1–100 之间")
    if cfg.theme not in THEMES:
        raise ExportError(f"不支持的主题：{cfg.theme}（可选：{' / '.join(THEMES)}）")
    if cfg.page_size not in PAGE_SIZES:
        raise ExportError(f"不支持的页面尺寸：{cfg.page_size}（可选：{' / '.join(PAGE_SIZES)}）")
    try:
        cfg.margin = normalize_margin(cfg.margin)
    except ExportRenderError as e:
        raise ExportError(str(e)) from e
    if cfg.page_break not in PAGE_BREAK_MODES:
        raise ExportError(f"不支持的分页策略：{cfg.page_break}")
    if cfg.math_mode not in MATH_MODES:
        raise ExportError(f"不支持的公式渲染模式：{cfg.math_mode}")
    if cfg.line_height <= 0.8 or cfg.line_height > 3.5:
        raise ExportError("--line-height 须在 0.8–3.5 之间")
    if re.fullmatch(r"\d+(?:\.\d+)?", str(cfg.font_size).strip()):
        cfg.font_size = f"{str(cfg.font_size).strip()}pt"


# ------------------------------------------------------------------ Course & note selection
def _parse_week_range(week_str: str) -> tuple[int, int]:
    m = re.fullmatch(r"\s*(\d+)\s*(?:-\s*(\d+))?\s*", week_str)
    if not m:
        raise ExportError("周次格式应为单个数字或区间，如 14 或 10-14")
    a, b = int(m.group(1)), int(m.group(2) or m.group(1))
    if a > b:
        a, b = b, a
    return a, b


def _select_courses(kb: KB, cfg: ExportConfig) -> list[dict]:
    term = cfg.term or current_term(kb)
    if cfg.lectures:
        marks = ",".join("?" * len(cfg.lectures))
        cids = [
            r["course_id"]
            for r in kb.q(f"SELECT DISTINCT course_id FROM lectures WHERE id IN ({marks})", *cfg.lectures)
        ]
        if not cids:
            raise ExportError(f"找不到指定课时：{', '.join(cfg.lectures)}")
        cmarks = ",".join("?" * len(cids))
        return [dict(r) for r in kb.q(f"SELECT * FROM courses WHERE id IN ({cmarks}) ORDER BY name", *cids)]

    if cfg.courses:
        picked: list[dict] = []
        seen: set[str] = set()
        for q in cfg.courses:
            cs = find_courses(kb, q, term)
            if not cs and cfg.term is None:
                cs = find_courses(kb, q, None)
            if not cs:
                raise ExportError(f"没有匹配“{q}”的课程（可用 `lw courses` 查看课程列表）")
            if len(cs) > 1:
                names = "、".join(c["name"] for c in cs[:6])
                raise ExportError(f"“{q}”匹配到 {len(cs)} 门课程（{names}），请写得更具体")
            c = dict(cs[0])
            if c["id"] not in seen:
                seen.add(c["id"])
                picked.append(c)
        return picked

    if not cfg.all_courses:
        raise ExportError("请指定要导出的课程（-c/--course <课程名>），或传入 --all-courses 导出全部有笔记的课程")

    where = "WHERE term=?" if term else ""
    params = [term] if term else []
    rows = kb.q(
        f"""SELECT c.* FROM courses c {where}
            AND EXISTS (SELECT 1 FROM notes n WHERE n.course_id=c.id AND n.current_version>0)
            ORDER BY c.name"""
        if where
        else """SELECT c.* FROM courses c
                WHERE EXISTS (SELECT 1 FROM notes n WHERE n.course_id=c.id AND n.current_version>0)
                ORDER BY c.name""",
        *params,
    )
    return [dict(r) for r in rows]


def _select_course_notes(kb: KB, course: dict, cfg: ExportConfig) -> list[dict]:
    rows = [
        dict(r)
        for r in kb.q(
            """SELECT n.*, l.date AS lec_date, l.week AS lec_week, l.start_period AS lec_period,
                      l.teacher AS lec_teacher, l.dir AS lec_dir
               FROM notes n
               LEFT JOIN lectures l ON l.id = n.lecture_id
               WHERE n.course_id = ? AND n.current_version > 0
               ORDER BY CASE WHEN n.kind = 'lecture' THEN 0 ELSE 1 END,
                        CASE WHEN l.date IS NULL THEN 1 ELSE 0 END,
                        l.date, l.start_period, n.created_at""",
            course["id"],
        )
    ]

    if cfg.kinds:
        rows = [r for r in rows if r["kind"] in cfg.kinds]

    if cfg.lectures:
        want = set(cfg.lectures)
        rows = [r for r in rows if r.get("lecture_id") in want]

    if cfg.week:
        wa, wb = _parse_week_range(cfg.week)
        rows = [r for r in rows if r.get("lec_week") is not None and wa <= int(r["lec_week"]) <= wb]

    if cfg.since:
        try:
            since_iso = _norm_date(cfg.since)
        except Exception as e:  # noqa: BLE001
            raise ExportError(f"起始日期格式不正确：{cfg.since}") from e
        rows = [r for r in rows if r.get("lec_date") and r["lec_date"] >= since_iso]

    if cfg.until:
        try:
            until_iso = _norm_date(cfg.until)
        except Exception as e:  # noqa: BLE001
            raise ExportError(f"结束日期格式不正确：{cfg.until}") from e
        rows = [r for r in rows if r.get("lec_date") and r["lec_date"] <= until_iso]

    return rows


# ------------------------------------------------------------------ Markdown transforms & assets
_FENCE_RE = re.compile(r"(^[ \t]*```[^\n]*\n.*?^[ \t]*```[ \t]*$|^[ \t]*~~~[^\n]*\n.*?^[ \t]*~~~[ \t]*$)", re.M | re.S)
_INLINE_CODE_RE = re.compile(r"(`+)(?:(?!\1).)+?\1")
_PROV_BLOCK_RE = re.compile(re.escape(PROV_START) + r".*?" + re.escape(PROV_END) + r"[ \t]*\n?", re.S)
_CAMPUS_TIME_LINK_RE = re.compile(
    r"\[(\d{1,2}:\d{2}(?::\d{2})?)\]\(https?://[^)\s]*(?:nwafu|nwsuaf)\.edu\.cn[^)\s]*\)"
)
_CAMPUS_ANY_LINK_RE = re.compile(
    r"\[([^\]]+)\]\(https?://[^)\s]*(?:nwafu|nwsuaf)\.edu\.cn[^)\s]*\)"
)
_FILE_LINK_RE = re.compile(r"\[([^\]]+)\]\((file://[^)\s]+)\)")
_MD_IMG_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
_WIKI_IMG_RE = re.compile(r"!\[\[([^\]|]+?\.(?:webp|png|jpe?g|gif|svg|bmp))(?:\|([^\]]*))?\]\]", re.I)
_AI_TIP_START_RE = re.compile(r"^>[ \t]*\[!(?:tip|hint)\][+-]?(?:[ \t]+.*)?$", re.I)
_ATTACH_FRAME_RE = re.compile(r"attachments/([^/]+)/(F\d+)\.[A-Za-z0-9]+$")


@dataclass
class AssetRecord:
    key: str
    src: Path
    rel_dest: str  # relative path under export root, e.g. "assets/2026-12-09_.../F005.webp"
    mime: str
    data: bytes | None = None  # processed bytes cache


def _strip_ai_tip_callouts(md_text: str) -> str:
    lines = md_text.splitlines()
    out: list[str] = []
    in_fence = False
    fence_char = ""
    i = 0
    n = len(lines)
    while i < n:
        ln = lines[i]
        s = ln.lstrip()
        if not in_fence and (s.startswith("```") or s.startswith("~~~")):
            in_fence = True
            fence_char = s[:3]
            out.append(ln)
            i += 1
            continue
        if in_fence:
            if s.startswith(fence_char):
                in_fence = False
            out.append(ln)
            i += 1
            continue
        if _AI_TIP_START_RE.match(ln):
            i += 1
            while i < n and lines[i].startswith(">"):
                i += 1
            # Collapse an extra trailing blank line if we already have one
            if out and out[-1].strip() == "" and i < n and lines[i].strip() == "":
                i += 1
            continue
        out.append(ln)
        i += 1
    return "\n".join(out)


def _resolve_local_image(kb: KB, note: dict, raw_target: str, vault_root: Path | None) -> Path | None:
    decoded = urllib.parse.unquote(raw_target.strip())
    if decoded.startswith("file://"):
        u = urllib.parse.urlparse(decoded)
        p = Path(urllib.parse.unquote(u.path))
        if p.is_file():
            return p

    # 1. Relative to note's vault file
    if vault_root and note.get("vault_path"):
        note_dir = (vault_root / note["vault_path"]).parent
        cand = (note_dir / decoded).resolve()
        if cand.is_file():
            return cand
        cand2 = (vault_root / decoded).resolve()
        if cand2.is_file():
            return cand2

    # 2. Direct KB lecture frames fallback (attachments/<lecture_id>/<fid>.webp)
    m = _ATTACH_FRAME_RE.search(decoded.replace("\\", "/"))
    if m:
        lid, fid = m.group(1), m.group(2)
        lec = kb.q1("SELECT dir FROM lectures WHERE id=?", lid)
        if lec and lec["dir"]:
            for ext in (".webp", ".png", ".jpg", ".jpeg"):
                cand = kb.abs(lec["dir"]) / "frames" / f"{fid}{ext}"
                if cand.is_file():
                    return cand

    # 3. Current note's own lecture dir
    if note.get("lec_dir"):
        name = Path(decoded).name
        cand = kb.abs(note["lec_dir"]) / "frames" / name
        if cand.is_file():
            return cand

    # 4. Direct filesystem path
    p = Path(decoded)
    if p.is_file():
        return p
    return None


def _process_image_bytes(src: Path, cfg: ExportConfig) -> tuple[bytes, str, str]:
    """Return ``(processed_bytes, ext_without_dot, mime_type)``."""
    orig_ext = src.suffix.lower().lstrip(".") or "png"
    target_fmt = orig_ext if cfg.image_format == "keep" else cfg.image_format
    if target_fmt == "jpeg":
        target_fmt = "jpg"

    mime_map = {
        "webp": "image/webp",
        "png": "image/png",
        "jpg": "image/jpeg",
        "gif": "image/gif",
        "svg": "image/svg+xml",
        "bmp": "image/bmp",
    }

    # Fast path: keep original SVG/GIF or untouched image without re-encoding
    if orig_ext == "svg":
        return src.read_bytes(), "svg", "image/svg+xml"

    needs_reencode = (cfg.image_format != "keep" and target_fmt != orig_ext) or cfg.image_max_width > 0
    if not needs_reencode:
        return src.read_bytes(), orig_ext, mime_map.get(orig_ext, "application/octet-stream")

    with Image.open(src) as im:
        changed = cfg.image_format != "keep" and target_fmt != orig_ext
        if cfg.image_max_width > 0 and im.width > cfg.image_max_width:
            ratio = cfg.image_max_width / float(im.width)
            new_h = max(1, int(round(im.height * ratio)))
            im = im.resize((cfg.image_max_width, new_h), Image.Resampling.LANCZOS)
            changed = True

        if not changed:
            return src.read_bytes(), orig_ext, mime_map.get(orig_ext, "application/octet-stream")

        buf = io.BytesIO()
        if target_fmt == "jpg":
            if im.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", im.size, (255, 255, 255))
                im_rgba = im.convert("RGBA")
                bg.paste(im_rgba, mask=im_rgba.split()[-1])
                im = bg
            elif im.mode != "RGB":
                im = im.convert("RGB")
            im.save(buf, format="JPEG", quality=cfg.image_quality, optimize=True)
        elif target_fmt == "png":
            im.save(buf, format="PNG", optimize=True)
        elif target_fmt == "webp":
            im.save(buf, format="WEBP", quality=cfg.image_quality, method=4)
        else:
            im.save(buf, format=im.format or "PNG")
        return buf.getvalue(), target_fmt, mime_map.get(target_fmt, "image/png")


def _url_encode_rel(rel: str) -> str:
    return "/".join(urllib.parse.quote(part) for part in Path(rel).parts)


def _file_uri_to_path(uri: str) -> tuple[Path | None, str]:
    parsed = urllib.parse.urlparse(uri)
    if parsed.scheme != "file":
        return None, ""
    raw_path = urllib.parse.unquote(parsed.path)
    # Windows file:///C:/... handling
    if os.name == "nt" and re.match(r"^/[A-Za-z]:/", raw_path):
        raw_path = raw_path[1:]
    anchor = f"#{parsed.fragment}" if parsed.fragment else ""
    p = Path(raw_path)
    return (p if p.is_file() else None), anchor


def _transform_note_markdown(
    kb: KB,
    note: dict,
    raw_text: str,
    cfg: ExportConfig,
    vault_root: Path | None,
    assets: dict[str, AssetRecord],
    bundled_materials: dict[str, Path],
    warnings: list[str],
    *,
    for_html_or_pdf: bool = False,
    html_embed_images: bool = False,
    pdf_asset_dir: Path | None = None,
) -> str:
    """Transform a single note according to ``cfg`` and collect referenced assets."""
    fm_block = ""
    body = raw_text
    if cfg.include_frontmatter and not for_html_or_pdf:
        m_fm = re.match(r"\A---\n.*?\n---\n", raw_text, re.S)
        if m_fm:
            fm_block = m_fm.group(0)
            body = raw_text[m_fm.end() :]
    else:
        body = strip_frontmatter(raw_text)

    if not cfg.include_provenance:
        body = _PROV_BLOCK_RE.sub("", body)

    if not cfg.include_ai_tips:
        body = _strip_ai_tip_callouts(body)

    # Protect code fences & inline code before rewriting links/images
    code_stash: list[str] = []

    def _stash(m: re.Match[str]) -> str:
        idx = len(code_stash)
        code_stash.append(m.group(0))
        return f"\x00LWEXP_CODE_{idx}\x00"

    protected = _FENCE_RE.sub(_stash, body)
    protected = _INLINE_CODE_RE.sub(_stash, protected)

    # 1. Campus time links
    if cfg.time_links == "plain":
        protected = _CAMPUS_TIME_LINK_RE.sub(r"[\1]", protected)
        protected = _CAMPUS_ANY_LINK_RE.sub(r"\1", protected)
    elif cfg.time_links == "strip":
        protected = _CAMPUS_TIME_LINK_RE.sub("", protected)
        protected = _CAMPUS_ANY_LINK_RE.sub(r"\1", protected)
        protected = re.sub(r"[ \t]{2,}", " ", protected)
    # else "keep": leave clickable campus URLs untouched

    # 2. Local file:// material links
    def _mat_link_repl(m: re.Match[str]) -> str:
        label, uri = m.group(1), m.group(2)
        mode = cfg.material_links
        if mode == "strip":
            return ""
        if mode == "keep" and not for_html_or_pdf:
            return m.group(0)
        if mode == "bundle" and not for_html_or_pdf:
            src_p, anchor = _file_uri_to_path(uri)
            if src_p is not None:
                dest_name = _register_material(bundled_materials, src_p)
                return f"[{label}]({_url_encode_rel('materials/' + dest_name)}{anchor})"
        # Default "text" (and HTML/PDF fallback so zero file:// URIs ever leak)
        return label

    protected = _FILE_LINK_RE.sub(_mat_link_repl, protected)

    # 3. Images (Markdown + Obsidian wikilinks)
    def _handle_image(alt: str, target: str) -> str:
        if cfg.images == "omit":
            return f"*[截图：{alt}]*" if alt else ""
        if re.match(r"^(?:https?|data):", target, re.I):
            return f"![{alt}]({target})"

        src = _resolve_local_image(kb, note, target, vault_root)
        if src is None:
            warnings.append(f"笔记 {note['id']} 引用的图片未找到：{target}")
            return f"*[缺失图片：{alt or target}]*"

        key = str(src.resolve())
        rec = assets.get(key)
        if rec is None:
            if cfg.dry_run:
                orig_ext = src.suffix.lower().lstrip(".") or "png"
                ext = orig_ext if cfg.image_format == "keep" else cfg.image_format
                mime = f"image/{'jpeg' if ext == 'jpg' else ext}"
                data = None
            else:
                data, ext, mime = _process_image_bytes(src, cfg)
            lec_part = safe_name(note.get("lecture_id") or note["id"], 60)
            stem = safe_name(src.stem, 50)
            rel_dest = f"assets/{lec_part}/{stem}.{ext}"
            # Avoid rare filename collisions from different source paths
            existing_rels = {a.rel_dest for a in assets.values()}
            n_dup = 2
            while rel_dest in existing_rels:
                rel_dest = f"assets/{lec_part}/{stem}_{n_dup}.{ext}"
                n_dup += 1
            rec = AssetRecord(key=key, src=src, rel_dest=rel_dest, mime=mime, data=data)
            assets[key] = rec

        if cfg.dry_run:
            return f"![{alt}]({_url_encode_rel(rec.rel_dest)})"

        if for_html_or_pdf:
            if html_embed_images:
                b64 = base64.b64encode(rec.data or b"").decode("ascii")
                return f"![{alt}](data:{rec.mime};base64,{b64})"
            if pdf_asset_dir is not None:
                dest_p = pdf_asset_dir / rec.rel_dest
                if not dest_p.is_file():
                    dest_p.parent.mkdir(parents=True, exist_ok=True)
                    dest_p.write_bytes(rec.data or b"")
                return f"![{alt}]({_url_encode_rel(rec.rel_dest)})"

        if cfg.images == "embed":
            b64 = base64.b64encode(rec.data or b"").decode("ascii")
            return f"![{alt}](data:{rec.mime};base64,{b64})"

        return f"![{alt}]({_url_encode_rel(rec.rel_dest)})"

    protected = _MD_IMG_RE.sub(lambda m: _handle_image(m.group(1).strip(), m.group(2).strip()), protected)
    protected = _WIKI_IMG_RE.sub(
        lambda m: _handle_image((m.group(2) or Path(m.group(1)).stem).strip(), m.group(1).strip()),
        protected,
    )

    for idx in range(len(code_stash) - 1, -1, -1):
        protected = protected.replace(f"\x00LWEXP_CODE_{idx}\x00", code_stash[idx])

    cleaned = protected.strip() + "\n"
    return (fm_block + "\n" + cleaned) if fm_block else cleaned


def _register_material(bundled: dict[str, Path], src: Path) -> str:
    resolved = src.resolve()
    for name, existing in bundled.items():
        if existing == resolved:
            return name
    base = safe_name(src.stem, 60) + src.suffix
    cand = base
    n = 2
    while cand in bundled:
        cand = f"{safe_name(src.stem, 54)}_{n}{src.suffix}"
        n += 1
    bundled[cand] = resolved
    return cand


def _course_materials(kb: KB, course_id: str) -> list[dict]:
    return [
        dict(r)
        for r in kb.q(
            """SELECT DISTINCT m.* FROM materials m
               JOIN material_links ml ON ml.material_id = m.id
               WHERE (ml.target_type = 'course' AND ml.target_id = ?)
                  OR (ml.target_type = 'lecture' AND ml.target_id IN (SELECT id FROM lectures WHERE course_id = ?))
               ORDER BY m.imported_at""",
            course_id,
            course_id,
        )
    ]


def _build_course_guide_md(kb: KB, course: dict, notes_list: list[dict], cfg: ExportConfig) -> str:
    prof = loads(course.get("profile"), {}) or {}
    lines = [f"# {course['name']} · 课程导读", ""]
    lines.append("## 课程概况")
    lines.append("")
    lines.append(f"- **课程名称**：{course['name']}")
    if course.get("term"):
        lines.append(f"- **学期**：{course['term']}")
    if course.get("code"):
        lines.append(f"- **课程号**：{course['code']}")
    if course.get("teacher"):
        lines.append(f"- **任课教师**：{course['teacher']}")
    lines.append(f"- **本次导出笔记**：{len(notes_list)} 篇")
    if prof.get("note_prefs"):
        lines.append(f"- **学习与符号约定**：{prof['note_prefs']}")
    lines.append("")

    lines.append("## 笔记目录")
    lines.append("")
    for n in notes_list:
        title = n.get("title") or n["id"]
        if n["kind"] == "lecture" and n.get("lec_date"):
            wk = f"第 {n['lec_week']} 周" if n.get("lec_week") else "课时"
            lines.append(f"- `{n['lec_date']}`（{wk}）：**{title}**")
        else:
            lines.append(f"- [{_kind_label(n['kind'])}] **{title}**")
    lines.append("")

    if cfg.include_learning:
        learn_items = learning_overview(kb, course["id"])
        if learn_items:
            focus = [
                it for it in learn_items
                if it.get("open_misconceptions") or it.get("state") in ("shaky", "introduced")
            ]
            lines.append("## 重点关注与薄弱点")
            lines.append("")
            if focus:
                for it in focus:
                    lines.append(f"- **{it['name']}**（{it['state_name']}）：{it['rationale']}")
                    for mis in it.get("open_misconceptions") or []:
                        lines.append(f"  - 待纠正误解：{mis}")
            else:
                lines.append("当前暂无标记为“不稳”或“待纠正误解”的知识点。")
            lines.append("")

            lines.append("## 知识点掌握索引")
            lines.append("")
            lines.append("| 知识点 | 状态 | 依据 |")
            lines.append("|---|---|---|")
            for it in learn_items:
                rat = str(it.get("rationale") or "").replace("|", "\\|")
                lines.append(f"| {it['name']} | {it['state_name']} | {rat} |")
            lines.append("")

    return "\n".join(lines).strip() + "\n"


def _kind_label(kind: str) -> str:
    return {
        "lecture": "课时",
        "review": "复习总结",
        "topic": "专题",
        "cards": "知识卡片",
        "explain": "讲解",
        "guide": "导读",
    }.get(kind, kind)


def _note_filename(idx: int, note: dict) -> str:
    title = safe_name(note.get("title") or note["id"], 48)
    if note["kind"] == "lecture" and note.get("lec_date"):
        wk = f"第{note['lec_week']}周" if note.get("lec_week") else ""
        parts = [f"{idx:02d}", note["lec_date"], wk, title]
        return "-".join(p for p in parts if p) + ".md"
    return f"{idx:02d}-{_kind_label(note['kind'])}-{title}.md"


def _note_eyebrow(note: dict) -> str:
    if note["kind"] == "lecture":
        parts = []
        if note.get("lec_date"):
            parts.append(note["lec_date"])
        if note.get("lec_week"):
            parts.append(f"第 {note['lec_week']} 周")
        if note.get("lec_teacher"):
            parts.append(note["lec_teacher"])
        return " · ".join(parts)
    return _kind_label(note["kind"])


def _build_readme_md(
    course: dict,
    entries: list[tuple[str, str, str]],  # (filename, title, eyebrow)
    bundled_materials: dict[str, Path],
    cfg: ExportConfig,
    has_merged_md: bool,
    merged_md_name: str,
) -> str:
    title = cfg.title or f"{course['name']} · 课堂笔记合集"
    lines = [f"# {title}", ""]
    meta_bits = []
    if course.get("term"):
        meta_bits.append(f"学期：`{course['term']}`")
    if course.get("teacher"):
        meta_bits.append(f"教师：{course['teacher']}")
    meta_bits.append(f"共 {len(entries)} 篇")
    meta_bits.append(f"导出日期：{datetime.now():%Y-%m-%d}")
    if cfg.author:
        meta_bits.append(f"整理：{cfg.author}")
    lines.append(" | ".join(meta_bits))
    lines.append("")

    if has_merged_md:
        lines.append(f"> 完整合集单文件：[{merged_md_name}]({_url_encode_rel(merged_md_name)})")
        lines.append("")

    lines.append("## 目录")
    lines.append("")
    for fname, ntitle, eyebrow in entries:
        suffix = f" — {eyebrow}" if eyebrow else ""
        lines.append(f"- [{ntitle}]({_url_encode_rel(fname)}){suffix}")
    lines.append("")

    if bundled_materials:
        lines.append("## 附带课程资料")
        lines.append("")
        for mname in sorted(bundled_materials):
            lines.append(f"- [{mname}]({_url_encode_rel('materials/' + mname)})")
        lines.append("")

    return "\n".join(lines)


# ------------------------------------------------------------------ Export execution
@dataclass
class ExportArtifact:
    format: str  # dir | zip | html | pdf
    path: str
    size_bytes: int
    pages: int | None = None
    files: int | None = None


@dataclass
class CourseExportReport:
    course_id: str
    course_name: str
    term: str
    notes: int
    images: int
    materials: int
    estimated_image_bytes: int
    artifacts: list[ExportArtifact] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    note_titles: list[str] = field(default_factory=list)


def _dir_stats(root: Path) -> tuple[int, int]:
    files = 0
    total = 0
    for p in root.rglob("*"):
        if p.is_file():
            files += 1
            total += p.stat().st_size
    return files, total


def _build_render_options(
    course: dict,
    notes_list: list[dict],
    cfg: ExportConfig,
    *,
    is_single_lecture: bool = False,
    single_title: str | None = None,
) -> RenderOptions:
    dates = [n["lec_date"] for n in notes_list if n.get("lec_date")]
    weeks = sorted({int(n["lec_week"]) for n in notes_list if n.get("lec_week") is not None})
    meta_items: list[tuple[str, str]] = []
    if course.get("teacher"):
        meta_items.append(("任课教师", course["teacher"]))
    if course.get("code"):
        meta_items.append(("课程编号", course["code"]))
    if weeks:
        wk_str = f"第 {weeks[0]} 周" if len(weeks) == 1 else f"第 {weeks[0]}–{weeks[-1]} 周"
        meta_items.append(("周次范围", wk_str))
    if dates:
        d_str = dates[0] if dates[0] == dates[-1] else f"{dates[0]} 至 {dates[-1]}"
        meta_items.append(("日期跨度", d_str))
    meta_items.append(("笔记数量", f"{len(notes_list)} 篇"))
    meta_items.append(("导出日期", datetime.now().strftime("%Y-%m-%d")))

    doc_title = single_title or cfg.title or f"{course['name']} 课堂笔记"
    subtitle = f"{course['name']} · 课堂笔记整理" if single_title else "西农课堂实录与课程资料整理"

    # For PDF, expand folded callouts by default unless the user explicitly opted out
    return RenderOptions(
        theme=cfg.theme,
        page_size=cfg.page_size,
        margin=cfg.margin,
        font_size=cfg.font_size,
        line_height=cfg.line_height,
        cover=False if is_single_lecture else cfg.cover,
        toc=False if is_single_lecture else cfg.toc,
        page_break=cfg.page_break,
        header_footer=cfg.header_footer,
        page_numbers=cfg.page_numbers,
        math_mode=cfg.math_mode,
        expand_callouts=cfg.expand_callouts,
        title=doc_title,
        subtitle=subtitle,
        author=cfg.author or "",
        course_name=course["name"],
        term=course.get("term") or "",
        meta_items=meta_items,
        browser=cfg.browser,
    )


def export_courses(
    kb: KB,
    cfg: ExportConfig,
    *,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run course export according to ``cfg`` and return a JSON-serializable report."""
    validate_config(cfg)
    log = progress or (lambda _m: None)
    courses = _select_courses(kb, cfg)
    if not courses:
        raise ExportError("没有找到可导出的课程或已保存笔记")

    try:
        vault_root: Path | None = notes_root()
    except NoteError:
        vault_root = None

    # Determine base output location & whether -o is an explicit single file path
    multi_course = len(courses) > 1
    explicit_file_target: Path | None = None
    if cfg.output is not None and not multi_course and len(cfg.formats) == 1:
        fmt0 = cfg.formats[0]
        suf = cfg.output.suffix.lower()
        if (fmt0 == "zip" and suf == ".zip") or (fmt0 == "html" and suf == ".html") or (
            fmt0 == "pdf" and cfg.pdf_mode == "merged" and suf == ".pdf"
        ):
            explicit_file_target = cfg.output.expanduser().resolve()

    if explicit_file_target is not None:
        base_out = explicit_file_target.parent
    elif cfg.output is not None:
        base_out = cfg.output.expanduser().resolve()
    else:
        default_name = f"{safe_name(courses[0]['name'], 40)}-导出" if not multi_course else "lw-export"
        base_out = (Path.cwd() / default_name).resolve()

    course_reports: list[CourseExportReport] = []
    all_warnings: list[str] = []

    for c in courses:
        notes_list = _select_course_notes(kb, c, cfg)
        if not notes_list:
            msg = f"课程《{c['name']}》在当前筛选条件下没有已保存的笔记，已跳过"
            all_warnings.append(msg)
            continue

        # Sync latest user edits from Obsidian vault if available
        if cfg.sync_vault and vault_root is not None:
            for n in notes_list:
                try:
                    sync_in(kb, n)
                    fresh = kb.q1("SELECT current_version FROM notes WHERE id=?", n["id"])
                    if fresh:
                        n["current_version"] = fresh["current_version"]
                except NoteError:
                    pass

        if not cfg.dry_run:
            log(f"准备导出《{c['name']}》（{len(notes_list)} 篇笔记）…")

        # Collect raw texts
        raw_notes: list[tuple[dict, str]] = []
        for n in notes_list:
            raw_notes.append((n, version_text(kb, n["id"], n["current_version"])))

        assets: dict[str, AssetRecord] = {}
        bundled_materials: dict[str, Path] = {}
        c_warnings: list[str] = []

        if cfg.include_materials:
            for m in _course_materials(kb, c["id"]):
                mp = kb.abs(m["path"])
                if mp.is_file():
                    _register_material(bundled_materials, mp)

        # Transform notes for Markdown (also populates assets & bundled_materials for dry-run / dir / zip)
        md_entries: list[tuple[str, str, str, str, dict]] = []  # (fname, title, eyebrow, md_text, note)
        if cfg.include_guide:
            guide_md = _build_course_guide_md(kb, c, notes_list, cfg)
            md_entries.append(("00-课程导读.md", f"{c['name']} · 课程导读", "课程导读", guide_md, {"id": "guide", "kind": "guide"}))

        for idx, (n, raw_text) in enumerate(raw_notes, 1):
            transformed = _transform_note_markdown(
                kb,
                n,
                raw_text,
                cfg,
                vault_root,
                assets,
                bundled_materials,
                c_warnings,
                for_html_or_pdf=False,
            )
            fname = _note_filename(idx, n)
            ntitle = n.get("title") or n["id"]
            eyebrow = _note_eyebrow(n)
            md_entries.append((fname, ntitle, eyebrow, transformed, n))

        est_img_bytes = sum(
            (len(a.data) if a.data is not None else (a.src.stat().st_size if a.src.is_file() else 0))
            for a in assets.values()
        )

        rep = CourseExportReport(
            course_id=c["id"],
            course_name=c["name"],
            term=c.get("term") or "",
            notes=len(notes_list),
            images=len(assets),
            materials=len(bundled_materials),
            estimated_image_bytes=est_img_bytes,
            warnings=c_warnings,
            note_titles=[n.get("title") or n["id"] for n in notes_list],
        )

        if cfg.dry_run:
            course_reports.append(rep)
            continue

        course_stem = safe_name(cfg.title or c["name"], 50)
        course_out_dir = (base_out / safe_name(c["name"], 50)) if multi_course else base_out
        course_out_dir.mkdir(parents=True, exist_ok=True)

        # ---- 1. DIR / Markdown folder & ZIP ----
        need_dir = "dir" in cfg.formats
        need_zip = "zip" in cfg.formats
        if need_dir or need_zip:
            stage_ctx = None
            if need_dir:
                # If exporting multiple formats into the same folder, put md files under `markdown/` or directly in course_out_dir
                md_dir = (course_out_dir / "markdown") if len(cfg.formats) > 1 else course_out_dir
                md_dir.mkdir(parents=True, exist_ok=True)
            else:
                stage_ctx = tempfile.TemporaryDirectory(prefix="lw-exp-zip-")
                md_dir = Path(stage_ctx.name)

            try:
                log(f"写出 Markdown 与图片素材（{len(md_entries)} 篇，{len(assets)} 张图片）…")
                for fname, _ntitle, _eyebrow, md_text, _n in md_entries:
                    (md_dir / fname).write_text(md_text, "utf-8")

                merged_md_name = f"{course_stem}-合集.md"
                if cfg.merge_md:
                    merged_parts = []
                    for _fname, ntitle, eyebrow, md_text, _n in md_entries:
                        body_no_fm = strip_frontmatter(md_text).strip()
                        if eyebrow:
                            merged_parts.append(f"<!-- {eyebrow} -->\n{body_no_fm}")
                        else:
                            merged_parts.append(body_no_fm)
                    (md_dir / merged_md_name).write_text("\n\n---\n\n".join(merged_parts) + "\n", "utf-8")

                if cfg.include_index:
                    readme_md = _build_readme_md(
                        c,
                        [(f, t, e) for (f, t, e, _, _) in md_entries],
                        bundled_materials,
                        cfg,
                        cfg.merge_md,
                        merged_md_name,
                    )
                    (md_dir / "README.md").write_text(readme_md, "utf-8")

                if cfg.images == "copy":
                    for rec in assets.values():
                        dst = md_dir / rec.rel_dest
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        dst.write_bytes(rec.data or b"")

                for mname, msrc in bundled_materials.items():
                    dst = md_dir / "materials" / mname
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(msrc, dst)

                if need_dir:
                    n_files, total_b = _dir_stats(md_dir)
                    rep.artifacts.append(ExportArtifact(format="dir", path=str(md_dir), size_bytes=total_b, files=n_files))

                if need_zip:
                    zip_path = explicit_file_target if (explicit_file_target and explicit_file_target.suffix.lower() == ".zip") else (course_out_dir / f"{course_stem}.zip")
                    zip_path.parent.mkdir(parents=True, exist_ok=True)
                    log(f"打包 ZIP 归档 → {zip_path.name}…")
                    n_zfiles = 0
                    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                        for fp in sorted(md_dir.rglob("*")):
                            if fp.is_file():
                                arcname = f"{course_stem}/{fp.relative_to(md_dir).as_posix()}"
                                zf.write(fp, arcname)
                                n_zfiles += 1
                    rep.artifacts.append(
                        ExportArtifact(format="zip", path=str(zip_path), size_bytes=zip_path.stat().st_size, files=n_zfiles)
                    )
            finally:
                if stage_ctx is not None:
                    stage_ctx.cleanup()

        # ---- 2. Single-file HTML ----
        if "html" in cfg.formats:
            html_path = explicit_file_target if (explicit_file_target and explicit_file_target.suffix.lower() == ".html") else (course_out_dir / f"{course_stem}.html")
            html_path.parent.mkdir(parents=True, exist_ok=True)
            log(f"生成独立单文件 HTML → {html_path.name}…")
            html_sections = _build_render_sections(
                kb, c, notes_list, raw_notes, cfg, vault_root, assets, bundled_materials, c_warnings,
                html_embed_images=True, pdf_asset_dir=None,
            )
            r_opts = _build_render_options(c, notes_list, cfg)
            built = build_html_document(html_sections, r_opts, inline_katex=True)
            html_path.write_text(built.html, "utf-8")
            rep.artifacts.append(
                ExportArtifact(format="html", path=str(html_path), size_bytes=html_path.stat().st_size)
            )

        # ---- 3. PDF (merged / per-lecture / both) ----
        if "pdf" in cfg.formats:
            with tempfile.TemporaryDirectory(prefix="lw-pdf-assets-") as asset_td:
                pdf_asset_dir = Path(asset_td)
                pdf_sections = _build_render_sections(
                    kb, c, notes_list, raw_notes, cfg, vault_root, assets, bundled_materials, c_warnings,
                    html_embed_images=False, pdf_asset_dir=pdf_asset_dir,
                )
                # For PDF printing, default to expanded callouts unless user explicitly passed --no-expand-callouts
                pdf_expand = cfg.expand_callouts if cfg.expand_callouts_explicit else True

                if cfg.pdf_mode in ("merged", "both"):
                    pdf_path = explicit_file_target if (explicit_file_target and explicit_file_target.suffix.lower() == ".pdf") else (course_out_dir / f"{course_stem}.pdf")
                    log(f"渲染合集 PDF → {pdf_path.name}…")
                    r_opts = _build_render_options(c, notes_list, cfg)
                    r_opts.expand_callouts = pdf_expand
                    built = build_html_document(pdf_sections, r_opts, inline_katex=False)
                    try:
                        pdf_res = render_html_to_pdf(
                            built.html,
                            pdf_path,
                            r_opts,
                            work_dir=pdf_asset_dir,
                            outline_titles=built.outline_titles,
                        )
                    except ExportRenderError as e:
                        raise ExportError(str(e)) from e
                    for w in pdf_res.warnings:
                        if w not in rep.warnings:
                            rep.warnings.append(w)
                    rep.artifacts.append(
                        ExportArtifact(format="pdf", path=str(pdf_res.path), size_bytes=pdf_res.path.stat().st_size, pages=pdf_res.pages)
                    )

                if cfg.pdf_mode in ("per-lecture", "both"):
                    sub_pdf_dir = course_out_dir / "pdf" if (len(cfg.formats) > 1 or cfg.pdf_mode == "both") else course_out_dir
                    sub_pdf_dir.mkdir(parents=True, exist_ok=True)
                    for idx, sec in enumerate(pdf_sections, 1):
                        fname = f"{idx:02d}-{safe_name(sec.title, 48)}.pdf"
                        p_out = sub_pdf_dir / fname
                        log(f"渲染单篇 PDF ({idx}/{len(pdf_sections)}) → {fname}…")
                        r_opts = _build_render_options(c, notes_list, cfg, is_single_lecture=True, single_title=sec.title)
                        r_opts.expand_callouts = pdf_expand
                        built = build_html_document([sec], r_opts, inline_katex=False)
                        try:
                            pdf_res = render_html_to_pdf(
                                built.html,
                                p_out,
                                r_opts,
                                work_dir=pdf_asset_dir,
                                outline_titles=built.outline_titles,
                            )
                        except ExportRenderError as e:
                            raise ExportError(str(e)) from e
                        for w in pdf_res.warnings:
                            if w not in rep.warnings:
                                rep.warnings.append(w)
                        rep.artifacts.append(
                            ExportArtifact(format="pdf", path=str(pdf_res.path), size_bytes=pdf_res.path.stat().st_size, pages=pdf_res.pages)
                        )

        course_reports.append(rep)

    if not course_reports:
        raise ExportError("筛选条件下没有任何已保存的笔记可导出（请放宽 --week / --since / --kind 条件）")

    return {
        "dry_run": cfg.dry_run,
        "preset": cfg.preset,
        "formats": list(cfg.formats),
        "pdf_mode": cfg.pdf_mode,
        "output": str(explicit_file_target or base_out),
        "options": {
            "time_links": cfg.time_links,
            "material_links": cfg.material_links,
            "frontmatter": cfg.include_frontmatter,
            "provenance": cfg.include_provenance,
            "ai_tips": cfg.include_ai_tips,
            "index": cfg.include_index,
            "guide": cfg.include_guide,
            "learning": cfg.include_learning,
            "materials": cfg.include_materials,
            "expand_callouts": cfg.expand_callouts,
            "images": cfg.images,
            "image_format": cfg.image_format,
            "image_max_width": cfg.image_max_width,
            "image_quality": cfg.image_quality,
            "theme": cfg.theme,
            "page_size": cfg.page_size,
            "margin": cfg.margin,
            "font_size": cfg.font_size,
            "line_height": cfg.line_height,
            "cover": cfg.cover,
            "toc": cfg.toc,
            "page_break": cfg.page_break,
            "header_footer": cfg.header_footer,
            "page_numbers": cfg.page_numbers,
            "math": cfg.math_mode,
            "merge_md": cfg.merge_md,
        },
        "courses": [
            {
                "course_id": r.course_id,
                "course_name": r.course_name,
                "term": r.term,
                "notes": r.notes,
                "images": r.images,
                "materials": r.materials,
                "estimated_image_bytes": r.estimated_image_bytes,
                "note_titles": r.note_titles,
                "artifacts": [asdict(a) for a in r.artifacts],
                "warnings": r.warnings,
            }
            for r in course_reports
        ],
        "warnings": all_warnings,
    }


def _build_render_sections(
    kb: KB,
    course: dict,
    notes_list: list[dict],
    raw_notes: list[tuple[dict, str]],
    cfg: ExportConfig,
    vault_root: Path | None,
    assets: dict[str, AssetRecord],
    bundled_materials: dict[str, Path],
    warnings: list[str],
    *,
    html_embed_images: bool,
    pdf_asset_dir: Path | None,
) -> list[NoteSection]:
    sections: list[NoteSection] = []
    if cfg.include_guide:
        guide_md = _build_course_guide_md(kb, course, notes_list, cfg)
        sections.append(
            NoteSection(
                anchor="sec-00-guide",
                title=f"{course['name']} · 课程导读",
                eyebrow="课程导读",
                markdown=guide_md,
                kind="guide",
            )
        )
    for idx, (n, raw_text) in enumerate(raw_notes, 1):
        md_for_html = _transform_note_markdown(
            kb,
            n,
            raw_text,
            cfg,
            vault_root,
            assets,
            bundled_materials,
            warnings,
            for_html_or_pdf=True,
            html_embed_images=html_embed_images,
            pdf_asset_dir=pdf_asset_dir,
        )
        sections.append(
            NoteSection(
                anchor=f"sec-{idx:02d}",
                title=n.get("title") or n["id"],
                eyebrow=_note_eyebrow(n),
                markdown=md_for_html,
                kind=n["kind"],
            )
        )
    return sections
