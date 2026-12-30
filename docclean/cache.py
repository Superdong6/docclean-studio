"""批处理智能体基础设施：转换缓存与断点续跑台账。

缓存只保存“转换结果”（Markdown + images），不保存清洗/质检结论；规则或
分类设置变化时，台账指纹随之变化，旧成果不会被误复用。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from dataclasses import asdict
from pathlib import Path
from typing import Any

from .config.defaults import APP_VERSION
from .models import ConversionOutput, ImageAsset, write_json
from .utils import now_iso


# 2026-12-30: restore two-column headers / multi-column footers from MinerU layout boxes.
# Old cached raw Markdown lacks those GFM form-layout rows and must not be reused.
CONVERSION_ROUTE_REVISION = "mineru-form-layout-2026-12-30"


def _digest(payload: Any) -> str:
    data = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def rules_fingerprint(settings: dict) -> str:
    """清洗/命名/关键词规则指纹；规则变化后断点续跑必须重做。"""
    settings = settings or {}
    deepseek = settings.get("deepseek") or {}
    qwen = settings.get("qwen") or {}
    provider = str((settings.get("llm") or {}).get("provider") or "deepseek")
    payload = {
        "app": APP_VERSION,
        # 路由/回退策略变更时旧台账不得复用（本轮：DOCX/PDF 统一云端、取消静默回退）。
        "conversion_route": CONVERSION_ROUTE_REVISION,
        "categories": settings.get("categories") or {},
        "naming": settings.get("naming") or {},
        # 辅助模型服务/模型改变后，旧的关键词与元数据模型建议不可复用。
        "llm_provider": provider,
        "qwen": {key: qwen.get(key) for key in (
            "model", "temperature", "max_tokens", "enable_thinking",
        )} if provider == "local_qwen" else {},
        # 只取会影响产出文本的模型参数，不包含密钥/地址。
        "deepseek": {key: deepseek.get(key) for key in (
            "model", "temperature", "keyword_chunk_chars",
            "keyword_max_chunks", "keyword_context_chars",
        )},
    }
    return _digest(payload)


def run_key(sha256: str, rules_hash: str, *, security: int = 1,
            category: str = "", mode: dict | None = None) -> str:
    """断点续跑键：同一原文 + 同一规则 + 同一运行模式才可复用。"""
    return _digest({
        "v": 1,
        "sha256": sha256,
        "rules": rules_hash,
        "security": int(security or 1),
        "category": category or "auto",
        "mode": mode or {},
    })


class ConversionCache:
    """按内容哈希缓存转换结果，改清洗规则时无需重跑 MinerU/解析器。"""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.entries = self.root / "entries"

    def key_for(self, sha256: str, suffix: str, settings: dict, *,
                security: int = 1, force_mineru: bool = False,
                mineru_cloud: bool = False, offline: bool = False) -> str:
        payload = {
            "v": 2,
            "app": APP_VERSION,
            "conversion_route": CONVERSION_ROUTE_REVISION,
            "sha256": sha256,
            "suffix": str(suffix or "").lower(),
            "security": int(security or 1),
            "force_mineru": bool(force_mineru),
            "mineru_cloud": bool(mineru_cloud),
            "offline": bool(offline),
            "mineru": (settings or {}).get("mineru") or {},
        }
        return _digest(payload)

    def _entry(self, key: str) -> Path:
        return self.entries / key

    def get(self, key: str, images_dir: str | Path) -> ConversionOutput | None:
        entry = self._entry(key)
        meta_path = entry / "meta.json"
        markdown_path = entry / "document.md"
        if not (meta_path.is_file() and markdown_path.is_file()):
            return None
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            markdown = markdown_path.read_text(encoding="utf-8")
        except (OSError, ValueError):
            return None
        if not markdown.strip():
            return None
        target_dir = Path(images_dir)
        target_dir.mkdir(parents=True, exist_ok=True)
        images: list[ImageAsset] = []
        source_images = entry / "images"
        if source_images.is_dir():
            for path in sorted(source_images.iterdir()):
                if not path.is_file():
                    continue
                target = target_dir / path.name
                try:
                    shutil.copy2(path, target)
                except OSError:
                    continue
                images.append(ImageAsset(
                    source=path.name, stored=str(target),
                    relative=f"images/{path.name}",
                    caption="", kind="figure", note="来自转换缓存"))
        # 保留原始图片元数据中的 caption/kind，路径以本次任务目录为准。
        by_name = {Path(str(item.get("stored") or item.get("relative") or "")).name: item
                   for item in meta.get("images", []) if isinstance(item, dict)}
        for asset in images:
            old = by_name.get(Path(asset.stored).name)
            if old:
                asset.caption = str(old.get("caption", "") or "")
                asset.kind = str(old.get("kind", "figure") or "figure")
                asset.note = str(old.get("note", "") or "来自转换缓存")
        cloud = dict(meta.get("cloud_info") or {})
        if cloud:
            cloud.update({"cached": True, "uploaded": False,
                          "note": "本次复用本地转换缓存，未重新上传"})
        return ConversionOutput(
            markdown=markdown, images=images,
            tool=f"缓存（{meta.get('tool', '原转换器')}）",
            tool_version=str(meta.get("tool_version", "") or ""),
            duration_sec=0.0, log_path="", artifacts=[],
            warnings=[f"转换缓存命中（{key[:12]}），本次未重新调用转换器"],
            cloud_info=cloud, cached=True, cache_key=key)

    def put(self, key: str, output: ConversionOutput,
            images_dir: str | Path) -> bool:
        """成功转换后才写入；空 Markdown 或写盘失败时静默跳过。"""
        if not getattr(output, "markdown", "").strip():
            return False
        entry = self._entry(key)
        staging = entry.with_name(entry.name + ".tmp")
        try:
            if staging.exists():
                shutil.rmtree(staging)
            staging.mkdir(parents=True, exist_ok=True)
            (staging / "document.md").write_text(output.markdown, encoding="utf-8")
            src_images = Path(images_dir)
            if src_images.is_dir():
                target = staging / "images"
                target.mkdir(parents=True, exist_ok=True)
                for path in sorted(src_images.iterdir()):
                    if path.is_file():
                        shutil.copy2(path, target / path.name)
            payload = {
                "version": 1,
                "key": key,
                "saved_at": now_iso(),
                "tool": output.tool,
                "tool_version": output.tool_version,
                "duration_sec": output.duration_sec,
                "warnings": list(output.warnings or []),
                "cloud_info": dict(output.cloud_info or {}),
                "images": [asdict(item) for item in output.images],
            }
            (staging / "meta.json").write_text(
                json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            if entry.exists():
                shutil.rmtree(entry)
            os.replace(staging, entry)
            return True
        except OSError:
            try:
                if staging.exists():
                    shutil.rmtree(staging)
            except OSError:
                pass
            return False

    def clear(self) -> None:
        if self.root.exists():
            shutil.rmtree(self.root)


class RunLedger:
    """记录已完成成果，供 --resume 跳过未变化文件。"""

    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.path = self.root / "ledger.json"
        self.entries: dict[str, dict] = {}
        try:
            if self.path.is_file():
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data.get("entries"), dict):
                    self.entries = data["entries"]
        except (OSError, ValueError):
            self.entries = {}

    @staticmethod
    def key_for(sha256: str, rules_hash: str, *, security: int = 1,
                category: str = "", mode: dict | None = None) -> str:
        return run_key(sha256, rules_hash, security=security,
                       category=category, mode=mode)

    def lookup(self, key: str) -> dict | None:
        entry = self.entries.get(key)
        if not isinstance(entry, dict):
            return None
        if entry.get("status") == "失败":
            return None
        output_dir = str(entry.get("output_dir", "") or "")
        record_path = str(entry.get("record_path", "") or "")
        if not output_dir or not Path(output_dir).is_dir():
            return None
        if not record_path or not Path(record_path).is_file():
            return None
        return dict(entry)

    def put(self, key: str, payload: dict) -> None:
        data = dict(payload)
        data["updated_at"] = now_iso()
        self.entries[key] = data
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            write_json(self.path, {"version": 1, "entries": self.entries})
        except OSError:
            pass
