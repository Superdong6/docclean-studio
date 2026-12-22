"""环境自检：解释器、依赖、MinerU、DeepSeek 凭据、目录可写性。"""

from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

from .config.defaults import APP_VERSION
from .config.settings import SettingsStore


def _check(name: str, ok: bool, detail: str, hint: str = "", level: str = "") -> dict:
    return {"name": name, "ok": ok, "level": level or ("ok" if ok else "warn"),
            "detail": detail, "hint": hint}


def check_python() -> dict:
    ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    ok = sys.version_info >= (3, 10)
    return _check("Python", ok, f"{ver} ({sys.executable})",
                  "" if ok else "需要 Python 3.10 及以上", "ok" if ok else "fail")


def _module_check(module: str, label: str, hint: str, required: bool = True) -> dict:
    try:
        mod = importlib.import_module(module)
        version = getattr(mod, "__version__", "") or ""
        return _check(label, True, f"已安装 {version}".strip(), "", "ok")
    except Exception as exc:
        return _check(label, not required, f"未安装：{exc}", hint,
                      "warn" if not required else "fail")


def check_gui() -> dict:
    return _module_check("PySide6", "PySide6 (桌面界面)",
                         "pip install PySide6；或使用免安装版 EXE")


def check_deps() -> list[dict]:
    return [
        _module_check("docx", "python-docx (Word 解析)", "pip install python-docx"),
        _module_check("pypdf", "pypdf (PDF 预检)", "pip install pypdf"),
        _module_check("PIL", "Pillow (图片处理)", "pip install Pillow"),
    ]


def check_math_preview() -> dict:
    """确认公式排版预览的运行库可用；mathtext 的字体/资源随 EXE 一起收集。"""
    try:
        import io
        from matplotlib.mathtext import math_to_image
        buf = io.BytesIO()
        math_to_image("$x^2 + \\sqrt{y}$", buf, dpi=100, format="png")
        if not buf.getvalue().startswith(b"\x89PNG"):
            raise RuntimeError("mathtext 未返回 PNG")
        return _check("公式排版预览", True, "matplotlib mathtext 可渲染 PNG", "", "ok")
    except Exception as exc:
        return _check("公式排版预览", False, f"不可用：{exc}",
                      "pip install -r requirements.txt（预览需要其中的 matplotlib）", "fail")


def check_mineru(settings: dict) -> dict:
    try:
        from .conversion.mineru import MinerUAdapter
        adapter = MinerUAdapter(settings.get("mineru", {}))
        status = adapter.detect()
    except Exception as exc:
        return _check("MinerU", False, f"检测失败：{exc}", "参见 README 的 MinerU 安装章节", "warn")
    if not status.installed:
        return _check("MinerU", False, status.message,
                      "安装 MinerU 后在设置中指定 mineru-kit 路径；Word/TXT 可不依赖 MinerU",
                      "warn")
    detail = f"{status.kind} {status.version or ''} ({status.executable})".strip()
    return _check("MinerU", True, detail, "", "ok")


def check_deepseek(settings: dict) -> dict:
    try:
        from .ai.client import CredentialStore, DeepSeekClient
        store = CredentialStore()
        client = DeepSeekClient(settings.get("deepseek", {}), credential=store)
        configured = client.configured()
        if configured:
            # 只报告存在性，不输出密钥或预览内容；连通性由设置页的测试按钮负责。
            return _check("DeepSeek API", True, "已配置 API Key（不显示密钥）",
                          "可在设置中测试连通性", "ok")
        return _check("DeepSeek API", False, "未配置 API Key（离线模式不受影响）",
                      "设置环境变量 DEEPSEEK_API_KEY 或在设置页保存", "warn")
    except Exception as exc:
        return _check("DeepSeek API", False, f"检测失败：{exc}", "", "warn")


def check_config_dir() -> dict:
    try:
        store = SettingsStore()
        path = store.path
        path.parent.mkdir(parents=True, exist_ok=True)
        probe = path.parent / ".write_test"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        from .config.settings import config_dir_warning
        warning = config_dir_warning()
        detail = str(path.parent)
        if warning:
            detail = f"{detail}（{warning}）"
        return _check("配置目录", True, detail, "", "ok")
    except Exception as exc:
        return _check("配置目录", False, f"不可写：{exc}", "检查 APPDATA 权限或设置 DOCCLEAN_CONFIG_DIR",
                      "fail")


def run_doctor(settings: dict | None = None) -> list[dict]:
    if settings is None:
        settings = SettingsStore().load().raw()
    checks = [check_python(), check_gui(), *check_deps()]
    checks.append(check_math_preview())
    checks.append(check_mineru(settings))
    checks.append(check_deepseek(settings))
    checks.append(check_config_dir())
    checks.append(_check("版本", True, APP_VERSION, "", "ok"))
    return checks


def format_doctor(checks: list[dict]) -> str:
    lines = ["环境自检", "=" * 60]
    for item in checks:
        mark = {"ok": "[OK]", "warn": "[警告]", "fail": "[失败]"}.get(item["level"], "[信息]")
        lines.append(f"{mark:6} {item['name']}: {item['detail']}")
        if item.get("hint") and not item["ok"]:
            lines.append(f"        建议：{item['hint']}")
    bad = [c for c in checks if not c["ok"] and c["level"] == "fail"]
    lines.append("-" * 60)
    lines.append("存在阻塞问题，请先修复。" if bad else "自检完成。")
    return "\n".join(lines)
