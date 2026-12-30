from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def run_cli() -> Callable[..., subprocess.CompletedProcess[str]]:
    """Run ``python -m devdoctor`` in a subprocess with UTF-8 output."""

    def _run(
        *args: str,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
    ) -> subprocess.CompletedProcess[str]:
        run_env = os.environ.copy()
        pythonpath = [str(PROJECT_ROOT)]
        if run_env.get("PYTHONPATH"):
            pythonpath.append(run_env["PYTHONPATH"])
        run_env["PYTHONPATH"] = os.pathsep.join(pythonpath)
        if env:
            run_env.update(env)
        return subprocess.run(
            [sys.executable, "-m", "devdoctor", *args],
            cwd=str(cwd) if cwd is not None else str(PROJECT_ROOT),
            env=run_env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="strict",
            timeout=60,
            check=False,
        )

    return _run


def write_sized_file(path: Path, size: int) -> Path:
    """Create a file with a deterministic logical size without writing lots of data."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        if size:
            handle.truncate(size)
    return path


@pytest.fixture
def make_file() -> Callable[[Path, int], Path]:
    return write_sized_file
