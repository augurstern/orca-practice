from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

from devdoctor.render import render_scan_json
from devdoctor.scan import (
    CACHE_DIR_NAMES,
    CacheDir,
    ScanError,
    ScanProgress,
    SizedPath,
    scan_path,
)


def _create_symlink(link: Path, target: Path, *, target_is_directory: bool) -> bool:
    try:
        os.symlink(target, link, target_is_directory=target_is_directory)
    except (OSError, NotImplementedError):
        return False
    return os.path.lexists(link)


def _create_junction(link: Path, target: Path) -> bool:
    if os.name != "nt":
        return False
    completed = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(link), str(target)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15,
        check=False,
    )
    return completed.returncode == 0 and os.path.lexists(link)


def _long_path(path: Path) -> str:
    absolute = os.path.abspath(str(path))
    if os.name == "nt" and not absolute.startswith("\\\\?\\"):
        return "\\\\?\\" + absolute
    return absolute


def _snapshot(root: Path) -> list[tuple[str, bool, bool, int, int]]:
    snapshot: list[tuple[str, bool, bool, int, int]] = []
    for path in sorted(root.rglob("*")):
        info = path.lstat()
        snapshot.append(
            (
                path.relative_to(root).as_posix(),
                stat.S_ISDIR(info.st_mode),
                stat.S_ISREG(info.st_mode),
                info.st_size,
                info.st_mtime_ns,
            )
        )
    return snapshot


def test_scan_totals_top_dirs_and_files(tmp_path: Path, make_file: Callable[[Path, int], Path]):
    make_file(tmp_path / "a" / "file1.bin", 100)
    make_file(tmp_path / "a" / "nested" / "file2.bin", 200)
    make_file(tmp_path / "b" / "file3.bin", 300)
    make_file(tmp_path / "top.txt", 50)

    result = scan_path(tmp_path, top=2, large_mb=1)

    assert result.root == os.path.abspath(tmp_path)
    assert result.total_bytes == 650
    assert result.total_files == 4
    assert result.total_dirs == 3
    assert result.skipped == 0
    assert [(item.path, item.size_bytes) for item in result.largest_dirs] == [
        ("a", 300),
        ("b", 300),
    ]
    assert [(item.path, item.size_bytes) for item in result.largest_files] == [
        ("b/file3.bin", 300),
        ("a/nested/file2.bin", 200),
    ]
    assert result.large_files == ()

    full = scan_path(tmp_path, top=10, large_mb=1)
    assert [(item.path, item.size_bytes) for item in full.largest_dirs] == [
        ("a", 300),
        ("b", 300),
        ("a/nested", 200),
    ]


def test_scan_defaults(tmp_path: Path, make_file: Callable[[Path, int], Path]):
    make_file(tmp_path / "small.bin", 5)

    result = scan_path(tmp_path)

    assert result.top == 10
    assert result.large_threshold_bytes == 100 * 1024 * 1024
    assert result.total_bytes == 5
    assert result.total_files == 1
    assert result.total_dirs == 0
    assert result.large_files == ()


def test_all_known_cache_dirs_detected_and_sorted(
    tmp_path: Path, make_file: Callable[[Path, int], Path]
):
    sorted_names = sorted(CACHE_DIR_NAMES)
    for index, name in enumerate(sorted_names, start=1):
        make_file(tmp_path / name / f"blob-{index}.bin", index * 100)
    make_file(tmp_path / "src" / "main.py", 10)
    make_file(tmp_path / "dist.zip", 5)
    make_file(tmp_path / "project" / "node_modules" / "pkg" / "index.js", 777)

    result = scan_path(tmp_path, top=50, large_mb=1)

    by_path = {item.path: item for item in result.cache_dirs}
    for name in sorted_names:
        assert by_path[name].name == name
        assert by_path[name].size_bytes == sorted_names.index(name) * 100 + 100
    assert by_path["project/node_modules"].name == "node_modules"
    assert by_path["project/node_modules"].size_bytes == 777
    assert "src" not in by_path
    assert "dist.zip" not in by_path
    assert len(result.cache_dirs) == len(CACHE_DIR_NAMES) + 1

    sizes = [item.size_bytes for item in result.cache_dirs]
    assert sizes == sorted(sizes, reverse=True)
    assert result.cache_dirs[0].name == sorted_names[-1]
    assert result.cache_dirs[0].size_bytes == len(sorted_names) * 100
    assert result.cache_dirs[-1].name == sorted_names[0]
    assert result.cache_dirs[-1].size_bytes == 100


def test_large_file_threshold_is_inclusive_and_sorted(
    tmp_path: Path, make_file: Callable[[Path, int], Path]
):
    large_mb = 0.001
    threshold = int(large_mb * 1024 * 1024)
    make_file(tmp_path / "exact.bin", threshold)
    make_file(tmp_path / "below.bin", threshold - 1)
    make_file(tmp_path / "nested" / "bigger.bin", threshold + 500)

    result = scan_path(tmp_path, top=5, large_mb=large_mb)

    assert result.large_threshold_bytes == threshold
    assert [(item.path, item.size_bytes) for item in result.large_files] == [
        ("nested/bigger.bin", threshold + 500),
        ("exact.bin", threshold),
    ]
    assert result.total_files == 3
    assert result.total_bytes == threshold + (threshold - 1) + (threshold + 500)


def test_zero_large_threshold_lists_all_files(
    tmp_path: Path, make_file: Callable[[Path, int], Path]
):
    make_file(tmp_path / "empty.bin", 0)
    make_file(tmp_path / "data.bin", 3)

    result = scan_path(tmp_path, large_mb=0)

    assert result.large_threshold_bytes == 0
    assert [(item.path, item.size_bytes) for item in result.large_files] == [
        ("data.bin", 3),
        ("empty.bin", 0),
    ]


def test_symlinks_and_junctions_are_not_followed(
    tmp_path: Path, make_file: Callable[[Path, int], Path]
):
    outside = tmp_path / "outside"
    make_file(outside / "big.bin", 50_000)
    root = tmp_path / "root"
    make_file(root / "keep.bin", 10)

    expected_skipped = 0
    link_specs = [
        ("linked_dir", outside, True),
        ("linked_file", outside / "big.bin", False),
        ("loop", root, True),
        ("node_modules", outside, True),
    ]
    for name, target, is_dir in link_specs:
        link = root / name
        if _create_symlink(link, target, target_is_directory=is_dir):
            expected_skipped += 1

    if os.name == "nt":
        for name, target in (("node_modules", outside), ("loop", root)):
            link = root / name
            if not os.path.lexists(link) and _create_junction(link, target):
                expected_skipped += 1

    if expected_skipped == 0:
        pytest.skip("symbolic links and junctions are not supported on this system")

    result = scan_path(root, top=10, large_mb=1)

    assert result.total_bytes == 10
    assert result.total_files == 1
    assert result.total_dirs == 0
    assert result.skipped == expected_skipped
    assert result.skipped_links == expected_skipped
    assert result.skipped_errors == 0
    assert result.largest_dirs == ()
    assert result.largest_files[0].path == "keep.bin"
    assert result.cache_dirs == ()
    assert result.large_files == ()


@pytest.mark.skipif(os.name != "nt", reason="Windows directory junctions only")
def test_windows_junctions_are_not_followed_and_root_junction_is_rejected(
    tmp_path: Path, make_file: Callable[[Path, int], Path]
):
    outside = tmp_path / "outside"
    make_file(outside / "big.bin", 50_000)
    target = tmp_path / "target"
    make_file(target / "x.bin", 5)
    root = tmp_path / "root"
    make_file(root / "keep.bin", 10)

    assert _create_junction(root / "node_modules", outside)
    assert _create_junction(root / "loop", root)
    root_junction = tmp_path / "root_junction"
    assert _create_junction(root_junction, target)

    result = scan_path(root, top=10, large_mb=1)

    assert result.total_bytes == 10
    assert result.total_files == 1
    assert result.total_dirs == 0
    assert result.skipped == 2
    assert result.skipped_links == 2
    assert result.skipped_errors == 0
    assert result.cache_dirs == ()
    assert result.large_files == ()
    assert [item.path for item in result.largest_files] == ["keep.bin"]

    with pytest.raises(ScanError, match="拒绝扫描"):
        scan_path(root_junction)


def test_scan_rejects_symlink_or_junction_root(
    tmp_path: Path, make_file: Callable[[Path, int], Path]
):
    target = tmp_path / "target"
    make_file(target / "x.bin", 5)
    root_link = tmp_path / "root_link"

    created = _create_symlink(root_link, target, target_is_directory=True)
    if not created and os.name == "nt":
        created = _create_junction(root_link, target)
    if not created:
        pytest.skip("symbolic links and junctions are not supported on this system")

    with pytest.raises(ScanError, match="拒绝扫描"):
        scan_path(root_link)


def test_scan_rejects_missing_and_non_directory_roots(
    tmp_path: Path, make_file: Callable[[Path, int], Path]
):
    with pytest.raises(ScanError, match="无法访问扫描路径"):
        scan_path(tmp_path / "does-not-exist")

    file_path = make_file(tmp_path / "file.txt", 5)
    with pytest.raises(ScanError, match="不是目录"):
        scan_path(file_path)


def test_unreadable_subdirectory_is_counted_as_skipped(
    tmp_path: Path,
    make_file: Callable[[Path, int], Path],
    monkeypatch: pytest.MonkeyPatch,
):
    make_file(tmp_path / "ok" / "a.bin", 10)
    make_file(tmp_path / "locked" / "hidden.bin", 20)
    real_scandir = os.scandir

    def fake_scandir(path: str | os.PathLike[str]):
        if os.path.basename(os.fspath(path)) == "locked":
            raise PermissionError(13, "Permission denied", os.fspath(path))
        return real_scandir(path)

    monkeypatch.setattr(os, "scandir", fake_scandir)

    result = scan_path(tmp_path, top=10, large_mb=1)

    assert result.total_bytes == 10
    assert result.total_files == 1
    assert result.total_dirs == 2
    assert result.skipped == 1
    assert result.skipped_errors == 1
    assert result.skipped_links == 0
    assert [item.path for item in result.largest_dirs] == ["ok"]


def test_unreadable_root_raises_scan_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    (tmp_path / "child").mkdir()

    def deny_scandir(path: str | os.PathLike[str]):
        raise PermissionError(13, "Permission denied", os.fspath(path))

    monkeypatch.setattr(os, "scandir", deny_scandir)

    with pytest.raises(ScanError, match="无法读取扫描根目录"):
        scan_path(tmp_path)


@pytest.mark.skipif(os.name != "posix", reason="POSIX chmod permission semantics only")
def test_unreadable_directory_with_chmod_posix(
    tmp_path: Path, make_file: Callable[[Path, int], Path]
):
    if os.geteuid() == 0:
        pytest.skip("root can read chmod 000 directories")

    make_file(tmp_path / "open" / "visible.bin", 12)
    locked = tmp_path / "locked"
    make_file(locked / "hidden.bin", 34)
    locked.chmod(0o000)
    try:
        result = scan_path(tmp_path, top=10, large_mb=1)
    finally:
        locked.chmod(0o755)

    assert result.total_bytes == 12
    assert result.total_files == 1
    assert result.total_dirs == 2
    assert result.skipped == 1
    assert result.skipped_errors == 1


def test_long_paths_are_scanned(tmp_path: Path):
    root = tmp_path / "longroot"
    root.mkdir()
    depth = 8
    deep = root
    for level in range(depth):
        deep = deep / (f"level-{level:02d}-" + "x" * 32)

    try:
        os.makedirs(_long_path(deep), exist_ok=False)
        leaf = deep / "leaf data.bin"
        with open(_long_path(leaf), "wb") as handle:
            handle.write(b"0123456789")

        result = scan_path(root, top=20, large_mb=1)

        relative_leaf = leaf.relative_to(root).as_posix()
        assert result.total_files == 1
        assert result.total_bytes == 10
        assert result.total_dirs == depth
        assert result.skipped == 0
        assert [item.path for item in result.largest_files] == [relative_leaf]
        expected_dirs = {deep.relative_to(root).as_posix()}
        current = deep.parent
        while current != root:
            expected_dirs.add(current.relative_to(root).as_posix())
            current = current.parent
        assert len(result.largest_dirs) == depth
        assert {item.path for item in result.largest_dirs} == expected_dirs
    finally:
        shutil.rmtree(_long_path(root), ignore_errors=True)

    assert not root.exists()


def test_scan_is_read_only(tmp_path: Path, make_file: Callable[[Path, int], Path]):
    make_file(tmp_path / "a" / "one.bin", 10)
    make_file(tmp_path / "a" / "b" / "two.bin", 20)
    make_file(tmp_path / "node_modules" / "pkg.bin", 30)
    before = _snapshot(tmp_path)

    scan_path(tmp_path, top=5, large_mb=0.0001)

    assert _snapshot(tmp_path) == before


@pytest.mark.parametrize(
    ("kwargs", "error_type"),
    [
        ({"top": -1}, ValueError),
        ({"top": 1.5}, TypeError),
        ({"top": True}, TypeError),
        ({"large_mb": -0.5}, ValueError),
        ({"large_mb": float("nan")}, ValueError),
        ({"large_mb": float("inf")}, ValueError),
        ({"large_mb": 1e308}, ValueError),
    ],
)
def test_scan_rejects_invalid_options(
    tmp_path: Path, kwargs: dict[str, object], error_type: type[Exception]
):
    with pytest.raises(error_type):
        scan_path(tmp_path, **kwargs)  # type: ignore[arg-type]


def test_sized_path_and_cache_dir_to_dict_include_modified_ts():
    assert SizedPath("a.txt", 10, 1234).to_dict() == {
        "path": "a.txt",
        "size_bytes": 10,
        "modified_ts": 1234,
    }
    assert SizedPath("b.txt", 10, None).to_dict() == {
        "path": "b.txt",
        "size_bytes": 10,
        "modified_ts": None,
    }
    assert CacheDir(".cache", ".cache", 20, 5678).to_dict() == {
        "path": ".cache",
        "name": ".cache",
        "size_bytes": 20,
        "modified_ts": 5678,
    }
    assert CacheDir(".venv", ".venv", 20, None).to_dict() == {
        "path": ".venv",
        "name": ".venv",
        "size_bytes": 20,
        "modified_ts": None,
    }


def test_scan_records_file_and_subtree_newest_mtime(
    tmp_path: Path, make_file: Callable[[Path, int], Path]
):
    root = tmp_path / "root"
    a = make_file(root / "a.txt", 10)
    b = make_file(root / "sub" / "b.txt", 20)
    d = make_file(root / "sub" / "c" / "d.txt", 30)
    empty = root / ".cache"
    empty.mkdir(parents=True)

    os.utime(a, (1000, 1000))
    os.utime(b, (2000, 2000))
    os.utime(d, (1500, 1500))
    os.utime(root / "sub", (900, 900))
    os.utime(empty, (3000, 3000))

    result = scan_path(root, top=10, large_mb=0)

    files = {item.path: item for item in result.largest_files}
    assert files["a.txt"].modified_ts == 1000
    assert files["sub/b.txt"].modified_ts == 2000
    assert files["sub/c/d.txt"].modified_ts == 1500

    large = {item.path: item for item in result.large_files}
    assert large["a.txt"].modified_ts == 1000
    assert large["sub/b.txt"].modified_ts == 2000

    dirs = {item.path: item for item in result.largest_dirs}
    assert dirs["sub"].modified_ts == 2000
    assert dirs["sub/c"].modified_ts == 1500
    assert dirs[".cache"].modified_ts == 3000

    (empty_cache,) = [item for item in result.cache_dirs if item.path == ".cache"]
    assert empty_cache.modified_ts == 3000


def test_scan_cache_dir_modified_ts_uses_subtree_newest(
    tmp_path: Path, make_file: Callable[[Path, int], Path]
):
    root = tmp_path / "root"
    old = make_file(root / ".cache" / "old.bin", 10)
    new = make_file(root / ".cache" / "nested" / "new.bin", 10)
    os.utime(old, (500, 500))
    os.utime(new, (2500, 2500))
    os.utime(root / ".cache", (100, 100))

    result = scan_path(root, top=5, large_mb=1)

    (cache,) = result.cache_dirs
    assert cache.path == ".cache"
    assert cache.modified_ts == 2500
    top_dirs = {item.path: item for item in result.largest_dirs}
    assert top_dirs[".cache"].modified_ts == 2500
    assert top_dirs[".cache/nested"].modified_ts == 2500


def test_scan_dir_with_only_empty_subdirs_uses_own_mtime(tmp_path: Path):
    root = tmp_path / "root"
    parent = root / "parent"
    empty = parent / "empty"
    empty.mkdir(parents=True)
    os.utime(empty, (100, 100))
    os.utime(parent, (500, 500))

    result = scan_path(root, top=5, large_mb=1)

    dirs = {item.path: item for item in result.largest_dirs}
    assert dirs["parent/empty"].modified_ts == 100
    assert dirs["parent"].modified_ts == 500


def test_scan_progress_callback_receives_monotonic_counts_and_final_call(
    tmp_path: Path, make_file: Callable[[Path, int], Path]
):
    root = tmp_path / "root"
    for index in range(450):
        make_file(root / f"dir{index % 5}" / f"file{index}.bin", 3)

    progress: list[ScanProgress] = []

    result = scan_path(root, top=5, large_mb=1, progress_cb=progress.append)

    assert progress, "callback should be called at least at the end"
    files = [item.files for item in progress]
    dirs = [item.dirs for item in progress]
    byte_counts = [item.bytes for item in progress]
    assert files == sorted(files)
    assert dirs == sorted(dirs)
    assert byte_counts == sorted(byte_counts)
    assert all(isinstance(item.current, str) for item in progress)
    assert progress[-1].files == result.total_files
    assert progress[-1].dirs == result.total_dirs
    assert progress[-1].bytes == result.total_bytes
    assert len(progress) >= 3

    def explode(_: ScanProgress) -> None:
        raise RuntimeError("callback failure must be ignored")

    still_ok = scan_path(root, top=5, large_mb=1, progress_cb=explode)
    assert still_ok.total_files == result.total_files


def test_scan_json_output_keeps_existing_keys(
    tmp_path: Path, make_file: Callable[[Path, int], Path]
):
    root = tmp_path / "root"
    make_file(root / "a.txt", 10)
    make_file(root / ".cache" / "b.txt", 20)

    result = scan_path(root, top=5, large_mb=0)
    data = json.loads(render_scan_json(result))

    expected_top_level = {
        "root",
        "total_bytes",
        "total_files",
        "total_dirs",
        "skipped",
        "skipped_links",
        "skipped_errors",
        "top",
        "large_threshold_bytes",
        "largest_dirs",
        "largest_files",
        "cache_dirs",
        "large_files",
    }
    assert set(data) == expected_top_level
    for key in ("largest_dirs", "largest_files", "cache_dirs", "large_files"):
        assert data[key], key
        for item in data[key]:
            assert "path" in item
            assert "size_bytes" in item
            assert "modified_ts" in item
