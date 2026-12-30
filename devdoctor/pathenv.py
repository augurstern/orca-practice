"""Inspect the PATH environment variable without modifying anything."""

from __future__ import annotations

import ntpath
import os
import posixpath
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class PathEntry:
    """One element of PATH."""

    index: int
    path: str
    normalized: str
    exists: bool
    duplicate: bool
    duplicate_of: int | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index,
            "path": self.path,
            "normalized": self.normalized,
            "exists": self.exists,
            "duplicate": self.duplicate,
            "duplicate_of": self.duplicate_of,
        }


@dataclass(frozen=True)
class DuplicateGroup:
    """All occurrences of one normalized PATH entry."""

    path: str
    count: int
    first_index: int
    indices: tuple[int, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "count": self.count,
            "first_index": self.first_index,
            "indices": list(self.indices),
        }


@dataclass(frozen=True)
class PathInspection:
    """Result of checking every PATH entry for existence and duplication."""

    separator: str
    case_insensitive: bool
    total_entries: int
    existing_entries: int
    missing_entries: int
    duplicate_entries: int
    duplicate_groups: tuple[DuplicateGroup, ...]
    entries: tuple[PathEntry, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "separator": self.separator,
            "case_insensitive": self.case_insensitive,
            "total_entries": self.total_entries,
            "existing_entries": self.existing_entries,
            "missing_entries": self.missing_entries,
            "duplicate_entries": self.duplicate_entries,
            "duplicate_groups": [group.to_dict() for group in self.duplicate_groups],
            "entries": [entry.to_dict() for entry in self.entries],
        }


def inspect_path(
    path_value: str | None = None,
    *,
    is_windows: bool | None = None,
    pathsep: str | None = None,
    exists: Callable[[str], bool] | None = None,
    cwd: str | None = None,
) -> PathInspection:
    """Inspect a PATH string.

    Args:
        path_value: PATH text to inspect. Defaults to ``os.environ["PATH"]``.
        is_windows: Use Windows splitting/normalization rules when True and
            POSIX rules when False. Defaults to the current platform.
        pathsep: Explicit list separator, overriding the platform default
            (``;`` on Windows, ``:`` on POSIX).
        exists: Callable used to test whether an entry exists. Defaults to
            ``os.path.exists``. Handy for deterministic tests.
        cwd: Directory represented by empty entries. Defaults to
            ``os.getcwd()``.

    Empty entries mean the current directory and are kept as entries with an
    empty ``path``. Duplicate detection compares normalized paths
    (case-insensitively on Windows) without resolving symlinks.
    """
    if path_value is None:
        path_value = os.environ.get("PATH", "")
    if is_windows is None:
        is_windows = os.name == "nt"
    if pathsep is None:
        pathsep = ";" if is_windows else ":"
    if not pathsep:
        raise ValueError("pathsep must not be empty")

    pathmod = ntpath if is_windows else posixpath
    exists_fn = exists if exists is not None else os.path.exists
    current_dir = cwd if cwd is not None else os.getcwd()

    raw_entries = path_value.split(pathsep)
    normalized_keys: list[str] = []
    for raw in raw_entries:
        normalized = pathmod.normpath(raw if raw != "" else ".")
        if is_windows:
            normalized = pathmod.normcase(normalized)
        normalized_keys.append(normalized)

    indices_by_key: dict[str, list[int]] = {}
    for index, key in enumerate(normalized_keys, start=1):
        indices_by_key.setdefault(key, []).append(index)

    entries: list[PathEntry] = []
    for index, (raw, key) in enumerate(zip(raw_entries, normalized_keys, strict=True), start=1):
        target = current_dir if raw == "" else raw
        try:
            present = bool(exists_fn(target))
        except OSError:
            present = False
        group = indices_by_key[key]
        entries.append(
            PathEntry(
                index=index,
                path=raw,
                normalized=key,
                exists=present,
                duplicate=len(group) > 1,
                duplicate_of=None if index == group[0] else group[0],
            )
        )

    duplicate_groups = tuple(
        DuplicateGroup(
            path=raw_entries[indices[0] - 1],
            count=len(indices),
            first_index=indices[0],
            indices=tuple(indices),
        )
        for indices in indices_by_key.values()
        if len(indices) > 1
    )

    return PathInspection(
        separator=pathsep,
        case_insensitive=is_windows,
        total_entries=len(entries),
        existing_entries=sum(1 for entry in entries if entry.exists),
        missing_entries=sum(1 for entry in entries if not entry.exists),
        duplicate_entries=sum(group.count - 1 for group in duplicate_groups),
        duplicate_groups=duplicate_groups,
        entries=tuple(entries),
    )
