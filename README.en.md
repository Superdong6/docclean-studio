# DocClean Studio

A Windows desktop workbench for **batch conversion, rule-based cleaning, human review, and auditable quality checks** of Word, PDF, and plain-text documents. It is built with Python and PySide6 and produces clean Markdown folders ready for a knowledge base. A new browser **Web edition** shares the same cleaning/validation engine and runs on Windows or Linux (see [Web usage & Linux deployment, Chinese](docs/Web使用与Linux部署.md)).

[![Windows CI](https://github.com/Superdong6/docclean-studio/actions/workflows/ci.yml/badge.svg)](https://github.com/Superdong6/docclean-studio/actions/workflows/ci.yml) [![GitHub release](https://img.shields.io/github/v/release/Superdong6/docclean-studio)](https://github.com/Superdong6/docclean-studio/releases) [![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

> **Public release:** [Repository](https://github.com/Superdong6/docclean-studio) · [Windows Releases](https://github.com/Superdong6/docclean-studio/releases) · [Deployment guide (Chinese)](docs/部署与发布.md) · [MIT License](LICENSE). [v1.0.0](https://github.com/Superdong6/docclean-studio/releases/tag/v1.0.0) is published: GitHub Actions CI reports 239 passed; the downloaded release asset passed anonymous download, SHA-256, ZIP and EXE `--help`/`doctor` checks (the local suite reports 237 passed, 2 skipped).

[中文说明](README.md) · [中文图文操作手册](docs/操作手册.md) · [处理流程说明](docs/处理流程说明.md) · [GitHub publishing notes](docs/GitHub发布说明.md) · [Deployment and releases (Chinese)](docs/部署与发布.md) · [Web usage & Linux deployment (Chinese)](docs/Web使用与Linux部署.md)

> **Status: 2026-12-31 (source only; not repackaged).** A new **Web edition** is included: FastAPI + local static frontend on the same `docclean` engine (not the colleague's old Web project), localhost `127.0.0.1:8765`, single-team/single process, no PySide6 on Linux. It provides upload/preflight, queue/cancel, three-column comparison with live edit, metadata/keywords/findings, audit/image links and on-demand ZIP, plus systemd/Docker guidance. Start it with `run_web.bat`; see [Web usage & Linux deployment](docs/Web使用与Linux部署.md). The current source can also switch between DeepSeek and an OpenAI-compatible local Qwen endpoint, and between official MinerU and a local/intranet HTTP MinerU service. Default security is now **public (1)** with a one-time migration (explicit 3/4 choices are kept). The policy template ends with `密级、文号` and the law template with `密级`; a missing policy/law security value has `source=default` and does not need fabricated evidence. Only policy English names may be machine-translated. Sensitive content or security above 1 requires explicit per-file remote approval; policy Chinese ordinal headings and whitespace cleanup are also included. Automated suite: **290 passed, 2 skipped** (7.96 s in the development environment, including 14 Web API/entry/page-rendering tests and a real-browser offline E2E checked separately). The latest quality pass also fixes TOC line rendering, repeated-running-header interference in title/reference/English-title extraction, rowspan/colspan table occupancy checks, inline table-note line breaks without changing text, and adds same-origin original-PDF viewing to the Web compare pane (since 2026-12-31 rendered as page images with linked scrolling). A follow-up regression keeps policy form header/footer fields (table number, approving authority, approval number, reporting unit, valid-until date, responsible person, preparer, report date) on separate lines instead of merging OCR fragments into one paragraph; these fields do not require keywords or model calls and stay subject to human review. When MinerU `layout.json` is available, the pipeline restores its bounding-box pairing as inline HTML form blocks (a two-column flex header and one flex row for up to three footer fields; no `<html>/<head>/<body>` wrapper and no text changes). A three-field footer is emitted when all three labels are recognised; a two-field footer plus warning otherwise, and insufficient data stays field-by-field. In the 2026-12-31 pass, all content tables and form layouts use HTML, content tables carry `docclean-table` with outer-edge-only inline styles (inner grid comes from the shared stylesheet); the title suffix “调查制度” classifies as policy, approval numbers are read from form headers into the policy “文号” field with adjacent “来源” cells excluded; paragraphs/list items over 512 chars are evenly split at sentence boundaries and repeat one keyword per chunk; unreferenced MinerU table screenshots move to `audit/unreferenced-images`; and the Web compare pane renders original PDF pages as images with two-way linked scrolling (can be disabled). The folder under `dist/` and the v1.0.0 release are earlier snapshots; run the latest source with `run.bat` (desktop) or `run_web.bat` (Web).

![DocClean Studio comparison view](docs/images/manual/01-overview.png)

DocClean Studio is a **cleaning and review assistant, not an automatic publishing system**. It never rewrites the meaning of laws, policies, or standards. Outputs are not claimed to be perfectly identical to the source: OCR, merged table cells, formulas, metadata evidence, and version validity require human review.

## What it does

- Imports a single file, many files, or a ZIP containing Word, PDF, TXT, or Markdown files. ZIP extraction is guarded against traversal, symlinks, and bomb-like archives.
- Performs preflight checks: readable/corrupt/empty files, duplicates, encoding noise, page/paragraph/image counts, and document information.
- Converts PDF, DOC, and DOCX through a selected MinerU route; the official cloud route and the local HTTP route use the **same Word/PDF pipeline**. In explicit local mode, DOCX uses the built-in python-docx parser (preserving native headings, paragraphs, tables, and images) and PDF uses local MinerU.
- Classifies each document and applies its own metadata template, segment rules, keyword rules, and title formatting. Built-in categories include policy, law/regulation, standard, popular-science article, implementation plan, emergency plan, case study, technical design, work summary, theoretical literature, and operation manual.
- Extracts metadata as **value + original evidence + confidence**; missing or uncertain fields stay empty or are marked for verification. Field order is fixed by the confirmed templates, including the trailing policy fields `密级、文号` and trailing law field `密级`. `文号` comes from an explicit label or a standalone document-number line in the first 80 lines, with evidence and confidence. A default security value is recorded with `source=default` and confidence 0, without a fabricated quote. Only policy may translate a missing English name to a flagged machine candidate; laws and other templates stay blank when the source has no English name. Laws and standards remain marked as version/validity to be checked.
- Cleans Markdown structure, headings, keyword lines, paragraphs, formulas, tables (HTML with `rowspan`/`colspan`), image names, and relative links. Every repair is logged with the before/after text and reason. Policy-only Chinese ordinal headings such as `一、指导思想` become `## 一、指导思想` (and parenthesized subitems level 3) with a keyword on the next line; sentence-like items and law lists are not converted. Extra blank lines, whitespace-only lines and CJK spacing are normalized with repair records while preserving list indentation, formulas, tables, images and Tibetan/special characters.
- **New Web workbench (2026-12-30, source only):** a same-origin local FastAPI/static page for upload → preflight → queue → three-column comparison and live editing → metadata → keywords → manual confirmation/recheck → artifacts/images → on-demand download. It reuses the same core rules and safety gates and can be deployed on Linux without PySide6. See [Web usage & Linux deployment](docs/Web使用与Linux部署.md).
- Runs 17 automated checks with file name, line number, source snippet, and suggested action. Results are `Pass` / `Needs review` / `Failed`; nothing should be called fully verified automatically.
- Provides a dark/light-friendly Chinese PySide6 interface: a batch queue, stage progress, logs, before/after/source preview, Markdown editing with live render, metadata and keyword editors, finding navigation, settings, and a one-click process-materials directory.
- Supports an optional agent-style batch workflow with conversion cache, checkpoints/resume, and a review queue.
- All long-running work runs in a background worker and can be cancelled; failed items can be retried.

## Quick start (Windows 10/11 x64)

Requirements: Python 3.10–3.12, 64-bit. Python dependencies are listed in [requirements.txt](requirements.txt); test tools in [requirements-dev.txt](requirements-dev.txt).

```powershell
cd <project directory>
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
run.bat
```

`run.bat` starts `.venv\Scripts\python.exe -m docclean ui`. You can run that command directly. For environment diagnostics without network access:

```powershell
.\.venv\Scripts\python.exe -m docclean doctor
```

If you build an EXE, use `packaging\build_exe.ps1` (see [Chinese packaging section](README.md#11-windows-打包exe)); the folder distribution is one-dir and must be kept together.

### Browser Web edition (local/intranet, Linux-supported)

Install the Web-only requirements and start from the repository root:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-web.txt
.\run_web.bat
```

Open `http://127.0.0.1:8765/` (or use `--port`). The server binds loopback only by default, uses one in-process worker and has **no built-in accounts** — put it behind an authenticating TLS reverse proxy or VPN for a team, never directly on the public internet. The Web UI does not accept API keys; administrators provide `DEEPSEEK_API_KEY` and `MINERU_API_TOKEN` (and optional `DOCCLEAN_API_KEY` for local Qwen) through the service environment. Default is completely offline and per-file sensitive approval still applies. The Chinese guide covers workflow screenshots, security, Nginx, systemd, Docker, volumes and limitations. Linux: `.venv/bin/python -m docclean.web --host 127.0.0.1 --port 8765 --data /var/lib/docclean-web`.

## Typical workflow

1. Click **导入文件…** / **导入 ZIP…**, or drag files into the window.
2. Choose a document category (or auto-detect), a security level (**1 public, 2 internal, 3 secret, 4 confidential**), and an output folder. Any locally writable folder is allowed; relative paths are resolved to absolute paths.
3. Configure the conversion service in **设置 → MinerU** and the assistant model in **设置 → 模型提供方**. Click **保存设置**.
4. Click **开始处理**. Progress and per-item state appear in the queue and log.
5. Open **清洗对照** to inspect source text / raw PDF, cleaned Markdown with line numbers and syntax highlighting, and the rendered preview (HTML tables, images, typeset formulas). Click in the cleaned editor to scroll the preview to the same block.
6. Edit Markdown only after clicking **编辑 Markdown**; the preview updates while typing. **保存修改** re-runs validation and writes the result. Metadata and keywords can be edited on their tabs and saved.
7. Review **质检报告**. Double-click a finding to jump to its line; mark reviewed items and click **重新质检**. **打开过程资料** opens the separate audit directory.
8. **打开成果目录** opens the current result folder. Completed folders are not compressed.

## Output: three deliverables only

Every document result folder contains exactly:

```text
<classification>-<security>-<YYYYMMDD>-<document name>/
├─ <document name>.md        # cleaned Markdown
├─ <document name>.<ext>     # original file kept in its original format
└─ images/                   # all referenced and unreferenced images; kept empty if none
```

The five-file result from older versions is no longer the default. The former extra files are still available in the local **process materials** area, outside what you submit:

| Process file | Purpose |
|---|---|
| `质检报告.md` | Findings with levels, exact file/line/snippet, metadata evidence, inspection scope and items that cannot be confirmed automatically |
| `清洗记录.md` | Every change: original text, cleaned text, reason; includes title, link, OCR, and omission-repair records |
| `metadata.json` | Metadata value, original evidence, confidence, source, review flags |
| `转换日志.log` | Conversion service/protocol, exit/status, duration, output list, warnings/errors; secrets redacted |

Default location: `%APPDATA%\DocCleanStudio\process\work\<batch>\jobs\<item>\audit\`. Override with `DOCCLEAN_PROCESS_DIR`. Batch logs, cache, checkpoints, review queue, and metrics live next to it but outside result folders. Use **打开过程资料** / **打开质检报告** in the UI. **清理任务缓存** removes process materials and legacy cache folders but never removes result folders or source files.

Old result folders are not modified automatically. Reprocess them to move known old auxiliary files out; unknown user files are preserved. Any explicit ZIP export also contains only the three deliverable types.

## Backends you can switch in Settings

| Channel | Options | Default |
|---|---|---|
| Document conversion | official MinerU precision API; local/intranet HTTP MinerU; local MinerU CLI / built-in parser in explicit local mode | official MinerU cloud |
| Assistant model | DeepSeek official Chat Completions; OpenAI-compatible local/intranet Qwen | DeepSeek |

The options are independent. Switch them in the Settings tab; no source edit is required. Provider/model choices are part of the cache fingerprint, so old cache results are not silently reused after changing them.

### Official MinerU cloud (default)

The official route accepts public DOCX/DOC/PDF. `MINERU_API_TOKEN` can be provided by environment variable, system key store, or the Windows DPAPI encrypted file saved from the settings dialog. The token is never stored in `settings.json`, logs, or results. With the cloud switch enabled but no usable token, the UI blocks the batch rather than silently using local parsing. Cloud failures keep logs and are not automatically retried locally.

### Local/intranet HTTP MinerU (same style as the team web project)

Choose **本地/内网 HTTP MinerU**. Fill a base URL such as `http://127.0.0.1:8093` (loopback is only a safe default placeholder; enter your actual server). No MinerU token is required.

1. The adapter calls `GET /v1/health`. On HTTP 200 it submits `POST /v1/tasks` with file name, bytes and SHA-256, follows the returned upload URL, polls `GET /v1/tasks/{id}`, and downloads the result ZIP from a same-origin `result_url`.
2. If `/v1/health` returns 404, it falls back to the legacy team API: multipart `POST /tasks` → `GET /tasks/{id}` → `GET /tasks/{id}/result`. **The legacy API supports PDF only**; Word requires a v1 server or the official route.
3. Each attempt writes a process log. ZIPs are validated, Markdown/pages must be complete, and image references are checked before cleaning. Retry limits, timeouts, and the 200 MB file limit are configured under `mineru.local`.
4. The local HTTP service still receives the **whole original file** for public Word/PDF when online processing is enabled. It is not an offline reader: only trust a server you control, never put credentials in the URL. Internal/secret/confidential files are not uploaded. To force local parsing, clear the MinerU checkbox or enable **完全离线**.
5. If the service is unreachable or produces an incomplete result, the job fails with logs and does **not** fall back to the CLI or built-in DOCX parser behind your back.

The same `/v1/health` probe and `/v1/tasks` request shape are implemented in `docclean/conversion/mineru_local.py → LocalMinerUAdapter`; timeouts and URLs are centrally configured in `docclean/config/defaults.py`.

### Local/intranet OpenAI-compatible Qwen

In **模型提供方**, choose `local_qwen` and fill the Qwen HTTP endpoint. Default placeholder: `http://127.0.0.1:18000/v1`. For the model exposed by your server, `GET {base}/models` is used to check the id and discover its context length. Requests go to `POST {base}/chat/completions` with:

```json
{
  "model": "Qwen3.8-27B",
  "temperature": 0.0,
  "max_tokens": 10000,
  "stream": false,
  "response_format": {"type": "json_schema", "json_schema": {"name": "docclean_response", "schema": {}}},
  "chat_template_kwargs": {"enable_thinking": false}
}
```

- API key is optional. If the server requires one, set `DOCCLEAN_API_KEY`, save it in the masked dialog (Windows key store / DPAPI), or set `qwen.base_url`/tokens in settings. Keys never appear in logs or results and are redacted on error.
- The same prompts, JSON Schema validation, per-block keyword evidence checks, retry policy, and local fallback apply as with DeepSeek. A remote model only proposes categories, metadata candidates, keywords, or segmentation hints — it never rewrites the original body.
- Over-budget requests are rejected before sending (`CONTEXT_LIMIT`) using `min(qwen.context_tokens, discovered server limit)` and UTF-8 body bytes. Timeouts, 429/5xx and invalid JSON are retried according to `qwen.max_retries`; 400/401/403 are not retried.
- DeepSeek config, credentials, usage ledger, and balance query remain unchanged. The usage/balance panel is DeepSeek-only; Qwen usage belongs to that service's own accounting.
- Choose `deepseek` again to switch back. Both providers are off when **完全离线** is checked. If the selected provider is not configured, processing logs a warning and uses local rules instead of blocking.

Exact fields and settings JSON are documented in the [Chinese README §7.0](README.md#70-模型提供方deepseek-官方-api默认或本地内网千问).

## Privacy and safety

- Local files stay local except for the services you explicitly enable. **完全离线** is the master network switch for AI and MinerU HTTP/cloud access. The default workflow is online when a usable provider is configured. For files with batch security 2–4 or content sensitivity signals, the default is local processing; each exact file needs explicit remote approval in the GUI (or its exact name in the API `remote_sensitive_approved` set).
- A local sensitivity guard scans the file name, DOCX body/headers/footers, the first 20 PDF pages, and TXT/MD for explicit classification labels, strong “internal / do not distribute” wording, restricted-sharing statements and likely credential fields. It reports labels only, never the matched secret. Before starting an online batch with hits, the GUI lists each affected file, its labels and the destinations/uses; every checkbox starts unchecked and cancelling leaves all files local. Approval applies only to that batch. ZIP members cannot be pre-scanned; a hit found after extraction stays local unless the file is extracted and re-imported for approval. The guard is not a classification decision and may miss text that exists only inside images.
- Before enabling a remote service, confirm which parsed text snippets or original documents leave the machine. With cloud/HTTP MinerU enabled, public Word/PDF (after approval where required) is sent in full to the selected MinerU service. DeepSeek/Qwen receive parsed text fragments only, never the original DOCX/PDF. Ordinary public files that do not hit any guard are still sent automatically in online mode; if in doubt, use **完全离线**.
- Secrets are held in environment variables, the Windows credential store, or DPAPI-encrypted files; never in `settings.json`, logs, reports, or generated artifacts. Suspected credentials found in documents are only flagged, never reproduced or reused.
- ZIP unpacking blocks path traversal, symlinks, oversized entries, and archive bombs.
- URLs with embedded usernames/passwords are never opened automatically. The program does not log in to external accounts or fetch official sources silently.
- The settings page provides **清理日志** and **清理任务缓存**. The latter never deletes generated result folders or originals.
- Version/validity for laws and standards is marked for verification; the tool never declares a document current or repealed without an official source check.

## Command line (same pipeline as the UI)

```powershell
# Offline test on one DOCX: no model or MinerU network requests
.\.venv\Scripts\python.exe -m docclean process examples\input\sample.docx -o D:\out --category law --security 1 --offline

# Public Word/PDF: by default uses the selected MinerU service and the configured online model
.\.venv\Scripts\python.exe -m docclean agent "D:\docs" -o "D:\out" --security 1 --mineru-cloud --json

# Disable only MinerU; keep other online setup as configured
.\.venv\Scripts\python.exe -m docclean process "D:\docs\a.pdf" -o "D:\out" --no-mineru-cloud

# Resume: reuse conversion cache/checkpoints where valid
.\.venv\Scripts\python.exe -m docclean agent "D:\docs" -o "D:\out" --resume
```

The CLI reads the same saved Settings as the UI (`llm.provider`, `mineru.service`, Qwen/local HTTP URLs and models). `--offline` switches off online providers and MinerU network services; `--no-mineru-cloud` turns off MinerU only. Use `-m docclean doctor` for environment diagnostics.

## Verification and test status

Run the tests with:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q -o addopts=
```

Last run on 2026-12-31: **290 passed, 2 skipped in 7.96 s** (including 14 Web API/entry/page-rendering tests, three policy-form-field regressions, eight HTML form-layout regressions, six 2026-12-31 cleanup/metadata rules and one PDF page-renderer test; one benign FastAPI/httpx deprecation warning). The two skipped tests try to create a genuinely external temporary output folder; this development session runs Python at a low Windows integrity level and cannot write there. Failure reporting, path normalization, permission errors, and normal output paths are still tested. A separate **real Edge headless E2E** run exercised the offline sample DOCX over real HTTP and passed with no errors. See [测试结果.md](测试结果.md) for the full record.

Test coverage includes DOCX/PDF ingestion and safe ZIP extraction; MinerU CLI, cloud route, and local HTTP success/failure/retry; metadata templates and evidence; heading/article formatting; segmentation/keyword rules; HTML tables with merged cells; image links; JSON Schema and secret redaction; output ZIP/folder structure and empty `images/`; original-body preservation; and the new Qwen provider and local HTTP MinerU adapters. Web tests cover same-origin/security headers, upload/preflight limits, queue/cancel, preview/edit/recheck round trips, finding confirmation, artifact/image/original/ZIP downloads, path traversal, per-file remote approval, provider URL isolation, secret-free settings, and no-Qt startup. The Linux CI job installs Web-only requirements, runs these tests, builds the Docker image and smoke-tests `/api/health` and the static shell. The 2026-12-29 tests add the policy/law template tails and doc-number evidence, one-time default-public settings migration, sensitivity labels/source scanning and exact-name approval gating for both the assistant and MinerU, default-unchecked per-file approval dialog, policy-only Chinese ordinal headings, and whitespace cleanup with repairs. The 2026-12-30 quality pass adds 11 regressions for legacy TOC line breaks, running-header-safe title/reference/English-title extraction, table rowspan occupancy and overflow, table notes, and the Web original-PDF preview; a real headless-Edge check viewed a historical HJ1175 PDF page in the compare pane. The form-layout regressions cover bounding-box pairing, escaped-single-underscore header recognition, inline HTML two-column headers/multi-column footers, partial/missing-footer review warnings without invented fields, validator exemption plus manual-review notes, shared desktop/Web preview, the Qt borderless-table fallback, and both the cached and uncached pipeline paths. The 2026-12-31 pass adds the HTML-form replacement, compact table outer-border styling, balanced shared-keyword chunking, audit-preserving unreferenced-image cleanup, document-number/issuer extraction and the Web PDF page-image linked scroller.

The 2026-12-31 tests add eight HTML form-layout regressions (`test_form_layout_html.py`), six cleanup/metadata rules (`test_content_rules_meeting.py`), one PDF page-rendering regression (`test_web_pdf_pages.py`) and one Web endpoint/shell regression for linked scrolling. The real-browser check used headless Edge against the local server: 63 original pages rendered, both scroll directions followed the other pane, disabling the sync stopped it, and there were no console errors. The PDF renderer is declared as `pypdfium2` in both requirement sets; PDFium access is serialized because lazy-loaded page requests are concurrent.

The local Qwen and HTTP MinerU clients were tested with fake HTTP transports, not a live LAN server. No real user documents were sent to those endpoints during this work. Validate your server address with the Settings connection check and a public sample before a full batch.

## Repository map

```text
docclean/               application source
  pipeline.py           per-document pipeline and fallbacks
  cleaner.py            Markdown cleaning, structure, keywords, links, images
  validator.py          automated review checks
  conversion/           mineru.py (CLI), mineru_cloud.py (official), mineru_local.py (HTTP)
  ai/                   DeepSeek and Qwen clients, prompts, usage, provider factory
  web/                  FastAPI JSON API, WebStore queue/jobs, safe resource downloads, static UI
  config/defaults.py    metadata templates, categories, defaults for services/models
  packager.py           three-item deliverable folders; optional explicit ZIP
  process_store.py      separate local audit/process materials
tests/                  pytest suite
docs/                   illustrated manual (Chinese), Web/Linux guide, process notes, GitHub release notes
examples/               offline sample inputs, three-item outputs, sample process audit
packaging/              PyInstaller spec and Windows build script
requirements*.txt       runtime and development dependencies
run.bat / run_app.py    source launcher and packaging entry point
run_web.bat / run_web.py  Web edition launcher (loopback by default)
```

## Documentation

- [README.md](README.md) — complete Chinese guide, settings reference, CLI, troubleshooting.
- [Windows illustrated manual](docs/操作手册.md) · [offline HTML version](docs/操作手册.html)
- [Web usage & Linux deployment (Chinese)](docs/Web使用与Linux部署.md) · [six real Edge screenshots](docs/images/web/01-upload.png)
- [处理流程说明.md](docs/处理流程说明.md) — module-level pipeline and design notes.
- [测试结果.md](测试结果.md) — tested scenarios and known limits.
- [GitHub publishing notes](docs/GitHub发布说明.md) — repository description, topics, and safe upload checklist.

## License and disclaimer

This project is released under the [MIT License](LICENSE) (Copyright © 2026 DocClean Studio contributors). You may use, copy, modify, merge, publish, distribute, sublicense, and sell copies, provided the copyright and permission notice are retained; the software is provided “as is”, without warranty. Third-party dependencies remain under their own licenses, and documents you import are not covered by this project license.

The software is an assistant for document organization and quality review. Users remain responsible for verifying publicness, security classification, copyright, document versions, and whether outputs meet applicable requirements. Automated output is not a legal, standards, or policy validity determination.
