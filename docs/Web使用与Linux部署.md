# DocClean Studio Web：使用说明与 Linux 部署

更新：2026-12-30。本文适用于当前源码（`main`）的浏览器版；旧的 v1.0.0 Windows Release 和旧 `dist/` 不包含 Web 版，也没有使用过时的打包 EXE 冒充 Web 部署。

## 1. 定位与边界

Web 版是同一套 `docclean` 内核的新交互层：FastAPI 提供本地 HTTP API，浏览器前端负责上传、队列、对照编辑、复核和下载。它**不复制规则**，而是调用现有的预检、转换、清洗、元数据、关键词、Validator、复核与打包代码；因此桌面版已有的证据元数据、清洗记录、17 项质检、逐文件敏感性批准、本地千问/DeepSeek 与官方/本地 HTTP MinerU 配置继续生效。

- 同事原来的 Web 实验工程（`DocClean-colleague/Docclean-main`）保持原样，不是新 Web 的运行依赖。
- 新前端为本地静态文件，无外部 CDN、无在线字体；API 只监听 `127.0.0.1:8765`，默认面向一个人的本机或可信内网单团队。
- **没有内建账号、权限或公网防滥用体系。** 不要直接暴露到互联网；需要给团队使用时，请放在已有认证、TLS、限流的反向代理或内网 VPN 后面。
- 这是单进程、单后台工作线程的本地工作台。不要给 uvicorn 配多个 worker：任务队列、取消和单文档编辑的串行性都保存在进程内。

## 2. Windows 启动

在仓库根目录（已有 `.venv`）：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-web.txt
.\run_web.bat
```

等价命令：`.\.venv\Scripts\python.exe -m docclean.web`；随后打开终端打印的地址（默认 <http://127.0.0.1:8765/>）。首次启动默认不打开旧工程，也不要求 PySide6；`requirements-web.txt` 只安装网页所需依赖。要同时跑桌面版，仍按主 README 安装 `requirements.txt` 并使用 `run.bat`。

常用选项：

| 选项 | 默认 | 说明 |
|---|---|---|
| `--host` | `127.0.0.1` | 只监听本回环地址；改成 `0.0.0.0` 前先读第 4 节 |
| `--port` | `8765` | 可用 `--port 8876` 避开占用 |
| `--data` | 配置目录下的 `web` | Web 数据根目录：任务、上传、成果、过程资料、设置 |
| `--no-browser` | 关 | 启动后不自动打开浏览器（服务器/测试常用） |
| `--version` | — | 打印版本退出 |

也可 `python -m docclean web --no-browser --port 8876`。环境变量 `DOCCLEAN_WEB_HOST`、`DOCCLEAN_WEB_PORT`、`DOCCLEAN_WEB_DATA` 是对应的默认值；命令行参数优先。默认上传总量上限 512 MB，可由服务进程的 `DOCCLEAN_WEB_MAX_UPLOAD_MB` 修改；超过上限返回 413。

## 3. 浏览器工作流

### 3.1 上传、预检、提交

![Web 上传与预检](images/web/01-upload.png)

1. 首页点“选择文件”，或把 DOC、DOCX、PDF、TXT、MD、ZIP 拖入虚线框；可一次上传多个文件或一个 ZIP。上传接口把文件限量流式写入数据目录，ZIP 仍走原来的安全解压（路径穿越、符号链接、压缩炸弹防护）。
2. 上传只创建草稿并运行预检：是否可打开、大小、页/段、重复、警告与敏感性命中标签。页面上显示原始文件名，预检不会自动开始清洗。
3. 选择文档类别（默认“法律法规”）、密级（默认 1 公开）、可选领域；**完全离线默认勾选**。取消完全离线后，还要按需勾选“辅助模型”“MinerU 解析”；知识库树目录可选。
4. 敏感性预检命中时，页面列出文件及标签并要求逐文件明确勾选，未勾选文件保持本地；界面不会回显命中的原文。非公开批次 / 密级 2–4 也同理，未在逐文件授权行列出的文件不会发到远程。
5. 点“开始处理”。提交后页面进入任务详情，可刷新/返回任务列表；浏览器关闭不终止后台任务。

### 3.2 任务、进度和重新进入

- 左侧是任务列表，按创建时间倒序；每个任务显示状态（排队/运行/完成/失败/中断）、创建时间和文件数。
- 任务详情显示进度条、阶段（预检→转换→分类→元数据→清洗→命名→质检→成果目录检查）、日志、四个结果计数。生产任务在服务端一个后台线程顺序运行，日志保存在任务索引，刷新页面后能继续查看。
- “取消任务”请求在下一阶段边界生效，已完成文件保留。取消或失败的记录可以重试：回到“新建任务”重传该原文件（平台不做历史输入自动重发，防止误解为已成功）。
- 服务重启后，上次运行中的任务被标为“中断”，不会假装完成或自动续跑。

### 3.3 三列对照与在线编辑

![Web 三列清洗对照](images/web/02-compare.png)

- 任务完成后点击“处理文件”中的记录，自动选中“清洗对照与预览”：PDF 记录左栏由服务端按页渲染原始 PDF 为 PNG（带页图序号和“新窗口打开 PDF ↗”），其它类型左栏是只读的原始解析文本（带行号）；中列为清洗后的 Markdown（带行号、可编辑）；右列为服务端渲染预览（标题、关键词、HTML 表格、图片和公式）。左栏与右栏按滚动比例双向联动，可在工具栏用“左右联动滚动”关闭；连续滚动时标题显示当前页。
- 点左/中位置可查看对应文本；中列编辑会标记“有未保存修改”，工具栏“保存并重新质检”才真正写入；未保存时切走会提示。撤销按钮恢复最近保存版本。
- “保存并重新质检”将修改后的 Markdown 写回该任务的成果 MD，并让该记录重新走 Validator：会刷新过程资料中的质检报告、清洗记录和单文件下载内容；不会改原始文件，也不会悄悄改变其它记录。
- 预览含 HTML 表格、图题和经 mathtext 排版的公式；预览由后端按清洗块生成，再经过白名单清洗。PDF 左栏由 `pypdfium2` 服务端渲染原页图片（页数和每页尺寸由接口返回，宽度可调，缓存写入任务 audit，不进成果目录）；非 PDF 左栏仍显示带行号的解析文本。它不等同于桌面版 QPdf 控件，也不做 OCR；页图只是原始页面的视觉预览。

![Web 对照左栏显示原始 PDF 页面（历史 iframe 版）](images/web/07-pdf-preview.png)

> 图 07 是 2026-12-30 iframe 版本的历史截图（浏览器显示 1/13 页）。2026-12-31 起左栏改为服务端页图，与本图的外观和交互不同；该记录仍是整改前成果，要得到新规则结果需重新处理原始文件。

![Web 编辑后实时预览](images/web/03-edit-live.png)

### 3.4 元数据、关键词、复核

- “元数据”页每条有字段、值、原文证据、置信度、来源/标记。改值后点“保存元数据并重新质检”；人工编辑是来源 `人工编辑`，不等同于原文证据，重新质检也不再对人工值虚假要求原文证据。尚无证据的空值可以保留。
- “关键词”页每条可改，清空一行等于删除该关键词；保存后重新质检，关键词位置与覆盖率在质检报告中更新。
- “质检报告”列出级别、位置、检查项、问题、建议；勾选某一行后点“人工确认选中项”，再点“重新质检”会写回确认状态并生成新报告。问题不会因人工确认简单消失，仍会标注已确认。
- “资料与图片”列 metadata.json、清洗记录、质检报告、转换日志与原始文件的下载链接，以及成果 `images/` 的缩略图及图名；图片自然宽度为 0 会显示失败提示。

![Web 质检报告与人工确认](images/web/04-findings.png)

### 3.5 下载与数据保留

![Web 过程资料与图片](images/web/05-artifacts.png)

- 每条记录右上“单文件 ZIP”下载该记录的**成果包**：清洗后的 `.md`、原格式原始文件、`images/`；不把 metadata.json 等过程资料混进成果。
- 任务右上“下载全部成果 ZIP”打包该任务所有已生成记录的成果文件夹。ZIP 由 `write_zip` 生成在数据目录 `downloads/`，仅按需导出，不是默认产物；任务本身仍写成果文件夹。
- 过程资料位于数据目录 `work/<batch>/jobs/.../audit/`，页面提供只读下载（不显示服务器绝对路径）。
- 数据持久化在 `--data`：settings.json、uploads、drafts、jobs、work、outputs、downloads。清理前先停服务、备份需要的目录；**不要删除他人目录**。Web 设置页不提供一键清空全部任务，这是本轮刻意保守的范围。

![Web 任务列表与再次上传](images/web/06-upload-again.png)

## 4. 安全与隐私

- **默认只绑定回环地址**，不监听局域网。若监听 `0.0.0.0` 或放到反向代理后，先确认服务访问者可信。程序没有账号系统；公网暴露不是支持的使用方式。
- 所有写 API 有同源检查：带 `Origin` 的请求要求与 `Host` 相同，并拒绝 `Sec-Fetch-Site: cross-site`；没有 CORS 通配。反向代理必须保留原始 `Host`，例如 Nginx 写 `proxy_set_header Host $host;`，不要把上游改成内部主机而使合法浏览器请求被 403。
- CSP 禁外部脚本/外部连接，默认 `frame-ancestors none` 且 `X-Frame-Options: DENY`；仅原 PDF 的同源 `GET/HEAD .../original?inline=1` 响应为例外（用于新窗口打开原始 PDF）：`Content-Disposition: inline`、`X-Frame-Options: SAMEORIGIN`，不加带 frame-ancestors 的 CSP；其它响应仍 DENY+CSP，不能被第三方嵌入。对照左栏的逐页图片走同源 `<img>` 和 `/original/pdf`、`/original/pages/{page}`，不依赖 iframe。上传上限按字节计算（默认 512 MB），非上传 API 的请求体限制 16 MiB；响应加 `nosniff`、`Referrer-Policy: no-referrer` 与 `/api` 的 `no-store`。静态资源无外部 CDN。
- ZIP 超过限制、路径穿越、符号链接、数量/解压体积炸弹由核心解压层拒绝；API 的文件名和 ID 走白名单或路径边界检查（包括图片、manifest、成果下载）。
- **Web 设置页不接收也不回显任何 API Key**。请由服务管理员通过进程环境变量提供：`DEEPSEEK_API_KEY`、`MINERU_API_TOKEN`，本地千问若需要鉴权则 `DOCCLEAN_API_KEY`。不要写进 HTML、URL、settings.json、命令日志、截图或 `.env` 提交记录。修改环境变量后重启服务。密钥不写入报告或结果；服务错误会对密钥脱敏。
- Windows 桌面的 DPAPI 加密凭据文件不可移植到 Linux；Linux 部署推荐环境变量（由 systemd `EnvironmentFile` 或容器 secret 提供），不要把 Windows 配置目录里的密钥文件复制到服务器。
- 默认 `完全离线` 勾选：不发任何远程请求。取消离线且勾选 MinerU 时，公开（1 级）Word/PDF（含旧 DOC）的**原文件**按所选服务发送；辅助模型只接收解析文本片段，不会收到原文件。命中敏感性 guard 或批次密级 2–4 必须逐文件批准后才可发送；未批准就本地处理。远程模型只提供结构化候选，不能改写原文；结构不合规或未通过证据校验的候选会被丢弃。
- 历史版本对本机/内网服务的验证用了假 HTTP 与真实浏览器离线 E2E，未发起真实 DeepSeek、千问或 MinerU 的付费/网络请求。上线前用公开示例文件自测一次自己的服务。

## 5. Linux 裸机部署（推荐单进程 systemd）

### 5.1 准备虚拟环境

Linux 上不要装 PySide6；Web 专属依赖在 `requirements-web.txt`。建议 Ubuntu 22.04/24.04 或 Debian 12，Python 3.11/3.12，64 位。例：

```bash
sudo useradd --system --create-home --home-dir /opt/docclean --shell /usr/sbin/nologin docclean
sudo mkdir -p /opt/docclean/app /var/lib/docclean-web
sudo chown -R docclean:docclean /opt/docclean /var/lib/docclean-web
sudo -u docclean git clone https://github.com/Superdong6/docclean-studio.git /opt/docclean/app
cd /opt/docclean/app
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements-web.txt
.venv/bin/python -m docclean.web --host 127.0.0.1 --port 8765 --data /var/lib/docclean-web
```

若不能访问 GitHub 或内网源不可用，把仓库代码/离线 wheelhouse 复制到 `/opt/docclean/app` 再安装。可能还需要系统字体（fontconfig）和编译工具；官方 `python-docx`、`pypdf`、`pypdfium2`、`Pillow`、`lxml`、`matplotlib` 通常有 manylinux wheel。安装失败请先看 Python 版本和 pip 网络,不要急改 requirements 里的版本上限。

文件转换在 Linux 同样遵从中枢策略：要求远程 MinerU 时无需本机安装；明确本机转换时，PDF（和旧 .doc）需要 PATH 上有可用 MinerU CLI，`.docx` 本地解析使用 python-docx。XLS/RTF/扫描图片 OCR 不在本轮 Web 范围；需要 OCR 的扫描 PDF 请配置 MinerU 服务。

### 5.2 systemd 单元（示例）

`/etc/docclean/docclean.env`（root:docclean 640 或 root:root 600；不要把真实密钥写进本文或仓库）：

```ini
DEEPSEEK_API_KEY=
MINERU_API_TOKEN=
# 本地千问需要 Bearer 时才设置：
# DOCCLEAN_API_KEY=
DOCCLEAN_WEB_MAX_UPLOAD_MB=512
```

`/etc/systemd/system/docclean-web.service`：

```ini
[Unit]
Description=DocClean Studio Web (local single-team workbench)
After=network.target

[Service]
Type=simple
User=docclean
Group=docclean
WorkingDirectory=/opt/docclean/app
EnvironmentFile=/etc/docclean/docclean.env
Environment=DOCCLEAN_CONFIG_DIR=/var/lib/docclean-web/config
Environment=DOCCLEAN_PROCESS_DIR=/var/lib/docclean-web/process
ExecStart=/opt/docclean/app/.venv/bin/python -m docclean.web --host 127.0.0.1 --port 8765 --data /var/lib/docclean-web --no-browser
Restart=on-failure
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now docclean-web
systemctl status docclean-web --no-pager
curl -fsS http://127.0.0.1:8765/api/health
```

`/api/health` 应返回 `ok: true`。日志在 `journalctl -u docclean-web -f`。只用一个 uvicorn 进程；不要加 `--workers`。若通过高并发反向代理，单工作线程会让任务排队，这符合当前单团队定位。

### 5.3 反向代理给团队使用

先用已有内网 VPN、OIDC/SSO 网关或 Apache/Nginx/Caddy 认证保护入口，再加 TLS。下面是 Nginx 最小反向代理示例（不是认证方案，需套在你的认证/网关上）：

```nginx
server {
    listen 443 ssl;
    server_name docs.example.internal;
    ssl_certificate     /etc/ssl/private/docs.example.internal.crt;
    ssl_certificate_key /etc/ssl/private/docs.example.internal.key;
    client_max_body_size 520m;
    location / {
        proxy_pass http://127.0.0.1:8765;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 1800s;
        proxy_send_timeout 1800s;
    }
}
```

代理必须保留浏览器看到的 Host / 同源。若前端与 API 不同域，当前同源校验会拒绝写请求（这是保护，不要用关闭检查来绕过）。上传或处理超大文件需同时调大代理的 body/timeout 与 `DOCCLEAN_WEB_MAX_UPLOAD_MB`。`Origin` 与 `Host` 不一致时返回 403，请修正 Host 透传而不是删保护。

### 5.4 数据权限与备份

- 系统服务用户 `docclean` 必须对 `/var/lib/docclean-web` 递归可写（上传草稿、缓存、转换、成果、下载、settings.json）。如果从 Windows 拷来旧目录，请重设 owner；不要 `chmod 777` 整个磁盘。
- 停服后备份 `/var/lib/docclean-web` 和 `/etc/docclean/docclean.env`（不是给普通用户或客户端）。恢复时保持文件权限和 UID。只迁源代码不能恢复历史任务。
- 清理：先备份并停服务，再只删除确认的 `uploads/`、`drafts/`、`downloads/`、`work/` 等数据目录；**不要拿用户目标目录作 `--data` 清理**。Web 没有桌面版设置页的日志/缓存清理按钮。
- 不能直接套桌面版 `%APPDATA%`、DPAPI 或 `run.bat`。Linux 下配置目录默认在用户 home 下，只把数据通过 `--data` 指定到 `/var/lib/docclean-web`；同时用 systemd 的 `DOCCLEAN_CONFIG_DIR/DOCCLEAN_PROCESS_DIR` 兜住其它核心缓存/过程资料。

## 6. Docker（Linux Web，无需 PySide6）

仓库根有 `Dockerfile` 与 `.dockerignore`。镜像内跑 UID 10001 的非 root 用户，依赖只有 `requirements-web.txt`，暴露 8765；入口是 `python -m docclean.web --host 0.0.0.0 ... --data /data --no-browser`（容器内 0.0.0.0 才可做端口映射，对外发布仍只绑本机回环）。

```bash
docker build -t docclean-studio-web:local .
docker volume create docclean-web-data
docker run -d --name docclean-web --restart unless-stopped \
  -p 127.0.0.1:8765:8765 \
  --env-file /etc/docclean/docclean.env \
  -v docclean-web-data:/data \
  docclean-studio-web:local
docker ps --filter name=docclean-web
curl -fsS http://127.0.0.1:8765/api/health
docker logs --tail 80 docclean-web
```

用命名卷时 `/data` 的 owner 由镜像初始化，无需手动 `chown`。若改成 bind mount，请 `chown 10001:10001 /some/host/data`（目录自身属于谁要确认）。`--env-file` 的权限要严格（例如 600，所有者 root，若 Docker 读取由 root 进程）。**不要**把密钥加进 Dockerfile、compose 文件、镜像层或 Git。升级前备份命名卷，重建镜像后先验证 `/api/health`。

Go to <http://127.0.0.1:8765/> via SSH tunnel (`ssh -L 8765:127.0.0.1:8765 user@host`) 是本机/单团队最简单的安全入口；公网暴露请用第 5.3 节的反向代理/认证。

## 7. API 约定（给脚本/二次开发）

Base URL 为 `http://127.0.0.1:8765`。核心路由：

| 方法 | 路径 | 用途 |
|---|---|---|
| GET | `/api/health` | 版本与健康 |
| GET/PUT | `/api/settings` | 非敏感设置：provider、地址、模型、MinerU 服务、安全默认值（无密钥） |
| POST | `/api/uploads` | multipart 上传（多文件）；返回 draft id/预检；总限额受 env 控制 |
| POST | `/api/jobs` | 从 draft 创建任务：类别、security、offline、使用 model/mineru、knowledge tree、逐文件 `remote_sensitive_approved` 等 |
| GET | `/api/jobs`、`/api/jobs/{id}` | 任务列表/详情（队列、日志、counts） |
| POST | `/api/jobs/{id}/cancel` | 取消 |
| GET | `/api/jobs/{id}/records/{i}` | 一条记录（原始/清洗/元数据/关键词/findings/artifacts/images） |
| PUT | `/api/jobs/{id}/records/{i}/markdown` | body `{markdown: ...}`，保存并重检 |
| PUT | `/api/jobs/{id}/records/{i}/metadata` | 元数据值更新并重检 |
| PUT | `/api/jobs/{id}/records/{i}/keywords` | 关键词数组更新并重检 |
| POST | `.../confirm` | 把所选 finding id 标为人工确认 |
| POST | `.../recheck` | 重新质检并重写报告 |
| GET | `.../images/{name}`、`.../artifacts/{name}`、`.../original`、`.../download` | 带路径边界检查的只读资源/下载 |
| GET | `/api/jobs/{id}/download` | 全部成果 ZIP（按需） |

`POST /api/settings/test-llm` 用已保存的非敏感配置发起连接检查。接口不接收或返回密钥。OpenAPI 文档关闭（`/docs` 不存在），但 `GET /api/openapi.json` 可读取 schema。二次开发请保持同源策略、大小上限、路径边界与不要新增把任意服务器路径暴露给浏览器的接口。

## 8. 验证记录与限制

- 本机完整 pytest（Windows，2026-12-31）：**290 passed, 2 skipped in 7.96 s**。两个 skip 是当前低完整性进程不能真实写项目外目录的路径测试；其余（含 14 个 Web API/入口/页图测试、11 项质量整改、3 项政策表单字段回归、8 项 HTML 表单版式回归和 6 项本轮清洗/元数据回归）通过。表单版式在桌面 QTextBrowser 与 Web bleach 预览共用同一 `markdown_preview`：Web/浏览器保留 flex HTML，Qt 渲染时改为无边框兼容表；文件里没有完整 `<html>` 文档壳。真实政策样本隔离复跑：28 个两列表头、20 个表尾（4 个两字段、8 个不足）为 HTML，0 个 GFM；31 个内容表去外框、内格线由共享 CSS 提供；发布单位与文号提取成功；42 张无引用图片由成果移入任务 audit。真实 Edge headless 另验证 63 页 PDF 页图接口与左右联动（详见测试结果第 38 条）。未做真实 50 份重跑、未调用真实 MinerU/DeepSeek/Qwen、未重建 EXE。
- `tests/test_web_app.py` 覆盖 FastAPI 安全、上传与草稿预检、队列、取消、三列预览、MD/元数据/关键词保存重检、确认、过程资料/图片/原件/ZIP 下载、ZIP 只含成果、路径越界、逐文件远程批准、设置 provider 不互相污染 URL、密钥不进响应、失败/非法 JSON 等；`tests/test_web_entry.py` 覆盖启动参数/环境、uvicorn 工厂参数与 `python -m docclean.web --help`。新增 `test_original_attachment_supports_same_origin_inline_preview_only_on_request` 覆盖：PDF 左栏识别、仅 `?inline=1` 同源 PDF 响应为 inline + SAMEORIGIN 且不设 CSP、普通原件仍 attachment + DENY、字节一致。
- 真实浏览器（Microsoft Edge headless，1600×1100，`--no-sandbox` 仅用于该沙箱验证环境）对离线示例 DOCX 完整走通：上传预检→创建→进度日志→三列预览→编辑并实时预览→保存→元数据→关键词→人工确认→重新质检→图片/资料→切回任务列表。结果：初始 5 条需人工复核；填写适用范围后原文为空的“字段为空”finding 被解决，降至 4 条，**没有出现“缺少原文证据/无证据来源”假阳性**。这是真实 HTTP + 浏览器 DOM 的验证，不含远程模型调用。另对历史 HJ1175 PDF 任务在 headless Edge 确认左栏 iframe 真显示原 PDF 1/13 页和“新窗口打开 PDF”链接（图 07；仅验证预览，旧记录不是新规则成果）。
- 真实浏览器（2026-12-31，Edge headless + Playwright，仅本机验证）打开本地 Web 的 63 页旧 PDF 任务：`#rawPdf` 为 DIV、63 个 `.pdf-page`、首图 1100×1556；把原始 PDF 滚到约 55% 时预览也到约 55%，把预览滚到约 25% 时原始也到约 25%，页标随滚动更新；取消“左右联动滚动”后右栏不再跟随；控制台错误 0。该测试只证明页图和联动，旧任务仍是整改前成果。
- CI 实测（2026-12-31，[run 52900915206](https://github.com/Superdong6/docclean-studio/actions/runs/52900915206)，提交 `55a1bc6`）：两个 job **success**，Windows **292 passed in 16.35 s**，Linux Web-only（无 PySide6）**14 passed in 2.08 s** 并实际完成 Docker 构建、容器 `/api/health` 与静态页 smoke；Linux job 已包含新的 `pypdfium2` PDF 页图测试。
- CI 实测（2026-12-30，[run 52574505503](https://github.com/Superdong6/docclean-studio/actions/runs/52574505503)，提交 `e9c1dd4`）：Linux Web-only job（不装 PySide6）**11 passed in 1.43 s**，成功构建镜像，容器 `/api/health` 返回 `DocClean Studio Web 1.0.0`，静态首页/JS 与无 Key 的 `/api/settings` 检查通过；Windows job **262 passed in 18.39 s**。首次 run 52573521659 因 requirements 未显式声明 `tinycss2` 在 collection 失败，已加入 `tinycss2>=1.5,<2` 后通过。
- 未做/边界：没有真实 DeepSeek/千问/MinerU 凭据的在线调用验证（用 fake transport 和离线文件验证）；不提供公网账号体系、多用户权限隔离或自动化任务恢复；PDF 对照左栏现由服务器端 `pypdfium2` 渲染页图（已加入 requirements，可在 Linux Web-only 环境运行），新窗口打开原始 PDF 仍由浏览器查看器显示；未在旧 EXE、v1.0.0 资源或旧 `dist/` 中重打包（按用户此前要求本轮只更新源码）。
