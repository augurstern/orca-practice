"""Command-line interface for devdoctor."""

from __future__ import annotations

import argparse
import math
import sys
import webbrowser
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from devdoctor import __version__
from devdoctor.pathenv import inspect_path
from devdoctor.render import (
    render_path_json,
    render_path_markdown,
    render_path_text,
    render_scan_json,
    render_scan_markdown,
    render_scan_text,
)
from devdoctor.scan import DEFAULT_LARGE_MB, DEFAULT_TOP, ScanError, scan_path
from devdoctor.server import create_server


def _configure_output() -> None:
    """Emit UTF-8 with LF newlines so Chinese tables survive redirected output."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace", newline="\n")
        except (AttributeError, OSError, TypeError, ValueError):
            pass


def _non_negative_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("必须是非负整数") from exc
    if parsed < 0:
        raise argparse.ArgumentTypeError("必须是非负整数")
    return parsed


def _non_negative_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("必须是有限的非负数") from exc
    if not math.isfinite(parsed) or parsed < 0:
        raise argparse.ArgumentTypeError("必须是有限的非负数")
    if not math.isfinite(parsed * 1024 * 1024):
        raise argparse.ArgumentTypeError("数值过大")
    return parsed


def _write_report(filename: str, content: str) -> None:
    path = Path(filename).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content + "\n", encoding="utf-8", newline="\n")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="devdoctor",
        description="只读的开发环境健康检查工具：扫描磁盘占用、缓存目录与 PATH 配置。",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    scan_parser = subparsers.add_parser(
        "scan",
        help="只读扫描目录大小、最大目录/文件、缓存目录和大文件",
        description="只读扫描一个目录。不会跟随符号链接或目录联接，也不会修改任何被扫描内容。",
    )
    scan_parser.add_argument("path", nargs="?", default=".", help="要扫描的目录（默认：.）")
    scan_parser.add_argument(
        "--top",
        type=_non_negative_int,
        default=DEFAULT_TOP,
        metavar="N",
        help=f"显示最大的 N 个目录和文件（默认：{DEFAULT_TOP}）",
    )
    scan_parser.add_argument(
        "--large-mb",
        type=_non_negative_float,
        default=DEFAULT_LARGE_MB,
        metavar="N",
        help=f"大文件阈值，单位 MB（默认：{DEFAULT_LARGE_MB:g}）",
    )
    scan_parser.add_argument("--json", action="store_true", help="在标准输出打印 JSON")
    scan_parser.add_argument("--report", metavar="FILE.md", help="同时写入 Markdown 报告")

    path_parser = subparsers.add_parser(
        "path",
        help="检查 PATH 中的重复条目和不存在条目",
        description="只读检查 PATH 环境变量。空条目按当前目录处理。",
    )
    path_parser.add_argument("--json", action="store_true", help="在标准输出打印 JSON")
    path_parser.add_argument("--report", metavar="FILE.md", help="同时写入 Markdown 报告")

    ui_parser = subparsers.add_parser(
        "ui",
        help="启动本地网页界面（仅监听 127.0.0.1）",
        description="启动本地只读体检界面，并在浏览器中打开页面。服务只监听回环地址。",
    )
    ui_parser.add_argument(
        "--port",
        type=_non_negative_int,
        default=0,
        metavar="N",
        help="监听端口（默认：0，自动选择空闲端口）",
    )
    ui_parser.add_argument(
        "--no-open",
        action="store_true",
        help="启动后不自动打开浏览器",
    )
    return parser


def run_ui(
    port: int = 0,
    open_browser: bool = True,
    *,
    server_factory: Callable[..., Any] = create_server,
) -> int:
    """Start the local web UI server and block until Ctrl+C."""
    try:
        server = server_factory(port=port)
    except (OSError, OverflowError, ValueError) as exc:
        print(f"错误：无法启动界面服务：{exc}", file=sys.stderr)
        return 2
    address = getattr(server, "server_address", ("127.0.0.1", port))
    host = address[0] if isinstance(address, tuple) and address else "127.0.0.1"
    actual_port = address[1] if isinstance(address, tuple) and len(address) > 1 else port
    if not host or host in ("0.0.0.0", "::"):
        host = "127.0.0.1"
    url = f"http://{host}:{actual_port}"
    print(f"devdoctor 界面已启动：{url}", flush=True)
    print("按 Ctrl+C 退出", flush=True)
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        try:
            server.shutdown()
        except Exception:
            pass
        try:
            server.server_close()
        except Exception:
            pass
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    _configure_output()
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "ui":
        return run_ui(args.port, not args.no_open)

    if args.command == "scan":
        try:
            result = scan_path(args.path, top=args.top, large_mb=args.large_mb)
        except ScanError as exc:
            print(f"错误：{exc}", file=sys.stderr)
            return 2

        if args.report:
            try:
                _write_report(args.report, render_scan_markdown(result))
            except OSError as exc:
                print(f"错误：无法写入报告 {args.report}：{exc}", file=sys.stderr)
                return 2

        print(render_scan_json(result) if args.json else render_scan_text(result))
        return 0

    if args.command == "path":
        try:
            inspection = inspect_path()
        except OSError as exc:
            print(f"错误：无法检查 PATH：{exc}", file=sys.stderr)
            return 2

        if args.report:
            try:
                _write_report(args.report, render_path_markdown(inspection))
            except OSError as exc:
                print(f"错误：无法写入报告 {args.report}：{exc}", file=sys.stderr)
                return 2

        print(render_path_json(inspection) if args.json else render_path_text(inspection))
        return 0

    parser.error(f"未知命令：{args.command}")
    return 2
