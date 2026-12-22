from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest


@pytest.fixture
def tmp_path():
    """DSH 沙箱下 tempfile.mkdtemp 创建的目录不可读，改用显式 os.makedirs。"""
    import os
    import uuid

    base = Path(__file__).resolve().parents[1] / ".tmp" / "cases" / uuid.uuid4().hex[:10]
    os.makedirs(base, exist_ok=True)
    return base

@pytest.fixture(autouse=True)
def _isolate_process_dir(tmp_path, monkeypatch):
    """过程资料默认移出成果目录后，单测绝不写真实 AppData。"""
    monkeypatch.setenv("DOCCLEAN_PROCESS_DIR", str(tmp_path / "process"))


@pytest.fixture(autouse=True)
def _isolate_config_dir_cache():
    """每个测试的临时 DOCCLEAN_CONFIG_DIR 必须真正生效。

    default_config_dir() 会缓存第一次解析的目录；UI fixture 在测试内才设置
    env，若不清缓存，较后的 provider 持久化测试就会把设置写进真实用户目录，
    并让其他 window 读到上一个测试的 provider。
    """
    from docclean.config.settings import reset_config_dir_warning
    reset_config_dir_warning()
    yield
    reset_config_dir_warning()


@pytest.fixture
def sample_docx(tmp_path: Path) -> Path:
    from docx import Document
    from docx.shared import Inches
    from PIL import Image

    image_path = tmp_path / "figure.png"
    Image.new("RGB", (120, 60), (30, 120, 200)).save(image_path)

    doc = Document()
    doc.add_heading("中华人民共和国测绘法", level=0)
    doc.add_paragraph("（2017年4月27日第十二届全国人民代表大会常务委员会第二十七次会议修订）")
    doc.add_heading("第一章 总则", level=1)
    doc.add_paragraph("第一条 为了加强测绘管理，促进测绘事业发展，保障测绘事业为经济建设、"
                      "国防建设和社会发展服务，制定本法。")
    doc.add_paragraph("第二条 在中华人民共和国领域和中华人民共和国管辖的其他海域从事测绘活动，"
                      "应当遵守本法。")
    doc.add_paragraph("本法所称测绘，是指对自然地理要素或者地表人工设施的形状、大小、空间位置及其属性等进行测定、采集、表述，"
                      "以及对获取的数据、信息、成果进行处理和提供的活动。")
    doc.add_paragraph("表1 测绘基准一览表")
    table = doc.add_table(rows=3, cols=2)
    table.cell(0, 0).text = "基准名称"
    table.cell(0, 1).text = "用途"
    table.cell(1, 0).text = "大地基准"
    table.cell(1, 1).text = "定位"
    table.cell(2, 0).text = "高程基准"
    table.cell(2, 1).text = "高程"
    doc.add_paragraph("图1 测绘示意图")
    doc.add_picture(str(image_path), width=Inches(1.2))
    doc.add_paragraph("符号检查：± ≤ ≥ ∑ ∫ α β，藏文：ཀྲུང་གོ")
    path = tmp_path / "sample.docx"
    doc.save(path)
    return path


@pytest.fixture
def sample_law_markdown() -> str:
    return (
        "中华人民共和国测绘法\n"
        "发布日期：2017年4月27日\n"
        "（2017年4月27日第十二届全国人民代表大会常务委员会第二十七次会议修订）\n"
        "第一章 总则\n"
        "第一条 为了加强测绘管理，促进测绘事业发展，保障测绘事业为经济建设、"
        "国防建设和社会发展服务，制定本法。\n"
        "第二条 在中华人民共和国领域和中华人民共和国管辖的其他海域从事测绘活动，应当遵守本法。\n"
        "第二章 测绘基准和测绘系统\n"
        "第十条 国家设立和采用全国统一的大地基准、高程基准、深度基准和重力基准。\n"
    )


def make_zip(path: Path, entries: dict[str, bytes]) -> Path:
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return path
