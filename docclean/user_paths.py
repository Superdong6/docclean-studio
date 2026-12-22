"""用户指定输出路径的规范化与可写性检查（与项目目录位置无关）。"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

from .errors import OutputDirectoryError


def normalize_output_path(value: str | os.PathLike[str], *, base_dir: str | os.PathLike[str] | None = None) -> Path:
    """把界面/命令行输入变成绝对路径；允许项目之外、其他盘符与中文/空格。

    仅做路径解析，不创建目录。相对路径按 base_dir（默认当前工作目录）解析，
    因此保存到任务记录中的路径不会是随启动位置变化的相对路径。
    """
    raw = os.fspath(value) if isinstance(value, (str, os.PathLike)) else ""
    raw = (raw or "").strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("\"", "'"):
        raw = raw[1:-1].strip()
    if not raw:
        raise OutputDirectoryError("输出目录为空。请选择一个可写文件夹。")
    raw = os.path.expanduser(os.path.expandvars(raw))
    path = Path(raw)
    try:
        if not path.is_absolute():
            path = Path(base_dir or Path.cwd()) / path
        return path.resolve(strict=False)
    except (OSError, RuntimeError) as exc:
        raise OutputDirectoryError(f"无法解析输出目录：{raw}\n原因：{exc}") from exc


def prepare_output_dir(value: str | os.PathLike[str], *, base_dir: str | os.PathLike[str] | None = None) -> Path:
    """解析、创建并真实试写输出目录，返回绝对路径。

    不要求目录位于项目内。失败时抛出带路径、原因和操作建议的 OutputDirectoryError，
    而不是等到写出首个 Markdown 时才给出含糊错误。
    """
    path = normalize_output_path(value, base_dir=base_dir)
    probe: str | None = None
    fd: int | None = None
    try:
        if path.exists() and not path.is_dir():
            raise OutputDirectoryError(
                f"输出路径是一个文件，不是文件夹：{path}\n请改选一个文件夹。")
        path.mkdir(parents=True, exist_ok=True)
        # 不用 tempfile.mkstemp：在 Windows 上它对 PermissionError 会以
        # os.access(dir, W_OK) 判断后 continue。ACL 拒绝写入时 os.access 仍可能
        # 返回 True，导致 mkstemp 在 TMP_MAX 次随机重试中长时间忙循环（表现为
        # 选择其他盘/外置目录后界面卡在“开始处理”）。这里只做一次独占创建，
        # 权限错误立即转为可读的 OutputDirectoryError，让用户改选可写目录。
        for _ in range(8):
            candidate = path / (".docclean-write-test-" + uuid.uuid4().hex + ".tmp")
            try:
                fd = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                             | getattr(os, "O_BINARY", 0), 0o600)
                probe = str(candidate)
                break
            except FileExistsError:
                continue
        else:
            raise OutputDirectoryError(
                f"无法写入输出目录：{path}\n原因：试写文件名连续冲突，请重试或换一个文件夹。")
        os.write(fd, b"docclean")
        os.close(fd)
        fd = None
        os.unlink(probe)
        probe = None
    except OutputDirectoryError:
        raise
    except OSError as exc:
        raise OutputDirectoryError(
            f"无法写入输出目录：{path}\n原因：{exc}\n"
            "该目录不要求位于项目内，可选择任意有写入权限的文件夹（含其他盘符）。"
            "若位于系统保护目录、只读盘或同步软件占用的位置，请改选文档/桌面/数据盘下的普通文件夹。") from exc
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if probe is not None:
            try:
                os.unlink(probe)
            except OSError:
                pass
    return path


def normalize_optional_dir(value: str | os.PathLike[str] | None) -> str:
    """可选工作/缓存目录：空字符串原样保留，否则规范为绝对路径。"""
    raw = os.fspath(value).strip() if isinstance(value, (str, os.PathLike)) else ""
    if not raw:
        return ""
    return str(normalize_output_path(raw))
