"""Markdown 清洗：结构归一、分段、关键词、表格、图片、元数据拼装。

原则：只做格式化与可审计的修复；不删正文、不改法律含义、不补造内容。
"""

from __future__ import annotations

import hashlib
import math
import os
import re
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Callable
from urllib.parse import unquote

from .analysis.keywords import (
    anchor_key, keyword_quality, strip_numbering, suggest_keyword,
)
from .config.defaults import SegmentRule
from .config.defaults import CATEGORY_BY_KEY, METADATA_TEMPLATES
from .markdown_parser import (
    Block, HTML_TABLE_START, IMAGE_ONLY_RE, KEYWORD_RE, LIST_RE, is_page_number_line, parse_markdown,
)
from .form_layout import is_form_layout_markdown
from .markdown_tables import md_table_to_html, normalize_html_table, split_inline_table_notes
from .models import ImageAsset, MetadataBlock
from .utils import (
    count_cjk, is_document_routing_line, is_form_field_block, is_form_field_line,
    safe_filename, split_glued_form_fields, split_sentences,
)

LAW_ARTICLE_RE = re.compile(r"^(第[一二三四五六七八九十百千零〇0-9]+条)\s*(.*)$")
CHAPTER_RE = re.compile(r"^(第[一二三四五六七八九十百千零〇0-9]+[章节编篇部分])\s*(.*)$")
NUMBERED_ITEM_RE = re.compile(
    r"^\s*(?:[0-9]{1,3}(?:\.[0-9]{1,3}){0,4}|[A-Za-z]\d+(?:\.[0-9]{1,3})+|[a-z][)）]"
    r"|[①-⑳]|[（(][0-9一二三四五六七八九十]{1,3}[)）])[.．、]?\s+\S")
ITEM_NUMBER_PREFIX_RE = re.compile(
    r"^\s*(?:[0-9]{1,3}[.．、)]|[（(][0-9一二三四五六七八九十]{1,3}[)）]|[①-⑳]|[a-zA-Z][)）])\s*")
TOP_LEVEL_ITEM_RE = re.compile(
    r"^\s*(?:[0-9]{1,3}(?:\.[0-9]{1,3}){0,4}|[①-⑳]"
    r"|[（(][0-9一二三四五六七八九十]{1,3}[)）])[.．、]?\s+\S")
FIGURE_CAPTION_RE = re.compile(
    r"^\s*(图|表)\s*((?:[A-Za-z]\s*[.．-]?\s*)?[0-9０-９]+"
    r"(?:\s*[-.．]\s*[0-9０-９]+)*)\s*(.*)$")
LAW_ARTICLE_HEAD_RE = re.compile(r"^第[一二三四五六七八九十百千零〇0-9]+条$")
SPACED_LEGAL_HEAD_RE = re.compile(
    r"^\s*第\s*([一二三四五六七八九十百千零〇○0-9０-９](?:[\s\u3000]*[一二三四五六七八九十百千零〇○0-9０-９])*)"
    r"\s*([章节编篇部分条])(.*)$"
)
SUBITEM_RE = re.compile(
    r"^\s*(?:[（(][0-9一二三四五六七八九十]{1,3}[)）]|[a-zA-Z][)）]|[①-⑳])\s*")
FRONT_DATE_RE = re.compile(
    r"^[（(]?\s*(?:\d{4}\s*[年./-]\s*\d{1,2}\s*[月./-]\s*\d{1,2}\s*日?|\d{4}-\d{2}-\d{2})")
# 公文常见的中文序号独立短行（无 Markdown 标记时由本地结构化规则补标题）。
# 只接受短标题；带句末标点、冒号或句号的文字仍按正文保留，避免把列举说明误判成标题。
_CHINESE_TOP_HEADING_RE = re.compile(r"^([一二三四五六七八九十百]{1,3})、\s*(\S.*)$")
_CHINESE_SUB_HEADING_RE = re.compile(
    r"^([（(])([一二三四五六七八九十百]{1,3})([)）])\s*(\S.*)$")
_HEADING_FORBIDDEN_END = tuple("。！？!?；;：:，,、")


def _normalize_spaced_legal_number(text: str) -> str:
    """修复 OCR 在法定编号/标题汉字间插入的空格，并保留编号后的单个空格。

    只处理行首 ``第…章/条`` 且编号或标题内部确有空格的情形，避免触碰正文
    内的条款引用（如“第十条第二款规定”）。不改动任何编号或文字。
    """
    m = SPACED_LEGAL_HEAD_RE.match(text)
    if not m:
        return text
    number_raw, unit, rest_raw = m.group(1), m.group(2), m.group(3)
    rest = rest_raw.strip()
    has_spaced_number = bool(re.search(r"\s", number_raw))
    has_spaced_title = bool(re.search(r"[\u4e00-\u9fff][\s\u3000]+[\u4e00-\u9fff]", rest))
    if not (has_spaced_number or has_spaced_title):
        return text
    number = re.sub(r"\s+", "", number_raw)
    rest = re.sub(r"(?<=[\u4e00-\u9fff])[\s\u3000]+(?=[\u4e00-\u9fff，。；：、！？（）《》〈〉“”])", "", rest)
    return f"第{number}{unit}" + ((" " + rest) if rest else "")


def _looks_like_inline_article_reference(rest: str) -> bool:
    """“第十九条、第二十二条第二款、……”这类列举不是独立条文的标题。"""
    value = rest.strip()
    if not value:
        return False
    if value[0] in "、，,；;：:。.）)":
        return True
    return bool(re.match(r"^第[一二三四五六七八九十百千零〇0-9]+(?:款|项|目)", value))


ZERO_WIDTH_RE = re.compile("[\u200b-\u200f\ufeff\u2060]")
# 期刊/网站栏目标题：出现在正文最前面时属于版式标签，不是文档标题。
def _is_keyword_line(line: str) -> bool:
    """关键词行；允许行尾两个半角空格（Markdown 硬换行）。"""

    return bool(re.match(r"^\*\*[^*\n]{1,60}\*\*[ \t]*$", line or ""))


LEADING_SECTION_TITLES = {
    "政策动态", "学会动态", "工作动态", "行业动态", "科技动态", "地方动态",
    "简讯", "动态", "卷首语", "编者按", "本刊特稿", "特别报道", "政策法规",
    "政策发布", "通知公告", "图片新闻", "工作简报", "情况通报", "编者的话",
}


@dataclass
class Repair:
    line: int
    action: str
    before: str
    after: str
    reason: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CleanOptions:
    remove_page_numbers: bool = True
    remove_repeated_headers: bool = False
    normalize_fullwidth: bool = True
    fix_spacing: bool = True
    convert_tables: bool = True
    add_keywords: bool = True
    rename_images: bool = True
    merge_title_into_metadata: bool = True
    ocr_images: bool = False


@dataclass
class CleanResult:
    markdown: str
    repairs: list[Repair] = field(default_factory=list)
    keywords: list[dict] = field(default_factory=list)
    images: list[ImageAsset] = field(default_factory=list)
    preservation: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    stats: dict = field(default_factory=dict)
    # 仅本地规则无法概括的块；由管线按稳定 block_id 批量询问模型。
    keyword_requests: list[dict] = field(default_factory=list)


def _lines_of(markdown: str) -> list[str]:
    return (markdown or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")


def _looks_like_table_caption(text: str) -> bool:
    return bool(re.match(r"^\s*表\s*[0-9０-９]", text or ""))


def _looks_like_figure_caption(text: str) -> bool:
    return bool(re.match(r"^\s*图\s*[0-9０-９]", text or ""))


_LINK_TARGET_ATTRIBUTE_RE = re.compile(
    r"\b(?:src|href|poster|data|action|cite|background)\s*=\s*"
    r"(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", re.IGNORECASE)
_REFERENCE_DEFINITION_RE = re.compile(r"^[ \t]{0,3}\[[^\]\n]+\]:[^\n]*")
_AUTOLINK_RE = re.compile(r"<[A-Za-z][A-Za-z0-9+.-]*:[^<>\n]*>")
_RAW_URL_RE = re.compile(r"https?://[^\s<>]+", re.IGNORECASE)


def _inline_link_end(text: str, bracket: int) -> int:
    """返回 ![alt](target) 的右括号位置；不支持的嵌套/跨行语法返回 -1。"""

    if bracket < 0 or bracket >= len(text) or text[bracket] != "[":
        return -1
    depth = 0
    i = bracket
    while i < len(text) and text[i] != "\n":
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == "[":
            depth += 1
        elif text[i] == "]":
            depth -= 1
            if depth == 0:
                break
        i += 1
    if depth != 0 or i + 1 >= len(text) or text[i + 1] != "(":
        return -1
    # 链接目标允许路径中含空格、成对括号以及可选的 title；只找真正的右括号。
    j = i + 2
    parens = 0
    quote = ""
    while j < len(text) and text[j] != "\n":
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if quote:
            if ch == quote:
                quote = ""
        elif ch in "\"'":
            # 路径中的撇号在 Markdown 里通常需要转义；引号只作为可选 title 起点。
            if j > i + 2 and text[j - 1].isspace():
                quote = ch
        elif ch == "(":
            parens += 1
        elif ch == ")":
            if parens == 0:
                return j
            parens -= 1
        j += 1
    return -1


def _markdown_target_spans(text: str) -> list[tuple[int, int]]:
    """列出不可被文字规范化修改的 Markdown/HTML/URL 目标区间（左闭右开）。"""

    spans: list[tuple[int, int]] = []
    n = len(text)
    i = 0
    while i < n:
        if text[i] == "[" or (text[i] == "!" and i + 1 < n and text[i + 1] == "["):
            start = i + 1 if text[i] == "!" else i
            closing = _inline_link_end(text, start)
            if closing >= 0:
                # 从 '](' 的 '(' 到右括号整段保护，包含路径、空格与可选 title。
                open_paren = text.index("(", start + 1)
                spans.append((open_paren, closing + 1))
                i = closing + 1
                continue
        if i == 0 or text[i - 1] == "\n":
            m = _REFERENCE_DEFINITION_RE.match(text, i)
            if m:
                colon = text.index(":", m.start())
                spans.append((colon, m.end()))
                i = m.end()
                continue
        i += 1
    for pattern in (_AUTOLINK_RE, _LINK_TARGET_ATTRIBUTE_RE, _RAW_URL_RE):
        spans.extend(m.span() for m in pattern.finditer(text))
    spans.sort()
    merged: list[tuple[int, int]] = []
    for start, end in spans:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return merged


def _map_outside_markdown_targets(text: str, transform: Callable[[str], str]) -> str:
    """仅对链接目标之外的文字执行 text transform，链接与 HTML src/href 原样保留。"""

    spans = _markdown_target_spans(text)
    if not spans:
        return transform(text)
    tokens: list[str] = []
    pieces: list[str] = []
    cursor = 0
    for index, (start, end) in enumerate(spans):
        pieces.append(text[cursor:start])
        token = f"\ue000L{index}\ue001"
        tokens.append(text[start:end])
        pieces.append(token)
        cursor = end
    pieces.append(text[cursor:])
    masked = transform("".join(pieces))
    for index, value in enumerate(tokens):
        masked = masked.replace(f"\ue000L{index}\ue001", value)
    return masked


def _fullwidth_chars(text: str) -> str:
    out = []
    for ch in text:
        code = ord(ch)
        if 0xFF10 <= code <= 0xFF19 or 0xFF21 <= code <= 0xFF3A or 0xFF41 <= code <= 0xFF5A:
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
    return "".join(out)


def _clean_inline_core(text: str) -> str:
    text = ZERO_WIDTH_RE.sub("", text)
    text = text.replace("\u00a0", " ").replace("\u3000", " ")
    # 先去掉中文之间成串的排版空白（"第二段  文字"），再统一其他多空格。
    # 只删两个以上：像《环境影响评价技术导则 总纲》里的单个空格是标准
    # 名称的一部分，不能当成 OCR 空白一起删掉。
    text = re.sub(r"(?<=[\u3400-\u4dbf\u4e00-\u9fff])[ \t]{2,}(?=[\u3400-\u4dbf\u4e00-\u9fff])", "", text)
    text = re.sub(r"[ \t\u3000]{2,}", " ", text)
    # 标准号内部不应留空格：GB/T 1.1 — 2009 -> GB/T 1.1—2009
    text = re.sub(
        r"\b([A-Z]{2,}(?:/[A-Z]{1,3})?)\s*(\d+(?:\.\d+)*)\s*[—–-]\s*(\d{4})\b",
        r"\1 \2—\3", text)
    # 中英文之间、数字与单位之间的空格保留；不再把单个中文间空格
    # 当作噪声删除（标准名可能依赖它），成串空白已在上方安全清掉。
    text = re.sub(r"\s+([，。；：、！？])", r"\1", text)
    text = re.sub(r"(?<=[，。；：、！？])[ \t]+(?=[\u3400-\u4dbf\u4e00-\u9fff])", "", text)
    return text.strip()


def _clean_inline(text: str) -> str:
    """规范化正文文字，但绝不改动 Markdown 链接目标/HTML src/href/URL。"""

    return _map_outside_markdown_targets(text, _clean_inline_core)


def _join_plain(lines: list[str]) -> str:
    """合并同一段落内的软换行：中文直接相连，英文两侧保留空格。"""

    text = ""
    for line in lines:
        if not text:
            text = line
            continue
        if re.search(r"[A-Za-z0-9]$", text) and re.match(r"[A-Za-z0-9]", line):
            text += " " + line
        else:
            text += line
    return text.strip()


class Cleaner:
    def __init__(self, *, doc_name: str, category: str, rule: SegmentRule,
                 settings: dict | None = None, images_dir: str | Path | None = None,
                 options: CleanOptions | None = None,
                 ocr: Callable[[Path], str] | None = None,
                 remote_keywords: dict[str, str] | None = None,
                 remote_keyword_ids: dict[str, str] | None = None):
        self.doc_name = doc_name
        self.category = category
        self.rule = rule
        self.settings = settings or {}
        self.images_dir = Path(images_dir) if images_dir else None
        self.options = options or CleanOptions()
        self.ocr = ocr
        self.repairs: list[Repair] = []
        self.warnings: list[str] = []
        self.keywords: list[dict] = []
        self.images: list[ImageAsset] = []
        self._fig_seq = 0
        self._heading_keyword_used: set[str] = set()
        self._heading_keywords: dict[str, set[str]] = {}
        self._in_article = False
        self._article_pending = False
        self._section_keyword = ""
        self._heading_keyword_active = False
        self.standard_no = ""
        self.remote_keywords = dict(remote_keywords or {})
        # P1：稳定 block_id -> 模型候选关键词（只用于本地规则无法概括的块）。
        self.remote_keyword_ids = dict(remote_keyword_ids or {})
        self.keyword_requests: list[dict] = []
        self._requested_ids: set[str] = set()
        self._last_keyword_source = "local"
        self._last_keyword_weak = False

    # ------------------------------------------------------------------
    def clean(self, raw_markdown: str, metadata: MetadataBlock | None = None) -> CleanResult:
        if metadata is not None:
            std = metadata.get("标准号")
            if std is not None:
                self.standard_no = re.sub(r"\s+", "", std.value or "")
        text = (raw_markdown or "").replace("\r\n", "\n").replace("\r", "\n")
        text, removed_toc = self._pre_normalize(text)
        blocks = parse_markdown(text)
        blocks = self._normalize_blocks(blocks)
        if metadata is not None:
            title = (metadata.get("中文名称") or metadata.get("标题"))
            if title and title.value and title.value != "待核实":
                blocks = self._strip_leading_title(blocks, title.value.strip())
            blocks = self._strip_standard_cover(blocks, metadata)
            blocks = self._strip_duplicate_cover_fields(blocks, metadata)
        body = self._render_body(blocks)
        if metadata is not None and self.options.merge_title_into_metadata:
            # 删除与元数据重复的首个一级标题，避免标题重复
            first_title = metadata.get("中文名称") or metadata.get("标题")
            body = self._drop_duplicate_title(body, first_title.value if first_title else "")
        parts: list[str] = []
        if metadata is not None:
            from .analysis.metadata import render_metadata_block
            meta_text = render_metadata_block(metadata)
            if meta_text:
                parts.append(meta_text)
        if removed_toc:
            # 目次条目逐行独立。原实现只有裸换行，CommonMark 会把所有条目
            # 渲染成同一段；这里只补行尾两个空格的硬换行，不改条目和顺序。
            toc_lines = removed_toc.split("\n")
            toc_lines = [
                toc_lines[0],
                *[ln.rstrip() + "  " if ln.strip() else "" for ln in toc_lines[1:]],
            ]
            toc_block = "\n".join(toc_lines)
            if self.category == "standard":
                first, _, rest = toc_block.partition("\n")
                m = re.match(r"^(#{1,6}\s*)(目\s*次|目\s*录|contents?)\s*$",
                             first.strip(), re.IGNORECASE)
                if m:
                    label = "目录" if "录" in m.group(2) else "目次"
                    toc_block = f"{first.strip()}\n**{label}**  "
                    if rest.strip():
                        toc_block += "\n" + rest.lstrip("\n")
            parts.append(toc_block + "\n")
        parts.append(body.strip() + "\n")
        cleaned = re.sub(r"\n{3,}", "\n\n", "\n".join(parts)).strip() + "\n"
        preservation = self._preservation_report(text, cleaned)
        stats = {
            "chars_before": count_cjk(text),
            "chars_after": count_cjk(cleaned),
            "paragraphs": sum(1 for b in blocks if b.kind in ("para", "list")),
            "keywords": len(self.keywords),
            "repairs": len(self.repairs),
        }
        return CleanResult(markdown=cleaned, repairs=self.repairs, keywords=self.keywords,
                           images=self.images, preservation=preservation,
                           warnings=self.warnings, stats=stats)

    # ------------------------------------------------------------------
    @staticmethod
    def _looks_like_toc_entry(text: str) -> bool:
        """目录条目通常带点线/省略号引导符和页码，正文标题没有。"""

        compact = text.strip()
        if not compact:
            return True
        return bool(re.search(r"(?:\.{2,}|…{2,}|·{2,})\s*[0-9IVXLCivxlc]+\s*$", compact))

    @staticmethod
    def _toc_key(text: str) -> str:
        """用于比较目次条目与正文标题（忽略空格、点线引导符和尾页码）。"""
        core = re.sub(r"^\s{0,3}#{1,6}\s*", "", text.strip())
        core = re.sub(r"(?:\.{2,}|…{2,}|·{2,})\s*[0-9IVXLCivxlc]+\s*$", "", core)
        core = re.sub(r"\s+(?:\d+|[IVXLCivxlc]+)\s*$", "", core)
        return re.sub(r"\s+", "", core)

    @classmethod
    def _is_toc_item(cls, text: str) -> bool:
        """无点线的 Word 目次条目（第一章/第一节/1.1/附录/前言）也属于目次。"""
        s = text.strip()
        if not s:
            return False
        if cls._looks_like_toc_entry(s):
            return True
        if re.match(r"^#{0,3}\s*第[一二三四五六七八九十百千零〇0-9]+[章节编篇部分]\s*", s):
            return True
        if re.match(r"^#{0,3}\s*(?:前言|引言|参考文献|索引|致谢|附录\s*[A-Z])\s*$", s):
            return True
        if re.match(r"^\d+(?:\.\d+){0,4}\s+\S", s) and len(s) <= 80:
            return True
        return False

    def _pre_normalize(self, text: str) -> tuple[str, str]:
        lines = _lines_of(text)
        out: list[str] = []
        previous_out_blank = False
        toc_title = ""
        toc_entries: list[str] = []
        toc_seen: set[str] = set()
        toc_done = False
        in_toc = False
        for idx, line in enumerate(lines, start=1):
            original_line = line
            line = _normalize_spaced_legal_number(line)
            if line != original_line:
                self.repairs.append(Repair(
                    idx, "标题编号空格规范化", original_line.strip(), line.strip(),
                    "修复 OCR 在章/条编号与标题汉字间插入的多余空格；不增删编号或文字，编号与名称间保留一个空格"))
            if is_page_number_line(line) and self.options.remove_page_numbers:
                self.repairs.append(Repair(idx, "移除页码", line.strip(), "", "独立页码行不属于正文"))
                continue
            stripped = line.strip()
            toc_head = re.match(r"^#{0,3}\s*(?:目\s*次|目\s*录|contents?)\s*$", stripped, re.IGNORECASE)
            if toc_head and not toc_done:
                in_toc = True
                label = "目录" if "录" in toc_head.group(0) else "目次"
                toc_title = f"## {label}"
                continue
            if in_toc:
                # 空行只是目次排版噪声，不是目次条目；不能让它把条目断开。
                if not stripped:
                    continue
                # 无点线目次看到“只有标题、没有正文”的重复章名，就是正文开始了。
                # 旧逻辑要等到遇到长段/句号才结束目次，会把首个正文章节、首个条文吞掉。
                duplicate_heading = (self._toc_key(stripped) in toc_seen and
                                     self._is_toc_item(stripped) and
                                     not self._looks_like_toc_entry(stripped))
                body_heading = stripped.startswith("#")
                body_article = bool(LAW_ARTICLE_RE.match(stripped)) and not self._looks_like_toc_entry(stripped)
                body_para = (not self._is_toc_item(stripped) and
                             (len(stripped) > 60 or stripped.endswith(("。", "；", ";"))))
                if duplicate_heading or body_heading or body_article or body_para:
                    in_toc = False
                    toc_done = True
                    # 当前行是正文，继续走下面的规范化，不能 continue 丢掉。
                else:
                    if self._is_toc_item(stripped):
                        # 目录项跨行：若上一项已见同样章名则是正文重复，前面已处理；
                        # 无编号续行属于同一目次条目，合并但不改条目顺序和文字。
                        toc_entries.append(stripped)
                        toc_seen.add(self._toc_key(stripped))
                    elif toc_entries:
                        toc_entries[-1] = _join_plain([toc_entries[-1], stripped])
                        toc_seen.add(self._toc_key(toc_entries[-1]))
                    else:
                        # 没有可归属条目的短行（目次说明等）也保留，不能从成果消失。
                        toc_entries.append(stripped)
                    continue
            if not line.strip():
                if line:
                    self.repairs.append(Repair(idx, "清理空行空白", line, "",
                                               "空行仅含空白字符；改为标准空行，不删除结构分隔"))
                if previous_out_blank:
                    self.repairs.append(Repair(idx, "清理多余空行", "", "",
                                               "连续多个空行合并为一个段落/结构分隔空行"))
                    continue
                out.append("")
                previous_out_blank = True
                continue
            previous_out_blank = False
            if self.options.normalize_fullwidth and re.search(r"[\uff01-\uff5e]", line):
                new = self._fullwidth_line(line)
                if new != line:
                    self.repairs.append(Repair(idx, "全角转半角", line.strip(), new.strip(),
                                               "统一数字/字母为半角"))
                    line = new
            if self.options.fix_spacing:
                new = self._clean_inline_line(line)
                if stripped.startswith("#"):
                    # 标准标题编号规范化：G. 1 -> G.1，附录F -> 附录 F。
                    new = re.sub(r"^(#{1,6}\s+)([A-Za-z])\s*[.．]\s*(\d)",
                                 r"\1\2.\3", new)
                    new = re.sub(r"^(#{1,6}\s+)附录\s*([A-Z])",
                                 r"\1附录 \2", new)
                    # 逐字去中文间空格后，章节标题编号与名称之间要补回恰好一个空格。
                    new = re.sub(
                        r"^(#{1,6}\s+)(第[一二三四五六七八九十百千零〇0-9]+[章节编篇部分条])(?=\S)",
                        r"\1\2 ", new)
                if new != line and new:
                    self.repairs.append(Repair(idx, "空白规范化", line.strip(), new,
                                               "合并多余空格并去除零宽字符"))
                    line = new
            out.append(line)
            previous_out_blank = False
        toc_lines = ([toc_title] + toc_entries) if toc_title else []
        return "\n".join(out), "\n".join(toc_lines).strip()

    @staticmethod
    def _fullwidth_line(line: str) -> str:
        # 路径中的全角/半角字符是实际文件名的一部分，不能跟着正文一起转换。
        return _map_outside_markdown_targets(line, _fullwidth_chars)

    @staticmethod
    def _clean_inline_line(line: str) -> str:
        """清理单行空白；保留嵌套列表的缩进（Markdown 依赖缩进表达层次）。"""
        if not line.strip():
            return ""
        indent_len = len(line) - len(line.lstrip(" \t"))
        indent, body = line[:indent_len], line[indent_len:]
        # 只对真正的列表项保留缩进。普通正文的行首空格（OCR 排版噪声）仍然清掉。
        if indent and LIST_RE.match(body):
            return indent + _clean_inline(body)
        return _clean_inline(line)

    # ------------------------------------------------------------------
    @staticmethod
    def _paragraph_ends_sentence(text: str) -> bool:
        """只有句末标点才说明这一段完整；逗号、顿号等断行不算段落边界。"""
        return text.rstrip().endswith(("。", "！", "？", "!", "?", "…", "；", ";", "：", ":", ".", "”", "」"))

    @staticmethod
    def _looks_like_new_para(text: str) -> bool:
        s = text.lstrip()
        if not s:
            return True
        if is_document_routing_line(s):
            return True
        if is_form_field_block(s):
            return True
        if s.startswith(("#", "**", "|", "<table", "$", "![", "http://", "https://", "- ", "* ")):
            return True
        if re.match(r"^(?:[（(]?[一二三四五六七八九十百千0-9]+[）)、.．]|[①-⑳]|[a-zA-Z][.)）])\s*", s):
            return True
        if CHAPTER_RE.match(s):
            return True
        article = LAW_ARTICLE_RE.match(s)
        if article and not _looks_like_inline_article_reference(article.group(2)):
            return True
        if re.match(r"^(?:表|图)\s*[A-Za-z0-9一二三四五六七八九十]+", s):
            return True
        return False

    @staticmethod
    def _is_reference_section_heading(text: str) -> bool:
        """规范性引用文件/引用标准/参考文献内的每条标准都是独立条目。"""

        return bool(re.fullmatch(r"(?:规范性引用文件|引用标准|参考文献)", strip_numbering(text).strip()))

    def _merge_paragraph_fragments(self, blocks: list[Block]) -> list[Block]:
        """合并 MinerU 按排版行拆开的同段碎片（前一碎片没有句末标点才跨块合并）。

        云端 MinerU 会把同一个句子按视觉行拆成多个段落。旧实现要求前块无
        换行，且连接时保留 ``\n``，所以一条跨三行以上的正文只能两两合并；
        换行仍然留在段落文本里，后续 ``_segment`` 把每行当小段，只有第一行
        被送去请求关键词。这里改为把软换行接成一个真实段落（只合并缺句末
        标点的连续碎片），让关键词请求拿到完整句子；逐次合并会保留首块行号。
        合并只删除排版换行/在英文单词之间补一个空格，不改动任何字词。
        """
        out: list[Block] = []
        in_reference_section = False
        for block in blocks:
            if block.kind == "heading":
                # 引用文件条目通常没有句号，若参与碎片合并会被粘成一整段，
                # 丢失每条标准的边界。引用章节之内保持每个条目为独立段落。
                in_reference_section = self._is_reference_section_heading(block.text)
                out.append(block)
                continue
            if in_reference_section:
                out.append(block)
                continue
            if (block.kind == "para" and out and out[-1].kind == "para"
                    and block.line > 0 and out[-1].line > 0
                    and not self._paragraph_ends_sentence(out[-1].text)
                    and not self._looks_like_new_para(out[-1].text)
                    and not self._looks_like_new_para(block.text)):
                prev = out[-1]
                before = (prev.text.rstrip()[-60:] + "\n" + block.text.strip()[:120])
                merged_text = _join_plain(prev.text.strip().split("\n") +
                                          block.text.strip().split("\n"))
                out[-1] = Block("para", merged_text, prev.line, keyword=prev.keyword, meta=dict(prev.meta))
                self.repairs.append(Repair(block.line, "合并段落碎片", before,
                                           merged_text[:240],
                                           "OCR 将同一句话按视觉行拆成多个段落；连续合并至句末并仅去除软换行，未改写文字"))
                continue
            out.append(block)
        return out

    def _normalize_blocks(self, blocks: list[Block]) -> list[Block]:
        out: list[Block] = []
        dropped_headers = 0
        kept: list[Block] = []
        for idx, block in enumerate(blocks):
            if block.kind == "para" and self.options.remove_repeated_headers:
                if self._is_repeated_noise(block, blocks):
                    dropped_headers += 1
                    self.repairs.append(Repair(block.line, "移除重复页眉页脚", block.text,
                                               "", "同一文本在文档中重复出现且形态像页眉"))
                    continue
            kept.append(block)
        source_blocks = (kept if self.category == "standard"
                         else self._merge_paragraph_fragments(kept))
        for idx, block in enumerate(source_blocks):
            if block.kind == "para":
                for new_block in self._split_heading_like(block):
                    if new_block.kind in ("table", "image"):
                        new_block = self._prepare_media(new_block, out)
                    out.append(new_block)
                continue
            if block.kind in ("table", "image"):
                block = self._prepare_media(block, out)
            out.append(block)
        out = self._attach_caption_below(out)
        if self.category == "standard":
            for i, item in enumerate(out):
                if item.kind == "para" and re.fullmatch(r"附录\s*[A-Z]", item.text.strip()):
                    out[i] = Block("heading", item.text.strip(), item.line, level=2)
            out = self._merge_standard_headings(out)
            out = self._drop_standard_running_headers(out)
            # 标准的“3.1 / 标题 / 正文”要先做条款标题合并，再合并真正同段的排版碎片。
            out = self._merge_paragraph_fragments(out)
        out = self._merge_broken_heading_fragments(out)
        out = self._unfold_article_heading_fragments(out)
        out = self._normalize_chapter_section_levels(out)
        return out

    # 被 OCR 拆开的文档题名续行不能带结构标题，且合并后必须落在这些常见文种上。
    _TITLE_TAIL_SUFFIXES = (
        "条例", "办法", "规定", "通知", "意见", "方案", "规划", "细则",
        "决定", "决议", "通告", "公告", "指南", "指引", "导则", "规范",
        "标准", "准则", "法律", "办法", "规定", "法",
    )
    _STRUCTURAL_TITLE_RE = re.compile(
        r"^(?:第[一二三四五六七八九十百千零〇0-9]+[章节编篇部分条]|目[录次]|附录|附件|前言|引言|参考文献)" )

    def _merge_broken_heading_fragments(self, blocks: list[Block]) -> list[Block]:
        """合并 OCR 拆成两个标题的题名，如 H1 缺“条例”且下一 H2 只有“复条例”。"""
        out: list[Block] = []
        i = 0
        while i < len(blocks):
            block = blocks[i]
            if block.kind == "heading" and len(re.sub(r"\s+", "", block.text)) >= 12 \
                    and not self._paragraph_ends_sentence(block.text):
                fragments = [block]
                combined = block.text.strip()
                j = i + 1
                while j < len(blocks) and blocks[j].kind == "heading":
                    nxt = blocks[j]
                    nt = nxt.text.strip()
                    if (len(re.sub(r"\s+", "", nt)) > 18 or self._STRUCTURAL_TITLE_RE.match(nt)
                            or re.search(r"[。；;！？]", nt)):
                        break
                    combined = _join_plain([combined, nt])
                    fragments.append(nxt)
                    j += 1
                if len(fragments) > 1 and combined.endswith(self._TITLE_TAIL_SUFFIXES):
                    self.repairs.append(Repair(
                        block.line, "标题断行合并", " / ".join(x.text.strip() for x in fragments),
                        combined, "OCR 将同一题名拆成多个 Markdown 标题；按题名文种后缀合并，不改动字词"))
                    out.append(Block("heading", combined, block.line, level=block.level,
                                      meta=dict(block.meta)))
                    i = j
                    continue
            out.append(block)
            i += 1
        return out

    def _unfold_article_heading_fragments(self, blocks: list[Block]) -> list[Block]:
        """把“第X条 + 被截断的正文首行”恢复为条文标题和完整正文段落。"""
        out: list[Block] = []
        i = 0
        while i < len(blocks):
            block = blocks[i]
            if block.kind == "heading" and self.category in ("law", "policy", "standard"):
                m = LAW_ARTICLE_RE.match(block.text.strip())
                rest = m.group(2).strip() if m else ""
                if (m and rest and len(re.sub(r"\s+", "", rest)) >= 18
                        and i + 1 < len(blocks) and blocks[i + 1].kind == "para"
                        and not self._paragraph_ends_sentence(rest)
                        and not self._looks_like_new_para(blocks[i + 1].text)):
                    full = _join_plain([m.group(1) + " " + rest, blocks[i + 1].text.strip()])
                    before = (block.text.strip() + " \u23ce " + blocks[i + 1].text.strip())[:260]
                    j = i + 2
                    while (j < len(blocks) and blocks[j].kind == "para"
                           and not self._paragraph_ends_sentence(full)
                           and not self._looks_like_new_para(blocks[j].text)):
                        full = _join_plain([full, blocks[j].text.strip()])
                        j += 1
                    split = self._split_heading_like(Block("para", full, block.line))
                    if (split and split[0].kind == "heading"
                            and LAW_ARTICLE_HEAD_RE.fullmatch(split[0].text.strip())):
                        after = split[0].text.strip() + " \u23ce " + (split[1].text.strip() if len(split) > 1 else "")
                        self.repairs.append(Repair(
                            block.line, "条文断行标题恢复", before, after[:260],
                            "OCR 把同一条文的首行误标为标题；按第X条边界恢复条文标题，续接后续正文，不改字词"))
                        out.extend(split)
                        i = j
                        continue
            out.append(block)
            i += 1
        return out

    def _normalize_chapter_section_levels(self, blocks: list[Block]) -> list[Block]:
        """按其真实层级确定 章/节/条 的 Markdown 标题级别。

        同一分类里，无节的法条仍用 `## 第一条`（与法规样例一致）；只有
        当原文出现 `第X节` 时才把节降为 H2、其下条文降为 H3，避免把节与
        章并列为 H1 或把条文当节的同级标题。
        """
        in_section = False
        adjusted: list[Block] = []
        for block in blocks:
            if block.kind == "heading":
                title = block.text.strip()
                if self.category == "policy":
                    chinese = self._chinese_ordinal_heading(title)
                    if chinese:
                        normalized, level = chinese
                        if normalized != block.text or block.level != level:
                            self._record_chinese_heading(block.line, block.text, normalized, level)
                            block = Block("heading", normalized, block.line,
                                          level=level, meta=dict(block.meta))
                        adjusted.append(block)
                        continue
                m = CHAPTER_RE.match(title)
                if m:
                    is_section = m.group(1).endswith("节")
                    in_section = is_section
                    level = 2 if is_section else 1
                    if block.level != level:
                        block = Block("heading", block.text, block.line,
                                      level=level, meta=dict(block.meta))
                elif LAW_ARTICLE_HEAD_RE.fullmatch(title):
                    level = 3 if in_section else 2
                    if block.level != level:
                        block = Block("heading", block.text, block.line,
                                      level=level, meta=dict(block.meta))
            adjusted.append(block)
        return adjusted

    # ------------------------------------------------------------------
    _NUM_HEADING_RE = re.compile(r"^(\d+(?:\.\d+){0,4})$")
    _STD_LINE_RE = re.compile(
        r"^(?:[A-Z]{2,}(?:/[A-Z]{1,3})?)\s*\d+(?:\.\d+)*\s*[—–-]\s*\d{4}$",
        re.IGNORECASE)

    @staticmethod
    def _term_line(text: str) -> bool:
        clean = text.strip()
        if not clean or len(clean) > 80 or "\n" in clean:
            return False
        if re.search(r"[。；;！？]$", clean):
            return False
        if clean.startswith(("下列", "本文件", "本标准", "本规范", "其中", "注", "表", "图")):
            return False
        return bool(re.search(r"[\u4e00-\u9fff]", clean) or re.search(r"[A-Za-z]", clean))

    _APPENDIX_RE = re.compile(
        r"^附录\s*([A-Z])\s*(?:[（(]([^）)]*)[)）])?\s*(.*)$")
    _APPENDIX_KIND_RE = re.compile(r"^[（(](资料性附录|规范性附录)[)）]$")

    def _merge_standard_headings(self, blocks: list[Block]) -> list[Block]:
        """合并 MinerU 拆开的标准条款号/附录标题，并把句子误判的标题降为正文。"""

        out: list[Block] = []
        idx = 0
        while idx < len(blocks):
            block = blocks[idx]
            if block.kind == "heading":
                text = block.text.strip()
                # “# 以下给出的是一个……”是正文句，不是标题。
                if not re.match(r"^(?:\d|附录)", text) and (
                        text.startswith(("以下", "其中", "注")) or text.endswith("。")):
                    block = Block("para", text, block.line)
                    blocks[idx] = block
            appendix = (self._APPENDIX_RE.match(block.text.strip())
                        if block.kind == "heading" else None)
            if appendix:
                letter = appendix.group(1)
                kind = (appendix.group(2) or "").strip()
                rest = (appendix.group(3) or "").strip()
                j = idx + 1
                if not kind and j < len(blocks) and blocks[j].kind in ("heading", "para"):
                    mkind = self._APPENDIX_KIND_RE.match(blocks[j].text.strip())
                    if mkind:
                        kind = mkind.group(1)
                        j += 1
                if not rest and j < len(blocks) and blocks[j].kind in ("heading", "para"):
                    nxt = blocks[j]
                    nxt_text = nxt.text.strip()
                    if self._term_line(nxt_text) \
                            and not nxt_text.startswith(("表", "图", "附录")) \
                            and not self._NUM_HEADING_RE.match(nxt_text):
                        rest = nxt_text
                        j += 1
                title = f"附录 {letter}"
                if kind:
                    title += f"（{kind}）"
                if rest:
                    title += " " + rest
                if title != block.text.strip():
                    self.repairs.append(Repair(
                        block.line, "标题合并", block.text, title,
                        "附录编号、附录性质和名称被拆成多行，合并为一个标题"))
                    block = Block("heading", title, block.line,
                                  level=block.level, meta=dict(block.meta))
                out.append(block)
                idx = j
                continue
            m = (self._NUM_HEADING_RE.match(block.text.strip())
                 if block.kind == "heading" else None)
            if not m:
                out.append(block)
                idx += 1
                continue
            candidate = ""
            consumed = 0
            if idx + 1 < len(blocks):
                nxt = blocks[idx + 1]
                nxt_text = nxt.text.strip()
                if nxt.kind == "heading" and not self._NUM_HEADING_RE.match(nxt_text) \
                        and not nxt_text.startswith("附录") and self._term_line(nxt_text):
                    candidate = nxt_text
                    consumed = 1
                elif nxt.kind == "para" and self._term_line(nxt_text):
                    candidate = nxt_text
                    consumed = 1
            if not candidate:
                out.append(block)
                idx += 1
                continue
            merged = Block("heading", f"{m.group(1)} {candidate}", block.line,
                           level=block.level, meta=dict(block.meta))
            self.repairs.append(Repair(
                block.line, "标题合并", f"{block.text} / {candidate}", merged.text,
                "条款号与术语/标题被拆成两行，合并为一个标题"))
            out.append(merged)
            idx += 1 + consumed
        return out

    def _drop_standard_running_headers(self, blocks: list[Block]) -> list[Block]:
        """删除每页重复的标准号页眉；封面标准号已进入元数据区。"""

        if not self.standard_no:
            return blocks
        target = re.sub(r"\s+", "", self.standard_no)
        out: list[Block] = []
        for block in blocks:
            if block.kind in ("heading", "para"):
                text = block.text.strip()
                if self._STD_LINE_RE.match(text) and re.sub(r"\s+", "", text) == target:
                    self.repairs.append(Repair(
                        block.line, "删除页眉标准号", text, "",
                        "标准号页眉属于版式，不是正文；标准号已在元数据区"))
                    continue
            out.append(block)
        return out

    def _prepare_media(self, block: Block, out: list[Block]) -> Block:
        if block.kind == "table":
            if is_form_layout_markdown(block.text):
                # MinerU layout-restored form header/footer is a GFM layout table,
                # not a content table: preserve its blank-header shape and do not
                # attach a caption or convert it to an HTML content table.
                return block
            if block.text.lstrip().lower().startswith("<table"):
                # MinerU 常输出 <table><tr><td>；补 thead/tbody 与表头 th 后再做结构校验。
                normalized = normalize_html_table(block.text)
                normalized = split_inline_table_notes(normalized)
                if normalized != block.text:
                    self.repairs.append(Repair(
                        block.line, "表格结构规范化", block.text[:80],
                        normalized[:80], "补齐 thead/tbody 与表头行，保留合并单元格属性"))
                    block = Block("table", normalized, block.line,
                                  meta={**block.meta, "html": True})
            elif self.options.convert_tables and not block.meta.get("html"):
                try:
                    html = md_table_to_html(block.text)
                except Exception as exc:
                    self.warnings.append(f"第{block.line}行表格转换失败：{exc}")
                    return block
                self.repairs.append(Repair(block.line, "表格转 HTML", block.text[:80],
                                           html[:80], "统一使用 HTML 表格以保留结构"))
                block = Block("table", html, block.line, meta={**block.meta, "html": True})
        block = self._attach_caption(block, out)
        if block.kind == "table" and block.meta.get("html") and not is_form_layout_markdown(block.text):
            from .markdown_tables import remove_outer_table_borders
            bordered = remove_outer_table_borders(block.text)
            if bordered != block.text:
                self.repairs.append(Repair(
                    block.line, "去除表格外边缘线", "HTML 表格含外框线", "保留内部格线",
                    "按项目模板仅去掉最外层边框，文字、合并单元格与表名不变"))
                block = Block("table", bordered, block.line, meta={**block.meta, "html": True})
        return block

    def _attach_caption(self, block: Block, out: list[Block]) -> Block:
        """把表格/图片前一行的“表X …/图X …”并入 caption 或图片说明。"""

        if block.meta.get("caption"):
            return block
        idx = len(out) - 1
        while idx >= 0 and out[idx].kind == "para" and not out[idx].text.strip():
            idx -= 1
        if idx < 0:
            return block
        prev = out[idx]
        if prev.kind != "para" or "\n" in prev.text:
            return block
        cap = prev.text.strip()
        if len(cap) > 80 or re.search(r"[。！？；]$", cap):
            return block
        m = FIGURE_CAPTION_RE.match(cap)
        if not m:
            # 没有“表X”编号但以“一览表/统计表/情况表”等结尾的短行，也视为表格名称；
            # 只对表格启用，避免把普通句子误并进图片说明。
            if not (block.kind == "table" and 4 <= len(cap) <= 60
                    and cap.endswith(("表", "一览表", "统计表", "情况表", "明细表"))):
                return block
        elif block.kind == "table" and m.group(1) != "表":
            return block
        # 图/表题可能写在图片下方。前一媒体尚无题名时，这行不能误归给
        # 紧邻的下一张图片或下一个表格；留给 _attach_caption_below 处理。
        if idx > 0:
            above = out[idx - 1]
            if above.kind == "image" and not above.meta.get("caption") and m:
                return block
            if (above.kind == "table" and not above.meta.get("caption")
                    and m and m.group(1) == "表"):
                return block
        del out[idx:]
        block.meta["caption"] = cap
        if block.kind == "image":
            block.meta["alt"] = cap
            block.text = re.sub(r"!\[[^\]]*\]\(", f"![{cap}](", block.text, count=1)
            self.repairs.append(Repair(block.line, "图名并入图片说明", cap, "",
                                       "图号图名作为图片替代文本，避免正文重复"))
        else:
            from .markdown_tables import html_table_caption, wrap_caption_html
            if not html_table_caption(block.text):
                block.text = wrap_caption_html(cap, block.text)
            self.repairs.append(Repair(block.line, "表名并入表格", cap, "",
                                       "表名作为 <caption>，保证表格关键词与表结构绑定"))
        return block

    def _attach_caption_below(self, blocks: list[Block]) -> list[Block]:
        """图/表标题在图片下方时也归属该图片，避免图号图名丢失。"""
        out: list[Block] = []
        i = 0
        while i < len(blocks):
            block = blocks[i]
            out.append(block)
            i += 1
            if block.kind not in ("image", "table") or block.meta.get("caption"):
                continue
            if block.kind == "table" and is_form_layout_markdown(block.text):
                continue
            if block.kind == "table":
                from .markdown_tables import html_table_caption
                if html_table_caption(block.text):
                    continue
            if i >= len(blocks):
                continue
            nxt = blocks[i]
            cap = nxt.text.strip() if nxt.kind == "para" else ""
            if not cap or "\n" in cap or len(cap) > 80 or re.search(r"[。！？；]$", cap):
                continue
            m = FIGURE_CAPTION_RE.match(cap)
            if not m:
                continue
            if block.kind == "table" and m.group(1) != "表":
                continue
            block.meta["caption"] = cap
            if block.kind == "image":
                block.meta["alt"] = cap
                block.text = re.sub(r"!\[[^\]]*\]\(", f"![{cap}](", block.text, count=1)
                self.repairs.append(Repair(nxt.line, "图名并入图片说明", cap, "",
                                           "图片下方图号图名作为图片替代文本，配合原文图表命名"))
            else:
                from .markdown_tables import html_table_caption, wrap_caption_html
                if not html_table_caption(block.text):
                    block.text = wrap_caption_html(cap, block.text)
                self.repairs.append(Repair(nxt.line, "表名并入表格", cap, "",
                                           "表格下方表名作为 caption，保证表格关键词绑定表结构"))
            i += 1
        return out

    def _is_repeated_noise(self, block: Block, blocks: list[Block]) -> bool:
        text = block.text.strip()
        if len(text) <= 40 and text.count("\n") == 0:
            same = sum(1 for b in blocks if b.kind == "para" and b.text.strip() == text)
            if same >= 3 and (block.line < 6 or block.line % 1 == 0):
                return True
        return False

    def _split_heading_like(self, block: Block) -> list[Block]:
        """把法规“第X条 …”“第X章 …”与标准条款号拆为标题 + 正文。

        多行段落逐行判断：结构行独立，普通行按语义合并为一个段落。
        """

        if is_form_field_block(block.text):
            # 表头/表尾是逐字段的填写行，不能当 OCR 软换行拼成一句。
            out_fields: list[Block] = []
            for offset, line in enumerate(block.text.split("\n")):
                stripped = line.strip()
                if stripped:
                    out_fields.append(Block(
                        "para", stripped, block.line + offset,
                        meta={**block.meta, "form_field": True},
                    ))
            return out_fields or [block]
        split_fields = split_glued_form_fields(block.text)
        if len(split_fields) > 1:
            return [Block("para", part, block.line, meta={**block.meta, "form_field": True})
                    for part in split_fields]
        if "\n" not in block.text:
            return self._split_one(block, block.text.strip(), block.line)
        out: list[Block] = []
        buffer: list[str] = []
        table_buf: list[str] = []
        offset = 0

        def flush() -> None:
            if buffer:
                text = _join_plain(buffer)
                if text:
                    out.extend(self._split_one(block, text, block.line + offset - len(buffer)))
                buffer.clear()

        def flush_table() -> None:
            if table_buf:
                out.append(Block("table", "\n".join(table_buf),
                                 block.line + offset - len(table_buf)))
                table_buf.clear()

        for line in block.text.split("\n"):
            offset += 1
            stripped = line.strip()
            if not stripped:
                flush()
                flush_table()
                continue
            split_fields = split_glued_form_fields(stripped)
            if len(split_fields) > 1:
                flush()
                flush_table()
                for part in split_fields:
                    out.append(Block("para", part, block.line + offset - 1,
                                     meta={**block.meta, "form_field": True}))
                continue
            if is_form_field_line(stripped):
                flush()
                flush_table()
                out.append(Block("para", stripped, block.line + offset - 1,
                                 meta={**block.meta, "form_field": True}))
                continue
            if stripped.startswith("|"):
                flush()
                table_buf.append(stripped)
                continue
            flush_table()
            image = IMAGE_ONLY_RE.match(stripped)
            if image:
                flush()
                out.append(Block("image", stripped, block.line + offset - 1,
                                 meta={"alt": image.group(1).strip(),
                                       "src": image.group(2).strip()}))
                continue
            if FIGURE_CAPTION_RE.match(stripped) and len(stripped) <= 80 \
                    and not re.search(r"[。！？；]$", stripped):
                flush()
                out.append(Block("para", stripped, block.line + offset - 1))
                continue
            if FRONT_DATE_RE.match(stripped) and len(stripped) <= 90 and "。" not in stripped:
                flush()
                out.append(Block("para", stripped, block.line + offset - 1))
                continue
            head = self._structural_line(stripped, block.line + offset - 1)
            if head is not None:
                flush()
                kind, text, level = head
                if kind == "heading":
                    out.append(Block("heading", text, block.line + offset - 1, level=level))
                else:
                    out.extend(self._split_one(block, text, block.line + offset - 1))
            else:
                buffer.append(stripped)
        flush()
        flush_table()
        return out or [block]

    def _chinese_ordinal_heading(self, text: str) -> tuple[str, int] | None:
        """识别公文“一、指导思想”“（一）调查目的”式独立短标题（政策类启用）。

        只接受短标题且拒绝句末句号/冒号/分号，避免把以中文序号开头的
        正文引用误转结构。编号和文字原样保留；去掉编号后的多余空白。
        """
        if self.category != "policy":
            return None
        s = (text or "").strip()
        if not s or len(s) > 48 or "\n" in s:
            return None
        top = _CHINESE_TOP_HEADING_RE.fullmatch(s)
        if top:
            num, name = top.group(1), top.group(2).strip()
            prefix, level = f"{num}、", 2
        else:
            sub = _CHINESE_SUB_HEADING_RE.fullmatch(s)
            if not sub:
                return None
            num, name = sub.group(2), sub.group(4).strip()
            prefix, level = f"（{num}）", 3
        if len(name) < 2 or len(name) > 30:
            return None
        if name.endswith(_HEADING_FORBIDDEN_END):
            return None
        if any(ch in name for ch in "。！？；!?;"):
            return None
        if any(ch in name for ch in ("[", "|", "<", ">", "{", "}", chr(34))):
            return None
        return prefix + name, level

    def _record_chinese_heading(self, line: int, text: str, title: str, level: int) -> None:
        self.repairs.append(Repair(
            line, "中文序号标题化", text, "#" * level + " " + title,
            "独立短行按公文中文序号层级识别为 Markdown 标题；保留原编号、文字和顺序"))

    def _structural_line(self, text: str, line: int = 0):
        m = CHAPTER_RE.match(text)
        if m:
            title = m.group(1) + ((" " + m.group(2).strip()) if m.group(2).strip() else "")
            return ("heading", title, 2 if m.group(1).endswith("节") else 1)
        chinese = self._chinese_ordinal_heading(text)
        if chinese:
            title, level = chinese
            self._record_chinese_heading(line, text, title, level)
            return ("heading", title, level)
        if self.category in ("law", "policy", "standard"):
            m = LAW_ARTICLE_RE.match(text)
            if (m and len(m.group(1)) <= 16 and m.group(2).strip()
                    and not _looks_like_inline_article_reference(m.group(2))):
                return ("article", text, 0)
            if self.category == "standard":
                m = re.match(r"^(\d+(?:\.\d+){1,4})\s+(\S.{0,40})$", text)
                if m and not re.search(r"[。；;]$", text) and len(text) <= 48:
                    return ("heading", text, min(m.group(1).count(".") + 1, 4))
        return None

    def _split_one(self, block: Block, text: str, line: int) -> list[Block]:
        text = text.strip()
        if not text:
            return []
        if self.category == "standard" and len(text) <= 80 and not text.endswith("。"):
            appx = re.match(
                r"^附录\s*([A-Z])\s*(?:[（(](资料性|规范性)附录[)）])?\s*(.*)$", text)
            if appx and (appx.group(2) or appx.group(3)):
                title = f"附录 {appx.group(1)}"
                if appx.group(2):
                    title += f"（{appx.group(2)}）"
                rest = (appx.group(3) or "").strip()
                if rest:
                    title += " " + rest
                return [Block("heading", title, line, level=2)]
        m = CHAPTER_RE.match(text)
        if m:
            title = m.group(1) + ((" " + m.group(2).strip()) if m.group(2).strip() else "")
            return [Block("heading", title, line,
                          level=2 if m.group(1).endswith("节") else 1)]
        chinese = self._chinese_ordinal_heading(text)
        if chinese:
            title, level = chinese
            self._record_chinese_heading(line, text, title, level)
            return [Block("heading", title, line, level=level)]
        if self.category in ("law", "policy", "standard"):
            m = LAW_ARTICLE_RE.match(text)
            if (m and len(m.group(1)) <= 16
                    and not _looks_like_inline_article_reference(m.group(2))):
                head, rest = m.group(1), m.group(2).strip()
                if rest:
                    self.repairs.append(Repair(line, "条文标题化", text, head + " / " + rest,
                                               "条文编号独立成标题，正文另起"))
                    return [Block("heading", head, line, level=2),
                            Block("para", rest, line)]
                return [Block("heading", head, line, level=2)]
            if self.category == "standard":
                m = re.match(r"^(\d+(?:\.\d+){1,4})\s+(\S.{0,40})$", text)
                if m and not re.search(r"[。；;]$", text) and len(text) <= 48:
                    return [Block("heading", text, line, level=min(m.group(1).count(".") + 1, 4))]
        return [Block("para", text, line)]

    # ------------------------------------------------------------------
    def _render_body(self, blocks: list[Block]) -> str:
        out: list[str] = []
        heading_ctx = ""
        pending_keyword: str | None = None
        prev_kind = ""
        for block in blocks:
            if block.kind == "heading":
                # 上一行是关键词时，下一行直接是标题/正文，不能插入空行。
                if out and out[-1] != "" and not _is_keyword_line(out[-1]):
                    out.append("")
                level = max(1, min(6, block.level))
                title = block.text.strip()
                out.append("#" * level + " " + title)
                heading_ctx = title
                prev_kind = "heading"
                pending_keyword = None
                self._section_keyword = ""
                self._heading_keyword_active = False
                # 纯“第X条”条号标题不生成“****第一条****”式关键词；
                # 条文关键词由条文首段生成，符合“关键词不含条号”。
                pure_article = bool(LAW_ARTICLE_HEAD_RE.match(title)) and \
                    self.category in ("law", "policy", "standard")
                kw = "" if pure_article else self._heading_keyword(title)
                if kw and self.options.add_keywords:
                    # 每一级编号标题都有关键词（含 1/1.1/1.1.1），紧贴标题下一行；
                    # 标题名称明确时直接取名称并去编号，标题下的首个正文段落不再重复加词。
                    out.append(f"**{kw}**  ")
                    self.keywords.append(self._kw_record(kw, block, "heading"))
                    self._heading_keyword_used.add(title)
                    self._section_keyword = kw
                    self._heading_keyword_active = True
                is_article = pure_article
                self._in_article = is_article
                self._article_pending = is_article
                continue
            if block.kind == "keyword":
                pending_keyword = block.text.strip()
                if self._article_pending:
                    self._article_pending = False
                continue
            if block.kind in ("table", "image"):
                kw = self._handle_media(block, heading_ctx)
                if out and out[-1] != "":
                    out.append("")
                if kw:
                    out.append(f"**{kw}**  ")
                    self.keywords.append(self._kw_record(kw, block, "media"))
                out.append(block.text.strip())
                out.append("")
                prev_kind = block.kind
                continue
            if block.kind == "formula":
                if out and out[-1] != "":
                    out.append("")
                out.append(block.text.strip())
                out.append("")
                prev_kind = "formula"
                continue
            if block.kind == "code":
                if out and out[-1] != "":
                    out.append("")
                out.append(block.text.strip())
                out.append("")
                prev_kind = "code"
                continue
            if block.kind == "list":
                self._render_list(block, heading_ctx, out)
                prev_kind = "list"
                continue
            if block.kind == "para":
                self._render_paragraph(block, heading_ctx, out, prev_kind)
                prev_kind = "para"
                continue
            if block.text.strip():
                out.append(block.text.strip())
                out.append("")
        # 去掉标题后多余空行（标题后紧跟正文时不空行；这里做收尾整理）
        while out and out[-1] == "":
            out.pop()
        return "\n".join(out)

    def _render_paragraph(self, block: Block, heading: str, out: list[str],
                          prev_kind: str) -> None:
        text = block.text.strip()
        if not text or KEYWORD_RE.match(text):
            return
        if block.meta.get("form_field"):
            # 表单字段逐行保留原文，以两空格硬换行；字段值不是实质正文段落，
            # 不提取也不请求关键词。相邻字段行仍然不插入空行。
            if out and out[-1] != "" and prev_kind not in ("heading", "para"):
                out.append("")
            out.append(text + "  ")
            return
        if is_document_routing_line(text):
            # 发文字号、主送机关是公文版式标头，不是实质正文；保留文字与分行，
            # 不为其生成关键词，也不发送给模型做关键词概括。
            out.append(text + "  ")
            return
        segments = self._segment(text)
        # 同一标题下连续正文段落不插入空行；段落用两个尾随空格保留硬换行，
        # 让渲染预览仍能区分相邻段落。标题、表格、公式、列表等特殊结构
        # 的空行由 _render_body 单独处理。
        if out and out[-1] != "" and prev_kind not in ("heading", "para"):
            out.append("")
        subitem = bool(SUBITEM_RE.match(text))
        hint = heading
        if heading and heading in self._heading_keyword_used:
            hint = ""
        # 文档总标题/超长公文标题不适合直接当段落关键词；只让真正的节标题参与概括。
        if hint and (hint == self.doc_name or len(re.sub(r"\s+", "", hint)) > 20
                     or "关于印发" in hint):
            hint = ""
        if FRONT_DATE_RE.match(text) and len(text) <= 90 and "。" not in text:
            if count_cjk(text) > 20 or "修订" in text:
                # 检索导向：公布/施行/修订信息不要用“发布信息”这类结构标签。
                if "修订" in text:
                    label = "修订情况"
                elif "实施" in text or "施行" in text:
                    label = "施行日期"
                elif "通过" in text or "公布" in text:
                    label = "公布施行"
                else:
                    label = "发布日期"
                out.append(f"**{label}**  ")
                self.keywords.append(self._kw_record(label, block, "front"))
                out.append(text + "  ")
                return
            # 只有日期的短段落不满足关键词长度门槛，直接保留正文。
            out.append(text + "  ")
            return
        lead = self._in_article and self._article_pending
        multi = len(segments) > 1
        shared_kw = ""
        if multi:
            # A long paragraph is one semantic unit: balance the chunks, compute
            # one topic keyword for the whole unit, and repeat the same keyword
            # before every chunk.  Never let each chunk invent a different label.
            if subitem and not lead:
                shared_kw = ""
            elif self.category == "standard" and not self._heading_keyword_active:
                shared_kw = ""
            elif self._in_article and not lead:
                shared_kw = ""
            else:
                # When the heading already provided the keyword, derive a more
                # specific topic label instead of duplicating the heading twice.
                topic_hint = "" if self._heading_keyword_active else hint
                block_id = self._block_id(text, heading, block.line)
                shared_kw = self._keyword_for(
                    text, heading=topic_hint, is_new=True, force=lead,
                    avoid_key=heading, block_id=block_id)
                if shared_kw == heading and self._heading_keyword_active:
                    shared_kw = ""
                if (not self.remote_keyword_ids and not subitem
                        and (lead or count_cjk(text) > self.rule.min_chars_for_keyword)
                        and not (self._in_article and not lead)):
                    self._request_keyword(block_id, text, heading, block.line)
        for idx, seg in enumerate(segments):
            force = lead and idx == 0
            if multi:
                kw = shared_kw
            elif subitem and not force:
                # a）/（b）等从属分点由父标题或所在条目统摄，不单独加关键词。
                kw = ""
            elif self.category == "standard" and not self._heading_keyword_active:
                # 标准前言等无标题正文沿用标准规则，不为短段生成碎片关键词。
                kw = ""
            elif self._heading_keyword_active and idx == 0 and not force:
                # 标题关键词已经紧贴标题；标题下首段不重复加词。
                kw = ""
            elif self._in_article and not force:
                # 同一法条只保留一个关键词：后续独立段落由首段/首段分段的词统摄，
                # 避免同一条文出现多个互不相同的碎片关键词。
                kw = ""
            else:
                block_id = self._block_id(seg, heading, block.line)
                kw = self._keyword_for(seg, heading=hint, is_new=True, force=force,
                                       avoid_key=heading, block_id=block_id)
                # 所有需要关键词的独立正文都交给模型重新概括要旨（不只把
                # “本地兜底可能不准”的块送去）。旧实现只在本地词很弱时请求，
                # 模型看不到条文全貌，容易退回截首句/泛化标签。
                # 从属分点、已有标题关键词的段、同一条文的后续段不重复请求。
                eligible_for_summary = (
                    not self.remote_keyword_ids
                    and not subitem
                    and not self._heading_keyword_active
                    and (force or count_cjk(seg) > self.rule.min_chars_for_keyword)
                    and not (self._in_article and not force))
                if eligible_for_summary:
                    self._request_keyword(block_id, seg, heading, block.line)
            if kw:
                out.append(f"**{kw}**  ")
                self.keywords.append(self._kw_record(kw, block, "para"))
                if hint:
                    self._heading_keyword_used.add(heading)
            out.append(seg + "  ")
        if lead:
            self._article_pending = False

    def _long_list_topic(self, text: str, heading: str, block: Block) -> str:
        """Topic keyword for one long list item under an already-keyworded heading."""
        if not self.options.add_keywords:
            return ""
        topic_text = ITEM_NUMBER_PREFIX_RE.sub("", text, count=1).strip() or text
        block_id = self._block_id(topic_text, heading, block.line)
        kw = self._keyword_for(topic_text, heading="", is_new=True, force=True,
                               avoid_key=heading, block_id=block_id)
        if kw == heading:
            # Do not duplicate the heading keyword on two consecutive lines; the
            # heading keyword already covers this section, while every long chunk
            # will share the more specific topic label below.
            kw = ""
        if not self.remote_keyword_ids:
            self._request_keyword(block_id, topic_text, heading, block.line)
        return kw

    def _emit_long_list_item(self, item: list[str], block: Block, out: list[str],
                             keyword: str, source: str) -> bool:
        """Split one over-limit list item at balanced sentence boundaries.

        The first chunk keeps any '1.'/'（一）' numbering; continuation chunks do
        not get invented numbering.  Every chunk gets the same keyword.
        """
        text = " ".join(line.strip() for line in item)
        if len(text) <= self.rule.max_chars:
            return False
        segments = self._segment(text)
        if len(segments) <= 1:
            return False
        for segment in segments:
            if keyword:
                out.append(f"**{keyword}**  ")
                self.keywords.append(self._kw_record(keyword, block, source))
            out.append(segment + "  ")
        out.append("")
        return True

    def _render_list(self, block: Block, heading: str, out: list[str]) -> None:
        lines = [l for l in block.text.split("\n") if l.strip()]
        if not lines:
            return
        items: list[list[str]] = []
        for line in lines:
            if NUMBERED_ITEM_RE.match(line) or not items:
                items.append([line])
            else:
                items[-1].append(line)
        independent = any(TOP_LEVEL_ITEM_RE.match(i[0]) for i in items)
        if out and out[-1] != "":
            out.append("")
        if self._heading_keyword_active:
            # The heading keyword covers short items; a long item is semantically
            # split and gets one more-specific keyword repeated on every chunk.
            for item in items:
                text = " ".join(x.strip() for x in item)
                if len(text) > self.rule.max_chars:
                    kw = self._long_list_topic(text, heading, block)
                    if self._emit_long_list_item(item, block, out, kw, "list-item"):
                        continue
                out.extend(x.rstrip() for x in item)
            out.append("")
            return
        if self.category == "standard":
            # Standard subitems are covered by the clause heading keyword.  Long
            # ones still need semantic splitting, but never a new keyword.
            for item in items:
                if not self._emit_long_list_item(item, block, out, "", "list"):
                    out.extend(x.rstrip() for x in item)
            out.append("")
            return
        if self._in_article:
            # One keyword covers the whole article/list; a long item repeats that
            # same keyword for each chunk so a chunk is never left unlabeled.
            whole = " ".join(x.strip() for x in lines)
            kw = ""
            block_id = self._block_id(whole, heading, block.line)
            if self._article_pending:
                kw = self._keyword_for(whole, heading=heading, is_new=True, force=True,
                                       block_id=block_id)
                if not self.remote_keyword_ids and not self._heading_keyword_active:
                    self._request_keyword(block_id, whole, heading, block.line)
                self._article_pending = False
            emitted = False
            for item in items:
                if self._emit_long_list_item(item, block, out, kw, "list"):
                    emitted = emitted or bool(kw)
                    continue
                if kw and not emitted:
                    out.append(f"**{kw}**  ")
                    self.keywords.append(self._kw_record(kw, block, "list"))
                    emitted = True
                out.extend(x.rstrip() for x in item)
            out.append("")
            return
        if independent and self.rule.keyword_for_numbered:
            for item in items:
                text = " ".join(x.strip() for x in item)
                topic_text = ITEM_NUMBER_PREFIX_RE.sub("", text, count=1).strip() or text
                block_id = self._block_id(topic_text, heading, block.line)
                kw = self._keyword_for(topic_text, heading=heading, is_new=True, force=True,
                                       block_id=block_id)
                if not self.remote_keyword_ids:
                    self._request_keyword(block_id, topic_text, heading, block.line)
                if self._emit_long_list_item(item, block, out, kw, "list-item"):
                    continue
                if kw:
                    out.append(f"**{kw}**  ")
                    self.keywords.append(self._kw_record(kw, block, "list-item"))
                out.extend(x.rstrip() for x in item)
                out.append("")
        else:
            whole = " ".join(x.strip() for x in lines)
            block_id = self._block_id(whole, heading, block.line)
            kw = self._keyword_for(whole, heading=heading, is_new=True,
                                   block_id=block_id)
            if not self.remote_keyword_ids:
                self._request_keyword(block_id, whole, heading, block.line)
            any_long = False
            for item in items:
                if self._emit_long_list_item(item, block, out, kw, "list"):
                    any_long = True
                    continue
                if kw and not any_long:
                    out.append(f"**{kw}**  ")
                    self.keywords.append(self._kw_record(kw, block, "list"))
                    any_long = True
                out.extend(x.rstrip() for x in item)
            out.append("")

    # ------------------------------------------------------------------
    def _segment(self, text: str) -> list[str]:
        if len(text) <= self.rule.max_chars:
            return [text]
        sentences = split_sentences(text) or [text]
        if any(len(sent) > self.rule.max_chars for sent in sentences):
            # A single sentence longer than the limit cannot be split without
            # cutting mid-sentence.  Keep it whole and disclose it for review.
            self.warnings.append(
                f"单句超过{self.rule.max_chars}字，未在句中截断，已保留原句：{sentences[0][:30]}...")
            segments: list[str] = []
            current = ""
            for sent in sentences:
                if len(sent) > self.rule.max_chars:
                    if current:
                        segments.append(current)
                        current = ""
                    segments.append(sent)
                    continue
                if current and len(current) + len(sent) > self.rule.max_chars:
                    segments.append(current)
                    current = sent
                else:
                    current += sent
            if current:
                segments.append(current)
            return [seg for seg in segments if seg.strip()]
        if len(sentences) == 1:
            self.warnings.append(
                f"单句超过{self.rule.max_chars}字，未在句中截断，已保留原句：{text[:30]}...")
            return [text]
        # Use the minimum number of segments that still respects max_chars, then
        # choose sentence boundaries that make their lengths as even as possible.
        # Dynamic programming only reorders boundaries; it never cuts a sentence.
        lengths = [len(sent) for sent in sentences]
        total = sum(lengths)
        minimum = 1
        current = 0
        for length in lengths:
            if current and current + length > self.rule.max_chars:
                minimum += 1
                current = length
            else:
                current += length
        n = len(sentences)
        # Guard against pathological inputs; the old greedy splitter is still
        # semantic (sentence-boundary) but less even.
        if minimum > 80 or n > 1200:
            segments = []
            current = ""
            for sent in sentences:
                if current and len(current) + len(sent) > self.rule.max_chars:
                    segments.append(current)
                    current = sent
                else:
                    current += sent
            if current:
                segments.append(current)
            return [seg for seg in segments if seg.strip()]
        target = total / minimum
        prefix = [0]
        for length in lengths:
            prefix.append(prefix[-1] + length)
        inf = float("inf")
        dp = [[inf] * (minimum + 1) for _ in range(n + 1)]
        parent = [[-1] * (minimum + 1) for _ in range(n + 1)]
        dp[0][0] = 0.0
        for end in range(1, n + 1):
            for parts in range(1, min(minimum, end) + 1):
                best = inf
                best_start = -1
                for start in range(end - 1, -1, -1):
                    seg_len = prefix[end] - prefix[start]
                    if seg_len > self.rule.max_chars:
                        break
                    previous = dp[start][parts - 1]
                    if previous == inf:
                        continue
                    cost = previous + (seg_len - target) ** 2
                    if cost < best:
                        best = cost
                        best_start = start
                dp[end][parts] = best
                parent[end][parts] = best_start
        if dp[n][minimum] == inf:
            # Should be unreachable (minimum was computed by a feasible greedy
            # pass), but keep the old deterministic path as a safe fallback.
            segments = []
            current = ""
            for sent in sentences:
                if current and len(current) + len(sent) > self.rule.max_chars:
                    segments.append(current)
                    current = sent
                else:
                    current += sent
            if current:
                segments.append(current)
            return [seg for seg in segments if seg.strip()]
        segments = []
        end = n
        for parts in range(minimum, 0, -1):
            start = parent[end][parts]
            if start < 0:
                return [text]
            segments.append("".join(sentences[start:end]))
            end = start
        segments.reverse()
        return [seg for seg in segments if seg.strip()]

    def _heading_keyword(self, title: str) -> str:
        """标准标题关键词：去编号/英文，保留中文小标题名称。"""

        text = (title or "").strip()
        appendix = re.match(r"^附录\s*([A-Z])\s*(?:（[^）]*）)?\s*(.*)$", text)
        if appendix:
            text = appendix.group(2).strip() or f"附录{appendix.group(1)}"
        else:
            text = strip_numbering(text)
        text = text.strip(" ：:、，,。；;.-—")
        # 标题常写成“地震基本参数 earthquake basic parameter”或
        # “索引数据块（Volume index block）”，关键词只取中文名。
        m = re.match(
            r"^([\u4e00-\u9fff][\u4e00-\u9fff0-9（）()、，,·\-—\s]*?)(?=\s*[A-Za-z]|$)",
            text)
        if m:
            candidate = m.group(1).strip(" ：:、，,。；;.-—").rstrip("（(")
            if len(candidate) >= 2:
                text = candidate
            else:
                parts = re.findall(r"[\u4e00-\u9fff]+", text)
                text = "".join(parts)
        else:
            parts = re.findall(r"[\u4e00-\u9fff]+", text)
            if parts:
                text = "".join(parts)
        if not text or len(text) > 24:
            return ""
        if re.search(r"[A-Za-z]", text) and not re.search(r"[\u4e00-\u9fff]", text):
            return ""
        if re.match(r"^[0-9]", text):
            return ""
        return text

    @staticmethod
    def _block_id(text: str, heading: str, line: int) -> str:
        """稳定块 ID：内容 + 上级标题 + 原行号，替代“前 20 个汉字”匹配。"""

        digest = hashlib.sha256(
            f"{heading}\n{text}\n{line}".encode("utf-8")).hexdigest()
        return digest[:16]

    def _request_keyword(self, block_id: str, text: str, heading: str,
                         line: int) -> None:
        if block_id in self._requested_ids:
            return
        self._requested_ids.add(block_id)
        self.keyword_requests.append({
            "id": block_id, "text": text[:800], "heading": heading,
            "line": line, "category": self.category,
        })

    def _keyword_for(self, text: str, *, heading: str, is_new: bool = True,
                     force: bool = False, caption: str = "",
                     avoid_key: str = "", block_id: str = "") -> str:
        if not self.options.add_keywords:
            return ""
        if not force and count_cjk(text) <= self.rule.min_chars_for_keyword:
            return ""
        hint = heading
        if self.category == "law" and re.match(
                r"^第[一二三四五六七八九十百千0-9]+条\s*$", heading or ""):
            # 仅“第X条”纯条号标题不宜复用为关键词；带条名的标题仍可概括。
            hint = ""
        key = avoid_key or heading
        avoid = set(self._heading_keywords.get(key, set())) if key else set()
        self._last_keyword_source = "local"
        self._last_keyword_weak = False
        # P1：按稳定 block_id 取模型候选；格式校验通过才采用，否则回退本地规则。
        block_candidate = self.remote_keyword_ids.get(block_id) if block_id else ""
        if block_candidate:
            block_candidate = block_candidate.strip()
            if (block_candidate and block_candidate not in avoid
                    and not keyword_quality(block_candidate, text, hint)):
                self._last_keyword_source = "ai"
                if key:
                    self._heading_keywords.setdefault(key, set()).add(block_candidate)
                return block_candidate[:24]
        # 远程建议只作候选：锚点匹配、格式校验通过才采用，否则回退本地规则。
        remote = self.remote_keywords.get(anchor_key(text)) if self.remote_keywords else ""
        if not remote and self.remote_keywords:
            prefix = anchor_key(text)
            for anchor, candidate in self.remote_keywords.items():
                if len(anchor) >= 8 and (prefix.startswith(anchor) or anchor.startswith(prefix)):
                    remote = candidate
                    break
        if remote:
            remote = remote.strip()
            if remote and remote not in avoid and not keyword_quality(remote, text, hint):
                self._last_keyword_source = "ai"
                if key:
                    self._heading_keywords.setdefault(key, set()).add(remote)
                return remote[:24]
        result = suggest_keyword(text, heading=hint, caption=caption,
                                 category=self.category, avoid=avoid)
        self._last_keyword_weak = result.source in ("fallback", "none")
        kw = result.text.strip()
        if not kw:
            return ""
        if re.search(r"第[一二三四五六七八九十百千0-9]+[章节条编部分篇]", kw):
            kw = strip_numbering(kw)
        if not kw:
            return ""
        if key:
            self._heading_keywords.setdefault(key, set()).add(kw)
        return kw[:24]

    def _kw_record(self, keyword: str, block: Block, source: str) -> dict:
        actual = self._last_keyword_source if source in ("para", "list", "list-item") else source
        actual = actual or source
        confidence = 0.85 if actual == "ai" else 0.7
        return {"keyword": keyword, "line_hint": block.line, "source": actual,
                "heading": "", "confidence": confidence}

    # ------------------------------------------------------------------
    @staticmethod
    def _caption_without_number(caption: str, prefix: str) -> str:
        """表 A. 1 地震类型代码表 -> 地震类型代码表；图 1 示意图 -> 示意图。"""

        return re.sub(
            rf"^{prefix}\s*(?:[A-Za-z]\s*[.．-]?\s*)?[0-9０-９]+"
            rf"(?:\s*[-.．]\s*[0-9０-９]+)*\s*",
            "", caption or "").strip()

    def _handle_media(self, block: Block, heading: str) -> str:
        if block.kind == "table":
            if is_form_layout_markdown(block.text):
                return ""
            from .markdown_tables import html_table_caption
            caption = html_table_caption(block.text) or block.meta.get("caption", "")
            if not caption:
                self.warnings.append(f"第{block.line}行表格缺少表名，无法生成表格关键词")
                return ""
            name = self._caption_without_number(caption, "表")
            return (name or strip_numbering(caption))[:24]
        # 图片
        alt = (block.meta.get("alt") or "").strip()
        caption = (block.meta.get("caption") or alt).strip()
        src = (block.meta.get("src") or "").strip()
        new_src, asset = self._process_image(src, caption, block.line)
        if asset:
            self.images.append(asset)
            block.text = f"![{caption or asset.caption}]({new_src})"
            block.meta["src"] = new_src
        if caption:
            cleaned_kw = self._caption_without_number(
                caption, "表" if caption.startswith("表") else "图")
            return (cleaned_kw or strip_numbering(caption))[:24]
        return ""

    @staticmethod
    def _save_as_jpeg(src: Path, dst: Path) -> bool:
        """把插图转为白底 RGB JPEG；失败时清理半成品并返回 False。"""
        try:
            from PIL import Image
            with Image.open(src) as im:
                im.load()
                if im.mode in ("RGBA", "LA") or (
                        im.mode == "P" and "transparency" in im.info):
                    rgba = im.convert("RGBA")
                    canvas = Image.new("RGB", rgba.size, (255, 255, 255))
                    canvas.paste(rgba, mask=rgba.split()[-1])
                    out = canvas
                else:
                    out = im.convert("RGB")
                out.save(dst, "JPEG", quality=92, optimize=True)
            return True
        except Exception:
            try:
                if dst.exists():
                    dst.unlink()
            except OSError:
                pass
            return False

    def _process_image(self, src: str, caption: str, line: int) -> tuple[str, ImageAsset | None]:
        if not self.images_dir:
            return src, None
        candidates = []
        if src.startswith(("http://", "https://")):
            self.warnings.append(f"第{line}行图片为外链，未下载：{src}")
            return src, None
        # 清洗后的链接会百分号编码空格（%20），这里先还原再查本地文件。
        decoded_src = unquote(src)
        candidates.append(self.images_dir / Path(decoded_src).name)
        candidates.append(Path(decoded_src))
        local = next((p for p in candidates if p.exists()), None)
        if local is None:
            self.warnings.append(f"第{line}行图片链接指向不存在的文件：{src}")
            return src, None
        cap = caption.strip()
        m = FIGURE_CAPTION_RE.match(cap) if cap else None
        kind = "figure"
        if cap and (cap.startswith("表") or "table" in local.stem.lower()):
            kind = "table"
        if m and m.group(1) == "表":
            kind = "table"
        if not self.options.rename_images:
            rel = src.replace("\\", "/")
            return rel, ImageAsset(source=str(local), stored=str(local), relative=rel,
                                   caption=cap, kind=kind,
                                   note="图片已保留原命名" if kind != "table"
                                   else "表格图片未自动转 HTML，已保留原图，需人工复核")
        number = m.group(2) if m else ""
        name_part = (m.group(3).strip() if m and m.group(3) else cap)
        if kind == "table" and name_part:
            # 复杂表格图片按“表名 + 表号”命名，便于和表题/正文引用一一对应。
            table_label = f"表{number}-{name_part}" if number else name_part
            stem = safe_filename(table_label, 60).replace(" ", "-")
        elif kind == "figure" and number:
            stem = safe_filename(f"{self.doc_name}-图{number}", 60)
        elif cap:
            stem = safe_filename(f"{self.doc_name}-{cap}", 60)
        else:
            self._fig_seq += 1
            stem = safe_filename(f"{self.doc_name}-图{self._fig_seq}", 50)
        ext = local.suffix.lower() or ".jpg"
        if ext == ".jpeg":
            ext = ".jpg"
        # 非文字、非表格的插图按项目规范保留为 JPG；表格图保留原图供人工核对。
        target_ext = ".jpg" if kind == "figure" else ext
        target = self.images_dir / f"{stem}{target_ext}"
        counter = 1
        while target.exists() and target.resolve() != local.resolve():
            counter += 1
            target = self.images_dir / f"{stem}-{counter}{target_ext}"
        converted = False
        if target.resolve() != local.resolve() and kind == "figure" and ext != ".jpg":
            converted = self._save_as_jpeg(local, target)
            if converted:
                if local.parent.resolve() == self.images_dir.resolve():
                    try:
                        local.unlink()
                    except OSError:
                        pass
                self.repairs.append(Repair(
                    line, "图片转为 JPG", local.name, target.name,
                    "非文字插图按规范保留为 JPG"))
            else:
                self.warnings.append(
                    f"第{line}行图片无法转为 JPG（{local.name}），已保留原格式")
                target_ext = ext
                target = self.images_dir / f"{stem}{target_ext}"
                counter = 1
                while target.exists() and target.resolve() != local.resolve():
                    counter += 1
                    target = self.images_dir / f"{stem}-{counter}{target_ext}"
        if target.resolve() != local.resolve() and not converted:
            os.replace(local, target) if local.parent.resolve() == self.images_dir.resolve() else \
                _copy(local, target)
            self.repairs.append(Repair(line, "图片重命名", local.name, target.name,
                                       "按图号/表名规范命名"))
        # 文件名可能含空格/中文；Markdown 链接必须 URL 编码空格，保证通用解析器可点开。
        rel = f"images/{target.name}".replace(" ", "%20")
        asset = ImageAsset(source=str(local), stored=str(target), relative=rel,
                           caption=cap, kind=kind,
                           note="表格图片未自动转 HTML，已保留原图，需人工复核"
                           if kind == "table" else "")
        if kind == "table":
            self.warnings.append(f"第{line}行检测到表格图片《{cap or target.name}》，"
                                 "已保留原图并标记人工复核")
        return rel, asset

    # ------------------------------------------------------------------
    def _strip_standard_cover(self, blocks: list[Block],
                              metadata: MetadataBlock) -> list[Block]:
        """标准封面信息已进入元数据区，正文从“前言/范围”等开始。"""

        if self.category != "standard" or not blocks:
            return blocks
        body_titles = {"前言", "引言", "范围", "规范性引用文件", "术语和定义"}
        first_body = None
        for idx, block in enumerate(blocks):
            if block.kind != "heading":
                continue
            text = strip_numbering(block.text).strip()
            if text in body_titles:
                first_body = idx
                break
        if first_body is None or first_body == 0:
            return blocks
        cover = blocks[:first_body]
        cover_text = "\n".join(b.text.strip() for b in cover if b.text.strip())
        has_cover_marker = bool(re.search(
                r"(?:ICS|CCS|备案号|中华人民共和国.{0,8}标准"
                r"|中国地质调查局地质调查技术标准"
                r"|(?:DD|DB|GB|GB/T|CH|DZ|TD)\s*\d{2,6}(?:[.\-]\d+)*"
                r"|\d{4}\s*年\s*\d{1,2}\s*月)",
                cover_text))
        # 扫描件封面常把标准号的数字识别成“□”，上面的号码正则不再命中。
        # 若前面确有发布/实施版头且随后进入“前言/范围”等正文，仍判为封面；
        # 仅删除这些前置版式块，不删正文。
        if not has_cover_marker and re.search(r"(?:发布|实施)", cover_text):
            has_cover_marker = True
        if not has_cover_marker:
            return blocks
        self.repairs.append(Repair(
            cover[0].line, "删除标准封面版式", cover_text[:500], "",
            "封面标题/标准号/日期/发布单位已进入元数据区，正文从前言或范围开始"))
        blocks = blocks[first_body:]
        title_field = metadata.get("中文名称") or metadata.get("标题")
        title = re.sub(r"\s+", "", title_field.value) if title_field else ""
        if not title:
            return blocks

        def title_key(value: str) -> str:
            return re.sub(r"[\s—–\-]+", "", value).lower()

        wanted = title_key(title)
        out: list[Block] = []
        idx = 0
        while idx < len(blocks):
            block = blocks[idx]
            if block.kind == "heading":
                bare = title_key(strip_numbering(block.text).strip())
                nxt = blocks[idx + 1] if idx + 1 < len(blocks) else None
                exact = bare == wanted
                # OCR 重复页眉/副题可能只是完整题名的一部分，且下面没有任何
                # 正文就转入下一个章节；这种孤立题名不能占一个空标题。
                # 常见标题副题尾部会多/少“技术规范/导则”等类型词，取词干
                # 再比对；只在没有正文且下一块仍是标题时删除，避免误删真标题。
                bare_core = re.sub(r"(?:技术)?(?:规范|规程|标准|导则|指南)$", "", bare)
                orphan_variant = (
                    bool(bare_core) and len(bare_core) >= 6 and nxt is not None
                    and nxt.kind == "heading"
                    and (wanted.endswith(bare_core) or wanted.startswith(bare_core)
                         or bare_core in wanted or wanted in bare_core)
                )
                if exact or orphan_variant:
                    self.repairs.append(Repair(
                        block.line, "删除重复标题" if exact else "删除重复标题变体",
                        block.text, "",
                        "与元数据中文名称重复且无正文的标题块，正文不再重复"))
                    idx += 1
                    continue
            out.append(block)
            idx += 1
        return out

    # ------------------------------------------------------------------
    def _strip_leading_title(self, blocks: list[Block], title: str) -> list[Block]:
        """删除正文开头与元数据标题重复的标题/栏目标签。

        只处理正文最前面的块；不移动、不改写其余标题。
        """

        def norm(value: str) -> str:
            return re.sub(r"\s+", "", value or "")

        while blocks and blocks[0].kind == "para" and not blocks[0].text.strip():
            blocks.pop(0)
        # 期刊/网站常在正文最前面放“政策动态”等栏目标题，不是文档名称。
        for _ in range(3):
            if not blocks or blocks[0].kind != "heading":
                break
            first = blocks[0]
            if norm(first.text) not in LEADING_SECTION_TITLES:
                break
            self.repairs.append(Repair(
                first.line, "删除开头栏目标题", first.text, "",
                "开头栏目标签属于版式，不是文档标题"))
            blocks = blocks[1:]
            while blocks and blocks[0].kind == "para" and not blocks[0].text.strip():
                blocks.pop(0)
        if not blocks:
            return blocks
        first = blocks[0]
        text = norm(first.text)
        title_norm = norm(title)
        # 标题前可能带发文机关（“中共中央 国务院 关于……”）；只要正文标题以
        # 元数据标题结尾，就认为二者重复。
        if (first.kind == "heading" and first.level <= 2 and title_norm
                and (text == title_norm or text.endswith(title_norm))):
            self.repairs.append(Repair(
                first.line, "移除正文重复标题", first.text, "",
                "标题已进入元数据区，正文不再重复"))
            return blocks[1:]
        if first.kind == "para" and text == title_norm:
            return blocks[1:]
        return blocks

    def _strip_duplicate_cover_fields(self, blocks: list[Block],
                                      metadata: MetadataBlock) -> list[Block]:
        """删除封面与元数据完全重复的“字段：值”行，避免正文重复。"""

        known = {f.name: (f.value or "").strip() for f in metadata.fields}
        out: list[Block] = []
        in_cover = True
        for block in blocks:
            if block.kind == "heading":
                in_cover = False
            if in_cover and block.kind == "para":
                text = block.text.strip()
                m = re.match(r"^([^：:]{1,20})[：:]\s*(.+)$", text)
                if m and m.group(1).strip() in known and \
                        _same_cover_value(m.group(1).strip(), known[m.group(1).strip()],
                                          m.group(2).strip()):
                    self.repairs.append(Repair(block.line, "封面字段并入元数据", text,
                                               "", "该字段已进入元数据区，正文不再重复"))
                    continue
            out.append(block)
        return out

    # ------------------------------------------------------------------
    def _drop_duplicate_title(self, body: str, title: str) -> str:
        if not title:
            return body
        lines = body.split("\n")
        for idx, line in enumerate(lines[:6]):
            m = re.match(r"^#\s+(.+)$", line.strip())
            if m and m.group(1).strip() == title.strip():
                del lines[idx]
                while idx < len(lines) and not lines[idx].strip():
                    del lines[idx]
                self.repairs.append(Repair(1, "标题并入元数据", line,
                                           "", "文档标题已在元数据“中文名称”中，避免重复"))
                break
        return "\n".join(lines)

    # ------------------------------------------------------------------
    @staticmethod
    def _preservation_report(before: str, after: str) -> dict:
        def sentences(text: str) -> list[str]:
            out = []
            for line in _lines_of(text):
                stripped = line.strip()
                if not stripped or stripped.startswith("#") or KEYWORD_RE.match(stripped):
                    continue
                if stripped.startswith("<") or stripped.startswith("!["):
                    continue
                if is_page_number_line(stripped):
                    continue
                out.extend(s.strip() for s in split_sentences(stripped) if s.strip())
            return out

        src = sentences(before)
        dst_text = re.sub(r"\s+", "", after)
        missing = []
        for s in src:
            variants = [s]
            m = re.match(r"^(第[一二三四五六七八九十百千0-9]+[章节条编部分篇])\s*(.+)$", s)
            if m:
                variants.append(m.group(2))
            if not any(re.sub(r"\s+", "", v) in dst_text for v in variants):
                missing.append(s)
        return {
            "source_sentences": len(src),
            "missing_sentences": len(missing),
            "missing_samples": missing[:5],
            "chars_before": count_cjk(before),
            "chars_after": count_cjk(after),
            "complete": len(missing) == 0,
        }


def _same_cover_value(field: str, expected: str, actual: str) -> bool:
    if expected == actual:
        return True
    if field in ("发布日期", "实施日期", "修订日期"):
        a = re.findall(r"\d+", expected)
        b = re.findall(r"\d+", actual)
        return len(a) >= 3 and a[:3] == b[:3]
    return False


def _copy(src: Path, dst: Path) -> None:
    import shutil
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(src, dst)
