"""清洗+质检智能体：待复核队列与批次指标。

这里不重写清洗逻辑，只把批处理结果整理成可执行的人工复核清单：
- 未通过、需人工复核、失败的文件进入“待复核”目录；
- 每篇给出问题清单、质检报告副本、成果位置和复核说明；
- 批次指标记录耗时、缓存命中、断点续跑和 DeepSeek 发送量。
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from .models import (
    LEVEL_FAIL, LEVEL_REVIEW, DocumentRecord, write_json,
)
from .process_store import default_process_dir
from .utils import now_iso, safe_filename

REVIEW_STATUSES = (LEVEL_FAIL, LEVEL_REVIEW, "失败")


def _finding_line(finding) -> str:
    line = getattr(finding, "line", None)
    where = f"第 {line} 行 " if line else ""
    level = getattr(finding, "level", "")
    title = getattr(finding, "title", "")
    message = getattr(finding, "message", "")
    advice = getattr(finding, "advice", "")
    text = f"- [{level}] {where}{title}：{message}"
    if advice:
        text += f"（建议：{advice}）"
    return text


def _report_copy(record: DocumentRecord, target: Path) -> bool:
    candidates: list[Path] = []
    audit_dir = str(getattr(record, "audit_dir", "") or "")
    output_dir = str(getattr(record, "output_dir", "") or "")
    if audit_dir:
        candidates.append(Path(audit_dir) / "质检报告.md")
    if output_dir:
        candidates.append(Path(output_dir) / "质检报告.md")
    source = next((path for path in candidates if path.is_file()), None)
    if source is None:
        return False
    try:
        shutil.copy2(source, target)
        return True
    except OSError:
        return False


def _write_report(record: DocumentRecord, target: Path) -> None:
    if _report_copy(record, target):
        return
    findings = list(getattr(getattr(record, "summary", None), "findings", []) or [])
    lines = [
        f"# 质检报告（{record.title or record.original_name}）",
        "",
        f"- 状态：{record.status}",
        f"- 原文：{record.original_name}",
        f"- 成果目录：{record.output_dir or '未生成'}",
        "",
        "## 问题清单",
        "",
    ]
    if findings:
        lines.extend(_finding_line(f) for f in findings)
    else:
        lines.append("- 暂无结构化问题；请查看复核说明中的失败原因。")
    lines.extend(["", "说明：本报告由批次失败记录生成，不代表已与原文完全一致。", ""])
    target.write_text("\n".join(lines), encoding="utf-8")


def build_review_queue(records: list[DocumentRecord], output_dir: str | Path,
                       review_dir: str | Path = "",
                       batch_id: str = "") -> dict:
    """为需要人工处理的记录生成待复核目录与索引。"""
    output = Path(output_dir)
    root = (Path(review_dir) if review_dir
            else default_process_dir() / "review" / (batch_id or "_manual"))
    root.mkdir(parents=True, exist_ok=True)
    items: list[dict] = []
    index = 0
    for record in records:
        if record.status not in REVIEW_STATUSES:
            continue
        index += 1
        name = (record.base_name or record.title or Path(record.original_name).stem
                or record.doc_id or "文档")
        folder = root / f"{index:02d}-{safe_filename(name, 60, fallback='文档')}"
        folder.mkdir(parents=True, exist_ok=True)
        findings = list(getattr(getattr(record, "summary", None), "findings", []) or [])
        note = [
            f"# 待复核：{record.title or record.original_name}",
            "",
            f"- 批次：{batch_id or '-'}",
            f"- 原始文件：{record.original_name}",
            f"- 当前状态：{record.status}",
            f"- 文档类别：{record.category or '未分类'}",
            f"- 密级：{record.security}",
            f"- 成果目录：{record.output_dir or '未生成'}",
            f"- 失败原因：{record.message or '-'}",
            "",
            "## 需要人工确认",
            "",
        ]
        if findings:
            note.extend(_finding_line(f) for f in findings)
        else:
            note.append("- 无结构化问题；请按失败原因检查转换日志或原始文件。")
        note.extend([
            "",
            "## 复核后操作",
            "",
            "1. 在桌面端打开该文件，对照原始文件检查正文、表格、公式、图片。",
            "2. 修改元数据/关键词或补齐缺失内容后重新质检。",
            "3. 不得在未核对原文的情况下直接声明“与原文一致”。",
            "",
        ])
        (folder / "复核说明.md").write_text("\n".join(note), encoding="utf-8")
        _write_report(record, folder / "质检报告.md")
        (folder / "问题清单.json").write_text(
            json.dumps({
                "original_name": record.original_name,
                "status": record.status,
                "base_name": record.base_name,
                "output_dir": record.output_dir,
                "audit_dir": record.audit_dir,
                "zip_path": getattr(getattr(record, "summary", None), "zip_path", ""),
                "message": record.message,
                "findings": [f.to_dict() for f in findings],
            }, ensure_ascii=False, indent=2),
            encoding="utf-8")
        (folder / "成果位置.txt").write_text(
            f"成果目录：{record.output_dir or '未生成'}\n"
            "成果以未压缩文件夹保存，直接打开上面的成果目录即可。\n",
            encoding="utf-8")
        items.append({
            "index": index,
            "folder": folder.name,
            "original_name": record.original_name,
            "title": record.title,
            "status": record.status,
            "finding_count": len(findings),
            "output_dir": record.output_dir,
            "audit_dir": record.audit_dir,
            "zip_path": getattr(getattr(record, "summary", None), "zip_path", ""),
        })

    lines = [
        f"# 待复核索引（批次 {batch_id or '-'}）",
        "",
        f"生成时间：{now_iso()}",
        f"待复核数量：{len(items)}",
        "",
    ]
    if items:
        for item in items:
            lines.append(
                f"- [{item['original_name']}]({item['folder']}/复核说明.md) — "
                f"{item['status']}，问题 {item['finding_count']} 项")
    else:
        lines.append("本批次没有需要人工复核的文件。")
    lines.append("")
    (root / "索引.md").write_text("\n".join(lines), encoding="utf-8")
    write_json(str(root / "索引.json"), {
        "batch_id": batch_id, "generated_at": now_iso(), "items": items})
    return {"root": str(root), "index": str(root / "索引.md"), "items": items}


def _ai_chars(record: DocumentRecord) -> int:
    total = 0
    for item in getattr(record, "ai_usage", []) or []:
        if not isinstance(item, dict):
            continue
        try:
            total += int(item.get("chars_sent", 0) or 0)
        except (TypeError, ValueError):
            continue
    return total


def write_metrics(records: list[DocumentRecord], output_dir: str | Path,
                  batch_id: str, rules_hash: str = "", elapsed_sec: float = 0.0,
                  path: str | Path = "") -> str:
    """写批次指标：状态、耗时、缓存命中、续跑与模型发送量。"""
    target = (Path(path) if path
              else default_process_dir() / "metrics" / f"{batch_id or 'batch'}.json")
    status_counts: dict[str, int] = {}
    cache_hits = 0
    resumed = 0
    durations: list[float] = []
    ai_chars = 0
    rows: list[dict] = []
    for record in records:
        status = record.status or "待处理"
        status_counts[status] = status_counts.get(status, 0) + 1
        cache_hits += 1 if record.cache_hit else 0
        resumed += 1 if record.resumed else 0
        duration = float(record.duration_sec or 0)
        if duration > 0:
            durations.append(duration)
        chars = _ai_chars(record)
        ai_chars += chars
        findings = list(getattr(getattr(record, "summary", None), "findings", []) or [])
        counts = {LEVEL_FAIL: 0, LEVEL_REVIEW: 0}
        for finding in findings:
            level = getattr(finding, "level", "")
            if level in counts:
                counts[level] += 1
        rows.append({
            "original_name": record.original_name,
            "title": record.title,
            "status": status,
            "category": record.category,
            "security": record.security,
            "base_name": record.base_name,
            "duration_sec": round(duration, 3),
            "timings": dict(getattr(record, "timings", {}) or {}),
            "cache_hit": bool(record.cache_hit),
            "resumed": bool(record.resumed),
            "ai_chars_sent": chars,
            "failed_findings": counts[LEVEL_FAIL],
            "review_findings": counts[LEVEL_REVIEW],
            "output_dir": record.output_dir,
            "audit_dir": record.audit_dir,
            "zip_path": getattr(getattr(record, "summary", None), "zip_path", ""),
            "message": record.message,
        })
    payload = {
        "batch_id": batch_id,
        "generated_at": now_iso(),
        "rules_hash": rules_hash,
        "elapsed_sec": round(float(elapsed_sec or 0), 3),
        "counts": status_counts,
        "total": len(records),
        "failed": status_counts.get("失败", 0),
        "need_review": status_counts.get(LEVEL_REVIEW, 0),
        "not_passed": status_counts.get(LEVEL_FAIL, 0),
        "cache_hits": cache_hits,
        "resumed": resumed,
        "duration_total_sec": round(sum(durations), 3),
        "duration_avg_sec": round(sum(durations) / len(durations), 3) if durations else 0.0,
        "ai_chars_sent": ai_chars,
        "records": rows,
    }
    write_json(str(target), payload)
    return str(target)
