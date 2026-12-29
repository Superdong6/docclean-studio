"""无第三方依赖的通用工具函数。"""

from __future__ import annotations

import hashlib
import os
import re
import unicodedata
from datetime import datetime
from pathlib import Path

ILLEGAL_FILENAME_CHARS = '<>:"/\\|?*\x00-\x1f'
_ILLEGAL_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
# Windows 不允许的字符在文件名中改用同义全角字符，避免“1:50 000”被清理成“150 000”。
_FILENAME_TRANSLATE = str.maketrans({
    ":": "：", "?": "？", "*": "＊", '"': "＂",
    "<": "＜", ">": "＞", "|": "｜", "/": "／", "\\": "＼",
})
_SPACE_RE = re.compile(r'[ \t\u00a0\u3000]+')
_MULTI_NL_RE = re.compile(r'\n{3,}')

# 常见 OCR/编码噪点（只在明确命中时提示，不做删除）
MOJIBAKE_PATTERNS = ("锟斤拷", "ï¿½", "Ã¤", "Ã©", "â€", "\ufffd")


def sha256_file(path: str | Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            data = fh.read(chunk)
            if not data:
                break
            h.update(data)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def count_cjk(text: str) -> int:
    """统计汉字数量（不含标点、数字、拉丁字母）。"""

    n = 0
    for ch in text:
        if "\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf":
            n += 1
        elif "\U00020000" <= ch <= "\U0002fa1f":
            n += 1
    return n


def char_len(text: str) -> int:
    """统计正文字符数（忽略空白与 Markdown 标记字符）。"""

    stripped = re.sub(r"[\s*_~#>\-\[\]()|]+", "", text or "")
    return len(stripped)


def visible_len(text: str) -> int:
    return len(re.sub(r"\s+", "", text or ""))


def normalize_spaces(text: str) -> str:
    """统一空格：全角空格/连续空格 -> 单个半角空格，保留换行。"""

    return _SPACE_RE.sub(" ", text or "")


_DOCUMENT_NUMBER_RE = re.compile(
    r"^[\u4e00-\u9fffA-Za-z]{1,24}[〔\[【（(]\s*\d{4}\s*[〕\]】）)]\s*第?\s*\d{1,5}\s*号$")
_RECIPIENT_VERB_RE = re.compile(
    r"(?:应当|必须|负责|根据|按照|依照|依据|如下|下列|要求|加强|做好|落实|开展|组织实施|处理|给予|进行|通知|决定)")


def is_official_document_number(text: str) -> bool:
    """判断一行是否为发文字号（如 湘政办发〔2026〕37号），仅按形态识别。"""
    return bool(_DOCUMENT_NUMBER_RE.fullmatch((text or "").strip()))


def looks_like_recipient_line(text: str) -> bool:
    """判断一行是否像公文的主送机关名单（以冒号结尾、无谓语动词）。

    它属于版式标头，不应当作需概括关键词的正文段落；匹配刻意保守，
    只在短行、含机构用词和列举标点、无动宾/句子标点的情况下成立。
    """
    value = (text or "").strip()
    if not value.endswith(("：", ":")):
        return False
    body = value.rstrip("：: ").strip()
    if not (10 <= len(body) <= 180):
        return False
    if re.search(r"[。；;！？!?]", body) or _RECIPIENT_VERB_RE.search(body):
        return False
    if not re.search(r"(?:各|有关|直属|部门|单位|人民政府|办公厅|办公室|厅|局|委)", body):
        return False
    return bool(re.search(r"[、，,]", body))


def is_document_routing_line(text: str) -> bool:
    """公文发文字号或主送机关行：保留原文，但不是实质正文、不加关键词。"""
    return is_official_document_number(text) or looks_like_recipient_line(text)


_FORM_FIELD_LABEL_RE = re.compile(
    r"^(?:表\s*号|制定机关|批准机关|行政区划代码|批准文号|填报单位|填表单位|"
    r"有效期至|单位负责人|填表人|填报人|报出日期|填表日期|审核人|制表人|批准人|"
    r"填报说明|填表说明)"
    r"\s*(?:[（(][^）)\n]{0,20}[）)])?\s*[:：]"
)
_FORM_DATE_PLACEHOLDER_RE = re.compile(
    r"^(?:20)?\d{0,4}\s*年\s*\d{0,2}\s*月(?:\s*\d{0,2}\s*日)?$"
)
_FORM_BLANK_LINE_RE = re.compile(r"^[_＿]{2,}\s*[^。；;]{0,80}$")


def is_form_field_line(text: str) -> bool:
    """判断单行是否为表格的填写字段（表号、制定机关、填表人等）。

    这类行是表头/表尾的字段标签，不属于需要提取关键词的正文段落；
    只按保守的行形态识别，不因正文中出现“批准文号：”以外的普通词句而误判。
    """
    value = (text or "").strip()
    if not value or "\n" in value or len(value) > 180:
        return False
    if value.endswith(("。", "！", "？", "!", "?")):
        return False
    label_match = _FORM_FIELD_LABEL_RE.match(value)
    if label_match:
        # 同一行若还有第二个字段标签，说明 OCR 把两行标签粘在一起；
        # 让 split_glued_form_fields 负责拆分，这里不把整行当作单个字段。
        rest = value[label_match.end():]
        if any(_FORM_FIELD_LABEL_RE.match(rest[pos:]) for pos in range(1, len(rest))):
            return False
        return True
    compact = re.sub(r"[ \t\u3000]+", " ", value)
    if _FORM_DATE_PLACEHOLDER_RE.fullmatch(compact):
        return True
    plain = value.replace("\\_", "_")
    return bool(_FORM_BLANK_LINE_RE.fullmatch(plain))


def is_form_field_block(text: str) -> bool:
    """整块均由表单字段行组成（允许换行，不允许空白行以外的普通句子）。"""
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return bool(lines) and all(is_form_field_line(line) for line in lines)


def split_glued_form_fields(text: str) -> list[str]:
    """把 OCR 放在同一行的多个表头/表尾字段拆成独立文本行（只改空白）。

    例如“20 年 月 有效期至：2027 年 3 月”。仅当拆分后的每一段都是
    保守的 is_form_field_line 时才拆分；不能确定时原样返回一个元素。
    """
    value = (text or "").strip()
    if not value or "\n" in value:
        return [value] if value else []
    starts: list[int] = []
    for pos in range(1, len(value)):
        if _FORM_FIELD_LABEL_RE.match(value[pos:]):
            starts.append(pos)
    if not starts:
        return [value]
    parts: list[str] = []
    prev = 0
    for pos in starts:
        left = value[prev:pos].strip()
        if left and is_form_field_line(left):
            parts.append(left)
            prev = pos
    tail = value[prev:].strip()
    if parts and tail and is_form_field_line(tail):
        parts.append(tail)
        return parts
    return [value]


def normalize_fullwidth(text: str) -> str:
    """全角字母/数字转半角；中文标点与全角标点保持原样。"""

    out = []
    for ch in text or "":
        code = ord(ch)
        if 0xFF01 <= code <= 0xFF5E and ch not in "，。；：？！（）【】《》“”‘’、":
            out.append(chr(code - 0xFEE0))
        else:
            out.append(ch)
    return "".join(out)


def collapse_blank_lines(markdown: str, max_blank: int = 1) -> str:
    pattern = re.compile(r"\n{" + str(max_blank + 2) + r",}")
    return pattern.sub("\n" * (max_blank + 1), markdown or "")


def split_sentences(text: str) -> list[str]:
    """按句末标点切分，保留标点；不会在句中截断。"""

    text = text or ""
    parts = re.split(r"(?<=[。！？；!?;])(?![”’）)】」』])", text)
    return [p for p in (x.strip() for x in parts) if p]


def sentences_with_offsets(text: str) -> list[tuple[str, int, int]]:
    result = []
    pos = 0
    for sent in split_sentences(text):
        idx = text.find(sent, pos)
        if idx < 0:
            idx = pos
        result.append((sent, idx, idx + len(sent)))
        pos = idx + len(sent)
    return result


def safe_filename(name: str, max_len: int = 80, fallback: str = "未命名") -> str:
    """清理 Windows 文件名非法字符并限制长度（按字符计）。"""

    name = unicodedata.normalize("NFC", name or "").strip()
    name = name.translate(_FILENAME_TRANSLATE)
    name = _ILLEGAL_RE.sub("", name)
    name = re.sub(r"[\s\u3000]+", " ", name).strip(" .")
    if not name:
        name = fallback
    if len(name) > max_len:
        name = name[:max_len].rstrip(" .-_")
    return name or fallback


def is_windows_reserved(name: str) -> bool:
    stem = name.split(".")[0].strip().upper()
    return stem in {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }


def ensure_windows_safe(name: str) -> str:
    if is_windows_reserved(name):
        return "_" + name
    return name


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def human_size(num: int) -> str:
    size = float(num)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"


SECRET_PATTERNS = [
    re.compile(r"(sk-[A-Za-z0-9_\-]{16,})"),
    re.compile(r"(?i)(api[_-]?key|token|secret|password|passwd|pwd)\s*[=:]\s*[^\s,;]{6,}"),
    re.compile(r"(?i)authorization:\s*bearer\s+[^\s]+"),
]


def redact_secrets(text: str) -> str:
    """把疑似密钥/口令替换成 ***（日志、报告、异常信息统一走这里）。"""

    if not text:
        return text
    out = text
    for pat in SECRET_PATTERNS:
        out = pat.sub("***", out)
    return out


def contains_secret(text: str) -> bool:
    return any(p.search(text or "") for p in SECRET_PATTERNS)


def read_text_best_effort(path: str | Path) -> tuple[str, str]:
    """按 UTF-8/GB18030/UTF-16 顺序尝试解码。返回 (文本, 编码)。"""

    data = Path(path).read_bytes()
    for enc in ("utf-8-sig", "utf-8", "gb18030", "utf-16"):
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace"), "utf-8(replace)"


def looks_binary(path: str | Path, sniff: int = 4096) -> bool:
    with open(path, "rb") as fh:
        chunk = fh.read(sniff)
    return b"\x00" in chunk


def dedupe_preserve_order(items):
    seen = set()
    out = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        out.append(item)
    return out


def relative_posix(path: str | Path, start: str | Path) -> str:
    return os.path.relpath(str(path), str(start)).replace(os.sep, "/")


def truncate_middle(text: str, limit: int = 60) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    head = (limit - 3) // 2
    return text[:head] + "..." + text[-(limit - 3 - head):]
