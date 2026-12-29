"""文档预检：可打开性、名称匹配、类别、乱码、敏感性、版本状态。"""

from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field

from ..config.defaults import CATEGORY_BY_KEY, OFFICIAL_SOURCES, REGULATED_KEYS
from ..models import LEVEL_FAIL, LEVEL_REVIEW, Finding, PreflightResult
from ..utils import MOJIBAKE_PATTERNS, count_cjk

PREFIX_RE = re.compile(r"^[A-Z]{2,4}\d{2,4}-\d-\d{8}-")
STANDARD_NO_RE = re.compile(r"\b(?:GB(?:/T)?|DB\d*(?:/T)?|CH(?:/T)?)\s*\d{2,6}")
CREDENTIAL_RES = (
    re.compile(r"(?i)(?:password|passwd|pwd|密码|口令)\s*[=:：]\s*\S+"),
    re.compile(r"(?i)(?:api[_-]?key|access[_-]?key|secret[_-]?key)\s*[=:：]\s*\S+"),
    re.compile(r"(?i)(?:账号|用户名|username)\s*[=:：]\s*\S{3,}"),
    re.compile(r"sk-[A-Za-z0-9]{16,}"),
)
SENSITIVE_WORDS = ("内部资料", "注意保存", "不得外传", "秘密", "机密", "不予公开",
                   "仅供内部使用", "涉密")
END_PUNCT = "。！？；：”’」』）)】…"


def _normalize_for_match(text: str) -> str:
    text = PREFIX_RE.sub("", text or "")
    text = re.sub(r"\.(?:docx?|pdf|txt|md)$", "", text, flags=re.IGNORECASE)
    return re.sub(r"[\s\W_]+", "", text)


def _finding(check_id: str, title: str, level: str, message: str, *,
             line: int | None = None, snippet: str = "", advice: str = "") -> Finding:
    return Finding(check_id=check_id, title=title, level=level, message=message,
                   file="", line=line, snippet=snippet[:160], advice=advice)


def run_preflight(markdown: str, *, original_name: str, category: str,
                  security: int, probe=None, filename_date: str = "",
                  title_hint: str = "", standard_no_hint: str = "") -> PreflightResult:
    result = PreflightResult(ok=True, category_guess=category)
    findings: list[Finding] = []
    text = markdown or ""
    char_total = count_cjk(text)

    # 1. 打开/完整性（来自 probe）
    if probe is not None:
        if probe.error:
            result.ok = False
            result.errors.append(probe.error)
            findings.append(_finding("FILE-OPEN", "文件可打开性", LEVEL_FAIL,
                                     probe.error, advice="请重新获取原始文件或修复格式"))
        for warning in probe.warnings:
            result.warnings.append(warning)
            findings.append(_finding("FILE-HEALTH", "文件健康检查", LEVEL_REVIEW, warning))
        if probe.pages:
            result.info["pages"] = probe.pages
        if getattr(probe, "encrypted", False):
            findings.append(_finding("FILE-ENCRYPT", "文件加密", LEVEL_REVIEW,
                                     "文件带加密标记，需确认可完整读取"))
    if char_total < 30:
        result.ok = False
        result.errors.append("正文汉字少于 30 个，疑似转换失败或空白文档")
        findings.append(_finding("FILE-EMPTY", "正文完整性", LEVEL_FAIL,
                                 f"正文仅 {char_total} 个汉字", advice="检查转换日志"))

    # 2. 文件名与正文标题
    lines = text.split("\n")
    title = (title_hint or "").strip()
    title_line = 0
    if not title:
        for idx, line in enumerate(lines[:40], start=1):
            m = re.match(r"^#\s+(.+)$", line.strip())
            if m:
                title = m.group(1).strip()
                title_line = idx
                break
    result.title_guess = title
    if title:
        ratio = difflib.SequenceMatcher(
            None, _normalize_for_match(title), _normalize_for_match(original_name)).ratio()
        if ratio < 0.55:
            findings.append(_finding(
                "NAME-TITLE", "文件名与正文标题一致性", LEVEL_REVIEW,
                f"文件名“{original_name}”与正文标题“{title}”差异较大（相似度 {ratio:.0%}）",
                line=title_line, snippet=title,
                advice="确认是否命名错误，或按正文标题重新命名"))
        result.info["title_match"] = round(ratio, 2)

    # 3. 类别与标题/文件名一致性
    cat_name = CATEGORY_BY_KEY.get(category).name if category in CATEGORY_BY_KEY else category
    has_std_no = bool((standard_no_hint or "").strip()
                       or STANDARD_NO_RE.search(title or original_name))
    if has_std_no and category != "standard":
        findings.append(_finding("NAME-CATEGORY", "文档类别一致性", LEVEL_REVIEW,
                                 f"标题/文件名含标准号，但类别为“{cat_name}”"))
    if category == "standard" and not has_std_no:
        findings.append(_finding("STD-NO", "标准号识别", LEVEL_REVIEW,
                                 "类别为标准规范，但未在标题中识别到标准号"))
    if category == "law" and not re.search(r"(法|条例|规定|办法|章程)", title or original_name):
        findings.append(_finding("LAW-NAME", "文档类别一致性", LEVEL_REVIEW,
                                 f"类别为法律法规，但标题未见法规类名称：{title or original_name}"))

    # 4. 乱码
    for idx, line in enumerate(lines, start=1):
        for pattern in MOJIBAKE_PATTERNS:
            if pattern in line:
                findings.append(_finding(
                    "MOJIBAKE", "疑似乱码", LEVEL_REVIEW,
                    f"第 {idx} 行出现疑似乱码序列“{pattern}”", line=idx,
                    snippet=line.strip(), advice="对照原文核对该行，必要时改用正确编码"))
                break

    # 5. 疑似凭据（只报告位置，不回显内容）
    for idx, line in enumerate(lines, start=1):
        if any(rx.search(line) for rx in CREDENTIAL_RES):
            findings.append(_finding(
                "CREDENTIAL", "疑似凭据", LEVEL_REVIEW,
                f"第 {idx} 行发现疑似账号/口令/密钥字段；出于安全考虑不显示内容，"
                "请人工确认并更换相关凭据", line=idx,
                advice="不要把文档中的账号密码用于程序配置或示例"))
            break

    # 6. 敏感性与密级
    joined_head = "\n".join(lines[:60])
    hit_words = [w for w in SENSITIVE_WORDS if w in joined_head]
    if hit_words or security >= 3:
        result.info["sensitive"] = True
        findings.append(_finding(
            "SENSITIVE", "内部/敏感文件提示", LEVEL_REVIEW,
            f"文档疑似含敏感标识（{('、'.join(hit_words) or '密级较高')}）；"
            "默认保持本地处理；敏感性预检命中的文件，即使在线模式也不会自动发送到 mineru 或辅助模型",
            advice="如材料不宜外传，请保持“完全离线”；确需远程处理时须先完成该文件的明确确认"))
    result.info["security"] = security

    # 7. 法规/标准版本状态
    if category in REGULATED_KEYS:
        sources = OFFICIAL_SOURCES.get(category, [])
        source_text = "；".join(f"{s['name']} {s['url']}" for s in sources) or "官方来源"
        findings.append(_finding(
            "VERSION-STATUS", "版本/有效性待核查", LEVEL_REVIEW,
            "程序无法判断该文件是否现行有效或已被修订/废止；未经官方来源核验前"
            "一律标记为“待核查”", advice=f"请到{source_text}人工核验"))
        result.status_note = "版本/有效性待核查"
        for src in sources:
            result.info.setdefault("official_sources", []).append(src)

    # 8. 目次
    toc_lines = []
    in_toc = False
    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if re.match(r"^#{0,2}\s*(?:目\s*次|目\s*录|contents?)$", stripped, re.IGNORECASE):
            in_toc = True
            toc_lines.append((idx, stripped))
            continue
        if in_toc:
            if not stripped:
                if len(toc_lines) > 2:
                    in_toc = False
                continue
            if len(toc_lines) > 200:
                break
            toc_lines.append((idx, stripped))
    result.info["has_toc"] = len(toc_lines) > 1
    if len(toc_lines) > 1:
        result.info["toc_entries"] = [t for _, t in toc_lines[1:]]

    # 9. 日期与命名
    if filename_date and not re.match(r"^\d{8}$", filename_date):
        findings.append(_finding("NAME-DATE", "命名日期", LEVEL_REVIEW,
                                 f"命名日期格式应为 YYYYMMDD：{filename_date}"))

    result.findings = findings
    if any(f.level == LEVEL_FAIL for f in findings):
        result.ok = False
    return result
