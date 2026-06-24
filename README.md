# LLM Wiki Markdown Ingest

一个只聚焦 DOD 的轻量实现：批量导入 Markdown / PDF / Word，解析 `[[wikilink]]` 交叉引用，把关系写入 SQLite，并生成符合 LLM Wiki 三层目录的 Markdown 知识库。

实现方式对齐 `/home/changzhaoxun/Project/llm_wiki` 的核心资料路由：原始文件进入 `raw/sources/`，每个资料生成 `wiki/sources/<source-summary-slug>.md`，从 `[[wikilink]]` 派生的知识点进入 `wiki/concepts/`，批量导入文件夹时会把子目录映射为 `wiki/collections/`，并维护 `wiki/index.md`、`wiki/log.md`、`wiki/overview.md`。

## 环境

- Python 3.10+
- Python 无第三方依赖
- PDF：需要系统安装 `pdftotext`（poppler-utils）
- DOCX：内置标准库解析，无需额外依赖
- DOC：需要系统安装 `antiword` 或 `libreoffice` / `soffice`；推荐优先上传 `.docx`

## 目录规范

初始化或首次入库后会生成：

```text
knowledge_base/
├── purpose.md
├── schema.md
├── raw/
│   ├── sources/        # 原始 MD/PDF/Word，只读
│   └── assets/         # 原始附件资产，只读
├── wiki/
│   ├── index.md        # 按类型分组的索引
│   ├── log.md          # 摄入日志
│   ├── overview.md     # 全局概览
│   ├── sources/        # 每个原始资料的 source summary
│   ├── concepts/       # 从 [[wikilink]] 生成的知识点页
│   ├── chunks/         # 每个文档分块的知识提取和原始提取文本
│   ├── collections/    # 批量文件夹导入时生成的目录层级页
│   ├── entities/
│   ├── queries/
│   ├── comparisons/
│   └── synthesis/
└── .llm-wiki/
    └── llm_wiki.db     # SQLite 文档和关系库
```

## 命令行接口

```bash
cd /home/changzhaoxun/Project/llm_wiki_md_ingest

# 初始化工作区
python -m md_wiki_ingest.cli --workspace /tmp/kb init

# 单文件入库，支持 .md / .markdown / .pdf / .docx / .doc
python -m md_wiki_ingest.cli --workspace /tmp/kb ingest /data/document.md

# 文件夹批量入库，保留子文件夹结构并生成 wiki/collections/ 从属关系
python -m md_wiki_ingest.cli --workspace /tmp/kb ingest /data/source-folder

# 查询交叉引用关系
python -m md_wiki_ingest.cli --workspace /tmp/kb links

# 查看文档、关系、raw 是否只读
python -m md_wiki_ingest.cli --workspace /tmp/kb status
```

## 使用 Dify Workflow + DeepSeek

项目通过服务器上已发布的 Dify Workflow API 调用 DeepSeek，不包含本地模型加载代码。项目会把大文档切成小块，每次默认最多发送 6000 字符，并把单次返回硬限制在 5000 字符。

在 Dify Workflow 的 User Input 节点创建以下文本变量：

```text
task
source_identity
content
chunk_number
total_chunks
source_summary_path
today
output_limit
```

工作流只需要一条路径：`User Input -> DeepSeek LLM -> Output`。项目发送的 `task` 固定为 `generate_chunk_page`。每个文档分块单独调用 Dify，并永久保存为 `wiki/chunks/<source-slug>/chunk-NNNN.md`；文档主页只生成 chunk 导航，不做全篇总结。

End 节点必须提供名为 `text` 的字符串输出变量。完整节点提示词模板见 [`docs/dify-workflow.md`](docs/dify-workflow.md)。Workflow 发布后，配置：

```bash
export DIFY_BASE_URL="http://your-dify-server/v1"
export DIFY_API_KEY="app-your-workflow-api-key"
```

批量入库：

```bash
python -m md_wiki_ingest.cli \
  --workspace /data/llm-wiki-output \
  ingest /data/source-folder \
  --use-dify \
  --dify-max-input-chars 6000 \
  --dify-max-output-chars 5000 \
  --dify-chunk-overlap 400
```

输入在项目端硬限制为 8000 字符以内，单个 chunk 的 Dify 输出硬限制为 5000 字符以内。项目不会执行全篇汇总；每个 chunk 页面同时保存模型提取结果和对应的原始提取文本，因此几百页文档不会被压缩成一个短摘要。每次 Dify 成功返回后，该 chunk 会立即原子写入 Markdown、提交 SQLite，并刷新 source 进度页。中途失败后使用同一命令重跑，项目会根据 `source_sha256` 和 `chunk_sha256` 跳过已完成块，从缺失块继续。可通过 `--dify-output-key` 修改 Output 节点变量名。

## HTTP 接口

```bash
python -m md_wiki_ingest.cli --workspace /tmp/kb serve --host 127.0.0.1 --port 8765
```

- `GET /health`
- `GET /status`
- `GET /relations`
- `GET /relations?title=Document%20A`
- `POST /ingest`，JSON body: `{"path": "/path/to/file-or-folder"}`

启动服务前配置 `DIFY_BASE_URL` 和 `DIFY_API_KEY`，HTTP `/ingest` 会自动调用 Dify；未配置时只执行确定性解析入库。

## 验收

```bash
python tests/smoke_test.py
python tests/dify_test.py
```

测试覆盖：

- 单个 Markdown / PDF / Word 入库成功；
- 文件夹批量入库成功；
- 原始资料保留在 `raw/sources/`，知识文件按 LLM Wiki 路由到 `wiki/sources/`、`wiki/chunks/`、`wiki/concepts/`、`wiki/collections/`；
- `[[B]]`、`[[B|别名]]`、`[[B#章节]]` 关系解析入库并可查询；
- 大文件夹的子目录会生成 collection 页面，文档和上级文件夹的从属关系写入 SQLite links 表；
- Dify 每块成功后立即落盘并提交数据库，中断重跑不会重复请求哈希一致的已完成块；
- `raw/` 下原始资料 chmod 为只读；
- `raw/sources`、`raw/assets`、`wiki/sources`、`wiki/chunks`、`wiki/concepts`、`wiki/collections`、`wiki/index.md`、`wiki/log.md`、`wiki/overview.md`、`schema.md`、`purpose.md` 结构存在。
