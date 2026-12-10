# 复验修复：F1 / F6 / F10 剩余缺口

依据：`2026-12-10-adaptive-repair-recheck.md`。接在 `d0eb1ba` 之后。默认 `off` 不变；这些修复也作用于 off（公共解析和评级）。

## 改了什么

| 缺口 | 修复 | 位置 |
|---|---|---|
| F1 同键补证丢失 | 列表并集遇到同键对象时互补缺失字段（后段的行号、片段、引用不再丢）；行号/片段/摘要矛盾（同文件不同范围）两条都留；事实同 claim 合并引用 | `sdk/match_payload.py` `_union_list`、`fill_compatible` |
| F1 Agent-3 候选同键 | 合并分析片段时同键候选互补字段，不同范围各占一个下标，`candidate:N` 各自指向自己的片段 | `sdk/analyze.py` `merge_analysis_fragments` |
| F1 非法置信中断归并 | 置信度先判类型再排名；列表/对象/数字只作废该字段，另一段的合法值照用；只有非法值时原样交给领域校验记 `illegal_confidence` | `merge_match_items`、`_confidence_rank` |
| F1 同信封重复票另走收尾 | 收尾判定先本地归并（`merged_matches_by_id`），归并后有内容就不追加 SDK 调用；领域归一化把重复票并到首个位置，后续位置记 `duplicate_ticket_merged`（原文和下标不动，可回查） | `sdk/cartography.py` `tickets_needing_closing`、`agents/cartographer/match_payload.py` |
| F6 归属未定绕过按仓筛选 | 无定位候选时传空仓集而不是 `None`：只有工作区级 Skill 适用；仓内 Skill 不借用其检查，记 `pendingOwner` 待确认；其中有硬约束的，归属未定前不许直交 | `sdk/skill_inject.py` `parse_skill_route_constraints`、`workflow/routing.py` |
| F10 正式对象丢目标摘要 | `_row` 对正式对象先完整 `model_dump` 再统一归一化，嵌套 `targetCoverage` 的目标摘要与环境不丢；字典与 `VerificationRun` 结果一致 | `agents/analyst/verification.py` |
| F10 异票/无身份基线证明 V3 | V3 两侧都须声明环境；已知票、仓时两侧都须声明且一致，身份缺失不算一致 | `_reproduced` |
| F10 契约与生产者不留归属 | `VerificationRun` 增 `defectId`、`repoPath`（可选）；`SkillShellChecks` 回执带票号；`_attach_verification_grade` 在候选只落一个仓时传 `repo` | `contracts/bugfix_contracts/repair.py`、`sdk/skill_session.py`、`attempt.py` |

## 验证

- `test_head_review_parsing.py`：同键补证四种顺序、同文件不同范围、事实合并引用、同信封重复不收尾（空重复仍收尾）、非法置信 3 种类型 × 先后、截断尾段、Agent-3 候选同键。
- `test_verification_levels.py`：字典与正式对象同结果、契约往返保留归属、异票/无身份基线不升 V3、本票基线可升 V3；原 V3 用例补环境，另加"两侧都无环境不算同场景"。
- `test_batch3_skill_repo_route.py`：归属未定时仓内 Skill 记待确认、不借检查、硬约束挡直交。
- 旧用例按新语义调整：`test_investigation_store.py` 同信封重复票不再触发收尾，本地归并出的无引用事实如实记 partial；`test_sdk_match_normalization.py` 重复票归并后接受。
- `py -3.12 -m pytest -q`：1263 passed，6 skipped。

## 未做

- F1 归并后的候选引用下标指向首个位置（原文仍在、后续位置有记账），没有逐字段回指到后段原文。
- F10 生产路径还没有"修改前"检查的产出者，正式入口暂不会给出 V3；`run_check` 未被生产调用，未加归属。
- F9（Agent-3 再次 ensure CodeGraph、按仓记账）和 F11（补查异常回原报告、续跑与各入口统一、禁改与额度的实际执行）需要真实环境核对，本次未改。
- G0/G1、G2 重验仍待真实仓。
