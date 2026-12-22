"""MinerU 适配器：命令与参数全部集中于此。

支持两代 CLI（参数通过 --help 探测，不硬编码未经验证的选项）：
  * MinerU >= 4：mineru-kit parse <file> -o <out.md> --tier standard
  * MinerU legacy：mineru -p <in.pdf> -o <outdir> -b pipeline
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Sequence

from ..errors import ConversionError, ConversionIncomplete, MinerUNotAvailable
from ..models import ConversionOutput, ImageAsset
from ..utils import safe_filename, sha256_file

VERSION_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")

CANDIDATE_NAMES = ("mineru-kit", "mineru")
LEGACY_CANDIDATE_NAMES = ("mineru",)


@dataclass
class MinerUStatus:
    installed: bool = False
    kind: str = "none"               # kit | legacy | none
    executable: str = ""
    version: str = ""
    tier: str = ""
    backend: str = ""
    models_ready: bool | None = None
    supported_flags: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    message: str = ""

    def to_dict(self) -> dict:
        return {
            "installed": self.installed, "kind": self.kind, "executable": self.executable,
            "version": self.version, "tier": self.tier, "backend": self.backend,
            "models_ready": self.models_ready, "supported_flags": self.supported_flags,
            "message": self.message,
        }


def _default_runner(cmd: Sequence[str], env: dict[str, str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(
        list(cmd), capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, env=env, shell=False,
    )


class MinerUAdapter:
    """封装 MinerU 调用；对 CLI 版本与参数做显式探测。"""

    def __init__(self, settings: dict | None = None, *,
                 runner: Callable[..., subprocess.CompletedProcess] | None = None,
                 which: Callable[[str], str | None] | None = None,
                 env: dict[str, str] | None = None):
        raw = settings or {}
        nested = raw.get("mineru") if isinstance(raw, dict) else None
        self.cfg = (nested if isinstance(nested, dict) else raw) or {}
        self._runner = runner or _default_runner
        self._which = which or shutil.which
        self._base_env = dict(os.environ if env is None else env)
        self._status: MinerUStatus | None = None

    # ---------- 探测 ----------
    def _candidate_paths(self) -> list[tuple[str, str]]:
        explicit = (self.cfg.get("kit_executable") or "").strip()
        explicit_legacy = (self.cfg.get("executable") or "").strip()
        found: list[tuple[str, str]] = []
        if explicit:
            found.append(("kit", explicit))
        if explicit_legacy:
            found.append(("legacy", explicit_legacy))
        for name in CANDIDATE_NAMES:
            path = self._which(name)
            if path:
                kind = "kit" if "kit" in name else "legacy"
                if all(p.lower() != path.lower() for _, p in found):
                    found.append((kind, path))
        return found

    def _probe(self, exe: str) -> tuple[str, list[str]]:
        version = ""
        flags: list[str] = []
        try:
            proc = self._runner([exe, "--version"], self._base_env, 20)
            text = (proc.stdout or "") + (proc.stderr or "")
            m = VERSION_RE.search(text)
            if m:
                version = m.group(0)
        except (OSError, subprocess.SubprocessError):
            pass
        try:
            proc = self._runner([exe, "--help"], self._base_env, 30)
            help_text = (proc.stdout or "") + (proc.stderr or "")
            for flag in ("--tier", "--format", "--pages", "--output", "-o", "--json",
                         "--wait", "--backend", "-b", "-p"):
                if flag in help_text:
                    flags.append(flag)
            m = VERSION_RE.search(help_text)
            if m and not version:
                version = m.group(0)
        except (OSError, subprocess.SubprocessError):
            pass
        return version, flags

    def detect(self, *, refresh: bool = False) -> MinerUStatus:
        if self._status is not None and not refresh:
            return self._status
        status = MinerUStatus(tier=str(self.cfg.get("tier", "standard")))
        candidates = self._candidate_paths()
        if not candidates:
            status.message = ("未检测到 MinerU CLI。请安装 mineru 并确保 mineru-kit 或 mineru "
                              "在 PATH 中，或在设置中指定可执行文件路径。")
            self._status = status
            return status
        for kind_hint, exe in candidates:
            try:
                version, flags = self._probe(exe)
            except Exception as exc:  # noqa: BLE001
                continue
            is_kit = "parse" in flags or "--tier" in flags or kind_hint == "kit"
            status.installed = True
            status.executable = exe
            status.version = version
            status.kind = "kit" if is_kit else "legacy"
            status.supported_flags = flags
            major = int(version.split(".")[0]) if version else 0
            status.message = (f"已检测到 MinerU {'4.x' if major >= 4 else '旧版'}（{exe}"
                              f"{', 版本 ' + version if version else ''}）")
            if status.kind == "kit":
                status.tier = str(self.cfg.get("tier", "standard"))
            break
        else:
            status.message = "检测到候选程序但无法执行，请检查 MinerU 安装或路径"
        self._status = status
        return status

    def probe_models(self) -> tuple[bool, str]:
        """mineru-kit models verify（若可用），用于 UI 显示模型是否就绪。"""

        status = self.detect()
        if not status.installed or status.kind != "kit":
            return False, "当前 MinerU 非 mineru-kit，无法检查模型"
        exe = status.executable
        if "models" not in (status.supported_flags or []) and "verify" in status.supported_flags:
            pass
        try:
            proc = self._runner([exe, "models", "verify"], self._base_env, 120)
        except (OSError, subprocess.SubprocessError) as exc:
            return False, f"模型检查失败：{exc}"
        ok = proc.returncode == 0
        text = ((proc.stdout or "") + (proc.stderr or "")).strip()
        status.models_ready = ok
        return ok, text[-1500:]

    # ---------- 转换 ----------
    def build_command(self, input_path: str, output_md: Path, *,
                      tier: str | None = None, pages: str | None = None,
                      status: MinerUStatus | None = None) -> list[str]:
        status = status or self.detect()
        if not status.installed:
            raise MinerUNotAvailable(status.message)
        flags = set(status.supported_flags)
        tier = tier or str(self.cfg.get("tier", "standard"))
        pages = pages if pages is not None else str(self.cfg.get("pages", "all") or "")
        extra = [str(x) for x in (self.cfg.get("extra_args") or []) if str(x).strip()]
        if status.kind == "kit":
            cmd = [status.executable, "parse", str(input_path), "-o", str(output_md)]
            if "--tier" in flags and tier:
                cmd += ["--tier", tier]
            if pages and pages not in ("all", "") and "--pages" in flags:
                cmd += ["--pages", pages]
            elif pages == "all" and "--pages" in flags:
                cmd += ["--pages", "all"]
            return cmd + extra
        # legacy: mineru -p <pdf> -o <dir> -b pipeline
        outdir = output_md.parent / "legacy_out"
        cmd = [status.executable, "-p", str(input_path), "-o", str(outdir)]
        backend = str(self.cfg.get("backend", "") or "")
        if backend:
            cmd += ["-b", backend]
        if "--pages" in flags and pages and pages != "all":
            cmd += ["--pages", pages]
        return cmd + extra

    def convert(self, input_path: str | Path, workdir: str | Path, *,
                images_dir: str | Path, doc_name: str,
                log_dir: str | Path | None = None,
                progress: Callable[[str], None] | None = None) -> ConversionOutput:
        input_path = Path(input_path)
        workdir = Path(workdir)
        workdir.mkdir(parents=True, exist_ok=True)
        images_dir = Path(images_dir)
        images_dir.mkdir(parents=True, exist_ok=True)
        log_dir = Path(log_dir) if log_dir else workdir / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        status = self.detect()
        if not status.installed:
            raise MinerUNotAvailable(status.message)

        attempts = max(1, int(self.cfg.get("retries", 1) or 1) + 1)
        timeout = float(self.cfg.get("timeout_sec", 1800) or 1800)
        last_error = ""
        log_paths: list[str] = []
        for attempt in range(1, attempts + 1):
            out_md = workdir / f"mineru_{attempt}.md"
            cmd = self.build_command(str(input_path), out_md, status=status)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            log_path = log_dir / f"mineru_{safe_filename(doc_name, 40)}_{stamp}_a{attempt}.log"
            started = time.time()
            if progress:
                progress(f"MinerU 转换中（第 {attempt}/{attempts} 次）...")
            try:
                proc = self._runner(cmd, self._base_env, timeout)
                duration = time.time() - started
            except subprocess.TimeoutExpired as exc:
                duration = time.time() - started
                last_error = f"转换超时（>{timeout:.0f}s）"
                self._write_log(log_path, cmd, None, exc.stdout, exc.stderr, duration,
                                last_error, [])
                log_paths.append(str(log_path))
                continue
            except OSError as exc:
                raise ConversionError(f"MinerU 启动失败：{exc}")
            stdout = proc.stdout or ""
            stderr = proc.stderr or ""
            produced = self._locate_outputs(out_md, workdir, status)
            self._write_log(log_path, cmd, proc.returncode, stdout, stderr, duration,
                            "" if proc.returncode == 0 else "进程返回非零退出码", produced)
            log_paths.append(str(log_path))
            if proc.returncode != 0:
                last_error = f"MinerU 退出码 {proc.returncode}。日志：{log_path}"
                continue
            markdown, md_path = self._read_markdown(produced)
            if not markdown:
                last_error = f"MinerU 未生成有效的 Markdown。日志：{log_path}"
                continue
            images, markdown = self._materialize_images(
                produced, md_path, images_dir, doc_name, markdown)
            missing = self._missing_image_refs(markdown, images_dir)
            if missing:
                raise ConversionIncomplete(
                    f"转换输出不完整：Markdown 引用了 {len(missing)} 个不存在的图片，"
                    f"已停止，不会继续清洗。缺少：{', '.join(missing[:5])}",
                    detail=f"日志：{log_path}")
            return ConversionOutput(
                markdown=markdown, images=images, tool=f"MinerU({status.kind})",
                tool_version=status.version, duration_sec=round(duration, 2),
                log_path=str(log_path), artifacts=produced,
                warnings=[] if attempt == 1 else [f"第 {attempt} 次尝试成功"],
            )
        raise ConversionError(f"MinerU 转换失败：{last_error}",
                              detail="已保留每次尝试的日志，可在批次详情中重试。")

    # ---------- 辅助 ----------
    def _write_log(self, path: Path, cmd: Sequence[str], returncode: int | None,
                   stdout, stderr, duration: float, note: str, produced: list[str]) -> None:
        lines = [
            f"# MinerU 转换日志 {datetime.now().isoformat(timespec='seconds')}",
            f"命令: {cmd}",
            f"退出码: {returncode}",
            f"耗时: {duration:.2f}s",
            f"说明: {note or '正常'}",
            f"输出文件: {json.dumps(produced, ensure_ascii=False)}",
            "", "## stdout", str(stdout or ""), "", "## stderr", str(stderr or ""),
        ]
        path.write_text("\n".join(lines), encoding="utf-8")

    def _locate_outputs(self, out_md: Path, workdir: Path, status: MinerUStatus) -> list[str]:
        produced: list[str] = []
        for root in (out_md.parent, workdir):
            if not root.exists():
                continue
            for path in root.rglob("*"):
                if path.is_file() and path.suffix.lower() in (".md", ".json", ".zip",
                                                              ".png", ".jpg", ".jpeg",
                                                              ".webp", ".gif", ".csv"):
                    produced.append(str(path))
        return sorted(set(produced))

    def _read_markdown(self, produced: list[str]) -> tuple[str, Path | None]:
        md_files = [Path(p) for p in produced if p.lower().endswith(".md")]
        md_files.sort(key=lambda p: (p.stat().st_size if p.exists() else 0), reverse=True)
        for md in md_files:
            try:
                text = md.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if text.strip():
                return text, md
        return "", md_files[0] if md_files else None

    IMG_REF_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")

    def _materialize_images(self, produced: list[str], md_path: Path | None,
                            images_dir: Path, doc_name: str,
                            markdown: str) -> tuple[list[ImageAsset], str]:
        image_files = [Path(p) for p in produced
                       if p.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif"))]
        by_name: dict[str, Path] = {}
        for img in image_files:
            by_name.setdefault(img.name, img)
            by_name.setdefault(img.name.split("_")[0], img)
        assets: list[ImageAsset] = []
        mapping: dict[str, str] = {}
        base_dir = md_path.parent if md_path else images_dir
        for idx, img in enumerate(image_files, start=1):
            ext = img.suffix.lower().lstrip(".")
            if ext == "jpeg":
                ext = "jpg"
            stem = safe_filename(f"{doc_name}-{img.stem}", 60)
            target = images_dir / f"{stem}.{ext}"
            counter = 1
            while target.exists():
                counter += 1
                target = images_dir / f"{stem}-{counter}.{ext}"
            shutil.copyfile(img, target)
            rel = f"images/{target.name}"
            mapping[img.name] = rel
            mapping[str(img)] = rel
            # 原始 md 中可能引用 images/xxx.png 或绝对路径
            assets.append(ImageAsset(source=str(img), stored=str(target), relative=rel))

        def rewrite(match: re.Match) -> str:
            alt, src = match.group(1), match.group(2).strip()
            name = Path(src).name
            rel = mapping.get(name) or mapping.get(src) or mapping.get(src.replace("\\", "/").split("/")[-1])
            if not rel:
                local = (base_dir / src) if not os.path.isabs(src) else Path(src)
                if local.exists():
                    rel = mapping.get(Path(local).name)
            return f"![{alt}]({rel})" if rel else match.group(0)

        markdown = self.IMG_REF_RE.sub(rewrite, markdown)
        return assets, markdown

    def _missing_image_refs(self, markdown: str, images_dir: Path) -> list[str]:
        missing: list[str] = []
        for alt, src in self.IMG_REF_RE.findall(markdown or ""):
            src = src.strip()
            if src.startswith(("http://", "https://", "data:")):
                continue
            name = Path(src).name
            if not (images_dir / name).exists():
                missing.append(src)
        return missing
