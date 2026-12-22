"""转换缓存与断点续跑台账测试（智能体基础设施）。"""

from __future__ import annotations

import json
from pathlib import Path

from docclean.cache import ConversionCache, RunLedger, rules_fingerprint
from docclean.models import ConversionOutput, ImageAsset


def _output(images_dir: Path) -> ConversionOutput:
    image = images_dir / "示例-图1.jpg"
    image.write_bytes(b"jpg-bytes")
    return ConversionOutput(
        markdown="# 测试文档\n\n正文。\n",
        images=[ImageAsset(source="figure.png", stored=str(image),
                           relative="images/示例-图1.jpg",
                           caption="图1 示例图", kind="figure")],
        tool="local", tool_version="test", duration_sec=1.25,
        warnings=["原转换器警告"], cloud_info={"task_id": "t-1"})


def test_cache_round_trip_keeps_markdown_and_images(tmp_path: Path):
    source_images = tmp_path / "source-images"
    source_images.mkdir()
    cache = ConversionCache(tmp_path / "cache")
    key = cache.key_for("sha-abc", ".pdf", {"mineru": {"model_version": "vlm"}},
                        security=1, mineru_cloud=True)
    assert cache.put(key, _output(source_images), source_images) is True

    target_images = tmp_path / "job-images"
    hit = cache.get(key, target_images)
    assert hit is not None
    assert hit.cached is True
    assert "正文" in hit.markdown
    assert (target_images / "示例-图1.jpg").is_file()
    assert hit.images[0].caption == "图1 示例图"
    assert hit.images[0].kind == "figure"
    assert hit.cloud_info["cached"] is True
    assert hit.cloud_info["uploaded"] is False
    assert hit.duration_sec == 0.0


def test_cache_key_changes_with_security_cloud_and_rules(tmp_path: Path):
    cache = ConversionCache(tmp_path / "cache")
    settings = {"mineru": {"model_version": "vlm"}}
    base = cache.key_for("sha", ".pdf", settings, security=1, mineru_cloud=True)
    assert base != cache.key_for("sha", ".pdf", settings, security=2, mineru_cloud=True)
    assert base != cache.key_for("sha", ".pdf", settings, security=1, mineru_cloud=False)
    assert base != cache.key_for("sha-other", ".pdf", settings, security=1, mineru_cloud=True)
    assert rules_fingerprint({"categories": {"segment_preset": "unified_500"}}) != \
        rules_fingerprint({"categories": {"segment_preset": "regulated_200"}})


def test_unified_cloud_route_revision_invalidates_legacy_local_word_cache(tmp_path: Path, monkeypatch):
    """旧版本把 DOCX 存成“本地解析器结果”；统一云端路由后不得命中旧缓存或旧台账。"""
    from docclean import cache as cache_module

    cache = ConversionCache(tmp_path / "cache")
    settings = {"mineru": {"model_version": "vlm"}}
    kwargs = dict(security=1, force_mineru=False, mineru_cloud=True, offline=False)
    new_key = cache.key_for("sha-word", ".docx", settings, **kwargs)
    new_fingerprint = rules_fingerprint(settings)
    assert cache_module.CONVERSION_ROUTE_REVISION == "unified-cloud-word-pdf-2026-12-21"
    monkeypatch.setattr(cache_module, "CONVERSION_ROUTE_REVISION", "legacy-local-docx")
    old_route_key = cache.key_for("sha-word", ".docx", settings, **kwargs)
    old_route_fingerprint = rules_fingerprint(settings)
    assert new_key != old_route_key
    assert new_fingerprint != old_route_fingerprint


def test_keyword_rule_change_keeps_conversion_cache_but_reruns_cleaning(
        tmp_path: Path):
    from docclean.batch import BatchOptions, BatchRunner
    from docclean.config.settings import Settings
    from docx import Document

    source = tmp_path / "关键词阈值样本.docx"
    doc = Document()
    doc.add_heading("关键词阈值测试方案", level=1)
    doc.add_paragraph("本方案用于验证修改关键词规则后是否复用转换结果，同时重新执行清洗与质检。")
    doc.add_paragraph("短句。")
    doc.save(str(source))

    cache = ConversionCache(tmp_path / "cache")
    base = Settings()
    changed = Settings()
    # 只改关键词门槛：转换产物未变，清洗结果应随规则变化。
    changed.set("categories.overrides", {"plan": {"min_chars_for_keyword": 1}})
    assert cache.key_for("sha", ".pdf", base.raw(), security=1) == \
        cache.key_for("sha", ".pdf", changed.raw(), security=1)
    # 台账指纹包含规则：断点续跑不能把旧规则的清洗结果当成新成果。
    assert rules_fingerprint(base.raw()) != rules_fingerprint(changed.raw())

    out = tmp_path / "output"
    options = dict(inputs=[str(source)], output_dir=str(out),
                   category="plan", security=1, offline=True, agent_mode=True)
    first = BatchRunner(base, BatchOptions(**options)).run()
    assert first.records and first.records[0].cache_hit is False

    second = BatchRunner(changed, BatchOptions(**options)).run()
    record = second.records[0]
    assert record.cache_hit is True          # 未重新调用 MinerU/解析器
    assert record.resumed is False           # 但清洗与质检按新规则重跑
    assert record.cleaned_markdown.count("**") > \
        first.records[0].cleaned_markdown.count("**")


def test_cache_skips_empty_markdown_and_missing_entry(tmp_path: Path):
    source_images = tmp_path / "images"
    source_images.mkdir()
    cache = ConversionCache(tmp_path / "cache")
    empty = ConversionOutput(markdown="   \n", images=[])
    assert cache.put("k-empty", empty, source_images) is False
    assert cache.get("k-empty", tmp_path / "out") is None
    assert cache.get("not-exist", tmp_path / "out") is None


def test_ledger_lookup_requires_existing_result(tmp_path: Path):
    ledger = RunLedger(tmp_path / "ledger")
    result_dir = tmp_path / "output"
    result_dir.mkdir()
    record_path = tmp_path / "record.json"
    record_path.write_text(json.dumps({"doc_id": "1"}), encoding="utf-8")
    key = ledger.key_for("sha", "rules", security=1, category="law")

    ledger.put(key, {"status": "需人工复核", "output_dir": str(result_dir),
                     "record_path": str(record_path), "base_name": "TD112-1-测试"})
    hit = ledger.lookup(key)
    assert hit is not None
    assert hit["base_name"] == "TD112-1-测试"

    ledger.put(ledger.key_for("sha", "rules", security=1, category="fail"),
               {"status": "失败", "output_dir": str(result_dir),
                "record_path": str(record_path)})
    assert ledger.lookup(ledger.key_for("sha", "rules", security=1, category="fail")) is None


def test_ledger_reloads_and_rejects_missing_output(tmp_path: Path):
    root = tmp_path / "ledger"
    ledger = RunLedger(root)
    result_dir = tmp_path / "output"
    result_dir.mkdir()
    record_path = tmp_path / "record.json"
    record_path.write_text("{}", encoding="utf-8")
    key = ledger.key_for("sha", "rules", security=1, category="auto")
    ledger.put(key, {"status": "已完成", "output_dir": str(result_dir),
                     "record_path": str(record_path)})
    assert RunLedger(root).lookup(key) is not None

    result_dir.rmdir()
    assert RunLedger(root).lookup(key) is None

def test_batch_agent_cache_hit_and_resume(tmp_path: Path, sample_docx: Path):
    from docclean.batch import BatchOptions, BatchRunner
    from docclean.config.settings import Settings

    out = tmp_path / "output"
    kwargs = dict(inputs=[str(sample_docx)], output_dir=str(out),
                  security=1, offline=True, agent_mode=True)
    first = BatchRunner(Settings(), BatchOptions(**kwargs)).run()
    assert first.records and first.records[0].cache_hit is False
    work = Path(first.work_root)
    assert work.parent.parent == (tmp_path / "process").resolve()
    assert (work / "review" / "索引.md").is_file()
    assert (work / "批次指标.json").is_file()
    assert (work / "batch.json").is_file()
    assert not (out / "待复核").exists()
    assert not (out / "批次指标.json").exists()
    assert not (out / "批次记录.json").exists()
    assert (tmp_path / "process" / "cache").is_dir()

    second = BatchRunner(Settings(), BatchOptions(**kwargs)).run()
    assert second.records[0].cache_hit is True

    third = BatchRunner(Settings(), BatchOptions(resume=True, **kwargs)).run()
    assert third.records[0].resumed is True
    assert "断点续跑" in third.records[0].message
