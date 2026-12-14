"""Regenerate skill/lecture-weaver/references/cli.md from the argparse definitions."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from lectureweaver.cli import build_parser  # noqa: E402


def walk(p: argparse.ArgumentParser, prefix: str, out: list[str]):
    subs = [a for a in p._actions if isinstance(a, argparse._SubParsersAction)]
    if not subs:
        opts = []
        for a in p._actions:
            if a.dest in ("help", "json"):
                continue
            name = "/".join(a.option_strings) if a.option_strings else f"<{a.dest}>"
            opts.append(f"  - `{name}` {a.help or ''}")
        out.append(f"- **`{prefix}`** — {p.description or ''}")
        out += opts
        return
    for s in subs:
        for name, sp in s.choices.items():
            walk(sp, f"{prefix} {name}", out)


lines = ["# 命令参考（自动生成：python scripts/gen_cli_doc.py）", "", "所有命令支持 `--json`。", ""]
walk(build_parser(), "lw", lines)
content = "\n".join(lines) + "\n"
target = Path(__file__).resolve().parents[1] / "skill/lecture-weaver/references/cli.md"
if "--check" in sys.argv[1:]:
    current = target.read_text("utf-8") if target.is_file() else ""
    if current != content:
        print(f"OUT OF SYNC: {target} differs from argparse definitions. Run python scripts/gen_cli_doc.py", file=sys.stderr)
        sys.exit(1)
    print("OK:", len(lines), "lines")
else:
    target.write_text(content, "utf-8")
    print(len(lines), "lines")
