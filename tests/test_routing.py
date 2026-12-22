from __future__ import annotations

from types import SimpleNamespace

import pytest

from docclean.errors import ConversionError
from docclean.pipeline import DocumentProcessor, ProcessOptions


class _NoMinerU:
    def detect(self):
        return SimpleNamespace(installed=False, message="未检测到 MinerU")


def test_forced_docx_falls_back_to_local_when_cli_missing(tmp_path, sample_docx):
    """勾选强制 Word 但本机没有 MinerU 时，DOCX 应本地解析而不是报未安装。"""
    logs: list[str] = []
    processor = DocumentProcessor(
        {"mineru": {}}, mineru=_NoMinerU(), logger=logs.append)
    job = tmp_path / "job"
    images = job / "images"
    images.mkdir(parents=True)
    item = SimpleNamespace(original_name=sample_docx.name, path=sample_docx)
    record = SimpleNamespace(suffix=".docx", force_mineru=True, security=1)

    out = processor._convert(item, job, images, record,
                             ProcessOptions(output_dir=str(tmp_path / "out")))

    assert "测绘法" in out.markdown
    assert any("回退到内置解析器" in line for line in logs)
    assert any("未检测到本机 MinerU" in line for line in logs)


def test_cleaned_markdown_is_rejected(tmp_path):
    """把成果 MD 再次导入时，应明确拒绝，而不是叠加第二套元数据/关键词。"""
    md = tmp_path / "TD811-1-20250731-示例-格式修订版.md"
    md.write_text(
        "标准号：DB/T 106—2025\n"
        "中文名称：示例标准\n"
        "英文名称：Example standard\n"
        "发布日期：2025-07-31\n",
        encoding="utf-8")
    processor = DocumentProcessor({"mineru": {}}, mineru=_NoMinerU(), logger=lambda _m: None)
    job = tmp_path / "job"
    images = job / "images"
    images.mkdir(parents=True)
    item = SimpleNamespace(original_name=md.name, path=md)
    record = SimpleNamespace(suffix=".md", force_mineru=False, security=1)

    with pytest.raises(ConversionError, match="已清洗"):
        processor._convert(item, job, images, record,
                           ProcessOptions(output_dir=str(tmp_path / "out")))


def test_plain_markdown_still_parses(tmp_path):
    """没有成果元数据标记的普通 Markdown 仍按文本处理。"""
    md = tmp_path / "说明.md"
    md.write_text("# 标题\n\n这是普通正文。\n", encoding="utf-8")
    processor = DocumentProcessor({"mineru": {}}, mineru=_NoMinerU(), logger=lambda _m: None)
    job = tmp_path / "job"
    images = job / "images"
    images.mkdir(parents=True)
    item = SimpleNamespace(original_name=md.name, path=md)
    record = SimpleNamespace(suffix=".md", force_mineru=False, security=1)

    out = processor._convert(item, job, images, record,
                             ProcessOptions(output_dir=str(tmp_path / "out")))

    assert "这是普通正文" in out.markdown
