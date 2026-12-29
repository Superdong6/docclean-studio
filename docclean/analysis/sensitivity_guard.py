"""上传前敏感性提示：宁可在本地多审一次，也不因“默认公开”误发材料。

本模块只返回“命中类别”的短标签，不返回命中的凭据内容或整段敏感原文，
便于日志/报告留痕而不扩大泄露。它不是国家秘密鉴定程序；最终定性仍需人工。
"""

from __future__ import annotations

import html
import re
import zipfile
from pathlib import Path

from ..utils import read_text_best_effort
from .preflight import CREDENTIAL_RES

MAX_TEXT_CHARS = 120_000
# 不把孤立的“秘密/机密”作为强词（《保守国家秘密法》等标题会被误伤）。
_EXPLICIT_SECURITY_RE = re.compile(
    r"(?:密\s*级|保密等级|保密级别)\s*[:：]?\s*(绝密|机密|秘密|内部)")
_STRONG_WORDS = ("内部资料", "注意保存", "不得外传", "不予公开",
                 "仅供内部使用", "内部参考", "严禁外传", "禁止外传")
_STATEMENT_RES = (
    re.compile(r"(?:本文档|本文件|本报告|本方案|本材料)[^。\n]{0,16}?"
               r"(?:属于|为|系|定为)[^。\n]{0,8}?(?:绝密|机密|秘密|内部)"),
    re.compile(r"禁(?:止|绝)[^。\n]{0,8}?(?:外传|外发|上传|公开发布|转发)"),
    re.compile(r"未经[^。\n]{0,10}?(?:同意|批准|授权)[^。\n]{0,10}?"
               r"不得[^。\n]{0,8}?(?:外传|公开|转发|上传|外发)"),
)


def _add(hits: list[str], label: str) -> None:
    if label and label not in hits:
        hits.append(label)


def text_sensitivity_hints(text: str) -> list[str]:
    """扫描解析文本/文件名中的明确敏感提示、疑似凭据；不返回原文。"""

    if not text:
        return []
    # 正常文档的关键提示通常在前部；限制扫描体积，防止超大 OCR 文本卡顿。
    sample = str(text)[:MAX_TEXT_CHARS]
    hits: list[str] = []
    for match in _EXPLICIT_SECURITY_RE.finditer(sample):
        _add(hits, f"显式密级标注：{match.group(1)}")
    for marker in _STRONG_WORDS:
        if marker in sample:
            _add(hits, f"强敏感性标识：{marker}")
    if any(rx.search(sample) for rx in _STATEMENT_RES):
        _add(hits, "疑似保密/限制传播声明")
    if any(rx.search(sample) for rx in CREDENTIAL_RES):
        # 不回显账号、口令或密钥的值。
        _add(hits, "疑似凭据字段（只报告，不回显）")
    return hits


def _docx_text(path: Path) -> str:
    """只提取 DOCX 的正文/页眉/页脚/注释文本，不解包落盘。"""

    chunks: list[str] = []
    with zipfile.ZipFile(path) as archive:
        for info in archive.infolist():
            name = info.filename.replace("\\", "/").lower()
            if name == "word/document.xml" or (
                    name.startswith(("word/header", "word/footer")) and name.endswith(".xml")):
                pass
            elif name in ("word/footnotes.xml", "word/endnotes.xml"):
                pass
            else:
                continue
            if info.file_size > 16 * 1024 * 1024:
                continue
            xml = archive.read(info).decode("utf-8", errors="ignore")
            chunks.extend(html.unescape(t) for t in re.findall(
                r"<w:t(?:\s[^>]*)?>(.*?)</w:t>", xml, flags=re.S))
    return "\n".join(chunks)


def _pdf_text(path: Path) -> str:
    try:
        from pypdf import PdfReader
    except Exception:
        return ""
    chunks: list[str] = []
    with path.open("rb") as fh:
        reader = PdfReader(fh, strict=False)
        if getattr(reader, "is_encrypted", False):
            try:
                reader.decrypt("")
            except Exception:
                return ""
        for page in list(reader.pages)[:20]:
            try:
                chunks.append(page.extract_text() or "")
            except Exception:
                continue
            if sum(len(x) for x in chunks) >= MAX_TEXT_CHARS:
                break
    return "\n".join(chunks)


def source_sensitivity_hints(path: str | Path, original_name: str = "") -> list[str]:
    """在调用 MinerU/DeepSeek 之前检查本地原始文件，返回简短命中标签。

    无法读取的格式/解析异常不会让任务崩溃；应视为“未检出”，仍由预检/人工
    复核兜底。本检查不能识别仅存在于扫描影像中的文字（除非已有文本层）。
    """

    file_path = Path(path)
    name = original_name or file_path.name
    hits = text_sensitivity_hints(name)
    suffix = file_path.suffix.lower()
    try:
        text = ""
        if suffix == ".docx":
            text = _docx_text(file_path)
        elif suffix == ".pdf":
            text = _pdf_text(file_path)
        elif suffix in (".txt", ".md", ".markdown"):
            text, _encoding = read_text_best_effort(file_path)
        for label in text_sensitivity_hints(text):
            _add(hits, label)
    except Exception:
        # 预检仍会报告可打开性；这里绝不能因辅助提示阻断整个任务。
        pass
    return hits
