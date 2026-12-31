"""文档类别识别（规则优先，模型辅助）。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..config.defaults import CATEGORY_BY_KEY, CLASSIFY_RULES

STANDARD_NO_RE = re.compile(
    r"\b(?:GB(?:/T)?|DB\d*(?:/T)?|CH(?:/T)?|JGJ|CJJ|SL|HJ|NY|LY|QX|DZ|TD|GBZ)\s*\d{2,6}"
    r"(?:[.\-]\d{1,4})*\s*[-—]\s*\d{2,4}\b")
LAW_TITLE_RE = re.compile(r"(中华人民共和国[^，。；\n]{1,30}法(?:典)?)")
LAW_BODY_RE = re.compile(r"(第[一二三四五六七八九十百]+条|本法自|依照本法|本法所称)")
POLICY_RE = re.compile(r"(关于印发|的通知|的实施意见|贯彻落实|现将.{0,12}印发给你们)")
POLICY_TITLE_RE = re.compile(r"(?:调查制度|统计制度|管理制度|工作制度|实施办法|实施细则)\s*$")
STD_BODY_RE = re.compile(r"(本文件规定了|本标准规定了|本规范规定了|规范性引用文件|术语和定义)")


@dataclass
class Classification:
    key: str
    name: str
    confidence: float
    scores: dict[str, float] = field(default_factory=dict)
    evidence: list[str] = field(default_factory=list)
    needs_review: bool = False

    def to_dict(self) -> dict:
        return {"key": self.key, "name": self.name, "confidence": self.confidence,
                "scores": self.scores, "evidence": self.evidence,
                "needs_review": self.needs_review}


def _title_of(markdown: str) -> str:
    for line in (markdown or "").split("\n")[:40]:
        m = re.match(r"^#\s+(.+)$", line.strip())
        if m:
            return m.group(1).strip()
    for line in (markdown or "").split("\n")[:20]:
        if line.strip():
            return line.strip()[:120]
    return ""


def classify_document(markdown: str, original_name: str = "",
                      hint: str = "") -> Classification:
    """规则打分；证据不足时返回 needs_review=True，由界面确认。"""

    text = (markdown or "")[:8000]
    title = _title_of(markdown) or original_name
    head = f"{title}\n{text[:3000]}"
    scores: dict[str, float] = {}
    evidence: list[str] = []

    if STANDARD_NO_RE.search(head):
        scores["standard"] = scores.get("standard", 0) + 9
        evidence.append("标题/正文出现标准编号")
    if STD_BODY_RE.search(text):
        scores["standard"] = scores.get("standard", 0) + 4
    if LAW_TITLE_RE.search(title):
        scores["law"] = scores.get("law", 0) + 6
        evidence.append("标题为“中华人民共和国…法”")
    if LAW_BODY_RE.search(text):
        scores["law"] = scores.get("law", 0) + 4
        evidence.append("正文出现“第X条/本法”等立法用语")
    if POLICY_RE.search(head):
        scores["policy"] = scores.get("policy", 0) + 4
        evidence.append("出现“关于印发/通知”等公文用语")
    if POLICY_TITLE_RE.search(title):
        # “统计调查制度/实施办法”等是方针政策类制度文件；正文引用《统计法》
        # 不等于文件本身是法律法规。标题后缀是最强的本地证据。
        scores["policy"] = scores.get("policy", 0) + 14
        evidence.append("标题为制度/办法类政策文件")

    for key, weight, hints in CLASSIFY_RULES:
        for word in hints:
            if word in head:
                scores[key] = scores.get(key, 0) + weight
                if len(evidence) < 6:
                    evidence.append(f"命中“{word}”")
                break

    if hint and hint in CATEGORY_BY_KEY:
        scores[hint] = scores.get(hint, 0) + 12

    if not scores:
        return Classification("popular_science", "科普宣传", 0.2, {},
                              ["未命中明确规则"], needs_review=True)

    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    best_key, best_score = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0
    total = sum(scores.values()) or 1
    confidence = min(0.98, 0.45 + 0.5 * (best_score / total))
    if best_score - second < 2 and second > 0:
        confidence = min(confidence, 0.55)
    cat = CATEGORY_BY_KEY.get(best_key)
    name = cat.name if cat else best_key
    return Classification(best_key, name, round(confidence, 2), scores,
                          evidence[:8], needs_review=confidence < 0.6)
