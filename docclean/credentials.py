"""系统凭据存储：环境变量 > keyring > Windows DPAPI；绝不写入明文。

DeepSeek 与 MinerU 的 Token 都以独立的 SecretStore 实例保存，互不覆盖。
"""

from __future__ import annotations

import os
from pathlib import Path

from .config.settings import default_config_dir
from .errors import SettingsError


def import_keyring():
    try:
        import keyring  # type: ignore
        return keyring
    except Exception:
        return None


class SecretStore:
    """一个具名密钥的读写封装；source() 只返回来源，不返回值。"""

    def __init__(self, service: str, account: str, env_var: str,
                 filename: str, app_dir: str | Path | None = None):
        self.service = service
        self.account = account
        self.env_var = env_var
        base = Path(app_dir) if app_dir else default_config_dir()
        self.path = base / filename

    def get(self) -> str:
        env = os.environ.get(self.env_var, "").strip()
        if env:
            return env
        kr = import_keyring()
        if kr is not None:
            try:
                value = kr.get_password(self.service, self.account)
                if value:
                    return value
            except Exception:
                pass
        if self.path.exists():
            try:
                return dpapi_unprotect(self.path.read_bytes()).decode("utf-8")
            except Exception:
                return ""
        return ""

    def set(self, value: str) -> None:
        value = (value or "").strip()
        if not value:
            self.delete()
            return
        kr = import_keyring()
        if kr is not None:
            try:
                kr.set_password(self.service, self.account, value)
                return
            except Exception:
                pass
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_bytes(dpapi_protect(value.encode("utf-8")))
        except OSError as exc:
            raise SettingsError(
                f"密钥保存失败：无法写入 {self.path.parent}（{exc}）。"
                "请检查目录权限，或设置环境变量 DOCCLEAN_CONFIG_DIR 指向可写目录。",
                detail=str(exc)) from exc
        try:
            os.chmod(self.path, 0o600)
        except Exception:
            pass

    def delete(self) -> None:
        kr = import_keyring()
        if kr is not None:
            try:
                kr.delete_password(self.service, self.account)
            except Exception:
                pass
        if self.path.exists():
            try:
                self.path.unlink()
            except Exception:
                pass

    def source(self) -> str:
        if os.environ.get(self.env_var, "").strip():
            return f"环境变量 {self.env_var}"
        kr = import_keyring()
        if kr is not None:
            try:
                if kr.get_password(self.service, self.account):
                    return "系统密钥库"
            except Exception:
                pass
        if self.path.exists():
            return "Windows DPAPI 加密文件"
        return "未配置"


def dpapi_protect(data: bytes) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(raw: bytes) -> DATA_BLOB:
        buf = ctypes.create_string_buffer(raw, len(raw))
        return DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    out = DATA_BLOB()
    if not crypt32.CryptProtectData(ctypes.byref(blob(data)), None, None, None, None, 0,
                                    ctypes.byref(out)):
        raise OSError("CryptProtectData 失败")
    return ctypes.string_at(out.pbData, out.cbData)


def dpapi_unprotect(data: bytes) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(raw: bytes) -> DATA_BLOB:
        buf = ctypes.create_string_buffer(raw, len(raw))
        return DATA_BLOB(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))

    crypt32 = ctypes.windll.crypt32  # type: ignore[attr-defined]
    out = DATA_BLOB()
    if not crypt32.CryptUnprotectData(ctypes.byref(blob(data)), None, None, None, None, 0,
                                      ctypes.byref(out)):
        raise OSError("CryptUnprotectData 失败")
    return ctypes.string_at(out.pbData, out.cbData)


# 兼容旧名称
_dpapi_protect = dpapi_protect
_dpapi_unprotect = dpapi_unprotect
