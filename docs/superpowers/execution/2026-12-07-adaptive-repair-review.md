# 第一阶段代码复核与修复清单

复核对象为 `review/adaptive-repair@26841c9`。任务编号沿用[自适应缺陷修复实施计划](../plans/2026-12-06-adaptive-repair-plan.md)。当前 3 项基本完成，11 项已有部分实现，4 项待实施。

## 可复现的结果

| 检查 | 复核结果 | 影响 |
|---|---|---|
| Python 3.12.6 全量测试 | 原分支有 2 项收集错误。仅在独立进程补入 `typing.Any` 后，1089 通过、6 跳过 | 正式 SDK 分组也依赖该模块。历史测试数字不能用作本提交的通过记录 |
| 用户拒绝旧候选 | 在临时 Git 仓导入 `change_expected` 和 `rejected` 后，正式 `commit` 返回 0，HEAD 前进 | 已失效候选仍能作为当前结果交付 |
| 多目标验证 | 两个验收目标共用一条未绑定目标的单元测试，得到 `allPassed=True` | 验收覆盖被高估 |
| V3 与 V4 | 不同目标、不同环境的同名命令得到 V3。仅有确认人，缺目标和候选摘要时得到 V4 | 等级高于现有证据 |
| 轻量定位 | `src/previewUrl.vue` 先命中文件名，后续源码读取次数为 0，结果为 `weak_only` | 明确代码命中丢失，竞争候选也未检查 |
| 同仓分级 | 单仓 `src/a`、`views/b` 得到 L3。单仓 `src/a`、`src/b` 得到 L1 | 目录被误当仓库，同目录内竞争候选漏判 |
| 三仓归档 | HCT 已完成分析、`plan_only`。transport 未完成且不可行动、`plan_only`。LED 未完成且不可行动、`needs_ticket_info` | 每仓各一票，均为 `applyFix=false`。用于只读 SDK 基线。[原始归档](../../baseline-runs/20261207-02-deepseek-baseline.zip) |

6 项测试跳过来自本机缺少脱敏 CSV、peitao 检出或 Nexas 安装。上述临时注入仅用于诊断。另有历史 MiniMax 运行使用了修复后源码，实施计划已将其标为作废基线。

## 已实现部分的修复与验收

| 优先处理 | 项目 | 缺口及建议修复 | 关闭条件 |
|---:|---|---|---|
| 1 | 12 · SDK 导入 | 补齐 `investigation.py` 的 `Any` 导入。在正式 SDK 入口用替身触发分组。[源码](../../../platform/bugfix_platform/agents/cartographer/investigation.py#L129) | Python 3.12 下标准 pytest 命令可直接收集并跑完，替身收到正式入口发出的请求 |
| 2 | 22 · 旧候选交付 | 让提交、报告展示和重建共用候选资格检查。根据最新有效反馈、目标版本、候选身份及当前工作区判定，保留历史快照。续跑失败时仍保留撤销状态，涉及已应用的用户更改先对账。[提交入口](../../../platform/bugfix_platform/workflow/commit.py#L23) | 导入拒绝或目标变更后，立即提交、续跑失败后提交、报告重建后提交均失败，HEAD 和暂存区保持原样 |
| 3 | 25、05 · 验证证据 | 从 `entry.ticket.acceptanceCriteria` 取有效目标，接入修改前回执和用户验收来源。多目标检查须证明目标覆盖。V3 比较目标版本、环境与基线检查。V4 要求明确通过且绑定确认人、目标、版本和现候选。补齐最低读取版本的端到端约束。[评分](../../../platform/bugfix_platform/agents/analyst/verification.py#L89) · [报告接线](../../../platform/bugfix_platform/agents/analyst/attempt.py#L1522) | 三个误判反例均转为未通过。正式报告按真实目标列出等级和缺口。确认旧读取器不能续写新版运行，旧产物仍通过读取与提交预检 |
| 4 | 02、08 · 检索 | 让定位优先使用有出处的精确检索线索，对已命中的文件继续读取并升级证据，对其余候选继续按预算核查。沿用共享文件表，在 L1 执行链补齐延迟建图。补做 CLI 与 Skill 产物的契约一致性检查。[轻量定位](../../../platform/bugfix_platform/agents/cartographer/localize.py#L155) | 能以正文独有的路由、IPC 或错误码定位源码。文件名命中仍会读取。三类夹具验证读取上限与零同步建图 |
| 5 | 03、06 · 分级 | 使用已有 `repo` 或 `repoPath`，明确区分同一调用链与竞争入口。强制 L3 需要实际协调修改或复杂机制的证据。L1 必须有低成本检查依据。票面提示只帮助检索。[分级](../../../platform/bugfix_platform/agents/analyst/adaptive_route.py#L336) | 同仓多目录和同目录竞争候选均正确消歧。真实跨仓协同可进 L3。删除可选提示后，同一证据得到同一路由 |
| 6 | 12 · 按需调查 | 调度使用实际动作和 `needs_agent2`。将轻量定位发现的候选、源码引用及范围按原语义交接。把现有名字含 L2、实际只有 L1 和 L3 的夹具替换为真实 L2 直交和补查两条路径。[分组](../../../platform/bugfix_platform/agents/cartographer/investigation.py#L145) · [测试](../../../tests/platform/test_localize.py#L304) | L2 证据充分时零模型调用，存在缺口时按指定范围调查。恢复只补未完成项，报告能追溯探测证据 |
| 7 | 21、22 · 反馈与有效状态 | 将反馈分类接到实际导入和版本合并。明确文本可形成带出处的变化，含混回复保留待确认。验证旧祖先反馈不会覆盖较新的目标。正式续跑读取父轮与实际应用状态，以父轮有效目标为比较基准，区分清空与继承。失效时屏蔽旧会话和定位证据并重新探测，绑定明确验收后直接归档。[合并](../../../platform/bugfix_platform/agents/analyst/revisions.py#L89) · [有效状态调用](../../../platform/bugfix_platform/agents/analyst/attempt.py#L96) · [问答收敛](../../../platform/bugfix_platform/agents/analyst/continuation.py#L160) | 通过正式入口复测纯文本改目标、清空后补附件、父版本冲突、仅否定旧假设、PC 转移动端、未应用与已应用仍失败。分析、收尾和改码消费同一份有效输入 |
| 8 | 09、10 · 预算与决策记录 | 从正式持久化产物恢复同一逻辑尝试的预算。新反馈形成的尝试按计划独立计量。接入短请求与一次补查。在稳定的 attempt ID 下记录路由、调查、编辑、验证和等待事件，覆盖有授权的改码票，组级成本只计一次。[预算恢复](../../../platform/bugfix_platform/agents/analyst/attempt.py#L396) · [账本落盘](../../../platform/bugfix_platform/agents/analyst/attempt.py#L818) | 用正式入口验证中断恢复不重置余额，改码票有落盘账本，可复算首候选和阶段耗时，缺失费用标未知 |

01、07、11 已有结构化目标、三类架构边界、跨仓目标配对及共享摘要的实现和回归证据。后续集成时保留相应回归，避免把逻辑模块路径当作物理仓库身份。

## 仍待实施的任务

| 顺序 | 项目 | 实现与复验重点 |
|---:|---|---|
| 9 | 19 · 候选循环 | 在已有候选循环内消费当前摘要对应的验证结果。区分功能失败、环境缺失与未执行。以一次候选失败、修正后通过的正式入口测试验证纠错和原有尝试上限 |
| 10 | 16 · L1 快速修复 | 让三类局部票跳过 Agent2 模型并及时进入 Agent3，沿用改码授权和有效证据门禁。遇共享消费者时停止局部写入并升级 |
| 11 | 17 · 动态补查 | 将 Agent3 的明确证据缺口传回 Agent2，按票复用有效记录。覆盖一次补查、失效证据重查、原预算继承、无进展停止 |
| 12 | 29 · 正式流程 | 接通 CLI、HTTP、LangGraph 和续跑的模式选项。先旁观验证，再通过显式模式验证按票调度、切换、进程重启、报告及打包。同步修复 transport 的 `plan_only` 与不可行动状态矛盾 |

F 批工程验收通过后，使用冻结的 HCT、transport、LED 基线和一致的模型配置做配对试点。记录真实改码验收、耗时、模型费用、人工投入和回归。历史只读归档支持对照背景，收益以正式试点数据为准。

---

## 复核意见处理记录（2026-12-08）

按上表顺序逐项修复；每项都补了对应反例的回归测试。全量 **1102 通过、4 跳过**，冻结基线校验仍通过。

| 优先 | 复核项 | 处理 | 回归 |
|---:|---|---|---|
| 1 | 12 · SDK 导入 | `investigation.py` 补 `typing.Any`（该模块没有 `from __future__ import annotations`，Python 3.12 在 `def` 时求值会 `NameError`）；另加一段 AST 检查，扫描全仓无 `__future__` 的模块，确认没有第二处同类问题 | `test_investigation_batches.py` 在标准命令下可收集 |
| 2 | 22 · 旧候选交付 | 新增 `analyst/eligibility.py`：`evaluate()` 用最新有效输入判定，`assert_deliverable()` 接进 `workflow/commit.py`。拒绝/目标变更/候选后又来反馈/工作区不符 → 提交失败且 HEAD 与暂存区保持原样；明确验收 → 转归档并拒绝重复交付；判断只读落盘记录，快照与历史提交不改写 | 新增 `tests/platform/test_eligibility.py` 6 例（含复核的两条反例） |
| 3 | 25、05 · 验证证据 | 目标改从 `entry.ticket.acceptanceCriteria` 取；多目标要求每条回执声明 `targetCoverage.criterionId`，未声明的记缺口；V3 增加目标版本与环境下同名命令的隔离；V4 要求"明确通过 + 确认人 + 目标 + 目标版本 + 当前候选摘要"五要件；新增 `stamp_reader_version()`，写快照汇总时带新版字段就抬 `minReaderVersion`，旧产物不受影响 | `test_verification_levels.py` 14 例（三个误判反例均转为未通过）、`test_reader_version_gate.py` |
| 4 | 02、08 · 检索 | 文件名命中不再中断内容扫描（原先 `break` 直接跳出，导致 reads=0）；命中项可被正文命中升级为代码级证据；任务 02 的 `searchHints` 参与定位 | `test_localize.py` 新增审阅反例；真实 `previewUrl.vue` 现为 `found/located=True` |
| 5 | 03、06 · 分级 | 仓身份改用候选自带 `repoPath`（`_physical_repos`），不再用路径首段猜仓；同仓多目录不再判 L3；同目录竞争候选不得进 L1 | `test_adaptive_route.py` 新增两条审阅反例 |
| 6 | 12 · 按需调查 | `investigate_groups()` 接受 `needs_agent2`：L2 证据充分直接交接（零模型调用），有缺口才按范围补查；交接时把定位候选按原语义传给 Agent-3；`run_cartographer()` 透传 | `test_localize.py` 新增 L2 直交 vs 补查用例（替换原来"名字叫 L2、实际只有 L1/L3"的夹具） |
| 7 | 21、22 · 反馈与有效状态 | 导入时落盘 `detectedChanges`（分类器真正接入导入路径）；问答收敛在"明确清空 expected"时不再回退旧 `confirmedTarget`；续跑以**父轮有效目标**为比较基准；目标变更时丢弃旧会话并清空旧事实/引用/验证结论 | `test_feedback_kinds.py`、`test_effective_state.py` |
| 8 | 09、10 · 预算与决策记录 | 预算恢复改从**落盘父快照**读取（原实现读 `previous_payload`，该结构无预算字段，等于从未恢复）；只有"没有新反馈"才恢复，新反馈独立计量；账本补 `edit` / `check` / `wait` 事件，改码票不再只有 `analyze` | `test_ledger.py` 新增端到端（父快照 used=20 → 续跑 `resumed=True`、`remaining<=4`） |

### 仍未处理（按计划属后续批次）

- 19 · 候选循环消费验证结果（批次 E）：本轮只做了 V0~V4 的判定与报告接线，循环内按候选摘要消费回执仍待实现。
- 16 · L1 快速路径与"L1 执行链延迟建图"：`localize` 已做到零建图，但 L1 要接到 Agent-3 执行链上才有意义，属批次 E。
- 17 · 动态补查回传（批次 E）。
- 29 · 正式流程接线（批次 F）：`routes` / `needs_agent2` 的 API 与测试已就绪，CLI/HTTP/LangGraph/续跑的模式开关与按票调度尚未接。
- 02 · CLI 与 Skill 产物契约一致性检查：本轮未做。
- transport `plan_only` 与不可行动状态矛盾：属批次 F 收尾项。

---

## 三仓零成本验证（2026-12-08）

接线完成后在三个真实仓上跑完整链（heuristic 建图 + heuristic 分析 + `routing-mode=adaptive`，零 SDK、零 CodeGraph 索引）。
脚本 `_baseline_runs/run_three_repo_heuristic.py`，产物与汇总在 `_baseline_runs/three-repo-adaptive/`。

| 仓 | 形状 | 分级 | 直交 | 定位耗时 | 边界 / 缺口 | 结果分布 |
|---|---|---|---:|---:|---|---|
| hct | 宿主 + 21 子仓 | L2×8, blocked×2 | 2 | 3.5s | route-table / submodule×21 / host / shared | plan_only×5、unlocalized×4、not_code×1 |
| transport | 双入口设备 Web | L2×8, L1×2 | 7 | 1.4s | capability / capability-bridge / host / route-table / route×32 / mixin×6 | plan_only×5、unlocalized×5 |
| led | 两个真仓（calibrationtool + calibration-subsystem） | L3×3, L2×34, blocked×3 | 3 | 3.0s | route×10 + 缺口 2 | plan_only×36、unlocalized×1、needs_ticket_info×3 |

全链耗时：hct 251s、transport 82s、led 115s（其中建图与匹配占大头，分级本身 <5s）。全票 `verificationCoverage.minLevel=V0`——没跑构建/测试，符合"没有可判定的通过证据就是 V0"。三个仓工作区仍干净（只有 12-07 遗留的 `.codegraph/`，本次运行没有新增）。

### 这轮真仓跑出来的 4 个问题（都已修）

1. **led 假 L3：37/40 票被判跨仓**。`_confirmed_cross_boundary` 只看"候选落在两个物理仓"，而 led 确实是两个真仓，于是几乎每票都升 L3。修法：候选铺开只算"可能跨仓"，要 `located`（有代码级证据）或多仓共享消费者/协议变化才升 L3。修后 37→3，剩下 3 张是真跨两仓的票。
2. **transport 仓型配置错**。之前基线一直用 `electron_node`，而它是双入口 PC/mobile 设备 Web（`APP-pc.vue` / `APP-mobile.vue` / `Router` / `dispatch.asp`），于是建图只出 1 个模块并报 `main/preload/renderer-missing`——缺口是自己配置错造出来的。换成 `device_web` 后 45 个模块、边界与缺口都合理。
3. **`architecture.gaps` 没进产物**。`SharedBaseline.architecture` 只带了 summary/entryPoints/modules，边界模块算出的缺口（led 的 `capability-object-missing`、`end-unknown`）在 `code-knowledge.json` 里看不到。已补，且空即不写。
4. **报告缺 `routeDecision`**。决策只写在 `DefectCodeMatch` 上，`TicketReport` 没带，事后无法追溯"这张票为什么这么查"。已在 attempt 组装时写入。

### 仍未接线（后续批次）

- L1/L2 直交目前只影响"要不要发 Agent-2 模型调查"；Agent-3 侧仍是每票都分析。按票调度（跳过不必要的分析会话）属任务 29 剩余部分。
- `BUGFIX_CODEGRAPH=0` 时仍会创建 `.codegraph/`：三处 `ensure_codegraph` 调用点还没收敛到共享基线（任务 19 前置）。
- 19（循环消费回执）、16（L1 接执行链）、17（动态补查）未做。

---

## 批次 E 进展（2026-12-08）

### transport 已放出

用户要自行使用，已从冻结基线摘出并放回原分支（`master` → `329437591`，快进 228 个提交、子模块对齐、工作区干净）。

- `frozen_baseline.py` 新增 `release` 动作：写入 `releasedAt` / `releasedHead` / `releasedNote`；
  `compare()` 跳过已放出的仓，`verify` 明确打印"已放出"。记录保留，重新冻结才能再比基线。
- 校验口径变为 **2 类业务仓、23 个仓库/子模块**。
- 活仓体检脚本改名 `evals/run_live_repo_check.py`，仓清单只剩 hct / led。

### 19 · 候选循环内消费验证结果（已完成）

- 回执按工作区指纹归属：只有"命令跑完后工作区没再变"的回执算当前候选，旧候选上的通过/失败只当历史。
- 分类点前移到**编辑会话之间**：失败/阻断写成反证，在下一次编辑的 `retryFeedback` 里交给模型，不再等循环结束才汇总。
- 三种情况分开：没有声明检查（不编造失败）、环境阻断（`stopReason=verification_blocked`，不再盲改）、功能失败（沿用最多三次候选循环）。
- 报告口径不变：会话里跑过的全部命令照旧进 `suggestedVerify.commands`，只有绑定到最终候选摘要的才参与 `verifyStatus`。
- 新增 `tests/platform/test_repair_receipts.py`（5 例：跨候选归属、无检查不编造、环境阻断、失败→通过绑定第二个摘要）。

### 16 · L1 快速路径（核心完成）

- 新增 `analyst/fast_path.py`：`plan_fast_path()` 只对 L1 裁剪上下文（有效证据 + 引用 + 范围 + 检查），非 L1 返回空计划、行为不变；`escalation_request()` 在 L1 发现共享消费者或跨仓时请求升级。
- `attempt.py` 接线：L1 票写 `fastPath`（含用量对照）、越界时写 `escalation` 并停止写入（`outcome=other_blocked`，不产生候选）。
- 契约新增可选 `TicketReport.fastPath` / `escalation`，空即不写，旧产物摘要不变（同步进 `snapshot_digest` 的 `added_optional` 与旧载荷测试的模拟清单）。
- 新增 `tests/platform/test_fast_path.py`（9 例）。

### 仍未做

- 17 · L2/L3 动态重入（结构化补查请求 + 一次往返）。
- 09/22/25 之外的 29 剩余项：按票调度、恢复对账、灰度回退。
- 三处 `ensure_codegraph` 收口（`BUGFIX_CODEGRAPH=0` 仍会创建 `.codegraph/`）。

### 17 · L2/L3 动态重入（核心完成）

- 新增 `analyst/reentry.py`：
  - `build_followup()` 生成结构化补查请求（问题、范围、触发引用、焦点路径、预算、父尝试、跨边界项），L1 或预算耗尽返回 `None`；
  - `OscillationBlocked`：同一批证据上重复问同一件事直接拒绝，不消耗预算；
  - `merge_followup()` 只**加**证据：旧候选、已排除范围、已搜范围、事实全部保留，其他票不受影响，重入历史追加到 `investigationProgress.reentry`；
  - `downgrade_allowed()`：L3 要求所有强制原因都被新证据消掉，L2 要求新增定位证据且范围不再宽。
- `attempt.py` 在分析后写 `followupRequest`（只写请求，**不擅自再跑 Agent-2**；是否真跑由 workflow 决定，一次往返）。
- 契约新增可选 `TicketReport.followupRequest`，空即不写，旧摘要不变。
- 新增 `tests/platform/test_reentry.py`（8 例）。

### 三仓验证（本次改动，hct + led，零成本）

`evals/run_live_repo_check.py adaptive`：hct 191.8s、led 68.5s，均 ok。

- 分级：hct L2×8 + blocked×2；led L3×3 + L2×34 + blocked×3；定位 2.5s / 2.0s。
- 边界与缺口：hct 无缺口；led 仍报 `capability-object-missing`、`end-unknown`。
- 结果：hct plan_only×5 / unlocalized×4 / not_code×1；led plan_only×36 / unlocalized×1 / needs_ticket_info×3。
- 全票 `verificationCoverage.minLevel=V0`；账本事件 `analyze`。
- **注意**：这两个仓本轮没有一张 L1 票（唯一的 2 张在 transport，已放出），所以 `fastPath` 在真实仓上没有被触发过——目前只由单测覆盖。要真验 L1，得等 transport 重新纳入或换一批带 L1 的票。

---

## A–D 剩余验收补跑（2026-12-08，transport 不参与）

transport 保持放出状态，用 hct + led + `tests/fixtures/repos`（device-web / electron / micro-frontend 三类夹具）把能跑的验收补齐。计划里勾掉 **12 项**。

| 项 | 证据 |
|---|---|
| A·05 | `tests/contracts` 61 例：旧 JSON 读回、扩展字段往返、字段别名、错误枚举、无效状态、跨票引用、不兼容写入；旧载荷经实际读取器重算 `snapshot_digest` 仍相等，报告重建与 commit 预检覆盖 |
| A·02 | 三类样例由 `tests/fixtures/repos` 的 device-web / electron / micro-frontend 夹具承担；新增 `test_cli_skill_contract.py`：把 Skill 文档里所有 `agent1 <子命令>` 与 `--开关` 抠出来逐条对照真实 CLI（`xlsx-to-raw` 走透传模块也纳入），文档漂移即红 |
| A·03 | `test_adaptive_route.py` 18 例：删掉可选初判后同证据同路由、单仓竞态深查、未知入口 L2、缺图只记原因 |
| B·08 | `test_localize.py` 19 例 + 三个真仓实测；本轮修掉一个真 bug（见下） |
| C·06 / 09 / 10 | 路由 18 例、预算 12 例、账本 13 例全绿；真实仓分级分布与账本耗时已落盘 |
| C·12 | **hct 真仓混合批次实测**（见下） |
| D·21 / 22 / 25 | 反馈 12 例、有效状态 10 例、验证等级 14 例；22 的"当前资格校验 + 续跑接入"已交付（`eligibility.py` + `continuation.py`） |

### 本轮跑出的两个真问题

1. **大仓里 L1 永远进不去**。`localize` 的 40 次读预算被无关文件按遍历顺序吃掉，明明文件名已命中却停在 `read_budget`，于是一张入口清晰的票也拿不到代码级证据 → 永远判 L2。改成**先读文件名已命中的那些**，再做全量内容扫描。修完 hct 上同一张票从 `read_budget/L2` 变成 `found/L1`。
2. **heuristic 模式下"直交"没有记录**。分级算了、决策也写进了 `routeDecision`，但 `not_investigated` + `handoff` 只在 SDK 调查路径里标。抽成 `mark_handoff()`，两种模式共用。

### hct 真仓混合批次（4 票，其一为构造票）

`_baseline_runs/hct-mixed-l1-defect-batch.json`：3 张真票 + 1 张"票面含仓内唯一标识符"的构造票，用于在真实仓上触发 L1。

```
分级: {'L1': 1, 'L2': 3}   直交: [构造 L1 票, 一张真 L2 票]   定位耗时: 0.85s
BGCM-SYNTH-L1-001   L1  not_investigated + handoff   fastPath=Y  报告带 scope   followup=n
BGCM2026091602600   L2  not_investigated + handoff   （L2 证据充分 → 直交，零模型调查）
BGCM2026091602416   L2  failed                        followup=Y  （L2 有缺口 → 请求补查）
BGCM2026091602514   L2  failed                        followup=Y
```

这条同时证了 C·12 的"L1 调查模型调用为零、仍可通过交接校验""L2 直交与补查两条路"和 E·16 的"局部票绕过 Agent-2 调查进入 Agent-3"。

### 仍未验（需要额外条件）

- **真实 SDK 会话**的中断/重复计费（C·09/10）与"L1 零模型调用"的严格形态（C·12）：heuristic 下本来就没有模型会话，只能证"不派发调查"。要严格证需要一轮付费 SDK 跑。
- **Electron / 设备 Web 的真仓样例**：夹具能覆盖契约与建图，但 `transport` 已放出，真仓那一类空着。
- **脱敏 CSV 回放**：`缺陷拉取/脱敏/*.csv` 未入库，A·05/D·21 的真实数据部分仍 skip。

---

## F·29 第一批（2026-12-08）

### 做了什么

1. **模式贯通三处入口**：`routing_mode`（`off` 默认 / `shadow` / `adaptive`）现在在 CLI、HTTP 首跑（`CreateRunOptions.routingMode`）和 Nexas 适配器（参数表 + 校验 + 透传）都能设。缺省不下发 → 旧行为逐字节不变。实际模式写回 workflow state（`routing_mode`），`code-knowledge.investigationProgress.routing` 里带 `mode` 与 `policyVersion`。
2. **按就绪度调度**：`analyst/run.py::_schedule_by_level()` 把本批票排成 L1 → L2 → L3 → 其他（同级保持票面顺序），仍是**一次** `run_analyst`：分支、锁、批次预算、汇总都是一份，不逐票重开。报告在末尾按**票面顺序**重新排序，单票不会覆盖其他票。
3. **每票发布**：新参数 `publish_each`，每票原子落盘后重写汇总（`_republish_report`），L1 的结果不必等 L3 长调查结束。只在 `routing_mode != off` 时由 workflow 打开。
4. **续跑对账**：新增 `workflow/reconcile.py`，只读地核对 attempt / `latest` / 快照 / 重复回执 / 重复计费 / 工作区漂移。`_resume_locked` 进来先对账：**"已执行但状态不明"直接拒绝再写**（`ResumeRequestError`），只缺 `latest` 指针或工作区被用户改过只是提醒。
5. 平台包重新构建：139 文件 / 514 KB，`reconcile.py` / `routing.py` / `fast_path.py` / `reentry.py` 都在包内。

### hct 真仓实测（4 票混合批次）

```
[agent3] schedule: BGCM-SYNTH-L1-001=L1, BGCM2026091602416=L2, BGCM2026091602514=L2, BGCM2026091602600=L2
报告顺序: 按票面（BGCM2026091602416 … BGCM-SYNTH-L1-001）——调度顺序不影响汇总顺序
分级 {'L2': 3, 'L1': 1}，直交 2 张，L1 票 latest 已单独落盘
```

### 计划勾选

F·29 勾掉 2 项：入口贯通（CLI/HTTP/适配器/部署图一致）、按就绪度调度 + 按原顺序合并。

### 还没做（F 剩余）

- **中断恢复**：`no checkpointer` 与 `InMemorySaver` 两种配置下的进程重启未模拟；"中断点设在调查后 / 写后提交前 / 提交后发布前"三个点的验收没跑。
- **旁观转正式**：`shadow` 目前只影响路由（记录不生效），"旁观仅读既有证据、不新增 SDK 调用"未单独验。
- **三类联测与灰度**：Device Web（Vue2/Vue3、PC/mobile）、微前端（camera 同仓多模块、HCP/HCT 子模块）、Electron（非 Git 容器两个顶层仓）的 18 个场景；transport 已放出，Electron/设备 Web 真仓那一类无法覆盖。
- **收益评估与回退演练**：需要付费 SDK 对照跑与真实批次。

---

## F·29 第二批 + E·17 收尾（2026-12-08）

### E·17 补查往返（实现项补齐）

新增 `workflow/followup.py`：

- `run_followup_round()` **只调一次** `cartographer`，且只针对报告里请求的票（`ticket_ids`），
  请求内容（问题/范围/焦点路径/触发引用/预算）随 `probe_evidence` 一起下去；
- 合并走 `analyst.reentry.merge_followup`：旧候选、已排除范围、其他票全部保留；
- `rounds_done >= 1` 直接 `rounds_exhausted` 跳过——同一批证据不问第二遍；
- `cartographer` 抛错时返回 `merged=None`，原 knowledge 不被替换。
- 接进 `run_three_agent_workflow(followup_rounds=N)`：默认 0（不补查），设 1 时在编排层
  再问一次 Agent-2，然后只重跑受影响的票并用 `merge_analysis_report` 合并、重新发布。

### F·29 中断恢复与旁观

- 新增 `tests/platform/test_interruption_recovery.py`（6 例）：
  - 中断点一（调查后）：`no-checkpointer` 与 `InMemorySaver` 两种配置重启都恢复，票不丢；
  - 中断点二（写后提交前）：只有 attempt+快照、缺 `latest`，对账判为提醒不阻断，续跑补齐报告；
  - 状态不明（声称分析过但没快照）：`resume_defects` 抛 `ResumeRequestError`，明确拒绝再写；
  - 旁观模式：`shadow` 记录拟选动作（`decisions` 有、`delegated` 为空），但执行不变。

### hct + led 两仓验证（shadow / adaptive 各一轮，零成本）

| 模式 | 仓 | 耗时 | 分级 | 直交 | 定位 | 缺口 | 结果 |
|---|---|---|---|---|---|---|---|
| shadow | hct | 85.6s | L2×8, blocked×2 | **0** | 2.1s | — | plan_only×5 / unlocalized×4 / not_code×1 |
| shadow | led | 65.6s | L3×3, L2×34, blocked×3 | **0** | 1.3s | 2 | plan_only×36 / unlocalized×1 / needs_ticket_info×3 |
| adaptive | hct | 81.3s | L2×8, blocked×2 | 4 | 2.1s | — | 与 shadow 完全一致 |
| adaptive | led | 57.2s | L3×3, L2×34, blocked×3 | 3 | 0.9s | 2 | 与 shadow 完全一致 |

结论：**shadow 与 adaptive 的产出分布逐项相同**（旁观不改变结果），差别只在"直交"计数——
adaptive 真的把 4 张（hct）/ 3 张（led）票从 Agent-2 调查里摘出去了。

### 计划勾选

本轮勾掉 4 项：E·17 的 workflow 往返、F·29 的协调者对账、旁观先行、首跑/续跑/选票/heuristic 分别验证。
计划剩余 **24 项**，集中在 F 的三类联测（18 场景）、灰度回退演练、收益评估与签收——
这些要么需要 Electron/设备 Web 真仓（transport 已放出），要么需要付费 SDK 对照跑。
