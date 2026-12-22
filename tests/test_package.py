from __future__ import annotations

from pathlib import Path

from docclean.packager import inspect_zip, package_document


def test_package_layout(tmp_path: Path, sample_docx: Path):
    audit = tmp_path / "audit"
    pkg = package_document(
        output_dir=tmp_path / "out", base_name="TD112-1-20170701-中华人民共和国测绘法",
        source_path=sample_docx, cleaned_markdown="# 中华人民共和国测绘法\n\n正文。\n",
        images_dir=tmp_path / "images", report_markdown="# 质检报告\n\n通过\n",
        repair_markdown="# 清洗记录\n", audit_dir=audit)
    folder = Path(pkg.package_dir)
    assert (folder / "TD112-1-20170701-中华人民共和国测绘法.md").exists()
    assert (folder / "TD112-1-20170701-中华人民共和国测绘法.docx").exists()
    assert (folder / "images").is_dir()
    assert pkg.zip_path == ""
    assert not list((tmp_path / "out").glob("*.zip"))
    assert {p.name for p in folder.iterdir()} == {
        "TD112-1-20170701-中华人民共和国测绘法.md",
        "TD112-1-20170701-中华人民共和国测绘法.docx", "images"}
    for filename in ("质检报告.md", "清洗记录.md"):
        assert (audit / filename).is_file()
        assert not (folder / filename).exists()
    assert pkg.audit_dir == str(audit)
    assert len(pkg.auxiliary_files) == 2
    assert all(str(audit) in path for path in pkg.auxiliary_files)
    assert not any("质检报告" in path for path in pkg.files)
    original = next(p for p in folder.iterdir() if p.suffix == ".docx")
    assert original.read_bytes() == sample_docx.read_bytes()


def test_explicit_zip_export_remains_available(tmp_path: Path, sample_docx: Path):
    audit = tmp_path / "audit"
    pkg = package_document(
        output_dir=tmp_path / "out", base_name="TD112-1-20170701-显式导出",
        source_path=sample_docx, cleaned_markdown="# 标题\n\n正文。\n",
        images_dir=tmp_path / "images", report_markdown="# 质检报告\n\n通过\n",
        create_zip=True, audit_dir=audit)
    info = inspect_zip(pkg.zip_path)
    assert info["has_md"] and info["has_original"] and not info["has_report"]
    assert info["has_images_dir"]
    assert (audit / "质检报告.md").is_file()

def test_repackage_overwrites_readonly_original(tmp_path: Path, sample_docx: Path):
    import os
    import shutil
    import stat

    source = tmp_path / "readonly-source.docx"
    shutil.copy2(sample_docx, source)
    os.chmod(source, stat.S_IREAD)  # 微信接收的 PDF/文档常见为只读
    kwargs = dict(
        output_dir=tmp_path / "out", base_name="TD112-1-20170701-只读覆盖",
        source_path=source, cleaned_markdown="# 标题\n\n正文。\n",
        images_dir=tmp_path / "images", report_markdown="# 质检报告\n\n通过\n",
        audit_dir=tmp_path / "audit")
    first = package_document(**kwargs)
    target = Path(first.package_dir) / "TD112-1-20170701-只读覆盖.docx"
    assert target.stat().st_mode & stat.S_IWRITE, "第一次打包就不能继承源文件只读属性"
    os.chmod(target, stat.S_IREAD)  # 模拟旧版本 copy2 留下的只读成果
    second = package_document(**kwargs)
    assert Path(second.package_dir) == Path(first.package_dir)
    assert target.exists()
    assert target.stat().st_mode & stat.S_IWRITE, "重跑后成果中的原始文件必须可写"


def test_repackage_removes_stale_images(tmp_path: Path, sample_docx: Path):
    images = tmp_path / "images"
    images.mkdir()
    (images / "old.png").write_bytes(b"stale")
    kwargs = dict(
        output_dir=tmp_path / "out", base_name="TD112-1-20170701-测试",
        source_path=sample_docx, cleaned_markdown="# 标题\n\n正文。\n",
        images_dir=images, report_markdown="# 质检报告\n\n通过\n",
        audit_dir=tmp_path / "audit")
    first = package_document(**kwargs)
    assert (Path(first.package_dir) / "images" / "old.png").exists()
    (images / "old.png").unlink()
    (images / "new.jpg").write_bytes(b"new")
    second = package_document(**kwargs)
    names = sorted(p.name for p in (Path(second.package_dir) / "images").iterdir())
    assert names == ["new.jpg"]
    assert not (Path(second.package_dir) / "images" / "old.png").exists()
    assert second.zip_path == ""
