# 第一阶段增量代码审核报告

> 范围更新。本文保留原审核证据。当前[设计](../specs/2026-12-06-adaptive-repair-design.md)和[执行计划](../plans/2026-12-06-adaptive-repair-plan.md)仅对轮次限制、输出截断和格式校验引起的分析丢失安排专项改造。文中涉及基础设施异常的建议不再作为本期任务或放行门槛。真实仓验证按 G0～G5 执行。

后续[专项审核](2026-12-08-handoff-recovery-skills-review.md)补充了分析结果丢失、CodeGraph 历史问题和用户 Skill 在补查时失效的复现证据、修复顺序及验收条件。

2026-12-08 · `review/adaptive-repair` · `26841c9..c815de0`

## 1. 结论与决策

**第一阶段暂不通过工程验收。保留 off 默认值，暂停用 shadow 做业务对照，暂不扩大自动改码。** 两个可复现的发布阻断分别影响 SDK 正常执行和用户拒绝后的提交安全。后者与路由模式无关，切回 off 也需要防护。对已有运行，先保存原始产物，人工核对候选、最新反馈和实际工作区，再交付。

上一次按计划勾选统计的 A–D 14 项，不能直接视为通过。本次按正式入口的行为重新判断，18 项中 **4 项基本实现，14 项部分实现**。这不是工时百分比。E、F 已有大量代码，但仍需修正式执行路径。剩余工作中多数可用本地临时 Git 仓和 SDK 替身验证，无需等三个真实仓或付费模型。

| 质量维度 | 判断 |
|---|---|
| 结构与可维护性 | 中等。Agent1 独立、共享契约、纯函数拆分、按票快照值得保留。跨模块仍靠字典和可选参数约定，已有字段名、类型和生命周期错位 |
| 功能正确性 | 未达标。SDK 直交会失败，旁观会改变派发，补查没有把问题送进调查请求，验证失败不能可靠驱动下一次编辑 |
| 数据与交付安全 | 未达标。拒绝记录损坏可误交付，评分可跨目标误通过，中断后没有足够证据保证不重复写 |
| 测试 | 单元覆盖增长明显，集成断言偏弱。多处只验证计划对象或人为注入的回调，实际运行不会走同一路径 |
| 效率与业务价值 | 尚无可比较的准确率、二轮挽回率、付费成本或真实修复耗时。整批调查屏障仍在，不能承诺十票一小时的问题已经解决 |

### 范围与证据

以[上次审核](2026-12-07-adaptive-repair-review.md)实际代码基线为起点。其文档提交为 `8e7cfde`。已核对远端分支与本地 HEAD 均为 `c815de0f07739b8e0f4f306783f40c5e0da8e81f`。对照[设计](../specs/2026-12-06-adaptive-repair-design.md)和[实施验收计划](../plans/2026-12-06-adaptive-repair-plan.md)，检查区间净差异、调用方、契约、测试及执行记录。共 56 文件，新增 3933 行，删除 101 行。覆盖平台 28、契约 3、部署 1、评估 2、测试 19、文档及清单 3。Agent1 本轮无生产代码变更。

| 提交 | 实际进展与复核重点 |
|---|---|
| `b71780c` | 修复 Any 导入、定位读取、交付检查、反馈记录和部分评分，仍有交付与评分反例 |
| `68f2acd` | 工作流接入按票分级。实际 SDK 交接与 heuristic 分支不同 |
| `e0bbe3d` | 增加回执分类、快速路径与基线释放。正式候选循环尚未闭合 |
| `04994c9` | 增加补查请求、合并与降级判断。动态升降级仍缺执行者 |
| `c12ac9f` | 增加契约、定位等测试。部分断言未覆盖所声称的完整场景 |
| `1a21c37` | 首跑参数、排序、逐票发布和对账已接入。跨阶段仍串行 |
| `c815de0` | 增加图外补查、中断测试及活仓脚本。补查持久化和测试仓型需修正 |

**本次实测**使用项目 Windows 虚拟环境、临时 Git 仓和 SDK 替身。全量测试结果见第 6 节。未调用真实付费模型，未修改业务仓，未重建发布包。历史真仓耗时仅引用执行记录。下文“实测”含独立反例，“静查”代表可从调用链确认的实现缺口，潜在影响不等于已经发生的生产事故。文件位置均相对本提交，P 指 `platform/bugfix_platform`。

## 2. 逐项核对

“基本”表示本项主体可用且本轮未发现直接阻断，不代表三类项目全部签收。“部分”表示缺实现、正式调用不一致或缺关键验收。编号沿用计划。

| 批次 | 任务 | 判断 | 已有能力与剩余条件 |
|---|---|---|---|
| A | 05 契约 | 部分 | 新字段及读取门禁存在。候选来源跨层不兼容，正式汇总未正确声明最低读取版本。见 R01、R15 |
| A | 01 验收目标 | 基本 | 首轮有来源和明确度。真实脱敏样本仍需回放，改目标后的同步归入 22 |
| A | 02 搜索线索 | 基本 | searchHints 已进入定位，能继续核对源码。补 CLI 与 Skill 同票产物实比 |
| A | 03 提示降权 | 部分 | 保留提示，分级仍直接根据 reasonCode 或 reasonDetail 含 security 停止。区分正式安全约束与可选提示，按同证据删提示复测 |
| B | 11 共享摘要 | 基本 | 可共享文件表、按票选择。图规划与调查仍各算一次匹配，补查重建，需计时去重 |
| B | 07 三类边界 | 基本 | 有 profile、物理仓、边界和缺口表达。其下游消费及真实证据见 R05、R16 |
| B | 08 轻量定位 | 部分 | 文件名后继续读、预算限制有进展。正式 L1 前仍 ensure_codegraph，交接不一致 |
| C | 06 分级 | 部分 | 有理由码、显式仓身份和竞争候选判断。边界和可检查性缺输入，动作未统一执行 |
| C | 09 预算 | 部分 | 父快照恢复已用轮次有回归。补查限额和去重未贯通，重启跨阶段计量未证 |
| C | 10 账本 | 部分 | 新增编辑、检查、等待事件。改码时 analysis_attempt_id 初始为空，累计轮次不能替代分阶段调用数，缺组级去重和完整时序 |
| C | 12 按需调查 | 部分 | 分流函数存在，SDK 正式直交阻断，L2/L3 深度和证据交接不足 |
| D | 21 反馈分类 | 部分 | 导入存 detectedChanges。分类结果进入有效输入、含混文本确认仍需证明 |
| D | 22 有效状态 | 部分 | 父目标、会话失效与正常拒绝拦截有改善。候选身份、报告重建、损坏数据和目标重定位仍有缺口 |
| D | 25 验证等级 | 部分 | 多目标未绑定保护和读取票面目标已改。单目标错绑、旧回执污染和 V3/V4 来源仍有问题 |
| E | 19 候选纠错 | 部分 | 通用循环区分失败与阻断。正式改码没有提供 check 服务 |
| E | 16 L1 快速修复 | 部分 | 有计划字段和守卫。实际输入未按计划缩减，越界异常未转升级 |
| E | 17 动态重入 | 部分 | 有请求和一次往返外壳。问题传递、预算、隔离合并、证据更新、升降级和恢复未闭合 |
| F | 29 调度恢复 | 部分 | CLI、HTTP 首跑及适配器接入模式，Agent3 内排序发布。旁观、跨阶段就绪调度、恢复、三类联测和回退均需复验 |

上次的导入错误、文件名提前停止、同目录竞争候选直接判 L1、正常拒绝后立即提交、多目标无归属检查全通过等具体反例已有针对性改动。建议保留这些回归，并重新打开上表“部分”项的验收。不要把辅助函数通过、入口可接收参数或生成字段计为业务通过。

## 3. 发现与修复验收

下列 16 项按根因归组。P0 两项阻断发布，P1 十二项影响核心功能或验收，P2 两项影响兼容与评估可信度。优先级独立于计划中表示第一阶段的 P0。

### R01 · P0 · SDK 直交候选违反共享契约〔实测〕

[定位输出](../../../platform/bugfix_platform/agents/cartographer/localize.py#L75)写入 source=localize。[调查](../../../platform/bugfix_platform/agents/cartographer/investigation.py#L197)逐项构造 MatchCandidate，[契约](../../../contracts/bugfix_contracts/code_knowledge.py)只允许 codegraph、grep、heuristic、claude_md、model_reported。带候选的 L1 或符合直交的 L2 可在模型调用前令整批失败，独立票也无法继续。heuristic 没经过这次转换，mark_handoff 只补状态和问题，可能仍使用软匹配候选。两条路径还把搜索范围塞入 openQuestions。

统一构造并校验交接对象，保留真实来源、物理仓、位置、摘要及范围，未验证线索禁止当作已验证事实。兼容旧读取者时显式映射并另存来源。验收用真实定位结果进入正式分组，在 fixed、cluster 各跑混合票，核对实际请求、两种模式交接内容和错误隔离。

### R02 · P0 · 反馈不可读时放行已拒绝的候选〔实测〕

[资格读取](../../../platform/bugfix_platform/agents/analyst/eligibility.py#L122)把读取失败转成 None，缺少有效否定时默认允许。[commit](../../../platform/bugfix_platform/workflow/commit.py#L42)依赖此结果。临时仓已有拒绝反馈，截断 feedback-latest.json 后正式 commit 返回 0、HEAD 改变。需要“确实无反馈”“已验证”“无法确定”三态。有反馈目录或指针却无法证明最新状态时停止交付并说明修复方法。覆盖丢文件、截断、指针悬空、版本不一致和无权限，断言 HEAD、暂存区及用户文件不变，同时保留无反馈正常提交。

### R03 · P1 · 反馈没有可靠绑定候选，展示与提交不一致〔实测及静查〕

[资格判断](../../../platform/bugfix_platform/agents/analyst/eligibility.py#L75)在核对版本前将 partially_resolved 与 accepted 一起归档。拒绝也未核对所指候选，基于拒绝生成的新候选可能继续被拒。[重建](../../../platform/bugfix_platform/agents/analyst/report_store.py#L73)直接复制历史快照。实测正常拒绝后重建仍显示 patch_ready。现有 test_eligibility 的重建命名用例实际直接调用 evaluate。普通提交另有 Git 检查，不能替代报告中的当前资格。

保留历史 outcome，另展示当前资格及原因。以票、目标版本、父 attempt 和候选摘要绑定反馈，部分解决保留剩余目标。覆盖拒绝 A → 续跑失败 → 重建仍阻止 A → 基于反馈生成 B 后独立判断 → 明确验收 B 仅归档。JSON、Markdown、HTTP 与提交必须一致。

### R04 · P1 · shadow 会改变实际调查、排序和快速路径〔实测〕

[图传参](../../../platform/bugfix_platform/workflow/graph.py#L365)仍下发真实等级。[分组](../../../platform/bugfix_platform/agents/cartographer/investigation.py#L179)无条件跳过 L1，即使 needs_agent2=True。[Agent3](../../../platform/bugfix_platform/agents/analyst/run.py#L160)也按 routeDecision 排序并准备快速路径。绕过 R01 的单进程诊断中，off 调查 D1、D2，shadow 只调查 D2，报告却记 delegated 为空。旁观还可改变缓存身份和发布时机。

拆开建议与实际动作，旁观记录单独保存。off 和 shadow 必须对同一批输入产生相同的调查票集合、顺序、工具权限、缓存命中、编辑次数、业务结果及预算，允许独立观测字段不同。用含 L1 的批次比较真实调用，不能只检查 plan。

### R05 · P1 · 分级证据和执行动作脱节，三类仓均受影响〔静查〕

[路由组装](../../../platform/bugfix_platform/agents/analyst/adaptive_route.py#L369)从轻量命中取路径，却从软匹配取仓。多仓噪声加任意 located 可升 L3。正式 plan_routes 未填 shared_consumers、cross_boundary、protocol_change、competing_timing 等，默认空值被当作无共享风险。L1 写 low_cost_check_available 却没有核实具体可用检查。L2 有多个入口且 located 时也可能直接交接。stop/ask 对可匹配池没有统一执行门禁，分组主要看等级，进度又以 needs_agent2=False 计算直交，可能把等待票算成节省。

同一条命中绑定 repo、path、引用和版本。共享状态用已确认有、已确认无、未知三态。L1 需目标明确、唯一入口、可控范围和可执行区分检查，未知走 L2。L3 需两侧协同或复杂机制证据。把调查动作与编辑授权分开，派发、报告以实际动作统一计数。对单仓多模块、跨仓同名、缺子仓、IPC、只读和阻断逐项断言。

### R06 · P1 · L1 裁剪仅记入报告，升级会变成异常〔静查〕

[attempt.py](../../../platform/bugfix_platform/agents/analyst/attempt.py#L352)读取 packet.evidence，但 select_investigation 产出 verifiedReferences 字典。fast_path.py 按属性取 ID，传入的引用也是字典。实际 AnalyzeRequest 仍使用原架构、调查和 packet。usagePassed 类计数不能说明发给模型的内容。共享基线、分析入口与单票都有 ensure_codegraph 调用，是否真正建索引取决于配置和缓存。

[升级守卫](../../../platform/bugfix_platform/agents/analyst/attempt.py#L811)在 try 的 else 内抛异常，同层 except 捕获不到，外层会生成异常票。编辑前扫描 changes 无法看到本次未来修改，且 changes 返回字典，按二元组迭代键会误拆路径。用路径含 shell 判断共享也漏掉 mixin、IPC、公共包。

让裁剪结果实际构造模型输入，记录真实调用、输入量和首候选时间。写前核准、收集差异后复核范围，使用仓身份和消费者引用。越界返回可落盘的升级决定。测试必须捕获真实请求、确认升级前无越权编辑、越界后无错误交付，验证 L1→L2/L3 能继续。

### R07 · P1 · 正式候选循环不会因验证失败主动纠错〔静查〕

[正式调用](../../../platform/bugfix_platform/agents/analyst/attempt.py#L1357)只传 analyze、edit、review。[通用循环](../../../platform/bugfix_platform/agents/analyst/loop.py#L226)依赖 check 回调。pending_feedback 只有因其他原因再次编辑才会消费。语义审查通过而测试失败时，末次检查仍可阻止交付，但错过纠错机会。_classify_receipts 未使用 candidate_digest，指纹缺失仍可能消费。_failure_signature 未用于停止，首次失败留下的 stopReason 也可能保留到成功。

在同一循环接入当前候选回执，摘要未知单列，失败并有新假设才重试，环境阻断停止，成功清除失败停止原因。用正式 apply_fix 入口和替身验证 Skill 开关、首败后二次通过、连续同因停止、无环境、只读零编辑。核对实际 edit 次数、第二次输入和最终摘要。

### R08 · P1 · 目标验证可误通过，也会误伤修复后的候选〔实测及静查〕

[verification.py](../../../platform/bugfix_platform/agents/analyst/verification.py#L175)只在多目标时检查绑定。实测唯一目标 A 加一条明确绑定 B 的通过回执，得到 V2、allPassed=true。旧候选失败加新候选通过，得到 allPassed=false。失败和阻断先于摘要过滤，旧通过也可使新结果降级。这是评分错误，不能据此推断 Git 已交付。

[正式评分](../../../platform/bugfix_platform/agents/analyst/attempt.py#L1755)未传 baseline_runs，manualAcceptance 未见正式生产者。模型对象转换 _row 丢失覆盖版本和环境信息。V3 宽松匹配允许当前版本为空，V4 仅检查版本存在，没有与当前目标版本比对。补丁摘要也未包含 repoId，同名跨仓需隔离。

先按票、物理仓、目标版本、候选摘要筛选，再分成功、失败、阻断与历史。任何显式错绑均无效。多目标需逐项证明，未绑定的回归失败也应单独呈现。正式入口落盘前后同环境检查和人工确认。复测 A/B 错绑、旧败新过、相同路径不同仓、环境变化、旧版本人工确认，逐项断言 V0–V4、缺口与整票结论。

### R09 · P1 · 补查请求过宽，焦点和限制未传到调查模型〔实测及静查〕

[生成请求](../../../platform/bugfix_platform/agents/analyst/attempt.py#L1719)先把候选转 str，随后只接受 dict，焦点路径必丢。实测已有候选、没有问题、只有普通分级理由仍生成请求。请求在最终编辑结果前产生，成功后也可能残留。改码路径父 ID 可能为空。[转发](../../../platform/bugfix_platform/workflow/followup.py#L96)写 probe_evidence.requests，调查只消费 evidence 和部分策略字段。问题、范围、引用和 maxReads/maxTurns 未进入实际模型请求或限制，可能重做普通调查或命中不适用缓存。

仅当存在阻碍当前动作的明确缺口、有预算和有效父轮时发起。用共享类型携带问题、仓内路径、引用、预算和已排除范围，缓存键包含问题与证据版本。验收在最末端 runner 捕获问题和用量，证明成功票、无新证据、预算耗尽均零额外调用。

### R10 · P1 · 合并能覆盖未请求票，旧问题和失效证据留存〔实测〕

[merge_followup](../../../platform/bugfix_platform/agents/analyst/reentry.py#L155)遍历所有 fresh 匹配。实测只请求 D1，返回同时含 D2 占位项，D2 从 complete 变为 not_investigated。D1 返回空问题列表后旧问题仍在。旧候选同键优先，未按当前文件摘要淘汰失效引用，未同步处置状态等字段。多请求还会重复遍历合并整批。

逐票白名单合并，未请求票序列化内容不变。区分字段缺失与明确清空。重新核实引用和版本，历史单独保留。测试补查解锁 waiting_feedback、旧文件已变、多票部分失败及空结果无进展。

### R11 · P1 · 补查在图外，内存、磁盘与恢复不一致〔实测及静查〕

[workflow/run.py](../../../platform/bugfix_platform/workflow/run.py#L249)仅 Python 参数 followup_rounds>0 启用。CLI、HTTP、部署图和正式续跑未统一接入。实测返回对象有 reentry，磁盘 code-knowledge.json 没有。图已发布 done，后续状态未回写检查点。异常被捕获后仍返回原成功结果，无法证明部分写入已撤销。二次分析未完整继承 repair_skill_path、工具和集成设置。rounds 仅作开关，历史签名未持久恢复，downgrade_allowed 无正式调用。

将一次补查纳入相同的提交、状态和授权流程，记录请求签名、父轮、剩余预算、实际变化及跳过原因。失败显式标记，先核对已写结果。以脚本、CLI、HTTP、部署图分别验证一致性。相同证据重启不再调用，确有新证据才升级或降级，内存、磁盘、重建和续跑结果一致。

### R12 · P1 · 二次反馈改变目标后仍可能沿用旧路线和验收目标〔静查〕

[导入](../../../platform/bugfix_platform/agents/analyst/feedback.py#L90)先 merge_revision 再存 detectedChanges，分类字段没有后续直接消费者。结构化反馈已有作用，纯文本分类落盘不能证明已解析为新目标。[有效输入](../../../platform/bugfix_platform/agents/analyst/effective.py#L55)更新 expected 等字段却未同步重建 acceptanceCriteria。[单票处理](../../../platform/bugfix_platform/agents/analyst/attempt.py#L119)清理部分事实但保留旧 routeDecision、候选和处置状态，未按新目标重跑定位。_parent_target 遇空值退回原票，显式清空和继承仍可能混淆。序列化后 model_fields_set 也不足以单独证明用户主动清空。

建议把反馈变更、来源、操作类型和版本保存为同一份有效输入。明确修改可更新，含混只问最小问题。目标或适用端变化使关联路线、问题、检查和候选失效，独立事实可重新核查后保留。验收用“PC 已正常，移动端仍失败，别再改公共组件”走导入、重启、续跑、实际模型请求、编辑和提交，断言新目标、禁止范围、旧假设撤销和不重复提问。再覆盖清空后仅补附件、旧父版本、补丁未应用与已应用失败。

### R13 · P1 · 对账不足以证明中断恢复安全〔实测及静查〕

[reconcile.py](../../../platform/bugfix_platform/workflow/reconcile.py#L99)对可解析 JSON 未核验契约、票和 attempt 身份、快照摘要及关联提交。实测存在候选记录、analysis.json 为 {}、缺 latest 仍 ok=true。latest 指向存在但较旧目录也可能漏报。[resume](../../../platform/bugfix_platform/workflow/resume.py#L216)未传 workspace，对账又读 workspace 而真实字段是 workspaceSnapshot。非阻断结果没有在该入口展示。按命令名重复只能提示，无法证明重复计费。重新调用首跑也未经过这道对账。实测仅证明防线漏检，未宣称真实业务仓已发生重复写。

用已有类型、摘要和提交证据重建状态。已提交仅补发布，确定未执行才允许重试，无法确认则冻结该票并保留用户修改。按调用 ID 去重，未知费用保持未知。测试需在真实进程边界中断，见第 5 节。

### R14 · P1 · 仍然整批等调查，逐票发布存在重复开销〔静查〕

[图](../../../platform/bugfix_platform/workflow/graph.py#L193)同步等待整个 cartographer 返回，再过门禁进入 Agent3。按等级排序只发生在这之后。故同窗口 L1 不可能在首个 L3 长调查完成前发布，直接违反 F·29 最终验收。_plan_and_route 与 run_cartographer 各跑 match_selected。[逐票重发](../../../platform/bugfix_platform/agents/analyst/run.py#L268)每次读全量快照并重写两份报告，累计工作量可随票数平方增长。中间重建还可能用 unknown、1970 时间和默认 applyFix 元数据。实际占比需计时。

先复用匹配与共享摘要。长调查独立进行，已就绪票可进入现有单写者队列，保留批次锁、预算和同仓依赖。增量保存票结果，节流汇总，终态按原序。用可控阻塞的 L3 替身验证 L1 落盘后再释放 L3。记录首结果、首候选、锁等待、报告耗时、总墙钟和写冲突。

### R15 · P2 · 最低读取版本标记未覆盖真实产物〔实测及静查〕

[stamp_reader_version](../../../contracts/bugfix_contracts/routing.py#L47)检查顶层或 ticketReport，重建传入的是 tickets 数组。普通 run_analyst 报告也未调用该函数。实测含 routeDecision 的正式报告 minReaderVersion=None。单测手工传单票对象不足以证明兼容性。

在生成、合并、重建和计算摘要前统一取实际所需最高版本，覆盖新增字段。验证旧样本摘要稳定、含新字段的混合报告和快照有标记、不兼容读取端拒绝续写。完全不识别版本字段的旧程序需另行隔离运行目录。

### R16 · P2 · 真仓脚本与冻结清单冲突，历史对照需重新归类〔静查〕

[活仓脚本](../../../evals/run_live_repo_check.py#L20)将 LED 写成 device_web，[清单](../../baseline-runs/frozen-baseline.json#L208)指定 electron_node。transport 是已释放的 device_web，HCT 是 micro_frontend。脚本固定路径、复用输出目录，未先核验 SHA 和实际产物 profile，失败也可能读取旧文件。release 写入的 releasedHead 来源是原清单 head，不能证明释放当时的真实 HEAD，多顶层仓还可能为空。

从清单读取 profile、路径和释放状态，运行前核验每个物理仓 SHA，单次独立目录，产物必须匹配运行身份。记录真实释放状态或标未知。找回历史产物核对 cartographyProfile、根、SHA、模式与日志。仅凭脚本不能断言所有历史 LED 运行都配错，未核实前不计入 Electron 签收。

## 4. 三类项目和业务指标

| 类型 | 当前可用证据 | 必补验收 |
|---|---|---|
| Device Web | transport 曾有只读记录，已释放，不能默认复用为冻结基线 | 独立冻结副本或同型替代仓。Vue2/3、PC/mobile 同名入口、能力集未知、局部键与共享 mixin。确认只改目标端 |
| 微前端 | HCT 有历史 heuristic 数据 | 分开验证 camera 同仓多模块和 HCP/HCT 子模块。宿主共享依赖、丢失子仓、gitlink 漂移、同名路径。检查实际修改仓与授权 |
| Electron | LED 清单为两顶层仓，近期脚本参数有冲突 | 非 Git 容器、Renderer 单侧、preload/IPC/main、外部服务协同。验证双仓基线、失败回滚及单仓提交隔离 |

三类均执行计划中的六类场景，共 18 格。每格保留输入、策略、物理仓、事件时间、实际调用、差异、回执和独立判定。每类都要覆盖拒绝旧候选、续跑故障、重建和恢复。常规开发以临时仓覆盖，最终工程签收再跑真实项目。

[历史记录](2026-12-07-adaptive-repair-review.md#L228)显示 HCT 10 票 85.6→81.3 秒，LED 40 票 65.6→57.2 秒，分别约下降 5.0% 和 12.8%。这是单轮 heuristic 的 shadow/adaptive 观察，未控制缓存和顺序，两批没有 L1，且 LED 仓型待核。相同 outcome 分布也不保证同票结论相同。4 和 3 是记录的直交票数，无法换算为少调用几次模型。没有独立业务验收，**真实修复率、二次挽回率、十票改码时长、单位成功成本均未知**。

工程通过后按计划同票配对 A 直接使用编码助手、B 标准输入单 Agent、C legacy、D adaptive。固定 SHA、模型、权限、预算、反馈条件，隔离会话和工作区，随机运行顺序，按 profile 分层盲验。报告原始 n/N、配对胜负、未验收数、失败类型、首候选、P50/P90、净墙钟、人工分钟、成本覆盖和回归。二轮挽回分母仅含首轮未过且收到有效反馈的票。内部重试单列。原计划的 25% 净墙钟下降是目标值，需同时保证独立通过和覆盖不降、无严重新增回归。

## 5. 建议修复顺序与测试质量

1. **先恢复安全和可运行性**。R02、R03、R08 隔离错误交付与误评分。R01、R04 打通 SDK 并恢复旁观等价。先把第 6 节的反例固化为会失败的回归。R16 同步纠正试验配置。
2. **统一输入和决定**。R12、R05、R15。复用 contracts 中的类型，避免再增加一套独立决策结果。每票固定输入版本、物理仓、候选和实际动作。
3. **闭合一次真实修复**。R07、R06。再做 R09–R11 的一次补查。一次只增加一种重试来源，共享原有预算和编辑许可，记录反证、实际调用及停止原因。
4. **完成恢复，再优化等待**。R13、R14。调查落盘后、修改后提交前、提交后发布前三处强制结束子进程。新进程分别从无检查点与丢失内存检查点状态启动。断言调用次数、候选摘要、HEAD、暂存区、用户文件、latest、预算和报告，确认无重复应用、丢票或双计。
5. **再做工程签收与业务试点**。三入口加部署产物、三类 18 场景、新旧模式切换、回退和真实配对评估分开记录。任一错票、越权、错误通过或状态不明仍写入均阻断放行。

### 哪些测试会给出过强的信心

| 文件 | 现有断言与应补证据 |
|---|---|
| test_routing_wiring.py、test_interruption_recovery.py | shadow 只检查计划或拟派发列表。应捕获实际 SDK 请求并比较 Agent3 执行顺序 |
| test_repair_receipts.py | 直接给通用循环注入 check，正式调用没有该回调。应从 repair 入口断言第二次编辑和最终交付 |
| test_followup_round.py、test_reentry.py | 替身验证 kwargs 和手工历史。需要验证最终提示、实际限额、无关票不变、重新加载和重复启动 |
| test_interruption_recovery.py | 第一个中断在替身返回知识前，另一个删除 latest 后调用首跑替身。只见报告存在，未验证进程重启、原提交或计费 |
| test_cli_skill_contract.py | 正则核对命令和参数，另用手写 payload 校验一次。应从两条入口取得同票产物比较来源、空值和字段 |
| test_eligibility.py、test_reader_version_gate.py | 直接调用判断函数和手工构造标记。应读取实际重建报告并调用正式提交及旧读取器 |

维护上建议优先减少并行的状态表达。attempt.py 同时管理输入、SDK、编辑、回执和落盘，容易出现“报告有字段，执行没消费”。先用集成测试固定行为，再按现有模块划分责任。逐步移除无消费者的参数、宽泛异常吞没与重复派发判断。每次验收同时记录输入、真实调用和最终磁盘状态。

## 6. 本次验证记录及可复现反例

- `git diff --check 26841c9 c815de0` 通过。
- `.venv/Scripts/python.exe -m pytest -q` 无需上次的临时导入补丁。**1155 通过、6 跳过、0 失败，232.43 秒**。pytest-asyncio 提示默认事件循环作用域配置将变化。
- 对含跳过项的三个文件加 `-rs` 复跑，19 通过、6 跳过，已包含在全量里。缺两份脱敏 CSV 导致 4 项跳过，缺 peitao 检出和 Nexas 各 1 项。
- 以下是额外诊断，**未计入 pytest 通过数**。只对诊断明确说明的情形做进程内替换。测试提交只发生在临时仓。工作区仅新增本报告。

| 实验 | 预期 | 实际 |
|---|---|---|
| 正式图，两票 L1/L2，真实分组、仅替换 SDK 末端 | off 和 shadow 调查两票，adaptive 调查 D2 | off 正常，另外两种在调用前报 MatchCandidate.source 校验错误 |
| 仅在诊断进程临时改为允许的来源值 | shadow 与 off 等价 | shadow 实际仅派 D2，记录却显示无直交，D1 带 fastPath |
| 正式图启用一次补查 | 返回、磁盘与续跑知识一致 | 返回有 reentry，磁盘没有，仍有请求。报告最低版本为空 |
| 正常拒绝后重建，再损坏反馈指针并提交 | 标明失效，拒绝提交 | 重建仍为 patch_ready，指针损坏后退出码 0，临时 HEAD 前进 |
| 单目标 A 仅有 B 的通过记录 | A 未通过 | V2、allPassed=true |
| 同目标旧败新过 | 当前候选独立判断 | 旧失败导致 allPassed=false |
| 只补 D1，返回含 D2 占位 | D2 不变，已回答问题清空 | D2 降为未调查，D1 仍有旧问题 |
| 候选记录、空对象快照、缺 latest | 状态不明需阻断 | 对账 ok=true，仅提示缺指针 |

### 附录 A · 正式工作流

本次另将下方 fixed 换成默认的 cluster 复跑，两种分组均复现 R01。另一次将 cartography_mode 改为 heuristic，同时删除 with patch.object 行并把下一行左移一级，直接运行未替换的正式工作流。三种模式都返回成功，adaptive 补查仍出现内存与磁盘不一致，说明 R11 独立于 R01。

在仓根使用已安装开发依赖的 Python，分别在独立进程运行代码块。以下复用本提交的测试夹具，禁用 CodeGraph，不发真实模型请求。第一轮保持原始来源。若要隔离 R04，在新进程执行同一段前先加入下方三行诊断代码。此替换只用于让流程越过第一个错误，不能作为产品修复或通过证据。若要观察非 SDK 分支，将 cartography_mode 换成 heuristic，此时 runner 仅模拟返回原始基线，不能用调用列表推断计费。

```python
import os,json,importlib,tempfile
from pathlib import Path
from unittest.mock import patch
os.environ.update(BUGFIX_CODEGRAPH='0',BUGFIX_INVESTIGATION_GROUPING='fixed',BUGFIX_INVESTIGATION_CONCURRENCY='1')
from tests.platform.test_routing_wiring import _repo,_batch
from bugfix_platform.workflow.run import run_three_agent_workflow
from bugfix_platform.sdk.cartography import CartographyResult
import bugfix_platform
print(bugfix_platform.__file__)
with tempfile.TemporaryDirectory() as td:
 w=_repo(Path(td))
 for mode in ['off','shadow','adaptive']:
  calls=[]
  def runner(r):
   calls.append([t.defectId for t in r.defect_batch.tickets])
   return CartographyResult(True,r.baseline,'sdk')
  out=Path(td)/mode
  with patch.object(importlib.import_module('bugfix_platform.agents.cartographer.run'),'create_cartography_runner',return_value=runner):
   res=run_three_agent_workflow(work_dir=w,defect_batch=_batch(),routing_mode=mode,artifact_dir=out,cartography_profile='device_web',cartography_mode='sdk',analyze_mode='heuristic',apply_fix=False,followup_rounds=int(mode=='adaptive'))
  print(mode,res.ok,res.error,calls)
  if res.ok:
   k=res.artifacts.code_knowledge
   print('plan',k.investigationProgress.get('routing'),'reentry',bool(k.investigationProgress.get('reentry')),'disk',bool(json.loads((out/'code-knowledge.json').read_text(encoding='utf8'))['investigationProgress'].get('reentry')))
   print('report',res.artifacts.analysis_report.minReaderVersion,[(t.defectId,t.outcome,bool(t.fastPath),bool(t.followupRequest)) for t in res.artifacts.analysis_report.tickets])
```

可选的诊断前置代码如下。

```python
from bugfix_platform.agents.cartographer.localize import LocalizationHit
orig = LocalizationHit.as_candidate
LocalizationHit.as_candidate = lambda s: {**orig(s), "source": "grep"}
```

### 附录 B · 候选资格、分组、合并、恢复和评分

以下调用仓内测试夹具创建一次性 Git 仓，故意损坏其中的反馈指针。不要替换为业务仓路径。若将来修复早期断言导致后续步骤无法继续，可拆分独立运行。

```python
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace as S
from tests.platform import test_eligibility as e
from tests.platform.test_followup_round import _knowledge,_request
from tests.platform.test_repair_entry import _batch
from bugfix_platform.agents.analyst.verification import classify_runs
from bugfix_platform.agents.analyst.report_store import rebuild_analysis_report_from_snapshots
from bugfix_platform.agents.analyst.attempt import _followup_request_for
from bugfix_platform.agents.cartographer.investigation import investigate_groups
from bugfix_platform.sdk.cartography import CartographyRequest
from bugfix_platform.workflow.followup import run_followup_round
from bugfix_platform.workflow.reconcile import reconcile
import json
with TemporaryDirectory() as d:
 root=Path(d)
 repo,head,out,args=e.staged.__wrapped__(root)
 e._import(out,'D1:F1',parent='D1:v0',feedback={'kind':'acceptance','acceptance':'rejected'},revision={})
 print('rebuild rejected',rebuild_analysis_report_from_snapshots(out).tickets[0].outcome)
 (out/'defects/D1/feedback-latest.json').write_text('{')
 print('corrupt pointer commit',e.main(args),e._git(repo,'rev-parse','HEAD')!=head)
 b=_batch()
 key=b.tickets[0].defectId
 k=_knowledge(dict(defectId=key))
 calls=[]
 result=investigate_groups(CartographyRequest(str(repo),b,k),lambda req:calls.append(1),route_by_id={key:'L1'},needs_agent2={key:True},probe_evidence={'mode':'shadow'})
 print('shadow calls',calls,result.knowledge.investigationProgress.get('delegatedToAgent3'))
 print('request',_followup_request_for(b.tickets[0],dict(routeDecision=dict(level='L2',reasonCodes=['multiple_candidates']),localization=dict(candidates=[dict(path='src/a.ts')]),outcome='patch_ready'),None,S(remaining=4)))
 old=_knowledge(dict(defectId='D1',openQuestions=['old']),dict(defectId='D2',investigationStatus='complete'))
 fresh=_knowledge(dict(defectId='D1',investigationStatus='complete'),dict(defectId='D2',investigationStatus='not_investigated'))
 u=run_followup_round(knowledge=old,report=S(tickets=[S(followupRequest=_request())]),cartographer=lambda **kw:fresh)
 print('merge',[(m.defectId,m.investigationStatus,m.openQuestions) for m in u.merged.defectCodeMatches])
 a=root/'defects/D3/attempts/a1';a.mkdir(parents=True)
 (a/'analysis.json').write_text('{}')
 (a/'attempt.json').write_text('{"patchSet":{"delivery":"candidate"}}')
 print('reconcile',reconcile(root).as_dict())
 r=dict(command=['pytest'],result='passed',exitCode=0,coverage='unit',candidateDigest='new',targetId='B')
 print('wrong target',classify_runs([r],targets=['A'],candidate_digest='new').as_dict())
 print('old failure',classify_runs([dict(r,result='failed',exitCode=1,candidateDigest='old'),r],targets=['B'],candidate_digest='new').as_dict())
```

