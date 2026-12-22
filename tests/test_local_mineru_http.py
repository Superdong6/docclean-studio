"""Local/intranet MinerU HTTP adapter tests using a fake transport (no network)."""
from __future__ import annotations
import io
import json
import zipfile
from pathlib import Path
from types import SimpleNamespace
from pypdf import PdfWriter
import pytest
from docclean.conversion.mineru_cloud import CloudResponse
from docclean.conversion.mineru_local import LocalMinerUAdapter, local_task_url
from docclean.errors import ApiError, ConversionError, ConversionIncomplete, MinerUNotAvailable
def _pdf(path: Path) -> Path:
    w = PdfWriter(); w.add_blank_page(width=72, height=72)
    with path.open('wb') as fh: w.write(fh)
    return path
def _zip(*, with_md=True, middle=True, png=True) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, 'w') as z:
        if with_md:
            z.writestr('result/full.md', '# 本地 MinerU 结果\n\n正文。\n\n![示意图](images/fig.png)\n')
            if middle:
                z.writestr('result/middle_json.json', json.dumps({'is_full_document': True, 'pages':[{'page_idx':0}]}))
                z.writestr('result/middle.json', json.dumps({'pdf_info':[{}]}))
        if png: z.writestr('result/images/fig.png', b'\x89PNG\r\n\x1a\nfake-local-png')
        z.writestr('result/extra.txt', '辅助输出')
    return buf.getvalue()
class FakeHTTP:
    def __init__(self, *, legacy=False, fail_posts=0, status=500, zip_bytes=None, immediate=False):
        self.legacy = legacy; self.fail_posts = fail_posts; self.status = status
        self.zip_bytes = zip_bytes if zip_bytes is not None else _zip()
        self.immediate = immediate
        self.calls = []; self.uploaded = False; self.post_payload = None
        self.uploads = 0; self.upload_headers = {}; self.download_url = ''
        self.post_body = None; self.result_body = None
    def request(self, method, url, headers, body, timeout):
        self.calls.append((method, url, dict(headers)))
        path = url.split('://', 1)[1].split('/', 1)[1] if '://' in url else url
        path = '/' + path.split('?', 1)[0]
        if path == '/v1/health':
            return CloudResponse(404 if self.legacy else 200, b'{}' if self.legacy else b'{"version":"fake-v1"}')
        if path == '/v1/tasks' and method == 'POST':
            if self.fail_posts > 0:
                self.fail_posts -= 1
                return CloudResponse(self.status, b'{"msg":"simulated temporary failure"}')
            self.post_payload = json.loads(body.decode()); self.post_body = body
            return CloudResponse(200, json.dumps({'task_id':'t1','files':[{'file_id':'f1'}]}).encode())
        if path == '/v1/tasks/t1':
            if not self.uploaded and not self.immediate:
                return CloudResponse(200, json.dumps({'files':[{'file_id':'f1','status':'waiting-file',
                    'upload': {'url':'http://localmineru.test/upload/u?sig=DO-NOT-PRINT','headers': {'X-Fake-Upload':'1','Content-Length':'999'}}}]}).encode())
            return CloudResponse(200, json.dumps({'files':[{'file_id':'f1','status':'completed',
                'result_url':'/download/result.zip?signature=DO-NOT-PRINT'}]}).encode())
        if path == '/tasks' and method == 'POST':
            self.post_body = body; self.post_payload = headers.get('Content-Type','')
            return CloudResponse(200, json.dumps({'task_id':'legacy-1'}).encode())
        if path == '/tasks/legacy-1':
            return CloudResponse(200, b'{"status":"done"}')
        if path == '/tasks/legacy-1/result':
            self.result_body = self.zip_bytes
            return CloudResponse(200, self.zip_bytes, {'Content-Type':'application/zip'})
        raise AssertionError(f'unexpected request {method} {url}')
    def upload(self, url, path, headers, timeout):
        self.uploads += 1; self.upload_headers = dict(headers)
        self.uploads_path = Path(path); self.uploaded = True
        return CloudResponse(200)
    def download(self, url, target, timeout):
        self.download_url = url; Path(target).write_bytes(self.zip_bytes)
        return CloudResponse(200, b'', {'X-DocClean-Download-Route':'direct'})
def _cfg(**local):
    base = {'base_url':'http://localmineru.test', 'poll_interval_sec':0.05, 'request_timeout_sec':1,
            'timeout_sec':5, 'retries':0, 'max_file_mb':10}
    base.update(local); return {'local':base}
def _adapter(transport, **local):
    return LocalMinerUAdapter(_cfg(**local), transport=transport, sleep=lambda _s: None)
def test_local_http_v1_same_origin_upload_poll_download_images_and_logs(tmp_path):
    src = _pdf(tmp_path / '公开文件.pdf'); tr = FakeHTTP()
    sleep_calls = []
    adapter = LocalMinerUAdapter(_cfg(), transport=tr, sleep=lambda s: sleep_calls.append(s))
    status = adapter.detect(refresh=True)
    assert status.configured and status.token_source and '无需 Token' in status.token_source
    assert adapter.probe_service()[0] is True and 'v1' in adapter.probe_service()[1]
    out = adapter.convert(src, tmp_path/'work', images_dir=tmp_path/'images', doc_name='测试文档', log_dir=tmp_path/'logs')
    assert out.tool == 'MinerU(local-http:v1)' and out.tool_version == 'v1'
    assert out.cloud_info['protocol'] == 'v1' and out.cloud_info['attempts'] == 1
    assert out.cloud_info['download_route'] == 'direct' and out.cloud_info['uploaded'] is True
    assert tr.post_payload['files'][0]['file_name'] == '公开文件.pdf'
    assert tr.post_payload['files'][0]['bytes'] == src.stat().st_size
    assert tr.post_payload['ocr_mode'] == 'auto' and tr.post_payload['tier'] == 'basic'
    assert tr.uploads == 1 and tr.upload_headers.get('X-Fake-Upload') == '1'
    assert 'Content-Length' not in tr.upload_headers
    assert tr.download_url.startswith('http://localmineru.test/download/result.zip')
    assert out.images and out.images[0].relative.startswith('images/')
    assert 'images/测试文档-fig.png' in out.markdown and (tmp_path/'images'/'测试文档-fig.png').is_file()
    assert 'images/fig.png' not in out.markdown
    logs = list((tmp_path/'logs').glob('mineru_local_*.log')); assert len(logs) == 1
    log = logs[0].read_text(encoding='utf-8')
    assert '任务 ID: t1' in log and 'HTTP 状态: 200' in log and '接口协议: v1' in log
    assert '退出码: 不适用' in log and '耗时:' in log and '输出文件:' in log
    assert 'DO-NOT-PRINT' not in log and 'sig=' not in log
    assert all('Authorization' not in h for _m,_u,h in tr.calls)
def test_local_http_legacy_pdf_multipart_and_validation(tmp_path):
    src = _pdf(tmp_path/'公开.pdf'); tr = FakeHTTP(legacy=True)
    out = _adapter(tr).convert(src, tmp_path/'work', images_dir=tmp_path/'images', doc_name='旧版测试', log_dir=tmp_path/'logs')
    assert out.tool == 'MinerU(local-http:legacy)' and out.cloud_info['protocol'] == 'legacy'
    assert tr.uploads == 0 and any(x[1].endswith('/tasks/legacy-1/result') for x in tr.calls)
    assert b'name="formula_enable"' in tr.post_body and b'name="backend"' in tr.post_body
    assert b'name="return_images"' in tr.post_body and b'Content-Type: application/pdf' in tr.post_body
    assert b'filename="source.pdf"' in tr.post_body and src.read_bytes() in tr.post_body
    assert 'images/旧版测试-fig.png' in out.markdown and (tmp_path/'images'/'旧版测试-fig.png').is_file()
    assert (tmp_path/'work'/'local_1'/'extract'/'result'/'extra.txt').is_file()
def test_local_http_legacy_rejects_non_pdf_without_local_ocr(tmp_path, sample_docx):
    tr = FakeHTTP(legacy=True)
    with pytest.raises(MinerUNotAvailable, match='只支持 PDF'):
        _adapter(tr).convert(sample_docx, tmp_path/'work', images_dir=tmp_path/'images', doc_name='Word', log_dir=tmp_path/'logs')
def test_local_http_retries_transient_then_succeeds_and_keeps_both_logs(tmp_path):
    src = _pdf(tmp_path/'公开.pdf'); tr = FakeHTTP(fail_posts=1, immediate=True)
    sleeps=[]
    adapter = LocalMinerUAdapter(_cfg(retries=1), transport=tr, sleep=lambda s: sleeps.append(s))
    out = adapter.convert(src, tmp_path/'work', images_dir=tmp_path/'images', doc_name='重试', log_dir=tmp_path/'logs')
    assert out.cloud_info['attempts'] == 2 and out.warnings == ['第 2 次尝试成功']
    assert sleeps == [1.5]
    logs = sorted((tmp_path/'logs').glob('mineru_local_*.log')); assert len(logs) == 2
    blobs = '\n'.join(p.read_text(encoding='utf-8') for p in logs)
    assert 'HTTP 状态: 500' in blobs or 'HTTP 状态: 502' in blobs
    assert '第 2 次尝试成功' in out.warnings[0]
def test_local_http_terminal_failure_retains_logs_and_never_falls_back(tmp_path):
    src = _pdf(tmp_path/'公开.pdf'); tr = FakeHTTP(fail_posts=99, status=500)
    adapter = _adapter(tr, retries=2)
    with pytest.raises(ConversionError) as exc:
        adapter.convert(src, tmp_path/'work', images_dir=tmp_path/'images', doc_name='失败', log_dir=tmp_path/'logs')
    assert 'MinerU 本地 HTTP 服务转换失败' in exc.value.message and '未自动' not in exc.value.message
    assert '不会静默改用本机 CLI 或本机 OCR' in (exc.value.detail or '')
    logs = list((tmp_path/'logs').glob('mineru_local_*.log')); assert len(logs) == 3
    assert all('HTTP 状态: 500' in p.read_text(encoding='utf-8') for p in logs)
    assert tr.uploads == 0 and not list((tmp_path/'images').glob('*.png'))
def test_local_http_http_400_is_not_retried(tmp_path):
    src = _pdf(tmp_path/'公开.pdf'); tr = FakeHTTP(fail_posts=99, status=400)
    with pytest.raises(ConversionError):
        _adapter(tr, retries=3).convert(src, tmp_path/'work', images_dir=tmp_path/'images', doc_name='拒绝', log_dir=tmp_path/'logs')
    assert len(list((tmp_path/'logs').glob('mineru_local_*.log'))) == 1
def test_local_http_missing_markdown_is_incomplete_even_with_more_retries(tmp_path):
    src = _pdf(tmp_path/'公开.pdf'); tr = FakeHTTP(immediate=True, zip_bytes=_zip(with_md=False, png=False))
    with pytest.raises(ConversionIncomplete, match='没有有效 Markdown'):
        _adapter(tr, retries=3).convert(src, tmp_path/'work', images_dir=tmp_path/'images', doc_name='空包', log_dir=tmp_path/'logs')
    assert len(list((tmp_path/'logs').glob('mineru_local_*.log'))) == 1
    assert tr.uploads == 0
def test_local_http_missing_pages_fails_before_materializing_images(tmp_path):
    src = _pdf(tmp_path/'公开.pdf'); tr = FakeHTTP(immediate=True, zip_bytes=_zip(middle=False))
    with pytest.raises(ConversionIncomplete, match='页数未能完整核验'):
        _adapter(tr).convert(src, tmp_path/'work', images_dir=tmp_path/'images', doc_name='缺页', log_dir=tmp_path/'logs')
    assert not list((tmp_path/'images').glob('*.png'))
def test_local_task_url_requires_same_origin_and_invalid_base_is_unconfigured():
    base='http://127.0.0.1:8093'
    assert local_task_url(base, '/upload/x') == 'http://127.0.0.1:8093/upload/x'
    for bad in ('http://127.0.0.1:9999/x', 'https://127.0.0.1:8093/x', 'http://evil.example/x', ''):
        with pytest.raises(ApiError): local_task_url(base, bad)
    badadapter=LocalMinerUAdapter({'local':{'base_url':'ftp://localhost'}}, transport=FakeHTTP())
    assert badadapter.detect(refresh=True).configured is False
    assert badadapter.probe_service()[0] is False
def test_document_processor_selects_local_http_for_both_word_and_pdf(tmp_path):
    from docclean.config.settings import Settings
    from docclean.pipeline import DocumentProcessor, ProcessOptions
    settings = Settings({'mineru': {'service': 'local_http',
                          'local': {'base_url': 'http://localmineru.test'}}}).raw()
    proc = DocumentProcessor(settings)
    assert proc.mineru_service == 'local_http'
    assert isinstance(proc.mineru_cloud, LocalMinerUAdapter)
    assert proc.mineru_cloud.cfg['base_url'] == 'http://localmineru.test'
    opts = ProcessOptions(output_dir=str(tmp_path/'out'), mineru_cloud=True, offline=False)
    for suffix, name in (('.docx', '公开.docx'), ('.pdf', '公开.pdf'), ('.doc', '旧版.doc')):
        item = SimpleNamespace(original_name=name); rec = SimpleNamespace(suffix=suffix, security=1, force_mineru=False)
        assert proc._cloud_allowed(item, rec, opts) is True
        assert proc._conversion_target(item, rec, opts) == f'MinerU 本地 HTTP 解析（{suffix[1:].upper()}）'
def test_local_http_enabled_but_invalid_address_blocks_without_local_fallback(tmp_path, sample_docx):
    from docclean.config.settings import Settings
    from docclean.pipeline import DocumentProcessor, ProcessOptions
    logs=[]
    settings=Settings({'mineru': {'service':'local_http', 'local': {'base_url':'ftp://invalid'}}}).raw()
    proc=DocumentProcessor(settings, logger=logs.append)
    def must_not_call(*a, **k): raise AssertionError('invalid configured local HTTP service must not use local OCR')
    proc._convert_docx_local=must_not_call; proc._convert_mineru=must_not_call
    job=tmp_path/'job'; job.mkdir(); images=tmp_path/'images'; images.mkdir()
    item=SimpleNamespace(original_name=sample_docx.name, path=sample_docx)
    record=SimpleNamespace(suffix='.docx', security=1, force_mineru=False)
    with pytest.raises(ConversionError, match='MinerU 本地 HTTP 服务未就绪') as exc:
        proc._convert(item, job, images, record, ProcessOptions(output_dir=str(tmp_path/'out'), mineru_cloud=True, offline=False))
    assert '本地 HTTP' in (exc.value.detail or '')
    assert any('本地 MinerU HTTP 服务未就绪' in line for line in logs)
def test_local_http_failure_does_not_fall_back_and_uses_provider_specific_message(tmp_path, sample_docx):
    from docclean.config.settings import Settings
    from docclean.pipeline import DocumentProcessor, ProcessOptions
    from docclean.models import ConversionOutput
    logs=[]
    settings=Settings({'mineru': {'service':'local_http', 'local': {'base_url':'http://localmineru.test'}}}).raw()
    proc=DocumentProcessor(settings, logger=logs.append)
    calls=[]
    class FailCloud:
        def detect(self): return SimpleNamespace(configured=True, message='', model_version='local-http')
        def convert(self, *a, **k): calls.append('local-http') ; raise ConversionError('MinerU 本地 HTTP 服务转换失败：模拟超时')
    proc.mineru_cloud=FailCloud()
    local_calls=[]
    def unexpected_local(*a, **k):
        local_calls.append('local'); raise AssertionError('local HTTP failure must not fall back to local OCR')
    proc._convert_docx_local=unexpected_local; proc._convert_mineru=unexpected_local
    job=tmp_path/'job'; job.mkdir(); images=tmp_path/'images'; images.mkdir()
    item=SimpleNamespace(original_name=sample_docx.name, path=sample_docx)
    record=SimpleNamespace(suffix='.docx', security=1, force_mineru=False)
    with pytest.raises(ConversionError, match='本地 HTTP 解析失败，未自动改用本地解析') as exc:
        proc._convert(item, job, images, record, ProcessOptions(output_dir=str(tmp_path/'out'), mineru_cloud=True, offline=False))
    assert calls == ['local-http'] and local_calls == []
    assert 'Word 与 PDF 使用同一条 MinerU 本地 HTTP 路线' in (exc.value.detail or '')
    assert '本地服务地址' in (exc.value.detail or '') and 'Token' not in (exc.value.detail or '')
    assert any('未自动改用本地解析' in line for line in logs)