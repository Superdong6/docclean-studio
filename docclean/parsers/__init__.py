"""本地文档解析器：DOCX / TXT / PDF(预检) 。"""

from .docx_parser import DocxParser
from .txt_parser import TxtParser

__all__ = ["DocxParser", "TxtParser"]
