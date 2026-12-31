"""HTTP/API regression tests for the local FastAPI Web workbench."""
from __future__ import annotations

import io
import json
import re
import time
import zipfile
from urllib.parse import quote

import pytest

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient

from docclean.web.app import create_app
from docclean.web.store import WebError, WebStore

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCCLEAN_CONFIG_DIR", str(tmp_path / "config"))
    store = WebStore(tmp_path / "web")
    app = create_app(store)
    with TestClient(app, base_url="http://testserver") as client:
        yield client, store


def _upload_docx(client, sample_docx, filename="sample.docx"):
    data = sample_docx.read_bytes()
    response = client.post("/api/uploads", files=[("files", (filename, data, DOCX_MIME))])
    assert response.status_code == 200, response.text
    return response.json()


def _create_offline_job(client, draft_id):
    response = client.post("/api/jobs", json={
        "draft_id": draft_id, "category": "law", "security": 1, "offline": True,
        "model_enabled": False, "mineru_enabled": False,
        "remote_sensitive_approved": [], "kb_tree": False, "domain": "",
    })
    assert response.status_code == 200, response.text
    return response.json()


def _wait_job(client, job_id, timeout=30):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        response = client.get(f"/api/jobs/{job_id}")
        assert response.status_code == 200, response.text
        last = response.json()
        if last["status"] in {"completed", "failed", "canceled", "interrupted"}:
            return last
        time.sleep(0.05)
    pytest.fail(f"后台任务等待超时：{last}")


def test_web_shell_has_csp_and_every_literal_dom_id_exists(web):
    client, _store = web
    shell = client.get("/")
    assert shell.status_code == 200
    assert "DocClean" in shell.text
    csp = shell.headers["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "script-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "unsafe-inline" not in csp.split("script-src", 1)[1].split(";", 1)[0]
    assert shell.headers["x-content-type-options"] == "nosniff"
    assert shell.headers["x-frame-options"] == "DENY"
    js = client.get("/static/app.js")
    css = client.get("/static/styles.css")
    assert js.status_code == 200 and "function" in js.text
    assert css.status_code == 200 and ".preview-pane" in css.text
    assert "cache-control" in shell.headers and "no-cache" in shell.headers["cache-control"]
    assert client.get("/api/health").headers["cache-control"].startswith("no-store")
    html_ids = set(re.findall(r'id="([^"]+)"', shell.text))
    js_ids = set(re.findall(r"\$\('([^']+)'\)", js.text))
    assert js_ids, "the static JavaScript should bind real DOM elements"
    assert js_ids - html_ids == set(), "JavaScript references ids missing from index.html"
    favicon = client.get("/favicon.ico")
    assert favicon.status_code == 204 and favicon.content == b""
    assert client.get("/api/health").json()["ok"] is True


def test_settings_profiles_provider_switch_rejects_unknown_and_credentials_in_url(web):
    client, _store = web
    initial = client.get("/api/settings").json()
    assert initial["llm"]["provider"] == "deepseek"
    assert set(initial["llm"]["profiles"]) == {"deepseek", "local_qwen"}
    assert initial["llm"]["profiles"]["local_qwen"]["model"]
    assert "api_key" not in json.dumps(initial).lower()
    changed = client.put("/api/settings", json={
        "llm_provider": "local_qwen", "llm_base_url": "http://127.0.0.1:18000/v1",
        "llm_model": "qwen-test-model", "mineru_service": "local_http",
        "mineru_local_base_url": "http://127.0.0.1:8093", "security": 1,
    })
    assert changed.status_code == 200, changed.text
    payload = changed.json()
    assert payload["llm"]["provider"] == "local_qwen"
    assert payload["llm"]["base_url"] == "http://127.0.0.1:18000/v1"
    assert payload["llm"]["profiles"]["deepseek"]["base_url"].startswith("https://")
    assert payload["mineru"]["service"] == "local_http"
    bad_secret = "super-secret-password-not-real"
    rejected = client.put("/api/settings", json={
        "llm_provider": "local_qwen",
        "llm_base_url": f"http://user:{bad_secret}@127.0.0.1:18000/v1",
    })
    assert rejected.status_code == 400
    assert bad_secret not in rejected.text
    assert client.put("/api/settings", json={"unknown_option": True}).status_code == 400
    assert client.put("/api/settings", json={"llm_provider": "not-a-provider"}).status_code == 400


def test_cross_site_origin_is_rejected_but_same_origin_is_allowed(web):
    client, _store = web
    body = {"llm_provider": "deepseek"}
    blocked = client.put("/api/settings", json=body, headers={"Origin": "http://evil.example"})
    assert blocked.status_code == 403
    assert "跨站" in blocked.json()["detail"]
    okay = client.put("/api/settings", json=body, headers={"Origin": "http://testserver"})
    assert okay.status_code == 200
    assert client.get("/api/settings").status_code == 200


def test_web_compare_uses_page_images_and_linked_scroll_endpoints(web):
    client, _store = web
    shell = client.get("/").text
    assert 'id="rawPdf"' in shell and 'class="pdf-preview pdf-pages"' in shell
    assert 'id="syncScroll"' in shell and "左右联动滚动" in shell
    js = client.get("/static/app.js").text
    assert "function syncScroller(" in js and "function loadRawPdfPages(" in js
    assert "localStorage.getItem('docclean.syncScroll')" in js
    css = client.get("/static/styles.css").text
    assert ".pdf-page " in css or ".pdf-page{" in css
    paths = client.get("/api/openapi.json").json()["paths"]
    assert "/api/jobs/{job_id}/records/{index}/original/pdf" in paths
    assert "/api/jobs/{job_id}/records/{index}/original/pages/{page}" in paths


def test_upload_process_preview_assets_and_batch_download(web, sample_docx, tmp_path):
    client, store = web
    draft = _upload_docx(client, sample_docx, "../../恶意路径/sample.docx")
    assert draft["errors"] == []
    assert len(draft["items"]) == 1
    item = draft["items"][0]
    assert item["original_name"] == "sample.docx"
    assert ".." not in item["original_name"] and "/" not in item["original_name"]
    assert not (tmp_path / "恶意路径").exists()
    assert (store.uploads_dir / draft["id"] / "sample.docx").is_file()
    assert "title_hint" in item and "sensitivity_hints" in item
    assert item["suffix"] == ".docx" and item["paragraphs"] > 0
    bad_approval = client.post("/api/jobs", json={
        "draft_id": draft["id"], "offline": True,
        "remote_sensitive_approved": ["not-in-draft.docx"],
    })
    assert bad_approval.status_code == 400
    job = _create_offline_job(client, draft["id"])
    job_id = job["id"]
    done = _wait_job(client, job_id)
    assert done["status"] == "completed", done.get("error")
    assert done["progress"] == 100
    # The compact fixture has a known sourcecheck limitation after Article 2 (caption/image
    # lines without sentence punctuation), so it may be review or fail.  This test only
    # asserts the Web job contract here; classification assertions belong to core QA.
    assert done["counts"]["total"] == 1 and done["counts"].get("failed", 0) == 0
    assert done["counts"]["需人工复核"] + done["counts"]["未通过"] == 1
    assert len(done["records"]) == 1 and len(done["logs"]) > 0
    assert "input_paths" not in done
    listed = client.get("/api/jobs").json()["jobs"]
    assert listed and "logs" not in listed[0]
    rec_resp = client.get(f"/api/jobs/{job_id}/records/0")
    assert rec_resp.status_code == 200
    rec = rec_resp.json()
    assert rec["category"] == "law"
    assert rec["cleaned_markdown"].startswith("标准号") is False
    assert "## 第一条" in rec["cleaned_markdown"]
    assert len(rec["keyword_lines"]) >= 1 and len(rec["findings"]) >= 5
    ids = [f["finding_id"] for f in rec["findings"]]
    assert ids == sorted(ids) and len(set(ids)) == len(ids)
    for forbidden in ("source_path", "output_dir", "audit_dir"):
        assert forbidden not in rec
    assert len(rec["images"]) == 1
    assert "source" not in rec["images"][0] and "stored" not in rec["images"][0]
    preview = client.post(f"/api/jobs/{job_id}/records/0/preview", json={"markdown": rec["cleaned_markdown"]})
    assert preview.status_code == 200
    html = preview.json()["html"]
    assert "mdline-1" in html and "<table" in html
    image_url = "/api/jobs/" + job_id + "/records/0/images/" + quote(rec["images"][0]["relative"].split("/", 1)[1])
    image_resp = client.get(image_url)
    assert image_resp.status_code == 200 and image_resp.content[:2] in (b"\xff\xd8", b"\x89P")
    assert client.get("/api/jobs/" + job_id + "/records/0/artifacts/metadata.json").status_code == 200
    assert client.get("/api/jobs/" + job_id + "/records/0/artifacts/清洗记录.md").status_code == 200
    assert client.get("/api/jobs/" + job_id + "/records/0/original").content == sample_docx.read_bytes()
    assert client.get("/api/jobs/" + job_id + "/records/0/artifacts/not-there.txt").status_code == 404
    with pytest.raises(WebError):
        store.artifact_path(job_id, 0, "../record.json")
    with pytest.raises(WebError):
        store.image_path(job_id, 0, "../images/x.jpg")
    single = client.get(f"/api/jobs/{job_id}/records/0/download")
    assert single.status_code == 200 and single.content[:2] == b"PK"
    with zipfile.ZipFile(io.BytesIO(single.content)) as archive:
        names = archive.namelist()
        assert any(name.endswith(".md") for name in names)
        assert any(name.endswith((".jpg", ".jpeg", ".png")) for name in names)
    batch = client.get(f"/api/jobs/{job_id}/download")
    assert batch.status_code == 200 and batch.content[:2] == b"PK"
    assert client.get(f"/api/jobs/{job_id}/records/4").status_code == 404


def test_edit_metadata_keywords_confirm_and_recheck_roundtrip(web, sample_docx):
    client, _store = web
    draft = _upload_docx(client, sample_docx)
    job_id = _create_offline_job(client, draft["id"])["id"]
    assert _wait_job(client, job_id)["status"] == "completed"
    rec = client.get(f"/api/jobs/{job_id}/records/0").json()
    url = f"/api/jobs/{job_id}/records/0"
    md = rec["cleaned_markdown"].rstrip() + "\n\nWeb 保存测试补记。\n"
    edited = client.put(url + "/markdown", json={"markdown": md})
    assert edited.status_code == 200, edited.text
    assert "Web 保存测试补记" in edited.json()["cleaned_markdown"]
    again = client.get(url).json()
    assert "Web 保存测试补记" in again["cleaned_markdown"]
    assert client.put(url + "/metadata", json={"values": {"不存在的字段": "x"}}).status_code == 400
    saved = client.put(url + "/metadata", json={"values": {"适用范围": "Web 回归测试适用范围"}})
    assert saved.status_code == 200, saved.text
    mrec = saved.json()
    field = next(f for f in mrec["metadata"]["fields"] if f["name"] == "适用范围")
    assert field["value"] == "Web 回归测试适用范围"
    assert field["source"] == "人工编辑" and field["confidence"] == 1.0
    assert "适用范围：Web 回归测试适用范围" in mrec["cleaned_markdown"]
    # 人工编辑值无需原文证据：不得因编辑而新增“缺少原文证据”/“无证据来源”复核项。
    assert not any("适用范围" in f["message"] and "证据" in f["message"] for f in mrec["findings"])
    old_keywords = mrec["keyword_lines"]
    bad_keywords = client.put(url + "/keywords", json={"keywords": old_keywords[:-1]})
    assert bad_keywords.status_code == 400 and "数量不一致" in bad_keywords.text
    changed_keywords = list(old_keywords)
    changed_keywords[0] = "人工主题词"
    kw = client.put(url + "/keywords", json={"keywords": changed_keywords})
    assert kw.status_code == 200, kw.text
    krec = kw.json()
    assert krec["keyword_lines"][0] == "人工主题词"
    assert "**人工主题词**" in krec["cleaned_markdown"]
    assert client.post(url + "/confirm", json={"finding_ids": []}).status_code == 400
    assert client.post(url + "/confirm", json={"finding_ids": ["F9999"]}).status_code == 400
    target = next((f for f in krec["findings"] if f["level"] == "需人工复核" and not f["manually_confirmed"]), None)
    assert target is not None
    confirmed = client.post(url + "/confirm", json={"finding_ids": [target["finding_id"]]})
    assert confirmed.status_code == 200, confirmed.text
    crec = confirmed.json()
    got = next(f for f in crec["findings"] if f["finding_id"] == target["finding_id"])
    assert got["manually_confirmed"] is True
    checked = client.post(url + "/recheck")
    assert checked.status_code == 200, checked.text
    assert checked.json()["cleaned_markdown"] == crec["cleaned_markdown"]


def test_upload_preflight_marks_sensitivity_hints_without_echoing_credentials(web):
    client, store = web
    secret = "not-a-real-password-value-42"
    text = "内部资料\n不得外传\npassword=" + secret + "\n"
    response = client.post("/api/uploads", files=[("files", ("单位内部材料.txt", text.encode("utf-8"), "text/plain"))])
    assert response.status_code == 200, response.text
    draft = response.json()
    assert len(draft["items"]) == 1
    hints = draft["items"][0]["sensitivity_hints"]
    assert hints and all(isinstance(h, str) for h in hints)
    joined = " ".join(hints)
    assert "不得外传" in joined and "凭据" in joined
    assert secret not in response.text
    bad = client.post("/api/jobs", json={"draft_id": draft["id"], "security": 1, "offline": True,
                                        "remote_sensitive_approved": ["other.txt"]})
    assert bad.status_code == 400
    assert (store.uploads_dir / draft["id"]).is_dir()

def test_original_attachment_supports_same_origin_inline_preview_only_on_request(web, sample_docx):
    client, _store = web
    shell = client.get("/")
    assert 'id="rawPdf"' in shell.text and 'id="rawPdfLink"' in shell.text
    js = client.get("/static/app.js").text
    assert "rec.suffix === '.pdf'" in js and "rawUrl + '?inline=1'" in js
    draft = _upload_docx(client, sample_docx)
    job_id = _create_offline_job(client, draft["id"])["id"]
    assert _wait_job(client, job_id)["status"] == "completed"
    base = f"/api/jobs/{job_id}/records/0/original"
    attachment = client.get(base)
    assert attachment.status_code == 200
    assert "attachment" in attachment.headers["content-disposition"]
    assert attachment.headers["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in attachment.headers["content-security-policy"]
    inline = client.get(base + "?inline=1")
    assert inline.status_code == 200 and inline.content == sample_docx.read_bytes()
    assert "inline" in inline.headers["content-disposition"]
    assert inline.headers["x-frame-options"] == "SAMEORIGIN"
    assert "content-security-policy" not in inline.headers
    assert client.get("/").headers["x-frame-options"] == "DENY"
