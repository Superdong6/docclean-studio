from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from docclean.conversion.mineru import MinerUAdapter
from docclean.errors import ConversionError, ConversionIncomplete


class FakeRunner:
    def __init__(self, work: Path, *, fail_times: int = 0, missing_image: bool = False):
        self.work = work
        self.fail_times = fail_times
        self.missing_image = missing_image
        self.calls: list[list[str]] = []

    def __call__(self, cmd, env, timeout):
        self.calls.append(list(cmd))
        if "--version" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "mineru-kit 4.0.1\n", "")
        if "--help" in cmd:
            return subprocess.CompletedProcess(
                cmd, 0, "Usage: mineru-kit parse --tier --format --pages -o --json", "")
        if "parse" in cmd:
            if self.fail_times > 0:
                self.fail_times -= 1
                return subprocess.CompletedProcess(cmd, 1, "", "boom")
            out = Path(cmd[cmd.index("-o") + 1])
            out.parent.mkdir(parents=True, exist_ok=True)
            ref = "images/missing.png" if self.missing_image else "images/pic.png"
            out.write_text(f"# 标题\n\n正文内容。\n\n![图1 示意]({ref})\n", encoding="utf-8")
            if not self.missing_image:
                img = self.work / "images" / "pic.png"
                img.parent.mkdir(parents=True, exist_ok=True)
                img.write_bytes(b"\x89PNG\r\n\x1a\n")
            return subprocess.CompletedProcess(cmd, 0, "ok", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")


def _adapter(runner: FakeRunner) -> MinerUAdapter:
    return MinerUAdapter({"mineru": {"kit_executable": "mineru-kit", "retries": 1,
                                     "timeout_sec": 5, "tier": "standard"}},
                         runner=runner, which=lambda name: None, env={})


def test_detect_kit(tmp_path: Path):
    runner = FakeRunner(tmp_path)
    adapter = _adapter(runner)
    status = adapter.detect()
    assert status.installed and status.kind == "kit"
    assert status.version == "4.0.1"
    assert "--tier" in status.supported_flags


def test_convert_success_and_log(tmp_path: Path):
    runner = FakeRunner(tmp_path / "work")
    adapter = _adapter(runner)
    out = adapter.convert(tmp_path / "in.pdf", tmp_path / "work",
                          images_dir=tmp_path / "images", doc_name="样例")
    assert "正文内容" in out.markdown
    assert out.images and Path(out.images[0].stored).exists()
    assert Path(out.log_path).exists()
    log = Path(out.log_path).read_text(encoding="utf-8")
    assert "退出码: 0" in log
    assert "--tier" in log


def test_convert_retry_then_success(tmp_path: Path):
    runner = FakeRunner(tmp_path / "work", fail_times=1)
    adapter = _adapter(runner)
    out = adapter.convert(tmp_path / "in.pdf", tmp_path / "work",
                          images_dir=tmp_path / "images", doc_name="样例")
    assert "正文内容" in out.markdown
    parse_calls = [c for c in runner.calls if "parse" in c]
    assert len(parse_calls) == 2


def test_convert_failure_keeps_log(tmp_path: Path):
    runner = FakeRunner(tmp_path / "work", fail_times=99)
    adapter = _adapter(runner)
    with pytest.raises(ConversionError):
        adapter.convert(tmp_path / "in.pdf", tmp_path / "work",
                        images_dir=tmp_path / "images", doc_name="样例")
    logs = list((tmp_path / "work" / "logs").glob("*.log"))
    assert logs, "失败时必须保留日志"
    assert "退出码: 1" in logs[0].read_text(encoding="utf-8")
    assert not list((tmp_path / "images").glob("*.png"))


def test_incomplete_output_stops(tmp_path: Path):
    runner = FakeRunner(tmp_path / "work", missing_image=True)
    adapter = _adapter(runner)
    with pytest.raises(ConversionIncomplete):
        adapter.convert(tmp_path / "in.pdf", tmp_path / "work",
                        images_dir=tmp_path / "images", doc_name="样例")
