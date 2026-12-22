"""过程资料存储位置：不放进待提交成果目录的审计与运行信息。

待提交的每个文档成果目录只包含三类内容：清洗 Markdown、原始文件、images/。
质检报告、清洗记录、元数据 JSON、转换日志、批次指标与待复核队列属于过程资料，
默认保存在本机用户配置目录的 process/ 下；也可用环境变量 DOCCLEAN_PROCESS_DIR
指定其他可写文件夹。它们不会跟随文档成果一起打开或提交，但可在界面查看。
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

from .config.settings import default_config_dir
from .utils import safe_filename


# 旧版本直接写入成果文件夹的辅助文件名。升级后重打包/重质检时只清理这些已知文件，
# 不删除用户的原始文件、Markdown、图片或其他未知文件。
KNOWN_AUXILIARY_NAMES = frozenset({
    "质检报告.md", "清洗记录.md", "metadata.json", "转换日志.log", "转换日志.txt",
})


def default_process_dir() -> Path:
    """返回过程资料默认根目录；DOCCLEAN_PROCESS_DIR 可覆盖到其他可写位置。"""
    override = os.path.expandvars(os.environ.get("DOCCLEAN_PROCESS_DIR", ""))
    override = override.strip().strip('"').strip("'")
    if override:
        return Path(override).expanduser().resolve(strict=False)
    return (Path(default_config_dir()) / "process").resolve(strict=False)


def audit_dir_for(record, *, create: bool = True) -> Path:
    """返回文档对应的过程资料目录并记录到 record.audit_dir。

    新记录直接使用 record.audit_dir。旧记录（升级前没有 audit_dir）使用稳定的
    legacy-audit/<名称>-<输出目录哈希>，以便界面仍能打开其报告且不放进成果夹。
    """
    existing = str(getattr(record, "audit_dir", "") or "").strip()
    if existing:
        path = Path(existing)
    else:
        identity = str(getattr(record, "output_dir", "") or getattr(record, "doc_id", "")
                       or getattr(record, "base_name", ""))
        digest = hashlib.sha1(identity.encode("utf-8", errors="replace")).hexdigest()[:10]
        label = (getattr(record, "base_name", "") or getattr(record, "doc_id", "")
                 or "document")
        path = default_process_dir() / "legacy-audit" / f"{safe_filename(label, 100, fallback='文档')}-{digest}"
        record.audit_dir = str(path)
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def remove_auxiliary_from_deliverable(folder: str | Path, extra_names=()) -> list[str]:
    """删除成果文件夹里旧版本遗留的已知过程文件；不处理未知用户文件。"""
    target = Path(folder)
    names = set(KNOWN_AUXILIARY_NAMES)
    names.update(safe_filename(str(name), 120) for name in (extra_names or ()))
    removed: list[str] = []
    for name in sorted(names):
        candidate = target / name
        if not candidate.is_file():
            continue
        try:
            os.chmod(candidate, 0o666)
        except OSError:
            pass
        try:
            candidate.unlink()
            removed.append(str(candidate))
        except OSError:
            pass
    return removed


def fallback_audit_dir(base_name: str, output_dir: str | Path) -> Path:
    """打包器未收到显式 audit_dir 时，按成果位置生成稳定的用户过程目录。"""
    digest = hashlib.sha1(str(output_dir).encode("utf-8", errors="replace")).hexdigest()[:10]
    label = safe_filename(base_name or "document", 100, fallback="文档")
    return default_process_dir() / "documents" / f"{label}-{digest}"
