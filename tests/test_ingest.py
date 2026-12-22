from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from docclean.errors import ImportErrorDC, UnsafeArchiveError
from docclean.ingest import collect_inputs, safe_extract_zip


def test_collect_docx_and_duplicate(tmp_path: Path, sample_docx: Path):
    items = collect_inputs([str(sample_docx)], tmp_path / "work")
    assert len(items) == 1
    assert items[0].probe.openable
    assert items[0].probe.suffix == ".docx"
    data = sample_docx.read_bytes()
    second = tmp_path / "copy.docx"
    second.write_bytes(data)
    items = collect_inputs([str(sample_docx), str(second)], tmp_path / "work2")
    assert len(items) == 2
    assert items[1].duplicate_of, "相同哈希应标记为重复"


def test_zip_slip_is_blocked(tmp_path: Path, sample_docx: Path):
    from tests.conftest import make_zip
    archive = make_zip(tmp_path / "evil.zip", {
        "ok/sample.docx": sample_docx.read_bytes(),
        "../escape.txt": b"evil",
        "/abs/path.txt": b"evil",
    })
    dest = tmp_path / "unzip"
    items = safe_extract_zip(archive, dest)
    names = [Path(i.path).name for i in items]
    assert "sample.docx" in names
    assert not (tmp_path / "escape.txt").exists()
    assert not Path("/abs/path.txt").exists()


def test_zip_bomb_ratio_rejected(tmp_path: Path):
    bomb = tmp_path / "bomb.zip"
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.txt", b"0" * (20 * 1024 * 1024))
    with pytest.raises(UnsafeArchiveError):
        safe_extract_zip(bomb, tmp_path / "bomb_out")


def test_corrupt_docx_reported(tmp_path: Path):
    bad = tmp_path / "bad.docx"
    bad.write_bytes(b"not a zip file")
    with pytest.raises(ImportErrorDC):
        collect_inputs([str(bad)], tmp_path / "work")
