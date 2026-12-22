"""批量任务编排：导入、逐文件处理、事件回调与取消。"""

from __future__ import annotations

import json
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from .agent import build_review_queue, write_metrics
from .cache import ConversionCache, RunLedger, rules_fingerprint
from .config.defaults import APP_VERSION, CATEGORY_BY_KEY
from .config.settings import Settings
from .errors import CancelledError, DocCleanError
from .ingest import CollectedInput, collect_inputs
from .models import BatchResult, DocumentRecord, CheckSummary, write_json
from .pipeline import DocumentProcessor, ProcessOptions
from .process_store import default_process_dir
from .utils import now_iso, safe_filename
from .user_paths import normalize_optional_dir, normalize_output_path, prepare_output_dir


@dataclass
class BatchOptions:
    inputs: list[str]
    output_dir: str
    category: str | None = None
    security: int | None = None
    force_mineru: bool = False
    offline: bool = True
    # MinerU 精准解析 API：公开 Word/PDF（含旧版 DOC）共用云端路线并默认自动上传；
    # cloud_approved 为空表示自动模式，非空时作为显式 allowlist（兼容旧调用）。
    mineru_cloud: bool = False
    cloud_approved: set[str] = field(default_factory=set)
    cloud_consent: bool = False
    # 自动在线：未勾选“完全离线”即按公开文档发送给 DeepSeek，不再逐文件确认。
    auto_online: bool = False
    remote_consent: bool = False
    remote_approved: set[str] = field(default_factory=set)
    remote_sensitive_approved: set[str] = field(default_factory=set)
    kb_tree: bool = False
    domain: str = ""
    work_dir: str = ""
    skip_duplicates: bool = True
    # 智能体模式：转换缓存 + 断点续跑台账 + 待复核队列 + 批次指标。
    agent_mode: bool = False
    resume: bool = False
    cache_dir: str = ""
    review_dir: str = ""


class BatchRunner:
    """在后台线程中运行；通过 on_event 汇报进度，cancel() 可随时中止。"""

    def __init__(self, settings: Settings | dict, options: BatchOptions,
                 on_event: Callable[[dict], None] | None = None):
        self.settings = settings
        self.options = options
        self.on_event = on_event or (lambda event: None)
        self._cancelled = False
        raw = settings.raw() if hasattr(settings, "raw") else dict(settings)
        self.settings_dict = raw
        self.batch_id = time.strftime("%Y%m%d-%H%M%S")
        # 路径在进入任务编排前统一成绝对路径，不依赖启动目录或项目位置。
        self.output_root = normalize_output_path(options.output_dir)
        process_root = default_process_dir()
        self.work_root = Path(normalize_optional_dir(options.work_dir)
                              or (process_root / "work" / self.batch_id))
        self.ingest_dir = self.work_root / "import"
        self.job_root = self.work_root / "jobs"
        self.result = BatchResult(batch_id=self.batch_id, output_root=str(self.output_root),
                                  work_root=str(self.work_root))
        self.rules_hash = rules_fingerprint(self.settings_dict)
        self.cache_enabled = bool(options.agent_mode or options.resume or options.cache_dir)
        self.cache_root = Path(normalize_optional_dir(options.cache_dir)
                               or (process_root / "cache"))
        self.cache = ConversionCache(self.cache_root) if self.cache_enabled else None
        self.ledger = (RunLedger(self.cache_root / "ledger")
                       if self.cache_enabled else None)
        self.agent_info: dict = {}

    # ------------------------------------------------------------------
    def cancel(self) -> None:
        self._cancelled = True

    def _emit(self, kind: str, **payload) -> None:
        event = {"kind": kind, "batch_id": self.batch_id, "at": now_iso(), **payload}
        try:
            self.on_event(event)
        except Exception:
            pass

    def _log(self, message: str) -> None:
        self._emit("log", message=message)

    def _check_cancel(self) -> None:
        if self._cancelled:
            raise CancelledError("批次已取消")

    def _ledger_mode(self) -> dict:
        opts = self.options
        return {
            "offline": bool(opts.offline),
            "auto_online": bool(opts.auto_online),
            "force_mineru": bool(opts.force_mineru),
            "mineru_cloud": bool(opts.mineru_cloud),
            "kb_tree": bool(opts.kb_tree),
            "domain": opts.domain or "",
        }

    def _ledger_key(self, item: CollectedInput, security: int,
                    category: str = "") -> str:
        sha = item.probe.sha256 if item.probe else ""
        return self.ledger.key_for(
            sha, self.rules_hash, security=security,
            category=category or "auto", mode=self._ledger_mode())

    # ------------------------------------------------------------------
    def run(self) -> BatchResult:
        opts = self.options
        run_started = time.time()
        # 再试写一次：目录可能在全批预检后、正式开始前被移动或变成只读。
        output_dir = prepare_output_dir(self.output_root)
        self.work_root.mkdir(parents=True, exist_ok=True)
        self._log(f"过程资料（非提交成果）：{self.work_root}")
        self._emit("batch_start", total=0, output_dir=str(output_dir))
        if not opts.inputs:
            raise DocCleanError("未选择任何输入文件")
        self._log("正在导入文件并做安全解压……")
        items = collect_inputs(opts.inputs, self.ingest_dir)
        total = len(items)
        self._emit("batch_start", total=total, output_dir=str(output_dir))
        if not items:
            raise DocCleanError("没有找到可处理的 DOC/DOCX/PDF/TXT/MD 文件")
        security = opts.security if opts.security is not None else int(
            self.settings_dict.get("naming", {}).get("security", 1))
        # CLI 的 --remote-consent 视为对本批次非敏感文件的确认；敏感文件仍需
        # 显式列在 remote_sensitive_approved 中（界面逐文件勾选）。
        approved = set(opts.remote_approved)
        if opts.remote_consent and not approved:
            approved = {item.original_name for item in items}
        cloud_approved = set(opts.cloud_approved)
        if opts.cloud_consent and not cloud_approved:
            cloud_approved = {item.original_name for item in items
                              if Path(item.original_name).suffix.lower()
                              in (".pdf", ".doc", ".docx")}
        mineru = None
        try:
            from .conversion.mineru import MinerUAdapter
            mineru = MinerUAdapter(self.settings_dict.get("mineru", {}))
        except Exception:
            mineru = None
        done = 0
        for index, item in enumerate(items, start=1):
            if self._cancelled:
                self.result.interrupted = True
                break
            self._emit("item_start", index=index, total=total,
                       name=item.original_name, duplicate_of=item.duplicate_of)
            if opts.skip_duplicates and item.duplicate_of:
                record = DocumentRecord(
                    doc_id=safe_filename(Path(item.original_name).stem, 60),
                    source_path=str(item.path), original_name=item.original_name,
                    suffix=Path(item.original_name).suffix.lower(),
                    size=item.probe.size if item.probe else 0,
                    sha256=item.probe.sha256 if item.probe else "",
                    security=security, category=opts.category or "",
                    status="需人工复核",
                    message=f"与“{item.duplicate_of}”内容重复，已跳过处理")
                record.summary = CheckSummary()
                record.summary.unverifiable = ["重复文件已跳过，未生成成果包"]
                record.summary.recompute([])
                self.result.add(record)
                self._emit("item_done", index=index, total=total, record=record.to_dict())
                done += 1
                continue
            job_dir = self.job_root / f"{index:03d}-{safe_filename(Path(item.original_name).stem, 40)}"
            ledger_key = ""
            if (opts.resume and self.ledger is not None and item.probe
                    and item.probe.sha256):
                ledger_key = self._ledger_key(item, security, opts.category or "")
                hit = self.ledger.lookup(ledger_key)
                if hit:
                    try:
                        payload = json.loads(
                            Path(hit["record_path"]).read_text(encoding="utf-8"))
                        record = DocumentRecord.from_dict(payload)
                        record.resumed = True
                        record.duration_sec = 0.0
                        record.message = (record.message or "") + "（断点续跑：复用已有成果）"
                        self.result.add(record)
                        done += 1
                        self._log(f"断点续跑：{item.original_name} 规则未变化，复用已有成果")
                        self._emit("item_done", index=index, total=total,
                                   record=record.to_dict(), resumed=True)
                        continue
                    except (OSError, ValueError, TypeError) as exc:
                        self._log(f"断点续跑记录不可用，重新处理：{exc}")

            def progress(stage: str, percent: int, message: str = "",
                         _index=index, _name=item.original_name) -> None:
                overall = int(((_index - 1) + percent / 100) / total * 100)
                self._emit("stage", index=_index, total=total, name=_name,
                           stage=stage, percent=percent, overall=overall, message=message)

            processor = DocumentProcessor(self.settings_dict, mineru=mineru,
                                          progress=progress, cancel=lambda: self._cancelled,
                                          logger=self._log)
            process_options = ProcessOptions(
                output_dir=str(output_dir), category=opts.category, security=security,
                force_mineru=opts.force_mineru, offline=opts.offline,
                mineru_cloud=opts.mineru_cloud, cloud_approved=cloud_approved,
                auto_online=opts.auto_online,
                remote_consent=opts.remote_consent,
                remote_approved=approved, remote_sensitive_approved=opts.remote_sensitive_approved,
                kb_tree=opts.kb_tree, domain=opts.domain,
                cache_dir=str(self.cache_root) if self.cache_enabled else "")
            try:
                record = processor.process(item, job_dir, process_options)
            except CancelledError:
                self.result.interrupted = True
                self._emit("item_done", index=index, total=total,
                           record={"original_name": item.original_name, "status": "已取消"})
                break
            except DocCleanError as exc:
                record = DocumentRecord(
                    doc_id=safe_filename(Path(item.original_name).stem, 60),
                    source_path=str(item.path), original_name=item.original_name,
                    suffix=Path(item.original_name).suffix.lower(),
                    size=item.probe.size if item.probe else 0,
                    sha256=item.probe.sha256 if item.probe else "",
                    security=security, category=opts.category or "",
                    status="失败", message=exc.message)
                record.summary = CheckSummary()
                record.summary.recompute([])
                self._emit("error", index=index, name=item.original_name, message=exc.message)
            except Exception as exc:
                record = DocumentRecord(
                    doc_id=safe_filename(Path(item.original_name).stem, 60),
                    source_path=str(item.path), original_name=item.original_name,
                    suffix=Path(item.original_name).suffix.lower(),
                    size=item.probe.size if item.probe else 0,
                    sha256=item.probe.sha256 if item.probe else "",
                    security=security, category=opts.category or "",
                    status="失败", message=f"{type(exc).__name__}: {exc}")
                record.summary = CheckSummary()
                record.summary.recompute([])
                self._emit("error", index=index, name=item.original_name,
                           message=record.message, traceback=traceback.format_exc())
            self.result.add(record)
            if self.ledger is not None:
                try:
                    key = ledger_key or self._ledger_key(
                        item, security, opts.category or "")
                    self.ledger.put(key, {
                        "status": record.status,
                        "output_dir": record.output_dir,
                        "zip_path": getattr(record.summary, "zip_path", ""),
                        "record_path": str(job_dir / "record.json"),
                        "base_name": record.base_name,
                        "title": record.title,
                        "category": record.category,
                        "security": security,
                        "sha256": record.sha256,
                        "rules_hash": self.rules_hash,
                    })
                except Exception as exc:
                    self._log(f"断点续跑台账写入失败：{exc}")
            done += 1
            self.result.interrupted = self.result.interrupted or self._cancelled
            self._emit("item_done", index=index, total=total, record=record.to_dict())
        self.result.finished_at = now_iso()
        agent_info: dict = {}
        if opts.agent_mode:
            try:
                review = build_review_queue(
                    self.result.records, output_dir,
                    review_dir=opts.review_dir or str(self.work_root / "review"),
                    batch_id=self.batch_id)
                metrics = write_metrics(
                    self.result.records, output_dir, self.batch_id,
                    rules_hash=self.rules_hash,
                    elapsed_sec=time.time() - run_started,
                    path=str(self.work_root / "批次指标.json"))
                agent_info = {"review": review, "metrics": metrics}
                self._log(
                    f"智能体复核队列：{len(review.get('items', []))} 篇，"
                    f"索引 {review.get('index', '')}")
                self._log(f"批次指标：{metrics}")
            except Exception as exc:
                self._log(f"智能体复核队列/指标生成失败：{exc}")
                agent_info = {"error": f"{type(exc).__name__}: {exc}"}
        self.agent_info = agent_info
        counts = self.result.counts()
        uploads: list[dict] = []
        for rec in self.result.records:
            for upload in rec.cloud_uploads:
                uploads.append({"document": rec.original_name, **upload})
        summary = {"batch_id": self.batch_id, "finished_at": self.result.finished_at,
                   "counts": counts, "output_root": str(output_dir),
                   "work_root": str(self.work_root),
                   "interrupted": self.result.interrupted,
                   "app_version": APP_VERSION,
                   "mineru_uploads": uploads,
                   "agent": agent_info,
                   "records": [r.to_dict() for r in self.result.records]}
        manifest_path = self.work_root / "MinerU上传清单.json"
        try:
            write_json(str(self.work_root / "batch.json"), summary)
            if uploads:
                write_json(str(manifest_path), {
                    "batch_id": self.batch_id, "uploads": uploads})
        except Exception:
            pass
        if uploads:
            self._log(f"MinerU 云端上传清单：{len(uploads)} 个文件，见 {manifest_path}")
        self._emit("batch_done", counts=counts, interrupted=self.result.interrupted,
                   output_dir=str(output_dir), result_path=str(self.work_root / "batch.json"),
                   uploads=uploads,
                   agent=agent_info,
                   upload_manifest=str(manifest_path) if uploads else "",
                   work_root=str(self.work_root))
        return self.result
