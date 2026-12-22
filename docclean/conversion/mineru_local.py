"""本机/内网 MinerU HTTP 服务适配（参考同事项目的调用方式）。

与官方 mineru.net 云端 adapter 区分：本模块不调用 mineru.net，不要求 API Token，
只连接用户在 settings.mineru.local.base_url 指定的服务。
协议：优先 GET /v1/health 判断；200 用 v1 Tasks（/v1/tasks），404 回退旧版 /tasks。
所有路径、参数集中在这里；其他模块不拼接端点，不静默改用本机 CLI。
"""
from __future__ import annotations

import http.client
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from datetime import datetime
from pathlib import Path

from pypdf import PdfReader

from ..errors import ApiError, CancelledError, ConversionError, ConversionIncomplete, MinerUNotAvailable
from ..ingest import safe_extract_zip
from ..models import ConversionOutput
from ..utils import redact_secrets, safe_filename
from .mineru_cloud import CloudResponse, CloudStatus, MinerUCloudAdapter, UrllibTransport, _safe_url


class DirectMinerUTransport(UrllibTransport):
    """内网 HTTP 直连，不使用系统代理。"""

    def request(self, method: str, url: str, headers: dict[str, str],
                body: bytes | None, timeout: float) -> CloudResponse:
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=timeout) as resp:
                return CloudResponse(getattr(resp, "status", 200), resp.read(),
                                     dict(resp.headers.items()))
        except urllib.error.HTTPError as exc:
            return CloudResponse(exc.code, exc.read() or b"", dict(exc.headers.items()))
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
            raise ApiError("MinerU 本地服务网络错误：" + type(exc).__name__,
                           detail=redact_secrets(str(exc))) from exc

    def download(self, url: str, target: str | Path, timeout: float) -> CloudResponse:
        target = Path(target)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(url, timeout=timeout) as resp, open(target, "wb") as out:
                while True:
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    out.write(chunk)
                headers = dict(resp.headers.items())
            headers["X-DocClean-Download-Route"] = "direct"
            return CloudResponse(getattr(resp, "status", 200), b"", headers)
        except urllib.error.HTTPError as exc:
            return CloudResponse(exc.code, exc.read() or b"", dict(exc.headers.items()))
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
            raise ApiError("下载 MinerU 本地结果失败：" + type(exc).__name__,
                           detail=redact_secrets(str(exc))) from exc


def local_task_url(base_url: str, target: str) -> str:
    """校验服务返回的 upload/result URL 与配置的 base_url 同源。"""
    if not target:
        raise ApiError("MinerU 本地服务返回了空的任务传输地址")
    base = urllib.parse.urlsplit(base_url)
    joined = urllib.parse.urljoin(base_url.rstrip("/") + "/", target)
    url = urllib.parse.urlsplit(joined)

    def _port(parts):
        if parts.port is not None:
            return parts.port
        return 443 if parts.scheme.lower() == "https" else 80

    if ((url.scheme.lower(), (url.hostname or "").lower(), _port(url)) !=
            (base.scheme.lower(), (base.hostname or "").lower(), _port(base))):
        raise ApiError("MinerU 返回的传输地址不在指定服务器上")
    if url.scheme.lower() not in ("http", "https"):
        raise ApiError("MinerU 返回的传输地址协议不安全")
    return joined


class LocalMinerUAdapter(MinerUCloudAdapter):
    """连接同事项目同款的本地/内网 MinerU HTTP 服务。"""

    def __init__(self, settings: dict | None = None, *, transport=None, sleep=None):
        raw = settings or {}
        if "mineru" in raw and isinstance(raw.get("mineru"), dict):
            raw = raw.get("mineru") or {}
        local = raw.get("local") or {}
        base_url = str(local.get("base_url") or "http://127.0.0.1:8093").rstrip("/")
        super().__init__({"cloud": {
            "base_url": base_url,
            "model_version": "local-http",
            "timeout_sec": local.get("timeout_sec", 1800),
            "poll_interval_sec": local.get("poll_interval_sec", 5),
            "request_timeout_sec": local.get("request_timeout_sec", 60),
            "max_file_mb": local.get("max_file_mb", 200),
            "retries": local.get("retries", 1),
        }}, transport=transport or DirectMinerUTransport(), sleep=sleep)
        self.cfg["base_url"] = base_url
        self.cfg["poll_interval_sec"] = max(0.05, float(self.cfg["poll_interval_sec"]))
        self.cfg["request_timeout_sec"] = max(1.0, float(self.cfg["request_timeout_sec"]))
        self._protocol: str | None = None
        self._service_version = ""

    def detect(self, *, refresh: bool = False) -> CloudStatus:
        if self._status is not None and not refresh:
            return self._status
        parts = urllib.parse.urlsplit(self.cfg["base_url"])
        valid = parts.scheme in ("http", "https") and bool(parts.hostname)
        message = ("本地 MinerU HTTP 服务：" + self.cfg["base_url"] +
                   "（不需要 API Token；转换前自动探测 v1 或旧版 /tasks 接口）")
        if not valid:
            message = "本地 MinerU 地址无效：需要 http:// 或 https:// 开头的完整地址"
        self._status = CloudStatus(configured=valid, base_url=self.cfg["base_url"],
                                   model_version="local-http",
                                   token_source="本地 HTTP 服务（无需 Token）",
                                   message=message)
        return self._status

    def check_configuration(self) -> tuple[bool, str]:
        return self.detect(refresh=True).configured, self.detect(refresh=True).message

    def probe_service(self) -> tuple[bool, str]:
        """检测按钮/启动前用：真正访问 health（只 GET，不提交转换）。"""
        status = self.detect(refresh=True)
        if not status.configured:
            return False, status.message
        try:
            protocol = self._probe_protocol(force=True)
        except Exception as exc:
            return False, "无法连接本地 MinerU 服务：" + redact_secrets(
                getattr(exc, "message", str(exc)))
        if protocol == "v1":
            suffix = f"（{self._service_version}）" if self._service_version else ""
            return True, f"本地 MinerU 服务可达：v1 Tasks 接口{suffix} @ {self.cfg['base_url']}"
        return True, ("本地 MinerU 服务可达：旧版 /tasks 接口（/v1/health 未提供 200，"
                      f"按同事项目 legacy 方式请求）@ {self.cfg['base_url']}")

    def _probe_protocol(self, *, force: bool = False) -> str:
        if self._protocol and not force:
            return self._protocol
        url = self.cfg["base_url"] + "/v1/health"
        timeout = min(10.0, self.cfg["request_timeout_sec"])
        response = self.transport.request("GET", url, {"Accept": "application/json"}, None, timeout)
        if response.status == 200:
            self._protocol = "v1"
            try:
                info = response.json()
                self._service_version = str(info.get("version") or info.get("data", {}).get("version") or "")
            except Exception:
                self._service_version = ""
            return "v1"
        if response.status == 404:
            self._protocol = "legacy"
            return "legacy"
        text = (response.body or b"").decode("utf-8", "replace")[:200]
        raise ApiError(f"探测本地 MinerU 服务失败（HTTP {response.status}）：{text}",
                       code=f"HTTP-{response.status}")

    def _request_json(self, method: str, url: str, payload: dict | None = None,
                      timeout: float | None = None) -> dict:
        body = None
        headers = {"Accept": "application/json"}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json"
        response = self.transport.request(method, url, headers, body,
                                          timeout or self.cfg["request_timeout_sec"])
        if response.status not in (200, 201, 202):
            snippet = (response.body or b"").decode("utf-8", "replace")[:300]
            raise ApiError(f"MinerU 本地服务请求失败（HTTP {response.status}）：{snippet}",
                           code=f"HTTP-{response.status}")
        return response.json()

    @staticmethod
    def _multipart_legacy(input_path: Path, page_count: int) -> tuple[bytes, str]:
        boundary = "----DocCleanBoundary" + uuid.uuid4().hex
        fields = {
            "backend": "pipeline", "parse_method": "auto", "lang_list": "ch",
            "formula_enable": "true", "table_enable": "true",
            "return_md": "true", "return_middle_json": "true",
            "return_content_list": "true", "return_images": "true",
            "response_format_zip": "true", "return_original_file": "false",
            "start_page_id": "0", "end_page_id": str(page_count - 1),
        }
        line = chr(13) + chr(10)
        chunks: list[bytes] = []
        for name, value in fields.items():
            chunks.append(("--" + boundary + line + f'Content-Disposition: form-data; name="{name}"' +
                           line + line + value + line).encode("utf-8"))
        chunks.append(("--" + boundary + line +
                       'Content-Disposition: form-data; name="files"; filename="source.pdf"' +
                       line + "Content-Type: application/pdf" + line + line).encode("utf-8"))
        chunks.append(input_path.read_bytes())
        chunks.append((line + "--" + boundary + "--" + line).encode("utf-8"))
        return b"".join(chunks), "multipart/form-data; boundary=" + boundary

    @staticmethod
    def _pdf_pages(input_path: Path) -> int | None:
        if input_path.suffix.lower() != ".pdf":
            return None
        try:
            with input_path.open("rb") as fh:
                count = len(PdfReader(fh).pages)
        except Exception as exc:
            raise ConversionIncomplete("无法打开 PDF 核验页数：" + str(exc)[:200]) from exc
        return count

    def _verify_pages(self, input_path: Path, protocol: str, extract_dir: Path,
                      md_path: Path | None) -> None:
        expected = self._pdf_pages(input_path)
        if expected is None:
            return
        parsed = None
        if protocol == "v1":
            middle = md_path.with_name("middle_json.json") if md_path else None
            if middle and middle.is_file():
                try:
                    data = json.loads(middle.read_text(encoding="utf-8-sig"))
                    pages = data.get("pages", []) if isinstance(data, dict) else []
                    if (data.get("is_full_document") is True and
                            [page.get("page_idx") for page in pages if isinstance(page, dict)] == list(range(expected))):
                        parsed = len(pages)
                except Exception:
                    parsed = None
        else:
            for middle in extract_dir.rglob("*middle.json"):
                try:
                    data = json.loads(middle.read_text(encoding="utf-8-sig"))
                    if isinstance(data, dict) and isinstance(data.get("pdf_info"), list):
                        parsed = len(data["pdf_info"])
                        break
                except Exception:
                    continue
        if parsed != expected:
            raise ConversionIncomplete(
                f"MinerU 本地服务页数未能完整核验：PDF={expected}，转换结果={parsed}；保留原始返回供检查")

    def convert(self, input_path: str | Path, workdir: str | Path, *,
                images_dir: str | Path, doc_name: str,
                log_dir: str | Path | None = None,
                progress=None, cancel=None) -> ConversionOutput:
        input_path = Path(input_path)
        workdir = Path(workdir)
        workdir.mkdir(parents=True, exist_ok=True)
        images_dir = Path(images_dir)
        images_dir.mkdir(parents=True, exist_ok=True)
        log_dir = Path(log_dir) if log_dir else workdir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        progress = progress or (lambda _msg: None)
        cancel = cancel or (lambda: False)
        if input_path.suffix.lower() not in (".pdf", ".doc", ".docx"):
            raise MinerUNotAvailable("本地 MinerU HTTP 只接受 PDF 与 DOC/DOCX；TXT/MD 使用本地解析器")
        status = self.detect()
        if not status.configured:
            raise MinerUNotAvailable(status.message)
        if input_path.stat().st_size > self.cfg["max_file_mb"] * 1024 * 1024:
            raise ConversionError(f"文件超过 MinerU 本地 HTTP 接口上限（{self.cfg['max_file_mb']}MB）：{input_path.name}")
        attempts = self.cfg["retries"] + 1
        last_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            started = time.time()
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            log_path = log_dir / f"mineru_local_{safe_filename(doc_name, 40)}_{stamp}_a{attempt}.log"
            attempt_dir = workdir / f"local_{attempt}"
            attempt_dir.mkdir(parents=True, exist_ok=True)
            artifacts: list[str] = []
            task_id = ""
            protocol = ""
            http_status = 0
            note = ""
            progress(f"本地 MinerU HTTP 解析中（第 {attempt}/{attempts} 次）...")
            try:
                if cancel():
                    raise CancelledError("任务已取消")
                protocol = self._probe_protocol()
                zip_path = attempt_dir / "local_result.zip"
                if protocol == "v1":
                    progress("本地 MinerU v1 Tasks：正在提交文件信息...")
                    task_id, http_status = self._run_v1(input_path, zip_path, progress, cancel)
                else:
                    progress("本地 MinerU 旧版 /tasks：正在上传 PDF...")
                    task_id, http_status = self._run_legacy(input_path, zip_path, progress, cancel)
                artifacts.append(str(zip_path))
                if cancel():
                    raise CancelledError("任务已取消")
                progress("本地 MinerU 解析完成，正在核对输出...")
                extract_dir = attempt_dir / "extract"
                report: list[str] = []
                extracted = safe_extract_zip(zip_path, extract_dir, report=report)
                artifacts.extend(item.path for item in extracted)
                markdown, md_path = self._find_markdown(extract_dir)
                if not markdown:
                    raise ConversionIncomplete("本地 MinerU 返回的 ZIP 中没有有效 Markdown，已停止，不会继续清洗")
                self._verify_pages(input_path, protocol, extract_dir, md_path)
                assets, markdown = self._materialize_images(extract_dir, md_path, images_dir, doc_name, markdown)
                missing = self._missing_image_refs(markdown, images_dir)
                if missing:
                    raise ConversionIncomplete(
                        f"转换输出不完整：Markdown 引用了 {len(missing)} 个不存在的图片，已停止，不会继续清洗。缺少：{', '.join(missing[:5])}")
                duration = time.time() - started
                self._write_local_log(log_path, task_id, protocol, http_status, duration,
                                      "正常（页数核验通过）" if self._pdf_pages(input_path) is not None else "正常",
                                      artifacts, report, input_path)
                return ConversionOutput(
                    markdown=markdown, images=assets,
                    tool=f"MinerU(local-http:{protocol})", tool_version=protocol,
                    duration_sec=round(duration, 2), log_path=str(log_path),
                    artifacts=artifacts,
                    warnings=[] if attempt == 1 else [f"第 {attempt} 次尝试成功"],
                    cloud_info={"uploaded": True, "file_name": input_path.name,
                                "size": input_path.stat().st_size,
                                "batch_id": task_id, "task_id": task_id,
                                "model_version": "local-http/" + protocol,
                                "base_url": self.cfg["base_url"], "attempts": attempt,
                                "download_route": "direct", "protocol": protocol})
            except CancelledError:
                self._write_local_log(log_path, task_id, protocol, http_status,
                                      time.time() - started, "用户取消", artifacts, [], input_path)
                raise
            except MinerUNotAvailable as exc:
                # 接口/文件类型不支持属于明确的配置问题，不包装成可重试转换失败。
                self._write_local_log(log_path, task_id, protocol, http_status,
                                      time.time() - started, exc.message, artifacts, [], input_path)
                raise
            except (ApiError, ConversionError, zipfile.BadZipFile, json.JSONDecodeError) as exc:
                last_error = exc
                if isinstance(exc, ApiError):
                    _code = str(getattr(exc, "code", ""))
                    if _code.startswith("HTTP-") and _code[5:].isdigit():
                        http_status = int(_code[5:])
                note = getattr(exc, "message", str(exc))
                detail = str(getattr(exc, "detail", "") or "")
                if detail:
                    note = note + "（" + detail[:300] + "）"
                self._write_local_log(log_path, task_id, protocol, http_status,
                                      time.time() - started, note, artifacts, [], input_path)
                if not self._retryable(exc) or attempt >= attempts:
                    break
                self._sleep(min(5.0, 1.5 * attempt))
        if isinstance(last_error, ConversionIncomplete):
            raise last_error
        message = getattr(last_error, "message", str(last_error))
        raise ConversionError("MinerU 本地 HTTP 服务转换失败：" + message,
                              detail="已保留每次尝试的日志；请检查本地 MinerU 服务地址/是否在线后重试。不会静默改用本机 CLI 或本机 OCR。")

    def _run_v1(self, input_path: Path, zip_path: Path, progress, cancel) -> tuple[str, int]:
        base = self.cfg["base_url"]
        import hashlib
        sha = hashlib.sha256(input_path.read_bytes()).hexdigest()
        payload = {"files": [{"file_name": input_path.name, "bytes": input_path.stat().st_size,
                               "sha256sum": sha}], "tier": "basic", "ocr_mode": "auto",
                   "output_formats": ["default"]}
        submitted = self._request_json("POST", base + "/v1/tasks", payload)
        task_id = str(submitted.get("task_id") or "")
        files = submitted.get("files") or []
        if not task_id or not files or not isinstance(files[0], dict):
            raise ApiError("MinerU v1 /v1/tasks 未返回 task_id/files")
        file_id = files[0].get("file_id") or ""
        started = time.monotonic()
        uploaded = False
        last_state = ""
        while True:
            if cancel():
                raise CancelledError("任务已取消")
            status = self._request_json("GET", base + "/v1/tasks/" + urllib.parse.quote(task_id, safe=""))
            entries = status.get("files") or []
            entry = next((e for e in entries if isinstance(e, dict) and e.get("file_id") == file_id),
                         entries[0] if entries and isinstance(entries[0], dict) else {})
            state = str(entry.get("status") or entry.get("state") or "").lower()
            if state != last_state:
                progress(f"MinerU 本地 v1 任务状态：{state or '等待中'}（任务 {task_id}）")
                last_state = state
            if state == "completed":
                target = entry.get("result_url") or ""
                url = local_task_url(base, target)
                resp = self.transport.download(url, zip_path, max(30.0, self.cfg["request_timeout_sec"]))
                if resp.status != 200:
                    raise ApiError(f"MinerU v1 结果下载失败（HTTP {resp.status}）", code=f"HTTP-{resp.status}")
                return task_id, resp.status
            if state in ("failed", "canceled", "cancelled", "error"):
                raise ApiError("MinerU 本地 v1 任务失败：" +
                               json.dumps(entry, ensure_ascii=False)[:800])
            if state == "waiting-file" and entry.get("upload") and not uploaded:
                upload = entry["upload"] or {}
                url = local_task_url(base, upload.get("url") or "")
                headers = {str(k): str(v) for k, v in (upload.get("headers") or {}).items()
                           if str(k).lower() != "content-length"}
                resp = self.transport.upload(url, input_path, headers,
                                             max(30.0, self.cfg["request_timeout_sec"]))
                if resp.status not in (200, 201, 204):
                    raise ApiError(f"MinerU v1 上传失败（HTTP {resp.status}）", code=f"HTTP-{resp.status}")
                uploaded = True
                progress("已上传到本地 MinerU，等待解析...")
            if time.monotonic() - started > self.cfg["timeout_sec"]:
                raise ConversionError("等待本地 MinerU v1 任务超时；日志已保留，任务 " + task_id)
            self._sleep(self.cfg["poll_interval_sec"])

    def _run_legacy(self, input_path: Path, zip_path: Path, progress, cancel) -> tuple[str, int]:
        base = self.cfg["base_url"]
        pages = self._pdf_pages(input_path)
        if pages is None:
            raise MinerUNotAvailable(
                "本地 MinerU 旧版 /tasks 接口参考同事项目只支持 PDF；"
                "Word 请使用支持 v1 的 MinerU 服务，或改用官方 MinerU 云端。")
        if pages <= 0:
            raise ConversionIncomplete("PDF 没有页面")
        body, content_type = self._multipart_legacy(input_path, pages)
        response = self.transport.request("POST", base + "/tasks",
                                          {"Content-Type": content_type, "Accept": "application/json"},
                                          body, self.cfg["request_timeout_sec"])
        if response.status not in (200, 201, 202):
            snippet = (response.body or b"").decode("utf-8", "replace")[:300]
            raise ApiError(f"MinerU 本地旧版 /tasks 提交失败（HTTP {response.status}）：{snippet}",
                           code=f"HTTP-{response.status}")
        submitted = response.json()
        task_id = str(submitted.get("task_id") or submitted.get("id") or "")
        if not task_id:
            raise ApiError("MinerU 本地旧版 /tasks 未返回任务 ID")
        started = time.monotonic()
        last_state = ""
        while True:
            if cancel():
                raise CancelledError("任务已取消")
            poll = self.transport.request("GET", base + "/tasks/" + urllib.parse.quote(task_id, safe=""),
                                          {"Accept": "application/json"}, None,
                                          self.cfg["request_timeout_sec"])
            if poll.status != 200:
                snippet = (poll.body or b"").decode("utf-8", "replace")[:300]
                raise ApiError(f"MinerU 本地旧版任务查询失败（HTTP {poll.status}）：{snippet}",
                               code=f"HTTP-{poll.status}")
            status_data = poll.json()
            state = str(status_data.get("status", status_data.get("state", ""))).lower()
            if state != last_state:
                progress(f"MinerU 本地 legacy 任务状态：{state or '等待中'}（任务 {task_id}）")
                last_state = state
            if state in ("completed", "succeeded", "success", "done", "finished"):
                result = self.transport.request("GET", base + "/tasks/" +
                                                 urllib.parse.quote(task_id, safe="") + "/result",
                                                 {"Accept": "application/zip"}, None,
                                                 max(30.0, self.cfg["request_timeout_sec"]))
                if result.status != 200:
                    raise ApiError(f"MinerU 本地旧版结果下载失败（HTTP {result.status}）",
                                   code=f"HTTP-{result.status}")
                zip_path.write_bytes(result.body)
                return task_id, result.status
            if state in ("failed", "error", "cancelled", "canceled"):
                raise ApiError("MinerU 本地旧版任务失败：" + json.dumps(status_data, ensure_ascii=False)[:800])
            if time.monotonic() - started > self.cfg["timeout_sec"]:
                raise ConversionError("等待本地 MinerU legacy 任务超时；日志已保留，任务 " + task_id)
            self._sleep(self.cfg["poll_interval_sec"])

    def _write_local_log(self, path: Path, task_id: str, protocol: str, http_status: int,
                         duration: float, note: str, produced: list[str], report: list[str],
                         input_path: Path) -> None:
        lines = [
            "# MinerU 本地 HTTP 转换日志 " + datetime.now().isoformat(timespec="seconds"),
            f"输入文件: {input_path.name}（{input_path.stat().st_size if input_path.exists() else 0} 字节）",
            "接口地址: " + _safe_url(self.cfg["base_url"]),
            "接口协议: " + (protocol or "未探测"),
            "任务 ID: " + (task_id or "（无）"),
            f"HTTP 状态: {http_status or '（无）'}",
            f"耗时: {duration:.2f}s",
            "退出码: 不适用（HTTP 服务，无本地子进程）",
            "说明: " + (note or "正常"),
            "输出文件: " + json.dumps(produced, ensure_ascii=False),
            "", "## 解压安全提示", *(report or ["无"]),
            "", "## 隐私说明",
            "这是用户指定的本地/内网 MinerU HTTP 服务，不要求 API Token，不经过 mineru.net。",
            "本日志只写服务地址的 scheme/host/path，不含任何 URL 签名查询串或接口密钥。",
        ]
        path.write_text(chr(10).join(lines), encoding="utf-8")
