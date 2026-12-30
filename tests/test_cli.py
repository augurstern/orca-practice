from __future__ import annotations

import json
import os
import subprocess
import sysconfig
from collections.abc import Callable
from importlib.metadata import entry_points
from pathlib import Path

import pytest


def test_help_and_version(run_cli: Callable[..., subprocess.CompletedProcess[str]]):
    help_result = run_cli("--help")
    assert help_result.returncode == 0
    assert "scan" in help_result.stdout
    assert "path" in help_result.stdout
    assert "只读" in help_result.stdout

    version_result = run_cli("--version")
    assert version_result.returncode == 0
    assert version_result.stdout.strip() == "devdoctor 0.1.0"


def test_scan_json_output_with_report(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
    make_file: Callable[[Path, int], Path],
):
    root = tmp_path / "workspace"
    make_file(root / ".venv" / "lib.bin", 2048)
    make_file(root / "src" / "main.py", 123)
    make_file(root / "notes.txt", 30)
    report = tmp_path / "reports" / "scan.md"

    completed = run_cli(
        "scan",
        str(root),
        "--top",
        "3",
        "--large-mb",
        "0.001",
        "--json",
        "--report",
        str(report),
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout.startswith("{")
    data = json.loads(completed.stdout)
    assert data["root"] == os.path.abspath(root)
    assert data["total_bytes"] == 2201
    assert data["total_files"] == 3
    assert data["total_dirs"] == 2
    assert data["skipped"] == 0
    assert data["skipped_links"] == 0
    assert data["skipped_errors"] == 0
    assert data["top"] == 3
    assert data["large_threshold_bytes"] == int(0.001 * 1024 * 1024)
    for key in ("largest_dirs", "largest_files", "cache_dirs", "large_files"):
        assert all(isinstance(item["modified_ts"], int) for item in data[key])

    def strip_mtime(items: list[dict[str, object]]) -> list[dict[str, object]]:
        return [{k: v for k, v in item.items() if k != "modified_ts"} for item in items]

    assert strip_mtime(data["largest_dirs"]) == [
        {"path": ".venv", "size_bytes": 2048},
        {"path": "src", "size_bytes": 123},
    ]
    assert strip_mtime(data["largest_files"]) == [
        {"path": ".venv/lib.bin", "size_bytes": 2048},
        {"path": "src/main.py", "size_bytes": 123},
        {"path": "notes.txt", "size_bytes": 30},
    ]
    assert strip_mtime(data["cache_dirs"]) == [
        {"path": ".venv", "name": ".venv", "size_bytes": 2048}
    ]
    assert strip_mtime(data["large_files"]) == [
        {"path": ".venv/lib.bin", "size_bytes": 2048}
    ]

    assert report.exists()
    report_text = report.read_text(encoding="utf-8")
    assert report_text.startswith("# devdoctor 扫描报告")
    assert "`src/main.py`" in report_text
    assert "`notes.txt`" in report_text


def test_scan_text_output_and_markdown_report(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
    make_file: Callable[[Path, int], Path],
):
    root = tmp_path / "tree"
    make_file(root / "node_modules" / "pkg.bin", 4096)
    make_file(root / "big.bin", 2 * 1024 * 1024)
    report = tmp_path / "nested" / "dir" / "report.md"

    completed = run_cli("scan", str(root), "--large-mb", "1", "--report", str(report))

    assert completed.returncode == 0, completed.stderr
    assert "devdoctor scan 扫描结果" in completed.stdout
    assert "构建/缓存目录（按大小排序）" in completed.stdout
    assert "2.00 MB" in completed.stdout
    assert "big.bin" in completed.stdout
    assert "node_modules" in completed.stdout
    assert "不会删除或修改任何文件" in completed.stdout

    assert report.exists()
    assert b"\r\n" not in report.read_bytes()
    report_text = report.read_text(encoding="utf-8")
    assert report_text.startswith("# devdoctor 扫描报告")
    assert "`big.bin`" in report_text
    assert "`node_modules`" in report_text
    assert "链接/目录联接 0，读取失败/特殊项 0" in report_text


def test_scan_defaults_to_current_directory(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
    make_file: Callable[[Path, int], Path],
):
    root = tmp_path / "here"
    make_file(root / "data.bin", 5)

    completed = run_cli("scan", "--json", cwd=root)

    assert completed.returncode == 0, completed.stderr
    data = json.loads(completed.stdout)
    assert data["root"] == os.path.abspath(root)
    assert data["total_files"] == 1
    assert data["total_bytes"] == 5


def test_scan_errors_return_exit_code_two(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
    make_file: Callable[[Path, int], Path],
):
    make_file(tmp_path / "data.bin", 5)

    missing = run_cli("scan", str(tmp_path / "does-not-exist"))
    assert missing.returncode == 2
    assert missing.stdout == ""
    assert "错误" in missing.stderr
    assert "无法访问扫描路径" in missing.stderr

    bad_report = run_cli("scan", str(tmp_path), "--report", str(tmp_path))
    assert bad_report.returncode == 2
    assert bad_report.stdout == ""
    assert "无法写入报告" in bad_report.stderr

    bad_top = run_cli("scan", str(tmp_path), "--top=-1")
    assert bad_top.returncode == 2
    assert "必须是非负整数" in bad_top.stderr

    bad_large = run_cli("scan", str(tmp_path), "--large-mb=nan")
    assert bad_large.returncode == 2
    assert "必须是有限的非负数" in bad_large.stderr

    huge_large = run_cli("scan", str(tmp_path), "--large-mb=1e308")
    assert huge_large.returncode == 2
    assert "数值过大" in huge_large.stderr


def test_path_json_with_injected_path_environment(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
):
    existing = tmp_path / "existing"
    existing.mkdir()
    missing = tmp_path / "missing"
    parts = [str(existing), str(missing), str(existing)]
    if os.name == "nt":
        parts.append(str(existing).upper())

    completed = run_cli("path", "--json", env={"PATH": os.pathsep.join(parts)})

    assert completed.returncode == 0, completed.stderr
    data = json.loads(completed.stdout)
    assert data["separator"] == os.pathsep
    assert data["case_insensitive"] is (os.name == "nt")
    assert data["total_entries"] == len(parts)
    assert data["missing_entries"] == 1
    assert data["entries"][1]["path"] == str(missing)
    assert data["entries"][1]["exists"] is False

    if os.name == "nt":
        assert data["existing_entries"] == 3
        assert data["duplicate_entries"] == 2
        assert data["duplicate_groups"] == [
            {
                "path": str(existing),
                "count": 3,
                "first_index": 1,
                "indices": [1, 3, 4],
            }
        ]
    else:
        assert data["existing_entries"] == 2
        assert data["duplicate_entries"] == 1
        assert data["duplicate_groups"] == [
            {
                "path": str(existing),
                "count": 2,
                "first_index": 1,
                "indices": [1, 3],
            }
        ]


def test_path_text_output_and_markdown_report(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
):
    existing = tmp_path / "existing"
    existing.mkdir()
    missing = tmp_path / "missing"
    report = tmp_path / "reports" / "path.md"
    env_path = os.pathsep.join([str(existing), str(missing), str(existing)])

    completed = run_cli("path", "--report", str(report), env={"PATH": env_path})

    assert completed.returncode == 0, completed.stderr
    assert "devdoctor path 检查结果" in completed.stdout
    assert str(missing) in completed.stdout
    assert str(existing) in completed.stdout
    assert "不存在的条目 (1)" in completed.stdout
    assert "重复条目：1 条（1 组）" in completed.stdout

    assert report.exists()
    report_text = report.read_text(encoding="utf-8")
    assert report_text.startswith("# devdoctor PATH 检查报告")
    assert "## 全部条目 (3)" in report_text
    assert str(missing) in report_text
    assert str(existing) in report_text


def test_path_json_with_empty_path_entry(
    run_cli: Callable[..., subprocess.CompletedProcess[str]],
    tmp_path: Path,
):
    completed = run_cli("path", "--json", cwd=tmp_path, env={"PATH": ""})

    assert completed.returncode == 0, completed.stderr
    data = json.loads(completed.stdout)
    assert data["total_entries"] == 1
    assert data["entries"][0]["path"] == ""
    assert data["entries"][0]["exists"] is True
    assert data["missing_entries"] == 0


def test_console_script_entry_point_is_registered():
    scripts = [ep for ep in entry_points(group="console_scripts") if ep.name == "devdoctor"]
    if not scripts:
        pytest.skip("devdoctor is not installed in this environment")
    assert len(scripts) == 1
    assert scripts[0].value == "devdoctor.cli:main"


def test_console_script_executable_help():
    scripts_dir = Path(sysconfig.get_path("scripts"))
    candidates = [scripts_dir / "devdoctor.exe", scripts_dir / "devdoctor"]
    script = next((candidate for candidate in candidates if candidate.exists()), None)
    if script is None:
        pytest.skip("devdoctor console script is not installed in this environment")

    completed = subprocess.run(
        [str(script), "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="strict",
        timeout=60,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert "scan" in completed.stdout
    assert "path" in completed.stdout
