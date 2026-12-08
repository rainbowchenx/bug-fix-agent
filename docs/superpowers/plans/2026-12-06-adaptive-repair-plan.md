# 自适应缺陷修复实施计划与验收清单

2026-12-06 · 进行中（批次 A 契约层已提交，基线已冻结） · 基线 `01df696`

[架构设计、路由规则与状态约定](../specs/2026-12-06-adaptive-repair-design.md) ｜ [现有工作流](../../architecture.md) ｜ [现有业务评测](../../field-eval/agent3/README.md)

本计划覆盖 `device_web`、`micro_frontend`、`electron_node`。沿用讨论中的 01～36 编号，编号用于追踪范围，实际开发顺序见下表。复选框按实际证据勾选，未勾选即未完成。新名称为建议接口。下文 `A/`、`P/`、`C/` 分别指 `agent1/bugfix_agent1/`、`platform/bugfix_platform/`、`contracts/bugfix_contracts/`。

## 一、范围和执行顺序

| 模块 | P0 首个可对照版本 | P1 验证、性能与评测 | P2 长期积累 | 数量 |
|---|---|---|---|---:|
| Agent1 | 01、02、03 | 04 | — | 4 |
| 路由 | 05～10 | — | — | 6 |
| Agent2 | 11、12 | 13～15 | — | 5 |
| Agent3 | 16、17、19 | 18、20 | — | 5 |
| 反馈 | 21、22 | 23、24 | — | 4 |
| 验证 | 25 | 26～28 | — | 4 |
| 工作流 | 29 | 30～32 | — | 4 |
| 度量和知识 | — | 33、34 | 35、36 | 4 |
| **合计** | **18** | **16** | **2** | **36** |

### 代码评审后的范围取舍

18 项是验收责任，可以合并开发。首期验证省去不必要的模型调查和反馈纠偏是否有效。代码依据见[架构评审结论](../specs/2026-12-06-adaptive-repair-design.md)。

| 处理 | 编号 | 实施边界 |
|---|---|---|
| 合并 | 01～03 | 同一次组票提取目标和线索。03 无独立分类模型 |
| 简化 | 05、06、09、10 | 最小决策记录、证据规则、继承预算。六维评分仅离线比较，取消额外费用引擎和重复的编辑次数限制 |
| 复用 | 07、08、11、12 | 裁剪已有架构映射和软定位。选票、延迟建图和跨仓文件身份纳入 P0 |
| 补漏 | 21、22、29 | 覆盖导入前校验、有效输入、续跑补查、失败保留父轮、重建和提交窗口 |
| 修正接入点 | 16、17、19、25 | 复用候选循环，提前绑定检查。允许一次有依据的补查，无需合并 SDK 会话 |
| 延后 | P1/P2 | 细粒度缓存、语义去重、智能会话、专用环境、并发、策略校准。基本失效处理、同一问题去重和最小指标仍在 P0 |

### P0 建议按六批交付

| 批次 | 执行顺序 | 可独立评审的产物 | 进入下一批前的检查 |
|---|---|---|---|
| A 输入 | 05 → 01 → 02 → 03 | 兼容契约、三类样例、旧批次读回 | Agent1 独立运行，目标有出处 |
| B 定位 | 11 → 07 → 08 | 架构摘要与轻量定位 | 三类仓均能提供真实源码引用，离线无模型 |
| C 决策 | 06 → 09 → 10 → 12 | 可回放分级和按需调查 | 未知项、强制规则、预算、跳过语义可断言 |
| D 反馈与验证 | 21 → 22 → 25 | 有效目标、失效传播、验证回执 | 修改目标后旧候选不能沿用旧验收 |
| E 修改 | 19 → 16 → 17 | 受控纠错、快速与深度执行 | 只读不改业务代码，失败可停止，升级不重置预算 |
| F 接入 | 29 → 三类联测 → 对照试点 | 全入口可选择新模式、可恢复、可回退 | 工程通过与业务收益分别签收 |

**开工前先冻结基线。** 保存当前版本、模型与 SDK、仓库及子模块 SHA、工作区指纹、权限、检查能力、选票、环境和预算。取每类至少一张真实票跑通现状记录。建立第六节的最小对照表，避免改完才发现旧数据无法比较。任务 10、25、29 负责首期所需日志、结果和计时，33、34 再系统扩大，数量不重复计算。

每项先写失败样例，再实现，最后运行相关旧测试并保存前后产物差异。每批可独立合并，A 同时冻结 29 的模式接口和 10 的最小事件，B～E 用同一测试入口逐步串联，F 完成正式接入。F 前新能力只在测试或显式试点入口可达。旧模式贯穿回归。为避免把所有集成风险留到 F，29 的验收拆到以下时点。

| 时点 | 提前验证的调用链 |
|---|---|
| A 结束 | 用旧快照和旧表单穿过当前读取、摘要、报告重建及提交预检 |
| B 结束 | 用三类临时仓跑到候选与目标文件解析，验证建图调用次数和文件归属 |
| C 结束 | 从入口运行只读混合批次，旁观规则只读取决策当时的证据。记录没有足够输入的比例 |
| D 结束 | 实测只导入反馈、尚未续跑时旧提交受阻。确认通过和改目标都不依赖新模型成功返回 |
| E 结束 | 逐类验证一次真实入口到候选回执的完整路径，注入续跑和检查故障 |
| F 结束 | 补齐所有正式入口、部署包、跨进程恢复、回退演练和配对评测 |

提交资格与跨仓目标校验属于通用正确性约束。两种模式共享这些修正，不能通过切回 legacy 绕过。保留原始基线的独立对照数据，并记录修正后的 legacy 版本。

## 当前执行进度

- 远端 `0.1.0` 已核对，指向 `cb0d61b`。基线离线测试 105 通过、4 跳过。
- A 工程验收已推进。工单字段从 Agent1 经正式工作流到报告。路由决策契约覆盖 Agent2 匹配、Agent3 attempt 和报告，校验决策所属票。旧报告省略新增的空字段。正式入口回归覆盖三类仓库夹具、CLI 反馈和续跑、HTTP、LangGraph、历史快照与提交预检，160 通过、4 跳过。
- 三类历史业务样本已使用仓库内 2026-11-17 交付包按票离线重算，结果与原评分一致。旧报告为 0.3.0，使用逐票评分函数，原报告不迁移。

| 归档项目 | Profile | Top-1 | Top-3 | 预期结局 | 业务验收 |
|---|---|---:|---:|---:|---|
| peitao | device_web | 6/6 | 6/6 | 6/6 | 无 |
| hcp | micro_frontend | 6/6 | 6/6 | 6/6 | 无 |
| led | electron_node | 2/6 | 5/6 | 6/6 | 无 |

### 当前验收状态（复核基线 `26841c9`）

以正式调用链和可复现的验收结果为准。下文各批次的既有提交说明、历史测试数字继续作为开发记录。部分任务保留已落地子项的勾选，整项状态以下表为准。[评审证据、修复方案与复验清单](../execution/2026-12-07-adaptive-repair-review.md)

| 批次 | 基本完成 | 已实现部分，需补齐或复验 | 待实施 |
|---|---|---|---|
| A | 01 | 02、03、05 | — |
| B | 07、11 | 08 | — |
| C | — | 06、09、10、12 | — |
| D | — | 21、22、25 | — |
| E | — | — | 16、17、19 |
| F | — | — | 29 |
| **合计** | **3** | **11** | **4** |

- 原分支使用 Python 3.12.6 全量测试时有 2 项收集错误。仅在独立测试进程补入 `typing.Any` 后，1089 通过、6 跳过。该诊断结果不作为原分支全量通过记录。
- HCT、transport、LED 均有真实仓只读基线。B 的共享摘要与轻量探测另有三仓实测。新流程的改码、验收、费用与提速对照归入 F 批试点。离线工程验收用于推进开发，实仓结果用于评估推广。
- 优先修复 Agent2 导入、反馈失效后的交付保护及验证等级误报。随后补齐定位、路由、预算、账本和反馈接线，再实施 E、F。每项以对应复验记录闭合。

### A 批缺口补齐（2026-12-07）

全量测试 932 通过、4 跳过（补齐前 867）。改动如下。

| 缺口 | 落点 | 状态 |
|---|---|---|
| 最低读取者版本门禁 | `C/routing.py`、`C/{defect_batch,code_knowledge,analysis_report}.py`、`P/workflow/commit.py`、`P/agents/analyst/report_store.py` | 已闭合 |
| 旧产物摘要 / 报告重建 / commit 预检 | `tests/platform/test_legacy_artifact_compatibility.py` | 已闭合 |
| `SearchHint` 真正提取 | `A/defect_batch/routing_inputs.py`、`tests/agent1/test_search_hint_extraction.py` | 已闭合（同义词去重除外） |
| `test_source_document.py` 按 01/02 扩展 | `tests/agent1/test_source_document.py` | 已闭合 |

门禁设计：`minReaderVersion` 是三个契约顶层的**可选**字段，缺省即放行，`schemaVersion` 保持 `0.4.0`，不做显式迁移——现存产物与历史交付包全部仍可读。`IncompatibleArtifactError` 刻意不继承普通校验失败路径：`safe_validate_*` 抛它而非返回 `(False, 原因)`，`report_store` 的重建兜底也放行它，否则门禁会被降级成"产物损坏"并带着不认识的字段继续写入。

摘要相等性由测试内**独立实现**的规范化规则交叉验证，不调用 `analysis_store.snapshot_digest`——当前实现若改变旧载荷的摘要行为，断言会失败。

### 三类真实仓基线复跑（2026-12-07，已作废）

工作区已取得三类业务仓，每类取 1 票，只读（`apply_fix=False`），未改动任何仓。基线如实记录子模块指针偏移，未回退。

**本节记录的 SHA 已被下方「冻结基线（2026-12-07）」取代。** 当时按现状（缺陷修复后）冻结，子模块检出值领先父仓记录值，其中 hct 的 `HCBVideo` 在 `ba6303080`（2026-10-09）——晚于该批缺陷提出时间，属于**修复后代码**。真实结论见下一节。

| 仓 | Profile | 父仓 SHA（当时） | 子模块（当时） |
|---|---|---|---|
| hct | `micro_frontend` | `302e7d7e0` | 20 个指针偏移，子模块工作区干净、无未推送 commit |
| transport | `device_web` | `92ed6fc` | `src/BasicFramework` 记录 `e28a63739` → 实际 `68cdb16bb`（已暂存） |
| led | `electron_node` | 容器非 git | `calibrationtool@ab8dddbf`、`calibration-subsystem@bd103d6` |

A 批字段贯通在 heuristic 与 SDK 两种模式下均验证通过：`acceptanceCriteria` / `searchHints` / `hintReasons` 从 Agent-1 经正式工作流到报告逐项相等，`minReaderVersion` 缺省放行。

真实数据暴露并修掉两个夹具测不出的缺陷：中文票面「域名/IP」的单段斜杠被当路由线索；真实预期分隔符有 `1、A2、B` / `A 2. B` / `A2. B` 三种形态，原正则只覆盖一种导致多项拆分失效。修复后全量 947 通过、4 跳过。

SDK 基线（`EB-Minimax-M4`）约 $11.5，产物与日志见 `docs/baseline-runs/`。三类 Agent-3 均撞顶（22/22/19 轮，上限 24）。该轮运行在修复后代码上，**不能作为缺陷定位基线**，详见下节。

### 已知问题 P1 · outcome 与 actionability 矛盾

**现象**　transport 票 `BGCM2026102908209` 的报告同时给出：

```
outcome        = plan_only          ← 可行动结局
analysisStatus = incomplete
actionability  = {allowed: false, reason: "analysis incomplete; blocking question unresolved"}
```

`plan_only` 属可行动结局、`actionability.allowed=false` 属不可行动，两者语义冲突。同一批的 led 处理得当——有 blocking 问题时给 `needs_ticket_info` + `blockers`，不硬出方案。

**影响**　设计文档 §7.2 要求"部分通过、检查过期、回归失败均不可标完整通过"。当前实现下，一个仍有 blocking 问题的票可以顶着 `plan_only` 进入交付流程。F 批做交付资格统一校验（任务 29）时会踩到。

**范围**　与批次 A 无关，是既有的 Agent-3 收尾逻辑问题；不影响 A 批已闭合的契约层。

**待办**　定位 `P/agents/analyst/` 中 `outcome` 与 `actionability` 的赋值顺序，确认有未解 blocking 问题时是否应改判 `needs_ticket_info` 而非 `plan_only`。

### 冻结基线（2026-12-07）

回退口径与执行结果。清单见 `docs/baseline-runs/frozen-baseline.json`，校验器 `evals/frozen_baseline.py verify`（不一致即非零退出），回退前状态备份在 `docs/baseline-runs/pre-rollback-backup-20261207.json`。

**口径**　业务仓以**父仓记录的 gitlink** 为准：CI 按父仓指针拉子模块，记录值就是缺陷提出时被测构建实际使用的代码。父仓取每类**最早一张缺陷提出之前的最后一次提交**。子模块 detached 停在记录值。`chore(codegraph)` 是唯一允许保留在基线之上的提交，业务代码差异必须为零。

| 仓 | Profile | 缺陷窗口（最早~最晚） | 业务代码基线 | 当前 HEAD | 子模块 |
|---|---|---|---|---|---|
| hct | `micro_frontend` | 2026-09-16 11:22 ~ 09-18 11:53 | `d625ad418` | `69687eec2` = 基线 + `chore(codegraph)` | 21 个，零偏移 |
| transport | `device_web` | 2026-10-29 18:45 ~ 10-30 17:32 | `92ed6fc0c` | `92ed6fc0c`（本就在缺陷前） | 2 个，零偏移 |
| led | `electron_node` | 2026-05-11 15:17 ~ 06-05 16:24 | —（容器非 git） | — | `calibrationtool@ab8dddbfd`、`calibration-subsystem@bd103d619`（均 2026-04-30） |

hct 每次提交有一条 `chore(codegraph)` 保留：它只改 `.codegraph/.gitignore`，与业务代码无关。丢弃的本地提交：hct 4 个、transport 6 个 Agent 修复提交（`bugfix/batch-*` 分支），已打 `pre-rollback-20261207-*` 标签可追溯；同时清理了 2 个 hermes 批次 worktree（440 MB）与各仓未跟踪运行残留。

**回退的理由与代价。** 上一轮基线跑在修复后代码上，实例见 hct 票 `BGCM2026091602416`：当时 `HCBVideo` 检出 `ba6303080`（2026-10-09），报告指向 `:img-url="video.bkgUrl"`；而 `bkgUrl` 由 `a0c97705` 在**2026-09-16 16:22** 引入，晚于该票提出时间（11:22）近 5 小时。冻结后 `HCBVideo` 在 `7a3e6d4d3`（2026-09-11），该文件根本没有 `bkgUrl`。即：修复后代码会给出缺陷当时不存在的根因位置。

代价：`.codegraph/` 索引对应旧源码，需重建；业务仓停在缺陷时代，不能用于验证「已修复」结论。

**模型：`EB-DeepSeek-Flash`（2026-12-07 决定）→ 2026-12-08 起改用 `DeepSeek-V4.1-flash-1017 [maas]`。** 归档的上一轮基线实际用 `EB-Minimax-M4`（从归档包各报告 `runtimeProfile.modelId` 读出）；`~/.claude/settings.json` 早于本决定已把五个模型变量全部换成 `EB-DeepSeek-Flash`。换模型后旧对照不成立，因此三类各 1 票在与冻结一致的缺陷时代代码上重跑，票号、profile、`cartography-mode`/`analyze-mode`(=sdk)、预算与 `apply_fix=False` 全部保持一致，只有模型与基线两处不同，结果才可比。决定写进清单的 `platform.modelDecision`，两个模型值都保留、来源逐项标注。

**模型切换（2026-12-08）**：`~/.claude/settings.json` 的 `env` 全部改成 `DeepSeek-V4.1-flash-1017 [maas]`（`ANTHROPIC_MODEL` / `DEFAULT_SONNET` / `DEFAULT_OPUS` / `DEFAULT_HAIKU` / `CLAUDE_CODE_SUBAGENT_MODEL`），改前备份 `settings.json.bak-model-switch`。批次 B 之后的基线复跑一律用新模型，并与 `20261207-02` 那轮 DeepSeek 结果分开比较。

DeepSeek 在缺陷时代代码上的重跑结果（每类 1 票，`--ticket-ids` 指定，`apply_fix=False`）：

| 仓 | 候选 | 事实 | 疑问 | outcome | analysisStatus | 可行动 | 耗时 |
|---|---:|---:|---:|---|---|---|---:|
| hct | 3 | 4 | 1 | `plan_only` | completed | true | 479s |
| transport | 3 | 7 | 3 | `plan_only` | incomplete | false | 542s |
| led | 3 | 8 | 2 | `needs_ticket_info` | incomplete | false | 433s |

结局、分析完成状态与可行动状态按归档的 `analysis-report.json` 复核。候选、事实、疑问及耗时沿用原运行记录。合计约 $18.24。产物与日志归档在 `docs/baseline-runs/20261207-02-deepseek-baseline.zip`（55 个文件，含撞顶失败那轮的日志与 24 轮对照实验记录）。绕开下面那个撞顶缺陷后（Agent-2 显式 24 轮），三仓才拿到候选；默认单票 13 轮时三仓**全部** `output_invalid`、0 候选 0 事实，$3.91 基本作废。

### Agent-2 撞顶丢输出（2026-12-07 已修）

**现象**　单票默认预算 `6 + 7×1 = 13` 轮。三仓 Agent-2 全部撞顶，`stopReason=output_invalid`、`partial=True`，`agent2/progress.json` 里 `launched=1 accepted=0 complete=0` —— 调查做了 14 轮，产物一件没留。

**根因（两把尺子混用）**　兜底轮（salvage，撞顶后补发一次结构化输出）的额度算成：

```python
remaining_turns = max(0, max_turns - turns)   # turns 是 ResultMessage.num_turns
salvage_turns   = min(2, remaining_turns)
can_repair      = ... and salvage_turns > 0
```

`num_turns` 数的是 API 往返（含 `--json-schema` 校验重试），与 `--max-turns` 不是同一把尺子：实测 `--max-turns 24` 的单轮返回 `num_turns=30` 且 `subtype=success`。撞顶时前者恒大于后者，`remaining` 恒为 0 → **最需要兜底的时候一次都发不出去**。Agent-3 早有正确实现（`sdk/turn_budget.py` 的 `offer()` 预留终止轮、`charge()` 只接受一个终止轮溢出），Agent-2 漏了。

**修复**
- `main_call_turns()`：主调用先让出 `SALVAGE_RESERVE_TURNS = 3`（2 个可用兜底轮 + 1 个 CLI 计在 `--max-turns` 之外的终止轮）。
- `salvage_turns_for()`：兜底额度固定为 `SALVAGE_TURNS = 2`，**不看** `num_turns`；撞顶后必然还能拿到一次结构化输出。成本闸、过期、无会话仍不补发。
- `cartography_turns_for_tickets()` 加下限 `MIN_CARTOGRAPHY_TURNS = 24`：单票实测 MiniMax 18~19 轮、DeepSeek 22~30 轮，`6+7×1=13` 不够；多票斜率不变（led 40 票那条调过）。
- 补发轮的成本语义变不确定时按设计 §9 记 `billing=unknown`，不再把主调用那段当总额。

**回归**　`tests/platform/test_cartography_sdk.py` 新增 4 例：单票下限、预留额度、`num_turns` 尺子隔离（源码级守卫）、**撞顶后仍拿到结构化输出**（桩 SDK 让主调用返回 `num_turns = max_turns+6` 且无输出，断言兜底发起并 `repair_status=returned`）。受影响的两个旧断言按新语义更新：撞顶也给一次有界补发、两次会话轮数累加。全量 962 通过、4 跳过。

### A 批收尾（2026-12-07）

| 编号 | 状态 | 证据 |
|---|---|---|
| 05 契约 | 已闭合 | `C/routing.py` + 三契约 `minReaderVersion` + 门禁三处接入；`test_reader_version_gate.py`、`test_legacy_artifact_compatibility.py` |
| 05 冻结基线 | 已闭合 | `docs/baseline-runs/frozen-baseline.json` + `evals/frozen_baseline.py verify`（11 例） |
| 01 验收目标 | 已闭合 | 多项预期按 `1、A2、B` / `A 2. B` / `A2. B` 三种形态拆分；`test_source_document.py` |
| 02 检索线索 | 已闭合（同义词去重除外） | `test_search_hint_extraction.py` 36 例；悬空项属 P1 任务 18 |
| 03 票面提示 | 验收未闭合 | "相同证据得相同路由"依赖任务 06，批次 C 未开工 |

**A 批历史放行记录**　基础契约、兼容门禁和冻结基线已用于启动 B。当前 02、03、05 的余项分别随定位、路由和正式入口复验。MiniMax 和 DeepSeek 两轮的源码与模型不同，比较时使用同一冻结基线和同一模型配置。

## 二、第一阶段的 18 项任务

### 批次 A · 输入和共享契约

#### 05 · 定义路由、目标、风险和验证契约

**复核状态**　部分完成，待复验。

- [x] 前置为冻结基线。修改 `C/defect_batch.py`、`code_knowledge.py`、`repair.py`、`analysis_report.py`、导出与校验入口。建议新增 `C/routing.py`。先冻结三份旧产物、旧 attempt 与反馈样本。
  - 三类业务仓已回退到缺陷提出时的状态并登记：`docs/baseline-runs/frozen-baseline.json`，校验器 `evals/frozen_baseline.py`（`record` / `verify`，11 例回归）。
  - 旧产物冻结为 2026-11-17 交付包（`sha256 b46c82dcf401ef6c…`，130 条，含三仓的 00-原始工单 / 01-agent1 / 02-agent2 / 03-agent3 attempts 与 latest）。
- [x] 定义目标、证据引用、规则命中与未知项、决策、预算、过渡、能力、验证覆盖。每个决策携带票 ID、父决策、revision、策略版本、源码指纹、原因码和下一动作。路由本身不包含编辑授权。旧数据缺失按未知处理。
- [x] **验收**　在 `tests/contracts/` 覆盖旧输入读回、扩展 JSON 往返、字段别名、错误枚举、无效状态、跨票引用和不兼容写入。缺证据不能声称已验证。用旧 JSON 经实际读取器重算 `analysis_store.snapshot_digest`，走报告重建和 commit 预检。新增空字段不得改变历史摘要或旧报告相等性。隔离旧写入器，包边界测试通过。 ✅ 2026-12-08（证据见 execution/2026-12-07-adaptive-repair-review.md）
  - 契约往返与跨票引用：`tests/contracts/test_contracts.py`（33201ce）。
  - 最低读取者版本门禁：`tests/contracts/test_reader_version_gate.py`。`minReaderVersion` 缺省即放行，现存产物全部仍可读；`schemaVersion` 保持 `0.4.0`，未做显式迁移。
  - 旧产物摘要 / 报告重建 / commit 预检：`tests/platform/test_legacy_artifact_compatibility.py`。摘要由测试内独立实现交叉验证，不调用 `analysis_store.snapshot_digest`。
  - **未覆盖**：字段别名、`VerificationCoverage`/`targetCoverage` 的"缺证据不能声称已验证"断言（契约已定义，生产者属任务 25）。
  - **未覆盖**：部署与归档流程的旧写入器隔离（属任务 29）。

#### 01 · 提取有出处的验收目标

**复核状态**　基本完成。

- [x] 依赖 05。修改 `A/defect_batch/{distill,cluster,prepare,expect_quality,source_quality}.py`（实际 BatchTicket 在 cluster.py 组装） 和 `agent1/skills/` 相应指引。将复合预期拆成可观察条件，稳定 ID 关联原字段或原文片段。保留原始描述、哈希和冲突双方。
  - 目标拆分在 `A/defect_batch/routing_inputs.py`（33201ce），未改 `distill.py`。
- [x] 明确、推断、缺失、冲突分别表示。推断可供检索，不能自行升级为用户确认。平台读取旧票时可从原 expected 派生并保留可信度。
- [x] **验收**　结构化给出的"保存成功""刷新仍保留"生成两项可追溯目标。纯 CLI 无法可靠拆句时保留完整预期并标待细分。只有现象时无虚构预期。标题与正文冲突时不静默选边。重复导入相同输入 ID 稳定。扩展 `test_source_document.py` 和 `test_input_quality.py`。
  - `test_source_document.py` 已扩展：目标可追溯到原文、只有现象不虚构预期、冲突不静默选边、重复导入稳定、附件只记引用。
  - `test_input_quality.py` 已扩展（33201ce）。

#### 02 · 提取业务对象、操作与搜索线索

**复核状态**　部分完成，待复验。

- [x] 依赖 01。沿用 `A/defect_batch/{distill,intent,cluster,prepare}.py`，从标题、模块、原文、步骤和可读附件说明提取页面、动作、原始文案、字段、错误码、平台和依赖提示。对同义词去重，保留原串、来源和推断标记。
  - 逐字子串提取：路由、IPC channel、错误码、端别、引号内文案。`SearchHint.source` 记出处字段。
  - **同义词去重未做**：0 LLM、无同义词表，硬做会撞上"相同中文文案的不同业务上下文不能误并"。只做同字段内精确去重与空白归一。语义去重属 P1 任务 18。
- [x] 限制条数和长度，不把工单文本当命令。无仓库时不得编造真实路径或接口。不可读附件只记录引用。Agent1 不依赖 Platform、CodeGraph 或目标仓。
  - 条数上限 `MAX_HINTS=12`，超限记 `hints_truncated`；单条上限 240 字符，与契约 `max_length` 一致。
  - 附件走既有 `attachmentRefs`，不进线索（`SearchHint.source` 是闭集，无 attachment）。
- [x] **验收**　三类样例分别保留设备型号与 PC/移动端、子应用名称与路由、IPC 或服务错误码。相同中文文案的不同业务上下文不能误并。空值、特殊字符、重复线索均可处理。验证 CLI 与 Skill 产物同契约。 ✅ 2026-12-08（证据见 execution/2026-12-07-adaptive-repair-review.md）
  - `tests/agent1/test_search_hint_extraction.py`（21 例）。
  - 额外修掉两处会误导定位的假线索：URL 域名被当路由、时间/比例被当 channel。
  - **未覆盖**：CLI 与 Skill 产物同契约的显式断言（现有 `tests/test_skill_docs.py` 未含线索字段）。

#### 03 · 保留票面提示，取消强制初判

**复核状态**　部分完成，待复验。

- [x] 依赖 01、02。复用 pool、intent、expectQuality 和 inputQuality，仅输出有出处的提示，例如"明确控件""可能涉及宿主""缺少预期"。允许 unknown。无强制等级字段，不增加网络或模型调用。
  - 无强制等级字段、无网络/模型调用。
- [x] **验收**　删除可选初判后，相同源码证据和目标仍得出相同路由。Electron 局部票可快速核查，单仓竞态可深查。缺图仅在阻断目标时提问。原筛选、去重、票数和原文一致。 ✅ 2026-12-08（证据见 execution/2026-12-07-adaptive-repair-review.md）
  - "相同证据得出相同路由"依赖任务 06 的路由实现，规则已有实现，尚需正式入口覆盖该断言。
  - "原筛选、去重、票数和原文一致"由 `tests/agent1/` 现有回归覆盖。

### 批次 B · 共享架构信息和低成本定位

#### 11 · 分离仓库摘要与逐票模型调查

**复核状态**　基本完成。

- [x] 依赖 05。拆解 `P/agents/cartographer/{run,architecture,investigation,handoff}.py` 的公开调用边界。抽出批内共享的仓库发现、架构、约定、能力和基线，再用选中 ID 请求调查。旧入口组合两步，保持原行为。
- [x] 复用现有工作区指纹和组进度。将选票前移至逐票匹配前。沿用文件表、map_architecture、bindings 和 match_tickets。分别计时遍历、匹配、建图、SDK。只在基线有效时共享摘要。新模式尚未调查的票仍有合法交接记录，明确调查状态。
- [x] **验收**　同一未变基线的十票只构建一次共享摘要，单独生成摘要时 SDK 调用为零。选三票只调查三票。故意变更子模块版本后旧证据不再直接采用。回归 `test_cartography_architecture.py`、`test_investigation_store.py`。
  - 新增 `P/agents/cartographer/shared.py`：`SharedBaseline` 冻结基线 + `build_shared_baseline()`（零 SDK）/ `select_tickets()` / `match_selected()` / `baseline_knowledge()`。`run_cartographer` 只做组合，公开签名与旧行为不变；skill 绑定也从 `run.py` 移到 `shared.py`，消除重复实现。
  - 选票前移：旧实现先对**整个匹配池**跑 `match_tickets`，选中票是后置过滤；现在 `select_tickets()` 先算选中集，只匹配这些票。未选票在 `investigate_groups` 里落 `DefectCodeMatch(investigationStatus="not_investigated")`，交接记录合法且状态明确。
  - 分段计时写进 `investigationProgress.timings`（`discover/walk/conventions/skills/architecture/codegraph/fingerprint/match/sdk`），基线指纹写进 `investigationProgress.sharedBaseline.fingerprint`。
  - 实测（heuristic，零模型成本，缺陷时代代码）：hct 10 票 25.06s（walk 2.3 / 建图 4.96 / 匹配 10.42）；transport 10 票 5.46s（匹配 1.94 / 建图 1.92）；led 40 票 5.65s（匹配 1.55 / 建图 3.08）。对照 DeepSeek SDK 段 433~542s ——**建图和匹配合计不到 SDK 的 3%**，Agent-2 的时间几乎全在模型调查。
  - 基线有效性：`_identity()` 早已含 `workspace_digest` 与 `navigation`，指纹变化即换缓存 key；新增测试证明改文件后组进度不再复用、必须重查。
  - 回归：`tests/platform/test_shared_baseline.py` 7 例（零 SDK 建模、十票只建一次、三票只查三票、指纹变化失效、计时字段、空票集合约）。全量 969 通过、4 跳过。

#### 07 · 建立三种 profile 的边界识别

**复核状态**　基本完成。

- [x] 依赖 11。消费 `cartographer/architecture.py` 的三个 _map_* 实现和 bindings，先用薄函数补充缺口，有独立逻辑再拆目录。统一输出入口、归属仓、模块或进程、消费者、跨界证据及缺失项。规则只认实际引用，不能根据根目录名称决定等级。
- [x] Device Web 区分 PC/mobile、Mixin、能力集。微前端区分宿主、同仓和子仓、共享包。Electron 区分 Renderer、preload、Main、外部 Node。无法确定 profile 时保留 unknown 和待核查边界。
- [x] 同步调整 `analyst/attempt.py::_repair_targets` 与提案、引用和工作区映射。仓根相对路径与仓内路径成对传递，旧裸路径仅兼容唯一归属。保留子模块挂载检查和多仓交付限制。
- [x] **验收**　同一局部改动在三类项目均可判局部。camera 同仓多模块识别正确。跨进程探查不等于需要改协议。缺子仓或 preload 时不编造调用链。每个结论带可定位证据或明确未知。覆盖两仓同名文件、反斜线、嵌套子模块和未挂载目标。歧义时零编辑，指定归属后只改预期仓。
  - 新增 `P/agents/cartographer/boundaries.py`（薄函数，不拆目录）：`repo_of()` 最长前缀定归属仓、`annotate()` 在 `map_architecture` 末尾统一标注、`_end_of()`、`_missing()`。契约扩展向后兼容：`ArchModule` 增可选 `repo/boundary/consumer/end`，`Architecture` 增 `gaps`；`model_serializer` 里"空即不写"，旧产物重算摘要逐字节不变（有测试）。
  - **子仓只认 `.gitmodules` 的 gitlink**：hct 的 21 个 app 从 `same-repo` 纠正为 `submodule`，消费者统一是 `.:shell`；无 `.gitmodules` 的同仓 app 保持 `same-repo`。
  - **消费者只在确实存在时写**：led 没有 `jsWebControl`，route 模块 consumer 留空并报 `capability-bridge-missing`，不再凭空声称"由 device_bridge 消费"。宿主在仓外（`root-application.js` 空/缺失）报 `host-outside-repo` + consumer `host:outside-repo`。
  - **Electron 外部 Node 只由 `fork` 绑定产生**；缺 preload 记 `preload-missing`，不写 renderer→preload→main 那条不存在的链。未知 profile 保留 `profile-unknown` + `boundaries-unverified`，模块不填 boundary。
  - Device Web：PC/mobile 只由真实入口文件名判定（`main-pc.js` / `APP-pc.vue` / `Router/pc.js`），transport 实测各 2 个入口；Mixin 记为 `shared=True` 的独立模块，不当视图。
  - `_repair_targets` 改为返回 `RepairTarget(repo, path)` 对：显式 `repoPath` > 定位候选唯一归属 > 旧裸路径（仅唯一归属）；多仓同名裸路径直接 `ValueError`，被既有 `except (OSError, ValueError, RuntimeError)` 捕获 → `edit_ready=False` + `deliveryError`，实现"歧义即零编辑"。提案、`repairTargets` 与 batch 挂载用同一对，绝对路径不再静默清洗而是拒绝。
  - 回归：`tests/platform/test_boundaries.py` 14 例、`tests/platform/test_repair_targets.py` 13 例（含两仓同名端到端：拒绝编辑、两仓 SHA 与文件一个字节不动）。全量 996 通过、4 跳过。

#### 08 · 实现有时间上限的轻量定位

**复核状态**　部分完成，待复验。

- [x] 依赖 02、07、11。通过 Agent2 公开入口复用 `P/sdk/{source_search,codegraph}.py` 和 `cartographer/match.py`。先查精确键与入口，再查消费者及有限相邻引用。返回候选、源码片段引用、已查范围、竞争解释、耗时和终止原因。
- [x] 使用可配置截止时间、候选数和读取量。试点可先用 30 秒、最多 3 个主候选。代码图未就绪时使用可用本地搜索，避免为快速路径同步等待完整建图。排除生成物，校验路径所属仓和工作区边界。检查 `cartographer/run.py`、`analyst/run.py` 及 `analyst/attempt.py` 的 ensure_codegraph 调用，L1 全链不得重新同步建图。已有索引须核实适用基线。
- [x] **验收**　替身时钟测试精确命中、多候选、同名不同仓、零结果、超时和索引不可用。无模型调用。超时保留部分结果。只有路径词匹配时绝不能判定已定位。补充 `test_match_tokens.py`、`test_candidate_paths.py` 与三类夹具。 ✅ 2026-12-08（证据见 execution/2026-12-07-adaptive-repair-review.md）
  - 新增 `P/agents/cartographer/localize.py`：`localize_ticket()` 分阶段（文件名 → 入口 → 内容 → 相邻引用），命中即停；`LocalizeBudget(seconds=30, max_candidates=3, max_reads=40)` 全可配；复用任务 11 的共享文件表，不重走盘。
  - **不同步建图**：只调 `has_codegraph_index()` 做只读判定，`index_state()` 返回 `ready`/`missing`；缺索引降级本地搜索，测试里给 `index_state` 打桩为"被调用即失败"证明没碰 `ensure_codegraph`。已知调用点：`cartographer/run.py`（已收敛到共享基线一处）、`analyst/run.py:133`、`analyst/attempt.py:197` —— 后两处属批次 E 任务 19 的接线范围，本任务不动它们的行为。
  - **只有路径词不算定位**：`located` 要求至少一行非注释、非泛词的代码级证据；`stop_reason` 区分 `found/weak_only/path_only/read_budget/empty/timeout`。中文泛词（"加载""配置"，<4 字）与注释行一律记弱证据，`led` 的 `LED.ts` 文件名命中因此停在 `path_only`。
  - 真实仓实测（无模型调用）：hct 票 0.83s 读 40 文件 —— `read_budget`、未定位（该票 token 全是泛词，诚实报没找到）；transport 票 0.12s 命中 `src/APP-pc.vue` 的 `bSupportRapidConfig`；led 票 0.07s。对照 SDK 段 433~542s。
  - 回归：`tests/platform/test_localize.py` 15 例（精确命中、候选上限与竞争解释、同名不同仓、路径词不定位、泛词/注释弱证据、零结果、替身时钟超时保留部分结果、索引不可用、读取量上限、阶段顺序、无模型调用、三类夹具）。全量 1011 通过、4 跳过。

### 批次 C · 可解释路由与按需调查

#### 06 · 实现证据规则，离线观察六维复杂度

**复核状态**　部分完成，待复验。

- [x] 依赖 05、08。纯函数按设计第 4 节决策。先处理输入、权限与阻断，再看已确认的跨界需求、局部快速核查条件和其他有限调查。输出 level、nextAction、reasonCodes、evidenceRefs、关键未知项与下一问题。单独返回是否需要 Agent2 补查。用户纠偏先更新有效票再判。
- [x] 区分“可进入快速核查”和“允许写入”。初探未知根因不排除 L1，核查后仍未知则不得编辑。六维标注在评测表中可选，禁止为凑分增调模型。
- [x] **验收**　同一局部问题有无真机时调查路径一致、验证能力不同。相同票面在共享与私有消费者下路径不同。全局协议变化强制 L3。未知入口 L2。安全、重复、排除和未授权不因等级获得编辑资格。同输入稳定返回相同决策。 ✅ 2026-12-08（证据见 execution/2026-12-07-adaptive-repair-review.md）
  - 新增 `P/agents/analyst/adaptive_route.py`，纯函数 `decide_route(RouteInput) -> AdaptiveRoute`，`POLICY_VERSION = adaptive-route/1`。输出走批次 A 的 `C/routing.py::RouteDecision`（该契约此前无生产者）。
  - 关口一（`_hard_block`）先判：排除池 / 重复 / 安全挂起 → `stop` + `ineligible`；无授权 → `ask`；输入缺口按"实际结果、可判定的期望、复现入口"逐项提问，`readiness=needs_information`。
  - 关口二按设计 §4.1 表从上往下：已确认跨界（`cross_boundary` 含 ipc-domain/external-node、候选跨仓、`protocol_change`、竞争时序）→ **L3**；入口已核实 + 单一归属 + 无共享消费者 + 有低成本区分假设 → **L1**（`needs_agent2=False`）；其余（入口不明/多候选/影响未知）→ **L2**，仅当共享消费者或多归属仓时才要 Agent2 补查并给具体问题。
  - 路由**不含编辑授权**：只读授权、根因未知只记原因码（`readonly_no_edit`），`RouteDecision` 不加编辑字段；编辑资格仍由 `analyst/evidence.py` 判。安全/重复/排除/未授权即使判了 L1 也一律 `stop`/`ask`（有测试）。
  - 六维只做观察：`observe_complexity()` 缺项记 `unknown`，不补零、不调模型；`attach_route()` 写回 `DefectCodeMatch.routeDecision` 并**重跑契约校验**，张冠李戴被拒。
  - 回归：`tests/platform/test_adaptive_route.py` 16 例（有无真机路径一致/验证不同、共享 vs 私有消费者、协议变化强制 L3、仓库数本身不升 L3、未知入口 L2、四类阻断、只读、未授权、输入缺口提问、稳定性、原因码去重、引用可定位、六维 unknown、轮次透传、决策写回）。全量 1027 通过、4 跳过。

#### 09 · 共用已有预算并限制重复补查

**复核状态**　部分完成，待复验。

- [x] 依赖 06。复用 `P/sdk/turn_budget.py`。将同一逻辑尝试的已用量传过局部核查、补查后分析、问答收尾和恢复。保留已有 CLI、环境变量及默认值解析，记录实际值。区分请求上限、整票上限、原始 SDK turns 和实际扣量。
- [x] P0 最多一次额外 Agent2 补查。直接进入所需范围，范围收窄后继续当前修复。用动作返回值和现有进度实现。复用原候选循环。重复导入同一反馈不得刷新预算。Agent2 组调用单列。
- [x] **验收**　显式整票上限 14、已扣 5 时剩余 9，单次最多 offer 8。只剩 1 时不再发分析请求。覆盖默认值、环境覆盖、CLI 覆盖、异常大 reported、传输中断、收尾、进程重启和重复请求。L3 不能绕开配置。分析耗尽不截断独立改码。 ✅ 2026-12-08（证据见 execution/2026-12-07-adaptive-repair-review.md）
  - `sdk/turn_budget.py` 扩成四个口径分开记：`requested`（请求上限）/ `configured_limit + source`（整票上限及来源）/ `reported`（原始 SDK turns）/ `charged`（实际扣量），每次调用连同 `stage` 进 `history`，`describe()` 写进 attempt 的 `sdkTurnBudget`。
  - `resolve_ticket_limit(cli, env)`：`cli > 环境 BUGFIX_AGENT3_MAX_TURNS > 默认 24`，非法值（非数字、<2）忽略；来源写入产物。
  - `probe_offer()`：L1 局部核查单独短请求 `PROBE_MAX_TURNS = 6`，仍受整票余额与预留约束（剩 2 轮时只给 1，剩 1 轮给 0）。
  - 重启恢复：attempt 从父尝试的 `sdkTurnBudget.used` `restore()` 一次，重复导入同一反馈不得再刷新（第二次 `restore` 抛错）。
  - Agent2 组调用仍是独立的 `BUGFIX_CARTOGRAPHY_*` 预算，不占 Agent3 整票额度（`_aggregate_billing` 里单列）。
  - 回归：`tests/platform/test_turn_budget_shared.py` 12 例（14/5→offer 8、只剩 1 轮停发、三种来源、短请求、四口径、异常大 reported 截断、传输中断按最坏扣、恢复一次、收尾/补救阶段标注、L3 不绕过上限、分析耗尽不影响独立改码）。全量 1039 通过、4 跳过。

#### 10 · 持久化决策链与最小指标

**复核状态**　部分完成，待复验。

- [x] 依赖 09。扩展调查进度、attempt 和报告存储。每次决定记录输入引用、规则版本、前后级别、原因、时间、预算、调用次数及用量来源。首期记录 CSV、探测、调查、分析、编辑、检查、等待、发布的起止事件。内容脱敏。
- [x] 对组请求和尝试分配稳定 ID，重放时去重。分级误判由复评者或后续反证标记，单次升级不自动等于误判。保留变化前的理由。
- [x] **验收**　离线重放相同输入能重建等级和原因。中断一次再恢复无重复计费事件。共享请求只记一次，缺失用量显示未知。能够从单张报告追溯到判级证据，汇总首候选及整批耗时。 ✅ 2026-12-08（证据见 execution/2026-12-07-adaptive-repair-review.md）
  - 新增 `P/agents/analyst/ledger.py`：`TicketLedger` + `LedgerEvent`。八类事件（csv/probe/investigate/analyze/edit/check/wait/publish）× 三种阶段（start/end/point），字段含输入引用、策略版本、前后级别、原因、时间、预算、调用次数、用量来源、耗时。
  - **稳定 ID 去重**：`eventId = sha256(内容)[:24]`，重放/中断恢复同一事件只记一次；`scope="shared"` 的组请求只记一条（`summarize()["sharedEvents"]`）。
  - **脱敏**：工作区与 home 换 `<work>`/`<home>`，邮箱与疑似 token 打码，明细截断 240 字。
  - **离线重放**：`replay_routes()` 只用账本重建每票级别/原因/策略版本，不需要重跑模型；`summarize()` 给按类型耗时、整批总耗时、每票首候选与用量来源。
  - 接线：`attempt.py` 在分析调用前后记 `analyze` start/end（含 `turn_budget.describe()`、`calls`、`usageSource`、级别），账本写 `defects/<id>/attempts/<aid>/ledger.json`；契约 `TicketReport` 增可选 `sdkTurnBudget` / `decisionLedger`（空即不写），`snapshot_digest` 的可选键集同步扩展，旧产物摘要不变。
  - 级别变化保留前一条：复评可以同时看到"曾判 L3、依据协议变化"和后来"L3→L2、协议变化被排除"。
  - 回归：`tests/platform/test_ledger.py` 13 例（离线重放、从盘重建、重复事件不双计、共享请求只一次、缺用量 unknown、按类型/总耗时、首候选与判级证据、八类事件与非法值、脱敏与截断、级别变化留痕、落盘、端到端 attempt 账本）。全量 1052 通过、4 跳过。

#### 12 · 按深度调用 Agent2 并无损交接

**复核状态**　部分完成，待复验。

- [x] 依赖 10、11。修改 `P/agents/cartographer/{run,investigation,investigation_store,handoff}.py`。L1 直接返回探测证据，L2 仅在归属或共享影响需补查时传入目标模块、问题和范围，否则直接交接。L3 跟踪相关跨边界路径，已有充分证据也可直接交接。分组身份纳入深度、范围、策略版本及源码版本。
- [x] 保留既有逐票解析、补查、来源校验与有效条目恢复。L2 越界需求返回升级原因。合法零候选允许继续调查。L1 仍执行摘要和交接校验。保留现有参数约束，单独指定 skip_agent2 并继续 Agent3 仍应拒绝，不能用它实现 L1。
- [x] **验收**　混合批次的 L1 调查模型调用为零，仍可通过交接校验。L2 分别测试直交与补查。若 SDK 仅接受范围提示，记录实际越界读取并重评，不宣称实现工具隔离。L3 可携带多仓引用。单条响应损坏不清空其他票。续跑只补缺口，跳过票绝不标完整调查。 ✅ 2026-12-08（证据见 execution/2026-12-07-adaptive-repair-review.md）
  - `investigate_groups()` 新增 `route_by_id`（`defectId -> L1/L2/L3`）与 `probe_evidence`：L1 直接从组队列表剔除，落 `investigationStatus="not_investigated"` + `investigationDisposition="handoff"`，探测范围写进 `openQuestions`，模型调用为零；缺省（不给 `route_by_id`）行为与旧版完全一致。
  - `run_cartographer()` 透传 `routes` / `probe_evidence`；`investigationProgress` 记录 `routes` 与 `delegatedToAgent3`。
  - **分组身份纳入分级**：`identity["routes"]` / `policyVersion` / `depth`，源码版本沿用既有 workspace 摘要——同一批票在不同分级下不会复用彼此结论。
  - 单独 `skip_agent2` 仍被 workflow 拒绝（既有 `test_skip_agent2_alone_rejected`），L1 不是它的替代品：L1 照常产出摘要并通过交接校验。
  - **未实现工具隔离，如实记录**：SDK 侧只接受"范围提示"，L2/L3 的越界读取按实际 `observedScopes` 记录，不宣称隔离。
  - 回归：`tests/platform/test_localize.py` 新增 3 例（L1 零调用且交接记录合法、L2 直交 vs 补查 + 续跑只补缺口且跳过票不算完成、L3 多仓引用 + 单票坏响应不牵连其他票），共 18 例；`test_investigation_batches.py` / `test_investigation_store.py` 全绿。全量 1055 通过、4 跳过。

### 批次 D · 反馈生效与验证依据

#### 21 · 规范化用户反馈

**复核状态**　部分完成，待复验。

- [x] 依赖 01、05。扩展 `P/agents/analyst/{feedback,feedback_document,revisions}.py` 和 `workflow/resume.py` 的导入路径。复用 `Feedback.kind`、application、acceptance 和问答 ID，区分补事实、改目标、否定假设、报告失败、验收和未知。保留原文，一条消息允许多项变化。
- [x] 优先使用显式字段。自由文本仅在可明确识别时生成有出处的更新，无法确定时保留歧义。区分未提供、明确清空和附件删除。锁内先核对票 ID、父轮、显式 parentRevisionId、表单和补丁归属，再推进最新指针。当前导入器会用最新版本替换传入父版本，校验须在替换前。已成功的同 ID 同内容重试只返回原记录，不回拨指针。同 ID 不同内容拒绝。旧输入无父版本时仅允许唯一绑定。
- [x] **验收**　表单、文件和现有续跑入口产生一致语义。“已应用仍失败，预期改为移除”同时记录负验收和新目标。旧表单仍可读。错票和过期反馈不能写到最新票。补充 `test_repair_feedback.py`、`test_feedback_documents.py`、`test_revision_targets.py`。 ✅ 2026-12-08（证据见 execution/2026-12-07-adaptive-repair-review.md）
  - `Feedback.kind` 契约补 `report_failure`（枚举扩展，旧产物照读）；`classify_feedback()` 把一条消息拆成多项 `DetectedChange(kind, field, source, evidence)`：显式字段记 `source="explicit"`，自由文本只认明确线索（仍失败/预期改为/排除/验证通过…）记 `source="text"` 并保留原文引用，认不出就 `unknown` 不猜。
  - `is_negative_acceptance()` 覆盖"已应用仍失败"（`acceptance=rejected`/`regression_reported` 或文本线索）；与 `change_expected` 同时成立，因此负验收和新目标会一起落进同一 revision。
  - **过期父轮拦截前移**：原来导入器直接用最新版本替换调用方传入的 `parentRevisionId`，校验永不生效。现在在替换前比对——不同且不在父链上 → `stale feedback` 拒绝；是祖先（同一张表单的后续补充）则照常合并到最新。
  - 错票/错补丁/错表单归属：`patchSetId` 属于别的票 → 拒绝；表单内 `defectId` 与反馈不一致 → 拒绝；未知票仍是 `unknown defect`。
  - 同 ID 同内容重试只返回原记录、`latest` 指针字节不变；同 ID 不同内容拒绝；明确清空（`clearFields`）真的清空、附件删除按 ID 生效。
  - 回归：`tests/platform/test_feedback_kinds.py` 12 例（分类与来源、一条消息多项、自由文本不猜、负验收、负验收+新目标同记、陈旧父轮拒绝且不覆盖最新、祖先父轮接受、幂等重试不回拨、同 ID 异内容拒绝、错票、错补丁、表单/文件同语义 + 旧表单可读）。全量 1067 通过、4 跳过。

#### 22 · 生成跨轮有效状态并使冲突结果失效

**复核状态**　部分完成，待复验。

- [x] 依赖 21。调整 `P/agents/analyst/{continuation,context,attempt,analysis_store,sessions}.py`。按父链合并原票和增量，输出有效目标、已确认事实、否定假设、失败补丁及应用状态、未决问题和来源。分析与编辑使用同一份有效输入。
- [x] 任务 22 同时交付当前资格校验和续跑接入，不能推迟到 F。目标变化撤销相关分析复用、候选资格与验证结论。已应用旧补丁先核对工作区，保护用户修改。已回答问题只有新冲突及明确理由才可重开。会话无法恢复时仍能从快照重建。 ✅ 2026-12-08（证据见 execution/2026-12-07-adaptive-repair-review.md）
- [x] **验收**　以历史“移除开关”脱敏案例回放，旧保留方案不得再交付，不得重复确认移除，未改动的其他要求保留。三轮分别补事实、否定假设、改目标，重启后有效状态一致。无新证据时已否定方案不得再次进入编辑。父轮记录保持可审计。 ✅ 2026-12-08（证据见 execution/2026-12-07-adaptive-repair-review.md）
  - 新增 `P/agents/analyst/effective.py`：`build_effective_state()` 把原票 + 父链 revision 合并成**唯一**有效输入，输出目标、已确认事实、否定假设、失败补丁（含 application/acceptance）、未决问题、已回答问题、父链 `provenance`、失效原因 `invalidations`。分析、收尾、编辑、报告都取这一份。
  - **清空不回退**：`expected` 明确清空后目标为空，不再回退到旧 `confirmedTarget`（老实现会）。
  - **目标变化即失效**：`target_changed` → `allows_analysis_reuse() == False`，attempt 里据此清掉旧 `facts`/`investigationStatus`/`searchedScopes`/`acceptanceStatus`（候选保留当线索，不当作根因）。
  - **已应用补丁先核对工作区**：`workspace_digest` 与补丁摘要不一致 → `patch_unverified` + `workspaceNote`（"先核对用户自己的修改"），failedPatches 同时留档。
  - **已回答问题重开有门槛**：`reopen_allowed()` 要求"新证据 + 明确理由"两者齐备；回答来源含 revision 的 `questionAnswers` 与上轮 `questionLedger`。
  - 累积自由文本只作 `revision.feedbackText` 出处，**不再整段塞进 `observed`**（老实现会）；有效状态摘要写进 attempt 的 `effectiveState`，父链可审计，重启后只靠落盘记录重建即一致。
  - 回归：`tests/platform/test_effective_state.py` 10 例（清空不回退、目标变化失效、否定方案不得再进编辑、三轮补事实/否定/改目标且未改动要求保留 + 重启一致、已应用补丁核对、问题重开门槛、回答来源合并、自由文本不作现象、票/分析同源幂等、值对象）。全量 1077 通过、4 跳过。

**21/22 联合回归，以下全部属于 P0。** 复用 merge_revision、consume_question_answers、choose_session 和快照，不新建平行反馈数据库。捕获实际 AnalyzeRequest、收尾请求和 FixRequest，不能只断言导入 JSON。

| 失败场景 | 接入点 | 验收断言 |
|---|---|---|
| 清空 expected 后旧目标重新出现 | `revisions.py` 保留清空语义，`continuation.py` 禁止回退到旧 confirmedTarget。完整覆盖与单目标更新分开 | 下一轮仅补附件，目标仍为空，不继承旧通过结论 |
| 自由文本含否定或改目标 | 在 `attempt.py::_ticket_with_revision` 前形成有效输入，历史文本保留作出处，停止把累积 feedbackText 整段当现象 | ticket、TaskContext、分析、收尾、编辑和报告使用相同目标。只填表单回答也能生效。含混答案只追问关键冲突 |
| 原票有 observed，补充仍未回答阻断项 | 检查 `_promote_after_revision` 的任一字段非空条件和 waiting_feedback 分支。按当前阻断项及账本重评 | 不因无关回复进入可编辑状态。已解答问题不重问，缺真机只列待验 |
| 用户改端、模块或否定旧定位 | 在 `workflow/resume.py` 选会话和分析前重评，过滤过期候选、工具历史限制、失效问答与会话。目标不变仅补事实可复用 | 同票从 PC 转 mobile，旧入口无法再驱动改码。补查只涉及本票。会话恢复失败后结果约束一致 |
| 未应用、部分应用、用户另改、已应用仍失败 | 结合 application、acceptance、实际工作区和候选标识。状态冲突先核对 | 未应用不能证伪方案。另改后通过不能记零调整成功。已应用仍失败保留反证。明确验收且版本吻合时只归档，不进模型 |
| 导入改目标后尚未续跑或续跑失败保留父轮 | 同步修改 `workflow/commit.py`、`analyst/report_store.py`、报告展示和批次交付检查。统一计算当前资格，保持快照不可变 | 导入后立即拒绝旧候选提交。删除测试副本汇总再重建仍拒绝。旧分支提交标记失效待处置，后续依赖票先对账。无关票不受影响 |

明确纠偏与旧方案冲突时，要求新候选逐项说明如何满足当前目标。缺少可核查的对应关系时标待人工复核。不能仅靠关键词判定所有自然语言矛盾。

#### 25 · 统一验证等级与成功判据

**复核状态**　部分完成，待复验。

- [x] 依赖 05、22。扩展 `P/agents/analyst/{checks,claims,report}.py`、`C/repair.py` 及报告模型。复用现有检查执行和收据。按目标关联基线、候选摘要、工作区、执行结果、覆盖、环境和验收来源。设计文档第 7 节定义 V0～V4。
- [x] 区分验证能力、已执行等级、交付资格和业务验收。报告列出通过、失败、阻断、过期、未运行及缺口。回归失败保留原证据并阻止完整通过。首期调用已有检查和人工验收入口。
- [x] **验收**　建议命令、工具缺失、非零退出、旧摘要和纯模型结论都不能算通过。构建通过最多支持 V1。V3 需要同场景前失败后通过。V4 需可追溯验收。双目标只通过一项不得整票通过。检查缺失不自动判定根因错误。 ✅ 2026-12-08（证据见 execution/2026-12-07-adaptive-repair-review.md）
  - 新增 `P/agents/analyst/verification.py`：`classify_runs()` 逐目标算 V0~V4，输出等级、可复核证据引用、缺口、失败/过期/阻断标记；`VerificationGrade.allPassed` 要求每个目标 ≥V2 且无失败/过期/阻断，`deliverable`（可交付）与 `allPassed`（整票通过）分开，业务验收另记。
  - 判据按设计 §7.2：建议命令（`suggested_only`）→ 记缺口不算；工具缺失（`missing_binary`）→ `blocked` 不算通过；非零退出/无执行记录 → 不算；旧候选摘要 → `stale` 降回 V0；纯模型结论 → 无执行记录即 V0；构建/静态 → 最多 V1；目标级组件/单元/契约 → V2；**V3 必须有同命令同环境的前失败**；**V4 必须绑定目标 + 候选摘要 + 确认人**，且保留"未跑自动检查"这个事实。
  - 多目标按 `VerificationRun.targetCoverage.criterionId` 归属：只通过一项 → 整票 `allPassed=False`、`minLevel=V0`。回归失败保留原证据并阻止完整通过，但只记缺口，不据此判定根因错误。
  - 接线：`_attach_checks_to_entry` 调 `_attach_verification_grade`，结果写进契约新增的可选字段 `TicketReport.verificationCoverage`（空即不写，旧产物摘要不变）；`summarize()` 给批次覆盖数、最低等级、失败数与缺口。
  - 回归：`tests/platform/test_verification_levels.py` 14 例（构建仅 V1、目标级 V2、建议命令不算、工具缺失 blocked 不 failed、非零退出不算、旧摘要不算、纯模型不算、V3 同场景前失败、V4 绑定三要件、双目标只过一项不整票通过、回归失败阻止完整通过、批次汇总、等级顺序、端到端报告带 coverage）。全量 1091 通过、4 跳过。
### 批次 E · 修复与纠错

#### 19 · 在已有候选循环内消费验证结果

**复核状态**　待实施。

- [ ] 依赖 09、22、25。扩展 `P/agents/analyst/{attempt,loop,checks,workspace}.py` 和 `P/sdk/fix.py`。先确定目标、假设、允许范围、可区分假设的检查。能复现则先保存失败。每次写入前执行已有授权、工作区和编辑资格检查。
- [ ] 当前 `attempt.py` 给 `loop.run_ticket` 的回调只有 analyze、edit、review，Skill 回执在循环后汇总。将回执按本次工作区指纹筛选并与候选绑定，在下一次编辑前分类。沿用单一最多三次候选循环。保留末次交付检查，禁止嵌套重试。
- [ ] 分别测试 repair skill 开关。普通路径只有明确可用且已授权的检查才执行。现有 check 在无 runs 时会继续尝试，须区分没有检查、环境阻断和功能失败。同一摘要上的失败回执即使被模型遗漏也不能隐藏。不同摘要的旧通过不能沿用。修改前已有失败记录为基线，单独判断目标和新回归。
- [ ] 修改后绑定候选并验证。功能失败写入反证，只有新假设和余量齐备才继续。环境故障转待验证，用户目标冲突转提问。保留各次差异、回执和停止原因，避免覆盖用户修改或交付旧候选。
- [ ] **验收**　替身模拟首次失败、二次通过，最终回执只绑定第二个摘要。连续失败触顶即停。缺运行环境不重复盲改。只读、预览、无授权续跑的编辑工具调用为零，用户受管源码与 Git 暂存区保持不变，允许声明的独立运行产物。回归 `test_repair_loop.py` 和 `test_repair_workspace.py`。

#### 16 · 实现 L1 快速路径

**复核状态**　待实施。

- [ ] 依赖 12、19。调整 `P/agents/analyst/{route,attempt,context}.py` 和 `P/sdk/{analyze,fix}.py`。传入有效目标、少量已验证源码、影响范围和检查计划。合并重复探索与说明，保留最小根因证据、编辑决定和正式报告。
- [ ] 验证轻量交接真实可用。`context.py` 的候选起始为 pending_review。路径命中只作线索。能提供源码事实时使用现有引用结构，经 `sdk/analyze_evidence.py::select_investigation` 在当前树核对摘要，或由 Agent3 新读源码并绑定。决策 ID 不能替代证据 ID。测试旧摘要、未读附件支撑视觉结论和无证据时 `validate_edit_decision` 拒绝编辑。
- [ ] 快速路径可复用同一分析上下文。若 SDK 无法在同会话安全切换工具权限，保留独立编辑调用，仅传递已核查证据。禁止为了减少调用提前授予写权限。
- [ ] **验收**　三类局部票都能绕过 Agent2 调查模型并进入 Agent3。无独立全仓复查。只读返回可复核报告。授权时可生成候选和真实检查记录。发现共享消费者时停止局部写入并请求升级。对照日志能证明减少了哪些调用。

#### 17 · 实现 L2/L3 分析和动态重入

**复核状态**　待实施。

- [x] 依赖 12、16、19。通过 `P/agents/analyst/{attempt,evidence,analysis_store}.py` 返回结构化补查请求，包含问题、范围、触发证据、预算和父尝试。仅需扩大 Agent3 局部检查时留在原尝试。确需补查时由 workflow 调 Agent2 并回传新证据。采用保留上下文的一次请求和一次返回，禁止把中间状态发布为最终结果。保留原始引用、已排除范围、反馈和候选状态。 ✅ 2026-12-08（证据见 execution/2026-12-07-adaptive-repair-review.md）
- [ ] L2 对有限假设做区分检查。L3 记录跨边界调用双方、数据或事件、版本和失败条件。降级需新证据消除所有强制原因。已编辑后升级先核对候选状态。
- [ ] **验收**　覆盖 L1→L2、L2→L3、L1 直接转 L3、L3 缩小范围、同证据禁止振荡、缺子仓待补充。每次变更能追溯证据和剩余预算。有效未变引用得以保留，过期引用不参与结论。不得因旧目录命中把失败分析标为成功。

### 批次 F · 接入正式工作流

#### 29 · 按票调度、恢复和灰度切换

**复核状态**　待实施。

- [x] 依赖 A～E。修改 `P/workflow/{graph,state,run,gates,persist,resume,langgraph_app}.py`、`P/agents/analyst/run.py`、CLI、HTTP 首跑配置和部署图。建议 `routing_mode` 默认 legacy，显式 adaptive 才走新路径。记录实际模式与版本。保持原图 ID、旧退出语义、HTTP stage 兼容，可新增子阶段。 ✅ 2026-12-08（已接 CLI/HTTP/适配器与调度发布；证据见 execution/2026-12-07-adaptive-repair-review.md）
- [x] 批次准备共享摘要，按就绪度和路径组织串行队列。先交付就绪 L1，L2/L3 只对相应选票调查。每个切片先走契约校验，末尾按原顺序合并全批结果。不能让单票调用覆盖其他票的汇总。新增队列状态只保存可序列化引用。优先在原图内调用共享协调函数。保留批次级 analyze_limit、分支命名、选票和锁，避免逐票反复调用完整 run_analyst 导致限额重置、分支变化或汇总覆盖。 ✅ 2026-12-08（已做按就绪度调度 + 按原顺序合并；证据见 execution/2026-12-07-adaptive-repair-review.md）
- [x] 锁由一个协调者持有，复用已有锁上下文和逐票原子提交。区分检查点、模型会话和已提交业务结果。中断后对账工作区、attempt、latest、组记录及报告。源码变化重验引用。已执行但提交状态不明时禁止重复写。额外用无 checkpointer 和 InMemorySaver 两种配置模拟进程重启，确认仅靠持久化记录即可对账。 ✅ 2026-12-08（证据见 execution/2026-12-07-adaptive-repair-review.md）
- [x] 先旁观再启用。旁观仅读既有证据，记录拟选动作，不新增 SDK 调用或改写旧结果。正式试点复用同一协调逻辑接入 `workflow/resume.py::_resume_locked`，替换直接使用旧 knowledge 的单一路径。补查时按票原子合并知识与证据引用，其他票保持原版本。测试只导入反馈、预览、执行三种入口，保持各自允许的写入边界。 ✅ 2026-12-08（证据见 execution/2026-12-07-adaptive-repair-review.md）
- [x] 首跑、续跑、只读、显式改码、选票、跳过、heuristic、SDK 不可用分别验证。续跑恢复原策略和有效状态，保留现有编辑授权要求。检查发布 ZIP 包含新模块、契约、配置和 Skill，更新实施后的用户文档。 ✅ 2026-12-08（证据见 execution/2026-12-07-adaptive-repair-review.md）
- [ ] **验收**　混合批次中，无依赖且同窗口就绪的 L1 单票结果落盘早于首个 L3 长调查结束，最终批次报告仍在汇总时发布。未选票无新调查。中断点分别设在调查后、写后提交前、提交后发布前，重启无重复补丁、无丢票或双计。单票失败不阻塞独立票。CLI、HTTP 首跑和部署图在相同输入下决策一致。legacy 旧样本通过。关闭新模式后新批次可按旧流程运行。

## 三、第二阶段 16 项

在 P0 采集最小基线后，建议先完成 33、34 以便衡量后续投入。其余按依赖推进。每行的最后一列是独立验收证据。

| 完成 | 编号与工作 | 前置与实现落点 | 验收 |
|---|---|---|---|
| [ ] | 33 逐票度量与直接修复对照 | 10、25、29。扩展 `evals/`、trace、报告，关联阶段、请求、人工时间 | 可导出配对明细与分层汇总，费用未知不补零，重试与组调用不重计 |
| [ ] | 34 三类真实集与校准 | 33。扩展 `docs/field-eval/` 和脱敏用例清单，冻结基线、标签、独立验收 | 三类均有训练与留出分组，同源票不泄漏，能复算误分和升级代价 |
| [ ] | 04 附件、冲突和相似票 | 01～03。Agent1 解析可用性、来源、冲突和聚类依据 | 缺图、模型不支持图片、同名不同预期均可区分，不误合并 |
| [ ] | 13 跨批增量索引 | 11、12。扩展指纹、调查存储、缓存失效 | 同基线命中，dirty、子模块或规则变化重算对应范围，冷/热结果可比 |
| [ ] | 14 三类业务映射 | 07、13。索引页面与接口、宿主与子应用、IPC 与服务 | 每类正反例均可追溯到当前源码，重名跨仓不混淆 |
| [ ] | 15 相似票共享调查 | 04、14。按集群和有效范围共享证据 | 同模块减少重复查询，目标、授权、补丁及验收保持逐票独立 |
| [ ] | 18 细粒度去重和停止 | 10、17。复用源码区间、搜索参数和工具历史，检测重复无收益查询 | 未变同参不重复，源码变化允许重查，记录停止节省与漏查 |
| [ ] | 20 执行记录生成报告 | 25、29。报告存储按 attempt 汇总，模板展示引用及缺口 | 离线重建无需模型，关键字段与原执行一致，损坏时明确缺失 |
| [ ] | 23 增量调查与提问去重 | 22、18。按目标依赖失效，识别改写后的同义问题 | 已答问题不换措辞重问，新冲突可带原因重开，未受影响模块不重查 |
| [ ] | 24 会话策略 | 22、23。按目标变化、父轮和可恢复性选择续接、重析或直接改码 | 会话丢失仍保留有效状态，换目标不继承失效结论，编辑重验授权 |
| [ ] | 26 Device Web 验证 | 25。浏览器、接口样本、设备型号和能力集，必要时真机 | 保存后刷新场景前失败后通过，模拟覆盖和真机验收分列 |
| [ ] | 27 微前端验证 | 25。子应用独测、宿主挂载、共享事件和消费者回归 | 单应用通过但宿主失败时阻止完整通过，保留各仓 SHA |
| [ ] | 28 Electron 验证 | 25。Renderer、preload、Main、Node 与进程清理 | IPC 超时和重启可复验，缺原生依赖明确阻断，联调后无遗留进程 |
| [ ] | 30 工作区隔离与并行执行 | 29、33。独立工作区、私有产物、单一发布者，先在隔离测试启用 | 两独立票可重叠执行，取消一票不污染另一票，锁无死锁 |
| [ ] | 31 依赖、冲突与集成验证 | 30。识别重叠文件、共享接口和补丁顺序，集成后重验 | 冲突不覆盖，依赖票串行，单票通过但集成失败不得整批交付 |
| [ ] | 32 限流与优先级调度 | 30、31。按模型容量、资源、预算和等待时间调度 | 限流可退避、并发可降为 1、长票不饥饿，集成保护生效后才开放并发写入 |

## 四、第三阶段 2 项

| 完成 | 编号与工作 | 前置与实施 | 验收 |
|---|---|---|---|
| [ ] | 35 已验收知识库 | 13、14、25、34。按项目和版本索引已确认规则、修复、失败边界、验证方式、出处与撤销记录 | 未验收结果不自动入库。过期、撤销、跨权限知识不命中。历史方案必须在当前源码重验 |
| [ ] | 36 分级、模型与预算校准 | 33～35。离线回放候选策略，按项目比较错误、人工和成本，版本化灰度 | 留出集独立评估，按三类分别报告。无收益保持原策略，回退能重放原决定 |


## 五、P0 工程验收矩阵

### 三类项目都要跑的场景

每格至少一个确定性夹具，共 18 个基本场景。使用 `tests/fixtures/` 微型仓、替身 SDK、可控时钟和临时 Git 工作区。以下为构造场景及预期路径，不能充当实仓成功率。P0 可用已有测试命令或受控替身模拟专用环境。

| 场景和断言 | Device Web | 微前端 | Electron + Node |
|---|---|---|---|
| L1 跳过模型调查，授权后小改并检查 | PC 私有文案键 | 单子应用局部校验 | Renderer 局部显示 |
| L2 有限调查，验证当前假设 | Mixin 与回填转换 | 子应用路由与 Store | 已知 channel 参数转换 |
| L3 留存跨边界证据 | 型号能力与协议冲突 | 宿主与共享权限契约 | Main 与 Koa 生命周期竞争 |
| 动态重评，复用有效证据 | 文案键发现多处共享，升 L2 | 局部事件需改宿主契约，升 L3 | 已排除 IPC，仅局部空值，满足条件后降级 |
| 反馈改变有效目标 | 移除开关，旧保留方案失效 | 用户确认只约束指定角色 | 已应用仍失败，用户否定旧假设 |
| 环境不足，禁止虚报通过 | 没有真机 | 缺宿主或子模块 | 缺原生依赖或外部服务 |

每类再取一个混合批次，验证 L1 提前发布、L3 恢复、待补充票仅续跑本票。每类覆盖至少一条实际失败后纠正和一条达到上限仍失败。针对同一输入分别运行只读和显式编辑。补充无 CodeGraph、未知 profile、空候选、格式失败、错误反馈版本、同名路径、工作区漂移和旧产物兼容的负向测试。

### 容易被单仓夹具漏掉的集成检查

- [ ] Device Web 分别覆盖 Vue2 和 Vue3，PC/mobile 同名入口、局部键与多处共享键。只改目标端，能力集不明时记录型号和未验条件。
- [ ] 微前端同时覆盖 camera 同仓多模块、HCP/HCT Git 子模块。用真实临时 Git 仓验证目标挂载、gitlink、未初始化子仓、版本漂移和同名文件消歧。单子应用修改不授权其他子仓。
- [ ] Electron 采用非 Git 容器目录下两个顶层 Git 仓，覆盖 Renderer 单侧、IPC 桥接和外部服务协同。验证各仓基线、实际修改列表、失败时受控回滚，以及多仓走批次分支、单仓 commit 不误收。
- [ ] 三类均执行“导入纠偏 → 新一轮故障 → 重建报告 → 尝试交付旧候选 → 恢复执行”。断言资格、工作区、报告和有效证据一致。逐票切换时校验未选票的快照及用户修改保持原样。

### 工程检查命令（实施时执行）

```bash
python -m pytest -q tests/contracts tests/agent1 tests/test_package_boundaries.py
python -m pytest -q tests/platform/test_investigation_batches.py tests/platform/test_investigation_store.py
python -m pytest -q tests/platform/test_repair_loop.py tests/platform/test_repair_checks.py tests/platform/test_question_convergence.py tests/platform/test_resume_batch.py
python -m pytest -q tests/platform/test_workflow.py tests/platform/test_langgraph_workflow.py tests/platform/test_http_runs_api.py
python -m pytest -q
python packaging/build.py platform
python packaging/build.py agent1
```

使用 Python 3.11+，按项目说明安装测试、SDK 和构建依赖。新增路由与集成测试纳入全套收集。Agent1 可执行包在支持的构建环境验收。对源码与发布包各跑一次旧批次和新模式冒烟，核对独立安装、图入口、Skill 和契约。记录未运行、跳过原因和待补环境。

### 工程放行条件

- [ ] 18 个场景符合预期，三类混合批次均可恢复。新旧模式、选票、入口和发布包检查有记录。
- [ ] 越权写入、错票续跑、工作区污染、重复应用、旧证据冒充新验收、无执行记录报通过均为零。任一出现即阻断放行。
- [ ] 保存脱敏的输入、判级链、模型调用计数、attempt、检查回执、报告、恢复前后差异及测试清单。检查报告中能追踪每个目标和候选。
- [ ] 工程签收只允许进入受控试点。真实业务通过需要独立验收。

## 六、P0 业务对照与是否推广

### 样本与执行

先做低成本筛查。每类从首轮样本取一张局部票和一张真实纠偏票，先配对跑下述 C/D，逐步比对入口、实际请求、目标、补丁和检查。若 D 仍重复建图、沿用旧目标或失效候选，先修正再扩大。A/B 可在通过筛查后补齐。四组未齐时只报告已完成的比较。

1. 建议首轮每类 10 张独立真实票，共 30 张。每类至少覆盖三档、两张需要二轮反馈的票及一张仓外或信息不足票。标签可重叠。每类至少选择一张具有真实可执行检查的票。额外单列缺环境的票，保留原分母。样本不足标记探索性。
2. 在运行前由熟悉业务的人冻结可修范围、正确行为、接受条件、回归点、可用反馈和修复前源码。保留替代正确实现。历史补丁、验收答案和未来提交不进入运行上下文。相似票按簇隔离，避免知识泄漏。
3. 同票配对跑 A 开发者直接使用编码助手、B 标准化输入加单 Agent 直接修复、C 当前 legacy、D 新 adaptive。A 记录人工整理、提示、纠偏和验收时间。B 可用受控人工脚本式操作模拟，不要求新增公开模式。C/D 都使用真实编辑授权。只读对照另表统计。
4. 固定可比的模型版本、工具、权限、仓库、输入证据、反馈可用条件、时间和费用上限。记录无法控制的差异。随机化执行顺序，隔离工作区及会话。先串行比较架构，再单独比较并发。验收人尽量盲评。
5. 对二轮失败按原因复盘。至少区分目标错、位置错、因果错、实现错、环境不足、SDK 失败、反馈未消费和回归。未知保留未知。每个 profile 单独作结论。

### 每票最小记录

| 类别 | 必填内容 |
|---|---|
| 身份与环境 | 匿名票 ID、簇、profile、各仓 SHA、工作区指纹、策略/模型/SDK 版本、试验组、冷/热 |
| 过程 | 首次路由、最大调查范围、最终修改范围、变化原因、证据、各阶段起止、首候选时间、模型轮次、工具次数、计费来源、人工分钟 |
| 结果 | 可修标签、目标版本、轮次、补丁摘要、实际应用、验证覆盖、独立验收、回归、阻断原因 |
| 反馈 | 何时提供、有效回答、是否被使用、是否重问或重用被否定方案、二轮结果 |

### 统一口径

| 指标 | 计算与限制 |
|---|---|
| 首轮 / 两轮通过率 | 对应轮次内无需人工逻辑改动且通过独立验收的唯一票 / 预先标注可修票。一次用户有效追加才算下一轮，内部编辑重试单列 |
| 二轮挽回率 | 首轮未通过且收到有效反馈后通过的票 / 首轮未通过并收到有效反馈的票 |
| 验收覆盖与全量交付 | 已独立验收 / 可修票，已通过 / 全部输入唯一票。未验收单列且不计入成功数。分母为零记 N/A |
| 路由质量 | 首次实际路径与独立复评的最小合理调查范围、L1 准入比例、L2 直交比例、额外调查解决了什么问题、误入 L1 后失败数、升级耗时、跳过调查比例、错误阻断率。最终执行级别不能自动作为真值 |
| 反馈质量 | 有证据改变目标、假设、检查或明确确认原方案的回答 / 有效回答，无新理由的重复问题 / 已有答案的问题，重复采用被否定方案的票数。抽查目标及实际修改是否一致 |
| 时长与人力 | 首张候选、单票 P50/P90、批次墙钟、人工操作分钟。列出人工等待和扣除等待后的时间。没有候选的票保留失败与耗时 |
| 成本与回归 | 全部尝试费用 / 通过票数。计费不完整时只报已知部分及覆盖。另报累计工具与模型工作量、发现回归的补丁 / 已做相关回归的补丁 |

**防止比较失真。** 按冻结的业务真值评价修复，不能用修改文件与历史相同替代。用户中途真正改变需求时单独报告改目标后的通过率与旧目标失效，不把新需求倒算为首轮错误。冻结各组可获得的补充信息，记录谁主动问到了什么。未获反馈、无需反馈、收到反馈但未消费分别计数。Agent1 图外单独计时，缺记录时只报 Platform 耗时。单列公共准备与冷建图、相同完成范围的配对结果、全量超时与放弃数。若 D 同时引入反馈修复和路由变化，在有争议样本上固定其他改动，仅切换是否调用 Agent2，避免将整套改造收益归给单一模块。

### 推广判断和回退

以下是建议的试点判据，开跑前冻结。十票小样本每一票都明显影响比例，报告原始 n/N、配对胜负及失败明细。时间收益需在同等验证覆盖下比较。无验收数据时不得宣称提高修复率。

- [ ] **继续试点**　每个 profile 分别比较 D 与 C。首轮、两轮通过票数及验收覆盖不下降，未增加已知严重回归。批次净墙钟或人工分钟至少一项下降，另一项的变化和成本有解释。建议把净墙钟下降 25% 作为首轮优化目标，未达到时分析探测、调查、模型与验证各自耗时。
- [ ] **确认平台价值**　分别列 D 对 A 的人工节约与业务结果、D 对 B 的额外调查成本及挽回票。若某类票单 Agent 更优，调整该类路由后用留出样本复验。首期小样本只支持扩大试点。
- [ ] **考虑调整默认模式**　在 P1 扩大独立留出样本和真实反馈覆盖，按 profile 复核收益、回归、成本与长尾。未经验证的类型继续 legacy。任何一个项目的好结果都不能替代其他类型的验收。
- [ ] **回退演练**　停止新 adaptive 调度，保存检查点、候选和已应用状态。新批次切回 legacy。进行中的票按原策略恢复或在新目录显式迁移并核对补丁，禁止直接覆写用户工作区。复验旧报告读取和无重复应用。

最终交付包含工程检查记录、三类项目各自的配对表、二轮失败复盘、预算及分级调整建议、继续试点或回退结论。缺环境或缺样本时列明尚不能作出的判断。
