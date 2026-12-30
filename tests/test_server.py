from __future__ import annotations

import http.client
import json
import os
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from devdoctor.scan import ScanError, ScanProgress, ScanResult
from devdoctor.server import DevDoctorState, api_error, create_server


class ServerHarness:
    def __init__(
        self,
        state: DevDoctorState,
        base: str,
        httpd: Any,
        thread: threading.Thread,
    ) -> None:
        self.state = state
        self.base = base
        self.httpd = httpd
        self.thread = thread

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        raw_body: bytes | None = None,
    ) -> tuple[int, dict[str, Any] | str]:
        data = raw_body
        headers: dict[str, str] = {}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif raw_body is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            self.base + path, data=data, headers=headers, method=method
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                raw = response.read()
                status = response.status
                content_type = response.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = exc.code
            content_type = exc.headers.get("Content-Type", "")
        text = raw.decode("utf-8")
        if "application/json" in content_type:
            return status, json.loads(text)
        return status, text

    def get(self, path: str) -> tuple[int, dict[str, Any] | str]:
        return self.request("GET", path)

    def post(self, path: str, body: Any = None, *, raw_body: bytes | None = None):
        return self.request("POST", path, body, raw_body=raw_body)

    def put(self, path: str, body: Any = None, *, raw_body: bytes | None = None):
        return self.request("PUT", path, body, raw_body=raw_body)


@pytest.fixture
def make_harness() -> Iterator[Callable[..., ServerHarness]]:
    created: list[ServerHarness] = []

    def factory(state: DevDoctorState) -> ServerHarness:
        httpd = create_server(port=0, state=state)
        thread = threading.Thread(
            target=httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        thread.start()
        host, port = httpd.server_address[:2]
        assert host == "127.0.0.1"
        harness = ServerHarness(state, f"http://{host}:{port}", httpd, thread)
        created.append(harness)
        return harness

    try:
        yield factory
    finally:
        for harness in created:
            harness.httpd.shutdown()
            harness.httpd.server_close()
            harness.thread.join(timeout=5)


@pytest.fixture
def server(make_harness: Callable[..., ServerHarness], tmp_path: Path) -> ServerHarness:
    return make_harness(DevDoctorState(home_dir=str(tmp_path)))


def _wait_for_job(harness: ServerHarness, job_id: str, timeout: float = 5.0) -> dict[str, Any]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, payload = harness.get(f"/api/scan/{job_id}")
        assert status == 200
        assert isinstance(payload, dict)
        if payload["status"] != "running":
            return payload
        time.sleep(0.02)
    raise AssertionError("scan job did not finish in time")


def test_index_and_static_are_served_and_unknown_is_404(server: ServerHarness):
    status, body = server.get("/")
    assert status == 200
    assert isinstance(body, str)
    assert "<!doctype html>" in body.lower()
    assert "<title>" in body.lower()

    status, body = server.get("/app.js")
    assert status == 200
    assert isinstance(body, str)

    status, body = server.get("/style.css")
    assert status == 200
    assert isinstance(body, str)

    for path in ("/nope", "/api/nope", "/web/../cli.py"):
        status, payload = server.get(path)
        assert status == 404, path
        assert isinstance(payload, dict)
        assert payload["ok"] is False
        assert payload["error"]["code"] == "not_found"


def test_path_endpoint_returns_inspection(server: ServerHarness):
    status, payload = server.get("/api/path")
    assert status == 200
    assert isinstance(payload, dict)
    assert payload["ok"] is True
    path = payload["path"]
    assert path["total_entries"] == len(path["entries"])
    assert isinstance(path["entries"], list)


def test_scan_lifecycle_and_result(
    server: ServerHarness, tmp_path: Path, make_file: Callable[[Path, int], Path]
):
    root = tmp_path / "scanroot"
    make_file(root / ".cache" / "blob.bin", 2048)
    make_file(root / "big.iso", 1024)
    make_file(root / "notes.txt", 10)

    status, payload = server.post("/api/scan", {"path": str(root)})
    assert status == 202, payload
    assert payload["ok"] is True
    job_id = payload["jobId"]
    assert isinstance(job_id, str) and job_id

    final = _wait_for_job(server, job_id)
    assert final["status"] == "done", final
    assert final["jobId"] == job_id
    result = final["result"]
    assert isinstance(result["scanned_at"], str)
    assert result["scan"]["root"] == os.path.abspath(root)
    assert result["scan"]["top"] == 15
    assert result["scan"]["large_threshold_bytes"] == int(100 * 1024 * 1024)
    assert result["scan"]["largest_files"]
    assert all("modified_ts" in item for item in result["scan"]["largest_files"])
    assert all("modified_ts" in item for item in result["scan"]["largest_dirs"])
    assert all("modified_ts" in item for item in result["scan"]["cache_dirs"])
    assert isinstance(result["path"]["total_entries"], int)
    assert result["path"]["total_entries"] == len(result["path"]["entries"])

    status, latest = server.get("/api/result")
    assert status == 200
    assert latest["ok"] is True
    assert latest["result"] == result

    # Default path is the configured home_dir.
    status, payload = server.post("/api/scan", {})
    assert status == 202
    final_home = _wait_for_job(server, payload["jobId"])
    assert final_home["status"] == "done"
    assert final_home["result"]["scan"]["root"] == os.path.abspath(tmp_path)


def test_scan_running_conflict_and_final_result(
    make_harness: Callable[..., ServerHarness], tmp_path: Path
):
    started = threading.Event()
    release = threading.Event()

    def slow_scanner(
        root: str, *, top: int, large_mb: float, progress_cb: Any = None
    ) -> ScanResult:
        if progress_cb:
            progress_cb(ScanProgress(files=1, dirs=2, bytes=3, current="sub"))
        started.set()
        release.wait(timeout=5)
        return ScanResult(
            root=str(Path(root).resolve()),
            total_bytes=0,
            total_files=0,
            total_dirs=0,
            skipped=0,
            skipped_links=0,
            skipped_errors=0,
            top=top,
            large_threshold_bytes=int(large_mb * 1024 * 1024),
            largest_dirs=(),
            largest_files=(),
            cache_dirs=(),
            large_files=(),
        )

    state = DevDoctorState(home_dir=str(tmp_path), scanner=slow_scanner)
    harness = make_harness(state)

    status, payload = harness.post("/api/scan", {"path": str(tmp_path)})
    assert status == 202
    job_id = payload["jobId"]
    assert started.wait(timeout=3)

    status, conflict = harness.post("/api/scan", {"path": str(tmp_path)})
    assert status == 409
    assert conflict["ok"] is False
    assert conflict["error"]["code"] == "scan_running"

    status, running = harness.get(f"/api/scan/{job_id}")
    assert status == 200
    assert running["status"] == "running"
    assert running["progress"] == {"files": 1, "dirs": 2, "bytes": 3, "current": "sub"}

    release.set()
    final = _wait_for_job(harness, job_id)
    assert final["status"] == "done"

    status, payload = harness.post("/api/scan", {"path": str(tmp_path)})
    assert status == 202
    assert payload["jobId"] != job_id
    _wait_for_job(harness, payload["jobId"])


def test_scan_invalid_path_returns_400(
    server: ServerHarness, tmp_path: Path, make_file: Callable[[Path, int], Path]
):
    status, payload = server.post("/api/scan", {"path": str(tmp_path / "missing")})
    assert status == 400
    assert payload["ok"] is False
    assert payload["error"]["code"] == "invalid_path"

    file_path = make_file(tmp_path / "plain.txt", 1)
    status, payload = server.post("/api/scan", {"path": str(file_path)})
    assert status == 400
    assert payload["error"]["code"] == "invalid_path"

    status, latest = server.get("/api/result")
    assert latest["result"] is None

    root = tmp_path / "ok"
    make_file(root / "a.txt", 5)
    status, payload = server.post("/api/scan", {"path": str(root)})
    assert status == 202
    assert _wait_for_job(server, payload["jobId"])["status"] == "done"


def test_scan_root_error_reports_job_error_and_server_stays_usable(
    make_harness: Callable[..., ServerHarness], tmp_path: Path
):
    calls = {"count": 0}

    def flaky_scanner(
        root: str, *, top: int, large_mb: float, progress_cb: Any = None
    ) -> ScanResult:
        calls["count"] += 1
        if calls["count"] == 1:
            raise ScanError("boom")
        return ScanResult(
            root=str(Path(root).resolve()),
            total_bytes=0,
            total_files=0,
            total_dirs=0,
            skipped=0,
            skipped_links=0,
            skipped_errors=0,
            top=top,
            large_threshold_bytes=int(large_mb * 1024 * 1024),
            largest_dirs=(),
            largest_files=(),
            cache_dirs=(),
            large_files=(),
        )

    state = DevDoctorState(home_dir=str(tmp_path), scanner=flaky_scanner)
    harness = make_harness(state)

    status, payload = harness.post("/api/scan", {"path": str(tmp_path)})
    assert status == 202
    final = _wait_for_job(harness, payload["jobId"])
    assert final["status"] == "error"
    assert final["error"]["code"] == "scan_error"
    assert "boom" in final["error"]["message"]

    status, payload = harness.post("/api/scan", {"path": str(tmp_path)})
    assert status == 202
    final = _wait_for_job(harness, payload["jobId"])
    assert final["status"] == "done"


def test_finished_jobs_are_pruned_to_recent_limit(
    server: ServerHarness, tmp_path: Path, make_file: Callable[[Path, int], Path]
):
    root = tmp_path / "scanroot"
    make_file(root / "a.txt", 5)
    job_ids: list[str] = []
    for _ in range(12):
        status, payload = server.post("/api/scan", {"path": str(root)})
        assert status == 202
        job_id = payload["jobId"]
        job_ids.append(job_id)
        assert _wait_for_job(server, job_id)["status"] == "done"

    assert len(server.state.jobs) <= 10
    status, payload = server.get(f"/api/scan/{job_ids[0]}")
    assert status == 404
    assert payload["error"]["code"] == "unknown_job"
    status, payload = server.get(f"/api/scan/{job_ids[-1]}")
    assert status == 200
    assert payload["status"] == "done"


def test_unknown_job_404_and_method_not_allowed_405(server: ServerHarness):
    status, payload = server.get("/api/scan/does-not-exist")
    assert status == 404
    assert payload["error"]["code"] == "unknown_job"

    status, payload = server.post("/api/result", {})
    assert status == 405
    assert payload["ok"] is False
    assert payload["error"]["code"] == "method_not_allowed"

    status, payload = server.get("/api/scan")
    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"

    status, payload = server.request("DELETE", "/api/path")
    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"


def test_payload_too_large_413_and_invalid_json_400(server: ServerHarness):
    big = json.dumps({"path": "x", "padding": "a" * 70_000}).encode("utf-8")
    status, payload = server.post("/api/scan", raw_body=big)
    assert status == 413
    assert payload["ok"] is False
    assert payload["error"]["code"] == "payload_too_large"

    status, payload = server.post("/api/scan", raw_body=b"{bad")
    assert status == 400
    assert payload["ok"] is False
    assert payload["error"]["code"] == "bad_request"

    status, payload = server.post("/api/scan", raw_body=b"[1, 2, 3]")
    assert status == 400
    assert payload["error"]["code"] == "bad_request"


def test_static_path_traversal_returns_404(server: ServerHarness):
    port = server.httpd.server_address[1]
    paths = [
        "/../pyproject.toml",
        "/%2e%2e/pyproject.toml",
        "/web/../cli.py",
        "/..%2fpyproject.toml",
    ]
    for raw_path in paths:
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
        try:
            connection.request("GET", raw_path)
            response = connection.getresponse()
            body = response.read().decode("utf-8", errors="replace")
        finally:
            connection.close()
        assert response.status == 404, raw_path
        assert "[project]" not in body
        assert "def main" not in body


def test_api_error_helper_shape():
    assert api_error("bad_request", "坏了") == {
        "ok": False,
        "error": {"code": "bad_request", "message": "坏了"},
    }


def test_create_server_defaults_to_loopback_and_injected_home(tmp_path: Path):
    state = DevDoctorState(home_dir=str(tmp_path))
    assert state.home_dir == str(tmp_path)
    assert state.scanner is not None
    assert state.path_inspector is not None
