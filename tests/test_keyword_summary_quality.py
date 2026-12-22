from __future__ import annotations

import re

from docclean.ai.prompts import BLOCK_KEYWORD_SCHEMA, block_keyword_prompt
from docclean.analysis.keywords import suggest_keyword, summary_keyword_quality
from docclean.cleaner import Cleaner, CleanOptions
from docclean.config.defaults import default_settings, segment_rule_for
from docclean.models import DocumentRecord
from docclean.pipeline import DocumentProcessor


PARAGRAPH = "县级以上人民政府应当组织编制湿地保护规划，并将所需经费纳入本级财政预算。"
GOOD = {"keyword": "湿地保护规划编制", "gist": "规定县级以上人民政府编制湿地保护规划并保障经费",
        "evidence": "组织编制湿地保护规划"}


class RepairingAssist:
    def __init__(self, *, always_invalid: bool = False) -> None:
        self.calls = 0
        self.feedback_rounds: list[list[str]] = []
        self.always_invalid = always_invalid

    def keywords_blocks(self, blocks, context="", feedback=None):
        self.calls += 1
        self.feedback_rounds.append(list(feedback or []))
        if self.always_invalid or not feedback:
            return {"keywords": [{"id": b["id"], "keyword": "各级政府职责",
                                 "gist": "说明各级人民政府的职责义务",
                                 "evidence": "这句话不在原文里", "confidence": 0.4} for b in blocks]}
        return {"keywords": [{"id": b["id"], **GOOD, "confidence": 0.9} for b in blocks]}


def _request():
    return {"id": "req1", "text": PARAGRAPH, "heading": "第一条", "line": 3, "category": "law"}


def test_summary_keyword_quality_rejects_generic_words_or_unbacked_evidence():
    assert summary_keyword_quality("湿地保护规划编制", PARAGRAPH, evidence="组织编制湿地保护规划",
                                   gist="规定县级以上人民政府编制湿地保护规划并保障经费") == []
    generic = summary_keyword_quality("各级政府职责", PARAGRAPH, evidence="各级人民政府应当组织编制",
                                      gist="说明各级人民政府的职责义务")
    assert any("泛称" in x for x in generic), generic
    bad_evidence = summary_keyword_quality("湿地保护规划编制", PARAGRAPH, evidence="原文没有这句话",
                                            gist="规定县级以上人民政府编制湿地保护规划并保障经费")
    assert any("连续子串" in x for x in bad_evidence), bad_evidence
    assert any("概括说明" in x for x in summary_keyword_quality("湿地保护规划编制", PARAGRAPH,
                                                                 evidence="组织编制湿地保护规划", gist="太短"))


def test_block_keyword_prompt_and_schema_require_gist_and_verbatim_evidence():
    prompt = block_keyword_prompt([{"id": "req1", "heading": "第一条", "text": PARAGRAPH}],
                                  context="某条例", feedback=["[id=req1] 原文证据不是连续子串"])
    assert "evidence" in prompt and "gist" in prompt
    assert "没有通过本地证据校验" in prompt and "逐字" in prompt
    assert set(BLOCK_KEYWORD_SCHEMA["properties"]["keywords"]["items"]["required"]) == {"id", "keyword", "gist", "evidence"}
    assert BLOCK_KEYWORD_SCHEMA["properties"]["keywords"]["items"]["additionalProperties"] is False


def test_every_law_article_requests_model_summary_even_when_local_word_is_known():
    raw = ("第一条 为了保护生态环境，制定本条例。\n\n"
           "第二条 本条例适用于自治州行政区域的生态环境保护。\n\n"
           "第三条 本条例自公布之日起施行。\n\n"
           "第四条 自治州、县（市）人民政府林业和草原行政主管部门应当依法审核湿地重点保护区域内的建设项目。\n")
    settings = default_settings()
    cleaner = Cleaner(doc_name="某条例", category="law", rule=segment_rule_for("law", settings),
                      settings=settings, options=CleanOptions(rename_images=False))
    result = cleaner.clean(raw)
    requested_headings = {r["heading"] for r in cleaner.keyword_requests}
    assert {"第一条", "第二条", "第三条", "第四条"} <= requested_headings, cleaner.keyword_requests
    assert len({r["id"] for r in cleaner.keyword_requests}) == len(cleaner.keyword_requests)
    assert "**建设项目审核**" in result.markdown
    assert suggest_keyword("自治州、县人民政府行政主管部门应当依法审核湿地保护区域内的建设项目。",
                           category="law").text == "建设项目审核"


def test_pipeline_feedback_retry_accepts_valid_candidate_only_after_evidence_fix():
    assist = RepairingAssist()
    record = DocumentRecord(doc_id="d", source_path="a.docx", original_name="a.docx", suffix=".docx")
    mapping = DocumentProcessor({})._remote_block_keywords(assist, [_request()], record,
                                                           title="测试条例", category="law")
    assert mapping == {"req1": "湿地保护规划编制"}
    assert assist.calls == 2
    assert assist.feedback_rounds[0] == []
    assert len(assist.feedback_rounds[1]) == 1
    assert "[id=req1]" in assist.feedback_rounds[1][0] and "逐字" in assist.feedback_rounds[1][0]
    usage = record.ai_usage[-1]
    assert usage["attempts"] == 2 and usage["retried_blocks"] == 1
    assert usage["failed_blocks"] == 0 and usage["keywords"] == 1


def test_pipeline_does_not_write_candidate_that_stays_invalid_after_retry():
    assist = RepairingAssist(always_invalid=True)
    record = DocumentRecord(doc_id="d", source_path="a.docx", original_name="a.docx", suffix=".docx")
    mapping = DocumentProcessor({})._remote_block_keywords(assist, [_request()], record)
    assert mapping == {} and assist.calls == 2
    usage = record.ai_usage[-1]
    assert usage["failed_blocks"] == 1 and usage["rejected"] == 1
    assert usage["status"] == "部分失败"
