from __future__ import annotations

import json
import webbrowser
from typing import Any

import pytest

from devdoctor import cli
from devdoctor.cli import build_parser, main, run_ui


def test_parser_accepts_ui_port_and_no_open():
    parser = build_parser()
    args = parser.parse_args(["ui", "--port", "0", "--no-open"])
    assert args.command == "ui"
    assert args.port == 0
    assert args.no_open is True

    defaults = parser.parse_args(["ui"])
    assert defaults.command == "ui"
    assert defaults.port == 0
    assert defaults.no_open is False

    chosen = parser.parse_args(["ui", "--port", "9000"])
    assert chosen.port == 9000
    assert chosen.no_open is False

    with pytest.raises(SystemExit):
        parser.parse_args(["ui", "--port", "-1"])


class FakeServer:
    def __init__(self, *, raise_interrupt: bool = True) -> None:
        self.server_address = ("127.0.0.1", 54321)
        self.raise_interrupt = raise_interrupt
        self.serve_called = False
        self.shutdown_called = False
        self.server_close_called = False

    def serve_forever(self) -> None:
        self.serve_called = True
        if self.raise_interrupt:
            raise KeyboardInterrupt

    def shutdown(self) -> None:
        self.shutdown_called = True

    def server_close(self) -> None:
        self.server_close_called = True


def test_run_ui_prints_url_opens_browser_and_shuts_down_cleanly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    fake = FakeServer()
    opened: list[str] = []
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url) or True)

    code = run_ui(0, True, server_factory=lambda **kwargs: fake)

    assert code == 0
    out = capsys.readouterr().out
    assert "http://127.0.0.1:54321" in out
    assert "Ctrl+C" in out
    assert opened == ["http://127.0.0.1:54321"]
    assert fake.serve_called is True
    assert fake.shutdown_called is True
    assert fake.server_close_called is True


def test_run_ui_no_browser_does_not_open(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    fake = FakeServer()
    opened: list[str] = []
    monkeypatch.setattr(webbrowser, "open", lambda url: opened.append(url) or True)

    code = run_ui(0, False, server_factory=lambda **kwargs: fake)

    assert code == 0
    assert opened == []
    assert "http://127.0.0.1:54321" in capsys.readouterr().out


def test_run_ui_bind_error_returns_2(capsys: pytest.CaptureFixture[str]):
    def broken_factory(**kwargs: Any) -> Any:
        raise OSError("address in use")

    code = run_ui(0, False, server_factory=broken_factory)

    assert code == 2
    captured = capsys.readouterr()
    assert "无法启动界面服务" in captured.err
    assert "address in use" in captured.err


def test_main_dispatches_ui(monkeypatch: pytest.MonkeyPatch):
    calls: list[tuple[int, bool]] = []

    def fake_run_ui(port: int = 0, open_browser: bool = True, **kwargs: Any) -> int:
        calls.append((port, open_browser))
        return 0

    monkeypatch.setattr(cli, "run_ui", fake_run_ui)
    assert main(["ui", "--port", "9000", "--no-open"]) == 0
    assert calls == [(9000, False)]

    assert main(["ui"]) == 0
    assert calls[-1] == (0, True)


def test_existing_commands_unchanged(capsys: pytest.CaptureFixture[str]):
    assert main(["path", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["total_entries"] == len(data["entries"])
