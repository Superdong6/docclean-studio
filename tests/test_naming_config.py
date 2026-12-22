from __future__ import annotations

from docclean.config.defaults import category_config
from docclean.naming import build_base_name, validate_base_name


def test_custom_category_code_and_name_length_are_applied():
    settings = {
        "naming": {"code_map": {"law": "TD999"}, "max_name_chars": 5},
        "categories": {},
    }
    cat = category_config("law", settings)
    assert cat.code == "TD999"

    naming = build_base_name(
        code=cat.code, security=1, publish_date="2017-04-27",
        title="中华人民共和国测绘法", max_title_len=5,
    )
    assert naming.base_name.startswith("TD999-1-20170427-")
    short_title = naming.base_name.split("-", 3)[3]
    assert short_title == "中华人民共"
    assert validate_base_name(
        naming.base_name, code=cat.code, security=1,
        title="中华人民共和国测绘法", max_title_len=5,
    ) == []


def test_default_code_and_length_still_valid():
    cat = category_config("law", {})
    assert cat.code == "TD112"
    naming = build_base_name(
        code=cat.code, security=1, publish_date="20170427",
        title="中华人民共和国测绘法",
    )
    assert naming.base_name == "TD112-1-20170427-中华人民共和国测绘法"
    assert naming.needs_review is False


def test_windows_illegal_characters_become_fullwidth_in_filename():
    naming = build_base_name(
        code="TD811", security=1, publish_date="2015-12-01",
        title="活动断层调查规范（1:50 000、1:250 000）",
    )
    title_part = naming.base_name.split("-", 3)[3]
    assert "1：50 000" in title_part
    assert ":" not in title_part
