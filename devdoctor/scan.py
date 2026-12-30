"""Read-only directory scanning, recursive size aggregation and cache detection."""

from __future__ import annotations

import heapq
import math
import os
import stat
from dataclasses import dataclass
from typing import Any

DEFAULT_TOP = 10
DEFAULT_LARGE_MB = 100.0

CACHE_DIR_NAMES = frozenset(
    {
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".cache",
        "node_cache",
        "dist",
        "build",
        "target",
    }
)

# Windows reparse tags for symbolic links and directory junctions.
_IO_REPARSE_TAG_MOUNT_POINT = 0xA0000003
_IO_REPARSE_TAG_SYMLINK = 0xA000000C


class ScanError(Exception):
    """Raised when the scan root cannot be accessed or scanned safely."""


@dataclass(frozen=True)
class SizedPath:
    """A path inside the scanned root and its size in bytes."""

    path: str
    size_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "size_bytes": self.size_bytes}


@dataclass(frozen=True)
class CacheDir:
    """A directory whose basename matches a well-known build/cache directory."""

    path: str
    name: str
    size_bytes: int

    def to_dict(self) -> dict[str, Any]:
        return {"path": self.path, "name": self.name, "size_bytes": self.size_bytes}


@dataclass(frozen=True)
class ScanResult:
    """All data collected by a scan, independent of any output format."""

    root: str
    total_bytes: int
    total_files: int
    total_dirs: int
    skipped: int
    skipped_links: int
    skipped_errors: int
    top: int
    large_threshold_bytes: int
    largest_dirs: tuple[SizedPath, ...]
    largest_files: tuple[SizedPath, ...]
    cache_dirs: tuple[CacheDir, ...]
    large_files: tuple[SizedPath, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "root": self.root,
            "total_bytes": self.total_bytes,
            "total_files": self.total_files,
            "total_dirs": self.total_dirs,
            "skipped": self.skipped,
            "skipped_links": self.skipped_links,
            "skipped_errors": self.skipped_errors,
            "top": self.top,
            "large_threshold_bytes": self.large_threshold_bytes,
            "largest_dirs": [item.to_dict() for item in self.largest_dirs],
            "largest_files": [item.to_dict() for item in self.largest_files],
            "cache_dirs": [item.to_dict() for item in self.cache_dirs],
            "large_files": [item.to_dict() for item in self.large_files],
        }


@dataclass(frozen=True, eq=False)
class _HeapEntry:
    """Heap item ordered so the *worst* kept entry is at the top.

    Among equal sizes the lexicographically largest path is treated as worst,
    which makes top-N selection deterministic when sizes tie.
    """

    size: int
    path: str

    def __lt__(self, other: _HeapEntry) -> bool:
        if self.size != other.size:
            return self.size < other.size
        return self.path > other.path


def _offer(heap: list[_HeapEntry], size: int, path: str, limit: int) -> None:
    if limit <= 0:
        return
    candidate = _HeapEntry(size, path)
    if len(heap) < limit:
        heapq.heappush(heap, candidate)
    elif heap[0] < candidate:
        heapq.heapreplace(heap, candidate)


def _is_link_stat(st: os.stat_result) -> bool:
    """Return True for symlinks and (on Windows) directory junctions.

    Python 3.11 does not expose ``os.path.isjunction`` and ``is_symlink()``
    returns False for junctions, so inspect the reparse tag from ``lstat``.
    """
    if stat.S_ISLNK(st.st_mode):
        return True
    if os.name == "nt":
        tag = getattr(st, "st_reparse_tag", 0)
        if tag:
            return tag in (_IO_REPARSE_TAG_MOUNT_POINT, _IO_REPARSE_TAG_SYMLINK)
        attrs = getattr(st, "st_file_attributes", 0)
        return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0))
    return False


def _extended_fs_path(path: str) -> str:
    """Return an absolute path usable for filesystem calls, even when long.

    On Windows, Python 3.11 needs the ``\\\\?\\`` prefix to access paths longer
    than 260 characters reliably. Non-Windows systems use the path unchanged.
    """
    if os.name != "nt":
        return path
    absolute = os.path.abspath(path)
    if absolute.startswith("\\\\?\\"):
        return absolute
    if absolute.startswith("\\\\"):
        return "\\\\?\\UNC\\" + absolute[2:]
    return "\\\\?\\" + absolute


def _validate_options(top: int, large_mb: float) -> float:
    if isinstance(top, bool) or not isinstance(top, int):
        raise TypeError("top must be an integer")
    if top < 0:
        raise ValueError("top must be >= 0")
    if isinstance(large_mb, bool) or not isinstance(large_mb, (int, float)):
        raise TypeError("large_mb must be a number")
    large_value = float(large_mb)
    if not math.isfinite(large_value) or large_value < 0:
        raise ValueError("large_mb must be a finite number >= 0")
    return large_value


def scan_path(
    root: str | os.PathLike[str] = ".",
    *,
    top: int = DEFAULT_TOP,
    large_mb: float = DEFAULT_LARGE_MB,
) -> ScanResult:
    """Scan *root* without following symlinks/junctions and without writing.

    Returned paths are relative to *root* and use ``/`` as separator on every
    platform. Sizes are recursive logical byte sizes from ``lstat``.
    """
    large_value = _validate_options(top, large_mb)
    given = os.path.expanduser(os.fspath(root))
    root_abs = os.path.abspath(given)
    root_fs = _extended_fs_path(root_abs)

    try:
        root_stat = os.lstat(root_fs)
    except OSError as exc:
        detail = exc.strerror or str(exc)
        raise ScanError(f"无法访问扫描路径 {root_abs}: {detail}") from exc
    if _is_link_stat(root_stat):
        raise ScanError(f"拒绝扫描符号链接或目录联接: {root_abs}")
    if not stat.S_ISDIR(root_stat.st_mode):
        raise ScanError(f"扫描路径不是目录: {root_abs}")

    scaled_threshold = large_value * 1024 * 1024
    if not math.isfinite(scaled_threshold):
        raise ValueError("large_mb is too large")
    threshold = int(scaled_threshold)
    largest_dir_heap: list[_HeapEntry] = []
    largest_file_heap: list[_HeapEntry] = []
    cache_dirs: list[CacheDir] = []
    large_files: list[SizedPath] = []

    total_bytes = 0
    total_files = 0
    total_dirs = 0
    skipped_links = 0
    skipped_errors = 0

    # Bytes from already-finished child directories, keyed by parent relative path.
    pending: dict[str, int] = {}
    # Stack items: (exiting, fs_path, rel_path, parent_rel_path, direct_file_bytes)
    stack: list[tuple[bool, str, str, str | None, int]] = [(False, root_fs, "", None, 0)]

    while stack:
        exiting, fs_dir, rel_dir, parent_rel, direct_bytes = stack.pop()

        if exiting:
            size = pending.pop(rel_dir, 0) + direct_bytes
            if parent_rel is None:
                total_bytes = size
            else:
                pending[parent_rel] = pending.get(parent_rel, 0) + size
                _offer(largest_dir_heap, size, rel_dir, top)
                name = rel_dir.rsplit("/", 1)[-1]
                if name in CACHE_DIR_NAMES:
                    cache_dirs.append(CacheDir(path=rel_dir, name=name, size_bytes=size))
            continue

        try:
            with os.scandir(fs_dir) as iterator:
                entries = list(iterator)
        except OSError as exc:
            if rel_dir == "":
                detail = exc.strerror or str(exc)
                raise ScanError(f"无法读取扫描根目录 {root_abs}: {detail}") from exc
            # Unreadable directory: count it as skipped and leave its size unknown.
            skipped_errors += 1
            continue

        child_dirs: list[tuple[str, str]] = []
        direct = 0
        for entry in entries:
            try:
                entry_stat = entry.stat(follow_symlinks=False)
            except OSError:
                skipped_errors += 1
                continue

            if _is_link_stat(entry_stat):
                skipped_links += 1
                continue

            rel_path = f"{rel_dir}/{entry.name}" if rel_dir else entry.name
            mode = entry_stat.st_mode
            if stat.S_ISDIR(mode):
                total_dirs += 1
                child_dirs.append((os.path.join(fs_dir, entry.name), rel_path))
            elif stat.S_ISREG(mode):
                size = int(entry_stat.st_size)
                total_files += 1
                direct += size
                _offer(largest_file_heap, size, rel_path, top)
                if size >= threshold:
                    large_files.append(SizedPath(path=rel_path, size_bytes=size))
            else:
                # Sockets, FIFOs, devices, etc. are not inspected further.
                skipped_errors += 1

        stack.append((True, fs_dir, rel_dir, parent_rel, direct))
        for child_fs, child_rel in child_dirs:
            stack.append((False, child_fs, child_rel, rel_dir, 0))

    def _sorted_paths(heap: list[_HeapEntry]) -> tuple[SizedPath, ...]:
        ordered = sorted(heap, key=lambda item: (-item.size, item.path))
        return tuple(SizedPath(path=item.path, size_bytes=item.size) for item in ordered)

    cache_dirs.sort(key=lambda item: (-item.size_bytes, item.path))
    large_files.sort(key=lambda item: (-item.size_bytes, item.path))

    return ScanResult(
        root=root_abs,
        total_bytes=total_bytes,
        total_files=total_files,
        total_dirs=total_dirs,
        skipped=skipped_links + skipped_errors,
        skipped_links=skipped_links,
        skipped_errors=skipped_errors,
        top=top,
        large_threshold_bytes=threshold,
        largest_dirs=_sorted_paths(largest_dir_heap),
        largest_files=_sorted_paths(largest_file_heap),
        cache_dirs=tuple(cache_dirs),
        large_files=tuple(large_files),
    )
