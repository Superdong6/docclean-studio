"""轻量 Markdown 结构解析器（保留行号，供清洗与质检复用）。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterable

HEADING_RE = re.compile(r"^(#{1,6})[ \t]+(.*?)[ \t]*#*[ \t]*$")
KEYWORD_RE = re.compile(r"^\*\*([^*\n]{1,60})\*\*[ \t]*$")
IMAGE_ONLY_RE = re.compile(r"^!\[([^\]]*)\]\(([^)]+)\)[ \t]*$")
HTML_TABLE_START = re.compile(r"^\s*<table\b", re.IGNORECASE)
HTML_TABLE_END = re.compile(r"</table>\s*$", re.IGNORECASE)
HTML_FORM_START = re.compile(
    r"^\s*<div\b[^>]*class=[\"\'][^\"\']*\bdocclean-form-layout\b",
    re.IGNORECASE)
MD_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$")
LIST_RE = re.compile(r"^\s{0,3}(?:[-*+]|\d{1,3}[.)]|[a-zA-Z][.)]|[（(]\d{1,3}[）)]|[①-⑳])\s+\S")
FENCE_RE = re.compile("^\\s*(?:```|~~~)")
TOC_TITLE_RE = re.compile(r"^\s*(?:#{1,6}\s*)?(?:目\s*次|目\s*录|contents?)\s*$", re.IGNORECASE)
PAGE_NUMBER_RES = (
    re.compile(r"^\s*[-—–]?\s*\d{1,4}\s*[-—–]?\s*$"),
    re.compile(r"^\s*第\s*\d{1,4}\s*页(?:\s*[/／]?\s*共\s*\d{1,4}\s*页)?\s*$"),
    re.compile(r"^\s*[Pp]age\s*\d{1,4}(?:\s*of\s*\d{1,4})?\s*$"),
    re.compile(r"^\s*\d{1,4}\s*[/／]\s*\d{1,4}\s*$"),
)


@dataclass
class Block:
    kind: str                     # heading|para|list|table|formula|image|code|html
    text: str
    line: int = 0
    level: int = 0
    keyword: str = ""
    meta: dict = field(default_factory=dict)

    @property
    def end_line(self) -> int:
        return self.line + max(0, self.text.count("\n"))


def _is_blank(line: str) -> bool:
    return not line.strip()


def parse_markdown(markdown: str) -> list[Block]:
    """把 Markdown 解析为块序列。行号从 1 开始，与文件一致。"""

    lines = (markdown or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[Block] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if _is_blank(line):
            i += 1
            continue
        # 代码块
        if FENCE_RE.match(line):
            fence = line.strip()[:3]
            j = i + 1
            while j < n and not lines[j].strip().startswith(fence):
                j += 1
            text = "\n".join(lines[i:j + 1])
            blocks.append(Block("code", text, i + 1, meta={"fence": fence}))
            i = j + 1
            continue
        # HTML 表格
        if HTML_TABLE_START.match(line):
            j = i
            pieces = []
            while j < n:
                pieces.append(lines[j])
                if HTML_TABLE_END.search(lines[j]):
                    break
                j += 1
            text = "\n".join(pieces)
            blocks.append(Block("table", text, i + 1, meta={"html": True}))
            i = j + 1
            continue
        # 从 MinerU 版面坐标恢复的表单表头/表尾：一个带嵌套 div 的 HTML 布局块。
        if HTML_FORM_START.match(line):
            j = i
            depth = 0
            while j < n:
                depth += len(re.findall(r"<div\b", lines[j], re.IGNORECASE))
                depth -= len(re.findall(r"</div\s*>", lines[j], re.IGNORECASE))
                if depth <= 0:
                    break
                j += 1
            text = "\n".join(lines[i:j + 1])
            blocks.append(Block("html", text, i + 1,
                                meta={"html": True, "form_layout": True}))
            i = j + 1
            continue
        # Markdown 表格
        if line.lstrip().startswith("|") and i + 1 < n and MD_TABLE_SEP.match(lines[i + 1]):
            j = i + 2
            while j < n and lines[j].lstrip().startswith("|"):
                j += 1
            text = "\n".join(lines[i:j])
            blocks.append(Block("table", text, i + 1, meta={"html": False}))
            i = j
            continue
        # 独立公式
        if line.strip().startswith("$$"):
            j = i
            if line.strip() == "$$":
                j = i + 1
                while j < n and lines[j].strip() != "$$":
                    j += 1
                j = min(j, n - 1)
            text = "\n".join(lines[i:j + 1])
            blocks.append(Block("formula", text, i + 1))
            i = j + 1
            continue
        m = HEADING_RE.match(line)
        if m:
            blocks.append(Block("heading", m.group(2), i + 1, level=len(m.group(1))))
            i += 1
            continue
        m = KEYWORD_RE.match(line.strip())
        if m:
            blocks.append(Block("keyword", m.group(1).strip(), i + 1))
            i += 1
            continue
        m = IMAGE_ONLY_RE.match(line.strip())
        if m:
            blocks.append(Block("image", line.strip(), i + 1,
                                meta={"alt": m.group(1), "src": m.group(2)}))
            i += 1
            continue
        if LIST_RE.match(line):
            j = i + 1
            while j < n and not _is_blank(lines[j]) and (
                    LIST_RE.match(lines[j]) or lines[j].startswith(("  ", "\t"))):
                j += 1
            text = "\n".join(lines[i:j])
            blocks.append(Block("list", text, i + 1))
            i = j
            continue
        # 段落：合并到空行，遇到结构行即止
        j = i + 1
        while j < n and not _is_blank(lines[j]) and not _starts_structure(lines[j]):
            j += 1
        text = "\n".join(lines[i:j]).strip()
        blocks.append(Block("para", text, i + 1))
        i = j
    return blocks


def _starts_structure(line: str) -> bool:
    return bool(
        HEADING_RE.match(line)
        or KEYWORD_RE.match(line.strip())
        or LIST_RE.match(line)
        or FENCE_RE.match(line)
        or HTML_TABLE_START.match(line)
        or HTML_FORM_START.match(line)
        or line.strip().startswith("$$")
        or IMAGE_ONLY_RE.match(line.strip())
    )


def render_blocks(blocks: Iterable[Block]) -> str:
    out: list[str] = []
    for block in blocks:
        if block.kind == "heading":
            out.append("#" * max(1, min(6, block.level)) + " " + block.text.strip())
            out.append("")
        elif block.kind == "keyword":
            out.append(f"**{block.text.strip()}**")
        elif block.kind in ("para", "list", "table", "formula", "image", "code", "html"):
            out.append(block.text.strip())
            out.append("")
        else:
            out.append(block.text.strip())
            out.append("")
    return "\n".join(out).strip() + "\n"


def iter_line_numbers(markdown: str, pattern: re.Pattern) -> list[tuple[int, str]]:
    hits = []
    for idx, line in enumerate((markdown or "").split("\n"), start=1):
        if pattern.search(line):
            hits.append((idx, line))
    return hits


def is_page_number_line(line: str) -> bool:
    return any(p.match(line) for p in PAGE_NUMBER_RES)


def looks_like_toc_title(line: str) -> bool:
    return bool(TOC_TITLE_RE.match(line.strip()))
