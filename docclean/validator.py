"""自动质检：12 类检查，全部定位到文件与行号。"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import unquote

from .analysis.metadata import metadata_problems, parse_metadata_block
from .config.defaults import (
    CATEGORY_BY_KEY, METADATA_TEMPLATES, META_UNKNOWN, SENSITIVE_LEVELS,
)
from .markdown_parser import (
    KEYWORD_RE, is_page_number_line, looks_like_toc_title, parse_markdown,
)
from .form_layout import is_form_layout_html, is_form_layout_markdown
from .markdown_tables import html_table_caption, validate_html_table
from .models import (
    LEVEL_FAIL, LEVEL_PASS, LEVEL_REVIEW, CheckSummary, Finding,
    MetadataBlock, worst_level,
)
from .naming import build_output_names, validate_base_name
from .process_store import KNOWN_AUXILIARY_NAMES
from .utils import (
    MOJIBAKE_PATTERNS, count_cjk, is_document_routing_line, is_form_field_block,
    is_form_field_line, split_sentences,
)

IMAGE_LINK_RE = re.compile(r'!\[([^\]]*)\]\(([^)\s]+)(?:\s+"[^"]*")?\)')
LINK_RE = re.compile(r"(?<!!)\[([^\]]+)\]\(([^)\s]+)\)")
HEADING_NUM_RE = re.compile(r"^(\d+(?:\.\d+)*)[.、]?\s+(\S.*)$")
KEYWORD_NUM_RE = re.compile(r"^(?:第[一二三四五六七八九十百千0-9]+[章节条编篇部分]|\d+(?:\.\d+)+|\d+[、．]|[A-Za-z]\d+(?:\.\d+)+)")
ARTICLE_HEAD_RE = re.compile(r"^第[一二三四五六七八九十百千0-9]+条\s*$")
SUBITEM_RE = re.compile(
    r"^\s*(?:[（(][0-9一二三四五六七八九十]{1,3}[)）]|[a-zA-Z][)）]|[①-⑳])\s*")


class Validator:
    def __init__(self, *, doc_name: str, category: str, rule, settings: dict | None = None):
        self.doc_name = doc_name
        self.category = category
        self.rule = rule
        self.settings = settings or {}
        self.findings: list[Finding] = []
        self.scope: list[str] = []
        self.unverifiable: list[str] = []

    # ------------------------------------------------------------------
    def add(self, check_id: str, title: str, level: str, message: str,
            line: int | None = None, snippet: str = "", advice: str = "",
            file: str = "") -> None:
        self.findings.append(Finding(
            check_id=check_id, title=title, level=level, message=message,
            file=file or self.doc_name, line=line, snippet=(snippet or "")[:120],
            advice=advice))

    def run(self, *, cleaned: str, raw: str, metadata: MetadataBlock | None,
            images_dir: str | Path, base_name: str, code: str, security: int,
            title: str, source_ext: str, preflight=None, package_zip: str | Path | None = None,
            package_dir: str | Path | None = None,
            source_path: str | Path | None = None) -> CheckSummary:
        lines = cleaned.split("\n")
        blocks = parse_markdown(cleaned)
        self._meta_end = self._metadata_end(lines, metadata)
        self._check_file(raw, cleaned, blocks, preflight)
        self._check_coverage(raw, cleaned)
        self._check_source(source_path, cleaned)
        self._check_name(base_name, code, security, title, preflight)
        self._check_metadata(lines, metadata)
        self._check_toc(raw, cleaned, lines)
        self._check_headings(blocks, lines)
        self._check_paragraphs(blocks, lines)
        self._check_keywords(blocks, lines)
        self._check_tables(blocks, lines)
        self._check_formulas(blocks, lines)
        self._check_images(cleaned, images_dir, lines)
        self._check_links(cleaned, lines)
        self._check_package(base_name, source_ext, images_dir, package_zip, package_dir)
        summary = CheckSummary()
        summary.recompute(self.findings)
        summary.checked_scope = self.scope
        summary.unverifiable = self.unverifiable
        return summary

    @staticmethod
    def _metadata_end(lines: list[str], metadata: MetadataBlock | None) -> int:
        """元数据区最后一行行号；用于跳过元数据块的段落/关键词检查。"""

        if metadata is None:
            return 0
        template = METADATA_TEMPLATES.get(metadata.template_key, ())
        if not template:
            return 0
        end = 0
        for idx, line in enumerate(lines[:max(30, len(template) + 5)], start=1):
            m = re.match(r"^([^：:#*\[\]]{1,20})：\s*(.*)$", line)
            if m and m.group(1).strip() in template:
                end = idx
        return end

    def check_package(self, *, base_name: str, source_ext: str, images_dir,
                      package_zip=None, package_dir=None) -> list[Finding]:
        """成果目录就绪后检查必需文件结构，返回新增问题（保留显式 ZIP 兼容）。"""
        self.findings = []
        self.scope = []
        self.unverifiable = []
        self._check_package(base_name, source_ext, images_dir, package_zip, package_dir)
        return list(self.findings)

    # 1 -----------------------------------------------------------------
    def _check_file(self, raw: str, cleaned: str, blocks, preflight) -> None:
        self.scope.append("文件可打开/转换完整性/乱码/重复/缺页")
        if preflight is not None:
            for f in preflight.findings:
                if f.level in (LEVEL_FAIL, LEVEL_REVIEW):
                    self.findings.append(f)
            if getattr(preflight, "duplicate_of", ""):
                self.add("01-file", "重复文件", LEVEL_REVIEW,
                         f"与批次内文件重复：{preflight.duplicate_of}", advice="确认是否保留重复副本")
            if not raw.strip():
                self.add("01-file", "正文为空", LEVEL_FAIL, "转换结果为空，无法清洗")
        raw_chars = len(re.sub(r"\s", "", raw))
        cleaned_chars = len(re.sub(r"\s", "", cleaned))
        removed_chars = 0
        if preflight is not None:
            try:
                removed_chars = int((getattr(preflight, "info", {}) or {})
                                    .get("web_removed_chars", 0) or 0)
            except (TypeError, ValueError):
                removed_chars = 0
        effective_chars = max(0, raw_chars - max(0, removed_chars))
        if effective_chars and cleaned_chars < effective_chars * 0.5:
            self.add("01-file", "内容疑似大量丢失", LEVEL_FAIL,
                     f"清洗后字符数不足有效原文一半（已扣除网页页眉页脚 {removed_chars} 字）",
                     advice="检查转换与清洗日志")
        for idx, line in enumerate(cleaned.split("\n"), start=1):
            if any(p in line for p in MOJIBAKE_PATTERNS):
                self.add("01-file", "疑似乱码", LEVEL_REVIEW,
                         "检测到典型乱码字符，需对照原文核对", line=idx, snippet=line,
                         advice="在对照界面确认是否存在编码错误")
        if preflight is not None and getattr(preflight, "status_note", ""):
            self.unverifiable.append(preflight.status_note)

    # 1b ----------------------------------------------------------------
    @staticmethod
    def _coverage_tokens(text: str) -> dict[str, dict[str, tuple[int, int]]]:
        """统计行首条文/数字条款编号：token -> (次数, 首次行号)。"""
        clauses: dict[str, tuple[int, int]] = {}
        numbers: dict[str, tuple[int, int]] = {}
        clause_re = re.compile(
            "^[ \t]*(?:#{1,6}[ \t]*)?(第[一二三四五六七八九十百千0-9]+条)(?=[ \t]|$|[、．.])")
        number_re = re.compile(
            "^[ \t]*(?:#{1,6}[ \t]*)?([0-9]{1,2}(?:[.][0-9]{1,2}){1,3})(?=[ \t]|$|[、．])")
        for idx, line in enumerate(text.splitlines(), start=1):
            m = clause_re.match(line)
            if m:
                token = "".join(m.group(1).split())
                count, first = clauses.get(token, (0, idx))
                clauses[token] = (count + 1, first)
                continue
            m = number_re.match(line)
            if m:
                token = m.group(1)
                count, first = numbers.get(token, (0, idx))
                numbers[token] = (count + 1, first)
        return {"clause": clauses, "number": numbers}

    def _check_coverage(self, raw: str, cleaned: str) -> None:
        """原文条目双向查漏：条文/标准条款被删或凭空新增都必须报硬错误。

        旧版只比较字符总量，删除一条 4.4.3 仍可能显示“一致”。此检查按
        行首编号建立多重集合，能定位到具体条号，原文跳号则照录不修改。
        """
        self.scope.append("原文条目双向查漏（条文/编号）")
        raw_tokens = self._coverage_tokens(raw)
        clean_tokens = self._coverage_tokens(cleaned)
        for kind, label in (("clause", "条文"), ("number", "条款编号")):
            raw_map = raw_tokens[kind]
            clean_map = clean_tokens[kind]
            if kind == "clause" and sum(c for c, _ in raw_map.values()) < 3:
                continue
            if kind == "number" and len(raw_map) < 5:
                continue
            missing = [(token, count, clean_map.get(token, (0, 0))[0])
                       for token, (count, _) in raw_map.items()
                       if count > clean_map.get(token, (0, 0))[0]]
            extra = [(token, count, first)
                     for token, (count, first) in clean_map.items()
                     if count > raw_map.get(token, (0, 0))[0]]
            for token, raw_count, clean_count in missing[:10]:
                self.add("01b-coverage", f"原文{label}疑似缺失", LEVEL_FAIL,
                         f"{token}：原文 {raw_count} 处，成果 {clean_count} 处",
                         snippet=token,
                         advice="对照原始文件补齐；原文本身跳号照录，不擅自改编号")
            if len(missing) > 10:
                self.add("01b-coverage", f"原文{label}疑似缺失", LEVEL_FAIL,
                         f"另有 {len(missing) - 10} 个{label}数量不足，未逐条列出",
                         advice="对照原始文件核对全部条目")
            for token, clean_count, first in extra[:10]:
                self.add("01b-coverage", f"疑似新增原文没有的{label}", LEVEL_FAIL,
                         f"{token}：成果 {clean_count} 处，原文 {raw_map.get(token, (0, 0))[0]} 处",
                         line=first, snippet=token,
                         advice="确认是否为清洗/补写引入；不得补造原文没有的条目")

    # 1c ----------------------------------------------------------------
    def _check_source(self, source_path, cleaned: str) -> None:
        """独立原件核对：条内漏段、数字/单位、表格值、表注。"""
        self.scope.append("独立原件核对（PDF 文本层 / DOCX 原生段落与表格）")
        if not source_path:
            self.unverifiable.append("未提供原件路径，独立原件核对未执行")
            return
        try:
            from .analysis.sourcecheck import check_source
            result = check_source(source_path, cleaned, doc_name=self.doc_name)
        except Exception as exc:
            self.unverifiable.append(f"独立原件核对失败：{exc}")
            return
        level_map = {"fail": LEVEL_FAIL, "review": LEVEL_REVIEW}
        for issue in result.issues:
            self.add(issue.check_id, issue.title,
                     level_map.get(issue.level, LEVEL_REVIEW),
                     issue.message, line=issue.line, snippet=issue.snippet,
                     advice=issue.advice, file=issue.file)
        for note in result.notes:
            if note and note not in self.unverifiable:
                self.unverifiable.append(note)
        if result.source_clauses or result.checked_tables:
            self.unverifiable.append(
                f"独立核对覆盖：{result.checked_clauses}/{result.source_clauses} 个条号、"
                f"{result.checked_tables} 个表格；未列出的条内差异仍需人工复核。")

    # 2 -----------------------------------------------------------------
    def _check_name(self, base_name: str, code: str, security: int, title: str,
                    preflight) -> None:
        self.scope.append("文档名称与正文标题/类别/版本一致性")
        max_title_len = int((self.settings.get("naming") or {}).get("max_name_chars", 50) or 50)
        for problem in validate_base_name(base_name, code=code, security=security,
                                         title=title, max_title_len=max_title_len):
            self.add("02-name", "命名不符合规则", LEVEL_FAIL, problem, advice="在命名面板确认后重新导出")
        if preflight is not None:
            guess = getattr(preflight, "category_guess", "")
            if guess and guess != self.category:
                name = CATEGORY_BY_KEY.get(guess)
                self.add("02-name", "类别与正文特征不一致", LEVEL_REVIEW,
                         f"规则识别倾向“{name.name if name else guess}”，当前选择“{CATEGORY_BY_KEY.get(self.category).name if self.category in CATEGORY_BY_KEY else self.category}”",
                         advice="确认文档类别后重新清洗")

    # 3 -----------------------------------------------------------------
    def _check_metadata(self, lines: list[str], metadata: MetadataBlock | None) -> None:
        self.scope.append("元数据字段/顺序/完整性/证据")
        if metadata is None:
            self.add("03-meta", "缺少元数据", LEVEL_FAIL, "未生成元数据区")
            return
        template = METADATA_TEMPLATES.get(metadata.template_key, ())
        positions: list[tuple[str, int]] = []
        for idx, line in enumerate(lines[:40], start=1):
            stripped = line.strip()
            if stripped.startswith("#") and positions:
                break
            m = re.match(r"^([^：:#*\[\]]{1,20})：\s*(.*)$", line)
            if m and m.group(1).strip() in template:
                if any(n == m.group(1).strip() for n, _ in positions):
                    break
                positions.append((m.group(1).strip(), idx))
            elif positions and stripped:
                break
        seen = [name for name, _ in positions]
        if seen != list(template)[:len(seen)]:
            self.add("03-meta", "元数据顺序错误", LEVEL_FAIL,
                     f"实际顺序：{'、'.join(seen)}", advice="按模板顺序重新生成元数据")
        missing = [f for f in template if f not in seen]
        if missing:
            self.add("03-meta", "元数据字段缺失", LEVEL_FAIL,
                     f"缺少字段：{'、'.join(missing)}")
        for name, level, msg in metadata_problems(metadata):
            # metadata_problems 返回 fail/review 简写，这里统一为报告级别，
            # 否则“字段为空/无证据”等复核项不会计入“需人工复核”统计。
            report_level = {"fail": LEVEL_FAIL, "review": LEVEL_REVIEW}.get(level, level)
            line = next((ln for n, ln in positions if n == name), None)
            self.add("03-meta", "元数据需复核", report_level, f"{name}：{msg}", line=line,
                     advice="在元数据编辑器补充或确认")
        if positions:
            last_line = max(ln for _, ln in positions)
            if last_line < len(lines) and lines[last_line].strip():
                self.add("03-meta", "元数据后缺少空行", LEVEL_FAIL,
                         "元数据结束后必须空一行", line=last_line)
            first_line = min(ln for _, ln in positions)
            toc_line = next((i for i, l in enumerate(lines, start=1)
                             if looks_like_toc_title(l)), None)
            if toc_line and toc_line < first_line:
                self.add("03-meta", "元数据位置错误", LEVEL_FAIL,
                         "元数据必须位于目次之前", line=first_line)
        for field in metadata.fields:
            # 缺省值（如未声明密级时的“公开”）是明确标注的默认值，不是伪造的原文证据，
            # 也不应要求用户为它提供原文引文；人工填写仍按正常规则核查证据。
            if (field.filled and not field.evidence
                    and field.source not in {"manual", "人工编辑", "default"}):
                self.add("03-meta", "元数据缺少原文证据", LEVEL_REVIEW,
                         f"{field.name} 无证据来源", advice="人工确认该字段")

    # 4 -----------------------------------------------------------------
    def _check_toc(self, raw: str, cleaned: str, lines: list[str]) -> None:
        self.scope.append("目次是否被改动、正文与目次差异")

        def toc_entries(text: str) -> list[str]:
            """读取目次条目，兼容生 Word 的空行分隔和清洗后的紧凑列表。

            旧实现遇到原稿第一、二条之间的空行就停止，且把 `## 目录`
            当成非目录标题，导致正常文档也被误报“缺失目录条目”。
            """
            def entry_key(entry: str) -> str:
                without_page = re.sub(r"(?:\.{2,}|…{2,}|·{2,})\s*\d*\s*$", "", entry)
                without_page = re.sub(r"\s+\d+\s*$", "", without_page)
                return re.sub(r"\s+", "", without_page)

            result: list[str] = []
            inside = False
            seen: set[str] = set()
            for line in text.split("\n"):
                s = line.strip()
                if not inside:
                    if looks_like_toc_title(s):
                        inside = True
                    continue
                if not s:
                    continue  # 原稿段落之间有空行；不能把每个空行当目录结束
                entry = re.sub(r"^#{1,6}\s*", "", s).strip()
                entry = re.sub(r"\s+", " ", entry)
                key = entry_key(entry)
                if result:
                    # 正文起点：Markdown 块标记、正文长句，或章节标题重复
                    # 出现（原稿无 # 标记时遇到第一章正文即为目录结束）。
                    if s.startswith(("#", "**", "|", "<", ">$", "!", "$$")):
                        break
                    if len(entry) > 200 or (len(entry) > 60 and re.search(r"[。！？!?]$", entry)):
                        break
                    if key in seen:
                        break
                if not entry:
                    continue
                result.append(entry)
                seen.add(key)
                if len(result) > 400:
                    break
            return result

        raw_entries, clean_entries = toc_entries(raw), toc_entries(cleaned)
        if raw_entries and raw_entries != clean_entries:
            added = [e for e in clean_entries if e not in raw_entries]
            removed = [e for e in raw_entries if e not in clean_entries]
            self.add("04-toc", "目次与原文不一致", LEVEL_FAIL,
                     f"新增 {len(added)} 条、缺失 {len(removed)} 条",
                     snippet="；".join((added + removed)[:3]),
                     advice="恢复原文目次，不自动补目录")
        headings = [l.strip() for l in lines if re.match(r"^#{1,6}\s+", l.strip())]
        if not raw_entries and headings:
            self.unverifiable.append("原文未检测到目次，未自动生成目录")

    # 5 -----------------------------------------------------------------
    def _check_headings(self, blocks, lines: list[str]) -> None:
        self.scope.append("标题层级/编号格式/编号连续性")
        prev_level = 0
        numbers: list[tuple[str, int]] = []
        for block in blocks:
            if block.kind != "heading":
                continue
            text = block.text.strip()
            if re.search(r"[。；;，,]$", text):
                self.add("05-heading", "标题含句末标点", LEVEL_REVIEW,
                         "标题末尾出现正文标点", line=block.line, snippet=text)
            if "**" in text:
                self.add("05-heading", "标题被加粗", LEVEL_FAIL,
                         "标题本身不得加粗关键词", line=block.line, snippet=text)
            if re.match(r"^#{1,6}\s{2,}", lines[block.line - 1] if 0 < block.line <= len(lines) else ""):
                self.add("05-heading", "标题空格不规范", LEVEL_FAIL,
                         "编号与标题名称之间应恰好一个空格", line=block.line, snippet=text)
            if prev_level and block.level > prev_level + 1:
                self.add("05-heading", "标题层级跳级", LEVEL_REVIEW,
                         f"从 H{prev_level} 跳到 H{block.level}", line=block.line,
                         snippet=text, advice="只报告，按原文章节结构确认")
            prev_level = block.level
            m = HEADING_NUM_RE.match(text)
            if m:
                numbers.append((m.group(1), block.line))
        for idx in range(1, len(numbers)):
            prev, cur = numbers[idx - 1][0], numbers[idx][0]
            p_parts = [int(x) for x in prev.split(".")]
            c_parts = [int(x) for x in cur.split(".")]
            if len(p_parts) == len(c_parts) and c_parts[:-1] == p_parts[:-1] and c_parts[-1] != p_parts[-1] + 1:
                self.add("05-heading", "标题编号不连续", LEVEL_REVIEW,
                         f"“{prev}”之后出现“{cur}”", line=numbers[idx][1],
                         advice="只报告，不擅自修改原文编号")

    # 6 -----------------------------------------------------------------
    def _check_paragraphs(self, blocks, lines: list[str]) -> None:
        self.scope.append("段落长度/语义分段/列表与表格独立性")
        for block in blocks:
            if block.kind == "para":
                if block.line <= getattr(self, "_meta_end", 0):
                    continue
                cjk = count_cjk(block.text)
                if cjk > self.rule.max_chars:
                    single = len(split_sentences(block.text)) <= 1
                    self.add("06-para", "段落超长", LEVEL_REVIEW if single else LEVEL_FAIL,
                             f"{cjk} 字，超过上限 {self.rule.max_chars}",
                             line=block.line, snippet=block.text[:60],
                             advice="按语义边界拆段后重新质检")
            if block.kind == "table":
                prev_line = lines[block.line - 2].strip() if block.line > 1 else ""
                if prev_line and not KEYWORD_RE.match(prev_line):
                    self.add("06-para", "表格前缺少空行", LEVEL_FAIL,
                             "表格前后各需一个空行", line=block.line)
                end = getattr(block, "end_line", block.line)
                if end < len(lines) and lines[end].strip():
                    self.add("06-para", "表格后缺少空行", LEVEL_FAIL,
                             "表格前后各需一个空行", line=end)
            if block.kind == "list":
                text = block.text
                if re.search(r"[。；;]$", text.strip()) and "\n" in text:
                    self.unverifiable.append(f"第{block.line}行列表是否为连续段落需人工确认")

    # 7 -----------------------------------------------------------------
    def _check_keywords(self, blocks, lines: list[str]) -> None:
        self.scope.append("关键词覆盖/编号/位置/空行/重复")
        routing_headers = 0
        form_fields = 0
        form_layout_tables = 0
        form_layout_html = 0
        heading = ""
        last_keyword = ""
        last_heading = ""
        article_pending = False
        in_toc = False
        standard_section_has_keyword = False
        for idx, block in enumerate(blocks):
            if block.line <= getattr(self, "_meta_end", 0):
                continue
            if block.kind == "heading":
                heading = block.text.strip()
                in_toc = looks_like_toc_title(heading)
                article_pending = bool(ARTICLE_HEAD_RE.match(heading))
                last_keyword = ""
                standard_section_has_keyword = False
                if self.category == "standard" and not in_toc:
                    nxt = blocks[idx + 1] if idx + 1 < len(blocks) else None
                    if nxt is not None and nxt.kind == "keyword":
                        standard_section_has_keyword = True
                    else:
                        self.add("07-keyword", "标准标题缺少关键词", LEVEL_FAIL,
                                 f"“{heading}”下未紧跟标题关键词", line=block.line,
                                 snippet=heading, advice="每个编号标题都要有关键词")
                continue
            if block.kind == "keyword":
                kw = block.text.strip()
                article_pending = False
                if KEYWORD_NUM_RE.match(kw):
                    self.add("07-keyword", "关键词含编号", LEVEL_FAIL,
                             f"关键词不得包含章节或条文编号：{kw}",
                             line=block.line, snippet=kw, advice="改写为概括主题的词")
                if len(kw) > 24:
                    self.add("07-keyword", "关键词过长", LEVEL_REVIEW,
                             f"{len(kw)} 字：{kw}", line=block.line, snippet=kw)
                if idx + 1 >= len(blocks) or blocks[idx + 1].kind == "keyword":
                    self.add("07-keyword", "关键词后无正文", LEVEL_FAIL,
                             "关键词必须紧接对应正文", line=block.line, snippet=kw)
                elif block.line < len(lines) and not lines[block.line].strip():
                    self.add("07-keyword", "关键词后留空行", LEVEL_FAIL,
                             "关键词后不得留空行", line=block.line, snippet=kw)
                previous_is_keyword = idx > 0 and blocks[idx - 1].kind == "keyword"
                if (kw == last_keyword and heading == last_heading
                        and previous_is_keyword):
                    # Repeating the same keyword before every chunk of one long
                    # paragraph is intentional (and required for retrieval).  Only
                    # two adjacent duplicate keyword lines are a formatting error.
                    self.add("07-keyword", "关键词重复", LEVEL_REVIEW,
                             f"同一标题下相邻重复使用关键词“{kw}”", line=block.line,
                             advice="删除多余的相邻关键词行；分块正文可沿用同一关键词")
                last_keyword = kw
                last_heading = heading
                continue
            if block.kind == "html" and is_form_layout_html(block.text):
                form_layout_html += 1
                continue
            if block.kind == "para":
                if is_document_routing_line(block.text):
                    routing_headers += 1
                    continue
                if is_form_field_block(block.text):
                    # 表头/表尾由短字段行组成，不做关键词；普通多行正文不是全字段。
                    form_fields += 1
                    continue
                # 表单字段和相邻说明行在 Markdown 中没有空行，会被解析成一个段落块。
                # 关键词覆盖只衡量去除这些字段后剩下的说明性文字，不因字段本身误报。
                substantive = "\n".join(
                    line for line in block.text.splitlines() if not is_form_field_line(line)
                ).strip()
                if substantive != block.text.strip():
                    form_fields += 1
                if not substantive:
                    continue
                cjk = count_cjk(substantive)
                prev_kw = idx > 0 and blocks[idx - 1].kind == "keyword"
                article = bool(ARTICLE_HEAD_RE.match(heading))
                subitem = bool(SUBITEM_RE.match(substantive))
                reported_article = False
                # 一个法条只在第一条正文段落上要求关键词；（一）（二）等从属分点
                # 由条文关键词统摄，不能对每个子段重复报硬错误。
                if article and self.rule.keyword_for_articles:
                    if not prev_kw and article_pending:
                        self.add("07-keyword", "法规条文缺少关键词", LEVEL_FAIL,
                                 f"{heading} 无关键词", line=block.line,
                                 snippet=block.text[:40])
                        reported_article = True
                    article_pending = False
                # 法条只保留一个关键词，由条文首段统摄；同一条文的后续段落
                # 不再逐段要求关键词（否则会把同一条文拆成多个碎片关键词）。
                if cjk > self.rule.min_chars_for_keyword and not prev_kw \
                        and not article and not (article and subitem) and not reported_article \
                        and self.category != "standard" and not in_toc:
                    self.add("07-keyword", "缺少关键词", LEVEL_FAIL,
                             f"{cjk} 字段落无关键词", line=block.line,
                             snippet=substantive[:40], advice="补充概括性关键词")
            if block.kind == "table":
                if is_form_layout_markdown(block.text):
                    form_layout_tables += 1
                    continue
                cap = html_table_caption(block.text)
                if cap and idx > 0 and blocks[idx - 1].kind != "keyword":
                    self.add("07-keyword", "表格缺少关键词", LEVEL_REVIEW,
                             f"表“{cap}”前无表格关键词", line=block.line)
                if not cap:
                    self.add("07-keyword", "表格缺少表名", LEVEL_REVIEW,
                             "无法生成表格关键词", line=block.line)
        if routing_headers:
            self.unverifiable.append(
                "公文发文字号/主送机关版头按原文保留，属版式标头，不计入需关键词的正文段落")
        if form_fields:
            self.unverifiable.append(
                f"共 {form_fields} 组表格式表头/表尾字段按原文逐行保留，不生成关键词；"
                "其表头/表尾含义是否完整仍应人工对照原表")
        if form_layout_tables or form_layout_html:
            self.unverifiable.append(
                f"共 {form_layout_tables} 个 GFM / {form_layout_html} 个 HTML 表单版式"
                "按 MinerU 版面坐标还原（非内容表格，不要求表名/关键词）；"
                "表头两列、表尾多列的文字配对仍需对照原页人工确认")

    # 8 -----------------------------------------------------------------
    def _check_tables(self, blocks, lines: list[str]) -> None:
        self.scope.append("表格 HTML 结构/合并单元格/行列")
        count = 0
        form_layout_count = 0
        form_layout_html = 0
        for block in blocks:
            if block.kind == "html" and is_form_layout_html(block.text):
                form_layout_html += 1
                continue
            if block.kind != "table":
                continue
            if is_form_layout_markdown(block.text):
                form_layout_count += 1
                continue
            count += 1
            if not block.text.lstrip().startswith("<table"):
                self.add("08-table", "表格未转为 HTML", LEVEL_FAIL,
                         "Markdown 表格必须清洗为 HTML 表格", line=block.line)
                continue
            info = validate_html_table(block.text)
            for issue in info.issues:
                level = LEVEL_FAIL if issue.severity == "fail" else LEVEL_REVIEW
                self.add("08-table", "表格结构问题", level, issue.message, line=block.line)
            if info.columns <= 0:
                self.add("08-table", "表格为空", LEVEL_FAIL, "未解析到有效单元格", line=block.line)
            if not info.has_caption:
                self.add("08-table", "表格缺少表名", LEVEL_REVIEW,
                         "表名应使用 <caption> 保留", line=block.line)
        if count:
            self.unverifiable.append(f"共 {count} 个表格的内容与源文档逐格对照需人工抽检")
        if form_layout_count or form_layout_html:
            self.unverifiable.append(
                f"共 {form_layout_count} 个 GFM / {form_layout_html} 个 HTML 表单版式由 MinerU 版面框还原，"
                "不是内容数据表；HTML 版式不按内容表格要求表名，字段配对和换行需人工对照原页")

    # 9 -----------------------------------------------------------------
    def _check_formulas(self, blocks, lines: list[str]) -> None:
        self.scope.append("公式格式与无法确认的符号")
        in_formula = False
        formula_line = 0
        for idx, line in enumerate(lines, start=1):
            stripped = line.strip()
            if stripped.startswith("$$"):
                if stripped == "$$":
                    if in_formula:
                        in_formula = False
                    else:
                        in_formula = True
                        formula_line = idx
                    continue
                # 单行 $$...$$ 视为完整公式；跨行公式按开闭状态跟踪。
                rest = stripped[2:]
                if in_formula:
                    if "$$" in rest:
                        in_formula = False
                elif "$$" in rest:
                    continue
                else:
                    in_formula = True
                    formula_line = idx
                continue
            if in_formula:
                continue
            if stripped.count("$") % 2 == 1:
                self.add("09-formula", "行内公式未闭合", LEVEL_FAIL,
                         "公式缺少 $ 结束标记", line=idx, snippet=stripped)
            if re.search(r"\\[a-zA-Z]+", stripped) and "$" not in stripped:
                self.add("09-formula", "公式缺少定界符", LEVEL_REVIEW,
                         "疑似 LaTeX 命令但未使用 $ 包裹", line=idx, snippet=stripped)
        if in_formula:
            self.add("09-formula", "独立公式未闭合", LEVEL_FAIL,
                     "公式缺少 $$ 结束标记", line=formula_line)
        if any(b.kind == "formula" for b in blocks):
            self.unverifiable.append("公式上下标、根号与希腊字母需对照原文人工确认")

    # 10 ----------------------------------------------------------------
    def _check_images(self, cleaned: str, images_dir, lines: list[str]) -> None:
        self.scope.append("图片命名/相对链接/images 目录/孤立图片")
        base = Path(images_dir)
        if not base.exists():
            self.add("10-image", "images 目录缺失", LEVEL_FAIL,
                     "成果必须包含 images 文件夹（可为空）")
        referenced: set[str] = set()
        for idx, line in enumerate(lines, start=1):
            for m in IMAGE_LINK_RE.finditer(line):
                alt, src = m.group(1).strip(), m.group(2).strip()
                if src.startswith(("http://", "https://", "data:")):
                    self.add("10-image", "图片使用外链", LEVEL_FAIL,
                             f"图片必须本地化：{src}", line=idx, snippet=src)
                    continue
                clean_src = unquote(src)
                referenced.add(Path(clean_src).name)
                if not clean_src.startswith("images/"):
                    self.add("10-image", "图片链接不在 images 目录", LEVEL_FAIL,
                             src, line=idx, advice="移动图片到 images/ 并更新链接")
                path = (base.parent / clean_src) if not Path(clean_src).is_absolute() else Path(clean_src)
                if not path.exists():
                    alt_path = base / Path(clean_src).name
                    if not alt_path.exists():
                        self.add("10-image", "图片链接失效", LEVEL_FAIL,
                                 f"文件不存在：{src}", line=idx, snippet=src)
                        continue
                if not alt:
                    self.add("10-image", "图片缺少图名", LEVEL_REVIEW,
                             f"图片 {src} 无替代文本/图号图名", line=idx)
                stem = Path(clean_src).stem
                if re.search(r'[\\/:*?"<>|]', stem):
                    self.add("10-image", "图片名含非法字符", LEVEL_FAIL, stem, line=idx)
        if base.exists():
            for file in sorted(base.iterdir()):
                if file.is_file() and file.name not in referenced:
                    self.add("10-image", "未引用图片（已保留）", LEVEL_REVIEW,
                             f"images/{file.name} 未被正文引用，仍完整保留在成果目录",
                             advice="保留原图；请人工确认是否需要补充图注或引用，不要直接删除源图")

    # 11 ----------------------------------------------------------------
    def _check_links(self, cleaned: str, lines: list[str]) -> None:
        self.scope.append("超链接清理（保留图片链接）")
        for idx, line in enumerate(lines, start=1):
            for m in LINK_RE.finditer(line):
                url = m.group(2)
                if url.startswith(("http://", "https://")):
                    self.add("11-link", "残留外部超链接", LEVEL_REVIEW,
                             f"按项目规则应清除超链接，仅保留文字：{url}",
                             line=idx, snippet=m.group(0)[:80],
                             advice="在对照界面确认是否删除链接")

    # 12 ----------------------------------------------------------------
    def _check_package(self, base_name: str, source_ext: str, images_dir,
                       package_zip, package_dir) -> None:
        self.scope.append("成果目录结构：清洗MD/原始文件/images（过程资料另存）")
        names = build_output_names(base_name, source_ext)
        if package_zip and Path(package_zip).exists():
            import zipfile
            try:
                with zipfile.ZipFile(package_zip) as zf:
                    members = zf.namelist()
            except Exception as exc:
                self.add("12-package", "ZIP 无法打开", LEVEL_FAIL, str(exc))
                return
            joined = "\n".join(members)
            for label, filename in (("MD", names["md"]), ("原始文件", names["original"])):
                if not any(m.endswith(filename) for m in members):
                    self.add("12-package", f"ZIP 缺少{label}", LEVEL_FAIL, filename)
            if not any(re.search(r"(^|/)images/$", m) for m in members):
                self.add("12-package", "ZIP 缺少 images 目录", LEVEL_FAIL,
                         "即使没有图片也必须包含空 images 文件夹")
            leaked = [m for m in members if m.rstrip("/").split("/")[-1] in KNOWN_AUXILIARY_NAMES]
            if leaked:
                self.add("12-package", "ZIP 混入过程资料", LEVEL_FAIL,
                         "、".join(leaked[:8]),
                         advice="ZIP 仅提交清洗 MD、原始文件与 images；过程资料留在本机。")
            if ".." in joined:
                self.add("12-package", "ZIP 含不安全路径", LEVEL_FAIL, "存在 ../ 路径")
        elif package_dir and Path(package_dir).exists():
            folder = Path(package_dir)
            for label, filename in (("MD", names["md"]), ("原始文件", names["original"])):
                if not (folder / filename).exists():
                    self.add("12-package", f"成果目录缺少{label}", LEVEL_FAIL, filename)
            if not (folder / "images").is_dir():
                self.add("12-package", "成果目录缺少 images", LEVEL_FAIL, "images/")
            leaked = [name for name in sorted(KNOWN_AUXILIARY_NAMES)
                      if (folder / name).is_file()]
            if leaked:
                self.add("12-package", "成果目录混入过程资料", LEVEL_FAIL,
                         "、".join(leaked),
                         advice="请重新处理该文档；成果文件夹只保留清洗 MD、原文件和 images。")
        else:
            self.unverifiable.append("成果目录尚未生成，MD/原始文件/images 结构无法检查")
