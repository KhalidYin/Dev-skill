# 使用指南

## 前置条件

- Python 3.9+（`tfls-shell` 需 Python 3.10+ 及上游 `tflshell` 依赖；审阅与批注脚本需 `openpyxl`、`PyYAML` 及 `python-docx` 1.2+）
- Windows PowerShell，或 macOS/Linux shell（用于安装 skill 链接）

## 常用命令

```powershell
# 创建新 skill
python scripts/new_skill.py

# 安装单个 skill（或省略参数安装全部）
.\scripts\install.ps1 -SkillName <skill-name>

# 校验所有 skill
python scripts/validate_all.py

# 运行全量单元测试
python -X utf8 -m unittest discover -s tests -v

# 更新 skill 索引
python scripts/generate_index.py

# 打包所有 skill
python scripts/package_all.py
```

## 开发流程

1. 使用 `scripts/new_skill.py` 创建顶层 skill 目录。
2. 编辑 `SKILL.md`，按需增加 `references/`、`scripts/`、`assets/` 或 `evals/`。
3. 更新 `.skill-registry.json` 的状态、分类、标签和修改日期。
4. 运行安装、单元测试、全量校验和索引生成命令。

## 注意事项

- 每个顶层 skill 目录必须包含 `SKILL.md`。
- Skill 元数据用于触发，主体和资源按需加载；避免把全部领域知识写入 `SKILL.md`。
- 安装脚本会尝试链接到本机已存在的多个 agent skill 目录（包括 Codex、Claude、Antigravity 等）。

## 临床统计类 Skill 说明

> **审阅双模式**：`review-protocol`、`review-sap`、`review-tfl-shell` 均支持默认的 **`full` 完整审计模式**（全量检查项覆盖、逐句与跨文件留痕）以及 **`focused` 快速审阅模式**（在 `review.review_mode` 设置 `"focused"` 或传 `--mode focused`；保留全部 finding 证据/对照校验，免去全量覆盖与逐句占位，直接输出 2 页精简 Excel 及可选 Word 批注，并在概览显式声明快速审阅范围）。

### 1. Review Protocol（`review-protocol`，v0.3.0）

从生物统计师视角审阅现有临床试验方案：先按研究目的、比较结构、实施与推断判型，再执行章节完整性检查、逐分析矩阵追踪、逐句语义与同类研究对照，输出证据关联的 Excel 问题清单；若原方案为 `.docx`，经用户确认后可调用 `scripts/annotate_docx.py --confirmed` 输出纯批注副本（默认署名 `Khalid Yin` / `KY`，自然书面体）。

### 2. Generate SAP（`generate-sap`）

根据提供的 Protocol、统计决定、Sponsor 约定及经核验的公开先例，生成结构完整、内容状态明确、依据可追溯的 SAP review draft、Generation Evidence Ledger（经 `build_evidence_ledger.py` 确定性组装）与未决问题清单。输出须由合格统计师审核，不负责 TFL/ADaM 生成或统计编程。

### 3. Review SAP（`review-sap`，v1.2.0）

审阅外部或内部 SAP，按版本化检查表覆盖结构完整性（STR）、内部一致性（INT）、与方案一致性（PRO）、可编程性（PRG）及方法与估计目标匹配性（MTH），按 10 大统计模块组织意见，并支持方案–SAP、SAP–TFL、依据条款及采集字段跨文件核查。支持 `import-bundle` 批量导入 JSON 或 `add` 逐条暂存后构建 Excel；若原 SAP 为 `.docx`，经用户确认后可通过 `scripts/annotate_docx.py --confirmed` 输出纯批注副本（默认署名 `Khalid Yin` / `KY`，自然书面体）。

### 4. TFLs-Shell（`tfls-shell`，delivery-v2）

依据 Protocol、SAP 或统计需求从 206 项受控目录中推荐 TFL shell，完成研究信息缺口拦截、语言与格式配置，并调用上游 `tflshell` 生成 DOCX、XLSX 与 SOP 模板及交付契约。依赖安装见 [tfls-shell/references/integration.md](tfls-shell/references/integration.md)。

### 5. Review TFL Shell（`review-tfl-shell`，v0.2.0）

对照 SAP 与采集/外部数据规范审阅已有 T/F/L 样表的分析覆盖、行列与统计定义、脚注/图例/编程说明、数据支持及跨输出一致性，输出含审阅意见、双向对照及采集字段追踪的 Excel；若样表为 `.docx`，经用户确认后可通过 `scripts/annotate_docx.py --confirmed` 输出纯批注副本（默认署名 `Khalid Yin` / `KY`，自然书面体）。不用于已填充 TFL 的数值验证。
