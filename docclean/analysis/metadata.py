"""元数据抽取：值 + 原文证据 + 置信度；缺失不编造。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date

from ..config.defaults import (
    META_UNKNOWN,
    METADATA_TEMPLATES,
    REQUIRED_METADATA_FIELDS,
)
from ..models import MetadataBlock, MetadataField
from ..utils import count_cjk

DATE_CN = r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日"
DATE_ISO = r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})"
DATE_ANY = rf"(?:{DATE_CN}|{DATE_ISO})"
# 封面日期常写作“2025 - 07 - 22 发布”，连字符两侧带空格。
DATE_LOOSE = r"(\d{4})\s*[-—/.]\s*(\d{1,2})\s*[-—/.]\s*(\d{1,2})"

LABEL_PATTERNS = {
    "中文名称": r"(?:中文名称|文件名称|标准名称|名\s*称)\s*[:：]\s*(.+)",
    "英文名称": r"(?:英文名称|英文名|English\s*(?:Name|Title))\s*[:：]\s*(.+)",
    "发布日期": r"(?:发布日期|发布时间|印发日期|颁布日期)\s*[:：]\s*(.+)",
    "实施日期": r"(?:实施日期|施行日期|生效日期)\s*[:：]\s*(.+)",
    "发布单位": r"(?:发布单位|印发单位|下发部门|颁布单位|发布机关|制定机关)\s*[:：]\s*(.+)",
    "抄送单位": r"(?:抄送单位|抄\s*送)\s*[:：]\s*(.+)",
    "适用范围": r"(?:适用范围|适用对象)\s*[:：]\s*(.+)",
    "引用标准": r"(?:引用标准|引用文件|规范性引用文件)\s*[:：]\s*(.+)",
    "密级": r"(?:密\s*级|保密等级)\s*[:：]\s*(.+)",
    "标准号": r"(?:标准号|标准编号)\s*[:：]\s*(.+)",
    "提出单位": r"(?:提出单位|提出部门)\s*[:：]\s*(.+)",
    "归口单位": r"(?:归口单位|归口部门)\s*[:：]\s*(.+)",
    "起草单位": r"(?:起草单位|编制单位)\s*[:：]\s*(.+)",
    "主要起草人": r"(?:主要起草人|起草人|编写人)\s*[:：]\s*(.+)",
    "替代标准": r"(?:替代标准|代替标准|代替)\s*[:：]?\s*(.+)",
    "标准状态": r"(?:标准状态|状态)\s*[:：]\s*(.+)",
    "修订状态": r"(?:修订状态|修订情况)\s*[:：]\s*(.+)",
    "作者/编写单位": r"(?:作者|编写单位|编制单位)\s*[:：]\s*(.+)",
    "编制单位": r"(?:编制单位|编写单位|承担单位)\s*[:：]\s*(.+)",
    "版本": r"(?:版本|版次|版本号)\s*[:：]\s*(.+)",
    "日期": r"(?:日期|成文日期)\s*[:：]\s*(.+)",
    "来源": r"(?:来源|出处)\s*[:：]\s*(.+)",
    "文号": r"(?:发文字号|文件编号|文号)\s*[:：]\s*(.+)",
}

STANDARD_NO_RE = re.compile(
    r"\b((?:GB(?:/T)?|DB\d*(?:/T)?|CH(?:/T)?|JGJ|CJJ|SL|HJ|NY|LY|QX|DZ|TD|DD|GBZ)"
    r"\s*\d{2,6}(?:[.\-]\d{1,4})*\s*[-—]\s*\d{2,4})\b")
ORG_RE = re.compile(
    r"^([\u4e00-\u9fff（）()·]{4,40}(?:人民政府|部|委员会|委|局|厅|办公室|中心|院|所|"
    r"协会|学会|集团|公司|大学))$")
# “（2015年3月27日青海省第十二届人民代表大会常务委员会第十八次会议通过）”
# 中的通过机关就是法规的发布单位，属于原文证据，不是推测。
ORG_ADOPT_RE = re.compile(
    r"(?:^|[）)]|日|年|月|号|\s)([\u4e00-\u9fff]{2,40}?(?:"
    r"人民代表大会常务委员会|人大常委会|人民代表大会|人民政府))"
    r"第?[一二三四五六七八九十百0-9]+次会议")
EN_TITLE_RE = re.compile(r"^[A-Za-z][A-Za-z0-9 ,;:'\-()&./]{6,240}$")
# ICS/CCS 分类号、P 页码、标准号、网址不是英文名称；必须排除，避免
# “ICS 91.120.25”抢占封面英文标题。
EN_EXCLUDE_RE = re.compile(
    r"^(?:ICS|CCS|P\s*\d+|DB|GB|ISO|IEC|ITU|EN|JIS|DIN|BS|NF|GOST)\b",
    re.IGNORECASE)
EN_CODE_RE = re.compile(r"^[A-Z0-9\s./:—–\-]+$")
TITLE_SUFFIXES = ("通知", "办法", "法", "条例", "规定", "意见", "方案", "标准",
                  "规范", "报告", "手册", "预案", "决定", "公告", "细则",
                  "指南", "规划", "制度", "规则", "总结")
DOC_NUMBER_RE = re.compile(r"[〔\[][12][0-9]{3}[〕\]][^\n]{0,12}号\s*$")


def _norm_date(y: str, m: str, d: str) -> str:
    return f"{int(y):04d}-{int(m):02d}-{int(d):02d}"


def _date_from_groups(match: re.Match, offset: int = 0) -> str:
    """从 DATE_ANY 的捕获组取日期。

    DATE_ANY 自身有 6 个组；若外层又套了一层捕获，offset=1。
    """

    groups = match.groups()
    if len(groups) >= offset + 6:
        if groups[offset]:
            return _norm_date(groups[offset], groups[offset + 1], groups[offset + 2])
        return _norm_date(groups[offset + 3], groups[offset + 4], groups[offset + 5])
    return _norm_date(groups[offset], groups[offset + 1], groups[offset + 2])


@dataclass
class Evidence:
    line: int
    text: str


def _lines(markdown: str) -> list[str]:
    return (markdown or "").split("\n")


def _find_label(lines: list[str], field_name: str, limit: int = 80):
    pat = LABEL_PATTERNS.get(field_name)
    if not pat:
        return None
    rx = re.compile(pat)
    for idx, line in enumerate(lines[:limit], start=1):
        m = rx.search(line)
        if m:
            value = m.group(1).strip()
            # Values can sit in MinerU HTML table cells.  Stop at the first tag so
            # a following “来源:…/主题分类:…” cell never becomes part of the value.
            value = re.split(r"<[^>]*>", value, maxsplit=1)[0].strip().strip("，,。；;")
            return value, Evidence(idx, line.strip()[:160])
    return None


def _find_date(lines: list[str], field_name: str, limit: int = 80):
    hit = _find_label(lines, field_name, limit)
    if hit:
        value, ev = hit
        m = re.search(DATE_ANY, value)
        if m:
            return _date_from_groups(m), ev, 0.9 if m.group(1) else 0.85
        loose = re.search(DATE_LOOSE, value)
        if loose:
            return _norm_date(loose.group(1), loose.group(2), loose.group(3)), ev, 0.85
        return value, ev, 0.5
    # 标准封面：“2025 - 07 - 22 发布”“2025 - 09 - 01 实施”。
    if field_name in ("发布日期", "实施日期"):
        suffix = r"(?:发布|印发|颁布)" if field_name == "发布日期" else r"(?:实施|施行)"
        rx = re.compile(rf"{DATE_LOOSE}\s*{suffix}")
        for idx, line in enumerate(lines[:limit], start=1):
            m = rx.search(line)
            if m:
                return (_norm_date(m.group(1), m.group(2), m.group(3)),
                        Evidence(idx, line.strip()), 0.9)
    if field_name == "发布日期":
        # 法规公布信息：“（2015年3月27日……会议通过）”“于……审议通过”。
        adopted = re.compile(
            rf"[（(]\s*({DATE_ANY})[^）)\n]{{0,100}}?"
            rf"(?:人民代表大会|人大常委会|常务委员会|会议)[^）)\n]{{0,20}}?"
            rf"(?:通过|修订|修正)[）)]")
        for idx, line in enumerate(lines[:limit], start=1):
            m = adopted.search(line)
            if m:
                return _date_from_groups(m, 1), Evidence(idx, line.strip()), 0.85
        adopted_at = re.compile(
            rf"(?:于|在)\s*({DATE_ANY})\s*[^。\n]{{0,60}}?(?:审议)?"
            rf"(?:通过|修订|修正)")
        for idx, line in enumerate(lines[:limit], start=1):
            m = adopted_at.search(line)
            if m:
                return _date_from_groups(m, 1), Evidence(idx, line.strip()), 0.8
        rx = re.compile(rf"(?:发布于|发布|印发)[^。\n]{{0,12}}?({DATE_ANY})")
        for idx, line in enumerate(lines[:limit], start=1):
            m = rx.search(line)
            if m:
                return (_date_from_groups(m, 1), Evidence(idx, line.strip()),
                        0.65 if m.group(1) else 0.6)
        # 落款处独立成行的成文日期（前面是发文机关或“印发/发布”字样）。
        date_only = re.compile(rf"^[（(]?\s*{DATE_ANY}\s*[)）]?$")
        for idx, line in enumerate(lines[:40], start=1):
            text = line.strip()
            m = date_only.match(text)
            if not m:
                continue
            prev = ""
            for back in range(idx - 2, -1, -1):
                if lines[back].strip():
                    prev = lines[back].strip()
                    break
            if not prev:
                continue
            if ORG_RE.match(prev) or re.search(r"(?:印发|发布|通知|公告|决定)", prev):
                return (_date_from_groups(m), Evidence(idx, text),
                        0.6 if m.group(1) else 0.55)
    if field_name == "实施日期":
        # 施行日期常在正文最后一条，不能只扫前 80 行。
        rx = re.compile(rf"自\s*({DATE_ANY})\s*起\s*(?:施行|实施|执行)")
        for idx, line in enumerate(lines, start=1):
            m = rx.search(line)
            if m:
                return (_date_from_groups(m, 1), Evidence(idx, line.strip()),
                        0.8 if m.group(1) else 0.75)
    return None


def _date_from_source_name(source_name: str) -> str:
    """从“TD111-1-20190523-文档名.pdf”这类文件名取发布日期。

    只在正文/网页/封面都没有日期证据时作为低置信候选，必须人工复核。
    """

    name = (source_name or "").replace("\\", "/").rsplit("/", 1)[-1]
    match = re.search(r"(?:^|[-_ ])(20\d{2})(\d{2})(\d{2})(?=[-_ .]|$)", name)
    if not match:
        return None
    try:
        value = date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None
    return value.isoformat()


def _titleish(text: str) -> bool:
    return bool(re.search(r"(?:印发|关于|《)", text)) or text.endswith(TITLE_SUFFIXES)


STRUCTURAL_HEADINGS = {"目次", "目录", "前言", "参考文献", "附录"}
# 期刊/网站栏目标题：它们可能是 PDF 的第一个 # 标题，但不是文档名称。
STANDARD_BANNER_RE = re.compile(
    r"^(?:中华人民共和国.{0,10}(?:国家标准|行业标准|地方标准|团体标准|企业标准)"
    r"|中国地质调查局地质调查技术标准|中国地震行业标准"
    r"|[\u4e00-\u9fff]{2,10}(?:省|市|自治区)(?:地方)?标准"
    r"|[\u4e00-\u9fff]{2,10}行业标准)$")
GENERIC_SECTION_TITLES = {
    "政策动态", "学会动态", "工作动态", "行业动态", "科技动态", "地方动态",
    "简讯", "动态", "卷首语", "编者按", "本刊特稿", "特别报道", "政策法规",
    "政策发布", "通知公告", "图片新闻", "工作简报", "情况通报", "编者的话",
    "目录", "目次",
}
# 公文标题前的发文机关，如“中共中央 国务院 关于……”“青海省人民政府 关于……”。
ISSUER_TOKEN = (
    r"(?:中共中央办公厅|国务院办公厅|中共中央|国务院|"
    r"全国人民代表大会常务委员会|全国人大常委会|全国人民代表大会|"
    r"[\u4e00-\u9fff]{2,12}(?:人民政府|委员会|办公厅|办公室|部|委|局|厅))")
ISSUER_PREFIX_RE = re.compile(rf"^(?:(?:{ISSUER_TOKEN})\s*){{1,4}}(?=关于)")


def _is_fragmented_title(text: str) -> bool:
    """识别 PDF 封面被 MinerU 拆成“天 津 市 地”的碎片标题。"""

    compact = re.sub(r"\s+", "", text or "")
    cjk = count_cjk(compact)
    spaces = len(re.findall(r"\s+", (text or "").strip()))
    return 2 <= cjk <= 12 and spaces >= cjk - 1


INNER_TITLE_RE = re.compile(
    r"(?:印发|转发|批转|发布|公布)(?:修订后的|修改后的)?\s*《([^》]{2,80})》")


def _inner_title(lines: list[str], composed: str) -> tuple[str, Evidence, float] | None:
    """公文通知标题中的被印发/转发文件名称。

    只有正文前部确实出现该名称的独立一行时才采用，避免把普通“关于……的通知”
    误改成附件名。证据行优先使用该独立标题行。
    """

    for match in INNER_TITLE_RE.finditer(composed or ""):
        candidate = re.sub(r"\s+", "", match.group(1)).strip()
        if not (2 <= len(candidate) <= 80):
            continue
        for idx, line in enumerate(lines[:60], start=1):
            text = re.sub(r"^#{1,6}\s*", "", line.strip())
            text = re.sub(r"\s+", "", text.strip().strip("_* "))
            text = re.sub(r"^(?:附件|附)\s*[:：]?\s*", "", text)
            if text == candidate:
                return candidate, Evidence(idx, line.strip()), 0.9
    return None


def _squash_cjk_spaces(text: str) -> str:
    """只压缩汉字之间的排版空格，保留英文单词之间的空格。"""

    return re.sub(r"(?<=[\u4e00-\u9fff])\s+(?=[\u4e00-\u9fff])",
                  "", text or "").strip()


def _strip_issuer_prefix(title: str) -> str:
    """去掉公文标题前的发文机关，得到可检索的文件名。

    “中共中央 国务院 关于建立……的意见” -> “关于建立……的意见”。
    “国务院办公厅关于印发《X》的通知”不在此处处理，交给 _inner_title。
    """

    compact = _squash_cjk_spaces(re.sub(r"^#{1,6}\s*", "", title or "").strip().strip("_* "))
    if re.search(r"(?:印发|转发|批转|发布|公布).*《", compact):
        return compact
    match = ISSUER_PREFIX_RE.match(compact)
    if match:
        rest = compact[match.end():].strip()
        if len(rest) >= 4:
            return rest
    return compact


def _title_score(text: str, idx: int, level: int) -> float:
    compact = _squash_cjk_spaces(text)
    cjk = count_cjk(compact)
    score = 0.0
    if compact.endswith(TITLE_SUFFIXES):
        score += 2.0
    if "关于" in compact and compact.endswith(TITLE_SUFFIXES):
        score += 2.0
    if 8 <= cjk <= 60:
        score += 2.0
    elif 5 <= cjk < 8:
        score += 1.0
    if level <= 2:
        score += 1.0
    if _strip_issuer_prefix(compact) != compact:
        score += 1.0
    if "《" in compact and "》" in compact:
        score += 1.0
    # 同一份期刊/汇编里可能有多篇文章，第一篇文章优先。
    score += max(0.0, (80 - idx) / 80.0) * 1.5
    return score


def _join_title_continuation(lines: list[str], idx: int, title: str) -> tuple[str, int]:
    """拼接被 PDF 换行拆断的标题（如“…评价规” + “范（1:50 000…）”）。

    只在当前标题明显不完整、下一非空行是短续行且拼合后出现标题后缀时采用，
    避免把发文机关、日期或正文首句拼进标题。返回 (标题, 最后一行的 1 基行号)。
    """

    compact = _squash_cjk_spaces(re.sub(r"^#{1,6}\s*", "", title or "").strip().strip("_* "))
    if not compact or compact.endswith(TITLE_SUFFIXES):
        return title, idx
    for j in range(idx, min(idx + 3, len(lines))):
        nxt = lines[j].strip()
        if not nxt:
            continue
        # 云端 OCR 会把一个题名拆成两个 Markdown 标题，例如
        # “# …生态保护与修” + “## 复条例”。只剥标题标记，仍按下面
        # 的“短续行 + 拼合后出现 TITLE_SUFFIXES + 非结构标题”严格准入。
        nxt = re.sub(r"^#{1,6}\s*", "", nxt).strip()
        if nxt.startswith(("!", "<", "|")) or DOC_NUMBER_RE.search(nxt):
            return title, idx
        if re.match(r"^(?:第[一二三四五六七八九十百千零〇0-9]+[章节编篇部分条]|目[录次]|附录|附件|前言|引言|参考文献)", nxt):
            return title, idx
        if re.search(r"^[（(]?\s*\d{4}\s*[年./-]\s*\d{1,2}", nxt):
            return title, idx
        if len(nxt) > 60 or nxt.endswith(("。", "；", ";", "：", ":")):
            return title, idx
        candidate = compact + nxt.strip()
        if not any(suffix in candidate for suffix in TITLE_SUFFIXES):
            return title, idx
        return candidate[:120], j + 1
    return title, idx


def _find_title(markdown: str) -> tuple[str, Evidence, float]:
    lines = _lines(markdown)
    # 标准封面常被 MinerU 拆成“# 天 津 市 地 / 方 标 准”，“政策动态”等栏目名
    # 也常被当成第一个标题。候选标题按“像不像公文标题”打分，而不是直接取第一个。
    fragmented_fallback = None
    candidates: list[tuple[float, int, str, int]] = []
    # 目次之后的同文标题通常是每页页眉，不能反过来击败封面的完整题名。
    toc_line = 0
    for toc_idx, toc_line_text in enumerate(lines[:80], start=1):
        if re.match(r"^#{1,6}\s*(?:目\s*次|目\s*录|contents?)\s*$",
                    toc_line_text.strip(), re.IGNORECASE):
            toc_line = toc_idx
            break
    for idx, line in enumerate(lines[:80], start=1):
        m = re.match(r"^(#{1,6})\s+(.+)$", line.strip())
        if not m:
            continue
        level = len(m.group(1))
        title = re.sub(r"^(?:文档|文件)?名?称\s*[:：]", "", m.group(2)).strip()
        compact = re.sub(r"\s+", "", _squash_cjk_spaces(title))
        if not compact:
            continue
        if _is_fragmented_title(title) or compact in STRUCTURAL_HEADINGS:
            if fragmented_fallback is None:
                fragmented_fallback = (title, Evidence(idx, line.strip()), 0.5)
            continue
        if compact in GENERIC_SECTION_TITLES or STANDARD_BANNER_RE.match(compact):
            continue
        candidates.append((_title_score(title, idx, level), idx, title, level))
    if candidates:
        cover_candidates = [c for c in candidates if not toc_line or c[1] < toc_line]
        pool = cover_candidates or candidates
        _, idx, raw_title, _ = max(pool, key=lambda item: (item[0], -item[1]))
        # 标准封面常见“规范 ——项目…”：只收紧破折号两侧 OCR 空格，不改字词。
        raw_title = re.sub(r"\s*—{2}\s*", "——", raw_title).strip()
        raw_title, end_idx = _join_title_continuation(lines, idx, raw_title)
        inner = _inner_title(lines, raw_title)
        if inner:
            return inner
        title = _strip_issuer_prefix(raw_title)
        evidence_text = " / ".join(
            line.strip() for line in lines[idx - 1:end_idx] if line.strip())
        return title[:120], Evidence(idx, evidence_text), 0.9
    # 公文标题常被转换成多行（“国务院办公厅关于印发”/“《…》的通知”）。
    # 合并连续标题行，遇到发文字号、主送机关、日期或正文句号即停止。
    first_idx = 0
    parts: list[str] = []
    for idx, line in enumerate(lines[:15], start=1):
        text = line.strip()
        if not text:
            if parts:
                break
            continue
        if text.startswith(("<!--", "!", "<", "|")):
            if parts:
                break
            continue
        if re.match(r"^#{1,6}\s", text) or re.match(r"^[^：:]{1,20}[：:]\s*$", text):
            if parts:
                break
            continue
        if DOC_NUMBER_RE.search(text):
            break
        if re.search(r"(?:发布日期|实施日期|印发日期|密级)\s*[:：]", text):
            break
        if re.search(r"^[（(]?\s*\d{4}\s*[年./-]\s*\d{1,2}", text):
            if parts:
                break
            continue
        if text.endswith(("：", ":", "。", "；", ";")) or len(text) > 60:
            break
        if not parts:
            if not _titleish(text):
                continue
            first_idx = idx
            parts.append(text)
        else:
            parts.append(text)
        if text.endswith(TITLE_SUFFIXES) or len(parts) >= 3:
            break
    if parts:
        title = re.sub(r"\s+", "", "".join(parts))
        inner = _inner_title(lines, title)
        if inner:
            return inner
        title = _strip_issuer_prefix(title)
        return title[:120], Evidence(first_idx, lines[first_idx - 1].strip()), 0.65
    for idx, line in enumerate(lines[:15], start=1):
        text = line.strip()
        if not text or text.startswith(("<!--", "!", "<")):
            continue
        if 4 <= len(text) <= 60 and count_cjk(text) >= 3:
            return text, Evidence(idx, line.strip()), 0.6
    return "", Evidence(0, ""), 0.0


# 只有这些字段允许在无标签时回退为“正文中第一个机构名”。抄送、提出、
# 归口、起草等字段必须看到明确标签，否则宁可为空，不能拿发文单位冒充。
ORG_FALLBACK_FIELDS = {"发布单位", "作者/编写单位", "编制单位", "来源"}


def _find_org(lines: list[str], field_name: str, limit: int = 120):
    if field_name == "发布单位":
        # 政策统计制度的“制定机关”通常在目录之后的表头，能越过前 120 行。
        limit = max(limit, 400)
    hit = _find_label(lines, field_name, limit)
    if hit:
        return hit[0], hit[1], 0.9
    if field_name not in ORG_FALLBACK_FIELDS:
        return None
    if field_name == "发布单位":
        # 法规常在标题下方写“（日期 … 人民代表大会常务委员会第 N 次会议通过）”，
        # 通过机关可作为发布单位证据；其他单位字段仍只认明确标签。
        for idx, line in enumerate(lines[:limit], start=1):
            m = ORG_ADOPT_RE.search(line)
            if m:
                return m.group(1), Evidence(idx, line.strip()), 0.8
    for idx, line in enumerate(lines[:limit], start=1):
        text = re.sub(r"^#{1,6}\s*", "", line.strip()).strip("_* ")
        text = re.sub(r"\s+", "", text)
        text = re.sub(r"发布$", "", text).strip()
        if ORG_RE.match(text):
            return text, Evidence(idx, line.strip()), 0.55
    return None


def _find_scope(lines: list[str], limit: int = 200):
    hit = _find_label(lines, "适用范围", limit)
    if hit:
        return hit[0], hit[1], 0.9
    rx = re.compile(r"(本(?:法|条例|规定|办法|文件|标准|规范|细则|意见|方案)适用于[^。；\n]{4,180})")
    for idx, line in enumerate(lines[:limit], start=1):
        m = rx.search(line)
        if m:
            return m.group(1), Evidence(idx, line.strip()), 0.75
    # 法规常见写法：“本省行政区域内的气象灾害防御活动，适用本条例。”
    rx2 = re.compile(
        r"(?:^|[。；\s])((?:本省|本市|本县|本自治区|本行政区域)[^。；\n]{0,120}?)"
        r"[，,]?\s*适用(?:于)?本(?:法|条例|规定|办法|文件|标准|规范|细则|意见|方案)")
    for idx, line in enumerate(lines[:limit], start=1):
        m = rx2.search(line)
        if m:
            value = m.group(1).strip("，, ")
            if len(value) >= 4:
                return value, Evidence(idx, line.strip()), 0.75
    return None


REF_BOILERPLATE_PATTERNS = (
    re.compile(r"本(?:标准|文件|规范|导则|规定)内容引用了下列文件(?:或其中的条款)?[。；;]?"),
    re.compile(r"下列文件(?:中)?的内容通过文中的规范性引用而构成本文件必不可少的条款[。；;]?"),
    re.compile(r"下列文件对于本文件的应用是必不可少的[。；;]?"),
    re.compile(r"凡是(?:(?:不)?注日期的引用文件)[^。；;\n]*[。；;]?"),
    re.compile(r"其最新版本适用于本(?:标准|文件|规范|导则|规定)[。；;]?"),
)
REF_STANDARD_RE = re.compile(
    r"(?:GB(?:/T)?|DB\d*(?:/T)?|CH(?:/T)?|JGJ|CJJ|SL|HJ|NY|LY|QX|DZ|TD|GBZ)"
    r"\s*\d{2,6}(?:[.\-]\d{1,4})*(?:\s*[-—]\s*\d{2,4})?")
REF_NAMED_RE = re.compile(r"《[^》]{2,60}?(?:标准|规范|规程|导则|技术要求|准则)》")
REF_TITLE_SUFFIXES = ("标准", "规范", "规程", "导则", "指南", "总纲", "技术要求",
                      "准则", "规定", "办法")


def _is_ref_boilerplate(text: str) -> bool:
    return any(pat.search(text) for pat in REF_BOILERPLATE_PATTERNS)


def _clean_refs_value(text: str) -> str:
    value = text or ""
    for pat in REF_BOILERPLATE_PATTERNS:
        value = pat.sub("", value)
    value = re.sub(r"^[\s：:；;，,。、]+", "", value)
    value = re.sub(r"[\s]+", " ", value)
    return value.strip("；;，,。、 ")


def _clean_ref_entry(text: str) -> str:
    value = re.sub(r"^[\s•·\-—*]+", "", text or "").strip()
    value = re.sub(r"(?:\.{2,}|…+)\s*\d+\s*$", "", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip("；;，,。、 ")


def _looks_like_ref(text: str) -> bool:
    if REF_STANDARD_RE.search(text) or REF_NAMED_RE.search(text):
        return True
    if text.startswith(("本", "凡", "其", "下列", "注")):
        return False
    # 红框里的条目可能是“名称 总纲（环办政法〔2016〕67号）”，不以文体后缀
    # 结尾，但仍是引用文件；只要正文中含标准文体词且长度合理就收。
    return 3 <= len(text) <= 160 and any(
        word in text for word in REF_TITLE_SUFFIXES)


def _find_refs(lines: list[str], limit: int = 200):
    hit = _find_label(lines, "引用标准", limit)
    if hit:
        value = _clean_refs_value(hit[0])
        if value:
            return value, hit[1], 0.9
    # 标准正文的“规范性引用文件”章节：提取章节里的完整条目（标准号+名称）。
    # 明确写“没有”时不能把封面自身标准号或前言里的示例当成引用标准。
    section_idx = None
    ev = None
    for idx, line in enumerate(lines[:limit], start=1):
        if "规范性引用文件" not in line:
            continue
        stripped_line = line.strip()
        if "没有" in stripped_line:
            return None
        # 不能把“2 规范性引用文件....1”这样的目次行误当成正文标题，
        # 否则读几行后遇到“## 前言”就停止并得到空引用标准。
        if re.search(r"(?:\.{2,}|…{2,}|·{2,})\s*[0-9IVXLCivxlc]+\s*$", stripped_line):
            continue
        if len(stripped_line) > 80:
            continue
        section_idx = idx
        ev = Evidence(idx, stripped_line)
        # 优先取真正的 Markdown 章节标题；若它还没出现，暂记第一个候选。
        if re.match(r"^\s{0,3}#{1,6}\s+\S", stripped_line):
            break
    if section_idx is not None:
        entries: list[str] = []
        for line in lines[section_idx:section_idx + 60]:
            text = line.strip()
            if not text:
                continue
            if text.startswith("#"):
                break
            if re.match(r"^\d+(?:\.\d+)*\s+\S", text):
                break
            if re.match(r"^\d+$", text):
                continue
            if _is_ref_boilerplate(text):
                continue
            if not _looks_like_ref(text):
                continue
            entry = _clean_ref_entry(text)
            if entry and entry not in entries:
                entries.append(entry)
        if entries:
            return "；".join(entries)[:600], ev, 0.85
        return None
    # 法规正文可能只写标准名称或标准号；逐行收集，保留完整名称。
    refs: list[str] = []
    ev = None
    for idx, line in enumerate(lines[:limit], start=1):
        text = line.strip()
        found = REF_STANDARD_RE.findall(text)
        found_named = REF_NAMED_RE.findall(text)
        for item in found + found_named:
            if item not in refs:
                refs.append(item)
        if (found or found_named) and ev is None:
            ev = Evidence(idx, text)
    if refs:
        return "、".join(refs)[:400], ev, 0.6
    return None


def _normalise_english_title(text: str) -> str:
    """统一英文标准题名中的 OCR 破折号和中文括号，去掉稿次说明。

    只做无损的排版归一并移除不属于名称的“（征求意见稿）”等状态尾注；
    返回的是候选值，原文证据仍由调用方使用修改前的整行。
    """

    value = text.strip("_* \t")
    value = re.sub(r"\s*[（(]\s*(?:征求意见稿|送审稿|报批稿|草案|讨论稿|修订稿|批准稿)\s*[）)]\s*$", "", value)
    value = value.replace("——", " - ").replace("—", " - ").replace("–", "-").replace("−", "-")
    value = value.replace("（", "(").replace("）", ")").replace("‘", "'").replace("’", "'")
    value = re.sub(r"\s+", " ", value).strip(" -,;:")
    return value


def _english_score(text: str) -> float:
    """英文标题候选打分：排除分类号/标准号/网址，优先多词、含小写的标题。"""

    if not text or len(text) > 240 or "http" in text.lower():
        return 0.0
    if EN_EXCLUDE_RE.match(text) or EN_CODE_RE.match(text):
        return 0.0
    if not EN_TITLE_RE.match(text):
        return 0.0
    words = re.findall(r"[A-Za-z][A-Za-z'\-]*", text)
    if len(words) < 2 or not re.search(r"[a-z]", text):
        return 0.0
    return len(words) * 2.0 + min(len(text), 80) / 20.0


def _find_english(lines: list[str], title: str = "", limit: int = 80):
    hit = _find_label(lines, "英文名称", limit)
    if hit:
        return hit[0], hit[1], 0.85
    # 优先取中文标题之后 1-15 行的英文标题；封面英文通常紧跟中文名称。
    title_idx = 0
    title_key = re.sub(r"\s+", "", title or "")
    if title_key:
        for idx, line in enumerate(lines[:limit], start=1):
            plain = re.sub(r"^#{1,6}\s*", "", line.strip())
            if title_key in re.sub(r"\s+", "", plain):
                title_idx = idx
                break
    best: tuple[float, int, str] | None = None
    for idx, line in enumerate(lines[:limit], start=1):
        raw_text = re.sub(r"^#{1,6}\s*", "", line.strip()).strip("_* ")
        text = _normalise_english_title(raw_text)
        score = _english_score(text)
        if not score:
            continue
        if title_idx and title_idx < idx <= title_idx + 15:
            score += 6.0
        if idx <= 20:
            score += 1.0
        # 同分时取更靠前的候选，避免落到正文后面的参考文献。
        if best is None or score > best[0] + 1e-9:
            best = (score, idx, text)
    if best is not None:
        ev = Evidence(best[1], lines[best[1] - 1].strip())
        return best[2], ev, 0.5
    return None


def _find_standard_no(lines: list[str], title: str):
    hit = _find_label(lines, "标准号", 60)
    if hit:
        return hit[0], hit[1], 0.9
    m = STANDARD_NO_RE.search(title) or None
    if m:
        return re.sub(r"\s+", " ", m.group(1)), Evidence(1, title), 0.8
    for idx, line in enumerate(lines[:40], start=1):
        m = STANDARD_NO_RE.search(line)
        if m:
            return re.sub(r"\s+", " ", m.group(1)), Evidence(idx, line.strip()), 0.7
    return None


def _find_doc_number(lines: list[str]):
    """从政策版头/标签找有原文证据的发文字号，不把正文引用当作文号。"""
    hit = _find_label(lines, "文号", 400)
    if hit:
        value, ev = hit
        return value, ev, 0.95
    rx = re.compile(
        r"^#{0,6}\s*([\u4e00-\u9fffA-Za-z]{1,24}\s*[〔\[][12][0-9]{3}[〕\]]"
        r"\s*第?[0-9０-９]{1,5}\s*号)\s*$")
    for idx, line in enumerate(lines[:80], start=1):
        m = rx.match(line.strip())
        if m:
            return re.sub(r"\s+", " ", m.group(1)).strip(), Evidence(idx, line.strip()), 0.9
    return None


def _find_revision_status(lines: list[str]):
    hit = _find_label(lines, "修订状态", 60)
    if hit:
        return hit[0], hit[1], 0.9
    rx = re.compile(rf"{DATE_ANY}[^。\n]{{0,40}}?(?:修订|修正|修改)")
    for idx, line in enumerate(lines[:120], start=1):
        m = rx.search(line)
        if m:
            g = m.groups()
            date = _norm_date(g[0], g[1], g[2]) if g[0] else _norm_date(g[3], g[4], g[5])
            return f"{date} 修订", Evidence(idx, line.strip()), 0.75
    for idx, line in enumerate(lines[:120], start=1):
        if re.search(r"(?:修正案|修订版|第[一二三四五六七八九十]+次修正)", line):
            return line.strip()[:80], Evidence(idx, line.strip()), 0.65
    return None


def _find_status(lines: list[str]):
    hit = _find_label(lines, "标准状态", 80)
    if hit:
        return hit[0], hit[1], 0.85
    for idx, line in enumerate(lines[:80], start=1):
        for word in ("现行", "废止", "即将实施", "被代替", "作废"):
            if re.search(rf"(?:状态|标准状态)[:：]?\s*{word}", line):
                return word, Evidence(idx, line.strip()), 0.7
    return None


def _detect_security(lines: list[str], default: int) -> tuple[str, Evidence | None, float]:
    hit = _find_label(lines, "密级", 40)
    if hit:
        value, ev = hit
        for num, label in {1: "公开", 2: "内部", 3: "秘密", 4: "机密"}.items():
            if label in value:
                return label, ev, 0.9
        return value, ev, 0.6
    for idx, line in enumerate(lines[:40], start=1):
        for num, label in {4: "机密", 3: "秘密", 2: "内部", 1: "公开"}.items():
            if re.search(rf"(?:密级|保密)[:：]?\s*{label}", line):
                return label, Evidence(idx, line.strip()), 0.85
    return {1: "公开", 2: "内部", 3: "秘密", 4: "机密"}.get(default, "内部"), None, 0.0


WEB_FIELD_KEYS = {
    "发布日期": ("发布日期", "成文日期"),
    "日期": ("成文日期",),
    "发布单位": ("发文机关",),
    "密级": ("密级",),
    "文号": ("文号", "发文字号"),
    "抄送单位": ("抄送单位",),
    "实施日期": ("实施日期",),
}


def _web_value(web_meta: dict | None, name: str):
    """从网页索引信息取字段；只返回有值的项。"""

    for key in WEB_FIELD_KEYS.get(name, ()): 
        entry = (web_meta or {}).get(key)
        if isinstance(entry, dict) and str(entry.get("value", "")).strip():
            return entry, key
    return None, ""


def extract_metadata(markdown: str, category_key: str, *,
                     security_default: int = 1,
                     model_fields: dict | None = None,
                     translator=None,
                     web_meta: dict | None = None,
                     cover_fields: dict | None = None,
                     source_name: str = "") -> MetadataBlock:
    """按类别模板抽取元数据。model_fields: {name: {value,evidence,confidence}}。

    web_meta 来自网页打印件的索引信息（索引号/发文机关/成文日期/发布日期等），
    其值只作为带原文行号的候选；成文日期替代发布日期时会强制标记复核。
    """

    template_key = category_key if category_key in METADATA_TEMPLATES else "generic"
    template = METADATA_TEMPLATES[template_key]
    lines = _lines(markdown)
    title, title_ev, title_conf = _find_title(markdown)
    result = MetadataBlock(category=category_key, template_key=template_key)

    for name in template:
        value, evidence, confidence = "", "", 0.0
        filename_date_used = False
        cover_hit = (cover_fields or {}).get(name)
        web_hit, web_key = _web_value(web_meta, name)
        if isinstance(cover_hit, dict) and str(cover_hit.get("value", "")).strip():
            value = str(cover_hit.get("value", "")).strip()
            evidence = str(cover_hit.get("evidence", "PDF封面"))
            confidence = float(cover_hit.get("confidence", 0.9) or 0.9)
            web_key = ""
        elif web_hit:
            value = str(web_hit.get("value", "")).strip()
            evidence = f"第{web_hit.get('line', 0)}行：{web_hit.get('text', '')}"
            confidence = 0.75 if web_key == "成文日期" else 0.9
        elif name in ("中文名称", "标题"):
            value, confidence = title, title_conf
            evidence = f"第{title_ev.line}行：{title_ev.text}" if title_ev.line else ""
        elif name == "英文名称":
            found = _find_english(lines, title)
            if found:
                value, ev, confidence = found
                evidence = f"第{ev.line}行：{ev.text}"
        elif name in ("发布日期", "实施日期", "日期"):
            found = _find_date(lines, name)
            if found:
                value, ev, confidence = found
                evidence = f"第{ev.line}行：{ev.text}"
            elif name in ("发布日期", "日期") and source_name:
                # 正文没有日期时，用户文件名中的 YYYYMMDD 是唯一可追溯证据；
                # 只作低置信候选，不能覆盖正文日期，实施日期仍不推测。
                filename_value = _date_from_source_name(source_name)
                if filename_value:
                    value, confidence = filename_value, 0.55
                    evidence = f"来源文件名：{source_name}"
                    filename_date_used = True
        elif name in ("发布单位", "抄送单位", "提出单位", "归口单位", "起草单位",
                      "作者/编写单位", "编制单位", "来源"):
            found = _find_org(lines, name)
            if found:
                value, ev, confidence = found
                evidence = f"第{ev.line}行：{ev.text}"
        elif name == "版本":
            hit = _find_label(lines, "版本", 80)
            if hit:
                value, ev = hit
                confidence = 0.85
                evidence = f"第{ev.line}行：{ev.text}"
        elif name == "适用范围":
            found = _find_scope(lines)
            if found:
                value, ev, confidence = found
                evidence = f"第{ev.line}行：{ev.text}"
        elif name == "引用标准":
            found = _find_refs(lines)
            if found:
                value, ev, confidence = found
                evidence = f"第{ev.line}行：{ev.text[:200]}"
        elif name == "密级":
            value, ev, confidence = _detect_security(lines, security_default)
            evidence = f"第{ev.line}行：{ev.text}" if ev else ""
        elif name == "文号":
            found = _find_doc_number(lines)
            if found:
                value, ev, confidence = found
                evidence = f"第{ev.line}行：{ev.text[:160]}"
        elif name == "标准号":
            found = _find_standard_no(lines, title)
            if found:
                value, ev, confidence = found
                evidence = f"第{ev.line}行：{ev.text[:120]}"
        elif name == "修订状态":
            found = _find_revision_status(lines)
            if found:
                value, ev, confidence = found
                evidence = f"第{ev.line}行：{ev.text}"
        elif name == "标准状态":
            found = _find_status(lines)
            if found:
                value, ev, confidence = found
                evidence = f"第{ev.line}行：{ev.text}"
        elif name == "替代标准":
            hit = _find_label(lines, "替代标准", 80)
            if hit:
                value, ev = hit
                m = STANDARD_NO_RE.search(value)
                value = m.group(1) if m else value
                confidence = 0.85
                evidence = f"第{ev.line}行：{ev.text}"
        elif name == "主要起草人":
            hit = _find_label(lines, "主要起草人", 120)
            if hit:
                value, ev = hit
                confidence = 0.9
                evidence = f"第{ev.line}行：{ev.text}"

        field = MetadataField(name=name, value=value.strip(), evidence=evidence,
                              confidence=round(confidence, 2),
                              source="rule" if value else "empty")
        if name == "密级" and not evidence:
            # 原文没有密级声明时这是“采用当前默认公开策略”，不是从原文
            # 抽出的证据；记录 origin=default，不以虚假证据/低置信度告警。
            field.source = "default"
        if filename_date_used:
            field.source = "filename"
            field.needs_review = True
        if web_key == "成文日期":
            field.needs_review = True
        result.fields.append(field)

    # 模型候选：仅在本地未命中时填充，且强制标记复核
    for name, cand in (model_fields or {}).items():
        field = result.get(name)
        if field is None or field.filled or not cand.get("value"):
            continue
        field.value = str(cand["value"]).strip()
        field.evidence = f"模型候选：{cand.get('evidence', '')}"[:300]
        field.confidence = float(cand.get("confidence", 0.4) or 0.4)
        field.source = "model"
        field.needs_review = True

    # 仅方针政策允许按项目规则翻译中文名称。法律法规原文没有英文名称
    # 必须留空，不调用翻译模型；其他模板也不自动编造英文名。
    english_field = result.get("英文名称")
    if (template_key == "policy" and english_field is not None
            and not english_field.filled and translator and title.strip()):
        try:
            translated = translator(title)
        except Exception:
            translated = ""
        if translated:
            english_field.value = str(translated).strip()
            english_field.source = "model"
            english_field.machine_translated = True
            english_field.needs_review = True
            english_field.confidence = 0.5
            english_field.evidence = "由中文名称机器翻译，需人工确认"

    # 缺失必填字段 -> 待核实
    required = REQUIRED_METADATA_FIELDS.get(template_key, ())
    for field in result.fields:
        if not field.filled:
            if field.name == "英文名称" and template_key == "law":
                field.value = ""      # 法规英文名原文没有则留空
                field.needs_review = True
            elif template_key == "generic":
                continue              # 普通文档不强行生成字段
            elif field.name in required:
                field.value = META_UNKNOWN
                field.needs_review = True
            else:
                field.value = ""
        elif field.confidence < 0.6 and field.source != "default":
            field.needs_review = True
    return result


def metadata_markdown_lines(block: MetadataBlock) -> list[str]:
    """元数据区：字段名: 值，按模板顺序，不加粗。"""

    lines = []
    for field in block.fields:
        if block.template_key == "generic" and not field.filled:
            continue
        lines.append(f"{field.name}：{field.value}")
    return lines


def render_metadata_block(block: MetadataBlock) -> str:
    lines = metadata_markdown_lines(block)
    if not lines:
        return ""
    # Markdown 普通单换行在多数渲染器里会合并成一整段；字段行末的两个
    # 空格是标准硬换行。保留逐字段展示，又不加粗字段值或改变字段顺序。
    return "  \n".join(lines) + "\n\n"


def parse_metadata_block(markdown: str, template: tuple[str, ...]) -> dict[str, str]:
    """从成品 MD 前部读回元数据（用于编辑后回写、质检）。"""

    found: dict[str, str] = {}
    known = set(template)
    for line in (markdown or "").split("\n")[:80]:
        line = line.strip()
        if not line:
            if found:
                break
            continue
        m = re.match(r"^([^:：]{1,20})[:：]\s*(.*)$", line)
        if not m:
            if found:
                break
            continue
        name, value = m.group(1).strip(), m.group(2).strip()
        if name in known:
            found[name] = value
    return found


def metadata_problems(block: MetadataBlock) -> list[tuple[str, str, str]]:
    """返回 (字段, 级别, 说明)。级别: fail | review。"""

    problems: list[tuple[str, str, str]] = []
    template = METADATA_TEMPLATES.get(block.template_key, ())
    names = [f.name for f in block.fields]
    if names != list(template):
        problems.append(("字段顺序", "fail", f"当前顺序 {names} 与模板 {list(template)} 不一致"))
    for field in block.fields:
        value = (field.value or "").strip()
        if field.source == "default":
            continue  # 当前默认密级策略：无原文证据但不冒充抽取结果
        if field.name == "英文名称" and block.template_key == "law":
            continue
        if not value:
            problems.append((field.name, "review", "字段为空，原文未提供或未识别"))
        elif value == META_UNKNOWN:
            problems.append((field.name, "review", "字段标记为待核实"))
        elif not field.evidence and field.source not in ("manual", "人工编辑"):
            # 人工编辑值不要求原文证据；“人工编辑”是桌面/Web 编辑器写入的别名。
            problems.append((field.name, "review", "缺少原文证据"))
        if field.machine_translated:
            problems.append((field.name, "review", "机器翻译候选，需人工审核"))
        if field.needs_review and value not in ("", META_UNKNOWN):
            problems.append((field.name, "review", "抽取置信度低，需人工确认"))
    return problems


def metadata_to_dict(block: MetadataBlock) -> dict:
    return block.to_dict()
