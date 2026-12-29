"""贯穿全流程的数据模型。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any, Iterable

from .utils import now_iso

# 质检级别（也用于 UI 颜色）
LEVEL_PASS = "通过"
LEVEL_REVIEW = "需人工复核"
LEVEL_FAIL = "未通过"

LEVEL_ORDER = {LEVEL_FAIL: 0, LEVEL_REVIEW: 1, LEVEL_PASS: 2}


def worst_level(levels: Iterable[str]) -> str:
    worst = LEVEL_PASS
    for level in levels:
        if LEVEL_ORDER.get(level, 1) < LEVEL_ORDER[worst]:
            worst = level
    return worst


@dataclass
class MetadataField:
    name: str
    value: str = ""
    evidence: str = ""
    confidence: float = 0.0
    source: str = "rule"           # rule | model | manual | 人工编辑 | default | empty
    machine_translated: bool = False
    needs_review: bool = False

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "MetadataField":
        return cls(
            name=data.get("name", ""),
            value=data.get("value", "") or "",
            evidence=data.get("evidence", "") or "",
            confidence=float(data.get("confidence", 0) or 0),
            source=data.get("source", "rule"),
            machine_translated=bool(data.get("machine_translated", False)),
            needs_review=bool(data.get("needs_review", False)),
        )

    @property
    def filled(self) -> bool:
        value = (self.value or "").strip()
        return bool(value) and value != "待核实"


@dataclass
class MetadataBlock:
    category: str
    template_key: str
    fields: list[MetadataField] = field(default_factory=list)

    def get(self, name: str) -> MetadataField | None:
        for item in self.fields:
            if item.name == name:
                return item
        return None

    def set_value(self, name: str, value: str, *, evidence: str = "",
                  confidence: float = 1.0, source: str = "manual") -> None:
        item = self.get(name)
        if item is None:
            item = MetadataField(name=name)
            self.fields.append(item)
        item.value = value
        item.evidence = evidence or item.evidence
        item.confidence = confidence
        item.source = source

    def field_names(self) -> list[str]:
        return [f.name for f in self.fields]

    def to_dict(self) -> dict:
        return {"category": self.category, "template_key": self.template_key,
                "fields": [f.to_dict() for f in self.fields]}

    @classmethod
    def from_dict(cls, data: dict) -> "MetadataBlock":
        return cls(
            category=data.get("category", "generic"),
            template_key=data.get("template_key", "generic"),
            fields=[MetadataField.from_dict(x) for x in data.get("fields", [])],
        )


@dataclass
class Finding:
    """一条可定位的质检结论。"""

    check_id: str
    title: str
    level: str
    message: str
    file: str = ""
    line: int | None = None
    snippet: str = ""
    advice: str = ""
    auto_fixable: bool = False
    manually_confirmed: bool = False
    finding_id: str = ""

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> "Finding":
        allowed = {f.name for f in cls.__dataclass_fields__.values()}  # type: ignore[attr-defined]
        return cls(**{k: v for k, v in data.items() if k in allowed})

    def location(self) -> str:
        if self.file and self.line:
            return f"{self.file}:{self.line}"
        if self.file:
            return self.file
        return "（全局）"


def assign_missing_finding_ids(findings) -> None:
    """Give every validation finding a stable per-record id for manual review.

    Older records may contain findings with an empty id; assigning a deterministic
    id from the list position lets the desktop and the Web API confirm just the
    selected finding(s) without rewriting any source text.
    """
    used = {getattr(f, "finding_id", "") for f in findings if getattr(f, "finding_id", "")}
    for index, finding in enumerate(findings or [], start=1):
        if getattr(finding, "finding_id", ""):
            continue
        candidate = f"F{index:04d}"
        suffix = 1
        while candidate in used:
            suffix += 1
            candidate = f"F{index:04d}-{suffix}"
        finding.finding_id = candidate
        used.add(candidate)


@dataclass
class CheckSummary:
    counts: dict[str, int] = field(default_factory=dict)
    status: str = LEVEL_PASS
    checked_scope: list[str] = field(default_factory=list)
    unverifiable: list[str] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    started: str = ""
    zip_path: str = ""
    files: list[str] = field(default_factory=list)

    def recompute(self, findings: list[Finding]) -> None:
        self.findings = list(findings)
        counts = {LEVEL_PASS: 0, LEVEL_REVIEW: 0, LEVEL_FAIL: 0}
        for f in findings:
            counts[f.level] = counts.get(f.level, 0) + 1
        self.counts = counts
        self.status = worst_level([f.level for f in findings if not f.manually_confirmed]
                                  or [LEVEL_PASS])


@dataclass
class ImageAsset:
    source: str              # 原始路径或压缩包内路径
    stored: str = ""         # 落地后的绝对路径
    relative: str = ""       # MD 中使用的相对路径
    caption: str = ""
    kind: str = "figure"     # figure | table | formula | noise
    note: str = ""


@dataclass
class ConversionOutput:
    markdown: str
    images: list[ImageAsset] = field(default_factory=list)
    tool: str = "local"
    tool_version: str = ""
    duration_sec: float = 0.0
    log_path: str = ""
    artifacts: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # 云端 MinerU 上传清单（成功或失败回退都记录，供报告/日志展示）
    cloud_info: dict = field(default_factory=dict)
    # 转换缓存命中标记：命中时不重新调用 MinerU/本地解析器。
    cached: bool = False
    cache_key: str = ""


@dataclass
class PreflightResult:
    ok: bool = True
    category_guess: str = ""
    title_guess: str = ""
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    info: dict[str, Any] = field(default_factory=dict)
    duplicate_of: str = ""
    status_note: str = ""
    findings: list["Finding"] = field(default_factory=list)

    @property
    def has_blocking_error(self) -> bool:
        return not self.ok

    @classmethod
    def from_dict(cls, data: dict) -> "PreflightResult":
        payload = dict(data or {})
        payload["findings"] = [Finding.from_dict(f) for f in payload.get("findings", [])]
        return cls(**payload)


@dataclass
class DocumentRecord:
    """一个输入文件（可能来自 ZIP）的完整状态。"""

    doc_id: str
    source_path: str
    original_name: str
    suffix: str
    size: int = 0
    sha256: str = ""
    archive_member: str = ""
    category: str = ""
    confidence: float = 0.0
    title: str = ""
    security: int = 1
    publish_date: str = ""
    status: str = "待处理"
    message: str = ""
    preflight: PreflightResult = field(default_factory=PreflightResult)
    metadata: MetadataBlock | None = None
    raw_markdown: str = ""
    cleaned_markdown: str = ""
    images: list[ImageAsset] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    summary: CheckSummary = field(default_factory=CheckSummary)
    output_dir: str = ""
    # 过程资料目录（质检报告、清洗记录、元数据 JSON、转换日志等），不在成果夹。
    audit_dir: str = ""
    base_name: str = ""
    conversion_log: str = ""
    conversion_ms: int = 0
    # 云端 MinerU 上传清单（一个文件一条；失败回退也记录）
    cloud_uploads: list[dict] = field(default_factory=list)
    repair_log: list[dict] = field(default_factory=list)
    keyword_index: list[dict] = field(default_factory=list)
    force_mineru: bool = False
    manual_remote_approval: bool = False
    # 上传前敏感性提示（仅命中类别，绝不存原文/凭据值）。默认公开不等于可外传。
    sensitivity_guard: list[str] = field(default_factory=list)
    ai_usage: list[dict] = field(default_factory=list)
    web_cleanup: dict = field(default_factory=dict)
    # 智能体批处理：转换缓存命中、整篇处理耗时、断点续跑复用。
    cache_hit: bool = False
    duration_sec: float = 0.0
    # P2：分阶段耗时（毫秒）：convert/analyze/model/clean/validate/package/zip_check/total。
    timings: dict = field(default_factory=dict)
    resumed: bool = False

    def to_dict(self) -> dict:
        return {
            "doc_id": self.doc_id,
            "source_path": self.source_path,
            "original_name": self.original_name,
            "suffix": self.suffix,
            "size": self.size,
            "sha256": self.sha256,
            "archive_member": self.archive_member,
            "category": self.category,
            "confidence": self.confidence,
            "title": self.title,
            "security": self.security,
            "publish_date": self.publish_date,
            "status": self.status,
            "message": self.message,
            "preflight": asdict(self.preflight),
            "metadata": self.metadata.to_dict() if self.metadata else None,
            "raw_markdown": self.raw_markdown,
            "cleaned_markdown": self.cleaned_markdown,
            "images": [asdict(i) for i in self.images],
            "findings": [f.to_dict() for f in self.findings],
            "summary": asdict(self.summary),
            "output_dir": self.output_dir,
            "audit_dir": self.audit_dir,
            "base_name": self.base_name,
            "cloud_uploads": self.cloud_uploads,
            "repair_log": self.repair_log,
            "keyword_index": self.keyword_index,
            "sensitivity_guard": self.sensitivity_guard,
            "ai_usage": self.ai_usage,
            "web_cleanup": self.web_cleanup,
            "cache_hit": self.cache_hit,
            "duration_sec": self.duration_sec,
            "timings": self.timings,
            "resumed": self.resumed,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "DocumentRecord":
        rec = cls(
            doc_id=data.get("doc_id", ""),
            source_path=data.get("source_path", ""),
            original_name=data.get("original_name", ""),
            suffix=data.get("suffix", ""),
            size=int(data.get("size", 0) or 0),
            sha256=data.get("sha256", ""),
            archive_member=data.get("archive_member", ""),
            category=data.get("category", ""),
            confidence=float(data.get("confidence", 0) or 0),
            title=data.get("title", ""),
            security=int(data.get("security", 1) or 1),
            publish_date=data.get("publish_date", ""),
            status=data.get("status", "待处理"),
            message=data.get("message", ""),
            raw_markdown=data.get("raw_markdown", ""),
            cleaned_markdown=data.get("cleaned_markdown", ""),
            output_dir=data.get("output_dir", ""),
            audit_dir=data.get("audit_dir", ""),
            base_name=data.get("base_name", ""),
            cloud_uploads=data.get("cloud_uploads", []) or [],
            repair_log=data.get("repair_log", []) or [],
            keyword_index=data.get("keyword_index", []) or [],
            sensitivity_guard=data.get("sensitivity_guard", []) or [],
            ai_usage=data.get("ai_usage", []) or [],
            web_cleanup=data.get("web_cleanup", {}) or {},
            cache_hit=bool(data.get("cache_hit", False)),
            duration_sec=float(data.get("duration_sec", 0) or 0),
            timings=dict(data.get("timings", {}) or {}),
            resumed=bool(data.get("resumed", False)),
        )
        if data.get("preflight"):
            rec.preflight = PreflightResult.from_dict(data["preflight"])
        if data.get("metadata"):
            rec.metadata = MetadataBlock.from_dict(data["metadata"])
        rec.images = [ImageAsset(**i) for i in data.get("images", [])]
        rec.findings = [Finding.from_dict(f) for f in data.get("findings", [])]
        if data.get("summary"):
            payload = dict(data["summary"])
            findings = [Finding.from_dict(f) for f in payload.pop("findings", [])]
            rec.summary = CheckSummary(**payload)
            rec.summary.findings = findings
        return rec


def write_json(path: str | Path, payload: Any) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


@dataclass
class BatchResult:
    batch_id: str
    started_at: str = field(default_factory=now_iso)
    finished_at: str = ""
    records: list[DocumentRecord] = field(default_factory=list)
    output_root: str = ""
    work_root: str = ""
    interrupted: bool = False

    def add(self, record: DocumentRecord) -> None:
        self.records.append(record)

    def counts(self) -> dict[str, int]:
        out = {"total": len(self.records), LEVEL_PASS: 0, LEVEL_REVIEW: 0, LEVEL_FAIL: 0,
               "failed": 0}
        for rec in self.records:
            if rec.status == "失败":
                out["failed"] += 1
            status = getattr(getattr(rec, "summary", None), "status", LEVEL_REVIEW)
            out[status] = out.get(status, 0) + 1
        return out
