"""独立原件核对：从原始 PDF 文本层或 DOCX 原生段落/表格提取内容，
与最终 Markdown 按条号和段落顺序对齐，发现条内漏段、数字/单位变化、
表格值变化和表注遗漏。

设计原则：
- 只使用原件本身的文本层/结构，不依赖 MinerU 或模型输出；
- 条号双向查漏仍由 validator._check_coverage 负责，本模块只做“同一条内”的细查；
- 原件自己跳号时照录，不补条；
- 无法从原件恢复结构（如扫描 PDF）时只记录“无法自动核实”，不猜测。
"""

from __future__ import annotations

import difflib
import html
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..markdown_parser import parse_markdown
from ..utils import count_cjk, split_sentences

ARTICLE_RE = re.compile(r"^\s*第\s*([一二三四五六七八九十百千0-9]+)\s*条")
CHAPTER_RE = re.compile(r"^\s*第\s*[一二三四五六七八九十百千0-9]+\s*章")
NUMBER_RE = re.compile(r"^\s*(\d+(?:\.\d+){1,4})(?![\d.])")
NUM_UNIT_RE = re.compile(
    r"\d+(?:\.\d+)?\s*(?:"
    r"mm/d|m3/s|m/s|km2|km²|m2|m²|m3|m³|hm2|hm²|"
    r"MPa|kPa|kV|dB|kg|km|cm|mm|ha|℃|%|‰|"
    r"年|月|日|天|小时|分钟|秒|次|项|个|条|款|起|处|座|台|套|人|户|万|亿|"
    r"m|t|V|A)"
)
PAGE_NOISE_RE = re.compile(
    r"^\s*(?:[-—–]?\s*\d{1,4}\s*[-—–]?|第\s*\d{1,4}\s*页.*|"
    r"(?:ICS|CCS)\s*[\d.]+|(?:GB|DB|DD|DZ|CH|TD|T/CECS)[/A-Za-z0-9. —-]*\d.*|"
    r"https?://\S+)\s*$",
    re.IGNORECASE,
)
TABLE_CAPTION_RE = re.compile(r"^\s*表\s*[A-Za-z0-9.一二三四五六七八九十-]*[\s、.：:]")
NOTE_RE = re.compile(r"^\s*(?:注|说明|附注)\s*[\d一二三四五六七八九十]*\s*[：:、.]?")
CHAPTER_TITLE_RE = re.compile(r"^\s*第\s*[一二三四五六七八九十百千0-9]+\s*章\s*\S+")
SECTION_TITLE_RE = re.compile(r"^\s*第\s*[一二三四五六七八九十百千0-9]+\s*节(?:\s|\u3000|$)")


@dataclass
class SourceIssue:
    check_id: str
    title: str
    level: str                 # fail / review
    message: str
    line: int | None = None
    snippet: str = ""
    advice: str = ""
    file: str = ""


@dataclass
class SourceTable:
    index: int
    caption: str
    rows: list[list[str]]
    notes: list[str] = field(default_factory=list)
    line: int = 0


@dataclass
class SourceUnit:
    text: str
    page: int
    line: int
    kind: str = "text"


@dataclass
class SourceDoc:
    kind: str                  # pdf / docx / unsupported
    units: list[SourceUnit] = field(default_factory=list)
    tables: list[SourceTable] = field(default_factory=list)
    pages: int = 0
    has_text: bool = False
    note: str = ""


@dataclass
class SourceCheckResult:
    issues: list[SourceIssue] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    source_clauses: int = 0
    checked_clauses: int = 0
    checked_tables: int = 0
    source_chars: int = 0


def _clean_md(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    text = html.unescape(text)
    text = re.sub(r"^#{1,6}\s*", "", text.strip())
    text = re.sub(r"\*\*|__|\*|_", "", text)
    return re.sub(r"\s+", " ", text).strip()


def norm(text: str) -> str:
    return re.sub(r"[\s\u3000\*_#>\x60~\-\u2014\u2013，。；：、！？!?;:,.'\u201c\u201d\u2018\u2019（）()\[\]【】《》]+", "", text or "")


def _clause_key(text: str) -> str:
    text = _clean_md(text)
    m = ARTICLE_RE.match(text)
    if m:
        return "第" + m.group(1) + "条"
    m = NUMBER_RE.match(text)
    if m:
        return m.group(1)
    return ""


def _strip_clause_prefix(text: str) -> str:
    text = _clean_md(text)
    m = ARTICLE_RE.match(text) or NUMBER_RE.match(text)
    if not m:
        return text
    return text[m.end():].lstrip(" \t、.：:　")


def _is_noise(text: str) -> bool:
    s = text.strip()
    if not s:
        return True
    if PAGE_NOISE_RE.match(s):
        return True
    if re.match(r"^\d{1,4}\s*$", s):
        return True
    return False


# ---------------------------------------------------------------------------
# 原件提取
# ---------------------------------------------------------------------------

def _docx_body_blocks(path: Path) -> tuple[list[SourceUnit], list[SourceTable]]:
    from docx import Document
    from docx.oxml.ns import qn
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc = Document(str(path))
    body = doc.element.body
    units: list[SourceUnit] = []
    tables: list[SourceTable] = []
    pending_caption = ""
    ordinal = 0
    items = []
    for child in body.iterchildren():
        if child.tag == qn("w:p"):
            para = Paragraph(child, doc)
            text = "".join(node.text or "" for node in child.iter(qn("w:t"))).strip()
            if not text:
                continue
            ordinal += 1
            if TABLE_CAPTION_RE.match(text):
                pending_caption = text
            units.append(SourceUnit(text=text, page=0, line=ordinal))
            items.append(("p", ordinal, text))
        elif child.tag == qn("w:tbl"):
            table = Table(child, doc)
            rows: list[list[str]] = []
            for row in table.rows:
                vals = []
                for cell in row.cells:
                    vals.append(re.sub(r"\s+", " ", cell.text or "").strip())
                rows.append(vals)
            ordinal += 1
            tbl = SourceTable(index=len(tables), caption=pending_caption,
                              rows=rows, line=ordinal)
            tables.append(tbl)
            pending_caption = ""
            items.append(("t", len(tables) - 1, ""))
    # 表注：紧跟在表格后、以“注/说明”开头的段落；到下一个表格或标题式段落为止
    for pos, (kind, idx, text) in enumerate(items):
        if kind != "t":
            continue
        tbl = tables[idx]
        for kind2, idx2, text2 in items[pos + 1:pos + 5]:
            if kind2 == "t":
                break
            if NOTE_RE.match(text2):
                tbl.notes.append(text2)
            elif _clause_key(text2) or CHAPTER_TITLE_RE.match(text2):
                break
            elif len(text2) > 80:
                break
    return units, tables


def _pdf_units(path: Path) -> tuple[list[SourceUnit], int, bool, str]:
    try:
        from pypdf import PdfReader
    except Exception as exc:  # pragma: no cover
        return [], 0, False, f"未安装 pypdf，无法读取 PDF 文本层：{exc}"
    try:
        reader = PdfReader(str(path))
    except Exception as exc:
        return [], 0, False, f"无法读取 PDF：{exc}"
    units: list[SourceUnit] = []
    pages = len(reader.pages)
    any_text = False
    for page_no, page in enumerate(reader.pages, start=1):
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        if text.strip():
            any_text = True
        for line_no, line in enumerate(text.split("\n"), start=1):
            s = line.strip()
            if not s or _is_noise(s):
                continue
            units.append(SourceUnit(text=s, page=page_no, line=line_no))
    note = ""
    if not any_text:
        note = "原件 PDF 没有可提取的文本层（可能是扫描件）；独立核对无法执行，需以 OCR/MinerU 结果人工复核。"
    return units, pages, any_text, note


def _source_doc(path: Path) -> SourceDoc:
    suffix = path.suffix.lower()
    if suffix == ".docx":
        units, tables = _docx_body_blocks(path)
        return SourceDoc(kind="docx", units=units, tables=tables,
                         has_text=bool(units), pages=0)
    if suffix == ".pdf":
        units, pages, has_text, note = _pdf_units(path)
        return SourceDoc(kind="pdf", units=units, pages=pages,
                         has_text=has_text, note=note)
    if suffix == ".doc":
        return SourceDoc(kind="unsupported", note="旧版 .doc 无法独立提取原生结构；请用 .docx 或人工核对。")
    return SourceDoc(kind="unsupported", note=f"原件类型 {suffix or '未知'} 不支持独立核对。")


# ---------------------------------------------------------------------------
# 条号对齐
# ---------------------------------------------------------------------------

def _source_clauses(doc: SourceDoc) -> dict[str, dict]:
    clauses: dict[str, dict] = {}
    current = ""
    for unit in doc.units:
        text = unit.text.strip()
        if not text or _is_noise(text):
            continue
        if (CHAPTER_TITLE_RE.match(text) or SECTION_TITLE_RE.match(text)) and not ARTICLE_RE.match(text):
            current = ""
            continue
        key = _clause_key(text)
        if key:
            current = key
            body = _strip_clause_prefix(text)
            clauses.setdefault(key, {"page": unit.page, "line": unit.line,
                                     "parts": []})
            if body:
                clauses[key]["parts"].append(body)
        elif current:
            clauses[current]["parts"].append(text)
    return clauses


def _final_clauses(cleaned: str) -> dict[str, dict]:
    clauses: dict[str, dict] = {}
    current = ""
    for block in parse_markdown(cleaned):
        if block.kind == "keyword":
            continue
        text = _clean_md(block.text)
        key = _clause_key(text)
        if key and (block.kind == "heading" or ARTICLE_RE.match(text) or NUMBER_RE.match(text)):
            current = key
            clauses.setdefault(key, {"line": block.line, "parts": []})
            body = _strip_clause_prefix(text)
            if body:
                clauses[key]["parts"].append(body)
            continue
        if block.kind == "heading" and (CHAPTER_TITLE_RE.match(text) or SECTION_TITLE_RE.match(text)) and not ARTICLE_RE.match(text):
            current = ""
            continue
        if current:
            if block.kind == "table":
                clauses[current]["parts"].append(_clean_md(block.text))
            elif block.kind in ("para", "list", "formula", "image"):
                clauses[current]["parts"].append(text)
    return clauses


def _split_group(parts: list[str]) -> str:
    return "\n".join(p for p in parts if p).strip()


def _missing_sentences(source_text: str, target_text: str) -> list[str]:
    source_sents = [s for s in split_sentences(source_text) if count_cjk(s) >= 8]
    target_norm = norm(target_text)
    target_sents = [norm(s) for s in split_sentences(target_text) if s.strip()]
    missing: list[str] = []
    for sent in source_sents:
        ns = norm(sent)
        if not ns:
            continue
        if ns in target_norm:
            continue
        best = 0.0
        for ts in target_sents:
            if not ts:
                continue
            if ns in ts or ts in ns:
                best = 1.0
                break
            best = max(best, difflib.SequenceMatcher(None, ns, ts).ratio())
        if best < 0.82:
            missing.append(sent)
    return missing


def _num_unit_tokens(text: str) -> list[str]:
    out = []
    for m in NUM_UNIT_RE.finditer(text or ""):
        tok = re.sub(r"\s+", "", m.group(0))
        if re.fullmatch(r"\d{4}年", tok):
            continue
        out.append(tok)
    return out


def _multi_diff(source: list[str], target: list[str]) -> tuple[list[str], list[str]]:
    from collections import Counter
    sc, tc = Counter(source), Counter(target)
    only_s = list((sc - tc).elements())
    only_t = list((tc - sc).elements())
    return only_s, only_t


# ---------------------------------------------------------------------------
# 表格
# ---------------------------------------------------------------------------

def _html_tables(cleaned: str) -> list[dict]:
    tables = []
    for block in parse_markdown(cleaned):
        if block.kind != "table":
            continue
        text = block.text
        caption = ""
        m = re.search(r"<caption[^>]*>(.*?)</caption>", text, re.IGNORECASE | re.DOTALL)
        if m:
            caption = _clean_md(m.group(1))
        rows: list[list[str]] = []
        for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.IGNORECASE | re.DOTALL):
            cells = []
            for cell in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr, re.IGNORECASE | re.DOTALL):
                cells.append(_clean_md(cell))
            if cells:
                rows.append(cells)
        if not rows and text.lstrip().startswith("|"):
            for line in text.split("\n"):
                if not line.strip().startswith("|"):
                    continue
                if re.match(r"^\s*\|?\s*:?-{3,}", line):
                    continue
                cells = [c.strip() for c in line.strip().strip("|").split("|")]
                rows.append(cells)
        tables.append({"line": block.line, "caption": caption, "rows": rows})
    return tables


def _table_compare(doc: SourceDoc, cleaned: str, source_name: str) -> tuple[list[SourceIssue], list[str], int]:
    issues: list[SourceIssue] = []
    notes: list[str] = []
    final_tables = _html_tables(cleaned)
    if doc.kind == "pdf":
        if final_tables:
            notes.append("原件为 PDF，文本层无法还原表格结构；表格逐格值、合并单元格需人工核对。")
        return issues, notes, 0
    if doc.kind != "docx":
        return issues, notes, 0
    src_tables = doc.tables
    if not src_tables:
        return issues, notes, 0
    if not final_tables:
        for t in src_tables:
            issues.append(SourceIssue(
                "source-table", "原件表格在成果中缺失", "fail",
                f"原件第{t.line}段表格（{t.caption or '未命名'}）在 Markdown 中未找到对应表格；"
                f"无法逐格对照。",
                advice="补回表格并保留行列、合并单元格和表注；无法恢复时标记人工复核。",
                file=source_name))
        return issues, notes, 0
    if len(src_tables) != len(final_tables):
        issues.append(SourceIssue(
            "source-table-count", "原件与成果表格数量不一致", "review",
            f"原件识别到 {len(src_tables)} 个表格，成果中识别到 {len(final_tables)} 个；"
            "请核对是否漏表或多表。",
            advice="逐个核对表格位置与数量；表格图片转换为 HTML 时尤其需要确认。",
            file=source_name))
    checked = 0
    for idx, (src, dst) in enumerate(zip(src_tables, final_tables), start=1):
        checked += 1
        if not src.rows:
            continue
        srows, drows = src.rows, dst["rows"]
        shape_bad = (not drows) or len(srows) != len(drows) or any(
            len(r) != len(drows[i]) for i, r in enumerate(srows))
        if shape_bad:
            issues.append(SourceIssue(
                "source-table-shape", "表格行列结构与原件不一致", "review",
                f"第 {idx} 个表格（{src.caption or '未命名'}）：原件 {len(srows)} 行、"
                f"成果 {len(drows)} 行；列数或合并关系可能变化。",
                line=dst["line"],
                advice="逐行逐列核对；合并单元格需用 rowspan/colspan 保留原关系。",
                file=source_name))
            continue
        max_cols = max(len(r) for r in srows)
        for r_idx, row in enumerate(srows):
            for c_idx in range(min(len(row), max_cols)):
                sv = row[c_idx]
                dv = drows[r_idx][c_idx] if c_idx < len(drows[r_idx]) else ""
                if norm(sv) != norm(dv):
                    issues.append(SourceIssue(
                        "source-table-value", "表格单元格内容与原件不一致", "fail",
                        f"第 {idx} 个表格第 {r_idx + 1} 行第 {c_idx + 1} 列："
                        f"原件「{sv[:40]}」；成果「{dv[:40]}」。",
                        line=dst["line"], snippet=f"{sv[:40]} → {dv[:40]}",
                        advice="按原件修正该单元格；不得改动表头、数值、单位或合并关系。",
                        file=source_name))
        if src.caption and not dst["caption"]:
            issues.append(SourceIssue(
                "source-table-caption", "表名在成果中缺失", "review",
                f"第 {idx} 个表格原件表名「{src.caption}」，成果表格没有 caption。",
                line=dst["line"], advice="保留原表名和单位，表名与单位之间空一格。",
                file=source_name))
        elif src.caption and norm(src.caption) != norm(dst["caption"]):
            issues.append(SourceIssue(
                "source-table-caption", "表名与原件不一致", "review",
                f"第 {idx} 个表格原件表名「{src.caption}」；成果「{dst['caption']}」。",
                line=dst["line"], advice="按原件表名修正；不要改写表名。",
                file=source_name))
        for note in src.notes:
            if norm(note) and norm(note) not in norm(cleaned):
                issues.append(SourceIssue(
                    "source-table-note", "表注疑似遗漏", "review",
                    f"第 {idx} 个表格原件表注「{note[:80]}」未在成果中匹配。",
                    line=dst["line"], snippet=note[:80],
                    advice="核对并补回表注；表注属于表格语义的一部分。",
                    file=source_name))
    return issues, notes, checked


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

def check_source(source_path: str | Path, cleaned: str, *, doc_name: str = "") -> SourceCheckResult:
    path = Path(source_path)
    result = SourceCheckResult()
    if not path.exists():
        result.notes.append("未找到原件路径，独立原件核对未执行。")
        return result
    source_name = path.name or doc_name
    doc = _source_doc(path)
    result.source_chars = sum(len(u.text) for u in doc.units)
    if doc.note:
        result.notes.append(doc.note)
    if not doc.has_text:
        return result
    src_clauses = _source_clauses(doc)
    fin_clauses = _final_clauses(cleaned)
    result.source_clauses = len(src_clauses)
    level_for_missing = "fail" if doc.kind == "docx" else "review"
    for key, src in src_clauses.items():
        fin = fin_clauses.get(key)
        if not fin:
            # 条号本身缺失由 validator._check_coverage 报告，这里不重复。
            continue
        result.checked_clauses += 1
        source_text = _split_group(src["parts"])
        target_text = _split_group(fin["parts"])
        missing = _missing_sentences(source_text, target_text)
        if missing:
            page = f"第{src['page']}页" if src["page"] else f"原件第{src['line']}段"
            result.issues.append(SourceIssue(
                "source-clause", "条内正文疑似漏段", level_for_missing,
                f"{page} {key} → Markdown 第{fin['line']}行："
                f"发现 {len(missing)} 句正文未在成果中匹配。首句：{missing[0][:80]}",
                line=fin["line"], snippet=missing[0][:120],
                advice="对照原件该条补回缺失段落；保留条号和原文顺序，不得改写或补造。",
                file=source_name))
        only_s, only_t = _multi_diff(_num_unit_tokens(source_text),
                                     _num_unit_tokens(target_text))
        if only_s or only_t:
            detail = []
            if only_s:
                detail.append("原件有：" + "、".join(only_s[:6]))
            if only_t:
                detail.append("成果有：" + "、".join(only_t[:6]))
            result.issues.append(SourceIssue(
                "source-number", "数字或单位可能不一致", "review",
                f"{key}（Markdown 第{fin['line']}行）数字/单位与原件不完全一致；"
                + "；".join(detail),
                line=fin["line"], snippet="；".join(detail)[:120],
                advice="逐项核对数字、单位和量纲；无法确认时保持原文并标记人工复核。",
                file=source_name))
    table_issues, table_notes, table_checked = _table_compare(doc, cleaned, source_name)
    result.issues.extend(table_issues)
    result.notes.extend(table_notes)
    result.checked_tables = table_checked
    if doc.kind == "pdf" and src_clauses:
        result.notes.append("PDF 文本层仅用于条内句子/数字核对；版面、表格和扫描 OCR 差异仍需人工复核。")
    return result
