"""导入：安全解压、文件探测、去重。"""

from __future__ import annotations

import os
import re
import shutil
import stat
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from .errors import DocumentOpenError, ImportErrorDC, UnsafeArchiveError
from .utils import looks_binary, read_text_best_effort, sha256_file

DOC_SUFFIXES = {".doc", ".docx", ".pdf", ".txt", ".md", ".rtf"}
MAX_MEMBERS = 3000
MAX_TOTAL_UNCOMPRESSED = 1024 * 1024 * 1024          # 1 GiB
MAX_SINGLE_UNCOMPRESSED = 256 * 1024 * 1024           # 256 MiB
MAX_RATIO = 120                                       # 压缩比上限，防压缩炸弹
MAX_DEPTH = 1


@dataclass
class ExtractedItem:
    path: str
    original_name: str
    archive_member: str = ""
    archive_path: str = ""
    warnings: list[str] = field(default_factory=list)


def _normalize_member(name: str) -> str:
    return name.replace("\\", "/")


def _is_unsafe_member(name: str) -> str | None:
    """返回不安全原因；安全时返回 None。"""

    normalized = _normalize_member(name)
    if not normalized or normalized in (".", ".."):
        return "空的成员名"
    if "\x00" in normalized:
        return "成员名包含空字符"
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        return "绝对路径"
    parts = PurePosixPath(normalized).parts
    if any(part == ".." for part in parts):
        return "路径穿越（..）"
    return None


def safe_extract_zip(zip_path: str | Path, dest_dir: str | Path, *,
                     max_total: int = MAX_TOTAL_UNCOMPRESSED,
                     max_single: int = MAX_SINGLE_UNCOMPRESSED,
                     max_members: int = MAX_MEMBERS,
                     max_ratio: int = MAX_RATIO,
                     depth: int = 0,
                     report: list[str] | None = None) -> list[ExtractedItem]:
    """安全解压 ZIP：跳过路径穿越/符号链接成员，拒绝加密包与压缩炸弹。

    跳过的不安全成员写入 report（供界面与日志展示），不影响其余文件。
    """

    zip_path = Path(zip_path)
    dest = Path(dest_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    results: list[ExtractedItem] = []
    try:
        zf = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ImportErrorDC(f"ZIP 无法打开：{zip_path.name}", detail=str(exc))

    with zf:
        infos = zf.infolist()
        if len(infos) > max_members:
            raise UnsafeArchiveError(
                f"ZIP 成员过多（{len(infos)} > {max_members}），已中止解压")
        total = 0
        for info in infos:
            name = info.filename
            if info.is_dir():
                continue
            reason = _is_unsafe_member(name)
            if reason:
                msg = f"已跳过不安全路径（{reason}）：{name}"
                if report is not None:
                    report.append(msg)
                continue
            mode = (info.external_attr >> 16) & 0o170000
            if mode == stat.S_IFLNK:
                msg = f"已跳过符号链接：{name}"
                if report is not None:
                    report.append(msg)
                continue
            if info.flag_bits & 0x1:
                raise UnsafeArchiveError(f"ZIP 为加密压缩包，无法自动处理：{name}")
            if info.file_size > max_single:
                raise UnsafeArchiveError(
                    f"ZIP 内文件过大（{info.file_size} 字节）：{name}")
            total += info.file_size
            if total > max_total:
                raise UnsafeArchiveError("ZIP 解压总量超过限制，疑似压缩炸弹")
            compressed = max(info.compress_size, 1)
            if info.file_size > 1024 * 1024 and info.file_size / compressed > max_ratio:
                raise UnsafeArchiveError(
                    f"ZIP 压缩比异常（{info.file_size // compressed}:1），疑似压缩炸弹：{name}")

            target = (dest / _normalize_member(name)).resolve()
            if dest not in target.parents and target != dest:
                raise UnsafeArchiveError(f"ZIP 路径越界：{name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out, length=1 << 20)
            suffix = target.suffix.lower()
            warnings: list[str] = []
            if suffix == ".zip":
                if depth >= MAX_DEPTH:
                    warnings.append("嵌套 ZIP 超过层数限制，已跳过解压")
                else:
                    try:
                        nested = safe_extract_zip(
                            target, target.parent / (target.stem + "_unzipped"),
                            max_total=max_total, max_single=max_single,
                            max_members=max_members, max_ratio=max_ratio,
                            depth=depth + 1, report=report)
                        for item in nested:
                            item.archive_path = str(zip_path)
                            item.archive_member = f"{name}!{item.archive_member}"
                            results.append(item)
                    except ImportErrorDC as exc:
                        warnings.append(f"嵌套 ZIP 解压失败：{exc.message}")
                target.unlink(missing_ok=True)
                continue
            results.append(ExtractedItem(
                path=str(target), original_name=PurePosixPath(name).name,
                archive_member=name, archive_path=str(zip_path), warnings=warnings))
    return results


@dataclass
class FileProbe:
    path: str
    suffix: str
    size: int
    sha256: str
    openable: bool = False
    error: str = ""
    pages: int = 0
    encrypted: bool = False
    text_sample: str = ""
    paragraph_count: int = 0
    image_count: int = 0
    title_hint: str = ""
    encoding: str = ""
    warnings: list[str] = field(default_factory=list)

    @property
    def format_label(self) -> str:
        return {".docx": "Word 文档", ".doc": "Word 97-2003 文档", ".pdf": "PDF 文档",
                ".txt": "纯文本", ".md": "Markdown", ".rtf": "RTF"}.get(
                    self.suffix, self.suffix.upper() or "未知")


def _probe_pdf(path: Path, probe: FileProbe) -> None:
    try:
        from pypdf import PdfReader
    except Exception:
        probe.openable = True
        probe.warnings.append("未安装 pypdf，无法预检 PDF 页数")
        return
    try:
        reader = PdfReader(str(path), strict=False)
        probe.encrypted = bool(reader.is_encrypted)
        if probe.encrypted:
            try:
                if reader.decrypt("") == 0:
                    probe.error = "PDF 已加密，需要密码"
                    return
                probe.warnings.append("PDF 空白口译成功，建议确认访问权限")
            except Exception:
                probe.error = "PDF 已加密，需要密码"
                return
        probe.pages = len(reader.pages)
        text_parts = []
        for page in reader.pages[:3]:
            try:
                text_parts.append(page.extract_text() or "")
            except Exception:
                continue
        probe.text_sample = "\n".join(text_parts)[:4000]
        meta = reader.metadata or {}
        probe.title_hint = str(getattr(meta, "title", "") or "").strip() if meta else ""
        probe.openable = True
        if probe.pages == 0:
            probe.error = "PDF 页数为 0，文件可能不完整"
        elif len(probe.text_sample.strip()) < 20:
            probe.warnings.append("PDF 前 3 页几乎无文本层，可能是扫描件，需 OCR")
    except Exception as exc:  # noqa: BLE001 - 预检不抛出，转为错误信息
        probe.error = f"PDF 打开失败：{exc}"


def _probe_docx(path: Path, probe: FileProbe) -> None:
    try:
        import docx
        document = docx.Document(str(path))
    except Exception as exc:  # noqa: BLE001
        probe.error = f"DOCX 打开失败：{exc}"
        return
    probe.openable = True
    probe.paragraph_count = len(document.paragraphs)
    probe.image_count = len(document.inline_shapes)
    try:
        cp = document.core_properties
        probe.title_hint = (cp.title or "").strip()
    except Exception:
        probe.title_hint = ""
    texts = [p.text.strip() for p in document.paragraphs if p.text.strip()]
    probe.text_sample = "\n".join(texts[:60])[:4000]
    if probe.paragraph_count == 0 and probe.image_count == 0:
        probe.warnings.append("DOCX 中没有段落和图片，可能为空文档")


def _probe_doc(path: Path, probe: FileProbe) -> None:
    with open(path, "rb") as fh:
        head = fh.read(8)
    if head.startswith(b"\xd0\xcf\x11\xe0"):
        probe.openable = True
        probe.warnings.append("旧版 .doc 需先转换为 .docx，或经 MinerU/本机 Office 处理")
        probe.text_sample = ""
    else:
        probe.error = "不是有效的 Word 97-2003 文件"


def _probe_text(path: Path, probe: FileProbe) -> None:
    if looks_binary(path):
        probe.error = "文本文件包含二进制内容，可能已损坏或扩展名不符"
        return
    try:
        text, enc = read_text_best_effort(path)
    except OSError as exc:
        probe.error = f"读取失败：{exc}"
        return
    probe.encoding = enc
    probe.openable = True
    probe.text_sample = text[:4000]
    if not text.strip():
        probe.warnings.append("文本文件为空")


def probe_file(path: str | Path) -> FileProbe:
    path = Path(path)
    if not path.exists():
        raise DocumentOpenError(f"文件不存在：{path}")
    if not path.is_file():
        raise DocumentOpenError(f"不是文件：{path}")
    suffix = path.suffix.lower()
    probe = FileProbe(path=str(path), suffix=suffix, size=path.stat().st_size,
                      sha256=sha256_file(path))
    if probe.size == 0:
        probe.error = "文件大小为 0，可能下载或复制不完整"
        return probe
    if suffix == ".pdf":
        _probe_pdf(path, probe)
    elif suffix == ".docx":
        _probe_docx(path, probe)
    elif suffix == ".doc":
        _probe_doc(path, probe)
    elif suffix in (".txt", ".md"):
        _probe_text(path, probe)
    elif suffix == ".rtf":
        probe.openable = True
        probe.warnings.append("RTF 暂不支持本地解析，请另存为 DOCX 或使用 MinerU")
    else:
        probe.error = f"不支持的文件类型：{suffix or '无扩展名'}"
    return probe


@dataclass
class CollectedInput:
    path: str
    original_name: str
    archive_member: str = ""
    archive_path: str = ""
    probe: FileProbe | None = None
    duplicate_of: str = ""
    warnings: list[str] = field(default_factory=list)


def collect_inputs(inputs: list[str], workdir: str | Path,
                   errors_out: list[str] | None = None) -> list[CollectedInput]:
    """展开目录/ZIP/单文件，做安全解压与探测。

    errors_out 收集无法处理的文件/不安全成员，供界面提示；全部失败时抛错。
    """

    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    collected: list[CollectedInput] = []
    seen_hash: dict[str, str] = {}
    errors: list[str] = []

    def add_file(path: Path, original_name: str = "", archive_member: str = "",
                 archive_path: str = "") -> None:
        if path.suffix.lower() not in DOC_SUFFIXES:
            return
        try:
            probe = probe_file(path)
        except DocumentOpenError as exc:
            errors.append(f"{original_name or path.name}：{exc.message}")
            return
        if probe.error:
            errors.append(f"{original_name or path.name}：{probe.error}")
            return
        dup = ""
        if probe.sha256 in seen_hash:
            dup = seen_hash[probe.sha256]
        else:
            seen_hash[probe.sha256] = original_name or path.name
        collected.append(CollectedInput(
            path=str(path), original_name=original_name or path.name,
            archive_member=archive_member, archive_path=archive_path,
            probe=probe, duplicate_of=dup))

    for raw in inputs:
        path = Path(raw)
        if path.is_dir():
            for child in sorted(path.rglob("*")):
                if child.is_file():
                    add_file(child)
        elif path.suffix.lower() == ".zip":
            extract_dir = workdir / f"unzip_{path.stem}"
            archive_warnings: list[str] = []
            try:
                items = safe_extract_zip(path, extract_dir, report=archive_warnings)
            except ImportErrorDC as exc:
                errors.append(f"{path.name}: {exc.message}")
                continue
            errors.extend(archive_warnings)
            for item in items:
                add_file(Path(item.path), original_name=item.original_name,
                         archive_member=item.archive_member,
                         archive_path=item.archive_path)
        elif path.is_file():
            add_file(path)
        else:
            errors.append(f"输入不存在：{raw}")

    if errors_out is not None:
        errors_out.extend(errors)
    if errors and not collected:
        raise ImportErrorDC("\n".join(errors[:8]))
    return collected
