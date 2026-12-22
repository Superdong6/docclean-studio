"""质检报告与清洗记录（Markdown，可定位行号）。"""

from __future__ import annotations

from .config.defaults import APP_NAME, APP_VERSION, CATEGORY_BY_KEY, SECURITY_LEVELS
from .models import LEVEL_FAIL, LEVEL_PASS, LEVEL_REVIEW, CheckSummary, MetadataBlock
from .utils import now_iso


def _esc(text: str) -> str:
    return (text or "").replace("|", "\\|").replace("\n", " ")


def render_report(*, doc_name: str, source_name: str, category: str, security: int,
                  base_name: str, summary: CheckSummary, metadata: MetadataBlock | None,
                  repairs: list, conversion: dict | None = None,
                  preflight=None, extra_notes: list[str] | None = None) -> str:
    cat = CATEGORY_BY_KEY.get(category)
    out: list[str] = []
    out.append(f"# 质检报告：{doc_name}")
    out.append("")
    out.append(f"- 生成时间：{now_iso()}")
    out.append(f"- 原始文件：{source_name}")
    out.append(f"- 文档类别：{cat.name if cat else category}（{cat.code if cat else ''}）")
    out.append(f"- 密级：{SECURITY_LEVELS.get(security, security)}")
    out.append(f"- 成果命名：{base_name}")
    out.append(f"- 质检结论：**{summary.status}**")
    out.append("")
    out.append("## 结论统计")
    out.append("")
    out.append("| 级别 | 数量 |")
    out.append("| --- | --- |")
    for level in (LEVEL_FAIL, LEVEL_REVIEW):
        out.append(f"| {level} | {summary.counts.get(level, 0)} |")
    out.append("")
    if summary.counts.get(LEVEL_FAIL):
        out.append("> 存在硬错误：需修复后重新质检。")
    elif summary.counts.get(LEVEL_REVIEW):
        out.append("> 未发现硬错误，但存在需人工复核项。")
    else:
        out.append("> 未发现硬错误或待复核项。")
    out.append("")
    out.append("## 检查范围")
    out.append("")
    for item in summary.checked_scope:
        out.append(f"- {item}")
    out.append("")
    if summary.findings:
        out.append("## 问题清单")
        out.append("")
        out.append("| # | 级别 | 检查项 | 位置 | 问题 | 原文片段 | 处理建议 |")
        out.append("| --- | --- | --- | --- | --- | --- | --- |")
        ordered = sorted(summary.findings, key=lambda f: (
            0 if f.level == LEVEL_FAIL else 1, f.line or 0))
        for idx, f in enumerate(ordered, start=1):
            loc = f"第{f.line}行" if f.line else "—"
            out.append(f"| {idx} | {f.level} | {_esc(f.title)} | {loc} | {_esc(f.message)} | "
                       f"{_esc(f.snippet)} | {_esc(f.advice)} |")
        out.append("")
    else:
        out.append("## 问题清单")
        out.append("")
        out.append("未发现问题。")
        out.append("")
    if metadata is not None:
        out.append("## 元数据与证据")
        out.append("")
        out.append("| 字段 | 值 | 原文证据 | 置信度 | 备注 |")
        out.append("| --- | --- | --- | --- | --- |")
        for field in metadata.fields:
            note = []
            if field.machine_translated:
                note.append("机器翻译候选")
            if field.needs_review:
                note.append("待人工确认")
            out.append(f"| {_esc(field.name)} | {_esc(field.value)} | {_esc(field.evidence)} | "
                       f"{field.confidence:.2f} | {_esc('；'.join(note))} |")
        out.append("")
    if repairs:
        out.append("## 清洗修改记录")
        out.append("")
        out.append("| 行 | 操作 | 原文 | 修改后 | 理由 |")
        out.append("| --- | --- | --- | --- | --- |")
        for rep in repairs[:200]:
            out.append(f"| {getattr(rep, 'line', '')} | {_esc(getattr(rep, 'action', ''))} | "
                       f"{_esc(getattr(rep, 'before', ''))} | {_esc(getattr(rep, 'after', ''))} | "
                       f"{_esc(getattr(rep, 'reason', ''))} |")
        if len(repairs) > 200:
            out.append(f"\n> 其余 {len(repairs) - 200} 条见“清洗记录.md”。")
        out.append("")
    if conversion:
        out.append("## 转换信息")
        out.append("")
        out.append(f"- 工具：{conversion.get('tool', '')} {conversion.get('tool_version', '')}")
        out.append(f"- 耗时：{conversion.get('duration_sec', 0)} 秒")
        out.append(f"- 日志：{conversion.get('log_path', '')}")
        if conversion.get("warnings"):
            for w in conversion["warnings"]:
                out.append(f"- 警告：{w}")
        cloud = conversion.get("cloud") or {}
        if cloud:
            out.append("")
            out.append("### MinerU 云端上传清单")
            out.append("")
            out.append(f"- 文件名：{cloud.get('file_name', '')}")
            if cloud.get("size"):
                out.append(f"- 大小：{cloud.get('size')} 字节")
            uploaded = cloud.get("uploaded", "未知")
            if uploaded is True:
                uploaded = "是（已上传）"
            elif uploaded is False:
                uploaded = "否"
            out.append(f"- 上传结果：{uploaded}")
            if cloud.get("batch_id"):
                out.append(f"- 批次号：{cloud.get('batch_id')}")
            if cloud.get("model_version"):
                out.append(f"- 模型：{cloud.get('model_version')}")
            if cloud.get("attempts"):
                out.append(f"- 尝试次数：{cloud.get('attempts')}")
            if cloud.get("fallback"):
                out.append(f"- 失败后回退：{cloud.get('fallback')}")
            if cloud.get("error"):
                out.append(f"- 错误：{cloud.get('error')}")
        out.append("")
    if preflight is not None:
        out.append("## 预检信息")
        out.append("")
        if getattr(preflight, "status_note", ""):
            out.append(f"- 状态：{preflight.status_note}")
        for key, value in (getattr(preflight, "info", {}) or {}).items():
            if isinstance(value, (str, int, float)) and str(value):
                out.append(f"- {key}：{value}")
        out.append("")
    if summary.unverifiable:
        out.append("## 无法自动确认的部分")
        out.append("")
        for item in summary.unverifiable:
            out.append(f"- {item}")
        out.append("")
    if extra_notes:
        out.append("## 备注")
        out.append("")
        for note in extra_notes:
            out.append(f"- {note}")
        out.append("")
    out.append("## 声明")
    out.append("")
    out.append("本报告列出自动检查的范围与结果。程序无法确认 OCR、表格合并、公式语义、"
               "版本有效性与元数据真实性等全部细节，**不声称成果与原文完全一致**；"
               "请依据上表人工复核后再入库。")
    out.append("")
    out.append(f"---\n{APP_NAME} v{APP_VERSION}")
    return "\n".join(out)


def render_repair_log(repairs: list, warnings: list[str]) -> str:
    out = ["# 清洗修改记录", ""]
    out.append("| 行 | 操作 | 原文 | 修改后 | 理由 |")
    out.append("| --- | --- | --- | --- | --- |")
    for rep in repairs:
        out.append(f"| {getattr(rep, 'line', '')} | {_esc(getattr(rep, 'action', ''))} | "
                   f"{_esc(getattr(rep, 'before', ''))} | {_esc(getattr(rep, 'after', ''))} | "
                   f"{_esc(getattr(rep, 'reason', ''))} |")
    out.append("")
    if warnings:
        out.append("## 警告")
        out.append("")
        for w in warnings:
            out.append(f"- {w}")
        out.append("")
    return "\n".join(out)
