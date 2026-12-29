"""Tests for the non-UI Web launch entry and CLI subcommand."""
from __future__ import annotations

import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from docclean import cli
from docclean.web import __main__ as webmain


def test_web_parser_defaults_are_loopback_without_browser_side_effect(monkeypatch):
    monkeypatch.delenv("DOCCLEAN_WEB_HOST", raising=False)
    monkeypatch.delenv("DOCCLEAN_WEB_PORT", raising=False)
    args = webmain.build_parser().parse_args([])
    assert args.host == "127.0.0.1" and args.port == 8765
    assert args.data == "" and args.no_browser is False
    args = webmain.build_parser().parse_args(["--host", "0.0.0.0", "--port", "9001", "--no-browser"])
    assert (args.host, args.port, args.no_browser) == ("0.0.0.0", 9001, True)


def test_run_uses_single_uvicorn_factory_process_and_sets_data_dir(monkeypatch, tmp_path, capsys):
    calls = {}
    monkeypatch.setenv("DOCCLEAN_WEB_DATA", str(tmp_path / "old"))
    def fake_run(target, **kwargs):
        calls["target"] = target
        calls.update(kwargs)
    monkeypatch.setitem(sys.modules, "uvicorn", SimpleNamespace(run=fake_run))
    opened = []
    monkeypatch.setattr(webmain.webbrowser, "open", lambda url: opened.append(url) or True)
    data = tmp_path / "我的 Web 数据"
    rc = webmain.run(host="127.0.0.1", port=8876, data_root=str(data), open_browser=False)
    out = capsys.readouterr()
    assert rc == 0
    assert calls == {"target": "docclean.web.app:app_factory", "factory": True,
                    "host": "127.0.0.1", "port": 8876, "log_level": "info",
                    "access_log": True}
    assert os.environ["DOCCLEAN_WEB_DATA"] == str(data.resolve())
    assert "127.0.0.1:8876" in out.out and str(data.resolve()) in out.out
    assert "安全提示" not in out.err
    assert opened == []


def test_run_warns_when_binding_beyond_loopback_and_rejects_bad_port(monkeypatch, tmp_path, capsys):
    calls = {}
    monkeypatch.setitem(sys.modules, "uvicorn", SimpleNamespace(run=lambda *a, **k: calls.update(k)))
    rc = webmain.run(host="0.0.0.0", port=8877, data_root=str(tmp_path / "d"), open_browser=False)
    out = capsys.readouterr()
    assert rc == 0 and calls["host"] == "0.0.0.0"
    assert "没有内建账号系统" in out.err and "安全提示" in out.err
    assert "http://127.0.0.1:8877/" in out.out
    assert webmain.run(port=0, open_browser=False) == 2
    assert "1-65535" in capsys.readouterr().err


def test_cli_web_subcommand_dispatches_without_starting_ui(monkeypatch, tmp_path):
    calls = {}
    def fake_run(**kwargs):
        calls.update(kwargs)
        return 0
    monkeypatch.setattr(webmain, "run", fake_run)
    args = ["web", "--host", "127.0.0.1", "--port", "9876", "--data", str(tmp_path / "w"), "--no-browser"]
    assert cli.main(args) == 0
    assert calls == {"host": "127.0.0.1", "port": 9876, "data_root": str(tmp_path / "w"), "open_browser": False}
    assert "web" in cli._build_parser()._subparsers._group_actions[0].choices


def test_python_m_docclean_web_help_works_without_gui_import():
    result = subprocess.run([sys.executable, "-m", "docclean.web", "--help"], capture_output=True, text=True,
                            encoding="utf-8", errors="replace", timeout=30)
    assert result.returncode == 0
    assert "--host" in result.stdout and "127.0.0.1" in result.stdout
    assert "--no-browser" in result.stdout

