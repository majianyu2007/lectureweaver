"""Centralized CLI UI, CJK-aware tables, status panels, and progress displays.

Built on ``rich`` with strict stream hygiene:
- Interactive TTY: colored semantic badges, CJK-aligned Rich tables, panels,
  transient spinners, and live progress bars.
- Non-TTY / piped / ``NO_COLOR`` / ``--no-color`` / ``LW_PLAIN=1``:
  zero ANSI escape codes, zero ``\\r`` spinner noise, readable plain output.
- ``--json`` mode: stdout stays 100% pure JSON; progress/status routes to
  stderr (and stays quiet when stderr is non-interactive unless logged).
"""

from __future__ import annotations

import json
import os
import sys
from contextlib import contextmanager
from typing import Any, Iterator, Sequence, TextIO

from rich import box
from rich.console import Console, RenderableType
from rich.panel import Panel
from rich.progress import (
    BarColumn,
    MofNCompleteColumn,
    Progress,
    SpinnerColumn,
    TaskID,
    TaskProgressColumn,
    TextColumn,
    TimeElapsedColumn,
)
from rich.table import Table
from rich.text import Text

_no_color_flag: bool = False


def _plain_env() -> bool:
    return os.environ.get("LW_PLAIN", "").strip().lower() in ("1", "true", "yes")


def is_interactive(stream: TextIO | None = None) -> bool:
    """Return True when ``stream`` (default stdout) is a real interactive TTY."""
    if _plain_env():
        return False
    if os.environ.get("TERM", "").strip().lower() == "dumb":
        return False
    target = sys.stdout if stream is None else stream
    try:
        return bool(target is not None and target.isatty())
    except Exception:  # noqa: BLE001
        return False


def use_color(stream: TextIO | None = None) -> bool:
    """Return True when ANSI colors should be emitted for ``stream``."""
    if _no_color_flag or _plain_env():
        return False
    if os.environ.get("NO_COLOR"):
        return False
    force = os.environ.get("FORCE_COLOR", "").strip().lower()
    if force and force not in ("0", "false", "no"):
        return True
    return is_interactive(stream)


def _build_console(*, stderr: bool = False) -> Console:
    target = sys.stderr if stderr else sys.stdout
    colored = use_color(target)
    interactive = is_interactive(target)
    if colored:
        dumb = os.environ.get("TERM", "").strip().lower() == "dumb"
        return Console(
            stderr=stderr,
            force_terminal=True if not interactive else None,
            color_system="standard" if (dumb or not interactive) else "auto",
            highlight=False,
            soft_wrap=not interactive,
        )
    return Console(
        stderr=stderr,
        no_color=True,
        force_terminal=False,
        highlight=False,
        soft_wrap=True,
        width=200,
    )


out_console: Console = _build_console(stderr=False)
err_console: Console = _build_console(stderr=True)


def configure(no_color: bool = False) -> None:
    """Apply global color/TTY settings and refresh module consoles."""
    global _no_color_flag, out_console, err_console
    _no_color_flag = bool(no_color)
    out_console = _build_console(stderr=False)
    err_console = _build_console(stderr=True)


def get_console(*, stderr: bool = False) -> Console:
    """Return a Console configured for the current stream, TTY, and env state."""
    return _build_console(stderr=stderr)


# ---------------------------------------------------------------- formatting
def fmt_bytes(n: int | float | None) -> str:
    """Format byte counts cleanly (e.g. ``12.4 MB``)."""
    val = float(n or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if abs(val) < 1024 or unit == "GB":
            return f"{val:.1f} {unit}" if unit != "B" else f"{int(val)} B"
        val /= 1024
    return f"{val:.1f} TB"


def badge(label: str, style: str = "cyan") -> Text:
    """Build a styled ``rich.text.Text`` fragment safe against markup chars."""
    return Text(str(label), style=style)


def _cell(value: Any) -> RenderableType:
    if isinstance(value, Text):
        return value
    if value is None:
        return Text("-", style="dim")
    if isinstance(value, (int, float)):
        return Text(str(value))
    if isinstance(value, str):
        return Text(value)
    return value


def emit_json(data: Any) -> None:
    """Write pure UTF-8 JSON to stdout."""
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


# ---------------------------------------------------------------- semantic messages
def _print_semantic(icon: str, icon_style: str, msg: str, *, stderr: bool = False, msg_style: str = "") -> None:
    c = get_console(stderr=stderr)
    t = Text()
    t.append(f"{icon} ", style=icon_style)
    t.append(str(msg), style=msg_style)
    c.print(t)


def ok(msg: str, *, stderr: bool = False) -> None:
    _print_semantic("✓", "bold green", msg, stderr=stderr)


def info(msg: str, *, stderr: bool = False) -> None:
    _print_semantic("•", "bold cyan", msg, stderr=stderr)


def warn(msg: str, *, stderr: bool = False) -> None:
    _print_semantic("!", "bold yellow", msg, stderr=stderr)


def err(msg: str, *, stderr: bool = True) -> None:
    _print_semantic("✗", "bold red", msg, stderr=stderr)


# ---------------------------------------------------------------- structured views
def print_table(
    title: str | None,
    columns: Sequence[str | dict[str, Any]],
    rows: Sequence[Sequence[Any]],
    *,
    caption: str | None = None,
    stderr: bool = False,
    show_header: bool = True,
    empty_msg: str | None = None,
) -> None:
    """Render a CJK-aligned table (Rich box in TTY, clean plain table when piped)."""
    if not rows:
        if empty_msg:
            info(empty_msg, stderr=stderr)
        return
    c = get_console(stderr=stderr)
    colored = use_color(sys.stderr if stderr else sys.stdout)
    table = Table(
        title=Text(title, style="bold") if title else None,
        title_justify="left",
        caption=Text(caption, style="dim") if caption else None,
        caption_justify="left",
        box=box.SIMPLE_HEAVY if colored else box.SIMPLE,
        show_header=show_header,
        header_style="bold cyan" if colored else "",
        show_edge=False,
        pad_edge=False,
        expand=False,
    )
    for col in columns:
        if isinstance(col, str):
            table.add_column(col, overflow="fold")
        else:
            spec = dict(col)
            header = spec.pop("header", "")
            spec.setdefault("overflow", "fold")
            table.add_column(header, **spec)
    for row in rows:
        table.add_row(*(_cell(v) for v in row))
    c.print(table)


def print_panel(
    title: str | None,
    body: str | RenderableType,
    *,
    style: str = "cyan",
    subtitle: str | None = None,
    stderr: bool = False,
) -> None:
    """Render a bordered panel in TTY, or clean unboxed text when piped."""
    c = get_console(stderr=stderr)
    target = sys.stderr if stderr else sys.stdout
    if use_color(target):
        renderable = Text(body) if isinstance(body, str) else body
        panel = Panel(
            renderable,
            title=Text(title, style=f"bold {style}") if title else None,
            title_align="left",
            subtitle=Text(subtitle, style="dim") if subtitle else None,
            subtitle_align="right",
            border_style=style,
            box=box.ROUNDED,
            expand=False,
            padding=(0, 1),
        )
        c.print(panel)
        return
    if title:
        c.print(Text(f"{title}："))
    if isinstance(body, str):
        for ln in body.splitlines():
            c.print(Text(f"  {ln}" if title else ln))
    else:
        c.print(body)
    if subtitle:
        c.print(Text(subtitle))


def print_kv(
    title: str | None,
    pairs: Sequence[tuple[str, Any]],
    *,
    style: str = "cyan",
    stderr: bool = False,
) -> None:
    """Render an aligned key-value summary (panel in TTY, plain lines when piped)."""
    target = sys.stderr if stderr else sys.stdout
    c = get_console(stderr=stderr)
    if use_color(target):
        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="bold dim", no_wrap=True)
        grid.add_column(overflow="fold")
        for k, v in pairs:
            grid.add_row(str(k), _cell(v))
        print_panel(title, grid, style=style, stderr=stderr)
        return
    if title:
        c.print(Text(title))
    for k, v in pairs:
        val_txt = v.plain if isinstance(v, Text) else str(v)
        c.print(Text(f"{k}：{val_txt}"))


# ---------------------------------------------------------------- live status & progress
class StatusHandle:
    """Handle yielded by :func:`status` for updating live spinner messages."""

    def __init__(self, rich_status: Any | None = None, *, stream: TextIO | None = None, quiet: bool = False):
        self._rich_status = rich_status
        self._stream = stream
        self._quiet = quiet

    def update(self, msg: str) -> None:
        if self._rich_status is not None:
            self._rich_status.update(Text(msg, style="cyan"))
        elif not self._quiet and self._stream is not None:
            print(msg, file=self._stream, flush=True)


@contextmanager
def status(msg: str, *, json_mode: bool = False, verbose_plain: bool = False) -> Iterator[StatusHandle]:
    """Transient spinner in interactive TTY; quiet/clean in non-TTY and ``--json``."""
    target = sys.stderr if json_mode else sys.stdout
    if is_interactive(target):
        c = get_console(stderr=json_mode)
        with c.status(Text(msg, style="cyan"), spinner="dots") as st:
            yield StatusHandle(st)
        return
    stream = sys.stderr if json_mode else sys.stdout
    if verbose_plain:
        print(msg, file=stream, flush=True)
        yield StatusHandle(None, stream=stream, quiet=False)
    else:
        yield StatusHandle(None, stream=stream, quiet=True)


class ProgressTracker:
    """Unified progress tracker: Rich live bar in TTY, clean line logs when piped."""

    def __init__(
        self,
        description: str = "",
        total: int | float | None = None,
        *,
        json_mode: bool = False,
        transient: bool = True,
    ) -> None:
        self._description = description
        self._initial_total = total
        self._json_mode = bool(json_mode)
        self._transient = transient
        self._stream: TextIO = sys.stderr if self._json_mode else sys.stdout
        self._interactive: bool = is_interactive(self._stream)
        self._progress: Progress | None = None
        self._default_task: TaskID | int | None = None
        self._plain_tasks: dict[int, dict[str, Any]] = {}
        self._next_plain_id: int = 0

    def __enter__(self) -> ProgressTracker:
        if self._interactive:
            c = get_console(stderr=self._json_mode)
            cols = [
                SpinnerColumn(),
                TextColumn("[bold cyan]{task.description}"),
                BarColumn(bar_width=28),
                MofNCompleteColumn(),
                TaskProgressColumn(),
                TimeElapsedColumn(),
                TextColumn("[dim]{task.fields[detail]}"),
            ]
            self._progress = Progress(*cols, console=c, transient=self._transient)
            self._progress.start()
            if self._description or self._initial_total is not None:
                self._default_task = self.add_task(self._description or "处理中", total=self._initial_total)
        else:
            if self._description or self._initial_total is not None:
                self._default_task = self.add_task(self._description or "处理中", total=self._initial_total)
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if self._progress is not None:
            self._progress.stop()
            self._progress = None

    def add_task(self, description: str, total: int | float | None = None, *, detail: str = "") -> int:
        if self._progress is not None:
            tid = self._progress.add_task(description, total=total, detail=detail)
            if self._default_task is None:
                self._default_task = tid
            return int(tid)
        tid = self._next_plain_id
        self._next_plain_id += 1
        self._plain_tasks[tid] = {"description": description, "total": total, "completed": 0, "detail": detail}
        if self._default_task is None:
            self._default_task = tid
        return tid

    def update(
        self,
        task_id: int | None = None,
        *,
        advance: int | float = 0,
        completed: int | float | None = None,
        total: int | float | None = None,
        description: str | None = None,
        detail: str | None = None,
        emit_plain: bool = False,
    ) -> None:
        tid = self._default_task if task_id is None else task_id
        if tid is None:
            tid = self.add_task(description or "处理中", total=total, detail=detail or "")
        if self._progress is not None:
            kwargs: dict[str, Any] = {}
            if advance:
                kwargs["advance"] = advance
            if completed is not None:
                kwargs["completed"] = completed
            if total is not None:
                kwargs["total"] = total
            if description is not None:
                kwargs["description"] = description
            if detail is not None:
                kwargs["detail"] = detail
            if kwargs:
                self._progress.update(TaskID(int(tid)), **kwargs)
            return
        st = self._plain_tasks.setdefault(int(tid), {"description": "", "total": None, "completed": 0, "detail": ""})
        if description is not None:
            st["description"] = description
        if total is not None:
            st["total"] = total
        if completed is not None:
            st["completed"] = completed
        elif advance:
            st["completed"] += advance
        if detail is not None:
            st["detail"] = detail
        if emit_plain:
            self._write_plain_milestone(st)

    def advance(
        self,
        n: int | float = 1,
        *,
        detail: str | None = None,
        description: str | None = None,
        task_id: int | None = None,
        emit_plain: bool = False,
    ) -> None:
        self.update(task_id=task_id, advance=n, detail=detail, description=description, emit_plain=emit_plain)

    def set_detail(self, detail: str, task_id: int | None = None) -> None:
        self.update(task_id=task_id, detail=detail)

    def log(self, msg: str, *, style: str = "") -> None:
        """Print a persistent status line above the live progress bar (or plain line)."""
        if self._progress is not None:
            self._progress.console.print(Text(str(msg), style=style))
        else:
            print(str(msg), file=self._stream, flush=True)

    def _write_plain_milestone(self, st: dict[str, Any]) -> None:
        desc = st.get("description") or ""
        comp = st.get("completed") or 0
        tot = st.get("total")
        det = st.get("detail") or ""
        counter = f"[{int(comp)}/{int(tot)}]" if tot is not None else f"[{int(comp)}]"
        parts = [p for p in (counter, desc, det) if p]
        print(" ".join(parts), file=self._stream, flush=True)


def make_progress(
    description: str = "",
    total: int | float | None = None,
    *,
    json_mode: bool = False,
    transient: bool = True,
) -> ProgressTracker:
    """Create a :class:`ProgressTracker` context manager."""
    return ProgressTracker(description, total, json_mode=json_mode, transient=transient)
