# bugfix-agent

**重要** · [自动修复的业务与工程阻碍、实施路线](docs/repair-quality-roadmap.md) · [三种仓型映射与业务修复 Skill 模板](packaging/platform/examples/README.md)

本地 **三 Agent 缺陷分析** 工作流（Python ≥ 3.11）。Agent-1 在图外（skill + Claude Code / `prepare-batch`）；LangGraph 只编排 Agent-2→3。默认**只分析、不出 MR**。

[架构与恢复链路](docs/architecture.md) · [文档索引](docs/README.md) · [工程测试](#调试) · [离线评测](evals/README.md) · [构建发布](#打包) · [实测归档](docs/field-eval/archive.md)

```text
source (CSV/JSON/xlsx)
        │
        ▼  Agent-1（图外：skill / prepare-batch）
   defect-batch.json
        │
        ▼
┌─ LangGraph 父编排（platform/bugfix_platform/workflow）──┐
│  validate_batch → Agent-2 → validate → Agent-3 → validate │
│                      │                    │               │
│                code-knowledge      analysis-report         │
└───────────────────────────────────────────────────────────┘
```

旧 TypeScript / npm / JS LangGraph 运行时已退役。源码按产品切开：`contracts/`（共享契约）、`agent1/`（图外 CLI + skill）、`platform/`（LangGraph Agent-2/3 + skill）。

---

## 架构

| 组件 | 路径 | 职责 | 成熟度 |
|------|------|------|--------|
| 契约 SSOT | `contracts/bugfix_contracts/` | Pydantic 校验三段 artifact；两边唯一共享代码 | ✅ |
| Agent-1 | `agent1/bugfix_agent1/` + `agent1/skills/defect-batch-prepare/` | 图外：入口映射 → 蒸馏 / 筛选 / 分簇 → `defect-batch` | ✅ 规则管线 + skill |
| Agent-2 | `platform/bugfix_platform/agents/cartographer/` + `sdk/` + `platform/skills/code-cartography/` | 调用方仓型 + 形态化架构图 + 路径软匹配（候选≤3；无 token 不得用入口文件填票）+ overlay skill + SDK 调查仓图和弱匹配 → `code-knowledge` | 逐票调查、有限补查和诊断已接入，真实 SDK 待验 |
| Agent-3 | `platform/bugfix_platform/agents/analyst/` + `sdk/` | 全程 SDK 分析出完整报告；`--apply-fix` 才 worktree 改码（默认关） | 🟡 报告路径可用，改码默认关 |
| 父编排 | `platform/bugfix_platform/workflow/` | LangGraph：`validate_batch→agent2→agent3` + 门禁（不含 Agent-1） | ✅ |
| HTTP（S4） | `platform/bugfix_platform/http/` | FastAPI：`POST/GET /v1/runs`（入参 `defectBatch`）、`GET /health` | ✅ 兼容壳 |
| CLI | `bugfix-agent` / `bugfix-platform` | 两个入口：Agent-1 图外命令 vs 平台 `run` / `serve` | ✅ |

**松耦合约定：** Agent 之间只交换落盘 JSON；禁止跨产品 import。父图只调用各包公开的 `run_*` + `validate_*`。

正式规格：[三 Agent 架构](docs/superpowers/specs/2026-11-03-three-agent-architecture.md) · [规格索引](docs/superpowers/README.md) · [历史归档](docs/archive/README.md)

---

## 安装

```bash
# 建议使用 venv
python3 -m venv .venv && source .venv/bin/activate

pip install -e ".[dev]"     # 两边开发：pydantic / openpyxl / langgraph + pytest
pip install -e ".[agent1]"  # 只装 Agent-1（openpyxl）
pip install -e ".[platform]" # 只装平台（langgraph）
pip install -e ".[sdk]"     # Agent-2/3 使用 Claude Agent SDK（需本机 Claude Code CLI）
pip install -e ".[http]"    # 可选：FastAPI + uvicorn（S4）
pip install -e ".[build]"   # 要跑 packaging/build.py 编译 exe 时必须（PyInstaller）
```

复制环境变量模板：

```bash
cp .env.example .env
# 常用设置包括 ANTHROPIC_API_KEY 和 BUGFIX_SKILLS_DIR
```

CLI 启动时读取 **CWD 下的 `.env`**（`bugfix-agent` / `bugfix-platform` 都读，实现见
`contracts/bugfix_contracts/env.py`）。规则：

- **已存在的环境变量优先** —— 平台注入的凭据不会被仓里的 `.env` 覆盖
- 换文件用 `BUGFIX_ENV_FILE=/path/to/env`
- 不做变量展开；`BUGFIX_ANALYZE_LIMIT=` 这种空值就是空（=不限）

| 变量 | 说明 |
|------|------|
| `ANTHROPIC_API_KEY` | Agent-2 和 Agent-3 共用模型凭据，也可提供 ANTHROPIC_AUTH_TOKEN 或平台注入的 OPENAI_API_KEY |
| `ANTHROPIC_BASE_URL` / `ANTHROPIC_MODEL` | 可选网关 / 模型覆盖 |
| `BUGFIX_ANALYZE_LIMIT` | 单次 run 最多 enrich 几张软定位票（空=不限） |
| `BUGFIX_APPLY_FIX` | Agent-3 是否在逐票分析后改码（`1`/`true`；默认关；等价 `--apply-fix`） |
| `BUGFIX_MAP_MAX_TURNS` | Agent-2 单独建图上限，默认 24 轮，设为 12 可恢复原值。未设置时兼容旧配置中更小的上限或不限轮次 |
| `BUGFIX_ANALYZE_MAX_TURNS` | 固定 Agent-3 单票分析上限。留空时基础 29 轮，符合条件时最多 36 轮 |
| `BUGFIX_SKILLS_DIR` | Agent-2/3 额外 overlay skill 根目录（`os.pathsep` 分隔；与 `--skills-dir` 合并，overlay 优先） |

> 本机若仍有历史 `node_modules/`，可直接删掉（TS 时代残留，不是源码；该目录已不随仓库管理）。

---

## 使用

### 1）Agent-1（图外：skill / prepare-batch）

拿到新导出先做列映射体检（出问题先看这里，`ok:true` 但 0 票时第一步）：

```bash
bugfix-agent preflight --source ./defects.csv
```

在 Claude Code 中按 `agent1/skills/defect-batch-prepare/`（纯文档）调用规则管线（规则跑完后可用 `apply-review` 回写意图复核），或：

```bash
bugfix-agent prepare-batch \
  --product-line hc \
  --source ./raw-defects.json \
  --posture alpha \
  --out /tmp/defect-batch.json
```

意图复核回写（重建簇与漏斗，不要手改 `clusterId` / `funnel`）：

```bash
bugfix-agent apply-review \
  --batch /tmp/defect-batch.json \
  --overrides ./review.json \
  --out /tmp/defect-batch.json
```

`--source` 支持：

- **平台 CSV**（如 `defectTitle` / `describle` / `flowStatusName`）
- **raw-defects JSON**（见契约）
- Excel 可先用 `xlsx-to-raw` 转 JSON（`bugfix-agent xlsx-to-raw`）

脱敏样本目录：`缺陷拉取/脱敏/`（若已入库）。夹具：`tests/fixtures/defect-batch/`。

### 2）运行 Agent-2 和 Agent-3

平台固定使用 SDK。产品线和筛选模式从 Agent-1 批次读取。CLI 只要求工作目录和缺陷批次，建议同时指定仓型。

微前端主仓统一安装依赖时，传入主仓目录并选择 `micro_frontend`。请在主仓准备好本地依赖和 ESLint 所需的辅助脚本。平台按 Git 归属提交，按项目范围检查改动文件，无需在每个子模块重复安装依赖。适用条件和验证限制见[微前端校验](docs/architecture.md#微前端校验)。

```bash
bugfix-platform run --work-dir ./repos --defect-batch /tmp/defect-batch.json \
  --cartography-profile micro_frontend --apply-fix
```

| 参数 | 用途 |
|---|---|
| `--cartography-profile` | 指定 `electron_node`、`micro_frontend` 或 `device_web`。省略时仓型为 `unknown`，仍探测技术栈与检查命令 |
| `--apply-fix` | 授权在隔离工作区修复。默认仅分析，部署也可通过 `BUGFIX_APPLY_FIX` 设置 |
| `--ticket-ids` | 只处理逗号分隔的票号，默认处理整个批次 |
| `--fix-branch` | 本次运行的基线分支，例如 `release/B`。HTTP 对应 `options.fixBranch`，Python 和打包版对应 `fix_branch`。详见[分支选择规则](packaging/platform/README.md#首跑参数) |
| `--out-dir` | 指定产物目录，默认在工作目录的 `.bugfix-runs` 下 |
| `--skills-dir` / `--repair-skill` | 分别提供两阶段共享的业务规则或 Agent-3 专用规则 |

先看 `analysis-report.md`。机器可读取 `defect-batch.json`、`code-knowledge.json` 和 `analysis-report.json`。stdout 打印批次摘要。

旧调用中的显式 SDK 配置仍可使用。CLI 和 HTTP 已停用离线模式、跳过阶段及开 MR 参数。旧的 `BUGFIX_ANALYZE_MODE` 和 `BUGFIX_CARTOGRAPHY_MODE` 环境变量不再生效。离线评测请使用测试桩或 `evals/` 下的脚本。

需要固定分析上限时可传 `--agent3-max-turns N`，最小 2。显式设置后不自动追加轮次，格式纠错独立计数。

可为本次运行批准业务仓 `.mcp.json` 中的具体工具。CLI 使用 `--agent3-mcp-tool mcp__business_docs__search`，HTTP 使用 `options.agent3McpTools`，Python 库和 LangGraph 输入使用 `agent3_mcp_tools`。工具名列表默认为空。

### 3）HTTP 服务（S4）

```bash
bugfix-platform serve --host 127.0.0.1 --port 8787
```

```bash
# 创建 run（202）
curl -sS -X POST http://127.0.0.1:8787/v1/runs \
  -H 'content-type: application/json' \
  -d '{
    "workDir": "/abs/path/to/repos",
    "defectBatch": "/abs/path/to/defect-batch.json",
    "options": {"cartographyProfile": "micro_frontend"}
  }'

# 轮询（需带同一 workDir）
curl -sS 'http://127.0.0.1:8787/v1/runs/<runId>?workDir=/abs/path/to/repos'
curl -sS http://127.0.0.1:8787/health
```

状态与产物落在 `{workDir}/.bugfix-runs/{runId}/`（`meta.json` 原子写入 + `artifacts/*.json`）。  
`runId` 仅允许 `[A-Za-z0-9._-]`，拒绝 `..` / 路径分隔，防止逃逸出 `.bugfix-runs/`。  
默认绑定 `127.0.0.1`；非 loopback host 会告警。  
响应 `schemaVersion` 为 `3-agent-0.1`（与旧 TS `fixed[]/unfixed[]` 报告不兼容）。

### 4）库调用

```python
from bugfix_agent1 import run_defect_batch_prepare
from bugfix_platform import create_three_agent_graph, run_three_agent_workflow

batch = run_defect_batch_prepare(
    product_line="hc",
    source="./raw-defects.json",
    posture="alpha",
)
result = run_three_agent_workflow(
    work_dir="./repos",
    defect_batch=batch,
    cartography_profile="micro_frontend",
)
assert result.ok and result.stage == "done"
knowledge = result.artifacts.code_knowledge
report = result.artifacts.analysis_report

# 或直接 invoke LangGraph（须自带 defect_batch）
graph = create_three_agent_graph()
final = graph.invoke({
    "work_dir": "./repos",
    "defect_batch": batch.model_dump(),
    "cartography_profile": "micro_frontend",
})
```

---

## 打包

同一个仓出两个产物，打包拷整个产品目录（不再维护文件白名单）：

| 产物 | 内容 | 消费者 |
|---|---|---|
| `dist/agent1-standalone.zip` | Agent-1 单文件 exe（零依赖，含 openpyxl）+ 自己的 skill | 在图外跑 `prepare-batch` / `apply-review` |
| `dist/bugfix-agent-platform.zip` | Agent-2/3 + LangGraph + 平台 skill，根目录 `graph.py` 暴露 `build_graph()` / `graph` / `main()` | 内部 agent 平台 |

两侧只共享 `bugfix_contracts`；平台包不含 `bugfix_agent1` / Agent-1 skill，Agent-1 包不含 `bugfix_platform` / 平台 skill。

先装构建依赖（只需一次）：

```bash
pip install -e ".[build]"                 # PyInstaller；缺了 build.py 会直接告诉你装什么
```

```bash
python packaging/build.py                 # 两个都打
python packaging/build.py agent1          # 只打 exe
python packaging/build.py platform        # 只打平台包

# 构建后直接同步到交付目录（推荐：别手工 cp）
python packaging/build.py agent1 --deliver-to /path/to/delivery
```

exe 的出处用 `agent1.exe self-check` 查（编译自哪个 commit）；**exe 要在提交之后编译**，否则 self-check 报的 commit 落后于 HEAD。

**真源只有本仓。** `agent1/skills/defect-batch-prepare/` 只存操作文档（SKILL.md / references / evals）；所有命令实现在 `agent1/bugfix_agent1/`；打包产物（含 `agent1.exe`）不进版本库，用上面的命令重建。`--deliver-to` 会在同步后逐字节比对交付目录与构建产物，不一致或出现 `.py`/`.pyc` 泄漏都会直接失败。

改 skill 行为时：

| 要改的东西 | 改哪里 |
|---|---|
| 筛选 / 分簇 / 意图规则 | `agent1/bugfix_agent1/defect_batch/` |
| 列名别名、xlsx 解析 | `agent1/bugfix_agent1/ingest/{field_map,xlsx_source,csv_source}.py` |
| 执行规程、评测断言 | `agent1/skills/defect-batch-prepare/`（SKILL.md / evals） |
| CLI 子命令、独立入口、双产物打包 | `agent1/bugfix_agent1/cli.py` · `packaging/build.py` |

---

## 调试

```bash
# 单测（不需要 API key）
pytest -q
pytest -q tests/platform/test_workflow.py tests/platform/test_langgraph_workflow.py tests/platform/test_analyze_sdk.py

# 只验证 Agent-1 漏斗 / 分簇
bugfix-agent prepare-batch --source ./your.csv --out /tmp/db.json
python -c "import json;print(json.load(open('/tmp/db.json'))['funnel'])"

# 段失败时看 stdout 的 stage / error（agent2|agent3）
# 注入假 Agent 做单测：run_three_agent_workflow(..., agent2=..., agent3=...)
```

给 `bugfix-platform run` 或 `resume` 加 `--trace-mode detailed`，可在终端实时查看模型正文、工具调用和结果预览、补查或补救，以及最终 Markdown 报告。终端进度和报告走 stderr，stdout 保持 JSON。完整可见 SDK 会话写到产物目录的 `logs/*.jsonl`，可能含业务源码和附件数据。默认 `summary`，可用 `--trace-mode off` 关闭，也可通过 `BUGFIX_TRACE` 设置默认值。Nexas 使用参数文件里的 `"trace_mode": "detailed"`。

SDK analyze 排障：

1. `pip install -e ".[sdk]"` 且本机可跑 Claude Code CLI  
2. `.env` 中配置 `ANTHROPIC_API_KEY`  
3. 分析失败时保留可用证据，待查票不自动改码。在票的 `localization.notes` 中查看 `analyze=sdk_fallback` 和具体原因。

---

## 关键数据契约（defect-batch 0.5.0，其余 0.4.0）

详文与样例：[`docs/contracts/v0.1/`](docs/contracts/v0.1/) · 代码 SSOT：`contracts/bugfix_contracts/`

```text
raw-defects  ──Agent-1──►  defect-batch  ──Agent-2──►  code-knowledge  ──Agent-3──►  analysis-report
```

| Artifact | 生产者 | 消费者 | 文档 |
|----------|--------|--------|------|
| `raw-defects` | CSV / Excel / JSON 入口 | Agent-1 | [raw-defects-entry.md](docs/contracts/v0.1/raw-defects-entry.md) |
| `defect-batch` | Agent-1 | Agent-2、3 | [defect-batch-guide.md](docs/contracts/v0.1/defect-batch-guide.md) |
| `code-knowledge` | Agent-2 | Agent-3 | [code-knowledge.md](docs/contracts/v0.1/code-knowledge.md) |
| `analysis-report` | Agent-3 | 人 / 下游 | [analysis-report.md](docs/contracts/v0.1/analysis-report.md) |

### defect-batch（Agent-1 出口）

- `funnel`：`total` / `strict` / `locatable_only` / `needs_info` / `hard_reject` / `security` / `excluded` / `duplicate`
- `tickets[]`：全量票；含蒸馏字段 `observed` / `expected` / `steps`、`expectQuality`、`reasonCode`、原文 `sourceDocument`、截图 `attachmentRefs`
- 簇只在票上：仅 `pool=strict` 的票带 `clusterId = productLine::module::tag::intent`，同簇即 `clusterId` 相同

### code-knowledge（Agent-2 出口）

- `cartographyProfile`、`repoRoots`、`techStack`、`architecture`、`specAtlas`
- `boundSkills[]`：本次绑定的 cartography overlay（在前）+ 包内置 skill 名
- `defectCodeMatches[]`：给 Agent-3 的**软定位**起点（可空 / 低置信）
- SDK 模式的 `investigationProgress.counts` 和 `agent2/progress.json` 按唯一票统计阶段。已启动、已接受是过程计数，可以和完成、部分完成或失败重叠。续跑单独记录本次启动和复用的票数。
- 组级 `parse-result.json` 记录字段诊断、原始响应引用与摘要。SDK 漏票时，在会话和预算允许的情况下最多请求一次、两轮收尾，补查响应单独保存。

### analysis-report（Agent-3 出口）

- 每票完整报告：`localization` / `rootCause` / `proposedFix` / `blockers` / `confidence` / `verifyStatus`
- `boundSkills[]`：本次绑定的 analyze overlay（在前）+ 包内置 skill 名
- `outcome`：`plan_only` · `unlocalized` · `needs_ticket_info` · …（见契约枚举）
- 当前默认 `verifyStatus=skipped`；`applyFix=false` 只出报告；`openMr` 不会真正推 MR
- `--apply-fix` 要求改动后的 JS、TS、Vue 和 JSON 等文件完整通过基础语法检查。项目编译、lint 和单测若在改动前已无法执行，报告保留提醒，不阻止提交。新增问题交回模型重修，最多 3 轮。改动后才失效的检查或缺少任何有效检查时只保留诊断补丁。
- 实仓怎么打分：[`docs/field-eval/agent3/README.md`](docs/field-eval/agent3/README.md)（`evals/eval_agent3.py`）

仓特异性 skill 写法与注入位置：[`docs/prompts/agent2/`](docs/prompts/agent2/)（Agent-3 共用，见 [`docs/prompts/agent3/`](docs/prompts/agent3/)）。`profiles: bugfix` 两边都加载；overlay 压过包内置 SOP。

**匹配池（默认进入 Agent-2/3）：** `strict` | `locatable_only` | `needs_info`  
（`hard_reject` / `security` / `excluded` 默认不分析）

---

## 当前不做 / 后续

| 项 | 状态 |
|----|------|
| Agent-2 业务形态指纹样本仓 | 后续（CodeGraph ensure + MCP 已默认接入） |
| Agent-3 真 MR / 本地集成冲突 | 后续（`--apply-fix` 已可出 patch 文件，默认关） |
| 部署环境的持久化与中断恢复 | 待现场验收 |
| 生产 MCP 拉缺陷 | stub（现用 CSV/JSON/xlsx） |

决策背景：[decision-followup](docs/superpowers/specs/2026-10-23-report-agent-decision-followup.md)

---

## 无人值守修复与业务规则

先配置模型凭据，并让目标仓库具备本地检查所需的依赖。以下示例使用 Electron 项目，执行时按业务仓选择 `--cartography-profile`。每轮新批次使用独立的产物目录。

```bash
bugfix-agent prepare-batch --source ./raw-defects.json --product-line hc --out ./batch.json
bugfix-platform run --defect-batch ./batch.json --work-dir ./repos \
  --cartography-profile electron_node \
  --out-dir ./out --apply-fix
```

`electron_node` 项目有多个代码仓时，参数文件的 `work_dir` 可填写仓库路径数组，或命令行重复 `--work-dir` 指定多个 Git 仓。平台以公共工作区根解析这些仓，并读取所选仓（含子目录）的全部 `CLAUDE.md` 和 `AGENTS.md` 注入 Agent-2、Agent-3 和修复会话；模型可按其中的索引继续读取相关规范/文档。配置位于公共工作目录下的 `.bugfix/modules.json` 时按原有方式生效。

一次启动即可无人值守运行。示例中的 `--apply-fix` 授权 Agent-3 在隔离分支改码。省略它会保留只分析模式。运行期间无需回答问题或选择技术方案。

**内部组件库可选配置**。填写 [component-libraries.json](platform/bugfix_platform/component-libraries.json) 后重新打包，或在解压后的 `bugfix_platform/component-libraries.json` 中填写。业务工作区根目录下的 `.bugfix/component-libraries.json` 可单独覆盖平台名单。确认属于组件库的缺陷会标记为「组件库问题，待转交」，由业务人员转交维护团队。参见[配置示例与归因边界](docs/component-libraries.md)。

- **信息不足时只停当前票。** Agent-2 结合票面、附件和项目规则判断能否确定修复目标。缺少关键事实就记录缺口及影响，Agent-3 保留为 `needs_ticket_info`，其余票继续。仅缺少某个可选字段时仍可使用现有证据。后续补充事实可单独续跑。
- **目标明确时直接改码。** Agent-3 选定一个符合项目约定的最小修复方案，通过证据和源码一致性检查后直接执行。每票分析和每次改码会话各有 1800 秒时限，可分别用 `BUGFIX_ANALYZE_TIMEOUT_SECONDS` 和 `BUGFIX_FIX_TIMEOUT_SECONDS` 调整。分析的补查、重试、收尾和格式纠错共享截止时间。
- **验证使用业务仓现有环境。** 业务侧负责提前装好依赖，保证命令可执行。平台发现仓根和声明的 workspace 子包，按改动范围运行[适用检查](docs/contracts/v0.1/code-knowledge.md#verifycommands)。可在业务仓提供一次性 `test:bugfix` 脚本，例如 `vitest run`。平台不会为验证安装依赖或启动应用。授权改码且允许 Shell 时，平台可用 Python 或 Node.js 脚本验证局部行为。改前和改后使用同一脚本，新增或变化的测试只记录改后结果。缺少环境时保留原因，原有工程门禁仍生效。仅在可信业务环境运行，Git 工作树隔离无法限制脚本的系统访问。
- **提交需同时满足语义复核通过和有效检查通过。** 模型须引用当前票的验收目标和最终补丁中的真实增删行，说明该改动如何影响复现步骤。报告漏填或引用错位时，可在原会话补交一次只读报告。明确给出无法判断的理由并返回 `not_executed` 时，保留结论并跳过补交。复核仍不完整、检查受阻或超时会保留原因和已有诊断补丁，恢复本票基线。若无法确认批次仓库状态则停止，保护已有提交。隔离分支的候选仍需业务验收。详见[架构与验收状态](docs/architecture.md#验收状态)。

业务调优是可选的，`run` 和 `resume` 都支持以下参数。续跑只执行 Agent-3，需要沿用的命令行参数请再次传入。

- 团队通用规则放在 `./line-skills/preview/SKILL.md`，传入 `--skills-dir ./line-skills`。也可放在工作目录的 `.bugfix/skills/preview/SKILL.md` 中自动发现。例如约定“预览页按钮文案使用已有 i18n 键，先查项目词表，修改后验证中文和西班牙语，不改动其他页面”。
- 单次指定 Agent-3 优先采用的业务规范可用 `--repair-skill ./rules/preview/SKILL.md`。只选择可信文件或已安装的 Skill。报告的 `skillDiscovery` 记录选用情况，是否遵守规则需结合实际差异和检查结果判断。
- 可用 `python evals/analysis_timing.py ./out` 汇总耗时和触顶情况，也可传历史日志 ZIP。`batchSeconds` 统计首跑从 Agent-2 开始到 Agent-3 完成的实际耗时，不含报告发布。ZIP 只支持单批次，可带目录前缀。`initialTurnStops`、`salvageReturns`、`finalIncompleteTickets` 与 `repairReportRecoveryCalls` 分别表示首次分析触顶、补收返回、最终未完成和复核补交次数。`sdkCostUsd` 和 `reportedSdkTurns` 按日志中每个会话累计最大值求和。`ticketBudgetUsed` 是最新报告中逐票分析预算的扣减总量。首次触顶不代表最终失败。`screenedTickets`、`notExecutedTickets` 和 `finalIncompleteTickets` 分开统计已筛除、其余未执行以及分析未完成的票。新报告还会记录 Agent-3 启动、单票准备、改码准备、交付和保存耗时。老日志缺失的指标显示为未知。
- 默认基础预算为 29 轮，普通票首轮最多 24 轮，信息不足票首轮最多 5 轮。普通票首次触顶、收尾后仍有具体待查点，且本轮取得可核验的新源码证据时，可在时间和费用允许的情况下追加一次，最多 7 轮。未产出完整分析时的收尾占分析预算。对已有候选只纠正格式时，每票最多尝试 3 次，每次最多 3 轮，费用仍计入账单。

## 反馈、续跑与提交

运行和发布范围见[当前验收状态](docs/architecture.md#验收状态)。需要继续处理历史版本的工单时，请从原始输入重新生成当前版本产物（defect-batch `0.5.0`）。

首次运行可勾选[分析前补充缺陷信息](packaging/platform/README.md#分析前补充缺陷信息)。拉取和初筛结束后，打开提示中的本地 Excel，按需填写 H 列文字、I 列图片，原地保存并关闭后点击「继续」。所有选中票都会进入首轮分析。默认不勾选，直接分析。

分析完成后查看产物目录中的缺陷修复报告。从清单点击票号，可查看处理依据、修改文件、验证结果和补丁。已在隔离分支提交的候选仍需业务验收。非当前仓库职责、当前版本无需改码、未定位和信息不足分别统计。

工作流每轮还会生成一份缺陷反馈表。按原始缺陷编号和描述找到问题，在黄色 H 列填写文字，I 列可粘贴截图或填写图片路径、公开直链。两列任填其一即可。每票每轮最多 3 张，浮动图片左上角放在该票 I 列单元格内，多条路径或链接用 Alt+Enter 分行。详见[图片反馈说明](packaging/platform/README.md#图片反馈)。保存后选择反馈续跑，指定同一工作目录和该反馈表路径。未填写的票保持原结果。重复提交同一份已处理反馈不会再次调用模型。找不到原批次时，确认工作目录与首次运行相同，不要改续到其他目录的最新一次运行。

底层 CLI 仍支持逐票 Markdown 表单。批次无人值守运行时不再默认生成票级表单；需要时用以下命令为指定票号生成，已有答案会保留。其他票也可主动反馈，例如指定业务规则或纠正仓库归属。

```bash
bugfix-platform feedback --root ./out --create-form BGCM001
```

在表单相应的 `ANSWER` 标记之间填写答案并保存。以下命令自动处理已填表的票和已导入但尚未处理的新反馈，无需列票号。其他票沿用原结果。

```bash
bugfix-platform resume --root ./out --execute --apply-fix
```

也可单独导入反馈。填写该轮产物中的 `feedback-form.md`，用 `bugfix-platform feedback --root <产物目录> --file <反馈表>` 导入。随后执行上面的续跑命令即可。只处理指定票时可添加 `--defect-id <票号>`，多票可重复传入。CLI 默认只预览，`--execute` 单独使用只更新分析，续跑改码需同时提供 `--execute --apply-fix`。

使用 Nexas 读取 Excel 时传入 `{"action":"resume","work_dir":"E:/proj","feedback_file":"E:/work/缺陷反馈表.xlsx","apply_fix":true}`。仅扫描旧表单及已导入的反馈时可用 `{"action":"resume","apply_fix":true}`。可省略 `ticket_ids`，也可传 `[]`、`null` 或空字符串。首跑默认处理批次，续跑默认按反馈选票。仅需限定范围时才传票号数组，详见 [Nexas 参数说明](packaging/platform/README.md)。

候选补丁的 `patch.commitMessage` 由修复模型根据实际差异生成，平台再统一成 `<type>(<scope>): <subject> (<票号>)`：票号一律用批次里的真值，模型写进标题、scope 或正文的票号都会去掉。验收逐票补丁后，在业务仓库暂存这张票的变更，再运行：

```bash
bugfix-platform commit --root <产物目录> --defect-id <票号>
```

命令核对报告与最新逐票快照、候选补丁摘要及 Git 暂存内容，使用该轮的提交信息创建本地 Git 提交并返回 `commitSha`。提交目标须是快照记录的 Git 仓库根目录。缺少补丁摘要或模型提交信息的旧候选须重新生成。

配置参见 `.env.example`：模型窗口/模态均是声明，不自动当已验证能力；票面截图默认交给 Agent2/3 读（每票最多 3 张），模型报不支持图像时去图重跑并在本次运行内不再给图，`BUGFIX_MODEL_MODALITIES` 不含 `image` 时直接不给；Agent2 默认每组8票，支持整批新组数/时间预算及可选完成组缓存（缓存目录放在业务工作区外）。业务技能可通过显式目录或 `BUGFIX_SKILL_ALLOWLIST` 选择。真实模型 smoke 与业务效果须另行实测。

## License

MIT
