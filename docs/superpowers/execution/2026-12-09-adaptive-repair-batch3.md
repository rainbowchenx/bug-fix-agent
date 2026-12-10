# 批次 3 执行记录（改动 8～10 + P1）

> 本文保留当次版本的结论。当前修复状态见[逐项复验](2026-12-10-adaptive-repair-recheck.md)和[实施计划](../plans/2026-12-06-adaptive-repair-plan.md)。

日期：2026-12-09（Asia/Shanghai）
分支：`cursor/batch3-changes-8-10-c6db`
基线：`review/adaptive-repair@0d1fc93` + kickoff 文档
前置：[G0/G1](2026-12-09-adaptive-repair-g0-g1.md) · [当前进度](../plans/2026-12-06-adaptive-repair-plan.md)

## 本地结果

| 项 | 结果 |
|---|---|
| 全量 `python3 -m pytest -q` | **1175 passed, 15 skipped** |
| 新增 | `tests/platform/test_batch3_skill_repo_route.py`（预算口径 / S8 / S9 / S11 严格门禁 / 分级） |

## 交付摘要

### 任务 A · P1 预算口径

- `TicketTurnBudget.describe()` 增加 `totalOffered`、`requestCap`、`requestCapSource`
- analyze 路径 `stamp_request_cap`：压低 `BUGFIX_ANALYZE_MAX_TURNS` 时与 `ticketLimit` 分列

### 改动 8 · 统一业务 Skill

- S9：显式 `--skills-dir` / `extra_dirs` 覆盖 `BUGFIX_SKILLS_DIR`；来源分 `explicit` / `env`
- S10：补查 `_apply_followup_round` 继承 `repair_skill_path` / `extra_skill_dirs` / `agent3_mcp_tools`；resume / CLI / HTTP 贯通
- 生效清单：`skill-manifest.json` 落盘
- S11：真实 SDK + `BUGFIX_STRICT_SKILL_READ=1` 时，文件型必要 Skill 无 Read 证据则暂停编辑；默认挂载可达（兼容既有 `readCalls=0` 测试）

### 改动 9 · 仓根 / CodeGraph

- `discover_repo_roots`：壳目录默认深度 2，发现 `deep/c`；支持 `explicit_roots`
- `ensure_codegraph`：空/`{}` 统计不再 ready
- `evals/run_live_repo_check.py`：led → `electron_node`
- `evals/g1_probe.py`：已放出仓可用 `--work-dir` 替代

### 改动 10 · 分级与 L1

- `route_from_knowledge` 从 architecture 推导 shared / cross_boundary
- L1 需要具体检查（Skill `required_check`、票面 repro、或 `entry-verify`）
- Skill `force_l2` 约束进入分级；`plan_routes` 加载 overlay 约束

## 未做（停在 G2 前）

- **G2 真仓核查**（三类各 3 票、真实 CodeGraph/SDK、Skill 对照）——需业务仓与授权
- device_web 替代仓仍缺
- 真实改码 / G3
- Agent3 编辑树 ↔ 源仓 CodeGraph 映射的深度 worktree 复用（改动 9 评估脚本与发现已补；映射增强可随 G2 诊断）

## 下一步

按 kickoff 任务 E 跑 G2；通过后再固定路由并进入批次 4。
