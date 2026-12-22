"""项目统一异常类型。"""

from __future__ import annotations


class DocCleanError(Exception):
    """所有可预期错误的基类。"""

    code = "DC-000"

    def __init__(self, message: str, *, detail: str = "", code: str | None = None):
        super().__init__(message)
        self.message = message
        self.detail = detail
        if code:
            self.code = code


class SettingsError(DocCleanError):
    code = "DC-010"


class ImportErrorDC(DocCleanError):
    """导入/解压失败。"""

    code = "DC-100"


class UnsafeArchiveError(ImportErrorDC):
    code = "DC-101"


class DocumentOpenError(DocCleanError):
    code = "DC-200"


class ConversionError(DocCleanError):
    code = "DC-300"


class MinerUNotAvailable(ConversionError):
    code = "DC-301"


class ConversionIncomplete(ConversionError):
    code = "DC-302"


class CancelledError(DocCleanError):
    code = "DC-900"


class ValidationError(DocCleanError):
    code = "DC-400"


class RemoteDisabledError(DocCleanError):
    code = "DC-500"


class ApiError(DocCleanError):
    code = "DC-501"


class SchemaError(DocCleanError):
    code = "DC-502"


class PackagingError(DocCleanError):
    """成果目录/ZIP 写入失败（占用、权限或磁盘错误）。"""
    code = "DC-600"


class OutputDirectoryError(PackagingError):
    """用户选择的输出目录不能解析、创建或写入。"""
    code = "DC-601"