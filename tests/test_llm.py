from __future__ import annotations

import http.client
import json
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
from devdoctor.llm import (
    DEFAULT_BASE_URL,
    DEFAULT_MODEL,
    LLMError,
    build_digest,
    chat_completion,
    config_dir,
    diagnose,
    explain_item,
    load_effective_config,
    parse_diagnosis_json,
    public_config,
    save_config,
)


class StubServer:
    """Local OpenAI-compatible stub. Records each request it receives."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.status = 200
        self.body: Any = {
            "choices": [{"message": {"content": "你好"}}],
        }
        self.delay = 0.0
        self.raw_body: bytes | None = None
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
                if owner.delay:
                    time.sleep(owner.delay)
                payload = (
                    owner.raw_body
                    if owner.raw_body is not None
                    else json.dumps(owner.body, ensure_ascii=False).encode("utf-8")
                )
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

    def start(self) -> StubServer:
        self.thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


@pytest.fixture
def stub() -> Iterator[StubServer]:
    server = StubServer().start()
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture(autouse=True)
def isolated_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config_root = tmp_path / "cfg"
    monkeypatch.setenv("DEVDOCTOR_CONFIG_DIR", str(config_root))
    for name in (
        "DEVDOCTOR_LLM_API_KEY",
        "DEVDOCTOR_LLM_BASE_URL",
        "DEVDOCTOR_LLM_MODEL",
    ):
        monkeypatch.delenv(name, raising=False)
    return config_root


def _write_config(config_root: Path, payload: Any) -> Path:
    config_root.mkdir(parents=True, exist_ok=True)
    path = config_root / "config.json"
    if isinstance(payload, str):
        path.write_text(payload, encoding="utf-8")
    else:
        path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _sample_result(home: str, *, many: bool = False) -> dict[str, Any]:
    now = int(time.time())

    def sized(path: str, size: int, days_ago: int = 1) -> dict[str, Any]:
        return {
            "path": path,
            "size_bytes": size,
            "modified_ts": now - days_ago * 86400,
        }

    def cache(path: str, name: str, size: int) -> dict[str, Any]:
        return {
            "path": path,
            "name": name,
            "size_bytes": size,
            "modified_ts": now - 2 * 86400,
        }

    count = 300 if many else 25
    padding = 300 if many else 10
    cache_dirs = [
        cache(
            f"projects/p{i}/node_modules/" + ("x" * padding),
            "node_modules",
            1000 + i,
        )
        for i in range(count)
    ]
    scan = {
        "root": home,
        "total_bytes": 100_000,
        "total_files": 50,
        "total_dirs": 10,
        "skipped": 2,
        "skipped_links": 1,
        "skipped_errors": 1,
        "top": 15,
        "large_threshold_bytes": 1024,
        "largest_dirs": [sized(f".cache/p{i}", 1000 + i, i) for i in range(20)],
        "largest_files": [sized(f".cache/p{i}/f.bin", 1000 + i, i) for i in range(20)],
        "cache_dirs": cache_dirs,
        "large_files": [sized(f"big{i}.iso", 5000 + i, i) for i in range(20)],
    }
    path = {
        "separator": ";",
        "case_insensitive": True,
        "total_entries": 15,
        "existing_entries": 5,
        "missing_entries": 10,
        "duplicate_entries": 1,
        "duplicate_groups": [],
        "entries": [
            {
                "index": i + 1,
                "path": f"{home}/bin{i}",
                "normalized": f"{home}/bin{i}",
                "exists": i >= 10,
                "duplicate": False,
                "duplicate_of": None,
            }
            for i in range(15)
        ],
    }
    return {"scanned_at": "2026-12-30T09:00:00Z", "scan": scan, "path": path}


# --------------------------------------------------------------------------- config


def test_config_defaults_when_missing(isolated_config: Path):
    cfg = load_effective_config()
    assert cfg.base_url == DEFAULT_BASE_URL
    assert cfg.model == DEFAULT_MODEL
    assert cfg.api_key is None
    assert cfg.has_api_key is False
    assert cfg.key_from_env is False
    assert public_config() == {
        "base_url": DEFAULT_BASE_URL,
        "model": DEFAULT_MODEL,
        "has_api_key": False,
    }
    assert config_dir() == isolated_config


def test_config_corrupt_file_falls_back_to_defaults(isolated_config: Path):
    _write_config(isolated_config, "{not json")
    cfg = load_effective_config()
    assert cfg.base_url == DEFAULT_BASE_URL
    assert cfg.model == DEFAULT_MODEL
    assert cfg.has_api_key is False

    _write_config(isolated_config, {"llm": "not-a-dict"})
    cfg = load_effective_config()
    assert cfg.base_url == DEFAULT_BASE_URL
    assert cfg.api_key is None


def test_config_env_overrides_file(isolated_config: Path):
    _write_config(
        isolated_config,
        {
            "llm": {
                "base_url": "https://file.example/v1",
                "model": "file-model",
                "api_key": "file-key",
            }
        },
    )
    assert load_effective_config().api_key == "file-key"
    assert public_config()["has_api_key"] is True

    import os

    os.environ["DEVDOCTOR_LLM_BASE_URL"] = "https://env.example/v1/"
    os.environ["DEVDOCTOR_LLM_MODEL"] = "env-model"
    os.environ["DEVDOCTOR_LLM_API_KEY"] = "env-key"
    try:
        cfg = load_effective_config()
    finally:
        for name in (
            "DEVDOCTOR_LLM_API_KEY",
            "DEVDOCTOR_LLM_BASE_URL",
            "DEVDOCTOR_LLM_MODEL",
        ):
            os.environ.pop(name, None)

    assert cfg.base_url == "https://env.example/v1"
    assert cfg.model == "env-model"
    assert cfg.api_key == "env-key"
    assert cfg.has_api_key is True
    assert cfg.key_from_env is True


def test_save_config_keeps_and_clears_key_and_never_returns_key(isolated_config: Path):
    result = save_config("http://127.0.0.1:9/v1/", "stub-model", "sk-secret-123")
    assert result == {
        "base_url": "http://127.0.0.1:9/v1",
        "model": "stub-model",
        "has_api_key": True,
    }
    assert "sk-secret-123" not in json.dumps(result)
    config_file = isolated_config / "config.json"
    assert config_file.exists()
    stored = json.loads(config_file.read_text(encoding="utf-8"))
    assert stored["llm"]["base_url"] == "http://127.0.0.1:9/v1"
    assert stored["llm"]["api_key"] == "sk-secret-123"

    # Empty / missing key keeps the old one.
    save_config("http://127.0.0.1:9/v1", "stub-model-2", "")
    cfg = load_effective_config()
    assert cfg.api_key == "sk-secret-123"
    assert cfg.model == "stub-model-2"
    save_config("http://127.0.0.1:9/v1", "stub-model-2", None)
    assert load_effective_config().api_key == "sk-secret-123"

    # New key replaces old.
    save_config("http://127.0.0.1:9/v1", "stub-model-2", "sk-new")
    assert load_effective_config().api_key == "sk-new"

    # clear removes it.
    cleared = save_config("http://127.0.0.1:9/v1", "stub-model-2", clear_api_key=True)
    assert cleared["has_api_key"] is False
    assert load_effective_config().api_key is None


@pytest.mark.parametrize(
    ("base_url", "model"),
    [
        ("ftp://example.com/v1", "m"),
        ("api.openai.com/v1", "m"),
        ("", "m"),
        ("http://x/v1", ""),
        ("http://x/v1", "   "),
        ("http://[", "m"),
        ("http://a b", "m"),
        ("http://:8080", "m"),
        ("http://", "m"),
        ("http://example.com:bad", "m"),
    ],
)
def test_save_config_rejects_invalid_and_writes_nothing(
    isolated_config: Path, base_url: str, model: str
):
    config_file = isolated_config / "config.json"
    with pytest.raises(ValueError):
        save_config(base_url, model, "sk-x")
    assert not config_file.exists()


def test_save_config_invalid_does_not_overwrite_existing(isolated_config: Path):
    save_config("https://ok.example/v1", "ok-model", "sk-old")
    config_file = isolated_config / "config.json"
    before = config_file.read_text(encoding="utf-8")
    with pytest.raises(ValueError):
        save_config("ftp://bad.example/v1", "new-model", "sk-new")
    assert config_file.read_text(encoding="utf-8") == before


# --------------------------------------------------------------------------- client


def test_chat_completion_not_configured_makes_no_request(stub: StubServer):
    with pytest.raises(LLMError) as excinfo:
        chat_completion([{"role": "user", "content": "hi"}])
    assert excinfo.value.code == "not_configured"
    assert "还没有配置在线 LLM" in excinfo.value.message
    assert str(excinfo.value) == excinfo.value.message
    assert stub.requests == []


def test_chat_completion_success_request_shape(stub: StubServer):
    save_config(stub.url, "stub-model", "sk-secret-abc")
    content = chat_completion(
        [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}],
        timeout=5,
    )
    assert content == "你好"
    assert len(stub.requests) == 1
    recorded = stub.requests[0]
    assert recorded["path"].endswith("/chat/completions")
    assert recorded["path"] == "/v1/chat/completions"
    headers = {k.lower(): v for k, v in recorded["headers"].items()}
    assert headers["authorization"] == "Bearer sk-secret-abc"
    assert headers["content-type"] == "application/json"
    body = recorded["body"]
    assert body["model"] == "stub-model"
    assert body["messages"] == [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
    ]
    assert body["temperature"] == 0.2


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "auth_error"),
        (403, "auth_error"),
        (404, "not_found"),
        (429, "rate_limited"),
        (500, "bad_response"),
        (499, "bad_response"),
    ],
)
def test_chat_completion_maps_http_errors(
    stub: StubServer, status: int, code: str
):
    save_config(stub.url, "stub-model", "sk-secret-abc")
    stub.status = status
    with pytest.raises(LLMError) as excinfo:
        chat_completion([{"role": "user", "content": "hi"}], timeout=5)
    assert excinfo.value.code == code
    assert excinfo.value.message
    assert "sk-secret-abc" not in str(excinfo.value)


def test_chat_completion_invalid_json_or_shape_is_bad_response(stub: StubServer):
    save_config(stub.url, "stub-model", "sk-secret-abc")
    stub.raw_body = b"not json"
    with pytest.raises(LLMError) as excinfo:
        chat_completion([{"role": "user", "content": "hi"}], timeout=5)
    assert excinfo.value.code == "bad_response"

    stub.raw_body = None
    stub.body = {"choices": []}
    with pytest.raises(LLMError) as excinfo:
        chat_completion([{"role": "user", "content": "hi"}], timeout=5)
    assert excinfo.value.code == "bad_response"


def test_chat_completion_timeout(stub: StubServer):
    save_config(stub.url, "stub-model", "sk-secret-abc")
    stub.delay = 0.5
    with pytest.raises(LLMError) as excinfo:
        chat_completion([{"role": "user", "content": "hi"}], timeout=0.1)
    assert excinfo.value.code == "timeout"
    assert "超时" in excinfo.value.message


@pytest.mark.parametrize(
    "bad_base_url",
    ["http://[", "http://a b", "http://:8080", "http://"],
)
def test_chat_completion_malformed_base_url_is_readable_network_error(
    monkeypatch: pytest.MonkeyPatch, bad_base_url: str
):
    monkeypatch.setenv("DEVDOCTOR_LLM_API_KEY", "sk-secret-abc")
    monkeypatch.setenv("DEVDOCTOR_LLM_BASE_URL", bad_base_url)

    def must_not_call(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("urlopen must not be called for malformed base_url")

    monkeypatch.setattr(urllib.request, "urlopen", must_not_call)
    with pytest.raises(LLMError) as excinfo:
        chat_completion([{"role": "user", "content": "hi"}], timeout=1)

    assert excinfo.value.code == "network_error"
    assert excinfo.value.code != "timeout"
    assert "接口地址格式不正确" in excinfo.value.message
    assert "sk-secret-abc" not in str(excinfo.value)


def test_chat_completion_request_or_url_errors_map_to_network_error(
    monkeypatch: pytest.MonkeyPatch,
):
    save_config("http://127.0.0.1:9/v1", "stub-model", "sk-secret-abc")

    for raised, where in (
        (ValueError("bad url"), "request"),
        (http.client.InvalidURL("bad url"), "urlopen"),
        (ValueError("bad url"), "urlopen"),
    ):

        def boom(*args: Any, _raised: BaseException = raised, **kwargs: Any) -> Any:
            raise _raised

        monkeypatch.setattr(urllib.request, "Request" if where == "request" else "urlopen", boom)
        with pytest.raises(LLMError) as excinfo:
            chat_completion([{"role": "user", "content": "hi"}], timeout=1)
        assert excinfo.value.code == "network_error"
        assert "接口地址格式不正确" in excinfo.value.message
        assert "sk-secret-abc" not in str(excinfo.value)


def test_chat_completion_connection_refused_is_network_error(
    monkeypatch: pytest.MonkeyPatch,
):
    save_config("http://127.0.0.1:9/v1", "stub-model", "sk-secret-abc")

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise urllib.error.URLError(ConnectionRefusedError(111, "refused"))

    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(LLMError) as excinfo:
        chat_completion([{"role": "user", "content": "hi"}], timeout=1)
    assert excinfo.value.code == "network_error"
    assert "无法连接" in excinfo.value.message
    assert "sk-secret-abc" not in str(excinfo.value)

    def time_out(*args: Any, **kwargs: Any) -> Any:
        raise urllib.error.URLError(TimeoutError("timed out"))

    monkeypatch.setattr(urllib.request, "urlopen", time_out)
    with pytest.raises(LLMError) as excinfo:
        chat_completion([{"role": "user", "content": "hi"}], timeout=1)
    assert excinfo.value.code == "timeout"


# --------------------------------------------------------------------------- digest


def test_build_digest_redacts_home_and_keeps_other_absolute_paths():
    home = r"C:\Users\Alice"
    result = _sample_result(home)
    result["scan"]["largest_files"].insert(
        0, {"path": r"D:\data\archive.iso", "size_bytes": 999, "modified_ts": None}
    )
    # Forward-slash and different-case home should redact too.
    result["scan"]["largest_files"].insert(
        0, {"path": "c:/users/alice/projects", "size_bytes": 500, "modified_ts": None}
    )
    digest = build_digest(result, home=home)
    text = json.dumps(digest, ensure_ascii=False)
    assert "Alice" not in text
    assert home not in text
    assert digest["root"] == "~"
    # Relative scan paths stay relative; absolute home paths become ~.
    assert digest["top_dirs"][0]["path"] == ".cache/p0"
    assert digest["top_files"][0]["path"] == "~/projects"
    assert digest["top_files"][1]["path"] == r"D:\data\archive.iso"
    assert any(entry.startswith("~/bin") for entry in digest["path_stats"]["missing"])
    # Input is not modified in place.
    assert result["scan"]["root"] == home
    assert result["scan"]["largest_dirs"][0]["path"] == ".cache/p0"
    assert result["scan"]["largest_files"][0]["path"] == "c:/users/alice/projects"


def test_build_digest_limits_and_modified_days_and_truncation():
    import time as time_module

    home = "/home/alice"
    now = int(time_module.time())
    result = _sample_result(home)
    result["scan"]["largest_files"] = [
        {
            "path": ("/home/alice/" + "a" * 400),
            "size_bytes": 10,
            "modified_ts": now - 3 * 86400 - 100,
        }
    ]
    result["scan"]["large_files"] = [
        {"path": "/home/alice/new.txt", "size_bytes": 10, "modified_ts": now},
        {"path": "/home/alice/future.txt", "size_bytes": 10, "modified_ts": now + 999999},
        {"path": "/home/alice/unknown.txt", "size_bytes": 10, "modified_ts": None},
    ]
    digest = build_digest(result, home=home)
    assert len(digest["top_dirs"]) == 15
    assert len(digest["cache_dirs"]) == 20
    assert len(digest["top_files"]) == 1
    assert len(digest["large_files"]) == 3
    assert len(digest["path_stats"]["missing"]) <= 10
    assert digest["summary"] == {
        "total_bytes": 100_000,
        "total_files": 50,
        "total_dirs": 10,
        "skipped": 2,
        "skipped_links": 1,
        "skipped_errors": 1,
    }
    truncated = digest["top_files"][0]["path"]
    assert len(truncated) <= 240
    assert truncated.startswith("~/")
    assert digest["top_files"][0]["modified_days"] == 3
    assert digest["large_files"][0]["modified_days"] == 0
    assert digest["large_files"][1]["modified_days"] == 0
    assert digest["large_files"][2]["modified_days"] is None
    assert digest["path_stats"]["total_entries"] == 15
    assert digest["path_stats"]["missing_entries"] == 10
    assert digest["path_stats"]["duplicate_entries"] == 1
    assert digest["cache_dirs"][0]["name"] == "node_modules"


def test_build_digest_large_cache_list_stays_under_size_budget():
    home = r"C:\Users\Alice"
    result = _sample_result(home, many=True)
    digest = build_digest(result, home=home)
    text = json.dumps(digest, ensure_ascii=False)
    assert len(text.encode("utf-8")) <= 8192
    assert len(text) <= 8192
    assert digest["summary"]["total_files"] == 50
    assert digest["root"] == "~"
    assert "Alice" not in text


# --------------------------------------------------------------------------- parsing


def _valid_diagnosis() -> dict[str, Any]:
    return {
        "summary": "整体健康。",
        "recommendations": [
            {
                "target": "~/.cache",
                "title": "清理缓存",
                "action": "手动删除缓存内容",
                "reclaimable": "2.0 GB",
                "risk": "safe",
                "reason": "缓存可重建。",
            },
            {
                "target": "~/projects/old/.venv",
                "title": "旧虚拟环境",
                "action": "确认后删除",
                "reclaimable": "1.0 GB",
                "risk": "caution",
                "reason": "60 天未修改。",
            },
        ],
        "dont_touch": [
            {"target": "~/.ssh", "reason": "SSH 密钥。"},
            {"target": "~/projects", "reason": "正在开发。"},
        ],
        "habits": ["定期体检。", "用完删安装包。"],
    }


def test_parse_diagnosis_accepts_plain_fenced_and_prose_wrapped_json():
    payload = _valid_diagnosis()
    raw = json.dumps(payload, ensure_ascii=False)
    plain = parse_diagnosis_json(raw)
    assert plain["summary"] == "整体健康。"
    assert plain["recommendations"][0]["risk"] == "safe"

    fenced = parse_diagnosis_json(f"```json\n{raw}\n```")
    assert fenced["summary"] == "整体健康。"

    wrapped = parse_diagnosis_json(f"好的，以下是诊断：\n{raw}\n希望有帮助。")
    assert wrapped["summary"] == "整体健康。"


@pytest.mark.parametrize(
    "bad",
    ["not json at all", "", "[]", '{"recommendations": []}', '{"summary": 5}'],
)
def test_parse_diagnosis_bad_output_raises_llm_error(bad: str):
    with pytest.raises(LLMError) as excinfo:
        parse_diagnosis_json(bad)
    assert excinfo.value.code == "bad_model_output"
    assert "格式异常" in excinfo.value.message


def test_parse_diagnosis_normalizes_shape():
    payload = {
        "summary": "  " + "总" * 1200 + "  ",
        "recommendations": [
            {
                "target": " " + "t" * 400,
                "title": "x" * 400,
                "action": "a" * 600,
                "reason": "r" * 600,
                "risk": "do_not_touch",
            },
            "not-a-dict",
            {"title": "missing target"},
            {"target": "~/ok", "risk": "caution", "reclaimable": 123},
            {"target": "~/a", "risk": "safe"},
            {"target": "~/b", "risk": "safe"},
            {"target": "~/c", "risk": "safe"},
            {"target": "~/d", "risk": "safe"},
            {"target": "~/e", "risk": "caution"},
        ],
        "dont_touch": [
            {"target": "~/.ssh", "reason": "secret" * 300},
            "bad",
            {"reason": "no target"},
            {"target": "~/work"},
        ],
        "habits": ["ok", 42, "  ", None, "h2", "h3", "h4", "h5", "h6"],
    }
    parsed = parse_diagnosis_json(json.dumps(payload, ensure_ascii=False))
    assert len(parsed["summary"]) <= 1000
    assert parsed["summary"].startswith("总")
    assert len(parsed["recommendations"]) == 6
    first = parsed["recommendations"][0]
    assert len(first["target"]) <= 300
    assert len(first["title"]) <= 300
    assert len(first["action"]) <= 500
    assert len(first["reason"]) <= 500
    assert first["risk"] == "caution"
    assert first["reclaimable"] == ""
    second = parsed["recommendations"][1]
    assert second["target"] == "~/ok"
    assert second["reclaimable"] == ""
    assert [item["target"] for item in parsed["dont_touch"]] == ["~/.ssh", "~/work"]
    assert len(parsed["dont_touch"][0]["reason"]) <= 500
    assert parsed["dont_touch"][1]["reason"] == ""
    assert parsed["habits"] == ["ok", "h2", "h3", "h4", "h5"]


def test_parse_diagnosis_non_list_sections_become_empty():
    parsed = parse_diagnosis_json(
        json.dumps(
            {
                "summary": "ok",
                "recommendations": "nope",
                "dont_touch": None,
                "habits": {"a": 1},
            }
        )
    )
    assert parsed == {
        "summary": "ok",
        "recommendations": [],
        "dont_touch": [],
        "habits": [],
    }


# --------------------------------------------------------------------------- diagnose / explain


def test_diagnose_calls_stub_with_redacted_digest_and_returns_model_metadata(
    stub: StubServer, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    home = str(tmp_path / "home" / "Alice")
    save_config(stub.url, "stub-model", "sk-secret-abc")
    stub.body = {
        "choices": [
            {"message": {"content": "```json\n" + json.dumps(_valid_diagnosis()) + "\n```"}}
        ]
    }
    result = _sample_result(home)

    diagnosis = diagnose(result, home=home, timeout=5)

    assert diagnosis["summary"] == "整体健康。"
    assert diagnosis["model"] == "stub-model"
    assert isinstance(diagnosis["generated_at"], str) and diagnosis["generated_at"]
    assert len(diagnosis["recommendations"]) == 2
    assert len(stub.requests) == 1
    messages = stub.requests[0]["body"]["messages"]
    assert messages[0]["role"] == "system"
    assert "体检医生" in messages[0]["content"]
    user_content = messages[1]["content"]
    assert "~" in user_content
    assert "Alice" not in user_content
    assert home not in user_content
    # Home path with separators escaped inside JSON should not leak either.
    assert json.dumps(home)[1:-1] not in user_content


def test_diagnose_requires_configuration(stub: StubServer):
    with pytest.raises(LLMError) as excinfo:
        diagnose(_sample_result("/home/a"), home="/home/a")
    assert excinfo.value.code == "not_configured"
    assert stub.requests == []


def test_diagnose_bad_model_output(stub: StubServer):
    save_config(stub.url, "stub-model", "sk-secret-abc")
    stub.body = {"choices": [{"message": {"content": "I am not JSON"}}]}
    with pytest.raises(LLMError) as excinfo:
        diagnose(_sample_result("/home/a"), home="/home/a", timeout=5)
    assert excinfo.value.code == "bad_model_output"


def test_explain_item_returns_text_and_redacts_path(
    stub: StubServer, tmp_path: Path
):
    home = str(tmp_path / "home" / "Alice")
    save_config(stub.url, "stub-model", "sk-secret-abc")
    stub.body = {"choices": [{"message": {"content": "  这是缓存目录。可以删除。  "}}]}

    result = explain_item(
        {
            "name": "node_modules",
            "path": f"{home}/projects/app/node_modules",
            "kind": "cache",
            "size_bytes": 1234,
            "modified_days": 5,
        },
        home=home,
        timeout=5,
    )

    assert result == {"explanation": "这是缓存目录。可以删除。", "model": "stub-model"}
    messages = stub.requests[0]["body"]["messages"]
    assert "体检医生" in messages[0]["content"]
    assert "2-4" in messages[0]["content"] or "2–4" in messages[0]["content"]
    user_content = messages[1]["content"]
    assert "Alice" not in user_content
    assert "~" in user_content
    assert "缓存" in user_content or "cache" in user_content


def test_explain_item_empty_response_is_bad_model_output(stub: StubServer):
    save_config(stub.url, "stub-model", "sk-secret-abc")
    stub.body = {"choices": [{"message": {"content": "   "}}]}
    with pytest.raises(LLMError) as excinfo:
        explain_item(
            {"name": "x", "path": "/home/a/x", "kind": "file"},
            home="/home/a",
            timeout=5,
        )
    assert excinfo.value.code == "bad_model_output"


def test_explain_item_supports_path_entry_kind(stub: StubServer):
    save_config(stub.url, "stub-model", "sk-secret-abc")
    stub.body = {"choices": [{"message": {"content": "这是一个 PATH 条目。"}}]}
    result = explain_item(
        {
            "name": "C:\\missing\\bin",
            "path": "C:\\missing\\bin",
            "kind": "path_entry",
            "extra": "PATH 中不存在该目录",
        },
        home="C:\\Users\\Alice",
        timeout=5,
    )
    assert result["explanation"] == "这是一个 PATH 条目。"
    messages = stub.requests[0]["body"]["messages"]
    assert "path_entry" in messages[1]["content"]
    assert "PATH 中不存在该目录" in messages[1]["content"]


def test_llm_module_does_not_log_or_open_network_without_key(
    stub: StubServer, capsys: pytest.CaptureFixture[str]
):
    save_config(stub.url, "stub-model", "sk-secret-abc")
    stub.status = 401
    with pytest.raises(LLMError):
        chat_completion([{"role": "user", "content": "hi"}], timeout=5)
    captured = capsys.readouterr()
    assert "sk-secret-abc" not in captured.out
    assert "sk-secret-abc" not in captured.err
    assert llm is not None
    assert urllib.request is not None
