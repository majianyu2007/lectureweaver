"""Tests for centralized CLI UI, CJK tables, progress displays, and JSON purity."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.cells import cell_len

from conftest import make_course, make_lecture
from lectureweaver import cli, commands, ui

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _has_ansi(text: str) -> bool:
    return bool(ANSI_RE.search(text))


# ---------------------------------------------------------------- ui primitives
def test_fmt_bytes_scales_cleanly():
    assert ui.fmt_bytes(0) == "0 B"
    assert ui.fmt_bytes(512) == "512 B"
    assert ui.fmt_bytes(2048) == "2.0 KB"
    assert ui.fmt_bytes(5 * 1024 * 1024) == "5.0 MB"


def test_color_and_no_color_env_controls(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    monkeypatch.delenv("LW_PLAIN", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    ui.configure(no_color=False)

    # Non-TTY stream: no color by default
    fake_non_tty = SimpleNamespace(isatty=lambda: False)
    fake_tty = SimpleNamespace(isatty=lambda: True)
    assert ui.is_interactive(fake_non_tty) is False
    assert ui.is_interactive(fake_tty) is True
    assert ui.use_color(fake_non_tty) is False
    assert ui.use_color(fake_tty) is True

    # TERM=dumb disables interactive mode
    monkeypatch.setenv("TERM", "dumb")
    assert ui.is_interactive(fake_tty) is False
    monkeypatch.setenv("TERM", "xterm-256color")

    # NO_COLOR disables color even on a TTY
    monkeypatch.setenv("NO_COLOR", "1")
    assert ui.use_color(fake_tty) is False

    # --no-color flag disables color even with FORCE_COLOR=1
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert ui.use_color(fake_non_tty) is True
    ui.configure(no_color=True)
    assert ui.use_color(fake_non_tty) is False
    assert ui.use_color(fake_tty) is False

    # LW_PLAIN disables both interactive mode and color
    ui.configure(no_color=False)
    monkeypatch.setenv("LW_PLAIN", "1")
    assert ui.is_interactive(fake_tty) is False
    assert ui.use_color(fake_tty) is False


def test_cjk_table_alignment_and_zero_ansi_in_non_tty(monkeypatch, capsys):
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    ui.configure(no_color=False)
    ui.print_table(
        "课程列表",
        [{"header": "课程", "style": "bold"}, {"header": "课时", "justify": "right"}, "状态"],
        [
            ["概率论与数理统计", 35, ui.badge("✓ 完成", "green")],
            ["Java语言程序设计", 39, ui.badge("! 待处理", "yellow")],
            ["数据结构", 42, ui.badge("✓ 完成", "green")],
        ],
        caption="共 3 门课",
    )
    out = capsys.readouterr().out
    assert not _has_ansi(out)
    assert "\r" not in out
    assert "概率论与数理统计" in out and "Java语言程序设计" in out and "共 3 门课" in out

    # Every data row's status icon must start at the exact same terminal cell column
    data_lines = [ln for ln in out.splitlines() if ("✓ 完成" in ln or "! 待处理" in ln)]
    assert len(data_lines) == 3
    cols = [cell_len(ln.split("✓")[0] if "✓" in ln else ln.split("!")[0]) for ln in data_lines]
    assert len(set(cols)) == 1, f"CJK columns misaligned: {cols}\n{out}"


def test_color_mode_emits_ansi_and_no_color_strips_it(monkeypatch, capsys):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("LW_PLAIN", raising=False)
    monkeypatch.setenv("FORCE_COLOR", "1")
    ui.configure(no_color=False)
    ui.ok("完成")
    colored = capsys.readouterr().out
    assert _has_ansi(colored) and "完成" in colored

    ui.configure(no_color=True)
    ui.ok("完成")
    plain = capsys.readouterr().out
    assert not _has_ansi(plain) and "✓ 完成" in plain
    ui.configure(no_color=False)


def test_progress_tracker_non_tty_and_json_mode(monkeypatch, capsys):
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    ui.configure(no_color=False)

    # Non-TTY, normal mode -> logs to stdout without ANSI or \r
    with ui.make_progress("同步测试", total=2, json_mode=False) as prog:
        prog.log("开始同步")
        prog.advance(1, detail="课程A", emit_plain=True)
        prog.advance(1, detail="课程B", emit_plain=True)
    cap = capsys.readouterr()
    assert not _has_ansi(cap.out) and "\r" not in cap.out
    assert "开始同步" in cap.out and "[1/2]" in cap.out and "课程B" in cap.out
    assert cap.err == ""

    # Non-TTY, json_mode=True -> stdout stays completely empty, logs go to stderr
    with ui.make_progress("同步测试", total=2, json_mode=True) as prog:
        prog.log("JSON模式日志")
        prog.advance(1, detail="项1", emit_plain=True)
    cap = capsys.readouterr()
    assert cap.out == ""
    assert "JSON模式日志" in cap.err and not _has_ansi(cap.err)


def test_progress_tracker_tty_mode(monkeypatch):
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("LW_PLAIN", raising=False)
    monkeypatch.setattr(ui, "is_interactive", lambda stream=None: True)
    with ui.make_progress("上传信源", total=3, json_mode=False) as prog:
        tid = prog.add_task("[数据结构]", total=2, detail="准备中")
        prog.update(task_id=tid, detail="新增：第1讲")
        prog.advance(1, task_id=tid)
        prog.log("完成一项")
        prog.advance(1, task_id=tid)


def test_status_context_manager_plain_and_json(capsys):
    with ui.status("正在检查…", json_mode=False) as st:
        st.update("第二步…")
    cap = capsys.readouterr()
    assert cap.out == "" and cap.err == ""

    with ui.status("正在检查…", json_mode=True) as st:
        st.update("第二步…")
    cap = capsys.readouterr()
    assert cap.out == "" and cap.err == ""


# ---------------------------------------------------------------- CLI global flags & errors
def test_cli_no_color_flag_and_error_formatting(monkeypatch, capsys):
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.delenv("NO_COLOR", raising=False)

    def boom(_args):
        raise cli.UserError("缺少参数")

    monkeypatch.setattr(commands, "cmd_clean", boom)
    rc = cli.main(["--no-color", "clean"])
    assert rc == 2
    cap = capsys.readouterr()
    assert "错误：缺少参数" in cap.err
    assert not _has_ansi(cap.err)
    ui.configure(no_color=False)


def test_cli_piped_subprocess_has_zero_ansi():
    env = {**os.environ}
    env.pop("FORCE_COLOR", None)
    r = subprocess.run(
        [sys.executable, "-m", "lectureweaver.cli", "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
    )
    assert r.returncode == 0
    assert not _has_ansi(r.stdout)
    assert "--no-color" in r.stdout


def test_build_parser_export_cli_hook_safe():
    # build_parser works cleanly regardless of whether export_cli exists yet
    parser = cli.build_parser()
    assert parser is not None


# ---------------------------------------------------------------- upgraded commands + JSON purity
def test_upgraded_courses_status_lectures_text_and_json(kb, capsys):
    cid = make_course(kb, name="概率论与数理统计", code="MATH201", subject="math")
    lid = make_lecture(kb, cid, date="2026-10-19")

    # courses
    assert cli.main(["courses"]) == 0
    out = capsys.readouterr().out
    assert not _has_ansi(out) and "概率论与数理统计" in out and "MATH201" in out

    assert cli.main(["courses", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert isinstance(data, list) and data[0]["name"] == "概率论与数理统计"

    # status
    assert cli.main(["status"]) == 0
    out = capsys.readouterr().out
    assert not _has_ansi(out) and "概率论与数理统计" in out and "合计" in out

    assert cli.main(["status", "--json"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert isinstance(st, list) and st[0]["lectures"] == 1

    # lectures
    assert cli.main(["lectures"]) == 0
    out = capsys.readouterr().out
    assert not _has_ansi(out) and lid in out and "素材就绪" in out

    assert cli.main(["lectures", "--json"]) == 0
    lecs = json.loads(capsys.readouterr().out)
    assert isinstance(lecs, list) and lecs[0]["id"] == lid


def test_upgraded_sync_with_progress_hook_and_json(kb, monkeypatch, capsys):
    from lectureweaver import session as S
    from lectureweaver import sync as SY

    class DummySession:
        def close(self):
            pass

    def fake_sync(kb_arg, sess, term=None, with_timetable=True, log=print, on_progress=None):
        if on_progress:
            on_progress("查询当前学期…", None, None)
            on_progress("同步云课堂录像：数据结构", 1, 2)
            on_progress("同步云课堂录像：概率论", 2, 2)
            on_progress("匹配课时与课表…", None, None)
        return SY.SyncReport(
            term="2026-2027-1",
            courses=2,
            timetable_rows=10,
            recordings=8,
            new_recordings=3,
            lectures=4,
            new_lectures=1,
            flagged=[],
            warnings=["测试提醒"],
        )

    monkeypatch.setattr(S, "Session", lambda *a, **k: DummySession())
    monkeypatch.setattr(SY, "sync", fake_sync)

    assert cli.main(["sync"]) == 0
    out = capsys.readouterr().out
    assert not _has_ansi(out) and "2026-2027-1" in out and "测试提醒" in out

    assert cli.main(["sync", "--json"]) == 0
    cap = capsys.readouterr()
    parsed = json.loads(cap.out)
    assert parsed["term"] == "2026-2027-1" and parsed["new_recordings"] == 3


def test_upgraded_process_dry_run_and_json(kb, capsys):
    cid = make_course(kb, name="数据结构", code="CS201")
    lid = make_lecture(kb, cid, date="2026-10-20")

    assert cli.main(["process", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert not _has_ansi(out) and lid in out and "数据结构" in out

    assert cli.main(["process", "--dry-run", "--json"]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert parsed == [lid]


def test_upgraded_doctor_text_and_json(kb, monkeypatch, capsys):
    from lectureweaver import updater as U

    monkeypatch.setattr(
        U,
        "check_updates",
        lambda timeout=3.0: {
            "lectureweaver": {"mode": "git", "update_available": False, "summary": "已是最新"},
            "dependencies": [{"package": "nwafu-cas", "installed": "1.0.3", "latest": "1.0.3", "checked": True, "update_available": False, "error": ""}],
            "any_update": False,
        },
    )

    assert cli.main(["doctor"]) == 0
    out = capsys.readouterr().out
    assert not _has_ansi(out) and "LectureWeaver 环境诊断" in out and "知识库" in out

    assert cli.main(["doctor", "--json"]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert isinstance(parsed, list) and any(c["name"] == "知识库" for c in parsed)


def test_upgraded_nb_status_and_nb_sync_events_and_json(kb, monkeypatch, capsys):
    from lectureweaver import notebooklm as NB

    monkeypatch.setattr(
        NB,
        "web_account_status",
        lambda verify_online=True: {
            "logged_in": True,
            "email": "student@nwafu.edu.cn",
            "online_ok": True,
            "tier_label": "付费版（Plus/Pro，单库上限 300 个信源）",
            "source_limit": 300,
            "notebook_count": 6,
            "notebook_limit": 500,
            "error": None,
        },
    )
    monkeypatch.setattr(NB, "select_nb_courses", lambda kb_arg, course_query=None, term=None: [])

    assert cli.main(["nb", "status", "--offline"]) == 0
    out = capsys.readouterr().out
    assert not _has_ansi(out) and "NotebookLM 同步状态" in out and "student@nwafu.edu.cn" in out

    assert cli.main(["nb", "status", "--offline", "--json"]) == 0
    st = json.loads(capsys.readouterr().out)
    assert st["backend"] == "web" and st["account"]["email"] == "student@nwafu.edu.cn"

    # Mock nb sync firing full on_event lifecycle
    def fake_nb_sync(kb_arg, *, course_query=None, term=None, backend="web", granularity=None, dry_run=False, log=print, on_event=None):
        if on_event:
            on_event({"type": "connect", "message": "正在连接 NotebookLM…"})
            on_event({"type": "account", "tier_label": "付费版（300）", "source_limit": 300})
            on_event({"type": "course_start", "course": "数据结构", "index": 1, "total": 1})
            on_event({"type": "course_plan", "course": "数据结构", "to_upload": 2, "unchanged": 5, "stale": 0})
            on_event({"type": "item_start", "course": "数据结构", "index": 1, "total": 2, "mode": "add", "verb": "新增", "title": "01-递归"})
            log("[数据结构] (1/2) 新增信源：01-递归")
            on_event({"type": "item_done", "course": "数据结构", "index": 1, "total": 2, "mode": "add", "title": "01-递归"})
            on_event({"type": "item_start", "course": "数据结构", "index": 2, "total": 2, "mode": "update", "verb": "更新", "title": "00-导读"})
            on_event({"type": "item_retry", "course": "数据结构", "title": "00-导读"})
            log("[数据结构] (2/2) 更新信源：00-导读")
            on_event({"type": "item_done", "course": "数据结构", "index": 2, "total": 2, "mode": "update", "title": "00-导读"})
        return {
            "backend": backend,
            "account_tier": "付费版（Plus/Pro，单库上限 300 个信源）",
            "any_failed": False,
            "courses": [
                {
                    "course": "数据结构",
                    "granularity": "lecture",
                    "added": ["01-递归"],
                    "updated": ["00-导读"],
                    "unchanged": 5,
                    "removed_stale": [],
                    "failed": [],
                    "notebook_url": "https://notebooklm.google.com/notebook/abc123",
                    "warnings": [],
                    "dry_run": dry_run,
                }
            ],
        }

    monkeypatch.setattr(NB, "sync_courses", fake_nb_sync)

    assert cli.main(["nb", "sync"]) == 0
    out = capsys.readouterr().out
    assert not _has_ansi(out) and "NotebookLM 同步汇总" in out and "数据结构" in out and "+1" in out and "~1" in out

    # --json mode: stdout must be 100% pure JSON, progress logs go to stderr
    assert cli.main(["nb", "sync", "--json"]) == 0
    cap = capsys.readouterr()
    parsed = json.loads(cap.out)
    assert parsed["courses"][0]["course"] == "数据结构"
    assert parsed["courses"][0]["added"] == ["01-递归"]
    assert "新增信源" in cap.err


def test_upgraded_backup_create_and_check_json(kb, tmp_path, capsys):
    cid = make_course(kb, name="数据库原理与应用")
    make_lecture(kb, cid)

    assert cli.main(["check"]) == 0
    out = capsys.readouterr().out
    assert not _has_ansi(out) and "知识库完整" in out

    assert cli.main(["backup", "create", "-o", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert not _has_ansi(out) and "知识库备份完成" in out

    assert cli.main(["backup", "create", "-o", str(tmp_path), "--json"]) == 0
    cap = capsys.readouterr()
    parsed = json.loads(cap.out)
    assert Path(parsed["path"]).is_file() and parsed["files"] >= 1
