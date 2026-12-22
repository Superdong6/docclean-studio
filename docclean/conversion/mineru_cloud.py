"""MinerU 精准解析 API 适配器（可选，默认关闭）。

接口依据：https://mineru.net/apiManage/docs （2026-10 核对）
  * POST /api/v4/file-urls/batch 申请上传地址
  * PUT  <file_url>             上传本地文件（不要设置 Content-Type）
  * GET  /api/v4/extract-results/batch/{batch_id} 查询批量结果
  * GET  <full_zip_url>         下载结果 ZIP（full.md + 图片）
  * GET  /api/v4/extract/task/{task_id} 单 URL 任务查询（保留给后续扩展）

所有端点、参数名与默认模型集中在本模块；其他模块不得拼接 URL。
Token 只从环境变量 / keyring / Windows DPAPI 读取，绝不写日志、异常或成果。
"""

from __future__ import annotations

import http.client
import json
import os
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

from ..credentials import SecretStore
from ..errors import ApiError, CancelledError, ConversionError, ConversionIncomplete, MinerUNotAvailable
from ..ingest import safe_extract_zip
from ..models import ConversionOutput, ImageAsset
from ..utils import redact_secrets, safe_filename

DEFAULT_BASE_URL = "https://mineru.net"
UPLOAD_PATH = "/api/v4/file-urls/batch"
BATCH_RESULT_PATH = "/api/v4/extract-results/batch/{batch_id}"
TASK_RESULT_PATH = "/api/v4/extract/task/{task_id}"

TOKEN_ENV = "MINERU_API_TOKEN"
TOKEN_SERVICE = "DocCleanStudio/MinerU"
TOKEN_ACCOUNT = "api_token"
TOKEN_FILE = "mineru_secret.bin"

CLOUD_MODELS = ("pipeline", "vlm", "MinerU-HTML")
CLOUD_LANGUAGES = ("ch", "en", "japan", "korean", "chinese_cht", "ta", "te", "ka",
                   "latin", "arabic", "east_slavic", "cyrillic", "devanagari")
CLOUD_DONE = {"done", "success", "succeeded", "completed", "finished"}
CLOUD_FAILED = {"failed", "error", "fail"}
CLOUD_PENDING = {"pending", "running", "converting", "waiting-file", "uploading", "queued"}
MAX_FILE_BYTES = 200 * 1024 * 1024


class MinerUCredentialStore(SecretStore):
    def __init__(self, app_dir: str | Path | None = None):
        super().__init__(TOKEN_SERVICE, TOKEN_ACCOUNT, TOKEN_ENV, TOKEN_FILE, app_dir)


@dataclass
class CloudResponse:
    status: int
    body: bytes = b""
    headers: dict[str, str] = field(default_factory=dict)

    def json(self) -> dict:
        if not self.body:
            return {}
        try:
            value = json.loads(self.body.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise ApiError("MinerU 接口返回的不是 JSON") from exc
        return value if isinstance(value, dict) else {"data": value}


class UrllibTransport:
    """标准库 HTTP 实现；上传/下载使用流式 IO，避免把 200MB 文件读入内存。"""

    def request(self, method: str, url: str, headers: dict[str, str],
                body: bytes | None, timeout: float) -> CloudResponse:
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return CloudResponse(getattr(resp, "status", 200), resp.read(),
                                     dict(resp.headers.items()))
        except urllib.error.HTTPError as exc:
            return CloudResponse(exc.code, exc.read() or b"", dict(exc.headers.items()))
        except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
            raise ApiError(f"MinerU 接口网络错误：{type(exc).__name__}",
                           detail=redact_secrets(str(exc))) from exc

    def upload(self, url: str, path: str | Path, headers: dict[str, str],
               timeout: float) -> CloudResponse:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("https", "http"):
            raise ApiError("MinerU 返回的上传地址协议不安全")
        path_q = parts.path or "/"
        if parts.query:
            path_q += "?" + parts.query
        conn_cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        size = Path(path).stat().st_size
        conn = conn_cls(parts.hostname or "", parts.port, timeout=timeout)
        try:
            conn.putrequest("PUT", path_q)
            for key, value in headers.items():
                conn.putheader(key, value)
            conn.putheader("Content-Length", str(size))
            conn.endheaders()
            with open(path, "rb") as fh:
                while True:
                    chunk = fh.read(1 << 20)
                    if not chunk:
                        break
                    conn.send(chunk)
            resp = conn.getresponse()
            return CloudResponse(resp.status, resp.read(), dict(resp.getheaders()))
        except (OSError, http.client.HTTPException) as exc:
            raise ApiError(f"上传到 MinerU 失败：{type(exc).__name__}",
                           detail=redact_secrets(str(exc))) from exc
        finally:
            conn.close()

    def download(self, url: str, target: str | Path, timeout: float) -> CloudResponse:
        """流式下载结果 ZIP。

        MinerU 的结果 ZIP 托管在 CDN（cdn-mineru.openxlab.org.cn）。部分
        Windows 代理客户端（例如 Clash）会在这个域名上提前断开 TLS，而
        MinerU API 本身经代理正常。此时按系统代理下载会抛 SSLEOFError，
        任务其实已经在云端完成，重新上传只会浪费配额。因此先走系统代理，
        网络/TLS 失败后用空代理处理器直连重试一次。
        """
        target = Path(target)
        failures: list[str] = []
        routes = (
            ("proxy", urllib.request.build_opener()),
            ("direct", urllib.request.build_opener(urllib.request.ProxyHandler({}))),
        )
        for route, opener in routes:
            try:
                with opener.open(url, timeout=timeout) as resp, open(target, "wb") as out:
                    while True:
                        chunk = resp.read(1 << 20)
                        if not chunk:
                            break
                        out.write(chunk)
                    headers = dict(resp.headers.items())
                headers["X-DocClean-Download-Route"] = route
                return CloudResponse(getattr(resp, "status", 200), b"", headers)
            except urllib.error.HTTPError as exc:
                failures.append(f"{route}: HTTP {exc.code}")
                target.unlink(missing_ok=True)
                if route == "direct":
                    return CloudResponse(exc.code, exc.read() or b"", dict(exc.headers.items()))
            except (urllib.error.URLError, socket.timeout, TimeoutError, OSError) as exc:
                failures.append(f"{route}: {type(exc).__name__}")
                target.unlink(missing_ok=True)
        detail = redact_secrets("；".join(failures))
        raise ApiError("下载 MinerU 结果失败：系统代理与直连均失败", detail=detail)


@dataclass
class CloudStatus:
    configured: bool = False
    base_url: str = DEFAULT_BASE_URL
    model_version: str = "vlm"
    token_source: str = "未配置"
    message: str = ""

    def to_dict(self) -> dict:
        return {"configured": self.configured, "base_url": self.base_url,
                "model_version": self.model_version, "token_source": self.token_source,
                "message": self.message}


def _safe_url(url: str) -> str:
    """日志中只保留 scheme/host/path，去掉签名查询串。"""
    try:
        parts = urllib.parse.urlsplit(url)
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))
    except Exception:
        return "（地址已隐藏）"


class MinerUCloudAdapter:
    """MinerU 精准解析 API 客户端；公开 Word（DOC/DOCX）与 PDF 共用这一条云端路线。

    官方精准解析 API 还支持 PPT/XLS 等格式，但本程序的导入范围只到
    DOC/DOCX/PDF/TXT/MD，因此云端适配器只接受 PDF 与 Word。"""

    def __init__(self, settings: dict | None = None, *,
                 credential: SecretStore | None = None,
                 transport=None, sleep: Callable[[float], None] | None = None):
        raw = settings or {}
        if "mineru" in raw and isinstance(raw.get("mineru"), dict):
            raw = raw.get("mineru") or {}
        cloud = raw.get("cloud") or {}
        self.cfg = {
            "base_url": str(cloud.get("base_url") or DEFAULT_BASE_URL).rstrip("/"),
            "model_version": str(cloud.get("model_version") or "vlm"),
            "language": str(cloud.get("language") or "ch"),
            "is_ocr": bool(cloud.get("is_ocr", True)),
            "enable_formula": bool(cloud.get("enable_formula", True)),
            "enable_table": bool(cloud.get("enable_table", True)),
            "page_ranges": str(cloud.get("page_ranges") or ""),
            "extra_formats": list(cloud.get("extra_formats") or []),
            "timeout_sec": float(cloud.get("timeout_sec", 1800) or 1800),
            "poll_interval_sec": max(0.2, float(cloud.get("poll_interval_sec", 5) or 5)),
            "request_timeout_sec": float(cloud.get("request_timeout_sec", 120) or 120),
            "retries": max(0, int(cloud.get("retries", 1) or 1)),
            "max_file_mb": int(cloud.get("max_file_mb", 200) or 200),
        }
        self.credential = credential or MinerUCredentialStore()
        self.transport = transport or UrllibTransport()
        self._sleep = sleep or time.sleep
        self._status: CloudStatus | None = None

    # ---------- 配置检测 ----------
    def detect(self, *, refresh: bool = False) -> CloudStatus:
        if self._status is not None and not refresh:
            return self._status
        token = self.credential.get()
        status = CloudStatus(
            configured=bool(token), base_url=self.cfg["base_url"],
            model_version=self.cfg["model_version"], token_source=self.credential.source())
        if not token:
            status.message = ("未配置 MinerU 精准解析 API Token。"
                              "请在设置页保存，或设置环境变量 MINERU_API_TOKEN。")
        elif self.cfg["model_version"] not in CLOUD_MODELS:
            status.configured = False
            status.message = f"云端模型版本无效：{self.cfg['model_version']}"
        else:
            status.message = (f"已配置精准解析 API（{status.base_url}，模型 "
                              f"{status.model_version}，Token 来源：{status.token_source}）")
        self._status = status
        return status

    def check_configuration(self) -> tuple[bool, str]:
        status = self.detect(refresh=True)
        return status.configured, status.message

    # ---------- 转换 ----------
    def convert(self, input_path: str | Path, workdir: str | Path, *,
                images_dir: str | Path, doc_name: str,
                log_dir: str | Path | None = None,
                progress: Callable[[str], None] | None = None,
                cancel: Callable[[], bool] | None = None) -> ConversionOutput:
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
            raise MinerUNotAvailable(
                "MinerU 云端只接受 PDF 与 DOC/DOCX；TXT/MD 请使用本地解析器")
        status = self.detect()
        if not status.configured:
            raise MinerUNotAvailable(status.message)
        if input_path.stat().st_size > self.cfg["max_file_mb"] * 1024 * 1024:
            raise ConversionError(
                f"文件超过 MinerU 云端接口上限（{self.cfg['max_file_mb']}MB）：{input_path.name}")

        attempts = self.cfg["retries"] + 1
        last_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            started = time.time()
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            log_path = log_dir / f"mineru_cloud_{safe_filename(doc_name, 40)}_{stamp}_a{attempt}.log"
            attempt_dir = workdir / f"cloud_{attempt}"
            attempt_dir.mkdir(parents=True, exist_ok=True)
            artifacts: list[str] = []
            batch_id = ""
            http_status = 0
            note = ""
            progress(f"MinerU 云端解析中（第 {attempt}/{attempts} 次）...")
            try:
                if cancel():
                    raise CancelledError("任务已取消")
                data_id = f"{safe_filename(doc_name, 32)}-{int(started)}-{attempt}"
                batch_id, upload_url = self._create_upload(input_path.name, data_id)
                progress(f"已申请上传地址，正在上传 {input_path.suffix.lstrip('.').upper()}...")
                if cancel():
                    raise CancelledError("任务已取消")
                http_status = self._upload(upload_url, input_path)
                progress("上传完成，等待云端解析...")
                zip_url = self._poll(batch_id, input_path.name, data_id, progress, cancel)
                if cancel():
                    raise CancelledError("任务已取消")
                progress("解析完成，正在下载结果...")
                zip_path = attempt_dir / "cloud_result.zip"
                http_status, download_route = self._download(zip_url, zip_path)
                artifacts.append(str(zip_path))
                if download_route == "direct":
                    progress("结果下载完成（已从系统代理切换为直连）")
                extract_dir = attempt_dir / "extract"
                report: list[str] = []
                extracted = safe_extract_zip(zip_path, extract_dir, report=report)
                artifacts.extend(item.path for item in extracted)
                markdown, md_path = self._find_markdown(extract_dir)
                if not markdown:
                    raise ConversionIncomplete("云端返回的 ZIP 中没有有效 Markdown，已停止，不会继续清洗")
                assets, markdown = self._materialize_images(
                    extract_dir, md_path, images_dir, doc_name, markdown)
                missing = self._missing_image_refs(markdown, images_dir)
                if missing:
                    raise ConversionIncomplete(
                        f"转换输出不完整：Markdown 引用了 {len(missing)} 个不存在的图片，"
                        f"已停止，不会继续清洗。缺少：{', '.join(missing[:5])}")
                duration = time.time() - started
                self._write_log(log_path, batch_id, http_status, duration, note="正常",
                                produced=artifacts, report=report, input_path=input_path)
                return ConversionOutput(
                    markdown=markdown, images=assets,
                    tool=f"MinerU(cloud:{self.cfg['model_version']})",
                    tool_version="API", duration_sec=round(duration, 2),
                    log_path=str(log_path), artifacts=artifacts,
                    warnings=[] if attempt == 1 else [f"第 {attempt} 次尝试成功"],
                    cloud_info={
                        "uploaded": True,
                        "file_name": input_path.name,
                        "size": input_path.stat().st_size,
                        "batch_id": batch_id,
                        "model_version": self.cfg["model_version"],
                        "base_url": self.cfg["base_url"],
                        "attempts": attempt,
                        "download_route": download_route,
                    })
            except CancelledError:
                self._write_log(log_path, batch_id, http_status, time.time() - started,
                                note="用户取消", produced=artifacts, report=[],
                                input_path=input_path)
                raise
            except (ApiError, ConversionError, zipfile.BadZipFile) as exc:
                last_error = exc
                note = exc.message if hasattr(exc, "message") else str(exc)
                detail = str(getattr(exc, "detail", "") or "")
                if detail:
                    note = f"{note}（{detail[:300]}）"
                self._write_log(log_path, batch_id, http_status, time.time() - started,
                                note=note, produced=artifacts, report=[],
                                input_path=input_path)
                if not self._retryable(exc) or attempt >= attempts:
                    break
                self._sleep(min(5.0, 1.5 * attempt))
        if isinstance(last_error, ConversionIncomplete):
            raise last_error
        message = last_error.message if hasattr(last_error, "message") else str(last_error)
        raise ConversionError(f"MinerU 云端转换失败：{message}",
                              detail="已保留每次尝试的日志；可重试。若确实要本地转换，请取消云端 MinerU 开关或勾选“完全离线”后重来（Word/PDF 本地转换方式不同）。")

    # ---------- 接口 ----------
    def _create_upload(self, file_name: str, data_id: str) -> tuple[str, str]:
        payload = {
            "files": [{"name": file_name, "data_id": data_id}],
            "model_version": self.cfg["model_version"],
            "language": self.cfg["language"],
            "is_ocr": self.cfg["is_ocr"],
            "enable_formula": self.cfg["enable_formula"],
            "enable_table": self.cfg["enable_table"],
        }
        if self.cfg["page_ranges"]:
            payload["page_ranges"] = self.cfg["page_ranges"]
        if self.cfg["extra_formats"]:
            payload["extra_formats"] = self.cfg["extra_formats"]
        data = self._json_request("POST", UPLOAD_PATH, payload)
        block = data.get("data") if isinstance(data.get("data"), dict) else data
        batch_id = str(block.get("batch_id") or block.get("batchId") or "")
        urls = block.get("file_urls") or block.get("fileUrls") or block.get("urls") or []
        upload_url = ""
        if isinstance(urls, list) and urls:
            first = urls[0]
            if isinstance(first, dict):
                upload_url = str(first.get("url") or first.get("file_url") or "")
            else:
                upload_url = str(first)
        elif isinstance(urls, str):
            upload_url = urls
        if not batch_id or not upload_url:
            raise ApiError("MinerU 未返回上传地址或批次号，无法继续")
        return batch_id, upload_url

    def _upload(self, url: str, path: Path) -> int:
        # 预签名上传地址通常指向对象存储；官方 PUT 不要求鉴权头。
        # 绝不把 MinerU Token 发给存储域，避免凭据泄露。
        headers: dict[str, str] = {}
        try:
            resp = self.transport.upload(url, path, headers, self.cfg["request_timeout_sec"])
        except TypeError:
            # 兼容测试替身只实现 request 的情况
            resp = self.transport.request("PUT", url, headers, path.read_bytes(),
                                          self.cfg["request_timeout_sec"])
        if resp.status not in (200, 201, 204):
            raise ApiError(f"上传被 MinerU 拒绝（HTTP {resp.status}）")
        return resp.status

    def _poll(self, batch_id: str, file_name: str, data_id: str,
              progress: Callable[[str], None],
              cancel: Callable[[], bool]) -> str:
        deadline = time.monotonic() + self.cfg["timeout_sec"]
        last_state = ""
        while True:
            if cancel():
                raise CancelledError("任务已取消")
            data = self._json_request("GET", BATCH_RESULT_PATH.format(batch_id=batch_id), None)
            item = self._find_result(data, file_name, data_id)
            if item:
                state = str(item.get("state") or item.get("status") or "").lower()
                if state and state != last_state:
                    last_state = state
                    progress(f"MinerU 云端状态：{state}")
                if state in CLOUD_DONE:
                    url = str(item.get("full_zip_url") or item.get("fullZipUrl")
                              or item.get("zip_url") or "")
                    if not url:
                        raise ApiError("MinerU 状态为完成但未返回结果 ZIP 地址")
                    return url
                if state in CLOUD_FAILED:
                    detail = str(item.get("err_msg") or item.get("error")
                                 or item.get("message") or "云端解析失败")
                    raise ConversionError(f"MinerU 云端解析失败：{detail[:400]}")
                if state and state not in CLOUD_PENDING:
                    # 未知状态不武断失败，继续等待，但记录在进度里
                    progress(f"MinerU 云端返回未知状态：{state}")
            if time.monotonic() > deadline:
                raise ConversionError(
                    f"等待 MinerU 云端结果超时（>{self.cfg['timeout_sec']:.0f}s）")
            self._sleep(self.cfg["poll_interval_sec"])

    def _download(self, url: str, target: Path) -> tuple[int, str]:
        try:
            resp = self.transport.download(url, target, self.cfg["request_timeout_sec"])
        except TypeError:
            resp = self.transport.request("GET", url, {}, None, self.cfg["request_timeout_sec"])
            target.write_bytes(resp.body)
        if resp.status != 200:
            raise ApiError(f"下载 MinerU 结果失败（HTTP {resp.status}）")
        if not target.exists() or target.stat().st_size == 0:
            raise ConversionError("MinerU 结果 ZIP 为空")
        route = str((resp.headers or {}).get("X-DocClean-Download-Route") or "proxy")
        return resp.status, route

    def _json_request(self, method: str, path: str, payload: dict | None) -> dict:
        token = self._token()
        body = None
        headers = {"Authorization": f"Bearer {token}"}
        if payload is not None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            headers["Content-Type"] = "application/json; charset=utf-8"
        url = self.cfg["base_url"] + path
        try:
            resp = self.transport.request(method, url, headers, body,
                                          self.cfg["request_timeout_sec"])
        except ApiError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise ApiError(f"MinerU 请求失败：{type(exc).__name__}",
                           detail=redact_secrets(str(exc))) from exc
        data = {}
        if resp.body:
            try:
                data = resp.json()
            except ApiError:
                # 非 JSON 错误页：保留 HTTP 状态，不要把解析错误当成真正原因。
                if 200 <= resp.status < 300:
                    raise
                data = {}
        if resp.status < 200 or resp.status >= 300:
            message = str(data.get("msg") or data.get("message") or data.get("code") or "")
            if not message and resp.body:
                message = resp.body[:200].decode("utf-8", errors="replace")
            raise ApiError(f"MinerU 接口返回 HTTP {resp.status}"
                           f"{('：' + message[:300]) if message else ''}")
        if data.get("code") not in (None, 0, "0", 200, "200"):
            message = str(data.get("msg") or data.get("message") or data.get("code"))
            raise ApiError(f"MinerU 接口错误：{message[:300]}")
        return data

    def _token(self) -> str:
        token = self.credential.get()
        if not token:
            raise MinerUNotAvailable("未配置 MinerU 精准解析 API Token")
        return token

    @staticmethod
    def _extract_results(data: dict) -> list[dict]:
        block = data.get("data") if isinstance(data.get("data"), (dict, list)) else data
        if isinstance(block, list):
            return [x for x in block if isinstance(x, dict)]
        if not isinstance(block, dict):
            return []
        for key in ("extract_result", "extract_results", "results", "files", "items"):
            value = block.get(key)
            if isinstance(value, list):
                return [x for x in value if isinstance(x, dict)]
        if "state" in block or "full_zip_url" in block:
            return [block]
        return []

    def _find_result(self, data: dict, file_name: str, data_id: str) -> dict | None:
        results = self._extract_results(data)
        for item in results:
            if data_id and str(item.get("data_id") or "") == data_id:
                return item
        for item in results:
            if file_name and str(item.get("file_name") or item.get("name") or "") == file_name:
                return item
        return results[0] if len(results) == 1 else None

    @staticmethod
    def _retryable(exc: Exception) -> bool:
        text = str(getattr(exc, "message", exc))
        if isinstance(exc, ConversionIncomplete):
            return False
        if any(code in text for code in ("A0202", "A0211", "token", "Token", "鉴权")):
            return False
        if "HTTP 401" in text or "HTTP 403" in text or "HTTP 400" in text:
            return False
        return True

    # ---------- 输出整理 ----------
    @staticmethod
    def _find_markdown(extract_dir: Path) -> tuple[str, Path | None]:
        candidates = sorted(extract_dir.rglob("*.md"),
                            key=lambda p: (p.name.lower() != "full.md",
                                           -(p.stat().st_size if p.exists() else 0)))
        for path in candidates:
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if text.strip():
                return text, path
        return "", None

    IMG_REF_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")

    def _materialize_images(self, extract_dir: Path, md_path: Path | None,
                            images_dir: Path, doc_name: str,
                            markdown: str) -> tuple[list[ImageAsset], str]:
        image_files = [p for p in extract_dir.rglob("*")
                       if p.is_file() and p.suffix.lower() in
                       (".png", ".jpg", ".jpeg", ".webp", ".gif")]
        assets: list[ImageAsset] = []
        mapping: dict[str, str] = {}
        for img in image_files:
            ext = img.suffix.lower().lstrip(".")
            if ext == "jpeg":
                ext = "jpg"
            target = images_dir / f"{safe_filename(f'{doc_name}-{img.stem}', 70)}.{ext}"
            counter = 1
            while target.exists():
                counter += 1
                target = images_dir / f"{safe_filename(f'{doc_name}-{img.stem}', 70)}-{counter}.{ext}"
            target.write_bytes(img.read_bytes())
            rel = f"images/{target.name}"
            mapping[img.name] = rel
            if md_path:
                try:
                    mapping[img.relative_to(md_path.parent).as_posix()] = rel
                except ValueError:
                    pass
            assets.append(ImageAsset(source=str(img), stored=str(target), relative=rel))

        def rewrite(match: re.Match) -> str:
            alt, src = match.group(1), match.group(2).strip()
            if src.startswith(("http://", "https://", "data:")):
                return match.group(0)
            key = src.replace("\\", "/").lstrip("./")
            rel = mapping.get(src) or mapping.get(key) or mapping.get(Path(src).name)
            return f"![{alt}]({rel})" if rel else match.group(0)

        return assets, self.IMG_REF_RE.sub(rewrite, markdown)

    def _missing_image_refs(self, markdown: str, images_dir: Path) -> list[str]:
        missing: list[str] = []
        for _alt, src in self.IMG_REF_RE.findall(markdown or ""):
            src = src.strip()
            if src.startswith(("http://", "https://", "data:")):
                continue
            if not (images_dir / Path(src).name).exists():
                missing.append(src)
        return missing

    def _write_log(self, path: Path, batch_id: str, http_status: int, duration: float,
                   note: str, produced: list[str], report: list[str],
                   input_path: Path) -> None:
        lines = [
            f"# MinerU 云端转换日志 {datetime.now().isoformat(timespec='seconds')}",
            f"输入文件: {input_path.name}（{input_path.stat().st_size if input_path.exists() else 0} 字节）",
            f"接口地址: {_safe_url(self.cfg['base_url'] + UPLOAD_PATH)}",
            f"模型版本: {self.cfg['model_version']} / 语言: {self.cfg['language']}",
            f"批次号: {batch_id or '（无）'}",
            f"HTTP 状态: {http_status or '（无）'}",
            f"耗时: {duration:.2f}s",
            f"说明: {note or '正常'}",
            f"输出文件: {json.dumps(produced, ensure_ascii=False)}",
            "", "## 解压安全提示",
            *(report or ["无"]),
            "", "## 隐私说明",
            "本日志不包含 API Token；上传地址的签名查询串已隐藏。",
        ]
        path.write_text("\n".join(lines), encoding="utf-8")
