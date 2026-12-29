"""人工编辑后的重质检与重新打包（元数据、关键词、人工确认）。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .analysis.metadata import render_metadata_block
from .config.defaults import METADATA_TEMPLATES, category_config
from .models import (
    LEVEL_FAIL, LEVEL_PASS, LEVEL_REVIEW, CheckSummary, DocumentRecord, MetadataBlock,
    assign_missing_finding_ids,
)
from .naming import build_output_names
from .process_store import audit_dir_for, remove_auxiliary_from_deliverable
from .report import render_repair_log, render_report
from .validator import Validator

KEYWORD_LINE_RE = re.compile(r"^\*\*(.+?)\*\*\s*$")
FIELD_LINE_RE = re.compile(r"^([^：:\n]{1,24})[：:]")


@dataclass
class SimpleRepair:
    line: int = 0
    action: str = ""
    before: str = ""
    after: str = ""
    reason: str = ""


def _repairs(record: DocumentRecord) -> list[SimpleRepair]:
    out: list[SimpleRepair] = []
    for item in record.repair_log or []:
        if isinstance(item, dict):
            out.append(SimpleRepair(
                line=int(item.get("line") or 0), action=str(item.get("action") or ""),
                before=str(item.get("before") or ""), after=str(item.get("after") or ""),
                reason=str(item.get("reason") or "")))
    return out


def _output_names(record: DocumentRecord) -> dict:
    try:
        return build_output_names(record.base_name, record.suffix or ".docx")
    except Exception:
        return {"md": f"{record.base_name}.md", "report": "质检报告.md",
                "repairs": "清洗记录.md", "zip": f"{record.base_name}.zip"}


def reapply_metadata(cleaned: str, metadata: MetadataBlock | None) -> str:
    """把文档前部的元数据区整段替换为最新值，正文保持不变。"""
    if metadata is None:
        return cleaned
    names = [f.name for f in metadata.fields]
    rendered = render_metadata_block(metadata).strip("\n")
    lines = (cleaned or "").replace("\r\n", "\n").split("\n")
    start = None
    end = None
    for idx, line in enumerate(lines[:80]):
        m = FIELD_LINE_RE.match(line.strip())
        if m and m.group(1).strip() in names:
            if start is None:
                start = idx
            end = idx
        elif start is not None and line.strip() and idx > end:
            break
    if start is None:
        return rendered + "\n\n" + cleaned.lstrip("\n")
    new_lines = lines[:start] + rendered.split("\n") + [""] + lines[end + 1:]
    while new_lines and new_lines[0].strip() == "":
        new_lines.pop(0)
    return "\n".join(new_lines)


def replace_keyword_lines(cleaned: str, keywords: list[str]) -> tuple[str, int]:
    """按出现顺序替换所有关键词行（**关键词**），返回 (新文本, 替换数量)。"""
    lines = (cleaned or "").split("\n")
    out: list[str] = []
    index = 0
    applied = 0
    for line in lines:
        m = KEYWORD_LINE_RE.match(line)
        if m and index < len(keywords):
            value = (keywords[index] or "").strip()
            index += 1
            if value:
                out.append(f"**{value}**")
                applied += 1
            else:
                continue
        else:
            out.append(line)
    return "\n".join(out), applied


def keyword_lines(cleaned: str) -> list[str]:
    return [m.group(1) for line in (cleaned or "").split("\n")
            if (m := KEYWORD_LINE_RE.match(line))]


def _status_for(summary: CheckSummary) -> str:
    if summary.status == LEVEL_FAIL:
        return "未通过"
    if summary.status == LEVEL_REVIEW:
        return "需人工复核"
    return "已完成"


def _folder(record: DocumentRecord) -> Path:
    return Path(record.output_dir)


def _write_report(record: DocumentRecord, summary: CheckSummary, note: str = "") -> str:
    report = render_report(
        doc_name=record.title or record.base_name, source_name=record.original_name,
        category=record.category, security=record.security, base_name=record.base_name,
        summary=summary, metadata=record.metadata, repairs=_repairs(record),
        preflight=record.preflight, extra_notes=[note] if note else None)
    folder = _folder(record)
    names = _output_names(record)
    # 过程资料不写回待提交的成果文件夹；旧版本遗留的过程文件顺手清走。
    audit = audit_dir_for(record)
    remove_auxiliary_from_deliverable(folder)
    (audit / names["report"]).write_text(report, encoding="utf-8")
    return report


def _collect_files(folder: Path) -> list[str]:
    return [str(p) for p in sorted(folder.rglob("*")) if p.is_file()]


def revalidate_record(record: DocumentRecord, settings: dict, *,
                      cleaned_override: str | None = None, note: str = "") -> CheckSummary:
    """基于当前成果目录重新质检：不改正文（除非传入 cleaned_override），重写 MD/报告，不生成 ZIP。"""
    folder = _folder(record)
    audit = audit_dir_for(record)
    remove_auxiliary_from_deliverable(folder)
    images_dir = folder / "images"
    images_dir.mkdir(parents=True, exist_ok=True)
    cleaned = cleaned_override if cleaned_override is not None else record.cleaned_markdown
    record.cleaned_markdown = cleaned
    names = _output_names(record)
    (folder / names["md"]).write_text(cleaned, encoding="utf-8")
    if record.metadata is not None:
        import json
        (audit / "metadata.json").write_text(
            json.dumps(record.metadata.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
    (audit / names["repairs"]).write_text(
        render_repair_log(_repairs(record), []), encoding="utf-8")

    cat = category_config(record.category, settings)
    code = cat.code
    from .config.defaults import segment_rule_for
    rule = segment_rule_for(record.category, settings)
    validator = Validator(doc_name=record.title or record.base_name,
                          category=record.category, rule=rule, settings=settings)
    summary = validator.run(
        cleaned=cleaned, raw=record.raw_markdown or "", metadata=record.metadata,
        images_dir=images_dir, base_name=record.base_name, code=code,
        security=record.security, title=record.title or "", source_ext=record.suffix,
        preflight=record.preflight, package_zip=None, package_dir=folder)
    record.findings = list(validator.findings)
    assign_missing_finding_ids(record.findings)
    record.summary = summary
    record.status = _status_for(summary)
    if note:
        record.message = note
    summary.zip_path = ""
    summary.files = _collect_files(folder)
    _write_report(record, summary, note)
    return summary


def confirm_findings(record: DocumentRecord, settings: dict,
                     finding_ids: list[str]) -> CheckSummary:
    """把指定问题标记为已人工确认，重新计算结论并刷新报告（成果目录不压缩）。"""
    wanted = {str(x) for x in finding_ids}
    for finding in record.findings or []:
        if finding.finding_id in wanted:
            finding.manually_confirmed = True
            finding.advice = (finding.advice + "（已人工确认）").strip()
    summary = record.summary or CheckSummary()
    summary.recompute(record.findings or [])
    record.summary = summary
    record.status = _status_for(summary)
    _write_report(record, summary, "人工确认：" + "、".join(sorted(wanted)))
    summary.zip_path = ""
    summary.files = _collect_files(_folder(record))
    return summary
