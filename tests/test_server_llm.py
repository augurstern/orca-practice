from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from devdoctor import llm
from devdoctor.llm import LLMError
from devdoctor.server import DevDoctorState, create_server


class LLMStub:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.status = 200
        self.content: str = json.dumps(
            {
                "summary": "整体还算健康，缓存可以清理。",
                "recommendations": [
                    {
                        "target": "~/.cache",
                        "title": "清理缓存",
                        "action": "手动清理缓存目录",
                        "reclaimable": "2.0 KB",
                        "risk": "safe",
                        "reason": "缓存可重建。",
                    }
                ],
                "dont_touch": [{"target": "~/.ssh", "reason": "密钥"}],
                "habits": ["定期体检。"],
            },
            ensure_ascii=False,
        )
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", "0") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    parsed = json.loads(raw.decode("utf-8")) if raw else None
                except ValueError:
                    parsed = None
                owner.requests.append(
                    {
                        "path": self.path,
                        "headers": dict(self.headers),
                        "body": parsed,
                    }
                )
                payload = json.dumps(
                    {"choices": [{"message": {"content": owner.content}}]},
                    ensure_ascii=False,
                ).encode("utf-8")
                try:
                    self.send_response(owner.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except OSError:
                    pass

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        )

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}/v1"

    def start(self) -> LLMStub:
        self.thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def stub() -> Iterator[LLMStub]:
    server = LLMStub().start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture(autouse=True)
def llm_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config_root = tmp_path / "cfg"
    monkeypatch.setenv("DEVDOCTOR_CONFIG_DIR", str(config_root))
    for name in (
        "DEVDOCTOR_LLM_API_KEY",
        "DEVDOCTOR_LLM_BASE_URL",
        "DEVDOCTOR_LLM_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
    return config_root


class Harness:
    def __init__(self, state: DevDoctorState) -> None:
        self.httpd = create_server(port=0, state=state)
        self.thread = threading.Thread(
            target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        )
        self.thread.start()
        host, port = self.httpd.server_address[:2]
        self.base = f"http://{host}:{port}"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)

    def request(
        self,
        method: str,
        path: str,
        body: Any = None,
        *,
        raw_body: bytes | None = None,
    ) -> tuple[int, dict[str, Any], str]:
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
            with urllib.request.urlopen(request, timeout=10) as response:
                raw = response.read()
                status = response.status
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            status = exc.code
        text = raw.decode("utf-8")
        return status, json.loads(text), text

    def get(self, path: str) -> tuple[int, dict[str, Any], str]:
        return self.request("GET", path)

    def post(self, path: str, body: Any = None) -> tuple[int, dict[str, Any], str]:
        return self.request("POST", path, body)

    def put(self, path: str, body: Any = None) -> tuple[int, dict[str, Any], str]:
        return self.request("PUT", path, body)

    def scan(self, root: Path) -> dict[str, Any]:
        status, payload, _ = self.post("/api/scan", {"path": str(root)})
        assert status == 202, payload
        job_id = payload["jobId"]
        deadline = time.time() + 5
        while time.time() < deadline:
            status, job, _ = self.get(f"/api/scan/{job_id}")
            assert status == 200
            if job["status"] != "running":
                assert job["status"] == "done", job
                return job["result"]
            time.sleep(0.02)
        raise AssertionError("scan timeout")


@pytest.fixture
def harness(tmp_path: Path) -> Iterator[Harness]:
    state = DevDoctorState(home_dir=str(tmp_path))
    instance = Harness(state)
    try:
        yield instance
    finally:
        instance.close()


def _make_tree(tmp_path: Path) -> Path:
    root = tmp_path / "scanroot"
    (root / ".cache").mkdir(parents=True)
    (root / ".cache" / "blob.bin").write_bytes(b"x" * 2048)
    (root / "notes.txt").write_bytes(b"hello world")
    return root


# --------------------------------------------------------------------------- config


def test_config_get_without_key_and_put_never_returns_key(harness: Harness):
    status, payload, _ = harness.get("/api/config")
    assert status == 200
    assert payload["ok"] is True
    assert payload["llm"]["base_url"] == "https://api.openai.com/v1"
    assert payload["llm"]["model"] == "gpt-4o-mini"
    assert payload["llm"]["has_api_key"] is False

    status, payload, text = harness.put(
        "/api/config",
        {
            "base_url": "http://127.0.0.1:9/v1/",
            "model": "stub-model",
            "api_key": "sk-secret-123",
            "unknown_field": "ignored",
        },
    )
    assert status == 200
    assert payload["ok"] is True
    assert payload["llm"] == {
        "base_url": "http://127.0.0.1:9/v1",
        "model": "stub-model",
        "has_api_key": True,
    }
    assert "sk-secret-123" not in text

    status, payload, text = harness.get("/api/config")
    assert status == 200
    assert payload["llm"]["has_api_key"] is True
    assert "sk-secret-123" not in text


def test_config_put_empty_key_keeps_old_and_clear_removes(harness: Harness):
    status, _, _ = harness.put(
        "/api/config",
        {"base_url": "http://127.0.0.1:9/v1", "model": "m1", "api_key": "sk-old"},
    )
    assert status == 200

    status, payload, _ = harness.put(
        "/api/config", {"base_url": "http://127.0.0.1:9/v1", "model": "m2"}
    )
    assert status == 200
    assert payload["llm"]["has_api_key"] is True
    assert payload["llm"]["model"] == "m2"

    status, payload, _ = harness.put(
        "/api/config",
        {"base_url": "http://127.0.0.1:9/v1", "model": "m2", "api_key": ""},
    )
    assert status == 200
    assert payload["llm"]["has_api_key"] is True

    status, payload, _ = harness.put(
        "/api/config",
        {
            "base_url": "http://127.0.0.1:9/v1",
            "model": "m2",
            "clear_api_key": True,
        },
    )
    assert status == 200
    assert payload["llm"]["has_api_key"] is False


def test_config_put_invalid_returns_400_and_writes_nothing(
    harness: Harness, llm_env: Path
):
    config_file = llm_env / "config.json"
    cases = [
        {"base_url": "ftp://x", "model": "m"},
        {"base_url": "http://x/v1", "model": "  "},
        {"model": "m"},
        {"base_url": "http://x/v1"},
        {"base_url": "http://[", "model": "m"},
        {"base_url": "http://a b", "model": "m"},
        {"base_url": "http://:8080", "model": "m"},
    ]
    for body in cases:
        status, payload, _ = harness.put("/api/config", body)
        assert status == 400, body
        assert payload["ok"] is False
        assert payload["error"]["code"] == "invalid_config"
        assert payload["error"]["message"]
        assert not config_file.exists()

    # An existing valid config is not modified by an invalid update.
    status, _, _ = harness.put(
        "/api/config",
        {"base_url": "https://ok.example/v1", "model": "ok", "api_key": "sk-old"},
    )
    assert status == 200
    before = config_file.read_text(encoding="utf-8")
    status, payload, _ = harness.put(
        "/api/config", {"base_url": "ftp://bad", "model": "new"}
    )
    assert status == 400
    assert config_file.read_text(encoding="utf-8") == before


def test_config_corrupt_file_is_treated_as_defaults(
    harness: Harness, llm_env: Path
):
    llm_env.mkdir(parents=True, exist_ok=True)
    (llm_env / "config.json").write_text("{corrupt", encoding="utf-8")
    status, payload, _ = harness.get("/api/config")
    assert status == 200
    assert payload["llm"] == {
        "base_url": "https://api.openai.com/v1",
        "model": "gpt-4o-mini",
        "has_api_key": False,
    }


# --------------------------------------------------------------------------- diagnose


@pytest.mark.parametrize("bad_base_url", ["http://[", "http://a b", "http://:8080"])
def test_diagnose_malformed_base_url_from_config_returns_502_not_500(
    harness: Harness, llm_env: Path, tmp_path: Path, bad_base_url: str
):
    llm_env.mkdir(parents=True, exist_ok=True)
    (llm_env / "config.json").write_text(
        json.dumps(
            {
                "llm": {
                    "base_url": bad_base_url,
                    "model": "stub-model",
                    "api_key": "sk-secret-file",
                }
            }
        ),
        encoding="utf-8",
    )
    root = _make_tree(tmp_path)
    harness.scan(root)

    status, payload, text = harness.post("/api/diagnose")

    assert status == 502, payload
    assert payload["ok"] is False
    assert payload["error"]["code"] == "network_error"
    assert "接口地址格式不正确" in payload["error"]["message"]
    assert "sk-secret-file" not in text


def test_explain_malformed_base_url_from_env_returns_502_not_500(
    harness: Harness, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("DEVDOCTOR_LLM_API_KEY", "sk-secret-env")
    monkeypatch.setenv("DEVDOCTOR_LLM_BASE_URL", "http://:8080")
    monkeypatch.setenv("DEVDOCTOR_LLM_MODEL", "stub-model")

    status, payload, text = harness.post(
        "/api/explain",
        {"name": "x", "path": "/tmp/x", "kind": "file"},
    )

    assert status == 502, payload
    assert payload["ok"] is False
    assert payload["error"]["code"] == "network_error"
    assert "接口地址格式不正确" in payload["error"]["message"]
    assert "sk-secret-env" not in text


def test_diagnose_without_scan_400_no_scan(harness: Harness):
    status, payload, _ = harness.post("/api/diagnose")
    assert status == 400
    assert payload["ok"] is False
    assert payload["error"]["code"] == "no_scan"
    assert payload["error"]["message"]


def test_diagnose_end_to_end_with_stub_llm(
    harness: Harness,
    stub: LLMStub,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setenv("DEVDOCTOR_LLM_API_KEY", "sk-test")
    monkeypatch.setenv("DEVDOCTOR_LLM_BASE_URL", stub.url)
    monkeypatch.setenv("DEVDOCTOR_LLM_MODEL", "stub-model")
    root = _make_tree(tmp_path)
    harness.scan(root)

    status, payload, text = harness.post("/api/diagnose")

    assert status == 200, payload
    assert payload["ok"] is True
    diagnosis = payload["diagnosis"]
    assert diagnosis["summary"]
    assert len(diagnosis["recommendations"]) <= 6
    assert diagnosis["model"] == "stub-model"
    assert diagnosis["generated_at"]
    assert "sk-test" not in text

    assert len(stub.requests) == 1
    messages = stub.requests[0]["body"]["messages"]
    user_content = messages[1]["content"]
    home = str(tmp_path)
    assert "~" in user_content
    assert home not in user_content
    assert json.dumps(home)[1:-1] not in user_content
    # The API response itself keeps the real absolute path.
    status, latest, text = harness.get("/api/result")
    assert status == 200
    assert latest["result"]["scan"]["root"] == os.path.abspath(root)
    assert home in latest["result"]["scan"]["root"]


@pytest.mark.parametrize(
    ("stub_status", "stub_content", "expected_http", "expected_code"),
    [
        (401, None, 502, "auth_error"),
        (404, None, 502, "not_found"),
        (429, None, 502, "rate_limited"),
        (500, None, 502, "bad_response"),
        (200, "not json at all", 400, "bad_model_output"),
    ],
)
def test_diagnose_maps_llm_errors(
    harness: Harness,
    stub: LLMStub,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stub_status: int,
    stub_content: str | None,
    expected_http: int,
    expected_code: str,
):
    monkeypatch.setenv("DEVDOCTOR_LLM_API_KEY", "sk-test")
    monkeypatch.setenv("DEVDOCTOR_LLM_BASE_URL", stub.url)
    monkeypatch.setenv("DEVDOCTOR_LLM_MODEL", "stub-model")
    root = _make_tree(tmp_path)
    harness.scan(root)
    stub.status = stub_status
    if stub_content is not None:
        stub.content = stub_content

    status, payload, text = harness.post("/api/diagnose")

    assert status == expected_http, payload
    assert payload["ok"] is False
    assert payload["error"]["code"] == expected_code
    assert payload["error"]["message"]
    assert "sk-test" not in text


def test_diagnose_not_configured_and_injected_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    state = DevDoctorState(home_dir=str(tmp_path))
    harness = Harness(state)
    try:
        root = _make_tree(tmp_path)
        harness.scan(root)

        status, payload, _ = harness.post("/api/diagnose")
        assert status == 400
        assert payload["error"]["code"] == "not_configured"

        def timeout_diagnose(result: Any, *, home: str | None = None) -> dict[str, Any]:
            raise LLMError("timeout", "医生回复超时，请检查网络或稍后重试。")

        state.llm_diagnose = timeout_diagnose
        status, payload, _ = harness.post("/api/diagnose")
        assert status == 504
        assert payload["error"]["code"] == "timeout"
        assert "超时" in payload["error"]["message"]
    finally:
        harness.close()


def test_diagnose_llm_not_holding_state_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    state = DevDoctorState(home_dir=str(tmp_path))
    harness = Harness(state)
    try:
        root = _make_tree(tmp_path)
        harness.scan(root)
        lock_free = threading.Event()

        def check_diagnose(result: Any, *, home: str | None = None) -> dict[str, Any]:
            acquired = state.lock.acquire(blocking=False)
            if acquired:
                state.lock.release()
                lock_free.set()
            return {
                "summary": "ok",
                "recommendations": [],
                "dont_touch": [],
                "habits": [],
                "model": "fake",
                "generated_at": "now",
            }

        state.llm_diagnose = check_diagnose
        status, payload, _ = harness.post("/api/diagnose")
        assert status == 200
        assert payload["diagnosis"]["summary"] == "ok"
        assert lock_free.is_set()
    finally:
        harness.close()


# --------------------------------------------------------------------------- explain


def test_explain_validation_and_success(
    harness: Harness,
    stub: LLMStub,
    monkeypatch: pytest.MonkeyPatch,
):
    status, payload, _ = harness.post("/api/explain", {"name": "x", "kind": "file"})
    assert status == 400
    assert payload["ok"] is False
    assert payload["error"]["code"] == "invalid_request"

    status, payload, _ = harness.post(
        "/api/explain",
        {"name": "x", "path": "/a/x", "kind": "weird"},
    )
    assert status == 400
    assert payload["error"]["code"] == "invalid_request"

    status, payload, _ = harness.post(
        "/api/explain",
        {"name": "x", "path": "/a/x", "kind": "file", "size_bytes": "big"},
    )
    assert status == 400
    assert payload["error"]["code"] == "invalid_request"

    # Not configured maps to 400 not_configured.
    status, payload, _ = harness.post(
        "/api/explain",
        {"name": "x", "path": "/a/x", "kind": "file"},
    )
    assert status == 400
    assert payload["error"]["code"] == "not_configured"

    monkeypatch.setenv("DEVDOCTOR_LLM_API_KEY", "sk-test")
    monkeypatch.setenv("DEVDOCTOR_LLM_BASE_URL", stub.url)
    monkeypatch.setenv("DEVDOCTOR_LLM_MODEL", "stub-model")
    stub.content = "这是 Python 包缓存，可以删除，下次安装会重新下载。"

    status, payload, text = harness.post(
        "/api/explain",
        {
            "name": "node_modules",
            "path": "/home/user/projects/app/node_modules",
            "kind": "cache",
            "size_bytes": 123,
            "modified_days": 6,
            "extra": "来自大目录表",
        },
    )
    assert status == 200, payload
    assert payload == {
        "ok": True,
        "explanation": "这是 Python 包缓存，可以删除，下次安装会重新下载。",
        "model": "stub-model",
    }
    assert "sk-test" not in text
    assert len(stub.requests) == 1
    user_content = stub.requests[0]["body"]["messages"][1]["content"]
    assert "node_modules" in user_content
    assert "cache" in user_content
    assert "来自大目录表" in user_content


def test_explain_injected_error_mapping(tmp_path: Path):
    state = DevDoctorState(home_dir=str(tmp_path))
    harness = Harness(state)
    try:
        def fail_explain(item: Any, *, home: str | None = None) -> dict[str, Any]:
            raise LLMError("rate_limited", "请求太频繁或额度不足，请稍后再试。")

        state.llm_explain = fail_explain
        status, payload, _ = harness.post(
            "/api/explain",
            {"name": "x", "path": str(tmp_path / "x"), "kind": "dir"},
        )
        assert status == 502
        assert payload["ok"] is False
        assert payload["error"]["code"] == "rate_limited"

        state.llm_explain = lambda item, *, home=None: {
            "explanation": "ok",
            "model": "fake-model",
        }
        status, payload, _ = harness.post(
            "/api/explain",
            {"name": "x", "path": str(tmp_path / "x"), "kind": "path_entry"},
        )
        assert status == 200
        assert payload == {"ok": True, "explanation": "ok", "model": "fake-model"}
    finally:
        harness.close()


def test_llm_routes_method_not_allowed(harness: Harness):
    status, payload, _ = harness.request("DELETE", "/api/config")
    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"
    status, payload, _ = harness.request("GET", "/api/diagnose")
    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"
    status, payload, _ = harness.request("GET", "/api/explain")
    assert status == 405
    assert payload["error"]["code"] == "method_not_allowed"
    assert llm is not None
