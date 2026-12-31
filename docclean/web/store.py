"""Persistent job/draft store and background runner for the local Web workbench."""
from __future__ import annotations

import copy
import json
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from ..ai.providers import build_llm_client, llm_provider, missing_config_message, provider_model, provider_name
from ..analysis.sensitivity_guard import source_sensitivity_hints
from ..batch import BatchOptions, BatchRunner
from ..config.defaults import APP_VERSION, CATEGORY_BY_KEY, SETTINGS_SCHEMA_VERSION
from ..config.settings import SettingsStore, default_config_dir
from ..conversion.mineru_cloud import MinerUCloudAdapter
from ..conversion.mineru_local import LocalMinerUAdapter
from ..errors import DocCleanError
from ..ingest import collect_inputs
from ..models import DocumentRecord, assign_missing_finding_ids
from ..packager import write_zip
from ..rework import confirm_findings as apply_confirm_findings
from ..rework import keyword_lines, revalidate_record, reapply_metadata, replace_keyword_lines
from ..utils import now_iso, safe_filename

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,80}$")


class WebError(Exception):
    """A user-facing API error with a stable HTTP status."""

    def __init__(self, status_code: int, detail: str):
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + "." + uuid.uuid4().hex[:8] + ".tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default


def sanitize_upload_name(raw: str) -> str:
    """Keep a display extension but strip directories and Windows-illegal chars."""
    name = Path((raw or "").replace("\\", "/")).name
    p = Path(name)
    stem = safe_filename(p.stem or "未命名", 100)
    ext = p.suffix.lower()
    if ext and re.fullmatch(r"\.[a-z0-9]{1,10}", ext):
        return stem + ext
    return stem


def _validate_url(value: Any, field: str) -> str:
    text = str(value or "").strip()
    if not text or len(text) > 500:
        raise WebError(400, field + "不能为空且不能超过 500 字符")
    parts = urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise WebError(400, field + "必须是合法的 http(s) 地址")
    if parts.username or parts.password:
        raise WebError(400, field + "不能内嵌用户名或密码")
    if any(ch.isspace() for ch in text):
        raise WebError(400, field + "不能包含空白字符")
    return text.rstrip("/")


class WebStore:
    """Local data directory + single-worker job queue.

    Only a small job index is kept on disk; results are read from the same
    BatchRunner batch.json contract as the desktop pipeline.  No rule or
    cleaning logic lives here.
    """

    def __init__(self, data_root: str | Path | None = None, *, start_worker: bool = True):
        override = data_root or os.environ.get("DOCCLEAN_WEB_DATA") or (default_config_dir() / "web")
        self.root = Path(override).expanduser().resolve()
        self.drafts_dir = self.root / "drafts"
        self.uploads_dir = self.root / "uploads"
        self.preflight_dir = self.root / "preflight"
        self.jobs_dir = self.root / "jobs"
        self.outputs_dir = self.root / "outputs"
        self.work_dir = self.root / "work"
        self.downloads_dir = self.root / "downloads"
        for d in (self.root, self.drafts_dir, self.uploads_dir, self.preflight_dir,
                  self.jobs_dir, self.outputs_dir, self.work_dir, self.downloads_dir):
            d.mkdir(parents=True, exist_ok=True)
        self.settings_store = SettingsStore(self.root / "settings.json")
        self._lock = threading.RLock()
        self._worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="docclean-web")
        self._active_job_id: str | None = None
        self._active_runner: BatchRunner | None = None
        self._closed = False
        self._recover_interrupted()

    # ------------------------------------------------------------------ basics
    def _require_id(self, value: str) -> str:
        if not value or not _ID_RE.fullmatch(value):
            raise WebError(404, "任务或草稿不存在")
        return value

    def new_draft_id(self) -> str:
        return "d" + uuid.uuid4().hex[:16]

    def draft_upload_dir(self, draft_id: str) -> Path:
        return self.uploads_dir / self._require_id(draft_id)

    def _draft_path(self, draft_id: str) -> Path:
        return self.drafts_dir / (draft_id + ".json")

    def _job_path(self, job_id: str) -> Path:
        return self.jobs_dir / (job_id + ".json")

    def _recover_interrupted(self) -> None:
        for file in sorted(self.jobs_dir.glob("*.json")):
            data = _read_json(file)
            if isinstance(data, dict) and data.get("status") in ("queued", "running"):
                data["status"] = "interrupted"
                data["stage"] = "服务重启，任务中断"
                data["error"] = "服务在任务运行期间重启；已处理完成的记录保留，请重新提交。"
                data["updated_at"] = _now()
                _write_json(file, data)

    # ------------------------------------------------------------------ drafts
    def finalize_draft(self, draft_id: str) -> dict:
        """Preflight uploaded files with the same ingest probe as the desktop app."""
        uid = self._require_id(draft_id)
        upload_dir = self.uploads_dir / uid
        files = sorted([p for p in upload_dir.iterdir() if p.is_file()]) if upload_dir.is_dir() else []
        if not files:
            raise WebError(400, "没有收到可读取的上传文件")
        errors: list[str] = []
        try:
            collected = collect_inputs([str(p) for p in files], self.preflight_dir / uid, errors_out=errors)
        except DocCleanError as exc:
            raise WebError(400, "上传文件预检失败：" + getattr(exc, "message", str(exc))) from exc
        if not collected:
            raise WebError(400, "未找到可处理的 DOC/DOCX/PDF/TXT/MD 文件" + (("：" + "；".join(errors[:3])) if errors else ""))
        items = []
        for idx, it in enumerate(collected):
            probe = it.probe
            hits = source_sensitivity_hints(it.path, it.original_name)
            items.append({
                "index": idx, "original_name": it.original_name, "archive_member": it.archive_member,
                "suffix": Path(it.original_name).suffix.lower(),
                "size": probe.size if probe else 0, "pages": probe.pages if probe else 0,
                "paragraphs": getattr(probe, "paragraph_count", 0) if probe else 0,
                "title_hint": getattr(probe, "title_hint", "") if probe else "",
                "sha256": probe.sha256 if probe else "",
                "duplicate_of": it.duplicate_of or "",
                "warnings": list(it.warnings or []) + list(getattr(probe, "warnings", []) or []),
                "sensitivity_hints": list(hits or []),
            })
        draft = {"id": uid, "created_at": _now(), "inputs": [str(p) for p in files],
                 "items": items, "errors": errors[:50]}
        _write_json(self._draft_path(uid), draft)
        return draft

    def get_draft(self, draft_id: str) -> dict:
        uid = self._require_id(draft_id)
        data = _read_json(self._draft_path(uid))
        if not isinstance(data, dict):
            raise WebError(404, "草稿不存在")
        return data

    # ------------------------------------------------------------------ jobs
    def _summarize_records(self, records: list[dict]) -> list[dict]:
        out = []
        for idx, rec in enumerate(records):
            summary = rec.get("summary") or {}
            out.append({
                "index": idx, "original_name": rec.get("original_name", ""),
                "title": rec.get("title", ""), "category": rec.get("category", ""),
                "security": rec.get("security", 1), "status": rec.get("status", ""),
                "summary_status": summary.get("status", "需人工复核"),
                "counts": summary.get("counts") or {}, "message": rec.get("message", ""),
                "suffix": rec.get("suffix", ""),
            })
        return out

    def _counts_from_records(self, records: list[dict]) -> dict:
        out = {"total": len(records), "通过": 0, "需人工复核": 0, "未通过": 0, "failed": 0}
        for rec in records:
            if rec.get("status") == "失败":
                out["failed"] += 1
            state = (rec.get("summary") or {}).get("status", "需人工复核")
            out[state] = out.get(state, 0) + 1
        return out

    def _public_job(self, job: dict, *, include_logs: bool = True) -> dict:
        out = copy.deepcopy(job)
        out.pop("input_paths", None)
        out.pop("cancel_requested", None)
        if not include_logs:
            out.pop("logs", None)
        return out

    def list_jobs(self) -> list[dict]:
        items = []
        for file in self.jobs_dir.glob("*.json"):
            job = _read_json(file)
            if isinstance(job, dict):
                items.append(self._public_job(job, include_logs=False))
        items.sort(key=lambda j: j.get("created_at", ""), reverse=True)
        return items

    def get_job(self, job_id: str) -> dict:
        job = self._load_job(self._require_id(job_id))
        if job is None:
            raise WebError(404, "任务不存在")
        return self._public_job(job)

    def _load_job(self, job_id: str) -> dict | None:
        data = _read_json(self._job_path(job_id))
        return data if isinstance(data, dict) else None

    def _save_job(self, job: dict) -> None:
        job["updated_at"] = _now()
        _write_json(self._job_path(job["id"]), job)

    def _append_log(self, job: dict, text: str, level: str = "info") -> None:
        logs = job.setdefault("logs", [])
        logs.append({"at": _now(), "level": level, "text": str(text)[:2000]})
        if len(logs) > 800:
            del logs[: len(logs) - 800]

    def _mineru_adapter(self, settings) -> MinerUCloudAdapter:
        service = str(settings.get("mineru.service", "official") or "official")
        if service in ("local_http", "local"):
            return LocalMinerUAdapter(settings.get("mineru", {}) or {})
        return MinerUCloudAdapter(settings.get("mineru", {}) or {})

    def create_job(self, body: dict) -> dict:
        draft = self.get_draft(str(body.get("draft_id") or ""))
        settings = self.settings_store.load()
        category = str(body.get("category") or "").strip()
        if category and category not in CATEGORY_BY_KEY:
            raise WebError(400, "未知文档类别")
        try:
            security = int(body.get("security") or settings.get("naming.security", 1))
        except (TypeError, ValueError):
            raise WebError(400, "密级必须是 1-4 的整数")
        if security not in (1, 2, 3, 4):
            raise WebError(400, "密级必须是 1-4 的整数")
        offline = bool(body.get("offline", True))
        model_enabled = bool(body.get("model_enabled", False)) and not offline
        mineru_enabled = bool(body.get("mineru_enabled", False)) and not offline
        names = {str(i.get("original_name", "")) for i in draft.get("items", [])}
        raw_approved = body.get("remote_sensitive_approved") or []
        if not isinstance(raw_approved, list):
            raise WebError(400, "逐文件授权必须是文件名列表")
        approved = sorted({str(x) for x in raw_approved if str(x)})
        if set(approved) - names:
            raise WebError(400, "逐文件授权包含不属于此草稿的文件名")
        if model_enabled:
            try:
                client = build_llm_client(settings)
                configured = bool(client.configured())
                msg = missing_config_message(settings)
            except Exception as exc:
                raise WebError(409, f"辅助模型配置无效：{type(exc).__name__}: {exc}") from exc
            if not configured:
                raise WebError(409, msg)
        if mineru_enabled:
            try:
                status = self._mineru_adapter(settings).detect(refresh=True)
                configured, msg = bool(status.configured), status.message
            except Exception as exc:
                raise WebError(409, f"MinerU 配置无效：{type(exc).__name__}: {exc}") from exc
            if not configured:
                raise WebError(409, msg or "所选 MinerU 服务尚未配置")
        job_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
        job = {
            "id": job_id, "created_at": _now(), "updated_at": _now(),
            "status": "queued", "stage": "排队中", "progress": 0, "message": "",
            "error": "", "current": 0, "total": len(draft.get("items", [])),
            "records": [], "counts": {}, "logs": [],
            "draft_id": draft["id"], "input_paths": list(draft.get("inputs", [])),
            "output_dir": str(self.outputs_dir / job_id), "work_dir": str(self.work_dir / job_id),
            "options": {"category": category, "security": security, "offline": offline,
                        "model_enabled": model_enabled, "mineru_enabled": mineru_enabled,
                        "remote_sensitive_approved": approved,
                        "kb_tree": bool(body.get("kb_tree", False)),
                        "domain": str(body.get("domain") or "")[:80],
                        "provider": provider_name(settings), "model": provider_model(settings)},
        }
        self._append_log(job, f"已入队：{len(draft.get('items', []))} 个文件；{job['options']['provider']}；完全离线={offline}", "info")
        with self._lock:
            self._save_job(job)
        if self._closed:
            raise WebError(503, "服务正在关闭")
        self._worker.submit(self._run_job, job_id)
        return self._public_job(job)

    def cancel_job(self, job_id: str) -> dict:
        jid = self._require_id(job_id)
        runner = None
        with self._lock:
            job = self._load_job(jid)
            if job is None:
                raise WebError(404, "任务不存在")
            if job.get("status") == "queued":
                job["status"] = "canceled"
                job["stage"] = "已取消（尚未开始）"
                job["finished_at"] = _now()
                self._append_log(job, "用户取消了排队任务", "warn")
                self._save_job(job)
                return self._public_job(job)
            if job.get("status") != "running":
                raise WebError(409, "任务已经结束，无需取消")
            job["cancel_requested"] = True
            job["stage"] = "正在取消…"
            runner = self._active_runner if self._active_job_id == jid else None
            self._append_log(job, "已请求取消，等待当前步骤安全退出", "warn")
            self._save_job(job)
        if runner is not None:
            runner.cancel()
        return self.get_job(jid)

    def _on_event(self, job_id: str, event: dict) -> None:
        kind = event.get("kind", "")
        try:
            with self._lock:
                job = self._load_job(job_id)
                if job is None:
                    return
                if kind == "log":
                    self._append_log(job, str(event.get("message", "")), "info")
                elif kind == "batch_start":
                    if event.get("total"):
                        job["total"] = int(event["total"])
                    job["stage"] = "已开始"
                elif kind == "item_start":
                    job["current"] = int(event.get("index") or 0)
                    job["stage"] = ("处理 " + str(event.get("name", "")))[:200]
                elif kind == "stage":
                    job["current"] = int(event.get("index") or job.get("current") or 0)
                    try:
                        job["progress"] = max(0, min(100, int(event.get("overall") or 0)))
                    except (TypeError, ValueError):
                        pass
                    job["stage"] = str(event.get("stage") or "")[:200]
                    job["message"] = str(event.get("message") or "")[:300]
                elif kind == "item_done":
                    idx = int(event.get("index") or len(job.get("records", [])) + 1) - 1
                    rec = event.get("record") or {}
                    if isinstance(rec, dict):
                        summary = rec.get("summary") or {}
                        brief = {"index": idx, "original_name": rec.get("original_name", event.get("name", "")),
                                 "title": rec.get("title", ""), "category": rec.get("category", ""),
                                 "security": rec.get("security", job["options"]["security"]),
                                 "status": rec.get("status", ""),
                                 "summary_status": summary.get("status", "需人工复核"),
                                 "counts": summary.get("counts") or {}, "message": rec.get("message", ""),
                                 "suffix": rec.get("suffix", "")}
                        recs = job.setdefault("records", [])
                        while len(recs) <= idx:
                            recs.append({})
                        recs[idx] = brief
                    job["current"] = int(event.get("index") or idx + 1)
                    job["progress"] = max(job.get("progress", 0), int(job["current"] / max(1, job["total"]) * 100))
                elif kind == "error":
                    self._append_log(job, "错误：" + str(event.get("message") or ""), "error")
                elif kind == "batch_done":
                    job["counts"] = event.get("counts") or job.get("counts") or {}
                    job["progress"] = 100
                    if event.get("interrupted"):
                        job["stage"] = "正在结束取消的任务"
                self._save_job(job)
        except Exception:
            pass

    def _run_job(self, job_id: str) -> None:
        runner: BatchRunner | None = None
        try:
            with self._lock:
                job = self._load_job(job_id)
                if job is None or job.get("status") != "queued":
                    return
                job["status"] = "running"
                job["started_at"] = _now()
                job["stage"] = "准备中"
                self._active_job_id = job_id
                self._save_job(job)
            settings = self.settings_store.load()
            opts = job["options"]
            options = BatchOptions(
                inputs=[str(x) for x in job.get("input_paths", [])],
                output_dir=job["output_dir"], category=opts.get("category") or None,
                security=int(opts.get("security") or 1), offline=bool(opts.get("offline", True)),
                mineru_cloud=bool(opts.get("mineru_enabled", False)),
                auto_online=bool(opts.get("model_enabled", False)),
                cloud_approved=set(), cloud_consent=False,
                remote_consent=False, remote_approved=set(),
                remote_sensitive_approved=set(opts.get("remote_sensitive_approved") or []),
                kb_tree=bool(opts.get("kb_tree", False)), domain=str(opts.get("domain") or ""),
                work_dir=job["work_dir"], skip_duplicates=True, agent_mode=False, resume=False,
            )
            runner = BatchRunner(settings.raw(), options, on_event=lambda ev: self._on_event(job_id, ev))
            with self._lock:
                self._active_runner = runner
                latest = self._load_job(job_id) or job
                if latest.get("cancel_requested"):
                    runner.cancel()
            result = runner.run()
            records = self._read_batch_records(Path(job["work_dir"]))
            with self._lock:
                latest = self._load_job(job_id) or job
                latest["records"] = self._summarize_records(records)
                latest["counts"] = result.counts()
                latest["status"] = "canceled" if result.interrupted else "completed"
                latest["stage"] = "已取消（保留已完成部分）" if result.interrupted else "处理完成"
                latest["progress"] = 100 if not result.interrupted else latest.get("progress", 0)
                latest["finished_at"] = _now()
                latest["message"] = ""
                latest["record_count"] = len(records)
                self._append_log(latest, "任务已取消；已完成的成果保留" if result.interrupted else "任务处理结束", "warn" if result.interrupted else "info")
                self._save_job(latest)
        except Exception as exc:
            detail = str(exc) if isinstance(exc, DocCleanError) else f"{type(exc).__name__}: {exc}"
            try:
                with self._lock:
                    latest = self._load_job(job_id)
                    if latest is not None:
                        latest["status"] = "failed"
                        latest["stage"] = "失败"
                        latest["error"] = detail[:2000]
                        latest["finished_at"] = _now()
                        latest["message"] = detail[:500]
                        self._append_log(latest, "任务失败：" + detail[:2000], "error")
                        self._save_job(latest)
            except Exception:
                pass
        finally:
            with self._lock:
                if self._active_job_id == job_id:
                    self._active_job_id = None
                    self._active_runner = None

    def _read_batch_records(self, work_dir: Path) -> list[dict]:
        data = _read_json(work_dir / "batch.json", {}) or {}
        records = data.get("records") or []
        return records if isinstance(records, list) else []

    def _job_and_records(self, job_id: str) -> tuple[dict, list[dict]]:
        job = self._load_job(self._require_id(job_id))
        if job is None:
            raise WebError(404, "任务不存在")
        records = self._read_batch_records(Path(job.get("work_dir", "")))
        return job, records

    def _check_record_index(self, records: list[dict], index: int) -> int:
        if not isinstance(index, int) or index < 0 or index >= len(records):
            raise WebError(404, "记录不存在")
        return index

    def _record_artifacts_raw(self, rec: dict) -> list[dict]:
        audit = Path(rec.get("audit_dir") or "")
        if not rec.get("audit_dir") or not audit.is_dir():
            return []
        return [{"name": p.name, "size": p.stat().st_size} for p in sorted(audit.iterdir()) if p.is_file()]

    def _web_record(self, rec: dict, index: int, job_id: str) -> dict:
        payload = copy.deepcopy(rec)
        for key in ("source_path", "output_dir", "audit_dir"):
            payload.pop(key, None)
        summary = payload.get("summary")
        if isinstance(summary, dict):
            summary.pop("files", None)
        for image in payload.get("images") or []:
            if isinstance(image, dict):
                image.pop("source", None)
                image.pop("stored", None)
        payload["index"] = index
        payload["keyword_lines"] = keyword_lines(rec.get("cleaned_markdown", ""))
        payload["artifacts"] = self._record_artifacts_raw(rec)
        # Older records may predate the stable finding ids now stamped by the
        # validator.  Mirror the same deterministic convention in the Web
        # payload so they remain individually confirmable without rewriting
        # the stored record first.
        for number, finding in enumerate(payload.get("findings") or [], start=1):
            if isinstance(finding, dict) and not finding.get("finding_id"):
                finding["finding_id"] = f"F{number:04d}"
        return payload

    def get_record(self, job_id: str, index: int) -> dict:
        job, records = self._job_and_records(job_id)
        self._check_record_index(records, index)
        return self._web_record(records[index], index, job_id)

    def _save_record_changes(self, job_id: str, index: int, records: list[dict], rec: DocumentRecord, note: str = "") -> dict:
        new_payload = rec.to_dict()
        records[index] = new_payload
        job = self._load_job(self._require_id(job_id))
        if job is None:
            raise WebError(404, "任务不存在")
        batch_path = Path(job.get("work_dir", "")) / "batch.json"
        batch = _read_json(batch_path, {}) or {}
        batch["records"] = records
        batch["counts"] = self._counts_from_records(records)
        _write_json(batch_path, batch)
        if rec.audit_dir:
            rp = Path(rec.audit_dir).parent / "record.json"
            try:
                _write_json(rp, new_payload)
            except OSError:
                pass
        with self._lock:
            job = self._load_job(job_id) or job
            job["records"] = self._summarize_records(records)
            job["counts"] = batch["counts"]
            self._append_log(job, note or "记录已更新并重新质检", "info")
            self._save_job(job)
        return self._web_record(new_payload, index, job_id)

    def update_markdown(self, job_id: str, index: int, markdown: str, note: str = "") -> dict:
        job, records = self._job_and_records(job_id)
        self._check_record_index(records, index)
        if not isinstance(markdown, str):
            raise WebError(400, "Markdown 必须是字符串")
        if len(markdown) > 5_000_000:
            raise WebError(413, "Markdown 过大")
        rec = DocumentRecord.from_dict(records[index])
        settings = self.settings_store.load().raw()
        try:
            revalidate_record(rec, settings, cleaned_override=markdown, note="Web 人工编辑并保存 Markdown")
        except Exception as exc:
            raise WebError(422, f"保存后重检失败：{type(exc).__name__}: {exc}") from exc
        return self._save_record_changes(job_id, index, records, rec, "保存 Markdown 修改并重新质检")

    def update_metadata(self, job_id: str, index: int, values: dict) -> dict:
        job, records = self._job_and_records(job_id)
        self._check_record_index(records, index)
        if not isinstance(values, dict) or not values:
            raise WebError(400, "没有可保存的元数据")
        rec = DocumentRecord.from_dict(records[index])
        if rec.metadata is None:
            raise WebError(400, "该记录没有元数据块")
        known = set(rec.metadata.field_names())
        unknown = set(values) - known
        if unknown:
            raise WebError(400, "未知元数据字段：" + "、".join(sorted(unknown)[:5]))
        changed = False
        for name, raw in values.items():
            value = str(raw if raw is not None else "").strip()
            if len(value) > 500 or "\n" in value or "\r" in value:
                raise WebError(400, "元数据值必须是单行文本且不超过 500 字符")
            field = rec.metadata.get(name)
            if field is not None and field.value != value:
                rec.metadata.set_value(name, value, confidence=1.0, source="人工编辑")
                changed = True
        if not changed:
            return self._web_record(rec.to_dict(), index, job_id)
        md = reapply_metadata(rec.cleaned_markdown, rec.metadata)
        try:
            revalidate_record(rec, self.settings_store.load().raw(), cleaned_override=md, note="Web 人工修改元数据")
        except Exception as exc:
            raise WebError(422, f"保存元数据后重检失败：{type(exc).__name__}: {exc}") from exc
        return self._save_record_changes(job_id, index, records, rec, "保存元数据修改并重新质检")

    def update_keywords(self, job_id: str, index: int, keywords: list[str]) -> dict:
        job, records = self._job_and_records(job_id)
        self._check_record_index(records, index)
        if not isinstance(keywords, list):
            raise WebError(400, "keywords 必须是字符串列表")
        rec = DocumentRecord.from_dict(records[index])
        old = keyword_lines(rec.cleaned_markdown)
        if len(keywords) != len(old):
            raise WebError(400, f"关键词行数量不一致：当前 {len(old)} 行，提交 {len(keywords)} 行；清空一行会删除该关键词")
        cleaned_vals = []
        for raw in keywords:
            if not isinstance(raw, str):
                raise WebError(400, "关键词必须是字符串")
            value = raw.strip()
            if len(value) > 120 or "\n" in value or "\r" in value or "**" in value:
                raise WebError(400, "关键词必须是单行文本、最多 120 字符且不能含 **")
            cleaned_vals.append(value)
        new_md, applied = replace_keyword_lines(rec.cleaned_markdown, cleaned_vals)
        try:
            revalidate_record(rec, self.settings_store.load().raw(), cleaned_override=new_md, note="Web 人工修改关键词")
        except Exception as exc:
            raise WebError(422, f"保存关键词后重检失败：{type(exc).__name__}: {exc}") from exc
        return self._save_record_changes(job_id, index, records, rec, "保存关键词修改并重新质检")

    def confirm_record_findings(self, job_id: str, index: int, finding_ids: list[str]) -> dict:
        job, records = self._job_and_records(job_id)
        self._check_record_index(records, index)
        if not isinstance(finding_ids, list) or not finding_ids:
            raise WebError(400, "请选择要人工确认的质检项")
        rec = DocumentRecord.from_dict(records[index])
        assign_missing_finding_ids(rec.findings)
        known = {f.finding_id for f in rec.findings}
        wanted = [str(x) for x in finding_ids]
        if set(wanted) - known:
            raise WebError(400, "未知质检项编号")
        fresh = [f.finding_id for f in rec.findings if f.finding_id in set(wanted) and not f.manually_confirmed]
        if fresh:
            apply_confirm_findings(rec, self.settings_store.load().raw(), fresh)
            return self._save_record_changes(job_id, index, records, rec, f"人工确认 {len(fresh)} 项并重新生成报告")
        return self._web_record(rec.to_dict(), index, job_id)

    def recheck_record(self, job_id: str, index: int) -> dict:
        job, records = self._job_and_records(job_id)
        self._check_record_index(records, index)
        rec = DocumentRecord.from_dict(records[index])
        try:
            revalidate_record(rec, self.settings_store.load().raw(), note="Web 手动重新质检")
        except Exception as exc:
            raise WebError(422, f"重新质检失败：{type(exc).__name__}: {exc}") from exc
        return self._save_record_changes(job_id, index, records, rec, "重新质检完成")

    def artifact_path(self, job_id: str, index: int, name: str) -> Path:
        job, records = self._job_and_records(job_id)
        self._check_record_index(records, index)
        rec = records[index]
        audit_s = rec.get("audit_dir") or ""
        if not audit_s:
            raise WebError(404, "该记录没有过程资料")
        audit = Path(audit_s).resolve()
        clean = unquote(name)
        if not clean or Path(clean).name != clean or "\\" in clean or "/" in clean or clean in (".", ".."):
            raise WebError(400, "非法的资料名")
        candidate = (audit / clean).resolve()
        if candidate.parent != audit or not candidate.is_file():
            raise WebError(404, "资料不存在")
        return candidate

    def image_path(self, job_id: str, index: int, name: str) -> Path:
        job, records = self._job_and_records(job_id)
        self._check_record_index(records, index)
        rec = records[index]
        if not rec.get("output_dir"):
            raise WebError(404, "该记录没有成果目录")
        images = (Path(rec["output_dir"]) / "images").resolve()
        clean = unquote(name)
        if not clean or Path(clean).name != clean or "\\" in clean or "/" in clean:
            raise WebError(400, "非法的图片名")
        candidate = (images / clean).resolve()
        if candidate.parent != images or not candidate.is_file():
            raise WebError(404, "图片不存在")
        return candidate

    def pdf_page_cache_dir(self, job_id: str, index: int) -> Path:
        """Audit-local cache for rendered original PDF pages (never in the deliverable)."""
        job, records = self._job_and_records(job_id)
        self._check_record_index(records, index)
        rec = records[index]
        audit = rec.get("audit_dir")
        base = Path(audit) if audit else (Path(job.get("work_dir", "")) / "audit")
        target = base / "pdf-pages"
        target.mkdir(parents=True, exist_ok=True)
        return target

    def original_path(self, job_id: str, index: int) -> Path:
        job, records = self._job_and_records(job_id)
        self._check_record_index(records, index)
        rec = records[index]
        if not rec.get("output_dir"):
            raise WebError(404, "该记录没有原始文件副本")
        folder = Path(rec["output_dir"]).resolve()
        suffix = rec.get("suffix") or ""
        candidate = (folder / (rec.get("base_name", "") + suffix)).resolve()
        if candidate.parent != folder or not candidate.is_file():
            matches = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == suffix.lower()]
            if len(matches) != 1:
                raise WebError(404, "原始文件不存在")
            candidate = matches[0].resolve()
        return candidate

    def list_output_files(self, job_id: str) -> list[dict]:
        job = self._load_job(self._require_id(job_id))
        if job is None:
            raise WebError(404, "任务不存在")
        root = Path(job.get("output_dir") or "")
        if not root.is_dir():
            return []
        return [{"path": p.relative_to(root).as_posix(), "size": p.stat().st_size}
                for p in sorted(root.rglob("*")) if p.is_file()]

    def record_zip_path(self, job_id: str, index: int) -> Path:
        job, records = self._job_and_records(job_id)
        self._check_record_index(records, index)
        rec = records[index]
        folder = Path(rec.get("output_dir") or "")
        if not rec.get("output_dir") or not folder.is_dir():
            raise WebError(409, "该记录没有可下载的成果（可能为重复文件或失败）")
        dest_dir = self.downloads_dir / self._require_id(job_id)
        dest_dir.mkdir(parents=True, exist_ok=True)
        target = dest_dir / f"record-{index}.zip"
        write_zip(folder, target)
        return target

    def job_zip_path(self, job_id: str) -> Path:
        job = self._load_job(self._require_id(job_id))
        if job is None:
            raise WebError(404, "任务不存在")
        root = Path(job.get("output_dir") or "")
        if not root.is_dir():
            raise WebError(409, "任务没有可下载的成果")
        dest_dir = self.downloads_dir / self._require_id(job_id)
        dest_dir.mkdir(parents=True, exist_ok=True)
        target = dest_dir / "batch.zip"
        write_zip(root, target)
        return target

    # ------------------------------------------------------------------ settings/status
    def settings_payload(self) -> dict:
        settings = self.settings_store.load()
        raw = settings.raw()
        provider = llm_provider(settings)
        provider_section = "qwen" if provider == "local_qwen" else "deepseek"
        pconf = raw.get(provider_section, {})
        try:
            client = build_llm_client(settings)
            llm_configured = bool(client.configured())
            llm_message = "已配置，可点击测试连接" if llm_configured else missing_config_message(settings)
        except Exception as exc:
            llm_configured = False
            llm_message = f"配置无效：{type(exc).__name__}: {exc}"
        service = str(raw.get("mineru", {}).get("service") or "official")
        if service not in ("official", "local_http", "local"):
            service = "official"
        try:
            st = self._mineru_adapter(settings).detect(refresh=True)
            mineru_configured, mineru_message = bool(st.configured), st.message
            mineru_base = st.base_url
        except Exception as exc:
            mineru_configured, mineru_message, mineru_base = False, f"配置无效：{type(exc).__name__}: {exc}", ""
        return {
            "app": {"name": "DocClean Studio", "version": APP_VERSION, "data_root": str(self.root)},
            "llm": {"provider": provider, "name": provider_name(settings), "model": pconf.get("model", ""),
                    "base_url": pconf.get("base_url", ""), "configured": llm_configured,
                    "message": llm_message,
                    # Both stored profiles let the settings form switch provider without
                    # copying one provider's URL/model into the other. No secrets here.
                    "profiles": {
                        "deepseek": {"base_url": (raw.get("deepseek") or {}).get("base_url", ""),
                                     "model": (raw.get("deepseek") or {}).get("model", "")},
                        "local_qwen": {"base_url": (raw.get("qwen") or {}).get("base_url", ""),
                                       "model": (raw.get("qwen") or {}).get("model", "")},
                    }},
            "mineru": {"service": service, "configured": mineru_configured, "message": mineru_message,
                       "base_url": mineru_base, "local_base_url": raw.get("mineru", {}).get("local", {}).get("base_url", "")},
            "defaults": {"security": int(raw.get("naming", {}).get("security", 1) or 1),
                         "offline": True, "category": ""},
            "categories": [{"key": k, "name": v.name, "code": v.code} for k, v in CATEGORY_BY_KEY.items()],
            "security_labels": {"1": "公开", "2": "内部", "3": "秘密", "4": "机密"},
            "upload": {"max_mb": int(os.environ.get("DOCCLEAN_WEB_MAX_UPLOAD_MB", "512"))},
            "privacy": {"secret_by_env": "DeepSeek/MinerU 密钥只从环境变量或系统密钥库读取；Web 界面不会写入明文密钥。"},
        }

    def update_settings(self, body: dict) -> dict:
        allowed = {"llm_provider", "llm_base_url", "llm_model", "mineru_service",
                   "mineru_local_base_url", "offline_mode", "security"}
        unknown = set(body) - allowed
        if unknown:
            raise WebError(400, "不支持的设置字段：" + "、".join(sorted(unknown)[:5]))
        settings = self.settings_store.load()
        provider = llm_provider(settings)
        if "llm_provider" in body:
            val = str(body["llm_provider"] or "")
            if val not in ("deepseek", "local_qwen"):
                raise WebError(400, "未知辅助模型提供方")
            settings.set("llm.provider", val)
            provider = val
        if "llm_base_url" in body:
            url = _validate_url(body["llm_base_url"], "接口地址")
            settings.set(("qwen" if provider == "local_qwen" else "deepseek") + ".base_url", url)
        if "llm_model" in body:
            model = str(body["llm_model"] or "").strip()
            if not model or len(model) > 200 or any(c in model for c in "\r\n"):
                raise WebError(400, "模型名不能为空且必须为单行文本")
            settings.set(("qwen" if provider == "local_qwen" else "deepseek") + ".model", model)
        if "mineru_service" in body:
            service = str(body["mineru_service"] or "")
            if service not in ("official", "local_http"):
                raise WebError(400, "未知 MinerU 服务类型")
            settings.set("mineru.service", service)
        if "mineru_local_base_url" in body:
            settings.set("mineru.local.base_url", _validate_url(body["mineru_local_base_url"], "本地 MinerU 地址"))
        if "offline_mode" in body:
            if not isinstance(body["offline_mode"], bool):
                raise WebError(400, "offline_mode 必须是布尔值")
            settings.set("general.offline_mode", body["offline_mode"])
        if "security" in body:
            try:
                security = int(body["security"])
            except (TypeError, ValueError):
                raise WebError(400, "默认密级必须是 1-4 的整数")
            if security not in (1, 2, 3, 4):
                raise WebError(400, "默认密级必须是 1-4 的整数")
            settings.set("naming.security", security)
        settings.set("version", SETTINGS_SCHEMA_VERSION)
        self.settings_store.save(settings)
        return self.settings_payload()

    def test_llm_connection(self) -> dict:
        try:
            client = build_llm_client(self.settings_store.load())
            if not client.configured():
                return {"ok": False, "message": "尚未配置：请设置环境变量或系统凭据后保存配置。"}
            ok, message = client.test_connection()
            return {"ok": bool(ok), "message": str(message)}
        except Exception as exc:
            return {"ok": False, "message": f"连接失败：{type(exc).__name__}: {exc}"}

    def shutdown(self) -> None:
        self._closed = True
        runner = self._active_runner
        if runner is not None:
            try:
                runner.cancel()
            except Exception:
                pass
        self._worker.shutdown(wait=False, cancel_futures=True)
