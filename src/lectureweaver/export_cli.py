"""CLI subcommand registration for ``lw export`` (shareable course export)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from .cli import UserError, emit
from .export import (
    IMAGE_FORMATS,
    IMAGE_MODES,
    MATERIAL_LINK_MODES,
    MATH_MODES,
    PAGE_BREAK_MODES,
    PDF_IMAGE_FORMATS,
    PDF_MODES,
    PRESETS,
    TIME_LINK_MODES,
    ExportError,
    export_courses,
    make_config,
)
from .export_render import PAGE_SIZES, THEMES
from .kb import KB
from .media import human_bytes


def spec_export(sub: argparse._SubParsersAction) -> None:
    p = sub.add_parser(
        "export",
        help="将课程笔记与截图导出为可分享包（目录 / ZIP / 排版 PDF / 独立 HTML；不同于 lw note export 写回本地笔记目录）",
        description=(
            "将课程笔记与截图导出为可分享的目录、ZIP 归档、排版 PDF 或独立单文件 HTML。"
            "默认采用 share 预设（隐藏本机 file:// 路径与校园网登录链接、去除私密 frontmatter/来源块，"
            "仅打包被引用的截图）；任意参数均可覆盖预设。"
        ),
    )
    p.set_defaults(_fn=cmd_export)
    p.add_argument("--json", action="store_true", help="输出 JSON")

    # Selection
    sel = p.add_argument_group("筛选范围")
    sel.add_argument("--course", "-c", action="append", help="课程名/别名/课程号（模糊匹配，可多次指定）")
    sel.add_argument("--all-courses", action="store_true", help="导出当前学期所有已有笔记的课程")
    sel.add_argument("--input", "-i", action="append", help="独立导出本地 Markdown 文件或目录（可多次指定，无需 -c 课程名）")
    sel.add_argument("--term", help="学期，如 2026-2027-1（默认最新学期）")
    sel.add_argument("--week", "-w", help="教学周，如 14 或 10-14")
    sel.add_argument("--since", help="起始日期（含），如 2026-12-01 或 12-01")
    sel.add_argument("--until", help="结束日期（含），如 2026-12-14 或 12-14")
    sel.add_argument("--lecture", "-l", action="append", help="指定课时 ID（可多次）")
    sel.add_argument(
        "--kind",
        action="append",
        help="笔记类型（逗号分隔或多次指定）：all / lecture / topic / summary(review) / cards / explain（默认 all）",
    )

    # Formats & destination
    out_g = p.add_argument_group("输出格式与路径")
    out_g.add_argument(
        "--format",
        "-f",
        action="append",
        help="导出格式（逗号分隔或多次指定）：dir(md) / zip / pdf / html / all（默认 zip）",
    )
    out_g.add_argument(
        "--output",
        "-o",
        help="输出目录；单课程单文件格式时也可直接填 .zip / .pdf / .html 文件路径（默认 ./<课程名>-导出）",
    )
    out_g.add_argument(
        "--pdf-mode",
        choices=list(PDF_MODES),
        default=None,
        help="PDF 组织方式：merged（合集一册，课程默认）/ per-lecture（逐课或逐文件分册，--input 默认）/ both（两者都生成）",
    )
    out_g.add_argument("--merge-md", action="store_true", help="在 dir/zip 中额外生成单文件合集 Markdown")

    # Presets & privacy/content toggles
    cnt = p.add_argument_group("预设与内容/隐私选项（显式参数覆盖预设）")
    cnt.add_argument(
        "--preset",
        choices=list(PRESETS),
        default="share",
        help="预设方案：share（对外分享，默认）/ print（打印优化）/ study（复习备考含导读与薄弱点）/ archive（完整归档）",
    )
    cnt.add_argument(
        "--time-links",
        "--campus-links",
        dest="time_links",
        choices=list(TIME_LINK_MODES),
        default=None,
        help="课堂时间链接处理：plain（纯文本 [14:08]）/ keep（保留校园网链接）/ strip（移除）",
    )
    cnt.add_argument(
        "--material-links",
        choices=list(MATERIAL_LINK_MODES),
        default=None,
        help="本地资料 file:// 链接处理：text（纯文本书名页码）/ bundle（打包资料并改相对链接）/ strip（移除）/ keep（保留原链接）",
    )
    cnt.add_argument("--frontmatter", action=argparse.BooleanOptionalAction, default=None, help="Markdown 是否保留 YAML frontmatter")
    cnt.add_argument("--provenance", action=argparse.BooleanOptionalAction, default=None, help="是否保留底部来源说明块（lw:sources）")
    cnt.add_argument("--ai-tips", action=argparse.BooleanOptionalAction, default=None, help="是否保留 [!tip] AI 补充框")
    cnt.add_argument("--index", action=argparse.BooleanOptionalAction, default=None, help="dir/zip 是否生成 README.md 目录索引")
    cnt.add_argument("--guide", action=argparse.BooleanOptionalAction, default=None, help="是否包含课程导读页（00-课程导读）")
    cnt.add_argument("--learning", action=argparse.BooleanOptionalAction, default=None, help="导读页中是否包含个人薄弱点与知识点掌握索引")
    cnt.add_argument("--materials", action=argparse.BooleanOptionalAction, default=None, help="是否附带打包课程关联资料到 materials/")
    cnt.add_argument("--materials-pdf", action=argparse.BooleanOptionalAction, default=None, help="导出 PDF 时，将 Markdown（.md）课程资料逐份转为独立 PDF（跳过已有 .pdf 等非 Markdown 资料）")
    cnt.add_argument("--expand-callouts", action=argparse.BooleanOptionalAction, default=None, help="是否展开折叠 callout（如 [!question]-）")

    # Images
    img = p.add_argument_group("图片处理")
    img.add_argument("--images", choices=list(IMAGE_MODES), default=None, help="图片处理：copy（复制到 assets/）/ embed（内嵌 base64）/ omit（省略）")
    img.add_argument("--image-format", choices=list(IMAGE_FORMATS), default=None, help="图片格式转换：keep（原格式）/ webp / png / jpg")
    img.add_argument("--image-max-width", type=int, default=None, help="图片最大宽度像素（0=保持原图尺寸；默认 1600）")
    img.add_argument("--image-quality", type=int, default=None, help="webp/jpg 压缩质量（1–100，默认 80）")
    img.add_argument(
        "--pdf-image-format",
        choices=list(PDF_IMAGE_FORMATS),
        default=None,
        help="PDF 图片嵌入格式：auto（默认，将 webp 与大图不透明 png 转为原生 JPEG 减小体积）/ jpg / png / keep（保持原格式）",
    )
    img.add_argument(
        "--pdf-image-max-width",
        type=int,
        default=None,
        help="PDF 图片最大宽度像素（默认 auto 模式下上限 1440；0=保持原图尺寸；不影响 dir/zip）",
    )

    # Typography & PDF/HTML layout
    lay = p.add_argument_group("HTML / PDF 排版与版式")
    lay.add_argument("--theme", choices=list(THEMES), default=None, help="视觉主题：clean（默认）/ academic / warm / compact")
    lay.add_argument("--page-size", choices=list(PAGE_SIZES), default=None, help="PDF 纸张尺寸：A4（默认）/ Letter / B5 / A5")
    lay.add_argument("--margin", default=None, help="PDF 页边距：如 18mm 或 compact / normal / wide")
    lay.add_argument("--font-size", default=None, help="正文字号，如 10.5pt 或 10")
    lay.add_argument("--line-height", type=float, default=None, help="正文行高（默认 1.68）")
    lay.add_argument("--cover", action=argparse.BooleanOptionalAction, default=None, help="是否生成封面页")
    lay.add_argument("--toc", action=argparse.BooleanOptionalAction, default=None, help="是否生成目录页")
    lay.add_argument("--page-break", choices=list(PAGE_BREAK_MODES), default=None, help="课间分页：lecture（每课新页）/ none（连续排版）")
    lay.add_argument("--header-footer", action=argparse.BooleanOptionalAction, default=None, help="PDF 是否显示页眉页脚")
    lay.add_argument("--page-numbers", action=argparse.BooleanOptionalAction, default=None, help="PDF 页脚是否显示页码")
    lay.add_argument("--math", choices=list(MATH_MODES), default=None, help="数学公式渲染：katex（离线 KaTeX，默认）/ plain（纯文本代码）")
    lay.add_argument("--title", default=None, help="自定义导出标题（默认课程名）")
    lay.add_argument("--author", default=None, help="自定义作者/整理者署名（默认不显示）")
    lay.add_argument("--browser", default=None, help="PDF 渲染浏览器：chrome / msedge / chromium 或可执行文件路径")

    # Operational
    p.add_argument("--dry-run", action="store_true", help="仅预览匹配的课程、笔记、图片规模与生效配置，不写出文件")


def _try_ui():
    try:
        from . import ui  # type: ignore[import-not-found]

        return ui
    except ImportError:
        return None


def _render_report_text(res: dict[str, Any]) -> str:
    lines: list[str] = []
    prefix = "[预览] " if res["dry_run"] else ""
    fmts = ", ".join(res["formats"])
    lines.append(f"{prefix}导出预设：{res['preset']} | 格式：{fmts} | 目标：{res['output']}")
    for c in res["courses"]:
        label = f"{c['course_name']}（{c['term']}）" if c.get("term") else c["course_name"]
        lines.append(
            f"- {label}：笔记 {c['notes']} 篇，"
            f"引用图片 {c['images']} 张（约 {human_bytes(c['estimated_image_bytes'])}），"
            f"附带资料 {c['materials']} 份"
        )
        for art in c["artifacts"]:
            extra = []
            if art.get("pages") is not None:
                extra.append(f"{art['pages']} 页")
            if art.get("files") is not None:
                extra.append(f"{art['files']} 个文件")
            extra.append(human_bytes(art["size_bytes"]))
            lines.append(f"  → [{art['format']}] {art['path']}（{'，'.join(extra)}）")
        for w in c.get("warnings") or []:
            lines.append(f"  ! {w}")
    for w in res.get("warnings") or []:
        lines.append(f"! {w}")
    return "\n".join(lines)


def _render_report_rich(ui: Any, res: dict[str, Any]) -> None:
    prefix = "[预览] " if res["dry_run"] else ""
    fmts = ", ".join(res["formats"])
    if hasattr(ui, "print_kv"):
        ui.print_kv(
            f"{prefix}课程导出",
            [
                ("预设", res["preset"]),
                ("格式", fmts + (f"（PDF: {res['pdf_mode']}）" if "pdf" in res["formats"] else "")),
                ("主题 / 版式", f"{res['options']['theme']} · {res['options']['page_size']} · 边距 {res['options']['margin']}"),
                ("隐私策略", f"时间链接={res['options']['time_links']} · 资料链接={res['options']['material_links']} · frontmatter={'保留' if res['options']['frontmatter'] else '移除'}"),
                ("输出位置", res["output"]),
            ],
        )

    if res["dry_run"]:
        rows = [
            [
                c["course_name"],
                str(c["notes"]),
                str(c["images"]),
                human_bytes(c["estimated_image_bytes"]),
                str(c["materials"]),
            ]
            for c in res["courses"]
        ]
        if hasattr(ui, "print_table"):
            ui.print_table("待导出范围预览", ["课程", "笔记", "图片", "预计图片体积", "资料"], rows)
        else:
            print(_render_report_text(res))
    else:
        rows = []
        for c in res["courses"]:
            for art in c["artifacts"]:
                detail = []
                if art.get("pages") is not None:
                    detail.append(f"{art['pages']} 页")
                if art.get("files") is not None:
                    detail.append(f"{art['files']} 文件")
                rows.append(
                    [
                        c["course_name"],
                        art["format"].upper(),
                        " / ".join(detail) or "-",
                        human_bytes(art["size_bytes"]),
                        art["path"],
                    ]
                )
        if rows and hasattr(ui, "print_table"):
            ui.print_table("导出产物", ["课程", "格式", "规模", "大小", "路径"], rows)
        elif hasattr(ui, "ok"):
            ui.ok(_render_report_text(res))
        else:
            print(_render_report_text(res))

    all_warns = list(res.get("warnings") or [])
    for c in res["courses"]:
        all_warns.extend(c.get("warnings") or [])
    for w in all_warns:
        if hasattr(ui, "warn"):
            ui.warn(w)
        else:
            print(f"! {w}")


def cmd_export(args: argparse.Namespace) -> int:
    overrides: dict[str, Any] = {
        "courses": args.course or [],
        "all_courses": bool(args.all_courses),
        "inputs": args.input or [],
        "term": args.term,
        "week": args.week,
        "since": args.since,
        "until": args.until,
        "lectures": args.lecture or [],
        "kinds": args.kind or [],
        "formats": args.format or ["zip"],
        "output": Path(args.output) if args.output else None,
        "pdf_mode": args.pdf_mode,
        "merge_md": bool(args.merge_md),
        "time_links": args.time_links,
        "material_links": args.material_links,
        "include_frontmatter": args.frontmatter,
        "include_provenance": args.provenance,
        "include_ai_tips": args.ai_tips,
        "include_index": args.index,
        "include_guide": args.guide,
        "include_learning": args.learning,
        "include_materials": args.materials,
        "materials_pdf": args.materials_pdf,
        "expand_callouts": args.expand_callouts,
        "expand_callouts_explicit": args.expand_callouts is not None,
        "images": args.images,
        "image_format": args.image_format,
        "image_max_width": args.image_max_width,
        "image_quality": args.image_quality,
        "pdf_image_format": args.pdf_image_format,
        "pdf_image_max_width": args.pdf_image_max_width,
        "theme": args.theme,
        "page_size": args.page_size,
        "margin": args.margin,
        "font_size": args.font_size,
        "line_height": args.line_height,
        "cover": args.cover,
        "toc": args.toc,
        "page_break": args.page_break,
        "header_footer": args.header_footer,
        "page_numbers": args.page_numbers,
        "math_mode": args.math,
        "title": args.title,
        "author": args.author,
        "browser": args.browser,
        "dry_run": bool(args.dry_run),
    }

    try:
        cfg = make_config(args.preset, **overrides)
    except ExportError as e:
        raise UserError(str(e)) from e

    json_mode = bool(getattr(args, "json", False))
    ui = _try_ui()

    def _progress(msg: str) -> None:
        if cfg.dry_run:
            return
        if json_mode:
            if sys.stderr.isatty():
                print(msg, file=sys.stderr, flush=True)
        elif ui is not None and hasattr(ui, "info") and hasattr(ui, "is_interactive") and ui.is_interactive():
            ui.info(msg)
        else:
            print(msg, flush=True)

    need_kb = bool(cfg.courses or cfg.all_courses or cfg.lectures) or not cfg.inputs
    kb = KB.open() if need_kb else None
    try:
        if ui is not None and hasattr(ui, "status") and hasattr(ui, "is_interactive") and ui.is_interactive() and not json_mode and not cfg.dry_run:
            with ui.status("正在导出课程笔记…", json_mode=json_mode) as st:
                def _st_progress(msg: str) -> None:
                    if hasattr(st, "update"):
                        st.update(msg)
                    else:
                        _progress(msg)

                res = export_courses(kb, cfg, progress=_st_progress)
        else:
            res = export_courses(kb, cfg, progress=_progress)
    except ExportError as e:
        raise UserError(str(e)) from e
    finally:
        if kb is not None:
            kb.close()

    if json_mode:
        emit(args, res)
    elif ui is not None and hasattr(ui, "print_table"):
        _render_report_rich(ui, res)
    else:
        emit(args, res, _render_report_text(res))
    return 0
