"""成果命名：分类标引号-密级-发布日-文档名称。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .config.defaults import SECURITY_LEVELS
from .utils import ensure_windows_safe, safe_filename

DATE_RE = re.compile(r"^\d{8}$")
UNKNOWN = "待核实"


@dataclass
class NamingResult:
    base_name: str
    issues: list[str] = field(default_factory=list)
    needs_review: bool = False


def normalize_date(value: str) -> tuple[str, bool]:
    raw = (value or "").strip()
    if not raw:
        return "", True
    m = re.match(r"^(\d{4})\s*[-年./]\s*(\d{1,2})\s*[-月./]\s*(\d{1,2})\s*日?$", raw)
    if not m:
        compact = re.sub(r"\D", "", raw)
        if len(compact) == 8:
            return compact, False
        return "", True
    y, mo, d = m.groups()
    return f"{int(y):04d}{int(mo):02d}{int(d):02d}", False


def build_base_name(*, code: str, security: int | str, publish_date: str,
                    title: str, max_title_len: int = 50) -> NamingResult:
    issues: list[str] = []
    code = (code or "").strip() or "TD000"
    try:
        sec = int(security)
    except (TypeError, ValueError):
        sec = 0
    if sec not in SECURITY_LEVELS:
        issues.append(f"密级 {security!r} 不在 1-4 范围内，已标记待核实")
        sec_text = UNKNOWN
    else:
        sec_text = str(sec)
    date_text, date_unknown = normalize_date(publish_date)
    if date_unknown:
        date_text = UNKNOWN
        issues.append("发布日期缺失或格式无法确认，文件名使用“待核实”")
    clean_title = safe_filename((title or "").strip(), max_title_len, fallback="未命名文档")
    if not clean_title:
        clean_title = "未命名文档"
        issues.append("文档名称为空，已使用占位名")
    base = f"{code}-{sec_text}-{date_text}-{clean_title}"
    base = ensure_windows_safe(safe_filename(base, 120, fallback="未命名文档"))
    return NamingResult(base_name=base, issues=issues, needs_review=bool(issues))


def build_output_names(base: str, ext: str) -> dict:
    ext = ext if ext.startswith(".") else "." + ext
    return {
        "md": base + ".md",
        "zip": base + ".zip",
        "original": base + ext,
        "report": "质检报告.md",
        "repairs": "清洗记录.md",
    }


def validate_base_name(base: str, *, code: str, security: int | str,
                       title: str, max_title_len: int = 50) -> list[str]:
    problems: list[str] = []
    parts = base.split("-", 3)
    if len(parts) < 4:
        return ["命名不符合“分类标引号-密级-发布日期-文档名称”格式"]
    if parts[0] != code:
        problems.append(f"文件名分类号 {parts[0]} 与所选类别代码 {code} 不一致")
    if str(security) not in ("1", "2", "3", "4") or parts[1] != str(security):
        problems.append(f"文件名密级 {parts[1]} 与设置密级 {security} 不一致")
    if parts[2] != UNKNOWN and not DATE_RE.match(parts[2]):
        problems.append("文件名日期不是 8 位 YYYYMMDD")
    safe_title = safe_filename(title or "", max_title_len, fallback="")
    if safe_title and parts[3] != safe_title:
        problems.append("文件名中的文档名称与正文标题不一致")
    if len(parts[3]) > max_title_len:
        problems.append(f"文件名中的文档名称超过 {max_title_len} 字符")
    if re.search(r'[\\/:*?"<>|]', base):
        problems.append("文件名含 Windows 非法字符")
    return problems