"""Command-line entry point for the browser workbench: python -m docclean.web."""
from __future__ import annotations

import argparse
import os
import sys
import threading
import webbrowser
from pathlib import Path

from ..config.defaults import APP_NAME, APP_VERSION
from ..config.settings import default_config_dir

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def _env_port() -> int:
    try:
        return int(os.environ.get("DOCCLEAN_WEB_PORT", str(DEFAULT_PORT)) or DEFAULT_PORT)
    except ValueError:
        return DEFAULT_PORT


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m docclean.web",
        description=f"{APP_NAME} {APP_VERSION} · 浏览器工作台（默认仅本机监听）",
    )
    parser.add_argument("--host", default=os.environ.get("DOCCLEAN_WEB_HOST", DEFAULT_HOST),
                        help="监听地址（默认 127.0.0.1，仅本机；受控内网/反向代理时可显式设置）")
    parser.add_argument("--port", type=int, default=_env_port(),
                        help="监听端口（默认 8765；也可用 DOCCLEAN_WEB_PORT）")
    parser.add_argument("--data", default="",
                        help="Web 数据目录（默认 配置目录/web；也可用 DOCCLEAN_WEB_DATA）")
    parser.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {APP_VERSION}")
    return parser


def _is_loopback(host: str) -> bool:
    return host in {"localhost", "::1"} or host.startswith("127.")


def _url_host(host: str) -> str:
    if host in {"0.0.0.0", "::"}:
        return "127.0.0.1" if host == "0.0.0.0" else "[::1]"
    if ":" in host and not host.startswith("["):
        return "[" + host + "]"
    return host


def run(*, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, data_root: str = "",
        open_browser: bool = True) -> int:
    """Start the single-process FastAPI app with uvicorn.

    The store has an in-process single-worker queue, so never run multiple uvicorn
    workers against the same data directory.  The app has no built-in account
    system: bind only to localhost behind a reverse proxy with its own TLS/auth
    for team access.
    """
    host = str(host or DEFAULT_HOST).strip()
    try:
        port = int(port)
    except (TypeError, ValueError):
        print("Web 启动失败：端口必须是 1-65535 的整数", file=sys.stderr)
        return 2
    if not host or any(ch.isspace() for ch in host) or not (1 <= port <= 65535):
        print("Web 启动失败：host 不能为空或含空白，port 必须在 1-65535 之间", file=sys.stderr)
        return 2

    if data_root:
        root = Path(str(data_root)).expanduser().resolve()
        os.environ["DOCCLEAN_WEB_DATA"] = str(root)
    else:
        env_root = os.environ.get("DOCCLEAN_WEB_DATA", "").strip()
        root = Path(env_root).expanduser().resolve() if env_root else (default_config_dir() / "web").expanduser().resolve()
    try:
        import uvicorn
    except ImportError:
        print("无法启动 Web 界面：缺少 Web 依赖。请运行：pip install -r requirements-web.txt", file=sys.stderr)
        return 2

    url = f"http://{_url_host(host)}:{port}/"
    print(f"{APP_NAME} {APP_VERSION} Web 工作台", flush=True)
    print(f"监听地址：{host}:{port}", flush=True)
    print(f"打开浏览器：{url}", flush=True)
    print(f"数据目录：{root}", flush=True)
    print("使用 Ctrl+C 停止服务。", flush=True)
    if not _is_loopback(host):
        print("安全提示：当前不是仅本机监听。Web 版没有内建账号系统，请只在受控内网/VPN 后使用，并建议通过带认证和 TLS 的反向代理暴露。",
              file=sys.stderr, flush=True)
    if open_browser:
        timer = threading.Timer(1.0, lambda: webbrowser.open(url))
        timer.daemon = True
        timer.start()
    try:
        uvicorn.run("docclean.web.app:app_factory", factory=True, host=host, port=port,
                    log_level="info", access_log=True)
    except OSError as exc:
        print(f"Web 启动失败：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return run(host=args.host, port=args.port, data_root=args.data, open_browser=not args.no_browser)


if __name__ == "__main__":
    raise SystemExit(main())
