"""配置与常量。"""

from .defaults import (
    APP_NAME,
    APP_VERSION,
    CATEGORIES,
    CATEGORY_BY_KEY,
    DEFAULT_SEGMENT_PRESETS,
    METADATA_TEMPLATES,
    SECURITY_LEVELS,
    default_settings,
)
from .settings import Settings, SettingsStore

__all__ = [
    "APP_NAME",
    "APP_VERSION",
    "CATEGORIES",
    "CATEGORY_BY_KEY",
    "DEFAULT_SEGMENT_PRESETS",
    "METADATA_TEMPLATES",
    "SECURITY_LEVELS",
    "default_settings",
    "Settings",
    "SettingsStore",
]
