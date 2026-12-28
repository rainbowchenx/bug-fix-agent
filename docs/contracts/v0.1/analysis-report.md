> 当前生产契约：analysis-report **0.4.0**（defect-batch 为 **0.5.0**，见 [README](README.md)）。旧 Agent 产物版本明确拒绝，请重新生成。

# analysis-report v0.1

**Producer:** Agent-3 (analyst) · **Consumer:** 人 / 下游

| Field | Type | Notes |
|---|---|---|
| `schemaVersion` | string | `"0.4.0"` |
| `productLine` / `workDir` | string | |
| `generatedAt` | ISO string | |
| `openMr` | boolean | 默认 false；没有 `applyFix` 时禁止开启 |
| `applyFix` | boolean | 默认 false；true 才跑第二段 worktree 改码 |
| `mrUrl` | string \| null | |
| `integrateMode` | `none` \| `single_mr` | openMr 时为 single_mr |
| `summary` | `{ total, byOutcome }` | 浏览用；真源是 tickets[] |
| `boundSkills[]` | string | 本次实际绑定的 analyze skill 名（overlay 在前，包内置在后） |
| `tickets[]` | **每票完整报告** | D2 |
| `runtimeProfile` | object | `agent3Seconds` 为本轮总时长，`agent3SetupSeconds` 为启动耗时，`agent3PersistenceSeconds` 为保存单票结果耗时，`agent3UnattributedSeconds` 为扣除已记录各阶段后的剩余耗时。单位为秒，历史报告可缺省 |

`tickets[].localization.notes` 里带 `analyze=<sdk\|heuristic\|sdk_fallback>` 及降级原因——
判断 Agent-3 到底调用没调用 LLM 看这一处，不要靠猜。

默认只出报告。`--apply-fix` / `BUGFIX_APPLY_FIX` 打开后，可修票才进 worktree fix 会话；空 diff 仍是 `plan_only`。`--open-mr` 本轮仍不真推远端。

### tickets[] 互斥规则

| `outcome` | 必填 | 禁止糊写 |
|---|---|---|
| `patch_ready` / `plan_only` | `proposedFix.summary` | 不可只写 blockers |
| 其它阻断类 | `blockers` | 不可只写「不可修」 |

### outcome 枚举

`patch_ready` · `plan_only` · `needs_test_env` · `needs_ticket_info` · `needs_design_input` · `outside_workspace` · `no_change_needed` · `not_code` · `config_or_dependency` · `unlocalized` · `other_blocked`

### 无需本地改码

这两类结果都不计入修复交付。SDK 分析需要给出 `blockers.detail`、排除本地修复路径的 `rootCause.ruledOut` 和有当前源码引用的受支持结论。搜不到代码、复现失败或缺少环境均不足以得出以下结论。

| outcome | blockers.kind | 必要依据 |
|---|---|---|
| `outside_workspace` | `outside_workspace` | 说明本地调用边界、外部职责和已排除的本地原因 |
| `no_change_needed` | `already_satisfied` | 明确且无冲突的验收目标，当前实现已经满足 |
| `no_change_needed` | `already_fixed` | 还需在 detail 中注明当前 HEAD 可达且涉及引用实现文件的修复提交 SHA |
| `no_change_needed` | `expected_behavior` | 还需引用独立的业务规则文档原文 |

平台核实引用和提交关联，业务因果关系由模型研判。补查仍缺少依据时标为 `unlocalized`，中断时为 `other_blocked`。补查消耗分析预算，纯格式纠错另计。下游若按枚举解析需兼容这两种新增结果。

### tickets[] 字段

| Field | Notes |
|---|---|
| `ticket` | 单信息切片（title/module/tag/intent/obs/exp/steps…） |
| `localization` | candidates + notes；可 `degradedSearch`。候选的 `repoPath` 相对工作目录，`path` 相对该仓。引用上游证据时优先给出 `evidenceId` 和原路径，避免重复抄写源码 |
| `rootCause` | summary / ruledOut / openQuestions |
| `proposedFix?` | summary / steps / targetFiles。目标文件相对于工作目录，多仓时包含仓库目录前缀，例如 `web/src/main.ts`。进入改码前平台会核对并补齐可唯一确定的路径 |
| `patch?` | path / summary |
| `blockers?` | kind / detail / missingInfo? / envNeeds? |
| `analysisStatus` | 已筛除票为 `not_executed`。统计旧报告时按 blockers.kind 区分 excluded、duplicate、security 和 hard_reject，避免计为分析失败 |
| `phaseSeconds` | 可选。按单票累计，含 preparation、分析与补收、edit setup、repair、verification、delivery 等。合并报告保留其他票之前的耗时 |
| `suggestedVerify` | 模型提供 steps，可选 `behavior`（trigger/inputs/action/expected/control/method/command/scenarios/unavailableReason）。平台负责 executed（默认 false）、commands，以及 `guidance`（provided/read/used）。业务 Skill 命令以 `backend=claude_bash`、`blocking=false`、`finalCandidate=false` 记录，仅作诊断，不参与 executed、verifyStatus、返修或提交判断。`coverage=behavior` 的失败会返修并阻止按通过交付；blocked / not_applicable 不消耗返修次数，也不替代平台工程检查。commands 中的 finalCandidate 表示检查对象是否与最终候选摘要一致，`blocking` 缺省为 true。`blocking=false` 且 `reason=baseline_unavailable` 表示改动前已无法执行的项目命令，保留原始结果，不计入有效检查数 |
| `confidence` | high/medium/low |
| `verifyStatus` | passed、failed、blocked 或 skipped。默认 skipped。passed 表示满足提交的校验条件，可能包含非阻塞提醒。blocked 表示仍有必须完成的检查受阻。 |
| `sdkTurnBudgetUsed` | 探索、补证和收尾共用的逐票分析预算消耗。实际首轮上限见 `runtimeProfile.budgets.initialAnalyzeMaxTurns` 和 `needsInfoMaxTurns` |
| `analysisUsage` | `batchReadCalls` 统计批量读取请求，`batchReadRanges` 统计实际返回的合并后源码段数。原生 `readCalls` 单独统计，`readResultLines` 和 `readResultBytes` 包含两种读取。平台发起的格式纠错不占分析调用数和轮次。费用包含格式纠错，同一会话累计账单只计一次 |
| `formatRepairUsage?` | `attempts` 为定向纠错次数，`turns` 为 SDK 报出的纠错轮数之和，`recovered` 表示纠错后通过契约校验 |
| `repairUsage?` | 改码阶段 readCalls、grepGlobCalls、shellCalls、editCalls 按模型发出的工具请求计数，包含失败请求。editCalls 仅统计原生编辑工具。shellEditCalls 是 shellCalls 中能识别出显式写入的请求数，覆盖常用 PowerShell 命令、Node 和 Python 内联脚本。elapsedMs 累加改码会话耗时，firstEditMs、afterLastEditMs 分别记录首次可识别编辑请求前、末次请求后的毫秒数，涵盖原生和脚本编辑。无法识别编辑时为 null，不根据最终补丁推算。跨次重试不计中间平台校验。逐票 attempt 的 `cost` 汇总已知费用，账单不全时标记 `costComplete=false` |

## 0.3.0 主张、问题及反馈

rootCause.claims：claimId、statement、role、status、evidenceRefs、assumptions。supported 引用须能解析至本轮有效 Evidence；片段匹配仅证明引用，运行因果仍需真实观测。rootCause.questions：id、kind、reason、relatedClaimIds、requestedEvidence；blocking/choice 阻断整票编辑，verification/follow_up 保留但不一律阻断。openQuestions 从 questions 派生。

SDK 完整候选先在本地归一化引用并校验，允许 `questions=null`。有结构化问题时，平台由 `questions` 生成 `openQuestions`，模型无需重复填写。仅允许复用同次响应内匹配票号、通过相同校验且符合纠错保护规则的已有文本候选。仍有契约错误时，只在原会话纠正列出的字段，最多 3 次，每次最多 3 轮。失败保留可解析事实和原始响应，标为 `incomplete`，禁止编辑。报告含 attemptId、analysisStatus、actionability、附件读取状态，以及 TicketSlice 的当前 revisionId/sourceDocument/inputQuality。applyFix=false 仍可展示行动资格，但不会执行编辑器。

`feedback` 导入显式字段并继承父版本；`resume --execute` 实际运行报告模式续分析；`--apply-fix` 才允许编辑。expected/steps 未提供则继承，clearFields 显式清空，removeAttachmentIds 撤销附件；父版本未知或损坏拒绝静默回退。feedbackText 累积原文，单次反馈文件保留主要 kind 与来源。

## 改码复核与核心验收目标

改码 SDK 的结构化输出使用 `targetCoverage` 核对最终差异与核心目标，原因写入 `semanticReview`。旧版不含该字段的文本回执沿用原语义复核。字段不增加工作流入参。

| 复核结论 | 处理 |
|---|---|
| `covered` | 仍需通过最终差异引用、语义复核及工程校验。真实环境待验收可以单独说明 |
| `partial` | 只修到关联问题或遗漏核心结果，按复核失败返修。与工程校验和行为失败共用三次改码上限 |
| `missing_info` | 缺少决定修复方向的业务事实，停止本票并记录 `needs_ticket_info`，已有改动只保留作诊断 |

分析可在 `suggestedVerify.behavior.requiredOutcomes` 中列出必需的用户可见结果。平台在本轮首次改码前去重并分配 T1、T2 等编号。每次返修都使用同一份清单，复核回执按编号提供状态和证据，最终回执保存在 `suggestedVerify.targetResults`。总评不能覆盖缺项、重复编号、未解决目标或缺失的业务事实。没有清单的旧分析沿用原文目标和总评。

同一份补丁从 `partial` 改判为 `covered` 时，平台要求新增的同脚本对照验证，冻结基线断言失败且候选通过。基线结果由平台写入 `suggestedVerify.behavior.baselineResult`。仅修改说明、仅候选通过或复用已运行的验证均不能解除阻断。

已有实际补丁但缺少审查判断，或明确标记 `reviewBlocker=runtime_only` 且目标已覆盖时，每票本轮最多发起一次独立复审。新会话无工具权限，依据冻结的完整差异、缺陷和分析证据审查。必须明确执行并通过审查，引用真实改动及验收原文，之后仍需通过原有工程检查。实质性异议、明确失败或缺少业务事实不进入该复审。

## 修复阶段调查

若仅有阻断性的语法、Lint 或编译检查失败，下一轮通过 `engineeringRetry` 提供失败类型、改动文件和行为检查状态。返修先处理 `retryFeedback` 中的具体诊断，连续调查 4 次即提示聚焦。平台按新补丁重新执行检查。行为断言或项目测试同时失败时仍按完整修复流程处理。尚未提供脚本时，工程返修可以补充首次局部验证，已执行的测试不能替换。

连续调查 10 次或历史查询达到 5 次时，提示优先复用分析证据。连续调查到 20 次后每 10 次提醒一次，连续 4 次空结果或重复结果也会提示收敛。两次相同的简单查询得到相同结果后，第三次会被拦截。编辑、测试等可能改变工作区的操作会清除重复记录。复合 Shell 命令只用于提醒。正常改码没有新增固定轮次上限。

`repairUsage` 新增 `investigationCalls`、`investigationReminders`、`duplicateInvestigationsBlocked` 和 `independentReviews`，分别记录调查调用、收敛提醒、重复查询拦截及独立复审次数。

## 局部行为与项目规范

非简单缺陷可在 `suggestedVerify.behavior` 中记录 `triggerEvidence`，说明用户操作如何到达故障位置、哪些证据能区分会改变修复方向的其他原因。Markdown 报告展示该依据。`triggerStatus` 可取以下值，旧报告缺省时沿用原交付条件。

| 判断 | 对改码和交付的影响 |
|---|---|
| `supported` | 已有证据支持该触发路径，继续原有复核及验证 |
| `needs_probe` | 可以用局部实验区分根因。要求同一脚本改前断言失败、改后通过，否则保留诊断补丁 |
| `missing_info` | 需要外部事实区分修复方向。即使已有修改方案也暂停改码，以 `triggerEvidence` 说明需要补充的事实 |

模拟超时可验证异常路径的行为，不能证明现场发生过超时。不能用假定的触发条件替换用户报告的原始症状。

Agent2 在现有分组日志 `parse-result.json` 的 `guidance` 中记录已提供路径、成功 Read 的文档和各票引用的路径。Agent3 在 `suggestedVerify.guidance` 分别记录 `provided`、`read`、`used`。其中 `used` 表示报告中明确引用的完整相对路径，可匹配已索引的根部指引和显式读取的文档。平台取消正文注入后 provided 为空。read 仅统计成功的工具读取，无法据此判断 SDK 是否自动加载规范或模型是否遵守全部要求。改码会话的 `guidanceReview` 保存为 `review`，说明最终差异、未满足项和原因。

`suggestedVerify.behavior` 的计划包含触发条件、输入、操作、期望、可观察结果和正常对照。只有平台填写 `before`、`after`、`result` 和 `detail`。分析未给出命令时，改码会话仍可通过 `behaviorCommand` 补选已有脚本，或从 `localCheckOptions` 中选一个临时文件写入。两者都不可行时可用 `unavailableReason` 说明限制。脚本须在可信环境执行，工作树提供文件隔离，不提供系统沙箱。

- 已有针对性脚本使用参数数组，例如 `["node", "checks/playback.cjs"]`。支持 Python 的 .py 和 Node.js 的 .js、.cjs、.mjs 文件，路径相对工作区。不传解释器选项、Shell 拼接或 Skill 启动命令。
- 临时调用使用 `["python", "@probe.py"]`、`["node", "@probe.cjs"]` 或 `["node", "@probe.mjs"]`。改码时按平台提供的 `temporaryProbePath` 写入脚本。收集补丁前取出，返修沿用同一份。脚本从当前工作目录加载真实实现，输出实际观测并用原生断言检查故障和正常场景。临时脚本不进入交付差异。已失败的行为检查在返修时沿用原命令。修改或删除失败的测试入口文件、改为不可执行均不能消除先前的失败。
- 改前没有同一份脚本、测试新增或内容变化时，标记改前未复现。改后退出码 1 且有明确断言失败证据时计为失败并返修。单侧最长 30 秒。缺失依赖、超时、仅返回非零退出码且没有断言证据等记为受阻。关闭 `BUGFIX_AGENT3_SHELL` 后不启动局部脚本。
- 无法稳定观察的真机、动画和视觉场景用 `method=unavailable` 和 `unavailableReason` 记录缺口。局部通过不能替代工程检查或业务验收。仅分析运行不执行这些脚本。
