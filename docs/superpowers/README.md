# Superpowers 规格与计划

区分**正式 / 仍生效**与**已归档**文档。实现与评审以正式文档 + 当前代码为准。

## 正式规格（保持本目录）

| 文档 | 角色 |
|---|---|
| [specs/2026-11-03-three-agent-architecture.md](specs/2026-11-03-three-agent-architecture.md) | 三 Agent 正式架构 |
| [specs/2026-10-23-report-agent-decision-followup.md](specs/2026-10-23-report-agent-decision-followup.md) | 语言栈 / 去 SWE / 退役 TS |
| [specs/2026-10-30-defect-screen-cluster-design.md](specs/2026-10-30-defect-screen-cluster-design.md) | 筛池与分簇设计（Agent-1 skill 引用） |
| [specs/2026-11-11-agent3-sdk-analyze-and-gated-fix.md](specs/2026-11-11-agent3-sdk-analyze-and-gated-fix.md) | Agent-3 SDK 分析与门控修复 |
| [specs/2026-12-06-adaptive-repair-design.md](specs/2026-12-06-adaptive-repair-design.md) | 自适应修复设计 |

## 进行中 / 近期计划

| 文档 | 角色 |
|---|---|
| [项目知识、开发规范与缺陷行为验证](plans/2026-12-20-project-guidance-and-verification.md) | 阶段一和阶段二已落地。现场试跑、Git 历史检索和源码提供对照实验仍待后续 |
| [单工作流、批量反馈与产物精简](plans/2026-12-19-workflow-feedback.md) | 代码已按计划落地。真实 DSL 文件往返仍需在部署环境验收 |
| [plans/2026-12-14-analysis-speed-and-quality.md](plans/2026-12-14-analysis-speed-and-quality.md) | 已完成第二阶段及 12 月 16 日输出纠错、减少重复调查、报告与计时调整。待同批现场验收，流水线和并发暂缓 |
| [plans/2026-12-06-adaptive-repair-plan.md](plans/2026-12-06-adaptive-repair-plan.md) | 自适应修复实施计划 |

## 归档

早期 MVP / Phase 计划、三 Agent 探讨稿、证据质量中间稿等已迁至 [docs/archive/](../archive/README.md)（`plans/`、`specs/`）。  
现场实测与公司试点见 [docs/field-eval/](../field-eval/)，勿与规格混放。

当前实现总览：[docs/architecture.md](../architecture.md)。
