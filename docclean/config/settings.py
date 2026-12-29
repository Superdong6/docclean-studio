"""配置的读写：JSON 存储、原子写入、密钥永不落盘。"""

from __future__ import annotations

import copy
import json
import os
import tempfile
from pathlib import Path
from typing import Any

from ..errors import SettingsError
from ..utils import redact_secrets
from .defaults import APP_ID, SETTINGS_SCHEMA_VERSION, default_settings

SECRET_KEYS = {"api_key", "apikey", "key", "password", "token", "secret", "http_proxy_password"}


_CONFIG_DIR_WARNING = ""
_CONFIG_DIR_CACHE: Path | None = None


def _writable_dir(path: Path) -> tuple[bool, str]:
    """尝试创建目录并写入探针；返回是否可写和失败原因。"""
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".write-test-{os.getpid()}"
        try:
            probe.write_text("ok", encoding="utf-8")
        finally:
            try:
                probe.unlink()
            except OSError:
                pass
        return True, ""
    except OSError as exc:
        return False, str(exc)


def config_dir_warning() -> str:
    """最近一次配置目录解析产生的降级/失败说明（用于界面提示）。"""
    return _CONFIG_DIR_WARNING


def reset_config_dir_warning() -> None:
    """清除降级说明和已解析目录缓存（测试或显式切换目录后使用）。"""
    global _CONFIG_DIR_WARNING, _CONFIG_DIR_CACHE
    _CONFIG_DIR_WARNING = ""
    _CONFIG_DIR_CACHE = None


def default_config_dir() -> Path:
    r"""选择实际可写的配置目录。

    优先使用 DOCCLEAN_CONFIG_DIR；否则依次尝试 AppData\Roaming、
    LocalAppData、用户目录和临时目录。Windows 上偶发 ACL/杀毒软件
    拒绝 AppData 写入时，自动降级而不是让保存密钥直接抛 WinError 5。
    """
    global _CONFIG_DIR_WARNING, _CONFIG_DIR_CACHE
    if _CONFIG_DIR_CACHE is not None:
        return _CONFIG_DIR_CACHE
    override = os.path.expandvars(
        os.environ.get("DOCCLEAN_CONFIG_DIR", "")).strip().strip('"').strip("'")
    candidates: list[Path] = []
    if override:
        candidates.append(Path(override).expanduser())
    for env in ("APPDATA", "LOCALAPPDATA"):
        base = os.environ.get(env, "").strip()
        if base:
            candidates.append(Path(base) / APP_ID)
    candidates.append(Path.home() / APP_ID)
    candidates.append(Path(tempfile.gettempdir()) / APP_ID)

    seen: set[str] = set()
    unique: list[Path] = []
    for candidate in candidates:
        key = str(candidate).casefold()
        if key not in seen:
            seen.add(key)
            unique.append(candidate)

    first_error = ""
    for index, candidate in enumerate(unique):
        ok, error = _writable_dir(candidate)
        if ok:
            if index > 0:
                _CONFIG_DIR_WARNING = (
                    f"配置目录 {unique[0]} 不可写，已改用 {candidate}。"
                    "如需固定位置，可设置环境变量 DOCCLEAN_CONFIG_DIR。")
            else:
                _CONFIG_DIR_WARNING = ""
            _CONFIG_DIR_CACHE = candidate
            return candidate
        if not first_error:
            first_error = f"{candidate}：{error}"

    _CONFIG_DIR_WARNING = (
        "没有找到可写的配置目录；保存设置/密钥可能失败。"
        f"首个错误：{first_error}。请设置 DOCCLEAN_CONFIG_DIR 指向可写目录。")
    _CONFIG_DIR_CACHE = unique[0] if unique else Path.home() / APP_ID
    return _CONFIG_DIR_CACHE


def _deep_merge(base: dict, incoming: dict) -> dict:
    out = copy.deepcopy(base)
    for key, value in (incoming or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        elif value is not None:
            out[key] = copy.deepcopy(value)
    return out


def _strip_secrets(node):
    if isinstance(node, dict):
        return {k: _strip_secrets(v) for k, v in node.items() if k.lower() not in SECRET_KEYS}
    if isinstance(node, list):
        return [_strip_secrets(v) for v in node]
    return node


class Settings:
    """对底层 dict 的轻量包装，支持 'a.b.c' 路径访问。"""

    def __init__(self, data: dict | None = None):
        self._data = _deep_merge(default_settings(), data or {})

    # -- 基本容器协议 --
    def raw(self) -> dict:
        return self._data

    def copy(self) -> "Settings":
        return Settings(copy.deepcopy(self._data))

    def get(self, path: str, default: Any = None) -> Any:
        node: Any = self._data
        for part in path.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def set(self, path: str, value: Any) -> None:
        parts = path.split(".")
        node = self._data
        for part in parts[:-1]:
            nxt = node.get(part)
            if not isinstance(nxt, dict):
                nxt = {}
                node[part] = nxt
            node = nxt
        node[parts[-1]] = value

    def update(self, patch: dict) -> None:
        self._data = _deep_merge(self._data, patch)

    # -- 常用便捷访问 --
    @property
    def offline_mode(self) -> bool:
        return bool(self.get("general.offline_mode", True))

    @offline_mode.setter
    def offline_mode(self, value: bool) -> None:
        self.set("general.offline_mode", bool(value))

    @property
    def output_dir(self) -> str:
        return str(self.get("general.output_dir", "") or "")

    @property
    def kb_mode(self) -> bool:
        return bool(self.get("general.knowledge_base_mode", False))

    def code_for(self, category_key: str) -> str:
        return str(self.get("naming.code_map", {}).get(category_key, "") or "")

    def category_preset(self, key: str) -> str:
        override = (self.get("categories.overrides") or {}).get(key) or {}
        return str(override.get("preset") or self.get("categories.segment_preset", "unified_500"))

    def to_public_dict(self) -> dict:
        return _strip_secrets(copy.deepcopy(self._data))


class SettingsStore:
    """设置文件与密钥的持久化。"""

    def __init__(self, path: str | Path | None = None):
        self.path = Path(path) if path else default_config_dir() / "settings.json"

    def exists(self) -> bool:
        return self.path.exists()

    def load(self) -> Settings:
        if not self.path.exists():
            return Settings()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise SettingsError(f"配置文件无法读取：{self.path}", detail=redact_secrets(str(exc)))
        if not isinstance(raw, dict):
            raise SettingsError(f"配置文件格式错误：{self.path}")
        data = _strip_secrets(raw)
        # v1 的 "2 = 内部" 是旧默认值，不是每次都要求用户确认的选择。
        # 一次性升级为当前默认 "1 = 公开"；用户之后主动选择 2 会随 v2 保存。
        try:
            old_version = int(raw.get("version", 1) or 1)
        except (TypeError, ValueError):
            old_version = 1
        if old_version < SETTINGS_SCHEMA_VERSION:
            naming = data.get("naming")
            if isinstance(naming, dict) and naming.get("security") == 2:
                naming["security"] = 1
            data["version"] = SETTINGS_SCHEMA_VERSION
        return Settings(data)

    def save(self, settings: Settings) -> None:
        data = _strip_secrets(settings.raw())
        data["version"] = SETTINGS_SCHEMA_VERSION
        tmp = str(self.path) + ".tmp"
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, self.path)
        except OSError as exc:
            raise SettingsError(
                f"配置保存失败：无法写入 {self.path}（{exc}）。"
                "请检查目录权限，或设置环境变量 DOCCLEAN_CONFIG_DIR 指向可写目录。",
                detail=str(exc)) from exc
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
