"""命令行入口：process / agent / doctor / ui / web。"""

from __future__ import annotations

import argparse
import json
import os
import sys

from .config.defaults import APP_NAME, APP_VERSION, CATEGORY_BY_KEY
from .config.settings import SettingsStore


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="docclean", description=f"{APP_NAME} {APP_VERSION}")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {APP_VERSION}")
    sub = parser.add_subparsers(dest="command")

    process = sub.add_parser("process", help="批量处理 DOC/DOCX/PDF/ZIP")
    process.add_argument("inputs", nargs="+", help="文件、ZIP 或目录")
    process.add_argument("-o", "--output", required=True, help="输出目录")
    process.add_argument("--category", help="强制文档类别：" + ", ".join(CATEGORY_BY_KEY))
    process.add_argument("--security", type=int, choices=[1, 2, 3, 4], default=None,
                         help="密级 1公开 2内部 3秘密 4机密")
    process.add_argument("--force-mineru", action="store_true", help="离线/本地转换时强制 Word/TXT 经本机 MinerU")
    process.add_argument("--mineru-cloud", dest="mineru_cloud", action="store_true",
                         default=True,
                         help="公开 Word/PDF 共用 MinerU 精准解析 API，默认自动上传（需配置 Token；失败不回退本地）")
    process.add_argument("--no-mineru-cloud", dest="mineru_cloud", action="store_false",
                         help="不调用 MinerU 云端（公开 Word/PDF 改走本地转换；或使用 --offline 完全离线）")
    process.add_argument("--cloud-consent", action="store_true",
                         help="兼容旧参数；公开文件已默认自动上云，无需此参数")
    process.add_argument("--offline", action="store_true",
                         help="完全离线：不向 DeepSeek 发送任何文档内容（唯一联网总开关）")
    process.add_argument("--online", action="store_true",
                         help="兼容旧参数；命令行默认已在线，无需此参数")
    process.add_argument("--remote-consent", action="store_true",
                         help="兼容旧参数；自动在线时不再需要逐文件确认")
    process.add_argument("--kb-tree", action="store_true", help="按知识库树状结构整理")
    process.add_argument("--domain", default="", help="知识库二级目录（领域）")
    process.add_argument("--json", action="store_true", help="以 JSON 输出结果摘要")
    process.add_argument("--work-dir", default="", help="过程资料工作目录（默认 用户配置目录/process/work/<批次>；可用 DOCCLEAN_PROCESS_DIR 覆盖）")

    agent = sub.add_parser("agent", help="清洗+质检智能体批处理（缓存/续跑/复核队列/指标）")
    agent.set_defaults(agent_mode=True)
    agent.add_argument("inputs", nargs="+", help="文件、ZIP 或目录")
    agent.add_argument("-o", "--output", required=True, help="输出目录")
    agent.add_argument("--category", help="强制文档类别：" + ", ".join(CATEGORY_BY_KEY))
    agent.add_argument("--security", type=int, choices=[1, 2, 3, 4], default=None,
                       help="密级 1公开 2内部 3秘密 4机密")
    agent.add_argument("--force-mineru", action="store_true", help="离线/本地转换时强制 Word/TXT 经本机 MinerU")
    agent.add_argument("--mineru-cloud", dest="mineru_cloud", action="store_true",
                       default=True, help="公开 Word/PDF 共用 MinerU 精准解析 API，默认自动上传，失败不回退本地")
    agent.add_argument("--no-mineru-cloud", dest="mineru_cloud", action="store_false",
                       help="不调用 MinerU 云端（公开 Word/PDF 改走本地转换）")
    agent.add_argument("--cloud-consent", action="store_true", help="兼容旧参数")
    agent.add_argument("--offline", action="store_true",
                       help="完全离线：不向 DeepSeek 发送任何文档内容")
    agent.add_argument("--resume", action="store_true",
                       help="断点续跑：跳过规则未变化且已有成果的文件")
    agent.add_argument("--cache-dir", default="", help="转换缓存目录（默认 用户配置目录/process/cache）")
    agent.add_argument("--review-dir", default="", help="待复核目录（默认 工作目录/review）")
    agent.add_argument("--kb-tree", action="store_true", help="按知识库树状结构整理")
    agent.add_argument("--domain", default="", help="知识库二级目录（领域）")
    agent.add_argument("--json", action="store_true", help="以 JSON 输出结果摘要")
    agent.add_argument("--work-dir", default="", help="过程资料工作目录（默认 用户配置目录/process/work/<批次>；可用 DOCCLEAN_PROCESS_DIR 覆盖）")

    sub.add_parser("doctor", help="环境自检")
    sub.add_parser("ui", help="启动桌面界面")

    web = sub.add_parser("web", help="启动浏览器工作台（默认仅本机 127.0.0.1:8765）")
    web.add_argument("--host", default=None, help="监听地址（默认 127.0.0.1，仅本机）")
    web.add_argument("--port", type=int, default=None, help="监听端口（默认 8765）")
    web.add_argument("--data", default="", help="Web 数据目录（默认 配置目录/web）")
    web.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    return parser


def _options_from_args(args):
    """把 process 子命令参数映射为批处理选项；命令行默认在线。"""
    from .batch import BatchOptions

    offline = bool(getattr(args, "offline", False))
    return BatchOptions(
        inputs=args.inputs, output_dir=args.output,
        category=args.category or None, security=args.security,
        force_mineru=args.force_mineru,
        offline=offline,
        mineru_cloud=bool(args.mineru_cloud) and not offline,
        cloud_consent=args.cloud_consent,
        auto_online=not offline,
        remote_consent=not offline, kb_tree=args.kb_tree,
        domain=args.domain, work_dir=args.work_dir,
        agent_mode=bool(getattr(args, "agent_mode", False)),
        resume=bool(getattr(args, "resume", False)),
        cache_dir=getattr(args, "cache_dir", "") or "",
        review_dir=getattr(args, "review_dir", "") or "")


def _cmd_process(args) -> int:
    from .batch import BatchRunner
    from .errors import DocCleanError

    settings = SettingsStore().load().raw()
    options = _options_from_args(args)

    def on_event(event: dict) -> None:
        kind = event.get("kind")
        if kind == "item_start":
            stream = sys.stderr if args.json else sys.stdout
            print(f"[{event['index']}/{event['total']}] 处理 {event['name']}", file=stream)
        elif kind == "stage" and not args.json:
            print(f"    {event['stage']} {event['percent']}% {event.get('message', '')}".rstrip())
        elif kind == "item_done" and not args.json:
            rec = event.get("record", {})
            print(f"    -> {rec.get('status')} {rec.get('message', '')}".rstrip())
        elif kind == "log" and not args.json:
            print(f"    · {event['message']}")

    try:
        runner = BatchRunner(settings, options, on_event)
        result = runner.run()
    except DocCleanError as exc:
        print(f"错误：{exc.message}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        runner.cancel()
        print("已取消。", file=sys.stderr)
        return 130
    counts = result.counts()
    agent_info = getattr(runner, "agent_info", {}) or {}
    if args.json:
        print(json.dumps({"batch_id": result.batch_id, "counts": counts,
                          "output_root": result.output_root,
                          "work_root": result.work_root,
                          "agent": agent_info,
                          "records": [r.to_dict() for r in result.records]},
                         ensure_ascii=False, indent=2))
    else:
        print("-" * 60)
        print(f"完成：{counts}")
        print(f"输出目录：{result.output_root}")
        print(f"过程资料（不随成果提交）：{result.work_root}")
        if agent_info.get("review"):
            print(f"待复核索引：{agent_info['review'].get('index', '')}")
        if agent_info.get("metrics"):
            print(f"批次指标：{agent_info['metrics']}")
    return 0 if counts.get("failed", 0) == 0 and counts.get("未通过", 0) == 0 else 1


def _cmd_doctor(_args) -> int:
    from .doctor import format_doctor, run_doctor
    checks = run_doctor()
    print(format_doctor(checks))
    return 0 if not any(not c["ok"] and c["level"] == "fail" for c in checks) else 1


def _cmd_ui(_args) -> int:
    try:
        from .ui.app import main
    except ImportError as exc:
        print(f"无法启动界面：{exc}\n请先安装 PySide6：pip install PySide6", file=sys.stderr)
        return 2
    return main()


def _cmd_web(args) -> int:
    try:
        from .web.__main__ import DEFAULT_HOST, DEFAULT_PORT, run
    except ImportError as exc:
        print(f"无法启动 Web 界面：{exc}\n请先安装：pip install -r requirements-web.txt", file=sys.stderr)
        return 2
    host = args.host or os.environ.get("DOCCLEAN_WEB_HOST", DEFAULT_HOST)
    port = args.port
    if port is None:
        try:
            port = int(os.environ.get("DOCCLEAN_WEB_PORT", str(DEFAULT_PORT)) or DEFAULT_PORT)
        except ValueError:
            port = DEFAULT_PORT
    return run(host=host, port=port, data_root=args.data, open_browser=not args.no_browser)


def _configure_console_streams(streams=None) -> None:
    """让重定向的 GBK/CP1252 控制台也能输出藏文等 JSON 字符。

    TextIOWrapper 默认 errors='strict'，json.dumps(ensure_ascii=False) 遇到
    当前代码页无法编码的藏文会抛 UnicodeEncodeError（打包后的 EXE 也会）。
    不改变控制台编码，只把无法编码的字符转成标准 JSON 的 \\uXXXX 转义。
    """
    for stream in streams if streams is not None else (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(errors="backslashreplace")
        except (ValueError, OSError):
            pass


def main(argv: list[str] | None = None) -> int:
    _configure_console_streams()
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command in (None, "ui"):
        return _cmd_ui(args)
    if args.command in ("process", "agent"):
        return _cmd_process(args)
    if args.command == "doctor":
        return _cmd_doctor(args)
    if args.command == "web":
        return _cmd_web(args)
    parser.print_help()
    return 1
