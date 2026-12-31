from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote

from PIL import Image

from docclean.cleaner import Cleaner, CleanOptions
from docclean.config.defaults import default_settings, segment_rule_for
from docclean.models import ImageAsset
from docclean.pipeline import DocumentProcessor


SETTINGS = default_settings()


def _clean(markdown: str, images_dir: Path, doc_name: str = '测试规程'):
    return Cleaner(
        doc_name=doc_name,
        category='standard',
        rule=segment_rule_for('standard', SETTINGS),
        settings=SETTINGS,
        images_dir=images_dir,
        options=CleanOptions(rename_images=True),
    ).clean(markdown)


def test_all_heading_levels_have_keywords_and_body_paragraphs_are_not_blank_separated(tmp_path: Path):
    raw = (
        '# 测试规程\n\n'
        '## 4.1 监测项目\n\n'
        '### 4.1.2 监测频率\n\n'
        '#### 4.1.2.1 实时监测\n\n'
        '监测正文用于说明实时监测应当连续记录并保留原始数据。\n\n'
        '复核正文用于说明监测记录应当按班次归档并接受复核。\n\n'
        '## 5.2 数据分析\n\n'
        '分析结果应当形成书面记录并留存备查。\n\n'
        '分析过程中发现异常应当及时向负责人报告。\n'
    )
    result = _clean(raw, tmp_path / 'images')
    md = result.markdown
    lines = md.splitlines()
    for heading, keyword in (('# 测试规程', '**测试规程**  '),
                             ('## 4.1 监测项目', '**监测项目**  '),
                             ('### 4.1.2 监测频率', '**监测频率**  '),
                             ('#### 4.1.2.1 实时监测', '**实时监测**  '),
                             ('## 5.2 数据分析', '**数据分析**  ')):
        index = lines.index(heading)
        assert lines[index + 1] == keyword, (heading, lines[index + 1])
        assert not any(ch.isdigit() for ch in keyword), keyword
    # 同一个小标题下的连续正文段落用 Markdown 硬换行（尾随两空格）相接，
    # 不再被空行隔开；不同小标题仍由标题行/空行形成独立结构。
    assert '并接受复核。  \n\n## 5.2 数据分析' in md
    assert '连续记录并保留原始数据。  \n复核正文' in md
    assert '连续记录并保留原始数据。\n\n复核正文' not in md
    assert '并留存备查。  \n分析过程中发现异常' in md
    assert '并留存备查。\n\n分析过程中发现异常' not in md


def test_below_image_captions_name_complex_tables_and_relative_links_exist(tmp_path: Path):
    images_dir = tmp_path / 'images'
    images_dir.mkdir()
    Image.new('RGB', (20, 20), 'white').save(images_dir / '原图 1.png')
    Image.new('RGB', (30, 20), 'white').save(images_dir / 'complex table.png')
    raw = (
        '# 测试规程\n\n'
        '## 4.1.2 监测项目\n\n'
        '### 4.1.2.1 监测频率\n\n'
        '#### 4.1.2.1.1 实时监测\n\n'
        '监测记录应保留原始照片和现场复核记录。\n\n'
        '![old1](images/原图%201.png)\n\n'
        '图 A.1 监测示意图\n\n'
        '![old2](images/complex%20table.png)\n\n'
        '表1 灾害隐患点统计表\n'
    )
    result = _clean(raw, images_dir)
    md = result.markdown
    assert '**监测示意图**  ' in md
    assert '**图 A.1 监测示意图**' not in md
    assert '**灾害隐患点统计表**  ' in md
    assert '![图 A.1 监测示意图](images/测试规程-图A.1.jpg)' in md
    assert '![表1 灾害隐患点统计表](images/表1-灾害隐患点统计表.png)' in md
    # 两张图都必须真正落盘，且 MD 的相对链接（百分号解码后）能指向文件。
    assert (images_dir / '测试规程-图A.1.jpg').is_file()
    assert (images_dir / '表1-灾害隐患点统计表.png').is_file()
    assert {a.kind for a in result.images} == {'figure', 'table'}
    table_asset = next(a for a in result.images if a.kind == 'table')
    figure_asset = next(a for a in result.images if a.kind == 'figure')
    assert table_asset.caption == '表1 灾害隐患点统计表'
    assert figure_asset.caption == '图 A.1 监测示意图'
    for asset in result.images:
        assert (images_dir / Path(unquote(asset.relative)).name).is_file()
    # 题注已消费，不再作为正文段落残留；图注仍在图片 alt 中。
    assert '\n图 A.1 监测示意图\n' not in md
    assert '\n表1 灾害隐患点统计表\n' not in md


def test_cleaning_keeps_percent_encoded_space_image_links_and_orphans(tmp_path: Path):
    images = tmp_path / 'images'
    images.mkdir()
    for name in ('文档名称-图 1.jpg', 'tbl 1.png', 'orphan.jpg'):
        Image.new('RGB', (8, 8), 'white').save(images / name)
    markdown = (
        '![示意图](images/文档名称-图%201.jpg)\n'
        '<img src="images/tbl%201.png" alt="表格">\n'
    )
    # 清洗会校验并保留带空格的相对链接；未引用图片也必须留在 images/，不得删除。
    result = Cleaner(
        doc_name='测试规程', category='standard',
        rule=segment_rule_for('standard', SETTINGS), settings=SETTINGS,
        images_dir=images, options=CleanOptions(rename_images=False),
    ).clean(markdown)
    assert 'images/文档名称-图%201.jpg' in result.markdown
    assert any(a.relative == 'images/文档名称-图%201.jpg' for a in result.images)
    assert (images / 'orphan.jpg').is_file()
    assert (images / '文档名称-图 1.jpg').is_file()
    assert (images / 'tbl 1.png').is_file()


def test_remap_second_pass_image_links_back_to_first_pass_assets():
    assets = [ImageAsset(
        source='images/原图 1.png',
        relative='images/新 名称.jpg',
        caption='图 1 示意图',
        kind='figure',
    )]
    markdown = '![图 1 示意图](images/原图%201.png)\n![](images/unchanged.png)\n'
    out = DocumentProcessor._remap_image_links(markdown, assets)
    assert '![图 1 示意图](images/新%20名称.jpg)' in out
    assert '![](images/unchanged.png)' in out


def test_second_cleaning_with_keywords_keeps_image_references_when_rename_disabled(tmp_path: Path):
    # 第二遍清洗以 rename_images=False 从原始 Markdown 重跑；第一遍已改名后，
    # 第二遍仍会输出原始链接。清理链接应映射回第一遍落盘文件，不能误删图片。
    images_dir = tmp_path / 'images'
    images_dir.mkdir()
    Image.new('RGB', (20, 20), 'white').save(images_dir / 'old name.png')
    Image.new('RGB', (8, 8), 'white').save(images_dir / 'orphan.png')
    raw = (
        '# 测试规程\n\n'
        '## 4.1.2 监测项目\n\n'
        '### 4.1.2.1 监测频率\n\n'
        '#### 4.1.2.1.1 实时监测\n\n'
        '监测记录应保留原始照片和现场复核记录。\n\n'
        '![old](images/old%20name.png)\n\n'
        '图 A.1 监测示意图\n'
    )
    first = _clean(raw, images_dir)
    assert first.images and (images_dir / '测试规程-图A.1.jpg').is_file()
    first_ref = first.images[0].relative
    # 第二遍不重命名；只为演示调用第二次 clean。源图已在第一遍被转为 JPG 并移除。
    second = Cleaner(
        doc_name='测试规程', category='standard',
        rule=segment_rule_for('standard', SETTINGS), settings=SETTINGS,
        images_dir=images_dir,
        options=CleanOptions(rename_images=False),
    ).clean(raw)
    remapped = DocumentProcessor._remap_image_links(second.markdown, first.images)
    assert f'({first_ref})' in remapped
    assert (images_dir / Path(unquote(first_ref)).name).is_file()
    assert (images_dir / 'orphan.png').is_file()
    assert not any('删除未引用图片' in r.action for r in second.repairs)


def test_pipeline_keeps_standard_numbered_images_and_writes_folder_without_zip(
        tmp_path: Path, sample_docx: Path):
    """回归：标准号规范化不改坏图片路径；无引用原图移出成果但留在审核资料；默认只生成目录。"""
    from docclean.models import ConversionOutput, ImageAsset, LEVEL_FAIL, LEVEL_REVIEW
    from docclean.pipeline import DocumentProcessor, ProcessOptions
    from docclean.ingest import CollectedInput

    outgoing = "images/HJ1175-2021-监测流程图.png"
    orphan = "images/孤儿扫描页.png"
    markdown = (
        "# 全国生态状况调查评估技术规范\n\n"
        "标准号：HJ 1175—2021\n"
        "中文名称：全国生态状况调查评估技术规范\n"
        "发布日期：2021-05-12\n"
        "实施日期：2021-09-01\n"
        "发布单位：生态环境部\n\n"
        "## 前言\n\n"
        "本文件按照有关规定起草。\n\n"
        "## 1 适用范围\n\n"
        "本规范适用于项目尺度生态影响评估。\n\n"
        f"![图1 监测流程图]({outgoing})\n\n"
        "图1 监测流程图\n\n"
        "## 2 规范性引用文件\n\n"
        "下列文件中的内容通过文中的规范性引用而构成本文件必不可少的条款。\n"
    )

    class FakeProcessor(DocumentProcessor):
        def _convert_uncached(self, item, job, images_dir, record, options):
            Image.new("RGB", (30, 20), "white").save(images_dir / "HJ1175-2021-监测流程图.png")
            Image.new("RGB", (20, 20), "white").save(images_dir / "孤儿扫描页.png")
            log = job / "convert-fake.log"
            log.write_text("fake conversion for image-link regression\n", encoding="utf-8")
            assets = [
                ImageAsset(source=outgoing, relative=outgoing, kind="figure"),
                ImageAsset(source=orphan, relative=orphan, kind="figure"),
            ]
            return ConversionOutput(
                markdown=markdown, images=assets, tool="fake-local",
                tool_version="test", log_path=str(log), artifacts=[str(log)])

    job = tmp_path / "job"
    options = ProcessOptions(
        output_dir=str(tmp_path / "out"), category="standard", security=1,
        offline=True, auto_online=False)
    item = CollectedInput(
        path=str(sample_docx), original_name="全国生态状况调查评估技术规范.docx")
    record = FakeProcessor(SETTINGS).process(item, job, options)
    folder = Path(record.output_dir)
    assert folder.is_dir()
    assert record.base_name.startswith("TD811-1-20210512-")
    assert record.summary.zip_path == ""
    assert not list((tmp_path / "out").rglob("*.zip"))
    assert not list(folder.glob("*.zip"))

    result_images = sorted(p.name for p in (folder / "images").iterdir())
    assert len(result_images) == 1, result_images
    assert any("图1" in name for name in result_images), result_images
    assert not any("孤儿扫描页" in name for name in result_images), result_images
    archived = Path(record.audit_dir) / "unreferenced-images" / "孤儿扫描页.png"
    assert archived.is_file(), "unreferenced image must be retained in audit, not deleted"
    assert all((folder / "images" / name).stat().st_size > 0 for name in result_images)

    md_text = (folder / (record.base_name + ".md")).read_text(encoding="utf-8")
    image_links = re.findall(r"!\[[^\]]*\]\(([^)\n]+)\)", md_text)
    assert image_links, md_text[:600]
    for link in image_links:
        target = (folder / unquote(link.strip().strip("<>"))).resolve()
        assert target.is_file(), link
        assert target.parent == (folder / "images").resolve()
    assert "HJ 1175—2021-监测流程图" not in md_text
    assert not any(f.title == "图片链接失效" for f in record.findings)
    assert not any(f.level == LEVEL_FAIL and "图片" in f.title for f in record.findings)
    # The unreferenced image is removed from the deliverable, not the project:
    # it must be in the audit archive and the move recorded in the repair log.
    assert not any(f.title.startswith("未引用图片") for f in record.findings)
    assert any(r.get("action") == "移出未引用图片" for r in record.repair_log)
    assert archived.is_file()
