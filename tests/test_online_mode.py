from __future__ import annotations

from docclean.ai.prompts import KEYWORD_SCHEMA, keyword_prompt
from docclean.cli import _build_parser, _options_from_args
from docclean.config.defaults import default_settings
from docclean.models import DocumentRecord
from docclean.pipeline import DocumentProcessor, ProcessOptions


class _Client:
    def configured(self) -> bool:
        return True


class _FakeAssist:
    def __init__(self) -> None:
        self.calls = 0
        self.chunks: list[str] = []

    def keywords(self, chunk: str, context: str = "") -> dict:
        self.calls += 1
        self.chunks.append(chunk)
        return {"keywords": []}


def _record() -> DocumentRecord:
    return DocumentRecord(doc_id="d", source_path="a.docx",
                          original_name="a.docx", suffix=".docx")


def test_auto_online_requires_single_file_approval_for_sensitive_material():
    processor = DocumentProcessor({})
    processor._assist_client = _Client()
    record = _record()
    options = ProcessOptions(output_dir="out", offline=False, auto_online=True)
    assert processor._remote_assist(options, record, sensitive=True) is None
    approved = ProcessOptions(output_dir="out", offline=False, auto_online=True,
                              remote_sensitive_approved={"a.docx"})
    assert processor._remote_assist(approved, record, sensitive=True) is not None


def test_auto_online_still_stops_in_offline_mode():
    processor = DocumentProcessor({})
    processor._assist_client = _Client()
    options = ProcessOptions(output_dir="out", offline=True, auto_online=True)
    assert processor._remote_assist(options, _record(), sensitive=False) is None


def test_legacy_manual_gate_still_requires_approval():
    processor = DocumentProcessor({})
    processor._assist_client = _Client()
    options = ProcessOptions(output_dir="out", offline=False, remote_consent=True)
    assert processor._remote_assist(options, _record(), sensitive=False) is None


def test_keyword_chunks_zero_means_cover_entire_document():
    text = "\n\n".join("第" + str(i) + "段" + ("内容" * 200) for i in range(20))
    chunks = DocumentProcessor._keyword_chunks(text, limit=500, max_chunks=0)
    assert len(chunks) == 20
    assert sum(len(c) for c in chunks) >= 8000


def test_remote_keywords_send_every_chunk_when_unlimited():
    text = "\n\n".join("第" + str(i) + "段" + ("内容" * 200) for i in range(15))
    assist = _FakeAssist()
    processor = DocumentProcessor({"deepseek": {
        "keyword_chunk_chars": 500, "keyword_max_chunks": 0,
        "keyword_context_chars": 50}})
    record = _record()
    processor._remote_keywords(assist, text, record)
    assert assist.calls == 15
    assert record.ai_usage[-1]["chunks"] == 15
    assert record.ai_usage[-1]["failed_chunks"] == 0


def test_keyword_prompt_requires_every_paragraph_and_allows_large_batches():
    prompt = keyword_prompt("第一段。\n\n第二段。")
    assert "每一个正文段落" in prompt
    assert "不得只处理开头几段" in prompt
    assert KEYWORD_SCHEMA["properties"]["keywords"]["maxItems"] >= 100


def test_online_is_default_unless_user_checks_offline():
    assert default_settings()["general"]["offline_mode"] is False


def test_cli_defaults_online_and_offline_flag_stops_remote():
    parser = _build_parser()
    online = _options_from_args(parser.parse_args(
        ["process", "a.docx", "-o", "out"]))
    assert online.offline is False
    assert online.auto_online is True
    assert online.remote_consent is True
    offline = _options_from_args(parser.parse_args(
        ["process", "a.docx", "-o", "out", "--offline"]))
    assert offline.offline is True
    assert offline.auto_online is False
    assert offline.remote_consent is False
