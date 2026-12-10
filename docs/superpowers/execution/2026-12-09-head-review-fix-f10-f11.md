# HEAD 审核修复：F10～F11（验证身份与定向补查）

> 本文保留当次版本的结论。当前修复状态见[逐项复验](2026-12-10-adaptive-repair-recheck.md)和[实施计划](../plans/2026-12-06-adaptive-repair-plan.md)。

依据：`2026-12-09-adaptive-repair-head-review.md`。接在 F6～F9 之后。默认 `off` 不变。F10 与 F11 都改了 `attempt.py`，合成一次提交。

## 改了什么

| 发现 | 修复 | 位置 |
|---|---|---|
| F10 验证串票/串目标 | 分级先核对身份：记录的票号、仓、目标不属于本票直接记缺口、不计分；单目标时绑定到其他 targetId 也拒绝 | `agents/analyst/verification.py` `_grade_one` |
| F10 旧目标版本冒充 | 目标版本取 `continuation.target_digest(expected)`；记录的目标版本不等于当前版本记"covers an older target version"；候选摘要不符的通过记 stale，不符的失败/阻塞只记缺口不计入 | 同上；`attempt.py` `_attach_verification_grade` 传 `defect_id`、`target_versions` |
| F10 人工验收版本 | 人工接受必须与当前目标版本一致（已知时） | `_manual_accepts` |
| F11 补查缺口没进调查 | Agent-3 的补查请求带上有效目标、目标版本、已排除范围（`ruledOut`）、禁改项（用户反馈行 → `constraints`）、剩余问题和预算；顺带修了 `focusPaths` 永远为空（候选被先转成字符串） | `attempt.py` `_followup_request_for` |
| F11 透传 | `probe_evidence.requests` 透传上述字段与 `parentAttemptId` | `workflow/followup.py` |
| F11 去重合并 | 按票、父轮、目标版本、问题签名去重，逐票合并（列表并集、预算取小、目标取最后一条） | `agents/cartographer/investigation.py` `followup_requests_by_ticket` |
| F11 进入最终请求 | `CartographyRequest.followup_requests` 只带本组被请求的票；提示里该票多一个 `followup` 对象和一段约束说明，其他票不变；补查请求进缓存身份，不复用旧调查结论 | `sdk/cartography.py` `_build_prompt`、`investigation.py` |
| F11 旧候选撤销 | 合并补查结果时，补查在 `ruledOut` 里点名的旧候选被撤下；其他票原样保留 | `agents/analyst/reentry.py` `_merge_match` |

## 验证

- `test_verification_levels.py`：异票/异仓/异目标、旧目标版本、旧候选摘要、人工验收版本 4 个反例。
- `test_followup_request_reaches_prompt.py`：用"保留控件改成移除，禁止修改公共库"反馈，断言请求字段、去重合并、最终 SDK 提示含问题/禁改项/已排除/预算且只有一票带 `followup`、缓存不复用、旧候选撤销且旁票不变。
- `py -3.12 -m pytest -q`：1245 passed，6 skipped。

## 未做

- "实际差异"（真实仓上补查后补丁不碰公共库）需要真实 SDK + 业务仓，留到 G4。
- 禁改项目前是用户反馈原文，没有结构化路径；Agent-2 只按提示遵守，平台侧没有按路径硬拦。
