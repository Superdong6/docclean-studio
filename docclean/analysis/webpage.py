"""网页打印件的站点 chrome 清理。

只处理“网页页眉/导航/索引信息/页脚”这种明确的多信号结构；普通公文即使含
“索引号”等字样，信号不足时也原样返回。所有删除都记录原行号，便于对照。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

DATE_CN = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
DATE_ISO = re.compile(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})")

META_PATTERNS = (
    ("索引号", re.compile(r"^\s*索引号\s*[:：]\s*(.*)$")),
    ("文号", re.compile(r"^\s*文号\s*[:：]\s*(.*)$")),
    ("发文机关", re.compile(r"^\s*发文机关\s*[:：]\s*(.*)$")),
    ("成文日期", re.compile(r"^\s*成文日期\s*[:：]\s*(.*)$")),
    ("发布日期", re.compile(r"^\s*发布日期\s*[:：]\s*(.*)$")),
    ("主题分类", re.compile(r"^\s*主题分类\s*[:：]\s*(.*)$")),
    ("密级", re.compile(r"^\s*密\s*级\s*[:：]\s*(.*)$")),
)
META_NAMES = {name for name, _ in META_PATTERNS}

NAV_WORDS = {"首页", "综合", "江源玉树", "领导之窗", "政府信息公开",
             "政务服务", "政民互动", "网站首页", "政务公开"}
BREADCRUMB_RE = re.compile(r"(?:首页|当前位置|您的位置)\s*[>＞]")
HEADING_RE = re.compile(r"^#{1,6}\s+\S")
TITLE_SUFFIXES = ("通知", "办法", "法", "条例", "规定", "意见", "方案", "标准",
                  "规范", "报告", "手册", "预案", "决定", "公告", "细则",
                  "指南", "规划", "制度", "规则", "总结", "函")
FOOTER_RE = re.compile(
    r"(?:联系我们\s*[|｜]\s*网站地图|ICP\s*备|网站标识码|公网安备|版权所有|"
    r"政府网站找错|网站地图\s*[|｜]\s*联系我们)")


@dataclass
class RemovedRegion:
    start_line: int
    end_line: int
    text: str
    reason: str

    def to_dict(self) -> dict:
        return {"start_line": self.start_line, "end_line": self.end_line,
                "text": self.text, "reason": self.reason}


@dataclass
class WebCleanupResult:
    markdown: str
    detected: bool = False
    removed: list[RemovedRegion] = field(default_factory=list)
    metadata: dict[str, dict] = field(default_factory=dict)
    signals: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "detected": self.detected,
            "signals": list(self.signals),
            "removed": [r.to_dict() for r in self.removed],
            "metadata": self.metadata,
        }


def _date_value(value: str) -> str:
    text = (value or "").strip()
    m = DATE_CN.search(text)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    m = DATE_ISO.search(text)
    if m:
        return f"{int(m.group(1)):04d}-{int(m.group(2)):02d}-{int(m.group(3)):02d}"
    return text


def _meta_hit(line: str):
    for name, pattern in META_PATTERNS:
        m = pattern.match(line or "")
        if m:
            value = m.group(1).strip().strip("，,。；;")
            if value in ("（空）", "(空)", "无", "—", "-"):
                value = ""
            return name, value
    return None


def _is_meta_line(line: str) -> bool:
    return _meta_hit(line) is not None


def _is_nav_line(line: str) -> bool:
    compact = re.sub(r"\s+", "", line or "")
    return compact in NAV_WORDS


def _looks_like_body_title(line: str) -> bool:
    text = re.sub(r"^#{1,6}\s*", "", (line or "").strip()).strip()
    if not (4 <= len(text) <= 160):
        return False
    if text in NAV_WORDS or _is_meta_line(text):
        return False
    return bool(HEADING_RE.match(line or "")) or text.endswith(TITLE_SUFFIXES)


def _footer_hit(line: str) -> bool:
    return bool(FOOTER_RE.search(line or ""))


def _is_chrome_head_line(line: str) -> bool:
    """前部可明确识别的网页 chrome 行。不确定的行一律返回 False。"""

    s = (line or "").strip()
    if not s:
        return True
    if _is_meta_line(s) or _is_nav_line(s) or BREADCRUMB_RE.search(s):
        return True
    if FOOTER_RE.search(s):
        return True
    if re.match(r"^!\[[^\]]*\]\([^)]+\)\s*$", s):
        return True
    # body_start 之前出现的 Markdown 标题按站点标题处理；正文标题在
    # _find_body_start 中已经定位到最后一个元数据标签之后。
    if HEADING_RE.match(s):
        return True
    return False


def _footer_block_end(lines: list[str], start: int) -> int:
    """从页脚首行开始，只吃掉连续的页脚/空行，遇到正文、表格、附件立即停。"""

    end = start
    for idx in range(start, len(lines)):
        s = lines[idx].strip()
        if not s or _footer_hit(s):
            end = idx
            continue
        break
    return end


def _find_body_start(lines: list[str], label_indexes: list[int]) -> int | None:
    """返回正文标题的 0 基行号；优先在最后一个网页元数据标签之后寻找。"""

    start_at = (max(label_indexes) + 1) if label_indexes else 4
    for limit in (start_at, 4):
        for idx in range(limit, min(len(lines), 90)):
            text = lines[idx].strip()
            if not text or _is_meta_line(text) or _is_nav_line(text):
                continue
            if BREADCRUMB_RE.search(text):
                continue
            if _looks_like_body_title(text):
                return idx
    return None


def strip_web_chrome(markdown: str) -> WebCleanupResult:
    """识别并删除网页打印件前部 chrome 与尾部页脚。

    只有同时命中多个网页结构信号才启用，避免误删普通公文的正文。返回值始终
    可用于后续流程；未识别时 markdown 原样返回。
    """

    text = (markdown or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    result = WebCleanupResult(markdown=text)
    if len(lines) < 12:
        return result

    head = lines[:70]
    label_indexes: list[int] = []
    for idx, line in enumerate(head):
        if _is_meta_line(line):
            label_indexes.append(idx)
    has_index = any(_meta_hit(lines[i])[0] == "索引号" for i in label_indexes)
    has_org = any(_meta_hit(lines[i])[0] == "发文机关" for i in label_indexes)
    has_created = any(_meta_hit(lines[i])[0] == "成文日期" for i in label_indexes)
    has_publish = any(_meta_hit(lines[i])[0] == "发布日期" for i in label_indexes)
    has_breadcrumb = any(BREADCRUMB_RE.search(line or "") for line in head)
    nav_hits = sum(1 for line in head if _is_nav_line(line))
    footer_hits = sum(1 for line in lines[-35:] if _footer_hit(line))

    signals: list[str] = []
    if has_index:
        signals.append("索引号")
    if has_breadcrumb:
        signals.append("面包屑")
    if has_org:
        signals.append("发文机关")
    if has_created:
        signals.append("成文日期")
    if has_publish:
        signals.append("发布日期")
    if nav_hits >= 2:
        signals.append(f"导航项{nav_hits}")
    if footer_hits:
        signals.append(f"页脚{footer_hits}")

    detected = bool(
        (has_index and (has_breadcrumb or has_org or has_created or has_publish))
        or (has_breadcrumb and nav_hits >= 3 and footer_hits)
        or (has_org and has_created and has_publish and footer_hits)
    )
    if not detected:
        return result

    body_start = _find_body_start(lines, label_indexes)
    if body_start is None or body_start < 4 or body_start > 89:
        return result

    # 页眉只删除“从首行开始连续可明确识别”的 chrome；遇到不确定行立即
    # 停止，后续内容（哪怕仍像导航）一律保留，避免把正文误删。
    header_end = 0
    for idx in range(body_start):
        if _is_chrome_head_line(lines[idx]):
            header_end = idx + 1
        else:
            break

    footer_start = None
    for idx in range(body_start, len(lines)):
        if idx >= int(len(lines) * 0.55) and _footer_hit(lines[idx]):
            footer_start = idx
            break
    footer_end = _footer_block_end(lines, footer_start) if footer_start is not None else None

    removed: list[RemovedRegion] = []
    if header_end > 0:
        removed.append(RemovedRegion(
            start_line=1, end_line=header_end,
            text="\n".join(lines[:header_end]).strip(),
            reason="网页页眉/导航/索引信息（仅删除可明确识别的块）"))
    if footer_start is not None and footer_end is not None:
        removed.append(RemovedRegion(
            start_line=footer_start + 1, end_line=footer_end + 1,
            text="\n".join(lines[footer_start:footer_end + 1]).strip(),
            reason="网页页脚/备案信息（仅连续页脚块；其后的附件/正文/表格保留）"))

    metadata: dict[str, dict] = {}
    for idx, line in enumerate(lines[:max(body_start, 1)], start=1):
        hit = _meta_hit(line)
        if not hit:
            continue
        name, value = hit
        if name not in metadata:
            metadata[name] = {
                "value": _date_value(value) if name.endswith("日期") else value,
                "line": idx,
                "text": line.strip()[:200],
            }

    body_lines = lines[header_end:footer_start] if footer_start is not None else lines[header_end:]
    if footer_start is not None and footer_end is not None:
        # 页脚块之后的附件/表格/正文继续保留，不能直接删到文末。
        body_lines = list(body_lines) + lines[footer_end + 1:]
    body_text = "\n".join(body_lines).strip("\n")
    if not body_text.strip():
        return result

    result.markdown = body_text + "\n"
    result.detected = True
    result.removed = [r for r in removed if r.text]
    result.metadata = metadata
    result.signals = signals
    return result
