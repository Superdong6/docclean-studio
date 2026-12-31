"""Restore two-column policy form headers and multi-column footer rows from MinerU layout.

MinerU's Markdown reading order often lists all left-column labels first and then all
right-column labels.  That loses the spatial pairing of the printed form.  The layout
JSON still carries the text bounding boxes.  This module uses only those boxes and the
original text (never OCR guesses): a field is assigned to the left/right column by its
label and box, then emitted as a positioned HTML fragment.

The fragment follows the project form template: a flex container with the two header
columns, and a flex row for the footer fields.  It is never wrapped in a complete
HTML document.  The cleaner, validator and shared Markdown preview recognise the
docclean-form-layout marker and do not demand a table caption/keyword.  No wording or
field value is invented.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
import html
import json
import re
from pathlib import Path

from .markdown_parser import MD_TABLE_SEP, parse_markdown
from .utils import is_form_field_line, split_glued_form_fields


_RIGHT_LABEL_RE = re.compile(r"^(?:表\s*号|制定机关|批准机关|批准文号|有效期至)")
_INSTRUCTION_RE = re.compile(r"^\s*(?:填报说明|填表说明)\s*[:：]?")
_TABLE_CODE_RE = re.compile(r"表\s*号\s*[:：]?\s*([A-Za-z]{1,3})\s*[-－—–]?\s*(\d{1,4})")
_BR_RE = re.compile(r"<br\s*/?>", re.I)


@dataclass
class FormLayout:
    page: int
    code: str
    left: list[str] = field(default_factory=list)
    right: list[str] = field(default_factory=list)
    footer: list[str] = field(default_factory=list)


@dataclass
class LayoutRestoreReport:
    headers: int = 0
    footers: int = 0
    # Footers with only two recognised fields, and forms without any restored footer.
    # Both remain REVIEW items: never invent a missing label merely to get three columns.
    partial_footers: int = 0
    missing_footers: int = 0
    warned: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return bool(self.headers or self.footers)


@dataclass
class _Entry:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    order: int = 0

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2


def _loose_form_line(text: str) -> bool:
    """Like utils.is_form_field_line, plus the single '_市' OCR variant."""
    value = (text or "").strip()
    if not value or "\n" in value or len(value) > 180:
        return False
    if _INSTRUCTION_RE.match(value):
        return False
    if is_form_field_line(value):
        return True
    # MinerU sometimes loses underscores and emits e.g. "\\_市" (escaped by Markdown)
    # for a printed blank.  Normalize a *copy* for recognition; the emitted text
    # still comes verbatim from the layout span, so not a single character is rewritten.
    normalized = value.replace("\\_", "_").replace("\\＿", "＿")
    return bool(re.match(r"^[_＿]{1,3}\s*[\u4e00-\u9fff（(]", normalized))


def _split_field_line(text: str) -> list[str]:
    value = (text or "").strip()
    if not value or "\n" in value or _INSTRUCTION_RE.match(value):
        return []
    parts = split_glued_form_fields(value)
    if parts != [value]:
        return parts if all(_loose_form_line(p) for p in parts) else []
    return [value] if _loose_form_line(value) else []


def _code_of(fields: list[str]) -> str:
    for field_text in fields:
        match = _TABLE_CODE_RE.search(field_text)
        if match:
            return f"{match.group(1).upper()}{int(match.group(2)):02d}"
    return ""


def _norm_code(code: str) -> str:
    match = re.fullmatch(r"([A-Za-z]{1,3})\s*[-－—–]?\s*(\d{1,4})", (code or "").strip())
    if not match:
        return (code or "").strip().upper()
    return f"{match.group(1).upper()}{int(match.group(2)):02d}"


def _line_entries(block: dict, order_start: int) -> list[_Entry]:
    out: list[_Entry] = []
    order = order_start
    for line in block.get("lines") or []:
        spans = line.get("spans") or []
        text = "".join(str(span.get("content") or "") for span in spans)
        text = " ".join(text.replace("\u00a0", " ").splitlines()).strip()
        parts = _split_field_line(text)
        if not parts:
            continue
        x0, y0, x1, y1 = line.get("bbox") or block.get("bbox") or (0, 0, 0, 0)
        for part in parts:
            out.append(_Entry(part.strip(), float(x0), float(y0), float(x1), float(y1), order))
            order += 1
    return out


def _all_page_entries(page: dict) -> list[_Entry]:
    out: list[_Entry] = []
    order = 0
    for block in page.get("para_blocks") or []:
        if block.get("type") == "table":
            continue
        entries = _line_entries(block, order)
        out.extend(entries)
        order += len(entries) + 1
    return out


def _rows_by_y(entries: list[_Entry], tolerance: float = 4.0) -> list[list[_Entry]]:
    rows: list[list[_Entry]] = []
    for entry in sorted(entries, key=lambda e: (e.cy, e.x0, e.order)):
        if not rows:
            rows.append([entry])
            continue
        row_cy = sum(e.cy for e in rows[-1]) / len(rows[-1])
        if abs(entry.cy - row_cy) <= tolerance:
            rows[-1].append(entry)
        else:
            rows.append([entry])
    return rows


def _footer_label_key(text: str) -> str:
    value = re.sub(r"\s+", "", text or "")
    if value.startswith("单位负责人"):
        return "unit"
    if value.startswith(("填表人", "填报人")):
        return "filler"
    if value.startswith(("报出日期", "填表日期")):
        return "report"
    return value[:30]


_FOOTER_ORDER = {"unit": 0, "filler": 1, "report": 2}


def _best_footers(entries: list[tuple[str, float]]) -> list[str]:
    chosen: dict[str, tuple[str, float]] = {}
    for text, x0 in entries:
        key = _footer_label_key(text)
        if not key:
            continue
        old = chosen.get(key)
        if old is None or len(text.strip()) > len(old[0].strip()):
            chosen[key] = (text.strip(), x0)
    ordered = sorted(chosen.items(), key=lambda item: (_FOOTER_ORDER.get(item[0], 50), item[1][1]))
    return [text for _key, (text, _x0) in ordered]


def extract_layout_forms(layout_data: dict) -> list[FormLayout]:
    """Return recoverable form layouts from MinerU layout.json data."""
    forms: list[FormLayout] = []
    for page in layout_data.get("pdf_info") or []:
        try:
            page_no = int(page.get("page_idx", 0)) + 1
            tables = [b for b in (page.get("para_blocks") or []) if b.get("type") == "table"]
            if not tables:
                continue
            table = tables[0]
            tx0, ty0, tx1, ty1 = (float(v) for v in table.get("bbox"))
            all_entries = _all_page_entries(page)
            upper = [e for e in all_entries if e.cy < ty0 + 1]
            if not upper:
                continue
            rows = _rows_by_y(upper)
            tail: list[list[_Entry]] = []
            prev_cy = None
            for row in reversed(rows):
                cy = sum(e.cy for e in row) / len(row)
                if prev_cy is not None and prev_cy - cy > 26:
                    break
                tail.append(row)
                prev_cy = cy
            tail.reverse()
            flat = [e for row in tail for e in row]
            fields_flat = [e.text.strip() for e in flat]
            code = _code_of(fields_flat)
            if not code or len(flat) < 6:
                continue
            right_anchors = [e.x0 for e in flat if _RIGHT_LABEL_RE.match(e.text)]
            boundary = min(right_anchors) - 2 if right_anchors else None
            left_e: list[_Entry] = []
            right_e: list[_Entry] = []
            for entry in flat:
                is_right = bool(_RIGHT_LABEL_RE.match(entry.text))
                if not is_right and boundary is not None and entry.x0 >= boundary:
                    is_right = True
                (right_e if is_right else left_e).append(entry)
            left = [e.text.strip() for e in sorted(left_e, key=lambda e: (round(e.cy, 1), e.x0, e.order))]
            right = [e.text.strip() for e in sorted(right_e, key=lambda e: (round(e.cy, 1), e.x0, e.order))]
            if len(left) < 3 or len(right) < 3:
                continue

            footer_entries: list[tuple[str, float]] = []
            for sub in table.get("blocks") or []:
                if sub.get("type") != "table_footnote":
                    continue
                for e in _line_entries(sub, 10000):
                    footer_entries.append((e.text.strip(), e.x0))
            below = [
                e for e in all_entries
                if ty1 - 2 <= e.cy <= ty1 + 170
            ]
            for e in below:
                footer_entries.append((e.text.strip(), e.x0))
            footer = _best_footers(footer_entries)
            # A single field is not a multi-column row; leave it to the normal cleaner.
            if len(footer) < 2:
                footer = []
            forms.append(FormLayout(page=page_no, code=_norm_code(code), left=left,
                                    right=right, footer=footer))
        except (KeyError, TypeError, ValueError):
            continue
    return forms


def _cell(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", "<br>").strip()


def _gfm_form_table(columns: list[str]) -> list[str]:
    """Blank-header GFM table: one row with N columns; each cell may contain <br>."""
    return [
        "| " + " | ".join("" for _ in columns) + " |",
        "| " + " | ".join("---" for _ in columns) + " |",
        "| " + " | ".join(_cell(c) for c in columns) + " |",
    ]


def _html_field(text: str) -> str:
    """Render one source field as an inline HTML row without rewriting its wording."""
    value = (text or "").replace("\\_", "_").replace("\\＿", "＿").strip()
    return html.escape(value, quote=False)


def _form_header_html(left: list[str], right: list[str]) -> list[str]:
    """Two-column form header in the inline-flex HTML style used by the manual template."""
    lines = [
        '<div class="docclean-form-layout docclean-form-header" '
        'style="width: 85%; margin-bottom: 10px; display: flex; justify-content: space-between;">'
    ]
    for column in (left, right):
        lines.append('  <div style="line-height: 1.8;">')
        lines.extend(f"    <div>{_html_field(value)}</div>" for value in column)
        lines.append("  </div>")
    lines.append("</div>")
    return lines


def _form_footer_html(fields: list[str]) -> list[str]:
    """One flex row for the footer/fill-in fields; column labels stay on one visual row."""
    lines = [
        '<div class="docclean-form-layout docclean-form-footer" '
        'style="width: 100%; margin-top: 15px; display: flex; justify-content: space-between;">'
    ]
    lines.extend(f"  <div>{_html_field(value)}</div>" for value in fields)
    lines.append("</div>")
    return lines


def is_form_layout_html(text: str) -> bool:
    """True for a restored form header/footer HTML fragment (not a content table)."""
    return bool(re.search(r'<div\b[^>]*class="[^"]*\bdocclean-form-layout\b', text or "", re.I))


def _split_gfm_row(line: str) -> list[str]:
    value = line.strip()
    if value.startswith("|"):
        value = value[1:]
    if value.endswith("|") and not value.endswith("\\|"):
        value = value[:-1]
    return [part.strip().replace("\\|", "|") for part in re.split(r"(?<!\\)\|", value)]


def is_form_layout_markdown(text: str) -> bool:
    """True for our blank-header GFM layout table (2-col form header or footer row)."""
    lines = (text or "").strip().splitlines()
    if len(lines) < 3 or not lines[0].lstrip().startswith("|") or not MD_TABLE_SEP.match(lines[1]):
        return False
    if any(cell.strip() for cell in _split_gfm_row(lines[0])):
        return False
    has_br = False
    field_labels = 0
    for row in lines[2:]:
        if not row.lstrip().startswith("|"):
            continue
        for cell in _split_gfm_row(row):
            if _BR_RE.search(cell):
                has_br = True
            for part in _BR_RE.split(cell):
                if part.strip() and is_form_field_line(part.strip()):
                    field_labels += 1
    return field_labels >= 2 and (has_br or len(_split_gfm_row(lines[0])) >= 2)


def _is_notes_start(text: str) -> bool:
    return bool(_INSTRUCTION_RE.match((text or "").strip()))


def _group_fields(block) -> list[str] | None:
    """Return all field strings if a raw paragraph block is only form fields."""
    if block.kind != "para":
        return None
    out: list[str] = []
    for line in block.text.splitlines():
        if not line.strip():
            continue
        parts = _split_field_line(line)
        if not parts:
            return None
        out.extend(parts)
    return out or None


def _raw_groups(blocks) -> list[dict]:
    groups: list[dict] = []
    current = None
    for index, block in enumerate(blocks):
        fields = _group_fields(block)
        if fields:
            if current is None:
                current = {"start": index, "end": index, "fields": []}
            current["end"] = index
            current["fields"].extend(fields)
        elif current is not None:
            groups.append(current)
            current = None
    if current is not None:
        groups.append(current)
    for group in groups:
        group["code"] = _code_of(group["fields"])
    return groups


def _find_layout_path(artifacts) -> Path | None:
    for artifact in artifacts or []:
        try:
            path = Path(str(artifact))
        except (TypeError, ValueError):
            continue
        if path.name.lower() == "layout.json" and path.is_file():
            return path
    return None


def _add_footer_from_raw(entries: list[tuple[str, float]], fields: list[str], offset: int) -> None:
    for i, text in enumerate(fields):
        entries.append((text.strip(), float(i + offset)))


def restore_form_layouts(markdown: str, artifacts) -> tuple[str, LayoutRestoreReport]:
    """Replace fragmentary form header/footer lines with HTML layout blocks using boxes.

    The function is text-preserving: only line arrangement changes.  When a code/field
    cannot be matched or layout.json is absent, the input is returned unchanged.
    """
    report = LayoutRestoreReport()
    text = (markdown or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text or ("docclean-form-layout" in text) or any(
            is_form_layout_markdown(b.text) for b in parse_markdown(text)
            if b.kind == "table"):
        return text, report
    layout_path = _find_layout_path(artifacts)
    if layout_path is None:
        return text, report
    try:
        layout_data = json.loads(layout_path.read_text(encoding="utf-8"))
        forms = extract_layout_forms(layout_data)
    except (OSError, ValueError, TypeError) as exc:
        report.warned.append(f"表格版面 JSON 无法解析，保留原始顺序：{exc}")
        return text, report
    if not forms:
        return text, report

    blocks = parse_markdown(text)
    groups = _raw_groups(blocks)
    by_code: dict[str, list[dict]] = defaultdict(list)
    for group in groups:
        if group["code"]:
            by_code[group["code"]].append(group)
    header_ops: list[tuple[int, int, list[str]]] = []
    delete_indices: set[int] = set()
    insert_ops: list[tuple[int, list[str]]] = []

    for form in forms:
        candidates = by_code.get(form.code)
        if not candidates:
            continue
        group = candidates.pop(0)
        start_i = blocks[group["start"]].line - 1
        end_i = blocks[group["end"]].end_line
        header_ops.append((start_i, end_i, _form_header_html(form.left, form.right)))
        report.headers += 1

        # Footer/raw footer detection: the remainder of this section, up to the next
        # heading (usually "填报说明：") or the next matched form-header group.
        footer_block_ids: list[int] = []
        table_ids: list[int] = []
        j = group["end"] + 1
        while j < len(blocks):
            block = blocks[j]
            if block.kind == "heading" or _is_notes_start(block.text):
                break
            # Only a next form *header* group stops the scan.  The footer field
            # block is itself a raw group (without a table code) and must still
            # be collected for deletion.  The previous always-break condition
            # skipped exactly that block and left old footer lines duplicated.
            if any(g["start"] == j and g.get("code") for g in groups):
                break
            if block.kind == "table":
                table_ids.append(j)
            elif block.kind == "para" and _group_fields(block) is not None:
                footer_block_ids.append(j)
            j += 1
        if not table_ids:
            continue
        footer_entries: list[tuple[str, float]] = []
        for x_index, field_text in enumerate(form.footer):
            footer_entries.append((field_text, float(x_index)))
        for offset, block_id in enumerate(footer_block_ids, start=20):
            raw_fields = _group_fields(blocks[block_id]) or []
            _add_footer_from_raw(footer_entries, raw_fields, offset)
        footers = _best_footers(footer_entries)
        if len(footers) < 2:
            report.missing_footers += 1
            report.warned.append(
                f"表单 {form.code}（第 {form.page} 页）表尾仅识别到 {len(footers)} 个字段，未恢复为多列表尾；原文字段已保留，请对照原页补核"
            )
            continue
        for block_id in footer_block_ids:
            block = blocks[block_id]
            delete_indices.add(block.line - 1)
            delete_indices.add(block.end_line)
        for block_id in table_ids:
            block = blocks[block_id]
            delete_indices.add(block.end_line - 1)
        # We use whole-line ranges for deletions and explicit insertion points below.
        for block_id in footer_block_ids:
            b = blocks[block_id]
            header_ops.append((b.line - 1, b.end_line, []))
        last_table = blocks[table_ids[-1]]
        insert_ops.append((last_table.end_line, [""] + _form_footer_html(footers) + [""]))
        report.footers += 1
        if len(footers) < 3:
            report.partial_footers += 1
            report.warned.append(
                f"表单 {form.code}（第 {form.page} 页）表尾只识别到 {len(footers)} 个字段，按已识别的 {len(footers)} 列恢复；缺失字段未编造，请对照原页补核"
            )

    if not header_ops and not insert_ops:
        return text, report

    # Resolve all original-index operations with a single forward pass.
    by_start: dict[int, list[tuple[int, list[str]]]] = defaultdict(list)
    for start_i, end_i, replacement in header_ops:
        by_start[start_i].append((end_i, replacement))
    for pos, lines_to_add in insert_ops:
        by_start[pos].append((pos, lines_to_add))
    out: list[str] = []
    i = 0
    original = text.split("\n")
    while i <= len(original):
        ops = by_start.get(i)
        if not ops:
            if i < len(original):
                out.append(original[i])
            i += 1
            continue
        # Deletion/replacement consumes [start,end), insertion consumes nothing.
        # All header/footer ranges are disjoint; process by longest end first.
        for end_i, replacement in sorted(ops, key=lambda item: item[0], reverse=True):
            if end_i > i:
                out.extend(replacement)
            else:
                out.extend(replacement)
        consumed = max((end_i for end_i, _ in ops), default=i)
        i = consumed if consumed > i else i + 1
    result = "\n".join(out)
    result = re.sub(r"\n{4,}", "\n\n\n", result)
    return result, report
