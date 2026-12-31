"""单文档任务流水线：导入 → 转换 → 分类 → 元数据 → 预检 → 清洗 → 质检 → 打包。"""

from __future__ import annotations

import shutil
import time
import traceback
from dataclasses import dataclass, field, replace
from pathlib import Path

from .ai.client import RemoteAssist
from .ai.providers import build_llm_client, llm_provider, missing_config_message, provider_name
from .ai.usage import UsageLedger
from .analysis.classifier import classify_document
from .analysis.keywords import anchor_key, summary_keyword_quality
from .analysis.metadata import extract_metadata
from .config.defaults import METADATA_TEMPLATES
from .analysis.preflight import run_preflight
from .analysis.sensitivity_guard import source_sensitivity_hints, text_sensitivity_hints
from .analysis.webpage import strip_web_chrome
from .cache import ConversionCache
from .cleaner import Cleaner, CleanOptions, Repair
from .config.defaults import (
    CATEGORY_BY_KEY, META_UNKNOWN, SECURITY_LEVELS, category_config, segment_rule_for,
)
from .conversion.mineru import MinerUAdapter
from .conversion.mineru_cloud import MinerUCloudAdapter
from .conversion.mineru_local import LocalMinerUAdapter
from .form_layout import restore_form_layouts
from .errors import (
    CancelledError, ConversionError, ConversionIncomplete, DocCleanError,
    MinerUNotAvailable,
)
from .ingest import CollectedInput, probe_file
from .models import DocumentRecord, LEVEL_FAIL, LEVEL_REVIEW, assign_missing_finding_ids, write_json
from .naming import build_base_name
from .packager import (
    archive_unreferenced_images, package_document, write_text_file,
)
from .parsers.docx_parser import DocxParser
from .parsers.pdf_cover import extract_pdf_cover_text, parse_standard_cover
from .parsers.txt_parser import TxtParser
from .report import render_repair_log, render_report
from .utils import (
    ensure_windows_safe, read_text_best_effort, safe_filename, sha256_file,
)
from .validator import Validator


@dataclass
class ProcessOptions:
    output_dir: str
    category: str | None = None
    security: int = 1
    force_mineru: bool = False
    offline: bool = True
    # 公开 Word/PDF（含旧版 DOC）共用同一条 MinerU 云端解析路线。
    mineru_cloud: bool = False
    cloud_approved: set[str] = field(default_factory=set)
    # 自动在线：只要未勾选“完全离线”，就按公开文档自动发送本地文本片段；
    # 不再逐文件弹窗确认。保留 remote_consent 供旧调用方使用。
    auto_online: bool = False
    remote_consent: bool = False
    # 已逐文件确认可发送的原始文件名；敏感文件另需在 remote_sensitive_approved 中。
    remote_approved: set[str] = field(default_factory=set)
    remote_sensitive_approved: set[str] = field(default_factory=set)
    kb_tree: bool = False
    domain: str = ""
    # 智能体模式：转换结果按内容哈希缓存，改清洗规则时无需重跑 MinerU。
    cache_dir: str = ""


@dataclass
class Stage:
    name: str
    percent: int


class DocumentProcessor:
    def __init__(self, settings: dict, *, mineru: MinerUAdapter | None = None,
                 mineru_cloud: MinerUCloudAdapter | None = None,
                 progress=None, cancel=None, logger=None, usage_ledger: UsageLedger | None = None):
        raw_getter = getattr(settings, "raw", None)
        if callable(raw_getter):
            settings = raw_getter()
        self.settings = settings
        self.mineru = mineru or MinerUAdapter(settings.get("mineru", {}))
        self.mineru_service = str(settings.get("mineru", {}).get("service", "official") or "official")
        if mineru_cloud is not None:
            self.mineru_cloud = mineru_cloud
        elif self.mineru_service in ("local_http", "local"):
            self.mineru_cloud = LocalMinerUAdapter(settings.get("mineru", {}))
        else:
            self.mineru_service = "official"
            self.mineru_cloud = MinerUCloudAdapter(settings.get("mineru", {}))
        self.progress = progress or (lambda stage, percent, message="": None)
        self.cancel = cancel or (lambda: False)
        self.logger = logger or (lambda message: None)
        # DeepSeek 用量台账：只记录 token/模型/用途，不记录提示词、回复或密钥。
        self._usage_ledger = usage_ledger

    def _record_deepseek_usage(self, event: dict) -> None:
        """DeepSeekClient 成功调用后的用量回调；记录失败不影响主流程。"""
        try:
            if self._usage_ledger is None:
                self._usage_ledger = UsageLedger()
            dates = (self.settings.get("deepseek", {}) or {}).get("offpeak_dates", []) or []
            self._usage_ledger.append_event(event, offpeak_dates=dates)
        except Exception as exc:
            self.logger("DeepSeek 用量本地记录失败（不影响处理）：" + type(exc).__name__)

    def _check_cancel(self) -> None:
        if self.cancel():
            raise CancelledError("任务已取消")

    def _stage(self, name: str, percent: int, message: str = "") -> None:
        self.logger(f"[{percent:3d}%] {name} {message}")
        self.progress(name, percent, message)

    def _remote_assist(self, options: ProcessOptions, record: DocumentRecord,
                       sensitive: bool) -> RemoteAssist | None:
        """在线闸门：完全离线是唯一总开关；提供方可为 DeepSeek 或本地 OpenAI 兼容千问。

        auto_online=True 时，未勾选“完全离线”就按公开文档自动发送本地文本片段，
        不再逐文件确认；旧的 remote_consent/remote_approved 路径仍保留给 API 调用方。
        """
        if options.offline:
            return None
        # 默认公开不等于已获准把内部材料发到远程。强敏感性提示命中时，
        # 即使 auto_online=True 也必须先取得单文件明确批准。
        guard_hits = list(getattr(record, "sensitivity_guard", []) or [])
        approved_sensitive = self._is_approved(record.original_name,
                                               options.remote_sensitive_approved)
        if guard_hits and not approved_sensitive:
            self.logger("隐私保护：敏感性预检命中（" + "、".join(guard_hits[:4])
                         + "），该文件未获单文件远程批准，保持本地处理")
            return None
        # 用户把批次密级设为内部/秘密/机密，或本地规则判断内容敏感时，同样
        # 必须逐文件明确批准；auto_online 只取消普通公开文件的逐文件确认。
        if sensitive and not approved_sensitive:
            self.logger("隐私保护：" + record.original_name
                         + " 属敏感材料，未获单文件远程批准，保持本地处理")
            return None
        if not options.auto_online:
            if not options.remote_consent:
                return None
            name = record.original_name
            if not self._is_approved(name, options.remote_approved):
                self.logger(f"未授权发送：{name} 不在逐文件确认列表中，保持本地处理")
                return None
            if sensitive and not self._is_approved(name, options.remote_sensitive_approved):
                self.logger(f"隐私保护：{name} 为内部/秘密/机密文件，未获单文件远程许可")
                return None
        if getattr(self, "_assist_client", None) is None:
            sink = self._record_deepseek_usage if llm_provider(self.settings) == "deepseek" else None
            client = build_llm_client(self.settings, usage_sink=sink)
            if not client.configured():
                self.logger(missing_config_message(self.settings))
                return None
            self._assist_client = client
        if options.auto_online:
            approved_note = "已获本次单文件远程批准，" if sensitive else "按公开文档处理，"
            self.logger(
                f"在线模式（{provider_name(self.settings)}）：{record.original_name} " + approved_note
                + "只发送本地解析文本片段，不上传原文件")
        return RemoteAssist(self._assist_client, self.settings, offline=False,
                            sensitive=sensitive, consent=True)

    @staticmethod
    def _is_approved(name: str, approved: set[str]) -> bool:
        """兼容旧版保存的完整路径和只保存文件名的授权集合。"""
        if name in approved or Path(name).name in approved:
            return True
        return any(Path(p).name == Path(name).name for p in approved)

    @staticmethod
    def _remap_image_links(markdown: str, images: list) -> str:
        """把在线关键词二次清洗后的旧图片链接映射回第一遍的规范文件名。"""
        import re as _re
        from urllib.parse import unquote

        mapping: dict[str, str] = {}
        for asset in images or []:
            old = getattr(asset, "source", "")
            rel = getattr(asset, "relative", "")
            if old and rel:
                mapping[Path(unquote(str(old))).name] = str(rel).replace("\\", "/")
        if not mapping:
            return markdown

        def replace(match: _re.Match) -> str:
            alt, dest = match.group(1), match.group(2).strip()
            if dest.startswith("<") and dest.endswith(">"):
                dest = dest[1:-1].strip()
            name = Path(unquote(dest)).name
            new = mapping.get(name)
            if new:
                new = str(new).replace("\\", "/").replace(" ", "%20")
            return f"![{alt}]({new})" if new else match.group(0)

        return _re.sub(r"!\[([^\]]*)\]\(([^)\n]+)\)", replace, markdown or "")

    @staticmethod
    def _keyword_chunks(text: str, limit: int = 4500,
                        max_chunks: int = 0) -> list[str]:
        """按段落/句子边界切块；max_chunks=0 表示覆盖全文，不截断尾部。"""
        import re as _re
        from .utils import split_sentences

        paragraphs = [p.strip() for p in _re.split(r"\n\s*\n", text or "")
                      if p.strip()]
        chunks: list[str] = []
        current = ""
        cap = max_chunks if max_chunks and max_chunks > 0 else 10 ** 9
        for paragraph in paragraphs:
            pieces = [paragraph]
            if len(paragraph) > limit:
                pieces = split_sentences(paragraph) or [paragraph]
            for piece in pieces:
                if len(piece) > limit:
                    piece = piece[:limit]
                if current and len(current) + len(piece) + 1 > limit:
                    chunks.append(current)
                    current = ""
                current = (current + "\n" + piece).strip() if current else piece
                if len(chunks) >= cap:
                    break
            if len(chunks) >= cap:
                break
        if current and len(chunks) < cap:
            chunks.append(current)
        return chunks

    @staticmethod
    def _keyword_context(title: str, category: str, chunk: str,
                         previous: str, limit: int = 240) -> str:
        """构造短上下文卡：只发送标题/类别/当前章节/前文摘录，不发送 PDF 或全文。"""
        from .config.defaults import CATEGORY_BY_KEY

        section = ""
        for line in chunk.splitlines():
            stripped = line.strip()
            if stripped.startswith("#"):
                section = stripped.lstrip("#").strip()
        cat_name = CATEGORY_BY_KEY.get(category).name if category in CATEGORY_BY_KEY else ""
        parts = []
        if title:
            parts.append(f"文档标题：{title[:60]}")
        if cat_name:
            parts.append(f"文档类别：{cat_name}")
        if section:
            parts.append(f"当前章节：{section[:60]}")
        if previous:
            tail = " ".join(previous.split())[-max(60, limit // 2):]
            parts.append(f"前文摘录：{tail}")
        return "\n".join(parts)[:max(0, limit)]

    def _remote_block_keywords(self, assist: RemoteAssist, requests: list[dict],
                               record: DocumentRecord, *, title: str = "",
                               category: str = "") -> dict[str, str]:
        """为正文块获取模型关键词候选；候选须通过原文证据与要旨校验。"""
        config = dict(self.settings.get("deepseek", {}) or {})
        try:
            limit = max(500, int(config.get("keyword_chunk_chars", 4500) or 4500))
            context_chars = max(0, int(config.get("keyword_context_chars", 240) or 0))
        except (TypeError, ValueError):
            limit, context_chars = 4500, 240
        batches: list[list[dict]] = []
        current: list[dict] = []
        current_chars = 0
        for req in requests:
            size = len(str(req.get("text") or "")) + 40
            if current and (current_chars + size > limit or len(current) >= 20):
                batches.append(current)
                current, current_chars = [], 0
            current.append(req)
            current_chars += size
        if current:
            batches.append(current)

        mapping: dict[str, str] = {}
        failed_blocks = 0
        unmatched = 0
        chars_sent = 0
        attempts = 0
        retried_blocks = 0
        rejected = 0
        for idx, batch in enumerate(batches, 1):
            self._check_cancel()
            context = self._keyword_context(
                title, category, "\n".join(str(r.get("heading") or "") for r in batch), "",
                context_chars) if context_chars else ""
            pending = list(batch)
            feedback: list[str] = []
            # 最多一轮返修：本地证据校验不通过时，把具体原因回传模型重写；
            # 不直接把不合规的候选写入成果。
            for round_no in range(2):
                if not pending:
                    break
                self._check_cancel()
                attempts += 1
                payload = [{"id": str(r["id"]), "heading": str(r.get("heading") or ""),
                            "text": str(r.get("text") or "")} for r in pending]
                chars_sent += sum(len(p["text"]) + len(p["heading"]) for p in payload) + len(context)
                try:
                    if feedback:
                        value = assist.keywords_blocks(payload, context=context, feedback=feedback)
                    else:
                        value = assist.keywords_blocks(payload, context=context)
                except DocCleanError as exc:
                    failed_blocks += len(pending)
                    self.logger(f"按需关键词第{idx}/{len(batches)}批失败，保留本地结果：{exc}")
                    pending = []
                    break
                by_id = {str(r["id"]): r for r in pending}
                returned: set[str] = set()
                round_feedback: list[str] = []
                for item in value.get("keywords", []):
                    if not isinstance(item, dict):
                        continue
                    bid = str(item.get("id", "")).strip()
                    if bid not in by_id:
                        unmatched += 1
                        continue
                    returned.add(bid)
                    req = by_id[bid]
                    kw = str(item.get("keyword", "")).strip()
                    gist = str(item.get("gist", "")).strip()
                    evidence = str(item.get("evidence", "")).strip()
                    problems = summary_keyword_quality(
                        kw, str(req.get("text") or ""), evidence=evidence, gist=gist,
                        heading=str(req.get("heading") or ""))
                    if not problems:
                        mapping[bid] = kw
                    elif round_no == 0:
                        reason = "；".join(problems[:4])[:240]
                        round_feedback.append(
                            f"[id={bid}] 你上次的候选「{kw or '（空）'}」未通过校验：{reason}。"
                            "请阅读整块后按要求重写 keyword、gist 和逐字 evidence。")
                if round_no == 0:
                    next_pending = [r for r in pending if str(r["id"]) not in mapping]
                    if returned and next_pending:
                        # 返回过有效 id 时补齐缺项；整批 id 全部错配时不再重复请求。
                        unexpected = [str(r["id"]) for r in next_pending
                                      if str(r["id"]) not in returned]
                        for bid in unexpected:
                            round_feedback.append(
                                f"[id={bid}] 上次没有返回这个 id 的关键词；请补上并按其正文逐字引用 evidence。")
                        retried_blocks += len(next_pending)
                        feedback = round_feedback
                        pending = next_pending
                        continue
                    if not returned and not round_feedback:
                        # 兼容旧测试：只返回不存在 id 的结果不触发语义返修。
                        unmatched += len(next_pending)
                    rejected += len(next_pending)
                    failed_blocks += len(next_pending)
                    pending = []
                    break
                # 返修后仍不通过：这些块保留本地规则关键词，并如实记录未获得模型候选。
                left = [r for r in pending if str(r["id"]) not in mapping]
                rejected += len(left)
                failed_blocks += len(left)
                pending = []
        status = "已获取候选" if mapping and not failed_blocks else ("部分失败" if failed_blocks else ("无有效建议" if requests else "无需请求"))
        record.ai_usage.append({
            "purpose": "关键词", "status": status,
            "mode": "按需块", "requests": len(requests),
            "batches": len(batches), "attempts": attempts, "keywords": len(mapping),
            "failed_blocks": failed_blocks, "unmatched": unmatched,
            "rejected": rejected, "retried_blocks": retried_blocks,
            "chars_sent": chars_sent})
        self.logger(
            f"按需关键词：{len(mapping)} 条 / {len(requests)} 个正文块"
            f"（{len(batches)} 批 / {attempts} 次请求，发送 {chars_sent} 字）"
            + (f"，{retried_blocks} 块因证据校验返修" if retried_blocks else "")
            + (f"，{failed_blocks} 块未获合规候选并保留本地规则" if failed_blocks else "")
            + (f"，{unmatched} 条 ID 不匹配已忽略" if unmatched else ""))
        return mapping

    def _remote_keywords(self, assist: RemoteAssist, raw: str,
                         record: DocumentRecord, *, title: str = "",
                         category: str = "") -> dict[str, str]:
        """远程只给关键词候选；分块 + 短上下文，失败或结构不符时保留本地规则。"""
        config = dict(self.settings.get("deepseek", {}) or {})
        try:
            limit = max(500, int(config.get("keyword_chunk_chars", 4500) or 4500))
            # 0 或负数表示不限制块数，覆盖全文；正整数才截断。
            raw_max = config.get("keyword_max_chunks", 0)
            max_chunks = max(0, int(raw_max)) if raw_max not in (None, "") else 0
            context_chars = max(0, int(config.get("keyword_context_chars", 240) or 0))
        except (TypeError, ValueError):
            limit, max_chunks, context_chars = 4500, 0, 240
        chunks = self._keyword_chunks(raw, limit=limit, max_chunks=max_chunks)
        if not chunks:
            return {}
        mapping: dict[str, str] = {}
        failed = 0
        chars_sent = 0
        previous = ""
        for idx, chunk in enumerate(chunks, 1):
            self._check_cancel()
            context = self._keyword_context(title, category, chunk, previous,
                                            context_chars) if context_chars else ""
            sent = len(chunk) + len(context)
            chars_sent += sent
            try:
                payload = assist.keywords(chunk, context=context)
            except DocCleanError as exc:
                failed += 1
                self.logger(f"在线关键词第{idx}/{len(chunks)}块失败，继续本地规则：{exc}")
                previous = chunk
                continue
            previous = chunk
            for item in payload.get("keywords", []):
                if not isinstance(item, dict):
                    continue
                key = anchor_key(str(item.get("anchor", "")))
                kw = str(item.get("keyword", "")).strip()
                if key and kw and len(kw) <= 24:
                    mapping[key] = kw
        status = "已获取候选" if mapping and not failed else (
            "部分失败" if failed else "无有效建议")
        record.ai_usage.append({
            "purpose": "关键词", "status": status,
            "chunks": len(chunks), "keywords": len(mapping),
            "failed_chunks": failed, "doc_chars": len(raw),
            "chars_sent": chars_sent, "context_chars": context_chars})
        self.logger(
            f"在线关键词候选：{len(mapping)} 条 / {len(chunks)} 块；"
            f"文档 {len(raw)} 字，发送 {chars_sent} 字（含上下文 {context_chars} 字/块）"
            + (f"，{failed} 块失败已回退本地规则" if failed else ""))
        return mapping

    # ------------------------------------------------------------------
    def process(self, item: CollectedInput, job_dir: str | Path,
                options: ProcessOptions) -> DocumentRecord:
        started_at = time.time()
        job = Path(job_dir)
        job.mkdir(parents=True, exist_ok=True)
        images_dir = job / "images"
        images_dir.mkdir(parents=True, exist_ok=True)
        probe = item.probe or probe_file(item.path)
        record = DocumentRecord(
            doc_id=safe_filename(Path(item.original_name).stem, 60, fallback="doc"),
            source_path=str(item.path), original_name=item.original_name,
            suffix=Path(item.original_name).suffix.lower(), size=probe.size,
            sha256=probe.sha256, archive_member=item.archive_member,
            security=options.security, status="处理中", force_mineru=options.force_mineru,
        )
        record.summary.started = time.strftime("%Y-%m-%d %H:%M:%S")
        clock_start = time.perf_counter()
        model_ms = 0.0
        try:
            self._stage("预检", 3, item.original_name)
            if item.duplicate_of:
                record.status = "需人工复核"
            self._check_cancel()
            # 必须在任何 MinerU 上传之前检查本地原始文件；默认公开不替代
            # 对内部材料/疑似凭据的人工确认。
            record.sensitivity_guard = source_sensitivity_hints(item.path, item.original_name)
            if record.sensitivity_guard:
                self.logger("敏感性预检命中：" + "、".join(record.sensitivity_guard[:4])
                             + "；未获单文件明确批准前仅本地处理，不发送远程模型")

            # 1. 转换（日志明确区分本地解析器、本机 MinerU 与云端 API）
            self._stage("转换", 8, self._conversion_target(item, record, options))
            conversion = self._convert(item, job, images_dir, record, options)
            record.cache_hit = bool(getattr(conversion, "cached", False))
            record.conversion_log = conversion.log_path
            record.conversion_ms = int(conversion.duration_sec * 1000)
            record.timings["convert_ms"] = int((time.perf_counter() - clock_start) * 1000)
            if getattr(conversion, "cloud_info", None):
                record.cloud_uploads = [dict(conversion.cloud_info)]
            raw = conversion.markdown
            record.raw_markdown = raw
            if not raw.strip():
                raise ConversionError("转换结果为空，已停止后续清洗")
            # 网页打印件：删站点页眉/导航/索引信息/页脚，保留正文。原始文本仍完整
            # 保存在 record.raw_markdown，所有删除都进入清洗记录。
            web = strip_web_chrome(raw)
            record.web_cleanup = web.to_dict()
            analysis_text = web.markdown if web.detected else raw
            if web.detected:
                self.logger(
                    f"网页版式清理：删除 {len(web.removed)} 段非正文（页眉/导航/页脚），"
                    f"正文保留 {len(analysis_text.strip())} 字")
            # 转换后可能看到页眉/脚注里此前未提取出的敏感性标识；补入 guard，
            # 使后续 DeepSeek/千问调用也受单文件批准约束。
            for hint in text_sensitivity_hints(analysis_text):
                if hint not in record.sensitivity_guard:
                    record.sensitivity_guard.append(hint)
            self._check_cancel()

            # 2. 分类（在线辅助只接受类别建议，本地规则仍作兜底）
            analyze_start = time.perf_counter()
            self._stage("分类", 25)
            sensitive = (options.security > 1 or self._looks_sensitive(analysis_text)
                         or bool(record.sensitivity_guard))
            assist = self._remote_assist(options, record, sensitive)
            category = options.category
            confidence = 1.0
            if not category:
                result = classify_document(analysis_text, item.original_name)
                category = result.key
                confidence = result.confidence
                record.preflight = None
            if category not in CATEGORY_BY_KEY:
                category = "generic"
            t0 = time.perf_counter()
            if assist:
                try:
                    suggestion = assist.classify(analysis_text[:4000])
                    suggested = str(suggestion.get("category", ""))
                    if suggested in CATEGORY_BY_KEY and float(suggestion.get("confidence", 0)) >= 0.5:
                        category = suggested
                        confidence = float(suggestion.get("confidence", confidence) or confidence)
                        record.ai_usage.append({
                            "purpose": "分类", "status": "采用", "category": suggested,
                            "confidence": confidence, "reason": str(suggestion.get("reason", ""))[:200]})
                        self.logger(f"在线分类建议：{CATEGORY_BY_KEY[category].name} "
                                    f"（{confidence:.0%}）")
                    else:
                        record.ai_usage.append({"purpose": "分类", "status": "忽略",
                                                "reason": "类别无效或置信度不足"})
                except DocCleanError as exc:
                    record.ai_usage.append({"purpose": "分类", "status": "失败",
                                            "reason": str(exc)[:200]})
                    self.logger(f"在线分类失败，继续本地处理：{exc}")
            model_ms += (time.perf_counter() - t0) * 1000
            record.category = category
            record.confidence = confidence
            rule = segment_rule_for(category, self.settings)

            # 3. 元数据（模型候选只填补本地未命中字段，并标记复核）
            self._stage("元数据", 32)
            model_fields = None
            t0 = time.perf_counter()
            if assist:
                template = METADATA_TEMPLATES.get(
                    category if category in METADATA_TEMPLATES else "generic", [])
                try:
                    payload = assist.metadata(analysis_text[:6000], list(template))
                    model_fields = {str(f.get("name")): f for f in payload.get("fields", [])
                                    if isinstance(f, dict) and f.get("name")}
                    record.ai_usage.append({"purpose": "元数据", "status": "已采用候选",
                                            "fields": sorted(model_fields)[:20]})
                    self.logger(f"在线元数据候选：{len(model_fields)} 项（仅补空字段，需人工复核）")
                except DocCleanError as exc:
                    record.ai_usage.append({"purpose": "元数据", "status": "失败",
                                            "reason": str(exc)[:200]})
                    self.logger(f"在线元数据失败，使用本地规则：{exc}")
            model_ms += (time.perf_counter() - t0) * 1000
            # 标准 PDF：优先读 PDF 文本层封面。MinerU 会把“天津市地方标准”
            # 拆成碎片，甚至漏掉落款发布单位；PDF 原文字段更可靠，且不联网。
            cover_fields = None
            if record.suffix == ".pdf" and category == "standard":
                cover_text = extract_pdf_cover_text(item.path)
                cover_fields = parse_standard_cover(cover_text) or None
                if cover_fields:
                    self.logger(
                        "PDF 封面识别：" + "、".join(cover_fields.keys()))
            translator = None
            if assist:
                def _translate(text: str) -> str:
                    nonlocal model_ms
                    t0 = time.perf_counter()
                    try:
                        value = assist.translate_title(text)
                    except DocCleanError as exc:
                        record.ai_usage.append({"purpose": "英文名称", "status": "失败",
                                                "reason": str(exc)[:200]})
                        self.logger(f"在线英文名称翻译失败，留空待人工填写：{exc}")
                        return ""
                    finally:
                        model_ms += (time.perf_counter() - t0) * 1000
                    if value:
                        record.ai_usage.append({
                            "purpose": "英文名称", "status": "机器翻译候选",
                            "value": value[:160]})
                        self.logger(f"在线英文名称候选（机器翻译，需人工确认）：{value[:120]}")
                    return value
                translator = _translate
            metadata = extract_metadata(analysis_text, category, security_default=options.security,
                                        model_fields=model_fields, web_meta=web.metadata,
                                        cover_fields=cover_fields, translator=translator,
                                        source_name=item.original_name)
            record.metadata = metadata

            # 4. 预检（基于原始转换结果）。元数据已先用 PDF 封面/网页信息/
            # 内层标题提取过，这里把可信标题传给预检，避免标准封面被 MinerU
            # 拆成“天 津 市 地”时误报文件名与正文标题不一致。
            self._stage("预检核对", 38)
            metadata_title = next(
                (f.value.strip() for f in metadata.fields
                 if f.name in ("中文名称", "标题")
                 and f.value.strip() and f.value.strip() != META_UNKNOWN), "")
            standard_no = next(
                (f.value.strip() for f in metadata.fields
                 if f.name == "标准号"
                 and f.value.strip() and f.value.strip() != META_UNKNOWN), "")
            preflight = run_preflight(analysis_text, original_name=item.original_name,
                                      category=category, security=options.security,
                                      probe=probe, filename_date="",
                                      title_hint=metadata_title,
                                      standard_no_hint=standard_no)
            if web.detected:
                preflight.info["web_removed_chars"] = max(
                    0, len(raw.strip()) - len(analysis_text.strip()))
                preflight.info["web_signals"] = list(web.signals)
            record.preflight = preflight
            if record.sensitivity_guard:
                preflight.info["sensitivity_guard_hits"] = list(record.sensitivity_guard)
            record.timings["analyze_ms"] = int(
                (time.perf_counter() - analyze_start - model_ms / 1000) * 1000)
            record.timings["model_ms"] = int(model_ms)

            # 5. 清洗：先做确定性规则；只有本地规则无法概括的疑难块才按需
            # 请求模型，并用稳定 block_id 回填后重跑一次清洗（不重复处理图片）。
            clean_start = time.perf_counter()
            self._stage("清洗", 45)
            title = self._pick_title(metadata, preflight, item.original_name)
            record.title = title
            cleaner = Cleaner(doc_name=title, category=category, rule=rule,
                              settings=self.settings, images_dir=images_dir)
            cleaned = cleaner.clean(analysis_text, metadata)
            if assist and cleaner.keyword_requests:
                self._stage("关键词", 42, "按需在线建议")
                t0 = time.perf_counter()
                mapping = self._remote_block_keywords(
                    assist, cleaner.keyword_requests, record,
                    title=title, category=category)
                model_ms += (time.perf_counter() - t0) * 1000
                if mapping:
                    second = Cleaner(
                        doc_name=title, category=category, rule=rule,
                        settings=self.settings, images_dir=images_dir,
                        options=replace(cleaner.options, rename_images=False),
                        remote_keyword_ids=mapping)
                    cleaned2 = second.clean(analysis_text, metadata)
                    # 第二遍以 rename_images=False 只回填在线关键词；它仍会
                    # 输出原始（可能带空格）图片链接。用第一遍的规范资产名
                    # 重新关联链接，否则随后的孤立图片清理会误删全部图片。
                    if cleaned.images:
                        cleaned2.markdown = self._remap_image_links(
                            cleaned2.markdown, cleaned.images)
                    # 第一遍已完成图片重命名；第二遍只替换关键词，合并两遍的
                    # 清洗记录，避免图片重命名记录丢失或重复。
                    merged: list[Repair] = []
                    seen: set[tuple] = set()
                    for rep in list(cleaned.repairs) + list(cleaned2.repairs):
                        key = (rep.action, rep.line, rep.before, rep.after)
                        if key in seen:
                            continue
                        seen.add(key)
                        merged.append(rep)
                    cleaned2.repairs = merged
                    cleaned2.images = cleaned.images or cleaned2.images
                    if cleaned.warnings:
                        cleaned2.warnings = list(dict.fromkeys(
                            list(cleaned.warnings) + list(cleaned2.warnings)))
                    cleaned = cleaned2
                else:
                    cleaned.warnings.append(
                        f"在线关键词未返回可用候选：{len(cleaner.keyword_requests)} 个疑难块"
                        "保留本地规则结果，需人工复核")
            # 云端 OCR 极少数情况下会漏掉原文的 1–4 个字。只在.docx
            # 原件可读、整条几乎一致且缺失片段前后文唯一匹配时，才按原始
            # DOCX 已有的字词补回；任何不确定情况保持原文由质检报告披露。
            # 此次补回发生在两遍关键词之间之后，不改行号/条号；每处均
            # 记入清洗记录（before/after/理由），并留一条人工复核警告。
            try:
                from .analysis.omission_repair import restore_small_ocr_omissions
                restored = restore_small_ocr_omissions(cleaned.markdown, item.path)
                if restored.get("restored_chars"):
                    cleaned.markdown = restored["markdown"]
                    for item_repair in restored.get("repairs", []):
                        cleaned.repairs.append(Repair(**item_repair))
                    cleaned.warnings.append(
                        f"已按原始 DOCX 逐字核对补回 {restored['restored_chars']} 个 OCR "
                        "漏识别字符（见清洗记录）；未改写其他文字，仍需人工对照原件确认")
            except Exception as exc:
                cleaned.warnings.append(f"OCR 漏字原件核对未执行：{exc}")
            record.cleaned_markdown = cleaned.markdown
            # MinerU 还会为每个表格另存一张截图，但清洗成果使用 HTML 表格，
            # 这些截图没有正文引用且多为无意义哈希名。把它们移出成果 images/，
            # 存到 audit/unreferenced-images 供复核，避免成果夹看起来未完成。
            unreferenced = archive_unreferenced_images(
                images_dir, cleaned.markdown, Path(job) / "audit" / "unreferenced-images")
            if unreferenced:
                cleaned.repairs.extend(
                    Repair(0, "移出未引用图片", name,
                           f"audit/unreferenced-images/{name}",
                           "图片未被清洗后正文引用（常见为 MinerU 额外导出的表格截图）；"
                           "移出成果 images/，原件保留在过程资料备查")
                    for name in unreferenced)
                cleaned.warnings.append(
                    f"已将 {len(unreferenced)} 张未被正文引用的图片移出成果 images/；"
                    "原件保存在过程资料 audit/unreferenced-images，未删除")
            self._check_cancel()
            line_offset = next((r.end_line for r in web.removed
                                if r.start_line == 1), 0)
            web_repairs = [
                Repair(line=r.start_line, action="删除网页非正文",
                       before=r.text[:800], after="",
                       reason=f"{r.reason}（原第{r.start_line}-{r.end_line}行）")
                for r in web.removed]
            shifted_repairs = [
                Repair(line=(r.line + line_offset if r.line else r.line),
                       action=r.action, before=r.before, after=r.after,
                       reason=r.reason)
                for r in cleaned.repairs]
            all_repairs = web_repairs + shifted_repairs
            record.repair_log = [r.to_dict() for r in all_repairs]
            record.keyword_index = cleaned.keywords
            record.images = cleaned.images
            record.timings["clean_ms"] = int(
                (time.perf_counter() - clean_start - model_ms / 1000
                 + record.timings.get("model_ms", 0) / 1000) * 1000)
            record.timings["model_ms"] = int(model_ms)
            self._check_cancel()

            # 6. 命名
            self._stage("命名", 62)
            cat = category_config(category, self.settings)
            publish = metadata.get("发布日期")
            date_value = publish.value if publish and publish.filled else ""
            max_title_len = int((self.settings.get("naming") or {}).get("max_name_chars", 50) or 50)
            naming = build_base_name(code=cat.code, security=options.security,
                                     publish_date=date_value, title=title,
                                     max_title_len=max_title_len)
            record.base_name = naming.base_name
            if naming.needs_review:
                record.status = "需人工复核"
                record.message = "；".join(naming.issues)

            # 7. 质检（打包前）
            validate_start = time.perf_counter()
            self._stage("质检", 70)
            validator = Validator(doc_name=title, category=category, rule=rule,
                                  settings=self.settings)
            summary = validator.run(
                cleaned=cleaned.markdown, raw=raw, metadata=metadata,
                images_dir=images_dir, base_name=record.base_name, code=cat.code,
                security=options.security, title=title, source_ext=record.suffix,
                preflight=preflight, package_zip=None, package_dir=None,
                source_path=str(item.path))
            for warning in cleaned.warnings:
                if len(warning) > 4:
                    validator.add("06-para", "清洗警告", LEVEL_REVIEW, warning)
            summary.recompute(validator.findings)
            record.findings = validator.findings
            record.summary = summary
            record.timings["validate_ms"] = int(
                (time.perf_counter() - validate_start) * 1000)

            # 8. 打包：待提交的成果文件夹只写 清洗MD、原文件、images。
            # 质检报告/清洗记录/元数据/转换日志等过程资料另写 job/audit，
            # 可由界面“打开过程资料”查看；默认不再生成 ZIP。
            package_start = time.perf_counter()
            self._stage("打包", 82)
            audit_dir = Path(job) / "audit"
            record.audit_dir = str(audit_dir)
            conversion_info = {
                "tool": conversion.tool, "tool_version": conversion.tool_version,
                "duration_sec": conversion.duration_sec,
                "cached": bool(getattr(conversion, "cached", False)),
                "log_path": conversion.log_path, "warnings": conversion.warnings,
                "cloud": dict(getattr(conversion, "cloud_info", {}) or {}),
            }
            # 转换日志作为过程资料复制到 audit；报告与日志位于同一目录。
            log_source = Path(conversion.log_path) if conversion.log_path else None
            extra_files: list[tuple[str, Path]] = []
            if log_source and log_source.exists():
                conversion_info["log_path"] = "转换日志.log"
                extra_files.append(("转换日志.log", log_source))
            report_md = render_report(
                doc_name=title, source_name=item.original_name, category=category,
                security=options.security, base_name=record.base_name, summary=summary,
                metadata=metadata, repairs=all_repairs,
                conversion=conversion_info,
                preflight=preflight, extra_notes=self._ai_notes(record))
            repair_md = render_repair_log(all_repairs, cleaned.warnings)
            cat_name = cat.name
            package = package_document(
                output_dir=options.output_dir, base_name=record.base_name,
                source_path=item.path, cleaned_markdown=cleaned.markdown,
                images_dir=images_dir, report_markdown=report_md,
                repair_markdown=repair_md, metadata_json=metadata.to_dict(),
                category_dir=cat_name, domain=options.domain or cat.domain,
                kb_tree=options.kb_tree, create_zip=False, extra_files=extra_files,
                audit_dir=audit_dir)
            record.timings["package_ms"] = int(
                (time.perf_counter() - package_start) * 1000)
            record.output_dir = package.package_dir

            # 9. 成果目录结构检查 → 把检查结果写回最终报告。
            self._stage("成果目录检查", 92)
            pkg_validator = Validator(doc_name=title, category=category, rule=rule,
                                      settings=self.settings)
            pkg_findings = pkg_validator.check_package(
                base_name=record.base_name, source_ext=record.suffix,
                images_dir=images_dir, package_zip=None,
                package_dir=package.package_dir)
            all_findings = list(record.findings) + list(pkg_findings)
            assign_missing_finding_ids(all_findings)
            summary.recompute(all_findings)
            summary.unverifiable = [
                note for note in summary.unverifiable
                if "尚未打包" not in note and "成果目录尚未生成" not in note]
            record.findings = all_findings
            final_report = render_report(
                doc_name=title, source_name=item.original_name, category=category,
                security=options.security, base_name=record.base_name, summary=summary,
                metadata=metadata, repairs=all_repairs,
                conversion=conversion_info,
                preflight=preflight, extra_notes=self._ai_notes(record))
            report_path = Path(package.audit_dir or audit_dir) / "质检报告.md"
            write_text_file(report_path, final_report)
            record.summary = summary
            record.status = "已完成" if summary.status != "需人工复核" else "需人工复核"
            if summary.counts.get(LEVEL_FAIL):
                record.status = "未通过"
            record.summary.zip_path = ""
            record.summary.files = package.files
            record.timings["total_ms"] = int(
                (time.perf_counter() - clock_start) * 1000)
            record.duration_sec = round(time.time() - started_at, 3)
            write_json(str(job / "record.json"), record.to_dict())
            self._stage("完成", 100, record.status)
            return record
        except CancelledError:
            record.status = "已取消"
            record.message = "用户取消"
            record.duration_sec = round(time.time() - started_at, 3)
            write_json(str(job / "record.json"), record.to_dict())
            raise
        except DocCleanError as exc:
            record.status = "失败"
            record.message = str(exc)
            record.duration_sec = round(time.time() - started_at, 3)
            write_json(str(job / "record.json"), record.to_dict())
            raise
        except Exception as exc:  # 未预期错误
            record.status = "失败"
            record.message = f"{type(exc).__name__}: {exc}"
            record.duration_sec = round(time.time() - started_at, 3)
            write_json(str(job / "record.json"), record.to_dict())
            self.logger(traceback.format_exc())
            raise ConversionError(f"处理失败：{record.message}") from exc

    # ------------------------------------------------------------------
    _CLEANED_MD_LABELS = (
        "标准号：", "中文名称：", "英文名称：", "发布日期：", "实施日期：",
        "发布单位：", "提出单位：", "归口单位：", "起草单位：", "主要起草人：",
        "适用范围：", "引用标准：", "抄送单位：", "修订状态：", "密级：",
    )

    @classmethod
    def _looks_like_cleaned_markdown(cls, path: Path) -> bool:
        """识别“已经是本程序成果形态”的 Markdown，避免二次清洗。

        只对 .md 生效。判据是前 3 个非空行里出现至少 3 个元数据字段名；
        或前 20 行同时带有 **目次** 与 **前言** 这类清洗后才有的标记。
        普通源 Markdown 通常不会在开头连续出现这些字段。
        """
        try:
            text, _encoding = read_text_best_effort(path)
        except OSError:
            return False
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if not lines:
            return False
        found = {
            label for line in lines[:3] for label in cls._CLEANED_MD_LABELS
            if label in line
        }
        if len(found) >= 3:
            return True
        head = "\n".join(lines[:20])
        return "**目次**" in head and "**前言**" in head

    # ------------------------------------------------------------------
    def _apply_form_layout_restore(self, out):
        """Restore visual form rows from MinerU layout boxes, before caching.

        Only layout.json text boxes are used. If unavailable or inconsistent the
        converted original Markdown is returned unchanged. No model call, no guess.
        """
        if not getattr(out, "markdown", ""):
            return out
        try:
            restored, report = restore_form_layouts(out.markdown, out.artifacts or [])
        except Exception as exc:  # layout is optional; never break conversion
            msg = f"表单版式恢复跳过（保留原 Markdown）：{exc}"
            if not any(str(item).startswith("表单版式恢复跳过") for item in (out.warnings or [])):
                out.warnings = list(out.warnings or []) + [msg]
            self.logger(msg)
            return out
        if report.changed:
            out.markdown = restored
            msg = (
                f"已按 MinerU 版面坐标还原 {report.headers} 个两列表单表头 / "
                f"{report.footers} 个多列表单表尾（HTML 版式；仅调整空间配对与换行，未改写文字），"
                "字段配对仍应人工对照原页")
            if report.partial_footers or report.missing_footers:
                msg += (
                    f"；其中 {report.partial_footers} 个表尾只识别到 2 个字段，"
                    f"{report.missing_footers} 个表尾识别不足，未编造缺失字段"
                )
            if msg not in (out.warnings or []):
                out.warnings = list(out.warnings or []) + [msg]
            self.logger(msg)
        for warning in report.warned:
            if warning not in (out.warnings or []):
                out.warnings = list(out.warnings or []) + [warning]
        return out

    # ------------------------------------------------------------------
    def _convert(self, item: CollectedInput, job: Path, images_dir: Path,
                 record: DocumentRecord, options: ProcessOptions):
        """转换入口：智能体模式下按内容哈希复用历史转换成果。"""
        # 防止把本程序已经清洗/格式化过的成果 MD 再次当作原始文档导入：
        # 否则会在旧元数据、旧关键词之上再叠一套，导致正文重复、标题取到章节名。
        if record.suffix == ".md" and self._looks_like_cleaned_markdown(item.path):
            raise ConversionError(
                "检测到输入是已清洗/格式化后的 Markdown，不是原始文档。"
                "请导入同目录下的原始 PDF/DOCX；不要重复导入成果 MD。"
                "如果同目录只有这个 MD，请找回原始文件后再处理。",
                detail="程序需要对原始文件重新转换；重复导入成果 MD 会造成元数据/关键词/正文重复。")
        cache_dir = str(getattr(options, "cache_dir", "") or "")
        if not cache_dir:
            return self._apply_form_layout_restore(
                self._convert_uncached(item, job, images_dir, record, options))
        cache = ConversionCache(cache_dir)
        key = cache.key_for(
            record.sha256, record.suffix, self.settings,
            security=options.security, force_mineru=record.force_mineru,
            mineru_cloud=options.mineru_cloud, offline=options.offline)
        cached = cache.get(key, images_dir)
        if cached is not None:
            record.cache_hit = True
            try:
                (job / "convert-cache.log").write_text(
                    "转换缓存命中\n"
                    f"缓存键：{key}\n"
                    f"原工具：{cached.tool}\n",
                    encoding="utf-8")
            except OSError:
                pass
            cached.log_path = str(job / "convert-cache.log")
            self.logger(f"转换缓存命中：{record.sha256[:12]}（本次不重新调用转换器）")
            return cached
        out = self._apply_form_layout_restore(
            self._convert_uncached(item, job, images_dir, record, options))
        if cache.put(key, out, images_dir):
            self.logger(f"转换结果已缓存：{key[:12]}")
        return out

    def _convert_uncached(self, item: CollectedInput, job: Path, images_dir: Path,
                          record: DocumentRecord, options: ProcessOptions):
        suffix = record.suffix
        started = time.time()
        log_path = job / f"convert-{int(started)}.log"
        if suffix in (".pdf", ".docx", ".doc"):
            # Word 与 PDF 共用同一条云端 MinerU 路线（DOC 同享）；不再按扩展名
            # 为 DOCX 保留本地捷径。云端失败直接报错，绝不静默改走本地解析器。
            allowed = self._cloud_allowed(item, record, options)
            guard_blocked = bool(getattr(record, "sensitivity_guard", []) or []) and not (
                self._is_approved(item.original_name, options.remote_sensitive_approved))
            explicitly_local = (
                not options.mineru_cloud or options.offline
                or record.security != 1
                or guard_blocked
                or bool(options.cloud_approved and not self._is_approved(
                    item.original_name, options.cloud_approved))
            )
            if not allowed and not explicitly_local:
                if self.mineru_service in ("local_http", "local"):
                    raise ConversionError(
                        "MinerU 本地 HTTP 服务未就绪，Word 与 PDF 均不会自动改用本地转换。"
                        "请在设置页检查本地 MinerU 服务的 http(s) 地址并测试连接后重试；"
                        "如果确实要本地处理，请取消“公开 Word/PDF 用 MinerU 解析”开关并重试，"
                        "或勾选“完全离线”。",
                        detail="本地 HTTP 服务不可用或地址无效；本次没有回退内置 DOCX 解析器或本机 MinerU CLI。")
                raise ConversionError(
                    "MinerU 云端解析未就绪，Word 与 PDF 均不会自动改用本地转换。"
                    "请在设置页配置并保存 MinerU API Token（或检查网络）后重试；"
                    "如果确实要本地处理，请取消“公开 Word/PDF 用 MinerU 解析”开关并重试，"
                    "或勾选“完全离线”。",
                    detail="云端开关已开启的公开 Word/PDF 共用同一条 MinerU 云端路线；"
                           "本次没有回退内置 DOCX 解析器或本机 MinerU。")
            if allowed:
                return self._convert_cloud_required(item, job, images_dir, log_path)
            # 只有完全离线、手动取消云端开关，或密级/名单策略不允许上传时，才走本地。
            if suffix == ".docx":
                if record.force_mineru:
                    if self._mineru_available():
                        return self._convert_mineru(item, job, images_dir, log_path)
                    self.logger(
                        "已勾选离线时 Word 走本机 MinerU，但未检测到本机 MinerU；"
                        "DOCX 已回退到内置解析器")
                return self._convert_docx_local(item, images_dir, log_path)
            if suffix == ".pdf":
                return self._convert_mineru(item, job, images_dir, log_path)
            if self._mineru_available():
                return self._convert_mineru(item, job, images_dir, log_path)
            raise ConversionError(
                "旧版 .doc 无法用内置解析器读取。请安装本机 MinerU，或先用 Word "
                "另存为 .docx；云端通道只对公开文件自动启用，内部文件仍需本机 MinerU。")
        if suffix in (".txt", ".md"):
            parser = TxtParser(doc_name=Path(item.original_name).stem)
            out = parser.parse(item.path)
            out.log_path = str(log_path)
            log_path.write_text(f"工具：{out.tool} {out.tool_version}\n", encoding="utf-8")
            return out
        if suffix == ".rtf":
            raise ConversionError("RTF 暂不支持本地解析，请另存为 .docx 或使用 MinerU 转换")
        if record.force_mineru:
            return self._convert_mineru(item, job, images_dir, log_path)
        raise ConversionError(f"不支持的文件类型：{suffix}")

    def _convert_cloud_required(self, item: CollectedInput, job: Path, images_dir: Path,
                                log_path: Path):
        """公开 Word/PDF/DOC 共用的云端解析入口：失败原样上抛，不改走本地。"""
        try:
            return self._convert_cloud(item, job, images_dir, log_path)
        except CancelledError:
            raise
        except ConversionIncomplete:
            raise
        except DocCleanError as exc:
            local_http = self.mineru_service in ("local_http", "local")
            prefix = "本地 HTTP 解析失败" if local_http else "云端解析失败"
            message = (f"{prefix}，未自动改用本地解析："
                       f"{getattr(exc, 'message', str(exc))}")
            self.logger(message)
            if local_http:
                detail = ("Word 与 PDF 使用同一条 MinerU 本地 HTTP 路线。"
                          "已保留本地服务的转换日志；请检查本地服务地址、服务是否在线及返回内容后重试。"
                          "若确实要本地处理，请取消云端 MinerU 开关，或勾选“完全离线”后重新开始。")
            else:
                detail = ("Word 与 PDF 使用同一条 MinerU 云端路线。已保留云端转换日志；"
                          "请检查网络或 MinerU Token 后重试。若确实要本地处理，请取消云端 MinerU 开关，"
                          "或勾选“完全离线”后重新开始。")
            if getattr(exc, "detail", ""):
                detail += f" 原详情：{exc.detail}"
            raise ConversionError(message, detail=detail) from exc

    def _convert_docx_local(self, item: CollectedInput, images_dir: Path,
                            log_path: Path):
        parser = DocxParser(image_dir=images_dir, doc_name=Path(item.original_name).stem)
        out = parser.parse(item.path)
        out.log_path = str(log_path)
        lines = len([x for x in out.markdown.splitlines() if x.strip()])
        log_path.write_text(
            f"工具：{out.tool} {out.tool_version}\n"
            f"Markdown 行：{lines}\n图片资源：{len(out.images)}\n",
            encoding="utf-8")
        return out

    def _conversion_target(self, item: CollectedInput, record: DocumentRecord,
                           options: ProcessOptions) -> str:
        suffix = record.suffix
        if self._cloud_allowed(item, record, options, announce=False):
            if self.mineru_service in ("local_http", "local"):
                return f"MinerU 本地 HTTP 解析（{suffix.lstrip('.').upper()}）"
            return f"MinerU 云端精准解析（{suffix.lstrip('.').upper()}）"
        if suffix == ".docx":
            if record.force_mineru:
                return "本机 MinerU（离线选项，缺失时回退内置解析器）"
            return "本地解析器（DOCX）"
        if suffix == ".pdf":
            return "本机 MinerU（PDF）"
        if suffix in (".txt", ".md"):
            return "本地解析器（TXT）"
        if suffix == ".doc":
            return "本机 MinerU（.doc）"
        return "MinerU"

    def _cloud_allowed(self, item: CollectedInput, record: DocumentRecord,
                       options: ProcessOptions, *, announce: bool = True) -> bool:
        """公开 Word 与 PDF 共用的云端闸门；不会按扩展名区分两条云端路线。"""
        if not options.mineru_cloud:
            return False
        suffix = str(getattr(record, "suffix", "") or
                     Path(getattr(item, "original_name", "")).suffix).lower()
        if suffix not in (".pdf", ".docx", ".doc"):
            if announce:
                self.logger(f"{suffix or '该类型'} 不支持 MinerU 云端，保持本地处理")
            return False
        if options.offline:
            if announce:
                self.logger("完全离线已开启：不使用 MinerU 云端接口，改用本地解析")
            return False
        if record.security != 1:
            if announce:
                self.logger("云端解析仅限公开（密级 1）文件；内部/秘密/机密不得上传，Word/PDF 均改用本地转换")
            return False
        guard_hits = list(getattr(record, "sensitivity_guard", []) or [])
        if guard_hits and not self._is_approved(item.original_name,
                                                  options.remote_sensitive_approved):
            if announce:
                self.logger("敏感性预检命中（" + "、".join(guard_hits[:4]) + "）："
                             f"{item.original_name} 未获单文件明确批准，不发送 MinerU 远程服务")
            return False
        # cloud_approved 为空表示按新的默认策略自动上传所有公开文件；
        # 只有显式提供名单时才作为 allowlist 使用（兼容旧 CLI/测试）。
        if options.cloud_approved and not self._is_approved(
                item.original_name, options.cloud_approved):
            if announce:
                self.logger(f"文件不在显式云端名单中：{item.original_name}，Word/PDF 均改用本地转换")
            return False
        try:
            status = self.mineru_cloud.detect()
        except Exception as exc:  # noqa: BLE001
            if announce:
                self.logger(f"MinerU 云端状态检测失败：{exc}")
            return False
        if not status.configured:
            if announce:
                if self.mineru_service in ("local_http", "local"):
                    self.logger(f"本地 MinerU HTTP 服务未就绪：{status.message}（{item.original_name}）")
                else:
                    self.logger(f"未配置 MinerU 精准解析 Token：{item.original_name}")
            return False
        return True

    def _convert_cloud(self, item, job: Path, images_dir: Path, log_path: Path):
        status = self.mineru_cloud.detect()
        if not status.configured:
            raise MinerUNotAvailable(status.message)
        if self.mineru_service in ("local_http", "local"):
            self.logger(f"MinerU 本地 HTTP 解析（公开文件；直连用户指定服务）：{item.original_name}")
        else:
            self.logger(
                f"云端精准解析（公开文件自动上传，不上传 Token）：{item.original_name}")
        out = self.mineru_cloud.convert(
            item.path, workdir=job / "mineru_cloud", images_dir=images_dir,
            doc_name=Path(item.original_name).stem, log_dir=job / "logs",
            progress=lambda msg: self.logger(msg), cancel=self.cancel)
        info = dict(out.cloud_info or {})
        info.setdefault("uploaded", True)
        info.setdefault("file_name", item.original_name)
        try:
            info.setdefault("size", Path(item.path).stat().st_size)
        except OSError:
            pass
        info.setdefault("model_version", getattr(status, "model_version", ""))
        out.cloud_info = info
        manifest_label = "MinerU 本地解析清单" if self.mineru_service in ("local_http", "local") else "MinerU 云端上传清单"
        self.logger(
            f"{manifest_label}：{info.get('file_name')}（{info.get('size', 0)} 字节），"
            f"批次号 {info.get('batch_id') or '（未返回）'}，模型 {info.get('model_version')}")
        return out

    @staticmethod
    def _cloud_failure_info(item, exc: DocCleanError, fallback: str) -> dict:
        message = getattr(exc, "message", str(exc))
        return {
            "attempted": True,
            "uploaded": "失败/未知",
            "file_name": item.original_name,
            "error": message[:400],
            "fallback": fallback,
        }

    def _mineru_available(self) -> bool:
        try:
            return self.mineru.detect().installed
        except Exception:
            return False

    def _convert_mineru(self, item, job: Path, images_dir: Path, log_path: Path):
        status = self.mineru.detect()
        if not status.installed:
            raise MinerUNotAvailable(
                "未检测到 MinerU。请先安装（pip install mineru）并在设置中确认命令可用。")
        out = self.mineru.convert(item.path, workdir=job / "mineru", images_dir=images_dir,
                                  doc_name=Path(item.original_name).stem,
                                  log_dir=job / "logs",
                                  progress=lambda msg: self.logger(msg))
        return out

    @staticmethod
    def _ai_notes(record: DocumentRecord) -> list[str]:
        notes = []
        for item in record.ai_usage:
            purpose = item.get("purpose", "")
            status = item.get("status", "")
            detail = item.get("reason", "") or item.get("category", "")
            notes.append(f"模型辅助（{purpose}）：{status}{(' · ' + str(detail)) if detail else ''}")
        if notes:
            notes.append("模型仅提供结构化候选，未改写原文；相关字段均需人工复核。")
        return notes

    @staticmethod
    def _looks_sensitive(raw: str) -> bool:
        """按原文密级标注做保守判断；宁可误判为敏感，也不能误发。"""
        import re
        match = re.search(r"(?:密\s*级|保密等级)\s*[:：]?\s*(内部|秘密|机密)", (raw or "")[:5000])
        return bool(match)

    @staticmethod
    def _pick_title(metadata, preflight, original_name: str) -> str:
        for name in ("中文名称", "标题", "标准号"):
            field = metadata.get(name) if metadata else None
            if field and field.filled and field.value and field.value != "待核实":
                if name == "标准号":
                    continue
                return field.value.strip()
        guess = getattr(preflight, "title_guess", "") if preflight else ""
        if guess:
            return guess.strip()
        return Path(original_name).stem
