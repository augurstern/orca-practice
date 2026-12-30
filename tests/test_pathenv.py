from __future__ import annotations

import os
from pathlib import Path

from devdoctor.pathenv import inspect_path


def test_windows_case_insensitive_duplicates_and_separator_normalization():
    known = {"c:\\tools\\bin", "c:\\windows"}

    def exists(path: str) -> bool:
        return path.replace("/", "\\").rstrip("\\").lower() in known

    result = inspect_path(
        r"C:\Tools\bin;C:/tools/BIN/;C:\Missing;C:\Tools\bin",
        is_windows=True,
        exists=exists,
    )

    assert result.separator == ";"
    assert result.case_insensitive is True
    assert result.total_entries == 4
    assert result.existing_entries == 3
    assert result.missing_entries == 1
    assert result.duplicate_entries == 2
    assert len(result.duplicate_groups) == 1

    group = result.duplicate_groups[0]
    assert group.path == r"C:\Tools\bin"
    assert group.count == 3
    assert group.first_index == 1
    assert group.indices == (1, 2, 4)

    assert [entry.exists for entry in result.entries] == [True, True, False, True]
    assert [entry.duplicate for entry in result.entries] == [True, True, False, True]
    assert [entry.duplicate_of for entry in result.entries] == [None, 1, None, 1]
    assert result.entries[1].normalized == "c:\\tools\\bin"
    assert result.entries[2].exists is False


def test_posix_colon_separator_and_case_sensitive_duplicates():
    present = {"/usr/bin", "/usr/bin/", "/usr//bin", "/USR/BIN"}
    result = inspect_path(
        "/usr/bin:/usr/bin/:/usr//bin:/USR/BIN:/opt/missing",
        is_windows=False,
        exists=lambda path: path in present,
    )

    assert result.separator == ":"
    assert result.case_insensitive is False
    assert result.total_entries == 5
    assert result.existing_entries == 4
    assert result.missing_entries == 1
    assert result.duplicate_entries == 2
    assert len(result.duplicate_groups) == 1

    group = result.duplicate_groups[0]
    assert group.path == "/usr/bin"
    assert group.count == 3
    assert group.indices == (1, 2, 3)
    assert result.entries[3].normalized == "/USR/BIN"
    assert result.entries[3].duplicate is False
    assert result.entries[4].exists is False


def test_empty_entries_mean_current_directory():
    checked: list[str] = []

    def exists(path: str) -> bool:
        checked.append(path)
        return path in {"C:\\work", "C:\\bin"}

    result = inspect_path(r";C:\bin;", is_windows=True, exists=exists, cwd=r"C:\work")

    assert checked == [r"C:\work", r"C:\bin", r"C:\work"]
    assert result.total_entries == 3
    assert result.existing_entries == 3
    assert result.missing_entries == 0
    assert result.duplicate_entries == 1
    assert result.entries[0].path == ""
    assert result.entries[0].normalized == "."
    assert result.entries[2].path == ""
    assert result.entries[2].duplicate_of == 1
    assert result.duplicate_groups[0].path == ""
    assert result.duplicate_groups[0].indices == (1, 3)


def test_empty_path_string_is_one_empty_entry():
    result = inspect_path(
        "",
        is_windows=False,
        cwd="/work",
        exists=lambda path: path == "/work",
    )

    assert result.total_entries == 1
    assert result.existing_entries == 1
    assert result.entries[0].path == ""
    assert result.entries[0].exists is True
    assert result.duplicate_groups == ()


def test_missing_current_directory_empty_entries():
    result = inspect_path(";;", is_windows=True, cwd=r"C:\gone", exists=lambda path: False)

    assert result.total_entries == 3
    assert result.missing_entries == 3
    assert result.existing_entries == 0
    assert result.duplicate_entries == 2
    assert result.duplicate_groups[0].count == 3


def test_single_entry_with_no_duplicates():
    result = inspect_path(
        "/only",
        is_windows=False,
        exists=lambda path: True,
    )

    assert result.total_entries == 1
    assert result.existing_entries == 1
    assert result.missing_entries == 0
    assert result.duplicate_entries == 0
    assert result.duplicate_groups == ()
    entry = result.entries[0]
    assert entry.index == 1
    assert entry.path == "/only"
    assert entry.exists is True
    assert entry.duplicate is False
    assert entry.duplicate_of is None


def test_explicit_pathsep_overrides_platform_default():
    result = inspect_path(
        "C:\\Tools\\bin;C:\\Tools\\bin",
        is_windows=False,
        pathsep=";",
        exists=lambda path: True,
    )

    assert result.separator == ";"
    assert result.case_insensitive is False
    assert result.total_entries == 2
    assert result.duplicate_groups[0].count == 2


def test_default_reads_environment_path(monkeypatch, tmp_path: Path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    missing = tmp_path / "missing"
    value = os.pathsep.join([str(first), str(missing), str(first)])
    monkeypatch.setenv("PATH", value)

    result = inspect_path()

    assert result.separator == os.pathsep
    assert result.case_insensitive is (os.name == "nt")
    assert result.total_entries == 3
    assert result.existing_entries == 2
    assert result.missing_entries == 1
    assert result.duplicate_entries == 1
    assert [entry.exists for entry in result.entries] == [True, False, True]
    assert result.duplicate_groups[0].indices == (1, 3)


def test_default_cwd_is_used_for_empty_entries(monkeypatch, tmp_path: Path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PATH", f"{os.pathsep}")

    result = inspect_path()

    assert result.total_entries == 2
    assert result.entries[0].path == ""
    assert result.entries[0].exists is True
    assert result.duplicate_groups[0].indices == (1, 2)
    assert result.duplicate_entries == 1
