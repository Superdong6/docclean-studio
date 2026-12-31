"""PDF page rendering for the Web linked-scroll comparison."""
from __future__ import annotations

import pytest
from PIL import Image

pytest.importorskip("pypdfium2")


def test_pdf_pages_render_to_png_and_are_cached(tmp_path):
    from docclean.web.pdf_pages import pdf_page_count, render_pdf_page

    first = Image.new("RGB", (300, 400), "white")
    second = Image.new("RGB", (300, 400), (235, 240, 250))
    pdf = tmp_path / "sample.pdf"
    first.save(pdf, "PDF", save_all=True, append_images=[second])
    assert pdf_page_count(pdf) == 2

    cache = tmp_path / "cache"
    data = render_pdf_page(pdf, 0, width=450, cache_dir=cache)
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    cached = list(cache.glob("*.png"))
    assert len(cached) == 1 and cached[0].read_bytes() == data
    # A second call reuses the cache and returns identical bytes.
    assert render_pdf_page(pdf, 0, width=450, cache_dir=cache) == data
    with pytest.raises(ValueError):
        render_pdf_page(pdf, 2, width=450)
    with pytest.raises(ValueError):
        render_pdf_page(pdf, -1, width=450)
