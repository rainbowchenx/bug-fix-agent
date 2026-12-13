# Agent-3：全程 SDK 分析 + 开关控制改码

> 日期：2026-11-11  
> 当前行为以[架构与验收状态](../../architecture.md)为准。
> 基线：[三 Agent 正式架构](2026-11-03-three-agent-architecture.md) · [Agent-3 D 组](../../archive/specs/2026-10-30-agent3-defect-analyst-discussion.md)

## 1. 目标

Agent-3 默认**全程用 Claude Agent SDK**，吃 Agent-1 票切片 + Agent-2 仓图/软起点，按条产出**完整分析报告**（定位、根因、修复方案或分类阻断）。

## 2. 运行与续跑

- 业务入口固定使用 SDK。缺少模型凭证或调用失败时记录阻塞原因。启发式路径仅用于内部离线测试。
- 无有效线索时结束本票。有线索但信息不足时允许有限补查，缺少关键事实时生成反馈表，继续下一票。Agent-2 无候选时仍允许 Agent-3 搜索。
- 首跑用 `--apply-fix` 授权改码。续跑用 `--execute --apply-fix` 自动处理已填表或新导入反馈的票。CLI 省略 `--execute` 时只预览，单独传改码开关会报错。
- 分析和修复分别计时。格式纠错不占分析轮次，仍占用分析时间和费用。未完成的分析保留已验证字段并阻止改码。

## 3. 交付和验证

目标、根因和代码证据齐备才允许在批次隔离工作区改码。模型须对照验收目标引用真实增删行，说明改动如何改变触发行为。复核缺失时可补交一次只读报告。复核、有效检查和 Git 状态均通过后才提交隔离分支。未通过时保留诊断和失败原因。平台不自动推送远端。

参见[无人值守用例](../../../tests/platform/test_unattended.py)和[试点回归](../../../tests/platform/test_release_guards.py)。

## 4. 效果评估

单测只保证走对流程。实仓报告用 [`docs/field-eval/agent3/README.md`](../../field-eval/agent3/README.md)：G0 过程必须满分，再看 loc@k、结局桶、根因人分。脚本：`evals/eval_agent3.py`。
