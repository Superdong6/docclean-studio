# 示例：法律法规文档的本地清洗与质检

本目录是一份可直接复现的示例，展示程序如何从**原始 DOCX** 生成仅含清洗 Markdown、原始文件和 images 的成果文件夹。质检报告、清洗记录、`metadata.json`、转换日志和缓存/台账另存在可查的**过程资料区**，不进入成果夹；默认不生成 ZIP。

## 输入

- `input/sample.docx`：模拟的《中华人民共和国测绘法》摘录，包含：
  - 正文标题、发布单位、发布日期、修订说明；
  - “第一章 总则”“第一条”“第二条”等标题/条文结构；
  - 表格“表1 测绘基准一览表”；
  - 图片“图1 测绘示意图”；
  - 全角/半角符号、`± ≤ ≥ ∑ ∫ α β` 等特殊符号和藏文片段。

## 生成命令

在项目根目录执行（公开示例 DOCX；离线、禁用云端，DOCX 走内置解析器）。用 `DOCCLEAN_PROCESS_DIR` 把本次示例的辅助资料写到本目录的 `process_materials/`，以免混进其他批次的过程资料区：

```powershell
$env:DOCCLEAN_PROCESS_DIR = (Join-Path $PWD 'examples\process_materials')
.\.venv\Scripts\python.exe -m docclean process examples/input/sample.docx -o examples/output --category law --security 1 --offline --no-mineru-cloud
```

## 输出

默认成果只有三类（`examples/output/` 的实测树）：

```text
examples/output/
└─ TD112-1-20170427-中华人民共和国测绘法/
   ├─ TD112-1-20170427-中华人民共和国测绘法.md
   ├─ TD112-1-20170427-中华人民共和国测绘法.docx
   └─ images/
      └─ 中华人民共和国测绘法-图1.jpg
```


> 说明：`process_materials/` 与 `work` 内的 JSON/报告是生成当时的快照，里面保留的绝对路径（如 `D:\qx\...`）只是证据，不一定能在别的目录直接打开；迁移仓库后请按上方命令重新生成示例。

- 命名：分类号 `TD112`（法律法规）+ 密级 `1`（公开）+ 发布日期 `20170427` + 正文标题。
- Markdown 前部是法规元数据（中文名称、英文名称、发布日期、实施日期、发布单位、修订状态、适用范围、引用标准、密级；末项“密级：公开”来自默认值，来源为 default，不伪造原文证据），之后是正文；条文编号独立为二级标题，关键词单独一行。
- 表格已转换为 HTML，带 `<caption>`；同一标题下的普通正文段之间以段尾两空格衔接，不插空行；各级标题下都有单独一行的概括性关键词。
- 图题关键词不含图号（`**测绘示意图**`），图片仍使用相对路径 → `images/中华人民共和国测绘法-图1.jpg`。
- 默认直接交付成果文件夹，不在 `examples/output/` 生成同名 ZIP；显式 ZIP 导出只保留给兼容脚本且同样只含上述三类。全部 MinerU 图片都会保留；未引用的只提醒人工复核，不再删除。
- **不生成于成果夹的辅助资料**（本次示例位于 `examples/process_materials/work/20261229-230420/jobs/001-sample/audit/`）：`质检报告.md`（检查范围与带行号问题）、`清洗记录.md`（原文/改后/理由）、`metadata.json`（值/证据/置信度）、`转换日志.log`（转换耗时与退出摘要）。

## 质检结论

示例报告结论为 **需人工复核**，未通过 0 项，需复核 5 项：

1. 法律法规版本/有效性待核查（程序不判断现行有效或废止）。
2. 原始文件名 `sample.docx` 与正文标题相似度 0%，提示确认命名。
3. 实施日期原文未提供，字段为空，提示补充或确认。
4. 适用范围原文未提供，字段为空。
5. 引用标准原文未提供，字段为空。

元数据表同时给出每个字段的值、原文证据和置信度；默认公开的密级明确标为默认值、不伪造证据，也不列作问题；报告末尾列出“无法自动确认的部分”，不会声称与原文完全一致。

## 智能体示例

同一份输入也可用智能体模式生成待复核队列和批次指标（离线、仅本地解析）。沿用上面设置的 `DOCCLEAN_PROCESS_DIR`：

```powershell
.\.venv\Scripts\python.exe -m docclean agent examples/input/sample.docx -o examples/agent_output --category law --security 1 --offline --no-mineru-cloud
```

- `examples/agent_output/TD112-1-20170427-中华人民共和国测绘法/`：同样仅含 MD、原始 DOCX、`images/`（是否通过以过程资料区报告为准）。
- `examples/process_materials/work/20261229-230421/`：`batch.json`、`批次指标.json`（逐篇状态、缓存命中、续跑、DeepSeek 发送字数等）、`review/索引.md` 与 `review/索引.json` 等待复核队列，以及 `jobs/001-sample/audit/` 四类辅助。
- `examples/process_materials/cache/`：转换缓存与续跑台账。保留该目录并再次运行加 `--resume`，规则未变化的文件会直接复用成果。**这些都不在 `examples/agent_output/` 成果根下。**
- 如果要查看 GUI 中“打开质检报告/打开过程资料”的数据，示例记录在 `examples/process_materials/work/.../jobs/001-sample/record.json`，其中 `audit_dir` 指向相应 `audit` 目录；正常使用时这些由程序自动管理。

## 说明

- 该 DOCX 由项目测试脚本生成，仅用于演示；其中的日期、发布单位等为示例数据，不代表真实法律文本的权威版本。
- 示例用上面的命令（带 `--offline --no-mineru-cloud`）生成：未调用 MinerU 或 DeepSeek，未上传任何文件；DOCX 由 python-docx 本地解析，分类、元数据与关键词均使用本地规则。图形界面中对应勾选“完全离线”。
- 本次转换日志记录工具 python-docx 1.2.0、Markdown 行数 33 和图片资源 1；`batch.json` 的 `cloud_uploads` 为空，未生成 `MinerU上传清单.json`。
- 过程资料默认根为 `%APPDATA%\DocCleanStudio\process\`（或配置目录的 process 子目录），示例特意用 `DOCCLEAN_PROCESS_DIR` 独立保存；界面“清理任务缓存”会清过程资料，不影响成果 MD/原件/images。
