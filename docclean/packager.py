"""成果打包：默认直接写入单文档目录 / 知识库树状目录，ZIP 仅作显式兼容导出。"""

from __future__ import annotations

import os
import re
import shutil
import stat
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote

from .errors import PackagingError
from .naming import build_output_names
from .process_store import (
    fallback_audit_dir, remove_auxiliary_from_deliverable,
)
from .utils import safe_filename


_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(([^)\n]+)\)")
_HTML_IMAGE_RE = re.compile(
    r"<img\b[^>]*\bsrc\s*=\s*[\"']([^\"']+)[\"']", re.IGNORECASE)


def referenced_image_names(markdown: str) -> set[str]:
    """Basenames used by Markdown or raw-HTML image references in the deliverable."""
    out: set[str] = set()
    text = markdown or ""
    for pattern in (_MD_IMAGE_RE, _HTML_IMAGE_RE):
        for match in pattern.finditer(text):
            src = match.group(1).strip().split()[0].strip("<>\"'")
            if not src or src.startswith(("http://", "https://", "data:", "blob:")):
                continue
            clean = unquote(src.split("#", 1)[0].split("?", 1)[0]).replace("\\", "/")
            name = Path(clean).name
            if name:
                out.add(name)
    return out


def archive_unreferenced_images(images_dir: str | Path, markdown: str,
                                archive_dir: str | Path) -> list[str]:
    """Move unreferenced images out of the deliverable and into review material.

    MinerU often emits a screenshot of every table in addition to its HTML table.
    Those screenshots are not linked from the clean Markdown and have opaque hash
    names.  Keeping them makes the delivered images/ directory look unfinished.
    They are not destroyed: the files are moved under audit/unreferenced-images and
    the repair log records what happened, so a reviewer can still inspect them.
    """
    base = Path(images_dir)
    if not base.exists():
        return []
    referenced = referenced_image_names(markdown)
    moved: list[str] = []
    for file in sorted(base.iterdir()):
        if not file.is_file() or file.name in referenced:
            continue
        target_dir = Path(archive_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        target = target_dir / file.name
        if target.exists():
            target.unlink()
        os.replace(file, target)
        moved.append(file.name)
    return moved


def _clear_readonly(path: Path) -> None:
    """清除 Windows 只读属性；文件不存在或已可写时静默跳过。"""
    try:
        if path.exists():
            os.chmod(path, stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        pass


def _copy_overwrite(source: Path, target: Path) -> None:
    """覆盖复制文件，避免从源文件继承只读属性导致下一次重跑失败。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    _clear_readonly(target)
    try:
        shutil.copyfile(source, target)
        try:
            shutil.copystat(source, target)
        except OSError:
            pass
        os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
    except OSError as exc:
        raise PackagingError(
            f"打包失败：无法覆盖 {target}。该文件可能正被 PDF 阅读器/Word 打开，"
            "或所在目录没有写入权限。请关闭占用程序后重试。"
        ) from exc


def _write_text(path: Path, text: str) -> None:
    _clear_readonly(path)
    try:
        path.write_text(text, encoding="utf-8")
    except OSError as exc:
        raise PackagingError(
            f"打包失败：无法写入 {path}。请检查文件是否被占用或目录权限。"
        ) from exc


def _rmtree(path: Path) -> None:
    def _onerror(func, name, _exc):
        try:
            os.chmod(name, stat.S_IWRITE)
            func(name)
        except OSError:
            pass

    shutil.rmtree(path, onerror=_onerror)

KB_ROOT = "西藏检索增强知识文档"


@dataclass
class PackageResult:
    zip_path: str
    package_dir: str
    files: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # 过程资料单独保存在 audit_dir，不随成果提交，但可在界面打开。
    audit_dir: str = ""
    auxiliary_files: list[str] = field(default_factory=list)


def _write_dir_entry(zf: zipfile.ZipFile, name: str) -> None:
    if not name.endswith("/"):
        name += "/"
    info = zipfile.ZipInfo(name)
    info.external_attr = (0o40755 << 16) | 0x10
    zf.writestr(info, b"")


def write_text_file(path: str | Path, text: str) -> None:
    """覆盖写入文本文件；若旧文件只读则先清除只读位。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    _clear_readonly(target)
    try:
        target.write_text(text, encoding="utf-8", newline="\n")
    except OSError as exc:
        raise PackagingError(
            f"写入失败：无法覆盖 {target}。请关闭占用该文件的程序或检查目录权限。"
        ) from exc


def write_zip(folder: str | Path, zip_path: str | Path,
              base_rel: str | None = None) -> str:
    """把成果目录压缩为 ZIP（显式写入目录项，保证空 images 目录存在）。"""
    folder = Path(folder)
    target = Path(zip_path)
    tmp = target.with_suffix(".zip.part")
    _clear_readonly(tmp)
    rel = (base_rel or folder.name).replace("\\", "/").strip("/")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
        _write_dir_entry(zf, rel)
        _write_dir_entry(zf, f"{rel}/images")
        for path in sorted(folder.rglob("*")):
            if path.is_dir():
                continue
            zf.write(path, f"{rel}/{path.relative_to(folder).as_posix()}")
    _clear_readonly(target)
    try:
        tmp.replace(target)
    except OSError as exc:
        raise PackagingError(
            f"打包失败：无法覆盖 {target}。请关闭占用该 ZIP 的程序后重试。"
        ) from exc
    return str(target)


def package_document(*, output_dir: str | Path, base_name: str, source_path: str | Path,
                     cleaned_markdown: str, images_dir: str | Path, report_markdown: str,
                     repair_markdown: str = "", metadata_json: dict | None = None,
                     category_dir: str = "", domain: str = "", kb_tree: bool = False,
                     create_zip: bool = False,
                     extra_files: list[tuple[str, str | Path]] | None = None,
                     audit_dir: str | Path | None = None) -> PackageResult:
    """写成果文件夹（只含清洗 MD、原文件、images）和独立过程资料目录。

    ZIP（仅显式 create_zip=True 才生成）也只包含这三类成果。report_markdown、
    repair_markdown、metadata_json、extra_files 写到 audit_dir，不进成果夹。
    """
    output_root = Path(output_dir)
    output_root.mkdir(parents=True, exist_ok=True)
    source = Path(source_path)
    names = build_output_names(base_name, source.suffix or ".docx")
    if kb_tree:
        parts = [KB_ROOT, safe_filename(category_dir or "普通文档", 60),
                 safe_filename(domain or "通用", 60), safe_filename(base_name, 120)]
        folder = output_root.joinpath(*parts)
    else:
        folder = output_root / base_name
    folder.mkdir(parents=True, exist_ok=True)
    # 升级前成果文件夹内带有质检报告等辅助文件；重新处理时清掉这些已知旧文件，
    # 让成果目录回到仅三类。未知用户文件保持不动。
    remove_auxiliary_from_deliverable(
        folder, [name for name, _source in (extra_files or [])])
    audit = Path(audit_dir) if audit_dir else fallback_audit_dir(base_name, folder)
    try:
        audit.resolve().relative_to(folder.resolve())
    except ValueError:
        pass
    else:
        raise PackagingError("过程资料目录不能位于待提交的成果文件夹内，请使用独立的 audit_dir。")
    audit.mkdir(parents=True, exist_ok=True)
    images_target = folder / "images"
    if images_target.is_dir():
        _rmtree(images_target)
    images_target.mkdir(parents=True, exist_ok=True)

    warnings: list[str] = []
    files: list[str] = []
    auxiliary: list[str] = []
    md_path = folder / names["md"]
    _write_text(md_path, cleaned_markdown)
    files.append(str(md_path))

    original_target = folder / names["original"]
    if source.exists():
        if source.resolve() != original_target.resolve():
            _copy_overwrite(source, original_target)
        files.append(str(original_target))
    else:
        warnings.append(f"原始文件不存在，未能复制：{source}")

    src_images = Path(images_dir)
    if src_images.exists():
        for item in src_images.iterdir():
            if item.is_file():
                # 清洗器已经生成 Windows 安全文件名，Markdown 链接也写的是这个名字。
                # 打包时不要再次截断/规范文件名，否则长名图片的链接会与磁盘文件不一致。
                target = images_target / item.name
                if item.resolve() != target.resolve():
                    _copy_overwrite(item, target)
                files.append(str(target))

    report_path = audit / names["report"]
    _write_text(report_path, report_markdown or "# 质检报告\n\n（未生成）\n")
    auxiliary.append(str(report_path))
    if repair_markdown:
        repair_path = audit / names["repairs"]
        _write_text(repair_path, repair_markdown)
        auxiliary.append(str(repair_path))
    if metadata_json:
        import json
        meta_path = audit / "metadata.json"
        _write_text(meta_path, json.dumps(metadata_json, ensure_ascii=False, indent=2))
        auxiliary.append(str(meta_path))

    if extra_files:
        for name, source_file in extra_files:
            source_file = Path(source_file)
            if source_file.exists():
                target = audit / safe_filename(name, 120)
                if source_file.resolve() != target.resolve():
                    _copy_overwrite(source_file, target)
                auxiliary.append(str(target))

    zip_path = output_root / names["zip"]
    if create_zip:
        write_zip(folder, zip_path, folder.relative_to(output_root).as_posix())
        zip_value = str(zip_path)
    else:
        zip_value = ""
    return PackageResult(zip_path=zip_value, package_dir=str(folder), files=files,
                         warnings=warnings, audit_dir=str(audit),
                         auxiliary_files=auxiliary)


def refresh_zip(package_dir: str | Path, output_root: str | Path,
                zip_path: str | Path | None = None) -> str:
    """按现有成果目录重建 ZIP（保持空 images 目录条目）。"""
    folder = Path(package_dir)
    root = Path(output_root)
    target = Path(zip_path) if zip_path else root / f"{folder.name}.zip"
    return write_zip(folder, target, folder.relative_to(root).as_posix())


def inspect_zip(zip_path: str | Path) -> dict:
    with zipfile.ZipFile(zip_path) as zf:
        names = zf.namelist()
    has_images_dir = any(n.rstrip("/").split("/")[-1] == "images" for n in names)
    files = [n for n in names if not n.endswith("/")]
    return {
        "members": names,
        "files": files,
        "has_images_dir": has_images_dir,
        "has_md": any(n.lower().endswith(".md") for n in files),
        "has_report": any("质检报告" in n for n in files),
        "has_original": any(n.lower().endswith((".docx", ".doc", ".pdf", ".txt")) for n in files),
        "unsafe": [n for n in names if n.startswith("/") or ".." in n.split("/")],
    }
