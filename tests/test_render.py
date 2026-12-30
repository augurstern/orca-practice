from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest

from devdoctor.pathenv import inspect_path
from devdoctor.render import (
    EMPTY_PATH_LABEL,
    clean_cell,
    display_width,
    human_size,
    render_path_json,
    render_path_markdown,
    render_path_text,
    render_scan_json,
    render_scan_markdown,
    render_scan_text,
    render_table,
)
from devdoctor.scan import CacheDir, ScanResult, SizedPath, scan_path


def _sample_scan_result() -> ScanResult:
    return ScanResult(
        root="C:\\demo",
        total_bytes=5148,
        total_files=3,
        total_dirs=2,
        skipped=1,
        skipped_links=1,
        skipped_errors=0,
        top=5,
        large_threshold_bytes=2048,
        largest_dirs=(
            SizedPath("node_modules", 2048),
            SizedPath("src", 100),
        ),
        largest_files=(
            SizedPath("weird|name.txt", 3000),
            SizedPath("node_modules/pkg.bin", 2048),
            SizedPath("src/main.py", 100),
        ),
        cache_dirs=(CacheDir("node_modules", "node_modules", 2048),),
        large_files=(
            SizedPath("weird|name.txt", 3000),
            SizedPath("node_modules/pkg.bin", 2048),
        ),
    )


def test_human_size():
    assert human_size(0) == "0 B"
    assert human_size(1023) == "1023 B"
    assert human_size(1024) == "1.00 KB"
    assert human_size(1536) == "1.50 KB"
    assert human_size(1024**2) == "1.00 MB"
    assert human_size(1024**3) == "1.00 GB"
    assert human_size(1024**4) == "1.00 TB"
    assert human_size(1024**5) == "1.00 PB"
    assert human_size(1024**6) == "1.00 EB"


def test_clean_cell_escapes_control_characters():
    assert clean_cell("ok") == "ok"
    assert clean_cell("中文 路径") == "中文 路径"
    assert clean_cell("a\nb\tc\rd") == "a\\nb\\tc\\rd"
    assert clean_cell("bad\x00\x1f\x7f") == "bad\\x00\\x1f\\x7f"
    assert clean_cell("bad\udcff") == "bad\\udcff"


def test_display_width_counts_wide_and_combining_characters():
    assert display_width("abc") == 3
    assert display_width("大小") == 4
    assert display_width("大小: 1") == 7
    assert display_width("e\u0301") == 1
    assert display_width("\u200b") == 0


def test_render_table_cjk_alignment():
    table = render_table(
        ["大小", "路径"],
        [["1.00 KB", "缓存"], ["0 B", "a"]],
        ["right", "left"],
    )

    assert table == "\n".join(
        [
            "   大小  路径",
            "-------  ----",
            "1.00 KB  缓存",
            "    0 B  a",
        ]
    )
    for line in table.splitlines():
        assert not line.endswith(" ")


def test_render_table_handles_multiline_values():
    table = render_table(["值"], [["a\nb"]])
    lines = table.splitlines()
    assert len(lines) == 3
    assert lines[2] == "a\\nb"


def test_render_table_rejects_bad_shapes():
    with pytest.raises(ValueError, match="headers"):
        render_table([], [])
    with pytest.raises(ValueError, match="aligns"):
        render_table(["a"], [["b"]], ["left", "right"])
    with pytest.raises(ValueError, match="row"):
        render_table(["a", "b"], [["only-one"]])


def test_render_scan_text_uses_scan_data(
    tmp_path: Path, make_file: Callable[[Path, int], Path]
):
    root = tmp_path / "scanroot"
    make_file(root / ".venv" / "blob.bin", 2048)
    make_file(root / "src" / "main.py", 100)
    make_file(root / "app.log", 3000)
    result = scan_path(root, top=5, large_mb=0.002)

    output = render_scan_text(result)

    assert "devdoctor scan 扫描结果" in output
    assert f"根目录：{result.root}" in output
    assert "最大目录 (Top 5)" in output
    assert "最大文件 (Top 5)" in output
    assert "构建/缓存目录（按大小排序）" in output
    assert "大文件 (>= " in output
    assert ".venv" in output
    assert "2.00 KB" in output
    assert "app.log" in output
    assert "建议（仅供参考；devdoctor 是只读工具，不会删除或修改任何文件）" in output
    assert "当前目录看起来比较整洁" not in output
    assert "\x1b[" not in output


def test_render_scan_text_empty_tree(tmp_path: Path):
    # The scan root itself is not listed, so an empty root has no sections with data.
    empty = tmp_path / "empty"
    empty.mkdir()
    result = scan_path(empty, top=5, large_mb=1)

    output = render_scan_text(result)

    assert output.count("(无)") == 4
    assert "当前目录看起来比较整洁" in output
    assert "文件：0    目录：0    跳过：0" in output


def test_render_scan_markdown_escapes_pipes_and_is_deterministic():
    result = _sample_scan_result()

    markdown = render_scan_markdown(result)

    assert markdown.startswith("# devdoctor 扫描报告")
    assert "`C:\\demo`" in markdown
    assert "`node_modules`" in markdown
    assert "`weird\\|name.txt`" in markdown
    assert "| 大小 | 路径 |" in markdown
    assert "| ---: | --- |" in markdown
    assert "链接/目录联接 1，读取失败/特殊项 0" in markdown
    assert "不会删除或修改任何文件" in markdown
    assert markdown == render_scan_markdown(result)
    assert not markdown.endswith("\n")


def test_render_scan_markdown_empty_tree(tmp_path: Path):
    empty = tmp_path / "empty"
    empty.mkdir()
    result = scan_path(empty, top=5, large_mb=1)

    markdown = render_scan_markdown(result)

    assert markdown.count("（无）") == 4
    assert "当前目录看起来比较整洁" in markdown


def test_render_path_text():
    inspection = inspect_path(
        r"C:\bin;C:\missing;c:\BIN",
        is_windows=True,
        exists=lambda path: "missing" not in path,
    )

    output = render_path_text(inspection)

    assert "devdoctor path 检查结果" in output
    assert "分隔符：;    大小写：不敏感" in output
    assert "条目总数：3" in output
    assert "存在：2" in output
    assert "不存在：1" in output
    assert "重复条目：1 条（1 组）" in output
    assert "不存在的条目 (1)" in output
    assert "重复条目 (1 组)" in output
    assert r"C:\missing" in output
    assert "#1, #3" in output
    assert "空条目表示当前目录" in output
    assert "\n\n\n" not in output


def test_render_path_text_empty_sections():
    inspection = inspect_path("/only", is_windows=False, exists=lambda path: True)

    output = render_path_text(inspection)

    assert output.count("(无)") == 2
    assert "不存在的条目 (0)" in output
    assert "重复条目 (0 组)" in output
    assert "分隔符：:    大小写：敏感" in output


def test_render_path_markdown_lists_all_entries_and_escapes_pipes():
    inspection = inspect_path(
        r"C:\a|b;C:\missing|x;C:\A|B",
        is_windows=True,
        exists=lambda path: "missing" not in path,
    )

    markdown = render_path_markdown(inspection)

    assert markdown.startswith("# devdoctor PATH 检查报告")
    assert "- 大小写不敏感：是" in markdown
    assert "`C:\\a\\|b`" in markdown
    assert "`C:\\missing\\|x`" in markdown
    assert "## 不存在的条目 (1)" in markdown
    assert "## 重复条目 (1 组)" in markdown
    assert "## 全部条目 (3)" in markdown
    assert "| 1 | `C:\\a\\|b` | 存在 | 是 |" in markdown
    assert "| 2 | `C:\\missing\\|x` | 不存在 | 否 |" in markdown
    assert markdown == render_path_markdown(inspection)


def test_render_path_markdown_labels_empty_entry():
    inspection = inspect_path(
        "",
        is_windows=True,
        cwd=r"C:\work",
        exists=lambda path: True,
    )

    markdown = render_path_markdown(inspection)

    assert EMPTY_PATH_LABEL in markdown
    assert "全部条目 (1)" in markdown
    assert "`;`" in markdown
    assert "不存在的条目 (0)" in markdown


def test_json_renderers_match_data_models():
    sample = _sample_scan_result()

    scan_data = json.loads(render_scan_json(sample))

    assert scan_data["root"] == "C:\\demo"
    assert scan_data["total_bytes"] == 5148
    assert scan_data["total_files"] == 3
    assert scan_data["total_dirs"] == 2
    assert scan_data["skipped"] == 1
    assert scan_data["skipped_links"] == 1
    assert scan_data["skipped_errors"] == 0
    assert scan_data["top"] == 5
    assert scan_data["large_threshold_bytes"] == 2048
    assert scan_data["largest_dirs"] == [
        {"path": "node_modules", "size_bytes": 2048, "modified_ts": None},
        {"path": "src", "size_bytes": 100, "modified_ts": None},
    ]
    assert scan_data["cache_dirs"] == [
        {
            "path": "node_modules",
            "name": "node_modules",
            "size_bytes": 2048,
            "modified_ts": None,
        }
    ]
    assert scan_data["large_files"] == [
        {"path": "weird|name.txt", "size_bytes": 3000, "modified_ts": None},
        {"path": "node_modules/pkg.bin", "size_bytes": 2048, "modified_ts": None},
    ]

    inspection = inspect_path(
        r"C:\bin;C:\missing;c:\BIN",
        is_windows=True,
        exists=lambda path: "missing" not in path,
    )
    path_data = json.loads(render_path_json(inspection))

    assert path_data["separator"] == ";"
    assert path_data["case_insensitive"] is True
    assert path_data["total_entries"] == 3
    assert path_data["existing_entries"] == 2
    assert path_data["missing_entries"] == 1
    assert path_data["duplicate_entries"] == 1
    assert path_data["duplicate_groups"] == [
        {
            "path": "C:\\bin",
            "count": 2,
            "first_index": 1,
            "indices": [1, 3],
        }
    ]
    assert path_data["entries"][1] == {
        "index": 2,
        "path": "C:\\missing",
        "normalized": "c:\\missing",
        "exists": False,
        "duplicate": False,
        "duplicate_of": None,
    }
    assert path_data["entries"][2]["duplicate_of"] == 1
