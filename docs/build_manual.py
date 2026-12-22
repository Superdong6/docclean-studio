"""把 docs/操作手册.md 构建为可离线打开的单文件 HTML（图片以 base64 嵌入）。"""
from __future__ import annotations
import base64, html, re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "操作手册.md"
OUT = ROOT / "操作手册.html"
TICK = chr(96)

def inline(text: str) -> str:
    tokens: list[str] = []
    def keep(value: str) -> str:
        tokens.append(value)
        return "\x00" + str(len(tokens)-1) + "\x00"
    code_re = re.compile(TICK + r"([^" + TICK + r"]+)" + TICK)
    def code_repl(m):
        return keep("<code>" + html.escape(m.group(1)) + "</code>")
    text = code_re.sub(code_repl, text)
    text = html.escape(text)
    def link_repl(m):
        label, target = m.group(1), m.group(2)
        return keep('<a href="' + html.escape(target, quote=True) + '">' + label + '</a>')
    text = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", link_repl, text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", text)
    def token_repl(m):
        return tokens[int(m.group(1))]
    return re.sub(r"\x00(\d+)\x00", token_repl, text)

def is_table_sep(line: str) -> bool:
    s = line.strip().replace("|", "").replace(" ", "")
    return bool(s) and all(c in "-:" for c in s) and "-" in s

def cells(line: str) -> list[str]:
    s = line.strip()
    if s.startswith("|"): s = s[1:]
    if s.endswith("|"): s = s[:-1]
    return [c.strip() for c in s.split("|")]

def embedded_image(target: str) -> str:
    path = (ROOT / target).resolve()
    if not path.is_file() or ROOT not in path.parents:
        raise FileNotFoundError("手册图片不存在，必须是 docs 下的相对路径：" + target)
    raw = base64.b64encode(path.read_bytes()).decode("ascii")
    return "data:image/png;base64," + raw

def build() -> str:
    lines = SRC.read_text(encoding="utf-8").splitlines()
    out: list[str] = []
    headings: list[tuple[int, str, str]] = []
    n = 0
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1; continue
        if line.strip().startswith(TICK * 3):
            lang = line.strip()[3:].strip() or "text"
            i += 1; buf = []
            while i < len(lines) and not lines[i].strip().startswith(TICK * 3):
                buf.append(lines[i]); i += 1
            i += 1
            out.append('<pre class="code"><code class="language-' + html.escape(lang) + '">' + html.escape("\n".join(buf)) + "</code></pre>")
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", line)
        if m:
            level = len(m.group(1)); title = m.group(2).strip()
            n += 1; hid = f"h-{n}"
            headings.append((level, hid, title))
            out.append(f'<h{level} id="{hid}">{inline(title)}</h{level}>')
            i += 1; continue
        if line.strip() == "---":
            out.append("<hr>"); i += 1; continue
        m = re.match(r"^!\[(.*?)\]\((.+?)\)\s*$", line)
        if m:
            alt, target = m.group(1), m.group(2)
            src = embedded_image(target)
            out.append(f'<figure><img src="{src}" alt="{html.escape(alt, quote=True)}" loading="lazy"><figcaption>{html.escape(alt)}</figcaption></figure>')
            i += 1; continue
        if i + 1 < len(lines) and "|" in line and is_table_sep(lines[i+1]):
            header = cells(line); i += 2; rows = []
            while i < len(lines) and "|" in lines[i] and lines[i].strip():
                rows.append(cells(lines[i])); i += 1
            html_rows = ["<thead><tr>"] + ["<th>" + inline(x) + "</th>" for x in header] + ["</tr></thead>", "<tbody>"]
            for row in rows:
                html_rows.append("<tr>" + "".join("<td>" + inline(c) + "</td>" for c in row) + "</tr>")
            html_rows.append("</tbody>")
            out.append('<div class="table-wrap"><table>' + "".join(html_rows) + "</table></div>")
            continue
        if line.startswith(">"):
            buf = []
            while i < len(lines) and lines[i].startswith(">"):
                buf.append(re.sub(r"^>\s?", "", lines[i])); i += 1
            out.append("<blockquote>" + inline(" ".join(buf)) + "</blockquote>")
            continue
        m = re.match(r"^[-*]\s+(.*)$", line)
        m2 = re.match(r"^\d+\.\s+(.*)$", line)
        if m or m2:
            ordered = bool(m2)
            tag = "ol" if ordered else "ul"
            items = []
            while i < len(lines):
                mm = re.match(r"^\d+\.\s+(.*)$", lines[i]) if ordered else re.match(r"^[-*]\s+(.*)$", lines[i])
                if not mm: break
                body = mm.group(1)
                if not ordered and body.startswith("[ ] "):
                    items.append("<li class=\"check\"><span class=\"box\">☐</span>" + inline(body[4:]) + "</li>")
                else:
                    items.append("<li>" + inline(body) + "</li>")
                i += 1
            cls = ' class="checklist"' if items and items[0].startswith('<li class="check">') else ""
            out.append(f"<{tag}{cls}>" + "".join(items) + f"</{tag}>")
            continue
        # 普通段落：聚到下一个空行/结构性行之前
        buf = [line.strip()]; i += 1
        while i < len(lines) and lines[i].strip():
            nxt = lines[i]
            if nxt.lstrip().startswith(("#", "! [", "|", ">", TICK * 3)) or re.match(r"^\s*([-*]|\d+\.)\s+", nxt): break
            if nxt.strip() == "---": break
            if i + 1 < len(lines) and "|" in nxt and is_table_sep(lines[i+1]): break
            buf.append(nxt.strip()); i += 1
        text = " ".join(buf)
        out.append("<p>" + inline(text) + "</p>")
    toc = []
    for level, hid, title in headings:
        if level == 2:
            toc.append('<li><a href="#' + hid + '">' + html.escape(title) + "</a></li>")
    toc_html = '<nav class="toc" aria-label="本页目录"><strong>本页目录</strong><ol>' + "".join(toc) + "</ol></nav>"
    css = """
:root { --ink:#172033; --muted:#526077; --line:#d9e2f0; --blue:#2563eb; --bg:#eef3fa; }
* { box-sizing:border-box; }
html { scroll-behavior:smooth; }
body { margin:0; font-family:"Microsoft YaHei","Segoe UI",Arial,sans-serif; color:var(--ink); background:var(--bg); font-size:16px; line-height:1.85; }
.manual { max-width:1180px; margin:28px auto 50px; padding:44px 56px 60px; background:#fff; border:1px solid var(--line); border-radius:18px; box-shadow:0 14px 42px rgba(20,45,80,.09); }
h1 { font-size:32px; line-height:1.35; margin:0 0 20px; color:#0f2550; letter-spacing:.5px; }
h2 { font-size:25px; margin-top:46px; padding:3px 0 3px 15px; border-left:6px solid var(--blue); line-height:1.45; page-break-after:avoid; }
h3 { font-size:20px; margin-top:30px; color:#123f7a; page-break-after:avoid; }
p { margin:.65em 0; } strong { font-weight:700; }
a { color:#1d5bd8; text-underline-offset:3px; } a:hover { color:#0d3ca0; }
blockquote { margin:18px 0; padding:12px 20px; background:#eff6ff; border-left:4px solid #60a5fa; border-radius:0 9px 9px 0; color:#233d60; }
code { font-family:Consolas,"Cascadia Mono","Microsoft YaHei",monospace; background:#eef2f8; color:#a21caf; padding:2px 5px; border-radius:4px; font-size:.92em; word-break:break-all; }
pre { background:#0f172a; color:#dbe6f7; padding:17px 20px; border-radius:9px; overflow-x:auto; line-height:1.65; font-size:14px; tab-size:4; }
pre code { background:transparent; color:inherit; padding:0; word-break:normal; font-size:inherit; }
.table-wrap { overflow-x:auto; margin:18px 0; }
table { width:100%; border-collapse:collapse; font-size:14.5px; line-height:1.7; }
th, td { border:1px solid #d6dfed; padding:9px 12px; text-align:left; vertical-align:top; }
th { background:#eaf1ff; color:#18366c; font-weight:700; }
tbody tr:nth-child(even) { background:#f8fbff; }
td:first-child { color:#233d60; }
figure { margin:25px 0 28px; border:1px solid var(--line); border-radius:12px; padding:10px; background:#fbfdff; }
figure img { display:block; width:100%; height:auto; border-radius:7px; }
figcaption { color:var(--muted); text-align:center; font-size:14px; margin-top:8px; }
ul, ol { margin:.4em 0 .7em; padding-left:1.8em; } li { margin:.32em 0; }
ul.checklist { list-style:none; padding-left:.2em; } li.check .box { display:inline-block; margin-right:8px; color:#2563eb; font-weight:700; }
hr { border:0; border-top:1px solid var(--line); margin:32px 0; }
nav.toc { margin:22px 0 30px; padding:14px 22px; border:1px solid #d5e1f3; border-radius:11px; background:#f7faff; font-size:14.5px; line-height:1.65; }
nav.toc strong { display:block; font-size:16px; margin-bottom:4px; }
nav.toc ol { columns:2; column-gap:30px; padding-left:1.6em; margin:0; }
nav.toc a { text-decoration:none; } nav.toc a:hover { text-decoration:underline; }
@media (max-width:850px) { .manual { margin:0; border-radius:0; padding:24px 18px; } nav.toc ol { columns:1; } h1 { font-size:27px; } h2 { font-size:22px; } }
@media print { body { background:#fff; } .manual { max-width:none; margin:0; padding:0; border:0; box-shadow:none; } nav.toc { display:none; } figure, table, pre { page-break-inside:avoid; } h2,h3 { page-break-after:avoid; } }
"""
    return '<!doctype html>\n<html lang="zh-CN">\n<head>\n<meta charset="utf-8">\n<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>文档净化工作台 · Windows 图文操作手册</title>\n<style>' + css + '</style>\n</head>\n<body>\n<main class="manual">\n' + toc_html + '\n' + '\n'.join(out) + '\n</main>\n</body>\n</html>\n'

if __name__ == "__main__":
    out = build()
    OUT.write_text(out, encoding="utf-8")
    print("manual html:", OUT, "chars", len(out), "images", out.count("data:image/png;base64,"))
