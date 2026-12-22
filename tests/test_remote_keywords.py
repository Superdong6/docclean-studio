from __future__ import annotations

import pytest

from docclean.ai.client import RemoteAssist
from docclean.analysis.keywords import anchor_key
from docclean.cleaner import Cleaner
from docclean.config.defaults import segment_rule_for
from docclean.errors import RemoteDisabledError
from docclean.models import DocumentRecord
from docclean.pipeline import DocumentProcessor

LAW = (
    "# 第一章 总则\n\n"
    "## 第一条\n\n"
    "为了加强突发事件应急预案体系建设，规范应急预案管理，增强应急预案的针对性、"
    "实用性和可操作性，依据有关法律制定本办法。\n"
)


class _Client:
    def configured(self) -> bool:
        return True


class _FakeAssist:
    def __init__(self) -> None:
        self.calls = 0
        self.contexts: list[str] = []
        self.chunks: list[str] = []

    def keywords(self, chunk: str, context: str = "") -> dict:
        self.calls += 1
        self.contexts.append(context)
        self.chunks.append(chunk)
        paragraph = max((line for line in chunk.splitlines() if len(line) > 20),
                        key=len)
        return {"keywords": [{"anchor": anchor_key(paragraph),
                              "keyword": "远程概括词", "confidence": 0.9}]}


def _record() -> DocumentRecord:
    return DocumentRecord(doc_id="d", source_path="a.docx",
                          original_name="a.docx", suffix=".docx")


def test_remote_keyword_is_used_by_cleaner():
    text = "为了加强突发事件应急预案体系建设，规范应急预案管理，增强可操作性。"
    key = anchor_key(text)
    cleaner = Cleaner(doc_name="测试法", category="law",
                      rule=segment_rule_for("law", {}),
                      remote_keywords={key: "体系建设"})
    result = cleaner.clean(LAW)
    assert "**体系建设**" in result.markdown
    assert "制定本法" not in result.markdown
    assert any(k["source"] == "ai" for k in result.keywords)


def test_invalid_remote_keyword_falls_back_to_local():
    text = "为了加强突发事件应急预案体系建设，规范应急预案管理，增强可操作性。"
    cleaner = Cleaner(doc_name="测试法", category="law",
                      rule=segment_rule_for("law", {}),
                      remote_keywords={anchor_key(text): "第一条 立法目的"})
    result = cleaner.clean(LAW)
    assert "**立法目的**" in result.markdown
    assert all(k["source"] != "ai" for k in result.keywords)


def test_remote_keywords_require_consent_and_online_mode():
    assist = RemoteAssist(_Client(), {}, offline=True, sensitive=False, consent=True)
    with pytest.raises(RemoteDisabledError):
        assist.keywords("测试段落")
    assist = RemoteAssist(_Client(), {}, offline=False, sensitive=True, consent=False)
    with pytest.raises(RemoteDisabledError):
        assist.keywords("测试段落")


def test_pipeline_generates_remote_keyword_map():
    assist = _FakeAssist()
    processor = DocumentProcessor({})
    record = _record()
    mapping = processor._remote_keywords(assist, LAW, record)
    assert assist.calls == 1
    assert mapping
    assert "远程概括词" in mapping.values()
    assert record.ai_usage[-1]["purpose"] == "关键词"

    cleaner = Cleaner(doc_name="测试法", category="law",
                      rule=segment_rule_for("law", {}),
                      remote_keywords=mapping)
    result = cleaner.clean(LAW)
    assert "**远程概括词**" in result.markdown
    assert any(k["source"] == "ai" for k in result.keywords)


def test_keyword_chunks_are_bounded():
    text = "\n\n".join(("段落" + str(i) + "。" * 400) for i in range(8))
    chunks = DocumentProcessor._keyword_chunks(text, limit=1000, max_chunks=3)
    assert len(chunks) <= 3
    assert all(len(c) <= 1000 for c in chunks)
