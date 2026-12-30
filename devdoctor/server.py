"""Local loopback HTTP server, scan job manager and JSON API for devdoctor."""

from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from devdoctor import llm
from devdoctor.pathenv import inspect_path
from devdoctor.scan import DEFAULT_LARGE_MB, ScanError, ScanProgress, scan_path

MAX_BODY_BYTES = 65_536
MAX_DRAIN_BYTES = MAX_BODY_BYTES * 16
MAX_FINISHED_JOBS = 10
UI_TOP = 15
_WEB_DIR = Path(__file__).with_name("web")
_STATIC_ROUTES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}


def api_error(code: str, message: str) -> dict[str, Any]:
    """Return the uniform API error envelope."""
    return {"ok": False, "error": {"code": code, "message": message}}


def http_status_for_llm_error(exc: llm.LLMError) -> int:
    """Map an LLM error code to an HTTP status for the local API."""
    if exc.code in ("not_configured", "bad_model_output"):
        return 400
    if exc.code == "timeout":
        return 504
    return 502


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


class _HTTPError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class DevDoctorState:
    """In-memory state shared by the HTTP handler and scan worker threads."""

    def __init__(
        self,
        *,
        scanner: Any = scan_path,
        path_inspector: Any = inspect_path,
        home_dir: str | None = None,
        llm_diagnose: Any = None,
        llm_explain: Any = None,
    ) -> None:
        self.lock = threading.RLock()
        self.jobs: dict[str, dict[str, Any]] = {}
        self.current_job_id: str | None = None
        self.last_result: dict[str, Any] | None = None
        self.scanner = scanner
        self.path_inspector = path_inspector
        self.home_dir = str(Path.home()) if home_dir is None else home_dir
        self.llm_diagnose = llm_diagnose
        self.llm_explain = llm_explain


def _prune_jobs_locked(state: DevDoctorState) -> None:
    """Keep only the most recent finished jobs (plus any running job)."""
    finished = [
        job_id for job_id, job in state.jobs.items() if job.get("status") != "running"
    ]
    excess = len(finished) - MAX_FINISHED_JOBS
    if excess > 0:
        for job_id in finished[:excess]:
            state.jobs.pop(job_id, None)


def _set_job_error(state: DevDoctorState, job_id: str, code: str, message: str) -> None:
    with state.lock:
        job = state.jobs.get(job_id)
        if job is not None:
            job["status"] = "error"
            job["error"] = {"code": code, "message": message}
        if state.current_job_id == job_id:
            state.current_job_id = None
        _prune_jobs_locked(state)


def _run_scan_job(state: DevDoctorState, job_id: str, path: str) -> None:
    def progress_cb(progress: ScanProgress) -> None:
        with state.lock:
            job = state.jobs.get(job_id)
            if job is not None and job["status"] == "running":
                job["progress"] = {
                    "files": progress.files,
                    "dirs": progress.dirs,
                    "bytes": progress.bytes,
                    "current": progress.current,
                }

    try:
        scan_result = state.scanner(
            path, top=UI_TOP, large_mb=DEFAULT_LARGE_MB, progress_cb=progress_cb
        )
        path_result = state.path_inspector()
        result = {
            "scanned_at": _utc_now_iso(),
            "scan": scan_result.to_dict(),
            "path": path_result.to_dict(),
        }
    except ScanError as exc:
        _set_job_error(state, job_id, "scan_error", str(exc))
        return
    except Exception as exc:  # noqa: BLE001 - reported to the client as an error job
        _set_job_error(state, job_id, "internal_error", f"扫描时发生内部错误：{exc}")
        return

    with state.lock:
        state.last_result = result
        job = state.jobs.get(job_id)
        if job is not None:
            job["status"] = "done"
            job["result"] = result
        if state.current_job_id == job_id:
            state.current_job_id = None
        _prune_jobs_locked(state)


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    @property
    def state(self) -> DevDoctorState:
        return self.server.state  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Never log request details or headers (API keys must never leak).
        pass

    def do_GET(self) -> None:  # noqa: N802
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._handle("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle("PATCH")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._handle("OPTIONS")

    def _handle(self, method: str) -> None:
        path = urlsplit(self.path).path
        try:
            self._dispatch(method, path)
        except _HTTPError as exc:
            self.close_connection = True
            self._send_json(exc.status, api_error(exc.code, exc.message))
        except Exception:  # noqa: BLE001 - never leak tracebacks to the client
            self.close_connection = True
            self._send_json(500, api_error("internal_error", "服务器内部错误。"))

    def _dispatch(self, method: str, path: str) -> None:
        if path in _STATIC_ROUTES:
            if method != "GET":
                raise _HTTPError(405, "method_not_allowed", f"方法 {method} 不被允许。")
            filename, content_type = _STATIC_ROUTES[path]
            self._send_static(filename, content_type)
            return

        if path == "/api/path":
            if method != "GET":
                raise _HTTPError(405, "method_not_allowed", f"方法 {method} 不被允许。")
            try:
                inspection = self.state.path_inspector()
                data = inspection.to_dict()
            except OSError as exc:
                raise _HTTPError(500, "internal_error", f"无法检查 PATH：{exc}") from None
            self._send_json(200, {"ok": True, "path": data})
            return

        if path == "/api/result":
            if method != "GET":
                raise _HTTPError(405, "method_not_allowed", f"方法 {method} 不被允许。")
            with self.state.lock:
                result = self.state.last_result
            self._send_json(200, {"ok": True, "result": result})
            return

        if path == "/api/scan":
            if method != "POST":
                raise _HTTPError(405, "method_not_allowed", f"方法 {method} 不被允许。")
            self._handle_scan()
            return

        if path.startswith("/api/scan/"):
            job_id = path[len("/api/scan/") :]
            if not job_id or "/" in job_id:
                raise _HTTPError(404, "not_found", "接口不存在。")
            if method != "GET":
                raise _HTTPError(405, "method_not_allowed", f"方法 {method} 不被允许。")
            self._handle_job(job_id)
            return

        if path == "/api/config":
            if method == "GET":
                self._send_json(200, {"ok": True, "llm": llm.public_config()})
            elif method == "PUT":
                self._handle_config_put()
            else:
                raise _HTTPError(405, "method_not_allowed", f"方法 {method} 不被允许。")
            return

        if path == "/api/diagnose":
            if method != "POST":
                raise _HTTPError(405, "method_not_allowed", f"方法 {method} 不被允许。")
            self._handle_diagnose()
            return

        if path == "/api/explain":
            if method != "POST":
                raise _HTTPError(405, "method_not_allowed", f"方法 {method} 不被允许。")
            self._handle_explain()
            return

        raise _HTTPError(404, "not_found", "接口不存在。")

    def _handle_scan(self) -> None:
        body = self._read_json_object()
        raw_path = body.get("path")
        if raw_path is None or raw_path == "":
            raw_path = self.state.home_dir
        elif not isinstance(raw_path, str):
            raise _HTTPError(400, "invalid_path", "扫描路径无效。")
        expanded = os.path.abspath(os.path.expandvars(os.path.expanduser(raw_path)))
        if not os.path.isdir(expanded):
            raise _HTTPError(400, "invalid_path", f"扫描路径不存在或不是目录：{expanded}")

        with self.state.lock:
            current = self.state.jobs.get(self.state.current_job_id or "")
            if current is not None and current.get("status") == "running":
                raise _HTTPError(409, "scan_running", "上一次体检还在进行中，请稍候。")
            job_id = uuid.uuid4().hex
            self.state.jobs[job_id] = {
                "jobId": job_id,
                "status": "running",
                "progress": {"files": 0, "dirs": 0, "bytes": 0, "current": ""},
            }
            self.state.current_job_id = job_id

        thread = threading.Thread(
            target=_run_scan_job,
            args=(self.state, job_id, expanded),
            daemon=True,
        )
        thread.start()
        self._send_json(202, {"ok": True, "jobId": job_id})

    def _handle_job(self, job_id: str) -> None:
        with self.state.lock:
            job = self.state.jobs.get(job_id)
            if job is None:
                raise _HTTPError(404, "unknown_job", "找不到该扫描任务。")
            payload: dict[str, Any] = {
                "ok": True,
                "jobId": job_id,
                "status": job["status"],
                "progress": dict(job["progress"]),
            }
            if job["status"] == "done":
                payload["result"] = job.get("result")
            elif job["status"] == "error":
                payload["error"] = job.get("error")
        self._send_json(200, payload)

    def _handle_config_put(self) -> None:
        body = self._read_json_object()
        base_url = body.get("base_url")
        model = body.get("model")
        if not isinstance(base_url, str) or not isinstance(model, str):
            raise _HTTPError(400, "invalid_config", "缺少 API 地址或模型。")
        api_key = body.get("api_key")
        if api_key is not None and not isinstance(api_key, str):
            raise _HTTPError(400, "invalid_config", "API Key 必须是文本。")
        clear_api_key = body.get("clear_api_key", False)
        if not isinstance(clear_api_key, bool):
            raise _HTTPError(400, "invalid_config", "clear_api_key 必须是布尔值。")
        try:
            saved = llm.save_config(
                base_url, model, api_key=api_key, clear_api_key=clear_api_key
            )
        except ValueError as exc:
            raise _HTTPError(400, "invalid_config", str(exc)) from None
        self._send_json(200, {"ok": True, "llm": saved})

    def _handle_diagnose(self) -> None:
        self._read_body()  # enforce the request-size limit and drain the body
        with self.state.lock:
            result = self.state.last_result
            home = self.state.home_dir
        if result is None:
            raise _HTTPError(400, "no_scan", "还没有体检结果，请先开始体检。")
        diagnose_fn = self.state.llm_diagnose or llm.diagnose
        try:
            diagnosis = diagnose_fn(result, home=home)
        except llm.LLMError as exc:
            raise _HTTPError(http_status_for_llm_error(exc), exc.code, exc.message) from None
        self._send_json(200, {"ok": True, "diagnosis": diagnosis})

    def _handle_explain(self) -> None:
        body = self._read_json_object()
        valid_kinds = {"dir", "cache", "file", "path_entry"}
        name = body.get("name")
        item_path = body.get("path")
        kind = body.get("kind")
        if not isinstance(name, str) or not name.strip():
            raise _HTTPError(400, "invalid_request", "缺少条目名称。")
        if not isinstance(item_path, str) or not item_path.strip():
            raise _HTTPError(400, "invalid_request", "缺少条目路径。")
        if not isinstance(kind, str) or kind not in valid_kinds:
            raise _HTTPError(400, "invalid_request", "条目类型无效。")

        item: dict[str, Any] = {"name": name, "path": item_path, "kind": kind}
        size_bytes = body.get("size_bytes")
        if size_bytes is not None:
            if isinstance(size_bytes, bool) or not isinstance(size_bytes, int):
                raise _HTTPError(400, "invalid_request", "size_bytes 必须是整数。")
            item["size_bytes"] = size_bytes
        modified_days = body.get("modified_days")
        if modified_days is not None:
            if isinstance(modified_days, bool) or not isinstance(modified_days, int):
                raise _HTTPError(400, "invalid_request", "modified_days 必须是整数。")
            item["modified_days"] = modified_days
        extra = body.get("extra")
        if extra is not None:
            if not isinstance(extra, str):
                raise _HTTPError(400, "invalid_request", "extra 必须是文本。")
            item["extra"] = extra

        with self.state.lock:
            home = self.state.home_dir
        explain_fn = self.state.llm_explain or llm.explain_item
        try:
            explained = explain_fn(item, home=home)
        except llm.LLMError as exc:
            raise _HTTPError(http_status_for_llm_error(exc), exc.code, exc.message) from None
        self._send_json(
            200,
            {
                "ok": True,
                "explanation": explained.get("explanation", ""),
                "model": explained.get("model", ""),
            },
        )

    def _read_body(self) -> bytes:
        length_header = self.headers.get("Content-Length")
        if length_header is None:
            return b""
        try:
            length = int(length_header)
        except ValueError:
            raise _HTTPError(400, "bad_request", "Content-Length 无效。") from None
        if length < 0:
            raise _HTTPError(400, "bad_request", "Content-Length 无效。")
        if length > MAX_BODY_BYTES:
            if length <= MAX_DRAIN_BYTES:
                remaining = length
                while remaining > 0:
                    chunk = self.rfile.read(min(remaining, 65_536))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            raise _HTTPError(413, "payload_too_large", "请求体过大（上限 64 KB）。")
        if length == 0:
            return b""
        return self.rfile.read(length)

    def _read_json_object(self) -> dict[str, Any]:
        raw = self._read_body()
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise _HTTPError(400, "bad_request", "请求内容不是合法的 JSON。") from None
        if not isinstance(data, dict):
            raise _HTTPError(400, "bad_request", "请求内容必须是 JSON 对象。")
        return data

    def _send_static(self, filename: str, content_type: str) -> None:
        try:
            data = (_WEB_DIR / filename).read_bytes()
        except OSError:
            raise _HTTPError(404, "not_found", "静态资源不存在。") from None
        self._send_bytes(200, data, content_type)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        if status >= 400:
            self.close_connection = True
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _send_bytes(self, status: int, body: bytes, content_type: str) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if self.close_connection:
                self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
        except OSError:
            pass


class DevDoctorHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, server_address: tuple[str, int], handler: type[Handler], state: Any):
        super().__init__(server_address, handler)
        self.state = state


def create_server(
    *,
    host: str = "127.0.0.1",
    port: int = 0,
    state: DevDoctorState | None = None,
) -> DevDoctorHTTPServer:
    """Create and bind the loopback HTTP server (does not start serving)."""
    return DevDoctorHTTPServer((host, port), Handler, state or DevDoctorState())
