"""FastAPI application for DocClean Studio local Web workbench.

The Web layer is a thin transport adapter over docclean.web.store.WebStore and
the same core BatchRunner / Cleaner / Validator / rework functions used by the
desktop program.  It contains no document cleaning rules.
"""
from __future__ import annotations

import mimetypes
import os
import shutil
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import Body, FastAPI, File, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..config.defaults import APP_VERSION
from .preview import render_preview_markdown
from .pdf_pages import pdf_page_count, pdf_page_sizes, render_pdf_page
from .store import WebError, WebStore, sanitize_upload_name

STATIC_DIR = Path(__file__).resolve().parent / "static"
INDEX_HTML = STATIC_DIR / "index.html"
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_CSP = ("default-src 'self'; img-src 'self' data: blob:; "
        "style-src 'self' 'unsafe-inline'; script-src 'self'; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")


def _origin_host(value: str) -> str:
    try:
        return urlsplit(value).netloc.lower()
    except ValueError:
        return ""


def _new_upload_name(folder: Path, name: str) -> str:
    target = folder / name
    if not target.exists():
        return name
    p = Path(name)
    for i in range(2, 10000):
        candidate = p.with_name(f"{p.stem} ({i}){p.suffix}").name
        if not (folder / candidate).exists():
            return candidate
    raise WebError(409, "同名上传文件过多")


def _preview(snippet: str) -> str:
    return " ".join(str(snippet or "").split())[:120]


def create_app(store: WebStore | None = None) -> FastAPI:
    """Create the API + static Single Page App for one data root."""
    data_store = store or WebStore()

    @asynccontextmanager
    async def lifespan(_app):
        try:
            yield
        finally:
            try:
                data_store.shutdown()
            except Exception:
                pass

    app = FastAPI(title="DocClean Studio Web", version=APP_VERSION,
                  docs_url=None, redoc_url=None, openapi_url="/api/openapi.json",
                  lifespan=lifespan)
    app.state.store = data_store

    @app.middleware("http")
    async def security_and_origin(request: Request, call_next):
        # Same-origin boundary: browsers send Origin for cross-origin unsafe
        # requests.  Reverse proxies should preserve Host, or the request is
        # intentionally rejected rather than becoming CSRF-able.
        if request.method not in _SAFE_METHODS:
            origin = request.headers.get("origin")
            if origin is not None and _origin_host(origin) != (request.headers.get("host") or "").lower():
                return JSONResponse(status_code=403, content={"detail": "拒绝跨站请求：Origin 与当前站点不一致"})
            if request.headers.get("sec-fetch-site", "").lower() == "cross-site":
                return JSONResponse(status_code=403, content={"detail": "拒绝跨站请求"})
        is_upload = request.url.path == "/api/uploads"
        if not is_upload:
            try:
                size = int(request.headers.get("content-length") or "0")
            except ValueError:
                size = 0
            if size > 16 * 1024 * 1024:
                return JSONResponse(status_code=413, content={"detail": "请求体过大（非上传接口上限 16 MB）"})
        response = await call_next(request)
        # The PDF preview iframe is same-origin.  Only this one read-only
        # inline response relaxes frame-ancestors/XFO so the browser's PDF
        # viewer can load; the app shell and all API responses stay DENY.
        inline_pdf = (request.method in {"GET", "HEAD"}
                      and request.url.path.endswith("/original")
                      and request.query_params.get("inline") == "1")
        if not inline_pdf:
            response.headers.setdefault("Content-Security-Policy", _CSP)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "SAMEORIGIN" if inline_pdf else "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    @app.exception_handler(WebError)
    async def _web_error(_request: Request, exc: WebError):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request: Request, exc: RequestValidationError):
        details = []
        for error in exc.errors()[:5]:
            loc = ".".join(str(x) for x in error.get("loc", []) if x != "body")
            details.append((loc + "：" if loc else "") + str(error.get("msg", "参数无效")))
        return JSONResponse(status_code=422, content={"detail": "参数无效：" + "；".join(details)})

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_request: Request, exc: StarletteHTTPException):
        detail = exc.detail if isinstance(exc.detail, str) else "请求失败"
        return JSONResponse(status_code=exc.status_code, content={"detail": detail})

    # --------------------------------------------------------------- status/meta
    @app.get("/api/health")
    def health(request: Request):
        return {"ok": True, "name": "DocClean Studio Web", "version": APP_VERSION,
                "data_root": str(request.app.state.store.root)}

    @app.get("/api/settings")
    def settings_payload(request: Request):
        return request.app.state.store.settings_payload()

    @app.post("/api/settings")
    @app.put("/api/settings")
    def settings_update(request: Request, payload: dict = Body(...)):
        return request.app.state.store.update_settings(payload)

    @app.post("/api/settings/test-llm")
    def settings_test_llm(request: Request):
        return request.app.state.store.test_llm_connection()

    # --------------------------------------------------------------- uploads/draft
    @app.post("/api/uploads")
    async def upload_files(request: Request, files: list[UploadFile] = File(...)):
        store: WebStore = request.app.state.store
        max_mb = max(1, int(os.environ.get("DOCCLEAN_WEB_MAX_UPLOAD_MB", "512") or 512))
        limit = max_mb * 1024 * 1024
        draft_id = store.new_draft_id()
        folder = store.draft_upload_dir(draft_id)
        folder.mkdir(parents=True, exist_ok=True)
        total = 0
        saved: list[str] = []
        try:
            for upload in files:
                raw_name = upload.filename or ""
                name = sanitize_upload_name(raw_name)
                if not name:
                    await upload.close()
                    continue
                name = _new_upload_name(folder, name)
                target = folder / name
                with open(target, "wb") as fh:
                    while True:
                        chunk = await upload.read(1024 * 1024)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > limit:
                            raise WebError(413, f"上传总大小超过限制（{max_mb} MB）")
                        fh.write(chunk)
                await upload.close()
                saved.append(name)
            if not saved:
                raise WebError(400, "没有收到有效的上传文件")
            draft = store.finalize_draft(draft_id)
            return draft
        except WebError:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        except OSError as exc:
            shutil.rmtree(folder, ignore_errors=True)
            raise WebError(500, f"保存上传文件失败：{exc}") from exc

    @app.get("/api/drafts/{draft_id}")
    def draft_get(draft_id: str, request: Request):
        return request.app.state.store.get_draft(draft_id)

    # --------------------------------------------------------------- jobs
    @app.get("/api/jobs")
    def jobs_list(request: Request):
        return {"jobs": request.app.state.store.list_jobs()}

    @app.post("/api/jobs")
    def jobs_create(request: Request, payload: dict = Body(...)):
        return request.app.state.store.create_job(payload)

    @app.get("/api/jobs/{job_id}")
    def job_get(job_id: str, request: Request):
        return request.app.state.store.get_job(job_id)

    @app.post("/api/jobs/{job_id}/cancel")
    def job_cancel(job_id: str, request: Request):
        return request.app.state.store.cancel_job(job_id)

    # --------------------------------------------------------------- records/read/preview
    @app.get("/api/jobs/{job_id}/records/{index}")
    def record_get(job_id: str, index: int, request: Request):
        return request.app.state.store.get_record(job_id, index)

    @app.post("/api/jobs/{job_id}/records/{index}/preview")
    def record_preview(job_id: str, index: int, request: Request, payload: dict = Body(default={})):
        store: WebStore = request.app.state.store
        if isinstance(payload, dict) and isinstance(payload.get("markdown"), str):
            md = payload["markdown"]
        else:
            md = store.get_record(job_id, index).get("cleaned_markdown", "")
        prefix = f"/api/jobs/{job_id}/records/{index}/images"
        html = render_preview_markdown(md, image_url_prefix=prefix)
        return {"html": html}

    # --------------------------------------------------------------- record edits
    @app.put("/api/jobs/{job_id}/records/{index}/markdown")
    def record_markdown(job_id: str, index: int, request: Request, payload: dict = Body(...)):
        return request.app.state.store.update_markdown(job_id, index, str(payload.get("markdown", "")))

    @app.put("/api/jobs/{job_id}/records/{index}/metadata")
    def record_metadata(job_id: str, index: int, request: Request, payload: dict = Body(...)):
        values = payload.get("values") if isinstance(payload.get("values"), dict) else payload
        return request.app.state.store.update_metadata(job_id, index, values)

    @app.put("/api/jobs/{job_id}/records/{index}/keywords")
    def record_keywords(job_id: str, index: int, request: Request, payload: dict = Body(...)):
        return request.app.state.store.update_keywords(job_id, index, payload.get("keywords", []))

    @app.post("/api/jobs/{job_id}/records/{index}/confirm")
    def record_confirm(job_id: str, index: int, request: Request, payload: dict = Body(...)):
        return request.app.state.store.confirm_record_findings(job_id, index, payload.get("finding_ids", []))

    @app.post("/api/jobs/{job_id}/records/{index}/recheck")
    def record_recheck(job_id: str, index: int, request: Request):
        return request.app.state.store.recheck_record(job_id, index)

    # --------------------------------------------------------------- files/downloads
    @app.get("/api/jobs/{job_id}/records/{index}/images/{name}")
    def record_image(job_id: str, index: int, name: str, request: Request):
        path = request.app.state.store.image_path(job_id, index, name)
        return FileResponse(path, headers={"Cache-Control": "no-cache"})

    @app.get("/api/jobs/{job_id}/records/{index}/artifacts/{name}")
    def record_artifact(job_id: str, index: int, name: str, request: Request):
        path = request.app.state.store.artifact_path(job_id, index, name)
        return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0] or "text/plain",
                            headers={"Cache-Control": "no-store"})

    @app.get("/api/jobs/{job_id}/records/{index}/original")
    def record_original(job_id: str, index: int, request: Request):
        path = request.app.state.store.original_path(job_id, index)
        inline = request.query_params.get("inline") == "1"
        media_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        return FileResponse(
            path, filename=path.name, media_type=media_type,
            content_disposition_type="inline" if inline else "attachment",
        )

    @app.get("/api/jobs/{job_id}/records/{index}/original/pdf")
    def record_original_pdf_meta(job_id: str, index: int, request: Request):
        path = request.app.state.store.original_path(job_id, index)
        if path.suffix.lower() != ".pdf":
            raise WebError(404, "该记录不是 PDF")
        try:
            return {"pages": pdf_page_count(path), "sizes": pdf_page_sizes(path)}
        except Exception as exc:
            raise WebError(422, f"PDF 页数读取失败：{type(exc).__name__}") from exc

    @app.get("/api/jobs/{job_id}/records/{index}/original/pages/{page}")
    def record_original_pdf_page(job_id: str, index: int, page: int, request: Request,
                                width: int = 1100):
        """Render one original PDF page as PNG for plugin-free linked scrolling."""
        if page < 1:
            raise WebError(400, "PDF 页码必须从 1 开始")
        store: WebStore = request.app.state.store
        path = store.original_path(job_id, index)
        if path.suffix.lower() != ".pdf":
            raise WebError(404, "该记录不是 PDF")
        safe_width = max(320, min(int(width or 1100), 2200))
        try:
            data = render_pdf_page(
                path, page - 1, width=safe_width,
                cache_dir=store.pdf_page_cache_dir(job_id, index))
        except ValueError as exc:
            raise WebError(404, f"PDF 页不存在：第 {page} 页") from exc
        except Exception as exc:
            # Missing pypdfium2 or a malformed original must not crash the job API.
            raise WebError(422, f"原始 PDF 页渲染失败：{type(exc).__name__}") from exc
        return Response(content=data, media_type="image/png",
                        headers={"Cache-Control": "no-store"})

    @app.get("/api/jobs/{job_id}/records/{index}/download")
    def record_download(job_id: str, index: int, request: Request):
        store: WebStore = request.app.state.store
        path = store.record_zip_path(job_id, index)
        rec = store.get_record(job_id, index)
        return FileResponse(path, filename=(rec.get("base_name") or "docclean-record") + ".zip")

    @app.get("/api/jobs/{job_id}/download")
    def job_download(job_id: str, request: Request):
        path = request.app.state.store.job_zip_path(job_id)
        return FileResponse(path, filename=f"DocCleanStudio-{job_id}.zip")

    # --------------------------------------------------------------- static
    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def index():
        if not INDEX_HTML.is_file():
            return JSONResponse(status_code=503, content={"detail": "Web 前端静态文件缺失"})
        return FileResponse(INDEX_HTML, media_type="text/html; charset=utf-8",
                            headers={"Cache-Control": "no-cache"})

    @app.get("/favicon.ico")
    def favicon():
        return Response(status_code=204)

    return app


def app_factory() -> FastAPI:
    """Uvicorn factory used by docclean.web.__main__."""
    return create_app()
