# 当前项目架构

[架构图与使用流程](../README.md#架构) · [目标设计](superpowers/specs/2026-12-06-adaptive-repair-design.md) · [实施计划](superpowers/plans/2026-12-06-adaptive-repair-plan.md) · [修复复验](superpowers/execution/2026-12-10-adaptive-repair-recheck.md)

本文说明 `d0eb1ba` 的实际调用关系。Agent 1 与 Platform 分开部署，通过 [contracts](../contracts/bugfix_contracts/) 共享模型。平台内部可直接传递已校验对象，产物目录供交付、追溯和续跑使用。下文平台路径相对 [platform/bugfix_platform](../platform/bugfix_platform/)。

## 正式链路

| 入口 | 执行范围 | 关键区别 |
|---|---|---|
| bugfix-agent | 图外组票 | preflight 核列，prepare-batch 产出批次，apply-review 可回写复核并重算簇 |
| bugfix-platform run、HTTP、Python | workflow/run.py 调用 workflow/graph.py | 输入已有批次。图依次校验批次、知识与报告。HTTP options.routingMode 对应命令行 --routing-mode |
| LangGraph 直接部署 | workflow/graph.py | 只执行主图，图外包装器的可选补查不会自动运行 |
| feedback、resume | workflow/resume.py | 导入修订，核父轮和会话，复用已存知识并调用 Agent 3。预览、执行、授权编辑分开 |
| commit | workflow/commit.py | 按当前快照、候选与暂存内容核对后本地提交。用户负责复核、应用和暂存 |

## 每阶段产生什么，下一阶段如何使用

1. **缺陷输入**。Agent 1 输出 defect-batch.json，保留票号、来源、预期、现象、分池和聚类。平台先选票。聚类用于组织同类缺陷，不直接决定修改范围。
2. **共享准备**。agents/cartographer/shared.py 发现物理仓、文件、模块、入口和 Skill。[工程画像](cartography/README.md)由调用者选择。非 Git 外层可以有多个真实根。同名路径必须携带仓身份。
3. **逐票分级**。workflow/routing.py 复用文件表定位，在定位集合上统计重复签名，应用适用规则。agents/analyst/adaptive_route.py 给出等级、理由和是否调查。off 不分流，shadow 记录建议，adaptive 才向调查器传入执行决定。等级、实际进组、编辑资格和验证等级分别记录。
4. **调查交接**。agents/cartographer/investigation.py 负责选组、进度和复用，sdk/cartography.py 处理真实调查与受限收尾，handoff.py 校验并交接。code-knowledge.json 提供候选、引用、已排除范围和未决问题。读到源码只能支持对应事实，根因仍需核实。
5. **逐票分析与候选**。agents/analyst/run.py 进入 attempt.py。核验上游引用、当前目标、规则与权限，生成方案、追问或候选。改码在隔离工作区收集补丁、检查和复核信息。正式循环尚待把候选级检查失败完整接入下一次编辑。报告中的验证等级要结合目标版本和回执复核。
6. **发布**。analysis-report.json 与 Markdown 经统一发布路径输出。当前图仍有整批调查等待。先发布独立 L1、跨入口一致补查与最终状态对账是待办。

## 三种继续处理方式

| 触发 | 保留内容 | 下一步 |
|---|---|---|
| SDK 触顶、末尾截断、格式失败 | 已返回的业务片段、工具记录、来源和预算 | 本地提取、隔离、归并。确有缺口且可启动时最多一次受限收尾。不得仅凭不完整结论放行 |
| 需要新的源码证据 | 当前票的问题、聚焦范围、已排除项、约束和版本 | Python 包装器显式 followup_rounds=1 时可重新请求 Agent 2 并刷新相关票。默认 0。收尾与新增调查分别计量 |
| 用户纠偏或回答 | 修订、父 attempt、旧证据、候选和反馈表 | resume 选择续接或新会话。核对旧候选资格、当前禁改范围及新目标，重新决定是否授权编辑 |

## 状态和恢复

- LangGraph checkpoint 表示编排位置。SDK session 仅辅助续接。业务状态以已提交的逐票 attempt、分析快照和 latest 指针为依据。
- agent2/progress.json 按唯一票记录阶段。组内 parse-result.json 保存字段诊断与原始引用。保留日志只便于排查，验收还要核对下游可取回内容。
- 首跑和续跑在产物根使用锁协调写入。汇总缺失时 agents/analyst/report_store.py 可从已提交快照恢复。重新打开后核对票、修订、摘要、费用与引用。
- 排查效率时区分 SDK 实际上报、平台预算扣量和执行耗时。排查 Skill 时区分发现、适用、读取和实际影响。排查 CodeGraph 时核对实际根、projectPath、返回引用和降级原因。

## 验收状态

建议只读试点。1.2 已将冷建图移出分级前的必要路径，Agent 3 仍会在活动目录检查索引。当前同位置增量保全、正式回执版本与跨仓评级、禁改路径执行仍有缺口。旧 G0/G1 只覆盖部分场景，旧 G2 的三类真实样本主要覆盖 L2。真实改码、混合批次发布和业务收益分别在 G3、G4、G5 验收。

[契约说明](contracts/v0.1/README.md) · [离线评估](../evals/README.md) · [实测归档](field-eval/archive.md) · [清理前的历史文档](https://github.com/rainbowchenx/bug-fix-agent/tree/d0eb1baaeadbbe2eb06a865c464e0fa40d9a05e7/docs/superpowers)
