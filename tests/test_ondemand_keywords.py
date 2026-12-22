from __future__ import annotations

import re

from docclean.cleaner import Cleaner, CleanOptions
from docclean.config.defaults import CATEGORY_BY_KEY, segment_rule_for
from docclean.models import DocumentRecord
from docclean.pipeline import DocumentProcessor


MULTI_LEVEL = """# 1 总则

## 1.1 目的

## 1.1.1 适用范围

本规范适用于乡镇街道应急预案编制工作的全过程管理，并对相关责任提出明确要求。

a) 明确组织协调职责。

b) 明确信息报告要求。
"""


def _cleaner(raw: str, **kwargs) -> Cleaner:
    return Cleaner(doc_name="多级标题测试", category="generic",
                   rule=segment_rule_for("generic", {}), **kwargs)


def test_every_numbered_heading_level_gets_its_own_keyword():
    result = _cleaner(MULTI_LEVEL).clean(MULTI_LEVEL)
    md = result.markdown
    assert "# 1 总则\n**总则**  " in md
    assert "## 1.1 目的\n**目的**  " in md
    assert "## 1.1.1 适用范围\n**适用范围**  " in md
    for line in md.splitlines():
        if line.startswith("**"):
            assert line.endswith("  "), line


def test_sub_items_do_not_get_separate_keywords():
    result = _cleaner(MULTI_LEVEL).clean(MULTI_LEVEL)
    keywords = [k["keyword"] for k in result.keywords]
    assert not any(re.match(r"^[a-zA-Z]\)", k) for k in keywords)
    tail = result.markdown.split("**适用范围**", 1)[1]
    assert "**" not in tail


def test_stable_block_id_maps_model_candidate_to_same_block():
    raw = "本段讨论的是一个没有收录术语的普通话题，它包含足够长的文字用于触发关键词长度门槛。"
    first = _cleaner(raw)
    first.clean(raw)
    assert first.keyword_requests, "疑难块应请求模型"
    block_id = first.keyword_requests[0]["id"]
    assert len(block_id) == 16
    # 同一内容再次清洗，块 ID 不变。
    again = _cleaner(raw)
    again.clean(raw)
    assert again.keyword_requests[0]["id"] == block_id

    mapped = _cleaner(raw, remote_keyword_ids={block_id: "话题概括"})
    result = mapped.clean(raw)
    assert "**话题概括**  " in result.markdown
    assert mapped.keyword_requests == []


class _FakeBlockAssist:
    def __init__(self, *, bad_id: bool = False) -> None:
        self.calls = 0
        self.blocks: list[dict] = []
        self.contexts: list[str] = []
        self.bad_id = bad_id

    def keywords_blocks(self, blocks, context="", feedback=None):
        self.calls += 1
        self.blocks.extend(blocks)
        self.contexts.append(context)
        if self.bad_id:
            return {"keywords": [{"id": "not-a-real-id", "keyword": "错误映射"}]}
        return {"keywords": [
            {"id": b["id"], "keyword": "正文研究",
             "gist": "该段围绕正文中的具体研究事项展开说明",
             "evidence": "正文正文", "confidence": 0.9} for b in blocks]}


def _record() -> DocumentRecord:
    return DocumentRecord(doc_id="d", source_path="a.docx",
                          original_name="a.docx", suffix=".docx")


def test_pipeline_batches_only_requested_blocks_and_ignores_bad_ids():
    requests = [{"id": f"id{i:014d}", "text": "正文" * 60, "heading": "1 范围",
                 "line": i + 1, "category": "standard"} for i in range(25)]
    assist = _FakeBlockAssist()
    record = _record()
    mapping = DocumentProcessor({})._remote_block_keywords(
        assist, requests, record, title="测试", category="standard")
    assert assist.calls == 2  # 每批最多 20 块
    assert len(assist.blocks) == 25
    assert len(mapping) == 25
    assert record.ai_usage[-1]["mode"] == "按需块"
    assert record.ai_usage[-1]["requests"] == 25

    bad = _FakeBlockAssist(bad_id=True)
    mapping = DocumentProcessor({})._remote_block_keywords(
        bad, requests[:2], _record())
    assert mapping == {}
    assert bad.calls == 1


def test_segment_rule_is_unified_for_all_categories():
    assert "regulated_200" not in __import__(
        "docclean.config.defaults", fromlist=["DEFAULT_SEGMENT_PRESETS"]
    ).DEFAULT_SEGMENT_PRESETS
    for key in CATEGORY_BY_KEY:
        rule = segment_rule_for(key, {})
        assert rule.max_chars == 512
        assert rule.target_chars <= 512
