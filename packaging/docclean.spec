# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：Windows 目录版（onedir），双击 DocCleanStudio.exe 启动。"""

from pathlib import Path

# PyInstaller 通常把 SPECPATH 设为 spec 所在目录；兼容个别版本传入完整文件路径。
_spec_ref = Path(SPECPATH).resolve()
_spec_dir = _spec_ref.parent if _spec_ref.is_file() else _spec_ref
root = _spec_dir.parent if _spec_dir.name == "packaging" else _spec_dir

hidden = []
try:
    import keyring  # noqa: F401
    hidden.append("keyring.backends.Windows")
except Exception:
    pass

a = Analysis(
    [str(root / "run_app.py")],
    pathex=[str(root)],
    binaries=[],
    datas=[],
    hiddenimports=hidden,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    # 公式渲染（Markdown 预览）使用 matplotlib.mathtext 与 numpy，不能排除。
    excludes=["tkinter", "pandas"],
    noarchive=False,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="DocCleanStudio",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    version=str(root / "packaging" / "version_info.txt"),
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="DocCleanStudio",
)
