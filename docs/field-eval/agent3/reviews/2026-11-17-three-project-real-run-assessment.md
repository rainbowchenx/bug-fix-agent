# 2026-11-17 三项目实测独立复评

日期：2026-11-17（Asia/Shanghai）。**按用户最新要求，仅分析 peitao、transport、hcp；其余项目不纳入任何指标或交付结论。**

本地已从 `5c5c2f9` 快进到远端 `405b544`；新增提交只有运行包，未改产品代码。运行声明版本为 `5c5c2f9`，包含昨日 `3c5d8d7` 的优化。只读解压到 `/tmp/bugfix-eval-20261117`，未执行包内脚本/pickle，也未调用真实模型。

证据包：[本轮ZIP](../../../../bugfix-runs-2026-11-17-交付包.zip)，SHA256 `b46c82dcf401ef6c1d5cdf4da0cddde7b95c7ab6244670135855fa3c7596b3dd`。历史基线：[11-16复评](2026-11-16-three-agent-real-project-assessment.md)。验收依据：[优化方案](https://github.com/rainbowchenx/bug-fix-agent/blob/d0eb1baaeadbbe2eb06a865c464e0fa40d9a05e7/docs/superpowers/specs/2026-11-16-three-agent-evidence-quality-design.md)、[实施计划](https://github.com/rainbowchenx/bug-fix-agent/blob/d0eb1baaeadbbe2eb06a865c464e0fa40d9a05e7/docs/superpowers/plans/2026-11-16-three-agent-evidence-quality-implementation-plan.md)、[当前实现与验收状态](../../../architecture.md#验收状态)。

可复核产物：[统计JSON](2026-11-17-three-project-artifact-statistics.json)、[18票配对CSV](2026-11-17-three-project-ticket-comparison.csv)、[正式评分器复算](2026-11-17-official-score-recomputed.json)。归档内部路径以下均相对ZIP根目录。

## 1. 直接判断

**昨天的改动有局部、可核实的正向收益，但这批结果不支持“整体分析效果已显著提高”。Agent2未达正式交付标准；Agent3可用于人工复核的只读报告试点，尚不宜按稳定、可信的缺陷分析产品正式验收。** 不以没有补丁扣分，本批明确要求 `applyFix=false`。

| 对象 | 当前结论 | 依据 |
|---|---|---|
| Agent1 | 素材准备基本达标；语义质量仍需加强 | 93/93原文及哈希保真、无漏票；两条误拦截改善；错配预期仍未被针对性标注 |
| Agent2 | **不达标** | 85次条目级schema拒绝，逐票facts/scopes全空；候选仍呈规则基线；只读Bash检查有实际SDK遮蔽警告 |
| Agent3 | 受控只读辅助报告试点可用；稳定正式交付未达标 | 16/18有结构化分析、2票解析失败；目标与因果表述仍有实际问题；缺业务G3和二轮反馈实测 |
| 昨日优化整体 | 输入保真、报告分层方向正确，不能据现有得分宣称总体效果提升 | 同一新真值下旧14/18→新15/18，唯一新增命中来自分析失败票继承的Agent2候选 |

“无法独立证明真实根因”是证据边界；下面列出的SDK丢弃、权限检查、目标错配等则是**现有材料已足以确认的交付问题**，不能全部推给缺业务仓。

## 2. 范围、可比性与计分

三线原始CSV分别19、37、37条，共93条；每线6张同编号票进入Agent3，共18张，全部来自strict池。因此本批不能评估Agent3在needs_info票上的实测效果，更不能外推全部93票的分析质量。

三个业务仓声明的Git HEAD两天一致：peitao `4e819a59…`、transport `92ed6fc0…`、hcp `8c0e17bc…`。这改善可比性，但包中缺少完整dirty/内容快照和原始工具轨迹，不能据相同HEAD认定整个环境完全一致。

本轮三线runtimeProfile均记 `modelId=EB-DeepSeek-Flash`、`contextWindow=null`、`inputModalities=[text]`、`capabilityStatus=unknown`、`smokeStatus=not_executed`。这**不能证明**约1M多模态配置已生效，也不能只凭模型别名断言服务真实能力。没有受控的“同模型/同预算/同技能”A/B实验，因此因果归因需克制。

### 评分复算与配对比较

使用当前仓库的正式 `packaging/eval_agent3.py` 重新评分，三线汇总及reportDigest均与包内score一致。**计算本身未发现错；主要问题是指标解读和两天真值变化。**

| 项目 | 旧输出按旧主路径 | 旧输出按本轮主路径 | 新输出按本轮主路径 | 新输出中完成分析的命中 |
|---|---:|---:|---:|---:|
| peitao | 6/6 | 6/6 | 6/6 | 6/6 |
| transport | 2/6 | 2/6 | 3/6 | 2/6 |
| hcp | 4/6 | 6/6 | 6/6 | 6/6 |
| 合计 | 12/18 | **14/18** | **15/18** | **14/18** |

主路径或Alt集合有8/18个case变化。把旧输出也套入本轮真值后，hcp旧结果已是6/6，不能把4→6计作昨日代码的定位收益。按旧真值固定比较，新输出13/18、旧输出12/18；按新真值固定比较则15/18、14/18，均只多一个目录命中。

唯一新增主路径命中是交通 `BGCM2026102202247`：本轮 `other_blocked`，rootCause为分析未完成，候选与Agent2的rapidOSD路径一致。因此该新增命中**不构成Agent3成功新增分析的证据**。当前指标仍是目录/文件覆盖，不是因果或修复正确率。

包内现有cases均未绑定人工ratingBinding，G3明确未评。本次未把缺少绑定的路径基准当用户验收；`repair.successRate=null`符合范围。

## 3. Agent1：确定的正向收益及边界

- 93个原始唯一ID全部进入batch，无漏/增；18张选票与昨日相同，且与全量对应对象完全一致。
- 93/93 sourceDocument原文、recordId、UTF-8 SHA256、section偏移通过核对。CSV按 `newline=''` 读取，避免把两条交通票内嵌CR误判为丢失。
- 原始前置条件、测试数据、pagespy回放链接现在可回查。相比昨日只有提炼字段，属于可直接归因于保全功能的进步。
- 三字段observed/expected/steps的93票同比未变，未发现本轮新造提炼内容。78 strict、6 locatable_only、9 needs_info。
- HCP `BGCM2026110303691` 从needs_info变strict，避免把“没有错误提示”误当“未提供错误详情”；`BGCM2026111009071` 从needs_info变locatable_only，保留明确反向排行问题，且未臆造expected。

仍需改进：93/93 relevance都是通用uncertain，说明语义相关性尚未逐票完成，而不是“已识别93处风险”。04188（用户管理等待 vs 键盘退出安装模式）、03610（ONVIF跳转 vs ISUP添加）、03691（添加ONVIF vs 编辑设备）仍保留错配源信息，未给针对性的冲突标记。

业务列按白名单保留，不等于完整源行归档：交通35票保存版本号，但软件名未进入sourceDocument.fields。peitao fields全空是原CSV没有这些环境/版本专列，不能说是Agent1又丢字段。93条attachmentRefs均为空，但原文链接仍保留，不能把空数组等同链接丢失或图片已读。

证据：`<项目>/00-原始工单/*.csv`、`01-agent1/defect-batch.json`、`defect-batch-6.json`。

## 4. Agent2：主要不是“调查够不够深”，而是交接产物失效

| 项目 | 目标票 | 已启动组 | invalid_match计数 | facts / scopes | 有候选票 | 已记录SDK估算金额 |
|---|---:|---:|---:|---:|---:|---:|
| peitao | 19 | 3 | 19 | 0 / 0 | 14 | $11.11 |
| transport | 37 | 5 | 29；另1组不可解析 | 0 / 0 | 11 | $12.65，缺失败组金额 |
| hcp | 37 | 5 | 37 | 0 / 0 | 12 | $20.00 |
| 合计 | 93 | 13 | **85** | **0 / 0** | 37 | **$43.76（估算记录不完整）** |

### 4.1 16票调度上限解除了，但不能据此认定有效调查已覆盖

三线93票都进入了分组调用。HCP确实从一次最多16票变成5组覆盖37票，工程调度有正向进展。但12个可解析组全部出现 `dropped=invalid_match:<组票数>`，合85次；最终facts和searchedScopes均为空。

代表：HCP第一组detail为 `turns=69; reason=completed; cost=$5.06; dropped=invalid_match:8`。`_coerce_sdk_match` 会把无法通过DefectCodeMatch的条目整体丢弃；调用方保留baseline并按原始返回ID更新覆盖状态。因而能同时出现“模型completed”“条目丢弃”“最终partial”。

准确结论是**85次条目级schema拒绝、没有交付结构化逐票调查证据**。由于未保留原始SDK返回和具体ValidationError，不能把85直接当85个唯一原始响应ID，也不能断言是facts字段、source枚举或其它某一字段导致。顶层“只是模型没填facts/scopes”证据不足。

最终候选的why仍为 `exact basename`、`package/dir`、`weak basename substring` 等规则命中。例如HCP04123/04635均给resourceAppManagement的通用loading文件；A3随后排除并另找HotSpare/LinkageConfigForm。候选source=grep本身不能证明模型逐票读过源码。架构增强可能仍有价值，但不能替代被丢弃的调查交接。

### 4.2 状态和成本不应误读

实际状态为85 partial、4 search_draft、4 not_investigated，共93，不是“所有原始票全部partial”。交通第三组8票返回 `sdk returned no parseable JSON cartography`，其中4票有规则草案、4票无候选。它们确实进入过调用，因此单看not_investigated不能区分“从未启动”和“调用后失败”；需要结合investigationRuns。

该失败组是9398/6318所在组；Agent3解析失败的却是0935/2247。不能直接把两张A3失败归因为同一A2失败组。

包中记录的695 turns/$43.76只覆盖可读SDK估算记录，不是实际结算费用；失败组缺金额，且没有Agent3独立账单。旧包三线可读A2金额为$16.12，调用覆盖范围也不同，不能直接比较单票修复成本。当前更不能认定有效调查的成本效率提高。

缓存只复用complete组，本批没有complete。即使配置了缓存，也不能宣称本批已验证有效复用/失败续跑；当前材料无同配置二次续跑案例。

### 4.3 必须先解决的只读边界

三线 `02-agent2/run.log` 第1条警告均明确：allowed_tools整项允许Bash等工具，会使 `can_use_tool` 不被调用；SDK提示改用PreToolUse hook或收窄allow规则。

当前代码的Bash只读命令白名单依赖 `_can_use_cartography_tool`。因此这条限制在本轮SDK配置下**没有可靠生效证据，并有明确遮蔽告警**。这足以作为正式交付阻断，但不代表本轮已经发生改码；材料不足以证明发生写操作，也不足以独立证明整段Agent2零源码变化。

## 5. Agent3：报告更可解释，但质量还未稳定

### 可确认的正向变化

- 全18票有对应条目，applyFix=false；16票形成真实内容的结构化分析，2票诚实标incomplete/other_blocked。
- 98条claims：39 supported、36 conditional、23 unverified；41个分类问题。确实能区分事实、假设与后续证据，而非只新增空字段。
- 147次claim引用中117次可解析到本轮valid Evidence，30次尚不能机器解析。**39条supported均没有发现引用不存在/非valid的问题**，其余引用降级是结构门槛的正向作用；但源码片段存在仍不等于根因正确。
- 09314明确指出“交互要求移除”与原用例“弹框确认”冲突，避免把互相矛盾的验收直接当同一目标。
- 08006/02007、HCP04123/04635等票能排除Agent2软候选，独立重定位，说明A3不盲从A2。这是能力线索，不足以证明正确根因或昨日新增收益。

### 稳定交付仍有的问题

1. **执行可靠性**：旧包三线17/18有plan_only，本轮16/18；交通0935、2247没有可解析分析。14/18条目notes含 `partial=true; reason=max_turns`，但analysisStatus仍是completed。可理解为“已形成报告”而非“问题已查清”，产品展示与指标必须说清，不能自动归因为24轮一定不足。
2. **目标错配处理不一致**：04188承认用户管理现象与键盘退出用例不相符，却没有直接向用户澄清权威验收目标；03610问ONVIF落地路由，但未显式清理ISUP添加的错配expected。原文保存成功，不等于当前验收目标已经正确。
3. **条件机制仍被摘要合并**：02007区分了两类入口/同步重活，但摘要仍倾向合成同一次交互的完整因果链；2s来源、事件队列/坐标命中的解释尚需真实轨迹。
4. **粗目录满分掩盖端侧不确定**：00881第一候选why称“本缺陷HPP/iOS”，原始title/description未给出该端信息，包中也缺支持其具体端别的可复核证据。不能据此断言mobile一定错误，但应当标为待澄清假设，而不是默认主修复端；`src/view/device/ipc/`命中并不能验收端侧正确。
5. **证据复核材料不足**：182条Evidence没有逐条persistentRef/revision；知识产物有仓级gitHead，但不能替代单次分析内容快照。报告保留了片段，尚缺完整工具轨迹和可复核校验诊断，无法独立完成业务G3。
6. **二次投递未测**：本批没有真实用户补充后的第二轮案例。源码单测通过不等于09314等业务目标在二轮必然保持。

三线18/18 actionability.allowed=false，不按此直接扣分：真实问题可能确需澄清，而且本轮不授权编辑。但也不能把结构化问题已存在当“过度阻断已在实项目解决”；需用补充信息前后成对案例验证可阻断、也可合理放行。

证据：`<项目>/03-agent3/analysis-report.json`、相邻run.log、`defects/<票>/attempts/<attempt>/attempt.json`及原始票。dossiers/评分表是评测者整理材料，不当作独立工具轨迹或已完成人工验收。

## 6. 交付判定与下一步顺序

### Agent2正式交付：不通过

先解决三件事再重跑：

1. 保存至少一组原始SDK响应、具体schema错误loc/type及实际SDK/CLI版本，定位85次丢弃。把输出协议说清、增加有界收尾修复或保留可合法交接的线索；非法证据仍不计valid，不能靠放松门槛或伪造facts获得complete。
2. 修正实际工具权限路由，验证不合规Bash会被真正执行前拒绝；补业务仓HEAD/dirty/内容摘要前后对照。不能用直接调用白名单函数的单测代替SDK真实路由验证。
3. 报告明确区分请求启动、输出解析、schema接受、证据调查完成，保留失败账单/原因，并实测续跑；不只看ok=true和组数。

逐票调查方向仍应保留。本次不支持“可复用仓图比逐票调查更有用”或“逐票调查无用”，因为关键交接内容没有成功保存，无法公平评价其价值。

### Agent3：可受控只读试点，不通过稳定正式交付验收

优先补交通两票JSON/预算末段诊断，校验最终目标冲突是否真的转化为具体补充请求，规范路径/行号引用及证据版本。以少量同票、同代码、同模型条件重跑，独立人工逐主张核对，避免先普遍加轮数掩盖协议和调查路径问题。

本批没有补丁、应用或业务回归是符合要求的，不是扣分项。修复能力及用户二次投递闭环的业务验收仍待另测。

### 最小补充材料

不需要整个业务仓。定位当前工程阻断最有价值的是：**任一invalid_match组的原始SDK JSON+完整ValidationError；交通两失败票的会话末段消息/退出原因；实际SDK和CLI版本及生效参数。** 评估语义则补04188/03610权威预期、00881端侧信息，以及09314一次真实补充续跑；不复制环境账号或人员字段。

## 7. 本次操作与限制

已拉取最新归档、安全解压、独立复算原始数据与评分、按同票和两套路径口径配对核对。没有修改产品代码，没有执行包中脚本，没有运行新模型或业务测试，也没有推送本次评估文档。更多材料会影响具体根因判定，但不改变目前已确认的工程交付阻断。
