"""外置输出目录与长图片名的回归测试（真实 Windows 临时目录，项目目录之外）。"""
from __future__ import annotations

import os
import shutil
import tempfile
import uuid
from pathlib import Path
from urllib.parse import quote, unquote

import pytest

from docclean.errors import OutputDirectoryError, PackagingError
from docclean.user_paths import normalize_output_path, prepare_output_dir


def _assert_outside_project(path: Path) -> None:
    root = Path(__file__).resolve().parents[1].resolve()
    assert not path.resolve().is_relative_to(root), "测试必须使用项目目录之外的路径"


def _external_output_dir() -> Path:
    """在系统 TEMP（本项目 D: 盘之外，通常是 C: 盘）创建中文+空格输出路径。"""
    candidates = [os.environ.get("TEMP"), os.environ.get("TMP"), tempfile.gettempdir()]
    for raw in candidates:
        if not raw:
            continue
        base = Path(raw).resolve()
        try:
            if base.is_relative_to(Path(__file__).resolve().parents[1]):
                continue
            base = base / "docclean-外部目录回归"
            os.makedirs(base, exist_ok=True)
        except OSError:
            continue
        target = base / ("输出 成果 " + uuid.uuid4().hex[:8])
        _assert_outside_project(target)
        return target
    pytest.skip("找不到项目外可写的临时目录")


def test_normalize_output_path_relative_quoted_and_spaces(tmp_path, monkeypatch):
    work = tmp_path / "启动 位置"
    work.mkdir()
    monkeypatch.chdir(work)
    value = '"' + str(Path("..") / "外置 输出") + '"'
    resolved = normalize_output_path("  " + value + "  ")
    assert resolved.is_absolute()
    assert resolved == (tmp_path / "外置 输出").resolve()
    assert not resolved.exists(), "normalize_output_path 只解析，不应偷偷创建目录"


def test_prepare_output_dir_creates_external_nested_path_without_probe_leftovers(tmp_path):
    target = _external_output_dir() / "二层 目录" / "三层"
    try:
        result = prepare_output_dir(target)
        assert result == target.resolve() and result.is_dir()
        _assert_outside_project(result)
        assert not list(result.glob(".docclean-write-test-*"))
    finally:
        shutil.rmtree(target.parents[2], ignore_errors=True)


def test_prepare_output_dir_rejects_file_and_explains_external_dirs(tmp_path, monkeypatch):
    notdir = tmp_path / "已经是文件.txt"
    notdir.write_text("保留原内容", encoding="utf-8")
    with pytest.raises(OutputDirectoryError, match="不是文件夹") as caught:
        prepare_output_dir(notdir)
    assert isinstance(caught.value, PackagingError)
    assert caught.value.message.startswith("输出路径是一个文件")
    assert notdir.read_text(encoding="utf-8") == "保留原内容"

    target = tmp_path / "试写 失败"
    import docclean.user_paths as up
    real_open = os.open
    denied_calls = []

    def denied(path, flags, mode=0o777, *args, **kwargs):
        if "试写 失败" in str(path) and (flags & os.O_CREAT):
            denied_calls.append(str(path))
            raise PermissionError("模拟：目录拒绝写入")
        return real_open(path, flags, mode, *args, **kwargs)

    monkeypatch.setattr(up.os, "open", denied)
    with pytest.raises(OutputDirectoryError) as fail:
        prepare_output_dir(target)
    text = str(fail.value)
    assert "无法写入输出目录" in text and str(target.resolve()) in text
    assert "模拟：目录拒绝写入" in text
    assert "不要求位于项目内" in text and "其他盘符" in text
    assert len(denied_calls) == 1, "Windows 权限拒绝必须立即失败，不能在 mkstemp 中忙等重试"


def test_batch_writes_folder_outside_project_and_uses_absolute_output_root(sample_docx):
    from docclean.batch import BatchOptions, BatchRunner
    from docclean.config.settings import Settings

    out = _external_output_dir()
    try:
        runner = BatchRunner(Settings(), BatchOptions(
            inputs=[str(sample_docx)], output_dir=str(out), category="law",
            security=1, offline=True, mineru_cloud=False, agent_mode=False,
            auto_online=False))
        # 调用方传入的并不是最终绝对路径时，任务编排内部也统一为绝对路径。
        assert runner.output_root == out.resolve()
        assert runner.result.output_root == str(out.resolve())
        result = runner.run()
        assert result.output_root == str(out.resolve())
        assert result.counts().get("failed", 0) == 0
        assert result.records and Path(result.records[0].output_dir).is_dir()
        folder = Path(result.records[0].output_dir)
        _assert_outside_project(folder)
        assert list(folder.glob("*.md"))
        assert (folder / "images").is_dir()
        assert not (out / "批次记录.json").exists()
        assert (Path(result.work_root) / "batch.json").is_file()
        assert {p.name for p in folder.iterdir()} == {
            Path(result.records[0].base_name).with_suffix(".md").name,
            Path(result.records[0].base_name).with_suffix(sample_docx.suffix).name, "images"}
        assert not list(out.glob("*.zip")), "默认成果应为文件夹，不自动压缩"
    finally:
        shutil.rmtree(out, ignore_errors=True)


def test_package_keeps_long_image_name_and_relative_link(tmp_path, sample_docx):
    from docclean.packager import package_document

    images = tmp_path / "images"
    images.mkdir()
    name = "图" * 130 + ".jpg"
    (images / name).write_bytes(b"fake-jpeg-data")
    markdown = f"![长名图片](images/{quote(name)})"
    result = package_document(
        output_dir=tmp_path / "out", base_name="TD811-1-20250101-测试文档",
        source_path=sample_docx, cleaned_markdown=markdown, images_dir=images,
        report_markdown="# 质检报告\n", create_zip=False)
    folder = Path(result.package_dir)
    assert (folder / "images" / name).is_file()
    assert not list((folder / "images").glob("图" * 130 + "_*"))
    link = markdown.split("](", 1)[1].rstrip(")")
    assert (folder / unquote(link)).is_file()
