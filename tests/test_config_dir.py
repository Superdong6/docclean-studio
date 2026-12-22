"""配置目录不可写时的降级与错误提示。"""

from __future__ import annotations

import pytest

from docclean.config.defaults import APP_ID
from docclean.config.settings import (
    Settings, SettingsStore, config_dir_warning, default_config_dir,
    reset_config_dir_warning,
)
from docclean.credentials import SecretStore
from docclean.errors import SettingsError


@pytest.fixture(autouse=True)
def _clear_config_cache():
    reset_config_dir_warning()
    yield
    reset_config_dir_warning()


def test_unwritable_override_falls_back_to_roaming(tmp_path, monkeypatch):
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv("DOCCLEAN_CONFIG_DIR", str(blocked / "config"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    reset_config_dir_warning()

    resolved = default_config_dir()

    assert resolved == tmp_path / "roaming" / APP_ID
    assert resolved.is_dir()
    assert "已改用" in config_dir_warning()


def test_all_blocked_returns_first_and_reports(tmp_path, monkeypatch):
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    monkeypatch.setenv("DOCCLEAN_CONFIG_DIR", str(blocked / "config"))
    monkeypatch.setenv("APPDATA", str(blocked / "roaming"))
    monkeypatch.setenv("LOCALAPPDATA", str(blocked / "local"))
    monkeypatch.setattr("docclean.config.settings.Path.home",
                        classmethod(lambda cls: blocked / "home"))
    monkeypatch.setattr("docclean.config.settings.tempfile.gettempdir",
                        lambda: str(blocked / "temp"))
    reset_config_dir_warning()

    resolved = default_config_dir()

    assert resolved == blocked / "config"
    assert "没有找到可写" in config_dir_warning()


def test_settings_save_error_is_actionable(tmp_path):
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    store = SettingsStore(path=blocked / "settings.json")
    with pytest.raises(SettingsError) as info:
        store.save(Settings())
    assert "配置保存失败" in str(info.value)
    assert "DOCCLEAN_CONFIG_DIR" in str(info.value)


def test_secret_save_error_does_not_leak_value(tmp_path):
    blocked = tmp_path / "blocked"
    blocked.write_text("not a directory", encoding="utf-8")
    store = SecretStore("test-service", "test-account", "TEST_SECRET_ENV",
                        "secret.bin", app_dir=blocked)
    with pytest.raises(SettingsError) as info:
        store.set("super-secret-value")
    message = str(info.value)
    assert "密钥保存失败" in message
    assert "DOCCLEAN_CONFIG_DIR" in message
    assert "super-secret-value" not in message
