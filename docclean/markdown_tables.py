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
    for r_idx, row in enumerate(rows):
        cells = re.findall(r"<(th|td)\b([^>]*)>", row, re.IGNORECASE)
        width = 0
        for tag, attrs in cells:
            span = 1
            for name, value in CELL_SPAN_RE.findall(attrs or ""):
                info.spans.append((name.lower(), int(value)))
                if int(value) < 1:
                    info.issues.append(TableIssue("fail", f"{name} 值非法：{value}", r_idx + 1))
                if name.lower() == "colspan":
                    span = int(value)
            width += span
        if cells and all(tag.lower() == "th" for tag, _ in cells):
            header_rows += 1
            info.header_cells += len(cells)
        else:
            info.body_cells += len(cells)
        widths.append(width)
    info.columns = max(widths) if widths else 0
    if len(set(widths)) > 1 and info.columns > 1:
        detail = ", ".join(f"第{i + 1}行列数={w}" for i, w in enumerate(widths))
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