"""PDF 封面文字与标准封面字段提取（本地，不联网）。

MinerU 对标准封面常把“天津市地方标准”拆成多行，并可能漏掉落款发布单位；
PDF 本身若有文本层，pypdf 能更完整地读到封面。这里只做字段候选，
最终仍由 extract_metadata 统一记录证据与置信度；读不到就留空。
"""

from __future__ import annotations

import re
from pathlib import Path

from ..utils import count_cjk

STANDARD_NO_RE = re.compile(
    r"\b((?:GB(?:/T)?|DB\d*(?:/T)?|CH(?:/T)?|JGJ|CJJ|SL|HJ|NY|LY|QX|DZ|TD|GBZ)"
    r"\s*\d{2,6}(?:[.\-]\d{1,4})*\s*[-—]\s*\d{2,4})\b")
COVER_DATE_RE = re.compile(
    r"(\d{4})\s*[-—/.]\s*(\d{1,2})\s*[-—/.]\s*(\d{1,2})")
ISSUE_DATE_RE = re.compile(
    rf"{COVER_DATE_RE.pattern}\s*(?:发布|印发|颁布)")
IMPL_DATE_RE = re.compile(
    rf"{COVER_DATE_RE.pattern}\s*(?:实施|施行)")
PUBLISHER_RE = re.compile(
    r"([\u4e00-\u9fff（）()·]{4,40}(?:人民政府|部|委员会|委|局|厅|办公室|中心|院|所))"
    r"\s*发?\s*布\s*$")
ORG_SUFFIXES = ("人民政府", "部", "委员会", "委", "局", "厅", "办公室", "中心", "院", "所")


def extract_pdf_cover_text(pdf_path: str | Path, max_pages: int = 2) -> str:
    """读取 PDF 前几页文本层；扫描件或读取失败返回空串，不抛异常。"""

    try:
        from pypdf import PdfReader

        reader = PdfReader(str(pdf_path))
        parts = []
        for page in list(reader.pages)[:max(1, max_pages)]:
            try:
                parts.append(page.extract_text() or "")
            except Exception:
                continue
        return "\n".join(parts)
    except Exception:
        return ""


def _clean_line(line: str) -> str:
    text = re.sub(r"^#{1,6}\s*", "", (line or "").strip())
    return re.sub(r"[ \t\u3000]+", " ", text).strip()


def _norm_date(y: str, m: str, d: str) -> str:
    return f"{int(y):04d}-{int(m):02d}-{int(d):02d}"


def _is_noise(line: str) -> bool:
    text = re.sub(r"\s+", "", line)
    if not text:
        return True
    if STANDARD_NO_RE.search(text) or COVER_DATE_RE.search(text):
        return True
    if text in {"ICS", "CCS"} or text.startswith(("ICS", "CCS")):
        return True
    if text in {"天津市地方标准", "地方标准", "国家标准", "行业标准"}:
        return True
    if text.endswith(("发布", "实施")):
        return True
    if re.fullmatch(r"[A-Za-z0-9 .,;:'()&/\\-]+", line):
        return True
    return False


def _title_after_standard_no(lines: list[str], std_idx: int) -> tuple[str, int] | None:
    for idx in range(std_idx + 1, min(len(lines), std_idx + 10)):
        text = _clean_line(lines[idx])
        if not text or _is_noise(text):
            continue
        compact = re.sub(r"\s+", "", text)
        if not (4 <= len(compact) <= 60 and count_cjk(compact) >= 4):
            continue
        if re.search(r"(?:地方|国家|行业)?标准$", compact) or compact.startswith(("ICS", "CCS")):
            continue
        return compact, idx + 1
    return None


def _english_title(lines: list[str], start: int) -> tuple[str, int] | None:
    for idx in range(start, min(len(lines), start + 8)):
        text = _clean_line(lines[idx])
        if not text or not re.search(r"[A-Za-z]", text):
            continue
        if re.search(r"(?:ICS|CCS|DB\s*\d|发布|实施)", text):
            continue
        if len(text.split()) >= 2 and len(text) >= 8:
            letters = sum(ch.isascii() and ch.isalpha() for ch in text)
            if letters >= len(text) * 0.55:
                return text, idx + 1
    return None


def _publisher(lines: list[str]) -> tuple[str, int] | None:
    for idx, line in enumerate(lines):
        text = re.sub(r"[ \t\u3000]+", " ", _clean_line(line))
        hit = re.search(r"(?:发布单位|发布机关)\s*[:：]\s*(.+)", text)
        if hit:
            value = hit.group(1).strip().rstrip("。；;")
            if value:
                return value, idx + 1
        compact = re.sub(r"\s+", "", text)
        m = PUBLISHER_RE.search(compact)
        if m:
            value = m.group(1).strip()
            if value:
                return value, idx + 1
    return None


def parse_standard_cover(text: str) -> dict[str, dict]:
    """从 PDF 封面文本提取标准字段，返回 {字段: {value, evidence, confidence}}。"""

    if not (text or "").strip():
        return {}
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out: dict[str, dict] = {}

    std_hit = None
    for idx, line in enumerate(lines):
        m = STANDARD_NO_RE.search(_clean_line(line))
        if m:
            value = re.sub(r"\s+", " ", m.group(1)).strip()
            # 标准号内部保留一个空格（DB12/T 1451—2025），不在前缀与数字间丢空格。
            value = re.sub(r"^((?:GB(?:/T)?|DB\d*(?:/T)?|CH(?:/T)?|JGJ|CJJ|SL|HJ|NY|LY|QX|DZ|TD|GBZ))\s*",
                           r"\1 ", value)
            std_hit = (value, idx)
            out["标准号"] = {
                "value": std_hit[0],
                "evidence": f"PDF首页第{idx + 1}行：{_clean_line(line)[:120]}",
                "confidence": 0.95,
            }
            break

    title_hit = None
    if std_hit:
        title_hit = _title_after_standard_no(lines, std_hit[1])
    if not title_hit:
        # 没有标准号时，退回“天津市地方标准/XX标准”之后第一行合格标题。
        for idx, line in enumerate(lines[:20]):
            text = _clean_line(line)
            if re.search(r"(?:地方|国家|行业)?标准$", re.sub(r"\s+", "", text)):
                title_hit = _title_after_standard_no(lines, idx)
                break
    if title_hit:
        title, line_no = title_hit
        out["中文名称"] = {
            "value": title,
            "evidence": f"PDF首页第{line_no}行：{_clean_line(lines[line_no - 1])[:120]}",
            "confidence": 0.95,
        }
        eng = _english_title(lines, line_no)
        if eng:
            out["英文名称"] = {
                "value": eng[0],
                "evidence": f"PDF首页第{eng[1]}行：{eng[0][:160]}",
                "confidence": 0.9,
            }

    for field, rx in (("发布日期", ISSUE_DATE_RE), ("实施日期", IMPL_DATE_RE)):
        for idx, line in enumerate(lines):
            m = rx.search(line)
            if m:
                out[field] = {
                    "value": _norm_date(m.group(1), m.group(2), m.group(3)),
                    "evidence": f"PDF首页第{idx + 1}行：{_clean_line(line)[:120]}",
                    "confidence": 0.95,
                }
                break

    pub = _publisher(lines)
    if pub:
        out["发布单位"] = {
            "value": pub[0],
            "evidence": f"PDF首页第{pub[1]}行：{_clean_line(lines[pub[1] - 1])[:120]}",
            "confidence": 0.9,
        }
    return out
