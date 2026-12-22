"""Windows 桌面入口（也供 PyInstaller 使用）。"""

import sys

from docclean.cli import main

if __name__ == "__main__":
    # 双击运行仍进入桌面界面；也可在命令行调用 process / doctor 做离线自检。
    raise SystemExit(main(sys.argv[1:] or ["ui"]))
