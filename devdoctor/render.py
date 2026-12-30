"""Render scan and PATH inspection data as text, Markdown or JSON."""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Sequence
from typing import Literal

from devdoctor.pathenv import PathInspection
from devdoctor.scan import ScanResult

Align = Literal["left", "right"]
EMPTY_PATH_LABEL = "(空 = 当前目录)"
SUGGESTION_NOTE = "建议（仅供参考；devdoctor 是只读工具，不会删除或修改任何文件）"


def human_size(size_bytes: int) -> str:
    """Format a byte count using binary units with two decimals."""
    if size_bytes < 1024:
        return f"{size_bytes} B"
    value = float(size_bytes)
    for unit in ("KB", "MB", "GB", "TB", "PB", "EB"):
        value /= 1024.0
        if value < 1024.0 or unit == "EB":
            return f"{value:.2f} {unit}"
    return f"{float(size_bytes):.2f} B"  # pragma: no cover - loop always returns


def clean_cell(value: str) -> str:
    """Escape control characters so one value cannot break table layout."""
    output: list[str] = []
    for char in value:
        code = ord(char)
        if char == "\n":
            output.append("\\n")
        elif char == "\r":
            output.append("\\r")
        elif char == "\t":
            output.append("\\t")
        elif code < 32 or code == 127:
            output.append(f"\\x{code:02x}")
        elif 0xD800 <= code <= 0xDFFF:
            output.append(f"\\u{code:04x}")
        else:
            output.append(char)
    return "".join(output)


def display_width(text: str) -> int:
    """Terminal cell width, counting CJK wide characters as two cells."""
    width = 0
    for char in text:
        category = unicodedata.category(char)
        if category in {"Mn", "Me", "Cf", "Cc"} or unicodedata.combining(char):
            continue
        width += 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
    return width


def render_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    aligns: Sequence[Align] | None = None,
) -> str:
    """Render an aligned plain-text table with two spaces between columns."""
    if not headers:
        raise ValueError("headers must not be empty")
    column_aligns: list[Align] = list(aligns) if aligns is not None else ["left"] * len(headers)
    if len(column_aligns) != len(headers):
        raise ValueError("aligns length must match headers length")

    clean_headers = [clean_cell(str(header)) for header in headers]
    clean_rows: list[list[str]] = []
    for row in rows:
        if len(row) != len(headers):
            raise ValueError("each row must have the same number of cells as headers")
        clean_rows.append([clean_cell(str(cell)) for cell in row])

    widths: list[int] = []
    for column, header in enumerate(clean_headers):
        width = display_width(header)
        for row in clean_rows:
            width = max(width, display_width(row[column]))
        widths.append(width)

    def format_row(cells: Sequence[str]) -> str:
        parts: list[str] = []
        for column, cell in enumerate(cells):
            padding = " " * max(0, widths[column] - display_width(cell))
            parts.append(cell + padding if column_aligns[column] == "left" else padding + cell)
        return "  ".join(parts).rstrip()

    lines = [format_row(clean_headers), "  ".join("-" * width for width in widths).rstrip()]
    lines.extend(format_row(row) for row in clean_rows)
    return "\n".join(lines)


def _display_path(path: str) -> str:
    return EMPTY_PATH_LABEL if path == "" else path


def _md_code(value: str) -> str:
    """Render a value as an inline Markdown code span safe inside a table."""
    cleaned = clean_cell(value).replace("|", "\\|")
    if cleaned == "":
        return "` `"
    longest_run = max((len(match) for match in re.findall(r"`+", cleaned)), default=0)
    fence = "`" * (longest_run + 1)
    needs_padding = (
        cleaned.startswith("`")
        or cleaned.endswith("`")
        or (cleaned.startswith(" ") and cleaned.endswith(" ") and cleaned.strip() != "")
    )
    if needs_padding:
        return f"{fence} {cleaned} {fence}"
    return f"{fence}{cleaned}{fence}"


def _md_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    aligns: Sequence[Align],
) -> list[str]:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---:" if align == "right" else "---" for align in aligns) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    return lines


def _percent(part: int, total: int) -> str:
    if total <= 0:
        return "0.0%"
    return f"{part / total * 100:.1f}%"


def _scan_suggestions(result: ScanResult, *, markdown: bool) -> list[str]:
    fmt = _md_code if markdown else clean_cell
    tips: list[str] = []

    if result.cache_dirs:
        cache_total = sum(item.size_bytes for item in result.cache_dirs)
        top_items = result.cache_dirs[:3]
        listed = "、".join(
            f"{fmt(item.path)} ({human_size(item.size_bytes)})" for item in top_items
        )
        tips.append(
            f"发现 {len(result.cache_dirs)} 个构建/缓存目录，合计 {human_size(cache_total)}；"
            f"可优先人工确认：{listed}。"
        )
    if result.large_files:
        large_total = sum(item.size_bytes for item in result.large_files)
        biggest = result.large_files[0]
        tips.append(
            f"发现 {len(result.large_files)} 个大文件，合计 {human_size(large_total)}；"
            f"最大的是 {fmt(biggest.path)} ({human_size(biggest.size_bytes)})，"
            "建议确认是否仍需要保留。"
        )
    if result.skipped:
        tips.append(
            f"有 {result.skipped} 个条目被跳过（链接/目录联接 {result.skipped_links}，"
            f"读取失败/特殊项 {result.skipped_errors}），未计入统计。"
        )
    if not tips:
        tips.append("未发现明显的构建/缓存目录、超大文件或跳过项；当前目录看起来比较整洁。")
    tips.append("如确需清理，请先核对路径，再使用对应项目推荐的清理方式或手动处理。")
    return tips


def render_scan_text(result: ScanResult) -> str:
    """Render a scan result as aligned Chinese terminal text."""
    lines = [
        "devdoctor scan 扫描结果",
        f"根目录：{clean_cell(result.root)}",
        f"总大小：{human_size(result.total_bytes)}（{result.total_bytes} 字节）",
        f"文件：{result.total_files}    目录：{result.total_dirs}    跳过：{result.skipped}",
    ]
    if result.skipped:
        lines.append(
            f"  跳过明细：链接/目录联接 {result.skipped_links}，"
            f"读取失败/特殊项 {result.skipped_errors}"
        )

    lines.extend(["", f"最大目录 (Top {result.top})"])
    if result.largest_dirs:
        lines.append(
            render_table(
                ["大小", "占比", "路径"],
                [
                    [
                        human_size(item.size_bytes),
                        _percent(item.size_bytes, result.total_bytes),
                        item.path,
                    ]
                    for item in result.largest_dirs
                ],
                ["right", "right", "left"],
            )
        )
    else:
        lines.append("(无)")

    lines.extend(["", f"最大文件 (Top {result.top})"])
    if result.largest_files:
        lines.append(
            render_table(
                ["大小", "路径"],
                [[human_size(item.size_bytes), item.path] for item in result.largest_files],
                ["right", "left"],
            )
        )
    else:
        lines.append("(无)")

    lines.extend(["", "构建/缓存目录（按大小排序）"])
    if result.cache_dirs:
        lines.append(
            render_table(
                ["大小", "名称", "路径"],
                [
                    [human_size(item.size_bytes), item.name, item.path]
                    for item in result.cache_dirs
                ],
                ["right", "left", "left"],
            )
        )
    else:
        lines.append("(无)")

    threshold = human_size(result.large_threshold_bytes)
    lines.extend(["", f"大文件 (>= {threshold})"])
    if result.large_files:
        lines.append(
            render_table(
                ["大小", "路径"],
                [[human_size(item.size_bytes), item.path] for item in result.large_files],
                ["right", "left"],
            )
        )
    else:
        lines.append("(无)")

    lines.extend(["", SUGGESTION_NOTE])
    lines.extend(f"- {tip}" for tip in _scan_suggestions(result, markdown=False))
    return "\n".join(lines)


def render_scan_markdown(result: ScanResult) -> str:
    """Render a scan result as a Markdown report."""
    lines = [
        "# devdoctor 扫描报告",
        "",
        f"- 扫描根目录：{_md_code(result.root)}",
        f"- 总大小：{human_size(result.total_bytes)}（{result.total_bytes} 字节）",
        f"- 文件数：{result.total_files}",
        f"- 目录数：{result.total_dirs}（不含扫描根目录）",
        f"- 跳过项：{result.skipped}（链接/目录联接 {result.skipped_links}，"
        f"读取失败/特殊项 {result.skipped_errors}）",
        "",
        f"## 最大目录 (Top {result.top})",
        "",
    ]
    if result.largest_dirs:
        lines.extend(
            _md_table(
                ["大小", "占比", "路径"],
                [
                    [
                        human_size(item.size_bytes),
                        _percent(item.size_bytes, result.total_bytes),
                        _md_code(item.path),
                    ]
                    for item in result.largest_dirs
                ],
                ["right", "right", "left"],
            )
        )
    else:
        lines.append("（无）")

    lines.extend(["", f"## 最大文件 (Top {result.top})", ""])
    if result.largest_files:
        lines.extend(
            _md_table(
                ["大小", "路径"],
                [
                    [human_size(item.size_bytes), _md_code(item.path)]
                    for item in result.largest_files
                ],
                ["right", "left"],
            )
        )
    else:
        lines.append("（无）")

    lines.extend(["", "## 构建/缓存目录（按大小排序）", ""])
    if result.cache_dirs:
        lines.extend(
            _md_table(
                ["大小", "名称", "路径"],
                [
                    [human_size(item.size_bytes), _md_code(item.name), _md_code(item.path)]
                    for item in result.cache_dirs
                ],
                ["right", "left", "left"],
            )
        )
    else:
        lines.append("（无）")

    lines.extend(["", f"## 大文件 (>= {human_size(result.large_threshold_bytes)})", ""])
    if result.large_files:
        lines.extend(
            _md_table(
                ["大小", "路径"],
                [[human_size(item.size_bytes), _md_code(item.path)] for item in result.large_files],
                ["right", "left"],
            )
        )
    else:
        lines.append("（无）")

    lines.extend(["", f"## {SUGGESTION_NOTE}", ""])
    lines.extend(f"- {tip}" for tip in _scan_suggestions(result, markdown=True))
    return "\n".join(lines)


def render_scan_json(result: ScanResult) -> str:
    """Render a scan result as pretty-printed JSON."""
    return json.dumps(result.to_dict(), ensure_ascii=False, indent=2)


def render_path_text(inspection: PathInspection) -> str:
    """Render a PATH inspection as aligned Chinese terminal text."""
    case_label = "不敏感" if inspection.case_insensitive else "敏感"
    lines = [
        "devdoctor path 检查结果",
        f"分隔符：{inspection.separator}    大小写：{case_label}",
        f"条目总数：{inspection.total_entries}    存在：{inspection.existing_entries}    "
        f"不存在：{inspection.missing_entries}    重复条目：{inspection.duplicate_entries} 条"
        f"（{len(inspection.duplicate_groups)} 组）",
    ]

    missing = [entry for entry in inspection.entries if not entry.exists]
    lines.extend(["", f"不存在的条目 ({len(missing)})"])
    if missing:
        lines.append(
            render_table(
                ["#", "路径"],
                [[str(entry.index), _display_path(entry.path)] for entry in missing],
                ["right", "left"],
            )
        )
    else:
        lines.append("(无)")

    lines.extend(["", f"重复条目 ({len(inspection.duplicate_groups)} 组)"])
    if inspection.duplicate_groups:
        lines.append(
            render_table(
                ["次数", "出现序号", "路径"],
                [
                    [
                        str(group.count),
                        ", ".join(f"#{index}" for index in group.indices),
                        _display_path(group.path),
                    ]
                    for group in inspection.duplicate_groups
                ],
                ["right", "left", "left"],
            )
        )
    else:
        lines.append("(无)")

    lines.extend(
        [
            "",
            "提示：空条目表示当前目录；PATH 检查只读取环境变量和判断路径是否存在，不会修改 PATH。",
        ]
    )
    return "\n".join(lines)


def render_path_markdown(inspection: PathInspection) -> str:
    """Render a PATH inspection as a Markdown report."""
    lines = [
        "# devdoctor PATH 检查报告",
        "",
        f"- 分隔符：{_md_code(inspection.separator)}",
        f"- 大小写不敏感：{'是' if inspection.case_insensitive else '否'}",
        f"- 条目总数：{inspection.total_entries}",
        f"- 存在：{inspection.existing_entries}",
        f"- 不存在：{inspection.missing_entries}",
        f"- 重复条目：{inspection.duplicate_entries}（{len(inspection.duplicate_groups)} 组）",
        "",
    ]

    missing = [entry for entry in inspection.entries if not entry.exists]
    lines.extend([f"## 不存在的条目 ({len(missing)})", ""])
    if missing:
        lines.extend(
            _md_table(
                ["#", "路径"],
                [[str(entry.index), _md_code(_display_path(entry.path))] for entry in missing],
                ["right", "left"],
            )
        )
    else:
        lines.append("（无）")

    lines.extend(["", f"## 重复条目 ({len(inspection.duplicate_groups)} 组)", ""])
    if inspection.duplicate_groups:
        lines.extend(
            _md_table(
                ["次数", "出现序号", "路径"],
                [
                    [
                        str(group.count),
                        ", ".join(f"#{index}" for index in group.indices),
                        _md_code(_display_path(group.path)),
                    ]
                    for group in inspection.duplicate_groups
                ],
                ["right", "left", "left"],
            )
        )
    else:
        lines.append("（无）")

    lines.extend(["", f"## 全部条目 ({inspection.total_entries})", ""])
    lines.extend(
        _md_table(
            ["#", "路径", "存在", "重复"],
            [
                [
                    str(entry.index),
                    _md_code(_display_path(entry.path)),
                    "存在" if entry.exists else "不存在",
                    "是" if entry.duplicate else "否",
                ]
                for entry in inspection.entries
            ],
            ["right", "left", "left", "left"],
        )
    )
    return "\n".join(lines)


def render_path_json(inspection: PathInspection) -> str:
    """Render a PATH inspection as pretty-printed JSON."""
    return json.dumps(inspection.to_dict(), ensure_ascii=False, indent=2)
