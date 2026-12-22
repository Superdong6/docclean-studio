"""分类、元数据、预检与关键词生成。"""

from .classifier import classify_document
from .metadata import extract_metadata, render_metadata_block
from .preflight import run_preflight
from .keywords import suggest_keyword, keyword_quality

__all__ = ["classify_document", "extract_metadata", "render_metadata_block",
           "run_preflight", "suggest_keyword", "keyword_quality"]
