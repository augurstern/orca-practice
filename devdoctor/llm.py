"""Local LLM configuration, redacted summary building and checkup-doctor prompts."""

from __future__ import annotations

import http.client
import json
import math
import os
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"
DEFAULT_TIMEOUT = 60.0
DEFAULT_EXPLAIN_TIMEOUT = 30.0
DIGEST_MAX_CHARS = 8192
DIGEST_STRING_LIMIT = 240

MSG_NOT_CONFIGURED = "还没有配置在线 LLM，请先在设置里填写 API 地址、Key 和模型。"
MSG_INVALID_BASE_URL = "接口地址格式不正确，请检查设置里的 API 地址。"
MSG_AUTH_ERROR = "API Key 无效或权限不足，请检查设置。"
MSG_NOT_FOUND = "接口地址可能不对，请检查 base_url（通常以 /v1 结尾）。"
MSG_RATE_LIMITED = "请求太频繁或额度不足，请稍后再试。"
MSG_TIMEOUT = "医生回复超时，请检查网络或稍后重试。"
MSG_NETWORK_ERROR = "无法连接 LLM 服务，请检查网络或代理设置。"
MSG_BAD_RESPONSE = "LLM 服务返回了无法解析的响应，请稍后重试。"
MSG_BAD_MODEL_OUTPUT = "医生回复格式异常，请重试。"

_SYSTEM_PROMPT_DIAGNOSE = """你是 devdoctor 的「电脑体检医生」，冷静、专业、简洁。
你只做诊断与建议，不执行任何操作，也不要声称已经执行了任何清理或修改。
只依据用户提供的脱敏体检数据作答，不要编造数据中不存在的路径或数字。
请只输出一个 JSON 对象，不要使用 Markdown 代码围栏，也不要输出 JSON 以外的任何文字。
JSON 结构必须为：
{
  "summary": "2-3 句总评",
  "recommendations": [
    {"target": "路径（可用 ~ 开头）", "title": "短标题",
     "action": "建议动作（只描述，不执行）", "reclaimable": "12.0 GB",
     "risk": "safe 或 caution", "reason": "为什么"}
  ],
  "dont_touch": [{"target": "路径或类别", "reason": "为什么别动"}],
  "habits": ["1-3 条长期习惯建议"]
}
约束：recommendations 最多 6 条，按优先级排序（安全项 safe 在前，谨慎项 caution 在后）；
risk 只能是 safe 或 caution；reclaimable 必须来自数据中的大小；dont_touch 2-4 条
（例如 .ssh、正在使用的项目、系统目录）；habits 1-3 条长期习惯建议。"""

_SYSTEM_PROMPT_EXPLAIN = """你是 devdoctor 的「电脑体检医生」，冷静、专业、简洁。
请用中文 2-4 句话回答用户关于单个条目的问题：这是什么、能不能删或改、删了会怎样、
建议怎么做。只依据用户提供的信息，不要编造不存在的路径或数字；只给建议，不执行任何操作。
直接输出纯文本，不要 JSON，不要使用 Markdown 代码围栏。"""


class LLMError(Exception):
    """Error raised by LLM configuration or upstream calls."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class EffectiveConfig:
    """Configuration after applying file values and environment overrides."""

    base_url: str
    model: str
    api_key: str | None
    has_api_key: bool
    key_from_env: bool


def config_dir() -> Path:
    """Directory holding config.json, evaluated on every call."""
    override = os.environ.get("DEVDOCTOR_CONFIG_DIR")
    if override and override.strip():
        return Path(override.strip()).expanduser()
    return Path.home() / ".devdoctor"


def _chmod_quiet(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def _read_file_config() -> dict[str, str]:
    """Read persisted LLM settings from disk; return {} on any problem."""
    path = config_dir() / "config.json"
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    llm_data = data.get("llm")
    if not isinstance(llm_data, dict):
        return {}
    result: dict[str, str] = {}
    for key in ("base_url", "model", "api_key"):
        value = llm_data.get(key)
        if isinstance(value, str) and value.strip():
            result[key] = value.strip()
    return result


def _normalize_base_url(value: str) -> str:
    return value.strip().rstrip("/")


def load_effective_config() -> EffectiveConfig:
    """Merge config.json with DEVDOCTOR_LLM_* environment overrides."""
    file_cfg = _read_file_config()

    base_url = file_cfg.get("base_url", DEFAULT_BASE_URL)
    model = file_cfg.get("model", DEFAULT_MODEL)
    api_key: str | None = file_cfg.get("api_key")

    key_from_env = False
    env_base = os.environ.get("DEVDOCTOR_LLM_BASE_URL")
    if env_base and env_base.strip():
        base_url = env_base.strip()
    env_model = os.environ.get("DEVDOCTOR_LLM_MODEL")
    if env_model and env_model.strip():
        model = env_model.strip()
    env_key = os.environ.get("DEVDOCTOR_LLM_API_KEY")
    if env_key and env_key.strip():
        api_key = env_key.strip()
        key_from_env = True

    base_url = _normalize_base_url(base_url) or DEFAULT_BASE_URL
    model = model.strip() or DEFAULT_MODEL
    return EffectiveConfig(
        base_url=base_url,
        model=model,
        api_key=api_key,
        has_api_key=bool(api_key),
        key_from_env=key_from_env,
    )


def public_config() -> dict[str, Any]:
    """Return the client-safe view of the effective LLM configuration."""
    cfg = load_effective_config()
    return {
        "base_url": cfg.base_url,
        "model": cfg.model,
        "has_api_key": cfg.has_api_key,
    }


def _validate_base_url(value: str) -> str:
    """Validate and normalize an API base URL; raise ValueError if malformed."""
    cleaned = value.strip()
    if not (cleaned.startswith("http://") or cleaned.startswith("https://")):
        raise ValueError("API 地址必须以 http:// 或 https:// 开头。")
    if any(char.isspace() for char in cleaned):
        raise ValueError(MSG_INVALID_BASE_URL)
    try:
        parsed = urlsplit(cleaned)
        hostname = parsed.hostname
        _ = parsed.port
    except ValueError:
        raise ValueError(MSG_INVALID_BASE_URL) from None
    if parsed.scheme not in ("http", "https") or not hostname:
        raise ValueError(MSG_INVALID_BASE_URL)
    cleaned = cleaned.rstrip("/")
    if not cleaned or cleaned in {"http:", "https:"}:
        raise ValueError("API 地址不完整，请填写到域名或 /v1 路径。")
    return cleaned


def save_config(
    base_url: str,
    model: str,
    api_key: str | None = None,
    clear_api_key: bool = False,
) -> dict[str, Any]:
    """Validate and atomically persist LLM settings, returning public_config()."""
    if not isinstance(base_url, str) or not isinstance(model, str):
        raise ValueError("API 地址和模型必须是文本。")
    cleaned_base = _validate_base_url(base_url)
    cleaned_model = model.strip()
    if not cleaned_model:
        raise ValueError("模型名称不能为空。")

    file_cfg = _read_file_config()
    if clear_api_key:
        key_value = ""
    elif isinstance(api_key, str) and api_key.strip():
        key_value = api_key.strip()
    else:
        key_value = file_cfg.get("api_key", "")

    payload = {
        "llm": {
            "base_url": cleaned_base,
            "model": cleaned_model,
            "api_key": key_value,
        }
    }
    target = config_dir() / "config.json"
    tmp_name: str | None = None
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        _chmod_quiet(target.parent, 0o700)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".config-", suffix=".tmp", dir=str(target.parent)
        )
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        _chmod_quiet(Path(tmp_name), 0o600)
        os.replace(tmp_name, target)
        tmp_name = None
    except OSError as exc:
        raise ValueError(f"无法保存配置文件：{exc}") from exc
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return public_config()


def _http_status_error(status: int) -> LLMError:
    if status in (401, 403):
        return LLMError("auth_error", MSG_AUTH_ERROR)
    if status == 404:
        return LLMError("not_found", MSG_NOT_FOUND)
    if status == 429:
        return LLMError("rate_limited", MSG_RATE_LIMITED)
    return LLMError("bad_response", MSG_BAD_RESPONSE)


def chat_completion(messages: list[dict[str, str]], *, timeout: float = 60.0) -> str:
    """Call an OpenAI-compatible chat/completions endpoint once."""
    cfg = load_effective_config()
    if not cfg.api_key:
        raise LLMError("not_configured", MSG_NOT_CONFIGURED)

    try:
        base_url = _validate_base_url(cfg.base_url)
    except ValueError:
        raise LLMError("network_error", MSG_INVALID_BASE_URL) from None
    url = f"{base_url}/chat/completions"
    body = {
        "model": cfg.model,
        "messages": messages,
        "temperature": 0.2,
    }
    try:
        request = urllib.request.Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {cfg.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        status = exc.code
        try:
            exc.close()
        except OSError:
            pass
        raise _http_status_error(status) from None
    except TimeoutError:
        raise LLMError("timeout", MSG_TIMEOUT) from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise LLMError("timeout", MSG_TIMEOUT) from None
        raise LLMError("network_error", MSG_NETWORK_ERROR) from None
    except (ValueError, http.client.InvalidURL, UnicodeError):
        raise LLMError("network_error", MSG_INVALID_BASE_URL) from None
    except http.client.HTTPException:
        raise LLMError("network_error", MSG_NETWORK_ERROR) from None
    except OSError:
        raise LLMError("network_error", MSG_NETWORK_ERROR) from None

    try:
        data = json.loads(raw.decode("utf-8"))
        content = data["choices"][0]["message"]["content"]
    except (UnicodeDecodeError, KeyError, IndexError, TypeError, ValueError):
        raise LLMError("bad_response", MSG_BAD_RESPONSE) from None
    if not isinstance(content, str):
        raise LLMError("bad_response", MSG_BAD_RESPONSE)
    return content


def _redact_path(value: str, home: str) -> str:
    """Replace a leading home directory prefix with ``~``."""
    if not isinstance(value, str) or not home:
        return value
    home_stripped = home.rstrip("\\/")
    if not home_stripped:
        return value
    normalized_value = value.replace("\\", "/")
    normalized_home = home_stripped.replace("\\", "/")
    value_folded = normalized_value.casefold()
    home_folded = normalized_home.casefold()
    if value_folded == home_folded:
        return "~"
    if value_folded.startswith(home_folded + "/"):
        return "~" + value[len(home_stripped) :]
    return value


def _clip(value: Any, home: str, limit: int = DIGEST_STRING_LIMIT) -> str:
    if not isinstance(value, str):
        return ""
    return _redact_path(value, home)[:limit]


def _as_int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return value


def _modified_days(value: Any, now: float) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if not math.isfinite(value):
        return None
    return max(0, int((now - float(value)) // 86400))


def _digest_items(
    raw: Any,
    *,
    home: str,
    now: float,
    limit: int,
    include_name: bool = False,
) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if not isinstance(raw, list):
        return items
    for entry in raw[:limit]:
        if not isinstance(entry, dict):
            continue
        item: dict[str, Any] = {
            "path": _clip(entry.get("path"), home),
        }
        if include_name:
            item["name"] = _clip(entry.get("name"), home)
        item["size_bytes"] = _as_int(entry.get("size_bytes"))
        item["modified_days"] = _modified_days(entry.get("modified_ts"), now)
        items.append(item)
    return items


def build_digest(result: dict[str, Any], *, home: str | None = None) -> dict[str, Any]:
    """Build the redacted metadata digest sent to the LLM; never reads files."""
    if home is None:
        home = str(Path.home())
    scan = result.get("scan") if isinstance(result, dict) else None
    if not isinstance(scan, dict):
        scan = {}
    path_info = result.get("path") if isinstance(result, dict) else None
    if not isinstance(path_info, dict):
        path_info = {}
    now = time.time()

    missing: list[str] = []
    entries = path_info.get("entries")
    if isinstance(entries, list):
        for entry in entries:
            if len(missing) >= 10:
                break
            if isinstance(entry, dict) and not entry.get("exists"):
                missing.append(_clip(entry.get("path"), home))

    digest: dict[str, Any] = {
        "root": _clip(scan.get("root"), home),
        "scanned_at": _clip(result.get("scanned_at"), home),
        "summary": {
            "total_bytes": _as_int(scan.get("total_bytes")),
            "total_files": _as_int(scan.get("total_files")),
            "total_dirs": _as_int(scan.get("total_dirs")),
            "skipped": _as_int(scan.get("skipped")),
            "skipped_links": _as_int(scan.get("skipped_links")),
            "skipped_errors": _as_int(scan.get("skipped_errors")),
        },
        "top_dirs": _digest_items(
            scan.get("largest_dirs"), home=home, now=now, limit=15
        ),
        "cache_dirs": _digest_items(
            scan.get("cache_dirs"), home=home, now=now, limit=20, include_name=True
        ),
        "top_files": _digest_items(
            scan.get("largest_files"), home=home, now=now, limit=15
        ),
        "large_files": _digest_items(
            scan.get("large_files"), home=home, now=now, limit=15
        ),
        "path_stats": {
            "total_entries": _as_int(path_info.get("total_entries")),
            "missing_entries": _as_int(path_info.get("missing_entries")),
            "duplicate_entries": _as_int(path_info.get("duplicate_entries")),
            "missing": missing,
        },
    }

    trim_order = ("cache_dirs", "top_dirs", "top_files", "large_files")
    while len(json.dumps(digest, ensure_ascii=False)) > DIGEST_MAX_CHARS:
        candidates = [name for name in trim_order if digest[name]]
        if not candidates:
            break
        longest = max(candidates, key=lambda name: len(digest[name]))
        digest[longest].pop()
    return digest


def _clean_text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:limit]


def parse_diagnosis_json(text: str) -> dict[str, Any]:
    """Tolerantly parse and normalize the doctor's JSON diagnosis."""
    if not isinstance(text, str):
        raise LLMError("bad_model_output", MSG_BAD_MODEL_OUTPUT)
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end < start:
        raise LLMError("bad_model_output", MSG_BAD_MODEL_OUTPUT)
    try:
        data = json.loads(text[start : end + 1])
    except (TypeError, ValueError):
        raise LLMError("bad_model_output", MSG_BAD_MODEL_OUTPUT) from None
    if not isinstance(data, dict) or not isinstance(data.get("summary"), str):
        raise LLMError("bad_model_output", MSG_BAD_MODEL_OUTPUT)

    summary = _clean_text(data.get("summary"), 1000)

    recommendations: list[dict[str, str]] = []
    raw_recs = data.get("recommendations")
    if isinstance(raw_recs, list):
        for item in raw_recs:
            if not isinstance(item, dict):
                continue
            target = _clean_text(item.get("target"), 300)
            if not target:
                continue
            risk = item.get("risk")
            if risk not in ("safe", "caution"):
                risk = "caution"
            recommendations.append(
                {
                    "target": target,
                    "title": _clean_text(item.get("title"), 300),
                    "action": _clean_text(item.get("action"), 500),
                    "reclaimable": _clean_text(item.get("reclaimable"), 300),
                    "risk": risk,
                    "reason": _clean_text(item.get("reason"), 500),
                }
            )
            if len(recommendations) >= 6:
                break

    dont_touch: list[dict[str, str]] = []
    raw_dont = data.get("dont_touch")
    if isinstance(raw_dont, list):
        for item in raw_dont:
            if not isinstance(item, dict):
                continue
            target = _clean_text(item.get("target"), 300)
            if not target:
                continue
            dont_touch.append(
                {
                    "target": target,
                    "reason": _clean_text(item.get("reason"), 500),
                }
            )

    habits: list[str] = []
    raw_habits = data.get("habits")
    if isinstance(raw_habits, list):
        for item in raw_habits:
            if not isinstance(item, str):
                continue
            cleaned = item.strip()
            if not cleaned:
                continue
            habits.append(cleaned[:500])
            if len(habits) >= 5:
                break

    return {
        "summary": summary,
        "recommendations": recommendations,
        "dont_touch": dont_touch,
        "habits": habits,
    }


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def diagnose(
    result: dict[str, Any],
    *,
    home: str | None = None,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Ask the doctor for a structured diagnosis of a scan result."""
    cfg = load_effective_config()
    digest = build_digest(result, home=home)
    user_content = (
        "这是本次体检的脱敏摘要（只含目录名、大小、时间等元数据）：\n"
        + json.dumps(digest, ensure_ascii=False)
    )
    content = chat_completion(
        [
            {"role": "system", "content": _SYSTEM_PROMPT_DIAGNOSE},
            {"role": "user", "content": user_content},
        ],
        timeout=timeout,
    )
    parsed = parse_diagnosis_json(content)
    parsed["model"] = cfg.model
    parsed["generated_at"] = _utc_now_iso()
    return parsed


def explain_item(
    item: dict[str, Any],
    *,
    home: str | None = None,
    timeout: float = DEFAULT_EXPLAIN_TIMEOUT,
) -> dict[str, Any]:
    """Ask the doctor to explain a single scanned item in plain Chinese text."""
    if home is None:
        home = str(Path.home())
    cfg = load_effective_config()
    payload: dict[str, Any] = {
        "name": _clip(item.get("name"), home),
        "path": _clip(item.get("path"), home),
        "kind": _clip(item.get("kind"), home),
    }
    if item.get("size_bytes") is not None:
        payload["size_bytes"] = _as_int(item.get("size_bytes"))
    if item.get("modified_days") is not None:
        payload["modified_days"] = _as_int(item.get("modified_days"))
    if item.get("extra") is not None:
        payload["extra"] = _clip(item.get("extra"), home, 500)

    content = chat_completion(
        [
            {"role": "system", "content": _SYSTEM_PROMPT_EXPLAIN},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        timeout=timeout,
    )
    explanation = content.strip()
    if not explanation:
        raise LLMError("bad_model_output", MSG_BAD_MODEL_OUTPUT)
    return {"explanation": explanation, "model": cfg.model}
