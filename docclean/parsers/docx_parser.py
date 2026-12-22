"""DOCX -> Markdown：保留标题层级、列表、原生表格、公式与图片。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from ..errors import DocumentOpenError
from ..models import ConversionOutput, ImageAsset
from ..utils import safe_filename
from docx.oxml.ns import qn


@dataclass
class ParsedDoc:
    markdown: str
    images: list[ImageAsset] = field(default_factory=list)
    title: str = ""
    warnings: list[str] = field(default_factory=list)


class DocxParser:
    """基于 python-docx 的本地解析；不依赖 MinerU。"""

    def __init__(self, image_dir: str | Path, doc_name: str):
        self.image_dir = Path(image_dir)
        self.doc_name = doc_name or "文档"

    # -- 段落样式判定 --
    @staticmethod
    def heading_level(paragraph) -> int:
        style = (paragraph.style.name or "") if paragraph.style is not None else ""
        m = re.match(r"(?i)^heading\s*(\d+)", style.strip())
        if m:
            return max(1, min(6, int(m.group(1))))
        m = re.match(r"^标题\s*(\d+)", style.strip())
        if m:
            return max(1, min(6, int(m.group(1))))
        if style.strip().lower() == "title":
            return 1
        # 手动编号 + 加粗短段落，按二级标题猜测（不改变正文编号）
        text = paragraph.text.strip()
        if paragraph.runs and all(r.bold for r in paragraph.runs if r.text.strip()):
            if re.match(r"^(第[一二三四五六七八九十百]+[章节]|[一二三四五六七八九十]+、|\d+(\.\d+){0,4})\s*\S", text) \
                    and len(text) <= 60:
                return 2
        return 0

    def _save_image(self, blob, ext: str, index: int, caption: str = "") -> ImageAsset:
        self.image_dir.mkdir(parents=True, exist_ok=True)
        ext = (ext or "png").lower().lstrip(".")
        if ext == "jpeg":
            ext = "jpg"
        figure_no = ""
        m = re.search(r"图\s*[0-9０-９]+(?:[-.．][0-9０-９]+)*", caption or "")
        if m:
            figure_no = m.group(0).replace(" ", "-")
        stem = f"{self.doc_name}-{figure_no}" if figure_no else f"{self.doc_name}-图{index}"
        filename = safe_filename(stem, 60) + "." + ext
        target = self.image_dir / filename
        target.write_bytes(blob)
        return ImageAsset(source=f"document-image-{index}", stored=str(target),
                          relative=f"images/{filename}", caption=caption, kind="figure")

    def parse(self, path: str | Path) -> ConversionOutput:
        try:
            import docx
            from docx.table import Table
            from docx.text.paragraph import Paragraph
        except Exception as exc:  # pragma: no cover - 环境缺少依赖
            raise DocumentOpenError("缺少 python-docx，无法解析 Word 文档") from exc
        try:
            document = docx.Document(str(path))
        except Exception as exc:
            raise DocumentOpenError(f"DOCX 打开失败：{exc}") from exc

        body = document.element.body
        out: list[str] = []
        images: list[ImageAsset] = []
        warnings: list[str] = []
        image_index = 0
        title = ""

        # 图片关系映射：rId -> part
        rels = getattr(document.part, "rels", {})
        parts_by_rid = {}
        for rid, rel in rels.items():
            try:
                parts_by_rid[rid] = rel.target_part
            except Exception:
                continue

        for child in body.iterchildren():
            tag = child.tag.split("}")[-1]
            if tag == "p":
                para = Paragraph(child, document)
                text = para.text.strip()
                level = self.heading_level(para)
                # 提取段内图片
                blips = child.findall(".//{http://schemas.openxmlformats.org/drawingml/2006/main}blip")
                for blip in blips:
                    rid = blip.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed")
                    part = parts_by_rid.get(rid)
                    if part is None:
                        continue
                    try:
                        blob = part.blob
                    except Exception:
                        continue
                    ext = getattr(part, "partname", ".png")
                    ext = str(ext).rsplit(".", 1)[-1] if "." in str(ext) else "png"
                    image_index += 1
                    asset = self._save_image(blob, ext, image_index, caption=text)
                    images.append(asset)
                    out.append("")
                    out.append("")
                    out.append(f"![{asset.caption or f'图{image_index}'}]({asset.relative})")
                    out.append("")
                if not text:
                    continue
                if level:
                    if not title:
                        title = text
                    out.append("#" * level + " " + text)
                    out.append("")
                else:
                    style = (para.style.name or "").lower() if para.style is not None else ""
                    if "list" in style or para._p.pPr is not None and para._p.pPr.numPr is not None:
                        out.append("- " + text)
                    else:
                        out.append(text)
                    out.append("")
            elif tag == "tbl":
                table = Table(child, document)
                caption = self._take_caption(out)
                html_table, table_warnings = self.table_to_html(table, image_saver=self,
                                                                caption=caption)
                warnings.extend(table_warnings)
                out.append("")
                out.append(html_table)
                out.append("")
        markdown = "\n".join(out)
        markdown = re.sub(r"\n{3,}", "\n\n", markdown).strip() + "\n"
        return ConversionOutput(markdown=markdown, images=images, tool="python-docx",
                                tool_version=_docx_version(), warnings=warnings,
                                artifacts=[str(path)])

    @staticmethod
    def _take_caption(out: list[str]) -> str:
        """若表格前一行是“表1 ……”表名，作为 caption 使用。"""

        if not out:
            return ""
        # 表名与表格之间可能隔着空段落，向前跳过空白后再判断。
        idx = len(out) - 1
        while idx >= 0 and not out[idx].strip():
            idx -= 1
        if idx < 0:
            return ""
        last = out[idx].strip()
        if re.match(r"^表\s*[0-9０-９]+(?:[-.．][0-9０-９]+)*\s*\S", last) and len(last) <= 80:
            del out[idx:]
            while out and not out[-1].strip():
                out.pop()
            return last
        return ""

    def table_to_html(self, table, image_saver=None,
                      caption: str = "") -> tuple[str, list[str]]:
        from html import escape

        warnings: list[str] = []
        tbl = table._tbl
        trs = tbl.findall(qn("w:tr"))
        pending: dict[int, dict] = {}
        grid: list[list[dict]] = []

        for tr in trs:
            row: list[dict] = []
            col = 0
            for tc in tr.findall(qn("w:tc")):
                span = 1
                tc_pr = tc.find(qn("w:tcPr"))
                vmerge = None
                if tc_pr is not None:
                    grid_span = tc_pr.find(qn("w:gridSpan"))
                    if grid_span is not None:
                        try:
                            span = max(1, int(grid_span.get(qn("w:val")) or 1))
                        except ValueError:
                            span = 1
                    vmerge = tc_pr.find(qn("w:vMerge"))
                text = "".join(node.text or "" for node in tc.iter(qn("w:t"))).strip()
                vm_val = None
                if vmerge is not None:
                    vm_val = vmerge.get(qn("w:val")) or "continue"
                if vm_val == "continue" and col in pending:
                    pending[col]["rowspan"] = int(pending[col].get("rowspan", 1)) + 1
                    col += span
                    continue
                cell = {"text": text, "colspan": span, "rowspan": 1}
                row.append(cell)
                if vm_val == "restart":
                    for c in range(col, col + span):
                        pending[c] = cell
                else:
                    for c in range(col, col + span):
                        pending.pop(c, None)
                col += span
            grid.append(row)

        # 若表格首行首格本身是表名，提升为 caption
        if not caption and grid and grid[0]:
            first = grid[0][0]["text"]
            if first.startswith("表") and len(first) <= 80:
                caption = first
                grid = grid[1:]

        parts = ["<table>"]
        if caption:
            parts.append(f"  <caption>{escape(caption)}</caption>")
        body_start = 0
        if grid:
            parts.append("  <thead>")
            parts.append("    <tr>")
            for cell in grid[0]:
                attrs = ""
                if cell["colspan"] > 1:
                    attrs += f' colspan="{cell["colspan"]}"'
                if cell["rowspan"] > 1:
                    attrs += f' rowspan="{cell["rowspan"]}"'
                parts.append(f"      <th{attrs}>{escape(cell['text']) or '&nbsp;'}</th>")
            parts.append("    </tr>")
            parts.append("  </thead>")
            body_start = 1
        parts.append("  <tbody>")
        for row in grid[body_start:]:
            parts.append("    <tr>")
            for cell in row:
                attrs = ""
                if cell["colspan"] > 1:
                    attrs += f' colspan="{cell["colspan"]}"'
                if cell["rowspan"] > 1:
                    attrs += f' rowspan="{cell["rowspan"]}"'
                parts.append(f"      <td{attrs}>{escape(cell['text']) or '&nbsp;'}</td>")
            parts.append("    </tr>")
        parts.append("  </tbody>")
        parts.append("</table>")
        if not caption:
            warnings.append("表格未识别到表名，请在表前补“表X 名称”，或人工核对")
        return "\n".join(parts), warnings


def _docx_version() -> str:
    try:
        import docx
        return getattr(docx, "__version__", "")
    except Exception:
        return ""