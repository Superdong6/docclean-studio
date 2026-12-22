"""MinerU 精准解析 API：假 HTTP 测试，不访问网络、不使用真实 Token。"""

from __future__ import annotations

import json
import ssl
import urllib.error
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import docclean.conversion.mineru_cloud as cloudmod
from docclean.conversion.mineru_cloud import (
    BATCH_RESULT_PATH, UPLOAD_PATH, CloudResponse, MinerUCloudAdapter,
    UrllibTransport,
)
from docclean.errors import (ApiError, ConversionError, ConversionIncomplete,
                             MinerUNotAvailable)
from docclean.models import ConversionOutput
from docclean.pipeline import DocumentProcessor, ProcessOptions


class FakeCredential:
    def __init__(self, token: str = "test-token-not-real"):
        self.token = token

    def get(self) -> str:
        return self.token

    def source(self) -> str:
        return "测试环境"


class FakeTransport:
    """记录请求；可模拟限流失败、云端 failed 状态与缺失图片。"""

    def __init__(self, *, fail_times: int = 0, state: str = "done",
                 missing_image: bool = False):
        self.fail_times = fail_times
        self.state = state
        self.missing_image = missing_image
        self.requests: list[tuple[str, str, dict]] = []
        self.upload_headers: dict = {}
        self.upload_body_len = 0
        self.uploads = 0

    def request(self, method, url, headers, body, timeout):
        self.requests.append((method, url, headers))
        if url.endswith(UPLOAD_PATH):
            self.uploads += 1
            if self.fail_times > 0:
                self.fail_times -= 1
                return CloudResponse(500, json.dumps(
                    {"code": 500, "msg": "临时限流"}).encode())
            return CloudResponse(200, json.dumps({
                "code": 0,
                "data": {"batch_id": "batch-test-1",
                         "file_urls": ["https://upload.example/put/abc?signature=SECRET"]},
            }).encode())
        if "extract-results" in url:
            item = {"data_id": "x", "file_name": "sample.pdf", "state": self.state}
            if self.state == "done":
                item["full_zip_url"] = "https://download.example/result.zip?signature=SECRET"
            else:
                item["err_msg"] = "云端解析失败：模拟"
            return CloudResponse(200, json.dumps(
                {"code": 0, "data": {"batch_id": "batch-test-1", "extract_result": [item]}}
            ).encode())
        raise AssertionError(f"unexpected request {method} {url}")

    def upload(self, url, path, headers, timeout):
        self.upload_headers = dict(headers)
        self.upload_body_len = Path(path).stat().st_size
        assert "Content-Type" not in headers  # 官方要求 PUT 上传不要设置
        # 预签名上传地址可能属于对象存储，绝不能收到 MinerU Token。
        assert "Authorization" not in headers
        return CloudResponse(200)

    def download(self, url, target, timeout):
        target = Path(target)
        with zipfile.ZipFile(target, "w") as zf:
            zf.writestr("full.md", "# 测试文档\n\n正文内容。\n\n![](images/a.png)\n")
            if not self.missing_image:
                zf.writestr("images/a.png", b"\x89PNG\r\n\x1a\n fake")
        return CloudResponse(200)


def _settings(**overrides) -> dict:
    cloud = {"poll_interval_sec": 0.01, "timeout_sec": 2, "retries": 0}
    cloud.update(overrides)
    return {"cloud": cloud}


def _make_pdf(path: Path) -> Path:
    path.write_bytes(b"%PDF-1.4\n% fake test pdf\n")
    return path


def test_convert_success_and_log_hides_token(tmp_path):
    token = "sk-SECRET-cloud-token-123"
    transport = FakeTransport()
    pdf = _make_pdf(tmp_path / "sample.pdf")
    adapter = MinerUCloudAdapter(
        _settings(), credential=FakeCredential(token), transport=transport,
        sleep=lambda _s: None)
    out = adapter.convert(pdf, tmp_path / "work", images_dir=tmp_path / "images",
                          doc_name="测试文档", log_dir=tmp_path / "logs")
    assert out.tool.startswith("MinerU(cloud:")
    assert "images/" in out.markdown
    assert "images/a.png" not in out.markdown
    assert (tmp_path / "images" / "测试文档-a.png").exists()
    assert transport.uploads == 1
    assert transport.upload_body_len == pdf.stat().st_size
    assert adapter.detect().configured is True
    logs = list((tmp_path / "logs").glob("mineru_cloud_*.log"))
    assert len(logs) == 1
    text = logs[0].read_text(encoding="utf-8")
    assert token not in text
    assert "signature" not in text and "SECRET" not in text
    assert "HTTP 状态: 200" in text


def test_retry_after_server_error_then_success(tmp_path):
    transport = FakeTransport(fail_times=1)
    pdf = _make_pdf(tmp_path / "sample.pdf")
    adapter = MinerUCloudAdapter(
        _settings(retries=1), credential=FakeCredential(), transport=transport,
        sleep=lambda _s: None)
    out = adapter.convert(pdf, tmp_path / "work", images_dir=tmp_path / "images",
                          doc_name="测试文档", log_dir=tmp_path / "logs")
    assert out.markdown
    assert transport.uploads == 2
    assert len(list((tmp_path / "logs").glob("mineru_cloud_*.log"))) == 2


def test_cloud_failed_state_retries_and_keeps_logs(tmp_path):
    transport = FakeTransport(state="failed")
    pdf = _make_pdf(tmp_path / "sample.pdf")
    adapter = MinerUCloudAdapter(
        _settings(retries=1), credential=FakeCredential(), transport=transport,
        sleep=lambda _s: None)
    with pytest.raises(ConversionError) as info:
        adapter.convert(pdf, tmp_path / "work", images_dir=tmp_path / "images",
                        doc_name="测试文档", log_dir=tmp_path / "logs")
    assert "云端" in info.value.message
    assert transport.uploads == 2
    logs = list((tmp_path / "logs").glob("mineru_cloud_*.log"))
    assert len(logs) == 2
    assert all("模拟" in p.read_text(encoding="utf-8") for p in logs)


def test_missing_image_stops_without_retry(tmp_path):
    transport = FakeTransport(missing_image=True)
    pdf = _make_pdf(tmp_path / "sample.pdf")
    adapter = MinerUCloudAdapter(
        _settings(retries=3), credential=FakeCredential(), transport=transport,
        sleep=lambda _s: None)
    with pytest.raises(ConversionIncomplete):
        adapter.convert(pdf, tmp_path / "work", images_dir=tmp_path / "images",
                        doc_name="测试文档", log_dir=tmp_path / "logs")
    assert transport.uploads == 1


def test_no_token_is_reported_without_network(tmp_path):
    transport = FakeTransport()
    pdf = _make_pdf(tmp_path / "sample.pdf")
    adapter = MinerUCloudAdapter(
        _settings(), credential=FakeCredential(token=""), transport=transport,
        sleep=lambda _s: None)
    assert adapter.detect().configured is False
    with pytest.raises(MinerUNotAvailable):
        adapter.convert(pdf, tmp_path / "work", images_dir=tmp_path / "images",
                        doc_name="测试文档", log_dir=tmp_path / "logs")
    assert transport.requests == []




def test_cloud_adapter_accepts_docx_and_rejects_txt(tmp_path):
    transport = FakeTransport()
    adapter = MinerUCloudAdapter(
        _settings(), credential=FakeCredential(), transport=transport,
        sleep=lambda _s: None)
    docx = tmp_path / "sample.docx"
    docx.write_bytes(b"PK\x03\x04 fake docx")
    out = adapter.convert(docx, tmp_path / "work", images_dir=tmp_path / "images",
                          doc_name="测试文档", log_dir=tmp_path / "logs")
    assert out.cloud_info["uploaded"] is True
    assert out.cloud_info["file_name"] == "sample.docx"
    assert transport.uploads == 1
    txt = tmp_path / "sample.txt"
    txt.write_text("正文", encoding="utf-8")
    with pytest.raises(MinerUNotAvailable):
        adapter.convert(txt, tmp_path / "work2", images_dir=tmp_path / "images2",
                        doc_name="测试文档", log_dir=tmp_path / "logs2")


def test_non_json_http_error_keeps_status(tmp_path):
    class HtmlErrorTransport:
        def request(self, method, url, headers, body, timeout):
            return CloudResponse(502, b"<html>bad gateway</html>")

    adapter = MinerUCloudAdapter(
        _settings(), credential=FakeCredential(), transport=HtmlErrorTransport(),
        sleep=lambda _s: None)
    with pytest.raises(ApiError) as info:
        adapter._json_request("GET", BATCH_RESULT_PATH.format(batch_id="b1"), None)
    assert "HTTP 502" in info.value.message
    assert "bad gateway" in info.value.message




class _FakeDownloadResponse:
    def __init__(self, payload: bytes):
        self.status = 200
        self.headers = {"Content-Length": str(len(payload))}
        self._payload = payload
        self._sent = False

    def read(self, _size: int = -1) -> bytes:
        if self._sent:
            return b""
        self._sent = True
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False


class _FakeOpener:
    def __init__(self, *, error: BaseException | None = None, payload: bytes = b""):
        self.error = error
        self.payload = payload
        self.urls: list[str] = []

    def open(self, url, timeout=None):
        self.urls.append(url)
        if self.error:
            raise self.error
        return _FakeDownloadResponse(self.payload)


def test_download_falls_back_to_direct_when_proxy_tls_fails(tmp_path, monkeypatch):
    proxy_error = urllib.error.URLError(
        ssl.SSLEOFError(8, "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF"))
    openers = [_FakeOpener(error=proxy_error),
               _FakeOpener(payload=b"PK\x03\x04zip-bytes")]
    monkeypatch.setattr(cloudmod.urllib.request, "build_opener",
                        lambda *_args, **_kwargs: openers.pop(0))
    target = tmp_path / "result.zip"
    resp = UrllibTransport().download("https://cdn.example/result.zip", target, 30)
    assert resp.status == 200
    assert resp.headers["X-DocClean-Download-Route"] == "direct"
    assert target.read_bytes() == b"PK\x03\x04zip-bytes"
    # 代理失败留下的半成品应被清掉，不再重传或重试整个解析。
    assert len(openers) == 0


def test_download_reports_both_routes_without_signed_url(tmp_path, monkeypatch):
    proxy_error = urllib.error.URLError(
        ssl.SSLEOFError(8, "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF"))
    direct_error = TimeoutError("direct timeout")
    openers = [_FakeOpener(error=proxy_error), _FakeOpener(error=direct_error)]
    monkeypatch.setattr(cloudmod.urllib.request, "build_opener",
                        lambda *_args, **_kwargs: openers.pop(0))
    target = tmp_path / "result.zip"
    with pytest.raises(ApiError) as info:
        UrllibTransport().download(
            "https://cdn.example/result.zip?signature=DO-NOT-LOG", target, 30)
    assert "直连" in info.value.message
    assert "proxy" in (info.value.detail or "")
    assert "direct" in (info.value.detail or "")
    assert "DO-NOT-LOG" not in str(info.value)


def test_cloud_privacy_gate_public_auto_and_optional_allowlist():
    processor = DocumentProcessor({"mineru": {"cloud": {}}})

    class FakeCloud:
        def detect(self):
            return SimpleNamespace(configured=True, message="",
                                   model_version="vlm")

    processor.mineru_cloud = FakeCloud()
    item = SimpleNamespace(original_name="公开文件.pdf")
    record = SimpleNamespace(security=1, suffix=".pdf")
    # 默认自动：公开文件不再需要逐文件确认
    assert processor._cloud_allowed(
        item, record, ProcessOptions(output_dir="out", mineru_cloud=True,
                                     offline=False)) is True
    # 显式名单只允许列表中的文件（兼容旧调用）
    assert processor._cloud_allowed(
        item, record,
        ProcessOptions(output_dir="out", mineru_cloud=True, offline=False,
                       cloud_approved={"公开文件.pdf"})) is True
    assert processor._cloud_allowed(
        item, record,
        ProcessOptions(output_dir="out", mineru_cloud=True, offline=False,
                       cloud_approved={"其他文件.pdf"})) is False
    # 离线模式禁止所有云端
    assert processor._cloud_allowed(
        item, record,
        ProcessOptions(output_dir="out", mineru_cloud=True, offline=True)) is False
    # 内部/秘密/机密不可绕过
    for level in (2, 3, 4):
        assert processor._cloud_allowed(
            item, SimpleNamespace(security=level, suffix=".pdf"),
            ProcessOptions(output_dir="out", mineru_cloud=True,
                           offline=False)) is False
    # 公开 Word 与 PDF 共用同一条云端路线，不再按扩展名分流
    assert processor._cloud_allowed(
        SimpleNamespace(original_name="公开文件.docx"),
        SimpleNamespace(security=1, suffix=".docx"),
        ProcessOptions(output_dir="out", mineru_cloud=True,
                       offline=False)) is True
    for level in (2, 3, 4):
        assert processor._cloud_allowed(
            SimpleNamespace(original_name="内部文件.docx"),
            SimpleNamespace(security=level, suffix=".docx"),
            ProcessOptions(output_dir="out", mineru_cloud=True,
                           offline=False)) is False
    assert processor._cloud_allowed(
        SimpleNamespace(original_name="公开文件.txt"),
        SimpleNamespace(security=1, suffix=".txt"),
        ProcessOptions(output_dir="out", mineru_cloud=True,
                       offline=False)) is False

def test_pdf_route_passes_options_to_cloud_gate(tmp_path):
    """回归：PDF 分支必须把 ProcessOptions 传给云端闸门，不能只靠 DOCX 测试。"""
    processor = DocumentProcessor({"mineru": {"cloud": {}}})
    calls: list[str] = []

    class FakeCloud:
        def detect(self):
            return SimpleNamespace(configured=True, message="")

        def convert(self, *args, **kwargs):
            calls.append("cloud")
            return ConversionOutput(markdown="# 云端结果\n", tool="MinerU(cloud:test)")

    processor.mineru_cloud = FakeCloud()
    processor._convert_mineru = lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("公开且已确认的 PDF 不应回落到本机"))

    pdf = tmp_path / "公开文件.pdf"
    pdf.write_bytes(b"%PDF-1.4\n% fake\n")
    item = SimpleNamespace(original_name="公开文件.pdf", path=pdf)
    record = SimpleNamespace(suffix=".pdf", security=1, force_mineru=False)
    options = ProcessOptions(
        output_dir=str(tmp_path / "out"), mineru_cloud=True, offline=False,
        cloud_approved={"公开文件.pdf"})

    out = processor._convert(item, tmp_path / "job", tmp_path / "images",
                             record, options)
    assert calls == ["cloud"]
    assert out.markdown.startswith("# 云端结果")




def test_public_docx_cloud_success_uses_same_path_without_local_parser(tmp_path, sample_docx):
    """公开在线 Word 与 PDF 一样先走云端 MinerU，不再悄悄改走内置解析器。"""
    processor = DocumentProcessor({"mineru": {"cloud": {}}})
    calls: list[str] = []

    class FakeCloud:
        def detect(self):
            return SimpleNamespace(configured=True, message="",
                                   model_version="vlm")

        def convert(self, *args, **kwargs):
            calls.append("cloud")
            return ConversionOutput(markdown="# 云端 Word 结果\n", tool="MinerU(cloud:test)")

    processor.mineru_cloud = FakeCloud()
    job = tmp_path / "job"
    images = job / "images"
    images.mkdir(parents=True)
    item = SimpleNamespace(original_name=sample_docx.name, path=sample_docx)
    record = SimpleNamespace(suffix=".docx", security=1, force_mineru=False)

    def unexpected_local(*args, **kwargs):
        raise AssertionError("公开 Word 的云端路线不应调用本地解析器")

    processor._convert_mineru = unexpected_local
    processor._convert_docx_local = unexpected_local
    options = ProcessOptions(output_dir=str(tmp_path / "out"),
                             mineru_cloud=True, offline=False)
    assert processor._cloud_allowed(item, record, options) is True
    assert processor._conversion_target(item, record, options) == "MinerU 云端精准解析（DOCX）"

    out = processor._convert(item, job, images, record, options)

    assert calls == ["cloud"]
    assert out.markdown.startswith("# 云端 Word 结果")
    assert out.cloud_info.get("uploaded") is True
    assert out.cloud_info.get("file_name") == sample_docx.name


def test_docx_force_mineru_uses_local_cli_and_falls_back_when_missing(tmp_path, sample_docx):
    """离线/未启用云端时本机 MinerU 选项仍有效，缺失时回退内置 DOCX。"""
    processor = DocumentProcessor({"mineru": {"cloud": {}}})
    job = tmp_path / "job"
    images = job / "images"
    images.mkdir(parents=True)
    item = SimpleNamespace(original_name=sample_docx.name, path=sample_docx)
    options = ProcessOptions(output_dir=str(tmp_path / "out"), mineru_cloud=False, offline=True)
    record = SimpleNamespace(suffix=".docx", security=1, force_mineru=True)
    called = []
    processor._mineru_available = lambda: True
    processor._convert_mineru = lambda *a, **k: (called.append("mineru") or ConversionOutput(markdown="# 强制 MinerU\n"))
    out = processor._convert(item, job, images, record, options)
    assert called == ["mineru"] and "强制 MinerU" in out.markdown
    record2 = SimpleNamespace(suffix=".docx", security=1, force_mineru=True)
    processor._mineru_available = lambda: False
    out2 = processor._convert(item, job, images, record2, options)
    assert "测绘法" in out2.markdown


@pytest.mark.parametrize("suffix", [".pdf", ".docx"])
def test_word_and_pdf_cloud_failure_never_falls_back_to_local(tmp_path, sample_docx, suffix):
    processor = DocumentProcessor({"mineru": {"cloud": {}}})
    calls: list[str] = []
    local_calls: list[str] = []

    class FakeCloud:
        def detect(self):
            return SimpleNamespace(configured=True, message="",
                                   model_version="vlm")

        def convert(self, *args, **kwargs):
            calls.append("cloud")
            raise ConversionError("云端解析失败：模拟超时")

    processor.mineru_cloud = FakeCloud()
    processor._mineru_available = lambda: True

    def unexpected_local(*args, **kwargs):
        local_calls.append("local")
        raise AssertionError("云端失败时必须报错，不能静默改用本机 MinerU/内置解析器")

    processor._convert_mineru = unexpected_local
    processor._convert_docx_local = unexpected_local
    if suffix == ".pdf":
        source = tmp_path / "公开文件.pdf"
        source.write_bytes(b"%PDF-1.4\n% fake\n")
    else:
        source = sample_docx
    job = tmp_path / "job"
    images = job / "images"
    images.mkdir(parents=True)
    item = SimpleNamespace(original_name=source.name, path=source)
    record = SimpleNamespace(suffix=suffix, security=1, force_mineru=False)

    with pytest.raises(ConversionError, match="未自动改用本地解析") as caught:
        processor._convert(item, job, images, record,
                           ProcessOptions(output_dir=str(tmp_path / "out"),
                                          mineru_cloud=True, offline=False))

    assert calls == ["cloud"]
    assert local_calls == []
    assert "Word 与 PDF 使用同一条 MinerU 云端路线" in (caught.value.detail or "")


def test_cloud_enabled_word_without_token_fails_explicitly_not_local(tmp_path, sample_docx):
    """云端开关已开但 Token 未配置：公开 Word 必须报未就绪，不静默本地。"""
    logs: list[str] = []
    processor = DocumentProcessor({"mineru": {"cloud": {}}}, logger=logs.append)
    local_calls: list[str] = []

    class NotConfiguredCloud:
        def detect(self):
            return SimpleNamespace(configured=False, message="未配置 Token")

        def convert(self, *args, **kwargs):
            raise AssertionError("未配置 Token 时不应发起云端转换")

    processor.mineru_cloud = NotConfiguredCloud()

    def unexpected_local(*args, **kwargs):
        local_calls.append("local")
        return ConversionOutput(markdown="# 不应走本地\n")

    processor._convert_docx_local = unexpected_local
    processor._convert_mineru = unexpected_local
    job = tmp_path / "job"
    images = job / "images"
    images.mkdir(parents=True)
    item = SimpleNamespace(original_name=sample_docx.name, path=sample_docx)
    record = SimpleNamespace(suffix=".docx", security=1, force_mineru=False)

    with pytest.raises(ConversionError, match="云端解析未就绪"):
        processor._convert(item, job, images, record,
                           ProcessOptions(output_dir=str(tmp_path / "out"),
                                          mineru_cloud=True, offline=False))

    assert local_calls == []
    assert any("未配置 MinerU 精准解析 Token" in line for line in logs)


def test_report_contains_cloud_upload_manifest():
    from docclean.models import CheckSummary
    from docclean.report import render_report

    report = render_report(
        doc_name="测试文档", source_name="测试.pdf", category="generic",
        security=1, base_name="TD141-1-20250101-测试文档", summary=CheckSummary(),
        metadata=None, repairs=[], conversion={
            "tool": "MinerU(cloud:vlm)", "cloud": {
                "file_name": "测试.pdf", "size": 12345, "uploaded": True,
                "batch_id": "batch-1", "model_version": "vlm"}},
        preflight=None)

    assert "MinerU 云端上传清单" in report
    assert "测试.pdf" in report
    assert "batch-1" in report


def test_pdf_route_falls_back_to_local_for_internal(tmp_path):
    processor = DocumentProcessor({"mineru": {"cloud": {}}})
    calls: list[str] = []

    class FakeCloud:
        def detect(self):
            return SimpleNamespace(configured=True, message="")

        def convert(self, *args, **kwargs):
            calls.append("cloud")
            return ConversionOutput(markdown="# 不应调用\n")

    processor.mineru_cloud = FakeCloud()
    processor._convert_mineru = lambda *a, **k: (
        calls.append("local") or ConversionOutput(markdown="# 本机结果\n"))

    pdf = tmp_path / "内部文件.pdf"
    pdf.write_bytes(b"%PDF-1.4\n% fake\n")
    item = SimpleNamespace(original_name="内部文件.pdf", path=pdf)
    record = SimpleNamespace(suffix=".pdf", security=2, force_mineru=False)
    options = ProcessOptions(
        output_dir=str(tmp_path / "out"), mineru_cloud=True, offline=False,
        cloud_approved={"内部文件.pdf"})

    out = processor._convert(item, tmp_path / "job", tmp_path / "images",
                             record, options)
    assert calls == ["local"]
    assert out.markdown.startswith("# 本机结果")
