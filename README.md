# LLM Wiki Markdown Ingest

一个只聚焦 DOD 的轻量实现：批量导入 Markdown / PDF / Word，解析 `[[wikilink]]` 交叉引用，把关系写入 SQLite，并生成符合 LLM Wiki 三层目录的 Markdown 知识库。

实现方式对齐 `/home/changzhaoxun/Project/llm_wiki` 的核心资料路由：原始文件进入 `raw/sources/`，每个资料生成 `wiki/sources/<source-summary-slug>.md`，从 `[[wikilink]]` 派生的知识点进入 `wiki/concepts/`，并维护 `wiki/index.md`、`wiki/log.md`、`wiki/overview.md`。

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
python -m md_wiki_ingest.cli --workspace /tmp/kb ingest examples/a.md

# 文件夹批量入库
python -m md_wiki_ingest.cli --workspace /tmp/kb ingest examples

# 查询交叉引用关系
python -m md_wiki_ingest.cli --workspace /tmp/kb links

# 查看文档、关系、raw 是否只读
python -m md_wiki_ingest.cli --workspace /tmp/kb status
```

## 使用本地 gpt-oss-20b 完整生成

默认命令只做确定性解析和 `[[wikilink]]` 关系入库，不加载大模型。要接近原版 LLM Wiki 的效果，导入时加 `--use-llm`：

```bash
python -m md_wiki_ingest.cli \
  --workspace /tmp/kb \
  ingest /path/to/file-or-folder \
  --use-llm \
  --llm-model /home/changzhaoxun/713/techmanualqa/models/gpt-oss-20b
```

LLM 流程对齐原项目的两步摄入思路：

1. Stage 1：模型阅读解析后的资料，输出结构化分析；
2. Stage 2：模型按 LLM Wiki 规范输出 `---FILE: wiki/...---` 文件块；
3. 程序只接受 `wiki/sources/`、`wiki/entities/`、`wiki/concepts/`、`wiki/queries/`、`wiki/comparisons/`、`wiki/synthesis/`、`wiki/index.md`、`wiki/log.md`、`wiki/overview.md` 这些安全路径；
4. 如果模型漏掉 source summary，程序会自动写 fallback `wiki/sources/<source-summary-slug>.md`。

可调参数：

```bash
--llm-max-source-chars 60000      # 每个资料最多送入模型的字符数
--llm-analysis-tokens 1024        # 分析阶段输出预算
--llm-generation-tokens 4096      # FILE block 生成阶段输出预算
--llm-temperature 0.2
--llm-reasoning low               # low / medium / high
```

注意：`gpt-oss-20b` 首次运行会加载约 13G 权重，需要可用 GPU/内存；本项目的普通 smoke test 不加载模型。

## HTTP 接口

```bash
python -m md_wiki_ingest.cli --workspace /tmp/kb serve --host 127.0.0.1 --port 8765
```

- `GET /health`
- `GET /status`
- `GET /relations`
- `GET /relations?title=Document%20A`
- `POST /ingest`，JSON body: `{"path": "/path/to/file-or-folder"}`

## 验收

```bash
python tests/smoke_test.py
```

测试覆盖：

- 单个 Markdown / PDF / Word 入库成功；
- 文件夹批量入库成功；
- 原始资料保留在 `raw/sources/`，知识文件按 LLM Wiki 路由到 `wiki/sources/` 和 `wiki/concepts/`；
- `[[B]]`、`[[B|别名]]`、`[[B#章节]]` 关系解析入库并可查询；
- `raw/` 下原始资料 chmod 为只读；
- `raw/sources`、`raw/assets`、`wiki/sources`、`wiki/concepts`、`wiki/index.md`、`wiki/log.md`、`wiki/overview.md`、`schema.md`、`purpose.md` 结构存在。
