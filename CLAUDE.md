# CLAUDE.md

Guidance for working in this repository.

## 项目定位

`bugfix-agent`：三 Agent 缺陷分析工作流（**Python**）。源码按产品切开，两边只共享契约。

```text
Agent-1（图外：skill / prepare-batch）→ defect-batch
        │
        ▼
validate_batch → Agent-2 → validate → Agent-3 → validate
                   code-knowledge        analysis-report
```

- Agent-1 不在 LangGraph 内；入口是 `bugfix-agent` CLI（`prepare-batch` / `apply-review` / `preflight` / `xlsx-to-raw` / `self-check`），`agent1/skills/defect-batch-prepare/` 只提供操作文档（无脚本）
- 编排：LangGraph Python 只跑 Agent-2→3（`platform/bugfix_platform/workflow/graph.py`）；CLI 是 `bugfix-platform`
- 跨段只传落盘 JSON + Pydantic 校验；Agent-1 与平台禁止互相 import
- Agent-2/3 可注入仓特异性 overlay skill（`.claude/skills`、`workDir/.bugfix/skills`、`--skills-dir` / `BUGFIX_SKILLS_DIR`）；overlay 压过包内置 SOP。发现逻辑：`platform/bugfix_platform/sdk/skill_inject.py`。写法见 `docs/prompts/agent2/`。
- 仓内 `.claude/skills` 未写 `profiles` 的业务 skill **默认每个 stage 都可用**（正文按需 Read，不塞进 prompt）；`BUGFIX_REPO_SKILLS=strict|off` 可改回严格/关闭。被跳过的仓内 skill 一律记账（manifest `skipped` + 产物 `skillDiscovery` + stderr `[skills]` 行），**不许静默缺失**（G2 P0）。
- Agent-2 cartography / Agent-3 analyze 默认可走 Claude Agent SDK（只读）。Agent-3 匹配池票全程 analyze（`needs_info` 除外）；无 key 的 SDK 路径记 `other_blocked`，不装启发式分析。`--apply-fix` 默认关
- 旧 TypeScript 簇级 BugFix / npm LangGraph 路径已退役

设计文档：
- `docs/superpowers/specs/2026-11-03-three-agent-architecture.md` — 正式架构
- `docs/cartography/` — 仓型分析（`README.md` 索引 + 每类一份完整走读：micro-frontend / device-web / electron）
- `docs/contracts/v0.1/` — 契约
- `docs/superpowers/specs/2026-10-23-report-agent-decision-followup.md` — 语言栈 / 去 SWE / 退役 TS 决策

## 常用命令

```bash
pip install -e ".[dev]"
pip install -e ".[sdk]"          # 可选：Agent-2/3 Claude Agent SDK
pytest -q
bugfix-agent preflight --source raw.csv      # Agent-1 Step 0：列映射体检
bugfix-agent prepare-batch --product-line hc --source raw.json --out /tmp/defect-batch.json
bugfix-agent apply-review --batch /tmp/defect-batch.json --overrides review.json --out /tmp/defect-batch.json
bugfix-platform run --work-dir ./repos --product-line hc --defect-batch /tmp/defect-batch.json --cartography-profile micro_frontend --posture alpha --skills-dir ./line-skills --out-dir /tmp/out
```

- Python ≥ 3.11；依赖见 `pyproject.toml`（核心 `pydantic`；Agent-1 extra `openpyxl`；平台 extra `langgraph`；SDK / HTTP 为 optional extra）
- 测试在 `tests/`（按 `agent1/` / `platform/` / `contracts/` 切开）；缺陷样本夹具在 `tests/fixtures/defect-batch/`；Agent-2 读码夹具在 `tests/fixtures/repos/`

## 架构要点

| 路径 | 职责 |
|---|---|
| `contracts/bugfix_contracts/` | 契约 SSOT（含 `load_defect_batch`，两侧共用） |
| `agent1/bugfix_agent1/` | Agent-1：ingest + defect_batch + CLI |
| `agent1/skills/defect-batch-prepare/` | Agent-1 Claude Code skill（纯文档 + 评测） |
| `platform/bugfix_platform/agents/cartographer/` | Agent-2（仓型由调用方传入；读码策略见 `docs/cartography/`，夹具评测见 `tests/fixtures/repos/`） |
| `platform/bugfix_platform/agents/analyst/` | Agent-3 |
| `platform/bugfix_platform/sdk/` | Agent-2/3 Claude Agent SDK + overlay skill 发现 |
| `platform/bugfix_platform/workflow/` | LangGraph 父编排 + 门禁 |
| `platform/skills/` | Agent-2/3 包内置 SOP（不含 Agent-1 skill） |

约束：全自动无断点；凭据只走环境变量；最小 diff / 验证驱动精神保留在仍生效的 skills 中。
