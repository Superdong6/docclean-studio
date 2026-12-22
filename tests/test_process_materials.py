"""过程资料移出成果目录：只提交 MD、原始文件、images；其余进入独立审计区。"""

from __future__ import annotations

import json
from pathlib import Path

from docclean.packager import package_document


def test_package_has_only_three_deliverables_and_audit_keeps_process_materials(tmp_path, sample_docx):
    log = tmp_path / "conversion.log"
    log.write_text("MinerU fake log\n", encoding="utf-8")
    audit = tmp_path / "audit"
    pkg = package_document(
        output_dir=tmp_path / "out", base_name="TD112-1-20170427-测试法",
        source_path=sample_docx, cleaned_markdown="# 中华人民共和国测绘法\n\n正文。\n",
        images_dir=tmp_path / "empty_images", report_markdown="# 质检报告\n\n待复核\n",
        repair_markdown="# 清洗记录\n\n保留原文。\n",
        metadata_json={"template": "law", "fields": []},
        extra_files=[("转换日志.log", log)], audit_dir=audit)
    folder = Path(pkg.package_dir)
    base_md = "TD112-1-20170427-测试法.md"
    base_docx = "TD112-1-20170427-测试法.docx"
    assert {p.name for p in folder.iterdir()} == {base_md, base_docx, "images"}
    assert sorted(p.name for p in audit.iterdir()) == [
        "metadata.json", "清洗记录.md", "质检报告.md", "转换日志.log"]
    assert (audit / "转换日志.log").read_text(encoding="utf-8") == "MinerU fake log\n"
    assert json.loads((audit / "metadata.json").read_text(encoding="utf-8"))["template"] == "law"
    assert len(pkg.auxiliary_files) == 4
    assert all(Path(p).parent == audit for p in pkg.auxiliary_files)
    assert all(audit.resolve() not in Path(p).resolve().parents for p in pkg.files)
    assert pkg.zip_path == ""

    from docclean.config.defaults import segment_rule_for
    from docclean.validator import Validator
    validator = Validator(doc_name="中华人民共和国测绘法", category="law",
                          rule=segment_rule_for("law", {}))
    findings = validator.check_package(
        base_name="TD112-1-20170427-测试法", source_ext=".docx",
        images_dir=folder / "images", package_dir=folder)
    assert not findings, [f.message for f in findings]
    # validator 不能把质检报告留在成果目录里当作要求；混入则明确报告硬错。
    (folder / "metadata.json").write_text("{}", encoding="utf-8")
    leaked = validator.check_package(
        base_name="TD112-1-20170427-测试法", source_ext=".docx",
        images_dir=folder / "images", package_dir=folder)
    assert any("混入过程资料" in f.title and f.level == "未通过" for f in leaked)


def test_reprocess_cleans_legacy_aux_from_deliverable_but_keeps_unknown_user_file(tmp_path, sample_docx):
    out = tmp_path / "out"
    base = "TD112-1-20170427-测试法"
    folder = out / base
    (folder / "images").mkdir(parents=True)
    for name in ("质检报告.md", "清洗记录.md", "metadata.json", "转换日志.log"):
        (folder / name).write_text("old", encoding="utf-8")
    (folder / "我的备注.txt").write_text("用户自己的文件", encoding="utf-8")
    (folder / f"{base}.md").write_text("旧 MD", encoding="utf-8")
    package_document(
        output_dir=out, base_name=base, source_path=sample_docx,
        cleaned_markdown="# 新正文。\n", images_dir=tmp_path / "none",
        report_markdown="# 新报告\n", audit_dir=tmp_path / "audit")
    assert not any((folder / name).exists() for name in (
        "质检报告.md", "清洗记录.md", "metadata.json", "转换日志.log"))
    assert (folder / "我的备注.txt").read_text(encoding="utf-8") == "用户自己的文件"
    assert (tmp_path / "audit" / "质检报告.md").read_text(encoding="utf-8") == "# 新报告\n"


def test_revalidate_legacy_record_moves_audit_files_out_and_removes_old_copies(tmp_path):
    from docclean.analysis.metadata import extract_metadata, render_metadata_block
    from docclean.config.settings import Settings
    from docclean.models import DocumentRecord
    from docclean.rework import revalidate_record

    raw = "# 中华人民共和国测绘法\n\n发布日期：2017年4月27日\n\n第一章 总则\n\n第一条 为了加强测绘管理。\n"
    meta = extract_metadata(raw, "law", security_default=1)
    cleaned = render_metadata_block(meta) + "\n# 第一章 总则\n\n## 第一条\n**立法目的**\n为了加强测绘管理。\n"
    base = "TD112-1-20170427-测试法"
    folder = tmp_path / "out" / base
    (folder / "images").mkdir(parents=True)
    source = tmp_path / "测试法.docx"
    source.write_bytes(b"PK\x03\x04legacy doc placeholder")
    (folder / f"{base}.docx").write_bytes(source.read_bytes())
    (folder / f"{base}.md").write_text(cleaned, encoding="utf-8")
    for name in ("质检报告.md", "清洗记录.md", "metadata.json"):
        (folder / name).write_text("legacy audit", encoding="utf-8")
    (folder / "我的备注.txt").write_text("不要删", encoding="utf-8")
    record = DocumentRecord(
        doc_id="legacy-1", source_path=str(source), original_name="测试法.docx",
        suffix=".docx", category="law", title="中华人民共和国测绘法", security=1,
        raw_markdown=raw, cleaned_markdown=cleaned, metadata=meta, output_dir=str(folder),
        base_name=base, status="需人工复核")
    assert record.audit_dir == ""
    summary = revalidate_record(record, Settings().raw())
    audit = Path(record.audit_dir)
    assert audit.is_dir() and audit != folder and audit.is_relative_to(tmp_path / "process" / "legacy-audit")
    for name in ("质检报告.md", "清洗记录.md", "metadata.json"):
        assert (audit / name).is_file()
        assert not (folder / name).exists()
    assert (folder / "我的备注.txt").is_file()
    assert all(not str(p).startswith(str(audit)) for p in summary.files)
    assert "质检结论" in (audit / "质检报告.md").read_text(encoding="utf-8")
    # 只清理已知辅助文件；旧成果里的用户文件不能误删。
    assert "不要删" in (folder / "我的备注.txt").read_text(encoding="utf-8")


def test_batch_with_agent_mode_puts_all_auxiliary_and_batches_in_process_dir(tmp_path, sample_docx):
    from docclean.batch import BatchOptions, BatchRunner
    from docclean.config.settings import Settings

    process = tmp_path / "process"
    out = tmp_path / "out"
    options = BatchOptions(
        inputs=[str(sample_docx)], output_dir=str(out), category="law", security=1,
        offline=True, mineru_cloud=False, auto_online=False, agent_mode=True,
        skip_duplicates=False)
    result = BatchRunner(Settings(), options).run()
    work = Path(result.work_root)
    assert work.is_dir() and work.parent.parent == process.resolve()
    assert (work / "batch.json").is_file()
    assert (work / "批次指标.json").is_file()
    assert (work / "review" / "索引.md").is_file()
    assert (process / "cache").is_dir()
    assert [p.name for p in out.iterdir()] == [result.records[0].base_name]
    folder = Path(result.records[0].output_dir)
    assert {p.name for p in folder.iterdir()} == {
        Path(result.records[0].base_name).with_suffix(".md").name,
        Path(result.records[0].base_name).with_suffix(".docx").name, "images"}
    assert result.records[0].audit_dir and Path(result.records[0].audit_dir).is_dir()
    assert Path(result.records[0].audit_dir).is_relative_to(work)
    audit = Path(result.records[0].audit_dir)
    assert (audit / "质检报告.md").is_file()
    assert (audit / "metadata.json").is_file()
    assert (audit / "清洗记录.md").is_file()
    assert (audit / "转换日志.log").is_file()
    assert not list((process / "cache").glob("*.part"))
