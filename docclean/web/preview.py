"""Safe Markdown preview for the Web workbench, reusing the desktop renderer output."""
from __future__ import annotations

import re
from html import escape
from pathlib import Path
from urllib.parse import quote, unquote

import bleach
from lxml import html as lxml_html
from bleach.css_sanitizer import CSSSanitizer

from ..markdown_preview import markdown_to_html

_ALLOWED_TAGS = {
    "a", "p", "br", "hr", "div", "span", "strong", "em", "b", "i", "u", "s",
    "blockquote", "pre", "code", "h1", "h2", "h3", "h4", "h5", "h6",
    "ul", "ol", "li", "table", "caption", "thead", "tbody", "tfoot", "tr",
    "th", "td", "colgroup", "col", "img", "sub", "sup", "del", "ins", "details",
    "summary", "dl", "dt", "dd",
}
_ALLOWED_ATTRS = {
    "a": ["href", "name", "title", "target", "rel"],
    "img": ["src", "alt", "title", "width", "height", "style"],
    "th": ["colspan", "rowspan", "scope", "style", "class"],
    "td": ["colspan", "rowspan", "style", "class"],
    "table": ["class"], "caption": ["class"], "div": ["class", "style"],
    "span": ["class", "style", "title"], "code": ["class"], "pre": ["class"],
    "*": ["id", "style", "class"],
}
_CSS = CSSSanitizer(allowed_css_properties=[
    "max-width", "width", "height", "text-decoration", "vertical-align",
    "text-align", "font-weight", "font-style", "white-space",
    # Restored form header/footer HTML (project template) is inline-flex.  Allow
    # only layout/typography/border properties, never url(), expressions or
    # positioning that could overlay the application chrome.
    "display", "justify-content", "gap", "line-height", "margin",
    "margin-top", "margin-bottom", "padding", "font-family", "font-size",
    "color", "background-color", "border", "border-collapse",
    "border-top", "border-right", "border-bottom", "border-left",
])
_BODY_RE = re.compile(r"<body[^>]*>(.*?)</body>", re.S | re.I)


def _rewrite_images(fragment: str, image_url_prefix: str | None) -> str:
    """Keep inline data formulas; point uploaded relative images at the API."""
    if not image_url_prefix:
        return fragment
    try:
        root = lxml_html.fragment_fromstring(fragment, create_parent="div")
    except (ValueError, lxml_html.etree.ParserError):
        return fragment
    prefix = image_url_prefix.rstrip("/")
    for img in root.xpath(".//img"):
        src = (img.get("src") or "").strip()
        if not src or src.startswith(("data:", "blob:", "http://", "https://")):
            continue
        clean = unquote(src.split("#", 1)[0].split("?", 1)[0]).replace("\\", "/")
        name = Path(clean).name
        if name:
            img.set("src", prefix + "/" + quote(name, safe=""))
    return lxml_html.tostring(root, encoding="unicode", method="html")


def render_preview_markdown(markdown: str, *, title: str = "",
                            image_url_prefix: str | None = None) -> str:
    """Render a Markdown fragment with the desktop renderer, then sanitize it.

    The desktop renderer intentionally supports raw HTML tables.  The Web
    editor therefore must NOT inject its result directly: every tag, attribute,
    URL protocol and style goes through bleach before it reaches the browser.
    No scripts, event handlers, iframes or javascript: links survive.
    """
    full = markdown_to_html(markdown or "", title=title)
    m = _BODY_RE.search(full)
    fragment = m.group(1) if m else html_escape_fallback(full)
    cleaned = bleach.clean(
        fragment, tags=_ALLOWED_TAGS, attributes=_ALLOWED_ATTRS,
        protocols={"http", "https", "mailto", "data"},
        strip=True, strip_comments=True, css_sanitizer=_CSS,
    )
    cleaned = _rewrite_images(cleaned, image_url_prefix)
    # Preview links must not navigate the application document.  Opening in a
    # new tab keeps the workbench intact; noopener prevents tabnabbing.
    cleaned = re.sub(r"<a\s", '<a target="_blank" rel="noopener noreferrer" ', cleaned)
    return '<div class="md-document">' + cleaned + "</div>"


def html_escape_fallback(value: str) -> str:
    return escape(value or "")
