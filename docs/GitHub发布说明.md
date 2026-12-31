# GitHub 发布说明 / GitHub publishing notes

本文记录 DocClean Studio 的公开仓库介绍、About 文案、Topics、上传前检查与发布命令。项目已选定 **MIT License**，面向公众公开并允许下载、部署与二次修改；请只提交程序源代码和公开文档。

## 2026-12-30 更新：浏览器 Web 版 / Linux / Docker（仅源码，尚未发布新 Release）

- `main` 新源码增加自己的 **Web 工作台**：`docclean/web/`（FastAPI + 原生静态前端）直接调用同一 `docclean` 清洗/质检/复核内核，不是同事原有 Web 项目；后者目录原样保留、只读。定位是本机/内网单团队：默认只监听 `127.0.0.1:8765`、单进程单 worker、默认完全离线、无内置账号。
- 文件：`run_web.bat`、`run_web.py`、`docclean/web/`、`requirements-web.txt`、`requirements-web-dev.txt`、`Dockerfile`、`.dockerignore`、`docs/Web使用与Linux部署.md` 及 `docs/images/web/` 七张真实浏览器截图。Linux 运行不装 PySide6。
- 新工作流 `test-linux-web` 与现有 `test-windows` 并行：Ubuntu 上安装仅 Web 依赖，跑 14 个 Web API/入口/PDF 页图测试，再真实 `docker build` 和运行容器 `/api/health`+静态页 smoke。本机 260 passed, 2 skipped, 10.07 s（初版 Web 提交时；表单版式修复后为 282 passed, 2 skipped, 7.69 s）；本机未装 Docker，容器构建由 runner 实测；真实内网 Qwen/MinerU 仍需用户配置后验证。
- 发布安全：`Dockerfile` 非 root（UID 10001）；上传默认上限 512 MB；同源检查、CSP、路径越界拒绝；配置/任务数据在挂载卷 `/data`，不入库；Web 设置页不收 API Key，用服务环境变量（`DEEPSEEK_API_KEY`/`MINERU_API_TOKEN`，千问可选 `DOCCLEAN_API_KEY`），Linux 不用 Windows DPAPI；guard/security>1 的逐文件远程批准仍生效。
- **旧 v1.0.0 Release/资产和本机旧 dist 不含 Web 版、2026-12-29 的默认公开/模板尾/guard/中文序号修正。** 本轮遵循不重建本地 EXE 的约定。最新 `main` 的 [CI run 52574505503](https://github.com/Superdong6/docclean-studio/actions/runs/52574505503) 已 **success**（commit `e9c1dd4`）：Windows job 为 262 passed；Linux Web job 为 11 passed，Docker 构建与容器 smoke 也通过。是否打新版本标签尚未执行；Web 部署以 `main` 源码 + 新依赖安装说明为准。


- **2026-12-30 后续质量整改（源码，未重打包）**：新增 11 项回归（合计 271 passed, 2 skipped, 8.03 s）；修复旧式目次逐条换行、目次/页眉干扰标题/引用标准/英文题名提取、HTML 表格 rowspan/colspan 占用、表内多条注记换行与无横线表头识别；Web 左栏 PDF 记录改同源 iframe 预览原 PDF（仅 `?inline=1` GET/HEAD 例外，其它响应仍 CSP+DENY）。已用历史 HJ1175 旧 raw 做内存复跑并用 headless Edge 查看原 PDF 页；旧任务结果未自动改，需要重处理原始文件。本轮未改旧 EXE/dist/v1.0.0 资产；下一轮 CI 以推送后的 Actions 为准。
- **2026-12-30 表头/表尾表单字段修复（源码，未重打包）**：政策统计表的表号、制定机关、批准文号、填报单位、有效期至、单位负责人、填表人等字段不再被 OCR 拼段合并；每字段独占一行（两尾随空格硬换行），不生成关键词/不请求模型；同一行粘连字段按保守标签拆分；Validator 不误报缺词并把表头表尾列为人工对照原表。新增 `tests/test_policy_form_fields.py` 3 项，全量 274 passed, 2 skipped, 14.21 s；桌面和 Web 都通过同一 Cleaner 与 Validator 生效。旧服务需重启、原文件需重新处理，旧任务不变。
- **2026-12-30 MinerU 表单版式 GFM 还原（源码，未重打包）**：新增 `docclean/form_layout.py`，按 MinerU `layout.json` 的段落/表格脚注 bbox 把政策统计表的两列表头、三列表尾配回空间顺序，用空白表头 GFM 表与单元格 `<br>`，仅重排原文、不改字；无布局数据/歧义则保留逐行并标记待复核；转换在写缓存前恢复，`CONVERSION_ROUTE_REVISION = mineru-form-layout-2026-12-30`。桌面和 Web 共用 Cleaner/Validator/markdown_preview；新增 8 项回归，全量 282 passed, 2 skipped, 7.69 s。真实政策 raw 只读内存复跑恢复 28 个两列表头、20 个可恢复表尾、48 个 GFM 布局表（raw 101441→103124）；其中 16 个三列表尾、4 个表尾只识别到两字段按两列并警告、8 个表尾识别不足保留逐行并警告（缺失字段不编造，共 12 条警告）；修复 `\_市` 转义下划线漏识别导致跨表串行并加回归。未改旧任务、未重建 EXE/dist/v1.0.0，需重启服务并重新处理原文件。

- **2026-12-31 HTML 表单/表格与 Web 联动（源码，未重打包）**：政策统计表的 MinerU 版面恢复由 GFM 改为内联 flex HTML：两列表头、表尾多字段同一行，不生成完整 `<html>` 文档壳，不改字；Qt 预览时才回退为无边框兼容表。所有内容表仍是 HTML，新增 `docclean-table` 只对外围单元格写入去边框样式，内格线由共享 CSS 提供。调查制度类标题优先归 policy，元数据可从表头 `批准文号`/`制定机关`（含 `下发部门` 标签）取证，并截断 HTML 标签防止“来源”等相邻字段混入。超过 512 字的正文与编号列表条目按句边界均匀分段，每段复用同一主题关键词；单句超限保留并警告。清洗后没有正文引用的 MinerU 表格截图移出成果 `images/`，原件留在任务 `audit/unreferenced-images`，不再作为逐张复核项。Web 左栏改为服务端 `pypdfium2` 逐页 PNG（页尺寸接口、页图缓存、PDFium 串行锁），与右侧预览按比例双向联动，可关闭并记忆偏好；`requirements.txt`/`requirements-web.txt` 增加 `pypdfium2`，Linux CI 增跑 PDF 页图测试。新增 6 项清洗/元数据规则、1 项页图渲染和 1 项 Web 联动壳回归，全量 290 passed, 2 skipped, 7.96 s；真实政策样本隔离复跑和 Edge headless 63 页联动验证见 `测试结果.md` 第 38 条。推送后的 [CI run 52900915206](https://github.com/Superdong6/docclean-studio/actions/runs/52900915206) 已通过：Windows 292 passed、Linux Web-only 14 passed，Docker 构建与健康检查成功。旧任务不自动迁移，需重启服务并用原文件重新处理；未重建 EXE/dist/v1.0.0。

## 历史公开状态（2026-12-22）

- 公开仓库：<https://github.com/Superdong6/docclean-studio>（Public，默认分支 `main`）
- 所有者：[Superdong6](https://github.com/Superdong6)；首次公开提交：`720f374`（Initial public release of DocCleanStudio）
- Actions：[CI](https://github.com/Superdong6/docclean-studio/actions/workflows/ci.yml) 在 Windows runner 上跑完整 pytest；[Windows release](https://github.com/Superdong6/docclean-studio/actions/workflows/release-windows.yml) 在 `v*` 标签构建 onedir EXE 并上传 GitHub Release。发布与下载链接以 [Releases](https://github.com/Superdong6/docclean-studio/releases) 页面为准。
- 已设置英文 About 简介与 12 个 Topics；MIT License。GitHub Pages 未单独启用，离线操作手册是仓库内的 `docs/操作手册.html`，也可下载后用浏览器打开。
- 实际验证（2026-12-22）：[CI run 51000384958](https://github.com/Superdong6/docclean-studio/actions/runs/51000384958) 为 **success，239 passed in 14.30 s**（Windows runner 可写项目外临时目录，本地跳过的 2 项也会运行）；第一次 CI 暴露并修复了 `tests/test_external_output_dir.py` 中只在该 runner 上运行的原件文件名断言（按 `base_name` 改名），修复在 `cbd48de`，之后 CI 绿色。
- [v1.0.0 Windows Release](https://github.com/Superdong6/docclean-studio/releases/tag/v1.0.0) 已发布（[release run 51000713306](https://github.com/Superdong6/docclean-studio/actions/runs/51000713306) 成功，3m52s）：`DocCleanStudio-windows-x64.zip` 88,140,371 B / SHA-256 `49b3b01813d727a9f38771110a1b0b9a89708e6971b9b8abe1acffabe4906f34`；`SHA256SUMS.txt` 98 B。已匿名下载两件、核对 SHA-256、校验 ZIP（1,147 条目，唯一顶层 `DocCleanStudio/`，testzip 无错误），解压 EXE 的 `--help` 与 `doctor` 均退出 0。
- 当前本机测试是 **237 passed, 2 skipped, 10.13 s**；差异来自上述 2 个需要真实写项目外目录的测试只在 runner 上运行。真实 MinerU/DeepSeek/本地千问的联网质量仍需各自配置后验收，CI 的模型/MinerU 调用均为本地 fake/模拟 HTTP。

## 1. 建议的仓库基本资料

**仓库名（建议）**：`docclean-studio`

**中文简介（GitHub About，≤ 350 字符）**：

> Windows 文档净化工作台：批量将 Word/PDF 转为 Markdown，按规则清洗标题、段落、关键词、公式、表格与图片，自动质检并支持人工复核。支持 MinerU 官方云/本地 HTTP/CLI、DeepSeek 与本地 OpenAI 兼容千问；产物默认只保留清洗 MD、原格式原件和 images。

**English description (About)**：

> A Windows desktop workbench for batch Word/PDF → Markdown conversion, rule-based cleaning, evidence-backed metadata and keywords, auditable quality review, and three-file knowledge-base-ready output folders. Supports official/local-HTTP MinerU, DeepSeek and an OpenAI-compatible local Qwen endpoint.

**Short tagline / README opening**：

> 本地留存、过程可查、原文有据的文档净化工具。 / Local-first, auditable document cleaning for Windows.

**Topics**：`windows`, `pyside6`, `document-conversion`, `markdown`, `mineru`, `deepseek`, `qwen`, `openai-compatible`, `ocr`, `document-cleaning`, `quality-assurance`, `chinese-documents`

**README 展示顺序建议**：中文 README.md（默认）→ README.en.md → 操作手册截图 → 功能/输入输出 → 快速开始 → 切换 MinerU 与模型 → 隐私 → 测试 → 许可证。GitHub 仓库首页会自动显示 `README.md`；英文用户从顶部的中英文链接切换。

## 2. 当前公开文档

- `README.md`：中文完整说明、依赖、设置、CLI、过程资料、故障排查、MIT 许可。
- `docs/部署与发布.md`：Releases 下载、SHA-256 校验、源码部署、CI 与 Windows Release；已补 Web 版/Linux Docker job 的说明。
- `README.en.md`：English overview, quick start, backends, output contract, privacy, tests, repository map.
- `docs/Web使用与Linux部署.md`：浏览器 Web 版使用、截图、安全检查、Ubuntu systemd/Nginx、Docker、API 与验证记录；`docs/images/web/` 为七张真实 Edge 浏览器 E2E 截图（含同源原 PDF 预览）。
- `docs/操作手册.md` + `docs/操作手册.html`：10 张编号截图，含本地/内网千问与 HTTP MinerU 切换界面；从导入到成果、人工复核、过程资料位置。HTML 是完全自包含的离线手册。
- `docs/处理流程说明.md`：实现细节、路由、隐私门限、失败策略与当前验证状态。
- `测试结果.md`：最近一次全量测试和环境边界。
- `examples/README.md`：离线示例的输入、三项成果和历史过程资料。
- `docs/GitHub发布说明.md`：本文件。

内部方案评审 `docs/同行方案评审-Docclean.md` 不属于公开文档，已加入 `.gitignore` 并脱敏内网地址；不要强制加入公开仓库。

截图为公开样例（《中华人民共和国测绘法》）的离线演示，不含真实用户材料或个人路径；新设置页截图如需更新，请用公开样例重新生成，勿截入本机用户名、API Key、内部服务地址或真实成果。

## 3. 上传前隐私与安全检查（必须）

1. **只提交程序源代码和公开文档**：`docclean/`、`tests/`、`docs/`、`examples/`、`packaging/`、`requirements*.txt`、`pyproject.toml`、`pytest.ini`、`run.bat`、`run_app.py`、`run_web.bat`、`run_web.py`、`requirements-web*.txt`、`Dockerfile`、`.dockerignore`、`.github/`、`README.md`、`README.en.md`、`测试结果.md`、`.gitignore`。不要提交真实用户材料、旧成果、内部评估、旧 zip/EXE 或本机 settings。
2. **不得提交**：`.venv/`、`.tmp/`、`build/`、`dist/`、`交付/`、`结果/`、`测试/`、`云南大学…`、`DocCleanStudio/`、`DocClean-colleague/`、`ccyy/`、`acl-recovery/`、`docs/同行方案评审-Docclean.md`（内部评审）等本地数据。`.gitignore` 已扩展这些目录及 `.zip`、`.log`、`.env`、`settings.json`、`qwen_secret.bin`、旧缓存目录；仍须用 `git status --short` 逐项检查，不要盲目 `git add -f`。
3. **敏感值与内网地址**：当前仓库源码默认地址是 `http://127.0.0.1:8093`、`http://127.0.0.1:18000/v1` 占位，不应放入团队内网 IP、真实账号密码、含用户名密码的 URL、`sk-…` Key、`MINERU_API_TOKEN` 或 DeepSeek 用量记录。密钥只应存在环境变量、系统凭据库或 DPAPI 文件。
4. **测试截图**：检查 `docs/images/` 和 `docs/操作手册.html` 的嵌入图没有本机用户名、浏览器历史、任务栏/聊天窗口、真实文件名或凭证。截图应是干净的窗口图，不是整个桌面截图。
5. **依赖与大文件**：确认没有误提交 `.exe`、大 zip、private venv、模型权重。示例只保留小型公开样例和过程资料演示。
6. **许可证**：本项目采用根目录 `LICENSE` 中的 MIT License（Copyright © 2026 DocClean Studio contributors），README 中文/英文版均已链接。第三方依赖保持各自许可证；不要删除 `LICENSE` 或版权声明。

## 4. 初始化并本地检查

在工作区根目录打开 PowerShell（先关闭任何占用目录的程序；不要在仍有敏感文件的目录里直接 `git add .`，先确认 `.gitignore` 生效）：

```powershell
git init
git branch -M main
git add .
git status --short
git diff --cached --stat
```

再查已暂存文件里是否混入本机数据、压缩包、密钥或内网地址（应当无命中或只有占位示例）：

```powershell
# 1) 不应有本地数据/构建/密钥类文件
git ls-files | Select-String -Pattern '(^|/)(\.venv|\.tmp|build|dist|交付|结果|测试|DocCleanStudio|DocClean-colleague|云南大学|ccyy|acl-recovery)(/|$)|\.(zip|log|bin|exe|pyc)$'

# 2) 不应出现团队实际内网地址或密钥样式（占位 127.0.0.1 可保留）
git grep -n -I -E '10\.62\.|sk-[A-Za-z0-9]{16,}|api[_-]?key\s*[:=]\s*[A-Za-z0-9]{20,}|https?://[^/[:space:]:@]+:[^/[:space:]@]+@'

# 3) 确认没有纳入旧打包产物或本机配置目录
Test-Path '.venv'; Test-Path 'dist'; Test-Path 'DocCleanStudio'; Test-Path '交付'
```

若 `git status` 出现上述目录或真实文件，先修订 `.gitignore`/移出暂存区，不要推送。`git add .` 暂存后若发现误加，可用 `git rm --cached <路径>` 取消暂存（不要用 `git reset --hard` 清掉本地工作）。

## 5. 提交、创建公开仓库并发布可下载版本

1. 仓库所有者在本机用 `gh auth login` 登录自己的 GitHub 账号（OAuth 浏览器/设备码；不要把 token 粘到 Issue、聊天或仓库）。首次创建公开仓库可以用 GitHub CLI：

```powershell
git branch -M main
git commit -m "Initial public release: DocClean Studio 1.0.0"
gh repo create docclean-studio --public --source=. --remote=origin --push --description "A Windows desktop workbench for batch Word/PDF to Markdown cleaning and quality review"
```

也可以在 GitHub 网页新建空公开仓库，再 `git remote add origin https://github.com/Superdong6/docclean-studio.git` 和 `git push -u origin main`。
2. 打开仓库 Settings → About，粘贴上面的中文/英文简介与 Topics；Visibility 确认为 Public。
3. `push` 到 `main` 会触发 `.github/workflows/ci.yml`：在干净的 `windows-latest` runner 上执行 compileall 与完整 pytest。先确认 CI 绿色。
4. 发布下载版：推送版本标签（例如 `git tag -a v1.0.0 -m "DocClean Studio 1.0.0"` 后 `git push origin v1.0.0`）。`.github/workflows/release-windows.yml` 会先测试，再重建 onedir EXE，生成 `DocCleanStudio-windows-x64.zip` 与 `SHA256SUMS.txt`，并发布到该标签的 GitHub Release。也可在 Actions 页面手动触发 workflow_dispatch 得到 artifact（不会发布 Release）。
5. 打开 Releases 检查附件名、文件大小与 SHA-256，再在匿名/未登录浏览器确认可以下载。把 Release 链接或仓库地址发给大家；详细用户步骤见 [部署与发布](部署与发布.md)。
6. README 的截图、相对链接和 HTML 手册都按仓库相对路径引用；推完后检查 GitHub 页面的渲染预览以及 `docs/操作手册.html` 的打开效果。不要附带旧的 `dist/` 或旧 `交付/` 压缩包作为最新版本。
7. 若 CI/Release 失败，在该次运行日志里定位后修复并提交新提交/新标签（不要移动或覆盖已经发布的同版本标签）；失败时不要把本地未验证压缩包冒充 CI 产物。

## 6. 对外介绍可用文案（短版）

**中文**：DocClean Studio 是面向 Windows 的文档净化工作台，适合需要把大量 Word/PDF 原文转成可读 Markdown、再按项目规范整理进知识库的团队。它把转换、结构清洗、元数据/关键词建议、自动质检和人工复核串成可追溯流程；所有改动保留原文、修改后文本和理由，模型只给候选，不整篇改写原文。默认成果只保留清洗 Markdown、原格式文件和 images；质检报告、清洗记录、元数据证据和转换日志在独立过程资料区可查。

**English**：DocClean Studio is a Windows desktop workbench for turning batches of Word/PDF documents into cleaned, reviewable Markdown. It combines conversion, rule-based structure cleaning, evidence-backed metadata and keywords, automated checks, and a human review loop. Every repair is recorded with its original text and reason; AI models only suggest candidates and never rewrite the full source. A result folder contains only cleaned Markdown, the untouched original, and images, while reports, cleaning logs, metadata evidence and conversion logs remain available in a separate process-materials area.

**边界声明**：不宣称“完全与原文一致”，不替代官方版本/有效性核验；扫描 PDF 的 OCR、表格合并、公式、藏文/少数民族文字仍需人工复核；真实模型质量受所配置服务影响。公开仓库不包含 API Key，也不包含任何用户文档。
