"""Subcommand definitions. Each ``spec_*`` adds one command group."""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

from . import ui
from .cli import UserError, emit

SPECS = []


def _is_json(args) -> bool:
    return bool(getattr(args, "json", False))


def _match_badge(status: str | None):
    s = status or "-"
    styles = {
        "matched": ("✓ 已匹配", "green"),
        "manual": ("✓ 已确认", "cyan"),
        "ambiguous": ("! 匹配歧义", "yellow"),
        "unscheduled": ("! 课表外", "yellow"),
        "incomplete": ("! 不完整", "yellow"),
    }
    label, style = styles.get(s, (s, "dim"))
    return ui.badge(label, style)


def _stage_summary(st: dict[str, str]):
    if not st:
        return ui.badge("未处理", "dim")
    vals = set(st.values())
    if "failed" in vals:
        bad = [k for k, v in st.items() if v == "failed"]
        return ui.badge(f"✗ 失败({','.join(bad)})", "red")
    if "partial" in vals:
        part = [k for k, v in st.items() if v == "partial"]
        return ui.badge(f"! 不完整({','.join(part)})", "yellow")
    if all(st.get(s) in ("done", "skipped") for s in ("transcript", "visual", "packet")):
        return ui.badge("✓ 素材就绪", "green")
    return ui.badge(" ".join(f"{k}:{v}" for k, v in st.items()), "cyan")


def spec(fn):
    SPECS.append(fn)
    return fn


def _add(sub, name: str, fn, help: str, json_flag: bool = True) -> argparse.ArgumentParser:
    p = sub.add_parser(name, help=help, description=help)
    p.set_defaults(_fn=fn)
    if json_flag:
        p.add_argument("--json", action="store_true", help="输出 JSON")
    return p


# =====================================================================  auth
@spec
def spec_auth(sub):
    g = sub.add_parser("auth", help="统一身份认证登录与会话").add_subparsers(metavar="<子命令>")
    p = _add(g, "login", cmd_auth_login, "登录统一身份认证并建立云课堂会话（密码只存入系统凭据库）")
    p.add_argument("--username", "-u", help="学号")
    p.add_argument("--gui", action="store_true", help="用系统对话框输入密码/验证码（AI 代为启动时使用；macOS/Windows/Linux 桌面均可）")
    p.add_argument("--no-save-password", action="store_true", help="不保存密码（之后会话过期需重新登录）")
    p.add_argument("--qr", action="store_true", help="用微信或企业微信扫码登录，不输入密码（手机上需已登录统一身份认证；不保存密码，会话过期后需再次扫码）")
    _add(g, "status", cmd_auth_status, "查看会话状态（不显示任何凭据）")
    p = _add(g, "logout", cmd_auth_logout, "退出登录并清除会话 Cookie")
    p.add_argument("--forget-password", action="store_true", help="同时删除保存的密码")


def cmd_auth_login(args):
    from .config import MachineConfig
    from .prompt import default_prompter
    from .session import Session

    cfg = MachineConfig.load()
    prompter = default_prompter(gui=True if args.gui else None)
    username = None if args.qr else (args.username or cfg.username or prompter.ask("学号"))
    if not args.qr and not username:
        raise UserError("需要学号")
    s = Session(cfg)
    try:
        token = s.interactive_login(username, None, prompter, save_password=not args.no_save_password, qr=args.qr)
        user = s.ylb().user_resource()
        name = (user or {}).get("userName", "")
        s.ylb_token.user = {"userName": name, "userNo": (user or {}).get("userNo", "")}
        s.save()
    finally:
        s.close()
    data = {"ok": True, "user": name, "userId": token.user_id}
    if _is_json(args):
        ui.emit_json(data)
        return
    ui.ok(f"登录成功：{name}（云课堂 userId {token.user_id}）")


def cmd_auth_status(args):
    from .secrets import backend_name
    from .session import Session

    s = Session()
    st = s.status()
    ok = False
    detail = ""
    try:
        if s.ylb_token:
            with ui.status("正在校验云课堂会话…", json_mode=_is_json(args)):
                u = s.ylb().user_resource()
            ok = bool(u)
            detail = (u or {}).get("userName", "")
    except Exception as e:  # noqa: BLE001 - status must never crash
        detail = str(e)
    finally:
        s.close()
    st["ylb_session_ok"] = ok
    st["detail"] = detail
    if _is_json(args):
        ui.emit_json(st)
        return
    ui.print_kv(
        "认证与会话状态",
        [
            ("学号", st["username"] or ui.badge("未配置", "yellow")),
            (
                "已保存密码",
                ui.badge(f"✓ 有（{backend_name()}）", "green")
                if st["password_in_keychain"]
                else ui.badge(f"无（{backend_name()}）", "dim"),
            ),
            (
                "统一认证 CASTGC",
                ui.badge("✓ 有", "green") if st["castgc_cookie"] else ui.badge("无", "dim"),
            ),
            (
                "可信设备标记",
                ui.badge("✓ 有", "green") if st["trusted_device_cookie"] else ui.badge("无", "dim"),
            ),
            (
                "云课堂会话",
                ui.badge(f"✓ 可用 {detail}".strip(), "green")
                if ok
                else ui.badge(f"✗ 不可用 {detail}".strip(), "yellow"),
            ),
        ],
    )


def cmd_auth_logout(args):
    from .session import Session

    s = Session()
    s.logout(forget_password=args.forget_password)
    s.close()
    if _is_json(args):
        ui.emit_json({"ok": True})
        return
    ui.ok("已退出登录")


# =====================================================================  dev
@spec
def spec_dev(sub):
    g = sub.add_parser("dev", help="开发/诊断工具").add_subparsers(metavar="<子命令>")
    p = _add(g, "probe", cmd_dev_probe, "抓取云课堂接口样本到本地目录（去除令牌）")
    p.add_argument("--out", default=".lw-scratch/probe")
    p.add_argument("--courses", type=int, default=2, help="最多探测几门课")


def _dump(out: Path, name: str, data) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / f"{name}.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")


def cmd_dev_probe(args):
    from .session import Session

    out = Path(args.out)
    s = Session()
    y = s.ylb()
    summary = {}
    try:
        now = y.now_term()
        _dump(out, "now_term", now)
        rc = y.recording_courses(now["schoolYear"], now["term"])
        _dump(out, "recording_courses", rc)
        n = 0
        for c in rc or []:
            recs = y.all_recordings(c.get("classIds"), now["schoolYear"], now["term"])
            _dump(out, f"recs_{c.get('courseId')}", recs)
            summary[c.get("courseName") or c.get("courseId")] = len(recs)
            if recs and n < args.courses:
                n += 1
                r0 = recs[0]
                vid = r0.get("id") or r0.get("videoId") or r0.get("recordVideoInfoId")
                v = y.record_video(vid)
                _dump(out, f"video_{vid}", v)
                if v.get("taskId"):
                    _dump(out, f"speech_{vid}", y.speech(v["taskId"]))
                from .pipeline import screen_rank

                files = sorted(v.get("vgaViewFiles") or [], key=screen_rank) + (v.get("teacherViewFiles") or [])
                if files:
                    _dump(out, f"ppt_{vid}", y.ppt_pages(files[0]["id"]))
                if r0.get("courseTableId"):
                    try:
                        _dump(out, f"months_{r0['courseTableId']}", y.course_recordings(r0["courseTableId"]))
                    except Exception as e:  # noqa: BLE001
                        _dump(out, f"months_{r0['courseTableId']}", {"error": str(e)})
                for kind in ("summarize", "abstracts", "mindmap"):
                    try:
                        _dump(out, f"ai_{kind}_{vid}", y.platform_ai(vid, kind))
                    except Exception as e:  # noqa: BLE001
                        _dump(out, f"ai_{kind}_{vid}", {"error": str(e)})
            time.sleep(0.3)
    finally:
        s.close()
    emit(args, summary)


# =====================================================================  setup / sync / browse
def _kb():
    from .kb import KB

    return KB.open()


def _add_filters(p):
    p.add_argument("--course", "-c", help="课程名/别名/课程号（模糊匹配）")
    p.add_argument("--week", "-w", help="教学周，如 7 或 5-7")
    p.add_argument("--date", "-d", help="日期，如 2026-10-19 或 10-19")
    p.add_argument("--since", help="起始日期（含）")
    p.add_argument("--until", help="结束日期（含）")
    p.add_argument("--lecture", "-l", action="append", help="课时 ID（可多次）")
    p.add_argument("--unprocessed", action="store_true", help="只选尚未整理完成的课时")
    p.add_argument("--ready", action="store_true", help="只选素材已整理好、还没有笔记的课时（可以开始写笔记）")
    p.add_argument("--status", help="按匹配状态筛选：matched/unscheduled/ambiguous/incomplete/manual")
    p.add_argument("--term", help="学期，如 2026-2027-1（默认最新）")
    p.add_argument("--limit", type=int)


def _filters(args):
    from .select import Filters

    return Filters(
        course=args.course, week=args.week, date=args.date, since=args.since, until=args.until,
        lecture=args.lecture, unprocessed=args.unprocessed, ready=args.ready, status=args.status, term=args.term, limit=args.limit,
    )


@spec
def spec_setup(sub):
    p = _add(sub, "init", cmd_init, "初始化/修改知识库位置与笔记输出目录")
    p.add_argument("--kb", help="知识库目录（默认 ~/LectureWeaver）")
    p.add_argument("--notes", help="笔记输出目录（Obsidian Vault 内的文件夹或任意 Markdown 目录）")
    p.add_argument("--ffmpeg", help="ffmpeg 可执行文件路径（不在 PATH 里时）")
    p.add_argument("--whisper-bin", help="whisper.cpp 的 whisper-cli 路径（不在 PATH 里时）")
    p.add_argument("--whisper-model", help="whisper 模型文件（默认在 ~/.cache/whisper/ 下查找）")
    p.add_argument("--soffice", help="LibreOffice soffice 可执行文件路径（PPTX 转 PDF 使用；默认自动探测）")
    p.add_argument("--proxy", help="访问 Google/GitHub 的代理地址（如 http://127.0.0.1:7890；传 none 清除；不影响校内请求）")
    p = _add(sub, "sync", cmd_sync, "同步课表与课堂实录元数据（不下载视频）")
    p.add_argument("--term", help="学期，如 2025-2026-2（默认当前学期；写错时会列出云课堂里可选的学期）")
    p.add_argument("--no-timetable", action="store_true", help="不访问教务课表")
    p = _add(sub, "courses", cmd_courses, "列出课程")
    p.add_argument("--term")
    p = _add(sub, "lectures", cmd_lectures, "列出课时（可筛选）及其处理状态")
    _add_filters(p)


def cmd_init(args):
    from .config import MachineConfig
    from .kb import KB

    cfg = MachineConfig.load()
    if args.kb:
        cfg.kb_dir = str(Path(args.kb).expanduser().resolve())
    if args.notes:
        cfg.notes_dir = str(Path(args.notes).expanduser().resolve())
        Path(cfg.notes_dir).mkdir(parents=True, exist_ok=True)
    if args.ffmpeg:
        ff = Path(args.ffmpeg).expanduser().resolve()
        cfg.ffmpeg_bin = str(ff)
        probe = ff.with_name(ff.name.replace("ffmpeg", "ffprobe"))
        if probe.exists():
            cfg.ffprobe_bin = str(probe)
    if args.whisper_bin:
        cfg.whisper_bin = str(Path(args.whisper_bin).expanduser().resolve())
    if args.whisper_model:
        cfg.whisper_model = str(Path(args.whisper_model).expanduser().resolve())
    if args.soffice:
        cfg.soffice_bin = str(Path(args.soffice).expanduser().resolve())
    if args.proxy is not None:
        cfg.proxy = "" if args.proxy.strip().lower() in ("", "none", "off", "direct") else args.proxy.strip()
    cfg.save()
    kb = KB(cfg.kb_path)
    kb.close()
    data = {"kb_dir": cfg.kb_dir, "notes_dir": cfg.notes_dir or None, "state_dir": str(cfg.path().parent)}
    if _is_json(args):
        ui.emit_json(data)
        return
    ui.print_kv(
        "LectureWeaver 本机配置",
        [
            ("知识库", cfg.kb_dir),
            (
                "笔记目录",
                cfg.notes_dir
                if cfg.notes_dir
                else ui.badge("未设置（运行 lw init --notes <目录> 设置）", "yellow"),
            ),
            ("本机状态与会话", str(cfg.path().parent)),
        ],
    )


def cmd_sync(args):
    from .session import Session
    from .sync import sync

    kb = _kb()
    s = Session()
    jmode = _is_json(args)
    try:
        with ui.make_progress("同步课表与课堂实录", total=None, json_mode=jmode) as prog:
            def _on_prog(stage: str, cur: int | None, tot: int | None) -> None:
                if cur is not None and tot is not None:
                    prog.update(description="同步云课堂录像", completed=cur, total=tot, detail=stage)
                else:
                    prog.update(description=stage, total=None, detail="")

            rep = sync(kb, s, term=args.term, with_timetable=not args.no_timetable, on_progress=_on_prog)
    except ValueError as e:  # unknown term: the message lists the available ones
        raise UserError(str(e))
    finally:
        s.close()
        kb.close()
    if jmode:
        ui.emit_json(rep.__dict__)
        return
    ui.print_kv(
        f"学期 {rep.term} 同步完成",
        [
            ("课程 / 课表时段", f"{rep.courses} 门课程 · {rep.timetable_rows} 条课表时段"),
            ("课堂录像", f"{rep.recordings} 条" + (f"（新增 {rep.new_recordings}）" if rep.new_recordings else "")),
            ("课时", f"{rep.lectures} 个" + (f"（新增 {rep.new_lectures}）" if rep.new_lectures else "")),
        ],
        style="green",
    )
    if rep.flagged:
        ui.warn(f"需要留意的课时 {len(rep.flagged)} 个（用 `lw lectures --status ambiguous` 等查看原因）")
    for w in rep.warnings:
        ui.warn(w)


def cmd_courses(args):
    from .kb import loads
    from .select import current_term

    kb = _kb()
    term = args.term or current_term(kb)
    rows = kb.q(
        """SELECT c.*, (SELECT COUNT(*) FROM lectures l WHERE l.course_id=c.id AND EXISTS (SELECT 1 FROM recordings r WHERE r.lecture_id=l.id)) AS n_lect,
           (SELECT COUNT(*) FROM materials m JOIN material_links ml ON ml.material_id=m.id WHERE ml.target_type='course' AND ml.target_id=c.id) AS n_mat
           FROM courses c WHERE term=? ORDER BY n_lect DESC, name""",
        term,
    )
    data = [
        {"id": r["id"], "name": r["name"], "code": r["code"], "teacher": r["teacher"], "lectures": r["n_lect"],
         "materials": r["n_mat"], "subject": loads(r["profile"], {}).get("subject"),
         "no_nb": bool(loads(r["profile"], {}).get("no_nb")), "aliases": loads(r["aliases"], [])}
        for r in rows
    ]
    kb.close()
    if _is_json(args):
        ui.emit_json(data)
        return
    table_rows = []
    for d in data:
        nb_cell = ui.badge("排除", "dim") if d["no_nb"] else ui.badge("启用", "green")
        table_rows.append([
            d["name"],
            d["code"] or "-",
            d["teacher"] or "-",
            d["lectures"],
            d["materials"],
            ui.badge(d["subject"] or "-", "cyan"),
            nb_cell,
            "、".join(d["aliases"]) if d["aliases"] else "-",
        ])
    ui.print_table(
        f"课程列表（{term or '当前学期'}）",
        [
            {"header": "课程", "style": "bold"},
            "课号",
            "教师",
            {"header": "课时", "justify": "right"},
            {"header": "资料", "justify": "right"},
            "类型",
            "NB",
            "别名",
        ],
        table_rows,
        caption=f"共 {len(data)} 门课程" if data else None,
        empty_msg="还没有课程，先运行 lw sync",
    )


def lecture_state(kb, lid: str) -> dict:
    return {r["stage"]: r["status"] for r in kb.q("SELECT stage,status FROM stages WHERE lecture_id=?", lid)}


def cmd_lectures(args):
    from .select import SelectError, select_lectures
    from .sync import lecture_label

    kb = _kb()
    try:
        rows = select_lectures(kb, _filters(args))
    except SelectError as e:
        raise UserError(str(e))
    data = []
    table_rows = []
    notes_extra = []
    for r in rows:
        st = lecture_state(kb, r["id"])
        note = kb.q1("SELECT id,current_version FROM notes WHERE lecture_id=? AND kind='lecture'", r["id"])
        lbl = lecture_label(r)
        d = {
            "id": r["id"], "course": r["course_name"], "label": lbl, "match": r["match_status"],
            "match_note": r["match_note"], "stages": st, "note_version": note["current_version"] if note else None,
        }
        data.append(d)
        note_cell = ui.badge(f"v{note['current_version']}", "green") if note else ui.badge("-", "dim")
        table_rows.append([
            r["id"],
            r["course_name"],
            lbl,
            _match_badge(r["match_status"]),
            _stage_summary(st),
            note_cell,
        ])
        if r["match_status"] != "matched" and r["match_note"]:
            notes_extra.append(f"{r['id']}：{r['match_note']}")
    kb.close()
    if _is_json(args):
        ui.emit_json(data)
        return
    ui.print_table(
        f"课时列表（共 {len(data)} 个）",
        [
            {"header": "课时 ID", "no_wrap": True},
            {"header": "课程", "style": "bold"},
            "时间",
            "匹配",
            "处理进度",
            {"header": "笔记", "justify": "right"},
        ],
        table_rows,
        empty_msg="没有符合条件的课时",
    )
    for extra in notes_extra[:12]:
        ui.warn(extra)
    if len(notes_extra) > 12:
        ui.info(f"…另有 {len(notes_extra) - 12} 条匹配说明（可用 lw lecture show <ID> 查看）")


# =====================================================================  processing
@spec
def spec_process(sub):
    p = _add(sub, "process", cmd_process, "整理选定课时：转写、截图、OCR、学习包（可中断续跑，已完成的不重复）")
    _add_filters(p)
    p.add_argument("--force", action="append", default=[], help="强制重做某阶段（details/transcript/visual/packet/all）")
    p.add_argument("--stages", help="只跑这些阶段，逗号分隔")
    p.add_argument("--asr", default="auto", help="无平台转写时：auto/local（本地 whisper）、none（不识别）、或已授权的云服务名")
    p.add_argument("--dry-run", action="store_true", help="只列出将处理的课时")
    p.add_argument("--jobs", "-j", type=int, default=3, help="同时处理几个课时（默认 3；1 = 逐个处理）")
    g = sub.add_parser("lecture", help="单个课时：详情、学习包、手动关联").add_subparsers(metavar="<子命令>")
    p = _add(g, "show", cmd_lecture_show, "查看课时详情、处理进度和素材")
    p.add_argument("lecture")
    p = _add(g, "packet", cmd_lecture_packet, "输出学习包路径（供 AI 整理笔记/讲解；首次使用需授权）")
    p.add_argument("lecture")
    p.add_argument("--print", action="store_true", help="直接打印学习包内容")
    p = _add(g, "assign", cmd_lecture_assign, "把一条录像手动归入某课时（处理匹配歧义）")
    p.add_argument("recording", help="录像 ID（lw lecture show 可见）")
    p.add_argument("lecture")
    p = _add(g, "frame", lambda a: cmd_frame(a), "查看某张截图的完整 OCR 与图片路径")
    p.add_argument("lecture")
    p.add_argument("frame_id")
    p = _add(g, "confirm", cmd_lecture_confirm, "确认课时与课表的对应关系（标记为 manual，之后同步不再改动）")
    p.add_argument("lecture")
    p.add_argument("--note", default="用户已确认")
    p.add_argument("--title", help="为课时设置主题标题")
    p = _add(sub, "status", cmd_status, "总体进度：已完成/不完整/需要补充的课时")
    p.add_argument("--course", "-c")
    p.add_argument("--term")
    _add(sub, "clean", cmd_clean, "清理残留的临时媒体文件")


def cmd_process(args):
    from .pipeline import STAGES, Pipeline
    from .select import SelectError, select_lectures
    from .sync import lecture_label

    kb = _kb()
    jmode = _is_json(args)
    try:
        rows = select_lectures(kb, _filters(args))
    except SelectError as e:
        raise UserError(str(e))
    if not rows:
        kb.close()
        if jmode:
            ui.emit_json({"processed": []})
        else:
            ui.info("没有符合条件的课时（先运行 lw sync，或放宽筛选条件）")
        return 0
    if args.dry_run:
        kb.close()
        if jmode:
            ui.emit_json([r["id"] for r in rows])
        else:
            ui.print_table(
                f"待处理课时预览（共 {len(rows)} 个）",
                [{"header": "#", "justify": "right"}, {"header": "课时 ID", "no_wrap": True}, "课程", "时间"],
                [[i, r["id"], r["course_name"], lecture_label(r)] for i, r in enumerate(rows, 1)],
            )
        return 0
    stages = args.stages.split(",") if args.stages else STAGES
    if args.jobs > 1 and len(rows) > 1:
        return _process_parallel(args, kb, rows)
    from .kb import try_lock
    from .media import human_bytes

    results = {}
    summary_rows = []
    total_in = 0
    busy = []
    pipe = None
    try:
        with ui.make_progress("整理课时素材", total=len(rows), json_mode=jmode) as prog:
            pipe = Pipeline(kb, log=lambda m: prog.log(f"  {m}"), force=set(args.force), asr=args.asr)
            for i, r in enumerate(rows, 1):
                lbl = lecture_label(r)
                prog.update(description=f"整理课时 ({i}/{len(rows)})", detail=f"{r['course_name']} {lbl}")
                prog.log(f"[{i}/{len(rows)}] {r['course_name']} {lbl}（{r['id']}）")
                lock = try_lock(lecture_lock(kb, r["id"]))
                if lock is None:
                    prog.log("  另一个 lw process 正在处理这个课时，跳过", style="yellow")
                    busy.append(r["id"])
                    prog.advance(1)
                    continue
                try:
                    res = pipe.run(r, stages)
                finally:
                    lock.close()
                results[r["id"]] = res
                for st, msg in res.items():
                    prog.log(f"  {st}: {msg}")
                b_in = sum(x["bytes_in"] or 0 for x in kb.q("SELECT bytes_in FROM stages WHERE lecture_id=?", r["id"]))
                total_in += b_in
                summary_rows.append([
                    r["id"],
                    r["course_name"],
                    _stage_summary(lecture_state(kb, r["id"])),
                    human_bytes(b_in),
                ])
                prog.advance(1)
    finally:
        if pipe and pipe.session:
            pipe.session.close()
        kb.close()

    if jmode:
        ui.emit_json(results)
        return 0
    if summary_rows:
        ui.print_table(
            "课时处理汇总",
            [{"header": "课时 ID", "no_wrap": True}, "课程", "状态", {"header": "本次传输", "justify": "right"}],
            summary_rows,
        )
    ui.ok(f"完成 {len(results)} 个课时；共从学校服务器传输 {human_bytes(total_in)}（按各阶段最近一次运行计），未保存任何视频。")
    if busy:
        ui.warn(f"{len(busy)} 个课时正被另一个 lw process 处理，已跳过：{', '.join(busy)}")
    return 0


def lecture_lock(kb, lecture_id: str) -> Path:
    return kb.root / ".locks" / f"{lecture_id}.lock"


def _process_parallel(args, kb, rows) -> int:
    """Run up to ``--jobs`` lectures at once, each in its own ``lw process`` worker.

    Downloads and OCR of different lectures overlap; local speech recognition
    (CPU-bound) is still done one lecture at a time (see Pipeline._asr). The
    session is checked once here so workers don't all log in at the same time.
    """
    import subprocess
    import sys
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from .media import human_bytes
    from .session import Session

    jmode = _is_json(args)
    with ui.status("正在校验云课堂会话…", json_mode=jmode):
        s = Session()
        try:
            s.ylb().user_resource()
        finally:
            s.close()
    extra = []
    for f in args.force:
        extra += ["--force", f]
    if args.stages:
        extra += ["--stages", args.stages]
    extra += ["--asr", args.asr, "--jobs", "1"]
    out_lock = threading.Lock()
    codes: dict[str, int] = {}
    n = len(rows)
    workers = min(args.jobs, n)

    with ui.make_progress(f"并行处理课时（并发 {workers}）", total=n, json_mode=jmode) as prog:
        prog.log(f"共 {n} 个课时，同时处理 {workers} 个（本地语音识别仍逐个进行）")

        def work(item):
            i, r = item
            tag = f"[{r['course_name'][:6]} {r['date'][5:] if r['date'] else r['id']}]"
            with out_lock:
                prog.set_detail(f"{tag} 进行中")
                prog.log(f"{tag} 开始（{i}/{n}，{r['id']}）")
            cmd = [sys.executable, "-m", "lectureweaver.cli", "--no-color", "process", "-l", r["id"], *extra]
            env = {**os.environ, "PYTHONIOENCODING": "utf-8", "LW_PLAIN": "1"}
            pr = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace", env=env)
            for line in pr.stdout:
                line = line.rstrip()
                if line and not line.startswith(("[1/1]", "✓ 完成 1 个课时", "完成 1 个课时")):
                    with out_lock:
                        prog.log(f"{tag} {line.strip()}")
            rc = pr.wait()
            with out_lock:
                codes[r["id"]] = rc
                prog.advance(1, detail=f"{tag} {'完成' if rc == 0 else f'退出 {rc}'}")

        pool = ThreadPoolExecutor(workers)
        try:
            list(pool.map(work, enumerate(rows, 1)))
        except KeyboardInterrupt:
            pool.shutdown(wait=False, cancel_futures=True)
            raise
        pool.shutdown()

    from .select import is_processed

    ok = [r["id"] for r in rows if is_processed(kb, r["id"])]
    bad = [r["id"] for r in rows if r["id"] not in ok]
    total_in = sum(x["b"] or 0 for x in kb.q(
        f"SELECT SUM(bytes_in) AS b FROM stages WHERE lecture_id IN ({','.join('?' * n)})", *[r["id"] for r in rows]))
    summary_rows = []
    for r in rows:
        b_in = sum(x["bytes_in"] or 0 for x in kb.q("SELECT bytes_in FROM stages WHERE lecture_id=?", r["id"]))
        summary_rows.append([r["id"], r["course_name"], _stage_summary(lecture_state(kb, r["id"])), human_bytes(b_in)])
    kb.close()
    if jmode:
        ui.emit_json({"done": ok, "unfinished": bad, "exit_codes": codes})
        return 0 if not bad else 1
    ui.print_table(
        "并行处理汇总",
        [{"header": "课时 ID", "no_wrap": True}, "课程", "状态", {"header": "累计传输", "justify": "right"}],
        summary_rows,
    )
    ui.ok(f"完成 {len(ok)}/{n} 个课时；共从学校服务器传输 {human_bytes(total_in)}（按各阶段最近一次运行计），未保存任何视频。")
    if bad:
        ui.warn(f"未完成（失败、素材不完整或正被其他进程处理）：{', '.join(bad)}；用 lw lecture show <ID> 查看原因，重跑会从中断处继续")
    return 0 if not bad else 1


def cmd_lecture_show(args):
    from .kb import loads
    from .media import human_bytes
    from .sync import lecture_label

    kb = _kb()
    lec = kb.q1("SELECT l.*, c.name AS course_name FROM lectures l JOIN courses c ON c.id=l.course_id WHERE l.id=?", args.lecture)
    if not lec:
        raise UserError(f"找不到课时 {args.lecture}")
    recs = kb.q("SELECT id,name,start_time,end_time,segment,role,task_id FROM recordings WHERE lecture_id=? ORDER BY start_time", lec["id"])
    stages = {r["stage"]: {"status": r["status"], "detail": loads(r["detail"], {}), "bytes_in": r["bytes_in"], "error": r["error"]} for r in kb.q("SELECT * FROM stages WHERE lecture_id=?", lec["id"])}
    notes = [dict(r) for r in kb.q("SELECT id,kind,title,current_version,vault_path FROM notes WHERE lecture_id=?", lec["id"])]
    mats = [dict(r) for r in kb.q("SELECT m.id,m.title,ml.role FROM materials m JOIN material_links ml ON ml.material_id=m.id WHERE ml.target_type='lecture' AND ml.target_id=?", lec["id"])]
    lbl = lecture_label(lec)
    data = {"id": lec["id"], "course": lec["course_name"], "label": lbl, "teacher": lec["teacher"], "room": lec["room"],
            "match": lec["match_status"], "match_note": lec["match_note"], "dir": str(kb.abs(lec["dir"])), "recordings": [dict(r) for r in recs],
            "stages": stages, "notes": notes, "materials": mats}
    kb.close()
    if _is_json(args):
        ui.emit_json(data)
        return
    match_txt = f"{lec['match_status']} {lec['match_note'] or ''}".strip()
    ui.print_kv(
        f"{lec['course_name']} {lbl}  [{lec['id']}]",
        [
            ("教师 / 教室", f"{lec['teacher'] or '-'} · {lec['room'] or '-'}"),
            ("课表匹配", _match_badge(lec["match_status"]) if not lec["match_note"] else match_txt),
            ("素材目录", data["dir"]),
        ],
    )
    if recs:
        ui.print_table(
            "课堂录像",
            ["录像 ID", "名称", "角色", "时段"],
            [[r["id"], r["name"] or "-", r["role"] or "-", f"{(r['start_time'] or '')[11:16]}–{(r['end_time'] or '')[11:16]}"] for r in recs],
        )
    if stages:
        st_rows = []
        for k, v in stages.items():
            d = v["detail"]
            extra = ""
            if k == "transcript":
                extra = "；".join(f"第{s.get('part')}段 {s.get('kind')} {s.get('model', '')}".strip() for s in d.get("sources", []))
            if k == "visual":
                extra = f"截图 {d.get('frames')} 张，占用 {human_bytes(d.get('stored_bytes') or 0)}"
            if v["error"]:
                extra = f"{extra} {v['error']}".strip()
            s_style = {"done": "green", "skipped": "dim", "partial": "yellow", "failed": "red"}.get(v["status"], "cyan")
            st_rows.append([k, ui.badge(v["status"], s_style), human_bytes(v["bytes_in"] or 0), extra or "-"])
        ui.print_table(
            "处理进度",
            ["阶段", "状态", {"header": "传输", "justify": "right"}, "详情"],
            st_rows,
        )
    if notes:
        ui.print_table(
            "关联笔记",
            ["笔记 ID", "标题", "版本", "路径"],
            [[n["id"], n["title"] or "-", f"v{n['current_version']}", n["vault_path"] or "(未导出)"] for n in notes],
        )
    if mats:
        ui.print_table(
            "关联资料",
            ["资料 ID", "标题", "角色"],
            [[m["id"], m["title"] or "-", m["role"] or "-"] for m in mats],
        )


def cmd_lecture_packet(args):
    from .consent import ConsentRequired, check

    kb = _kb()
    lec = kb.q1("SELECT * FROM lectures WHERE id=?", args.lecture)
    if not lec:
        raise UserError(f"找不到课时 {args.lecture}")
    st = kb.stage(lec["id"], "packet")
    if not st or st["status"] != "done":
        raise UserError(f"课时还没整理完，先运行 lw process -l {lec['id']}")
    try:
        check(kb, "harness", ["transcripts", "screenshots", "materials"])
    except ConsentRequired as e:
        raise UserError(str(e))
    path = kb.abs(lec["dir"]) / "packet.md"
    # refresh: neighbours/materials/notes may have changed since processing
    from .packet import build_packet

    build_packet(kb, lec)
    kb.close()
    if args.print:
        print(path.read_text("utf-8"))
        return 0
    emit(args, {"packet": str(path)}, str(path))


def cmd_lecture_assign(args):
    kb = _kb()
    rec = kb.q1("SELECT * FROM recordings WHERE id=?", args.recording)
    lec = kb.q1("SELECT * FROM lectures WHERE id=?", args.lecture)
    if not rec or not lec:
        raise UserError("录像或课时不存在")
    old = rec["lecture_id"]
    kb.x("UPDATE recordings SET lecture_id=?, role='primary' WHERE id=?", lec["id"], rec["id"])
    kb.x("UPDATE lectures SET match_status='manual', match_note=COALESCE(match_note,'')||?, updated_at=? WHERE id=?",
         f"；手动并入录像 {rec['id'][-6:]}", time.time(), lec["id"])
    kb.x("DELETE FROM stages WHERE lecture_id=? AND stage IN ('details','transcript','visual','packet')", lec["id"])
    if old and old != lec["id"] and not kb.q1("SELECT 1 FROM recordings WHERE lecture_id=?", old):
        # Nothing left in the old lecture: drop it, so it doesn't show up as a
        # lecture still waiting for processing or a note. Keep it only if a
        # note already refers to it.
        if kb.q1("SELECT 1 FROM notes WHERE lecture_id=?", old):
            kb.x("UPDATE lectures SET match_status='manual', match_note='录像已手动并入 ' || ? WHERE id=?", lec["id"], old)
        else:
            row = kb.q1("SELECT dir FROM lectures WHERE id=?", old)
            kb.x("DELETE FROM search WHERE lecture_id=?", old)
            kb.x("DELETE FROM lectures WHERE id=?", old)
            if row and row["dir"]:
                import shutil

                shutil.rmtree(kb.abs(row["dir"]), ignore_errors=True)
    kb.db.commit()
    kb.close()
    if _is_json(args):
        ui.emit_json({"ok": True})
        return
    ui.ok(f"已把录像并入 {lec['id']}；该课时需要重新处理（lw process -l {lec['id']}）")


def cmd_lecture_confirm(args):
    kb = _kb()
    if not kb.q1("SELECT 1 FROM lectures WHERE id=?", args.lecture):
        raise UserError(f"找不到课时 {args.lecture}")
    kb.x("UPDATE lectures SET match_status='manual', match_note=?, title=COALESCE(?,title), updated_at=? WHERE id=?", args.note, args.title, time.time(), args.lecture)
    kb.db.commit()
    kb.close()
    if _is_json(args):
        ui.emit_json({"ok": True})
        return
    ui.ok("已确认")


def cmd_status(args):
    from .select import current_term, find_courses

    kb = _kb()
    term = args.term or current_term(kb)
    courses = find_courses(kb, args.course, term) if args.course else kb.q("SELECT * FROM courses WHERE term=? ORDER BY name", term)
    out = []
    table_rows = []
    attentions = []
    tot_l = tot_done = tot_part = tot_fail = tot_none = tot_notes = 0
    for c in courses:
        lects = kb.q("SELECT id, match_status FROM lectures l WHERE course_id=? AND EXISTS (SELECT 1 FROM recordings r WHERE r.lecture_id=l.id) ORDER BY date", c["id"])
        if not lects:
            continue
        done = partial = failed = none = noted = 0
        attention = []
        for l in lects:
            st = {r["stage"]: r["status"] for r in kb.q("SELECT stage,status FROM stages WHERE lecture_id=?", l["id"])}
            has_note = kb.q1("SELECT 1 FROM notes WHERE lecture_id=? AND kind='lecture'", l["id"])
            noted += bool(has_note)
            if not st:
                none += 1
            elif "failed" in st.values():
                failed += 1
                attention.append(f"{l['id']} 处理失败")
            elif "partial" in st.values():
                partial += 1
                attention.append(f"{l['id']} 素材不完整")
            elif all(st.get(s) in ("done", "skipped") for s in ("transcript", "visual", "packet")):
                done += 1
                if not has_note:
                    attention.append(f"{l['id']} 已整理素材，尚未生成笔记")
            else:
                none += 1
            if l["match_status"] in ("ambiguous", "unscheduled", "incomplete"):
                attention.append(f"{l['id']} 课表匹配：{l['match_status']}")
        out.append({"course": c["name"], "lectures": len(lects), "processed": done, "partial": partial, "failed": failed, "pending": none, "notes": noted, "attention": attention})
        tot_l += len(lects)
        tot_done += done
        tot_part += partial
        tot_fail += failed
        tot_none += none
        tot_notes += noted
        table_rows.append([
            c["name"],
            len(lects),
            ui.badge(str(done), "green" if done == len(lects) else "cyan"),
            ui.badge(str(partial), "yellow" if partial else "dim"),
            ui.badge(str(failed), "red" if failed else "dim"),
            ui.badge(str(none), "yellow" if none else "dim"),
            ui.badge(str(noted), "green" if noted == len(lects) else ("cyan" if noted else "dim")),
        ])
        if attention:
            attentions.append((c["name"], attention))
    kb.close()
    if _is_json(args):
        ui.emit_json(out)
        return
    ui.print_table(
        f"课程处理进度总览（{term or '当前学期'}）",
        [
            {"header": "课程", "style": "bold"},
            {"header": "课时", "justify": "right"},
            {"header": "素材完成", "justify": "right"},
            {"header": "不完整", "justify": "right"},
            {"header": "失败", "justify": "right"},
            {"header": "未处理", "justify": "right"},
            {"header": "已有笔记", "justify": "right"},
        ],
        table_rows,
        caption=f"合计：{len(out)} 门课，{tot_l} 课时（素材完成 {tot_done}，不完整 {tot_part}，失败 {tot_fail}，未处理 {tot_none}，已有笔记 {tot_notes}）" if out else None,
        empty_msg="还没有数据，先运行 lw sync",
    )
    for cname, items in attentions:
        ui.warn(f"{cname} 待留意（{len(items)} 项）：")
        for a in items[:8]:
            ui.get_console().print(f"   · {a}")
        if len(items) > 8:
            ui.get_console().print(f"   · …另有 {len(items) - 8} 条")


def cmd_clean(args):
    from .media import human_bytes
    from .pipeline import cleanup_tmp

    n = cleanup_tmp()
    if _is_json(args):
        ui.emit_json({"freed": n})
        return
    ui.ok(f"已清理临时文件 {human_bytes(n)}")


# =====================================================================  notes
@spec
def spec_notes(sub):
    g = sub.add_parser("note", help="笔记：保存/导出/版本/冲突处理").add_subparsers(metavar="<子命令>")
    p = _add(g, "save", cmd_note_save, "校验并保存 AI 写好的笔记草稿，自动写入笔记目录（不覆盖你的手动修改）")
    p.add_argument("--file", "-f", required=True, help="草稿 Markdown 文件（含 {t}/{f}/{m} 标记）")
    p.add_argument("--lecture", "-l", help="课时 ID（课时笔记）")
    p.add_argument("--kind", default="lecture", choices=["lecture", "review", "cards", "topic", "explain"])
    p.add_argument("--course", "-c", help="非课时笔记所属课程")
    p.add_argument("--key", help="非课时笔记的标识（如 第7周复习）")
    p.add_argument("--title", help="标题（默认取草稿第一个一级标题）")
    p.add_argument("--model", help="生成笔记的模型/工具，例如 claude-opus-5-5@claude-code")
    p.add_argument("--style", help="笔记风格说明，例如 复习版/详细版")
    p.add_argument("--merge", action="store_true", help="你改过笔记时尝试三方合并")
    p.add_argument("--replace", action="store_true", help="明确覆盖你的修改（旧内容保留在历史中）")
    p.add_argument("--allow-drop", action="store_true", help="明确允许新版本不包含你补充的内容")
    p.add_argument("--check", action="store_true", help="只校验不保存")
    p = _add(g, "check", cmd_note_check, "检查已保存的笔记（含你在笔记软件中的修改）：引用、写作提醒、数学课的核对清单")
    p.add_argument("note", nargs="*", help="笔记 ID 或课时 ID（默认全部）")
    p.add_argument("--course", "-c")
    p = _add(g, "list", cmd_note_list, "列出笔记")
    p.add_argument("--course", "-c")
    p = _add(g, "show", cmd_note_show, "显示笔记当前内容（含你在笔记软件中的修改）")
    p.add_argument("note", help="笔记 ID 或课时 ID")
    p.add_argument("--draft", action="store_true", help="输出成草稿标记（{t}/{f}/{m}），改完可直接 lw note save")
    p = _add(g, "history", cmd_note_history, "版本历史")
    p.add_argument("note")
    p = _add(g, "diff", cmd_note_diff, "比较两个版本（默认最新两版）")
    p.add_argument("note")
    p.add_argument("--a", type=int)
    p.add_argument("--b", type=int)
    p = _add(g, "rollback", cmd_note_rollback, "回滚到某个版本（生成新版本，不删除历史）")
    p.add_argument("note")
    p.add_argument("--to", type=int, required=True)
    p = _add(g, "accept", cmd_note_accept, "采用最新 AI 版本替换你修改过的笔记（你的版本保留在历史中）")
    p.add_argument("note")
    _add(g, "sync", cmd_note_sync, "扫描笔记目录，记录你在笔记软件中做的修改")
    _add(g, "export", cmd_note_export, "把所有笔记重新写到当前笔记目录（换电脑/换目录后使用）")


def _note_by(kb, ident: str):
    r = kb.q1("SELECT * FROM notes WHERE id=?", ident) or kb.q1("SELECT * FROM notes WHERE lecture_id=? AND kind='lecture'", ident)
    if not r:
        raise UserError(f"找不到笔记 {ident}")
    return dict(r)


def cmd_note_save(args):
    from . import notes as N

    kb = _kb()
    draft = Path(args.file).read_text("utf-8")
    jmode = _is_json(args)
    try:
        note = N.get_or_create(kb, args.kind, args.lecture, _course_id(kb, args.course) if args.course else None, args.key)
        if args.check:
            rr = N.render(kb, note, draft, N.notes_root() / (note.get("vault_path") or "x.md"), N.notes_root())
            if jmode:
                ui.emit_json({"errors": rr.errors, "warnings": rr.warnings, "checks": rr.checks, "stats": rr.stats})
            else:
                if rr.errors:
                    ui.err(f"校验未通过（{len(rr.errors)} 项错误）：")
                elif rr.warnings:
                    ui.warn(f"引用校验通过；有 {len(rr.warnings)} 条写作提醒，建议改完再保存：")
                else:
                    ui.ok("校验通过")
                c = ui.get_console()
                for ln in _check_lines(rr):
                    c.print(ln)
                ui.info(f"统计：时间点 {rr.stats.get('times', 0)} · 截图 {rr.stats.get('frames', 0)} · 资料 {rr.stats.get('materials', 0)}")
            return 1 if rr.errors else 0
        mode = "replace" if args.replace else ("merge" if args.merge else "safe")
        out = N.save(kb, note, draft, {"model": args.model, "style": args.style}, mode=mode, title=args.title, allow_drop=args.allow_drop)
    except N.NoteError as e:
        raise UserError(str(e))
    finally:
        kb.close()
    if jmode:
        ui.emit_json(out.__dict__)
        return
    if out.exported:
        ui.ok(f"{out.message}（{out.note_id} v{out.version}）")
    else:
        ui.warn(f"{out.message}（{out.note_id} v{out.version}）")
    pairs = []
    if out.vault_path:
        pairs.append(("笔记", str(N.notes_root() / out.vault_path)))
    if out.proposal_path:
        pairs.append(("新版本提案", str(N.notes_root() / out.proposal_path)))
    if pairs:
        ui.print_kv(None, pairs)
    if out.missing_user_lines:
        ui.warn("新版本里找不到你补充的这些内容：")
        for x in out.missing_user_lines[:10]:
            ui.get_console().print(f"  - {x[:80]}")
    for w in out.warnings:
        ui.warn(f"提醒：{w}")


def _check_lines(rr) -> list[str]:
    out = [f"- {e}" for e in rr.errors] + [f"- 提醒：{w}" for w in rr.warnings]
    if rr.checks:
        out += ["核对（不是错误）：这些句子带“必须/才/只有/当且仅当/充分/必要”。口头讲课最容易在这里把条件说强或说反，"
                "逐条对照幻灯片截图和标准结论确认条件与方向，确认无误的不用改："] + [f"  · {c}" for c in rr.checks]
    return out


def cmd_note_check(args):
    from . import notes as N

    kb = _kb()
    jmode = _is_json(args)
    if args.note:
        ns = [_note_by(kb, x) for x in args.note]
    else:
        where, a = "WHERE vault_path IS NOT NULL", []
        if args.course:
            where, a = where + " AND course_id=?", [_course_id(kb, args.course)]
        ns = [dict(r) for r in kb.q(f"SELECT * FROM notes {where} ORDER BY lecture_id, id", *a)]
    rows, blocks = [], []
    with ui.make_progress("检查已保存笔记", total=len(ns), json_mode=jmode) as prog:
        for n in ns:
            prog.set_detail(n.get("lecture_id") or n["id"])
            N.sync_in(kb, n)  # check what is in the note app now
            n = _note_by(kb, n["id"])
            draft = N.to_draft(kb, n, N.version_text(kb, n["id"], n["current_version"]))
            rr = N.render(kb, n, draft, N.notes_root() / (n.get("vault_path") or "x.md"), N.notes_root())
            rows.append({"note": n["id"], "lecture": n.get("lecture_id"), "version": n["current_version"],
                         "errors": rr.errors, "warnings": rr.warnings, "checks": rr.checks})
            if rr.errors or rr.warnings or rr.checks:
                blocks.append((f"{n.get('lecture_id') or n['id']}（v{n['current_version']}，{n.get('vault_path') or '未导出'}）", _check_lines(rr), bool(rr.errors)))
            prog.advance(1)
    kb.close()
    bad = sum(1 for r in rows if r["errors"])
    if jmode:
        ui.emit_json(rows)
        return 1 if bad else 0
    c = ui.get_console()
    for heading, detail_lines, has_err in blocks:
        if has_err:
            ui.err(heading, stderr=False)
        else:
            ui.warn(heading)
        for ln in detail_lines:
            c.print(f"  {ln}")
    n_warn = sum(1 for r in rows if r["warnings"])
    n_chk = sum(1 for r in rows if r["checks"])
    summary = f"检查 {len(rows)} 篇：{bad} 篇有错误，{n_warn} 篇有写作提醒，{n_chk} 篇有待核对的句子。改法：lw note show <课时ID> --draft > 草稿 → 修改 → lw note save"
    if bad:
        ui.err(summary, stderr=False)
    elif n_warn or n_chk:
        ui.warn(summary)
    else:
        ui.ok(summary)
    return 1 if bad else 0


def _course_id(kb, q):
    from .select import find_courses

    cs = find_courses(kb, q)
    if len(cs) != 1:
        raise UserError(f"课程“{q}”匹配到 {len(cs)} 门，请写得更具体")
    return cs[0]["id"]


def cmd_note_list(args):
    kb = _kb()
    where, a = "", []
    if args.course:
        where, a = "WHERE n.course_id=?", [_course_id(kb, args.course)]
    rows = [dict(r) for r in kb.q(f"SELECT n.id,n.kind,n.title,n.current_version,n.exported_version,n.vault_path,c.name AS course FROM notes n LEFT JOIN courses c ON c.id=n.course_id {where} ORDER BY n.vault_path", *a)]
    kb.close()
    if _is_json(args):
        ui.emit_json(rows)
        return
    ui.print_table(
        "笔记列表",
        [
            {"header": "笔记 ID", "no_wrap": True},
            {"header": "版本", "justify": "right"},
            "课程",
            "路径",
        ],
        [[r["id"], ui.badge(f"v{r['current_version']}", "green"), r["course"] or "-", r["vault_path"] or ui.badge("(未导出)", "dim")] for r in rows],
        caption=f"共 {len(rows)} 篇笔记" if rows else None,
        empty_msg="还没有笔记",
    )


def cmd_note_show(args):
    from . import notes as N

    kb = _kb()
    n = _note_by(kb, args.note)
    N.sync_in(kb, n)
    n = _note_by(kb, args.note)
    text = N.version_text(kb, n["id"], n["current_version"])
    if args.draft:
        text = N.to_draft(kb, n, text)
    kb.close()
    emit(args, {"id": n["id"], "version": n["current_version"], "text": text}, text)


def cmd_note_history(args):
    from datetime import datetime

    from . import notes as N

    kb = _kb()
    n = _note_by(kb, args.note)
    N.sync_in(kb, n)
    h = N.history(kb, n["id"])
    exp = _note_by(kb, args.note)["exported_version"]
    kb.close()
    if _is_json(args):
        ui.emit_json(h)
        return
    names = {"ai": "AI", "user": "你的修改", "merge": "合并", "rollback": "回滚"}
    t_rows = []
    for x in h:
        auth_lbl = names.get(x["author"], x["author"])
        auth_style = {"ai": "cyan", "user": "green", "merge": "magenta", "rollback": "yellow"}.get(x["author"], "dim")
        meta = " ".join(p for p in (x["model"] or "", x["style"] or "") if p) or "-"
        cur_mark = ui.badge("← 笔记目录", "green") if x["version"] == exp else ""
        t_rows.append([
            f"v{x['version']}",
            f"{datetime.fromtimestamp(x['created_at']):%Y-%m-%d %H:%M}",
            ui.badge(auth_lbl, auth_style),
            meta,
            x["message"] or "-",
            cur_mark,
        ])
    ui.print_table(
        f"版本历史：{args.note}",
        ["版本", "时间", "来源", "模型/风格", "说明", "状态"],
        t_rows,
        empty_msg="没有版本记录",
    )


def cmd_note_diff(args):
    from . import notes as N

    kb = _kb()
    d = N.diff(kb, _note_by(kb, args.note), args.a, args.b)
    kb.close()
    emit(args, {"diff": d}, d or "没有差异")


def cmd_note_rollback(args):
    from . import notes as N

    kb = _kb()
    out = N.rollback(kb, _note_by(kb, args.note), args.to)
    kb.close()
    if _is_json(args):
        ui.emit_json(out.__dict__)
        return
    ui.ok(out.message)


def cmd_note_accept(args):
    from . import notes as N

    kb = _kb()
    out = N.accept_proposal(kb, _note_by(kb, args.note))
    kb.close()
    if _is_json(args):
        ui.emit_json(out.__dict__)
        return
    ui.ok(out.message)


def cmd_note_sync(args):
    from . import notes as N

    kb = _kb()
    jmode = _is_json(args)
    all_notes = list(kb.q("SELECT * FROM notes WHERE vault_path IS NOT NULL"))
    res = {}
    with ui.make_progress("扫描笔记目录修改", total=len(all_notes), json_mode=jmode) as prog:
        for n in all_notes:
            prog.set_detail(n["vault_path"] or n["id"])
            res[n["id"]] = N.sync_in(kb, dict(n))
            prog.advance(1)
    kb.close()
    if jmode:
        ui.emit_json(res)
        return
    edited = [k for k, v in res.items() if v == "edited"]
    missing = [k for k, v in res.items() if v == "missing"]
    msg = f"检查 {len(res)} 篇；你修改过的 {len(edited)} 篇已记入版本历史；在笔记目录中找不到的 {len(missing)} 篇"
    if missing:
        ui.warn(msg)
        for m in missing:
            ui.get_console().print(f"  - {m}")
    else:
        ui.ok(msg)


def cmd_note_export(args):
    from . import notes as N

    kb = _kb()
    jmode = _is_json(args)
    try:
        with ui.status("正在将笔记写出到笔记目录…", json_mode=jmode):
            r = N.reexport_all(kb)
    except N.NoteError as e:
        raise UserError(str(e))
    finally:
        kb.close()
    if jmode:
        ui.emit_json(r)
        return
    msg = f"写出 {r['written']} 篇；{r['kept_user_files']} 篇因笔记目录里已有不同内容而保留原文件（新版本放在 .lw-proposed.md）"
    if r["kept_user_files"]:
        ui.warn(msg)
    else:
        ui.ok(msg)


# =====================================================================  materials
@spec
def spec_materials(sub):
    g = sub.add_parser("material", help="课程资料：导入、关联、阅读").add_subparsers(metavar="<子命令>")
    p = _add(g, "add", cmd_material_add, "导入资料（PDF/PPTX/DOCX/Markdown/代码…）并关联课程")
    p.add_argument("files", nargs="+")
    p.add_argument("--course", "-c", help="关联到课程")
    p.add_argument("--lecture", "-l", action="append", help="关联到课时（可多次）")
    p.add_argument("--role", help="textbook/lab_guide/slides/code/reference/homework/exam/notes")
    p.add_argument("--title")
    p.add_argument("--note")
    p.add_argument("--ocr", action="store_true", help="PDF 一律用本地 OCR 提取文字（扫描版和乱码文字层会自动 OCR，一般不用加）")
    p = _add(g, "refresh", cmd_material_refresh, "重新提取已导入资料的文字（如早先导入的 PDF 文字是乱码）")
    p.add_argument("material")
    p.add_argument("--ocr", action="store_true", help="PDF 一律用本地 OCR")
    p = _add(g, "link", cmd_material_link, "把资料关联到课程/课时")
    p.add_argument("material")
    p.add_argument("--course", "-c")
    p.add_argument("--lecture", "-l", action="append")
    p.add_argument("--role")
    p.add_argument("--note")
    p.add_argument("--unlink", action="store_true")
    p = _add(g, "suggest", cmd_material_suggest, "根据内容推荐可能对应的课时（需确认后再 link）")
    p.add_argument("material")
    p.add_argument("--course", "-c", required=True)
    p = _add(g, "list", cmd_material_list, "列出资料")
    p.add_argument("--course", "-c")
    p = _add(g, "show", cmd_material_show, "显示资料提取的文字")
    p.add_argument("material")
    p.add_argument("--units", help="页/幻灯片范围，如 1-3,7")


def cmd_material_add(args):
    from . import materials as M

    kb = _kb()
    jmode = _is_json(args)
    cid = _course_id(kb, args.course) if args.course else None
    out = []
    try:
        with ui.make_progress("导入课程资料", total=len(args.files), json_mode=jmode) as prog:
            for f in args.files:
                prog.set_detail(Path(f).name)
                m, new, warn = M.import_file(kb, Path(f), title=args.title if len(args.files) == 1 else None, note=args.note, force_ocr=args.ocr)
                if cid:
                    M.link(kb, m["id"], "course", cid, args.role, args.note)
                for lid in args.lecture or []:
                    M.link(kb, m["id"], "lecture", lid, args.role, args.note)
                out.append({"id": m["id"], "title": m["title"], "new": new, "units": m["units"], "warning": warn})
                prog.advance(1)
    except M.MaterialError as e:
        raise UserError(str(e))
    finally:
        kb.close()
    if jmode:
        ui.emit_json(out)
        return
    ui.print_table(
        "资料导入结果",
        ["资料 ID", "状态", "标题", {"header": "页/段", "justify": "right"}, "提示"],
        [
            [
                o["id"],
                ui.badge("新导入", "green") if o["new"] else ui.badge("已存在", "dim"),
                f"《{o['title']}》",
                o["units"],
                ui.badge(o["warning"], "yellow") if o["warning"] else "-",
            ]
            for o in out
        ],
    )


def cmd_material_refresh(args):
    from . import materials as M

    kb = _kb()
    jmode = _is_json(args)
    try:
        with ui.status(f"正在重新提取资料 {args.material}…", json_mode=jmode):
            m, warn = M.refresh(kb, args.material, force_ocr=args.ocr)
    except M.MaterialError as e:
        raise UserError(str(e))
    finally:
        kb.close()
    data = {"id": m["id"], "title": m["title"], "units": m["units"], "warning": warn}
    if jmode:
        ui.emit_json(data)
        return
    ui.ok(f"已重新提取 {m['id']} 《{m['title']}》 {m['units']} 页/段")
    if warn:
        ui.warn(warn)


def cmd_material_link(args):
    from . import materials as M

    kb = _kb()
    try:
        if args.course:
            cid = _course_id(kb, args.course)
            (M.unlink(kb, args.material, "course", cid) if args.unlink else M.link(kb, args.material, "course", cid, args.role, args.note))
        for lid in args.lecture or []:
            (M.unlink(kb, args.material, "lecture", lid) if args.unlink else M.link(kb, args.material, "lecture", lid, args.role, args.note))
    except M.MaterialError as e:
        raise UserError(str(e))
    finally:
        kb.close()
    if _is_json(args):
        ui.emit_json({"ok": True})
        return
    ui.ok("已更新关联")


def cmd_material_suggest(args):
    from . import materials as M

    kb = _kb()
    res = M.suggest_lectures(kb, args.material, _course_id(kb, args.course))
    kb.close()
    if _is_json(args):
        ui.emit_json(res)
        return
    ui.print_table(
        f"推荐关联课时：{args.material}",
        ["课时 ID", "周次", {"header": "相似度", "justify": "right"}, "共同词"],
        [[r["lecture"], f"第{r['week']}周", f"{r['score']}", "、".join(r["shared_terms"])] for r in res],
        empty_msg="没有已处理的课时可比较（先 lw process）",
    )


def cmd_material_list(args):
    kb = _kb()
    where, a = "", []
    if args.course:
        where, a = "WHERE m.id IN (SELECT material_id FROM material_links WHERE target_type='course' AND target_id=?)", [_course_id(kb, args.course)]
    rows = []
    for m in kb.q(f"SELECT * FROM materials m {where} ORDER BY imported_at DESC", *a):
        links = [f"{l['target_type']}:{l['target_id']}({l['role'] or '-'})" for l in kb.q("SELECT * FROM material_links WHERE material_id=?", m["id"])]
        rows.append({"id": m["id"], "title": m["title"], "file": m["filename"], "kind": m["kind"], "units": m["units"], "links": links})
    kb.close()
    if _is_json(args):
        ui.emit_json(rows)
        return
    ui.print_table(
        "课程资料",
        ["资料 ID", {"header": "标题", "style": "bold"}, "类型", {"header": "页/段", "justify": "right"}, "关联"],
        [[r["id"], f"《{r['title']}》", ui.badge(r["kind"], "cyan"), r["units"], " ".join(r["links"]) or "-"] for r in rows],
        caption=f"共 {len(rows)} 份资料" if rows else None,
        empty_msg="还没有资料",
    )


def cmd_material_show(args):
    from . import materials as M

    kb = _kb()
    try:
        text = M.material_text(kb, args.material, args.units)
    except M.MaterialError as e:
        raise UserError(str(e))
    kb.close()
    emit(args, {"text": text}, text)


# =====================================================================  search
@spec
def spec_search(sub):
    p = _add(sub, "search", cmd_search, "检索概念/例题/老师的讲解出自哪节课（转写、截图文字、资料、笔记）")
    p.add_argument("query")
    p.add_argument("--course", "-c")
    p.add_argument("--kind", action="append", choices=["transcript", "frame", "material", "note"])
    p.add_argument("--limit", type=int, default=30)
    p = _add(sub, "frame", cmd_frame, "查看某张截图的完整 OCR 与图片路径")
    p.add_argument("lecture")
    p.add_argument("frame_id")


def cmd_search(args):
    from .search import search

    kb = _kb()
    res = search(kb, args.query, _course_id(kb, args.course) if args.course else None, args.kind, args.limit)
    kb.close()
    if _is_json(args):
        ui.emit_json(res)
        return
    t_rows = []
    for r in res:
        where = f"{r.get('course_name', '')} {r.get('date', '')} 第{r.get('week')}周 {r['lecture']}".strip() if r["lecture"] else f"《{r.get('material_title', r['ref'])}》{r.get('unit') or ''}"
        k_style = {"transcript": "cyan", "frame": "magenta", "material": "blue", "note": "green"}.get(r.get("kind"), "cyan")
        t_rows.append([ui.badge(r["kind_name"], k_style), where, r["clock"] or "-", r["snippet"]])
    ui.print_table(
        f"检索结果：{args.query}（{len(res)} 条）",
        ["来源", "出处", "时间", "片段"],
        t_rows,
        empty_msg="没有找到匹配内容",
    )


def cmd_frame(args):
    import json as _j

    kb = _kb()
    lec = kb.q1("SELECT * FROM lectures WHERE id=?", args.lecture)
    if not lec:
        raise UserError("课时不存在")
    fj = _j.loads((kb.abs(lec["dir"]) / "frames.json").read_text("utf-8"))
    f = next((x for x in fj["frames"] if x["id"] == args.frame_id), None)
    if not f:
        raise UserError("截图不存在")
    path = kb.abs(lec["dir"]) / f["file"]
    kb.close()
    if _is_json(args):
        ui.emit_json({**f, "path": str(path)})
        return
    ui.print_kv(
        f"截图 {f['id']}",
        [("时间 / 画面", f"{f['clock']} · {f['stream']}"), ("图片路径", str(path))],
    )
    if f.get("ocr"):
        ui.print_panel("OCR 文字", f.get("ocr", ""), style="dim")


# =====================================================================  learning
@spec
def spec_learn(sub):
    g = sub.add_parser("learn", help="学习状态：知识点、作答证据、薄弱点").add_subparsers(metavar="<子命令>")
    p = _add(g, "concept", cmd_learn_concept, "登记/更新知识点，并可关联到课时")
    p.add_argument("name")
    p.add_argument("--course", "-c")
    p.add_argument("--summary")
    p.add_argument("--alias", action="append")
    p.add_argument("--lecture", "-l", help="出处课时")
    p.add_argument("--at", help="出处时间 HH:MM:SS")
    p = _add(g, "log", cmd_learn_log, "记录一条学习证据（讲解/作答/自述/复习）")
    p.add_argument("name", help="知识点名称")
    p.add_argument("--course", "-c")
    p.add_argument("--kind", required=True, choices=["explained", "asked", "answered", "self_report", "review", "correction", "exposure"])
    p.add_argument("--outcome", choices=["correct", "partial", "wrong", "unsure", "n/a"])
    p.add_argument("--evidence", help="学习者实际的回答/表述（简要原话）")
    p.add_argument("--question", help="所提的问题")
    p.add_argument("--type", help="题型：recall/apply/transfer/review")
    p.add_argument("--misconception", help="暴露出的具体误解")
    p.add_argument("--session")
    p.add_argument("--harness", help="当前 AI 工具名，如 claude-code / codex / agy")
    p = _add(g, "status", cmd_learn_status, "知识点掌握情况（带依据）")
    p.add_argument("--course", "-c")
    p.add_argument("name", nargs="?")
    p = _add(g, "next", cmd_learn_next, "建议接下来学/复查什么")
    p.add_argument("--course", "-c")
    p = _add(g, "set", cmd_learn_set, "手动修正掌握状态（需说明理由；之后的新证据会重新判断）")
    p.add_argument("name")
    p.add_argument("state", choices=["unseen", "introduced", "shaky", "working", "solid"])
    p.add_argument("--course", "-c")
    p.add_argument("--reason", required=True)
    p = _add(g, "resolve", cmd_learn_resolve, "标记某条误解已纠正")
    p.add_argument("misconception_id", type=int)
    p.add_argument("--evidence", required=True)
    p = _add(g, "session", cmd_learn_session, "开始/结束一次学习会话（记录在哪个 AI 工具中学习）")
    p.add_argument("action", choices=["start", "end"])
    p.add_argument("--course", "-c")
    p.add_argument("--focus")
    p.add_argument("--harness")
    p.add_argument("--summary")


def _concept(kb, name, course):
    from .learning import ensure_concept, find_concept

    cid = _course_id(kb, course) if course else None
    c = find_concept(kb, name, cid)
    return c or ensure_concept(kb, name, cid)


def _mastery_badge(state: str, state_name: str):
    styles = {"solid": "green", "working": "cyan", "introduced": "blue", "shaky": "yellow", "unseen": "dim"}
    return ui.badge(state_name, styles.get(state, "dim"))


def cmd_learn_concept(args):
    from .learning import ensure_concept, link_lecture

    kb = _kb()
    cid = _course_id(kb, args.course) if args.course else None
    if args.lecture and not cid:
        l = kb.q1("SELECT course_id FROM lectures WHERE id=?", args.lecture)
        cid = l["course_id"] if l else None
    c = ensure_concept(kb, args.name, cid, args.summary, args.alias)
    if args.lecture:
        link_lecture(kb, c["id"], args.lecture, args.at)
    kb.close()
    if _is_json(args):
        ui.emit_json(dict(c))
        return
    ui.ok(f"知识点 {c['name']}（{c['id']}）")


def cmd_learn_log(args):
    from .learning import LearnError, log_event

    kb = _kb()
    c = _concept(kb, args.name, args.course)
    session = args.session or kb.get_setting("active_session", {}).get("id")
    try:
        d = log_event(kb, c["id"], args.kind, args.outcome, args.evidence, {"question": args.question, "type": args.type},
                      session, args.harness or kb.get_setting("active_session", {}).get("harness"), args.misconception)
    except LearnError as e:
        raise UserError(str(e))
    kb.close()
    if _is_json(args):
        ui.emit_json(d)
        return
    ui.ok(f"{c['name']}：{d['state_name']}（{d['rationale']}）")


def cmd_learn_status(args):
    from .learning import history, overview

    kb = _kb()
    cid = _course_id(kb, args.course) if args.course else None
    if args.name:
        c = _concept(kb, args.name, args.course)
        items = [x for x in overview(kb, c["course_id"]) if x["id"] == c["id"]]
        mis = [dict(r) for r in kb.q("SELECT id,text,count,resolved_at FROM misconceptions WHERE concept_id=?", c["id"])]
        h = history(kb, c["id"])
        kb.close()
        it = items[0]
        if _is_json(args):
            ui.emit_json({"concept": it, "misconceptions": mis, "history": h})
            return
        ui.print_kv(
            f"知识点：{it['name']}",
            [
                ("掌握状态", _mastery_badge(it["state"], it["state_name"])),
                ("依据", it["rationale"]),
                ("出处课时", ", ".join(it["lectures"]) or "未关联"),
            ],
        )
        if mis:
            ui.print_table(
                "误解记录",
                ["#", "内容", {"header": "次数", "justify": "right"}, "状态"],
                [[f"#{m['id']}", m["text"], m["count"], ui.badge("已纠正", "green") if m["resolved_at"] else ui.badge("未解决", "yellow")] for m in mis],
            )
        if h:
            ui.print_table(
                "最近学习记录",
                ["时间", "类型", "结果", "证据"],
                [[e["time"], e["kind"], e["outcome"] or "-", e["evidence"] or "-"] for e in h[:10]],
            )
        return
    items = overview(kb, cid)
    kb.close()
    order = {"shaky": 0, "introduced": 1, "working": 2, "solid": 3, "unseen": 4}
    items.sort(key=lambda x: (order[x["state"]], x["name"]))
    if _is_json(args):
        ui.emit_json(items)
        return
    ui.print_table(
        "知识点掌握情况",
        ["状态", {"header": "知识点", "style": "bold"}, "依据"],
        [[_mastery_badge(x["state"], x["state_name"]), x["name"], x["rationale"]] for x in items],
        caption=f"共 {len(items)} 个知识点" if items else None,
        empty_msg="还没有知识点记录",
    )


def cmd_learn_next(args):
    from .learning import next_steps

    kb = _kb()
    res = next_steps(kb, _course_id(kb, args.course) if args.course else None)
    kb.close()
    if _is_json(args):
        ui.emit_json(res)
        return
    ui.print_table(
        "建议下一步复查",
        [{"header": "#", "justify": "right"}, {"header": "知识点", "style": "bold"}, "原因"],
        [[i, x["name"], x["reason"]] for i, x in enumerate(res, 1)],
        empty_msg="暂无待复查的知识点",
    )


def cmd_learn_set(args):
    from .learning import derive, set_manual

    kb = _kb()
    c = _concept(kb, args.name, args.course)
    set_manual(kb, c["id"], args.state, args.reason)
    d = derive(kb, c["id"])
    kb.close()
    if _is_json(args):
        ui.emit_json(d)
        return
    ui.ok(f"{c['name']}：{d['state_name']}（{d['rationale']}）")


def cmd_learn_resolve(args):
    from .learning import LearnError, resolve_misconception

    kb = _kb()
    try:
        resolve_misconception(kb, args.misconception_id, args.evidence)
    except LearnError as e:
        raise UserError(str(e))
    kb.close()
    if _is_json(args):
        ui.emit_json({"ok": True})
        return
    ui.ok("已标记纠正")


def cmd_learn_session(args):
    import uuid

    kb = _kb()
    if args.action == "start":
        s = {"id": uuid.uuid4().hex[:12], "started": time.time(), "course": args.course, "focus": args.focus, "harness": args.harness}
        kb.set_setting("active_session", s)
        msg = f"学习会话 {s['id']} 开始"
    else:
        s = kb.get_setting("active_session", {}) or {}
        hist = kb.get_setting("session_log", []) or []
        if s:
            s.update({"ended": time.time(), "summary": args.summary})
            hist.append(s)
            kb.set_setting("session_log", hist[-200:])
        kb.set_setting("active_session", {})
        msg = "学习会话已结束" + (f"：{args.summary}" if args.summary else "")
    kb.close()
    if _is_json(args):
        ui.emit_json(s)
        return
    ui.ok(msg)


# =====================================================================  consent / providers
@spec
def spec_consent(sub):
    g = sub.add_parser("consent", help="云端资料发送授权").add_subparsers(metavar="<子命令>")
    _add(g, "status", cmd_consent_status, "查看已授权的服务与范围")
    p = _add(g, "grant", cmd_consent_grant, "授权服务在指定范围内使用资料（用户确认后再运行）")
    p.add_argument("service", help="harness / notebooklm / gdrive / asr:<名称> / llm:<名称>")
    p.add_argument("--scopes", required=True, help="逗号分隔：transcripts,screenshots,materials,notes,learning,audio")
    p.add_argument("--note")
    p = _add(g, "revoke", cmd_consent_revoke, "撤销授权")
    p.add_argument("service")
    g = sub.add_parser("provider", help="可选的云端识别/模型服务配置").add_subparsers(metavar="<子命令>")
    p = _add(g, "add", cmd_provider_add, "添加 OpenAI 兼容的语音识别服务（不会自动开通或付费）")
    p.add_argument("name")
    p.add_argument("--base-url", required=True)
    p.add_argument("--model", required=True)
    p.add_argument("--monthly-budget-minutes", type=float, help="每 30 天最多识别多少分钟（防止意外大额费用）")
    p = _add(g, "set-key", cmd_provider_key, "把 API Key 存入系统凭据库（从终端/对话框输入，不进入笔记或日志）")
    p.add_argument("name")
    p.add_argument("--gui", action="store_true")
    _add(g, "list", cmd_provider_list, "列出服务（不显示密钥）")


def cmd_consent_status(args):
    from .consent import SCOPES, status

    kb = _kb()
    st = status(kb)
    kb.close()
    if _is_json(args):
        ui.emit_json(st)
        return
    ui.print_table(
        "云端资料发送授权",
        [{"header": "服务", "style": "bold"}, "状态", "授权范围"],
        [
            [
                s["service"],
                ui.badge("已撤销", "dim") if s["revoked"] else ui.badge("✓ 已授权", "green"),
                "、".join(SCOPES.get(x, x) for x in s["scopes"]),
            ]
            for s in st
        ],
        empty_msg="尚未授权任何云端服务",
    )


def cmd_consent_grant(args):
    from .consent import grant

    kb = _kb()
    try:
        grant(kb, args.service, [s.strip() for s in args.scopes.split(",") if s.strip()], args.note or "")
    except ValueError as e:
        raise UserError(str(e))
    kb.close()
    if _is_json(args):
        ui.emit_json({"ok": True})
        return
    ui.ok(f"已记录授权：{args.service}（可随时 lw consent revoke {args.service}）")


def cmd_consent_revoke(args):
    from .consent import revoke

    kb = _kb()
    ok = revoke(kb, args.service)
    kb.close()
    if _is_json(args):
        ui.emit_json({"ok": ok})
        return
    if ok:
        ui.ok("已撤销")
    else:
        ui.info("没有有效的授权")


def cmd_provider_add(args):
    kb = _kb()
    prov = kb.get_setting("providers", {}) or {}
    prov[args.name] = {"base_url": args.base_url, "model": args.model, "kind": "asr-openai-compatible", "monthly_budget_minutes": args.monthly_budget_minutes}
    kb.set_setting("providers", prov)
    kb.close()
    if _is_json(args):
        ui.emit_json(prov[args.name])
        return
    ui.ok(f"已添加 {args.name}。还需要：lw provider set-key {args.name}；并在用户同意后 lw consent grant asr:{args.name} --scopes audio")


def cmd_provider_key(args):
    from .prompt import default_prompter
    from .secrets import backend_name, set_secret

    key = default_prompter(gui=True if args.gui else None).ask(f"{args.name} 的 API Key", secret=True)
    if not key:
        raise UserError("未输入")
    set_secret(f"apikey:{args.name}", key)
    if _is_json(args):
        ui.emit_json({"ok": True})
        return
    ui.ok(f"已存入{backend_name()}")


def cmd_provider_list(args):
    from .secrets import has_secret

    kb = _kb()
    prov = kb.get_setting("providers", {}) or {}
    kb.close()
    out = {k: {**v, "has_key": has_secret(f"apikey:{k}")} for k, v in prov.items()}
    if _is_json(args):
        ui.emit_json(out)
        return
    ui.print_table(
        "已配置的云端识别服务",
        [{"header": "名称", "style": "bold"}, "接口地址", "模型", "密钥", "月度预算"],
        [
            [
                k,
                v["base_url"],
                v["model"],
                ui.badge("✓ 已配置", "green") if v["has_key"] else ui.badge("未配置", "yellow"),
                f"{v['monthly_budget_minutes']} 分钟/30天" if v.get("monthly_budget_minutes") else "未设",
            ]
            for k, v in out.items()
        ],
        empty_msg="未配置（默认只用本地识别）",
    )


# =====================================================================  backup / kb
@spec
def spec_backup(sub):
    g = sub.add_parser("backup", help="备份/校验/恢复整个知识库（不含任何凭据）").add_subparsers(metavar="<子命令>")
    p = _add(g, "create", cmd_backup_create, "创建备份（会先记录你在笔记目录中的修改）")
    p.add_argument("--out", "-o", default=str(Path.home() / "Desktop"), help="备份文件或目录（默认桌面）")
    p = _add(g, "verify", cmd_backup_verify, "校验备份文件")
    p.add_argument("archive")
    p = _add(g, "restore", cmd_backup_restore, "从备份恢复（先完整校验；原有知识库改名保留）")
    p.add_argument("archive")
    p.add_argument("--kb", help="恢复到的知识库目录（默认当前配置）")
    p.add_argument("--force", action="store_true")
    _add(sub, "check", cmd_kb_check, "检查当前知识库的完整性与对应关系")
    g = sub.add_parser("course", help="课程设置：别名、类型、笔记偏好与 NotebookLM 开关").add_subparsers(metavar="<子命令>")
    p = _add(g, "set", cmd_course_set, "设置课程别名/类型/笔记偏好/NotebookLM 同步选项")
    p.add_argument("course")
    p.add_argument("--alias", action="append", help="别名（如 数据库、DB）")
    p.add_argument("--subject", choices=["programming", "programming_lab", "math", "humanities", "language", "lab", "general", "pe"])
    p.add_argument("--note-prefs", help="对这门课笔记的偏好（自然语言，会写进学习包与导读）")
    nb_grp = p.add_mutually_exclusive_group()
    nb_grp.add_argument("--no-nb", action="store_true", help="批量同步 NotebookLM 时排除这门课")
    nb_grp.add_argument("--nb", action="store_true", help="恢复将这门课纳入 NotebookLM 同步")
    p.add_argument("--nb-granularity", choices=["auto", "lecture", "week", "stage", "course"], help="同步到 NotebookLM 的默认粒度")


def _format_counts(counts: dict[str, int]) -> str:
    labels = {
        "courses": "课程",
        "lectures": "课时",
        "recordings": "录像",
        "notes": "笔记",
        "note_versions": "笔记版本",
        "materials": "资料",
        "concepts": "知识点",
        "learning_events": "学习记录",
    }
    return " · ".join(f"{labels.get(k, k)} {v}" for k, v in counts.items())


def cmd_backup_create(args):
    from .backup import create
    from .media import human_bytes

    kb = _kb()
    jmode = _is_json(args)
    try:
        with ui.make_progress("创建知识库备份", total=None, json_mode=jmode) as prog:
            def _on_prog(stage: str, cur: int | None, tot: int | None) -> None:
                if cur is not None and tot is not None:
                    prog.update(description="打包知识库文件", completed=cur, total=tot, detail=stage)
                else:
                    prog.update(description=stage, total=None, detail="")

            res = create(kb, Path(args.out), on_progress=_on_prog)
    finally:
        kb.close()
    if jmode:
        ui.emit_json(res)
        return
    ui.print_kv(
        "知识库备份完成",
        [
            ("备份文件", res["path"]),
            ("大小 / 文件数", f"{human_bytes(res['size'])} · {res['files']} 个文件"),
            ("记录数", _format_counts(res.get("counts") or {})),
            ("已排除（隐私保护）", "密码 / API Key / Cookie / 本机路径"),
            ("恢复命令", f"lw backup restore {res['path']}"),
        ],
        style="green",
    )


def cmd_backup_verify(args):
    from .backup import verify_archive

    jmode = _is_json(args)
    with ui.status("正在校验备份归档…", json_mode=jmode):
        res = verify_archive(Path(args.archive))
    if jmode:
        ui.emit_json(res)
        return 0 if res["ok"] else 1
    if res["ok"]:
        ui.ok("备份校验通过")
    else:
        ui.err("备份校验失败：", stderr=False)
        for p in res["problems"]:
            ui.get_console().print(f"  - {p}")
    ui.info(f"记录数：{_format_counts(res.get('counts') or {})}")
    return 0 if res["ok"] else 1


def cmd_backup_restore(args):
    from .backup import BackupError, restore
    from .config import MachineConfig

    cfg = MachineConfig.load()
    target = Path(args.kb).expanduser() if args.kb else cfg.kb_path
    jmode = _is_json(args)
    try:
        with ui.status("正在校验并恢复知识库…", json_mode=jmode) as st:
            res = restore(Path(args.archive), target, force=args.force, on_progress=st.update)
    except BackupError as e:
        raise UserError(str(e))
    if args.kb:
        cfg.kb_dir = str(target)
        cfg.save()
    if jmode:
        ui.emit_json(res)
        return
    pairs = [
        ("目标目录", res["target"]),
        ("记录数", _format_counts(res.get("counts") or {})),
        ("下一步", "lw init --notes <笔记目录>；lw auth login；lw note export"),
    ]
    if res.get("moved_aside"):
        pairs.insert(1, ("原知识库已保留为", res["moved_aside"]))
    ui.print_kv("知识库恢复完成", pairs, style="green" if res["ok"] else "yellow")
    if not res["ok"]:
        ui.warn("注意：" + "；".join(res["problems"]))


def cmd_kb_check(args):
    from .backup import verify_dir

    kb = _kb()
    jmode = _is_json(args)
    kb.db.commit()
    with ui.status("正在检查知识库完整性…", json_mode=jmode):
        res = verify_dir(kb.root)
    kb.close()
    if jmode:
        ui.emit_json(res)
        return 0 if res["ok"] else 1
    if res["ok"]:
        ui.ok("知识库完整")
    else:
        ui.err(f"发现 {res.get('problem_count', len(res['problems']))} 个问题：", stderr=False)
        for p in res["problems"]:
            ui.get_console().print(f"  - {p}")
    ui.info(f"记录数：{_format_counts(res.get('counts') or {})}")
    return 0 if res["ok"] else 1


def cmd_course_set(args):
    from .kb import dumps, loads

    kb = _kb()
    cid = _course_id(kb, args.course)
    r = kb.q1("SELECT * FROM courses WHERE id=?", cid)
    aliases = sorted(set(loads(r["aliases"], [])) | set(args.alias or []))
    prof = loads(r["profile"], {})
    if args.subject:
        prof["subject"] = args.subject
    if args.note_prefs:
        prof["note_prefs"] = args.note_prefs
    if args.no_nb:
        prof["no_nb"] = True
    elif args.nb:
        prof.pop("no_nb", None)
    if args.nb_granularity:
        prof["nb_granularity"] = args.nb_granularity
    kb.x("UPDATE courses SET aliases=?, profile=? WHERE id=?", dumps(aliases), dumps(prof), cid)
    kb.db.commit()
    kb.close()
    if _is_json(args):
        ui.emit_json({"aliases": aliases, "profile": prof})
        return
    nb_badge = ui.badge("已排除", "dim") if prof.get("no_nb") else ui.badge(f"启用（粒度 {prof.get('nb_granularity', 'auto')}）", "green")
    ui.print_kv(
        f"课程设置已更新：{r['name']}",
        [
            ("别名", "、".join(aliases) or "无"),
            ("学科类型", prof.get("subject") or "-"),
            ("笔记偏好", prof.get("note_prefs") or "无"),
            ("NotebookLM", nb_badge),
        ],
        style="green",
    )


# =====================================================================  notebooklm
def _progress_log(args):
    import sys

    if getattr(args, "json", False):
        return lambda m: print(m, file=sys.stderr, flush=True)
    return lambda m: print(m, flush=True)


@spec
def spec_nb(sub):
    g = sub.add_parser("nb", help="NotebookLM：课程导读/笔记/资料清洗与增量同步").add_subparsers(metavar="<子命令>")
    p = _add(g, "login", cmd_nb_login, "登录 Google NotebookLM（默认打开本机浏览器自动捕获会话，或配置 Google Drive OAuth）")
    p.add_argument("--backend", default="web", choices=["web", "gdrive"], help="同步后端（默认 web）")
    p.add_argument("--browser", choices=["chrome", "msedge", "chromium"], help="web 后端使用的浏览器（默认优先本机 Chrome/Edge）")
    p.add_argument("--client-secrets", help="gdrive 后端首次登录使用的 Google Cloud 桌面端 OAuth 客户端 JSON 文件")
    p.add_argument("--timeout", type=int, default=300, help="等待登录完成的超时秒数（默认 300）")

    p = _add(g, "status", cmd_nb_status, "查看 NotebookLM 登录态、账号付费配额（50/300）及各课程待同步差异")
    p.add_argument("--course", "-c", help="课程名/别名/课程号")
    p.add_argument("--term", help="学期（默认当前学期）")
    p.add_argument("--backend", default="web", choices=["web", "gdrive"])
    p.add_argument("--offline", action="store_true", help="不联网查询账号配额，仅查看本机待同步状态")

    p = _add(g, "build", cmd_nb_build, "仅在本机生成清洗后的 NotebookLM 导入包（导读 + 笔记 + 转换后的资料）")
    p.add_argument("--course", "-c", help="课程名/别名/课程号（默认所有有笔记且未排除的课程）")
    p.add_argument("--term", help="学期（默认当前学期）")
    p.add_argument("--granularity", choices=["auto", "lecture", "week", "stage", "course"], help="信源粒度（默认 auto）")
    p.add_argument("--out", "-o", default=".lw-scratch/notebooklm", help="导出目录（默认 .lw-scratch/notebooklm）")

    p = _add(g, "sync", cmd_nb_sync, "将清洗后的课程导读、笔记与资料增量同步到云端 NotebookLM / Google Drive")
    p.add_argument("--course", "-c", help="课程名/别名/课程号（默认所有有笔记且未排除的课程）")
    p.add_argument("--term", help="学期（默认当前学期）")
    p.add_argument("--backend", default="web", choices=["web", "gdrive"], help="同步后端（默认 web）")
    p.add_argument("--granularity", choices=["auto", "lecture", "week", "stage", "course"], help="信源粒度（默认 auto：付费版逐课时上传，免费版超限时自动合并）")
    p.add_argument("--dry-run", action="store_true", help="只预览新增/更新/移除计划，不实际上传")

    p = _add(g, "logout", cmd_nb_logout, "清除本机保存的 NotebookLM 会话或 Google Drive OAuth 令牌")
    p.add_argument("--backend", default="web", choices=["web", "gdrive"])
    p.add_argument("--forget-client", action="store_true", help="gdrive 后端同时删除保存的 OAuth 客户端配置")


def cmd_nb_login(args):
    from . import notebooklm as NB

    log = _progress_log(args)
    try:
        if args.backend == "web":
            res = NB.web_login(browser=args.browser, timeout_s=args.timeout, log=log)
            msg = f"NotebookLM 登录成功：{res.get('email') or '已连接'} — {res['tier_label']}"
        else:
            cs = Path(args.client_secrets) if args.client_secrets else None
            res = NB.gdrive_login(client_secrets_path=cs, timeout_s=args.timeout, log=log)
            msg = f"Google Drive OAuth 授权成功（范围：{res['scope']}）"
    except NB.NotebookLMIntegrationError as e:
        raise UserError(str(e))
    if _is_json(args):
        ui.emit_json(res)
        return
    ui.ok(msg)


def cmd_nb_logout(args):
    from . import notebooklm as NB

    if args.backend == "web":
        removed = NB.web_logout()
        msg = "已清除 NotebookLM 本地登录态" if removed else "本地无已保存的 NotebookLM 登录态"
    else:
        removed = NB.gdrive_logout(forget_client=args.forget_client)
        msg = "已清除 Google Drive OAuth 令牌" if removed else "本地无已保存的 Google Drive 令牌"
    if _is_json(args):
        ui.emit_json({"ok": True, "removed": removed})
        return
    (ui.ok if removed else ui.info)(msg)


def cmd_nb_status(args):
    from . import notebooklm as NB
    from .consent import allowed

    kb = _kb()
    jmode = _is_json(args)
    try:
        service = "notebooklm" if args.backend == "web" else "gdrive"
        has_consent = allowed(kb, service, NB.CONSENT_SCOPES)
        with ui.status("正在检查 NotebookLM 登录态与课程同步差异…", json_mode=jmode) as st:
            if args.backend == "web":
                acct = NB.web_account_status(verify_online=not args.offline)
                src_limit = acct.get("source_limit")
            else:
                acct = NB.gdrive_account_status()
                src_limit = None

            courses = NB.select_nb_courses(kb, course_query=args.course, term=args.term)
            course_diffs = []
            for idx, c in enumerate(courses, 1):
                st.update(f"正在比对课程差异（{idx}/{len(courses)}）：{c['name']}…")
                bundle = NB.build_course_bundle(kb, c, source_limit=src_limit, sync_vault=True)
                course_diffs.append(NB.local_diff_summary(kb, bundle, args.backend))
    except NB.NotebookLMIntegrationError as e:
        kb.close()
        raise UserError(str(e))
    kb.close()

    data = {"backend": args.backend, "consent": has_consent, "account": acct, "courses": course_diffs}
    if jmode:
        ui.emit_json(data)
        return

    kv_pairs = []
    if args.backend == "web":
        login_txt = f"✓ 已登录 {acct.get('email') or ''}".strip() if acct["logged_in"] else "✗ 未登录"
        kv_pairs.append(("后端", "web（notebooklm-py）"))
        kv_pairs.append(("登录态", ui.badge(login_txt, "green" if acct["logged_in"] else "yellow")))
        tier_txt = acct["tier_label"] + (
            f"（已有笔记本 {acct['notebook_count']}/{acct['notebook_limit'] or '?'}）"
            if acct.get("notebook_count") is not None else ""
        )
        kv_pairs.append(("账号配额", ui.badge(tier_txt, "cyan" if acct.get("online_ok") else "yellow")))
        if acct.get("error"):
            kv_pairs.append(("连接提示", ui.badge(acct["error"], "yellow")))
    else:
        kv_pairs.append(("后端", "gdrive（官方 OAuth drive.file）"))
        kv_pairs.append(("登录态", ui.badge("✓ 已授权", "green") if acct["logged_in"] else ui.badge("✗ 未登录", "yellow")))
        kv_pairs.append(("客户端配置", ui.badge("已保存", "green") if acct["has_client_config"] else ui.badge("未配置", "yellow")))
    kv_pairs.append((
        f"云端授权（{service}）",
        ui.badge("✓ 已授权", "green")
        if has_consent
        else ui.badge(f"未授权（需运行 lw consent grant {service} --scopes notes,materials,learning）", "yellow"),
    ))
    ui.print_kv("NotebookLM 同步状态", kv_pairs)

    t_rows = []
    warn_items = []
    tot_add = tot_upd = tot_rm = 0
    for d in course_diffs:
        n_add, n_upd, n_rm = len(d["to_add"]), len(d["to_update"]), len(d["to_remove_stale"])
        tot_add += n_add
        tot_upd += n_upd
        tot_rm += n_rm
        nb_cell = ui.badge(f"{d['notebook_id'][:8]}…", "cyan") if d.get("notebook_id") else ui.badge("未创建", "dim")
        t_rows.append([
            d["course"],
            d["granularity"],
            d["total_sources"],
            d["unchanged"],
            ui.badge(f"+{n_add}", "green") if n_add else ui.badge("0", "dim"),
            ui.badge(f"~{n_upd}", "yellow") if n_upd else ui.badge("0", "dim"),
            ui.badge(f"-{n_rm}", "red") if n_rm else ui.badge("0", "dim"),
            nb_cell,
        ])
        for w in d["warnings"]:
            warn_items.append(f"{d['course']}：{w}")
    ui.print_table(
        "课程待同步差异",
        [
            {"header": "课程", "style": "bold"},
            "粒度",
            {"header": "总信源", "justify": "right"},
            {"header": "已同步", "justify": "right"},
            {"header": "待新增", "justify": "right"},
            {"header": "待更新", "justify": "right"},
            {"header": "待清理", "justify": "right"},
            "远端笔记本",
        ],
        t_rows,
        caption=f"共 {len(course_diffs)} 门课：待新增 {tot_add}，待更新 {tot_upd}，待清理 {tot_rm}" if course_diffs else None,
        empty_msg="当前没有待同步课程（需至少有 1 篇已保存笔记且未标记 --no-nb）",
    )
    for w in warn_items:
        ui.warn(w)


def cmd_nb_build(args):
    from . import notebooklm as NB

    kb = _kb()
    jmode = _is_json(args)
    out_root = Path(args.out).expanduser()
    built = []
    warn_items = []
    try:
        courses = NB.select_nb_courses(kb, course_query=args.course, term=args.term)
        if not courses:
            kb.close()
            if jmode:
                ui.emit_json({"built": []})
            else:
                ui.info("没有符合条件的课程（先为课程保存至少一篇笔记）")
            return 0
        with ui.make_progress("生成 NotebookLM 本地导入包", total=len(courses), json_mode=jmode) as prog:
            for c in courses:
                prog.set_detail(c["name"])
                bundle = NB.build_course_bundle(kb, c, granularity=args.granularity, source_limit=None, sync_vault=True)
                cdir = NB.export_bundle_to_dir(bundle, out_root)
                built.append({
                    "course": bundle.course_name,
                    "dir": str(cdir.resolve()),
                    "granularity": bundle.granularity,
                    "sources": len(bundle.items),
                    "notes": bundle.note_count,
                    "materials": bundle.material_count,
                    "warnings": bundle.warnings,
                })
                for w in bundle.warnings:
                    warn_items.append(f"{bundle.course_name}：{w}")
                prog.advance(1)
    except NB.NotebookLMIntegrationError as e:
        kb.close()
        raise UserError(str(e))
    kb.close()
    if jmode:
        ui.emit_json({"built": built})
        return
    ui.print_table(
        "NotebookLM 本地导入包已生成",
        [
            {"header": "课程", "style": "bold"},
            "粒度",
            {"header": "信源", "justify": "right"},
            {"header": "笔记", "justify": "right"},
            {"header": "资料", "justify": "right"},
            "输出目录",
        ],
        [[b["course"], b["granularity"], b["sources"], b["notes"], b["materials"], b["dir"]] for b in built],
    )
    for w in warn_items:
        ui.warn(w)


def cmd_nb_sync(args):
    from . import notebooklm as NB
    from .consent import ConsentRequired

    kb = _kb()
    jmode = _is_json(args)
    interactive = ui.is_interactive(sys.stderr if jmode else sys.stdout)
    try:
        with ui.make_progress("同步到 NotebookLM", total=None, json_mode=jmode) as prog:
            course_tasks: dict[str, int] = {}
            plain_log = _progress_log(args)

            def _sync_log(msg: str) -> None:
                if interactive:
                    if "✗" in msg or "限速" in msg or "创建笔记本" in msg:
                        prog.log(msg, style="red" if "✗" in msg else "yellow" if "限速" in msg else "cyan")
                else:
                    plain_log(msg)

            def _on_event(ev: dict) -> None:
                etype = ev.get("type")
                if etype == "connect":
                    prog.update(description=ev.get("message") or "正在连接 NotebookLM…", total=None, detail="")
                elif etype == "account":
                    prog.update(description="已连接 NotebookLM", detail=ev.get("tier_label") or "")
                elif etype == "course_start":
                    cname = ev.get("course") or ""
                    prog.update(
                        description=f"准备课程 ({ev.get('index')}/{ev.get('total')})",
                        detail=cname,
                        total=None,
                    )
                elif etype == "course_plan":
                    cname = ev.get("course") or ""
                    tot = int(ev.get("to_upload") or 0)
                    if tot > 0:
                        tid = prog.add_task(f"[{cname}]", total=tot, detail=f"待同步 {tot} 项")
                        course_tasks[cname] = tid
                    else:
                        prog.update(description=f"[{cname}] 已是最新", detail=f"未变 {ev.get('unchanged', 0)}")
                elif etype == "item_start":
                    cname = ev.get("course") or ""
                    tid = course_tasks.get(cname)
                    prog.update(
                        task_id=tid,
                        description=f"[{cname}]",
                        detail=f"{ev.get('verb', '上传')}：{ev.get('title', '')}",
                    )
                elif etype == "item_retry":
                    cname = ev.get("course") or ""
                    tid = course_tasks.get(cname)
                    prog.update(task_id=tid, detail=f"限速等待重试：{ev.get('title', '')}")
                elif etype in ("item_done", "item_error"):
                    cname = ev.get("course") or ""
                    tid = course_tasks.get(cname)
                    prog.advance(1, task_id=tid)

            res = NB.sync_courses(
                kb,
                course_query=args.course,
                term=args.term,
                backend=args.backend,
                granularity=args.granularity,
                dry_run=args.dry_run,
                log=_sync_log,
                on_event=_on_event,
            )
    except (NB.NotebookLMIntegrationError, ConsentRequired) as e:
        kb.close()
        raise UserError(str(e))
    except Exception as e:  # noqa: BLE001
        kb.close()
        detail = str(e).strip() or type(e).__name__
        raise UserError(f"NotebookLM 同步失败：{detail}")
    kb.close()

    if jmode:
        ui.emit_json(res)
        return 1 if res.get("any_failed") else 0

    courses = res.get("courses") or []
    if not courses:
        ui.info("没有需要同步的课程（当前学期无已保存笔记，或均已标记 --no-nb）")
        return 0
    if res.get("account_tier"):
        ui.info(f"账号配额：{res['account_tier']}")

    title = "NotebookLM 同步预览（dry-run）" if args.dry_run else "NotebookLM 同步汇总"
    t_rows = []
    failed_all = []
    warn_all = []
    tot_add = tot_upd = tot_unc = tot_rm = tot_fail = 0
    for c in courses:
        n_add = len(c.get("added") or [])
        n_upd = len(c.get("updated") or [])
        n_unc = int(c.get("unchanged") or 0)
        n_rm = len(c.get("removed_stale") or [])
        failed_list = c.get("failed") or []
        n_fail = len(failed_list)
        tot_add += n_add
        tot_upd += n_upd
        tot_unc += n_unc
        tot_rm += n_rm
        tot_fail += n_fail
        loc = c.get("notebook_url") or c.get("folder_url") or c.get("notebook_title") or "-"
        if c.get("preserved_manual_sources"):
            loc = f"{loc}（保留手动信源 {c['preserved_manual_sources']}）"
        t_rows.append([
            c["course"],
            c["granularity"],
            ui.badge(f"+{n_add}", "green") if n_add else ui.badge("0", "dim"),
            ui.badge(f"~{n_upd}", "yellow") if n_upd else ui.badge("0", "dim"),
            n_unc,
            ui.badge(f"-{n_rm}", "magenta") if n_rm else ui.badge("0", "dim"),
            ui.badge(str(n_fail), "red") if n_fail else ui.badge("0", "dim"),
            loc,
        ])
        for f_item in failed_list:
            failed_all.append(f"{c['course']} / {f_item['title']} —— {f_item['error']}")
        for w in c.get("warnings") or []:
            warn_all.append(f"{c['course']}：{w}")

    ui.print_table(
        title,
        [
            {"header": "课程", "style": "bold"},
            "粒度",
            {"header": "新增", "justify": "right"},
            {"header": "更新", "justify": "right"},
            {"header": "未变", "justify": "right"},
            {"header": "清理", "justify": "right"},
            {"header": "失败", "justify": "right"},
            "远端笔记本 / 链接",
        ],
        t_rows,
        caption=f"合计 {len(courses)} 门课：新增 {tot_add}，更新 {tot_upd}，跳过未改 {tot_unc}，清理 {tot_rm}" + (f"，失败 {tot_fail}" if tot_fail else ""),
    )
    for f_msg in failed_all:
        ui.err(f"失败信源：{f_msg}", stderr=False)
    for w_msg in warn_all:
        ui.warn(w_msg)
    return 1 if res.get("any_failed") else 0


# =====================================================================  doctor / update / skill
@spec
def spec_doctor(sub):
    _add(sub, "doctor", cmd_doctor, "检查运行环境、登录、知识库、笔记目录、授权与版本更新（AI 每次开始工作前先运行）")
    p = _add(sub, "update", cmd_update, "检查并一键更新 LectureWeaver 本体与核心协议库（nwafu-cas、notebooklm-py）")
    p.add_argument("--check", action="store_true", help="仅检查是否有新版本，不执行更新")
    p.add_argument("--only", choices=["lw", "deps"], help="只更新本体（lw）或只更新依赖（deps）")
    p.add_argument("--yes", "-y", action="store_true", help="直接执行更新")
    g = sub.add_parser("skill", help="安装 lecture-weaver Skill 到 AI 工具").add_subparsers(metavar="<子命令>")
    p = _add(g, "install", cmd_skill_install, "把 Skill 安装到 Claude Code / Codex / Antigravity (agy) / oh-my-pi 的 skills 目录（优先链接，Windows 无权限时复制）")
    p.add_argument("--target", action="append", choices=list(SKILL_DIRS), help="默认 claude、codex 和 agy")


def cmd_update(args):
    from . import updater as U

    jmode = _is_json(args)
    if args.check:
        with ui.status("正在检查 LectureWeaver 与依赖更新…", json_mode=jmode):
            rep = U.check_updates(timeout=6.0)
        if jmode:
            ui.emit_json(rep)
            return 0
        lw_r = rep["lectureweaver"]
        t_rows = [[
            f"LectureWeaver（{lw_r['mode']}）",
            ui.badge("可更新", "yellow") if lw_r.get("update_available") else ui.badge("✓ 最新", "green"),
            lw_r["summary"] + (" [本地有未提交改动]" if lw_r.get("dirty") else ""),
        ]]
        for d in rep["dependencies"]:
            if d["checked"]:
                st_b = ui.badge("可升级", "yellow") if d["update_available"] else ui.badge("✓ 最新", "green")
                detail = f"{d['installed']} -> {d['latest']}" if d["update_available"] else f"{d['installed']}"
            else:
                st_b = ui.badge("检查失败", "red")
                detail = f"当前 {d['installed'] or '未安装'}（{d['error']}）"
            t_rows.append([d["package"], st_b, detail])
        ui.print_table("组件版本检查", [{"header": "组件", "style": "bold"}, "状态", "说明"], t_rows)
        if rep["any_update"]:
            ui.info("运行 `lw update` 可一键拉取并升级。")
        else:
            ui.ok("全部组件均为最新。")
        return 0

    try:
        with ui.status("正在更新 LectureWeaver 与依赖…", json_mode=jmode) as st:
            def _u_log(msg: str) -> None:
                if ui.is_interactive(sys.stderr if jmode else sys.stdout):
                    st.update(msg)
                else:
                    _progress_log(args)(msg)

            res = U.run_update(only=args.only, log=_u_log)
    except U.UpdateError as e:
        raise UserError(str(e))
    if jmode:
        ui.emit_json(res)
        return
    if res["actions"]:
        for a in res["actions"]:
            ui.ok(a)
    else:
        ui.info("无需更新")
    for w in res["warnings"]:
        ui.warn(w)


def cmd_doctor(args):
    import shutil as sh

    from .asr import whisper_available
    from .config import MachineConfig, find_soffice
    from .secrets import has_secret
    from .session import password_account

    jmode = _is_json(args)
    cfg = MachineConfig.load()
    checks = []

    def add(name, ok, detail, fix=""):
        checks.append({"name": name, "ok": ok, "detail": detail, "fix": fix})

    with ui.status("正在检查运行环境、登录态与组件版本…", json_mode=jmode):
        from .media import ffmpeg_install_hint

        ff_fix = ffmpeg_install_hint()
        add("ffmpeg", bool(sh.which(cfg.ffmpeg_bin)), sh.which(cfg.ffmpeg_bin) or "未安装", ff_fix)
        ok, info = whisper_available()
        add("本地语音识别（可选）", ok, info, "安装 whisper.cpp（README 中有各系统的方法），模型放到 ~/.cache/whisper/ggml-large-v3-turbo-q5_0.bin")
        from . import ocr as O

        try:
            if O.backend() == "vision":
                O.ocr_binary()
            add("本地 OCR", O.backend() != "none", O.backend_description(), O.install_hint())
        except Exception as e:  # noqa: BLE001
            add("本地 OCR", False, str(e), O.install_hint())
        soffice = find_soffice(cfg)
        add("PPTX 转 PDF（可选）", bool(soffice), soffice or "未安装 LibreOffice（PPTX 同步 NotebookLM 时回退文字版）", "安装 LibreOffice 可保留幻灯片排版与图示")
        add("知识库", True, str(cfg.kb_path))
        add("笔记目录", bool(cfg.notes_dir), cfg.notes_dir or "未设置", "lw init --notes <Obsidian Vault 中的文件夹>")
        from .secrets import backend_name

        add("学号与密码", bool(cfg.username and has_secret(password_account(cfg.username))), f"{cfg.username or '未登录'}（密码存放：{backend_name()}）", "lw auth login --gui")
        import nwafu_cas

        add("统一身份认证库", True, f"nwafu-cas {nwafu_cas.__version__}（学校页面是否改版：nwafu-cas doctor）", "")
        from .secrets import SessionStore

        has_session = bool(SessionStore().load().get("ylb"))
        add("云课堂会话", has_session, "已保存（实际可用性见 lw auth status）" if has_session else "无", "lw auth login --gui")
        kb = _kb()
        from .consent import allowed

        add("AI 工具读取资料的授权", allowed(kb, "harness", ["transcripts", "screenshots"]), "已授权" if allowed(kb, "harness", ["transcripts", "screenshots"]) else "未授权",
            "先向用户说明并征得同意，再 lw consent grant harness --scopes transcripts,screenshots,materials,notes,learning")
        from . import notebooklm as NB

        nb_web = NB.web_account_status(verify_online=False)
        nb_gd = NB.gdrive_account_status(include_scope=False)
        nb_consent = allowed(kb, "notebooklm", NB.CONSENT_SCOPES) or allowed(kb, "gdrive", NB.CONSENT_SCOPES)
        nb_logged = nb_web["logged_in"] or nb_gd["logged_in"]
        nb_parts = []
        if nb_web["logged_in"]:
            nb_parts.append(f"web 会话已保存（{nb_web.get('email') or '详见 lw nb status'}）")
        if nb_gd["logged_in"]:
            nb_parts.append("gdrive OAuth 已授权")
        if not nb_parts:
            nb_parts.append("未登录（按需启用）")
        nb_parts.append("云端发送已授权" if nb_consent else "云端发送未授权")
        add("NotebookLM 同步（可选）", nb_logged, "；".join(nb_parts), "需要使用时运行 lw nb login")
        n_lect = kb.q1("SELECT COUNT(*) AS n FROM lectures")["n"]
        add("课时数据", n_lect > 0, f"{n_lect} 个课时", "lw sync")
        kb.close()

        from . import updater as U

        upd = U.check_updates(timeout=3.0)
        upd_msgs = []
        if upd["lectureweaver"]["update_available"]:
            upd_msgs.append(f"LectureWeaver：{upd['lectureweaver']['summary']}")
        for d in upd["dependencies"]:
            if d["update_available"]:
                upd_msgs.append(f"{d['package']} {d['installed']} -> {d['latest']}")
        if upd_msgs:
            add("版本与依赖更新", False, "；".join(upd_msgs), "运行 lw update 一键升级")
        else:
            lw_sum = upd["lectureweaver"]["summary"]
            deps_sum = "，".join(f"{d['package']} {d['installed']}" for d in upd["dependencies"])
            add("版本与依赖更新", True, f"本体 {lw_sum}；{deps_sum}", "")

    if jmode:
        ui.emit_json(checks)
        return
    t_rows = []
    n_ok = sum(1 for c in checks if c["ok"])
    for c in checks:
        st_b = ui.badge("✓", "bold green") if c["ok"] else ui.badge("✗", "bold yellow")
        t_rows.append([st_b, c["name"], c["detail"], "" if c["ok"] else (c["fix"] or "")])
    ui.print_table(
        "LectureWeaver 环境诊断",
        ["", {"header": "检查项", "style": "bold"}, "状态详情", "建议操作"],
        t_rows,
        caption=f"通过 {n_ok}/{len(checks)} 项" + (f"（{len(checks) - n_ok} 项需关注或按需启用）" if n_ok < len(checks) else "，环境就绪"),
    )


SKILL_DIRS = {"claude": ".claude/skills", "codex": ".codex/skills", "agy": ".gemini/config/skills", "omp": ".omp/agent/skills"}


def cmd_skill_install(args):
    src = Path(__file__).resolve().parents[2] / "skill" / "lecture-weaver"
    if not src.exists():
        raise UserError(f"找不到 Skill 目录 {src}")
    targets = args.target or ["claude", "codex", "agy"]
    done = []
    t_rows = []
    for t in targets:
        base = Path.home() / SKILL_DIRS[t]
        base.mkdir(parents=True, exist_ok=True)
        dst = base / "lecture-weaver"
        if dst.is_symlink() or dst.exists():
            if dst.is_symlink() and dst.resolve() == src:
                done.append(f"{dst}（链接）")
                t_rows.append([t, ui.badge("链接（已是最新）", "green"), str(dst)])
                continue
            if (dst / ".lw-copy").exists():  # our own earlier copy: refresh it
                import shutil as _sh

                _sh.rmtree(dst)
            else:
                raise UserError(f"{dst} 已存在且不是本项目安装的，请手动处理")
        try:
            dst.symlink_to(src, target_is_directory=True)
            done.append(f"{dst}（链接）")
            t_rows.append([t, ui.badge("✓ 符号链接", "green"), str(dst)])
        except OSError:
            # Windows without admin/Developer Mode cannot create symlinks.
            import shutil as _sh

            _sh.copytree(src, dst)
            (dst / ".lw-copy").write_text("copied by lw skill install; re-run after updating the project\n", encoding="utf-8")
            done.append(f"{dst}（复制；更新项目后请重新运行 lw skill install）")
            t_rows.append([t, ui.badge("✓ 复制", "cyan"), str(dst)])
    if _is_json(args):
        ui.emit_json(done)
        return
    ui.print_table("Skill 安装结果", [{"header": "目标", "style": "bold"}, "方式", "路径"], t_rows)
