"""Tests for ``lw export`` (export.py, export_render.py, export_cli.py)."""

from __future__ import annotations

import argparse
import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from conftest import make_course, make_lecture
from lectureweaver import export as E
from lectureweaver import export_cli as ECLI
from lectureweaver import export_render as ER
from lectureweaver import learning as L
from lectureweaver import notes as N


def _seed_rich_course(kb, tmp_path: Path):
    """Create a realistic course with 2 lectures, math, code, callouts, images, materials & learning state."""
    cid = make_course(kb, name="概率与算法", code="CS301")
    lid1 = make_lecture(kb, cid, lid="2026-12-07_CS301_p3-4", date="2026-12-07")
    lid2 = make_lecture(kb, cid, lid="2026-12-09_CS301_p3-4", date="2026-12-09")
    kb.x("UPDATE lectures SET week=14 WHERE id IN (?,?)", lid1, lid2)
    kb.db.commit()

    # Create real high-res WebP screenshots (including an orphan F099 that is NOT referenced!)
    for lid in (lid1, lid2):
        fdir = kb.abs(kb.q1("SELECT dir FROM lectures WHERE id=?", lid)["dir"]) / "frames"
        fdir.mkdir(parents=True, exist_ok=True)
        # Referenced screenshot F001 (RGBA 1200x600 so downscale & JPG alpha flatten are tested)
        Image.new("RGBA", (1200, 600), (30, 80, 160, 220)).save(fdir / "F001.webp", format="WEBP")
        # Orphan screenshot F099 (must NOT be copied to export!)
        Image.new("RGB", (800, 400), (200, 50, 50)).save(fdir / "F099.webp", format="WEBP")
        (fdir.parent / "frames.json").write_text(
            json.dumps(
                {
                    "frames": [
                        {"id": "F001", "clock": "10:15:00", "stream": "vga", "file": "frames/F001.webp", "ocr": "方差分析"},
                        {"id": "F099", "clock": "10:20:00", "stream": "vga", "file": "frames/F099.webp", "ocr": "未引用"},
                    ]
                },
                ensure_ascii=False,
            ),
            "utf-8",
        )

    # Seed a local material PDF
    mat_rel = "materials/m_abcdef123456/第8章讲义.pdf"
    mat_abs = kb.abs(mat_rel)
    mat_abs.parent.mkdir(parents=True, exist_ok=True)
    mat_abs.write_bytes(b"%PDF-1.4\n%fake pdf content\n")
    kb.x(
        "INSERT INTO materials(id,sha256,filename,kind,title,path,text_path,units,imported_at) VALUES(?,?,?,?,?,?,?,?,?)",
        "m_abcdef123456", "abc123", "第8章讲义.pdf", "pdf", "第8章讲义", mat_rel, "materials/m_abcdef123456/content.md", 32, 0,
    )
    kb.x(
        "INSERT INTO material_links(material_id,target_type,target_id,role) VALUES(?,?,?,?)",
        "m_abcdef123456", "course", cid, "slides",
    )
    kb.db.commit()

    # Save Lecture 1 note (dense LaTeX math + table + callouts + material link + screenshot)
    draft1 = """# 单因素方差分析与公式推导

- 总离差平方和分解为 $SST = SSE + SSA$，且 $X_{ij} = \\mu + \\alpha_i + \\varepsilon_{ij}$。

## 1. 平方和分解与 $E(SSE)$、$F$ 统计量

展开行均值并化简：{t 10:10:00}

$$\\begin{aligned}
SST &= \\sum_{i=1}^a \\sum_{j=1}^r (X_{ij} - \\bar{X}_{\\cdot\\cdot})^2 \\\\
&= SSE + SSA
\\end{aligned}$$

分段函数与矩阵关系连接：
$$f(x) = \\begin{cases} 1, & x > 0 \\\\ 0, & x \\le 0 \\end{cases}, \\quad M = \\begin{bmatrix} 1 & 2 \\\\ 3 & 4 \\end{bmatrix}, \\quad R \\bowtie S, \\quad \\boxed{F = \\frac{MSA}{MSE}}$$

| 符号 | 公式 | 说明 |
|---|---|---|
| $SST$ | $\\sum (X_{ij}-\\bar{X}_{\\cdot\\cdot})^2$ | 总变异 |
| $SSE$ | $\\sum (X_{ij}-\\bar{X}_{i\\cdot})^2$ | 组内误差 |

{f F001}

> [!quote] 资料：第8章讲义
> 见教材 {m m_abcdef123456 p.13}。

> [!tip] AI 补充
> 独立性是充分条件，记住不要漏乘系数 $r$。

> [!warning] 注意
> 课上口头易混淆 $f_A = a-1$ 与 $f_e = a(r-1)$。

> [!question]- 自测（点开看答案）
> 1. 为什么 $E(MSE)=\\sigma^2$ 恒成立？
>    答：因为 $SSE/\\sigma^2 \\sim \\chi^2(a(r-1))$ 不依赖 $H_0$。
"""
    n1 = N.get_or_create(kb, "lecture", lid1)
    N.save(kb, n1, draft1, {"model": "test"})

    # Save Lecture 2 note (code with $ and file:// inside code fence + screenshot)
    draft2 = """# 图的广度优先遍历与代码

{t 10:12:00} 使用队列实现 BFS：

```cpp
// Literal $HOME and file:///Users/secret/path and > [!tip] inside code must stay untouched
void bfs(int s) {
    queue<int> q;
    q.push(s);
}
```

内联代码 `$VAR` 也不应被当作公式。

{f F001}
"""
    n2 = N.get_or_create(kb, "lecture", lid2)
    N.save(kb, n2, draft2, {"model": "test"})

    # Save a learning concept & weak spot (must only appear when learning=True / study preset)
    c_rec = L.ensure_concept(kb, "科克伦定理", cid, "卡方分解独立性")
    L.log_event(kb, c_rec["id"], "answered", "wrong", "以为永远独立", {}, None, "test", "忘记H0前提")

    return cid, lid1, lid2


# ------------------------------------------------------------------ Config & Presets
def test_presets_and_explicit_overrides():
    s = E.make_config("share", courses=["CS301"])
    assert s.time_links == "plain"
    assert s.material_links == "text"
    assert s.include_frontmatter is False
    assert s.include_provenance is False
    assert s.include_learning is False

    p = E.make_config("print", courses=["CS301"])
    assert p.theme == "academic"
    assert p.expand_callouts is True

    st = E.make_config("study", courses=["CS301"])
    assert st.include_guide is True
    assert st.include_learning is True
    assert st.theme == "warm"

    a = E.make_config("archive", courses=["CS301"])
    assert a.include_frontmatter is True
    assert a.include_provenance is True
    assert a.time_links == "keep"
    assert a.material_links == "bundle"
    assert a.include_materials is True

    # Explicit overrides take precedence over preset
    over = E.make_config(
        "archive",
        courses=["CS301"],
        include_frontmatter=False,
        time_links="strip",
        theme="compact",
        formats=["md,html"],
    )
    assert over.include_frontmatter is False
    assert over.time_links == "strip"
    assert over.theme == "compact"
    assert over.formats == ["dir", "html"]

    with pytest.raises(E.ExportError):
        E.make_config("invalid_preset")
    with pytest.raises(E.ExportError):
        E.make_config("share", formats=["docx"])
    with pytest.raises(E.ExportError):
        E.make_config("share", image_quality=150)


# ------------------------------------------------------------------ Privacy, Links, Images, Formats
def test_share_export_privacy_orphan_exclusion_and_zip(kb, tmp_path):
    _seed_rich_course(kb, tmp_path)
    out = tmp_path / "share_out"
    cfg = E.make_config(
        "share",
        courses=["概率与算法"],
        formats=["dir", "zip", "html"],
        output=out,
        merge_md=True,
    )
    res = E.export_courses(kb, cfg)
    assert res["dry_run"] is False
    c_rep = res["courses"][0]
    assert c_rep["notes"] == 2
    # Only referenced F001 from both lectures (2 images); orphan F099 must be excluded!
    assert c_rep["images"] == 2

    md_dir = out / "markdown"
    assert (md_dir / "README.md").is_file()
    assert (md_dir / "概率与算法-合集.md").is_file()
    copied_imgs = list((md_dir / "assets").rglob("*.*"))
    assert len(copied_imgs) == 2
    assert all("F099" not in p.name for p in copied_imgs)

    note1_md = next(md_dir.glob("01-*.md")).read_text("utf-8")
    # Privacy guarantees in share preset:
    assert "file://" not in note1_md
    assert "nwafu.edu.cn" not in note1_md
    assert "lw_id:" not in note1_md
    assert "lw:sources" not in note1_md
    assert "[10:10]" in note1_md
    assert "《第8章讲义》 p.13" in note1_md
    assert "AI 补充" in note1_md

    # Code blocks must stay completely intact!
    note2_md = next(md_dir.glob("02-*.md")).read_text("utf-8")
    assert "file:///Users/secret/path" in note2_md
    assert "$HOME" in note2_md
    assert "> [!tip]" in note2_md

    # ZIP integrity & contents
    zip_path = out / "概率与算法.zip"
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path) as zf:
        assert zf.testzip() is None
        names = zf.namelist()
        assert any(n.endswith("/README.md") for n in names)
        assert any("assets/" in n and n.endswith("F001.webp") for n in names)
        assert not any("F099" in n for n in names)

    # Single-file HTML self-containment
    html_path = out / "概率与算法.html"
    html_txt = html_path.read_text("utf-8")
    assert "data:image/webp;base64," in html_txt
    assert "data:font/woff2;base64," in html_txt  # offline KaTeX fonts embedded!
    assert "file://" not in html_txt.replace("file:///Users/secret/path", "")  # only inside C++ code example!
    assert "cdn.jsdelivr.net" not in html_txt
    assert "unpkg.com" not in html_txt
    assert 'class="callout callout-tip"' in html_txt
    assert 'class="callout callout-warning"' in html_txt
    assert 'class="callout callout-quote"' in html_txt
    assert 'class="code-block' in html_txt


def test_archive_study_ai_tip_filter_and_material_bundling(kb, tmp_path):
    _seed_rich_course(kb, tmp_path)

    # Archive preset: keeps frontmatter, provenance, campus links, bundles materials
    arch_out = tmp_path / "arch"
    cfg_arch = E.make_config("archive", courses=["CS301"], formats=["dir"], output=arch_out)
    E.export_courses(kb, cfg_arch)
    note1 = next(arch_out.glob("01-*.md")).read_text("utf-8")
    assert "lw_id:" in note1
    assert "lw:sources" in note1
    assert "nwafu.edu.cn" in note1
    assert "(materials/" in note1
    assert (arch_out / "materials" / "第8章讲义.pdf").is_file()
    guide = (arch_out / "00-课程导读.md").read_text("utf-8")
    assert "科克伦定理" in guide and "忘记H0前提" in guide

    # Custom overrides: strip AI tips, strip time links, strip material links, omit images
    clean_out = tmp_path / "clean"
    cfg_clean = E.make_config(
        "share",
        courses=["CS301"],
        formats=["dir"],
        output=clean_out,
        include_ai_tips=False,
        time_links="strip",
        material_links="strip",
        images="omit",
    )
    E.export_courses(kb, cfg_clean)
    note1_clean = next(clean_out.glob("01-*.md")).read_text("utf-8")
    assert "AI 补充" not in note1_clean
    assert "不要漏乘系数" not in note1_clean
    assert "注意" in note1_clean  # warning callout kept!
    assert "[10:10]" not in note1_clean
    assert "《第8章讲义》" not in note1_clean
    assert "p.13" not in note1_clean
    assert not (clean_out / "assets").exists()


def test_image_conversion_and_downscaling(kb, tmp_path):
    _seed_rich_course(kb, tmp_path)

    for fmt, pil_fmt in [("png", "PNG"), ("jpg", "JPEG")]:
        out = tmp_path / f"img_{fmt}"
        cfg = E.make_config(
            "share",
            courses=["CS301"],
            formats=["dir"],
            output=out,
            image_format=fmt,
            image_max_width=400,
            image_quality=80,
        )
        E.export_courses(kb, cfg)
        imgs = list((out / "assets").rglob(f"*.{fmt}"))
        assert len(imgs) == 2
        with Image.open(imgs[0]) as im:
            assert im.format == pil_fmt
            assert im.size == (400, 200)  # 1200x600 scaled preserving 2:1 aspect ratio


def test_math_protection_and_callout_rendering():
    md = """
## 1. 数学期望与 $F$ 统计量

- **广度优先搜索（BFS）**借助队列扩展；配合**并查集（DisjointSet）**合并分支。

测试行内公式 $X_{ij} + \\bar{X}_{\\cdot\\cdot}$ 与代码 `$NOT_MATH$`。

$$\\begin{aligned}
A_1 &= B_1 \\\\
A_2 &= \\begin{cases} x_1 & a_1 \\\\ x_2 & a_2 \\end{cases}
\\end{aligned}$$

矩阵 $\\begin{bmatrix} 1 & 2 \\\\ 3 & 4 \\end{bmatrix}$ 与 $R \\bowtie S$ 与 $\\boxed{E(X)}$。

> [!question]- 自测题
> 计算 $P(A \\mid B)$。
"""
    frag_collapsed, has_math, headings = ER.render_markdown_fragment(md, expand_callouts=False)
    assert has_math is True
    assert "<em>" not in frag_collapsed  # underscores in X_{ij} must NEVER become <em>!
    assert "<strong>广度优先搜索（BFS）</strong>借助" in frag_collapsed
    assert "<strong>并查集（DisjointSet）</strong>合并" in frag_collapsed
    assert "<code>$NOT_MATH$</code>" in frag_collapsed
    assert r"\begin{aligned}" in frag_collapsed
    assert r"\begin{cases}" in frag_collapsed
    assert r"\begin{bmatrix}" in frag_collapsed
    assert r"\bowtie" in frag_collapsed
    assert r"\boxed{E(X)}" in frag_collapsed
    assert '<details class="callout callout-question">' in frag_collapsed
    assert headings and headings[0][0] == 2
    assert 'data-tex="F"' in headings[0][2]

    frag_expanded, _, _ = ER.render_markdown_fragment(md, expand_callouts=True)
    assert '<div class="callout callout-question">' in frag_expanded

    # Short vs long code block break-protection classes & table header CSS
    short_code_html, _, _ = ER.render_markdown_fragment("```cpp\nint x = 1;\nint y = 2;\n```")
    assert 'class="code-block code-block-short"' in short_code_html
    long_code = "\n".join(f"int v{i} = {i};" for i in range(16))
    long_code_html, _, _ = ER.render_markdown_fragment(f"```cpp\n{long_code}\n```")
    assert 'class="code-block"' in long_code_html and "code-block-short" not in long_code_html
    assert "break-after: avoid" in ER._BASE_CSS
    assert "word-break: keep-all" in ER._BASE_CSS


def test_cli_dry_run_and_json_purity(kb, tmp_path, capsys):
    _seed_rich_course(kb, tmp_path)
    p = argparse.ArgumentParser(prog="lw")
    sub = p.add_subparsers(dest="_group")
    ECLI.spec_export(sub)

    out = tmp_path / "should_not_exist"
    args = p.parse_args(["export", "-c", "概率与算法", "-f", "zip,pdf", "-o", str(out), "--dry-run", "--json"])
    assert args._fn(args) == 0
    captured = capsys.readouterr()
    assert captured.err == ""  # --dry-run --json must emit 0B stderr
    payload = json.loads(captured.out)
    assert payload["dry_run"] is True
    assert payload["courses"][0]["notes"] == 2
    assert payload["courses"][0]["images"] == 2
    assert not out.exists()


# ------------------------------------------------------------------ Real Playwright PDF test
def _browser_available() -> bool:
    try:
        ch, exe = ER.detect_pdf_browser()
        if exe and Path(exe).is_file():
            return True
        if ch in ("chrome", "msedge"):
            return True
        return ER._system_chrome_binary() is not None
    except Exception:
        return False


@pytest.mark.skipif(not _browser_available(), reason="No Chrome/Edge/Chromium available for PDF test")
def test_real_pdf_merged_and_per_lecture_with_pypdf(kb, tmp_path):
    from pypdf import PdfReader

    _seed_rich_course(kb, tmp_path)
    out = tmp_path / "pdf_out"
    cfg = E.make_config(
        "print",
        courses=["概率与算法"],
        formats=["pdf"],
        pdf_mode="both",
        output=out,
        author="测试作者",
    )
    res = E.export_courses(kb, cfg)
    c_rep = res["courses"][0]
    # Zero KaTeX math parse warnings!
    assert not [w for w in c_rep["warnings"] if "KaTeX" in w]

    pdf_arts = [a for a in c_rep["artifacts"] if a["format"] == "pdf"]
    # 1 merged + 2 per-lecture = 3 PDFs
    assert len(pdf_arts) == 3

    merged = pdf_arts[0]
    assert merged["pages"] >= 3  # cover + TOC + notes
    reader = PdfReader(merged["path"])
    assert len(reader.pages) == merged["pages"]
    meta = dict(reader.metadata or {})
    assert meta.get("/Creator") == "LectureWeaver"
    assert "概率与算法" in (meta.get("/Title") or "")
    assert meta.get("/Author") == "测试作者"
    # Native outline bookmarks generated by Chromium outline=True & math titles restored by pypdf
    assert reader.outline and len(reader.outline) >= 2

    def _flatten_outline(items):
        out_t = []
        for it in items:
            if isinstance(it, list):
                out_t.extend(_flatten_outline(it))
            else:
                out_t.append(str(getattr(it, "title", "")))
        return out_t

    outline_titles = _flatten_outline(reader.outline)
    assert any("E(SSE)" in t and "F" in t for t in outline_titles), f"Math missing in PDF outline: {outline_titles}"
    import unicodedata

    full_text = unicodedata.normalize("NFKC", "\n".join(page.extract_text() or "" for page in reader.pages))
    assert "\x00" not in full_text
    assert "单因素方差分析" in full_text
    assert "广度优先遍历" in full_text
    assert "file://" not in full_text.replace("file:///Users/secret/path", "")


def test_linux_cjk_font_detection_and_warning(monkeypatch):
    import shutil
    import subprocess
    import sys

    monkeypatch.setattr(sys, "platform", "darwin")
    assert ER.has_linux_cjk_font() is None
    assert ER.check_pdf_cjk_font_warning("<h1>单因素方差分析</h1>") is None

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(shutil, "which", lambda cmd: "/usr/bin/fc-list" if cmd == "fc-list" else None)

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, stdout="", stderr=""),
    )
    assert ER.has_linux_cjk_font() is False
    warn = ER.check_pdf_cjk_font_warning("<h1>单因素方差分析</h1>")
    assert warn is not None and "fonts-noto-cjk" in warn
    assert ER.check_pdf_cjk_font_warning("<h1>Pure ASCII</h1>") is None

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, stdout="Noto Sans CJK SC\n", stderr=""),
    )
    assert ER.has_linux_cjk_font() is True
    assert ER.check_pdf_cjk_font_warning("<h1>单因素方差分析</h1>") is None

    monkeypatch.setattr(shutil, "which", lambda cmd: None)
    assert ER.has_linux_cjk_font() is None
    assert ER.check_pdf_cjk_font_warning("<h1>单因素方差分析</h1>") is None


def test_pdf_font_stacks_include_linux_cjk_fallbacks():
    opts = ER.RenderOptions(title="概率与算法", course_name="概率与算法", term="2026-2027-1", theme="academic")
    built = ER.build_html_document(
        [ER.NoteSection(anchor="s1", title="测试", eyebrow="2026-12-07", markdown="正文 `代码`")],
        opts,
    )
    assert "Noto Sans CJK SC" in built.html
    assert "Noto Serif CJK SC" in built.html
    assert "WenQuanYi Zen Hei" in built.html
    assert "Noto Sans Mono CJK SC" in built.html

    header, footer = ER._header_footer_templates(opts)
    assert "Noto Sans CJK SC" in header
    assert "Noto Sans CJK SC" in footer
