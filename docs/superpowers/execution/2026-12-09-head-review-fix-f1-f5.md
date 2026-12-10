# HEAD 审核修复：F1～F5（解析与归并）

> 本文保留当次版本的结论。当前修复状态见[逐项复验](2026-12-10-adaptive-repair-recheck.md)和[实施计划](../plans/2026-12-06-adaptive-repair-plan.md)。

依据：`2026-12-09-adaptive-repair-head-review.md`。基线 `2eceb17`。默认开关不变。

## 改了什么

| 发现 | 修复 | 位置 |
|---|---|---|
| F1 同票后段被丢 | 同票多段逐字段合并：列表元素并集，置信取低，处置冲突置空并写入待定问题；某段字段类型错误不挡另一段的有效值 | `sdk/match_payload.py` `merge_match_items` |
| F1 收尾只看票号 | 缺票、重复票、只有票号/空数组的票都触发收尾；收尾结果替换主调用空壳 | `sdk/cartography.py` `tickets_needing_closing`；`agents/cartographer/handoff.py` |
| F2 每条消息只取首对象 | `parse_analyze_fragments` 按出现顺序枚举全部对象（完整 + 尾部局部）并合并；正常、收尾、降级三条路径同一枚举 | `sdk/analyze.py` |
| F3 他票对象混入 | 顶层 `defectId` 与当前票不符的对象在归一化前隔离（正常/收尾/降级都传 `expected_id`） | `sdk/analyze.py` `_foreign_defect` |
| F4 坏候选崩溃 | `isolate_bad_candidates` 先隔离非对象/无路径候选，再把 `candidate:N` 从原下标改写到隔离后下标；指向被隔离候选的引用去掉，supported 降为 unverified | `sdk/analyze.py` |
| F4 降级被自报决策覆盖 | 降级只回填诊断白名单 `proposedFix` / `suggestedVerify`；`outcome` / `confidence` / `blockers` / `patch` 锁定在阻断构造 | `sdk/analyze.py` `finish()` |
| F5 跨段关系丢失 | 合并时把片段内 `candidate:N` 改写成合并后下标；问题的 `relatedClaimIds` 在全部片段合并后再校验（单段时仍隔离） | `sdk/analyze.py` `merge_analysis_fragments` |
| F5 后段解决不生效 | 同 ID 问题后段 answered/resolved/reopened 覆盖前段，已关闭问题不再留在 openQuestions；同 ID 结论陈述一致并证据，冲突保留前段、降 unverified，两种陈述写入待定问题 | 同上 |
| F5 收尾仍可调工具 | cartography 收尾 `allowed_tools=[]`，禁用 Read/Grep/Glob/Bash 等，不挂 MCP，`can_use_tool` 与 `.*` PreToolUse hook 全拒 | `sdk/cartography.py` |

## 验证

- 反例：`tests/platform/test_head_review_parsing.py`（15 条，修复前 14 条失败）；`tests/platform/test_cartography_sdk.py` 新增收尾零工具、空壳票收尾 2 条。
- 五种包装（多文本、同文本两对象、两围栏、structured 重复、尾部截断）合并结果一致。
- `py -3.12 -m pytest -q`：1226 passed，6 skipped。

## 未做

- G0/G1 真仓/真实 SDK 复验：需要真实凭据与仓，留空待验。
