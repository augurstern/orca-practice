from __future__ import annotations

import re
import shutil
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from devdoctor.server import DevDoctorState, create_server

WEB_DIR = Path(__file__).resolve().parents[1] / "devdoctor" / "web"

REQUIRED_IDS = [
    "scanPath",
    "scanBtn",
    "progress",
    "verdictText",
    "metaPath",
    "metaTime",
    "metaMethod",
    "metaSample",
    "reportNo",
    "openSettings",
    "emptyState",
    "indicatorsBody",
    "topDirsBars",
    "docQuote",
    "docHint",
    "dirsBody",
    "cacheBody",
    "filesBody",
    "pathSummary",
    "pathMissing",
    "pathDup",
    "pathMissingCount",
    "pathDupCount",
    "settingsMask",
    "fBase",
    "fModel",
    "fKey",
    "clearKey",
    "settingsError",
    "saveSettings",
    "cancelSettings",
    "diagEmpty",
    "diagLoading",
    "diagResult",
    "diagBody",
    "diagSummary",
    "diagRecs",
    "diagDont",
    "diagHabits",
    "diagMeta",
    "diagnoseBtn",
    "diagGoSettings",
    "rediagnoseBtn",
    "diagError",
    "diagErrorText",
    "diagRetryBtn",
    "toast",
]


@pytest.fixture(scope="module")
def served_html() -> Iterator[str]:
    httpd = create_server(port=0, state=DevDoctorState(home_dir="."))
    thread = threading.Thread(
        target=httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    host, port = httpd.server_address[:2]
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://{host}:{port}/", timeout=5) as response:
            assert response.status == 200
            assert "text/html" in response.headers.get("Content-Type", "")
            yield response.read().decode("utf-8")
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


def test_index_contains_core_structure_and_chn_copy(served_html: str):
    html = served_html
    assert 'lang="zh-CN"' in html
    assert "电脑体检报告单" in html
    for page in ("overview", "dirs", "cache", "files", "path", "report"):
        assert f'data-page="{page}"' in html
        assert f'id="page-{page}"' in html
    for element_id in REQUIRED_IDS:
        assert f'id="{element_id}"' in html, element_id
    for copy in ("开始体检", "请医生诊断", "医生正在看报告", "只发送目录名", "设置"):
        assert copy in html
    assert "体检专用" in html


def test_index_has_no_hardcoded_mockup_example_data(served_html: str):
    html = served_html
    for sample in ("412,806", "182.4", "C:\\Users\\31706", "ubuntu-24.04.iso"):
        assert sample not in html


def test_static_assets_referenced_locally_no_external_urls(served_html: str):
    html = served_html
    assert "/app.js" in html
    assert "/style.css" in html
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")

    for content in (html, css, js):
        assert not re.search(r'(?:src|href)\s*=\s*["\'][^"\']*https?://', content)
        assert not re.search(r'url\(\s*["\']?\s*https?://', content)
        assert not re.search(r"@import[^;]*https?://", content)
    assert "http://" not in html.replace("https://api.openai.com/v1", "")
    assert "https://" not in html.replace("https://api.openai.com/v1", "").replace(
        "https://api.deepseek.com/v1", ""
    )


def test_app_js_avoids_html_injection_sinks():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    for sink in (
        "innerHTML",
        "outerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
        "new Function",
    ):
        assert sink not in js, sink
    assert "textContent" in js


def test_app_js_calls_all_expected_api_endpoints():
    js = (WEB_DIR / "app.js").read_text(encoding="utf-8")
    for endpoint in (
        "/api/scan",
        "/api/result",
        "/api/path",
        "/api/config",
        "/api/diagnose",
        "/api/explain",
        "/api/scan/",
    ):
        assert endpoint in js, endpoint


def test_js_syntax_smoke_with_node_if_available():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not available")
    completed = subprocess.run(
        [node, "--check", str(WEB_DIR / "app.js")],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert completed.returncode == 0, completed.stderr


def test_css_has_report_theme_tokens():
    css = (WEB_DIR / "style.css").read_text(encoding="utf-8")
    for token in (
        "#0E5E52",
        "#B3261E",
        "#FCFDFB",
        "#1F4E8C",
        "#E2E8E1",
        "#966000",
        "#D5DDD6",
    ):
        assert token in css, token
    assert ".sheet" in css
    assert "100vh" not in css
    assert "prefers-reduced-motion" in css
    assert ":focus-visible" in css
    assert "--paper" in css
    assert ":root" not in css
