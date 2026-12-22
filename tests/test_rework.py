"""人工编辑后的重质检：元数据替换、关键词替换、确认与 ZIP 刷新。"""

from __future__ import annotations

from pathlib import Path

from docclean.analysis.metadata import extract_metadata, render_metadata_block
from docclean.config.settings import Settings
from docclean.models import DocumentRecord, PreflightResult, Finding, LEVEL_REVIEW
from docclean.packager import package_document
from docclean.rework import (
    confirm_findings, keyword_lines, reapply_metadata, replace_keyword_lines,
    revalidate_record,
)


def _record(tmp_path: Path, metadata, cleaned: str, raw: str) -> DocumentRecord:
    base = "TD112-1-20170427-测试法"
    folder = tmp_path / base
    folder.mkdir(parents=True, exist_ok=True)
    source = tmp_path / "测试法.docx"
    source.write_bytes(b"PK\x03\x04demo")
    (folder / "images").mkdir(exist_ok=True)
    (folder / f"{base}.md").write_text(cleaned, encoding="utf-8")
    record = DocumentRecord(
        doc_id="d1", source_path=str(source), original_name="测试法.docx",
        suffix=".docx", category="law", title="中华人民共和国测绘法", security=1,
        raw_markdown=raw, cleaned_markdown=cleaned, metadata=metadata,
        output_dir=str(folder), base_name=base, status="需人工复核")
    package_document(
        output_dir=tmp_path, base_name=base, source_path=source,
        cleaned_markdown=cleaned, images_dir=folder / "images",
        report_markdown="# 质检报告\n", repair_markdown="# 清洗记录\n",
        metadata_json=metadata.to_dict(), audit_dir=tmp_path / "audit")
    record.audit_dir = str(tmp_path / "audit")
    record.summary.zip_path = str(tmp_path / f"{base}.zip")
    return record


def test_reapply_metadata_replaces_values_only(tmp_path):
    raw = "# 中华人民共和国测绘法\n\n发布日期：2017年4月27日\n\n第一条 为了加强测绘管理。\n"
    metadata = extract_metadata(raw, "law", security_default=1)
    cleaned = render_metadata_block(metadata) + "\n# 第一章 总则\n\n**立法目的**\n为了加强测绘管理。\n"
    metadata.set_value("发布单位", "全国人民代表大会常务委员会", confidence=1.0, source="人工编辑")
    updated = reapply_metadata(cleaned, metadata)
    assert "发布单位：全国人民代表大会常务委员会" in updated
    assert "第一条 为了加强测绘管理" not in updated  # 元数据行被定位，正文未被改动
    assert "**立法目的**" in updated
    assert "# 第一章 总则" in updated


def test_replace_keyword_lines_in_order_and_delete(tmp_path):
    cleaned = "# 标题\n\n**旧一**\n正文一。\n\n**旧二**\n正文二。\n"
    new, applied = replace_keyword_lines(cleaned, ["新一", ""])
    assert applied == 1
    assert "**新一**" in new
    assert "旧二" not in new
    assert "正文二" in new


def test_revalidate_rebuilds_report_and_folder_without_zip(tmp_path):
    raw = "# 中华人民共和国测绘法\n\n发布日期：2017年4月27日\n\n第一章 总则\n\n第一条 为了加强测绘管理。\n"
    metadata = extract_metadata(raw, "law", security_default=1)
    cleaned = render_metadata_block(metadata) + "\n# 第一章 总则\n\n## 第一条\n**立法目的**\n为了加强测绘管理。\n"
    record = _record(tmp_path, metadata, cleaned, raw)
    summary = revalidate_record(record, Settings().raw())
    assert summary.status in ("通过", "需人工复核", "未通过")
    # 旧记录可能带 zip_path；重检后应回到未压缩的成果目录，而不是再生成 ZIP。
    assert summary.zip_path == ""
    assert record.summary.zip_path == ""
    assert not list(tmp_path.glob("*.zip"))
    folder = Path(record.output_dir)
    assert (folder / "images").is_dir()
    assert any(Path(f).suffix == ".md" for f in summary.files)
    assert str(folder / "质检报告.md") not in summary.files
    assert (folder / "质检报告.md").exists() is False
    for name in ("质检报告.md", "清洗记录.md", "metadata.json"):
        assert (Path(record.audit_dir) / name).is_file()
        assert not (folder / name).exists()
    report = (Path(record.audit_dir) / "质检报告.md").read_text(encoding="utf-8")
    assert "质检结论" in report and "中华人民共和国测绘法" in report
    assert "不声称成果与原文完全一致" in report


def test_confirm_findings_marks_confirmed(tmp_path):
    raw = "# 中华人民共和国测绘法\n\n第一条 为了加强测绘管理。\n"
    metadata = extract_metadata(raw, "law", security_default=1)
    cleaned = render_metadata_block(metadata) + "\n## 第一条\n**立法目的**\n为了加强测绘管理。\n"
    record = _record(tmp_path, metadata, cleaned, raw)
    finding = Finding(check_id="03-meta", title="元数据", level=LEVEL_REVIEW,
                      message="发布日期待核实", finding_id="f1", line=1)
    record.findings = [finding]
    from docclean.models import CheckSummary
    record.summary = CheckSummary()
    record.summary.recompute(record.findings)
    summary = confirm_findings(record, Settings().raw(), ["f1"])
    assert finding.manually_confirmed is True
    assert summary.counts.get(LEVEL_REVIEW, 0) == 1  # 已确认项仍列出但不计入结论
    assert record.status == "已完成"
    assert summary.zip_path == ""
    assert record.summary.zip_path == ""
    assert not list(tmp_path.glob("*.zip"))
    assert not (Path(record.output_dir) / "质检报告.md").exists()
    assert (Path(record.audit_dir) / "质检报告.md").is_file()


def test_preflight_findings_deserialized_as_objects():
    payload = {"ok": True, "findings": [{
        "check_id": "01-file", "title": "预检", "level": "需人工复核",
        "message": "版本待核查", "finding_id": "p1"}]}
    result = PreflightResult.from_dict(payload)
    assert result.findings[0].level == "需人工复核"
    assert result.findings[0].finding_id == "p1"
