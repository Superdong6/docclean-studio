"""TXT -> Markdown：按空行/编号识别段落，保留原顺序。"""

from __future__ import annotations

import re
from pathlib import Path

from ..models import ConversionOutput
from ..utils import normalize_fullwidth, normalize_spaces, read_text_best_effort

CHAPTER_RE = re.compile(r"^(第[一二三四五六七八九十百千0-9]+[章节编部分篇])\s*(.*)$")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.+)$")


class TxtParser:
    def __init__(self, doc_name: str = ""):
        self.doc_name = doc_name

    def parse(self, path: str | Path) -> ConversionOutput:
        text, encoding = read_text_best_effort(path)
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        warnings: list[str] = []
        if encoding.startswith("utf-8(replace)"):
            warnings.append("文件不是有效 UTF-8/GB18030，已用替换字符解码，请检查乱码")
        lines = text.split("\n")
        out: list[str] = []
        block: list[str] = []

        def flush() -> None:
            if not block:
                return
            joined = normalize_spaces(normalize_fullwidth("".join(block))).strip()
            if joined:
                out.append(joined)
                out.append("")
            block.clear()

        for raw in lines:
            line = raw.rstrip()
            if not line.strip():
                flush()
                continue
            if HEADING_RE.match(line):
                flush()
                out.append(line.strip())
                out.append("")
                continue
            m = CHAPTER_RE.match(line.strip())
            if m:
                flush()
                out.append("## " + line.strip())
                out.append("")
                continue
            block.append(line.strip())
        flush()
        markdown = re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip() + "\n"
        return ConversionOutput(markdown=markdown, tool="txt-local", tool_version="",
                                warnings=warnings, artifacts=[str(path)])
