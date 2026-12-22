"""质检误报与抽取质量回归：法条关键词、标题合并、落款日期、隐私授权。"""

from __future__ import annotations

import re
from pathlib import Path

from docclean.ai.prompts import keyword_prompt
from docclean.analysis.keywords import BAD_ENDINGS, keyword_quality, suggest_keyword
from docclean.analysis.metadata import extract_metadata
from docclean.cleaner import Cleaner, CleanOptions
from docclean.config.defaults import default_settings, segment_rule_for
from docclean.pipeline import DocumentProcessor
from docclean.validator import Validator


SETTINGS = default_settings()


def _clean(markdown: str, category: str = "law") -> str:
    cleaner = Cleaner(
        doc_name="突发事件应急预案管理办法", category=category,
        rule=segment_rule_for(category, SETTINGS), settings=SETTINGS,
        options=CleanOptions(rename_images=True))
    return cleaner.clean(markdown).markdown


def _article_markdown() -> str:
    return (
        "第一章 总则\n"
        "第二十四条\n"
        "应急预案审核内容主要包括：\n"
        "（一）是否建立健全应急预案体系。\n"
        "（二）各级人民政府和基层单位是否落实应急预案责任。\n"
        "（三）是否按规定开展应急演练。\n"
    )


def test_short_article_lead_gets_one_keyword_and_subitems_do_not():
    md = _clean(_article_markdown())
    article = md.split("## 第二十四条", 1)[1]
    keywords = [line for line in article.splitlines()
                if line.startswith("**") and line.rstrip().endswith("**")]
    assert keywords, md
    assert len(keywords) == 1, keywords
    assert "审核内容" in keywords[0]
    # 关键词紧贴正文，不能先空行
    assert "**审核内容**  \n应急预案审核内容主要包括" in article





def test_cleaner_removes_generic_section_and_duplicate_document_title():
    from docclean.config.defaults import default_settings
    from docclean.cleaner import Cleaner

    raw = (
        "## 政策动态\n\n"
        "## 中共中央 国务院 关于建立国土空间规划体系并监督实施的若干意见\n\n"
        "国土空间规划是国家空间发展的指南。为建立国土空间规划体系并监督实施，现提出如下意见。\n\n"
        "## 一、重大意义\n\n"
        "各级各类空间规划在支撑城镇化快速发展方面发挥了积极作用。\n"
    )
    metadata = extract_metadata(
        raw, "policy", security_default=1,
        source_name="TD111-1-20190523-国土空间规划体系建立与监督实施若干意见.pdf")
    settings = default_settings()
    cleaner = Cleaner(
        doc_name="关于建立国土空间规划体系并监督实施的若干意见",
        category="policy", rule=segment_rule_for("policy", settings),
        settings=settings, options=CleanOptions(rename_images=False))
    cleaned = cleaner.clean(raw, metadata).markdown
    assert "## 政策动态" not in cleaned
    assert "中共中央 国务院 关于建立" not in cleaned
    assert "国土空间规划是国家空间发展的指南" in cleaned
    assert "## 一、重大意义" in cleaned
    actions = [r.action for r in cleaner.repairs]
    assert "删除开头栏目标题" in actions
    assert "移除正文重复标题" in actions



def test_article_keyword_gap_reported_only_once():
    cleaned = (
        "## 第二十四条\n\n"
        "（一）是否建立健全应急预案体系，明确各级人民政府和有关部门的职责。\n\n"
        "（二）是否落实基层单位的应急预案责任并开展演练。\n\n"
        "（三）是否按规定进行预案备案和动态更新。\n")
    validator = Validator(doc_name="突发事件应急预案管理办法.docx",
                          category="law", rule=segment_rule_for("law", SETTINGS))
    summary = validator.run(
        cleaned=cleaned, raw=cleaned, metadata=None, images_dir=Path(".tmp") / "none",
        base_name="TD112-1-20240131-突发事件应急预案管理办法",
        code="TD112", security=1, title="突发事件应急预案管理办法",
        source_ext=".docx")
    gaps = [f for f in validator.findings if f.title == "法规条文缺少关键词"]
    assert len(gaps) == 1, [(f.title, f.line) for f in gaps]
    assert summary.counts


def test_multi_line_title_and_signature_date_are_extracted():
    raw = (
        "国务院办公厅关于印发\n"
        "《突发事件应急预案管理办法》的通知\n"
        "国办发〔2024〕5号\n"
        "各省、自治区、直辖市人民政府：\n\n"
        "现将《突发事件应急预案管理办法》印发给你们，请认真贯彻执行。\n\n"
        "国务院办公厅\n"
        "2024年1月31日\n"
    )
    block = extract_metadata(raw, "law", security_default=1)
    assert block.get("中文名称").value == (
        "国务院办公厅关于印发《突发事件应急预案管理办法》的通知")
    assert block.get("发布日期").value == "2024-01-31"


def test_keyword_has_no_cross_word_fragments():
    text = ("各级人民政府和基层单位是否落实应急预案责任，"
            "县级以上人民政府有关部门是否按规定开展应急演练。")
    for _ in range(3):
        kw = suggest_keyword(text, category="law").text
        assert kw, "长段落必须生成关键词"
        assert not any(kw.endswith(x) for x in BAD_ENDINGS), kw
        assert kw not in ("民政府", "单位和基", "预案是否", "级以上人"), kw


def test_structural_keywords_are_not_used_for_retrieval():
    for keyword in ("发布信息", "公益事业定位", "立法目的依据", "主要内容"):
        issues = keyword_quality(keyword, "这一段有足够长的正文，用来判断关键词是否空泛。")
        assert any("空泛" in issue for issue in issues), (keyword, issues)


def test_publication_paragraph_gets_retrieval_keyword():
    text = ("《青海省气象灾害防御条例》已由青海省第十二届人民代表大会"
            "常务委员会第十八次会议于2015年3月27日审议通过，现予公布，"
            "自2015年6月1日起施行。")
    result = suggest_keyword(text, category="law")
    assert result.text == "公布施行", result
    assert keyword_quality(result.text, text) == []


def test_keyword_prompt_targets_retrieval_queries():
    prompt = keyword_prompt("正文段落内容足够长，可以据此判断检索意图。")
    assert "检索" in prompt
    assert "发布信息" in prompt
    assert "概括整段主旨" not in prompt


def test_heading_numbering_is_not_part_of_keyword():
    cases = {
        "7.5.2 评估总结": "评估总结",
        "7.3.1 监测": "监测",
        "1 范围": "范围",
        "（一）总则": "总则",
        "E3.2 风险评估": "风险评估",
    }
    for heading, expected in cases.items():
        result = suggest_keyword("正文内容足够长，可以据此概括本段主题。",
                                 heading=heading, category="standard")
        assert result.text == expected, (heading, result)
        assert not re.search(r"^[0-9A-Za-z]+(?:[.．][0-9]+)+", result.text)


def test_heading_keyword_drops_trailing_period():
    result = suggest_keyword("据气象部门预测，2025年主汛期降水偏多。",
                             heading="（一）降水影响分析及预测。", category="policy")
    assert result.text == "降水影响分析及预测", result


def test_remote_approval_accepts_basename_and_full_path():
    assert DocumentProcessor._is_approved("a.docx", {"D:/in/a.docx"})
    assert DocumentProcessor._is_approved("a.docx", {"a.docx"})
    assert not DocumentProcessor._is_approved("a.docx", {"b.docx"})


def test_remote_consent_stores_basenames(tmp_path, monkeypatch):
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
    from docclean.ui.remote_consent import RemoteConsentDialog

    app = QApplication.instance() or QApplication([])
    sample = tmp_path / "内部文件.txt"
    sample.write_text("测试内容", encoding="utf-8")
    dialog = RemoteConsentDialog(None, [str(sample)], 1,
                                 base_url="https://api.deepseek.com",
                                 model="deepseek-flash")
    dialog._rows[0][2].setChecked(True)
    dialog._accept()
    assert dialog.selected == {"内部文件.txt"}
    dialog.deleteLater()
    app.processEvents()
