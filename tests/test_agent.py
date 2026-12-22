"""智能体输出：待复核队列与批次指标。"""

from __future__ import annotations

import json
from pathlib import Path

from docclean.agent import build_review_queue, write_metrics
from docclean.models import CheckSummary, DocumentRecord, Finding, LEVEL_FAIL, LEVEL_REVIEW


def _record(tmp_path: Path, status: str, *, title: str = "示例文档",
            with_report: bool = True, cache_hit: bool = False,
            resumed: bool = False, duration: float = 0.0,
            ai_chars: int = 0, findings: list[Finding] | None = None) -> DocumentRecord:
    output_dir = tmp_path / f"out-{title}"
    record = DocumentRecord(
        doc_id=title, source_path=str(tmp_path / f"{title}.docx"),
        original_name=f"{title}.docx", suffix=".docx", title=title,
        category="law", security=1, status=status, base_name=f"TD112-1-{title}",
        output_dir=str(output_dir), cache_hit=cache_hit, resumed=resumed,
        duration_sec=duration,
        ai_usage=[{"purpose": "关键词", "chars_sent": ai_chars}] if ai_chars else [])
    if with_report:
        audit = tmp_path / f"audit-{title}"
        audit.mkdir(parents=True, exist_ok=True)
        (audit / "质检报告.md").write_text(f"# {title} 报告\n", encoding="utf-8")
    else:
        audit = None
    if audit is not None:
        record.audit_dir = str(audit)
    record.summary = CheckSummary()
    record.summary.zip_path = str(output_dir / "result.zip") if with_report else ""
    record.summary.recompute(list(findings or []))
    return record


def test_review_queue_contains_only_problem_records(tmp_path: Path):
    records = [
        _record(tmp_path, "未通过", title="未通过文档",
                findings=[Finding(check_id="x", title="结构错误", level=LEVEL_FAIL,
                                  message="表格缺少表头", line=12)]),
        _record(tmp_path, "需人工复核", title="复核文档",
                findings=[Finding(check_id="y", title="版本待核查", level=LEVEL_REVIEW,
                                  message="未核验官方来源", line=3)]),
        _record(tmp_path, "失败", title="失败文档", with_report=False),
        _record(tmp_path, "已完成", title="完成文档"),
    ]
    out = tmp_path / "output"
    result = build_review_queue(records, out, batch_id="B-1")
    root = Path(result["root"])
    assert not (out / "待复核").exists()
    assert root.parent == tmp_path / "process" / "review"
    assert (root / "索引.md").is_file()
    assert (root / "索引.json").is_file()
    index = json.loads((root / "索引.json").read_text(encoding="utf-8"))
    assert index["batch_id"] == "B-1"
    assert len(index["items"]) == 3
    assert {item["status"] for item in index["items"]} == {"未通过", "需人工复核", "失败"}
    assert all(item["original_name"] != "完成文档.docx" for item in index["items"])

    folders = sorted(p for p in root.iterdir() if p.is_dir())
    assert len(folders) == 3
    for folder in folders:
        assert (folder / "复核说明.md").is_file()
        assert (folder / "问题清单.json").is_file()
        assert (folder / "成果位置.txt").is_file()
        assert (folder / "质检报告.md").is_file()
    failed_folder = next(p for p in folders if "失败文档" in p.name)
    assert "失败原因" in (failed_folder / "复核说明.md").read_text(encoding="utf-8")


def test_review_queue_copies_report_and_writes_empty_index(tmp_path: Path):
    out = tmp_path / "output"
    result = build_review_queue([], out, review_dir=tmp_path / "review", batch_id="B-0")
    index = Path(result["index"]).read_text(encoding="utf-8")
    assert "没有需要人工复核" in index
    assert Path(result["root"]) == tmp_path / "review"

    records = [_record(tmp_path, "需人工复核", title="有报告",
                       findings=[Finding(check_id="z", title="提示", level=LEVEL_REVIEW,
                                         message="需要确认")])]
    second = build_review_queue(records, out, review_dir=tmp_path / "review", batch_id="B-2")
    folder = Path(second["root"]) / second["items"][0]["folder"]
    assert "# 有报告 报告" in (folder / "质检报告.md").read_text(encoding="utf-8")


def test_metrics_counts_cache_resume_and_ai_chars(tmp_path: Path):
    records = [
        _record(tmp_path, "已完成", title="甲", cache_hit=True, duration=2.0, ai_chars=100),
        _record(tmp_path, "需人工复核", title="乙", resumed=True, ai_chars=50),
        _record(tmp_path, "失败", title="丙", with_report=False, duration=3.0),
    ]
    out = tmp_path / "output"
    out.mkdir()
    path = write_metrics(records, out, "B-9", rules_hash="rules-x", elapsed_sec=7.5)
    assert Path(path).parent == tmp_path / "process" / "metrics"
    assert not (out / "批次指标.json").exists()
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    assert payload["batch_id"] == "B-9"
    assert payload["rules_hash"] == "rules-x"
    assert payload["total"] == 3
    assert payload["failed"] == 1
    assert payload["need_review"] == 1
    assert payload["cache_hits"] == 1
    assert payload["resumed"] == 1
    assert payload["ai_chars_sent"] == 150
    assert payload["duration_total_sec"] == 5.0
    assert payload["duration_avg_sec"] == 2.5
    assert len(payload["records"]) == 3
    assert {row["status"] for row in payload["records"]} == {"已完成", "需人工复核", "失败"}


def test_stage_timings_survive_metrics_and_record_roundtrip(tmp_path: Path):
    record = _record(tmp_path, "需人工复核", title="计时")
    record.timings = {"convert_ms": 12, "model_ms": 0, "clean_ms": 7,
                      "validate_ms": 3, "package_ms": 4, "zip_check_ms": 5,
                      "total_ms": 31}
    out = tmp_path / "output"
    out.mkdir()
    payload = json.loads(Path(write_metrics([record], out, "B-10")).read_text(encoding="utf-8"))
    assert not (out / "批次指标.json").exists()
    assert payload["records"][0]["timings"]["clean_ms"] == 7
    restored = DocumentRecord.from_dict(record.to_dict())
    assert restored.timings["total_ms"] == 31
