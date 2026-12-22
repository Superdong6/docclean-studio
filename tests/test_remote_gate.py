from __future__ import annotations

from docclean.models import DocumentRecord
from docclean.pipeline import DocumentProcessor, ProcessOptions


def _record(name: str = "a.docx") -> DocumentRecord:
    return DocumentRecord(doc_id="a", source_path="a.docx", original_name=name,
                          suffix=".docx")


def test_remote_gate_requires_per_file_approval():
    processor = DocumentProcessor({})
    record = _record()
    options = ProcessOptions(output_dir="out", offline=False, remote_consent=True)
    assert processor._remote_assist(options, record, sensitive=False) is None
    options.remote_approved = {"b.docx"}
    assert processor._remote_assist(options, record, sensitive=False) is None


def test_remote_gate_blocks_sensitive_without_single_file_consent():
    processor = DocumentProcessor({})
    record = _record()
    options = ProcessOptions(output_dir="out", offline=False, remote_consent=True,
                             remote_approved={"a.docx"})
    assert processor._remote_assist(options, record, sensitive=True) is None


def test_sensitive_text_detection():
    assert DocumentProcessor._looks_sensitive("密级：内部\n正文")
    assert DocumentProcessor._looks_sensitive("保密等级: 秘密")
    assert not DocumentProcessor._looks_sensitive("这是公开的普通报告")
