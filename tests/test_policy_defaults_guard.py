"""2026-12-29 元数据模板、默认公开与敏感性预检回归。"""

from __future__ import annotations

import json
from types import SimpleNamespace

from docx import Document as WordDocument

from docclean.analysis import sensitivity_guard as guard
from docclean.analysis.metadata import (
    _find_doc_number, extract_metadata, metadata_markdown_lines, metadata_problems,
)
from docclean.config.defaults import METADATA_TEMPLATES, SETTINGS_SCHEMA_VERSION, default_settings
from docclean.config.settings import SettingsStore
from docclean.ingest import CollectedInput
from docclean.models import DocumentRecord
from docclean.pipeline import DocumentProcessor, ProcessOptions


class _ConfiguredClient:
    def configured(self) -> bool:
        return True


class _Cloud:
    def detect(self):
        return SimpleNamespace(configured=True)


def test_confirmed_template_tail_order_and_default_public_is_not_missing_evidence():
    assert METADATA_TEMPLATES["policy"][-2:] == ("密级", "文号")
    assert METADATA_TEMPLATES["law"][-2:] == ("引用标准", "密级")
    defaults = default_settings()
    assert defaults["version"] == SETTINGS_SCHEMA_VERSION == 2
    assert defaults["naming"]["security"] == 1
    raw = (
        "# 某省人民政府关于印发《试点方案》的通知\n\n"
        "发布日期：2025年3月4日\n\n## 一、总体要求\n\n正文。\n"
    )
    block = extract_metadata(raw, "policy")
    security = block.get("密级")
    assert security.value == "公开"
    assert security.source == "default"
    assert security.evidence == "" and security.confidence == 0.0
    assert not security.needs_review
    assert not any(name == "密级" for name, level, text in metadata_problems(block))
    # Validator 也必须使用同一规则：不能一边把缺省公开标 source=default，一边又报“无证据来源”。
    from docclean.validator import Validator
    lines = metadata_markdown_lines(block) + ["", "正文。"]
    validator = Validator(doc_name="测试", category="policy", rule=None)
    validator._check_metadata(lines, block)
    assert not any("无证据来源" in f.message for f in validator.findings)

    declared = extract_metadata(raw.replace("发布日期", "密级：内部\n\n发布日期"), "policy")
    field = declared.get("密级")
    assert field.value == "内部" and field.source == "rule" and field.evidence.startswith("第3行：")


def test_policy_doc_number_keeps_evidence_and_is_last_metadata_field():
    raw = (
        "# 某省人民政府办公厅关于印发《试点方案》的通知\n\n"
        "某政办发〔2025〕12号\n\n"
        "发布日期：2025年3月4日\n发布单位：某省人民政府办公厅\n\n"
        "## 一、总体要求\n\n正文。\n"
    )
    block = extract_metadata(raw, "policy")
    field = block.get("文号")
    assert field.value == "某政办发〔2025〕12号"
    assert field.confidence == 0.9
    assert field.source == "rule"
    assert field.evidence.startswith("第3行：")
    assert metadata_markdown_lines(block)[-1] == "文号：某政办发〔2025〕12号"

    labeled, evidence, confidence = _find_doc_number(["文号：某政办发〔2025〕12号"])
    assert labeled == "某政办发〔2025〕12号" and confidence == 0.95
    assert evidence.line == 1
    # 正文引用不是版头文号，不能乱抽。
    assert _find_doc_number(["根据某政办发〔2025〕12号文件精神，结合实际制定本方案。"]) is None


def test_v2_settings_migration_defaults_public_once_and_keeps_explicit_choices(tmp_path):
    path = tmp_path / "settings.json"
    store = SettingsStore(path)
    path.write_text(json.dumps({"version": 1, "naming": {"security": 2}}), encoding="utf-8")
    migrated = store.load()
    assert migrated.get("naming.security") == 1
    assert migrated.get("version") == 2
    store.save(migrated)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["version"] == 2 and saved["naming"]["security"] == 1

    # 用户在 v2 主动选“内部”后，再次加载不能悄悄改回公开。
    path.write_text(json.dumps({"version": 2, "naming": {"security": 2}}), encoding="utf-8")
    assert store.load().get("naming.security") == 2
    # 旧版显式“秘密”不是旧的默认值，不应被一次性迁移覆盖。
    path.write_text(json.dumps({"version": 1, "naming": {"security": 3}}), encoding="utf-8")
    assert store.load().get("naming.security") == 3


def test_sensitivity_guard_labels_without_flagging_law_title_or_revealing_secret():
    assert guard.text_sensitivity_hints("《中华人民共和国保守国家秘密法》及其实施条例") == []
    hits = guard.text_sensitivity_hints("密级：内部\n本文件不得外传")
    assert "显式密级标注：内部" in hits and "强敏感性标识：不得外传" in hits
    declared = guard.text_sensitivity_hints("本文档属于内部资料")
    assert "强敏感性标识：内部资料" in declared
    assert "疑似保密/限制传播声明" in declared
    credential = guard.text_sensitivity_hints("password=hidden-secret")
    assert credential == ["疑似凭据字段（只报告，不回显）"]
    assert "hidden-secret" not in str(credential)


def test_source_guard_reads_docx_body_header_and_safe_text_files(tmp_path):
    document = WordDocument()
    document.add_paragraph("普通正文")
    document.add_paragraph("本文件不得外传")
    document.sections[0].header.paragraphs[0].text = "密级：秘密"
    docx_path = tmp_path / "材料.docx"
    document.save(docx_path)
    hits = guard.source_sensitivity_hints(docx_path, "材料.docx")
    assert "显式密级标注：秘密" in hits
    assert "强敏感性标识：不得外传" in hits

    text_path = tmp_path / "note.txt"
    text_path.write_text("仅供内部使用\n不得外传", encoding="utf-8")
    named = guard.source_sensitivity_hints(text_path, "内部参考-清单.txt")
    assert any("内部参考" in hit for hit in named)
    assert "强敏感性标识：不得外传" in named
    assert guard.source_sensitivity_hints(tmp_path / "missing.docx") == []


def test_document_record_guard_roundtrip_and_default_security_is_public():
    record = DocumentRecord(doc_id="d", source_path="x.pdf", original_name="x.pdf",
                           suffix=".pdf", sensitivity_guard=["显式密级标注：内部"])
    assert record.security == 1
    restored = DocumentRecord.from_dict(record.to_dict())
    assert restored.security == 1
    assert restored.sensitivity_guard == ["显式密级标注：内部"]
    data = record.to_dict()
    data.pop("security", None)
    data.pop("sensitivity_guard", None)
    assert DocumentRecord.from_dict(data).security == 1
    assert DocumentRecord.from_dict(data).sensitivity_guard == []


def test_sensitivity_guard_blocks_both_remote_assist_and_mineru_unless_exact_file_approved(tmp_path):
    record = DocumentRecord(
        doc_id="d", source_path="x.pdf", original_name="内部材料.pdf", suffix=".pdf",
        security=1, sensitivity_guard=["强敏感性标识：不得外传"],
    )
    processor = DocumentProcessor({})
    processor._assist_client = _ConfiguredClient()
    processor.mineru_cloud = _Cloud()
    item = CollectedInput(path=str(tmp_path / "x.pdf"), original_name="内部材料.pdf")

    opts = ProcessOptions(output_dir=str(tmp_path / "out"), offline=False, mineru_cloud=True,
                          auto_online=True)
    assert processor._remote_assist(opts, record, sensitive=True) is None
    assert processor._cloud_allowed(item, record, opts, announce=False) is False

    other = ProcessOptions(output_dir=str(tmp_path / "out"), offline=False, mineru_cloud=True,
                           auto_online=True, remote_sensitive_approved={"别的文件.pdf"})
    assert processor._remote_assist(other, record, sensitive=True) is None
    assert processor._cloud_allowed(item, record, other, announce=False) is False

    approved = ProcessOptions(output_dir=str(tmp_path / "out"), offline=False, mineru_cloud=True,
                              auto_online=True, remote_sensitive_approved={"内部材料.pdf"})
    assert processor._remote_assist(approved, record, sensitive=True) is not None
    assert processor._cloud_allowed(item, record, approved, announce=False) is True

    # 未命中 guard 的公开文件仍沿用自动在线/自动云解析路线，保留现有接口。
    plain = DocumentRecord(doc_id="p", source_path="x.pdf", original_name="普通公开文件.pdf",
                           suffix=".pdf", security=1)
    plain_item = CollectedInput(path=str(tmp_path / "plain.pdf"), original_name="普通公开文件.pdf")
    assert processor._cloud_allowed(plain_item, plain, opts, announce=False) is True
    assert processor._remote_assist(opts, plain, sensitive=False) is not None
