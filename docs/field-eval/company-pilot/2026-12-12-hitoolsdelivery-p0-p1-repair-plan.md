# hitoolsdelivery 批次 P0 / P1 问题与修复验收方案

2026-12-12 · 初次复审基线 `main@8c7c9c8` · 补充修复基线 `main@e1bdb48` · 原批次现场重放待验收

补充修复覆盖收尾后的契约纠错、纠错前后语义保护、检查启动失败、跨仓回滚确认和计费。新增[跨阶段回归用例](../../../tests/platform/test_pilot_regressions.py)，包括缺业务事实的票留待反馈、同批其他票继续交付、填写反馈后仅处理相应票。模型与该混合批次的平台检查使用替身，Git 仓库真实创建于临时目录。运行及调优方式见 [README](../../../README.md#无人值守修复与业务规则)。

依据 [12 月 11 日现场报告](2026-12-11-hitoolsdelivery-run-findings.md) 和本地复现。原批次 `20261211T024034Z-7370` 共 11 票，1 票交付，6 票的最终阻塞涉及缓冲、worktree 或契约。Agent-2 的 4 票调查失败与 Agent-3 的 2 票分析失败有重叠，不能相加当成交付损失。原始运行包未在本次复审中重放，解除阻塞后仍要验证定位、补丁和交付结果。

**优先修正两条路径。** 有完整分析但格式错误时，先在本地校验，必要时让模型只修格式。没有可信校验结果时，保留补丁供复核，禁止自动提交。

| 优先级 | 现场编号 | 基线状态 | 本次建议 |
|---|---|---|---|
| P0 | ③ 契约拒收 | 已复现 | 统一校验与定向纠错，纠错轮不占分析预算 |
| P0 | ④ 校验误放行 | 已复现 | 修复工具查找、诊断比较和自动提交条件 |
| P0 | ② 路径和残留分支 | `add5212` 已修主要原因 | 验证短根，隔离新仓冲突，保护原批次 |
| P0 | ① SDK 缓冲溢出 | `22e9d02` 已修读端并分类 | 保留修复，补现场回归，按复发证据决定是否扩展 |
| P1 | ⑤ 轮次与停止原因 | 预算已有预留，统计混淆 | 区分探索、收尾、格式纠错和真实停止原因 |
| P1 | ⑥ 成本 | 部分缺失导致已知成本不可见 | 按会话对账，明确未知部分 |
| P1 | ⑦ 阻塞状态 | 常规路径已修，落盘失败仍可矛盾 | 最终状态变更后重新计算报告字段 |
| P1 | ⑧ 技能、⑨ worktree 占用 | 现有行为符合设计 | 显式选择技能，安全释放 worktree |

## P0-1　完整分析因引用格式错误被拒收（③）

### 问题与证据

`BGCM2026110204538` 两轮均给出了分析，但 `"C5,C7"` 被当成一个 claim ID，触发 `question references unknown claim`。本地还复现了单个合法引用 `"candidate:1"` 被逐字符校验，导致 `supported` 错降为 `unverified`。

- [SDK 输出处理](../../../platform/bugfix_platform/sdk/analyze.py) 的 `_normalize_payload` 在字段归一化前遍历证据。解析失败时还未进入 `_quality_ok`，通用补救提示缺少具体错误，最终 `_contract_violations` 失败也没有定向反馈。
- [共享字段定义](../../../contracts/bugfix_contracts/repair.py) 中的 `StringList` 同时承载自然语言假设。[normalize_root](../../../contracts/bugfix_contracts/analysis_report.py) 负责检查重复 ID 和未知引用。全局按空格或逗号切分会损坏假设和合法路径。
- 当前 fallback 能回收部分诊断字段，但该票不能继续正常处理。目标是保住有效分析并维持编辑门禁。

### 推荐修复

1. **平台强制校验。** 在 Agent-3 的 SDK 输出入口提取一个可直接单测的校验函数。每次只验证本次提交的候选，按顺序执行解析、引用归一化、`normalize_root`、结构检查、路由合并和 `TicketReport` 预检。复用已有规则，保留原始响应。首版无需外部脚本、MCP 服务或新工作流节点，模型也不能跳过校验。
2. **先处理无歧义的表示差异。** 仅处理 `relatedClaimIds`、`evidenceRefs`、`newEvidenceRefs`。先把完整值与现有 claim ID、证据 ID、候选别名或路径精确匹配。单值转列表，只有各段都能唯一匹配时才拆逗号串。保留合法数组、文件名中的空格与逗号、自然语言和合法的 `questions=null`。归一化后再检查证据，保留候选过滤、重编号和[证据绑定](../../../platform/bugfix_platform/agents/analyst/claims.py)。
3. **把具体错误送回原会话。** 合并分散的格式补救分支。输入包含上一份候选、字段路径、错误值、约束和已有可选 ID。只要求返回完整修正版，逐次重新校验。未知引用、重复 ID 等有歧义的问题禁止猜测、静默删除或补造证据。确实无法确认的证据保持未验证。
4. **限定纠错权限。** 复用 [output_only](../../../platform/bugfix_platform/sdk/analyze_tools.py)，仅允许结构化输出或已有的纯 JSON 回退，禁用仓库读取、搜索、Shell、写入和外部工具。平台比较纠错前后内容，拒绝删除或弱化未决 `blocking/choice`、凭空增加证据、改换修复目标或提升结论可信度。通过后仍执行原有证据、问题解决和编辑权限检查。
5. **独立、有限地重试。** 建议每票最多 3 次纠错，每次最多 3 个 SDK 轮次，通过立即结束。连续两次相同错误且无进展、达到费用或时间上限、会话不可恢复时停止。失败时保留原始响应、最后错误和可验证的分析字段，返回 `other_blocked`、`analysisStatus=incomplete`、`actionability.allowed=false`，不进入改码。计数见 P1-1，与本项一起上线。

反馈示例。假设当前只有 `C5` 和 `C7`，平台没有依据自动把 `C9` 改成其中任意一个。

```json
{
  "valid": false,
  "errors": [{
    "path": "rootCause.questions[0].relatedClaimIds[1]",
    "actual": "C9",
    "message": "引用不存在。仅可引用已有 claim，保留原问题及阻塞状态。",
    "availableIds": ["C5", "C7"]
  }]
}
```

### 验收

在 [test_analyze_sdk.py](../../../tests/platform/test_analyze_sdk.py) 中用 stub SDK 记录调用次数、提示词、工具权限、预算和最终结果。保留底层严格契约拒绝未知引用的测试。

| 输入或故障 | 必须观察到的结果 |
|---|---|
| 合法首答、`"C5,C7"` 且两者存在、`"candidate:1"` 且证据有效 | 无额外 SDK 调用，分别保持原结果、得到两个 ID、保留有效支持状态 |
| 路径含逗号或空格、假设含标点、候选被过滤 | 原文完整，引用不会因重编号指向其他证据 |
| 首答引用未知 ID 或最终预检缺字段，第二次合法 | 反馈精确到字段，第二次通过即停止，原问题和证据仍在 |
| 纠错试图调用 Read、删除阻塞问题或伪造证据 | 工具被拒绝，修正版不能凭此获得编辑许可 |
| 持续无效、会话失效或超时 | 有界退出，诊断可恢复，错误可定位，改码调用为 0 |

## P0-2　lint 没有执行却被判通过（④）

### 问题与证据

唯一交付票 `BGCM2026102701302` 的语法检查通过，但 lint 为 `passed / exit 1`。本地用仅存在于 `node_modules/.bin` 的模拟 `eslint.cmd` 复现了整条路径。

1. [工具试跑](../../../platform/bugfix_platform/agents/cartographer/verify.py) 能找到本地工具，子进程执行裸命令时却没有对应的 PATH。
2. [command_check](../../../platform/bugfix_platform/agents/analyst/verify.py) 把两次相同的启动失败认作存量诊断。
3. [检查汇总和提交](../../../platform/bugfix_platform/agents/analyst/attempt.py) 排除平台的 `blocked`，并允许 `skipped` 提交。实测仅 lint 被阻塞时汇总为 `skipped`，语法通过且 lint 被阻塞时汇总为 `passed`，两种情况都会调用 commit。

### 推荐修复

- Agent-2 试跑与 Agent-3 前后检查共用同一工具解析逻辑。仅对子进程设置 PATH，从命令 cwd 到所属仓根依次加入本地 `node_modules/.bin`，优先项目工具。保留既有命令安全检查，不改系统环境，不联网装包。重复试跑只更新本次诊断，保留原始说明。
- 先判定两次是否有效执行，再做差异比较。工具、配置或解析器缺失、启动异常、超时归为 `blocked`。非零退出且没有可识别诊断时禁止判通过。只有两侧确实执行、诊断可比较且无新增问题，才允许按存量问题通过。保留原始退出码和日志。
- **改变自动提交策略。** 对最终候选摘要匹配、修改仓适用的检查，按下表从上到下判定。无关仓、明确不适用的检查和旧候选记录不参与。基线试跑失败不能让应执行的检查自动变成不适用。同步更新[现行契约说明](../../contracts/v0.1/code-knowledge.md)及保护旧策略的测试。
- 仅新增代码问题触发现有改码重试。环境阻塞或无有效检查时，不让模型反复改码。复用 `plan_only + diagnosticPatch + deliveryError`，不写 `repairShas`，回滚到本票基线，保留诊断补丁。

| 最终候选检查结果 | verifyStatus | 自动提交 |
|---|---|---|
| 任一有效检查出现新增错误 | `failed` | 禁止 |
| 无新增错误，但任一适用检查无法执行 | `blocked` | 禁止，即使语法通过 |
| 无有效检查，或只有旧摘要检查 | `skipped` | 禁止 |
| 至少一项有效检查，所有适用检查均通过或仅有可确认的存量问题 | `passed` | 其余门禁也通过后允许 |

### 验收

在 [test_verify_commands.py](../../../tests/platform/test_verify_commands.py)、[test_platform_checks.py](../../../tests/platform/test_platform_checks.py) 和 [test_repair_entry.py](../../../tests/platform/test_repair_entry.py) 覆盖上表，并断言分支 HEAD、提交次数及报告字段。

- Windows 本地有 `eslint.cmd`、全局 PATH 无 eslint，源仓与 worktree 均实际调用本地工具。移除工具、缺配置或前后都启动失败时，均不得出现存量通过。
- 相同行号漂移的旧诊断可通过；新增同类诊断、改前通过而改后非零且输出为空，均不得通过。
- 语法通过且 lint 被阻塞、全部阻塞、无检查时，commit 调用为 0，补丁可查看，下一票基线不变。真实新增错误修正并复验通过后只提交一次。

## P0-3　Windows 深路径与新仓冲突（②）

**问题。** `BGCM2026110209605` 在 electron 仓检出失败，随后 `BGCM2026110204375` 和 `BGCM2026110502357` 遇到同名分支。[BatchWorktree.open](../../../platform/bugfix_platform/agents/analyst/batch_worktree.py) 已使用短批次目录、逐次 Git 长路径参数、分支后缀和失败回滚。仍有两个边界。外置产物目录优先于显式短根，长 TEMP 下路径测试曾达到 287 字符。新仓冲突抛出的 `BatchStateError` 会被[批次循环](../../../platform/bugfix_platform/agents/analyst/run.py) 重新抛出，可能中断无关票。

**推荐修复。** 新建批次优先使用有效的绝对路径 `BUGFIX_WORKTREE_ROOT`，拒绝落入源仓，未配置时保留现有默认策略。恢复批次优先使用清单记录，兼容旧路径。保留批次统一分支，不单独给新仓改名。失败时只撤销能确认由本次创建的 worktree 和仍指向预期基线的分支，不做全仓 prune。无法确认归属时保留现场，报告实际路径与原因。

只在新仓加入失败、撤销结果可确认、已有批次 `check_ready()` 通过且各仓 HEAD 与加入前一致时，当前票降为 `plan_only` 并继续。已有仓归属异常、基线改变或回滚失败仍须停止批次，不能笼统吞掉 `BatchStateError`。

**验收。** 在 [test_batch_worktree_safety.py](../../../tests/platform/test_batch_worktree_safety.py) 和 [test_batch_worktree.py](../../../tests/platform/test_batch_worktree.py) 使用临时真实 Git 仓。

- 长 TEMP、外置产物和有效短根同时存在时，已知深目录从短根实际检出成功，源仓配置不变。新旧清单均能恢复。
- 模拟新仓在建分支后检出失败，确认本次残留清除、既有仓和其他 worktree 不变，再次加入成功。
- 预置新仓同名分支并保留独立提交，该票不交付，原分支 SHA 不变，下一张只涉及健康仓的票可继续。另行模拟已有仓脏改动或回滚失败，必须停止。

## P0-4　大截图导致 SDK 读端崩溃（①）

**问题。** 原报告记录的 4.88 MB 截图经 CLI 处理后产生约 1.17 MB 的单行消息，超过旧 1 MB 读端限制。受影响的 Agent-3 票为 `BGCM2026102703469`、`BGCM2026102706978`。现场报告已有单图 A/B 结果，本次仅复核代码与本地配置。

**推荐修复。** 保留 [transport.py](../../../platform/bugfix_platform/sdk/transport.py) 的 16 MiB 默认值、签名兼容及环境覆盖。区分本地读端、网关文本、整体请求体和模型上下文限制。首版不新增压图服务、逐轮并发限制或运行前网关探测。只有在修复后再次确认含图会话触发 `stdout_buffer` 或 `body_total` 时，再考虑一次会话内去图重试，共享剩余预算，不污染其他会话的模型能力标记。文本或上下文超限不自动去图。

**验收。** [test_sdk_transport.py](../../../tests/platform/test_sdk_transport.py) 覆盖建图、分析、改码、报告补救四处参数和旧 SDK 兼容，四种签名分别归类。现场用同一单图和多票并行读四图场景复跑，确认含图工具结果有记录、无原 1 MB 解码异常。若出现其他失败，单独记录原因，不能用整批成功率推断缓冲是否修好。

## P1-1　探索预算、格式纠错与终止原因（⑤）

**问题。** [分析预算](../../../platform/bugfix_platform/sdk/turn_budget.py) 默认共 24 轮，普通票首次分析上限为 18 轮，需给收尾留空间。原报告的 4 次 `error_max_turns` 与 1 次契约补救应分开统计。目前 `_make_options`、`_messages` 和 [usage 汇总](../../../platform/bugfix_platform/sdk/trace.py) 共用分析计数，费用上限也可能被标成轮次上限。

**推荐修复。** 按显式参数、环境变量、默认值的顺序解析总预算，保留首次探索和收尾的分别约束。报告展示实际总预算及首轮可用值。用已有调用阶段区分计数，保留原始 SDK 日志。

| 活动 | 计入分析预算和分析轮次 | 处理方式 |
|---|---|---|
| 探索、补证、未形成完整候选时收尾、解决业务问题 | 是 | 继续共享逐票预算 |
| 已有完整候选，只修格式或引用表示 | 否 | 使用独立上限，不受分析余额为零限制，也不为此预扣分析额度 |
| 本地校验 | 否 | 无 SDK 调用 |
| 实际改码和改码报告补救 | 否 | 沿用独立的修复用量 |

平台主动纠错不得调用分析预算的 `offer/charge`，也不累加到 `analysisUsage.turns`。建议可选字段 `formatRepairUsage` 单列尝试数、可识别的实际轮次和是否恢复，成本仍入账。SDK 内部无法拆出的重试保留原始统计，不估算扣减。按实际事件区分 `max_turns`、`max_budget_usd`、`context_limit`、`contract_rejected` 和未解决问题，分别记录初次停止原因与最终结果。

**验收。** 用 stub 返回首轮 18、纠错 3 和 2 轮，且无其他分析调用，断言 `sdkTurnBudgetUsed=18`、`analysisUsage.turns=18`、纠错 2 次共 5 轮，真实调用可追溯。分析预算用尽仍能纠正完整候选；无完整候选不能借纠错继续探索。费用或时间耗尽立即停止。单独验证显式参数覆盖环境变量、默认 24/18 分层、成功纠错不增加撞顶票数。

## P1-2　已知成本丢失与恢复会话重复累计（⑥）

**问题。** [调查汇总](../../../platform/bugfix_platform/agents/cartographer/investigation.py) 遇到一组未知费用就只返回 `unknown`。Agent-3 的用量缺少成本，[trace.py](../../../platform/bugfix_platform/sdk/trace.py) 直接累加每次结果，遇到 resume 累计账单可能重复。现场约 16.5 美元只能作为原报告已知支出参考。

**推荐修复。** 利用已有结果和会话 ID，在现有汇总处保留已知金额、缺账数量与完整性。调查组已按组归并，缺账按组标注。Agent-3 分析、纠错、修复跨阶段恢复同一累计计费会话时，只计新增差额，整段取最后有效累计值；独立会话相加。身份或计费口径不明时标注不完整。无账单不填零、不估价，缓存复用不计作新支出。同步处理 [SdkUsage.plus](../../../contracts/bugfix_contracts/analysis_report.py)、[attempt 记录](../../../contracts/bugfix_contracts/repair.py) 和[快照摘要兼容](../../../platform/bugfix_platform/agents/analyst/analysis_store.py)，旧产物缺少新增字段仍可恢复。

**验收。** 一组 1.50 美元加一组未知，结果为部分已知 1.50 美元、缺 1 组。同一会话先报 1.50 后累计 1.86，另一个会话 0.40，总额为 2.26 美元。恢复段崩溃时保留前段已知费用并标缺账。关闭详细 trace 后仍能核对已知金额，重复读取快照不重复计费。

## P1-3　阻塞结果与可编辑状态矛盾（⑦）

**问题。** [\_persist_ticket_entry](../../../platform/bugfix_platform/agents/analyst/attempt.py) 已优先展示真实阻塞原因，但模拟保存抛出 `OSError` 后仍可得到 `other_blocked + completed + allowed=true`。

**推荐修复。** 在持久化异常分支设置最终 outcome、阻塞详情和 `analysisStatus=incomplete` 后，重用 `_actionability`。清除会误报交付成功的补丁和提交字段，保留原有回滚保护。正常 `plan_only` 仍区分编辑许可和最终交付结果。

**验收。** 注入 SDK 失败、契约拒收、快照冲突和写盘失败。均须以真实原因开头，`other_blocked` 必须对应 `allowed=false`，不得展示已回滚的提交；成功票与正常分析票行为不变。

## P1-4　项目技能与批次 worktree 使用（⑧、⑨）

| 问题 | 推荐处理 | 验收 |
|---|---|---|
| 仓内技能缺少 profiles，默认未选中 | 保留[现有筛选](../../../platform/bugfix_platform/sdk/skill_inject.py)。按业务需要声明匹配的 profile，或用 `BUGFIX_SKILL_ALLOWLIST` 指定仓和技能，不默认注入整组技能 | 同一项目分别运行默认与显式选择两种配置，核对 `skillDiscovery` 的选择原因。仅目标技能新增入选，不能据此宣称已经应用 |
| 成功批次保留 worktree，源仓无法直接切到同名分支 | 保留供复核和 resume 使用。报告先列位置、分支和查看补丁方式，明确移除后不能直接恢复原工作区。仅提示用户按子仓到父仓顺序非强制移除目标 worktree，默认保留修复分支。去掉常规清理中的强制删除和全仓 prune | 在临时仓验证脏 worktree 拒绝移除，干净 worktree 释放后分支仍指向修复提交，源仓可切换，其他 worktree 不受影响。JSON 和 Markdown 指引一致 |

## 实施与回归顺序

1. **契约与计数一起交付。** 先用固定模型响应复现拒收，再落实 P0-1 和 P1-1。首答合法的票不增加调用。暂不改变 Agent-1、Agent-2 分组和 LangGraph 编排。
2. **独立提交交付策略变更。** 实施 P0-2，同步修改旧策略测试与说明。以诊断补丁是否可用、无验证是否零提交为验收重点。
3. **验证基础设施并补齐边界。** 回归 P0-3、P0-4，完成 P1-3、P1-4。费用汇总 P1-2 单独验证，避免报告格式影响旧批次恢复。
4. **现场对照。** 固定业务仓起始 SHA、票面、附件、模型路由和主要配置，用新产物目录复跑。优先核对上述 6 张受阻票和唯一原交付票，再对照全部 11 票。另核对 `BGCM2026110501973` 的终止原因。逐票保留分析结果、初次与最终错误、纠错轮次、检查日志、基线和修复 SHA。合理的非代码结论无需变成补丁。

从仓库根目录执行。测试使用临时目录和 stub SDK。涉及 TypeScript 解析器的用例需要把 `BUGFIX_TEST_NODE_MODULES` 指向已安装 TypeScript 的本地依赖目录，跳过的场景不能记为通过。

```powershell
python -m pytest -q -n 8 --dist worksteal -rs tests/platform/test_analyze_sdk.py tests/platform/test_sdk_transport.py tests/platform/test_actionability.py tests/platform/test_repair_entry.py tests/platform/test_verify_commands.py tests/platform/test_platform_checks.py
python -m pytest -q -n 8 --dist worksteal -rs tests/platform/test_batch_worktree_safety.py tests/platform/test_batch_worktree.py tests/platform/test_trace.py tests/platform/test_sdk_billing.py tests/platform/test_investigation_progress.py tests/platform/test_analysis_snapshots.py tests/platform/test_analyze_skill_inject.py
python -m pytest -q -n 8 --dist worksteal -rs
```

**签收条件。** 已知格式样本不再误拒收，纠错不挤占分析轮次，不产生无验证提交，不丢失已有批次提交，费用缺口和阻塞原因可解释。现场复跑单列因环境或数据缺失未验证的项目，不预设交付票数。
