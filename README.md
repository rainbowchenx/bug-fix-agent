# bugfix-agent

从缺陷导出表生成逐票源码分析，在明确授权后生成候选补丁，并支持用户纠偏、续跑和本地提交。Python ≥ 3.11。Agent 1 独立运行，Platform 用 LangGraph 编排 Agent 2 和 Agent 3。两个产品通过 [Pydantic 契约](contracts/bugfix_contracts/)交换数据。

[安装](#安装) · [使用](#使用) · [反馈与提交](#反馈续跑与提交) · [实现细节](docs/architecture.md) · [目标设计](docs/superpowers/specs/2026-12-06-adaptive-repair-design.md) · [进度和验收](docs/superpowers/plans/2026-12-06-adaptive-repair-plan.md)

**当前范围**（2026-12-10，`d0eb1ba`）。默认关闭自适应分流和改码。建议先只读运行并人工复核。路由策略已到 1.2，三类真实仓仍需复验。流程结束、生成方案、生成补丁和业务验收通过是四种不同结果。

## 架构

```mermaid
flowchart TD
    S["CSV / Excel / JSON"] --> A["Agent 1 · 整理缺陷与验收目标"]
    A --> B["defect-batch.json"]
    subgraph P["Platform · LangGraph 主流程"]
        V["校验批次与选票"] --> M["Agent 2 · 仓根、模块、共享基线"]
        M --> R{"本票需要额外调查吗"}
        R -->|"需要"| I["按组调查、校验引用、必要时收尾"]
        R -->|"可直交"| H["交接已有定位证据"]
        I --> K["校验 code-knowledge.json"]
        H --> K
        K --> N["Agent 3 · 逐票分析与编辑资格检查"]
        N -->|"已授权且证据充分"| E["隔离工作区生成候选、收集检查和差异"]
        N -->|"只读或条件不足"| O["方案、问题或阻断原因"]
        E --> T["校验并发布分析报告和逐票快照"]
        O --> T
    end
    B --> V
    W["业务仓、CodeGraph、用户 Skill"] --> M
    W --> N
    T --> U["人工复核"]
    U -->|"补充或纠偏"| F["feedback / resume"]
    F --> N
    U -->|"验收后应用并暂存"| C["commit 核对当前候选并本地提交"]
```

图中的分流只决定单票调查量。当前主图仍先完成批次调查，再进入逐票分析。可选的定向补查由 Python 工作流在主图结束后发起。独立简单票提前发布仍在计划中。

### 三个 Agent 如何分工

| 阶段 | 设计考虑 | 当前实现和交接 |
|---|---|---|
| [Agent 1 缺陷整理](agent1/bugfix_agent1/) | 把用户描述、可核对原文和验收预期整理一次，避免后续各自猜测 | CLI 做列映射检查、字段提取、质量分池、去重与分簇。可通过 Skill 辅助复核意图。保留全部票和筛选原因，输出批次。这里的分池不决定源码调查等级 |
| [Agent 2 代码调查](platform/bugfix_platform/agents/cartographer/) | 同批共享仓库知识，只对缺证据的票追加调查 | 发现物理仓，建立文件表和模块映射，结合票面线索定位。按模式直接交接或分组调查。交接候选、事实引用、已排除范围和未决问题，供 Agent 3 核实 |
| [Agent 3 分析与修复](platform/bugfix_platform/agents/analyst/) | 将根因、用户目标、修改范围和验证结果绑定到同一张票 | 核验上游引用，补足因果关系，输出方案或追问。获授权并通过编辑检查后才生成候选，保存差异、回执、快照和报告。用户可以继续同票并复核新结果 |

[工作流](platform/bugfix_platform/workflow/)负责校验、调度和发布。[SDK 适配层](platform/bugfix_platform/sdk/)负责模型请求、工具、Skill、轮次预算、解析与收尾。CLI、HTTP 和 Python 是不同入口。Agent 1 可以离线独立使用。

### 三类项目如何选择

运行时用 `--cartography-profile` 指定工程结构，`--work-dir` 指向工程或包含多个仓的外层目录。画像决定如何理解边界。调查等级按票判断。

| 画像 | 重点核实 |
|---|---|
| [device_web](docs/cartography/device-web.md) | 页面入口、配置、国际化与共享校验器。单仓也可能影响多个功能 |
| [micro_frontend](docs/cartography/micro-frontend.md) | 宿主、子应用、共享包和 Git 子模块。分别核对模块归属与实际修改仓 |
| [electron_node](docs/cartography/electron.md) | renderer、preload、main、IPC 与外部 Node 服务。进程边界和 Git 仓边界可不同 |

CodeGraph 按发现的物理仓检查索引，外层目录可以没有 Git。索引不可用或不能回答问题时可定向读文件或搜索。分级前已延后冷建图，Agent 3 在活动目录仍会检查索引。

### 一张票如何决定调查量

先看输入、排除条件和权限。缺少关键预期时应追问。对可推进的票，使用已有源码证据判断范围，分级本身不授予编辑权限。

| 等级 | 判断依据和动作 |
|---|---|
| L1 局部 | 单一已核实入口、归属和模块已知、未发现共享风险、有具体检查方法。允许直交，省去该票的 Agent 2 深入调查 |
| L2 普通 | 多个候选、影响未知、检查不足或规则限制。按 `needs_agent2` 和定位结果决定是否进组，已定位的部分票可以直交 |
| L3 跨界或高风险 | 有双侧跨仓强证据、跨进程边界、协议或其他强制调查信号。调查关联侧，不能据此扩大写入授权 |

`--routing-mode off` 使用原调查路径。先用 `shadow` 记录拟议判断并保留原派发，再在隔离样本用 `adaptive` 实际分流。用知识产物中的 `investigationProgress.routing`、调查组记录和逐票报告核对实际行为。直接交接仍可能调用 Agent 3。

### 首跑、收尾、补查与二轮反馈

```mermaid
sequenceDiagram
    actor U as 用户
    participant P as Platform
    participant A as Agent 2
    participant B as Agent 3
    U->>P: 批次、仓型、业务规则、授权
    P->>A: 选票与调查范围
    A-->>P: 定位、引用、排除项、缺口
    P->>B: 票面和已校验的知识
    B-->>P: 分析、候选或待确认问题
    opt Python 显式开启且存在补查请求
        P->>A: 仅请求票的缺口、范围和预算
        A-->>P: 新调查结果
        P->>B: 合并知识后重跑请求票
        B-->>P: 更新逐票结果
    end
    P-->>U: 报告和反馈表
    opt 用户纠偏
        U->>P: 导入反馈、预览并执行续跑
        P->>B: 有效修订、父轮和可复用证据
        B-->>U: 新一轮报告，重新核验候选
    end
```

- **收尾**处理同次分析的轮次触顶、截断和格式问题。先提取可归属片段并本地合并，有缺口且预算和会话允许时再做一次受限输出。部分结论可供续跑。当前仍有同路径补证被去重等边界，见[复验记录](docs/superpowers/execution/2026-12-10-adaptive-repair-recheck.md)。
- **补查**需要新增源码调查。Python 的 `run_three_agent_workflow(..., followup_rounds=1)` 可开启一次，默认关闭。CLI 首跑、直接调用图和反馈续跑没有统一自动补查保证。
- **反馈**由用户改变目标、回答问题或否定候选。导入修订后选择会话，重新分析并发布。若目标或禁改范围变了，应人工核对新差异。当前尚未全面实现旧证据失效和禁改路径强制拦截。

### 注入自己的业务 Skill

把规则写入 `./line-skills/playback/SKILL.md`，运行时传 `--skills-dir ./line-skills`。仓内也可放在 `.claude/skills/`。若本轮必须使用指定修复指南，另传 `--repair-skill PATH_OR_NAME`。以下示例中的检查命令需换成业务仓实际可执行的命令。

```markdown
---
name: playback
description: 回放时间轴修改前核对时区和共享组件
profiles: bugfix
must_investigate: true
required_checks:
  - npm test -- timeline
---
先对照设备时间和浏览器时间。记录偏差发生在哪一层。
共享组件由另一团队维护，修改前先向用户说明影响范围。
```

正文可自由描述业务语义。分级时 `must_investigate` 要求调查，`forbid_l1` 只禁止 L1。声明 `required_checks` 提供检查线索，实际执行和通过必须看回执。工作区规则与仓级规则的适用范围不同。核对 `skill-manifest.json`、分级理由和工具记录，区分发现、读取和采纳。未声明 profiles 的仓内规则默认按需读取，可用 `BUGFIX_REPO_SKILLS=strict` 或 `off` 收紧。

## 安装

首次联调可用 `pip install -e ".[agent1,platform]"`，按下文示例用两个 heuristic 模式验证产物。真实调查和分析需另装 SDK、配置模型并切换两阶段为 sdk。

```bash
# 建议使用 venv
python3 -m venv .venv && source .venv/bin/activate

pip install -e ".[dev]"     # 两边开发：pydantic / openpyxl / langgraph + pytest
pip install -e ".[agent1]"  # 只装 Agent-1（openpyxl）
pip install -e ".[platform]" # 只装平台（langgraph）
pip install -e ".[sdk]"     # 可选：Agent-2/3 Claude Agent SDK（需本机 Claude Code CLI）
pip install -e ".[http]"    # 可选：FastAPI + uvicorn（S4）
pip install -e ".[build]"   # 要跑 packaging/build.py 编译 exe 时必须（PyInstaller）
```

复制环境变量模板：

```bash
cp .env.example .env
# 常用：ANTHROPIC_API_KEY、BUGFIX_ANALYZE_MODE、BUGFIX_CARTOGRAPHY_MODE、BUGFIX_SKILLS_DIR
```

CLI 启动时读取 **CWD 下的 `.env`**（`bugfix-agent` / `bugfix-platform` 都读，实现见
`contracts/bugfix_contracts/env.py`）。规则：

- **已存在的环境变量优先** —— 平台注入的凭据不会被仓里的 `.env` 覆盖
- 换文件用 `BUGFIX_ENV_FILE=/path/to/env`
- 不做变量展开；`BUGFIX_ANALYZE_LIMIT=` 这种空值就是空（=不限）

| 变量 | 说明 |
|------|------|
| `ANTHROPIC_API_KEY` | 有则 Agent-2 cartography / Agent-3 analyze 默认走 SDK |
| `ANTHROPIC_BASE_URL` / `ANTHROPIC_MODEL` | 可选网关 / 模型覆盖 |
| `BUGFIX_ANALYZE_MODE` | Agent-3：`heuristic` \| `sdk`（显式覆盖默认） |
| `BUGFIX_ANALYZE_LIMIT` | 单次 run 最多 enrich 几张软定位票（空=不限） |
| `BUGFIX_APPLY_FIX` | Agent-3 是否允许逐票改码（`1`/`true`；默认关；等价 `--apply-fix`） |
| `BUGFIX_ANALYZE_MAX_TURNS` | 分析主请求上限，实际发放受剩余额度和收尾预留限制 |
| `BUGFIX_AGENT3_MAX_TURNS` | 逐票分析预算，SDK 上报与平台扣量分别记录 |
| `BUGFIX_CARTOGRAPHY_MODE` | Agent-2：`heuristic` \| `sdk`（有 key 时默认 sdk） |
| `BUGFIX_SKILLS_DIR` | Agent-2/3 额外 overlay skill 根目录（`os.pathsep` 分隔；与 `--skills-dir` 合并，overlay 优先） |

---

## 使用

### 1）Agent-1（图外：skill / prepare-batch）

CSV 可直接组票。Excel 先通过 `bugfix-agent xlsx-to-raw --help` 查看转换参数，转为原始 JSON。下例先检查 CSV 列映射，再用同一份 CSV 组票。

```bash
bugfix-agent preflight --source ./defects.csv
```

在 Claude Code 中按 `agent1/skills/defect-batch-prepare/`（纯文档）调用规则管线（规则跑完后可用 `apply-review` 回写意图复核），或：

```bash
bugfix-agent prepare-batch \
  --product-line hc \
  --source ./defects.csv \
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

### 2）LangGraph 跑 Agent-2→3（需要已有 defect-batch）

```bash
bugfix-platform run \
  --work-dir ./path/to/target-repos \
  --product-line hc \
  --defect-batch /tmp/defect-batch.json \
  --posture alpha \
  --cartography-profile micro_frontend \
  --cartography-mode heuristic \
  --routing-mode shadow \
  --analyze-mode heuristic \
  --out-dir /tmp/bugfix-out
```

`--out-dir` 在成功或失败时都会尽量写入已产出的 artifact：

- `defect-batch.json`
- `code-knowledge.json`
- `analysis-report.json`

stdout 会打印摘要：`ok` / `stage` / `funnel` / `profile` / `summary`。

常用开关：

| 参数 | 含义 |
|------|------|
| `--product-line` / `--posture alpha\|beta` | 可省略。提供时须与 `defect-batch.json` 中的 `productLine` / `posture` 一致。要改变批次的产品线或筛选模式，重新运行 Agent1 的 `prepare-batch`。 |
| `--cartography-profile electron_node\|micro_frontend\|device_web\|unknown` | Agent-2 仓型（调用方给定，不探测；省略则为 `unknown`） |
| `--cartography-mode heuristic\|sdk` | Agent-2 enrich 模式 |
| `--skills-dir DIR` | Agent-2/3 注入仓特异性 skill（可重复；overlay 优先于包内置；见 `docs/prompts/agent2/`） |
| `--agent3-mcp-tool MCP_TOOL` | 为本次 Agent 3 运行授权一个业务 MCP 工具，可重复传入 |
| `--analyze-mode heuristic\|sdk` | Agent-3 enrich 模式（产品路径是 sdk；heuristic 留给无 key 测试） |
| `--routing-mode off\|shadow\|adaptive` | 关闭、旁观或实际分流，也可设置 BUGFIX_ROUTING_MODE |
| `--repair-skill PATH_OR_NAME` | 指定必需的修复指南，续跑也可使用 |
| `--apply-fix` | 逐票授权隔离改码，仍须通过编辑条件（默认关） |
| `--skip-agent2` / `--skip-agent3` | 调试跳过；`skip-agent2` 必须与 `skip-agent3` 同开（Agent-3 依赖 code-knowledge） |
| `--open-mr` | 仅改报告 `integrateMode` 标志；**必须同时 `--apply-fix`**；当前不会真正开 MR |

Agent 3 使用 SDK 模式时，可为本次运行批准业务仓 `.mcp.json` 中的具体工具。CLI 使用 `--agent3-mcp-tool mcp__business_docs__search`，HTTP 使用 `options.agent3McpTools`，Python 库和 LangGraph 输入使用 `agent3_mcp_tools`。工具名列表默认为空。

### 3）HTTP 服务

```bash
bugfix-platform serve --host 127.0.0.1 --port 8787
```

```bash
# 创建 run（202）
curl -sS -X POST http://127.0.0.1:8787/v1/runs \
  -H 'content-type: application/json' \
  -d '{
    "workDir": "/abs/path/to/repos",
    "productLine": "hc",
    "defectBatch": "/abs/path/to/defect-batch.json",
    "posture": "alpha",
    "options": {
      "routingMode": "shadow",
      "analyzeMode": "heuristic",
      "cartographyMode": "heuristic",
      "cartographyProfile": "micro_frontend",
      "skillsDirs": ["./line-skills"]
    }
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
    product_line="hc",
    defect_batch=batch,
    posture="alpha",
    cartography_profile="micro_frontend",
    cartography_mode="heuristic",
    analyze_mode="heuristic",
    extra_skill_dirs=["./line-skills"],
)
assert result.ok and result.stage == "done"
knowledge = result.artifacts.code_knowledge
report = result.artifacts.analysis_report

# 或直接 invoke LangGraph（须自带 defect_batch）
graph = create_three_agent_graph()
final = graph.invoke({
    "work_dir": "./repos",
    "product_line": "hc",
    "posture": "alpha",
    "defect_batch": batch.model_dump(),
    "cartography_profile": "micro_frontend",
    "cartography_mode": "heuristic",
    "analyze_mode": "heuristic",
    "open_mr": False,
    "skip_agent2": False,
    "skip_agent3": False,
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
bugfix-agent prepare-batch --source ./your.csv --product-line hc --out /tmp/db.json
python -c "import json;print(json.load(open('/tmp/db.json'))['funnel'])"

# 强制不走 LLM，便于本地联调
bugfix-platform run --work-dir ./repos --defect-batch /tmp/db.json \
  --cartography-profile device_web --cartography-mode heuristic \
  --analyze-mode heuristic --out-dir /tmp/out

# 段失败时看 stdout 的 stage / error（agent2|agent3）
# 注入假 Agent 做单测：run_three_agent_workflow(..., agent2=..., agent3=...)
```

给 `bugfix-platform run` 或 `resume` 加 `--trace-mode detailed`，可在终端实时查看模型正文、工具调用和结果预览、补查或补救，以及最终 Markdown 报告。终端进度和报告走 stderr，stdout 保持 JSON。完整可见 SDK 会话写到产物目录的 `logs/*.jsonl`，可能含业务源码和附件数据。默认 `summary`，可用 `--trace-mode off` 关闭，也可通过 `BUGFIX_TRACE` 设置默认值。Nexas 使用参数文件里的 `"trace_mode": "detailed"`。

SDK analyze 排障：

1. `pip install -e ".[sdk]"` 且本机可跑 Claude Code CLI  
2. `.env` 中配置 `ANTHROPIC_API_KEY`  
3. 遇到 `analyze=sdk_fallback` 时，核对 `analysisStatus`、阻断原因和已保留的证据。降级结果不能当成完整的 SDK 分析。

---

## 关键数据契约

三个主要产物的 schemaVersion 当前为 `0.4.0`，与平台包版本、HTTP 响应版本、路由策略版本分别管理。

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
- `clusters[]`：**仅** `pool=strict` 的簇（`clusterId = productLine::module::tag::intent`）
- `tickets[]`：全量票；含蒸馏字段 `observed` / `expected` / `steps`、`expectQuality`、`reasonCode`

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
- 实仓怎么打分：[`docs/field-eval/agent3/README.md`](docs/field-eval/agent3/README.md)（`evals/eval_agent3.py`）

仓特异性 skill 写法与注入位置：[`docs/prompts/agent2/`](docs/prompts/agent2/)（Agent-3 共用，见 [`docs/prompts/agent3/`](docs/prompts/agent3/)）。`profiles: bugfix` 两边都加载；overlay 压过包内置 SOP。

**匹配池（默认进入 Agent-2/3）：** `strict` | `locatable_only` | `needs_info`  
（`hard_reject` / `security` / `excluded` 默认不分析）

---

## 反馈、续跑与提交

运行和发布范围见[当前验收状态](docs/architecture.md#验收状态)。历史产物须通过当前读取器校验，不兼容时保留原目录并重新生成。

填写本轮的 `defects/<票号>/feedback-form.md`，写清新增事实、否定的方案、当前目标和禁改范围。下例中的 D1 换成真实票号。

```bash
OUT=/tmp/bugfix-out
bugfix-platform feedback --root "$OUT" --file "$OUT/defects/D1/feedback-form.md"
bugfix-platform resume --root "$OUT" --defect-id D1
bugfix-platform resume --root "$OUT" --defect-id D1 --execute
```

导入会保存修订。第二条命令只预览会话决定，第三条重新分析。需要指定已导入版本时，对单票传 `--revision-id`。需要本轮生成候选时，在执行命令加 `--apply-fix`。批量处理已填写表单可用 `resume --root "$OUT" --all-filled --execute`。

候选补丁的 `patch.commitMessage` 由修复模型根据实际差异生成。验收逐票补丁后，在业务仓库暂存这张票的变更，再运行：

```bash
bugfix-platform commit --root <产物目录> --defect-id <票号>
```

命令核对报告与最新逐票快照、候选补丁摘要及 Git 暂存内容，使用该轮的提交信息创建本地 Git 提交并返回 `commitSha`。提交目标须是快照记录的 Git 仓库根目录。缺少补丁摘要或模型提交信息的旧候选须重新生成。

配置参见 `.env.example`：模型窗口/模态均是声明，不自动当已验证能力；Agent2 默认每组8票，支持整批新组数/时间预算及可选完成组缓存（缓存目录放在业务工作区外）。业务技能可通过显式目录或 `BUGFIX_SKILL_ALLOWLIST` 选择；仓内 `.claude/skills` 未写 `profiles` 的业务 skill 默认全 stage 可用（正文按需载入），`BUGFIX_REPO_SKILLS=strict|off` 可改回严格/关闭，跳过项一律记账。真实模型 smoke 与业务效果须另行实测。

## License

MIT
