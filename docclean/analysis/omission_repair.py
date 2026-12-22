"""源文档核对后的极小 OCR 漏字补回（仅 .docx，且要求高度接近的逐字对齐）。

MinerU 云端 OCR 偶尔会漏掉一两个原文汉字/标点。本模块只在以下条件全部满足时，
把原始 DOCX 中同一第X条已有文字补回清洗后的 Markdown：
  * 原始 DOCX 与清洗文本条号能一一对应；
  * 去空白后的整条文本高度相似（>=0.97）；
  * 仅存在原文有而成果无的小片段（不得有替换/新增），总量 <=6 字符；
  * 缺失片段的前后文在清洗 Markdown 中唯一匹配。
它不会引入原文没有的文字，也不会改动条号/结构；每处都作为清洗记录留痕。
PDF 不适用（没有同一份可逐字核对的文本层）。
"""

from __future__ import annotations

import difflib
import re
from pathlib import Path

from .sourcecheck import (_final_clauses, _missing_sentences, _source_clauses,
                          _source_doc, _split_group)

MAX_MISSING_CHARS = 6
MIN_SIMILARITY = 0.97
CONTEXT_CHARS = 12


def restore_small_ocr_omissions(markdown: str, source_path: str | Path) -> dict:
    """尽量从同级原始 DOCX 补回极少量漏字。返回 {markdown, repairs, restored_chars, skipped}。

    repairs 为与 Cleaner.Repair.to_dict() 同形 dict。只在文本唯一锚定成功时修改；
    任何风险情况都保留原文并计入 skipped，交由独立原件核对报告披露。
    """
    result = {"markdown": markdown, "repairs": [], "restored_chars": 0, "skipped": 0}
    path = Path(source_path)
    if path.suffix.lower() != ".docx" or not path.exists():
        return result
    try:
        doc = _source_doc(path)
        if doc.kind != "docx":
            return result
        src_clauses = _source_clauses(doc)
        fin_clauses = _final_clauses(markdown)
        if not src_clauses or not fin_clauses:
            return result
        flat_chars: list[str] = []
        flat_orig: list[int] = []
        for pos, ch in enumerate(markdown):
            if not ch.isspace():
                flat_chars.append(ch)
                flat_orig.append(pos)
        flat = "".join(flat_chars)
        # local insertions: [original md index, text, missing chunk, source clause key]
        insertions: list[tuple[int, str, str, str]] = []
        for key, src in src_clauses.items():
            fin = fin_clauses.get(key)
            if not fin:
                continue
            source_text = _split_group(src["parts"])
            target_text = _split_group(fin["parts"])
            if not _missing_sentences(source_text, target_text):
                continue
            source_flat = re.sub(r"\s+", "", source_text)
            target_flat = re.sub(r"\s+", "", target_text)
            if len(target_flat) < 20:
                result["skipped"] += 1
                continue
            sm = difflib.SequenceMatcher(None, source_flat, target_flat, autojunk=False)
            if sm.ratio() < MIN_SIMILARITY:
                result["skipped"] += 1
                continue
            ops = sm.get_opcodes()
            deletions = [op for op in ops if op[0] == "delete"]
            non_equal = [op for op in ops if op[0] != "equal"]
            missing_total = sum(op[2] - op[1] for op in deletions)
            if (not deletions or len(deletions) != len(non_equal)
                    or missing_total > MAX_MISSING_CHARS):
                result["skipped"] += 1
                continue
            clause_positions: list[tuple[int, str]] = []
            safe = True
            for _tag, i1, i2, j1, j2 in deletions:
                chunk = source_flat[i1:i2]
                if not chunk or len(chunk) > 4:
                    safe = False
                    break
                a = max(0, j1 - CONTEXT_CHARS)
                b = min(len(target_flat), j2 + CONTEXT_CHARS)
                ctx = target_flat[a:b]
                if len(ctx) < 8:
                    safe = False
                    break
                hits = [m.start() for m in re.finditer(re.escape(ctx), flat)]
                if len(hits) != 1:
                    safe = False
                    break
                gpos = hits[0] + (j1 - a)
                clause_positions.append((flat_orig[gpos], chunk))
            if not safe or not clause_positions:
                result["skipped"] += 1
                continue
            for orig_pos, chunk in clause_positions:
                insertions.append((orig_pos, chunk, chunk, key))
        if not insertions:
            return result
        out = markdown
        # Remove duplicate positions defensively; applying right-to-left keeps all anchors valid.
        seen: set[int] = set()
        for orig_pos, chunk, missing, key in sorted(insertions, key=lambda x: x[0], reverse=True):
            if orig_pos in seen:
                result["skipped"] += 1
                continue
            seen.add(orig_pos)
            line_no = out.count("\n", 0, orig_pos) + 1
            window = out[max(0, orig_pos - 28):orig_pos + 28]
            split_at = orig_pos - max(0, orig_pos - 28)
            before = window
            after = window[:split_at] + chunk + window[split_at:]
            out = out[:orig_pos] + chunk + out[orig_pos:]
            result["repairs"].append({
                "line": line_no,
                "action": "按原始 DOCX 补回 OCR 漏字",
                "before": before,
                "after": after,
                "reason": (f"云端 OCR 在{key}中漏识别「{missing}」；逐字对齐原始 DOCX 的"
                           f"同条原文后仅补回该原文已有字符，未改写其它文字，仍需人工对照原件确认。"),
            })
            result["restored_chars"] += len(chunk)
        result["markdown"] = out
        return result
    except Exception as exc:  # 可选增强不得中断主流程；核对器仍会提示漏段
        result["skipped"] += 1
        result["error"] = str(exc)
        return result
