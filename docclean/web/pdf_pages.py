"""Server-side PDF page rendering for the Web linked-scroll viewer.

pypdfium2 (BSD/Apache-2.0 PDFium binding) is imported lazily so desktop/no-Web
installations and DOCX-only tests do not need it.  Rendered pages are cached
inside the job's audit area; the browser can then scroll images without any
plugin, cross-origin iframe or internet connection.
"""
from __future__ import annotations

import hashlib
import io
import threading
from pathlib import Path


# PDFium is not thread-safe by default; concurrent page requests must not corrupt
# its global state.  All render/close operations are serialized here.  Page image
# generation is fast enough that a single queue is fine for a local team server.
_PDFIUM_LOCK = threading.Lock()


def pdf_page_count(pdf_path: str | Path) -> int:
    """Return the number of pages using the already-required pypdf package."""
    from pypdf import PdfReader
    reader = PdfReader(str(pdf_path))
    return len(reader.pages)


def pdf_page_sizes(pdf_path: str | Path) -> list[list[float]]:
    """Page boxes in PDF points, swapped for rotation, for stable lazy-load layout."""
    from pypdf import PdfReader
    reader = PdfReader(str(pdf_path))
    sizes: list[list[float]] = []
    for page in reader.pages:
        box = page.mediabox
        width, height = float(box.width), float(box.height)
        try:
            rotation = int(page.rotation or 0)
        except Exception:
            rotation = 0
        if rotation % 180:
            width, height = height, width
        sizes.append([round(width, 2), round(height, 2)])
    return sizes


def _cache_file(cache_dir: Path, pdf_path: Path, page_index: int, width: int) -> Path:
    stat = pdf_path.stat()
    key = hashlib.sha1(
        f"{pdf_path.resolve()}|{stat.st_size}|{stat.st_mtime_ns}|{page_index}|{width}"
        .encode("utf-8", "surrogatepass")
    ).hexdigest()[:24]
    return cache_dir / f"{key}.png"


def render_pdf_page(pdf_path: str | Path, page_index: int, *, width: int = 1100,
                    cache_dir: str | Path | None = None) -> bytes:
    """Render one zero-based PDF page as PNG bytes.

    The page is rendered at roughly the requested pixel width.  No text or
    document content is extracted by this module; it only produces a preview
    image of the original page for visual comparison.
    """
    path = Path(pdf_path)
    if page_index < 0:
        raise ValueError("page index must be zero-based and non-negative")
    cache = Path(cache_dir) if cache_dir else None
    cache_target = None
    if cache is not None:
        cache.mkdir(parents=True, exist_ok=True)
        cache_target = _cache_file(cache, path, page_index, width)
        if cache_target.is_file():
            return cache_target.read_bytes()
    import pypdfium2 as pdfium
    # Serialize global PDFium access.  Without this lock, parallel page requests
    # from lazy-loading a 63-page PDF can produce PdfiumError for all later pages.
    with _PDFIUM_LOCK:
        document = pdfium.PdfDocument(str(path))
        try:
            if page_index >= len(document):
                raise ValueError(f"page {page_index + 1} is outside PDF")
            page = document[page_index]
            page_width = float(page.get_width()) or 1.0
            # Keep rendering bounded even if a caller passes a huge width.
            scale = max(0.25, min(float(width) / page_width, 3.5))
            bitmap = page.render(scale=scale)
            try:
                image = bitmap.to_pil()
                buffer = io.BytesIO()
                image.save(buffer, format="PNG", optimize=True)
                data = buffer.getvalue()
            finally:
                close = getattr(bitmap, "close", None)
                if callable(close):
                    close()
        finally:
            document.close()
    if cache_target is not None:
        tmp = cache_target.with_suffix(".png.part")
        tmp.write_bytes(data)
        tmp.replace(cache_target)
    return data
