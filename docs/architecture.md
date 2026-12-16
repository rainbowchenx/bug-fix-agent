# 当前项目架构

本次更新覆盖第二阶段及 `6f6bd9f` 之后的分析提速调整。历史归档可用于离线回放，当前业务收益仍需同批复测。

**适用场景是批量调查和生成待验收的候选补丁。** 票面预期明确、代码可定位、本地有可执行回归检查时，系统可以从导入一路运行到隔离分支提交，无需用户中途确认。对于设备行为、外部依赖、运行时界面或有争议的业务规则，还需要相应环境或人工验收。现有数据不足以承诺稳定的业务修复率和交付时间。

## 正式链路

```mermaid
flowchart TD
    I[原始工单和附件] --> A[Agent-1 整理和分簇]
    A --> B[defect-batch.json]
    subgraph G[Platform 首跑 · LangGraph]
        B --> V[校验输入]
        V --> C[Agent-2 建图和分组调查]
        C --> K[校验 code-knowledge.json]
        K --> D[Agent-3 逐票分析]
        D --> J{授权且满足编辑条件}
        J -->|是| E[隔离工作区改码和检查]
        J -->|否| F[保留方案、问题或阻塞原因]
        E --> H[批次分支提交或保留诊断补丁]
        H --> R[校验并发布 analysis-report.json 和 Markdown]
        F --> R
    end
    R -. 可选反馈 .-> U[导入修订，选择需要继续的票]
    U --> T[复用 Agent-3 逐票流程并合并报告]
```

图中 Agent-3 内部步骤由同一个顶层节点调用。CLI 和 HTTP 的首跑共用[工作流入口](../platform/bugfix_platform/workflow/run.py)和[图定义](../platform/bugfix_platform/workflow/graph.py)。三个阶段通过 [Pydantic 产物契约](../contracts/bugfix_contracts/)交接，Agent-1 可独立安装和运行。

| 阶段 | 当前实现 | 影响质量和速度的关键点 |
|---|---|---|
| [Agent-1 输入](../agent1/bugfix_agent1/defect_batch/prepare.py) | 提取票面、筛选、意图分类、分池和分簇，保留复现步骤、预期和附件引用 | 票面是否有明确验收目标，决定后面能否自主推进。分簇影响调查复用 |
| [Agent-2 调查](../platform/bugfix_platform/agents/cartographer/run.py) | 根据指定仓型发现仓库、建立地图、试跑检查命令，结合启发式候选、CodeGraph 和 SDK 调查代码 | SDK 默认按簇分组，每组上限 8 票、并发 2 组。固定分组只支持串行。可按[调查进度](../platform/bugfix_platform/agents/cartographer/investigation.py)复用符合条件的结果 |
| [Agent-3 分析](../platform/bugfix_platform/agents/analyst/attempt.py) | 对照当前源码[复核引用](../platform/bugfix_platform/sdk/analyze_evidence.py)，补查证据，形成根因、修复方案和问题清单 | 首跑等 Agent-2 产物校验后才开始。[逐票串行执行](../platform/bugfix_platform/agents/analyst/run.py)，后票可能基于前票已提交的代码 |
| [Agent-3 修复](../platform/bugfix_platform/agents/analyst/loop.py) | 获得授权且通过[编辑条件](../platform/bugfix_platform/agents/analyst/evidence.py)后，按需检出 [Git worktree](../platform/bugfix_platform/agents/analyst/batch_worktree.py)，收集差异，执行模型复核及[平台检查](../platform/bugfix_platform/agents/analyst/verify.py) | 外层最多 3 次编辑尝试。同一候选摘要复用检查结果。批次分支累计提交，未交付时恢复本票基线。无法确认批次状态时停止 |
| [发布与续跑](../platform/bugfix_platform/workflow/resume.py) | 保存逐票记录与快照，自动选中已填表或已导入且尚未处理的反馈，也可指定票号续跑 Agent-3，合并未重跑票的结果 | 常规反馈续跑无需重新建图。若源码或仓库范围显著变化，需要重新评估调查是否仍适用 |

## 自动推进和业务调优

- **运行授权。** 默认生成分析报告。开启 `--apply-fix` 后可在隔离分支提交。执行成功不代表已合并到业务主分支，也不代表业务已经验收。
- **插件与网页提示。** Agent-1 遇到明确缺少网页提示或按钮状态错误的诉求时，跳过内置插件排除，继续检查其他规则。控件本身的播放故障、业务自定义排除仍按原规则处理。入池后仍需定位和判断可修性。
- **缺失事实。** Agent-2 已完成且保存的调查若明确要求用户提供关键事实，有未决问题且没有新反馈，Agent-3 会直接保留为 `needs_ticket_info` 并继续其他票。普通实现取舍交给模型结合源码和项目规则判断。若 Agent-2 错把技术选择列为业务阻塞，这张票可能过早停止。
- **无需本地改码的判断。** Agent-2 只提供线索。Agent-3 优先寻找本地可修路径，并核对调用边界、验收目标及反例。平台[校验证据](../platform/bugfix_platform/agents/analyst/disposition.py)后才接受跨仓或无需改码的结论。仅有包名、配置数据或说明文档不足以确认应用行为，需引用使用这些数据的实现或调用边界。证据不足时在剩余分析预算内最多补查一次，最多 4 轮。找到本地修复路径就继续正常流程，无法证实时保留为未定位。分析中断或源码发生变化时保留诊断并阻止改码。
- **输出纠错。** [分析入口](../platform/bugfix_platform/sdk/analyze.py)先归一化引用，再做[契约校验](../platform/bugfix_platform/sdk/analyze_validate.py)。仅在每个 ID 均已知时，自动还原完整的 `<item>` 引用序列。结构化候选无效时，优先在同次响应中查找同票、通过校验且未改变受保护字段的文本候选。仍有错误时，平台可在原会话发起最多 3 次、每次最多 3 轮的定向纠错，禁止继续检索或改码。纠错单列 `formatRepairUsage`，仍消耗时间和费用。没有形成完整候选时，收尾占用分析预算。失败保留可验证字段，禁止自动改码。
- **建图与交接。** [建图预算](../platform/bugfix_platform/sdk/cartography.py)默认 24 轮，其中预留 2 轮收尾。可用 `BUGFIX_MAP_MAX_TURNS` 单独调整。分组调查仍按票数分配。地图提示最多列出本批选中匹配票的 8 个高频模块。`mapCoverage` 标明入口数、检查命令数和模块名精确匹配的路径。名称匹配只作线索，未匹配或重名时需核对路由或加载入口。`map-v3` 更新地图缓存标识。建图预算或模块提示变化时重新判断地图能否复用，独立保留逐票调查缓存。复用残缺地图仍标注内容丢失。Agent-3 对同一版本同一文件中完全包含且文本一致的引用只展示一次源码，保留各自的证据编号和结论。
- **耗时。** [离线统计](../evals/analysis_timing.py)读取已有报告和日志。首跑 `batchSeconds` 从 Agent-2 开始计到 Agent-3 完成，不含发布。分阶段累计时间可能包含并发，`observedSdkSeconds` 只计算日志中可配对的 SDK 时间区间并去重。每份日志的首次分析触顶、收尾返回和报告中最终未完成票数分别统计。筛除票单列。本轮 Agent-3 的准备、保存和剩余耗时在续跑合并前计算，详见[报告契约](contracts/v0.1/analysis-report.md)。
- **本票决定。** Agent-3 区分引用原文与要恢复的行为。即使旧用例标为一致，也要核对是否处于故障发生的操作阶段。若关键假设改变会导致另一种修法，先查调用方、实现、业务规则或测试。只有不同答案都不会改变修复正确性时才作为后续验证。模型在改码前复查这一点，尤其要区分业务成功、超时和部分完成。明确报告 `not_executed` 且说明无法判断的事实时，保留诊断，不追加格式补交。已知缺陷与正常路径的因果关系仍由模型判断。
- **预算。** 默认每票基础预算 24，普通票首次最多 18，信息不足票首次最多 5。仅普通票首次触顶、尚未形成方案且有本轮新增的可核验源码片段和具体技术疑点时，才允许在原会话追加一次，最多 12 轮，总上限 36。重复历史读数、费用耗尽、超时或没有可恢复会话都不追加。显式设置 `--agent3-max-turns` 或 `BUGFIX_ANALYZE_MAX_TURNS` 后采用固定上限。每票分析、补查、收尾、重试和格式纠错共用 1800 秒时限，可用 `BUGFIX_ANALYZE_TIMEOUT_SECONDS` 调整。超时保留已有定位和用量，阻止该票改码并继续批次。[改码会话](../platform/bugfix_platform/sdk/fix.py)单独计时。每次编辑默认最多 1800 秒，可用 `BUGFIX_FIX_TIMEOUT_SECONDS` 调整。同一次编辑的启动重试和报告补交共用截止时间。平台检查另有超时。
- **项目规则。** 通过 `.bugfix/skills/` 或 `--skills-dir` 让调查和分析都看到模块归属、禁改范围、预期行为及验证命令。仅传 `--repair-skill` 时，指定规则作用于 Agent-3，无法帮助 Agent-2 提前消除疑问。选用记录可在 `skillDiscovery` 查询，实际遵守情况需检查差异和验证结果。见[运行示例](../README.md#无人值守修复与业务规则)。

## 微前端校验

选择 `micro_frontend` 后，[命令发现](../platform/bugfix_platform/agents/cartographer/verify.py)结合主仓清单、`.gitmodules` 和 workspace 声明判断依赖范围。没有独立包、安装目录或冲突配置的已声明子模块可继承父项目。独立子包优先按自己的清单执行。相邻 Git 仓不自动共享依赖。

- **检查范围。** [校验入口](../platform/bugfix_platform/agents/analyst/verify.py)把子仓内路径还原到项目相对路径。与实际改动关联的同一条命令只执行一组。Git 提交、子模块指针和回滚继续按原归属处理。
- **执行环境。** Agent2 探测工具和可识别的 ESLint 配置。Agent3 在隔离工作区预检，正式检查比较本票编辑前快照和最终候选。临时接入项目依赖并按本地相对引用补齐 `build/eslint-plugins/` 下的辅助脚本，检查完即清理。动态生成的插件和未支持的配置依赖需在业务仓单独适配。
- **覆盖。** 对直接可拆解的 ESLint 命令使用项目本地 CLI，按改动文件读取 JSON 诊断。文件被忽略、无匹配结果或配置加载失败时保留阻塞原因。无法确认文件覆盖范围的 ESLint 包装脚本会阻止自动提交。其他测试、编译命令仍按原命令检查。模型不能用 npx 代替平台检查。微前端动态装配场景还需独立业务验收。
- **本票目标。** 导入用例的预期若未确认与当前故障一致，分析和修复以实际异常作为复核引用，原预期继续作为判断依据。用户明确修订的预期优先。无法消解的关键冲突应停止该票，其他票继续。

## 状态和恢复

| 保存位置 | 用途 |
|---|---|
| LangGraph checkpoint 与 SDK session | 配置 checkpoint 时保存编排位置。会话可用时续接模型上下文。实际交付依据仍是逐票产物和 Git 状态 |
| `agent2/progress.json` 和分组 `parse-result.json` | 保存调查阶段、已接收结果、字段诊断和原始响应引用。解析候选随原始响应保存，纠错响应也可追溯，取消重复的候选与纠错副本。复用前检查输入与调查协议 |
| `defects/<票号>/` | 保存 attempt、分析快照和最新指针。缺少关键信息时生成票级反馈表，其他票按需生成。保留历史答案，仅在保留已填旧表导致冲突时额外生成当轮模板。使用 `resume --execute` 仅继续已填表的票。需改码时再次授权 |
| `analysis-report.json` 和 Markdown | 首跑和续跑共用产物锁和[报告发布逻辑](../platform/bugfix_platform/agents/analyst/report_store.py)。汇总损坏时可从已提交快照重建 |
| Git 批次分支和补丁 | 记录基线与修复 SHA。独立的本地 `commit` 命令另行核对快照、补丁摘要及业务仓暂存内容 |

## 验收状态

### 交付质量

12 月 13 日的本地实验曾复现未执行语义复核也能提交的问题。[编辑循环](../platform/bugfix_platform/agents/analyst/loop.py)现要求最终差异获得明确的 `passed`。[复核报告](../platform/bugfix_platform/sdk/fix.py)须引用当前票验收目标的原文（`targetQuote`）和实际增删行（`changedLine`），并说明改动如何修复触发行为。优先采用反馈更新后的期望，缺失时依次使用现象、标题。对声称复核通过却缺少引用或引用不匹配的结果，复用会话最多补交一次报告，禁止再次编辑。仍缺依据时仅保留诊断补丁。引用匹配只能证明出处，不能证明业务逻辑正确。实际改码时由[交付逻辑](../platform/bugfix_platform/agents/analyst/attempt.py)同时校验候选、检查结果和 Git 状态。

| 最终状态 | 无人值守处理 |
|---|---|
| 有关键事实缺口或业务目标冲突 | 保留具体缺口，停止本票，不生成虚构根因或修复计划 |
| 复核明确通过，至少一项有效检查且所有适用检查通过 | 可提交到隔离批次分支，记录 `repairShas` |
| 复核缺失、状态不明、仅有占位文字或通过时引用错位 | 有可用会话时最多补交一次报告，禁止工具和编辑。仍未通过则保留诊断补丁 |
| 明确返回 `not_executed` 并说明无法判断的理由 | 不补交。保留理由及已有诊断补丁，禁止提交 |
| 复核失败或项目检查发现新问题 | 带着失败原因重修，每票合计最多 3 次编辑 |
| 会话超时、检查不可执行或无有效检查 | 记录原因，保留已有差异供诊断，恢复本票基线 |

[无人值守回归用例](../tests/platform/test_unattended.py)使用模拟 SDK、临时 Git 仓库和本机 Node。用例验证未复核、改动后才发生校验超时时不提交，并实际运行同一条单测检查失败到通过及反向回归。Vue 2 和 Vue 3 的编译器选择使用模拟包验证。模型复核、语法检查和通用项目单测无法单独证明某张业务票已解决。

### 速度与现场表现

| 历史批次 | 实际记录 | 解释范围 |
|---|---|---|
| [12 月 4 日 transport](field-eval/company-pilot/2026-12-04-transport-run-findings.md) | 10 票，6 票产出候选，整批 133.5 分钟。Agent-3 分析会话合计 73.4 分钟，改码 29.2 分钟 | 整批折合每小时处理约 4.5 票、产出约 2.7 份候选。该批报告估计模型生成占墙钟时间的 81.4%。不能据此推出单票延迟或业务验收率 |
| [12 月 11 日 hitoolsdelivery](field-eval/company-pilot/2026-12-11-hitoolsdelivery-run-findings.md) | 11 票，1 票交付，6 票被基础设施或契约阻塞，3 票合理分流，1 票预算不足。唯一交付票的 lint 未有效执行 | [P0/P1 补充修复](field-eval/company-pilot/2026-12-12-hitoolsdelivery-p0-p1-repair-plan.md)发生在此后。缺少同一批次修复后重放，无法量化当前提速或交付提升 |

另见 [HCT 两次十票回放与第二阶段对照计划](superpowers/plans/2026-12-14-analysis-speed-and-quality.md#第二阶段的决策依据)。历史日志能核对触顶和复核补交次数，仍需在同一业务环境中对照新版。

上表两批业务仓、输入和模型配置不同。不要将交付数相除后视为版本间的好坏对比。当前的主要串行等待发生在 Agent-2 整批调查结束前、Agent-3 逐票分析及改码期间。优先测量重复读码、模型生成、重试和检查分别花了多久。若确认分析最慢，先在独立仓或互不影响的模块试验并行只读分析，保留串行写入与提交前的基线复核。

### 下一轮如何验收

1. 固定原 11 票、仓库 SHA、附件、模型路由和检查环境，用新产物目录重放。分别统计平台阻塞、缺业务事实、有效分流、候选交付及实际解决，核对原有 6 张阻塞票和唯一交付票。
2. 按[试点清单](field-eval/company-pilot/data-and-acceptance.md)准备至少 20 张独立标注的可修票，另外选 8–12 张真实反馈票。首轮不介入，二轮只对需要反馈的票补充信息。人工记录原样解决、人工辅助解决、未解决和未验收。按[现有评测口径](field-eval/agent3/README.md)保留未验收状态。
3. 同时记录首份候选等待时间、逐票耗时中位数和 P90、整批耗时、每小时原样解决票数、每张已解决票成本及缺账数。与相同样本的人工或旧版本基线对照。速度改善以业务原样解决率不下降、无新增回归为前提。
4. 在部署环境验证调查中断恢复、会话不可用时的行为和工作区清理。工程回归、真实 SDK 运行和业务验收分开记录。

相关资料包括[工程评测入口](../evals/README.md)、[实测归档](field-eval/archive.md)、[自适应调查设计](superpowers/specs/2026-12-06-adaptive-repair-design.md)和[实施清单](superpowers/plans/2026-12-06-adaptive-repair-plan.md)。设计和计划中的事项需按当前代码逐项确认。
