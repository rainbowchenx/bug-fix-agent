# 跨 Agent 数据契约

目录名保留历史路径。当前字段、读取版本和兼容规则以 [Pydantic 模型](../../../contracts/bugfix_contracts/) 为准。另见[当前架构](../../architecture.md)和[实施计划](../../superpowers/plans/2026-12-06-adaptive-repair-plan.md)。

## 耦合规则

```text
Agent-1 ──defect-batch──► Agent-2 ──code-knowledge──► Agent-3 ──analysis-report──► 人/下游
                ▲                      ▲
                └──── 仅 artifact + Pydantic 校验；禁止跨包调内部函数 / 共享 transcript
```

| Artifact | 生产者 | 消费者 | Schema |
|---|---|---|---|
| `raw-defects`（入口） | 平台 CSV / Excel / JSON | Agent-1 | [raw-defects-entry.md](raw-defects-entry.md) |
| `defect-batch` | Agent-1 | Agent-2、Agent-3 | [defect-batch-guide.md](defect-batch-guide.md) |
| `code-knowledge` | Agent-2 | Agent-3 | [code-knowledge.md](code-knowledge.md) |
| `analysis-report` | Agent-3 | 人 / 下游 | [analysis-report.md](analysis-report.md) |

代码 SSOT：`contracts/bugfix_contracts/*`。样例：`samples/*.json`。

## 匹配池（后续步骤默认）

`strict` | `locatable_only` | `needs_info`  
（`hard_reject` / `security` / `excluded` 默认不进入匹配与分析）

消费 `defect-batch` 前先看 [defect-batch-guide.md](defect-batch-guide.md)。

## 包边界（Python）

| 包 | 路径 | 依赖 |
|---|---|---|
| contracts | `contracts/bugfix_contracts` | pydantic |
| Agent-1 | `agent1/bugfix_agent1` | contracts + ingest |
| cartographer (Agent-2) | `platform/bugfix_platform/agents/cartographer` | contracts + fs + `sdk/skill_inject` |
| analyst (Agent-3) | `platform/bugfix_platform/agents/analyst` | contracts + `sdk/skill_inject` |
| workflow | `platform/bugfix_platform/workflow` | 组织校验、分级、调查、分析与报告发布 |

## 交接验收

票号、目标版本、源码引用与候选摘要需能在下一阶段核对。历史样例只用于理解字段。尤其注意检查回执经过模型序列化和恢复后仍须保留目标、版本与环境，当前缺口见[复验记录](../../superpowers/execution/2026-12-10-adaptive-repair-recheck.md)。
