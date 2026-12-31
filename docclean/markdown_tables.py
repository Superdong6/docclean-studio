"""Markdown 表格 -> HTML 表格，以及 HTML 表格结构校验。"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field

from .errors import ValidationError

PIPE_SPLIT_RE = re.compile(r"(?<!\\)\|")
CELL_SPAN_RE = re.compile(r"(colspan|rowspan)\s*=\s*[\"']?(\d+)[\"']?", re.IGNORECASE)


def _split_row(line: str) -> list[str]:
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    cells = PIPE_SPLIT_RE.split(text)
    return [c.strip().replace("\\|", "|") for c in cells]


@dataclass
class MdTable:
    header: list[str]
    rows: list[list[str]]
    caption: str = ""
    align: list[str] = field(default_factory=list)


def parse_md_table(text: str) -> MdTable:
    lines = [l for l in (text or "").split("\n") if l.strip()]
    if len(lines) < 2:
        raise ValidationError("Markdown 表格至少需要表头与分隔行")
    header = _split_row(lines[0])
    sep = _split_row(lines[1])
    align = []
    for cell in sep:
        cell = cell.strip()
        if cell.startswith(":") and cell.endswith(":"):
            align.append("center")
        elif cell.endswith(":"):
            align.append("right")
        elif cell.startswith(":"):
            align.append("left")
        else:
            align.append("")
    rows = []
    for line in lines[2:]:
        cells = _split_row(line)
        if len(cells) < len(header):
            cells += [""] * (len(header) - len(cells))
        elif len(cells) > len(header):
            header = header + [""] * (len(cells) - len(header))
        rows.append(cells)
    return MdTable(header=header, rows=rows, align=align)


def md_table_to_html(text: str, *, caption: str = "", number: str = "") -> str:
    table = parse_md_table(text)
    cap = (caption or table.caption or "").strip()
    if number and cap and not cap.startswith(number):
        cap = f"{number} {cap}"
    parts = ["<table>"]
    if cap:
        parts.append(f"  <caption>{html.escape(cap)}</caption>")
    parts.append("  <thead>")
    parts.append("    <tr>")
    for idx, cell in enumerate(table.header):
        align = f' style="text-align:{table.align[idx]}"' if idx < len(table.align) and table.align[idx] else ""
        parts.append(f"      <th{align}>{html.escape(cell) or '&nbsp;'}</th>")
    parts.append("    </tr>")
    parts.append("  </thead>")
    parts.append("  <tbody>")
    for row in table.rows:
        parts.append("    <tr>")
        for cell in row:
            parts.append(f"      <td>{html.escape(cell) or '&nbsp;'}</td>")
        parts.append("    </tr>")
    parts.append("  </tbody>")
    parts.append("</table>")
    return "\n".join(parts)


@dataclass
class TableIssue:
    severity: str
    message: str
    row: int | None = None
    col: int | None = None


@dataclass
class HtmlTableInfo:
    rows: int = 0
    columns: int = 0
    has_caption: bool = False
    caption: str = ""
    header_cells: int = 0
    body_cells: int = 0
    spans: list[tuple[str, int]] = field(default_factory=list)
    issues: list[TableIssue] = field(default_factory=list)


def remove_outer_table_borders(fragment: str) -> str:
    """Remove only the table's outermost grid lines, keeping inner cell borders.

    The project template asks for HTML tables without an outer frame.  Qt's rich
    text engine and plain Markdown viewers do not agree on :first-child CSS
    selectors, so the border decisions are embedded on each cell.  No caption,
    text, spans or row/column order are changed.
    """
    try:
        from lxml import html as lxml_html
        wrapper = lxml_html.fragment_fromstring(fragment, create_parent="div")
        tables = wrapper.xpath(".//table")
        if not tables:
            return fragment
        for table in tables:
            classes = (table.get("class") or "").split()
            if "docclean-table" not in classes:
                classes.append("docclean-table")
                table.set("class", " ".join(classes))
            style = (table.get("style") or "").strip().rstrip(";")
            table.set("style", ((style + "; ") if style else "")
                      + "border-collapse: collapse; border: none;")
            rows = list(table.iter("tr"))
            if not rows:
                continue
            occupied: dict[int, set[int]] = {}
            records: list[tuple[object, int, int, int, int]] = []
            for r_idx, row in enumerate(rows):
                col = 0
                for cell in row:
                    tag = str(cell.tag or "").lower()
                    if tag not in ("td", "th"):
                        continue
                    while col in occupied.get(r_idx, set()):
                        col += 1
                    try:
                        colspan = max(1, int(cell.get("colspan") or 1))
                    except (TypeError, ValueError):
                        colspan = 1
                    try:
                        rowspan = max(1, int(cell.get("rowspan") or 1))
                    except (TypeError, ValueError):
                        rowspan = 1
                    records.append((cell, r_idx, col, r_idx + rowspan, col + colspan))
                    for dr in range(rowspan):
                        for dc in range(colspan):
                            occupied.setdefault(r_idx + dr, set()).add(col + dc)
                    col += colspan
            total_rows = len(rows)
            total_cols = max((end for _c, _r, _s, _re, end in records), default=0)
            if not total_cols:
                continue
            for cell, r_idx, col, row_end, col_end in records:
                # Only the outer sides are overridden.  Inner rules continue to come
                # from the shared preview stylesheet, keeping the Markdown small and
                # readable instead of repeating four border declarations per cell.
                outer: list[str] = []
                if r_idx == 0:
                    outer.append("border-top: none")
                if col_end >= total_cols:
                    outer.append("border-right: none")
                if row_end >= total_rows:
                    outer.append("border-bottom: none")
                if col == 0:
                    outer.append("border-left: none")
                if not outer:
                    continue
                style = (cell.get("style") or "").strip().rstrip(";")
                cell.set("style", ((style + "; ") if style else "") + "; ".join(outer) + ";")
        # Serialize just the first table; fragment_fromstring with a wrapper keeps
        # the caller's surrounding whitespace out of the table block.
        return lxml_html.tostring(tables[0], encoding="unicode", method="html").strip()
    except Exception:
        # A malformed table is left untouched for the validator to report.
        return fragment


def validate_html_table(fragment: str) -> HtmlTableInfo:
    """结构校验：标签配对、行列数一致性、span 合法性、caption。"""

    info = HtmlTableInfo()
    text = fragment or ""
    lower = text.lower()
    if "<table" not in lower:
        info.issues.append(TableIssue("fail", "缺少 <table> 标签"))
        return info
    for tag in ("table", "thead", "tbody", "tr", "th", "td"):
        opens = len(re.findall(rf"<{tag}\b", lower))
        closes = len(re.findall(rf"</{tag}\s*>", lower))
        if tag in ("thead", "tbody") and opens == 0:
            continue
        if opens != closes:
            info.issues.append(TableIssue("fail", f"<{tag}> 标签未闭合：{opens} 开 / {closes} 闭"))
    cap = re.search(r"<caption[^>]*>(.*?)</caption>", text, re.IGNORECASE | re.DOTALL)
    if cap:
        info.has_caption = True
        info.caption = re.sub(r"<[^>]+>", "", cap.group(1)).strip()

    rows = re.findall(r"<tr\b[^>]*>(.*?)</tr>", text, re.IGNORECASE | re.DOTALL)
    info.rows = len(rows)
    widths: list[int] = []
    header_rows = 0
    # 用一张占用表按实际布局核对。上一行的 rowspan 在后续行占用列位，
    # 不能把“本行只写了剩余单元格”误判为少列；反过来也能发现真正的空洞。
    occupied: dict[int, set[int]] = {}
    for r_idx, row in enumerate(rows):
        cells = re.findall(r"<(th|td)\b([^>]*)>", row, re.IGNORECASE)
        col = 0
        for tag, attrs in cells:
            while col in occupied.get(r_idx, set()):
                col += 1
            col_span = 1
            row_span = 1
            for name, value in CELL_SPAN_RE.findall(attrs or ""):
                span = int(value)
                info.spans.append((name.lower(), span))
                if span < 1:
                    info.issues.append(TableIssue("fail", f"{name} 值非法：{value}", r_idx + 1))
                if name.lower() == "colspan" and span >= 1:
                    col_span = span
                if name.lower() == "rowspan" and span >= 1:
                    row_span = span
            if r_idx + row_span > len(rows):
                info.issues.append(TableIssue(
                    "review", f"rowspan={row_span} 超出表格末尾", r_idx + 1, col + 1))
            for dr in range(row_span):
                for dc in range(col_span):
                    occupied.setdefault(r_idx + dr, set()).add(col + dc)
            col += col_span
        if cells and all(tag.lower() == "th" for tag, _ in cells):
            header_rows += 1
            info.header_cells += len(cells)
        else:
            info.body_cells += len(cells)
        row_occ = occupied.get(r_idx, set())
        width = max(row_occ) + 1 if row_occ else 0
        holes = [c for c in range(width) if c not in row_occ]
        if holes and cells:
            info.issues.append(TableIssue(
                "review", f"第{r_idx + 1}行单元格不连续，缺第 {', '.join(str(c + 1) for c in holes)} 列",
                r_idx + 1))
        widths.append(width)
    info.columns = max(widths) if widths else 0
    if len(set(widths)) > 1 and info.columns > 1:
        detail = ", ".join(f"第{i + 1}行列宽={w}" for i, w in enumerate(widths))
        info.issues.append(TableIssue("review", f"表格列数不一致（{detail}）"))
    if header_rows == 0:
        info.issues.append(TableIssue("review", "表格缺少表头行 <th>"))
    if not info.has_caption:
        info.issues.append(TableIssue("review", "表格缺少表名 <caption>"))
    return info


def html_table_caption(fragment: str) -> str:
    cap = re.search(r"<caption[^>]*>(.*?)</caption>", fragment or "", re.IGNORECASE | re.DOTALL)
    if not cap:
        return ""
    return re.sub(r"<[^>]+>", "", cap.group(1)).strip()


def wrap_caption_html(caption: str, body: str) -> str:
    """把表名作为 <caption> 插入 table 起始标签之后（合法的首子元素位置）。"""

    cap = html.escape(caption.strip())
    m = re.search(r"<table[^>]*>", body, re.IGNORECASE)
    if not m:
        return body
    insert_at = m.end()
    return body[:insert_at] + f"\n  <caption>{cap}</caption>" + body[insert_at:]


_TABLE_CELL_RE = re.compile(r"<(t[dh])\b([^>]*)>(.*?)</\1\s*>", re.IGNORECASE | re.DOTALL)
_NOTE_NUMBER_RE = re.compile(r"注\s*([0-9０-９]{1,2}|[一二三四五六七八九十]{1,3})\s*[:：]")
_NOTE_FIELD_RE = re.compile(
    r"(?:单位负责人|填表人|填表单位|填报人|制表人|审核人|批准人|报出日期|联系电话)\s*[:：]")


def _note_number(text: str) -> int | None:
    value = text.strip().translate(str.maketrans("０１２３４５６７８９", "0123456789"))
    if value.isdigit():
        return int(value)
    digits = {c: i + 1 for i, c in enumerate("一二三四五六七八九")}
    if value == "十":
        return 10
    if "十" in value:
        left, _, right = value.partition("十")
        return digits.get(left, 1) * 10 + (digits.get(right, 0) if right else 0)
    return digits.get(value)


def _split_inline_table_notes(content: str) -> str:
    """把 OCR 压进一个单元格的多条表注/签署栏用 <br> 分开。

    只插入换行标记，不改动任何文字或数值。编号表注仅在出现至少两条且
    数字连续时断行，避免把普通正文中的“注1：”误当备注；签署栏标签出现
    在单元格其他文字之后时断行。重复的 <br> 不会再加。
    """

    positions: list[int] = []
    notes = list(_NOTE_NUMBER_RE.finditer(content))
    if len(notes) >= 2:
        numbers = [_note_number(m.group(1)) for m in notes]
        if all(n is not None for n in numbers) and all(
                numbers[i] == numbers[i - 1] + 1 for i in range(1, len(numbers))):
            positions.extend(m.start() for m in notes[1:])
    positions.extend(m.start() for m in _NOTE_FIELD_RE.finditer(content) if m.start() > 0)
    for pos in sorted(set(positions), reverse=True):
        before = content[:pos].rstrip()
        if not before or before.lower().endswith(("<br>", "<br/>", "<br />")):
            continue
        content = before + "<br>" + content[pos:].lstrip()
    return content


def split_inline_table_notes(fragment: str) -> str:
    """对 HTML 表格每个单元格补上被 OCR 粘连的表注/签署栏换行。"""

    text = fragment or ""
    if "<table" not in text.lower() or "<td" not in text.lower():
        return fragment

    def repl(match: re.Match) -> str:
        content = _split_inline_table_notes(match.group(3))
        if content == match.group(3):
            return match.group(0)
        return f"<{match.group(1)}{match.group(2)}>{content}</{match.group(1)}>"

    return _TABLE_CELL_RE.sub(repl, text)


def normalize_html_table(fragment: str) -> str:
    """把 MinerU 常见的 <table><tr><td> 结构补成 thead/tbody 与表头 th。

    只处理没有 thead/tbody 的简单表格；已有结构或无法可靠识别时原样返回，交给
    质检标记人工复核。保留 caption 与单元格 colspan/rowspan 属性。
    """

    text = (fragment or "").strip()
    lower = text.lower()
    if "<table" not in lower or "</table>" not in lower:
        return fragment
    if "<thead" in lower or "<tbody" in lower:
        return fragment
    table_open = re.search(r"<table\b[^>]*>", text, re.IGNORECASE)
    table_close = re.search(r"</table\s*>", text, re.IGNORECASE)
    if not table_open or not table_close:
        return fragment
    inner_start, inner_end = table_open.end(), table_close.start()
    inner = text[inner_start:inner_end]
    caption_match = re.search(r"<caption\b[^>]*>.*?</caption>", inner,
                              re.IGNORECASE | re.DOTALL)
    caption = caption_match.group(0) if caption_match else ""
    body = inner.replace(caption, "", 1) if caption else inner
    rows = re.findall(r"<tr\b[^>]*>.*?</tr>", body, re.IGNORECASE | re.DOTALL)
    if not rows:
        return fragment
    # 若 <table> 内除行与 caption 外还有说明文字、colgroup 等结构，按原样
    # 保留并交给质检，不为了补表头而丢掉表格内的任何内容。
    if re.sub(r"<tr\b[^>]*>.*?</tr>", "", body, flags=re.IGNORECASE | re.DOTALL).strip():
        return fragment
    first = rows[0]
    if "<th" not in first.lower():
        first = re.sub(r"<td\b", "<th", first, flags=re.IGNORECASE)
        first = re.sub(r"</td\s*>", "</th>", first, flags=re.IGNORECASE)
    rest = "\n".join(rows[1:])
    parts = ["\n"]
    if caption:
        parts.append("  " + caption + "\n")
    parts.append("  <thead>\n    " + first + "\n  </thead>\n")
    if rest:
        parts.append("  <tbody>\n    " + rest + "\n  </tbody>\n")
    return text[:inner_start] + "".join(parts) + text[inner_end:]