# 文档归档

本目录存放**已完成或已被现行实现取代**的历史设计、调研与实施计划。  
**现行权威文档**仍在原路径，见下表；归档内容仅供追溯，不作为实现依据。

## 现行文档（勿迁入本目录）

| 路径 | 用途 |
|---|---|
| [docs/architecture.md](../architecture.md) | 当前架构与验收状态（随代码复核） |
| [docs/contracts/v0.1/](../contracts/v0.1/) | 跨 Agent 产物契约说明 |
| [docs/cartography/](../cartography/) | Agent-2 仓型读码策略 |
| [docs/prompts/](../prompts/) | overlay skill 写法 |
| [docs/field-eval/](../field-eval/) | 实测评测与公司试点 |
| [docs/defect-input-analysis/_stage1-rules.md](../defect-input-analysis/_stage1-rules.md) | Agent-1 筛池规则 SSOT（skill 引用） |
| [docs/superpowers/](../superpowers/) | **仍生效**的正式规格与进行中计划 |

## 本目录结构

| 子目录 | 内容 |
|---|---|
| `notes/` | 早期 harness 笔记、缺陷输入 pipeline 草稿 |
| `plans/` | 已落地或已被后续计划取代的实施计划 |
| `specs/` | 探讨稿、中间设计稿（非正式架构 SSOT） |
| `research/` | SOTA / Seer 等外部调研与原始摘录 |

历史路径对照（检索旧链接时用）：

- `docs/research/*` → `docs/archive/research/*`
- `docs/superpowers/plans/<已归档计划>` → `docs/archive/plans/`
- `docs/superpowers/specs/<探讨/中间稿>` → `docs/archive/specs/`
- `docs/agent-harness-design-notes.md` → `docs/archive/notes/agent-harness-design-notes.md`
- `docs/defect-input-analysis/_pipeline.md` → `docs/archive/notes/defect-input-pipeline.md`
