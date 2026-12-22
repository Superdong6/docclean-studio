"""原文条目双向查漏：删除或新增条文/条款编号必须报硬错误。"""

from __future__ import annotations

from docclean.config.defaults import segment_rule_for
from docclean.models import LEVEL_FAIL
from docclean.validator import Validator


def _validator(category: str = "standard") -> Validator:
    return Validator(doc_name="测试.md", category=category,
                     rule=segment_rule_for(category, {}))


STANDARD_RAW = """# 4.4.1 范围
正文一。
# 4.4.2 术语
正文二。
# 4.4.3 评估
正文三。
# 4.4.4 报告
正文四。
# 4.4.5 附录
正文五。
# 4.4.6 记录
正文六。
"""


def test_deleted_clause_number_is_hard_failure():
    cleaned = STANDARD_RAW.replace("# 4.4.3 评估\n正文三。\n", "")
    validator = _validator()
    validator._check_coverage(STANDARD_RAW, cleaned)
    findings = [f for f in validator.findings if f.check_id == "01b-coverage"]
    assert findings, "删除 4.4.3 后必须报错"
    assert any(f.level == LEVEL_FAIL and "4.4.3" in f.message for f in findings)
    assert any("缺失" in f.title for f in findings)


def test_identical_standard_text_has_no_coverage_failure():
    validator = _validator()
    validator._check_coverage(STANDARD_RAW, STANDARD_RAW)
    assert not [f for f in validator.findings if f.check_id == "01b-coverage"]


def test_added_clause_number_is_reported_with_line():
    cleaned = STANDARD_RAW + "# 4.4.9 新条目\n凭空多出。\n"
    validator = _validator()
    validator._check_coverage(STANDARD_RAW, cleaned)
    findings = [f for f in validator.findings if f.check_id == "01b-coverage"]
    assert findings
    added = [f for f in findings if "新增" in f.title]
    assert added and "4.4.9" in added[0].message
    assert added[0].line is not None


def test_law_article_deletion_is_hard_failure():
    raw = """# 第一条
**立法目的**
为了测试制定本法。
# 第二条
**适用范围**
本法适用于测试。
# 第三条
**施行日期**
本法自公布之日起施行。
"""
    cleaned = raw.replace("# 第二条\n**适用范围**\n本法适用于测试。\n", "")
    validator = _validator("law")
    validator._check_coverage(raw, cleaned)
    findings = [f for f in validator.findings if f.check_id == "01b-coverage"]
    assert findings
    assert any("第二条" in f.message and f.level == LEVEL_FAIL for f in findings)


def test_short_text_is_not_flagged_to_avoid_false_positives():
    raw = "# 第一条\n正文。\n# 第二条\n正文。\n"
    validator = _validator("law")
    validator._check_coverage(raw, "# 第一条\n正文。\n")
    assert not [f for f in validator.findings if f.check_id == "01b-coverage"]
