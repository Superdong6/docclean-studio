"""把清洗后的 Markdown 渲染成 QTextBrowser 可显示的 HTML。

为什么不用 Qt 的 setMarkdown：它不解析 Markdown 中的原始 HTML 表格，
而本项目的表格清洗结果正是 <table>…</table>；图片也需要在 setHtml 前
设置 baseUrl 才能解析相对路径。这里用纯 Python 做一个够用的渲染器，
不引入新依赖，也不依赖 QWebEngine。
"""

from __future__ import annotations

import base64
import html
import io
import re
import warnings
from functools import lru_cache

META_RE = re.compile(r"^([^：:#<>!|*]{1,24})[：:]\s*(.*)$")
HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
UL_RE = re.compile(r"^\s*[-*+]\s+(.*)$")
OL_RE = re.compile(r"^\s*(\d+)[.)]\s+(.*)$")
IMAGE_RE = re.compile(r"^!\[([^\]]*)\]\(([^)\n]+)\)\s*$")
FENCE_RE = re.compile(r"^\s*" + chr(96) * 3)
HR_RE = re.compile(r"^\s*(?:-{3,}|\*{3,}|_{3,})\s*$")
PIPE_SEP_RE = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")
DISPLAY_MATH_RE = re.compile(r"^\s*\$\$(.*?)\$\$\s*$")
INLINE_MATH_RE = re.compile(r"(?<!\\)\$(?!\$)(.+?)(?<!\\)\$")
CODE_RE = re.compile(chr(96) + r"([^" + chr(96) + r"]+)" + chr(96))
LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)\n]+)\)")
INLINE_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\n]+)\)")
BOLD_RE = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
ITALIC_RE = re.compile(r"(?<!\*)\*([^*\n]+?)\*(?!\*)")
STRIKE_RE = re.compile(r"~~(.+?)~~")
TOC_LEADER_RE = re.compile(r"(?:…{2,}|\.{2,}|·{2,})\s*[0-9IVXLCivxlcIVXLCDM]+\s*$")

HTML_BLOCK_TAGS = ("table", "figure", "div", "section", "p", "ul", "ol",
                   "blockquote", "details", "hr", "img", "pre")

GREEK = {
    "alpha": "α", "beta": "β", "gamma": "γ", "Gamma": "Γ", "delta": "δ",
    "Delta": "Δ", "epsilon": "ε", "varepsilon": "ε", "zeta": "ζ",
    "eta": "η", "theta": "θ", "Theta": "Θ", "iota": "ι", "kappa": "κ",
    "lambda": "λ", "Lambda": "Λ", "mu": "μ", "nu": "ν", "xi": "ξ",
    "Xi": "Ξ", "pi": "π", "Pi": "Π", "rho": "ρ", "sigma": "σ",
    "Sigma": "Σ", "tau": "τ", "upsilon": "υ", "phi": "φ", "varphi": "φ",
    "Phi": "Φ", "chi": "χ", "psi": "ψ", "Psi": "Ψ", "omega": "ω",
    "Omega": "Ω",
}
SYMBOLS = {
    "times": "×", "cdot": "·", "div": "÷", "pm": "±", "mp": "∓",
    "leq": "≤", "le": "≤", "geq": "≥", "ge": "≥", "neq": "≠", "ne": "≠",
    "approx": "≈", "equiv": "≡", "infty": "∞", "sum": "∑", "prod": "∏",
    "int": "∫", "partial": "∂", "nabla": "∇", "angle": "∠", "degree": "°",
    "circ": "°", "sim": "∼", "propto": "∝", "in": "∈", "notin": "∉",
    "subset": "⊂", "supset": "⊃", "cup": "∪", "cap": "∩", "forall": "∀",
    "exists": "∃", "rightarrow": "→", "to": "→", "leftarrow": "←",
    "Rightarrow": "⇒", "Leftarrow": "⇐", "leftrightarrow": "↔",
    "Leftrightarrow": "⇔", "ldots": "…", "cdots": "⋯", "dots": "…",
    "percent": "%", "percnt": "%", "prime": "′", "mid": "|",
}
SPACES = {"quad": " ", "qquad": " ", "enspace": " ", "thinspace": " "}


def _is_cjk(ch: str) -> bool:
    return bool(ch) and ("\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf")


def _join_sep(left: str, right: str) -> str:
    if not left or not right:
        return ""
    if left[-1] in "，。；：、！？）》”’" or right[0] in "，。；：、！？）》”’":
        return ""
    if _is_cjk(left[-1]) or _is_cjk(right[0]):
        return ""
    return " "


def _latex_to_html(tex: str) -> str:
    """把常见 LaTeX 转成 QTextBrowser 能显示的 HTML/Unicode。

    这是“可读的简化预览”，不是完整 TeX 排版：上下标、希腊字母、常用
    运算符、frac/sqrt/overline 足够覆盖本项目文档；未知命令保留命令名，
    不会显示成裸 $...$。
    """
    s = html.escape((tex or "").strip(), quote=False)
    s = s.replace("&amp;", " ")  # 公式里的 & 是对齐符，不是 HTML 实体
    s = s.replace("\\\\", "<br>")
    s = re.sub(r"\\begin\{[^{}]*\}(?:\{[^{}]*\})?", "", s)
    s = re.sub(r"\\end\{[^{}]*\}", "", s)

    wrapper_re = re.compile(
        r"\\(mathrm|mathbf|mathit|mathsf|mathtt|operatorname|text|textbf|textit)"
        r"\s*\{([^{}]*)\}")
    for _ in range(4):
        def wrap(m):
            name, inner = m.group(1), m.group(2)
            if name in ("mathbf", "textbf"):
                return "<b>" + inner + "</b>"
            if name in ("mathit", "textit"):
                return "<i>" + inner + "</i>"
            return inner
        new = wrapper_re.sub(wrap, s)
        if new == s:
            break
        s = new

    frac_re = re.compile(r"\\frac\s*\{([^{}]*)\}\s*\{([^{}]*)\}")
    for _ in range(5):
        new = frac_re.sub(lambda m: f"({m.group(1)})/({m.group(2)})", s)
        if new == s:
            break
        s = new
    s = re.sub(r"\\sqrt\s*\{([^{}]*)\}", lambda m: "√(" + m.group(1) + ")", s)
    s = re.sub(r"\\overline\s*\{([^{}]*)\}",
               lambda m: '<span style="text-decoration:overline">' + m.group(1) + "</span>", s)
    s = re.sub(r"\\underline\s*\{([^{}]*)\}",
               lambda m: '<span style="text-decoration:underline">' + m.group(1) + "</span>", s)
    s = re.sub(r"\\(?:left|right|bigl|bigr|Bigl|Bigr|big|Big|bigg|Bigg)\s*[.()\[\]|]?", "", s)
    s = s.replace("\\%", "%").replace("\\_", "_").replace("\\{", "{").replace("\\}", "}")
    s = s.replace("\\&", "&amp;").replace("\\#", "#").replace("\\$", "$")
    s = s.replace("\\ ", " ").replace("~", " ")

    def command(m: re.Match) -> str:
        name = m.group(1)
        if name in GREEK:
            return GREEK[name]
        if name in SYMBOLS:
            return SYMBOLS[name]
        if name in SPACES:
            return SPACES[name]
        if name in ("limits", "nolimits", "displaystyle", "textstyle"):
            return ""
        return name

    s = re.sub(r"\\([A-Za-z]+)", command, s)
    s = re.sub(r"\\[,;:!]", " ", s)

    def sub(m: re.Match) -> str:
        return "<sub>" + m.group(1) + "</sub>"

    def sup(m: re.Match) -> str:
        return "<sup>" + m.group(1) + "</sup>"

    s = re.sub(r"_\{([^{}]*)\}", sub, s)
    s = re.sub(r"\^\{([^{}]*)\}", sup, s)
    s = re.sub(r"_([A-Za-z0-9+\-])", lambda m: "<sub>" + m.group(1) + "</sub>", s)
    s = re.sub(r"\^([A-Za-z0-9+\-])", lambda m: "<sup>" + m.group(1) + "</sup>", s)
    s = s.replace("{", "").replace("}", "")
    s = re.sub(r"[ \t]+", " ", s).strip()
    return s


@lru_cache(maxsize=512)
def _math_image(tex: str) -> tuple[str, int, int] | None:
    """用 Matplotlib 的离线 mathtext 排版公式，返回可在 QTextBrowser 显示的 PNG。"""
    source = (tex or "").strip()
    if not source or len(source) > 5000:
        return None
    # DejaVu 数学字体没有中文字形；含中文/藏文的公式保留可读的 HTML 回退。
    if re.search(r"[\u3400-\u9fff\u0f00-\u0fff]", source):
        return None
    try:
        from matplotlib.font_manager import FontProperties
        from matplotlib.mathtext import math_to_image
        from PIL import Image

        buffer = io.BytesIO()
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            # math_to_image 要求用美元符包裹 mathtext，否则会按字面输出反斜杠命令。
            math_to_image("$" + source + "$", buffer, dpi=220, format="png",
                          prop=FontProperties(size=16), color="#172033")
        buffer.seek(0)
        with Image.open(buffer) as im:
            width_px, height_px = im.size
        # 220dpi 栅格缩回 96dpi CSS 像素，保持 12pt 字号与矢量公式相同的观感。
        width = max(1, round(width_px * 96 / 220))
        height = max(1, round(height_px * 96 / 220))
        uri = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
        return uri, width, height
    except Exception:
        return None


def _formula(tex: str, display: bool = False) -> str:
    image = _math_image(tex)
    if image is not None:
        uri, width, height = image
        tag = ('<img class="math-img" alt="' + html.escape(tex.strip(), quote=True)
               + '" src="' + uri + '" width="' + str(width) + '" height="' + str(height)
               + '" />')
        if display:
            return '<div class="math-block">' + tag + "</div>"
        return '<span class="math">' + tag + "</span>"
    inner = _latex_to_html(tex)
    if display:
        return '<div class="math-block">' + inner + "</div>"
    return '<span class="math">' + inner + "</span>"


def _inline(text: str, *, protect_form_blanks: bool = False) -> str:
    text = text or ""
    placeholders: dict[str, str] = {}

    def keep(value: str) -> str:
        key = f"\x00PH{len(placeholders)}\x00"
        placeholders[key] = value
        return key

    def code(m: re.Match) -> str:
        return keep("<code>" + html.escape(m.group(1), quote=False) + "</code>")

    text = CODE_RE.sub(code, text)
    text = re.sub(r"\$\$(.+?)\$\$", lambda m: keep(_formula(m.group(1), True)), text,
                  flags=re.S)
    text = INLINE_MATH_RE.sub(lambda m: keep(_formula(m.group(1), False)), text)
    # GFM form-layout cells use <br> for visual lines inside one cell.  Preserve
    # these real line breaks through escaping; all other angle brackets remain
    # escaped as text.
    text = re.sub(r"<br\s*/?>", lambda m: keep("<br>"), text, flags=re.I)
    text = html.escape(text, quote=False)
    if protect_form_blanks:
        # In a blank-header GFM form layout, runs of underscores are fill lines
        # (_____省), not Markdown __bold__. Keep their literal text in ordinary
        # documents/tables so real emphasis continues to render.
        text = re.sub(r"_{2,}", lambda m: keep(m.group(0)), text)

    def image(m: re.Match) -> str:
        alt = m.group(1)
        src = m.group(2).strip().replace(" ", "%20")
        return ('<img src="' + html.escape(src, quote=True) + '" alt="'
                + html.escape(alt, quote=True) + '" style="max-width:100%;" />')

    text = INLINE_IMAGE_RE.sub(image, text)

    def link(m: re.Match) -> str:
        label, url = m.group(1), m.group(2)
        return ('<a href="' + html.escape(url, quote=True) + '">' + label + "</a>")

    text = LINK_RE.sub(link, text)
    text = BOLD_RE.sub(lambda m: "<strong>" + (m.group(1) or m.group(2)) + "</strong>", text)
    text = ITALIC_RE.sub(lambda m: "<em>" + m.group(1) + "</em>", text)
    text = STRIKE_RE.sub(lambda m: "<del>" + m.group(1) + "</del>", text)
    for key, value in placeholders.items():
        text = text.replace(key, value)
    return text


def _math_in_html(raw: str) -> str:
    parts = re.split(r"(<[^>]+>)", raw)
    for idx, part in enumerate(parts):
        if part.startswith("<") and part.endswith(">"):
            continue
        part = re.sub(r"\$\$(.+?)\$\$",
                      lambda m: _formula(m.group(1), True), part, flags=re.S)
        parts[idx] = INLINE_MATH_RE.sub(lambda m: _formula(m.group(1), False), part)
    return "".join(parts)


def _meta_table(rows: list[tuple[str, str]]) -> str:
    out = ['<table class="meta">']
    for name, value in rows:
        out.append("<tr><th>" + html.escape(name) + "</th><td>"
                   + _inline(value) + "</td></tr>")
    out.append("</table>")
    return "\n".join(out)


def _figure(alt: str, src: str) -> str:
    src = src.strip().replace(" ", "%20")
    cap = ('<div class="caption">' + _inline(alt) + "</div>") if alt else ""
    return ('<div class="figure"><img src="' + html.escape(src, quote=True)
            + '" alt="' + html.escape(alt, quote=True)
            + '" style="max-width:100%;" />' + cap + "</div>")


def _is_html_block(text: str) -> bool:
    m = re.match(r"<\s*([A-Za-z][A-Za-z0-9]*)", text)
    if not m:
        return False
    return m.group(1).lower() in HTML_BLOCK_TAGS


def _is_block_start(text: str) -> bool:
    s = (text or "").strip()
    if not s:
        return True
    if HEADING_RE.match(s) or FENCE_RE.match(s) or HR_RE.match(s):
        return True
    if s.startswith("$$") or _is_html_block(s) or IMAGE_RE.match(s):
        return True
    if re.match(r"^[-*+]\s+", s) or re.match(r"^\d+[.)]\s+", s):
        return True
    if s.startswith(">") or s.startswith("|"):
        return True
    return False


def _pipe_table(lines: list[str], idx: int) -> tuple[str, int] | None:
    if idx + 1 >= len(lines):
        return None
    if not PIPE_SEP_RE.match(lines[idx + 1]):
        return None

    def cells(line: str) -> list[str]:
        return [c.strip() for c in line.strip().strip("|").split("|")]

    header = cells(lines[idx])
    form_blanks = bool(header) and all(not c.strip() for c in header)
    rows: list[list[str]] = []
    i = idx + 2
    while i < len(lines) and "|" in lines[i] and lines[i].strip():
        rows.append(cells(lines[i]))
        i += 1
    out = ["<table>", "<thead><tr>"]
    out.extend("<th>" + _inline(c) + "</th>" for c in header)
    out.append("</tr></thead><tbody>")
    for row in rows:
        out.append("<tr>" + "".join(
            "<td>" + _inline(c, protect_form_blanks=form_blanks) + "</td>" for c in row) + "</tr>")
    out.append("</tbody></table>")
    return "\n".join(out), i


def _paragraph(lines: list[str], idx: int) -> tuple[str, int]:
    rendered: list[str] = []
    i = idx
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            break
        if i > idx and _is_block_start(line):
            break
        if i > idx and re.fullmatch(r"\*\*[^*\n]+\*\*", line.strip()):
            # 去掉段间空行后，新段落的独立关键词行就是边界；渲染为新的段落。
            break
        if _is_block_start(line) and i == idx:
            break
        # 旧版本清洗出的目次条目没有行尾硬换行；渲染时识别点引导线并补
        # 换行，避免 CommonMark 把整个目次合成一段。源 Markdown 不改。
        if rendered and TOC_LEADER_RE.search(line) and not rendered[-1].endswith("<br>"):
            rendered[-1] += "<br>"
        hard = line.endswith("  ") or line.endswith("\\")
        if (not hard and re.match(r"^\*\*[^*]+\*\*$", line.strip())
                and i + 1 < len(lines) and lines[i + 1].strip()):
            # 清洗规范要求关键词行紧贴正文；即使没有行尾空格，也要换行。
            hard = True
        rendered.append(_inline(line.strip()) + ("<br>" if hard else ""))
        i += 1
    if not rendered:
        return "", idx + 1
    body = ""
    for piece in rendered:
        if body.endswith("<br>"):
            body += piece
        else:
            body += _join_sep(body, piece) + piece
    return "<p>" + body + "</p>", max(i, idx + 1)


def _qt_form_table(fragment: str) -> str:
    """Qt rich text has no flexbox; render the saved HTML flex row as a borderless table."""
    try:
        from lxml import html as lxml_html
        root = lxml_html.fragment_fromstring(fragment, create_parent="div")
        layouts = root.xpath(
            ".//div[contains(concat(' ', normalize-space(@class), ' '), ' docclean-form-layout ')]"
        )
        if not layouts:
            return fragment
        layout = layouts[0]
        is_header = "docclean-form-header" in (layout.get("class") or "")
        cells: list[str] = []
        for child in layout.xpath("./div"):
            if is_header:
                rows = [item.text_content().strip() for item in child.xpath("./div")]
                cells.append("<br>".join(html.escape(value) for value in rows))
            else:
                cells.append(html.escape(child.text_content().strip()))
        if not cells:
            return fragment
        width = "85%" if is_header else "100%"
        margin = "margin-bottom:10px;" if is_header else "margin-top:15px;"
        return (
            '<table border="0" cellspacing="0" cellpadding="0" width="' + width + '" '
            'style="border:none; border-collapse:collapse; ' + margin + '">'
            '<tr>' + "".join(
                '<td style="border:none; padding:0 10px 0 0; vertical-align:top;">'
                + cell + "</td>" for cell in cells) + "</tr></table>"
        )
    except Exception:
        # If the optional compatibility transform fails, the saved fragment is
        # still valid HTML.  It is never silently removed or rewritten on disk.
        return fragment


def _render_blocks(lines: list[str], start_line: int = 1, *,
                   qt_compat: bool = False) -> list[str]:
    out: list[str] = []
    i = 0
    n = len(lines)
    def emit(snippet: str, line_index: int) -> None:
        # 每个源块带行号锚点，清洗 Markdown 的光标移动可 scrollToAnchor 定位。
        out.append('<a name="mdline-' + str(start_line + line_index) + '"></a>')
        out.append(snippet)
    while i < n:
        block_line = i
        line = lines[i]
        stripped = line.strip()
        if not stripped:
            i += 1
            continue
        if stripped.startswith("<!--"):
            i += 1
            continue

        m = HEADING_RE.match(stripped)
        if m:
            level = len(m.group(1))
            emit(f"<h{level}>" + _inline(m.group(2).strip()) + f"</h{level}>", block_line)
            i += 1
            continue

        if FENCE_RE.match(stripped):
            i += 1
            code_lines: list[str] = []
            while i < n and not FENCE_RE.match(lines[i].strip()):
                code_lines.append(lines[i])
                i += 1
            i += 1
            emit("<pre><code>" + html.escape("\n".join(code_lines)) + "</code></pre>", block_line)
            continue

        if stripped.startswith("$$"):
            same = DISPLAY_MATH_RE.match(stripped)
            if same:
                emit(_formula(same.group(1), True), block_line)
                i += 1
                continue
            body = stripped[2:]
            i += 1
            buf = [body] if body else []
            while i < n:
                if "$$" in lines[i]:
                    buf.append(lines[i].split("$$", 1)[0])
                    i += 1
                    break
                buf.append(lines[i])
                i += 1
            emit(_formula(" ".join(buf), True), block_line)
            continue

        if _is_html_block(stripped):
            tag = re.match(r"<\s*([A-Za-z][A-Za-z0-9]*)", stripped).group(1).lower()
            buf = [line]
            i += 1
            if tag == "table":
                while i < n and "</table>" not in buf[-1].lower():
                    buf.append(lines[i])
                    i += 1
            elif tag == "div" and "docclean-form-layout" in stripped:
                # A restored form has nested column divs; the first closing tag
                # is not the end of the block.  Consume by div nesting depth.
                depth = len(re.findall(r"<div\b", stripped, re.IGNORECASE))
                depth -= len(re.findall(r"</div\s*>", stripped, re.IGNORECASE))
                while i < n and depth > 0:
                    buf.append(lines[i])
                    depth += len(re.findall(r"<div\b", lines[i], re.IGNORECASE))
                    depth -= len(re.findall(r"</div\s*>", lines[i], re.IGNORECASE))
                    i += 1
            elif tag in ("figure", "div", "section", "details", "pre"):
                while i < n and f"</{tag}>" not in buf[-1].lower():
                    buf.append(lines[i])
                    i += 1
            snippet = _math_in_html("\n".join(buf))
            if qt_compat and "docclean-form-layout" in snippet:
                snippet = _qt_form_table(snippet)
            emit(snippet, block_line)
            continue

        m = IMAGE_RE.match(stripped)
        if m:
            emit(_figure(m.group(1), m.group(2)), block_line)
            i += 1
            continue

        table = _pipe_table(lines, i)
        if table:
            html_table, i = table
            emit(html_table, block_line)
            continue

        if HR_RE.match(stripped):
            emit("<hr />", block_line)
            i += 1
            continue

        if UL_RE.match(stripped):
            items = []
            while i < n:
                mm = UL_RE.match(lines[i].strip())
                if not mm:
                    break
                items.append("<li>" + _inline(mm.group(1).strip()) + "</li>")
                i += 1
            emit("<ul>" + "".join(items) + "</ul>", block_line)
            continue

        if OL_RE.match(stripped):
            items = []
            while i < n:
                mm = OL_RE.match(lines[i].strip())
                if not mm:
                    break
                items.append("<li>" + _inline(mm.group(2).strip()) + "</li>")
                i += 1
            emit("<ol>" + "".join(items) + "</ol>", block_line)
            continue

        if stripped.startswith(">"):
            buf = []
            while i < n and lines[i].strip().startswith(">"):
                buf.append(lines[i].strip()[1:].lstrip())
                i += 1
            emit("<blockquote><p>" + _inline(" ".join(buf)) + "</p></blockquote>", block_line)
            continue

        para, i = _paragraph(lines, i)
        if para:
            emit(para, block_line)
    return out


def _extract_metadata(lines: list[str]) -> tuple[list[tuple[str, str]], int]:
    i = 0
    while i < len(lines) and not lines[i].strip():
        i += 1
    rows: list[tuple[str, str]] = []
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            break
        m = META_RE.match(line.strip())
        if not m:
            break
        name = m.group(1).strip()
        if name.startswith(("#", "*", "<", "!", "|")) or "http" in name.lower():
            break
        rows.append((name, m.group(2).strip()))
        i += 1
    if len(rows) < 2:
        return [], 0
    while i < len(lines) and not lines[i].strip():
        i += 1
    return rows, i


def markdown_to_html(markdown: str, *, title: str = "",
                     qt_compat: bool = False) -> str:
    """把清洗后的 Markdown 渲染为完整 HTML 文档。"""
    text = (markdown or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = text.split("\n")
    rows, start = _extract_metadata(lines)
    body: list[str] = []
    if rows:
        body.append('<a name="mdline-1"></a>')
        body.append(_meta_table(rows))
    body.extend(_render_blocks(lines[start:], start + 1, qt_compat=qt_compat))
    css = """
    html { background-color: #ffffff; color-scheme: light; }
    body { background-color: #ffffff; color: #172033;
           font-family: "Microsoft YaHei", "Noto Sans CJK SC", "SimSun", sans-serif;
           font-size: 14px; line-height: 1.75; margin: 18px; }
    h1 { font-size: 1.55em; margin: 18px 0 10px; border-bottom: 1px solid #d0d7de;
         padding-bottom: 5px; }
    h2 { font-size: 1.32em; margin: 16px 0 8px; }
    h3 { font-size: 1.16em; margin: 14px 0 6px; }
    h4, h5, h6 { font-size: 1.05em; margin: 12px 0 5px; }
    p { margin: 6px 0 10px; }
    table { border-collapse: collapse; width: 100%; margin: 10px 0 14px; }
    th, td { border: 1px solid #999; padding: 4px 7px; vertical-align: top; }
    th { background: #f2f4f7; font-weight: 600; text-align: left; }
    caption { caption-side: top; font-weight: 600; text-align: center;
              padding: 3px 0 6px; }
    table.meta { width: 100%; margin-bottom: 16px; }
    table.meta th { width: 8.5em; background: #f6f8fa; white-space: nowrap; }
    .figure { text-align: center; margin: 14px 0; }
    .figure img { max-width: 100%; }
    .caption { color: #57606a; font-size: 0.92em; margin-top: 4px; }
    .math { font-family: "Cambria Math", "Times New Roman", serif; }
    .math-block { text-align: center; margin: 10px 0; font-size: 1.08em; }
    .math-img { vertical-align: middle; }
    blockquote { margin: 8px 0; padding: 2px 12px; border-left: 3px solid #d0d7de;
                 color: #57606a; }
    pre { background: #f6f8fa; padding: 8px; white-space: pre-wrap; }
    code { font-family: Consolas, monospace; background: #f6f8fa; padding: 0 3px; }
    a { color: #0969da; }
    hr { border: 0; border-top: 1px solid #d0d7de; margin: 12px 0; }
    .empty { color: #8c959f; }
    """
    return ("<!DOCTYPE html><html><head><meta charset=\"utf-8\" />"
            "<title>" + html.escape(title or "清洗后 Markdown") + "</title>"
            "<style>" + css + "</style></head><body>"
            + "\n".join(body) + "</body></html>")
